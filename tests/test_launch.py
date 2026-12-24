"""Quick actions of the launcher menu: nawiew-gui --historia and --tryb."""

import argparse
import configparser
import shlex
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (adds src/ to sys.path)

from nawiew.gui import launch

ROOT = Path(__file__).resolve().parent.parent
DESKTOP = ROOT / "data" / "io.github.nawiew.Nawiew.desktop"


def parse(*args: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="nawiew-gui", exit_on_error=False)
    launch.add_options(parser)
    return parser.parse_args(list(args))


class LaunchOptionTests(unittest.TestCase):
    def test_round_trip_through_the_forwarded_command_line(self):
        cases = {
            (): (None, False),
            ("--historia",): (None, True),
            ("--tryb", "max"): ("max", False),
            ("--tryb=custom", "--historia"): ("custom", True),
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(launch.from_argv(launch.to_argv(parse(*args))), expected)

    def test_forwarded_form_is_one_word_per_option(self):
        self.assertEqual(launch.to_argv(parse("--tryb", "auto", "--historia")),
                         ["--historia", "--tryb=auto"])

    def test_unknown_mode_is_refused_by_the_parser(self):
        with self.assertRaises(argparse.ArgumentError):
            parse("--tryb", "turbo")

    def test_forwarded_junk_is_ignored(self):
        self.assertEqual(launch.from_argv(["--tryb=turbo", "--tryb", "max", "historia",
                                           "--w-tle"]), (None, False))

    def test_the_last_mode_wins(self):
        self.assertEqual(launch.from_argv(["--tryb=max", "--tryb=auto"]), ("auto", False))


class DesktopActionTests(unittest.TestCase):
    """The right-click menu of the launcher: every action runs a valid command."""

    @classmethod
    def setUpClass(cls):
        cls.ini = configparser.ConfigParser(interpolation=None)
        cls.ini.optionxform = str
        cls.ini.read(DESKTOP, encoding="utf-8")

    def test_actions_and_what_they_do(self):
        entry = self.ini["Desktop Entry"]
        names = [n for n in entry["Actions"].split(";") if n]
        found = {}
        for name in names:
            section = self.ini[f"Desktop Action {name}"]
            argv = shlex.split(section["Exec"])
            self.assertEqual(argv[0], "nawiew-gui")
            found[section["Name"]] = launch.from_argv(launch.to_argv(parse(*argv[1:])))
        self.assertEqual(found, {
            "Historia temperatur": (None, True),
            "Tryb Auto": ("auto", False),
            "Tryb Max": ("max", False),
            "Tryb Custom": ("custom", False),
        })

    def test_no_section_without_an_entry_in_actions(self):
        listed = {n for n in self.ini["Desktop Entry"]["Actions"].split(";") if n}
        sections = {s.removeprefix("Desktop Action ") for s in self.ini.sections()
                    if s.startswith("Desktop Action ")}
        self.assertEqual(sections, listed)


if __name__ == "__main__":
    unittest.main()
