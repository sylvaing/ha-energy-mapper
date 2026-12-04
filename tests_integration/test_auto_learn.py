"""An appliance followed by an operation state learns from it by itself
(#142): its state teacher starts when the appliance is created and at the
first synchronisation after an upgrade, with the entities of its device; not
for a relay, a measured appliance or one that has a signature, not after the
user stopped or finished it, not with an older add-on, and not for a state
the recorder does not keep (which the panel is told)."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.energy_mapper.appliances import Appliance, Source, Teacher, new_appliance
from custom_components.energy_mapper.connected import devices, is_operation, state_teacher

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


# ---------------------------------------------------------------------------
# the programme: a run / pause / stop control is none (#169)
# ---------------------------------------------------------------------------
DRYER_STATE = "sensor.dryer_machine_state"
DRYER_CONTROL = "select.dryer"
DRYER_JOB = "sensor.dryer_job_state"
DISHWASHER_STATE = "sensor.dishwasher_operation_state"
DISHWASHER_PROGRAM = "select.dishwasher_active_program"


def _dryer_states() -> dict[str, dict]:
    """A dryer whose operation state and control select share the same
    run / pause / stop options, and a job state as its phase."""
    return {
        DRYER_STATE: {
            "state": "stop",
            "attributes": {"device_class": "enum", "options": ["pause", "run", "stop"]},
        },
        DRYER_CONTROL: {"state": "stop", "attributes": {"options": ["stop", "run", "pause"]}},
        DRYER_JOB: {
            "state": "none",
            "attributes": {
                "device_class": "enum",
                "options": ["cooling", "drying", "finished", "none", "refreshing", "weight_sensing"],
            },
        },
    }


def _dishwasher_states() -> dict[str, dict]:
    alert = {"device_class": "enum", "options": ["confirmed", "off", "present"]}
    return {
        DISHWASHER_STATE: {
            "state": "ready",
            "attributes": {
                "device_class": "enum",
                "options": ["inactive", "ready", "delayedstart", "run", "pause", "finished"],
            },
        },
        "sensor.dishwasher_program_finished": {"state": "off", "attributes": alert},
        DISHWASHER_PROGRAM: {"state": "unknown", "attributes": {"options": ["eco_50", "auto_2", "quick_45"]}},
        "select.dishwasher_selected_program": {
            "state": "eco_50",
            "attributes": {"options": ["eco_50", "auto_2"]},
        },
    }


async def _device(hass: HomeAssistant, name: str, states: dict[str, dict]) -> None:
    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("test", name)}, name=name
    )
    ent_reg = er.async_get(hass)
    for entity_id, st in states.items():
        domain, object_id = entity_id.split(".", 1)
        ent_reg.async_get_or_create(
            domain, "test", object_id, suggested_object_id=object_id, device_id=dev.id
        )
        hass.states.async_set(entity_id, st["state"], st["attributes"])
    await settle(hass)


def test_is_operation() -> None:
    assert is_operation(["stop", "run", "pause"])
    assert is_operation(["On", "OFF"])
    # the options of the appliance's own operation state
    assert is_operation(["ready", "run"], ["inactive", "ready", "run"])
    assert not is_operation(["eco_50", "auto_2"], ["inactive", "ready", "run"])
    assert not is_operation(["cotton", "stop"])
    assert not is_operation([])


def test_a_control_select_is_no_programme() -> None:
    states = _dryer_states()
    registry = [{"entity_id": e, "device_id": "d"} for e in states]
    (dev,) = devices(registry, states, {"d": "Dryer"})
    assert dev["proposal"]["entity_id"] == DRYER_STATE
    assert dev["proposal"]["phase_entity"] == DRYER_JOB
    assert dev["proposal"]["program_entity"] is None
    # still listed, for a manual choice
    assert DRYER_CONTROL in [e["entity_id"] for e in dev["entities"]]
    # an enum of run states is no programme either
    states[DRYER_CONTROL] = {
        "state": "idle",
        "attributes": {"device_class": "enum", "options": ["idle", "end"]},
    }
    registry = [{"entity_id": e, "device_id": "d"} for e in states]
    (dev,) = devices(registry, states, {"d": "Dryer"})
    assert dev["proposal"]["program_entity"] is None


async def test_auto_learn_without_a_control_as_programme(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    await _device(hass, "Dryer", _dryer_states())
    await _device(hass, "Dishwasher", _dishwasher_states())
    coordinator = entry.runtime_data.coordinator
    coordinator.async_add_appliance("Dryer", [Source("switched_load", DRYER_STATE, ("run",))])
    coordinator.async_add_appliance("Dishwasher", [Source("switched_load", DISHWASHER_STATE, ("run",))])
    await settle(hass)
    assert subentries(entry)[f"load:{DRYER_STATE}"].data["teacher"] == {
        "entity_id": DRYER_STATE,
        "mode": "state",
        "on_states": ["run"],
        "phase_entity": DRYER_JOB,
    }
    # a select of real programme names still is the programme
    assert subentries(entry)[f"load:{DISHWASHER_STATE}"].data["teacher"] == {
        "entity_id": DISHWASHER_STATE,
        "mode": "state",
        "on_states": ["run"],
        "program_entity": DISHWASHER_PROGRAM,
    }


async def test_a_stored_control_programme_is_dropped(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await _prepare(hass, aioclient_mock, entry, version=NEW)
    await _device(hass, "Dryer", _dryer_states())
    await _device(hass, "Dishwasher", _dishwasher_states())
    coordinator = entry.runtime_data.coordinator
    # taught before #169: the control select as the programme
    wrong = Teacher(DRYER_STATE, 123.0, "state", ("run",), DRYER_JOB, None, DRYER_CONTROL)
    right = Teacher(DISHWASHER_STATE, 456.0, "state", ("run",), None, None, DISHWASHER_PROGRAM)
    coordinator.async_add_appliance("Dryer", [Source("switched_load", DRYER_STATE, ("run",))], (), wrong)
    coordinator.async_add_appliance(
        "Dishwasher", [Source("switched_load", DISHWASHER_STATE, ("run",))], (), right
    )
    coordinator.async_schedule_sync()
    await settle(hass)
    # the learning goes on, with everything else
    fixed = {
        "entity_id": DRYER_STATE,
        "since": 123.0,
        "mode": "state",
        "on_states": ["run"],
        "phase_entity": DRYER_JOB,
    }
    assert subentries(entry)[f"load:{DRYER_STATE}"].data["teacher"] == fixed
    assert subentries(entry)[f"load:{DISHWASHER_STATE}"].data["teacher"] == right.as_dict()
    dryer = next(a for a in pushed(aioclient_mock)[-1] if a["key"] == f"load:{DRYER_STATE}")
    assert dryer["teacher"] == fixed
    # an entity that is gone is kept until it tells its options
    hass.states.async_remove(DISHWASHER_PROGRAM)
    coordinator.async_schedule_sync()
    await settle(hass)
    assert subentries(entry)[f"load:{DISHWASHER_STATE}"].data["teacher"] == right.as_dict()
