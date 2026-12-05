"""Signatures a real sub-meter measures (#141): a signature found on the days
a plug did not measure and gone on the days it does is the plug's appliance.
Detection from the stored days, its place in the registry, the review and
the API, and the day's coverage of each sub-meter. Synthetic data only."""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import duplicates  # noqa: E402
from api import route  # noqa: E402
from duplicates import MEASURED, UNAVAILABLE, detect, profile  # noqa: E402
from nilm_core import AnalysisConfig, SubmeterConfig, analyze  # noqa: E402
from nilm_core.registry import cold_models  # noqa: E402
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.report import SUBMETER_POINTS, encode_changes, submeter_profile  # noqa: E402
from review import Criteria, listing, state  # noqa: E402
from service import Analyzer  # noqa: E402
from storage import ReportStore, summary_of  # noqa: E402
from synth import DAY0, HOUR, Compressor, House, Steady, cold_day  # noqa: E402
from test_registry import D0, UTC_HOUR, act, midnight  # noqa: E402
from test_registry import summary as base_summary  # noqa: E402

UTC = dt.UTC
PLUG = "sensor.kettle_plug_power"
OTHER = "sensor.tv_plug_power"
SID = "short-2000w"
C = Criteria()


def day_of(i: int) -> dt.date:
    return D0 + dt.timedelta(days=i)


def kettle_day(
    i: int,
    code: str,
    *,
    listed: bool = True,
    plug_kwh: float = 0.17,
    plug: str = PLUG,
    estimated: bool = False,
    running_w: float | None = None,
) -> dict:
    """One stored day. ``code``: ``S`` the kettle is in the curve (its
    signature is found, no plug), ``P`` the plug measures it (no
    signature), ``B`` both, ``p`` the plug measured a part of the day and
    the signature is found, ``-`` neither (not used, no plug), ``0`` the
    plug measures and the kettle is not used. ``listed``: the report says
    how much of the day each sub-meter measured (add-on 0.40.0+);
    ``running_w``: the compact profile of the plug's day (add-on 0.44.0+,
    #162)."""
    d = day_of(i)
    uses = [act(d, 7 + 5 * k, 2000, 150) for k in range(2)] if code in "SBp" else []
    out = base_summary(d, [{**a, "signature": "d1"} for a in uses])
    if uses:
        out["signatures"] = [
            {"id": "d1", "kind": "steady", "band": "short", "power_w": 2000, "count": 2, "energy_kwh": 0.167}
        ]
    out["config"] = {"tracked": []}
    out["submeters"] = []
    if code in "PBp0":
        coverage = 0.4 if code == "p" else 1.0
        if code != "0":
            item = {"entity_id": plug, "name": "Kettle plug", "estimated": estimated, "energy_kwh": plug_kwh}
            if running_w is not None:
                item.update(running_w=running_w, on_s=300)
            out["submeters"].append(item)
        if listed:
            out["config"]["submeters"] = [
                {"entity_id": plug, "name": "Kettle plug", "estimated": estimated, "coverage": coverage}
            ]
        else:
            role = "estimated" if estimated else "submeter"
            out["config"]["tracked"].append(
                {"name": "Kettle plug", "energy_entity": "sensor.e", "power_entity": plug, "role": role}
            )
    elif listed:
        out["config"]["submeters"] = []
    return out


def sums(pattern: str, **kwargs) -> dict[str, dict]:
    return {day_of(i).isoformat(): kettle_day(i, code, **kwargs) for i, code in enumerate(pattern)}


def registry_of(summaries: dict, previous=None) -> dict:
    last = dt.date.fromisoformat(max(summaries))
    return update_registry(previous, summaries, midnight(last + dt.timedelta(days=1)), None, UTC_HOUR)


def full_report(summary: dict, watts: float = 2000.0) -> dict:
    """The full report of a day: the plug's per-minute power, two uses."""
    out = dict(summary)
    out["curve_step_s"] = 60
    out["submeters"] = [
        {**m, "power": [[10, 1], [420, round(watts)], [423, 1], [720, round(watts)], [723, 1]]}
        for m in summary["submeters"]
    ]
    return out


def run(pattern: str, watts: float | None = 2000.0, previous=None, own=None, **kwargs) -> dict:
    summaries = sums(pattern, **kwargs)
    registry = registry_of(summaries)

    def load(day: str):
        return full_report(summaries[day], watts) if watts is not None else None

    return detect(summaries, registry, load, previous, own)


class DetectTests(unittest.TestCase):
    def test_signature_gone_since_the_plug_measures(self):
        found = run("SSSSPPP")
        self.assertEqual(set(found), {SID})
        entry = found[SID]
        self.assertEqual(entry["entity_id"], PLUG)
        self.assertEqual(entry["name"], "Kettle plug")
        self.assertEqual(entry["state"], MEASURED)
        self.assertEqual(entry["since"], day_of(4).isoformat())
        self.assertEqual((entry["found_days"], entry["measured_days"]), (4, 3))
        self.assertEqual(entry["power_w"], 2000)
        self.assertAlmostEqual(entry["energy_ratio"], 1.02, places=2)

    def test_plug_first_then_an_outage_then_back(self):
        # the plug measured, went away for four days (the appliance got a
        # signature), and measures again
        entry = run("PPPSSSSPPP")[SID]
        self.assertEqual((entry["state"], entry["since"]), (MEASURED, day_of(7).isoformat()))
        self.assertEqual((entry["found_days"], entry["measured_days"]), (4, 6))

    def test_needs_enough_days_of_each(self):
        self.assertEqual(run("SSSSPP"), {})  # two measured days
        self.assertEqual(run("SSPPPP"), {})  # found on two days only
        self.assertEqual(run("SSSSSSS"), {})  # no sub-meter at all
        self.assertEqual(run("PPPPPPP"), {})  # never found

    def test_signature_still_found_while_the_plug_measures(self):
        # another appliance: the plug's arrival changed nothing for it
        self.assertEqual(run("SSSSBBBB"), {})
        self.assertEqual(run("SSSSPBBPBP"), {})
        # one day in twelve is tolerated (another load of that power)
        self.assertIn(SID, run("SSSS" + "PPPPPBPPPPPP"))

    def test_rare_appliance_is_not_evidence(self):
        # used one day in four: not finding it on three days says nothing
        self.assertEqual(run("S---S---S---PPP"), {})
        # ... on twelve days it does
        self.assertIn(SID, run("S---S---S---" + "P" * 12))

    def test_another_power_is_another_appliance(self):
        self.assertEqual(run("SSSSPPP", watts=1200.0), {})
        self.assertIn(SID, run("SSSSPPP", watts=1700.0))

    def test_another_energy_is_another_appliance(self):
        self.assertEqual(run("SSSSPPP", plug_kwh=0.5), {})
        self.assertEqual(run("SSSSPPP", plug_kwh=0.05), {})

    def test_without_the_plug_detail_the_energy_must_be_closer(self):
        self.assertIn(SID, run("SSSSPPP", watts=None))
        self.assertIsNone(run("SSSSPPP", watts=None)[SID]["power_w"])
        self.assertIn(SID, run("SSSSPPP", plug_kwh=0.3))  # 1.8 times, the power agrees
        self.assertEqual(run("SSSSPPP", watts=None, plug_kwh=0.3), {})

    def test_power_from_the_compact_profile_of_the_summaries(self):
        # #162: the full reports are gone, the summaries keep the plug's power
        entry = run("SSSSPPP", watts=None, running_w=1990)[SID]
        self.assertEqual(entry["power_w"], 1990)
        self.assertEqual(run("SSSSPPP", watts=None, running_w=1200), {})
        # the power agrees: the energies may differ as much as with the full detail
        self.assertIn(SID, run("SSSSPPP", watts=None, running_w=2000, plug_kwh=0.3))
        # the summary wins over the full report of the same day
        self.assertEqual(run("SSSSPPP", watts=1200.0, running_w=2000)[SID]["power_w"], 2000)

    def test_full_reports_for_the_days_summarised_before_the_profile(self):
        summaries = sums("SSSSPPP")
        # the last measured day has a profile, the two before only their full report
        last = max(summaries)
        summaries[last]["submeters"][0].update(running_w=2100, on_s=300)
        registry = registry_of(summaries)
        read: list[str] = []

        def load(day: str):
            read.append(day)
            return full_report(summaries[day], 1900.0)

        entry = detect(summaries, registry, load)[SID]
        self.assertEqual(entry["power_w"], 1900)  # median of 2100, 1900, 1900
        self.assertNotIn(last, read)
        # a broken profile is ignored
        summaries[last]["submeters"][0]["running_w"] = "x"
        self.assertEqual(detect(summaries, registry, load)[SID]["power_w"], 1900)

    def test_estimated_device_is_not_a_measurement(self):
        self.assertEqual(run("SSSSPPP", estimated=True), {})
        self.assertEqual(run("SSSSPPP", estimated=True, listed=False), {})

    def test_plug_unavailable_again(self):
        entry = run("SSSSPPPSS")[SID]
        self.assertEqual((entry["state"], entry["since"]), (UNAVAILABLE, day_of(7).isoformat()))
        self.assertEqual(entry["found_days"], 6)

    def test_partial_days_are_left_out(self):
        # the plug came back in the afternoon: both that day
        entry = run("SSSSpPPP")[SID]
        self.assertEqual((entry["found_days"], entry["measured_days"]), (4, 3))
        self.assertEqual(entry["since"], day_of(4).isoformat())

    def test_reports_before_the_coverage(self):
        # the day does not say how much the plug measured: a day with both,
        # next to a day without the plug, is the day it came back or left
        entry = run("SSSSBPPP", listed=False)[SID]
        self.assertEqual((entry["found_days"], entry["measured_days"]), (4, 3))
        entry = run("SSSSPPPB", listed=False)[SID]  # the last day: maybe the first of an outage
        self.assertEqual(entry["measured_days"], 3)
        self.assertEqual(run("SSSSPBBP", listed=False), {})

    def test_plug_that_draws_nothing_still_measures(self):
        # listed with its coverage, nothing drawn: a measured day
        entry = run("SSSSPP0P")[SID]
        self.assertEqual(entry["measured_days"], 4)

    def test_ignored_signature_is_left_alone(self):
        summaries = sums("SSSSPPP")
        registry = registry_of(summaries)
        registry["signatures"][0]["review"] = {"state": "ignored", "at": 0}
        self.assertEqual(detect(summaries, registry), {})

    def test_own_sub_meter_is_not_a_duplicate(self):
        # merged: the plug counts the appliance, the signature the days without it
        self.assertEqual(run("SSSSPPP", own={SID: {PLUG}}), {})
        self.assertIn(SID, run("SSSSPPP", own={SID: {OTHER}}))

    def test_the_nearest_sub_meter_wins(self):
        summaries = sums("SSSSPPP")
        for i in (4, 5, 6):
            s = summaries[day_of(i).isoformat()]
            s["submeters"].append(
                {"entity_id": OTHER, "name": "Other", "estimated": False, "energy_kwh": 0.2}
            )
            s["config"]["submeters"].append(
                {"entity_id": OTHER, "name": "Other", "estimated": False, "coverage": 1.0}
            )

        def load(day):
            report = full_report(summaries[day])
            for m in report["submeters"]:
                if m["entity_id"] == OTHER:
                    m["power"] = [[400, 1600], [404, 0]]
            return report

        self.assertEqual(detect(summaries, registry_of(summaries), load)[SID]["entity_id"], PLUG)

    def test_kept_once_the_days_it_was_found_on_are_forgotten(self):
        first = run("SSSSPPP")[SID]
        # months later: only days with the plug are stored
        summaries = {day_of(200 + i).isoformat(): kettle_day(200 + i, "P") for i in range(5)}
        registry = registry_of(sums("SSSSPPP"))
        self.assertEqual(detect(summaries, registry), {})
        kept = detect(summaries, registry, previous={SID: first})[SID]
        self.assertEqual(kept["entity_id"], PLUG)
        self.assertEqual(kept["state"], MEASURED)
        self.assertEqual(kept["since"], first["since"])  # began before the stored days
        self.assertEqual(kept["found_days"], first["found_days"])

    def test_dropped_when_contradicted(self):
        first = run("SSSSPPP")[SID]
        summaries = sums("SSSSPPPBBBB")
        self.assertEqual(detect(summaries, registry_of(summaries), previous={SID: first}), {})
        # the sub-meter is gone from every stored day: nothing to compare with
        summaries = sums("SSSSSS")
        self.assertEqual(detect(summaries, registry_of(summaries), previous={SID: first}), {})

    def test_profile(self):
        # a standby, two runs, a short peak: the power of the runs
        power = [[0, 1], [100, 64], [109, 1], [143, 150], [144, 64], [152, 1]]
        self.assertEqual(profile(power, 1440), 64)
        # heating and a pump: the heating has the energy
        self.assertEqual(profile([[60, 2000], [90, 100], [150, 0]], 1440), 2000)
        self.assertIsNone(profile([], 1440))
        self.assertIsNone(profile([[5, 0]], 1440))
        self.assertIsNone(profile([["x", 1]], 1440))

    def test_compact_profile(self):
        # #162: the same rule, on the per-minute powers at full resolution
        means = [(k, 1.0) for k in range(100)] + [(100 + k, 64.0) for k in range(9)] + [(109, 150.0)]
        self.assertEqual(submeter_profile(means, 60.0), {"running_w": 64, "on_s": 600})
        self.assertEqual(submeter_profile([(0, 0.0), (1, 0.2)], 60.0), {"running_w": None, "on_s": 0})
        self.assertEqual(submeter_profile([], 60.0), {"running_w": None, "on_s": 0})
        # a device that switches every minute: more changes than a report
        # keeps, its encoded power is averaged, its profile is not
        means = [(k, 1500.0 if k % 2 else 0.0) for k in range(1200)]
        encoded = encode_changes(means)
        self.assertLessEqual(len(encoded), SUBMETER_POINTS)
        self.assertLess(profile(encoded, 1200), 1000)
        self.assertEqual(submeter_profile(means, 60.0), {"running_w": 1500, "on_s": 600 * 60})

    def test_meters(self):
        known = duplicates.meters(sums("SPp0"))
        self.assertEqual(set(known), {PLUG})
        days = [day_of(i).isoformat() for i in range(4)]
        self.assertEqual([known[PLUG].on(d) for d in days], ["none", "full", "partial", "full"])


class ReviewTests(unittest.TestCase):
    def sig(self, **extra):
        return {
            "id": SID,
            "kind": "steady",
            "band": "short",
            "power_w": 2000,
            "count": 8,
            "days_seen": 4,
        } | extra

    def test_not_proposed_while_measured(self):
        by = {"entity_id": PLUG, "name": "Kettle plug", "state": MEASURED, "since": "2027-01-05"}
        self.assertEqual(state(self.sig(), 0, C, ()), "proposed")
        self.assertEqual(state(self.sig(measured_by=by), 0, C, ()), "measured")
        # asked to wait, or sent back to review: still nothing to name
        waiting = {"state": "waiting", "until_count": 99, "until": 1e12}
        self.assertEqual(state(self.sig(measured_by=by, review=waiting), 0, C, ()), "measured")
        self.assertEqual(state(self.sig(measured_by=by, review={"state": "proposed"}), 0, C, ()), "measured")

    def test_named_or_ignored_keeps_its_state(self):
        by = {"entity_id": PLUG, "state": MEASURED, "since": "2027-01-05"}
        self.assertEqual(state(self.sig(measured_by=by, label="Kettle"), 0, C, ()), "validated")
        self.assertEqual(
            state(self.sig(measured_by=by, review={"state": "ignored", "at": 0}), 0, C, ()), "ignored"
        )

    def test_proposed_again_when_the_plug_is_unavailable(self):
        by = {"entity_id": PLUG, "name": "Kettle plug", "state": UNAVAILABLE, "since": "2027-01-08"}
        self.assertEqual(state(self.sig(measured_by=by), 0, C, ()), "proposed")
        out = listing({"signatures": [self.sig(measured_by=by)]}, 0, C, ())
        self.assertEqual(out["signatures"][0]["measured_by"], by)  # the panel says since when

    def test_listing_hides_and_counts(self):
        by = {"entity_id": PLUG, "state": MEASURED, "since": "2027-01-05"}
        out = listing({"signatures": [self.sig(measured_by=by), self.sig(id="short-1000w")]}, 0, C, ())
        self.assertEqual([s["id"] for s in out["signatures"]], ["short-1000w"])
        self.assertEqual(out["counts"]["proposed"], 1)
        self.assertEqual(out["counts"]["measured"], 1)


class StoreAnalyzer(Analyzer):
    def __init__(self, store, today: dt.date):
        super().__init__(None, store, {}, clock=lambda: midnight(today) + 5 * 3600)
        self.tz = UTC


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ReportStore(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def night(self, pattern: str) -> Analyzer:
        """Store the days of ``pattern`` not stored yet, then the nightly maintenance."""
        have = set(self.store.summary_days())
        for i, code in enumerate(pattern):
            if day_of(i).isoformat() not in have:
                self.store.save(day_of(i).isoformat(), full_report(kettle_day(i, code)))
        analyzer = StoreAnalyzer(self.store, day_of(len(pattern)))
        analyzer.appliances = self.store.load_appliances()
        analyzer.maintain()
        return analyzer

    def call(self, analyzer, method, target, body=None):
        raw = json.dumps(body).encode() if body is not None else b""
        return route(analyzer, self.store, method, target, raw)

    def measured_by(self):
        return self.store.load_registry()["signatures"][0].get("measured_by")

    def test_nightly_run_marks_the_signature(self):
        self.night("SSSS")
        self.assertIsNone(self.measured_by())
        self.night("SSSSPP")
        self.assertIsNone(self.measured_by())
        analyzer = self.night("SSSSPPP")
        entry = self.measured_by()
        self.assertEqual((entry["entity_id"], entry["state"]), (PLUG, MEASURED))
        self.assertEqual(entry["since"], day_of(4).isoformat())
        # served with the registry and counted by the review, not proposed
        status, registry = self.call(analyzer, "GET", "/api/signatures")
        self.assertEqual(status, 200)
        self.assertEqual(registry["signatures"][0]["measured_by"], entry)
        status, review = self.call(analyzer, "GET", "/api/review")
        self.assertEqual(review["signatures"], [])
        self.assertEqual(review["counts"]["measured"], 1)
        # the plug goes away: proposed again, with the note
        analyzer = self.night("SSSSPPPSS")
        status, review = self.call(analyzer, "GET", "/api/review")
        self.assertEqual([s["id"] for s in review["signatures"]], [SID])
        self.assertEqual(review["signatures"][0]["measured_by"]["state"], UNAVAILABLE)
        self.assertEqual(review["signatures"][0]["measured_by"]["since"], day_of(7).isoformat())

    def test_a_decision_keeps_the_mark(self):
        analyzer = self.night("SSSSPPP")
        entry = self.measured_by()
        analyzer.decide(SID, "wait")
        self.assertEqual(self.measured_by(), entry)

    def test_merging_with_the_plug_clears_the_mark_at_once(self):
        analyzer = self.night("SSSSPPP")
        named = {"key": "signature:" + SID, "name": "Kettle", "sources": [{"type": "signature", "id": SID}]}
        analyzer.set_appliances([named])
        self.assertEqual(self.measured_by()["entity_id"], PLUG)  # a named duplicate
        merged = {**named, "sources": [*named["sources"], {"type": "submeter", "entity_id": PLUG}]}
        analyzer.set_appliances([merged])
        self.assertIsNone(self.measured_by())
        # and the following nights leave it alone
        self.night("SSSSPPPP")
        self.assertIsNone(self.measured_by())

    def test_a_failure_keeps_the_previous_marks(self):
        analyzer = self.night("SSSSPPP")
        entry = self.measured_by()
        original = duplicates.found
        duplicates.found = lambda *a, **k: 1 / 0
        try:
            with self.assertLogs("service", level="ERROR"):
                analyzer.maintain()
        finally:
            duplicates.found = original
        self.assertEqual(self.measured_by(), entry)


# ---------------------------------------------------------------------------
# the day's report says how much of the day each sub-meter measured
# ---------------------------------------------------------------------------
TODAY = dt.date(2027, 3, 10)


def snapshot():
    def sensor(entity, device_class, unit, state="1"):
        return {
            "entity_id": entity,
            "state": state,
            "attributes": {"device_class": device_class, "unit_of_measurement": unit},
        }

    states = [
        sensor("sensor.grid_energy", "energy", "kWh"),
        sensor("sensor.grid_power", "power", "W"),
        sensor("sensor.plug_energy", "energy", "kWh"),
        sensor("sensor.plug_power", "power", "W"),
    ]
    registry = [
        {"entity_id": "sensor.grid_energy", "device_id": "meter", "platform": "test"},
        {"entity_id": "sensor.grid_power", "device_id": "meter", "platform": "test"},
        {"entity_id": "sensor.plug_energy", "device_id": "plug", "platform": "test"},
        {"entity_id": "sensor.plug_power", "device_id": "plug", "platform": "test"},
    ]
    prefs = {
        "energy_sources": [{"type": "grid", "flow_from": [{"stat_energy_from": "sensor.grid_energy"}]}],
        "device_consumption": [{"stat_consumption": "sensor.plug_energy"}],
    }
    return {"prefs": prefs, "states": states, "registry": registry, "config": {"time_zone": "UTC"}}


class FakeHA:
    """A house whose plug reported from noon only on the analysed day."""

    def __init__(self):
        start = midnight(TODAY) - 86400
        self.since = start + 12 * 3600
        self.house = House(base_w=250, loads=[Steady(start + 4 * 3600, start + 6 * 3600, 2000)])

    def snapshot(self):
        return snapshot()

    def history(self, entities, start, end):
        out = self.house.histories(start, end, dt=60)
        out["sensor.plug_power"] = [(start, "unavailable"), (self.since, "40"), (self.since + 600, "41")]
        return {e: rows for e, rows in out.items() if e in entities or e == "sensor.grid_power"}


class CoverageTests(unittest.TestCase):
    def test_report_lists_the_coverage_of_each_sub_meter(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ReportStore(tmp)
            now = midnight(TODAY) + 5 * 3600
            analyzer = Analyzer(FakeHA(), store, {"backfill_days": 1}, clock=lambda: now)
            analyzer.catch_up()
            day = (TODAY - dt.timedelta(days=1)).isoformat()
            listed = store.load_summary(day)["config"]["submeters"]
            self.assertEqual(
                listed,
                [
                    {
                        "entity_id": "sensor.plug_power",
                        "name": listed[0]["name"],
                        "estimated": False,
                        "coverage": 0.5,
                    }
                ],
            )
            known = duplicates.meters({day: store.load_summary(day)})
            self.assertEqual(known["sensor.plug_power"].on(day), "partial")


# ---------------------------------------------------------------------------
# the whole chain on a cold appliance
# ---------------------------------------------------------------------------
GRID = "sensor.grid_power"
FRIDGE = "sensor.fridge_plug_power"
DAY = 24 * HOUR


class ColdApplianceTests(unittest.TestCase):
    def test_fridge_found_without_its_plug_then_measured(self):
        """A fridge's plug is unavailable for four days: the cold appliances
        find the fridge in the curve. The plug then measures again: the
        signature is no longer found, and is the plug's appliance."""
        summaries: dict[str, dict] = {}
        reports: dict[str, dict] = {}
        registry = None
        detected = []
        for i in range(7):
            day0 = DAY0 + i * DAY
            fridge = Compressor(day0 - 3 * HOUR, day0 + DAY, 85, 72, 540, 2040, seed=1 + i)
            hist = cold_day([fridge], day0=day0, seed=5 + i)
            plugged = i >= 4
            meters = []
            if plugged:
                hist[FRIDGE] = [(t, f"{fridge.power_at(t):.1f}") for t, _ in hist[GRID]]
                meters = [SubmeterConfig(FRIDGE, "Fridge plug")]
            cfg = AnalysisConfig(
                grid_entity=GRID,
                adaptive_threshold=True,
                cold_appliances=True,
                submeters=meters,
                cold_models=cold_models(registry),
            )
            hour = lambda ts, d=day0: int((ts - d) // HOUR) % 24  # noqa: E731
            report = analyze(hist, cfg, day0, day0 + DAY, local_hour=hour)
            day = (dt.date(2027, 1, 1) + dt.timedelta(days=i)).isoformat()
            report["config"] = {
                "submeters": [
                    {"entity_id": m.entity_id, "name": m.name, "estimated": False, "coverage": 1.0}
                    for m in meters
                ]
            }
            reports[day] = report
            summaries[day] = summary_of(report)
            registry = update_registry(registry, summaries, day0 + DAY, local_hour=hour)
            detected.append(detect(summaries, registry, reports.get))
            # the compact profile of the summary is enough (#162)
            self.assertEqual(detect(summaries, registry), detected[-1])
        cold = [s for s in registry["signatures"] if s["kind"] == "cold"]
        self.assertEqual(len(cold), 1)
        sid = cold[0]["id"]
        # found on the days without the plug, not since it measures
        for i, summary in enumerate(summaries.values()):
            self.assertEqual(bool(summary.get("cold")), i < 4, i)
        self.assertEqual(detected[:6], [{}] * 6)  # not before three measured days
        entry = detected[6][sid]
        self.assertEqual(entry["entity_id"], FRIDGE)
        self.assertEqual(entry["state"], MEASURED)
        self.assertEqual(entry["since"], "2027-01-05")
        self.assertEqual((entry["found_days"], entry["measured_days"]), (4, 3))
        self.assertAlmostEqual(entry["power_w"], cold[0]["power_w"], delta=15)
        plug = summaries["2027-01-07"]["submeters"][0]
        self.assertNotIn("power", plug)
        self.assertAlmostEqual(plug["on_s"], DAY * 540 / (540 + 2040), delta=2 * HOUR)
        self.assertGreater(entry["energy_ratio"], 0.7)
        self.assertLess(entry["energy_ratio"], 1.4)
        # not proposed in the review while the plug measures it
        marked = {**cold[0], "measured_by": entry}
        self.assertEqual(state(cold[0], 0, C, ()), "proposed")
        self.assertEqual(state(marked, 0, C, ()), "measured")


if __name__ == "__main__":
    unittest.main()
