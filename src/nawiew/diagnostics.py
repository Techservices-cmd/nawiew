"""Plain-text report for bug reports: the facts the issue form asks for, in one place.

The About dialog shows it as debugging information and `nawiew diagnostyka` prints it
with the service log added. It carries no host name and no serial numbers.
"""

import json
import os
import subprocess
from pathlib import Path

from . import __version__

SYS = Path("/sys")
ETC = Path("/etc")
DMI = SYS / "class" / "dmi" / "id"
MODPROBE_CONF = "modprobe.d/nawiew-acer-wmi.conf"
SECURE_BOOT = "firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
JOURNAL_LINES = 40

DRIVER_LABELS = {
    "hwmon": "czujniki hwmon",
    "acer_wmi": "acer_wmi",
    "acer_nitro_fan": "acer_nitro_fan",
    "modprobe": f"/etc/{MODPROBE_CONF}",
    "secure_boot": "Secure Boot",
}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip() or "nieznany"
    except OSError:
        return "nieznany"


def _hwmon_number(path: Path) -> int:
    digits = path.name.removeprefix("hwmon")
    return int(digits) if digits.isdigit() else 1 << 30


def drivers(sys_root: Path = SYS, etc: Path = ETC) -> dict[str, str]:
    """What the kernel offers for the fans: sensors, modules, the modprobe file, Secure Boot."""
    try:
        chips = sorted((sys_root / "class" / "hwmon").iterdir(), key=_hwmon_number)
    except OSError:
        chips = []
    named = [f"{_read(c / 'name')} ({c.name})" for c in chips if (c / "name").is_file()]

    modules = sys_root / "module"
    acer_wmi = "niezaładowany"
    if (modules / "acer_wmi").is_dir():
        acer_wmi = f"załadowany, force_caps={_read(modules / 'acer_wmi/parameters/force_caps')}"
    nitro = "niezaładowany"
    if (modules / "acer_nitro_fan").is_dir():
        nitro = f"załadowany, wersja {_read(modules / 'acer_nitro_fan/version')}"

    try:
        text = (etc / MODPROBE_CONF).read_text(encoding="utf-8", errors="replace")
        options = [ln.strip() for ln in text.splitlines()
                   if ln.strip() and not ln.lstrip().startswith("#")]
        modprobe = "; ".join(options) or "bez opcji"
    except OSError:
        modprobe = "brak pliku"

    try:
        flag = (sys_root / SECURE_BOOT).read_bytes()   # 4 bytes of attributes, then the value
        secure_boot = {0: "wyłączony", 1: "włączony"}.get(flag[4], "nieznany") \
            if len(flag) == 5 else "nieznany"
    except OSError:
        secure_boot = "nieznany"

    return {"hwmon": ", ".join(named) or "brak", "acer_wmi": acer_wmi,
            "acer_nitro_fan": nitro, "modprobe": modprobe, "secure_boot": secure_boot}


def journal(run=subprocess.run) -> list[str] | None:
    """The service's last log lines since boot; [] when none can be seen, None on failure."""
    cmd = ["journalctl", "-u", "nawiew", "-b", "-n", str(JOURNAL_LINES),
           "--no-pager", "--no-hostname", "-o", "short-iso", "-q"]
    try:
        done = run(cmd, capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return [line for line in done.stdout.splitlines() if line.strip()]


def collect(status: dict | None, toolkit: str | None = None, *, dmi: Path = DMI,
            kernel: str | None = None, sys_root: Path = SYS, etc: Path = ETC) -> dict:
    data = {
        "version": __version__,
        "model": _read(dmi / "product_name"),
        "bios": _read(dmi / "bios_version"),
        "kernel": kernel or os.uname().release,
        "drivers": drivers(sys_root, etc),
        "status": status,
    }
    if toolkit:
        data["toolkit"] = toolkit
    return data


def render(data: dict, journal_lines: list[str] | None = None, *,
           with_journal: bool = False) -> str:
    lines = [
        f"Nawiew {data['version']}",
        f"Model: {data['model']}",
        f"BIOS: {data['bios']}",
        f"Jądro: {data['kernel']}",
    ]
    if data.get("toolkit"):
        lines.append(data["toolkit"])
    lines += ["", "Sterowniki:"]
    lines += [f"  {DRIVER_LABELS[key]}: {value}" for key, value in data["drivers"].items()]
    lines.append("")
    if data["status"] is None:
        lines.append("Stan usługi: brak połączenia z usługą nawiew")
    else:
        lines.append("Stan usługi:")
        lines.append(json.dumps(data["status"], ensure_ascii=False, indent=2))
    if with_journal:
        lines.append("")
        if journal_lines is None:
            lines.append("Dziennik usługi: nie udało się uruchomić journalctl.")
        elif not journal_lines:
            lines.append("Dziennik usługi: brak wpisów od startu systemu. Jeśli usługa działa, "
                         "to konto nie widzi dziennika systemowego: uruchom "
                         "„sudo nawiew diagnostyka”.")
        else:
            lines.append(f"Dziennik usługi (najwyżej {JOURNAL_LINES} ostatnich wpisów "
                         "od startu systemu):")
            lines += journal_lines
    return "\n".join(lines) + "\n"


_NO_JOURNAL = object()


def report(status: dict | None, toolkit: str | None = None, *, dmi: Path = DMI,
           kernel: str | None = None, sys_root: Path = SYS, etc: Path = ETC,
           journal=_NO_JOURNAL) -> str:
    """Version, model, BIOS, kernel, optional toolkit line, drivers and the service status,
    then the service log when `journal` is given (a list of lines, [] or None)."""
    data = collect(status, toolkit, dmi=dmi, kernel=kernel, sys_root=sys_root, etc=etc)
    if journal is _NO_JOURNAL:
        return render(data)
    return render(data, journal, with_journal=True)
