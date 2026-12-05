"""Candidates that hold more than a cycle (#161): a chain of heatings longer
than a cycle is cut instead of dropped, the registry finds the programmes
that recur inside the candidates that recur nowhere, and a single heating
seen only between the heatings of a programme makes no signature.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core.cycles import (  # noqa: E402
    HEAT,
    MOTOR,
    CycleConfig,
    Phase,
    Sample,
    adopt,
    between,
    cluster,
    find_cycles,
    skeleton,
    template_of,
)
from nilm_core.registry import cycle_templates, update  # noqa: E402
from synth import DAY0, Steady  # noqa: E402
from synth_cycles import HOUR, MIN  # noqa: E402
from test_cycles_skeleton import ECO, UTC_HOUR, act, eco_day, flat, heats, run, with_acts  # noqa: E402


def heat_phases(c) -> list[Phase]:
    return [p for p in c.phases if p.kind == HEAT]


def find(acts, pump=None):
    """Candidates of ``acts`` on a flat curve, with a low load of ``pump`` W
    from ``pump[0]`` to ``pump[1]`` minutes."""
    pts = with_acts(flat(DAY0), acts)
    if pump:
        a, b, w = pump
        pts = [(t, v + (w if DAY0 + a * MIN <= t < DAY0 + b * MIN else 0)) for t, v in pts]
    return find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR)


class TestLongChains(unittest.TestCase):
    def test_a_chain_never_spans_more_than_a_cycle(self):
        # two runs of a programme back to back: four heatings of one power
        # within bridge_s of each other, 4 h 35 from the first to the last.
        # They were one chain, too long for a cycle, and nothing was kept;
        # then cut at the heating that made it too long, inside the second
        # run (#161). Cut where the longer piece is the shortest, each run is
        # a candidate (#177).
        acts = [act(600, 13, 2050), act(693, 12, 2000), act(770, 13, 2050), act(863, 12, 2000)]
        found = find(acts, pump=(586, 890, 60.0))
        self.assertEqual([len([m for m in c.members if m.power_w > 1000]) for c in found], [2, 2])
        for c in found:
            h = heat_phases(c)
            self.assertAlmostEqual((h[1].offset_s - h[0].offset_s) / MIN, 93, delta=1)
        cfg = CycleConfig()
        for c in found:
            self.assertLessEqual(c.duration_s, cfg.max_cycle_s)
        # the two candidates follow each other
        self.assertLessEqual(found[0].end, found[1].start)

    def test_a_heater_cycling_for_hours_is_cut_in_pieces(self):
        # 10 minutes every 40, for 8 hours: pieces of at most 4 hours, none
        # with the few heatings of a programme
        acts = [act(480 + 40 * k, 10, 2000) for k in range(12)]
        found = find(acts, pump=(470, 960, 60.0))
        self.assertGreaterEqual(len(found), 2)
        cfg = CycleConfig()
        for c in found:
            self.assertLessEqual(c.duration_s, cfg.max_cycle_s)
        self.assertEqual(skeleton(found[0].phases), [])
        seen = sorted(id(m) for c in found for m in c.members)
        self.assertEqual(len(seen), len(set(seen)), "a heating is in one piece")

    def test_the_activity_before_the_first_heating_is_cut_when_there_is_no_room(self):
        # heatings 3 h 50 apart from first start to last end, a low load from
        # 20 minutes before: 4 h 10 in all. All the heatings are kept, the
        # start is cut.
        acts = [act(600, 15, 2000), act(700, 15, 2000), act(815, 15, 2000)]
        (c,) = find(acts, pump=(560, 830, 80.0))
        self.assertEqual(len(c.members), 3)
        self.assertEqual(c.end, acts[-1].end)
        self.assertEqual(c.duration_s, CycleConfig().max_cycle_s)
        self.assertEqual(len(heat_phases(c)), 3)

    def test_a_cycle_that_fits_is_unchanged(self):
        acts = [act(600, 13, 2050), act(693, 12, 2000)]
        (c,) = find(acts, pump=(586, 730, 60.0))
        self.assertEqual((c.start, c.end), (DAY0 + 586 * MIN, DAY0 + 730 * MIN))


class TestClosestPower(unittest.TestCase):
    def test_a_heating_joins_the_chain_closest_in_power(self):
        # a 1.74 kW use of an hour between a 2.09 kW heating and a 1.96 kW
        # one: the last is within the tolerance of both, and joined the use
        # (the latest to end); the cycle was cut in two
        acts = [act(600, 14, 2085), act(619, 66, 1735), act(694, 12, 1963)]
        found = find(acts, pump=(587, 730, 60.0))
        two = [c for c in found if len([m for m in c.members if m.power_w > 1000]) == 2]
        self.assertEqual(len(two), 1, found)
        self.assertEqual(sorted(m.power_w for m in two[0].members if m.power_w > 1000), [1963, 2085])
        h = heat_phases(two[0])
        self.assertEqual(len(h), 2)
        self.assertAlmostEqual((h[1].offset_s - h[0].offset_s) / MIN, 94, delta=1)

    def test_a_chain_too_long_is_cut_where_its_pieces_are_the_shortest(self):
        # five heatings of one power in 6 h 13: cut after the second (pieces
        # of 1 h 53 and 2 h 38) rather than after the third (3 h 48 and 1 h 33)
        acts = [
            act(600, 13, 2000),
            act(700, 13, 2000),
            act(815, 13, 2000),
            act(880, 13, 2000),
            act(960, 13, 2000),
        ]
        found = find(acts, pump=(590, 1000, 60.0))
        self.assertEqual([len(c.members) for c in found], [2, 3])


def sample(day: int, phases, start_min: float = 600.0, weight: float = 1.0) -> Sample:
    start = DAY0 + day * 24 * HOUR + start_min * MIN
    end = start + max(p.offset_s + p.duration_s for p in phases)
    return Sample(f"d{day}", start, end, sum(p.energy_kwh for p in phases), list(phases), weight)


def eco(shift: float = 0.0, power: float = 0.0):
    """The eco programme, its second heating ``shift`` minutes later."""
    return heats(
        (MOTOR, 0, 14, 40),
        (HEAT, 14, 13, 2050 + power),
        (MOTOR, 27, 80 + shift, 40),
        (HEAT, 107 + shift, 12, 2000 + power),
        (MOTOR, 119 + shift, 25, 40),
    )


# the programme with an unrelated heating of its own power between its heatings
THREE = heats(
    (MOTOR, 0, 14, 40), (HEAT, 14, 13, 2050), (MOTOR, 27, 18, 40), (HEAT, 45, 30, 2100),
    (MOTOR, 75, 32, 40), (HEAT, 107, 12, 2000), (MOTOR, 119, 25, 40),
)  # fmt: skip
# two runs back to back, then a last heating
TWICE = heats(
    (MOTOR, 0, 14, 40), (HEAT, 14, 13, 2050), (MOTOR, 27, 80, 40), (HEAT, 107, 12, 2000),
    (MOTOR, 119, 35, 40), (HEAT, 154, 13, 2050), (MOTOR, 167, 80, 40), (HEAT, 247, 12, 2000),
)  # fmt: skip


class TestAdopt(unittest.TestCase):
    def clusters(self, *extra, whole: int = 3):
        samples = [sample(i, eco(shift=i - 1, power=20 * i)) for i in range(whole)]
        samples += [sample(10 + i, p) for i, p in enumerate(extra)]
        return cluster(samples, 0.6)

    def test_a_third_heating_is_no_part_of_the_programme(self):
        clusters = self.clusters(THREE)
        self.assertEqual(sorted(len(c) for c in clusters), [1, 3], "a cluster of its own")
        (c,) = adopt(clusters, 0.6, 3)
        self.assertEqual(len(c), 4)
        (part,) = [s for s in c if s.part]
        self.assertEqual([round(p.offset_s / MIN) for p in heat_phases(part)], [14, 107])
        self.assertEqual([p.power_w for p in heat_phases(part)], [2050, 2000])
        self.assertEqual(part.start, DAY0 + 10 * 24 * HOUR + 600 * MIN)
        # its energy is that of its own phases: the other heating is not in it
        self.assertAlmostEqual(part.energy_kwh, sum(p.energy_kwh for p in ECO), delta=0.03)

    def test_the_template_is_learned_from_the_whole_cycles(self):
        clusters = self.clusters(THREE)
        before = template_of(max(clusters, key=len))
        (c,) = adopt(clusters, 0.6, 3)
        self.assertEqual(template_of(c), before)

    def test_two_runs_in_one_candidate(self):
        (c,) = adopt(self.clusters(TWICE), 0.6, 3)
        parts = sorted((s for s in c if s.part), key=lambda s: s.start)
        self.assertEqual(len(parts), 2)
        self.assertEqual(round((parts[1].start - parts[0].start) / MIN), 140)
        for p in parts:
            self.assertEqual(len(heat_phases(p)), 2)
        # a heating is of one run only
        self.assertLessEqual(parts[0].end, parts[1].start + 30 * MIN)

    def test_a_programme_seen_whole_twice_is_enough(self):
        clusters = self.clusters(THREE, whole=2)
        self.assertEqual(sorted(len(c) for c in adopt(clusters, 0.6, 3)), [3])
        # ... once is not: no cluster is made of parts
        clusters = self.clusters(THREE, THREE, whole=1)
        self.assertFalse(any(s.part for c in adopt(clusters, 0.6, 3) for s in c))

    def test_other_delays_or_powers_are_left_alone(self):
        late = heats((HEAT, 14, 13, 2050), (HEAT, 40, 30, 2100), (HEAT, 160, 12, 2000))
        strong = heats((HEAT, 14, 13, 2900), (HEAT, 45, 30, 2900), (HEAT, 107, 12, 2900))
        out = adopt(self.clusters(late, strong), 0.6, 3)
        self.assertFalse(any(s.part for c in out for s in c))
        self.assertEqual(sorted(len(c) for c in out), [1, 1, 3])

    def test_a_recurring_cluster_gives_nothing_away(self):
        # the programme with three heatings is one of its own when it recurs
        clusters = self.clusters(THREE, THREE, THREE)
        self.assertEqual(sorted(len(c) for c in clusters), [3, 3])
        out = adopt(clusters, 0.6, 3)
        self.assertEqual(sorted(len(c) for c in out), [3, 3])
        self.assertFalse(any(s.part for c in out for s in c))

    def test_no_skeleton_no_part(self):
        # a programme of one heating is not looked for inside others
        single = heats((MOTOR, 0, 10, 300), (HEAT, 10, 20, 2000), (MOTOR, 30, 40, 300))
        samples = [sample(i, single) for i in range(3)] + [sample(10, THREE)]
        out = adopt(cluster(samples, 0.6), 0.6, 3)
        self.assertFalse(any(s.part for c in out for s in c))


class TestBetween(unittest.TestCase):
    RAIL = heats((MOTOR, 0, 20, 60), (HEAT, 20, 30, 1500), (MOTOR, 50, 50, 60))

    def test_a_single_heating_between_the_heatings_of_another(self):
        host = sample(0, ECO, 600)
        self.assertTrue(between(sample(0, self.RAIL, 610), [host]))
        # after its last heating, before its first one, or on another day
        self.assertFalse(between(sample(0, self.RAIL, 720), [host]))
        self.assertFalse(between(sample(0, self.RAIL, 560), [host]))
        self.assertFalse(between(sample(1, self.RAIL, 610), [host]))
        # over one of its heatings
        self.assertFalse(between(sample(0, self.RAIL, 680), [host]))

    def test_only_a_single_heating(self):
        host = sample(0, eco(shift=60), 600)
        inner = heats((HEAT, 0, 10, 3000), (HEAT, 40, 10, 3000))
        self.assertFalse(between(sample(0, inner, 640), [host]))
        self.assertFalse(between(host, [host]))


def learn(made) -> tuple[dict, dict]:
    summaries = {}
    for i, (house, day0, _) in enumerate(made):
        report = run(house, day0)
        report.pop("curve")
        summaries[f"2027-02-{i + 1:02d}"] = report
    registry = update(None, summaries, made[-1][1] + 24 * HOUR, local_hour=UTC_HOUR)
    return registry, cycle_templates(registry, validated_only=False)


def kinds(template) -> list[bool]:
    return [1900 < p["power_w"] < 2500 for p in template if p["kind"] == HEAT]


class TestRegistry(unittest.TestCase):
    """The whole chain: the days analysed, then the registry."""

    def day(self, i: int, others=lambda h1, h2: ()):
        at = 8.0 + (i % 3) * 0.5  # in the morning: the evening's loads are another matter
        _, _, (cycle,) = eco_day(i, at=at)
        h1, h2 = (p for p in cycle.phases if p[0] == "heat")
        return eco_day(i, at=at, others=list(others(h1, h2)))

    def test_a_use_of_the_cycles_power_between_its_heatings(self):
        # two mornings of the programme alone, two with a 2.1 kW use of ten
        # minutes between its heatings: those candidates have three heatings
        def use(h1, h2):
            return [Steady(h1[2] + 25 * MIN, h1[2] + 35 * MIN, 2100.0)]

        made = [self.day(0), self.day(1), self.day(2, use), self.day(3, use)]
        registry, templates = learn(made)
        eco_ids = [tid for tid, t in templates.items() if kinds(t) == [True, True]]
        self.assertEqual(len(eco_ids), 1, templates)
        sig = next(s for s in registry["signatures"] if s["id"] == eco_ids[0])
        self.assertEqual(sig["count"], 4)
        self.assertEqual(sig["days_seen"], 4)
        # the delay between the heatings is the programme's
        h = [p for p in templates[eco_ids[0]] if p["kind"] == HEAT]
        self.assertAlmostEqual((h[1]["offset_s"] - h[0]["offset_s"]) / MIN, 93, delta=4)

    def test_two_days_alone_are_still_no_programme(self):
        _, templates = learn([self.day(0), self.day(1)])
        self.assertEqual(templates, {})

    def test_a_rail_between_the_heatings_every_day_is_no_appliance(self):
        # 1.5 kW for 30 minutes between the heatings, the pump visible: the
        # rail in the cycle's low activity is a candidate every day (#132),
        # and was a signature
        def rail(h1, h2):
            return [Steady(h1[2] + 20 * MIN, h1[2] + 50 * MIN, 1500.0), Steady(h1[1], h2[2], 60.0)]

        made = [self.day(i, rail) for i in range(6)]
        singles = 0
        for house, day0, _ in made:
            singles += sum(
                [p["kind"] for p in c["phases"]].count(HEAT) == 1 and c["start"] < day0 + 12 * HOUR
                for c in run(house, day0)["cycles"]
            )
        self.assertGreaterEqual(singles, 3, "the rail is a candidate")
        _, templates = learn(made)
        mornings = {
            tid: t for tid, t in templates.items() if any(p["power_w"] < 1800 for p in t if p["kind"] == HEAT)
        }
        self.assertEqual(mornings, {}, "no signature of the rail")
        self.assertEqual(sum(kinds(t) == [True, True] for t in templates.values()), 1)

    def test_a_single_heating_that_also_runs_alone_is_an_appliance(self):
        # the same load on three mornings without the programme: an appliance
        def rail(h1, h2):
            return [Steady(h1[2] + 20 * MIN, h1[2] + 50 * MIN, 1500.0), Steady(h1[1], h2[2], 60.0)]

        made = [self.day(i, rail) for i in range(4)]
        for i in range(4, 8):
            t = DAY0 + i * 24 * HOUR + 9 * HOUR
            alone = [Steady(t, t + 30 * MIN, 1500.0), Steady(t - 20 * MIN, t + 80 * MIN, 60.0)]
            made.append(eco_day(i, at=20.0, others=alone))
        _, templates = learn(made)
        self.assertTrue(
            any([p["power_w"] < 1800 for p in t if p["kind"] == HEAT] == [True] for t in templates.values()),
            templates,
        )


if __name__ == "__main__":
    unittest.main()
