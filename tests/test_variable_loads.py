"""Tests of the variable loads (#16): an EV charger, an inverter heat pump.

A load whose power varies while it runs makes steps that the pairing turns
into uses of nothing real, which then reach the review. Declared variable
(on its switched-load entry), its steps inside its runs are its own; named
(a ``variable`` signature of #109 an appliance names), its blocks absorb the
uses its modulation made. Synthetic households only."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.known import VARIABLE, SwitchedLoadConfig  # noqa: E402
from nilm_core.registry import variable_models, variable_others  # noqa: E402
from nilm_core.variable import absorb, claim, find_blocks, of_other  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady  # noqa: E402

GRID = "sensor.grid_power"
STATE = "sensor.ev_charging"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731


def ev_charge(start):
    """7 kW that ramps up, follows the sun down to 4 and 5.5 kW and back,
    and ramps down: 2.5 hours, steps of 1.5 to 3 kW inside."""
    pts = [(0, 0), (90, 7000), (3600, 7000), (3601, 4000), (5400, 4000), (5401, 7000)]
    pts += [(7000, 7000), (7001, 5500), (8000, 5500), (8001, 7000), (9000, 7000), (9180, 0)]
    return Shaped(start, pts)


def heat_pump(start, level=1100.0):
    """A block that ramps up, modulates with steps of 600 W (paired by the
    step engine into a use of nothing real) and stops."""
    pts = [(0, 0), (120, level), (1200, level), (1201, level + 600), (2100, level + 600), (2101, level)]
    pts += [(3600, level * 0.8), (4200, level * 0.8), (4201, 0)]
    return Shaped(start, pts)


def histories(loads, base=200.0, seed=1):
    return House(base_w=base, loads=loads, noise_w=10, seed=seed).histories(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR)


def run(hist, **cfg):
    return analyze(hist, AnalysisConfig(grid_entity=GRID, **cfg), DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)


def charging(load, before=20.0, after=10.0):
    return [(DAY0, "idle"), (load.start - before, "charging"), (load.end + after, "idle")]


class DeclaredTest(unittest.TestCase):
    """A switched load declared variable: measured over its runs, its steps
    its own."""

    def setUp(self):
        self.ev = ev_charge(DAY0 + 10 * HOUR)
        self.kettle = Steady(DAY0 + 11 * HOUR, DAY0 + 11 * HOUR + 180, 2000)
        self.hist = histories([self.ev, self.kettle])
        self.hist[STATE] = charging(self.ev)

    def load(self, variable):
        return [SwitchedLoadConfig(STATE, "EV", ("charging",), variable=variable)]

    def test_no_use_of_nothing_real(self):
        plain = run(self.hist, switched_loads=self.load(False))
        # an operation state: its steps are still paired, into uses that are its own (#130)
        self.assertGreater(len(plain["own_uses"]), 0)
        r = run(self.hist, switched_loads=self.load(True))
        self.assertEqual(r["activations"], [])
        self.assertEqual(r["signatures"], [])
        (k,) = r["known_loads"]
        self.assertEqual((k["mode"], k["runs"]), (VARIABLE, 1))
        # its energy is its own, the kettle during the charge counted in it (a limit)
        truth = self.ev.energy_kwh() + 0.1
        self.assertAlmostEqual(r["energy_kwh"]["known"]["EV"], truth, delta=0.03 * truth)
        self.assertLess(r["energy_kwh"]["other"], 0.3)

    def test_an_appliance_outside_its_runs_is_still_found(self):
        self.hist = histories([self.ev, Steady(DAY0 + 18 * HOUR, DAY0 + 18 * HOUR + 600, 2000)])
        self.hist[STATE] = charging(self.ev)
        r = run(self.hist, switched_loads=self.load(True))
        self.assertEqual([round(a["power_w"], -2) for a in r["activations"]], [2000])

    def test_an_overnight_charge(self):
        """Longer than the 8 hours of an operation state: still measured."""
        pts = [
            (0, 0),
            (60, 3700),
            (5 * 3600, 3700),
            (5 * 3600 + 1, 2000),
            (10 * 3600, 2000),
            (10 * 3600 + 60, 0),
        ]
        ev = Shaped(DAY0 + 1 * HOUR, pts)
        hist = histories([ev])
        hist[STATE] = charging(ev)
        r = run(hist, switched_loads=self.load(True))
        self.assertAlmostEqual(r["energy_kwh"]["known"]["EV"], ev.energy_kwh(), delta=0.03 * ev.energy_kwh())
        self.assertEqual(r["activations"], [])

    def test_its_low_steps_are_its_own(self):
        """With the adaptive threshold, the small steps of its modulation are
        no small uses."""
        pts = [
            (0, 0),
            (60, 2000),
            (1800, 2000),
            (1801, 2150),
            (2400, 2150),
            (2401, 2000),
            (3600, 2000),
            (3660, 0),
        ]
        hp = Shaped(DAY0 + 2 * HOUR, pts)
        hist = histories([hp], seed=3)
        hist[STATE] = charging(hp)
        r = run(hist, switched_loads=self.load(True), adaptive_threshold=True)
        inside = [u for u in r["small_uses"] if hp.start - 60 <= u["start"] <= hp.end + 60]
        self.assertEqual(inside, [])

    def test_the_variable_blocks_do_not_take_it_again(self):
        r = run(self.hist, switched_loads=self.load(True), variable_blocks=True)
        self.assertEqual([a for a in r["activations"] if a.get("variable")], [])


class NamedTest(unittest.TestCase):
    """A ``variable`` signature the user named absorbs its fragments."""

    def setUp(self):
        self.hp = heat_pump(DAY0 + 3 * HOUR)
        self.hist = histories([self.hp])

    def test_before_it_is_named_nothing_moves(self):
        r = run(self.hist, variable_blocks=True)
        steady = [a for a in r["activations"] if not a.get("variable")]
        self.assertEqual([round(a["power_w"], -2) for a in steady], [600])  # the modulation, paired
        (block,) = [a for a in r["activations"] if a.get("variable")]
        self.assertLess(r["energy_kwh"]["other"], 0.25)
        self.models = [{"id": "var-1100w", "power_w": block["power_w"]}]
        # without the option and without a named one: no block at all
        self.assertEqual([a for a in run(self.hist)["activations"] if a.get("variable")], [])

    def test_named_its_fragments_are_its_own(self):
        found = [a for a in run(self.hist, variable_blocks=True)["activations"] if a.get("variable")]
        models = [{"id": "var-1100w", "power_w": found[0]["power_w"]}]
        for option in (True, False):  # named: looked for even without the option
            with self.subTest(variable_blocks=option):
                r = run(self.hist, variable_blocks=option, variable_models=models)
                self.assertEqual([a for a in r["activations"] if not a.get("variable")], [])
                self.assertEqual([s["kind"] for s in r["signatures"]], ["variable"])
                (block,) = [a for a in r["activations"] if a.get("variable")]
                energy = block["power_w"] * block["duty"] * (block["end"] - block["start"]) / 3.6e6
                self.assertAlmostEqual(energy, self.hp.energy_kwh(), delta=0.05 * self.hp.energy_kwh())

    def test_a_kettle_in_its_block_stays_a_kettle(self):
        kettle = Steady(DAY0 + 3.5 * HOUR, DAY0 + 3.5 * HOUR + 180, 2500)
        hist = histories([self.hp, kettle])
        found = [a for a in run(hist, variable_blocks=True)["activations"] if a.get("variable")]
        r = run(hist, variable_models=[{"id": "var-1100w", "power_w": found[0]["power_w"]}])
        self.assertEqual([round(a["power_w"], -2) for a in r["activations"] if not a.get("variable")], [2500])

    def test_only_the_named_power_is_looked_for(self):
        r = run(self.hist, variable_models=[{"id": "var-5000w", "power_w": 5000}])
        self.assertEqual([a for a in r["activations"] if a.get("variable")], [])
        self.assertEqual(len(r["activations"]), 1)  # the modulation's pair, as before


def hot_water(start):
    """A run whose modulation the pairing takes first (#133): a slow start
    to 500 W, two steps up (700 and 500 W) and, an hour later, the two steps
    down; under them the run goes slowly down to 50 W and back up to 400 W.
    With the two pairs taken out, what is left is a block at each end."""
    pts = [(0, 0), (240, 500), (600, 500), (601, 1200), (1200, 1200), (1201, 1700), (2400, 1700)]
    pts += [(3000, 1250), (3700, 1250), (4100, 1600), (4300, 1600), (4301, 900), (4900, 900), (4901, 400)]
    pts += [(5500, 400), (5800, 0)]
    return Shaped(start, pts)


class ClaimTest(unittest.TestCase):
    """A named variable appliance claims its runs before the pairing, and
    leaves the appliances of their own alone (#133)."""

    def setUp(self):
        self.hw = hot_water(DAY0 + 3 * HOUR)
        self.hist = histories([self.hw])
        self.models = [{"id": "var-500w", "power_w": 500}]

    def blocks(self, r):
        return [a for a in r["activations"] if a.get("variable")]

    def energy(self, r):
        return sum(a["power_w"] * a["duty"] * (a["end"] - a["start"]) / 3.6e6 for a in self.blocks(r))

    def test_the_pairing_takes_the_run_first(self):
        r = run(self.hist, variable_blocks=True)
        steady = sorted(round(a["power_w"], -2) for a in r["activations"] if not a.get("variable"))
        self.assertEqual(steady, [500, 700])
        first, last = self.blocks(r)  # what the pairs left: the two ends of the run
        self.assertLess(first["end"], self.hw.start + 3300)
        self.assertGreater(last["start"], self.hw.start + 3600)
        self.assertLess(self.energy(r), 0.5 * self.hw.energy_kwh())

    def test_named_the_run_is_whole(self):
        for option in (True, False):
            with self.subTest(variable_blocks=option):
                r = run(self.hist, variable_blocks=option, variable_models=self.models)
                self.assertEqual([a for a in r["activations"] if not a.get("variable")], [])
                (block,) = self.blocks(r)
                self.assertAlmostEqual(block["end"], self.hw.end, delta=180)
                self.assertAlmostEqual(
                    self.energy(r), self.hw.energy_kwh(), delta=0.05 * self.hw.energy_kwh()
                )
                self.assertEqual([s["kind"] for s in r["signatures"]], ["variable"])

    def test_an_appliance_of_its_own_is_left_alone(self):
        others = [{"id": "long-700w", "kind": "steady", "band": "long", "power_w": 700}]
        r = run(self.hist, variable_blocks=True, variable_models=self.models, variable_others=others)
        # the 700 W use is its own; the 500 W one alone would make the run: not claimed
        steady = sorted(round(a["power_w"], -2) for a in r["activations"] if not a.get("variable"))
        self.assertEqual(steady, [500, 700])

    def test_a_load_switched_on_before_the_run_is_not_its_own(self):
        hp = heat_pump(DAY0 + 3 * HOUR)
        heater = Steady(hp.start - 600, hp.start + 660, 1500)
        hist = histories([hp, heater])
        found = [a for a in run(hist, variable_blocks=True)["activations"] if a.get("variable")]
        models = [{"id": "var-1100w", "power_w": min(a["power_w"] for a in found)}]
        r = run(hist, variable_blocks=True, variable_models=models)
        self.assertEqual([round(a["power_w"], -2) for a in r["activations"] if not a.get("variable")], [1500])

    def test_without_a_named_appliance_nothing_moves(self):
        base = run(self.hist, variable_blocks=True)
        others = [{"kind": "steady", "band": "long", "power_w": 700}]
        same = run(self.hist, variable_blocks=True, variable_others=others)
        self.assertEqual(base["activations"], same["activations"])
        self.assertEqual(base["energy_kwh"], same["energy_kwh"])


class ClaimUnitTest(unittest.TestCase):
    def setUp(self):
        self.block = Activation(start=0, end=3000, power_w=1000)
        self.u1 = Activation(start=2800, end=3600, power_w=500)
        self.u2 = Activation(start=2900, end=3700, power_w=400)
        self.models = [{"id": "var-1000w", "power_w": 1000}]

    def finder(self, runs):
        """``find`` of :func:`claim`: the block alone when both uses are
        taken out, else ``runs[how many are left in]``."""

        def find(uses, later):
            out = sum(1 for a in [*uses, *later] if a in (self.u1, self.u2))
            return [self.block] if out == 2 else [Activation(start=0, end=runs[2 - out], power_w=1000)]

        return find

    def test_uses_the_run_holds_without_each(self):
        find = self.finder({1: 3700, 2: 3700})
        got = claim(find, [self.block], [self.u1], [self.u2], self.models)
        self.assertEqual(got, {id(self.u1), id(self.u2)})

    def test_not_the_use_that_makes_the_run(self):
        # without either of them the run ends at the block
        find = self.finder({1: 3000, 2: 3700})
        self.assertEqual(claim(find, [self.block], [self.u1, self.u2], [], self.models), set())

    def test_not_when_the_block_then_runs_on(self):
        # taken back, the block goes on for hours after them: an evening's rise
        find = self.finder({1: 20000, 2: 20000})
        self.assertEqual(claim(find, [self.block], [self.u1, self.u2], [], self.models), set())

    def test_not_without_a_block_of_the_named_power(self):
        find = self.finder({1: 3700, 2: 3700})
        models = [{"id": "x", "power_w": 9000}]
        self.assertEqual(claim(find, [self.block], [self.u1, self.u2], [], models), set())

    def test_not_an_appliance_of_its_own(self):
        others = [{"kind": "steady", "band": "medium", "power_w": 500}]
        find = self.finder({1: 3700, 2: 3700})
        got = claim(find, [self.block], [self.u1, self.u2], [], self.models, others=others)
        self.assertEqual(got, set())  # u1 is its own, and u2 alone makes the run


class UnitTest(unittest.TestCase):
    def test_of_other(self):
        others = [
            {"id": "medium-600w", "kind": "steady", "band": "medium", "power_w": 600},
            {"id": "cyc-1500w", "kind": "cycling", "band": "session", "power_w": 1500},
        ]
        use = lambda **kw: Activation(start=0, **kw)  # noqa: E731
        self.assertEqual(of_other(use(end=900, power_w=640), others)["id"], "medium-600w")
        self.assertIsNone(of_other(use(end=900, power_w=700), others))  # more than 12 % away
        self.assertIsNone(of_other(use(end=120, power_w=600), others))  # a short use: another band
        self.assertEqual(of_other(use(end=120, power_w=1450, cycling=True), others)["id"], "cyc-1500w")
        self.assertIsNone(of_other(use(end=900, power_w=600), []))

    def test_variable_others(self):
        day = 86400
        blocks = [[k * day + 3600, 7200, 1200] for k in range(6)]  # 01:00 -> 03:00 each day
        inside = [[k * day + 5000, 600, 600] for k in range(6)]
        away = [[k * day + 40000, 180, 2200] for k in range(3)]
        across = [[k * day + 10000, 3600, 800] for k in range(3)]  # starts in a block, ends after it
        sig = lambda sid, kind, band, power, occ=(), **kw: {  # noqa: E731
            "id": sid, "kind": kind, "band": band, "power_w": power, "occurrences": list(occ), **kw
        }  # fmt: skip
        reg = {
            "signatures": [
                sig("var-1200w", "variable", "variable", 1200, blocks, label="Heat pump"),
                sig("medium-600w", "steady", "medium", 600, inside),
                sig("short-2200w", "steady", "short", 2200, away),
                sig("long-800w", "steady", "long", 800, across),
                sig("short-900w", "steady", "short", 900, away[:2]),
                sig("cyc-1500w", "cycling", "session", 1500, [*inside, *away]),
                sig("medium-400w", "steady", "medium", 400, inside, label="Towel rail"),
                sig("medium-300w", "steady", "medium", 300, review={"state": "validated"}),
                sig("small-90w", "small", "small", 90, away),
            ]
        }
        got = variable_others(reg)
        self.assertEqual(
            [o["id"] for o in got], ["short-2200w", "long-800w", "cyc-1500w", "medium-400w", "medium-300w"]
        )
        self.assertEqual(got[0], {"id": "short-2200w", "kind": "steady", "band": "short", "power_w": 2200.0})
        # nothing named: nobody to leave them alone
        del reg["signatures"][0]["label"]
        self.assertEqual(variable_others(reg), [])
        self.assertEqual(variable_others(None), [])

    def test_absorb_leaves_an_appliance_of_its_own(self):
        block = Activation(start=0, end=3600, power_w=1100)
        inside = Activation(start=1200, end=2100, power_w=600)
        models = [{"id": "var-1100w", "power_w": 1100}]
        self.assertEqual(absorb([block], [inside], models), {id(inside)})
        others = [{"id": "medium-600w", "kind": "steady", "band": "medium", "power_w": 600}]
        self.assertEqual(absorb([block], [inside], models, others=others), set())

    def test_absorb(self):
        hp = heat_pump(DAY0 + 1 * HOUR)
        pts = [(DAY0 + k * 10.0, 200 + hp.power_at(DAY0 + k * 10.0)) for k in range(4 * 360)]
        (block,) = find_blocks(pts, 300.0)
        inside = Activation(start=hp.start + 1200, end=hp.start + 2100, power_w=600)
        big = Activation(start=hp.start + 1300, end=hp.start + 1500, power_w=3000)
        outside = Activation(start=hp.end + 3600, end=hp.end + 3700, power_w=600)
        models = [{"id": "var-1100w", "power_w": block.power_w}]
        self.assertEqual(absorb([block], [inside, big, outside], models), {id(inside)})
        self.assertEqual(absorb([block], [inside], [{"id": "x", "power_w": 9000}]), set())

    def test_variable_models(self):
        sig = {"kind": "variable", "band": "variable", "power_w": 1200}
        reg = {
            "signatures": [
                {**sig, "id": "var-1200w", "label": "Heat pump"},
                {**sig, "id": "var-1200w-2", "review": {"state": "validated"}},
                {**sig, "id": "var-1200w-3"},  # not named
                {**sig, "id": "var-1200w-4", "label": "x", "review": {"state": "ignored"}},
                {"id": "long-1200w", "kind": "steady", "band": "long", "power_w": 1200, "label": "y"},
            ]
        }
        self.assertEqual([m["id"] for m in variable_models(reg)], ["var-1200w", "var-1200w-2"])
        self.assertEqual(variable_models(None), [])


class DeclarationTest(unittest.TestCase):
    """From the settings, the add-on options and the appliances to the analysis."""

    def test_settings(self):
        from settings import SettingsError, validate

        item = {"entity_id": "switch.ev", "variable": True}
        self.assertEqual(validate({"switched_loads": [item]})["switched_loads"], [item])
        self.assertNotIn(
            "variable",
            validate({"switched_loads": [{"entity_id": "switch.ev", "variable": False}]})["switched_loads"][
                0
            ],
        )
        with self.assertRaises(SettingsError):
            validate({"switched_loads": [{"entity_id": "switch.ev", "variable": "yes"}]})

    def test_appliances(self):
        from appliances import AppliancesError, analysis_options
        from appliances import validate as validate_appliances

        source = {"type": "switched_load", "entity_id": "switch.ev", "variable": True}
        out = validate_appliances({"appliances": [{"key": "ev", "name": "EV charger", "sources": [source]}]})
        self.assertTrue(out[0]["sources"][0]["variable"])
        opts = analysis_options({}, out)
        self.assertEqual(
            opts["switched_loads"],
            [{"entity_id": "switch.ev", "on_states": ["on"], "name": "EV charger", "variable": True}],
        )
        with self.assertRaises(AppliancesError):
            validate_appliances(
                {"appliances": [{"key": "ev", "name": "EV", "sources": [{**source, "variable": 1}]}]}
            )

    def test_to_the_analysis(self):
        from service import derive_options
        from test_addon import FakeHA, make_analyzer

        opts = derive_options({"switched_loads": [{"entity_id": "switch.ev", "variable": True}]})
        self.assertTrue(opts["switched_loads"][0]["variable"])
        with tempfile.TemporaryDirectory() as tmp:
            options = {"backfill_days": 30, "switched_loads": [{"entity_id": "switch.ev", "variable": True}]}
            analyzer, _ = make_analyzer(tmp, FakeHA(0), options)
            loads = analyzer.prepare().derived.config.switched_loads
            self.assertTrue(next(s for s in loads if s.entity_id == "switch.ev").variable)


if __name__ == "__main__":
    unittest.main()
