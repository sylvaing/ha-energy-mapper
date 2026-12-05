"""Operation-state loads: what the curve shows during their runs is counted
once (#130).

Synthetic houses only: a dishwasher followed by its operation state (a pump
all along, two heatings), and other appliances used before, during and after
its runs.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, SwitchedLoadConfig, analyze  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.cycles import HEAT, MOTOR, CycleActivation, Phase  # noqa: E402
from nilm_core.groundtruth import detections  # noqa: E402
from nilm_core.known import (  # noqa: E402
    RUN,
    Envelope,
    KnownLoad,
    like_run,
    own_uses,
    run_shares,
    settle_runs,
)
from nilm_core.registry import Matcher  # noqa: E402
from nilm_core.report import settle_known  # noqa: E402
from synth import DAY0, HOUR, House, Steady  # noqa: E402
from teaching import ENVELOPE_MIN_USES, envelope_of  # noqa: E402
from test_addon import TODAY, FakeHA, make_analyzer, midnight  # noqa: E402

GRID = "sensor.grid_power"
STATE = "sensor.dishwasher_state"
DRYER = "sensor.dryer_state"
MIN = 60.0
DAY = 24 * HOUR
A = DAY0 + 14 * HOUR  # the dishwasher starts
B = A + 2 * HOUR  # ... and stops
# its cycle: a 100 W pump all along, 2 kW heatings at +15 min (15 min) and +80 min (10 min)
HEATS = ((15 * MIN, 15 * MIN), (80 * MIN, 10 * MIN))
PUMP_W, HEAT_W = 100.0, 2000.0
TRUTH = (PUMP_W * 2 * HOUR + HEAT_W * sum(d for _, d in HEATS)) / 3.6e6  # 1.033 kWh


def dishwasher(a=A, heat_w=HEAT_W):
    return [Steady(a, a + 2 * HOUR, PUMP_W), *(Steady(a + o, a + o + d, heat_w) for o, d in HEATS)]


def envelope(**kw):
    phases = [Phase(MOTOR, 0, 15 * MIN, PUMP_W)]
    for o, d in HEATS:
        phases.append(Phase(HEAT, o, d, HEAT_W + PUMP_W))
    return Envelope(phases=phases, **kw)


def states(*periods, on="run", off="stop"):
    out = [(DAY0 - 3 * HOUR, off)]
    for a, b in periods:
        out += [(a, on), (b, off)]
    return out


def run(loads, env=None, runs=((A, B),), extra=()):
    hist = House(base_w=250, loads=loads, noise_w=8, seed=7).histories(DAY0 - 3 * HOUR, DAY0 + DAY, dt=10)
    hist[STATE] = states(*runs)
    cfg = AnalysisConfig(grid_entity=GRID)
    cfg.switched_loads = [SwitchedLoadConfig(STATE, "Dishwasher", ("run",), envelope=env)]
    for entity, name, periods in extra:
        hist[entity] = states(*periods)
        cfg.switched_loads.append(SwitchedLoadConfig(entity, name, ("run",)))
    return analyze(hist, cfg, DAY0, DAY0 + DAY, local_hour=lambda ts: int((ts - DAY0) // HOUR) % 24)


def near(report, power, tol=150):
    return [x for x in report["activations"] if abs(x["power_w"] - power) <= tol]


class OwnHeatingsTests(unittest.TestCase):
    """The heatings of the appliance are found by the curve during its run:
    they are its own, not uses of their own."""

    def check(self, env):
        r = run(dishwasher(), env)
        self.assertEqual(r["activations"], [])
        self.assertEqual(r["signatures"], [])
        self.assertEqual(len(r["own_uses"]), 2)
        self.assertEqual({u["load"] for u in r["own_uses"]}, {STATE})
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.06)
        self.assertEqual(r["energy_kwh"]["signatures"], {})

    def test_before_anything_is_known(self):
        self.check(None)

    def test_with_its_learned_cycle(self):
        self.check(envelope())

    def test_candidate_cycle_still_reported(self):
        # the curve can still learn the appliance's own signature (#79, #26)
        self.assertTrue(run(dishwasher(), envelope())["cycles"])


class OtherApplianceTests(unittest.TestCase):
    def setUp(self):
        # a 1.2 kW hob for 10 minutes while the dishwasher only pumps
        self.hob = Steady(A + 45 * MIN, A + 55 * MIN, 1200.0)

    def test_unknown_load_leaves_it_out_too(self):
        # nothing is known of the dishwasher (#166): a power that weighs
        # little in its run is not its own
        r = run([*dishwasher(), self.hob])
        (hob,) = r["activations"]
        self.assertAlmostEqual(hob["power_w"], 1200, delta=60)
        self.assertEqual(len(r["own_uses"]), 2)
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.06)

    def test_known_load_leaves_it_out(self):
        r = run([*dishwasher(), self.hob], envelope())
        (hob,) = r["activations"]
        self.assertAlmostEqual(hob["power_w"], 1200, delta=60)
        self.assertEqual(len(r["own_uses"]), 2)
        e = r["energy_kwh"]
        self.assertAlmostEqual(e["known"]["Dishwasher"], TRUTH, delta=0.06)
        self.assertAlmostEqual(sum(e["signatures"].values()), 0.2, delta=0.03)
        # never more than the house over the run
        for row in r["curve"]:
            self.assertLessEqual(sum(row["known"].values()) + sum(row["signatures"].values()), row["house"])

    def test_kettle_of_its_heating_power_is_a_limit(self):
        # nothing tells a 2 kW kettle from its 2 kW heating: counted in it, once
        kettle = Steady(A + 50 * MIN, A + 53 * MIN, 2050.0)
        r = run([*dishwasher(), kettle], envelope())
        self.assertEqual(r["activations"], [])
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH + 0.1, delta=0.06)

    def test_long_use_of_its_heating_power_is_not_a_third_heating(self):
        oven = Steady(A + 35 * MIN, A + 75 * MIN, 2000.0)
        r = run([*dishwasher(), oven], envelope())
        (found,) = r["activations"]
        self.assertAlmostEqual(found["end"] - found["start"], 40 * MIN, delta=60)
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.08)

    def test_harder_heating_where_the_cycle_heats(self):
        # another programme heats harder: where its cycle heats, it is its heating
        r = run(dishwasher(heat_w=2700.0), envelope())
        self.assertEqual(r["activations"], [])
        self.assertEqual(len(r["own_uses"]), 2)

    def test_use_across_the_start_is_not_half_claimed(self):
        heater = Steady(A - 10 * MIN, A + 5 * MIN, 1500.0)
        for env in (None, envelope()):
            r = run([*dishwasher(), heater], env)
            (found,) = near(r, 1500)
            self.assertAlmostEqual(found["end"] - found["start"], 15 * MIN, delta=60)
            self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.08)

    def test_use_across_the_end_is_not_half_claimed(self):
        heater = Steady(B - 10 * MIN, B + 20 * MIN, 1500.0)
        for env in (None, envelope()):
            r = run([*dishwasher(), heater], env)
            (found,) = near(r, 1500)
            self.assertAlmostEqual(found["end"] - found["start"], 30 * MIN, delta=60)
            self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.08)

    def test_appliance_outside_the_runs_is_found(self):
        heater = Steady(DAY0 + 9 * HOUR, DAY0 + 9 * HOUR + 20 * MIN, 1500.0)
        r = run([*dishwasher(), heater], envelope())
        (found,) = r["activations"]
        self.assertAlmostEqual(found["power_w"], 1500, delta=60)

    def test_neighbour_before_the_run_does_not_raise_its_baseline(self):
        # an hour of heater ending as the dishwasher starts: its baseline is the quiet house
        heater = Steady(A - 60 * MIN, A - 30, 1500.0)
        r = run([*dishwasher(), heater], envelope())
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH, delta=0.08)


class NothingKnownTests(unittest.TestCase):
    """A load without an envelope (#166): only the uses that look like its
    run are its own."""

    def test_plug_appliance_inside_the_run_stays_a_use(self):
        # a 700 W appliance on a plug, 13 minutes while the dishwasher pumps
        plug = Steady(A + 40 * MIN, A + 53 * MIN, 700.0)
        r = run([*dishwasher(), plug])
        (found,) = r["activations"]
        self.assertAlmostEqual(found["power_w"], 700, delta=40)
        self.assertAlmostEqual(found["end"] - found["start"], 13 * MIN, delta=60)
        self.assertEqual(len(r["own_uses"]), 2)
        self.assertTrue(all(u["power_w"] > 1800 for u in r["own_uses"]))
        e = r["energy_kwh"]
        self.assertAlmostEqual(e["known"]["Dishwasher"], TRUTH, delta=0.06)
        self.assertAlmostEqual(sum(e["signatures"].values()), 0.152, delta=0.03)
        # counted once: never more than the house
        for row in r["curve"]:
            self.assertLessEqual(sum(row["known"].values()) + sum(row["signatures"].values()), row["house"])

    def test_same_as_with_an_envelope(self):
        plug = Steady(A + 40 * MIN, A + 53 * MIN, 700.0)
        bare, known = run([*dishwasher(), plug]), run([*dishwasher(), plug], envelope())
        self.assertEqual(len(bare["activations"]), len(known["activations"]))
        self.assertEqual(len(bare["own_uses"]), len(known["own_uses"]))
        self.assertAlmostEqual(
            bare["energy_kwh"]["known"]["Dishwasher"], known["energy_kwh"]["known"]["Dishwasher"], delta=0.02
        )

    def test_use_of_the_power_of_its_heatings_is_claimed(self):
        # a third, short heating: of the power that makes up the run
        third = Steady(A + 50 * MIN, A + 53 * MIN, 2000.0)
        r = run([*dishwasher(), third])
        self.assertEqual(r["activations"], [])
        self.assertEqual(len(r["own_uses"]), 3)
        self.assertAlmostEqual(r["energy_kwh"]["known"]["Dishwasher"], TRUTH + 0.1, delta=0.06)

    def test_steady_appliance_keeps_its_steps(self):
        # a dryer the curve does not see start (a slow ramp is no step): 500 W
        # all along, and 30 minutes of 350 W more; a 1.9 kW kettle meanwhile
        ramp = [Steady(A - 600 + 20 * k, B, 10.0) for k in range(50)]
        more = Steady(A + 30 * MIN, A + 60 * MIN, 350.0)
        kettle = Steady(A + 80 * MIN, A + 83 * MIN, 1900.0)
        r = run([*ramp, more, kettle], runs=((A - 600, B),))
        (found,) = r["activations"]
        self.assertAlmostEqual(found["power_w"], 1900, delta=80)
        (own,) = r["own_uses"]
        self.assertAlmostEqual(own["power_w"], 350, delta=30)

    def test_shares_and_level(self):
        # two hours at 100 W, two heatings of 2 kW (15 and 10 minutes)
        def w(t):
            return 100.0 + (2000.0 if 900 <= t < 1800 or 4800 <= t < 5400 else 0.0)

        segs = [(float(t), t + 60.0, w(t)) for t in range(0, 7200, 60)]
        heats = [Activation(900.0, 1800.0, 2000.0), Activation(4800.0, 5400.0, 2100.0)]
        plug = Activation(3000.0, 3600.0, 700.0)
        low = Activation(6000.0, 6600.0, 110.0)
        within = [*heats, plug, low]
        shares = run_shares(within, segs)
        self.assertGreater(shares[id(heats[0])], 0.7)
        self.assertEqual(shares[id(heats[0])], shares[id(heats[1])])
        self.assertLess(shares[id(plug)], 0.2)
        # the heatings by their share, the low use by the level of the run
        self.assertEqual(like_run(within, segs), [*heats, low])
        self.assertEqual(run_shares(within, []), dict.fromkeys(map(id, within), 0.0))

    def test_use_inside_two_runs_goes_where_it_weighs_most(self):
        # a 2 kW heating inside two runs: the first one also holds 1 kW of
        # its own before, the second (longer) one is that heating alone
        def w(t):
            return 200.0 + (2000.0 if 3000 <= t < 3600 else 0.0) + (1000.0 if 1000 <= t < 2500 else 0.0)

        points = [(float(t), w(t)) for t in range(-3000, 14000, 10)]
        first = KnownLoad("Dryer", DRYER, 300.0, intervals=[(1000.0, 5000.0)], mode=RUN)
        second = KnownLoad("Dishwasher", STATE, 300.0, intervals=[(2800.0, 9000.0)], mode=RUN)
        use = Activation(3000.0, 3600.0, 2000.0)
        own = settle_runs([(first, None), (second, None)], points, [use], 14000.0)
        self.assertEqual([(load.name, u) for load, u in own], [("Dishwasher", use)])


class NoRunTests(unittest.TestCase):
    def test_day_without_a_run_is_unchanged(self):
        heater = Steady(DAY0 + 9 * HOUR, DAY0 + 9 * HOUR + 20 * MIN, 1500.0)
        r = run([heater], envelope(), runs=())
        self.assertNotIn("own_uses", r)
        self.assertEqual(len(r["activations"]), 1)

    def test_settle_known_without_such_a_load(self):
        cfg = AnalysisConfig(grid_entity=GRID)
        cfg.switched_loads = [SwitchedLoadConfig("switch.heater", "Heater")]
        uses = [Activation(10.0, 20.0, 1000.0)]
        got, own = settle_known(cfg, [KnownLoad("Heater", "switch.heater", 1000.0)], [], uses, 100.0)
        self.assertIs(got, uses)
        self.assertEqual(own, [])


class OverlappingLoadsTests(unittest.TestCase):
    def test_two_loads_do_not_hold_each_other(self):
        # a 600 W dryer from 13:00 to 15:00, the dishwasher from 14:00 to 16:00
        dryer = Steady(A - HOUR, A + HOUR, 600.0)
        r = run([*dishwasher(), dryer], envelope(), extra=[(DRYER, "Dryer", [(A - HOUR, A + HOUR)])])
        e = r["energy_kwh"]["known"]
        self.assertAlmostEqual(e["Dryer"], 1.2, delta=0.12)
        self.assertAlmostEqual(e["Dishwasher"], TRUTH, delta=0.1)
        self.assertEqual(r["activations"], [])


class OwnUsesTests(unittest.TestCase):
    def test_inside_only(self):
        uses = [
            Activation(90.0, 200.0, 2000.0),
            Activation(300.0, 400.0, 500.0),
            Activation(900.0, 1300.0, 2000.0),
        ]
        self.assertEqual(own_uses(uses, 100.0, 1000.0, None, 20.0), uses[:2])

    def test_levels_and_signatures(self):
        env = Envelope(levels=(500.0,), signatures=("cycle-2000w",))
        uses = [Activation(200.0, 300.0, 2000.0), Activation(300.0, 400.0, 540.0)]
        self.assertEqual(own_uses(uses, 100.0, 1000.0, env, 20.0), uses[1:])

    def test_recognised_cycle_of_its_signature_is_the_run(self):
        # after *Finish*: the appliance has its state and its signature
        phases = envelope().phases
        mine = CycleActivation(150.0, 900.0, 400.0, signature="cycle-2000w", phases=phases)
        other = CycleActivation(
            150.0, 900.0, 400.0, signature="cycle-900w", phases=[Phase(HEAT, 0, 600, 900)]
        )
        env = Envelope(signatures=("cycle-2000w",))
        self.assertEqual(own_uses([mine, other], 100.0, 1000.0, env, 20.0), [mine])
        # while it learns: a cycle like its own, whatever signature the registry gave it
        mine.signature = "cycle-2100w"
        self.assertEqual(own_uses([mine, other], 100.0, 1000.0, envelope(), 20.0), [mine])

    def test_envelope_from_dict(self):
        self.assertIsNone(Envelope.from_dict({}))
        self.assertIsNone(Envelope.from_dict({"phases": [{"kind": "heat"}]}))
        env = Envelope.from_dict(envelope(signatures=("x",)).to_dict())
        self.assertEqual((len(env.heats), env.signatures), (2, ("x",)))

    def test_run_that_was_only_another_appliance(self):
        # the state says run, but all the house drew was a use known as another's
        points = [(float(t), 200.0 + (1500.0 if 1000 <= t < 1600 else 0.0)) for t in range(-2000, 6000, 10)]
        load = KnownLoad("Dishwasher", STATE, 300.0, intervals=[(900.0, 2000.0)], mode=RUN)
        use = Activation(1000.0, 1600.0, 1500.0)
        own = settle_runs([(load, envelope())], points, [use], 6000.0)
        self.assertEqual((own, load.intervals, load.profile), ([], [], []))


class EnvelopeOfTests(unittest.TestCase):
    def appliance(self, **kw):
        return {"key": "load:dw", "name": "Dishwasher", "sources": [], **kw}

    def summaries(self, n):
        phases = [p.to_dict() for p in envelope().phases]
        out = {}
        for d in range(n):
            a = A + d * DAY
            run_ = {"start": a, "end": a + 2 * HOUR, "energy_kwh": 1.0, "power_w": 2000, "kind": "multiphase"}
            truth = {"key": "load:dw", "entity_id": STATE, "mode": "state", "covered_s": 86400}
            out[f"day{d}"] = {"ground_truth": [{**truth, "runs": [{**run_, "phases": phases}]}]}
        return out

    def test_nothing_known(self):
        self.assertIsNone(envelope_of(self.appliance(), STATE, {}, None))

    def test_learned_from_its_state_once_runs_agree(self):
        teacher = {"entity_id": STATE, "mode": "state", "on_states": ["run"]}
        a = self.appliance(teacher=teacher)
        self.assertIsNone(envelope_of(a, STATE, self.summaries(ENVELOPE_MIN_USES - 1), None))
        env = Envelope.from_dict(envelope_of(a, STATE, self.summaries(ENVELOPE_MIN_USES), None))
        self.assertEqual([round(h.power_w) for h in env.heats], [2100, 2100])
        # a teacher of another kind (a plug) says nothing about the state's runs
        plug = self.appliance(teacher={"entity_id": "sensor.plug"})
        self.assertIsNone(envelope_of(plug, STATE, self.summaries(3), None))

    def test_linked_signatures(self):
        registry = {
            "signatures": [
                {"id": "cycle-2000w", "kind": "multiphase", "band": "cycle", "power_w": 2100,
                 "phases": [p.to_dict() for p in envelope().phases]},
                {"id": "medium-500w", "kind": "steady", "band": "medium", "power_w": 480},
                {"id": "short-900w", "kind": "steady", "band": "short", "power_w": 900},
            ]
        }  # fmt: skip
        sources = [{"type": "signature", "id": "cycle-2000w"}, {"type": "signature", "id": "medium-500w"}]
        env = Envelope.from_dict(envelope_of(self.appliance(sources=sources), STATE, {}, registry))
        self.assertEqual(env.signatures, ("cycle-2000w", "medium-500w"))
        self.assertEqual((len(env.heats), env.levels), (2, (480.0,)))


class ServiceTests(unittest.TestCase):
    def test_loads_get_what_their_appliance_is_known_to_draw(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer, store = make_analyzer(tmp, FakeHA(data_start=midnight(TODAY) - 4 * 86400))
            analyzer.appliances = [
                {
                    "key": "load:dw",
                    "name": "Dishwasher",
                    "sources": [
                        {"type": "switched_load", "entity_id": STATE, "on_states": ["run"]},
                        {"type": "signature", "id": "medium-500w"},
                    ],
                }
            ]
            registry = {
                "signatures": [{"id": "medium-500w", "kind": "steady", "band": "medium", "power_w": 480}]
            }
            cfg = AnalysisConfig(grid_entity=GRID)
            cfg.switched_loads = [
                SwitchedLoadConfig(STATE, "Dishwasher", ("run",)),
                SwitchedLoadConfig(DRYER, "Dryer", ("run",), envelope=envelope()),  # no appliance: forgotten
                SwitchedLoadConfig("switch.heater", "Heater"),
            ]
            analyzer._set_envelopes(cfg, registry)
            dw, dryer, heater = cfg.switched_loads
            self.assertEqual((dw.envelope.levels, dw.envelope.signatures), ((480.0,), ("medium-500w",)))
            self.assertIsNone(dryer.envelope)
            self.assertIsNone(heater.envelope)


class DetectionsTests(unittest.TestCase):
    def test_own_uses_are_what_the_curve_found_of_the_load(self):
        registry = {
            "signatures": [{"id": "medium-2000w", "kind": "steady", "band": "medium", "power_w": 2000}]
        }
        use = {"start": 0.0, "end": 900.0, "power_w": 2010, "cycling": False, "duty": 1.0}
        summary = {"activations": [], "own_uses": [{**use, "load": STATE}]}
        match = Matcher(registry).match
        self.assertEqual(detections(summary, "medium-2000w", match), [])
        self.assertEqual(len(detections(summary, "medium-2000w", match, own=STATE)), 1)
        self.assertEqual(detections(summary, "medium-2000w", match, own=DRYER), [])


if __name__ == "__main__":
    unittest.main()
