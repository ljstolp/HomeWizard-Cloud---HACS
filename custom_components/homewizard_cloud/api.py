"""Async client for the (unofficial) HomeWizard Cloud API.

Uses the aiohttp session that Home Assistant provides, so the integration has no
extra requirements. Message building and parsing live in ``protocol.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections.abc import Callable, Mapping, Set
from dataclasses import dataclass
from typing import Any

import aiohttp

from .protocol import (
    AUTH_URL,
    LOCATIONS_URL,
    MAIN_WS_URL,
    REALTIME_WS_URL,
    SUPPORTED_DEVICE_TYPES,
    TOKEN_RENEW_MARGIN,
    CloudAccount,
    CloudDevice,
    RealtimeMeasurement,
    apply_patch,
    build_hello,
    build_realtime_subscribe,
    build_subscribe,
    extract_token,
    hello_accepted,
    is_auth_error,
    parse_locations,
    parse_realtime,
    token_ttl,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
HELLO_TIMEOUT = 15
# Extra quiet time before reconnecting a completely silent state socket.
STALE_GRACE = 30
# Realtime stream: reconnect when silent for this long.
REALTIME_STALE_AFTER = 60
BACKOFF_MIN = 10
BACKOFF_MAX = 300
WS_HEARTBEAT = 30

StateCallback = Callable[[dict[str, Any]], None]
RealtimeCallback = Callable[[RealtimeMeasurement], None]
ConnectionCallback = Callable[[bool], None]


@dataclass(frozen=True)
class StateSubscription:
    """A device callback and its quiet time in seconds."""

    on_state: StateCallback
    stale_after: float
    device_type: str


def _state_timeout(devices: Mapping[str, StateSubscription]) -> float:
    """Return the whole-socket quiet limit in seconds."""
    return min(device.stale_after for device in devices.values()) + STALE_GRACE


class HomeWizardCloudError(Exception):
    """Base error."""


class CannotConnect(HomeWizardCloudError):
    """The cloud could not be reached or answered unexpectedly."""


class AuthenticationError(HomeWizardCloudError):
    """The account credentials were rejected."""


class HomeWizardCloudClient:
    """Client for one HomeWizard account."""

    def __init__(
        self, session: aiohttp.ClientSession, email: str, password: str
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._token: str | None = None
        self._token_expires: float = 0.0
        self._auth_lock = asyncio.Lock()
        self._message_id = 0
        self.account: CloudAccount | None = None

    # ------------------------------------------------------------------ auth

    async def async_authenticate(self) -> str:
        """Fetch a new access token."""
        async with self._auth_lock:
            return await self._authenticate()

    async def _authenticate(self) -> str:
        try:
            async with self._session.get(
                AUTH_URL,
                auth=aiohttp.BasicAuth(self._email, self._password),
                headers={"Content-Type": "application/json"},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                if resp.status in (400, 401, 403):
                    raise AuthenticationError(f"Login rejected (HTTP {resp.status})")
                if resp.status != 200:
                    raise CannotConnect(f"Login failed (HTTP {resp.status})")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise CannotConnect(f"Login request failed: {err}") from err

        token = extract_token(data)
        if token is None:
            raise CannotConnect("No access token in login response")
        account = data.get("account")
        if isinstance(account, dict):
            self.account = CloudAccount(
                account_uuid=str(account.get("account_uuid") or ""),
                name=str(account.get("name") or ""),
                username=str(account.get("username") or ""),
            )
        self._token = token
        self._token_expires = time.monotonic() + token_ttl(data)
        return token

    async def async_get_token(self) -> str:
        """Return a valid token, refreshing it shortly before it expires."""
        async with self._auth_lock:
            if (
                self._token
                and time.monotonic() < self._token_expires - TOKEN_RENEW_MARGIN
            ):
                return self._token
            return await self._authenticate()

    def invalidate_token(self) -> None:
        """Force a fresh login on the next request."""
        self._token_expires = 0.0

    # ------------------------------------------------------------ http API

    async def async_get_devices(
        self, device_types: Set[str] | None = SUPPORTED_DEVICE_TYPES
    ) -> list[CloudDevice]:
        """Return supported devices of the account, or filter by the given types."""
        for attempt in range(2):
            token = await self.async_get_token()
            try:
                async with self._session.get(
                    LOCATIONS_URL,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status in (401, 403) and attempt == 0:
                        self.invalidate_token()
                        continue
                    if resp.status != 200:
                        raise CannotConnect(
                            f"Locations request failed (HTTP {resp.status})"
                        )
                    data = await resp.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise CannotConnect(f"Locations request failed: {err}") from err
            try:
                devices = parse_locations(data, device_types)
                if self.account is not None:
                    self.account.devices = devices
                    self.account.location_names = [
                        str(location.get("name") or "")
                        for location in data
                        if isinstance(location, dict)
                    ]
                return devices
            except TypeError as err:
                raise CannotConnect(str(err)) from err
        raise CannotConnect("Locations request kept being rejected")

    # ------------------------------------------------------------- streams

    def _next_message_id(self) -> int:
        self._message_id += 1
        return self._message_id

    async def run_state_stream(
        self,
        devices: Mapping[str, StateSubscription],
        on_connection: ConnectionCallback,
    ) -> None:
        """Keep one state stream for all devices running until cancelled."""
        if not devices:
            return
        backoff = BACKOFF_MIN
        while True:
            try:
                received = await self._state_session(devices, on_connection)
            except (
                aiohttp.ClientError,
                TimeoutError,
                CannotConnect,
                OSError,
            ) as err:
                _LOGGER.debug("State stream dropped: %s", err)
                received = False
            finally:
                on_connection(False)
            backoff = BACKOFF_MIN if received else min(backoff * 2, BACKOFF_MAX)
            delay = backoff + random.uniform(0, 3)
            _LOGGER.debug("Reconnecting state stream in %.0f s", delay)
            await asyncio.sleep(delay)

    async def _state_session(
        self,
        devices: Mapping[str, StateSubscription],
        on_connection: ConnectionCallback,
    ) -> bool:
        """Run one state WebSocket session. Return whether device data arrived."""
        received = False
        token = await self.async_get_token()
        async with self._session.ws_connect(MAIN_WS_URL, heartbeat=WS_HEARTBEAT) as ws:
            await ws.send_json(build_hello(token, self._next_message_id()))
            if not await self._await_hello(ws):
                self.invalidate_token()
                await self.async_get_token()
                _LOGGER.warning(
                    "HomeWizard cloud did not accept the session; retrying with a fresh token"
                )
                return False

            for device_id in devices:
                await ws.send_json(build_subscribe(device_id, self._next_message_id()))
            on_connection(True)
            documents: dict[str, dict[str, Any]] = {}
            now = time.monotonic()
            device_deadlines = {
                device_id: now + device.stale_after
                for device_id, device in devices.items()
            }
            last_message = now
            socket_timeout = _state_timeout(devices)
            probing: set[str] = set()
            while True:
                now = time.monotonic()
                if now >= last_message + socket_timeout:
                    _LOGGER.debug("State stream stale, reconnecting")
                    return received
                for device_id, deadline in device_deadlines.items():
                    if now >= deadline:
                        if device_id in probing:
                            _LOGGER.debug(
                                "No state after resubscribing to %s; reconnecting",
                                device_id,
                            )
                            return received
                        await ws.send_json(
                            build_subscribe(device_id, self._next_message_id())
                        )
                        probing.add(device_id)
                        device_deadlines[device_id] = time.monotonic() + STALE_GRACE
                timeout = (
                    min(last_message + socket_timeout, *device_deadlines.values())
                    - time.monotonic()
                )
                try:
                    async with asyncio.timeout(max(timeout, 0.001)):
                        msg = await ws.receive()
                except TimeoutError:
                    continue
                if msg.type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.ERROR,
                ):
                    return received
                # Socket traffic and per-device data have separate quiet times.
                last_message = time.monotonic()
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    message = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if is_auth_error(message):
                    self.invalidate_token()
                    await self.async_get_token()
                    return received
                device_id = message.get("device")
                if not isinstance(device_id, str) or device_id not in devices:
                    continue
                kind = message.get("type")
                if kind not in ("json_patch", devices[device_id].device_type):
                    continue
                probing.discard(device_id)
                device_deadlines[device_id] = (
                    time.monotonic() + devices[device_id].stale_after
                )
                if kind == "json_patch":
                    document = documents.get(device_id)
                    if document is None or not apply_patch(
                        document, message.get("patch")
                    ):
                        continue
                else:
                    document = documents[device_id] = message
                received = True
                devices[device_id].on_state(document)

    async def _await_hello(self, ws: aiohttp.ClientWebSocketResponse) -> bool:
        deadline = time.monotonic() + HELLO_TIMEOUT
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                msg = await ws.receive(timeout=remaining)
            except TimeoutError:
                return False
            if msg.type != aiohttp.WSMsgType.TEXT:
                return False
            try:
                result = hello_accepted(json.loads(msg.data))
            except ValueError:
                continue
            if result is not None:
                return result

    async def run_realtime_stream(
        self,
        device_id: str,
        three_phases: bool,
        on_measurement: RealtimeCallback,
        on_connection: ConnectionCallback,
    ) -> None:
        """Keep the realtime power stream running until cancelled."""
        backoff = BACKOFF_MIN
        while True:
            received = False
            try:
                token = await self.async_get_token()
                async with self._session.ws_connect(
                    REALTIME_WS_URL, heartbeat=WS_HEARTBEAT
                ) as ws:
                    await ws.send_json(
                        build_realtime_subscribe(token, device_id, three_phases)
                    )
                    while True:
                        try:
                            msg = await ws.receive(timeout=REALTIME_STALE_AFTER)
                        except TimeoutError:
                            _LOGGER.debug("Realtime stream silent, reconnecting")
                            break
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            break
                        try:
                            measurement = parse_realtime(json.loads(msg.data))
                        except ValueError:
                            continue
                        if measurement is None:
                            continue
                        if not received:
                            received = True
                            on_connection(True)
                        on_measurement(measurement)
            except AuthenticationError:
                on_connection(False)
                raise
            except (aiohttp.ClientError, TimeoutError, CannotConnect, OSError) as err:
                _LOGGER.debug("Realtime stream for %s dropped: %s", device_id, err)
            on_connection(False)
            if not received:
                # Possibly an expired token that the stream rejects silently.
                self.invalidate_token()
            backoff = BACKOFF_MIN if received else min(backoff * 2, BACKOFF_MAX)
            await asyncio.sleep(backoff + random.uniform(0, 3))


async def async_validate(
    session: aiohttp.ClientSession,
    email: str,
    password: str,
    device_types: Set[str] | None = SUPPORTED_DEVICE_TYPES,
) -> CloudAccount:
    """Log in and return account identity, locations and supported devices."""
    client = HomeWizardCloudClient(session, email, password)
    await client.async_authenticate()
    await client.async_get_devices(device_types)
    if client.account is None or not client.account.account_uuid:
        raise CannotConnect("No account identity in login response")
    return client.account


__all__ = [
    "AuthenticationError",
    "CannotConnect",
    "HomeWizardCloudClient",
    "HomeWizardCloudError",
    "async_validate",
]
