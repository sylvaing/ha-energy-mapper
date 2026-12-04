"""Tests of the automatic learning of the appliances followed by an operation
state (#142): a run that ends after midnight is measured whole, on the day it
starts in (the engine, the analysis' residual load after the day, the add-on's
ground truth), the stored days are read again once when such an appliance
starts to teach, *Finish* needs uses found from the curve, and the run-mode
measurement does not change while the appliance learns. Synthetic data only."""

from __future__ import annotations

import datetime as dt
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from api import route  # noqa: E402
from appliances import validate  # noqa: E402
from nilm_core import AnalysisConfig, SwitchedLoadConfig, analyze  # noqa: E402
from nilm_core.groundtruth import MULTIPHASE, Interval, Run, learn, state_runs  # noqa: E402
from nilm_core.report import split_histories  # noqa: E402
from service import STATE_TRUTH_KEY  # noqa: E402
from synth import DAY0, HOUR, Cycling, House, Steady  # noqa: E402
from synth_cycles import dishwasher  # noqa: E402
from teaching import (  # noqa: E402
    STATE_MIN_FOUND,
    TeachingError,
    ahead_curve,
    apply,
    day_state_truth,
    evaluate_days,
    status,
)
from test_addon import TODAY, FakeHA, make_analyzer, midnight  # noqa: E402
from test_connected import Sum, energy_of, residual_points  # noqa: E402

DAY = 24 * HOUR
MIN = 60.0
STATE = "sensor.dishwasher_operation_state"
GRID = "sensor.grid_power"
RELAY = "switch.water_heater"


def changes(periods, start, end, on="run", off="stop"):
    """The states Home Assistant returns for ``[start, end]``: the state at
    ``start``, then the changes."""
    events = sorted(x for a, b in periods for x in ((a, on), (b, off)))
    state = off
    for t, s in events:
        if t <= start:
            state = s
    return [(start, state)] + [(t, s) for t, s in events if start < t <= end]


def night_cycle(day0: float, seed: int = 5, at_h: float = 23.0):
    """A dishwasher started late in the evening: its cycle ends after midnight."""
    cycle = dishwasher(day0 + at_h * HOUR, random.Random(seed))
    return Sum(*cycle.loads), cycle.phases[0][1], cycle.phases[-1][2]


class WholeRunTests(unittest.TestCase):
    """``state_runs`` with ``until``: a run belongs to the day it starts in."""

    def setUp(self):
        self.load, self.a, self.b = night_cycle(DAY0)
        self.assertGreater(self.b, DAY0 + DAY + 5 * MIN)
        fridge = Cycling(DAY0 - 3 * HOUR, DAY0 + 2 * DAY, 90.0, 900, 1500)
        house = House(base_w=250, loads=[self.load, fridge], noise_w=10, seed=3)
        self.points = residual_points(house, DAY0 - 3 * HOUR, DAY0 + 2 * DAY, dt=10)
        self.truth = energy_of(self.load, self.a, self.b)

    def states(self, start, until):
        return changes([(self.a, self.b)], start - 3 * HOUR, until)

    def test_clipped_to_the_day_without_until(self):
        # as before #142: each day has its part
        (first,), _ = state_runs(self.states(DAY0, DAY0 + DAY), ["run"], self.points, DAY0, DAY0 + DAY)
        self.assertEqual((first.start, first.end, first.cut), (self.a, DAY0 + DAY, False))
        (rest,), _ = state_runs(
            self.states(DAY0 + DAY, DAY0 + 2 * DAY), ["run"], self.points, DAY0 + DAY, DAY0 + 2 * DAY
        )
        self.assertEqual((rest.start, rest.end), (DAY0 + DAY, self.b))

    def test_measured_whole_on_the_day_it_starts(self):
        until = DAY0 + DAY + 4 * HOUR
        (run,), covered = state_runs(
            self.states(DAY0, until), ["run"], self.points, DAY0, DAY0 + DAY, until=until
        )
        self.assertEqual((run.start, run.end, run.cut), (self.a, self.b, False))
        self.assertEqual(run.kind, MULTIPHASE)
        self.assertEqual(sum(1 for p in run.phases if p.kind == "heat"), 2)
        self.assertAlmostEqual(run.energy_kwh, self.truth, delta=0.1 * self.truth)
        # the day's covered periods, and the end of the run that outlasts it
        self.assertEqual(covered, [(DAY0, self.b)])
        self.assertNotIn("cut", run.to_dict())

    def test_left_to_the_day_before(self):
        start, until = DAY0 + DAY, DAY0 + 2 * DAY + 4 * HOUR
        runs, covered = state_runs(
            self.states(start, until), ["run"], self.points, start, start + DAY, until=until
        )
        self.assertEqual(runs, [])
        self.assertEqual(covered, [(start, start + DAY)])

    def test_a_pause_through_midnight_is_one_run(self):
        # paused five minutes around midnight: still the run of the first day
        pause = (DAY0 + DAY - 2 * MIN, DAY0 + DAY + 3 * MIN)
        periods = [(self.a, pause[0]), (pause[1], self.b)]
        until = DAY0 + DAY + 4 * HOUR
        (run,), _ = state_runs(
            changes(periods, DAY0 - 3 * HOUR, until), ["run"], self.points, DAY0, DAY0 + DAY, until=until
        )
        self.assertEqual((run.start, run.end), (self.a, self.b))
        start, until = DAY0 + DAY, DAY0 + 2 * DAY + 4 * HOUR
        runs, _ = state_runs(
            changes(periods, start - 3 * HOUR, until), ["run"], self.points, start, start + DAY, until=until
        )
        self.assertEqual(runs, [])

    def test_a_run_started_after_midnight_is_the_next_day_s(self):
        periods = [(DAY0 + DAY + 10 * MIN, DAY0 + DAY + 70 * MIN)]
        until = DAY0 + DAY + 4 * HOUR
        runs, _ = state_runs(
            changes(periods, DAY0 - 3 * HOUR, until), ["run"], self.points, DAY0, DAY0 + DAY, until=until
        )
        self.assertEqual(runs, [])
        start, until = DAY0 + DAY, DAY0 + 2 * DAY + 4 * HOUR
        (run,), _ = state_runs(
            changes(periods, start - 3 * HOUR, until), ["run"], self.points, start, start + DAY, until=until
        )
        self.assertEqual((run.start, run.end), periods[0])

    def test_still_running_where_the_readings_stop(self):
        # analysed ten minutes after midnight: measured so far, marked, and not learned from
        until = DAY0 + DAY + 10 * MIN
        self.assertLess(until, self.b)
        (run,), _ = state_runs(self.states(DAY0, until), ["run"], self.points, DAY0, DAY0 + DAY, until=until)
        self.assertEqual((run.end, run.cut), (until, True))
        stored = run.to_dict()
        self.assertIs(stored["cut"], True)
        self.assertTrue(Run.from_dict(stored).cut)
        gt = {"key": "k", "entity_id": STATE, "covered_s": 1, "runs": [stored]}
        st = status(
            {"key": "k", "name": "Dishwasher", "teacher": {"entity_id": STATE, "mode": "state"}},
            {"2027-01-01": {"ground_truth": [gt]}},
            None,
            DAY0,
        )
        self.assertEqual((st["days"], st["uses"], st["learned"]), (1, 0, None))


def relay_house(day0: float):
    """A dishwasher through midnight, and a water heater on a relay that
    starts after midnight, while the dishwasher still runs."""
    load, a, b = night_cycle(day0)
    heater = Steady(day0 + DAY + 5 * MIN, day0 + DAY + 3 * HOUR, 2400.0)
    fridge = Cycling(day0 - 3 * HOUR, day0 + 2 * DAY, 90.0, 900, 1500)
    return House(base_w=250, loads=[load, heater, fridge], noise_w=10, seed=4), load, (a, b), heater


class AheadCurveTests(unittest.TestCase):
    """``AnalysisConfig.keep_ahead``: the residual load of the hours after the day."""

    def setUp(self):
        self.house, self.load, (self.a, self.b), self.heater = relay_house(DAY0)
        self.end = DAY0 + DAY
        self.until = self.end + 4 * HOUR
        hist = self.house.histories(DAY0 - 3 * HOUR, self.until, dt=10)
        hist[STATE] = changes([(self.a, self.b)], DAY0 - 3 * HOUR, self.until)
        hist[RELAY] = changes(
            [(self.heater.start, self.heater.end)], DAY0 - 3 * HOUR, self.until, "on", "off"
        )
        self.full = hist
        self.upto, self.ahead = split_histories(hist, self.end)

    def config(self, **kw):
        return AnalysisConfig(
            grid_entity=GRID,
            switched_loads=[
                SwitchedLoadConfig(RELAY, "Water heater", ("on",)),
                SwitchedLoadConfig(STATE, "Dishwasher", ("run",)),
            ],
            **kw,
        )

    def test_only_when_asked_and_nothing_else_changes(self):
        plain = analyze(self.upto, self.config(), DAY0, self.end, ahead=self.ahead)
        kept = analyze(self.upto, self.config(keep_ahead=True), DAY0, self.end, ahead=self.ahead)
        self.assertNotIn("ahead", plain)
        rows = kept.pop("ahead")
        for report in (plain, kept):
            report.pop("generated_at")
            report["quality"].pop("compute_s")
        self.assertEqual(json.dumps(plain, sort_keys=True), json.dumps(kept, sort_keys=True))
        self.assertTrue(rows)
        self.assertTrue(all(self.end <= r["t"] < self.until for r in rows))
        # without the hours after the day there is nothing to give
        self.assertEqual(analyze(self.upto, self.config(keep_ahead=True), DAY0, self.end)["ahead"], [])

    def test_the_run_is_measured_without_the_relay_that_starts_after_midnight(self):
        report = analyze(self.upto, self.config(keep_ahead=True), DAY0, self.end, ahead=self.ahead)
        rows = report.pop("ahead")
        # the relay's power is in the rows, by its name, as in the day's curve
        on = [r for r in rows if self.heater.start + 2 * MIN <= r["t"] < self.heater.end - 2 * MIN]
        self.assertTrue(on)
        self.assertTrue(all(abs(r["known"]["Water heater"] - 2400) < 150 for r in on))
        after = ahead_curve(rows, report, STATE)
        level = [w for t, w in after if self.b + 5 * MIN <= t < self.b + 30 * MIN]
        self.assertLess(max(level), 600)  # the heater is taken out, the house is left
        teacher = {"entity_id": STATE, "mode": "state", "on_states": ["run"]}
        gt = day_state_truth("k", teacher, self.full, report, DAY0, self.end, after=after, until=self.until)
        (run,) = gt["runs"]
        truth = energy_of(self.load, self.a, self.b)
        self.assertEqual((run["start"], run["end"]), (round(self.a), round(self.b)))
        self.assertAlmostEqual(run["energy_kwh"], truth, delta=0.12 * truth)
        self.assertEqual(run["kind"], MULTIPHASE)
        self.assertEqual(gt["until"], round(self.until))
        self.assertEqual(gt["covered"][-1][1], round(self.b))
        # clipped to the day as before when nothing is known after it
        old = day_state_truth("k", teacher, self.upto, report, DAY0, self.end)
        self.assertNotIn("until", old)
        self.assertEqual(old["runs"][0]["end"], round(self.end))


class EvaluationTests(unittest.TestCase):
    def test_a_cycle_through_midnight_is_judged_on_the_day_it_starts(self):
        a, b = DAY0 + 23 * HOUR, DAY0 + DAY + 2 * HOUR  # mostly after midnight
        run = {"start": a, "end": b, "energy_kwh": 1.2, "kind": "steady", "power_w": 2000}
        cycle = {"start": a, "end": b, "power_w": 400, "signature": "sig", "multiphase": True}
        first = {"key": "k", "entity_id": STATE, "covered_s": 1, "until": b, "runs": [run]}
        first["covered"] = [[DAY0, b]]
        second = {"key": "k", "entity_id": STATE, "covered_s": 1, "until": b + DAY, "runs": []}
        second["covered"] = [[DAY0 + DAY, DAY0 + 2 * DAY]]
        # the cycle is in the activations of its two days (#131)
        summaries = {
            "d1": {"start": DAY0, "end": DAY0 + DAY, "activations": [cycle]},
            "d2": {"start": DAY0 + DAY, "end": DAY0 + 2 * DAY, "activations": [cycle]},
        }
        registry = {"signatures": []}
        sig = {"id": "sig", "kind": "steady"}

        class Same:
            def match(self, _a):
                return "sig"

        import teaching  # noqa: PLC0415

        matcher, teaching.Matcher = teaching.Matcher, lambda _r: Same()
        try:
            merged, per_day = evaluate_days({"d1": first, "d2": second}, summaries, registry, sig)
            # a truth clipped to its day (a plug, or a day stored before #142) keeps every detection
            second.pop("until")
            _, old = evaluate_days({"d2": second}, summaries, registry, sig)
        finally:
            teaching.Matcher = matcher
        self.assertEqual(
            (merged["uses"], merged["found"], merged["detections"], merged["false"]), (1, 1, 1, 0)
        )
        self.assertEqual([p["detections"] for p in per_day], [1, 0])
        self.assertEqual(old[0]["false"], 1)
        self.assertIsInstance(Interval(a, b), Interval)


# ---------------------------------------------------------------------------
# the add-on, end to end
# ---------------------------------------------------------------------------
DISHWASHER = {
    "key": "load:" + STATE,
    "name": "Dishwasher",
    "sources": [{"type": "switched_load", "entity_id": STATE, "on_states": ["run"]}],
}
TEACHING = {**DISHWASHER, "teacher": {"entity_id": STATE, "mode": "state", "on_states": ["run"]}}


class DishwasherHA(FakeHA):
    """The fake house with a dishwasher followed by its operation state: a
    cycle every evening that ends after midnight, and one at noon."""

    def __init__(self, data_start, days=6, states_from=None):
        super().__init__(data_start)
        self.states_from = data_start if states_from is None else states_from
        self.cycles = []
        for d in range(1, days + 1):
            day0 = midnight(TODAY - dt.timedelta(days=d))
            self.cycles.append(night_cycle(day0, seed=d))
            self.cycles.append(night_cycle(day0, seed=40 + d, at_h=12.0))
        fridge = Cycling(data_start, midnight(TODAY) + DAY, 90.0, 900, 1500)
        self.house.loads = [*self.house.loads, fridge, *(load for load, _, _ in self.cycles)]
        self.house.noise_w = 10

    @property
    def periods(self):
        return sorted((a, b) for _, a, b in self.cycles)

    def history(self, entities, start, end):
        out = super().history(entities, start, end) if GRID in entities else {}
        self.history_calls.append((list(entities), start, end)) if GRID not in entities else None
        if STATE in entities and end > self.states_from:
            out[STATE] = changes(self.periods, max(start, self.states_from), end)
        return out


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ha = DishwasherHA(data_start=midnight(TODAY) - 7 * DAY)
        self.analyzer, self.store = make_analyzer(self._tmp.name, self.ha, {"backfill_days": 6})

    def day(self, back: int) -> dt.date:
        return TODAY - dt.timedelta(days=back)

    def test_whole_runs_in_the_day_they_start(self):
        self.analyzer.set_appliances(validate({"appliances": [TEACHING]}))
        report = self.analyzer.analyze_day(self.day(2))
        self.assertNotIn("ahead", report)  # read for the truth, never stored
        self.assertNotIn("ahead", self.store.load(self.day(2).isoformat()))
        (truth,) = report["ground_truth"]
        start, end = report["start"], report["end"]
        noon, evening = truth["runs"]
        self.assertTrue(start <= noon["start"] < noon["end"] < end)
        self.assertTrue(evening["start"] < end < evening["end"])
        self.assertEqual(
            truth["until"], round(end + self.analyzer.prepare().derived.config.cycles.lookahead_s)
        )
        _, a, b = night_cycle(midnight(self.day(2)), seed=2)
        self.assertEqual((evening["start"], evening["end"]), (round(a), round(b)))
        self.assertEqual({r["kind"] for r in truth["runs"]}, {MULTIPHASE})
        self.assertNotIn("cut", evening)
        # the run-mode measurement of the day is the same with and without the teacher
        with tempfile.TemporaryDirectory() as tmp:
            other, _ = make_analyzer(tmp, DishwasherHA(data_start=midnight(TODAY) - 7 * DAY))
            other.set_appliances(validate({"appliances": [DISHWASHER]}))
            plain = other.analyze_day(self.day(2))
        self.assertNotIn("ground_truth", plain)
        for key in ("known_loads", "energy_kwh", "activations", "signatures", "cycles", "curve"):
            self.assertEqual(report[key], plain[key], key)

    def test_learned_from_whole_runs_and_finish_needs_uses_found(self):
        self.analyzer.set_appliances(validate({"appliances": [TEACHING]}))
        self.analyzer.analyze_day(self.day(1))
        code, body = route(self.analyzer, self.store, "GET", "/api/teaching", b"")
        (st,) = body["teachers"]
        # two whole cycles on the first day, not three pieces
        self.assertEqual((st["days"], st["uses"], st["min_found"]), (1, 2, STATE_MIN_FOUND))
        self.assertEqual(st["learned"]["kind"], MULTIPHASE)
        post = json.dumps({"appliance": TEACHING["key"]}).encode()
        if (st["evaluation"] or {}).get("found", 0) < STATE_MIN_FOUND:
            code, body = route(self.analyzer, self.store, "POST", "/api/teaching", post)
            self.assertEqual((code, body["error"]), (422, "not_validated"))
        for back in (2, 3, 4, 5):
            self.analyzer.analyze_day(self.day(back))
        self.analyzer.maintain()
        _, body = route(self.analyzer, self.store, "GET", "/api/teaching", b"")
        (st,) = body["teachers"]
        self.assertEqual((st["days"], st["uses"]), (5, 10))
        self.assertEqual(st["learned"]["uses"], 10)
        self.assertGreaterEqual(st["evaluation"]["found"], 8)
        self.assertEqual(st["evaluation"]["false"], 0)
        code, body = route(self.analyzer, self.store, "POST", "/api/teaching", post)
        self.assertEqual(code, 200, body)

    def test_finish_refused_until_the_curve_finds_it(self):
        gt = {
            "key": "k",
            "entity_id": STATE,
            "covered_s": 1,
            "covered": [[DAY0, DAY0 + DAY]],
            "mode": "state",
        }
        gt["runs"] = [
            {
                "start": DAY0 + HOUR,
                "end": DAY0 + 2 * HOUR,
                "energy_kwh": 0.6,
                "kind": "steady",
                "power_w": 600,
            }
        ]
        appliance = {
            "key": "k",
            "name": "Dryer",
            "sources": [],
            "teacher": {"entity_id": STATE, "mode": "state", "on_states": ["run"]},
        }
        summaries = {"d": {"start": DAY0, "end": DAY0 + DAY, "ground_truth": [gt], "activations": []}}
        with self.assertRaises(TeachingError) as raised:
            apply(appliance, summaries, {"signatures": []}, DAY0)
        self.assertEqual(raised.exception.code, "not_validated")
        # a plug's truth is exact: as before
        plug = {**appliance, "teacher": {"entity_id": "sensor.plug_power"}}
        gt.pop("mode")
        gt["entity_id"] = "sensor.plug_power"
        sig, created, _ = apply(plug, summaries, {"signatures": []}, DAY0)
        self.assertTrue(created)
        self.assertEqual(learn([Run.from_dict(r) for r in gt["runs"]]).power_w, 600)

    def test_stored_days_are_read_again_once(self):
        # four days analysed before the appliance learns (an upgrade)
        self.analyzer.set_appliances(validate({"appliances": [DISHWASHER]}))
        for back in (6, 5, 4, 3, 2):
            self.analyzer.analyze_day(self.day(back))
        self.assertFalse(any("ground_truth" in self.store.load_summary(d) for d in self.store.summary_days()))
        generated = {d: self.store.load(d)["generated_at"] for d in self.store.days()}
        # the integration starts the teacher; the next pass analyses yesterday
        self.analyzer.set_appliances(validate({"appliances": [TEACHING]}))
        self.ha.history_calls.clear()
        self.assertEqual(self.analyzer.catch_up()["analysed"][0], self.day(1).isoformat())
        # ... and reads the state alone on the stored days, without analysing them again
        reads = [c for c in self.ha.history_calls if c[0] == [STATE]]
        self.assertEqual(len(reads), 5)
        self.assertEqual({d: self.store.load(d)["generated_at"] for d in generated}, generated)
        for back in (6, 5, 4, 3, 2):
            (truth,) = self.store.load_summary(self.day(back).isoformat())["ground_truth"]
            self.assertEqual((truth["key"], truth["mode"], len(truth["runs"])), (TEACHING["key"], "state", 2))
            evening = truth["runs"][1]
            self.assertGreater(
                evening["end"], midnight(self.day(back - 1))
            )  # whole, from the next day's curve
            self.assertNotIn("cut", evening)
        _, body = route(self.analyzer, self.store, "GET", "/api/teaching", b"")
        self.assertEqual((body["teachers"][0]["days"], body["teachers"][0]["uses"]), (6, 12))
        tag = f"{TEACHING['key']}|{STATE}"
        self.assertEqual(self.store.state()[STATE_TRUTH_KEY], [tag])
        # once: the next pass reads nothing more
        self.store.save(self.day(1).isoformat(), {**self.store.load(self.day(1).isoformat())})
        self.ha.history_calls.clear()
        self.analyzer.clock = lambda: midnight(TODAY) + DAY + 5 * HOUR
        self.analyzer.catch_up()
        self.assertEqual([c for c in self.ha.history_calls if c[0] == [STATE]], [])
        # the teacher gone, its mark goes too (a later learning reads again)
        self.analyzer.set_appliances(validate({"appliances": [DISHWASHER]}))
        self.analyzer.clock = lambda: midnight(TODAY) + 2 * DAY + 5 * HOUR
        self.analyzer.catch_up()
        self.assertEqual(self.store.state()[STATE_TRUTH_KEY], [])

    def test_reading_stops_where_the_recorder_has_no_state(self):
        # the recorder keeps the state for three days only
        self.ha.states_from = midnight(self.day(3))
        self.analyzer.set_appliances(validate({"appliances": [DISHWASHER]}))
        for back in (6, 5, 4, 3, 2):
            self.analyzer.analyze_day(self.day(back))
        self.analyzer.set_appliances(validate({"appliances": [TEACHING]}))
        self.ha.history_calls.clear()
        self.analyzer.catch_up()
        reads = [c for c in self.ha.history_calls if c[0] == [STATE]]
        self.assertEqual(len(reads), 3)  # two days with the state, the first without: older ones are not read
        have = [d for d in self.store.summary_days() if "ground_truth" in self.store.load_summary(d)]
        self.assertEqual(have, [self.day(b).isoformat() for b in (3, 2, 1)])


if __name__ == "__main__":
    unittest.main()
