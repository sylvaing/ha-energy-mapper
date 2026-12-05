"""Tests of the short heatings of a second element (#151).

A dishwasher heats for 21 minutes at 1.5 kW, switches a 2.2 kW element on
six seconds later for three minutes, runs that element again for a minute
now and then, and heats a last time with it for four and a half minutes two
hours later. That last heating is shorter than a heating phase and not of
the first one's power: it was a plain use, and the programme a cycle with
one heating. The changeover shows the second element; its bursts in the
hours that follow are the cycle's. Synthetic households only."""

from __future__ import annotations

import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.cycles import HEAT, CycleConfig, find_cycles, find_skeletons, segment  # noqa: E402
from nilm_core.registry import cycle_templates, update  # noqa: E402
from nilm_core.report import split_histories  # noqa: E402
from synth import DAY0, HOUR, Steady  # noqa: E402

GRID = "sensor.grid_power"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
MIN = 60.0
DAY = 24 * HOUR
S = DAY0 + 10 * HOUR  # the programme starts
BASE = 300.0


def act(start_min: float, minutes: float, power: float, t0: float = S) -> Activation:
    return Activation(start=t0 + start_min * MIN, end=t0 + (start_min + minutes) * MIN, power_w=power)


def programme(changeover: bool = True, peaks: bool = True, top_up: float = 2200.0) -> list[Activation]:
    """The heatings of the programme, from its start: 1.5 kW at +17 min,
    the 2.2 kW element right after it, two short runs of it, and the top-up
    heating at +153 min."""
    out = [act(17, 20.8, 1500)]
    if changeover:
        out.append(act(17 + 20.8 + 0.1, 2.8, 2200))
    if peaks:
        out += [act(51, 0.8, 2180), act(66, 0.7, 2250)]
    out.append(act(153, 4.5, top_up))
    return out


def curve(acts, pump=(0, 160, 60.0), extra=()) -> list[tuple[float, float]]:
    """A reading every 15 s: the base, the programme's pump and the uses."""
    p0, p1, pw = pump
    loads = [*acts, act(p0, p1 - p0, pw), *extra]
    return [
        (t, BASE + sum(a.power_w for a in loads if a.start <= t < a.end))
        for t in (DAY0 + i * 15.0 for i in range(int(DAY / 15)))
    ]


def cycles_of(acts, **kw):
    return find_cycles(curve(acts, **kw), BASE, acts, start=DAY0, end=DAY0 + DAY)


def heat_phases(cycle):
    return [p for p in cycle.phases if p.kind == HEAT]


class TestSecondElement(unittest.TestCase):
    def test_the_top_up_heating_is_chained(self):
        acts = programme()
        (c,) = cycles_of(acts)
        self.assertEqual({id(a) for a in c.members}, {id(a) for a in acts})
        first, second = heat_phases(c)
        # the top-up is a heating of its own, at its own power and length
        self.assertAlmostEqual(second.power_w, 2200, delta=1)
        self.assertAlmostEqual(second.duration_s, 4.5 * MIN, delta=1)
        self.assertAlmostEqual(c.start + second.offset_s, S + 153 * MIN, delta=1)
        self.assertAlmostEqual(second.offset_s - first.offset_s, 136 * MIN, delta=2 * MIN)
        # and the cycle runs to the end of the programme
        self.assertAlmostEqual(c.start, S, delta=MIN)
        self.assertAlmostEqual(c.end, S + 160 * MIN, delta=MIN)
        energy = sum(a.power_w * a.duration_s for a in acts) / 3.6e6 + 0.06 * 160 / 60
        self.assertAlmostEqual(c.energy_kwh, energy, delta=0.03)

    def test_not_without_the_changeover(self):
        # nothing shows that the 2.2 kW bursts are the appliance's: a kettle
        # two hours after a heating is no heating of the cycle
        acts = programme(changeover=False)
        (c,) = cycles_of(acts)
        self.assertEqual(len(heat_phases(c)), 1)
        self.assertEqual([a.power_w for a in c.members], [1500])
        self.assertAlmostEqual(c.energy_kwh, 1.5 * 20.8 / 60 + 0.06 * 160 / 60, delta=0.03)

    def test_a_burst_of_another_power_is_left_alone(self):
        # a 2.9 kW kettle during the programme, a 1.2 kW toaster after its changeover
        kettle, toaster = act(100, 3, 2900), act(120, 4, 1200)
        acts = [*programme(), kettle, toaster]
        (c,) = cycles_of(acts)
        self.assertFalse(any(a is kettle or a is toaster for a in c.members))
        self.assertEqual(len(heat_phases(c)), 2)

    def test_a_burst_of_the_heating_power_is_no_second_element(self):
        # the heating goes on for three minutes after a short stop: no other
        # element, and the kettle of that power later is not chained
        acts = [act(17, 20.8, 2000), act(17 + 20.8 + 0.2, 3, 2000), act(153, 4.5, 2000)]
        (c,) = cycles_of(acts)
        self.assertEqual([a.power_w for a in c.members if a.start > S + 60 * MIN], [])
        self.assertEqual(len(heat_phases(c)), 1)

    def test_a_burst_before_the_first_heating_or_long_after_the_last(self):
        before, late = act(5, 4, 2200), act(17 + 20.8 + 3 + 155, 4.5, 2200)
        acts = [before, *programme(peaks=False)[:2], late]
        self.assertGreater(late.start - acts[2].end, CycleConfig().bridge_s)
        (c,) = cycles_of(acts, pump=(0, 200, 60.0))
        self.assertEqual([a.power_w for a in c.members], [1500, 2200])
        self.assertFalse(any(a is before or a is late for a in c.members))
        self.assertEqual(len(heat_phases(c)), 1)

    def test_another_appliance_heating_before_the_top_up(self):
        # another appliance heats between the first heating and the top-up
        # (#132): the top-up is still the cycle's, the other heating is not
        other = act(120, 20, 3000)
        acts = [*programme(peaks=False), other]
        found = cycles_of(acts)
        (c,) = [c for c in found if any(a is acts[0] for a in c.members)]
        self.assertEqual([a.power_w for a in c.members], [1500, 2200, 2200])
        # the other heating in the pump's activity is a candidate of its own
        self.assertEqual([[a.power_w for a in x.members] for x in found if x is not c], [[3000]])
        self.assertEqual([round(p.power_w / 500) * 500 for p in heat_phases(c)], [1500, 2000])
        self.assertAlmostEqual(
            heat_phases(c)[1].offset_s - heat_phases(c)[0].offset_s, 136 * MIN, delta=2 * MIN
        )

    def test_a_short_run_of_the_element_is_no_heating(self):
        # the element runs under a minute, a quarter of an hour later: the
        # cycle's power, not a second heating (no cycle without low activity)
        acts = programme(peaks=True)[:3]
        self.assertEqual(cycles_of(acts, pump=(0, 0, 0.0)), [])
        # the top-up heating is one: two heatings apart need no activity between them
        acts = programme(peaks=False)
        (c,) = cycles_of(acts, pump=(0, 0, 0.0))
        self.assertEqual(len(heat_phases(c)), 2)

    def test_recognised_from_its_heatings(self):
        # the template of such candidates is found again from its heatings
        # alone, the top-up heating kept in the recognised cycle's phases
        (c,) = cycles_of(programme())
        acts = programme(peaks=False)
        found = find_skeletons(
            curve(acts, pump=(0, 0, 0.0)), BASE, acts, {"cycle-1500w": c.phases}, start=DAY0, end=DAY0 + DAY
        )
        (k,) = found
        self.assertEqual({id(a) for a in k.members}, {id(a) for a in acts})
        self.assertEqual([round(p.power_w, -2) for p in heat_phases(k)][-1], 2200)
        self.assertEqual(len(heat_phases(k)), 2)


class TestSegmentKeep(unittest.TestCase):
    PROFILE = [60.0] * 20 + [2200.0] * 4 + [60.0] * 20

    def test_a_short_heating_run_is_merged(self):
        self.assertEqual([p.kind for p in segment(self.PROFILE)], ["motor"])

    def test_kept_where_a_heating_is_known(self):
        phases = segment(self.PROFILE, keep=[(20, 24)])
        self.assertEqual([p.kind for p in phases], ["motor", "heat", "motor"])
        self.assertEqual((phases[1].offset_s, phases[1].duration_s, phases[1].power_w), (1200, 240, 2200))

    def test_only_heating_runs_are_kept(self):
        profile = [0.0] * 20 + [60.0] * 3 + [0.0] * 20 + [2200.0] * 10
        self.assertEqual([p.kind for p in segment(profile, keep=[(20, 23)])], ["heat"])


class TestLongTail(unittest.TestCase):
    def test_a_load_running_on_after_the_cycle_does_not_lose_it(self):
        # a 120 W load starts during the programme and runs for hours: the
        # candidate was longer than the longest cycle, and dropped
        acts = programme()
        cfg = CycleConfig()
        (c,) = cycles_of(acts, extra=[act(140, 400, 120)])
        self.assertLessEqual(c.duration_s, cfg.max_cycle_s)
        self.assertEqual(len(heat_phases(c)), 2)

    def test_heatings_too_far_apart_are_not_one_cycle(self):
        # the cut never leaves a heating of the chain out; since #161 the
        # chain itself never spans more than a cycle: the third heating is
        # another one's (they were one chain, dropped whole)
        acts = [act(0, 15, 2000), act(140, 15, 2000), act(280, 15, 2000)]
        found = cycles_of(acts, pump=(0, 300, 60.0))
        self.assertEqual([len(c.members) for c in found], [2, 1])
        self.assertLessEqual(found[0].end, found[1].start)


# ---------------------------------------------------------------------------
# the whole analysis: a programme started at 22:00, its top-up after midnight
# ---------------------------------------------------------------------------
def night(index: int) -> list[Steady]:
    s = DAY0 + index * DAY + 22 * HOUR
    off = s + 38 * MIN - 2  # two seconds before a reading: one low reading in the changeover
    return [
        Steady(s, s + 160 * MIN, 60.0),
        Steady(s + 17 * MIN, off, 1500.0),
        Steady(off + 6, off + 176, 2200.0),
        Steady(s + 153 * MIN, s + 157.5 * MIN, 2200.0),
    ]


def readings(loads, start, end, seed=7):
    rnd = random.Random(seed)
    out = []
    t = start
    while t < end:
        out.append((t, f"{250.0 + sum(x.power_at(t) for x in loads) + rnd.gauss(0, 10.0):.1f}"))
        t += 15.0
    return out


NIGHTS = 4
_REPORTS: dict = {}


def reports(templates: bool = False) -> list[dict]:
    """Days 0 to ``NIGHTS`` (the last one without a programme), analysed as
    the service does; with ``templates``, with those the registry learned."""
    if templates not in _REPORTS:
        loads = [x for i in range(NIGHTS) for x in night(i)]
        ahead = CycleConfig().lookahead_s
        rows = readings(loads, DAY0 - 3 * HOUR, DAY0 + (NIGHTS + 1) * DAY + ahead)
        known = {}
        if templates:
            summaries = {}
            for i, report in enumerate(reports()):
                summaries[f"2027-02-{i + 1:02d}"] = {k: v for k, v in report.items() if k != "curve"}
            registry = update(None, summaries, DAY0 + (NIGHTS + 1) * DAY, local_hour=UTC_HOUR)
            known = cycle_templates(registry, validated_only=False)
        out = []
        for i in range(NIGHTS + 1):
            day0 = DAY0 + i * DAY
            cfg = AnalysisConfig(grid_entity=GRID, cycle_templates=known)
            window = {GRID: [r for r in rows if day0 - 3 * HOUR <= r[0] <= day0 + DAY + ahead]}
            hist, after = split_histories(window, day0 + DAY)
            out.append(analyze(hist, cfg, day0, day0 + DAY, local_hour=UTC_HOUR, ahead=after))
        _REPORTS[templates] = (out, known)
    return _REPORTS[templates][0]


class TestAnalysis(unittest.TestCase):
    def test_one_candidate_with_both_heatings(self):
        for i, report in enumerate(reports()[:NIGHTS]):
            s = DAY0 + i * DAY + 22 * HOUR
            (c,) = report["cycles"]
            self.assertAlmostEqual(c["start"], s, delta=2 * MIN)
            self.assertAlmostEqual(c["end"], s + 160 * MIN, delta=2 * MIN)
            first, second = [p for p in c["phases"] if p["kind"] == HEAT]
            self.assertAlmostEqual(first["offset_s"], 17 * MIN, delta=2 * MIN)
            self.assertAlmostEqual(c["start"] + second["offset_s"], s + 153 * MIN, delta=30)
            self.assertAlmostEqual(second["duration_s"], 4.5 * MIN, delta=30)
            self.assertAlmostEqual(second["power_w"], 2200, delta=50)
            energy = (1.5 * 21 + 2.2 * 170 / 60 + 2.2 * 4.5 + 0.06 * 160) / 60
            self.assertAlmostEqual(c["energy_kwh"], energy, delta=0.05)
        self.assertEqual(reports()[NIGHTS]["cycles"], [])

    def test_the_programme_is_learned_and_recognised(self):
        with_templates = reports(templates=True)
        (tid,) = _REPORTS[True][1]
        template = _REPORTS[True][1][tid]
        self.assertEqual([round(p["power_w"], -2) for p in template if p["kind"] == HEAT], [1600, 2200])
        for i in range(NIGHTS):
            s = DAY0 + i * DAY + 22 * HOUR
            day, nxt = with_templates[i], with_templates[i + 1]
            for report in (day, nxt):
                acts = report["activations"]
                cycle = [a for a in acts if a.get("multiphase") and a["start"] < s + HOUR < a["end"]]
                self.assertEqual([a["signature"] for a in cycle], [tid], i)
                # its heatings and its bursts are in it, on both sides of midnight
                left = [
                    a
                    for a in acts
                    if not a.get("multiphase") and a["power_w"] >= 1000 and s <= a["start"] <= s + 160 * MIN
                ]
                self.assertEqual(left, [], i)


if __name__ == "__main__":
    unittest.main()
