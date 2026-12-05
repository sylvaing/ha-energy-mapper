"""A use the steps paired wrongly over a cycle's heating is not taken out of
it (#182): an up before the heating paired with a down of that size long
after it, the use itself off in between, made a heating of 2 kW read 1.3 kW.

Synthetic data only."""

from __future__ import annotations

import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core.cycles import find_cycles, find_skeletons  # noqa: E402
from synth import DAY0  # noqa: E402
from synth_cycles import HOUR, MIN  # noqa: E402
from test_cycles_parts import heat_phases  # noqa: E402
from test_cycles_skeleton import ECO, act, flat, with_acts  # noqa: E402

# a programme of two heatings, then another appliance heating at another
# power from two minutes after its end (its window ends where that one starts)
H1, H2 = act(600, 13, 2050), act(693, 12, 2000)
NEXT = act(707, 90, 1400)
# the use the steps made: up at 688, down at 748, across the second heating
# and the candidate's end
USE = act(688, 60, 770)


def curve(*loads):
    """The curve of the heatings, with loads ``(from min, to min, W)``."""
    pts = with_acts(flat(DAY0), [H1, H2, NEXT])
    for a, b, w in loads:
        pts = [(t, v + (w if DAY0 + a * MIN <= t < DAY0 + b * MIN else 0)) for t, v in pts]
    return pts


def candidate(pts, acts):
    found = find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR)
    (c,) = [c for c in found if any(m is H1 for m in c.members)]
    return c


class TestUseAcrossTheLastHeating(unittest.TestCase):
    def test_without_the_use(self):
        c = candidate(curve(), [H1, H2, NEXT])
        self.assertEqual([round(p.power_w) for p in heat_phases(c)], [2050, 2000])

    def test_a_use_that_is_not_on_the_curve(self):
        # 770 W from 688 to 692 and nothing of it after: the down the steps
        # paired it with, an hour later, was not its end
        c = candidate(curve((688, 692, 770.0)), [H1, H2, NEXT, USE])
        self.assertEqual([round(p.power_w) for p in heat_phases(c)], [2050, 2000])
        self.assertEqual([round(p.duration_s / MIN) for p in heat_phases(c)], [13, 12])

    def test_a_use_that_runs_all_along(self):
        # the same use on the curve from its up to its down: it is taken out
        # of the heating it runs over, as before
        c = candidate(curve((688, 748, 770.0)), [H1, H2, NEXT, USE])
        self.assertEqual([round(p.power_w) for p in heat_phases(c)], [2050, 2000])

    def test_a_use_that_runs_during_the_heating_and_stops(self):
        # on the curve during the heating, off after it: what the load holds
        # besides the heating is taken out, all of it here
        c = candidate(curve((688, 706, 770.0)), [H1, H2, NEXT, USE])
        self.assertEqual([round(p.power_w) for p in heat_phases(c)], [2050, 2000])

    def test_a_heating_the_curve_does_not_hold(self):
        # the "heating" itself is a wrong pair (half of it is on the curve):
        # nothing tells which of the two is there, and the use is taken out
        pts = [(t, v - (1000 if H2.start <= t < H2.end else 0)) for t, v in curve((688, 692, 770.0))]
        c = candidate(pts, [H1, H2, NEXT, USE])
        self.assertLess(max(c.profile[int((H2.start - c.start) // MIN) + 1 :][:10]), 300)


class TestSkeleton(unittest.TestCase):
    def test_the_same_from_the_heatings_alone(self):
        acts = [act(600, 13, 2040), act(695, 12, 1990), act(709, 90, 1400), act(690, 60, 770)]
        pts = with_acts(flat(DAY0), acts[:3])
        pts = [(t, v + (770 if DAY0 + 690 * MIN <= t < DAY0 + 694 * MIN else 0)) for t, v in pts]
        (c,) = find_skeletons(pts, 300.0, acts, {"cycle-2000w": ECO}, start=DAY0, end=DAY0 + 86400)
        self.assertEqual([round(p.power_w) for p in heat_phases(c)], [2040, 1990])


if __name__ == "__main__":
    unittest.main()
