"""History of temperatures and fan speeds kept by nawiewd."""

import asyncio
import json
import unittest

from tests import helpers  # noqa: F401
from tests.test_daemon import DaemonTestCase

from nawiew import protocol
from nawiew.history import FIELDS, History


def status(cpu_temp=50.0, gpu_temp=40.0, cpu_rpm=2000, gpu_rpm=2500, failsafe=False) -> dict:
    return {"cpu": {"temp": cpu_temp, "rpm": cpu_rpm}, "gpu": {"temp": gpu_temp, "rpm": gpu_rpm},
            "failsafe_active": failsafe}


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


class ProtocolTests(unittest.TestCase):
    def test_history_is_a_read_command(self):
        self.assertIn("history", protocol.READ_COMMANDS)
        self.assertEqual(protocol.validate_request({"cmd": "history", "id": 3}), {"cmd": "history"})
        with self.assertRaises(protocol.ProtocolError):
            protocol.validate_request({"cmd": "history", "minutes": 5})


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


if __name__ == "__main__":
    unittest.main()
