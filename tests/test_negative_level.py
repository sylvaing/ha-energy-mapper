"""The level under zero (#219): a house draws nothing under zero, so where
what is taken out of the curve exceeds it, the level is unknown and no use
is read across; and the main source of it, two unrelated steps paired under
a switched load that holds the curve up, is refused by the validation.

Synthetic data only."""

from __future__ import annotations

import dataclasses
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, SwitchedLoadConfig, analyze  # noqa: E402
from nilm_core import small as sm  # noqa: E402
from nilm_core.activations import (  # noqa: E402
    Activation,
    LoadLevel,
    pair_steps,
    paired_uses,
    validate_activations,
)
from nilm_core.known import KnownLoad  # noqa: E402
from nilm_core.report import drawn_by_relays  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady, switch_history  # noqa: E402

MIN = 60.0
T = DAY0 + 12 * HOUR
BASE = 300.0
HEATER = (-30, 180, 2000)  # a water heater on its relay, in minutes around T


def curve(*loads, start=-60, end=240, dips=0):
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
    return [(round((a.start - T) / MIN, 1), round((a.end - T) / MIN, 1)) for a in acts]


def heater(ts):
    a, b, w = HEATER
    return w if T + a * MIN <= ts < T + b * MIN else 0.0


# ---------------------------------------------------------------------------
# the source: a pair under a switched load
# ---------------------------------------------------------------------------
class UnderASwitchedLoadTests(unittest.TestCase):
    # a burst of 500 W at 0 whose off-step was not seen, another whose
    # on-step was not seen ends at 120: two steps of one size, two hours apart
    CROSSED = (HEATER, (0, 1, 500), (119, 120, 500))

    def test_alone_the_heater_carries_the_wrong_pair(self):
        acts = pair_steps([up(0, 500), down(120, 500)])
        self.assertEqual(spans(validate_activations(acts, curve(*self.CROSSED), BASE)), [(0.0, 120.0)])

    def test_the_heater_taken_out_it_is_dropped_and_its_steps_freed(self):
        steps = [up(0, 500), down(120, 500)]
        acts = pair_steps(steps)
        self.assertEqual(validate_activations(acts, curve(*self.CROSSED), BASE, taken=heater), [])
        self.assertEqual([s.used for s in steps], [False, False])

    def test_a_load_that_is_there_is_kept(self):
        acts = pair_steps([up(0, 500), down(120, 500)])
        points = curve(HEATER, (0, 120, 500))
        self.assertEqual(spans(validate_activations(acts, points, BASE, taken=heater)), [(0.0, 120.0)])

    def test_a_pump_under_the_clouds_is_kept(self):
        """One reading in six is 1500 W low while the heater runs: the low
        percentile of what the heater leaves is under the base, the median
        is the pump."""
        acts = pair_steps([up(-40, 900), down(200, 900)])
        points = curve(HEATER, (-40, 200, 900), dips=6)
        self.assertEqual(spans(validate_activations(acts, points, BASE, taken=heater)), [(-40.0, 200.0)])
        # ... and two unrelated steps under the same clouds are still dropped
        acts = pair_steps([up(0, 500), down(120, 500)])
        self.assertEqual(validate_activations(acts, curve(*self.CROSSED, dips=6), BASE, taken=heater), [])

    def test_readings_that_do_not_hold_the_load_say_nothing(self):
        """The relay is closed and the heater does not draw (its thermostat
        has cut): the 500 W above the base are the use's."""
        acts = pair_steps([up(0, 500), down(120, 500)])
        points = curve((0, 120, 500))
        self.assertEqual(spans(validate_activations(acts, points, BASE, taken=heater)), [(0.0, 120.0)])

    def test_a_short_overlap_is_not_judged(self):
        """Under the heater for 5 of its 120 minutes only (fewer than the
        share of low readings a use is judged on)."""
        acts = pair_steps([up(175, 500), down(295, 500)])
        points = curve(HEATER, (175, 176, 500), (176, 295, 500), end=320)
        self.assertEqual(len(validate_activations(acts, points, BASE, taken=heater)), 1)

    def test_a_dip_of_the_heater_is_not_the_start_of_a_use(self):
        """The heater drops out for half a minute at 10 and its way back up
        is closed by the off-step of an oven two hours later, closer in
        size than the oven's own on-step: with the heater taken out the
        pair is dropped, and the oven's two steps are paired again."""
        points = curve(HEATER, (10, 10.5, -2000), (150, 152, 1950))
        level = LoadLevel(points, BASE)

        def steps():
            return [down(10, 2000), up(10.5, 2000), up(150, 1900), down(152, 2000)]

        self.assertEqual(spans(paired_uses(steps(), points, BASE, level)), [(10.5, 152.0)])
        self.assertEqual(spans(paired_uses(steps(), points, BASE, level, taken=heater)), [(150.0, 152.0)])


class DrawnByRelaysTests(unittest.TestCase):
    def load(self, *intervals):
        return KnownLoad("Heater", "switch.heater", 2000.0, intervals=list(intervals))

    def explained(self, ts, delta):
        step = Step(ts, delta, 0.0, 0.0)
        step.explained_by = "Heater"
        return step

    def test_only_between_two_steps_of_its_own(self):
        a, b, c, d = T, T + 2 * HOUR, T + 4 * HOUR, T + 6 * HOUR
        steps = [self.explained(a + 5, 2000), self.explained(b - 5, -2000), self.explained(c + 5, 2000)]
        taken = drawn_by_relays([self.load((a, b), (c, d))], steps)
        self.assertEqual(taken(a + HOUR), 2000.0)
        # the second period has no step when the relay opens: the thermostat
        # cut somewhere in it, and what ran after that was not on top of it
        self.assertEqual(taken(c + HOUR), 0.0)
        self.assertEqual(taken(b + HOUR), 0.0)

    def test_none_without_such_a_period(self):
        self.assertIsNone(drawn_by_relays([], []))
        self.assertIsNone(drawn_by_relays([self.load((T, T + HOUR))], []))
        run = KnownLoad("Washer", "sensor.washer", 800.0, intervals=[(T, T + HOUR)], mode="run")
        self.assertIsNone(drawn_by_relays([run], [self.explained(T, 800), self.explained(T + HOUR, -800)]))


class WholeDayTests(unittest.TestCase):
    """A water heater on its relay from 12:00 to 15:00 that drops out for
    half a minute at 12:30; an oven that builds up to 2 kW (no on-step) and
    stops at 14:35."""

    GRID, SWITCH = "sensor.grid_power", "switch.heater"

    def report(self, declared: bool) -> dict:
        noon = DAY0 + 12 * HOUR
        loads = [
            Steady(noon, noon + 1800, 2000),
            Steady(noon + 1830, noon + 3 * HOUR, 2000),
            Shaped(noon + 2 * HOUR, [(0, 0), (1800, 2000), (2100, 2000)]),
        ]
        hist = House(base_w=BASE, loads=loads, noise_w=5.0).histories(DAY0, DAY0 + 24 * HOUR, grid=self.GRID)
        hist[self.SWITCH] = switch_history([(noon, noon + 3 * HOUR)])
        switched = [SwitchedLoadConfig(self.SWITCH, "Heater")] if declared else []
        cfg = AnalysisConfig(grid_entity=self.GRID, switched_loads=switched)
        return analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)

    def test_no_use_of_two_hours_from_the_dip_to_the_oven(self):
        long = [a for a in self.report(True)["activations"] if a["end"] - a["start"] > HOUR]
        self.assertEqual(long, [])


# ---------------------------------------------------------------------------
# the level
# ---------------------------------------------------------------------------
def flat(*loads, minutes=360):
    """One reading every 10 s for ``minutes`` from T: 300 W and the
    ``(from, to, W)`` loads, in minutes."""
    return curve(*loads, start=0, end=minutes)


def phantom(a, b, w):
    """What is taken out of the level: ``w`` from minute ``a`` to ``b``."""
    return lambda ts: w if T + a * MIN <= ts < T + b * MIN else 0.0


class NegativeLevelTests(unittest.TestCase):
    def test_minutes_clearly_under_zero_are_unknown(self):
        level = sm.Level(flat(), minus=phantom(60, 90, 600), over_w=50.0)
        self.assertEqual(level.under, list(range(60, 90)))
        self.assertEqual(level.known(T + 60 * MIN, T + 90 * MIN), [])
        self.assertEqual(len(level.known(T, T + 60 * MIN)), 60)
        self.assertIsNone(level.floor(T + 60 * MIN, T + 90 * MIN, 0.2, 5))
        # read as they are without the rule, and when nothing is clearly under zero
        self.assertEqual(
            sm.Level(flat(), minus=phantom(60, 90, 600)).floor(T + 60 * MIN, T + 90 * MIN, 0.2, 5), -300
        )
        self.assertEqual(sm.Level(flat(), minus=phantom(60, 90, 320), over_w=50.0).under, [])

    def test_the_minutes_under_zero_beside_them_too(self):
        """20 W under zero is within the noise of an empty residual; next to
        minutes 300 W under zero it is the same over-subtraction."""

        def minus(ts):
            return phantom(60, 90, 600)(ts) + phantom(90, 100, 320)(ts)

        level = sm.Level(flat(), minus=minus, over_w=50.0)
        self.assertEqual(level.under, list(range(60, 90)))
        self.assertEqual(level.known(T + 60 * MIN, T + 100 * MIN), [])
        self.assertEqual(len(level.known(T + 100 * MIN, T + 110 * MIN)), 10)

    def test_no_use_is_validated_on_a_floor_under_zero(self):
        """A load of 100 W has been on since before the curve starts and
        stops at 180; something else switches on at 60 and fades. The two
        steps are the same size, and the level after the on-step is where
        it was before it: not a use. With 600 W too many taken out of the
        40 minutes before the on-step, the floor there is 300 W under zero
        and anything is raised above it."""
        points = flat((0, 180, 100))
        on, off = T + 60 * MIN, T + 180 * MIN
        self.assertFalse(sm.pair_ok(sm.Level(points), on, off, 100))
        self.assertTrue(sm.pair_ok(sm.Level(points, minus=phantom(20, 58, 600)), on, off, 100))
        self.assertFalse(sm.pair_ok(sm.Level(points, minus=phantom(20, 58, 600), over_w=50.0), on, off, 100))

    def wrong_pair(self, a, b, w=600.0):
        """A use of the fixed thresholds from minute ``a`` to ``b`` that
        the curve does not hold: two steps that were not one load's."""
        steps = [Step(T + a * MIN, w, BASE, BASE + w), Step(T + b * MIN, -w, BASE + w, BASE)]
        return Activation(start=T + a * MIN, end=T + b * MIN, power_w=w, steps=steps)

    def test_a_short_hole_no_longer_cuts_a_use(self):
        """A use of 100 W from 60 to 180; a wrong pair of 600 W is taken out
        of ten of its minutes. Read as it is, the level falls back for ten
        minutes and the use is refused; unknown, they say nothing."""
        points = flat((60, 180, 100))
        on, off = T + 60 * MIN, T + 180 * MIN
        acts = [self.wrong_pair(100, 110)]
        self.assertTrue(sm.pair_ok(sm.level_of(points, acts), on, off, 100))
        read = dataclasses.replace(sm.SMALL, over_w=None)
        self.assertFalse(sm.pair_ok(sm.level_of(points, acts, cfg=read), on, off, 100))

    def test_no_use_across_a_long_stretch_under_zero(self):
        """Forty minutes under zero: what the house did then is not known,
        and two steps on either side, the level raised up to the stretch
        and from it, are not one use on the word of the minutes around."""
        points = flat((60, 90, 100), (130, 180, 100))
        on, off = T + 60 * MIN, T + 180 * MIN
        level = sm.level_of(points, [self.wrong_pair(90, 130)])
        self.assertTrue(level.crosses(on, off))
        self.assertFalse(level.crosses(on, T + 85 * MIN))
        self.assertFalse(sm.pair_ok(level, on, off, 100))
        self.assertIsNone(sm.find_stop(level, on, 100, True))
        # nor is it read around the stretch, as it is around a connected
        # appliance's cycle (#218): the same stretch hidden by such a load
        self.assertFalse(sm.pair_ok(level, on, off, 100, across=True))
        beside = sm.Level(points)
        beside.block(T + 90 * MIN, T + 130 * MIN)
        beside.mask(T + 90 * MIN, T + 130 * MIN)
        self.assertTrue(sm.pair_ok(beside, on, off, 100, across=True))
        # the same level, the stretch only unknown: the use would be made
        open_ = sm.Level(
            points, sm.masks_of([self.wrong_pair(90, 130)], (), 60.0), minus=phantom(90, 130, 600)
        )
        open_.mask(T + 90 * MIN, T + 130 * MIN)
        self.assertTrue(sm.pair_ok(open_, on, off, 100))


if __name__ == "__main__":
    unittest.main()
