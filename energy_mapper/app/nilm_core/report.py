"""Analyse one period (usually one day) and build a JSON-friendly report."""

from __future__ import annotations

import bisect
import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from dataclasses import replace as _copy
from itertools import pairwise
from typing import NamedTuple

from .activations import (
    HELD_SHARE,
    PAIR_PASSES,
    Activation,
    LoadLevel,
    find_cycling_sessions,
    group_bursts,
    pair_steps,
    paired_uses,
    validate_activations,
)
from .changeover import split_changeovers
from .cold import COLD, ColdConfig, Quiet, Track, track_dict
from .cold import detect as detect_cold
from .cycles import CycleConfig, Phase, attribute, find_cycles, find_skeletons, own_uses
from .cycles import absorb as absorb_cycles
from .known import (
    PROFILED,
    RUN,
    KnownLoad,
    SwitchedLoadConfig,
    explain_low_steps,
    resolve_switched_load,
    settle_runs,
)
from .pulses import PULSES, PulseConfig, find_trains, unresolved
from .quality import meter_quality
from .reactive import (
    POWER_FACTOR,
    REACTIVE,
    REACTIVE_POWER,
    Reactive,
    ReactiveConfig,
    Steady,
    from_power_factor,
    from_reactive_power,
    same_load,
)
from .reactive import of_use as reactive_of_use
from .signal import build_samples, parse_numeric, scaled, sum_series
from .signatures import Signature, cluster
from .small import GROUP as SMALL_GROUP
from .small import SMALL, Level, SmallConfig, late_uses, level_of, long_uses, model_of, pair_ok
from .small import carried as small_carried
from .small import daily_id as small_id
from .small import how as small_how
from .steps import (
    MERGE_S,
    NOISE,
    PV_QUIET_W,
    WINDOW_S,
    NoiseConfig,
    PvQuiet,
    Step,
    adapted_windows,
    detect_steps,
    hold_doubtful,
    meter_interval,
    night_threshold,
    solar_doubt_limit,
)
from .submeters import SubmeterEchoes
from .taught import TAUGHT, TaughtConfig, Template, observe, release, templates_of
from .taught import find as find_taught
from .variable import VARIABLE, VariableConfig, absorb, claim, find_blocks, of_model

REPORT_VERSION = 1

# per-device detail of the sub-meters (#64): at most this many changes of
# power kept per device and day (one per 5 minutes on average), so the size
# of a report stays bounded whatever the devices do
SUBMETER_POINTS = 288
# a change is kept when it is larger than both, tried in turn until the
# series fits: (W, share of the higher of the two powers)
SUBMETER_TOLERANCES = ((1.0, 0.02), (2.0, 0.04), (4.0, 0.08), (8.0, 0.16))
# a sub-meter under this share of its highest power of the day is on standby
# (its compact profile, #162)
SUBMETER_STANDBY_SHARE = 0.1
# the devices named in a peak's measured (or estimated) part
PEAK_DEVICES = 5
PEAK_DEVICE_SHARE = 0.05  # ... of the part or more


@dataclass
class SubmeterConfig:
    entity_id: str
    name: str
    # an estimate (e.g. an estimation integration's power sensor), not a
    # measurement: subtracted the same way, shown apart
    estimated: bool = False


@dataclass
class AnalysisConfig:
    grid_entity: str  # signed (+ import), or import only when grid_export_entity is set
    grid_export_entity: str | None = None
    grid_invert: bool = False  # the meter reports + for export
    pv_entity: str | None = None
    # more meters of the same kind, summed (one per phase, several inverters...)
    extra_grid_entities: list[str] = field(default_factory=list)
    extra_pv_entities: list[str] = field(default_factory=list)
    battery_entity: str | None = None  # + discharge
    battery_invert: bool = False
    # a meter of the house itself (#97), downstream of the battery and the
    # solar: the house value instead of grid + PV + battery, whose meters are
    # then only read for the totals and the solar hours
    house_entity: str | None = None
    submeters: list[SubmeterConfig] = field(default_factory=list)
    switched_loads: list[SwitchedLoadConfig] = field(default_factory=list)
    # unit factors to W, per entity (1000 for kW sensors); missing = 1
    scales: dict[str, float] = field(default_factory=dict)
    step_threshold_w: float = 300.0
    # the night threshold (#77): smaller steps, down to this, are kept where
    # the PV production is known and stays near zero around them (no effect
    # without a PV meter; None: off)
    night_step_threshold_w: float | None = None
    # the noise-adaptive threshold (#88, off by default): changes under the
    # thresholds above that stand out of the measured noise of the curve are
    # kept as low steps and paired into small uses, reported apart
    # (``small_uses``); everything else is found exactly as without it
    adaptive_threshold: bool = False
    noise: NoiseConfig = NOISE
    # cold appliances (#89, off by default; needs the adaptive threshold):
    # the regular cycles among the low steps are learned in the quiet hours
    # and followed through the day (:mod:`.cold`), reported as ``cold`` and
    # as signatures of kind ``cold``. ``cold_models``: those the registry
    # already knows (:func:`~.registry.cold_models`)
    cold_appliances: bool = False
    cold_models: list[dict] = field(default_factory=list)
    cold: ColdConfig = COLD
    # long small uses (#110, with the adaptive threshold): the low steps the
    # cold appliances did not take are paired over hours and accepted on the
    # level of the curve (:mod:`.small`). ``small_models``: the signatures
    # of kind ``small`` the registry knows (:func:`~.registry.small_models`);
    # the uses of their power are activations, the others are only listed
    small_models: list[dict] = field(default_factory=list)
    small: SmallConfig = SMALL
    # taught small appliances (#80): a signature of ``small_models`` with a
    # ``template`` is searched for specifically, before the blind search
    # (:mod:`.taught`). ``taught_watch``: the appliances a plug is teaching,
    # ``{key, runs: [(start, end, power)], template?}``: the report then
    # says what the curve shows of each run, and what the template learned
    # so far would have found (a rehearsal: the analysis is not changed)
    taught: TaughtConfig = TAUGHT
    taught_watch: list[dict] = field(default_factory=list)
    # the residual load of the hours read after the day (``ahead``), given
    # back as ``report["ahead"]``: the runs of a connected appliance that end
    # after midnight are measured on it (#142). Only when asked
    keep_ahead: bool = False
    # the reactive power (#112, with the adaptive threshold): the power factor
    # of the grid meter (derived with the grid power of the same reading; a
    # single grid meter), or its reactive power itself (var, one sensor per
    # phase summed; it wins when both are given). Each step then gets a
    # reactive step (:mod:`.reactive`), read where the active power is
    # ambiguous. Without one the report is unchanged
    power_factor_entity: str | None = None
    reactive_entities: list[str] = field(default_factory=list)
    reactive: ReactiveConfig = REACTIVE
    # peaks: the top episodes above peak_relative x the period's maximum;
    # a peak is "notable" above peak_threshold_w, or when None above
    # peak_relative x the highest of the period's maximum and
    # peak_reference_w, the maximum of the previous days (see registry)
    peak_threshold_w: float | None = None
    peak_relative: float = 0.8
    peak_reference_w: float | None = None
    top_peaks: int = 5
    curve_resolution_s: int = 60
    context_s: int = 3 * 3600  # history read before the period (loads already on)
    # multi-phase appliances (#26): the templates a candidate cycle is matched
    # to, ``{registry id: [phase dicts]}`` (none: candidates are only listed)
    cycle_templates: dict[str, list[dict]] = field(default_factory=dict)
    cycles: CycleConfig = field(default_factory=CycleConfig)
    # blocks of variable power (#109, off by default): what the analysis left
    # that rises by the step threshold within a few minutes (a step or a ramp)
    # and stays up for a quarter of an hour or more is one use of kind
    # ``variable`` (:mod:`.variable`), whatever its power does meanwhile
    variable_blocks: bool = False
    variable: VariableConfig = VARIABLE
    # the variable appliances the user named (#16): the ``variable``
    # signatures of the registry an appliance names or the review validated
    # (:func:`~.registry.variable_models`, ``{id, power_w, range_w}``). Their blocks are
    # looked for even without ``variable_blocks``, and absorb the uses their
    # modulation made inside them
    variable_models: list[dict] = field(default_factory=list)
    # the appliances of their own (#133): the signatures of uses the registry
    # saw away from those blocks (:func:`~.registry.variable_others`,
    # ``{id, kind, band, power_w}``); a named appliance leaves their uses alone
    variable_others: list[dict] = field(default_factory=list)
    # pulse trains (#134, off by default): the irregular pulses of a heating
    # element (an oven holding its temperature), read on the readings
    # themselves, are one cycling use of the pulse's power (:mod:`.pulses`);
    # the trains the step engine did not resolve are taken off the curve
    # before the steps are looked for
    pulse_trains: bool = False
    pulses: PulseConfig = PULSES

    def low_step_threshold(self) -> float | None:
        """The night threshold when it applies (a PV meter, lower than the
        step threshold), else None."""
        return night_threshold(self.step_threshold_w, self.night_step_threshold_w, bool(self.pv_entity))

    def smallest_step_w(self) -> float:
        """The smallest step the analysis can keep (at least at night)."""
        low = self.low_step_threshold()
        return low if low is not None else self.step_threshold_w

    def noise_config(self) -> NoiseConfig | None:
        """The adaptive threshold's settings when it is on, else None."""
        return self.noise if self.adaptive_threshold else None

    def cold_config(self) -> ColdConfig | None:
        """The cold appliances' settings when they are looked for, else None."""
        return self.cold if self.adaptive_threshold and self.cold_appliances else None

    def entities(self) -> list[str]:
        ids = [self.grid_entity, *self.extra_grid_entities, *self.extra_pv_entities]
        for e in (self.grid_export_entity, self.pv_entity, self.battery_entity, self.house_entity):
            if e:
                ids.append(e)
        ids += [s.entity_id for s in self.submeters]
        ids += [s.entity_id for s in self.switched_loads]
        if self.adaptive_threshold:  # read only with the option (#112)
            ids += [e for e in (self.power_factor_entity, *self.reactive_entities) if e]
        return ids


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _minute_means(points: list[tuple[float, float]]) -> list[float]:
    buckets: dict[int, list[float]] = {}
    for t, v in points:
        buckets.setdefault(int(t // 60), []).append(v)
    return [_mean(v) for v in buckets.values()]


def base_load(values: list[float], percentile: float = 0.05) -> float:
    """Always-on consumption: a low percentile of the load (fridges, network,
    standby). Zero and negative values (sensor glitches) are ignored."""
    v = sorted(x for x in values if x > 0)
    if not v:
        return 0.0
    return v[int(percentile * (len(v) - 1))]


def find_steps(samples, config: AnalysisConfig, held: list[float] | None = None) -> list[Step]:
    """The steps of the residual load: ``step_threshold_w``, and the night
    threshold (#77) where the PV production of the samples stays near zero
    around the step. With a PV meter and no house meter (#97), the samples
    whose production is in doubt (a late solar reading, #86) are set aside first
    (:func:`~.steps.hold_doubtful`; their times are added to ``held``). The
    steps a sub-meter's misaligned reports left are marked ``explained_by``
    it (#85, :mod:`.submeters`). With the adaptive threshold (#88), the
    ``low`` steps are among them (never explained here: see
    :func:`small_uses`)."""
    return explained_steps(samples, config, held)[0]


def explained_steps(
    samples, config: AnalysisConfig, held: list[float] | None = None
) -> tuple[list[Step], SubmeterEchoes | None, float]:
    """``(steps, echoes, window_s)``: the steps of :func:`find_steps`, what
    explained those of the sub-meters (None without a sub-meter that
    measures) and the detector's window on these samples. The sub-meters
    are read against the points the detector read (the solar doubt set
    aside), each with what the sub-meters took out of its sample."""
    steps, echoes, window_s, _, _ = _detect(samples, config, held)
    return steps, echoes, window_s


def _detect(
    samples, config: AnalysisConfig, held: list[float] | None = None, interval_s: float | None = None
):
    """:func:`explained_steps`, with the points the detector read and the
    samples they come from (one per point). ``interval_s``: the meter's
    reporting interval when it is known (else the median gap of the points)."""
    known = [s for s in samples if s.residual is not None]
    points = [(s.ts, s.residual) for s in known]
    low = None
    if config.pv_entity:
        if not config.house_entity:
            # a known residual has a known production: one value per point.
            # With a house meter (#97) the production is not in the house
            # value: a late solar reading makes no step, nothing is in doubt
            pv = [s.pv for s in known]
            points = hold_doubtful(points, pv, solar_doubt_limit(config.step_threshold_w), held)
        low = config.low_step_threshold()
    noise = config.noise_config()
    if low is None:
        steps = detect_steps(points, threshold=config.step_threshold_w, noise=noise, interval_s=interval_s)
    else:
        quiet = PvQuiet([(s.ts, s.pv) for s in samples if s.pv is not None])
        steps = detect_steps(
            points,
            threshold=config.step_threshold_w,
            low_threshold=low,
            low_ok=quiet,
            noise=noise,
            interval_s=interval_s,
        )
    if interval_s is None:
        interval_s = meter_interval([t for t, _ in points])
    window_s, merge_s = adapted_windows(interval_s, WINDOW_S, MERGE_S)
    # a load stopping seconds before another starts: two steps, not their sum (#150)
    steps = split_changeovers(steps, points, config.step_threshold_w, window_s, merge_s)
    echoes = SubmeterEchoes.for_config(config)
    if echoes is not None:
        for (ts, value), sample in zip(points, known, strict=True):
            echoes.add(ts, value, sample.subs)
        for step in steps:
            if not step.low:  # explained as without the low steps
                echoes.feed(step, window_s, merge_s)
    return steps, echoes, window_s, points, known


class _Stepwise(NamedTuple):
    """What the step engine made of the samples (:func:`analyze`)."""

    points: list
    held: list
    every_step: list
    echoes: object
    window_s: float
    read: list
    read_from: list
    steps: list
    known: list
    base_est: float
    every: list
    candidates: list
    paired: list  # the validated pairs, before the bursts and the cycles take theirs
    # the curve going on after the day, the uses only it has there and its
    # switched loads (#163); None without the hours after the day
    beyond: tuple | None = None
    # the same curve as the small uses read it (#220): what the detector made
    # of it (:func:`_stepped`) and all its uses; None without those hours
    tail: tuple | None = None


def same_pairs(kept: list[Activation], steps: list[Step]) -> list[Activation]:
    """The pairs ``kept`` from a first reading of the curve, made again with
    the ``steps`` of a second one: a pair whose two steps are there again
    (same time, same size within 1 W, free) is paired first, as it was."""
    free = {s.ts: s for s in steps if not s.explained_by and not s.used}
    out = []
    for a in kept:
        again = [free.get(s.ts) for s in a.steps]
        if len(again) != 2 or any(
            n is None or n.used or abs(n.delta - s.delta) > 1.0 for n, s in zip(again, a.steps, strict=True)
        ):
            continue
        for n in again:
            n.used = True
        out.append(_copy(a, steps=again))
    return out


def _paired(
    steps: list[Step], kept: list[Activation] | None, read, points, base_w: float, known=()
) -> list[Activation]:
    """The pairs of ``steps`` the load (``points`` above ``base_w``)
    supports (:func:`~.activations.paired_uses`: paired, validated, and
    the steps of a dropped pair paired again, #189), none across a minute
    where the curve shows the load off (#184); ``kept``
    (:func:`same_pairs`) are made first. ``read``: the points the detector
    read, a late solar reading set aside (#86), for that test: half a
    minute of a production the solar meter had not reported yet is not a
    load off. ``known``: the switched loads; what the relays among them
    draw is taken out of the readings a pair is judged on
    (:func:`drawn_by_relays`, #219)."""
    level = LoadLevel(read, base_w)
    return paired_uses(
        steps,
        points,
        base_w,
        level,
        same_pairs(kept, steps) if kept else (),
        taken=drawn_by_relays(known, steps, level=level),
    )


def drawn_by_relays(
    known, steps: list[Step], window_s: float = 30.0, level: LoadLevel | None = None
) -> Callable[[float], float] | None:
    """``ts -> watts`` of the relays (step-mode switched loads) among
    ``known`` that **draw** at a time, or None without one: the on-periods
    that begin with a step the relay explains and end with one. A relay
    says when its load may draw, not that it does: a water heater whose
    thermostat cuts before the off-peak hours end has no step when its
    relay opens, and what ran under the closed relay after the cut was
    not on top of it. Between two steps of its own the load was there at
    both ends.

    With a step at **one end only** (#226: the other one fell in the same
    reading as another load's, or the thermostat cut first), the load was
    there at that end, and with ``level`` (the curve by the minute) it is
    followed from there for as long as the curve holds it without a break
    (:meth:`~.activations.LoadLevel.held`, ``HELD_SHARE`` of its power):
    up to the first whole minute that does not, where it may have cut."""
    spans: list[tuple[float, float, float]] = []
    for k in known:
        if k.mode in PROFILED or k.power_w <= 0:
            continue
        mine = sorted(s.ts for s in steps if s.explained_by in (k.name, k.entity_id))
        for a, b in k.intervals:
            ends = [
                (i := bisect.bisect_left(mine, t - window_s)) < len(mine) and mine[i] <= t + window_s
                for t in (a, b)
            ]
            if not all(ends):
                if level is None or not any(ends):
                    continue
                a, b = level.held(a, b, HELD_SHARE * k.power_w, forward=ends[0])
            if b > a:
                spans.append((a, b, k.power_w))
    if not spans:
        return None
    return lambda ts: sum(w for a, b, w in spans if a <= ts < b)


def _without(samples, taken: dict[float, float]):
    """``samples`` without the watts the pulse trains ``taken`` at each
    reading (#134)."""
    return [
        s if s.residual is None or s.ts not in taken else _copy(s, residual=s.residual - taken[s.ts])
        for s in samples
    ]


SMALL_TOL_W = 20.0  # a small use's two steps agree within this, or the 25 % of pair_steps


def explain_low_steps_of(
    steps: list[Step],
    points: list[tuple[float, float]],
    samples: list,
    config: AnalysisConfig,
    window_s: float,
    histories: dict[str, list[tuple[float, str]]] | None = None,
    known: list[KnownLoad] | None = None,
    until: float | None = None,
    since: float | None = None,
) -> None:
    """Mark the low steps something measured explains (#88, #99), before
    anything reads them (the cold appliances, the small uses).

    The low steps a sub-meter's misaligned reports left are marked
    ``explained_by`` it, as the others were (#85), in a pass of their own:
    what explains the other steps does not change. Those a switched load's
    transitions make are then marked ``explained_by`` that load (#99,
    :func:`~.known.explain_low_steps`; ``histories``, ``known`` the loads of
    :func:`resolve_known` and ``until`` the end of the analysis: without
    them nothing is; ``since``: where the histories start, #214)."""
    low = sorted((s for s in steps if s.low), key=lambda s: s.ts)
    if not low:
        return
    echoes = SubmeterEchoes.for_config(config)
    if echoes is not None:
        _, merge_s = adapted_windows(meter_interval([t for t, _ in points]), WINDOW_S, MERGE_S)
        for (ts, value), sample in zip(points, samples, strict=True):
            echoes.add(ts, value, sample.subs)
        for step in steps:
            # the other steps are fed as copies: their own explanation stays
            echoes.feed(step if step.low else _copy(step), window_s, merge_s)
    if histories is not None and until is not None:
        loads = known or [None] * len(config.switched_loads)
        for c, load in zip(config.switched_loads, loads, strict=True):
            explain_low_steps(c, histories.get(c.entity_id, []), low, until, load, SMALL_TOL_W, since=since)


def other_small_pairs(
    free: list[Step],
    points: list[tuple[float, float]],
    base_w: float,
    level: Level,
    cfg: SmallConfig = SMALL,
    rcfg: ReactiveConfig | None = None,
    passes: int = PAIR_PASSES,
) -> list[Activation]:
    """The small pairs of the ``free`` steps (the second part of
    :func:`small_uses`): :func:`~.activations.pair_steps` with a tolerance
    fit for small powers, each pair validated on the load as any use and,
    when it lasts as long as a long small use, on the ``level``
    (:func:`~.small.pair_ok`).

    The steps of a pair that is dropped, by either test, are **paired
    again** (#231), as those of the fixed thresholds are
    (:func:`~.activations.paired_uses`, #189, #200). The closest size wins,
    and at that power an on-step whose off-step was never seen is closest
    to many: an off-step went to an on-step of five hours before, closer
    to its size, rather than to its own, 97 seconds before; that pair was
    refused by the level, and the use of two minutes was lost with it.
    In the later passes a step of a dropped pair only takes a partner
    inside the span it was dropped with (``refused`` and ``ended`` of
    :func:`~.activations.pair_steps`): no pair longer than the one the
    curve refused. All the pairs, those kept before and the new ones, are
    validated together each time, until a pass makes nothing new, at most
    ``passes`` times.
    """

    def same(on: Step, off: Step) -> bool:
        # two steps whose reactive steps disagree are not one load's (#112)
        return same_load([on], [off], rcfg)

    refused: dict[int, float] = {}
    ended: dict[int, float] = {}
    kept: list[Activation] = []
    for _ in range(passes):
        more = pair_steps(free, tol_w=SMALL_TOL_W, same=same, refused=refused, ended=ended)
        # two steps of the fixed thresholds were already refused as a use
        more = [a for a in more if any(s.low for s in a.steps)]
        if not more:
            break
        pairs = sorted([*kept, *more], key=lambda a: a.start)
        kept = []
        # the small pairs have their own test of the level (``pair_ok``): not judged together
        for a in validate_activations(pairs, points, base_w, mutual_share=None):
            if a.duration_s >= cfg.min_s and not pair_ok(level, a.start, a.end, a.power_w, cfg):
                for s in a.steps:
                    s.used = False
                continue
            kept.append(a)
        ids = {id(a) for a in kept}
        dropped = [a for a in pairs if id(a) not in ids]
        if not dropped:
            break
        for a in dropped:
            on, off = a.steps
            refused[id(off)] = max(on.ts, refused.get(id(off), on.ts))
            ended[id(on)] = min(off.ts, ended.get(id(on), off.ts))
    for a in kept:
        a.reactive = reactive_of_use(a.steps[:1], a.steps[-1:])
    return kept


def small_uses(
    steps: list[Step],
    points: list[tuple[float, float]],
    samples: list,
    config: AnalysisConfig,
    base_w: float,
    window_s: float,
    histories: dict[str, list[tuple[float, str]]] | None = None,
    known: list[KnownLoad] | None = None,
    until: float | None = None,
    acts: list[Activation] | None = None,
    tracks: list[Track] | None = None,
    taken: set[float] | None = None,
    explained: bool = False,
    watched: list[dict] | None = None,
    late: tuple[list[Step], Level, float, float] | None = None,
) -> list[Activation]:
    """The small uses (#88, #110): what the low steps make, among
    themselves or with a step of the fixed thresholds that nothing else
    used.

    ``steps``: every step, once the uses of the fixed thresholds are made
    (their steps are ``used``); ``points`` and ``samples``: what the
    detector read (:func:`_detect`). The low steps something measured
    explains are marked first (:func:`explain_low_steps_of`; ``explained``:
    it was done already) and are not paired, nor are those the cold
    appliances took (``taken``: their times, from :attr:`.cold.Track.edges`).

    1. **Long small uses** (:mod:`.small`): the low steps left are paired
       over hours, each pair accepted on the level of the curve (the curve
       without ``tracks``' runs, unknown while one of ``acts``, the uses of
       the fixed thresholds, or of the ``known`` loads is on); then each
       low step still free is followed on that level to the end the other
       step did not show. They come back with ``small`` set.
    2. **The others**: the pairs of :func:`~.activations.pair_steps` on
       what is left, with a tolerance fit for small powers, validated on
       the load as any use; one that lasts as long as a long small use
       must pass the same test of the level, or it is dropped (two
       unrelated steps hours apart). The steps of a dropped pair are
       paired again (:func:`other_small_pairs`, #231).

    The appliances a plug taught (#80: the ``small_models`` with a
    template) are searched first, on the same edges and level
    (:func:`.taught.find`); their uses come back with ``taught`` set. Those
    a plug is teaching (``config.taught_watch``) are observed, and their
    template rehearsed, into ``watched``.

    ``late`` (#220, :func:`_late_view`): the free low steps of the hours
    after the day, the level of the curve going on through them, how far
    it was read and the end of the day. The long small uses still on at
    the end of the day, which its curve cannot show, are then looked for
    on that level, among the low steps the search above left free and
    those (:func:`~.small.late_uses`), before the other small uses are
    paired.

    They exist only because of the adaptive threshold. All are reported
    apart, but the long ones of a signature the registry knows
    (:func:`analyze`).
    """
    if not explained:
        explain_low_steps_of(steps, points, samples, config, window_s, histories, known, until)
    taken = taken or set()
    low = sorted((s for s in steps if s.low and not s.explained_by and s.ts not in taken), key=lambda s: s.ts)
    watch = config.taught_watch if watched is not None else []
    if not low and not watch:
        return []
    cfg = config.small
    rcfg = config.reactive
    templates = templates_of(config.small_models)
    rehearsed: dict[str, list[Activation]] = {}

    def taught_first(edges, level) -> list[Activation]:
        for w in watch:  # what the template learned so far would find, on the edges as they are
            t = Template.from_dict(w["key"], w.get("template") or {})
            if t is not None:
                rehearsed[w["key"]] = find_taught(edges, level, [t], cfg, rcfg)
                release(rehearsed[w["key"]])
        return find_taught(edges, level, templates, cfg, rcfg)

    first = taught_first if templates or watch else None
    long, level = long_uses(low, points, acts or (), known or (), tracks or (), cfg, steps, rcfg, first)
    if late is not None:
        after, beyond, until, day_end = late
        still = sorted([*(s for s in low if not s.used), *after], key=lambda s: s.ts)
        for key, found in rehearsed.items():  # the rehearsal reads those hours too
            t = Template.from_dict(key, next(w.get("template") or {} for w in watch if w["key"] == key))
            only = lambda e, lv, t=t: find_taught(e, lv, [t], cfg, rcfg)
            more = late_uses(still, beyond, day_end, until, found, cfg, rcfg, only, False)
            release(more)
            rehearsed[key] = sorted([*found, *more], key=lambda a: a.start)
        again = (lambda e, lv: find_taught(e, lv, templates, cfg, rcfg)) if templates else None
        long += late_uses(still, beyond, day_end, until, long, cfg, rcfg, again)
        long.sort(key=lambda a: a.start)
    for w in watch:
        watched.append(
            {
                "key": w["key"],
                "observations": observe(w.get("runs") or (), steps, level, config.taught, cfg),
                # None: no template yet, nothing was searched
                "detections": [_small_use(a) for a in rehearsed[w["key"]]] if w["key"] in rehearsed else None,
            }
        )
    free = [
        s
        for s in steps
        if (s.low and s.ts not in taken and not s.used) or not (s.low or s.used or s.explained_by)
    ]
    kept = other_small_pairs(free, points, base_w, level, cfg, rcfg)
    return sorted([*long, *kept], key=lambda a: a.start)


def solar_interval(
    pv: list[tuple[float, float | None]],
    start: float,
    end: float,
    change_w: float,
    min_changes: int = 20,
) -> float | None:
    """How long the solar meter takes to tell that the production moved:
    the time since its previous reading, for the readings of the period
    that moved by ``change_w`` or more while producing; their lower
    quartile. Home Assistant records a state when it changes, so a stable
    production gives long intervals whatever the meter (the night is one):
    only the changes that matter are looked at, and the lower quartile
    leaves out those that follow a stable production. None under
    ``min_changes`` such readings (a clear or a dull day)."""
    valid = [(t, v) for t, v in pv if v is not None and start <= t < end]
    gaps = sorted(
        b[0] - a[0] for a, b in pairwise(valid) if a[1] > PV_QUIET_W and abs(b[1] - a[1]) >= change_w
    )
    return gaps[(len(gaps) - 1) // 4] if len(gaps) >= min_changes else None


def submeter_quality(
    config: AnalysisConfig,
    echoes: SubmeterEchoes | None,
    readings: Callable[[str], list | None],
    window_s: float,
    start: float,
    end: float,
) -> list[dict]:
    """Per sub-meter that measures, within ``[start, end)``: the steps its
    reports explained and the lag of its isolated changes
    (:meth:`SubmeterEchoes.lags`). Only those with something to say."""
    out = []
    if echoes is None:
        return out
    for i, m in enumerate(config.submeters):
        if m.estimated:
            continue
        sub = echoes.indices.index(i)
        explained = sum(1 for t, n in echoes.explained if n == sub and start <= t < end)
        lag = echoes.lags(i, readings(m.entity_id) or [], window_s, config.smallest_step_w(), start, end)
        if explained or lag.changes:
            out.append(
                {"entity_id": m.entity_id, "name": m.name, "explained_steps": explained, **lag.to_dict()}
            )
    return out


def resolve_known(
    histories: dict[str, list[tuple[float, str]]],
    config: AnalysisConfig,
    steps: list[Step],
    points: list[tuple[float, float]],
    end: float,
    since: float | None = None,
) -> list[KnownLoad]:
    """The switched loads of the day, in the configured order. Relays (step
    mode) first; the operation-state loads (run mode, #79) are then measured
    on the residual load without the relays' power. ``since``: where the
    histories start; the state a relay is in there is not a change (#214)."""
    out: dict[int, KnownLoad] = {}
    runs = []
    for i, c in enumerate(config.switched_loads):
        if c.measure in PROFILED:  # run and variable loads (#79, #16)
            runs.append(i)
        else:
            out[i] = resolve_switched_load(
                c, histories.get(c.entity_id, []), steps, end, config.step_threshold_w, since=since
            )
    if runs:
        free = _without_relays(points, out.values())
        for i in runs:
            c = config.switched_loads[i]
            out[i] = resolve_switched_load(
                c, histories.get(c.entity_id, []), steps, end, config.step_threshold_w, points=free
            )
    return [out[i] for i in range(len(config.switched_loads))]


def _without_relays(points: list[tuple[float, float]], known) -> list[tuple[float, float]]:
    """The residual load without the power of the relays (step mode) among
    ``known``: what the operation-state loads are measured on."""
    relays = [k for k in known if k.mode not in PROFILED and k.intervals and k.power_w > 0]
    return [(t, v - sum(k.power_at(t) for k in relays)) for t, v in points] if relays else points


def settle_known(
    config: AnalysisConfig, known: list[KnownLoad], points: list[tuple[float, float]], uses: list, end: float
) -> tuple[list, list[tuple[KnownLoad, object]]]:
    """The operation-state loads once the day's ``uses`` are known (#130,
    :func:`~.known.settle_runs`): ``(uses, own)``, the uses without those
    that are such a load's own, and these with their load. Nothing changes
    without a run of such a load."""
    loads = [
        (k, c.envelope)
        for k, c in zip(known, config.switched_loads, strict=True)
        if k.mode == RUN and k.intervals
    ]
    if not loads:
        return uses, []
    own = settle_runs(loads, sorted(_without_relays(points, known)), uses, end)
    mine = {id(u) for _, u in own}
    return [u for u in uses if id(u) not in mine], own


def _late_view(
    tail: tuple, config: AnalysisConfig, start: float, since: float, last: float
) -> tuple[list[Step], Level, float]:
    """What the long small uses read of the hours after the day (#220):
    ``(low steps, level, how far the curve was read)``. ``tail``: the curve
    going on after the day as the step engine read it (:func:`_ahead_view`),
    its uses and its switched loads. It is read as the day is: the reactive step of each
    step, the low steps a sub-meter or a switched load explains, the cold
    appliances followed through those hours, then the level
    (:func:`~.small.level_of`), on which a use that is on at midnight can
    be followed to its end. The low steps returned are the free ones after
    ``last``, the day's last step: up to there the day has its own."""
    every_step, window_s, read, read_from, samples, histories, until, uses, known = tail
    reactive = reactive_of(histories, config, samples)
    if reactive is not None:
        reactive.measure(every_step, window_s, _reactive_hours(samples, config))
    explain_low_steps_of(every_step, read, read_from, config, window_s, histories, known, until, since)
    cold_cfg = config.cold_config()
    tracks: list[Track] = []
    edges: dict[float, str] = {}
    if cold_cfg is not None:
        calm = PvQuiet([(s.ts, s.pv) for s in samples if s.pv is not None]) if config.pv_entity else None
        quiet = Quiet([s.ts for s in every_step if not s.low], calm, cold_cfg.quiet_margin_s)
        tracks = detect_cold(
            every_step, read, quiet, start, until, config.cold_models, cold_cfg, edges, config.reactive
        )
    taken = {t for t, how in edges.items() if how in config.small.cold_steps}
    level = level_of(read, uses, known, tracks, config.small, every_step)
    low = [s for s in every_step if s.low and not s.explained_by and s.ts not in taken and s.ts > last]
    return low, level, read[-1][0] if read else until


def split_histories(histories: dict[str, list[tuple[float, str]]], end: float) -> tuple[dict, dict]:
    """``histories`` up to ``end`` (what a day's analysis reads) and after it
    (``ahead``, read for the cycles, #131, the blocks of variable power,
    #163, and the long small uses on at ``end``, #220, only)."""
    upto = {e: [x for x in rows if x[0] <= end] for e, rows in histories.items()}
    ahead = {e: [x for x in rows if x[0] > end] for e, rows in histories.items()}
    return upto, ahead


def _samples(histories: dict[str, list[tuple[float, str]]], config: AnalysisConfig):
    """The samples of the meters' ``histories``, and the solar production
    they were built with (None without a solar meter)."""

    def series(entity, invert=False):
        if not entity:
            return None
        return scaled(parse_numeric(histories.get(entity, [])), config.scales.get(entity, 1.0), invert)

    pv = None
    if config.pv_entity:
        pv = sum_series([series(config.pv_entity)] + [series(e) for e in config.extra_pv_entities])
    samples = build_samples(
        grid=sum_series(
            [series(config.grid_entity, config.grid_invert)]
            + [series(e, config.grid_invert) for e in config.extra_grid_entities]
        ),
        pv=pv,
        submeters=[series(s.entity_id) for s in config.submeters],
        estimated=[s.estimated for s in config.submeters],
        grid_export=series(config.grid_export_entity),
        battery=series(config.battery_entity, config.battery_invert),
        house=series(config.house_entity),
    )
    return samples, pv


def _stepped(
    samples,
    histories,
    config: AnalysisConfig,
    base_w: float,
    until: float,
    interval_s: float,
    kept: list[Activation] | None = None,
    since: float | None = None,
):
    """The curve as the cycles read it: the residual points, the uses the
    steps of the fixed thresholds make (sessions and pairs) and the switched
    loads; the steps found with the meter's reporting interval ``interval_s``.
    ``kept``: the pairs that stay as a first reading made them (#134). Also
    returns the points the detector read (a late solar reading set aside)
    and, for the small uses (#220), what it made of them: every step (the
    low ones too, with the adaptive threshold), its window and the samples
    those points come from."""
    every_step, _, window_s, read, read_from = _detect(samples, config, interval_s=interval_s)
    steps = [s for s in every_step if not s.low]
    points = [(s.ts, s.residual) for s in samples if s.residual is not None]
    known = resolve_known(histories, config, steps, points, until, since)
    sessions = find_cycling_sessions(steps)
    pairs = _paired(steps, kept, read, points, base_w, known)
    sessions, pairs = group_bursts(sessions, pairs)
    return (
        points,
        sessions + pairs,
        known,
        read,
        (every_step, window_s, read, read_from, samples, histories, until),
    )


def _ahead_view(
    histories: dict,
    ahead: dict,
    config: AnalysisConfig,
    base_w: float,
    uses: list[Activation],
    end: float,
    interval_s: float | None,
    taken: dict[float, float] | None = None,
    kept: list[Activation] | None = None,
    since: float | None = None,
):
    """What the cycles read when the hours after the day are known (#131):
    the same curve going on after ``end``, and its uses. A use the day's own
    analysis made (same start and end) is that very activation, so that a
    recognised cycle absorbs it; the others are only the cycles'
    (:func:`~.cycles.own_uses`): the day's analysis is not changed by what
    follows it. The steps are found with the day's own reporting interval
    (``interval_s``), so that they are the day's up to midnight. Returns
    ``(points, uses, switched loads, the points the detector read, what
    the small uses read of it)``. ``taken``, ``kept``: the pulse trains
    taken off the day's curve and the pairs kept from its first reading
    (#134), so that the cycles read the curve the day's analysis read."""
    until = max((rows[-1][0] for rows in ahead.values() if rows), default=end)
    merged = {e: [*histories.get(e, ()), *ahead.get(e, ())] for e in {*histories, *ahead}}
    # the steps of the fixed thresholds are the same with and without the option (#88);
    # with it, the low steps of the hours after the day are kept for the small uses (#220)
    samples = _samples(merged, config)[0]
    if taken:
        samples = _without(samples, taken)
    points, found, known, read, low = _stepped(
        samples, merged, config, base_w, until, interval_s, kept, since
    )
    own = {(a.start, a.end, a.cycling): a for a in uses}
    return points, [own.get((a.start, a.end, a.cycling), a) for a in found], known, read, low


def _ahead_rows(points, known: list[KnownLoad], end: float, res: float) -> list[dict]:
    """The residual load after ``end`` in buckets of ``res`` seconds, with
    what the switched loads draw in each: ``[{"t", "residual", "known":
    {name: W}}]`` (#142)."""
    buckets: dict[int, list[float]] = {}
    for t, v in points:
        if t >= end:
            buckets.setdefault(int((t - end) // res), []).append(v)
    rows = []
    for k in sorted(buckets):
        b0 = end + k * res
        drawn = {kl.name: kl.energy_ws(b0, b0 + res) / res for kl in known}
        rows.append(
            {
                "t": b0,
                "residual": round(_mean(buckets[k])),
                "known": {name: round(w) for name, w in drawn.items() if w > 0},
            }
        )
    return rows


def analyze(
    histories: dict[str, list[tuple[float, str]]],
    config: AnalysisConfig,
    start: float,
    end: float,
    local_hour: Callable[[float], int] | None = None,
    ahead: dict[str, list[tuple[float, str]]] | None = None,
) -> dict:
    """``histories`` maps entity ids to raw ``(timestamp, state)`` lists that
    cover at least ``[start - config.context_s, end]``.

    ``ahead``: the same entities after ``end`` (:func:`split_histories`), for
    ``config.cycles.lookahead_s``. It is read for the multi-phase cycles
    (#131), for the blocks of variable power (#163) and for the long small
    uses on at the end of the day (#220) only: a cycle, a block or such a
    use that starts before ``end`` is found whole, and everything else is
    analysed as without it."""
    local_hour = local_hour or (lambda ts: time.localtime(ts).tm_hour)
    t0 = time.perf_counter()
    # where the histories start: the state a switch is in there is not a change of it (#214)
    since = start - config.context_s

    def series(entity, invert=False):
        if not entity:
            return None
        return scaled(parse_numeric(histories.get(entity, [])), config.scales.get(entity, 1.0), invert)

    samples, pv = _samples(histories, config)
    templates = {}
    for tid, phases in (config.cycle_templates or {}).items():
        try:
            templates[tid] = [Phase.from_dict(p) for p in phases]
        except (KeyError, TypeError, ValueError):
            continue
    templates = {k: v for k, v in templates.items() if v}
    after: list[dict] = []  # the residual load after the day (``keep_ahead``, #142)
    analysed = samples  # what the step engine reads: the samples, without the pulse trains (#134)
    taken: dict[float, float] = {}  # the watts of those trains, by reading

    def stepwise(kept: list[Activation] | None = None) -> _Stepwise:
        """The step engine on ``analysed``: steps, switched loads, uses,
        cycles. ``kept``: the pairs of a first reading that stay as they
        were (their two steps are found again and paired first)."""
        points = [(s.ts, s.residual) for s in analysed if s.residual is not None]
        held: list[float] = []  # samples set aside: their solar production was in doubt (#86)
        every_step, echoes, window_s, read, read_from = _detect(analysed, config, held)
        # the low steps of the adaptive threshold (#88) are kept apart: what
        # follows sees the steps of the fixed thresholds, as without the option
        steps = [s for s in every_step if not s.low]
        known = resolve_known(histories, config, steps, points, end, since)
        sessions = find_cycling_sessions(steps)
        in_period = [p for p in points if start <= p[0] < end]
        base_est = base_load(_minute_means(in_period))
        pairs = _paired(steps, kept, read, points, base_est, known)
        paired = list(pairs)
        sessions, pairs = group_bursts(sessions, pairs)  # a thermostat's bursts: one cycling use (#87)
        uses = sessions + pairs
        # the cycles' view: the day's curve and uses, going on after midnight
        # when the hours after it are given (#131)
        view, seen, switched, level, low = points, uses, known, read, None
        if ahead and any(ahead.values()):
            interval = meter_interval([t for t, _ in read])
            view, seen, switched, level, low = _ahead_view(
                histories, ahead, config, base_est, uses, end, interval, taken, kept, since
            )
            if config.keep_ahead:
                after[:] = _ahead_rows(view, switched, end, config.curve_resolution_s)
        candidates = find_cycles(
            view, base_est, seen, switched, start, end, config.cycles, carried=True, read=level
        )
        every = attribute(candidates, seen, templates, config.cycles)
        # then the cycles whose low phases the curve does not show, from their heatings
        skeletons = find_skeletons(
            view, base_est, every, templates, switched, start, end, config.cycles, carried=True, read=level
        )
        every = absorb_cycles(skeletons, every)
        beyond = tail = None
        if seen is not uses:
            tail = (*low, list(every), switched)
            # what explains the hours after the day for the blocks of variable
            # power (#163): the uses that end there, a recognised cycle apart
            mine = {id(a) for a in uses}
            later = [
                a for a in every if id(a) not in mine and a.end > end and not getattr(a, "multiphase", False)
            ]
            beyond = (view, later, switched)
            every = own_uses(every, uses, seen, config.cycles)
        # a cycle that began the day before is reported by that day (#131)
        candidates = sorted((c for c in [*candidates, *skeletons] if not c.carried), key=lambda c: c.start)
        return _Stepwise(
            points, held, every_step, echoes, window_s, read, read_from, steps, known, base_est, every,
            candidates, paired, beyond, tail,
        )  # fmt: skip

    result = stepwise()
    trains: list[Activation] = []
    if config.pulse_trains:
        # pulse trains (#134): those the step engine did not resolve are taken
        # off the curve, and the step engine reads what is left
        explained = [s.ts for s in result.every_step if s.explained_by]
        # on the points the detector read: the solar doubt set aside (#86)
        found = find_trains(result.read, config.step_threshold_w, config.pulses, blocked=explained)
        found = unresolved(found, result.every, config.pulses, margin_s=result.window_s)
        if found:
            for train in found:
                for i, w in train.taken.items():
                    ts = result.read[i][0]
                    taken[ts] = taken.get(ts, 0.0) + w
            analysed = _without(samples, taken)
            # nothing changes away from the trains: a pair with no end in one stays
            spans = [(t.start - result.window_s, t.end + result.window_s) for t in found]
            away = [
                a for a in result.paired if not any(a0 <= s.ts <= a1 for s in a.steps for a0, a1 in spans)
            ]
            result = stepwise(away)
            trains = [a for a in (t.activation() for t in found) if a.end > start and a.start < end]
    (
        points,
        held,
        every_step,
        echoes,
        window_s,
        read,
        read_from,
        steps,
        known,
        base_est,
        every,
        candidates,
        _,
        beyond,
        tail,
    ) = result
    # the uses found during the runs of an operation-state load (#130): its
    # own are in it, the others are taken out of it
    every, own = settle_known(config, known, points, every, end)
    # the pulse trains are uses and signatures; ``every`` stays what the curve
    # read by the step engine holds
    acts = [*(a for a in every if a.end > start and a.start < end), *trains]
    signatures = cluster(acts, local_hour=local_hour)
    adaptive = {}
    reactive: Reactive | None = None
    if config.adaptive_threshold:
        # the reactive step of each step (#112): only with a sensor for it
        reactive = reactive_of(histories, config, analysed)
        if reactive is not None:
            reactive.measure(every_step, window_s, _reactive_hours(analysed, config))
            for a in every:  # a property of the uses made of two steps
                if (
                    len(a.steps) == 2
                    and not a.cycling
                    and same_load(a.steps[:1], a.steps[1:], config.reactive)
                ):
                    a.reactive = reactive_of_use(a.steps[:1], a.steps[1:])
    tracks: list[Track] = []
    small_sigs: list[dict] = []
    known_small: list[Activation] = []
    if config.adaptive_threshold:  # only with the option: the report is unchanged without it
        # first, the low steps a sub-meter or a switched load explains are marked
        explain_low_steps_of(every_step, read, read_from, config, window_s, histories, known, end, since)
        cold_cfg = config.cold_config()
        edges: dict[float, str] = {}
        if cold_cfg is not None:  # cold appliances (#89): only with their own option too
            calm = PvQuiet([(s.ts, s.pv) for s in samples if s.pv is not None]) if config.pv_entity else None
            quiet = Quiet([s.ts for s in every_step if not s.low], calm, cold_cfg.quiet_margin_s)
            tracks = detect_cold(
                every_step, read, quiet, start, end, config.cold_models, cold_cfg, edges, config.reactive
            )
        # then the small uses, from the low steps the cold appliances left (#110)
        taken = {t for t, how in edges.items() if how in config.small.cold_steps}
        watched: list[dict] = []
        late = None
        if tail is not None:
            # the hours after the day, for the long small uses on at its end (#220)
            last = max((s.ts for s in every_step), default=since)
            late = (*_late_view(tail, config, start, since, last), end)
        small = small_uses(
            every_step, read, read_from, config, base_est, window_s, acts=every, known=known,
            tracks=tracks, taken=taken, explained=True, watched=watched, late=late,
        )  # fmt: skip
        small = [a for a in small if a.end > start and a.start < end]
        for a in small:
            # a long one that began the day before is that day's use (#220): here, its energy only
            a.carried = small_carried(a, start, config.cycles.lookahead_s, config.small)
        # the long ones of a signature the registry knows are activations
        known_small = [a for a in small if a.small and _small_model(a, config)]
        small_sigs = _small_signatures(known_small, config, local_hour)
        acts = [*acts, *known_small]
        adaptive = {"small_uses": [_small_use(a) for a in small if a.signature is None]}
        if config.taught_watch:  # only while a plug teaches (#80)
            for w in watched:
                if w["detections"] is not None:
                    w["detections"] = [d for d in w["detections"] if d["end"] > start and d["start"] < end]
            adaptive["taught"] = watched
        if cold_cfg is not None:
            adaptive["cold"] = [track_dict(t, start, end) for t in tracks]

    if config.variable_blocks or config.variable_models:
        # blocks of variable power (#109): from what is left, last
        vcfg = config.variable

        def found_blocks(uses: list[Activation], after: list[Activation] | None = None) -> list[Activation]:
            # with the hours after the day, a block running at midnight is
            # found whole (#163); ``after``: the uses of those hours
            more = beyond if after is None or not beyond else (beyond[0], after, beyond[2])
            return find_blocks(
                points, config.step_threshold_w, explained=[*uses, *known_small, *tracks], known=known,
                start=start, end=end, config=vcfg, base_w=base_est, ahead=more,
            )  # fmt: skip

        def blocks_of(uses: list[Activation], named: list[Activation]) -> list[Activation]:
            found = found_blocks(uses)
            if config.variable_blocks:
                return found
            # only the named ones (measured again, a block is where a named one was)
            return [
                b
                for b in found
                if of_model(b, config.variable_models, vcfg)
                or any(b.start < n.end and n.start < b.end for n in named)
            ]

        models, others = config.variable_models, config.variable_others
        later = beyond[1] if beyond else []
        blocks = blocks_of(every, [])
        named: list[Activation] = []
        if models and vcfg.claim_first:
            # a named appliance claims first (#133): the uses the pairing
            # made of its runs, where the blocks found after it are pieces
            claimed = claim(found_blocks, blocks, every, later, models, vcfg, others)
            if claimed:
                # a block is kept where a named one or a claimed use was
                named = [*blocks, *(a for a in [*every, *later] if id(a) in claimed)]
                every = [a for a in every if id(a) not in claimed]
                later = [a for a in later if id(a) not in claimed]
                if beyond:
                    beyond = (beyond[0], later, beyond[2])
                blocks = blocks_of(every, named)
                acts = [a for a in acts if id(a) not in claimed]
        # a named variable appliance (#16): the uses its modulation made
        # inside its blocks are its own; measured again without them
        absorbed = absorb(blocks, [*every, *later], models, vcfg, others)
        if absorbed:
            every = [a for a in every if id(a) not in absorbed]
            if beyond:  # and those it made after midnight
                beyond = (beyond[0], [a for a in later if id(a) not in absorbed], beyond[2])
            named = [*named, *(b for b in blocks if of_model(b, models, vcfg))]
            blocks = blocks_of(every, named)
            acts = [a for a in acts if id(a) not in absorbed]
        if named:  # some uses left: the daily signatures without them
            stepped = [a for a in acts if a not in known_small]
            signatures = cluster(stepped, local_hour=local_hour)
            acts = [*stepped, *known_small]
        signatures += cluster(blocks, local_hour=local_hour, variable_tol=vcfg.power_tol)
        signatures.sort(key=lambda s: -s.energy_kwh)
        acts = [*acts, *blocks]

    # the cold appliances take their energy in the curve as the signatures do
    curve, totals, devices = _curve(samples, config, known, [*acts, *tracks], start, end)
    houses = [s.house for s in samples if start <= s.ts < end and s.house is not None]
    max_house = max(houses) if houses else None
    threshold = peak_threshold(config, max_house)
    detect = config.peak_relative * max_house if max_house is not None else None
    peaks = _peaks(samples, config, known, acts, start, end, detect)
    for p in peaks:
        p["notable"] = threshold is not None and p["house_w"] >= threshold

    in_period = [s for s in samples if start <= s.ts < end]
    pv_unknown_s = 0.0
    for a, b in pairwise(in_period):
        if a.pv is None:
            pv_unknown_s += min(b.ts - a.ts, 300)
    gaps = [b.ts - a.ts for a, b in pairwise(in_period)]
    solar = {}
    if config.pv_entity:  # only with a solar meter: the report is unchanged without one
        interval = solar_interval(pv or [], start, end, solar_doubt_limit(config.step_threshold_w))
        solar = {
            "solar_interval_s": round(interval, 1) if interval is not None else None,
            "solar_held": sum(1 for t in held if start <= t < end),
        }

    return {
        "version": REPORT_VERSION,
        "start": start,
        "end": end,
        "generated_at": time.time(),
        "energy_kwh": totals,
        "max_house_w": round(max_house) if max_house is not None else None,
        "peak_threshold_w": round(threshold) if threshold is not None else None,
        "curve": curve,
        # the sub-meters one by one (#64); ``power`` in buckets of the curve
        "curve_step_s": config.curve_resolution_s,
        "submeters": devices,
        "peaks": peaks,
        "signatures": [s.to_dict() for s in signatures]
        + small_sigs
        + [_cold_signature(t, start, end, local_hour) for t in tracks],
        "known_loads": [
            {
                "name": k.name,
                "entity_id": k.entity_id,
                "power_w": round(k.power_w),
                "transitions": k.transitions,
                "matched": k.matched,
                "on_states": list(k.on_states),
                "inverted": k.inverted,
                "on_s": round(sum(max(0, min(b, end) - max(a, start)) for a, b in k.intervals)),
                **(
                    {
                        "mode": k.mode,
                        "runs": len(k.intervals),
                        # when it ran: what tells whether a signature of its
                        # power is its own (#210, ``registry.known_runs``)
                        "intervals": [[round(a), round(b)] for a, b in k.intervals],
                    }
                    if k.mode in PROFILED
                    else {}
                ),
            }
            for k in known
        ],
        "activations": [_activation(a) for a in acts],
        # the uses that are an operation-state load's own (#130): in its energy, not activations
        **(
            {
                "own_uses": [
                    {**_activation(u), "load": k.entity_id}
                    for k, u in sorted(own, key=lambda x: x[1].start)
                    if u.end > start and u.start < end
                ]
            }
            if own
            else {}
        ),
        **adaptive,
        **({"ahead": after} if config.keep_ahead else {}),
        "cycles": [c.to_dict() for c in candidates],
        "quality": {
            "samples": len(in_period),
            # without the steps the sub-meters' reports left (#85)
            "steps": sum(1 for s in steps if start <= s.ts < end)
            - sum(1 for t, _ in (echoes.explained if echoes else ()) if start <= t < end),
            "submeters": submeter_quality(config, echoes, series, window_s, start, end),
            "pv_unknown_s": round(pv_unknown_s),
            "max_gap_s": round(max(gaps)) if gaps else None,
            **solar,
            **(
                {"low_steps": sum(1 for s in every_step if s.low and start <= s.ts < end)}
                if config.adaptive_threshold
                else {}
            ),
            **({"reactive": _reactive_quality(reactive, every_step, start, end)} if reactive else {}),
            "meters": meter_quality(samples, pv if config.pv_entity else None, start, end, config.noise),
            "compute_s": round(time.perf_counter() - t0, 2),
        },
    }


def _cold_signature(track: Track, start: float, end: float, local_hour: Callable[[float], int]) -> dict:
    """A cold appliance (#89) among the day's signatures: kind ``cold``,
    one use per run, ``energy_kwh`` with the estimated part
    (``estimated_kwh``) of the hours it could not be followed in."""
    m = track.model
    runs = [c for c in track.cycles if c[1] > start and c[0] < end]
    hours = [0] * 24
    for a, _, _ in runs:
        hours[local_hour(a) % 24] += 1
    return {
        "id": track.signature,
        "kind": "cold",
        "band": "cold",
        "power_w": round(m.power_w),
        "count": len(runs),
        "duration_s": round(m.on_s[0]),
        "energy_kwh": round(track.overlap_energy_wh(start, end) / 1000, 3),
        "estimated_kwh": round(track.overlap_energy_wh(start, end, estimated=True) / 1000, 3),
        "hours": hours,
        "on_s": round(m.on_s[0], 1),
        "period_s": round(m.period_s, 1),
        "duty": round(m.duty, 2),
        "examples": [a for a, _, how in runs if how == "detected"][:3],
    }


def reactive_of(histories: dict, config: AnalysisConfig, samples: list) -> Reactive | None:
    """The reactive power of the grid meter at each sample (#112), from the
    sensor the configuration names; None without one."""

    def series(entity):
        return scaled(parse_numeric(histories.get(entity, [])), config.scales.get(entity, 1.0))

    source = (
        REACTIVE_POWER if config.reactive_entities else POWER_FACTOR if config.power_factor_entity else None
    )
    if source and config.house_entity:
        # the sensor is the grid meter's, the steps are the house meter's
        # (#97): with a battery or an inverter between the two, a step of the
        # house is not a step of the grid, and the two meters do not report
        # together. No reactive step is better than a wrong one
        return Reactive(source, cfg=config.reactive, reason="house_meter")
    if config.reactive_entities:
        return from_reactive_power(
            [s.ts for s in samples],
            sum_series([series(e) for e in config.reactive_entities]),
            config.reactive,
        )
    if not config.power_factor_entity:
        return None
    if config.extra_grid_entities:
        # one power factor says nothing about the sum of several meters
        return Reactive(POWER_FACTOR, cfg=config.reactive, reason="several_grid_meters")
    return from_power_factor(
        [(s.ts, s.grid) for s in samples],
        parse_numeric(histories.get(config.power_factor_entity, [])),
        config.reactive,
    )


def _reactive_hours(samples: list, config: AnalysisConfig) -> Callable[[float], bool] | None:
    """Where a reactive step may be measured (:mod:`.reactive`): with a
    solar meter, where the panels produce nothing, and with ``solar_hours``
    where their production is steady too. None: everywhere."""
    if not config.pv_entity:
        return None
    pv = [(s.ts, s.pv) for s in samples if s.pv is not None]
    night = PvQuiet(pv)
    if not config.reactive.solar_hours:
        return night
    sun = Steady(pv, config.reactive)
    return lambda ts: night(ts) or sun(ts)


def _reactive_quality(reactive: Reactive, steps: list[Step], start: float, end: float) -> dict:
    """What the reactive power gave on the period: its source, whether it
    could be used, and how many steps got a reactive step."""
    day = [s for s in steps if start <= s.ts < end]
    out = {"source": reactive.source, "usable": reactive.usable}
    if reactive.reason:
        out["reason"] = reactive.reason
    if reactive.resolution is not None:
        out["resolution"] = round(reactive.resolution, 6)
    if reactive.sign is not None:
        # a power factor: what told (or did not tell) that its sign is the reactive power's
        out["sign_readings"], out["sign_against"] = reactive.sign
    if reactive.usable:
        out["steps"] = sum(1 for s in day if s.reactive is not None)
        out["low_steps"] = sum(1 for s in day if s.low and s.reactive is not None)
    return out


def _small_model(a: Activation, config: AnalysisConfig):
    """The known signature a long small use is of (its power, and its
    reactive power when both have one); for a use of a taught appliance
    (#80), the signature whose template found it."""
    if a.taught:
        return next((m for m in config.small_models if m.get("id") == a.taught), None)
    return model_of(a.power_w, config.small_models, config.small, a.reactive, config.reactive)


def _small_signatures(uses: list[Activation], config: AnalysisConfig, local_hour) -> list[dict]:
    """The long small uses of the signatures the registry knows (#110), as
    daily signatures of kind ``small``: one per known signature, named
    after its power (``small-90w``). Sets ``signature`` on the uses."""
    groups: dict[str, list[Activation]] = {}
    models: dict[str, dict] = {}
    for a in uses:
        m = _small_model(a, config)
        key = str(m.get("id") or m["power_w"])
        groups.setdefault(key, []).append(a)
        models[key] = m
    out = []
    used: dict[str, int] = {}
    for key, members in sorted(groups.items(), key=lambda g: -sum(a.energy_kwh for a in g[1])):
        sid = small_id(float(models[key]["power_w"]))
        n = used.get(sid, 0)
        used[sid] = n + 1
        if n:
            sid = f"{sid}-{n + 1}"
        sig = Signature(
            id=sid,
            kind=SMALL_GROUP[0],
            band=SMALL_GROUP[1],
            power_w=statistics.median(a.power_w for a in members),
            count=len(members),
            duration_s=statistics.median(a.duration_s for a in members),
            energy_kwh=sum(a.energy_kwh for a in members),
        )
        for a in members:
            sig.hours[local_hour(a.start) % 24] += 1
            a.signature = sid
        sig.examples = [a.start for a in sorted(members, key=lambda a: -a.energy_kwh)[:3]]
        out.append(sig.to_dict())
    return out


def _small_use(a: Activation) -> dict:
    """A small use (#88): one use under the fixed thresholds, with the size
    of its two steps (a compressor starts higher than it stops). A long one
    (#110) says so, with how it was found (``how``) and each of its ends
    (``on``, ``off``: ``detected`` or ``level``): the size of an end the
    level gave is the size of the step that was seen."""
    on_w, off_w = a.sizes or (abs(a.steps[0].delta), abs(a.steps[-1].delta))
    out = {
        "start": a.start,
        "end": a.end,
        "power_w": round(a.power_w),
        "on_w": round(on_w),
        "off_w": round(off_w),
    }
    if a.small:
        out.update({"long": True, "how": small_how(a), "on": a.ends[0], "off": a.ends[1]})
        if a.carried:  # it began the day before, which lists it (#220)
            out["carried"] = True
    if a.reactive is not None:
        out["reactive_var"] = round(a.reactive, 1)  # #112: only when measured
    return out


def _activation(a) -> dict:
    out = {
        "start": a.start,
        "end": a.end,
        "power_w": round(a.power_w),
        "cycling": a.cycling,
        "duty": a.duty,
        "on_s": a.on_s,
        "period_s": a.period_s,
        "signature": a.signature,
    }
    if getattr(a, "reactive", None) is not None:
        out["reactive_var"] = round(a.reactive, 1)  # #112: only when measured
    if getattr(a, "small", False):
        # a long small use of a known signature (#110), and how it was found
        out.update({"small": True, "how": small_how(a), "on": a.ends[0], "off": a.ends[1]})
        if a.taught:  # ... by the template of a taught appliance (#80): its registry id
            out["taught"] = a.taught
        if a.carried:  # it began the day before, which reports it (#220): here, its energy only
            out["carried"] = True
    if getattr(a, "pulses", False):
        # a pulse train (#134): read on the readings, not from steps
        out["pulses"] = True
    if getattr(a, "blocks", None):
        # a burst series (#87): when it was on, the bursts closer than the
        # session gap as one block
        out["blocks"] = [[round(b0), round(b1)] for b0, b1 in a.blocks]
    if getattr(a, "multiphase", False):
        # a recognised cycle (#26): power_w is its mean power
        out["multiphase"] = True
        out["phases"] = [p.to_dict() for p in a.phases]
    if getattr(a, "variable", False):
        # a block of variable power (#109): power_w is its high level, duty
        # its mean over it; what was left before it, and its highest minute
        out.update({"variable": True, "level_w": round(a.level_w), "max_w": round(a.max_w)})
        if getattr(a, "carried", False):
            # it began the day before, which reports it (#163): here, its energy only
            out["carried"] = True
    return out


def encode_changes(
    values: list[tuple[int, float]],
    limit: int = SUBMETER_POINTS,
    tolerances: tuple[tuple[float, float], ...] = SUBMETER_TOLERANCES,
) -> list[list[int]]:
    """The power of one device, ``[(bucket, W)]`` in time order, as its
    changes ``[[bucket, W]]``: the power holds until the next entry, and is 0
    before the first. A change smaller than the tolerance is not kept (a
    standby that flickers by a watt is one entry), switching on and off
    always is. The tolerance is widened until at most ``limit`` entries are
    left; a device that still has more (it switches all day) gets the means
    of ``limit`` equal slices of the day instead."""

    def encode(points: list[tuple[int, float]], abs_w: float, rel: float) -> list[list[int]]:
        out: list[list[int]] = []
        last = 0
        for k, v in points:
            w = round(v) if v >= 0.5 else 0
            if w == last:
                continue
            if (w == 0) != (last == 0) or abs(w - last) > max(abs_w, rel * max(w, last)):
                out.append([k, w])
                last = w
        return out

    for abs_w, rel in tolerances:
        out = encode(values, abs_w, rel)
        if len(out) <= limit:
            return out
    if not values:
        return []
    first, last = values[0][0], values[-1][0]
    width = max(-(-(last - first + 1) // limit), 1)
    slices: dict[int, list[float]] = {}
    for k, v in values:
        slices.setdefault((k - first) // width, []).append(v)
    means = [(first + i * width, _mean(group)) for i, group in sorted(slices.items())]
    return encode(means, 0.0, 0.0)


def running_power(levels: list[tuple[float, float]]) -> float | None:
    """The power of a device while it runs, from ``(W, energy)`` pairs: the
    power at which it uses half of its energy, its standby apart (what it
    draws under :data:`SUBMETER_STANDBY_SHARE` of its highest power). A short
    peak does not count (it uses little); None when it drew nothing."""
    levels = [(w, e) for w, e in levels if w > 0 and e > 0]
    if not levels:
        return None
    floor = SUBMETER_STANDBY_SHARE * max(w for w, _ in levels)
    levels = sorted(x for x in levels if x[0] >= floor)
    total = sum(e for _, e in levels)
    acc = 0.0
    for w, e in levels:
        acc += e
        if acc >= total / 2:
            return w
    return levels[-1][0]


def submeter_profile(means: list[tuple[int, float]], res: float) -> dict:
    """The compact profile of a sub-meter's day (#162), kept by the day
    summaries when the per-minute ``power`` is not: ``running_w``, its power
    while it runs (:func:`running_power` over its per-bucket powers, at full
    resolution, whatever :func:`encode_changes` had to drop), and ``on_s``,
    how long it ran (its buckets above standby). ``running_w`` None: it drew
    nothing."""
    values = [v for _, v in means if v >= 0.5]
    running = running_power([(v, v) for v in values])
    if running is None:
        return {"running_w": None, "on_s": 0}
    floor = SUBMETER_STANDBY_SHARE * max(values)
    return {"running_w": round(running), "on_s": round(sum(1 for v in values if v >= floor) * res)}


def _submeter_detail(config, rows: list[tuple[int, list]], res: float) -> list[dict]:
    """Each sub-meter's own part of the curve (#64): its energy over the
    buckets of the curve (``rows``: bucket index and samples), the changes
    of its per-bucket power (:func:`encode_changes`) and its compact profile
    (:func:`submeter_profile`, #162). Only those that drew something; the
    curve's ``submetered`` and ``estimated`` are their sums."""
    out = []
    for i, m in enumerate(config.submeters):
        means = [(k, _mean([s.subs[i] for s in group if i < len(s.subs)])) for k, group in rows]
        energy = sum(v for _, v in means) * res / 3600 / 1000
        power = encode_changes(means)
        if not power and energy < 0.0005:
            continue
        out.append(
            {
                "entity_id": m.entity_id,
                "name": m.name,
                "estimated": bool(m.estimated),
                "energy_kwh": round(energy, 3),
                "power": power,
                **submeter_profile(means, res),
            }
        )
    return out


def _curve(samples, config, known, acts, start, end):
    """Per-bucket stacked breakdown of the house load, the totals, and the
    per-device detail of the sub-meters (:func:`_submeter_detail`).

    Measured parts (sub-meters) are kept as measured; estimated parts (known
    loads, signatures) are scaled down if they explain more than what is left;
    the base load is a low percentile of the unmetered load.
    """
    res = config.curve_resolution_s
    buckets: dict[int, list] = {}
    for s in samples:
        if start <= s.ts < end:
            buckets.setdefault(int((s.ts - start) // res), []).append(s)

    rows = []
    kept: list[tuple[int, list]] = []  # the buckets that make a row
    for k in sorted(buckets):
        b0 = start + k * res
        b1 = b0 + res
        group = buckets[k]
        houses = [s.house for s in group if s.house is not None]
        if not houses:
            continue
        kept.append((k, group))
        house = _mean(houses)
        row = {
            "t": b0,
            "house": round(house),
            "grid": round(_mean([s.grid for s in group])),
            "pv": round(_mean([s.pv for s in group if s.pv is not None])),
            "submetered": round(_mean([s.submetered for s in group])),
            # the part of ``submetered`` that is estimated, not measured
            "estimated": round(_mean([s.estimated for s in group])),
            "known": {},
            "signatures": {},
        }
        for kl in known:
            p = kl.energy_ws(b0, b1) / res
            if p > 0:
                row["known"][kl.name] = p
        for a in acts:
            e = a.overlap_energy_wh(b0, b1)
            if e > 0:
                key = a.signature or "?"
                row["signatures"][key] = row["signatures"].get(key, 0.0) + e * 3600 / res
        row["_room"] = max(house - row["submetered"], 0.0)
        rows.append(row)

    base = base_load([r["_room"] for r in rows])
    totals = {
        "house": 0.0,
        "grid_import": 0.0,
        "grid_export": 0.0,
        "pv": 0.0,
        "submetered": 0.0,
        "estimated": 0.0,
        "base": 0.0,
        "other": 0.0,
        "known": {},
        "signatures": {},
    }
    h = res / 3600 / 1000
    for row in rows:
        room = row.pop("_room")
        row["base"] = min(base, room)
        avail = room - row["base"]
        # never explain more than what is left; switch-backed loads first
        k_sum = sum(row["known"].values())
        if k_sum > avail:
            f = avail / k_sum if k_sum else 0.0
            row["known"] = {n: v * f for n, v in row["known"].items()}
            k_sum = avail
        s_sum = sum(row["signatures"].values())
        left = avail - k_sum
        if s_sum > left:
            f = left / s_sum if s_sum else 0.0
            row["signatures"] = {n: v * f for n, v in row["signatures"].items()}
            s_sum = left
        row["other"] = round(max(avail - k_sum - s_sum, 0.0))
        row["base"] = round(row["base"])
        row["known"] = {n: round(v) for n, v in row["known"].items() if v >= 0.5}
        row["signatures"] = {n: round(v) for n, v in row["signatures"].items() if v >= 0.5}
        totals["house"] += row["house"] * h
        totals["grid_import"] += max(row["grid"], 0) * h
        totals["grid_export"] += max(-row["grid"], 0) * h
        totals["pv"] += row["pv"] * h
        totals["submetered"] += row["submetered"] * h
        totals["estimated"] += row["estimated"] * h
        totals["base"] += row["base"] * h
        totals["other"] += row["other"] * h
        for n, v in row["known"].items():
            totals["known"][n] = totals["known"].get(n, 0.0) + v * h
        for n, v in row["signatures"].items():
            totals["signatures"][n] = totals["signatures"].get(n, 0.0) + v * h

    def rnd(x):
        return {k: rnd(v) for k, v in x.items()} if isinstance(x, dict) else round(x, 3)

    totals = rnd(totals)
    totals["base_w"] = round(base)
    return rows, totals, _submeter_detail(config, kept, res)


def peak_threshold(config: AnalysisConfig, period_max_w: float | None) -> float | None:
    """Threshold of the notable peaks: the fixed one, else ``peak_relative``
    x the highest of the period's maximum and the reference of the previous
    days."""
    if config.peak_threshold_w is not None:
        return config.peak_threshold_w
    ref = max((x for x in (period_max_w, config.peak_reference_w) if x is not None), default=None)
    return None if ref is None else config.peak_relative * ref


def _peak_devices(config, sample, estimated: bool) -> list[dict]:
    """The sub-meters (measured ones, or estimated ones) that count at
    ``sample``: those drawing :data:`PEAK_DEVICE_SHARE` of their total or
    more, the :data:`PEAK_DEVICES` largest first."""
    mine = [
        (c, v) for c, v in zip(config.submeters, sample.subs, strict=False) if bool(c.estimated) == estimated
    ]
    floor = max(PEAK_DEVICE_SHARE * sum(v for _, v in mine), 0.5)
    found = [{"entity_id": c.entity_id, "name": c.name, "power_w": round(v)} for c, v in mine if v >= floor]
    found.sort(key=lambda d: -d["power_w"])
    return found[:PEAK_DEVICES]


def _peaks(samples, config, known, acts, start, end, threshold):
    """Episodes above ``threshold`` (the top ``config.top_peaks``), with what
    was running at the maximum.

    The parts are capped as :func:`_curve` caps the totals (#107): the
    sub-meters as measured, then the known loads, then the signatures, each
    scaled down to what the house has left at that instant (``scaled_from_w``:
    the power before), so ``unexplained_w`` is never negative."""
    period = [s for s in samples if start <= s.ts < end and s.house is not None]
    if not period or threshold is None:
        return []
    episodes = []
    cur = None
    for s in period:
        if s.house >= threshold:
            if cur and s.ts - cur["end"] <= 120:
                cur["end"] = s.ts
                if s.house > cur["max"].house:
                    cur["max"] = s
            else:
                cur = {"start": s.ts, "end": s.ts, "max": s}
                episodes.append(cur)
    episodes.sort(key=lambda e: -e["max"].house)

    out = []
    for e in episodes[: config.top_peaks]:
        m = e["max"]
        parts = []
        measured = m.submetered - m.estimated
        if measured > 0.5:
            parts.append({"kind": "submetered", "name": "submetered", "power_w": round(measured)})
        if m.estimated > 0.5:
            parts.append({"kind": "estimated", "name": "estimated", "power_w": round(m.estimated)})
        for part in parts:
            # which devices (#64): the largest, the part stays their total
            devices = _peak_devices(config, m, part["kind"] == "estimated")
            if devices:
                part["devices"] = devices
        loads = [({"kind": "known", "name": kl.name}, kl.power_at(m.ts)) for kl in known]
        uses = [
            ({"kind": "signature", "name": a.signature or "?", "since": a.start}, a.power_at(m.ts))
            for a in acts
        ]
        # never explain more than what is left; switch-backed loads first
        left = max(m.house - m.submetered, 0.0)
        for group in (loads, uses):
            group = [(part, p) for part, p in group if p > 0]
            total = sum(p for _, p in group)
            f = min(1.0, left / total) if total else 1.0
            for part, p in group:
                part["power_w"] = round(p * f)
                if f < 1.0:
                    part["scaled_from_w"] = round(p)
                if part["power_w"] > 0:  # nothing left for it: not listed
                    parts.append(part)
            left -= total * f
        explained = sum(p["power_w"] for p in parts)
        out.append(
            {
                "start": e["start"],
                "end": e["end"],
                "max_ts": m.ts,
                "house_w": round(m.house),
                "grid_w": round(m.grid),
                "pv_w": round(m.pv or 0),
                "parts": parts,
                "unexplained_w": max(round(m.house - explained), 0),
            }
        )
    return out
