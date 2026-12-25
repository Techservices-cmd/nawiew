"""Wire protocol between nawiewd and its clients: one JSON object per line."""

import json

from . import state
from .history import RANGES as HISTORY_RANGES

DEFAULT_SOCKET = "/run/nawiew/nawiew.sock"
MAX_MESSAGE = 4096

READ_COMMANDS = {"status", "subscribe", "history", "sessions"}
WRITE_COMMANDS = {"set_mode", "set_custom", "set_coolboost", "set_settings", "clear_sessions"}


class ProtocolError(ValueError):
    pass


def encode(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"


def decode(line: bytes) -> dict:
    if len(line) > MAX_MESSAGE:
        raise ProtocolError("wiadomość jest za długa")
    try:
        obj = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("to nie jest poprawny JSON") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("oczekiwano obiektu JSON")
    return obj


def _int_in(value, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ProtocolError(f"{what}: oczekiwano liczby całkowitej {low}-{high}")
    return value


def check_apps(apps, error=ValueError) -> list[str]:
    """The game mode list as sent, or `error` saying what is wrong with it."""
    if not isinstance(apps, list):
        raise error("game_apps: oczekiwano listy nazw programów")
    if len(apps) > state.MAX_GAME_APPS:
        raise error(f"game_apps: lista może mieć najwyżej {state.MAX_GAME_APPS} pozycje")
    clean = []
    for name in apps:
        good = state.clean_app(name)
        if good is None:
            raise error(f"game_apps: nazwa programu to 1-{state.MAX_APP_NAME} znaków, "
                        "bez ukośników")
        clean.append(good)
    return state.clean_apps(clean)


def check_app_cooling(value, error=ValueError) -> dict[str, str]:
    """The per-game cooling as sent, or `error` saying what is wrong with it."""
    if not isinstance(value, dict):
        raise error("game_app_cooling: oczekiwano par nazwa programu i chłodzenie")
    if len(value) > state.MAX_GAME_APPS:
        raise error(f"game_app_cooling: najwyżej {state.MAX_GAME_APPS} gier i programów")
    for name, kind in value.items():
        if state.clean_app(name) is None:
            raise error(f"game_app_cooling: nazwa programu to 1-{state.MAX_APP_NAME} znaków, "
                        "bez ukośników")
        if kind not in state.GAME_APP_COOLING:
            raise error("game_app_cooling: chłodzenie coolboost, max albo auto")
    return state.clean_app_cooling(value)


def _only(req: dict, allowed: set[str]) -> None:
    extra = set(req) - allowed - {"cmd", "id"}
    if extra:
        raise ProtocolError(f"nieznane pola: {', '.join(sorted(extra))}")


def validate_request(req: dict) -> dict:
    """Check a decoded request and return a clean copy (without "id")."""
    cmd = req.get("cmd")
    if not isinstance(cmd, str) or cmd not in READ_COMMANDS | WRITE_COMMANDS:
        raise ProtocolError(f"nieznane polecenie: {cmd!r}")

    if cmd == "history":
        _only(req, {"range"})
        rng = req.get("range", "recent")
        if rng not in HISTORY_RANGES:
            raise ProtocolError("range: recent albo day")
        return {"cmd": cmd, "range": rng}
    if cmd in READ_COMMANDS or cmd == "clear_sessions":
        _only(req, set())
        return {"cmd": cmd}
    if cmd == "set_mode":
        _only(req, {"mode"})
        if req.get("mode") not in state.MODES:
            raise ProtocolError("mode: auto, max albo custom")
        return {"cmd": cmd, "mode": req["mode"]}
    if cmd == "set_custom":
        _only(req, {"cpu", "gpu"})
        return {"cmd": cmd,
                "cpu": _int_in(req.get("cpu"), 0, 100, "cpu"),
                "gpu": _int_in(req.get("gpu"), 0, 100, "gpu")}
    if cmd == "set_coolboost":
        _only(req, {"on"})
        if not isinstance(req.get("on"), bool):
            raise ProtocolError("on: oczekiwano true albo false")
        return {"cmd": cmd, "on": req["on"]}

    # set_settings
    _only(req, {"failsafe_temp", "coolboost_engine", "game_detect", "game_cooling", "game_apps",
                "game_power", "game_app_cooling"})
    out: dict = {"cmd": cmd}
    if "failsafe_temp" in req:
        out["failsafe_temp"] = _int_in(req["failsafe_temp"], state.FAILSAFE_MIN,
                                       state.FAILSAFE_MAX, "failsafe_temp")
    if "coolboost_engine" in req:
        if req["coolboost_engine"] not in state.ENGINES:
            raise ProtocolError("coolboost_engine: auto, hardware albo software")
        out["coolboost_engine"] = req["coolboost_engine"]
    if "game_detect" in req:
        if req["game_detect"] not in state.GAME_DETECT:
            raise ProtocolError("game_detect: all, games albo off")
        out["game_detect"] = req["game_detect"]
    if "game_cooling" in req:
        if req["game_cooling"] not in state.GAME_COOLING:
            raise ProtocolError("game_cooling: coolboost albo max")
        out["game_cooling"] = req["game_cooling"]
    if "game_apps" in req:
        out["game_apps"] = check_apps(req["game_apps"], ProtocolError)
    if "game_power" in req:
        if not isinstance(req["game_power"], bool):
            raise ProtocolError("game_power: oczekiwano true albo false")
        out["game_power"] = req["game_power"]
    if "game_app_cooling" in req:
        out["game_app_cooling"] = check_app_cooling(req["game_app_cooling"], ProtocolError)
    if len(out) == 1:
        raise ProtocolError("brak ustawień do zmiany")
    return out
