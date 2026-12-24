"""Command line tool against a simulated service."""

import asyncio
import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401

from nawiew import cli, state
from nawiew.gui import chart
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.hardware import FanMode, MockBackend


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.sock = str(base / "nawiew.sock")
        cls.mock = MockBackend()
        cls.mock.freeze = True
        controller = Controller(cls.mock, state.Settings(), base / "state.json")
        cls.loop = asyncio.new_event_loop()
        cls.daemon = None

        def run():
            asyncio.set_event_loop(cls.loop)
            cls.daemon = Daemon(controller, cls.sock, lambda *_: True, interval=0.05)
            cls.loop.run_until_complete(cls.daemon.run())

        cls.thread = threading.Thread(target=run, daemon=True)
        cls.thread.start()
        for _ in range(200):
            if Path(cls.sock).exists():
                break
            time.sleep(0.01)

    @classmethod
    def tearDownClass(cls):
        cls.loop.call_soon_threadsafe(cls.daemon.stop)
        cls.thread.join(5)
        cls.tmp.cleanup()

    def run_cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--socket", self.sock, *args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_status_text(self):
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Tryb:", out)
        self.assertIn("symulator", out)

    def test_max_and_json(self):
        code, out, _ = self.run_cli("--json", "max")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["mode"], "max")
        self.assertEqual(self.mock.modes["cpu"], FanMode.MAX)

    def test_custom(self):
        code, out, _ = self.run_cli("custom", "60", "70")
        self.assertEqual(code, 0, out)
        self.assertIn("Custom (CPU 60%, GPU 70%)", out)
        self.assertEqual(self.mock.duties, {"cpu": 60, "gpu": 70})
        code, out, _ = self.run_cli("custom", "35")
        self.assertEqual(self.mock.duties, {"cpu": 35, "gpu": 35})

    def test_coolboost(self):
        self.run_cli("auto")
        code, out, _ = self.run_cli("coolboost", "on")
        self.assertEqual(code, 0)
        self.assertIn("CoolBoost włączony", out)
        self.run_cli("coolboost", "off")

    def test_settings(self):
        code, out, _ = self.run_cli("--json", "ustawienia", "--bezpiecznik", "85")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["failsafe_temp"], 85)
        code, _, err = self.run_cli("ustawienia", "--bezpiecznik", "70")
        self.assertEqual(code, 1)
        self.assertIn("80-95", err)

    def test_game_command(self):
        code, out, _ = self.run_cli("gra")
        self.assertEqual(code, 0)
        self.assertIn("Tryb gry:     gry, programy z Twojej listy i każde duże obciążenie", out)
        self.assertIn("nic nie wykryto", out)
        self.assertIn("pusta, dodaj program: nawiew gra --dodaj NAZWA", out)
        try:
            code, out, _ = self.run_cli("game", "--detect", "games", "--chlodzenie", "max",
                                        "--dodaj", "Blender", "--add", "obs", "--dodaj",
                                        "blender")
            self.assertEqual(code, 0)
            self.assertIn("Tryb gry:     gry i programy z Twojej listy", out)
            self.assertIn("Wentylatory:  Max na czas trybu gry", out)
            self.assertIn("Twoja lista:  Blender, obs", out)
            code, out, err = self.run_cli("--json", "gra", "--usun", "BLENDER.exe",
                                          "--remove", "steam")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["game_apps"], ["obs"])
            self.assertIn("„steam” nie ma na liście", err)
            code, _, err = self.run_cli("gra", "--dodaj", "/usr/bin/blender")
            self.assertEqual(code, 2)
            self.assertIn("bez ukośników", err)
            self.assertEqual(self.run_cli("gra", "--wykrywanie", "zawsze")[0], 2)
        finally:
            self.run_cli("gra", "--wykrywanie", "all", "--chlodzenie", "coolboost",
                         "--usun", "obs", "--usun", "Blender")
        self.assertEqual(json.loads(self.run_cli("--json", "gra")[1])["game_apps"], [])

    def test_usage_errors(self):
        self.assertEqual(self.run_cli("custom", "150")[0], 2)
        self.assertEqual(self.run_cli("custom", "abc")[0], 2)
        self.assertEqual(self.run_cli("turbo")[0], 2)

    def wait_for_history(self):
        for _ in range(200):
            if self.daemon.history.snapshot(time.time())["cpu_temp"]:
                return
            time.sleep(0.01)
        self.fail("usługa nie zebrała historii")

    def test_history_text(self):
        self.wait_for_history()
        code, out, _ = self.run_cli("historia")
        self.assertEqual(code, 0)
        self.assertIn("Ostatnie 30 minut, średnie z 5 s.", out)
        self.assertIn("najwyżej", out)
        self.assertIn("Przebieg", out)

    def test_history_csv_and_json(self):
        self.wait_for_history()
        code, out, _ = self.run_cli("historia", "--csv")
        self.assertEqual(code, 0)
        rows = out.splitlines()
        self.assertEqual(rows[0], chart.CSV_HEADER)
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(rows[-1].count(";"), 6)
        self.assertIn(rows[-1].split(";")[5], ("tak", "nie"))
        self.assertIn(rows[-1].split(";")[6], ("tak", "nie"))
        code, out, _ = self.run_cli("--json", "history")
        self.assertEqual(code, 0)
        snap = json.loads(out)
        self.assertEqual((snap["step"], snap["slots"]), (5, 360))

    def test_history_from_an_old_service(self):
        old = {"ok": False, "error": "Błędne żądanie: nieznane polecenie: 'history'"}
        with mock.patch.object(cli.Client, "request", return_value=old):
            code, out, err = self.run_cli("historia")
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("sudo systemctl restart nawiew", err)

    def test_service_down(self):
        code, _, err = cli.main(["--socket", "/nonexistent/x.sock"]), None, None
        self.assertEqual(code, 1)

    def test_diagnostics(self):
        lines = ["2026-12-24T00:20:40+01:00 nawiewd[1]: INFO Listening on /run/nawiew/nawiew.sock"]
        with mock.patch("nawiew.diagnostics.journal", return_value=lines):
            for name in ("diagnostyka", "diagnostics"):
                code, out, _ = self.run_cli(name)
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("Nawiew "))
                for part in ("Sterowniki:", "Stan usługi:", "symulator (bez sprzętu)",
                             "Dziennik usługi", lines[0]):
                    self.assertIn(part, out)

    def test_diagnostics_json(self):
        with mock.patch("nawiew.diagnostics.journal", return_value=["wpis"]):
            code, out, _ = self.run_cli("--json", "diagnostyka")
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(set(data), {"version", "model", "bios", "kernel", "drivers", "status",
                                     "journal"})
        self.assertEqual(data["status"]["backend"], "mock")
        self.assertEqual(data["journal"], ["wpis"])

    def test_diagnostics_without_the_service(self):
        out = io.StringIO()
        with mock.patch("nawiew.diagnostics.journal", return_value=None), \
                contextlib.redirect_stdout(out):
            code = cli.main(["--socket", "/nonexistent/x.sock", "diagnostyka"])
        self.assertEqual(code, 0)
        self.assertIn("Stan usługi: brak połączenia z usługą nawiew", out.getvalue())


def snapshot(**fields) -> dict:
    snap = {"step": 5, "slots": 360, "age": 1800,
            "cpu_temp": [], "gpu_temp": [], "cpu_rpm": [], "gpu_rpm": []}
    snap.update(fields)
    return snap


class HistoryFormatTests(unittest.TestCase):
    def test_table_and_trace(self):
        # 3 minutes: CPU peaks at 85°C two minutes ago, the GPU sensor drops out at the end
        cpu = [50.0] * 12 + [85.0] + [60.0] * 23
        gpu = [40.0] * 35 + [None]
        text = cli.format_history(snapshot(age=180, cpu_temp=cpu, gpu_temp=gpu,
                                           cpu_rpm=[1700] * 36, gpu_rpm=[5000] * 36))
        lines = text.splitlines()
        self.assertEqual(lines[0], "Ostatnie 30 minut, średnie z 5 s. Usługa zbiera dane od 3 min.")
        self.assertEqual(lines[2].split(), ["teraz", "najwyżej", "kiedy", "średnio"])
        self.assertEqual(lines[3].split(), ["CPU", "°C", "60", "85", "1", "min", "temu", "57"])
        self.assertEqual(lines[4].split(), ["GPU", "°C", "brak", "40", "5", "s", "temu", "40"])
        self.assertEqual(lines[6].split(), ["GPU", "obr./min", "5", "000", "5", "000", "teraz",
                                            "5", "000"])
        trace = {line[:14].strip(): line[14:44] for line in lines[9:13]}
        self.assertEqual(set(trace), {"CPU °C", "GPU °C", "CPU obr./min", "GPU obr./min"})
        self.assertTrue(all(len(t) == 30 for t in trace.values()))
        self.assertEqual(trace["CPU °C"][:27].strip(), "")      # nothing before the history
        self.assertEqual(trace["CPU °C"][27:], "▂▇▃")             # 50, the 85 peak, then 60
        self.assertIn("skala 0-6 000", lines[11])
        self.assertTrue(lines[13].strip().startswith("30 min temu"))
        self.assertTrue(lines[13].endswith("teraz"))
        self.assertEqual(lines[13].index("teraz"), 14 + 30 - 5)

    def test_peak_is_never_older_than_the_data(self):
        # seen on the laptop: 23 steps (110 s) of data, the peak in the first one
        for age in (110, 106):
            with self.subTest(age=age):
                lines = cli.format_history(snapshot(age=age, cpu_temp=[65.0] + [58.0] * 22,
                                                    gpu_temp=[45.0] * 23)).splitlines()
                self.assertTrue(lines[0].endswith("Usługa zbiera dane od 1 min."), lines[0])
                self.assertIn("1 min temu", lines[3])

    def test_failsafe_line(self):
        flags = [False] * 30 + [True] * 6
        text = cli.format_history(snapshot(age=180, cpu_temp=[50.0] * 36, failsafe=flags))
        self.assertIn("\nBezpiecznik włączył się raz, na 30 s. Działa teraz.\n", text)
        old = cli.format_history(snapshot(age=180, cpu_temp=[50.0] * 36))
        self.assertNotIn("Bezpiecznik", old)

    def test_full_window_omits_the_start(self):
        text = cli.format_history(snapshot(cpu_temp=[50.0] * 360))
        self.assertEqual(text.splitlines()[0], "Ostatnie 30 minut, średnie z 5 s.")
        self.assertIn("brak odczytu", text)

    def test_empty(self):
        self.assertIn("dopiero zaczęła", cli.format_history(snapshot(age=0)))



def game_status(**game) -> dict:
    info = {"active": True, "name": "Cyberpunk2077", "reason": "game", "since": 1000.0,
            "cooldown": None, "effect": "coolboost", **game}
    return {"mode": "auto", "game_detect": "all", "game_cooling": "coolboost",
            "game_apps": ["Blender"], "game": info, "time": 1000.0 + 12 * 60}


class GameFormatTests(unittest.TestCase):
    def test_playing(self):
        text = cli.format_game(game_status())
        self.assertIn("Teraz:        Cyberpunk2077 (gra), od 12 min", text)
        self.assertIn("Wentylatory:  CoolBoost na czas trybu gry", text)
        self.assertIn("Twoja lista:  Blender", text)

    def test_cooldown_and_other_reasons(self):
        text = cli.format_game(game_status(name="cc1plus", reason="load", cooldown=40))
        self.assertIn("cc1plus (duże obciążenie) już nie działa, tryb gry jeszcze 40 s", text)

    def test_custom_mode_is_left_alone(self):
        st = game_status(effect=None)
        st["mode"] = "custom"
        self.assertIn("bez zmian, bo wybrany jest tryb Custom", cli.format_game(st))
        st["mode"] = "auto"
        self.assertIn("CoolBoost, włączony na stałe", cli.format_game(st))

    def test_status_mentions_game_mode(self):
        st = {"backend_label": "symulator", "mode": "auto", "custom": {"cpu": 50, "gpu": 50},
              "coolboost_active_engine": "hardware", "failsafe_temp": 90,
              "failsafe_active": False, "sys_temp": None, "error": None,
              "cpu": {"temp": 70, "rpm": 3000, "duty": None, "mode": "auto"},
              "gpu": {"temp": 60, "rpm": 3100, "duty": None, "mode": "auto"},
              "game": game_status(cooldown=15)["game"]}
        self.assertIn("Tryb gry:     Cyberpunk2077, wentylatory CoolBoost, jeszcze 15 s "
                      "po zakończeniu", cli.format_status(st))
        st["game"] = {"active": False}
        self.assertNotIn("Tryb gry", cli.format_status(st))


if __name__ == "__main__":
    unittest.main()
