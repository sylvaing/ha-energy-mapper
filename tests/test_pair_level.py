"""An up and a down of the same size are not paired across a minute where
the curve shows the load off (#184): a load of 770 W that ran four minutes
was given the down of another one an hour later, the house back near its
base in between.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import LoadLevel, pair_steps  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady  # noqa: E402

MIN = 60.0
T = DAY0 + 10 * HOUR
BASE = 300.0


def curve(*loads, start=-60, end=120):
    """The load every 10 s from ``start`` to ``end`` (minutes around T):
    the base and the ``(from, to, W)`` loads, in minutes."""

    def at(t):
        return BASE + sum(w for a, b, w in loads if T + a * MIN <= t < T + b * MIN)

    return [(t, at(t)) for t in (T + start * MIN + i * 10.0 for i in range(int((end - start) * 6)))]


def up(minute, w):
    return Step(T + minute * MIN, w, BASE, BASE + w)


def down(minute, w):
    return Step(T + minute * MIN, -w, BASE + w, BASE)


def spans(acts):
    return [(round((a.start - T) / MIN, 1), round((a.end - T) / MIN, 1)) for a in acts]


class LoadLevelTests(unittest.TestCase):
    def test_a_whole_minute_under_half_the_power(self):
        level = LoadLevel(curve((0, 4, 770), (5, 60, 2000)), BASE)
        self.assertFalse(level.absent(T + 0.5 * MIN, T + 4 * MIN, 770))
        self.assertTrue(level.absent(T + 0.5 * MIN, T + 60 * MIN, 770))  # off from 4 to 5
        # what the load holds is compared with the pair's own power
        self.assertTrue(level.absent(T + 10 * MIN, T + 50 * MIN, 4100))
        self.assertFalse(level.absent(T + 10 * MIN, T + 50 * MIN, 3900))

    def test_the_minutes_of_the_two_steps_do_not_count(self):
        # on at 0:40, off at 3:20: the load is there for a part of the first
        # and of the last minute only
        level = LoadLevel(curve((0 + 40 / 60, 3 + 20 / 60, 770)), BASE)
        self.assertFalse(level.absent(T + 40.0, T + 3 * MIN + 20.0, 770))
        # ... and a use shorter than a minute has nothing to be judged on
        self.assertFalse(level.absent(T + 10 * MIN + 5.0, T + 10 * MIN + 50.0, 770))

    def test_a_dip_shorter_than_a_minute_is_not_an_absence(self):
        # 20 s without the load in a minute: its mean stays above half
        points = [
            (t, v if not T + 10 * MIN + 20 <= t < T + 10 * MIN + 40 else BASE) for t, v in curve((0, 30, 770))
        ]
        self.assertFalse(LoadLevel(points, BASE).absent(T, T + 30 * MIN, 770))

    def test_a_minute_without_a_reading_holds_the_last_one(self):
        # a meter that reports on change: nothing while the load is steady
        points = [(T - MIN, BASE), (T, BASE + 770), (T + 30 * MIN, BASE)]
        level = LoadLevel(points, BASE)
        self.assertFalse(level.absent(T, T + 30 * MIN, 770))
        self.assertTrue(level.absent(T, T + 40 * MIN, 770))

    def test_no_reading_at_all(self):
        self.assertFalse(LoadLevel([], BASE).absent(T, T + HOUR, 770))


class PairingTests(unittest.TestCase):
    # 770 W from 0:40 to 4, then 2 kW from 5 to 17, then 1.1 kW to the end
    # with 790 W from 50 to 56 and 720 W from 58 to 61 over it
    LOADS = ((40 / 60, 4, 770), (5, 17, 2000), (18, 120, 1100), (50, 56, 790), (58, 61, 720))

    def steps(self):
        # two ups before, whose downs were not seen; the down at 4 is closer
        # in size to the first of them than to its own up
        return [
            up(-41, 783),
            up(-40, 737),
            up(40 / 60, 789),
            down(4, 753),
            up(5, 2000),
            down(17, 2000),
            up(50, 791),
            down(56, 781),
            up(58, 693),
            down(61, 744),
        ]

    def test_without_the_level_the_closest_size_wins(self):
        acts = pair_steps(self.steps())
        self.assertIn((-40.0, 4.0), spans(acts))
        self.assertIn((0.7, 61.0), spans(acts))  # the use of the issue: an hour for four minutes

    def test_each_down_takes_the_up_the_curve_allows(self):
        steps = self.steps()
        acts = pair_steps(steps, level=LoadLevel(curve(*self.LOADS), BASE))
        self.assertEqual(spans(acts), [(0.7, 4.0), (5.0, 17.0), (50.0, 56.0), (58.0, 61.0)])
        self.assertEqual([round(a.power_w) for a in acts], [771, 2000, 786, 718])
        # the ups whose load was gone stay unpaired
        self.assertEqual([s.used for s in steps[:2]], [False, False])

    def test_a_down_with_no_up_the_curve_allows_stays_unpaired(self):
        steps = [up(0, 770), down(60, 760)]
        level = LoadLevel(curve((0, 4, 770), (56, 60, 760)), BASE)
        self.assertEqual(pair_steps(steps, level=level), [])
        self.assertFalse(steps[0].used or steps[1].used)

    def test_a_load_under_others_is_paired_as_before(self):
        # a long load with others starting and stopping over it: never under its power
        loads = ((0, 100, 900), (10, 20, 2000), (30, 35, 880), (50, 90, 400))
        steps = [up(0, 900), up(10, 2000), down(20, 2000), up(30, 880), down(35, 880), down(100, 900)]
        plain = spans(pair_steps([Step(s.ts, s.delta, s.before, s.after) for s in steps]))
        self.assertEqual(spans(pair_steps(steps, level=LoadLevel(curve(*loads), BASE))), plain)
        self.assertEqual(plain, [(0.0, 100.0), (10.0, 20.0), (30.0, 35.0)])

    def test_another_load_can_hide_the_absence(self):
        # the limit: 2 kW running where the load was off holds the curve up
        steps = [up(0, 770), down(60, 760)]
        level = LoadLevel(curve((0, 4, 770), (3, 58, 2000), (56, 60, 760)), BASE)
        self.assertEqual(spans(pair_steps(steps, level=level)), [(0.0, 60.0)])


class DayTests(unittest.TestCase):
    def test_a_short_use_is_not_stretched_to_a_later_down(self):
        house = House(
            base_w=BASE,
            noise_w=8.0,
            loads=[
                # on with a step, fading out over twenty minutes: an up left open
                Shaped(T - 45 * MIN, [(0, 745), (5 * MIN, 745), (25 * MIN, 0)]),
                # the use: 790 W on, 750 W when it stops four minutes later
                Shaped(T + 40.0, [(0, 790), (200.0, 750)]),
                Steady(T + 5 * MIN, T + 17 * MIN, 2000),
                Steady(T + 18 * MIN, T + 115 * MIN, 1100),
                # coming on slowly, off with a step of the size of the use
                Shaped(T + 40 * MIN, [(0, 0), (17 * MIN, 770), (21 * MIN, 770)]),
            ],
        )
        hist = house.histories(DAY0, DAY0 + 24 * HOUR)
        report = analyze(hist, AnalysisConfig(grid_entity="sensor.grid_power"), DAY0, DAY0 + 24 * HOUR)
        uses = [
            (round((a["start"] - T) / MIN), round((a["end"] - T) / MIN))
            for a in report["activations"]
            if 600 <= a["power_w"] <= 900
        ]
        self.assertEqual(uses, [(1, 4)])
        self.assertIn((5, 17), [
            (round((a["start"] - T) / MIN), round((a["end"] - T) / MIN)) for a in report["activations"]
        ])  # fmt: skip


if __name__ == "__main__":
    unittest.main()
