"""Game mode: detection on a made-up /proc, the session, settings and the fans."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401
from tests.test_daemon import DaemonTestCase

from nawiew import games, protocol, state
from nawiew.controller import Controller
from nawiew.hardware import FanMode, MockBackend

HZ = 100


class FakeProc:
    """A /proc with the files GameWatch reads: PID/stat, PID/cmdline and stat."""

    def __init__(self, root: Path):
        self.root = root
        self.busy = 0
        self.total = 0
        self.cpu(0, 0)

    def add(self, pid: int, comm: str, argv: list[str], ppid: int = 1, ticks: int = 0,
            start: int = 100) -> None:
        d = self.root / str(pid)
        d.mkdir(exist_ok=True)
        fields = ["S", str(ppid)] + ["0"] * 9 + [str(ticks), "0"] + ["0"] * 6 + [str(start)]
        (d / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields) + "\n")
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))

    def remove(self, pid: int) -> None:
        d = self.root / str(pid)
        for f in d.iterdir():
            f.unlink()
        d.rmdir()

    def cpu(self, busy: int, idle: int) -> None:
        """Add ticks of work and of rest to the whole processor."""
        self.busy += busy
        self.total += busy + idle
        (self.root / "stat").write_text(
            f"cpu  {self.busy} 0 0 {self.total - self.busy} 0 0 0 0 0 0\ncpu0 0 0 0 0\n")


class GameTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.proc = FakeProc(Path(self.tmp.name))
        self.now = 1000.0
        self.watch = games.GameWatch(self.tmp.name, min_uid=0, clock=lambda: self.now,
                                     wall=lambda: self.now + 1_700_000_000, clock_ticks=HZ)

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self, detect="all", apps=(), seconds=games.SCAN_SECONDS):
        self.now += seconds
        return self.watch.scan(detect, list(apps))


class ParsingTests(GameTestCase):
    def test_stat_with_spaces_and_brackets_in_the_name(self):
        data = b"42 (Web (Content) x) S 7 0 0 0 0 0 0 0 0 0 120 30 0 0 0 0 0 0 555 0"
        self.assertEqual(games.parse_stat(data), ("Web (Content) x", 7, 555, 150))
        self.assertIsNone(games.parse_stat(b"42 broken"))

    def test_processes_of_other_users_are_skipped(self):
        self.proc.add(10, "blender", ["/opt/blender/blender"])
        self.assertIn(10, games.read_processes(Path(self.tmp.name), min_uid=0))
        self.assertEqual(games.read_processes(Path(self.tmp.name), min_uid=os.getuid() + 1), {})

    def test_missing_proc_is_harmless(self):
        watch = games.GameWatch(Path(self.tmp.name) / "nope", min_uid=0)
        self.assertFalse(watch.scan("all", [])["active"])

    def test_windows_program_names(self):
        def proc(arg):
            return games.Proc(1, 0, "x", [arg], 0, 0)
        self.assertEqual(games.windows_program(proc(r"Z:\Games\Witcher 3\witcher3.exe")),
                         "witcher3")
        self.assertEqual(games.windows_program(proc("C:/Games/Hades.EXE")), "Hades")
        for wine_own in (r"C:\windows\system32\services.exe", r"C:\windows\explorer.exe",
                         r"C:\windows\notepad.exe", r"Z:\pfx\drive_c\windows\syswow64\x.exe",
                         r"Z:\pfx\drive_c\windows\system32\y.exe",
                         r"c:\Program Files (x86)\Steam\steam.exe", "/usr/bin/sleep"):
            self.assertIsNone(games.windows_program(proc(wine_own)), wine_own)


class DetectionTests(GameTestCase):
    def steam_game(self):
        self.proc.add(10, "reaper", ["/home/u/snap/steam/common/.local/share/Steam/"
                                     "ubuntu12_32/reaper", "SteamLaunch", "AppId=570", "--",
                                     "/x/steam-launch-wrapper"])
        self.proc.add(11, "steam-launch-wr", ["/x/steam-launch-wrapper", "--"], ppid=10)
        self.proc.add(12, "pv-bwrap", ["/x/pv-bwrap"], ppid=11)
        self.proc.add(13, "dota2", ["/home/u/Steam/steamapps/common/dota 2 beta/game/bin/"
                                    "linuxsteamrt64/dota2"], ppid=12)

    def test_steam_game_is_named_after_the_game(self):
        self.steam_game()
        info = self.scan()
        self.assertEqual((info["active"], info["reason"], info["name"]), (True, "game", "dota2"))
        self.assertEqual(info["since"], self.now + 1_700_000_000)
        self.assertIsNone(info["cooldown"])

    def test_busy_helpers_never_name_the_game(self):
        self.steam_game()
        self.proc.add(14, "wineserver", ["/x/wineserver"], ppid=12)
        self.proc.add(15, "python3", ["/usr/bin/python3", "/x/proton", "run"], ppid=12)
        self.scan()
        self.proc.add(14, "wineserver", ["/x/wineserver"], ppid=12, ticks=4000)
        self.proc.add(15, "python3", ["/usr/bin/python3", "/x/proton", "run"], ppid=12,
                      ticks=3000)
        self.assertEqual(self.scan()["name"], "dota2")

    def test_steam_game_without_children_yet_uses_the_app_id(self):
        self.proc.add(10, "reaper", ["/x/reaper", "SteamLaunch", "AppId=570"])
        self.assertEqual(self.scan()["name"], "gra Steam 570")

    def test_proton_game_among_wine_helpers(self):
        self.proc.add(20, "wineserver", ["/x/wineserver"])
        self.proc.add(21, "services.exe", [r"C:\windows\system32\services.exe"])
        self.proc.add(22, "steam.exe", [r"c:\windows\system32\steam.exe", "game"])
        self.proc.add(23, "Cyberpunk2077.e", [r"Z:\games\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe"])
        info = self.scan()
        self.assertEqual((info["reason"], info["name"]), ("game", "Cyberpunk2077"))

    def test_wine_alone_is_not_a_game(self):
        self.proc.add(20, "wineserver", ["/x/wineserver"])
        self.proc.add(21, "explorer.exe", [r"C:\windows\explorer.exe", "/desktop"])
        self.assertFalse(self.scan()["active"])

    def test_lutris_and_gamescope(self):
        self.proc.add(30, "lutris-wrapper:", ["lutris-wrapper: Celeste"])
        self.assertEqual(self.scan()["name"], "Celeste")
        self.proc.remove(30)
        self.proc.add(31, "gamescope", ["/usr/bin/gamescope", "-f", "--", "./game.x86_64"])
        self.proc.add(32, "game.x86_64", ["./game.x86_64"], ppid=31)
        self.assertEqual(self.scan(detect="games")["name"], "game.x86_64")

    def test_busiest_process_names_the_game(self):
        self.proc.add(23, "Launcher.exe", [r"Z:\g\Launcher.exe"], ticks=0)
        self.proc.add(24, "Game.exe", [r"Z:\g\Game.exe"], ticks=0)
        self.scan()
        self.proc.add(23, "Launcher.exe", [r"Z:\g\Launcher.exe"], ticks=10)
        self.proc.add(24, "Game.exe", [r"Z:\g\Game.exe"], ticks=900)
        self.assertEqual(self.scan()["name"], "Game")

    def test_name_does_not_flip_between_two_busy_processes(self):
        self.proc.add(23, "A.exe", [r"Z:\g\A.exe"])
        self.proc.add(24, "B.exe", [r"Z:\g\B.exe"])
        first = self.scan()["name"]
        with self.assertNoLogs("nawiew.games", "INFO"):
            for step in range(1, 6):
                busy, quiet = (23, 24) if step % 2 else (24, 23)
                self.proc.add(busy, f"{'AB'[busy - 23]}.exe", [rf"Z:\g\{'AB'[busy - 23]}.exe"],
                              ticks=1000 * step)
                self.assertEqual(self.scan()["name"], first)

    def test_reused_pid_never_counts_negative_time(self):
        self.proc.add(40, "Game.exe", [r"Z:\g\Game.exe"], ticks=5000, start=100)
        self.scan()
        self.proc.add(40, "Game.exe", [r"Z:\g\Game.exe"], ticks=10, start=900)
        self.scan()
        self.assertNotIn(40, {pid for pid, used in self.watch._usage(
            games.read_processes(Path(self.tmp.name), 0), self.now).items() if used < 0})


class UserListTests(GameTestCase):
    def test_program_from_the_list(self):
        self.proc.add(50, "blender", ["/opt/blender-4.5/blender", "scene.blend"])
        self.assertFalse(self.scan(apps=[])["active"])
        info = self.scan(apps=["Blender"])
        self.assertEqual((info["reason"], info["name"]), ("app", "Blender"))

    def test_long_names_cut_by_the_kernel_still_match(self):
        self.proc.add(51, "davinci-resolve", ["/opt/resolve/bin/davinci-resolve-studio"])
        self.assertEqual(self.scan(apps=["davinci-resolve-studio"])["name"],
                         "davinci-resolve-studio")

    def test_extension_and_case_do_not_matter(self):
        self.proc.add(52, "obs", ["obs"])
        self.assertTrue(self.scan(detect="games", apps=["OBS.exe"])["active"])

    def test_games_come_before_the_list(self):
        self.proc.add(50, "blender", ["/opt/blender/blender"])
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        self.assertEqual(self.scan(apps=["blender"])["reason"], "game")


class LoadTests(GameTestCase):
    def load(self, share: float, seconds: int = games.SCAN_SECONDS, detect="all"):
        total = 12 * HZ * seconds
        self.proc.cpu(int(total * share), total - int(total * share))
        self.proc.add(60, "cc1plus", ["/usr/libexec/gcc/cc1plus"],
                      ticks=self.ticks + int(total * share))
        self.ticks += int(total * share)
        return self.scan(detect=detect, seconds=seconds)

    def setUp(self):
        super().setUp()
        self.ticks = 0
        self.proc.add(60, "cc1plus", ["/usr/libexec/gcc/cc1plus"])
        self.scan()

    def test_heavy_load_must_last(self):
        for _ in range(5):
            self.assertFalse(self.load(0.9)["active"])     # 25 s
        info = self.load(0.9)                              # 30 s
        self.assertEqual((info["active"], info["reason"], info["name"]),
                         (True, "load", "cc1plus"))

    def test_load_has_hysteresis_then_cooldown(self):
        for _ in range(6):
            self.load(0.8)
        for _ in range(6):
            self.assertIsNone(self.load(0.5)["cooldown"])  # between the two thresholds
        for _ in range(6):
            info = self.load(0.1)
        self.assertTrue(info["active"])
        self.assertIsNotNone(info["cooldown"])
        for _ in range(12):
            info = self.load(0.1)
        self.assertFalse(info["active"])

    def test_load_is_ignored_when_only_games_count(self):
        for _ in range(8):
            info = self.load(0.95, detect="games")
        self.assertFalse(info["active"])

    def test_short_spike_does_not_count(self):
        for _ in range(3):
            self.load(0.1)
        self.load(1.0)
        for _ in range(4):
            self.assertFalse(self.load(0.3)["active"])


class SessionTests(GameTestCase):
    def test_cooldown_after_the_game(self):
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        since = self.scan()["since"]
        self.proc.remove(23)
        info = self.scan(seconds=5)
        self.assertEqual((info["active"], info["cooldown"], info["since"]), (True, 55, since))
        self.assertEqual(info["name"], "Game")
        self.assertTrue(self.scan(seconds=50)["active"])
        info = self.scan(seconds=5)
        self.assertEqual(info, games.idle_info())

    def test_game_back_within_cooldown_continues_the_session(self):
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        since = self.scan()["since"]
        self.proc.remove(23)
        self.scan(seconds=30)
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"], start=500)
        info = self.scan()
        self.assertEqual((info["since"], info["cooldown"]), (since, None))

    def test_off_ends_at_once(self):
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        self.assertTrue(self.scan()["active"])
        self.assertFalse(self.scan(detect="off")["active"])
        self.assertFalse(self.scan(detect="off")["active"])

    def test_logs_start_and_end_once(self):
        self.proc.add(23, "Game.exe", [r"Z:\g\Game.exe"])
        with self.assertLogs("nawiew.games", "INFO") as logs:
            self.scan()
            self.scan()
            self.proc.remove(23)
            self.scan(seconds=games.COOLDOWN_SECONDS)
        self.assertEqual(logs.output, ["INFO:nawiew.games:Game mode on: Game (game)",
                                       "INFO:nawiew.games:Game mode off after 1 min"])


class SettingsTests(unittest.TestCase):
    def test_defaults(self):
        s = state.Settings()
        self.assertEqual((s.game_detect, s.game_cooling, s.game_apps), ("all", "coolboost", []))

    def test_sanitize_cleans_the_list(self):
        apps = [" Blender ", "blender", "", "a/b", 7, "x" * 65, "OBS"] + [f"p{i}" for i in range(40)]
        s = state.sanitize({"game_detect": "everything", "game_cooling": "loud",
                            "game_apps": apps})
        self.assertEqual((s.game_detect, s.game_cooling), ("all", "coolboost"))
        self.assertEqual(s.game_apps[:3], ["Blender", "OBS", "p0"])
        self.assertEqual(len(s.game_apps), state.MAX_GAME_APPS)
        self.assertEqual(state.sanitize({"game_apps": "blender"}).game_apps, [])

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state.save_settings(path, state.Settings(game_detect="games", game_cooling="max",
                                                     game_apps=["Blender"]))
            s = state.load_settings(path)
        self.assertEqual((s.game_detect, s.game_cooling, s.game_apps),
                         ("games", "max", ["Blender"]))

    def test_protocol(self):
        req = {"cmd": "set_settings", "game_detect": "off", "game_cooling": "max",
               "game_apps": ["Blender", "blender ", "obs"]}
        self.assertEqual(protocol.validate_request(req),
                         {"cmd": "set_settings", "game_detect": "off", "game_cooling": "max",
                          "game_apps": ["Blender", "obs"]})
        for bad in ({"game_detect": "on"}, {"game_cooling": "quiet"}, {"game_apps": "obs"},
                    {"game_apps": ["a/b"]}, {"game_apps": [""]}, {"game_apps": [3]},
                    {"game_apps": ["p"] * 33}):
            with self.subTest(bad=bad), self.assertRaises(protocol.ProtocolError):
                protocol.validate_request({"cmd": "set_settings", **bad})


class ControllerGameTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mock = MockBackend(hw_coolboost=True)
        self.mock.freeze = True

    def tearDown(self):
        self.tmp.cleanup()

    def ctl(self, **kw) -> Controller:
        return Controller(self.mock, state.Settings(**kw), Path(self.tmp.name) / "state.json")

    @staticmethod
    def playing() -> dict:
        return {**games.idle_info(), "active": True, "name": "Game", "reason": "game",
                "since": 1.0}

    def test_coolboost_while_playing_in_auto(self):
        c = self.ctl()
        c.set_game(self.playing())
        st = c.tick()
        self.assertTrue(self.mock.coolboost)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        self.assertEqual((st["game"]["effect"], st["game"]["name"]), ("coolboost", "Game"))
        self.assertEqual(st["coolboost_active_engine"], "hardware")
        self.assertFalse(st["coolboost"])              # the user's switch stays as it was
        c.set_game(None)
        st = c.tick()
        self.assertFalse(self.mock.coolboost)
        self.assertEqual(st["game"], {**games.idle_info(), "effect": None, "own_cooling": None})

    def test_software_coolboost_without_the_firmware_one(self):
        self.mock.hw_coolboost = False
        c = self.ctl()
        c.set_game(self.playing())
        st = c.tick()
        self.assertEqual(st["coolboost_active_engine"], "software")
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)

    def test_max_while_playing(self):
        c = self.ctl(game_cooling="max")
        c.set_game(self.playing())
        self.assertEqual(c.tick()["game"]["effect"], "max")
        self.assertEqual(self.mock.modes, {"cpu": FanMode.MAX, "gpu": FanMode.MAX})

    def test_custom_and_max_are_left_alone(self):
        c = self.ctl(mode="custom", cpu=30, gpu=40, game_cooling="max")
        c.set_game(self.playing())
        st = c.tick()
        self.assertIsNone(st["game"]["effect"])
        self.assertEqual(self.mock.duties, {"cpu": 30, "gpu": 40})
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)

    def test_detection_off_or_coolboost_already_on(self):
        c = self.ctl(game_detect="off")
        c.set_game(self.playing())
        self.assertEqual(c.tick()["game"], {**games.idle_info(), "effect": None, "own_cooling": None})
        self.assertFalse(self.mock.coolboost)
        c = self.ctl(coolboost=True)
        c.set_game(self.playing())
        st = c.tick()
        self.assertIsNone(st["game"]["effect"])
        self.assertTrue(self.mock.coolboost)

    def test_failsafe_still_wins(self):
        c = self.ctl()
        c.set_game(self.playing())
        self.mock.temps["cpu"] = 95.0
        self.assertTrue(c.tick()["failsafe_active"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.MAX)

    def test_settings_are_checked_and_saved(self):
        c = self.ctl()
        c.update_settings(game_detect="games", game_cooling="max", game_apps=["Blender", "obs"])
        st = c.status()
        self.assertEqual((st["game_detect"], st["game_cooling"], st["game_apps"]),
                         ("games", "max", ["Blender", "obs"]))
        saved = state.load_settings(Path(self.tmp.name) / "state.json")
        self.assertEqual(saved.game_apps, ["Blender", "obs"])
        for bad in ({"game_detect": "yes"}, {"game_cooling": None}, {"game_apps": ["/bin/x"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                c.update_settings(**bad)


class FakeWatch:
    def __init__(self, info=None, fail=False):
        self.info, self.fail, self.calls = info, fail, []

    def scan(self, detect, apps):
        self.calls.append((detect, apps))
        if self.fail:
            raise RuntimeError("boom")
        return self.info


class DaemonGameTests(DaemonTestCase):
    async def wait_for(self, check):
        for _ in range(100):
            reply = await self.send({"cmd": "status"})
            if check(reply["status"]):
                return reply["status"]
            await asyncio.sleep(0.02)
        self.fail("status never matched")

    async def test_scan_results_reach_the_fans(self):
        watch = FakeWatch(ControllerGameTests.playing())
        self.daemon.games, self.daemon.scan_every = watch, 0.05
        self.controller.update_settings(game_apps=["Blender"])
        st = await self.wait_for(lambda s: s["game"]["active"])
        self.assertEqual(st["game"]["effect"], "coolboost")
        self.assertTrue(self.mock.coolboost)
        self.assertIn(("all", ["Blender"]), watch.calls)

    async def test_detection_error_does_not_stop_the_service(self):
        self.controller.set_game(ControllerGameTests.playing())
        self.daemon.games, self.daemon.scan_every = FakeWatch(fail=True), 0.05
        with self.assertLogs("nawiewd", "ERROR"):
            st = await self.wait_for(lambda s: not s["game"]["active"])
        self.assertFalse(st["failsafe_active"])

    async def test_settings_over_the_socket(self):
        reply = await self.send({"cmd": "set_settings", "game_detect": "games",
                                 "game_apps": ["obs"]})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual((reply["status"]["game_detect"], reply["status"]["game_apps"]),
                         ("games", ["obs"]))


if __name__ == "__main__":
    unittest.main()
