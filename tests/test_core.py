"""Tests for state, curve, hardware backends and the controller."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests import helpers  # noqa: F401  (adds src/ to sys.path)

from nawiew import curve, hardware, state
from nawiew.controller import Controller
from nawiew.hardware import FanMode, HwmonBackend, MockBackend


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_uses_defaults(self):
        self.assertEqual(state.load_settings(self.path), state.Settings())

    def test_round_trip(self):
        s = state.Settings(mode="custom", cpu=65, gpu=80, coolboost=True,
                           failsafe_temp=85, coolboost_engine="software")
        state.save_settings(self.path, s)
        self.assertEqual(state.load_settings(self.path), s)
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o644")

    def test_corrupted_state_uses_defaults(self):
        self.path.write_text("{not json")
        self.assertEqual(state.load_settings(self.path), state.Settings())

    def test_invalid_values_are_sanitized(self):
        self.path.write_text(json.dumps({
            "mode": "turbo", "cpu": 250, "gpu": -3, "coolboost": "yes",
            "failsafe_temp": 120, "coolboost_engine": "magic", "unknown": 1,
        }))
        s = state.load_settings(self.path)
        self.assertEqual(s.mode, "auto")
        self.assertEqual((s.cpu, s.gpu), (100, 0))
        self.assertFalse(s.coolboost)
        self.assertEqual(s.failsafe_temp, 95)
        self.assertEqual(s.coolboost_engine, "auto")


class CurveTests(unittest.TestCase):
    def test_interpolate_points_and_edges(self):
        c = curve.COOLBOOST_CURVE
        self.assertEqual(curve.interpolate(c, 20), 30)
        self.assertEqual(curve.interpolate(c, 40), 30)
        self.assertEqual(curve.interpolate(c, 55), 47.5)
        self.assertEqual(curve.interpolate(c, 70), 75)
        self.assertEqual(curve.interpolate(c, 85), 100)
        self.assertEqual(curve.interpolate(c, 99), 100)

    def test_first_step_jumps_to_target(self):
        fan = curve.AdaptiveFan()
        self.assertEqual(fan.step(60, 1.0), 55)

    def test_rise_is_rate_limited(self):
        fan = curve.AdaptiveFan()
        fan.step(40, 1.0)                      # 30 %
        self.assertEqual(fan.step(85, 1.0), 45)  # +15 per second at most

    def test_fall_is_slow_and_has_hysteresis(self):
        fan = curve.AdaptiveFan()
        fan.step(70, 1.0)                      # 75 %
        # 68 degC + 3 degC hysteresis = 71 degC -> 76.9 %, above current: hold
        self.assertEqual(fan.step(68, 1.0), 75)
        # far colder: falls by at most 3 points per second
        self.assertEqual(fan.step(45, 1.0), 72)

    def test_rising_trend_adds_lookahead(self):
        fan = curve.AdaptiveFan(up_rate=100)
        fan.step(60, 1.0)
        # +2 degC/s, lookahead 3 s -> effective 68 degC (capped at +8)
        self.assertEqual(fan.step(62, 1.0), round(curve.interpolate(curve.COOLBOOST_CURVE, 68)))


def make_hwmon(root: Path, index: int, name: str, files: dict[str, str]) -> Path:
    d = root / "class" / "hwmon" / f"hwmon{index}"
    d.mkdir(parents=True)
    (d / "name").write_text(name + "\n")
    for key, value in files.items():
        (d / key).write_text(value + "\n")
    return d


ACER_FILES = {
    "temp1_input": "61000", "temp2_input": "55000", "temp3_input": "44000",
    "fan1_input": "2100", "fan2_input": "2300",
    "pwm1": "128", "pwm2": "255", "pwm1_enable": "2", "pwm2_enable": "1",
}


class HwmonTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_and_write(self):
        d = make_hwmon(self.root, 3, "acer", ACER_FILES)
        b = HwmonBackend(d, "acer")
        r = b.read()
        self.assertEqual((r.cpu_temp, r.gpu_temp, r.sys_temp), (61.0, 55.0, 44.0))
        self.assertEqual((r.cpu_rpm, r.gpu_rpm), (2100, 2300))
        self.assertEqual((r.cpu_duty, r.gpu_duty), (50, 100))
        self.assertEqual((r.cpu_mode, r.gpu_mode), (FanMode.AUTO, FanMode.CUSTOM))
        self.assertIsNone(r.coolboost)
        self.assertFalse(b.has_hw_coolboost)
        b.set_mode("gpu", FanMode.MAX)
        b.set_duty("cpu", 60)
        self.assertEqual((d / "pwm2_enable").read_text().strip(), "0")
        self.assertEqual((d / "pwm1").read_text().strip(), "153")
        with self.assertRaises(hardware.BackendError):
            b.set_coolboost(True)

    def test_every_percent_survives_the_driver_round_trip(self):
        """acer_wmi truncates both ways (measured on an AN515-45: Custom 70% gave 69%).

        acer_nitro_fan rounds to the closest value. Both must end up at the exact
        percent the user picked, and the readback must report that same percent.
        """
        drivers = {
            "acer": (lambda pwm: pwm * 100 // 255, lambda pct: pct * 255 // 100),
            "acer_nitro_fan": (lambda pwm: (pwm * 100 + 127) // 255,
                               lambda pct: (pct * 255 + 50) // 100),
        }
        for name, (to_percent, to_pwm) in drivers.items():
            d = make_hwmon(self.root, 1, name, ACER_FILES)
            b = HwmonBackend(d, name)
            for pct in range(101):
                with self.subTest(driver=name, percent=pct):
                    b.set_duty("cpu", pct)
                    stored = to_percent(int((d / "pwm1").read_text()))
                    self.assertEqual(stored, pct)
                    (d / "pwm1").write_text(f"{to_pwm(stored)}\n")
                    self.assertEqual(b.read().cpu_duty, pct)
            shutil.rmtree(d)

    def test_prefers_dkms_module(self):
        make_hwmon(self.root, 1, "acer", ACER_FILES)
        make_hwmon(self.root, 2, "acer_nitro_fan", {**ACER_FILES, "coolboost": "0"})
        b = hardware.find_backend(self.root)
        self.assertEqual(b.name, "acer_nitro_fan")
        self.assertTrue(b.has_hw_coolboost)
        b.set_coolboost(True)
        self.assertTrue(b.read().coolboost)

    def test_acer_without_pwm_is_rejected(self):
        files = {k: v for k, v in ACER_FILES.items() if not k.startswith("pwm")}
        make_hwmon(self.root, 1, "acer", files)
        self.assertIsNone(hardware.find_backend(self.root))

    def test_k10temp_fallback_for_cpu(self):
        files = {k: v for k, v in ACER_FILES.items() if k != "temp1_input"}
        make_hwmon(self.root, 1, "acer", files)
        make_hwmon(self.root, 2, "k10temp", {"temp1_input": "67250"})
        r = hardware.find_backend(self.root).read()
        self.assertEqual(r.cpu_temp, 67.25)

    def test_read_errors_become_none(self):
        d = make_hwmon(self.root, 1, "acer", ACER_FILES)
        (d / "temp2_input").write_text("garbage\n")
        (d / "fan2_input").unlink()
        r = HwmonBackend(d, "acer").read()
        self.assertIsNone(r.gpu_temp)
        self.assertIsNone(r.gpu_rpm)
        self.assertEqual(r.cpu_temp, 61.0)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "state.json"
        self.now = 0.0
        self.mock = MockBackend(clock=lambda: self.now, hw_coolboost=True)
        self.mock.freeze = True  # temperatures change only when tests say so

    def tearDown(self):
        self.tmp.cleanup()

    def ctl(self, **kw):
        return Controller(self.mock, state.Settings(**kw), self.state_path, clock=lambda: self.now)

    def tick(self, c, n=1):
        st = None
        for _ in range(n):
            self.now += 1.0
            st = c.tick()
        return st

    def test_modes_set_pwm_enable(self):
        c = self.ctl()
        self.tick(c)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        c.set_mode("max")
        self.tick(c)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.MAX, "gpu": FanMode.MAX})
        c.set_custom(40, 70)
        c.set_mode("custom")
        st = self.tick(c)
        self.assertEqual(self.mock.modes, {"cpu": FanMode.CUSTOM, "gpu": FanMode.CUSTOM})
        self.assertEqual(self.mock.duties, {"cpu": 40, "gpu": 70})
        self.assertEqual(st["mode"], "custom")
        self.assertEqual(state.load_settings(self.state_path).gpu, 70)

    def test_hardware_coolboost_stays_in_auto(self):
        c = self.ctl(coolboost=True)
        st = self.tick(c)
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)
        self.assertTrue(self.mock.coolboost)
        self.assertEqual(st["coolboost_active_engine"], "hardware")
        c.set_mode("max")
        self.tick(c)
        self.assertFalse(self.mock.coolboost)

    def test_software_coolboost_follows_curve(self):
        self.mock.hw_coolboost = False
        self.mock.temps.update(cpu=60.0, gpu=50.0)
        c = self.ctl(coolboost=True)
        st = self.tick(c)
        self.assertEqual(st["coolboost_active_engine"], "software")
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)
        self.assertEqual(self.mock.duties["cpu"], 55)          # curve(60)
        self.assertEqual(self.mock.duties["gpu"], 48)          # curve(max(50, 60-5)) = 47.5, half up
        c.set_coolboost(False)
        self.tick(c)
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)

    def test_engine_setting_forces_software(self):
        c = self.ctl(coolboost=True, coolboost_engine="software")
        st = self.tick(c)
        self.assertEqual(st["coolboost_active_engine"], "software")
        self.assertFalse(self.mock.coolboost)

    def test_failsafe_with_hysteresis(self):
        c = self.ctl(mode="custom", cpu=20, gpu=20, failsafe_temp=90)
        self.mock.temps["cpu"] = 91.0
        st = self.tick(c)
        self.assertTrue(st["failsafe_active"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.MAX)
        self.mock.temps["cpu"] = 85.0
        self.assertTrue(self.tick(c)["failsafe_active"])
        self.mock.temps["cpu"] = 79.0
        st = self.tick(c)
        self.assertFalse(st["failsafe_active"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)

    def test_self_heal_after_firmware_reset(self):
        c = self.ctl(mode="custom", cpu=45, gpu=45)
        self.tick(c)
        self.mock.modes.update(cpu=FanMode.AUTO, gpu=FanMode.AUTO)   # e.g. after resume
        self.mock.duties.update(cpu=0, gpu=0)
        self.tick(c)
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)
        self.assertEqual(self.mock.duties["gpu"], 45)

    def test_sensor_failure_falls_back_to_auto(self):
        c = self.ctl(mode="custom", cpu=30, gpu=30)
        self.tick(c)
        self.mock.fail_sensors = True
        st = self.tick(c, 4)
        self.assertIsNone(st["error"])
        st = self.tick(c)
        self.assertIsNotNone(st["error"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.AUTO)
        self.mock.fail_sensors = False
        st = self.tick(c)
        self.assertIsNone(st["error"])
        self.assertEqual(self.mock.modes["cpu"], FanMode.CUSTOM)

    def test_backend_write_error_is_reported(self):
        c = self.ctl(mode="max")
        self.mock.fail_writes = True
        st = self.tick(c)
        self.assertIn("zapis", st["error"])

    def test_shutdown_restores_auto(self):
        c = self.ctl(mode="custom", coolboost=True)
        self.tick(c)
        c.shutdown()
        self.assertEqual(self.mock.modes, {"cpu": FanMode.AUTO, "gpu": FanMode.AUTO})
        self.assertFalse(self.mock.coolboost)

    def test_no_backend(self):
        c = Controller(None, state.Settings(), None, clock=lambda: self.now)
        st = c.tick()
        self.assertIsNone(st["backend"])
        self.assertIn("sterownik", st["error"])

    def test_invalid_arguments(self):
        c = self.ctl()
        for call in (lambda: c.set_mode("turbo"), lambda: c.set_custom(101, 5),
                     lambda: c.set_custom(5, -1), lambda: c.update_settings(failsafe_temp=70),
                     lambda: c.update_settings(coolboost_engine="x"),
                     lambda: c.update_settings(color="red")):
            with self.assertRaises(ValueError):
                call()


if __name__ == "__main__":
    unittest.main()
