"""Long small uses (#110): about 100 W for hours (television, set-top box,
desktop computer).

Such an appliance makes two low steps of the noise-adaptive threshold (#88)
hours apart, and nothing in between. Pairing each off-step with the open
on-step closest in size is not enough at that power: the steps of a cold
appliance are the same size and come every few minutes, a big load or the
solar production hides one of the two steps by day, and two unrelated steps
hours apart are easily the same size. So a long small use is not accepted
on its two steps: it is accepted on the **level** of the curve.

**The level** (:class:`Level`) is the curve the detector read, minute by
minute (the median of each minute), minus what is already explained: the
uses of the fixed thresholds made of two steps and the switched loads,
each from the size of its on-step to the size of its off-step along a
settling curve (a heating element draws less as it warms up, fast at
first: taken out at one power, a water heater leaves a slope of a hundred
watts under everything that runs with it), and the runs of the cold
appliances the curve showed (detected or completed, :mod:`.cold`). Some
minutes are *unknown*: around the steps of those uses
and loads (their edges are not known to the second), and during what
cannot be subtracted (a cycling session, a multi-phase cycle), and where
the level is under zero (#219: more was taken out than the house draws,
mostly a use made of two steps that were not one load's; no use is
followed or paired across more than ``hidden_gap_s`` of such minutes). A load
measured by its runs (an appliance followed by its state, a dishwasher or
a dryer) hides the level only in the minutes where it draws more than
``idle_w`` above its baseline: its state lasts hours, most of them at
nothing (:func:`active_spans`). What the house draws above that baseline
during the state is the load's, so a use that starts then is not seen
there, and no use is followed through a stretch of more than
``hidden_gap_s`` where the load draws (:meth:`Level.block`). The
**floor** of a stretch is a low quantile of its known minutes: what
the house draws there once the short-lived loads on top (a compressor
nothing follows, a lamp) are left out.

**Around such a stretch** (#218) a use is read on what is seen of it.
Two steps alike, one on each side, are one use when the level is raised
before the stretch and after it and comes out of it where it went in
(:func:`across_ok`). One step followed as far as the stretch is a use
whose other end is behind it when, beyond the stretch, the house is back
where it is on the other side of the step (:func:`find_stop`): it is
reported as far as it was seen, that end ``unknown``. Inside the stretch
nothing is read: a dishwasher's pump draws what a television does, for a
quarter of an hour at a time, and a heat-pump dryer moves by more than
that from one minute to the next.

**An edge** (:class:`Edge`) is a low step, or two of the same sign within
``merge_s`` with no other between them: an appliance that stops in two
stages (60 W, then 40 W half a minute later) has no off-step of the size
of its on-step, the two together are.

**A pair** of edges (:func:`pair_long`) between ``min_s`` and ``max_s``
apart, of the same size, is a long small use when

* the floor of its first half hour is above the floor of the half hour
  before it by ``raised`` of the step, and the floor of its last half hour
  above the floor of the half hour after it as much: the level goes up at
  the on-step and stays up, comes down at the off-step and stays down (an
  on-step paired with the off-step of something else fails here: the level
  after that off-step is the level before it);
* in between, the level never stays under the higher of the two outer
  floors plus that much for ``hold`` minutes in a row: followed from
  either step, the raised level reaches the other one (two unrelated steps
  hours apart fail here: the level goes back down between them). Another
  load that starts during the use only raises the level; one that stops
  during it, by as much as the step, makes the use end there: the level
  cannot tell which of the two went off;
* enough of its minutes are known.

**One step hidden** (:func:`complete`). A low step no pair took is followed
on the level: from an on-step forwards (from an off-step backwards) while
the level stays raised above the floor on the other side of the step. Where
it has been back down for ``hold`` minutes, the use has ended, and the end
is the last minute it was seen raised: *where the raised level stops*. It
is kept when everything below holds, else nothing is reported (missing a
use is preferred to inventing one):

* it lasted at least ``min_s`` and at most ``max_s``;
* the stop is known within ``hidden_gap_s``: the last raised minute and the
  first minute back down are no further apart (in between, the minutes are
  unknown: the big load that hides the step). With ``open_end`` (off by
  default) a use whose other end is lost in a longer unknown stretch, a
  cooking session, is kept as far as it was seen, that end ``unknown``:
  it is a real load, but half of a use, and nothing then checks that the
  house came back to where it was;
* past the stop, the floor is back within ``back`` of the step of the floor
  before the use: the house returned to where it was, by about the step;
* enough of its minutes are known.

Each end of a use says how it was found, as the runs of the cold appliances
do: ``detected`` (a step, or two) or ``level``; the use is ``detected`` (two steps)
or ``completed`` (one step and the level).

**The end of the day** (#220). A day is analysed on its curve up to
midnight, with three hours of context before it: a use still on at
midnight has no off-step there, and its level never comes back down. The
day of its start now finds it whole, on the hours read after the day (the
look-ahead of the multi-phase cycles, #131): the search above is made a
second time on the level of the curve going on through those hours
(:func:`late_uses`), for the uses still on at the end of the day only,
from their on-step. What the day found on its own curve stays as it is. The next day finds the use
again in its context: there it is ``carried`` (:func:`carried`), its
energy and no use. A use whose on-step was not seen, followed back from
an off-step after midnight, is the use of the day of that step, as
before; so is one that ends after the hours read (:func:`ends_by`).

**Signatures.** A long small use is first only listed (``small_uses`` of
the report, ``long``). Those of the stored days that come back at the same
power on several days become a signature of kind ``small`` in the registry
(:mod:`.registry`), which gives it back to the daily analysis
(``AnalysisConfig.small_models``): from then on the uses of that power are
activations of that signature (``small`` in ``activations``), with their
energy in the curve, and can be named and made an appliance like the
others. A one-off stays in the list.

**What was tried and left out.** Taking the detected steps of other loads
out of the level that is followed (so that a lamp switched off does not
end a television's use) removes one edge of a use and keeps the other
whenever a step is two loads at once, and then follows a level that never
existed; and taking the detector's own reading just after an off-step for
the floor accepts an appliance that drops out for a minute as the end of
a use. Both made more uses and no better ones on a real house.

Pure and standard library only. Nightly only, behind the adaptive
threshold.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from . import reactive as rx
from .activations import Activation
from .steps import Step

KIND = "small"
BAND = "small"
GROUP = (KIND, BAND)
DETECTED, COMPLETED, LEVEL, OPEN = "detected", "completed", "level", "unknown"


@dataclass(frozen=True)
class SmallConfig:
    min_s: float = 1800.0  # a long small use lasts at least this
    max_s: float = 8 * 3600.0  # ... and at most this
    # its two steps are the same size within this
    pair_tol: float = 0.25
    pair_tol_w: float = 20.0
    bucket_s: float = 60.0  # the level: one median per bucket
    ref_s: float = 1800.0  # the stretch a floor is measured on, outside and inside a use
    guard_s: float = 60.0  # left out on each side of a step: the detector's windows
    floor_q: float = 0.2  # the floor of a stretch: this quantile of its known minutes
    raised: float = 0.6  # the floor is raised by this share of the step, at least
    back: float = 0.4  # one step hidden: past the stop, the floor is back within this share
    # the raised level has stopped once it is back down for this many known minutes in a row
    hold: int = 3
    hidden_gap_s: float = 900.0  # ... the stop being known within this
    min_ref: int = 5  # known minutes a floor needs
    min_cover: float = 0.5  # share of the minutes of a use that must be known
    # a load measured by its runs (a connected appliance followed by its state) hides the
    # level only in the minutes where it draws more than this above its baseline: under
    # the smallest step the adaptive threshold keeps. None: during its whole runs
    idle_w: float | None = 30.0
    # the level is unknown in the minutes where it is under zero by more than this (#219):
    # more was taken out than the house draws, and what is left is not a floor. None: read
    over_w: float | None = 50.0
    # where it draws for longer than ``hidden_gap_s`` no use is followed, but one may be
    # read on the two sides of such a stretch (#218). Two steps are one use across it when
    # the level is seen raised on both sides (``across_ok``) and the steps are the same
    # size within this share of the usual tolerance: the level says less, the steps must
    # say more. None: never
    across_tol: float | None = 0.5
    # one step followed as far as such a stretch is a use whose other end is behind it
    # when, beyond the stretch, the house is back where it is on the other side of the step
    hidden_end: bool = True
    mask_margin_s: float = 60.0  # unknown around a step of the fixed thresholds or of a switched load
    # the steps of these runs of the cold appliances are theirs: not paired here
    cold_steps: tuple[str, ...] = (DETECTED, COMPLETED)
    # two long small uses are the same one: this share of each in common, powers within
    same_overlap: float = 0.5
    same_power: float = 0.3
    # the level: a load of the fixed thresholds is taken out from its on-step to its off-step
    ramp: bool = True
    settle_s: float = 1500.0  # ... settling with this time constant (0: a straight line)
    merge_s: float = 60.0  # two low steps of the same sign this close are one edge too (0: never)
    # a use whose other end is in unknown minutes is kept as far as it was seen (off: it is dropped)
    open_end: bool = False
    # a use is a known signature's (``small_models``): its power within this of the signature's
    model_tol: float = 0.12

    def same_size(self, on_w: float, off_w: float, share: float = 1.0) -> bool:
        return abs(on_w - off_w) <= share * max(self.pair_tol_w, self.pair_tol * on_w)


SMALL = SmallConfig()


def _quantile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[int(q * (len(ordered) - 1))]


class Level:
    """The level of the curve, one value per bucket: the median of the
    readings of the bucket, minus ``minus(ts)`` (what is already explained
    and can be subtracted); None in the buckets without a reading, in
    those ``masks`` (``(start, end)`` spans) touch, and in those where the
    level is under ``-over_w`` (:meth:`_hide_negative`)."""

    def __init__(
        self,
        points: Sequence[tuple[float, float]],
        masks: Iterable[tuple[float, float]] = (),
        minus=None,
        bucket_s: float = 60.0,
        over_w: float | None = None,
    ):
        self.bucket_s = bucket_s
        self.blocked: list[bool] | None = None  # see :meth:`block`
        self.barred: set[int] = set()  # ... those nothing is read around either
        self.t0 = points[0][0] if points else 0.0
        n = int((points[-1][0] - self.t0) // bucket_s) + 1 if points else 0
        groups: list[list[float]] = [[] for _ in range(n)]
        for t, v in points:
            groups[int((t - self.t0) // bucket_s)].append(v - (minus(t) if minus else 0.0))
        self.values: list[float | None] = [statistics.median(g) if g else None for g in groups]
        # the buckets clearly under zero (:meth:`_hide_negative`), by index
        self.under: list[int] = self._hide_negative(over_w) if over_w is not None else []
        for a, b in masks:
            self.mask(a, b)

    def mask(self, start: float, end: float) -> None:
        """The level is unknown in the buckets ``[start, end]`` touches."""
        for k in range(max(self.index(start), 0), min(self.index(end), len(self.values) - 1) + 1):
            self.values[k] = None

    def _hide_negative(self, over_w: float) -> list[int]:
        """Make unknown the buckets where the level is under ``-over_w``,
        and those under zero that follow one another up to them: a house
        draws nothing under zero, so more was taken out there than it drew
        (a use made of two steps that were not one load's, a relay closed
        on a load that had not started, a sub-meter ahead of the grid
        meter), by how much is not known, and the level is not a floor to
        compare anything with (#219). Returns the buckets under
        ``-over_w``."""
        values = self.values
        under = [k for k, v in enumerate(values) if v is not None and v < -over_w]
        hidden = set(under)
        for k in under:
            for step in (-1, 1):
                j = k + step
                while 0 <= j < len(values) and values[j] is not None and values[j] < 0 and j not in hidden:
                    hidden.add(j)
                    j += step
        for k in hidden:
            values[k] = None
        return under

    def __len__(self) -> int:
        return len(self.values)

    def block(self, start: float, end: float, around: bool = True) -> None:
        """No use may be followed or paired across ``[start, end]``.
        ``around`` false: nor read around it (:meth:`bars`)."""
        if self.blocked is None:
            self.blocked = [False] * len(self.values)
        for k in range(max(self.index(start), 0), min(self.index(end), len(self.values) - 1) + 1):
            self.blocked[k] = True
            if not around:
                self.barred.add(k)

    def bars(self, i: int, j: int) -> bool:
        """Whether the blocked buckets ``[i, j)`` hold one a use is not read
        around (#219): the level under zero. A connected appliance hides
        what the house does behind a load that is known, and what is seen
        on its two sides can vouch for a use (#218); where the level is
        under zero, what was taken out is wrong by an amount, and over a
        span, that nothing gives, and the minutes beside it are as
        likely off as it is."""
        return any(k in self.barred for k in range(i, j))

    def crosses(self, start: float, end: float) -> bool:
        """Whether ``[start, end]`` holds a blocked bucket."""
        if self.blocked is None:
            return False
        return any(self.blocked[max(self.index(start), 0) : max(self.index(end) + 1, 0)])

    def hidden(self, start: float, end: float) -> list[tuple[int, int]]:
        """The stretches of blocked buckets ``[i, j)`` that ``[start, end]``
        holds or touches, each one whole."""
        if self.blocked is None:
            return []
        n = len(self.blocked)
        out: list[tuple[int, int]] = []
        k = max(self.index(start), 0)
        last = min(self.index(end), n - 1)
        while k <= last:
            if not self.blocked[k]:
                k += 1
                continue
            i = j = k
            while i > 0 and self.blocked[i - 1]:
                i -= 1
            while j < n and self.blocked[j]:
                j += 1
            out.append((i, j))
            k = j
        return out

    def index(self, ts: float) -> int:
        return int((ts - self.t0) // self.bucket_s)

    def start(self, k: int) -> float:
        return self.t0 + k * self.bucket_s

    def known(self, start: float, end: float) -> list[float]:
        """The known values of the buckets wholly within ``[start, end]``."""
        i = max(-int(-(start - self.t0) // self.bucket_s), 0)  # ceil
        j = min(int((end - self.t0) // self.bucket_s), len(self.values))
        return [v for v in self.values[i:j] if v is not None]

    def buckets(self, start: float, end: float) -> int:
        """How many buckets lie wholly within ``[start, end]``."""
        i = max(-int(-(start - self.t0) // self.bucket_s), 0)
        j = min(int((end - self.t0) // self.bucket_s), len(self.values))
        return max(j - i, 0)

    def floor(self, start: float, end: float, q: float, min_known: int) -> float | None:
        values = self.known(start, end)
        return _quantile(values, q) if len(values) >= min_known else None


def _steady(a: Activation) -> bool:
    """A use of the fixed thresholds that is one on-step and one off-step:
    its power can be taken out of the level."""
    return not a.cycling and not getattr(a, "multiphase", False)


def active_spans(
    profile: Iterable[tuple[float, float, float]], idle_w: float, bucket_s: float = 60.0
) -> list[tuple[float, float]]:
    """When a load measured by its runs draws something: the minutes whose
    median power above its baseline (``profile``: ``(start, end, power)``,
    one segment per reading) is over ``idle_w``, the neighbouring ones
    joined. The other minutes of its runs are those where it idles (the
    drying of a dishwasher, a pause between two phases)."""
    buckets: dict[int, list[float]] = {}
    for a, _, w in profile:
        buckets.setdefault(int(a // bucket_s), []).append(w)
    active = sorted(k for k, v in buckets.items() if statistics.median(v) > idle_w)
    out: list[tuple[float, float]] = []
    for k in active:
        if out and k * bucket_s <= out[-1][1]:
            out[-1] = (out[-1][0], (k + 1) * bucket_s)
        else:
            out.append((k * bucket_s, (k + 1) * bucket_s))
    return out


def masks_of(
    acts: Iterable[Activation],
    known: Iterable,
    margin_s: float,
    idle_w: float | None = None,
    bucket_s: float = 60.0,
) -> list[tuple[float, float]]:
    """When the level is unknown: around the two steps of a use of the
    fixed thresholds and around the transitions of a switched load (their
    power in between is subtracted, :func:`explained_power`); during a
    cycling session, each burst of a burst series and a multi-phase cycle,
    whose power at a given minute is not known well enough; while a load
    measured by its runs draws more than ``idle_w`` above its baseline
    (:func:`active_spans`; None: during its whole runs)."""
    out: list[tuple[float, float]] = []

    def edges(a: float, b: float) -> None:
        out.extend([(a - margin_s, a + margin_s), (b - margin_s, b + margin_s)])

    for a in acts:
        if _steady(a):
            edges(a.start, a.end)
        elif a.cycling and a.blocks:
            out += [(s - margin_s, e + margin_s) for s, e in zip(*a.on_periods(), strict=True)]
        else:
            out.append((a.start - margin_s, a.end + margin_s))
    for k in known:
        if getattr(k, "profile", None):
            if idle_w is None:
                out += [(s - margin_s, e + margin_s) for s, e in k.intervals]
            else:
                out += [(s - margin_s, e + margin_s) for s, e in active_spans(k.profile, idle_w, bucket_s)]
        elif getattr(k, "power_w", 0) > 0:
            for s, e in k.intervals:
                edges(s, e)
    return out


def explained_power(
    acts: Iterable[Activation],
    known: Iterable,
    tracks: Iterable,
    steps: Iterable[Step] = (),
    ramp: bool = True,
) -> list[tuple[float, float, float, float]]:
    """``(start, end, power at the start, power at the end)`` of what is
    taken out of the level, each one linear in between.

    * The uses of the fixed thresholds made of two steps, from the size of
      their on-step to the size of their off-step: the level is continuous
      at both, and what else changed during the use shows as a slope (an
      on-step of 2.1 kW closed by an off-step of 2 kW leaves the level
      100 W higher at the end: something of 100 W started behind it).
    * The switched loads, each run from the step ``steps`` has at its start
      to the one at its end (a water heater draws less when it stops than
      when it starts), else at their measured power.
    * The runs of the cold appliances the curve showed (detected or
      completed). A run that was placed or filled is where the model
      expects it, not where the curve has it: subtracting it would dig a
      hole in the level.

    ``ramp`` false: each one at a single power (the on-step, the measured
    power)."""
    out = []
    for a in acts:
        if _steady(a):
            on = a.steps[0].delta if a.steps and a.steps[0].delta > 0 else a.power_w
            off = -a.steps[-1].delta if ramp and len(a.steps) > 1 and a.steps[-1].delta < 0 else on
            out.append((a.start, a.end, on, off))
    steps = list(steps)
    for k in known:
        if getattr(k, "profile", None) or getattr(k, "power_w", 0) <= 0:
            continue
        mine = sorted(
            (s.ts, abs(s.delta))
            for s in steps
            if s.explained_by in (k.name, k.entity_id) and abs(s.delta) >= 0.5 * k.power_w
        )
        for start, end in k.intervals:
            out.append(
                (start, end, _size_at(mine, start, k.power_w, ramp), _size_at(mine, end, k.power_w, ramp))
            )
    for t in tracks:
        out += [
            (a, b, t.model.power_w, t.model.power_w) for a, b, how in t.cycles if how in (DETECTED, COMPLETED)
        ]
    out.sort()
    return out


def _size_at(sizes: Sequence[tuple[float, float]], ts: float, default: float, ramp: bool) -> float:
    """The size of the step of ``sizes`` (``(time, size)``, sorted) within a
    minute of ``ts``, the closest; ``default`` without one."""
    if not ramp:
        return default
    i = bisect.bisect_left(sizes, (ts,))
    near = [sizes[j] for j in (i - 1, i) if 0 <= j < len(sizes) and abs(sizes[j][0] - ts) <= 60.0]
    best = min(near, key=lambda m: abs(m[0] - ts)) if near else None
    return best[1] if best else default


class _Runs:
    """The summed power of ``(start, end, power at the start, power at the
    end)`` runs at a time."""

    def __init__(self, runs: Sequence[tuple[float, float, float, float]], settle_s: float = 0.0):
        self.settle_s = settle_s
        self.runs = sorted(runs)
        self.starts = [r[0] for r in self.runs]
        self.longest = max((r[1] - r[0] for r in self.runs), default=0.0)

    def __call__(self, ts: float) -> float:
        i = bisect.bisect_right(self.starts, ts)
        j = bisect.bisect_left(self.starts, ts - self.longest)
        return sum(self.power(r, ts) for r in self.runs[j:i] if r[0] <= ts < r[1])

    def power(self, run: tuple[float, float, float, float], ts: float) -> float:
        """From the power at the start to the power at the end: settling
        with the time constant ``settle_s`` (a heating element draws less
        as it warms up, fast at first), a straight line without one or for
        a run much shorter than it."""
        a, b, w0, w1 = run
        if w0 == w1 or b <= a:
            return w1
        x, d = ts - a, b - a
        if self.settle_s <= 0 or d < 0.05 * self.settle_s:
            return w0 + (w1 - w0) * x / d
        last = math.exp(-d / self.settle_s)
        return w1 + (w0 - w1) * (math.exp(-x / self.settle_s) - last) / (1 - last)


def level_of(
    points: Sequence[tuple[float, float]],
    acts: Iterable[Activation] = (),
    known: Iterable = (),
    tracks: Iterable = (),
    cfg: SmallConfig = SMALL,
    steps: Iterable[Step] = (),
) -> Level:
    """The level the long small uses are judged on (see the module)."""
    acts = list(acts)
    known = list(known)
    runs = _Runs(explained_power(acts, known, tracks, steps, cfg.ramp), cfg.settle_s)
    masks = masks_of(acts, known, cfg.mask_margin_s, cfg.idle_w, cfg.bucket_s)
    level = Level(points, masks, runs if runs.runs else None, cfg.bucket_s, cfg.over_w)
    # where the level was under zero for longer than the stop of a use may stay unknown,
    # what the house did is not known: no use is followed, nor paired, across, and none
    # is read around it either (#219)
    for i, j in _clusters(level.under, int(cfg.hidden_gap_s // cfg.bucket_s)):
        level.block(level.start(i), level.start(j), around=False)
    if cfg.idle_w is not None:
        # what a load measured by its runs hides for longer than the stop of a
        # use may stay unknown: no use is followed through it (around it:
        # ``across_ok``, ``_ends_hidden``)
        for k in known:
            for a, b in active_spans(getattr(k, "profile", None) or (), cfg.idle_w, cfg.bucket_s):
                if b - a > cfg.hidden_gap_s:
                    level.block(a, b)
    return level


def _clusters(buckets: Sequence[int], gap: int) -> list[tuple[int, int]]:
    """``(first, last)`` of the groups of ``buckets`` (sorted indices) that
    hold more than ``gap`` of them, two of a group being at most ``gap``
    apart."""
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(buckets):
        j = i
        while j + 1 < len(buckets) and buckets[j + 1] - buckets[j] <= gap:
            j += 1
        if j - i + 1 > gap:
            out.append((buckets[i], buckets[j]))
        i = j + 1
    return out


# ---------------------------------------------------------------------------
# edges: one low step, or two of the same sign a few seconds apart
# ---------------------------------------------------------------------------
@dataclass
class Edge:
    """Where a use may start or stop: one low step, or two of the same
    sign within ``merge_s`` with nothing between them (an appliance that
    stops in two stages, or with others of the same remote control)."""

    steps: list[Step]

    @property
    def delta(self) -> float:
        return sum(s.delta for s in self.steps)

    @property
    def size(self) -> float:
        return abs(self.delta)

    @property
    def first(self) -> float:
        return self.steps[0].ts

    @property
    def last(self) -> float:
        return self.steps[-1].ts

    @property
    def used(self) -> bool:
        return any(s.used for s in self.steps)

    def take(self) -> None:
        for s in self.steps:
            s.used = True


def edges_of(steps: Sequence[Step], cfg: SmallConfig = SMALL) -> list[Edge]:
    """Every edge ``steps`` (free low steps, in time order) can make: each
    step alone, and each two neighbours of the same sign within ``merge_s``."""
    out = [Edge([s]) for s in steps]
    for a, b in pairwise(steps):
        if (a.delta > 0) == (b.delta > 0) and b.ts - a.ts <= cfg.merge_s:
            out.append(Edge([a, b]))
    out.sort(key=lambda e: (e.first, len(e.steps)))
    return out


# ---------------------------------------------------------------------------
# two steps
# ---------------------------------------------------------------------------
def _stays_up(level: Level, start: float, end: float, bar: float, hold: int) -> bool:
    """Whether the level never stays under ``bar`` for ``hold`` known
    buckets in a row within ``[start, end]``."""
    down = 0
    for v in level.values[max(level.index(start) + 1, 0) : max(level.index(end), 0)]:
        if v is None:
            continue
        down = down + 1 if v < bar else 0
        if down >= hold:
            return False
    return True


def across_ok(
    level: Level,
    start: float,
    end: float,
    power_w: float,
    cfg: SmallConfig = SMALL,
    span: tuple[float, float] | None = None,
) -> bool:
    """Whether the level supports a use of ``power_w`` from ``start`` to
    ``end`` that runs across one stretch no use is followed across
    (:meth:`Level.block`, #218). What the level did in the stretch is not
    known, so the use must be seen going into it and coming out of it:

    * the stretch lies between the two steps, and the known minutes on its
      two sides are ``min_cover`` of the use (the stretch counted): a use
      is not mostly what nobody saw;
    * the floor of the minutes after the on-step (those before the
      stretch, ``ref_s`` at most) is above the floor before the use by
      ``raised`` of the step, and the floor of the minutes before the
      off-step (those after the stretch) above the floor after the use as
      much, as for any pair;
    * the house did not change by more than ``back`` of the step behind
      the stretch: the floor it comes out at against the floor it goes in
      at (``ref_s`` on each side, inside the use). More than that, and the
      use itself may have stopped there;
    * that change left out, the level never stays under the higher of the
      two outer floors plus ``raised`` of the step: the rule of any pair,
      where only what the load that hides the stretch may have covered is
      forgiven. Each side held against the floor on its own side alone,
      an evening's level is above the night's floor for hours, and the
      off-step of one use pairs with an on-step six hours before it.

    One stretch only: between two of them, neither step vouches for the
    level."""
    g = cfg.guard_s
    first, last = span or (start, end)
    spans = level.hidden(first, last)
    if len(spans) != 1 or level.bars(*spans[0]):
        return False
    left, right = level.start(spans[0][0]), level.start(spans[0][1])  # the stretch, in time
    if not (start + g < left and right < end - g):
        return False  # a step of the use is in the stretch
    seen = len(level.known(start + g, left)) + len(level.known(right, end - g))
    total = level.buckets(start + g, end - g)
    if total <= 0 or seen < max(cfg.min_ref, cfg.min_cover * total):
        return False
    q, n = cfg.floor_q, cfg.min_ref
    before = level.floor(first - g - cfg.ref_s, first - g, q, n)
    after = level.floor(last + g, last + g + cfg.ref_s, q, n)
    head = level.floor(start + g, min(start + g + cfg.ref_s, left), q, n)
    tail = level.floor(max(end - g - cfg.ref_s, right), end - g, q, n)
    entry = level.floor(max(left - cfg.ref_s, start + g), left, q, n)
    leave = level.floor(right, min(right + cfg.ref_s, end - g), q, n)
    if None in (before, after, head, tail, entry, leave):
        return False
    need = cfg.raised * power_w
    shift = leave - entry  # what the house changed by behind the stretch
    return (
        head - before >= need
        and tail - after >= need
        and abs(shift) <= cfg.back * power_w
        and _stays_up(level, start + g, left, max(before, after - shift) + need, cfg.hold)
        and _stays_up(level, right - level.bucket_s, end - g, max(before + shift, after) + need, cfg.hold)
    )


def pair_ok(
    level: Level,
    start: float,
    end: float,
    power_w: float,
    cfg: SmallConfig = SMALL,
    span: tuple[float, float] | None = None,
    across: bool = False,
) -> bool:
    """Whether the level supports a use of ``power_w`` from ``start`` to
    ``end`` (see the module: raised at both ends, and never back down in
    between). ``span``: the outer times of its two edges, when they are
    made of two steps (``start`` and ``end`` are then the inner ones).
    ``across``: the use may run across a stretch where a connected
    appliance draws (:func:`across_ok`, #218); else such a use is refused."""
    g = cfg.guard_s
    first, last = span or (start, end)
    if level.crosses(first, last):
        # a connected appliance drew in between: what the level did then is not known
        return across and across_ok(level, start, end, power_w, cfg, span)
    inside = level.known(start + g, end - g)
    total = level.buckets(start + g, end - g)
    if total <= 0 or len(inside) < max(cfg.min_ref, cfg.min_cover * total):
        return False
    before = level.floor(first - g - cfg.ref_s, first - g, cfg.floor_q, cfg.min_ref)
    after = level.floor(last + g, last + g + cfg.ref_s, cfg.floor_q, cfg.min_ref)
    if before is None or after is None:
        return False
    part = min(cfg.ref_s, (end - start) / 2)
    head = level.floor(start + g, start + g + part, cfg.floor_q, cfg.min_ref)
    tail = level.floor(end - g - part, end - g, cfg.floor_q, cfg.min_ref)
    if head is None or tail is None:
        return False
    need = cfg.raised * power_w
    return (
        head - before >= need
        and tail - after >= need
        # followed from each of its steps, the raised level reaches the other one
        and _stays_up(level, start + g, end - g, max(before, after) + need, cfg.hold)
    )


def _use(start: float, end: float, power_w: float, on: Edge | None, off: Edge | None, ends) -> Activation:
    steps = [*(on.steps if on else ()), *(off.steps if off else ())]
    size = (on or off).size, (off or on).size
    return Activation(
        start=start,
        end=end,
        power_w=round(power_w, 1),
        steps=steps,
        small=True,
        ends=ends,
        sizes=size,
        reactive=rx.of_use(on.steps if on else (), off.steps if off else ()),
    )


def _same(a: Activation, b: Activation, cfg: SmallConfig) -> bool:
    """The same raised level seen twice: each covers ``same_overlap`` of
    the other, at about the same power (a shorter use during a longer one
    is another use)."""
    shared = min(a.end, b.end) - max(a.start, b.start)
    return shared >= cfg.same_overlap * max(a.duration_s, b.duration_s) and abs(
        a.power_w - b.power_w
    ) <= cfg.same_power * max(a.power_w, b.power_w)


def pair_long(
    edges: Sequence[Edge],
    level: Level,
    cfg: SmallConfig = SMALL,
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
    taken: Sequence[Activation] = (),
    window: tuple[float, float, float] | None = None,
) -> list[Activation]:
    """The long small uses two of ``edges`` make: every pair of an on-edge
    and a later off-edge of the same size, ``min_s`` to ``max_s`` apart,
    that the level supports, and whose reactive steps do not say they are
    two different loads (#112, :func:`.reactive.same_load`). The shortest first: where two share a step, or
    are the same raised level seen twice (the steps of a compressor nothing
    follows, just before the on-step and just after the off-step, are a
    pair too), the shorter one is the one that says the least beyond what
    the level shows. Their steps are ``used``. Not those that are one of
    ``taken`` (the uses of the taught appliances, found first).
    ``window``: only the uses :func:`_within` it."""
    ups = [e for e in edges if e.delta > 0 and (window is None or e.first < window[1])]
    downs = sorted(
        (e for e in edges if e.delta < 0 and (window is None or window[0] < e.last <= window[2])),
        key=lambda e: e.first,
    )
    down_ts = [e.first for e in downs]
    found: list[tuple[bool, float, float, int, Edge, Edge]] = []
    for u in ups:
        a = bisect.bisect_left(down_ts, u.last + cfg.min_s)
        b = bisect.bisect_right(down_ts, u.last + cfg.max_s)
        for d in downs[a:b]:
            if not cfg.same_size(u.size, d.size) or not rx.same_load(u.steps, d.steps, rcfg):
                continue
            power = (u.size + d.size) / 2
            # across a stretch a connected appliance hides, only two steps that are alike
            across = cfg.across_tol is not None and cfg.same_size(u.size, d.size, cfg.across_tol)
            if pair_ok(level, u.last, d.first, power, cfg, (u.first, d.last), across):
                merged = len(u.steps) + len(d.steps) > 2
                found.append((merged, d.first - u.last, abs(u.size - d.size) / power, len(found), u, d))
    out: list[Activation] = []
    # the pairs of two single steps first: an edge of two steps is for what they leave
    for _, _, _, _, u, d in sorted(found, key=lambda f: f[:4]):
        if u.used or d.used:
            continue
        use = _use(u.first, d.last, (u.size + d.size) / 2, u, d, (DETECTED, DETECTED))
        if any(_same(use, other, cfg) for other in [*taken, *out]):
            continue
        u.take()
        d.take()
        out.append(use)
    out.sort(key=lambda a: a.start)
    return out


# ---------------------------------------------------------------------------
# one step
# ---------------------------------------------------------------------------
def find_stop(
    level: Level,
    ts: float,
    power_w: float,
    forward: bool,
    cfg: SmallConfig = SMALL,
    near: float | None = None,
) -> tuple[float, str] | None:
    """Where the level raised by a step of ``power_w`` at ``ts`` stops:
    walking forwards from an on-step (backwards from an off-step), the last
    minute it is seen raised, and how that end is known: ``level`` (it
    stays back down after it) or ``unknown``: the walk reached a stretch
    no use is followed across with the house back where it was beyond it
    (:func:`_ends_hidden`, #218), or, with ``open_end``, the level is not
    known for longer than ``hidden_gap_s`` beyond that minute. None
    when the use cannot be kept (see the module). ``near``: the floor on
    the other side of the step when the caller knows it better than the
    level there (a taught appliance, :mod:`.taught`)."""
    g = cfg.guard_s
    beside = level.known(ts - g - cfg.ref_s, ts - g) if forward else level.known(ts + g, ts + g + cfg.ref_s)
    if near is not None:
        beside = []  # the caller's floor: nothing to check it against
    elif len(beside) >= cfg.min_ref:
        near = _quantile(beside, cfg.floor_q)
    else:
        return None
    bar = near + cfg.raised * power_w
    step = 1 if forward else -1
    k = level.index(ts + g) + 1 if forward else level.index(ts - g) - 1
    last = level.index(ts + (cfg.max_s if forward else -cfg.max_s))
    raised_at: int | None = None  # the last bucket seen raised
    down: list[int] = []  # the buckets back down since
    known = 0
    hidden = False  # the walk reached a stretch no use is followed across
    while 0 <= k < len(level) and (k <= last if forward else k >= last):
        if level.blocked is not None and level.blocked[k]:
            hidden = True
            break
        v = level.values[k]
        if v is not None:
            if v >= bar:
                raised_at, down = k, []
                known += 1
            else:
                down.append(k)
                if len(down) >= cfg.hold:
                    break
        k += step
    else:
        return None  # still raised at the end of the curve, or for too long: not a use that ended
    if raised_at is None:
        return None
    # the edge of the last raised bucket that faces the stop
    stop = level.start(raised_at + 1) if forward else level.start(raised_at)
    duration = abs(stop - ts)
    total = abs(raised_at - level.index(ts)) or 1
    if not cfg.min_s <= duration <= cfg.max_s or known < max(cfg.min_ref, cfg.min_cover * total):
        return None
    if hidden:
        # the minutes right beside the step, on its other side
        close = beside[-cfg.min_ref :] if forward else beside[: cfg.min_ref]
        seen = _ends_hidden(level, k, stop, near, close, power_w, forward, cfg)
        return (stop, OPEN) if seen or cfg.open_end else None
    first_down = level.start(down[0]) if forward else level.start(down[0] + 1)
    if abs(first_down - stop) > cfg.hidden_gap_s:
        # the other end is somewhere in minutes that are not known: with
        # ``open_end`` the use is kept as far as it was seen
        return (stop, OPEN) if cfg.open_end else None
    if forward:
        far = level.floor(first_down, first_down + cfg.ref_s, cfg.floor_q, cfg.min_ref)
    else:
        far = level.floor(first_down - cfg.ref_s, first_down, cfg.floor_q, cfg.min_ref)
    if far is None or abs(far - near) > cfg.back * power_w:
        return None
    return stop, LEVEL


def _ends_hidden(
    level: Level,
    k: int,
    stop: float,
    near: float,
    close: Sequence[float],
    power_w: float,
    forward: bool,
    cfg: SmallConfig,
) -> bool:
    """Whether a use followed from a step as far as the blocked bucket
    ``k`` has its other end in that stretch (#218):

    * it was seen raised up to the stretch: ``stop``, its last raised
      minute, is within ``hidden_gap_s`` of it;
    * beyond the stretch the floor is back within ``back`` of the step of
      ``near``, the floor on the other side of the step: the house is where
      it was, by about the step, so what raised it started (or stopped)
      while the load that hides the stretch drew. With a floor that is
      still raised there, the use goes on past the stretch, and only its
      other step can say how far (:func:`across_ok`);
    * the level is at ``near`` right beside the step (``close``, its first
      known minutes there, when ``near`` was read on them): a floor reached
      a quarter of an hour after the step is another load stopping, and
      the step one of a short use that rode on a longer one. Nothing else
      vouches for this use at its hidden end, so its step must be its own."""
    if not cfg.hidden_end:
        return False
    i, j = level.hidden(level.start(k), level.start(k))[0]
    if level.bars(i, j):
        return False
    edge = level.start(i if forward else j)
    if forward:
        far = level.floor(level.start(j), level.start(j) + cfg.ref_s, cfg.floor_q, cfg.min_ref)
    else:
        far = level.floor(level.start(i) - cfg.ref_s, level.start(i), cfg.floor_q, cfg.min_ref)
    lee = cfg.back * power_w
    return (
        abs(edge - stop) <= cfg.hidden_gap_s
        and far is not None
        and abs(far - near) <= lee
        and (not close or abs(statistics.median(close) - near) <= lee)
    )


def complete(
    edges: Sequence[Edge],
    level: Level,
    taken: Sequence[Activation] = (),
    cfg: SmallConfig = SMALL,
    keep=None,
) -> list[Activation]:
    """The long small uses one of ``edges`` and the level make, the longest
    first; not those that are one of ``taken`` (the pairs) or of the ones
    already kept. Their steps are ``used``. ``keep(use)``: only the uses
    it accepts."""
    found = []
    for e in edges:
        if e.used:
            continue
        up = e.delta > 0
        ts = e.last if up else e.first
        stop = find_stop(level, ts, e.size, up, cfg)
        if stop is None:
            continue
        if up:
            use = _use(e.first, stop[0], e.size, e, None, (DETECTED, stop[1]))
        else:
            use = _use(stop[0], e.last, e.size, None, e, (stop[1], DETECTED))
        if keep is None or keep(use):
            found.append((use, e))
    out: list[Activation] = []
    # an end the level gave before one it did not, a single step before two, then the longest
    for a, e in sorted(found, key=lambda f: (OPEN in f[0].ends, len(f[1].steps), -f[0].duration_s)):
        if e.used or any(_same(a, b, cfg) for b in [*taken, *out]):
            continue
        e.take()
        out.append(a)
    out.sort(key=lambda a: a.start)
    return out


def _within(use: Activation, window: tuple[float, float, float] | None) -> bool:
    """Whether ``use`` ends after the first time of ``window``, starts
    before the second and ends by the third (None: any use)."""
    return window is None or (window[0] < use.end <= window[2] and use.start < window[1])


def long_uses(
    steps: Sequence[Step],
    points: Sequence[tuple[float, float]],
    acts: Iterable[Activation] = (),
    known: Iterable = (),
    tracks: Iterable = (),
    cfg: SmallConfig = SMALL,
    every: Sequence[Step] = (),
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
    first=None,
) -> tuple[list[Activation], Level]:
    """``(uses, level)``: the long small uses among ``steps`` (the free low
    steps, in time order), by start, and the level they were judged on.
    ``every``: every step of the analysis (those of the switched loads are
    read). ``first(edges, level)``: a search made before the blind one, on
    the same edges and level (the taught appliances, :mod:`.taught`); the
    uses it returns are among those returned, and the blind search does
    not find them again."""
    level = level_of(points, acts, known, tracks, cfg, every)
    edges = edges_of(steps, cfg)
    taken = list(first(edges, level)) if first else []
    pairs = pair_long(edges, level, cfg, rcfg, taken)
    single = complete(edges, level, [*taken, *pairs], cfg)
    return sorted([*taken, *pairs, *single], key=lambda a: a.start), level


def late_uses(
    steps: Sequence[Step],
    level: Level,
    end: float,
    until: float,
    taken: Sequence[Activation] = (),
    cfg: SmallConfig = SMALL,
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
    first=None,
    blind: bool = True,
) -> list[Activation]:
    """The long small uses still on at ``end``, the end of a day, which
    its curve cannot show: it stops there (#220).

    ``steps``: the low steps the day's own search left free and those of
    the hours after it, in time order; ``level``: the level of the curve
    going on after ``end`` (:func:`level_of` on the same curve read
    further). The search is the day's (:func:`long_uses`): the taught
    appliances (``first``), the pairs, then one step and the level, but
    only the uses that start before ``end`` and end after it are looked
    for, and none that is one of ``taken`` (the day's own). What the day
    found is not searched again: its uses and their steps stay.
    ``blind`` false: only what ``first`` finds.

    Two rules, which the next day applies too (:func:`carried`), so that
    a use is the use of one day:

    * **its on-step was seen** (:func:`from_on`). A use followed back
      from an off-step after ``end`` is the use of the day of that step,
      which finds it as it always did;
    * **the half hour after it was read**: it ends by :func:`ends_by` of
      ``until``, how far the curve was read. One that ends later is left
      to the next day, which has those minutes."""
    window = (end, end, ends_by(until, cfg))

    def keep(use: Activation) -> bool:
        return _within(use, window) and from_on(use)

    edges = edges_of(steps, cfg)
    found: list[Activation] = []
    for a in first(edges, level) if first else ():
        if keep(a) and not any(_same(a, b, cfg) for b in taken):
            found.append(a)
        else:  # another day's, or one the day has: its steps stay free
            for s in a.steps:
                s.used = False
    if not blind:
        return sorted(found, key=lambda a: a.start)
    pairs = pair_long(edges, level, cfg, rcfg, [*taken, *found], window)
    single = complete(edges, level, [*taken, *found, *pairs], cfg, keep)
    return sorted([*found, *pairs, *single], key=lambda a: a.start)


def ends_by(until: float, cfg: SmallConfig = SMALL) -> float:
    """The latest end of a use a curve read up to ``until`` can show: the
    half hour after it, where the level must be seen back down, and the
    minute left out around its off-step are read."""
    return until - cfg.ref_s - cfg.guard_s


def carried(a: Activation, start: float, lookahead_s: float, cfg: SmallConfig = SMALL) -> bool:
    """Whether a long small use found by the day that starts at ``start``
    is the use of the day before (#220): it began before ``start``, its
    on-step was seen, and it ends where that day, which reads
    ``lookahead_s`` after its own end, can show it (:func:`late_uses`).
    It is then only energy here. Any other is this day's use, as it was
    before the days read the hours after them."""
    return a.small and a.start < start and a.end <= ends_by(start + lookahead_s, cfg) and from_on(a)


def from_on(a: Activation) -> bool:
    """Whether the on-step of a long small use was seen."""
    return a.ends is not None and a.ends[0] == DETECTED


def how(a: Activation) -> str:
    """``detected`` (two steps) or ``completed`` (one step and the level)."""
    return DETECTED if a.ends == (DETECTED, DETECTED) else COMPLETED


# ---------------------------------------------------------------------------
# signatures
# ---------------------------------------------------------------------------
def daily_id(power_w: float) -> str:
    """``small-90w``: the power rounded to 10 W."""
    return f"small-{int(round(power_w / 10) * 10)}w"


def model_of(
    power_w: float,
    models: Sequence[Mapping],
    cfg: SmallConfig = SMALL,
    reactive: float | None = None,
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
) -> Mapping | None:
    """The known signature (``small_models``) a use of ``power_w`` is of:
    the nearest within ``model_tol`` of its own power, or None. ``reactive``
    (#112): the reactive power of the use when it was measured; a signature
    that has another one (``reactive_var``) is not this use's, and of two
    signatures as near in power, the nearest in reactive power is. Never
    the signature of a taught appliance (#80, one with a ``template``): its
    uses are those its own search found (:mod:`.taught`), the others of
    its power are another load's."""
    best, best_key = None, None
    for m in models:
        if m.get("template"):
            continue  # a taught appliance (#80): only the uses its own search found
        try:
            ref = float(m["power_w"])
            q = m.get("reactive_var")
            q = None if q is None else float(q)
        except (KeyError, TypeError, ValueError):
            continue
        if not (ref > 0 and abs(power_w - ref) <= cfg.model_tol * ref) or not rx.agree(reactive, q, cfg=rcfg):
            continue
        key = (abs(power_w - ref), abs(reactive - q) if reactive is not None and q is not None else 0.0)
        if best is None or key < best_key:
            best, best_key = m, key
    return best
