"""Signatures that a real sub-meter measures (#141).

An appliance measured by a plug or a sub-meter has nothing to estimate: its
power is subtracted before the analysis, so its signature is not found on
the days the sensor measures. But the sensor may have been missing for a
while (a plug unavailable for a week, a plug bought after the appliance was
recognised): on those days the appliance was in the curve, got a signature,
and the user may have named it. Once the sensor measures again the
signature is a **duplicate** of it: an appliance of its own, with nothing
new to count, that must neither be proposed nor added to the Energy
dashboard.

:func:`detect` finds these pairs from the stored days alone, after the
registry update of the night. A signature and a measured (not estimated)
sub-meter describe the same load when:

1. **they alternate**: the signature was found on at least
   ``min_found_days`` days the sub-meter did not measure, the sub-meter
   measured at least ``min_measured_days`` days, and the signature is found
   on (almost) none of those. How often it was found without the sub-meter
   says whether its absence with it means something: an appliance used
   twice a week is not found on three given days one time in three, and
   that is not evidence (``chance``);
2. **they are the same size**: the energy of a day of the signature (on the
   days without the sub-meter) and of the sub-meter (on the days it
   measured) are within a factor 2, and the sub-meter's power while it runs
   is the signature's within ``power_tol``. That power is the ``running_w``
   of the sub-meter's compact profile in the day summaries (add-on 0.44.0,
   #162), kept as long as the summaries; for the days summarised before, it
   is taken from the per-minute detail of their full report (:func:`profile`,
   kept 7 days). Without either the energies must be closer.

The days on which the sub-meter measured a part of the day only are left
out (its ``coverage``, in the report's ``config.submeters`` since add-on
0.40.0; for older reports, a day next to one without the sub-meter counts
as such when the signature is found on it).

A pair found once **stays** (``previous``) while nothing contradicts it:
the days it was found on are forgotten with the summaries, long after the
user's appliance.

The result, per signature id: ``{"entity_id", "name", "state", "since",
"found_days", "measured_days", "power_w", "energy_ratio"}``. ``state`` is
``measured`` when the sub-meter measured the last analysed day, else
``unavailable`` (the appliance is back in the curve: its signature is found
again and is what counts it); ``since`` is the first day of that state.
The caller stores it in the registry signature (``measured_by``).

Pure Python, no clock, no I/O: the caller passes the summaries, the
registry and a loader of the full reports.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from nilm_core.registry import Matcher, annotate_report, is_ignored
from nilm_core.report import running_power

MEASURED, UNAVAILABLE = "measured", "unavailable"
# how much of a day a sub-meter measured
FULL, PARTIAL, NONE = "full", "partial", "none"


@dataclass(frozen=True)
class DuplicateConfig:
    min_found_days: int = 3  # days the signature was found without the sub-meter
    min_measured_days: int = 3  # days the sub-meter measured
    # share of the measured days on which the signature may still be found
    # (another load of its power, a phantom)
    max_found_share: float = 0.1
    # the signature missing on every measured day by chance, at most
    chance: float = 0.05
    power_tol: float = 0.3  # the sub-meter's power against the signature's
    energy_ratio: float = 2.0  # a day of one against a day of the other
    blind_energy_ratio: float = 1.5  # the same, when the sub-meter's power is not known
    full_coverage: float = 0.9  # the sub-meter measured the day from this share
    no_coverage: float = 0.1  # ... and did not under this one
    profile_days: int = 7  # days whose power of a sub-meter is read, at most


@dataclass
class _Meter:
    """A measured sub-meter over the stored days."""

    entity_id: str
    name: str
    presence: dict[str, str]  # day -> FULL | PARTIAL (missing: NONE)
    energy_kwh: dict[str, float]  # day -> its energy
    # day -> its power while it runs (the compact profile of the summary, #162)
    running_w: dict[str, float] = field(default_factory=dict)

    def on(self, day: str) -> str:
        return self.presence.get(day, NONE)


def _coverage(share: float, config: DuplicateConfig) -> str:
    if share >= config.full_coverage:
        return FULL
    return NONE if share <= config.no_coverage else PARTIAL


def meters(summaries: Mapping[str, Mapping], config: DuplicateConfig | None = None) -> dict[str, _Meter]:
    """The measured (not estimated) sub-meters of the stored days, with how
    much of each day they measured. A report says it itself since add-on
    0.40.0 (``config.submeters``); before, a sub-meter measured the day when
    it drew something (``submeters``) or was a measured device of the Energy
    dashboard that day (``config.tracked``)."""
    config = config or DuplicateConfig()
    out: dict[str, _Meter] = {}
    estimated: set[str] = set()

    def meter(entity_id: str, name: str | None) -> _Meter:
        m = out.setdefault(entity_id, _Meter(entity_id, name or entity_id, {}, {}))
        if name:
            m.name = name  # the most recent one
        return m

    for day in sorted(summaries):
        summary = summaries[day]
        cfg = summary.get("config") or {}
        listed = cfg.get("submeters")
        for item in summary.get("submeters") or []:
            entity = item.get("entity_id") if isinstance(item, Mapping) else None
            if not entity:
                continue
            if item.get("estimated"):
                estimated.add(entity)
                continue
            m = meter(entity, item.get("name"))
            m.energy_kwh[day] = float(item.get("energy_kwh") or 0.0)
            running = item.get("running_w")
            if isinstance(running, (int, float)) and not isinstance(running, bool) and running > 0:
                m.running_w[day] = float(running)
            if not isinstance(listed, list):
                m.presence[day] = FULL
        if isinstance(listed, list):
            for item in listed:
                entity = item.get("entity_id") if isinstance(item, Mapping) else None
                if not entity:
                    continue
                if item.get("estimated"):
                    estimated.add(entity)
                    continue
                state = _coverage(float(item.get("coverage") or 0.0), config)
                if state != NONE:
                    meter(entity, item.get("name")).presence[day] = state
            continue
        for t in cfg.get("tracked") or []:
            entity = t.get("power_entity") if isinstance(t, Mapping) else None
            if not entity:
                continue
            if t.get("role") == "estimated":
                estimated.add(entity)
            elif t.get("role") == "submeter":
                meter(entity, t.get("name")).presence[day] = FULL
    return {e: m for e, m in out.items() if e not in estimated and m.presence}


def found(summaries: Mapping[str, Mapping], registry: Mapping | None) -> dict[str, dict[str, float]]:
    """``{registry id: {day: kWh}}``: the days each signature of the registry
    was found on, with its energy (the rule of ``annotate_report``)."""
    matcher = Matcher(registry)
    out: dict[str, dict[str, float]] = {}
    for day in sorted(summaries):
        summary = summaries[day]
        view = {
            key: [dict(x) for x in summary.get(key) or [] if isinstance(x, Mapping)]
            for key in ("activations", "signatures", "cold")
        }
        annotate_report(view, registry, matcher)
        for s in view["signatures"]:
            rid = s.get("registry_id")
            if rid and (s.get("count") or 0) > 0:
                per_day = out.setdefault(rid, {})
                per_day[day] = per_day.get(day, 0.0) + float(s.get("energy_kwh") or 0.0)
    return out


def profile(power: list, buckets: int) -> float | None:
    """The power of a device while it runs, from the changes of its
    per-minute power (a report's ``submeters[].power``: ``[[bucket, W]]``,
    each value holding until the next entry, over ``buckets`` buckets): the
    power at which it uses half of its energy, its standby apart (what it
    draws under a tenth of its highest power; ``running_power``, the rule
    of the summaries' compact profile). A short peak does not count (it uses
    little); None for a device that drew nothing. For the reports made
    before the compact profile (add-on 0.44.0, #162)."""
    levels: list[tuple[float, float]] = []  # (W, energy)
    try:
        rows = [(int(k), float(w)) for k, w in power]
    except (TypeError, ValueError):
        return None
    for i, (k, w) in enumerate(rows):
        until = rows[i + 1][0] if i + 1 < len(rows) else buckets
        if w > 0 and until > k:
            levels.append((w, w * (until - k)))
    return running_power(levels)


def _meter_power(
    meter: _Meter, days: list[str], load_report: Callable[[str], Mapping | None], config: DuplicateConfig
) -> float | None:
    """The sub-meter's power while it runs: the median over its most recent
    measured days, from the compact profile of their summary (#162), else
    from their full report while it is kept."""
    values: list[float] = []
    for day in sorted(days, reverse=True):
        if len(values) >= config.profile_days:
            break
        if not meter.energy_kwh.get(day):
            continue
        if day in meter.running_w:
            values.append(meter.running_w[day])
            continue
        report = load_report(day)
        if not report:
            continue
        step = float(report.get("curve_step_s") or 60.0)
        try:
            buckets = math.ceil((float(report["end"]) - float(report["start"])) / step)
        except (KeyError, TypeError, ValueError):
            continue
        item = next(
            (
                m
                for m in report.get("submeters") or []
                if isinstance(m, Mapping) and m.get("entity_id") == meter.entity_id
            ),
            None,
        )
        value = profile(item.get("power") or [], buckets) if item else None
        if value is not None:
            values.append(value)
    return statistics.median(values) if values else None


def _median_positive(values) -> float | None:
    values = [v for v in values if v > 0]
    return statistics.median(values) if values else None


def _measured_days(meter: _Meter, days: list[str], found_on: Mapping[str, float]) -> tuple[list[str], int]:
    """(the days the sub-meter measured whole, how many of them have the
    signature). A measured day next to one it did not measure whole is left
    out when the signature is found on it: the sub-meter may have measured a
    part of it only."""
    kept: list[str] = []
    still = 0
    for i, day in enumerate(days):
        if meter.on(day) != FULL:
            continue
        if day in found_on:
            before = i > 0 and meter.on(days[i - 1]) != FULL
            # the last analysed day may be the first of an outage
            after = i + 1 == len(days) or meter.on(days[i + 1]) != FULL
            if before or after:
                continue
            still += 1
        kept.append(day)
    return kept, still


def _state(meter: _Meter, days: list[str]) -> tuple[str, str]:
    """(state, first day of it): whether the sub-meter measured the last
    analysed day, and since when without a break."""
    measuring = meter.on(days[-1]) != NONE
    since = days[-1]
    for day in reversed(days):
        if (meter.on(day) != NONE) != measuring:
            break
        since = day
    return (MEASURED if measuring else UNAVAILABLE), since


def _match(
    sig: Mapping,
    meter: _Meter,
    days: list[str],
    found_on: Mapping[str, float],
    load_report: Callable[[str], Mapping | None],
    config: DuplicateConfig,
) -> dict | None:
    """What says this signature and this sub-meter are the same load, or
    None (see the module docstring)."""
    first = min(found_on)
    without = [d for d in days if d >= first and meter.on(d) == NONE]
    found_without = [d for d in without if d in found_on]
    measured, still = _measured_days(meter, days, found_on)
    if len(found_without) < config.min_found_days or len(measured) < config.min_measured_days:
        return None
    if still > config.max_found_share * len(measured):
        return None
    rate = len(found_without) / len(without)
    if (1.0 - rate) ** len(measured) > config.chance:
        return None
    own = _median_positive(found_on[d] for d in found_without)
    theirs = _median_positive(meter.energy_kwh.get(d, 0.0) for d in measured)
    if not own or not theirs:
        return None
    ratio = theirs / own
    power = _meter_power(meter, measured, load_report, config)
    wanted = float(sig.get("power_w") or 0.0)
    if power is None or wanted <= 0:
        limit = config.blind_energy_ratio
        distance = abs(math.log(ratio))
    else:
        if abs(power - wanted) > config.power_tol * max(power, wanted):
            return None
        limit = config.energy_ratio
        distance = abs(power - wanted) / max(power, wanted)
    if not 1.0 / limit <= ratio <= limit:
        return None
    return {
        "found_days": len(found_without),
        "measured_days": len(measured),
        "power_w": None if power is None else round(power),
        "energy_ratio": round(ratio, 2),
        "distance": distance,
    }


def _entry(meter: _Meter, days: list[str], evidence: Mapping, previous: Mapping | None) -> dict:
    state, since = _state(meter, days)
    if (
        previous
        and previous.get("entity_id") == meter.entity_id
        and previous.get("state") == state
        and str(previous.get("since") or since) < since
    ):
        since = str(previous["since"])  # the state began before the stored days
    return {
        "entity_id": meter.entity_id,
        "name": meter.name,
        "state": state,
        "since": since,
        **{k: evidence.get(k) for k in ("found_days", "measured_days", "power_w", "energy_ratio")},
    }


def detect(
    summaries: Mapping[str, Mapping],
    registry: Mapping | None,
    load_report: Callable[[str], Mapping | None] = lambda day: None,
    previous: Mapping[str, Mapping] | None = None,
    own: Mapping[str, set[str]] | None = None,
    config: DuplicateConfig | None = None,
) -> dict[str, dict]:
    """``{signature id: measured_by}`` for the signatures of ``registry`` a
    measured sub-meter measures (see the module docstring).

    ``load_report``: the full report of a day, or None (only read for the
    pairs that alternate); ``previous``: the result of the night before per
    signature id (kept while not contradicted); ``own``: per signature id,
    the sub-meters of its own appliance, which are not duplicates of it (the
    two were merged: the sub-meter counts the appliance, the signature the
    days without it)."""
    config = config or DuplicateConfig()
    days = sorted(summaries)
    if not days:
        return {}
    known = meters(summaries, config)
    if not known:
        return {}
    found_days = found(summaries, registry)
    previous = previous or {}
    own = own or {}
    out: dict[str, dict] = {}
    for sig in (registry or {}).get("signatures") or []:
        sid = sig.get("id")
        if not sid or is_ignored(sig):
            continue
        found_on = found_days.get(sid) or {}
        mine = own.get(sid) or set()
        best: tuple[float, _Meter, dict] | None = None
        if found_on:
            for meter in known.values():
                if meter.entity_id in mine:
                    continue
                evidence = _match(sig, meter, days, found_on, load_report, config)
                if evidence is not None and (best is None or evidence["distance"] < best[0]):
                    best = (evidence["distance"], meter, evidence)
        before = previous.get(sid)
        if best is None and before and before.get("entity_id") in known:
            # found before: kept while the signature stays away from the days it measures
            meter = known[before["entity_id"]]
            measured, still = _measured_days(meter, days, found_on)
            if meter.entity_id not in mine and still <= config.max_found_share * len(measured):
                best = (0.0, meter, before)
        if best is not None:
            out[sid] = _entry(best[1], days, best[2], before)
    return out


def own_meters(appliances) -> dict[str, set[str]]:
    """Per signature id, the sub-meters its own appliance declares as
    sources (the ``own`` of :func:`detect`)."""
    out: dict[str, set[str]] = {}
    for a in appliances or ():
        sources = a.get("sources") or ()
        entities = {s["entity_id"] for s in sources if s.get("type") == "submeter" and s.get("entity_id")}
        if not entities:
            continue
        for s in sources:
            if s.get("type") == "signature" and s.get("id"):
                out.setdefault(s["id"], set()).update(entities)
    return out


def apply(registry: dict, result: Mapping[str, Mapping]) -> bool:
    """Store the result of :func:`detect` in the registry signatures
    (``measured_by``, removed where there is none). Modifies ``registry``;
    returns whether something changed."""
    changed = False
    for sig in registry.get("signatures") or []:
        entry = result.get(sig.get("id"))
        if entry is None:
            if sig.pop("measured_by", None) is not None:
                changed = True
        elif sig.get("measured_by") != entry:
            sig["measured_by"] = dict(entry)
            changed = True
    return changed


def forget_own(registry: dict, appliances) -> bool:
    """Drop the ``measured_by`` of the signatures whose appliance now has
    that sub-meter as a source (merged by the user): at once, without
    waiting for the night. Modifies ``registry``; returns whether something
    changed."""
    own = own_meters(appliances)
    changed = False
    for sig in registry.get("signatures") or []:
        entity = (sig.get("measured_by") or {}).get("entity_id")
        if entity and entity in own.get(sig.get("id"), ()):
            del sig["measured_by"]
            changed = True
    return changed
