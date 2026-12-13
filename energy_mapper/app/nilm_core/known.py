"""Known switched loads: appliances driven by an HA entity without a power sensor.

Example: an electric water heater on a relay (``switch.water_heater``). The
entity state tells *when* it may run; the steps in the house load tell *if*
it actually drew power (a hot tank's thermostat may be open) and *how much*.

Two ways to measure it (#79):

- ``step`` (relays and every entity but a ``sensor``): the power is the step
  of the house load at the entity's transitions, as before.
- ``run`` (an operation-state ``sensor``, e.g. an ``enum`` with ``run`` /
  ``stop``): a connected appliance's state bounds its whole cycle, but the
  appliance may start with a gradual ramp (no step) or run phases of very
  different powers (a dishwasher heats for 20 minutes of a 3-hour cycle). Each
  run is measured from the residual load itself: what it draws above the
  baseline around the run (:func:`baseline_w`), minute by minute. A run that
  draws less than ``min_w`` on average did not use power (a delayed start).
  The load is *transparent* to the detection: it marks no step and claims no
  power from the multi-phase candidates, so the curve can still learn the
  appliance's own signature; in the breakdown it takes the room first.

A third, ``variable`` (#16): a load whose power varies while it runs (an EV
charger, an inverter heat pump), declared so on its switched-load entry. It is
measured over its runs as a ``run`` load (runs up to ``variable_max_run_s``:
an overnight charge), but it **claims its steps**: every step inside one of
its runs is its own (``explained_by``), so its modulation is never paired into
uses of nothing real, and its power is taken out before the multi-phase
candidates and the variable blocks.

Counted once (#130). A ``run`` load is transparent, so the uses the curve
shows during its runs are found too: its own heatings, and whatever else was
used meanwhile. Once the day's uses are known the runs are **settled**
(:func:`settle_runs`):

- a use inside a run (:func:`inside`; one that starts before the run or ends
  after it is never half-claimed) is the load's **own** when it agrees with
  what the load is known to draw, its :class:`Envelope` (the heatings of its
  learned cycle, its level, the signatures of its appliance). Without an
  envelope (nothing learned yet, or an appliance that never learns one),
  the run itself tells (#166, :func:`like_run`): a use is its own when the
  uses of its power make up a good share of what the run drew (its
  heatings), or when it draws no more than the level the run holds besides
  the uses; a use of a distinct power that weighs little in the run is
  another appliance's. An
  own use is no longer a use of its own (no activation, no signature): its
  energy is in the load;
- every other use is **another appliance's**: the run is measured again on
  the load without them, its baseline too (what runs just before or after
  the run no longer raises it);
- runs of two such loads that overlap: the one that started last is measured
  first (its baseline holds the other) and taken out of the load the other
  is measured on, so neither holds the other's power.
"""

from __future__ import annotations

import bisect
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from . import cycles as mp
from .steps import Step

UNAVAILABLE = {"unavailable", "unknown", ""}
# the opposite polarity is kept (``auto_polarity``, #214) only when at least
# this many of the switch's changes are confirmed by the load ...
FLIP_MIN_MATCHED = 2
# ... and they are at least this share of all its changes of the day
FLIP_MIN_SHARE = 0.5
STEP, RUN, VARIABLE = "step", "run", "variable"
PROFILED = (RUN, VARIABLE)  # the modes measured from the residual load over their runs
Segment = tuple[float, float, float]  # [t0, t1) at a constant power (W)


@dataclass
class RunMeasureConfig:
    """Measurement of an operation-state load from its runs (``run`` mode)."""

    before_s: float = 1200.0  # baseline window before the start
    after_skip_s: float = 120.0  # a ramp down after the end is not baseline
    after_s: float = 1200.0  # baseline window after the end (and the skip)
    trim: float = 0.2  # the highest share of the baseline readings left out
    min_run_s: float = 60.0
    max_run_s: float = 8 * 3600.0  # longer runs are not measured (too much else runs)
    variable_max_run_s: float = 12 * 3600.0  # ... for a variable load (an overnight charge)
    variable_margin_s: float = 60.0  # the steps this close to one of its runs are its own
    min_w: float = 50.0  # a run drawing less on average used no power
    max_gap_s: float = 600.0  # a shorter pause (another state) stays inside the run
    # a use starting or ending this far out of a run is still inside it (#130):
    # the state is reported a little late, the load ramps down after it
    inside_margin_s: float = 120.0
    # the two sides of the baseline disagree by more than this: the lower one
    # (something ran next to the appliance on the other side)
    split_w: float = 150.0
    # a load nothing is known of yet (#166): a use inside one of its runs is
    # its own when it draws at most the level the run holds besides the uses
    # (``level_tol`` allowed), or when the uses of its power (within
    # ``alike_tol``) hold at least ``own_share`` of the energy of the run
    level_tol: float = 0.25
    alike_tol: float = 0.15
    own_share: float = 0.25


@dataclass
class Envelope:
    """What an operation-state load is known to draw (#130): the uses that
    agree with it inside its runs are its own (:func:`settle_runs`)."""

    # its learned cycle (a multi-phase appliance): the heating phases count
    phases: list[mp.Phase] = field(default_factory=list)
    # the levels it runs at (a steady or cycling appliance, a linked signature)
    levels: tuple[float, ...] = ()
    # the registry signatures that are this appliance: a recognised cycle of
    # one of them inside a run is the run itself
    signatures: tuple[str, ...] = ()
    power_tol: float = 0.15  # a use of one of its powers, within this
    # a steady use that starts within ``heat_tol_s`` of where its cycle heats
    # and lasts between these fractions of that heating is that heating
    heat_tol_s: float = 300.0
    heat_duration: tuple[float, float] = (0.5, 2.0)
    # its heatings inside one run last at most this times those of its cycle
    # (an oven of the same power used meanwhile is not a third heating)
    heat_ratio: float = 2.0
    match_distance: float = 0.6  # a recognised cycle this close to its own is the run

    @property
    def heats(self) -> list[mp.Phase]:
        return [p for p in self.phases if p.kind == mp.HEAT]

    @classmethod
    def from_dict(cls, d) -> Envelope | None:
        """From ``{"phases"?, "levels"?, "signatures"?}`` (None when it says
        nothing usable)."""
        try:
            phases = [mp.Phase.from_dict(p) for p in d.get("phases") or []]
            levels = tuple(float(x) for x in d.get("levels") or [] if float(x) > 0)
            signatures = tuple(str(x) for x in d.get("signatures") or [])
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
        if not (phases or levels or signatures):
            return None
        return cls(phases=phases, levels=levels, signatures=signatures)

    def to_dict(self) -> dict:
        return {
            "phases": [p.to_dict() for p in self.phases],
            "levels": [round(x) for x in self.levels],
            "signatures": list(self.signatures),
        }


@dataclass
class SwitchedLoadConfig:
    entity_id: str
    name: str
    on_states: tuple[str, ...] = ("on",)
    # power used when no step could be measured (0 = learn only)
    power_w: float = 0.0
    # also try the opposite states and keep the one the load agrees with
    # (pilot-wire radiators heat when their relay is OFF); step mode only
    auto_polarity: bool = True
    # ``step`` | ``run``; None: ``run`` for a ``sensor`` (an operation state),
    # ``step`` for everything else (relays)
    mode: str | None = None
    # a load whose power varies while it runs (#16): measured over its runs
    # and claiming the steps inside them (``variable``, whatever ``mode``)
    variable: bool = False
    # run mode: what the appliance is known to draw (#130); None: not known yet
    envelope: Envelope | None = None

    @property
    def measure(self) -> str:
        if self.variable:
            return VARIABLE
        if self.mode in (STEP, RUN):
            return self.mode
        return RUN if self.entity_id.startswith("sensor.") else STEP


@dataclass
class KnownLoad:
    name: str
    entity_id: str
    power_w: float  # measured (median of matched steps) or configured
    intervals: list[tuple[float, float]] = field(default_factory=list)
    transitions: int = 0  # entity on/off changes seen (the state the history starts in is none)
    matched: int = 0  # changes that had a matching step in the load
    on_states: tuple[str, ...] = ("on",)  # states in which it consumes
    inverted: bool = False  # True when found opposite to the configuration
    mode: str = STEP
    # run and variable modes: what each run drew above its baseline, piecewise constant
    profile: list[Segment] = field(default_factory=list)

    @property
    def claims(self) -> bool:
        """Its power is taken out before the multi-phase candidates (step
        and variable modes); a run-mode load is transparent to the detection."""
        return self.mode != RUN

    def active_at(self, ts: float) -> bool:
        return any(a <= ts < b for a, b in self.intervals)

    def overlap(self, start: float, end: float) -> float:
        return sum(max(0.0, min(b, end) - max(a, start)) for a, b in self.intervals)

    def energy_ws(self, start: float, end: float) -> float:
        """Energy (W.s) attributed to the load within ``[start, end)``."""
        if self.mode not in PROFILED:
            return self.power_w * self.overlap(start, end)
        return sum(w * max(0.0, min(b, end) - max(a, start)) for a, b, w in self.profile)

    def power_at(self, ts: float) -> float:
        """Power attributed to the load at ``ts`` (0 when off)."""
        if self.mode not in PROFILED:
            return self.power_w if self.active_at(ts) else 0.0
        i = bisect.bisect_right([a for a, _, _ in self.profile], ts) - 1
        if i >= 0 and self.profile[i][0] <= ts < self.profile[i][1]:
            return self.profile[i][2]
        return 0.0


def state_intervals(
    states: Iterable[tuple[float, str]], on_states: Sequence[str], until: float
) -> list[tuple[float, float]]:
    """Periods during which the entity was in one of ``on_states``.

    Unavailable states are skipped: they do not end an on-period (relays
    keep their state when the network drops).
    """
    out: list[tuple[float, float]] = []
    cur: float | None = None
    for ts, s in sorted(states, key=lambda x: x[0]):
        if s in UNAVAILABLE:
            continue
        on = s in on_states
        if on and cur is None:
            cur = ts
        elif not on and cur is not None:
            out.append((cur, ts))
            cur = None
    if cur is not None:
        out.append((cur, until))
    return out


def _near(steps: list[Step], step_ts: list[float], t: float, window: float) -> list[Step]:
    i = bisect.bisect_left(step_ts, t - window)
    j = bisect.bisect_right(step_ts, t + window)
    return steps[i:j]


def resolve_switched_load(
    cfg: SwitchedLoadConfig,
    states: Iterable[tuple[float, str]],
    steps: list[Step],
    until: float,
    threshold: float,
    window_s: float = 30.0,
    points: Sequence[tuple[float, float]] | None = None,
    run_config: RunMeasureConfig | None = None,
    since: float | None = None,
) -> KnownLoad:
    """Learn the load's power from the steps at its transitions and keep the
    on-periods during which it actually drew power. Matched steps are marked
    as explained so they are not analysed again.

    With ``auto_polarity``, the opposite states are tried too; they win only
    on real evidence (:func:`_either_polarity`). ``since``: where the
    history starts. The state it starts in is not a change of the switch
    (:func:`_initial`): a switch that never changes in the day learns no
    power and has no on-period (#214).

    An operation-state load (``cfg.measure == "run"``) is measured from the
    residual ``points`` over each run instead (:func:`resolve_state_load`)."""
    states = sorted(states, key=lambda x: x[0])
    if cfg.measure == RUN and points is not None:
        return resolve_state_load(cfg, states, points, until, run_config)
    if cfg.measure == VARIABLE and points is not None:
        load = resolve_state_load(cfg, states, points, until, run_config, variable=True)
        mark_inside(load, steps, (run_config or RunMeasureConfig()).variable_margin_s)
        return load
    load, marked = _either_polarity(cfg, states, steps, until, threshold, window_s, since)
    for s in marked:
        s.explained_by = cfg.name
    return load


def _initial(states: Sequence[tuple[float, str]], since: float | None) -> float | None:
    """The time of the state the history starts in (None when it starts with
    a change of the switch, or when ``since``, where the history starts, is
    not known). ``states`` sorted.

    Home Assistant gives the state at the start of the window first: it is
    where the switch already was, not a change (#214). So is the first state
    known after an unavailability the history starts in: what the switch was
    before is not known. A step of the house next to it says nothing of the
    load."""
    if since is None:
        return None
    for i, (ts, s) in enumerate(states):
        if s not in UNAVAILABLE:
            return ts if ts <= since or i > 0 else None
    return None


def _either_polarity(cfg, states, steps, until, threshold, window_s, since=None):
    """:func:`_resolve` with the configured states, or with the opposite
    ones (``auto_polarity``) when more transitions agree with the load.

    Turning a load over needs real evidence (#214): at least
    ``FLIP_MIN_MATCHED`` changes of the switch confirmed by the load, and at
    least ``FLIP_MIN_SHARE`` of all its changes of the day. One step that
    happens to fall next to a change is no evidence: the load would be held
    on for as long as the switch stays in its usual state."""
    load, marked = _resolve(cfg, cfg.on_states, states, steps, until, threshold, window_s, since=since)
    if cfg.auto_polarity:
        seen = {s for _, s in states if s not in UNAVAILABLE}
        opposite = tuple(sorted(seen - set(cfg.on_states)))
        if opposite:
            alt, alt_marked = _resolve(cfg, opposite, states, steps, until, threshold, window_s, since=since)
            if (
                alt.matched > load.matched
                and alt.matched >= FLIP_MIN_MATCHED
                and alt.matched >= FLIP_MIN_SHARE * alt.transitions
            ):
                alt.inverted = True
                load, marked = alt, alt_marked
    return load, marked


def explain_low_steps(
    cfg: SwitchedLoadConfig,
    states: Iterable[tuple[float, str]],
    low: list[Step],
    until: float,
    load: KnownLoad | None,
    tol_w: float,
    window_s: float = 30.0,
    since: float | None = None,
) -> list[Step]:
    """The low steps of the adaptive threshold (#88) that a switched load's
    transitions make (#99), marked ``explained_by`` it and returned.

    ``low``: the low steps, in time order; ``load``: what
    :func:`resolve_switched_load` made of the steps of the fixed thresholds.
    The rule is the one of those steps (:func:`_resolve`): the largest free
    step of the right sign within ``window_s`` of each transition, kept when
    its size agrees with the load's power within 20 % or ``tol_w``.

    - A load the fixed thresholds measured (a power just above the step
      threshold: some of its steps fall under it) keeps its power and its
      polarity: only the low steps of that size are its own.
    - A load they never saw (a 100 W pump on a relay) has its power taken
      from the low steps themselves, the median of those at its transitions,
      in the polarity more of them agree with.

    The load itself is left as it is: its power, its on-periods and its
    energy are still those of the steps of the fixed thresholds. A
    run-mode load marks no step (it is transparent to the detection); a
    variable one (#16) marks every low step inside its runs. ``since``:
    where the history starts (:func:`_initial`)."""
    if cfg.measure == RUN:
        return []
    if cfg.measure == VARIABLE:
        return mark_inside(load, low, window_s * 2) if load is not None else []
    states = sorted(states, key=lambda x: x[0])
    threshold = 2 * tol_w  # the tolerance of _resolve is half the threshold it is given
    if load is not None and load.matched and load.power_w > 0:
        _, marked = _resolve(
            cfg, load.on_states, states, low, until, threshold, window_s, load.power_w, since
        )
    else:
        _, marked = _either_polarity(cfg, states, low, until, threshold, window_s, since)
    for s in marked:
        s.explained_by = cfg.name
    return marked


def _resolve(cfg, on_states, states, steps, until, threshold, window_s, power_w=None, since=None):
    """``power_w``: the load's power when it is already known (else the
    median of the candidate steps, or the configured power).

    The state the history starts in (:func:`_initial`, with ``since``) is
    not a change of the switch (#214): an on-period that begins there has no
    start to look a step at, and is kept only when it ends with one."""
    periods = state_intervals(states, on_states, until)
    first = _initial(states, since)
    step_ts = [s.ts for s in steps]
    free = lambda s: not s.explained_by  # noqa: E731 - steps of other known loads are taken

    # 1. candidate powers: the largest same-sign step near each transition
    ups: list[tuple[Step, float]] = []
    downs: list[tuple[Step, float]] = []
    for a, b in periods:
        near_a = (
            [s for s in _near(steps, step_ts, a, window_s) if s.delta > 0 and free(s)] if a != first else []
        )
        if near_a:
            ups.append((max(near_a, key=lambda s: s.delta), a))
        if b < until:
            near_b = [s for s in _near(steps, step_ts, b, window_s) if s.delta < 0 and free(s)]
            if near_b:
                downs.append((min(near_b, key=lambda s: s.delta), b))
    sizes = [s.delta for s, _ in ups] + [-s.delta for s, _ in downs]
    power = power_w if power_w is not None else statistics.median(sizes) if sizes else cfg.power_w

    load = KnownLoad(cfg.name, cfg.entity_id, round(power, 1), on_states=tuple(on_states))
    load.transitions = sum(1 for a, _ in periods if a != first) + sum(1 for _, b in periods if b < until)
    if power <= 0:
        return load, []

    # 2. keep steps whose size is consistent with the learned power
    tol = max(0.2 * power, threshold * 0.5)
    good_up = {id(s) for s, _ in ups if abs(s.delta - power) <= tol}
    good_down = {id(s) for s, _ in downs if abs(-s.delta - power) <= tol}
    marked = [s for s, _ in ups + downs if id(s) in good_up or id(s) in good_down]
    load.matched = len(marked)

    # 3. an on-period counts if it started or ended with a consistent step
    up_at = {a for s, a in ups if id(s) in good_up}
    down_at = {b for s, b in downs if id(s) in good_down}
    for a, b in periods:
        if a in up_at or b in down_at:
            load.intervals.append((a, b))
    return load, marked


# ---------------------------------------------------------------------------
# run mode: an operation state bounds each run, the curve measures it
# ---------------------------------------------------------------------------
def _window(points: Sequence[tuple[float, float]], times: list[float], a: float, b: float) -> list[float]:
    i = bisect.bisect_left(times, a)
    j = bisect.bisect_left(times, b)
    return [v for _, v in points[i:j]]


def _trimmed_mean(values: Sequence[float], top: float) -> float | None:
    """The mean without the highest ``top`` share of the values (a kettle
    next to the run); a fridge cycling stays in, as it does during the run."""
    if not values:
        return None
    v = sorted(values)
    keep = v[: max(1, len(v) - int(top * len(v)))]
    return sum(keep) / len(keep)


def baseline_w(
    points: Sequence[tuple[float, float]],
    start: float,
    end: float,
    config: RunMeasureConfig | None = None,
    times: list[float] | None = None,
) -> float | None:
    """The load around a run, without it: the mean of the residual load in
    ``before_s`` before ``start`` and in ``after_s`` after ``end`` (once
    ``after_skip_s`` has passed: a ramp down), without its highest
    ``trim`` share (another appliance's short use). When the two sides
    disagree by more than ``split_w``, the lower one (something else ran on
    the other side); one side alone when the other has no reading.
    ``points`` sorted."""
    cfg = config or RunMeasureConfig()
    times = times if times is not None else [t for t, _ in points]
    before = _window(points, times, start - cfg.before_s, start)
    after = _window(points, times, end + cfg.after_skip_s, end + cfg.after_skip_s + cfg.after_s)
    b, a = _trimmed_mean(before, cfg.trim), _trimmed_mean(after, cfg.trim)
    if b is None or a is None:
        return b if a is None else a
    if abs(b - a) > cfg.split_w:
        return min(b, a)
    return _trimmed_mean(before + after, cfg.trim)


def excess(
    points: Sequence[tuple[float, float]],
    start: float,
    end: float,
    base: float,
    times: list[float] | None = None,
) -> list[Segment]:
    """What the load draws above ``base`` within ``[start, end)``, piecewise
    constant (each reading holds until the next one)."""
    times = times if times is not None else [t for t, _ in points]
    i = max(bisect.bisect_right(times, start) - 1, 0)
    out: list[Segment] = []
    for k in range(i, len(points)):
        t, v = points[k]
        if t >= end:
            break
        t1 = points[k + 1][0] if k + 1 < len(points) else end
        a, b = max(t, start), min(t1, end)
        if b > a:
            out.append((a, b, max(v - base, 0.0)))
    return out


def measure_run(
    points: Sequence[tuple[float, float]],
    start: float,
    end: float,
    config: RunMeasureConfig | None = None,
    times: list[float] | None = None,
) -> tuple[float | None, list[Segment]]:
    """``(baseline, excess segments)`` of one run (``(None, [])`` without
    readings around it)."""
    times = times if times is not None else [t for t, _ in points]
    base = baseline_w(points, start, end, config, times)
    if base is None:
        return None, []
    return base, excess(points, start, end, base, times)


def mark_inside(load: KnownLoad, steps: Iterable[Step], margin_s: float) -> list[Step]:
    """The free steps within ``margin_s`` of one of the runs of a variable
    load (#16), marked ``explained_by`` it and returned: its modulation is
    its own, never a use of its own."""
    runs = sorted(load.intervals)
    starts = [a for a, _ in runs]
    marked = []
    for s in steps:
        if s.explained_by:
            continue
        i = bisect.bisect_right(starts, s.ts + margin_s) - 1
        if i >= 0 and s.ts <= runs[i][1] + margin_s:
            s.explained_by = load.name
            marked.append(s)
    return marked


def resolve_state_load(
    cfg: SwitchedLoadConfig,
    states: Sequence[tuple[float, str]],
    points: Sequence[tuple[float, float]],
    until: float,
    config: RunMeasureConfig | None = None,
    variable: bool = False,
) -> KnownLoad:
    """An operation-state load measured from its runs: each on-period
    (pauses shorter than ``max_gap_s`` inside it) of ``min_run_s`` to
    ``max_run_s`` is kept when it drew at least ``min_w``
    above its baseline on average, with its power minute by minute; the
    load's power is the median of the runs' mean powers. A ramping start or
    a cycle of several phases is measured as it is (no step needed)."""
    rc = config or RunMeasureConfig()
    points = sorted(points)
    times = [t for t, _ in points]
    periods: list[tuple[float, float]] = []
    for a, b in state_intervals(states, cfg.on_states, until):
        if periods and a - periods[-1][1] < rc.max_gap_s:
            periods[-1] = (periods[-1][0], b)  # a pause: still the same run
        else:
            periods.append((a, b))
    load = KnownLoad(
        cfg.name, cfg.entity_id, 0.0, on_states=tuple(cfg.on_states), mode=VARIABLE if variable else RUN
    )
    max_run_s = rc.variable_max_run_s if variable else rc.max_run_s
    load.transitions = len(periods) + sum(1 for _, b in periods if b < until)
    means = []
    for a, b in periods:
        if not rc.min_run_s <= b - a <= max_run_s:
            continue
        _, segs = measure_run(points, a, b, rc, times)
        if not segs:
            continue
        mean = sum(w * (y - x) for x, y, w in segs) / (b - a)
        if mean < rc.min_w:
            continue
        means.append(mean)
        load.intervals.append((a, b))
        load.profile.extend(segs)
        load.matched += 1 + (1 if b < until else 0)
    load.power_w = round(statistics.median(means), 1) if means else cfg.power_w
    return load


# ---------------------------------------------------------------------------
# counted once (#130): the uses found during the runs of a run-mode load
# ---------------------------------------------------------------------------
def inside(use, a: float, b: float, margin_s: float) -> bool:
    """Whether ``use`` lies within the run ``[a, b)``, ``margin_s`` allowed
    on each side. One that starts before the run or goes on after it is
    another appliance's, whole."""
    return use.start >= a - margin_s and use.end <= b + margin_s


def _agrees(power_w: float, refs: Iterable[float], tol: float) -> bool:
    return any(abs(power_w - r) <= tol * r for r in refs)


def own_uses(uses: Sequence, a: float, b: float, envelope: Envelope | None, margin_s: float) -> list:
    """The uses inside the run ``[a, b)`` that are the load's own.

    Without an envelope: all of them (:func:`settle_runs` then keeps those
    that look like the run, :func:`like_run`). With one:

    - a recognised cycle of one of its signatures, or within
      ``match_distance`` of its cycle;
    - a use of one of its levels (``power_tol``);
    - a steady use that heats where its cycle heats (it starts within
      ``heat_tol_s`` of a heating of the cycle and lasts between
      ``heat_duration`` times that heating) at that heating's power or
      more: the appliance may heat harder on another programme, or something
      else may have started in the same reading;
    - a use of the power of one of its heatings (``power_tol``), the nearest
      to where its cycle puts them first, for at most ``heat_ratio`` times
      its cycle's heating time."""
    within = [u for u in uses if inside(u, a, b, margin_s)]
    if envelope is None:
        return within
    env = envelope
    own, heatings = [], []
    heats = env.heats
    lo, hi = env.heat_duration
    budget = env.heat_ratio * sum(h.duration_s for h in heats)
    for u in within:
        if getattr(u, "multiphase", False):
            phases = getattr(u, "phases", None)
            if u.signature in env.signatures or (
                env.phases and phases and mp.distance(phases, env.phases) <= env.match_distance
            ):
                own.append(u)
        elif _agrees(u.power_w, env.levels, env.power_tol):
            own.append(u)
        elif not u.cycling and any(
            u.power_w >= (1 - env.power_tol) * h.power_w
            and abs(u.start - a - h.offset_s) <= env.heat_tol_s
            and lo * h.duration_s <= u.duration_s <= hi * h.duration_s
            for h in heats
        ):
            budget -= u.duration_s
            own.append(u)
        elif _agrees(u.power_w, [h.power_w for h in heats], env.power_tol):
            heatings.append(u)

    def off(u) -> float:  # how far from where the cycle heats at that power
        near = [h for h in heats if abs(u.power_w - h.power_w) <= env.power_tol * h.power_w]
        return min(abs(u.start - a - h.offset_s) for h in near)

    for u in sorted(heatings, key=lambda u: (off(u), u.start)):
        on_s = u.duration_s * (u.duty if u.cycling else 1.0)
        if on_s <= budget:
            budget -= on_s
            own.append(u)
    return own


def _level_w(segs: Sequence[Segment]) -> float:
    """The level a run holds: the power it draws at least half of its time."""
    total = sum(y - x for x, y, _ in segs)
    seen = 0.0
    for x, y, w in sorted(segs, key=lambda s: s[2]):
        seen += y - x
        if seen >= total / 2:
            return w
    return 0.0


def run_shares(within: Sequence, segs: Sequence[Segment], config: RunMeasureConfig | None = None) -> dict:
    """For each of the uses ``within`` a run (by ``id``), the share of the
    energy of the run (``segs``, what it drew above its baseline) held by
    the uses of its power (``alike_tol``; a recognised cycle stands alone)."""
    rc = config or RunMeasureConfig()
    total = sum(w * (y - x) for x, y, w in segs) / 3600.0
    if total <= 0:
        return {id(u): 0.0 for u in within}
    wh = {id(u): u.overlap_energy_wh(u.start, u.end) for u in within}
    plain = [u for u in within if not getattr(u, "multiphase", False)]
    out = {}
    for u in within:
        alike = [u]
        if not getattr(u, "multiphase", False):
            near = rc.alike_tol
            alike = [v for v in plain if abs(v.power_w - u.power_w) <= near * max(v.power_w, u.power_w)]
        out[id(u)] = sum(wh[id(v)] for v in alike) / total
    return out


def like_run(
    within: Sequence,
    segs: Sequence[Segment],
    config: RunMeasureConfig | None = None,
    shares: dict | None = None,
) -> list:
    """Among the uses ``within`` a run of a load nothing is known of (#166),
    those that look like the run itself, measured as ``segs`` (what it drew
    above its baseline, with these uses in it):

    - a use of a power that **makes up the run**: the uses of that power
      (``alike_tol``) hold at least ``own_share`` of its energy (the heatings
      of a dishwasher, a few minutes at 2 kW each time, are most of what its
      run draws; so is the one use that is a steady appliance's whole run);
    - a use that draws no more than the **level** of the run (``level_tol``
      allowed): what it holds at least half of its time besides the uses
      found in it. The appliance at its level or under it (the steps of a
      heat-pump dryer the curve found). The uses are left out of the level:
      at a busy hour they are most of what a short run shows.

    The others are another appliance's: a distinct power that weighs little
    in the run (a plug's appliance, a kettle, a hob). A recognised cycle is
    judged on its share alone."""
    rc = config or RunMeasureConfig()
    shares = shares if shares is not None else run_shares(within, segs, rc)
    bare = [(x, y, max(w - sum(u.power_at(x) for u in within), 0.0)) for x, y, w in segs]
    level = (1 + rc.level_tol) * _level_w(bare)
    return [
        u
        for u in within
        if shares[id(u)] >= rc.own_share or (not getattr(u, "multiphase", False) and u.power_w <= level)
    ]


def _take(times: list[float], values: list[float], a: float, b: float, power_at) -> None:
    """``values`` without ``power_at(t)`` at the readings of ``[a, b)`` (never under 0)."""
    for i in range(bisect.bisect_left(times, a), bisect.bisect_left(times, b)):
        values[i] = max(values[i] - power_at(times[i]), 0.0)


def _level_before(
    times: list[float], values: list[float], run: tuple[float, float], at: float, rc: RunMeasureConfig
) -> float:
    """What the run ``run`` draws just before ``at`` (inside it): the mean of
    ``values`` over the ``before_s`` before ``at``, above the load before
    the run started."""
    a, _ = run
    base = _trimmed_mean(_window(list(zip(times, values, strict=True)), times, a - rc.before_s, a), rc.trim)
    recent = _window(list(zip(times, values, strict=True)), times, max(a, at - rc.before_s), at)
    if base is None or not recent:
        return 0.0
    return max(sum(recent) / len(recent) - base, 0.0)


def settle_runs(
    loads: Sequence[tuple[KnownLoad, Envelope | None]],
    points: Sequence[tuple[float, float]],
    uses: Sequence,
    until: float,
    config: RunMeasureConfig | None = None,
) -> list[tuple[KnownLoad, object]]:
    """The runs of the run-mode ``loads`` measured again once the day's
    ``uses`` are known (#130, see the module): returns the uses that are a
    load's own, ``(load, use)``, to be left out of the day's uses. The loads
    are modified: their profile no longer holds the other uses nor the runs
    of the other loads, and a run that drew less than ``min_w`` on average
    without them is no longer one (the uses inside it stay uses).

    ``loads``: each run-mode load with what it is known to draw; ``points``:
    the sorted residual load they were measured on (without the relays).

    Each load is measured on the load without the uses that are not its own.
    Runs of two loads that overlap: the one that started last is measured
    first, on the load without what the other drew just before it started
    (as long as that one runs); it is then taken out of the load the other
    is measured on."""
    rc = config or RunMeasureConfig()
    loads = [(load, env) for load, env in loads if load.mode == RUN]
    runs = [(a, b, load, env) for load, env in loads for a, b in load.intervals]
    if not runs:
        return []
    taken: dict[int, tuple[KnownLoad, float, float]] = {}  # id(use) -> its load and run
    held = {}
    times = [t for t, _ in points]
    lo = min(a for a, _, _, _ in runs) - 2 * rc.before_s
    hi = max(b for _, b, _, _ in runs) + rc.after_skip_s + rc.after_s
    near = [u for u in uses if u.end > lo and u.start < hi]
    # a use inside the runs of two loads: the one known to draw it first
    # (the shortest run first: the nearest appliance)
    order = sorted(runs, key=lambda r: (r[3] is None, r[1] - r[0], r[0]))
    for a, b, load, env in order:
        if env is None:
            continue
        free = [u for u in uses if id(u) not in taken]
        for u in own_uses(free, a, b, env, rc.inside_margin_s):
            taken[id(u)] = (load, a, b)
            held[id(u)] = u
    # then the loads nothing is known of (#166): the uses that look like the
    # run, measured without the uses that are surely not its own (those that
    # cross its bounds, those of a known load); a use that looks like two
    # runs goes to the one it weighs the most in
    alike = []
    for n, (a, b, load, env) in enumerate(order):
        if env is not None:
            continue
        within = [u for u in own_uses(uses, a, b, None, rc.inside_margin_s) if id(u) not in taken]
        if not within:
            continue
        mine = {id(u) for u in within}
        work = [v for _, v in points]
        for u in near:
            if id(u) not in mine:
                _take(times, work, u.start, u.end, u.power_at)
        _, segs = measure_run(list(zip(times, work, strict=True)), a, b, rc, times)
        shares = run_shares(within, segs, rc)
        alike += [(-shares[id(u)], n, u, load, a, b) for u in like_run(within, segs, rc, shares)]
    for _, _, u, load, a, b in sorted(alike, key=lambda x: x[:2]):
        if id(u) not in taken:
            taken[id(u)] = (load, a, b)
            held[id(u)] = u
    # the residual load without any of the uses: what the loads draw besides
    bare = [v for _, v in points]
    for u in near:
        _take(times, bare, u.start, u.end, u.power_at)
    # per load: the residual load without the uses that are not its own
    values: dict[int, list[float]] = {}
    for load, _ in loads:
        mine = values[id(load)] = [v for _, v in points]
        for u in near:
            if id(u) not in taken or taken[id(u)][0] is not load:
                _take(times, mine, u.start, u.end, u.power_at)
        load.intervals, load.profile, load.matched = [], [], 0
    means: dict[int, list[float]] = {}
    kept: set[tuple[int, float, float]] = set()
    for a, b, load, _ in sorted(runs, key=lambda r: -r[0]):
        mine = values[id(load)]
        work = mine
        for y0, y1, other, _ in runs:
            if other is not load and y0 < a < y1:
                # another load runs through its start: without what that one draws
                # (besides its own uses: they are not in the load this one is measured on)
                level = _level_before(times, bare, (y0, y1), a, rc)
                if level > 0:
                    work = list(work) if work is mine else work
                    _take(times, work, max(y0, a - rc.before_s), y1, lambda _t, w=level: w)
        _, segs = measure_run(list(zip(times, work, strict=True)), a, b, rc, times)
        if not segs:
            continue
        mean = sum(w * (y - x) for x, y, w in segs) / (b - a)
        if mean < rc.min_w:
            continue
        means.setdefault(id(load), []).append(mean)
        kept.add((id(load), a, b))
        load.intervals.append((a, b))
        load.profile.extend(segs)
        load.matched += 1 + (1 if b < until else 0)
        starts = [x for x, _, _ in segs]
        own = [held[k] for k, (owner, _, _) in taken.items() if owner is load]

        def drawn(ts: float, segs=segs, starts=starts, own=own) -> float:
            """What the run draws besides its own uses (the others are
            measured without those already)."""
            i = bisect.bisect_right(starts, ts) - 1
            w = segs[i][2] if i >= 0 and ts < segs[i][1] else 0.0
            return max(w - sum(u.power_at(ts) for u in own), 0.0)

        _take(times, bare, a, b, drawn)
        for other, _ in loads:
            if other is not load:
                _take(times, values[id(other)], a, b, drawn)
    for load, _ in loads:
        load.intervals.sort()
        load.profile.sort()
        if means.get(id(load)):
            load.power_w = round(statistics.median(means[id(load)]), 1)
    return [(load, held[k]) for k, (load, a, b) in taken.items() if (id(load), a, b) in kept]
