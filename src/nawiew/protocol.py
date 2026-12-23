"""Wire protocol between nawiewd and its clients: one JSON object per line."""

import json

from . import state

DEFAULT_SOCKET = "/run/nawiew/nawiew.sock"
MAX_MESSAGE = 4096

READ_COMMANDS = {"status", "subscribe", "history"}
WRITE_COMMANDS = {"set_mode", "set_custom", "set_coolboost", "set_settings"}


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


def _only(req: dict, allowed: set[str]) -> None:
    extra = set(req) - allowed - {"cmd", "id"}
    if extra:
        raise ProtocolError(f"nieznane pola: {', '.join(sorted(extra))}")


def validate_request(req: dict) -> dict:
    """Check a decoded request and return a clean copy (without "id")."""
    cmd = req.get("cmd")
    if not isinstance(cmd, str) or cmd not in READ_COMMANDS | WRITE_COMMANDS:
        raise ProtocolError(f"nieznane polecenie: {cmd!r}")

    if cmd in READ_COMMANDS:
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
    _only(req, {"failsafe_temp", "coolboost_engine"})
    out: dict = {"cmd": cmd}
    if "failsafe_temp" in req:
        out["failsafe_temp"] = _int_in(req["failsafe_temp"], state.FAILSAFE_MIN,
                                       state.FAILSAFE_MAX, "failsafe_temp")
    if "coolboost_engine" in req:
        if req["coolboost_engine"] not in state.ENGINES:
            raise ProtocolError("coolboost_engine: auto, hardware albo software")
        out["coolboost_engine"] = req["coolboost_engine"]
    if len(out) == 1:
        raise ProtocolError("brak ustawień do zmiany")
    return out
