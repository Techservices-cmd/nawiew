"""Desktop notification rules for the failsafe. Pure logic: no GTK needed."""

import subprocess
import sys
import unittest

from tests import helpers  # noqa: F401  (adds src/ to sys.path)

from nawiew.gui import alerts


def status(active: bool, cpu: float | None = 70.0, gpu: float | None = 60.0,
           limit: int = 90) -> dict:
    return {"failsafe_active": active, "failsafe_temp": limit,
            "cpu": {"temp": cpu}, "gpu": {"temp": gpu}}


class FailsafeChangeTests(unittest.TestCase):
    def test_trip_is_reported_once(self):
        self.assertEqual(alerts.failsafe_change(status(False), status(True)), "started")
        self.assertIsNone(alerts.failsafe_change(status(True), status(True)))

    def test_release_is_reported_once(self):
        self.assertEqual(alerts.failsafe_change(status(True), status(False)), "ended")
        self.assertIsNone(alerts.failsafe_change(status(False), status(False)))

    def test_first_status_counts_as_a_change_only_when_active(self):
        self.assertEqual(alerts.failsafe_change(None, status(True)), "started")
        self.assertIsNone(alerts.failsafe_change(None, status(False)))

    def test_missing_field_reads_as_inactive(self):
        self.assertIsNone(alerts.failsafe_change({}, {}))
        self.assertEqual(alerts.failsafe_change({}, status(True)), "started")


class FailsafeNoticeTests(unittest.TestCase):
    def test_names_the_hot_chips_and_the_release_point(self):
        title, body = alerts.failsafe_notice(status(True, cpu=91.4, gpu=72.0, limit=90))
        self.assertEqual(title, "Bezpiecznik: wentylatory na maksimum")
        self.assertEqual(body, "CPU 91°C, GPU 72°C. Zwykła praca wróci poniżej 80°C.")

    def test_release_point_follows_the_threshold(self):
        _title, body = alerts.failsafe_notice(status(True, limit=85))
        self.assertIn("poniżej 75°C", body)

    def test_skips_a_missing_sensor(self):
        _title, body = alerts.failsafe_notice(status(True, cpu=92.0, gpu=None))
        self.assertEqual(body, "CPU 92°C. Zwykła praca wróci poniżej 80°C.")
        _title, body = alerts.failsafe_notice(status(True, cpu=None, gpu=None))
        self.assertEqual(body, "Zwykła praca wróci poniżej 80°C.")

    def test_text_follows_the_project_typography(self):
        title, body = alerts.failsafe_notice(status(True))
        for text in (title, body):
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


class NoGtkTests(unittest.TestCase):
    def test_module_does_not_load_gtk(self):
        # CI runs without PyGObject; the rules must stay importable there.
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import nawiew.gui.alerts; "
                "print('gi' in sys.modules)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(helpers.SRC)],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "False")


if __name__ == "__main__":
    unittest.main()
