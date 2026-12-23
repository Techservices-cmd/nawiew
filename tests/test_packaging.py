"""Shell scripts and packages: nawiew-restore, install.sh helpers, build-deb.sh."""

import gzip
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESTORE = ROOT / "data" / "nawiew-restore"
# Read as text, like build-deb.sh does, so a version bump needs no test edits.
VERSION = next(line.split('"')[1] for line in (ROOT / "src/nawiew/__init__.py").read_text().splitlines()
               if line.startswith("__version__"))
INSTALL = ROOT / "install.sh"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class FakeSysfs:
    """A /sys tree with only the files the scripts look at."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="nawiew-sysfs-"))

    def hwmon(self, index: int, name: str, **files: str) -> Path:
        hw = self.root / "sys/class/hwmon" / f"hwmon{index}"
        write(hw / "name", name + "\n")
        for fname, value in files.items():
            write(hw / fname, value + "\n")
        return hw

    def file(self, rel: str, text: str = "") -> None:
        write(self.root / rel, text)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


def install_sh(sysfs: FakeSysfs, snippet: str) -> str:
    """Sources install.sh with SYSFS_ROOT set and runs a bash snippet."""
    env = dict(os.environ, SYSFS_ROOT=str(sysfs.root))
    out = subprocess.run(["bash", "-c", f'source "{INSTALL}"; {snippet}'],
                         env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


class RestoreScriptTest(unittest.TestCase):
    def setUp(self):
        self.sysfs = FakeSysfs()
        self.addCleanup(self.sysfs.cleanup)

    def run_restore(self) -> subprocess.CompletedProcess:
        return subprocess.run(["sh", str(RESTORE), str(self.sysfs.root)],
                              capture_output=True, text=True)

    def test_puts_acer_fans_back_to_auto_and_turns_coolboost_off(self):
        acer = self.sysfs.hwmon(3, "acer_nitro_fan", pwm1_enable="1", pwm2_enable="0",
                                pwm1="80", coolboost="1")
        result = self.run_restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((acer / "pwm1_enable").read_text().strip(), "2")
        self.assertEqual((acer / "pwm2_enable").read_text().strip(), "2")
        self.assertEqual((acer / "coolboost").read_text().strip(), "0")
        self.assertEqual((acer / "pwm1").read_text().strip(), "80")   # untouched

    def test_also_handles_the_in_kernel_driver(self):
        acer = self.sysfs.hwmon(5, "acer", pwm1_enable="0", pwm2_enable="1")
        self.assertEqual(self.run_restore().returncode, 0)
        self.assertEqual((acer / "pwm1_enable").read_text().strip(), "2")
        self.assertEqual((acer / "pwm2_enable").read_text().strip(), "2")

    def test_leaves_other_hwmon_devices_alone(self):
        other = self.sysfs.hwmon(0, "amdgpu", pwm1_enable="1")
        self.assertEqual(self.run_restore().returncode, 0)
        self.assertEqual((other / "pwm1_enable").read_text().strip(), "1")

    def test_no_fan_driver_is_not_an_error(self):
        self.sysfs.hwmon(0, "k10temp")
        self.assertEqual(self.run_restore().returncode, 0)

    @unittest.skipIf(os.geteuid() == 0, "root can write read-only files")
    def test_reports_a_failed_write(self):
        acer = self.sysfs.hwmon(3, "acer", pwm1_enable="1")
        (acer / "pwm1_enable").chmod(0o444)
        result = self.run_restore()
        self.assertEqual(result.returncode, 1)
        self.assertIn("nie udało się zapisać", result.stderr)


class InstallHelpersTest(unittest.TestCase):
    def setUp(self):
        self.sysfs = FakeSysfs()
        self.addCleanup(self.sysfs.cleanup)

    def test_caps_keep_wifi_bluetooth_and_set_function_mode(self):
        self.sysfs.file("sys/module/acer_wmi/parameters/force_caps", "-1\n")
        self.sysfs.file("sys/class/rfkill/rfkill0/name", "acer-wireless\n")
        self.sysfs.file("sys/class/rfkill/rfkill1/name", "acer-bluetooth\n")
        self.sysfs.file("sys/class/rfkill/rfkill2/name", "phy0\n")
        self.sysfs.file("sys/bus/wmi/devices/61EF69EA-865C-4BC3-A502-A0DEBA0CB531/guid")
        # Same mask as on the real AN515-45: 0x26 | HWMON | PWM.
        self.assertEqual(install_sh(self.sysfs, "compute_caps"), str(0x1826))

    def test_caps_add_mail_led_brightness_and_threeg_when_present(self):
        self.sysfs.file("sys/class/rfkill/rfkill0/name", "acer-threeg\n")
        self.sysfs.file("sys/class/leds/acer-wmi::mail/brightness", "0\n")
        self.sysfs.file("sys/class/backlight/acer-wmi/brightness", "5\n")
        self.assertEqual(install_sh(self.sysfs, "compute_caps"), str(0x1819))

    def test_caps_extend_an_existing_force_caps(self):
        self.sysfs.file("sys/module/acer_wmi/parameters/force_caps", "6\n")
        self.assertEqual(install_sh(self.sysfs, "compute_caps"), str(0x1806))

    def test_rerun_with_our_own_mask_is_idempotent(self):
        self.sysfs.file("sys/module/acer_wmi/parameters/force_caps", f"{0x1826}\n")
        self.assertEqual(install_sh(self.sysfs, "compute_caps"), str(0x1826))

    def test_fan_driver_prefers_the_dkms_module(self):
        self.sysfs.hwmon(4, "acer", pwm1_enable="2")
        self.sysfs.hwmon(7, "acer_nitro_fan", pwm1_enable="2")
        self.assertEqual(install_sh(self.sysfs, "fan_driver"), "acer_nitro_fan")

    def test_acer_hwmon_without_pwm_does_not_count(self):
        self.sysfs.hwmon(4, "acer", temp1_input="45000")
        self.assertEqual(install_sh(self.sysfs, "fan_driver || echo none"), "none")

    def test_model_check(self):
        self.sysfs.file("sys/class/dmi/id/sys_vendor", "Acer\n")
        self.sysfs.file("sys/class/dmi/id/product_name", "Nitro AN515-45\n")
        self.assertEqual(install_sh(self.sysfs, "model_supported && echo yes"), "yes")
        self.sysfs.file("sys/class/dmi/id/product_name", "Nitro AN515-58\n")
        self.assertEqual(install_sh(self.sysfs, "model_supported || echo no"), "no")

    def test_check_mode_needs_no_root_and_changes_nothing(self):
        self.sysfs.file("sys/class/dmi/id/sys_vendor", "Acer\n")
        self.sysfs.file("sys/class/dmi/id/product_name", "Nitro AN515-45\n")
        env = dict(os.environ, SYSFS_ROOT=str(self.sysfs.root), NO_COLOR="1")
        out = subprocess.run(["bash", str(INSTALL), "--sprawdz"], env=env,
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("force_caps=", out.stdout)

    def test_unknown_option_is_rejected(self):
        out = subprocess.run(["bash", str(INSTALL), "--nie-ma-takiej"],
                             capture_output=True, text=True)
        self.assertEqual(out.returncode, 1)
        self.assertIn("nieznana opcja", out.stderr)


class ShellSyntaxTest(unittest.TestCase):
    def test_bash_scripts_parse(self):
        for script in ("install.sh", "uninstall.sh", "packaging/build-deb.sh"):
            with self.subTest(script=script):
                subprocess.run(["bash", "-n", str(ROOT / script)], check=True)

    def test_posix_scripts_parse(self):
        scripts = [RESTORE] + sorted((ROOT / "packaging").glob("*/DEBIAN/p*"))
        for script in scripts:
            with self.subTest(script=script.name):
                subprocess.run(["sh", "-n", str(script)], check=True)

    def test_no_dashes_in_user_facing_text(self):
        """Project copy rule: no em or en dashes anywhere we ship."""
        paths = [INSTALL, ROOT / "uninstall.sh", RESTORE, ROOT / "data/nawiew.service",
                 ROOT / "data/io.github.nawiew.Nawiew.desktop",
                 ROOT / "data/io.github.nawiew.Nawiew.metainfo.xml",
                 ROOT / "data/nawiew.bash-completion"]
        paths += sorted((ROOT / "data").glob("*.[18].in"))
        paths += sorted((ROOT / "packaging").rglob("*"))
        paths += sorted((ROOT / "src").rglob("*.py"))
        for path in paths:
            if path.is_file():
                with self.subTest(path=path.name):
                    text = path.read_text()
                    self.assertNotIn("\u2014", text)
                    self.assertNotIn("\u2013", text)


class AptIsolationTest(unittest.TestCase):
    """apt-get must not touch the terminal: once it stopped for good under sudo | tee."""

    SCRIPTS = (INSTALL, ROOT / "uninstall.sh")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nawiew-apt-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.record = self.tmp / "record"
        fake = self.tmp / "bin" / "apt-get"
        write(fake, f"""#!/bin/sh
{{
  echo "args=$*"
  if [ -t 0 ]; then echo "stdin=tty"; else echo "stdin=notty"; fi
  echo "pid=$$ sid=$(ps -o sid= -p $$ | tr -d ' ')"
  echo "frontend=$DEBIAN_FRONTEND"
}} >> "{self.record}"
exit "${{FAKE_APT_STATUS:-0}}"
""")
        fake.chmod(0o755)

    def run_with_tty(self, script: Path, snippet: str, **env_extra) -> list[dict]:
        """Sources a script with a pseudo-terminal on stdin and runs a snippet."""
        master, slave = os.openpty()
        try:
            env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                       NO_COLOR="1", **env_extra)
            subprocess.run(["bash", "-c", f'source "{script}"; {snippet}'], env=env,
                           stdin=slave, capture_output=True, text=True, timeout=20)
        finally:
            os.close(slave)
            os.close(master)
        calls, current = [], {}
        for line in self.record.read_text().splitlines():
            for item in line.split(" "):
                key, _, value = item.partition("=")
                if key == "args":
                    if current:
                        calls.append(current)
                    current = {"args": line.removeprefix("args=")}
                    break
                current[key] = value
        if current:
            calls.append(current)
        return calls

    def test_apt_gets_no_terminal_and_its_own_session(self):
        for script in self.SCRIPTS:
            with self.subTest(script=script.name):
                self.record.unlink(missing_ok=True)
                calls = self.run_with_tty(script, "apt_run install nawiew")
                self.assertEqual(len(calls), 1)
                call = calls[0]
                self.assertEqual(call["stdin"], "notty")
                self.assertEqual(call["pid"], call["sid"], "apt-get is not a session leader")
                self.assertEqual(call["frontend"], "noninteractive")
                self.assertIn("-o Dpkg::Use-Pty=0", call["args"])
                self.assertTrue(call["args"].endswith("install nawiew"))

    def test_install_retries_after_update_through_the_same_wrapper(self):
        calls = self.run_with_tty(INSTALL, "apt_install nawiew || true", FAKE_APT_STATUS="1")
        self.assertEqual([c["args"].split()[-1] for c in calls], ["nawiew", "update"])
        for call in calls:
            self.assertEqual(call["stdin"], "notty")
            self.assertEqual(call["pid"], call["sid"])

    def test_no_bare_apt_get_calls(self):
        for script in self.SCRIPTS:
            for number, line in enumerate(script.read_text().splitlines(), 1):
                code = line.strip()
                if code.startswith("#") or "apt-get" not in code:
                    continue
                with self.subTest(script=script.name, line=number):
                    self.assertIn("apt-get -y -q -o Dpkg::Use-Pty=0", code)


class ReadmeVersionTest(unittest.TestCase):
    """README names release files and URLs; a version bump must update all of them."""

    PATTERNS = (
        r"nawiew(?:-dkms)?_(\d+\.\d+\.\d+)_all\.deb",
        r"nawiew-(\d+\.\d+\.\d+)(?:\.tar\.gz|\b)",
        r"/v(\d+\.\d+\.\d+)\b",
        r"wydania (\d+\.\d+\.\d+)",
    )

    def test_release_references_match_the_program_version(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        found = [m.group(1) for pattern in self.PATTERNS for m in re.finditer(pattern, text)]
        self.assertGreaterEqual(len(found), 8)
        self.assertEqual(set(found), {VERSION})


class AppStreamTest(unittest.TestCase):
    """data/*.metainfo.xml describes the app to software centres."""

    DESKTOP = ROOT / "data" / "io.github.nawiew.Nawiew.desktop"
    METAINFO = ROOT / "data" / "io.github.nawiew.Nawiew.metainfo.xml"

    @classmethod
    def setUpClass(cls):
        import xml.etree.ElementTree as ET
        cls.xml = ET.parse(cls.METAINFO).getroot()

    def test_ids_match_the_desktop_file(self):
        self.assertEqual(self.xml.findtext("id") + ".desktop", self.DESKTOP.name)
        self.assertEqual(self.xml.findtext("launchable[@type='desktop-id']"), self.DESKTOP.name)

    def test_licences(self):
        self.assertEqual(self.xml.findtext("project_license"), "GPL-2.0-or-later")
        self.assertEqual(self.xml.findtext("metadata_license"), "CC0-1.0")

    def test_newest_release_is_the_program_version(self):
        releases = [r.get("version") for r in self.xml.iter("release")]
        self.assertTrue(releases)
        self.assertEqual(releases[0], VERSION)

    def test_screenshots_point_at_files_in_this_repository(self):
        prefix = "https://raw.githubusercontent.com/Techservices-cmd/nawiew/main/"
        images = [i.text.strip() for i in self.xml.iter("image")]
        self.assertTrue(images)
        for url in images:
            with self.subTest(url=url):
                self.assertTrue(url.startswith(prefix))
                self.assertTrue((ROOT / url[len(prefix):]).is_file())

    @unittest.skipUnless(shutil.which("appstreamcli"), "appstreamcli not available")
    def test_appstreamcli_accepts_it(self):
        result = subprocess.run(["appstreamcli", "validate", "--no-net", str(self.METAINFO)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("desktop-file-validate"), "desktop-file-validate not available")
    def test_desktop_file_has_no_warnings(self):
        result = subprocess.run(["desktop-file-validate", str(self.DESKTOP)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), "")


class ModuleVersionTest(unittest.TestCase):
    """The kernel module carries the version twice; neither may drift from the program."""

    MODULE = ROOT / "kernel" / "acer_nitro_fan"

    def test_dkms_conf_matches_the_program_version(self):
        text = (self.MODULE / "dkms.conf").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'^PACKAGE_VERSION="([^"]*)"$', text, re.M), [VERSION])

    def test_module_version_macro_matches_the_program_version(self):
        text = (self.MODULE / "acer_nitro_fan.c").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'^MODULE_VERSION\("([^"]*)"\);$', text, re.M), [VERSION])


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb not available")
class PackageBuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = Path(tempfile.mkdtemp(prefix="nawiew-deb-"))
        subprocess.run(["bash", str(ROOT / "packaging/build-deb.sh"), str(cls.out)],
                       check=True, capture_output=True)
        cls.main = cls.out / f"nawiew_{VERSION}_all.deb"
        cls.dkms = cls.out / f"nawiew-dkms_{VERSION}_all.deb"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out, ignore_errors=True)

    def contents(self, deb: Path) -> str:
        return subprocess.run(["dpkg-deb", "-c", str(deb)], check=True,
                              capture_output=True, text=True).stdout

    def field(self, deb: Path, name: str) -> str:
        return subprocess.run(["dpkg-deb", "-f", str(deb), name], check=True,
                              capture_output=True, text=True).stdout.strip()

    def test_main_package_layout(self):
        listing = self.contents(self.main)
        for path in ("./usr/sbin/nawiewd", "./usr/bin/nawiew", "./usr/bin/nawiew-gui",
                     "./usr/lib/nawiew/nawiew-restore", "./usr/lib/nawiew/nawiew/daemon.py",
                     "./usr/lib/nawiew/nawiew/gui/style.css",
                     "./usr/lib/systemd/system/nawiew.service",
                     "./usr/share/applications/io.github.nawiew.Nawiew.desktop",
                     "./usr/share/metainfo/io.github.nawiew.Nawiew.metainfo.xml",
                     "./usr/share/icons/hicolor/scalable/apps/io.github.nawiew.Nawiew.svg",
                     "./usr/share/bash-completion/completions/nawiew",
                     "./usr/share/man/man1/nawiew.1.gz", "./usr/share/man/man1/nawiew-gui.1.gz",
                     "./usr/share/man/man8/nawiewd.8.gz",
                     "./usr/share/doc/nawiew/copyright"):
            with self.subTest(path=path):
                self.assertIn(path, listing)
        self.assertNotIn("__pycache__", listing)
        self.assertNotIn("/home/", listing)
        for line in listing.splitlines():
            self.assertIn("root/root", line)

    def test_man_pages_carry_the_program_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["dpkg-deb", "-x", str(self.main), tmp], check=True)
            for page in ("man1/nawiew.1.gz", "man1/nawiew-gui.1.gz", "man8/nawiewd.8.gz"):
                with self.subTest(page=page):
                    text = gzip.decompress(Path(tmp, "usr/share/man", page).read_bytes()).decode()
                    self.assertIn(f'"Nawiew {VERSION}"', text)
                    self.assertNotIn("@VERSION@", text)

    def test_main_package_metadata(self):
        self.assertEqual(self.field(self.main, "Version"), VERSION)
        self.assertEqual(self.field(self.main, "Architecture"), "all")
        depends = self.field(self.main, "Depends")
        for dep in ("python3-gi", "gir1.2-gtk-4.0", "gir1.2-adw-1"):
            self.assertIn(dep, depends)
        self.assertNotIn("cairo", depends)

    def test_dkms_package_layout_and_version_substitution(self):
        listing = self.contents(self.dkms)
        for name in ("acer_nitro_fan.c", "Makefile", "dkms.conf"):
            self.assertIn(f"./usr/src/acer-nitro-fan-{VERSION}/{name}", listing)
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["dpkg-deb", "-e", str(self.dkms), tmp], check=True)
            postinst = Path(tmp, "postinst").read_text()
            self.assertIn(f"VERSION={VERSION}", postinst)
            self.assertNotIn("@VERSION@", postinst)

    def test_build_writes_nothing_into_the_source_tree(self):
        """install.sh runs the build as root: a root-owned file in the tree blocks rm -rf."""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp, "src-copy")
            shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns("__pycache__", "dist", "*.pyc"))

            def snapshot() -> dict:
                return {str(p.relative_to(src)): p.stat().st_mtime_ns
                        for p in src.rglob("*")}

            before = snapshot()
            subprocess.run(["bash", str(src / "packaging/build-deb.sh"), str(Path(tmp, "out"))],
                           check=True, capture_output=True)
            self.assertEqual(snapshot(), before)

    def test_packaged_code_runs(self):
        """The copy inside the package is complete: the CLI and daemon import and start."""
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["dpkg-deb", "-x", str(self.main), tmp], check=True)
            launcher = Path(tmp, "usr/bin/nawiew").read_text()
            self.assertIn('sys.path.insert(0, "/usr/lib/nawiew")', launcher)
            self.assertTrue(launcher.startswith("#!/usr/bin/python3 -I\n"))
            lib = Path(tmp, "usr/lib/nawiew")
            for module in ("nawiew.cli", "nawiew.daemon"):
                with self.subTest(module=module):
                    out = subprocess.run(
                        [sys.executable, "-I", "-c",
                         f"import sys; sys.path.insert(0, {str(lib)!r}); "
                         f"from {module} import main; sys.exit(main(['--version']))"],
                        capture_output=True, text=True)
                    self.assertEqual(out.returncode, 0, out.stderr)
                    self.assertIn(VERSION, out.stdout + out.stderr)


if __name__ == "__main__":
    unittest.main()
