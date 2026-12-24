"""Game mode sessions: what ran, for how long and how hot, for the last few games.

nawiewd passes every status to SessionLog.observe(). A session starts when game mode
turns on and ends when it turns off. The minute of cooling after the game belongs to the
session (its peaks and failsafe count), but not to the time played. Sessions shorter than
MIN_SECONDS, such as a short burst of load, are not kept.

The list is saved in sessions.json next to the settings, readable by root only. Anyone
may read it through the service, as with the status, and `clear()` forgets it.
"""

import json
import logging
import math
from pathlib import Path

from . import state

log = logging.getLogger(__name__)

MAX_SESSIONS = 10
MIN_SECONDS = 120
FILE_FORMAT = 1
MAX_FILE_BYTES = 64 * 1024
MAX_NAME = 128
REASONS = ("game", "app", "load")      # best first: a name found as a game wins over load
COOLING = ("coolboost", "max")
PEAKS = ("cpu_max", "gpu_max", "cpu_rpm_max", "gpu_rpm_max")


def _number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _record(data) -> dict | None:
    """A saved session checked field by field, or None if anything is off."""
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    if not isinstance(name, str) or not 0 < len(name) <= MAX_NAME or not name.isprintable():
        return None
    if data.get("reason") not in REASONS:
        return None
    start, seconds = data.get("start"), data.get("seconds")
    if not (_number(start) and start > 0 and _number(seconds) and seconds >= 0):
        return None
    out = {"name": name, "reason": data["reason"], "start": int(start), "seconds": int(seconds)}
    for key in PEAKS:
        value = data.get(key)
        if value is not None and not (_number(value) and 0 <= value < 100_000):
            return None
        out[key] = None if value is None else int(round(value))
    for key in ("failsafe", "power"):
        if not isinstance(data.get(key), bool):
            return None
        out[key] = data[key]
    if data.get("cooling") not in (None, *COOLING):
        return None
    out["cooling"] = data.get("cooling")
    return out


class SessionLog:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else None
        self.sessions: list[dict] = []          # newest first
        self._current: dict | None = None

    # ----- following game mode ----------------------------------------------

    def observe(self, status: dict, now: float) -> bool:
        """Follow game mode in one status; True when a finished session joined the list."""
        game = status.get("game")
        if not (isinstance(game, dict) and game.get("active") is True):
            return self.finish(now)
        cur = self._current
        if cur is None:
            since = game.get("since")
            start = since if _number(since) and 0 < since <= now else now
            cur = self._current = {"name": None, "reason": None, "start": start,
                                   "played": start, "failsafe": False, "power": False,
                                   "cooling": None, **{key: None for key in PEAKS}}
        name, reason = game.get("name"), game.get("reason")
        if isinstance(name, str) and name and reason in REASONS and (
                cur["reason"] is None or REASONS.index(reason) < REASONS.index(cur["reason"])):
            cur["name"], cur["reason"] = name, reason
        if game.get("cooldown") is None:
            cur["played"] = max(cur["played"], now)
        for chip in ("cpu", "gpu"):
            fan = status.get(chip) or {}
            for field, key in (("temp", f"{chip}_max"), ("rpm", f"{chip}_rpm_max")):
                value = fan.get(field)
                if _number(value) and (cur[key] is None or value > cur[key]):
                    cur[key] = value
        if status.get("failsafe_active") is True:
            cur["failsafe"] = True
        effect = game.get("effect")
        if effect == "max" or (effect == "coolboost" and cur["cooling"] is None):
            cur["cooling"] = effect
        if game.get("power") == "held":
            cur["power"] = True
        return False

    @staticmethod
    def _summary(cur: dict) -> dict | None:
        if cur["name"] is None:
            return None
        return _record({**cur, "seconds": max(0.0, cur["played"] - cur["start"])})

    def finish(self, now: float) -> bool:
        """End the session in progress, if any; True when it was long enough to keep."""
        cur, self._current = self._current, None
        if cur is None:
            return False
        record = self._summary(cur)
        if record is None or record["seconds"] < MIN_SECONDS:
            return False
        self.sessions.insert(0, record)
        del self.sessions[MAX_SESSIONS:]
        return True

    def clear(self) -> None:
        """Forget the saved sessions. A game still running is kept when it ends."""
        self.sessions = []

    def snapshot(self, now: float) -> dict:
        """The saved sessions, newest first, and the one in progress (or None)."""
        current = self._summary(self._current) if self._current else None
        return {"sessions": [dict(s) for s in self.sessions], "current": current,
                "keep": MAX_SESSIONS, "min_seconds": MIN_SECONDS}

    # ----- on disk ------------------------------------------------------------

    def save(self) -> None:
        if self.path is None:
            return
        data = {"format": FILE_FORMAT, "sessions": self.sessions}
        state.write_atomic(self.path, json.dumps(data, ensure_ascii=False, indent=1) + "\n",
                           ".sessions-", mode=0o600)

    def load(self) -> int:
        """Read the saved list; a missing file is an empty list, a damaged one is dropped."""
        if self.path is None:
            return 0
        try:
            with self.path.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return 0
        except OSError as exc:
            log.warning("Cannot read game sessions %s: %s", self.path, exc)
            return 0
        try:
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError("file too large")
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict) or data.get("format") != FILE_FORMAT:
                raise ValueError("unknown format")
            items = data.get("sessions")
            if not isinstance(items, list):
                raise ValueError("no session list")
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            log.warning("Game sessions %s are damaged, ignored: %s", self.path, exc)
            return 0
        records = [r for r in (_record(item) for item in items[:MAX_SESSIONS]) if r is not None]
        self.sessions = sorted(records, key=lambda r: r["start"], reverse=True)
        return len(self.sessions)
