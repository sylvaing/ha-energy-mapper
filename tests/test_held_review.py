"""Tests of the review of the candidate of a held expected signature
(#212): the cluster of the power a taught appliance learned, not shown to
be its own (#210), says so in ``GET /api/review`` with the reason.
Synthetic data only."""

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
from nilm_core.groundtruth import SHARED, UNPROVEN  # noqa: E402
from review import Criteria, listing, mark_held  # noqa: E402
from storage import ReportStore  # noqa: E402
from test_appliances import StoreAnalyzer  # noqa: E402
from test_held_signature import KEY, by_id, day, day_name, finished, nightly  # noqa: E402

TOASTER = [{"key": KEY, "name": "Toaster"}]
MATURE = {"count": 8, "days_seen": 4}


def held(sid: str, candidate: dict | None, **extra) -> dict:
    out = {
        "id": sid,
        "kind": "steady",
        "band": "short",
        "power_w": 690,
        "label": "Toaster",
        "appliance": KEY,
        "expected": True,
        "count": 0,
        "held": {"since": 0.0, **({"candidate": candidate} if candidate else {})},
    }
    return {**out, **extra}


def cluster(sid: str, **extra) -> dict:
    return {"id": sid, "kind": "steady", "band": "short", "power_w": 710, **MATURE, **extra}


def marks(reg: dict, appliances=TOASTER) -> dict:
    out = listing(reg, 0.0, Criteria(), [a["key"] for a in appliances])
    mark_held(out, reg, appliances)
    return {s["id"]: s.get("held_by") for s in out["signatures"]}


class MarkHeldTest(unittest.TestCase):
    def test_the_candidate_says_so(self):
        cand = {"id": "short-700w-2", "reason": SHARED, "uses": 10, "correct": 2, "false": 8, "found": 2}
        reg = {
            "signatures": [
                held("short-690w", cand),
                cluster("short-700w-2"),
                cluster("short-1200w", power_w=1200),
            ]
        }
        got = marks(reg)
        self.assertEqual(
            got["short-700w-2"],
            {
                "key": KEY,
                "name": "Toaster",
                "reason": SHARED,
                "uses": 10,
                "correct": 2,
                "false": 8,
                "found": 2,
            },
        )
        self.assertIsNone(got["short-1200w"])
        # the held signature is named: not listed
        self.assertNotIn("short-690w", got)

    def test_name_from_the_label_when_not_declared(self):
        cand = {"id": "short-700w-2", "reason": UNPROVEN, "uses": 0, "correct": 0, "false": 0, "found": 0}
        reg = {"signatures": [held("short-690w", cand, label="Old toaster"), cluster("short-700w-2")]}
        self.assertEqual(marks(reg, [])["short-700w-2"]["name"], "Old toaster")

    def test_not_marked(self):
        cand = {"id": "short-700w-2", "reason": UNPROVEN, "uses": 0, "correct": 0, "false": 0, "found": 0}
        # no candidate yet; bound (no longer held); ignored by the user
        for reg in (
            {"signatures": [held("short-690w", None), cluster("short-700w-2")]},
            {"signatures": [{**held("short-690w", cand), "expected": False}, cluster("short-700w-2")]},
        ):
            self.assertIsNone(marks(reg)["short-700w-2"])
        ignored = cluster("short-700w-2", review={"state": "ignored", "at": 0.0})
        self.assertIsNone(marks({"signatures": [held("short-690w", cand), ignored]})["short-700w-2"])


class NightlyTest(unittest.TestCase):
    """From the registry update of #210 to the review."""

    def test_the_neighbours_cluster_is_marked_unproven(self):
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        for i in range(2, 6):
            summaries[day_name(i)] = day(i, taught=False)
        registry = nightly(summaries, registry)
        cid = by_id(registry, sig["id"])["held"]["candidate"]["id"]
        got = marks(registry)
        self.assertEqual(got[cid]["reason"], UNPROVEN)
        self.assertEqual((got[cid]["uses"], got[cid]["found"]), (0, 0))

    def test_review_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ReportStore(tmp)
            analyzer = StoreAnalyzer(store, dt.date(2027, 1, 8))
            cand = {"id": "short-700w-2", "reason": SHARED, "uses": 10, "correct": 2, "false": 8, "found": 2}
            store.save_registry(
                {"version": 1, "signatures": [held("short-690w", cand), cluster("short-700w-2")]}
            )
            status, body = route(analyzer, store, "GET", "/api/review", b"")
            self.assertEqual(status, 200)
            (listed,) = body["signatures"]
            self.assertEqual(listed["id"], "short-700w-2")
            self.assertEqual(listed["held_by"]["reason"], SHARED)
            self.assertEqual((listed["held_by"]["false"], listed["held_by"]["correct"]), (8, 2))
            json.dumps(body)


if __name__ == "__main__":
    unittest.main()
