"""Long small uses (#110): about 100 W for hours (a television) is found as
one use beside a cold appliance of the same power, by its level when a big
load hides one of its steps, never from two unrelated steps; those that
come back over the days become a signature of kind ``small``. Synthetic
days only (no real data)."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import io
import math
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import benchmark  # noqa: E402
from appliances import validate as validate_appliances  # noqa: E402
from nilm_core import AnalysisConfig, SwitchedLoadConfig, analyze  # noqa: E402
from nilm_core import small as sm  # noqa: E402
from nilm_core.hourly import hourly_breakdown  # noqa: E402
from nilm_core.registry import annotate_report, expected_signature, small_models  # noqa: E402
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.report import find_steps  # noqa: E402
from nilm_core.signal import build_samples, parse_numeric  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, Compressor, Cycling, Steady, cold_day  # noqa: E402

GRID = "sensor.grid_power"
DAY = 24 * HOUR
START, END = DAY0, DAY0 + DAY
HOUR_OF = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731


def config(cold=True, adaptive=True, **kwargs) -> AnalysisConfig:
    return AnalysisConfig(grid_entity=GRID, adaptive_threshold=adaptive, cold_appliances=cold, **kwargs)


def fridge(day0=DAY0) -> Compressor:
    """About 95 W (100 W at the start, 90 W at the end), 9 minutes every 43."""
    return Compressor(day0 - 3 * HOUR, day0 + DAY, 100, 90, 540, 2040, seed=1)


def tv(day0=DAY0, at=20.0, hours=2.0, power=100.0) -> Steady:
    return Steady(day0 + at * HOUR, day0 + (at + hours) * HOUR, power)


def report_of(loads, cfg=None, day0=DAY0, seed=11) -> dict:
    hist = cold_day(loads, day0=day0, seed=seed)
    return analyze(hist, cfg or config(), day0, day0 + DAY, local_hour=HOUR_OF)


def find_steps_of(loads, cfg=None, seed=11) -> list:
    hist = cold_day(loads, seed=seed)
    samples = build_samples(grid=parse_numeric(hist[GRID]), pv=None, submeters=[], estimated=[])
    return find_steps(samples, cfg or config())


def long_uses(report: dict) -> list[dict]:
    return [u for u in report["small_uses"] if u.get("long")]


def stable(report: dict) -> dict:
    out = dict(report)
    out.pop("generated_at")
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


class Ramp:
    """A load with one step only: it fades out after its on-step, or
    builds up to its off-step."""

    def __init__(self, start: float, end: float, power: float, fading: bool):
        self.start, self.end, self.power, self.fading = start, end, power, fading

    def power_at(self, t: float) -> float:
        if not self.start <= t < self.end:
            return 0.0
        share = (t - self.start) / (self.end - self.start)
        return self.power * (1 - share if self.fading else share)


# ---------------------------------------------------------------------------
# two steps: beside a cold appliance of the same power
# ---------------------------------------------------------------------------
class BesideAColdApplianceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.alone = report_of([fridge()])
        cls.report = report_of([fridge(), tv()])

    def test_the_use_is_found_whole(self):
        (use,) = long_uses(self.report)
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        self.assertEqual((use["how"], use["on"], use["off"]), ("detected", "detected", "detected"))

    def test_nothing_else_is_made_of_its_steps(self):
        """No fragment: the television's on-step with the fridge's off-step."""
        self.assertEqual(len(self.report["small_uses"]), 1)

    def test_the_cold_track_is_unchanged(self):
        self.assertEqual(len(self.report["cold"]), 1)
        self.assertEqual(self.report["cold"], self.alone["cold"])
        self.assertEqual(self.alone["small_uses"], [])

    def test_without_the_cold_appliances_it_is_found_too(self):
        """The fridge is then a string of small uses, and its steps around
        the television's are the same raised level seen twice: one use."""
        report = report_of([fridge(), tv()], config(cold=False))
        (use,) = long_uses(report)
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertGreater(len(report["small_uses"]), 20)  # the fridge's runs
        self.assertEqual(long_uses(report_of([fridge()], config(cold=False))), [])

    def test_a_one_off_is_only_listed(self):
        self.assertEqual(self.report["activations"], [])
        self.assertEqual([s for s in self.report["signatures"] if s["kind"] == "small"], [])


# ---------------------------------------------------------------------------
# one step hidden
# ---------------------------------------------------------------------------
class HiddenStepTest(unittest.TestCase):
    def test_an_on_step_hidden_by_a_big_load_is_found_by_the_level(self):
        """A 2 kW load starts with the television and stops ten minutes
        later: one step of 2.1 kW, no on-step of 100 W."""
        heater = Steady(DAY0 + 20 * HOUR, DAY0 + 20 * HOUR + 600, 2000)
        report = report_of([fridge(), tv(), heater])
        (use,) = long_uses(report)
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "level", "detected"))
        # the start is where the raised level is first seen: the end of the big load
        self.assertGreaterEqual(use["start"], DAY0 + 20 * HOUR)
        self.assertLessEqual(use["start"], DAY0 + 20 * HOUR + 600 + 180)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        self.assertEqual(len(report["cold"]), 1)

    def test_an_off_step_hidden_by_a_big_load(self):
        heater = Steady(DAY0 + 22 * HOUR - 600, DAY0 + 22 * HOUR, 2000)
        (use,) = long_uses(report_of([fridge(), tv(), heater]))
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "detected", "level"))
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertGreaterEqual(use["end"], DAY0 + 22 * HOUR - 600 - 180)
        self.assertLessEqual(use["end"], DAY0 + 22 * HOUR)

    def test_a_stop_in_unknown_minutes_is_not_kept(self):
        """The level is unknown for 40 minutes around the end (a cycling
        session): the use ended somewhere in there, which is not enough.
        Five unknown minutes still give an end by the level. With
        ``open_end`` the use is kept as far as it was seen, its end marked
        unknown."""
        points = [(DAY0 + 10 * k, 300.0 + (100.0 if 360 <= k < 1080 else 0.0)) for k in range(1440)]
        on, off = DAY0 + 3600, DAY0 + 10800
        wide = sm.Level(points, masks=[(off - 1200, off + 1200)])
        self.assertIsNone(sm.find_stop(wide, on, 100, True))
        narrow = sm.Level(points, masks=[(off - 240, off + 60)])
        stop, how = sm.find_stop(narrow, on, 100, True)
        self.assertEqual(how, "level")
        self.assertAlmostEqual(stop, off - 240, delta=90)
        opened = dataclasses.replace(sm.SMALL, open_end=True)
        stop, how = sm.find_stop(wide, on, 100, True, opened)
        self.assertEqual(how, "unknown")
        self.assertAlmostEqual(stop, off - 1200, delta=90)
        # seen for less than half an hour before the unknown minutes: nothing
        early = sm.Level(points, masks=[(on + 900, off + 1200)])
        self.assertIsNone(sm.find_stop(early, on, 100, True, opened))

    def test_an_on_step_lost_in_a_cooking_session(self):
        """A hob cycles for 40 minutes and the television starts in the
        middle of it: no on-step, and 40 minutes during which the level is
        not known. The off-step is seen two hours later. By default the use
        is not reported (its start is not known within a quarter of an
        hour); with ``open_end`` it is, from the end of the session, its
        start marked unknown. A session of 8 minutes hides nothing."""
        hob = Cycling(DAY0 + 19.6 * HOUR, DAY0 + 19.6 * HOUR + 2400, 1400, 30, 30)
        loads = [tv(), hob]
        self.assertEqual(long_uses(report_of(loads, config(cold=False))), [])
        opened = config(cold=False, small=dataclasses.replace(sm.SMALL, open_end=True))
        (use,) = long_uses(report_of(loads, opened))
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "unknown", "detected"))
        self.assertAlmostEqual(use["start"], hob.end, delta=180)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        short = Cycling(DAY0 + 20 * HOUR - 240, DAY0 + 20 * HOUR + 240, 1400, 30, 30)
        (use,) = long_uses(report_of([tv(), short], config(cold=False)))
        self.assertEqual((use["on"], use["off"]), ("level", "detected"))
        self.assertAlmostEqual(use["start"], short.end, delta=180)

    def test_a_level_that_does_not_come_back_is_not_kept(self):
        """An on-step, then the level drifts away instead of stepping back."""
        up = Steady(DAY0 + 14 * HOUR, DAY0 + 30 * HOUR, 100)
        self.assertEqual(long_uses(report_of([up], config(cold=False))), [])


# ---------------------------------------------------------------------------
# an end in two steps; loads taken out of the level; two loads of one power
# ---------------------------------------------------------------------------
class TwoStage:
    """An appliance that stops (or starts) in two stages ``gap_s`` apart:
    ``share`` of its power first."""

    def __init__(self, start: float, end: float, power: float, share=0.6, gap_s=30.0, at_start=False):
        self.start, self.end, self.power = start, end, power
        self.share, self.gap_s, self.at_start = share, gap_s, at_start

    def power_at(self, t: float) -> float:
        if self.at_start:
            if self.start <= t < self.start + self.gap_s:
                return self.share * self.power
            return self.power if self.start + self.gap_s <= t < self.end else 0.0
        if self.end <= t < self.end + self.gap_s:
            return (1 - self.share) * self.power
        return self.power if self.start <= t < self.end else 0.0


class Settling:
    """A heating element: it draws ``on_w`` when it starts and settles to
    ``off_w`` with the time constant ``tau_s``."""

    def __init__(self, start: float, end: float, on_w: float, off_w: float, tau_s: float = 1200.0):
        self.start, self.end, self.on_w, self.off_w, self.tau_s = start, end, on_w, off_w, tau_s

    def power_at(self, t: float) -> float:
        if not self.start <= t < self.end:
            return 0.0
        return self.off_w + (self.on_w - self.off_w) * math.exp(-(t - self.start) / self.tau_s)


class EdgesAndLoadsTest(unittest.TestCase):
    def test_an_off_in_two_steps_is_one_edge(self):
        """60 W then 40 W half a minute later: neither is the size of the
        100 W on-step, the two together are."""
        load = TwoStage(DAY0 + 20 * HOUR, DAY0 + 22 * HOUR, 100)
        steps = find_steps_of([fridge(), load])
        first, second = (s.delta for s in steps if abs(s.ts - load.end) < 90)
        self.assertAlmostEqual(first + second, -100, delta=15)
        self.assertFalse(sm.SMALL.same_size(100, -first) or sm.SMALL.same_size(100, -second))
        (use,) = long_uses(report_of([fridge(), load]))
        self.assertEqual((use["how"], use["on"], use["off"]), ("detected", "detected", "detected"))
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR + 30, delta=60)
        self.assertAlmostEqual(use["off_w"], 100, delta=10)
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        # without the merging no pair is made: only what one step and the level give
        alone = config(small=dataclasses.replace(sm.SMALL, merge_s=0))
        self.assertEqual({u["how"] for u in long_uses(report_of([fridge(), load], alone))}, {"completed"})

    def test_an_on_in_two_steps(self):
        load = TwoStage(DAY0 + 20 * HOUR, DAY0 + 22 * HOUR, 100, at_start=True)
        (use,) = long_uses(report_of([fridge(), load]))
        self.assertEqual(use["how"], "detected")
        self.assertAlmostEqual(use["on_w"], 100, delta=10)
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)

    def test_two_steps_far_apart_are_two_edges(self):
        edges = sm.edges_of(
            [
                Step(100.0, -60, 0, 0, low=True),
                Step(130.0, -40, 0, 0, low=True),
                Step(400.0, -50, 0, 0, low=True),
            ]
        )
        self.assertEqual(
            [[round(s.delta) for s in e.steps] for e in edges], [[-60], [-60, -40], [-40], [-50]]
        )
        self.assertEqual(edges[1].size, 100)

    def test_a_heating_load_that_settles_leaves_the_level_flat(self):
        """A 2 kW element starts at 2060 W and stops at 1940 W three hours
        later. The television starts an hour before it and stops half an
        hour before it does: taken out at one power, or along a straight
        line, the heater digs a hole under the use, which is cut short."""
        heater = Settling(DAY0 + 12 * HOUR, DAY0 + 15 * HOUR, 2060, 1940)
        loads = [tv(at=11.0, hours=3.5), heater]
        (use,) = long_uses(report_of(loads, config(cold=False)))
        self.assertAlmostEqual(use["start"], DAY0 + 11 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 14.5 * HOUR, delta=60)
        for other in ({"ramp": False}, {"settle_s": 0.0}):
            cfg = config(cold=False, small=dataclasses.replace(sm.SMALL, **other))
            (use,) = long_uses(report_of(loads, cfg))
            self.assertLess(use["end"], DAY0 + 12.5 * HOUR, other)

    def test_the_power_taken_out_goes_from_one_step_to_the_other(self):
        runs = sm._Runs([(0.0, 6000.0, 2060.0, 1940.0)], settle_s=1500.0)
        self.assertAlmostEqual(runs(0.0), 2060, delta=0.5)
        self.assertAlmostEqual(runs(5999.0), 1940, delta=0.5)
        self.assertLess(runs(1500.0), 2000)  # most of the way down after one time constant
        line = sm._Runs([(0.0, 6000.0, 2060.0, 1940.0)])
        self.assertAlmostEqual(line(3000.0), 2000, delta=0.5)
        self.assertEqual(line(6000.0), 0.0)

    def test_two_loads_of_the_same_power(self):
        """One runs from 19:00 to 21:00, the other from 20:00 to 22:00. At
        21:00 an off-step of their power arrives and the level stays
        raised: nothing ends there for the load that is still on. The level
        cannot tell which of the two went off: the uses reported are the
        long one and the hour both were on, the same energy."""
        report = report_of([tv(at=19.0), tv(at=20.0)], config(cold=False))
        uses = long_uses(report)
        spans = [(round((u["start"] - DAY0) / HOUR, 1), round((u["end"] - DAY0) / HOUR, 1)) for u in uses]
        self.assertEqual(spans, [(19.0, 22.0), (20.0, 21.0)])
        self.assertAlmostEqual(
            sum(u["power_w"] * (u["end"] - u["start"]) for u in uses) / 3.6e6, 0.4, delta=0.03
        )


# ---------------------------------------------------------------------------
# beside an appliance followed by its state (#115)
# ---------------------------------------------------------------------------
STATE = "sensor.dishwasher_state"


def dishwasher(at=8.0) -> tuple[list, tuple[float, float]]:
    """A cycle followed by its state for 3 h 30: two heatings of 2 kW, a
    70 W motor from the first to 20 minutes after the second (2 h 35 in
    all), then 50 minutes of drying that draw nothing. Its loads and the
    ``(start, end)`` of its state."""
    t0 = DAY0 + at * HOUR
    loads = [
        Steady(t0 + 300, t0 + 1500, 2000),
        Steady(t0 + 7200, t0 + 8400, 2000),
        Steady(t0 + 300, t0 + 9600, 70),
    ]
    return loads, (t0, t0 + 12600)


def beside_dishwasher(loads, cfg_small=None, at=8.0, **kwargs) -> dict:
    cycle, (a, b) = dishwasher(at)
    hist = cold_day([*cycle, *loads], seed=11)
    hist[STATE] = [(DAY0 - 3 * HOUR, "ready"), (a, "run"), (b, "ready")]
    cfg = config(cold=False, switched_loads=[SwitchedLoadConfig(STATE, "Dishwasher", ("run",))], **kwargs)
    if cfg_small is not None:
        cfg.small = cfg_small
    return analyze(hist, cfg, START, END, local_hour=HOUR_OF)


class BesideAStateFollowedLoadTest(unittest.TestCase):
    WHOLE_RUN = dataclasses.replace(sm.SMALL, idle_w=None)  # the rule of before #115

    def test_a_use_that_starts_minutes_after_the_run_is_found(self):
        """The state ends at 11:30 and the television starts at 11:33: the
        half hour before its on-step, where the floor is read, is the
        drying of the cycle. Unknown during the whole run, it left nothing
        to read."""
        (use,) = long_uses(beside_dishwasher([tv(at=11.55)]))
        self.assertAlmostEqual(use["start"], DAY0 + 11.55 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 13.55 * HOUR, delta=60)
        self.assertEqual(use["how"], "detected")
        self.assertEqual(long_uses(beside_dishwasher([tv(at=11.55)], self.WHOLE_RUN)), [])

    def test_a_use_that_starts_during_the_state_is_found_from_its_end(self):
        """The television starts at 11:00, in the drying, and stops at
        13:00. While the state lasts, what the house draws above the run's
        baseline is measured as the load's (its energy in the split): those
        minutes are not idle ones. Before #218 nothing was made of it. The
        level is raised from the end of the state to a clean off-step, and
        the house is back where it was before the load drew: the use began
        behind the load, and is reported as far as it was seen."""
        report = beside_dishwasher([tv(at=11.0)])
        (use,) = long_uses(report)
        self.assertAlmostEqual(use["start"], DAY0 + 11.5 * HOUR, delta=180)
        self.assertAlmostEqual(use["end"], DAY0 + 13 * HOUR, delta=60)
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "unknown", "detected"))
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        off = dataclasses.replace(sm.SMALL, hidden_end=False)
        self.assertEqual(long_uses(beside_dishwasher([tv(at=11.0)], off)), [])

    def test_a_use_is_not_made_mostly_of_what_the_load_hides(self):
        """From 07:00 to 12:00, with the whole cycle inside: the two steps
        are alike, but the level says nothing of the 2 h 35 the cycle
        draws, more than half of the use. Nothing is reported."""
        self.assertEqual(long_uses(beside_dishwasher([tv(at=7.0, hours=5.0)])), [])

    def test_a_use_that_starts_while_the_load_draws(self):
        """From 09:00 to 12:30: its on-step is among the cycle's. It is
        found from where the load stops hiding it, its start unknown."""
        (use,) = long_uses(beside_dishwasher([tv(at=9.0, hours=3.5)]))
        self.assertAlmostEqual(use["start"], DAY0 + 11.5 * HOUR, delta=180)
        self.assertAlmostEqual(use["end"], DAY0 + 12.5 * HOUR, delta=60)
        self.assertEqual((use["on"], use["off"]), ("unknown", "detected"))

    def test_the_load_itself_is_never_a_long_small_use(self):
        """Its 70 W motor runs for 2 h 35: that is the load's, measured by
        its state. Reported neither with the rule nor with the whole run
        unknown."""
        for rule in (None, self.WHOLE_RUN):
            report = beside_dishwasher([], rule)
            self.assertEqual(long_uses(report), [], rule)
            (load,) = report["known_loads"]
            self.assertEqual((load["mode"], load["runs"]), ("run", 1))
            self.assertGreater(load["power_w"], 200)

    def test_the_minutes_a_load_draws(self):
        profile = [
            (60.0 * k, 60.0 * (k + 1), w) for k, w in enumerate([0, 5, 80, 90, 20, 70, 0, 0, 2000, 10])
        ]
        self.assertEqual(sm.active_spans(profile, 30.0), [(120.0, 240.0), (300.0, 360.0), (480.0, 540.0)])
        self.assertEqual(sm.active_spans(profile, 100.0), [(480.0, 540.0)])
        # one reading out of several in a minute is not that minute
        noisy = [(10.0 * k, 10.0 * (k + 1), 200.0 if k == 3 else 4.0) for k in range(12)]
        self.assertEqual(sm.active_spans(noisy, 30.0), [])

    def test_without_such_a_load_nothing_changes(self):
        loads = [fridge(), tv(), Steady(DAY0 + 12 * HOUR, DAY0 + 12 * HOUR + 600, 2000)]
        new = report_of(loads)
        old = report_of(loads, config(small=self.WHOLE_RUN))
        self.assertEqual(stable(new), stable(old))


class AcrossABurstSeriesTest(unittest.TestCase):
    """A thermostat's bursts (900 W for some tens of seconds every few
    minutes, one cycling use, #87) hide the level only around each burst
    (#188): a long small use that crosses the series is found whole."""

    RHYTHMS = ((40, 600), (40, 300), (45, 240), (50, 180))  # on for, every (s)

    def bursts(self, on_s: float, period_s: float) -> list[Steady]:
        start = DAY0 + 17.5 * HOUR
        return [Steady(t, t + on_s, 900.0) for t in range(int(start), int(start + 70 * 60), period_s)]

    def test_the_use_is_found_whole_whatever_the_rhythm(self):
        for on_s, period_s in self.RHYTHMS:
            with self.subTest(on_s=on_s, period_s=period_s):
                rep = report_of([fridge(), tv(at=17.0, hours=3.0), *self.bursts(on_s, period_s)])
                series = [a for a in rep["activations"] if a.get("cycling")]
                self.assertEqual(len(series), 1)
                self.assertAlmostEqual(series[0]["power_w"], 900, delta=20)
                self.assertGreater(series[0]["end"] - series[0]["start"], 3600)
                uses = long_uses(rep)
                self.assertEqual(len(uses), 1)
                self.assertAlmostEqual(uses[0]["start"], DAY0 + 17 * HOUR, delta=90)
                self.assertAlmostEqual(uses[0]["end"], DAY0 + 20 * HOUR, delta=90)
                self.assertAlmostEqual(uses[0]["power_w"], 100, delta=15)

    def test_the_series_alone_makes_no_long_small_use(self):
        for on_s, period_s in self.RHYTHMS:
            with self.subTest(on_s=on_s, period_s=period_s):
                self.assertEqual(long_uses(report_of([fridge(), *self.bursts(on_s, period_s)])), [])


# ---------------------------------------------------------------------------
# what is not a long small use
DRYER = "sensor.dryer_state"


def beside_dryer(loads, at=19.0, minutes=45.0, cfg_small=None) -> dict:
    """A day with a dryer followed by its state: 400 W from ``at`` for
    ``minutes``, nothing else of its own."""
    a = DAY0 + at * HOUR
    b = a + minutes * 60
    hist = cold_day([Steady(a + 60, b - 60, 400), *loads], seed=11)
    hist[DRYER] = [(DAY0 - 3 * HOUR, "ready"), (a, "run"), (b, "ready")]
    cfg = config(cold=False, switched_loads=[SwitchedLoadConfig(DRYER, "Dryer", ("run",))])
    if cfg_small is not None:
        cfg.small = cfg_small
    return analyze(hist, cfg, START, END, local_hour=HOUR_OF)


def spans_of(uses) -> list[tuple[float, float]]:
    return sorted((round((u["start"] - DAY0) / HOUR, 1), round((u["end"] - DAY0) / HOUR, 1)) for u in uses)


class AcrossAStateFollowedLoadTest(unittest.TestCase):
    """#218: a connected appliance draws for three quarters of an hour in
    the middle of a small use, or over one of its ends."""

    NEVER = dataclasses.replace(sm.SMALL, across_tol=None, hidden_end=False)  # the rule of #115

    def test_a_use_seen_on_both_sides_of_the_run_is_one_use(self):
        """The television from 18:20 to 21:00, the dryer from 19:00 to
        19:45: the level is raised by the step before the dryer and after
        it, at the same height, and the two steps are alike."""
        (use,) = long_uses(beside_dryer([tv(at=18.33, hours=2.67)]))
        self.assertAlmostEqual(use["start"], DAY0 + 18.33 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 21 * HOUR, delta=60)
        self.assertEqual((use["how"], use["on"], use["off"]), ("detected", "detected", "detected"))
        self.assertEqual(long_uses(beside_dryer([tv(at=18.33, hours=2.67)], cfg_small=self.NEVER)), [])

    def test_the_dryer_keeps_its_energy(self):
        """The run is measured above a baseline that holds the television:
        what the dryer drew is the dryer's, with or without the use."""
        with_tv = beside_dryer([tv(at=18.33, hours=2.67)])
        alone = beside_dryer([])
        (a,), (b,) = with_tv["known_loads"], alone["known_loads"]
        self.assertAlmostEqual(a["power_w"], b["power_w"], delta=15)

    def test_two_steps_that_are_not_alike_enough(self):
        """Across what nobody saw the steps must say more: an on-step of
        100 W and an off-step of 80 W (something of 20 W stopped behind the
        dryer) are a pair anywhere else, not here."""
        loads = [
            Steady(DAY0 + 18.33 * HOUR, DAY0 + 21 * HOUR, 80),
            Steady(DAY0 + 18.33 * HOUR, DAY0 + 19.4 * HOUR, 20),
        ]
        self.assertEqual(long_uses(beside_dryer(loads)), [])
        loose = dataclasses.replace(sm.SMALL, across_tol=1.0)
        self.assertEqual(spans_of(long_uses(beside_dryer(loads, cfg_small=loose))), [(18.3, 21.0)])

    def test_the_house_changed_behind_the_run(self):
        """The television stops at 19:20, behind the dryer, and a lamp of
        50 W is on from 19:30 to 21:00: an on-step of 100 W before the
        run, the house 50 W higher after it. Not one use across it."""
        loads = [tv(at=18.33, hours=1.0), Steady(DAY0 + 19.5 * HOUR, DAY0 + 21 * HOUR, 50)]
        self.assertEqual(long_uses(beside_dryer(loads)), [])

    def test_an_off_step_hours_after_the_run_is_not_the_use_seen_before_it(self):
        """One load of 100 W from 18:20 stops behind the dryer while
        another starts there and runs to 20:30: for the level they are one
        use, and are reported so. A third one runs from 21:00 to 23:30:
        its off-step is not the end of what started at 18:20, the level
        was back down for half an hour in between. Each side of the run
        held against its own outer floor alone, it would be."""
        loads = [
            Steady(DAY0 + 18.33 * HOUR, DAY0 + 19.3 * HOUR, 100),
            Steady(DAY0 + 19.4 * HOUR, DAY0 + 20.5 * HOUR, 100),
            Steady(DAY0 + 21 * HOUR, DAY0 + 23.5 * HOUR, 100),
        ]
        self.assertEqual(spans_of(long_uses(beside_dryer(loads))), [(18.3, 20.5), (21.0, 23.5)])

    def test_a_use_that_stops_behind_the_run(self):
        """From 18:00 to 19:30: the on-step, the level raised up to the
        dryer, and the house back where it was after it. Kept as far as it
        was seen, its end unknown."""
        (use,) = long_uses(beside_dryer([tv(at=18.0, hours=1.5)]))
        self.assertAlmostEqual(use["start"], DAY0 + 18 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 19 * HOUR, delta=180)
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "detected", "unknown"))

    def test_seen_for_less_than_half_an_hour_it_is_not_kept(self):
        """From 19:20 to 20:05: twenty minutes after the dryer."""
        self.assertEqual(long_uses(beside_dryer([tv(at=19.33, hours=0.75)])), [])

    def test_a_short_use_does_not_ride_on_a_longer_one(self):
        """The television from 19:20 (behind the dryer) to 21:30, and a
        45 W load for four minutes a quarter of an hour before it stops.
        Followed back from the off-step of the short one, the level is
        raised as far as the dryer, and the floor of the half hour after it
        is the house without the television; but right after that step the
        level is still the television's. One use, the television's."""
        blip = Steady(DAY0 + 21.2 * HOUR, DAY0 + 21.2 * HOUR + 240, 45)
        (use,) = long_uses(beside_dryer([tv(at=19.33, hours=2.17), blip]))
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        self.assertAlmostEqual(use["end"], DAY0 + 21.5 * HOUR, delta=60)

    def test_the_rule_of_the_level_across_a_stretch(self):
        base, k0, k1 = 300.0, 360, 1080  # a use of 100 W from 01:00 to 03:00, a reading every 10 s

        def level_of(extra=lambda k: 0.0):
            use = lambda k: 100.0 if k0 <= k < k1 else 0.0  # noqa: E731
            points = [(DAY0 + 10 * k, base + use(k) + extra(k)) for k in range(1440)]
            level = sm.Level(points, masks=[(DAY0 + 6000, DAY0 + 8400)])
            level.block(DAY0 + 6000, DAY0 + 8400)  # 01:40 to 02:20
            return level

        on, off = DAY0 + 3600, DAY0 + 10800
        level = level_of()
        self.assertEqual(level.hidden(on, off), [(100, 141)])
        self.assertEqual(level.hidden(on, DAY0 + 5000), [])
        self.assertFalse(sm.pair_ok(level, on, off, 100))
        self.assertTrue(sm.pair_ok(level, on, off, 100, across=True))
        self.assertTrue(sm.across_ok(level, on, off, 100))
        # a step in the stretch, or no stretch at all
        self.assertFalse(sm.across_ok(level, on, DAY0 + 7200, 100))
        self.assertFalse(sm.across_ok(level, on, DAY0 + 5000, 100))
        # the house 30 W lower after the stretch: forgiven; 60 W lower: the use may have stopped there
        self.assertTrue(sm.across_ok(level_of(lambda k: -30.0 if k >= 720 else 0.0), on, off, 100))
        self.assertFalse(sm.across_ok(level_of(lambda k: -60.0 if k >= 720 else 0.0), on, off, 100))
        # back down for ten minutes after the stretch
        self.assertFalse(sm.across_ok(level_of(lambda k: -100.0 if 900 <= k < 960 else 0.0), on, off, 100))
        # two stretches
        level.block(DAY0 + 9000, DAY0 + 10000)
        self.assertFalse(sm.across_ok(level, on, off, 100))
        # one step: the use that started in the stretch, from the stretch on
        late = level_of(lambda k: -100.0 if k < 720 else 0.0)
        stop, how = sm.find_stop(late, off, 100, False)
        self.assertEqual(how, "unknown")
        self.assertAlmostEqual(stop, DAY0 + 8400, delta=120)
        never = dataclasses.replace(sm.SMALL, hidden_end=False)
        self.assertIsNone(sm.find_stop(late, off, 100, False, never))
        # ... not when the house was 60 W higher before the stretch
        self.assertIsNone(sm.find_stop(level_of(lambda k: -40.0 if k < 720 else 0.0), off, 100, False))


# ---------------------------------------------------------------------------
class UnrelatedStepsTest(unittest.TestCase):
    def test_two_unrelated_low_steps_hours_apart_are_not_paired(self):
        """An on-step at 14:00 of a load that fades out, an off-step at
        18:00 of another one that had built up: same size, four hours."""
        loads = [
            Ramp(DAY0 + 14 * HOUR, DAY0 + 14.6 * HOUR, 100, fading=True),
            Ramp(DAY0 + 17.4 * HOUR, DAY0 + 18 * HOUR, 100, fading=False),
        ]
        for cold in (True, False):
            report = report_of([*loads, fridge()] if cold else loads, config(cold=cold))
            self.assertEqual(long_uses(report), [], cold)
            self.assertEqual([u for u in report["small_uses"] if u["end"] - u["start"] > 3 * HOUR], [], cold)

    def test_a_step_paired_with_the_step_of_another_use_is_not_one(self):
        """The level tells the pairs apart: the on-step of one use with the
        off-step of a shorter one that ran during it is refused."""
        inner = Steady(DAY0 + 20.5 * HOUR, DAY0 + 21.2 * HOUR, 95)
        uses = long_uses(report_of([tv(), inner], config(cold=False)))
        spans = sorted(
            (round((u["start"] - DAY0) / HOUR, 1), round((u["end"] - DAY0) / HOUR, 1)) for u in uses
        )
        self.assertEqual(spans, [(20.0, 22.0), (20.5, 21.2)])

    def test_the_rule_of_the_level(self):
        points = [(DAY0 + 10 * k, 300.0 + (100.0 if 360 <= k < 1080 else 0.0)) for k in range(1440)]
        level = sm.Level(points)
        on, off = DAY0 + 3600, DAY0 + 10800
        self.assertTrue(sm.pair_ok(level, on, off, 100))
        self.assertFalse(sm.pair_ok(level, on, off + 1800, 100))  # back down before the off-step
        self.assertFalse(sm.pair_ok(level, on - 1800, off, 100))  # not raised yet after the on-step
        self.assertFalse(sm.pair_ok(level, on, off, 200))  # raised by half the step only
        self.assertAlmostEqual(sm.find_stop(level, on, 100, True)[0], off, delta=60)
        self.assertAlmostEqual(sm.find_stop(level, off, 100, False)[0], on, delta=60)
        self.assertIsNone(sm.find_stop(level, on, 200, True))
        # the minutes of a use of the fixed thresholds are unknown
        masked = sm.Level(points, masks=[(on + 600, off - 600)])
        self.assertFalse(sm.pair_ok(masked, on, off, 100))
        self.assertIsNone(sm.find_stop(masked, on, 100, True))


# ---------------------------------------------------------------------------
# signatures: the uses that come back
# ---------------------------------------------------------------------------
def summary(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "curve"}


def days_of_tv(sessions: list[list[tuple[float, float]]], power=100.0):
    """The days analysed in order, the registry carried: ``(reports,
    registries)``; ``sessions``: per day, the ``(hour, hours)`` of the uses."""
    reports, registries = {}, []
    registry = None
    for i, uses in enumerate(sessions):
        day0 = DAY0 + i * DAY
        day = f"2027-01-{15 + i:02d}"
        loads = [fridge(day0), *(tv(day0, at, hours, power) for at, hours in uses)]
        cfg = config(small_models=small_models(registry))
        reports[day] = report_of(loads, cfg, day0, seed=30 + i)
        reports[day]["day"] = day
        registry = update_registry(
            registry, {d: summary(r) for d, r in reports.items()}, day0 + DAY, local_hour=HOUR_OF
        )
        registries.append(registry)
    return reports, registries


class SignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports, cls.registries = days_of_tv(
            [[(20, 2)], [(13, 1.5), (20.5, 2.5)], [(19, 3)], [(19, 3)], [(21, 1)]]
        )
        cls.days = sorted(cls.reports)

    def small(self, registry: dict) -> list[dict]:
        return [s for s in registry["signatures"] if s["kind"] == "small"]

    def test_a_one_off_makes_no_signature(self):
        self.assertEqual(self.small(self.registries[0]), [])
        self.assertEqual(small_models(self.registries[0]), [])
        self.assertEqual(len(long_uses(self.reports[self.days[0]])), 1)
        # three uses on two days are not enough either
        self.assertEqual(self.small(self.registries[1]), [])
        self.assertEqual(len(long_uses(self.reports[self.days[1]])), 2)

    def test_several_days_make_one_signature(self):
        for registry in self.registries[2:]:
            (sig,) = self.small(registry)
            self.assertEqual((sig["kind"], sig["band"]), ("small", "small"))
            self.assertRegex(sig["id"], r"^small-\d+w$")
            self.assertAlmostEqual(sig["power_w"], 100, delta=10)
        ids = {self.small(r)[0]["id"] for r in self.registries[2:]}
        self.assertEqual(len(ids), 1)  # the same one from day to day
        sig = self.small(self.registries[-1])[0]
        self.assertEqual((sig["count"], sig["days_seen"]), (6, 5))
        self.assertEqual(len(sig["occurrences"]), 6)
        self.assertAlmostEqual(sig["duration_s"], 2.5 * HOUR, delta=0.6 * HOUR)
        self.assertAlmostEqual(sig["energy_kwh"], 1.3, delta=0.15)
        self.assertEqual(small_models(self.registries[-1]), [{"id": sig["id"], "power_w": sig["power_w"]}])
        # the cold appliance is still the only other signature
        self.assertEqual({s["kind"] for s in self.registries[-1]["signatures"]}, {"small", "cold"})

    def test_once_known_its_uses_are_activations_of_the_day(self):
        report = self.reports[self.days[3]]
        self.assertEqual(long_uses(report), [])
        (act,) = report["activations"]
        self.assertTrue(act["small"])
        self.assertEqual((act["how"], act["on"], act["off"]), ("detected", "detected", "detected"))
        self.assertAlmostEqual(act["start"], DAY0 + 3 * DAY + 19 * HOUR, delta=60)
        (sig,) = [s for s in report["signatures"] if s["kind"] == "small"]
        self.assertEqual((sig["id"], sig["band"], sig["count"]), (act["signature"], "small", 1))
        # its energy is in the day's split, out of the unexplained share
        self.assertAlmostEqual(report["energy_kwh"]["signatures"][sig["id"]], 0.3, delta=0.04)
        self.assertEqual(sum(r["signatures"].get(sig["id"], 0) > 0 for r in report["curve"]), 180)

    def test_the_report_and_the_hours_carry_the_registry_id(self):
        registry = self.registries[-1]
        rid = self.small(registry)[0]["id"]
        report = annotate_report(dict(self.reports[self.days[3]]), registry)
        self.assertEqual(report["activations"][0]["registry_id"], rid)
        self.assertEqual([s["registry_id"] for s in report["signatures"] if s["kind"] == "small"], [rid])
        hourly = hourly_breakdown(report, registry)
        self.assertAlmostEqual(hourly["energy_kwh"]["signatures"][rid], 0.3, delta=0.04)
        self.assertEqual(hourly["uses"]["signatures"][rid], 1)

    def test_another_power_is_not_that_signature(self):
        cfg = config(small_models=small_models(self.registries[-1]))
        report = report_of([fridge(), tv(power=60.0)], cfg)
        self.assertEqual(report["activations"], [])
        (use,) = long_uses(report)
        self.assertAlmostEqual(use["power_w"], 60, delta=8)

    def test_uses_on_one_day_only_make_none(self):
        _, registries = days_of_tv([[(9, 1), (13, 1.5), (17, 1), (20, 2)], []])
        self.assertEqual(self.small(registries[-1]), [])

    def test_it_can_be_named_and_made_an_appliance(self):
        sig = self.small(self.registries[-1])[0]
        source = {"type": "signature", "id": sig["id"], "kind": "small", "band": "small", "power_w": 100}
        (appliance,) = validate_appliances(
            {"appliances": [{"key": "tv", "name": "Television", "sources": [source]}]}
        )
        self.assertEqual(appliance["sources"][0]["kind"], "small")
        expected = expected_signature({"signatures": []}, "small", "small", 100, "Television", 0.0)
        self.assertEqual(
            (expected["kind"], expected["band"], expected["label"]), ("small", "small", "Television")
        )
        # a label keeps it through a registry update, and the id stays
        labelled = {
            **self.registries[-1],
            "signatures": [
                {**s, "label": "Television"} if s["id"] == sig["id"] else s
                for s in self.registries[-1]["signatures"]
            ],
        }
        again = update_registry(
            labelled, {d: summary(r) for d, r in self.reports.items()}, DAY0 + 5 * DAY, local_hour=HOUR_OF
        )
        self.assertEqual([(s["id"], s["label"]) for s in self.small(again)], [(sig["id"], "Television")])


# ---------------------------------------------------------------------------
# the option
# ---------------------------------------------------------------------------
class OptionOffTest(unittest.TestCase):
    def test_without_the_adaptive_threshold_nothing_changes(self):
        loads = [fridge(), tv(), Steady(DAY0 + 12 * HOUR, DAY0 + 12 * HOUR + 600, 2000)]
        off = report_of(loads, config(adaptive=False, cold=False))
        self.assertNotIn("small_uses", off)
        self.assertEqual([a["power_w"] for a in off["activations"]], [2000])
        models = [{"id": "small-100w", "power_w": 100}]
        known = report_of(loads, config(adaptive=False, cold=False, small_models=models))
        self.assertEqual(stable(known), stable(off))
        # with it, what the fixed thresholds find is the same
        on = report_of(loads, config(cold=False))
        for key in ("activations", "signatures", "known_loads", "peaks", "energy_kwh", "curve"):
            self.assertEqual(on[key], off[key], key)


# ---------------------------------------------------------------------------
# the benchmark: a plug that is only the truth
# ---------------------------------------------------------------------------
PLUG = "sensor.tv_plug_power"
TZ = __import__("datetime").timezone(__import__("datetime").timedelta(hours=-8))  # DAY0 is midnight there


def export() -> dict:
    """Five days of a fridge and a television; the television has a plug
    the analysis does not know."""
    first, last = DAY0 - DAY, DAY0 + 4 * DAY + 6 * HOUR
    cold = Compressor(first, last, 100, 90, 540, 2040, seed=1)
    sets = [
        tv(DAY0 + i * DAY, at, hours)
        for i, (at, hours) in enumerate([(20, 2), (19, 3), (20.5, 1.5), (18, 2)])
    ]
    sets.append(tv(DAY0 + DAY, 13, 1.5))  # a second one on the second day
    hist: dict = {GRID: []}
    for i in range(-1, 5):
        day0 = DAY0 + i * DAY
        rows = cold_day([cold, *sets], day0=day0, seed=60 + i)[GRID]
        hist[GRID] += [(t, v) for t, v in rows if day0 <= t < day0 + DAY and t < last]
    hist[PLUG] = [(t, f"{sum(s.power_at(t) for s in sets) * 0.93:.1f}") for t, _ in hist[GRID][::3]]
    return hist


class OutsideByKindTest(unittest.TestCase):
    """The energy outside the plug's runs, by kind (#236)."""

    REPORT = {
        "start": 0.0,
        "end": 86400.0,
        "activations": [
            {"start": 10000.0, "end": 13600.0, "power_w": 100},  # fixed thresholds
            {"start": 20000.0, "end": 23600.0, "power_w": 100, "small": True},  # of a small signature
            # a burst series: on for 1200 s of its hour
            {
                "start": 24000.0,
                "end": 27600.0,
                "power_w": 100,
                "blocks": [[24000.0, 24600.0], [27000.0, 27600.0]],
            },
        ],
        "small_uses": [
            {"start": 30000.0, "end": 37200.0, "power_w": 100, "long": True},
            {"start": 40000.0, "end": 40090.0, "power_w": 100},  # 90 s
            {"start": 50900.0, "end": 51800.0, "power_w": 100},  # the plug's own, but its last 100 s
            {"start": 60000.0, "end": 63600.0, "power_w": 200},  # another power
        ],
        "cold": [
            {"power_w": 96, "cycles": [{"start": s, "end": s + 300.0} for s in (1000.0, 3000.0, 5000.0)]}
        ],
    }

    def score(self, runs, days=1, reactive_var=None, report=REPORT, span=None):
        every = [benchmark.Run(a, b, 100.0 * (b - a) / 3.6e6, 100.0, 100.0, "steady") for a, b in runs]
        shortest = min(r.end - r.start for r in every)
        part = benchmark.truth_score(every, 100.0, shortest, span, report, reactive_var=reactive_var)
        return benchmark._truth_merge([part] * days, None)

    def test_each_kind(self):
        t = self.score([(50000.0, 51700.0), (70000.0, 77200.0)])
        kinds = t["outside"]["kinds"]
        self.assertEqual({k: (v["uses"], v["true"]) for k, v in kinds.items()}, {
            "long": (2, 0), "short": (2, 1), "fixed": (2, 0), "cold": (3, 0),
        })  # fmt: skip
        kwh = {"long": 100 * 10800, "short": 100 * 190, "fixed": 100 * 4800, "cold": 96 * 900}
        for k, ws in kwh.items():
            self.assertAlmostEqual(kinds[k]["kwh"], ws / 3.6e6, delta=0.001)
        total = (kwh["long"] + kwh["short"] + kwh["fixed"]) / 3.6e6  # without the cold appliance
        self.assertAlmostEqual(t["outside"]["kwh"], total, delta=0.001)
        self.assertAlmostEqual(t["outside"]["ratio"], total / t["truth_kwh"], delta=0.01)

    def test_a_short_run_of_the_plug_changes_nothing(self):
        """One run of two minutes brings the cold runs and the short pairs
        into ``outside_ratio``; the figure by kind does not move."""
        long = [(50000.0, 53600.0), (70000.0, 77200.0)]
        before, after = self.score(long), self.score([*long, (80000.0, 80120.0)])
        self.assertGreater(after["detections"], before["detections"])
        self.assertGreater(after["outside_kwh"], before["outside_kwh"])
        self.assertEqual(after["outside"]["kinds"]["cold"]["uses"], 3)
        for k, v in before["outside"]["kinds"].items():
            self.assertEqual(
                (v["uses"], v["true"], v["kwh"]),
                tuple(after["outside"]["kinds"][k][w] for w in ("uses", "true", "kwh")),
            )
        self.assertEqual(before["outside"]["kwh"], after["outside"]["kwh"])

    def test_a_day_the_plug_reported(self):
        """Twice the days, the same figures; half a day reported, twice the
        energy a day of what starts in it, cut where the plug stops."""
        runs = [(1000.0, 4000.0)]
        one, two = self.score(runs), self.score(runs, days=2)
        self.assertEqual((one["reported_days"], two["reported_days"]), (1.0, 2.0))
        self.assertAlmostEqual(two["outside"]["kwh"], 2 * one["outside"]["kwh"], delta=0.002)
        self.assertEqual(two["outside"]["ratio"], one["outside"]["ratio"])
        self.assertAlmostEqual(two["outside"]["kwh_per_day"], one["outside"]["kwh_per_day"], delta=0.001)
        half = self.score(runs, span=(0.0, 21600.0))
        self.assertEqual(half["outside"]["kinds"]["long"]["uses"], 1)
        self.assertAlmostEqual(half["outside"]["kinds"]["long"]["kwh"], 100 * 1600 / 3.6e6, delta=0.001)
        self.assertAlmostEqual(half["outside"]["kwh_per_day"], 4 * 100 * (3600 + 1600) / 3.6e6, delta=0.003)

    def test_with_the_reactive_power(self):
        """The uses of another reactive power are left out, of each kind."""
        cold = [{**self.REPORT["cold"][0], "reactive_var": 80.0}]
        small = [{**u, "reactive_var": -40.0} for u in self.REPORT["small_uses"]]
        report = {**self.REPORT, "activations": [], "small_uses": small, "cold": cold}
        t = self.score([(70000.0, 77200.0)], reactive_var=-40.0, report=report)
        self.assertEqual(t["outside"]["kinds"]["cold"]["uses"], 3)
        self.assertEqual(t["reactive"]["outside"]["kinds"]["cold"]["uses"], 0)
        self.assertEqual(t["reactive"]["outside"]["kwh"], t["outside"]["kwh"])


class BenchmarkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist = export()
        cls.cfg = AnalysisConfig(grid_entity=GRID, adaptive_threshold=True, cold_appliances=True)
        cls.result = benchmark.run(cls.hist, cls.cfg, TZ, truths=[(PLUG, "Television")])

    def test_the_plug_is_the_truth_and_nothing_else(self):
        (t,) = self.result["truths"]
        self.assertEqual((t["name"], t["uses"], t["found"], t["whole"]), ("Television", 5, 5, 5))
        self.assertEqual((t["detections"], t["true"], t["precision"]), (5, 5, 1.0))
        self.assertEqual((t["long_detections"], t["long_true"]), (5, 5))
        self.assertAlmostEqual(t["power_w"], 93, delta=2)
        # the plug reads 7 % less than the curve shows
        self.assertAlmostEqual(t["energy_ratio"], 1 / 0.93, delta=0.12)
        # all of it within the plug's runs, nothing outside them
        self.assertAlmostEqual(t["inside_ratio"], 1 / 0.93, delta=0.12)
        self.assertAlmostEqual(t["outside_ratio"], 0.0, delta=0.02)
        self.assertAlmostEqual(t["inside_kwh"] + t["outside_kwh"], t["energy_kwh"], delta=0.002)
        self.assertEqual(self.result["devices"], [])  # nothing was hidden: it is no sub-meter

    def test_the_signature_it_became(self):
        (sig,) = self.result["small"]
        self.assertEqual((sig["count"], sig["days_seen"]), (5, 4))
        self.assertEqual(self.result["truths"][0]["signature"], sig)
        self.assertGreater(self.result["truths"][0]["signature_kwh"], 0)
        self.assertGreater(self.result["energy"]["small"], 0)
        self.assertEqual(self.result["signatures"], 0)  # counted apart, as the cold ones
        self.assertEqual(len(self.result["cold"]), 1)

    def test_without_the_option_there_is_nothing_of_it(self):
        off = benchmark.run(self.hist, AnalysisConfig(grid_entity=GRID), TZ, truths=[(PLUG, "Television")])
        for key in ("truths", "small", "long_small_uses_per_day"):
            self.assertNotIn(key, off)
        self.assertNotIn("small", off["energy"])
        self.assertNotIn("long small uses", benchmark.table(off))

    def test_energy_inside_and_outside_the_runs(self):
        """Two detections at the same time count once inside the runs (the
        larger); what lies outside them is summed."""
        run = benchmark.runs_of([(0.0, 0.0), (1000.0, 100.0), (8200.0, 0.0), (20000.0, 0.0)], 0.0, 20000.0)[0]
        self.assertEqual([(r.start, r.end) for r in run], [(1000.0, 8200.0)])
        report = {
            "start": 0.0,
            "end": 20000.0,
            "activations": [],
            "small_uses": [
                {"start": 1000.0, "end": 4600.0, "power_w": 100, "long": True},  # inside
                {
                    "start": 1900.0,
                    "end": 5600.0,
                    "power_w": 90,
                    "long": True,
                },  # inside, partly at the same time
                {"start": 6400.0, "end": 10000.0, "power_w": 100, "long": True},  # half inside
                {"start": 12000.0, "end": 15600.0, "power_w": 110, "long": True},  # outside
            ],
        }
        score = benchmark.truth_score(run, 100.0, 7200.0, None, report)
        self.assertAlmostEqual(score["inside_kwh"], (100 * 3600 + 90 * 1000 + 100 * 1800) / 3.6e6)
        self.assertAlmostEqual(score["outside_kwh"], (100 * 1800 + 110 * 3600) / 3.6e6)
        self.assertEqual((score["all"]["long_detections"], score["all"]["long_true"]), (4, 3))

    def test_outside_by_kind_in_the_result(self):
        (t,) = self.result["truths"]
        o = t["outside"]
        self.assertEqual(set(o["kinds"]), {"long", "short", "fixed", "cold"})
        self.assertAlmostEqual(o["ratio"], 0.0, delta=0.02)
        self.assertEqual((o["kinds"]["long"]["uses"], o["kinds"]["long"]["true"]), (5, 5))
        # the fridge has the television's power: no use of it is a detection (they
        # are shorter than half the plug's shortest run), and it is given apart
        self.assertEqual(t["shortest_s"], round(min(s["end"] - s["start"] for s in t["sessions"])))
        self.assertGreater(o["kinds"]["cold"]["uses"], 50)
        self.assertGreater(o["kinds"]["cold"]["kwh"], 1)
        self.assertAlmostEqual(t["reported_days"], t["days"], delta=0.1)

    def test_table_and_comparison(self):
        text = benchmark.table(self.result)
        self.assertRegex(text, r"outside, by kind: 0% of the plug's, .* apart, cold \d+%")
        self.assertIn("outside, by kind: 0% -> 0%", benchmark.compare(self.result, self.result))
        older = {
            **self.result,
            "truths": [{k: v for k, v in t.items() if k != "outside"} for t in self.result["truths"]],
        }
        self.assertNotIn("by kind", benchmark.compare(older, self.result))  # a result of before #236
        self.assertNotIn("by kind", benchmark.table(older))
        self.assertIn("long small uses", text)
        self.assertIn("appliances left in the curve", text)
        self.assertRegex(text, r"Television\s+93 W\s+5\s+5\s+5\s+100%")
        self.assertIn("left in the curve", benchmark.compare(self.result, self.result))

    def test_each_day_is_analysed_on_the_window_of_the_service(self):
        """Its context before the day, nothing after its end (#115)."""
        seen = []
        real = benchmark.analyze

        def spy(histories, cfg, start, end, **kwargs):
            ts = [t for rows in histories.values() for t, _ in rows]
            seen.append((min(ts) - (start - cfg.context_s), max(ts) - end))
            return real(histories, cfg, start, end, **kwargs)

        benchmark.analyze = spy
        try:
            benchmark.run(self.hist, self.cfg, TZ)
        finally:
            benchmark.analyze = real
        self.assertEqual(len(seen), 4)
        for before, after in seen:
            self.assertLessEqual(after, 0)
            self.assertGreater(after, -60)
            self.assertLess(abs(before), 60)

    def test_the_configuration_of_a_report(self):
        report = {
            "config": {
                "grid_entity": "sensor.grid",
                "pv_entity": "sensor.pv",
                "extra_grid_entities": ["sensor.grid_2"],
                "tracked": [
                    {"name": "Pump", "power_entity": "sensor.pump_power", "role": "submeter"},
                    {"name": "Lamp", "power_entity": "sensor.lamp_power", "role": "estimated"},
                    {"name": "Gone", "power_entity": "sensor.gone_power", "role": "unavailable"},
                    {"name": "Meter", "power_entity": None, "role": "energy_only"},
                ],
            },
            "known_loads": [
                {"entity_id": "switch.heater", "on_states": ["off"]},
                {"entity_id": "sensor.dishwasher_state", "on_states": ["run"], "mode": "run"},
            ],
        }
        found = benchmark.config_from_report(report)
        self.assertEqual((found["grid"], found["pv"]), ("sensor.grid", "sensor.pv"))
        self.assertEqual(found["extra_grid"], ["sensor.grid_2"])
        self.assertEqual(found["submeter"], ["sensor.pump_power=Pump"])
        self.assertEqual(found["estimated"], ["sensor.lamp_power=Lamp"])
        self.assertEqual(found["switch"], ["switch.heater=off", "sensor.dishwasher_state=run"])
        # a meter given by hand wins, the devices and loads given by hand are added
        args = argparse.Namespace(
            grid=None,
            grid_export=None,
            pv="sensor.other_pv",
            battery=None,
            scale=[],
            threshold=300.0,
            night_threshold=None,
            submeter=["sensor.plug_power=Plug"],
            estimated=[],
            switch=["switch.heater=on"],
        )
        benchmark.apply_report(args, report)
        cfg = benchmark.build_config(args)
        self.assertEqual((cfg.grid_entity, cfg.pv_entity), ("sensor.grid", "sensor.other_pv"))
        self.assertEqual(cfg.extra_grid_entities, ["sensor.grid_2"])
        self.assertEqual(
            [(m.entity_id, m.estimated) for m in cfg.submeters],
            [("sensor.pump_power", False), ("sensor.plug_power", False), ("sensor.lamp_power", True)],
        )
        loads = {x.entity_id: (x.on_states, x.measure) for x in cfg.switched_loads}
        self.assertEqual(
            loads, {"sensor.dishwasher_state": (("run",), "run"), "switch.heater": (("on",), "step")}
        )

    def test_command_line(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(["x.csv", "--grid", GRID, "--truth", PLUG])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(["x.csv"])  # neither --grid nor --from-report


if __name__ == "__main__":
    unittest.main()
