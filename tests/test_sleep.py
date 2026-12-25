"""The laptop sleeping in the middle of a game: the hours asleep are not play."""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401

from nawiew import daemon as D, games, state
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.hardware import MockBackend
from nawiew.sessions import SessionLog
from tests.test_games import FakeProc, HZ


class Watch:
    """A game that keeps running; remembers when the service said the laptop slept."""

    def __init__(self, since: float):
        self.since = since
        self.resumed_at: list[float] = []
        self.scans = 0

    def scan(self, detect, apps):
        self.scans += 1
        return {"active": True, "name": "Celeste", "reason": "game", "since": self.since,
                "cooldown": None, "power": "off"}

    def resumed(self):
        self.since = time.time()
        self.resumed_at.append(self.since)


class SleepClock:
    def __init__(self):
        self.value = 1000.0

    def __call__(self) -> float:
        return self.value


class DaemonSleepTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.start = time.time() - 300                      # the game started 5 min ago
        self.log = SessionLog(base / "sessions.json")
        for t in range(0, 296, 5):                          # and has been played since
            self.log.observe(self.status(), self.start + t)
        self.watch = Watch(self.start)
        self.clock = SleepClock()
        mock = MockBackend()
        mock.freeze = True
        self.daemon = Daemon(Controller(mock, state.Settings(), None), base / "s.sock",
                             lambda *_: True, interval=0.02, games=self.watch, scan_every=3600,
                             sessions=self.log, slept=self.clock)
        self.task = asyncio.create_task(self.daemon.run())
        await self.until(lambda: self.watch.scans >= 1 and self.daemon._slept is not None)

    async def asyncTearDown(self):
        self.daemon.stop()
        await asyncio.wait_for(self.task, 5)
        self.tmp.cleanup()

    def status(self) -> dict:
        return {"game": {"active": True, "name": "Celeste", "reason": "game",
                         "since": self.start, "cooldown": None, "effect": "coolboost"},
                "cpu": {"temp": 80.0, "rpm": 4000}, "gpu": {"temp": 70.0, "rpm": 4200}}

    async def until(self, check):
        for _ in range(250):
            if check():
                return
            await asyncio.sleep(0.02)
        self.fail("never happened")

    async def test_the_session_ends_where_the_laptop_fell_asleep(self):
        self.assertEqual(self.log.sessions, [])
        with self.assertLogs("nawiewd", "INFO") as logs:
            self.clock.value += 10 * 3600                  # a night with the lid closed
            await self.until(lambda: self.watch.resumed_at and self.log._current is not None
                             and self.log._current["start"] >= self.watch.resumed_at[0])
        self.assertIn("Woke up after 600 min of sleep", "\n".join(logs.output))
        self.assertIn("Game session saved: Celeste, 5 min", "\n".join(logs.output))
        saved = self.log.sessions[0]
        self.assertEqual(saved["name"], "Celeste")
        self.assertLess(saved["seconds"], 400)              # not ten hours
        self.assertEqual(self.watch.scans, 2)              # looked again right after waking
        saved_file = SessionLog(Path(self.tmp.name) / "sessions.json")
        self.assertEqual(saved_file.load(), 1)

    async def test_a_short_stall_is_not_sleep(self):
        with self.assertNoLogs("nawiewd", "INFO"):
            self.clock.value += D.SLEEP_SECONDS - 1
            await asyncio.sleep(0.2)
        self.assertEqual((self.log.sessions, self.watch.resumed_at), ([], []))


class WatchResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.proc = FakeProc(Path(self.tmp.name))
        self.now = 1000.0
        self.wall = 1_700_000_000.0
        self.watch = games.GameWatch(self.tmp.name, min_uid=0, clock=lambda: self.now,
                                     wall=lambda: self.wall, clock_ticks=HZ)

    def test_a_running_game_starts_again_after_sleep(self):
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        self.now += 5
        self.assertEqual(self.watch.scan("all", [])["since"], 1_700_000_000.0)
        self.wall += 10 * 3600                               # monotonic stood still
        with self.assertLogs("nawiew.games", "INFO"):
            self.watch.resumed()
        self.now += 5
        info = self.watch.scan("all", [])
        self.assertEqual((info["active"], info["since"]), (True, self.wall))

    def test_nothing_happens_without_a_game(self):
        with self.assertNoLogs("nawiew.games", "INFO"):
            self.watch.resumed()
        self.assertEqual(self.watch.info(), games.idle_info())


class SleptSecondsTests(unittest.TestCase):
    def test_reads_the_two_clocks(self):
        first = D.slept_seconds()
        self.assertGreaterEqual(first, -1.0)
        self.assertAlmostEqual(D.slept_seconds(), first, delta=1.0)


if __name__ == "__main__":
    unittest.main()
