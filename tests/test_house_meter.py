"""A meter of the house itself (#97): the house value comes from it, and
meters polled at different instants (grid, battery, solar) make no false
step any more."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from energy_config import derive  # noqa: E402
from nilm_core import AnalysisConfig, analyze, replay  # noqa: E402
from nilm_core.steps import CONFIRMED  # noqa: E402
from service import derive_options  # noqa: E402
from synth import Compressor, Steady, cold_day  # noqa: E402

DAY0 = 1_700_000_000.0  # any midnight will do: the analysis covers [DAY0, DAY0 + 1 day)
HOUR = 3600.0
HOUSE, GRID, PV, BAT = "sensor.house_power", "sensor.grid_power", "sensor.pv_power", "sensor.battery_power"


def readings(t0, t1, dt, fn, offset=0.0):
    out, t = [], t0 + offset
    while t < t1:
        out.append((t, f"{fn(t):.1f}"))
        t += dt
    return out


def battery_swap_day(lag_s=40.0):
    """A night when the battery takes over the house at 22:00, while the
    house draws a steady 600 W (then 2.6 kW, a kettle-sized load, from
    23:00 to 23:10). The battery reports the change at once, the grid
    ``lag_s`` later: grid + battery overshoots by the battery's power
    meanwhile. The house meter sees only the house."""
    t0, t1 = DAY0 - 3 * HOUR, DAY0 + 24 * HOUR
    swap = DAY0 + 22 * HOUR
    load_on, load_off = DAY0 + 23 * HOUR, DAY0 + 23 * HOUR + 600

    def house(t):
        return 600.0 + (2000.0 if load_on <= t < load_off else 0.0)

    def battery(t):  # + discharge: 3 kW feeds the house and exports the rest
        return 3000.0 if t >= swap else 0.0

    def grid(t):  # the grid meter is late by lag_s
        return house(t) - (3000.0 if t >= swap + lag_s else 0.0)

    return {
        HOUSE: readings(t0, t1, 5, house, offset=1),
        GRID: readings(t0, t1, 5, grid, offset=2),
        BAT: readings(t0, t1, 5, battery, offset=3),
        PV: readings(t0, t1, 30, lambda t: 0.0, offset=4),
    }


def uses_at(report):
    """The minutes of the day the uses start at (readings come a few seconds after the hour)."""
    return sorted(int((a["start"] - DAY0) // 60) for a in report["activations"])


class HouseMeterTest(unittest.TestCase):
    def test_battery_swap_makes_no_step_with_a_house_meter(self):
        hist = battery_swap_day()
        base = AnalysisConfig(grid_entity=GRID, pv_entity=PV, battery_entity=BAT)
        without = analyze(hist, base, DAY0, DAY0 + 24 * HOUR)
        # grid + battery: the swap is a 3 kW use of 40 s
        self.assertIn(22 * 60, uses_at(without))

        cfg = AnalysisConfig(grid_entity=GRID, pv_entity=PV, battery_entity=BAT, house_entity=HOUSE)
        report = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)
        # only the real load is left
        self.assertEqual(uses_at(report), [23 * 60])
        self.assertEqual(round(report["activations"][0]["power_w"] / 100), 20)
        # the house is the meter's, its peak the real load
        self.assertEqual(report["max_house_w"], 2600)

    def test_totals_still_read_grid_solar_battery(self):
        hist = battery_swap_day()
        cfg = AnalysisConfig(grid_entity=GRID, pv_entity=PV, battery_entity=BAT, house_entity=HOUSE)
        report = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)
        energy = report["energy_kwh"]
        self.assertAlmostEqual(energy["house"], 0.6 * 24 + 2.0 / 6, delta=0.05)
        # 2 h of export at 2.4 kW (the kettle's 10 min less), read from the grid meter
        self.assertGreater(energy["grid_export"], 4.0)

    def test_no_solar_doubt_with_a_house_meter(self):
        """A late solar reading makes no step in the house meter: nothing is
        set aside (#86 only applies to grid + solar)."""
        hist = battery_swap_day()
        cfg = AnalysisConfig(grid_entity=GRID, pv_entity=PV, battery_entity=BAT, house_entity=HOUSE)
        report = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)
        self.assertEqual(report["quality"]["solar_held"], 0)


def stable(report: dict) -> dict:
    out = dict(report)
    out.pop("generated_at")
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


def small_day():
    """A day with a fridge (about 95 W, 9 minutes every 43) and a television
    (100 W from 20:00 to 22:00), as a plain installation sees it on its grid
    meter, and as an installation with a battery does: the battery takes
    over the house at 19:00, the grid meter reports it 40 s late, and the
    house meter reads the same curve as the plain installation's grid meter."""
    loads = [
        Compressor(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR, 100, 90, 540, 2040, seed=1),
        Steady(DAY0 + 20 * HOUR, DAY0 + 22 * HOUR, 100.0),
    ]
    plain = cold_day(loads, day0=DAY0, seed=11)
    curve = [(ts, float(v)) for ts, v in plain[GRID]]
    swap = DAY0 + 19 * HOUR
    hist = {
        HOUSE: plain[GRID],
        GRID: [(ts + 2, f"{v - (3000.0 if ts >= swap + 40 else 0.0):.1f}") for ts, v in curve],
        BAT: [(ts + 3, "3000.0" if ts >= swap else "0.0") for ts, _ in curve],
    }
    return plain, hist


class CurveReadersTest(unittest.TestCase):
    """What reads the curve after the detector (the adaptive threshold #88,
    the cold appliances #89, the long small uses #110) reads a house
    meter's curve as it reads a grid meter's."""

    KEYS = ("activations", "small_uses", "cold", "signatures", "cycles", "known_loads", "max_house_w")

    @classmethod
    def setUpClass(cls):
        cls.plain_hist, cls.hist = small_day()
        opts = {"adaptive_threshold": True, "cold_appliances": True}
        cls.plain = analyze(cls.plain_hist, AnalysisConfig(grid_entity=GRID, **opts), DAY0, DAY0 + 24 * HOUR)
        cls.cfg = AnalysisConfig(grid_entity=GRID, battery_entity=BAT, house_entity=HOUSE, **opts)
        cls.report = analyze(cls.hist, cls.cfg, DAY0, DAY0 + 24 * HOUR)

    def test_the_day_has_something_to_find(self):
        self.assertTrue([u for u in self.plain["small_uses"] if u.get("long")])
        self.assertTrue(self.plain["cold"])

    def test_same_findings_as_on_a_grid_meter_with_the_same_curve(self):
        for key in self.KEYS:
            self.assertEqual(self.report[key], self.plain[key], key)
        for key in ("steps", "low_steps", "samples"):
            self.assertEqual(self.report["quality"][key], self.plain["quality"][key], key)
        self.assertEqual(self.report["energy_kwh"]["house"], self.plain["energy_kwh"]["house"])

    def test_without_the_house_meter_the_swap_is_in_the_curve(self):
        cfg = AnalysisConfig(
            grid_entity=GRID, battery_entity=BAT, adaptive_threshold=True, cold_appliances=True
        )
        rebuilt = analyze(self.hist, cfg, DAY0, DAY0 + 24 * HOUR)
        self.assertGreater(rebuilt["max_house_w"], 3000)

    def test_reactive_power_of_the_grid_meter_is_not_read(self):
        """The reactive sensor is the grid meter's, the steps are the house
        meter's (#112): not read, the report says why and is otherwise the
        same."""
        pf = "sensor.grid_power_factor"
        hist = {**self.hist, pf: [(ts, "0.95") for ts, _ in self.hist[GRID]]}
        for source, extra in (
            ("power_factor", {"power_factor_entity": pf}),
            ("reactive_power", {"reactive_entities": [pf]}),
        ):
            with self.subTest(source):
                cfg = AnalysisConfig(**{**vars(self.cfg), **extra})
                report = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)
                self.assertEqual(
                    report["quality"].pop("reactive"),
                    {"source": source, "usable": False, "reason": "house_meter"},
                )
                self.assertNotIn("reactive_var", repr(report))
                self.assertEqual(stable(report), stable(self.report))


class LiveHouseMeterTest(unittest.TestCase):
    def events(self, cfg, hist):
        return [e for e in replay(hist, cfg).events if e.state == CONFIRMED]

    def test_a_cloud_does_not_mark_a_step_of_the_house_meter(self):
        """A kettle starts while a cloud passes: with a house meter the
        production is not in the curve, the step is not ``pv_moved`` (its
        candidates are not penalised)."""
        t_on = DAY0 + 600
        ts = [DAY0 + 10 * i for i in range(150)]
        hist = {
            HOUSE: [(t, "2300" if t >= t_on else "300") for t in ts],
            PV: [(t + 5, "0" if t >= t_on else "1500") for t in ts],
            GRID: [(t + 2, "2300" if t >= t_on else "-1200") for t in ts],
        }
        cfg = AnalysisConfig(grid_entity=GRID, pv_entity=PV, house_entity=HOUSE)
        (ev,) = self.events(cfg, hist)
        self.assertEqual(round(ev.delta_w), 2000)
        self.assertFalse(ev.pv_moved)
        # grid + solar: the same step is in doubt, the production moved with it
        rebuilt = self.events(AnalysisConfig(grid_entity=GRID, pv_entity=PV), hist)
        self.assertTrue(rebuilt and all(e.pv_moved for e in rebuilt))


class WithoutTheOptionTest(unittest.TestCase):
    """Nothing changes for an installation that does not set ``house_entity``."""

    def test_a_house_sensor_in_the_histories_is_not_read(self):
        hist = battery_swap_day()
        cfg = AnalysisConfig(
            grid_entity=GRID, pv_entity=PV, battery_entity=BAT, adaptive_threshold=True, cold_appliances=True
        )
        self.assertNotIn(HOUSE, cfg.entities())
        with_sensor = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR)
        without = analyze({k: v for k, v in hist.items() if k != HOUSE}, cfg, DAY0, DAY0 + 24 * HOUR)
        self.assertEqual(stable(with_sensor), stable(without))

    def test_an_empty_option_is_no_house_meter(self):
        self.assertNotIn("house_entity", derive_options({"house_entity": ""}))
        self.assertNotIn("house_entity", derive_options({}))
        states = [_state(GRID), _state(HOUSE)]
        registry = [{"entity_id": e["entity_id"], "device_id": None, "platform": "test"} for e in states]
        for options in ({"grid_entity": GRID}, {"grid_entity": GRID, "house_entity": ""}):
            self.assertIsNone(derive(None, states, registry, options).config.house_entity)


def _state(entity_id, value="500"):
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": {"device_class": "power", "unit_of_measurement": "W"},
    }


class DeriveHouseTest(unittest.TestCase):
    def setUp(self):
        self.states = [_state(GRID), _state(HOUSE)]
        self.registry = [
            {"entity_id": e["entity_id"], "device_id": None, "platform": "test"} for e in self.states
        ]

    def test_house_entity_option(self):
        d = derive(None, self.states, self.registry, {"grid_entity": GRID, "house_entity": HOUSE})
        self.assertEqual(d.config.house_entity, HOUSE)
        self.assertEqual(d.to_dict()["house_entity"], HOUSE)

    def test_missing_house_entity_falls_back(self):
        d = derive(None, self.states, self.registry, {"grid_entity": GRID, "house_entity": "sensor.gone"})
        self.assertIsNone(d.config.house_entity)
        self.assertIn(("unavailable", "sensor.gone"), [(f.kind, f.entity_id) for f in d.findings])

    def test_house_entity_in_kw(self):
        states = [
            *self.states,
            {
                **_state("sensor.house_kw", "0.5"),
                "attributes": {"device_class": "power", "unit_of_measurement": "kW"},
            },
        ]
        d = derive(None, states, self.registry, {"grid_entity": GRID, "house_entity": "sensor.house_kw"})
        self.assertEqual(d.config.scales.get("sensor.house_kw"), 1000.0)


if __name__ == "__main__":
    unittest.main()
