"""Tests of the blocks of variable power (#109): a load that ramps up and
modulates (an inverter heat pump, an EV charge that follows the sun) is one
use of kind ``variable``, measured by its area above the level before.

Synthetic households only."""

from __future__ import annotations

import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.registry import Matcher, RegistryConfig, annotate_report, update  # noqa: E402
from nilm_core.signatures import signature_id  # noqa: E402
from nilm_core.variable import VARIABLE, VariableActivation, find_blocks, left_over  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady, cloudy_day  # noqa: E402

GRID = "sensor.grid_power"
PV = "sensor.pv_power"
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731
MIN = 60.0


def config(on=True, **kwargs) -> AnalysisConfig:
    return AnalysisConfig(grid_entity=GRID, variable_blocks=on, **kwargs)


def day(loads, base=200.0, noise=10.0, dt=10.0, seed=1, **cfg):
    hist = House(base_w=base, loads=loads, noise_w=noise, seed=seed).histories(
        DAY0 - 3 * HOUR, DAY0 + 24 * HOUR, dt=dt
    )
    return analyze(hist, config(**cfg), DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)


def blocks(report):
    return [a for a in report["activations"] if a.get("variable")]


def energy_of(report, a) -> float:
    return a["power_w"] * a["duty"] * (a["end"] - a["start"]) / 3.6e6


def explained(report) -> float:
    return sum(report["energy_kwh"]["signatures"].values())


# what the noise of the synthetic meter leaves above the base load in a day
NOISE_KWH = 0.2


def heat_pump(start, ramp_s=60.0, end="step", level=1100.0):
    """An inverter heat pump's block: a ramp to ``level``, modulating for
    an hour, then the end: one step, stages, or a ramp down."""
    pts = [
        (0, 0),
        (ramp_s, level),
        (ramp_s + 1200, level * 1.2),
        (ramp_s + 2400, level * 0.8),
        (ramp_s + 3600, level),
    ]
    x = ramp_s + 3600
    if end == "step":
        pts += [(x + 1, 0)]
    elif end == "stages":  # 1100 -> 900 -> 550 -> 330 -> 0, a few minutes each
        pts += [(x + 1, level * 0.8), (x + 300, level * 0.8), (x + 301, level * 0.5), (x + 700, level * 0.5)]
        pts += [(x + 701, level * 0.3), (x + 1000, level * 0.3), (x + 1001, 0)]
    else:  # a ramp down over 10 minutes
        pts += [(x + 600, 0)]
    return Shaped(start, pts)


class RampsTest(unittest.TestCase):
    """A block that ramps up is found, whatever the slope of its ramp."""

    def test_ramps_of_several_slopes(self):
        for ramp_s in (60, 120, 240):
            with self.subTest(ramp_s=ramp_s):
                hp = heat_pump(DAY0 + 2 * HOUR, ramp_s=ramp_s)
                off = day([hp], on=False)
                self.assertEqual(off["activations"], [])  # the step engine sees nothing
                r = day([hp])
                found = blocks(r)
                self.assertEqual(len(found), 1)
                a = found[0]
                self.assertAlmostEqual(a["start"], hp.start, delta=ramp_s + 2 * MIN)
                self.assertAlmostEqual(a["end"], hp.end, delta=2 * MIN)
                self.assertAlmostEqual(energy_of(r, a), hp.energy_kwh(), delta=0.05 * hp.energy_kwh())
                self.assertTrue(a["signature"].startswith("var-"))
                # what was unexplained is now the block's
                self.assertGreater(off["energy_kwh"]["other"], hp.energy_kwh())
                self.assertLess(r["energy_kwh"]["other"], NOISE_KWH)

    def test_a_steep_start_and_a_step_end_are_still_a_pair(self):
        """With a 30 s ramp and an end step of the same size, the step
        engine pairs them: the use stays the pair's, no block is added."""
        hp = heat_pump(DAY0 + 2 * HOUR, ramp_s=30)
        r = day([hp])
        self.assertEqual(blocks(r), [])
        self.assertEqual(len(r["activations"]), 1)
        self.assertAlmostEqual(explained(r), hp.energy_kwh(), delta=0.1 * hp.energy_kwh())

    def test_the_end_a_step_stages_or_a_ramp_down(self):
        for end in ("step", "stages", "ramp"):
            with self.subTest(end=end):
                hp = heat_pump(DAY0 + 3 * HOUR, ramp_s=90, end=end)
                r = day([hp])
                found = blocks(r)
                self.assertEqual(len(found), 1)
                self.assertAlmostEqual(found[0]["end"], hp.end, delta=3 * MIN)
                self.assertAlmostEqual(energy_of(r, found[0]), hp.energy_kwh(), delta=0.06 * hp.energy_kwh())

    def test_a_night_of_heat_pump_blocks(self):
        """Five blocks of 0.6 to 1.5 kW, ramps of 30 s to 4 min: five uses,
        one or two signatures (the wider tolerance), their energy found."""
        levels = (600, 900, 1500, 800, 1000)
        ramps = (60, 120, 30, 240, 90)
        hps = [
            heat_pump(DAY0 + (1 + 2 * k) * HOUR, ramp_s=s, level=w)
            for k, (w, s) in enumerate(zip(levels, ramps, strict=True))
        ]
        r = day(hps)
        found = blocks(r)
        # the block with a 30 s ramp is a pair of the step engine
        self.assertEqual(len(found), 4)
        self.assertEqual(len(r["activations"]), 5)
        truth = sum(h.energy_kwh() for h in hps)
        self.assertAlmostEqual(explained(r), truth, delta=0.05 * truth)
        self.assertLessEqual(len({a["signature"] for a in found}), 3)
        sigs = [s for s in r["signatures"] if s["kind"] == "variable"]
        self.assertAlmostEqual(
            sum(s["energy_kwh"] for s in sigs), sum(energy_of(r, a) for a in found), places=2
        )
        self.assertTrue(all(s["band"] == "variable" and s["duty"] for s in sigs))
        # the pair is a rectangle: the modulation of its block stays unexplained
        self.assertLess(r["energy_kwh"]["other"], NOISE_KWH + 0.1)


class OverlapTest(unittest.TestCase):
    """The uses the step engine finds stay theirs; the block only gets what
    they leave."""

    def test_steady_loads_on_top_of_a_block(self):
        hp = heat_pump(DAY0 + 6 * HOUR, ramp_s=120)
        kettle = Steady(DAY0 + 6.5 * HOUR, DAY0 + 6.5 * HOUR + 180, 2000)
        heater = Steady(DAY0 + 6.2 * HOUR, DAY0 + 6.2 * HOUR + 2400, 2000)
        r = day([hp, kettle, heater])
        found = blocks(r)
        self.assertEqual(len(found), 1)
        self.assertAlmostEqual(energy_of(r, found[0]), hp.energy_kwh(), delta=0.07 * hp.energy_kwh())
        steady = [a for a in r["activations"] if not a.get("variable")]
        self.assertEqual(sorted(round(a["power_w"], -2) for a in steady), [2000, 2000])
        self.assertLess(r["energy_kwh"]["other"], NOISE_KWH)

    def test_an_ev_charge_with_current_steps(self):
        """A 7 kW charge that ramps up, follows the sun down to 4 kW and
        back, and ramps down: its energy is accounted once, between the
        pairs the step engine makes of its steps and the block."""
        pts = [
            (0, 0),
            (90, 7000),
            (3600, 7000),
            (3601, 4000),
            (5400, 4000),
            (5401, 7000),
            (9000, 7000),
            (9180, 0),
        ]
        ev = Shaped(DAY0 + 10 * HOUR, pts)
        tv = Steady(DAY0 + 10.5 * HOUR, DAY0 + 12 * HOUR, 400)
        r = day([ev, tv])
        truth = ev.energy_kwh() + 0.6
        self.assertAlmostEqual(explained(r), truth, delta=0.05 * truth)
        self.assertLess(r["energy_kwh"]["other"], NOISE_KWH)
        self.assertEqual(len(blocks(r)), 1)
        off = day([ev, tv], on=False)
        self.assertGreater(off["energy_kwh"]["other"], 0.6 * ev.energy_kwh())


class NoBlockTest(unittest.TestCase):
    """What must not become a block."""

    def test_short_uses_and_noise(self):
        kettle = Steady(DAY0 + 7 * HOUR, DAY0 + 7 * HOUR + 180, 2000)
        oven = Steady(
            DAY0 + 12 * HOUR, DAY0 + 12 * HOUR + 600, 400
        )  # under the threshold of its mean: 10 min
        r = day([kettle, oven], noise=40)
        self.assertEqual(blocks(r), [])

    def test_a_low_load_for_hours(self):
        """A 200 W load on for hours rises by less than the threshold."""
        r = day([Steady(DAY0 + 18 * HOUR, DAY0 + 23 * HOUR, 200)])
        self.assertEqual(blocks(r), [])

    def test_a_cloudy_day(self):
        hist, _ = cloudy_day()
        r = analyze(hist, config(pv_entity=PV), DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)
        self.assertEqual(blocks(r), [])

    def test_off_by_default_and_the_report_unchanged(self):
        hp = heat_pump(DAY0 + 2 * HOUR)
        kettle = Steady(DAY0 + 7 * HOUR, DAY0 + 7 * HOUR + 180, 2000)
        hist = House(base_w=200, loads=[hp, kettle], noise_w=10).histories(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR)
        self.assertFalse(AnalysisConfig(grid_entity=GRID).variable_blocks)
        reports = [
            analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)
            for cfg in (AnalysisConfig(grid_entity=GRID), config(on=False))
        ]
        for r in reports:
            r.pop("generated_at")
            r["quality"].pop("compute_s")
            self.assertEqual(blocks(r), [])
        self.assertEqual(json.dumps(reports[0], sort_keys=True), json.dumps(reports[1], sort_keys=True))
        on = analyze(hist, config(), DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)
        # with the option, only the block is added: the other uses are the same
        self.assertEqual([a for a in on["activations"] if not a.get("variable")], reports[0]["activations"])


class FindBlocksTest(unittest.TestCase):
    """The detector on its own."""

    def points(self, load, start=DAY0, hours=6, dt=10.0, base=200.0):
        t, out = start, []
        while t < start + hours * HOUR:
            out.append((t, base + load(t)))
            t += dt
        return out

    def test_what_is_explained_is_taken_out(self):
        hp = heat_pump(DAY0 + 1 * HOUR)
        pts = self.points(hp.power_at)
        self.assertEqual(len(find_blocks(pts, 300.0)), 1)
        # the same block explained by a use: nothing is left
        use = VariableActivation(start=hp.start, end=hp.end, power_w=1100, profile=[], resolution_s=60)
        use.profile = [hp.power_at(hp.start + 60 * k + 30) for k in range(int((hp.end - hp.start) // 60) + 1)]
        self.assertEqual(find_blocks(pts, 300.0, explained=[use]), [])
        t0, left = left_over(pts, [use])
        self.assertEqual(t0, pts[0][0])
        self.assertLess(sum(abs(v - 200.0) for v in left) / len(left), 10)

    def test_bounds(self):
        hp = heat_pump(DAY0 + 1 * HOUR)
        pts = self.points(hp.power_at)
        self.assertEqual(find_blocks(pts, 300.0, start=hp.end + 60), [])
        self.assertEqual(len(find_blocks(pts, 300.0, end=hp.end)), 1)
        self.assertEqual(find_blocks([], 300.0), [])
        self.assertEqual(find_blocks(pts, 0.0), [])

    def test_energy_profile(self):
        hp = heat_pump(DAY0 + 1 * HOUR)
        (a,) = find_blocks(self.points(hp.power_at), 300.0)
        self.assertAlmostEqual(a.energy_kwh, hp.energy_kwh(), delta=0.03 * hp.energy_kwh())
        self.assertAlmostEqual(a.overlap_energy_wh(a.start, a.end) / 1000, a.energy_kwh, delta=0.002)
        self.assertEqual(a.power_at(a.start - 1), 0.0)
        self.assertGreater(a.power_at(a.start + 1200), 1000)
        self.assertLessEqual(a.duty, 1.0)
        self.assertGreaterEqual(a.max_w, a.power_w)
        self.assertAlmostEqual(a.level_w, 200.0, delta=5)

    def test_a_short_stop_does_not_cut_a_block(self):
        """A defrost, a changeover to hot water (#133): the compressor stops
        for a few minutes and runs again."""

        def stopping(stop_s, again_s):
            return Shaped(
                DAY0 + HOUR,
                [(0, 0), (60, 900), (2400, 1000), (2401, 0), (2400 + stop_s, 0), (2460 + stop_s, 1200)]
                + [(2460 + stop_s + again_s, 1100), (2461 + stop_s + again_s, 0)],
            )

        hp = stopping(4 * MIN, 40 * MIN)
        (a,) = find_blocks(self.points(hp.power_at), 300.0)
        self.assertAlmostEqual(a.start, hp.start, delta=2 * MIN)
        self.assertAlmostEqual(a.end, hp.end, delta=2 * MIN)
        self.assertAlmostEqual(a.energy_kwh, hp.energy_kwh(), delta=0.03 * hp.energy_kwh())
        # a stop of 8 minutes is the end of one block and the start of another
        hp = stopping(8 * MIN, 40 * MIN)
        first, second = find_blocks(self.points(hp.power_at), 300.0)
        self.assertAlmostEqual(first.end, hp.start + 2400, delta=2 * MIN)
        self.assertAlmostEqual(second.end, hp.end, delta=2 * MIN)
        # and something else that comes on for 2 minutes after the stop does not carry it on
        hp = stopping(4 * MIN, 1 * MIN)
        (a,) = find_blocks(self.points(hp.power_at), 300.0)
        self.assertAlmostEqual(a.end, hp.start + 2400, delta=2 * MIN)

    def test_a_low_stage_ends_a_block(self):
        """Under half the threshold above the level before, nothing tells a
        low stage from the house's own load having risen (#133: measured,
        following it down added more of the house than of the heat pump)."""
        hp = Shaped(
            DAY0 + HOUR,
            [(0, 0), (90, 800), (2400, 800), (2460, 110), (6000, 110), (6120, 720), (7800, 720), (7801, 0)],
        )
        first, second = find_blocks(self.points(hp.power_at), 300.0)
        self.assertAlmostEqual(first.end, hp.start + 2400, delta=3 * MIN)
        self.assertAlmostEqual(second.start, hp.start + 6000, delta=3 * MIN)
        self.assertAlmostEqual(second.level_w, 310.0, delta=10)


class RegistryTest(unittest.TestCase):
    """The blocks make signatures of kind ``variable`` across days."""

    def summaries(self, days=4, levels=(950, 1100, 1250)):
        out = {}
        for d in range(days):
            hps = [
                heat_pump(DAY0 + d * 86400 + (1 + 3 * k) * HOUR, ramp_s=120, level=w)
                for k, w in enumerate(levels)
            ]
            hist = House(base_w=200, loads=hps, noise_w=10, seed=d + 1).histories(
                DAY0 + d * 86400 - 3 * HOUR, DAY0 + (d + 1) * 86400
            )
            r = analyze(hist, config(), DAY0 + d * 86400, DAY0 + (d + 1) * 86400, local_hour=UTC_HOUR)
            r.pop("curve")
            out[f"2027-01-{d + 1:02d}"] = r
        return out

    def test_one_signature_for_the_modulating_blocks(self):
        summaries = self.summaries()
        reg = update(None, summaries, DAY0 + 4 * 86400, local_hour=UTC_HOUR)
        var = [s for s in reg["signatures"] if s["kind"] == "variable"]
        # blocks of 0.9 to 1.3 kW (their high level 20 % above): one signature
        self.assertEqual(len(var), 1, var)
        self.assertEqual(var[0]["count"], 12)
        self.assertTrue(var[0]["id"].startswith("var-"))
        self.assertEqual(var[0]["band"], "variable")
        self.assertGreater(var[0]["duty"], 0.5)
        self.assertEqual(reg["variable_tol"], VARIABLE.power_tol)
        # the daily report gets its registry id
        r = annotate_report(summaries["2027-01-01"], reg)
        self.assertTrue(all(a["registry_id"] == var[0]["id"] for a in blocks(r)))
        # and the identity holds the next night
        again = update(reg, summaries, DAY0 + 4 * 86400, local_hour=UTC_HOUR)
        self.assertEqual([s["id"] for s in again["signatures"] if s["kind"] == "variable"], [var[0]["id"]])

    def test_a_high_level_that_follows_the_weather(self):
        """Blocks of 0.6 to 1.1 kW, their high level 20 % above (#133:
        heating on a mild day and on a cold night): one signature, where a
        30 % tolerance made two."""
        summaries = self.summaries(levels=(600, 800, 1100))
        reg = update(None, summaries, DAY0 + 4 * 86400, local_hour=UTC_HOUR)
        var = [s for s in reg["signatures"] if s["kind"] == "variable"]
        self.assertEqual(len(var), 1, var)
        self.assertEqual(var[0]["count"], 12)
        narrow = RegistryConfig(variable_tol=0.3)
        reg = update(None, summaries, DAY0 + 4 * 86400, config=narrow, local_hour=UTC_HOUR)
        self.assertEqual(len([s for s in reg["signatures"] if s["kind"] == "variable"]), 2)
        # an appliance of quite another power stays apart
        far = self.summaries(days=2, levels=(800, 3000))
        reg = update(None, far, DAY0 + 2 * 86400, local_hour=UTC_HOUR)
        self.assertEqual(len([s for s in reg["signatures"] if s["kind"] == "variable"]), 2)

    def test_matcher_tolerance(self):
        reg = {"signatures": [{"id": "var-1000w", "kind": "variable", "band": "variable", "power_w": 1000}]}
        m = Matcher(reg)
        self.assertEqual(m.match({"variable": True, "power_w": 1250, "start": 0, "end": 3600}), "var-1000w")
        self.assertEqual(m.match({"variable": True, "power_w": 1450, "start": 0, "end": 3600}), "var-1000w")
        self.assertIsNone(m.match({"variable": True, "power_w": 1600, "start": 0, "end": 3600}))
        self.assertIsNone(m.match({"power_w": 1000, "start": 0, "end": 3600}))  # a steady long use
        self.assertEqual(signature_id("variable", "variable", 1040), "var-1000w")


class OptionTest(unittest.TestCase):
    """From the add-on options and the settings to the analysis."""

    def test_validation(self):
        from settings import SettingsError, validate

        self.assertEqual(validate({"variable_blocks": True}), {"variable_blocks": True})
        for bad in (1, "true"):
            with self.subTest(value=bad), self.assertRaises(SettingsError):
                validate({"variable_blocks": bad})

    def test_from_the_options_to_the_analysis(self):
        import tempfile

        from service import derive_options
        from test_addon import FakeHA, make_analyzer

        self.assertNotIn("variable_blocks", derive_options({}))
        self.assertTrue(derive_options({"variable_blocks": True})["variable_blocks"])
        for options, expected in (({}, False), ({"variable_blocks": True}, True)):
            with tempfile.TemporaryDirectory() as tmp:
                analyzer, _ = make_analyzer(tmp, FakeHA(0), options)
                self.assertIs(analyzer.prepare().derived.config.variable_blocks, expected)

    def test_an_appliance_can_name_a_variable_signature(self):
        from appliances import validate as validate_appliances
        from nilm_core.registry import expected_signature

        source = {
            "type": "signature",
            "id": "var-1300w",
            "kind": "variable",
            "band": "variable",
            "power_w": 1260,
        }
        out = validate_appliances({"appliances": [{"key": "hp", "name": "Heat pump", "sources": [source]}]})
        self.assertEqual(out[0]["sources"][0]["kind"], "variable")
        sig = expected_signature({"signatures": []}, "variable", "variable", 1260, "Heat pump", 0.0)
        self.assertEqual((sig["id"], sig["kind"], sig["duration_s"]), ("var-1300w", "variable", 3600))


if __name__ == "__main__":
    unittest.main()
