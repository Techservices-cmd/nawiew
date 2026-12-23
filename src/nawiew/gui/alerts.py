"""When and what to tell the user about the failsafe outside the window.

Kept free of GTK so the rules run in the test suite without PyGObject.
"""

from ..controller import FAILSAFE_HYSTERESIS


def failsafe_change(before: dict | None, after: dict) -> str | None:
    """'started' when the failsafe has just tripped, 'ended' when it has just let go."""
    was = bool(before and before.get("failsafe_active"))
    now = bool(after.get("failsafe_active"))
    if now and not was:
        return "started"
    if was and not now:
        return "ended"
    return None


def failsafe_notice(status: dict) -> tuple[str, str]:
    """Title and body of the desktop notification for a tripped failsafe."""
    temps = [f"{chip.upper()} {round(status[chip]['temp'])}°C"
             for chip in ("cpu", "gpu")
             if (status.get(chip) or {}).get("temp") is not None]
    release = status["failsafe_temp"] - FAILSAFE_HYSTERESIS
    body = f"Zwykła praca wróci poniżej {release}°C."
    if temps:
        body = f"{', '.join(temps)}. {body}"
    return "Bezpiecznik: wentylatory na maksimum", body
