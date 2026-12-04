"""Synchronisations around the boot and the panel (#167): an appliance whose
operation state is created after the integration starts to learn from it once
Home Assistant has started, not at the next poll; ``energy_mapper/status``
does not postpone the poll; the device names are read without the deprecated
``DeviceRegistry.devices`` mapping."""

from __future__ import annotations

import logging
from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.energy_mapper.const import UPDATE_INTERVAL

from .test_appliances import subentries
from .test_auto_learn import NEW, TEACHER, _source
from .test_connected import KEY, _call, _prepare, _states, addon
from .test_statistics import settle, setup


def _syncs(mock: AiohttpClientMocker) -> int:
    """Synchronisations so far (each one reads the days of the add-on)."""
    return len([c for c in mock.mock_calls if str(c[1]).endswith("/api/days")])


def _create_states(hass: HomeAssistant) -> None:
    """The washer dryer of another integration, with its entities and states."""
    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("test", "washer")}, name="Washer dryer"
    )
    ent_reg = er.async_get(hass)
    for entity_id, st in _states().items():
        domain, object_id = entity_id.split(".", 1)
        ent_reg.async_get_or_create(
            domain, "test", object_id, suggested_object_id=object_id, device_id=dev.id
        )
        hass.states.async_set(entity_id, st["state"], st["attributes"])


async def test_learning_starts_when_home_assistant_has_started(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    addon(aioclient_mock, NEW)
    hass.set_state(CoreState.starting)
    await setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    # an appliance whose operation state is not there yet: nothing to read
    coordinator.async_add_appliance("Dryer", [_source("run")])
    await settle(hass)
    assert "teacher" not in subentries(entry)[KEY].data
    # its integration loads later in the boot, then Home Assistant has started
    _create_states(hass)
    await settle(hass)
    assert "teacher" not in subentries(entry)[KEY].data  # no poll in between
    before = _syncs(aioclient_mock)
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await settle(hass)
    assert _syncs(aioclient_mock) > before  # then once more for the teacher it got
    assert subentries(entry)[KEY].data["teacher"] == TEACHER


async def test_nothing_extra_when_set_up_after_the_start(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    assert hass.state is CoreState.running
    addon(aioclient_mock, NEW)
    with patch("custom_components.energy_mapper.async_at_started") as at_started:
        await setup(hass, entry)
    at_started.assert_not_called()  # it would synchronise at once, a second time
    before = _syncs(aioclient_mock)
    assert before  # the synchronisation of the first refresh
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await settle(hass)
    assert _syncs(aioclient_mock) == before  # nothing waits for the start


async def test_status_does_not_postpone_the_poll(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    addon(aioclient_mock, NEW)
    await setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    before = _syncs(aioclient_mock)
    client = await hass_ws_client(hass)
    # the panel opens a little before the poll is due
    freezer.tick(UPDATE_INTERVAL - timedelta(minutes=1))
    async_fire_time_changed(hass)
    await settle(hass)
    answer = await _call(client, type="energy_mapper/status")
    assert answer["success"] and answer["result"]["available"], answer
    assert coordinator.data == answer["result"]["health"]
    assert coordinator.last_update_success
    assert _syncs(aioclient_mock) == before
    # the poll still comes when it was due, with its synchronisation
    freezer.tick(timedelta(minutes=1, seconds=1))
    async_fire_time_changed(hass)
    await settle(hass)
    assert _syncs(aioclient_mock) == before + 1


async def test_no_deprecated_device_registry_use(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    caplog,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    caplog.set_level(logging.WARNING)
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/connected_devices")
    assert answer["success"], answer
    assert "Washer dryer" in {d["name"] for d in answer["result"]["devices"]}
    assert "device_registry.devices" not in caplog.text
