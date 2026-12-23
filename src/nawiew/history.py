"""The last half hour of temperatures and fan speeds, for the history charts.

nawiewd adds every status it computes; the window asks for a snapshot. Samples are
averaged over STEP_SECONDS, so half an hour is 360 points per field. Time comes from
the wall clock: a suspended laptop leaves a gap instead of joining the two ends.
"failsafe" is True for a step in which the failsafe held the fans at maximum at any
moment, so even a short episode stays visible.
"""

from collections import deque

STEP_SECONDS = 5
KEEP_SECONDS = 30 * 60
FIELDS = ("cpu_temp", "gpu_temp", "cpu_rpm", "gpu_rpm", "failsafe")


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
    return tuple(out)


class History:
    def __init__(self, step: float = STEP_SECONDS, keep: float = KEEP_SECONDS):
        self.step = step
        self.slots = max(1, int(round(keep / step)))
        self._reset()

    def _reset(self) -> None:
        self._samples: deque[tuple[int, tuple]] = deque()
        self._bucket: int | None = None
        self._sums = [0.0] * len(FIELDS)
        self._counts = [0] * len(FIELDS)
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

    def _average(self) -> tuple:
        out = []
        for i, field in enumerate(FIELDS):
            if not self._counts[i]:
                out.append(None)
                continue
            if field == "failsafe":
                out.append(self._sums[i] > 0)
                continue
            mean = self._sums[i] / self._counts[i]
            out.append(round(mean) if field.endswith("_rpm") else round(mean, 1))
        return tuple(out)

    def _flush(self) -> None:
        if any(self._counts):
            self._samples.append((self._bucket, self._average()))
        self._sums = [0.0] * len(FIELDS)
        self._counts = [0] * len(FIELDS)
        while self._samples and self._samples[0][0] <= self._bucket - self.slots:
            self._samples.popleft()

    def snapshot(self, now: float) -> dict:
        """Lists end at the step containing `now`; a missing step is None."""
        end = int(now // self.step)
        rows = dict(self._samples)
        if self._bucket is not None and any(self._counts):
            rows[self._bucket] = self._average()
        if end not in rows and end - 1 in rows:
            # A step has just begun and the next tick has not reached it yet. Ending on
            # it would turn the newest value into a gap about once in five requests.
            end -= 1
        start = end - self.slots + 1
        present = [b for b in rows if start <= b <= end]
        out: dict = {"step": self.step, "slots": self.slots,
                     "age": int(now - self._first) if self._first is not None else 0}
        first = min(present) if present else end + 1
        for i, field in enumerate(FIELDS):
            out[field] = [rows[b][i] if b in rows else None for b in range(first, end + 1)]
        return out
