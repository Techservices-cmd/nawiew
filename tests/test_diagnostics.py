"""Debugging report shown in the About dialog. Pure logic: no GTK needed."""

import json
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (adds src/ to sys.path)

from nawiew import __version__, diagnostics


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dmi = Path(self.tmp.name)
        (self.dmi / "product_name").write_text("Nitro AN515-45\n")
        (self.dmi / "bios_version").write_text("V1.14\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_header_has_what_the_issue_form_asks_for(self):
        text = diagnostics.report(None, "GTK 4.22.0, libadwaita 1.9.0",
                                  dmi=self.dmi, kernel="7.0.0-48-generic")
        self.assertEqual(text.splitlines()[:5], [
            f"Nawiew {__version__}",
            "Model: Nitro AN515-45",
            "BIOS: V1.14",
            "Jądro: 7.0.0-48-generic",
            "GTK 4.22.0, libadwaita 1.9.0",
        ])

    def test_status_is_readable_json_with_polish_letters(self):
        status = {"mode": "auto", "backend_label": "acer_wmi (sterownik z jądra)",
                  "cpu": {"temp": 49.0, "rpm": 1714}}
        text = diagnostics.report(status, dmi=self.dmi, kernel="k")
        self.assertIn("sterownik z jądra", text)
        body = text.split("Stan usługi:\n", 1)[1]
        self.assertEqual(json.loads(body), status)

    def test_without_the_service_says_so(self):
        text = diagnostics.report(None, dmi=self.dmi, kernel="k")
        self.assertIn("Stan usługi: brak połączenia z usługą nawiew", text)

    def test_missing_dmi_files_read_as_unknown(self):
        text = diagnostics.report(None, dmi=self.dmi / "nie-ma", kernel="k")
        self.assertIn("Model: nieznany", text)
        self.assertIn("BIOS: nieznany", text)

    def test_toolkit_line_is_optional(self):
        lines = diagnostics.report(None, dmi=self.dmi, kernel="k").splitlines()
        self.assertEqual(lines[3], "Jądro: k")
        self.assertEqual(lines[4], "")

    def test_uses_the_running_kernel_by_default(self):
        import os
        text = diagnostics.report(None, dmi=self.dmi)
        self.assertIn(f"Jądro: {os.uname().release}", text)


if __name__ == "__main__":
    unittest.main()
