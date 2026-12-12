"""An appliance a real measurement duplicates (#141): its signature was
found while a plug was missing, and the plug measures it again (the add-on's
``measured_by``). Its card is told so, it is never offered to the Energy
dashboard, and it is merged with the plug or deleted. An appliance of which
only one signature is measured (#195) is offered to send that signature back
to review instead, and stays offered to the Energy dashboard."""

from __future__ import annotations

from typing import Any

from homeassistant.components.energy.data import async_get_manager
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.energy_mapper.appliances import (
    KIND_LOAD,
    KIND_SIGNATURE,
    KIND_SUBMETER,
    Appliance,
    Source,
)
from custom_components.energy_mapper.const import DOMAIN, PANEL_APPLIANCES_PATH
from custom_components.energy_mapper.coordinator import ISSUE_DUPLICATE_PREFIX
from custom_components.energy_mapper.duplicates import duplicates
from custom_components.energy_mapper.takeover import BLOCKED_DUPLICATE, BLOCKED_MEASURED

from .conftest import URL
from .test_appliances import pushed, reconfigure, subentries, two_days
from .test_review import decisions
from .test_statistics import KETTLE, device, mock_addon, our_ids, refresh, rows, settle, setup

KEY = "signature:short-2000w"
HEATER_KEY = "load:switch.water_heater"
PLUG = "sensor.kettle_plug_power"
PLUG_KEY = f"submeter:{PLUG}"
BY = {
    "entity_id": PLUG,
    "name": "Kettle plug",
    "state": "measured",
    "since": "2027-03-05",
    "found_days": 4,
    "measured_days": 3,
    "power_w": 1980,
    "energy_ratio": 1.02,
}
RECORD = {
    "signature_id": "short-2000w",
    "entity_id": PLUG,
    "name": "Kettle plug",
    "state": "measured",
    "since": "2027-03-05",
    "target": None,
    "partial": False,
}
PARTIAL = RECORD | {"partial": True}
# a second signature of the kettle that no sensor measures (#195)
OTHER = {"id": "medium-1400w", "kind": "steady", "band": "medium", "power_w": 1400}


def reg(measured: bool = True, named: bool = True, other: bool = False) -> dict[str, Any]:
    kettle: dict[str, Any] = {"id": "short-2000w", "kind": "steady", "band": "short", "power_w": 2000}
    kettle.update({"label": "Kettle", "appliance": KEY} if named else {"label": "Kettle"})
    if measured:
        kettle["measured_by"] = dict(BY)
    signatures = [kettle]
    if other:
        signatures.append(dict(OTHER, label="Kettle", appliance=KEY))
    return {
        "version": 1,
        "updated_at": 1.0,
        "signatures": signatures,
        "switched_loads": [{"entity_id": "switch.water_heater", "name": "Water heater", "power_w": 1850}],
        "peak": None,
    }


def addon(mock: AiohttpClientMocker, registry: dict[str, Any] | None = None) -> None:
    mock_addon(mock, two_days(), registry or reg())
    mock.post(f"{URL}/api/review", json={"signature": {"id": "short-2000w", "review_state": "ignored"}})
    mock.get(f"{URL}/api/examples", json={"last_day": "2027-03-09", "appliances": []})


async def start(hass: HomeAssistant, mock: AiohttpClientMocker, entry: MockConfigEntry) -> None:
    """A heater (relay) and a kettle named from a signature that a plug measures."""
    addon(mock, reg(named=False))  # found by the add-on, not declared yet
    await setup(hass, entry)
    assert set(subentries(entry)) == {HEATER_KEY, KEY}
    addon(mock)


def _issues(hass: HomeAssistant) -> dict[str, ir.IssueEntry]:
    """The Repairs issues of the duplicates (#162), by issue id."""
    return {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue_id.startswith(ISSUE_DUPLICATE_PREFIX)
    }


async def _call(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def _appliances(client) -> dict[str, dict[str, Any]]:
    answer = await _call(client, type="energy_mapper/appliances")
    return {a["key"]: a for a in answer["result"]["appliances"]}


async def _tracking(client) -> dict[str, dict[str, Any]]:
    answer = await _call(client, type="energy_mapper/tracking")
    return {a["key"]: a for a in answer["result"]["appliances"]}


def test_duplicates_from_the_registry() -> None:
    kettle = Appliance(KEY, "Kettle", "s1", (Source(KIND_SIGNATURE, "short-2000w"),))
    heater = Appliance(HEATER_KEY, "Heater", "s2", (Source(KIND_LOAD, "switch.water_heater"),))
    assert duplicates([kettle, heater], reg()) == {KEY: RECORD}
    assert duplicates([kettle, heater], reg(measured=False)) == {}
    # an add-on before 0.40.0, or a broken mark
    broken = reg()
    broken["signatures"][0]["measured_by"] = {"name": "x"}
    assert duplicates([kettle], broken) == {}
    # another appliance has the plug: Merge joins it
    plug = Appliance(PLUG_KEY, "Kettle plug", "s3", (Source(KIND_SUBMETER, PLUG),))
    assert duplicates([kettle, plug], reg())[KEY]["target"] == PLUG_KEY
    assert PLUG_KEY not in duplicates([kettle, plug], reg())
    # merged with its plug: not a duplicate
    merged = Appliance(KEY, "Kettle", "s1", (*kettle.sources, Source(KIND_SUBMETER, PLUG)))
    assert duplicates([merged], reg()) == {}
    # the plug stopped reporting: still the same appliance
    gone = reg()
    gone["signatures"][0]["measured_by"].update(state="unavailable", since="2027-03-08")
    assert duplicates([kettle], gone)[KEY] == RECORD | {"state": "unavailable", "since": "2027-03-08"}


def test_partial_duplicates_from_the_registry() -> None:
    """Only one of its sources measured (#195): ``partial``; every source
    measured: a duplicate as before."""
    measured = Source(KIND_SIGNATURE, "short-2000w")
    other = Source(KIND_SIGNATURE, OTHER["id"])
    two = Appliance(KEY, "Kettle", "s1", (measured, other))
    assert duplicates([two], reg(other=True)) == {KEY: PARTIAL}
    relay = Appliance(KEY, "Kettle", "s1", (measured, Source(KIND_LOAD, "switch.kettle")))
    assert duplicates([relay], reg()) == {KEY: PARTIAL}
    # the second signature measured too (by another plug): all its sources
    both = reg(other=True)
    both["signatures"][1]["measured_by"] = dict(BY, entity_id="sensor.other_plug_power", name="Other plug")
    assert duplicates([two], both) == {KEY: RECORD}
    # the other order: the first measured signature is named
    swapped = Appliance(KEY, "Kettle", "s1", (other, measured))
    assert duplicates([swapped], reg(other=True))[KEY]["signature_id"] == "short-2000w"


async def test_duplicate_is_told_and_kept_out_of_the_energy_dashboard(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.duplicates == {KEY: RECORD}
    # a Repairs issue names the appliance and the plug, and links to the Appliances tab (#162)
    issue = _issues(hass)[ISSUE_DUPLICATE_PREFIX + KEY]
    assert set(_issues(hass)) == {ISSUE_DUPLICATE_PREFIX + KEY}
    assert issue.translation_key == "measured_duplicate"
    placeholders = {"name": "Kettle", "sensor": "Kettle plug", "url": PANEL_APPLIANCES_PATH}
    assert issue.translation_placeholders == placeholders
    assert issue.learn_more_url == PANEL_APPLIANCES_PATH
    assert issue.is_fixable is False and issue.severity == ir.IssueSeverity.WARNING
    client = await hass_ws_client(hass)
    listed = await _appliances(client)
    assert listed[KEY]["measured_by"] == RECORD
    assert listed[HEATER_KEY]["measured_by"] is None
    # every user sees it
    reader = await hass_ws_client(hass, hass_read_only_access_token)
    assert (await _appliances(reader))[KEY]["measured_by"] == RECORD

    manager = await async_get_manager(hass)
    await manager.async_update({"device_consumption": []})
    tracked = await _tracking(client)
    assert tracked[KEY]["blocked"] == BLOCKED_DUPLICATE
    assert tracked[KEY]["addable"] is False and tracked[KEY]["suggested"] == []
    assert tracked[HEATER_KEY]["blocked"] is None and tracked[HEATER_KEY]["addable"] is True
    answer = await _call(client, type="energy_mapper/add_to_dashboard", appliance=KEY)
    assert answer["error"]["code"] == BLOCKED_DUPLICATE
    assert "Kettle plug" in answer["error"]["message"]
    assert manager.data["device_consumption"] == []

    # the commands are for administrators, and for duplicates only
    for command in ("merge_measured", "delete_duplicate"):
        answer = await _call(reader, type=f"energy_mapper/{command}", appliance=KEY)
        assert answer["error"]["code"] == "unauthorized"
        for key in (HEATER_KEY, "nope"):
            answer = await _call(client, type=f"energy_mapper/{command}", appliance=key)
            assert answer["error"]["code"] == "not_found", (command, key)
    assert set(subentries(entry)) == {HEATER_KEY, KEY}
    assert decisions(aioclient_mock) == []

    # kept across a restart, before the first synchronisation
    await coordinator._async_save()
    coordinator.duplicates = {}
    ir.async_delete_issue(hass, DOMAIN, ISSUE_DUPLICATE_PREFIX + KEY)  # not persistent
    await coordinator.async_load()
    assert coordinator.duplicates == {KEY: RECORD}
    assert set(_issues(hass)) == {ISSUE_DUPLICATE_PREFIX + KEY}

    # the add-on no longer says so (the signature is found again with the plug): gone
    addon(aioclient_mock, reg(measured=False))
    await refresh(hass, entry)
    assert coordinator.duplicates == {}
    assert _issues(hass) == {}
    assert (await _tracking(client))[KEY]["blocked"] is None


async def test_merge_makes_the_plug_a_source(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    history = await rows(hass, KETTLE)
    assert history
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/merge_measured", appliance=KEY)
    assert answer["success"], answer
    assert answer["result"] == {"key": KEY, "name": "Kettle", "entity_id": PLUG, "merged_into": None}
    await settle(hass)

    # the same appliance, with the plug: its name, key, statistic and history
    sources = subentries(entry)[KEY].data["sources"]
    assert [s["type"] for s in sources] == ["signature", "submeter"]
    assert sources[1] == {"type": "submeter", "entity_id": PLUG}
    assert await rows(hass, KETTLE) == history
    declared = {a["key"]: a for a in pushed(aioclient_mock)[-1]}
    assert {"type": "submeter", "entity_id": PLUG} in declared[KEY]["sources"]
    assert decisions(aioclient_mock) == []
    # no longer a duplicate, whatever the add-on still says until its next night
    coordinator = entry.runtime_data.coordinator
    assert coordinator.duplicates == {}
    assert _issues(hass) == {}
    await refresh(hass, entry)
    assert coordinator.duplicates == {}
    assert _issues(hass) == {}
    assert (await _appliances(client))[KEY]["measured_by"] is None
    # measured by a sensor of its own: nothing for the Energy dashboard (#140)
    assert (await _tracking(client))[KEY]["blocked"] == BLOCKED_MEASURED
    answer = await _call(client, type="energy_mapper/merge_measured", appliance=KEY)
    assert answer["error"]["code"] == "not_found"


async def test_merge_joins_the_appliance_that_has_the_plug(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    plug = coordinator.async_add_appliance("Kettle plug", [Source(KIND_SUBMETER, PLUG)])
    await settle(hass)
    assert plug.key == PLUG_KEY
    assert coordinator.duplicates[KEY]["target"] == PLUG_KEY
    assert PLUG_KEY not in coordinator.duplicates
    history = await rows(hass, KETTLE)
    assert plug.statistic_id not in await our_ids(hass)  # a sensor only: no statistic of its own

    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/merge_measured", appliance=KEY)
    assert answer["success"], answer
    assert answer["result"] == {
        "key": PLUG_KEY,
        "name": "Kettle plug",
        "entity_id": PLUG,
        "merged_into": PLUG_KEY,
    }
    await settle(hass)

    # one appliance: the plug's, with the signature for the days without it
    assert set(subentries(entry)) == {HEATER_KEY, PLUG_KEY}
    sources = subentries(entry)[PLUG_KEY].data["sources"]
    assert [s["type"] for s in sources] == ["submeter", "signature"]
    assert device(hass, entry, KEY) is None
    # the history the signature counted is the plug appliance's now
    assert [(t, v) for t, v, _ in await rows(hass, plug.statistic_id)] == [(t, v) for t, v, _ in history]
    assert KETTLE not in await our_ids(hass)
    assert coordinator.duplicates == {}
    assert _issues(hass) == {}
    assert (await _tracking(client))[PLUG_KEY]["blocked"] == BLOCKED_MEASURED


async def test_delete_ignores_the_signature_and_removes_the_appliance(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/delete_duplicate", appliance=KEY)
    assert answer["success"], answer
    assert answer["result"] == {"key": KEY, "name": "Kettle", "signature_id": "short-2000w", "removed": True}
    await settle(hass)

    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "ignore"}]
    assert set(subentries(entry)) == {HEATER_KEY}
    assert device(hass, entry, KEY) is None
    assert [a["key"] for a in pushed(aioclient_mock)[-1]] == [HEATER_KEY]
    assert KETTLE not in await our_ids(hass)  # as for any deleted appliance
    coordinator = entry.runtime_data.coordinator
    assert coordinator.duplicates == {}
    assert coordinator.parked == {}
    assert _issues(hass) == {}
    # the ignored signature does not come back as an appliance
    ignored = reg(named=False)
    ignored["signatures"][0].update(label=None, review={"state": "ignored", "at": 1.0})
    addon(aioclient_mock, ignored)
    await refresh(hass, entry)
    assert set(subentries(entry)) == {HEATER_KEY}
    assert coordinator.duplicates == {}


async def test_delete_only_detaches_the_signature_of_a_merged_appliance(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    # the kettle also has a relay
    _, kettle = coordinator._target(KEY)
    both = Appliance(
        kettle.key, kettle.name, kettle.statistic_id, (*kettle.sources, Source(KIND_LOAD, "switch.kettle"))
    )
    hass.config_entries.async_update_subentry(entry, subentries(entry)[KEY], data=both.subentry_data())
    await settle(hass)
    # the relay is not measured by the plug: only the signature is (#195)
    assert coordinator.duplicates == {KEY: PARTIAL}

    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/delete_duplicate", appliance=KEY)
    assert answer["success"], answer
    assert answer["result"]["removed"] is False
    await settle(hass)
    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "ignore"}]
    assert subentries(entry)[KEY].data["sources"] == [{"type": "switched_load", "entity_id": "switch.kettle"}]
    assert coordinator.duplicates == {}


async def test_delete_changes_nothing_when_the_add_on_refuses(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    mock_addon(aioclient_mock, two_days(), reg())
    aioclient_mock.post(f"{URL}/api/review", status=500, json={"error": "internal", "message": "boom"})
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/delete_duplicate", appliance=KEY)
    assert not answer["success"]
    assert set(subentries(entry)) == {HEATER_KEY, KEY}
    assert entry.runtime_data.coordinator.duplicates == {KEY: RECORD}
    assert set(_issues(hass)) == {ISSUE_DUPLICATE_PREFIX + KEY}


async def test_duplicate_issue_follows_the_name_and_the_state(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """The Repairs issue (#162) follows a rename and the plug stopping (the
    appliance is still a duplicate); it goes with the config entry."""
    await start(hass, aioclient_mock, entry)
    result = await reconfigure(hass, entry, KEY, "rename", {"name": "Kettle (kitchen)"})
    assert result["reason"] == "reconfigure_successful"
    await settle(hass)
    gone = reg()
    gone["signatures"][0]["measured_by"].update(state="unavailable", since="2027-03-08")
    addon(aioclient_mock, gone)
    await refresh(hass, entry)
    issue = _issues(hass)[ISSUE_DUPLICATE_PREFIX + KEY]
    assert issue.translation_placeholders["name"] == "Kettle (kitchen)"
    assert issue.translation_placeholders["sensor"] == "Kettle plug"

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {}


async def _partial(hass: HomeAssistant, mock: AiohttpClientMocker, entry: MockConfigEntry) -> None:
    """The kettle has a second signature, which no sensor measures (#195)."""
    await start(hass, mock, entry)
    coordinator = entry.runtime_data.coordinator
    _, kettle = coordinator._target(KEY)
    sources = (*kettle.sources, Source(KIND_SIGNATURE, OTHER["id"]))
    two = Appliance(kettle.key, kettle.name, kettle.statistic_id, sources)
    hass.config_entries.async_update_subentry(entry, subentries(entry)[KEY], data=two.subentry_data())
    await settle(hass)
    addon(mock, reg(other=True))
    await refresh(hass, entry)


async def test_one_measured_signature_is_sent_back_to_review(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """Only one of the kettle's two signatures is measured by the plug
    (#195): the appliance stays offered to the Energy dashboard, Merge is
    refused (it would fold the kettle into the plug's appliance), and the
    Repairs issue names the signature and sends it back to review."""
    assert await async_setup_component(hass, "repairs", {})
    await _partial(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.duplicates == {KEY: PARTIAL}
    client = await hass_ws_client(hass)
    assert (await _appliances(client))[KEY]["measured_by"] == PARTIAL

    # not kept out of the Energy dashboard
    manager = await async_get_manager(hass)
    await manager.async_update({"device_consumption": []})
    tracked = await _tracking(client)
    assert tracked[KEY]["blocked"] is None and tracked[KEY]["addable"] is True
    answer = await _call(client, type="energy_mapper/merge_measured", appliance=KEY)
    assert answer["error"]["code"] == "partly_measured"
    assert [s["id"] for s in subentries(entry)[KEY].data["sources"]] == ["short-2000w", OTHER["id"]]

    # the Repairs issue names the measured signature and offers to detach it
    issue_id = ISSUE_DUPLICATE_PREFIX + KEY
    issue = _issues(hass)[issue_id]
    assert issue.translation_key == "measured_signature"
    placeholders = {
        "name": "Kettle",
        "sensor": "Kettle plug",
        "url": PANEL_APPLIANCES_PATH,
        "signature": "short-2000w (~2000 W)",
    }
    assert issue.translation_placeholders == placeholders
    assert issue.is_fixable is True
    assert issue.data == {
        "entry_id": entry.entry_id,
        "key": KEY,
        "kind": "detach",
        "signature_id": "short-2000w",
    }

    http = await hass_client()
    resp = await http.post("/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id})
    assert resp.status == 200
    flow = await resp.json()
    assert flow["step_id"] == "confirm"
    assert flow["description_placeholders"] == placeholders
    resp = await http.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    assert resp.status == 200
    assert (await resp.json())["type"] == "create_entry"
    await settle(hass)

    # the kettle keeps its name, key and other signature; the measured one is back in review
    assert subentries(entry)[KEY].data["sources"] == [{"type": "signature", "id": OTHER["id"]}]
    assert subentries(entry)[KEY].title == "Kettle"
    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "reopen"}]
    assert coordinator.parked["short-2000w"]["key"] == KEY
    assert coordinator.parked["short-2000w"]["removed"] is False
    assert coordinator.duplicates == {}
    assert _issues(hass) == {}
    assert (await _tracking(client))[KEY]["blocked"] is None


async def test_detach_flow_aborts_when_the_signature_is_gone(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    assert await async_setup_component(hass, "repairs", {})
    await _partial(hass, aioclient_mock, entry)
    issue_id = ISSUE_DUPLICATE_PREFIX + KEY
    http = await hass_client()
    resp = await http.post("/api/repairs/issues/fix", json={"handler": DOMAIN, "issue_id": issue_id})
    flow = await resp.json()
    # the signature left the appliance meanwhile (from its settings)
    coordinator = entry.runtime_data.coordinator
    _, kettle = coordinator._target(KEY)
    rest = Appliance(kettle.key, kettle.name, kettle.statistic_id, (Source(KIND_SIGNATURE, OTHER["id"]),))
    hass.config_entries.async_update_subentry(entry, subentries(entry)[KEY], data=rest.subentry_data())
    await settle(hass)
    resp = await http.post(f"/api/repairs/issues/fix/{flow['flow_id']}", json={})
    answer = await resp.json()
    assert answer["type"] == "abort" and answer["reason"] == "nothing_to_detach"
