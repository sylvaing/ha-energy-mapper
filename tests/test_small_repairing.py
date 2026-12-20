"""The small pairs are paired again (#231): an off-step that went to an
older on-step of its size, the pair refused by the level or by the load,
finds its own on-step among the steps left; two unrelated steps still make
nothing. Synthetic days only (no real data)."""

from __future__ import annotations

import functools
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core import report as rp  # noqa: E402
from synth import DAY0, HOUR, Compressor, Shaped, Steady, cold_day  # noqa: E402

GRID = "sensor.grid_power"
DAY = 24 * HOUR
HOUR_OF = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
AT = DAY0 + 21 * HOUR  # where the short use starts


def short_use() -> Shaped:
    """Two minutes: 112 W at the on-step, 100 W at the off-step."""
    return Shaped(AT, [(0, 112), (60, 112), (100, 100), (120, 100)])


def open_step(before_s: float, held_s: float = 180.0, fade_s: float = 1200.0) -> Shaped:
    """An on-step of 100 W ``before_s`` before the short use, whose
    off-step is never seen (the load fades out): closer in size to the
    short use's off-step than its own on-step is."""
    return Shaped(AT - before_s, [(0, 100), (held_s, 100), (held_s + fade_s, 0)])


def lone_off_step() -> Shaped:
    """An off-step of 100 W where the short use would stop, whose on-step
    is never seen (the load builds up)."""
    return Shaped(AT + 120 - 1380, [(0, 0.001), (1200, 100), (1380, 100)])


def small_uses(loads, passes: int | None = None, cold: bool = True) -> list[dict]:
    """The small uses of a day with ``loads``; ``passes``: how many times
    the small pairing may pair (1: as before #231)."""
    cfg = AnalysisConfig(grid_entity=GRID, adaptive_threshold=True, cold_appliances=cold)
    hist = cold_day(loads, seed=11)
    pairing = rp.other_small_pairs
    if passes is not None:
        pairing = functools.partial(pairing, passes=passes)
    with mock.patch.object(rp, "other_small_pairs", pairing):
        return analyze(hist, cfg, DAY0, DAY0 + DAY, local_hour=HOUR_OF)["small_uses"]


class RefusedByTheLevelTest(unittest.TestCase):
    """The case of #231: the on-step of five hours before is the closest in
    size, and the pair of five hours fails the level test."""

    LOADS = staticmethod(lambda: [open_step(5 * HOUR), short_use()])

    def assert_the_short_use(self, uses: list[dict]) -> None:
        (use,) = uses
        self.assertAlmostEqual(use["start"], AT, delta=30)
        self.assertAlmostEqual(use["end"], AT + 120, delta=30)
        self.assertAlmostEqual(use["on_w"], 112, delta=8)  # its own on-step, not the older one
        self.assertAlmostEqual(use["off_w"], 100, delta=8)
        self.assertNotIn("long", use)

    def test_the_use_is_lost_with_a_single_pass(self):
        self.assertEqual(small_uses(self.LOADS(), passes=1), [])

    def test_the_use_is_found_once_its_steps_are_paired_again(self):
        self.assert_the_short_use(small_uses(self.LOADS()))

    def test_it_is_the_use_found_without_the_older_step(self):
        self.assertEqual(small_uses(self.LOADS()), small_uses([short_use()]))
        self.assertEqual(small_uses([short_use()]), small_uses([short_use()], passes=1))

    def test_the_older_step_alone_makes_nothing(self):
        self.assertEqual(small_uses([open_step(5 * HOUR)]), [])

    def test_without_the_cold_appliances(self):
        self.assert_the_short_use(small_uses(self.LOADS(), cold=False))
        self.assertEqual(small_uses(self.LOADS(), passes=1, cold=False), [])

    def test_beside_a_cold_appliance(self):
        fridge = Compressor(DAY0 - 3 * HOUR, DAY0 + DAY, 100, 90, 540, 2040, seed=1)
        self.assert_the_short_use(small_uses([fridge, *self.LOADS()]))

    def test_a_long_small_use_of_the_day_is_the_same(self):
        tv = Steady(DAY0 + 10 * HOUR, DAY0 + 12 * HOUR, 100.0)
        long, short = small_uses([tv, *self.LOADS()])
        self.assertTrue(long["long"])
        self.assert_the_short_use([short])
        self.assertEqual(small_uses([tv, *self.LOADS()], passes=1), [long])


class RefusedByTheLoadTest(unittest.TestCase):
    """The older on-step is 25 minutes before: the pair is shorter than a
    long small use, and the validation drops it (the curve is back at the
    base in between)."""

    LOADS = staticmethod(lambda: [open_step(1500, held_s=300, fade_s=300), short_use()])

    def test_the_use_is_lost_with_a_single_pass(self):
        self.assertEqual(small_uses(self.LOADS(), passes=1), [])

    def test_the_use_is_found_once_its_steps_are_paired_again(self):
        (use,) = small_uses(self.LOADS())
        self.assertAlmostEqual(use["start"], AT, delta=30)
        self.assertAlmostEqual(use["end"], AT + 120, delta=30)
        self.assertAlmostEqual(use["on_w"], 112, delta=8)


class UnrelatedStepsTest(unittest.TestCase):
    def test_two_unrelated_steps_make_nothing_in_any_pass(self):
        """An on-step and an off-step five hours apart, each alone: the pair
        is refused, and neither step has another partner."""
        loads = [open_step(5 * HOUR), lone_off_step()]
        self.assertEqual(small_uses(loads, passes=1), [])
        self.assertEqual(small_uses(loads), [])

    def test_a_refused_off_step_takes_no_older_on_step(self):
        """Two on-steps without their off-steps, five hours and three hours
        before a lone off-step: dropped with the closer one, the off-step
        is not given the other."""
        loads = [open_step(5 * HOUR), open_step(3 * HOUR), lone_off_step()]
        self.assertEqual(small_uses(loads), [])


if __name__ == "__main__":
    unittest.main()
