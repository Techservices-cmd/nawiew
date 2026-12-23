"""Plain-text report for bug reports: the facts the issue form asks for, in one place."""

import json
import os
from pathlib import Path

from . import __version__

DMI = Path("/sys/class/dmi/id")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip() or "nieznany"
    except OSError:
        return "nieznany"


def report(status: dict | None, toolkit: str | None = None, *,
           dmi: Path = DMI, kernel: str | None = None) -> str:
    """Version, model, BIOS, kernel, optional toolkit line and the service status."""
    lines = [
        f"Nawiew {__version__}",
        f"Model: {_read(dmi / 'product_name')}",
        f"BIOS: {_read(dmi / 'bios_version')}",
        f"Jądro: {kernel or os.uname().release}",
    ]
    if toolkit:
        lines.append(toolkit)
    lines.append("")
    if status is None:
        lines.append("Stan usługi: brak połączenia z usługą nawiew")
    else:
        lines.append("Stan usługi:")
        lines.append(json.dumps(status, ensure_ascii=False, indent=2))
    return "\n".join(lines) + "\n"
