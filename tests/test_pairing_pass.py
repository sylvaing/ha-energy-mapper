"""The steps of a pair the curve does not support are paired again (#189),
the cycles read the absence of a use on the points the step detector read,
and the live feed does not pair across a minute where the load is off.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from live_service import last_base_w  # noqa: E402
from nilm_core import AnalysisConfig  # noqa: E402
from nilm_core.activations import Activation, LoadLevel, pair_steps, paired_uses  # noqa: E402
from nilm_core.cycles import CycleConfig, _Load  # noqa: E402
from nilm_core.live import LivePairer, replay  # noqa: E402
from nilm_core.steps import CONFIRMED, LiveStep, Step  # noqa: E402
from storage import ReportStore  # noqa: E402
from synth import DAY0, HOUR, House, Shaped, Steady  # noqa: E402

MIN = 60.0
T = DAY0 + 10 * HOUR
BASE = 300.0


def curve(*loads, start=-120, end=60):
    """The load every 10 s from ``start`` to ``end`` (minutes around T):
    the base and the ``(from, to, W)`` loads, in minutes."""

    def at(t):
        return BASE + sum(w for a, b, w in loads if T + a * MIN <= t < T + b * MIN)

    return [(t, at(t)) for t in (T + start * MIN + i * 10.0 for i in range(int((end - start) * 6)))]


def up(minute, w):
    return Step(T + minute * MIN, w, BASE, BASE + w)


def down(minute, w):
    return Step(T + minute * MIN, -w, BASE + w, BASE)


def spans(acts):
    return [(round((a.start - T) / MIN, 1), round((a.end - T) / MIN, 1)) for a in acts]


class SecondPassTests(unittest.TestCase):
    # a load of 461 W switched on at -10 fades to 250 W from -8 (no off-step);
    # a burst of 462 W from 0 to 1.5 ends on a step of 461 W
    FADING = ((-10, -8, 461), (-8, 30, 250), (0, 1.5, 462))

    def steps(self):
        return [up(-10, 461), up(0, 462), down(1.5, 461)]

    def test_the_off_step_of_a_dropped_pair_takes_its_own_on_step(self):
        points = curve(*self.FADING)
        level = LoadLevel(points, BASE)
        # one pass: the off-step goes to the older on-step, closer in size
        # (the curve holds more than half of it all along); the validation
        # drops the pair, and the burst is lost
        steps = self.steps()
        self.assertEqual(spans(pair_steps(steps, level=level)), [(-10.0, 1.5)])
        self.assertEqual(paired_uses(self.steps(), points, BASE, level, passes=1), [])
        # ... paired again, it is found
        steps = self.steps()
        acts = paired_uses(steps, points, BASE, level)
        self.assertEqual(spans(acts), [(0.0, 1.5)])
        self.assertEqual([s.used for s in steps], [False, True, True])

    def test_nothing_changes_when_no_pair_is_dropped(self):
        loads = ((0, 100, 900), (10, 20, 2000), (30, 35, 880))
        points = curve(*loads, start=-60, end=120)

        def steps():
            return [up(0, 900), up(10, 2000), down(20, 2000), up(30, 880), down(35, 880), down(100, 900)]

        level = LoadLevel(points, BASE)
        once = spans(paired_uses(steps(), points, BASE, level, passes=1))
        self.assertEqual(spans(paired_uses(steps(), points, BASE, level)), once)
        self.assertEqual(once, [(0.0, 100.0), (10.0, 20.0), (30.0, 35.0)])

    def test_a_dropped_off_step_does_not_go_back_to_an_older_on_step(self):
        # another load holds the curve at 600 W from -95 to -8, then 250 W:
        # the pair from -4 is dropped (250 W is not 485 W); from -90 the low
        # minutes are too few to be seen by the validation, which would let
        # a use of 90 minutes through
        points = curve((-95, -8, 600), (-8, 30, 250))
        level = LoadLevel(points, BASE)
        long = Activation(T - 90 * MIN, T, 464.5)
        self.assertFalse(level.absent(long.start, long.end, long.power_w))

        def steps():
            return [up(-90, 441), up(-4, 482), down(0, 488)]

        self.assertEqual(spans(pair_steps(steps(), level=level)), [(-4.0, 0.0)])
        self.assertEqual(paired_uses(steps(), points, BASE, level), [])
        # the rule alone: after -4, no on-step; one after it is taken
        st = steps()
        self.assertEqual(pair_steps(st, level=level, refused={id(st[2]): st[1].ts}), [])
        st = [*steps()[:2], up(-1, 470), down(0, 488)]
        again = pair_steps(st, level=level, refused={id(st[3]): st[1].ts})
        self.assertEqual(spans(again), [(-1.0, 0.0)])

    def test_a_dropped_on_step_does_not_go_on_to_a_later_off_step(self):
        # a use of 330 W from -10 to 160 holds the curve up. A load of 417 W
        # comes on at 0 and fades within a minute (no off-step); two other
        # loads, whose on-steps were not seen, go off at 7 (511 W) and at
        # 155 (481 W)
        points = curve((-10, 160, 330), (0, 1, 417), (3, 7, 511), (100, 155, 481), start=-30, end=180)
        level = LoadLevel(points, BASE)

        def steps():
            return [up(-10, 336), up(0, 417), down(7, 511), down(155, 481), down(160, 330)]

        # the first pass pairs 0 -> 7, which the validation drops (two steps
        # far apart in size, and nothing left once the use of 330 W is out)
        self.assertEqual(spans(pair_steps(steps(), level=level)), [(-10.0, 160.0), (0.0, 7.0)])
        self.assertEqual(spans(paired_uses(steps(), points, BASE, level, passes=1)), [(-10.0, 160.0)])
        # the on-step, free again, is within the tolerance of the off-step of
        # 155 and the curve never falls under half its power: without the
        # rule, a use of 449 W lasting 2 h 35 that the validation accepts
        st = steps()
        st[0].used = st[4].used = True
        long = pair_steps(st, level=level, refused={id(st[2]): st[1].ts})
        self.assertEqual(spans(long), [(0.0, 155.0)])
        st = steps()
        st[0].used = st[4].used = True
        self.assertEqual(pair_steps(st, level=level, ended={id(st[1]): st[2].ts}), [])
        # ... the passes leave it unpaired
        st = steps()
        self.assertEqual(spans(paired_uses(st, points, BASE, level)), [(-10.0, 160.0)])
        self.assertEqual([s.used for s in st], [True, False, False, False, True])

    def test_a_dropped_on_step_still_takes_an_earlier_off_step(self):
        st = [up(0, 417), down(5, 430), down(7, 511)]
        self.assertEqual(spans(pair_steps(st, ended={id(st[0]): st[2].ts})), [(0.0, 5.0)])
        # the off-step it was dropped with, or one after it: no
        st = [up(0, 417), down(7, 430), down(9, 425)]
        self.assertEqual(pair_steps(st, ended={id(st[0]): st[1].ts}), [])

    def test_an_on_step_in_no_dropped_pair_takes_a_freed_off_step(self):
        # a pump of 1000 W from 0 to 150; a load of 1080 W came on at -20 and
        # faded (no off-step): the off-step of 150 goes to it first (closer
        # in size than the pump's own, seen at 1130 W), that pair is
        # dropped, and the pump's on-step, never dropped, takes it
        points = curve((-20, -18, 1080), (-18, 0, 600), (0, 150, 1000), start=-40, end=170)
        level = LoadLevel(points, BASE)

        def steps():
            return [up(-20, 1080), up(0, 1130), down(150, 1000)]

        self.assertEqual(spans(pair_steps(steps(), level=level)), [(-20.0, 150.0)])
        self.assertEqual(spans(paired_uses(steps(), points, BASE, level)), [(0.0, 150.0)])

    def test_the_pairs_made_first_are_validated_with_the_others(self):
        points = curve(*self.FADING)
        steps = self.steps()
        first = [Activation(steps[0].ts, steps[2].ts, 461.0, steps=[steps[0], steps[2]])]
        steps[0].used = steps[2].used = True
        acts = paired_uses(steps, points, BASE, LoadLevel(points, BASE), first)
        self.assertEqual(spans(acts), [(0.0, 1.5)])


class CycleAbsenceTests(unittest.TestCase):
    def test_the_absence_is_read_on_the_points_the_detector_read(self):
        # the curve with a minute of solar production not yet reported (the
        # load seems gone), and what the step detector read: without it
        whole = curve((0, 30, 800), start=-10, end=40)
        late = [(t, BASE if T + 10 * MIN <= t < T + 11 * MIN else v) for t, v in whole]
        read = [p for p in late if not T + 10 * MIN <= p[0] < T + 11 * MIN]
        use = Activation(T, T + 30 * MIN, 800.0)
        cfg = CycleConfig()
        self.assertTrue(_Load(late, BASE, [use], (), cfg).absent(use))
        self.assertFalse(_Load(late, BASE, [use], (), cfg, read).absent(use))
        # a use that is off for minutes is still told
        gone = curve((0, 4, 800), (26, 30, 800), start=-10, end=40)
        self.assertTrue(_Load(gone, BASE, [use], (), cfg, gone).absent(use))

    def test_the_switched_loads_are_taken_out(self):
        class Heater:
            claims = True

            def energy_ws(self, a, b):
                return 2000.0 * max(0.0, min(b, T + 20 * MIN) - max(a, T + 5 * MIN))

        # the use stops at 4; a switched load of 2 kW runs from 5 to 20
        points = curve((0, 4, 800), (5, 20, 2000), (20, 30, 800), start=-10, end=40)
        use = Activation(T, T + 19 * MIN, 800.0)
        cfg = CycleConfig()
        self.assertFalse(
            _Load(points, BASE, [use], (), cfg, points).absent(Activation(T + 6 * MIN, T + 19 * MIN, 800.0))
        )
        self.assertTrue(
            _Load(points, BASE, [use], [Heater()], cfg, points).absent(
                Activation(T + 6 * MIN, T + 19 * MIN, 800.0)
            )
        )


def live(step_id, ts, delta):
    return LiveStep(id=step_id, ts=ts, delta=delta, before=BASE, after=BASE + delta, state=CONFIRMED)


class LivePairingTests(unittest.TestCase):
    def test_the_pairer_leaves_an_event_the_curve_shows_off(self):
        asked = []

        def absent(start, end, power):
            asked.append((start, end, round(power)))
            return start < T  # the load switched on before T is gone

        p = LivePairer()
        p.absent = absent
        p.feed(live(1, T - 40 * MIN, 737.0))
        p.feed(live(2, T + 40.0, 789.0))
        closed = p.feed(live(3, T + 4 * MIN, -753.0))[0]
        self.assertEqual((closed.t_on, closed.t_off), (T + 40.0, T + 4 * MIN))
        self.assertIn((T - 40 * MIN, T + 4 * MIN, 745), asked)
        # without the test, the closest size wins
        p = LivePairer()
        p.feed(live(1, T - 40 * MIN, 737.0))
        p.feed(live(2, T + 40.0, 789.0))
        self.assertEqual(p.feed(live(3, T + 4 * MIN, -753.0))[0].t_on, T - 40 * MIN)

    def test_an_off_step_no_event_can_take_is_a_line_of_its_own(self):
        p = LivePairer()
        p.absent = lambda *_: True
        on = p.feed(live(1, T, 770.0))[0]
        off = p.feed(live(2, T + HOUR, -760.0))[0]
        self.assertTrue(on.running)
        self.assertLess(off.delta_w, 0)

    def house(self):
        return House(
            base_w=BASE,
            noise_w=8.0,
            loads=[
                Shaped(T - 45 * MIN, [(0, 745), (5 * MIN, 745), (25 * MIN, 0)]),
                Shaped(T + 40.0, [(0, 790), (200.0, 750)]),
                Steady(T + 5 * MIN, T + 17 * MIN, 2000),
                Steady(T + 18 * MIN, T + 115 * MIN, 1100),
                Shaped(T + 40 * MIN, [(0, 0), (17 * MIN, 770), (21 * MIN, 770)]),
            ],
        )

    def uses(self, result):
        return [
            (round((e.t_on - T) / MIN), round((e.t_off - T) / MIN))
            for e in result.events
            if e.state == CONFIRMED and e.delta_w > 0 and not e.running and 600 <= e.power_w <= 900
        ]

    def test_a_day_through_the_live_pipeline(self):
        hist = self.house().histories(DAY0, DAY0 + 24 * HOUR)
        cfg = AnalysisConfig(grid_entity="sensor.grid_power")
        # without a base the feed pairs as before: the step of 753 W closes
        # the load that faded out half an hour earlier
        before = self.uses(replay(hist, cfg))
        self.assertNotIn((1, 4), before)
        self.assertEqual(self.uses(replay(hist, cfg, base_w=BASE)), [(1, 4)])
        # a base far too high for the day is brought down by the minutes seen
        self.assertEqual(self.uses(replay(hist, cfg, base_w=5000.0)), [(1, 4)])


class LastBaseTests(unittest.TestCase):
    def test_the_base_of_the_last_analysed_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ReportStore(pathlib.Path(tmp))
            self.assertIsNone(last_base_w(store))
            store.save("2026-01-01", {"energy_kwh": {"base_w": 210}})
            store.save("2026-01-02", {"energy_kwh": {"base_w": 185}})
            self.assertEqual(last_base_w(store), 185.0)
            store.save("2026-01-03", {"energy_kwh": {}})
            self.assertIsNone(last_base_w(store))


if __name__ == "__main__":
    unittest.main()
