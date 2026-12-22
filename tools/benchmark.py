"""Benchmark the engine on real history, with the measured devices as ground truth.

An installation with sub-meters already knows when each measured device ran.
This tool replays days of raw history through ``nilm_core`` and, for each
measured device in turn, hides it (the device is left in the whole-house
curve, as if it had no meter) and scores how well the analysis finds its
uses again: the nightly self-test (#15), for every device and every day at
once. It also gives the meters' quality (reporting interval, noise of the
curve: the report's ``quality.meters``) and the share of the house energy in
each category.

A second score needs no signature (``free``): a use of the hidden device is
found when at least half of its duration is covered by activations of
similar power (within 30 %), whatever the signature they were given, the
small uses of the adaptive threshold (``--adaptive``, #88) among them. The
score through the registry compares with the power read on the device's own
meter and depends on the other signatures near it; this one tells whether
the curve showed the use at all.

Run it before and after a change of the engine and compare the two results:

    python3 tools/benchmark.py ~/export.csv --grid sensor.grid_power \\
        --pv sensor.pv_power --submeter sensor.freezer_power=Freezer \\
        --submeter sensor.pump_power --switch switch.water_heater=on \\
        --json before.json
    ... change the engine ...
    python3 tools/benchmark.py ~/export.csv ... --json after.json --compare before.json

The history is the CSV export of ``tools/replay_csv.py`` (one row per state:
``entity_id,state,last_updated_ts``), or a folder of ``.json`` / ``.json.gz``
files, each ``{entity_id: [[timestamp, state], ...]}``. Keep such exports
OUTSIDE the repository: they describe a real household.

What a device's line means:

- ``tested``: the signature learned from its own runs (all the days of the
  export) is above the smallest step threshold; each day was analysed again
  without its sub-meter and scored (precision, recall, energy ratio). The
  uses matched to that signature that the real analysis has too (the meter
  subtracted) are other appliances of the same power: ``others``, left out
  of the detections, the precision and the energy (#207).
- ``below_threshold``: the curve cannot show it with these thresholds. Its
  uses and energy are still counted, with nothing found, so that a lower
  threshold (``--threshold``, ``--night-threshold``) or a later change of
  the engine shows its gain.
- ``no_use``: the device never ran in the export.

The registry-free score is given for every device that ran, whatever its
status, overall and apart from / during the solar hours.

With ``--cold`` (cold appliances, #89; needs ``--adaptive``) the days are
analysed in order, each one with the cold appliances the days before it
taught (as the add-on does from its registry), and a hidden device also gets
the score of the cold appliance its absence adds (``cold``): the one the
real analysis does not have. Its runs against the device's (found, right,
apart from and during the solar hours), and its daily energy against the
device's own meter, the estimated part included. The runs of the cold
appliances count as uses in the registry-free score too.

With ``--adaptive`` the long small uses (#110) are looked for too, and the
days are analysed in order as well: a long small use that came back is a
signature of the registry, and its uses are activations from the next day.

``--truth ENTITY[=NAME]`` (with ``--adaptive``) names a plug on an appliance
that is NOT declared to the analysis: the appliance stays in the curve, as
for anyone without that plug, and the plug is only the truth. Nothing is
hidden: the real analysis of each day is scored against the plug's runs.
A run is **found** when the uses of similar power cover half of it, and
found **whole** when a single one does and the run covers half of that one
(not a string of fragments). The **detections** are the uses of similar
power that last at least half the appliance's shortest run (the runs of a
cold appliance of the same power are not uses of a television), while the
plug reported; one is **true** when the plug's runs cover half of it
(``long_detections`` / ``long_true``: those among them that are long small
uses, the others being ordinary or short small uses of that power). The
energy of the detections is compared with the plug's (``energy``), and
split in two: what lies **inside** the plug's runs, the share of the
appliance's own consumption that is found (two detections at the same time
count once), and what lies **outside** them, which is other appliances of
that power or false uses. The signature of kind ``small`` the registry made
of them is given.

That ``outside`` column (``outside_ratio``) depends on the plug's shortest
run (``shortest_s``): with one run of two minutes in the export, every run of
a cold appliance of that power counts. **Do not compare it between day sets**
(#236); it is kept so that the figures quoted before can be read. The line
``outside, by kind`` (``outside`` in the result) is the one to compare: every
use of similar power counts, whatever its length and whatever the plug's
runs, and its energy outside the plug's runs is given by kind: ``long`` (the
long small uses and the uses of a small signature), ``short`` (the other
small uses), ``fixed`` (every other activation) and, apart, ``cold`` (the
runs of the cold appliances, which the analysis already follows under a name
of their own). The total is without ``cold``, against the plug's energy and
in kWh per day the plug reported (the plug's energy changes with the use made
of the appliance, the other appliances do not).

``--power-factor ENTITY`` or ``--reactive ENTITY`` (with ``--adaptive``)
gives the analysis the reactive power of the grid meter (#112): its power
factor, or its reactive power itself (var; several for several phases).
Run the benchmark without and with it and compare. With it, a truth plug
also gets its score **with the reactive power** (``reactive``): the
reactive power of the appliance is the median of that of its true
detections, and the detections that have another one are left out, as
they are another signature for the registry. The detections that were not
measured stay.

``--teach ENTITY[=NAME]`` (with ``--adaptive``) replays what a user does
with a plug on a small appliance (#80), held out: for the first
``--teach-days`` days its plug reported, the plug **teaches** as in the
add-on (the appliance stays in the curve; each day keeps what the house
curve showed of the plug's runs, and the rehearsal of the template learned
from the days before). After the last of them the learning is finished
whatever its score (the result says whether the add-on would have offered
it) and the plug is **removed**: the following days are analysed with the
taught signature alone, and the plug is only the truth again. The result
gives the template, the score of the rehearsals, and on the days after the
teaching each of the plug's runs with what the taught signature found of
it, the detections that are not the appliance, and the energy inside and
outside the plug's runs. Give the same plug to ``--truth`` to compare with
every use of its power the analysis has. The hidden analyses of the
measured devices are made with the taught signature too, so that what it
takes from the others shows.

``--rehearse ENTITY[=NAME]`` (with ``--adaptive``) is the plug as it
teaches in the service (#222): on **every** day, never finished, never
removed. Each day the template learned from the days before is rehearsed
on the edges and the level of the day, and the result lists, per day, the
plug's runs, that template and its rehearsal: what the service's report
stores as the ``detections`` of the plug's ``ground_truth``. As in the
service, a day without a run of the plug under the smallest step is not
rehearsed. ``--service-reports DIR`` (a folder of the add-on's daily
reports, ``GET /api/report/<day>``) learns each day's template from the
days those reports store, as the service has them (what the house curve
showed of each run, observed by the add-on of that night), and compares
each day with the service's own rehearsal: the same uses, their ends
within a minute.

``--learn-state ENTITY[=STATE]`` replays what the add-on does for an
appliance followed by its operation state (#142; default state ``run``):
the appliance stays declared as the installation has it (keep it in
``--switch``, or take it from ``--from-report``), and its state **teaches**
without anything being asked. Each day keeps its runs measured on the house
curve, whole: one that ends after midnight is read on the next day's curve,
as when the add-on reads its stored days again. The result gives the runs,
the learned signature (its heatings for a multi-phase one), the registry
signature it is, how many of the runs the curve found with it, and whether
*Finish* would be offered. The days are analysed in order, each one with what
the state taught on the days before it: the uses found during the
appliance's runs that agree with it are its own (#130).

**Measure what the service does.** The figures only mean something for an
installation when the analysis is the one its add-on makes:

- each day is analysed on the service's window: its context before the day
  and nothing after its end;
- the configuration must be the installation's, in particular the switched
  loads **followed by a state** (a dishwasher, a dryer: ``--switch
  sensor.dishwasher_state=run``). While such a load runs, the long small
  uses cannot be read (#115): leaving them out gives better figures than
  the service will ever have. ``--from-report FILE`` takes the meters, the
  measured and estimated devices and the switched loads from a daily report
  of the service (``GET /api/report/<day>`` of the add-on); the thresholds
  and the options (``--night-threshold``, ``--adaptive``, ``--cold``...)
  are still given by hand, as the report does not carry them.

Standard library only, not shipped in the add-on image.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import dataclasses
import datetime as dt
import gzip
import json
import pathlib
import statistics
import sys
import zoneinfo
from collections import defaultdict
from collections.abc import Mapping, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))

import selftest  # noqa: E402
import teaching  # noqa: E402
from nilm_core import AnalysisConfig, SubmeterConfig, SwitchedLoadConfig, analyze  # noqa: E402
from nilm_core import taught as tg  # noqa: E402
from nilm_core.cold import GROUP as COLD  # noqa: E402
from nilm_core.cold import alike  # noqa: E402
from nilm_core.groundtruth import Run, merge_evaluations, runs_of  # noqa: E402
from nilm_core.known import RUN, UNAVAILABLE, Envelope, measure_run, state_intervals  # noqa: E402
from nilm_core.quality import visible_w  # noqa: E402
from nilm_core.reactive import agree as same_reactive  # noqa: E402
from nilm_core.registry import (  # noqa: E402
    MULTIPHASE,
    cold_models,
    small_models,
    variable_models,
    variable_others,
)
from nilm_core.registry import update as update_registry  # noqa: E402
from nilm_core.report import reactive_of, split_histories  # noqa: E402
from nilm_core.signal import build_samples, parse_numeric, scaled, sum_series  # noqa: E402
from nilm_core.small import GROUP as SMALL  # noqa: E402
from nilm_core.steps import PV_QUIET_W  # noqa: E402
from nilm_core.variable import GROUP as VARIABLE  # noqa: E402

VERSION = 1
BELOW_THRESHOLD = "below_threshold"
FREE_POWER_TOL = 0.3  # the registry-free score: an activation of similar power
FREE_COVER = 0.5  # ... covering this share of a use finds it

Histories = dict[str, list[tuple[float, str]]]


# ---------------------------------------------------------------------------
# input
# ---------------------------------------------------------------------------
def load(path: str) -> Histories:
    """The raw histories of a CSV export or of a folder of JSON files."""
    p = pathlib.Path(path)
    hist: dict[str, list[tuple[float, str]]] = defaultdict(list)
    if p.is_dir():
        for f in sorted(p.iterdir()):
            if f.name.endswith(".json.gz"):
                with gzip.open(f, "rt") as fh:
                    data = json.load(fh)
            elif f.name.endswith(".json"):
                data = json.loads(f.read_text())
            else:
                continue
            for entity, rows in data.items():
                hist[entity].extend((float(t), str(s)) for t, s in rows)
    else:
        with open(p, newline="") as fh:
            for row in csv.reader(fh):
                if len(row) < 3:
                    continue
                try:
                    ts = float(row[2])
                except ValueError:  # a header
                    continue
                hist[row[0]].append((ts, row[1]))
    # files of consecutive days overlap (each one starts before midnight)
    return {e: sorted(set(v)) for e, v in hist.items()}


def window(hist: Mapping[str, Sequence[tuple[float, str]]], a: float, b: float) -> Histories:
    """The states within ``[a, b]``, with the last one before ``a`` (the
    state at ``a``: Home Assistant records a state when it changes)."""
    out: Histories = {}
    for entity, rows in hist.items():
        i = bisect.bisect_left(rows, (a,))
        j = bisect.bisect_right(rows, (b, "￿"))
        out[entity] = list(rows[max(i - 1, 0) : j])
    return out


def days_of(ts: Sequence[float], tz: dt.tzinfo | None) -> list[tuple[str, float, float]]:
    """The whole local days the readings cover: ``(day, start, end)``."""
    if not ts:
        return []
    first = dt.datetime.fromtimestamp(ts[0], tz).date() + dt.timedelta(days=1)
    last = dt.datetime.fromtimestamp(ts[-1], tz).date()
    out = []
    day = first
    while day < last:
        nxt = day + dt.timedelta(days=1)
        start = dt.datetime.combine(day, dt.time(), tz).timestamp()
        end = dt.datetime.combine(nxt, dt.time(), tz).timestamp()
        out.append((day.isoformat(), start, end))
        day = nxt
    return out


# ---------------------------------------------------------------------------
# the meters
# ---------------------------------------------------------------------------
def _merge_quality(parts: Sequence[Mapping]) -> dict:
    """The meters over the days: the median of each day's
    ``quality.meters`` (:func:`nilm_core.quality.meter_quality`)."""

    def med(path: tuple[str, str]) -> float | None:
        values = [p[path[0]][path[1]] for p in parts if (p.get(path[0]) or {}).get(path[1]) is not None]
        return round(statistics.median(values), 1) if values else None

    return {
        "grid": {"median_s": med(("grid", "median_s")), "p90_s": med(("grid", "p90_s"))},
        "solar": {"median_s": med(("solar", "median_s")), "p90_s": med(("solar", "p90_s"))},
        "noise_w": {"no_solar": med(("noise_w", "no_solar")), "solar": med(("noise_w", "solar"))},
    }


# ---------------------------------------------------------------------------
# the registry-free score
# ---------------------------------------------------------------------------
def _spans(activation: Mapping) -> list[tuple[float, float]]:
    """When an activation was on: its blocks (a burst series), else its span."""
    blocks = activation.get("blocks")
    return [(a, b) for a, b in blocks] if blocks else [(activation["start"], activation["end"])]


def _uses_of(report: Mapping) -> list[dict]:
    """Every use the analysis found: its activations, its small uses and
    the runs of its cold appliances (#89)."""
    runs = [
        {"start": c["start"], "end": c["end"], "power_w": item["power_w"]}
        | ({} if item.get("reactive_var") is None else {"reactive_var": item["reactive_var"]})
        for item in report.get("cold") or ()
        for c in item.get("cycles") or ()
    ]
    return [*report.get("activations", ()), *(report.get("small_uses") or ()), *runs]


OUTSIDE_KINDS = ("long", "short", "fixed", "cold")


def _uses_by_kind(report: Mapping) -> list[tuple[str, dict]]:
    """The uses of :func:`_uses_of`, each with what found it: ``long`` (a long
    small use, or a use of a small signature), ``short`` (another small use),
    ``fixed`` (any other activation) or ``cold`` (a run of a cold appliance)."""
    listed = len(report.get("activations", ()))
    small = listed + len(report.get("small_uses") or ())

    def kind(i: int, u: Mapping) -> str:
        if i >= small:
            return "cold"
        if u.get("long") or u.get("small"):
            return "long"
        return "fixed" if i < listed else "short"

    return [(kind(i, u), u) for i, u in enumerate(_uses_of(report))]


def _covered(a: float, b: float, spans: Sequence[tuple[float, float]]) -> float:
    """The seconds of ``[a, b)`` within the union of ``spans``."""
    total, at = 0.0, a
    for x, y in sorted(spans):
        x, y = max(x, at), min(y, b)
        if y > x:
            total += y - x
            at = y
    return total


def _similar(power: float, ref: float) -> bool:
    return abs(power - ref) <= FREE_POWER_TOL * ref


def _same(u: Mapping, v: Mapping) -> bool:
    """Two analyses found the same use: similar power, each covering half of
    the other."""
    shared = min(u["end"], v["end"]) - max(u["start"], v["start"])
    return (
        _similar(u["power_w"], v["power_w"])
        and shared >= FREE_COVER * (u["end"] - u["start"])
        and shared >= FREE_COVER * (v["end"] - v["start"])
    )


def free_score(
    runs: Sequence,
    power_w: float,
    hidden: Mapping,
    visible: Mapping,
    solar=lambda ts: False,
) -> dict:
    """One device on one day, without the registry.

    ``runs``: its true uses; ``power_w``: its usual power; ``hidden``: the
    report of the day with the device left in the curve; ``visible``: the
    real report (the device subtracted). A use is **found** when the
    hidden analysis' uses of similar power (``FREE_POWER_TOL`` of the use's
    own) cover ``FREE_COVER`` of it. The **detections** are the uses of the
    hidden analysis of the device's power that the real analysis does not
    have (those are other appliances); one is **true** when the device's
    runs cover ``FREE_COVER`` of it. ``solar(ts)``: the panels produce at
    ``ts``; the counts are also given apart for the uses (and detections)
    that start with and without solar production.
    """
    uses = _uses_of(hidden)
    others = _uses_of(visible)
    out = {k: {"uses": 0, "found": 0, "detections": 0, "true": 0} for k in ("all", "no_solar", "solar")}

    def count(ts: float, what: str) -> None:
        out["all"][what] += 1
        out["solar" if solar(ts) else "no_solar"][what] += 1

    for r in runs:
        count(r.start, "uses")
        spans = [x for u in uses if _similar(u["power_w"], r.power_w) for x in _spans(u)]
        if _covered(r.start, r.end, spans) >= FREE_COVER * (r.end - r.start):
            count(r.start, "found")
    truth = [(r.start, r.end) for r in runs]
    for u in uses:
        if not _similar(u["power_w"], power_w) or any(_same(u, v) for v in others):
            continue
        count(u["start"], "detections")
        on = _spans(u)
        if sum(_covered(a, b, truth) for a, b in on) >= FREE_COVER * sum(b - a for a, b in on):
            count(u["start"], "true")
    return out


def _free_merge(parts: Sequence[Mapping]) -> dict:
    """The registry-free score over the days: recall and precision overall
    (top level) and under ``no_solar`` / ``solar``."""

    def total(key: str) -> dict:
        t = {w: sum(p[key][w] for p in parts) for w in ("uses", "found", "detections", "true")}
        t["recall"] = round(t["found"] / t["uses"], 3) if t["uses"] else None
        t["precision"] = round(t["true"] / t["detections"], 3) if t["detections"] else None
        return t

    return {**total("all"), "no_solar": total("no_solar"), "solar": total("solar")}


def _solar_hours(report: Mapping):
    """``solar(ts)`` from a report's curve: the production of the bucket of
    ``ts`` is above ``PV_QUIET_W``."""
    rows = report.get("curve") or []
    ts = [r["t"] for r in rows]

    def solar(t: float) -> bool:
        i = bisect.bisect_right(ts, t) - 1
        return i >= 0 and (rows[i].get("pv") or 0) > PV_QUIET_W

    return solar


# ---------------------------------------------------------------------------
# cold appliances (#89)
# ---------------------------------------------------------------------------
@dataclasses.dataclass
class Teach:
    """A plug that teaches a small appliance for its first ``days`` days,
    then goes away (#80); ``days`` None: it teaches on every day and never
    finishes (``--rehearse``, #222)."""

    entity: str
    name: str
    days: int | None
    points: list  # its readings, W
    # day -> the plug's ground truth in a stored report of the service
    # (``--service-reports``): what the house curve showed of its runs that day
    stored: dict = dataclasses.field(default_factory=dict)

    def known(self, summaries: Mapping[str, Mapping], day: str) -> Mapping[str, Mapping]:
        """The days a template is learned from on ``day``: those analysed
        here; with stored reports of the service, the days they store
        before it instead, as the service has them (what the house curve
        showed of each run, observed by the add-on of that night)."""
        if not self.stored:
            return summaries
        return {d: {teaching.GROUND_TRUTH_KEY: [g]} for d, g in self.stored.items() if d < day}

    @property
    def appliance(self) -> dict:
        return {"key": self.name, "name": self.name, "teacher": {"entity_id": self.entity}}


def _state_truth(entity: str, on_state: str, hist, days, i: int, reports, config: AnalysisConfig) -> dict:
    """The ground truth of day ``i`` of an appliance followed by its
    operation state (#142): its whole runs on the day's curve, the hours
    after midnight from the next day's report when it is there."""
    day, start, end = days[i]
    teacher = {"entity_id": entity, "mode": teaching.STATE, "on_states": [on_state]}
    following = reports.get(days[i + 1][0]) if i + 1 < len(days) else None
    until = end + config.cycles.lookahead_s if following else end
    after = [p for p in teaching.residual_curve(following or {}, entity) if p[0] < until]
    states = window({entity: hist.get(entity, ())}, start - config.context_s, until)
    return teaching.day_state_truth(
        entity, teacher, states, reports[day], start, end, after=after, until=until
    )


def _learner(entity: str, on_state: str) -> dict:
    """The appliance a ``--learn-state`` state stands for."""
    teacher = {"entity_id": entity, "mode": teaching.STATE, "on_states": [on_state]}
    return {"key": entity, "name": entity, "sources": [], "teacher": teacher}


def _in_order(
    windows, config, days, hour, log=None, teach=(), taught=None, aheads=None, learners=(), hist=None
) -> tuple[dict[str, dict], dict]:
    """``(reports, registry)``: the days analysed in order, each one with
    the cold appliances the days before it taught and the long small uses
    that came back in them (#110). ``teach``: the plugs that teach first
    (:class:`Teach`), as the add-on does it; ``taught`` (a dict) receives,
    per plug, its days of teaching, its learning status at the end of them
    and the signature made. ``aheads``: per day, the hours after it, read
    for the cycles (#131). ``learners``: ``(entity, state)`` of the
    appliances that learn from their operation state (#142), read in
    ``hist``: each day is analysed with what their runs of the days before
    taught (#130), as the add-on does."""
    reports: dict[str, dict] = {}
    summaries: dict[str, dict] = {}
    registry = None
    seen = {t.entity: [] for t in teach}  # the days each plug taught
    truths_of: dict[str, dict[str, dict]] = {}  # day -> entity -> the state's ground truth
    for i, (day, start, end) in enumerate(days):
        loads = []
        for load in config.switched_loads:
            state = next((s for e, s in learners if e == load.entity_id), None)
            if state is not None and load.measure == RUN:
                known = {
                    d: {**summaries[d], teaching.GROUND_TRUTH_KEY: list(truths_of[d].values())}
                    for d in summaries
                }
                found = teaching.envelope_of(
                    _learner(load.entity_id, state), load.entity_id, known, registry, config.smallest_step_w()
                )
                load = dataclasses.replace(load, envelope=Envelope.from_dict(found) if found else None)
            loads.append(load)
        truths = []
        watch = []
        for t in teach:
            if t.days is not None and len(seen[t.entity]) >= t.days:
                continue  # the plug is gone
            gt = teaching.day_truth(t.name, t.entity, t.points, start, end)
            if not gt["covered_s"]:
                continue
            runs = [Run.from_dict(r) for r in gt["runs"]]
            small = [r for r in runs if r.power_w < config.smallest_step_w()]
            if small:  # as the service (``_taught_watch``): no small run, no rehearsal (#222)
                watch.append(teaching.watch_of(t.appliance, small, t.known(summaries, day), day, t.points))
            truths.append(gt)
            seen[t.entity].append(day)
        cfg = dataclasses.replace(
            config,
            switched_loads=loads,
            cold_models=cold_models(registry) if config.cold_config() is not None else [],
            small_models=small_models(registry),
            variable_models=variable_models(registry),
            variable_others=variable_others(registry),
            taught_watch=watch,
        )
        reports[day] = analyze(windows[day], cfg, start, end, local_hour=hour, ahead=(aheads or {}).get(day))
        watched = reports[day].pop("taught", None)
        if truths:
            teaching.attach(truths, watched)
            reports[day][teaching.GROUND_TRUTH_KEY] = truths
        summaries[day] = {k: v for k, v in reports[day].items() if k != "curve"}
        # the day's runs of the learners, and the day before's read again
        # now that the hours after its midnight are analysed
        for j in (i - 1, i) if learners else ():
            if j >= 0:
                truths_of[days[j][0]] = {
                    e: _state_truth(e, s, hist or {}, days[: i + 1], j, reports, config) for e, s in learners
                }
        registry = update_registry(registry, summaries, end, local_hour=hour)
        for t in teach:
            if not (seen[t.entity] and seen[t.entity][-1] == day and len(seen[t.entity]) == t.days):
                continue
            # the last day of teaching: finished whatever the score, the plug goes away
            floor = visible_w(list(summaries.values()))
            args = (t.appliance, summaries, registry, end, config.smallest_step_w())
            info = {"days": list(seen[t.entity])}
            info["status"] = teaching.status(*args, visible_w=floor, adaptive=True)
            try:
                sig, _, _ = teaching.apply(*args, visible_w=floor, adaptive=True, force=True)
                info["signature"] = sig["id"]
            except teaching.TeachingError as err:
                info["error"] = err.code
            if taught is not None:
                taught[t.entity] = info
        if log:
            log(f"{day}: analysed in {reports[day]['quality']['compute_s']} s")
    return reports, registry or {}


def taught_score(t: Teach, info: Mapping | None, days, reports: Mapping[str, Mapping]) -> dict:
    """A taught appliance over the export (#80): what its teaching gave, and
    on the days after it (the plug only the truth again) each run of the
    plug against the uses its taught signature found (the rule of the
    add-on's own score, :func:`teaching.evaluate_small`)."""
    info = dict(info or {})
    status = info.get("status") or {}
    small = status.get("small") or {}
    out = {
        "entity_id": t.entity,
        "name": t.name,
        "teach_days": info.get("days") or [],
        "learned": status.get("learned"),
        "state": small.get("state"),
        "template": small.get("template"),
        "observed": small.get("observed"),
        "seen": small.get("seen"),
        "rehearsal": small.get("evaluation"),
        "signature": info.get("signature"),
        "error": info.get("error"),
    }
    sid = info.get("signature")
    if not sid:
        return out
    usual = (small.get("template") or {}).get("power_w")
    plug_w = (status.get("learned") or {}).get("power_w")
    parts, sessions, false = [], [], []
    for day, start, end in days:
        if day <= out["teach_days"][-1]:
            continue
        gt = teaching.day_truth(t.name, t.entity, t.points, start, end)
        if not gt["covered_s"]:
            continue
        dets = [a for a in reports[day].get("activations") or [] if a.get("taught") == sid]
        covered = [(float(a), float(b)) for a, b in gt["covered"]]
        parts.append({"day": day, **teaching.evaluate_small(gt["runs"], dets, covered, plug_w)})
        spans = [(d["start"], d["end"]) for d in dets]
        for r in gt["runs"]:
            one = teaching.evaluate_small([r], dets, covered)
            sessions.append(
                {
                    "start": r["start"],
                    "end": r["end"],
                    "power_w": r["power_w"],
                    "found": bool(one["found"]),
                    "covered": round(_covered(r["start"], r["end"], spans) / (r["end"] - r["start"]), 3),
                }
            )
        truth = [(r["start"], r["end"]) for r in gt["runs"]]
        for d in dets:
            if _covered(d["start"], d["end"], truth) < FREE_COVER * (d["end"] - d["start"]):
                false.append({k: d.get(k) for k in ("start", "end", "power_w", "reactive_var", "how")})
    out["held_out"] = {
        "days": [p["day"] for p in parts],
        **teaching.merge_small(parts),
        "per_day": parts,
        "sessions": sessions,
        "false_uses": false,
        "template_power_w": usual,
    }
    return out


TEMPLATE_KEYS = ("on_w", "off_w", "tol_w", "min_s", "max_s", "reactive_var")


def rehearsal_score(t: Teach, days, reports: Mapping[str, Mapping]) -> dict:
    """A plug that teaches on every day and never finishes (``--rehearse``,
    #222), as a plug teaches in the service: per day its runs, the template
    learned from the days before (what the house curve showed of the runs)
    and the rehearsal of that template, which is what the service's report
    stores as ``ground_truth[].detections`` (None: not rehearsed, no small
    run that day or no template yet); its score against the runs
    (:func:`teaching.evaluate_small`, the add-on's), and the learning
    status the add-on would show after the last day
    (:func:`teaching.small_status`)."""
    taught: dict[str, Mapping] = {}
    for day, _, _ in days:
        for gt in reports[day].get(teaching.GROUND_TRUTH_KEY) or []:
            if gt.get("key") == t.name and gt.get("entity_id") == t.entity and gt.get("covered_s"):
                taught[day] = gt
    status = teaching.small_status(taught)
    scores = {p["day"]: p for p in status["per_day"]}
    analysed = {d: {teaching.GROUND_TRUTH_KEY: [g]} for d, g in taught.items()}
    per_day = []
    for day, gt in taught.items():
        earlier = teaching.truth_days(t.known(analysed, day), t.name, t.entity)
        template = tg.learn(teaching.observations({d: g for d, g in earlier.items() if d < day}))
        part = {
            "day": day,
            "runs": [{k: r.get(k) for k in ("start", "end", "power_w")} for r in gt.get("runs") or []],
            "template": None if template is None else {k: template.get(k) for k in TEMPLATE_KEYS},
            "detections": _rehearsal(gt.get("detections")),
            **({"score": {k: v for k, v in scores[day].items() if k != "day"}} if day in scores else {}),
        }
        if day in t.stored:  # the service's own rehearsal of that day, to compare
            theirs = _rehearsal(t.stored[day].get("detections"))
            part["service"] = {"detections": theirs, "same": _same_spans(part["detections"], theirs)}
        per_day.append(part)
    compared = [p["service"]["same"] for p in per_day if "service" in p]
    return {
        "entity_id": t.entity,
        "name": t.name,
        "days": list(taught),
        "state": status["state"],
        "template": status["template"],
        "observed": status["observed"],
        "seen": status["seen"],
        "evaluation": status["evaluation"],
        **({"service_same": [sum(compared), len(compared)]} if compared else {}),
        "per_day": per_day,
    }


def _rehearsal(dets: Sequence[Mapping] | None) -> list[dict] | None:
    """The rehearsed detections of a ground truth, as listed (None: not
    rehearsed)."""
    if dets is None:
        return None
    return [{k: d.get(k) for k in ("start", "end", "power_w", "how", "on", "off")} for d in dets]


SAME_SPAN_S = 60.0  # two rehearsals are the same when their uses start and end within a minute


def _same_spans(ours: Sequence[Mapping] | None, theirs: Sequence[Mapping] | None) -> bool:
    """Whether two rehearsals of a day are the same: both absent, or the
    same uses one by one, their ends within :data:`SAME_SPAN_S`."""
    if ours is None or theirs is None:
        return ours is None and theirs is None
    a = sorted((float(d["start"]), float(d["end"])) for d in ours)
    b = sorted((float(d["start"]), float(d["end"])) for d in theirs)
    return len(a) == len(b) and all(
        abs(x0 - y0) <= SAME_SPAN_S and abs(x1 - y1) <= SAME_SPAN_S
        for (x0, x1), (y0, y1) in zip(a, b, strict=True)
    )


def stored_truths(reports: Mapping[str, Mapping], entity: str, key: str) -> dict[str, dict]:
    """``{day: ground truth}`` of a plug that teaches, in stored reports of
    the service, the key made the benchmark's (``key``)."""
    out = {}
    for day, report in reports.items():
        for gt in report.get(teaching.GROUND_TRUTH_KEY) or []:
            if gt.get("entity_id") == entity and gt.get("mode") != teaching.STATE and gt.get("covered_s"):
                out[day] = {**gt, "key": key}
    return dict(sorted(out.items()))


def load_reports(path: str) -> dict[str, dict]:
    """``{day: report}`` of a folder of daily reports of the service
    (``GET /api/report/<day>`` of the add-on, one JSON file each)."""
    out = {}
    for f in sorted(pathlib.Path(path).glob("*.json")):
        try:
            report = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(report, dict) and isinstance(report.get("day"), str):
            out[report["day"]] = report
    return out


def _cold_energy_kwh(item: Mapping, a: float, b: float) -> tuple[float, float]:
    """``(energy, estimated part)`` of a cold appliance within ``[a, b)``."""
    runs = sum(max(0.0, min(b, c["end"]) - max(a, c["start"])) for c in item.get("cycles") or ())
    est = sum(
        e["power_w"] * max(0.0, min(b, e["end"]) - max(a, e["start"])) for e in item.get("estimated") or ()
    )
    return (item["power_w"] * runs + est) / 3.6e6, est / 3.6e6


def cold_score(
    runs: Sequence,
    span: tuple[float, float] | None,
    hidden: Mapping,
    visible: Mapping,
    solar=lambda ts: False,
) -> dict | None:
    """The cold appliance a hidden device adds, on one day.

    Among the cold appliances of the hidden analysis that the real one does
    not have (other steps, :func:`nilm_core.cold.alike`, or runs that do
    not cover the device's), the one whose runs cover the device's the
    most; None when there is none. A run of the
    device is **found** when the appliance's runs cover ``FREE_COVER`` of
    it, a run of the appliance is **true** when the device's cover
    ``FREE_COVER`` of it (overall, and apart from / during the solar
    hours). ``span``: when the device's meter reported on that day; the
    energies are those within it."""
    truth = [(r.start, r.end) for r in runs]

    def cover(item: Mapping) -> float:
        spans = [(c["start"], c["end"]) for c in item.get("cycles") or ()]
        return sum(_covered(a, b, spans) for a, b in truth)

    # not the device's: the real analysis has it too, and its runs there
    # cover the device's as well (half as much at least)
    others = visible.get("cold") or ()
    new = [
        c
        for c in hidden.get("cold") or ()
        if not any(alike(c, o) is not None and cover(o) >= 0.5 * cover(c) for o in others)
    ]
    if not new:
        return None
    item = max(new, key=cover)
    spans = [(c["start"], c["end"]) for c in item.get("cycles") or ()]
    out = {k: {"uses": 0, "found": 0, "detections": 0, "true": 0} for k in ("all", "no_solar", "solar")}

    def count(ts: float, what: str) -> None:
        out["all"][what] += 1
        out["solar" if solar(ts) else "no_solar"][what] += 1

    for a, b in truth:
        count(a, "uses")
        if _covered(a, b, spans) >= FREE_COVER * (b - a):
            count(a, "found")
    a, b = span or (hidden["start"], hidden["end"])
    for x, y in spans:
        if not a <= x < b:
            continue  # the device's meter did not report yet (or no longer): nothing to compare with
        count(x, "detections")
        if _covered(x, y, truth) >= FREE_COVER * (y - x):
            count(x, "true")
    energy, estimated = _cold_energy_kwh(item, a, b)
    out["energy_kwh"] = energy
    out["estimated_kwh"] = estimated
    out["truth_kwh"] = sum(r.energy_kwh for r in runs)
    out["whole_day"] = b - a >= 0.95 * (hidden["end"] - hidden["start"])
    out["model"] = {k: item.get(k) for k in ("power_w", "on_w", "off_w", "on_s", "period_s", "duty")}
    return out


def _cold_merge(parts: Sequence[Mapping | None], days: int, signature: Mapping | None) -> dict:
    """The cold score over the days. ``energy_ratio``: over the days the
    device's meter covered; ``worst_day_ratio``: the daily ratio farthest
    from 1 among them."""
    found = [p for p in parts if p]
    out = _free_merge(found) if found else {}
    whole = [p for p in found if p["whole_day"] and p["truth_kwh"] > 0]
    ratios = [p["energy_kwh"] / p["truth_kwh"] for p in whole]
    truth = sum(p["truth_kwh"] for p in whole)
    energy = sum(p["energy_kwh"] for p in whole)
    return {
        **out,
        "days": days,  # with runs of the device
        "days_followed": len(found),
        "energy_days": len(whole),
        "truth_kwh": round(truth, 3),
        "energy_kwh": round(energy, 3),
        "estimated_share": round(sum(p["estimated_kwh"] for p in whole) / energy, 3) if energy else None,
        "energy_ratio": round(energy / truth, 3) if truth else None,
        "worst_day_ratio": round(max(ratios, key=lambda r: abs(r - 1)), 3) if ratios else None,
        "model": found[-1]["model"] if found else None,
        # what the registry of the hidden analyses proposes for it
        "signature": signature,
    }


def _cold_signatures(registry: Mapping) -> list[dict]:
    """The cold signatures of a registry, as the result gives them."""
    keys = ("id", "power_w", "on_w", "off_w", "on_s", "period_s", "duty", "count", "days_seen")
    keys = (*keys, "energy_kwh", "estimated_kwh")
    return [
        {k: s.get(k) for k in keys}
        for s in registry.get("signatures") or []
        if (s.get("kind"), s.get("band")) == COLD
    ]


def _meter_span(points: Sequence, start: float, end: float) -> tuple[float, float] | None:
    """From the first to the last reading of a device's meter within the
    day (the whole day when it reported before and after it)."""
    known = [t for t, v in points if v is not None]
    i, j = bisect.bisect_left(known, start), bisect.bisect_right(known, end)
    if i >= j:
        return None
    return (start if i > 0 else known[i]), (end if j < len(known) else known[j - 1])


# ---------------------------------------------------------------------------
# a plug that is only the truth (#110)
# ---------------------------------------------------------------------------
def truth_score(
    runs: Sequence,
    power_w: float,
    shortest_s: float,
    span: tuple[float, float] | None,
    report: Mapping,
    solar=lambda ts: False,
    reactive_var: float | None = None,
) -> dict:
    """An appliance left in the curve, on one day: the analysis' uses
    against the runs of its plug.

    ``runs``: the plug's runs of the day; ``power_w`` and ``shortest_s``:
    the appliance's usual power and its shortest run over the export;
    ``span``: when the plug reported on that day; ``report``: the real
    analysis. See the module for found, whole, detections and true.
    ``reactive_var``: the appliance's reactive power (#112); the score is
    then also given without the detections that have another one
    (``reactive``). ``kinds``: the uses of the appliance's power by kind,
    whatever their length (``shortest_s`` plays no part), and their energy
    outside the plug's runs (#236)."""
    uses = _uses_of(report)
    out = {
        k: {
            "uses": 0,
            "found": 0,
            "whole": 0,
            "detections": 0,
            "true": 0,
            "long_detections": 0,
            "long_true": 0,
        }
        for k in ("all", "no_solar", "solar")
    }

    def count(ts: float, what: str) -> None:
        out["all"][what] += 1
        out["solar" if solar(ts) else "no_solar"][what] += 1

    sessions = []
    for r in runs:
        count(r.start, "uses")
        near = [u for u in uses if _similar(u["power_w"], r.power_w)]
        spans = [x for u in near for x in _spans(u)]
        part = _covered(r.start, r.end, spans) / (r.end - r.start)
        if part >= FREE_COVER:
            count(r.start, "found")
        this = {"start": r.start, "end": r.end, "power_w": r.power_w}
        whole = any(_same(u, this) for u in near)  # the power compared with the run's, as for found
        if whole:
            count(r.start, "whole")
        sessions.append(
            {
                "start": round(r.start),
                "end": round(r.end),
                "power_w": round(r.power_w),
                "whole": whole,
                "covered": round(part, 3),
            }
        )
    truth = [(r.start, r.end) for r in runs]
    a, b = span or (report["start"], report["end"])
    energy = small = 0.0
    kept: list[tuple[float, float, float]] = []  # the detections: start, end, power
    mine: list[tuple[float, float, float]] = []  # ... those of the appliance's reactive power
    own = {"detections": 0, "true": 0}
    for u in uses:
        if not _similar(u["power_w"], power_w) or not a <= u["start"] < b:
            continue
        if u["end"] - u["start"] < FREE_COVER * shortest_s:
            continue
        long = bool(u.get("long") or u.get("small"))  # a long small use, listed or of a signature
        count(u["start"], "detections")
        if long:
            count(u["start"], "long_detections")
        kwh = u["power_w"] * (min(u["end"], b) - u["start"]) / 3.6e6
        energy += kwh
        kept.append((u["start"], min(u["end"], b), u["power_w"]))
        if u.get("small"):
            small += kwh  # an activation of a signature of kind small
        on = _spans(u)
        true = sum(_covered(x, y, truth) for x, y in on) >= FREE_COVER * sum(y - x for x, y in on)
        if true:
            count(u["start"], "true")
            if long:
                count(u["start"], "long_true")
        if reactive_var is not None and same_reactive(u.get("reactive_var"), reactive_var):
            mine.append(kept[-1])
            own["detections"] += 1
            own["true"] += true
    out["reported_s"] = b - a
    out["kinds"] = _by_kind(report, power_w, (a, b), truth)
    if reactive_var is not None:
        out["reactive"] = {
            **own,
            "kinds": _by_kind(report, power_w, (a, b), truth, reactive_var),
            "inside_kwh": _inside_ws(mine, truth) / 3.6e6,
            "outside_kwh": sum(w * (y - x - _covered(x, y, truth)) for x, y, w in mine) / 3.6e6,
        }
    out["energy_kwh"] = energy
    # of that energy: what lies within the plug's runs (two detections at the same
    # time count once, the larger) and what lies outside them (other appliances)
    out["inside_kwh"] = _inside_ws(kept, truth) / 3.6e6
    out["outside_kwh"] = sum(w * (y - x - _covered(x, y, truth)) for x, y, w in kept) / 3.6e6
    out["signature_kwh"] = small
    out["truth_kwh"] = sum(r.energy_kwh for r in runs)
    out["sessions"] = sessions  # each run of the plug: found whole, and the share covered
    return out


def _by_kind(
    report: Mapping,
    power_w: float,
    span: tuple[float, float],
    truth: Sequence[tuple[float, float]],
    reactive_var: float | None = None,
) -> dict[str, dict]:
    """The uses of similar power that start in ``span``, by kind: how many,
    how many are the appliance's (its runs cover half of them) and their
    energy outside its runs. No minimum length: a short use weighs what it
    consumed, and what counts does not depend on the plug's runs (#236).
    With ``reactive_var``, without the uses that have another one."""
    a, b = span
    out = {k: {"uses": 0, "true": 0, "kwh": 0.0} for k in OUTSIDE_KINDS}
    for kind, u in _uses_by_kind(report):
        if not _similar(u["power_w"], power_w) or not a <= u["start"] < b:
            continue
        if reactive_var is not None and not same_reactive(u.get("reactive_var"), reactive_var):
            continue
        on = _spans(u)
        k = out[kind]
        k["uses"] += 1
        k["true"] += sum(_covered(x, y, truth) for x, y in on) >= FREE_COVER * sum(y - x for x, y in on)
        while_known = [(x, min(y, b)) for x, y in on if x < b]
        k["kwh"] += u["power_w"] * sum(y - x - _covered(x, y, truth) for x, y in while_known) / 3.6e6
    return out


def _outside_merge(parts: Sequence[Mapping], truth: float, reported_s: float) -> dict:
    """The energy outside the plug's runs over the days, by kind (#236): the
    total leaves the runs of the cold appliances out."""

    def energy(kwh: float) -> dict:
        return {
            "kwh": round(kwh, 3),
            "ratio": round(kwh / truth, 3) if truth else None,
            "kwh_per_day": round(kwh * 86400 / reported_s, 3) if reported_s else None,
        }

    kinds = {k: {w: sum(p[k][w] for p in parts) for w in ("uses", "true", "kwh")} for k in OUTSIDE_KINDS}
    return {
        **energy(sum(v["kwh"] for k, v in kinds.items() if k != "cold")),
        "kinds": {k: {"uses": v["uses"], "true": v["true"], **energy(v["kwh"])} for k, v in kinds.items()},
    }


def _inside_ws(uses: Sequence[tuple[float, float, float]], runs: Sequence[tuple[float, float]]) -> float:
    """The energy (W.s) of ``uses`` (``(start, end, power)``) within ``runs``:
    where several uses are on at once, the largest one alone."""
    total = 0.0
    for a, b in runs:
        cuts = sorted({a, b, *(t for x, y, _ in uses for t in (x, y) if a < t < b)})
        for x, y in zip(cuts, cuts[1:], strict=False):
            total += max((w for u0, u1, w in uses if u0 <= x and y <= u1), default=0.0) * (y - x)
    return total


def _truth_merge(parts: Sequence[Mapping], signature: Mapping | None) -> dict:
    """The truth score over the days."""

    def total(key: str) -> dict:
        counts = ("uses", "found", "whole", "detections", "true", "long_detections", "long_true")
        t = {w: sum(p[key][w] for p in parts) for w in counts}
        t["recall"] = round(t["found"] / t["uses"], 3) if t["uses"] else None
        t["whole_recall"] = round(t["whole"] / t["uses"], 3) if t["uses"] else None
        t["precision"] = round(t["true"] / t["detections"], 3) if t["detections"] else None
        return t

    truth = sum(p["truth_kwh"] for p in parts)
    energy = sum(p["energy_kwh"] for p in parts)
    inside = sum(p["inside_kwh"] for p in parts)
    outside = sum(p["outside_kwh"] for p in parts)
    reported_s = sum(p["reported_s"] for p in parts)
    with_q = [p["reactive"] for p in parts if p.get("reactive")]
    reactive = {}
    if with_q:  # without the detections of another reactive power (#112)
        n, ok = sum(p["detections"] for p in with_q), sum(p["true"] for p in with_q)
        q_in, q_out = sum(p["inside_kwh"] for p in with_q), sum(p["outside_kwh"] for p in with_q)
        reactive = {
            "reactive": {
                "detections": n,
                "true": ok,
                "precision": round(ok / n, 3) if n else None,
                "inside_kwh": round(q_in, 3),
                "outside_kwh": round(q_out, 3),
                "inside_ratio": round(q_in / truth, 3) if truth else None,
                "outside_ratio": round(q_out / truth, 3) if truth else None,
                "outside": _outside_merge([p["kinds"] for p in with_q], truth, reported_s),
            }
        }
    return {
        **total("all"),
        "no_solar": total("no_solar"),
        "solar": total("solar"),
        "truth_kwh": round(truth, 3),
        "energy_kwh": round(energy, 3),
        "energy_ratio": round(energy / truth, 3) if truth else None,
        # the detections' energy within the plug's runs (how much of the appliance
        # is found) and outside them (what is not the appliance), against the plug's
        "inside_kwh": round(inside, 3),
        "outside_kwh": round(outside, 3),
        "inside_ratio": round(inside / truth, 3) if truth else None,
        # (of those that last half the plug's shortest run: not comparable between day sets)
        "outside_ratio": round(outside / truth, 3) if truth else None,
        # ... the comparable figure: every use of that power, by kind (#236)
        "reported_days": round(reported_s / 86400, 2),
        "outside": _outside_merge([p["kinds"] for p in parts], truth, reported_s),
        # of the detections' energy: what a signature of kind small carries
        "signature_kwh": round(sum(p["signature_kwh"] for p in parts), 3),
        "signature": signature,
        **reactive,
        # each run of the plug, and each day's energies (to sum over some of the days)
        "sessions": [s for p in parts for s in p.get("sessions") or ()],
        "per_day": [
            {
                "day": p["day"],
                **{k: p["all"][k] for k in ("uses", "found", "whole", "detections", "true")},
                **{k: round(p[k], 4) for k in ("truth_kwh", "inside_kwh", "outside_kwh")},
            }
            for p in parts
            if "day" in p
        ],
    }


# the plug of an appliance reports later than the grid meter, and the
# appliance may switch in two stages: the reactive power is compared well
# before and well after each edge of its runs
EDGE_BEFORE_S = (150.0, 45.0)  # from, to: before the plug's edge
EDGE_AFTER_S = (15.0, 105.0)  # ... after it


def truth_reactive(hist: Mapping, config: AnalysisConfig, runs: Sequence) -> float | None:
    """The reactive power of an appliance left in the curve (#112): the
    median change of the grid's reactive power at the edges of its plug's
    runs (minus the change at an end). None without a sensor for it, or
    when no edge could be measured."""
    if not _reads_reactive(config) or not runs:
        return None

    def series(entity, invert=False):
        if not entity:
            return None
        return scaled(parse_numeric(hist.get(entity, [])), config.scales.get(entity, 1.0), invert)

    grid = sum_series(
        [series(e, config.grid_invert) for e in (config.grid_entity, *config.extra_grid_entities)]
    )
    samples = build_samples(grid=grid, grid_export=series(config.grid_export_entity))
    reactive = reactive_of(hist, config, samples)
    found = []
    for r in runs:
        for ts, sign in ((r.start, 1.0), (r.end, -1.0)):
            change = reactive.between(
                (ts - EDGE_BEFORE_S[0], ts - EDGE_BEFORE_S[1]), (ts + EDGE_AFTER_S[0], ts + EDGE_AFTER_S[1])
            )
            if change is not None:
                found.append(sign * change[0])
    return statistics.median(found) if found else None


CYCLE_MIN_RUN_S = 600.0  # a shorter run of a connected appliance is not a cycle


def state_learning(
    entity: str,
    on_state: str,
    hist: Mapping[str, Sequence[tuple[float, str]]],
    days,
    reports: Mapping[str, Mapping],
    registry: Mapping,
    config: AnalysisConfig,
) -> dict:
    """An appliance followed by its operation state, learning from it as in
    the add-on (#142): the ground truth of each day (its whole runs on the
    curve, the hours after midnight from the next day's report, as the
    add-on reads its stored days again), then the add-on's own learning
    status over the days, and whether *Finish* would be offered."""
    appliance = _learner(entity, on_state)
    summaries = {}
    for i, (day, _, _) in enumerate(days):
        truth = _state_truth(entity, on_state, hist, days, i, reports, config)
        summary = {k: v for k, v in reports[day].items() if k != "curve"}
        summaries[day] = {**summary, teaching.GROUND_TRUTH_KEY: [truth]}
    status = teaching.status(
        appliance,
        summaries,
        registry,
        days[-1][2] if days else 0.0,
        config.smallest_step_w(),
        visible_w=visible_w(list(summaries.values())),
        adaptive=config.adaptive_threshold,
    )
    learned, found = status.get("learned") or {}, (status.get("evaluation") or {}).get("found", 0)
    runs = [r for s in summaries.values() for r in s[teaching.GROUND_TRUTH_KEY][0]["runs"]]
    return {
        "entity_id": entity,
        "state": on_state,
        "days": status["days"],
        "runs": [
            {k: r.get(k) for k in ("start", "end", "kind", "power_w", "energy_kwh", "cut") if k in r}
            for r in runs
        ],
        "learned": status.get("learned"),
        "signature": status.get("signature"),
        "conflict": status.get("conflict"),
        "evaluation": status.get("evaluation"),
        "finish": bool(
            learned.get("recognisable")
            and not status.get("conflict")
            and not status.get("blocked")
            and found >= teaching.STATE_MIN_FOUND
        ),
    }


def _halves(a0: float, a1: float, b0: float, b1: float) -> bool:
    """Whether two spans overlap by half of the shorter."""
    return min(a1, b1) - max(a0, b0) > 0.5 * min(a1 - a0, b1 - b0)


def state_runs(
    states: Sequence[tuple[float, str]], on_state: str, start: float, end: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """``(runs, covered)`` of a connected appliance's operation state within
    ``[start, end)``: the periods in ``on_state`` of at least
    ``CYCLE_MIN_RUN_S`` that start in it, and the periods its state was known."""
    states = sorted(states)
    runs = [
        (a, b)
        for a, b in state_intervals(states, (on_state,), end + 6 * 3600.0)
        if start <= a < end and b - a >= CYCLE_MIN_RUN_S
    ]
    covered: list[tuple[float, float]] = []
    for (t, v), nxt in zip(states, [*states[1:], (end, "")], strict=True):
        a, b = max(t, start), min(nxt[0], end)
        if b > a and v not in UNAVAILABLE:
            if covered and covered[-1][1] >= a:
                covered[-1] = (covered[-1][0], b)
            else:
                covered.append((a, b))
    return runs, covered


def _residual(reports: Mapping[str, Mapping]) -> list[tuple[float, float]]:
    """The residual load of the reports' curves: the house without its
    sub-meters, estimates and switched loads."""
    return sorted(
        {
            (r["t"], r["house"] - r["submetered"] - r["estimated"] - sum(r["known"].values()))
            for rep in reports.values()
            for r in rep.get("curve") or []
            if r.get("house") is not None
        }
    )


def cycle_score(
    entity: str,
    on_state: str,
    hist: Mapping[str, Sequence[tuple[float, str]]],
    days,
    reports: Mapping[str, Mapping],
    registry: Mapping,
    reanalyse,
) -> dict:
    """A multi-phase appliance left in the curve, against its operation state
    (#26): its runs, the candidate cycles that overlap them (by half of the
    shorter), the ``multiphase`` signatures the registry made of the days,
    and for each one the days analysed again with it as a validated template
    (``reanalyse({id: phases})``): its recognised cycles (those found from
    their heatings alone apart), right when they overlap a run, the runs
    found, and their energy against what the curve drew above its baseline
    during those runs (the run mode of #79). The cycles outside the periods
    the state was known are counted apart (``unverified``)."""
    runs, covered = [], []
    for _, start, end in days:
        r, c = state_runs(hist.get(entity, ()), on_state, start, end)
        runs += r
        covered += c
    cands = [c for rep in reports.values() for c in rep.get("cycles") or []]
    points = _residual(reports)
    times = [t for t, _ in points]
    truth_kwh = {}
    for a, b in runs:
        _, segs = measure_run(points, a, b, times=times)
        truth_kwh[(a, b)] = sum(w * (y - x) for x, y, w in segs) / 3.6e6
    out_sigs = []
    for s in registry.get("signatures") or []:
        if (s.get("kind"), s.get("band")) != MULTIPHASE or not s.get("phases"):
            continue
        again = reanalyse({s["id"]: list(s["phases"])})
        skel = {
            (c["start"], c.get("template"))
            for rep in again.values()
            for c in rep["cycles"]
            if c.get("skeleton")
        }
        found: set = set()
        right = unverified = heatings = 0
        kwh = true_kwh = 0.0
        # a cycle that runs through midnight is in the activations of its two days (#131): once
        cycles: list[dict] = []
        for rep in again.values():
            for a in rep["activations"]:
                if not a.get("multiphase") or a.get("signature") != s["id"]:
                    continue
                if not any(_halves(a["start"], a["end"], c["start"], c["end"]) for c in cycles):
                    cycles.append(a)
        for a in cycles:
            if not any(_halves(a["start"], a["end"], x, y) for x, y in covered):
                unverified += 1
                continue
            heatings += (a["start"], s["id"]) in skel
            hit = next((r for r in runs if _halves(a["start"], a["end"], *r)), None)
            if hit is None:
                continue
            right += 1
            if hit not in found:
                found.add(hit)
                kwh += a["power_w"] * (a["end"] - a["start"]) / 3.6e6
                true_kwh += truth_kwh[hit]
        detections = right + sum(
            1
            for a in cycles
            if any(_halves(a["start"], a["end"], x, y) for x, y in covered)
            and not any(_halves(a["start"], a["end"], *r) for r in runs)
        )
        out_sigs.append(
            {
                "id": s["id"],
                "count": s.get("count"),
                "heatings": [
                    {"offset_s": p["offset_s"], "duration_s": p["duration_s"], "power_w": p["power_w"]}
                    for p in s["phases"]
                    if p.get("kind") == "heat"
                ],
                "detections": detections,
                "from_heatings": heatings,
                "right": right,
                "unverified": unverified,
                "found": len(found),
                "recall": len(found) / len(runs) if runs else None,
                "precision": right / detections if detections else None,
                "energy_ratio": kwh / true_kwh if true_kwh else None,
                "missed": [a for a, b in runs if (a, b) not in found],
            }
        )
    out_sigs.sort(key=lambda x: (-x["found"], -(x["precision"] or 0.0), x["id"]))
    return {
        "entity_id": entity,
        "state": on_state,
        "runs": len(runs),
        "candidates_found": sum(any(_halves(c["start"], c["end"], *r) for c in cands) for r in runs),
        "candidates": len(cands),
        "signatures": out_sigs,
    }


def _small_signatures(registry: Mapping) -> list[dict]:
    """The signatures of the long small uses (#110), as the result gives them."""
    keys = ("id", "power_w", "duration_s", "count", "days_seen", "energy_kwh")
    return [
        {k: s.get(k) for k in keys}
        for s in registry.get("signatures") or []
        if (s.get("kind"), s.get("band")) == SMALL
    ]


def _variable_signatures(registry: Mapping) -> list[dict]:
    """The signatures of the blocks of variable power (#109)."""
    keys = ("id", "power_w", "duty", "duration_s", "count", "days_seen", "energy_kwh")
    return [
        {k: s.get(k) for k in keys}
        for s in registry.get("signatures") or []
        if (s.get("kind"), s.get("band")) == VARIABLE
    ]


# ---------------------------------------------------------------------------
# the benchmark
# ---------------------------------------------------------------------------
def _energy(reports: Mapping[str, Mapping]) -> dict:
    """The house energy of the days by category, and each one's share. The
    cold appliances (#89), the long small uses (#110) and the blocks of
    variable power (#109) are apart from the other signatures."""
    total = defaultdict(float)
    for r in reports.values():
        e = r["energy_kwh"]
        cold = {c["id"] for c in r.get("cold") or ()}
        total["house"] += e["house"]
        total["submetered"] += e["submetered"]
        total["switched"] += sum(e["known"].values())
        small = {s["id"] for s in r.get("signatures") or () if s.get("kind") == SMALL[0]}
        variable = {s["id"] for s in r.get("signatures") or () if s.get("kind") == VARIABLE[0]}
        total["signatures"] += sum(v for k, v in e["signatures"].items() if k not in cold | small | variable)
        if variable:  # only with the option (#109)
            total["variable"] += sum(v for k, v in e["signatures"].items() if k in variable)
        if small:  # only once a long small use came back (#110)
            total["small"] += sum(v for k, v in e["signatures"].items() if k in small)
        if "cold" in r:
            total["cold"] += sum(v for k, v in e["signatures"].items() if k in cold)
        total["base"] += e["base"]
        total["unexplained"] += e["other"]
    house = total["house"]
    out = {k: round(v, 2) for k, v in total.items()}
    out["shares"] = {k: round(v / house, 3) for k, v in total.items() if k != "house"} if house > 0 else {}
    return out


def run(
    hist: Histories,
    config: AnalysisConfig,
    tz: dt.tzinfo | None = None,
    devices: Sequence[str] | None = None,
    log=None,
    truths: Sequence[tuple[str, str]] = (),
    teach: Sequence[tuple[str, str]] = (),
    teach_days: int = 4,
    cycles: Sequence[tuple[str, str]] = (),
    learners: Sequence[tuple[str, str]] = (),
    rehearse: Sequence[tuple[str, str]] = (),
    service_reports: Mapping[str, Mapping] | None = None,
) -> dict:
    """Analyse every whole day of ``hist``, then hide each measured device
    of ``config`` (``devices``: only those) on each day and score it.
    ``truths``: ``(entity, name)`` of the plugs that are only the truth
    (appliances left in the curve, #110), scored on the real analysis.
    ``teach``: ``(entity, name)`` of the plugs that teach a small appliance
    for their first ``teach_days`` days, then go away (#80). ``cycles``:
    ``(entity, state)`` of the connected multi-phase appliances whose
    operation state is only the truth (#26, :func:`cycle_score`); leave them
    out of ``config``'s switched loads. ``learners``: ``(entity, state)`` of
    the appliances followed by their operation state that learn from it
    (#142, :func:`state_learning`). ``rehearse``: ``(entity, name)`` of the
    plugs that teach a small appliance on every day and never finish, as in
    the service (#222, :func:`rehearsal_score`); with ``service_reports``
    (``{day: report}`` of the service) their templates are learned from the
    days the service stored, and each day is compared with the service's
    own rehearsal."""
    log = log or (lambda *_: None)

    def hour(ts: float) -> int:
        return dt.datetime.fromtimestamp(ts, tz).hour

    days = days_of([t for t, _ in hist.get(config.grid_entity, ())], tz)
    names = dict(selftest.candidates(config.submeters))
    chosen = [e for e in names if devices is None or e in devices]
    cold = config.cold_config() is not None
    ordered = config.adaptive_threshold  # the registry of the days before goes into each day

    # 1. the real analysis of each day (every sub-meter subtracted)
    windows: dict[str, Histories] = {}
    aheads: dict[str, Histories] = {}
    reports: dict[str, dict] = {}
    for day, start, end in days:
        # the window the service analyses a day on (``service._run_day``): its
        # context before the day, nothing after its end; and the hours
        # after it that the cycles alone read (#131)
        ahead = config.cycles.lookahead_s
        windows[day], aheads[day] = split_histories(window(hist, start - config.context_s, end + ahead), end)
    plan = [
        Teach(
            entity,
            name,
            n,
            [
                (t, None if v is None else v * config.scales.get(entity, 1.0))
                for t, v in parse_numeric(hist.get(entity, ()))
            ],
            stored_truths(service_reports or {}, entity, name) if n is None else {},
        )
        for plugs, n in ((teach, teach_days), (rehearse, None))
        for entity, name in (plugs if config.adaptive_threshold else ())
    ]
    taught: dict[str, dict] = {}
    if ordered:  # in order: each day with what the days before it taught
        reports, taught_registry = _in_order(
            windows, config, days, hour, log, plan, taught, aheads, learners, hist
        )
    else:
        for day, start, end in days:
            reports[day] = analyze(windows[day], config, start, end, local_hour=hour, ahead=aheads[day])
            log(f"{day}: analysed in {reports[day]['quality']['compute_s']} s")
    quality = {day: r["quality"]["meters"] for day, r in reports.items()}
    summaries = {d: {k: v for k, v in r.items() if k != "curve"} for d, r in reports.items()}
    now = days[-1][2] if days else 0.0
    # with a taught appliance, the registry is the one the days built in order: it has its signature
    registry = taught_registry if plan else update_registry(None, summaries, now, local_hour=hour)

    # 2. the truth: each device's runs, day by day
    truth: dict[str, dict[str, list]] = {}
    points: dict[str, list] = {}
    for entity in chosen:
        scale = config.scales.get(entity, 1.0)
        points[entity] = [
            (t, None if v is None else v * scale) for t, v in parse_numeric(hist.get(entity, ()))
        ]
        truth[entity] = {day: runs_of(points[entity], start, end)[0] for day, start, end in days}

    # 3. hide and find, each device on each day; its signature is learned
    # from its runs of all the days (the best a perfect teacher would give)
    out_devices = []
    for entity in chosen:
        hidden = selftest.hidden_config(config, entity)
        tests = []
        free = []
        chilled = []
        every = [r for runs in truth[entity].values() for r in runs]
        usual = statistics.median(r.power_w for r in every) if every else None
        # with the cold appliances, the hidden analyses are made in order too
        hidden_reports, hidden_registry = (
            _in_order(windows, hidden, days, hour, teach=plan, learners=learners, hist=hist)
            if ordered
            else ({}, {})
        )
        for day, start, end in days:
            others = [r for d, runs in truth[entity].items() if d != day for r in runs]
            # the hidden analysis of the day, made once
            found: dict = {"report": hidden_reports[day]} if ordered else {}

            def analysis(w=windows[day], c=hidden, a=start, b=end, found=found) -> dict:
                if "report" not in found:
                    found["report"] = analyze(w, c, a, b, local_hour=hour)
                return found["report"]

            if truth[entity][day]:
                solar = _solar_hours(reports[day])
                free.append(free_score(truth[entity][day], usual, analysis(), reports[day], solar))
                if cold:
                    span = _meter_span(points[entity], start, end)
                    chilled.append(cold_score(truth[entity][day], span, analysis(), reports[day], solar))
            tests.append(
                selftest.hide_and_find(
                    day,
                    entity,
                    names[entity],
                    points[entity],
                    start,
                    end,
                    analysis,
                    registry,
                    others,
                    now,
                    step_threshold_w=config.smallest_step_w(),
                    # what is there without the device: other appliances (#207)
                    real=reports[day],
                )
            )
        out_devices.append({**_device(entity, names[entity], tests), "free": _free_merge(free)})
        d = out_devices[-1]
        if cold and chilled:
            last = next((c for c in reversed(chilled) if c), None)
            sig = next(
                (
                    s
                    for s in _cold_signatures(hidden_registry)
                    if last and alike(s, last["model"]) is not None
                ),
                None,
            )
            if sig is not None:
                # the real analysis has it too: the device was not metered on some of the days
                sig["in_real_analysis"] = any(alike(sig, o) is not None for o in _cold_signatures(registry))
            d["cold"] = _cold_merge(chilled, len(chilled), sig)
        log(f"{names[entity]}: {d['status']}, {d['found']} of {d['uses']} use(s) found")

    # 4. the plugs that are only the truth: the real analysis against their runs
    def reanalyse(templates: Mapping[str, list]) -> dict[str, dict]:
        """Every day again, with these templates validated (#26)."""
        cfg = dataclasses.replace(config, cycle_templates=dict(templates))
        if ordered:
            return _in_order(windows, cfg, days, hour, teach=plan, aheads=aheads)[0]
        return {
            day: analyze(windows[day], cfg, start, end, local_hour=hour, ahead=aheads[day])
            for day, start, end in days
        }

    out_truths = []
    for entity, name in truths if config.adaptive_threshold else ():
        pts = [
            (t, None if v is None else v * config.scales.get(entity, 1.0))
            for t, v in parse_numeric(hist.get(entity, ()))
        ]
        by_day = {day: runs_of(pts, start, end)[0] for day, start, end in days}
        every = [r for runs in by_day.values() for r in runs]
        if not every:
            out_truths.append({"entity_id": entity, "name": name, "uses": 0})
            continue
        usual = statistics.median(r.power_w for r in every)
        shortest = min(r.end - r.start for r in every)
        own = truth_reactive(hist, config, every)
        parts = []
        for day, start, end in days:
            span = _meter_span(pts, start, end)
            if span is None:
                continue  # the plug did not report on that day: nothing to compare with
            parts.append(
                truth_score(by_day[day], usual, shortest, span, reports[day], _solar_hours(reports[day]), own)
            )
            parts[-1]["day"] = day
        sig = next((s for s in _small_signatures(registry) if _similar(s["power_w"], usual)), None)
        out_truths.append(
            {
                "entity_id": entity,
                "name": name,
                "power_w": round(usual),
                "days": len(parts),
                "shortest_s": round(shortest),  # half of it: the floor of the detections
                **({} if own is None else {"reactive_var": round(own, 1)}),
                **_truth_merge(parts, sig),
            }
        )
        t = out_truths[-1]
        log(f"{name}: {t['whole']} of {t['uses']} use(s) found whole")

    return {
        "version": VERSION,
        "days": [d for d, _, _ in days],
        "thresholds": {
            "step_w": config.step_threshold_w,
            "night_step_w": config.low_step_threshold(),
            # only with the option: the result is unchanged without it
            **({"adaptive": True} if config.adaptive_threshold else {}),
            **({"cold": True} if cold else {}),
            **({"reactive": True} if _reads_reactive(config) else {}),
            **({"variable": True} if config.variable_blocks else {}),
            **({"pulses": True} if config.pulse_trains else {}),
        },
        "meters": {**_merge_quality(list(quality.values())), "per_day": quality},
        "energy": _energy(reports),
        # the cold signatures (#89) are counted apart
        "signatures": sum(
            1
            for s in registry.get("signatures") or []
            if (s.get("kind"), s.get("band")) not in (COLD, SMALL, VARIABLE)
        ),
        **({"variable": _variable_signatures(registry)} if config.variable_blocks else {}),
        **({"cold": _cold_signatures(registry)} if cold else {}),
        # the long small uses (#110): only with the adaptive threshold
        **(
            {
                "small": _small_signatures(registry),
                "long_small_uses_per_day": round(
                    statistics.mean(
                        sum(1 for u in _uses_of(r) if u.get("long") or u.get("small"))
                        for r in reports.values()
                    ),
                    1,
                )
                if reports
                else None,
            }
            if config.adaptive_threshold
            else {}
        ),
        **({"truths": out_truths} if out_truths else {}),
        **(
            {"cycles": [cycle_score(e, st, hist, days, reports, registry, reanalyse) for e, st in cycles]}
            if cycles
            else {}
        ),
        **(
            {"taught": [taught_score(t, taught.get(t.entity), days, reports) for t in plan if t.days]}
            if teach and plan
            else {}
        ),
        **(
            {"rehearsed": [rehearsal_score(t, days, reports) for t in plan if t.days is None]}
            if rehearse and plan
            else {}
        ),
        **(
            {
                "state_learning": [
                    state_learning(e, st, hist, days, reports, registry, config) for e, st in learners
                ]
            }
            if learners
            else {}
        ),
        "steps_per_day": round(statistics.mean(r["quality"]["steps"] for r in reports.values()), 1)
        if reports
        else None,
        "small_uses_per_day": round(
            statistics.mean(len(r.get("small_uses") or ()) for r in reports.values()), 1
        )
        if reports
        else None,
        "devices": out_devices,
    }


def _reads_reactive(config: AnalysisConfig) -> bool:
    return config.adaptive_threshold and bool(config.power_factor_entity or config.reactive_entities)


def _device(entity: str, name: str, tests: Sequence[Mapping]) -> dict:
    """One device over the days: the merged evaluation of its tested days;
    a device the curve cannot show keeps its uses and energy, none found."""
    learned = next((t["learned"] for t in reversed(tests) if t.get("learned")), None)
    tested = [t for t in tests if t["status"] == selftest.TESTED]
    if tested:
        status = selftest.TESTED
        merged = merge_evaluations(t["evaluation"] for t in tested)
    elif learned is None:
        status = selftest.NO_USE
        merged = merge_evaluations([])
    else:
        status = BELOW_THRESHOLD
        runs = [r for t in tests for r in t.get("runs") or []]
        merged = merge_evaluations(
            [{"uses": len(runs), "missed": len(runs), "truth_kwh": sum(r["energy_kwh"] for r in runs)}]
        )
    return {
        "entity_id": entity,
        "name": name,
        "status": status,
        "kind": (learned or {}).get("kind"),
        "band": (learned or {}).get("band"),
        "power_w": (learned or {}).get("power_w"),
        "days_tested": len(tested),
        **merged,
        "per_day": [
            {
                "day": t["day"],
                "status": t["status"],
                "runs": len(t.get("runs") or []),
                **(t.get("evaluation") or {}),
            }
            for t in tests
        ],
    }


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------
def _pct(value) -> str:
    return "   –" if value is None else f"{100 * value:3.0f}%"


def _num(value, unit: str = "") -> str:
    return "–" if value is None else f"{value:g}{unit}"


def _every(meter: Mapping) -> str:
    return f"every {_num(meter['median_s'], ' s')} (90 %: {_num(meter['p90_s'], ' s')})"


def table(result: Mapping) -> str:
    """The result as text."""
    m, e = result["meters"], result["energy"]
    th = result["thresholds"]
    night = f", {th['night_step_w']:g} W without solar" if th.get("night_step_w") else ""
    lines = [
        f"{len(result['days'])} day(s): {result['days'][0]} .. {result['days'][-1]}"
        if result["days"]
        else "no whole day in the export",
        f"thresholds: {th['step_w']:g} W{night}"
        + (", adaptive to the noise (smaller uses kept apart)" if th.get("adaptive") else "")
        + (", cold appliances followed" if th.get("cold") else "")
        + (", reactive power read" if th.get("reactive") else "")
        + (", variable blocks" if th.get("variable") else "")
        + (", pulse trains" if th.get("pulses") else ""),
        f"grid meter: {_every(m['grid'])} | solar meter: {_every(m['solar'])}",
        f"noise of the curve: {_num(m['noise_w']['no_solar'], ' W')} without solar,"
        f" {_num(m['noise_w']['solar'], ' W')} with solar",
        f"house {e.get('house', 0):.1f} kWh: "
        + ", ".join(f"{k} {_pct(v).strip()}" for k, v in (e.get("shares") or {}).items()),
        f"signatures: {result['signatures']} | steps per day: {_num(result['steps_per_day'])}"
        f" | small uses per day: {_num(result.get('small_uses_per_day'))}",
        "",
        f"{'device':28} {'status':16} {'power':>7} {'uses':>5} {'found':>5} {'recall':>6} "
        f"{'detect.':>7} {'precis.':>7} {'energy':>6} {'others':>6}",
    ]
    for d in result["devices"]:
        lines.append(
            f"{d['name'][:28]:28} {d['status']:16} {_num(d['power_w'], ' W'):>7} {d['uses']:5d} "
            f"{d['found']:5d} {_pct(d['recall']):>6} {d['detections']:7d} {_pct(d['precision']):>7} "
            f"{_pct(d['energy_ratio']):>6} {d.get('others', 0):6d}"
        )
    if any(d.get("others") for d in result["devices"]):
        lines.append(
            "others: uses of the device's power that are there with its meter subtracted (other"
            " appliances, #207): not counted in its detections, precision or energy"
        )
    lines += [
        "",
        "without the registry (a use is found when activations of similar power cover half of it):",
        f"{'device':28} {'uses':>5} {'found':>5} {'recall':>6} {'detect.':>7} {'precis.':>7} "
        f"{'no solar: rec. / prec.':>24} {'solar: rec. / prec.':>24}",
    ]
    for d in result["devices"]:
        f = d.get("free")
        if not f or not f["uses"]:
            continue
        lines.append(
            f"{d['name'][:28]:28} {f['uses']:5d} {f['found']:5d} {_pct(f['recall']):>6} "
            f"{f['detections']:7d} {_pct(f['precision']):>7} "
            f"{_free_part(f['no_solar']):>24} {_free_part(f['solar']):>24}"
        )
    if th.get("cold"):
        lines += ["", "cold appliances of the real analysis (regular low-power cycles):"]
        for c in result.get("cold") or []:
            run, period = round((c["on_s"] or 0) / 60, 1), round((c["period_s"] or 0) / 60, 1)
            lines.append(
                f"  {c['id']:12} {_num(c['power_w'], ' W'):>6},"
                f" {_num(run, ' min')} every {_num(period, ' min')},"
                f" {c['count']} run(s) on {c['days_seen']} day(s),"
                f" {c['energy_kwh']:.2f} kWh ({c['estimated_kwh']:.2f} estimated)"
            )
        if not result.get("cold"):
            lines.append("  none")
        lines += [
            "",
            "the cold appliance a hidden device adds"
            " (its runs against the device's, its energy against its meter):",
            f"{'device':28} {'followed':>9} {'uses':>5} {'found':>5} {'recall':>6} {'detect.':>7} "
            f"{'precis.':>7} {'no solar: rec. / prec.':>24} {'solar: rec. / prec.':>24} "
            + f"{'energy':>7} {'worst day':>9} {'estim.':>6}",
        ]
        for d in result["devices"]:
            c = d.get("cold")
            if not c:
                continue
            if not c.get("uses"):
                lines.append(
                    f"{d['name'][:28]:28} {'0/' + str(c['days']):>9}  no cold appliance found for it"
                )
                continue
            lines.append(
                f"{d['name'][:28]:28} {str(c['days_followed']) + '/' + str(c['days']):>9} {c['uses']:5d} "
                f"{c['found']:5d} {_pct(c['recall']):>6} {c['detections']:7d} {_pct(c['precision']):>7} "
                f"{_free_part(c['no_solar']):>24} {_free_part(c['solar']):>24} {_pct(c['energy_ratio']):>7} "
                f"{_pct(c['worst_day_ratio']):>9} {_pct(c['estimated_share']):>6}"
            )
    if th.get("adaptive") and "small" in result:
        lines += [
            "",
            f"long small uses (about 100 W for hours): {_num(result.get('long_small_uses_per_day'))} a day;"
            " signatures of those that came back:",
        ]
        for s in result["small"]:
            lines.append(
                f"  {s['id']:12} {_num(s['power_w'], ' W'):>6},"
                f" {_num(round((s['duration_s'] or 0) / 60), ' min')},"
                f" {s['count']} use(s) on {s['days_seen']} day(s), {s['energy_kwh']:.2f} kWh"
            )
        if not result["small"]:
            lines.append("  none")
    if th.get("variable"):
        lines += ["", "blocks of variable power (#109): signatures"]
        for s in result.get("variable") or []:
            lines.append(
                f"  {s['id']:12} {_num(s['power_w'], ' W'):>7} (mean {_pct(s['duty']).strip()}),"
                f" {_num(round((s['duration_s'] or 0) / 60), ' min')},"
                f" {s['count']} use(s) on {s['days_seen']} day(s), {s['energy_kwh']:.2f} kWh"
            )
        if not result.get("variable"):
            lines.append("  none")
    if result.get("truths"):
        lines += [
            "",
            "appliances left in the curve, against their plug (never declared to the analysis):",
            f"{'appliance':28} {'power':>7} {'uses':>5} {'found':>5} {'whole':>5} {'recall':>6} "
            f"{'detect.':>7} {'precis.':>7} {'long: true/det.':>15} {'energy':>7} {'inside':>7} "
            f"{'outside':>7}  signature",
        ]
        for t in result["truths"]:
            if not t.get("uses"):
                lines.append(f"{t['name'][:28]:28} no run of its plug in the export")
                continue
            sig = t.get("signature")
            lines.append(
                f"{t['name'][:28]:28} {_num(t['power_w'], ' W'):>7} {t['uses']:5d} {t['found']:5d} "
                f"{t['whole']:5d} {_pct(t['whole_recall']):>6} {t['detections']:7d} "
                f"{_pct(t['precision']):>7} {str(t['long_true']) + '/' + str(t['long_detections']):>15} "
                f"{_pct(t['energy_ratio']):>7} {_pct(t.get('inside_ratio')):>7} "
                f"{_pct(t.get('outside_ratio')):>7}  "
                + (f"{sig['id']} ({sig['count']} use(s), {sig['days_seen']} day(s))" if sig else "none")
            )
            q = t.get("reactive")
            if q:
                lines.append(
                    f"{'  of its reactive power':28} {_num(t.get('reactive_var'), ' var'):>7} {'':17} {'':6} "
                    f"{q['detections']:7d} {_pct(q['precision']):>7} {'':15} {'':7} "
                    f"{_pct(q['inside_ratio']):>7} {_pct(q['outside_ratio']):>7}"
                )
            for label, x in (("", t), (" of its reactive power", q or {})):
                if x.get("outside"):
                    lines.append(f"  outside, by kind{label}: {_outside_text(x['outside'])}")
    for t in result.get("taught") or []:
        lines += ["", *_taught_lines(t)]
    for t in result.get("rehearsed") or []:
        lines += ["", *_rehearsed_lines(t)]
    for g in result.get("state_learning") or []:
        lines += ["", *_state_learning_lines(g)]
    for c in result.get("cycles") or []:
        lines += [
            "",
            f"multi-phase appliance left in the curve, against its state {c['entity_id']}={c['state']}:",
            f"  {c['runs']} run(s), {c['candidates_found']} with a candidate cycle"
            f" ({c['candidates']} candidates)",
        ]
        for g in c["signatures"]:
            heat = ", ".join(
                f"{_num(h['power_w'], ' W')} {round(h['duration_s'] / 60)} min"
                f" at +{round(h['offset_s'] / 60)}"
                for h in g["heatings"]
            )
            lines.append(
                f"  {g['id']:14} ({g['count']} cycles; heatings {heat or 'none'}):"
                f" found {g['found']}/{c['runs']} ({_pct(g['recall'])}),"
                f" {g['right']} right of {g['detections']} ({_pct(g['precision'])}),"
                f" {g['from_heatings']} from the heatings alone,"
                f" {g['unverified']} where the state was unknown,"
                f" energy {_pct(g['energy_ratio'])} of the run mode's"
            )
            for t in g["missed"]:
                lines.append(f"    missed: run at {_clock(t)}")
        if not c["signatures"]:
            lines.append("  no multi-phase signature in the registry")
    return "\n".join(lines)


def _outside_text(o: Mapping) -> str:
    """The energy outside the plug's runs, by kind (#236)."""
    kinds = o["kinds"]

    def part(k: str) -> str:
        v = kinds[k]
        return f"{k} {_pct(v['ratio']).strip()} ({v['uses']} use(s), {v['true']} right)"

    return (
        f"{_pct(o['ratio']).strip()} of the plug's, {_num(o['kwh_per_day'])} kWh a day: "
        + ", ".join(part(k) for k in OUTSIDE_KINDS if k != "cold")
        + f"; apart, {part('cold')}"
    )


def _state_learning_lines(g: Mapping) -> list[str]:
    """An appliance learning from its operation state (#142) as text."""
    runs = g["runs"]
    kinds: dict[str, int] = {}
    for r in runs:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    lines = [
        f"appliance learning from its state {g['entity_id']}={g['state']}:",
        f"  {len(runs)} run(s) on {g['days']} day(s)"
        + (f" ({', '.join(f'{n} {k}' for k, n in sorted(kinds.items()))})" if runs else "")
        + (f", {sum(1 for r in runs if r.get('cut'))} cut" if any(r.get("cut") for r in runs) else ""),
    ]
    learned = g.get("learned")
    if not learned:
        return [*lines, "  nothing learned"]
    heat = ", ".join(
        f"{_num(p['power_w'], ' W')} {round(p['duration_s'] / 60)} min at +{round(p['offset_s'] / 60)}"
        for p in learned.get("phases") or []
        if p.get("kind") == "heat"
    )
    lines.append(
        f"  learned: {learned['kind']} {_num(learned['power_w'], ' W')},"
        f" {round(learned['duration_s'] / 60)} min,"
        f" {learned['energy_kwh']:.2f} kWh a use, from {learned['uses']} of {learned['runs']} run(s)"
        + (f"; heatings {heat}" if heat else "")
        + ("" if learned.get("recognisable") else "; the curve cannot show it")
    )
    sig, ev = g.get("signature"), g.get("evaluation")
    if sig:
        lines.append(
            f"  signature: {sig['id']}" + ("" if sig.get("in_registry") else " (not in the registry yet)")
        )
    if ev:
        lines.append(
            f"  found from the curve: {ev['found']}/{ev['uses']} ({_pct(ev['recall'])}),"
            f" {ev['correct']} right of {ev['detections']} ({_pct(ev['precision'])}),"
            f" energy {_pct(ev['energy_ratio'])} of the runs'"
        )
    lines.append("  Finish " + ("offered" if g.get("finish") else "not offered"))
    return lines


def _clock(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d %H:%M")


def _taught_lines(t: Mapping) -> list[str]:
    """A taught appliance (#80) as text."""
    days = t.get("teach_days") or []
    lines = [
        f"taught appliance {t['name']}: its plug taught on {len(days)} day(s)"
        + (f" ({days[0]} .. {days[-1]})" if days else "")
    ]
    tpl, ev = t.get("template"), t.get("rehearsal")
    if tpl:
        q = f", {tpl['reactive_var']:g} var" if tpl.get("reactive_var") is not None else ", no reactive power"
        lines.append(
            f"  template from the house curve: +{tpl['on_w']:g} W / -{tpl['off_w']:g} W"
            f" (within {tpl['tol_w']:g} W){q}, {round(tpl['min_s'] / 60)} to {round(tpl['max_s'] / 60)} min;"
            f" the curve showed {tpl['seen']} of {tpl['runs']} run(s), both edges of {tpl['both']}"
        )
        for stop in tpl.get("stops") or []:  # the stops that are not the usual off-edge (#120)
            q = f", {stop['reactive_var']:g} var" if stop.get("reactive_var") is not None else ""
            lines.append(
                f"    another stop: -{stop['w']:g} W (within {stop['tol_w']:g} W){q},"
                f" seen {stop['seen']} time(s)"
            )
    else:
        lines.append(f"  no template: the curve showed {t.get('seen')} of {t.get('observed')} run(s)")
    if ev:
        lines.append(
            f"  rehearsals while teaching: {ev['found']} of {ev['uses']} use(s) found, "
            f"{ev['correct']} of {ev['detections']} detection(s) right, energy inside "
            f"{_pct(ev['inside_ratio']).strip()} / outside {_pct(ev['outside_ratio']).strip()}"
        )
    lines.append(
        f"  state at the end of the teaching: {t.get('state')}"
        + (" (Finish offered)" if t.get("state") == teaching.READY else " (Finish not offered)")
    )
    h = t.get("held_out")
    if not h:
        lines.append(f"  no signature ({t.get('error')}): nothing to search afterwards")
        return lines
    lines.append(
        f"  afterwards, plug removed ({len(h['days'])} day(s)), signature {t['signature']}:"
        f" {h['found']} of {h['uses']} use(s) found whole, {h['correct']} of {h['detections']}"
        f" detection(s) right, energy inside {_pct(h['inside_ratio']).strip()}"
        f" / outside {_pct(h['outside_ratio']).strip()} of the plug's"
    )
    for s in h["sessions"]:
        lines.append(
            f"    {_clock(s['start'])} - {_clock(s['end'])} {s['power_w']:4g} W:"
            f" {'found whole' if s['found'] else 'not found'}, {_pct(s['covered']).strip()} covered"
        )
    for f in h["false_uses"]:
        lines.append(
            f"    not the appliance: {_clock(f['start'])} - {_clock(f['end'])} {f['power_w']:g} W"
            + (f", {f['reactive_var']:g} var" if f.get("reactive_var") is not None else "")
        )
    return lines


def _rehearsed_lines(t: Mapping) -> list[str]:
    """A plug that teaches on every day (#222) as text: per day its runs and
    the rehearsal the service's report stores as its detections."""
    days = t.get("days") or []
    lines = [
        f"rehearsed appliance {t['name']}: its plug taught on {len(days)} day(s)"
        + (f" ({days[0]} .. {days[-1]})" if days else "")
        + f", state at the end: {t.get('state')}"
    ]
    if t.get("service_same"):
        same, compared = t["service_same"]
        lines.append(f"  the same rehearsal as the service's on {same} of {compared} day(s)")
    ev = t.get("evaluation")
    if ev:
        lines.append(
            f"  rehearsals: {ev['found']} of {ev['uses']} use(s) found, "
            f"{ev['correct']} of {ev['detections']} detection(s) right, energy inside "
            f"{_pct(ev['inside_ratio']).strip()} / outside {_pct(ev['outside_ratio']).strip()}"
        )

    def span(x: Mapping) -> str:
        return f"{_clock(x['start'])} - {_clock(x['end'])} {x['power_w']:g} W"

    for p in t.get("per_day") or []:
        tpl, dets = p.get("template"), p.get("detections")
        head = f"  {p['day']}: " + (
            f"template +{tpl['on_w']:g} / -{tpl['off_w']:g} W" if tpl else "no template yet"
        )
        if dets is None:
            head += ", not rehearsed"
        svc = p.get("service")
        if svc is not None:
            head += "; the service's: the same" if svc["same"] else "; the service's differs"
        lines.append(head)
        lines += [f"    run {span(r)}" for r in p.get("runs") or []]
        for d in dets or ():
            how = "/".join(str(d[k]) for k in ("how", "on", "off") if d.get(k))
            lines.append(f"    rehearsal {span(d)}" + (f" ({how})" if how else ""))
        if svc is not None and not svc["same"]:
            theirs = svc["detections"]
            if theirs is None:
                lines.append("    the service did not rehearse")
            lines += [f"    the service's {span(d)}" for d in theirs or ()]
    return lines


def _free_part(part: Mapping) -> str:
    return (
        f"{part['found']}/{part['uses']} {_pct(part['recall']).strip()}"
        f" / {part['true']}/{part['detections']} {_pct(part['precision']).strip()}"
    )


def compare(before: Mapping, after: Mapping) -> str:
    """What changed between two results (same export, another engine or
    other thresholds)."""

    def delta(a, b, pct: bool = True) -> str:
        if a is None and b is None:
            return "–"
        fmt = (lambda v: _pct(v).strip()) if pct else _num
        return f"{fmt(a)} -> {fmt(b)}"

    old = {d["entity_id"]: d for d in before.get("devices") or []}
    lines = [
        f"signatures: {delta(before.get('signatures'), after.get('signatures'), False)}"
        f" | steps per day: {delta(before.get('steps_per_day'), after.get('steps_per_day'), False)}"
        f" | small uses per day: "
        f"{delta(before.get('small_uses_per_day'), after.get('small_uses_per_day'), False)}",
        "shares: "
        + ", ".join(
            f"{k} {delta((before.get('energy', {}).get('shares') or {}).get(k), v)}"
            for k, v in (after.get("energy", {}).get("shares") or {}).items()
        ),
        "",
        f"{'device':28} {'recall':>14} {'precision':>14} {'energy':>14} "
        f"{'free recall':>14} {'free precis.':>14}",
    ]
    for d in after.get("devices") or []:
        o = old.get(d["entity_id"], {})
        of, f = o.get("free") or {}, d.get("free") or {}
        lines.append(
            f"{d['name'][:28]:28} {delta(o.get('recall'), d['recall']):>14} "
            f"{delta(o.get('precision'), d['precision']):>14} "
            f"{delta(o.get('energy_ratio'), d['energy_ratio']):>14} "
            f"{delta(of.get('recall'), f.get('recall')):>14} "
            f"{delta(of.get('precision'), f.get('precision')):>14}"
        )
    if after.get("truths"):
        was = {t["entity_id"]: t for t in before.get("truths") or []}
        lines += [
            "",
            f"{'left in the curve':28} {'found whole':>14} {'precision':>14} {'energy':>14} "
            f"{'inside':>14} {'outside':>14}",
        ]
        for t in after["truths"]:
            o = was.get(t["entity_id"], {})
            lines.append(
                f"{t['name'][:28]:28} {delta(o.get('whole_recall'), t.get('whole_recall')):>14} "
                f"{delta(o.get('precision'), t.get('precision')):>14} "
                f"{delta(o.get('energy_ratio'), t.get('energy_ratio')):>14} "
                f"{delta(o.get('inside_ratio'), t.get('inside_ratio')):>14} "
                f"{delta(o.get('outside_ratio'), t.get('outside_ratio')):>14}"
            )
            now, then = t.get("outside"), o.get("outside")
            if now and then:  # a result of before #236 has no split
                lines.append(
                    f"  outside, by kind: {delta(then['ratio'], now['ratio'])} ("
                    + ", ".join(
                        f"{k} {delta(then['kinds'][k]['ratio'], now['kinds'][k]['ratio'])}"
                        for k in OUTSIDE_KINDS
                    )
                    + ")"
                )
    if any(d.get("cold") for d in after.get("devices") or []):
        lines += ["", f"{'cold appliance of':28} {'recall':>14} {'precision':>14} {'energy':>14}"]
        for d in after.get("devices") or []:
            c = d.get("cold")
            if not c:
                continue
            oc = old.get(d["entity_id"], {}).get("cold") or {}
            lines.append(
                f"{d['name'][:28]:28} {delta(oc.get('recall'), c.get('recall')):>14} "
                f"{delta(oc.get('precision'), c.get('precision')):>14} "
                f"{delta(oc.get('energy_ratio'), c.get('energy_ratio')):>14}"
            )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------
def _pair(text: str, default: str) -> tuple[str, str]:
    key, _, value = text.partition("=")
    return key, value or default


def config_from_report(report: Mapping) -> dict:
    """What a daily report of the service says of its configuration, as the
    options of this tool: ``{grid, grid_export, pv, battery, house, extra_grid,
    extra_pv, submeter, estimated, switch}``. The meters and the devices
    come from its ``config`` block (the devices whose role is ``submeter``
    or ``estimated``, by their power sensor), the switched loads from its
    ``known_loads`` (``ENTITY=STATE``, the first state in which the load
    consumes): the relays and the appliances followed by a state alike."""
    c = report.get("config") or {}
    tracked = [t for t in c.get("tracked") or [] if t.get("power_entity")]
    return {
        "grid": c.get("grid_entity"),
        "grid_export": c.get("grid_export_entity"),
        "pv": c.get("pv_entity"),
        "battery": c.get("battery_entity"),
        "house": c.get("house_entity"),
        "extra_grid": list(c.get("extra_grid_entities") or []),
        "extra_pv": list(c.get("extra_pv_entities") or []),
        "submeter": [f"{t['power_entity']}={t['name']}" for t in tracked if t.get("role") == "submeter"],
        "estimated": [f"{t['power_entity']}={t['name']}" for t in tracked if t.get("role") == "estimated"],
        "switch": [
            f"{k['entity_id']}={(k.get('on_states') or ['on'])[0]}"
            for k in report.get("known_loads") or []
            if k.get("entity_id")
        ],
    }


def apply_report(args: argparse.Namespace, report: Mapping) -> None:
    """Fill the options from a report of the service (``--from-report``):
    a meter given on the command line wins, the devices and the switched
    loads given there are added to the report's."""
    found = config_from_report(report)
    for key in ("grid", "grid_export", "pv", "battery", "house"):
        if getattr(args, key, None) is None:
            setattr(args, key, found[key])
    args.extra_grid, args.extra_pv = found["extra_grid"], found["extra_pv"]
    for key in ("submeter", "estimated", "switch"):
        given = {s.partition("=")[0] for s in getattr(args, key)}
        setattr(args, key, [s for s in found[key] if s.partition("=")[0] not in given] + getattr(args, key))


def build_config(args: argparse.Namespace) -> AnalysisConfig:
    submeters = [SubmeterConfig(*_pair(s, s.partition("=")[0])) for s in args.submeter]
    submeters += [SubmeterConfig(*_pair(s, s.partition("=")[0]), estimated=True) for s in args.estimated]
    return AnalysisConfig(
        grid_entity=args.grid,
        grid_export_entity=args.grid_export,
        pv_entity=args.pv,
        extra_grid_entities=list(getattr(args, "extra_grid", None) or []),
        extra_pv_entities=list(getattr(args, "extra_pv", None) or []),
        battery_entity=getattr(args, "battery", None),
        house_entity=getattr(args, "house", None),
        submeters=submeters,
        switched_loads=[
            SwitchedLoadConfig(entity, entity, (state,))
            for entity, state in (_pair(s, "on") for s in args.switch)
        ],
        scales={entity: float(factor) for entity, factor in (_pair(s, "1") for s in args.scale)},
        step_threshold_w=args.threshold,
        night_step_threshold_w=args.night_threshold,
        adaptive_threshold=getattr(args, "adaptive", False),
        cold_appliances=getattr(args, "cold", False),
        variable_blocks=getattr(args, "variable", False),
        pulse_trains=getattr(args, "pulses", False),
        power_factor_entity=getattr(args, "power_factor", None),
        reactive_entities=list(getattr(args, "reactive", None) or []),
    )


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("history", help="CSV export, or a folder of .json / .json.gz files")
    ap.add_argument(
        "--from-report",
        metavar="FILE",
        help="a daily report of the service (JSON): its meters, devices and switched loads are used",
    )
    ap.add_argument("--grid", help="grid power sensor (signed, or the import)")
    ap.add_argument("--grid-export", help="export power sensor, when the grid has two")
    ap.add_argument("--pv", help="solar power sensor")
    ap.add_argument("--house", help="meter of the house itself (#97): the curve comes from it")
    ap.add_argument(
        "--submeter", action="append", default=[], metavar="ENTITY[=NAME]", help="measured device"
    )
    ap.add_argument(
        "--estimated",
        action="append",
        default=[],
        metavar="ENTITY[=NAME]",
        help="estimated device: subtracted, never hidden",
    )
    ap.add_argument("--switch", action="append", default=[], metavar="ENTITY[=STATE]", help="switched load")
    ap.add_argument(
        "--scale", action="append", default=[], metavar="ENTITY=FACTOR", help="1000 for a kW sensor"
    )
    ap.add_argument("--threshold", type=float, default=300.0, help="step threshold, W")
    ap.add_argument("--night-threshold", type=float, help="step threshold without solar production, W")
    ap.add_argument(
        "--adaptive",
        action="store_true",
        help="noise-adaptive threshold: smaller uses kept apart (#88)",
    )
    ap.add_argument(
        "--cold",
        action="store_true",
        help="cold appliances: the regular low-power cycles followed (#89; needs --adaptive)",
    )
    ap.add_argument(
        "--variable",
        action="store_true",
        help="blocks of variable power: a heat pump's modulating blocks as one use (#109)",
    )
    ap.add_argument(
        "--pulses",
        action="store_true",
        help="pulse trains: the irregular pulses of a heating element as one cycling use (#134)",
    )
    ap.add_argument(
        "--truth",
        action="append",
        default=[],
        metavar="ENTITY[=NAME]",
        help="plug on an appliance left in the curve: only the truth, never declared (#110); between day "
        "sets compare the line 'outside, by kind', not the 'outside' column (#236)",
    )
    ap.add_argument(
        "--teach",
        action="append",
        default=[],
        metavar="ENTITY[=NAME]",
        help="plug that teaches a small appliance for its first days, then goes away (#80; needs --adaptive)",
    )
    ap.add_argument("--teach-days", type=int, default=4, help="days the --teach plugs teach (default 4)")
    ap.add_argument(
        "--rehearse",
        action="append",
        default=[],
        metavar="ENTITY[=NAME]",
        help="plug that teaches a small appliance on every day and never finishes, as in the service: "
        "per day the rehearsal its report stores as ground_truth detections (#222; needs --adaptive)",
    )
    ap.add_argument(
        "--service-reports",
        metavar="DIR",
        help="daily reports of the service (GET /api/report/<day>, one JSON file each): the --rehearse "
        "templates are learned from the days they store, and each day is compared with their rehearsal",
    )
    ap.add_argument(
        "--power-factor",
        metavar="ENTITY",
        help="power factor of the grid meter: the reactive power is derived from it (#112; needs --adaptive)",
    )
    ap.add_argument(
        "--reactive",
        action="append",
        default=[],
        metavar="ENTITY",
        help="reactive power of the grid meter, var (#112; one per phase; needs --adaptive)",
    )
    ap.add_argument(
        "--cycle-truth",
        action="append",
        default=[],
        metavar="ENTITY[=STATE]",
        help="operation state of a multi-phase appliance (default state: run), left in the curve: only the "
        "truth of its cycles, never declared (#26)",
    )
    ap.add_argument(
        "--learn-state",
        action="append",
        default=[],
        metavar="ENTITY[=STATE]",
        help="operation state of an appliance that learns from it as in the add-on (default state: run), "
        "left declared as the installation has it (#142)",
    )
    ap.add_argument("--device", action="append", metavar="ENTITY", help="hide only these measured devices")
    ap.add_argument("--tz", help="time zone of the days (default: this machine's)")
    ap.add_argument("--json", help="write the result to this file")
    ap.add_argument("--compare", help="a result written earlier with --json")
    args = ap.parse_args(argv)
    if args.cold and not args.adaptive:
        ap.error("--cold needs --adaptive")
    if (args.truth or args.teach or args.rehearse) and not args.adaptive:
        ap.error("--truth, --teach and --rehearse need --adaptive")
    if args.teach_days < 1:
        ap.error("--teach-days: at least 1")
    if {s.partition("=")[0] for s in args.teach} & {s.partition("=")[0] for s in args.rehearse}:
        ap.error("a plug either teaches for --teach-days (--teach) or on every day (--rehearse)")
    if args.service_reports and not args.rehearse:
        ap.error("--service-reports needs --rehearse")
    if (args.power_factor or args.reactive) and not args.adaptive:
        ap.error("--power-factor and --reactive need --adaptive")

    if args.from_report:
        apply_report(args, json.loads(pathlib.Path(args.from_report).read_text()))
    if not args.grid:
        ap.error("--grid is required (or --from-report with a report that names the grid meter)")

    cycles = [_pair(s, "run") for s in args.cycle_truth]
    # an appliance whose state is the truth is not declared to the analysis
    args.switch = [s for s in args.switch if s.partition("=")[0] not in {e for e, _ in cycles}]
    hist = load(args.history)
    config = build_config(args)
    if not hist.get(config.grid_entity):
        print(f"no reading of {config.grid_entity} in {args.history}", file=sys.stderr)
        return 1
    tz = zoneinfo.ZoneInfo(args.tz) if args.tz else None
    truths = [_pair(s, s.partition("=")[0]) for s in args.truth]
    teach = [_pair(s, s.partition("=")[0]) for s in args.teach]
    rehearse = [_pair(s, s.partition("=")[0]) for s in args.rehearse]
    result = run(
        hist,
        config,
        tz,
        args.device,
        log=lambda m: print(m, file=sys.stderr),
        truths=truths,
        teach=teach,
        teach_days=args.teach_days,
        cycles=cycles,
        learners=[_pair(s, "run") for s in args.learn_state],
        rehearse=rehearse,
        service_reports=load_reports(args.service_reports) if args.service_reports else None,
    )
    print(table(result))
    if args.compare:
        print()
        print(compare(json.loads(pathlib.Path(args.compare).read_text()), result))
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
