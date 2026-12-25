"""nawiewd: the root service that owns the fans."""

import argparse
import asyncio
import grp
import logging
import os
import pwd
import signal
import socket
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import __version__, hardware, protocol, sdnotify, state
from .args import new_parser
from .controller import Controller
from .games import SCAN_SECONDS, GameWatch
from .history import DAY_KEEP_SECONDS, DAY_STEP_SECONDS, History
from .power import PowerHold
from .sessions import SessionLog

log = logging.getLogger("nawiewd")

DEFAULT_STATE = "/var/lib/nawiew/state.json"
HISTORY_FILE = "history.json"          # next to the settings, kept across restarts
DAY_FILE = "history-day.json"          # the last day, also saved now and then
DAY_SAVE_SECONDS = 15 * 60             # a crash or a power cut loses at most this much
SESSIONS_FILE = "sessions.json"        # the last game mode sessions, kept for good
ADMIN_GROUPS = ("sudo", "admin", "wheel", "nawiew")
BACKEND_RETRY_TICKS = 10
MAX_CLIENT_BUFFER = 256 * 1024
SLEEP_SECONDS = 15                     # this much sleep between two ticks ends a game session

Authorizer = Callable[[int, int, int], bool]


def slept_seconds() -> float:
    """Time the system spent suspended since boot: CLOCK_BOOTTIME counts it, CLOCK_MONOTONIC
    (the clock of the tick loop) does not."""
    return time.clock_gettime(time.CLOCK_BOOTTIME) - time.monotonic()


def default_authorize(pid: int, uid: int, gid: int) -> bool:
    """Root and members of the admin groups (or the nawiew group) may change settings."""
    if uid == 0:
        return True
    try:
        user = pwd.getpwuid(uid)
        groups = set(os.getgrouplist(user.pw_name, gid))
    except (KeyError, OSError):
        return False
    for name in ADMIN_GROUPS:
        try:
            if grp.getgrnam(name).gr_gid in groups:
                return True
        except KeyError:
            continue
    return False


def peer_credentials(writer: asyncio.StreamWriter) -> tuple[int, int, int]:
    sock = writer.get_extra_info("socket")
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", raw)


class Daemon:
    def __init__(self, controller: Controller, socket_path: str | Path,
                 authorize: Authorizer = default_authorize, interval: float = 1.0,
                 find_backend: Callable[[], hardware.Backend | None] | None = None,
                 history: History | None = None, history_path: str | Path | None = None,
                 games: GameWatch | None = None, scan_every: float = SCAN_SECONDS,
                 power: PowerHold | None = None, sessions: SessionLog | None = None,
                 slept: Callable[[], float] = slept_seconds, day: History | None = None,
                 day_path: str | Path | None = None):
        self.controller = controller
        self.slept = slept
        self._slept: float | None = None
        self.sessions = sessions if sessions is not None else SessionLog()
        self.games = games
        self.power = power
        self.scan_every = scan_every
        self._next_scan = 0.0
        self.history = history if history is not None else History()
        self.history_path = Path(history_path) if history_path is not None else None
        self.day = day if day is not None else History(DAY_STEP_SECONDS, DAY_KEEP_SECONDS,
                                                       peak=True)
        self.day_path = Path(day_path) if day_path is not None else None
        self._day_saved = 0.0
        self.socket_path = Path(socket_path)
        self.authorize = authorize
        self.interval = interval
        self.find_backend = find_backend
        self._subscribers: set[asyncio.StreamWriter] = set()
        self._stop = asyncio.Event()
        self._server: asyncio.base_events.Server | None = None
        self._ticks = 0

    # ----- lifecycle -----------------------------------------------------

    async def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        self._server = await asyncio.start_unix_server(
            self._handle, path=str(self.socket_path), limit=protocol.MAX_MESSAGE)
        # Everyone may read the status; changes are checked per request.
        os.chmod(self.socket_path, 0o666)
        log.info("Listening on %s", self.socket_path)

    async def run(self) -> None:
        for history, path, what in ((self.history, self.history_path, "History"),
                                    (self.day, self.day_path, "Day history")):
            if path is None:
                continue
            try:       # the fans matter more than the chart: never fail to start over it
                restored = history.restore(path, time.time())
            except Exception:
                log.exception("Cannot restore history from %s", path)
                restored = 0
            if restored:
                log.info("%s restored: %d steps", what, restored)
        self._day_saved = time.time()
        try:
            self.sessions.load()
        except Exception:
            log.exception("Cannot read game sessions")
        await self.start()
        await asyncio.to_thread(self.controller.tick)
        sdnotify.notify("READY=1\nSTATUS=Sterowanie wentylatorami aktywne")
        tick_task = asyncio.create_task(self._tick_loop())
        try:
            await self._stop.wait()
        finally:
            tick_task.cancel()
            await asyncio.gather(tick_task, return_exceptions=True)
            await self.close()

    def stop(self) -> None:
        self._stop.set()

    async def close(self) -> None:
        sdnotify.notify("STOPPING=1")
        if self._server is not None:
            self._server.close()
        for writer in list(self._subscribers):
            writer.close()
        self._subscribers.clear()
        await asyncio.to_thread(self.controller.shutdown)
        if self.power is not None:
            try:
                await asyncio.to_thread(self.power.release)
            except Exception:
                log.exception("Cannot give the power profile back")
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        log.info("Stopped, fans returned to Auto")
        if self.sessions.finish(time.time()):
            await self._save_sessions()
        for history, path in ((self.history, self.history_path), (self.day, self.day_path)):
            if path is not None:
                await self._save_history(history, path)

    async def _save_history(self, history: History, path: Path) -> None:
        try:
            await asyncio.to_thread(history.save, path)
        except Exception as exc:
            log.warning("Cannot save history to %s: %s", path, exc)

    async def _tick_loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_at = loop.time()
        while True:
            next_at += self.interval
            await asyncio.sleep(max(0.0, next_at - loop.time()))
            self._ticks += 1
            slept = self.slept()
            if self._slept is not None and slept - self._slept >= SLEEP_SECONDS:
                await self._woke_up(slept - self._slept)
            self._slept = slept
            if (self.controller.backend is None and self.find_backend is not None
                    and self._ticks % BACKEND_RETRY_TICKS == 0):
                backend = await asyncio.to_thread(self.find_backend)
                if backend is not None:
                    log.info("Fan driver found: %s", backend.label)
                    self.controller.backend = backend
            if self.games is not None and loop.time() >= self._next_scan:
                self._next_scan = loop.time() + self.scan_every
                await self._scan_games()
            try:
                status = await asyncio.to_thread(self.controller.tick)
            except Exception:  # never let the loop die, the watchdog would restart us
                log.exception("Control loop error")
                continue
            now = time.time()
            self.history.add(status, now)
            self.day.add(status, now)
            if self.day_path is not None and not 0 <= now - self._day_saved < DAY_SAVE_SECONDS:
                self._day_saved = now
                await self._save_history(self.day, self.day_path)
            if self.sessions.observe(status, now):
                await self._session_ended()
            self._broadcast(status)
            sdnotify.notify("WATCHDOG=1")

    async def _woke_up(self, seconds: float) -> None:
        """The laptop slept. The hours asleep are not play: the session ends where it was
        and a game still running starts a new one."""
        log.info("Woke up after %d min of sleep", round(seconds / 60))
        if self.sessions.finish(time.time()):
            await self._session_ended()
        if self.games is not None:
            self.games.resumed()
            self._next_scan = 0.0          # this tick, so the status carries the new start

    async def _session_ended(self) -> None:
        session = self.sessions.sessions[0]
        log.info("Game session saved: %s, %d min", session["name"],
                 round(session["seconds"] / 60))
        await self._save_sessions()

    async def _save_sessions(self) -> None:
        try:
            await asyncio.to_thread(self.sessions.save)
        except Exception as exc:   # the list is a convenience, the fans are not
            log.warning("Cannot save game sessions: %s", exc)

    async def _scan_games(self) -> None:
        s = self.controller.settings
        try:
            info = await asyncio.to_thread(self.games.scan, s.game_detect, list(s.game_apps))
        except Exception:  # the fans matter more than game mode
            log.exception("Game detection error")
            info = None
        if self.power is not None:
            wanted = bool(info and info.get("active") and s.game_power
                          and s.game_detect != "off")
            try:
                held = await asyncio.to_thread(self.power.update, wanted)
            except Exception:
                log.exception("Power profile error")
                held = "failed"
            if info is not None:
                info = {**info, "power": held}
        self.controller.set_game(info)

    # ----- clients -------------------------------------------------------

    def _broadcast(self, status: dict) -> None:
        data = protocol.encode({"event": "status", "status": status})
        for writer in list(self._subscribers):
            transport = writer.transport
            if transport.is_closing() or transport.get_write_buffer_size() > MAX_CLIENT_BUFFER:
                self._subscribers.discard(writer)
                writer.close()
                continue
            writer.write(data)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            pid, uid, gid = peer_credentials(writer)
        except OSError:
            writer.close()
            return
        try:
            while not self._stop.is_set():
                try:
                    line = await reader.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    writer.write(protocol.encode({"ok": False, "error": "wiadomość jest za długa"}))
                    break
                if not line:
                    break
                if not line.strip():
                    continue
                reply = await self._process(line, writer, pid, uid, gid)
                writer.write(protocol.encode(reply))
                await writer.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            self._subscribers.discard(writer)
            writer.close()

    async def _process(self, line: bytes, writer: asyncio.StreamWriter,
                       pid: int, uid: int, gid: int) -> dict:
        req_id = None
        try:
            raw = protocol.decode(line)
            req_id = raw.get("id")
            if req_id is not None and not isinstance(req_id, (int, str)):
                req_id = None
            req = protocol.validate_request(raw)
        except protocol.ProtocolError as exc:
            return self._reply(req_id, ok=False, error=f"Błędne żądanie: {exc}")

        cmd = req["cmd"]
        if cmd in protocol.WRITE_COMMANDS and not self.authorize(pid, uid, gid):
            log.warning("Rejected %s from uid %d", cmd, uid)
            return self._reply(req_id, ok=False, error=(
                "Brak uprawnień. Zmiany mogą wprowadzać administratorzy (grupa sudo) "
                "i członkowie grupy nawiew."))

        c = self.controller
        try:
            if cmd == "set_mode":
                await asyncio.to_thread(c.set_mode, req["mode"])
            elif cmd == "set_custom":
                await asyncio.to_thread(c.set_custom, req["cpu"], req["gpu"])
            elif cmd == "set_coolboost":
                await asyncio.to_thread(c.set_coolboost, req["on"])
            elif cmd == "set_settings":
                changes = {k: v for k, v in req.items() if k != "cmd"}
                await asyncio.to_thread(c.update_settings, **changes)
            elif cmd == "clear_sessions":
                self.sessions.clear()
                await self._save_sessions()
        except ValueError as exc:
            return self._reply(req_id, ok=False, error=str(exc))

        if cmd in protocol.WRITE_COMMANDS:
            log.info("%s by uid %d: %s", cmd, uid, {k: v for k, v in req.items() if k != "cmd"})
            if any(key.startswith("game_") for key in req):
                self._next_scan = 0.0         # act on game mode changes within a second
            status = await asyncio.to_thread(c.tick)
            self._broadcast(status)
        else:
            status = await asyncio.to_thread(c.status)
        if cmd == "subscribe":
            self._subscribers.add(writer)
        if cmd == "history":
            history = self.day if req.get("range") == "day" else self.history
            return self._reply(req_id, ok=True, status=status,
                               history=history.snapshot(time.time()))
        if cmd in ("sessions", "clear_sessions"):
            return self._reply(req_id, ok=True, status=status,
                               **self.sessions.snapshot(time.time()))
        return self._reply(req_id, ok=True, status=status)

    @staticmethod
    def _reply(req_id, **fields) -> dict:
        if req_id is not None:
            fields["id"] = req_id
        return fields


def _interval(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"„{text}” to nie jest liczba") from None
    if not 0.2 <= value <= 10:
        raise argparse.ArgumentTypeError("odstęp musi mieścić się w zakresie 0,2-10 s")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = new_parser("nawiewd", "Usługa sterująca wentylatorami. Zwykle uruchamia ją systemd.")
    p.add_argument("--socket", default=protocol.DEFAULT_SOCKET, metavar="ŚCIEŻKA",
                   help=f"gniazdo dla klientów (domyślnie {protocol.DEFAULT_SOCKET})")
    p.add_argument("--state", default=DEFAULT_STATE, metavar="PLIK",
                   help=f"plik z zapisanymi ustawieniami (domyślnie {DEFAULT_STATE})")
    p.add_argument("--backend", choices=("auto", "mock"), default="auto",
                   help="auto: prawdziwy sterownik, mock: symulator bez sprzętu")
    p.add_argument("--sysfs-root", default="/sys", metavar="ŚCIEŻKA",
                   help="katalog sysfs (do testów, domyślnie /sys)")
    p.add_argument("--interval", type=_interval, default=1.0, metavar="SEKUNDY",
                   help="odstęp między cyklami sterowania (domyślnie 1)")
    p.add_argument("--verbose", action="store_true", help="więcej komunikatów w dzienniku")
    p.add_argument("--version", action="version", version=f"nawiewd {__version__}",
                   help="pokaż wersję i zakończ")
    return p


def parse_args(argv: list[str]) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    under_systemd = "JOURNAL_STREAM" in os.environ
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s" if under_systemd
        else "%(asctime)s %(levelname)s %(message)s")

    settings = state.load_settings(Path(args.state))
    if args.backend == "mock":
        backend = hardware.MockBackend()
        finder = None
        authorize: Authorizer = lambda *_: True  # simulator: nothing to protect
    else:
        root = Path(args.sysfs_root)
        backend = hardware.find_backend(root)
        finder = lambda: hardware.find_backend(root)  # noqa: E731
        authorize = default_authorize
        if backend is None:
            log.error("No fan driver found, will keep looking")
        else:
            log.info("Fan driver: %s (%s)", backend.label, backend.path)

    controller = Controller(backend, settings, Path(args.state))
    daemon = Daemon(controller, args.socket, authorize, args.interval, finder,
                    history_path=Path(args.state).with_name(HISTORY_FILE), games=GameWatch(),
                    day_path=Path(args.state).with_name(DAY_FILE),
                    sessions=SessionLog(Path(args.state).with_name(SESSIONS_FILE)),
                    # The simulator must not change the real power profile.
                    power=PowerHold() if args.backend != "mock" else None)

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, daemon.stop)
        await daemon.run()

    asyncio.run(runner())
    return 0


if __name__ == "__main__":
    sys.exit(main())
