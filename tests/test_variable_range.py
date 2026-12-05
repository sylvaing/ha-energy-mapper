"""Tests of the range of a named variable appliance (#181): the blocks
anywhere in the range its named signatures cover are its uses and make no
new signature; a new ``var-`` signature next to that range is offered to
the appliance in the review. Synthetic data only."""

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
from nilm_core.activations import Activation  # noqa: E402
from nilm_core.registry import (  # noqa: E402
    Matcher,
    VariableRanges,
    annotate_report,
    variable_models,
    variable_offer,
    variable_ranges,
)
from nilm_core.variable import of_model  # noqa: E402
from review import Criteria, listing, offer_parts  # noqa: E402
from storage import ReportStore  # noqa: E402
from test_appliances import StoreAnalyzer  # noqa: E402
from test_registry import D0, act, by_id, nightly, summary  # noqa: E402

KEY = "signature:var-800w"
HEAT_PUMP = {"label": "Heat pump", "appliance": KEY}


def block(day: dt.date, hour: float, power: float, duration_s: float = 5400):
    return {**act(day, hour, power, duration_s, duty=0.8), "variable": True}


def sig(sid: str, power: float, **extra) -> dict:
    return {"id": sid, "kind": "variable", "band": "variable", "power_w": power, **extra}


def variable(registry) -> list[dict]:
    return sorted((s for s in registry["signatures"] if s["kind"] == "variable"), key=lambda s: s["power_w"])


def nights(powers_by_day, name=None, registry=None, start=0):
    """The registry after each of these days of blocks; ``name(registry)``
    is what the user does after each night."""
    sums = {}
    for i, powers in enumerate(powers_by_day, start):
        d = D0 + dt.timedelta(days=i)
        sums[d.isoformat()] = summary(d, [block(d, 2 + 3 * k, p) for k, p in enumerate(powers)])
        registry = nightly(sums, d, registry)
        if name:
            name(registry)
    return registry, sums


def name_all(registry):
    for s in registry["signatures"]:
        if s["kind"] == "variable" and (s.get("review") or {}).get("state") != "ignored":
            s.update(HEAT_PUMP)


def night(sums, d, registry, acts):
    """One more night; the appliances are applied again after it, as the
    service does (``appliances.apply_to_registry``)."""
    sums[d.isoformat()] = summary(d, acts)
    registry = nightly(sums, d, registry)
    for s in registry["signatures"]:
        if s.get("label") == HEAT_PUMP["label"]:
            s.update(HEAT_PUMP)
    return registry


class RangesTest(unittest.TestCase):
    def test_one_named_signature_is_its_tolerance(self):
        r = VariableRanges([sig("var-800w", 800, **HEAT_PUMP), sig("var-2000w", 2000)], 0.5)
        self.assertEqual(r.ranges, {f"key:{KEY}": (400.0, 1200.0)})
        self.assertEqual([r.of(p) for p in (399, 400, 1200, 1201)], [None, "var-800w", "var-800w", None])
        self.assertEqual(r.range_of("var-800w"), (400.0, 1200.0))
        self.assertIsNone(r.range_of("var-2000w"))

    def test_the_signatures_of_one_appliance_are_one_range(self):
        """500 W and 2 kW named for one appliance: 900 W, in the tolerance
        of neither, is in the range, a use of the nearest."""
        sigs = [sig("var-500w", 500, **HEAT_PUMP), sig("var-2000w", 2000, **HEAT_PUMP)]
        r = VariableRanges(sigs, 0.5)
        self.assertEqual(r.ranges, {f"key:{KEY}": (250.0, 3000.0)})
        self.assertEqual(r.of(900), "var-500w")
        self.assertEqual(r.of(1300), "var-2000w")
        self.assertEqual(r.of(2900), "var-2000w")
        self.assertIsNone(r.of(3100))
        # two appliances: two ranges, the nearest signature where they overlap
        other = sig("var-900w", 900, label="Pool heater", appliance="signature:var-900w")
        r = VariableRanges([*sigs, other], 0.5)
        self.assertEqual(len(r.ranges), 2)
        self.assertEqual(r.of(950), "var-900w")
        self.assertEqual(r.of(600), "var-500w")

    def test_who_names(self):
        named = [
            sig("a", 800, label="Heat pump"),  # a label alone (an older registry)
            sig("b", 1500, label="Heat pump"),
            sig("c", 5000, review={"state": "validated", "appliance": "load:switch.x"}),
            sig("d", 5600, appliance="load:switch.x"),
        ]
        out = [
            sig("e", 800),
            sig("f", 800, label="x", review={"state": "ignored"}),
            {"id": "g", "kind": "steady", "band": "long", "power_w": 800, "label": "Heater"},
        ]
        r = VariableRanges([*named, *out], 0.5)
        self.assertEqual(
            r.ranges, {"label:Heat pump": (400.0, 2250.0), "key:load:switch.x": (2500.0, 8400.0)}
        )
        self.assertEqual(set(r.ids), {"a", "b", "c", "d"})
        self.assertFalse(VariableRanges(out, 0.5))

    def test_an_ignored_signature_keeps_what_is_nearer_to_it(self):
        sigs = [sig("var-800w", 800, **HEAT_PUMP), sig("var-1100w", 1100, review={"state": "ignored"})]
        r = VariableRanges(sigs, 0.5)
        self.assertEqual(r.of(900), "var-800w")
        self.assertIsNone(r.of(1000))  # nearer to the ignored one
        self.assertIsNone(r.of(1150))

    def test_models_carry_the_range(self):
        reg = {"signatures": [sig("var-500w", 500, **HEAT_PUMP), sig("var-2000w", 2000, **HEAT_PUMP)]}
        models = variable_models(reg)
        self.assertEqual(
            models,
            [
                {"id": "var-500w", "power_w": 500.0, "range_w": [250.0, 3000.0]},
                {"id": "var-2000w", "power_w": 2000.0, "range_w": [250.0, 3000.0]},
            ],
        )
        at = lambda w: Activation(start=0.0, end=3600.0, power_w=w)  # noqa: E731
        self.assertEqual(of_model(at(900), models)["id"], "var-500w")
        self.assertEqual(of_model(at(1400), models)["id"], "var-2000w")
        self.assertIsNone(of_model(at(3100), models))
        # without a range (a model given by hand): the tolerance around its power
        plain = [{"id": "var-500w", "power_w": 500}, {"id": "var-2000w", "power_w": 2000}]
        self.assertIsNone(of_model(at(900), plain))
        self.assertEqual(of_model(at(700), plain)["id"], "var-500w")


class RegistryTest(unittest.TestCase):
    """Nights of blocks at two levels (a heating, and a heating on a cold
    night), then at a third one."""

    DAYS = [[600, 610, 1200], [620, 1200, 1250], [580, 660, 1180]]

    def test_not_named_nothing_moves(self):
        reg, _ = nights(self.DAYS)
        self.assertEqual([s["id"] for s in variable(reg)], ["var-600w", "var-1200w"])
        self.assertFalse(variable_ranges(reg))
        self.assertEqual(variable_models(reg), [])
        self.assertTrue(all("seen_w" not in s for s in reg["signatures"]))

    def test_the_range_takes_the_blocks_between_its_signatures(self):
        reg, sums = nights(self.DAYS, name_all)
        self.assertEqual([s["id"] for s in variable(reg)], ["var-600w", "var-1200w"])
        low, high = variable(reg)
        # what their uses covered since they are named (the first night made them)
        self.assertEqual((low["seen_w"], high["seen_w"]), ([580, 660], [1180, 1250]))
        self.assertEqual(
            variable_ranges(reg).ranges, {f"key:{KEY}": (low["power_w"] * 0.5, high["power_w"] * 1.5)}
        )
        d = D0 + dt.timedelta(days=3)
        reg = night(sums, d, reg, [block(d, 2, 880), block(d, 6, 1700), block(d, 10, 320)])
        self.assertEqual([s["id"] for s in variable(reg)], ["var-600w", "var-1200w"])
        low, high = variable(reg)
        self.assertEqual((low["count"], high["count"]), (7, 5))
        self.assertEqual((low["seen_w"], high["seen_w"]), ([320, 880], [1180, 1700]))
        self.assertTrue(all(s["label"] == "Heat pump" for s in variable(reg)))

    def test_two_levels_in_the_range_of_one_named_signature(self):
        """One signature named at 800 W; the blocks then come at 500 W and
        at 1.15 kW: two clusters from scratch, both in its range. They were
        the uses of the name and of a new signature; they are its uses, and
        stay so when its centre goes to the more frequent of the two."""
        first = [[800, 820, 780]] * 2
        then = [[500, 520, 510, 1150]] * 3

        def run(named: bool):
            reg, _ = nights(first, name_all if named else None)
            sums = {}
            for i, powers in enumerate(then, 40):  # the first nights are no longer stored
                d = D0 + dt.timedelta(days=i)
                reg = night(sums, d, reg, [block(d, 2 + 3 * k, p) for k, p in enumerate(powers)])
            return reg

        self.assertEqual(len(variable(run(False))), 2)
        named = variable(run(True))
        self.assertEqual([s["id"] for s in named], ["var-800w"])
        self.assertEqual(named[0]["count"], 12)
        self.assertLess(named[0]["power_w"] * 1.5, 1150)
        self.assertEqual(named[0]["seen_w"], [500, 1150])

    def test_out_of_the_range_a_new_signature_offered_to_the_appliance(self):
        reg, sums = nights(self.DAYS, name_all)
        for i in range(3, 6):  # a hot-water run with the backup heater, an EV charge
            d = D0 + dt.timedelta(days=i)
            reg = night(sums, d, reg, [block(d, 2, 640), block(d, 5, 2900), block(d, 9, 7200)])
        ids = ["var-600w", "var-1200w", "var-2900w", "var-7200w"]
        self.assertEqual([s["id"] for s in variable(reg)], ids)
        low, high = by_id(reg, "var-600w"), by_id(reg, "var-1200w")
        offer = variable_offer(reg, by_id(reg, "var-2900w"))
        self.assertEqual(
            offer,
            {
                "appliance": KEY,
                "label": "Heat pump",
                "range_w": [round(low["power_w"] * 0.5), round(high["power_w"] * 1.5)],
            },
        )
        # too far to be a level of it; a named one; another kind
        self.assertIsNone(variable_offer(reg, by_id(reg, "var-7200w")))
        self.assertIsNone(variable_offer(reg, low))
        self.assertIsNone(variable_offer(reg, {"id": "x", "kind": "steady", "band": "long", "power_w": 1000}))

        # the review: the appliance must be a declared one
        now = sums[max(sums)]["end"]
        lenient = Criteria(min_uses=2, min_days=2)
        listed = offer_parts(listing(reg, now, lenient, [KEY]), reg, [{"key": KEY, "name": "Heat pump"}])
        parts = {s["id"]: s.get("part_of") for s in listed["signatures"]}
        part = {"key": KEY, "name": "Heat pump", "via": "variable", "range_w": offer["range_w"]}
        self.assertEqual(parts, {"var-2900w": part, "var-7200w": None})
        gone = offer_parts(listing(reg, now, lenient, []), reg, [])
        self.assertTrue(all("part_of" not in s for s in gone["signatures"]))
        # an ignored one is not offered
        by_id(reg, "var-2900w")["review"] = {"state": "ignored", "at": now}
        listed = offer_parts(listing(reg, now, lenient, [KEY]), reg, [{"key": KEY, "name": "Heat pump"}])
        self.assertTrue(all("part_of" not in s for s in listed["signatures"]))

        # merged into the appliance: its range grows, and 2 kW is a use of it
        by_id(reg, "var-2900w").pop("review")
        by_id(reg, "var-2900w").update(HEAT_PUMP)
        d = D0 + dt.timedelta(days=6)
        reg = night(sums, d, reg, [block(d, 2, 2100), block(d, 6, 4000)])
        ids = ["var-600w", "var-1200w", "var-2900w", "var-7200w"]
        self.assertEqual([s["id"] for s in variable(reg)], ids)
        self.assertEqual(by_id(reg, "var-2900w")["count"], 5)

    def test_report_ids_follow_the_range(self):
        reg = {
            "variable_tol": 0.5,
            "signatures": [
                sig("var-500w", 500, **HEAT_PUMP),
                sig("var-2000w", 2000, **HEAT_PUMP),
                sig("var-5000w", 5000),
            ],
        }
        d = D0
        report = summary(d, [block(d, 1, 900), block(d, 4, 1300), block(d, 8, 3100), block(d, 12, 9000)])
        annotate_report(report, reg)
        self.assertEqual(
            [a["registry_id"] for a in report["activations"]], ["var-500w", "var-2000w", "var-5000w", None]
        )
        # not named: by the centres, 900 W is of none
        for s in reg["signatures"]:
            s.pop("label", None), s.pop("appliance", None)
        self.assertIsNone(Matcher(reg).match(block(d, 1, 900)))

    THREE = [[450, 460, 1000, 1010, 2100, 2110]] * 3

    def test_a_signature_not_named_inside_the_range_joins_the_appliance(self):
        """Three signatures, the user names the lowest and the highest for
        one appliance: the blocks of the middle one are the appliance's from
        then on, and what is left of it without a use is not kept to be
        asked about."""
        reg, sums = nights(self.THREE)
        low, mid, high = (s["id"] for s in variable(reg))
        by_id(reg, low).update(HEAT_PUMP)
        by_id(reg, high).update(HEAT_PUMP)
        d = D0 + dt.timedelta(days=3)
        reg = night(sums, d, reg, [block(d, 2, 700), block(d, 6, 1700)])
        self.assertEqual([s["id"] for s in variable(reg)], [low, high])
        self.assertEqual((by_id(reg, low)["count"], by_id(reg, high)["count"]), (13, 7))
        self.assertEqual(len(by_id(reg, low)["occurrences"]), 13)

    def test_an_ignored_signature_inside_the_range_stays(self):
        reg, sums = nights(self.THREE)
        low, mid, high = (s["id"] for s in variable(reg))
        by_id(reg, mid)["review"] = {"state": "ignored", "at": 0}
        by_id(reg, low).update(HEAT_PUMP)
        by_id(reg, high).update(HEAT_PUMP)
        d = D0 + dt.timedelta(days=3)
        # 900 W is in the appliance's range and nearer to the ignored signature
        reg = night(sums, d, reg, [block(d, 2, 700), block(d, 6, 900)])
        self.assertEqual([s["id"] for s in variable(reg)], [low, mid, high])
        self.assertEqual([by_id(reg, x)["count"] for x in (low, mid, high)], [7, 7, 6])
        self.assertEqual(by_id(reg, mid)["review"]["state"], "ignored")
        self.assertIsNone(by_id(reg, mid).get("label"))

    def test_no_longer_named_no_longer_a_range(self):
        reg, sums = nights(self.DAYS, name_all)
        for s in variable(reg):
            s["label"] = s["appliance"] = None  # the appliance was deleted
        d = D0 + dt.timedelta(days=3)
        reg = night(sums, d, reg, [block(d, 2, 600), block(d, 6, 1200)])
        self.assertFalse(variable_ranges(reg))
        self.assertTrue(all("seen_w" not in s for s in variable(reg)))


class ApiTest(unittest.TestCase):
    """``GET /api/review`` offers the new signature to the named appliance."""

    def test_review_offers_the_appliance(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ReportStore(tmp)
            analyzer = StoreAnalyzer(store, D0 + dt.timedelta(days=8))

            def call(method, target, body=None):
                return route(analyzer, store, method, target, json.dumps(body).encode() if body else b"")

            for i in range(4):
                d = D0 + dt.timedelta(days=i)
                store.save(d.isoformat(), summary(d, [block(d, 2, 800), block(d, 6, 820)], curve_rows=10))
            analyzer.maintain()
            self.assertEqual([s["id"] for s in call("GET", "/api/review")[1]["signatures"]], ["var-800w"])
            self.assertNotIn("part_of", call("GET", "/api/review")[1]["signatures"][0])
            appliance = {
                "key": KEY,
                "name": "Heat pump",
                "sources": [{"type": "signature", "id": "var-800w"}],
            }
            self.assertEqual(call("PUT", "/api/appliances", {"appliances": [appliance]})[0], 200)
            for i in range(4, 8):
                d = D0 + dt.timedelta(days=i)
                acts = [block(d, 2, 800), block(d, 6, 1900), block(d, 10, 1900)]
                store.save(d.isoformat(), summary(d, acts, curve_rows=10))
            analyzer.maintain()
            listed = call("GET", "/api/review")[1]["signatures"]
            self.assertEqual([s["id"] for s in listed], ["var-1900w"])
            self.assertEqual(
                listed[0]["part_of"],
                {"key": KEY, "name": "Heat pump", "via": "variable", "range_w": [400, 1200]},
            )


if __name__ == "__main__":
    unittest.main()
