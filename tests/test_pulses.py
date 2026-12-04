"""Tests of the pulse trains (#134): the irregular pulses of a heating
element are one cycling use.

An oven holds its temperature with pulses of its full power, on for some
seconds to a minute and off for as long, with no regular period; a meter
reporting every few seconds catches most of them halfway. The step engine
made a dozen uses of any power of a bake. Synthetic households only."""

from __future__ import annotations

import pathlib
import random
import sys
import unittest
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.pulses import PULSES, PulseConfig, cleaned, find_trains, floor, unresolved  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, Cycling, Steady  # noqa: E402
from synth_cycles import make_day  # noqa: E402

GRID = "sensor.grid_power"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
MIN = 60.0
BAKE = DAY0 + 18 * HOUR


@dataclass
class Pulsed:
    """A heating element holding a temperature: ``heat_s`` at full power,
    then pulses of random lengths (``on``, ``off``: ranges in seconds)."""

    start: float
    duration: float
    power: float = 3300.0
    heat_s: float = 180.0
    on: tuple[float, float] = (8.0, 40.0)
    off: tuple[float, float] = (10.0, 60.0)
    seed: int = 7
    periods: list[tuple[float, float]] = field(default_factory=list)

    def __post_init__(self):
        rnd = random.Random(self.seed)
        t = self.start
        if self.heat_s:
            self.periods.append((t, t + self.heat_s))
            t += self.heat_s + rnd.uniform(*self.off)
        while t < self.start + self.duration:
            on = rnd.uniform(*self.on)
            self.periods.append((t, t + on))
            t += on + rnd.uniform(*self.off)

    @property
    def end(self) -> float:
        return self.periods[-1][1]

    def power_at(self, t: float) -> float:
        return self.power if any(a <= t < b for a, b in self.periods) else 0.0

    def energy_kwh(self) -> float:
        return self.power * sum(b - a for a, b in self.periods) / 3.6e6


def metered(loads, start, end, dt=5.0, base=300.0, noise=10.0, seed=3):
    """The readings of a meter that reports the mean power since its last
    reading, every ``dt``: a pulse that starts or stops between two readings
    is caught halfway."""
    rnd = random.Random(seed)
    out = []
    t = start
    while t < end:
        mean = sum(sum(x.power_at(t - s - 0.5) for x in loads) for s in range(int(dt))) / int(dt)
        out.append((t, base + mean + rnd.gauss(0, noise)))
        t += dt
    return out


def history(points):
    return {GRID: [(t, f"{w:.1f}") for t, w in points]}


def run(points, **options):
    cfg = AnalysisConfig(grid_entity=GRID, **options)
    return analyze(history(points), cfg, DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)


def day(loads, **kwargs):
    return metered(loads, DAY0 - 3 * HOUR, DAY0 + 24 * HOUR, **kwargs)


def kwh(a: dict) -> float:
    return a["power_w"] * a["duty"] * (a["end"] - a["start"]) / 3.6e6


def trains_of(report: dict) -> list[dict]:
    return [a for a in report["activations"] if a.get("pulses")]


def same(a: dict, b: dict) -> bool:
    drop = ("generated_at", "quality")
    return {k: v for k, v in a.items() if k not in drop} == {k: v for k, v in b.items() if k not in drop}


# ---------------------------------------------------------------------------
class FloorTests(unittest.TestCase):
    def test_short_pulses_are_taken_off_and_long_levels_kept(self):
        ts = [float(t) for t in range(0, 3600, 5)]
        xs = [300.0] * len(ts)
        for i, t in enumerate(ts):
            if 600 <= t < 630 or 700 <= t < 760:  # two pulses
                xs[i] += 3000
            if 1200 <= t < 2400:  # a load on for 20 minutes
                xs[i] += 800
            if 1500 <= t < 1520:  # a pulse on top of it
                xs[i] += 3000
        base = floor(ts, xs, 300.0)
        for t, b in zip(ts, base, strict=True):
            self.assertEqual(b, 1100.0 if 1200 <= t < 2400 else 300.0, t)

    def test_never_above_the_curve(self):
        rnd = random.Random(1)
        ts = [5.0 * i for i in range(500)]
        xs = [rnd.uniform(0, 4000) for _ in ts]
        self.assertTrue(all(b <= x for b, x in zip(floor(ts, xs, 300.0), xs, strict=True)))


class TrainTests(unittest.TestCase):
    """:func:`find_trains` on the readings of a synthetic meter."""

    def test_a_bake_is_one_train(self):
        oven = Pulsed(BAKE, 50 * MIN)
        points = metered([oven], BAKE - HOUR, BAKE + 2 * HOUR)
        (train,) = find_trains(points, 300.0)
        self.assertAlmostEqual(train.power_w, 3300, delta=100)
        self.assertAlmostEqual(train.start, oven.start, delta=10)
        self.assertAlmostEqual(train.end, oven.end, delta=10)
        self.assertAlmostEqual(train.energy_kwh, oven.energy_kwh(), delta=0.05 * oven.energy_kwh())
        self.assertEqual(len(train.pulses), len(oven.periods))

    def test_slower_meter(self):
        for dt in (10.0, 15.0):
            with self.subTest(dt=dt):
                oven = Pulsed(BAKE, 50 * MIN)
                points = metered([oven], BAKE - HOUR, BAKE + 2 * HOUR, dt=dt)
                trains = find_trains(points, 300.0)
                energy = sum(t.energy_kwh for t in trains)
                self.assertAlmostEqual(energy, oven.energy_kwh(), delta=0.08 * oven.energy_kwh())
                self.assertTrue(all(abs(t.power_w - 3300) < 200 for t in trains))

    def test_pulses_all_caught_halfway(self):
        # no heating up and pulses of 6 to 9 s on a 5 s meter: no reading
        # holds the power for three readings
        oven = Pulsed(BAKE, 40 * MIN, heat_s=0, on=(6.0, 9.0), off=(20.0, 50.0))
        points = metered([oven], BAKE - HOUR, BAKE + 2 * HOUR)
        (train,) = find_trains(points, 300.0)
        self.assertFalse(train.levels)
        self.assertGreater(train.power_w, 0.8 * 3300)
        self.assertLessEqual(train.power_w, 3400)
        self.assertAlmostEqual(train.energy_kwh, oven.energy_kwh(), delta=0.1 * oven.energy_kwh())

    def test_a_long_heating_up_is_its_first_pulse(self):
        oven = Pulsed(BAKE, 40 * MIN, heat_s=9 * MIN)
        points = metered([oven], BAKE - HOUR, BAKE + 2 * HOUR)
        (train,) = find_trains(points, 300.0)
        self.assertAlmostEqual(train.start, oven.start, delta=10)
        self.assertAlmostEqual(train.heating_s, 9 * MIN, delta=15)
        self.assertAlmostEqual(train.energy_kwh, oven.energy_kwh(), delta=0.05 * oven.energy_kwh())
        # ... and is taken off the curve with the pulses
        left = cleaned([w for _, w in points], [train])
        self.assertLess(max(left), 300 + 300)

    def test_a_load_of_that_power_on_for_an_hour_is_not_a_heating_up(self):
        oven = Pulsed(BAKE, 30 * MIN, heat_s=0)
        heater = Steady(BAKE - 62 * MIN, BAKE - 1 * MIN, 3200)
        points = metered([oven, heater], BAKE - 2 * HOUR, BAKE + 2 * HOUR)
        (train,) = find_trains(points, 300.0)
        self.assertEqual(train.heating_s, 0.0)
        self.assertAlmostEqual(train.start, oven.start, delta=10)

    def test_few_pulses_are_not_a_train(self):
        kettles = [Steady(BAKE + i * 100, BAKE + i * 100 + 40, 2000) for i in range(PULSES.min_pulses - 1)]
        self.assertEqual(find_trains(metered(kettles, BAKE - HOUR, BAKE + HOUR), 300.0), [])

    def test_pulses_far_apart_are_not_a_train(self):
        # a thermostat every 4 minutes (#87): the bursts' business
        heater = Cycling(BAKE, BAKE + 2 * HOUR, 1000, 40, 200)
        self.assertEqual(find_trains(metered([heater], BAKE - HOUR, BAKE + 3 * HOUR), 300.0), [])

    def test_a_small_load_is_not_a_train(self):
        small = Pulsed(BAKE, 40 * MIN, power=450.0)
        self.assertEqual(find_trains(metered([small], BAKE - HOUR, BAKE + 2 * HOUR), 300.0), [])

    def test_a_pause_makes_two_trains(self):
        first = Pulsed(BAKE, 20 * MIN)
        second = Pulsed(first.end + 6 * MIN, 20 * MIN, heat_s=0, seed=9)
        points = metered([first, second], BAKE - HOUR, BAKE + 2 * HOUR)
        a, b = find_trains(points, 300.0)
        self.assertAlmostEqual(a.end, first.end, delta=10)
        self.assertAlmostEqual(b.start, second.start, delta=10)
        self.assertAlmostEqual(a.power_w, b.power_w, delta=1)  # read on the plateaus of both

    def test_another_appliance_between_two_pulses_stays_in_the_curve(self):
        oven = Pulsed(BAKE, 50 * MIN)
        # a 2 kW kettle for 2 minutes, in the longest pause of the oven
        gap = max(zip(oven.periods, oven.periods[1:], strict=False), key=lambda p: p[1][0] - p[0][1])
        kettle = Steady(gap[0][1] + 3, gap[0][1] + 123, 2000)
        points = metered([oven, kettle], BAKE - HOUR, BAKE + 2 * HOUR)
        trains = find_trains(points, 300.0)
        self.assertTrue(all(abs(t.power_w - 3300) < 100 for t in trains))
        left = dict(zip([t for t, _ in points], cleaned([w for _, w in points], trains), strict=True))
        during = [w for t, w in left.items() if kettle.start + 10 <= t < kettle.end - 10]
        self.assertGreater(min(during), 300 + 1900)
        energy = sum(t.energy_kwh for t in trains)
        self.assertLess(energy, oven.energy_kwh() * 1.05)

    def test_a_long_load_under_the_pulses_stays_in_the_curve(self):
        oven = Pulsed(BAKE, 50 * MIN)
        pump = Steady(BAKE + 15 * MIN, BAKE + 75 * MIN, 900)  # starts under the bake, ends after it
        points = metered([oven, pump], BAKE - HOUR, BAKE + 2 * HOUR)
        trains = find_trains(points, 300.0)
        self.assertAlmostEqual(
            sum(t.energy_kwh for t in trains), oven.energy_kwh(), delta=0.06 * oven.energy_kwh()
        )
        left = cleaned([w for _, w in points], trains)
        for (t, _), w in zip(points, left, strict=True):
            if pump.start + 10 <= t < pump.end - 10:
                self.assertAlmostEqual(w, 1200, delta=150, msg=t)
            elif t < pump.start - 10 or t > pump.end + 10:
                self.assertAlmostEqual(w, 300, delta=150, msg=t)

    def test_explained_changes_are_not_pulses(self):
        oven = Pulsed(BAKE, 30 * MIN, heat_s=0)
        points = metered([oven], BAKE - HOUR, BAKE + 2 * HOUR)
        blocked = [(a + b) / 2 for a, b in oven.periods]
        self.assertEqual(find_trains(points, 300.0, blocked=blocked), [])

    def test_too_few_readings(self):
        self.assertEqual(find_trains([(0.0, 300.0), (5.0, 3000.0)], 300.0), [])

    def test_the_use_of_a_train(self):
        oven = Pulsed(BAKE, 50 * MIN)
        (train,) = find_trains(metered([oven], BAKE - HOUR, BAKE + 2 * HOUR), 300.0)
        use = train.activation()
        self.assertTrue(use.cycling and use.pulses)
        self.assertEqual(use.cycles, len(train.pulses))
        self.assertAlmostEqual(use.energy_kwh, train.energy_kwh, delta=0.01)
        # its energy is where its pulses are
        heat = use.overlap_energy_wh(oven.start, oven.start + 180)
        self.assertAlmostEqual(heat, 3300 * 180 / 3600, delta=30)
        whole = use.overlap_energy_wh(use.start - 60, use.end + 60)
        self.assertAlmostEqual(whole / 1000, train.energy_kwh, delta=0.01)
        a, b = oven.periods[5][1] + 3, oven.periods[6][0] - 3  # between two pulses
        self.assertEqual(use.power_at((a + b) / 2), 0.0)


class ResolvedTests(unittest.TestCase):
    """:func:`unresolved`: what the step engine already has stays as it is."""

    def setUp(self):
        self.oven = Pulsed(BAKE, 30 * MIN, heat_s=0, on=(30.0, 40.0), off=(30.0, 60.0))
        (self.train,) = find_trains(metered([self.oven], BAKE - HOUR, BAKE + 2 * HOUR), 300.0)

    def pair(self, a, b, power=3300.0):
        steps = [Step(a, power, 300, 300 + power), Step(b, -power, 300 + power, 300)]
        return Activation(start=a, end=b, power_w=power, steps=steps)

    def test_nothing_made_of_it(self):
        self.assertEqual(unresolved([self.train], []), [self.train])
        # uses of other powers, or across pulses, do not resolve it
        mess = [self.pair(a, b + 200, 900.0) for a, b in self.oven.periods]
        mess += [self.pair(self.oven.periods[0][0], self.oven.periods[4][1])]
        self.assertEqual(unresolved([self.train], mess, margin_s=20), [self.train])

    def test_each_pulse_paired(self):
        uses = [self.pair(a, b) for a, b in self.oven.periods]
        self.assertEqual(unresolved([self.train], uses, margin_s=20), [])
        self.assertEqual(unresolved([self.train], uses[::3], margin_s=20), [self.train])

    def test_a_cycling_session_of_its_power(self):
        steps = []
        for a, b in self.oven.periods:
            steps += [Step(a, 3300, 300, 3600), Step(b, -3300, 3600, 300)]
        session = Activation(
            start=self.oven.start, end=self.oven.end, power_w=3300, cycling=True, duty=0.4, steps=steps
        )
        self.assertEqual(unresolved([self.train], [session]), [])

    def test_inside_a_recognised_cycle(self):
        cycle = Activation(start=BAKE - 10 * MIN, end=BAKE + HOUR, power_w=700)
        cycle.multiphase = True
        self.assertEqual(unresolved([self.train], [cycle]), [])


# ---------------------------------------------------------------------------
class NightTests(unittest.TestCase):
    """The daily analysis of synthetic households, with the option."""

    def test_off_by_default(self):
        self.assertFalse(AnalysisConfig(grid_entity=GRID).pulse_trains)
        self.assertEqual(AnalysisConfig(grid_entity=GRID).pulses, PulseConfig())
        r = run(day([Pulsed(BAKE, 50 * MIN)]))
        self.assertEqual(trains_of(r), [])
        self.assertFalse(any("pulses" in a for a in r["activations"]))

    def test_a_bake_is_one_use_of_the_oven_power(self):
        oven = Pulsed(BAKE, 50 * MIN)
        points = day([oven])
        before = run(points)
        r = run(points, pulse_trains=True)
        during = lambda rep: [  # noqa: E731
            a for a in rep["activations"] if a["start"] < oven.end and a["end"] > oven.start
        ]
        # without the option: many uses, none of the oven's power and energy
        self.assertGreater(len(during(before)), 5)
        self.assertFalse(
            any(abs(kwh(a) - oven.energy_kwh()) < 0.2 * oven.energy_kwh() for a in during(before))
        )
        (use,) = during(r)
        self.assertTrue(use["cycling"] and use["pulses"])
        self.assertAlmostEqual(use["power_w"], 3300, delta=100)
        self.assertAlmostEqual(use["start"], oven.start, delta=10)
        self.assertAlmostEqual(use["end"], oven.end, delta=10)
        self.assertAlmostEqual(kwh(use), oven.energy_kwh(), delta=0.05 * oven.energy_kwh())
        (sig,) = r["signatures"]
        self.assertEqual((sig["id"], sig["kind"], sig["count"]), ("cyc-3300w", "cycling", 1))
        self.assertAlmostEqual(sig["energy_kwh"], oven.energy_kwh(), delta=0.05 * oven.energy_kwh())
        self.assertAlmostEqual(
            r["energy_kwh"]["signatures"]["cyc-3300w"], oven.energy_kwh(), delta=0.06 * oven.energy_kwh()
        )
        # the bake is no candidate cycle any more: it is a use
        self.assertEqual(r["cycles"], [])

    def test_the_hours_after_the_day_read_the_same_curve(self):
        """With the hours after the day (#131), the cycles read the curve
        without the trains too: a bake is still no candidate cycle."""
        from nilm_core.report import split_histories

        end = DAY0 + 24 * HOUR
        oven = Pulsed(BAKE, 50 * MIN)
        late = Pulsed(end - 70 * MIN, 50 * MIN, seed=5)
        points = metered([oven, late], DAY0 - 3 * HOUR, end + 4 * HOUR)
        cfg = AnalysisConfig(grid_entity=GRID, pulse_trains=True)
        alone = analyze(history([p for p in points if p[0] <= end]), cfg, DAY0, end, local_hour=UTC_HOUR)
        upto, ahead = split_histories(history(points), end)
        r = analyze(upto, cfg, DAY0, end, local_hour=UTC_HOUR, ahead=ahead)
        self.assertEqual(len(trains_of(r)), 2)
        self.assertEqual(r["cycles"], [])
        self.assertTrue(same(r, alone))

    def test_bakes_of_several_days_are_one_registry_signature(self):
        from nilm_core.registry import update

        summaries = {}
        for i, seed in enumerate((7, 8, 9)):
            r = run(day([Pulsed(BAKE + i * 600, 40 * MIN, seed=seed)], seed=seed), pulse_trains=True)
            summaries[f"2027-01-{i + 1:02d}"] = {k: v for k, v in r.items() if k != "curve"}
        registry = update(None, summaries, DAY0 + 3 * 24 * HOUR, local_hour=UTC_HOUR)
        # one of the bakes was a session of the step engine (left as it is): same signature
        (sig,) = [s for s in registry["signatures"] if s["kind"] == "cycling"]
        self.assertEqual(sig["count"], 3)
        self.assertAlmostEqual(sig["power_w"], 3300, delta=100)

    def test_other_appliances_around_a_bake(self):
        oven = Pulsed(BAKE, 50 * MIN)
        loads = [
            oven,
            Steady(BAKE + 15 * MIN, BAKE + 75 * MIN, 900),  # a pump under the bake and after it
            Cycling(BAKE + 80 * MIN, BAKE + 100 * MIN, 1400, 45, 25),  # a hob after it
            Steady(DAY0 + 7 * HOUR, DAY0 + 7 * HOUR + 180, 2000),  # a kettle in the morning
            Steady(DAY0 + 9 * HOUR, DAY0 + 11 * HOUR, 1200),
        ]
        points = day(loads)
        before = run(points)
        r = run(points, pulse_trains=True)
        by = {}
        for a in r["activations"]:
            by.setdefault(a["signature"], []).append(a)
        self.assertEqual(sorted(by), ["cyc-1400w", "cyc-3300w", "long-1200w", "long-900w", "short-2000w"])
        (bake,) = by["cyc-3300w"]
        self.assertAlmostEqual(kwh(bake), oven.energy_kwh(), delta=0.06 * oven.energy_kwh())
        (pump,) = by["long-900w"]
        self.assertAlmostEqual(pump["start"], BAKE + 15 * MIN, delta=15)
        self.assertAlmostEqual(pump["end"], BAKE + 75 * MIN, delta=15)
        # away from the bake nothing moved
        away = lambda rep: [  # noqa: E731
            {k: v for k, v in a.items() if k != "signature"}
            for a in rep["activations"]
            if a["end"] < oven.start - 60 or a["start"] > oven.end + 60
        ]
        self.assertEqual(away(r), away(before))
        self.assertEqual(len(away(r)), 3)

    def test_a_pair_away_from_the_train_keeps_its_steps(self):
        # a load of the size of what the bake leaves, on all evening: its
        # off-step is not taken by an on-step left in the bake
        oven = Pulsed(BAKE, 40 * MIN)
        loads = [
            oven,
            Steady(BAKE - 2 * HOUR, BAKE - HOUR, 700),
            Steady(BAKE + 2 * HOUR, BAKE + 3 * HOUR, 700),
        ]
        points = day(loads)
        before = [
            a for a in run(points)["activations"] if a["signature"] == "medium-700w" or a["power_w"] < 800
        ]
        after = run(points, pulse_trains=True)["activations"]
        steady = [a for a in after if not a["cycling"]]
        self.assertEqual(len(steady), 2)
        for a in steady:
            self.assertIn(
                (a["start"], a["end"], a["power_w"]), [(b["start"], b["end"], b["power_w"]) for b in before]
            )


class UnchangedTests(unittest.TestCase):
    """With the option on, what the step engine already recognises stays
    exactly as it is."""

    def assert_same(self, points, **options):
        off = run(points, **options)
        on = run(points, pulse_trains=True, **options)
        self.assertEqual(trains_of(on), [])
        self.assertTrue(same(off, on))
        return off

    def test_thermostat_bursts(self):
        # a 1 kW heater: 40 s every 4 minutes for 2 hours (#87)
        r = self.assert_same(day([Cycling(DAY0 + 6 * HOUR, DAY0 + 8 * HOUR, 1000, 40, 200)]))
        (a,) = r["activations"]
        self.assertEqual(len(a["blocks"]), 30)

    def test_radiator_bursting_every_80_s(self):
        # blocks of bursts 80 s apart: the step engine pairs each burst
        loads = [
            Cycling(DAY0 + 6 * HOUR + i * 600, DAY0 + 6 * HOUR + i * 600 + 400, 1000, 40, 40)
            for i in range(8)
        ]
        self.assert_same(day(loads))

    def test_hob_session(self):
        r = self.assert_same(day([Cycling(DAY0 + 19 * HOUR, DAY0 + 19.5 * HOUR, 1400, 45, 25)]))
        self.assertEqual([s["id"] for s in r["signatures"]], ["cyc-1400w"])

    def test_kettles_and_a_microwave(self):
        t = DAY0 + 12 * HOUR
        uses = [Steady(t + s, t + s + d, 1200) for s, d in ((0, 90), (150, 60), (260, 120), (430, 45))]
        uses += [Steady(t + s, t + s + d, 1200) for s, d in ((520, 90), (660, 60), (780, 50))]
        uses += [Steady(DAY0 + 7 * HOUR, DAY0 + 7 * HOUR + 180, 2000)]
        r = self.assert_same(day(uses))
        self.assertIn("short-2000w", [a["signature"] for a in r["activations"]])

    def test_cold_appliances(self):
        fridge = Cycling(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR, 90, 300, 1100)
        points = day([fridge], noise=4.0)
        r = self.assert_same(points, adaptive_threshold=True, cold_appliances=True)
        self.assertEqual(len(r["cold"]), 1)

    def test_multi_phase_cycle_days(self):
        # dishwashers, washing machines, tumble dryers (a heater cycling on
        # its thermostat), kettles, ovens, hobs: all of it resolved by steps
        for index in range(8):
            with self.subTest(index=index):
                house, day0, cycles = make_day(index)
                hist = house.histories(day0 - 3 * HOUR, day0 + 24 * HOUR, dt=10)
                reports = [
                    analyze(
                        hist,
                        AnalysisConfig(grid_entity=GRID, pulse_trains=option),
                        day0,
                        day0 + 24 * HOUR,
                        local_hour=UTC_HOUR,
                    )
                    for option in (False, True)
                ]
                self.assertTrue(same(*reports))
                self.assertTrue(cycles and reports[1]["cycles"])


# ---------------------------------------------------------------------------
class OptionTest(unittest.TestCase):
    """From the add-on options and the settings to the analysis."""

    def test_validation(self):
        from settings import DEFAULTS, SettingsError, validate

        self.assertIs(DEFAULTS["pulse_trains"], False)
        self.assertEqual(validate({"pulse_trains": True}), {"pulse_trains": True})
        for bad in (1, "true"):
            with self.subTest(value=bad), self.assertRaises(SettingsError):
                validate({"pulse_trains": bad})

    def test_from_the_options_to_the_analysis(self):
        import tempfile

        from service import derive_options
        from test_addon import FakeHA, make_analyzer

        self.assertNotIn("pulse_trains", derive_options({}))
        self.assertTrue(derive_options({"pulse_trains": True})["pulse_trains"])
        for options, expected in (({}, False), ({"pulse_trains": True}, True)):
            with tempfile.TemporaryDirectory() as tmp:
                analyzer, _ = make_analyzer(tmp, FakeHA(0), options)
                self.assertIs(analyzer.prepare().derived.config.pulse_trains, expected)

    def test_benchmark_option(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
        import argparse

        import benchmark

        args = argparse.Namespace(
            grid=GRID, grid_export=None, pv=None, submeter=[], estimated=[], switch=[], scale=[],
            threshold=300.0, night_threshold=None, adaptive=False, cold=False,
        )  # fmt: skip
        self.assertFalse(benchmark.build_config(args).pulse_trains)
        args.pulses = True
        self.assertTrue(benchmark.build_config(args).pulse_trains)


if __name__ == "__main__":
    unittest.main()
