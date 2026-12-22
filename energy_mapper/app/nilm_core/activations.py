"""Turn unexplained steps into activations (one use of one appliance).

Three kinds:

* **cycling sessions**: a load of similar size switching on and off every few
  tens of seconds (induction hob at medium power, oven thermostat). Pairing
  these steps one by one would create dozens of tiny "appliances", so they
  are grouped first into one session with a duty cycle.
* **simple activations**: an on-step paired with the off-step of the same
  size that closes it.
* **burst series** (#87): a heater regulating on its thermostat switches on
  for some tens of seconds every few minutes, for hours. Its steps are too
  far apart for a session, so each burst is first a simple activation (or a
  short session); the regular ones of the same power are then grouped into
  one cycling use (:func:`group_bursts`).
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from .steps import Step

# overlapping uses must be carried together by the load (#107): this share of
# the sum of their powers above the base, wherever they overlap
JOINT_SHARE = 0.8
# a load that runs from an on-step to an off-step is on the curve all along
# (#184): the load above the base holds at least this share of its power in
# every whole bucket of ABSENT_RES_S between the two steps
ABSENT_SHARE = 0.5
ABSENT_RES_S = 60.0
# a pair whose two steps differ by this share of the pairing tolerance or
# more is judged net of the surer uses running with it (#198): the load,
# those uses taken out, holds at least NET_SHARE of its power
NET_MISMATCH = 0.75
NET_SHARE = 0.4
# a switched load is taken out of a reading a pair is judged on (#219) when
# the reading holds it: this share of its power above the base, at least
HELD_SHARE = 0.8
# the pairs are last judged together (#226): the load, the switched loads
# and every other pair taken out, holds at least this share of a pair's
# power in half its readings
MUTUAL_SHARE = NET_SHARE


@dataclass
class Activation:
    start: float
    end: float
    power_w: float
    cycling: bool = False
    duty: float = 1.0  # fraction of the time the load is on (cycling only)
    cycles: int = 0
    on_s: float | None = None  # median on-time of one cycle
    period_s: float | None = None  # median cycle period
    signature: str | None = None
    steps: list[Step] = field(default_factory=list, repr=False)
    # a burst series (#87): its blocks ``(start, end)``, the bursts closer
    # than the session gap counted as one
    blocks: list[tuple[float, float]] | None = None
    # a long small use (#110, :mod:`.small`): under the fixed thresholds,
    # accepted on the level of the curve; ``ends``: how its start and its
    # end were found (``detected``: a step, ``level``: where the level stops)
    small: bool = False
    ends: tuple[str, str] | None = None
    sizes: tuple[float, float] | None = None  # ... and the size of its on-edge and of its off-edge
    # ... one that began before the day (#220): that day's use, here its energy only
    carried: bool = False
    # the reactive power of the load (var, #112): from the reactive steps of
    # its edges that were measured; None when none was
    reactive: float | None = None
    # a long small use of a taught appliance (#80, :mod:`.taught`): the
    # registry id of the signature whose template it fits
    taught: str | None = None
    # a pulse train (#134, :mod:`.pulses`): read on the readings themselves,
    # its on-periods are the on-time of its pulses (it has no steps)
    pulses: bool = False
    _on: tuple[list[float], list[float]] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def duration_s(self) -> float:
        return self.end - self.start

    @property
    def mean_power_w(self) -> float:
        return self.power_w * self.duty

    @property
    def energy_kwh(self) -> float:
        return self.mean_power_w * self.duration_s / 3.6e6

    def on_periods(self) -> tuple[list[float], list[float]]:
        """The starts and the ends of the on-periods of a cycling use: each
        on-step followed by an off-step."""
        if self._on is None:
            pairs = [(a.ts, b.ts) for a, b in pairwise(self.steps) if a.delta > 0 and b.delta < 0]
            self._on = ([p[0] for p in pairs], [p[1] for p in pairs])
        return self._on

    def power_at(self, ts: float) -> float:
        """Instant power. For a cycling use, the exact on/off pattern is known."""
        if not self.start <= ts < self.end:
            return 0.0
        if not self.cycling:
            return self.power_w
        starts, ends = self.on_periods()
        i = bisect.bisect_right(starts, ts) - 1
        return self.power_w if i >= 0 and ts < ends[i] else 0.0

    def overlap_energy_wh(self, start: float, end: float) -> float:
        """Energy used within ``[start, end)``. A cycling use counts its own
        on-periods: a heater on for 40 s every 4 minutes uses nothing in
        the minutes between two bursts."""
        a, b = max(start, self.start), min(end, self.end)
        if b <= a:
            return 0.0
        if not self.cycling or not (self.steps or self._on):
            return self.mean_power_w * (b - a) / 3600.0
        starts, ends = self.on_periods()
        on_s = 0.0
        i = max(bisect.bisect_right(starts, a) - 1, 0)
        while i < len(starts) and starts[i] < b:
            on_s += max(0.0, min(b, ends[i]) - max(a, starts[i]))
            i += 1
        return self.power_w * on_s / 3600.0


def find_cycling_sessions(
    steps: list[Step],
    min_w: float = 600.0,
    max_gap_s: float = 120.0,
    min_steps: int = 6,
    size_tol: float = 0.2,
) -> list[Activation]:
    """Group alternating up/down steps of similar size into sessions.

    When another appliance switches at the same moment as a cycle, the meter
    sees one combined step (e.g. +1.4 kW hob + 2.8 kW oven = +4.2 kW). Such a
    step is split: the cycle's share joins the session, and the remainder is
    added to ``steps`` as a new step, so the other appliance can be paired.
    """
    free = [s for s in steps if not s.explained_by and not s.used and abs(s.delta) >= min_w]
    sessions: list[Activation] = []
    residuals: list[Step] = []
    i = 0
    while i < len(free):
        seed = free[i]
        ref = abs(seed.delta)
        group = [seed]
        combined: list[tuple[Step, Step, Step]] = []  # (original, cycle part, rest)
        j = i + 1
        while j < len(free):
            s = free[j]
            if s.ts - group[-1].ts > max_gap_s:
                break
            alternates = (s.delta > 0) != (group[-1].delta > 0)
            size = abs(s.delta)
            if alternates and abs(size - ref) <= size_tol * ref:
                group.append(s)
                ref = statistics.median(abs(x.delta) for x in group)
            elif (
                alternates
                and size > ref * (1 + size_tol)
                and size - ref >= min_w * 0.5
                and not _clean_match_soon(free, j, ref, size_tol, s.delta > 0)
            ):
                sign = 1.0 if s.delta > 0 else -1.0
                part = Step(s.ts, sign * ref, s.before, s.before + sign * ref)
                rest = Step(s.ts, s.delta - sign * ref, s.before + sign * ref, s.after)
                group.append(part)
                combined.append((s, part, rest))
            j += 1
        if len(group) >= min_steps:
            sessions.append(_session(group))
            for s in group:
                s.used = True
            for original, _part, rest in combined:
                original.used = True
                residuals.append(rest)
            i = j
        else:
            i += 1
    if residuals:
        steps.extend(residuals)
        steps.sort(key=lambda s: s.ts)
    return sessions


def _clean_match_soon(
    free: list[Step], j: int, ref: float, tol: float, up: bool, within_s: float = 30.0
) -> bool:
    """True if a step of the cycle's own size and direction follows shortly:
    then the big step belongs to another appliance and must not be split."""
    t = free[j].ts
    for s in free[j + 1 :]:
        if s.ts - t > within_s:
            break
        if (s.delta > 0) == up and abs(abs(s.delta) - ref) <= tol * ref:
            return True
    return False


def _session(group: list[Step]) -> Activation:
    power = statistics.median(abs(s.delta) for s in group)
    ons = []
    for a, b in pairwise(group):
        if a.delta > 0 and b.delta < 0:
            ons.append(b.ts - a.ts)
    ups = [s.ts for s in group if s.delta > 0]
    periods = [b - a for a, b in pairwise(ups)]
    start = group[0].ts
    end = group[-1].ts
    on_total = sum(ons)
    duty = min(1.0, on_total / (end - start)) if end > start else 1.0
    return Activation(
        start=start,
        end=end,
        power_w=round(power, 1),
        cycling=True,
        duty=round(duty, 3),
        cycles=len(ups),
        on_s=round(statistics.median(ons), 1) if ons else None,
        period_s=round(statistics.median(periods), 1) if periods else None,
        steps=list(group),
    )


@dataclass(frozen=True)
class BurstConfig:
    """The burst series (#87): what a thermostat's bursts must look like to
    be one cycling use."""

    min_w: float = 600.0  # as the cycling sessions: a heating element
    # a burst is on for less than this; longer, it is a use of its own (and
    # may be a heating phase of a multi-phase cycle, cycles.py)
    max_on_s: float = 300.0
    block_gap_s: float = 120.0  # bursts closer than this (off to on) are one block
    max_period_s: float = 900.0  # from the start of a block to the next one
    min_blocks: int = 4
    size_tol: float = 0.2  # the cycling tolerance, on the median power of the series
    same_size: float = 0.05  # two series as close as this to a burst: the longest takes it
    period_tol: float = 0.25  # a period within this of the median of the last ones
    period_memory: int = 5  # ... that many: a thermostat's period drifts with the room
    # blocks a series of at least ``min_blocks`` may miss in a row (a burst
    # hidden by another appliance switching at the same time)
    max_missed: int = 1

    def is_burst(self, power_w: float, duration_s: float, cycling: bool = False) -> bool:
        """Whether an activation can be one burst of a series: a short use
        or a cycling session, of at least ``min_w``."""
        return power_w >= self.min_w and (cycling or duration_s < self.max_on_s)


BURSTS = BurstConfig()


class _Series:
    """A series being built: its blocks (lists of unit indexes)."""

    def __init__(self, blocks: list[list[int]], units: Sequence[tuple[float, float, float]]):
        self.blocks = blocks
        self.units = units

    def add(self, i: int, new_block: bool) -> None:
        if new_block:
            self.blocks.append([i])
        else:
            self.blocks[-1].append(i)

    @property
    def end(self) -> float:
        return self.units[self.blocks[-1][-1]][1]

    @property
    def last_start(self) -> float:
        return self.units[self.blocks[-1][0]][0]

    @property
    def power(self) -> float:
        return statistics.median(self.units[i][2] for b in self.blocks for i in b)

    def period(self, memory: int) -> float | None:
        starts = [self.units[b[0]][0] for b in self.blocks[-(memory + 1) :]]
        return statistics.median(b - a for a, b in pairwise(starts)) if len(starts) > 1 else None

    def follows(self, start: float, cfg: BurstConfig) -> bool:
        """Whether a block starting at ``start`` keeps the rhythm."""
        period = start - self.last_start
        usual = self.period(cfg.period_memory)
        if usual is None:
            return period <= cfg.max_period_s
        # an established series may have missed a block or so
        most = 1 + (cfg.max_missed if len(self.blocks) >= cfg.min_blocks else 0)
        return any(
            abs(period - n * usual) <= cfg.period_tol * n * usual and period <= n * cfg.max_period_s
            for n in range(1, most + 1)
        )

    def over(self, start: float, cfg: BurstConfig) -> bool:
        """Whether a unit starting at ``start`` comes too late to continue it."""
        most = 1 + (cfg.max_missed if len(self.blocks) >= cfg.min_blocks else 0)
        return start - self.end > cfg.block_gap_s and start - self.last_start > most * cfg.max_period_s


def burst_series(
    units: Sequence[tuple[float, float, float]], config: BurstConfig = BURSTS
) -> list[list[list[int]]]:
    """The series of regular bursts among ``units``, the ``(start, end,
    power_w)`` of the bursts (:meth:`BurstConfig.is_burst`) sorted by start.
    Each series is the list of its blocks, each block the indexes of its
    units.

    Units of the same power (``size_tol`` of the median of the series)
    closer than ``block_gap_s`` form a **block** (a radiator bursting every
    80 s while its relay allows it). A block follows the previous one when
    it starts at most ``max_period_s`` after its start and, from the third
    block, when this period is within ``period_tol`` of the median of the
    last ones. A series has at least ``min_blocks`` blocks: two kettles
    twenty minutes apart, or three uses of a microwave at any intervals,
    stay what they are. Once it has them, a block may come two periods
    after the previous one (``max_missed``: a burst was hidden by another
    appliance switching at the same time).

    One pass in time order, each decision made from the units before (so
    that the live view can follow the same rule): a unit goes to the series
    it continues (the closest in power, the longest of those within
    ``same_size``). One that breaks the rhythm of a series of fewer than
    ``min_blocks`` blocks restarts it from its last block; it leaves a
    longer one as it is, to be continued by a later unit.
    """
    cfg = config
    open_: list[_Series] = []
    done: list[_Series] = []

    def close(s: _Series) -> None:
        if len(s.blocks) >= cfg.min_blocks:
            done.append(s)

    for i, (start, _end, power) in enumerate(units):
        for s in list(open_):
            if s.over(start, cfg):
                open_.remove(s)
                close(s)
        fits: list[tuple[tuple, _Series, bool]] = []
        breaks: list[tuple[tuple, _Series]] = []
        for s in open_:
            ref = s.power
            off = abs(power - ref) / ref
            if start < s.end or off > cfg.size_tol:
                continue  # another load running at the same time, or of another size
            rank = (int(off / cfg.same_size), -len(s.blocks), off)
            if start - s.end <= cfg.block_gap_s:
                fits.append((rank, s, False))
            elif s.follows(start, cfg):
                fits.append((rank, s, True))
            else:
                breaks.append((rank, s))
        if fits:
            _, s, new_block = min(fits, key=lambda f: f[0])
            s.add(i, new_block)
            continue
        if breaks:
            _, s = min(breaks, key=lambda f: f[0])
            if len(s.blocks) < cfg.min_blocks and start - s.last_start <= cfg.max_period_s:
                s.blocks = [s.blocks[-1], [i]]
                continue
        open_.append(_Series([[i]], units))
    for s in open_:
        close(s)
    return sorted((s.blocks for s in done), key=lambda blocks: blocks[0][0])


def _series(members: list[Activation], blocks: list[tuple[float, float]]) -> Activation:
    """One cycling use from the bursts of a series, in time order. Its
    on-periods are those of its bursts, each taken on its own: a session may
    end on an on-step whose off-step was not seen, which must not last
    until the next burst."""
    on: list[tuple[float, float]] = []
    for a in members:
        on += zip(*a.on_periods(), strict=True) if a.cycling else [(a.start, a.end)]
    start, end = members[0].start, members[-1].end
    durations = [b - a for a, b in on]
    periods = [b[0] - a[0] for a, b in pairwise(on)]
    use = Activation(
        start=start,
        end=end,
        # the median over the bursts: a short session counts as one, as in the rule
        power_w=round(statistics.median(a.power_w for a in members), 1),
        cycling=True,
        duty=round(min(1.0, sum(durations) / (end - start)), 3) if end > start else 1.0,
        cycles=len(on),
        on_s=round(statistics.median(durations), 1) if durations else None,
        period_s=round(statistics.median(periods), 1) if periods else None,
        steps=[s for a in members for s in a.steps],
        blocks=blocks,
    )
    use._on = ([p[0] for p in on], [p[1] for p in on])
    return use


def group_bursts(
    sessions: list[Activation], pairs: list[Activation], config: BurstConfig = BURSTS
) -> tuple[list[Activation], list[Activation]]:
    """Group the regular bursts of a thermostat into one cycling use (#87).

    ``sessions`` and ``pairs`` are the activations of
    :func:`find_cycling_sessions` and :func:`pair_steps` (validated). The
    short ones of at least ``min_w`` and the sessions are the bursts; each
    series of :func:`burst_series` becomes one cycling activation with the
    steps of its bursts: its power is their median, its duty the share of
    the time it is on, and its ``blocks`` keep when it was. Returns the
    sessions (those left and the series, by start) and the pairs left.
    """
    bursts = sorted(
        (a for a in sessions + pairs if config.is_burst(a.power_w, a.duration_s, a.cycling)),
        key=lambda a: a.start,
    )
    series = burst_series([(a.start, a.end, a.power_w) for a in bursts], config)
    if not series:
        return sessions, pairs
    grouped: set[int] = set()
    out: list[Activation] = []
    for blocks in series:
        members = [bursts[i] for b in blocks for i in b]
        grouped.update(id(a) for a in members)
        out.append(_series(members, [(bursts[b[0]].start, bursts[b[-1]].end) for b in blocks]))
    out += [a for a in sessions if id(a) not in grouped]
    out.sort(key=lambda a: a.start)
    return out, [a for a in pairs if id(a) not in grouped]


class LoadLevel:
    """The load above the base, minute by minute (buckets of ``res_s``, the
    mean of their readings; a bucket without a reading holds the last one,
    as Home Assistant records a value when it changes): whether the curve
    can hold a load between two steps (:meth:`absent`)."""

    def __init__(
        self, points: Sequence[tuple[float, float]], base_w: float, res_s: float = ABSENT_RES_S
    ) -> None:
        self.res = res_s
        self.above: list[float | None] = []
        self.t0 = 0.0
        if not points:
            return
        self.t0 = math.floor(points[0][0] / res_s) * res_s
        n = int((points[-1][0] - self.t0) // res_s) + 1
        sums, counts = [0.0] * n, [0] * n
        for t, v in points:
            i = int((t - self.t0) // res_s)
            if 0 <= i < n:
                sums[i] += v
                counts[i] += 1
        last = None
        for total, count in zip(sums, counts, strict=True):
            if count:
                last = total / count - base_w
            self.above.append(last)

    def absent(
        self,
        start: float,
        end: float,
        power_w: float,
        share: float = ABSENT_SHARE,
        taken: Callable[[float, float], float] | None = None,
    ) -> bool:
        """Whether a load of ``power_w`` said to run from ``start`` to
        ``end`` is off in a whole bucket in between: the load above the base
        holds less than ``share`` of its power there. Whatever else runs at
        that time only adds to the load: the test can miss, never accuse.
        ``taken(bucket start, bucket end)``: the watts of the loads known
        to run in a bucket (switched loads), taken out of it."""
        low = share * power_w
        first = max(int(math.ceil((start - self.t0) / self.res)), 0)
        last = min(int((end - self.t0) // self.res), len(self.above))
        for i in range(first, last):
            v = self.above[i]
            if v is None:
                continue
            if taken is not None and v >= low:
                b0 = self.t0 + i * self.res
                v -= taken(b0, b0 + self.res)
            if v < low:
                return True
        return False

    def held(self, start: float, end: float, least_w: float, forward: bool = True) -> tuple[float, float]:
        """The part of ``[start, end]`` over which the curve holds
        ``least_w`` above the base without a break, from ``start`` on
        (``forward``) or back from ``end``: up to the first whole bucket
        under it. A bucket without a reading holds the last one."""
        first = max(int(math.ceil((start - self.t0) / self.res)), 0)
        last = min(int((end - self.t0) // self.res), len(self.above))
        for i in range(first, last) if forward else range(last - 1, first - 1, -1):
            v = self.above[i]
            if v is not None and v < least_w:
                cut = self.t0 + (i if forward else i + 1) * self.res
                return (start, max(cut, start)) if forward else (min(cut, end), end)
        return start, end


def pair_steps(
    steps: list[Step],
    tol_frac: float = 0.25,
    tol_w: float = 60.0,
    max_on_s: float = 6 * 3600.0,
    same: Callable[[Step, Step], bool] | None = None,
    level: LoadLevel | None = None,
    refused: Mapping[int, float] | None = None,
    ended: Mapping[int, float] | None = None,
) -> list[Activation]:
    """Pair each off-step with the open on-step closest in size.

    Closest size wins over most recent: with several loads on at once, the
    off-step of a kettle must not close the water heater that started before
    it. Ties go to the most recent load. ``same(on, off)``, when given, must
    also say that the two steps can be one load's (their reactive steps
    agree, #112).

    ``level`` (#184): an on-step is not a candidate when the curve shows the
    load off between it and the off-step (:meth:`LoadLevel.absent`: a whole
    minute under half the pair's power above the base). An up and a down of
    the same size an hour apart, the load back near the base in between,
    are two loads': the off-step takes the next closest on-step the curve
    allows, or none (the on-step is left unpaired, as any step without its
    match).

    ``refused`` (#189): for an off-step (its ``id``), the time of the
    on-step of a pair a first pass made with it and the curve did not
    support (:func:`validate_activations`). That off-step only takes an
    on-step after it: the load was not there from that on-step to the
    off-step, so it was not from an earlier one either, whatever a longer
    span lets through.

    ``ended`` (#200): the same for the on-step of such a pair (its ``id``),
    the time of the off-step it was dropped with. That on-step only takes
    an off-step before it: its load was not there up to that off-step, so
    it is not up to a later one either.
    """
    open_: list[Step] = []
    out: list[Activation] = []
    for s in steps:
        if s.explained_by or s.used:
            continue
        open_ = [o for o in open_ if s.ts - o.ts <= max_on_s]
        if s.delta > 0:
            open_.append(s)
            continue
        size = -s.delta
        best, best_err = None, None
        since = refused.get(id(s)) if refused else None
        for o in open_:
            tol = max(tol_w, tol_frac * o.delta)
            err = abs(o.delta - size)
            if err > tol or (same is not None and not same(o, s)):
                continue
            if since is not None and o.ts <= since:
                continue
            if ended and s.ts >= ended.get(id(o), math.inf):
                continue
            if level is not None and level.absent(o.ts, s.ts, (o.delta + size) / 2):
                continue
            rel = err / tol
            if best is None or rel < best_err - 1e-9 or (abs(rel - best_err) <= 1e-9 and o.ts > best.ts):
                best, best_err = o, rel
        if best is None:
            continue
        open_.remove(best)
        best.used = s.used = True
        out.append(
            Activation(
                start=best.ts,
                end=s.ts,
                power_w=round((best.delta + size) / 2, 1),
                steps=[best, s],
            )
        )
    out.sort(key=lambda a: a.start)
    return out


def _similar(a: Activation, b: Activation, tol_frac: float = 0.25, tol_w: float = 60.0) -> bool:
    """Two uses of about the same power (the tolerance of :func:`pair_steps`):
    possibly two cycles of one appliance, which cannot run twice at once."""
    return abs(a.power_w - b.power_w) <= max(tol_w, tol_frac * max(a.power_w, b.power_w))


def _mismatch(a: Activation, tol_frac: float = 0.25, tol_w: float = 60.0) -> float:
    """How far apart the two steps of a pair are, as a share of the
    tolerance of :func:`pair_steps` (0: the same size, 1: the most it
    pairs); 0 for a use that is not one on-step and one off-step."""
    if len(a.steps) != 2:
        return 0.0
    on, off = a.steps
    return abs(on.delta + off.delta) / max(tol_w, tol_frac * abs(on.delta))


def validate_activations(
    acts: list[Activation],
    points: list[tuple[float, float]],
    base_w: float,
    min_share: float = 0.6,
    low_percentile: float = 0.1,
    joint_share: float = JOINT_SHARE,
    net_mismatch: float = NET_MISMATCH,
    net_share: float = NET_SHARE,
    taken: Callable[[float], float] | None = None,
    held_share: float = HELD_SHARE,
    mutual_share: float | None = MUTUAL_SHARE,
) -> list[Activation]:
    """Drop pairings the load does not support.

    An appliance that really runs from ``start`` to ``end`` keeps the load at
    least ``base + power`` during that time. Steps from clouds (PV and grid
    meters are not sampled together) or from two unrelated appliances can be
    paired by mistake into a phantom load lasting hours: during it, the load
    falls back to the base. A low percentile of the load during the
    activation must stay above ``base + min_share * power``.

    Uses of about the same power that overlap are then checked **together**
    (#107): the off-step of one cycle of an appliance may close the on-step
    of another cycle (:func:`pair_steps` takes the closest size), and each
    such use passes on its own while the house never draws their sum: six
    uses of 400 W at once under a load of 300 W. One appliance cannot run
    twice at once, so wherever a use overlaps another of its power, the load
    must carry ``base + joint_share * (sum of the powers of all the uses
    running there)``; a use that would break it is dropped, the shorter uses
    being kept first (a phantom pairing spans the cycles it mixes up, the
    real cycles are short). Uses of different powers are not checked that
    way: in a busy hour (a hob modulating next to a long load) the uses
    kept first may be the wrong ones, and the totals already cap what they
    explain (:func:`~.report._curve`).

    A pair of **two steps far apart in size** is last judged **net of the
    surer uses** it overlaps (#198). The load a use is measured against is
    the whole house's: while another load runs, the low readings never
    come near the base, and an on-step and an off-step of two appliances
    pass as one use although the curve is back to its level between them
    (+606 W, part of a hob's combined step, and -464 W seventeen minutes
    later, over a use of 290 W that carried the low readings). Two steps
    of one load are about the same size; two that differ by
    ``net_mismatch`` of the pairing tolerance or more are a pair only for
    want of a better match, and such a pair must show in what the uses
    whose steps agree leave: the low percentile of the load, the power of
    those uses taken out while they run, stays above ``base + net_share *
    power``. Only the uses whose steps agree are taken out: a pair is only
    ever doubted on the word of surer ones, never of another doubtful
    pair, and a pair whose steps agree is never doubted that way.
    ``net_share`` is
    under ``min_share``: the powers taken out are estimates too.

    ``taken(ts)`` (#219): the watts of the **switched loads** that draw at
    a time (a relay's state says when, its steps how much and that it
    does: :func:`~.report.drawn_by_relays`). A water heater on for three
    hours keeps every low reading far above the base, and any on-step of
    those hours pairs with any off-step of its size: a dip of the heater
    itself (off, and back on half a minute later, the on-step closed by
    the off-step of a hob two hours on), the pulses of a hob crossed with
    one another. Those uses were never there, and what is left of the
    curve once they are subtracted is under zero for hours
    (:mod:`.small`). So a pair is also judged on the readings where such
    a load draws, that load taken out (``held_low``): their **median**
    must stay above ``base + net_share * power``. The median and not the
    low percentile: by day those readings carry the clouds (the two
    meters are not read together), which the switched load covered until
    then; a pump that runs four hours beside the water heater keeps its
    power in most of them, a pair of two unrelated steps in none. Only
    the readings that hold the switched load count (``held_share`` of it
    above the base). Not judged when they are fewer than
    ``low_percentile`` of the readings of the pair.

    The pairs left are last judged **together** (#226; ``mutual_share``,
    None: not at all). Each test above takes one pair, or the pairs of one
    power, or the surer ones: a wrong pair still passes under a load that
    is itself a pair (a water heater whose relay is not declared), and
    four wrong pairs over the same two hours pass one by one where the
    curve holds one of them. So the **support** of a pair is the median of
    the load over it, the switched loads (as above) and every other pair
    taken out, as a share of its power, and no pair stays under
    ``mutual_share``: the pairs under it are dropped one at a time, the
    others judged again after each (:func:`_together`). Which one goes
    first is what the pump runs depend on (the pairs under a relay judged
    the shortest first cost one, #219): the pair the curve holds least
    **alone** (the same median, the others left in; all it asks or more
    counts the same), then the one with the least support. A long load
    that is there holds its power alone whatever was paired over it, and
    two unrelated steps over it, which it carries alone too, are the ones
    with the least left; a pair the curve holds half of goes before a
    short one it holds whole. The median again: a pair shorter than the
    one it runs under says nothing against it. A pair dropped only on the
    word of others that went after it is taken back.
    """
    drawn = [taken(t) for t, _ in points] if taken is not None else None
    ts = [p[0] for p in points]

    def low_between(a0: float, a1: float) -> float | None:
        margin = min(15.0, (a1 - a0) / 4)
        i = bisect.bisect_left(ts, a0 + margin)
        j = bisect.bisect_right(ts, a1 - margin)
        window = sorted(p[1] for p in points[i:j])
        if len(window) < 3:
            return None  # too short to judge
        return window[int(low_percentile * (len(window) - 1))]

    def net_low(a: Activation, others: list[Activation]) -> float | None:
        """:func:`low_between` over ``a``, the power of ``others`` taken
        out of each reading they run at."""
        margin = min(15.0, (a.end - a.start) / 4)
        i = bisect.bisect_left(ts, a.start + margin)
        j = bisect.bisect_right(ts, a.end - margin)
        if j - i < 3:
            return None  # too short to judge
        window = sorted(v - sum(b.power_w for b in others if b.start <= t <= b.end) for t, v in points[i:j])
        return window[int(low_percentile * (len(window) - 1))]

    def held_low(a: Activation) -> float | None:
        """The median of the readings of ``a`` where a switched load draws
        and the curve holds it, that load taken out; None when they are
        too few to judge."""
        margin = min(15.0, (a.end - a.start) / 4)
        i = bisect.bisect_left(ts, a.start + margin)
        j = bisect.bisect_right(ts, a.end - margin)
        net = [
            v - w
            for (_, v), w in zip(points[i:j], drawn[i:j], strict=True)
            if w > 0 and v - base_w >= held_share * w
        ]
        if len(net) < max(3, low_percentile * (j - i)):
            return None
        return statistics.median(net)

    def drop(a: Activation) -> None:
        for s in a.steps:
            s.used = False

    alone: list[tuple[float, Activation]] = []
    for a in acts:
        low = low_between(a.start, a.end)
        held = held_low(a) if drawn is not None else None
        if held is not None and held < base_w + net_share * a.power_w:
            drop(a)  # under a switched load, the curve does not hold it (#219)
        elif low is None or low >= base_w + min_share * a.power_w:
            # how well the load supports it alone: kept first when uses conflict
            support = (low - base_w) / a.power_w if low is not None and a.power_w > 0 else 1.0
            alone.append((support, a))
        else:
            drop(a)

    kept: list[Activation] = []
    for _, a in sorted(alone, key=lambda x: (-x[0], x[1].duration_s, x[1].start)):
        others = [b for b in kept if b.start < a.end and b.end > a.start]
        if not any(_similar(a, b) for b in others):
            kept.append(a)  # overlaps no use of its power: not another cycle of the same appliance
            continue
        cuts = sorted({a.start, a.end, *(t for b in others for t in (b.start, b.end) if a.start < t < a.end)})
        ok = True
        for x0, x1 in zip(cuts, cuts[1:], strict=False):
            with_a = [b for b in others if b.start <= x0 and b.end >= x1]
            if not any(_similar(a, b) for b in with_a):
                continue
            low = low_between(x0, x1)
            if low is not None and low < base_w + joint_share * (a.power_w + sum(b.power_w for b in with_a)):
                ok = False
                break
        if ok:
            kept.append(a)
        else:
            drop(a)
    # the pairs of two steps far apart in size, net of the surer uses (#198)
    sure = [a for a in kept if _mismatch(a) < net_mismatch]
    out_ids = {id(a) for a in sure}
    for a in kept:
        if id(a) in out_ids:
            continue
        others = [b for b in sure if b.start < a.end and b.end > a.start]
        low = net_low(a, others) if others else None
        if low is not None and low < base_w + net_share * a.power_w:
            drop(a)
        else:
            out_ids.add(id(a))
    kept = [a for a in acts if id(a) in out_ids]
    if mutual_share is not None and len(kept) > 1:
        free = [
            v - base_w - (w if w > 0 and v - base_w >= held_share * w else 0.0)
            for (_, v), w in zip(points, drawn or [0.0] * len(points), strict=True)
        ]
        gone = {id(a) for a in _together(kept, ts, free, mutual_share)}
        for a in kept:
            if id(a) in gone:
                drop(a)
        kept = [a for a in kept if id(a) not in gone]
    return kept


def _together(acts: list[Activation], ts: list[float], free: list[float], share: float) -> list[Activation]:
    """The pairs among ``acts`` that the load does not hold once the others
    are taken out (#226, :func:`validate_activations`). ``free``: the load
    above the base at the times ``ts``, the switched loads taken out.

    The support of a pair is the median of ``free`` over it (the margins
    of the other tests left out), the power of every other pair taken out
    of the readings it runs at, as a share of its power; a pair of fewer
    than three readings is not judged (and is taken out of the others all
    the same). While a pair is under ``share``, one is dropped: the one
    the curve holds least alone, then the least supported, then the
    longest; and the pairs it ran with are judged again. Last, from the
    last dropped to the first, a pair that the pairs left do not accuse
    after all, and that accuses none of them, is taken back."""
    total = [0.0] * len(ts)  # the power of the pairs in, by reading

    def put(a: Activation, sign: float) -> None:
        for k in range(bisect.bisect_left(ts, a.start), bisect.bisect_right(ts, a.end)):
            total[k] += sign * a.power_w

    def support(a: Activation, own: float) -> float | None:
        margin = min(15.0, (a.end - a.start) / 4)
        i = bisect.bisect_left(ts, a.start + margin)
        j = bisect.bisect_right(ts, a.end - margin)
        if j - i < 3 or a.power_w <= 0:
            return None  # too short to judge
        return statistics.median(free[k] - total[k] + own for k in range(i, j)) / a.power_w

    def short(a: Activation) -> bool:
        s = support(a, a.power_w)
        return s is not None and s < share

    alone = {id(a): min(s, 1.0) if (s := support(a, 0.0)) is not None else 1.0 for a in acts}
    for a in acts:
        put(a, 1.0)
    live = {id(a): a for a in acts}
    scores = {id(a): support(a, a.power_w) for a in acts}
    gone: list[Activation] = []
    while True:
        worst = min(
            (a for a in live.values() if scores[id(a)] is not None and scores[id(a)] < share),
            key=lambda a: (alone[id(a)], scores[id(a)], -a.duration_s, a.start),
            default=None,
        )
        if worst is None:
            break
        del live[id(worst)]
        put(worst, -1.0)
        gone.append(worst)
        for b in live.values():
            if b.start < worst.end and b.end > worst.start:
                scores[id(b)] = support(b, b.power_w)
    for a in reversed(gone):
        s = support(a, 0.0)
        if s is None or s < share:
            continue
        put(a, 1.0)
        if any(short(b) for b in live.values() if b.start < a.end and b.end > a.start):
            put(a, -1.0)
        else:
            live[id(a)] = a
    return [a for a in gone if id(a) not in live]


# the pairing passes of :func:`paired_uses`: the first, and those on the
# steps the validation freed
PAIR_PASSES = 4


def paired_uses(
    steps: list[Step],
    points: list[tuple[float, float]],
    base_w: float,
    level: LoadLevel | None = None,
    first: Sequence[Activation] = (),
    passes: int = PAIR_PASSES,
    taken: Callable[[float], float] | None = None,
) -> list[Activation]:
    """The pairs of ``steps`` the load supports: :func:`pair_steps`, then
    :func:`validate_activations`, then again on the steps of the pairs the
    validation dropped (#189). A dropped pair held two steps that were not
    one load's, and each may still have its own match among the steps
    left: an off-step closer in size to an older on-step, whose load was
    gone, than to its own a minute before.

    In the later passes a step of a dropped pair only takes a partner
    **inside the span it was dropped with**: an off-step an on-step more
    recent than the one it was dropped with (``refused`` of
    :func:`pair_steps`), an on-step an off-step earlier than the one it
    was dropped with (``ended``, #200: freed from a pair of 7 minutes, an
    on-step of 417 W took an off-step 2 h 35 later, across a busy lunch
    whose other uses held the curve up, and a use of 1 h 25 with two
    steps of the same size was dropped for it). The steps that were in no
    dropped pair pair as in the first. All the pairs,
    those kept before and the new ones, are then validated together, on
    the same footing: where two of the same power cannot both be, the one
    the load supports best stays, whichever pass made it, and the steps of
    the other are free for the next pass. It goes on until a pass makes
    nothing new, at most ``passes`` times.

    ``first``: pairs made before (:func:`~.report.same_pairs`), validated
    with the others; ``points``, ``base_w`` and ``taken`` as
    :func:`validate_activations`.
    """
    refused: dict[int, float] = {}
    ended: dict[int, float] = {}
    pairs = sorted([*first, *pair_steps(steps, level=level)], key=lambda a: a.start)
    kept = validate_activations(pairs, points, base_w, taken=taken)
    for _ in range(passes - 1):
        ids = {id(a) for a in kept}
        dropped = [a for a in pairs if id(a) not in ids and len(a.steps) == 2]
        if not dropped:
            break
        for a in dropped:
            on, off = a.steps
            refused[id(off)] = max(on.ts, refused.get(id(off), on.ts))
            ended[id(on)] = min(off.ts, ended.get(id(on), off.ts))
        more = pair_steps(steps, level=level, refused=refused, ended=ended)
        if not more:
            break
        pairs = sorted([*kept, *more], key=lambda a: a.start)
        kept = validate_activations(pairs, points, base_w, taken=taken)
    return kept
