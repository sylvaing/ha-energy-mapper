"""The pairs judged together (#226): a wrong pair under a load that is
itself a pair, several wrong pairs over the same hours that the curve
holds one at a time, and a relay whose on-period has a step at one end
only. What must not be lost for it: a long load that is there (a pump),
the short uses on top of another one.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import (  # noqa: E402
    MUTUAL_SHARE,
    LoadLevel,
    pair_steps,
    paired_uses,
    validate_activations,
)
from nilm_core.known import KnownLoad  # noqa: E402
from nilm_core.report import drawn_by_relays  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady  # noqa: E402

MIN = 60.0
T = DAY0 + 12 * HOUR
BASE = 300.0


def curve(*loads, start=-60, end=300, dips=0):
    """The load every 10 s from ``start`` to ``end`` (minutes around T):
    the base and the ``(from, to, W)`` loads, in minutes. ``dips``: one
    reading in ``dips`` is 1500 W lower (a cloud the solar meter reports
    late)."""

    def at(t):
        return BASE + sum(w for a, b, w in loads if T + a * MIN <= t < T + b * MIN)

    times = [T + start * MIN + i * 10.0 for i in range(int((end - start) * 6))]
    return [(t, at(t) - (1500 if dips and i % dips == 0 else 0)) for i, t in enumerate(times)]


def up(minute, w):
    return Step(T + minute * MIN, w, BASE, BASE + w)


def down(minute, w):
    return Step(T + minute * MIN, -w, BASE + w, BASE)


def spans(acts):
    return sorted((round((a.start - T) / MIN, 1), round((a.end - T) / MIN, 1)) for a in acts)


def pairs(*uses):
    """The pairs ``(from, to, W)`` (minutes), as the pairing made them."""
    steps = sorted((s for a, b, w in uses for s in (up(a, w), down(b, w))), key=lambda s: s.ts)
    acts = []
    for a, b, _ in uses:
        on = next(s for s in steps if s.delta > 0 and s.ts == T + a * MIN and not s.used)
        off = next(s for s in steps if s.delta < 0 and s.ts == T + b * MIN and not s.used)
        on.used = off.used = True
        acts += pair_steps([_free(on), _free(off)])
    return acts


def _free(step):
    step.used = False
    return step


class UnderALoadThatIsAPairTests(unittest.TestCase):
    # a water heater nobody declared, found as a pair of 1800 W from 0 to
    # 100; a hob comes on at 40 (1000 W), is gone at 50 in a step nothing
    # saw, and another load's off-step of that size comes at 96
    HEATER = (0, 100, 1800)
    HOUSE = (HEATER, (40, 50, 1000), (95, 96, 1000))

    def test_each_one_alone_passes(self):
        acts = pairs(self.HEATER, (40, 96, 1000))
        kept = validate_activations(acts, curve(*self.HOUSE), BASE, mutual_share=None)
        self.assertEqual(spans(kept), [(0.0, 100.0), (40.0, 96.0)])

    def test_together_the_pair_under_the_heater_is_dropped(self):
        acts = pairs(self.HEATER, (40, 96, 1000))
        kept = validate_activations(acts, curve(*self.HOUSE), BASE)
        # the heater holds in most of its readings whatever the other pair
        # takes (the median); nothing is left for the other one
        self.assertEqual(spans(kept), [(0.0, 100.0)])
        wrong = next(a for a in acts if a.power_w == 1000)
        self.assertEqual([s.used for s in wrong.steps], [False, False])

    def test_a_use_that_is_there_under_the_heater_is_kept(self):
        acts = pairs(self.HEATER, (40, 96, 1000))
        kept = validate_activations(acts, curve(self.HEATER, (40, 96, 1000)), BASE)
        self.assertEqual(spans(kept), [(0.0, 100.0), (40.0, 96.0)])

    def test_the_longer_wrong_pair_does_not_take_the_heater_with_it(self):
        """A wrong pair as long as the heater's run: both are under the
        share once the other is taken out, both are held whole alone, and
        the wrong pair has the least left."""
        acts = pairs(self.HEATER, (2, 98, 1000))
        house = (self.HEATER, (2, 3, 1000), (97, 98, 1000))
        self.assertEqual(spans(validate_activations(acts, curve(*house), BASE)), [(0.0, 100.0)])

    def test_through_the_pairing_passes_the_steps_find_their_own(self):
        """The hob's on-step had gone to an off-step an hour later; freed,
        it takes the off-step ten minutes after it."""
        house = (self.HEATER, (40, 50, 1000), (95, 96, 1050))
        points = curve(*house)
        steps = [up(0, 1800), up(40, 1000), down(50, 930), down(96, 1010), down(100, 1800)]
        level = LoadLevel(points, BASE)
        self.assertEqual(spans(paired_uses(steps, points, BASE, level)), [(0.0, 100.0), (40.0, 50.0)])


class SeveralOverTheSameHoursTests(unittest.TestCase):
    # under a water heater on its relay (2000 W, taken out), the curve holds
    # 500 W for two hours; four pairs of 350 to 700 W were made over them
    # from the steps of a lunch at both ends
    def heater(self, ts):
        return 2000.0 if T - 30 * MIN <= ts < T + 180 * MIN else 0.0

    HOUSE = ((-30, 180, 2000), (0, 125, 500))
    WRONG = ((0, 120, 400), (1, 121, 350), (2, 122, 700), (3, 123, 550))

    def test_each_one_passes_alone(self):
        points = curve(*self.HOUSE)
        for use in self.WRONG[:2] + self.WRONG[3:]:
            self.assertEqual(len(validate_activations(pairs(use), points, BASE, taken=self.heater)), 1, use)

    def test_together_the_curve_holds_one(self):
        acts = pairs(*self.WRONG)
        kept = validate_activations(acts, curve(*self.HOUSE), BASE, taken=self.heater)
        self.assertEqual(len(kept), 1)
        # what is left of the curve is no longer under zero
        self.assertLessEqual(kept[0].power_w, 500 / MUTUAL_SHARE)
        self.assertEqual(sum(s.used for a in acts for s in a.steps), 2)

    def test_without_the_heater_taken_out_nothing_says_so(self):
        acts = pairs(*self.WRONG)
        self.assertEqual(len(validate_activations(acts, curve(*self.HOUSE), BASE)), 4)

    def test_the_pair_the_curve_holds_half_of_goes_first(self):
        """700 W where the curve holds 500 W: dropped before the pairs it
        holds whole, whatever their support net of the others."""
        acts = pairs((0, 120, 450), (2, 122, 700))
        kept = validate_activations(acts, curve(*self.HOUSE), BASE, taken=self.heater)
        self.assertEqual(spans(kept), [(0.0, 120.0)])


class WhatMustStayTests(unittest.TestCase):
    PUMP = (-40, 200, 900)

    def test_a_pump_keeps_its_run_under_wrong_pairs(self):
        """Four hours of a pump; two pairs of unrelated steps over it, which
        it carries. Judged together the pump is short too (900 - 750 W
        left): the two pairs go first, they have the least left."""
        acts = pairs(self.PUMP, (0, 150, 400), (5, 160, 350))
        kept = validate_activations(acts, curve(self.PUMP), BASE)
        self.assertEqual(spans(kept), [(-40.0, 200.0)])

    def test_a_pump_under_the_clouds_and_a_heater(self):
        def heater(ts):
            return 2000.0 if T - 30 * MIN <= ts < T + 180 * MIN else 0.0

        acts = pairs(self.PUMP, (0, 150, 400))
        points = curve(self.PUMP, (-30, 180, 2000), dips=6)
        self.assertEqual(spans(validate_activations(acts, points, BASE, taken=heater)), [(-40.0, 200.0)])

    def test_two_loads_at_once_are_kept(self):
        acts = pairs(self.PUMP, (0, 150, 400), (20, 30, 2000))
        points = curve(self.PUMP, (0, 150, 400), (20, 30, 2000))
        self.assertEqual(len(validate_activations(acts, points, BASE)), 3)

    def test_a_use_accused_by_a_wrong_pair_is_taken_back(self):
        """A lamp of 300 W for an hour under a heater found as a pair, and
        a wrong pair of 1200 W over the same hour, which the heater
        carries. All three are short together, and the lamp has the least
        left: it goes first, then the wrong pair; the heater holds, and
        the lamp, which nothing accuses any more, is back."""
        heater, lamp = (-10, 70, 1800), (0, 60, 300)
        acts = pairs(heater, lamp, (5, 55, 1200))
        kept = validate_activations(acts, curve(heater, lamp), BASE)
        self.assertEqual(spans(kept), [(-10.0, 70.0), (0.0, 60.0)])
        self.assertEqual([s.used for a in acts for s in a.steps], [True, True, True, True, False, False])

    def test_a_pair_too_short_to_judge_is_kept(self):
        acts = pairs((0, 60, 1000), (10, 10.3, 1500))
        self.assertEqual(len(validate_activations(acts, curve((0, 60, 1000)), BASE)), 2)

    def test_not_judged_together_when_asked(self):
        acts = pairs((0, 100, 1800), (40, 96, 1000))
        points = curve((0, 100, 1800))
        self.assertEqual(len(validate_activations(acts, points, BASE, mutual_share=None)), 2)
        self.assertEqual(len(validate_activations(acts, points, BASE)), 1)


class RelayWithOneStepTests(unittest.TestCase):
    A, B = T - 30 * MIN, T + 180 * MIN

    def load(self):
        return KnownLoad("Heater", "switch.heater", 2000.0, intervals=[(self.A, self.B)])

    def explained(self, ts, delta):
        step = Step(ts, delta, 0.0, 0.0)
        step.explained_by = "Heater"
        return step

    def test_followed_from_its_step_while_the_curve_holds_it(self):
        """The relay closes in the same reading as another load stops: no
        on-step. Its off-step is there, and the curve holds the heater all
        the way back."""
        level = LoadLevel(curve((-30, 180, 2000)), BASE)
        steps = [self.explained(self.B, -2000)]
        self.assertIsNone(drawn_by_relays([self.load()], steps))  # as before, without the curve
        drawn = drawn_by_relays([self.load()], steps, level=level)
        self.assertEqual(drawn(T), 2000.0)
        self.assertEqual(drawn(self.A + 1), 2000.0)
        self.assertEqual(drawn(self.B + 1), 0.0)

    def test_up_to_where_the_thermostat_cut(self):
        """An on-step, and no step when the relay opens: the heater cut at
        90, and what runs after that is not on top of it."""
        level = LoadLevel(curve((-30, 90, 2000), (120, 170, 1800)), BASE)
        drawn = drawn_by_relays([self.load()], [self.explained(self.A, 2000)], level=level)
        self.assertEqual(drawn(T + 60 * MIN), 2000.0)
        self.assertEqual(drawn(T + 91 * MIN), 0.0)
        self.assertEqual(drawn(T + 150 * MIN), 0.0)  # an oven later under the closed relay

    def test_no_step_at_all_says_nothing(self):
        level = LoadLevel(curve((-30, 180, 2000)), BASE)
        self.assertIsNone(drawn_by_relays([self.load()], [], level=level))

    def test_two_steps_are_not_cut_short(self):
        """Between two steps of its own the load is taken as before, the
        readings that do not hold it left out one by one."""
        level = LoadLevel(curve((-30, 60, 2000), (70, 180, 2000)), BASE)
        steps = [self.explained(self.A, 2000), self.explained(self.B, -2000)]
        drawn = drawn_by_relays([self.load()], steps, level=level)
        self.assertEqual(drawn(T + 65 * MIN), 2000.0)

    def test_the_wrong_pairs_under_it_are_dropped(self):
        points = curve((-30, 180, 2000), (0, 1, 500), (119, 120, 500))
        level = LoadLevel(points, BASE)
        known, steps = [self.load()], [self.explained(self.B, -2000)]
        acts = pair_steps([up(0, 500), down(120, 500)])
        self.assertEqual(
            len(validate_activations(acts, points, BASE, taken=drawn_by_relays(known, steps))), 1
        )
        acts = pair_steps([up(0, 500), down(120, 500)])
        taken = drawn_by_relays(known, steps, level=level)
        self.assertEqual(validate_activations(acts, points, BASE, taken=taken), [])


class WholeDayTests(unittest.TestCase):
    """A water heater nobody declared, on from 12:00 to 13:40; a hob comes
    on at 12:40 and fades out within ten minutes (no off-step), and a load
    that builds up from 13:25 stops at 13:31."""

    GRID = "sensor.grid_power"

    def test_no_use_from_the_hob_to_the_other_load(self):
        noon = DAY0 + 12 * HOUR
        loads = [
            Steady(noon, noon + 6000, 1800),
            Shaped(noon + 2400, [(0, 1000), (300, 1000), (600, 0)]),
            Shaped(noon + 5100, [(0, 0), (300, 1000), (360, 1000)]),
        ]
        hist = House(base_w=BASE, loads=loads, noise_w=5.0).histories(DAY0, DAY0 + 24 * HOUR, grid=self.GRID)
        report = analyze(hist, AnalysisConfig(grid_entity=self.GRID), DAY0, DAY0 + 24 * HOUR)
        uses = [
            (round((a["start"] - noon) / MIN), round((a["end"] - noon) / MIN)) for a in report["activations"]
        ]
        self.assertEqual(uses, [(0, 100)])


class HeldTests(unittest.TestCase):
    def test_forward_and_back(self):
        level = LoadLevel(curve((0, 60, 1000), (80, 120, 1000)), BASE)
        a, b = T, T + 120 * MIN
        self.assertEqual(level.held(a, b, 800.0), (a, T + 60 * MIN))
        self.assertEqual(level.held(a, b, 800.0, forward=False), (T + 80 * MIN, b))
        self.assertEqual(level.held(a, T + 50 * MIN, 800.0), (a, T + 50 * MIN))


if __name__ == "__main__":
    unittest.main()
