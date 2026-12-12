"""Learning an appliance from a measured device (#14).

The user marks a power sensor (a temporary smart plug, an appliance's own
meter) as the **teacher** of an appliance (``appliances.py``). While it
teaches:

- the analysis does not subtract it, so the appliance stays in the
  whole-house curve exactly as it will be once the plug is gone;
- each analysed day keeps the sensor's runs (:func:`day_truth`) in its
  report, under ``ground_truth``: the true uses of the appliance that day,
  and the periods the sensor reported.

From the stored days, :func:`status` learns the appliance's signature
(:func:`nilm_core.groundtruth.learn`), finds the registry signature it is
(:func:`resolve`) and measures how well the curve-based recognition finds
the true uses (:func:`nilm_core.groundtruth.evaluate`). :func:`apply` gives
the signature to link to the appliance, created as an expected signature
when the registry has none yet. That one is **held** (#210): the first
cluster that forms at its power later may be other appliances', so a cluster
takes it only when its uses are shown to be the appliance's, with the same
test, against the runs the stored days know (``nilm_core.registry``: the
learning days' ground truth stays in the day summaries after the plug is
gone, and an operation state still followed keeps giving its runs).

**Its own signature** (#207). The registry signature nearest the learned
power may have been made by other appliances of that power. It is the
appliance's only when the learning days show it (:func:`judge`): the curve
found a use of the appliance with it, and its uses outside the appliance's
runs do not outnumber those inside. Otherwise the status says why
(``blocked``) and :func:`apply` refuses (``shared``, ``not_validated``): the
signature stays unnamed in the review, the appliance keeps its sensor. A
device whose meter is subtracted (the self-test) never reached the
registry: it is looked for as the signature its own runs make
(:func:`own_signature`).

A **connected appliance** (#79) teaches the same way without a power
sensor: its teacher is its operation state (``mode: "state"``, the states in
which it runs, and optionally its phase state, programme state and energy
counter). Nothing is hidden from the analysis (the appliance is in the curve
already); each day keeps its runs measured from the house curve
(:func:`day_state_truth`), and the learning, resolution and evaluation are
those of a measured device. A multi-phase appliance whose programme state is
recorded learns one template per programme (:func:`program_signatures`).

A **small appliance** (#80, with the adaptive threshold): one under the
smallest step tracked that the curve can still show. Its steps are low
steps, and it is a long small use (:mod:`nilm_core.small`): blind, the
curve cannot tell it from the other loads of its power. So what is learned
is what the **house curve** shows at the times the plug gives
(:mod:`nilm_core.taught`), day after day:

- each analysed day keeps, next to each run of the plug, what the curve
  showed of it (``house``: its on-edge and off-edge, their reactive power,
  the level) and what the template learned from the days **before** would
  have found that day (``detections``; a rehearsal that changes nothing in
  the analysis). :func:`watch_of` prepares it, :func:`attach` stores it;
- :func:`small_status` learns the template from all the days and scores the
  rehearsals against the plug: each day is judged with a template that had
  not seen it. A use is found when one detection is that use (each covers
  half of the other); a detection is right when the plug's runs cover half
  of it. The energy of the detections is split in what lies inside the
  plug's runs and what lies outside;
- *Finish* (:func:`apply`) is refused until that score passes a bar
  (:data:`SMALL_BAR`); then the appliance gets a signature of kind
  ``small`` of its own, with the template, searched for specifically from
  the next analysis. Under the bar the plug is better kept as a sub-meter.

Pure (no I/O, no clock): the caller passes the summaries, the registry and
``now``.
"""

from __future__ import annotations

import copy
import math
import statistics
from collections.abc import Mapping, Sequence

from nilm_core import cycles as mp
from nilm_core import small as sm
from nilm_core import taught as tg
from nilm_core.groundtruth import (
    MULTIPHASE,
    OWN_MIN_FOUND,  # noqa: F401  (the bars of ``judge``, re-exported)
    OWN_MIN_OTHERS,  # noqa: F401
    SHARED,
    STEADY,
    UNPROVEN,
    GroundTruthConfig,
    Learned,
    Run,
    detections,
    evaluate,
    learn,
    merge_evaluations,
    own_verdict,
    runs_of,
    state_runs,
    truth_intervals,
)
from nilm_core.registry import (
    Matcher,
    RegistryConfig,
    expected_signature,
    is_taught,
    nearest_signature,
)

GROUND_TRUTH_KEY = "ground_truth"
STATE = "state"  # a connected appliance's teacher: its operation state


# a small appliance (#80) may be tracked from the curve once the rehearsals of
# its template found this share of the plug's uses, with this share of right
# detections, over at least this many uses. Precision first: a wrong use puts
# another load's energy on the appliance, a missed one only leaves some of
# its own in the rest; and under five uses a rate says nothing (as the
# self-test's ``MIN_USES``)
SMALL_BAR = {"min_uses": 5, "recall": 0.7, "precision": 0.8}
# a connected appliance (#79) learns from its operation state by itself
# (#142), measured on the house curve with its neighbours in it: what it
# learned may be tracked from the curve once the curve found that many of its
# uses with it (one use found may be a neighbour's)
STATE_MIN_FOUND = 2
# what such an appliance learned tells which uses inside its runs are its own
# (#130) once that many of its runs agree (one run may hold a neighbour's use)
ENVELOPE_MIN_USES = 2
# the states of a small appliance's learning
LEARNING, READY, UNRELIABLE, UNSEEN = "learning", "ready", "unreliable", "unseen"


class TeachingError(ValueError):
    """The learned signature cannot be linked. ``code``: ``not_learned`` (no
    use seen yet), ``not_recognisable`` (below the step threshold: the curve
    cannot show it), ``not_validated`` (a small appliance whose targeted
    detection is not good enough yet, #80; a signature of the registry not
    shown to be the appliance's yet, #207), ``shared`` (the signature of its
    power is mostly other appliances', #207, ``signature_id``) or
    ``conflict`` (it belongs to another appliance, ``signature_id``)."""

    def __init__(self, code: str, message: str, signature_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.signature_id = signature_id


def day_truth(
    key: str,
    entity_id: str,
    points: Sequence[tuple[float, float | None]],
    start: float,
    end: float,
    config: GroundTruthConfig | None = None,
) -> dict:
    """The ground truth of one appliance on one day, as stored in the report."""
    runs, covered = runs_of(points, start, end, config)
    return {
        "key": key,
        "entity_id": entity_id,
        "runs": [r.to_dict() for r in runs],
        "covered": [[round(a), round(b)] for a, b in covered],
        "covered_s": round(sum(b - a for a, b in covered)),
        "energy_kwh": round(sum(r.energy_kwh for r in runs), 3),
    }


def _other_loads(report: Mapping, own: str | None) -> set:
    """The names of the switched loads of a report, except the one of the
    entity ``own``."""
    return {k.get("name") for k in report.get("known_loads") or [] if k.get("entity_id") != own}


def residual_curve(report: Mapping, own: str | None = None) -> list[tuple[float, float]]:
    """The residual load per curve row of a report: the house without the
    sub-meters and the switched loads, except the one of ``own`` (the entity
    of the appliance measured: its own switched load must stay in)."""
    names = _other_loads(report, own)
    out = []
    for row in report.get("curve") or []:
        try:
            others = sum(float(w) for n, w in (row.get("known") or {}).items() if n in names)
            out.append((float(row["t"]), float(row["house"]) - float(row.get("submetered") or 0.0) - others))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def ahead_curve(
    rows: Sequence[Mapping] | None, report: Mapping, own: str | None = None
) -> list[tuple[float, float]]:
    """The same after the end of the day, from the rows the analysis gives
    back when asked (``AnalysisConfig.keep_ahead``, ``report["ahead"]``: the
    residual load of the hours read after the day and what the switched
    loads draw in them, #142)."""
    names = _other_loads(report, own)
    out = []
    for row in rows or []:
        try:
            others = sum(float(w) for n, w in (row.get("known") or {}).items() if n in names)
            out.append((float(row["t"]), float(row["residual"]) - others))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _numbers(rows: Sequence[tuple[float, str | None]], scale: float = 1.0) -> list[tuple[float, float]]:
    out = []
    for t, v in rows:
        try:
            out.append((float(t), float(v) * scale))
        except (TypeError, ValueError):
            continue
    return out


def day_state_truth(
    key: str,
    teacher: Mapping,
    histories: Mapping[str, Sequence[tuple[float, str | None]]],
    report: Mapping,
    start: float,
    end: float,
    energy_scale: float = 1.0,
    config: GroundTruthConfig | None = None,
    after: Sequence[tuple[float, float]] | None = None,
    until: float | None = None,
) -> dict:
    """The ground truth of a connected appliance on one day (#79): the runs
    of its operation state, measured on the day's curve (``report``), with
    their phases, programme and counted energy. ``energy_scale`` turns the
    counter's unit into kWh.

    ``until`` (#142): the ``histories`` are read up to there, after the end
    of the day, and ``after`` is the residual load of those hours
    (:func:`ahead_curve`, or :func:`residual_curve` of the next day's
    report). A run then belongs to the day it starts in and is measured
    whole (:func:`nilm_core.groundtruth.state_runs`); the truth says so
    (``until``)."""
    entity = teacher["entity_id"]
    on_states = teacher.get("on_states") or ["run"]
    phase = teacher.get("phase_entity")
    program = teacher.get("program_entity")
    counter = teacher.get("energy_entity")
    program_rows = histories.get(program) if program else None
    runs, covered = state_runs(
        histories.get(entity) or [],
        on_states,
        [*residual_curve(report, entity), *(p for p in after or () if p[0] >= end)],
        start,
        end,
        config,
        phases=histories.get(phase) if phase else None,
        programs=program_rows,
        counter=_numbers(histories.get(counter) or [], energy_scale) if counter else None,
        until=until,
    )
    out = {
        "key": key,
        "entity_id": entity,
        "mode": STATE,
        "runs": [r.to_dict() for r in runs],
        "covered": [[round(a), round(b)] for a, b in covered],
        "covered_s": round(sum(b - a for a, b in covered)),
        "energy_kwh": round(sum(r.energy_kwh for r in runs), 3),
    }
    if until is not None:
        out["until"] = round(max(until, end))
    if program:
        # a programme state the recorder does not keep (an excluded domain)
        out["program_recorded"] = any(
            v is not None and str(v) not in ("unavailable", "unknown", "") for _, v in program_rows or []
        )
    return out


def backfill_tag(appliance: Mapping, teacher: Mapping) -> str:
    """What identifies a connected appliance's teaching for the reading of
    its stored days (#142): the appliance and its operation state."""
    return f"{appliance['key']}|{teacher['entity_id']}"


def truth_days(summaries: Mapping[str, Mapping], key: str, entity_id: str) -> dict[str, Mapping]:
    """``{day: ground truth}`` of the stored days taught by this sensor."""
    out = {}
    for day in sorted(summaries):
        for gt in summaries[day].get(GROUND_TRUTH_KEY) or []:
            if gt.get("key") == key and gt.get("entity_id") == entity_id and gt.get("covered_s"):
                out[day] = gt
    return out


def _runs(days: Mapping[str, Mapping]) -> list[Run]:
    """The whole runs of the learning days (one still going on where its
    day's readings stopped teaches nothing, #142)."""
    out = []
    for gt in days.values():
        for r in gt.get("runs") or []:
            try:
                run = Run.from_dict(r)
            except (KeyError, TypeError, ValueError):
                continue
            if not run.cut:
                out.append(run)
    return out


def _phases(sig: Mapping) -> list[mp.Phase]:
    try:
        return [mp.Phase.from_dict(p) for p in sig.get("phases") or []]
    except (KeyError, TypeError, ValueError):
        return []


def resolve(registry: Mapping | None, learned: Learned, config: RegistryConfig | None = None) -> dict | None:
    """The registry signature the learned one is: for a steady or cycling
    one, the signature its uses are matched to (same group, power within the
    tolerance); for a multi-phase one, the nearest template within the
    registry's cycle distance (an expected one without a template yet: by
    its power). None when the registry has none."""
    config = config or RegistryConfig()
    if learned.kind != MULTIPHASE:
        return nearest_signature(registry, learned.kind, learned.band, learned.power_w)
    tol = float((registry or {}).get("power_tol") or config.power_tol)
    best, best_d = None, math.inf
    for sig in (registry or {}).get("signatures") or []:
        if sig.get("kind") != MULTIPHASE:
            continue
        phases = _phases(sig)
        if phases and learned.phases:
            d = mp.distance(learned.phases, phases)
            if d > config.cycle_distance:
                continue
        else:
            power = float(sig.get("power_w") or 0.0)
            if not power or abs(power - learned.power_w) > tol * power:
                continue
            d = config.cycle_distance + abs(power - learned.power_w) / power  # after the templates
        if d < best_d:
            best, best_d = sig, d
    return best


def new_signature(
    registry: Mapping | None, learned: Learned, appliance: Mapping, entity_id: str, now: float
) -> dict:
    """An expected signature built from the learned one (the registry has
    none): labelled with the appliance, so it is kept; a cluster near it
    takes its id (the first one, unless :func:`apply` holds it, #210); a
    multi-phase one has the learned template, so the analysis recognises its
    cycles at once. ``taught`` keeps the teacher: the entity whose runs tell
    later whether a cluster is the appliance's."""
    sig = expected_signature(registry, learned.kind, learned.band, learned.power_w, appliance["name"], now)
    sig["appliance"] = appliance["key"]
    sig["duration_s"] = round(learned.duration_s)
    if learned.kind == "cycling":
        sig.update(on_s=learned.on_s, period_s=learned.period_s, duty=learned.duty)
    if learned.kind == MULTIPHASE:
        sig["phases"] = [p.to_dict() for p in learned.phases]
        sig["cycle_kwh"] = None if learned.cycle_kwh is None else round(learned.cycle_kwh, 3)
    sig["taught"] = {"entity_id": entity_id, "at": now}
    return sig


def _group(kind, band) -> tuple:
    return (kind, "session" if kind == "cycling" else band)


def neighbours(registry: Mapping | None, learned: Learned, key: str | None = None) -> list[dict]:
    """The registry signatures a steady or cycling learned one would be
    merged with (same group, each within the tolerance of the learned
    power), except those of the appliance ``key`` and the taught small
    ones, nearest first (#207)."""
    registry = registry or {}
    if learned.kind == MULTIPHASE:
        return []
    tol = float(registry.get("power_tol") or RegistryConfig.power_tol)
    out = []
    for sig in registry.get("signatures") or []:
        power = float(sig.get("power_w") or 0.0)
        if (
            power <= 0
            or is_taught(sig)
            or (key and sig.get("appliance") == key)
            or _group(sig.get("kind"), sig.get("band")) != _group(learned.kind, learned.band)
        ):
            continue
        if abs(power - learned.power_w) <= tol * min(power, learned.power_w):  # the clustering's merge
            out.append(sig)
    out.sort(key=lambda s: abs(float(s["power_w"]) - learned.power_w))
    return out


def own_signature(
    registry: Mapping | None, learned: Learned, appliance: Mapping, entity_id: str, now: float
) -> tuple[dict, dict, list[dict]]:
    """The signature of a measured device **built from its own runs** (#207),
    for a device the registry never saw (its meter is subtracted): ``(the
    signature, the registry it is evaluated in, its neighbours)``.

    The registry may hold a signature near its power, but other appliances
    made it. The device's own is the expected signature of what was learned
    (:func:`new_signature`), in a copy of the registry where it stands for
    its ``neighbours`` (the signatures the clustering would merge it with,
    :func:`neighbours`): a use of that power is matched to it, as it would
    be in a house where the device has no meter. ``registry`` is not
    modified."""
    near = neighbours(registry, learned, appliance.get("key"))
    gone = {s["id"] for s in near}
    reg = copy.deepcopy(dict(registry or {}))
    reg["signatures"] = [s for s in reg.get("signatures") or [] if s.get("id") not in gone]
    sig = new_signature(reg, learned, appliance, entity_id, now)
    reg["signatures"].append(sig)
    return sig, reg, near


def judge(sig: Mapping, key: str, evaluation: Mapping | None, linked: bool = False) -> str | None:
    """Why the registry signature ``sig`` a taught appliance resolves to is
    not (yet) its own (#207), None when it is. The registry gives the
    signature of its group nearest its power, and other appliances of that
    power may have made it; ``evaluation`` is what the learning days
    measured of it against the appliance's runs.

    - its own already (``appliance``, or ``linked`` by the user), or a
      multi-phase one (a template is a shape, not a power): None;
    - ``shared``: at least :data:`OWN_MIN_OTHERS` of its uses are outside
      the appliance's runs and they outnumber those inside: it is mostly
      other appliances', and the curve does not tell them apart;
    - ``unproven``: the curve found none of the appliance's uses with it
      (:data:`OWN_MIN_FOUND`): nothing shows yet that it is the
      appliance's."""
    if linked or sig.get("appliance") == key or sig.get("kind") == MULTIPHASE:
        return None
    if not (int(sig.get("count") or 0) or sig.get("occurrences")):
        return None  # an expected signature nobody used yet: nothing to take from anyone
    return own_verdict(evaluation)


def owner_of(sig: Mapping | None, key: str) -> str | None:
    """The other appliance that owns this signature, if any."""
    if not sig:
        return None
    owner = sig.get("appliance")
    if owner and owner != key:
        return owner
    if sig.get("label") and not owner:
        return str(sig["label"])  # labelled by another client
    return None


def status(
    appliance: Mapping,
    summaries: Mapping[str, Mapping],
    registry: Mapping | None,
    now: float,
    step_threshold_w: float = 300.0,
    config: RegistryConfig | None = None,
    gt_config: GroundTruthConfig | None = None,
    visible_w: float | None = None,
    adaptive: bool = False,
) -> dict:
    """The learning status of a taught appliance: the days and uses seen,
    the learned signature, the registry signature it is, and the measured
    recognition over the taught days. ``adaptive``: the adaptive threshold
    is on; an appliance under the smallest step tracked that the curve can
    show is then learned as a small appliance (#80, ``small``)."""
    teacher = appliance["teacher"]
    key, entity = appliance["key"], teacher["entity_id"]
    days = truth_days(summaries, key, entity)
    runs = _runs(days)
    learned = learn(runs, step_threshold_w, gt_config, visible_w)
    out: dict = {
        "key": key,
        "name": appliance.get("name"),
        "entity_id": entity,
        "mode": teacher.get("mode") or "power",
        "since": teacher.get("since"),
        "days": len(days),
        "first_day": next(iter(days), None),
        "last_day": next(reversed(days), None) if days else None,
        "uses": len(runs),
        "energy_kwh": round(sum(r.energy_kwh for r in runs), 3),
        "learned": learned.to_dict() if learned else None,
        "signature": None,
        "conflict": None,
        "evaluation": None,
        "per_day": [],
        # why the registry signature near its power is not its own (#207)
        "blocked": None,
    }
    if teacher.get("mode") == STATE:
        out.update(
            on_states=list(teacher.get("on_states") or []),
            phase_entity=teacher.get("phase_entity"),
            energy_entity=teacher.get("energy_entity"),
            program_entity=teacher.get("program_entity"),
            # None: no programme state, or no day says yet
            program_recorded=_program_recorded(days) if teacher.get("program_entity") else None,
            # *Finish* needs that many of its uses found from the curve (#142)
            min_found=STATE_MIN_FOUND,
        )
    if learned is None:
        return out
    if is_small(learned, adaptive):
        small = small_status(days)
        sig = taught_signature(registry, key, entity)
        owner = owner_of(sig, key)
        if owner:
            out["conflict"] = {"id": sig["id"], "appliance": owner}
        linked = {s.get("id") for s in appliance.get("sources") or [] if s.get("type") == "signature"}
        if sig is not None or small["template"] is not None:
            out["signature"] = {
                "id": sig["id"] if sig else small_id(registry, small["template"]["power_w"]),
                "kind": sm.KIND,
                "band": sm.BAND,
                "power_w": sig.get("power_w") if sig else round(small["template"]["power_w"]),
                "label": sig.get("label") if sig else None,
                "in_registry": sig is not None,
                "linked": bool(sig and sig["id"] in linked),
            }
        out["per_day"] = small.pop("per_day")
        out["evaluation"] = small["evaluation"]
        out["small"] = small
        return out
    sig = resolve(registry, learned, config)
    owner = owner_of(sig, key)
    if owner:
        out["conflict"] = {"id": sig["id"], "appliance": owner}
    linked = {s.get("id") for s in appliance.get("sources") or [] if s.get("type") == "signature"}
    if sig is None:
        # not in the registry yet: evaluated as the expected signature it would be
        sig = new_signature(registry, learned, appliance, entity, now)
        reg = copy.deepcopy(dict(registry or {}))
        reg.setdefault("signatures", []).append(sig)
        known = False
    else:
        reg = registry
        known = True
    out["signature"] = {
        "id": sig["id"],
        "kind": sig.get("kind"),
        "band": sig.get("band"),
        "power_w": sig.get("power_w"),
        "label": sig.get("label") if known else None,
        "in_registry": known,
        "linked": sig["id"] in linked,
    }
    out["evaluation"], out["per_day"] = evaluate_days(days, summaries, reg, sig, learned, gt_config)
    if known and not owner:
        # a signature of the registry near its power: its own, or other appliances'? (#207)
        why = judge(sig, key, out["evaluation"], sig["id"] in linked)
        if why:
            out["blocked"] = {"reason": why, "id": sig["id"]}
    return out


def envelope_of(
    appliance: Mapping,
    entity_id: str,
    summaries: Mapping[str, Mapping],
    registry: Mapping | None,
    step_threshold_w: float = 300.0,
) -> dict | None:
    """What the appliance followed by the operation state ``entity_id`` is
    known to draw (#130, :class:`nilm_core.known.Envelope` as a dict), None
    while nothing is known:

    - the registry signatures linked to the appliance (after *Finish*, or
      named by the user): their ids, the template of a multi-phase one, the
      power of the others;
    - while its state teaches (#142): what was learned from its runs so far,
      once :data:`ENVELOPE_MIN_USES` of them agree (the template of a
      multi-phase appliance, the level of a steady or cycling one)."""
    phases: list[dict] = []
    levels: list[float] = []
    linked = {s.get("id") for s in appliance.get("sources") or [] if s.get("type") == "signature"}
    ids = []
    for sig in (registry or {}).get("signatures") or []:
        if sig.get("id") not in linked:
            continue
        ids.append(sig["id"])
        if sig.get("kind") == MULTIPHASE:
            if not phases:
                phases = [p.to_dict() for p in _phases(sig)]
        elif sig.get("kind") in (STEADY, "cycling") and float(sig.get("power_w") or 0.0) > 0:
            levels.append(float(sig["power_w"]))
    teacher = appliance.get("teacher") or {}
    if teacher.get("mode") == STATE and teacher.get("entity_id") == entity_id:
        learned = learn(_runs(truth_days(summaries, appliance["key"], entity_id)), step_threshold_w)
        if learned is not None and learned.uses >= ENVELOPE_MIN_USES:
            if learned.kind == MULTIPHASE:
                phases = phases or [p.to_dict() for p in learned.phases]
            elif learned.power_w > 0:
                levels.append(float(learned.power_w))
    if not (phases or levels or ids):
        return None
    return {"phases": phases, "levels": levels, "signatures": ids}


def _program_recorded(days: Mapping[str, Mapping]) -> bool | None:
    """Whether the programme state was recorded on some learning day."""
    seen = [gt.get("program_recorded") for gt in days.values() if "program_recorded" in gt]
    return any(seen) if seen else None


def evaluate_days(
    days: Mapping[str, Mapping],
    summaries: Mapping[str, Mapping],
    registry: Mapping | None,
    sig: Mapping,
    learned: Learned | None = None,
    gt_config: GroundTruthConfig | None = None,
    real: Mapping[str, Mapping] | None = None,
) -> tuple[dict, list[dict]]:
    """Recognition of ``sig`` (a registry signature) over the days whose
    ground truth is ``days``: the merged evaluation and one per day.

    ``real`` (#207, the self-test): the same days analysed **with the
    device's meter subtracted**. What they give that signature is there
    without the device: other appliances of the same power, counted apart
    (``others``, :func:`nilm_core.groundtruth.evaluate`)."""
    gt_config = gt_config or GroundTruthConfig()
    matcher = Matcher(registry)
    template = None
    if sig.get("kind") == MULTIPHASE:
        template = _phases(sig) or (learned.phases if learned else None)
    per_day = []
    for day, gt in days.items():
        own = gt.get("entity_id") if gt.get("mode") == STATE else None
        found = detections(
            summaries[day],
            sig["id"],
            matcher.match,
            template,
            gt_config.cycles.match_distance,
            # a connected appliance's uses found during its runs are its own (#130)
            own=own,
        )
        if gt.get("until") is not None:
            # the runs belong to the day they start in (#142): so do the
            # detections (a cycle through midnight is in its two days, #131)
            day_start = float(summaries[day].get("start") or -math.inf)
            found = [d for d in found if d.start >= day_start]
        others = None
        if real is not None and day in real:
            others = detections(
                real[day], sig["id"], matcher.match, template, gt_config.cycles.match_distance, own=own
            )
        covered = [(float(a), float(b)) for a, b in gt.get("covered") or []]
        whole = [r for r in gt.get("runs") or [] if not r.get("cut")]
        result = evaluate(truth_intervals(whole), found, covered, gt_config.min_overlap, others)
        per_day.append({"day": day, **result})
    return merge_evaluations(per_day), per_day


def apply(
    appliance: Mapping,
    summaries: Mapping[str, Mapping],
    registry: dict,
    now: float,
    step_threshold_w: float = 300.0,
    config: RegistryConfig | None = None,
    visible_w: float | None = None,
    adaptive: bool = False,
    force: bool = False,
) -> tuple[dict, bool, dict]:
    """The signature to link to a taught appliance: ``(signature, created,
    learned)``. A new expected signature is added to ``registry`` (modified)
    when it has none, held until a cluster is shown to be the appliance's
    (#210; not a multi-phase one, nor with ``force``). Raises :class:`TeachingError`. ``adaptive``: as
    :func:`status`; a small appliance (#80) gets a signature of kind
    ``small`` with its template once its targeted detection passes the bar
    (``force``: whatever the score, for the benchmark). A connected
    appliance (#79) needs :data:`STATE_MIN_FOUND` of its uses found from the
    curve (#142; not with ``force``)."""
    teacher = appliance["teacher"]
    days = truth_days(summaries, appliance["key"], teacher["entity_id"])
    learned = learn(_runs(days), step_threshold_w, visible_w=visible_w)
    if learned is None:
        raise TeachingError("not_learned", "no use of the appliance seen by its teacher yet")
    if is_small(learned, adaptive):
        return _apply_small(appliance, days, registry, learned, now, force)
    if not learned.recognisable:
        raise TeachingError(
            "not_recognisable",
            f"{round(learned.power_w)} W is under the smallest appliance tracked: the curve shows it,"
            " but such small uses are not tracked"
            if learned.visible
            else f"{round(learned.power_w)} W is too low for the noise of the whole-house curve",
        )
    if teacher.get("mode") == STATE and not force:
        found = (
            status(appliance, summaries, registry, now, step_threshold_w, config, None, visible_w, adaptive)[
                "evaluation"
            ]
            or {}
        ).get("found", 0)
        if found < STATE_MIN_FOUND:
            raise TeachingError(
                "not_validated",
                f"the curve found {found} use(s) of what was learned from the operation state:"
                f" at least {STATE_MIN_FOUND} are needed to track it from the curve",
            )
    sig = resolve(registry, learned, config)
    if sig is not None:
        owner = owner_of(sig, appliance["key"])
        if owner:
            raise TeachingError("conflict", f"{sig['id']} belongs to {owner}", sig["id"])
        if not force:
            _refuse_others(appliance, days, summaries, registry, sig, learned)
        return sig, False, learned.to_dict()
    sig = new_signature(registry, learned, appliance, teacher["entity_id"], now)
    if learned.kind != MULTIPHASE and not force:
        # held (#210): the first cluster of that power may be other
        # appliances'. One takes this signature only once its uses are shown
        # to be the appliance's, against its runs the stored days know
        # (``nilm_core.registry``); until then it is unnamed, in the review
        sig["held"] = {"since": now}
    registry.setdefault("signatures", []).append(sig)
    return sig, True, learned.to_dict()


def _refuse_others(
    appliance: Mapping,
    days: Mapping[str, Mapping],
    summaries: Mapping[str, Mapping],
    registry: Mapping,
    sig: Mapping,
    learned: Learned,
) -> None:
    """Raise unless the registry signature ``sig`` is the appliance's own
    (:func:`judge`, #207): linking it would give the appliance the uses of
    other appliances, and take their signature out of the review."""
    linked = {s.get("id") for s in appliance.get("sources") or [] if s.get("type") == "signature"}
    ev, _ = evaluate_days(days, summaries, registry, sig, learned)
    why = judge(sig, appliance["key"], ev, sig["id"] in linked)
    if why == SHARED:
        raise TeachingError(
            "shared",
            f"{ev['false']} of the {ev['detections']} use(s) of {sig['id']} on the learning days are not"
            " this appliance's: other appliances draw the same power and the curve does not tell them"
            " apart. Keep its sensor as a sub-meter",
            sig["id"],
        )
    if why == UNPROVEN:
        raise TeachingError(
            "not_validated",
            f"the curve found none of the appliance's uses with {sig['id']}: nothing shows yet that"
            " this signature, made by other uses of that power, is its own",
            sig["id"],
        )


def program_signatures(
    appliance: Mapping,
    learned: Mapping,
    registry: dict,
    now: float,
    config: RegistryConfig | None = None,
) -> list[tuple[dict, bool]]:
    """The signatures of the other programmes of a multi-phase connected
    appliance (#79): ``learned["programs"]`` beyond the learned one, used at
    least twice, with a heating phase, and whose template is not within the
    match distance of the learned one (else it is the same signature). Each
    is the registry signature it resolves to (none of another appliance) or
    a new expected one added to ``registry`` (modified). ``[(signature,
    created)]``."""
    config = config or RegistryConfig()
    if learned.get("kind") != MULTIPHASE:
        return []
    try:
        main = [mp.Phase.from_dict(p) for p in learned.get("phases") or []]
    except (KeyError, TypeError, ValueError):
        return []
    out: list[tuple[dict, bool]] = []
    taken = set()
    entity = appliance["teacher"]["entity_id"]
    for item in learned.get("programs") or []:
        if item.get("program") == learned.get("program") or item.get("kind") != MULTIPHASE:
            continue
        if int(item.get("uses") or 0) < 2:
            continue
        try:
            phases = [mp.Phase.from_dict(p) for p in item.get("phases") or []]
        except (KeyError, TypeError, ValueError):
            continue
        if not any(p.kind == mp.HEAT for p in phases):
            continue
        if main and mp.distance(phases, main) <= config.cycle_distance:
            continue
        other = Learned(
            kind=MULTIPHASE,
            band="cycle",
            power_w=float(item.get("power_w") or 0.0),
            duration_s=float(item.get("duration_s") or 0.0),
            uses=int(item["uses"]),
            runs=int(item["uses"]),
            phases=phases,
            cycle_kwh=float(item.get("energy_kwh") or 0.0),
            energy_kwh=float(item.get("energy_kwh") or 0.0),
        )
        sig = resolve(registry, other, config)
        if sig is not None:
            if owner_of(sig, appliance["key"]) or sig["id"] in taken:
                continue
            out.append((sig, False))
        else:
            sig = new_signature(registry, other, appliance, entity, now)
            registry.setdefault("signatures", []).append(sig)
            out.append((sig, True))
        taken.add(sig["id"])
    return out


# ---------------------------------------------------------------------------
# small appliances (#80)
# ---------------------------------------------------------------------------
def is_small(learned: Learned | None, adaptive: bool) -> bool:
    """The learned appliance is a small one: steady, under the smallest
    step tracked, above what the noise of the curve hides, and the adaptive
    threshold (which keeps the low steps it is made of) is on."""
    return bool(
        adaptive
        and learned is not None
        and learned.kind == STEADY
        and not learned.recognisable
        and learned.visible
    )


def observations(days: Mapping[str, Mapping]) -> list[dict]:
    """What the house curve showed of each run of the plug (``house``), over
    the days analysed since it is recorded."""
    return [
        r["house"]
        for gt in days.values()
        for r in gt.get("runs") or []
        if isinstance(r.get("house"), Mapping)
    ]


def watch_of(
    appliance: Mapping,
    runs: Sequence[Run],
    summaries: Mapping[str, Mapping],
    day: str,
    points: Sequence[tuple[float, float | None]] = (),
) -> dict:
    """What the analysis of ``day`` must observe for a teaching plug
    (``AnalysisConfig.taught_watch``): its ``runs`` of the day, with what
    the plug's readings (``points``) say of their edges, and the template
    learned from the stored days before it (None: not yet)."""
    key, entity = appliance["key"], appliance["teacher"]["entity_id"]
    earlier = {d: gt for d, gt in truth_days(summaries, key, entity).items() if d < day}
    points = sorted(points)
    return {
        "key": key,
        "runs": [tg.watched_run(r, points) for r in runs],
        "template": tg.learn(observations(earlier)),
    }


def attach(truths: Sequence[dict], watched: Sequence[Mapping] | None) -> None:
    """Store what the analysis observed (``report["taught"]``) in the
    day's ground truths (modified): ``house`` next to each run, and the
    rehearsal's ``detections`` when a template was rehearsed."""
    by_key = {w.get("key"): w for w in watched or []}
    for gt in truths:
        w = by_key.get(gt.get("key"))
        if w is None or gt.get("mode") == STATE:
            continue
        house = {(o["start"], o["end"]): o for o in w.get("observations") or []}
        for r in gt.get("runs") or []:
            o = house.get((r["start"], r["end"]))
            if o is not None:
                r["house"] = dict(o)
        if w.get("detections") is not None:
            gt["detections"] = [dict(d) for d in w["detections"]]


def _shared(a0: float, a1: float, spans: Sequence[tuple[float, float]]) -> float:
    return sum(max(0.0, min(a1, b1) - max(a0, b0)) for b0, b1 in spans)


def evaluate_small(
    runs: Sequence[Mapping],
    detections: Sequence[Mapping],
    covered: Sequence[tuple[float, float]],
    usual_w: float | None = None,
    same_power: float = tg.TAUGHT.same_power,
    min_overlap: float = 0.5,
) -> dict:
    """The rehearsed detections of one day against the plug's runs.

    The uses counted are the runs of the appliance's usual power (a run at
    half its power is another mode of the appliance: the template is not
    expected to find it, and a detection during it is not wrong). A use is
    ``found`` when one detection is that use: each covers ``min_overlap``
    of the other (a string of fragments, or a detection three times too
    long, does not find it); it is ``covered`` when the detections cover
    that share of it. A detection (inside the periods the plug reported) is
    ``correct`` when the plug's runs cover that share of it. The energy of
    the detections is split in what lies inside the plug's runs
    (``inside_kwh``) and outside them (``outside_kwh``)."""
    truth = [(float(r["start"]), float(r["end"])) for r in runs]
    uses = [
        r
        for r in runs
        if usual_w is None or abs(float(r.get("power_w") or 0.0) - usual_w) <= same_power * usual_w
    ]
    dets = []
    for d in detections:
        a, b = float(d["start"]), float(d["end"])
        if b > a and _shared(a, b, covered) >= 0.5 * (b - a):
            dets.append((a, b, float(d.get("power_w") or 0.0)))
    found = covered_n = 0
    for r in uses:
        a, b = float(r["start"]), float(r["end"])
        if any(
            (o := max(0.0, min(b, y) - max(a, x))) >= min_overlap * (b - a) and o >= min_overlap * (y - x)
            for x, y, _ in dets
        ):
            found += 1
        if _shared(a, b, [(x, y) for x, y, _ in dets]) >= min_overlap * (b - a):
            covered_n += 1
    correct = sum(1 for x, y, _ in dets if _shared(x, y, truth) >= min_overlap * (y - x))
    inside = sum(w * _shared(x, y, truth) for x, y, w in dets) / 3.6e6
    total = sum(w * (y - x) for x, y, w in dets) / 3.6e6
    return {
        "uses": len(uses),
        "found": found,
        "covered": covered_n,
        "missed": len(uses) - found,
        "detections": len(dets),
        "correct": correct,
        "false": len(dets) - correct,
        "truth_kwh": round(sum(float(r.get("energy_kwh") or 0.0) for r in runs), 4),
        "detected_kwh": round(total, 4),
        "inside_kwh": round(inside, 4),
        "outside_kwh": round(max(total - inside, 0.0), 4),
    }


def merge_small(parts: Sequence[Mapping]) -> dict:
    """:func:`evaluate_small` over several days, with the rates."""
    counts = ("uses", "found", "covered", "missed", "detections", "correct", "false")
    out: dict = {k: sum(int(p.get(k) or 0) for p in parts) for k in counts}
    for k in ("truth_kwh", "detected_kwh", "inside_kwh", "outside_kwh"):
        out[k] = round(sum(float(p.get(k) or 0.0) for p in parts), 3)
    precision = out["correct"] / out["detections"] if out["detections"] else None
    recall = out["found"] / out["uses"] if out["uses"] else None
    f1 = None
    if precision is not None and recall is not None:
        f1 = 2 * precision * recall / (precision + recall) if precision + recall > 0 else 0.0
    truth = out["truth_kwh"]
    out.update(
        precision=None if precision is None else round(precision, 3),
        recall=None if recall is None else round(recall, 3),
        f1=None if f1 is None else round(f1, 3),
        energy_ratio=round(out["detected_kwh"] / truth, 3) if truth > 0 else None,
        inside_ratio=round(out["inside_kwh"] / truth, 3) if truth > 0 else None,
        outside_ratio=round(out["outside_kwh"] / truth, 3) if truth > 0 else None,
    )
    return out


def small_status(days: Mapping[str, Mapping], bar: Mapping = SMALL_BAR) -> dict:
    """The learning of a small appliance over its taught days: the
    ``template`` of what the house curve showed (None: not enough yet), how
    many runs were ``observed`` and ``seen`` by the curve, the
    ``evaluation`` of the rehearsals (None before the first one) with one
    per day (``per_day``), and the ``state``:

    - ``learning``: no template yet, or fewer rehearsed uses than the bar
      asks for;
    - ``unseen``: the curve showed fewer than half of at least twice the
      runs a template needs: it will not show the others better;
    - ``ready``: the rehearsals pass the bar (:data:`SMALL_BAR`);
    - ``unreliable``: they do not: the plug is better kept as a sub-meter."""
    obs = observations(days)
    template = tg.learn(obs)
    usual = statistics.median(float(o["plug_w"]) for o in obs) if obs else None
    seen = sum(1 for o in obs if o.get("on_w") is not None or o.get("off_w") is not None)
    per_day = []
    for day, gt in days.items():
        if gt.get("detections") is None:
            continue  # analysed before a template could be rehearsed
        covered = [(float(a), float(b)) for a, b in gt.get("covered") or []]
        per_day.append({"day": day, **evaluate_small(gt.get("runs") or [], gt["detections"], covered, usual)})
    evaluation = merge_small(per_day) if per_day else None
    if template is None:
        unseen = len(obs) >= 2 * tg.TAUGHT.min_seen and seen < 0.5 * len(obs)
        state = UNSEEN if unseen else LEARNING
    elif evaluation is None or evaluation["uses"] < bar["min_uses"]:
        state = LEARNING
    elif evaluation["recall"] >= bar["recall"] and (evaluation["precision"] or 0.0) >= bar["precision"]:
        state = READY
    else:
        state = UNRELIABLE
    return {
        "state": state,
        "template": template,
        "observed": len(obs),
        "seen": seen,
        "evaluated_days": len(per_day),
        "evaluation": evaluation,
        "bar": dict(bar),
        "per_day": per_day,
    }


def taught_signature(registry: Mapping | None, key: str, entity_id: str) -> dict | None:
    """The signature of kind ``small`` this appliance, or this plug, taught."""
    for sig in (registry or {}).get("signatures") or []:
        if is_taught(sig) and (sig.get("appliance") == key or sig["taught"].get("entity_id") == entity_id):
            return sig
    return None


def small_id(registry: Mapping | None, power_w: float) -> str:
    """``taught-90w``: an id of its own, next to the blind ``small-90w``."""
    used = {s.get("id") for s in (registry or {}).get("signatures") or []}
    base = f"taught-{int(round(power_w / 10) * 10)}w"
    sid, n = base, 1
    while sid in used:
        n += 1
        sid = f"{base}-{n}"
    return sid


def _apply_small(
    appliance: Mapping, days: Mapping[str, Mapping], registry: dict, learned: Learned, now: float, force: bool
) -> tuple[dict, bool, dict]:
    small = small_status(days)
    template = small["template"]
    if template is None or (small["state"] != READY and not force):
        ev = small["evaluation"] or {}
        raise TeachingError(
            "not_validated",
            f"the targeted detection of {round(learned.power_w)} W is not validated ({small['state']}: "
            f"{ev.get('found', 0)} of {ev.get('uses', 0)} use(s) found, "
            f"{ev.get('correct', 0)} of {ev.get('detections', 0)} detection(s) right)",
        )
    key, entity = appliance["key"], appliance["teacher"]["entity_id"]
    taught = {"entity_id": entity, "at": now, "template": template}
    sig = taught_signature(registry, key, entity)
    if sig is not None:
        owner = owner_of(sig, key)
        if owner:
            raise TeachingError("conflict", f"{sig['id']} belongs to {owner}", sig["id"])
        sig["taught"] = taught  # taught again: the new template replaces the old one
        return sig, False, learned.to_dict()
    sig = expected_signature(registry, sm.KIND, sm.BAND, template["power_w"], appliance["name"], now)
    sig.pop("expected", None)  # nothing is expected: its uses are those its template finds
    sig["id"] = small_id(registry, template["power_w"])
    sig["appliance"] = key
    sig["duration_s"] = round(learned.duration_s)
    if template.get("reactive_var") is not None:
        sig["reactive_var"] = template["reactive_var"]
    sig["taught"] = taught
    registry.setdefault("signatures", []).append(sig)
    return sig, True, learned.to_dict()
