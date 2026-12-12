"""Multi-phase appliances (#26): dishwasher, washing machine, tumble dryer.

Their cycle is a sequence of phases of very different powers: water heating
(~2 kW, 10-30 min), wash or circulation (a motor or a pump, 50-500 W, often
in bursts), spin, drying. The step engine sees the heating phase as one
steady activation and misses the low-power phases (below the step
threshold). This module adds a light, deterministic layer on top of it:

1. **Candidate cycles** (:func:`find_cycles`): around each heating-like
   activation (steady, at least ``heat_min_w``, a few minutes to two hours),
   the minutes where the load stays above the base by at least ``low_w``
   (a local threshold far below the step threshold) are grouped, pauses
   shorter than ``max_gap_s`` included. A group of ``min_cycle_s`` to
   ``max_cycle_s`` with at least ``min_low_s`` of activity under the heating
   power outside its heating phases is a candidate (not one heating and the
   house's loads going on after it, #177). Its own power, minute by minute,
   is the load minus the base, the switched loads and the activations that are not part of it
   (those overlapping its edges, or long ones such as a water heater; a use
   the curve shows off in the middle of its span claims, during the
   candidate's heatings, only what the load holds besides them, #182).
2. **Phases** (:func:`segment`): the per-minute power is classified (heat,
   motor, idle), smoothed, split into runs, and runs shorter than
   ``min_phase_s`` are merged into their closest neighbour. Idle runs are
   not phases (their time is in the offsets).
3. **Templates** (:func:`learn`, used by the registry): candidates of all the
   stored days are clustered on a distance between phase sequences (dynamic
   time warping on the phases' power and duration, plus the cycle's energy
   and duration). A recurring cluster is a ``multiphase`` signature whose
   template is its medoid, with each phase's power and duration replaced by
   the weighted medians of the members' phases aligned to it.
4. **Attribution** (:func:`attribute`, used by the daily analysis): a
   candidate close enough to a template becomes one activation of that
   signature, with its exact per-minute power; the activations inside it
   (its heating phase, motor bursts) are absorbed so their energy is not
   counted twice.

A second element (#151). An appliance may heat with two elements of
different powers, and run the second one for a few minutes only (a top-up
heating): shorter than an anchor and not of the first heating's power, it
would stay a plain use, as a kettle does. A burst of heating power that
starts as a heating ends (or ends as it starts), at another power, shows
that element (the changeovers of the step engine, #150); the bursts of that
power that follow are the cycle's, and those lasting ``topup_min_s`` are
heatings of it, each a phase of its own (:func:`_second_elements`,
:func:`_phases`).

Other heatings around a cycle (#132). The heatings are chained by power
(:func:`_chains`): what heats at another power between a cycle's heatings,
or over one of them, is a chain of its own and does not cut the cycle. Two
chains bound each other's window only when one ends before the other starts;
else their candidates overlap, a heating is a member of its own chain's
only, and once recognised they do not count twice what the load draws
besides their heatings (:func:`attribute`, :func:`_left`).

More than a cycle in a candidate (#161). Nothing on a day's curve tells an
unrelated heating of the cycle's own power from a heating of it, nor two
runs back to back from one long programme: the day keeps what it finds as
candidates (a chain of heatings longer than the longest cycle is only cut
in two, where its pieces are the shortest, #177), and the
registry looks for the programmes it has seen whole inside the candidates
that are like no other (:func:`adopt`); a single heating seen only between
the heatings of a programme's cycles is no programme (:func:`between`).

What is no candidate (#177). A cycle with one heating is a cycle by its low
activity alone, and two things look like it on a day's curve. A heating
followed by the evening's loads (a kettle, then lights and a television for
hours): the low activity does not end with the candidate, which is cut at
``max_after_s``, and weighs more than the heating; both together drop it (a
long wash after a heating goes on too, but weighs less; an activity that
ends is an appliance's as far as the day tells). And a heating the steps
paired in part (an undeclared water heater): what goes on at the heating
power is no low activity, and a heating phase longer than ``long_s`` is no
cycle's.

A heating the steps hold (#204). A phase's power is read on the curve, where
the loads of a busy hour add up to any power; the distance to a template
compares phases. A candidate is a template's only when, under each heating
phase aligned with a heating of the template, the heating-like uses the
steps made (its members) amount to ``heating_share`` of the phase's power
(:func:`heatings_held`): an element has one power, and the steps measured
it. A heating the steps missed is not judged.

A cycle and midnight (#131). A day's analysis reads the hours before it (the
context) and, for the cycles, a few hours after it (``lookahead_s``): a
cycle is found whole from either side of midnight. The day of its **start**
reports it, once (the candidates the templates are learned from); the next
day finds it again in its context as a ``carried`` cycle, which is not
reported but, once recognised, absorbs the heatings it has after midnight.
Its energy is not moved: each day counts what the cycle drew during its own
hours, as for any use running through midnight.

Pure Python, standard library only; a candidate costs a few hundred
operations, a template distance about ``len(a) * len(b)``.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .activations import Activation, LoadLevel

HEAT, MOTOR, IDLE = "heat", "motor", "idle"
_RANK = {IDLE: 0, MOTOR: 1, HEAT: 2}
_LN2 = math.log(2.0)
_SKIP = 3.0  # the highest phase cost
_TIMING = 2.0  # cost of a phase moved from the start to the end of the cycle


@dataclass
class CycleConfig:
    resolution_s: float = 60.0
    low_w: float = 50.0  # a minute is active from this power above the base
    heat_w: float = 800.0  # a phase is "heat" from this mean power
    heat_min_w: float = 1000.0  # an anchor: a steady activation of at least this power...
    heat_min_s: float = 300.0  # ... lasting at least this (not a kettle)...
    heat_max_s: float = 2 * 3600.0  # ... and at most this
    long_s: float = 2.5 * 3600.0  # longer activations are never part of a cycle
    max_gap_s: float = 600.0  # a pause this long ends a cycle
    max_before_s: float = 1200.0  # a cycle starts at most this long before its first heating
    max_after_s: float = 6000.0  # and ends at most this long after its last one
    min_cycle_s: float = 1800.0
    max_cycle_s: float = 4 * 3600.0
    min_low_s: float = 600.0  # activity outside the heating phases
    min_phase_s: float = 300.0
    match_distance: float = 0.6  # template distance of a recognised cycle
    # heatings of about the same power (within ``bridge_tol``) at most
    # ``bridge_s`` apart are one cycle, whatever runs between them: a
    # dishwasher's circulation pump may draw less than the noise of the curve
    bridge_s: float = 2.5 * 3600.0
    bridge_tol: float = 0.15
    # a second element (#151): a short burst of heating power that starts
    # within ``changeover_s`` of the end of a heating (or ends that close to
    # its start) is another element of the same appliance; the bursts of that
    # power in the next ``bridge_s`` are the cycle's, and those lasting at
    # least ``topup_min_s`` are heatings of it (a top-up heating)
    changeover_s: float = 60.0
    topup_min_s: float = 150.0
    # a cycle's own power is counted above the load around it (the lower of
    # the medians of these windows before its start and after its end), not
    # above the day's base: the evening's lights and television are not in it
    local_base_s: float = 1200.0
    # recognition of a template from its heating phases alone (``skeleton``):
    # each heating within this power ratio of the template's...
    skeleton_power_tol: float = 0.15
    # ... lasting between these fractions of the template's...
    skeleton_duration: tuple[float, float] = (0.5, 2.0)
    # ... and starting within this much of where the template puts it
    # (the larger of the two, from the first heating)
    skeleton_tol_s: float = 600.0
    skeleton_tol: float = 0.1
    # recognition by the distance (``attribute``): a heating phase's power is
    # read on the curve, where the loads of a busy hour add up; what the steps
    # measured under it (its heating members) is at least this share of it
    # (#204). The steps of a true heating read a tenth under its phase (the
    # pump, what else ran)
    heating_share: float = 0.77
    # a recognised cycle's power outside its heatings is at most this times the
    # template's phase there (0 where the template draws nothing): the loads
    # running beside it are not in it
    low_cap: float = 1.5

    @property
    def lookahead_s(self) -> float:
        """How long after a day its analysis reads for the cycles (#131): a
        cycle that starts before midnight ends within ``max_cycle_s`` of it,
        and the load around it is read for ``local_base_s`` more."""
        return self.max_cycle_s + self.local_base_s


@dataclass
class Phase:
    kind: str  # HEAT | MOTOR
    offset_s: float  # from the start of the cycle
    duration_s: float
    power_w: float  # mean power during the phase

    @property
    def energy_kwh(self) -> float:
        return self.power_w * self.duration_s / 3.6e6

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "offset_s": round(self.offset_s),
            "duration_s": round(self.duration_s),
            "power_w": round(self.power_w),
        }

    @classmethod
    def from_dict(cls, d: Mapping) -> Phase:
        return cls(
            str(d.get("kind") or MOTOR),
            float(d.get("offset_s") or 0.0),
            float(d["duration_s"]),
            float(d["power_w"]),
        )


@dataclass
class Cycle:
    start: float
    end: float
    resolution_s: float
    profile: list[float]  # own power (W) per bucket from ``start``
    phases: list[Phase]
    members: list[Activation] = field(default_factory=list, repr=False)
    template: str | None = None
    distance: float | None = None
    skeleton: bool = False  # found from its heatings alone (:func:`find_skeletons`)
    # began before the period and runs into it (#131): the day of its start
    # reports it; here it only absorbs its activations once recognised
    carried: bool = False

    @property
    def duration_s(self) -> float:
        return self.end - self.start

    @property
    def energy_kwh(self) -> float:
        return sum(self.profile) * self.resolution_s / 3.6e6

    @property
    def power_w(self) -> float:
        """Its highest phase power (the heating phase)."""
        return max((p.power_w for p in self.phases), default=0.0)

    def to_dict(self) -> dict:
        return {
            "start": self.start,
            "end": self.end,
            "power_w": round(self.power_w),
            "energy_kwh": round(self.energy_kwh, 3),
            "phases": [p.to_dict() for p in self.phases],
            "members": len(self.members),
            "template": self.template,
            "distance": None if self.distance is None else round(self.distance, 3),
            **({"skeleton": True} if self.skeleton else {}),
        }


@dataclass
class CycleActivation(Activation):
    """A recognised cycle, as one activation of its ``multiphase`` signature:
    ``power_w`` is its mean power, ``profile`` its power minute by minute."""

    profile: list[float] = field(default_factory=list, repr=False)
    resolution_s: float = 60.0
    phases: list[Phase] = field(default_factory=list)
    multiphase: bool = True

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
        wh = 0.0
        res = self.resolution_s
        for i in range(max(self._bucket(a), 0), min(self._bucket(b - 1e-6), len(self.profile) - 1) + 1):
            b0 = self.start + i * res
            wh += self.profile[i] * (min(b, b0 + res) - max(a, b0)) / 3600.0
        return wh


# ---------------------------------------------------------------------------
# 1. candidate cycles
# ---------------------------------------------------------------------------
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
        out.append(last)  # HA records on change: hold the last value
    return out


def _is_anchor(a: Activation, cfg: CycleConfig) -> bool:
    return (
        not a.cycling
        and not getattr(a, "multiphase", False)
        and a.power_w >= cfg.heat_min_w
        and cfg.heat_min_s <= a.duration_s <= cfg.heat_max_s
    )


def _may_belong(a: Activation, cfg: CycleConfig) -> bool:
    """Whether an activation inside a cycle's window can be one of its
    phases: not a long load, not a cycling session (a hob), not a short
    burst of heating power (a kettle)."""
    if a.cycling or getattr(a, "multiphase", False) or a.duration_s > cfg.long_s:
        return False
    return not (a.power_w >= cfg.heat_w and a.duration_s < cfg.min_phase_s)


class _Load:
    """The residual load per bucket, what the switched loads and the long
    activations leave of it above the base (``free``), and the power
    activations claim in a bucket."""

    def __init__(self, points, base_w, activations, known, cfg: CycleConfig, read=None):
        res = self.res = cfg.resolution_s
        # the level the absence of a use is read on: the points the step
        # detector read when they are given (a late solar reading set aside)
        self.level = LoadLevel(read or points, base_w, res)
        self.t0 = math.floor(points[0][0] / res) * res
        self.n = int((points[-1][0] - self.t0) // res) + 1
        self.load = _bucket_means(points, self.t0, self.n, res)
        self.base_w = base_w
        self.known = [k for k in known if getattr(k, "claims", True)]
        long_acts = [a for a in activations if a.duration_s > cfg.long_s]
        # activity: what is left above the base once the switched loads and
        # the long activations are taken out (the cycle's own activations stay in)
        self.free = [
            None if v is None else v - base_w - self.claimed(i, long_acts) for i, v in enumerate(self.load)
        ]

    def index(self, ts: float) -> int:
        return int((ts - self.t0) // self.res)

    def time(self, i: int) -> float:
        return self.t0 + i * self.res

    def claimed(self, i: int, acts: Iterable[Activation]) -> float:
        b0 = self.t0 + i * self.res
        res = self.res
        # a run-mode switched load (#79) is transparent: its cycle stays visible
        w = sum(k.energy_ws(b0, b0 + res) / res for k in self.known)
        return w + sum(
            a.overlap_energy_wh(b0, b0 + res) * 3600.0 / res
            for a in acts
            if a.end > b0 and a.start < b0 + res
        )

    def own(self, i: int, others: Sequence[Activation]) -> float:
        """The power above the base not claimed by ``others`` (0 without data)."""
        v = self.load[i] if 0 <= i < self.n else None
        return 0.0 if v is None else v - self.base_w - self.claimed(i, others)

    def absent(self, a: Activation) -> bool:
        """Whether the curve shows the use off in a whole minute of its span:
        the load above the base (switched loads out) holds less than half
        its power there (:meth:`~.activations.LoadLevel.absent`, on the
        points the step detector read, #189). The steps paired an up with a
        down that was not its end. Not told of a cycling session nor of a
        recognised cycle, whose power is not steady."""
        if a.cycling or getattr(a, "multiphase", False):
            return False
        return self.level.absent(a.start, a.end, a.power_w, taken=self._known_w)

    def _known_w(self, b0: float, b1: float) -> float:
        return sum(k.energy_ws(b0, b1) / (b1 - b0) for k in self.known)

    def own_power(
        self,
        i0: int,
        i1: int,
        others: Sequence[Activation],
        heats: Sequence[Activation],
        local: float,
        tol: float,
    ) -> list[float]:
        """A cycle's own power in the buckets ``[i0, i1)``: what the load
        draws above the base and the load around it (``local``), without the
        switched loads and what ``others`` claim there. A use the steps
        paired wrongly over one of its heatings (``heats``) is not taken out
        of it (#182): an up of 770 W before the heating paired with a down
        of that size an hour after it, the use itself off in between, would
        make a heating of 2 kW read 1.3 kW. Such a use is known by the curve
        (:meth:`absent`), and while a heating the curve holds (within
        ``tol``) runs, it claims at most what the load holds besides the
        heating and the other uses. A use that does run during the heating
        is on the curve above it, and is taken out whole."""
        res = self.res
        span = (min((a.start for a in heats), default=0.0), max((a.end for a in heats), default=0.0))
        doubt = [a for a in others if a.start < span[1] and a.end > span[0] and self.absent(a)]
        if doubt:
            ids = {id(a) for a in doubt}
            others = [a for a in others if id(a) not in ids]
        out = []
        for i in range(i0, i1):
            v = self.load[i] if 0 <= i < self.n else None
            if v is None:
                out.append(0.0)
                continue
            own = v - self.base_w - self.claimed(i, others) - local
            if doubt:
                b0 = self.t0 + i * res
                claim = self.claimed(i, doubt) - self.claimed(i, ())
                heat = sum(
                    a.overlap_energy_wh(b0, b0 + res) * 3600.0 / res
                    for a in heats
                    if a.end > b0 and a.start < b0 + res
                )
                if heat > 0.0 and own >= (1.0 - tol) * heat:
                    claim = min(claim, max(own - heat, 0.0))
                own -= claim
            out.append(max(own, 0.0))
        return out

    def around(
        self, i0: int, i1: int, others: Sequence[Activation], cfg: CycleConfig
    ) -> tuple[float | None, float | None]:
        """The medians of what the load draws above the base (not claimed by
        ``others``) in the ``local_base_s`` before ``[i0, i1)`` and after it
        (None without data)."""
        k = max(int(cfg.local_base_s // self.res), 1)
        sides: list[float | None] = []
        for a, b in ((i0 - k, i0), (i1, i1 + k)):
            vals = [self.own(j, others) for j in range(max(a, 0), min(b, self.n)) if self.load[j] is not None]
            sides.append(statistics.median(vals) if vals else None)
        return sides[0], sides[1]

    def local_base(self, i0: int, i1: int, others: Sequence[Activation], cfg: CycleConfig) -> float:
        """What the load around ``[i0, i1)`` draws above the base (not
        claimed by ``others``): the lower of the medians of the windows
        before and after it, at least 0."""
        sides = [v for v in self.around(i0, i1, others, cfg) if v is not None]
        return max(min(sides), 0.0) if sides else 0.0


def _similar(a: Activation, b: Activation, tol: float) -> bool:
    return abs(a.power_w - b.power_w) <= tol * max(a.power_w, b.power_w)


def _is_burst(a: Activation, cfg: CycleConfig) -> bool:
    """A steady burst of heating power shorter than a phase: a kettle, or a
    short run of an appliance's heating element (what :func:`_may_belong`
    leaves out of a cycle)."""
    return (
        not a.cycling
        and not getattr(a, "multiphase", False)
        and a.power_w >= cfg.heat_w
        and a.duration_s < cfg.min_phase_s
    )


def _changeover(b: Activation, h: Activation, cfg: CycleConfig) -> bool:
    """``b`` starts as ``h`` ends, or ends as it starts (within
    ``changeover_s``), at another power: one appliance switching from one
    heating element to another (a second load switched on by chance in that
    minute is the rare case)."""
    near = 0.0 <= b.start - h.end <= cfg.changeover_s or 0.0 <= h.start - b.end <= cfg.changeover_s
    return near and not _similar(b, h, cfg.bridge_tol)


def _chains(heats: Sequence[Activation], cfg: CycleConfig) -> list[list[Activation]]:
    """The heatings (in start order) chained by power: each one joins the
    chain whose last heating is of its power (``bridge_tol``) and ended at
    most ``bridge_s`` before its start, the closest in power of such chains,
    or starts one. The chains may interleave (#132): what heats at another
    power between two heatings of an appliance, or over them, is in a chain
    of its own. A chain never spans more than the longest cycle (#161): one
    that does (two runs back to back, a heater cycling for hours) is cut
    (:func:`_cut`), instead of a chain no cycle fits. Returned in the order
    of their first heating."""
    chains: list[list[Activation]] = []
    for a in heats:
        near = [
            c for c in chains if a.start - c[-1].end <= cfg.bridge_s and _similar(a, c[-1], cfg.bridge_tol)
        ]
        if near:
            # the closest in power, then the latest (#161): a heating of
            # 1.96 kW after one of 2.09 kW and a 1.74 kW use that ended last
            # is the former's, though within the tolerance of both
            min(near, key=lambda c: (abs(a.power_w - c[-1].power_w), -c[-1].end)).append(a)
        else:
            chains.append([a])
    longest = cfg.max_cycle_s - cfg.resolution_s
    out = [piece for c in chains for piece in _cut(c, longest)]
    out.sort(key=lambda c: c[0].start)  # stable: equal starts keep their order
    return out


def _cut(chain: list[Activation], longest: float) -> list[list[Activation]]:
    """A chain of heatings that spans more than ``longest`` holds more than a
    cycle, and is cut in two between the heatings that leave the longer of
    the two pieces the shortest (#177), each piece cut again while too long.
    Two runs back to back are two pieces of about one length, whatever the
    number of heatings of each: h1 h2 | h1 h2, and with a kettle of that
    power an hour before the first run, k h1 h2 | h1 h2. Cutting at the
    heating that makes the chain too long (add-on 0.47.0) gave h1 h2 h1 | h2
    for the former. Between two cuts as good, the one in the longest pause,
    then the latest."""
    if len(chain) < 2 or chain[-1].end - chain[0].start <= longest:
        return [chain]
    k = min(
        range(1, len(chain)),
        key=lambda k: (
            max(chain[k - 1].end - chain[0].start, chain[-1].end - chain[k].start),
            chain[k - 1].end - chain[k].start,
            -k,
        ),
    )
    return [*_cut(chain[:k], longest), *_cut(chain[k:], longest)]


def _same_power(a: Sequence[Activation], b: Sequence[Activation], cfg: CycleConfig) -> bool:
    """Two chains with heatings of about the same power: two runs of one
    appliance, as far as the curve tells."""
    return any(_similar(x, y, cfg.bridge_tol) for x in a for y in b)


def _second_elements(
    chains: list[list[Activation]], activations: Sequence[Activation], cfg: CycleConfig
) -> set[int]:
    """Adds to each chain the bursts of its second element (#151) and returns
    their ids: the bursts in a changeover with one of its heatings (they show
    the element and its power), and those of that power (``bridge_tol``) that
    start after its first heating and at most ``bridge_s`` after its last
    one, whatever heats in between (#132). A burst of another power (a
    kettle), or next to a cycle that showed no second element, is left
    alone."""
    bursts = sorted((a for a in activations if _is_burst(a, cfg)), key=lambda a: a.start)
    added: set[int] = set()
    if not bursts:
        return added
    for chain in chains:
        shown = [b for b in bursts if id(b) not in added and any(_changeover(b, h, cfg) for h in chain)]
        if not shown:
            continue
        first, last = chain[0].start, chain[-1].end + cfg.bridge_s
        more = [
            b
            for b in bursts
            if id(b) not in added
            and not any(b is x for x in shown)
            and first <= b.start <= last
            and any(_similar(b, x, cfg.bridge_tol) for x in shown)
        ]
        added.update(id(b) for b in [*shown, *more])
        chain.extend([*shown, *more])
        chain.sort(key=lambda a: a.start)
    return added


def find_cycles(
    points: Sequence[tuple[float, float]],
    base_w: float,
    activations: Sequence[Activation],
    known: Iterable = (),
    start: float | None = None,
    end: float | None = None,
    config: CycleConfig | None = None,
    carried: bool = False,
    read: Sequence[tuple[float, float]] | None = None,
) -> list[Cycle]:
    """Candidate cycles starting in ``[start, end)`` (see the module docstring).

    ``points`` is the residual load, ``activations`` the day's activations
    (sessions and pairs), ``known`` the switched loads (``energy_ws(start, end)``
    and ``claims``). A cycle is not cut at ``end``: with ``points`` and
    ``activations`` that go on after it, one that starts before ``end`` is
    found whole (#131). With ``carried``, those that began before ``start``
    and end after it are returned too, marked ``carried``. ``read``: the
    points the step detector read (a late solar reading set aside, #86),
    for the test of a use the curve shows off (:meth:`_Load.absent`);
    ``points`` without them."""
    cfg = config or CycleConfig()
    anchors = sorted((a for a in activations if _is_anchor(a, cfg)), key=lambda a: a.start)
    if not points or not anchors:
        return []
    L = _Load(points, base_w, activations, known, cfg, read)
    res, t0, n = L.res, L.t0, L.n
    active = [f is not None and f >= cfg.low_w for f in L.free]
    gap = int(cfg.max_gap_s // res)
    segments: list[tuple[int, int]] = []  # [i0, i1) bucket ranges
    i = 0
    while i < n:
        if not active[i]:
            i += 1
            continue
        j = i + 1
        last = i
        while j < n and j - last <= gap:
            if active[j]:
                last = j
            j += 1
        segments.append((i, last + 1))
        i = last + 1

    # the heating phases of one cycle: heatings of about the same power not
    # far apart, whatever runs between them (the pump of a dishwasher may be
    # under the noise, another appliance may heat at another power, #132); a
    # cycle is looked for around each such chain, in the order of their first
    # heating
    chains = _chains([a for a in anchors if _may_belong(a, cfg)], cfg)
    # two chains of one power are two runs of an appliance, kept apart
    same = [
        [k for k, x in enumerate(chains) if k != c and _same_power(x, chain, cfg)]
        for c, chain in enumerate(chains)
    ]
    # ... and the short heatings of a second element the cycle showed (#151)
    element = _second_elements(chains, activations, cfg)
    # a heating is of one chain: in the window of another it is not a member
    owner = {id(a): c for c, chain in enumerate(chains) for a in chain}

    def belongs(a: Activation, c: int) -> bool:
        return owner.get(id(a), c) == c and (id(a) in element or _may_belong(a, cfg))

    def heating(a: Activation) -> bool:
        return _is_anchor(a, cfg) or (id(a) in element and a.duration_s >= cfg.topup_min_s)

    def segment_of(ts: float) -> tuple[int, int] | None:
        k = L.index(ts)
        return next(((i0, i1) for i0, i1 in segments if i0 <= k < i1), None)

    def up(ts: float) -> int:
        return int(math.ceil((ts - t0) / res))

    # bounded around the heating phases (a low load running next to the
    # cycle, a TV or a fridge, must not stretch it for hours), within the
    # activity around them, after the chains that ended before its first
    # heating and before the window of those that start after its last one.
    # A chain that heats between its heatings, or over one of them, does not
    # bound it (#132): two windows may then overlap. Two chains of one power
    # never do.
    spans = [(chain[0].start, chain[-1].end) for chain in chains]
    lows: list[int | None] = []
    for c, chain in enumerate(chains):
        first = segment_of(chain[0].start)
        if first is None or segment_of(chain[-1].end - res) is None:
            lows.append(None)
            continue
        lo = max(first[0], L.index(chain[0].start - cfg.max_before_s))
        for k, (_, ended) in enumerate(spans):
            if k != c and (ended <= spans[c][0] or (k < c and k in same[c])):
                lo = max(lo, up(ended))
        lows.append(lo)
    windows: list[tuple[int, int, int]] = []
    for c, chain in enumerate(chains):
        lo = lows[c]
        if lo is None:
            continue
        hi = min(segment_of(chain[-1].end - res)[1], up(chain[-1].end + cfg.max_after_s))
        for k, (began, _) in enumerate(spans):
            if k != c and lows[k] is not None and (began >= spans[c][1] or (k > c and k in same[c])):
                hi = min(hi, lows[k])
        if hi > lo:
            windows.append((lo, hi, c))

    out: list[Cycle] = []
    for i0, i1, c in windows:
        chain = chains[c]
        seg0, seg1 = t0 + i0 * res, t0 + i1 * res
        if seg1 - seg0 < cfg.min_cycle_s:
            continue
        members = [a for a in activations if a.start >= seg0 - res and a.end <= seg1 + res and belongs(a, c)]
        ids = {id(a) for a in members}
        others = [a for a in activations if id(a) not in ids]
        # its own power: above what the load around it draws
        local = L.local_base(i0, i1, others, cfg)
        raw = L.own_power(i0, i1, others, [a for a in members if heating(a)], local, cfg.bridge_tol)
        # trimmed to its first and last active minute
        on = [k for k, p in enumerate(raw) if p >= cfg.low_w]
        if not on:
            continue
        i0, i1, raw = i0 + on[0], i0 + on[-1] + 1, raw[on[0] : on[-1] + 1]
        # the low activity after its last heating does not make it too long
        # (a load running on beside it): it is cut at the longest cycle
        longest = int(cfg.max_cycle_s // res)
        if len(raw) > longest:
            heats = [a for a in chain if heating(a)]
            last = up(max(a.end for a in heats))
            if last - i0 > longest and last - longest <= L.index(min(a.start for a in heats)):
                # ... nor does the one before its first heating, when the
                # heatings alone leave no room for it (#161)
                raw, i0 = raw[last - longest - i0 :], last - longest
            if last - i0 <= longest:
                on = [k for k, p in enumerate(raw[:longest]) if p >= cfg.low_w]
                i0, i1, raw = i0 + on[0], i0 + on[-1] + 1, raw[on[0] : on[-1] + 1]
        seg0, seg1 = t0 + i0 * res, t0 + i1 * res
        if not cfg.min_cycle_s <= seg1 - seg0 <= cfg.max_cycle_s:
            continue
        before = start is not None and seg0 < start
        if end is not None and seg0 >= end:
            continue  # the day of its start reports it
        if before and not (carried and seg1 > start):
            continue
        members = [a for a in members if a.start >= seg0 - res and a.end <= seg1 + res]
        heat = [a for a in members if heating(a)]
        if not any(_is_anchor(a, cfg) for a in heat):
            continue
        # what it draws under the heating power outside its heatings: its low
        # activity. A heating the steps did not pair whole (a water heater
        # for three hours, of which they made a use of 50 minutes) is none (#177)
        low_s = low_ws = heat_ws = 0.0
        for k, p in enumerate(raw):
            b0 = seg0 + k * res
            if any(a.start < b0 + res and a.end > b0 for a in heat):
                heat_ws += p * res
            elif cfg.low_w <= p < cfg.heat_w:
                low_s += res
                low_ws += p * res
        # two heatings apart need no activity between them: it may be under the noise
        apart = max(a.start for a in heat) - min(a.end for a in heat) >= cfg.min_phase_s
        if not apart:
            if low_s < cfg.min_low_s:
                continue
            # one heating, and the low activity is all that makes it a cycle:
            # not when the house goes on drawing it after the candidate's end
            # and it weighs more than the heating (a kettle or an oven, then
            # the evening's lights and television, #177)
            after = L.around(i0, i1, others, cfg)[1]
            if low_ws > heat_ws and after is not None and after - local >= cfg.low_w:
                continue
        phases = _phases(raw, seg0, res, members, cfg)
        if not any(p.kind == HEAT for p in phases):
            continue
        # nothing heats for that long in a cycle (as the activations, ``long_s``)
        if any(p.kind == HEAT and p.duration_s > cfg.long_s for p in phases):
            continue
        out.append(
            Cycle(
                start=seg0,
                end=seg1,
                resolution_s=res,
                profile=[round(p, 1) for p in raw],
                phases=phases,
                members=members,
                carried=before,
            )
        )
    return out


# ---------------------------------------------------------------------------
# 2. phases
# ---------------------------------------------------------------------------
def _phases(
    profile: Sequence[float], start: float, res: float, members: Sequence[Activation], cfg: CycleConfig
) -> list[Phase]:
    """The phases of a cycle's profile (:func:`segment`), its short heatings
    kept (#151). Among its members, the bursts of heating power (a second
    element's) that last ``topup_min_s`` are heatings: their heating run is a
    phase whatever its length. And a heating phase made of bursts alone
    takes their start, their summed duration and their mean power: the mean
    of a few minute buckets, their edges included, says little of a heating
    of four minutes, and the heatings of a programme are compared on their
    power (:func:`find_skeletons`)."""
    bursts = [a for a in members if _is_burst(a, cfg)]
    if not bursts:
        return segment(profile, res, cfg)
    keep = [
        (int((a.start - start) // res), int(math.ceil((a.end - start) / res)))
        for a in bursts
        if a.duration_s >= cfg.topup_min_s
    ]
    long = [a for a in members if a.power_w >= cfg.heat_w and not _is_burst(a, cfg)]
    out = []
    for p in segment(profile, res, cfg, keep):
        p0, p1 = start + p.offset_s, start + p.offset_s + p.duration_s
        inside = [a for a in bursts if a.start < p1 and a.end > p0]
        if p.kind == HEAT and inside and not any(a.start < p1 and a.end > p0 for a in long):
            on = sum(a.duration_s for a in inside)
            power = sum(a.power_w * a.duration_s for a in inside) / on
            p = Phase(HEAT, max(min(a.start for a in inside) - start, 0.0), on, power)
        out.append(p)
    return out


def segment(
    profile: Sequence[float],
    res: float = 60.0,
    config: CycleConfig | None = None,
    keep: Sequence[tuple[int, int]] = (),
) -> list[Phase]:
    """Phases of a per-bucket power profile (idle runs left out). ``keep``:
    bucket ranges ``[i0, i1)`` where a heating run is a phase whatever its
    length (a known short heating, #151)."""
    cfg = config or CycleConfig()
    if not profile:
        return []

    def rank(p: float) -> int:
        return 2 if p >= cfg.heat_w else 1 if p >= cfg.low_w else 0

    raw = [rank(p) for p in profile]
    # median of three: a single-bucket blip does not make a phase
    ranks = list(raw)
    for i in range(1, len(raw) - 1):
        ranks[i] = sorted(raw[i - 1 : i + 2])[1]
    runs: list[list[int]] = []  # [rank, i0, i1)
    for i, r in enumerate(ranks):
        if runs and runs[-1][0] == r:
            runs[-1][2] = i + 1
        else:
            runs.append([r, i, i + 1])

    def mean(run) -> float:
        return sum(profile[run[1] : run[2]]) / (run[2] - run[1])

    def held(run) -> bool:
        return run[0] == 2 and any(run[1] < i1 and run[2] > i0 for i0, i1 in keep)

    min_len = max(int(round(cfg.min_phase_s / res)), 1)
    while len(runs) > 1:
        short = [(r[2] - r[1], k) for k, r in enumerate(runs) if r[2] - r[1] < min_len and not held(r)]
        if not short:
            break
        _, k = min(short)
        m = mean(runs[k])
        neighbours = [j for j in (k - 1, k + 1) if 0 <= j < len(runs)]
        j = min(neighbours, key=lambda j: (abs(mean(runs[j]) - m), j))
        a, b = sorted((j, k))
        rank_kept = runs[j][0]
        runs[a : b + 1] = [[rank_kept, runs[a][1], runs[b][2]]]
        # neighbours of the same rank join
        merged: list[list[int]] = []
        for r in runs:
            if merged and merged[-1][0] == r[0]:
                merged[-1][2] = r[2]
            else:
                merged.append(r)
        runs = merged

    out = []
    for r, i0, i1 in runs:
        if r == 0:
            continue
        p = sum(profile[i0:i1]) / (i1 - i0)
        out.append(Phase(HEAT if p >= cfg.heat_w else MOTOR, i0 * res, (i1 - i0) * res, p))
    return out


# ---------------------------------------------------------------------------
# 3. distance between phase sequences
# ---------------------------------------------------------------------------
def _lnr(a: float, b: float) -> float:
    return abs(math.log(max(a, 1e-3) / max(b, 1e-3))) / _LN2


def phase_cost(a: Phase, b: Phase) -> float:
    """0 for identical phases; 1 for a power ratio of 2 (or a duration ratio
    of 4); at most 3."""
    return min(_lnr(a.power_w, b.power_w) + 0.5 * _lnr(a.duration_s, b.duration_s), _SKIP)


def _dtw(a: Sequence[Phase], b: Sequence[Phase]) -> tuple[float, list[tuple[int, int]]]:
    """Dynamic time warping where each phase weighs its share of its cycle's
    energy, counted once: a pair costs ``(wa + wb) / 2 x phase_cost`` when
    both phases are new, ``wa / 2 x ...`` when only ``a``'s phase is (it is
    aligned to a ``b`` phase already used), and so on. A short low-power
    phase (a fridge starting next to the cycle, a heating split in two)
    costs little. Leading and trailing phases of either side can be
    skipped at the highest cost (3) times their weight. Returns the total cost and the
    alignment path (skipped phases are not in it)."""
    n, m = len(a), len(b)
    ea = sum(p.energy_kwh for p in a) or 1.0
    eb = sum(p.energy_kwh for p in b) or 1.0
    wa = [0.5 * p.energy_kwh / ea for p in a]
    wb = [0.5 * p.energy_kwh / eb for p in b]
    ca, cb = _centers(a), _centers(b)

    def cost(i: int, j: int) -> float:
        # what the phases are, and when in the cycle (the second heating of
        # a dishwasher is not the only one of a washing machine)
        return min(phase_cost(a[i], b[j]) + _TIMING * abs(ca[i] - cb[j]), _SKIP)

    inf = math.inf
    d = [[inf] * (m + 1) for _ in range(n + 1)]
    d[0][0] = 0.0
    for i in range(1, n + 1):
        d[i][0] = d[i - 1][0] + _SKIP * wa[i - 1]
    for j in range(1, m + 1):
        d[0][j] = d[0][j - 1] + _SKIP * wb[j - 1]
    for i in range(1, n + 1):
        row, prev = d[i], d[i - 1]
        for j in range(1, m + 1):
            c = cost(i - 1, j - 1)
            row[j] = min(
                prev[j - 1] + (wa[i - 1] + wb[j - 1]) * c,
                prev[j] + wa[i - 1] * c,
                row[j - 1] + wb[j - 1] * c,
            )
    # open end: the last phases of one side may be skipped
    ends = [(d[n][m], n, m)]
    tail = 0.0
    for i in range(n - 1, 0, -1):
        tail += _SKIP * wa[i]
        ends.append((d[i][m] + tail, i, m))
    tail = 0.0
    for j in range(m - 1, 0, -1):
        tail += _SKIP * wb[j]
        ends.append((d[n][j] + tail, n, j))
    total, i, j = min(ends)
    path = []
    while i > 0 and j > 0:
        path.append((i - 1, j - 1))
        c = cost(i - 1, j - 1)
        options = (
            (d[i - 1][j - 1] + (wa[i - 1] + wb[j - 1]) * c, 0, i - 1, j - 1),
            (d[i - 1][j] + wa[i - 1] * c, 1, i - 1, j),
            (d[i][j - 1] + wb[j - 1] * c, 2, i, j - 1),
        )
        _, _, i, j = min(options)
    path.reverse()
    return total, path


def _centers(phases: Sequence[Phase]) -> list[float]:
    """Middle of each phase, as a fraction of the cycle's span."""
    if not phases:
        return []
    t0 = min(p.offset_s for p in phases)
    span = max(p.offset_s + p.duration_s for p in phases) - t0 or 1.0
    return [(p.offset_s + p.duration_s / 2 - t0) / span for p in phases]


def _total(phases: Sequence[Phase]) -> tuple[float, float]:
    """Energy (kWh) and span (s) of a phase sequence."""
    energy = sum(p.energy_kwh for p in phases)
    span = max((p.offset_s + p.duration_s for p in phases), default=0.0) - min(
        (p.offset_s for p in phases), default=0.0
    )
    return energy, span


def distance(a: Sequence[Phase], b: Sequence[Phase]) -> float:
    """Distance between two cycles' phase sequences (0 = identical): the
    energy-weighted DTW cost, plus the energy and span ratios; or, when it is
    smaller, the distance of their heating phases alone
    (:func:`skeleton_distance`)."""
    if not a or not b:
        return math.inf
    cost, _ = _dtw(a, b)
    ea, sa = _total(a)
    eb, sb = _total(b)
    full = cost + 0.5 * _lnr(ea, eb) + 0.25 * _lnr(max(sa, 1.0), max(sb, 1.0))
    return min(full, skeleton_distance(a, b))


MAX_SKELETON = 4  # heating phases of a skeleton, at most


def skeleton(phases: Sequence[Phase]) -> list[Phase]:
    """The heating phases of a cycle when there are 2 to ``MAX_SKELETON`` of
    them (its skeleton), else none: a single heating says too little, a
    heater cycling on its thermostat is no skeleton."""
    heats = [p for p in phases if p.kind == HEAT]
    return heats if 2 <= len(heats) <= MAX_SKELETON else []


def skeleton_distance(a: Sequence[Phase], b: Sequence[Phase], config: CycleConfig | None = None) -> float:
    """Distance between the skeletons of two cycles (inf without one each,
    or with a different number of heatings): per heating, weighed by its
    share of the heating energy, ``|log2 power ratio| + 0.5 |log2 duration
    ratio|``, plus for the second and the next ones half the gap between
    their delays from the first heating, in tolerances (``skeleton_tol_s``,
    or ``skeleton_tol`` of the delay when larger), capped at 3.

    A dishwasher's low phases (a pump of a few tens of watts) are often
    under the noise of the curve or mixed with the loads around it, and its
    energy is in its heatings: two cycles of one programme heat at the same
    delays, whatever else the house draws."""
    cfg = config or CycleConfig()
    ha, hb = skeleton(a), skeleton(b)
    if not ha or len(ha) != len(hb):
        return math.inf
    ea = sum(p.energy_kwh for p in ha) or 1.0
    eb = sum(p.energy_kwh for p in hb) or 1.0
    total = 0.0
    for i, (x, y) in enumerate(zip(ha, hb, strict=True)):
        c = _lnr(x.power_w, y.power_w) + 0.5 * _lnr(x.duration_s, y.duration_s)
        if i:
            dx, dy = x.offset_s - ha[0].offset_s, y.offset_s - hb[0].offset_s
            c += 0.5 * abs(dx - dy) / max(cfg.skeleton_tol_s, cfg.skeleton_tol * max(dx, dy))
        total += 0.5 * (x.energy_kwh / ea + y.energy_kwh / eb) * min(c, _SKIP)
    return total


# ---------------------------------------------------------------------------
# 4. templates (the registry) and attribution (the daily analysis)
# ---------------------------------------------------------------------------
@dataclass
class Sample:
    """A stored candidate cycle, weighted by its age (registry input)."""

    day: str
    start: float
    end: float
    energy_kwh: float
    phases: list[Phase]
    weight: float
    # a cycle found inside a candidate that holds more than it (:func:`adopt`)
    part: bool = False

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def power(self) -> float:
        return max((p.power_w for p in self.phases), default=0.0)


def _wmedian(pairs: Iterable[tuple[float, float]]) -> float | None:
    items = sorted((v, w) for v, w in pairs if w > 0)
    if not items:
        return None
    half = sum(w for _, w in items) / 2.0
    acc = 0.0
    for v, w in items:
        acc += w
        if acc >= half:
            return v
    return items[-1][0]


def _medoid(members: list[Sample], cap: int = 40) -> Sample:
    """The member closest to the others (among the ``cap`` heaviest)."""
    pool = sorted(members, key=lambda s: (-s.weight, s.start))[:cap]
    if len(pool) <= 2:
        return pool[0]
    best, best_cost = pool[0], math.inf
    for s in pool:
        c = sum(o.weight * distance(s.phases, o.phases) for o in pool if o is not s)
        if c < best_cost - 1e-12:
            best, best_cost = s, c
    return best


def cluster(samples: Sequence[Sample], max_distance: float, iterations: int = 3) -> list[list[Sample]]:
    """Deterministic leader clustering with medoids: in start order, each
    sample joins the nearest medoid within ``max_distance`` or starts a new
    cluster; the medoids are recomputed and the samples reassigned."""
    ordered = sorted(samples, key=lambda s: (s.start, s.end))
    medoids: list[Sample] = []
    clusters: list[list[Sample]] = []
    for _ in range(max(iterations, 1)):
        groups: list[list[Sample]] = [[] for _ in medoids]
        reps = list(medoids)
        for s in ordered:
            best, best_d = None, math.inf
            for k, r in enumerate(reps):
                d = distance(s.phases, r.phases)
                if d <= max_distance and d < best_d:
                    best, best_d = k, d
            if best is None:
                reps.append(s)
                groups.append([s])
            else:
                groups[best].append(s)
        groups = [g for g in groups if g]
        new = [_medoid(g) for g in groups]
        stable = [id(x) for x in new] == [id(x) for x in medoids]
        medoids, clusters = new, groups
        if stable:
            break
    return clusters


def template_of(members: list[Sample], medoid: Sample | None = None) -> list[Phase]:
    """The medoid's phases, each one's power, duration and offset replaced by
    the weighted medians over the members' phases aligned to it. The cycles
    found inside a longer candidate (``part``) are left out when others are
    there: their low phases are that candidate's, with what else ran in it."""
    members = [s for s in members if not s.part] or members
    medoid = medoid if any(medoid is s for s in members) else _medoid(members)
    n = len(medoid.phases)
    powers: list[list[tuple[float, float]]] = [[] for _ in range(n)]
    durations: list[list[tuple[float, float]]] = [[] for _ in range(n)]
    offsets: list[list[tuple[float, float]]] = [[] for _ in range(n)]
    for s in members:
        _, path = _dtw(s.phases, medoid.phases)
        # the offsets from the first heating: a candidate may start at it (its
        # first low phase under the noise) or minutes before
        shift = next(
            (
                s.phases[i].offset_s - medoid.phases[j].offset_s
                for i, j in path
                if s.phases[i].kind == HEAT and medoid.phases[j].kind == HEAT
            ),
            0.0,
        )
        dur = [0.0] * n
        off: list[float | None] = [None] * n
        pw: list[list[float]] = [[] for _ in range(n)]
        for i, j in path:
            p = s.phases[i]
            dur[j] += p.duration_s
            pw[j].append(p.power_w)
            o = p.offset_s - shift
            off[j] = o if off[j] is None else min(off[j], o)
        for j in range(n):
            if pw[j]:
                powers[j].append((statistics.mean(pw[j]), s.weight))
                durations[j].append((dur[j], s.weight))
                offsets[j].append((off[j], s.weight))
    out = []
    for j, ph in enumerate(medoid.phases):
        p = _wmedian(powers[j]) or ph.power_w
        out.append(
            Phase(
                ph.kind,
                max(_wmedian(offsets[j]) or ph.offset_s, 0.0),
                _wmedian(durations[j]) or ph.duration_s,
                p,
            )
        )
    return out


def _inside(s: Sample, template: Sequence[Phase], cfg: CycleConfig) -> list[tuple[float, list[int]]]:
    """Where the heatings of ``template`` (its skeleton) are among the
    heating phases of ``s`` when it has more of them: ``(skeleton distance,
    indexes of the phases)``, one per phase that fits the first heating, each
    next heating being the phase that fits it nearest to where the template
    puts it (as :func:`find_skeletons` does among the activations)."""
    h = skeleton(template)
    heats = [(i, p) for i, p in enumerate(s.phases) if p.kind == HEAT]
    if not h or len(heats) <= len(h):
        return []
    out = []
    for i0, p0 in heats:
        if not _fits(p0, h[0], cfg):
            continue
        chosen = [(i0, p0)]
        for hi in h[1:]:
            delay = hi.offset_s - h[0].offset_s
            tol = max(cfg.skeleton_tol_s, cfg.skeleton_tol * delay)
            last = chosen[-1][1]
            near = [
                (abs(p.offset_s - p0.offset_s - delay), i, p)
                for i, p in heats
                if p.offset_s >= last.offset_s + last.duration_s
                and abs(p.offset_s - p0.offset_s - delay) <= tol
                and _fits(p, hi, cfg)
            ]
            if not near:
                break
            chosen.append(min(near, key=lambda x: x[:2])[1:])
        if len(chosen) < len(h):
            continue
        seen = [
            Phase(HEAT, h[0].offset_s + p.offset_s - p0.offset_s, p.duration_s, p.power_w) for _, p in chosen
        ]
        out.append((skeleton_distance(seen, h, cfg), [i for i, _ in chosen]))
    return out


def _part(s: Sample, template: Sequence[Phase], chosen: Sequence[int]) -> Sample:
    """The cycle of ``template`` inside ``s`` whose heatings are its phases
    ``chosen``: the span of the template from its first heating, those
    heatings and the low phases there (the other heatings are not its own)."""
    h0 = next(p for p in template if p.kind == HEAT)
    w0 = max(s.phases[chosen[0]].offset_s - h0.offset_s, 0.0)
    last = s.phases[chosen[-1]]
    w1 = max(w0 + max(p.offset_s + p.duration_s for p in template), last.offset_s + last.duration_s)
    w1 = min(w1, s.end - s.start)
    phases = []
    for i, p in enumerate(s.phases):
        if i in chosen:
            phases.append(Phase(HEAT, p.offset_s - w0, p.duration_s, p.power_w))
        elif p.kind != HEAT:
            a, b = max(p.offset_s, w0), min(p.offset_s + p.duration_s, w1)
            if b > a:
                phases.append(Phase(p.kind, a - w0, b - a, p.power_w))
    return Sample(
        day=s.day,
        start=s.start + w0,
        end=s.start + w1,
        energy_kwh=sum(p.energy_kwh for p in phases),
        phases=phases,
        weight=s.weight,
        part=True,
    )


def adopt(
    clusters: Sequence[list[Sample]],
    max_distance: float,
    min_size: int,
    seed: int = 2,
    config: CycleConfig | None = None,
) -> list[list[Sample]]:
    """The cycles of the clusters found inside the candidates that recur
    nowhere (#161). A candidate may hold more than a cycle: an unrelated
    heating of the cycle's own power between its heatings, which nothing on
    the day's curve tells from a heating of it; two runs back to back; the
    heatings of a morning chained together. Its phases are then like no
    other candidate's, and it is in a cluster of its own. What tells the
    cycle in it is the other days: the heatings of a programme seen whole at
    least ``seed`` times (a cluster of that many candidates whose template
    has a skeleton), at their delays.

    For each candidate of a cluster smaller than ``min_size`` (not
    recurring) with more heating phases than such a template, the template's
    heatings are looked for among them (:func:`_inside`); within
    ``max_distance``, the clusters that recur (``min_size``) first (#177),
    then nearest first and a heating phase used once, the part of the
    candidate they span (:func:`_part`, marked ``part``) joins the cluster,
    and the candidate leaves its own. A cluster that gave a candidate away
    adopts nothing, and one that adopted gives nothing away. No cluster is made this way,
    and the templates stay those of the candidates that are a cycle whole
    (:func:`template_of`). Returns the clusters (the empty ones left out)."""
    cfg = config or CycleConfig()
    clusters = [list(c) for c in clusters]
    templates = {k: t for k, c in enumerate(clusters) if len(c) >= seed and skeleton(t := template_of(c))}
    if not templates:
        return clusters
    home = {id(s): j for j, c in enumerate(clusters) for s in c}
    found = []
    for j, c in enumerate(clusters):
        if len(c) >= min_size:
            continue
        for s in c:
            for k, t in templates.items():
                if k == j:
                    continue
                for d, chosen in _inside(s, t, cfg):
                    if d <= max_distance:
                        found.append((len(clusters[k]) < min_size, d, s.start, k, chosen, s))
    used: set[tuple[int, int]] = set()
    gone: set[int] = set()
    left: set[int] = set()  # clusters a candidate left
    grown: set[int] = set()  # clusters a part joined
    parts: list[tuple[int, Sample]] = []
    # the programmes that recur first, then the nearest (#177): a programme
    # seen twice does not take the heatings of one seen three times; and a
    # cluster that gave a candidate away adopts nothing, as one that adopted
    # gives nothing away (its parts would be a cluster of their own)
    for _, _, _, k, chosen, s in sorted(found, key=lambda x: x[:5]):
        j = home[id(s)]
        if k in left or j in grown or any((id(s), i) in used for i in chosen):
            continue
        used.update((id(s), i) for i in chosen)
        gone.add(id(s))
        left.add(j)
        grown.add(k)
        parts.append((k, _part(s, templates[k], chosen)))
    for k, part in parts:
        clusters[k].append(part)
    return [m for c in clusters if (m := [s for s in c if id(s) not in gone])]


def between(s: Sample, others: Iterable[Sample]) -> bool:
    """Whether ``s``, a candidate of a single heating, heats between two
    heatings of one of ``others`` (#161): the low activity around its heating
    is then that cycle's as far as the curve tells (the two candidates share
    those minutes, #132), and it shows no appliance of its own."""
    heats = [p for p in s.phases if p.kind == HEAT]
    if len(heats) != 1:
        return False
    a = s.start + heats[0].offset_s
    b = a + heats[0].duration_s
    for o in others:
        if o is s or o.end <= a or o.start >= b:
            continue
        spans = [
            (o.start + p.offset_s, o.start + p.offset_s + p.duration_s) for p in o.phases if p.kind == HEAT
        ]
        if any(y <= a for _, y in spans) and any(x >= b for x, _ in spans):
            return True
    return False


def match(phases: Sequence[Phase], templates: Mapping[str, Sequence[Phase]], max_distance: float):
    """``(template id, distance)`` of the nearest template within
    ``max_distance``, or ``(None, None)``."""
    near = _near(phases, templates, max_distance)
    return (near[0][1], near[0][0]) if near else (None, None)


def _near(
    phases: Sequence[Phase], templates: Mapping[str, Sequence[Phase]], max_distance: float
) -> list[tuple[float, str]]:
    """``(distance, template id)`` of the templates within ``max_distance``,
    nearest first."""
    out = [(distance(phases, templates[tid]), tid) for tid in sorted(templates)]
    return sorted(x for x in out if x[0] <= max_distance)


def _measured_w(cycle: Cycle, phase: Phase, cfg: CycleConfig) -> tuple[float | None, float | None]:
    """What the steps measured under a phase of the cycle, and what the curve
    holds in it without them. The first is the power of the cycle's
    heating-like members while one of them is on in the phase (two that run
    together add up, a heating that starts in two steps; two in a row
    average, by their time in the phase): None when none is on in it. The
    second is the cycle's power in the buckets of the phase where none of
    them is on: None under ``topup_min_s`` of such buckets (too little to
    tell a heating)."""
    res = cycle.resolution_s
    p0 = cycle.start + phase.offset_s
    p1 = p0 + phase.duration_s
    heats = sorted(
        (m for m in cycle.members if _heat_like(m, cfg) and m.end > p0 and m.start < p1),
        key=lambda m: m.start,
    )
    on_s = 0.0
    last = p0
    for m in heats:
        a, b = max(m.start, last), min(m.end, p1)
        if b > a:
            on_s += b - a
            last = b
    if on_s <= 0.0:
        return None, None
    measured = sum(m.overlap_energy_wh(p0, p1) for m in heats) * 3600.0 / on_s
    k0 = max(int(phase.offset_s // res), 0)
    k1 = min(int(math.ceil((phase.offset_s + phase.duration_s) / res)), len(cycle.profile))
    bare = [
        cycle.profile[k]
        for k in range(k0, k1)
        if not any(m.start < cycle.start + (k + 1) * res and m.end > cycle.start + k * res for m in heats)
    ]
    alone = sum(bare) / len(bare) if len(bare) * res >= cfg.topup_min_s else None
    return measured, alone


def heatings_held(cycle: Cycle, template: Sequence[Phase], config: CycleConfig | None = None) -> bool:
    """Whether the steps hold the heatings the distance aligned (#204). A
    phase's power is read on the curve minute by minute: over a busy hour
    the loads add up, and a pair of 1.6 kW among the loads of a meal being
    cooked reads as a heating phase of 2.2 kW, the power of a dishwasher's
    template. In each heating phase of the cycle aligned with a heating of
    the template, what the steps measured under it (:func:`_measured_w`)
    must be at least ``heating_share`` of the phase's power: an element has
    one power, and its phase is that power and a pump.

    Not judged: a heating phase the steps made no use under (the curve is
    all there is), and one that draws the template's heating (that share of
    it) in the minutes where none of those uses is on. There the heating is
    not theirs: the steps missed it, and paired a smaller load that ran over
    it (a hob switched on five minutes into a washing machine's heating)."""
    cfg = config or CycleConfig()
    _, path = _dtw(cycle.phases, template)
    for i, j in path:
        p, q = cycle.phases[i], template[j]
        if p.kind != HEAT or q.kind != HEAT:
            continue
        measured, alone = _measured_w(cycle, p, cfg)
        if measured is None or measured >= cfg.heating_share * p.power_w:
            continue
        if alone is None or alone < cfg.heating_share * q.power_w:
            return False
    return True


def trimmed(cycle: Cycle, template: Sequence[Phase]) -> Cycle:
    """The cycle without its leading and trailing phases the template does
    not align (a fridge or a TV running next to it)."""
    _, path = _dtw(cycle.phases, template)
    if not path:
        return cycle
    first, last = path[0][0], path[-1][0]
    if first == 0 and last == len(cycle.phases) - 1:
        return cycle
    res = cycle.resolution_s
    i0 = int(cycle.phases[first].offset_s // res)
    p = cycle.phases[last]
    i1 = int(math.ceil((p.offset_s + p.duration_s) / res))
    start, end = cycle.start + i0 * res, cycle.start + i1 * res
    shift = i0 * res
    return Cycle(
        start=start,
        end=end,
        resolution_s=res,
        profile=cycle.profile[i0:i1],
        phases=[
            Phase(x.kind, x.offset_s - shift, x.duration_s, x.power_w) for x in cycle.phases[first : last + 1]
        ],
        members=[a for a in cycle.members if a.start < end and a.end > start],
        carried=cycle.carried,
    )


def _shift(phases: Sequence[Phase], template: Sequence[Phase]) -> float:
    """Where the template's offsets fall in a cycle: its first heating
    aligned to the first heating it is aligned with (0 without one)."""
    _, path = _dtw(phases, template)
    for i, j in path:
        if phases[i].kind == HEAT and template[j].kind == HEAT:
            return phases[i].offset_s - template[j].offset_s
    return 0.0


def _activation(c: Cycle) -> CycleActivation:
    mean = sum(c.profile) / len(c.profile) if c.profile else 0.0
    return CycleActivation(
        start=c.start,
        end=c.end,
        power_w=round(mean, 1),
        signature=c.template,
        profile=list(c.profile),
        resolution_s=c.resolution_s,
        phases=list(c.phases),
    )


def absorb(cycles: Sequence[Cycle], activations: Sequence[Activation]) -> list[Activation]:
    """Each recognised cycle (``template`` set) replaces its member
    activations by one :class:`CycleActivation` (signature = the template
    id). Returns the new list of activations, in start order (unchanged
    without a cycle)."""
    if not cycles:
        return list(activations)
    absorbed = {id(a) for c in cycles for a in c.members}
    out = [a for a in activations if id(a) not in absorbed] + [_activation(c) for c in cycles]
    out.sort(key=lambda a: a.start)
    return out


def attribute(
    cycles: Sequence[Cycle],
    activations: list[Activation],
    templates: Mapping[str, Sequence[Phase]],
    config: CycleConfig | None = None,
) -> list[Activation]:
    """Match the candidates to the templates; a recognised cycle (trimmed to
    the phases its template aligns) replaces its member activations by one
    :class:`CycleActivation` (signature = the template id), and the
    candidate gets ``template`` and ``distance``. Two candidates may run over
    the same minutes (their heatings interleave, #132) and share what the
    load draws there besides their heatings: the nearest to its template is
    recognised first, and the next one does not count again what that one
    took (:func:`_left`); one that shares a member with a recognised cycle is
    left as it is. A template is a candidate's only when the steps hold its
    heatings (:func:`heatings_held`, #204): the nearest of those within the
    distance that do. Returns the new list of activations."""
    cfg = config or CycleConfig()
    if not templates:
        return list(activations)
    matched = []
    for k, c in enumerate(cycles):
        for d, tid in _near(c.phases, templates, cfg.match_distance):
            t = trimmed(c, templates[tid])
            if heatings_held(t, templates[tid], cfg):
                matched.append((d, c.start, k, tid, t))
                break
    absorbed: set[int] = set()
    made: list[Cycle] = []
    for d, _, k, tid, t in sorted(matched, key=lambda x: x[:4]):
        c = cycles[k]
        if any(id(a) in absorbed for a in t.members):
            continue
        c.template, c.distance = tid, d
        t.template, t.distance = tid, d
        absorbed.update(id(a) for a in t.members)
        shift = _shift(t.phases, templates[tid])
        made.append(capped(_left(t, made, cfg), templates[tid], shift, cfg))
    return absorb(made, activations)


# ---------------------------------------------------------------------------
# 5. recognition from the heating phases alone (the skeleton)
# ---------------------------------------------------------------------------
def _heat_like(a: Activation, cfg: CycleConfig) -> bool:
    return (
        not a.cycling
        and not getattr(a, "multiphase", False)
        and a.power_w >= cfg.heat_w
        and a.duration_s <= cfg.heat_max_s
    )


def _fits(a: Activation, h: Phase, cfg: CycleConfig) -> bool:
    lo, hi = cfg.skeleton_duration
    return (
        abs(a.power_w - h.power_w) <= cfg.skeleton_power_tol * h.power_w
        and lo * h.duration_s <= a.duration_s <= hi * h.duration_s
    )


def _cap_w(template: Sequence[Phase], offset: float, heating: bool, cfg: CycleConfig) -> float:
    """What a recognised cycle may draw at ``offset`` besides its heating
    members, ``low_cap`` times: 0 outside the template's phases; during one
    of its heating members (``heating``), its pump (the median of the
    template's low phases); else the template's low phase there, or its
    heating phase when it has only that there (a heating the steps missed)."""
    here = [p for p in template if p.offset_s <= offset < p.offset_s + p.duration_s]
    if not here:
        return 0.0
    if heating:
        lows = [p.power_w for p in template if p.kind == MOTOR]
        return cfg.low_cap * (statistics.median(lows) if lows else 0.0)
    low = [p.power_w for p in here if p.kind == MOTOR]
    return cfg.low_cap * max(low or [p.power_w for p in here])


def _heat_w(cycle: Cycle, k: int, cfg: CycleConfig) -> float:
    """What the heating members of a cycle draw in its bucket ``k`` (at most
    its power there)."""
    res = cycle.resolution_s
    b0 = cycle.start + k * res
    heat = sum(
        m.overlap_energy_wh(b0, b0 + res) * 3600.0 / res
        for m in cycle.members
        if _heat_like(m, cfg) and m.end > b0 and m.start < b0 + res
    )
    return min(heat, cycle.profile[k])


def _left(cycle: Cycle, made: Sequence[Cycle], cfg: CycleConfig) -> Cycle:
    """The cycle without what the recognised cycles ``made`` took of the load
    it shares with them (#132): their power outside their heating members
    (the heatings are activations, each of one cycle) is taken out of its own
    outside its heating members. Unchanged when none overlaps it."""
    over = [m for m in made if m.start < cycle.end and cycle.start < m.end]
    if not over:
        return cycle
    res = cycle.resolution_s
    profile = []
    for k, p in enumerate(cycle.profile):
        b0 = cycle.start + k * res
        taken = 0.0
        for m in over:
            j = int(round((b0 - m.start) / res))
            if 0 <= j < len(m.profile):
                taken += m.profile[j] - _heat_w(m, j, cfg)
        heat = _heat_w(cycle, k, cfg)
        profile.append(round(heat + max(p - heat - taken, 0.0), 1))
    return Cycle(
        start=cycle.start,
        end=cycle.end,
        resolution_s=res,
        profile=profile,
        phases=cycle.phases,
        members=cycle.members,
        template=cycle.template,
        distance=cycle.distance,
        skeleton=cycle.skeleton,
        carried=cycle.carried,
    )


def capped(
    cycle: Cycle, template: Sequence[Phase], shift_s: float, config: CycleConfig | None = None
) -> Cycle:
    """The cycle with its power outside its heating members capped by the
    template (:func:`_cap_w`), the template's offsets moved by ``shift_s``
    (where its first heating is in the cycle); its phases segmented again."""
    cfg = config or CycleConfig()
    res = cycle.resolution_s
    profile = []
    for k, p in enumerate(cycle.profile):
        b0 = cycle.start + k * res
        heat = _heat_w(cycle, k, cfg)
        cap = _cap_w(template, b0 - cycle.start - shift_s, heat > 0, cfg)
        profile.append(round(heat + min(p - heat, cap), 1))
    return Cycle(
        start=cycle.start,
        end=cycle.end,
        resolution_s=res,
        profile=profile,
        phases=_phases(profile, cycle.start, res, cycle.members, cfg),
        members=cycle.members,
        template=cycle.template,
        distance=cycle.distance,
        skeleton=cycle.skeleton,
        carried=cycle.carried,
    )


def find_skeletons(
    points: Sequence[tuple[float, float]],
    base_w: float,
    activations: Sequence[Activation],
    templates: Mapping[str, Sequence[Phase]],
    known: Iterable = (),
    start: float | None = None,
    end: float | None = None,
    config: CycleConfig | None = None,
    carried: bool = False,
    read: Sequence[tuple[float, float]] | None = None,
) -> list[Cycle]:
    """The cycles of the templates with a skeleton (2 to ``MAX_SKELETON``
    heatings) found from their heatings alone, among ``activations``: a
    heating-like activation (steady, from ``heat_w``) that fits the
    template's first heating (power within ``skeleton_power_tol``, duration
    within ``skeleton_duration``), and one that fits each next heating
    starting where the template puts it (within ``skeleton_tol_s``, or
    ``skeleton_tol`` of its delay). The cycle spans the template from its
    first heating; its members are the heatings and the heating-like
    fragments next to them (a heating that starts in two steps); its own
    power is theirs plus, outside them, what the load draws above the load
    around the cycle, never more than the template's low phase there (the
    loads running beside it are not in it). Returns the cycles with
    ``template`` and ``distance`` (:func:`skeleton_distance`), nearest
    first and never two on the same activation; those starting in
    ``[start, end)`` and, with ``carried``, those that began before ``start``
    and end after it (marked ``carried``, #131). ``read``: as
    :func:`find_cycles`."""
    cfg = config or CycleConfig()
    skeletons = {tid: skeleton(t) for tid, t in templates.items()}
    skeletons = {tid: h for tid, h in skeletons.items() if h}
    if not points or not skeletons:
        return []
    heats = sorted((a for a in activations if _heat_like(a, cfg)), key=lambda a: a.start)
    found: list[tuple[float, float, str, list[Activation]]] = []
    for tid in sorted(skeletons):
        h = skeletons[tid]
        for a0 in heats:
            if not _fits(a0, h[0], cfg):
                continue
            chosen = [a0]
            for hi in h[1:]:
                delay = hi.offset_s - h[0].offset_s
                tol = max(cfg.skeleton_tol_s, cfg.skeleton_tol * delay)
                near = [
                    a
                    for a in heats
                    if a.start >= chosen[-1].end
                    and abs(a.start - a0.start - delay) <= tol
                    and _fits(a, hi, cfg)
                ]
                if not near:
                    break
                chosen.append(min(near, key=lambda a: (abs(a.start - a0.start - delay), a.start)))
            if len(chosen) < len(h):
                continue
            seen = [Phase(HEAT, h[0].offset_s + a.start - a0.start, a.duration_s, a.power_w) for a in chosen]
            d = skeleton_distance(seen, h, cfg)
            if d <= cfg.match_distance:
                found.append((d, a0.start, tid, chosen))
    used: set[int] = set()
    # never where a cycle was already recognised
    spans = [(a.start, a.end) for a in activations if getattr(a, "multiphase", False)]
    L = None
    out: list[Cycle] = []
    for d, _, tid, chosen in sorted(found, key=lambda x: (x[0], x[1], x[2])):
        template = templates[tid]
        h0 = skeletons[tid][0]
        c0 = chosen[0].start - h0.offset_s
        c1 = c0 + max(p.offset_s + p.duration_s for p in template)
        if any(id(a) in used for a in chosen) or any(min(c1, b) - max(c0, a) > 0 for a, b in spans):
            continue
        before = start is not None and c0 < start
        if (end is not None and c0 >= end) or (before and not (carried and c1 > start)):
            continue
        # a heating that starts or ends in two steps: the fragment just before
        # or after it is in it (not a kettle switched on during it)
        members = list(chosen)
        near = cfg.min_phase_s
        for a in activations:
            if id(a) in used or any(a is m for m in members) or not _heat_like(a, cfg):
                continue
            if any(m.start - near <= a.start and a.end <= m.start + 1.0 for m in chosen) or any(
                m.end - 1.0 <= a.start and a.end <= m.end + near for m in chosen
            ):
                members.append(a)
        L = L or _Load(points, base_w, activations, known, cfg, read)
        res = L.res
        i0, i1 = L.index(c0), L.index(c1 - 1e-6) + 1
        ids = {id(a) for a in members}
        others = [a for a in activations if id(a) not in ids]
        local = L.local_base(i0, i1, others, cfg)
        raw = L.own_power(i0, i1, others, [a for a in members if _heat_like(a, cfg)], local, cfg.bridge_tol)
        used.update(ids)
        spans.append((c0, c1))
        c = Cycle(L.time(i0), L.time(i1), res, raw, [], members, tid, d, skeleton=True, carried=before)
        out.append(capped(c, template, c0 - L.time(i0), cfg))
    out.sort(key=lambda c: c.start)
    return out


def own_uses(
    every: Sequence[Activation],
    uses: Sequence[Activation],
    view: Sequence[Activation],
    config: CycleConfig | None = None,
) -> list[Activation]:
    """The day's activations once the cycles were looked for on a curve that
    goes on after the day (#131). ``view``: the uses of that curve, those the
    day's own analysis made too being the same objects as in ``uses`` (the
    day's own); ``every``: ``view`` with its recognised cycles
    (:func:`attribute`, :func:`absorb`). The day keeps its own uses and the
    recognised cycles: ``every`` without the uses only that curve has (they
    end after the day, or the hours after it paired their steps differently),
    plus the day's uses that curve does not have, unless a recognised cycle
    covers them (a heating the day saw differently is in its cycle)."""
    cfg = config or CycleConfig()
    cycles = [a for a in every if getattr(a, "multiphase", False)]
    if not cycles:
        return list(uses)  # nothing recognised: the day's uses as they are
    mine = {id(a) for a in uses}
    seen = {id(a) for a in view}
    out = [a for a in every if id(a) in mine or id(a) not in seen]
    res = cfg.resolution_s
    for a in uses:
        if id(a) in seen:
            continue
        if _may_belong(a, cfg) and any(c.start - res <= a.start and a.end <= c.end + res for c in cycles):
            continue
        out.append(a)
    out.sort(key=lambda a: a.start)
    return out
