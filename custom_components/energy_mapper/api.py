"""Client of the internal HTTP API of the Energy Mapper add-on."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from .const import LIVE_WAIT, TIMEOUT, TIMEOUT_ANALYZE, TIMEOUT_LIVE


class EnergyMapperError(Exception):
    """Base error of the add-on client."""


class EnergyMapperConnectionError(EnergyMapperError):
    """The add-on cannot be reached (stopped, wrong address, timeout)."""


class EnergyMapperApiError(EnergyMapperError):
    """The add-on answered with an error.

    ``code`` is the add-on's error code (``invalid_day``, ``not_found``,
    ``no_grid``, ``no_data``, ``partial_day``, ``ha_error``, ``internal``,
    ``invalid_settings``...), or ``http_<status>`` / ``invalid_response``.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.status = status
        self.code = code
        self.message = message or code


class EnergyMapperClient:
    """Thin asynchronous wrapper of the add-on API (see the add-on DOCS.md)."""

    def __init__(self, session: aiohttp.ClientSession, url: str) -> None:
        self._session = session
        self.url = url.rstrip("/")

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        timeout: float = TIMEOUT,
    ) -> Any:
        try:
            async with self._session.request(
                method,
                f"{self.url}{path}",
                params=params,
                json=json,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
                if resp.status >= 400:
                    if isinstance(body, dict) and isinstance(body.get("error"), str):
                        raise EnergyMapperApiError(resp.status, body["error"], str(body.get("message") or ""))
                    raise EnergyMapperApiError(
                        resp.status, f"http_{resp.status}", getattr(resp, "reason", None) or ""
                    )
                if not isinstance(body, dict):
                    raise EnergyMapperApiError(
                        resp.status, "invalid_response", "the add-on did not answer JSON"
                    )
                return body
        except TimeoutError as err:
            raise EnergyMapperConnectionError(f"no answer from {self.url} within {timeout:g} s") from err
        except asyncio.CancelledError:
            raise
        except aiohttp.ClientError as err:
            raise EnergyMapperConnectionError(f"cannot reach {self.url}: {err}") from err

    async def health(self) -> dict[str, Any]:
        """``{"status": "ok", "version", "last_run", "days", "signatures", "storage_bytes"}``."""
        body = await self._request("GET", "/api/health")
        if body.get("status") != "ok" or "version" not in body:
            raise EnergyMapperApiError(200, "invalid_response", "not an Energy Mapper add-on")
        return body

    async def days(self) -> dict[str, Any]:
        return await self._request("GET", "/api/days")

    async def report(self, day: str) -> dict[str, Any]:
        return await self._request("GET", f"/api/report/{day}")

    async def hourly(self, day: str) -> dict[str, Any]:
        """Hourly kWh per appliance of a day with a curve (add-on 0.4.0+)."""
        return await self._request("GET", f"/api/hourly/{day}")

    async def analyze(self, day: str) -> dict[str, Any]:
        return await self._request("POST", "/api/analyze", params={"day": day}, timeout=TIMEOUT_ANALYZE)

    async def signatures(self) -> dict[str, Any]:
        return await self._request("GET", "/api/signatures")

    async def get_settings(self) -> dict[str, Any]:
        return await self._request("GET", "/api/settings")

    async def put_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        return await self._request("PUT", "/api/settings", json=settings)

    async def get_appliances(self) -> dict[str, Any]:
        """``{"appliances": [...]}``: the appliances the add-on holds (0.5.0+)."""
        return await self._request("GET", "/api/appliances")

    async def put_appliances(
        self, appliances: list[dict[str, Any]], estimate_marks: list[str] | None = None
    ) -> dict[str, Any]:
        """Replace the appliances the add-on holds; with the devices of the
        Energy dashboard the user marked as estimates (#175, add-on
        0.48.0+), sent only when there are some (an older add-on refuses
        the key; absent means none)."""
        body: dict[str, Any] = {"appliances": appliances}
        if estimate_marks:
            body["estimate_marks"] = estimate_marks
        return await self._request("PUT", "/api/appliances", json=body)

    async def expect_signature(self, kind: str, band: str, power_w: float, label: str) -> dict[str, Any]:
        """The signature of an appliance declared before it is seen:
        ``{"signature", "created"}``; error ``conflict`` (409) when another
        appliance has that power."""
        return await self._request(
            "POST",
            "/api/signatures",
            json={"kind": kind, "band": band, "power_w": power_w, "label": label},
        )

    async def review(self) -> dict[str, Any]:
        """``{"criteria", "now", "counts", "signatures"}``: the signatures to
        review, waiting and ignored (add-on 0.6.0+)."""
        return await self._request("GET", "/api/review")

    async def review_decision(self, sid: str, action: str, appliance: str | None = None) -> dict[str, Any]:
        """Record a review decision (``validate``, ``wait``, ``ignore``,
        ``restore``): ``{"signature"}``; error ``not_found`` (404)."""
        body: dict[str, Any] = {"id": sid, "action": action}
        if appliance:
            body["appliance"] = appliance
        return await self._request("POST", "/api/review", json=body)

    async def teaching(self) -> dict[str, Any]:
        """``{"teachers": [...]}``: the learning status of the appliances
        taught by a measured device (add-on 0.11.0+)."""
        return await self._request("GET", "/api/teaching")

    async def self_test(self) -> dict[str, Any]:
        """The nightly self-test (add-on 0.11.0+): ``{"enabled",
        "devices_per_night", "window_days", "min_uses", "last_day",
        "devices": [...]}``."""
        return await self._request("GET", "/api/self_test")

    async def apply_teaching(self, key: str) -> dict[str, Any]:
        """The signature learned for an appliance, created when needed:
        ``{"signature", "created", "learned"}``; errors ``not_found`` (404),
        ``not_learned`` / ``not_recognisable`` / ``not_validated`` / ``shared`` (422, #207),
        ``conflict`` (409)."""
        return await self._request("POST", "/api/teaching", json={"appliance": key})

    async def live(self, since: int | None = None, wait: float = LIVE_WAIT) -> dict[str, Any]:
        """The live view's long-poll (add-on 0.12.0+, #17): a snapshot without
        ``since``, else what changed after it, within ``wait`` seconds:
        ``{"seq", "available", ...}``. An older add-on answers ``not_found``
        (404)."""
        params = {"wait": f"{wait:g}"}
        if since is not None:
            params["since"] = str(since)
        return await self._request("GET", "/api/live", params=params, timeout=wait + TIMEOUT_LIVE - LIVE_WAIT)

    async def live_event(self, event_id: int, session: int | None = None) -> dict[str, Any]:
        """One event of the running live session, to label it (add-on
        0.12.0+): ``{"session", "event"}``; errors ``not_found`` (404, gone
        from the session) and ``session_ended`` (409)."""
        params = {"id": str(event_id)}
        if session is not None:
            params["session"] = str(session)
        return await self._request("GET", "/api/live/event", params=params)

    async def live_guided(self, payload: dict[str, Any]) -> dict[str, Any]:
        """The guided mode of the live view tells what the user did (add-on
        0.31.0+, #129): which event is the appliance, "it is off", a stop
        given by hand. ``{"session", "guided"}``."""
        return await self._request("POST", "/api/live/guided", json=payload)

    async def examples(self) -> dict[str, Any]:
        """``{"last_day", "appliances": [...]}``: the labelled examples found
        again in the analysed days (add-on 0.12.0+)."""
        return await self._request("GET", "/api/examples")

    async def live_stats(self) -> dict[str, Any]:
        """The live view's state and timings (add-on 0.12.0+)."""
        return await self._request("GET", "/api/live/stats")
