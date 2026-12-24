"""Game mode power profile: a pretend powerprofilesctl in a temporary folder."""

import asyncio
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401
from tests.test_daemon import DaemonTestCase
from tests import test_games

from nawiew import power

# Answers "get" and "list" from files; "launch" marks the hold in a file until stopped,
# like the real command, which gives the hold back when it ends.
FAKE = r"""#!/bin/sh
D=$(dirname "$0")
case "$1" in
get) [ -f "$D/broken" ] && exit 1; cat "$D/active" ;;
list) for p in $(cat "$D/profiles"); do
          if [ "$p" = "$(cat "$D/active")" ]; then echo "* $p:"; else echo "  $p:"; fi
          echo "    CpuDriver:	amd_pstate"; echo
      done ;;
launch) echo "$@" > "$D/hold"
        [ -f "$D/refuse" ] && { rm -f "$D/hold"; exit 1; }
        trap 'rm -f "$D/hold"; kill $child 2>/dev/null; exit 0' TERM
        sleep 1000 & child=$!; wait $child ;;
esac
"""


class PowerTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cmd = self.dir / "powerprofilesctl"
        self.cmd.write_text(FAKE)
        self.cmd.chmod(self.cmd.stat().st_mode | stat.S_IXUSR)
        self.set_profiles("balanced", "power-saver balanced performance")
        self.hold = power.PowerHold(str(self.cmd))

    def tearDown(self):
        self.hold.release()
        self.tmp.cleanup()

    def set_profiles(self, active: str, available: str) -> None:
        (self.dir / "active").write_text(active + "\n")
        (self.dir / "profiles").write_text(available + "\n")

    def held(self) -> str | None:
        for _ in range(200):          # the shell needs a moment to start or stop
            path = self.dir / "hold"
            text = path.read_text().strip() if path.exists() else None
            if text:
                return text
            time.sleep(0.01)
        return None

    def released(self) -> bool:
        for _ in range(200):
            if not (self.dir / "hold").exists():
                return True
            time.sleep(0.01)
        return False


class PowerHoldTests(PowerTestCase):
    def test_hold_and_give_back(self):
        with self.assertLogs("nawiew.power", "INFO") as logs:
            self.assertEqual(self.hold.update(True), power.HELD)
            self.assertEqual(self.held(), "launch --profile performance --reason Nawiew: tryb gry "
                                          "--appid io.github.nawiew.Nawiew sleep infinity")
            self.assertEqual(self.hold.update(True), power.HELD)      # asks only once
            self.assertEqual(self.hold.update(False), power.OFF)
        self.assertTrue(self.released())
        self.assertIn("was balanced", logs.output[0])

    def test_performance_already_active_is_left_alone(self):
        self.set_profiles("performance", "power-saver balanced performance")
        self.assertEqual(self.hold.update(True), power.ALREADY)
        self.assertEqual(self.hold.update(True), power.ALREADY)
        self.assertIsNone(self.hold._child)
        self.assertFalse((self.dir / "hold").exists())
        self.assertEqual(self.hold.update(False), power.OFF)

    def test_no_daemon_or_no_performance_profile(self):
        self.assertEqual(power.PowerHold(str(self.dir / "missing")).update(True),
                         power.UNAVAILABLE)
        self.set_profiles("balanced", "power-saver balanced")
        self.assertEqual(self.hold.update(True), power.UNAVAILABLE)
        self.hold.release()
        (self.dir / "broken").write_text("")
        self.assertEqual(self.hold.update(True), power.UNAVAILABLE)

    def test_refused_hold_is_reported_once(self):
        (self.dir / "refuse").write_text("")
        self.assertEqual(self.hold.update(True), power.HELD)
        for _ in range(200):
            if self.hold._child.poll() is not None:
                break
            time.sleep(0.01)
        with self.assertLogs("nawiew.power", "WARNING"):
            self.assertEqual(self.hold.update(True), power.FAILED)
        self.assertEqual(self.hold.update(True), power.FAILED)    # no retry every scan

    def test_a_new_session_asks_again(self):
        self.set_profiles("performance", "balanced performance")
        self.assertEqual(self.hold.update(True), power.ALREADY)
        self.hold.update(False)
        self.set_profiles("balanced", "balanced performance")
        self.assertEqual(self.hold.update(True), power.HELD)

    def test_profile_names_are_read_from_the_list(self):
        self.set_profiles("balanced", "performance-ish balanced")
        self.assertEqual(self.hold.update(True), power.UNAVAILABLE)


def playing_watch() -> test_games.FakeWatch:
    return test_games.FakeWatch(test_games.ControllerGameTests.playing())


class DaemonPowerTests(DaemonTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake = PowerTestCase("setUp")
        self.fake.setUp()
        self.daemon.power = self.fake.hold

    async def asyncTearDown(self):
        await super().asyncTearDown()
        self.fake.tearDown()

    async def status_when(self, check):
        for _ in range(200):
            reply = await self.send({"cmd": "status"})
            if check(reply["status"]):
                return reply["status"]
            await asyncio.sleep(0.02)
        self.fail("status never matched")

    async def test_held_while_playing_and_given_back_when_turned_off(self):
        self.daemon.games, self.daemon.scan_every = playing_watch(), 60
        st = await self.status_when(lambda s: s["game"]["power"] == "held")
        self.assertTrue(self.fake.held())
        self.assertTrue(st["game_power"])
        reply = await self.send({"cmd": "set_settings", "game_power": False})
        self.assertTrue(reply["ok"])
        # A change of game settings rescans at once, not after a minute.
        await self.status_when(lambda s: s["game"]["power"] == "off")
        self.assertTrue(self.fake.released())

    async def test_stopping_the_service_gives_the_profile_back(self):
        self.daemon.games, self.daemon.scan_every = playing_watch(), 60
        await self.status_when(lambda s: s["game"]["power"] == "held")
        self.daemon.stop()
        await asyncio.wait_for(self.task, 5)
        self.assertTrue(self.fake.released())


@unittest.skipUnless(os.path.exists("/usr/bin/powerprofilesctl"), "bez power-profiles-daemon")
class RealCommandTests(unittest.TestCase):
    def test_list_format_of_the_installed_command(self):
        """Reads the real profile list without changing anything."""
        active, available = power.PowerHold()._profiles("/usr/bin/powerprofilesctl")
        if active is None:
            self.skipTest("power-profiles-daemon nie działa")
        self.assertIn(active, ("performance", "balanced", "power-saver"))
        self.assertIsInstance(available, bool)


if __name__ == "__main__":
    unittest.main()
