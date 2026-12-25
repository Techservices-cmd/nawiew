"""The last 24 hours: highest value of each minute, kept across restarts and power cuts."""

import asyncio
import contextlib
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_history import status

from nawiew import cli, daemon as D, protocol, state
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.gui import chart
from nawiew.hardware import MockBackend
from nawiew.history import DAY_KEEP_SECONDS, DAY_STEP_SECONDS, History


def day() -> History:
    return History(DAY_STEP_SECONDS, DAY_KEEP_SECONDS, peak=True)


class PeakTests(unittest.TestCase):
    def test_a_minute_keeps_its_highest_values(self):
        h = day()
        t = 60_000.0
        for i, (temp, rpm, flag) in enumerate([(50.0, 1700, False), (88.4, 5000, False),
                                               (61.0, 3000, True), (55.0, 2000, False)]):
            h.add(status(cpu_temp=temp, cpu_rpm=rpm, failsafe=flag, game=i == 1), t + i * 10)
        snap = h.snapshot(t + 59)
        self.assertEqual((snap["step"], snap["slots"], snap["peak"]), (60, 1440, True))
        self.assertEqual((snap["cpu_temp"], snap["cpu_rpm"]), ([88.4], [5000]))
        self.assertEqual((snap["failsafe"], snap["game"]), ([True], [True]))

    def test_the_half_hour_still_averages(self):
        h = History()
        h.add(status(cpu_temp=50.0), 1000.0)
        h.add(status(cpu_temp=60.0), 1001.0)
        snap = h.snapshot(1001.0)
        self.assertEqual((snap["cpu_temp"], snap["peak"]), ([55.0], False))

    def test_a_day_is_kept_and_no_more(self):
        h = day()
        start = 1_000_000 * 60.0
        for minute in range(1500):
            h.add(status(cpu_temp=40.0 + minute % 30), start + minute * 60)
        snap = h.snapshot(start + 1499 * 60)
        self.assertEqual(len(snap["cpu_temp"]), 1440)
        self.assertEqual(snap["cpu_temp"][-1], 40.0 + 1499 % 30)


class DayFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "history-day.json"

    def filled(self, t: float) -> History:
        h = day()
        for minute in range(90):
            h.add(status(cpu_temp=70.0 + minute % 5), t + minute * 60)
        return h

    def test_round_trip(self):
        t = 2_000_000 * 60.0
        self.filled(t).save(self.path)
        data = json.loads(self.path.read_text())
        self.assertIs(data["peak"], True)
        back = day()
        self.assertEqual(back.restore(self.path, t + 90 * 60), 90)
        self.assertFalse(self.path.exists())

    def test_files_do_not_mix(self):
        t = 2_000_000 * 60.0
        self.filled(t).save(self.path)
        # Same step but averages: a day file must not pass for it, nor the other way round.
        averaged = History(DAY_STEP_SECONDS, DAY_KEEP_SECONDS)
        self.assertEqual(averaged.load(json.loads(self.path.read_text()), t + 5400), 0)
        averaged.add(status(), t)
        self.assertEqual(day().load(averaged.dump(), t + 60), 0)
        self.assertNotIn("peak", averaged.dump())          # the 30 minute file stays as in 1.0.7

    def test_the_file_fits_the_size_limit(self):
        h = day()
        t = 3_000_000 * 60.0
        for minute in range(1440):
            h.add(status(cpu_temp=88.8, gpu_temp=77.7, cpu_rpm=5000, gpu_rpm=5769,
                         failsafe=False, game=True), t + minute * 60)
        h.save(self.path)
        self.assertLess(self.path.stat().st_size, 200_000)


class DaemonDayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.mock = MockBackend()
        self.mock.freeze = True
        self.mock.temps["cpu"] = 71.0

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def make(self, name: str) -> Daemon:
        controller = Controller(self.mock, state.Settings(), self.base / "state.json")
        return Daemon(controller, self.base / f"{name}.sock", lambda *_: True, interval=0.02,
                      day=History(0.04, 10, peak=True), day_path=self.base / "history-day.json")

    async def ask(self, daemon: Daemon, name: str, request: dict) -> dict:
        for _ in range(100):
            if (self.base / f"{name}.sock").exists():
                break
            await asyncio.sleep(0.01)
        reader, writer = await asyncio.open_unix_connection(str(self.base / f"{name}.sock"))
        writer.write(protocol.encode(request))
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), 5)
        writer.close()
        return json.loads(line)

    async def test_the_day_is_answered_on_request_and_kept_over_a_restart(self):
        first = self.make("a")
        task = asyncio.create_task(first.run())
        try:
            for _ in range(200):
                await asyncio.sleep(0.02)
                reply = await self.ask(first, "a", {"cmd": "history", "range": "day"})
                if len([v for v in reply["history"]["cpu_temp"] if v]) >= 3:
                    break
            self.assertTrue(reply["history"]["peak"])
            self.assertEqual(reply["history"]["step"], 0.04)
            recent = await self.ask(first, "a", {"cmd": "history"})
            self.assertEqual((recent["history"]["step"], recent["history"]["peak"]), (5, False))
        finally:
            first.stop()
            await asyncio.wait_for(task, 5)
        self.assertTrue((self.base / "history-day.json").exists())

        self.mock.temps["cpu"] = 45.0
        second = self.make("b")
        with self.assertLogs("nawiewd", "INFO") as logs:
            task = asyncio.create_task(second.run())
            reply = await self.ask(second, "b", {"cmd": "history", "range": "day"})
        try:
            self.assertTrue(any("Day history restored" in line for line in logs.output))
            self.assertIn(71.0, reply["history"]["cpu_temp"])
        finally:
            second.stop()
            await asyncio.wait_for(task, 5)

    async def test_the_day_is_saved_now_and_then(self):
        daemon = self.make("c")
        with mock.patch.object(D, "DAY_SAVE_SECONDS", 0.1):
            task = asyncio.create_task(daemon.run())
            try:
                for _ in range(200):
                    await asyncio.sleep(0.02)
                    if (self.base / "history-day.json").exists():
                        break
                self.assertTrue((self.base / "history-day.json").exists())
            finally:
                daemon.stop()
                await asyncio.wait_for(task, 5)


class WordingTests(unittest.TestCase):
    def test_window_names(self):
        self.assertEqual(chart.window_name(360, 5), "Ostatnie 30 minut")
        self.assertEqual(chart.window_name(1440, 60), "Ostatnie 24 godziny")
        self.assertEqual(chart.window_name(300, 60), "Ostatnie 5 godzin")

    def test_hours(self):
        self.assertEqual(chart.ago(2 * 3600 + 5 * 60 + 30), "2 h 5 min temu")
        self.assertEqual(chart.ago(3600), "1 h temu")
        self.assertEqual(chart.duration(125 * 60), "2 h 5 min")
        self.assertEqual(chart.ago(125), "2 min 5 s temu")          # the half hour as before

    def test_time_axis(self):
        self.assertEqual([m[0] for m in chart.time_marks(360, 5)],
                         ["30 min temu", "20 min temu", "10 min temu", "teraz"])
        marks = chart.time_marks(1440, 60)
        self.assertEqual([m[1] for m in marks], ["24 h", "18 h", "12 h", "6 h", "teraz"])
        self.assertEqual([m[2] for m in marks], [86400, 64800, 43200, 21600, 0])

    def test_steps_of_the_keyboard_and_the_text_chart(self):
        self.assertEqual((chart.jump(360, 5), chart.jump(1440, 60)), (12, 60))
        self.assertEqual(chart.spark_group(1440, 60), (30, "pół godziny"))
        self.assertEqual(chart.spark_group(360, 5), (12, "minuty"))

    def test_csv_names_the_peaks(self):
        snap = {"step": 60, "peak": True, "cpu_temp": [80.0], "gpu_temp": [70.0],
                "cpu_rpm": [5000], "gpu_rpm": [5700], "failsafe": [False], "game": [True]}
        rows = chart.to_csv(snap, 0, lambda t: "2026-12-25 21:40").splitlines()
        self.assertEqual(rows[0], chart.CSV_HEADER_PEAK)
        self.assertEqual(rows[1], "2026-12-25 21:40;80,0;70,0;5000;5700;nie;tak")


class CliDayTests(unittest.TestCase):
    def run_cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--socket", "/nonexistent.sock", *args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def evening(self) -> dict:
        h = day()
        start = time.time() // 60 * 60 - 5 * 3600     # whole minutes: the count is exact
        for i in range(0, 5 * 3600, 20):
            hot = 3000 <= i < 6000
            h.add(status(cpu_temp=88.0 if hot else 50.0, cpu_rpm=5000 if hot else 1700,
                         game=hot), start + i)
        return h.snapshot(time.time())

    def test_text(self):
        lines = cli.format_history(self.evening()).splitlines()
        self.assertEqual(lines[0], "Ostatnie 24 godziny, najwyższe wartości z każdej minuty. "
                                   "Usługa zbiera dane od 5 h.")
        self.assertEqual(lines[2].split(), ["teraz", "najwyżej", "kiedy"])    # no mean
        self.assertEqual(lines[3].split()[:4], ["CPU", "°C", "50", "88"])
        self.assertTrue(lines[3].endswith("temu"))
        self.assertIn("Tryb gry włączył się raz, na 50 min.", lines[8])
        self.assertIn("jeden znak to najwyższa wartość z pół godziny", lines[10])
        self.assertTrue(lines[-1].strip().startswith("24 h temu"))
        self.assertEqual(len(lines[11][14:].split("  skala")[0]), 48)

    def test_the_request_and_an_old_service(self):
        reply = {"ok": True, "history": self.evening(), "status": {}}
        with mock.patch.object(cli.Client, "request", return_value=reply) as req:
            code, out, _ = self.run_cli("historia", "--doba")
        self.assertEqual(code, 0)
        req.assert_called_with({"cmd": "history", "range": "day"})
        self.assertIn("Ostatnie 24 godziny", out)
        with mock.patch.object(cli.Client, "request", return_value=reply):
            code, out, _ = self.run_cli("historia", "--day", "--csv")
        self.assertEqual(out.splitlines()[0], chart.CSV_HEADER_PEAK)
        self.assertRegex(out.splitlines()[-1], r"^\d{4}-\d\d-\d\d \d\d:\d\d;")
        old = {"ok": False, "error": "Błędne żądanie: nieznane pola: range"}
        with mock.patch.object(cli.Client, "request", return_value=old):
            code, out, err = self.run_cli("historia", "--doba")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("historii z całej doby", err)
        self.assertIn("sudo systemctl restart nawiew", err)

    def test_the_half_hour_request_is_unchanged(self):
        reply = {"ok": True, "history": History().snapshot(time.time()), "status": {}}
        with mock.patch.object(cli.Client, "request", return_value=reply) as req:
            self.run_cli("historia")
        req.assert_called_with({"cmd": "history"})


class TypographyTests(unittest.TestCase):
    def test_no_dashes(self):
        texts = [cli.OLD_DAY_SERVICE, chart.CSV_HEADER_PEAK, chart.window_name(1440, 60)]
        for text in texts:
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


if __name__ == "__main__":
    unittest.main()
