"""Tests of the offer of a long steady signature to a named variable
appliance (#190): a whole run of a heat pump the pairing made one use of is
offered as part of the appliance in the review, a short appliance at the
same power is not. Synthetic data only."""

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

from api import route  # noqa: E402
from nilm_core.registry import VariableRanges, variable_ranges  # noqa: E402
from review import RUN_MIN_S, Criteria, listing, offer_parts, run_offer, seen_ranges  # noqa: E402
from storage import ReportStore  # noqa: E402
from test_appliances import StoreAnalyzer  # noqa: E402
from test_registry import D0, act, summary  # noqa: E402

KEY = "signature:var-800w"
HEAT_PUMP = {"label": "Heat pump", "appliance": KEY}
APPLIANCES = [{"key": KEY, "name": "Heat pump"}]
MATURE = {"count": 6, "days_seen": 4}


def var(sid: str, power: float, **extra) -> dict:
    return {"id": sid, "kind": "variable", "band": "variable", "power_w": power, **extra}


def steady(sid: str, power: float, duration_s: float, band: str = "long", **extra) -> dict:
    return {
        "id": sid,
        "kind": "steady",
        "band": band,
        "power_w": power,
        "duration_s": duration_s,
        **MATURE,
        **extra,
    }


def registry(*others: dict) -> dict:
    """A heat pump named at 800 W and 2 kW, seen from 600 W to 2.4 kW."""
    return {
        "variable_tol": 0.5,
        "signatures": [
            var("var-800w", 800, seen_w=[600, 1100], **HEAT_PUMP),
            var("var-2000w", 2000, seen_w=[1500, 2400], **HEAT_PUMP),
            *others,
        ],
    }


def offers(reg: dict, appliances=APPLIANCES) -> dict:
    out = listing(reg, 0.0, Criteria(), [a["key"] for a in appliances])
    offer_parts(out, reg, appliances)
    return {s["id"]: s.get("part_of") for s in out["signatures"]}


class RunOfferTest(unittest.TestCase):
    def test_seen_range_is_the_range_without_the_tolerance(self):
        reg = registry()
        ranges = variable_ranges(reg)
        self.assertEqual(ranges.ranges, {f"key:{KEY}": (400.0, 3000.0)})
        self.assertEqual(seen_ranges(reg, ranges), {f"key:{KEY}": (600.0, 2400.0)})
        # a named signature without seen_w: its power
        reg["signatures"][1].pop("seen_w")
        self.assertEqual(seen_ranges(reg, variable_ranges(reg)), {f"key:{KEY}": (600.0, 2000.0)})

    def test_a_long_steady_signature_in_the_range_is_a_run(self):
        reg = registry()
        ranges = variable_ranges(reg)
        seen = seen_ranges(reg, ranges)
        run = steady("long-1400w", 1400, 2 * 3600)
        self.assertEqual(run_offer(run, ranges, seen), {"appliance": KEY, "range_w": [600, 2400]})
        # an hour, the median: the shortest a run is offered at
        self.assertEqual(RUN_MIN_S, 3600)
        self.assertIsNotNone(run_offer(steady("long-1400w", 1400, 3600), ranges, seen))
        # the uses the duration test leaves out: a kettle, an oven's preheat,
        # a heating of 40 minutes at the heat pump's power
        for short in (
            steady("short-1400w", 1400, 180, "short"),
            steady("medium-1400w", 1400, 15 * 60, "medium"),
            steady("medium-1400w-2", 1400, 40 * 60, "medium"),
            steady("long-1400w", 1400, 3599),
        ):
            self.assertIsNone(run_offer(short, ranges, seen), short)
        # not a steady signature
        cycling = {**run, "kind": "cycling", "band": "session"}
        self.assertIsNone(run_offer(cycling, ranges, seen))
        self.assertIsNone(run_offer({**run, "kind": "small", "band": "long"}, ranges, seen))
        self.assertIsNone(run_offer({**run, "power_w": 0}, ranges, seen))

    def test_only_at_a_power_the_appliance_was_seen_at(self):
        """The range of the blocks has the tolerance around each signature
        (400 W to 3 kW here); a whole run is one of the high levels the
        appliance was seen at (600 W to 2.4 kW)."""
        reg = registry()
        ranges = variable_ranges(reg)
        seen = seen_ranges(reg, ranges)
        for power, offered in ((590, False), (600, True), (2400, True), (2500, False), (7200, False)):
            got = run_offer(steady("long", power, 5400), ranges, seen)
            self.assertEqual(got is not None, offered, power)

    def test_an_appliance_named_by_its_label_alone_is_not_offered(self):
        """The panel merges into an appliance by its key."""
        reg = {"signatures": [var("var-800w", 800, label="Heat pump")]}
        ranges = variable_ranges(reg)
        self.assertTrue(ranges)
        self.assertIsNone(run_offer(steady("long-800w", 800, 5400), ranges, seen_ranges(reg, ranges)))

    def test_two_appliances_the_nearest_signature(self):
        pool = var(
            "var-1000w", 1000, label="Pool heater", appliance="signature:var-1000w", seen_w=[900, 1300]
        )
        reg = registry(pool)
        ranges = variable_ranges(reg)
        seen = seen_ranges(reg, ranges)
        self.assertEqual(run_offer(steady("a", 1050, 5400), ranges, seen)["appliance"], "signature:var-1000w")
        self.assertEqual(
            run_offer(steady("b", 1350, 5400), ranges, seen)["appliance"], KEY
        )  # out of the pool heater's
        self.assertEqual(run_offer(steady("c", 700, 5400), ranges, seen)["appliance"], KEY)
        self.assertEqual(run_offer(steady("d", 1800, 5400), ranges, seen)["appliance"], KEY)

    def test_nothing_without_a_named_variable_appliance(self):
        ranges = VariableRanges([var("var-800w", 800)], 0.5)
        self.assertFalse(ranges)
        reg = {"signatures": [var("var-800w", 800, **MATURE), steady("long-800w", 800, 5400)]}
        self.assertEqual(offers(reg), {"var-800w": None, "long-800w": None})


class ListingTest(unittest.TestCase):
    def test_review_offers_the_runs(self):
        reg = registry(
            steady("long-1400w", 1400, 2 * 3600),
            steady("long-700w", 700, 5400, review={"state": "waiting", "until_count": 99, "until": 1e12}),
            steady("long-1200w", 1200, 5400, review={"state": "ignored"}),
            steady("long-900w", 900, 5400, count=2, days_seen=1),  # immature: not listed
            steady("short-2000w", 2000, 120, "short"),  # a kettle at the heat pump's power
            steady("medium-1500w", 1500, 21 * 60, "medium"),  # 21 minutes each evening
            steady("long-3000w", 3000, 5400),  # a water heater above the range
            var("var-2900w", 2900, **MATURE),  # another level: #181
        )
        got = offers(reg)
        run = {"key": KEY, "name": "Heat pump", "via": "run", "range_w": [600, 2400]}
        self.assertEqual(got["long-1400w"], run)
        self.assertEqual(got["long-700w"], run)
        self.assertEqual(
            got["var-2900w"], {"key": KEY, "name": "Heat pump", "via": "variable", "range_w": [400, 3000]}
        )
        for sid in ("long-1200w", "short-2000w", "medium-1500w", "long-3000w"):
            self.assertIsNone(got[sid], sid)
        self.assertNotIn("long-900w", got)
        # the appliance is no longer declared: no offer
        self.assertTrue(all(v is None for v in offers(reg, [{"key": "other", "name": "Other"}]).values()))


class ApiTest(unittest.TestCase):
    """``GET /api/review`` offers a heat pump's whole runs, paired as long
    steady uses, to the heat pump once its blocks are named."""

    def test_review_offers_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ReportStore(tmp)
            analyzer = StoreAnalyzer(store, D0 + dt.timedelta(days=8))

            def call(method, target, body=None):
                return route(analyzer, store, method, target, json.dumps(body).encode() if body else b"")

            def block(d, hour, power):
                return {**act(d, hour, power, 5400, duty=0.8), "variable": True}

            for i in range(3):
                d = D0 + dt.timedelta(days=i)
                store.save(d.isoformat(), summary(d, [block(d, 2, 800), block(d, 6, 820)], curve_rows=10))
            analyzer.maintain()
            appliance = {
                "key": KEY,
                "name": "Heat pump",
                "sources": [{"type": "signature", "id": "var-800w"}],
            }
            self.assertEqual(call("PUT", "/api/appliances", {"appliances": [appliance]})[0], 200)
            for i in range(3, 8):
                d = D0 + dt.timedelta(days=i)
                acts = [
                    block(d, 2, 800),
                    act(d, 20, 810, 100 * 60),  # the hot-water run, paired as one use
                    act(d, 12, 815, 3 * 60),  # a kettle at the same power
                ]
                store.save(d.isoformat(), summary(d, acts, curve_rows=10))
            analyzer.maintain()
            listed = {s["id"]: s for s in call("GET", "/api/review")[1]["signatures"]}
            self.assertEqual(set(listed), {"long-800w", "short-800w"})
            self.assertEqual(listed["long-800w"]["part_of"]["via"], "run")
            self.assertEqual(listed["long-800w"]["part_of"]["key"], KEY)
            self.assertEqual(listed["long-800w"]["part_of"]["name"], "Heat pump")
            self.assertNotIn("part_of", listed["short-800w"])


if __name__ == "__main__":
    unittest.main()
