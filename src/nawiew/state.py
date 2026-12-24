"""User settings and their persistence."""

import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, fields
from pathlib import Path

log = logging.getLogger(__name__)

MODES = ("auto", "max", "custom")
ENGINES = ("auto", "hardware", "software")
FAILSAFE_MIN = 80
FAILSAFE_MAX = 95


@dataclass
class Settings:
    mode: str = "auto"
    cpu: int = 50
    gpu: int = 50
    coolboost: bool = False
    failsafe_temp: int = 90
    coolboost_engine: str = "auto"


def _clamp_int(value, low: int, high: int, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return int(min(max(round(value), low), high))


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


def write_atomic(path: Path, text: str, prefix: str) -> None:
    """Replace a file in one step (temporary file + rename): a crash leaves the old one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=prefix, dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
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
