"""History of temperatures and fan speeds kept by nawiewd."""

import asyncio
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401
from tests.test_daemon import DaemonTestCase

from nawiew import protocol, state
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.hardware import FanMode, MockBackend
from nawiew.history import FIELDS, History


def status(cpu_temp=50.0, gpu_temp=40.0, cpu_rpm=2000, gpu_rpm=2500, failsafe=False,
           game=None) -> dict:
    out = {"cpu": {"temp": cpu_temp, "rpm": cpu_rpm}, "gpu": {"temp": gpu_temp, "rpm": gpu_rpm},
           "failsafe_active": failsafe}
    if game is not None:
        out["game"] = {"active": game, "name": "Celeste" if game else None}
    return out


class HistoryTests(unittest.TestCase):
    def test_empty_history(self):
        snap = History(step=5, keep=60).snapshot(1000.0)
        self.assertEqual(snap["step"], 5)
        self.assertEqual(snap["slots"], 12)
        self.assertEqual(snap["age"], 0)
        for field in FIELDS:
            self.assertEqual(snap[field], [])

    def test_samples_in_one_step_are_averaged(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.0, cpu_rpm=2000), 1000.0)
        h.add(status(cpu_temp=60.0, cpu_rpm=3000), 1001.0)
        snap = h.snapshot(1002.0)
        self.assertEqual(snap["cpu_temp"], [55.0])
        self.assertEqual(snap["cpu_rpm"], [2500])
        self.assertEqual(snap["gpu_temp"], [40.0])

    def test_lists_end_at_the_current_step(self):
        h = History(step=5, keep=60)
        for t in range(1000, 1015):          # three steps: 1000-1004, 1005-1009, 1010-1014
            h.add(status(cpu_temp=float(t - 1000)), float(t))
        snap = h.snapshot(1014.5)
        self.assertEqual(snap["cpu_temp"], [2.0, 7.0, 12.0])
        self.assertEqual(snap["age"], 14)

    def test_a_step_without_its_first_tick_yet_is_not_a_gap(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.0), 1004.0)
        h.add(status(cpu_temp=52.0), 1004.9)
        snap = h.snapshot(1005.3)            # 1005-1009 has begun, no reading in it yet
        self.assertEqual(snap["cpu_temp"], [51.0])
        h.add(status(cpu_temp=60.0), 1005.5)
        self.assertEqual(h.snapshot(1005.6)["cpu_temp"], [51.0, 60.0])

    def test_missing_steps_become_gaps(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.0), 1000.0)
        h.add(status(cpu_temp=70.0), 1017.0)  # 1005-1014 missing (laptop asleep)
        snap = h.snapshot(1018.0)
        self.assertEqual(snap["cpu_temp"], [50.0, None, None, 70.0])

    def test_steps_with_nothing_new_still_move_the_end(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.0), 1000.0)
        snap = h.snapshot(1011.0)
        self.assertEqual(snap["cpu_temp"], [50.0, None, None])

    def test_keeps_only_the_window(self):
        h = History(step=5, keep=60)
        for t in range(0, 300, 5):
            h.add(status(cpu_temp=float(t)), float(t))
        snap = h.snapshot(299.0)
        self.assertEqual(len(snap["cpu_temp"]), 12)
        self.assertEqual(snap["cpu_temp"][0], 240.0)
        self.assertEqual(snap["cpu_temp"][-1], 295.0)
        self.assertLessEqual(len(h._samples), 12)

    def test_missing_sensor_is_a_gap_not_a_zero(self):
        h = History(step=5, keep=60)
        h.add(status(gpu_temp=None, gpu_rpm=None), 1000.0)
        snap = h.snapshot(1001.0)
        self.assertEqual(snap["gpu_temp"], [None])
        self.assertEqual(snap["gpu_rpm"], [None])
        h.add({"cpu": None, "gpu": {}}, 1002.0)
        self.assertEqual(h.snapshot(1003.0)["cpu_temp"], [50.0])

    def test_clock_going_back_starts_over(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.0), 1000.0)
        h.add(status(cpu_temp=60.0), 900.0)
        snap = h.snapshot(901.0)
        self.assertEqual(snap["cpu_temp"], [60.0])
        self.assertEqual(snap["age"], 1)

    def test_one_second_of_failsafe_marks_the_whole_step(self):
        h = History(step=5, keep=60)
        for t in range(1000, 1015):
            h.add(status(failsafe=t == 1007), float(t))
        self.assertEqual(h.snapshot(1014.0)["failsafe"], [False, True, False])

    def test_status_without_failsafe_is_a_gap(self):
        h = History(step=5, keep=60)
        h.add({"cpu": {"temp": 50.0, "rpm": 2000}}, 1000.0)
        self.assertEqual(h.snapshot(1000.0)["failsafe"], [None])

    def test_one_second_of_game_mode_marks_the_whole_step(self):
        h = History(step=5, keep=60)
        for t in range(1000, 1015):
            h.add(status(game=t in (1005, 1006)), float(t))
        self.assertEqual(h.snapshot(1014.0)["game"], [False, True, False])

    def test_status_from_a_service_without_game_mode_is_a_gap(self):
        h = History(step=5, keep=60)
        h.add(status(), 1000.0)
        h.add({**status(), "game": "zepsute"}, 1001.0)
        self.assertEqual(h.snapshot(1001.0)["game"], [None])

    def test_values_are_rounded_for_the_wire(self):
        h = History(step=5, keep=60)
        h.add(status(cpu_temp=50.04, cpu_rpm=2000), 1000.0)
        h.add(status(cpu_temp=50.11, cpu_rpm=2001), 1001.0)
        snap = h.snapshot(1002.0)
        self.assertEqual(snap["cpu_temp"], [50.1])
        self.assertIsInstance(snap["cpu_rpm"][0], int)

    def test_half_hour_reply_fits_comfortably(self):
        h = History()
        for t in range(0, 1800):
            h.add(status(cpu_temp=55.55 + t % 7, gpu_temp=44.44, cpu_rpm=4321, gpu_rpm=5432), float(t))
        line = protocol.encode({"ok": True, "history": h.snapshot(1799.5)})
        self.assertEqual(len(json.loads(line)["history"]["cpu_temp"]), 360)
        self.assertLess(len(line), 16 * 1024)


def filled(start=1000, seconds=30, step=5, keep=60) -> History:
    """Six steps, 1000-1029, with cpu_temp equal to the second it was read in."""
    h = History(step=step, keep=keep)
    for t in range(start, start + seconds):
        h.add(status(cpu_temp=float(t - start)), float(t))
    return h


class SavedHistoryTests(unittest.TestCase):
    def test_round_trip_keeps_values_and_leaves_a_gap_for_the_downtime(self):
        data = json.loads(json.dumps(filled().dump()))
        h = History(step=5, keep=60)
        self.assertEqual(h.load(data, 1040.0), 6)
        snap = h.snapshot(1040.0)
        self.assertEqual(snap["cpu_temp"], [2.0, 7.0, 12.0, 17.0, 22.0, 27.0, None, None, None])
        self.assertEqual(snap["failsafe"][:6], [False] * 6)
        self.assertEqual(snap["age"], 40)

    def test_new_readings_continue_after_the_restored_ones(self):
        h = History(step=5, keep=60)
        h.load(filled().dump(), 1031.0)
        h.add(status(cpu_temp=90.0), 1031.0)
        h.add(status(cpu_temp=91.0), 1036.0)
        self.assertEqual(h.snapshot(1036.5)["cpu_temp"][-3:], [27.0, 90.0, 91.0])

    def test_a_restored_step_gives_way_to_new_readings_of_the_same_step(self):
        old = History(step=5, keep=60)
        old.add(status(cpu_temp=50.0), 1000.0)
        old.add(status(cpu_temp=52.0), 1001.0)   # the service stops at 1001.5
        h = History(step=5, keep=60)
        h.load(old.dump(), 1003.0)
        h.add(status(cpu_temp=60.0), 1003.0)     # back within the same step
        self.assertEqual(h.snapshot(1003.5)["cpu_temp"], [60.0])
        h.add(status(cpu_temp=70.0), 1005.0)     # the step is flushed
        self.assertEqual(h.snapshot(1005.5)["cpu_temp"], [60.0, 70.0])
        self.assertEqual([b for b, _ in h._samples], [200])    # one entry per step
        self.assertEqual(h.dump()["samples"][0], [200, [60.0, 40.0, 2000, 2500, False, None]])

    def test_steps_older_than_the_window_are_dropped(self):
        data = filled().dump()                   # steps 200-205, window of 12
        h = History(step=5, keep=60)
        self.assertEqual(h.load(data, 1080.0), 1)
        self.assertEqual(h.snapshot(1080.0)["cpu_temp"][0], 27.0)
        h = History(step=5, keep=60)
        self.assertEqual(h.load(data, 1085.0), 0)
        self.assertEqual(h.snapshot(1085.0)["age"], 0)

    def test_steps_from_the_future_mean_the_clock_went_back(self):
        h = History(step=5, keep=60)
        self.assertEqual(h.load(filled().dump(), 1010.0), 0)
        self.assertEqual(h.snapshot(1010.0)["cpu_temp"], [])

    def test_fields_are_matched_by_name(self):
        data = filled().dump()
        data["fields"] = ["cpu_temp", "gpu_temp", "cpu_rpm", "gpu_rpm", "fan_x", "fan_y"]
        h = History(step=5, keep=60)
        self.assertEqual(h.load(data, 1030.0), 6)
        snap = h.snapshot(1030.0)
        self.assertEqual(snap["cpu_temp"][0], 2.0)
        self.assertEqual(snap["failsafe"], [None] * 6)
        self.assertEqual(snap["game"], [None] * 6)

    def test_a_file_saved_by_1_0_6_has_no_game_mode(self):
        h = History(step=5, keep=60)
        for t in range(1000, 1030):
            h.add(status(cpu_temp=float(t - 1000), game=True), float(t))
        data = h.dump()
        data["fields"] = data["fields"][:5]
        data["samples"] = [[b, values[:5]] for b, values in data["samples"]]
        restored = History(step=5, keep=60)
        self.assertEqual(restored.load(data, 1030.0), 6)
        snap = restored.snapshot(1030.0)
        self.assertEqual(snap["failsafe"], [False] * 6)
        self.assertEqual(snap["game"], [None] * 6)

    def test_game_mode_survives_a_restart(self):
        h = History(step=5, keep=60)
        for t in range(1000, 1030):
            h.add(status(game=1010 <= t < 1020), float(t))
        restored = History(step=5, keep=60)
        restored.load(json.loads(json.dumps(h.dump())), 1030.0)
        self.assertEqual(restored.snapshot(1030.0)["game"], [False, False, True, True, False, False])

    def test_a_bad_age_falls_back_to_the_oldest_step(self):
        data = filled().dump()
        data["first"] = "wczoraj"
        h = History(step=5, keep=60)
        h.load(data, 1040.0)
        self.assertEqual(h.snapshot(1040.0)["age"], 40)

    def test_malformed_data_is_ignored_as_a_whole(self):
        good = filled().dump()

        def broken(**changes):
            data = json.loads(json.dumps(good))
            data.update(changes)
            return data

        samples = good["samples"]
        cases = [
            None, [], "x", broken(format=2), broken(step=10), broken(fields="cpu_temp"),
            broken(fields=[1, 2, 3, 4, 5]), broken(samples={}),
            broken(samples=[[200, [1.0, 2.0]]]),                       # too few values
            broken(samples=[[True, samples[0][1]]]),                   # bool as a step
            broken(samples=[[201, samples[0][1]], [200, samples[1][1]]]),   # out of order
            broken(samples=[[200, ["50", 40.0, 2000, 2500, False, None]]]),
            broken(samples=[[200, [True, 40.0, 2000, 2500, False, None]]]),
            broken(samples=[[200, [float("nan"), 40.0, 2000, 2500, False, None]]]),
            broken(samples=[[200, [50.0, 40.0, 2000, 2500, 1, None]]]),     # failsafe must be bool
            broken(samples=[[200, [50.0, 40.0, 2000, 2500, False, 1]]]),    # game too
        ]
        for data in cases:
            with self.subTest(data=data):
                h = History(step=5, keep=60)
                self.assertEqual(h.load(data, 1030.0), 0)
                self.assertEqual(h.snapshot(1030.0)["cpu_temp"], [])


class HistoryFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "history.json"

    def test_save_then_restore_removes_the_file(self):
        filled().save(self.path)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o644)
        self.assertEqual(os.listdir(self.tmp.name), ["history.json"])   # no temporary leftovers
        h = History(step=5, keep=60)
        self.assertEqual(h.restore(self.path, 1030.0), 6)
        self.assertFalse(self.path.exists())
        self.assertEqual(h.snapshot(1030.0)["cpu_temp"][-1], 27.0)

    def test_missing_file_is_a_fresh_start(self):
        self.assertEqual(History().restore(self.path, 1030.0), 0)

    def test_unreadable_contents_are_removed(self):
        for raw in (b"{nie json", b"\xff\xfe", b" " * (2 << 20), b"[" * 200_000):
            with self.subTest(raw=raw[:10]):
                self.path.write_bytes(raw)
                with self.assertLogs("nawiew.history", "WARNING"):
                    self.assertEqual(History().restore(self.path, 1030.0), 0)
                self.assertFalse(self.path.exists())

    def test_file_survives_a_crash_while_saving(self):
        filled().save(self.path)
        h = filled()
        h.dump = lambda: {"bad": object()}     # json.dumps fails half way
        with self.assertRaises(TypeError):
            h.save(self.path)
        self.assertEqual(History(step=5, keep=60).restore(self.path, 1030.0), 6)
        self.assertEqual(os.listdir(self.tmp.name), [])


class ProtocolTests(unittest.TestCase):
    def test_history_is_a_read_command(self):
        self.assertIn("history", protocol.READ_COMMANDS)
        self.assertEqual(protocol.validate_request({"cmd": "history", "id": 3}),
                         {"cmd": "history", "range": "recent"})
        self.assertEqual(protocol.validate_request({"cmd": "history", "range": "day"}),
                         {"cmd": "history", "range": "day"})
        for bad in ({"cmd": "history", "minutes": 5}, {"cmd": "history", "range": "week"},
                    {"cmd": "history", "range": 1}):
            with self.assertRaises(protocol.ProtocolError):
                protocol.validate_request(bad)


class DaemonHistoryTests(DaemonTestCase):
    async def test_history_command_returns_samples(self):
        self.daemon.history = History(step=0.05, keep=10)
        self.mock.temps["cpu"] = 77.0
        for _ in range(100):
            reply = await self.send({"cmd": "history", "id": 1})
            if len([v for v in reply["history"]["cpu_temp"] if v is not None]) >= 3:
                break
            await asyncio.sleep(0.05)
        self.assertTrue(reply["ok"])
        self.assertIn("status", reply)
        values = [v for v in reply["history"]["cpu_temp"] if v is not None]
        self.assertGreaterEqual(len(values), 3)
        self.assertEqual(values[-1], 77.0)

    async def test_history_records_the_failsafe(self):
        self.daemon.history = History(step=0.05, keep=10)
        self.mock.temps["cpu"] = 97.0          # above the default 90 degC threshold
        for _ in range(100):
            reply = await self.send({"cmd": "history"})
            if True in reply["history"]["failsafe"]:
                break
            await asyncio.sleep(0.05)
        self.assertTrue(reply["status"]["failsafe_active"])
        self.assertIn(True, reply["history"]["failsafe"])
        self.assertTrue(all(isinstance(f, bool) for f in reply["history"]["failsafe"] if f is not None))

    async def test_history_needs_no_admin_rights(self):
        self.allow = False
        reply = await self.send({"cmd": "history"})
        self.assertTrue(reply["ok"])


class DaemonRestartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.mock = MockBackend()
        self.mock.freeze = True
        self.mock.temps["cpu"] = 66.0

    async def asyncTearDown(self):
        self.tmp.cleanup()

    def make(self, name: str) -> Daemon:
        controller = Controller(self.mock, state.Settings(), self.base / "state.json")
        return Daemon(controller, self.base / f"{name}.sock", lambda *_: True, interval=0.05,
                      history=History(step=0.05, keep=60),
                      history_path=self.base / "history.json")

    async def test_history_survives_a_restart(self):
        first = self.make("a")
        task = asyncio.create_task(first.run())
        for _ in range(200):
            await asyncio.sleep(0.02)
            if len([v for v in first.history.snapshot(1e18)["cpu_temp"] if v]) >= 3:
                break
        first.stop()
        await asyncio.wait_for(task, 5)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        self.assertTrue((self.base / "history.json").exists())

        self.mock.temps["cpu"] = 44.0
        second = self.make("b")
        task = asyncio.create_task(second.run())
        try:
            for _ in range(100):
                if (self.base / "b.sock").exists():
                    break
                await asyncio.sleep(0.01)
            reader, writer = await asyncio.open_unix_connection(str(self.base / "b.sock"))
            writer.write(protocol.encode({"cmd": "history"}))
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), 5)
            writer.close()
            values = [v for v in json.loads(line)["history"]["cpu_temp"] if v is not None]
            self.assertGreaterEqual(values.count(66.0), 3)
            self.assertEqual(values[0], 66.0)
            self.assertFalse((self.base / "history.json").exists())
        finally:
            second.stop()
            await asyncio.wait_for(task, 5)

    async def test_a_restore_error_does_not_stop_the_service(self):
        daemon = self.make("d")
        daemon.history.restore = lambda *_: 1 / 0
        task = asyncio.create_task(daemon.run())
        with self.assertLogs("nawiewd", "ERROR"):
            for _ in range(100):
                if (self.base / "d.sock").exists():
                    break
                await asyncio.sleep(0.01)
        self.assertTrue((self.base / "d.sock").exists())
        daemon.stop()
        await asyncio.wait_for(task, 5)

    async def test_without_a_path_nothing_is_written(self):
        controller = Controller(self.mock, state.Settings(), self.base / "state.json")
        daemon = Daemon(controller, self.base / "c.sock", lambda *_: True, interval=0.05)
        task = asyncio.create_task(daemon.run())
        await asyncio.sleep(0.2)
        daemon.stop()
        await asyncio.wait_for(task, 5)
        self.assertEqual(sorted(os.listdir(self.base)), [])


if __name__ == "__main__":
    unittest.main()
