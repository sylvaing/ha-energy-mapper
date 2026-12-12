"""Tests of the expected signature of a taught appliance being held (#210):
with no registry signature near its power, *Finish* creates an expected
signature; the first cluster that forms at that power later is not handed
to it. A cluster takes it only when its uses are shown to be the
appliance's, against the runs the stored days know (the plug's or the
state's of the learning days, then those of an operation state still
followed); otherwise it stays a signature of its own, unnamed, for the
review. Synthetic data only."""

from __future__ import annotations

import copy
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from appliances import apply_to_registry  # noqa: E402
from nilm_core.groundtruth import SHARED, UNPROVEN, own_verdict  # noqa: E402
from nilm_core.registry import Matcher, expected_signature, is_held, known_runs, update  # noqa: E402
from teaching import apply, day_truth, status  # noqa: E402

DAY0 = 1_800_000_000.0
DAY = 86400.0
PLUG = "sensor.toaster_power"
STATE = "sensor.dryer_operation_state"
KEY = "appliance:toaster"
TOASTER = {"key": KEY, "name": "Toaster", "sources": [], "teacher": {"entity_id": PLUG, "since": DAY0}}
# the neighbours of the house: short uses of about 710 W, at these hours
NEIGHBOURS = ((7, 705), (9, 722), (13, 698), (19, 730))


def day_name(i: int) -> str:
    return f"2027-01-{i + 1:02d}"


def use(start, power, length=120.0):
    return {"start": start, "end": start + length, "power_w": power}


def plug(runs, start, end):
    points = [(start, 0.0)]
    for t, length, power in runs:
        points += [(t, float(power)), (t + length, 0.0)]
    points.append((end - 1, 0.0))
    return sorted(points)


def day(i, toaster=(), seen=True, neighbours=NEIGHBOURS, taught=True, known_loads=()):
    """The summary of day ``i``: the toaster ran at the hours ``toaster``
    (read at 690 W by the curve when ``seen``), among the ``neighbours``'
    uses; ``taught``: its plug reported that day."""
    d0 = DAY0 + i * DAY
    runs = [(d0 + h * 3600, 120.0, 676.0) for h in toaster]
    acts = [use(d0 + h * 3600, w) for h, w in neighbours]
    if seen:
        acts += [use(t, 690) for t, _, _ in runs]
    out = {
        "start": d0,
        "end": d0 + DAY,
        "activations": sorted(acts, key=lambda a: a["start"]),
        "cycles": [],
        "known_loads": list(known_loads),
    }
    if taught:
        out["ground_truth"] = [day_truth(KEY, PLUG, plug(runs, d0 - 3600, d0 + DAY), d0, d0 + DAY)]
    return out


def nightly(summaries, previous):
    """The registry update of the night after the last stored day."""
    return update(previous, summaries, DAY0 + len(summaries) * DAY, None, lambda ts: int(ts // 3600) % 24)


def by_id(registry, sid):
    return next((s for s in registry["signatures"] if s["id"] == sid), None)


def finished(summaries):
    """The registry after *Finish* with no signature near the toaster's
    power: ``(registry, the expected signature)``."""
    registry = {"version": 1, "power_tol": 0.12, "signatures": []}
    sig, created, _ = apply(TOASTER, summaries, registry, DAY0 + len(summaries) * DAY)
    assert created
    return registry, sig


class FinishTests(unittest.TestCase):
    def test_the_expected_signature_is_held(self):
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        self.assertTrue(sig["expected"])
        self.assertTrue(is_held(sig))
        self.assertEqual(sig["taught"]["entity_id"], PLUG)
        self.assertEqual(sig["appliance"], KEY)
        self.assertIs(by_id(registry, sig["id"]), sig)
        # the benchmark's forced Finish keeps the first cluster of that power
        forced = apply(TOASTER, summaries, {"signatures": []}, DAY0, force=True)[0]
        self.assertFalse(is_held(forced))

    def test_no_use_is_matched_to_a_held_signature(self):
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        self.assertIsNone(Matcher(registry).match(use(DAY0, 700)))
        # one the user declared by hand is matched from its first use, as before
        registry["signatures"].append(expected_signature(registry, "steady", "short", 2000, "Kettle", DAY0))
        self.assertEqual(Matcher(registry).match(use(DAY0, 2010)), "short-2000w")
        # the learning status still measures what the signature would find
        seen = {day_name(i): day(i, [11], neighbours=()) for i in range(2)}
        got = status(TOASTER, seen, {"power_tol": 0.12, "signatures": []}, DAY0)
        self.assertEqual((got["evaluation"]["found"], got["signature"]["in_registry"]), (2, False))


class PlugTests(unittest.TestCase):
    """Taught with a plug, then the plug is gone."""

    def test_the_neighbours_cluster_does_not_take_it(self):
        # the curve never showed the toaster; the neighbours come later
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        for i in range(2, 6):
            summaries[day_name(i)] = day(i, taught=False)
        registry = nightly(summaries, registry)
        held = by_id(registry, sig["id"])
        self.assertTrue(is_held(held))
        self.assertEqual((held["count"], held["label"], held["appliance"]), (0, "Toaster", KEY))
        (cluster,) = [s for s in registry["signatures"] if s["id"] != sig["id"]]
        self.assertEqual((cluster["count"], cluster["label"], cluster.get("appliance")), (16, None, None))
        self.assertNotIn("expected", cluster)
        # none of its uses is at a time the plug reported: nothing shows it
        self.assertEqual(
            held["held"]["candidate"],
            {"id": cluster["id"], "reason": UNPROVEN, "uses": 0, "correct": 0, "false": 0, "found": 0},
        )
        self.assertEqual(held["held"]["since"], sig["held"]["since"])
        # its uses are the cluster's in the day reports, not the appliance's
        self.assertEqual(Matcher(registry).match(use(DAY0, 705)), cluster["id"])
        # and it stays so, night after night, with the same ids
        summaries[day_name(6)] = day(6, taught=False)
        again = nightly(summaries, registry)
        self.assertEqual(by_id(again, cluster["id"])["count"], 20)
        self.assertTrue(is_held(by_id(again, sig["id"])))
        self.assertEqual(len(again["signatures"]), 2)

    def test_a_cluster_mostly_the_neighbours_is_shared(self):
        # the learning days are in the cluster: the plug tells its uses from the others'
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        summaries = {day_name(i): day(i, [11]) for i in range(2)}
        registry = nightly(summaries, registry)
        held = by_id(registry, sig["id"])
        self.assertTrue(is_held(held))
        cand = held["held"]["candidate"]
        self.assertEqual((cand["reason"], cand["correct"], cand["false"], cand["found"]), (SHARED, 2, 8, 2))
        self.assertIsNone(by_id(registry, cand["id"])["label"])

    def test_its_own_cluster_takes_it(self):
        # Finish before the registry saw the learning days: the cluster that
        # forms is made of the plug's runs
        summaries = {day_name(i): day(i, [8, 11, 17], neighbours=NEIGHBOURS[:1]) for i in range(3)}
        registry, sig = finished(summaries)
        registry = nightly(summaries, registry)
        (own,) = registry["signatures"]
        self.assertEqual((own["id"], own["label"], own["count"]), (sig["id"], "Toaster", 12))
        self.assertNotIn("expected", own)
        self.assertNotIn("held", own)
        self.assertEqual(Matcher(registry).match(use(DAY0, 690)), sig["id"])
        # bound: the later uses of that power are its own, as for any signature
        summaries[day_name(3)] = day(3, taught=False)
        self.assertEqual(by_id(nightly(summaries, registry), sig["id"])["count"], 16)

    def test_a_cluster_shown_later_replaces_the_unnamed_one(self):
        # first the neighbours' cluster, unnamed; then days the plug reported
        # come into it (analysed late) and its runs are most of it
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        summaries[day_name(2)] = day(2, taught=False, neighbours=NEIGHBOURS[:2])
        registry = nightly(summaries, registry)
        self.assertTrue(is_held(by_id(registry, sig["id"])))
        for i in range(2):
            summaries[day_name(i)] = day(i, [8, 11, 17], neighbours=())
        registry = nightly(summaries, registry)
        (own,) = registry["signatures"]
        self.assertEqual((own["id"], own["label"], own["count"]), (sig["id"], "Toaster", 8))


class StateTests(unittest.TestCase):
    """An appliance followed by its operation state: its runs stay known."""

    def held(self):
        sig = expected_signature(None, "steady", "short", 700, "Dryer", DAY0)
        sig.update(appliance="appliance:dryer", taught={"entity_id": STATE, "at": DAY0}, held={"since": DAY0})
        return {"version": 1, "power_tol": 0.12, "signatures": [sig]}

    def load(self, i, hours):
        d0 = DAY0 + i * DAY
        return {
            "entity_id": STATE,
            "mode": "run",
            "runs": len(hours),
            "intervals": [[d0 + h * 3600 - 600, d0 + h * 3600 + 3000] for h in hours],
        }

    def test_known_runs(self):
        summaries = {day_name(0): day(0, taught=False, known_loads=[self.load(0, [9, 13])])}
        runs, covered = known_runs(summaries, "appliance:dryer", STATE)
        self.assertEqual([(r.start - DAY0, r.end - DAY0) for r in runs], [(31800, 35400), (46200, 49800)])
        self.assertEqual(covered, [(DAY0, DAY0 + DAY)])
        # a learning day: the teacher's runs, over what it reported
        summaries = {day_name(0): day(0, [11], known_loads=[self.load(0, [9])])}
        runs, covered = known_runs(summaries, KEY, STATE)
        self.assertEqual([r.start - DAY0 for r in runs], [11 * 3600])
        self.assertEqual(covered, [(DAY0, DAY0 + DAY)])
        # another appliance, an entity that is not followed, a day without intervals
        self.assertEqual(known_runs(summaries, "appliance:other", "sensor.other"), ([], []))
        old = {
            day_name(0): day(0, taught=False, known_loads=[{"entity_id": STATE, "mode": "run", "runs": 1}])
        }
        self.assertEqual(known_runs(old, "appliance:dryer", STATE), ([], []))

    def test_uses_outside_its_runs_are_not_its_own(self):
        # it ran at 15:00; the uses of 700 W are at other hours
        summaries = {day_name(i): day(i, taught=False, known_loads=[self.load(i, [15])]) for i in range(2)}
        registry = nightly(summaries, self.held())
        held = by_id(registry, "short-700w")
        self.assertTrue(is_held(held))
        cand = held["held"]["candidate"]
        self.assertEqual((cand["reason"], cand["correct"], cand["false"]), (SHARED, 0, 8))
        self.assertIsNone(by_id(registry, cand["id"])["label"])

    def test_uses_inside_its_runs_are_its_own(self):
        summaries = {
            day_name(i): day(i, taught=False, known_loads=[self.load(i, [7, 9, 13, 19])]) for i in range(2)
        }
        registry = nightly(summaries, self.held())
        (own,) = registry["signatures"]
        self.assertEqual((own["id"], own["label"], own["count"]), ("short-700w", "Dryer", 8))
        self.assertFalse(is_held(own))

    def test_days_without_its_runs_say_nothing(self):
        # reports of before the runs were stored: nothing shows the cluster is its own
        loads = [{"entity_id": STATE, "mode": "run", "runs": 1}]
        summaries = {day_name(i): day(i, taught=False, known_loads=loads) for i in range(2)}
        held = by_id(nightly(summaries, self.held()), "short-700w")
        self.assertEqual(
            (held["held"]["candidate"]["reason"], held["held"]["candidate"]["uses"]), (UNPROVEN, 0)
        )


class DeclaredTests(unittest.TestCase):
    def test_declared_by_hand_the_first_cluster_takes_it(self):
        # no run of the appliance is known: as before
        registry = {"version": 1, "power_tol": 0.12, "signatures": []}
        registry["signatures"].append(expected_signature(registry, "steady", "short", 700, "Iron", DAY0))
        summaries = {day_name(i): day(i, taught=False) for i in range(2)}
        (sig,) = nightly(summaries, registry)["signatures"]
        self.assertEqual((sig["id"], sig["label"], sig["count"]), ("short-700w", "Iron", 8))

    def test_recreated_from_the_appliance_s_sources_it_is_held_again(self):
        # a registry rebuilt from scratch: the declared signature comes back
        # as a plain expected one; the stored learning days still tell
        summaries = {day_name(i): day(i, [11]) for i in range(2)}
        source = {
            "type": "signature",
            "id": "short-700w",
            "kind": "steady",
            "band": "short",
            "power_w": 676.0,
        }
        appliance = {"key": KEY, "name": "Toaster", "sources": [source]}
        registry = {"version": 1, "power_tol": 0.12, "signatures": []}
        apply_to_registry(registry, [appliance], DAY0)
        self.assertFalse(is_held(by_id(registry, "short-700w")))
        registry = nightly(summaries, registry)
        held = by_id(registry, "short-700w")
        self.assertTrue(is_held(held))
        self.assertEqual((held["count"], held["held"]["candidate"]["reason"]), (0, SHARED))
        self.assertEqual(held["held"]["since"], DAY0 + 2 * DAY)

    def test_the_appliance_gone_the_held_signature_is_forgotten(self):
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, sig = finished(summaries)
        apply_to_registry(registry, [], DAY0)  # no appliance declares it any more
        summaries[day_name(2)] = day(2, taught=False)
        registry = nightly(summaries, registry)
        self.assertIsNone(by_id(registry, sig["id"]))
        self.assertEqual(len(registry["signatures"]), 1)

    def test_verdict(self):
        self.assertEqual(own_verdict({"found": 4, "correct": 4, "false": 19}), SHARED)
        self.assertEqual(own_verdict({"found": 0, "correct": 0, "false": 1}), UNPROVEN)
        self.assertEqual(own_verdict(None), UNPROVEN)
        self.assertIsNone(own_verdict({"found": 1, "correct": 1, "false": 1}))

    def test_update_does_not_modify_the_previous_registry(self):
        summaries = {day_name(i): day(i, [11], seen=False, neighbours=()) for i in range(2)}
        registry, _ = finished(summaries)
        summaries[day_name(2)] = day(2, taught=False)
        before = copy.deepcopy(registry)
        nightly(summaries, registry)
        self.assertEqual(registry, before)


if __name__ == "__main__":
    unittest.main()
