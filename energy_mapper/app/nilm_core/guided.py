"""The guided mode's search for the stop of *one* use (#129).

The live feed closes an event with a confirmed off-step of about the size
of its switch-on (:class:`~.live.LivePairer`, the night's pairing rule).
That is the right rule for a feed nobody helps, and it misses the stop of
the appliance the user is teaching in the guided mode whenever

* the appliance is small: its switch-on (with its inrush) passed the step
  threshold, its stop does not;
* the stop comes in stages or as a ramp: no single step of that size;
* another load moved at the same time (a compressor, a relay): the step is
  larger or smaller than the tolerance of the pairing;
* the appliance settled lower than it started: the off-step is smaller than
  the on-step by more than the tolerance;
* the meter is slow: the step is confirmed minutes later.

In the guided mode more is known: which event is the appliance, the level
of the house just before it was switched on (the **baseline**), and, once
the user says "it is off", that the stop has happened. :func:`find_stop`
uses that on the readings since the switch-on:

**back to the baseline** — the level is back within a tolerance of the
baseline and stays there, and it came down into it: the stop is the first
reading of that last stretch (once the user said it is off, a load of
another size that came and went since the stop does not hide it). The size of the fall is whatever it is (an
inrush at the start, stages, a ramp, a small appliance).

**a drop of the size of the switch-on** (only once the user said it is
off) — the level is not back to the baseline (something else started or
stopped meanwhile), but it fell by about the on-step, in one step or
summed over a short window, and did not come back up to where it was (a
rise of another size after it is another load).

Without the user's word (:data:`WATCH`) only the first rule applies, with a
tight tolerance and a fall of half the on-step at least within the window.
With it (:data:`SAID_OFF`) the tolerances are wider, fewer readings are
needed after the stop (a slow meter), and only what was read up to a short
delay after the click counts. When nothing is clear, the largest lasting
drop is returned as ``best`` for the user to accept or not.

Pure: no clock, no I/O.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

BASELINE = "baseline"  # the level is back to what it was before the switch-on
DROP = "drop"  # a drop of about the size of the switch-on
SLOW_METER_S = 20.0  # from this reporting interval on, one reading less is asked for


@dataclass(frozen=True)
class StopRules:
    """How sure the search must be.

    ``back_w`` / ``back_frac``: "back to the baseline" is within
    ``max(back_w, back_frac x on-step)`` of it. ``min_frac``: the level must
    have come down by this share of the on-step at least, within
    ``spread_s``. ``lo`` / ``hi``: the bounds of a drop "of the size of the
    switch-on", as shares of it (None: that rule is off). ``readings``:
    readings needed at the new level (one less on a slow meter).
    ``own_frac``: after the stop, the level may leave the baseline and come
    back (another load, between the stop and the user's word) when that
    rise is not of the size of the on-step, within this share of it (None:
    the level must have stayed at the baseline since the stop).
    """

    back_w: float
    back_frac: float
    min_frac: float
    lo: float | None
    hi: float | None
    spread_s: float
    readings: int
    own_frac: float | None = None


# while the appliance runs and the user said nothing: only a clear return
WATCH = StopRules(back_w=30.0, back_frac=0.15, min_frac=0.5, lo=None, hi=None, spread_s=90.0, readings=3)
# the user said "it is off": the stop exists, find it
SAID_OFF = StopRules(
    back_w=40.0, back_frac=0.3, min_frac=0.2, lo=0.5, hi=1.6, spread_s=120.0, readings=2, own_frac=0.35
)
BEST_FRAC = 0.1  # the drop proposed when nothing is clear: at least this share of the on-step
BEST_W = 10.0


@dataclass(frozen=True)
class Drop:
    """A fall of the level. ``ts``: the first reading at the new level (the
    stop); ``start``: the last reading before it began; ``drop_w``:
    ``before_w - after_w``, medians of the readings around it."""

    ts: float
    start: float
    drop_w: float
    before_w: float
    after_w: float

    def to_dict(self) -> dict:
        return {
            "ts": round(self.ts, 3),
            "start": round(self.start, 3),
            "drop_w": round(self.drop_w),
            "before_w": round(self.before_w),
            "after_w": round(self.after_w),
        }


@dataclass(frozen=True)
class StopSearch:
    """What :func:`find_stop` saw. ``found``: the stop, by ``rule``
    (:data:`BASELINE` or :data:`DROP`); else ``best``: the largest lasting
    drop, if any. ``level_w``: the level at the end of what was read;
    ``readings``: how many readings since the switch-on were looked at."""

    found: Drop | None = None
    rule: str | None = None
    best: Drop | None = None
    level_w: float | None = None
    readings: int = 0


def baseline_before(
    points: Sequence[tuple[float, float]], t_on: float, window_s: float, readings: int = 3
) -> float | None:
    """The level before a switch-on dated ``t_on`` (its first reading after
    the jump): the median of the readings of the ``window_s`` before it,
    of the last ``readings`` ones when the window holds fewer."""
    before = [v for t, v in points if t < t_on]
    if not before:
        return None
    window = [v for t, v in points if t_on - window_s <= t < t_on]
    if len(window) < readings:
        window = before[-readings:]
    return statistics.median(window)


def find_stop(
    points: Sequence[tuple[float, float]],
    t_on: float,
    on_w: float,
    baseline_w: float,
    rules: StopRules = WATCH,
    until: float | None = None,
    interval_s: float | None = None,
) -> StopSearch:
    """Look for the stop of the use switched on at ``t_on`` (a step of
    ``on_w`` above ``baseline_w``) in ``points``, the ``(ts, watts)``
    readings in time order. ``until``: readings after it are ignored (the
    user said it was off by then). ``interval_s``: the meter's reporting
    interval (a slow one needs one reading less)."""
    pts = [(t, v) for t, v in points if t >= t_on and (until is None or t <= until)]
    n = len(pts)
    if n < 2 or on_w <= 0:
        return StopSearch(readings=n)
    ts = [t for t, _ in pts]
    v = [x for _, x in pts]
    slow = interval_s is not None and interval_s >= SLOW_METER_S
    k = max(1, rules.readings - 1) if slow else rules.readings
    # the level before reading i (the 3 readings before it, since the
    # switch-on) and from reading j on (k readings); None: not known yet
    before = [None] + [statistics.median(v[max(0, i - 3) : i]) for i in range(1, n)]
    after = [statistics.median(v[j : j + k]) if j + k <= n else None for j in range(n)]
    last = n - k  # the last reading whose level after is known
    level = after[last] if last >= 0 else None
    if last < 1:
        return StopSearch(level_w=level, readings=n)

    def fall(j: int) -> tuple[float, int]:
        """The largest fall that ends at reading j, begun at most
        ``spread_s`` earlier: its size and where it began."""
        best, at = float("-inf"), j
        for i in range(j, 0, -1):
            if ts[j] - ts[i] > rules.spread_s:
                break
            if before[i] - after[j] > best:
                best, at = before[i] - after[j], i
        return best, at

    def drop(j: int, i: int) -> Drop:
        return Drop(ts[j], ts[i - 1], before[i] - after[j], before[i], after[j])

    def settle(j: int, margin: float) -> int:
        """A level is a median: it can turn one reading before the fall is
        over. Move to the first reading that is down (past ``last`` when
        the readings to be sure of it are not there yet)."""
        low = after[j] + margin
        while j < n and v[j] > low:
            j += 1
        return j

    # 1. back to the baseline, to stay: the last stretch where the level
    # stays within the tolerance, and a fall into it
    tol = max(rules.back_w, rules.back_frac * on_w)
    j, x = None, last
    while x >= 1 and abs(after[x] - baseline_w) <= tol:
        j = x
        x -= 1
        if x < 1 or abs(after[x] - baseline_w) <= tol or rules.own_frac is None:
            continue
        # the level was off the baseline before: from reading a + 1 to x
        a = x
        while a >= 1 and abs(after[a] - baseline_w) > tol:
            a -= 1
        height = statistics.median(v[a + 1 : x + 1]) - baseline_w
        if a < 1 or abs(height - on_w) <= max(tol, rules.own_frac * on_w):
            break  # the appliance itself: it stopped at j
        x = a  # another load came and went after the stop: look before it
    if j is not None:
        j = settle(j, tol)
        size, i = fall(j) if j <= last else (0.0, j)
        if size >= rules.min_frac * on_w:
            return StopSearch(found=drop(j, i), rule=BASELINE, level_w=level, readings=n)

    if rules.lo is None:
        return StopSearch(level_w=level, readings=n)

    # 2. a drop of about the on-step that lasts, and else the largest
    # lasting drop, to propose. A drop ends where the level stops falling:
    # a stage of a larger fall is not one
    match, match_err, largest = None, None, None
    floor = max(BEST_W, BEST_FRAC * on_w)
    seen = None  # the fall that ended at the reading before: the same one, read again
    for j in range(1, last + 1):
        size, i = fall(j)
        if size < floor or v[j] > after[j] + 0.5 * size:
            seen = None
            continue
        again = seen is not None and abs(size - seen) <= max(5.0, 0.02 * size)
        seen = size
        if again:
            continue
        up = after[j] + size  # the level before the drop
        if any(abs(after[x] - up) <= 0.35 * size for x in range(j + 1, last + 1)):
            continue  # it came back up: a dip, or a thermostat's pause
        if largest is None or size > largest.drop_w + 1e-9:
            largest = drop(j, i)
        if rules.lo * on_w <= size <= rules.hi * on_w:
            err = abs(size - on_w)
            if match is None or err <= match_err + 1e-9:  # as close: the last one
                match, match_err = drop(j, i), err
    if match is not None:
        return StopSearch(found=match, rule=DROP, level_w=level, readings=n)
    return StopSearch(best=largest, level_w=level, readings=n)


__all__ = [
    "BASELINE",
    "DROP",
    "SAID_OFF",
    "WATCH",
    "Drop",
    "StopRules",
    "StopSearch",
    "baseline_before",
    "find_stop",
]
