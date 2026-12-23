"""End-to-end tests of nawiewd over a real Unix socket, with the simulator."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401

from nawiew import protocol, state
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.hardware import FanMode, MockBackend


class DaemonTestCase(unittest.IsolatedAsyncioTestCase):
    allow = True

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.sock = base / "run" / "nawiew.sock"
        self.mock = MockBackend()
        self.mock.freeze = True
        self.controller = Controller(self.mock, state.Settings(), base / "state.json")
        self.daemon = Daemon(self.controller, self.sock, lambda *_: self.allow, interval=0.05)
        self.task = asyncio.create_task(self.daemon.run())
        for _ in range(100):
            if self.sock.exists():
                break
            await asyncio.sleep(0.01)
        self.reader, self.writer = await asyncio.open_unix_connection(str(self.sock))

    async def asyncTearDown(self):
        self.writer.close()
        self.daemon.stop()
        await asyncio.wait_for(self.task, 5)
        self.tmp.cleanup()

    async def send(self, obj, raw: bytes | None = None) -> dict:
        self.writer.write(raw if raw is not None else protocol.encode(obj))
        await self.writer.drain()
        while True:
            line = await asyncio.wait_for(self.reader.readline(), 5)
            self.assertTrue(line, "connection closed")
            msg = json.loads(line)
            if "event" not in msg:
                return msg


class DaemonTests(DaemonTestCase):
    async def test_status(self):
        reply = await self.send({"cmd": "status", "id": 7})
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["id"], 7)
        self.assertEqual(reply["status"]["backend"], "mock")
        self.assertEqual(reply["status"]["mode"], "auto")

    async def test_subscribe_streams_status(self):
        reply = await self.send({"cmd": "subscribe"})
        self.assertTrue(reply["ok"])
        events = []
        while len(events) < 2:
            msg = json.loads(await asyncio.wait_for(self.reader.readline(), 5))
            if msg.get("event") == "status":
                events.append(msg)
        self.assertIn("cpu", events[-1]["status"])

    async def test_commands_change_hardware(self):
        r = await self.send({"cmd": "set_custom", "cpu": 60, "gpu": 70})
        self.assertTrue(r["ok"], r)
        r = await self.send({"cmd": "set_mode", "mode": "custom"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)
        self.assertEqual(self.mock.duties, {"cpu": 60, "gpu": 70})
        self.assertEqual(r["status"]["custom"], {"cpu": 60, "gpu": 70})

        await self.send({"cmd": "set_mode", "mode": "auto"})
        r = await self.send({"cmd": "set_coolboost", "on": True})
        self.assertTrue(r["status"]["coolboost"])
        self.assertTrue(self.mock.coolboost)

        r = await self.send({"cmd": "set_settings", "failsafe_temp": 85,
                             "coolboost_engine": "software"})
        self.assertEqual(r["status"]["failsafe_temp"], 85)
        self.assertEqual(r["status"]["coolboost_active_engine"], "software")

    async def test_rejects_invalid_requests(self):
        bad = [
            (None, b"this is not json\n"),
            (None, b"[1, 2]\n"),
            ({"cmd": "reboot"}, None),
            ({"cmd": "set_mode", "mode": "turbo"}, None),
            ({"cmd": "set_custom", "cpu": "50", "gpu": 50}, None),
            ({"cmd": "set_custom", "cpu": 101, "gpu": 50}, None),
            ({"cmd": "set_custom", "cpu": True, "gpu": 50}, None),
            ({"cmd": "set_coolboost", "on": 1}, None),
            ({"cmd": "set_settings"}, None),
            ({"cmd": "set_settings", "failsafe_temp": 120}, None),
            ({"cmd": "status", "extra": 1}, None),
        ]
        for obj, raw in bad:
            reply = await self.send(obj, raw)
            self.assertFalse(reply["ok"], (obj, raw))
            self.assertIn("error", reply)
        status = (await self.send({"cmd": "status"}))["status"]
        self.assertEqual(status["mode"], "auto")
        self.assertEqual(status["custom"], {"cpu": 50, "gpu": 50})
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)

    async def test_oversized_message_closes_connection(self):
        self.writer.write(b'{"cmd": "status", "pad": "' + b"x" * 5000 + b'"}\n')
        await self.writer.drain()
        line = await asyncio.wait_for(self.reader.readline(), 5)
        self.assertFalse(json.loads(line)["ok"])
        self.assertEqual(await asyncio.wait_for(self.reader.readline(), 5), b"")

    async def test_stop_restores_auto(self):
        await self.send({"cmd": "set_mode", "mode": "max"})
        self.assertEqual(self.mock.modes["gpu"], FanMode.MAX)
        self.daemon.stop()
        await asyncio.wait_for(self.task, 5)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        self.assertFalse(self.sock.exists())


class UnauthorizedTests(DaemonTestCase):
    allow = False

    async def test_rejects_unauthorized_peer(self):
        reply = await self.send({"cmd": "set_mode", "mode": "max"})
        self.assertFalse(reply["ok"])
        self.assertIn("uprawnień", reply["error"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)
        self.assertTrue((await self.send({"cmd": "status"}))["ok"])


if __name__ == "__main__":
    unittest.main()
