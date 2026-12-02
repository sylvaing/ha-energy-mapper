"""Back to review (#128): a signature named by mistake is un-named and
proposed again, without the "not interested" of a deletion. The appliance
that had nothing else is removed, its energy history, key and examples kept
for the signature's next validation; another one only loses that source."""

from __future__ import annotations

import re
from typing import Any

import aiohttp
from homeassistant.components.energy.data import async_get_manager
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.energy_mapper.appliances import SUBENTRY_TYPE
from custom_components.energy_mapper.const import DOMAIN
from custom_components.energy_mapper.coordinator import ISSUE_ADDED_PREFIX

from .conftest import URL
from .test_appliances import pushed, stat_name, subentries, two_days
from .test_review import decisions
from .test_statistics import (
    D1,
    D2,
    HEATER,
    KETTLE,
    H,
    assert_monotonic,
    device,
    hourly,
    mock_addon,
    our_ids,
    refresh,
    rows,
    settle,
    setup,
)

KEY = "signature:short-2000w"
HEATER_KEY = "load:switch.water_heater"
D3 = D2 + 24 * H
SOURCE = {"type": "signature", "id": "short-2000w", "kind": "steady", "band": "short", "power_w": 2000.0}
EXAMPLE = {"t_on": D1 + 7 * H, "t_off": D1 + 7 * H + 180.0, "power_w": 2000, "source": "live", "created": 1.0}


def reg(named: bool = True, **review: Any) -> dict[str, Any]:
    """The add-on's registry: the kettle's signature named by its appliance
    (``named``), or un-named with its review decision."""
    kettle: dict[str, Any] = {"id": "short-2000w", "kind": "steady", "band": "short", "power_w": 2000}
    kettle.update({"label": "Kettle", "appliance": KEY} if named else {"label": None})
    if review:
        kettle["review"] = review
    return {
        "version": 1,
        "updated_at": 1.0,
        "signatures": [
            kettle,
            {"id": "cyc-1400w", "kind": "cycling", "band": "session", "label": None, "power_w": 1400},
        ],
        "switched_loads": [{"entity_id": "switch.water_heater", "name": "Water heater", "power_w": 1850}],
        "peak": None,
    }


def addon(mock: AiohttpClientMocker, days=None, registry=None) -> None:
    mock_addon(mock, days or two_days(), registry or reg())
    mock.post(f"{URL}/api/review", json={"signature": {"id": "short-2000w", "review_state": "proposed"}})
    mock.get(f"{URL}/api/examples", json={"last_day": "2027-03-09", "appliances": []})


async def start(hass: HomeAssistant, mock: AiohttpClientMocker, entry: MockConfigEntry) -> None:
    """A heater (relay) and a kettle named from a signature, the registry as
    the add-on holds it once the appliances are declared."""
    registry = reg()
    del registry["signatures"][0]["appliance"]  # found by the add-on, not declared yet
    addon(mock, registry=registry)
    await setup(hass, entry)
    assert set(subentries(entry)) == {HEATER_KEY, KEY}
    addon(mock)


async def _call(client, **msg):
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def test_signature_only_appliance(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_add_example(KEY, EXAMPLE)
    history = await rows(hass, KETTLE)
    assert history[7] == (D1 + 7 * H, 0.1, 0.1)
    assert history[24 + 8] == (D2 + 8 * H, 0.2, 0.3)

    reader = await hass_ws_client(hass, hass_read_only_access_token)
    answer = await _call(reader, type="energy_mapper/back_to_review", appliance=KEY)
    assert answer["error"]["code"] == "unauthorized"
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/back_to_review", appliance="nope")
    assert answer["error"]["code"] == "not_found"
    # the heater has no signature
    answer = await _call(client, type="energy_mapper/back_to_review", appliance=HEATER_KEY)
    assert answer["error"]["code"] == "not_found"
    assert decisions(aioclient_mock) == []

    answer = await _call(client, type="energy_mapper/back_to_review", appliance=KEY)
    assert answer["success"], answer
    assert answer["result"] == {"signature_id": "short-2000w", "key": KEY, "name": "Kettle", "removed": True}
    await settle(hass)

    # the appliance is gone, un-named for the add-on, proposed again
    assert set(subentries(entry)) == {HEATER_KEY}
    assert device(hass, entry, KEY) is None
    assert [a["key"] for a in pushed(aioclient_mock)[-1]] == [HEATER_KEY]
    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "reopen"}]
    # its energy history is kept, under a provisional name
    assert await rows(hass, KETTLE) == history
    assert await stat_name(hass, KETTLE) == "~2000 W (short-2000w)"
    record = coordinator.parked["short-2000w"]
    assert record["key"] == KEY and record["name"] == "Kettle" and record["removed"] is True
    assert record["statistic_id"] == KETTLE
    assert record["examples"] == [EXAMPLE]
    assert "reopen" not in record

    # kept across synchronisations and restarts, a new day analysed meanwhile
    days = {**two_days(), "2027-03-10": hourly("2027-03-10", D3, signatures={9: {"short-2000w": 0.4}})}
    addon(aioclient_mock, days, reg(named=False, state="proposed", at=1.0))
    await refresh(hass, entry)
    assert set(subentries(entry)) == {HEATER_KEY}
    assert await rows(hass, KETTLE) == history
    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    coordinator = entry.runtime_data.coordinator
    assert coordinator.parked["short-2000w"]["statistic_id"] == KETTLE
    assert await rows(hass, KETTLE) == history
    assert decisions(aioclient_mock) == []  # told once

    # named again (what the panel's Undo does too): the same appliance is back
    client = await hass_ws_client(hass)
    answer = await _call(client, type="energy_mapper/validate", signature_id="short-2000w", name="Toaster")
    assert answer["success"], answer
    assert answer["result"]["appliance"] == {"key": KEY, "name": "Toaster", "sources": [SOURCE]}
    await settle(hass)
    sub = subentries(entry)[KEY]
    assert sub.title == "Toaster"
    assert sub.data["statistic_id"] == KETTLE
    assert sub.data["examples"] == [EXAMPLE]
    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "validate", "appliance": KEY}]
    assert coordinator.parked == {}
    # the history is the same statistic, with the day analysed meanwhile
    stats = await rows(hass, KETTLE)
    assert stats[:48] == history
    assert stats[48 + 9] == (D3 + 9 * H, 0.4, 0.7)
    assert_monotonic(stats)
    assert await stat_name(hass, KETTLE) == "Toaster"
    assert device(hass, entry, KEY) is not None
    stored = await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_load()
    assert stored["parked"] == {}


async def test_ignored_or_faded_signature_drops_what_was_kept(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    client = await hass_ws_client(hass)
    assert (await _call(client, type="energy_mapper/back_to_review", appliance=KEY))["success"]
    await settle(hass)
    assert KETTLE in await our_ids(hass)

    # not interested after all: as a deletion
    addon(aioclient_mock, registry=reg(named=False, state="ignored", at=2.0))
    assert (await _call(client, type="energy_mapper/ignore", signature_id="short-2000w"))["success"]
    await settle(hass)
    assert coordinator.parked == {}
    assert await our_ids(hass) == {HEATER}

    # the same when the signature fades out of the registry
    addon(aioclient_mock)
    answer = await _call(client, type="energy_mapper/validate", signature_id="short-2000w", name="Kettle")
    assert answer["success"], answer
    await settle(hass)
    assert (await _call(client, type="energy_mapper/back_to_review", appliance=KEY))["success"]
    await settle(hass)
    assert KETTLE in await our_ids(hass)
    faded = reg(named=False)
    faded["signatures"] = faded["signatures"][1:]
    addon(aioclient_mock, registry=faded)
    await refresh(hass, entry)
    assert coordinator.parked == {}
    assert await our_ids(hass) == {HEATER}


async def test_appliance_with_other_sources(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """Only the signature is detached: the appliance keeps its name, key and
    statistic, without the signature's energy for the stored days."""
    days = two_days(d1={7: {"cyc-1400w": 0.3}}, d2={8: {"cyc-1400w": 0.2}})
    registry = reg(named=False)
    addon(aioclient_mock, days, registry)
    await setup(hass, entry)
    coordinator = entry.runtime_data.coordinator
    client = await hass_ws_client(hass)
    answer = await _call(
        client, type="energy_mapper/merge_signature", signature_id="cyc-1400w", appliance=HEATER_KEY
    )
    assert answer["success"], answer
    await settle(hass)
    mine = {**EXAMPLE, "signature_id": "cyc-1400w"}
    other = {**EXAMPLE, "t_on": D2 + 3 * H, "t_off": D2 + 4 * H}
    await coordinator.async_add_example(HEATER_KEY, mine)
    await coordinator.async_add_example(HEATER_KEY, other)
    assert (await rows(hass, HEATER))[7] == (D1 + 7 * H, 0.3, 1.3)
    aioclient_mock.mock_calls.clear()

    # several signatures or none: the id is needed when it is not the only one
    answer = await _call(
        client, type="energy_mapper/back_to_review", appliance=HEATER_KEY, signature_id="short-2000w"
    )
    assert answer["error"]["code"] == "not_found"
    answer = await _call(client, type="energy_mapper/back_to_review", appliance=HEATER_KEY)
    assert answer["success"], answer
    assert answer["result"] == {
        "signature_id": "cyc-1400w",
        "key": HEATER_KEY,
        "name": "Water heater",
        "removed": False,
    }
    await settle(hass)
    sub = subentries(entry)[HEATER_KEY]
    assert sub.data["sources"] == [{"type": "switched_load", "entity_id": "switch.water_heater"}]
    # the example made for that signature leaves with it, the other stays
    assert sub.data["examples"] == [other]
    record = coordinator.parked["cyc-1400w"]
    assert record["removed"] is False and "statistic_id" not in record
    assert record["examples"] == [mine]
    assert decisions(aioclient_mock) == [{"id": "cyc-1400w", "action": "reopen"}]
    assert pushed(aioclient_mock)[-1][0]["sources"] == sub.data["sources"]
    # its statistic no longer counts the signature
    stats = await rows(hass, HEATER)
    assert stats[3] == (D1 + 3 * H, 1.0, 1.0)
    assert stats[7] == (D1 + 7 * H, 0.0, 1.0)
    assert stats[24 + 8] == (D2 + 8 * H, 0.0, 3.0)
    assert_monotonic(stats)
    assert device(hass, entry, HEATER_KEY) is not None

    # undone: merged again, its example with it
    answer = await _call(
        client, type="energy_mapper/merge_signature", signature_id="cyc-1400w", appliance=HEATER_KEY
    )
    assert answer["success"], answer
    await settle(hass)
    sub = subentries(entry)[HEATER_KEY]
    assert [s["type"] for s in sub.data["sources"]] == ["switched_load", "signature"]
    assert sorted(sub.data["examples"], key=lambda e: e["t_on"]) == [mine, other]
    assert coordinator.parked == {}
    assert (await rows(hass, HEATER))[7] == (D1 + 7 * H, 0.3, 1.3)


async def test_history_follows_a_merge_into_another_appliance(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """Back in the review, the signature turns out to be a part of an
    existing appliance: the history kept for it is added to that one's."""
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    client = await hass_ws_client(hass)
    assert (await _call(client, type="energy_mapper/back_to_review", appliance=KEY))["success"]
    await settle(hass)
    # the add-on only keeps the second day now: the first is history
    days = {"2027-03-09": two_days()["2027-03-09"]}
    addon(aioclient_mock, days, reg(named=False, state="proposed", at=1.0))
    answer = await _call(
        client, type="energy_mapper/merge_signature", signature_id="short-2000w", appliance=HEATER_KEY
    )
    assert answer["success"], answer
    await settle(hass)
    assert coordinator.parked == {}
    assert await our_ids(hass) == {HEATER}
    stats = await rows(hass, HEATER)
    assert stats[7] == (D1 + 7 * H, 0.1, 1.1)
    assert stats[24 + 3] == (D2 + 3 * H, 2.0, 3.1)
    assert stats[24 + 8] == (D2 + 8 * H, 0.2, 3.3)
    assert_monotonic(stats)


async def test_energy_dashboard_entry(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    """An appliance the panel added to the Energy dashboard (#108): the
    Repairs issue of a removed appliance, gone when the appliance is back."""
    await start(hass, aioclient_mock, entry)
    manager = await async_get_manager(hass)
    await manager.async_update({"device_consumption": []})
    client = await hass_ws_client(hass)
    assert (await _call(client, type="energy_mapper/add_to_dashboard", appliance=KEY))["success"]
    issue_id = ISSUE_ADDED_PREFIX + KEY

    assert (await _call(client, type="energy_mapper/back_to_review", appliance=KEY))["success"]
    await settle(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None and issue.is_fixable
    assert issue.translation_placeholders == {"name": "Kettle"}
    # nothing changed without a confirmation
    assert manager.data["device_consumption"] == [{"stat_consumption": KETTLE}]

    addon(aioclient_mock, registry=reg(named=False, state="proposed", at=1.0))
    answer = await _call(client, type="energy_mapper/validate", signature_id="short-2000w", name="Toaster")
    assert answer["success"], answer
    await settle(hass)
    # the same statistic is fed again: nothing to repair
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert subentries(entry)[KEY].data["statistic_id"] == KETTLE
    tracking = (await _call(client, type="energy_mapper/tracking"))["result"]["appliances"]
    assert {a["key"]: a["added"] for a in tracking}[KEY] is True


async def test_older_addon_and_unreachable_addon(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    await start(hass, aioclient_mock, entry)
    coordinator = entry.runtime_data.coordinator
    client = await hass_ws_client(hass)

    # the add-on cannot be told now: done at the next synchronisation
    aioclient_mock.clear_requests()
    for method in ("get", "put", "post"):
        getattr(aioclient_mock, method)(re.compile(".*"), exc=aiohttp.ClientError())
    answer = await _call(client, type="energy_mapper/back_to_review", appliance=KEY)
    assert answer["success"], answer
    await settle(hass)
    assert set(subentries(entry)) == {HEATER_KEY}
    assert coordinator.parked["short-2000w"]["reopen"] is True

    # an add-on before 0.29.0 does not know "reopen": "restore" instead
    addon(aioclient_mock, registry=reg(named=False))

    async def old(method, url, data):
        if data["action"] == "reopen":
            return AiohttpClientMockResponse(
                method, url, status=400, json={"error": "invalid_review", "message": "action: expected ..."}
            )
        return AiohttpClientMockResponse(method, url, json={"signature": {"id": "short-2000w"}})

    aioclient_mock._mocks = [m for m in aioclient_mock._mocks if m.method != "post"]  # noqa: SLF001
    aioclient_mock.post(f"{URL}/api/review", side_effect=old)
    await refresh(hass, entry)
    assert [d["action"] for d in decisions(aioclient_mock)] == ["reopen", "restore"]
    assert "reopen" not in coordinator.parked["short-2000w"]
    assert KETTLE in await our_ids(hass)


async def test_subentry_flow(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry
) -> None:
    await start(hass, aioclient_mock, entry)

    async def menu(key: str):
        return await hass.config_entries.subentries.async_init(
            (entry.entry_id, SUBENTRY_TYPE),
            context={"source": SOURCE_RECONFIGURE, "subentry_id": subentries(entry)[key].subentry_id},
        )

    # offered only to an appliance that has a signature
    result = await menu(HEATER_KEY)
    assert "back_to_review" not in result["menu_options"]
    result = await menu(KEY)
    assert result["menu_options"][-1] == "back_to_review"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "back_to_review"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["description_placeholders"]["name"] == "Kettle"
    assert set(subentries(entry)) == {HEATER_KEY, KEY}  # nothing before the confirmation
    result = await hass.config_entries.subentries.async_configure(result["flow_id"], {})
    await settle(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "back_to_review_removed"
    assert set(subentries(entry)) == {HEATER_KEY}
    assert decisions(aioclient_mock) == [{"id": "short-2000w", "action": "reopen"}]
    assert KETTLE in await our_ids(hass)
