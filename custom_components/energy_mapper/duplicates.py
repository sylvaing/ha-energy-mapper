"""Appliances a real measurement duplicates (#141).

The add-on finds, every night, the signatures that a measured sub-meter (a
smart plug, a CT clamp) measures: found in the curve on the days the sensor
was missing, gone since it measures (``measured_by`` in its registry). An
appliance made of such a signature is a duplicate of the sensor: there is
nothing left to estimate, so its card says so and offers to **merge** it
with the sensor or to **delete** it, instead of *Add to the Energy
dashboard* and *Replace*.

An appliance that also has sources the sensor does not measure (another
signature, a relay, ...) is only **partly** a duplicate (``partial``, #195):
the measured signature was merged into it by mistake (found while the sensor
was missing, it was mostly the sensor's appliance). Merging the whole
appliance with the sensor, or deleting it, would lose the real appliance:
its card and its Repairs issue offer to send that one signature back to
review instead, and the appliance stays offered to the Energy dashboard.

Pure functions on the appliances and the add-on's registry, testable
without Home Assistant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .appliances import KIND_SIGNATURE, KIND_SUBMETER, Appliance

STATE_MEASURED = "measured"  # the sensor measures the appliance now
STATE_UNAVAILABLE = "unavailable"  # it stopped: the signature counts it again


def duplicates(appliances: Iterable[Appliance], registry: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Appliance key -> ``{"signature_id", "entity_id", "name", "state",
    "since", "target", "partial"}`` for the appliances one of whose
    signatures a real sensor measures (the first such signature).
    ``target``: the key of the appliance that already has that sensor as a
    source, which *Merge* joins, else None (the sensor becomes a source of
    this appliance). ``partial``: the appliance has other sources that no
    such sensor measures (#195): only that signature is a duplicate. An
    appliance that has the sensor itself is not a duplicate: it was merged."""
    appliances = list(appliances)
    measured = {
        s["id"]: s["measured_by"]
        for s in registry.get("signatures") or []
        if s.get("id") and isinstance(s.get("measured_by"), Mapping) and s["measured_by"].get("entity_id")
    }
    owner = {s.id: a.key for a in appliances for s in a.sources if s.type == KIND_SUBMETER}
    out: dict[str, dict[str, Any]] = {}
    for a in appliances:
        for s in a.sources:
            by = measured.get(s.id) if s.type == KIND_SIGNATURE else None
            if by is None:
                continue
            entity_id = str(by["entity_id"])
            if owner.get(entity_id) == a.key:
                continue
            others = [o for o in a.sources if not (o.type == KIND_SIGNATURE and o.id in measured)]
            out[a.key] = {
                "signature_id": s.id,
                "entity_id": entity_id,
                "name": str(by.get("name") or entity_id),
                "state": by.get("state") or STATE_MEASURED,
                "since": by.get("since"),
                "target": owner.get(entity_id),
                "partial": bool(others),
            }
            break
    return out
