"""Tests of the cycles whose low phases the curve does not show (#26, part 2):
heatings bridged into one candidate, the distance of the heating phases
alone (the skeleton), and the recognition of a validated template from its
heatings. Synthetic data only: an eco dishwasher programme whose pump draws a
few tens of watts, in busy evenings.

Run ``python3 tests/test_cycles_skeleton.py --eval [days] [seed]`` to print
the evaluation."""

from __future__ import annotations

import pathlib
import random
import statistics
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.cycles import (  # noqa: E402
    HEAT,
    MOTOR,
    Phase,
    attribute,
    distance,
    find_cycles,
    find_skeletons,
    skeleton,
    skeleton_distance,
)
from nilm_core.registry import cycle_templates, update  # noqa: E402
from synth import DAY0, Cycling, House, Steady  # noqa: E402
from synth_cycles import HOUR, MIN, distractors, eco_dishwasher, washing_machine  # noqa: E402

UTC_HOUR = lambda ts: int(ts // 3600) % 24  # noqa: E731
GRID = "sensor.grid_power"


def evening_loads(day0: float, rnd: random.Random) -> list:
    """A busy evening: a television, lights, a computer, a fridge."""
    return [
        Cycling(day0, day0 + 24 * HOUR, rnd.uniform(90, 130), 15 * MIN, 30 * MIN),
        Steady(
            day0 + rnd.uniform(18.5, 19.5) * HOUR, day0 + rnd.uniform(23, 24) * HOUR, rnd.uniform(90, 140)
        ),
        Steady(
            day0 + rnd.uniform(17.5, 18.5) * HOUR, day0 + rnd.uniform(22.5, 23.5) * HOUR, rnd.uniform(60, 180)
        ),
        Steady(day0 + rnd.uniform(20, 21) * HOUR, day0 + rnd.uniform(21.5, 22.5) * HOUR, rnd.uniform(40, 90)),
    ]


def eco_day(index: int, seed: int = 3, at: float | None = None, others=()):
    """``(house, day start, [cycles])``: an eco cycle (``at`` hours, else at a
    random hour on seven days out of ten), the usual loads of a day and a
    busy evening."""
    rnd = random.Random(seed * 1000 + index)
    day0 = DAY0 + index * 24 * HOUR
    cycles = []
    if at is not None or rnd.random() < 0.7:
        cycles.append(eco_dishwasher(day0 + (at if at is not None else rnd.uniform(8, 20.5)) * HOUR, rnd))
    loads = [*distractors(day0, rnd), *evening_loads(day0, rnd), *cycles, *others]
    house = House(base_w=rnd.uniform(200, 320), loads=loads, noise_w=15.0, seed=seed * 1000 + index)
    return house, day0, cycles


def run(house: House, day0: float, templates=None) -> dict:
    cfg = AnalysisConfig(grid_entity=GRID, cycle_templates=templates or {})
    hist = house.histories(day0 - 3 * HOUR, day0 + 24 * HOUR)
    return analyze(hist, cfg, day0, day0 + 24 * HOUR, local_hour=UTC_HOUR)


def heats(*spec) -> list[Phase]:
    """Phases from ``(kind, offset min, duration min, power W)``."""
    return [Phase(k, o * MIN, d * MIN, p) for k, o, d, p in spec]


ECO = heats(
    (MOTOR, 0, 14, 40), (HEAT, 14, 13, 2050), (MOTOR, 27, 80, 40), (HEAT, 107, 12, 2000), (MOTOR, 119, 25, 40)
)


def act(start_min: float, minutes: float, power: float, day0: float = DAY0) -> Activation:
    return Activation(start=day0 + start_min * MIN, end=day0 + (start_min + minutes) * MIN, power_w=power)


def flat(day0: float, hours: float = 24.0, w: float = 300.0) -> list[tuple[float, float]]:
    return [(day0 + i * 60.0, w) for i in range(int(hours * 60))]


def with_acts(pts: list[tuple[float, float]], acts: list[Activation]) -> list[tuple[float, float]]:
    return [(t, w + sum(a.power_w for a in acts if a.start <= t < a.end)) for t, w in pts]


_DATA: dict = {}


def dataset(days: int = 30, seed: int = 3) -> dict:
    """Eco days analysed without templates, the registry, then the days
    analysed again with every multi-phase template (cached)."""
    if (days, seed) in _DATA:
        return _DATA[(days, seed)]
    made = [eco_day(i, seed) for i in range(days)]
    summaries = {}
    for i, (house, day0, _) in enumerate(made):
        report = run(house, day0)
        report.pop("curve")
        summaries[f"2027-02-{i + 1:02d}" if i < 28 else f"2027-03-{i - 27:02d}"] = report
    registry = update(None, summaries, made[-1][1] + 24 * HOUR, local_hour=UTC_HOUR)
    templates = cycle_templates(registry, validated_only=False)
    reports = [run(house, day0, templates) for house, day0, _ in made]
    _DATA[(days, seed)] = out = {
        "made": made,
        "summaries": summaries,
        "registry": registry,
        "templates": templates,
        "reports": reports,
    }
    return out


def evaluate(days: int = 30, seed: int = 3) -> dict:
    """Candidates and recognised cycles against the true eco cycles: a
    candidate or a recognised cycle is right when it overlaps a true cycle
    by half of the shorter of the two; the energy of a recognised cycle
    against the cycle's own."""
    data = dataset(days, seed)

    def right(x: dict, truth) -> bool:
        ov = min(x["end"], truth.end) - max(x["start"], truth.start)
        return ov > 0.5 * min(x["end"] - x["start"], truth.end - truth.start)

    truths = [(i, c) for i, (_, _, cycles) in enumerate(data["made"]) for c in cycles]
    cands = [(i, c) for i, r in enumerate(data["summaries"].values()) for c in r["cycles"]]
    found = [(i, a) for i, r in enumerate(data["reports"]) for a in r["activations"] if a.get("multiphase")]
    skel = {(i, c["start"]) for i, r in enumerate(data["reports"]) for c in r["cycles"] if c.get("skeleton")}
    # the templates with a skeleton (the programme's): the others are what a
    # single heating and the loads around it make (an oven in a busy evening)
    programme = {tid for tid, t in data["templates"].items() if skeleton([Phase.from_dict(p) for p in t])}
    of_programme = [(i, a) for i, a in found if a["signature"] in programme]
    hits, errors = set(), []
    for i, a in found:
        t = next((c for j, c in truths if j == i and right(a, c)), None)
        if t is None or id(t) in hits:
            continue
        hits.add(id(t))
        e = a["power_w"] * (a["end"] - a["start"]) / 3.6e6
        errors.append((e - t.energy_kwh()) / t.energy_kwh())
    return {
        "days": days,
        "cycles": len(truths),
        "candidates": len(cands),
        "candidates_right": sum(any(j == i and right(c, t) for j, t in truths) for i, c in cands),
        "templates": len(data["templates"]),
        "recognised": len(found),
        "from_heatings": sum((i, a["start"]) in skel for i, a in found),
        "correct": len(hits),
        "precision": len(hits) / len(found) if found else 0.0,
        "precision_programme": (
            sum(any(j == i and right(a, t) for j, t in truths) for i, a in of_programme) / len(of_programme)
            if of_programme
            else 0.0
        ),
        "recall": len(hits) / len(truths) if truths else 0.0,
        "energy_error": statistics.median(abs(x) for x in errors) if errors else None,
        "energy_bias": statistics.mean(errors) if errors else None,
    }


class TestSkeletonDistance(unittest.TestCase):
    def test_skeleton(self):
        self.assertEqual(len(skeleton(ECO)), 2)
        self.assertEqual(skeleton(heats((MOTOR, 0, 10, 200), (HEAT, 10, 20, 2000))), [])
        many = heats(*[(HEAT, 10 * k, 5, 2200) for k in range(6)])
        self.assertEqual(skeleton(many), [], "a heater cycling on its thermostat is no skeleton")

    def test_low_phases_do_not_count(self):
        # the same programme, with the evening's loads counted as its low phases
        busy = heats(
            (MOTOR, 0, 14, 320), (HEAT, 14, 14, 2150), (MOTOR, 28, 80, 260), (HEAT, 108, 11, 2050),
            (MOTOR, 119, 55, 210),
        )  # fmt: skip
        self.assertLess(skeleton_distance(busy, ECO), 0.15)
        self.assertLess(distance(busy, ECO), 0.15)

    def test_delay_power_and_count_matter(self):
        late = heats((HEAT, 14, 13, 2050), (HEAT, 14 + 130, 12, 2000))
        self.assertGreater(skeleton_distance(late, ECO), 0.6)
        oven = heats((HEAT, 14, 13, 2900), (HEAT, 107, 12, 2900))
        self.assertGreater(skeleton_distance(oven, ECO), 0.4)
        three = heats((HEAT, 14, 13, 2050), (HEAT, 60, 10, 2000), (HEAT, 107, 12, 2000))
        self.assertEqual(skeleton_distance(three, ECO), float("inf"))


class TestBridgedCandidates(unittest.TestCase):
    def test_eco_cycle_is_one_candidate_in_a_busy_evening(self):
        house, day0, (cycle,) = eco_day(0, at=20.5)
        report = run(house, day0)
        heats_ = [p for p in cycle.phases if p[0] == "heat"]
        found = [
            c for c in report["cycles"] if c["start"] <= heats_[0][1] + 60 and c["end"] >= heats_[1][2] - 60
        ]
        self.assertEqual(len(found), 1, report["cycles"])
        c = found[0]
        self.assertEqual(sum(p["kind"] == HEAT for p in c["phases"]), 2)
        self.assertLess(c["start"], heats_[0][1])

    def test_heatings_of_other_powers_are_not_bridged(self):
        # a 2 kW heating, then a 2.9 kW oven an hour later: two candidates at most
        acts = [act(600, 13, 2000), act(690, 40, 2900)]
        pts = flat(DAY0)
        pts = [(t, w + sum(a.power_w for a in acts if a.start <= t < a.end) + 80) for t, w in pts]
        cycles = find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR)
        self.assertFalse(any(len([m for m in c.members if m.power_w > 1000]) == 2 for c in cycles))

    def test_single_heating_still_needs_low_activity(self):
        # one 2 kW heating of 20 minutes with nothing around it: a kettle-like
        # load is no cycle, nor is a lone heater
        acts = [act(600, 20, 2000)]
        pts = [(t, w + (2000 if acts[0].start <= t < acts[0].end else 0)) for t, w in flat(DAY0)]
        self.assertEqual(find_cycles(pts, 300.0, acts), [])


class TestInterleavedHeatings(unittest.TestCase):
    """#132: what heats at another power between a cycle's heatings, or over
    one of them, does not cut its chain."""

    H1, H2 = (600, 13, 2050), (600 + 93, 12, 2000)

    def find(self, *others, pump=0.0, until=730, **kw):
        acts = sorted([act(*self.H1), act(*self.H2), *others], key=lambda a: a.start)
        pts = with_acts(flat(DAY0), acts)
        if pump:
            pts = [(t, w + (pump if DAY0 + 586 * MIN <= t < DAY0 + until * MIN else 0)) for t, w in pts]
        return acts, find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR, **kw)

    def assert_eco(self, cycle, other=None):
        self.assertEqual(sorted(m.power_w for m in cycle.members), [2000, 2050])
        hs = [p for p in cycle.phases if p.kind == HEAT]
        self.assertEqual(len(hs), 2, cycle.phases)
        self.assertAlmostEqual(hs[1].offset_s - hs[0].offset_s, 93 * MIN, delta=MIN)
        for p in hs:
            self.assertAlmostEqual(p.power_w, 2000, delta=150)
        self.assertLess(skeleton_distance(cycle.phases, ECO), 0.2)
        if other is not None:
            self.assertFalse(any(m is other for m in cycle.members))

    def test_a_heating_of_another_power_between_them(self):
        # a towel rail: 1.5 kW for 30 minutes between the two heatings
        other = act(630, 30, 1500)
        _, (c,) = self.find(other)
        self.assert_eco(c, other)

    def test_a_heating_that_started_before_and_ends_between_them(self):
        # a car charging for two hours, from before the first heating
        other = act(550, 120, 7000)
        _, (c,) = self.find(other)
        self.assert_eco(c, other)
        self.assertGreaterEqual(c.start, DAY0 + 580 * MIN)

    def test_a_heating_over_the_first_one_and_another_between(self):
        car, rail = act(550, 120, 7000), act(630, 30, 1500)
        _, (c,) = self.find(car, rail)
        self.assert_eco(c)

    def test_two_cycles_interleaved(self):
        # another appliance heating twice at 3 kW, each time after one of the heatings
        a, b = act(620, 15, 3000), act(720, 15, 3000)
        _, found = self.find(a, b)
        self.assertEqual(
            sorted(sorted(m.power_w for m in c.members) for c in found), [[2000, 2050], [3000, 3000]]
        )
        eco = next(c for c in found if c.members[0].power_w < 2500)
        self.assert_eco(eco)

    def test_the_other_heating_with_low_activity_is_a_candidate_too(self):
        # the pump is visible: the rail in it looks like a cycle of one heating,
        # which the two share (only one of them is recognised, see attribute)
        other = act(630, 30, 1500)
        _, found = self.find(other, pump=80.0)
        self.assertEqual(sorted(sorted(m.power_w for m in c.members) for c in found), [[1500], [2000, 2050]])
        self.assert_eco(next(c for c in found if len(c.members) == 2), other)

    def test_a_heating_of_the_same_power_between_them_is_chained(self):
        # nothing on the curve tells it from a third heating of the cycle (a limit)
        _, (c,) = self.find(act(650, 10, 2100))
        self.assertEqual(len(c.members), 3)

    def test_a_heating_after_the_last_one_still_bounds_the_cycle(self):
        # as before: another appliance starting after the cycle's last heating
        # ends it 20 minutes before (and the cycle does not take its low loads)
        other = act(740, 30, 1500)
        acts, found = self.find(other, pump=80.0, until=800)
        eco = next(c for c in found if len(c.members) == 2)
        self.assertEqual(eco.end, other.start - 20 * MIN)

    def test_chains_of_one_power_are_kept_apart(self):
        # the same programme twice, more than bridge_s apart, a rail between them
        later = [act(600 + 93 + 12 + 160, 13, 2050), act(600 + 93 + 12 + 160 + 93, 12, 2000)]
        _, found = self.find(*later, act(600 + 93 + 100, 30, 1500))
        two = [c for c in found if len(c.members) == 2]
        self.assertEqual(len(two), 2)
        self.assertLessEqual(two[0].end, two[1].start)

    def test_two_overlapping_cycles_do_not_count_the_shared_load_twice(self):
        other = act(630, 30, 1500)
        acts, found = self.find(other, pump=80.0)
        rail = heats((MOTOR, 0, 20, 80), (HEAT, 20, 30, 1500), (MOTOR, 50, 50, 80))
        out = attribute(found, acts, {"cycle-2000w": ECO, "cycle-1500w": rail})
        made = {a.signature: a for a in out if getattr(a, "multiphase", False)}
        self.assertEqual(sorted(made), ["cycle-1500w", "cycle-2000w"])
        self.assertEqual(len(out), 2, "the three heatings are absorbed")
        # minute by minute, the two take the heatings and at most the pump
        for k in range(586, 730):
            t = DAY0 + k * MIN + 1
            heat = sum(a.power_w for a in acts if a.start <= t < a.end)
            both = sum(c.power_at(t) for c in made.values())
            self.assertLessEqual(both, heat + 80.0 + 1.0, k)
        # the nearest to its template took the pump first; together, all of it once
        low = (
            sum(sum(c.profile) for c in made.values()) * 60 / 3.6e6
            - sum(a.power_w * a.duration_s for a in acts) / 3.6e6
        )
        self.assertAlmostEqual(low, 80.0 * 144 / 60 / 1000, delta=0.03)

    def test_learned_with_other_heatings_every_time(self):
        # a towel rail between the heatings and a car over the first one, every
        # time: the programme is learned, and recognised every time
        made = []
        for i in range(6):
            at = 8.0 + (i % 3) * 0.5  # in the morning: the evening's loads are another matter
            _, _, (cycle,) = eco_day(i, at=at)
            h1 = next(p for p in cycle.phases if p[0] == "heat")
            others = [
                Steady(h1[2] + 20 * MIN, h1[2] + 50 * MIN, 1500.0),
                Steady(h1[1] - 40 * MIN, h1[1] + 75 * MIN, 7000.0),
            ]
            made.append(eco_day(i, at=at, others=others))
        summaries = {}
        for i, (house, day0, _) in enumerate(made):
            report = run(house, day0)
            report.pop("curve")
            summaries[f"2027-02-{i + 1:02d}"] = report
        registry = update(None, summaries, made[-1][1] + 24 * HOUR, local_hour=UTC_HOUR)
        templates = cycle_templates(registry, validated_only=False)
        eco = [
            tid
            for tid, t in templates.items()
            if [1900 < p["power_w"] < 2500 for p in t if p["kind"] == HEAT] == [True, True]
        ]
        self.assertEqual(len(eco), 1, templates)
        sig = next(s for s in registry["signatures"] if s["id"] == eco[0])
        self.assertGreaterEqual(sig["count"], 5)
        for house, day0, (cycle,) in made:
            report = run(house, day0, {eco[0]: templates[eco[0]]})
            found = [a for a in report["activations"] if a.get("multiphase")]
            self.assertEqual(len(found), 1)
            e = found[0]["power_w"] * (found[0]["end"] - found[0]["start"]) / 3.6e6
            self.assertLess(abs(e - cycle.energy_kwh()) / cycle.energy_kwh(), 0.25)
            # the rail and the car keep their uses
            left = [a["power_w"] for a in report["activations"] if not a.get("multiphase")]
            self.assertTrue(any(1300 < w < 1700 for w in left) and any(w > 6000 for w in left), left)


class TestSkeletonRecognition(unittest.TestCase):
    def find(self, acts, templates=None, pts=None):
        pts = pts or flat(DAY0)
        return find_skeletons(
            pts, 300.0, acts, templates or {"cycle-2000w": ECO}, start=DAY0, end=DAY0 + 86400
        )

    def test_heatings_at_the_template_delay(self):
        acts = [act(600, 13, 2040), act(600 + 95, 12, 1990)]
        (c,) = self.find(acts, pts=with_acts(flat(DAY0), acts))
        self.assertEqual(c.template, "cycle-2000w")
        self.assertTrue(c.skeleton)
        self.assertEqual(c.start, DAY0 + (600 - 14) * MIN)
        self.assertEqual(c.end, DAY0 + (600 - 14 + 144) * MIN)
        self.assertEqual(len(c.members), 2)
        self.assertAlmostEqual(c.energy_kwh, (2040 * 13 + 1990 * 12) / 60 / 1000, delta=0.05)

    def test_wrong_delay_power_or_duration(self):
        self.assertEqual(self.find([act(600, 13, 2040), act(600 + 125, 12, 1990)]), [])
        self.assertEqual(self.find([act(600, 13, 2600), act(600 + 93, 12, 2600)]), [])
        self.assertEqual(self.find([act(600, 13, 2040), act(600 + 93, 4, 1990)]), [])
        self.assertEqual(self.find([act(600, 13, 2040)]), [], "both heatings are needed")

    def test_no_template_with_one_heating(self):
        single = heats((MOTOR, 0, 10, 300), (HEAT, 10, 20, 2000), (MOTOR, 30, 40, 300))
        self.assertEqual(self.find([act(600, 20, 2000)], {"cycle-2000w": single}), [])

    def test_fragments_and_a_kettle(self):
        # the first heating starts with a 1 kW step; a kettle boils during the second
        acts = [act(596, 3, 1000), act(600, 13, 2040), act(600 + 93, 12, 1990), act(600 + 97, 3, 2100)]
        (c,) = self.find(acts)
        self.assertEqual(sorted(m.power_w for m in c.members), [1000, 1990, 2040])

    def test_low_phases_capped_by_the_template(self):
        # 400 W of other loads all along: the cycle takes at most its pump
        acts = [act(600, 13, 2040), act(600 + 93, 12, 1990)]
        pts = [(t, w + (400 if DAY0 + 590 * MIN <= t < DAY0 + 760 * MIN else 0)) for t, w in flat(DAY0)]
        (c,) = self.find(acts, pts=with_acts(pts, acts))
        heat_kwh = (2040 * 13 + 1990 * 12) / 60 / 1000
        # at most 1.5 times its 40 W pump over its 2 h 24
        self.assertLessEqual(c.energy_kwh, heat_kwh + 1.5 * 40 * 144 / 60 / 1000 + 0.01)
        self.assertGreaterEqual(c.energy_kwh, heat_kwh)

    def test_not_where_a_cycle_was_recognised(self):
        acts = [act(600, 13, 2040), act(600 + 93, 12, 1990)]
        done = act(590, 150, 600)
        done.multiphase = True
        self.assertEqual(self.find([*acts, done]), [])


class TestAnalysis(unittest.TestCase):
    def test_cycle_overlapped_by_a_washing_machine(self):
        # the eco cycle at 10:00, a washing machine heating between its two
        # heatings: recognised from its heatings, the machine left out
        rnd = random.Random(5)
        wm = washing_machine(DAY0 + 24 * HOUR + 10.6 * HOUR, rnd)
        house, day0, (cycle,) = eco_day(1, seed=4, at=10.0, others=[wm])
        report = run(house, day0, {"cycle-2000w": [p.to_dict() for p in ECO]})
        found = [a for a in report["activations"] if a.get("multiphase")]
        self.assertEqual(len(found), 1, found)
        a = found[0]
        self.assertLess(abs(a["start"] - cycle.start), 20 * MIN)
        e = a["power_w"] * (a["end"] - a["start"]) / 3.6e6
        self.assertLess(abs(e - cycle.energy_kwh()) / cycle.energy_kwh(), 0.15)
        # the machine's heating is still an activation of its own
        h = next(p for p in wm.phases if p[0] == "heat")
        self.assertTrue(
            any(
                x["start"] < h[2] and x["end"] > h[1] and x["power_w"] > 1500
                for x in report["activations"]
                if not x.get("multiphase")
            )
        )

    def test_nothing_changes_without_templates(self):
        house, day0, _ = eco_day(2, at=9.0)
        report = run(house, day0)
        self.assertFalse(any(a.get("multiphase") for a in report["activations"]))
        self.assertFalse(any(c.get("skeleton") for c in report["cycles"]))


class TestEvaluation(unittest.TestCase):
    def test_learned_and_recognised(self):
        r = evaluate(20, 3)
        self.assertGreaterEqual(r["templates"], 1)
        self.assertGreaterEqual(r["recall"], 0.75, r)
        # the programme's template is never recognised elsewhere; the other
        # recognised cycles are a template of an oven in the evening's loads
        self.assertGreaterEqual(r["precision_programme"], 0.95, r)
        self.assertGreaterEqual(r["precision"], 0.8, r)
        self.assertLess(r["energy_error"], 0.1, r)


if __name__ == "__main__":
    if "--eval" in sys.argv:
        args = [a for a in sys.argv[1:] if a != "--eval"]
        days = int(args[0]) if args else 30
        seeds = [int(args[1])] if len(args) > 1 else [3, 4, 5]
        for s in seeds:
            print(s, evaluate(days, s))
    else:
        unittest.main()
