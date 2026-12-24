"""Geometry and wording of the history charts. Pure logic: no GTK needed."""

import subprocess
import sys
import unittest

from tests import helpers

from nawiew.gui import chart

BOX = (40.0, 10.0, 100.0, 50.0)       # left, top, width, height


class AxisTests(unittest.TestCase):
    def test_temperatures_leave_room_above_the_failsafe(self):
        # data 38-64, failsafe 90 plus 5 of headroom: steps of 10 give too many lines
        self.assertEqual(chart.axis([[41.0, 63.5], [38.2, None]], (10, 20, 50), 20, include=(95,)),
                         (20, 100, [20, 40, 60, 80, 100]))

    def test_narrow_data_still_gets_the_minimum_span(self):
        self.assertEqual(chart.axis([[50.0, 52.0]], (10, 20, 50), 20), (50, 70, [50, 60, 70]))

    def test_fan_speed_starts_at_zero(self):
        self.assertEqual(chart.axis([[1700, 5769], [2040]], (500, 1000, 2000, 5000), 1000, floor=0),
                         (0, 6000, [0, 2000, 4000, 6000]))
        self.assertEqual(chart.axis([[1700, 2040]], (500, 1000, 2000, 5000), 1000, floor=0),
                         (0, 3000, [0, 1000, 2000, 3000]))

    def test_ends_always_sit_on_gridlines(self):
        for data in ([[30.0, 85.0]], [[47.0, 51.0]], [[33.3, 99.9]], [[61.0]]):
            with self.subTest(data=data):
                lo, hi, lines = chart.axis(data, (10, 20, 50), 20, include=(95,))
                self.assertEqual((lines[0], lines[-1]), (lo, hi))
                self.assertLessEqual(len(lines), 5)

    def test_no_data(self):
        self.assertEqual(chart.axis([[None], []], (10, 20, 50), 20), (0, 20, [0, 10, 20]))
        self.assertEqual(chart.axis([], (500, 1000), 1000, floor=0), (0, 1000, [0, 500, 1000]))

    def test_label_spans(self):
        self.assertTrue(chart.spans_fit([(0, 40), (52, 90), (100, 120)], gap=10))
        self.assertFalse(chart.spans_fit([(0, 40), (45, 90)], gap=10))
        self.assertTrue(chart.spans_fit([(50, 90), (0, 40)], gap=10))


class GeometryTests(unittest.TestCase):
    def test_last_value_sits_at_the_right_edge(self):
        lines = chart.polylines([50.0, 60.0], slots=3, lo=50, hi=60, box=BOX)
        self.assertEqual(lines, [[(90.0, 60.0), (140.0, 10.0)]])

    def test_gaps_split_the_line(self):
        lines = chart.polylines([50.0, None, 55.0, 60.0], slots=4, lo=50, hi=60, box=BOX)
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(lines[0]), 1)       # a lone sample, drawn as a dot
        self.assertEqual(len(lines[1]), 2)

    def test_values_outside_the_range_are_clamped_to_the_box(self):
        (line,) = chart.polylines([0.0, 999.0], slots=2, lo=50, hi=60, box=BOX)
        self.assertEqual([y for _, y in line], [60.0, 10.0])

    def test_index_under_the_pointer(self):
        # 3 values in 5 slots: slots 2, 3, 4 hold data at x = 90, 115, 140.
        self.assertEqual(chart.index_at(116.0, n=3, slots=5, box=BOX), 1)
        self.assertEqual(chart.index_at(140.0, n=3, slots=5, box=BOX), 2)
        self.assertIsNone(chart.index_at(41.0, n=3, slots=5, box=BOX))   # before the data
        self.assertIsNone(chart.index_at(10.0, n=3, slots=5, box=BOX))   # outside the plot
        self.assertIsNone(chart.index_at(100.0, n=0, slots=5, box=BOX))

    def test_keyboard_nudge(self):
        self.assertEqual(chart.nudge(None, n=10, delta=-1), 9)    # first press: newest
        self.assertEqual(chart.nudge(None, n=10, delta=12), 9)
        self.assertEqual(chart.nudge(5, n=10, delta=-1), 4)
        self.assertEqual(chart.nudge(5, n=10, delta=12), 9)       # stops at the newest
        self.assertEqual(chart.nudge(3, n=10, delta=-12), 0)      # stops at the oldest
        self.assertEqual(chart.nudge(9, n=4, delta=-1), 2)        # fewer points after a restart
        self.assertIsNone(chart.nudge(None, n=0, delta=-1))

    def test_x_of_an_index_matches_the_lines(self):
        self.assertEqual(chart.x_of(1, n=3, slots=5, box=BOX), 115.0)

    def test_end_labels_only_when_the_ends_are_apart(self):
        self.assertTrue(chart.labels_fit([20.0, 40.0], min_gap=14))
        self.assertFalse(chart.labels_fit([20.0, 30.0], min_gap=14))
        self.assertTrue(chart.labels_fit([20.0], min_gap=14))


class WordingTests(unittest.TestCase):
    def test_stats_skip_gaps(self):
        self.assertEqual(chart.stats([50.0, None, 70.0, 60.0]), (60.0, 70.0, 60.0))
        self.assertEqual(chart.stats([50.0, None]), (None, 50.0, 50.0))
        self.assertIsNone(chart.stats([None, None]))
        self.assertIsNone(chart.stats([]))

    def test_ago(self):
        self.assertEqual(chart.ago(0), "teraz")
        self.assertEqual(chart.ago(5), "5 s temu")
        self.assertEqual(chart.ago(60), "1 min temu")
        self.assertEqual(chart.ago(750), "12 min 30 s temu")
        self.assertEqual(chart.ago(1800), "30 min temu")

    def test_since(self):
        self.assertEqual(chart.since(12), "od 12 s")
        self.assertEqual(chart.since(250), "od 4 min")
        self.assertEqual(chart.since(7200), "od 2 h")

    def test_sparkline_levels_and_gaps(self):
        # 4 slots, one character each: lowest, a gap, the middle, the top
        self.assertEqual(chart.sparkline([20.0, None, 60.0, 100.0], 20, 100, 4, 1), "▁ ▅█")

    def test_sparkline_takes_the_highest_value_of_each_group(self):
        self.assertEqual(chart.sparkline([20.0, 100.0, 20.0, 20.0], 20, 100, 4, 2), "█▁")

    def test_sparkline_short_history_starts_on_the_right(self):
        line = chart.sparkline([50.0] * 24, 0, 100, 360, 12)
        self.assertEqual(len(line), 30)
        self.assertEqual(line, " " * 28 + "▅▅")

    def test_sparkline_clamps_and_survives_a_flat_scale(self):
        self.assertEqual(chart.sparkline([150.0, -5.0], 0, 100, 2, 1), "█▁")
        self.assertEqual(chart.sparkline([7.0], 7, 7, 1, 1), "▁")

    def test_polish_plural(self):
        words = ("wiersz", "wiersze", "wierszy")
        cases = {1: "wiersz", 2: "wiersze", 4: "wiersze", 5: "wierszy", 12: "wierszy",
                 14: "wierszy", 22: "wiersze", 25: "wierszy", 112: "wierszy", 360: "wierszy",
                 362: "wiersze", 0: "wierszy"}
        for n, word in cases.items():
            with self.subTest(n=n):
                self.assertEqual(chart.plural(n, *words), word)

    def test_thousands_use_a_narrow_space(self):
        self.assertEqual(chart.thousands(0), "0")
        self.assertEqual(chart.thousands(5769), "5\u202f769")

    def test_csv_uses_polish_conventions(self):
        snap = {"step": 5, "slots": 360, "cpu_temp": [50.5, None, 91.0], "gpu_temp": [40.0, 41.2, 70.0],
                "cpu_rpm": [2000, None, 5000], "gpu_rpm": [2500, 2600, 5769],
                "failsafe": [False, None, True], "game": [False, None, True]}
        text = chart.to_csv(snap, now=1000.0, fmt_time=lambda t: f"T{int(t)}")
        self.assertEqual(text.splitlines(), [
            "czas;temperatura CPU (°C);temperatura GPU (°C);obroty CPU (obr./min);"
            "obroty GPU (obr./min);bezpiecznik;tryb gry",
            "T990;50,5;40,0;2000;2500;nie;nie",
            "T995;;41,2;;2600;;",
            "T1000;91,0;70,0;5000;5769;tak;tak",
        ])

    def test_csv_from_a_service_without_failsafe_data(self):
        snap = {"step": 5, "slots": 360, "cpu_temp": [50.5], "gpu_temp": [40.0],
                "cpu_rpm": [2000], "gpu_rpm": [2500]}
        self.assertEqual(chart.to_csv(snap, 1000.0, str).splitlines()[1], "1000.0;50,5;40,0;2000;2500;;")

    def test_failsafe_episodes(self):
        self.assertEqual(chart.episodes([]), [])
        self.assertEqual(chart.episodes([False, True, True, None, True, False, True]),
                         [(1, 2), (4, 4), (6, 6)])

    def test_duration(self):
        self.assertEqual([chart.duration(s) for s in (5, 60, 80, 600)],
                         ["5 s", "1 min", "1 min 20 s", "10 min"])

    def test_failsafe_summary(self):
        self.assertIsNone(chart.failsafe_summary([], 5))
        self.assertIsNone(chart.failsafe_summary([None, None], 5))
        self.assertEqual(chart.failsafe_summary([False, None, False], 5), "Bezpiecznik się nie włączał.")
        once = [False] * 4 + [True] * 24 + [False] * 120
        self.assertEqual(chart.failsafe_summary(once, 5),
                         "Bezpiecznik włączył się raz, na 2 min. Ostatni raz działał 10 min temu.")
        twice_now = [True] * 3 + [False] * 10 + [True] * 2
        self.assertEqual(chart.failsafe_summary(twice_now, 5),
                         "Bezpiecznik włączył się 2 razy, łącznie na 25 s. Działa teraz.")

    def test_game_summary(self):
        self.assertIsNone(chart.game_summary([], 5))
        self.assertIsNone(chart.game_summary([None, False, False], 5))
        once = [False] * 4 + [True] * 24 + [False] * 120
        self.assertEqual(chart.game_summary(once, 5),
                         "Tryb gry włączył się raz, na 2 min. Ostatni raz działał 10 min temu.")
        self.assertEqual(chart.game_summary([True] * 3 + [None] * 10 + [True] * 2, 5),
                         "Tryb gry włączył się 2 razy, łącznie na 25 s. Działa teraz.")

    def test_lane_lines_up_with_the_sparkline(self):
        flags = [False] * 12 + [True] * 12 + [False] * 23 + [True]     # last 4 minutes
        spark = chart.sparkline([50.0] * len(flags), 0, 100, 360, 12)
        text = chart.lane(flags, 360, 12)
        self.assertEqual(len(text), len(spark))
        self.assertEqual(text, " " * 27 + "━ ━")
        self.assertEqual(chart.lane([], 360, 12), " " * 30)

    def test_no_dashes(self):
        texts = [chart.ago(s) for s in (0, 5, 60, 750)] + [chart.since(s) for s in (5, 500, 9000)]
        for text in texts:
            self.assertNotIn("\u2014", text)
            self.assertNotIn("\u2013", text)


class NoGtkTests(unittest.TestCase):
    def test_module_does_not_load_gtk(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import nawiew.gui.chart; "
                "print('gi' in sys.modules)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(helpers.SRC)],
                             capture_output=True, text=True, check=True).stdout
        self.assertEqual(out.strip(), "False")


if __name__ == "__main__":
    unittest.main()
