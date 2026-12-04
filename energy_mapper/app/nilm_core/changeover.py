"""Changeovers (#150): one load stops and another starts within seconds.

A dishwasher ends its heating and, six seconds later, switches another
element on; a meter reporting every 15 s shows one low reading between the
two levels. The detector compares medians around each reading, so that a
single reading cannot make a step: it reports the **net** change only (a
rise of 0.7 kW where 1.5 kW stopped and 2.2 kW started), dated in the dip.
The load that stopped keeps its on-step open for ever, the one that started
has an off-step three times its on-step, and none of the three pairs.

:func:`split_changeovers` reads the dip on the readings themselves and
gives back the two steps that happened.
"""

from __future__ import annotations

import bisect
import statistics
from collections.abc import Sequence

from .steps import Step

# an on-step this long before the dip may be the load that stops in it, and
# the tolerance on its size: those of the pairing (activations.pair_steps)
MAX_ON_S = 6 * 3600.0
TOL_FRAC = 0.25
TOL_W = 60.0
# the load is steady on a side of the dip: its readings within this share of
# the step threshold around their median
STEADY = 0.5


def _steady(values: Sequence[float], level: float, threshold: float) -> bool:
    """The readings of a window stay at its level: within half the threshold."""
    return all(abs(x - level) <= STEADY * threshold for x in values)


def _dip(
    ts: Sequence[float], v: Sequence[float], k: int, threshold: float, window_s: float, merge_s: float
) -> tuple[int, int, float, float, float] | None:
    """The dip around the reading ``k``: ``(first, last, before, low, after)``.

    The readings ``first..last`` are a dip when:

    * the next reading comes less than ``merge_s`` after the first one
      (shorter than what the detector tells apart);
    * the load is steady before and after: the readings of the detector's
      window on each side, the dip left out, stay within half the threshold
      of their median, the level of that side (a pulse train, a hob
      modulating, a load starting up are not: their steps are the
      detector's);
    * every reading of the dip is at least ``threshold`` under both levels;
    * the two levels differ by ``threshold``: the same load switching off
      and on again leaves the level as it was, and nothing to split.

    The longest such run around ``k`` is the dip.
    """
    best = None
    a = k
    while a >= 1 and ts[k] - ts[a] < merge_s:
        i = bisect.bisect_left(ts, ts[a] - window_s)
        before = statistics.median(v[i:a]) if i < a else None
        if before is not None and _steady(v[i:a], before, threshold):
            b = max(a, k - 1)
            while b + 1 < len(ts) and ts[b + 1] - ts[a] < merge_s:
                j = bisect.bisect_right(ts, ts[b + 1] + window_s)
                after = statistics.median(v[b + 1 : j])
                if (
                    max(v[a : b + 1]) <= min(before, after) - threshold
                    and abs(after - before) >= threshold
                    and _steady(v[b + 1 : j], after, threshold)
                    and (best is None or b - a > best[1] - best[0])
                ):
                    best = (a, b, before, statistics.median(v[a : b + 1]), after)
                b += 1
        a -= 1
    return best


def split_changeovers(
    steps: list[Step],
    points: Sequence[tuple[float, float]],
    threshold: float,
    window_s: float,
    merge_s: float,
) -> list[Step]:
    """``steps`` (the detector's, in time order) with each changeover as the
    two steps that happened.

    For each step of the fixed thresholds, a dip is looked for in the
    readings around it (:func:`_dip`). It is a changeover when an on-step of
    the size of the fall into the dip (the pairing tolerance) came in the
    6 hours before: a load that was running stopped there. The steps the
    detector dated in the dip are then replaced by an off-step at its first
    reading (from the level before to the dip) and an on-step at the first
    reading after it (from the dip to the level after). A low reading that
    stops nothing (a meter glitch next to a real step) is left alone, as is
    everything away from such a dip: without one the steps are returned as
    they are.
    """
    if not steps or len(points) < 3:
        return steps
    ts = [p[0] for p in points]
    v = [p[1] for p in points]
    ups = [s for s in steps if s.delta > 0 and not s.low]
    found: dict[int, tuple[int, int, float, float, float]] = {}
    for s in steps:
        if s.low:
            continue
        k = bisect.bisect_left(ts, s.ts)
        if k >= len(ts) or any(ts[a] <= s.ts <= ts[b + 1] for a, b, *_ in found.values()):
            continue
        dip = _dip(ts, v, k, threshold, window_s, merge_s)
        if dip is None:
            continue
        a, _b, before, low, _after = dip
        fall = before - low
        if any(
            0 < ts[a] - u.ts <= MAX_ON_S and abs(u.delta - fall) <= max(TOL_W, TOL_FRAC * u.delta)
            for u in ups
        ):
            found[a] = dip
    if not found:
        return steps
    out = [s for s in steps if s.low or not any(ts[a] <= s.ts <= ts[b + 1] for a, b, *_ in found.values())]
    for a, b, before, low, after in found.values():
        out.append(Step(ts[a], low - before, before, low))
        out.append(Step(ts[b + 1], after - low, low, after))
    out.sort(key=lambda s: s.ts)
    return out
