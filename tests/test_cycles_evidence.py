"""What makes a candidate cycle, and where a chain of heatings is cut (#177):
one heating and the house's loads after it is no candidate, nor a heating the
steps did not pair whole (a water heater); a chain longer than a cycle is cut
where its pieces are the shortest; the programmes that recur adopt first.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core.cycles import HEAT, MOTOR, CycleConfig, _chains, adopt, cluster, find_cycles  # noqa: E402
from synth import DAY0, House, Steady  # noqa: E402
from synth_cycles import HOUR, MIN  # noqa: E402
from test_cycles_parts import THREE, eco, heat_phases, sample  # noqa: E402
from test_cycles_skeleton import act, flat, heats, with_acts  # noqa: E402


def find(acts, *loads):
    """Candidates of ``acts`` on a flat curve, with loads ``(from min, to
    min, W)`` the steps made no use of."""
    pts = with_acts(flat(DAY0), acts)
    for a, b, w in loads:
        pts = [(t, v + (w if DAY0 + a * MIN <= t < DAY0 + b * MIN else 0)) for t, v in pts]
    return find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR)


class TestOneHeatingAndTheHouse(unittest.TestCase):
    """A candidate of one heating is a cycle by its low activity alone."""

    def test_a_heating_then_the_evenings_loads(self):
        # 2.1 kW for 9 minutes at 20:39, then 300 W of television and lights
        # until midnight: the candidate ran to 100 minutes after the heating,
        # where nothing ends
        self.assertEqual(find([act(1239, 9, 2084)], (1245, 1440, 300.0)), [])

    def test_the_same_with_a_load_that_started_before(self):
        # the loads already on before the heating are the load around it,
        # not its own: only what came with it counts
        self.assertEqual(find([act(1239, 9, 2084)], (1100, 1440, 200.0), (1245, 1440, 300.0)), [])

    def test_a_low_activity_that_ends_is_a_cycle(self):
        # the same heating and 300 W for an hour and a half, then nothing: a
        # washing machine as far as that day tells
        (c,) = find([act(1239, 9, 2084)], (1225, 1330, 300.0))
        self.assertEqual(len(heat_phases(c)), 1)
        self.assertEqual(round((c.end - c.start) / MIN), 105)

    def test_a_long_wash_after_the_heating_is_a_cycle(self):
        # a motor that runs more than 100 minutes after the heating is cut
        # there, as before: it weighs less than the heating
        (c,) = find([act(600, 15, 2000)], (590, 800, 100.0))
        self.assertEqual(len(heat_phases(c)), 1)
        self.assertEqual(round((c.end - DAY0) / MIN), 715)

    def test_two_heatings_need_no_such_evidence(self):
        # the eco programme on a busy evening: its heatings are its evidence
        found = find([act(1200, 13, 2050), act(1293, 12, 2000)], (1150, 1440, 300.0), (1210, 1440, 250.0))
        self.assertEqual(len(found), 1)
        self.assertEqual(len(heat_phases(found[0])), 2)


class TestWholeAnalysis(unittest.TestCase):
    def cycles(self, *loads):
        house = House(base_w=250, loads=list(loads), noise_w=10.0, seed=1)
        report = analyze(
            house.histories(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR),
            AnalysisConfig(grid_entity="sensor.grid_power"),
            DAY0,
            DAY0 + 24 * HOUR,
            local_hour=lambda ts: int(ts // 3600) % 24,
        )
        return report["cycles"]

    def test_an_evening(self):
        s = DAY0 + 20 * HOUR
        heating = Steady(s + 39 * MIN, s + 48 * MIN, 2084)
        self.assertEqual(self.cycles(heating, Steady(s + 45 * MIN, s + 230 * MIN, 300)), [])
        # the same heating in an appliance's own activity, which ends
        (c,) = self.cycles(heating, Steady(s + 25 * MIN, s + 120 * MIN, 120))
        self.assertEqual([p["kind"] for p in c["phases"]], [MOTOR, HEAT, MOTOR])


class TestAHeatingNotPairedWhole(unittest.TestCase):
    def test_what_goes_on_at_the_heating_power_is_no_low_activity(self):
        # a water heater on for 2 h 50 of which the steps made a use of 50
        # minutes: the two hours after it were "activity outside the heating"
        self.assertEqual(find([act(600, 50, 2200)], (650, 770, 2200.0)), [])

    def test_nothing_heats_that_long_in_a_cycle(self):
        # the same in two uses end to end, and 100 W for half an hour after
        # it: one heating phase of 2 h 40
        self.assertEqual(find([act(600, 80, 2000), act(680, 80, 2000)], (760, 790, 100.0)), [])
        # two hours of heating and that activity are still a candidate
        (c,) = find([act(600, 60, 2000), act(660, 60, 2000)], (720, 750, 100.0))
        self.assertLessEqual(max(p.duration_s for p in heat_phases(c)), CycleConfig().long_s)

    def test_a_washing_machine_is_unchanged(self):
        (c,) = find([act(600, 15, 2000)], (590, 600, 150.0), (615, 680, 150.0))
        self.assertEqual([p.kind for p in c.phases], [MOTOR, HEAT, MOTOR])


class TestTheCut(unittest.TestCase):
    def sizes(self, *acts):
        return [len(c) for c in _chains(list(acts), CycleConfig())]

    def test_two_runs_back_to_back(self):
        self.assertEqual(
            self.sizes(act(600, 13, 2050), act(693, 12, 2000), act(770, 13, 2050), act(863, 12, 2000)), [2, 2]
        )

    def test_a_kettle_of_that_power_before_the_first_run(self):
        runs = [act(600, 13, 2050), act(693, 12, 2000), act(800, 13, 2050), act(893, 12, 2000)]
        self.assertEqual(self.sizes(act(540, 5, 2050), *runs), [3, 2])

    def test_an_unrelated_heating_far_from_the_run(self):
        # 2 h 20 before the run, or after it: it was chained with the run's
        # first heating, and the second heating left alone
        run = [act(600, 13, 2050), act(693, 12, 2000)]
        self.assertEqual(self.sizes(act(450, 10, 2050), *run), [1, 2])
        self.assertEqual(self.sizes(*run, act(840, 10, 2050)), [2, 1])

    def test_a_chain_that_fits_is_not_cut(self):
        self.assertEqual(self.sizes(act(600, 13, 2050), act(693, 12, 2000), act(760, 10, 2050)), [3])

    def test_the_pieces_fit_a_cycle_and_keep_every_heating(self):
        acts = [act(480 + 40 * k, 10, 2000) for k in range(20)]
        cfg = CycleConfig()
        chains = _chains(acts, cfg)
        self.assertEqual([a for c in chains for a in c], acts)
        for c in chains:
            self.assertLessEqual(c[-1].end - c[0].start, cfg.max_cycle_s)

    def test_another_power_is_another_chain(self):
        acts = [act(600, 13, 2050), act(640, 30, 1500), act(693, 12, 2000)]
        self.assertEqual(sorted(self.sizes(*acts)), [1, 2])


class TestAdoptOrder(unittest.TestCase):
    # the programme with a third heating between its two, after two other
    # heatings of that power and before a last one
    MORE = heats(
        (HEAT, 0, 8, 2100), (HEAT, 30, 9, 2050), (MOTOR, 39, 21, 40),
        (HEAT, 60, 13, 2050), (MOTOR, 73, 18, 40), (HEAT, 91, 30, 2100), (MOTOR, 121, 32, 40),
        (HEAT, 153, 12, 2000), (MOTOR, 165, 25, 40), (HEAT, 200, 25, 2050),
    )  # fmt: skip

    def clusters(self):
        samples = [sample(i, eco(shift=i - 1, power=20 * i)) for i in range(3)]
        samples += [sample(10, THREE), sample(11, THREE), sample(12, self.MORE)]
        return cluster(samples, 0.6)

    def test_the_programme_that_recurs_adopts_first(self):
        # two candidates with three heatings are a cluster of two, whose
        # "programme" fits the third one exactly; the eco programme, seen
        # whole three times, is in all three. The cluster of two took the
        # third candidate, then lost its own two to the eco programme: a
        # cluster made of a part alone
        clusters = self.clusters()
        self.assertEqual(sorted(len(c) for c in clusters), [1, 2, 3])
        out = adopt(clusters, 0.6, 3)
        self.assertEqual([len(c) for c in out], [6])
        self.assertEqual(sum(s.part for s in out[0]), 3)

    def test_no_cluster_is_made_of_parts(self):
        for min_size in (3, 4):
            for c in adopt(self.clusters(), 0.6, min_size):
                self.assertTrue(any(not s.part for s in c))


if __name__ == "__main__":
    unittest.main()
