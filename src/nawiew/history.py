"""The last half hour of temperatures and fan speeds, for the history charts, and the
last day.

nawiewd adds every status it computes; the window asks for a snapshot. Samples are
averaged over STEP_SECONDS, so half an hour is 360 points per field. The day keeps the
highest value of each minute instead (`peak`), 1440 points: a short burst of heat in
the evening must not melt into a mean. Time comes from
the wall clock: a suspended laptop leaves a gap instead of joining the two ends.
"failsafe" is True for a step in which the failsafe held the fans at maximum at any
moment, so even a short episode stays visible. "game" works the same way for game mode.

nawiewd saves the steps when it stops and takes them back when it starts, so a restart
or a package upgrade leaves a short gap instead of an empty chart.
"""

import json
import logging
import math
from collections import deque
from pathlib import Path

from . import state

log = logging.getLogger(__name__)

STEP_SECONDS = 5
KEEP_SECONDS = 30 * 60
DAY_STEP_SECONDS = 60
DAY_KEEP_SECONDS = 24 * 3600
RANGES = ("recent", "day")             # what the history request may ask for
FIELDS = ("cpu_temp", "gpu_temp", "cpu_rpm", "gpu_rpm", "failsafe", "game")
FLAGS = ("failsafe", "game")         # True for a step if it was on at any moment
FILE_FORMAT = 1
MAX_FILE_BYTES = 1 << 20
MAX_SAVED_STEPS = 10_000


def _number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _parse(data, step: float, peak: bool = False) -> list[tuple[int, tuple]] | None:
    """Steps from a saved file in FIELDS order, or None if anything is off."""
    if not isinstance(data, dict) or data.get("format") != FILE_FORMAT or data.get("step") != step:
        return None
    if data.get("peak", False) is not peak:
        return None
    names, samples = data.get("fields"), data.get("samples")
    if (not isinstance(names, list) or not all(isinstance(n, str) for n in names)
            or not isinstance(samples, list) or len(samples) > MAX_SAVED_STEPS):
        return None
    where = {name: i for i, name in enumerate(names)}
    rows: list[tuple[int, tuple]] = []
    for item in samples:
        if not (isinstance(item, list) and len(item) == 2 and isinstance(item[0], int)
                and not isinstance(item[0], bool) and isinstance(item[1], list)
                and len(item[1]) == len(names)):
            return None
        bucket, saved = item
        if rows and bucket <= rows[-1][0]:
            return None
        values = []
        for field in FIELDS:
            value = saved[where[field]] if field in where else None
            ok = isinstance(value, bool) if field in FLAGS else _number(value)
            if value is not None and not ok:
                return None
            values.append(value)
        rows.append((bucket, tuple(values)))
    return rows


def _values(status: dict) -> tuple:
    out = []
    for chip in ("cpu", "gpu"):
        fan = status.get(chip) or {}
        out.append(fan.get("temp"))
    for chip in ("cpu", "gpu"):
        fan = status.get(chip) or {}
        out.append(fan.get("rpm"))
    active = status.get("failsafe_active")
    out.append(None if active is None else bool(active))
    game = status.get("game")             # absent before 1.0.6
    out.append(bool(game.get("active")) if isinstance(game, dict) else None)
    return tuple(out)


class History:
    def __init__(self, step: float = STEP_SECONDS, keep: float = KEEP_SECONDS,
                 peak: bool = False):
        self.step = step
        self.slots = max(1, int(round(keep / step)))
        self.peak = peak
        self._reset()

    def _reset(self) -> None:
        self._samples: deque[tuple[int, tuple]] = deque()
        self._bucket: int | None = None
        self._sums = [0.0] * len(FIELDS)
        self._counts = [0] * len(FIELDS)
        self._peaks: list[float | None] = [None] * len(FIELDS)
        self._first: float | None = None

    def add(self, status: dict, now: float) -> None:
        bucket = int(now // self.step)
        if self._bucket is not None and bucket < self._bucket:
            self._reset()             # the clock went back: start over
        if self._bucket is not None and bucket != self._bucket:
            self._flush()
        if self._first is None:
            self._first = now
        self._bucket = bucket
        for i, value in enumerate(_values(status)):
            if value is not None:
                self._sums[i] += value
                self._counts[i] += 1
                if self._peaks[i] is None or value > self._peaks[i]:
                    self._peaks[i] = value

    def _average(self) -> tuple:
        out = []
        for i, field in enumerate(FIELDS):
            if not self._counts[i]:
                out.append(None)
                continue
            if field in FLAGS:
                out.append(self._sums[i] > 0)
                continue
            value = self._peaks[i] if self.peak else self._sums[i] / self._counts[i]
            out.append(round(value) if field.endswith("_rpm") else round(value, 1))
        return tuple(out)

    def _flush(self) -> None:
        if any(self._counts):
            if self._samples and self._samples[-1][0] == self._bucket:
                self._samples.pop()   # restored from a file: the new readings replace it
            self._samples.append((self._bucket, self._average()))
        self._sums = [0.0] * len(FIELDS)
        self._counts = [0] * len(FIELDS)
        self._peaks = [None] * len(FIELDS)
        while self._samples and self._samples[0][0] <= self._bucket - self.slots:
            self._samples.popleft()

    def _rows(self) -> dict[int, tuple]:
        rows = dict(self._samples)
        if self._bucket is not None and any(self._counts):
            rows[self._bucket] = self._average()
        return rows

    def snapshot(self, now: float) -> dict:
        """Lists end at the step containing `now`; a missing step is None."""
        end = int(now // self.step)
        rows = self._rows()
        if end not in rows and end - 1 in rows:
            # A step has just begun and the next tick has not reached it yet. Ending on
            # it would turn the newest value into a gap about once in five requests.
            end -= 1
        start = end - self.slots + 1
        present = [b for b in rows if start <= b <= end]
        out: dict = {"step": self.step, "slots": self.slots, "peak": self.peak,
                     "age": int(now - self._first) if self._first is not None else 0}
        first = min(present) if present else end + 1
        for i, field in enumerate(FIELDS):
            out[field] = [rows[b][i] if b in rows else None for b in range(first, end + 1)]
        return out

    # ----- across restarts -------------------------------------------------

    def dump(self) -> dict:
        """Everything load() needs, the step in progress included."""
        out = {"format": FILE_FORMAT, "step": self.step, "fields": list(FIELDS),
               "first": self._first,
               "samples": [[b, list(v)] for b, v in sorted(self._rows().items())]}
        if self.peak:
            out["peak"] = True             # only the day file; 1.0.7 reads the other one
        return out

    def load(self, data, now: float) -> int:
        """Take over steps written by dump() that still fit the window; returns how many.

        A file that does not match in any detail is ignored whole, and so is one with
        steps after `now`: the clock went back, as add() treats it."""
        rows = _parse(data, self.step, self.peak)
        end = int(now // self.step)
        if not rows or rows[-1][0] > end:
            return 0
        kept = [(b, v) for b, v in rows if b > end - self.slots]
        if not kept:
            return 0
        self._reset()
        self._samples.extend(kept)
        first, oldest = data.get("first"), kept[0][0] * self.step
        self._first = first if _number(first) and first <= oldest + self.step else oldest
        return len(kept)

    def save(self, path: Path) -> None:
        state.write_atomic(path, json.dumps(self.dump(), separators=(",", ":")) + "\n",
                           ".history-")

    def restore(self, path: Path, now: float) -> int:
        """Load the file save() wrote and remove it, so it is used once.

        A missing file is a fresh start; a damaged one is logged and dropped."""
        path = Path(path)
        try:
            with path.open("rb") as fh:
                raw = fh.read(MAX_FILE_BYTES + 1)
        except FileNotFoundError:
            return 0
        except OSError as exc:
            log.warning("Cannot read saved history %s: %s", path, exc)
            return 0
        try:
            path.unlink()
        except OSError as exc:
            log.warning("Cannot remove saved history %s: %s", path, exc)
        if len(raw) > MAX_FILE_BYTES:
            log.warning("Saved history %s is too large, ignored", path)
            return 0
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            log.warning("Saved history %s is damaged, ignored: %s", path, exc)
            return 0
        return self.load(data, now)
