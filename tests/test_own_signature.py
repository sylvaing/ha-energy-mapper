"""Tests of the signature of a measured device being its own (#207): a
registry signature near its power that other appliances made is not handed
to it. The self-test looks for the signature its own runs make and counts
the uses that are there without the device apart; a taught appliance is not
linked to a signature that is mostly other appliances'. Synthetic data
only."""

from __future__ import annotations

import copy
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import selftest  # noqa: E402
from nilm_core.groundtruth import Interval, Learned, evaluate, merge_evaluations  # noqa: E402
from teaching import (  # noqa: E402
    SHARED,
    UNPROVEN,
    TeachingError,
    apply,
    day_truth,
    judge,
    neighbours,
    own_signature,
    status,
)

DAY0 = 1_800_000_000.0
DAY = 86400.0
PLUG = "sensor.toaster_power"
KEY = "appliance:toaster"
TOASTER = {"key": KEY, "name": "Toaster", "sources": [], "teacher": {"entity_id": PLUG, "since": DAY0}}


def sig(sid, power, band="short", **extra):
    """A registry signature other uses made."""
    return {"id": sid, "kind": "steady", "band": band, "power_w": power, "count": 12, **extra}


def use(start, power, length=120.0):
    return {"start": start, "end": start + length, "power_w": power}


def plug(runs, start, end):
    """Readings of a plug: ``runs`` are ``(start, length, power)``."""
    points = [(start, 0.0)]
    for t, length, power in runs:
        points += [(t, float(power)), (t + length, 0.0)]
    points.append((end - 1, 0.0))
    return sorted(points)


# the neighbours of the house: short uses of about 710 W, every day
NEIGHBOURS = [use(DAY0 + h * 3600, w) for h, w in ((7, 705), (9, 722), (13, 698), (19, 730))]
REGISTRY = {"power_tol": 0.12, "signatures": [sig("short-700w", 716), sig("short-2000w", 2000)]}


class EvaluateOthersTests(unittest.TestCase):
    def test_uses_there_without_the_device_are_counted_apart(self):
        truth = [Interval(100, 220, 0.02)]
        found = [Interval(100, 220, 0.02), Interval(1000, 1100, 0.02), Interval(5000, 5100, 0.03)]
        others = [Interval(1000, 1100, 0.02)]
        got = evaluate(truth, found, None, 0.5, others)
        self.assertEqual((got["detections"], got["correct"], got["false"], got["others"]), (2, 1, 1, 1))
        self.assertEqual(got["precision"], 0.5)
        self.assertAlmostEqual(got["detected_kwh"], 0.05)
        self.assertAlmostEqual(got["others_kwh"], 0.02)
        # without them: every use of that signature is a detection, as before
        plain = evaluate(truth, found)
        self.assertEqual((plain["detections"], plain["false"]), (3, 2))
        self.assertNotIn("others", plain)

    def test_a_true_use_is_never_another_appliance(self):
        truth = [Interval(100, 220)]
        got = evaluate(truth, [Interval(100, 220)], None, 0.5, [Interval(90, 230)])
        self.assertEqual((got["found"], got["correct"], got["others"]), (1, 1, 0))

    def test_merge(self):
        a = evaluate(
            [Interval(0, 100)], [Interval(0, 100), Interval(500, 600)], None, 0.5, [Interval(500, 600)]
        )
        b = evaluate([Interval(0, 100)], [Interval(0, 100)])
        merged = merge_evaluations([a, b])
        self.assertEqual((merged["uses"], merged["detections"], merged["others"]), (2, 2, 1))
        self.assertNotIn("others", merge_evaluations([b, b]))


class OwnSignatureTests(unittest.TestCase):
    def test_neighbours_are_the_signatures_it_would_merge_with(self):
        learned = Learned("steady", "short", 676, 120, 3, 3)
        registry = {
            "signatures": [
                sig("short-700w", 716),
                sig("short-2000w", 2000),
                sig("medium-700w", 700, band="medium"),  # another group
                sig("short-650w", 650, appliance=KEY),  # its own
            ]
        }
        self.assertEqual([s["id"] for s in neighbours(registry, learned, KEY)], ["short-700w"])
        self.assertEqual([s["id"] for s in neighbours(registry, learned, None)], ["short-650w", "short-700w"])
        self.assertEqual(neighbours(registry, Learned("multiphase", "cycle", 700, 5000, 3, 3)), [])

    def test_built_from_its_own_runs_in_a_copy(self):
        learned = Learned("steady", "short", 676, 120, 3, 3)
        before = copy.deepcopy(REGISTRY)
        own, reg, near = own_signature(REGISTRY, learned, {"key": KEY, "name": "Toaster"}, PLUG, DAY0)
        self.assertEqual(REGISTRY, before)
        self.assertEqual((own["power_w"], own["appliance"]), (676, KEY))
        self.assertEqual([s["id"] for s in near], ["short-700w"])
        # it stands for its neighbours: a use of that power is matched to it
        self.assertEqual({s["id"] for s in reg["signatures"]}, {own["id"], "short-2000w"})


class HideAndFindTests(unittest.TestCase):
    def hide(self, real=True, registry=REGISTRY, appliance=None):
        start, end = DAY0, DAY0 + DAY
        runs = [(DAY0 + 11 * 3600, 120.0, 676.0)]
        hidden = {"activations": [*NEIGHBOURS, use(DAY0 + 11 * 3600, 690)], "cycles": []}
        return selftest.hide_and_find(
            "2027-01-01",
            PLUG,
            "Toaster",
            plug(runs, start - 3600, end),
            start,
            end,
            lambda: hidden,
            registry,
            [],
            end,
            appliance,
            real={"activations": list(NEIGHBOURS), "cycles": []} if real else None,
        )

    def test_the_neighbours_cluster_is_not_the_device_s(self):
        before = copy.deepcopy(REGISTRY)
        t = self.hide()
        self.assertEqual(REGISTRY, before)
        self.assertEqual(t["status"], selftest.TESTED)
        s = t["signature"]
        # looked for as the signature its own runs make, not as short-700w
        self.assertFalse(s["in_registry"])
        self.assertEqual(s["power_w"], 676)
        self.assertEqual([n["id"] for n in s["neighbours"]], ["short-700w"])
        ev = t["evaluation"]
        self.assertEqual((ev["uses"], ev["found"], ev["detections"], ev["correct"]), (1, 1, 1, 1))
        self.assertEqual(ev["precision"], 1.0)
        # the four other uses of that power are there without the device
        self.assertEqual(ev["others"], 4)
        self.assertAlmostEqual(ev["energy_ratio"], 690 / 676, delta=0.02)

    def test_without_the_real_day_they_are_detections(self):
        ev = self.hide(real=False)["evaluation"]
        self.assertEqual((ev["detections"], ev["correct"]), (5, 1))
        self.assertNotIn("others", ev)

    def test_a_signature_of_its_appliance_is_its_own(self):
        registry = copy.deepcopy(REGISTRY)
        registry["signatures"][0].update(label="Toaster", appliance=KEY)
        t = self.hide(registry=registry, appliance=KEY)
        s = t["signature"]
        self.assertEqual((s["id"], s["in_registry"], s["label"]), ("short-700w", True, "Toaster"))
        self.assertNotIn("neighbours", s)
        # what is there without the device is still told apart
        self.assertEqual((t["evaluation"]["detections"], t["evaluation"]["others"]), (1, 4))

    def test_summary_tells_the_share_that_is_its_own(self):
        tests = [self.hide() for _ in range(5)]
        for i, t in enumerate(tests):
            t["day"] = f"2027-01-0{i + 1}"
        s = selftest.device_summary(tests)
        self.assertEqual((s["state"], s["rate"], s["precision"]), ("ok", 1.0, 1.0))
        self.assertEqual(s["others"], 20)
        self.assertEqual(s["own_share"], 0.2)  # 5 of the 25 uses of that power
        self.assertEqual([n["id"] for n in s["signature"]["neighbours"]], ["short-700w"])
        # a device alone at its power: nothing to tell
        alone = selftest.device_summary(
            [{**t, "evaluation": {**t["evaluation"], "others": 0}} for t in tests]
        )
        self.assertEqual((alone["others"], alone["own_share"]), (0, None))


def taught_days(days, mine, registry_activations=NEIGHBOURS):
    """Summaries of ``days`` learning days: the toaster's runs (``mine(i)``:
    the hours it ran at, read at 690 W by the curve, or ``None`` when the
    curve missed them) among the neighbours' uses."""
    out = {}
    for i in range(days):
        d0 = DAY0 + i * DAY
        hours, seen = mine(i)
        runs = [(d0 + h * 3600, 120.0, 676.0) for h in hours]
        acts = [{**a, "start": a["start"] + i * DAY, "end": a["end"] + i * DAY} for a in registry_activations]
        if seen:
            acts += [use(t, 690) for t, _, _ in runs]
        truth = day_truth(KEY, PLUG, plug(runs, d0 - 3600, d0 + DAY), d0, d0 + DAY)
        out[f"2027-01-{i + 1:02d}"] = {
            "start": d0,
            "activations": acts,
            "cycles": [],
            "ground_truth": [truth],
        }
    return out


class TeachingTests(unittest.TestCase):
    def test_judge(self):
        cluster = sig("short-700w", 716)
        self.assertEqual(judge(cluster, KEY, {"found": 4, "correct": 4, "false": 19}), SHARED)
        self.assertEqual(judge(cluster, KEY, {"found": 0, "correct": 0, "false": 1}), UNPROVEN)
        self.assertEqual(judge(cluster, KEY, None), UNPROVEN)
        self.assertIsNone(judge(cluster, KEY, {"found": 4, "correct": 4, "false": 1}))
        self.assertIsNone(judge(cluster, KEY, {"found": 1, "correct": 1, "false": 0}))
        # the user's decision, its own already, an expected one nobody used, a template
        self.assertIsNone(judge(cluster, KEY, {"found": 0, "false": 9}, linked=True))
        self.assertIsNone(judge({**cluster, "appliance": KEY}, KEY, {"found": 0, "false": 9}))
        self.assertIsNone(judge({**cluster, "count": 0}, KEY, {"found": 0, "false": 9}))
        self.assertIsNone(judge({**cluster, "kind": "multiphase"}, KEY, {"found": 0, "false": 9}))

    def test_a_cluster_of_other_appliances_is_not_linked(self):
        summaries = taught_days(4, lambda i: ([11], True))
        registry = copy.deepcopy(REGISTRY)
        got = status(TOASTER, summaries, registry, DAY0)
        self.assertEqual((got["evaluation"]["correct"], got["evaluation"]["false"]), (4, 16))
        self.assertEqual(got["blocked"], {"reason": SHARED, "id": "short-700w"})
        with self.assertRaises(TeachingError) as cm:
            apply(TOASTER, summaries, registry, DAY0)
        self.assertEqual((cm.exception.code, cm.exception.signature_id), ("shared", "short-700w"))
        # the neighbours' signature is left as it was: unnamed, for the review
        self.assertEqual(registry, REGISTRY)
        # the benchmark may still force it
        linked, created, _ = apply(TOASTER, summaries, registry, DAY0, force=True)
        self.assertEqual((linked["id"], created), ("short-700w", False))

    def test_none_of_its_uses_found_with_it(self):
        summaries = taught_days(2, lambda i: ([11] if i else [], False), registry_activations=[])
        registry = copy.deepcopy(REGISTRY)
        got = status(TOASTER, summaries, registry, DAY0)
        self.assertEqual(got["blocked"], {"reason": UNPROVEN, "id": "short-700w"})
        with self.assertRaises(TeachingError) as cm:
            apply(TOASTER, summaries, registry, DAY0)
        self.assertEqual(cm.exception.code, "not_validated")

    def test_its_own_cluster_is_linked(self):
        summaries = taught_days(4, lambda i: ([8, 11, 17], True), registry_activations=NEIGHBOURS[:1])
        registry = copy.deepcopy(REGISTRY)
        got = status(TOASTER, summaries, registry, DAY0)
        self.assertEqual((got["evaluation"]["correct"], got["evaluation"]["false"]), (12, 4))
        self.assertIsNone(got["blocked"])
        linked, created, _ = apply(TOASTER, summaries, registry, DAY0)
        self.assertEqual((linked["id"], created), ("short-700w", False))

    def test_no_signature_of_that_power_yet(self):
        summaries = taught_days(2, lambda i: ([11], True), registry_activations=[])
        registry = {"power_tol": 0.12, "signatures": [sig("short-2000w", 2000)]}
        got = status(TOASTER, summaries, registry, DAY0)
        self.assertIsNone(got["blocked"])
        self.assertFalse(got["signature"]["in_registry"])
        created = apply(TOASTER, summaries, registry, DAY0)[1]
        self.assertTrue(created)


if __name__ == "__main__":
    unittest.main()
