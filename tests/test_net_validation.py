"""A pair of two steps far apart in size is judged net of the surer uses
it overlaps (#198): another load running holds the low readings up, and
two steps of two appliances would pass as one use.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core.activations import (  # noqa: E402
    NET_MISMATCH,
    LoadLevel,
    _mismatch,
    pair_steps,
    paired_uses,
    validate_activations,
)
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR  # noqa: E402

MIN = 60.0
T = DAY0 + 19 * HOUR
BASE = 200.0


def curve(*loads, start=-60, end=90):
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


# a busy hour: a lamp of 290 W from -8 to 26 over something of 140 W nothing
# saw start; one part (606 W) of a hob's ring switches on at 0 and goes a
# minute later in a step with the other part; another load of 464 W, come
# on in a step with other things, stops at 17. In between the curve is back
# to the lamp's level: 430 W above the base
LAMP = (-8, 26, 290)
UNSEEN = (-60, 90, 140)
BUSY = (LAMP, UNSEEN, (0, 1, 606), (10, 17, 464))


class NetOfSurerUsesTests(unittest.TestCase):
    def lamp(self):
        return [up(-8, 281), down(26, 300)]

    def test_alone_the_wrong_pair_passes(self):
        # the low readings (430 W above the base) are over 0.6 x 535 W: the
        # lamp and the unseen load carry them, not a load of 535 W
        steps = sorted([up(0, 606), down(17, 464)], key=lambda s: s.ts)
        acts = pair_steps(steps)
        self.assertEqual(spans(validate_activations(acts, curve(*BUSY), BASE)), [(0.0, 17.0)])

    def test_net_of_the_lamp_it_is_dropped_and_its_steps_freed(self):
        steps = sorted([*self.lamp(), up(0, 606), down(17, 464)], key=lambda s: s.ts)
        acts = pair_steps(steps)
        self.assertEqual(spans(acts), [(-8.0, 26.0), (0.0, 17.0)])
        kept = validate_activations(acts, curve(*BUSY), BASE)
        # 430 - 290 = 140 W left for a use of 535 W: under 0.4 of it
        self.assertEqual(spans(kept), [(-8.0, 26.0)])
        self.assertEqual([s.used for s in steps], [True, False, False, True])

    def test_through_the_pairing_passes(self):
        points = curve(*BUSY)
        steps = sorted([*self.lamp(), up(0, 606), down(17, 464)], key=lambda s: s.ts)
        acts = paired_uses(steps, points, BASE, LoadLevel(points, BASE))
        self.assertEqual(spans(acts), [(-8.0, 26.0)])

    def test_a_load_that_is_there_is_kept(self):
        # the same steps, the load of 535 W really on from 0 to 17
        points = curve(LAMP, UNSEEN, (0, 17, 535))
        steps = sorted([*self.lamp(), up(0, 606), down(17, 464)], key=lambda s: s.ts)
        kept = validate_activations(pair_steps(steps), points, BASE)
        self.assertEqual(spans(kept), [(-8.0, 26.0), (0.0, 17.0)])

    def test_a_pair_whose_steps_agree_is_not_doubted(self):
        # the limit of this test: two steps of the same size are taken as
        # one load's, whatever else runs ...
        points = curve(LAMP, UNSEEN, (0, 1, 540), (10, 17, 530))
        steps = sorted([*self.lamp(), up(0, 540), down(17, 530)], key=lambda s: s.ts)
        acts = pair_steps(steps)
        self.assertLess(_mismatch(acts[1]), NET_MISMATCH)
        kept = validate_activations(acts, points, BASE, mutual_share=None)
        self.assertEqual(spans(kept), [(-8.0, 26.0), (0.0, 17.0)])
        # ... which the pairs judged together catch (#226)
        self.assertEqual(spans(validate_activations(acts, points, BASE)), [(-8.0, 26.0)])

    def test_only_a_use_whose_steps_agree_is_taken_out(self):
        # the use around it is itself two steps far apart (+350 / -264 W):
        # neither says anything against the other, both stay as they
        # passed alone
        steps = sorted([up(-8, 350), down(26, 264), up(0, 606), down(17, 464)], key=lambda s: s.ts)
        acts = pair_steps(steps)
        self.assertGreaterEqual(min(_mismatch(a) for a in acts), NET_MISMATCH)
        kept = validate_activations(acts, curve(*BUSY), BASE, mutual_share=None)
        self.assertEqual(spans(kept), [(-8.0, 26.0), (0.0, 17.0)])
        # judged together (#226), the one the curve does not hold goes
        self.assertEqual(spans(validate_activations(acts, curve(*BUSY), BASE)), [(-8.0, 26.0)])

    def test_short_bursts_are_taken_out_where_they_run(self):
        # a use of 500 W paired from +560 to -440 W across a heater's bursts
        # (1400 W, 30 s every 2 minutes): the bursts are only taken out of
        # the readings they run at, and the use holds in the others
        bursts = [(m, m + 0.5, 1400) for m in range(1, 20, 2)]
        points = curve((0, 20, 500), *bursts)
        steps = [up(0, 560), down(20, 440)]
        for m, e, w in bursts:
            steps += [up(m, w), down(e, w)]
        steps.sort(key=lambda s: s.ts)
        kept = validate_activations(pair_steps(steps), points, BASE)
        self.assertIn((0.0, 20.0), spans(kept))
        self.assertEqual(len(kept), 11)

    def test_the_bursts_do_not_hold_up_a_pair_that_is_not_there(self):
        # the same bursts, nothing of 500 W under them: alone the pair is
        # already dropped (the low readings are at the base); under a lamp
        # that carries them, it takes the net reading to see it
        bursts = [(m, m + 0.5, 1400) for m in range(1, 20, 2)]
        lamp = (-5, 30, 320)
        points = curve(lamp, (0, 0.5, 560), (19.5, 20, 440), *bursts)
        steps = [up(-5, 320), down(30, 320), up(0, 560), down(20, 440)]
        for m, e, w in bursts:
            steps += [up(m, w), down(e, w)]
        steps.sort(key=lambda s: s.ts)
        kept = validate_activations(pair_steps(steps), points, BASE)
        self.assertNotIn((0.0, 20.0), spans(kept))
        self.assertIn((-5.0, 30.0), spans(kept))

    def test_mismatch(self):
        acts = pair_steps([up(0, 606), down(17, 464)])
        self.assertAlmostEqual(_mismatch(acts[0]), 142 / 151.5, places=3)
        acts = pair_steps([up(0, 100), down(5, 130)])  # the floor of the tolerance: 60 W
        self.assertAlmostEqual(_mismatch(acts[0]), 0.5)


if __name__ == "__main__":
    unittest.main()
