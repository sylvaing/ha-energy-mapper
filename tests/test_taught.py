"""Taught small appliances (#80): a plug teaches what the whole-house curve
shows of an appliance under the step thresholds (its edges, its reactive
power, its durations), the template is searched for specifically, and
*Finish* is only offered once the rehearsals of that search, each on a day
the template had not seen, pass a bar. Synthetic days only (no real data)."""

from __future__ import annotations

import contextlib
import copy
import datetime as dt
import io
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import benchmark  # noqa: E402
import selftest  # noqa: E402
import teaching  # noqa: E402
from api import route  # noqa: E402
from appliances import validate  # noqa: E402
from nilm_core import AnalysisConfig, SubmeterConfig, analyze  # noqa: E402
from nilm_core import small as sm  # noqa: E402
from nilm_core import taught as tg  # noqa: E402
from nilm_core.groundtruth import Run, learn, runs_of  # noqa: E402
from nilm_core.registry import (  # noqa: E402
    Matcher,
    is_taught,
    nearest_signature,
    small_models,
)
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.signal import parse_numeric  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import (  # noqa: E402
    DAY0,
    HOUR,
    Compressor,
    Steady,
    cold_day,
    plug_history,
    power_factor_history,
)
from test_addon import TODAY, make_analyzer, midnight, snapshot  # noqa: E402

GRID, PF, PV = "sensor.grid_power", "sensor.grid_power_factor", "sensor.pv_power"
PLUG = "sensor.tv_plug_power"
DAY = 24 * HOUR
HOUR_OF = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
TZ = dt.timezone(dt.timedelta(hours=-8))  # DAY0 is midnight there
TV = {"key": "appliance:tv", "name": "Television", "sources": [], "teacher": {"entity_id": PLUG}}
# what a plug taught of a television of 100 W: the model the registry gives the analysis
TEMPLATE = {"power_w": 100.0, "on_w": 101.0, "off_w": 99.0, "tol_w": 12.0, "min_s": 2700, "max_s": 4 * 3600}
TAUGHT = {"id": "taught-100w", "power_w": 100, "template": {**TEMPLATE, "reactive_var": -40.0}}
BLIND_TAUGHT = {"id": "taught-100w", "power_w": 100, "template": TEMPLATE}  # no reactive power learned


def config(pf=True, cold=True, adaptive=True, **kwargs) -> AnalysisConfig:
    return AnalysisConfig(
        grid_entity=GRID,
        adaptive_threshold=adaptive,
        cold_appliances=cold,
        power_factor_entity=PF if pf else None,
        **kwargs,
    )


def fridge(day0=DAY0) -> Compressor:
    """A motor of about the television's power: 9 minutes every 43."""
    return Compressor(day0 - 3 * HOUR, day0 + DAY, 100, 92, 540, 2040, seed=1, var=30)


def pump(day0=DAY0, at=10.0) -> Steady:
    """A big motor for a quarter of an hour: the power factor shows both signs."""
    return Steady(day0 + at * HOUR, day0 + at * HOUR + 900, 700, var=600)


def tv(day0=DAY0, at=20.0, hours=2.0, power=100.0, var=-40.0) -> Steady:
    return Steady(day0 + at * HOUR, day0 + (at + hours) * HOUR, power, var=var)


def fan(day0=DAY0, at=13.0, hours=2.0) -> Steady:
    """The television's power, another nature: a motor."""
    return Steady(day0 + at * HOUR, day0 + (at + hours) * HOUR, 100.0, var=80.0)


def report_of(loads, cfg=None, day0=DAY0, seed=11) -> dict:
    hist = cold_day(loads, day0=day0, seed=seed)
    hist[PF] = power_factor_history(hist[GRID], loads)
    return analyze(hist, cfg or config(), day0, day0 + DAY, local_hour=HOUR_OF)


def taught_uses(report: dict) -> list[dict]:
    return [a for a in report["activations"] if a.get("taught")]


def long_uses(report: dict) -> list[dict]:
    return [u for u in report["small_uses"] if u.get("long")]


def stable(report: dict) -> dict:
    out = dict(report)
    out.pop("generated_at")
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


def summary(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "curve"}


# ---------------------------------------------------------------------------
# what the house curve shows of a run of the plug, and the template
# ---------------------------------------------------------------------------
def obs(plug=93.0, on=None, off=None, minutes=120.0, **more) -> dict:
    out = {"start": 0, "end": round(minutes * 60), "plug_w": plug, **more}
    if on is not None:
        out["on_w"] = on
    if off is not None:
        out["off_w"] = off
    return out


class TemplateTest(unittest.TestCase):
    def test_not_before_the_curve_showed_enough_runs(self):
        self.assertIsNone(tg.learn([]))
        self.assertIsNone(tg.learn([obs(on=100, off=98), obs(on=101), obs()]))  # two seen, three needed
        self.assertIsNotNone(tg.learn([obs(on=100, off=98), obs(on=101), obs(off=99)]))

    def test_the_power_is_the_house_curve_s_not_the_plug_s(self):
        """The plug says 65 W; the curve shows +87 W at the start and -72 W
        at the end: the edges are learned as they are, each one its own."""
        t = tg.learn([obs(65, 87, 72), obs(65, 88, 71), obs(65, 86, 73)])
        self.assertEqual((t["on_w"], t["off_w"], t["power_w"]), (87, 72, 79.5))
        self.assertEqual((t["runs"], t["seen"], t["both"]), (3, 3, 3))

    def test_the_tolerance_comes_from_the_edges_seen(self):
        tight = tg.learn([obs(on=100, off=100)] * 4)
        self.assertEqual(tight["tol_w"], 12.0)  # the floor: 12 % of the power
        loose = tg.learn([obs(on=100 + d, off=100 - d) for d in (0, 8, 16, 24)])
        self.assertGreater(loose["tol_w"], tight["tol_w"])
        wild = tg.learn([obs(on=100 + d, off=100 - d) for d in (0, 20, 40, 45)])
        self.assertLessEqual(wild["tol_w"], 0.3 * wild["power_w"] + 0.05)  # never above 30 %

    def test_the_durations_searched_are_those_seen_widened(self):
        t = tg.learn([obs(on=100, minutes=m) for m in (60, 90, 180)])
        self.assertEqual((t["min_s"], t["max_s"]), (0.75 * 3600, 1.5 * 3 * 3600))

    def test_the_reactive_power_needs_two_measured_edges(self):
        self.assertNotIn("reactive_var", tg.learn([obs(on=100, on_var=-40), obs(on=100), obs(on=100)]))
        t = tg.learn([obs(on=100, on_var=-44, off=99, off_var=-36), obs(on=100, on_var=-40), obs(on=100)])
        self.assertEqual(t["reactive_var"], -40)

    def test_a_run_at_another_power_is_another_mode(self):
        """The plug also saw the appliance at half its power: the template
        is that of its usual power."""
        t = tg.learn([obs(93, 100, 99), obs(93, 101, 98), obs(93, 99, 100), obs(50, 55, 52, minutes=600)])
        self.assertEqual((t["runs"], t["on_w"]), (3, 100))
        self.assertEqual(t["max_s"], 1.5 * 7200)

    def test_the_template_of_a_model(self):
        (t,) = tg.templates_of([TAUGHT, {"id": "small-90w", "power_w": 90}])
        self.assertEqual((t.id, t.on_w, t.off_w, t.reactive_var), ("taught-100w", 101, 99, -40))
        self.assertEqual(tg.templates_of([{"id": "x", "power_w": 90, "template": {"power_w": 90}}]), [])

    def test_the_edges_of_a_run_from_the_plug_s_readings(self):
        """A plug is read every minute or so and only its changes are
        recorded: the edge lies between the reading before and the one
        that shows it."""
        points = [(0.0, 1.0), (4000.0, 0.0), (4960.0, 94.0), (5000.0, 93.0), (9000.0, 93.0), (9040.0, 1.0)]
        run = Run(4960.0, 9040.0, 0.1, 93.0, 94.0, "steady")
        w = tg.watched_run(run, points)
        self.assertEqual((w["start_from"], w["on_plug_w"]), (4000.0, 94.0))
        self.assertEqual((w["end_from"], w["off_plug_w"]), (9000.0, 92.0))
        # a stored run is rounded to the second
        self.assertEqual(tg.watched_run(Run(4960.4, 9040.4, 0.1, 93.0, 94.0, "steady"), points), w | {
            "start": 4960.4, "end": 9040.4})  # fmt: skip

    def observed(self, run: dict, steps: list[Step]) -> dict:
        level = sm.Level([(t, 300.0) for t in range(0, 20000, 10)])
        (o,) = tg.observe([run], steps, level)
        return o

    def test_the_edge_nearest_in_size_between_the_two_readings(self):
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0, "start_from": 4900.0, "end_from": 8960.0}
        steps = [
            Step(4800.0, 95.0, 0, 0, low=True),  # before the plug's last reading at nothing: not it
            Step(4950.0, 104.0, 0, 0, low=True),
            Step(4980.0, 60.0, 0, 0, low=True),  # another load, nearer in time, too far in size
            Step(8970.0, -88.0, 0, 0, low=True, reactive=30.0, reactive_u=5.0),
            Step(9100.0, -93.0, 0, 0, low=True),  # after the reading that shows the plug off
        ]
        o = self.observed(run, steps)
        self.assertEqual((o["on_w"], o["off_w"]), (104, 88))
        self.assertEqual(o["off_var"], -30)  # the load's: minus the off-step's
        self.assertNotIn("on_var", o)

    def test_a_reading_long_before_is_not_trusted_beyond_five_minutes(self):
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0, "start_from": 100.0}
        early = self.observed(run, [Step(4600.0, 95.0, 0, 0, low=True)])
        self.assertNotIn("on_w", early)
        self.assertEqual(self.observed(run, [Step(4750.0, 95.0, 0, 0, low=True)])["on_w"], 95)

    def test_the_edge_of_a_stage_is_not_the_appliance_s(self):
        """A television, then its box a quarter of an hour later: the plug
        loses half its power at the end, the off-edge is a stage's."""
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0, "end_from": 8960.0, "off_plug_w": 49.0}
        o = self.observed(run, [Step(8970.0, -45.0, 0, 0, low=True)])
        self.assertNotIn("off_w", o)

    def test_a_step_something_measured_explains_is_not_an_edge(self):
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0}
        o = self.observed(run, [Step(4990.0, 95.0, 0, 0, low=True, explained_by="Heater")])
        self.assertNotIn("on_w", o)


# ---------------------------------------------------------------------------
# the stop as the house has it (#120)
# ---------------------------------------------------------------------------
def stopped(*steps, plug=93.0, minutes=120.0, **more) -> dict:
    """An observation whose stop showed ``steps``: ``(seconds from the
    plug's edge, size, reactive power or None)``."""
    return obs(plug, 100, minutes=minutes, stop=[list(s) for s in steps], **more)


class StopTest(unittest.TestCase):
    observed = TemplateTest.observed

    def test_a_reading_in_the_middle_of_a_change_is_not_a_stage(self):
        """The plug was read while the television switched off: 92 W, 26 W
        half a minute later, then nothing. One edge of 91 W, from the
        reading before."""
        points = [(0.0, 1.0), (4960.0, 37.0), (5000.0, 95.0), (8900.0, 92.0), (9003.0, 26.0), (9040.0, 1.0)]
        w = tg.watched_run(Run(4960.0, 9040.0, 0.1, 93.0, 95.0, "steady"), points)
        self.assertEqual((w["end_from"], w["off_plug_w"]), (8900.0, 91.0))
        self.assertEqual((w["start_from"], w["on_plug_w"]), (0.0, 94.0))
        # a level of its own, minutes long, is a stage
        staged = [(0.0, 1.0), (5000.0, 95.0), (8000.0, 50.0), (9040.0, 1.0)]
        w = tg.watched_run(Run(5000.0, 9040.0, 0.1, 93.0, 95.0, "steady"), staged)
        self.assertEqual((w["end_from"], w["off_plug_w"]), (8000.0, 49.0))

    def test_every_low_step_down_at_the_plug_s_off_edge(self):
        """The plug loses 93 W; the house loses 62 W, then 52 W half a
        minute later: both are kept, with their reactive power."""
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0, "end_from": 8960.0}
        steps = [
            Step(8900.0, -80.0, 0, 0, low=True),  # before the plug's last reading at its power
            Step(8985.0, -62.0, 0, 0, low=True, reactive=26.0, reactive_u=5.0),
            Step(8990.0, 70.0, 0, 0, low=True),  # not a step down
            Step(9000.0, -400.0, 0, 0),  # a step of the fixed thresholds
            Step(9010.0, -30.0, 0, 0, low=True, explained_by="Heater"),
            Step(9026.0, -52.0, 0, 0, low=True),
            Step(9100.0, -93.0, 0, 0, low=True),  # more than a minute after the plug showed it off
        ]
        o = self.observed(run, steps)
        self.assertEqual(o["stop"], [[-15, 62.0, -26.0], [26, 52.0, None]])
        self.assertNotIn("stop_plug_w", o)
        self.assertNotIn("stop", self.observed(run, steps[:1]))

    def test_the_last_stage_of_a_stop_in_stages(self):
        """The edge of a stage is still not the appliance's off-edge; what
        the house loses there is kept, with what the plug lost."""
        run = {"start": 5000.0, "end": 9000.0, "power_w": 93.0, "end_from": 8960.0, "off_plug_w": 49.0}
        o = self.observed(run, [Step(8970.0, -45.0, 0, 0, low=True)])
        self.assertNotIn("off_w", o)
        self.assertEqual((o["stop"], o["stop_plug_w"]), ([[-30, 45.0, None]], 49.0))

    def test_a_stop_with_other_loads_is_learned_once_seen_twice(self):
        """The television stops alone (99 W) or with what shares its power
        strip (the house then loses 140 W, in one step or in two)."""
        alone = [obs(on=100, off=99, stop=[[-10, 99.0, -38.0]])] * 3
        self.assertNotIn("stops", tg.learn(alone))
        once = [*alone, stopped((-12, 141.0, -52.0))]
        self.assertNotIn("stops", tg.learn(once))
        twice = [*once, stopped((-20, 97.0, None), (15, 42.0, None))]
        (stop,) = tg.learn(twice)["stops"]
        self.assertEqual(stop, {"w": 140.0, "tol_w": 16.8, "seen": 2})
        self.assertEqual(tg.learn(twice)["off_w"], 99)  # the usual off-edge is what it was

    def test_its_reactive_power_is_that_of_all_that_stops(self):
        runs = [obs(on=100, off=99)] * 3 + [stopped((-12, 141.0, -52.0)), stopped((5, 138.0, -56.0))]
        (stop,) = tg.learn(runs)["stops"]
        self.assertEqual((stop["w"], stop["reactive_var"]), (139.5, -54.0))
        # two steps make one edge when both were measured
        runs[-1] = stopped((-20, 97.0, -40.0), (15, 42.0, -14.0))
        self.assertEqual(tg.learn(runs)["stops"][0]["reactive_var"], -53.0)

    def test_two_steps_more_than_a_minute_apart_are_not_one_stop(self):
        runs = [obs(on=100, off=99)] * 3 + [
            stopped((-12, 141.0, None)),
            stopped((-100, 97.0, None), (15, 42.0, None)),
        ]
        self.assertNotIn("stops", tg.learn(runs))

    def test_much_less_than_the_plug_lost_is_another_load(self):
        """A lamp of 30 W that goes off with the television, twice: not a
        stop of the appliance. The last stage of a stop in stages is
        compared with what the plug lost at that stage."""
        runs = [obs(on=100, off=99)] * 3 + [stopped((-12, 30.0, None)), stopped((5, 31.0, None))]
        self.assertNotIn("stops", tg.learn(runs))
        runs = [obs(on=100, off=99)] * 3 + [stopped((-12, 45.0, None), stop_plug_w=49.0)] * 2
        self.assertEqual(tg.learn(runs)["stops"], [{"w": 45.0, "tol_w": 10.0, "seen": 2}])

    def test_the_stops_of_a_template(self):
        template = {
            **TEMPLATE,
            "stops": [{"w": 140.0, "tol_w": 16.8, "seen": 2, "reactive_var": -54.0}, {"w": 45, "tol_w": 10}],
        }
        (t,) = tg.templates_of([{"id": "taught-100w", "template": template}])
        self.assertEqual(t.stops, ((140.0, 16.8, -54.0), (45.0, 10.0, None)))
        self.assertEqual(
            tg.templates_of([{"id": "x", "template": {**TEMPLATE, "stops": [{"w": 140.0}]}}]), []
        )


STRIP = {
    **TAUGHT,
    "template": {**TAUGHT["template"], "stops": [{"w": 150.0, "tol_w": 18.0, "reactive_var": -40.0}]},
}
STAGED = {
    **TAUGHT,
    "template": {**TAUGHT["template"], "stops": [{"w": 40.0, "tol_w": 10.0, "reactive_var": -15.0}]},
}


class OtherStopSearchTest(unittest.TestCase):
    def test_a_stop_with_what_shares_its_power_strip(self):
        """A speaker of 50 W is on before the television and goes off
        with it: the house loses 150 W where the template's off-edge is
        99 W. Not found with the usual stop alone; found with the stop
        the plug's days showed, at the television's power."""
        speaker = Steady(DAY0 + 19 * HOUR, DAY0 + 22 * HOUR, 50.0)
        loads = [fridge(), pump(), tv(), speaker]
        self.assertEqual(taught_uses(report_of(loads, config(small_models=[TAUGHT]))), [])
        (use,) = taught_uses(report_of(loads, config(small_models=[STRIP])))
        self.assertEqual((use["taught"], use["how"]), ("taught-100w", "detected"))
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertAlmostEqual(use["power_w"], 100, delta=8)
        self.assertAlmostEqual(use["reactive_var"], -40, delta=12)  # the on-edge's: the television's own

    def test_the_usual_stop_is_found_as_before(self):
        plain = taught_uses(report_of([fridge(), pump(), tv()], config(small_models=[TAUGHT])))
        self.assertEqual(
            taught_uses(report_of([fridge(), pump(), tv()], config(small_models=[STRIP]))), plain
        )

    def test_another_reactive_power_is_not_that_stop(self):
        """A motor of 150 W stops two hours after a lamp of the
        television's power came on: the size of the stop, not its nature."""
        lamp = Steady(DAY0 + 20 * HOUR, DAY0 + 26 * HOUR, 100.0)
        motor = Steady(DAY0 + 19 * HOUR, DAY0 + 22 * HOUR, 150.0, var=120.0)
        self.assertEqual(
            taught_uses(report_of([fridge(), pump(), lamp, motor], config(small_models=[STRIP]))), []
        )

    def test_a_stop_in_stages_ends_at_the_last_one(self):
        """The screen goes off, the box a quarter of an hour later: with
        the last stage learned, the use ends where the plug's run does."""
        screen = Steady(DAY0 + 20 * HOUR, DAY0 + 21.75 * HOUR, 60.0, var=-25.0)
        box = Steady(DAY0 + 20 * HOUR, DAY0 + 22 * HOUR, 40.0, var=-15.0)
        loads = [fridge(), pump(), screen, box]
        (use,) = taught_uses(report_of(loads, config(small_models=[STAGED])))
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertAlmostEqual(use["power_w"], 100, delta=8)
        before = taught_uses(report_of(loads, config(small_models=[TAUGHT])))
        self.assertTrue(all(u["end"] < DAY0 + 21.8 * HOUR for u in before))

    def test_another_stop_needs_its_own_reactive_power(self):
        """With a template that knows a reactive power, a stop of another
        size whose reactive step was not measured, or that was learned
        without one, is not the appliance's, even after a confirmed
        on-edge; the usual stop may still be unmeasured."""
        points = [(float(t), 300.0 + (100.0 if 3600 <= t < 9000 else 0.0)) for t in range(0, 20000, 10)]
        level = sm.Level(points)
        on = Step(3600.0, 100.0, 0, 0, low=True, reactive=-40.0, reactive_u=5.0)

        def uses(model, off: Step) -> list:
            (t,) = tg.templates_of([model])
            found = tg.find(sm.edges_of([on, off]), level, [t])
            tg.release(found)
            return [u.ends[1] for u in found]  # how the end of the use is known

        measured = Step(9000.0, -150.0, 0, 0, low=True, reactive=40.0, reactive_u=5.0)
        self.assertEqual(uses(STRIP, measured), ["detected"])
        # the confirmed on-edge is still followed on the level, as without that stop
        self.assertEqual(uses(STRIP, Step(9000.0, -150.0, 0, 0, low=True)), ["level"])
        unknown = {**TAUGHT, "template": {**TAUGHT["template"], "stops": [{"w": 150.0, "tol_w": 18.0}]}}
        self.assertEqual(uses(unknown, measured), ["level"])
        self.assertEqual(uses(STRIP, Step(9000.0, -100.0, 0, 0, low=True)), ["detected"])
        # without a reactive power in the template, sizes are all there is
        blind = {**BLIND_TAUGHT, "template": {**TEMPLATE, "stops": [{"w": 150.0, "tol_w": 18.0}]}}
        on = Step(3600.0, 100.0, 0, 0, low=True)
        self.assertEqual(uses(blind, Step(9000.0, -150.0, 0, 0, low=True)), ["detected"])


# ---------------------------------------------------------------------------
# the targeted search, in the daily analysis
# ---------------------------------------------------------------------------
class SearchTest(unittest.TestCase):
    def test_the_use_names_its_signature(self):
        report = report_of([fridge(), pump(), tv()], config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        self.assertEqual((use["taught"], use["small"], use["how"]), ("taught-100w", True, "detected"))
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)
        self.assertAlmostEqual(use["reactive_var"], -40, delta=12)
        self.assertEqual(long_uses(report), [])
        (sig,) = [s for s in report["signatures"] if s["kind"] == "small"]
        self.assertEqual((sig["count"], use["signature"]), (1, sig["id"]))
        self.assertGreater(report["energy_kwh"]["signatures"][sig["id"]], 0.15)

    def test_the_same_power_and_another_reactive_power_is_not_taken(self):
        """A fan of the television's power in the afternoon: it stays a
        long small use of the blind search."""
        report = report_of([fridge(), pump(), tv(), fan()], config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        (other,) = long_uses(report)
        self.assertAlmostEqual(other["end"], DAY0 + 15 * HOUR, delta=60)
        self.assertLess(other["start"], DAY0 + 13 * HOUR + 60)

    def test_without_a_reactive_power_it_cannot_tell_them_apart(self):
        report = report_of([fridge(), pump(), tv(), fan()], config(pf=False, small_models=[BLIND_TAUGHT]))
        self.assertEqual(len(taught_uses(report)), 2)

    def test_a_duration_never_seen_is_not_the_appliance(self):
        """The right power and the right reactive power for seven hours:
        the template lasts four at most."""
        report = report_of([fridge(), pump(), tv(at=14.0, hours=7.0)], config(small_models=[TAUGHT]))
        self.assertEqual(taught_uses(report), [])
        (other,) = long_uses(report)  # the blind search has it, as without a template
        self.assertAlmostEqual(other["end"] - other["start"], 7 * HOUR, delta=120)
        short = report_of([fridge(), pump(), tv(hours=0.6)], config(small_models=[TAUGHT]))
        self.assertEqual(taught_uses(short), [])

    def test_another_power_is_not_the_appliance(self):
        report = report_of([fridge(), pump(), tv(power=130.0)], config(small_models=[TAUGHT]))
        self.assertEqual(taught_uses(report), [])
        self.assertEqual(len(long_uses(report)), 1)

    def test_an_on_edge_hidden_by_a_big_load_is_found_by_the_level(self):
        heater = Steady(DAY0 + 20 * HOUR, DAY0 + 20 * HOUR + 600, 2000)
        report = report_of([fridge(), pump(), tv(), heater], config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        self.assertEqual((use["how"], use["on"], use["off"]), ("completed", "level", "detected"))
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)

    def test_a_load_that_starts_within_a_minute_of_the_off_edge(self):
        """Another load starts half a minute after the television stops,
        and stays: the level does not come down at the end. The blind
        search has no use there; the confirmed edges are enough for the
        template."""
        lamp = Steady(DAY0 + 22 * HOUR + 40, DAY0 + 26 * HOUR, 110, var=0.0)
        loads = [fridge(), pump(), tv(), lamp]
        blind = report_of(loads)
        self.assertFalse(
            [
                u
                for u in long_uses(blind)
                if abs(u["start"] - (DAY0 + 20 * HOUR)) < 120 and u["on"] == u["off"]
            ]
        )
        report = report_of(loads, config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        self.assertEqual(use["how"], "detected")
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)

    def test_a_load_of_its_power_that_stops_during_the_use(self):
        """A lamp of 100 W was on before the television and goes off in
        the middle of the film: on the level alone the use ends there.
        The television's own off-edge says it does not."""
        lamp = Steady(DAY0 + 18 * HOUR, DAY0 + 21 * HOUR, 100, var=0.0)
        report = report_of([fridge(), pump(), tv(), lamp], config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        self.assertAlmostEqual(use["start"], DAY0 + 20 * HOUR, delta=60)
        self.assertAlmostEqual(use["end"], DAY0 + 22 * HOUR, delta=60)

    def test_an_edge_alone_is_not_followed_when_nothing_confirms_it(self):
        """A template with a reactive power, an on-edge whose reactive
        step is not measured (hidden by a big load): its level may be any
        load's of that power."""
        steps = [Step(3600.0, 100.0, 0, 0, low=True), Step(7200.0, 100.0, 0, 0, low=True, reactive=-40.0)]
        points = [
            (float(t), 300.0 + (100.0 if 3600 <= t < 3600 + 5400 else 0.0)) for t in range(0, 20000, 10)
        ]
        level = sm.Level(points)
        (t,) = tg.templates_of([TAUGHT])
        self.assertEqual(tg.find(sm.edges_of(steps[:1]), level, [t]), [])
        (free,) = tg.templates_of([BLIND_TAUGHT])
        (use,) = tg.find(
            sm.edges_of(steps[:1]), level, [free]
        )  # no reactive power known: as the blind search
        self.assertEqual((use.taught, use.ends), ("taught-100w", ("detected", "level")))
        self.assertAlmostEqual(use.end, 9000, delta=60)

    def test_a_rehearsal_gives_its_steps_back(self):
        steps = [Step(3600.0, 100.0, 0, 0, low=True), Step(9000.0, -100.0, 0, 0, low=True)]
        points = [(float(t), 300.0 + (100.0 if 3600 <= t < 9000 else 0.0)) for t in range(0, 20000, 10)]
        (t,) = tg.templates_of([BLIND_TAUGHT])
        uses = tg.find(sm.edges_of(steps), sm.Level(points), [t])
        self.assertEqual((len(uses), [s.used for s in steps]), (1, [True, True]))
        tg.release(uses)
        self.assertEqual([s.used for s in steps], [False, False])


class BlindSearchUnchangedTest(unittest.TestCase):
    def test_a_template_that_finds_nothing_changes_nothing(self):
        """A day without the appliance: the report is the same with and
        without its signature."""
        loads = [fridge(), pump(), fan(), tv(power=140.0, var=0.0)]
        plain = report_of(loads)
        self.assertEqual(stable(report_of(loads, config(small_models=[TAUGHT]))), stable(plain))
        self.assertEqual(len(long_uses(plain)), 2)

    def test_the_other_uses_are_the_same_with_the_appliance(self):
        """What the template takes is the only difference: the fan's use,
        the cold appliance and the rest are as the blind search has them."""
        loads = [fridge(), pump(), fan(), tv()]
        plain = report_of(loads)
        report = report_of(loads, config(small_models=[TAUGHT]))
        (use,) = taught_uses(report)
        mine = [u for u in long_uses(plain) if abs(u["start"] - use["start"]) < 120]
        self.assertEqual(len(mine), 1)
        self.assertEqual(long_uses(report), [u for u in long_uses(plain) if u not in mine])
        self.assertEqual(report["cold"], plain["cold"])

    def test_a_blind_signature_of_the_same_power_does_not_take_its_uses(self):
        blind = {"id": "small-100w", "power_w": 100}
        report = report_of([fridge(), pump(), fan(), tv()], config(small_models=[blind, TAUGHT]))
        small = [a for a in report["activations"] if a.get("small")]
        by_id = {a.get("taught"): a for a in small}
        self.assertEqual(set(by_id), {None, "taught-100w"})
        self.assertAlmostEqual(by_id[None]["end"], DAY0 + 15 * HOUR, delta=60)  # the fan: the blind one's
        self.assertEqual(len({a["signature"] for a in small}), 2)

    def test_without_the_adaptive_threshold_nothing_changes(self):
        loads = [fridge(), pump(), tv()]
        watch = [{"key": "tv", "runs": [], "template": TEMPLATE}]
        off = config(adaptive=False, cold=False, small_models=[TAUGHT], taught_watch=watch)
        report = report_of(loads, off)
        self.assertEqual(stable(report), stable(report_of(loads, config(adaptive=False, cold=False))))
        self.assertNotIn("taught", report)

    def test_watching_changes_nothing_in_the_analysis(self):
        """While the plug teaches, the template is only rehearsed."""
        loads = [fridge(), pump(), fan(), tv()]
        run = {"start": DAY0 + 20 * HOUR + 20, "end": DAY0 + 22 * HOUR + 20, "power_w": 93.0}
        run |= {"start_from": run["start"] - 40, "end_from": run["end"] - 40}
        watch = [{"key": "tv", "runs": [run], "template": {**TEMPLATE, "reactive_var": -40.0}}]
        report = report_of(loads, config(taught_watch=watch))
        (w,) = report.pop("taught")
        self.assertEqual(stable(report), stable(report_of(loads)))
        (o,) = w["observations"]
        self.assertAlmostEqual(o["on_w"], 100, delta=8)
        self.assertAlmostEqual(o["off_w"], 100, delta=8)
        self.assertAlmostEqual(o["on_var"], -40, delta=12)
        self.assertAlmostEqual(o["rise_w"], 100, delta=10)
        (d,) = w["detections"]
        self.assertAlmostEqual(d["start"], DAY0 + 20 * HOUR, delta=60)
        # no template yet: nothing is rehearsed, the run is observed all the same
        (w,) = report_of(loads, config(taught_watch=[{"key": "tv", "runs": [run], "template": None}]))[
            "taught"
        ]
        self.assertIsNone(w["detections"])
        self.assertEqual(len(w["observations"]), 1)


# ---------------------------------------------------------------------------
# with solar panels: a larger appliance under the step threshold
# ---------------------------------------------------------------------------
class SolarTest(unittest.TestCase):
    """180 W under a 300 W threshold, a compressor of the same power, and
    panels whose production makes the curve noisy by day."""

    MODEL = {
        "id": "taught-180w",
        "power_w": 180,
        "template": {
            "power_w": 180.0, "on_w": 180.0, "off_w": 180.0, "tol_w": 22.0,
            "min_s": 2700, "max_s": 4 * 3600, "reactive_var": -40.0,
        },
    }  # fmt: skip

    def report(self, pv: bool, models=()) -> dict:
        loads = [
            Compressor(DAY0 - 3 * HOUR, DAY0 + DAY, 185, 170, 540, 2040, seed=1, var=60),
            pump(at=6.0),
            Steady(DAY0 + 20 * HOUR, DAY0 + 22 * HOUR, 180, var=-40.0),
            Steady(DAY0 + 4 * HOUR, DAY0 + 5.5 * HOUR, 180, var=-40.0),
        ]
        kwargs = {"pv_peak_w": 3000.0, "solar_noise": 0.01} if pv else {}
        hist = cold_day(loads, seed=11, **kwargs)
        hist[PF] = power_factor_history(hist[GRID], loads)
        cfg = config(pv_entity=PV if pv else None, small_models=list(models))
        return analyze(hist, cfg, DAY0, DAY0 + DAY, local_hour=HOUR_OF)

    def check(self, pv: bool) -> None:
        report = self.report(pv, [self.MODEL])
        uses = taught_uses(report)
        self.assertEqual([round((u["start"] - DAY0) / HOUR, 1) for u in uses], [4.0, 20.0])
        for u in uses:
            self.assertAlmostEqual(u["power_w"], 180, delta=15)
            self.assertAlmostEqual(
                u["end"] - u["start"], (1.5 if u["start"] < DAY0 + 12 * HOUR else 2) * HOUR, delta=120
            )
        # nothing of the compressor's, and the cold appliance is followed as without the template
        self.assertEqual(report["cold"], self.report(pv)["cold"])
        self.assertTrue(report["cold"])

    def test_without_panels(self):
        self.check(False)

    def test_with_panels(self):
        self.check(True)


# ---------------------------------------------------------------------------
# teaching: the days of a plug, as the add-on keeps them
# ---------------------------------------------------------------------------
def export(days=8, pf=True, first_day=DAY0, twice=True) -> tuple[dict, list]:
    """Days of a fridge, a pump, a fan of 100 W in the afternoon and a
    television of 100 W with a plug (the evening, and the morning with
    ``twice``): ``(histories, the television's uses)``."""
    first, last = first_day - DAY, first_day + days * DAY + 6 * HOUR
    cold = Compressor(first, last, 100, 90, 540, 2040, seed=1, var=30)
    evenings = [(20, 2), (19, 3), (20.5, 1.5), (18, 2), (21, 1.2), (19.5, 2.5), (20, 2), (18.5, 3)]
    sets = []
    for i in range(days):
        at, hours = evenings[i % len(evenings)]
        sets.append(tv(first_day + i * DAY, at, hours))
        if twice:
            sets.append(tv(first_day + i * DAY, 7.0 + 0.25 * (i % 3), 1.0 + 0.2 * (i % 2)))
    fans = [fan(first_day + i * DAY) for i in range(days)]
    pumps = [pump(first_day + i * DAY) for i in range(-1, days + 1)]
    loads = [cold, *sets, *fans, *pumps]
    hist: dict = {GRID: []}
    for i in range(-1, days + 1):
        day0 = first_day + i * DAY
        rows = cold_day(loads, day0=day0, seed=60 + i)[GRID]
        hist[GRID] += [(t, v) for t, v in rows if day0 <= t < day0 + DAY and t < last]
    if pf:
        hist[PF] = power_factor_history(hist[GRID], loads)
    # the plug reads 7 % less than the house curve, every 40 s, and only its changes are recorded
    hist[PLUG] = plug_history(
        lambda t: round(sum(s.power_at(t) for s in sets) * 0.93), first, last, every_s=40.0, seed=3
    )
    return hist, sets


def taught_days(hist: dict, cfg: AnalysisConfig, days: int, first_day=DAY0):
    """The add-on's nights, one after the other: ``(summaries, registry)``."""
    points = parse_numeric(hist[PLUG])
    summaries: dict[str, dict] = {}
    registry = None
    for i in range(days):
        start = first_day + i * DAY
        day = f"2027-01-{15 + i:02d}"
        gt = teaching.day_truth(TV["key"], PLUG, points, start, start + DAY)
        runs = [Run.from_dict(r) for r in gt["runs"]]
        cfg.small_models = small_models(registry)
        cfg.taught_watch = [teaching.watch_of(TV, runs, summaries, day, points)]
        window = {e: [r for r in rows if start - 3 * HOUR <= r[0] < start + DAY] for e, rows in hist.items()}
        report = analyze(window, cfg, start, start + DAY, local_hour=HOUR_OF)
        teaching.attach([gt], report.pop("taught"))
        report["ground_truth"] = [gt]
        summaries[day] = summary(report)
        registry = update_registry(registry, summaries, start + DAY, local_hour=HOUR_OF)
    return summaries, registry


def status(summaries, registry, adaptive=True, **kwargs) -> dict:
    return teaching.status(
        TV, summaries, registry, DAY0 + 9 * DAY, 300.0, visible_w=40.0, adaptive=adaptive, **kwargs
    )


class TeachingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist, cls.sets = export()
        cls.summaries, cls.registry = taught_days(cls.hist, config(), 5)
        cls.blind_hist, _ = export(pf=False)
        cls.blind_summaries, cls.blind_registry = taught_days(cls.blind_hist, config(pf=False), 5)

    def test_each_day_keeps_what_the_curve_showed(self):
        (gt,) = self.summaries["2027-01-15"]["ground_truth"]
        self.assertEqual(len(gt["runs"]), 2)
        for r in gt["runs"]:
            self.assertEqual(r["power_w"], 93)  # the plug's
            self.assertAlmostEqual(r["house"]["on_w"], 100, delta=8)  # the curve's
            self.assertAlmostEqual(r["house"]["off_w"], 100, delta=8)
        self.assertNotIn("detections", gt)  # no template on the first day

    def test_the_template_is_rehearsed_from_the_days_before_only(self):
        """Two days, four runs seen: the third day is the first rehearsed,
        with a template that has not seen it."""
        rehearsed = [d for d, s in self.summaries.items() if "detections" in s["ground_truth"][0]]
        self.assertEqual(rehearsed, ["2027-01-17", "2027-01-18", "2027-01-19"])

    def test_ready_once_the_rehearsals_pass_the_bar(self):
        st = status(self.summaries, self.registry)
        small = st["small"]
        self.assertEqual((small["state"], small["observed"], small["seen"]), ("ready", 10, 10))
        self.assertEqual(small["evaluated_days"], 3)
        self.assertAlmostEqual(small["template"]["power_w"], 100, delta=6)
        self.assertAlmostEqual(small["template"]["reactive_var"], -40, delta=10)
        ev = st["evaluation"]
        self.assertEqual((ev["uses"], ev["found"], ev["detections"], ev["correct"]), (6, 6, 6, 6))
        self.assertEqual((ev["recall"], ev["precision"]), (1.0, 1.0))
        self.assertGreater(ev["inside_ratio"], 0.9)
        self.assertLess(ev["outside_ratio"], 0.05)
        self.assertEqual(len(st["per_day"]), 3)
        self.assertEqual(st["signature"]["id"], "taught-100w")
        self.assertFalse(st["signature"]["in_registry"])
        self.assertFalse(st["learned"]["recognisable"])

    def test_still_learning_before_five_rehearsed_uses(self):
        days = {d: s for d, s in self.summaries.items() if d <= "2027-01-18"}
        st = status(days, self.registry)
        self.assertEqual((st["small"]["state"], st["evaluation"]["uses"]), ("learning", 4))
        with self.assertRaises(teaching.TeachingError) as ctx:
            teaching.apply(TV, days, copy.deepcopy(self.registry), 0.0, 300.0, visible_w=40.0, adaptive=True)
        self.assertEqual(ctx.exception.code, "not_validated")
        first = {d: s for d, s in self.summaries.items() if d <= "2027-01-15"}
        st = status(first, None)
        self.assertEqual(
            (st["small"]["state"], st["small"]["template"], st["evaluation"]), ("learning", None, None)
        )
        self.assertIsNone(st["signature"])

    def test_unreliable_without_the_reactive_power(self):
        """On the active power alone the fan is the television: half of
        the rehearsed detections are wrong, Finish is not offered."""
        st = status(self.blind_summaries, self.blind_registry)
        ev = st["evaluation"]
        self.assertEqual(st["small"]["state"], "unreliable")
        self.assertEqual((ev["uses"], ev["found"]), (6, 6))
        self.assertEqual((ev["detections"], ev["correct"]), (9, 6))
        self.assertGreater(ev["outside_ratio"], 0.4)
        self.assertNotIn("reactive_var", st["small"]["template"])
        registry = copy.deepcopy(self.blind_registry)
        with self.assertRaises(teaching.TeachingError) as ctx:
            teaching.apply(TV, self.blind_summaries, registry, 0.0, 300.0, visible_w=40.0, adaptive=True)
        self.assertEqual(ctx.exception.code, "not_validated")
        self.assertEqual(registry, self.blind_registry)

    def test_finish_makes_a_signature_of_its_own(self):
        registry = copy.deepcopy(self.registry)
        sig, created, learned = teaching.apply(
            TV, self.summaries, registry, 123.0, 300.0, visible_w=40.0, adaptive=True
        )
        self.assertTrue(created)
        self.assertEqual((sig["id"], sig["kind"], sig["band"]), ("taught-100w", "small", "small"))
        self.assertEqual((sig["label"], sig["appliance"]), ("Television", "appliance:tv"))
        self.assertEqual(sig["taught"]["entity_id"], PLUG)
        self.assertAlmostEqual(sig["taught"]["template"]["on_w"], 100, delta=8)
        self.assertAlmostEqual(sig["reactive_var"], -40, delta=10)
        self.assertNotIn("expected", sig)
        self.assertTrue(is_taught(sig))
        self.assertIn(sig, registry["signatures"])
        self.assertEqual(learned["power_w"], 93)
        st = status(self.summaries, registry)
        self.assertTrue(st["signature"]["in_registry"])
        # taught again: the template is replaced, no second signature
        again, created, _ = teaching.apply(
            TV, self.summaries, registry, 456.0, 300.0, visible_w=40.0, adaptive=True
        )
        self.assertFalse(created)
        self.assertIs(again, sig)
        self.assertEqual(sig["taught"]["at"], 456.0)

    def test_another_appliance_s_taught_signature_is_a_conflict(self):
        registry = copy.deepcopy(self.registry)
        sig, _, _ = teaching.apply(TV, self.summaries, registry, 1.0, 300.0, visible_w=40.0, adaptive=True)
        sig["appliance"] = "appliance:other"
        self.assertEqual(status(self.summaries, registry)["conflict"]["appliance"], "appliance:other")
        with self.assertRaises(teaching.TeachingError) as ctx:
            teaching.apply(TV, self.summaries, registry, 2.0, 300.0, visible_w=40.0, adaptive=True)
        self.assertEqual(ctx.exception.code, "conflict")

    def test_without_the_adaptive_threshold_it_is_refused_as_before(self):
        st = status(self.summaries, self.registry, adaptive=False)
        self.assertNotIn("small", st)
        self.assertEqual(st["evaluation"]["found"], 0)
        self.assertTrue(st["learned"]["visible"])
        with self.assertRaises(teaching.TeachingError) as ctx:
            teaching.apply(TV, self.summaries, {}, 0.0, 300.0, visible_w=40.0)
        self.assertEqual(ctx.exception.code, "not_recognisable")

    def test_under_the_noise_of_the_curve_it_is_refused(self):
        """The floor is the measured noise of the curve, not a fixed power."""
        st = teaching.status(TV, self.summaries, None, 0.0, 300.0, visible_w=120.0, adaptive=True)
        self.assertNotIn("small", st)
        self.assertFalse(st["learned"]["visible"])
        with self.assertRaises(teaching.TeachingError) as ctx:
            teaching.apply(TV, self.summaries, {}, 0.0, 300.0, visible_w=120.0, adaptive=True)
        self.assertEqual(ctx.exception.code, "not_recognisable")

    def test_an_appliance_above_the_threshold_is_learned_as_before(self):
        runs, _ = runs_of([(0.0, 0.0), (100.0, 2000.0), (400.0, 0.0), (90000.0, 0.0)], 0.0, 86400.0)
        self.assertFalse(teaching.is_small(learn(runs, 300.0, visible_w=40.0), True))
        self.assertFalse(teaching.is_small(None, True))

    def test_unseen_when_the_curve_shows_too_few_runs(self):
        days = copy.deepcopy(self.summaries)
        for s in days.values():
            for r in s["ground_truth"][0]["runs"]:
                r["house"] = {k: r["house"][k] for k in ("start", "end", "plug_w")}
        st = status(days, None)
        self.assertEqual((st["small"]["state"], st["small"]["seen"]), ("unseen", 0))
        self.assertIsNone(st["signature"])


class ScoreTest(unittest.TestCase):
    RUNS = [{"start": 1000, "end": 8200, "power_w": 93, "energy_kwh": 0.186}]
    COVERED = [(0.0, 86400.0)]

    def score(self, detections, runs=None, usual=93.0) -> dict:
        dets = [{"start": a, "end": b, "power_w": 100} for a, b in detections]
        return teaching.evaluate_small(runs or self.RUNS, dets, self.COVERED, usual)

    def test_one_detection_that_is_the_use(self):
        ev = self.score([(1000, 8200)])
        self.assertEqual((ev["uses"], ev["found"], ev["detections"], ev["correct"]), (1, 1, 1, 1))
        self.assertAlmostEqual(ev["inside_kwh"], 0.2, delta=0.001)
        self.assertEqual(ev["outside_kwh"], 0)

    def test_fragments_do_not_find_it(self):
        ev = self.score([(1000, 3000), (3600, 5600), (6000, 8000)])
        self.assertEqual((ev["found"], ev["covered"], ev["correct"]), (0, 1, 3))

    def test_a_detection_three_times_too_long_does_not_either(self):
        ev = self.score([(1000, 23000)])
        self.assertEqual((ev["found"], ev["covered"], ev["correct"], ev["false"]), (0, 1, 0, 1))
        self.assertAlmostEqual(ev["outside_kwh"], 100 * 14800 / 3.6e6, delta=0.001)

    def test_a_detection_elsewhere_is_wrong(self):
        ev = self.score([(1000, 8200), (30000, 37000)])
        self.assertEqual((ev["found"], ev["detections"], ev["correct"], ev["false"]), (1, 2, 1, 1))

    def test_a_run_at_another_power_is_not_a_use_to_find(self):
        runs = [*self.RUNS, {"start": 20000, "end": 30000, "power_w": 50, "energy_kwh": 0.14}]
        ev = self.score([(1000, 8200), (20000, 30000)], runs)
        self.assertEqual((ev["uses"], ev["found"], ev["detections"], ev["correct"]), (1, 1, 2, 2))

    def test_a_detection_while_the_plug_did_not_report_is_not_judged(self):
        dets = [{"start": 90000, "end": 95000, "power_w": 100}]
        self.assertEqual(teaching.evaluate_small(self.RUNS, dets, self.COVERED)["detections"], 0)

    def test_the_rates_over_the_days(self):
        ev = teaching.merge_small([self.score([(1000, 8200)]), self.score([(30000, 37000)])])
        self.assertEqual((ev["uses"], ev["found"], ev["recall"], ev["precision"]), (2, 1, 0.5, 0.5))
        self.assertAlmostEqual(ev["inside_ratio"], 0.2 / 0.372, delta=0.01)
        empty = teaching.merge_small([self.score([])])
        self.assertEqual((empty["recall"], empty["precision"], empty["f1"]), (0.0, None, None))


# ---------------------------------------------------------------------------
# the registry: a signature of its own next to the blind one
# ---------------------------------------------------------------------------
class RegistryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Five days of teaching, Finish, then three days without the plug."""
        cls.hist, cls.sets = export()
        cfg = config()
        cls.summaries, registry = taught_days(cls.hist, cfg, 5)
        cls.sig, _, _ = teaching.apply(
            TV, cls.summaries, registry, DAY0 + 5 * DAY, 300.0, visible_w=40.0, adaptive=True
        )
        cls.template = copy.deepcopy(cls.sig["taught"])
        cls.reports = {}
        for i in range(5, 8):
            start = DAY0 + i * DAY
            day = f"2027-01-{15 + i:02d}"
            cfg.small_models, cfg.taught_watch = small_models(registry), []
            window = {
                e: [r for r in rows if start - 3 * HOUR <= r[0] < start + DAY]
                for e, rows in cls.hist.items()
                if e != PLUG
            }
            cls.reports[day] = analyze(window, cfg, start, start + DAY, local_hour=HOUR_OF)
            cls.summaries[day] = summary(cls.reports[day])
            registry = update_registry(registry, cls.summaries, start + DAY, local_hour=HOUR_OF)
        cls.registry = registry

    def sig_of(self, sid: str) -> dict:
        return next(s for s in self.registry["signatures"] if s["id"] == sid)

    def test_its_uses_are_found_once_the_plug_is_gone(self):
        for i, (day, report) in enumerate(self.reports.items(), 5):
            uses = taught_uses(report)
            mine = [s for s in self.sets if DAY0 + i * DAY <= s.start < DAY0 + (i + 1) * DAY]
            self.assertEqual(len(uses), len(mine), day)
            for u, s in zip(uses, sorted(mine, key=lambda s: s.start), strict=True):
                self.assertAlmostEqual(u["start"], s.start, delta=60)
                self.assertAlmostEqual(u["end"], s.end, delta=60)

    def test_the_signature_keeps_what_was_taught_and_counts_its_uses(self):
        sig = self.sig_of("taught-100w")
        self.assertEqual(sig["taught"], self.template)
        self.assertEqual((sig["label"], sig["appliance"]), ("Television", "appliance:tv"))
        self.assertEqual((sig["count"], sig["days_seen"]), (6, 3))
        self.assertGreater(sig["energy_kwh"], 0.9)
        self.assertEqual(len(sig["occurrences"]), 6)

    def test_the_blind_signature_lives_next_to_it(self):
        """The fan of the same power: its uses made a blind signature
        during the teaching, and it keeps them."""
        blind = [s for s in self.registry["signatures"] if s["kind"] == "small" and not is_taught(s)]
        fans = [s for s in blind if abs(s.get("reactive_var", 0) - 80) < 20]
        self.assertEqual(len(fans), 1)
        self.assertGreaterEqual(fans[0]["count"], 3)
        self.assertNotEqual(fans[0]["id"], "taught-100w")
        for report in self.reports.values():
            others = [a for a in report["activations"] if a.get("small") and not a.get("taught")]
            self.assertEqual(len(others), 1)  # the fan's use of the day
            self.assertAlmostEqual(others[0]["reactive_var"], 80, delta=20)

    def test_the_matcher_follows_the_mark(self):
        m = Matcher(self.registry)
        report = self.reports["2027-01-21"]
        (fan_use,) = [a for a in report["activations"] if a.get("small") and not a.get("taught")]
        self.assertEqual({m.match(a) for a in taught_uses(report)}, {"taught-100w"})
        self.assertNotIn(m.match(fan_use), (None, "taught-100w"))
        # a blind use of the television's power and reactive power is not given to it
        stray = {**taught_uses(report)[0]}
        stray.pop("taught")
        self.assertNotEqual(m.match(stray), "taught-100w")
        self.assertIsNone(
            nearest_signature({"signatures": [self.sig_of("taught-100w")]}, "small", "small", 100)
        )

    def test_the_models_given_back_to_the_analysis(self):
        models = {m["id"]: m for m in small_models(self.registry)}
        self.assertEqual(models["taught-100w"]["template"], self.template["template"])
        self.assertTrue(all("template" not in m for sid, m in models.items() if sid != "taught-100w"))

    def test_without_uses_it_is_carried_and_never_forgotten(self):
        later = update_registry(self.registry, {}, DAY0 + 400 * DAY, local_hour=HOUR_OF)
        (sig,) = [s for s in later["signatures"] if s["id"] == "taught-100w"]
        self.assertEqual(sig["taught"], self.template)
        self.assertLess(sig["weight"], 0.01)
        # its appliance was deleted (no label any more): it fades out like any other
        unnamed = copy.deepcopy(self.registry)
        for s in unnamed["signatures"]:
            if is_taught(s):
                s["label"] = s["appliance"] = None
        soon = update_registry(unnamed, {}, DAY0 + 9 * DAY, local_hour=HOUR_OF)
        self.assertTrue([s for s in soon["signatures"] if is_taught(s)])
        gone = update_registry(unnamed, {}, DAY0 + 400 * DAY, local_hour=HOUR_OF)
        self.assertFalse([s for s in gone["signatures"] if is_taught(s)])

    def test_a_mark_the_registry_does_not_know_is_a_blind_use(self):
        """The signature was deleted: its old uses are long small uses, with
        the fan's (8) and those the blind search made of the television
        while its plug was teaching (10)."""
        gone = {**self.registry, "signatures": [s for s in self.registry["signatures"] if not is_taught(s)]}
        again = update_registry(gone, self.summaries, DAY0 + 8 * DAY, local_hour=HOUR_OF)
        self.assertFalse([s for s in again["signatures"] if is_taught(s)])
        self.assertEqual(sum(s["count"] for s in again["signatures"] if s["kind"] == "small"), 8 + 10 + 6)


# ---------------------------------------------------------------------------
# the nightly self-test: the plug kept as a sub-meter
# ---------------------------------------------------------------------------
class SelfTestTest(unittest.TestCase):
    def test_the_taught_signature_is_tested_when_its_plug_is_a_sub_meter(self):
        t = RegistryTest
        t.setUpClass()
        day0 = DAY0 + 6 * DAY
        window = {e: [r for r in rows if day0 - 3 * HOUR <= r[0] < day0 + DAY] for e, rows in t.hist.items()}
        cfg = config(small_models=small_models(t.registry), submeters=[SubmeterConfig(PLUG, "Television")])
        hidden = selftest.hidden_config(cfg, PLUG)
        points = parse_numeric(window[PLUG])
        test = selftest.hide_and_find(
            "2027-01-21", PLUG, "Television", points, day0, day0 + DAY,
            lambda: analyze(window, hidden, day0, day0 + DAY, local_hour=HOUR_OF),
            t.registry, [], 0.0, "appliance:tv", 300.0, visible_w=40.0,
        )  # fmt: skip
        self.assertEqual(test["status"], selftest.TESTED)
        self.assertEqual(test["signature"]["id"], "taught-100w")
        ev = test["evaluation"]
        self.assertEqual((ev["uses"], ev["found"], ev["detections"], ev["correct"]), (2, 2, 2, 2))
        # another small plug, that taught nothing, is still not testable
        other = selftest.hide_and_find(
            "2027-01-21", "sensor.other", "Other", points, day0, day0 + DAY, lambda: {}, t.registry, [], 0.0,
            None, 300.0, visible_w=40.0,
        )  # fmt: skip
        self.assertEqual(other["status"], selftest.NOT_RECOGNISABLE)


# ---------------------------------------------------------------------------
# the add-on: the nightly analysis and the API
# ---------------------------------------------------------------------------
class HouseHA:
    """Serves the synthetic export as Home Assistant's recorder."""

    def __init__(self, hist: dict):
        self.hist = hist

    def snapshot(self):
        snap = snapshot()
        snap["states"].append(
            {
                "entity_id": PLUG,
                "state": "1",
                "attributes": {"device_class": "power", "unit_of_measurement": "W"},
            }
        )
        return snap

    def history(self, entities, start, end):
        return {
            e: [r for r in self.hist.get(e, []) if start <= r[0] < end] for e in entities if e in self.hist
        }


class AnalyzerTest(unittest.TestCase):
    def test_the_nights_of_a_teaching_plug(self):
        first = midnight(TODAY) - 6 * DAY
        hist, _ = export(days=6, pf=False, first_day=first)
        options = {"backfill_days": 30, "adaptive_threshold": True, "cold_appliances": True}
        with tempfile.TemporaryDirectory() as tmp:
            analyzer, store = make_analyzer(tmp, HouseHA(hist), options)
            analyzer.set_appliances(validate({"appliances": [TV]}))
            for i in range(6, 0, -1):
                report = analyzer.analyze_day(TODAY - dt.timedelta(days=i))
                self.assertNotIn("taught", report)
            (gt,) = report["ground_truth"]
            self.assertTrue(all("house" in r for r in gt["runs"]))
            self.assertIn("detections", gt)
            self.assertEqual(report["energy_kwh"]["submetered"], 0)  # the plug is not subtracted
            (st,) = route(analyzer, store, "GET", "/api/teaching", b"")[1]["teachers"]
            self.assertEqual((st["days"], st["uses"]), (6, 12))
            small = st["small"]
            # without the reactive power the fan is taken for it: the add-on says so, and refuses
            self.assertEqual(small["state"], "unreliable")
            self.assertEqual(small["evaluated_days"], 4)
            self.assertLess(st["evaluation"]["precision"], 0.8)
            code, body = route(analyzer, store, "POST", "/api/teaching", b'{"appliance": "appliance:tv"}')
            self.assertEqual((code, body["error"]), (422, "not_validated"))

    def test_without_the_option_the_plug_is_only_a_small_plug(self):
        first = midnight(TODAY) - 2 * DAY
        hist, _ = export(days=2, pf=False, first_day=first)
        with tempfile.TemporaryDirectory() as tmp:
            analyzer, store = make_analyzer(tmp, HouseHA(hist))
            analyzer.set_appliances(validate({"appliances": [TV]}))
            report = analyzer.analyze_day(TODAY - dt.timedelta(days=1))
            (gt,) = report["ground_truth"]
            self.assertFalse(any("house" in r for r in gt["runs"]))
            (st,) = route(analyzer, store, "GET", "/api/teaching", b"")[1]["teachers"]
            self.assertNotIn("small", st)
            code, body = route(analyzer, store, "POST", "/api/teaching", b'{"appliance": "appliance:tv"}')
            self.assertEqual((code, body["error"]), (422, "not_recognisable"))


# ---------------------------------------------------------------------------
# the benchmark: teach, remove the plug, score the days after
# ---------------------------------------------------------------------------
class BenchmarkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist, _ = export(twice=False)
        teach = [(PLUG, "Television")]
        cls.result = benchmark.run(cls.hist, config(), TZ, truths=teach, teach=teach, teach_days=5)
        cls.without = benchmark.run(cls.hist, config(pf=False), TZ, teach=teach, teach_days=5)

    def test_the_teaching(self):
        (t,) = self.result["taught"]
        self.assertEqual(t["teach_days"], [f"2027-01-{d}" for d in range(15, 20)])
        self.assertEqual((t["observed"], t["seen"], t["signature"]), (5, 5, "taught-100w"))
        self.assertAlmostEqual(t["template"]["reactive_var"], -40, delta=10)
        # one use a day: two rehearsed uses in five days, the add-on would not offer Finish yet
        self.assertEqual((t["state"], t["rehearsal"]["uses"], t["rehearsal"]["found"]), ("learning", 2, 2))

    def test_the_days_after_it(self):
        h = self.result["taught"][0]["held_out"]
        self.assertEqual(h["days"], ["2027-01-20", "2027-01-21", "2027-01-22"])
        self.assertEqual((h["uses"], h["found"], h["detections"], h["correct"]), (3, 3, 3, 3))
        self.assertEqual([s["found"] for s in h["sessions"]], [True] * 3)
        self.assertEqual(h["false_uses"], [])
        self.assertLess(h["outside_ratio"], 0.05)
        # every use of that power, for comparison: the fan's are among them
        (truth,) = self.result["truths"]
        self.assertEqual(len(truth["sessions"]), 8)
        self.assertEqual(len(truth["per_day"]), 8)
        self.assertGreater(truth["outside_ratio"], 0.8)

    def test_without_the_reactive_power_the_fan_is_taken(self):
        h = self.without["taught"][0]["held_out"]
        self.assertEqual((h["uses"], h["found"]), (3, 3))
        self.assertEqual((h["detections"], h["correct"]), (6, 3))
        self.assertEqual(len(h["false_uses"]), 3)
        self.assertGreater(h["outside_ratio"], 0.8)

    def test_table_and_command_line(self):
        text = benchmark.table(self.result)
        self.assertIn("taught appliance Television: its plug taught on 5 day(s)", text)
        self.assertIn("Finish not offered", text)
        self.assertIn("3 of 3 use(s) found whole, 3 of 3 detection(s) right", text)
        self.assertIn("not the appliance:", benchmark.table(self.without))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(["x.csv", "--grid", GRID, "--teach", PLUG])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(["x.csv", "--grid", GRID, "--adaptive", "--teach", PLUG, "--teach-days", "0"])

    def test_no_run_of_the_plug_teaches_nothing(self):
        hist = {**self.hist, PLUG: [(t, "0.0") for t, _ in self.hist[PLUG]]}
        result = benchmark.run(hist, config(), TZ, teach=[(PLUG, "Television")], teach_days=3)
        (t,) = result["taught"]
        self.assertEqual((t["signature"], t["error"]), (None, "not_learned"))
        self.assertIn("no signature (not_learned)", benchmark.table(result))


# ---------------------------------------------------------------------------
# the benchmark: a plug that teaches on every day, as in the service (#222)
# ---------------------------------------------------------------------------
class RehearseTest(unittest.TestCase):
    """``--rehearse``: each day the rehearsal of the template the days before
    taught, which is what the service's report stores as the detections of
    the plug's ground truth."""

    @classmethod
    def setUpClass(cls):
        first = midnight(TODAY) - 6 * DAY
        cls.hist, _ = export(days=6, pf=False, first_day=first)
        options = {"backfill_days": 30, "adaptive_threshold": True, "cold_appliances": True}
        cls.reports = {}
        with tempfile.TemporaryDirectory() as tmp:
            analyzer, _ = make_analyzer(tmp, HouseHA(cls.hist), options)
            analyzer.set_appliances(validate({"appliances": [TV]}))
            for i in range(6, 0, -1):
                day = TODAY - dt.timedelta(days=i)
                cls.reports[day.isoformat()] = analyzer.analyze_day(day)
        cls.plug = [(PLUG, TV["key"])]
        cls.result = benchmark.run(cls.hist, config(pf=False), dt.UTC, devices=[], rehearse=cls.plug)

    def service_detections(self, day: str):
        (gt,) = [g for g in self.reports[day]["ground_truth"] if g["key"] == TV["key"]]
        return gt.get("detections")

    def test_every_day_the_service_s_rehearsal(self):
        (r,) = self.result["rehearsed"]
        self.assertEqual(r["days"], sorted(self.reports))
        self.assertNotIn("taught", self.result)  # it never finishes
        rehearsed = 0
        for p in r["per_day"]:
            theirs = self.service_detections(p["day"])
            self.assertTrue(benchmark._same_spans(p["detections"], theirs), p["day"])
            rehearsed += p["detections"] is not None
            self.assertEqual(p["template"] is None, p["detections"] is None)
        # the first days teach a template, then every day rehearses it
        self.assertEqual(rehearsed, 4)
        scored = [p["score"] for p in r["per_day"] if "score" in p]
        self.assertEqual(r["evaluation"]["uses"], sum(s["uses"] for s in scored))

    def test_compared_with_the_stored_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            hist, rep = pathlib.Path(tmp, "hist"), pathlib.Path(tmp, "reports")
            hist.mkdir()
            rep.mkdir()
            pathlib.Path(hist, "h.json").write_text(json.dumps(self.hist))
            for day, report in self.reports.items():
                pathlib.Path(rep, f"report-{day}.json").write_text(json.dumps(report))
            # one day the service rehearsed otherwise
            last = max(self.reports)
            other = copy.deepcopy(self.reports[last])
            for g in other["ground_truth"]:
                g["detections"] = g["detections"][:1]
            pathlib.Path(rep, f"report-{last}.json").write_text(json.dumps(other))
            pathlib.Path(rep, "notes.json").write_text("[]")  # not a report: ignored
            out = pathlib.Path(tmp, "out.json")
            args = [str(hist), "--grid", GRID, "--adaptive", "--cold", "--tz", "UTC", "--device", "none"]
            args += ["--rehearse", f"{PLUG}={TV['key']}", "--service-reports", str(rep), "--json", str(out)]
            text = io.StringIO()
            with contextlib.redirect_stdout(text), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(benchmark.main(args), 0)
            (r,) = json.loads(out.read_text())["rehearsed"]
        self.assertEqual(r["service_same"], [5, 6])
        (p,) = [p for p in r["per_day"] if p["day"] == last]
        self.assertFalse(p["service"]["same"])
        self.assertEqual(len(p["service"]["detections"]), 1)
        self.assertIn("the same rehearsal as the service's on 5 of 6 day(s)", text.getvalue())
        self.assertIn(f"{last}: template", text.getvalue())
        self.assertIn("the service's differs", text.getvalue())
        self.assertIn("rehearsed appliance appliance:tv: its plug taught on 6 day(s)", text.getvalue())

    def test_the_template_comes_from_the_stored_days(self):
        """A day the service stored is learned from as the service has it:
        a stored day without what the house curve showed teaches nothing."""
        blind = copy.deepcopy(self.reports)
        for report in blind.values():
            for g in report["ground_truth"]:
                for run in g.get("runs") or []:
                    run.pop("house", None)
        result = benchmark.run(
            self.hist, config(pf=False), dt.UTC, devices=[], rehearse=self.plug, service_reports=blind
        )
        (r,) = result["rehearsed"]
        self.assertTrue(all(p["template"] is None and p["detections"] is None for p in r["per_day"]))
        # the analysed days still observed: those are not what the template is learned from
        self.assertGreater(r["observed"], 0)

    def test_command_line(self):
        for args in (
            ["--rehearse", PLUG],  # needs --adaptive
            ["--adaptive", "--rehearse", PLUG, "--teach", PLUG],  # one or the other
            ["--adaptive", "--service-reports", "x"],  # needs --rehearse
        ):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                benchmark.main(["x.csv", "--grid", GRID, *args])


if __name__ == "__main__":
    unittest.main()
