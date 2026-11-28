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
(``shorter``, ``longer``).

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
            )
        except (KeyError, TypeError, ValueError):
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


def watched_run(run, points: Sequence[tuple[float, float | None]] = ()) -> dict:
    """A run of the plug as :func:`observe` reads it: ``{start, end,
    power_w}`` and, from the plug's readings (``points``, sorted), when it
    was last read before each of its edges (``start_from``, ``end_from``)
    and what its power changed by there (``on_plug_w``, ``off_plug_w``)."""
    out = {"start": run.start, "end": run.end, "power_w": run.power_w}
    known = [(t, v) for t, v in points if v is not None]
    times = [t for t, _ in known]
    for name, ts, size in (("start", run.start, "on_plug_w"), ("end", run.end, "off_plug_w")):
        i = bisect.bisect_left(times, ts - 1.0)  # the reading that shows the edge (a stored run is rounded)
        if 0 < i < len(known):
            out[f"{name}_from"] = known[i - 1][0]
            out[size] = abs(known[i][1] - known[i - 1][1])
    return out


def observe(
    runs: Iterable[Mapping],
    steps: Iterable[Step],
    level: sm.Level,
    cfg: TaughtConfig = TAUGHT,
    scfg: sm.SmallConfig = sm.SMALL,
) -> list[dict]:
    """One observation per run of the plug (:func:`watched_run`):
    ``{start, end, plug_w}`` with, when the curve has them, ``on_w`` /
    ``off_w`` (the sizes of its edges), ``on_var`` / ``off_var`` (the
    reactive power of the load from each, when measured), ``rise_w`` /
    ``fall_w`` (the level raised at the start, come down at the end).
    ``steps``: every step of the analysis nothing measured explains."""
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
        for name, edge in (("on", on), ("off", off)):
            if edge is None:
                continue
            obs[f"{name}_w"] = round(edge.size, 1)
            q = rx.of_steps(edge.steps)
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
    return out


# ---------------------------------------------------------------------------
# the targeted search
# ---------------------------------------------------------------------------
def _fit(edge: sm.Edge, ref_w: float, t: Template, rcfg: rx.ReactiveConfig) -> bool | None:
    """None: the edge is not the template's; True: it is, and its reactive
    power says so (confirmed); False: it is by its size, nothing more is
    known."""
    if edge.used or abs(edge.size - ref_w) > t.tol_w:
        return None
    q = rx.of_steps(edge.steps)
    if q is None or t.reactive_var is None:
        return False
    return True if rx.agree(q[0], t.reactive_var, q[1], 0.0, rcfg) else None


def pair_fit(
    level: sm.Level,
    start: float,
    end: float,
    power_w: float,
    cfg: sm.SmallConfig,
    span: tuple[float, float] | None = None,
    both: bool = False,
) -> bool:
    """:func:`.small.pair_ok` for two edges one of which is confirmed: the
    level must show the use at one of its ends at least (raised above the
    floor outside), and stay raised above that floor in between. ``both``
    edges confirmed: what the level does in between is not asked (another
    load of that power that was on before the use and stops during it
    brings the level down to where it was before the on-edge: on the level
    alone the use would end there, and the confirmed off-edge says it does
    not)."""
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
    shown = []  # the outer floors of the ends where the level shows the use
    if before is not None and head is not None and head - before >= need:
        shown.append(before)
    if after is not None and tail is not None and tail - after >= need:
        shown.append(after)
    if not shown:
        return False
    if both:
        return True
    return sm._stays_up(level, start + g, end - g, max(shown) + need, cfg.hold)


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
) -> list[Activation]:
    cfg = dataclasses.replace(scfg, min_s=t.min_s, max_s=t.max_s)
    ups = [(e, c) for e in edges if e.delta > 0 and (c := _fit(e, t.on_w, t, rcfg)) is not None]
    downs = [(e, c) for e in edges if e.delta < 0 and (c := _fit(e, t.off_w, t, rcfg)) is not None]
    downs.sort(key=lambda x: x[0].first)
    down_ts = [e.first for e, _ in downs]
    found = []
    for u, cu in ups:
        i = bisect.bisect_left(down_ts, u.last + cfg.min_s)
        j = bisect.bisect_right(down_ts, u.last + cfg.max_s)
        for d, cd in downs[i:j]:
            span = (u.first, d.last)
            if cu or cd:
                ok = pair_fit(level, u.last, d.first, t.power_w, cfg, span, bool(cu and cd))
            else:
                ok = sm.pair_ok(level, u.last, d.first, t.power_w, cfg, span)
            if ok:
                merged = len(u.steps) + len(d.steps) > 2
                found.append((not (cu and cd), not (cu or cd), merged, d.first - u.last, len(found), u, d))
    out: list[Activation] = []
    # the pairs the reactive power says the most about first, then as the blind search
    for *_, u, d in sorted(found, key=lambda f: f[:5]):
        if u.used or d.used:
            continue
        use = sm._use(u.first, d.last, (u.size + d.size) / 2, u, d, (sm.DETECTED, sm.DETECTED))
        if any(sm._same(use, other, cfg) for other in [*taken, *out]):
            continue
        u.take()
        d.take()
        out.append(use)
    singles = []
    for e, confirmed in [*ups, *downs]:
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


def find(
    edges: Sequence[sm.Edge],
    level: sm.Level,
    templates: Sequence[Template],
    scfg: sm.SmallConfig = sm.SMALL,
    rcfg: rx.ReactiveConfig = rx.REACTIVE,
) -> list[Activation]:
    """The uses of the taught appliances among ``edges`` (those of the free
    low steps, :func:`.small.edges_of`) on ``level``, by start; each one
    has ``taught``, the id of its template. Their steps are ``used``. The
    template that knows a reactive power first, then the largest."""
    out: list[Activation] = []
    for t in sorted(templates, key=lambda t: (t.reactive_var is None, -t.power_w, t.id)):
        out += _find_one(edges, level, t, out, scfg, rcfg)
    out.sort(key=lambda a: a.start)
    return out


def release(uses: Iterable[Activation]) -> None:
    """Give back the steps of ``uses``: a search that was only a rehearsal
    (while the plug still teaches) leaves the analysis as it found it."""
    for a in uses:
        for s in a.steps:
            s.used = False
