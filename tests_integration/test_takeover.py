"""Take over tracking in the Energy dashboard (#13): the pure replacement
rules, the websocket commands, the Energy dashboard prefs before and after,
Undo, and the Repairs issue of a deleted appliance."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.energy_mapper.appliances import KIND_SUBMETER, Source
from custom_components.energy_mapper.const import DOMAIN
from custom_components.energy_mapper.coordinator import ISSUE_ADDED_PREFIX, ISSUE_TAKEOVER_PREFIX
from custom_components.energy_mapper.takeover import (
    BLOCKED_MEASURED,
    REASON_DEVICE,
    REASON_ESTIMATE,
    TakeoverError,
    add,
    is_computed,
    is_estimate,
    others,
    pickable,
    remove,
    restore,
    suggestion,
    take_over,
)

from .test_appliances import full_registry, reconfigure, subentries, two_days
from .test_statistics import HEATER, KETTLE, mock_addon, settle, setup

ESTIMATE = "sensor.boiler_estimated_energy"  # estimated from the relay switch.water_heater
FRIDGE = "sensor.fridge_energy"
LAMP = "sensor.lamp_energy"  # nested in the estimate
SOLAR = {"type": "solar", "stat_energy_from": "sensor.solar_energy"}
# the flags of a device in energy_mapper/tracking (#140, #164)
MEASURED = {"estimate": False, "computed": False, "marked": False}
ESTIMATED = {"estimate": True, "computed": False, "marked": False}


def prefs_devices() -> list[dict[str, Any]]:
    return [
        {"stat_consumption": FRIDGE},
        {"stat_consumption": ESTIMATE, "name": "Boiler", "stat_rate": "sensor.boiler_estimated_power"},
        {"stat_consumption": LAMP, "included_in_stat": ESTIMATE},
    ]


# ---------------------------------------------------------------------------
# pure rules
# ---------------------------------------------------------------------------
def test_take_over_in_place() -> None:
    devices = [{"stat_consumption": "sensor.house_sub"}, *prefs_devices()]
    devices[2]["included_in_stat"] = "sensor.house_sub"
    before = [dict(d) for d in devices]
    out, record = take_over(devices, ESTIMATE, HEATER)
    assert devices == before  # not modified
    assert out == [
        {"stat_consumption": "sensor.house_sub"},
        {"stat_consumption": FRIDGE},
        # same place, same parent; no name (the appliance's), no estimated power
        {"stat_consumption": HEATER, "included_in_stat": "sensor.house_sub"},
        {"stat_consumption": LAMP, "included_in_stat": HEATER},
    ]
    assert record == {"statistic_id": HEATER, "replaced": before[2], "children": [LAMP]}
    # undo gives back exactly what was there
    assert restore(out, record) == before


def test_take_over_refusals() -> None:
    devices = prefs_devices()
    with pytest.raises(TakeoverError) as err:
        take_over(devices, "sensor.unknown_energy", HEATER)
    assert err.value.code == "not_found"
    with pytest.raises(TakeoverError) as err:
        take_over([*devices, {"stat_consumption": HEATER}], ESTIMATE, HEATER)
    assert err.value.code == "already_tracked"
    with pytest.raises(TakeoverError) as err:
        take_over([*devices, {"stat_consumption": KETTLE}], KETTLE, HEATER)
    assert err.value.code == "invalid_format"
    mixed = [*devices, {"stat_consumption": KETTLE}]
    assert [d["stat_consumption"] for d in others(mixed)] == [FRIDGE, ESTIMATE, LAMP]
    # only an estimate may be replaced, never a real measurement nor one of ours (#140)
    assert [d["stat_consumption"] for d in pickable(mixed, {ESTIMATE, KETTLE})] == [ESTIMATE]
    with pytest.raises(TakeoverError) as err:
        take_over(devices, FRIDGE, HEATER, {ESTIMATE})
    assert err.value.code == BLOCKED_MEASURED
    assert take_over(devices, ESTIMATE, HEATER, {ESTIMATE})[1]["replaced"] == devices[1]


def test_is_estimate() -> None:
    """Estimated: a source_entity, an estimating integration, or a Riemann sum
    / utility meter of one. Anything else is a real measurement (#140)."""
    source_of = {ESTIMATE: "switch.water_heater"}
    platform_of = {
        ESTIMATE: "powercalc",
        "sensor.lamp_fixed_energy": "powercalc",
        FRIDGE: "shelly",
        "sensor.clamp_energy": "integration",
        "sensor.est_power_energy": "integration",
        "sensor.est_monthly": "utility_meter",
        "sensor.est_power": "powercalc",
        "sensor.template_energy": "template",
        "sensor.clamp_power": "mqtt",
        "sensor.loop_a": "integration",
        "sensor.loop_b": "integration",
    }
    wrapped_of = {
        "sensor.clamp_energy": "sensor.clamp_power",
        "sensor.est_power_energy": "sensor.est_power",
        "sensor.est_monthly": "sensor.est_power_energy",
        "sensor.loop_a": "sensor.loop_b",
        "sensor.loop_b": "sensor.loop_a",
    }

    def estimate(entity_id: str | None) -> bool:
        return is_estimate(entity_id, source_of, platform_of, wrapped_of)

    assert estimate(ESTIMATE)
    assert estimate("sensor.lamp_fixed_energy")
    assert estimate("sensor.est_power_energy")
    assert estimate("sensor.est_monthly")
    assert not estimate(FRIDGE)  # a smart plug
    assert not estimate("sensor.clamp_energy")  # the Riemann sum of a CT clamp
    assert not estimate("sensor.template_energy")
    assert not estimate("sensor.unknown_energy")
    assert not estimate("sensor.loop_a")
    assert not estimate(None)


def test_is_computed_and_marked_estimates() -> None:
    """A template, or a Riemann sum / utility meter of one, is computed: the
    user may mark it as an estimate (#164). A mark on anything else (a smart
    plug, a CT clamp's Riemann sum, an unknown sensor) is ignored."""
    source_of: dict[str, str | None] = {}
    platform_of = {
        "sensor.template_energy": "template",
        "sensor.template_power_energy": "integration",
        "sensor.template_power": "template",
        "sensor.template_monthly": "utility_meter",
        FRIDGE: "shelly",
        "sensor.clamp_energy": "integration",
        "sensor.clamp_power": "mqtt",
        "sensor.loop_a": "integration",
        "sensor.loop_b": "integration",
    }
    wrapped_of = {
        "sensor.template_power_energy": "sensor.template_power",
        "sensor.template_monthly": "sensor.template_power_energy",
        "sensor.clamp_energy": "sensor.clamp_power",
        "sensor.loop_a": "sensor.loop_b",
        "sensor.loop_b": "sensor.loop_a",
    }
    computed = [
        "sensor.template_energy",
        "sensor.template_power_energy",
        "sensor.template_monthly",
    ]
    real = [FRIDGE, "sensor.clamp_energy", "sensor.unknown_energy", "sensor.loop_a", "energy_mapper:x", None]
    for entity_id in computed:
        assert is_computed(entity_id, platform_of, wrapped_of), entity_id
        # a measurement until the user marks it
        assert not is_estimate(entity_id, source_of, platform_of, wrapped_of)
        assert is_estimate(entity_id, source_of, platform_of, wrapped_of, marked={entity_id})
    for entity_id in real:
        assert not is_computed(entity_id, platform_of, wrapped_of), entity_id
        assert not is_estimate(entity_id, source_of, platform_of, wrapped_of, marked={entity_id}), entity_id
    # the mark is per device: another template stays a measurement
    assert not is_estimate(
        "sensor.template_energy", source_of, platform_of, wrapped_of, marked={"sensor.template_monthly"}
    )
    # pickable and take_over honour the estimates given, marks included
    devices = [{"stat_consumption": "sensor.template_energy"}, {"stat_consumption": FRIDGE}]
    marked = {
        d["stat_consumption"]
        for d in devices
        if is_estimate(
            d["stat_consumption"],
            source_of,
            platform_of,
            wrapped_of,
            marked={"sensor.template_energy", FRIDGE},
        )
    }
    assert marked == {"sensor.template_energy"}
    assert pickable(devices, marked) == [devices[0]]
    with pytest.raises(TakeoverError) as err:
        take_over(devices, FRIDGE, "energy_mapper:load_x_energy", marked)
    assert err.value.code == BLOCKED_MEASURED
    out, _ = take_over(devices, "sensor.template_energy", "energy_mapper:load_x_energy", marked)
    assert out[0] == {"stat_consumption": "energy_mapper:load_x_energy"}


def test_restore_never_leaves_both() -> None:
    out, record = take_over(prefs_devices(), ESTIMATE, HEATER)
    # the old device was added again by hand: the statistic just leaves
    again = [*out, {"stat_consumption": ESTIMATE}]
    restored = restore(again, record)
    assert [d["stat_consumption"] for d in restored] == [FRIDGE, LAMP, ESTIMATE]
    assert restored[1]["included_in_stat"] == ESTIMATE
    # the statistic was removed by hand: the old device comes back at the end
    gone = [d for d in out if d["stat_consumption"] != HEATER]
    restored = restore(gone, record)
    assert [d["stat_consumption"] for d in restored] == [FRIDGE, LAMP, ESTIMATE]
    assert all(d["stat_consumption"] != HEATER for d in restored)
    # the statistic was nested meanwhile: the old device takes its nesting
    moved = [{**d, "included_in_stat": FRIDGE} if d["stat_consumption"] == HEATER else d for d in out]
    assert restore(moved, record)[1] == {
        "stat_consumption": ESTIMATE,
        "name": "Boiler",
        "stat_rate": "sensor.boiler_estimated_power",
        "included_in_stat": FRIDGE,
    }


def test_suggestion() -> None:
    relays = ["switch.water_heater"]
    source_of = {ESTIMATE: "switch.water_heater", FRIDGE: None, "sensor.plug_energy": None}
    device_of = {"switch.water_heater": "dev1", "sensor.plug_energy": "dev1", FRIDGE: "dev2"}
    assert suggestion({"stat_consumption": ESTIMATE}, relays, source_of, device_of) == REASON_ESTIMATE
    assert (
        suggestion({"stat_consumption": "sensor.plug_energy"}, relays, source_of, device_of) == REASON_DEVICE
    )
    assert suggestion({"stat_consumption": FRIDGE}, relays, source_of, device_of) is None
    assert suggestion({"stat_consumption": ESTIMATE}, [], source_of, device_of) is None
    assert (
        suggestion({"stat_consumption": HEATER}, relays, {HEATER: "switch.water_heater"}, device_of) is None
    )


# ---------------------------------------------------------------------------
# Home Assistant
# ---------------------------------------------------------------------------
async def _call(client, **msg) -> dict[str, Any]:
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def _prepare(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry):
    """Energy Mapper with a heater (relay) and a kettle (signature), and an
    Energy dashboard where the heater is estimated from its relay."""
    mock_addon(aioclient_mock, two_days(), full_registry())
    await setup(hass, entry)
    hass.states.async_set(
        ESTIMATE, "12.5", {"source_entity": "switch.water_heater", "friendly_name": "Boiler"}
    )
    hass.states.async_set(FRIDGE, "3.1", {"friendly_name": "Fridge"})
    hass.states.async_set(LAMP, "0.4", {"friendly_name": "Lamp"})
    manager = await async_get_manager(hass)
    await manager.async_update({"energy_sources": [SOLAR], "device_consumption": prefs_devices()})
    return manager


async def test_commands_are_for_admins(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    client = await hass_ws_client(hass, hass_read_only_access_token)
    for msg in (
        {"type": "energy_mapper/tracking"},
        {
            "type": "energy_mapper/take_over",
            "appliance": "load:switch.water_heater",
            "stat_consumption": ESTIMATE,
        },
        {"type": "energy_mapper/undo_take_over", "appliance": "load:switch.water_heater"},
        {"type": "energy_mapper/mark_estimate", "stat_consumption": FRIDGE, "estimate": True},
    ):
        answer = await _call(client, **msg)
        assert answer["error"]["code"] == "unauthorized", msg
    assert manager.data["device_consumption"] == prefs_devices()


async def test_take_over_and_undo(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    client = await hass_ws_client(hass)

    # the estimate of the heater's relay is suggested; only an estimate can be replaced
    answer = await _call(client, type="energy_mapper/tracking")
    assert answer["success"], answer
    result = answer["result"]
    assert result["devices"] == [
        {"stat_consumption": FRIDGE, "name": "Fridge", "included_in_stat": None, **MEASURED},
        {"stat_consumption": ESTIMATE, "name": "Boiler", "included_in_stat": None, **ESTIMATED},
        {"stat_consumption": LAMP, "name": "Lamp", "included_in_stat": ESTIMATE, **MEASURED},
    ]
    by_key = {a["key"]: a for a in result["appliances"]}
    heater = by_key["load:switch.water_heater"]
    assert heater == {
        "key": "load:switch.water_heater",
        "statistic_id": HEATER,
        "in_dashboard": False,
        "taken_over": None,
        "suggested": [{"stat_consumption": ESTIMATE, "reason": REASON_ESTIMATE}],
        "addable": False,
        "added": False,
        "blocked": None,
    }
    assert by_key["signature:short-2000w"]["suggested"] == []

    # a real measurement (the fridge's plug) is never replaced (#140)
    answer = await _call(
        client, type="energy_mapper/take_over", appliance="load:switch.water_heater", stat_consumption=FRIDGE
    )
    assert answer["error"]["code"] == BLOCKED_MEASURED
    assert manager.data["device_consumption"] == prefs_devices()

    # take over: one update, in place, nothing else touched
    answer = await _call(
        client,
        type="energy_mapper/take_over",
        appliance="load:switch.water_heater",
        stat_consumption=ESTIMATE,
    )
    assert answer["success"], answer
    assert manager.data["energy_sources"] == [SOLAR]
    assert manager.data["device_consumption"] == [
        {"stat_consumption": FRIDGE},
        {"stat_consumption": HEATER},
        {"stat_consumption": LAMP, "included_in_stat": HEATER},
    ]
    record = entry.runtime_data.coordinator.takeovers["load:switch.water_heater"]
    assert record["replaced"] == prefs_devices()[1]
    heater = {
        a["key"]: a for a in (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]
    }["load:switch.water_heater"]
    assert heater["in_dashboard"] is True
    assert heater["taken_over"] == {"stat_consumption": ESTIMATE, "name": "Boiler"}
    assert heater["suggested"] == []

    # never two sources: a second take-over of the same appliance is refused
    answer = await _call(
        client, type="energy_mapper/take_over", appliance="load:switch.water_heater", stat_consumption=FRIDGE
    )
    assert answer["error"]["code"] == "already_tracked"
    # the kettle cannot take over a device that is no longer there
    answer = await _call(
        client, type="energy_mapper/take_over", appliance="signature:short-2000w", stat_consumption=ESTIMATE
    )
    assert answer["error"]["code"] == "not_found"
    answer = await _call(client, type="energy_mapper/take_over", appliance="nope", stat_consumption=FRIDGE)
    assert answer["error"]["code"] == "not_found"

    # undo: the estimate is back where it was
    answer = await _call(client, type="energy_mapper/undo_take_over", appliance="load:switch.water_heater")
    assert answer["success"], answer
    assert manager.data["device_consumption"] == prefs_devices()
    assert entry.runtime_data.coordinator.takeovers == {}
    answer = await _call(client, type="energy_mapper/undo_take_over", appliance="load:switch.water_heater")
    assert answer["error"]["code"] == "not_found"


async def test_appliance_without_statistic(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """A power sensor's appliance has no statistic of its own; one whose
    statistic is not imported yet cannot take over either."""
    manager = await _prepare(hass, aioclient_mock, entry)
    await reconfigure(
        hass, entry, "signature:medium-2000w", "link_sensor", {"entity_id": "sensor.plug_power"}
    )
    client = await hass_ws_client(hass)
    keys = {a["key"] for a in (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]}
    assert "signature:medium-2000w" not in keys
    answer = await _call(
        client, type="energy_mapper/take_over", appliance="signature:medium-2000w", stat_consumption=FRIDGE
    )
    assert answer["error"]["code"] == "no_statistic"
    assert manager.data["device_consumption"] == prefs_devices()


async def test_suggested_by_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """An estimate of the relay's own device is suggested; the energy sensor
    of that device (a smart plug measuring it) is a real measurement: never
    suggested, never replaced (#140)."""
    manager = await _prepare(hass, aioclient_mock, entry)
    devices = [
        *prefs_devices(),
        {"stat_consumption": "sensor.plug_energy"},
        {"stat_consumption": "sensor.heater_estimate_energy"},
    ]
    await manager.async_update({"device_consumption": devices})
    other = MockConfigEntry(domain="test")
    other.add_to_hass(hass)
    dev = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("test", "plug")}
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "switch", "test", "relay", suggested_object_id="water_heater", device_id=dev.id
    )
    plug = ent_reg.async_get_or_create(
        "sensor", "test", "plug", suggested_object_id="plug_energy", device_id=dev.id
    )
    assert plug.entity_id == "sensor.plug_energy"
    estimate = ent_reg.async_get_or_create(
        "sensor", "powercalc", "heater", suggested_object_id="heater_estimate_energy", device_id=dev.id
    )
    assert estimate.entity_id == "sensor.heater_estimate_energy"
    client = await hass_ws_client(hass)
    result = (await _call(client, type="energy_mapper/tracking"))["result"]
    heater = {a["key"]: a for a in result["appliances"]}["load:switch.water_heater"]
    assert heater["suggested"] == [
        {"stat_consumption": ESTIMATE, "reason": REASON_ESTIMATE},
        {"stat_consumption": "sensor.heater_estimate_energy", "reason": REASON_DEVICE},
    ]
    flags = {d["stat_consumption"]: d["estimate"] for d in result["devices"]}
    assert flags["sensor.plug_energy"] is False
    assert flags["sensor.heater_estimate_energy"] is True
    answer = await _call(
        client,
        type="energy_mapper/take_over",
        appliance="load:switch.water_heater",
        stat_consumption="sensor.plug_energy",
    )
    assert answer["error"]["code"] == BLOCKED_MEASURED
    assert manager.data["device_consumption"] == devices


async def test_measured_appliance_is_never_added_nor_replaces(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """An appliance a sensor of its own measures (merged with a sub-meter)
    has nothing to estimate: no Add, no Replace, refused by the websocket
    too (#140)."""
    manager = await _prepare(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    _, target = coordinator._target("load:switch.water_heater")
    measured = replace(target, sources=(*target.sources, Source(KIND_SUBMETER, "sensor.heater_power")))
    hass.config_entries.async_update_subentry(
        entry, subentries(entry)["load:switch.water_heater"], data=measured.subentry_data()
    )
    await settle(hass)
    client = await hass_ws_client(hass)
    heater = {
        a["key"]: a for a in (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]
    }["load:switch.water_heater"]
    assert heater["blocked"] == BLOCKED_MEASURED
    assert heater["suggested"] == []
    assert heater["addable"] is False
    for msg in (
        {"type": "energy_mapper/take_over", "stat_consumption": ESTIMATE},
        {"type": "energy_mapper/add_to_dashboard"},
    ):
        answer = await _call(client, appliance="load:switch.water_heater", **msg)
        assert answer["error"]["code"] == BLOCKED_MEASURED, msg
    assert manager.data["device_consumption"] == prefs_devices()


async def test_deleted_appliance_offers_a_restore(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_ws_client(hass)
    answer = await _call(
        client,
        type="energy_mapper/take_over",
        appliance="load:switch.water_heater",
        stat_consumption=ESTIMATE,
    )
    assert answer["success"], answer
    issue_id = ISSUE_TAKEOVER_PREFIX + "load:switch.water_heater"

    mock_addon(aioclient_mock, two_days(), full_registry())
    hass.config_entries.async_remove_subentry(
        entry, subentries(entry)["load:switch.water_heater"].subentry_id
    )
    await settle(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.is_fixable
    assert issue.translation_placeholders == {"name": "Water heater", "device": "Boiler"}
    # nothing changed without a confirmation
    assert {"stat_consumption": HEATER} in manager.data["device_consumption"]
    # the record is stored: after a restart (issues not persistent) the issue is back
    ir.async_delete_issue(hass, DOMAIN, issue_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    http = await hass_client()
    resp = await http.post("/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id})
    assert resp.status == 200
    flow = await resp.json()
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == {"name": "Water heater", "device": "Boiler"}
    resp = await http.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    assert resp.status == 200
    assert (await resp.json())["type"] == "create_entry"
    assert manager.data["device_consumption"] == prefs_devices()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert entry.runtime_data.coordinator.takeovers == {}


# ---------------------------------------------------------------------------
# "Add to the Energy dashboard" (#108)
# ---------------------------------------------------------------------------
def test_add_appends_and_remove_takes_only_it() -> None:
    devices = prefs_devices()
    before = [dict(d) for d in devices]
    out, record = add(devices, KETTLE)
    assert devices == before  # not modified
    assert out == [*before, {"stat_consumption": KETTLE}]  # no name, no stat_rate
    assert record == {"statistic_id": KETTLE, "included_in_stat": None}
    assert remove(out, KETTLE) == before

    # inside a sub-meter of its circuit; a device nested in it later goes to its parent
    out, record = add(devices, KETTLE, FRIDGE)
    assert out[-1] == {"stat_consumption": KETTLE, "included_in_stat": FRIDGE}
    assert record["included_in_stat"] == FRIDGE
    nested = [*out, {"stat_consumption": "sensor.toaster_energy", "included_in_stat": KETTLE}]
    assert remove(nested, KETTLE) == [
        *before,
        {"stat_consumption": "sensor.toaster_energy", "included_in_stat": FRIDGE},
    ]
    top = [
        *before,
        {"stat_consumption": KETTLE},
        {"stat_consumption": "sensor.toaster_energy", "included_in_stat": KETTLE},
    ]
    assert remove(top, KETTLE) == [*before, {"stat_consumption": "sensor.toaster_energy"}]
    # removed by hand already: nothing changes
    assert remove(before, KETTLE) == before


def test_add_refusals() -> None:
    devices = prefs_devices()
    with pytest.raises(TakeoverError) as err:
        add([*devices, {"stat_consumption": KETTLE}], KETTLE)
    assert err.value.code == "already_tracked"
    with pytest.raises(TakeoverError) as err:
        add(devices, FRIDGE)
    assert err.value.code == "invalid_format"
    with pytest.raises(TakeoverError) as err:
        add(devices, KETTLE, "sensor.unknown_energy")
    assert err.value.code == "not_found"
    with pytest.raises(TakeoverError) as err:
        add([*devices, {"stat_consumption": HEATER}], KETTLE, HEATER)  # never inside one of ours
    assert err.value.code == "not_found"


async def test_add_and_remove(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    client = await hass_ws_client(hass)
    by_key = {
        a["key"]: a for a in (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]
    }
    # the kettle (a signature) is tracked by nothing: it can be added
    assert by_key["signature:short-2000w"]["addable"] is True
    assert by_key["signature:short-2000w"]["added"] is False
    # the heater is probably the boiler's estimate: take over, never add (double counting)
    assert by_key["load:switch.water_heater"]["addable"] is False

    # administrators only
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    for msg in (
        {"type": "energy_mapper/add_to_dashboard", "appliance": "signature:short-2000w"},
        {"type": "energy_mapper/remove_from_dashboard", "appliance": "signature:short-2000w"},
    ):
        assert (await _call(reader, **msg))["error"]["code"] == "unauthorized"
    assert manager.data["device_consumption"] == prefs_devices()

    answer = await _call(
        client,
        type="energy_mapper/add_to_dashboard",
        appliance="signature:short-2000w",
        included_in_stat=FRIDGE,
    )
    assert answer["success"], answer
    assert manager.data["energy_sources"] == [SOLAR]
    assert manager.data["device_consumption"] == [
        *prefs_devices(),
        {"stat_consumption": KETTLE, "included_in_stat": FRIDGE},
    ]
    kettle = {
        a["key"]: a for a in (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]
    }["signature:short-2000w"]
    assert kettle["in_dashboard"] is True
    assert kettle["added"] is True
    assert kettle["addable"] is False
    assert kettle["taken_over"] is None

    # never twice
    answer = await _call(client, type="energy_mapper/add_to_dashboard", appliance="signature:short-2000w")
    assert answer["error"]["code"] == "already_tracked"
    answer = await _call(client, type="energy_mapper/add_to_dashboard", appliance="nope")
    assert answer["error"]["code"] == "not_found"
    # Remove is only for an entry the panel added
    answer = await _call(
        client, type="energy_mapper/remove_from_dashboard", appliance="load:switch.water_heater"
    )
    assert answer["error"]["code"] == "not_found"

    answer = await _call(
        client, type="energy_mapper/remove_from_dashboard", appliance="signature:short-2000w"
    )
    assert answer["success"], answer
    assert manager.data["device_consumption"] == prefs_devices()
    assert entry.runtime_data.coordinator.added == {}


async def test_add_refused_without_statistic(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    await reconfigure(
        hass, entry, "signature:medium-2000w", "link_sensor", {"entity_id": "sensor.plug_power"}
    )
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/add_to_dashboard", appliance="signature:medium-2000w")
    assert answer["error"]["code"] == "no_statistic"
    assert manager.data["device_consumption"] == prefs_devices()


async def test_deleted_added_appliance_offers_a_removal(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    manager = await _prepare(hass, aioclient_mock, entry)
    assert await async_setup_component(hass, "repairs", {})
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/add_to_dashboard", appliance="signature:short-2000w")
    assert answer["success"], answer
    issue_id = ISSUE_ADDED_PREFIX + "signature:short-2000w"

    # the add-on forgets its name too (else the signature is adopted again)
    reg = full_registry()
    reg["signatures"][0].pop("label", None)
    mock_addon(aioclient_mock, two_days(), reg)
    hass.config_entries.async_remove_subentry(entry, subentries(entry)["signature:short-2000w"].subentry_id)
    await settle(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.is_fixable
    name = issue.translation_placeholders["name"]
    # nothing changed without a confirmation
    assert {"stat_consumption": KETTLE} in manager.data["device_consumption"]
    # stored: back after a restart
    ir.async_delete_issue(hass, DOMAIN, issue_id)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is not None

    http = await hass_client()
    resp = await http.post("/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id})
    assert resp.status == 200
    flow = await resp.json()
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == {"name": name}
    resp = await http.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    assert (await resp.json())["type"] == "create_entry"
    assert manager.data["device_consumption"] == prefs_devices()
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert entry.runtime_data.coordinator.added == {}


TEMPLATE = "sensor.dishwasher_template_energy"  # a fixed power while a relay is on


async def test_mark_a_template_as_an_estimate(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """A template of the Energy dashboard is a measurement until the user
    marks it as an estimate (#164); then an appliance may replace it. The
    mark is per device, reversible, kept in the store, and refused for a
    real meter or a device that is not in the dashboard."""
    manager = await _prepare(hass, aioclient_mock, entry)
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "sensor", "template", "dishwasher", suggested_object_id="dishwasher_template_energy"
    )
    hass.states.async_set(TEMPLATE, "7.0", {"friendly_name": "Dishwasher"})
    devices = [*prefs_devices(), {"stat_consumption": TEMPLATE}]
    await manager.async_update({"device_consumption": devices})
    coordinator = entry.runtime_data.coordinator
    client = await hass_ws_client(hass)

    async def flags() -> dict[str, dict[str, bool]]:
        result = (await _call(client, type="energy_mapper/tracking"))["result"]
        return {
            d["stat_consumption"]: {k: d[k] for k in ("estimate", "computed", "marked")}
            for d in result["devices"]
        }

    assert (await flags())[TEMPLATE] == {"estimate": False, "computed": True, "marked": False}
    assert (await flags())[FRIDGE] == MEASURED
    kettle = "signature:short-2000w"
    answer = await _call(client, type="energy_mapper/take_over", appliance=kettle, stat_consumption=TEMPLATE)
    assert answer["error"]["code"] == BLOCKED_MEASURED

    # never a real meter, nor a device that is not in the dashboard, nor ours
    answer = await _call(client, type="energy_mapper/mark_estimate", stat_consumption=FRIDGE, estimate=True)
    assert answer["error"]["code"] == BLOCKED_MEASURED
    answer = await _call(
        client, type="energy_mapper/mark_estimate", stat_consumption="sensor.nope_energy", estimate=True
    )
    assert answer["error"]["code"] == "not_found"
    answer = await _call(client, type="energy_mapper/mark_estimate", stat_consumption=KETTLE, estimate=True)
    assert answer["error"]["code"] == "invalid_format"
    assert coordinator.estimate_marks == set()

    # marked: an estimate, replaced in place; the Energy dashboard did not change before
    answer = await _call(client, type="energy_mapper/mark_estimate", stat_consumption=TEMPLATE, estimate=True)
    assert answer["success"], answer
    assert answer["result"] == {"stat_consumption": TEMPLATE, "marked": True}
    assert manager.data["device_consumption"] == devices
    assert (await flags())[TEMPLATE] == {"estimate": True, "computed": True, "marked": True}
    stored = await coordinator._store.async_load()
    assert stored["estimate_marks"] == [TEMPLATE]
    answer = await _call(client, type="energy_mapper/take_over", appliance=kettle, stat_consumption=TEMPLATE)
    assert answer["success"], answer
    assert manager.data["device_consumption"][-1] == {"stat_consumption": KETTLE}
    answer = await _call(client, type="energy_mapper/undo_take_over", appliance=kettle)
    assert answer["success"], answer
    assert manager.data["device_consumption"] == devices

    # reversible: a measurement again
    answer = await _call(
        client, type="energy_mapper/mark_estimate", stat_consumption=TEMPLATE, estimate=False
    )
    assert answer["success"], answer
    assert (await flags())[TEMPLATE] == {"estimate": False, "computed": True, "marked": False}
    assert (await coordinator._store.async_load())["estimate_marks"] == []
    answer = await _call(client, type="energy_mapper/take_over", appliance=kettle, stat_consumption=TEMPLATE)
    assert answer["error"]["code"] == BLOCKED_MEASURED

    # a mark on a sensor that is no longer computed is ignored
    coordinator.estimate_marks.add(FRIDGE)
    assert (await flags())[FRIDGE] == {"estimate": False, "computed": False, "marked": True}


def _appliance_pushes(mock: AiohttpClientMocker) -> list[dict[str, Any]]:
    return [c[2] for c in mock.mock_calls if c[0] == "PUT" and str(c[1]).endswith("/api/appliances")]


async def test_marks_are_pushed_to_the_addon(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """The estimate marks go to the add-on with the appliances (#175), so it
    stops subtracting a marked template as a sub-meter: only the marks of
    computed devices of the dashboard, only to an add-on that knows them
    (0.48.0+), never in place of the appliances."""
    manager = await _prepare(hass, aioclient_mock, entry)
    er.async_get(hass).async_get_or_create(
        "sensor", "template", "dishwasher", suggested_object_id="dishwasher_template_energy"
    )
    hass.states.async_set(TEMPLATE, "7.0", {"friendly_name": "Dishwasher"})
    await manager.async_update({"device_consumption": [*prefs_devices(), {"stat_consumption": TEMPLATE}]})
    coordinator = entry.runtime_data.coordinator
    coordinator.data = {**coordinator.data, "version": "0.48.0"}
    client = await hass_ws_client(hass)
    appliances = _appliance_pushes(aioclient_mock)[-1]["appliances"]

    async def mark(stat: str, estimate: bool) -> None:
        answer = await _call(
            client, type="energy_mapper/mark_estimate", stat_consumption=stat, estimate=estimate
        )
        assert answer["success"], answer

    await mark(TEMPLATE, True)
    assert _appliance_pushes(aioclient_mock)[-1] == {"appliances": appliances, "estimate_marks": [TEMPLATE]}
    count = len(_appliance_pushes(aioclient_mock))
    await coordinator.async_push()  # unchanged: not sent again
    assert len(_appliance_pushes(aioclient_mock)) == count
    # unmarked: none (the key is left out)
    await mark(TEMPLATE, False)
    assert _appliance_pushes(aioclient_mock)[-1] == {"appliances": appliances}
    count += 1
    # a mark the integration does not honour (no longer computed) is not sent
    coordinator.estimate_marks.add(FRIDGE)
    await coordinator.async_push()
    assert len(_appliance_pushes(aioclient_mock)) == count
    coordinator.estimate_marks.clear()

    # an older add-on: no marks (it would refuse the key)
    coordinator.data = {**coordinator.data, "version": "0.47.0"}
    await mark(TEMPLATE, True)
    assert len(_appliance_pushes(aioclient_mock)) == count
    assert coordinator.estimate_marks == {TEMPLATE}

    # its version unknown, and it refuses them: the appliances all the same
    coordinator.data = {**coordinator.data, "version": None}
    put = next(
        m for m in aioclient_mock._mocks if m.method == "put" and str(m._url).endswith("/api/appliances")
    )

    async def refuse_marks(method, url, data):
        if "estimate_marks" in data:
            return AiohttpClientMockResponse(
                method,
                url,
                status=400,
                json={"error": "invalid_appliances", "message": "expected appliances"},
            )
        return AiohttpClientMockResponse(method, url, json={"appliances": []})

    put.side_effect = refuse_marks
    await coordinator.async_push()
    assert _appliance_pushes(aioclient_mock)[count:] == [
        {"appliances": appliances, "estimate_marks": [TEMPLATE]},
        {"appliances": appliances},
    ]
    assert coordinator.declared


async def test_yaml_template_without_unique_id_is_computed(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """A YAML template without ``unique_id`` is not in the entity registry:
    the integration that loaded it says it is a template (#164)."""
    manager = await _prepare(hass, aioclient_mock, entry)
    assert await async_setup_component(
        hass,
        "template",
        {
            "template": [
                {
                    "sensor": [
                        {
                            "name": "Pump estimate",
                            "state": "{{ 1.5 }}",
                            "unit_of_measurement": "kWh",
                            "device_class": "energy",
                            "state_class": "total_increasing",
                        }
                    ]
                }
            ]
        },
    )
    await hass.async_block_till_done()
    yaml = "sensor.pump_estimate"
    assert hass.states.get(yaml) is not None
    assert er.async_get(hass).async_get(yaml) is None
    await manager.async_update({"device_consumption": [*prefs_devices(), {"stat_consumption": yaml}]})
    client = await hass_ws_client(hass)
    result = (await _call(client, type="energy_mapper/tracking"))["result"]
    device = next(d for d in result["devices"] if d["stat_consumption"] == yaml)
    assert (device["computed"], device["estimate"]) == (True, False)
    # the fridge's state has no integration known: never computed
    assert next(d for d in result["devices"] if d["stat_consumption"] == FRIDGE)["computed"] is False
    answer = await _call(client, type="energy_mapper/mark_estimate", stat_consumption=yaml, estimate=True)
    assert answer["success"], answer
