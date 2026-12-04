"""A silence of the meter (#149): the level change that happens while the
meter reports nothing is a step, dated at the reading that ends the silence.
Synthetic curves only (no real data)."""

from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, analyze, detect_steps  # noqa: E402
from nilm_core import steps as steps_module  # noqa: E402
from nilm_core.activations import pair_steps  # noqa: E402
from nilm_core.live import replay  # noqa: E402
from nilm_core.steps import NOISE, SILENCE_S, StepStream, level_before  # noqa: E402
from synth import DAY0, HOUR, House, Steady  # noqa: E402
from test_live import GRID, UTC_HOUR, flat, key, level, night_steps  # noqa: E402

BASE = 250.0


def silent(points, *spans):
    """The meter reported nothing in ``spans`` (start, end)."""
    return [(t, v) for t, v in points if not any(a <= t < b for a, b in spans)]


def no_silence():
    """The detector as it was: no level is held through a silence."""
    return mock.patch.object(steps_module.level_before, "__defaults__", (0.0,))


def heating(t_on, t_off, power=2000.0, dt=15.0, noise=8.0, end=3600.0):
    """A 15 s meter: a base load and one heating from ``t_on`` to ``t_off``."""
    return level(DAY0, DAY0 + end, dt, lambda t: BASE + (power if t_on <= t < t_off else 0.0), noise)


def uses(spans, power, dt, end, noise):
    """A base load and one load of ``power`` on during each of ``spans``."""

    def at(t):
        return BASE + (power if any(a <= t < b for a, b in spans) else 0.0)

    return level(DAY0, DAY0 + end, dt, at, noise)


def stream_steps(points, **kwargs):
    s = StepStream(**kwargs)
    out = []
    for t, v in points:
        out += [st.to_step() for st in s.push(t, v) if st.state == "confirmed"]
    out += [st.to_step() for st in s.flush() if st.state == "confirmed"]
    return s, out


def first_from(points, t):
    """The time of the first reading at ``t`` or after it."""
    return next(ts for ts, _ in points if ts >= t)


class LevelBeforeTest(unittest.TestCase):
    TS = [0.0, 10.0, 20.0, 30.0, 40.0]

    def test_median_of_the_window(self):
        v = [100.0, 300.0, 310.0, 320.0, 900.0]
        self.assertEqual(level_before(self.TS, v, 40.0, 31.0), 310.0)

    def test_first_reading(self):
        self.assertIsNone(level_before(self.TS, [1.0] * 5, 0.0, 31.0))

    def test_steady_level_held(self):
        v = [2000.0, 2010.0, 1990.0, 2004.0, 2006.0]
        # no reading in the window before 200 s: the level the meter left
        self.assertEqual(level_before(self.TS + [200.0], v + [250.0], 200.0, 31.0), 2005.0)

    def test_level_changed_at_the_last_reading(self):
        # the meter goes silent right after a rise: that reading is the level
        v = [250.0, 255.0, 245.0, 252.0, 2500.0]
        self.assertEqual(level_before(self.TS + [200.0], v + [250.0], 200.0, 31.0), 2500.0)

    def test_last_reading_alone(self):
        ts = [0.0, 100.0, 200.0]
        self.assertEqual(level_before(ts, [250.0, 2500.0, 240.0], 200.0, 31.0), 2500.0)

    def test_one_reading_of_a_noisy_level(self):
        # a load that swings by 800 W from one reading to the next: the last
        # reading before the silence is not the level, the median of the
        # window is
        ts = [5.0 * k for k in range(9)] + [200.0]
        v = [1500.0, 2300.0, 1520.0, 2280.0, 1510.0, 2290.0, 1530.0, 2270.0]
        self.assertEqual(level_before(ts, v + [1490.0, 1900.0], 200.0, 31.0), 1530.0)
        self.assertEqual(level_before(ts, v + [2310.0, 1900.0], 200.0, 31.0), 2270.0)
        # far out of the swing, it is a new level
        self.assertEqual(level_before(ts, v + [5000.0, 1900.0], 200.0, 31.0), 5000.0)

    def test_hole(self):
        v = [2000.0] * 5
        ts = self.TS + [40.0 + SILENCE_S, 41.0 + 2 * SILENCE_S]
        self.assertEqual(level_before(ts, v + [250.0, 250.0], ts[5], 31.0), 2000.0)
        self.assertIsNone(level_before(ts, v + [250.0, 250.0], ts[6], 31.0))


class SilenceStepTest(unittest.TestCase):
    def test_fall_after_a_silence(self):
        # the heating stops while the meter is silent for 3 minutes
        t_on, t_off = DAY0 + 600, DAY0 + 1300
        gap = (DAY0 + 1200, DAY0 + 1380)
        points = silent(heating(t_on, t_off), gap)
        with no_silence():
            self.assertEqual([round(s.delta, -2) for s in detect_steps(points)], [2000])
        found = detect_steps(points)
        self.assertEqual([round(s.delta, -2) for s in found], [2000, -2000])
        fall = found[1]
        self.assertEqual(fall.ts, gap[1])  # dated at the reading that ends the silence
        self.assertAlmostEqual(fall.before, BASE + 2000, delta=30)
        self.assertAlmostEqual(fall.after, BASE, delta=30)
        (act,) = pair_steps(found)
        self.assertEqual((act.start, act.end), (t_on, gap[1]))
        self.assertAlmostEqual(act.power_w, 2000, delta=30)

    def test_rise_after_a_silence(self):
        t_on, t_off = DAY0 + 1300, DAY0 + 2400
        gap = (DAY0 + 1200, DAY0 + 1380)
        found = detect_steps(silent(heating(t_on, t_off), gap))
        self.assertEqual([(s.ts, round(s.delta, -2)) for s in found], [(gap[1], 2000), (t_off, -2000)])

    def test_meter_silent_right_after_the_rise(self):
        # one reading at the new level, then nothing for a minute and the
        # load is back: the rise was a step already, the fall is one too
        t_on = DAY0 + 600
        points = silent(heating(t_on, t_on + 70), (t_on + 15, t_on + 75))
        with no_silence():
            self.assertEqual([round(s.delta, -2) for s in detect_steps(points)], [2000])
        found = detect_steps(points)
        self.assertEqual([(s.ts, round(s.delta, -2)) for s in found], [(t_on, 2000), (t_on + 75, -2000)])

    def test_silence_without_a_change(self):
        t_on, t_off = DAY0 + 600, DAY0 + 2400
        plain = heating(t_on, t_off)
        for gap in ((DAY0 + 300, DAY0 + 420), (DAY0 + 1200, DAY0 + 1380), (DAY0 + 3000, DAY0 + 3200)):
            with self.subTest(gap=gap):
                self.assertEqual(
                    [(s.ts, round(s.delta, -2)) for s in detect_steps(silent(plain, gap))],
                    [(t_on, 2000), (t_off, -2000)],
                )

    def test_hole_in_the_data(self):
        # past SILENCE_S nothing is said of what changed meanwhile
        t_on, t_off = DAY0 + 600, DAY0 + 1300
        gap = (DAY0 + 1200, DAY0 + 1200 + SILENCE_S + 30)
        points = silent(heating(t_on, t_off), gap)
        found = detect_steps(points)
        self.assertEqual([round(s.delta, -2) for s in found], [2000])
        with no_silence():
            self.assertEqual(key(found), key(detect_steps(points)))

    def test_noisy_level_makes_no_step(self):
        # a noisy load on a 3 s meter, silent for a minute in the middle of
        # it: the reading before the silence, 330 W under the level, is one
        # reading of that level, and the silence makes no step
        points = level(DAY0, DAY0 + 1200, 3.0, lambda t: 1900.0, noise=120.0)
        cut = silent(points, (DAY0 + 600, DAY0 + 660))
        last = max(i for i, (t, _) in enumerate(cut) if t < DAY0 + 600)
        cut[last] = (cut[last][0], 1570.0)
        with no_silence():
            plain = detect_steps(cut, interval_s=3.0)
        self.assertEqual(key(detect_steps(cut, interval_s=3.0)), key(plain))
        self.assertFalse([s for s in plain if DAY0 + 600 <= s.ts < DAY0 + 760])
        # with the last reading taken for the level, it would be one
        with mock.patch.object(steps_module, "SILENCE_K", -1.0):
            wrong = detect_steps(cut, interval_s=3.0)
        self.assertEqual([s.ts for s in wrong if s not in plain], [DAY0 + 660])

    def test_regular_meter_unchanged(self):
        # no silence longer than the window: the same steps as before
        loads = [
            Steady(DAY0 + 1 * HOUR, DAY0 + 4 * HOUR, 3000),
            Steady(DAY0 + 2 * HOUR, DAY0 + 2 * HOUR + 180, 2000),
            Steady(DAY0 + 6 * HOUR, DAY0 + 6.6 * HOUR, 2600),
            Steady(DAY0 + 9 * HOUR, DAY0 + 9 * HOUR + 400, 800),
        ]
        hist = House(base_w=250, loads=loads).histories(DAY0, DAY0 + 12 * HOUR, dt=10)
        points = [(t, float(v)) for t, v in hist[GRID]]
        # two readings dropped here and there: 30 s, under the 31 s window
        dropped = silent(points, *((DAY0 + k * 977.0, DAY0 + k * 977.0 + 20.0) for k in range(1, 40)))
        for name, pts in (("regular", points), ("dropped", dropped)):
            for noise in (None, NOISE):
                with self.subTest(meter=name, adaptive=noise is not None):
                    found = detect_steps(pts, noise=noise, interval_s=10.0)
                    self.assertGreaterEqual(len([s for s in found if not s.low]), 8)
                    with no_silence():
                        self.assertEqual(key(found), key(detect_steps(pts, noise=noise, interval_s=10.0)))

    def test_adaptive_threshold(self):
        t_on, t_off = DAY0 + 1800, DAY0 + 2500
        gap = (DAY0 + 2400, DAY0 + 2580)
        points = silent(heating(t_on, t_off, end=2 * HOUR), gap)
        found = [s for s in detect_steps(points, noise=NOISE) if not s.low]
        self.assertEqual([(s.ts, round(s.delta, -2)) for s in found], [(t_on, 2000), (gap[1], -2000)])


class StreamTest(unittest.TestCase):
    """The live view finds the same steps, reading by reading."""

    def curve(self):
        # five heatings in four hours; the meter goes silent at the end of
        # some, right after the start of others, and once for too long
        spans, gaps = [], []
        for k in range(5):
            t_on = DAY0 + 900 + k * 2700
            spans.append((t_on, t_on + 900))
        gaps.append((spans[0][1] - 60, spans[0][1] + 90))  # the fall in a silence
        gaps.append((spans[1][0] - 40, spans[1][0] + 70))  # the rise in a silence
        gaps.append((spans[2][0] + 15, spans[2][0] + 120))  # silent right after the rise
        gaps.append((spans[3][1] - 100, spans[3][1] + SILENCE_S))  # a hole
        return silent(uses(spans, 2000.0, 15.0, 4 * HOUR, 8.0), *gaps), spans, gaps

    def test_same_steps_as_the_night(self):
        points, spans, gaps = self.curve()
        night = detect_steps(points, interval_s=15.0)
        # 5 rises, 4 falls: the one in the hole is not a step
        self.assertEqual([round(s.delta, -2) for s in night], [2000, -2000] * 3 + [2000, 2000, -2000])
        self.assertEqual(night[1].ts, first_from(points, gaps[0][1]))
        self.assertEqual(night[2].ts, first_from(points, gaps[1][1]))
        for kwargs in ({}, {"noise": NOISE}):
            with self.subTest(**kwargs):
                night = detect_steps(points, interval_s=15.0, **kwargs)
                stream, live = stream_steps(points, interval_s=15.0, **kwargs)
                self.assertEqual(key(night), key(live))
                self.assertEqual(stream.cancelled, 0)

    def test_provisional_step_after_a_silence(self):
        t_on, t_off = DAY0 + 600, DAY0 + 1300
        points = silent(heating(t_on, t_off), (DAY0 + 1200, DAY0 + 1380))
        s = StepStream(interval_s=15.0)
        states = []
        for t, v in points:
            states += [(st.state, st.ts, round(st.delta, -2)) for st in s.push(t, v)]
        fall = [x for x in states if x[2] == -2000]
        self.assertEqual(fall, [("provisional", DAY0 + 1380, -2000), ("confirmed", DAY0 + 1380, -2000)])

    def test_readings_pruned(self):
        # a long stream with a silence now and then: the readings the level
        # held through a silence needs are kept, the others forgotten
        spans = [(DAY0 + 600 + k * 1800, DAY0 + 1500 + k * 1800) for k in range(20)]
        gaps = [(b - 30, b + 150) for _, b in spans[::2]] + [(a + 15, a + 100) for a, _ in spans[1::2]]
        points = silent(uses(spans, 1500.0, 5.0, 10.5 * HOUR, 5.0), *gaps)
        for kwargs in ({}, {"noise": NOISE}):
            with self.subTest(**kwargs):
                night = detect_steps(points, interval_s=5.0, **kwargs)
                self.assertEqual(len([s for s in night if not s.low]), 40)
                stream, live = stream_steps(points, interval_s=5.0, **kwargs)
                self.assertEqual(key(night), key(live))
                self.assertLess(len(stream._ts), 1100)


class AnalysisTest(unittest.TestCase):
    def history(self):
        # a 2 kW heating of 20 minutes whose end falls in a silence of the
        # meter, and a kettle the meter reads once before a silence
        loads = [
            Steady(DAY0 + 2 * HOUR, DAY0 + 2 * HOUR + 1200, 2000),
            Steady(DAY0 + 5 * HOUR, DAY0 + 5 * HOUR + 60, 2200),
        ]
        hist = House(base_w=250, loads=loads).histories(DAY0 - 3 * HOUR, DAY0 + 24 * HOUR, dt=15)
        t1, t2 = DAY0 + 2 * HOUR, DAY0 + 5 * HOUR
        gaps = ((t1 + 1100, t1 + 1260), (t2 + 15, t2 + 75))
        return {e: silent(rows, *gaps) for e, rows in hist.items()}, gaps

    def test_uses_found(self):
        hist, gaps = self.history()
        cfg = AnalysisConfig(grid_entity=GRID)
        with no_silence():
            before = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)
        self.assertEqual(before["activations"], [])
        report = analyze(hist, cfg, DAY0, DAY0 + 24 * HOUR, local_hour=UTC_HOUR)
        uses = [(a["start"], a["end"], round(a["power_w"], -2)) for a in report["activations"]]
        self.assertEqual(
            uses,
            [(DAY0 + 2 * HOUR, gaps[0][1], 2000), (DAY0 + 5 * HOUR, gaps[1][1], 2200)],
        )

    def test_live_as_the_night(self):
        hist, _ = self.history()
        cfg = AnalysisConfig(grid_entity=GRID)
        night = night_steps(hist, cfg)
        self.assertEqual(len(night), 4)
        self.assertEqual(key(night), key(replay(hist, cfg, local_hour=UTC_HOUR).steps))

    def test_hand_made_history(self):
        # as recorded: a state only when the value changes
        rows = [(DAY0 + 15.0 * k, 250.0 + k % 3) for k in range(40)]
        t = rows[-1][0]
        rows += [(t + 15, 2450.0), (t + 30, 2451.0), (t + 200, 251.0)]
        rows += [(t + 200 + 15.0 * k, 250.0 + k % 3) for k in range(1, 40)]
        found = night_steps(flat(rows), AnalysisConfig(grid_entity=GRID))
        self.assertEqual([(s.ts, round(s.delta, -2)) for s in found], [(t + 15, 2200), (t + 200, -2200)])


if __name__ == "__main__":
    unittest.main()
