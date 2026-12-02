"""Taught small appliances (#80): a plug teaches what the whole-house
curve shows of an appliance under the step thresholds, and the long small
uses (:mod:`.small`) are then searched for that template specifically.

Blind, a long small use is "about 100 W for hours", and a house has several
loads like that: the signature of kind ``small`` they make together cannot
be named. A plug on one of them, for a few days, says which uses are its
own. It gives the times and the truth; what is learned is what the
whole-house meter sees at those times, because that is what will be
searched once the plug is gone (a plug that says 65 W for a compressor whose
steps are +87 W and -72 W on the house curve teaches the wrong power).

**The observation** of one run of the plug (:func:`observe`):

* its **on-edge** and its **off-edge**: the edge of the house curve (one
  step of the detector, or two of the same sign within a minute,
  :class:`.small.Edge`) between the plug's last reading before its own
  edge and the reading that shows it (a plug is read every minute or so,
  and Home Assistant records a reading only when it changes: at most
  ``lead_s`` before), of about what the plug's power changed by there; the
  nearest in time of those within half that margin, else of the others.
  Their sizes (they may differ) and their reactive steps when the
  reactive power is read (#112). An appliance that stops in
  stages minutes apart (a television, then its set-top box) has no
  off-edge of its full power: the edge of a stage is not kept;
* its **stop as the house has it** (#120): every low step down between the
  plug's last reading before its off-edge and a minute after the reading
  that shows it. The plug measures its own appliance; the house meter sees
  what stops with it (the same remote control, a power strip), and the
  last stage of a stop in stages;
* what the **level** of the curve does there: how much it rises at the
  start and comes down at the end.

An edge that is not there (a big load hid it) is simply missing from the
observation.

**The template** (:func:`learn`) of the runs of the plug's usual power, once
the curve showed ``min_seen`` of them: the median on-edge and off-edge, the
power between the two, the tolerance on an edge (from how much the edges
seen differ, between ``tol`` and ``max_tol`` of the power), the reactive
power (the median of the edges that were measured, at least
``min_reactive``), and the range of the durations seen, widened
(``shorter``, ``longer``). And its **other stops**: the edges at the stops
observed that the usual off-edge does not take, grouped by size, each group
``min_stop`` runs showed with its own size, tolerance and reactive power
(that of everything that stops there together).

**The targeted search** (:func:`find`), on the edges and the level the long
small uses are read on, before the blind search (the edges it takes are no
longer free):

* an edge is the template's when its size is within the tolerance of the
  template's own on-edge or off-edge, and its reactive power, when both are
  known, agrees with the template's. One whose reactive power is measured
  and is another one is never the template's, whatever its size. An edge
  whose reactive power agrees is **confirmed**;
* a use lasts what the template lasts: a use of the right power and of a
  duration never seen is not the appliance;
* with a confirmed edge the search is **more tolerant** than the blind one,
  because the edge itself says which appliance it is: a pair needs the
  level to show one of its two ends only (another load that starts within a
  minute of the off-step hides that end); a pair of two confirmed edges
  comes before any other, the shortest first, and may span a stretch where
  the level went back to where it was before the use (another load of that
  power stopped meanwhile: the level alone would end the use there); and a
  single edge is followed
  from the level on its own side (the level before an off-step, minus the
  power) when the other side is not where the house was;
* without one it is **as strict** as the blind search (:func:`.small.pair_ok`
  on both ends), and a single edge is not followed at all when the template
  has a reactive power: nothing then tells the appliance from another load
  of its power.

An off-edge may also be one of the template's other stops: with a reactive
power in the template, only when the stop's own is known and agrees (more
accepted stops is more wrong pairs). The use then has the power of its
on-edge, and a stop in stages ends at its last stage.

With ``solar_reactive`` (#119, off: measured on a real house with a power
factor, it read too few of the daytime edges, and not well enough) the
reactive step of an edge the solar hours left unmeasured is taken from the
readings made under a steady production (``sunny``, :func:`load_var`), for
this search and the observation only: the steps themselves keep no
reactive step, and the blind search and the cold appliances read what they
read before.

What is not searched: a use both edges of which are hidden.

Pure and standard library only. Nightly only, behind the adaptive
threshold; nothing here runs without a template.
"""

from __future__ import annotations

import bisect
import dataclasses
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from . import reactive as rx
from . import small as sm
from .activations import Activation
from .steps import ROBUST_SIGMA, Step


@dataclass(frozen=True)
class TaughtConfig:
    # the edge of the house curve is the plug's when it lies between the plug's reading
    # before its own edge and the one that shows it: at most this long before it ...
    lead_s: float = 300.0
    slack_s: float = 20.0  # ... the two clocks and the detector's window allowed for
    edge_share: float = 0.5  # ... and its size within this of what the plug's power changed by
    same_power: float = 0.3  # the runs the template is learned from: within this of the usual power
    min_seen: int = 3  # runs the curve must have shown (an edge at least) before a template
    # the tolerance on an edge: this share of the power, this many W, or ``spread_k``
    # times the spread of the edges seen; never above ``max_tol`` of the power
    tol: float = 0.12
    tol_w: float = 10.0
    spread_k: float = 2.0
    max_tol: float = 0.3
    min_reactive: int = 2  # edges whose reactive step was measured, for a reactive power
    # the durations searched: from this share of the shortest run to this of the longest
    shorter: float = 0.75
    longer: float = 1.5
    # a reading of the plug in the middle of a change (less than this before the next one,
    # and not a level of its own) is not a stage: the change is one edge
    transit_s: float = 60.0
    # the stop as the house has it (#120): the low steps down to this long after the
    # reading that shows the plug off ...
    stop_after_s: float = 60.0
    stop_merge_s: float = 60.0  # ... two of them this close being one edge, as in the search
    min_stop: int = 2  # ... and a stop that is not the usual one is learned once this many runs showed it
    # the reactive step of the edges a template is compared with is also read in the solar
    # hours, where the production is steady (#119, :class:`.reactive.Steady`); the blind
    # search and the cold appliances keep the hours without production
    solar_reactive: bool = False


TAUGHT = TaughtConfig()


@dataclass(frozen=True)
class Template:
    """What the house curve shows of a taught appliance."""

    id: str
    power_w: float
    on_w: float
    off_w: float
    tol_w: float
    min_s: float
    max_s: float
    reactive_var: float | None = None
    # the other stops the house showed (#120): ``(size, tolerance, reactive power or None)``
    stops: tuple[tuple[float, float, float | None], ...] = ()

    @classmethod
    def from_dict(cls, sid: str, d: Mapping) -> Template | None:
        try:
            q = d.get("reactive_var")
            t = cls(
                id=str(sid),
                power_w=float(d["power_w"]),
                on_w=float(d.get("on_w") or d["power_w"]),
                off_w=float(d.get("off_w") or d["power_w"]),
                tol_w=float(d["tol_w"]),
                min_s=float(d["min_s"]),
                max_s=float(d["max_s"]),
                reactive_var=None if q is None else float(q),
                stops=tuple(
                    (
                        float(x["w"]),
                        float(x["tol_w"]),
                        None if x.get("reactive_var") is None else float(x["reactive_var"]),
                    )
                    for x in d.get("stops") or ()
                ),
            )
        except (KeyError, TypeError, ValueError):
            return None
        if any(w <= 0 or tol <= 0 for w, tol, _ in t.stops):
            return None
        return t if t.power_w > 0 and t.tol_w > 0 and 0 < t.min_s <= t.max_s else None


def templates_of(models: Iterable[Mapping]) -> list[Template]:
    """The templates among the signatures of kind ``small`` the registry
    gave (``small_models``): those a plug taught."""
    out = []
    for m in models:
        if isinstance(m.get("template"), Mapping) and m.get("id"):
            t = Template.from_dict(m["id"], m["template"])
            if t is not None:
                out.append(t)
    return out


Sunny = Mapping[float, tuple[float, float]]


def load_var(steps: Sequence[Step], sunny: Sunny | None = None) -> tuple[float, float] | None:
    """:func:`.reactive.of_steps` for the edges a template is compared with
    (#119): a step whose reactive step was not measured because the panels
    produce may have one in ``sunny`` (``{time of the step: (reactive step,
    uncertainty)}``, read under a steady production). None when a step has
    neither."""
    total = u = 0.0
    for s in steps:
        part = rx.of_load(s)
        if part is None and sunny and s.ts in sunny:
            q, q_u = sunny[s.ts]
            part = (q if s.delta > 0 else -q), q_u
        if part is None:
            return None
        total, u = total + part[0], u + part[1]
    return (total, u) if steps else None


# ---------------------------------------------------------------------------
# what the house curve shows of a run of the plug
# ---------------------------------------------------------------------------
def _edge_near(
    edges: Sequence[sm.Edge], ts: float, since: float | None, size_w: float, up: bool, cfg: TaughtConfig
):
    lead = cfg.lead_s if since is None else min(cfg.lead_s, ts - since + cfg.slack_s)
    near = [
        e
        for e in edges
        if (e.delta > 0) == up
        and ts - lead <= e.first <= ts + cfg.slack_s
        and abs(e.size - size_w) <= cfg.edge_share * size_w
    ]
    # one of about that size first (a stage, or two loads at once, is further), then the nearest in time
    close = cfg.edge_share / 2 * size_w
    return min(near, key=lambda e: (abs(e.size - size_w) > close, abs(e.first - ts)), default=None)


def watched_run(run, points: Sequence[tuple[float, float | None]] = (), cfg: TaughtConfig = TAUGHT) -> dict:
    """A run of the plug as :func:`observe` reads it: ``{start, end,
    power_w}`` and, from the plug's readings (``points``, sorted), when it
    was last read before each of its edges (``start_from``, ``end_from``)
    and what its power changed by there (``on_plug_w``, ``off_plug_w``). A
    reading taken in the middle of a change (92 W, 26 W half a minute
    later, then nothing) is not a level of the appliance: the change is one
    edge, from the reading before it."""
    out = {"start": run.start, "end": run.end, "power_w": run.power_w}
    known = [(t, v) for t, v in points if v is not None]
    times = [t for t, _ in known]
    part = 1.0 - cfg.same_power

    def passing(k: int, nxt: int, ref: int) -> bool:
        """Reading ``k`` was taken while the power went to that of ``nxt``."""
        return abs(known[nxt][0] - known[k][0]) <= cfg.transit_s and known[k][1] < part * known[ref][1]

    i = bisect.bisect_left(
        times, run.start - 1.0
    )  # the reading that shows the edge (a stored run is rounded)
    if 0 < i < len(known):
        top = i
        while top + 1 < len(known) and passing(top, top + 1, top + 1):
            top += 1
        out["start_from"] = known[i - 1][0]
        out["on_plug_w"] = abs(known[top][1] - known[i - 1][1])
    i = bisect.bisect_left(times, run.end - 1.0)
    if 0 < i < len(known):
        top = i - 1
        while top > 0 and passing(top, top + 1, top - 1):
            top -= 1
        out["end_from"] = known[top][0]
        out["off_plug_w"] = abs(known[i][1] - known[top][1])
    return out


def _stop_of(
    steps: Sequence[Step], ts: float, since: float | None, cfg: TaughtConfig, sunny: Sunny | None = None
) -> list[list]:
    """The stop as the house has it (#120): every free low step down between
    the plug's last reading before its off-edge and ``stop_after_s`` after
    the reading that shows it, as ``[seconds from the plug's edge, size,
    reactive power of what stopped or None]``. The plug measures its own
    appliance; the house meter sees what stops with it."""
    lead = cfg.lead_s if since is None else min(cfg.lead_s, ts - since + cfg.slack_s)
    out = []
    for s in steps:
        if s.low and s.delta < 0 and ts - lead <= s.ts <= ts + cfg.stop_after_s:
            q = load_var([s], sunny)
            out.append([round(s.ts - ts), round(-s.delta, 1), None if q is None else round(q[0], 1)])
    return out


def observe(
    runs: Iterable[Mapping],
    steps: Iterable[Step],
    level: sm.Level,
    cfg: TaughtConfig = TAUGHT,
    scfg: sm.SmallConfig = sm.SMALL,
    sunny: Sunny | None = None,
) -> list[dict]:
    """One observation per run of the plug (:func:`watched_run`):
    ``{start, end, plug_w}`` with, when the curve has them, ``on_w`` /
    ``off_w`` (the sizes of its edges), ``on_var`` / ``off_var`` (the
    reactive power of the load from each, when measured), ``rise_w`` /
    ``fall_w`` (the level raised at the start, come down at the end), and
    ``stop``: every low step down the curve has at the plug's off-edge
    (:func:`_stop_of`), with ``stop_plug_w`` when the plug lost something
    else than its power there (the last stage of a stop in stages).
    ``steps``: every step of the analysis nothing measured explains.
    ``sunny``: the reactive steps read in the solar hours (:func:`load_var`)."""
    free = sorted((s for s in steps if not s.explained_by), key=lambda s: s.ts)
    edges = sm.edges_of(free, scfg)
    g, ref = scfg.guard_s, scfg.ref_s
    out = []
    for run in runs:
        start, end, power = float(run["start"]), float(run["end"]), float(run["power_w"])
        obs: dict = {"start": round(start), "end": round(end), "plug_w": round(power, 1)}
        on = off = None
        # the edge of a stage (the plug's power changed by something else there) is not the appliance's
        size = float(run.get("on_plug_w") or power)
        if abs(size - power) <= cfg.same_power * power:
            on = _edge_near(edges, start, run.get("start_from"), size, True, cfg)
        size = float(run.get("off_plug_w") or power)
        if abs(size - power) <= cfg.same_power * power:
            off = _edge_near(edges, end, run.get("end_from"), size, False, cfg)
        stop = _stop_of(free, end, run.get("end_from"), cfg, sunny)
        if stop:
            obs["stop"] = stop
            if abs(size - power) > cfg.same_power * power:
                obs["stop_plug_w"] = round(size, 1)
        for name, edge in (("on", on), ("off", off)):
            if edge is None:
                continue
            obs[f"{name}_w"] = round(edge.size, 1)
            q = load_var(edge.steps, sunny)
            if q is not None:
                obs[f"{name}_var"] = round(q[0], 1)
        a0, a = (on.first, on.last) if on else (start, start)
        b, b1 = (off.first, off.last) if off else (end, end)
        part = min(ref, max(b - a, 0.0) / 2)
        before = level.floor(a0 - g - ref, a0 - g, scfg.floor_q, scfg.min_ref)
        head = level.floor(a + g, a + g + part, scfg.floor_q, scfg.min_ref)
        tail = level.floor(b - g - part, b - g, scfg.floor_q, scfg.min_ref)
        after = level.floor(b1 + g, b1 + g + ref, scfg.floor_q, scfg.min_ref)
        if before is not None and head is not None:
            obs["rise_w"] = round(head - before, 1)
        if after is not None and tail is not None:
            obs["fall_w"] = round(tail - after, 1)
        out.append(obs)
    return out


def _numbers(observations: Iterable[Mapping], key: str) -> list[float]:
    out = []
    for o in observations:
        try:
            if o.get(key) is not None:
                out.append(float(o[key]))
        except (TypeError, ValueError):
            continue
    return out


def learn(observations: Iterable[Mapping], cfg: TaughtConfig = TAUGHT) -> dict | None:
    """The template of the observations (:func:`observe`), as stored in the
    signature: ``{power_w, on_w, off_w, tol_w, min_s, max_s}``,
    ``reactive_var`` when it was measured, and what it was learned from
    (``runs`` of the usual power, ``seen`` by the curve, ``both`` edges
    seen). None while the curve showed fewer than ``min_seen`` runs."""
    obs = [o for o in observations if _numbers([o], "plug_w")]
    if not obs:
        return None
    usual = statistics.median(_numbers(obs, "plug_w"))
    mine = [o for o in obs if abs(float(o["plug_w"]) - usual) <= cfg.same_power * usual]
    ons, offs = _numbers(mine, "on_w"), _numbers(mine, "off_w")
    seen = [o for o in mine if o.get("on_w") is not None or o.get("off_w") is not None]
    if len(seen) < cfg.min_seen:
        return None
    on_w = statistics.median(ons or offs)
    off_w = statistics.median(offs or ons)
    power = (on_w + off_w) / 2
    apart = [abs(v - on_w) for v in ons] + [abs(v - off_w) for v in offs]
    spread = ROBUST_SIGMA * statistics.median(apart) if len(apart) >= 3 else 0.0
    tol_w = min(max(cfg.tol_w, cfg.tol * power, cfg.spread_k * spread), cfg.max_tol * power)
    durations = [float(o["end"]) - float(o["start"]) for o in mine]
    out = {
        "power_w": round(power, 1),
        "on_w": round(on_w, 1),
        "off_w": round(off_w, 1),
        "tol_w": round(tol_w, 1),
        "min_s": round(cfg.shorter * min(durations)),
        "max_s": round(cfg.longer * max(durations)),
        "runs": len(mine),
        "seen": len(seen),
        "both": sum(1 for o in mine if o.get("on_w") is not None and o.get("off_w") is not None),
    }
    reactive = _numbers(mine, "on_var") + _numbers(mine, "off_var")
    if len(reactive) >= cfg.min_reactive:
        out["reactive_var"] = round(statistics.median(reactive), 1)
    stops = _stops(mine, off_w, tol_w, cfg)
    if stops:
        out["stops"] = stops
    return out


def _stop_edges(o: Mapping, cfg: TaughtConfig) -> list[tuple[float, float | None]]:
    """The edges the search would have at the stop of an observation:
    each step of its ``stop``, and each two neighbours within
    ``stop_merge_s`` (:func:`.small.edges_of`), as ``(size, reactive power
    or None)``; not those under ``edge_share`` of what the plug lost there
    (the house loses what the plug loses, and what stops with it)."""
    try:
        steps = sorted(
            (float(at), float(w), None if q is None else float(q)) for at, w, q in o.get("stop") or ()
        )
        least = (1.0 - cfg.edge_share) * float(o.get("stop_plug_w") or o["plug_w"])
    except (KeyError, TypeError, ValueError):
        return []
    out = [(w, q) for _, w, q in steps]
    for (at, w, q), (at2, w2, q2) in zip(steps, steps[1:], strict=False):
        if at2 - at <= cfg.stop_merge_s:
            out.append((w + w2, None if q is None or q2 is None else q + q2))
    return [(w, q) for w, q in out if w >= least]


def _stops(observations: Sequence[Mapping], off_w: float, tol_w: float, cfg: TaughtConfig) -> list[dict]:
    """The stops of the appliance that are not its usual off-edge (#120):
    with other loads (the same remote control, a power strip), or the last
    stage of a stop in stages. The edges at the stops observed
    (:func:`_stop_edges`) that the usual off-edge does not take are grouped
    by size, and a group ``min_stop`` runs showed is a stop of its own:
    ``{w, tol_w, seen}`` and its ``reactive_var`` (that of everything that
    stops there together) when ``min_reactive`` of them were measured."""
    found = sorted(
        (w, q, k)
        for k, o in enumerate(observations)
        for w, q in _stop_edges(o, cfg)
        if abs(w - off_w) > tol_w
    )
    groups: list[list[tuple[float, float | None, int]]] = []
    for item in found:
        first = groups[-1][0][0] if groups else None
        if first is not None and item[0] - first <= 2 * max(cfg.tol_w, cfg.tol * first):
            groups[-1].append(item)
        else:
            groups.append([item])
    out = []
    for g in groups:
        runs = {k for _, _, k in g}
        if len(runs) < cfg.min_stop:
            continue
        sizes = [w for w, _, _ in g]
        w = statistics.median(sizes)
        spread = ROBUST_SIGMA * statistics.median(abs(v - w) for v in sizes) if len(sizes) >= 3 else 0.0
        stop = {
            "w": round(w, 1),
            "tol_w": round(min(max(cfg.tol_w, cfg.tol * w, cfg.spread_k * spread), cfg.max_tol * w), 1),
            "seen": len(runs),
        }
        measured = [q for _, q, _ in g if q is not None]
        if len(measured) >= cfg.min_reactive:
            stop["reactive_var"] = round(statistics.median(measured), 1)
        out.append(stop)
    return out


# ---------------------------------------------------------------------------
# the targeted search
# ---------------------------------------------------------------------------
def _fit(
    edge: sm.Edge,
    ref_w: float,
    tol_w: float,
    var: float | None,
    rcfg: rx.ReactiveConfig,
    sunny: Sunny | None = None,
) -> bool | None:
    """None: the edge is not the template's; True: it is, and its reactive
    power says so (confirmed); False: it is by its size, nothing more is
    known."""
    if edge.used or abs(edge.size - ref_w) > tol_w:
        return None
    q = load_var(edge.steps, sunny)
    if q is None or var is None:
        return False
    return True if rx.agree(q[0], var, q[1], 0.0, rcfg) else None


def _fit_off(
    edge: sm.Edge, t: Template, rcfg: rx.ReactiveConfig, sunny: Sunny | None = None
) -> tuple[bool, bool] | None:
    """:func:`_fit` for an off-edge: the template's usual one, else one of
    its other stops (#120), each with its own size, tolerance and reactive
    power. ``(confirmed, other)``; None when it is none of them. When the
    template has a reactive power, another stop must be confirmed by its
    own: its size alone is never enough."""
    c = _fit(edge, t.off_w, t.tol_w, t.reactive_var, rcfg, sunny)
    if c is not None:
        return c, False
    fits = [c for w, tol, var in t.stops if (c := _fit(edge, w, tol, var, rcfg, sunny)) is not None]
    if t.reactive_var is not None:
        # more accepted stops is more wrong pairs: with a reactive power, another stop is
        # the appliance's on its own reactive power only (that of all that stops there)
        fits = [c for c in fits if c]
    return (any(fits), True) if fits else None


def pair_fit(
    level: sm.Level,
    start: float,
    end: float,
    power_w: float,
    cfg: sm.SmallConfig,
    span: tuple[float, float] | None = None,
    both: bool = False,
    tail_w: float | None = None,
) -> bool:
    """:func:`.small.pair_ok` for two edges one of which is confirmed: the
    level must show the use at one of its ends at least (raised above the
    floor outside), and stay raised above that floor in between. ``both``
    edges confirmed: what the level does in between is not asked (another
    load of that power that was on before the use and stops during it
    brings the level down to where it was before the on-edge: on the level
    alone the use would end there, and the confirmed off-edge says it does
    not). ``tail_w``: what the house loses at the off-edge when that is less
    than the power (the last stage of a stop in stages, #120): the level is
    raised by that much only before it."""
    g = cfg.guard_s
    first, last = span or (start, end)
    if level.crosses(first, last):
        return False
    inside = level.known(start + g, end - g)
    total = level.buckets(start + g, end - g)
    if total <= 0 or len(inside) < max(cfg.min_ref, cfg.min_cover * total):
        return False
    part = min(cfg.ref_s, (end - start) / 2)
    before = level.floor(first - g - cfg.ref_s, first - g, cfg.floor_q, cfg.min_ref)
    after = level.floor(last + g, last + g + cfg.ref_s, cfg.floor_q, cfg.min_ref)
    head = level.floor(start + g, start + g + part, cfg.floor_q, cfg.min_ref)
    tail = level.floor(end - g - part, end - g, cfg.floor_q, cfg.min_ref)
    need = cfg.raised * power_w
    least = need if tail_w is None else cfg.raised * min(power_w, tail_w)
    shown = []  # the outer floors of the ends where the level shows the use
    if before is not None and head is not None and head - before >= need:
        shown.append(before)
    if after is not None and tail is not None and tail - after >= least:
        shown.append(after)
    if not shown:
        return False
    if both:
        return True
    return sm._stays_up(level, start + g, end - g, max(shown) + least, cfg.hold)


def _reckoned(level: sm.Level, ts: float, power_w: float, forward: bool, cfg: sm.SmallConfig) -> float | None:
    """The floor on the other side of a confirmed edge: the lower of what
    the level shows there and of the level on the use's side minus the
    power (another load that switches within a minute of the edge moves
    the first, not the second)."""
    g, part = cfg.guard_s, min(cfg.ref_s, cfg.min_s)
    if forward:
        outside = level.floor(ts - g - cfg.ref_s, ts - g, cfg.floor_q, cfg.min_ref)
        inside = level.floor(ts + g, ts + g + part, cfg.floor_q, cfg.min_ref)
    else:
        outside = level.floor(ts + g, ts + g + cfg.ref_s, cfg.floor_q, cfg.min_ref)
        inside = level.floor(ts - g - part, ts - g, cfg.floor_q, cfg.min_ref)
    if inside is None:
        return outside
    return inside - power_w if outside is None else min(outside, inside - power_w)


def _find_one(
    edges: Sequence[sm.Edge],
    level: sm.Level,
    t: Template,
    taken: Sequence[Activation],
    scfg: sm.SmallConfig,
    rcfg: rx.ReactiveConfig,
    sunny: Sunny | None = None,
) -> list[Activation]:
    cfg = dataclasses.replace(scfg, min_s=t.min_s, max_s=t.max_s)
    ups = [
        (e, c)
        for e in edges
        if e.delta > 0 and (c := _fit(e, t.on_w, t.tol_w, t.reactive_var, rcfg, sunny)) is not None
    ]
    downs = [(e, *c) for e in edges if e.delta < 0 and (c := _fit_off(e, t, rcfg, sunny)) is not None]
    downs.sort(key=lambda x: x[0].first)
    down_ts = [e.first for e, _, _ in downs]
    found = []
    for u, cu in ups:
        i = bisect.bisect_left(down_ts, u.last + cfg.min_s)
        j = bisect.bisect_right(down_ts, u.last + cfg.max_s)
        for d, cd, other in downs[i:j]:
            span = (u.first, d.last)
            if cu or cd:
                tail_w = d.size if other else None
                ok = pair_fit(level, u.last, d.first, t.power_w, cfg, span, bool(cu and cd), tail_w)
            else:
                ok = sm.pair_ok(level, u.last, d.first, t.power_w, cfg, span)
            if ok:
                merged = len(u.steps) + len(d.steps) > 2 and not other
                found.append(
                    (not (cu and cd), not (cu or cd), other, merged, d.first - u.last, len(found), u, d)
                )
    out: list[Activation] = []
    # the pairs the reactive power says the most about first, the usual stop before another
    # one, then as the blind search
    for _, _, other, *_, u, d in sorted(found, key=lambda f: f[:6]):
        if u.used or d.used:
            continue
        if other:  # what stopped there is more than the appliance: its power is its on-edge's
            use = _use(u.first, d.last, u.size, u, d, (sm.DETECTED, sm.DETECTED))
        else:
            use = sm._use(u.first, d.last, (u.size + d.size) / 2, u, d, (sm.DETECTED, sm.DETECTED))
        if any(sm._same(use, other_use, cfg) for other_use in [*taken, *out]):
            continue
        u.take()
        d.take()
        out.append(use)
    singles = []
    for e, confirmed, other in [*((e, c, False) for e, c in ups), *downs]:
        if e.used or (t.reactive_var is not None and not confirmed):
            continue
        up = e.delta > 0
        ts = e.last if up else e.first
        near = _reckoned(level, ts, t.power_w, up, cfg) if confirmed else None
        stop = sm.find_stop(level, ts, t.power_w, up, cfg, near=near)
        if stop is None:
            continue
        if up:
            singles.append((sm._use(e.first, stop[0], e.size, e, None, (sm.DETECTED, stop[1])), e))
        elif other:
            singles.append((_use(stop[0], e.last, t.power_w, None, e, (stop[1], sm.DETECTED)), e))
        else:
            singles.append((sm._use(stop[0], e.last, e.size, None, e, (stop[1], sm.DETECTED)), e))
    for a, e in sorted(singles, key=lambda f: (len(f[1].steps), -f[0].duration_s)):
        if e.used or any(sm._same(a, b, cfg) for b in [*taken, *out]):
            continue
        e.take()
        out.append(a)
    for a in out:
        a.taught = t.id
    return out


def _use(start: float, end: float, power_w: float, on: sm.Edge | None, off: sm.Edge, ends) -> Activation:
    """:func:`.small._use` for a use that stops with other loads (#120):
    the off-edge is its own, its size and its reactive power are not the
    appliance's."""
    use = sm._use(start, end, power_w, on, off, ends)
    use.sizes = (on.size, on.size) if on else (round(power_w, 1), round(power_w, 1))
    use.reactive = rx.of_use(on.steps, ()) if on else None
    return use


def find(
    edges: Sequence[sm.Edge],
    level: sm.Level,
    templates: Sequence[Template],
    scfg: sm.SmallConfig = sm.SMALL,
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
    sunny: Sunny | None = None,
) -> list[Activation]:
    """The uses of the taught appliances among ``edges`` (those of the free
    low steps, :func:`.small.edges_of`) on ``level``, by start; each one
    has ``taught``, the id of its template. Their steps are ``used``. The
    template that knows a reactive power first, then the largest.
    ``sunny``: the reactive steps read in the solar hours for these edges
    only (:func:`load_var`, #119)."""
    out: list[Activation] = []
    for t in sorted(templates, key=lambda t: (t.reactive_var is None, -t.power_w, t.id)):
        out += _find_one(edges, level, t, out, scfg, rcfg, sunny)
    out.sort(key=lambda a: a.start)
    return out


def release(uses: Iterable[Activation]) -> None:
    """Give back the steps of ``uses``: a search that was only a rehearsal
    (while the plug still teaches) leaves the analysis as it found it."""
    for a in uses:
        for s in a.steps:
            s.used = False
