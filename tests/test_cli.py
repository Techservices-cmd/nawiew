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

from tests import helpers  # noqa: F401

from nawiew import cli, state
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

    def test_usage_errors(self):
        self.assertEqual(self.run_cli("custom", "150")[0], 2)
        self.assertEqual(self.run_cli("custom", "abc")[0], 2)
        self.assertEqual(self.run_cli("turbo")[0], 2)

    def test_service_down(self):
        code, _, err = cli.main(["--socket", "/nonexistent/x.sock"]), None, None
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
