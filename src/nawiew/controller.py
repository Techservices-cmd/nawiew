"""Fan control logic: modes, CoolBoost, failsafe and self-healing."""

import dataclasses
import logging
import threading
import time
from pathlib import Path

from . import games, protocol, state
from .curve import AdaptiveFan
from .hardware import FANS, Backend, BackendError, FanMode, Readings

log = logging.getLogger(__name__)

FAILSAFE_HYSTERESIS = 10      # degC below the threshold before the failsafe lets go
SENSOR_FAILURE_LIMIT = 5      # ticks without any temperature before falling back to Auto
CROSS_COUPLING = 5.0          # degC: each fan also follows the other chip, minus this
STALL_DUTY = 40               # %: below this a fan may stand still (fan stop, low Custom)
STALL_SECONDS = 20            # 0 rpm this long at STALL_DUTY or more: the fan is stalled

MODE_NAMES = {FanMode.AUTO: "auto", FanMode.MAX: "max", FanMode.CUSTOM: "custom"}

NO_DRIVER = ("Nie znaleziono sterownika wentylatorów. Uruchom instalator albo sprawdź, "
             "czy moduł acer_wmi lub acer_nitro_fan jest załadowany.")
NO_SENSORS = "Brak odczytu temperatury. Wentylatory wróciły do trybu Auto (sterowanie firmware)."


def stall_text(stalled: dict[str, int]) -> str:
    """The warning for fans that stand still although they should spin."""
    if len(stalled) == 1:
        fan, duty = next(iter(stalled.items()))
        return (f"Wentylator {fan.upper()} stoi, choć powinien kręcić się z mocą {duty}%. "
                "Sprawdź, czy nic go nie blokuje, i wyczyść wloty powietrza. "
                "Bezpiecznik dalej pilnuje temperatury.")
    return ("Wentylatory CPU i GPU stoją, choć powinny się kręcić. "
            "Sprawdź, czy nic ich nie blokuje, i wyczyść wloty powietrza. "
            "Bezpiecznik dalej pilnuje temperatury.")


class Controller:
    """Keeps the hardware in the state the user asked for.

    All public methods are thread-safe. `tick()` is meant to run once per
    second; setters only change the target, the next tick applies it.
    """

    def __init__(self, backend: Backend | None, settings: state.Settings,
                 state_path: Path | None = None, clock=time.monotonic):
        self.backend = backend
        self.settings = state.sanitize(dataclasses.asdict(settings))
        self.state_path = state_path
        self.clock = clock
        self._lock = threading.RLock()
        self._fans = {fan: AdaptiveFan() for fan in FANS}
        self._software_active = False
        self._last_tick: float | None = None
        self._readings = Readings()
        self._failsafe = False
        self._sensor_failures = 0
        self._write_error: str | None = None
        self._written_mode: dict[str, FanMode | None] = {fan: None for fan in FANS}
        self._written_duty: dict[str, int | None] = {fan: None for fan in FANS}
        self._written_coolboost: bool | None = None
        self._targets: dict[str, tuple[FanMode, int | None]] = {}
        self._game = games.idle_info()
        self._rpm_works = False                       # the driver has reported a spinning fan
        self._stall_since: dict[str, float | None] = {fan: None for fan in FANS}
        self._stalled: dict[str, int] = {}            # fan: the duty it should spin at

    # ----- setters -------------------------------------------------------

    def set_mode(self, mode: str) -> None:
        if mode not in state.MODES:
            raise ValueError(f"nieznany tryb: {mode}")
        self._update(mode=mode)

    def set_custom(self, cpu: int, gpu: int) -> None:
        for value in (cpu, gpu):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
                raise ValueError("moc wentylatora musi być liczbą całkowitą 0-100")
        self._update(cpu=cpu, gpu=gpu)

    def set_coolboost(self, on: bool) -> None:
        if not isinstance(on, bool):
            raise ValueError("CoolBoost przyjmuje true albo false")
        self._update(coolboost=on)

    def set_game(self, info: dict | None) -> None:
        """What the game detection found; the next tick acts on it."""
        with self._lock:
            self._game = dict(info) if info else games.idle_info()

    def update_settings(self, **changes) -> None:
        allowed = {"failsafe_temp", "coolboost_engine", "game_detect", "game_cooling",
                   "game_apps", "game_power", "game_app_cooling"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"nieznane ustawienie: {', '.join(sorted(unknown))}")
        if "failsafe_temp" in changes:
            t = changes["failsafe_temp"]
            if (isinstance(t, bool) or not isinstance(t, int)
                    or not state.FAILSAFE_MIN <= t <= state.FAILSAFE_MAX):
                raise ValueError(f"próg bezpiecznika musi mieścić się w zakresie "
                                 f"{state.FAILSAFE_MIN}-{state.FAILSAFE_MAX}°C")
        if "coolboost_engine" in changes and changes["coolboost_engine"] not in state.ENGINES:
            raise ValueError("silnik CoolBoost: auto, hardware albo software")
        if "game_detect" in changes and changes["game_detect"] not in state.GAME_DETECT:
            raise ValueError("wykrywanie gier: all, games albo off")
        if "game_cooling" in changes and changes["game_cooling"] not in state.GAME_COOLING:
            raise ValueError("chłodzenie w trybie gry: coolboost albo max")
        if "game_apps" in changes:
            changes["game_apps"] = protocol.check_apps(changes["game_apps"])
        if "game_power" in changes and not isinstance(changes["game_power"], bool):
            raise ValueError("profil Wydajność w trybie gry: true albo false")
        if "game_app_cooling" in changes:
            changes["game_app_cooling"] = protocol.check_app_cooling(changes["game_app_cooling"])
        self._update(**changes)

    def _update(self, **changes) -> None:
        with self._lock:
            self.settings = dataclasses.replace(self.settings, **changes)
            if self.state_path is not None:
                try:
                    state.save_settings(self.state_path, self.settings)
                except OSError as exc:
                    log.error("Cannot save settings: %s", exc)

    # ----- control loop --------------------------------------------------

    def _game_effect(self) -> str | None:
        """What game mode does to the fans right now: "coolboost", "max" or None.

        Only in Auto: Max already cools fully, and Custom is a speed the user fixed.
        A game or program with its own cooling gets that instead of the general one.
        """
        s = self.settings
        if not self._game.get("active") or s.game_detect == "off" or s.mode != "auto":
            return None
        kind = state.own_cooling(s, self._game.get("name")) or s.game_cooling
        if kind == "auto" or (kind == "coolboost" and s.coolboost):
            return None                   # left to Auto, or CoolBoost is on anyway
        return kind

    def _engine(self) -> str | None:
        """Which CoolBoost engine runs right now, or None."""
        s = self.settings
        boost = s.coolboost or self._game_effect() == "coolboost"
        if s.mode != "auto" or not boost or self.backend is None:
            return None
        hw = self.backend.has_hw_coolboost
        if s.coolboost_engine == "software" or not hw:
            return "software"
        return "hardware"

    def _check_stall(self, r: Readings, now: float) -> None:
        """Notice a fan that reads 0 rpm while it should clearly spin.

        Only where Nawiew sets the speed (Max, Custom, software CoolBoost): in Auto the
        firmware may stop a cool fan whatever pwm reads. And only once the driver has
        shown a spinning fan, as some report 0 for every fan.
        """
        for fan in FANS:
            rpm = getattr(r, f"{fan}_rpm")
            if rpm is not None and rpm > 0:
                self._rpm_works = True
        for fan in FANS:
            rpm, mode = getattr(r, f"{fan}_rpm"), r.mode(fan)
            duty = {FanMode.MAX: 100, FanMode.CUSTOM: r.duty(fan)}.get(mode)
            if not (self._rpm_works and rpm == 0 and duty is not None and duty >= STALL_DUTY):
                if fan in self._stalled and rpm:
                    log.warning("The %s fan spins again", fan)
                elif fan in self._stalled:
                    log.warning("The %s fan is no longer checked, the firmware runs it", fan)
                self._stall_since[fan] = None
                self._stalled.pop(fan, None)
                continue
            since = self._stall_since[fan]
            if since is None:
                self._stall_since[fan] = now
            elif now - since >= STALL_SECONDS:
                if fan not in self._stalled:
                    log.error("The %s fan stands still at %d%% duty", fan, duty)
                self._stalled[fan] = duty

    def _hottest(self, r: Readings) -> float | None:
        temps = [t for t in (r.cpu_temp, r.gpu_temp) if t is not None]
        return max(temps) if temps else None

    def _compute_targets(self, r: Readings, dt: float) -> tuple[dict, bool]:
        """Return ({fan: (mode, duty or None)}, hardware CoolBoost wanted)."""
        s = self.settings
        engine = self._engine()
        hw_boost = engine == "hardware"

        if self._sensor_failures >= SENSOR_FAILURE_LIMIT:
            return {fan: (FanMode.AUTO, None) for fan in FANS}, hw_boost
        if self._failsafe or s.mode == "max" or self._game_effect() == "max":
            return {fan: (FanMode.MAX, None) for fan in FANS}, hw_boost
        if s.mode == "custom":
            return {"cpu": (FanMode.CUSTOM, s.cpu), "gpu": (FanMode.CUSTOM, s.gpu)}, False

        if engine == "software":
            if not self._software_active:
                for fan in self._fans.values():
                    fan.reset()
                self._software_active = True
            targets = {}
            other = {"cpu": "gpu", "gpu": "cpu"}
            for fan in FANS:
                own, peer = r.temp(fan), r.temp(other[fan])
                candidates = [t for t in (own, None if peer is None else peer - CROSS_COUPLING)
                              if t is not None]
                temp = max(candidates) if candidates else 100.0
                targets[fan] = (FanMode.CUSTOM, self._fans[fan].step(temp, dt))
            return targets, False

        return {fan: (FanMode.AUTO, None) for fan in FANS}, hw_boost

    def _apply(self, r: Readings, targets: dict, hw_boost: bool) -> None:
        b = self.backend
        for fan, (mode, duty) in targets.items():
            current_mode = r.mode(fan)
            mode_wrong = (current_mode != mode if current_mode is not None
                          else self._written_mode[fan] != mode)
            if duty is not None:
                current_duty = r.duty(fan)
                duty_wrong = (abs(current_duty - duty) > 1 if current_duty is not None
                              else self._written_duty[fan] != duty)
                if mode_wrong or duty_wrong:
                    b.set_duty(fan, duty)
                    self._written_duty[fan] = duty
            if mode_wrong:
                b.set_mode(fan, mode)
                self._written_mode[fan] = mode
        if b.has_hw_coolboost:
            wrong = (r.coolboost != hw_boost if r.coolboost is not None
                     else self._written_coolboost != hw_boost)
            if wrong:
                b.set_coolboost(hw_boost)
                self._written_coolboost = hw_boost

    def tick(self) -> dict:
        with self._lock:
            now = self.clock()
            dt = 1.0 if self._last_tick is None else max(now - self._last_tick, 0.0)
            self._last_tick = now
            if self.backend is None:
                return self.status()

            r = self.backend.read()
            self._readings = r
            self._check_stall(r, now)

            hottest = self._hottest(r)
            if hottest is None:
                self._sensor_failures += 1
            else:
                if self._sensor_failures >= SENSOR_FAILURE_LIMIT:
                    log.warning("Temperature readings are back")
                self._sensor_failures = 0
                limit = self.settings.failsafe_temp
                if not self._failsafe and hottest >= limit:
                    log.warning("Failsafe on: %.1f degC >= %d degC", hottest, limit)
                    self._failsafe = True
                elif self._failsafe and hottest < limit - FAILSAFE_HYSTERESIS:
                    log.warning("Failsafe off: %.1f degC", hottest)
                    self._failsafe = False

            targets, hw_boost = self._compute_targets(r, dt)
            if self._engine() != "software" or self._failsafe:
                self._software_active = False
            self._targets = targets
            try:
                self._apply(r, targets, hw_boost)
                self._write_error = None
            except BackendError as exc:
                if self._write_error is None:
                    log.error("Write failed: %s", exc)
                self._write_error = f"Błąd zapisu do sterownika: {exc}"
            return self.status()

    def shutdown(self) -> None:
        """Hand the fans back to the firmware."""
        with self._lock:
            if self.backend is None:
                return
            for fan in FANS:
                try:
                    self.backend.set_mode(fan, FanMode.AUTO)
                except BackendError as exc:
                    log.error("Cannot restore Auto on %s fan: %s", fan, exc)
            if self.backend.has_hw_coolboost:
                try:
                    self.backend.set_coolboost(False)
                except BackendError as exc:
                    log.error("Cannot turn CoolBoost off: %s", exc)

    # ----- status --------------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            s, r, b = self.settings, self._readings, self.backend
            error = None
            if b is None:
                error = NO_DRIVER
            elif self._sensor_failures >= SENSOR_FAILURE_LIMIT:
                error = NO_SENSORS
            elif self._write_error:
                error = self._write_error
            elif self._stalled:
                error = stall_text(self._stalled)

            def fan(name: str) -> dict:
                mode = r.mode(name)
                return {
                    "temp": r.temp(name),
                    "rpm": getattr(r, f"{name}_rpm"),
                    "duty": r.duty(name),
                    "mode": MODE_NAMES.get(mode) if mode is not None else None,
                    "target": (self._targets[name][1] if name in self._targets else None),
                }

            game = self._game if s.game_detect != "off" else games.idle_info()
            return {
                "backend": b.name if b else None,
                "backend_label": b.label if b else None,
                "mode": s.mode,
                "custom": {"cpu": s.cpu, "gpu": s.gpu},
                "coolboost": s.coolboost,
                "coolboost_engine": s.coolboost_engine,
                "coolboost_active_engine": self._engine(),
                "hw_coolboost_available": bool(b and b.has_hw_coolboost),
                "failsafe_temp": s.failsafe_temp,
                "failsafe_active": self._failsafe,
                "fans_stalled": sorted(self._stalled),
                "game_detect": s.game_detect,
                "game_cooling": s.game_cooling,
                "game_apps": list(s.game_apps),
                "game_power": s.game_power,
                "game_app_cooling": dict(s.game_app_cooling),
                "game": {**game, "effect": self._game_effect(),
                         "own_cooling": state.own_cooling(s, game.get("name"))},
                "cpu": fan("cpu"),
                "gpu": fan("gpu"),
                "sys_temp": r.sys_temp,
                "error": error,
                "time": time.time(),
            }
