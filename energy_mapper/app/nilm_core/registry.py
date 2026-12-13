"""Signature registry: what the house is made of, learned across days.

Every night the activations of all the stored days are clustered together,
each one weighted by its age with an exponential decay (half-life 30 days by
default): a use from 30 days ago counts half, 60 days a quarter... Recent
habits dominate, a replaced appliance fades out in a few weeks, and a rare
one stays known as long as its decayed weight is meaningful.

Identity is stable: the clustering itself starts from scratch every night
(it only depends on the stored activations), then each cluster takes the id
of the previous signature it matches: same kind, same duration band, power
within the tolerance, the closest first, labeled signatures first. So a
cluster that is still there keeps its id from one night to the next, and the
user labels attached to it (v1) stay attached. Clusters that match nothing
get a new id named like the daily ones (``short-2000w``, ``cyc-1400w``...);
the name is only an identity, ``power_w`` is the current typical power.
Previous signatures without a cluster are carried forward with a decaying
weight when nothing is left near their power (a rare appliance whose
activations were all pruned), or dropped when a neighbouring cluster took
their activations (unless labeled).

Daily cluster ids (``Signature.id`` and ``activation["signature"]`` in a
daily report) are recomputed from the power of that day only; registry ids
are the long-lived ones. They follow the same naming, so they often agree,
but only the registry id is an identity: :func:`annotate_report` adds it to
a daily report (``registry_id`` on activations, daily signatures and peak
parts) with :func:`match`, the same rule as the clustering.

Each signature also keeps its occurrences of the last ``occurrence_days``
days (60 by default, at most ``max_occurrences``, the most recent ones) as
compact ``[start, duration_s, power_w]`` arrays, sorted by start: the day
raster of the panel (#65). They come from the stored activations; those of
days no longer stored are kept from the previous registry (and those of a
signature merged into a neighbour go to the neighbour), pruned to the window.

Multi-phase appliances (#26) are learned here too: the candidate cycles of
the stored days (``cycles`` of the day summaries) are clustered on their
phase sequences (:mod:`.cycles`), and each recurring cluster (at least
``min_cycles``) is a signature of kind ``multiphase`` (band ``cycle``, id
``cycle-<heating power>w``) with its template in ``phases``. A cluster seen
whole twice also takes its cycles found inside the candidates that recur
nowhere (#161, :func:`.cycles.adopt`; the clusters that recur first,
#177), and a single heating seen only
between the heatings of another programme makes no signature. Its identity
follows the previous signature whose template is within ``cycle_distance``.
Recognised cycles (activations with ``multiphase``) are not clustered with
the steady ones.

Cold appliances (#89) too: each day's report lists those it followed
(``cold``: the model learned in its quiet hours, the runs, the energy with
its estimated part). Those of the stored days with the same steps
(:func:`.cold.alike`) are one signature of kind ``cold`` (band ``cold``,
id ``cold-<power>w``): its model is the weighted median of the days that
learned it, and goes back to the daily analysis (:func:`cold_models`), so
the appliance is followed, or estimated, on a day whose quiet hours taught
nothing.

Long small uses (#110) as well: a use of about 100 W for hours, accepted
on the level of the curve by the daily analysis (:mod:`.small`), is listed
in the day's ``small_uses`` (``long``). Those of the stored days are
clustered on their power like the other uses, in a group of their own
(kind ``small``, band ``small``, id ``small-<power>w``), but a cluster
only becomes a signature once it came back: at least ``small_min_uses``
uses on ``small_min_days`` different days. A one-off stays in the day's
list. A signature that exists goes back to the daily analysis
(:func:`small_models`), which makes its uses activations (``small``):
those are clustered here from then on, and the signature lives on as any
other (weight, carry, label, review).

The reactive power (#112): a use whose reactive power was measured carries
it (``reactive_var``), and a signature keeps the weighted median of its
uses' (``reactive_var`` too, absent when none was measured). For the long
small uses it is part of the identity: a cluster of one power whose uses
have two different reactive powers is two signatures (a television and a
compressor of the same power), each matched to the previous signature of
its power *and* its reactive power, and :func:`small_models` gives it back
to the daily analysis. The uses that were not measured go with the largest
part. The cold appliances keep the reactive power of their model the same
way (:func:`.cold.alike` tells two of them apart on it). For the other
signatures it is only recorded.

Taught small appliances (#80): a signature of kind ``small`` a plug taught
carries ``taught`` (``{entity_id, at, template}``, the template being what
the house curve shows of the appliance, :mod:`.taught`). It goes back to
the daily analysis with its template (:func:`small_models`), which searches
it specifically; the uses found that way name it (``taught``: its id) and
are its own, whatever their power: they are not clustered with the other
long small uses, and those are never given to it. A blind signature of the
same power lives next to it, with the uses the template did not take.

Held signatures (#210): the expected signature of an appliance that
learned from a plug or from its operation state (``held``, set when the
learning is finished) is not taken by the first cluster of its power. A
cluster takes its id only when its uses are shown to be the appliance's,
against the runs of the appliance the stored days know (:func:`known_runs`:
the plug's or the state's runs of the learning days, ``ground_truth``, and
afterwards the runs of its operation state, ``known_loads[].intervals``),
with the test of the learning (:func:`.groundtruth.own_verdict`): one of the
appliance's runs is found among them, and those outside its runs do not
outnumber those inside. Otherwise the cluster is a signature of its own,
unnamed, for the review, and the expected one stays expected (``held`` says
which cluster was looked at and why not). Until then no use is matched to it
either (:class:`Matcher`).

Everything here is pure (no I/O, no clock): the caller passes the day
summaries, the previous registry and ``now``.
"""

from __future__ import annotations

import bisect
import datetime as dt
import itertools
import math
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from . import cold as cd
from . import cycles as mp
from . import reactive as rx
from . import small as sm
from . import variable as vb
from .groundtruth import Interval, evaluate, own_verdict
from .known import FLIP_MIN_MATCHED
from .signatures import duration_band, signature_id

REGISTRY_VERSION = 1
DAY_S = 86400.0
# a weight below this is forgotten: day summaries, signatures, switched loads
FORGET_WEIGHT = 0.01
# signatures the user ignored are kept after they fade out (below the forget
# weight), so that they are not proposed again; at most this many such ones,
# the most recently ignored first
MAX_FADED_IGNORED = 100
# clusters whose centers are closer than this fraction of the tolerance are
# merged (a unimodal power distribution is one appliance), farther ones are
# kept apart; below 1 so that a merge does not push members out of reach
MERGE_FACTOR = 0.75


@dataclass
class RegistryConfig:
    half_life_days: float = 30.0
    power_tol: float = 0.12  # relative power distance inside one signature
    forget_weight: float = FORGET_WEIGHT
    peak_window_days: int = 30
    peak_relative: float = 0.8
    examples: int = 3
    max_iterations: int = 8
    occurrence_days: int = 60  # rolling window of the occurrences (the day raster)
    max_occurrences: int = 600  # per signature, the most recent ones
    cycle_distance: float = mp.CycleConfig.match_distance  # multiphase: template distance
    min_cycles: int = 3  # multiphase: candidate cycles of a new signature
    # long small uses (#110): a new signature needs this many uses, on this many days
    small_min_uses: int = 4
    small_min_days: int = 3
    # the reactive power that tells two signatures of one power apart (#112)
    reactive: rx.ReactiveConfig = rx.REACTIVE
    # blocks of variable power (#109): clustered on their high level within this
    variable_tol: float = vb.VARIABLE.power_tol

    def tol_of(self, group: tuple[str, str]) -> float:
        """The power tolerance of a group of signatures."""
        return self.variable_tol if group == VARIABLE else self.power_tol


def decay(age_s: float, half_life_days: float) -> float:
    """Weight of something ``age_s`` seconds old (1 when new, 0.5 at one half-life)."""
    return 0.5 ** (max(age_s, 0.0) / DAY_S / half_life_days)


def forget_after_days(half_life_days: float, forget_weight: float = FORGET_WEIGHT) -> float:
    """Age at which one activation's weight falls below ``forget_weight``
    (about 200 days for a 30-day half-life and 1 %)."""
    return half_life_days * math.log2(1.0 / forget_weight)


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------
@dataclass
class _Act:
    day: str
    start: float
    end: float
    power: float
    cycling: bool
    duty: float
    on_s: float | None
    period_s: float | None
    weight: float
    small: bool = False  # a long small use (#110)
    reactive: float | None = None  # its reactive power when measured (var, #112)
    taught: str | None = None  # ... of a taught appliance (#80): the id of its signature
    variable: bool = False  # a block of variable power (#109)

    @property
    def group(self) -> tuple[str, str]:
        if self.variable:
            return VARIABLE
        if self.small:
            return SMALL
        if self.cycling:
            return "cycling", "session"
        return "steady", duration_band(self.end - self.start)

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def energy_kwh(self) -> float:
        return self.power * self.duty * self.duration / 3.6e6


def _group_of(kind: str, band: str) -> tuple[str, str]:
    return (kind, "session" if kind == "cycling" else band)


MULTIPHASE = ("multiphase", "cycle")
COLD = cd.GROUP  # cold appliances (#89)
SMALL = sm.GROUP  # long small uses (#110)
VARIABLE = vb.GROUP  # blocks of variable power (#109)


def activation_group(activation: Mapping) -> tuple[str, str]:
    """(kind, band) of a stored activation, as used by the clustering."""
    if activation.get("multiphase"):
        return MULTIPHASE
    if activation.get("variable"):
        return VARIABLE
    if activation.get("small"):
        return SMALL
    if activation.get("cycling"):
        return "cycling", "session"
    return "steady", duration_band(float(activation["end"]) - float(activation["start"]))


def day_max_w(summary: Mapping) -> float | None:
    """Highest house power of a stored day (older reports: from the peaks or the curve)."""
    value = summary.get("max_house_w")
    if value is None:
        peaks = [p.get("house_w") for p in summary.get("peaks") or [] if p.get("house_w") is not None]
        curve = [r.get("house") for r in summary.get("curve") or [] if r.get("house") is not None]
        value = max(peaks + curve, default=None)
    return float(value) if value is not None else None


# ---------------------------------------------------------------------------
# weighted statistics
# ---------------------------------------------------------------------------
def weighted_median(pairs: Iterable[tuple[float, float]]) -> float | None:
    """Median of (value, weight) pairs; None when empty."""
    items = sorted((v, w) for v, w in pairs if v is not None and w > 0)
    if not items:
        return None
    half = sum(w for _, w in items) / 2.0
    acc = 0.0
    for v, w in items:
        acc += w
        if acc >= half:
            return v
    return items[-1][0]


def _modes(acts: list[_Act], tol: float) -> list[list[_Act]]:
    """Split activations sorted by power into clusters around their densest
    powers: the heaviest window of +-tol/2 seeds a cluster that takes every
    activation within +-tol, then the rest is split the same way."""
    out = []
    rest = list(acts)
    while rest:
        powers = [a.power for a in rest]
        cum = list(itertools.accumulate((a.weight for a in rest), initial=0.0))
        best, best_w = 0, -1.0
        for i, p in enumerate(powers):
            lo = bisect.bisect_left(powers, p * (1 - tol / 2))
            hi = bisect.bisect_right(powers, p * (1 + tol / 2))
            if cum[hi] - cum[lo] > best_w:
                best, best_w = i, cum[hi] - cum[lo]
        p = powers[best]
        lo = bisect.bisect_left(powers, p * (1 - tol))
        hi = bisect.bisect_right(powers, p * (1 + tol))
        out.append(rest[lo:hi])
        rest = rest[:lo] + rest[hi:]
    return out


# ---------------------------------------------------------------------------
# clustering of one (kind, band) group
# ---------------------------------------------------------------------------
def _nearest(centers: list[tuple[float, object]], power: float, tol: float):
    """Key of the nearest center within ``tol`` (relative to the center)."""
    if not centers:
        return None
    i = bisect.bisect_left(centers, power, key=lambda c: c[0])
    best, best_d = None, math.inf
    for j in (i - 1, i):
        if 0 <= j < len(centers):
            c, key = centers[j]
            d = abs(power - c)
            if d <= tol * c and d < best_d:
                best, best_d = key, d
    return best


def _cluster_group(acts: list[_Act], tol: float, max_iter: int) -> list[list[_Act]]:
    """Cluster one (kind, band) group on power, from scratch (the result
    depends on the activations only, not on the previous registry): seed
    clusters at the densest powers, assign each activation to the nearest
    center within ``tol``, re-centre on the weighted median, merge the
    centers that came close to each other, until stable."""
    acts = sorted(acts, key=lambda a: a.power)
    centers: list[float] = []
    clusters: list[list[_Act]] = []
    for _ in range(max_iter):
        ordered = sorted((c, i) for i, c in enumerate(centers))
        members: list[list[_Act]] = [[] for _ in centers]
        unassigned: list[_Act] = []
        for a in acts:
            k = _nearest(ordered, a.power, tol)
            if k is None:
                unassigned.append(a)
            else:
                members[k].append(a)
        members = [m for m in members if m] + _modes(unassigned, tol)
        members = _merge_close(members, tol * MERGE_FACTOR)
        new_centers = [weighted_median((a.power, a.weight) for a in m) for m in members]
        stable = not unassigned and new_centers == centers
        centers, clusters = new_centers, members
        if stable:
            break
    return clusters


def _merge_close(clusters: list[list[_Act]], tol: float) -> list[list[_Act]]:
    """Merge neighbouring clusters whose centers are within ``tol``."""
    centered = sorted(
        ((weighted_median((a.power, a.weight) for a in m), m) for m in clusters), key=lambda x: x[0]
    )
    out: list[tuple[float, list[_Act]]] = []
    for c2, m in centered:
        if out:
            c1, prev = out[-1]
            if abs(c2 - c1) <= tol * min(c1, c2):
                merged = prev + m
                out[-1] = (weighted_median((a.power, a.weight) for a in merged), merged)
                continue
        out.append((c2, m))
    return [m for _, m in out]


# ---------------------------------------------------------------------------
# the registry
# ---------------------------------------------------------------------------
def empty_registry(config: RegistryConfig | None = None) -> dict:
    config = config or RegistryConfig()
    return {
        "version": REGISTRY_VERSION,
        "updated_at": None,
        "half_life_days": config.half_life_days,
        "power_tol": config.power_tol,
        "variable_tol": config.variable_tol,
        "days": 0,
        "first_day": None,
        "last_day": None,
        "signatures": [],
        "switched_loads": [],
        "peak": None,
    }


def update(
    previous: Mapping | None,
    summaries: Mapping[str, Mapping],
    now: float,
    config: RegistryConfig | None = None,
    local_hour: Callable[[float], int] | None = None,
) -> dict:
    """New registry from the day summaries ``{"YYYY-MM-DD": report without
    curve}`` and the previous registry (None: rebuild from scratch).

    ``now`` is the reference time of the weights (the end of the last day).
    Previous signatures that no longer have activations are carried forward
    with their weight decayed, and dropped once it is negligible unless they
    have a user label."""
    config = config or RegistryConfig()
    local_hour = local_hour or (lambda ts: time.localtime(ts).tm_hour)
    hl = config.half_life_days
    prev = previous if previous and previous.get("version") == REGISTRY_VERSION else None
    prev_sigs = {s["id"]: s for s in (prev or {}).get("signatures", [])}
    carry = decay(now - prev["updated_at"], hl) if prev and prev.get("updated_at") is not None else 1.0

    days = sorted(summaries)
    day_weight = {d: decay(now - _midday(summaries[d], now), hl) for d in days}
    days_w = sum(day_weight.values())
    # occurrences: the window, and from when the stored days cover it (the
    # older ones of the previous registry are kept)
    since = now - config.occurrence_days * DAY_S
    covered_from = min((t for d in days if (t := _day_start(summaries[d])) is not None), default=None)
    occ = _Occurrences(since, covered_from, config.max_occurrences)

    # 1. activations, weighted by age
    groups: dict[tuple[str, str], list[_Act]] = {}
    # the taught small appliances (#80): their uses name them
    taught_ids = {s["id"] for s in prev_sigs.values() if is_taught(s)}
    taught_acts: dict[str, list[_Act]] = {}
    for d in days:
        # with the long small uses (#110): those of a known signature are
        # activations (``small``), the others are in the day's list (``long``)
        listed = [x for x in summaries[d].get("small_uses") or [] if x.get("long")]
        for x in [*(summaries[d].get("activations") or []), *listed]:
            try:
                a = _Act(
                    day=d,
                    start=float(x["start"]),
                    end=float(x["end"]),
                    power=float(x["power_w"]),
                    cycling=bool(x.get("cycling")),
                    duty=float(x.get("duty") or 1.0),
                    on_s=x.get("on_s"),
                    period_s=x.get("period_s"),
                    weight=decay(now - float(x["start"]), hl),
                    small=bool(x.get("small") or x.get("long")),
                    reactive=None if x.get("reactive_var") is None else float(x["reactive_var"]),
                    taught=x.get("taught") if x.get("taught") in taught_ids else None,
                    variable=bool(x.get("variable")),
                )
            except (KeyError, TypeError, ValueError):
                continue
            if x.get("multiphase"):
                continue  # a recognised cycle: its signature is learned from the candidates
            if x.get("carried"):
                continue  # a block that began the day before: that day's use (#163)
            if a.power > 0 and a.end > a.start:
                if a.taught:  # the use of a taught appliance: its signature's, not clustered
                    taught_acts.setdefault(a.taught, []).append(a)
                else:
                    groups.setdefault(a.group, []).append(a)

    # 2. cluster each group, then give each cluster the id of the previous
    # signature it matches (same group, power within tolerance)
    out: list[dict] = []
    used_ids = set(prev_sigs)
    previous_groups = {_group_of(s["kind"], s["band"]) for s in prev_sigs.values()}
    for g in sorted((set(groups) | previous_groups) - {MULTIPHASE, COLD}):
        tol = config.tol_of(g)
        acts = groups.get(g, [])
        # a named variable appliance takes the blocks of the range its
        # signatures cover (#181), each to the nearest of them; the others
        # are clustered as before
        ranges = VariableRanges(prev_sigs.values(), tol) if g == VARIABLE else None
        ranged: dict[str, list[_Act]] = {}
        if ranges:
            rest = []
            for a in acts:
                sid = ranges.of(a.power)
                if sid is None:
                    rest.append(a)
                else:
                    ranged.setdefault(sid, []).append(a)
            acts = rest
        clusters = _cluster_group(acts, tol, config.max_iterations)
        if g == SMALL:  # one power, two reactive powers: two appliances (#112)
            clusters = [part for m in clusters for part in _by_reactive(m, config.reactive)]
        clusters.sort(key=lambda m: -sum(a.weight for a in m))
        centers = [weighted_median((a.power, a.weight) for a in m) for m in clusters]
        olds = [s for s in prev_sigs.values() if _group_of(s["kind"], s["band"]) == g and not is_taught(s)]
        # the expected signatures of taught appliances (#210): a cluster
        # takes one only when its uses are shown to be the appliance's
        holds = {s["id"]: _Hold(s, summaries) for s in olds if _holds(s, summaries)}
        named: dict[str, dict] = {}
        if ranges:
            for s in olds:
                if s["id"] not in ranges.ids:
                    continue
                if ranged.get(s["id"]):
                    sig = _stats(s["id"], g, ranged[s["id"]], s, now, days_w, config, local_hour)
                    sig["occurrences"] = occ.of(ranged[s["id"]], s)
                    # what its uses covered since it is named: the range keeps it
                    powers = [a.power for a in ranged[s["id"]]]
                    lo, hi = _seen_w(s) or (math.inf, -math.inf)
                    sig["seen_w"] = [math.floor(min(lo, *powers)), math.ceil(max(hi, *powers))]
                else:  # named: kept, without a use of late
                    sig = _carried(s, carry, days_w)
                    sig["occurrences"] = occ.window(s)
                named[s["id"]] = sig
                out.append(sig)
            olds = [s for s in olds if s["id"] not in named]
        vars_ = [_reactive_of(m) if g == SMALL else None for m in clusters]

        def fits(i: int, s: Mapping, centers=centers, vars_=vars_, tol=tol) -> bool:
            """Cluster ``i`` can be the previous signature ``s``."""
            return abs(centers[i] - s["power_w"]) <= tol * s["power_w"] and rx.agree(
                vars_[i], s.get("reactive_var"), cfg=config.reactive
            )

        pairs = sorted(
            (
                not s.get("label"),
                abs(c - s["power_w"]) / s["power_w"],
                # as near in power: the nearest in reactive power
                abs(vars_[i] - s["reactive_var"])
                if vars_[i] is not None and s.get("reactive_var") is not None
                else 0.0,
                i,
                s["id"],
            )
            for i, c in enumerate(centers)
            for s in olds
            if fits(i, s) and (s["id"] not in holds or holds[s["id"]].proven(i, clusters[i]))
        )
        ids: dict[int, str] = {}
        for *_, i, sid in pairs:
            if i not in ids and sid not in ids.values():
                ids[i] = sid
        made: dict[int, dict] = {}
        for i, members in enumerate(clusters):
            if g == SMALL and i not in ids and not _came_back(members, config):
                continue  # a one-off long small use: it stays in its day's list
            sid = ids.get(i) or _new_id(g, members, used_ids)
            used_ids.add(sid)
            sig = _stats(sid, g, members, prev_sigs.get(sid), now, days_w, config, local_hour)
            sig["occurrences"] = occ.of(members, prev_sigs.get(sid))
            made[i] = sig
            if sig["weight"] >= config.forget_weight or is_ignored(sig):
                out.append(sig)
        # previous signatures without a cluster: carried forward, decaying,
        # when nothing is left near their power; merged into a neighbour
        # otherwise (a labeled one is always kept)
        for s in olds:
            if s["id"] in ids.values():
                continue
            near = [(abs(c - s["power_w"]), i) for i, c in enumerate(centers) if fits(i, s) and i in made]
            absorbed = bool(near)
            if near:
                # merged into its nearest neighbour: the occurrences of the
                # days no longer stored follow
                target = made[min(near)[1]]
                target["occurrences"] = occ.union(target["occurrences"], occ.old(s))
            elif ranges and not is_ignored(s) and (rid := ranges.of(float(s["power_w"]))) is not None:
                # its blocks are now the named appliance's, whose range holds it (#181)
                absorbed = True
                named[rid]["occurrences"] = occ.union(named[rid]["occurrences"], occ.old(s))
            sig = _carried(s, carry, days_w)
            sig["occurrences"] = occ.window(s)
            if s["id"] in holds:
                # still expected: the cluster of its power is not shown to be its own
                sig["held"] = holds[s["id"]].state(min(near)[1] if near else None, made, now)
            if sig.get("label") or (
                not absorbed and (sig["weight"] >= config.forget_weight or is_ignored(sig))
            ):
                out.append(sig)
    for sid in sorted(taught_ids):
        old, members = prev_sigs[sid], taught_acts.get(sid)
        if members:
            sig = _stats(sid, SMALL, members, old, now, days_w, config, local_hour)
            sig["occurrences"] = occ.of(members, old)
        else:
            sig = _carried(old, carry, days_w)
            sig["occurrences"] = occ.window(old)
        # what the plug taught stays as it was taught; like any signature, it is kept while
        # an appliance names it, and forgotten once it has faded when none does any more
        sig.update({k: old[k] for k in ("taught", "appliance") if k in old})
        if sig.get("label") or sig["weight"] >= config.forget_weight or is_ignored(sig):
            out.append(sig)
    out += _multiphase(summaries, days, prev_sigs, used_ids, now, days_w, carry, occ, config, local_hour)
    out += _cold(summaries, day_weight, prev_sigs, used_ids, now, days_w, carry, occ, config, local_hour)
    out = _cap_faded_ignored(out, config.forget_weight)
    out.sort(key=lambda s: (-s["weight"], s["id"]))

    registry = empty_registry(config)
    registry.update(
        {
            "updated_at": now,
            "days": len(days),
            "first_day": days[0] if days else (prev or {}).get("first_day"),
            "last_day": days[-1] if days else (prev or {}).get("last_day"),
            "signatures": out,
            "switched_loads": _switched_memory(prev, summaries, day_weight, carry, config),
        }
    )
    today = dt.datetime.fromtimestamp(now, dt.UTC).date().isoformat() if not days else _next_day(days[-1])
    maxima = {d: m for d in days if (m := day_max_w(summaries[d])) is not None}
    ref = peak_reference(maxima, today, config.peak_window_days)
    registry["peak"] = {
        "window_days": config.peak_window_days,
        "relative": config.peak_relative,
        "reference_w": round(ref) if ref is not None else None,
        "threshold_w": round(config.peak_relative * ref) if ref is not None else None,
        "days": sum(1 for d in maxima if _in_window(d, today, config.peak_window_days)),
    }
    return registry


def is_held(sig: Mapping) -> bool:
    """The expected signature of a taught appliance no cluster was shown to
    be yet (#210): no use is matched to it, and a cluster takes its id only
    on proof (:func:`update`)."""
    return bool(sig.get("expected")) and isinstance(sig.get("held"), Mapping)


def known_runs(
    summaries: Mapping[str, Mapping], appliance: str | None, entity_id: str | None = None
) -> tuple[list[Interval], list[tuple[float, float]]]:
    """What the stored days know of the uses of an appliance (#210): ``(its
    runs, the periods in which they are known)``.

    - a day it learned (``ground_truth`` of the appliance ``appliance``): the
      runs its plug or its operation state gave, over the periods the
      teacher reported;
    - any other day, when ``entity_id`` is an operation state still followed
      (a ``known_loads`` entry with its ``intervals``): its runs, over the
      whole day."""
    runs: dict[tuple[float, float], Interval] = {}
    covered: list[tuple[float, float]] = []
    for day in sorted(summaries):
        summary = summaries[day]
        truths = [
            gt
            for gt in summary.get("ground_truth") or []
            if appliance and gt.get("key") == appliance and gt.get("covered_s")
        ]
        try:
            for gt in truths:
                for r in gt.get("runs") or []:
                    a, b = float(r["start"]), float(r["end"])
                    runs[(a, b)] = Interval(a, b, float(r.get("energy_kwh") or 0.0))
                covered += [(float(a), float(b)) for a, b in gt.get("covered") or []]
            if truths or not entity_id:
                continue
            for k in summary.get("known_loads") or []:
                if k.get("entity_id") == entity_id and isinstance(k.get("intervals"), list):
                    for a, b in k["intervals"]:
                        runs[(float(a), float(b))] = Interval(float(a), float(b))
                    covered.append((float(summary["start"]), float(summary["end"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(runs.values(), key=lambda r: r.start), covered


def _holds(sig: Mapping, summaries: Mapping[str, Mapping]) -> bool:
    """A cluster must be shown to be this previous signature's appliance
    before it takes its id (#210): it is held, or it is the expected
    signature of an appliance whose runs the stored days know (one declared
    before the appliance learned, or recreated from the appliance's sources
    in a registry rebuilt from scratch)."""
    if not sig.get("expected") or _group_of(sig["kind"], sig["band"]) in (MULTIPHASE, COLD):
        return False
    return is_held(sig) or bool(sig.get("appliance") and known_runs(summaries, sig["appliance"])[1])


class _Hold:
    """The judgement of the clusters that could take the id of a held
    signature (#210), against the known runs of its appliance."""

    def __init__(self, sig: Mapping, summaries: Mapping[str, Mapping]):
        taught = sig.get("taught") if isinstance(sig.get("taught"), Mapping) else {}
        self.sig = sig
        self.runs, self.covered = known_runs(summaries, sig.get("appliance"), taught.get("entity_id"))
        self.verdicts: dict[int, dict] = {}

    def judge(self, i: int, members: Iterable[_Act]) -> dict:
        """The uses of cluster ``i`` inside the periods the appliance's runs
        are known in, against those runs: the evaluation and its verdict
        (``reason``: None when they are the appliance's)."""
        if i not in self.verdicts:
            ev = evaluate(self.runs, [Interval(a.start, a.end) for a in members], self.covered)
            self.verdicts[i] = {
                "reason": own_verdict(ev),
                "uses": ev["detections"],
                "correct": ev["correct"],
                "false": ev["false"],
                "found": ev["found"],
            }
        return self.verdicts[i]

    def proven(self, i: int, members: Iterable[_Act]) -> bool:
        return self.judge(i, members)["reason"] is None

    def state(self, i: int | None, made: Mapping[int, Mapping], now: float) -> dict:
        """``held`` of the signature that stays expected: since when, and
        the cluster of its power that was not shown to be its own."""
        old = self.sig.get("held") if isinstance(self.sig.get("held"), Mapping) else {}
        out: dict = {"since": old.get("since") or now}
        if i is not None and i in self.verdicts:
            out["candidate"] = {"id": made[i]["id"], **self.verdicts[i]}
        return out


def is_taught(sig: Mapping) -> bool:
    """A signature of kind ``small`` a plug taught (#80): it has the
    template the daily analysis searches (:mod:`.taught`)."""
    taught = sig.get("taught")
    return (
        _group_of(sig.get("kind"), sig.get("band")) == SMALL
        and isinstance(taught, Mapping)
        and isinstance(taught.get("template"), Mapping)
    )


def is_ignored(sig: Mapping) -> bool:
    """The user ignored this signature in the review (never proposed again)."""
    return (sig.get("review") or {}).get("state") == "ignored"


def _cap_faded_ignored(sigs: list[dict], forget_weight: float) -> list[dict]:
    """Bound the ignored signatures kept after fading out: the most recently
    ignored ``MAX_FADED_IGNORED`` stay."""
    faded = [s for s in sigs if not s.get("label") and s["weight"] < forget_weight and is_ignored(s)]
    if len(faded) <= MAX_FADED_IGNORED:
        return sigs
    faded.sort(key=lambda s: -float((s.get("review") or {}).get("at") or 0))
    drop = {id(s) for s in faded[MAX_FADED_IGNORED:]}
    return [s for s in sigs if id(s) not in drop]


def _midday(summary: Mapping, default: float) -> float:
    try:
        return (float(summary["start"]) + float(summary["end"])) / 2
    except (KeyError, TypeError, ValueError):
        return default


def _day_start(summary: Mapping) -> float | None:
    """Start of a stored day (None when unknown: the day covers nothing)."""
    try:
        return float(summary["start"])
    except (KeyError, TypeError, ValueError):
        starts = [
            a.get("start")
            for a in summary.get("activations") or []
            if isinstance(a.get("start"), int | float)
        ]
        return float(min(starts)) if starts else None


class _Occurrences:
    """The occurrences of the signatures: ``[start, duration_s, power_w]``
    (integers), sorted by start, within the window, the most recent ``cap``."""

    def __init__(self, since: float, covered_from: float | None, cap: int):
        self.since = since
        self.covered_from = covered_from
        self.cap = max(int(cap), 0)

    def _valid(self, sig: Mapping | None) -> list[list[int]]:
        out = []
        for o in (sig or {}).get("occurrences") or []:
            try:
                start, duration, power = (round(float(v)) for v in o[:3])
            except (TypeError, ValueError):
                continue
            if start >= self.since:
                out.append([start, duration, power])
        return out

    def window(self, sig: Mapping | None) -> list[list[int]]:
        """The stored occurrences of ``sig`` still in the window."""
        return self._finish({o[0]: o for o in self._valid(sig)})

    def old(self, sig: Mapping | None) -> list[list[int]]:
        """The occurrences of ``sig`` in the window on days no longer stored."""
        cut = self.covered_from
        return [o for o in self._valid(sig) if cut is None or o[0] < cut]

    def of(self, members: Iterable[_Act], old: Mapping | None) -> list[list[int]]:
        """From the stored activations, and the previous signature's of the
        days no longer stored."""
        found = {
            round(a.start): [round(a.start), round(a.duration), round(a.power)]
            for a in members
            if a.start >= self.since
        }
        for o in self.old(old):
            found.setdefault(o[0], o)
        return self._finish(found)

    def union(self, a: Iterable[list[int]], b: Iterable[list[int]]) -> list[list[int]]:
        found = {o[0]: o for o in a}
        for o in b:
            found.setdefault(o[0], o)
        return self._finish(found)

    def _finish(self, found: Mapping[int, list[int]]) -> list[list[int]]:
        out = sorted(found.values())
        return out[len(out) - self.cap :] if len(out) > self.cap else out


def _next_day(day: str) -> str:
    return (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()


def _reactive_of(members: Iterable[_Act]) -> float | None:
    """The reactive power of a cluster: the weighted median of its uses
    that were measured (None: none was)."""
    return weighted_median((a.reactive, a.weight) for a in members if a.reactive is not None)


def _by_reactive(members: list[_Act], cfg: rx.ReactiveConfig) -> list[list[_Act]]:
    """One cluster of the long small uses, split on the reactive power of
    its uses (#112): the heaviest window of ``tol_var`` seeds a part that
    takes every use within ``tol_var`` of its median, then the rest is
    split the same way. The uses that were not measured go with the
    heaviest part. One part when nothing tells its uses apart."""
    rest = sorted((a for a in members if a.reactive is not None), key=lambda a: a.reactive)
    unknown = [a for a in members if a.reactive is None]
    parts: list[list[_Act]] = []
    while rest:
        values = [a.reactive for a in rest]
        cum = list(itertools.accumulate((a.weight for a in rest), initial=0.0))
        best, best_w = (0, 0), -1.0
        for i, q in enumerate(values):
            hi = bisect.bisect_right(values, q + cfg.tol_var)
            if cum[hi] - cum[i] > best_w:
                best, best_w = (i, hi), cum[hi] - cum[i]
        centre = weighted_median((a.reactive, a.weight) for a in rest[best[0] : best[1]])
        lo = bisect.bisect_left(values, centre - cfg.tol_var)
        hi = bisect.bisect_right(values, centre + cfg.tol_var)
        parts.append(rest[lo:hi])
        rest = rest[:lo] + rest[hi:]
    if not parts:
        return [members]
    parts.sort(key=lambda p: -sum(a.weight for a in p))
    parts[0] = parts[0] + unknown
    return parts


def _came_back(members: list[_Act], config: RegistryConfig) -> bool:
    """Long small uses (#110) that make a signature: enough of them, on
    enough different days."""
    return len(members) >= config.small_min_uses and len({a.day for a in members}) >= config.small_min_days


def _new_id(group, members, used_ids) -> str:
    kind, band = group
    power = weighted_median((a.power, a.weight) for a in members)
    base = sm.daily_id(power) if group == SMALL else signature_id(kind, band, power)
    sid, n = base, 1
    while sid in used_ids:
        n += 1
        sid = f"{base}-{n}"
    return sid


def _r(value, digits=0):
    if value is None:
        return None
    return round(value) if digits == 0 else round(value, digits)


def _stats(sid, group, members, old, now, days_w, config, local_hour) -> dict:
    kind, band = group
    weight = sum(a.weight for a in members)
    hours = [0.0] * 24
    for a in members:
        hours[local_hour(a.start) % 24] += a.weight
    seen = sorted({a.day for a in members})
    first = min(seen[0], old["first_seen"]) if old and old.get("first_seen") else seen[0]
    recent = sorted(members, key=lambda a: -a.start)[: config.examples]
    cycling = kind == "cycling"
    sig = {
        "id": sid,
        "kind": kind,
        "band": band,
        "label": (old or {}).get("label"),
        "power_w": _r(weighted_median((a.power, a.weight) for a in members)),
        "duration_s": _r(weighted_median((a.duration, a.weight) for a in members)),
        "on_s": _r(weighted_median((a.on_s, a.weight) for a in members), 1) if cycling else None,
        "period_s": _r(weighted_median((a.period_s, a.weight) for a in members), 1) if cycling else None,
        # a block of variable power (#109): its mean over its high level
        "duty": _r(weighted_median((a.duty, a.weight) for a in members), 2)
        if cycling or group == VARIABLE
        else None,
        "weight": round(weight, 6),
        "count": len(members),
        "days_seen": len(seen),
        "per_week": round(weight / days_w * 7, 2) if days_w else None,
        "first_seen": first,
        "last_seen": seen[-1],
        "hours": [round(h, 2) for h in hours],
        "energy_kwh": round(sum(a.energy_kwh for a in members), 3),
        "weighted_energy_kwh": round(sum(a.energy_kwh * a.weight for a in members), 3),
        "examples": [
            {"day": a.day, "start": a.start, "end": a.end, "power_w": round(a.power)} for a in recent
        ],
        "created_at": (old or {}).get("created_at") or now,
    }
    # the reactive power of its uses (#112): only once one was measured
    reactive = _reactive_of(members)
    if reactive is None and old:
        reactive = old.get("reactive_var")
    if reactive is not None:
        sig["reactive_var"] = _r(reactive, 1)
    if old and old.get("review"):
        # the user's decision in the review (#10) follows the identity
        sig["review"] = old["review"]
    return sig


def _multiphase(
    summaries, days, prev_sigs, used_ids, now, days_w, carry, occ, config, local_hour
) -> list[dict]:
    """The ``multiphase`` signatures, from the candidate cycles of the days."""
    hl = config.half_life_days
    samples: list[mp.Sample] = []
    for d in days:
        for x in summaries[d].get("cycles") or []:
            try:
                phases = [mp.Phase.from_dict(p) for p in x.get("phases") or []]
                sample = mp.Sample(
                    day=d,
                    start=float(x["start"]),
                    end=float(x["end"]),
                    energy_kwh=float(x.get("energy_kwh") or 0.0),
                    phases=phases,
                    weight=decay(now - float(x["start"]), hl),
                )
            except (KeyError, TypeError, ValueError):
                continue
            if phases and sample.end > sample.start:
                samples.append(sample)
    clusters = mp.cluster(samples, config.cycle_distance)
    # the programmes that recur, found again inside the candidates that hold
    # more than a cycle (#161)
    clusters = mp.adopt(clusters, config.cycle_distance, config.min_cycles)
    clusters.sort(key=lambda m: (-sum(s.weight for s in m), m[0].start))
    templates = [mp.template_of(m) for m in clusters]
    olds = [s for s in prev_sigs.values() if _group_of(s["kind"], s["band"]) == MULTIPHASE]

    def closeness(i: int, old: Mapping) -> float | None:
        """Distance of cluster ``i`` to a previous signature (None: too far)."""
        try:
            phases = [mp.Phase.from_dict(p) for p in old.get("phases") or []]
        except (KeyError, TypeError, ValueError):
            phases = []
        if phases:
            d = mp.distance(templates[i], phases)
            return d if d <= config.cycle_distance else None
        # expected before it is seen (no template yet): by its power
        power = float(old.get("power_w") or 0.0)
        center = weighted_median((s.power, s.weight) for s in clusters[i])
        if power > 0 and center and abs(center - power) <= config.power_tol * power:
            return abs(center - power) / power
        return None

    pairs = sorted(
        (not s.get("label"), d, i, s["id"])
        for i in range(len(clusters))
        for s in olds
        if (d := closeness(i, s)) is not None
    )
    ids: dict[int, str] = {}
    for _, _, i, sid in pairs:
        if i not in ids and sid not in ids.values():
            ids[i] = sid
    out: list[dict] = []
    made: dict[int, dict] = {}
    for i, members in enumerate(clusters):
        if i not in ids:
            # a single heating between the heatings of a programme that
            # recurs is in that cycle's low activity: seen only there, it is
            # no appliance of its own (#161)
            hosts = [s for k, c in enumerate(clusters) if k != i and len(c) >= config.min_cycles for s in c]
            if sum(not mp.between(s, hosts) for s in members) < config.min_cycles:
                continue  # not recurring (yet)
        sid = ids.get(i) or _new_id(MULTIPHASE, [_SampleAct(s) for s in members], used_ids)
        used_ids.add(sid)
        old = prev_sigs.get(sid)
        sig = _multiphase_stats(sid, members, templates[i], old, now, days_w, config, local_hour)
        sig["occurrences"] = occ.of(members, old)
        made[i] = sig
        if sig["weight"] >= config.forget_weight or is_ignored(sig) or sig.get("label"):
            out.append(sig)
    for s in olds:
        if s["id"] in ids.values():
            continue
        near = [(d, i) for i in made if (d := closeness(i, s)) is not None]
        if near:
            target = made[min(near)[1]]
            target["occurrences"] = occ.union(target["occurrences"], occ.old(s))
        sig = _carried(s, carry, days_w)
        sig["occurrences"] = occ.window(s)
        if sig.get("label") or (not near and (sig["weight"] >= config.forget_weight or is_ignored(sig))):
            out.append(sig)
    return out


# ---------------------------------------------------------------------------
# cold appliances (#89)
# ---------------------------------------------------------------------------
_COLD_LEARNED = ("on_w", "off_w", "power_w", "on_s", "run_s", "pause_s")


@dataclass
class _ColdDay:
    """One cold appliance on one stored day (an item of its ``cold``)."""

    day: str
    item: Mapping
    weight: float  # the day's
    runs: list[_Run]

    @property
    def learned(self) -> float:
        """What the day's own quiet hours say about the model."""
        return self.weight * float(self.item.get("learned_cycles") or 0)


@dataclass
class _Run:
    """A run of a cold appliance, seen as an activation by the occurrences."""

    start: float
    duration: float
    power: float
    weight: float = 1.0


def _cold_days(summaries: Mapping[str, Mapping], day_weight: Mapping[str, float]) -> list[_ColdDay]:
    out = []
    for d in sorted(summaries):
        for x in summaries[d].get("cold") or []:
            try:
                ok = all(float(x[k]) > 0 for k in _COLD_LEARNED) and float(x.get("energy_kwh") or 0) >= 0
                power = float(x["power_w"])
                runs = [
                    _Run(float(c["start"]), float(c["end"]) - float(c["start"]), power)
                    for c in x.get("cycles") or []
                ]
            except (KeyError, TypeError, ValueError):
                continue
            if ok:
                out.append(_ColdDay(d, x, day_weight[d], runs))
    return out


def _cold_value(members: list[_ColdDay], key: str, old: Mapping | None) -> float | None:
    """A value of the model: the weighted median of the days that learned
    it in their own quiet hours; else the previous one; else the days'."""
    value = weighted_median((float(m.item[key]), m.learned) for m in members)
    if value is None and old and old.get(key):
        return float(old[key])
    return value if value is not None else weighted_median((float(m.item[key]), m.weight) for m in members)


def _cold(
    summaries, day_weight, prev_sigs, used_ids, now, days_w, carry, occ, config, local_hour
) -> list[dict]:
    """The ``cold`` signatures, from the cold appliances of the stored days."""
    # the days with the same steps are one appliance; those that learned
    # the most seed the groups
    groups: list[list[_ColdDay]] = []
    for e in sorted(_cold_days(summaries, day_weight), key=lambda e: (-e.learned, e.day)):
        for g in groups:
            if e.day not in {m.day for m in g} and cd.alike(e.item, g[0].item) is not None:
                g.append(e)
                break
        else:
            groups.append([e])
    olds = [s for s in prev_sigs.values() if _group_of(s["kind"], s["band"]) == COLD]

    def closeness(g: list[_ColdDay], old: Mapping) -> float | None:
        d = cd.alike(g[0].item, old)
        if d is not None or old.get("on_w"):
            return d
        # expected before it is seen (no model yet): by its power
        power, mine = float(old.get("power_w") or 0.0), float(g[0].item["power_w"])
        if power > 0 and abs(mine - power) <= config.power_tol * power:
            return abs(mine - power) / power
        return None

    pairs = sorted(
        (not s.get("label"), d, i, s["id"])
        for i, g in enumerate(groups)
        for s in olds
        if (d := closeness(g, s)) is not None
    )
    ids: dict[int, str] = {}
    for _, _, i, sid in pairs:
        if i not in ids and sid not in ids.values():
            ids[i] = sid
    out: list[dict] = []
    for i, members in enumerate(groups):
        sid = ids.get(i)
        if sid is None:
            base = cd.daily_id(_cold_value(members, "power_w", None))
            sid, n = base, 1
            while sid in used_ids:
                n += 1
                sid = f"{base}-{n}"
        used_ids.add(sid)
        old = prev_sigs.get(sid)
        sig = _cold_stats(sid, members, old, now, days_w, config, local_hour)
        sig["occurrences"] = occ.of([r for m in members for r in m.runs], old)
        if sig["weight"] >= config.forget_weight or is_ignored(sig) or sig.get("label"):
            out.append(sig)
    for s in olds:
        if s["id"] in ids.values():
            continue
        sig = _carried(s, carry, days_w)
        sig["occurrences"] = occ.window(s)
        if sig.get("label") or sig["weight"] >= config.forget_weight or is_ignored(sig):
            out.append(sig)
    return out


def _cold_stats(sid, members: list[_ColdDay], old, now, days_w, config, local_hour) -> dict:
    members = sorted(members, key=lambda m: m.day)
    value = {k: _cold_value(members, k, old) for k in _COLD_LEARNED}
    period = value["run_s"] + value["pause_s"]
    hours = [0.0] * 24
    for m in members:
        for r in m.runs:
            hours[local_hour(r.start) % 24] += m.weight
    # the usual run lengths: those of the day that learned the most
    best = max(members, key=lambda m: (m.learned, m.day))
    modes = best.item.get("on_modes_s") if best.learned > 0 else None
    modes = modes or (old or {}).get("on_modes_s") or best.item.get("on_modes_s") or [value["on_s"]]
    energy = [(float(m.item.get("energy_kwh") or 0.0), m.weight) for m in members]
    estimated = sum(float(m.item.get("estimated_kwh") or 0.0) for m in members)
    recent = [(m.day, r) for m in reversed(members) for r in reversed(m.runs)][: config.examples]
    first = members[0].day
    sig = {
        "id": sid,
        "kind": COLD[0],
        "band": COLD[1],
        "label": (old or {}).get("label"),
        "power_w": _r(value["power_w"]),
        "duration_s": _r(value["on_s"]),
        "on_s": _r(value["on_s"], 1),
        "period_s": _r(period, 1),
        "duty": _r(value["run_s"] / period, 2),
        # one use is one run of the compressor
        "weight": round(sum(m.weight * len(m.runs) for m in members), 6),
        "count": sum(len(m.runs) for m in members),
        "days_seen": len({m.day for m in members}),
        "per_week": round(sum(m.weight * len(m.runs) for m in members) / days_w * 7, 2) if days_w else None,
        "first_seen": min(first, old["first_seen"]) if old and old.get("first_seen") else first,
        "last_seen": members[-1].day,
        "hours": [round(h, 2) for h in hours],
        "energy_kwh": round(sum(e for e, _ in energy), 3),
        "weighted_energy_kwh": round(sum(e * w for e, w in energy), 3),
        "examples": [
            {"day": d, "start": r.start, "end": r.start + r.duration, "power_w": round(r.power)}
            for d, r in recent
        ],
        "created_at": (old or {}).get("created_at") or now,
        # the model the daily analysis follows (:func:`cold_models`)
        "on_w": _r(value["on_w"]),
        "off_w": _r(value["off_w"]),
        "on_modes_s": [round(float(s)) for s in modes],
        "run_s": _r(value["run_s"]),
        "pause_s": _r(value["pause_s"]),
        # of ``energy_kwh``: estimated from the duty, where it was not followed
        "estimated_kwh": round(estimated, 3),
    }
    # the reactive power of a run (#112): from the days that measured it
    known = [m for m in members if m.item.get("reactive_var") is not None]
    reactive = weighted_median((float(m.item["reactive_var"]), m.learned or m.weight) for m in known)
    if reactive is None and old:
        reactive = old.get("reactive_var")
    if reactive is not None:
        sig["reactive_var"] = _r(reactive, 1)
    if old and old.get("review"):
        sig["review"] = old["review"]
    return sig


def cold_models(registry: Mapping | None) -> list[dict]:
    """The models of the cold signatures, for the daily analysis
    (``AnalysisConfig.cold_models``): every one that was learned, the ones
    the user ignored marked so (their steps stay theirs, they are not
    reported)."""
    out = []
    for s in (registry or {}).get("signatures") or []:
        if _group_of(s.get("kind"), s.get("band")) != COLD or not s.get("on_w"):
            continue
        model = {k: s.get(k) for k in ("id", *_COLD_LEARNED, "on_modes_s")}
        if s.get("reactive_var") is not None:
            model["reactive_var"] = s["reactive_var"]
        out.append({**model, "ignored": True} if is_ignored(s) else model)
    return out


def _variable_owner(sig: Mapping) -> str | None:
    """Whose a variable signature is, once named (#16): the key of the
    appliance that names it (``appliance``) or that the review validated it
    for, else its name (``label``). None: not named, ignored, or no
    variable signature."""
    if (
        _group_of(sig.get("kind"), sig.get("band")) != VARIABLE
        or is_ignored(sig)
        or not (sig.get("power_w") or 0) > 0
    ):
        return None
    review = sig.get("review") or {}
    validated = review.get("state") == "validated"
    key = sig.get("appliance") or (review.get("appliance") if validated else None)
    if key:
        return f"key:{key}"
    if sig.get("label"):
        return f"label:{sig['label']}"
    return "validated:" if validated else None


def _seen_w(sig: Mapping) -> tuple[float, float] | None:
    """``seen_w`` of a named variable signature: the lowest and the highest
    high level of its uses since it is named (#181)."""
    try:
        lo, hi = (float(v) for v in sig.get("seen_w") or ())
    except (TypeError, ValueError):
        return None
    return (lo, hi) if 0 < lo <= hi else None


class VariableRanges:
    """The power ranges of the named variable appliances (#181).

    A heat pump's high level follows the weather and the hot water, so one
    appliance ends with several ``var-`` signatures, each a centre with the
    tolerance of the group around it. Once they are named for one appliance
    they are **one range**, from the lowest of them less the tolerance to
    the highest plus the tolerance: a block anywhere in it is a use of that
    appliance, of the nearest of its signatures (no tolerance between them),
    and makes no new signature. Nothing here without a named signature.

    A centre is the median of its uses and moves with them (to the lower of
    two levels as soon as it is the more frequent one), so each named
    signature also keeps what its uses covered since it is named
    (``seen_w``, written by :func:`update`): the range never leaves out a
    level the appliance was seen at.

    A signature the user **ignored** keeps the blocks that are within its own
    tolerance and nearer to it than to the appliance's signatures: both are
    the user's decisions."""

    def __init__(self, signatures: Iterable[Mapping], tol: float):
        self.tol = tol
        self.owners: dict[str, list[tuple[float, str]]] = {}
        self.ignored: list[float] = []
        self.ranges: dict[str, tuple[float, float]] = {}
        for s in signatures:
            owner = _variable_owner(s)
            if owner is not None:
                p = float(s["power_w"])
                self.owners.setdefault(owner, []).append((p, s["id"]))
                lo, hi = _seen_w(s) or (p, p)
                a, b = self.ranges.get(owner, (math.inf, -math.inf))
                self.ranges[owner] = (min(a, lo, p * (1 - tol)), max(b, hi, p * (1 + tol)))
            elif (
                _group_of(s.get("kind"), s.get("band")) == VARIABLE
                and is_ignored(s)
                and (s.get("power_w") or 0) > 0
            ):
                self.ignored.append(float(s["power_w"]))
        self.ids = {sid: owner for owner, c in self.owners.items() for _, sid in c}

    def __bool__(self) -> bool:
        return bool(self.owners)

    def _nearest(self, power: float) -> tuple[float, str] | None:
        """(distance, id) of the nearest signature of an appliance whose
        range holds ``power``."""
        best = None
        for owner, (lo, hi) in self.ranges.items():
            if lo <= power <= hi:
                d, sid = min((abs(power - p), sid) for p, sid in self.owners[owner])
                if best is None or (d, sid) < best:
                    best = (d, sid)
        return best

    def of(self, power: float) -> str | None:
        """The id of the named signature a block of this high level is a use
        of, or None (out of every range, or an ignored signature's)."""
        best = self._nearest(power)
        if best is None:
            return None
        if any(abs(power - p) <= self.tol * p and abs(power - p) < best[0] for p in self.ignored):
            return None
        return best[1]

    def range_of(self, sid: str) -> tuple[float, float] | None:
        """The range of the appliance a named signature is of."""
        return self.ranges.get(self.ids.get(sid))

    def touching(self, power: float) -> str | None:
        """The owner (:func:`_variable_owner`) a signature of this power
        would extend: the range of a signature (its power and the tolerance
        around it) touches or overlaps the appliance's. The nearest range
        when several do; None when none does."""
        lo, hi = power * (1 - self.tol), power * (1 + self.tol)
        near = [
            (max(a - power, power - b, 0.0), owner)
            for owner, (a, b) in self.ranges.items()
            if lo <= b and a <= hi
        ]
        return min(near)[1] if near else None


def _variable_tol(registry: Mapping | None) -> float:
    return float((registry or {}).get("variable_tol") or RegistryConfig.variable_tol)


def variable_ranges(registry: Mapping | None) -> VariableRanges:
    """The :class:`VariableRanges` of a registry."""
    return VariableRanges((registry or {}).get("signatures") or [], _variable_tol(registry))


def variable_offer(
    registry: Mapping | None, sig: Mapping, ranges: VariableRanges | None = None
) -> dict | None:
    """The named variable appliance a ``var-`` signature that is not named
    is probably another level of (#181), for the review: ``{"appliance":
    key or None, "label": name or None, "range_w": [low, high]}``. Its own
    range (power and tolerance) touches the appliance's; None otherwise, or
    when it is no variable signature, or is named already."""
    if _group_of(sig.get("kind"), sig.get("band")) != VARIABLE or not (sig.get("power_w") or 0) > 0:
        return None
    if _variable_owner(sig) is not None:
        return None
    ranges = ranges or variable_ranges(registry)
    owner = ranges.touching(float(sig["power_w"]))
    if owner is None:
        return None
    kind, _, value = owner.partition(":")
    ids = {sid for sid, o in ranges.ids.items() if o == owner}
    label = next(
        (s["label"] for s in (registry or {}).get("signatures") or [] if s["id"] in ids and s.get("label")),
        None,
    )
    lo, hi = ranges.ranges[owner]
    return {
        "appliance": value if kind == "key" else None,
        "label": label,
        "range_w": [round(lo), round(hi)],
    }


def variable_models(registry: Mapping | None) -> list[dict]:
    """``[{id, power_w, range_w}]`` of the variable appliances the user named
    (#16): the signatures of kind ``variable`` an appliance names (``label``)
    or the review validated, not ignored. Their blocks absorb the uses their
    modulation made (``AnalysisConfig.variable_models``). ``range_w`` is the
    range of the appliance's signatures together (#181,
    :class:`VariableRanges`): a block anywhere in it is the appliance's."""
    ranges = variable_ranges(registry)
    out = []
    for s in (registry or {}).get("signatures") or []:
        if s.get("id") in ranges.ids:
            lo, hi = ranges.range_of(s["id"])
            out.append({"id": s["id"], "power_w": float(s["power_w"]), "range_w": [lo, hi]})
    return out


def variable_others(registry: Mapping | None, config: vb.VariableConfig | None = None) -> list[dict]:
    """``[{id, kind, band, power_w}]``: the appliances of their own next to
    the named variable appliances (#133), for the daily analysis
    (``AnalysisConfig.variable_others``).

    The steps of a variable appliance's modulation are paired into uses that
    only exist inside its blocks, of whatever size the modulation had. So a
    signature of simple or cycling uses that an appliance names or the review
    validated, or whose occurrences were seen ``own_uses`` times **not
    inside** a block of a named variable signature (theirs, with the margin
    of the absorption), is another appliance: a kettle, a hob, a water
    heater. A named block leaves its uses alone, also when they fall inside
    it. Empty while no variable signature is named."""
    cfg = config or vb.VARIABLE
    sigs = (registry or {}).get("signatures") or []
    named = {m["id"] for m in variable_models(registry)}
    if not named:
        return []
    margin = cfg.absorb_margin_s
    blocks = sorted(
        (float(o[0]) - margin, float(o[0]) + float(o[1]) + margin)
        for s in sigs
        if s["id"] in named
        for o in s.get("occurrences") or []
    )
    starts = [b[0] for b in blocks]
    ends: list[float] = []  # the furthest end of the blocks begun by each one
    for _, e in blocks:
        ends.append(max(e, ends[-1]) if ends else e)

    def inside(o) -> bool:
        i = bisect.bisect_right(starts, float(o[0]))
        return i > 0 and ends[i - 1] >= float(o[0]) + float(o[1])

    out = []
    for s in sigs:
        if s.get("kind") not in ("steady", "cycling") or is_taught(s) or not (s.get("power_w") or 0) > 0:
            continue
        own = bool(s.get("label")) or (s.get("review") or {}).get("state") == "validated"
        if not own:
            own = sum(1 for o in s.get("occurrences") or [] if not inside(o)) >= cfg.own_uses
        if own:
            out.append(
                {"id": s["id"], "kind": s["kind"], "band": s.get("band"), "power_w": float(s["power_w"])}
            )
    return out


def small_models(registry: Mapping | None) -> list[dict]:
    """The signatures of the long small uses (#110), for the daily analysis
    (``AnalysisConfig.small_models``): ``{id, power_w}``, with
    ``reactive_var`` when the signature has one (#112). The uses of their
    power are activations of the day; an ignored one too (it is hidden by
    the review, as any ignored signature). A taught one (#80) comes with
    its ``template``, and is searched for instead (:mod:`.taught`)."""
    return [
        {"id": s["id"], "power_w": s["power_w"]}
        | ({} if s.get("reactive_var") is None else {"reactive_var": s["reactive_var"]})
        | ({"template": dict(s["taught"]["template"])} if is_taught(s) else {})
        for s in (registry or {}).get("signatures") or []
        if _group_of(s.get("kind"), s.get("band")) == SMALL and (s.get("power_w") or 0) > 0
    ]


class _SampleAct:
    """A candidate cycle seen as an activation by :func:`_new_id`."""

    def __init__(self, sample: mp.Sample):
        self.power = sample.power
        self.weight = sample.weight


def _multiphase_stats(sid, members, template, old, now, days_w, config, local_hour) -> dict:
    weight = sum(s.weight for s in members)
    hours = [0.0] * 24
    for s in members:
        hours[local_hour(s.start) % 24] += s.weight
    seen = sorted({s.day for s in members})
    first = min(seen[0], old["first_seen"]) if old and old.get("first_seen") else seen[0]
    recent = sorted(members, key=lambda s: -s.start)[: config.examples]
    sig = {
        "id": sid,
        "kind": MULTIPHASE[0],
        "band": MULTIPHASE[1],
        "label": (old or {}).get("label"),
        "power_w": _r(weighted_median((s.power, s.weight) for s in members)),
        "duration_s": _r(weighted_median((s.duration, s.weight) for s in members)),
        "on_s": None,
        "period_s": None,
        "duty": None,
        "weight": round(weight, 6),
        "count": len(members),
        "days_seen": len(seen),
        "per_week": round(weight / days_w * 7, 2) if days_w else None,
        "first_seen": first,
        "last_seen": seen[-1],
        "hours": [round(h, 2) for h in hours],
        "energy_kwh": round(sum(s.energy_kwh for s in members), 3),
        "weighted_energy_kwh": round(sum(s.energy_kwh * s.weight for s in members), 3),
        "examples": [
            {"day": s.day, "start": s.start, "end": s.end, "power_w": round(s.power)} for s in recent
        ],
        "created_at": (old or {}).get("created_at") or now,
        "phases": [p.to_dict() for p in template],
        # of the candidates that are the cycle whole (#161)
        "cycle_kwh": _r(
            weighted_median(
                (s.energy_kwh, s.weight) for s in ([s for s in members if not s.part] or members)
            ),
            3,
        ),
    }
    if old and old.get("review"):
        sig["review"] = old["review"]
    return sig


def _carried(old, carry, days_w) -> dict:
    """A previous signature without stored activations any more."""
    sig = dict(old)
    sig["weight"] = round(old.get("weight", 0.0) * carry, 6)
    sig["hours"] = [round(h * carry, 2) for h in old.get("hours") or [0.0] * 24]
    sig["weighted_energy_kwh"] = round((old.get("weighted_energy_kwh") or 0.0) * carry, 6)
    sig["per_week"] = round(sig["weight"] / days_w * 7, 2) if days_w else None
    return sig


# ---------------------------------------------------------------------------
# switched loads
# ---------------------------------------------------------------------------
def _switched_memory(prev, summaries, day_weight, carry, config) -> list[dict]:
    """Learned power and polarity of the switch-driven loads. Only days on
    which some transitions were confirmed by the load count; a day without
    transitions keeps the last known values.

    A day that found the load opposite to its configuration counts only with
    the evidence the analysis now asks for (#214, ``known.FLIP_MIN_MATCHED``):
    a day summary of an older version may hold a load turned over on one
    matched transition, on for the whole day at the power of another
    appliance. What was learned from such days alone is forgotten: a memory
    whose last day is still among the summaries, and no longer counts, has
    nothing left under it (a memory older than the summaries is carried)."""
    obs: dict[str, list[tuple[str, dict, float]]] = {}
    for d in sorted(summaries):
        for k in summaries[d].get("known_loads") or []:
            entity = k.get("entity_id")
            matched = k.get("matched") or 0
            if k.get("inverted") and matched < FLIP_MIN_MATCHED:
                continue
            if entity and matched > 0 and (k.get("power_w") or 0) > 0:
                obs.setdefault(entity, []).append((d, k, day_weight[d]))

    old = {x["entity_id"]: x for x in (prev or {}).get("switched_loads", [])}
    out = []
    for entity in sorted(set(obs) | set(old)):
        rows = obs.get(entity)
        if not rows:
            if old[entity].get("last_seen") in summaries:
                continue  # learned from days that no longer count (#214)
            x = dict(old[entity])
            x["weight"] = round(x.get("weight", 0.0) * carry, 6)
            if x["weight"] >= config.forget_weight:
                out.append(x)
            continue
        votes: dict[bool, float] = {}
        for _, k, w in rows:
            inv = bool(k.get("inverted"))
            votes[inv] = votes.get(inv, 0.0) + w * k["matched"]
        inverted = max(votes, key=lambda v: votes[v])
        last = [k for _, k, _ in rows if bool(k.get("inverted")) == inverted][-1]
        weight = sum(w for _, _, w in rows)
        if weight < config.forget_weight:
            continue
        first = rows[0][0]
        if entity in old and old[entity].get("first_seen"):
            first = min(first, old[entity]["first_seen"])
        out.append(
            {
                "entity_id": entity,
                "name": rows[-1][1].get("name") or entity,
                "power_w": _r(weighted_median((k["power_w"], w * k["matched"]) for _, k, w in rows)),
                "inverted": inverted,
                "on_states": list(last.get("on_states") or []),
                "weight": round(weight, 6),
                "days_seen": len(rows),
                "first_seen": first,
                "last_seen": rows[-1][0],
            }
        )
    return out


# ---------------------------------------------------------------------------
# peak threshold
# ---------------------------------------------------------------------------
def _in_window(day: str, until: str, window_days: int) -> bool:
    d, u = dt.date.fromisoformat(day), dt.date.fromisoformat(until)
    return u - dt.timedelta(days=window_days) <= d < u


def peak_reference(maxima: Mapping[str, float], day: str, window_days: int = 30) -> float | None:
    """Highest daily maximum of the ``window_days`` days before ``day`` (ISO
    dates); None when none is stored: the threshold is then relative to the
    day's own maximum."""
    values = [m for d, m in maxima.items() if m is not None and _in_window(d, day, window_days)]
    return max(values) if values else None


# ---------------------------------------------------------------------------
# registry ids in daily reports
# ---------------------------------------------------------------------------
class Matcher:
    """Registry id of an activation: the nearest signature of the same kind
    and duration band within the power tolerance (the clustering's rule).
    The held signatures (#210, :func:`is_held`) are left out."""

    def __init__(self, registry: Mapping | None):
        registry = registry or {}
        self.tol = float(registry.get("power_tol") or RegistryConfig.power_tol)
        # blocks of variable power (#109): their own, wider tolerance
        self.variable_tol = float(registry.get("variable_tol") or RegistryConfig.variable_tol)
        self.centers: dict[tuple[str, str], list[tuple[float, str]]] = {}
        # recognised cycles carry the id of their template
        self.multiphase = {
            s["id"] for s in registry.get("signatures") or [] if _group_of(s["kind"], s["band"]) == MULTIPHASE
        }
        self.colds = [s for s in registry.get("signatures") or [] if _group_of(s["kind"], s["band"]) == COLD]
        # the taught small appliances (#80) are matched by their uses' own mark only
        self.taught = {s["id"] for s in registry.get("signatures") or [] if is_taught(s)}
        self.smalls = [m for m in small_models(registry) if m["id"] not in self.taught]
        # the named variable appliances take the blocks of their range (#181)
        self.ranges = VariableRanges(registry.get("signatures") or [], self.variable_tol)
        for s in registry.get("signatures") or []:
            if s["id"] in self.taught or is_held(s):
                # a held one (#210): no use is its own until a cluster is shown to be
                continue
            self.centers.setdefault(_group_of(s["kind"], s["band"]), []).append(
                (float(s["power_w"]), s["id"])
            )
        for c in self.centers.values():
            c.sort()

    def match(self, activation: Mapping) -> str | None:
        if activation.get("multiphase"):
            sid = activation.get("signature")
            return sid if sid in self.multiphase else None
        try:
            group = activation_group(activation)
            power = float(activation["power_w"])
        except (KeyError, TypeError, ValueError):
            return None
        if group == SMALL and activation.get("taught") in self.taught:
            return activation["taught"]
        if group == SMALL and any("reactive_var" in m for m in self.smalls):
            # the signature of its power and of its reactive power (#112)
            cfg = sm.SmallConfig(model_tol=self.tol)
            model = sm.model_of(power, self.smalls, cfg, activation.get("reactive_var"))
            return model["id"] if model else None
        if group == VARIABLE and (sid := self.ranges.of(power)) is not None:
            return sid
        return _nearest(self.centers.get(group, []), power, self.tol_of(group))

    def tol_of(self, group: tuple[str, str]) -> float:
        return self.variable_tol if group == VARIABLE else self.tol

    def cold(self, item: Mapping) -> str | None:
        """Registry id of a cold appliance of a daily report (``cold``):
        the cold signature with the same steps, the nearest first."""
        near = [(d, s["id"]) for s in self.colds if (d := cd.alike(item, s)) is not None]
        return min(near)[1] if near else None

    def near(self, kind: str, band: str, power_w: float, within: float = 2.0) -> list[tuple[str, float]]:
        """The signatures of a group whose power is within ``within`` times
        the tolerance, as ``(id, distance)`` with the distance in tolerances
        (``|power - center| / (tol x center)``), nearest in watts first:
        the first one within a distance of 1 is the one :meth:`match` gives
        (the live candidates rank all of them)."""
        out = []
        tol = self.tol_of(_group_of(kind, band))
        for center, sid in self.centers.get(_group_of(kind, band), []):
            if center > 0:
                d = abs(power_w - center) / (tol * center)
                if d <= within:
                    out.append((abs(power_w - center), sid, d))
        out.sort(key=lambda x: x[0])
        return [(sid, d) for _, sid, d in out]


def cycle_templates(registry: Mapping | None, validated_only: bool = True) -> dict[str, list[dict]]:
    """``{id: phases}`` of the multiphase signatures the daily analysis
    recognises cycles of (``AnalysisConfig.cycle_templates``): by default
    only those the user validated (named by an appliance, or linked in the
    review), so that the energy of the steady signatures a cycle absorbs
    (its heating phase) only moves once the user agreed."""
    out = {}
    for s in (registry or {}).get("signatures") or []:
        if _group_of(s.get("kind"), s.get("band")) != MULTIPHASE or not s.get("phases") or is_ignored(s):
            continue
        validated = s.get("label") or (s.get("review") or {}).get("state") == "validated"
        if validated or not validated_only:
            out[s["id"]] = list(s["phases"])
    return out


def match(registry: Mapping | None, activation: Mapping) -> str | None:
    return Matcher(registry).match(activation)


def annotate_report(report: dict, registry: Mapping | None, matcher: Matcher | None = None) -> dict:
    """Add ``registry_id`` to the activations, the daily signatures (the
    registry id most of its activations have), the cold appliances (#89:
    the cold signature with the same steps) and the signature parts of the
    peaks. Modifies and returns ``report``; the daily ids are kept.
    ``matcher``: the registry's, when the caller annotates many days."""
    m = matcher or Matcher(registry)
    by_start: dict[float, str | None] = {}
    votes: dict[str, dict[str, int]] = {}
    for a in report.get("activations") or []:
        rid = m.match(a)
        a["registry_id"] = rid
        by_start[a.get("start")] = rid
        if a.get("signature") and rid:
            v = votes.setdefault(a["signature"], {})
            v[rid] = v.get(rid, 0) + 1
    cold = {}
    for c in report.get("cold") or []:
        c["registry_id"] = cold[c.get("id")] = m.cold(c)
    for s in report.get("signatures") or []:
        if s.get("kind") == COLD[0]:
            s["registry_id"] = cold.get(s.get("id"))
            continue
        v = votes.get(s.get("id"))
        s["registry_id"] = max(v, key=lambda r: (v[r], r)) if v else None
    for p in report.get("peaks") or []:
        for part in p.get("parts") or []:
            if part.get("kind") == "signature":
                part["registry_id"] = by_start.get(part.get("since"))
    return report


# ---------------------------------------------------------------------------
# user appliances: labels and expected signatures
# ---------------------------------------------------------------------------
# kind, band of the groups a signature can be in
GROUPS = (("steady", "short"), ("steady", "medium"), ("steady", "long"), ("cycling", "session"))
# the groups an appliance's signature source can name (a multiphase one is
# learned only: it cannot be expected from a power alone, see the API)
SOURCE_GROUPS = (*GROUPS, MULTIPHASE, COLD, SMALL, VARIABLE)
# typical duration of an expected signature, before its first use is seen
_BAND_DURATION_S = {
    "short": 120,
    "medium": 1200,
    "long": 7200,
    "session": 1800,
    "cycle": 5400,
    "cold": 600,
    "variable": 3600,
    "small": 7200,
}


def nearest_signature(registry: Mapping | None, kind: str, band: str, power_w: float) -> dict | None:
    """The signature of ``registry`` an activation of this group and power
    would be matched to (the clustering's rule), or None."""
    registry = registry or {}
    tol = float(registry.get("power_tol") or RegistryConfig.power_tol)
    group = _group_of(kind, band)
    sigs = {
        s["id"]: s
        for s in registry.get("signatures") or []
        if _group_of(s["kind"], s["band"]) == group and not is_taught(s)
    }
    centers = sorted((float(s["power_w"]), sid) for sid, s in sigs.items() if s.get("power_w"))
    sid = _nearest(centers, float(power_w), tol)
    return sigs.get(sid) if sid else None


def expected_signature(
    registry: Mapping | None, kind: str, band: str, power_w: float, label: str | None, now: float
) -> dict:
    """A signature the user expects before it is seen ("Kettle, 2000 W"):
    no activation, weight 0, kept while labelled. The first cluster of the
    same group within the power tolerance takes its id (labelled signatures
    are matched first), so the appliance is recognised from its first use."""
    kind, band = _group_of(kind, band)
    used = {s["id"] for s in (registry or {}).get("signatures") or []}
    base = signature_id(kind, band, power_w)
    sid, n = base, 1
    while sid in used:
        n += 1
        sid = f"{base}-{n}"
    cycling = kind == "cycling"
    return {
        "id": sid,
        "kind": kind,
        "band": band,
        "label": label,
        "power_w": round(power_w),
        "duration_s": _BAND_DURATION_S[band],
        "on_s": None,
        "period_s": None,
        "duty": 0.5 if cycling else None,
        "weight": 0.0,
        "count": 0,
        "days_seen": 0,
        "per_week": 0.0,
        "first_seen": None,
        "last_seen": None,
        "hours": [0.0] * 24,
        "energy_kwh": 0.0,
        "weighted_energy_kwh": 0.0,
        "examples": [],
        "occurrences": [],
        "created_at": now,
        "expected": True,
    } | ({"phases": [], "cycle_kwh": None} if (kind, band) == MULTIPHASE else {})
