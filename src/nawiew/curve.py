"""Fan curves and the adaptive controller used by software CoolBoost."""

from collections.abc import Sequence

Curve = Sequence[tuple[float, float]]

# (temperature degC, fan duty %)
COOLBOOST_CURVE: Curve = (
    (40.0, 30.0),
    (50.0, 40.0),
    (60.0, 55.0),
    (70.0, 75.0),
    (78.0, 90.0),
    (85.0, 100.0),
)


def interpolate(curve: Curve, temp: float) -> float:
    """Linear interpolation, clamped to the first and last point."""
    if temp <= curve[0][0]:
        return curve[0][1]
    for (t0, d0), (t1, d1) in zip(curve, curve[1:]):
        if temp <= t1:
            return d0 + (temp - t0) * (d1 - d0) / (t1 - t0)
    return curve[-1][1]


def round_half_up(value: float) -> int:
    return int(value + 0.5)


class AdaptiveFan:
    """Picks a fan duty on the fly from temperature and its trend.

    * The temperature is projected `lookahead` seconds ahead when it rises
      (at most `max_lookahead` degrees), so the fan reacts before the heat
      arrives.
    * The duty rises by at most `up_rate` points per second and falls by at
      most `down_rate` points per second.
    * It only falls once the temperature is `hysteresis` degrees below the
      point that justified the current duty, so it does not hunt.
    """

    def __init__(self, curve: Curve = COOLBOOST_CURVE, up_rate: float = 15.0,
                 down_rate: float = 3.0, hysteresis: float = 3.0,
                 lookahead: float = 3.0, max_lookahead: float = 8.0):
        self.curve = curve
        self.up_rate = up_rate
        self.down_rate = down_rate
        self.hysteresis = hysteresis
        self.lookahead = lookahead
        self.max_lookahead = max_lookahead
        self.reset()

    def reset(self) -> None:
        self.duty: float | None = None
        self._last_temp: float | None = None
        self._slope: float | None = None

    def step(self, temp: float, dt: float) -> int:
        if self._last_temp is not None and dt > 0:
            raw = (temp - self._last_temp) / dt
            self._slope = raw if self._slope is None else 0.5 * raw + 0.5 * self._slope
        self._last_temp = temp

        ahead = 0.0
        if self._slope is not None and self._slope > 0:
            ahead = min(self._slope * self.lookahead, self.max_lookahead)
        effective = temp + ahead
        desired = interpolate(self.curve, effective)

        if self.duty is None:
            self.duty = desired
        elif desired > self.duty:
            self.duty = min(desired, self.duty + self.up_rate * dt)
        else:
            relaxed = interpolate(self.curve, effective + self.hysteresis)
            if relaxed < self.duty:
                self.duty = max(relaxed, self.duty - self.down_rate * dt)

        self.duty = min(max(self.duty, 0.0), 100.0)
        return round_half_up(self.duty)
