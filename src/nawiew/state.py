"""User settings and their persistence."""

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

log = logging.getLogger(__name__)

MODES = ("auto", "max", "custom")
ENGINES = ("auto", "hardware", "software")
FAILSAFE_MIN = 80
FAILSAFE_MAX = 95
GAME_DETECT = ("all", "games", "off")     # what starts game mode
GAME_COOLING = ("coolboost", "max")       # what game mode does to the fans in Auto
# The same for one game or program; "auto" leaves the fans as Auto has them.
GAME_APP_COOLING = ("coolboost", "max", "auto")
MAX_GAME_APPS = 32
MAX_APP_NAME = 64


@dataclass
class Settings:
    mode: str = "auto"
    cpu: int = 50
    gpu: int = 50
    coolboost: bool = False
    failsafe_temp: int = 90
    coolboost_engine: str = "auto"
    game_detect: str = "all"
    game_cooling: str = "coolboost"
    game_apps: list[str] = field(default_factory=list)
    game_power: bool = True              # hold the performance power profile while playing
    # Cooling for chosen games and programs, by the name game mode shows.
    game_app_cooling: dict[str, str] = field(default_factory=dict)


def _clamp_int(value, low: int, high: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return int(min(max(round(value), low), high))


def clean_app(name) -> str | None:
    """A program name for the game mode list, or None if it cannot be one."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if (not name or len(name) > MAX_APP_NAME or not name.isprintable()
            or "/" in name or "\\" in name):
        return None
    return name


def app_key(name: str) -> str:
    """How program names are compared: case and ".exe" do not matter."""
    name = name.strip().casefold()
    return name[:-4] if name.endswith(".exe") else name


def clean_apps(raw) -> list[str]:
    """The usable names from a list, without repeats (case ignored), at most MAX_GAME_APPS."""
    if not isinstance(raw, list):
        return []
    found: dict[str, str] = {}
    for item in raw:
        name = clean_app(item)
        if name is not None:
            found.setdefault(name.casefold(), name)
    return list(found.values())[:MAX_GAME_APPS]


def clean_app_cooling(raw) -> dict[str, str]:
    """The usable entries of the per-game cooling, without repeats, at most MAX_GAME_APPS."""
    if not isinstance(raw, dict):
        return {}
    found: dict[str, tuple[str, str]] = {}
    for item, kind in raw.items():
        name = clean_app(item)
        if name is not None and kind in GAME_APP_COOLING:
            found.setdefault(app_key(name), (name, kind))
    return dict(list(found.values())[:MAX_GAME_APPS])


def with_app_cooling(chosen: dict[str, str], name: str, kind: str | None) -> dict[str, str]:
    """`chosen` with this game's cooling set in its place (at the end when new), or dropped
    when `kind` is None."""
    key, name = app_key(name), name.strip()
    if kind is None:
        return {app: k for app, k in chosen.items() if app_key(app) != key}
    if any(app_key(app) == key for app in chosen):
        return {(name if app_key(app) == key else app): (kind if app_key(app) == key else k)
                for app, k in chosen.items()}
    return {**chosen, name: kind}


def own_cooling(settings: Settings, name: str | None) -> str | None:
    """The cooling set for this game or program alone, or None when the general one applies."""
    if not name:
        return None
    key = app_key(name)
    return next((kind for app, kind in settings.game_app_cooling.items()
                 if app_key(app) == key), None)


def sanitize(raw: dict) -> Settings:
    """Build Settings from untrusted data, replacing bad values with defaults."""
    d = Settings()
    return Settings(
        mode=raw.get("mode") if raw.get("mode") in MODES else d.mode,
        cpu=_clamp_int(raw.get("cpu"), 0, 100, d.cpu),
        gpu=_clamp_int(raw.get("gpu"), 0, 100, d.gpu),
        coolboost=raw.get("coolboost") if isinstance(raw.get("coolboost"), bool) else d.coolboost,
        failsafe_temp=_clamp_int(raw.get("failsafe_temp"), FAILSAFE_MIN, FAILSAFE_MAX,
                                 d.failsafe_temp),
        coolboost_engine=(raw.get("coolboost_engine")
                          if raw.get("coolboost_engine") in ENGINES else d.coolboost_engine),
        game_detect=(raw.get("game_detect")
                     if raw.get("game_detect") in GAME_DETECT else d.game_detect),
        game_cooling=(raw.get("game_cooling")
                      if raw.get("game_cooling") in GAME_COOLING else d.game_cooling),
        game_apps=clean_apps(raw.get("game_apps")),
        game_power=(raw.get("game_power") if isinstance(raw.get("game_power"), bool)
                    else d.game_power),
        game_app_cooling=clean_app_cooling(raw.get("game_app_cooling")),
    )


def load_settings(path: Path) -> Settings:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Settings()
    except (OSError, ValueError) as exc:
        log.warning("Cannot read %s (%s), using defaults", path, exc)
        return Settings()
    if not isinstance(raw, dict):
        log.warning("Unexpected content in %s, using defaults", path)
        return Settings()
    known = {f.name for f in fields(Settings)}
    return sanitize({k: v for k, v in raw.items() if k in known})


def write_atomic(path: Path, text: str, prefix: str, mode: int = 0o644) -> None:
    """Replace a file in one step (temporary file + rename): a crash leaves the old one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def save_settings(path: Path, settings: Settings) -> None:
    """Write settings atomically."""
    write_atomic(path, json.dumps(asdict(settings), indent=2) + "\n", ".state-")
