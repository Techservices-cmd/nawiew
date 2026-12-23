"""Background mode: the per-user autostart entry. Pure logic: no GTK needed."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests import helpers

from nawiew.gui import autostart


class PathTests(unittest.TestCase):
    def test_uses_xdg_config_home_when_absolute(self):
        path = autostart.autostart_file({"XDG_CONFIG_HOME": "/x/conf", "HOME": "/home/u"})
        self.assertEqual(path, Path("/x/conf/autostart/io.github.nawiew.Nawiew.desktop"))

    def test_falls_back_to_home_config(self):
        for env in ({"HOME": "/home/u"}, {"HOME": "/home/u", "XDG_CONFIG_HOME": ""},
                    {"HOME": "/home/u", "XDG_CONFIG_HOME": "wzgledna"}):
            with self.subTest(env=env):
                self.assertEqual(autostart.autostart_file(env),
                                 Path("/home/u/.config/autostart/io.github.nawiew.Nawiew.desktop"))


class EntryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "conf" / "autostart" / autostart.FILE_NAME

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_means_disabled(self):
        self.assertFalse(autostart.is_enabled(self.path))

    def test_enable_writes_a_background_launcher(self):
        autostart.enable(self.path)
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("[Desktop Entry]\n"))
        self.assertIn("\nExec=nawiew-gui --w-tle\n", text)
        # Without the program (package removed) the session skips the entry.
        self.assertIn("\nTryExec=nawiew-gui\n", text)
        self.assertIn("\nIcon=io.github.nawiew.Nawiew\n", text)
        self.assertTrue(autostart.is_enabled(self.path))
        self.assertEqual([p.name for p in self.path.parent.iterdir()], [autostart.FILE_NAME])

    def test_enable_replaces_an_entry_turned_off_elsewhere(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[Desktop Entry]\nHidden=true\n", encoding="utf-8")
        autostart.enable(self.path)
        self.assertTrue(autostart.is_enabled(self.path))
        self.assertNotIn("Hidden", self.path.read_text(encoding="utf-8"))

    def test_entry_switched_off_by_the_desktop_counts_as_disabled(self):
        self.path.parent.mkdir(parents=True)
        for text in ("[Desktop Entry]\nExec=nawiew-gui --w-tle\nHidden=true\n",
                     "[Desktop Entry]\nExec=nawiew-gui --w-tle\nX-GNOME-Autostart-enabled=false\n"):
            with self.subTest(text=text):
                self.path.write_text(text, encoding="utf-8")
                self.assertFalse(autostart.is_enabled(self.path))

    def test_unreadable_entry_still_counts_as_present(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("to nie jest plik .desktop\n", encoding="utf-8")
        self.assertTrue(autostart.is_enabled(self.path))

    def test_disable_removes_the_file_and_tolerates_a_missing_one(self):
        autostart.enable(self.path)
        autostart.disable(self.path)
        self.assertFalse(self.path.exists())
        autostart.disable(self.path)

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate not available")
    def test_written_entry_is_a_valid_desktop_file(self):
        autostart.enable(self.path)
        result = subprocess.run(["desktop-file-validate", str(self.path)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_no_dashes_in_the_entry(self):
        text = autostart.entry()
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)


class NoGtkTests(unittest.TestCase):
    def test_module_does_not_load_gtk(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import nawiew.gui.autostart; "
                "print('gi' in sys.modules)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(helpers.SRC)],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "False")


if __name__ == "__main__":
    unittest.main()
