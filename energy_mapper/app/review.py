"""The review of the signatures (#10): which ones the user is asked about,
and the decisions taken in the Energy Mapper panel.

A signature of the registry is in one of these review states:

- ``validated``: it belongs to one of the user's appliances: named (the
  integration declared it as a signature source, so it has a ``label``), or
  validated by linking it to a switch or a power sensor (its decision names
  the appliance). When that appliance no longer exists (deleted in Home
  Assistant), the signature is ``ignored``: deleting an appliance means "not
  interested", and the "Ignored" list of the panel can bring it back;
- ``ignored``: never proposed again, until the user restores it. Kept by the
  registry after it fades out (bounded, ``registry.MAX_FADED_IGNORED``) so
  that a later cluster at its power keeps the decision;
- ``waiting``: the user asked to wait for more data; it comes back when its
  number of uses reached ``wait_factor`` times the number at the decision, or
  ``wait_days`` days later;
- ``proposed``: mature (at least ``min_uses`` uses on ``min_days`` different
  days) and not decided: shown in the "To review" section of the panel. Also
  a signature the user sent **back to review** (#128, the ``reopen``
  decision: it was named by mistake), whatever its number of uses, until
  another decision;
- ``measured``: a real sub-meter measures its appliance (#141, the
  ``measured_by`` the nightly run gives it, ``duplicates.py``): there is
  nothing to name, so it is not proposed, whatever was decided before
  except ignoring it. When the sub-meter stops measuring (``measured_by``
  says ``unavailable``) the signature is found again and follows the
  ordinary rules, ``measured_by`` telling the panel since when;
- ``immature``: not seen enough yet.

A ``var-`` signature to review (proposed or waiting) whose power range
touches that of a variable appliance the user already named (a heat pump
named at 0.8 kW, a new signature at 1.4 kW) is offered to that appliance
(#181, :func:`offer_parts`): ``part_of``, ``{"key", "name", "via":
"variable", "range_w": [low, high]}``. The panel then proposes to merge it
into the appliance instead of naming a new one; the user still decides.
A long steady signature to review (its uses last an hour or more, the
median) at a power such an appliance was seen at is probably a whole run
of it the pairing made one use of (a heat pump's hot-water run, #190): it
is offered the same way, with ``"via": "run"``.

A signature to review that is the candidate of a **held** expected
signature (#210, ``held.candidate`` in the registry: the cluster of the
power a taught appliance learned, not shown to be its own) says so
(#212, :func:`mark_held`): ``held_by``, ``{"key", "name", "reason",
"uses", "correct", "false", "found"}``, the appliance and why the cluster
was not given to it (``unproven``: none of its runs was found among the
cluster's uses; ``shared``: ``false`` of them were outside its runs,
``correct`` inside). It is not offered to the appliance: more likely other
appliances' uses; the user can still merge it.

The decision is stored in the registry signature as ``review``:
``{"state": "waiting", "at", "count", "until_count", "until"}``,
``{"state": "ignored", "at"}``, ``{"state": "validated", "at",
"appliance"}`` or ``{"state": "proposed", "at"}`` (sent back to review).
The registry carries it from night to night with the signature's id
(``registry.update``). Everything here is pure: the caller passes ``now``
and the keys of the declared appliances.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from nilm_core.registry import VariableRanges, is_held, variable_offer, variable_ranges

DAY_S = 86400.0
ACTIONS = ("validate", "wait", "ignore", "restore", "reopen")
# states listed by GET /api/review
LISTED = ("proposed", "waiting", "ignored")


@dataclass(frozen=True)
class Criteria:
    min_uses: int = 5
    min_days: int = 3
    wait_days: int = 14
    wait_factor: float = 2.0

    def as_dict(self) -> dict:
        return {
            "min_uses": self.min_uses,
            "min_days": self.min_days,
            "wait_days": self.wait_days,
            "wait_factor": self.wait_factor,
        }


class ReviewError(ValueError):
    """An invalid decision; the message says why."""


def is_mature(sig: Mapping, criteria: Criteria) -> bool:
    return (sig.get("count") or 0) >= criteria.min_uses and (sig.get("days_seen") or 0) >= criteria.min_days


def state(sig: Mapping, now: float, criteria: Criteria, appliances: Iterable[str]) -> str:
    """The review state of a registry signature (see the module docstring);
    ``appliances``: the keys of the appliances declared by the integration."""
    if sig.get("label") or sig.get("appliance"):
        return "validated"
    review = sig.get("review") or {}
    decided = review.get("state")
    if decided == "validated":
        return "validated" if review.get("appliance") in set(appliances) else "ignored"
    if decided == "ignored":
        return "ignored"
    if (sig.get("measured_by") or {}).get("state") == "measured":
        return "measured"  # a sub-meter measures it (#141): nothing to name
    if decided == "proposed":
        return "proposed"  # sent back to review (#128), mature or not
    if decided == "waiting":
        more = (sig.get("count") or 0) >= (review.get("until_count") or 0)
        late = now >= float(review.get("until") or 0)
        if not (more or late):
            return "waiting"
    return "proposed" if is_mature(sig, criteria) else "immature"


def decide(sig: dict, action: str, now: float, criteria: Criteria, appliance: str | None = None) -> None:
    """Record a decision in the signature (modified in place)."""
    if action == "restore":
        sig.pop("review", None)
    elif action == "ignore":
        sig["review"] = {"state": "ignored", "at": now}
    elif action == "reopen":
        # back to review (#128): un-named by the user, to be identified again
        sig["review"] = {"state": "proposed", "at": now}
    elif action == "wait":
        count = int(sig.get("count") or 0)
        sig["review"] = {
            "state": "waiting",
            "at": now,
            "count": count,
            "until_count": max(count + 1, math.ceil(count * criteria.wait_factor)),
            "until": now + criteria.wait_days * DAY_S,
        }
    elif action == "validate":
        if not appliance:
            raise ReviewError("validate: the appliance key is missing")
        sig["review"] = {"state": "validated", "at": now, "appliance": appliance}
    else:
        raise ReviewError(f"action: expected one of {', '.join(ACTIONS)}")


def annotated(sig: Mapping, now: float, criteria: Criteria, appliances: Iterable[str]) -> dict:
    """The signature with its ``review_state``."""
    return {**sig, "review_state": state(sig, now, criteria, appliances)}


def listing(registry: Mapping | None, now: float, criteria: Criteria, appliances: Iterable[str]) -> dict:
    """``GET /api/review``: the signatures to review, waiting and ignored
    (proposed first, the most energy first)."""
    keys = set(appliances)
    sigs = [annotated(s, now, criteria, keys) for s in (registry or {}).get("signatures") or []]
    listed = [s for s in sigs if s["review_state"] in LISTED]
    order = {name: i for i, name in enumerate(LISTED)}
    listed.sort(
        key=lambda s: (
            order[s["review_state"]],
            -(s.get("weighted_energy_kwh") or 0.0),
            -(s.get("weight") or 0),
        )
    )
    counts = {
        name: sum(1 for s in sigs if s["review_state"] == name) for name in (*LISTED, "validated", "measured")
    }
    return {"criteria": criteria.as_dict(), "now": now, "counts": counts, "signatures": listed}


# the review states in which a signature is offered to a named appliance
OFFERED = ("proposed", "waiting")
# a steady signature whose uses last at least this long (the median) is
# offered as a whole run of the named variable appliance that was seen at
# its power (#190). An hour: the whole runs a heat pump's step pairing made
# last 70 min to 4 h, while the steady uses of 20 to 60 min that sit in such
# a range are other appliances (an oven or a hob with the evening's load, a
# dishwasher's or a washing machine's heating, a 1.5 kW load of 21 minutes
# each evening); a kettle or a toaster lasts minutes. A steady signature
# with that median is one of the ``long`` band (every use an hour or more).
# Another long steady appliance in the range (a resistive water heater)
# is offered too: the user decides
RUN_MIN_S = 3600.0


def seen_ranges(registry: Mapping | None, ranges: VariableRanges) -> dict[str, tuple[float, float]]:
    """Per named variable appliance (the owners of ``ranges``), the powers
    it was seen at: from the lowest to the highest of its named signatures'
    powers and of what their uses covered since they are named
    (``seen_w``). The range of :class:`VariableRanges` without the
    tolerance around the signatures (#190)."""
    out: dict[str, tuple[float, float]] = {}
    for s in (registry or {}).get("signatures") or []:
        owner = ranges.ids.get(s.get("id"))
        if owner is None:
            continue
        powers = [float(s["power_w"])]
        try:
            lo, hi = (float(v) for v in s.get("seen_w") or ())
            if 0 < lo <= hi:
                powers += [lo, hi]
        except (TypeError, ValueError):
            pass
        a, b = out.get(owner, (math.inf, -math.inf))
        out[owner] = (min(a, *powers), max(b, *powers))
    return out


def run_offer(sig: Mapping, ranges: VariableRanges, seen: Mapping[str, tuple[float, float]]) -> dict | None:
    """The named variable appliance a long steady signature is probably a
    whole run of (#190): ``{"appliance": key, "range_w": [low, high]}``,
    the appliance (named by its key) that was seen at the signature's power
    (``seen``, :func:`seen_ranges`: a whole run paired as one use measures
    one of its high levels), the nearest of its signatures deciding between
    two. None for a signature that is not ``steady``, shorter than
    :data:`RUN_MIN_S`, or at a power no appliance was seen at."""
    if sig.get("kind") != "steady" or float(sig.get("duration_s") or 0) < RUN_MIN_S:
        return None
    power = float(sig.get("power_w") or 0)
    near = [
        (min(abs(power - p) for p, _ in ranges.owners[owner]), owner)
        for owner, (lo, hi) in seen.items()
        if owner.startswith("key:") and lo <= power <= hi
    ]
    if power <= 0 or not near:
        return None
    owner = min(near)[1]
    lo, hi = seen[owner]
    return {"appliance": owner.partition(":")[2], "range_w": [round(lo), round(hi)]}


def offer_parts(listing: dict, registry: Mapping | None, appliances: Iterable[Mapping]) -> dict:
    """``part_of`` on the listed ``var-`` signatures that are probably
    another power level of a variable appliance already named (#181,
    ``registry.variable_offer``): ``{"key", "name", "via": "variable",
    "range_w"}``, the appliance (one of the declared ``appliances``:
    ``{"key", "name"}``) and the range its named signatures cover; and on
    the long steady signatures that are probably a whole run of it (#190,
    :func:`run_offer`), with ``"via": "run"`` and the range the appliance
    was seen at. Modifies and returns ``listing``."""
    names = {a["key"]: a["name"] for a in appliances or ()}
    ranges = variable_ranges(registry)
    if not ranges or not names:
        return listing
    seen = seen_ranges(registry, ranges)
    for sig in listing.get("signatures") or []:
        if sig.get("review_state") not in OFFERED:
            continue
        via = "variable"
        offer = variable_offer(registry, sig, ranges)
        if offer is None:
            via, offer = "run", run_offer(sig, ranges, seen)
        if offer and offer["appliance"] in names:
            sig["part_of"] = {
                "key": offer["appliance"],
                "name": names[offer["appliance"]],
                "via": via,
                "range_w": offer["range_w"],
            }
    return listing


# what ``held_by`` copies of ``held.candidate`` (#212)
HELD_FIELDS = ("reason", "uses", "correct", "false", "found")


def mark_held(listing: dict, registry: Mapping | None, appliances: Iterable[Mapping]) -> dict:
    """``held_by`` on the listed signatures (proposed or waiting) that are
    the candidate of a held expected signature (#210, #212): ``{"key",
    "name", "reason", "uses", "correct", "false", "found"}``, the appliance
    the held signature belongs to (its name from the declared
    ``appliances``, else the signature's label) and the verdict of the
    night (``held.candidate``). Modifies and returns ``listing``."""
    names = {a["key"]: a["name"] for a in appliances or ()}
    held: dict[str, dict] = {}
    for s in (registry or {}).get("signatures") or []:
        cand = s["held"].get("candidate") if is_held(s) else None
        key = s.get("appliance")
        if not isinstance(cand, Mapping) or not cand.get("id") or not key:
            continue
        held[cand["id"]] = {
            "key": key,
            "name": names.get(key) or s.get("label") or key,
            **{f: cand.get(f) for f in HELD_FIELDS},
        }
    for sig in listing.get("signatures") or []:
        if sig.get("review_state") in OFFERED and sig.get("id") in held:
            sig["held_by"] = held[sig["id"]]
    return listing
