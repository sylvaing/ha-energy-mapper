"""Tests of the changeovers (#150): a load that stops seconds before
another starts gives two steps, not their sum.

A dishwasher ends a 1.5 kW heating and, six seconds later, switches a
2.2 kW element on for three minutes: a meter reporting every 15 s shows one
low reading between the two levels, the detector one rise of 0.7 kW, and
neither the heating nor the burst pairs. Synthetic households only."""

from __future__ import annotations

import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core import report as report_module  # noqa: E402
from nilm_core.changeover import split_changeovers  # noqa: E402
from nilm_core.steps import MERGE_S, WINDOW_S, adapted_windows, detect_steps, meter_interval  # noqa: E402
from synth import DAY0, HOUR, Cycling, Steady  # noqa: E402
from synth_cycles import make_day  # noqa: E402

GRID = "sensor.grid_power"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
MIN = 60.0
DT = 15.0
# the heating stops 2 s before a reading and the burst starts 6 s later:
# that reading is the only one of the dip
HEAT_ON = DAY0 + 22 * HOUR + 17 * MIN
HEAT_OFF = DAY0 + 22 * HOUR + 38 * MIN - 2
BURST_ON = HEAT_OFF + 6
BURST_OFF = BURST_ON + 170


def heating(power=1500.0, burst=2200.0):
    return [Steady(HEAT_ON, HEAT_OFF, power), Steady(BURST_ON, BURST_OFF, burst)]


def readings(loads, start=DAY0 - 3 * HOUR, end=DAY0 + 24 * HOUR, dt=DT, base=250.0, noise=10.0, seed=5):
    """The instant power every ``dt``, as a meter reads it."""
    rnd = random.Random(seed)
    out = []
    t = start
    while t < end:
        out.append((t, base + sum(x.power_at(t) for x in loads) + rnd.gauss(0, noise)))
        t += dt
    return out


def silent(points, start, end):
    """A meter that reports nothing from ``start`` to ``end``."""
    return [p for p in points if not start <= p[0] < end]


def steps_of(points, threshold=300.0):
    """``(the detector's steps, the same with the changeovers split)``."""
    window_s, merge_s = adapted_windows(meter_interval([t for t, _ in points]), WINDOW_S, MERGE_S)
    found = detect_steps(points, threshold=threshold)
    return found, split_changeovers(list(found), points, threshold, window_s, merge_s)


def sizes(steps, start, end):
    return [round(s.delta, -2) for s in steps if start <= s.ts <= end]


def run(points, **options):
    cfg = AnalysisConfig(grid_entity=GRID, **options)
    history = {GRID: [(t, f"{w:.1f}") for t, w in points]}
    return analyze(history, cfg, DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)


def uses(report, start=HEAT_ON - MIN, end=BURST_OFF + MIN):
    return sorted(
        (round(a["power_w"], -2), round((a["end"] - a["start"]) / MIN))
        for a in report["activations"]
        if start <= a["start"] <= end
    )


class SplitTests(unittest.TestCase):
    def test_the_detector_sees_the_net_change(self):
        found, split = steps_of(readings(heating()))
        around = (HEAT_OFF - MIN, BURST_ON + MIN)
        self.assertEqual(sizes(found, *around), [700])
        self.assertEqual(sizes(split, *around), [-1500, 2200])
        off, on = (s for s in split if around[0] <= s.ts <= around[1])
        self.assertLess(off.ts, on.ts)
        self.assertAlmostEqual(off.ts, HEAT_OFF + 2)
        self.assertAlmostEqual(on.ts, HEAT_OFF + 2 + DT)
        # nothing else moved
        rest = lambda steps: [(s.ts, s.delta) for s in steps if not around[0] <= s.ts <= around[1]]  # noqa: E731
        self.assertEqual(rest(found), rest(split))

    def test_a_smaller_load_takes_over(self):
        found, split = steps_of(readings(heating(power=2200.0, burst=1500.0)))
        around = (HEAT_OFF - MIN, BURST_ON + MIN)
        self.assertEqual(sizes(found, *around), [-700])
        self.assertEqual(sizes(split, *around), [-2200, 1500])

    def test_a_meter_silent_after_the_changeover(self):
        # a meter that reports on change says nothing while the burst is steady
        points = silent(readings(heating()), BURST_ON + DT, BURST_OFF)
        _, split = steps_of(points)
        self.assertEqual(sizes(split, HEAT_OFF - MIN, BURST_ON + MIN), [-1500, 2200])

    def test_the_same_load_off_and_on_again(self):
        # the level after is the level before: nothing to split
        loads = [Steady(HEAT_ON, HEAT_OFF, 1500.0), Steady(BURST_ON, BURST_OFF, 1500.0)]
        found, split = steps_of(readings(loads))
        self.assertEqual(found, split)
        self.assertEqual(sizes(split, HEAT_OFF - MIN, BURST_ON + MIN), [])

    def test_a_low_reading_that_stops_nothing(self):
        # a 700 W load starts over a 1.5 kW load running since the day before,
        # and the meter reads 250 W once: no load of 1.5 kW started, none stops
        long = Steady(DAY0 - 12 * HOUR, DAY0 + 30 * HOUR, 1500.0)
        points = readings([long, Steady(BURST_ON, BURST_OFF, 700.0)])
        i = next(i for i, p in enumerate(points) if p[0] >= HEAT_OFF)
        points[i] = (points[i][0], 250.0)
        found, split = steps_of(points)
        self.assertEqual(sizes(found, HEAT_OFF - MIN, BURST_ON + MIN), [700])
        self.assertEqual(found, split)

    def test_a_dip_the_detector_tells_apart(self):
        # a minute between the two loads: two steps already
        loads = [Steady(HEAT_ON, HEAT_OFF, 1500.0), Steady(HEAT_OFF + 60, HEAT_OFF + 240, 2200.0)]
        found, split = steps_of(readings(loads))
        self.assertEqual(found, split)
        self.assertEqual(sizes(split, HEAT_OFF - MIN, HEAT_OFF + 2 * MIN), [-1500, 2200])

    def test_loads_that_are_not_steady_are_left_alone(self):
        # a hob modulating, a thermostat's bursts, an oven's pulses with short
        # pauses, a kettle over a water heater: the steps are the detector's
        evening = DAY0 + 19 * HOUR
        cases = {
            "hob": [Cycling(evening, evening + 30 * MIN, 1400.0, 24.0, 6.0)],
            "hob, two zones": [
                Cycling(evening, evening + 30 * MIN, 1400.0, 24.0, 6.0),
                Cycling(evening + 5 * MIN, evening + 25 * MIN, 2000.0, 12.0, 18.0),
            ],
            "radiator": [Cycling(evening, evening + 3 * HOUR, 930.0, 40.0, 200.0)],
            "oven": [
                Steady(evening, evening + 10 * MIN, 2800.0),
                Cycling(evening + 10 * MIN, evening + HOUR, 2800.0, 35.0, 10.0),
            ],
            "kettle": [
                Steady(evening, evening + 2 * HOUR, 2000.0),
                Steady(evening + HOUR, evening + HOUR + 150, 2200.0),
            ],
        }
        for name, loads in cases.items():
            for dt in (2.0, 5.0, 15.0):
                with self.subTest(name, dt=dt):
                    found, split = steps_of(
                        readings(loads, start=DAY0 + 18 * HOUR, end=DAY0 + 23 * HOUR, dt=dt)
                    )
                    self.assertEqual(found, split)

    def test_busy_days_are_unchanged(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                house, day0, _cycles = make_day(seed)
                histories = house.histories(day0 - 3 * HOUR, day0 + 24 * HOUR)
                points = [(t, float(v)) for t, v in histories[GRID]]
                found, split = steps_of(points)
                self.assertEqual(found, split)


class AnalysisTests(unittest.TestCase):
    """The nightly analysis of a day whose heating ends in a changeover."""

    def test_the_heating_and_the_burst_are_two_uses(self):
        self.assertEqual(uses(run(readings(heating()))), [(1500, 21), (2200, 3)])

    def test_without_the_split_neither_is_a_use(self):
        original = report_module.split_changeovers
        report_module.split_changeovers = lambda steps, *_: steps
        try:
            found = uses(run(readings(heating())))
        finally:
            report_module.split_changeovers = original
        self.assertNotIn((1500, 21), found)
        self.assertNotIn((2200, 3), found)

    def test_the_burst_ends_in_a_silence_of_the_meter(self):
        # the changeover gives the burst its on-step, the level held through
        # the silence its off-step (#149)
        points = silent(readings(heating()), BURST_ON + DT, BURST_OFF)
        self.assertEqual(uses(run(points)), [(1500, 21), (2200, 3)])

    def test_under_a_load_running_for_hours(self):
        long = Steady(DAY0 + 20 * HOUR, DAY0 + 23.5 * HOUR, 600.0)
        report = run(readings([long, *heating()]))
        self.assertEqual(uses(report), [(1500, 21), (2200, 3)])

    def test_the_cycle_is_a_candidate(self):
        # a dishwasher: its pump all along, the heating that ends in the
        # changeover, a wash, a second heating, a rinse
        start, end = HEAT_ON - 15 * MIN, BURST_OFF + 100 * MIN
        second = Steady(BURST_OFF + 60 * MIN, BURST_OFF + 75 * MIN, 1500.0)
        loads = [Steady(start, end, 90.0), *heating(), second]
        original = report_module.split_changeovers
        report_module.split_changeovers = lambda steps, *_: steps
        try:
            before = run(readings(loads))
        finally:
            report_module.split_changeovers = original
        after = run(readings(loads))
        heatings = lambda r: [  # noqa: E731
            p for c in r["cycles"] for p in c["phases"] if p["kind"] == "heat" and c["start"] < BURST_OFF
        ]
        self.assertLess(len(heatings(before)), 2)
        self.assertGreaterEqual(len(heatings(after)), 2)
        (cycle,) = [c for c in after["cycles"] if c["start"] < BURST_OFF < c["end"]]
        self.assertLess(abs(cycle["start"] - HEAT_ON), 20 * MIN)

    def test_a_day_without_a_changeover_is_unchanged(self):
        house, day0, _cycles = make_day(3)
        histories = house.histories(day0 - 3 * HOUR, day0 + 24 * HOUR)
        cfg = AnalysisConfig(grid_entity=GRID)
        analyse = lambda: analyze(histories, cfg, day0, day0 + 24 * HOUR, local_hour=UTC_HOUR)  # noqa: E731
        original = report_module.split_changeovers
        report_module.split_changeovers = lambda steps, *_: steps
        try:
            before = analyse()
        finally:
            report_module.split_changeovers = original
        after = analyse()
        drop = ("generated_at", "quality")
        self.assertEqual(
            {k: v for k, v in before.items() if k not in drop},
            {k: v for k, v in after.items() if k not in drop},
        )


if __name__ == "__main__":
    unittest.main()
