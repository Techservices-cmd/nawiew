"""Geometry and wording of the history charts. No GTK here, so it is testable.

A chart spans a fixed number of slots: half an hour of 5 s steps, or a day of minutes.
The newest value sits at the right edge; shorter histories start further right, gaps
break the line.
`box` is the plot area: (left, top, width, height) in pixels.
"""

import math
from collections.abc import Callable, Sequence

Box = tuple[float, float, float, float]
Values = Sequence[float | None]


def axis(series: Sequence[Values], steps: Sequence[float], min_span: float,
         include: Sequence[float] = (), floor: float | None = None,
         max_lines: int = 5) -> tuple[float, float, list[float]]:
    """(low, high, gridlines): both ends on the finest step that gives few gridlines."""
    values = [v for s in series for v in s if v is not None] + list(include)
    low = min(values) if values else (floor or 0)
    high = max(values) if values else low
    for step in steps:
        lo = floor if floor is not None else math.floor(low / step) * step
        hi = math.ceil(high / step) * step
        if hi - lo < min_span:
            hi = lo + math.ceil(min_span / step) * step
        lines = int(round((hi - lo) / step)) + 1
        if lines <= max_lines:
            break
    return lo, hi, [lo + i * step for i in range(lines)]


def spans_fit(spans: Sequence[tuple[float, float]], gap: float) -> bool:
    """Do labels occupying these x spans leave at least `gap` between neighbours?"""
    ordered = sorted(spans)
    return all(b[0] - a[1] >= gap for a, b in zip(ordered, ordered[1:]))


def x_of(index: int, n: int, slots: int, box: Box) -> float:
    left, _top, width, _height = box
    slot = slots - n + index
    return left + width * slot / max(1, slots - 1)


def _y_of(value: float, lo: float, hi: float, box: Box) -> float:
    _left, top, _width, height = box
    share = (value - lo) / (hi - lo) if hi > lo else 0.0
    return top + height * (1 - min(1.0, max(0.0, share)))


def polylines(values: Values, slots: int, lo: float, hi: float,
              box: Box) -> list[list[tuple[float, float]]]:
    """Runs of consecutive samples as point lists; a gap (None) starts a new run."""
    lines: list[list[tuple[float, float]]] = []
    run: list[tuple[float, float]] = []
    n = len(values)
    for i, value in enumerate(values):
        if value is None:
            if run:
                lines.append(run)
            run = []
            continue
        run.append((x_of(i, n, slots, box), _y_of(value, lo, hi, box)))
    if run:
        lines.append(run)
    return lines


def point(values: Values, index: int, slots: int, lo: float, hi: float,
          box: Box) -> tuple[float, float] | None:
    value = values[index] if 0 <= index < len(values) else None
    if value is None:
        return None
    return x_of(index, len(values), slots, box), _y_of(value, lo, hi, box)


def index_at(x: float, n: int, slots: int, box: Box) -> int | None:
    """The sample nearest to pointer position x, or None outside the data."""
    left, _top, width, _height = box
    if n == 0 or not left - 4 <= x <= left + width + 4:
        return None
    slot = round((x - left) / width * (slots - 1))
    index = slot - (slots - n)
    if index < 0:
        return None
    return min(index, n - 1)


def nudge(index: int | None, n: int, delta: int) -> int | None:
    """Move a keyboard-chosen sample by delta, staying inside the data.

    With nothing chosen yet the first press picks the newest sample, so the reader
    starts at "now" and walks back. None when there is no data at all.
    """
    if n <= 0:
        return None
    if index is None:
        return n - 1
    return min(n - 1, max(0, min(index, n - 1) + delta))


def labels_fit(ys: Sequence[float], min_gap: float) -> bool:
    """End labels only when every pair of line ends is at least min_gap apart."""
    ordered = sorted(ys)
    return all(b - a >= min_gap for a, b in zip(ordered, ordered[1:]))


def stats(values: Values) -> tuple[float | None, float, float] | None:
    """(latest, highest, mean) ignoring gaps; latest is None if the last step is a gap."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    return values[-1], max(present), sum(present) / len(present)


SPARK = "▁▂▃▄▅▆▇█"


def sparkline(values: Values, lo: float, hi: float, slots: int, group: int) -> str:
    """Whole window as text: one block per `group` steps showing their highest value.

    The newest step is the last character, as on the charts; a space means no data.
    """
    padded = [None] * max(0, slots - len(values)) + list(values[-slots:])
    out = []
    for i in range(0, slots, group):
        present = [v for v in padded[i:i + group] if v is not None]
        if not present:
            out.append(" ")
            continue
        share = (max(present) - lo) / (hi - lo) if hi > lo else 0.0
        out.append(SPARK[min(len(SPARK) - 1, max(0, int(share * len(SPARK))))])
    return "".join(out)


def ago(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds <= 0:
        return "teraz"
    if seconds >= 3600:
        return f"{_hours(seconds)} temu"
    minutes, rest = divmod(seconds, 60)
    if not minutes:
        return f"{rest} s temu"
    return f"{minutes} min {rest} s temu" if rest else f"{minutes} min temu"


def _hours(seconds: int) -> str:
    """"2 h 5 min" or "2 h": past an hour the seconds no longer matter."""
    hours, minutes = divmod(seconds // 60, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def since(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"od {seconds} s"
    if seconds < 3600:
        return f"od {seconds // 60} min"
    return f"od {seconds // 3600} h"


def duration(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds >= 3600:
        return _hours(seconds)
    minutes, rest = divmod(seconds, 60)
    if not minutes:
        return f"{rest} s"
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def span(slots: int, step: float) -> float:
    return slots * step


def window_name(slots: int, step: float) -> str:
    """"Ostatnie 30 minut", "Ostatnie 24 godziny": the opening words of the summaries."""
    seconds = round(span(slots, step))
    if seconds >= 3600 and seconds % 3600 == 0:
        n, words = seconds // 3600, ("godzina", "godziny", "godzin")
    else:
        n, words = round(seconds / 60), ("minuta", "minuty", "minut")
    return f"{'Ostatnia' if n == 1 else 'Ostatnie'} {n} {plural(n, *words)}"


def time_marks(slots: int, step: float) -> list[tuple[str, str, float]]:
    """(long words, short words, seconds before now) for the time axis of a chart."""
    total = span(slots, step)
    if total > 3600:
        unit, each = 3600, 6 if total >= 12 * 3600 else 1
        word = "h"
    else:
        unit, each, word = 60, 10 if total >= 20 * 60 else 5, "min"
    count = int(total // (unit * each))
    marks = []
    for k in range(count, -1, -1):
        n = k * each
        if k == 0:
            marks.append(("teraz", "teraz", 0.0))
        else:
            marks.append((f"{n} {word} temu", f"{n} {word}", float(n * unit)))
    return marks


def jump(slots: int, step: float) -> int:
    """Steps that Shift with an arrow moves: a minute in half an hour, an hour in a day."""
    return max(1, round((3600 if span(slots, step) > 3600 else 60) / step))


def spark_group(slots: int, step: float) -> tuple[int, str]:
    """(steps per character, what one character covers) for the text charts."""
    if span(slots, step) > 3600:
        return max(1, round(1800 / step)), "pół godziny"
    return max(1, round(60 / step)), "minuty"


def episodes(flags: Sequence[bool | None]) -> list[tuple[int, int]]:
    """(first, last) index of every run of True; a gap or a False ends the run."""
    runs: list[tuple[int, int]] = []
    start = None
    for i, flag in enumerate(flags):
        if flag is True and start is None:
            start = i
        elif flag is not True and start is not None:
            runs.append((start, i - 1))
            start = None
    if start is not None:
        runs.append((start, len(flags) - 1))
    return runs


def _runs_text(subject: str, runs: list[tuple[int, int]], n: int, step: float) -> str:
    """"<subject> włączył się 2 razy, łącznie na 25 s. Działa teraz." for masculine subjects."""
    total = duration(sum(last - first + 1 for first, last in runs) * step)
    if len(runs) == 1:
        text = f"{subject} włączył się raz, na {total}."
    else:
        text = f"{subject} włączył się {len(runs)} razy, łącznie na {total}."
    last = runs[-1][1]
    if last == n - 1:
        return text + " Działa teraz."
    return text + f" Ostatni raz działał {ago((n - 1 - last) * step)}."


def failsafe_summary(flags: Sequence[bool | None], step: float) -> str | None:
    """One sentence for the summary; None when the service sent no failsafe data."""
    if all(flag is None for flag in flags):
        return None
    runs = episodes(flags)
    if not runs:
        return "Bezpiecznik się nie włączał."
    return _runs_text("Bezpiecznik", runs, len(flags), step)


def game_summary(flags: Sequence[bool | None], step: float) -> str | None:
    """Like failsafe_summary, but silent when game mode did not run: most people do not play."""
    runs = episodes(flags)
    return _runs_text("Tryb gry", runs, len(flags), step) if runs else None


LANE = "━"


def lane(flags: Sequence[bool | None], slots: int, group: int) -> str:
    """Periods as text, aligned with sparkline(): a bar where any step of the group was on."""
    padded = [None] * max(0, slots - len(flags)) + list(flags[-slots:])
    return "".join(LANE if True in padded[i:i + group] else " "
                   for i in range(0, slots, group))


def plural(n: int, one: str, few: str, many: str) -> str:
    """Polish plural: 1 wiersz, 2-4 wiersze, 5-21 wierszy, 22-24 wiersze."""
    if n == 1:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def thousands(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", "\u202f")


CSV_HEADER = ("czas;temperatura CPU (°C);temperatura GPU (°C);"
              "obroty CPU (obr./min);obroty GPU (obr./min);bezpiecznik;tryb gry")
CSV_HEADER_PEAK = ("czas;najwyższa temperatura CPU (°C);najwyższa temperatura GPU (°C);"
                   "najwyższe obroty CPU (obr./min);najwyższe obroty GPU (obr./min);"
                   "bezpiecznik;tryb gry")


def to_csv(snapshot: dict, now: float, fmt_time: Callable[[float], str]) -> str:
    """Semicolons and decimal commas, as Polish spreadsheets expect."""
    def cell(value) -> str:
        if value is None:
            return ""
        if isinstance(value, bool):
            return "tak" if value else "nie"
        return f"{value:.1f}".replace(".", ",") if isinstance(value, float) else str(value)

    fields = ("cpu_temp", "gpu_temp", "cpu_rpm", "gpu_rpm")
    flags = snapshot.get("failsafe") or []      # absent from a 1.0.3 service
    games = snapshot.get("game") or []          # absent from a 1.0.6 service
    n = len(snapshot["cpu_temp"])
    rows = [CSV_HEADER_PEAK if snapshot.get("peak") else CSV_HEADER]
    for i in range(n):
        t = now - (n - 1 - i) * snapshot["step"]
        marks = [seq[i] if i < len(seq) else None for seq in (flags, games)]
        rows.append(";".join([fmt_time(t)] + [cell(snapshot[f][i]) for f in fields]
                             + [cell(m) for m in marks]))
    return "\n".join(rows) + "\n"
