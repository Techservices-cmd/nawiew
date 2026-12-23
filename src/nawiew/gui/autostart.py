"""Background mode: a per-user autostart entry that starts the app without a window.

The entry's presence is the setting itself. While it exists (and the desktop has not
switched it off), closing the window only hides it, so failsafe notifications still
arrive. No GTK here, so the rules are testable without PyGObject.
"""

import configparser
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

FILE_NAME = "io.github.nawiew.Nawiew.desktop"
COMMAND = "nawiew-gui"
BACKGROUND_FLAG = "--w-tle"


def autostart_file(env: Mapping[str, str] | None = None) -> Path:
    """$XDG_CONFIG_HOME/autostart/<id>.desktop, ~/.config when the variable is unset."""
    env = os.environ if env is None else env
    config = env.get("XDG_CONFIG_HOME", "")
    if not os.path.isabs(config):
        config = os.path.join(env.get("HOME") or str(Path.home()), ".config")
    return Path(config) / "autostart" / FILE_NAME


def entry() -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Nawiew\n"
        "Comment=Powiadomienia o bezpieczniku wentylatorów, bez otwierania okna\n"
        f"Exec={COMMAND} {BACKGROUND_FLAG}\n"
        f"TryExec={COMMAND}\n"
        "Icon=io.github.nawiew.Nawiew\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )


def available() -> bool:
    """Background start needs the installed launcher, not a run from the source tree."""
    return shutil.which(COMMAND) is not None


def is_enabled(path: Path | None = None) -> bool:
    path = autostart_file() if path is None else path
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    try:
        parser.read_string(text)
        section = parser["Desktop Entry"]
    except (configparser.Error, KeyError):
        return True
    if section.get("Hidden", "").strip().lower() == "true":
        return False
    return section.get("X-GNOME-Autostart-enabled", "").strip().lower() != "false"


def enable(path: Path | None = None) -> None:
    path = autostart_file() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(entry(), encoding="utf-8")
    os.replace(tmp, path)


def disable(path: Path | None = None) -> None:
    path = autostart_file() if path is None else path
    path.unlink(missing_ok=True)
