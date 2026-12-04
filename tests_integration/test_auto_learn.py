"""An appliance followed by an operation state learns from it by itself
(#142): its state teacher starts when the appliance is created and at the
first synchronisation after an upgrade, with the entities of its device; not
for a relay, a measured appliance or one that has a signature, not after the
user stopped or finished it, not with an older add-on, and not for a state
the recorder does not keep (which the panel is told)."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.energy_mapper.appliances import Appliance, Source, Teacher, new_appliance
from custom_components.energy_mapper.connected import devices, state_teacher

from .conftest import HEALTH
from .test_appliances import pushed, subentries
from .test_connected import COUNTER, JOB, KEY, POWER, PROGRAM, STATE, _call, _prepare, _states
from .test_statistics import settle

NEW = "0.39.0"  # the first add-on that measures whole the runs that end after midnight
TEACHER = {
    "entity_id": STATE,
    "mode": "state",
    "on_states": ["run"],
    "phase_entity": JOB,
    "energy_entity": COUNTER,
    "program_entity": PROGRAM,
}


def _source(*on_states: str) -> Source:
    return Source("switched_load", STATE, on_states or None)


# ---------------------------------------------------------------------------
# pure
# ---------------------------------------------------------------------------
def test_learns_from_state() -> None:
    state = new_appliance("Dryer", [_source("run")])
    assert state.learns_from_state == _source("run")
    assert new_appliance("Heater", [Source("switched_load", "switch.heater")]).learns_from_state is None
    # a variable load is measured over its runs too, but it is no operation state (#16)
    charger = new_appliance("Charger", [Source("switched_load", "sensor.charger_state", variable=True)])
    assert charger.learns_from_state is None
    # measured by a power sensor: nothing to learn; a signature: learned already
    for other in (Source("submeter", POWER), Source("signature", "cycle-2000w")):
        assert new_appliance("Dryer", [_source("run"), other]).learns_from_state is None
    # learning already (from its state or from a plug), or stopped by the user
    for teacher in (Teacher(STATE, None, "state", ("run",)), Teacher(POWER, 1.0)):
        assert Appliance(KEY, "Dryer", "s", (_source("run"),), teacher=teacher).learns_from_state is None
    assert Appliance(KEY, "Dryer", "s", (_source("run"),), auto_learn=False).learns_from_state is None


def test_auto_learn_is_kept_in_the_subentry_only() -> None:
    stopped = Appliance(KEY, "Dryer", "s", (_source("run"),), auto_learn=False)
    data = stopped.subentry_data()
    assert data["auto_learn"] is False
    assert Appliance.from_data(data, "Dryer").auto_learn is False
    # the add-on refuses the keys it does not know
    assert "auto_learn" not in stopped.declaration()
    plain = new_appliance("Dryer", [_source("run")])
    assert "auto_learn" not in plain.subentry_data()
    assert Appliance.from_data(plain.subentry_data(), "Dryer").auto_learn is True


def test_state_teacher() -> None:
    registry = [{"entity_id": e, "device_id": "d1"} for e in _states()]
    listing = devices(registry, _states(), {"d1": "Washer dryer"})
    found = {k: v for k, v in TEACHER.items() if k != "mode"}
    assert state_teacher(listing, STATE, ("run",)) == found
    # the states in which it runs: those of its source, else the running options of the state
    assert state_teacher(listing, STATE)["on_states"] == ["run"]
    assert state_teacher(listing, STATE, ("run", "pause"))["on_states"] == ["run", "pause"]
    # the entities another appliance uses are left to it
    assert state_teacher(listing, STATE, ("run",), taken={JOB, COUNTER}) == {
        **found,
        "phase_entity": None,
        "energy_entity": None,
    }
    # a state without a device: its own states, and nothing else
    assert state_teacher([], "sensor.other_state", ("on",)) == {
        "entity_id": "sensor.other_state",
        "on_states": ["on"],
        "phase_entity": None,
        "energy_entity": None,
        "program_entity": None,
    }
    assert state_teacher([], "sensor.other_state") is None


# ---------------------------------------------------------------------------
# the coordinator
# ---------------------------------------------------------------------------
async def _appliance(client, key: str = KEY) -> dict:
    listing = (await _call(client, type="energy_mapper/appliances"))["result"]["appliances"]
    return next(a for a in listing if a["key"] == key)


async def test_starts_when_the_appliance_is_created(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    entry.runtime_data.coordinator.async_add_appliance("Dryer", [_source("run")])
    await settle(hass)
    data = subentries(entry)[KEY].data
    assert data["teacher"] == TEACHER  # no "since": the stored days count too
    assert "auto_learn" not in data
    dryer = next(a for a in pushed(aioclient_mock)[-1] if a["key"] == KEY)
    assert dryer["teacher"] == TEACHER
    assert dryer["sources"] == [{"type": "switched_load", "entity_id": STATE, "on_states": ["run"]}]
    client = await hass_ws_client(hass)
    shown = await _appliance(client)
    assert (shown["teacher"], shown["learning_off"]) == (TEACHER, None)


async def test_starts_after_an_upgrade_of_the_addon(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    # an older add-on cuts the runs at midnight: nothing is started with it
    await _prepare(hass, aioclient_mock, entry, version="0.38.0")
    coordinator = entry.runtime_data.coordinator
    coordinator.async_add_appliance("Dryer", [_source()])
    await settle(hass)
    assert "teacher" not in subentries(entry)[KEY].data
    # the add-on is updated: the appliance that existed starts to learn
    coordinator.async_set_updated_data({**HEALTH, "version": NEW})
    coordinator.async_schedule_sync()
    await settle(hass)
    # its source forces no state: those of its options that mean it runs
    assert subentries(entry)[KEY].data["teacher"] == TEACHER
    assert next(a for a in pushed(aioclient_mock)[-1] if a["key"] == KEY)["teacher"] == TEACHER


async def test_not_for_the_others(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    hass.states.async_set("switch.heater", "off")
    coordinator = entry.runtime_data.coordinator
    coordinator.async_add_appliance("Heater", [Source("switched_load", "switch.heater")])
    # followed by its state and measured by a power sensor: nothing to learn
    coordinator.async_add_appliance("Dryer", [_source("run"), Source("submeter", POWER)])
    await settle(hass)
    assert not [k for k, s in subentries(entry).items() if "teacher" in s.data]


async def test_another_appliance_keeps_its_entities(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    coordinator = entry.runtime_data.coordinator
    # a first appliance of the same device, with the device's counter and programme
    coordinator.async_add_appliance("Washer", [Source("switched_load", JOB, ("drying",))])
    await settle(hass)
    washer = subentries(entry)[f"load:{JOB}"].data["teacher"]
    assert (washer["entity_id"], washer["on_states"]) == (JOB, ["drying"])
    assert (washer["energy_entity"], washer["program_entity"]) == (COUNTER, PROGRAM)
    # the second one learns from its own state, without what the first one reads
    coordinator.async_add_appliance("Dryer", [_source("run")])
    await settle(hass)
    assert subentries(entry)[KEY].data["teacher"] == {
        "entity_id": STATE,
        "mode": "state",
        "on_states": ["run"],
    }
    assert subentries(entry)[f"load:{JOB}"].data["teacher"] == washer


async def test_stopped_by_the_user_it_does_not_start_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    coordinator = entry.runtime_data.coordinator
    coordinator.async_add_appliance("Dryer", [_source("run")])
    await settle(hass)
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/stop_teaching", appliance=KEY, use=False)
    assert answer["success"], answer
    await settle(hass)
    coordinator.async_schedule_sync()
    await settle(hass)
    data = subentries(entry)[KEY].data
    assert "teacher" not in data and data["auto_learn"] is False
    dryer = next(a for a in pushed(aioclient_mock)[-1] if a["key"] == KEY)
    assert "teacher" not in dryer and "auto_learn" not in dryer
    assert (await _appliance(client))["learning_off"] is None
    # the user may start it again from the card, as before
    answer = await _call(
        client, type="energy_mapper/teach", appliance=KEY, entity_id=STATE, mode="state", on_states=["run"]
    )
    assert answer["success"], answer
    assert subentries(entry)[KEY].data["teacher"]["entity_id"] == STATE


async def test_finished_it_does_not_start_again(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    coordinator = entry.runtime_data.coordinator
    coordinator.async_add_appliance("Dryer", [_source("run")])
    await settle(hass)
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/stop_teaching", appliance=KEY, use=True)
    assert answer["success"], answer
    await settle(hass)
    data = subentries(entry)[KEY].data
    assert [s["type"] for s in data["sources"]] == ["switched_load", "signature", "signature"]
    assert "teacher" not in data and data["auto_learn"] is False
    # its signature sent back to review: still not started behind the user's back
    await coordinator.async_update_appliance(
        KEY,
        lambda a: Appliance(
            a.key, a.name, a.statistic_id, a.sources[:1], a.subentry_id, auto_learn=a.auto_learn
        ),
    )
    await settle(hass)
    assert "teacher" not in subentries(entry)[KEY].data


async def test_a_state_the_recorder_does_not_keep(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    coordinator = entry.runtime_data.coordinator
    with patch(
        "custom_components.energy_mapper.coordinator.recorder_filter", return_value=lambda e: e != STATE
    ):
        coordinator.async_add_appliance("Dryer", [_source("run")])
        await settle(hass)
        assert "teacher" not in subentries(entry)[KEY].data
        client = await hass_ws_client(hass)
        assert (await _appliance(client))["learning_off"] == "not_recorded"
    # once the recorder keeps it, the learning starts at the next synchronisation
    coordinator.async_schedule_sync()
    await settle(hass)
    assert subentries(entry)[KEY].data["teacher"] == TEACHER
    assert (await _appliance(client))["learning_off"] is None
