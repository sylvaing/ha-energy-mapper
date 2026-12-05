"""Take over tracking (#13): an appliance's statistic in place of a device of
the Energy dashboard.

Users often track a device in the Energy dashboard with an estimate (a
powercalc sensor driven by its relay, a fixed-power template). Once Energy
Mapper measures the appliance, its hourly statistic can replace that entry.
Two sources for one device would count it twice, so the replacement is one
update of ``device_consumption``: the old entry goes, the statistic takes its
place, in the same position.

Pure functions on the plain prefs (``energy/get_prefs``), testable without
Home Assistant:

- :func:`is_estimate` tells whether a device of the dashboard is an estimate
  (#140): only those may be replaced, never a real measurement (a smart
  plug, a CT clamp), which the analysis also subtracts as a sub-meter;
- :func:`is_computed` tells whether it is computed by Home Assistant (a
  template), which may be an estimate or a sum of real meters: the user may
  mark it as an estimate (#164);
- :func:`suggestion` tells whether a device of the dashboard is probably the
  appliance (estimated from one of its relays, or on the same Home Assistant
  device as one of them);
- :func:`take_over` replaces an entry and returns what it replaced (the
  record kept for *Undo*);
- :func:`restore` puts the replaced entry back, never leaving both.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

from .const import DOMAIN

PREFIX = f"{DOMAIN}:"

# why a device of the dashboard is suggested for an appliance
REASON_ESTIMATE = "estimate"  # its energy sensor is estimated from a relay of the appliance
REASON_DEVICE = "device"  # it belongs to the Home Assistant device of a relay of the appliance

# integrations whose sensors estimate a device's energy (#140)
ESTIMATING_PLATFORMS = frozenset({"powercalc"})
# integrations whose energy sensor only accumulates another sensor (its
# ``source`` attribute): an estimate when what it accumulates is one
WRAPPING_PLATFORMS = frozenset({"integration", "utility_meter"})
# integrations whose sensors Home Assistant computes from a formula (#164): a
# fixed power while a relay is on (an estimate) or a sum of real meters (a
# measurement), which only the user can tell
COMPUTED_PLATFORMS = frozenset({"template"})
# why an appliance may neither be added nor replace a device (#140, #141)
BLOCKED_MEASURED = "measured"  # a real sensor of its own measures it: nothing to estimate
# a real sensor of the dashboard or of the settings measures it (#141): its
# signature duplicates that measurement
BLOCKED_DUPLICATE = "duplicate"


class TakeoverError(Exception):
    """A take-over or an undo that cannot be applied; ``code`` is a websocket error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def is_own(stat_id: str | None) -> bool:
    """One of Energy Mapper's statistics (never taken over)."""
    return bool(stat_id) and str(stat_id).startswith(PREFIX)


def stat_of(entry: Mapping[str, Any]) -> str | None:
    return entry.get("stat_consumption")


def in_dashboard(devices: Iterable[Mapping[str, Any]], stat_id: str) -> bool:
    return any(stat_of(d) == stat_id for d in devices)


def others(devices: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The devices of the dashboard that are not Energy Mapper's own
    statistics (the parents an added appliance may be nested in)."""
    return [d for d in devices if stat_of(d) and not is_own(stat_of(d))]


def _origin(
    entity_id: str | None,
    platform_of: Mapping[str, str | None],
    wrapped_of: Mapping[str, str | None] | None,
) -> str | None:
    """The sensor at the end of the wrapping chain of ``entity_id`` (what a
    Riemann sum or utility meter accumulates, followed), or None on a loop."""
    seen: set[str] = set()
    while entity_id and entity_id not in seen:
        seen.add(entity_id)
        if platform_of.get(entity_id) not in WRAPPING_PLATFORMS:
            return entity_id
        entity_id = (wrapped_of or {}).get(entity_id)
    return None


def is_computed(
    entity_id: str | None,
    platform_of: Mapping[str, str | None],
    wrapped_of: Mapping[str, str | None] | None = None,
) -> bool:
    """Whether this energy sensor is computed by Home Assistant from a
    formula (#164): a template (:data:`COMPUTED_PLATFORMS`), or a Riemann
    sum or utility meter of one. It may compute a fixed power while a relay
    is on (an estimate) or add up real meters (a measurement): only the user
    can tell, so only these may be marked as an estimate. Never a sensor of
    a device integration (a smart plug, a CT clamp), one whose integration
    is unknown, nor an external statistic."""
    origin = _origin(entity_id, platform_of, wrapped_of)
    return bool(origin) and platform_of.get(origin) in COMPUTED_PLATFORMS


def is_estimate(
    entity_id: str | None,
    source_of: Mapping[str, str | None],
    platform_of: Mapping[str, str | None],
    wrapped_of: Mapping[str, str | None] | None = None,
    marked: Collection[str] = (),
) -> bool:
    """Whether this energy sensor estimates a device rather than measuring
    it (#140): it has a ``source_entity`` (powercalc and the estimation
    integrations that follow its convention), it comes from an estimating
    integration, or it accumulates (Riemann sum, utility meter) a sensor
    that is one; or the user marked it as an estimate (``marked``, #164) and
    it is computed (:func:`is_computed`: a mark on anything else is
    ignored). Anything else counts as a real measurement: a smart plug, a
    CT clamp, a template not marked (it may well add up real meters).

    ``source_of``: entity id -> its ``source_entity`` attribute;
    ``platform_of``: entity id -> its integration (entity registry);
    ``wrapped_of``: entity id -> the sensor it accumulates (its ``source``
    attribute), for the wrapping integrations."""
    if entity_id in marked and is_computed(entity_id, platform_of, wrapped_of):
        return True
    seen: set[str] = set()
    while entity_id and entity_id not in seen:
        seen.add(entity_id)
        if source_of.get(entity_id) or platform_of.get(entity_id) in ESTIMATING_PLATFORMS:
            return True
        if platform_of.get(entity_id) not in WRAPPING_PLATFORMS:
            return False
        entity_id = (wrapped_of or {}).get(entity_id)
    return False


def pickable(devices: Iterable[Mapping[str, Any]], estimates: Collection[str]) -> list[Mapping[str, Any]]:
    """The devices of the dashboard an appliance may take over: the
    estimates (``estimates``, see :func:`is_estimate`), never one of Energy
    Mapper's own statistics nor a real measurement."""
    return [d for d in others(devices) if stat_of(d) in estimates]


def suggestion(
    entry: Mapping[str, Any],
    relays: Iterable[str],
    source_of: Mapping[str, str | None],
    device_of: Mapping[str, str | None],
) -> str | None:
    """Why this dashboard device is probably the appliance with these relays
    (:data:`REASON_ESTIMATE`, :data:`REASON_DEVICE`), or None.

    ``source_of``: entity id -> its ``source_entity`` attribute (estimation
    integrations); ``device_of``: entity id -> its Home Assistant device."""
    stat = stat_of(entry)
    relays = set(relays)
    if not stat or is_own(stat) or not relays:
        return None
    source = source_of.get(stat)
    if source and source in relays:
        return REASON_ESTIMATE
    relay_devices = {device_of.get(r) for r in relays} - {None}
    if device_of.get(stat) in relay_devices or (source and device_of.get(source) in relay_devices):
        return REASON_DEVICE
    return None


def take_over(
    devices: list[Mapping[str, Any]],
    old_stat: str,
    new_stat: str,
    estimates: Collection[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``device_consumption`` with ``old_stat`` replaced by ``new_stat``, and
    the record of what was replaced (``{"statistic_id", "replaced",
    "children"}``).

    The new entry keeps the position and the ``included_in_stat`` of the old
    one; it has no ``name`` (the statistic's own name, the appliance's,
    follows renames) and no ``stat_rate`` (the old one was the estimate's
    power). The devices nested in the old entry are nested in the new one.
    Refused (:class:`TakeoverError`) when the old entry is not there
    (``not_found``), is one of ours (``invalid_format``), is a real
    measurement (``measured``: not in ``estimates``, when given, #140), or
    when the new statistic is already in the dashboard (``already_tracked``):
    never two sources for one device."""
    if is_own(old_stat):
        raise TakeoverError("invalid_format", f"{old_stat} is an Energy Mapper statistic")
    if in_dashboard(devices, new_stat):
        raise TakeoverError("already_tracked", f"{new_stat} is already in the Energy dashboard")
    index = next((i for i, d in enumerate(devices) if stat_of(d) == old_stat), None)
    if index is None:
        raise TakeoverError("not_found", f"{old_stat} is not an individual device of the Energy dashboard")
    if estimates is not None and old_stat not in estimates:
        raise TakeoverError(
            BLOCKED_MEASURED, f"{old_stat} is a real measurement, not an estimate: it is never replaced"
        )
    old = dict(devices[index])
    new: dict[str, Any] = {"stat_consumption": new_stat}
    if old.get("included_in_stat"):
        new["included_in_stat"] = old["included_in_stat"]
    out: list[dict[str, Any]] = []
    children: list[str] = []
    for i, d in enumerate(devices):
        if i == index:
            out.append(new)
        elif d.get("included_in_stat") == old_stat:
            out.append({**d, "included_in_stat": new_stat})
            children.append(str(stat_of(d)))
        else:
            out.append(dict(d))
    return out, {"statistic_id": new_stat, "replaced": old, "children": children}


def restore(devices: list[Mapping[str, Any]], record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """``device_consumption`` with the entry ``record`` replaced put back.

    - The statistic is there: the old entry takes its place (with its current
      ``included_in_stat``), or, when the old entry is already back (added
      again by hand), the statistic is just removed.
    - The statistic is gone and the old entry too: the old entry is added at
      the end.
    - The devices nested in the statistic are nested in the old entry again.

    Never both: the statistic always leaves."""
    ours = str(record["statistic_id"])
    old = dict(record["replaced"])
    old_stat = stat_of(old)
    if not old_stat:
        raise TakeoverError("invalid_format", "nothing to restore")
    has_old = in_dashboard(devices, old_stat)
    out: list[dict[str, Any]] = []
    placed = has_old
    for d in devices:
        if stat_of(d) == ours:
            if not placed:
                back = {k: v for k, v in old.items() if k != "included_in_stat"}
                if d.get("included_in_stat"):
                    back["included_in_stat"] = d["included_in_stat"]
                out.append(back)
                placed = True
            continue
        out.append(dict(d))
    if not placed:
        parents = {stat_of(d) for d in out}
        if old.get("included_in_stat") not in parents:
            old.pop("included_in_stat", None)
        out.append(old)
    for d in out:
        if d.get("included_in_stat") == ours:
            d["included_in_stat"] = old_stat
    return out


def label(entry: Mapping[str, Any], names: Mapping[str, str]) -> str:
    """The name the dashboard shows for a device: its custom name, else the
    friendly name of its sensor, else its statistic id."""
    stat = str(stat_of(entry) or "")
    return str(entry.get("name") or names.get(stat) or stat)


# -- "Add to the Energy dashboard" (#108) -----------------------------------
# An appliance found from its signature alone (a fridge's cold cycles, a
# pump) is tracked by nothing in the dashboard: there is nothing to replace,
# so its statistic is appended as a new individual device.


def add(
    devices: list[Mapping[str, Any]], stat: str, included_in_stat: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``device_consumption`` with ``stat`` appended, every other entry
    untouched, and the record kept for *Remove* (``{"statistic_id",
    "included_in_stat"}``).

    The new entry has no ``name`` (the statistic's own, the appliance's,
    follows renames) and no ``stat_rate``. ``included_in_stat``: a device of
    the dashboard whose meter already counts the appliance (a sub-meter of
    its circuit), so the dashboard shows it inside that device instead of
    counting it twice. Refused (:class:`TakeoverError`) when ``stat`` is
    already in the dashboard (``already_tracked``), is not one of ours
    (``invalid_format``), or when the parent is not a device of the
    dashboard (``not_found``)."""
    if not is_own(stat):
        raise TakeoverError("invalid_format", f"{stat} is not an Energy Mapper statistic")
    if in_dashboard(devices, stat):
        raise TakeoverError("already_tracked", f"{stat} is already in the Energy dashboard")
    if included_in_stat is not None and not any(
        stat_of(d) == included_in_stat and not is_own(stat_of(d)) for d in devices
    ):
        raise TakeoverError(
            "not_found", f"{included_in_stat} is not an individual device of the Energy dashboard"
        )
    new: dict[str, Any] = {"stat_consumption": stat}
    if included_in_stat:
        new["included_in_stat"] = included_in_stat
    return [*(dict(d) for d in devices), new], {"statistic_id": stat, "included_in_stat": included_in_stat}


def remove(devices: list[Mapping[str, Any]], stat: str) -> list[dict[str, Any]]:
    """``device_consumption`` without the entry of ``stat``, every other entry
    untouched except the devices nested in it, which are nested in its own
    parent (or top level) as :func:`restore` does. Nothing to remove (the
    entry was removed by hand) leaves the list as it is."""
    entry = next((d for d in devices if stat_of(d) == stat), None)
    parent = entry.get("included_in_stat") if entry else None
    out: list[dict[str, Any]] = []
    for d in devices:
        if stat_of(d) == stat:
            continue
        d = dict(d)
        if d.get("included_in_stat") == stat:
            if parent:
                d["included_in_stat"] = parent
            else:
                d.pop("included_in_stat", None)
        out.append(d)
    return out
