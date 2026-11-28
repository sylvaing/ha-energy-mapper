"""The reactive power (#112): a second dimension for the small loads.

The engine reads one number, the active power of the whole house, and two
small loads of the same power cannot be told apart on it: a television and
a fridge both make a step of about 100 W. Many whole-house meters also
report the **power factor** (or the reactive power) at the rate of the
active power, and that separates loads by their nature: a motor draws
reactive power, a heating element none, an electronic power supply gives
some back. So each step gets a **reactive step**, the change of the
reactive power around it, next to its active one.

**The input** (:func:`from_power_factor`, :func:`from_reactive_power`).
Either the reactive power itself (var, signed, one sensor per phase summed),
or the power factor of the grid meter, from which it is derived with the
grid power of the same reading: ``Q = |P| x sqrt(1 / pf^2 - 1)``, with the
sign of the power factor. Nothing is configured about the sensor, it is
read from its values:

* **the unit**: a power factor above 1.5 in absolute value is in percent;
* **the resolution**: one unit of the last decimal its values use (a power
  factor rounded to one percent is common). It gives the **uncertainty** of
  each reactive power: half of what one step of the rounding moves it by.
  It is small while the house draws little (about 10 var under 500 W for a
  power factor in percent) and grows fast with the active power: next to a
  2 kW load the reactive power of a 100 W one cannot be read;
* **the sign**: which sign is inductive does not matter, the engine only
  compares reactive steps with each other. What matters is that the sign
  tells the two apart at all: some meters give the power factor the sign
  of the active power (negative when exporting), or none. Such a sign has
  one relation to the sign of the active power, always; the reactive
  power's has both: the house is inductive at times and capacitive at
  others while it imports, or keeps its side whether it imports or
  exports (:func:`sign_is_reactive`). Only the readings whose sign says
  something count: not those at about 100 % (the sign is noise there), nor
  those where the active power is near zero or changes sign (the two
  sensors may be from different instants). The rarer relation must be seen
  on 20 readings and 0.2 % of them: a meter whose sign is the active
  power's shows none, the reference installation 0.4 % on a day without
  export and 4 to 19 % on the others. A house that never exports and never
  changes side cannot be told from a meter without a sign, and is not
  read. Otherwise only the size of the reactive power is known, its
  step changes sign whenever the house goes from inductive to capacitive,
  and the power factor is **not used** (:attr:`Reactive.usable` false): no
  reactive step is better than a wrong one. The apparent power has the
  same limit and is not an input.

**A reactive step** (:meth:`Reactive.change`) is measured as the active
one: the median of the reactive power in the detector's window after the
step, minus the median before. It comes with its uncertainty (the rounding
on both sides, and how much the reactive power moves within each window),
and is **not measured** when a side has too few known readings or when the
uncertainty is too large for the step.

**The solar hours** (:class:`Steady`). The reactive power of the inverter
is in the grid's, and it moves with the production. While the production
is steady it is a constant that the difference removes, and the reactive
steps are as good as at night. When a cloud passes it is not: on the
reference installation 2 to 4 % of the measured reactive steps of a
compressor are not its own at night and under a steady sun, 40 % when the
production moved by 100 W or more around the step. So a reactive step is
not measured when the production moves by more than ``pv_move_w`` within
``pv_window_s`` of it. The reactive power of the inverter itself is not
read: where it is reported, it is too coarse (kvar) to be subtracted.

**Agreement** (:func:`agree`). Two reactive powers are the same within
``tol_var``, the sum of their uncertainties, or ``tol_share`` of the
larger. Everything that reads a reactive step keeps what it did when one
of the two is not measured: the reactive power only ever says *no* to two
steps that the active power would have put together.

Pure and standard library only. Nightly only, behind the adaptive
threshold.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from .steps import ROBUST_SIGMA, Step

POWER_FACTOR = "power_factor"
REACTIVE_POWER = "reactive_power"


@dataclass(frozen=True)
class ReactiveConfig:
    # a reading of the sensor this long after a grid reading is still that reading's
    # (the two sensors of one meter are recorded a few milliseconds apart)
    align_s: float = 1.0
    min_readings: int = 2  # known readings each side of a step needs
    # a reactive step is not measured when its uncertainty is above this (var) ...
    max_u_var: float = 30.0
    max_u_share: float = 0.25  # ... and above this share of the active step
    # two reactive powers are the same within this (var), the sum of their
    # uncertainties, or this share of the larger one
    tol_var: float = 20.0
    tol_share: float = 0.15
    # the sign of a power factor is the reactive power's when both relations
    # between it and the sign of the active power are seen (sign_is_reactive):
    # the rarer one on this many readings, and this share of those that say
    # something. A reading says something when the power factor is this many
    # steps of its rounding under 1 and the active power at least this (W)
    min_sign_readings: int = 20
    min_sign_share: float = 0.002
    sign_steps: float = 2.0
    sign_power_w: float = 50.0
    default_resolution: float = 0.01  # of a power factor that is not rounded at all
    # with a solar meter, a reactive step is measured where the panels
    # produce nothing; with this, also where their production is steady
    solar_hours: bool = False
    # ... steady: it moves by at most this (W) within this long before and after the step
    pv_move_w: float = 50.0
    pv_window_s: float = 60.0


REACTIVE = ReactiveConfig()


def agree(
    a: float | None,
    b: float | None,
    u_a: float = 0.0,
    u_b: float = 0.0,
    cfg: ReactiveConfig = REACTIVE,
) -> bool:
    """Whether two reactive powers can be the same load's. True when one of
    them is not measured (None): nothing says they are not."""
    if a is None or b is None:
        return True
    return abs(a - b) <= max(cfg.tol_var, u_a + u_b, cfg.tol_share * max(abs(a), abs(b)))


def resolution_of(values: Iterable[float], default: float | None = None) -> float:
    """The resolution of a sensor: one unit of the last decimal its values
    use (a power factor in whole percent: 1; one given as 0.957: 0.001).
    The smallest gap between two values would overstate it for a sensor
    that showed few different values. ``default``: for values that use
    more than six decimals (not rounded at all)."""
    values = list(values)
    for digits in range(7):
        if all(abs(v - round(v, digits)) < 1e-9 for v in values):
            return 10.0**-digits
    return default if default is not None else 1e-6


def sign_evidence(
    pairs: Sequence[tuple[float, float]], resolution: float, cfg: ReactiveConfig = REACTIVE
) -> tuple[int, int]:
    """``(readings, against)``: the readings of ``pairs`` (``(active power,
    power factor)``, in time order, the power factor as a fraction) whose
    sign says something, and how many of them have the rarer of the two
    relations between the sign of the power factor and the sign of the
    active power (the same, or opposite). A reading says something when

    * the power factor is at least ``sign_steps`` steps of its rounding
      under 1 (at about 100 % its sign is noise);
    * the active power is at least ``sign_power_w`` (near zero, neither
      sign is known);
    * the active power has the same sign, and is that large, at the reading
      before and at the reading after: around a zero crossing the two
      sensors may be from different instants."""
    limit = 1.0 - cfg.sign_steps * resolution
    floor = cfg.sign_power_w
    same = opposite = 0
    for k in range(1, len(pairs) - 1):
        p, f = pairs[k]
        if not f or abs(f) > limit or abs(p) < floor:
            continue
        before, after = pairs[k - 1][0], pairs[k + 1][0]
        if min(before * p, after * p) <= 0 or min(abs(before), abs(after)) < floor:
            continue
        if (p > 0) == (f > 0):
            same += 1
        else:
            opposite += 1
    return same + opposite, min(same, opposite)


def sign_is_reactive(
    pairs: Sequence[tuple[float, float]], resolution: float = 0.01, cfg: ReactiveConfig = REACTIVE
) -> bool:
    """Whether the sign of a power factor is the reactive power's.

    A power factor that takes the sign of the active power (negative when
    exporting), or its opposite (a clamp the wrong way round), or none, has
    one relation to the sign of the active power, always. The sign is the
    reactive power's when both relations are seen (:func:`sign_evidence`):
    the rarer one on at least ``min_sign_readings`` readings and
    ``min_sign_share`` of those that say something. That is a house that
    is inductive at times and capacitive at others while importing, or one
    that keeps its side while it imports and while it exports. A house
    that never exports and never changes side cannot be told from a meter
    without a sign: it is not read."""
    readings, against = sign_evidence(pairs, resolution, cfg)
    return against >= max(cfg.min_sign_readings, cfg.min_sign_share * readings)


class Reactive:
    """The reactive power of the grid meter at each of its readings:
    ``q[i]`` (var, None when unknown) and its uncertainty ``hw[i]`` at
    ``ts[i]``. ``usable`` false: the sensor cannot be used (``reason``)."""

    def __init__(
        self,
        source: str,
        ts: Sequence[float] = (),
        q: Sequence[float | None] = (),
        hw: Sequence[float] = (),
        cfg: ReactiveConfig = REACTIVE,
        reason: str | None = None,
        resolution: float | None = None,
        sign: tuple[int, int] | None = None,
    ):
        self.source = source
        self.ts, self.q, self.hw = list(ts), list(q), list(hw)
        self.cfg = cfg
        self.reason = reason
        self.resolution = resolution
        # a power factor: the readings whose sign says something, and those of the rarer relation
        self.sign = sign

    @property
    def usable(self) -> bool:
        return self.reason is None

    def _side(self, i: int, j: int) -> tuple[float, float] | None:
        """``(median, uncertainty)`` of the known readings ``i..j``."""
        known = [(self.q[k], self.hw[k]) for k in range(i, j) if self.q[k] is not None]
        if len(known) < self.cfg.min_readings:
            return None
        mid = statistics.median(v for v, _ in known)
        # how well the readings give their median: their spread over sqrt(n)
        spread = ROBUST_SIGMA * statistics.median(abs(v - mid) for v, _ in known)
        return mid, statistics.median(h for _, h in known) + 1.25 * spread / math.sqrt(len(known))

    def change(self, ts: float, window_s: float, delta_w: float | None = None) -> tuple[float, float] | None:
        """``(reactive step, uncertainty)`` around ``ts``, the medians of
        ``window_s`` after and before it compared as the detector does for
        the active power; None when it is not measured (see the module).
        ``delta_w``: the active step, which allows a larger uncertainty."""
        return self.between((ts - window_s, ts - 1e-3), (ts, ts + window_s), delta_w)

    def between(
        self, before: tuple[float, float], after: tuple[float, float], delta_w: float | None = None
    ) -> tuple[float, float] | None:
        """``(change, uncertainty)`` of the reactive power from the span
        ``before`` to the span ``after`` (``(start, end)``, their medians
        compared); None when it is not measured."""
        if not self.usable:
            return None
        sides = []
        for a, b in (before, after):
            sides.append(self._side(bisect.bisect_left(self.ts, a), bisect.bisect_right(self.ts, b)))
        if sides[0] is None or sides[1] is None:
            return None
        u = sides[0][1] + sides[1][1]
        if u > max(self.cfg.max_u_var, self.cfg.max_u_share * abs(delta_w or 0.0)):
            return None
        return sides[1][0] - sides[0][0], u

    def measure(
        self, steps: Iterable[Step], window_s: float, where: Callable[[float], bool] | None = None
    ) -> int:
        """Set ``reactive`` and ``reactive_u`` on the steps whose reactive
        step is measured; how many are. ``where(ts)``: a step at ``ts`` may
        be measured (the solar hours, see the module; None: everywhere)."""
        n = 0
        for s in steps:
            if where is not None and not where(s.ts):
                continue
            found = self.change(s.ts, window_s, s.delta)
            if found is not None:
                s.reactive, s.reactive_u = found
                n += 1
        return n


class Steady:
    """Where the solar production does not move: ``Steady(points)(ts)`` is
    true when the production (``(time, W)``, one per sample) stays within
    ``pv_move_w`` during the ``pv_window_s`` before and after ``ts``."""

    def __init__(self, points: Sequence[tuple[float, float]], cfg: ReactiveConfig = REACTIVE):
        self.ts = [t for t, _ in points]
        self.v = [v for _, v in points]
        self.cfg = cfg

    def __call__(self, ts: float) -> bool:
        i = bisect.bisect_left(self.ts, ts - self.cfg.pv_window_s)
        j = bisect.bisect_right(self.ts, ts + self.cfg.pv_window_s)
        return i >= j or max(self.v[i:j]) - min(self.v[i:j]) <= self.cfg.pv_move_w


def _held(points: Sequence[tuple[float, float | None]], ts: Sequence[float], align_s: float):
    """The value of a sensor at each time of ``ts`` (sorted): its last
    reading up to ``align_s`` after it; None before its first one."""
    times = [t for t, _ in points]
    out = []
    for t in ts:
        i = bisect.bisect_right(times, t + align_s) - 1
        out.append(points[i][1] if i >= 0 else None)
    return out


def _q_of(p: float, f: float) -> float:
    """The size of the reactive power for an active power and a power factor."""
    f = min(abs(f), 1.0)
    return abs(p) * math.sqrt(max(1.0 / (f * f) - 1.0, 0.0))


def from_power_factor(
    grid: Sequence[tuple[float, float]],
    power_factor: Sequence[tuple[float, float | None]],
    cfg: ReactiveConfig = REACTIVE,
) -> Reactive:
    """The reactive power derived from the grid power (signed, W, one
    reading per sample of the analysis) and the power factor of the same
    meter (see the module for what is read from its values)."""
    known = [v for _, v in power_factor if v is not None]
    if not known:
        return Reactive(POWER_FACTOR, cfg=cfg, reason="no_reading")
    scale = 100.0 if max(abs(v) for v in known) > 1.5 else 1.0
    res = resolution_of(known, cfg.default_resolution * scale) / scale
    ts = [t for t, _ in grid]
    held = _held(power_factor, ts, cfg.align_s)
    pairs = [(p, f / scale) for (_, p), f in zip(grid, held, strict=True) if f is not None]
    evidence = sign_evidence(pairs, res, cfg)
    if not sign_is_reactive(pairs, res, cfg):
        return Reactive(POWER_FACTOR, cfg=cfg, reason="unsigned", resolution=res, sign=evidence)
    q: list[float | None] = []
    hw: list[float] = []
    for (_, p), f in zip(grid, held, strict=True):
        f = None if f is None else f / scale
        if f is None or abs(f) < res / 2:  # no power factor, or none that says anything
            q.append(None)
            hw.append(0.0)
            continue
        q.append(math.copysign(_q_of(p, f), f))
        # what half a step of the rounding moves it by, on each side
        hw.append((_q_of(p, max(abs(f) - res / 2, res / 4)) - _q_of(p, abs(f) + res / 2)) / 2)
    return Reactive(POWER_FACTOR, ts, q, hw, cfg, resolution=res, sign=evidence)


def from_reactive_power(
    grid_ts: Sequence[float],
    reactive: Sequence[tuple[float, float | None]],
    cfg: ReactiveConfig = REACTIVE,
) -> Reactive:
    """The reactive power read from its own sensor (var, signed), at the
    times of the grid readings."""
    known = [v for _, v in reactive if v is not None]
    if not known:
        return Reactive(REACTIVE_POWER, cfg=cfg, reason="no_reading")
    res = resolution_of(known)
    q = _held(reactive, grid_ts, cfg.align_s)
    return Reactive(REACTIVE_POWER, grid_ts, q, [res / 2] * len(q), cfg, resolution=res)


def of_load(step: Step) -> tuple[float, float] | None:
    """``(reactive power, uncertainty)`` of the load a step switches: the
    reactive step of an on-step, minus that of an off-step. None when it
    was not measured."""
    if step.reactive is None:
        return None
    return (step.reactive if step.delta > 0 else -step.reactive), step.reactive_u or 0.0


def of_steps(steps: Sequence[Step]) -> tuple[float, float] | None:
    """:func:`of_load` for the steps of one edge (a load that switches in
    two stages): their sum, None when one of them was not measured."""
    parts = [of_load(s) for s in steps]
    if not parts or any(p is None for p in parts):
        return None
    return sum(p[0] for p in parts), sum(p[1] for p in parts)


def same_load(on: Sequence[Step], off: Sequence[Step], cfg: ReactiveConfig = REACTIVE) -> bool:
    """Whether the on-steps and the off-steps can be one load's: their
    reactive powers agree, or one was not measured."""
    a, b = of_steps(on), of_steps(off)
    if a is None or b is None:
        return True
    return agree(a[0], b[0], a[1], b[1], cfg)


def of_use(on: Sequence[Step], off: Sequence[Step]) -> float | None:
    """The reactive power of a use from its on-steps and its off-steps: the
    mean of the two when both were measured, else the one that was."""
    known = [p[0] for p in (of_steps(on) if on else None, of_steps(off) if off else None) if p is not None]
    return statistics.fmean(known) if known else None
