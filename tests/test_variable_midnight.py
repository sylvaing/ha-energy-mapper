"""Tests of the blocks of variable power that run through midnight (#163):
a heat pump's night block used to be a stub on the day of its start and a
second, whole, block on the next day. The day of its start reports it, once
and whole, with the hours read after the day (the look-ahead of the cycles,
#131); the next day finds it in its context as a ``carried`` block, which
gives that day the energy of its own hours and is no use of it.
Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.cycles import CycleConfig  # noqa: E402
from nilm_core.hourly import hourly_breakdown  # noqa: E402
from nilm_core.known import KnownLoad  # noqa: E402
from nilm_core.registry import update  # noqa: E402
from nilm_core.report import split_histories  # noqa: E402
from nilm_core.variable import find_blocks, left_over  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady  # noqa: E402

GRID = "sensor.grid_power"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
MIN = 60.0
DAY = 24 * HOUR
AHEAD = CycleConfig().lookahead_s
MIDNIGHT = DAY0 + DAY


def night_block(start: float, duration_s: float, level: float = 1100.0) -> Shaped:
    """A heat pump's block: a ramp of two minutes, a power that modulates
    between 0.8 and 1.2 x ``level`` every 20 minutes, a step at the end."""
    pts = [(0.0, 0.0), (120.0, level)]
    x, k = 120.0, 0
    while x + 1200 < duration_s:
        x += 1200
        k += 1
        pts.append((x, level * (1.2 if k % 2 else 0.8)))
    pts += [(duration_s, level), (duration_s + 1, 0.0)]
    return Shaped(start, pts)


def run(house: House, day0: float, ahead: float = AHEAD, **cfg) -> dict:
    """The day analysed as the service does it: 3 hours of context, and
    ``ahead`` seconds after the day."""
    config = AnalysisConfig(grid_entity=GRID, **{"variable_blocks": True, **cfg})
    hist, after = split_histories(house.histories(day0 - 3 * HOUR, day0 + DAY + ahead), day0 + DAY)
    return analyze(hist, config, day0, day0 + DAY, local_hour=UTC_HOUR, ahead=after if ahead else None)


def blocks(report: dict) -> list[dict]:
    return [a for a in report["activations"] if a.get("variable")]


def energy_of(a: dict) -> float:
    return a["power_w"] * a["duty"] * (a["end"] - a["start"]) / 3.6e6


def in_blocks(report: dict) -> float:
    """What the day's curve gives the blocks, kWh."""
    ids = {a["signature"] for a in blocks(report)}
    return sum(v for k, v in report["energy_kwh"]["signatures"].items() if k in ids)


def stable(report: dict) -> dict:
    out = {k: v for k, v in report.items() if k != "generated_at"}
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


class ThroughMidnightTest(unittest.TestCase):
    """A block from 23:00 to 01:30: one use, of the day it started."""

    @classmethod
    def setUpClass(cls):
        cls.hp = night_block(MIDNIGHT - HOUR, 2.5 * HOUR)
        cls.house = House(base_w=200, loads=[cls.hp], noise_w=10)
        cls.day = run(cls.house, DAY0)
        cls.nxt = run(cls.house, MIDNIGHT)

    def test_the_day_of_the_start_reports_it_whole(self):
        (b,) = blocks(self.day)
        self.assertNotIn("carried", b)
        self.assertAlmostEqual(b["start"], self.hp.start, delta=2 * MIN)
        self.assertAlmostEqual(b["end"], self.hp.end, delta=2 * MIN)
        self.assertAlmostEqual(energy_of(b), self.hp.energy_kwh(), delta=0.05 * self.hp.energy_kwh())

    def test_the_next_day_carries_it(self):
        (b,) = blocks(self.nxt)
        self.assertIs(b["carried"], True)
        self.assertAlmostEqual(b["start"], self.hp.start, delta=2 * MIN)
        self.assertAlmostEqual(b["end"], self.hp.end, delta=2 * MIN)

    def test_the_energy_is_split_at_midnight(self):
        before = sum(self.hp.power_at(self.hp.start + k * 10.0) for k in range(360)) * 10 / 3.6e6
        after = self.hp.energy_kwh() - before
        self.assertAlmostEqual(in_blocks(self.day), before, delta=0.07 * before)
        self.assertAlmostEqual(in_blocks(self.nxt), after, delta=0.07 * after)

    def test_one_use_in_the_statistics_and_the_registry(self):
        summaries = {"2027-01-01": dict(self.day), "2027-01-02": dict(self.nxt)}
        registry = update(None, summaries, MIDNIGHT + DAY, local_hour=UTC_HOUR)
        (sig,) = [s for s in registry["signatures"] if s["kind"] == "variable"]
        self.assertEqual(sig["count"], 1)
        self.assertEqual(len(sig["occurrences"]), 1)
        self.assertAlmostEqual(sig["occurrences"][0][0], self.hp.start, delta=2 * MIN)
        hours = [hourly_breakdown(r, registry) for r in (self.day, self.nxt)]
        self.assertEqual([h["uses"]["signatures"].get(sig["id"], 0) for h in hours], [1, 0])
        # the next day's hours still have its energy, under the same signature
        self.assertGreater(hours[1]["energy_kwh"]["signatures"][sig["id"]], 1.0)

    def test_without_the_hours_after_the_day(self):
        """A day analysed before they are recorded: the block as far as the
        day goes (it is analysed again later, #131)."""
        (b,) = blocks(run(self.house, DAY0, ahead=0))
        self.assertNotIn("carried", b)
        self.assertAlmostEqual(b["end"], MIDNIGHT, delta=2 * MIN)

    def test_as_far_as_the_hours_read(self):
        (b,) = blocks(run(self.house, DAY0, ahead=HOUR))
        self.assertAlmostEqual(b["end"], MIDNIGHT + HOUR, delta=2 * MIN)


class AroundMidnightTest(unittest.TestCase):
    def test_a_block_that_starts_just_before_midnight(self):
        """Ten minutes before midnight: too short for a block on the day
        alone, no use of the next day; found whole with the hours after."""
        hp = night_block(MIDNIGHT - 10 * MIN, 1.5 * HOUR)
        house = House(base_w=200, loads=[hp], noise_w=10)
        self.assertEqual(blocks(run(house, DAY0, ahead=0)), [])
        (b,) = blocks(run(house, DAY0))
        self.assertAlmostEqual(b["start"], hp.start, delta=2 * MIN)
        self.assertAlmostEqual(b["end"], hp.end, delta=2 * MIN)
        self.assertEqual([a.get("carried") for a in blocks(run(house, MIDNIGHT))], [True])

    def test_a_block_that_starts_after_midnight_is_the_next_day_s(self):
        hp = night_block(MIDNIGHT + 10 * MIN, 1.5 * HOUR)
        house = House(base_w=200, loads=[hp], noise_w=10)
        self.assertEqual(blocks(run(house, DAY0)), [])
        (b,) = blocks(run(house, MIDNIGHT))
        self.assertNotIn("carried", b)

    def test_a_use_after_midnight_does_not_carry_the_block_on(self):
        """The block ends at 00:20 and a 2 kW water heater starts two
        minutes later: the hours after the day have that use, and the block
        ends where it ends."""
        hp = night_block(MIDNIGHT - HOUR, HOUR + 20 * MIN)
        heater = Steady(hp.end + 2 * MIN, hp.end + 62 * MIN, 2000.0)
        house = House(base_w=200, loads=[hp, heater], noise_w=10)
        (b,) = blocks(run(house, DAY0))
        self.assertAlmostEqual(b["end"], hp.end, delta=3 * MIN)
        self.assertLess(b["max_w"], 1.3 * 1.2 * 1100)
        self.assertAlmostEqual(energy_of(b), hp.energy_kwh(), delta=0.07 * hp.energy_kwh())

    def test_a_steady_use_through_midnight_is_no_block(self):
        """A 2 kW heater from 23:30 to 00:30 is a pair of the next day (as
        any use running through midnight): the day of its start, which sees
        it paired in the hours after it, makes no block of its first half
        hour (it did, a stub, without those hours)."""
        house = House(
            base_w=200, loads=[Steady(MIDNIGHT - 30 * MIN, MIDNIGHT + 30 * MIN, 2000.0)], noise_w=10
        )
        self.assertEqual(len(blocks(run(house, DAY0, ahead=0))), 1)
        self.assertEqual(blocks(run(house, DAY0)), [])
        nxt = run(house, MIDNIGHT)
        self.assertEqual(blocks(nxt), [])
        self.assertEqual(len([a for a in nxt["activations"] if a["power_w"] > 1500]), 1)

    def test_nothing_else_changes(self):
        """Away from midnight the hours after the day change nothing; and
        without the option the report is the same with and without them."""
        loads = [
            night_block(DAY0 + 3 * HOUR, 1.5 * HOUR),
            Steady(DAY0 + 12 * HOUR, DAY0 + 12.5 * HOUR, 2000.0),
            night_block(DAY0 + 20 * HOUR, HOUR, level=800.0),
        ]
        house = House(base_w=200, loads=loads, noise_w=10)
        with_ahead = run(house, DAY0)
        self.assertEqual(len(blocks(with_ahead)), 2)
        self.assertEqual(stable(with_ahead), stable(run(house, DAY0, ahead=0)))
        through = House(base_w=200, loads=[night_block(MIDNIGHT - HOUR, 2.5 * HOUR)], noise_w=10)
        self.assertEqual(
            stable(run(through, DAY0, variable_blocks=False)),
            stable(run(through, DAY0, ahead=0, variable_blocks=False)),
        )


class FindBlocksTest(unittest.TestCase):
    """``find_blocks`` with the curve going on after the period."""

    def curve(self, loads, t0, t1):
        house = House(base_w=200, loads=loads, noise_w=0)
        return [(t, house.consumption_at(t)) for t in (t0 + k * 10.0 for k in range(int((t1 - t0) // 10)))]

    def test_carried_is_about_the_start(self):
        hp = night_block(MIDNIGHT - HOUR, 2.5 * HOUR)
        points = self.curve([hp], MIDNIGHT - 3 * HOUR, MIDNIGHT + 6 * HOUR)
        (b,) = find_blocks(points, 300.0, start=MIDNIGHT, end=MIDNIGHT + DAY)
        self.assertTrue(b.carried)
        (b,) = find_blocks(points, 300.0, start=DAY0, end=MIDNIGHT)
        self.assertFalse(b.carried)
        (b,) = find_blocks(points, 300.0)
        self.assertFalse(b.carried)

    def test_the_loads_of_the_hours_after(self):
        """A switched load that comes on after the period is taken out from
        the end of the period on, and only from there."""
        hp = night_block(MIDNIGHT - HOUR, HOUR + 20 * MIN)
        relay = Steady(hp.end + 2 * MIN, hp.end + 62 * MIN, 2000.0)
        before = self.curve([hp, relay], MIDNIGHT - 3 * HOUR, MIDNIGHT)
        after = self.curve([hp, relay], MIDNIGHT, MIDNIGHT + 4 * HOUR)
        load = KnownLoad("Relay", "switch.relay", 2000.0, [(relay.start, relay.end)], 2, 2)
        (alone,) = find_blocks(before, 300.0, start=DAY0, end=MIDNIGHT, ahead=(after, [], []))
        self.assertAlmostEqual(alone.end, relay.end, delta=2 * MIN)  # nothing explains the relay
        (b,) = find_blocks(before, 300.0, start=DAY0, end=MIDNIGHT, ahead=(after, [], [load]))
        self.assertAlmostEqual(b.end, hp.end, delta=2 * MIN)
        # the loads of the hours after claim nothing before them
        early = KnownLoad("Early", "switch.early", 1000.0, [(hp.start, hp.end)], 2, 2)
        t0, free = left_over(before + after, res=60.0, base_w=200.0, later=(MIDNIGHT, [early]))
        at = lambda ts: free[int((ts - t0) // 60)]  # noqa: E731
        self.assertGreater(at(MIDNIGHT - 30 * MIN), 900.0)
        self.assertLess(at(MIDNIGHT + 10 * MIN), 500.0)


if __name__ == "__main__":
    unittest.main()
