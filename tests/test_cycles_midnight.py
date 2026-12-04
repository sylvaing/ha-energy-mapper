"""Tests of the cycles that run through midnight (#131): a delayed start in
off-peak hours puts the second heating of an eco programme after midnight.
The day of its start reports the cycle, once; the next day finds it in its
context and absorbs the heating it has after midnight; each day counts the
energy of its own hours. Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.cycles import (  # noqa: E402
    HEAT,
    CycleConfig,
    absorb,
    find_cycles,
    find_skeletons,
    own_uses,
)
from nilm_core.hourly import hourly_breakdown  # noqa: E402
from nilm_core.report import split_histories  # noqa: E402
from synth import DAY0, House, Steady  # noqa: E402
from synth_cycles import HOUR, MIN  # noqa: E402
from test_cycles_skeleton import ECO, GRID, UTC_HOUR, act, eco_day, flat, with_acts  # noqa: E402

DAY = 24 * HOUR
TID = "cycle-2000w"
TEMPLATES = {TID: [p.to_dict() for p in ECO]}
AHEAD = CycleConfig().lookahead_s


def run(house: House, day0: float, templates=None, ahead: float = AHEAD) -> dict:
    """The day analysed as the service does it: 3 hours of context, and
    ``ahead`` seconds after the day for the cycles."""
    cfg = AnalysisConfig(grid_entity=GRID, cycle_templates=templates or {})
    hist, after = split_histories(house.histories(day0 - 3 * HOUR, day0 + DAY + ahead), day0 + DAY)
    return analyze(hist, cfg, day0, day0 + DAY, local_hour=UTC_HOUR, ahead=after if ahead else None)


def stable(report: dict) -> dict:
    """The report without what changes from one run to the next."""
    out = {k: v for k, v in report.items() if k != "generated_at"}
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


def heatings(report: dict) -> list[dict]:
    return [a for a in report["activations"] if not a.get("multiphase") and a["power_w"] >= 1500]


def issue_house(at_h: float) -> House:
    """The house of the issue: nothing but a 30 W pump for 5 h 10 and two
    2.2 kW heatings of 15 minutes, 51 minutes and 2 h 33 after the start."""
    s = DAY0 + at_h * HOUR
    loads = [
        Steady(s, s + 310 * MIN, 30),
        Steady(s + 51 * MIN, s + 66 * MIN, 2200),
        Steady(s + 153 * MIN, s + 168 * MIN, 2200),
    ]
    return House(base_w=250, loads=loads, noise_w=15.0, seed=1)


class TestCandidateAcrossMidnight(unittest.TestCase):
    def test_reported_once_by_the_day_of_its_start(self):
        house = issue_house(22.0)
        day, nxt = run(house, DAY0), run(house, DAY0 + DAY)
        (c,) = day["cycles"]
        self.assertEqual(sum(p["kind"] == HEAT for p in c["phases"]), 2)
        self.assertLess(c["start"], DAY0 + DAY)
        self.assertGreater(c["end"], DAY0 + DAY)
        self.assertAlmostEqual(c["energy_kwh"], 2 * 2.2 * 0.25, delta=0.05)
        self.assertEqual(nxt["cycles"], [])
        self.assertEqual(day["end"], DAY0 + DAY)

    def test_not_found_without_the_hours_after(self):
        # what the analysis did before: one heating on each side, no candidate
        house = issue_house(22.0)
        self.assertEqual(run(house, DAY0, ahead=0)["cycles"], [])
        self.assertEqual(run(house, DAY0 + DAY, ahead=0)["cycles"], [])

    def test_a_cycle_in_the_day_is_unchanged(self):
        house = issue_house(14.0)
        self.assertEqual(stable(run(house, DAY0)), stable(run(house, DAY0, ahead=0)))
        (c,) = run(house, DAY0)["cycles"]
        self.assertEqual(sum(p["kind"] == HEAT for p in c["phases"]), 2)

    def test_busy_days_are_unchanged_but_their_cycles(self):
        # whatever the day: the hours after it only change its cycles
        for index in range(4):
            house, day0, _ = eco_day(index, seed=5)
            with_ahead, without = stable(run(house, day0)), stable(run(house, day0, ahead=0))
            for report in (with_ahead, without):
                report.pop("cycles")
            self.assertEqual(with_ahead, without, index)

    def test_partial_hours_after(self):
        # analysed half an hour after midnight: the second heating is not there yet
        house = issue_house(22.0)
        self.assertEqual(run(house, DAY0, ahead=1800)["cycles"], [])


class TestRecognisedAcrossMidnight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.house, cls.day0, (cls.cycle,) = eco_day(0, at=22.5)
        cls.day = run(cls.house, cls.day0, TEMPLATES)
        cls.nxt = run(cls.house, cls.day0 + DAY, TEMPLATES)

    def test_the_cycle_straddles(self):
        heats = [p for p in self.cycle.phases if p[0] == "heat"]
        self.assertLess(heats[0][2], self.day0 + DAY)
        self.assertGreater(heats[1][1], self.day0 + DAY)

    def test_one_cycle_reported_by_the_day_of_its_start(self):
        mine = [c for c in self.day["cycles"] if c["end"] > self.day0 + DAY]
        self.assertEqual(len(mine), 1, self.day["cycles"])
        self.assertEqual(mine[0]["template"], TID)
        self.assertEqual([c for c in self.nxt["cycles"] if c["start"] < self.day0 + DAY + 2 * HOUR], [])

    def test_recognised_on_both_days_and_no_heating_left(self):
        for report in (self.day, self.nxt):
            (a,) = [a for a in report["activations"] if a.get("multiphase")]
            self.assertEqual(a["signature"], TID)
            self.assertLess(abs(a["start"] - self.cycle.start), 20 * MIN)
            self.assertGreater(a["end"], self.day0 + DAY)
        late = self.day0 + 22 * HOUR
        self.assertEqual([a for a in heatings(self.day) if a["end"] > late], [])
        self.assertEqual([a for a in heatings(self.nxt) if a["start"] < late + 6 * HOUR], [])

    def test_energy_split_at_midnight_and_counted_once(self):
        before = self.day["energy_kwh"]["signatures"][TID]
        after = self.nxt["energy_kwh"]["signatures"][TID]
        self.assertGreater(before, 0.3)
        self.assertGreater(after, 0.3)
        true = self.cycle.energy_kwh()
        self.assertLess(abs(before + after - true) / true, 0.15, (before, after, true))
        # each day has its own hours of it: together, the cycle
        (a,) = [a for a in self.day["activations"] if a.get("multiphase")]
        whole = a["power_w"] * (a["end"] - a["start"]) / 3.6e6
        self.assertAlmostEqual(before + after, whole, delta=0.05)

    def test_one_use_in_the_hourly_statistics(self):
        sig = {"id": TID, "kind": "multiphase", "band": "cycle", "power_w": 2050, "phases": TEMPLATES[TID]}
        registry = {"signatures": [sig]}
        uses = [hourly_breakdown(r, registry)["uses"]["signatures"].get(TID, 0) for r in (self.day, self.nxt)]
        self.assertEqual(uses, [1, 0])


class TestCarried(unittest.TestCase):
    """``find_cycles`` and ``find_skeletons`` around the start and the end of a day."""

    def setUp(self):
        # heatings at 23:00 and 00:35, on a curve from 21:00 to 04:00 the next day
        self.acts = [act(23 * 60, 13, 2040), act(23 * 60 + 95, 12, 1990)]
        pts = [(DAY0 + 21 * HOUR + i * 60.0, 300.0) for i in range(31 * 60 - 21 * 60 + 4 * 60)]
        self.pts = with_acts(pts, self.acts)

    def test_candidate(self):
        (c,) = find_cycles(self.pts, 300.0, self.acts, start=DAY0, end=DAY0 + DAY)
        self.assertFalse(c.carried)
        self.assertEqual(len(c.members), 2)
        # the next day: its own cycles only, or with those it carries
        self.assertEqual(find_cycles(self.pts, 300.0, self.acts, start=DAY0 + DAY, end=DAY0 + 2 * DAY), [])
        (c,) = find_cycles(self.pts, 300.0, self.acts, start=DAY0 + DAY, end=DAY0 + 2 * DAY, carried=True)
        self.assertTrue(c.carried)
        self.assertNotIn("carried", c.to_dict())

    def test_a_cycle_over_before_the_day_is_not_carried(self):
        acts = [act(21.5 * 60, 13, 2040), act(21.5 * 60 + 95, 12, 1990)]
        pts = with_acts(flat(DAY0, 30), acts)
        self.assertEqual(len(find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + DAY)), 1)
        self.assertEqual(
            find_cycles(pts, 300.0, acts, start=DAY0 + DAY, end=DAY0 + 2 * DAY, carried=True), []
        )

    def test_skeleton(self):
        templates = {TID: ECO}
        (c,) = find_skeletons(self.pts, 300.0, self.acts, templates, start=DAY0, end=DAY0 + DAY)
        self.assertFalse(c.carried)
        self.assertEqual(c.end, DAY0 + (23 * 60 - 14 + 144) * MIN)
        nxt = (DAY0 + DAY, DAY0 + 2 * DAY)
        self.assertEqual(find_skeletons(self.pts, 300.0, self.acts, templates, start=nxt[0], end=nxt[1]), [])
        (c,) = find_skeletons(self.pts, 300.0, self.acts, templates, start=nxt[0], end=nxt[1], carried=True)
        self.assertTrue(c.carried)
        self.assertEqual(len(c.members), 2)

    def test_template_longer_than_the_curve(self):
        # both heatings before midnight, the end of the template after the last
        # reading: the cycle is found on what there is (it used to fail)
        acts = [act(22 * 60, 13, 2040), act(22 * 60 + 95, 12, 1990)]
        (c,) = find_skeletons(
            with_acts(flat(DAY0), acts), 300.0, acts, {TID: ECO}, start=DAY0, end=DAY0 + DAY
        )
        self.assertGreater(c.end, DAY0 + DAY)
        self.assertAlmostEqual(c.energy_kwh, (2040 * 13 + 1990 * 12) / 60 / 1000, delta=0.05)

    def test_own_uses(self):
        # the day's uses: a kettle, the first heating; the curve read further
        # has them (the same objects), the second heating and a use of the night
        kettle, first = act(600, 3, 2100), act(23 * 60, 13, 2040)
        second, night = act(23 * 60 + 95, 12, 1990), act(24 * 60 + 180, 30, 900)
        cut = act(23 * 60 + 50, 5, 500)  # the day paired it, the curve read further did not
        view = [kettle, first, second, night]
        (c,) = find_skeletons(self.pts, 300.0, view, {TID: ECO}, start=DAY0, end=DAY0 + DAY)
        every = absorb([c], view)
        out = own_uses(every, [kettle, first, cut], view)
        self.assertEqual([a.start for a in out if not getattr(a, "multiphase", False)], [kettle.start])
        self.assertEqual(sum(getattr(a, "multiphase", False) for a in out), 1)
        # without a recognised cycle the day keeps its own uses, all of them
        out = own_uses(view, [kettle, first, cut], view)
        self.assertEqual(sorted(a.start for a in out), sorted(a.start for a in (kettle, first, cut)))


if __name__ == "__main__":
    unittest.main()
