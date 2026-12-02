"""The guided mode's requests (#129): websocket ``energy_mapper/live/guided``
relays ``POST /api/live/guided`` (which event is the appliance, "it is off",
a stop given by hand), for administrators, with an add-on recent enough."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from .conftest import HEALTH, URL
from .test_appliances import two_days
from .test_live_label import SESSION, reg
from .test_statistics import mock_addon, setup

GUIDED = f"{URL}/api/live/guided"


def use(**kw: Any) -> dict[str, Any]:
    return {
        "event_id": 7,
        "baseline_w": 300,
        "said_off": None,
        "until": None,
        "stopped": False,
        "how": None,
        "stop": None,
        "settled": False,
        "best": None,
        "level_w": 1300,
        "wait_s": None,
        **kw,
    }


def posted(mock: AiohttpClientMocker) -> list[dict[str, Any]]:
    return [c[2] for c in mock.mock_calls if c[0] == "POST" and str(c[1]) == GUIDED]


async def _call(client, **msg):
    await client.send_json_auto_id({"type": "energy_mapper/live/guided", **msg})
    return await client.receive_json()


async def test_relays_what_the_user_did(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    mock_addon(aioclient_mock, two_days(), reg(), health={**HEALTH, "version": "0.28.0"})
    answer = {"session": SESSION, "guided": use(said_off=1000.0, until=1030.0, wait_s=40.0)}
    aioclient_mock.post(GUIDED, json=answer)
    await setup(hass, entry)
    client = await hass_ws_client(hass)

    got = await _call(client, action="arm", session=SESSION, name="Toaster")
    assert got["success"], got
    assert got["result"] == answer  # the add-on's answer, unchanged
    got = await _call(client, action="off", session=SESSION, event_id=7)
    assert got["result"]["guided"]["wait_s"] == 40.0
    got = await _call(client, action="stop", session=SESSION, event_id=7, t_off=1012)
    assert got["success"]
    got = await _call(client, action="end", session=SESSION, outcome="saved")
    assert got["success"]
    assert posted(aioclient_mock) == [
        {"action": "arm", "session": SESSION, "name": "Toaster"},
        {"action": "off", "session": SESSION, "event_id": 7},
        {"action": "stop", "session": SESSION, "event_id": 7, "t_off": 1012.0},
        {"action": "end", "session": SESSION, "outcome": "saved"},
    ]

    for msg in (
        {"action": "dance", "session": SESSION},
        {"action": "arm"},
        {"action": "stop", "session": SESSION, "event_id": 7, "t_off": "soon"},
        {"action": "arm", "session": SESSION, "name": "x" * 101},
    ):
        got = await _call(client, **msg)
        assert got["error"]["code"] == "invalid_format", (msg, got)

    reader = await hass_ws_client(hass, hass_read_only_access_token)
    got = await _call(reader, action="arm", session=SESSION)
    assert got["error"]["code"] == "unauthorized"
    assert len(posted(aioclient_mock)) == 4


async def test_errors_of_the_addon(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    mock_addon(aioclient_mock, two_days(), reg(), health={**HEALTH, "version": "0.28.0"})
    await setup(hass, entry)
    client = await hass_ws_client(hass)
    for status, body, code in (
        (409, {"error": "session_ended", "message": "the live session has ended"}, "session_ended"),
        (404, {"error": "not_found", "message": "no live switch-on 7"}, "not_found"),
        (422, {"error": "invalid_stop", "message": "the stop must be after the switch-on"}, "invalid_stop"),
        # the path is unknown: an add-on that says a newer version than it is
        (404, {"error": "not_found"}, "addon_too_old"),
    ):
        aioclient_mock.clear_requests()
        aioclient_mock.post(GUIDED, status=status, json=body)
        got = await _call(client, action="on", session=SESSION, event_id=7)
        assert got["error"]["code"] == code, got
    aioclient_mock.clear_requests()
    aioclient_mock.post(GUIDED, exc=TimeoutError())
    got = await _call(client, action="on", session=SESSION, event_id=7)
    assert got["error"]["code"] == "addon_unavailable"


async def test_addon_too_old(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> None:
    mock_addon(aioclient_mock, two_days(), reg(), health={**HEALTH, "version": "0.27.0"})
    aioclient_mock.post(GUIDED, json={"session": SESSION, "guided": None})
    await setup(hass, entry)
    client = await hass_ws_client(hass)
    got = await _call(client, action="arm", session=SESSION, name="Toaster")
    assert got["error"]["code"] == "addon_too_old"
    assert "0.28.0" in got["error"]["message"]
    assert posted(aioclient_mock) == []  # not even asked


async def test_not_loaded(hass: HomeAssistant, hass_ws_client: WebSocketGenerator) -> None:
    client = await hass_ws_client(hass)
    got = await _call(client, action="arm", session=SESSION)
    assert got["error"]["code"] in ("not_loaded", "unknown_command")
