"""Game mode: nawiewd notices games and demanding applications.

Every SCAN_SECONDS the service looks through /proc, at what any user may read
there: program names, command lines and used processor time. Only the name of
what was found is kept (in the journal and in the session list, sessions.py), and
nothing leaves the computer. What counts, in this order:

* a game: a Steam game (Steam starts every game through its "reaper" helper),
  a Windows program run by Wine or Proton (Steam, Lutris, Heroic, Bottles),
  or anything started inside gamescope or by lutris-wrapper;
* an application from the user's own list, matched by program name;
* with detection set to "all", any heavy load that lasts: on average at least
  LOAD_ON of all processor threads busy over LOAD_WINDOW seconds.

A session lasts as long as something is found, plus COOLDOWN_SECONDS: the
laptop is still hot right after a game, and a game that restarts should not
make the fans jump down and up again.
"""

import logging
import math
import os
import time
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

from . import state

log = logging.getLogger(__name__)

SCAN_SECONDS = 5
COOLDOWN_SECONDS = 60
LOAD_WINDOW = 30
LOAD_ON = 0.6
LOAD_OFF = 0.4
MIN_UID = 1000              # people's processes: system services are not games
MAX_CMDLINE = 4096
MAX_TREE = 2000             # processes looked at below one launcher

LAUNCHERS = {"gamescope", "lutris-wrapper"}
# Programs between a launcher and the game: never the name shown for a game.
HELPERS = {
    "reaper", "steam-launch-wrapper", "pressure-vessel-wrap", "pressure-vessel-adverb",
    "pv-bwrap", "srt-bwrap", "bwrap", "pv-adverb", "steam-runtime-launcher-service",
    "steam-runtime-launcher-interface-0", "wineserver", "wine", "wine64", "wine-preloader",
    "wine64-preloader", "proton", "python", "python3", "sh", "bash", "dash", "env",
    "gamescope", "gamescopereaper", "gamemoderun", "lutris-wrapper", "timeout",
}
# Windows programs every Wine prefix runs by itself, outside C:\windows too.
WINE_SYSTEM = {
    "steam.exe", "steamwebhelper.exe", "start.exe", "explorer.exe", "services.exe",
    "winedevice.exe", "plugplay.exe", "svchost.exe", "rpcss.exe", "conhost.exe", "tabtip.exe",
    "winemenubuilder.exe", "rundll32.exe", "wineboot.exe", "cmd.exe", "crashpad_handler.exe",
    "msiexec.exe", "regsvr32.exe", "iexplore.exe", "mscorsvw.exe", "ngen.exe",
}


@dataclass
class Proc:
    pid: int
    ppid: int
    comm: str
    argv: list[str]
    start: int          # start time in clock ticks: tells a reused pid apart
    ticks: int          # user plus system processor time in clock ticks


def _read(path: str, limit: int = MAX_CMDLINE) -> bytes | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(limit)
    except OSError:
        return None


def parse_stat(data: bytes) -> tuple[str, int, int, int] | None:
    """(name, parent pid, start time, processor time) from /proc/PID/stat."""
    text = data.decode("utf-8", "replace")
    left, right = text.find("("), text.rfind(")")
    if left < 0 or right < left:
        return None
    rest = text[right + 1:].split()
    try:
        return text[left + 1:right], int(rest[1]), int(rest[19]), int(rest[11]) + int(rest[12])
    except (IndexError, ValueError):
        return None


def read_processes(proc: Path, min_uid: int = MIN_UID) -> dict[int, Proc]:
    """Processes of ordinary users, by pid. Ones that end while being read are skipped."""
    found: dict[int, Proc] = {}
    try:
        entries = os.scandir(proc)
    except OSError:
        return found
    with entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid < min_uid:
                    continue
            except OSError:
                continue
            raw = _read(os.path.join(entry.path, "stat"))
            parsed = parse_stat(raw) if raw else None
            if parsed is None:
                continue
            comm, ppid, start, ticks = parsed
            cmd = _read(os.path.join(entry.path, "cmdline")) or b""
            argv = [part.decode("utf-8", "replace") for part in cmd.split(b"\0") if part]
            pid = int(entry.name)
            found[pid] = Proc(pid, ppid, comm, argv, start, ticks)
    return found


def cpu_totals(proc: Path) -> tuple[int, int] | None:
    """(busy, all) clock ticks of the whole processor since boot, from /proc/stat."""
    raw = _read(os.path.join(proc, "stat"), 1024)
    if not raw:
        return None
    first = raw.split(b"\n", 1)[0].split()
    if not first or first[0] != b"cpu":
        return None
    try:
        values = [int(v) for v in first[1:9]]
    except ValueError:
        return None
    if len(values) < 5:
        return None
    total = sum(values)
    return total - values[3] - values[4], total      # idle and iowait are not work


def base_name(arg: str) -> str:
    """Last part of a path, Windows paths included."""
    return arg.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def windows_program(p: Proc) -> str | None:
    """Name of the Windows program, if Wine or Proton runs it and it is not Wine's own."""
    if not p.argv:
        return None
    path = p.argv[0].replace("\\", "/").lower()
    name = base_name(p.argv[0])
    if (not name.lower().endswith(".exe") or name.lower() in WINE_SYSTEM
            or path.startswith("c:/windows/") or "/windows/system32/" in path
            or "/windows/syswow64/" in path):
        return None
    return name[:-4] or None


def display_name(p: Proc) -> str:
    """The name a person recognises: the full program name where the kernel cuts it."""
    exe = windows_program(p)
    if exe:
        return exe
    full = base_name(p.argv[0]) if p.argv else ""
    if full and p.comm and full.startswith(p.comm):
        return full
    return p.comm or full


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0] if "." in name[1:] else name


def match_key(name: str) -> str:
    """How a name from the user's list is compared: case and ".exe" do not matter."""
    name = name.strip().casefold()
    return name[:-4] if name.endswith(".exe") else name


def keys(p: Proc) -> set[str]:
    """Names a list entry may use for this process."""
    names = {p.comm}
    if p.argv:
        full = base_name(p.argv[0])
        names |= {full, _stem(full)}
    exe = windows_program(p)
    if exe:
        names.add(exe)
    return {match_key(n) for n in names if n}


def is_launcher(p: Proc) -> str | None:
    """A fallback name if p starts games, else None."""
    first = base_name(p.argv[0]) if p.argv else ""
    if first == "reaper" and "SteamLaunch" in p.argv:
        app = next((a[6:] for a in p.argv if a.startswith("AppId=")), None)
        return f"gra Steam {app}" if app else "gra Steam"
    for text in (p.argv[0] if p.argv else "", p.comm):
        if text.startswith("lutris-wrapper"):
            # Lutris names the wrapper after the game: "lutris-wrapper: Title".
            return text.partition(": ")[2].strip() or "gra z Lutris"
    if "gamescope" in (first, p.comm):
        return "gamescope"
    return None


class GameWatch:
    """Finds games and demanding applications and keeps the game mode session."""

    def __init__(self, proc: str | Path = "/proc", min_uid: int = MIN_UID,
                 clock=time.monotonic, wall=time.time, clock_ticks: int | None = None):
        self.proc = Path(proc)
        self.min_uid = min_uid
        self.clock = clock
        self.wall = wall
        self.hz = clock_ticks or os.sysconf("SC_CLK_TCK")
        self._seen: dict[int, tuple[int, int]] = {}
        self._last_scan: float | None = None
        self._last_cpu: tuple[tuple[int, int], float] | None = None
        self._load: deque[tuple[float, float, float, Counter]] = deque()
        self._loaded = False
        self.active = False
        self.name: str | None = None
        self.reason: str | None = None
        self._since: float | None = None
        self._last_found = 0.0
        self._found_now = False

    # ----- one look at the processes --------------------------------------

    def _usage(self, procs: dict[int, Proc], now: float) -> dict[int, float]:
        """Processor threads each process kept busy since the last scan."""
        usage: dict[int, float] = {}
        elapsed = None if self._last_scan is None else now - self._last_scan
        for pid, p in procs.items():
            before = self._seen.get(pid)
            if elapsed and elapsed > 0 and before and before[0] == p.start:
                usage[pid] = max(p.ticks - before[1], 0) / self.hz / elapsed
        self._seen = {pid: (p.start, p.ticks) for pid, p in procs.items()}
        self._last_scan = now
        return usage

    def _note_load(self, procs: dict[int, Proc], usage: dict[int, float], now: float) -> None:
        totals = cpu_totals(self.proc)
        before = self._last_cpu
        self._last_cpu = None if totals is None else (totals, now)
        if totals is None or before is None or totals[1] <= before[0][1]:
            return
        busy = (totals[0] - before[0][0]) / (totals[1] - before[0][1])
        who: Counter = Counter()
        for pid, used in usage.items():
            who[display_name(procs[pid])] += used
        self._load.append((before[1], now, min(max(busy, 0.0), 1.0), who))
        while self._load and self._load[0][1] < now - LOAD_WINDOW:
            self._load.popleft()

    def _heavy(self, now: float) -> list[str] | None:
        """Programs behind the load, busiest first, while it lasts; else None."""
        if not self._load:
            self._loaded = False
            return None
        span = sum(end - start for start, end, _b, _w in self._load)
        mean = (sum((end - start) * busy for start, end, busy, _w in self._load) / span
                if span > 0 else 0.0)
        covered = now - self._load[0][0] >= LOAD_WINDOW
        if not self._loaded and covered and mean >= LOAD_ON:
            self._loaded = True
        elif self._loaded and mean < LOAD_OFF:
            self._loaded = False
        if not self._loaded:
            return None
        who: Counter = Counter()
        for _s, _e, _b, part in self._load:
            who.update(part)
        return [name for name, _used in who.most_common()] or ["wiele programów"]

    def _find(self, procs: dict[int, Proc], usage: dict[int, float], detect: str,
              apps: list[str], now: float) -> tuple[str, list[str]] | None:
        """(reason, names found, the busiest first), or None."""
        children: dict[int, list[int]] = {}
        for p in procs.values():
            children.setdefault(p.ppid, []).append(p.pid)

        def best(pids) -> tuple[float, int, str] | None:
            ranked = [(usage.get(pid, 0.0), pid, display_name(procs[pid])) for pid in pids
                      if procs[pid].comm not in HELPERS
                      and display_name(procs[pid]) not in HELPERS
                      and (not procs[pid].argv
                           or not base_name(procs[pid].argv[0]).lower().endswith(".exe")
                           or windows_program(procs[pid]))]
            return max(ranked) if ranked else None

        games: list[tuple[float, int, str]] = []
        for p in procs.values():
            fallback = is_launcher(p)
            if fallback is not None:
                below, todo = [], list(children.get(p.pid, ()))
                while todo and len(below) < MAX_TREE:
                    pid = todo.pop()
                    below.append(pid)
                    todo.extend(children.get(pid, ()))
                games.append(best(below) or (usage.get(p.pid, 0.0), p.pid, fallback))
            exe = windows_program(p)
            if exe:
                games.append((usage.get(p.pid, 0.0), p.pid, exe))
        if games:
            return "game", _ranked(games)

        wanted = {match_key(a): a for a in apps}
        hits = [(usage.get(p.pid, 0.0), p.pid, wanted[k]) for p in procs.values()
                for k in keys(p) & wanted.keys()]
        if hits:
            return "app", _ranked(hits)

        if detect == "all":
            heavy = self._heavy(now)
            if heavy:
                return "load", heavy
        return None

    def scan(self, detect: str, apps: list[str]) -> dict:
        """Look at the processes once and move the session on. Returns `info()`."""
        now = self.clock()
        procs = read_processes(self.proc, self.min_uid)
        usage = self._usage(procs, now)
        self._note_load(procs, usage, now)
        found = None
        if detect in state.GAME_DETECT and detect != "off":
            found = self._find(procs, usage, detect, apps, now)
        if detect == "all" and found and found[0] != "load":
            self._heavy(now)              # keeps the load state current behind a game
        self._advance(found, now, detect == "off")
        return self.info()

    def _advance(self, found: tuple[str, list[str]] | None, now: float, off: bool) -> None:
        self._found_now = found is not None
        if found is not None:
            reason, names = found
            # The name stays while that program is still there: two busy
            # processes of one game must not swap places every scan.
            name = self.name if reason == self.reason and self.name in names else names[0]
            if not self.active:
                self.active = True
                self._since = self.wall()
                log.info("Game mode on: %s (%s)", name, reason)
            elif (self.reason, self.name) != (reason, name):
                log.info("Game mode now for: %s (%s)", name, reason)
            self.reason, self.name = reason, name
            self._last_found = now
        elif self.active and (off or now - self._last_found >= COOLDOWN_SECONDS):
            minutes = round((self.wall() - (self._since or self.wall())) / 60)
            log.info("Game mode off after %d min", minutes)
            self.active = False
            self.reason = self.name = self._since = None

    def resumed(self) -> None:
        """The laptop slept: a game still running starts a new game mode period now."""
        if self.active:
            self._since = self.wall()
            log.info("Game mode goes on after sleep: %s (%s)", self.name, self.reason)

    def info(self) -> dict:
        cooldown = None
        if self.active and not self._found_now:
            left = COOLDOWN_SECONDS - (self.clock() - self._last_found)
            cooldown = max(math.ceil(left), 0)
        return {"active": self.active, "name": self.name, "reason": self.reason,
                "since": self._since, "cooldown": cooldown, "power": "off"}


def _ranked(found: list[tuple[float, int, str]]) -> list[str]:
    """Names from (processor use, pid, name), busiest and then newest first, no repeats."""
    return list(dict.fromkeys(name for _u, _p, name in sorted(found, reverse=True)))


def idle_info() -> dict:
    """The game mode status before the first scan, or with detection unavailable."""
    return {"active": False, "name": None, "reason": None, "since": None, "cooldown": None,
            "power": "off"}
