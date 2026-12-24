"""A fan that reads 0 rpm although it should spin: the warning and the notification."""

import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401

from nawiew import state
from nawiew.controller import NO_SENSORS, STALL_DUTY, STALL_SECONDS, Controller, stall_text
from nawiew.gui import alerts
from nawiew.hardware import MockBackend


class StallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 0.0
        self.mock = MockBackend(clock=lambda: self.now, hw_coolboost=True)
        self.mock.freeze = True

    def ctl(self, **kw) -> Controller:
        return Controller(self.mock, state.Settings(**kw), Path(self.tmp.name) / "s.json",
                          clock=lambda: self.now)

    def tick(self, c: Controller, seconds: int = 1) -> dict:
        st = None
        for _ in range(seconds):
            self.now += 1.0
            st = c.tick()
        return st

    def test_a_stuck_fan_is_reported_after_twenty_seconds_and_cleared_when_it_spins(self):
        c = self.ctl(mode="custom", cpu=60, gpu=60)
        self.tick(c, 3)
        self.mock.stuck = {"cpu"}
        with self.assertNoLogs("nawiew.controller", "ERROR"):
            st = self.tick(c, STALL_SECONDS)
        self.assertEqual(st["fans_stalled"], [])
        self.assertIsNone(st["error"])
        with self.assertLogs("nawiew.controller", "ERROR") as logs:
            st = self.tick(c, 2)
        self.assertEqual(len(logs.records), 1)            # said once, not every second
        self.assertEqual(st["fans_stalled"], ["cpu"])
        self.assertEqual(st["error"], "Wentylator CPU stoi, choć powinien kręcić się z mocą 60%. "
                         "Sprawdź, czy nic go nie blokuje, i wyczyść wloty powietrza. "
                         "Bezpiecznik dalej pilnuje temperatury.")
        self.mock.stuck = set()
        with self.assertLogs("nawiew.controller", "WARNING"):
            st = self.tick(c)
        self.assertEqual((st["fans_stalled"], st["error"]), ([], None))

    def test_a_short_stop_is_not_a_stall(self):
        c = self.ctl(mode="custom", cpu=60, gpu=60)
        self.tick(c, 3)
        self.mock.stuck = {"gpu"}
        self.tick(c, STALL_SECONDS - 5)
        self.mock.stuck = set()
        self.tick(c)
        self.mock.stuck = {"gpu"}
        st = self.tick(c, STALL_SECONDS - 5)               # the count starts again
        self.assertEqual(st["fans_stalled"], [])

    def test_low_power_may_stand_still(self):
        c = self.ctl(mode="custom", cpu=STALL_DUTY - 1, gpu=STALL_DUTY - 1)
        self.tick(c, 3)
        self.mock.stuck = {"cpu", "gpu"}
        st = self.tick(c, STALL_SECONDS + 5)
        self.assertEqual(st["fans_stalled"], [])

    def test_auto_belongs_to_the_firmware(self):
        c = self.ctl(mode="auto")
        self.tick(c, 3)
        self.mock.duties = {"cpu": 80, "gpu": 80}        # what pwm reads in Auto means little
        self.mock.stuck = {"cpu"}
        st = self.tick(c, STALL_SECONDS * 2)
        self.assertEqual(st["fans_stalled"], [])

    def test_software_coolboost_is_checked(self):
        self.mock.hw_coolboost = False
        self.mock.temps.update(cpu=80.0, gpu=75.0)
        c = self.ctl(mode="auto", coolboost=True)
        self.tick(c, 3)
        self.mock.stuck = {"cpu"}
        with self.assertLogs("nawiew.controller", "ERROR"):
            st = self.tick(c, STALL_SECONDS + 2)
        self.assertEqual(st["coolboost_active_engine"], "software")
        self.assertEqual(st["fans_stalled"], ["cpu"])

    def test_max_counts_as_full_power_and_both_fans_get_one_sentence(self):
        c = self.ctl(mode="max")
        self.tick(c, 3)
        self.mock.stuck = {"cpu", "gpu"}
        with self.assertLogs("nawiew.controller", "ERROR"):
            st = self.tick(c, STALL_SECONDS + 2)
        self.assertEqual(st["fans_stalled"], ["cpu", "gpu"])
        self.assertTrue(st["error"].startswith("Wentylatory CPU i GPU stoją"))
        self.assertIn("nic ich nie blokuje", st["error"])

    def test_a_driver_that_never_shows_a_spinning_fan_is_not_trusted(self):
        self.mock.stuck = {"cpu", "gpu"}
        c = self.ctl(mode="max")
        st = self.tick(c, STALL_SECONDS * 3)
        self.assertEqual(st["fans_stalled"], [])

    def test_a_fan_dead_from_the_start_is_found_when_the_other_one_spins(self):
        self.mock.stuck = {"gpu"}
        c = self.ctl(mode="custom", cpu=70, gpu=70)
        with self.assertLogs("nawiew.controller", "ERROR"):
            st = self.tick(c, STALL_SECONDS + 2)
        self.assertEqual(st["fans_stalled"], ["gpu"])

    def test_other_errors_come_first(self):
        c = self.ctl(mode="custom", cpu=60, gpu=60)
        self.tick(c, 3)
        self.mock.stuck = {"cpu"}
        with self.assertLogs("nawiew.controller", "ERROR"):
            self.tick(c, STALL_SECONDS + 2)
        self.mock.fail_writes = True
        c.set_custom(65, 65)
        with self.assertLogs("nawiew.controller", "ERROR"):
            st = self.tick(c)
        self.assertTrue(st["error"].startswith("Błąd zapisu do sterownika"), st["error"])
        self.assertEqual(st["fans_stalled"], ["cpu"])

    def test_firmware_taking_over_ends_the_check(self):
        c = self.ctl(mode="custom", cpu=60, gpu=60)
        self.tick(c, 3)
        self.mock.stuck = {"cpu"}
        with self.assertLogs("nawiew.controller", "ERROR"):
            self.tick(c, STALL_SECONDS + 2)
        self.mock.fail_sensors = True                    # no temperature: back to Auto
        with self.assertLogs("nawiew.controller", "WARNING") as logs:
            st = self.tick(c, 6)
        self.assertIn("no longer checked", logs.output[-1])
        self.assertEqual((st["error"], st["fans_stalled"]), (NO_SENSORS, []))

    def test_text_typography(self):
        for text in (stall_text({"cpu": 55}), stall_text({"cpu": 55, "gpu": 70})):
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


class StallNoticeTests(unittest.TestCase):
    def test_change(self):
        none, cpu, both = ({"fans_stalled": f} for f in ([], ["cpu"], ["cpu", "gpu"]))
        self.assertEqual(alerts.stall_change(none, cpu), "started")
        self.assertEqual(alerts.stall_change(None, cpu), "started")
        self.assertEqual(alerts.stall_change(cpu, both), "started")     # one more fan
        self.assertIsNone(alerts.stall_change(cpu, cpu))
        self.assertIsNone(alerts.stall_change(both, cpu))                # one recovered, one not
        self.assertEqual(alerts.stall_change(cpu, none), "ended")
        self.assertIsNone(alerts.stall_change({}, {}))                   # an older service

    def test_notice(self):
        title, body = alerts.stall_notice({"fans_stalled": ["gpu"]})
        self.assertEqual(title, "Wentylator GPU stoi")
        self.assertEqual(body, "Powinien się kręcić, a czujnik pokazuje 0 obr./min. Sprawdź, "
                         "czy nic go nie blokuje. Bezpiecznik dalej pilnuje temperatury.")
        title, body = alerts.stall_notice({"fans_stalled": ["cpu", "gpu"]})
        self.assertEqual(title, "Wentylatory CPU i GPU stoją")
        self.assertIn("nic ich nie blokuje", body)
        for text in (title, body):
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


if __name__ == "__main__":
    unittest.main()
