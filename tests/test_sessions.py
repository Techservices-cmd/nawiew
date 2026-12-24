"""Game mode sessions: following game mode, the saved list and the texts about it."""

import asyncio
import contextlib
import io
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import helpers  # noqa: F401
from tests.test_daemon import DaemonTestCase

from nawiew import cli, protocol, sessions
from nawiew.daemon import Daemon
from nawiew.gui import gamemode
from nawiew.sessions import MAX_SESSIONS, MIN_SECONDS, SessionLog

T0 = 1_766_000_000.0


def status(active=True, name="Celeste", reason="game", cooldown=None, cpu=70.0, gpu=60.0,
           cpu_rpm=4000, gpu_rpm=4500, failsafe=False, effect="coolboost", power="held",
           since=T0) -> dict:
    game = {"active": active, "name": name if active else None,
            "reason": reason if active else None, "since": since if active else None,
            "cooldown": cooldown, "effect": effect if active else None,
            "power": power if active else "off"}
    return {"game": game, "failsafe_active": failsafe,
            "cpu": {"temp": cpu, "rpm": cpu_rpm}, "gpu": {"temp": gpu, "rpm": gpu_rpm}}


def play(log: SessionLog, seconds: int, start: float = T0, **kw) -> float:
    """Game mode for `seconds`, then a minute of cooldown; returns the time it ended."""
    for t in range(0, seconds + 1, 5):
        log.observe(status(since=start, **kw), start + t)
    for t in range(5, 61, 5):
        log.observe(status(since=start, cooldown=60 - t, **kw), start + seconds + t)
    return start + seconds + 60


class SessionLogTests(unittest.TestCase):
    def test_a_game_becomes_a_session_when_game_mode_ends(self):
        log = SessionLog()
        end = play(log, 300)
        self.assertEqual(log.sessions, [])               # still cooling down
        self.assertTrue(log.observe(status(active=False), end + 5))
        self.assertEqual(log.sessions, [{
            "name": "Celeste", "reason": "game", "start": int(T0), "seconds": 300,
            "cpu_max": 70, "gpu_max": 60, "cpu_rpm_max": 4000, "gpu_rpm_max": 4500,
            "failsafe": False, "power": True, "cooling": "coolboost"}])
        self.assertFalse(log.observe(status(active=False), end + 10))

    def test_the_cooldown_counts_for_peaks_but_not_for_time(self):
        log = SessionLog()
        for t in range(0, 181, 5):
            log.observe(status(cpu=80.0), T0 + t)
        log.observe(status(cooldown=50, cpu=85.0, failsafe=True), T0 + 190)
        log.observe(status(active=False), T0 + 245)
        record = log.sessions[0]
        self.assertEqual(record["seconds"], 180)
        self.assertEqual(record["cpu_max"], 85)
        self.assertTrue(record["failsafe"])

    def test_short_bursts_are_not_kept(self):
        log = SessionLog()
        end = play(log, MIN_SECONDS - 5, reason="load", name="cc1plus")
        self.assertFalse(log.observe(status(active=False), end + 5))
        self.assertEqual(log.sessions, [])
        end = play(log, MIN_SECONDS, start=end + 100)
        self.assertTrue(log.observe(status(active=False), end + 5))

    def test_a_game_found_later_names_the_session(self):
        log = SessionLog()
        for t in range(0, 60, 5):
            log.observe(status(reason="load", name="wine64-preloader"), T0 + t)
        for t in range(60, 200, 5):
            log.observe(status(reason="game", name="Celeste"), T0 + t)
        for t in range(200, 300, 5):          # load again behind the game: the name stays
            log.observe(status(reason="load", name="cc1plus"), T0 + t)
        log.observe(status(active=False), T0 + 400)
        self.assertEqual((log.sessions[0]["name"], log.sessions[0]["reason"]), ("Celeste", "game"))

    def test_max_wins_over_coolboost_and_missing_readings_stay_empty(self):
        log = SessionLog()
        log.observe(status(effect="coolboost", gpu=None, gpu_rpm=None, power="already"), T0)
        log.observe(status(effect="max", gpu=None, gpu_rpm=None, power="already"), T0 + 150)
        log.observe(status(effect="coolboost", gpu=None, gpu_rpm=None, power="already"), T0 + 160)
        log.observe(status(active=False), T0 + 170)
        record = log.sessions[0]
        self.assertEqual(record["cooling"], "max")
        self.assertIsNone(record["gpu_max"])
        self.assertFalse(record["power"])

    def test_newest_first_and_only_the_last_ten(self):
        log = SessionLog()
        start = T0
        for i in range(MAX_SESSIONS + 3):
            end = play(log, 200, start=start, name=f"Gra {i}")
            log.observe(status(active=False), end + 5)
            start = end + 100
        self.assertEqual(len(log.sessions), MAX_SESSIONS)
        self.assertEqual(log.sessions[0]["name"], f"Gra {MAX_SESSIONS + 2}")
        self.assertEqual(log.sessions[-1]["name"], "Gra 3")

    def test_snapshot_shows_the_session_in_progress(self):
        log = SessionLog()
        self.assertEqual(log.snapshot(T0)["current"], None)
        for t in range(0, 31, 5):
            log.observe(status(cpu=50.0 + t), T0 + t)
        snap = log.snapshot(T0 + 31)
        self.assertEqual(snap["current"]["seconds"], 30)
        self.assertEqual(snap["current"]["cpu_max"], 80)
        self.assertEqual((snap["keep"], snap["min_seconds"]), (MAX_SESSIONS, MIN_SECONDS))

    def test_clear_forgets_saved_sessions_but_keeps_the_running_game(self):
        log = SessionLog()
        log.observe(status(active=False), play(log, 200) + 5)
        play(log, 200, start=T0 + 1000, name="Hades")
        log.clear()
        self.assertEqual(log.sessions, [])
        self.assertEqual(log.snapshot(T0 + 1300)["current"]["name"], "Hades")
        log.observe(status(active=False), T0 + 1300)
        self.assertEqual([s["name"] for s in log.sessions], ["Hades"])

    def test_a_start_time_from_the_future_is_replaced_by_now(self):
        log = SessionLog()
        log.observe(status(since=T0 + 9999), T0)
        log.observe(status(since=T0 + 9999), T0 + 200)
        log.observe(status(active=False), T0 + 210)
        self.assertEqual(log.sessions[0]["start"], int(T0))

    def test_finish_ends_the_session_when_the_service_stops(self):
        log = SessionLog()
        for t in range(0, 201, 5):
            log.observe(status(), T0 + t)
        self.assertTrue(log.finish(T0 + 201))
        self.assertFalse(log.finish(T0 + 202))


class SessionFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sessions.json"

    def filled(self) -> SessionLog:
        log = SessionLog(self.path)
        end = play(log, 200, name="Hades")
        log.observe(status(active=False), end)
        end = play(log, 400, start=end + 100, name="Celeste")
        log.observe(status(active=False), end)
        return log

    def test_round_trip_root_only(self):
        self.filled().save()
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(os.listdir(self.tmp.name), ["sessions.json"])
        log = SessionLog(self.path)
        self.assertEqual(log.load(), 2)
        self.assertEqual([s["name"] for s in log.sessions], ["Celeste", "Hades"])
        self.assertEqual(log.sessions, self.filled().sessions)
        self.assertTrue(self.path.exists())             # kept, unlike the history file

    def test_missing_file_is_an_empty_list(self):
        self.assertEqual(SessionLog(self.path).load(), 0)

    def test_damaged_files_are_ignored(self):
        for raw in (b"{nie json", b"\xff\xfe", b"[]", b'{"format": 2, "sessions": []}',
                    b'{"format": 1, "sessions": {}}', b" " * (sessions.MAX_FILE_BYTES + 1)):
            with self.subTest(raw=raw[:20]):
                self.path.write_bytes(raw)
                log = SessionLog(self.path)
                with self.assertLogs("nawiew.sessions", "WARNING"):
                    self.assertEqual(log.load(), 0)
                self.assertEqual(log.sessions, [])

    def test_bad_records_are_dropped_one_by_one(self):
        self.filled().save()
        data = json.loads(self.path.read_text())
        good = data["sessions"][0]
        data["sessions"] += [
            {**good, "name": ""}, {**good, "name": "x" * 200}, {**good, "name": "a\nb"},
            {**good, "reason": "boredom"}, {**good, "start": "wczoraj"}, {**good, "seconds": -5},
            {**good, "cpu_max": float("inf")}, {**good, "failsafe": 1}, {**good, "cooling": "fan"},
            "nie słownik",
        ]
        self.path.write_text(json.dumps(data))
        log = SessionLog(self.path)
        self.assertEqual(log.load(), 2)

    def test_names_keep_any_printable_characters(self):
        log = SessionLog(self.path)
        log.observe(status(active=False), play(log, 200, name="Tom & Jerry <3") + 5)
        log.save()
        restored = SessionLog(self.path)
        restored.load()
        self.assertEqual(restored.sessions[0]["name"], "Tom & Jerry <3")


class ProtocolTests(unittest.TestCase):
    def test_commands(self):
        self.assertIn("sessions", protocol.READ_COMMANDS)
        self.assertIn("clear_sessions", protocol.WRITE_COMMANDS)
        for cmd in ("sessions", "clear_sessions"):
            self.assertEqual(protocol.validate_request({"cmd": cmd, "id": 1}), {"cmd": cmd})
            with self.assertRaises(protocol.ProtocolError):
                protocol.validate_request({"cmd": cmd, "all": True})


class DaemonSessionTests(DaemonTestCase):
    async def test_sessions_are_read_by_anyone_and_cleared_by_admins(self):
        log = self.daemon.sessions
        log.observe(status(active=False), play(log, 200) + 5)
        self.allow = False
        reply = await self.send({"cmd": "sessions"})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual([s["name"] for s in reply["sessions"]], ["Celeste"])
        self.assertIsNone(reply["current"])
        self.assertIn("status", reply)
        reply = await self.send({"cmd": "clear_sessions"})
        self.assertFalse(reply["ok"])
        self.assertIn("Brak uprawnień", reply["error"])
        self.allow = True
        reply = await self.send({"cmd": "clear_sessions"})
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["sessions"], [])

    async def test_the_tick_loop_records_game_mode(self):
        self.daemon.sessions = SessionLog()
        self.controller.set_game({"active": True, "name": "Celeste", "reason": "game",
                                  "since": time.time(), "cooldown": None, "power": "off"})
        for _ in range(100):
            reply = await self.send({"cmd": "sessions"})
            if reply["current"]:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(reply["current"]["name"], "Celeste")
        self.assertEqual(reply["current"]["cooling"], "coolboost")


class DaemonSessionFileTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_session_in_progress_is_saved_when_the_service_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.json"
            log = SessionLog(path)
            for t in range(0, 201, 5):
                log.observe(status(since=time.time() - 300), time.time() - 300 + t)
            from nawiew import state
            from nawiew.controller import Controller
            from nawiew.hardware import MockBackend
            daemon = Daemon(Controller(MockBackend(), state.Settings(), None), Path(tmp) / "s.sock",
                            lambda *_: True, interval=0.05, sessions=log)
            task = asyncio.create_task(daemon.run())
            await asyncio.sleep(0.2)
            daemon.stop()
            await asyncio.wait_for(task, 5)
            saved = SessionLog(path)
            self.assertEqual(saved.load(), 1)
            self.assertEqual(saved.sessions[0]["name"], "Celeste")


def localtime_utc(t):
    return time.gmtime(t)


class SessionTextTests(unittest.TestCase):
    NOW = 1_766_590_000.0               # 2025-12-24 15:26:40 UTC

    def test_when(self):
        when = lambda t: gamemode.session_when(t, self.NOW, localtime_utc)  # noqa: E731
        self.assertEqual(when(self.NOW - 3600), "Dziś 14:26")
        self.assertEqual(when(self.NOW - 86400), "Wczoraj 15:26")
        self.assertEqual(when(self.NOW - 3 * 86400), "21 grudnia 15:26")
        self.assertEqual(when(self.NOW - 400 * 86400), "19 listopada 2024 15:26")
        self.assertEqual(when(self.NOW - 15 * 3600 - 26 * 60 - 39), "Dziś 0:00")

    def test_length(self):
        self.assertEqual([gamemode.session_length(s) for s in (45, 150, 3600, 3900, 7170)],
                         ["45 s", "2 min", "1 h", "1 h 5 min", "2 h"])

    def test_title_and_detail(self):
        record = {"name": "cc1plus", "reason": "load", "start": self.NOW - 3600, "seconds": 600,
                  "cpu_max": 88, "gpu_max": None, "failsafe": True}
        self.assertEqual(gamemode.session_title(record), "Duże obciążenie (cc1plus)")
        self.assertEqual(gamemode.session_title({**record, "reason": "game", "name": "Hades"}),
                         "Hades")
        self.assertEqual(gamemode.session_detail(record, self.NOW, localtime=localtime_utc),
                         "Dziś 14:26, 10 min. Najwyżej CPU 88°C. Włączył się bezpiecznik.")
        quiet = {**record, "cpu_max": None, "failsafe": False}
        self.assertEqual(gamemode.session_detail(quiet, self.NOW, localtime=localtime_utc),
                         "Dziś 14:26, 10 min.")
        self.assertEqual(gamemode.session_detail(record, self.NOW, current=True,
                                                 localtime=localtime_utc),
                         "Trwa od 14:26, 10 min. Najwyżej CPU 88°C. Włączył się bezpiecznik.")

    def test_no_dashes(self):
        record = {"name": "Hades", "reason": "game", "start": self.NOW - 90000, "seconds": 4000,
                  "cpu_max": 80, "gpu_max": 70, "failsafe": True}
        texts = [gamemode.session_detail(record, self.NOW), gamemode.OLD_SESSIONS_SERVICE,
                 cli.format_sessions({"sessions": [record], "current": record}, self.NOW),
                 cli.format_sessions({"sessions": [], "current": None}, self.NOW)]
        for text in texts:
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


class CliSessionTests(unittest.TestCase):
    def run_cli(self, *args, reply=None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(cli.Client, "request", return_value=reply) as request:
            try:
                code = cli.main(["--socket", "/nonexistent", *args])
            except SystemExit as exc:
                code = exc.code
        self.request = request
        return code, out.getvalue(), err.getvalue()

    RECORD = {"name": "Hades", "reason": "game", "start": int(time.time()) - 600, "seconds": 300,
              "cpu_max": 80, "gpu_max": 70, "cpu_rpm_max": 5000, "gpu_rpm_max": 5500,
              "failsafe": False, "power": True, "cooling": "coolboost"}

    def test_list(self):
        reply = {"ok": True, "status": {}, "sessions": [self.RECORD], "current": None,
                 "keep": 10, "min_seconds": 120}
        code, out, _ = self.run_cli("gra", "--sesje", reply=reply)
        self.assertEqual(code, 0)
        self.request.assert_called_once_with({"cmd": "sessions"})
        lines = out.splitlines()
        self.assertEqual(lines[0], "Sesje trybu gry, najnowsze na górze:")
        self.assertTrue(lines[2].startswith(("Hades. Dziś ", "Hades. Wczoraj ")), lines[2])
        self.assertTrue(lines[2].endswith(", 5 min. Najwyżej CPU 80°C, GPU 70°C."), lines[2])
        self.assertIn("nawiew gra --wyczysc-sesje", lines[-1])

    def test_current_session_comes_first(self):
        reply = {"ok": True, "sessions": [self.RECORD], "current": {**self.RECORD, "name": "Celeste"}}
        _, out, _ = self.run_cli("gra", "--sesje", reply=reply)
        self.assertTrue(out.splitlines()[2].startswith("Teraz: Celeste. Trwa od "))

    def test_empty_list(self):
        _, out, _ = self.run_cli("gra", "--sesje",
                                 reply={"ok": True, "sessions": [], "current": None})
        self.assertTrue(out.startswith("Brak zapisanych sesji. Lista pamięta 10 ostatnich"))

    def test_json(self):
        reply = {"ok": True, "status": {}, "sessions": [self.RECORD], "current": None}
        _, out, _ = self.run_cli("--json", "gra", "--sesje", reply=reply)
        self.assertEqual(json.loads(out), {"sessions": [self.RECORD], "current": None})

    def test_clear(self):
        code, out, _ = self.run_cli("gra", "--wyczysc-sesje",
                                    reply={"ok": True, "sessions": [], "current": None})
        self.assertEqual(code, 0)
        self.request.assert_called_once_with({"cmd": "clear_sessions"})
        self.assertEqual(out, "Zapisane sesje trybu gry są wyczyszczone.\n")

    def test_old_service_and_refusal(self):
        old = {"ok": False, "error": "Błędne żądanie: nieznane polecenie: 'sessions'"}
        code, _, err = self.run_cli("gra", "--sesje", reply=old)
        self.assertEqual(code, 1)
        self.assertIn("sudo systemctl restart nawiew", err)
        code, _, err = self.run_cli("gra", "--wyczysc-sesje",
                                    reply={"ok": False, "error": "Brak uprawnień."})
        self.assertEqual((code, err), (1, "nawiew: Brak uprawnień.\n"))

    def test_options_do_not_mix(self):
        self.assertEqual(self.run_cli("gra", "--sesje", "--dodaj", "obs")[0], 2)
        self.assertEqual(self.run_cli("gra", "--sesje", "--wyczysc-sesje")[0], 2)


if __name__ == "__main__":
    unittest.main()
