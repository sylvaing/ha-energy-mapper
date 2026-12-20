"""Overlapping uses (#107): checked together by the load, and the peak
breakdown capped like the curve. Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import Activation, validate_activations  # noqa: E402
from nilm_core.report import _peaks  # noqa: E402
from nilm_core.signal import Sample  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, House, Steady  # noqa: E402

MIN = 60.0
T = DAY0 + 10 * HOUR


def points(load):
    """The residual load every 10 s from 09:00 to 12:00."""
    return [(t, load(t)) for t in (DAY0 + 9 * HOUR + i * 10.0 for i in range(3 * 360))]


def use(a, b, power):
    on = Step(T + a * MIN, power, 300, 300 + power)
    off = Step(T + b * MIN, -power, 300 + power, 300)
    on.used = off.used = True
    return Activation(start=on.ts, end=off.ts, power_w=power, steps=[on, off])


class JointValidationTests(unittest.TestCase):
    def test_one_appliance_paired_into_overlapping_uses(self):
        # one 2 kW appliance from 10:00 to 10:30, paired into three uses
        def load(t):
            return 300 + (2000 if T <= t < T + 30 * MIN else 0)

        acts = [use(0, 20, 2000), use(5, 30, 2000), use(10, 25, 2000)]
        kept = validate_activations(acts, points(load), base_w=300)
        # each passes on its own; together only one: the shortest
        self.assertEqual(len(validate_activations([acts[0]], points(load), 300)), 1)
        self.assertEqual([(a.start, a.end) for a in kept], [(T + 10 * MIN, T + 25 * MIN)])
        # the steps of the dropped ones are free again
        self.assertFalse(acts[0].steps[0].used or acts[1].steps[1].used)
        self.assertTrue(acts[2].steps[0].used)

    def test_two_appliances_at_once_are_kept(self):
        def load(t):
            return (
                300
                + (2000 if T <= t < T + 30 * MIN else 0)
                + (1500 if T + 10 * MIN <= t < T + 40 * MIN else 0)
            )

        acts = [use(0, 30, 2000), use(10, 40, 1500)]
        self.assertEqual(validate_activations(acts, points(load), base_w=300), acts)

    def test_uses_of_different_powers_are_not_one_appliance_twice(self):
        # a 2 kW and a 1 kW use the load does not carry together: not the
        # same appliance, so this check says nothing ...
        def load(t):
            return 300 + (2000 if T <= t < T + 30 * MIN else 0)

        acts = [use(0, 30, 2000), use(10, 20, 1000)]
        self.assertEqual(validate_activations(acts, points(load), base_w=300, mutual_share=None), acts)
        # ... and the pairs judged together drop the one nothing is left for (#226)
        self.assertEqual(validate_activations(acts, points(load), base_w=300), acts[:1])

    def test_the_better_supported_use_wins(self):
        # a real 2 kW use (10:00-10:30) and a phantom 1.9 kW pairing spanning
        # it and the base after (10:00-10:50, passes alone): the real one stays
        def load(t):
            return (
                300
                + (2000 if T <= t < T + 30 * MIN else 0)
                + (1900 if T + 30 * MIN <= t < T + 45 * MIN else 0)
            )

        real, phantom = use(0, 30, 2000), use(0, 50, 1900)
        self.assertEqual(validate_activations([phantom], points(load), base_w=300), [phantom])
        self.assertEqual(validate_activations([phantom, real], points(load), base_w=300), [real])

    def test_the_input_order_is_kept(self):
        def load(t):
            return (
                300
                + (2000 if T <= t < T + 10 * MIN else 0)
                + (800 if T + 20 * MIN <= t < T + 50 * MIN else 0)
            )

        acts = [use(0, 10, 2000), use(20, 50, 800)]
        self.assertEqual(validate_activations(acts, points(load), base_w=300), acts)


class PeakCapTests(unittest.TestCase):
    def test_parts_never_explain_more_than_the_house(self):
        ts = T + 12 * MIN
        sample = Sample(ts=ts, grid=4300, pv=0, battery=0, submetered=100, house=4300, residual=4200)
        acts = [use(0, 20, 2000), use(5, 30, 2000), use(10, 25, 2000)]
        for i, a in enumerate(acts):
            a.signature = f"short-2000w-{i}"
        peaks = _peaks([sample], AnalysisConfig(grid_entity="g"), [], acts, T, T + HOUR, 1000)
        (peak,) = peaks
        self.assertEqual(peak["unexplained_w"], 0)
        uses = [p for p in peak["parts"] if p["kind"] == "signature"]
        self.assertEqual(sum(p["power_w"] for p in uses), 4200)  # the house less the sub-meter
        self.assertTrue(all(p["scaled_from_w"] == 2000 for p in uses))
        self.assertEqual(peak["parts"][0], {"kind": "submetered", "name": "submetered", "power_w": 100})

    def test_parts_that_fit_are_unchanged(self):
        sample = Sample(ts=T + MIN, grid=2500, pv=0, battery=0, submetered=0, house=2500, residual=2500)
        peaks = _peaks([sample], AnalysisConfig(grid_entity="g"), [], [use(0, 20, 2000)], T, T + HOUR, 1000)
        part = peaks[0]["parts"][0]
        self.assertEqual(part["power_w"], 2000)
        self.assertNotIn("scaled_from_w", part)
        self.assertEqual(peaks[0]["unexplained_w"], 500)


class DayTests(unittest.TestCase):
    def test_no_peak_explains_more_than_the_house(self):
        loads = [
            Steady(DAY0 + h * HOUR, DAY0 + h * HOUR + 40 * MIN, p)
            for h, p in ((7, 2000), (12, 1500), (19, 3000))
        ]
        loads += [Steady(DAY0 + 19 * HOUR + 10 * MIN, DAY0 + 19 * HOUR + 25 * MIN, 2000)]
        hist = House(loads=loads).histories(DAY0, DAY0 + 24 * HOUR)
        r = analyze(hist, AnalysisConfig(grid_entity="sensor.grid_power"), DAY0, DAY0 + 24 * HOUR)
        self.assertTrue(r["peaks"])
        self.assertTrue(all(p["unexplained_w"] >= 0 for p in r["peaks"]))
        for p in r["peaks"]:
            self.assertLessEqual(sum(x["power_w"] for x in p["parts"]), p["house_w"] + 1)


if __name__ == "__main__":
    unittest.main()
