"""The guided mode's stop (#129): the stops the live feed's pairing misses
(a small appliance, a stop in stages or as a ramp, another load moving with
it, a slow meter, an off-step smaller than the on-step), each reproduced
with a synthetic live stream, and the search that finds them once the event
is the appliance of a guided use."""

from __future__ import annotations

import math
import pathlib
import random
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))

from nilm_core import AnalysisConfig  # noqa: E402
from nilm_core.guided import (  # noqa: E402
    BASELINE,
    DROP,
    SAID_OFF,
    WATCH,
    baseline_before,
    find_stop,
)
from nilm_core.live import LiveDetector  # noqa: E402
from nilm_core.steps import CANCELLED, CONFIRMED  # noqa: E402

GRID = "sensor.grid_power"
T0 = 1_800_000_000.0
BASE = 300.0


def meter(power, start, end, dt=2.0, noise=0.0, jitter=0.0, seed=7):
    """The readings ``(ts, W)`` of a meter reporting ``power(t)`` every
    ``dt`` seconds (with ``jitter``, not on a regular clock)."""
    rnd = random.Random(seed)
    out, t = [], start
    while t < end:
        out.append((t, power(t) + (rnd.gauss(0, noise) if noise else 0.0)))
        t += dt + (rnd.uniform(-jitter, jitter) if jitter else 0.0)
    return out


def steady(on, off, watts):
    return lambda t: watts if on <= t < off else 0.0


def house(*loads, base=BASE):
    return lambda t: base + sum(f(t) for f in loads)


class Run:
    """A live detector fed reading by reading, as the service does: built a
    little behind the last reading. ``guide``: follow the first switch-on as
    soon as it shows (the user said "yes, that's it"); ``said_off``: the
    user says it is off at that time."""

    def __init__(self, readings, guide=True, said_off=None, threshold=300.0, stop_at=None):
        self.det = det = LiveDetector(AnalysisConfig(grid_entity=GRID, step_threshold_w=threshold))
        self.event = None
        self.closed_at = None  # the reading that closed the guided event
        self.log: list[str] = []
        self.changes: list[tuple[float, int, str, bool]] = []
        prev = None
        for ts, w in readings:
            if prev is not None:
                self._see(det.advance(ts), ts)
                if self.event is None:
                    ons = [e for e in det.events.values() if e.delta_w > 0 and e.state != CANCELLED]
                    if ons:
                        self.event = ons[0]
                        if guide:
                            det.guide(self.event.id)
                if said_off is not None and prev < said_off <= ts and det.guided is not None:
                    self._see_events(det.guided_off(said_off)[1], ts)
                if stop_at is not None and prev < stop_at[0] <= ts and det.guided is not None:
                    self._see_events(det.guided_stop(stop_at[1])[1], ts)
                self._closed(ts)
            det.push(GRID, ts, f"{w:.1f}")
            prev = ts
        self.log += det.guided_log

    def _see(self, update, ts):
        self._see_events(update.events, ts)

    def _see_events(self, events, ts):
        self.changes += [(ts, e.id, e.state, e.running) for e in events]
        self.log += self.det.guided_log
        self.det.guided_log.clear()

    def _closed(self, ts):
        if self.closed_at is None and self.event is not None and not self.event.running:
            self.closed_at = ts

    @property
    def feed(self):
        """The lines of the feed at the end: every event not cancelled."""
        return [e for e in self.det.events.values() if e.state != CANCELLED]

    @property
    def sizes(self):
        """Their steps, to the nearest 50 W."""
        return sorted(round(e.delta_w / 50) * 50 for e in self.feed)


class FindStopTest(unittest.TestCase):
    """The search itself, on hand-made readings."""

    def pts(self, *levels, dt=2.0, t=T0):
        out = []
        for watts, n in levels:
            for _ in range(n):
                out.append((t, float(watts)))
                t += dt
        return out

    def test_back_to_the_baseline(self):
        pts = self.pts((300, 5), (1300, 20), (300, 3))
        t_on = T0 + 10
        self.assertEqual(baseline_before(pts, t_on, 20.0), 300)
        res = find_stop(pts, t_on, 1000, 300)
        self.assertEqual(res.rule, BASELINE)
        self.assertEqual(res.found.ts, T0 + 50)
        self.assertEqual((res.found.drop_w, res.found.before_w, res.found.after_w), (1000, 1300, 300))
        # not before three readings say so
        self.assertIsNone(find_stop(pts[:-1], t_on, 1000, 300).found)
        # and the user's word needs two
        self.assertEqual(find_stop(pts[:-1], t_on, 1000, 300, SAID_OFF).found.ts, T0 + 50)

    def test_still_running(self):
        pts = self.pts((300, 5), (1300, 30))
        for rules in (WATCH, SAID_OFF):
            res = find_stop(pts, T0 + 10, 1000, 300, rules)
            self.assertIsNone(res.found)
            self.assertIsNone(res.best)
            self.assertEqual(res.level_w, 1300)

    def test_a_dip_is_not_a_stop(self):
        # one reading at the baseline (a glitch of the meter)
        pts = self.pts((300, 5), (1300, 10), (300, 1), (1300, 10))
        for rules in (WATCH, SAID_OFF):
            self.assertIsNone(find_stop(pts, T0 + 10, 1000, 300, rules).found)
        # while it is there, two more readings are needed
        self.assertIsNone(find_stop(pts[:17], T0 + 10, 1000, 300, WATCH).found)

    def test_watch_wants_the_baseline(self):
        # 200 W under the baseline: something else stopped too
        pts = self.pts((300, 5), (1300, 20), (100, 5))
        self.assertIsNone(find_stop(pts, T0 + 10, 1000, 300, WATCH).found)
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertEqual((res.rule, res.found.ts, res.found.drop_w), (BASELINE, T0 + 50, 1200))
        # far under it, the size of the drop is what tells
        pts = self.pts((2300, 5), (3300, 20), (300, 5))
        self.assertIsNone(find_stop(pts, T0 + 10, 1000, 2300, WATCH).found)
        self.assertIsNone(find_stop(pts, T0 + 10, 1000, 2300, SAID_OFF).found)
        self.assertEqual(find_stop(pts, T0 + 10, 1000, 2300, SAID_OFF).best.drop_w, 3000)

    def test_drop_of_the_size_of_the_switch_on(self):
        # a 1500 W load started while the appliance ran: never back to the baseline
        pts = self.pts((300, 5), (1300, 10), (2800, 10), (1800, 5))
        self.assertIsNone(find_stop(pts, T0 + 10, 1000, 300, WATCH).found)
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertEqual((res.rule, res.found.ts, res.found.drop_w), (DROP, T0 + 50, 1000))
        # the other load is not the appliance: its own stop is too large
        pts = self.pts((300, 5), (1300, 10), (3800, 10), (1300, 5))
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertIsNone(res.found)
        self.assertEqual((res.best.ts, res.best.drop_w), (T0 + 50, 2500))

    def test_stage_of_a_larger_fall_is_not_the_drop(self):
        # 2500 W fall read in two readings: its first half is no stop of a 1 kW appliance
        pts = self.pts((300, 5), (1300, 10), (3800, 10), (2550, 1), (1300, 5))
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertIsNone(res.found)
        self.assertEqual(res.best.drop_w, 2500)

    def test_thermostat_pause_is_not_the_stop(self):
        # an iron: it pauses and heats again; off for good at the end
        pts = self.pts((300, 5), (1300, 10), (300, 8), (1300, 10), (300, 8))
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertEqual((res.rule, res.found.ts), (BASELINE, T0 + 66))
        # another load at the same time: the last drop of its size
        pts = self.pts((300, 5), (1300, 10), (300, 8), (1300, 5), (1800, 5), (800, 8))
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF)
        self.assertEqual((res.rule, res.found.ts), (DROP, T0 + 66))

    def test_other_load_between_the_stop_and_the_users_word(self):
        # the appliance stops, a fridge (150 W) or a heater burst (2 kW)
        # comes and goes, then the user says it is off
        for other in (150, 2000):
            pts = self.pts((300, 5), (1000, 20), (300, 6), (300 + other, 10), (300, 6))
            res = find_stop(pts, T0 + 10, 700, 300, SAID_OFF)
            self.assertEqual((res.rule, res.found.ts, res.found.drop_w), (BASELINE, T0 + 50, 700), other)
        # a rise of the size of the appliance is the appliance (it ran again)
        pts = self.pts((300, 5), (1000, 20), (300, 6), (1000, 10), (300, 6))
        self.assertEqual(find_stop(pts, T0 + 10, 700, 300, SAID_OFF).found.ts, T0 + 82)

    def test_until(self):
        # the user said it was off at T0 + 60: what happens later is not the stop
        pts = self.pts((300, 5), (1300, 40), (300, 5))
        res = find_stop(pts, T0 + 10, 1000, 300, SAID_OFF, until=T0 + 60)
        self.assertIsNone(res.found)
        self.assertEqual(res.readings, 26)

    def test_slow_meter_needs_one_reading_less(self):
        pts = self.pts((300, 3), (1300, 4), (300, 1), dt=60.0)
        t_on = T0 + 180
        self.assertIsNone(find_stop(pts, t_on, 1000, 300, SAID_OFF).found)
        res = find_stop(pts, t_on, 1000, 300, SAID_OFF, interval_s=60.0)
        self.assertEqual((res.rule, res.found.ts), (BASELINE, T0 + 420))
        self.assertIsNone(find_stop(pts, t_on, 1000, 300, WATCH, interval_s=60.0).found)
        pts += [(T0 + 480, 300.0)]
        self.assertEqual(find_stop(pts, t_on, 1000, 300, WATCH, interval_s=60.0).found.ts, T0 + 420)


class CausesTest(unittest.TestCase):
    """Each likely cause of #129: the feed alone keeps the event running;
    guided, its stop is found."""

    T_ON = T0 + 120
    T_OFF = T0 + 420

    def both(self, readings, **kwargs):
        alone = Run(readings, guide=False, **kwargs)
        self.assertIsNotNone(alone.event, "the switch-on must be seen")
        self.assertEqual(alone.event.state, CONFIRMED)
        self.assertTrue(alone.event.running, "the feed alone should miss this stop")
        return alone, Run(readings, **kwargs)

    def assert_stopped(self, run, at, how, within=6.0, power=None):
        ev = run.event
        self.assertFalse(ev.running, run.log)
        self.assertEqual(ev.closed_by, how, run.log)
        self.assertAlmostEqual(ev.t_off, at, delta=within, msg=run.log)
        self.assertEqual(run.det.guided.how, how)
        if power is not None:
            self.assertAlmostEqual(ev.power_w, power, delta=0.08 * power)
        # one line in the feed: the stop opened none of its own
        self.assertEqual([e.id for e in run.feed], [ev.id], run.log)

    def test_small_appliance_with_an_inrush(self):
        # 250 W once warm, 100 W more at the start: the switch-on passes the
        # 300 W threshold, the stop does not
        def load(t):
            if not self.T_ON <= t < self.T_OFF:
                return 0.0
            return 250.0 + 100.0 * math.exp(-(t - self.T_ON) / 60.0)

        readings = meter(house(load), T0, T0 + 700, noise=4.0)
        alone, run = self.both(readings)
        self.assertGreaterEqual(alone.event.delta_w, 300)
        self.assert_stopped(run, self.T_OFF, BASELINE)
        # told as soon as three readings are back at the baseline, not later
        self.assertLessEqual(run.closed_at - self.T_OFF, 10.0)
        self.assertAlmostEqual(run.event.power_w, (alone.event.delta_w + 250) / 2, delta=25)

    def test_stop_in_stages(self):
        # two heating elements switched off 40 s apart: two steps of half the size
        def load(t):
            if self.T_ON <= t < self.T_OFF:
                return 930.0
            return 465.0 if self.T_OFF <= t < self.T_OFF + 40 else 0.0

        readings = meter(house(load), T0, T0 + 800, noise=5.0)
        alone, run = self.both(readings)
        # the feed alone: the appliance "runs" for ever, and two unknown stops
        self.assertEqual(alone.sizes, [-450, -450, 950])
        self.assert_stopped(run, self.T_OFF + 40, BASELINE, power=930)
        # the two half steps were lines of their own for a moment, or never
        self.assertTrue(all(e.state == CANCELLED for e in run.det.events.values() if e.delta_w < 0))

    def test_stop_as_a_ramp(self):
        # a motor that winds down over a minute
        def load(t):
            if self.T_ON <= t < self.T_OFF:
                return 800.0
            return max(0.0, 800.0 * (1 - (t - self.T_OFF) / 60.0)) if t >= self.T_OFF else 0.0

        readings = meter(house(load), T0, T0 + 800, noise=5.0)
        _alone, run = self.both(readings)
        self.assert_stopped(run, self.T_OFF + 60, BASELINE, within=12.0, power=800)

    def test_off_step_smaller_than_the_on_step(self):
        # 1 kW at the start, settled at 600 W when it stops
        def load(t):
            if not self.T_ON <= t < self.T_OFF:
                return 0.0
            return (
                600.0 + 400.0 * max(0.0, 1 - (t - self.T_ON - 30) / 120.0) if t > self.T_ON + 30 else 1000.0
            )

        readings = meter(house(load), T0, T0 + 800, noise=5.0)
        alone, run = self.both(readings)
        self.assertEqual(alone.sizes, [-600, 1000])
        self.assert_stopped(run, self.T_OFF, BASELINE, power=800)

    def test_stop_masked_by_a_compressor(self):
        # a 150 W compressor of the background stops in the same seconds
        fridge = steady(T0 - 1000, self.T_OFF + 2, 150.0)
        readings = meter(house(steady(self.T_ON, self.T_OFF, 400.0), fridge), T0, T0 + 800, noise=4.0)
        alone, run = self.both(readings)
        self.assertEqual(alone.sizes, [-550, 400])
        # 150 W under the baseline is not "back to it" without the user's word
        self.assertTrue(run.event.running)
        said = Run(readings, said_off=self.T_OFF + 20)
        self.assert_stopped(said, self.T_OFF, DROP, power=450)
        self.assertLessEqual(said.closed_at - (self.T_OFF + 20), 4.0)

    def test_stop_followed_by_a_relay_switching_on(self):
        # a 1.5 kW heater starts 3 s after the stop: two readings at the
        # baseline, then far above it for good
        heater = steady(self.T_OFF + 3, T0 + 5000, 1500.0)
        readings = meter(house(steady(self.T_ON, self.T_OFF, 400.0), heater), T0, T0 + 800, noise=4.0)
        alone, run = self.both(readings)
        self.assertEqual(alone.sizes, [400, 1100])  # the feed merges the stop and the heater: +1100 W
        self.assertEqual(run.event.closed_by, BASELINE, run.log)
        self.assertAlmostEqual(run.event.t_off, self.T_OFF, delta=2)
        # the heater's switch-on stays a line of the feed
        self.assertEqual(run.sizes, [400, 1100])

    def test_stop_hidden_by_a_relay_switching_on(self):
        # the heater starts in the same second: the curve only shows +1100 W.
        # Nothing tells the stop: nothing is made up, the user is asked
        heater = steady(self.T_OFF, T0 + 5000, 1500.0)
        readings = meter(house(steady(self.T_ON, self.T_OFF, 400.0), heater), T0, T0 + 800, noise=4.0)
        _alone, run = self.both(readings)
        self.assertTrue(run.event.running)
        said = Run(readings, said_off=self.T_OFF + 30)
        self.assertTrue(said.event.running)
        self.assertTrue(said.det.guided.settled)
        self.assertIsNone(said.det.guided.best)
        self.assertIn("no clear stop", "\n".join(said.log))
        # the user gives the time
        given = Run(readings, said_off=self.T_OFF + 30, stop_at=(self.T_OFF + 90, self.T_OFF))
        self.assertEqual((given.event.closed_by, given.event.t_off), ("user", self.T_OFF))
        self.assertEqual(round(given.event.power_w), round(given.event.delta_w))

    def test_slow_meter(self):
        # a meter that reports once a minute: the feed needs more than three
        # minutes after a step to confirm it
        t_on, t_off = T0 + 600, T0 + 1200
        load = house(steady(t_on, t_off, 1000.0))
        readings = meter(load, T0, t_off + 50, dt=60.0, noise=4.0)  # one reading after the stop
        alone, run = self.both(readings)
        self.assertTrue(run.event.running)  # one reading is not "back to the baseline" yet
        # with the user's word it is, once that reading is in
        more = [*readings, (t_off + 60, 300.0)]
        said = Run(more, said_off=t_off + 30)
        self.assert_stopped(said, t_off, BASELINE, within=1.0, power=1000)
        # without it: at the second reading, minutes before the feed
        longer = [*more, (t_off + 120, 300.0)]
        self.assertTrue(Run(longer, guide=False).event.running)
        self.assert_stopped(Run(longer), t_off, BASELINE, within=1.0)
        self.assertFalse(Run(meter(load, T0, t_off + 400, dt=60.0), guide=False).event.running)

    def test_irregular_meter(self):
        # readings 2 to 14 s apart, and none for 50 s around the stop
        readings = meter(
            house(steady(self.T_ON, self.T_OFF, 350.0)), T0, T0 + 800, dt=8.0, jitter=6.0, noise=6.0
        )
        readings = [(t, w) for t, w in readings if not self.T_OFF - 20 <= t < self.T_OFF + 30]
        run = Run(readings)
        self.assertFalse(run.event.running, run.log)
        self.assertAlmostEqual(run.event.t_off, self.T_OFF + 30, delta=15)

    def test_feed_pairing_still_first(self):
        # a clean stop: the feed pairs it as before, or the level says it a
        # little earlier; one line either way, the same use
        readings = meter(house(steady(self.T_ON, self.T_OFF, 2000.0)), T0, T0 + 800, noise=5.0)
        alone = Run(readings, guide=False)
        run = Run(readings)
        self.assertFalse(alone.event.running)
        self.assertEqual(run.event.t_off, alone.event.t_off)
        self.assertAlmostEqual(run.event.power_w, alone.event.power_w, delta=10)
        self.assertEqual(len(run.feed), 1)
        self.assertLess(run.closed_at, alone.closed_at)
        # nothing changes for the events nobody guides
        self.assertIsNone(alone.event.closed_by)
        self.assertEqual(alone.det.guided_log, [])


class GuidedUseTest(unittest.TestCase):
    """The use the detector follows: baseline, the user's word, the verdict,
    a stop given by hand, and the lines to log."""

    T_ON = T0 + 120

    def test_decisions_are_logged(self):
        readings = meter(house(steady(self.T_ON, T0 + 420, 930.0)), T0, T0 + 600)
        run = Run(readings)
        log = "\n".join(run.log)
        self.assertRegex(log, r"event 1 is the appliance: \+930 W at \d\d:\d\d:\d\dZ \(provisional\)")
        self.assertIn("baseline 300 W", log)
        self.assertIn("step threshold 300 W", log)
        self.assertRegex(log, r"event 1: confirmed, \+930 W")
        self.assertRegex(log, r"event 1: stop found at \d\d:\d\d:\d\dZ \(baseline\): the level fell by 930 W")
        use = run.det.guided.to_dict()
        self.assertEqual(
            (use["event_id"], use["baseline_w"], use["stopped"], use["how"]), (1, 300, True, BASELINE)
        )
        self.assertEqual(use["stop"]["drop_w"], 930)
        self.assertIsNone(use["best"])

    def test_still_running_when_the_user_says_off(self):
        # the user says it is off, the appliance still draws: nothing is
        # made up; the verdict says what was seen
        dip = steady(T0 + 300, T0 + 5000, -120.0)  # a 120 W load of the background stops
        readings = meter(house(steady(self.T_ON, T0 + 5000, 1000.0), dip), T0, T0 + 600)
        run = Run(readings, said_off=T0 + 400)
        g = run.det.guided
        self.assertTrue(run.event.running)
        self.assertIsNone(g.how)
        self.assertTrue(g.settled)
        self.assertEqual(g.until, T0 + 400 + run.det.guided_lag_s)
        self.assertEqual(run.det.guided_lag_s, 30.0)
        self.assertEqual(round(g.best.drop_w), 120)
        self.assertAlmostEqual(g.best.ts, T0 + 300, delta=2)
        self.assertEqual(g.to_dict()["best"]["drop_w"], 120)
        log = "\n".join(run.log)
        self.assertRegex(log, r"the user says it is off at \d\d:\d\d:\d\dZ; looking for the stop up to")
        self.assertRegex(log, r"no clear stop in the \d+ reading\(s\)")
        self.assertIn("largest lasting drop 120 W", log)
        # a stop later than the user's word allows is not looked for; the
        # feed's own pairing still closes the event when its off-step comes
        late = meter(house(steady(self.T_ON, T0 + 500, 1000.0)), T0, T0 + 700)
        run = Run(late, said_off=T0 + 400)
        log = "\n".join(run.log)
        self.assertIn("no lasting drop", log)
        self.assertEqual((run.event.running, run.event.closed_by, run.event.t_off), (False, None, T0 + 500))
        self.assertEqual(run.det.guided.how, "step")
        self.assertRegex(log, r"event 1: stop at \d\d:\d\d:\d\dZ, the off-step of 1000 W paired by the feed")

    def test_verdict_without_new_readings(self):
        # the meter went silent after the user's word: the caller's clock decides
        readings = meter(house(steady(self.T_ON, T0 + 5000, 1000.0)), T0, T0 + 400)
        run = Run(readings, said_off=T0 + 390)
        self.assertFalse(run.det.guided.settled)
        self.assertTrue(run.det.guided_verdict().settled)
        self.assertRegex(run.det.guided_log[-1], r"no clear stop")

    def test_stop_given_by_the_user(self):
        # the drop proposed is taken: the event is closed there
        dip = steady(T0 + 300, T0 + 5000, -400.0)
        readings = meter(house(steady(self.T_ON, T0 + 5000, 1000.0), dip), T0, T0 + 600)
        run = Run(readings, said_off=T0 + 400, stop_at=(T0 + 500, T0 + 300))
        ev = run.event
        self.assertEqual((ev.running, ev.closed_by, ev.t_off), (False, "user", T0 + 300))
        self.assertEqual(ev.power_w, 1000)  # a 400 W fall is not this appliance's: the on-step is kept
        self.assertEqual(run.det.guided.how, "user")
        self.assertRegex("\n".join(run.log), r"stop given by the user at \d\d:\d\d:\d\dZ")
        # not before the switch-on
        run = Run(readings, stop_at=(T0 + 500, self.T_ON - 60))
        self.assertTrue(run.event.running)

    def test_spike_followed_is_forgotten(self):
        # the provisional switch-on the user confirmed was a spike
        spike = steady(self.T_ON, self.T_ON + 8, 900.0)
        run = Run(meter(house(spike), T0, T0 + 400))
        self.assertEqual(run.event.state, CANCELLED)
        self.assertIsNone(run.det.guided)
        self.assertIn("event 1: cancelled", "\n".join(run.log))

    def test_guide_refuses_what_is_not_a_switch_on(self):
        readings = meter(house(steady(T0 - 500, T0 + 200, 1000.0)), T0, T0 + 400)
        run = Run(readings, guide=False)
        (off,) = run.det.events.values()
        self.assertLess(off.delta_w, 0)
        self.assertEqual(run.det.guide(off.id), (None, []))
        self.assertEqual(run.det.guide(99), (None, []))
        self.assertEqual(run.det.guided_off(T0), (None, []))
        self.assertEqual(run.det.guided_stop(T0), (None, []))

    def test_late_off_steps_open_no_line(self):
        # the level said the stop before the feed confirmed its two stages
        def load(t):
            if self.T_ON <= t < T0 + 420:
                return 930.0
            return 465.0 if T0 + 420 <= t < T0 + 440 else 0.0

        run = Run(meter(house(load), T0, T0 + 800))
        self.assertEqual(run.event.closed_by, BASELINE)
        self.assertEqual([e.delta_w > 0 for e in run.det.events.values() if e.state != CANCELLED], [True])
        # another appliance stopping later is a line as before
        other = steady(T0 - 500, T0 + 700, 465.0)
        run = Run(meter(house(load, other), T0, T0 + 900))
        self.assertEqual(run.sizes, [-450, 950])


if __name__ == "__main__":
    unittest.main()
