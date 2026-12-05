"""Blocks of variable power (#109): a heat pump, an inverter load.

An inverter heat pump runs in blocks of one to two hours: it starts with a
ramp of 30 s to a few minutes, its power modulates while it runs, and it ends
with a step, in stages or with a ramp down. The step engine looks for steps
and pairs an on-step with an off-step of the same size, so such a block is
hardly ever a use and its energy stays unexplained.

This module looks at what the rest of the analysis left, minute by minute
(the residual load minus the switched loads, the activations, the cold
appliances and the known small uses), and finds the periods where it rises
above its level before by at least the step threshold within a few minutes
(a step or a ramp) and stays above that level by at least half the threshold
for a quarter of an hour or more; a stop of a few minutes it comes back from
(a defrost, #133) does not end it. Each one is one use: a
:class:`VariableActivation` whose power, minute by minute, is the area above
the level before (its exact energy), whatever the shape of its start, of its
plateau and of its end.

A block and midnight (#163). A day's analysis reads the hours before it (the
context) and, when it is given them, a few hours after it (``ahead``, the
look-ahead of the multi-phase cycles, #131): a block running at midnight is
found whole from either side. The day of its **start** reports it, once;
the next day finds it again in its context as a ``carried`` block, which is
that day's energy after midnight and no use of it. Its energy is not moved:
each day counts what the block drew during its own hours.

It is additive: nothing the step engine found moves (the pairs inside a
block are taken out before it is measured), only the unexplained energy
shrinks. Pure Python, standard library only; a day costs a few thousand
operations per activation.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from .activations import Activation
from .cold import Track
from .known import PROFILED, KnownLoad
from .signatures import duration_band

KIND = "variable"
GROUP = (KIND, KIND)  # (kind, band) of the signatures


@dataclass(frozen=True)
class VariableConfig:
    resolution_s: float = 60.0
    # a block starts where what is left rises by the threshold above the level
    # before within this (one step, or a ramp of a few minutes)
    rise_s: float = 300.0
    # the level before: a low quantile of what is left over this window
    before_s: float = 600.0
    before_quantile: float = 0.25
    min_before: int = 5  # known minutes needed for the level before
    # it runs while what is left (median of 3 minutes) stays above the level
    # by this share of the threshold; a dip shorter than ``max_dip_s`` does
    # not end it
    hold_share: float = 0.5
    max_dip_s: float = 120.0
    # nor does a stop of up to ``max_stop_s`` (a defrost, a changeover from
    # heating to hot water) when it then runs again for ``resume_s`` at least
    max_stop_s: float = 300.0
    resume_s: float = 300.0
    # kept when it lasts this long, with a mean excess of at least
    # ``mean_share`` x the threshold
    min_s: float = 900.0
    max_s: float = 12 * 3600.0
    mean_share: float = 1.0
    # a named variable appliance (#16) absorbs the uses within its block
    # (this margin on each side) not above this share of its highest power
    absorb_margin_s: float = 300.0
    absorb_share: float = 1.25
    # ... but not the uses of an appliance of its own (#133): a signature the
    # registry saw this many times not inside one of its blocks
    # (``variable_others``), matched as the registry does (kind, duration
    # band, power within ``own_tol``)
    own_uses: int = 3
    own_tol: float = 0.12
    # a named appliance claims first (#133): its blocks are looked for
    # before the uses its runs were paired into are taken out
    claim_first: bool = True
    # the high level of a block (its ``power_w``): this quantile of its profile
    high_quantile: float = 0.9
    # the registry clusters the blocks on their high level within this
    # relative tolerance (a heat pump modulates)
    power_tol: float = 0.5


VARIABLE = VariableConfig()


@dataclass
class VariableActivation(Activation):
    """One block of variable power: ``profile`` is its power above the level
    before, minute by minute; ``power_w`` its high level and ``duty`` the
    mean over the high level, so ``power_w x duty x duration`` is its energy
    wherever a mean power is used."""

    profile: list[float] = field(default_factory=list, repr=False)
    resolution_s: float = 60.0
    level_w: float = 0.0  # what was left before it started
    max_w: float = 0.0  # its highest minute
    variable: bool = True
    # began before the period and runs into it (#163): the day of its start
    # reports it; here it is the energy of its hours, not a use
    carried: bool = False

    def _bucket(self, ts: float) -> int:
        return int((ts - self.start) // self.resolution_s)

    def power_at(self, ts: float) -> float:
        if not self.start <= ts < self.end:
            return 0.0
        i = self._bucket(ts)
        return self.profile[i] if 0 <= i < len(self.profile) else 0.0

    def overlap_energy_wh(self, start: float, end: float) -> float:
        a, b = max(start, self.start), min(end, self.end)
        if b <= a:
            return 0.0
        res = self.resolution_s
        wh = 0.0
        for i in range(max(self._bucket(a), 0), min(self._bucket(b - 1e-6), len(self.profile) - 1) + 1):
            b0 = self.start + i * res
            wh += self.profile[i] * (min(b, b0 + res) - max(a, b0)) / 3600.0
        return wh


def _bucket_means(points: Sequence[tuple[float, float]], t0: float, n: int, res: float) -> list[float | None]:
    sums = [0.0] * n
    counts = [0] * n
    for t, v in points:
        i = int((t - t0) // res)
        if 0 <= i < n:
            sums[i] += v
            counts[i] += 1
    out: list[float | None] = []
    last = None
    for s, c in zip(sums, counts, strict=True):
        if c:
            last = s / c
        out.append(last)  # Home Assistant records on change: hold the last value
    return out


def _spread(claimed: list[float], t0: float, res: float, a: float, b: float, w: float) -> None:
    """Add ``w`` watts over ``[a, b)`` to the buckets, pro rata."""
    n = len(claimed)
    i = max(int((a - t0) // res), 0)
    while i < n:
        b0 = t0 + i * res
        if b0 >= b:
            break
        claimed[i] += w * max(0.0, min(b, b0 + res) - max(a, b0)) / res
        i += 1


def _claim_known(claimed: list[float], t0: float, res: float, k) -> None:
    """Add what a switched load explains: its run profile (#79), or its power
    over its on-periods (:meth:`.known.KnownLoad.energy_ws`, spread at once)."""
    if isinstance(k, KnownLoad) and k.mode in PROFILED:
        for a, b, w in k.profile:
            _spread(claimed, t0, res, a, b, w)
    elif isinstance(k, KnownLoad):
        for a, b in k.intervals:
            _spread(claimed, t0, res, a, b, k.power_w)
    else:
        _claim(claimed, t0, res, k, t0, t0 + len(claimed) * res, True)


def _claim(claimed: list[float], t0: float, res: float, item, start: float, end: float, known: bool) -> None:
    """Add what ``item`` explains in each bucket of ``[start, end)``."""
    n = len(claimed)
    i0 = max(int((start - t0) // res), 0)
    i1 = min(int(math.ceil((end - t0) / res)), n)
    for i in range(i0, i1):
        b0 = t0 + i * res
        if known:
            claimed[i] += item.energy_ws(b0, b0 + res) / res
        else:
            claimed[i] += item.overlap_energy_wh(b0, b0 + res) * 3600.0 / res


def _quantile(values: list[float], q: float) -> float:
    values = sorted(values)
    return values[min(int(q * (len(values) - 1) + 0.5), len(values) - 1)]


def left_over(
    points: Sequence[tuple[float, float]],
    explained: Iterable = (),
    known: Iterable = (),
    res: float = 60.0,
    base_w: float | None = None,
    later: tuple[float, Iterable] | None = None,
) -> tuple[float, list[float | None]]:
    """``(t0, values)``: what is left of the residual load in each bucket of
    ``res`` seconds from ``t0`` once the switched loads (``known``:
    ``energy_ws``) and the other uses (``explained``: ``overlap_energy_wh``,
    with ``start`` and ``end`` when they have them) are taken out.

    Never under the base load ``base_w`` (by default the 5th percentile of
    the buckets, the rule of the report's base load): a relay on whose
    thermostat is open is counted at its power while it draws nothing, and
    the curve gives it only what is there. Without the floor, the end of such
    an on-period would be a rise of its whole power.

    ``later``: ``(since, loads)``, the switched loads of the hours read after
    the period (#163): taken out from ``since`` on only, ``known`` being
    those of the period."""
    t0 = math.floor(points[0][0] / res) * res
    n = int((points[-1][0] - t0) // res) + 1
    load = _bucket_means(points, t0, n, res)
    claimed = [0.0] * n
    for k in known:
        _claim_known(claimed, t0, res, k)
    if later is not None:
        since, loads = later
        after = [0.0] * n
        for k in loads:
            _claim_known(after, t0, res, k)
        for i in range(max(int(math.ceil((since - t0) / res)), 0), n):
            claimed[i] += after[i]
    for a in explained:
        if isinstance(a, Track):  # a cold appliance: its runs, and its estimate where not followed
            for c0, c1, _ in a.cycles:
                _spread(claimed, t0, res, c0, c1, a.model.power_w)
            for c0, c1, w in a.estimated:
                _spread(claimed, t0, res, c0, c1, w)
        else:
            _claim(claimed, t0, res, a, a.start, a.end, False)
    if base_w is None:
        known_load = sorted(v for v in load if v is not None)
        base_w = known_load[int(0.05 * (len(known_load) - 1))] if known_load else 0.0
    return t0, [None if v is None else max(v - c, base_w) for v, c in zip(load, claimed, strict=True)]


def of_model(block: Activation, models: Sequence[dict], config: VariableConfig | None = None) -> dict | None:
    """The named variable appliance (#16) a block is a use of: the model
    whose power is the nearest, among those whose range holds the block's
    high level. The range is the appliance's (``range_w``, #181: from the
    lowest of its named signatures to the highest, with the tolerance), or,
    for a model without one, the tolerance of the signatures around its
    power."""
    tol = (config or VARIABLE).power_tol
    near = []
    for m in models:
        p = float(m.get("power_w") or 0)
        if p <= 0:
            continue
        lo, hi = m.get("range_w") or (p * (1 - tol), p * (1 + tol))
        if lo <= block.power_w <= hi:
            near.append((abs(block.power_w - p), m))
    return min(near, key=lambda x: x[0])[1] if near else None


def of_other(a: Activation, others: Sequence[dict], config: VariableConfig | None = None) -> dict | None:
    """The appliance of its own (``variable_others``, #133) a use is of: a
    signature of its kind and duration band whose power is within
    ``own_tol``, the registry's rule."""
    if not others:
        return None
    tol = (config or VARIABLE).own_tol
    kind, band = ("cycling", "session") if a.cycling else ("steady", duration_band(a.end - a.start))
    for o in others:
        p = float(o.get("power_w") or 0)
        same = o.get("kind") == kind and (kind == "cycling" or o.get("band") == band)
        if same and abs(a.power_w - p) <= tol * p:
            return o
    return None


def absorbable(
    activations: Sequence[Activation], others: Sequence[dict] = (), config: VariableConfig | None = None
) -> list[Activation]:
    """The uses a named variable appliance may take back: simple and cycling
    ones (not recognised cycles, small uses nor blocks) that are not those
    of an appliance of its own (:func:`of_other`)."""
    cfg = config or VARIABLE
    return [
        a
        for a in activations
        if not any(getattr(a, k, False) for k in ("multiphase", "small", "variable"))
        and of_other(a, others, cfg) is None
    ]


def _within(a: Activation, b: Activation, margin: float) -> bool:
    return b.start - margin <= a.start and a.end <= b.end + margin


def claim(
    find: Callable[[list[Activation], list[Activation]], list[Activation]],
    blocks: Sequence[Activation],
    uses: Sequence[Activation],
    later: Sequence[Activation],
    models: Sequence[dict],
    config: VariableConfig | None = None,
    others: Sequence[dict] = (),
) -> set[int]:
    """The ``id`` of the uses a named variable appliance claims before the
    pairing (#133): a run the pairing took first (a hot-water run on top of
    the heating, paired into dozens of uses of every size) leaves no block,
    or pieces of one, and a block only absorbs what lies inside it.

    ``find(uses, later)``: the blocks once these uses of the day and of the
    hours after it are taken out; ``blocks``: those found with all of them
    out (``find(uses, later)``). The **runs** are the blocks found with the
    uses the appliance may take back (:func:`absorbable`) left in the curve.
    A run is the appliance's when one of its blocks lies in it, and a use in
    it (``absorb_margin_s``, not above ``absorb_share`` x the highest of the
    named power and of the run's high level) is claimed when

    * the run is there around it **without it** (the others left in): a use
      that makes the run, or carries it on, is another appliance's (a water
      heater switched on ten minutes before the heat pump starts) or the
      whole of a run, which only its power would tell from a heater;
    * the block found once the claimed uses are back in it does not go
      **beyond** what they and the blocks it replaces covered: a pair that
      ended a block at an evening's rise would, taken back, let the block
      run on through the evening on nothing.
    """
    cfg = config or VARIABLE
    margin = cfg.absorb_margin_s
    own = [(b, m) for b in blocks if (m := of_model(b, models, cfg)) is not None]
    if not own:
        return set()
    mine = absorbable([*uses, *later], others, cfg)
    ids = {id(a) for a in mine}
    if not ids:
        return set()
    rest = [a for a in uses if id(a) not in ids], [a for a in later if id(a) not in ids]
    today = {id(a) for a in uses}

    def held(runs: Sequence[Activation], a: Activation) -> bool:
        for r in runs:
            inside = [float(m["power_w"]) for b, m in own if r.start <= b.start and b.end <= r.end]
            if inside and _within(a, r, margin) and a.power_w <= cfg.absorb_share * max(*inside, r.power_w):
                return True
        return False

    runs = find(*rest)
    claimed: set[int] = set()
    for a in mine:
        if not held(runs, a):
            continue
        alone = find([*rest[0], a], rest[1]) if id(a) in today else find(rest[0], [*rest[1], a])
        if held(alone, a):
            claimed.add(id(a))
    while claimed:
        found = find([a for a in uses if id(a) not in claimed], [a for a in later if id(a) not in claimed])
        back: set[int] = set()
        for a in mine:
            if id(a) not in claimed:
                continue
            block = next((b for b in found if _within(a, b, margin)), None)
            if block is None:
                back.add(id(a))
                continue
            spans = [(b.start, b.end) for b, _ in own if b.start < block.end and block.start < b.end]
            spans += [(x.start, x.end) for x in mine if id(x) in claimed and _within(x, block, margin)]
            first, last = min(s for s, _ in spans), max(e for _, e in spans)
            if block.start < first - margin or block.end > last + margin:
                back.add(id(a))
        if not back:
            break
        claimed -= back
    return claimed


def absorb(
    blocks: Sequence[Activation],
    activations: Sequence[Activation],
    models: Sequence[dict],
    config: VariableConfig | None = None,
    others: Sequence[dict] = (),
) -> set[int]:
    """The ``id`` of the activations a named variable appliance's blocks
    absorb (#16): simple and cycling uses (not recognised cycles, small uses
    nor blocks) lying within one of its blocks (``absorb_margin_s`` on each
    side) and not above ``absorb_share`` x the highest of its power and of
    the block's highest minute: the steps of its modulation, paired. Not
    those of an appliance of its own (``others``, #133)."""
    cfg = config or VARIABLE
    out: set[int] = set()
    for b in blocks:
        model = of_model(b, models, cfg)
        if model is None:
            continue
        top = cfg.absorb_share * max(float(model["power_w"]), getattr(b, "max_w", b.power_w))
        for a in absorbable(activations, others, cfg):
            if (
                b.start - cfg.absorb_margin_s <= a.start
                and a.end <= b.end + cfg.absorb_margin_s
                and a.power_w <= top
            ):
                out.add(id(a))
    return out


def find_blocks(
    points: Sequence[tuple[float, float]],
    threshold_w: float,
    explained: Iterable = (),
    known: Iterable = (),
    start: float | None = None,
    end: float | None = None,
    config: VariableConfig | None = None,
    base_w: float | None = None,
    ahead: tuple[Sequence[tuple[float, float]], Iterable, Iterable] | None = None,
) -> list[VariableActivation]:
    """The blocks of variable power in what the analysis left (see the
    module docstring), those overlapping ``[start, end)``; one that began
    before ``start`` is marked ``carried`` (#163).

    ``points`` is the residual load; ``explained`` the uses already found
    (activations, cold appliances, small uses); ``known`` the switched
    loads; ``base_w`` the base load (see :func:`left_over`).

    ``ahead`` (#163): ``(points, uses, loads)``, the same curve going on
    after ``end``, the uses only it has and its switched loads. A block
    running at ``end`` is then measured to its own end (the blocks that
    start after ``end`` are still the next period's).

    The candidate multi-phase cycles (#26) are not taken out: one is found
    around any heating-like use, and a recognised one is an activation."""
    cfg = config or VARIABLE
    if not points or threshold_w <= 0:
        return []
    res = cfg.resolution_s
    later = None
    if ahead is not None and end is not None:
        more, uses, loads = ahead
        last = points[-1][0]
        points = [*points, *(p for p in more if p[0] > last)]
        explained = [*explained, *uses]
        later = (end, loads)
    t0, free = left_over(points, explained, known, res, base_w, later)
    n = len(free)
    before = max(int(cfg.before_s // res), 1)
    rise = max(int(math.ceil(cfg.rise_s / res)), 1)
    dip = int(cfg.max_dip_s // res)
    stop = max(int(cfg.max_stop_s // res), dip)
    resume = max(int(math.ceil(cfg.resume_s / res)), 1)
    hold = cfg.hold_share * threshold_w

    def smooth(k: int) -> float | None:
        vals = [free[j] for j in (k - 1, k, k + 1) if 0 <= j < n and free[j] is not None]
        return statistics.median(vals) if vals else None

    def run_end(i: int, floor: float) -> int:
        """The bucket after the run from ``i``: while what is left (smoothed)
        is at least ``floor``. A short dip does not end it, nor a longer
        stop it comes back from for good."""

        def up(k: int) -> bool:
            s = smooth(k)
            return s is not None and s >= floor

        last = i
        k = i + 1
        while k < n and k - last <= stop + 1:
            # after more than a dip, only a run that lasts carries the block on
            if up(k) and (k - last <= dip + 1 or all(up(m) for m in range(k + 1, min(k + resume, n)))):
                last = k
            k += 1
        return last + 1

    out: list[VariableActivation] = []
    i = before
    while i < n:
        v = free[i]
        prior = [x for x in free[i - before : i] if x is not None]
        if v is None or len(prior) < cfg.min_before:
            i += 1
            continue
        level = _quantile(prior, cfg.before_quantile)
        if v < level + hold:
            i += 1
            continue
        # the rise: the threshold above the level within ``rise`` buckets
        top = [smooth(k) for k in range(i, min(i + rise, n))]
        if max((x for x in top if x is not None), default=-math.inf) < level + threshold_w:
            i += 1
            continue
        # the run: above the level by ``hold`` (smoothed), dips and short stops allowed
        j = run_end(i, level + hold)  # [i, j) buckets
        b0, b1 = t0 + i * res, t0 + j * res
        profile = [max((free[k] if free[k] is not None else level) - level, 0.0) for k in range(i, j)]
        mean = sum(profile) / len(profile)
        if (
            cfg.min_s <= b1 - b0 <= cfg.max_s
            and mean >= cfg.mean_share * threshold_w
            and (start is None or b1 > start)
            and (end is None or b0 < end)
        ):
            high = _quantile(profile, cfg.high_quantile)
            out.append(
                VariableActivation(
                    start=b0,
                    end=b1,
                    power_w=round(high, 1),
                    duty=round(min(mean / high, 1.0), 3) if high > 0 else 1.0,
                    profile=[round(p, 1) for p in profile],
                    resolution_s=res,
                    level_w=round(level, 1),
                    max_w=round(max(profile), 1),
                    carried=start is not None and b0 < start,
                )
            )
        i = j  # a run that is not a block is passed over as a whole
    return out
