"""Man pages and bash completion: they must describe every command and option there is."""

import argparse
import ast
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (puts src/ on sys.path)

from nawiew import cli, daemon
from nawiew.gui import autostart

ROOT = Path(__file__).resolve().parent.parent
COMPLETION = ROOT / "data" / "nawiew.bash-completion"
PAGES = {name: ROOT / "data" / name for name in ("nawiew.1.in", "nawiew-gui.1.in", "nawiewd.8.in")}


def options(parser: argparse.ArgumentParser) -> set[str]:
    """Option strings a person may type, without the hidden ones."""
    found = set()
    for action in parser._actions:
        if action.help != argparse.SUPPRESS:
            found.update(action.option_strings)
    return found


def commands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """Every command name and alias, mapped to its own parser."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def gui_options() -> set[str]:
    """Options of nawiew-gui, read from its source: importing it needs GTK."""
    found = set()
    sources = ("src/nawiew/gui/app.py", "src/nawiew/gui/launch.py")
    for node in (n for s in sources for n in ast.walk(ast.parse((ROOT / s).read_text()))):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument" and node.args):
            first = node.args[0]
            if isinstance(first, ast.Constant):
                found.add(first.value)
            elif isinstance(first, ast.Attribute) and first.attr == "BACKGROUND_FLAG":
                found.add(autostart.BACKGROUND_FLAG)
    return found | {"-h", "--help"}


def page_terms(path: Path) -> str:
    """The headwords of a page: each line right after .TP, with "\\-" read as "-".

    A command or option counts as described only when it has an entry of its own,
    not when it is merely named in some sentence.
    """
    lines = path.read_text(encoding="utf-8").replace("\\-", "-").splitlines()
    return "\n".join(line for before, line in zip(lines, lines[1:]) if before == ".TP")


class CompletionListsEverythingTest(unittest.TestCase):
    def setUp(self):
        self.parser = cli.build_parser()
        self.script = COMPLETION.read_text()

    def test_every_command_and_alias(self):
        for name in commands(self.parser):
            with self.subTest(command=name):
                self.assertRegex(self.script, rf"(?<![\w-]){name}(?![\w-])")

    def test_every_option_and_choice(self):
        wanted = options(self.parser)
        for name, sub in commands(self.parser).items():
            wanted |= options(sub)
            for action in sub._actions:
                wanted.update(str(choice) for choice in action.choices or ())
        wanted.discard("-h")              # completion offers the long form
        for word in sorted(wanted):
            with self.subTest(word=word):
                self.assertRegex(self.script, rf"(?<![\w-]){word}(?![\w-])")


@unittest.skipUnless(shutil.which("bash"), "brak basha")
class CompletionBehaviourTest(unittest.TestCase):
    def complete(self, *words: str) -> list[str]:
        """Runs _nawiew for a command line whose last word is the one being typed."""
        quoted = " ".join(f"'{w}'" for w in words)
        script = (f'source "{COMPLETION}"; COMP_WORDS=({quoted}); '
                  f'COMP_CWORD={len(words) - 1}; _nawiew; printf "%s\\n" "${{COMPREPLY[@]}}"')
        out = subprocess.run(["bash", "--norc", "--noprofile", "-c", script],
                             capture_output=True, text=True, check=True)
        return [line for line in out.stdout.splitlines() if line]

    def test_commands_first(self):
        self.assertEqual(self.complete("nawiew", "hi"), ["historia", "history"])
        self.assertIn("coolboost", self.complete("nawiew", ""))
        self.assertIn("status", self.complete("nawiew", "--json", ""))

    def test_global_options_only_before_the_command(self):
        self.assertEqual(self.complete("nawiew", "--j"), ["--json"])
        self.assertNotIn("--json", self.complete("nawiew", "historia", "--"))

    def test_values_after_a_command(self):
        self.assertEqual(self.complete("nawiew", "coolboost", ""), ["on", "off"])
        self.assertEqual(self.complete("nawiew", "coolboost", "on", ""), [])
        self.assertIn("50", self.complete("nawiew", "custom", "60", ""))
        self.assertEqual(self.complete("nawiew", "custom", "60", "70", ""), [])
        self.assertEqual(self.complete("nawiew", "historia", "--"),
                         ["--doba", "--csv", "--day", "--help"])

    def test_values_after_an_option(self):
        self.assertEqual(self.complete("nawiew", "ustawienia", "--silnik", "so"), ["software"])
        self.assertEqual(self.complete("nawiew", "settings", "--engine", "=", "h"), ["hardware"])
        failsafe = self.complete("nawiew", "ustawienia", "--bezpiecznik", "")
        self.assertEqual(failsafe[0], "80")
        self.assertEqual(failsafe[-1], "95")

    def test_cooling_for_one_game(self):
        self.assertEqual(self.complete("nawiew", "gra", "--dla", ""), [])
        self.assertEqual(self.complete("nawiew", "gra", "--dla", "Celeste", ""),
                         ["coolboost", "max", "auto", "default"])
        self.assertEqual(self.complete("nawiew", "game", "--for", "Celeste", "a"), ["auto"])
        self.assertIn("--dla", self.complete("nawiew", "gra", "--dla", "Celeste", "max", "--"))

    def test_script_parses(self):
        subprocess.run(["bash", "-n", str(COMPLETION)], check=True)


class ManPagesDescribeEverythingTest(unittest.TestCase):
    def test_nawiew_page_has_every_command_and_option(self):
        parser = cli.build_parser()
        text = page_terms(PAGES["nawiew.1.in"])
        wanted = set(commands(parser)) | options(parser)
        for sub in commands(parser).values():
            wanted |= options(sub)
        for word in sorted(wanted):
            with self.subTest(word=word):
                self.assertRegex(text, rf"(?<![\w-]){word}(?![\w-])")

    def test_gui_page_has_every_option(self):
        text = page_terms(PAGES["nawiew-gui.1.in"])
        for word in sorted(gui_options()):
            with self.subTest(word=word):
                self.assertRegex(text, rf"(?<![\w-]){word}(?![\w-])")

    def test_daemon_page_has_every_option(self):
        text = page_terms(PAGES["nawiewd.8.in"])
        for word in sorted(options(daemon.build_parser())):
            with self.subTest(word=word):
                self.assertRegex(text, rf"(?<![\w-]){word}(?![\w-])")

    def test_pages_carry_the_version_placeholder(self):
        for name, path in PAGES.items():
            with self.subTest(page=name):
                self.assertRegex(path.read_text(encoding="utf-8"),
                                 r'(?m)^\.TH .* "Nawiew @VERSION@" ')

    @unittest.skipUnless(shutil.which("groff"), "brak groff")
    def test_groff_reports_no_problems(self):
        for name, path in PAGES.items():
            with self.subTest(page=name):
                source = path.read_text(encoding="utf-8").replace("@VERSION@", "0.0.0")
                out = subprocess.run(["groff", "-man", "-Tutf8", "-K", "utf8", "-ww", "-z"],
                                     input=source, capture_output=True, text=True)
                self.assertEqual(out.returncode, 0)
                self.assertEqual(out.stderr, "")


if __name__ == "__main__":
    unittest.main()
