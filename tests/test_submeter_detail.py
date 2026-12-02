"""Per-device detail of the sub-meters in the report (#64): each measured or
estimated device has its own energy and the changes of its power, bounded in
size whatever the devices do. Synthetic households only."""

from __future__ import annotations

import gzip
import json
import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from energy_config import derive  # noqa: E402
from nilm_core import AnalysisConfig, SubmeterConfig, analyze  # noqa: E402
from nilm_core.report import SUBMETER_POINTS, encode_changes  # noqa: E402
from storage import summary_of  # noqa: E402
from synth import DAY0, HOUR, House, Steady  # noqa: E402
from test_energy_config import meter_with_channels, sensor  # noqa: E402

GRID = "sensor.grid_power"
START, END = DAY0, DAY0 + 24 * HOUR
T0 = DAY0 - 3 * HOUR
UTC_HOUR = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731


class Device:
    """A device on a plug: ``standby_w``, and ``on_w`` during its ``uses``."""

    def __init__(self, entity, name, on_w, uses, standby_w=0.0, estimated=False, noise_w=0.0):
        self.entity, self.name, self.estimated = entity, name, estimated
        self.on_w, self.standby_w, self.noise_w = on_w, standby_w, noise_w
        self.uses = [(START + a * HOUR, START + b * HOUR) for a, b in uses]

    def power_at(self, t: float) -> float:
        return self.on_w if any(a <= t < b for a, b in self.uses) else self.standby_w

    def history(self, seed: int = 1, dt: float = 10.0) -> list[tuple[float, str]]:
        rnd = random.Random(seed)
        out, t = [], T0
        while t < END:
            v = self.power_at(t)
            out.append((t, f"{max(v + (rnd.gauss(0, self.noise_w) if v else 0), 0):.1f}"))
            t += dt
        return out

    def energy_kwh(self) -> float:
        on_h = sum(b - a for a, b in self.uses) / HOUR
        return (self.on_w * on_h + self.standby_w * (24 - on_h)) / 1000


def household(devices, loads=()):
    """Histories and configuration of a house with ``devices`` on sub-meters."""
    house = House(base_w=250, loads=[*loads, *devices], noise_w=10, seed=4)
    histories = house.histories(T0, END, dt=10)
    for i, d in enumerate(devices):
        histories[d.entity] = d.history(seed=i + 1)
    config = AnalysisConfig(
        grid_entity=GRID,
        submeters=[SubmeterConfig(d.entity, d.name, d.estimated) for d in devices],
    )
    return histories, config


def decode(power: list[list[int]], buckets: int = 1440) -> list[int]:
    """The per-bucket power the changes stand for (what the panel rebuilds)."""
    out, value, i = [], 0, 0
    for k in range(buckets):
        while i < len(power) and power[i][0] <= k:
            value = power[i][1]
            i += 1
        out.append(value)
    return out


TV = Device("sensor.tv_plug_power", "Television", 110, [(19.5, 22.5)], standby_w=1)
DRYER = Device("sensor.dryer_plug_power", "Dryer", 2200, [(10, 11.5)])
LIGHTS = Device("sensor.lights_power", "Lights", 60, [(6.5, 7.5), (18, 23)], estimated=True)
KETTLE = Steady(START + 7 * HOUR, START + 7 * HOUR + 180, 2000)


class ReportDetail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        histories, config = household([TV, DRYER, LIGHTS], loads=[KETTLE])
        cls.report = analyze(histories, config, START, END, local_hour=UTC_HOUR)

    def test_one_entry_per_device_with_its_name_energy_and_kind(self):
        devices = {m["entity_id"]: m for m in self.report["submeters"]}
        self.assertEqual(list(devices), [TV.entity, DRYER.entity, LIGHTS.entity])
        for d in (TV, DRYER, LIGHTS):
            m = devices[d.entity]
            self.assertEqual(m["name"], d.name)
            self.assertEqual(m["estimated"], d.estimated)
            self.assertAlmostEqual(m["energy_kwh"], d.energy_kwh(), delta=0.02)

    def test_the_aggregated_totals_are_kept_and_are_the_sum_of_the_devices(self):
        e = self.report["energy_kwh"]
        devices = self.report["submeters"]
        self.assertAlmostEqual(sum(m["energy_kwh"] for m in devices), e["submetered"], delta=0.01)
        self.assertAlmostEqual(
            sum(m["energy_kwh"] for m in devices if m["estimated"]), e["estimated"], delta=0.01
        )
        row = self.report["curve"][0]
        self.assertIn("submetered", row)
        self.assertIn("estimated", row)
        self.assertNotIn("sub", row)  # the detail is not in the rows
        self.assertEqual(self.report["curve_step_s"], 60)

    def test_the_power_of_a_device_is_its_changes(self):
        devices = {m["entity_id"]: m for m in self.report["submeters"]}
        lights = devices[LIGHTS.entity]["power"]
        self.assertEqual([w for _, w in lights], [60, 0, 60, 0])
        self.assertEqual([k for k, _ in lights], [390, 450, 1080, 1380])
        # a standby of 1 W, then the evening: the steps and their ends only
        tv = decode(devices[TV.entity]["power"])
        self.assertEqual(tv[0], 1)
        self.assertEqual(tv[20 * 60], 110)
        self.assertEqual(tv[23 * 60], 1)
        self.assertLessEqual(len(devices[TV.entity]["power"]), 6)
        dryer = decode(devices[DRYER.entity]["power"])
        self.assertEqual(dryer[9 * 60], 0)
        self.assertEqual(dryer[11 * 60], 2200)

    def test_the_decoded_power_gives_the_energy_back(self):
        for m in self.report["submeters"]:
            decoded = sum(decode(m["power"])) / 60 / 1000
            self.assertAlmostEqual(decoded, m["energy_kwh"], delta=max(0.02, 0.03 * m["energy_kwh"]))

    def test_a_device_that_drew_nothing_is_left_out(self):
        off = Device("sensor.spare_plug_power", "Spare plug", 500, [])
        histories, config = household([TV, off])
        report = analyze(histories, config, START, END, local_hour=UTC_HOUR)
        self.assertEqual([m["entity_id"] for m in report["submeters"]], [TV.entity])

    def test_without_sub_meters_the_list_is_empty(self):
        histories = House(base_w=250, loads=[KETTLE], noise_w=10, seed=4).histories(T0, END, dt=10)
        report = analyze(histories, AnalysisConfig(grid_entity=GRID), START, END, local_hour=UTC_HOUR)
        self.assertEqual(report["submeters"], [])

    def test_the_summary_keeps_the_energy_without_the_power(self):
        summary = summary_of(self.report)
        self.assertNotIn("curve", summary)
        self.assertEqual(len(summary["submeters"]), 3)
        for m, full in zip(summary["submeters"], self.report["submeters"], strict=True):
            self.assertNotIn("power", m)
            self.assertEqual(m["energy_kwh"], full["energy_kwh"])
            self.assertEqual(m["name"], full["name"])
        self.assertIn("power", self.report["submeters"][0])  # the report itself is not changed
        # a report of an older add-on: nothing to drop
        self.assertEqual(summary_of({"curve": [1], "day": "2027-01-01"}), {"day": "2027-01-01"})


class PeakDevices(unittest.TestCase):
    def test_a_peak_names_the_devices_of_its_measured_part(self):
        big = Device("sensor.heater_plug_power", "Heater", 3000, [(12, 13)])
        histories, config = household([big, TV, LIGHTS], loads=[KETTLE])
        report = analyze(histories, config, START, END, local_hour=UTC_HOUR)
        peak = max(report["peaks"], key=lambda p: p["house_w"])
        measured = next(p for p in peak["parts"] if p["kind"] == "submetered")
        # the aggregated part is unchanged; the standby of the television is too small to be named
        self.assertEqual(measured["name"], "submetered")
        self.assertEqual([d["entity_id"] for d in measured["devices"]], [big.entity])
        self.assertEqual(measured["devices"][0]["name"], "Heater")
        self.assertAlmostEqual(measured["devices"][0]["power_w"], 3000, delta=5)
        self.assertLessEqual(sum(d["power_w"] for d in measured["devices"]), measured["power_w"])
        self.assertFalse(any(p["kind"] == "estimated" for p in peak["parts"]))  # the lights were off


class Encoding(unittest.TestCase):
    def test_small_changes_are_not_kept_switching_always_is(self):
        flicker = [(k, 2.0 + (k % 2)) for k in range(600)]  # a standby between 2 and 3 W
        self.assertEqual(encode_changes(flicker), [[0, 2]])
        blink = [(k, 0.0 if k % 100 else 3.0) for k in range(600)]  # 3 W for a minute, now and then
        self.assertEqual(len(encode_changes(blink)), 12)
        self.assertEqual(encode_changes([]), [])
        self.assertEqual(encode_changes([(k, 0.2) for k in range(100)]), [])

    def test_a_slow_drift_is_followed(self):
        ramp = [(k, 100 + k) for k in range(400)]
        out = encode_changes(ramp)
        self.assertLess(len(out), 80)
        decoded = decode(out, 400)
        self.assertTrue(
            all(abs(d - v) <= max(1, 0.02 * v) + 1 for d, (_, v) in zip(decoded, ramp, strict=True))
        )

    def test_never_more_than_the_limit(self):
        rnd = random.Random(7)
        # a wide tolerance is enough for a noisy device...
        noisy = [(k, 300 + rnd.gauss(0, 15)) for k in range(1440)]
        out = encode_changes(noisy)
        self.assertLessEqual(len(out), SUBMETER_POINTS)
        self.assertAlmostEqual(sum(decode(out)) / 1440, 300, delta=10)
        # ... not for one that switches every minute: the means of 5 minutes
        toggling = [(k, 1000.0 * (k % 2)) for k in range(1440)]
        out = encode_changes(toggling)
        self.assertLessEqual(len(out), SUBMETER_POINTS)
        self.assertAlmostEqual(sum(decode(out)) / 1440, 500, delta=50)
        wild = [(k, rnd.choice([0.0, 50.0, 400.0, 2000.0])) for k in range(1440)]
        out = encode_changes(wild)
        self.assertLessEqual(len(out), SUBMETER_POINTS)
        self.assertAlmostEqual(sum(decode(out)) / 1440, sum(v for _, v in wild) / 1440, delta=40)


class ThirtyDevices(unittest.TestCase):
    """The size of the detail on an installation with 30 measured devices."""

    def test_the_detail_stays_small(self):
        rnd = random.Random(3)
        devices = []
        for i in range(30):
            kind = i % 5
            if kind == 0:  # always on, noisy (a computer, a network cabinet)
                d = Device(f"sensor.plug_{i}_power", f"Plug {i}", 40 + 10 * i, [(0, 24)], noise_w=8)
            elif kind == 1:  # a fridge-like cycle: 20 minutes every hour
                uses = [(h + 0.1 * (i % 7), h + 0.1 * (i % 7) + 1 / 3) for h in range(23)]
                d = Device(f"sensor.plug_{i}_power", f"Plug {i}", 80 + i, uses, standby_w=1, noise_w=2)
            elif kind == 2:  # a few uses a day, standby in between
                a = rnd.uniform(6, 18)
                d = Device(
                    f"sensor.plug_{i}_power", f"Plug {i}", 150 * (1 + i % 4), [(a, a + 1.5)], standby_w=2
                )
            elif kind == 3:  # standby only
                d = Device(f"sensor.plug_{i}_power", f"Plug {i}", 0, [], standby_w=1.5 + i / 10)
            else:  # an estimated light
                d = Device(
                    f"sensor.light_{i}_power", f"Light {i}", 12 + i, [(6.5, 8), (18, 23)], estimated=True
                )
            devices.append(d)
        histories, config = household(devices)
        report = analyze(histories, config, START, END, local_hour=UTC_HOUR)
        detail = report["submeters"]
        self.assertEqual(len(detail), 30)
        self.assertTrue(all(len(m["power"]) <= SUBMETER_POINTS for m in detail))

        def packed(data) -> int:
            return len(gzip.compress(json.dumps(data, separators=(",", ":")).encode()))

        without = {k: v for k, v in report.items() if k not in ("submeters", "curve_step_s")}
        added = packed(report) - packed(without)
        # a few KB a day in practice; whatever the devices do, 30 x 288 changes at most
        self.assertLess(added, 16_000)
        self.assertLess(added, packed(without) / 2)
        self.assertLess(sum(len(m["power"]) for m in detail), 30 * SUBMETER_POINTS / 3)
        # the bound: every device at the limit, with powers that do not compress
        worst = [
            {**m, "power": [[5 * k, rnd.randrange(3000)] for k in range(SUBMETER_POINTS)]} for m in detail
        ]
        self.assertLess(packed(worst), 45_000)


class ManualList(unittest.TestCase):
    def test_a_sub_meter_given_by_hand_has_the_name_of_its_sensor(self):
        h = meter_with_channels()
        h.states.append(sensor("sensor.pump_power", "40", "power", "W", friendly_name="Pool pump"))
        d = derive(
            h.prefs(), h.states, h.registry, {"submeters": ["sensor.pump_power", "sensor.unknown_power"]}
        )
        names = {s.entity_id: s.name for s in d.config.submeters}
        self.assertEqual(names["sensor.pump_power"], "Pool pump")
        self.assertEqual(names["sensor.unknown_power"], "sensor.unknown_power")


if __name__ == "__main__":
    unittest.main()
