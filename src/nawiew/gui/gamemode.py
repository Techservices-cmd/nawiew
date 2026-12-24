"""Game mode in the window: the line under the mode switch and the program list.

Kept free of GTK so the rules run in the test suite without PyGObject.
"""

from .. import state
from ..games import match_key

DETECT_CHOICES = (
    ("all", "Dla gier, programów z listy i dużego obciążenia"),
    ("games", "Tylko dla gier i programów z listy"),
    ("off", "Nigdy"),
)
COOLING_CHOICES = (
    ("coolboost", "CoolBoost"),
    ("max", "Max, oba wentylatory na 100%"),
)
GROUP_TEXT = ("Gdy działa gra albo wymagający program, Nawiew chłodzi mocniej, żeby procesor "
              "i karta graficzna nie zwalniały od temperatury. Gry Steam, Wine i Protona "
              "rozpoznaje sam. Duże obciążenie to średnio ponad 60% procesora przez 30 sekund, "
              "na przykład kompilacja albo renderowanie.")
MODE_NAMES = {"auto": "Auto", "max": "Max", "custom": "Custom"}
OLD_SERVICE = ("Usługa nie zna jeszcze trybu gry. Uruchom ją ponownie: "
               "sudo systemctl restart nawiew")


def supported(status: dict | None) -> bool:
    return bool(status and "game_detect" in status and "game" in status)


def summary(status: dict) -> str | None:
    """One or two sentences about the game mode session, or None without one."""
    game = status.get("game") or {}
    if not game.get("active"):
        return None
    name, reason = game.get("name") or "gra", game.get("reason")
    if reason == "load":
        what = f"duże obciążenie ({name})"
    elif reason == "app":
        what = f"{name} z Twojej listy"
    else:
        what = name
    if game.get("cooldown") is not None:
        return (f"Tryb gry: {what} już nie działa. Koniec za {game['cooldown']} s, "
                "bo laptop jeszcze stygnie.")

    parts = []
    effect = game.get("effect")
    if effect == "coolboost":
        parts.append("wentylatory z CoolBoost")
    elif effect == "max":
        parts.append("wentylatory na 100%")
    elif status.get("mode") != "auto":
        parts.append(f"obroty bez zmian w trybie {MODE_NAMES.get(status.get('mode'), '')}")
    else:
        parts.append("CoolBoost i tak włączony")
    if game.get("power") == "held":
        parts.append("profil zasilania Wydajność")
    text = ", ".join(parts)
    return f"Tryb gry: {what}. {text[0].upper()}{text[1:]}."


def boost_note(status: dict) -> str | None:
    """Why CoolBoost runs although its switch is off, or None."""
    game = status.get("game") or {}
    if game.get("effect") == "coolboost" and not status.get("coolboost"):
        return "Teraz włącza go tryb gry, do jego końca."
    return None


def apps_subtitle(apps: list[str]) -> str:
    if not apps:
        return "Pusta. Gry Steam, Wine i Protona Nawiew rozpoznaje sam."
    return ", ".join(apps)


def add_app(apps: list[str], text: str) -> tuple[list[str], str | None]:
    """The list with `text` added, or the same list and what is wrong with `text`."""
    name = state.clean_app(text)
    if name is None:
        return apps, (f"Nazwa programu to 1-{state.MAX_APP_NAME} znaków, bez ukośników, "
                      "na przykład blender.")
    if match_key(name) in {match_key(a) for a in apps}:
        return apps, f"„{name}” już jest na liście."
    if len(apps) >= state.MAX_GAME_APPS:
        return apps, f"Lista może mieć najwyżej {state.MAX_GAME_APPS} pozycje."
    return [*apps, name], None


def remove_app(apps: list[str], name: str) -> list[str]:
    return [a for a in apps if match_key(a) != match_key(name)]
