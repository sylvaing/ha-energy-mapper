"""Repairs fix flows of Energy Mapper.

``takeover_removed_<key>`` (#13): an appliance that had taken over a device
of the Energy dashboard was deleted (or merged into another), so its
statistic is gone; after the user's confirmation the device it replaced is
put back in the Energy dashboard.

``added_removed_<key>`` (#108): an appliance the panel had added to the
Energy dashboard as a new device was deleted (or merged into another); after
the user's confirmation its entry, which points to a cleared statistic, is
removed.

``measured_duplicate_<key>`` with ``partial`` (#195): one signature of an
appliance that has other sources is measured by a real sensor (it was merged
into the appliance by mistake); after the user's confirmation that signature
is sent back to review, the appliance keeps everything else.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import ReviewError
from .takeover import TakeoverError


class RestoreTakeoverFlow(ConfirmRepairFlow):
    """Confirm, then restore the device the deleted appliance took over (or,
    ``added``: remove the entry of the deleted appliance the panel added)."""

    def __init__(self, entry_id: str, key: str, added: bool = False) -> None:
        self._entry_id = entry_id
        self._key = key
        self._added = added

    async def async_step_confirm(self, user_input: dict[str, str] | None = None):
        if user_input is None:
            return await super().async_step_confirm()
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        try:
            coordinator = entry.runtime_data.coordinator
            if self._added:
                await coordinator.async_remove_from_dashboard(self._key)
            else:
                await coordinator.async_undo_take_over(self._key)
        except TakeoverError:
            return self.async_abort(reason="nothing_to_restore")
        return self.async_create_entry(data={})


class DetachSignatureFlow(ConfirmRepairFlow):
    """Confirm, then send the measured signature of the appliance back to
    review (#195, ``async_back_to_review``)."""

    def __init__(self, entry_id: str, key: str, signature_id: str) -> None:
        self._entry_id = entry_id
        self._key = key
        self._signature_id = signature_id

    async def async_step_confirm(self, user_input: dict[str, str] | None = None):
        if user_input is None:
            return await super().async_step_confirm()
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        try:
            await entry.runtime_data.coordinator.async_back_to_review(self._key, self._signature_id)
        except ReviewError:
            return self.async_abort(reason="nothing_to_detach")
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None
) -> RepairsFlow:
    data = data or {}
    if data.get("kind") == "detach":
        return DetachSignatureFlow(
            str(data.get("entry_id")), str(data.get("key")), str(data.get("signature_id"))
        )
    return RestoreTakeoverFlow(str(data.get("entry_id")), str(data.get("key")), data.get("kind") == "added")
