"""Long small uses and midnight (#220): a use of about 100 W that is on at
the end of the day is found whole by the day of its start, on the hours
read after the day (the look-ahead of the cycles, #131); the next day,
which finds it again in its context, only carries its energy. Synthetic
days only (no real data)."""

from __future__ import annotations

import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core import small as sm  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.cycles import CycleConfig  # noqa: E402
from nilm_core.hourly import hourly_breakdown  # noqa: E402
from nilm_core.registry import small_models  # noqa: E402
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.report import split_histories  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from storage import summary_of  # noqa: E402
from synth import DAY0, HOUR, Compressor, Steady  # noqa: E402

GRID = "sensor.grid_power"
MIN = 60.0
DAY = 24 * HOUR
AHEAD = CycleConfig().lookahead_s
MIDNIGHT = DAY0 + DAY
HOUR_OF = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731


def fridge() -> Compressor:
    """About 95 W, 9 minutes every 43, through the days of a test."""
    return Compressor(DAY0 - 3 * HOUR, DAY0 + 3 * DAY, 100, 90, 540, 2040, seed=1)


def tv(at: float, hours: float, power: float = 100.0) -> Steady:
    """A steady load that starts ``at`` hours after the first midnight."""
    return Steady(DAY0 + at * HOUR, DAY0 + (at + hours) * HOUR, power)


def history(loads: list, start: float, end: float, seed: int = 11) -> dict:
    """The grid meter from ``start`` to ``end``: 250 W, a noise of 4 W, the
    ``loads``, a reading every 10 s. The noise of a reading depends on its
    time only: two histories agree where they overlap."""
    rows, t = [], start
    while t < end:
        noise = random.Random(seed * 1_000_003 + int(t)).gauss(0, 4.0)
        rows.append((t, f"{250.0 + sum(x.power_at(t) for x in loads) + noise:.1f}"))
        t += 10.0
    return {GRID: rows}


def run(loads: list, day: int = 0, ahead: float = AHEAD, **cfg) -> dict:
    """The day analysed as the service does it: 3 hours of context, and
    ``ahead`` seconds after the day."""
    day0 = DAY0 + day * DAY
    config = AnalysisConfig(grid_entity=GRID, adaptive_threshold=True, cold_appliances=True, **cfg)
    hist, after = split_histories(history(loads, day0 - 3 * HOUR, day0 + DAY + ahead), day0 + DAY)
    return analyze(hist, config, day0, day0 + DAY, local_hour=HOUR_OF, ahead=after if ahead else None)


def long_uses(report: dict) -> list[dict]:
    return [u for u in report["small_uses"] if u.get("long")]


def stable(report: dict) -> dict:
    out = dict(report)
    out.pop("generated_at")
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


class OnAtMidnightTest(unittest.TestCase):
    """22:30 to 01:30: an hour and a half on each side."""

    @classmethod
    def setUpClass(cls):
        cls.loads = [fridge(), tv(22.5, 3)]
        cls.first = run(cls.loads, 0)
        cls.second = run(cls.loads, 1)

    def test_the_day_of_its_start_finds_it_whole(self):
        (use,) = long_uses(self.first)
        self.assertAlmostEqual(use["start"], DAY0 + 22.5 * HOUR, delta=MIN)
        self.assertAlmostEqual(use["end"], MIDNIGHT + 1.5 * HOUR, delta=MIN)
        self.assertAlmostEqual(use["power_w"], 100, delta=10)
        self.assertEqual((use["how"], use["on"], use["off"]), ("detected", "detected", "detected"))
        self.assertNotIn("carried", use)

    def test_the_next_day_carries_it(self):
        (use,) = long_uses(self.second)
        self.assertAlmostEqual(use["start"], DAY0 + 22.5 * HOUR, delta=MIN)
        self.assertAlmostEqual(use["end"], MIDNIGHT + 1.5 * HOUR, delta=MIN)
        self.assertIs(use["carried"], True)

    def test_without_the_hours_after_the_day_it_is_not_found(self):
        """As before: the day of its start does not see its end. The
        service analyses that day again once those hours are recorded."""
        self.assertEqual(long_uses(run(self.loads, 0, ahead=0)), [])

    def test_with_too_little_of_them_either(self):
        """An hour after midnight is read: the use has not ended there."""
        self.assertEqual(long_uses(run(self.loads, 0, ahead=HOUR)), [])

    def test_its_steps_make_nothing_else(self):
        for report in (self.first, self.second):
            self.assertEqual([u for u in report["small_uses"] if not u.get("long")], [])

    def test_the_cold_appliance_is_followed_as_without_it(self):
        alone = run([fridge()], 0)
        for report in (self.first, alone):
            (track,) = report["cold"]
            self.assertAlmostEqual(track["power_w"], 95, delta=8)
        self.assertEqual(len(self.first["cold"][0]["cycles"]), len(alone["cold"][0]["cycles"]))

    def test_the_same_analysis_twice_gives_the_same_report(self):
        self.assertEqual(stable(run(self.loads, 0)), stable(self.first))
        self.assertEqual(stable(run(self.loads, 1)), stable(self.second))


class CountedOnceTest(unittest.TestCase):
    """The use is one use, of the day of its start, and its energy is
    shared between the two days."""

    @classmethod
    def setUpClass(cls):
        # four evenings make the signature; on the fifth the use runs through midnight
        cls.loads = [fridge(), *(tv(24 * d + 19, 2) for d in range(4)), tv(4 * 24 + 22.5, 3)]
        cls.reports, registry = {}, None
        for d in range(6):
            day = f"2027-01-{15 + d:02d}"
            cls.reports[day] = run(cls.loads, d, small_models=small_models(registry))
            cls.reports[day]["day"] = day
            registry = update_registry(
                registry,
                {k: summary_of(r) for k, r in cls.reports.items()},
                DAY0 + (d + 1) * DAY,
                local_hour=HOUR_OF,
            )
        cls.registry = registry
        cls.days = sorted(cls.reports)

    def small(self, report: dict) -> list[dict]:
        return [a for a in report["activations"] if a.get("small")]

    def test_it_is_an_activation_of_both_days_and_carried_on_the_second(self):
        (first,) = self.small(self.reports[self.days[4]])
        (second,) = self.small(self.reports[self.days[5]])
        self.assertNotIn("carried", first)
        self.assertIs(second["carried"], True)
        self.assertEqual((first["start"], first["end"]), (second["start"], second["end"]))
        self.assertAlmostEqual(first["end"] - first["start"], 3 * HOUR, delta=2 * MIN)

    def test_the_registry_counts_one_use(self):
        (sig,) = [s for s in self.registry["signatures"] if s["kind"] == "small"]
        self.assertEqual((sig["count"], sig["days_seen"]), (5, 5))
        self.assertEqual(len(sig["occurrences"]), 5)

    def test_the_energy_is_split_at_midnight(self):
        shares = []
        for day in self.days[4:]:
            report = self.reports[day]
            (daily,) = [s for s in report["signatures"] if s["kind"] == "small"]
            shares.append(report["energy_kwh"]["signatures"][daily["id"]])
        self.assertAlmostEqual(shares[0], 0.15, delta=0.02)
        self.assertAlmostEqual(shares[1], 0.15, delta=0.02)
        self.assertAlmostEqual(sum(shares), 0.30, delta=0.03)
        # ... and each day's split still adds up to what the house drew
        for day in self.days[4:]:
            e = self.reports[day]["energy_kwh"]
            parts = e["base"] + e["other"] + e["submetered"] + sum(e["known"].values())
            parts += sum(e["signatures"].values())
            self.assertAlmostEqual(parts, e["house"], delta=0.02)

    def test_the_hours_count_it_on_the_day_of_its_start(self):
        rid = next(s["id"] for s in self.registry["signatures"] if s["kind"] == "small")
        first = hourly_breakdown(self.reports[self.days[4]], self.registry)
        second = hourly_breakdown(self.reports[self.days[5]], self.registry)
        self.assertEqual(first["uses"]["signatures"].get(rid), 1)
        self.assertFalse(second["uses"]["signatures"].get(rid))
        self.assertAlmostEqual(second["energy_kwh"]["signatures"][rid], 0.15, delta=0.02)


class AroundTheEndOfTheDayTest(unittest.TestCase):
    def test_a_use_that_stops_before_midnight_is_read_on_the_day_alone(self):
        """21:30 to 23:40: it is not on at midnight, and the day finds it
        on its own curve, with or without the hours after it."""
        loads = [fridge(), tv(21.5, 2 + 10 / 60)]
        (use,) = long_uses(run(loads, 0))
        self.assertAlmostEqual(use["end"], MIDNIGHT - 20 * MIN, delta=MIN)
        self.assertEqual(stable(run(loads, 0)), stable(run(loads, 0, ahead=0)))
        self.assertEqual(long_uses(run(loads, 1)), [])

    def test_a_use_that_starts_after_midnight_is_the_next_day_s(self):
        loads = [fridge(), tv(24.5, 2)]
        self.assertEqual(long_uses(run(loads, 0)), [])
        (use,) = long_uses(run(loads, 1))
        self.assertNotIn("carried", use)

    def test_a_use_that_began_before_the_context_of_the_next_day(self):
        """19:00 to 01:00: the day of its start finds it whole; the next
        day reads from 21:00 and does not see its start, so the hour
        after midnight is not found there (the limit of the cycles and of
        the blocks of variable power)."""
        loads = [fridge(), tv(19, 6)]
        (use,) = long_uses(run(loads, 0))
        self.assertAlmostEqual(use["start"], DAY0 + 19 * HOUR, delta=MIN)
        self.assertAlmostEqual(use["end"], MIDNIGHT + HOUR, delta=MIN)
        self.assertEqual(long_uses(run(loads, 1)), [])

    def test_a_use_that_ends_after_the_hours_read_is_the_next_day_s(self):
        """22:00 to 04:30: the day of its start reads up to 04:20 and
        does not see its end; the next day finds it in its context, and
        it is its use, as before."""
        loads = [fridge(), tv(22, 6.5)]
        self.assertEqual(long_uses(run(loads, 0)), [])
        (use,) = long_uses(run(loads, 1))
        self.assertNotIn("carried", use)
        self.assertAlmostEqual(use["end"] - use["start"], 6.5 * HOUR, delta=2 * MIN)

    def test_the_two_days_agree_at_the_end_of_the_hours_read(self):
        """A use is the first day's when the half hour after it is in the
        hours that day reads, else the second day's: never both, never
        neither."""
        for hours in (5.4, 5.6, 5.8, 6.0, 6.2):  # ends 03:24 to 04:12; the limit is 03:49
            loads = [fridge(), tv(22, hours)]
            first = long_uses(run(loads, 0))
            second = [u for u in long_uses(run(loads, 1)) if not u.get("carried")]
            self.assertEqual(len(first) + len(second), 1, hours)

    def test_away_from_midnight_the_hours_after_the_day_change_nothing(self):
        loads = [fridge(), tv(13, 1.5), tv(19, 3)]
        with_ahead = run(loads, 0)
        self.assertEqual(len(long_uses(with_ahead)), 2)
        self.assertEqual(stable(with_ahead), stable(run(loads, 0, ahead=0)))

    def test_without_the_adaptive_threshold_nothing_changes(self):
        loads = [fridge(), tv(22.5, 3)]
        day0 = DAY0
        hist, after = split_histories(history(loads, day0 - 3 * HOUR, day0 + DAY + AHEAD), day0 + DAY)
        config = AnalysisConfig(grid_entity=GRID)
        with_ahead = analyze(hist, config, day0, day0 + DAY, local_hour=HOUR_OF, ahead=after)
        without = analyze(hist, config, day0, day0 + DAY, local_hour=HOUR_OF)
        self.assertNotIn("small_uses", with_ahead)
        self.assertEqual(stable(with_ahead), stable(without))


class OneStepTest(unittest.TestCase):
    """The end the level gives may be after midnight too."""

    def test_an_off_step_hidden_by_a_big_load_after_midnight(self):
        # a heater stops with the use, ten minutes after it started: one step of 2.1 kW
        heater = Steady(MIDNIGHT + HOUR - 10 * MIN, MIDNIGHT + HOUR, 2000.0)
        (use,) = long_uses(run([fridge(), tv(22.5, 2.5), heater], 0))
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "detected", "level"))
        self.assertAlmostEqual(use["start"], DAY0 + 22.5 * HOUR, delta=MIN)
        self.assertGreaterEqual(use["end"], MIDNIGHT + HOUR - 13 * MIN)
        self.assertLessEqual(use["end"], MIDNIGHT + HOUR)

    def test_a_use_whose_on_step_was_not_seen_is_the_next_day_s(self):
        """A heater starts with the use and stops ten minutes later: one
        step of 2.1 kW, no on-step of 100 W. Followed back from its
        off-step, which is the next day's, it is that day's use, as
        before: the day of its start makes a use on at midnight from its
        on-step only."""
        heater = Steady(DAY0 + 22.5 * HOUR, DAY0 + 22.5 * HOUR + 10 * MIN, 2000.0)
        loads = [fridge(), tv(22.5, 2.5), heater]
        self.assertEqual(long_uses(run(loads, 0)), [])
        (use,) = long_uses(run(loads, 1))
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "level", "detected"))
        self.assertNotIn("carried", use)
        self.assertAlmostEqual(use["end"], MIDNIGHT + HOUR, delta=MIN)


class RuleTest(unittest.TestCase):
    def use(self, start: float, end: float) -> Activation:
        return Activation(start=start, end=end, power_w=100.0, small=True, ends=(sm.DETECTED, sm.LEVEL))

    def test_what_the_day_before_can_show(self):
        cfg = sm.SMALL
        limit = MIDNIGHT + AHEAD - cfg.ref_s - cfg.guard_s
        self.assertEqual(sm.ends_by(MIDNIGHT + AHEAD), limit)
        self.assertTrue(sm.carried(self.use(MIDNIGHT - HOUR, limit), MIDNIGHT, AHEAD))
        self.assertFalse(sm.carried(self.use(MIDNIGHT - HOUR, limit + 1), MIDNIGHT, AHEAD))
        self.assertFalse(sm.carried(self.use(MIDNIGHT, MIDNIGHT + HOUR), MIDNIGHT, AHEAD))
        short = Activation(start=MIDNIGHT - HOUR, end=MIDNIGHT + HOUR, power_w=100.0)
        self.assertFalse(sm.carried(short, MIDNIGHT, AHEAD))
        # one whose on-step was not seen is the use of the day of its off-step
        unseen = self.use(MIDNIGHT - HOUR, limit)
        unseen.ends = (sm.LEVEL, sm.DETECTED)
        self.assertFalse(sm.carried(unseen, MIDNIGHT, AHEAD))

    def test_only_the_uses_the_day_could_not_show_are_looked_for(self):
        """On a level raised twice, in the afternoon and through midnight,
        the late search makes the second use only, and leaves the steps
        of the first free."""
        t0 = MIDNIGHT - 12 * HOUR
        spans = [(MIDNIGHT - 9 * HOUR, MIDNIGHT - 7 * HOUR), (MIDNIGHT - HOUR, MIDNIGHT + HOUR)]
        points = [
            (t0 + 10.0 * k, 250.0 + 100.0 * any(a <= t0 + 10.0 * k < b for a, b in spans))
            for k in range(int(16 * HOUR / 10))
        ]
        steps = [Step(t, d, 0.0, 0.0, low=True) for a, b in spans for t, d in ((a, 100.0), (b, -100.0))]
        level = sm.level_of(points)
        (use,) = sm.late_uses(steps, level, MIDNIGHT, points[-1][0])
        self.assertEqual((use.start, use.end), spans[1])
        self.assertEqual([s.used for s in steps], [False, False, True, True])
        # ... not from its off-step alone: that use is the next day's
        for s in steps:
            s.used = False
        self.assertEqual(sm.late_uses(steps[3:], level, MIDNIGHT, points[-1][0]), [])
        self.assertFalse(steps[3].used)
        # ... and none whose half hour after the end was not read
        for s in steps:
            s.used = False
        self.assertEqual(sm.late_uses(steps, level, MIDNIGHT, MIDNIGHT + HOUR + 20 * MIN), [])
        self.assertEqual([s.used for s in steps], [False] * 4)


if __name__ == "__main__":
    unittest.main()
