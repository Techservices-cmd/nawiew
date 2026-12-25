"""Cooling for chosen games: the setting, the service, the command and the window texts."""

import asyncio
import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401

from nawiew import cli, games, protocol, state
from nawiew.controller import Controller
from nawiew.daemon import Daemon
from nawiew.gui import gamemode
from nawiew.hardware import FanMode, MockBackend


class SettingTests(unittest.TestCase):
    def test_default_is_empty(self):
        self.assertEqual(state.Settings().game_app_cooling, {})

    def test_sanitize_keeps_what_is_usable(self):
        raw = {" Celeste ": "max", "celeste.exe": "auto", "a/b": "max", "": "max",
               "Hades": "loud", "Stardew Valley": "auto", "x" * 65: "max"}
        raw.update({f"g{i}": "coolboost" for i in range(40)})
        s = state.sanitize({"game_app_cooling": raw})
        self.assertEqual(list(s.game_app_cooling)[:3], ["Celeste", "Stardew Valley", "g0"])
        self.assertEqual(s.game_app_cooling["Celeste"], "max")
        self.assertEqual(len(s.game_app_cooling), state.MAX_GAME_APPS)
        for bad in (None, "Celeste", ["Celeste"], 7):
            with self.subTest(bad=bad):
                self.assertEqual(state.sanitize({"game_app_cooling": bad}).game_app_cooling, {})

    def test_saved_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state.save_settings(path, state.Settings(game_app_cooling={"Celeste": "auto"}))
            self.assertEqual(state.load_settings(path).game_app_cooling, {"Celeste": "auto"})
            # A file from 1.0.7 has no such field.
            path.write_text(json.dumps({"mode": "max", "game_cooling": "max"}), encoding="utf-8")
            s = state.load_settings(path)
        self.assertEqual((s.mode, s.game_app_cooling), ("max", {}))

    def test_lookup_ignores_case_and_exe(self):
        s = state.Settings(game_app_cooling={"Celeste": "max", "blender": "auto"})
        self.assertEqual(state.own_cooling(s, "celeste.EXE"), "max")
        self.assertEqual(state.own_cooling(s, " Blender "), "auto")
        self.assertIsNone(state.own_cooling(s, "Hades"))
        self.assertIsNone(state.own_cooling(s, None))

    def test_change_keeps_the_place(self):
        chosen = {"Celeste": "max", "Hades": "auto"}
        self.assertEqual(list(state.with_app_cooling(chosen, "celeste", "auto").items()),
                         [("celeste", "auto"), ("Hades", "auto")])
        self.assertEqual(list(state.with_app_cooling(chosen, " Dota 2 ", "max")),
                         ["Celeste", "Hades", "Dota 2"])
        self.assertEqual(state.with_app_cooling(chosen, "HADES.exe", None), {"Celeste": "max"})
        self.assertEqual(state.with_app_cooling(chosen, "Dota 2", None), chosen)
        self.assertEqual(chosen, {"Celeste": "max", "Hades": "auto"})   # not changed in place


class ProtocolTests(unittest.TestCase):
    def test_valid_request(self):
        req = {"cmd": "set_settings", "game_app_cooling": {"Celeste": "max", "celeste": "auto",
                                                           "Hades": "coolboost"}}
        self.assertEqual(protocol.validate_request(req),
                         {"cmd": "set_settings",
                          "game_app_cooling": {"Celeste": "max", "Hades": "coolboost"}})
        self.assertEqual(protocol.validate_request({"cmd": "set_settings",
                                                    "game_app_cooling": {}})["game_app_cooling"],
                         {})

    def test_bad_requests(self):
        for bad in (["Celeste"], "Celeste=max", {"Celeste": "loud"}, {"Celeste": "default"},
                    {"a/b": "max"}, {"": "max"}, {"Celeste": None},
                    {f"g{i}": "max" for i in range(33)}):
            with self.subTest(bad=bad), self.assertRaises(protocol.ProtocolError):
                protocol.validate_request({"cmd": "set_settings", "game_app_cooling": bad})


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mock = MockBackend(hw_coolboost=True)
        self.mock.freeze = True

    def tearDown(self):
        self.tmp.cleanup()

    def ctl(self, **kw) -> Controller:
        return Controller(self.mock, state.Settings(**kw), Path(self.tmp.name) / "state.json")

    @staticmethod
    def playing(name="Celeste") -> dict:
        return {**games.idle_info(), "active": True, "name": name, "reason": "game",
                "since": 1.0}

    def test_max_for_one_game(self):
        c = self.ctl(game_app_cooling={"celeste": "max"})
        c.set_game(self.playing())
        st = c.tick()
        self.assertEqual((st["game"]["effect"], st["game"]["own_cooling"]), ("max", "max"))
        self.assertEqual(self.mock.modes, {"cpu": FanMode.MAX, "gpu": FanMode.MAX})
        self.assertFalse(self.mock.coolboost)
        self.assertEqual(st["game_app_cooling"], {"celeste": "max"})

    def test_other_games_keep_the_general_cooling(self):
        c = self.ctl(game_app_cooling={"Celeste": "max"})
        c.set_game(self.playing("Hades"))
        st = c.tick()
        self.assertEqual((st["game"]["effect"], st["game"]["own_cooling"]), ("coolboost", None))
        self.assertTrue(self.mock.coolboost)
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)

    def test_auto_leaves_the_fans_alone(self):
        c = self.ctl(game_app_cooling={"Celeste": "auto"})
        c.set_game(self.playing())
        st = c.tick()
        self.assertEqual((st["game"]["effect"], st["game"]["own_cooling"]), (None, "auto"))
        self.assertFalse(self.mock.coolboost)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        self.assertIsNone(st["coolboost_active_engine"])

    def test_coolboost_for_one_game_when_max_is_general(self):
        c = self.ctl(game_cooling="max", game_app_cooling={"Celeste": "coolboost"})
        c.set_game(self.playing())
        self.assertEqual(c.tick()["game"]["effect"], "coolboost")
        self.assertTrue(self.mock.coolboost)
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)

    def test_only_in_auto(self):
        c = self.ctl(mode="custom", cpu=30, gpu=40, game_app_cooling={"Celeste": "max"})
        c.set_game(self.playing())
        st = c.tick()
        self.assertEqual((st["game"]["effect"], st["game"]["own_cooling"]), (None, "max"))
        self.assertEqual(self.mock.duties, {"cpu": 30, "gpu": 40})

    def test_failsafe_still_wins(self):
        c = self.ctl(game_app_cooling={"Celeste": "auto"})
        c.set_game(self.playing())
        self.mock.temps["cpu"] = 95.0
        self.assertTrue(c.tick()["failsafe_active"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.MAX)

    def test_detection_off(self):
        c = self.ctl(game_detect="off", game_app_cooling={"Celeste": "max"})
        c.set_game(self.playing())
        st = c.tick()
        self.assertEqual((st["game"]["effect"], st["game"]["own_cooling"]), (None, None))

    def test_settings_are_checked_and_saved(self):
        c = self.ctl()
        c.update_settings(game_app_cooling={"Celeste": "auto", "Hades": "max"})
        self.assertEqual(c.status()["game_app_cooling"], {"Celeste": "auto", "Hades": "max"})
        saved = state.load_settings(Path(self.tmp.name) / "state.json")
        self.assertEqual(saved.game_app_cooling, {"Celeste": "auto", "Hades": "max"})
        for bad in ({"Celeste": "quiet"}, ["Celeste"], {"/bin/x": "max"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                c.update_settings(game_app_cooling=bad)


class CliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        cls.sock = str(base / "nawiew.sock")
        cls.mock = MockBackend()
        cls.mock.freeze = True
        cls.controller = Controller(cls.mock, state.Settings(), base / "state.json")
        cls.loop = asyncio.new_event_loop()
        cls.daemon = None

        def run():
            asyncio.set_event_loop(cls.loop)
            cls.daemon = Daemon(cls.controller, cls.sock, lambda *_: True, interval=0.05)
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

    def tearDown(self):
        self.controller.update_settings(game_app_cooling={})

    def run_cli(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--socket", self.sock, *args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_set_change_and_drop(self):
        code, out, _ = self.run_cli("gra")
        self.assertEqual(code, 0)
        self.assertIn("Wybrane gry:  jak wszystkie, osobno: nawiew gra --dla NAZWA max", out)
        code, out, _ = self.run_cli("gra", "--dla", "Cyberpunk2077", "max",
                                    "--for", "Stardew Valley", "auto")
        self.assertEqual(code, 0)
        self.assertIn("Wybrane gry:  Cyberpunk2077 Max, Stardew Valley Auto", out)
        code, out, _ = self.run_cli("--json", "gra", "--dla", "cyberpunk2077.exe", "coolboost")
        self.assertEqual(json.loads(out)["game_app_cooling"],
                         {"cyberpunk2077.exe": "coolboost", "Stardew Valley": "auto"})
        code, out, err = self.run_cli("--json", "gra", "--dla", "stardew valley", "default",
                                      "--dla", "Hades", "default")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["game_app_cooling"], {"cyberpunk2077.exe": "coolboost"})
        self.assertIn("„Hades” nie ma osobnego chłodzenia", err)

    def test_usage_errors(self):
        code, _, err = self.run_cli("gra", "--dla", "Celeste", "loud")
        self.assertEqual(code, 2)
        self.assertIn("coolboost, max, auto, default", err)
        code, _, err = self.run_cli("gra", "--dla", "C:/Gry/celeste", "max")
        self.assertEqual(code, 2)
        self.assertIn("bez ukośników", err)
        self.assertEqual(self.run_cli("gra", "--dla", "Celeste")[0], 2)
        code, _, err = self.run_cli("gra", "--sesje", "--dla", "Celeste", "max")
        self.assertEqual(code, 2)
        self.assertEqual(self.controller.settings.game_app_cooling, {})

    def test_older_service(self):
        old = {"ok": True, "status": {"game_apps": [], "game": {"active": False}}}
        with mock.patch.object(cli.Client, "request", return_value=old):
            code, _, err = self.run_cli("gra", "--dla", "Celeste", "max")
        self.assertEqual(code, 1)
        self.assertIn("nie zna jeszcze chłodzenia dla wybranych gier", err)


def game_status(**game) -> dict:
    info = {"active": True, "name": "Celeste", "reason": "game", "since": 1000.0,
            "cooldown": None, "effect": "max", "own_cooling": "max", **game}
    return {"mode": "auto", "game_detect": "all", "game_cooling": "coolboost",
            "game_apps": [], "game_app_cooling": {"Celeste": "max", "Hades": "auto"},
            "game": info, "time": 1000.0 + 12 * 60}


class CliFormatTests(unittest.TestCase):
    def test_own_cooling_while_playing(self):
        text = cli.format_game(game_status())
        self.assertIn("Wentylatory:  Max na czas trybu gry (ustawienie dla tej gry)", text)
        self.assertIn("Wybrane gry:  Celeste Max, Hades Auto", text)
        text = cli.format_game(game_status(name="Hades", effect=None, own_cooling="auto"))
        self.assertIn("Wentylatory:  bez zmian, jak w trybie Auto (ustawienie dla tej gry)", text)

    def test_general_cooling_and_older_service(self):
        text = cli.format_game(game_status(name="Dota 2", effect="coolboost", own_cooling=None))
        self.assertIn("Wentylatory:  CoolBoost na czas trybu gry\n", text)
        st = game_status()
        del st["game_app_cooling"]
        self.assertNotIn("Wybrane gry", cli.format_game(st))


def view_status(**game) -> dict:
    info = {"active": True, "name": "Celeste", "reason": "game", "since": 1.0,
            "cooldown": None, "power": "off", "effect": "max", "own_cooling": "max", **game}
    return {"mode": "auto", "coolboost": False, "game_detect": "all", "game": info,
            "game_app_cooling": {"Celeste": "max"}}


class WindowTextTests(unittest.TestCase):
    def test_summary(self):
        self.assertEqual(gamemode.summary(view_status(power="held")),
                         "Tryb gry: Celeste. Wentylatory na 100% (ustawienie dla tej gry), "
                         "profil zasilania Wydajność.")
        self.assertEqual(gamemode.summary(view_status(effect=None, own_cooling="auto")),
                         "Tryb gry: Celeste. Obroty jak w trybie Auto (ustawienie dla tej gry).")
        self.assertEqual(gamemode.summary(view_status(effect="coolboost", own_cooling=None)),
                         "Tryb gry: Celeste. Wentylatory z CoolBoost.")

    def test_supported(self):
        self.assertTrue(gamemode.app_cooling_supported(view_status()))
        st = view_status()
        del st["game_app_cooling"]
        self.assertFalse(gamemode.app_cooling_supported(st))
        self.assertFalse(gamemode.app_cooling_supported(None))

    def test_subtitle(self):
        self.assertEqual(gamemode.app_cooling_subtitle({}, "coolboost"),
                         "Pusta, więc każda gra dostaje CoolBoost.")
        self.assertEqual(gamemode.app_cooling_subtitle({}, "max"),
                         "Pusta, więc każda gra dostaje Max.")
        self.assertEqual(gamemode.app_cooling_subtitle({"Celeste": "max", "Hades": "auto"},
                                                       "coolboost"),
                         "Celeste: Max, Hades: Auto")

    def test_add(self):
        self.assertEqual(gamemode.add_app_cooling({}, " Celeste ", "coolboost"),
                         ({"Celeste": "max"}, None))
        self.assertEqual(gamemode.add_app_cooling({}, "Celeste", "max"),
                         ({"Celeste": "coolboost"}, None))
        chosen = {"Celeste": "max"}
        self.assertEqual(gamemode.add_app_cooling(chosen, "celeste.exe", "coolboost"),
                         (chosen, "„celeste.exe” już ma osobne chłodzenie."))
        new, error = gamemode.add_app_cooling(chosen, "a/b", "coolboost")
        self.assertEqual(new, chosen)
        self.assertIn("bez ukośników", error)
        full = {f"g{i}": "max" for i in range(state.MAX_GAME_APPS)}
        self.assertEqual(gamemode.add_app_cooling(full, "Celeste", "coolboost")[1],
                         "Lista może mieć najwyżej 32 gry i programy.")

    def test_hints(self):
        now = time.mktime((2026, 12, 25, 22, 0, 0, 0, 0, -1))
        evening = time.mktime((2026, 12, 24, 21, 40, 0, 0, 0, -1))
        sessions = [{"name": "Hades", "reason": "game", "start": evening},
                    {"name": "cc1plus", "reason": "load", "start": evening},
                    {"name": "celeste", "reason": "game", "start": evening},
                    {"name": "Dota 2", "reason": "game", "start": evening},
                    {"name": "Blender", "reason": "app", "start": evening},
                    {"name": "Portal 2", "reason": "game", "start": evening}]
        st = view_status(name="Cyberpunk2077", own_cooling=None)
        self.assertEqual(gamemode.app_cooling_hints(st, sessions, {"Dota 2": "max"}, now),
                         [("Cyberpunk2077", "Działa teraz"),
                          ("Hades", "Ostatnia sesja: wczoraj 21:40"),
                          ("celeste", "Ostatnia sesja: wczoraj 21:40")])
        idle = {"game": {"active": False}}
        self.assertEqual([n for n, _w in gamemode.app_cooling_hints(idle, sessions, {}, now)],
                         ["Hades", "celeste", "Dota 2"])
        load = view_status(name="ffmpeg", reason="load")
        self.assertEqual(gamemode.app_cooling_hints(load, [], {}, now), [])


class TypographyTests(unittest.TestCase):
    def test_new_texts(self):
        texts = [gamemode.APP_COOLING_TITLE, cli.OLD_APP_COOLING_SERVICE,
                 *(label for _v, label in gamemode.APP_COOLING_CHOICES),
                 gamemode.app_cooling_subtitle({}, "coolboost")]
        for text in texts:
            with self.subTest(text=text):
                for bad in ("\u2014", "\u2013", "\u2026", '"'):
                    self.assertNotIn(bad, text)


if __name__ == "__main__":
    unittest.main()
