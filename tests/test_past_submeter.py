"""A past day analysed again uses a sub-meter that is unavailable now but
measured that day (#104): from its history on that day, over the hours it
has; today's configuration (the live view) is unchanged. Synthetic data."""

from __future__ import annotations

import datetime as dt
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from energy_config import covered_s, derive, with_history  # noqa: E402
from service import Analyzer  # noqa: E402
from storage import ReportStore  # noqa: E402
from synth import House, Steady  # noqa: E402
from test_addon import NOW, TODAY, midnight, snapshot  # noqa: E402

PLUG_E = "sensor.freezer_plug_energy"
PLUG_P = "sensor.freezer_plug_power"
YESTERDAY = TODAY - dt.timedelta(days=1)
D0 = midnight(YESTERDAY)
H = 3600.0


def plug_snapshot(available: bool = False, **devices):
    snap = snapshot()
    state = "12.5" if available else "unavailable"
    snap["states"] += [
        {
            "entity_id": PLUG_E,
            "state": state,
            "attributes": {"device_class": "energy", "unit_of_measurement": "kWh"},
        },
        {
            "entity_id": PLUG_P,
            "state": "0" if available else "unavailable",
            "attributes": {"device_class": "power", "unit_of_measurement": "W"},
        },
    ]
    snap["registry"] += [
        {"entity_id": PLUG_E, "device_id": "plug", "platform": "test"},
        {"entity_id": PLUG_P, "device_id": "plug", "platform": "test"},
    ]
    snap["prefs"]["device_consumption"] = [{"stat_consumption": PLUG_E, **devices}]
    return snap


class PlugHA:
    """A house whose 2 kW appliance (yesterday 04:00-06:00) is measured by a
    plug, unavailable now; ``plug_until``: the plug's last reading."""

    def __init__(self, plug_until: float | None = None, plug_from: float | None = None):
        self.load = Steady(D0 + 4 * H, D0 + 6 * H, 2000)
        self.house = House(base_w=250, loads=[self.load], noise_w=5)
        self.plug_until = plug_until
        self.plug_from = plug_from
        self.requested: list[list[str]] = []

    def snapshot(self):
        return plug_snapshot()

    def history(self, entities, start, end):
        self.requested.append(list(entities))
        out = self.house.histories(start, end, dt=60)
        if PLUG_P in entities:
            rows, t = [], start
            while t < end:
                live = (self.plug_until is None or t < self.plug_until) and (
                    self.plug_from is None or t >= self.plug_from
                )
                rows.append((t, f"{self.load.power_at(t):.0f}" if live else "unavailable"))
                t += 60
            out[PLUG_P] = rows
        return out


def big_uses(report, power=2000, tolerance=300):
    return [a for a in report["activations"] if abs(a["power_w"] - power) <= tolerance]


def run(ha) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        analyzer = Analyzer(ha, ReportStore(tmp), {"backfill_days": 1}, clock=lambda: NOW)
        return analyzer.analyze_day(YESTERDAY)


def plug_finding(report):
    return next(f for f in report["findings"] if f["kind"] == "unavailable")


def plug_role(report):
    return next(t["role"] for t in report["config"]["tracked"] if t["energy_entity"] == PLUG_E)


class DeriveTests(unittest.TestCase):
    def test_unavailable_plug_is_dormant_not_a_submeter(self):
        snap = plug_snapshot()
        d = derive(snap["prefs"], snap["states"], snap["registry"])
        # today's rule: not a sub-meter, finding `unavailable`
        self.assertEqual(d.config.submeters, [])
        self.assertEqual([m.entity_id for m in d.dormant], [PLUG_P])
        self.assertEqual(plug_role({"config": d.to_dict()}), "unavailable")
        self.assertIn("unavailable", [f.kind for f in d.findings])
        # available: a sub-meter, nothing dormant
        snap = plug_snapshot(available=True)
        d = derive(snap["prefs"], snap["states"], snap["registry"])
        self.assertEqual([m.entity_id for m in d.config.submeters], [PLUG_P])
        self.assertEqual(d.dormant, [])

    def test_never_dormant_when_nested_or_given_by_hand(self):
        snap = plug_snapshot(included_in_stat="sensor.grid_energy")
        snap["prefs"]["device_consumption"].insert(0, {"stat_consumption": "sensor.grid_energy"})
        d = derive(snap["prefs"], snap["states"], snap["registry"])
        self.assertEqual(d.dormant, [])
        snap = plug_snapshot()
        d = derive(snap["prefs"], snap["states"], snap["registry"], {"submeters": []})
        self.assertEqual(d.dormant, [])
        d = derive(snap["prefs"], snap["states"], snap["registry"], {"excluded_submeters": [PLUG_P]})
        self.assertEqual(d.dormant, [])

    def test_coverage(self):
        rows = [(D0 - 30, "5"), (D0 + 6 * H, "unavailable"), (D0 + 12 * H, "7"), (D0 + 18 * H, "unknown")]
        self.assertEqual(covered_s(rows, D0, D0 + 24 * H), 12 * H)
        self.assertEqual(covered_s([(D0, "unavailable")], D0, D0 + 24 * H), 0.0)
        self.assertEqual(covered_s([], D0, D0 + 24 * H), 0.0)

    def test_with_history_leaves_the_original(self):
        snap = plug_snapshot()
        d = derive(snap["prefs"], snap["states"], snap["registry"])
        day = with_history(d, {PLUG_P: [(D0, "0")]}, D0, D0 + 24 * H)
        self.assertEqual([m.entity_id for m in day.config.submeters], [PLUG_P])
        self.assertEqual(d.config.submeters, [])  # shared by the days of a pass
        self.assertEqual([m.entity_id for m in d.dormant], [PLUG_P])
        empty = with_history(d, {}, D0, D0 + 24 * H)
        self.assertEqual(empty.config.submeters, [])
        self.assertEqual(
            plug_finding({"findings": [f.to_dict() for f in empty.findings]})["params"]["history"], False
        )


class PastDayTests(unittest.TestCase):
    def test_full_history_is_subtracted_and_makes_no_signature(self):
        ha = PlugHA()
        report = run(ha)
        self.assertIn(PLUG_P, ha.requested[0])
        self.assertEqual(plug_role(report), "submeter")
        self.assertGreater(report["energy_kwh"]["submetered"], 3.5)  # 2 kW for 2 h
        self.assertEqual(big_uses(report), [])
        finding = plug_finding(report)
        self.assertEqual(finding["params"]["history"], True)
        self.assertEqual(finding["params"]["coverage"], 1.0)

    def test_without_history_the_day_leaves_it_out(self):
        ha = PlugHA(plug_until=D0 - 1)  # unavailable since before the day
        report = run(ha)
        self.assertEqual(plug_role(report), "unavailable")
        self.assertEqual(report["energy_kwh"]["submetered"], 0.0)
        self.assertEqual(len(big_uses(report)), 1)  # the appliance, found by the engine
        self.assertEqual(plug_finding(report)["params"], {"name": PLUG_E, "history": False, "coverage": 0.0})

    def test_partial_day_uses_the_hours_it_has(self):
        """The plug drops at 05:00 while its appliance runs until 06:00: it
        is subtracted until then (and the usual hold), the rest of the run is
        in the residual; the plug's drop is its own echo, not a use."""
        ha = PlugHA(plug_until=D0 + 5 * H)
        report = run(ha)
        self.assertEqual(plug_role(report), "submeter")
        finding = plug_finding(report)
        self.assertTrue(finding["params"]["history"])
        self.assertAlmostEqual(finding["params"]["coverage"], 5 / 24, places=2)
        self.assertGreater(report["energy_kwh"]["submetered"], 1.8)  # 2 kW for 1 h (+ hold)
        self.assertLess(report["energy_kwh"]["submetered"], 2.4)
        self.assertEqual(big_uses(report), [])

    def test_live_view_keeps_todays_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            analyzer = Analyzer(PlugHA(), ReportStore(tmp), {"backfill_days": 1}, clock=lambda: NOW)
            cfg, _tz = analyzer.live_config()
        self.assertEqual(cfg.submeters, [])

    def test_plug_added_in_the_day(self):
        """A plug that starts reporting at 05:00 and is unavailable now."""
        ha = PlugHA(plug_from=D0 + 5 * H, plug_until=D0 + 20 * H)
        report = run(ha)
        self.assertEqual(plug_role(report), "submeter")
        self.assertAlmostEqual(plug_finding(report)["params"]["coverage"], 15 / 24, places=2)
        self.assertGreater(report["energy_kwh"]["submetered"], 1.8)
        self.assertEqual(big_uses(report), [])


if __name__ == "__main__":
    unittest.main()
