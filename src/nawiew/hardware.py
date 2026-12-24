"""Hardware access: hwmon backends for the fan drivers and a simulator."""

import logging
import math
import random
import time
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Protocol

from .curve import interpolate

log = logging.getLogger(__name__)

FANS = ("cpu", "gpu")

# hwmon names, best first. Both drivers expose the same attribute layout.
DRIVERS = {
    "acer_nitro_fan": "acer_nitro_fan (moduł DKMS)",
    "acer": "acer_wmi (sterownik z jądra)",
}


class FanMode(IntEnum):
    """Same numbers as the hwmon pwmX_enable attribute."""
    MAX = 0
    CUSTOM = 1
    AUTO = 2


class BackendError(Exception):
    pass


@dataclass
class Readings:
    cpu_temp: float | None = None
    gpu_temp: float | None = None
    sys_temp: float | None = None
    cpu_rpm: int | None = None
    gpu_rpm: int | None = None
    cpu_mode: FanMode | None = None
    gpu_mode: FanMode | None = None
    cpu_duty: int | None = None
    gpu_duty: int | None = None
    coolboost: bool | None = None

    def temp(self, fan: str) -> float | None:
        return getattr(self, f"{fan}_temp")

    def mode(self, fan: str) -> FanMode | None:
        return getattr(self, f"{fan}_mode")

    def duty(self, fan: str) -> int | None:
        return getattr(self, f"{fan}_duty")


class Backend(Protocol):
    name: str
    label: str

    @property
    def has_hw_coolboost(self) -> bool: ...
    def read(self) -> Readings: ...
    def set_mode(self, fan: str, mode: FanMode) -> None: ...
    def set_duty(self, fan: str, percent: int) -> None: ...
    def set_coolboost(self, on: bool) -> None: ...


def _check_fan(fan: str) -> None:
    if fan not in FANS:
        raise ValueError(f"unknown fan {fan!r}")


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


class HwmonBackend:
    """Fan control through a hwmon device (acer_wmi or acer_nitro_fan)."""

    CHANNEL = {"cpu": 1, "gpu": 2}

    def __init__(self, path: Path, name: str, fallback_cpu_temp: Path | None = None):
        self.path = Path(path)
        self.name = name
        self.label = DRIVERS.get(name, name)
        self.fallback_cpu_temp = fallback_cpu_temp

    @property
    def has_hw_coolboost(self) -> bool:
        return (self.path / "coolboost").exists()

    def _temp(self, index: int) -> float | None:
        value = _read_int(self.path / f"temp{index}_input")
        return None if value is None else value / 1000.0

    def read(self) -> Readings:
        r = Readings(
            cpu_temp=self._temp(1),
            gpu_temp=self._temp(2),
            sys_temp=self._temp(3),
        )
        if r.cpu_temp is None and self.fallback_cpu_temp is not None:
            value = _read_int(self.fallback_cpu_temp)
            r.cpu_temp = None if value is None else value / 1000.0
        for fan, ch in self.CHANNEL.items():
            setattr(r, f"{fan}_rpm", _read_int(self.path / f"fan{ch}_input"))
            mode = _read_int(self.path / f"pwm{ch}_enable")
            setattr(r, f"{fan}_mode", FanMode(mode) if mode in (0, 1, 2) else None)
            pwm = _read_int(self.path / f"pwm{ch}")
            setattr(r, f"{fan}_duty", None if pwm is None else round(pwm * 100 / 255))
        if self.has_hw_coolboost:
            value = _read_int(self.path / "coolboost")
            r.coolboost = None if value is None else bool(value)
        return r

    def _write(self, attr: str, value: int) -> None:
        try:
            (self.path / attr).write_text(f"{value}\n")
        except OSError as exc:
            raise BackendError(f"{attr}: {exc.strerror or exc}") from exc

    def set_mode(self, fan: str, mode: FanMode) -> None:
        _check_fan(fan)
        self._write(f"pwm{self.CHANNEL[fan]}_enable", int(mode))

    def set_duty(self, fan: str, percent: int) -> None:
        _check_fan(fan)
        if not 0 <= percent <= 100:
            raise ValueError("percent must be 0-100")
        # Round up: acer_wmi turns pwm into percent by truncating (pwm * 100 / 255),
        # so round(70 * 2.55) = 178 lands at 69%. The smallest pwm at or above the
        # exact value gives back the same percent in acer_wmi and in acer_nitro_fan,
        # which rounds to the closest value.
        self._write(f"pwm{self.CHANNEL[fan]}", (percent * 255 + 99) // 100)

    def set_coolboost(self, on: bool) -> None:
        if not self.has_hw_coolboost:
            raise BackendError("ten sterownik nie obsługuje sprzętowego CoolBoost")
        self._write("coolboost", 1 if on else 0)


def find_backend(sysfs_root: Path = Path("/sys")) -> HwmonBackend | None:
    """Return the best available fan driver, or None."""
    hwmon_dir = Path(sysfs_root) / "class" / "hwmon"
    found: dict[str, Path] = {}
    k10temp: Path | None = None
    try:
        entries = sorted(hwmon_dir.iterdir())
    except OSError:
        return None
    for entry in entries:
        try:
            name = (entry / "name").read_text().strip()
        except OSError:
            continue
        if name == "k10temp" and k10temp is None:
            k10temp = entry / "temp1_input"
        if name in DRIVERS and name not in found and (entry / "pwm1_enable").exists():
            found[name] = entry
    for name in DRIVERS:
        if name in found:
            return HwmonBackend(found[name], name, k10temp)
    return None


# Rough shape of the factory "Auto" behaviour, used only by the simulator.
FACTORY_CURVE = ((45.0, 30.0), (60.0, 38.0), (70.0, 55.0), (80.0, 75.0), (90.0, 100.0))
MAX_RPM = {"cpu": 5600, "gpu": 5900}


class MockBackend:
    """Simulated laptop for tests and for previewing the interface."""

    name = "mock"
    label = "symulator (bez sprzętu)"

    def __init__(self, clock=time.monotonic, hw_coolboost: bool = True, seed: int = 7):
        self.clock = clock
        self.hw_coolboost = hw_coolboost
        self.temps = {"cpu": 50.0, "gpu": 45.0, "sys": 38.0}
        self.modes = {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO}
        self.duties = {"cpu": 50, "gpu": 50}
        self.coolboost = False
        self.freeze = False
        self.fail_sensors = False
        self.fail_writes = False
        self.stuck: set[str] = set()      # fans that read 0 rpm whatever they are told
        self._rng = random.Random(seed)
        self._last = clock()
        self._t = 0.0

    @property
    def has_hw_coolboost(self) -> bool:
        return self.hw_coolboost

    def effective_duty(self, fan: str) -> float:
        mode = self.modes[fan]
        if mode == FanMode.MAX:
            return 100.0
        if mode == FanMode.CUSTOM:
            return float(self.duties[fan])
        base = interpolate(FACTORY_CURVE, self.temps[fan])
        return min(100.0, base + (15.0 if self.coolboost else 0.0))

    def _simulate(self) -> None:
        now = self.clock()
        dt = min(max(now - self._last, 0.0), 5.0)
        self._last = now
        if self.freeze or dt == 0:
            return
        self._t += dt
        # Load swings between idle and gaming every couple of minutes.
        load = 0.5 + 0.45 * math.sin(self._t / 40.0) + self._rng.uniform(-0.05, 0.05)
        for fan, heat in (("cpu", 95.0), ("gpu", 85.0)):
            target = 38.0 + heat * load * (1.15 - self.effective_duty(fan) / 160.0)
            self.temps[fan] += (target - self.temps[fan]) * min(1.0, dt / 8.0)
        self.temps["sys"] = 0.4 * self.temps["cpu"] + 0.6 * 38.0

    def read(self) -> Readings:
        self._simulate()
        r = Readings(cpu_mode=self.modes["cpu"], gpu_mode=self.modes["gpu"],
                     cpu_duty=self.duties["cpu"], gpu_duty=self.duties["gpu"],
                     coolboost=self.coolboost if self.hw_coolboost else None)
        for fan in FANS:
            rpm = 0.0 if fan in self.stuck else MAX_RPM[fan] * self.effective_duty(fan) / 100.0
            setattr(r, f"{fan}_rpm", int(round(rpm / 10.0) * 10))
        if not self.fail_sensors:
            r.cpu_temp = round(self.temps["cpu"], 1)
            r.gpu_temp = round(self.temps["gpu"], 1)
            r.sys_temp = round(self.temps["sys"], 1)
        return r

    def _guard(self) -> None:
        if self.fail_writes:
            raise BackendError("symulowany błąd zapisu")

    def set_mode(self, fan: str, mode: FanMode) -> None:
        _check_fan(fan)
        self._guard()
        self.modes[fan] = FanMode(mode)

    def set_duty(self, fan: str, percent: int) -> None:
        _check_fan(fan)
        if not 0 <= percent <= 100:
            raise ValueError("percent must be 0-100")
        self._guard()
        self.duties[fan] = int(percent)

    def set_coolboost(self, on: bool) -> None:
        if not self.hw_coolboost:
            raise BackendError("symulator bez sprzętowego CoolBoost")
        self._guard()
        self.coolboost = bool(on)
