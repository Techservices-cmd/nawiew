"""Debugging report shown in the About dialog. Pure logic: no GTK needed."""

import json
import subprocess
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


class DriverTests(unittest.TestCase):
    """The lines that tell why the service does or does not find the fans."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sys = Path(self.tmp.name) / "sys"
        self.etc = Path(self.tmp.name) / "etc"

    def put(self, path: str, data) -> None:
        f = self.sys / path
        f.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            f.write_bytes(data)
        else:
            f.write_text(data)

    def test_a_working_laptop(self):
        for n, name in ((0, "ACAD"), (10, "amdgpu"), (5, "acer"), (2, "BAT1")):
            self.put(f"class/hwmon/hwmon{n}/name", name + "\n")
        self.put("module/acer_wmi/parameters/force_caps", "6182\n")
        self.put("firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c",
                 bytes([6, 0, 0, 0, 1]))
        conf = self.etc / "modprobe.d" / "nawiew-acer-wmi.conf"
        conf.parent.mkdir(parents=True)
        conf.write_text("# komentarz\n\noptions acer_wmi force_caps=6182\n")
        self.assertEqual(diagnostics.drivers(self.sys, self.etc), {
            "hwmon": "ACAD (hwmon0), BAT1 (hwmon2), acer (hwmon5), amdgpu (hwmon10)",
            "acer_wmi": "załadowany, force_caps=6182",
            "acer_nitro_fan": "niezaładowany",
            "modprobe": "options acer_wmi force_caps=6182",
            "secure_boot": "włączony",
        })

    def test_the_dkms_module_reports_its_version(self):
        self.put("module/acer_nitro_fan/version", "1.0.4\n")
        self.put("module/acer_wmi/parameters/force_caps", "-1\n")
        found = diagnostics.drivers(self.sys, self.etc)
        self.assertEqual(found["acer_nitro_fan"], "załadowany, wersja 1.0.4")
        self.assertEqual(found["acer_wmi"], "załadowany, force_caps=-1")

    def test_nothing_found(self):
        self.put("class/hwmon/hwmon0/temp1_input", "1000\n")      # no name file
        self.put("firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c",
                 bytes([6, 0, 0, 0, 0]))
        self.assertEqual(diagnostics.drivers(self.sys, self.etc), {
            "hwmon": "brak",
            "acer_wmi": "niezaładowany",
            "acer_nitro_fan": "niezaładowany",
            "modprobe": "brak pliku",
            "secure_boot": "wyłączony",
        })

    def test_unreadable_secure_boot_is_unknown(self):
        self.put("firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c", b"\x06")
        self.assertEqual(diagnostics.drivers(self.sys, self.etc)["secure_boot"], "nieznany")
        self.assertEqual(diagnostics.drivers(self.sys / "nie-ma", self.etc)["secure_boot"],
                         "nieznany")

    def test_report_lists_drivers_before_the_status(self):
        self.put("class/hwmon/hwmon5/name", "acer\n")
        text = diagnostics.report({"mode": "auto"}, dmi=self.sys, kernel="k",
                                  sys_root=self.sys, etc=self.etc)
        drivers = text.split("Sterowniki:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(drivers.splitlines(), [
            "  czujniki hwmon: acer (hwmon5)",
            "  acer_wmi: niezaładowany",
            "  acer_nitro_fan: niezaładowany",
            "  /etc/modprobe.d/nawiew-acer-wmi.conf: brak pliku",
            "  Secure Boot: nieznany",
        ])
        self.assertLess(text.index("Sterowniki:"), text.index("Stan usługi:"))

    def test_report_has_no_host_name(self):
        import socket
        text = diagnostics.report(None, dmi=self.sys, kernel="k", sys_root=self.sys, etc=self.etc,
                                  journal=["2026-12-24T00:20:40+01:00 nawiewd[1]: INFO Listening"])
        self.assertNotIn(socket.gethostname(), text)


class JournalTests(unittest.TestCase):
    def fake(self, stdout="", exc=None):
        calls = []

        def run(cmd, **kw):
            calls.append((cmd, kw))
            if exc:
                raise exc
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        return run, calls

    def test_asks_for_this_boot_without_the_host_name(self):
        run, calls = self.fake("2026-12-24T00:20:40+01:00 nawiewd[1]: INFO Listening\n\n")
        self.assertEqual(diagnostics.journal(run), ["2026-12-24T00:20:40+01:00 nawiewd[1]: INFO Listening"])
        cmd, kw = calls[0]
        for arg in ("-u", "nawiew", "-b", "--no-hostname", "--no-pager", "-q"):
            self.assertIn(arg, cmd)
        self.assertEqual(cmd[cmd.index("-n") + 1], str(diagnostics.JOURNAL_LINES))
        self.assertTrue(kw.get("timeout"))

    def test_failures_give_none(self):
        for exc in (FileNotFoundError("journalctl"), subprocess.TimeoutExpired("journalctl", 10)):
            with self.subTest(exc=type(exc).__name__):
                run, _ = self.fake(exc=exc)
                self.assertIsNone(diagnostics.journal(run))

    def test_rendering(self):
        def section(journal):
            text = diagnostics.report(None, dmi=Path("/nie-ma"), kernel="k", journal=journal)
            return text.split("Dziennik usługi", 1)[1]
        self.assertIn("\nlinia 1\nlinia 2\n", section(["linia 1", "linia 2"]))
        self.assertIn("sudo nawiew diagnostyka", section([]))
        self.assertIn("journalctl", section(None))
        self.assertNotIn("Dziennik usługi", diagnostics.report(None, dmi=Path("/nie-ma"), kernel="k"))


if __name__ == "__main__":
    unittest.main()
