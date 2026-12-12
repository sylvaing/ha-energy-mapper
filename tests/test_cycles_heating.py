"""A heating phase and what the steps measured under it (#204): a phase's
power is read on the curve, where the loads of a busy hour add up; a
candidate is a template's only when its heating members hold its heating
phases.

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
    Cycle,
    CycleConfig,
    Phase,
    _measured_w,
    attribute,
    find_cycles,
    heatings_held,
)
from synth import DAY0  # noqa: E402
from synth_cycles import HOUR, MIN  # noqa: E402
from test_cycles_skeleton import act, flat, with_acts  # noqa: E402


def phases(*spec) -> list[Phase]:
    return [Phase(kind, off * MIN, minutes * MIN, power) for kind, off, minutes, power in spec]


# a dishwasher: a pump of 100 W for 135 minutes, two heatings of 2 kW
DISHWASHER = phases(
    (MOTOR, 0, 17, 100),
    (HEAT, 17, 14, 2100),
    (MOTOR, 31, 80, 100),
    (HEAT, 111, 12, 2100),
    (MOTOR, 123, 12, 100),
)
# a washing machine: one heating with the drum turning, then the wash
WASHING = phases((MOTOR, 0, 5, 150), (HEAT, 5, 19, 2100), (MOTOR, 24, 56, 300))


def candidates(acts, *loads):
    """Candidates of ``acts`` on a flat curve that holds them, with loads
    ``(from min, to min, W)`` the steps made no use of."""
    pts = with_acts(flat(DAY0), acts)
    for a, b, w in loads:
        pts = [(t, v + (w if DAY0 + a * MIN <= t < DAY0 + b * MIN else 0)) for t, v in pts]
    return find_cycles(pts, 300.0, acts, start=DAY0, end=DAY0 + 24 * HOUR)


def recognised(found, acts, templates, config=None):
    out = attribute(found, list(acts), templates, config)
    return [a for a in out if getattr(a, "multiphase", False)]


class TestHeatingsHeld(unittest.TestCase):
    def test_a_true_cycle_is_recognised(self):
        # the steps read each heating at 2 kW, the phase is that and the pump
        acts = [act(617, 14, 2000), act(711, 12, 2000)]
        found = candidates(acts, (600, 735, 100.0))
        self.assertEqual(len(found), 1)
        (c,) = recognised(found, acts, {"cycle-2100w": DISHWASHER})
        self.assertEqual(c.signature, "cycle-2100w")
        self.assertEqual(found[0].template, "cycle-2100w")

    def test_loads_that_add_up_to_the_heating_power(self):
        # a busy lunch: two uses of 1.5 kW where the template heats, each
        # under 600 W the steps made no use of (an oven's pulses), over the
        # low loads of the meal. The phases read 2.2 kW, the template's
        # power, at the template's delays: the distance alone takes the
        # candidate for a cycle
        acts = [act(617, 14, 1500), act(711, 12, 1500)]
        loads = [(600, 735, 100.0), (617, 631, 600.0), (711, 723, 600.0)]
        found = candidates(acts, *loads)
        self.assertEqual(len(found), 1)
        heats = [p for p in found[0].phases if p.kind == HEAT]
        self.assertEqual([round(p.power_w, -2) for p in heats], [2200, 2200])
        templates = {"cycle-2100w": DISHWASHER}
        before = CycleConfig(heating_share=0.0)
        self.assertEqual(len(recognised(candidates(acts, *loads), acts, templates, before)), 1)
        # ... but the steps measured 1.5 kW under each: two thirds of the phase
        self.assertEqual(recognised(found, acts, templates), [])
        self.assertIsNone(found[0].template)
        # the uses stay what they were
        self.assertEqual(attribute(found, list(acts), templates), acts)

    def test_one_heating_of_the_two_is_enough_to_refuse(self):
        # the second heating is a true 2 kW one; the first is a use of
        # 1.7 kW (of the chain, within its tolerance) and 500 W of something
        # else
        acts = [act(617, 14, 1700), act(711, 12, 2000)]
        loads = [(600, 735, 100.0), (617, 631, 500.0)]
        templates = {"cycle-2100w": DISHWASHER}
        before = CycleConfig(heating_share=0.0)
        self.assertEqual(len(recognised(candidates(acts, *loads), acts, templates, before)), 1)
        found = candidates(acts, *loads)
        self.assertEqual(len(found), 1)
        self.assertEqual(recognised(found, acts, templates), [])

    def test_a_little_under_the_phase_is_a_heating(self):
        # a motor of 350 W turning during the heating: the steps read the
        # element, 0.85 of the phase
        acts = [act(617, 14, 2000), act(711, 12, 2000)]
        loads = [(600, 735, 100.0), (617, 631, 250.0), (711, 723, 250.0)]
        found = candidates(acts, *loads)
        self.assertEqual(len(recognised(found, acts, {"cycle-2100w": DISHWASHER})), 1)

    def test_a_heating_the_steps_missed_under_a_smaller_load(self):
        # a washing machine heats 2 kW from 10:05 to 10:24 and the steps made
        # no use of it; a hob of 1.15 kW switched on five minutes into it is
        # the only use under the phase. The five minutes before the hob draw
        # the template's heating without any use: the heating is not the
        # hob's, and the cycle is recognised by its phases as before
        hob = act(610, 16, 1150)
        loads = [(600, 605, 150.0), (605, 624, 2100.0), (624, 680, 300.0)]
        found = candidates([hob], *loads)
        self.assertEqual(len(found), 1)
        c = found[0]
        (heat,) = [p for p in c.phases if p.kind == HEAT]
        measured, alone = _measured_w(c, heat, CycleConfig())
        self.assertAlmostEqual(measured, 1150.0, delta=1.0)
        self.assertLess(measured, 0.5 * heat.power_w)
        self.assertAlmostEqual(alone, 2100.0, delta=1.0)
        self.assertEqual(len(recognised(found, [hob], {"cycle-2100w": WASHING})), 1)

    def test_a_smaller_use_under_the_whole_phase_is_refused(self):
        # no washing machine here: a use of 1.15 kW and 900 W of something
        # else over the same 19 minutes read as a heating phase of 2.1 kW,
        # and no minute of it is without the use
        hob = act(605, 19, 1150)
        loads = [(600, 605, 150.0), (605, 624, 950.0), (624, 680, 300.0)]
        templates = {"cycle-2100w": WASHING}
        before = CycleConfig(heating_share=0.0)
        self.assertEqual(len(recognised(candidates([hob], *loads), [hob], templates, before)), 1)
        found = candidates([hob], *loads)
        self.assertEqual(len(found), 1)
        self.assertEqual(recognised(found, [hob], templates), [])


class TestMeasured(unittest.TestCase):
    """What the steps measured under a phase."""

    def cycle(self, members, profile):
        return Cycle(DAY0, DAY0 + len(profile) * MIN, 60.0, profile, [], members)

    def test_two_in_a_row_average_by_their_time(self):
        # a heating the steps paired in two pieces, 2.1 kW then 1.9 kW
        c = self.cycle([act(0, 9, 2100), act(9, 3, 1900)], [2200.0] * 12)
        measured, alone = _measured_w(c, Phase(HEAT, 0.0, 12 * MIN, 2200.0), CycleConfig())
        self.assertAlmostEqual(measured, 2050.0)
        self.assertIsNone(alone)

    def test_two_together_add_up(self):
        # a heating that starts in two steps: 1.2 kW, and 0.9 kW over it
        c = self.cycle([act(0, 12, 1200), act(1, 11, 900)], [1300.0] + [2200.0] * 11)
        measured, _ = _measured_w(c, Phase(HEAT, 0.0, 12 * MIN, 2125.0), CycleConfig())
        self.assertAlmostEqual(measured, 1200.0 + 900.0 * 11 / 12)

    def test_only_the_part_in_the_phase_counts(self):
        # a use that ends in the first minute of the phase weighs a minute
        c = self.cycle([act(0, 6, 1600), act(10, 6, 2000)], [1700.0] * 5 + [2100.0] * 11)
        measured, alone = _measured_w(c, Phase(HEAT, 5 * MIN, 11 * MIN, 2100.0), CycleConfig())
        self.assertAlmostEqual(measured, (1600.0 + 2000.0 * 6) / 7)
        self.assertAlmostEqual(alone, 2100.0)  # minutes 6 to 9: four of them

    def test_no_use_under_the_phase(self):
        c = self.cycle([act(20, 6, 2000)], [2100.0] * 12)
        phase = Phase(HEAT, 0.0, 12 * MIN, 2100.0)
        self.assertEqual(_measured_w(c, phase, CycleConfig()), (None, None))
        c.phases = [phase]
        self.assertTrue(heatings_held(c, [phase]))

    def test_a_low_use_is_no_measure_of_a_heating(self):
        # a pump's pair under the heating says nothing of the element
        c = self.cycle([act(0, 12, 300)], [2100.0] * 12)
        self.assertEqual(_measured_w(c, Phase(HEAT, 0.0, 12 * MIN, 2100.0), CycleConfig()), (None, None))


if __name__ == "__main__":
    unittest.main()
