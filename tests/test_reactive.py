"""The reactive power (#112): the power factor of the grid meter gives each
step a reactive step, which tells apart two small loads of the same active
power (a capacitive television, a compressor): in the pairing of the small
uses, in the cold appliances and in the signatures. Without a sensor for it
nothing changes. Synthetic days only (no real data)."""

from __future__ import annotations

import contextlib
import io
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import benchmark  # noqa: E402
from energy_config import _Index as Index  # noqa: E402
from energy_config import derive, reactive_for  # noqa: E402
from nilm_core import AnalysisConfig, analyze  # noqa: E402
from nilm_core import reactive as rx  # noqa: E402
from nilm_core.activations import pair_steps  # noqa: E402
from nilm_core.cold import alike  # noqa: E402
from nilm_core.registry import annotate_report, cold_models, small_models  # noqa: E402
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.small import model_of  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from service import derive_options  # noqa: E402
from settings import SettingsError, defaults, validate  # noqa: E402
from synth import (  # noqa: E402
    DAY0,
    HOUR,
    Compressor,
    Steady,
    cold_day,
    power_factor_history,
    reactive_power_history,
)

GRID, PF, VAR = "sensor.grid_power", "sensor.grid_power_factor", "sensor.grid_reactive_power"
DAY = 24 * HOUR
START, END = DAY0, DAY0 + DAY
HOUR_OF = lambda ts: int((ts - DAY0) // HOUR) % 24  # noqa: E731


def config(pf=True, cold=False, **kwargs) -> AnalysisConfig:
    return AnalysisConfig(
        grid_entity=GRID,
        adaptive_threshold=True,
        cold_appliances=cold,
        power_factor_entity=PF if pf else None,
        **kwargs,
    )


def fridge(day0=DAY0, var=30.0) -> Compressor:
    """About 96 W (100 W at the start, 92 W at the end), 9 minutes every 43: a motor."""
    return Compressor(day0 - 3 * HOUR, day0 + DAY, 100, 92, 540, 2040, seed=1, var=var)


def pump(day0=DAY0, at=10.0) -> Steady:
    """A big motor for a quarter of an hour: the house, capacitive the rest
    of the day, is inductive meanwhile (the power factor shows both signs)."""
    return Steady(day0 + at * HOUR, day0 + at * HOUR + 900, 700, var=600)


def tv(day0=DAY0, at=20.0, hours=2.0, power=92.0, var=-40.0) -> Steady:
    """An electronic power supply: it gives reactive power back."""
    return Steady(day0 + at * HOUR, day0 + (at + hours) * HOUR, power, var=var)


def day_of(loads, day0=DAY0, seed=11, **pf) -> dict:
    """A day of ``loads`` with the power factor of the grid meter."""
    hist = cold_day(loads, day0=day0, seed=seed)
    hist[PF] = power_factor_history(hist[GRID], loads, **pf)
    return hist


def report_of(loads, cfg=None, day0=DAY0, seed=11, **pf) -> dict:
    return analyze(day_of(loads, day0, seed, **pf), cfg or config(), day0, day0 + DAY, local_hour=HOUR_OF)


def stable(report: dict) -> dict:
    out = dict(report)
    out.pop("generated_at")
    out["quality"] = {k: v for k, v in report["quality"].items() if k != "compute_s"}
    return out


def grid_of(levels: list[tuple[float, float, float]], dt=10.0) -> list[tuple[float, float]]:
    """``(time, W)`` readings: ``levels`` are ``(from, to, W)`` spans."""
    out = []
    for a, b, w in levels:
        t = a
        while t < b:
            out.append((t, w))
            t += dt
    return out


def pf_of(grid, q_at, digits=0, percent=True):
    """The power factor readings of ``grid`` for a reactive power ``q_at(t)``."""
    out = []
    for t, p in grid:
        q = q_at(t)
        f = abs(p) / (p * p + q * q) ** 0.5
        out.append((t + 0.02, round((-f if q < 0 else f) * (100 if percent else 1), digits)))
    return out


# ---------------------------------------------------------------------------
# reading the sensor
# ---------------------------------------------------------------------------
class PowerFactorTest(unittest.TestCase):
    def house(self, step_w=100.0, step_var=-40.0, base_w=300.0, **kw):
        """A base, a load from 600 s to 1200 s, and a motor at the end
        (both signs of the power factor are seen)."""
        grid = grid_of([(0, 600, base_w), (600, 1200, base_w + step_w), (1200, 1800, base_w)])
        grid += grid_of([(1800, 2100, base_w + 800), (2100, 2400, base_w)])

        def q_at(t):
            return -300.0 + (step_var if 600 <= t < 1200 else 0.0) + (700.0 if 1800 <= t < 2100 else 0.0)

        return grid, pf_of(grid, q_at, **kw)

    def test_the_reactive_step_of_a_small_load(self):
        grid, pf = self.house()
        r = rx.from_power_factor(grid, pf)
        self.assertTrue(r.usable)
        self.assertEqual((r.source, r.resolution), ("power_factor", 0.01))
        on, off = r.change(600, 30, 100), r.change(1200, 30, -100)
        self.assertAlmostEqual(on[0], -40, delta=10)
        self.assertAlmostEqual(off[0], 40, delta=10)
        # the uncertainty is what the rounding to one percent leaves at that power
        self.assertTrue(3 < on[1] < 20, on)
        # nothing switched there: no reactive step either
        self.assertAlmostEqual(r.change(300, 30)[0], 0, delta=8)

    def test_the_unit_and_the_resolution_are_read_from_the_values(self):
        grid, percent = self.house()
        _, fraction = self.house(percent=False, digits=3)
        a, b = rx.from_power_factor(grid, percent), rx.from_power_factor(grid, fraction)
        self.assertEqual((a.resolution, b.resolution), (0.01, 0.001))
        self.assertAlmostEqual(a.change(600, 30)[0], b.change(600, 30)[0], delta=8)
        self.assertLess(b.change(600, 30)[1], a.change(600, 30)[1])  # a finer power factor: less doubt

    def test_next_to_a_big_load_it_is_not_measured(self):
        """The rounding of the power factor is worth more than the step
        when the house draws 3 kW."""
        quiet, _ = self.house()  # what tells that the sign is the reactive power's
        busy = grid_of([(3000, 3600, 3000.0), (3600, 4200, 3100.0), (4200, 4800, 3000.0)])
        grid = quiet + busy

        def q_at(t):
            if t >= 3000:
                return -300.0 + (-40.0 if 3600 <= t < 4200 else 0.0)
            return -300.0 + (-40.0 if 600 <= t < 1200 else 0.0) + (700.0 if 1800 <= t < 2100 else 0.0)

        r = rx.from_power_factor(grid, pf_of(grid, q_at))
        self.assertTrue(r.usable)
        self.assertIsNotNone(r.change(600, 30, 100))  # the same load while the house draws 300 W
        self.assertIsNone(r.change(3600, 30, 100))
        step = Step(3600.0, 100.0, 3000.0, 3100.0, low=True)
        self.assertEqual(r.measure([step], 30), 0)
        self.assertIsNone(step.reactive)

    def test_too_few_readings(self):
        grid, pf = self.house()
        r = rx.from_power_factor(grid, pf)
        self.assertIsNone(r.change(0, 30))  # nothing before the first reading
        self.assertIsNone(r.change(600, 5))  # a single reading on each side

    def test_a_sign_that_is_not_the_reactive_power_s(self):
        """A power factor that is never negative, or that takes the sign of
        the active power, does not tell inductive from capacitive: not used."""
        grid, pf = self.house()
        unsigned = [(t, abs(f)) for t, f in pf]
        r = rx.from_power_factor(grid, unsigned)
        self.assertFalse(r.usable)
        self.assertEqual(r.reason, "unsigned")
        self.assertIsNone(r.change(600, 30, 100))
        # exporting half of the time, the power factor negative then
        export = [(t, p if t < 1200 else -p) for t, p in grid]
        of_power = [(t, abs(f) if t < 1200 else -abs(f)) for t, f in pf]
        self.assertFalse(rx.from_power_factor(export, of_power).usable)
        # the sign of the reactive power, whatever the direction of the active power
        self.assertTrue(rx.from_power_factor(export, pf).usable)
        # which sign is the inductive one does not matter: the steps are only compared
        mirrored = rx.from_power_factor(grid, [(t, -f) for t, f in pf])
        self.assertAlmostEqual(
            mirrored.change(600, 30)[0], -rx.from_power_factor(grid, pf).change(600, 30)[0]
        )

    def solar_house(self):
        """Two hours: importing 400 W, then exporting 600 W, back and forth
        every ten minutes (clouds), the house capacitive throughout."""
        grid = grid_of([(k * 600.0, (k + 1) * 600.0, 400.0 if k % 2 == 0 else -600.0) for k in range(12)])
        return grid, pf_of(grid, lambda t: -300.0)

    def test_the_sign_of_the_active_power_with_readings_from_another_instant(self):
        """A power factor that takes the sign of the active power, each
        reading held from the one before: at every zero crossing of the
        grid power one reading has the wrong sign. Not the reactive power's."""
        grid, pf = self.solar_house()
        of_power = [(t, abs(f) if p > 0 else -abs(f)) for (t, f), (_, p) in zip(pf, grid, strict=True)]
        late = [(t, of_power[max(k - 1, 0)][1]) for k, (t, _) in enumerate(of_power)]
        pairs = [(p, f / 100) for (_, p), (_, f) in zip(grid, late, strict=True)]
        # 11 crossings: 11 readings against, more than the 5 that were once enough
        self.assertEqual(sum(1 for p, f in pairs if (p > 0) != (f > 0)), 11)
        self.assertEqual(rx.sign_evidence(pairs, 0.01)[1], 0)
        r = rx.from_power_factor(grid, late)
        self.assertEqual((r.usable, r.reason), (False, "unsigned"))
        self.assertEqual(r.sign[1], 0)
        # the same clamp the wrong way round: the opposite sign, always
        self.assertFalse(rx.from_power_factor(grid, [(t, -f) for t, f in late]).usable)
        # the real thing: capacitive whether it imports or exports
        real = rx.from_power_factor(grid, pf)
        self.assertTrue(real.usable)
        self.assertGreater(real.sign[1], 300)

    def test_sign_flips_at_about_100_percent_are_not_enough(self):
        """Next to a 3 kW heater the power factor is 99 or 100 % and its
        sign is noise: fifty such readings tell nothing."""
        grid = grid_of([(0, 3000, 300.0), (3000, 3500, 3300.0), (3500, 6000, 300.0)])
        pf = pf_of(grid, lambda t: -300.0)
        self.assertEqual({f for (t, f) in pf if 3000 <= t < 3500}, {-100.0})
        noisy = [(t, -f if 3000 <= t < 3500 and int(t) % 20 == 0 else f) for t, f in pf]
        self.assertEqual(sum(1 for _, f in noisy if f > 0), 25)
        r = rx.from_power_factor(grid, noisy)
        self.assertEqual((r.usable, r.reason, r.sign[1]), (False, "unsigned", 0))
        # nor a few readings while the active power is near zero
        grid = grid_of([(0, 3000, 300.0), (3000, 3500, 20.0), (3500, 6000, 300.0)])
        pf = pf_of(
            grid, lambda t: -300.0 if not 3000 <= t < 3500 else (300.0 if int(t) % 20 == 0 else -300.0)
        )
        self.assertFalse(rx.from_power_factor(grid, pf).usable)

    def test_a_share_of_the_readings_not_a_handful(self):
        grid = grid_of([(0, 90000, 300.0)])  # 9000 readings

        def house(seconds):  # inductive for that long, capacitive the rest of the day
            return pf_of(grid, lambda t: 300.0 if 40000 <= t < 40000 + seconds else -300.0)

        self.assertFalse(rx.from_power_factor(grid, house(100)).usable)  # 10 readings: too few
        self.assertTrue(rx.from_power_factor(grid, house(300)).usable)  # 30 readings, 0.3 %
        long = grid_of([(0, 300000, 300.0)])  # 30000 readings: 30 are 0.1 % of them
        few = pf_of(long, lambda t: 300.0 if 40000 <= t < 40300 else -300.0)
        self.assertFalse(rx.from_power_factor(long, few).usable)

    def test_a_house_that_never_changes_side_is_not_read(self):
        """Capacitive all day and never exporting: nothing tells its meter
        from one without a sign."""
        grid = grid_of([(0, 6000, 300.0), (6000, 6600, 400.0), (6600, 9000, 300.0)])
        r = rx.from_power_factor(grid, pf_of(grid, lambda t: -300.0))
        self.assertEqual((r.usable, r.reason), (False, "unsigned"))
        self.assertEqual(r.sign[1], 0)
        self.assertGreater(r.sign[0], 800)  # though nearly every reading says something

    def test_no_reading(self):
        grid, _ = self.house()
        r = rx.from_power_factor(grid, [(0.0, None)])
        self.assertEqual((r.usable, r.reason), (False, "no_reading"))

    def test_the_reactive_power_itself(self):
        grid, _ = self.house()
        var = [(t + 0.02, -300.0 + (-40.0 if 600 <= t < 1200 else 0.0)) for t, _ in grid]
        r = rx.from_reactive_power([t for t, _ in grid], var)
        self.assertEqual((r.source, r.usable), ("reactive_power", True))
        self.assertEqual(r.change(600, 30)[0], -40)
        self.assertEqual(r.change(1200, 30)[0], 40)

    def test_agreement(self):
        self.assertTrue(rx.agree(None, 30.0))  # not measured: nothing says no
        self.assertTrue(rx.agree(25.0, 40.0))
        self.assertFalse(rx.agree(-40.0, 30.0))
        self.assertTrue(rx.agree(-40.0, 30.0, 40.0, 35.0))  # within their uncertainties
        self.assertTrue(rx.agree(600.0, 680.0))  # 15 % of a big one
        on = Step(0.0, 100.0, 300.0, 400.0, reactive=-40.0, reactive_u=8.0)
        off = Step(900.0, -100.0, 400.0, 300.0, reactive=38.0, reactive_u=8.0)
        other = Step(900.0, -100.0, 400.0, 300.0, reactive=-30.0, reactive_u=8.0)
        blind = Step(900.0, -100.0, 400.0, 300.0)
        self.assertEqual(rx.of_load(on), (-40.0, 8.0))
        self.assertEqual(rx.of_load(off), (-38.0, 8.0))
        self.assertTrue(rx.same_load([on], [off]))
        self.assertFalse(rx.same_load([on], [other]))
        self.assertTrue(rx.same_load([on], [blind]))
        self.assertEqual(rx.of_use([on], [off]), -39.0)
        self.assertEqual(rx.of_use([on], [blind]), -40.0)
        self.assertIsNone(rx.of_use([blind], [blind]))
        # an edge of two steps: their sum, not measured when one is not
        self.assertEqual(rx.of_steps([off, off]), (-76.0, 16.0))
        self.assertIsNone(rx.of_steps([off, blind]))


# ---------------------------------------------------------------------------
# pairing: a capacitive use and a compressor of the same power
# ---------------------------------------------------------------------------
class PairingTest(unittest.TestCase):
    def test_the_closest_size_is_not_enough(self):
        """The off-step of the compressor is the size of the television's
        on-step: the active power pairs them. Their reactive steps do not."""

        def steps():
            return [
                Step(0.0, 100.0, 300.0, 400.0, low=True, reactive=30.0, reactive_u=8.0),  # compressor on
                Step(300.0, 92.0, 400.0, 492.0, low=True, reactive=-40.0, reactive_u=8.0),  # television on
                Step(540.0, -92.0, 492.0, 400.0, low=True, reactive=-30.0, reactive_u=8.0),  # compressor off
                Step(1140.0, -92.0, 400.0, 308.0, low=True, reactive=40.0, reactive_u=8.0),  # television off
            ]

        wrong = pair_steps(steps(), tol_w=20.0)
        self.assertEqual([(a.start, a.end) for a in wrong], [(0.0, 1140.0), (300.0, 540.0)])
        right = pair_steps(steps(), tol_w=20.0, same=lambda on, off: rx.same_load([on], [off]))
        self.assertEqual([(a.start, a.end) for a in right], [(0.0, 540.0), (300.0, 1140.0)])

    @classmethod
    def setUpClass(cls):
        cold = fridge()
        cls.cycle = next(r for r in cold.runs if r[0] > DAY0 + 20 * HOUR)
        # the television starts during a run of the compressor and stops after it
        cls.tv = Steady(cls.cycle[0] + 300, cls.cycle[1] + 600, 92, var=-40)
        cls.loads = [cold, cls.tv, pump()]
        cls.without = report_of(cls.loads, config(pf=False))
        cls.report = report_of(cls.loads)

    def near(self, report):
        a, b = self.cycle[0] - 60, self.tv.end + 60
        return [u for u in report["small_uses"] if u["end"] > a and u["start"] < b]

    def test_on_the_active_power_alone_they_are_mixed_up(self):
        uses = [(u["start"], u["end"]) for u in self.near(self.without)]
        self.assertEqual(len(uses), 2)
        # the compressor's on-step with the television's off-step, and the reverse
        self.assertAlmostEqual(uses[0][0], self.cycle[0], delta=30)
        self.assertAlmostEqual(uses[0][1], self.tv.end, delta=30)
        self.assertAlmostEqual(uses[1][0], self.tv.start, delta=30)
        self.assertAlmostEqual(uses[1][1], self.cycle[1], delta=30)
        self.assertNotIn("reactive", self.without["quality"])
        self.assertTrue(all("reactive_var" not in u for u in self.without["small_uses"]))

    def test_their_reactive_steps_tell_them_apart(self):
        first, second = self.near(self.report)
        self.assertAlmostEqual(first["start"], self.cycle[0], delta=30)
        self.assertAlmostEqual(first["end"], self.cycle[1], delta=30)
        self.assertAlmostEqual(first["reactive_var"], 30, delta=10)
        self.assertAlmostEqual(second["start"], self.tv.start, delta=30)
        self.assertAlmostEqual(second["end"], self.tv.end, delta=30)
        self.assertAlmostEqual(second["reactive_var"], -40, delta=10)
        # every other small use is a run of the compressor
        others = [u for u in self.report["small_uses"] if u is not second]
        self.assertGreater(len(others), 25)
        for u in others:
            self.assertAlmostEqual(u["reactive_var"], 30, delta=12)

    def test_what_the_report_says_of_the_sensor(self):
        q = self.report["quality"]["reactive"]
        self.assertEqual((q["source"], q["usable"], q["resolution"]), ("power_factor", True, 0.01))
        self.assertGreater(q["low_steps"], 0.9 * self.report["quality"]["low_steps"])
        self.assertGreaterEqual(q["steps"], q["low_steps"])
        # the readings that told its sign is the reactive power's: the quarter of an hour of the pump
        self.assertGreater(q["sign_readings"], 5000)
        self.assertAlmostEqual(q["sign_against"], 90, delta=5)

    def test_a_long_use_keeps_its_reactive_power(self):
        report = report_of([fridge(), tv(), pump()], config(cold=True))
        (use,) = [u for u in report["small_uses"] if u.get("long")]
        self.assertAlmostEqual(use["reactive_var"], -40, delta=10)
        self.assertEqual((use["on"], use["off"]), ("detected", "detected"))

    def test_the_reactive_power_sensor_gives_the_same(self):
        hist = cold_day(self.loads, seed=11)
        hist[VAR] = reactive_power_history(hist[GRID], self.loads)
        cfg = config(pf=False, reactive_entities=[VAR])
        report = analyze(hist, cfg, START, END, local_hour=HOUR_OF)
        self.assertEqual(report["quality"]["reactive"]["source"], "reactive_power")
        first, second = self.near(report)
        self.assertAlmostEqual(first["reactive_var"], 30, delta=3)
        self.assertAlmostEqual(second["reactive_var"], -40, delta=3)
        self.assertAlmostEqual(second["start"], self.tv.start, delta=30)
        # in kvar: the unit factor of the configuration
        hist[VAR] = [(t, f"{float(v) / 1000:.3f}") for t, v in hist[VAR]]
        cfg = config(pf=False, reactive_entities=[VAR], scales={VAR: 1000.0})
        again = analyze(hist, cfg, START, END, local_hour=HOUR_OF)
        self.assertAlmostEqual(self.near(again)[1]["reactive_var"], -40, delta=3)


# ---------------------------------------------------------------------------
# cold appliances
# ---------------------------------------------------------------------------
class ColdTest(unittest.TestCase):
    """Two compressors with the same steps: one appliance for the active
    power, two for the reactive power."""

    @classmethod
    def setUpClass(cls):
        cls.a = Compressor(DAY0 - 3 * HOUR, DAY0 + DAY, 100, 90, 540, 2040, seed=1, var=25)
        cls.b = Compressor(DAY0 - 3 * HOUR, DAY0 + DAY, 100, 90, 420, 3300, seed=4, var=90)
        cls.loads = [cls.a, cls.b, pump()]
        cls.without = report_of(cls.loads, config(pf=False, cold=True))
        cls.report = report_of(cls.loads, config(cold=True))

    def runs(self, c: Compressor) -> int:
        return sum(1 for a, _ in c.runs if START <= a < END)

    def test_one_appliance_without_it(self):
        (one,) = self.without["cold"]
        self.assertNotIn("reactive_var", one)
        self.assertGreater(len(self.without["small_uses"]), 10)  # the runs of the other one

    def test_two_appliances_with_it(self):
        first, second = sorted(self.report["cold"], key=lambda c: c["reactive_var"])
        self.assertAlmostEqual(first["reactive_var"], 25, delta=8)
        self.assertAlmostEqual(second["reactive_var"], 90, delta=8)
        self.assertEqual((first["on_s"], second["on_s"]), (540, 420))
        self.assertAlmostEqual(first["counts"]["detected"], self.runs(self.a), delta=3)
        self.assertAlmostEqual(second["counts"]["detected"], self.runs(self.b), delta=3)
        self.assertEqual(self.report["small_uses"], [])

    def test_the_registry_keeps_them_apart(self):
        summary = {k: v for k, v in self.report.items() if k != "curve"}
        registry = update_registry(None, {"2027-01-15": summary}, END, local_hour=HOUR_OF)
        sigs = sorted(
            (s for s in registry["signatures"] if s["kind"] == "cold"), key=lambda s: s["reactive_var"]
        )
        self.assertEqual(len(sigs), 2)
        self.assertAlmostEqual(sigs[0]["reactive_var"], 25, delta=8)
        self.assertAlmostEqual(sigs[1]["reactive_var"], 90, delta=8)
        models = cold_models(registry)
        self.assertEqual(sorted(m["reactive_var"] for m in models), [s["reactive_var"] for s in sigs])
        # the stored models are followed the next day, each one with its own steps
        nxt = report_of(self.loads_of(DAY0 + DAY), config(cold=True, cold_models=models), DAY0 + DAY, seed=12)
        annotate_report(nxt, registry)
        ids = {c["registry_id"]: c["reactive_var"] for c in nxt["cold"]}
        self.assertEqual(set(ids), {s["id"] for s in sigs})
        for s in sigs:
            self.assertAlmostEqual(ids[s["id"]], s["reactive_var"], delta=8)

    def loads_of(self, day0):
        a = Compressor(day0 - 3 * HOUR, day0 + DAY, 100, 90, 540, 2040, seed=2, var=25)
        b = Compressor(day0 - 3 * HOUR, day0 + DAY, 100, 90, 420, 3300, seed=5, var=90)
        return [a, b, pump(day0)]

    def test_alike(self):
        model = {"on_w": 100, "off_w": 90}
        self.assertIsNotNone(alike(model, model))
        self.assertIsNotNone(alike({**model, "reactive_var": 25}, model))  # one not measured
        self.assertIsNotNone(alike({**model, "reactive_var": 25}, {**model, "reactive_var": 35}))
        self.assertIsNone(alike({**model, "reactive_var": 25}, {**model, "reactive_var": 90}))

    def test_a_television_s_steps_are_not_the_compressor_s(self):
        """A television of the compressor's power, on for the length of a
        run where the compressor skipped one: without the reactive power
        its two steps are that run."""
        k = next(i for i, (a, _) in enumerate(fridge().runs) if a > START + 4 * HOUR)
        gone = fridge().runs[k]
        cold = Compressor(DAY0 - 3 * HOUR, DAY0 + DAY, 100, 92, 540, 2040, seed=1, var=30, skip=(k,))
        short = Steady(gone[0], gone[1], 96, var=-40)
        loads = [cold, short, pump()]
        without = report_of(loads, config(pf=False, cold=True))
        report = report_of(loads, config(cold=True))

        def taken(r):
            return [
                c
                for c in r["cold"][0]["cycles"]
                if abs(c["start"] - short.start) < 60 and c["how"] == "detected"
            ]

        self.assertEqual(len(taken(without)), 1)
        self.assertEqual(taken(report), [])
        (use,) = [u for u in report["small_uses"] if abs(u["start"] - short.start) < 60]
        self.assertAlmostEqual(use["reactive_var"], -40, delta=10)


# ---------------------------------------------------------------------------
# signatures: the same power, another reactive power
# ---------------------------------------------------------------------------
def summary(report: dict) -> dict:
    return {k: v for k, v in report.items() if k != "curve"}


def days_of(pf: bool, days=6):
    """A television in the evening and a fan of the same power in the
    afternoon, day after day, the registry carried: ``(reports, registry)``."""
    reports: dict[str, dict] = {}
    registry = None
    for i in range(days):
        day0 = DAY0 + i * DAY
        day = f"2027-01-{15 + i:02d}"
        loads = [
            fridge(day0),
            pump(day0),
            tv(day0, 20 + 0.25 * (i % 3), 2.0, power=100.0),
            Steady(day0 + 13.5 * HOUR, day0 + 15.5 * HOUR, 100.0, var=80.0),  # the fan: a motor
        ]
        cfg = config(pf, cold=True, small_models=small_models(registry))
        reports[day] = report_of(loads, cfg, day0, seed=40 + i)
        reports[day]["day"] = day
        registry = update_registry(
            registry, {d: summary(r) for d, r in reports.items()}, day0 + DAY, local_hour=HOUR_OF
        )
    return reports, registry


class SignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reports, cls.registry = days_of(pf=True)
        cls.plain_reports, cls.plain = days_of(pf=False)

    def small(self, registry):
        return [s for s in registry["signatures"] if s["kind"] == "small"]

    def test_one_signature_on_the_active_power(self):
        (sig,) = self.small(self.plain)
        self.assertEqual(sig["count"], 12)
        self.assertNotIn("reactive_var", sig)
        self.assertEqual(small_models(self.plain), [{"id": sig["id"], "power_w": sig["power_w"]}])

    def test_two_signatures_with_the_reactive_power(self):
        tele, fan = sorted(self.small(self.registry), key=lambda s: s["reactive_var"])
        self.assertAlmostEqual(tele["reactive_var"], -40, delta=10)
        self.assertAlmostEqual(fan["reactive_var"], 80, delta=10)
        self.assertEqual((tele["count"], fan["count"]), (6, 6))
        self.assertAlmostEqual(tele["power_w"], fan["power_w"], delta=6)
        self.assertNotEqual(tele["id"], fan["id"])
        # the evenings are the television's, the afternoons the fan's
        self.assertGreater(sum(tele["hours"][19:23]), 0)
        self.assertEqual(sum(tele["hours"][12:17]), 0)
        self.assertGreater(sum(fan["hours"][12:17]), 0)
        self.assertEqual(sum(fan["hours"][19:23]), 0)
        self.assertEqual(
            sorted(small_models(self.registry), key=lambda m: m["reactive_var"]),
            [
                {"id": s["id"], "power_w": s["power_w"], "reactive_var": s["reactive_var"]}
                for s in (tele, fan)
            ],
        )

    def test_the_uses_of_the_day_go_to_their_own_signature(self):
        tele, fan = sorted(self.small(self.registry), key=lambda s: s["reactive_var"])
        report = annotate_report(dict(self.reports[sorted(self.reports)[-1]]), self.registry)
        uses = sorted((a for a in report["activations"] if a.get("small")), key=lambda a: a["start"])
        self.assertEqual([a["registry_id"] for a in uses], [fan["id"], tele["id"]])
        self.assertAlmostEqual(uses[0]["reactive_var"], 80, delta=10)
        self.assertAlmostEqual(uses[1]["reactive_var"], -40, delta=10)
        # two daily signatures of the same power, each with its own uses
        daily = [s for s in report["signatures"] if s["kind"] == "small"]
        self.assertEqual(sorted(s["registry_id"] for s in daily), sorted([tele["id"], fan["id"]]))

    def test_the_model_of_a_use(self):
        models = [
            {"id": "small-100w", "power_w": 100, "reactive_var": -40},
            {"id": "small-100w-2", "power_w": 100, "reactive_var": 80},
        ]
        self.assertEqual(model_of(98, models, reactive=75)["id"], "small-100w-2")
        self.assertEqual(model_of(98, models, reactive=-35)["id"], "small-100w")
        self.assertIsNone(model_of(98, models, reactive=20))  # another load of that power
        self.assertEqual(model_of(98, models)["id"], "small-100w")  # not measured: by its power
        self.assertEqual(model_of(98, [{"id": "s", "power_w": 100}], reactive=75)["id"], "s")

    def test_a_signature_of_the_fixed_thresholds_only_records_it(self):
        kettle = Steady(DAY0 + 9 * HOUR, DAY0 + 9 * HOUR + 300, 400, var=0.0)
        heater = Steady(DAY0 + 11 * HOUR, DAY0 + 11 * HOUR + 300, 400, var=150.0)
        report = report_of([kettle, heater, pump()], config(step_threshold_w=300.0))
        first, second = sorted(
            (a for a in report["activations"] if a["power_w"] < 500), key=lambda a: a["start"]
        )
        self.assertAlmostEqual(first["reactive_var"], 0, delta=15)
        self.assertAlmostEqual(second["reactive_var"], 150, delta=25)
        registry = update_registry(None, {"2027-01-15": summary(report)}, END, local_hour=HOUR_OF)
        (sig,) = [s for s in registry["signatures"] if 350 < s["power_w"] < 450]
        self.assertEqual(sig["count"], 2)  # one signature: its power, as before
        self.assertIn("reactive_var", sig)


# ---------------------------------------------------------------------------
# solar hours
# ---------------------------------------------------------------------------
class SolarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # a small production: the grid power stays low, as it must for a power factor to say anything
        cls.loads = [fridge(), tv(at=10.0), tv(at=20.0), pump(at=3.0)]
        cls.hist = cold_day(cls.loads, pv_peak_w=300.0, seed=11)
        cls.hist[PF] = power_factor_history(cls.hist[GRID], cls.loads)

    def cfg(self, **reactive) -> AnalysisConfig:
        return config(cold=True, pv_entity="sensor.pv_power", reactive=rx.ReactiveConfig(**reactive))

    def uses(self, report):
        return sorted((u for u in report["small_uses"] if u.get("long")), key=lambda u: u["start"])

    def test_at_night_only_by_default(self):
        report = analyze(self.hist, self.cfg(), START, END, local_hour=HOUR_OF)
        noon, evening = self.uses(report)
        self.assertNotIn("reactive_var", noon)
        self.assertAlmostEqual(evening["reactive_var"], -40, delta=10)

    def test_under_a_steady_sun_when_asked(self):
        report = analyze(self.hist, self.cfg(solar_hours=True), START, END, local_hour=HOUR_OF)
        noon, evening = self.uses(report)
        self.assertAlmostEqual(noon["reactive_var"], -40, delta=12)
        self.assertAlmostEqual(evening["reactive_var"], -40, delta=10)

    def test_not_while_the_production_moves(self):
        """Clouds around the two steps of the morning use: the production
        and the grid power move together by 100 W from one reading to the next."""
        edges = [x for load in self.loads[1:2] for x in (load.start, load.end)]
        hist = dict(self.hist)
        moved = {t for i, (t, _) in enumerate(hist[GRID]) if i % 2 and any(abs(t - e) < 120 for e in edges)}
        hist[GRID] = [(t, f"{float(v) - 100:.1f}" if t in moved else v) for t, v in hist[GRID]]
        hist["sensor.pv_power"] = [
            (t, f"{float(v) + 100:.0f}" if t in moved else v) for t, v in hist["sensor.pv_power"]
        ]
        hist[PF] = power_factor_history(hist[GRID], self.loads)
        report = analyze(hist, self.cfg(solar_hours=True), START, END, local_hour=HOUR_OF)
        morning, evening = self.uses(report)
        self.assertNotIn("reactive_var", morning)
        self.assertAlmostEqual(evening["reactive_var"], -40, delta=10)

    def test_steady(self):
        steady = rx.Steady([(0.0, 1000.0), (30.0, 1010.0), (60.0, 1020.0), (90.0, 1300.0), (200.0, 1300.0)])
        self.assertTrue(steady(20.0))
        self.assertFalse(steady(60.0))
        self.assertTrue(steady(200.0))
        self.assertTrue(steady(1000.0))  # no reading around: nothing moves


# ---------------------------------------------------------------------------
# nothing changes without the sensor
# ---------------------------------------------------------------------------
class OptionOffTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loads = [fridge(), tv(), pump(), Steady(DAY0 + 12 * HOUR, DAY0 + 12 * HOUR + 600, 2000)]
        cls.hist = day_of(cls.loads)

    def analyze(self, cfg):
        return analyze(self.hist, cfg, START, END, local_hour=HOUR_OF)

    def test_without_a_sensor_the_report_is_the_same(self):
        plain = self.analyze(AnalysisConfig(grid_entity=GRID, adaptive_threshold=True, cold_appliances=True))
        self.assertNotIn("reactive", plain["quality"])
        self.assertNotIn("reactive_var", repr(plain))
        # a sensor that has no reading: the same report, which says so
        cfg = AnalysisConfig(
            grid_entity=GRID, adaptive_threshold=True, cold_appliances=True, power_factor_entity="sensor.gone"
        )
        gone = self.analyze(cfg)
        self.assertEqual(
            gone["quality"].pop("reactive"),
            {"source": "power_factor", "usable": False, "reason": "no_reading"},
        )
        self.assertEqual(stable(gone), stable(plain))
        # a power factor without a sign: the same report too
        hist = dict(self.hist)
        hist[PF] = power_factor_history(hist[GRID], self.loads, sign="none")
        cfg.power_factor_entity = PF
        unsigned = analyze(hist, cfg, START, END, local_hour=HOUR_OF)
        self.assertEqual(unsigned["quality"].pop("reactive")["reason"], "unsigned")
        self.assertEqual(stable(unsigned), stable(plain))

    def test_without_the_adaptive_threshold_it_is_not_read(self):
        off = self.analyze(AnalysisConfig(grid_entity=GRID))
        cfg = AnalysisConfig(grid_entity=GRID, power_factor_entity=PF, reactive_entities=[VAR])
        self.assertEqual(stable(self.analyze(cfg)), stable(off))
        self.assertEqual(cfg.entities(), [GRID])
        cfg.adaptive_threshold = True
        self.assertEqual(cfg.entities(), [GRID, PF, VAR])

    def test_what_the_fixed_thresholds_find_is_the_same(self):
        plain = self.analyze(AnalysisConfig(grid_entity=GRID, adaptive_threshold=True, cold_appliances=True))
        report = self.analyze(config(cold=True))
        self.assertIn("reactive", report["quality"])
        for key in ("known_loads", "peaks", "cycles"):
            self.assertEqual(report[key], plain[key], key)
        strip = lambda acts: [{k: v for k, v in a.items() if k != "reactive_var"} for a in acts]  # noqa: E731
        self.assertEqual(strip(report["activations"]), strip(plain["activations"]))

    def test_one_power_factor_for_several_grid_meters_is_not_used(self):
        hist = dict(self.hist)
        hist["sensor.grid_power_l2"] = [(t, "0") for t, _ in hist[GRID]]
        cfg = config(cold=True, extra_grid_entities=["sensor.grid_power_l2"])
        report = analyze(hist, cfg, START, END, local_hour=HOUR_OF)
        self.assertEqual(report["quality"]["reactive"]["reason"], "several_grid_meters")
        self.assertNotIn("reactive_var", repr(report["small_uses"]))


# ---------------------------------------------------------------------------
# the configuration: found from the grid meter's device, or set by hand
# ---------------------------------------------------------------------------
def snapshot(extra=(), unique=None):
    """The grid meter of the Energy dashboard, with ``extra`` sensors
    ``(entity, device class, unit)`` on its device."""
    states = [
        {
            "entity_id": "sensor.grid_energy",
            "state": "1234.5",
            "attributes": {"device_class": "energy", "unit_of_measurement": "kWh"},
        },
        {
            "entity_id": "sensor.grid_power",
            "state": "300",
            "attributes": {"device_class": "power", "unit_of_measurement": "W"},
        },
    ]
    registry = [
        {"entity_id": "sensor.grid_energy", "device_id": "meter", "platform": "test"},
        {"entity_id": "sensor.grid_power", "device_id": "meter", "platform": "test"},
    ]
    for entity, device_class, unit in extra:
        attributes = {"device_class": device_class, **({"unit_of_measurement": unit} if unit else {})}
        states.append({"entity_id": entity, "state": "-80", "attributes": attributes})
        registry.append({"entity_id": entity, "device_id": "meter", "platform": "test"})
    for r in registry:
        r["unique_id"] = (unique or {}).get(r["entity_id"])
    prefs = {
        "energy_sources": [{"type": "grid", "flow_from": [{"stat_energy_from": "sensor.grid_energy"}]}],
        "device_consumption": [],
    }
    return prefs, states, registry


ON = {"adaptive_threshold": True, "reactive_power": True}


class ConfigurationTest(unittest.TestCase):
    def derive(self, extra=(), options=ON, unique=None):
        return derive(*snapshot(extra, unique), options)

    def test_the_power_factor_of_the_meter_s_device(self):
        d = self.derive([("sensor.grid_power_factor", "power_factor", "%")])
        self.assertEqual(d.reactive_entity, "sensor.grid_power_factor")
        self.assertEqual(d.config.power_factor_entity, "sensor.grid_power_factor")
        self.assertEqual(d.config.reactive_entities, [])
        self.assertEqual(d.to_dict()["reactive_entity"], "sensor.grid_power_factor")
        self.assertIn("sensor.grid_power_factor", d.config.entities())

    def test_the_reactive_power_wins(self):
        extra = [
            ("sensor.grid_power_factor", "power_factor", "%"),
            ("sensor.grid_q", "reactive_power", "kvar"),
        ]
        d = self.derive(extra)
        self.assertEqual(d.config.reactive_entities, ["sensor.grid_q"])
        self.assertIsNone(d.config.power_factor_entity)
        self.assertEqual(d.config.scales["sensor.grid_q"], 1000.0)
        # the power sensor itself is never mistaken for it
        self.assertEqual(self.derive([("sensor.grid_power_2", "power", "W")]).reactive_entity, None)

    def test_off_by_default(self):
        extra = [("sensor.grid_power_factor", "power_factor", "%")]
        for options in ({}, {"adaptive_threshold": True}):
            d = self.derive(extra, options)
            self.assertEqual(d.reactive_entity, "sensor.grid_power_factor")  # found, shown, not read
            self.assertIsNone(d.config.power_factor_entity)
            self.assertNotIn("sensor.grid_power_factor", d.config.entities())
        # with its option and without the adaptive threshold it is not read either
        d = self.derive(extra, {"reactive_power": True})
        self.assertNotIn("sensor.grid_power_factor", d.config.entities())

    def test_two_channels(self):
        """A meter with two channels: the power factor of the grid's
        channel, by the identifiers; none when nothing tells which."""
        extra = [
            ("sensor.cellar_power_factor", "power_factor", "%"),
            ("sensor.house_power_factor", "power_factor", "%"),
        ]
        self.assertIsNone(self.derive(extra).reactive_entity)
        self.assertIsNone(self.derive(extra).config.power_factor_entity)
        unique = {
            "sensor.grid_power": "abc-emeter_0-power",
            "sensor.house_power_factor": "abc-emeter_0-powerFactor",
            "sensor.cellar_power_factor": "abc-emeter_1-powerFactor",
        }
        self.assertEqual(self.derive(extra, unique=unique).reactive_entity, "sensor.house_power_factor")
        # by the names
        named = [
            ("sensor.grid_power_factor", "power_factor", "%"),
            ("sensor.cellar_power_factor", "power_factor", "%"),
        ]
        self.assertEqual(self.derive(named).reactive_entity, "sensor.grid_power_factor")
        # by hand
        d = self.derive(extra, {**ON, "reactive_entity": "sensor.cellar_power_factor"})
        self.assertEqual(d.config.power_factor_entity, "sensor.cellar_power_factor")

    def test_by_hand(self):
        prefs, states, registry = snapshot()
        states.append(
            {"entity_id": "sensor.other_q", "state": "-80", "attributes": {"unit_of_measurement": "var"}}
        )
        d = derive(prefs, states, registry, {**ON, "reactive_entity": "sensor.other_q"})
        self.assertEqual(d.config.reactive_entities, ["sensor.other_q"])
        # no unit that says var: a power factor
        d = derive(prefs, states, registry, {**ON, "reactive_entity": "sensor.some_factor"})
        self.assertEqual(d.config.power_factor_entity, "sensor.some_factor")
        self.assertIsNone(reactive_for("sensor.unknown", Index(states, registry)))

    def test_options_and_settings(self):
        self.assertNotIn("reactive_power", derive_options({}))
        self.assertNotIn("reactive_entity", derive_options({"reactive_entity": " "}))
        out = derive_options({"reactive_power": True, "reactive_entity": " sensor.grid_power_factor "})
        self.assertEqual((out["reactive_power"], out["reactive_entity"]), (True, "sensor.grid_power_factor"))
        self.assertIs(defaults({})["reactive_power"], False)
        self.assertEqual(
            validate({"reactive_power": True, "reactive_entity": "sensor.grid_power_factor"}),
            {"reactive_power": True, "reactive_entity": "sensor.grid_power_factor"},
        )
        for bad in ({"reactive_power": 1}, {"reactive_entity": "switch.grid"}, {"reactive_entity": 3}):
            with self.subTest(value=bad), self.assertRaises(SettingsError):
                validate(bad)

    def test_from_the_options_to_the_analysis(self):
        from test_addon import FakeHA, make_analyzer

        for options, expected in (({}, False), (ON, True)):
            with tempfile.TemporaryDirectory() as tmp:
                ha = FakeHA(0)
                snap = ha.snapshot

                def with_factor(snap=snap):
                    s = snap()
                    s["states"].append(
                        {
                            "entity_id": "sensor.grid_power_factor",
                            "state": "-80",
                            "attributes": {"device_class": "power_factor", "unit_of_measurement": "%"},
                        }
                    )
                    s["registry"].append({"entity_id": "sensor.grid_power_factor", "device_id": "meter"})
                    return s

                ha.snapshot = with_factor
                analyzer, _ = make_analyzer(tmp, ha, {"backfill_days": 30, **options})
                cfg = analyzer.prepare().derived.config
                self.assertEqual(cfg.power_factor_entity, "sensor.grid_power_factor" if expected else None)
                self.assertEqual(analyzer.automatic()["reactive_entity"], "sensor.grid_power_factor")


# ---------------------------------------------------------------------------
# the benchmark
# ---------------------------------------------------------------------------
PLUG = "sensor.tv_plug_power"
TZ = __import__("datetime").timezone(__import__("datetime").timedelta(hours=-8))  # DAY0 is midnight there


def export() -> tuple[dict, list]:
    """Five days of a fridge, a television with a plug the analysis does
    not know, and a fan of the television's power at other hours."""
    first, last = DAY0 - DAY, DAY0 + 4 * DAY + 6 * HOUR
    cold = Compressor(first, last, 100, 90, 540, 2040, seed=1, var=30)
    sets = [
        tv(DAY0 + i * DAY, at, hours, power=100.0)
        for i, (at, hours) in enumerate([(20, 2), (19, 3), (20.5, 1.5), (18, 2)])
    ]
    fans = [Steady(DAY0 + i * DAY + 13 * HOUR, DAY0 + i * DAY + 15 * HOUR, 100.0, var=80.0) for i in range(4)]
    pumps = [pump(DAY0 + i * DAY) for i in range(-1, 5)]
    loads = [cold, *sets, *fans, *pumps]
    hist: dict = {GRID: []}
    for i in range(-1, 5):
        day0 = DAY0 + i * DAY
        rows = cold_day(loads, day0=day0, seed=60 + i)[GRID]
        hist[GRID] += [(t, v) for t, v in rows if day0 <= t < day0 + DAY and t < last]
    hist[PF] = power_factor_history(hist[GRID], loads)
    hist[PLUG] = [(t, f"{sum(s.power_at(t) for s in sets) * 0.93:.1f}") for t, _ in hist[GRID][::3]]
    return hist, loads


class BenchmarkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hist, _ = export()
        truths = [(PLUG, "Television")]
        cls.without = benchmark.run(cls.hist, config(pf=False, cold=True), TZ, truths=truths)
        cls.result = benchmark.run(cls.hist, config(cold=True), TZ, truths=truths)

    def test_the_fan_is_the_television_for_the_active_power(self):
        (t,) = self.without["truths"]
        self.assertEqual((t["uses"], t["whole"]), (4, 4))
        self.assertEqual((t["detections"], t["true"]), (8, 4))
        self.assertGreater(t["outside_ratio"], 0.8)
        self.assertNotIn("reactive", t)
        self.assertNotIn("reactive_var", t)
        self.assertNotIn("reactive", self.without["thresholds"])

    def test_with_the_reactive_power_it_is_not(self):
        (t,) = self.result["truths"]
        self.assertTrue(self.result["thresholds"]["reactive"])
        self.assertAlmostEqual(t["reactive_var"], -40, delta=10)
        self.assertEqual((t["uses"], t["whole"]), (4, 4))
        self.assertEqual((t["detections"], t["true"]), (8, 4))  # every use of that power
        q = t["reactive"]
        self.assertEqual((q["detections"], q["true"], q["precision"]), (4, 4, 1.0))
        self.assertAlmostEqual(q["outside_ratio"], 0.0, delta=0.02)
        self.assertAlmostEqual(q["inside_ratio"], t["inside_ratio"], delta=0.02)
        self.assertGreater(t["outside_ratio"], 0.8)

    def test_table_and_command_line(self):
        text = benchmark.table(self.result)
        self.assertIn("reactive power read", text)
        self.assertRegex(text, r"of its reactive power\s+-?\d+(\.\d+)? var")
        self.assertNotIn("reactive", benchmark.table(self.without))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            benchmark.main(["x.csv", "--grid", GRID, "--power-factor", PF])
        args = __import__("argparse").Namespace(
            grid=GRID, grid_export=None, pv=None, submeter=[], estimated=[], switch=[], scale=[],
            threshold=300.0, night_threshold=None, adaptive=True, cold=True, power_factor=PF, reactive=[VAR],
        )  # fmt: skip
        cfg = benchmark.build_config(args)
        self.assertEqual((cfg.power_factor_entity, cfg.reactive_entities), (PF, [VAR]))


if __name__ == "__main__":
    unittest.main()
