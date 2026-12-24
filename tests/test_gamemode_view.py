"""Game mode texts and the program list of the window, without GTK."""

import unittest

from tests import helpers  # noqa: F401

from nawiew import state
from nawiew.gui import gamemode


def status(mode="auto", coolboost=False, **game) -> dict:
    info = {"active": True, "name": "Cyberpunk2077", "reason": "game", "since": 1.0,
            "cooldown": None, "power": "off", "effect": "coolboost", **game}
    return {"mode": mode, "coolboost": coolboost, "game_detect": "all", "game": info}


class SummaryTests(unittest.TestCase):
    def test_no_session(self):
        self.assertIsNone(gamemode.summary({"game": {"active": False}}))
        self.assertIsNone(gamemode.summary({}))

    def test_game_with_coolboost_and_power(self):
        self.assertEqual(gamemode.summary(status(power="held")),
                         "Tryb gry: Cyberpunk2077. Wentylatory z CoolBoost, "
                         "profil zasilania Wydajność.")

    def test_reasons(self):
        self.assertEqual(gamemode.summary(status(name="Blender", reason="app", effect="max")),
                         "Tryb gry: Blender z Twojej listy. Wentylatory na 100%.")
        self.assertTrue(gamemode.summary(status(name="cc1plus", reason="load"))
                        .startswith("Tryb gry: duże obciążenie (cc1plus)."))

    def test_fans_left_alone(self):
        self.assertEqual(gamemode.summary(status(mode="custom", effect=None)),
                         "Tryb gry: Cyberpunk2077. Obroty bez zmian w trybie Custom.")
        self.assertEqual(gamemode.summary(status(coolboost=True, effect=None)),
                         "Tryb gry: Cyberpunk2077. CoolBoost i tak włączony.")

    def test_cooldown(self):
        self.assertEqual(gamemode.summary(status(cooldown=45)),
                         "Tryb gry: Cyberpunk2077 już nie działa. Koniec za 45 s, "
                         "bo laptop jeszcze stygnie.")

    def test_boost_note_only_when_game_mode_turned_it_on(self):
        self.assertIsNotNone(gamemode.boost_note(status()))
        self.assertIsNone(gamemode.boost_note(status(coolboost=True, effect=None)))
        self.assertIsNone(gamemode.boost_note({"coolboost": False}))

    def test_supported(self):
        self.assertTrue(gamemode.supported(status()))
        self.assertFalse(gamemode.supported({"mode": "auto"}))
        self.assertFalse(gamemode.supported(None))

    def test_choices_follow_the_service(self):
        self.assertEqual(tuple(v for v, _ in gamemode.DETECT_CHOICES), state.GAME_DETECT)
        self.assertEqual(tuple(v for v, _ in gamemode.COOLING_CHOICES), state.GAME_COOLING)


class ListTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(gamemode.add_app(["obs"], "  Blender "), (["obs", "Blender"], None))
        for bad in ("", "/usr/bin/blender", "x" * 65, "a\tb"):
            apps, error = gamemode.add_app(["obs"], bad)
            self.assertEqual(apps, ["obs"])
            self.assertIn("bez ukośników", error)

    def test_no_repeats_and_a_limit(self):
        self.assertEqual(gamemode.add_app(["Blender"], "blender.exe"),
                         (["Blender"], "„blender.exe” już jest na liście."))
        full = [f"p{i}" for i in range(state.MAX_GAME_APPS)]
        self.assertEqual(gamemode.add_app(full, "obs")[1],
                         "Lista może mieć najwyżej 32 pozycje.")

    def test_remove_and_subtitle(self):
        self.assertEqual(gamemode.remove_app(["Blender", "obs"], "BLENDER"), ["obs"])
        self.assertEqual(gamemode.apps_subtitle(["Blender", "obs"]), "Blender, obs")
        self.assertIn("rozpoznaje sam", gamemode.apps_subtitle([]))


if __name__ == "__main__":
    unittest.main()
