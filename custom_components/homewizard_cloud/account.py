"""Own the login and streams shared by the devices of one config entry."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady

from .api import (
    AuthenticationError,
    CannotConnect,
    HomeWizardCloudClient,
    StateSubscription,
)
from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_IDS,
    CONF_DEVICE_TYPE,
    CONF_DEVICE_TYPES,
    CONF_LOCATION_NAME,
    DOMAIN,
)
from .coordinator import (
    HomeWizardCloudConfigEntry,
    HomeWizardCloudCoordinator,
)
from .protocol import DEVICE_TYPES, P1_DEVICE_TYPE, CloudDevice

_LOGGER = logging.getLogger(__name__)

# Setup waits for all first states together.
FIRST_STATE_TIMEOUT = 30


def migrated_device_ids(hass: HomeAssistant, email: str) -> set[str]:
    """Return devices reserved by entries born with the single-device format."""
    return {
        entry.data[CONF_DEVICE_ID]
        for entry in hass.config_entries.async_entries(DOMAIN)
        if CONF_DEVICE_ID in entry.data
        and entry.data[CONF_EMAIL].lower() == email.lower()
    }


def device_entry_data(devices: list[CloudDevice]) -> dict[str, Any]:
    """Return the device scope and types stored in an account entry."""
    return {
        CONF_DEVICE_IDS: [device.device_id for device in devices],
        CONF_DEVICE_TYPES: {device.device_id: device.device_type for device in devices},
    }


class HomeWizardCloudAccount:
    """Share one client and state stream among device coordinators."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HomeWizardCloudConfigEntry,
        client: HomeWizardCloudClient,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.coordinators: dict[str, HomeWizardCloudCoordinator] = {}
        self.device_ids: set[str] = set()
        self._tasks: list[asyncio.Task] = []
        self._auth_failed = False

    async def async_setup(self) -> None:
        """Discover devices and wait for their first state on the shared stream."""
        try:
            await self.client.async_authenticate()
            devices = await self.client.async_get_devices()
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CannotConnect as err:
            raise ConfigEntryNotReady(str(err)) from err
        self.device_ids = {device.device_id for device in devices}
        if CONF_DEVICE_ID in self.entry.data:
            device_id = self.entry.data[CONF_DEVICE_ID]
            devices = [
                next(
                    (device for device in devices if device.device_id == device_id),
                    CloudDevice(
                        device_id,
                        self.entry.title,
                        self.entry.data.get(CONF_DEVICE_TYPE, P1_DEVICE_TYPE),
                        location_name=self.entry.data.get(CONF_LOCATION_NAME, ""),
                    ),
                )
            ]
        else:
            if (
                self.client.account is None
                or self.client.account.account_uuid != self.entry.unique_id
            ):
                raise ConfigEntryAuthFailed(
                    "HomeWizard account does not match this entry"
                )
            excluded = migrated_device_ids(self.hass, self.entry.data[CONF_EMAIL])
            devices = [device for device in devices if device.device_id not in excluded]
            # Home Assistant refreshes cached Configure support only after a restart.
            self.hass.config_entries.async_update_entry(
                self.entry,
                data={
                    **self.entry.data,
                    **device_entry_data(devices),
                },
            )
        for device in devices:
            self.coordinators[device.device_id] = HomeWizardCloudCoordinator(
                self.hass, self.entry, device
            )
        if not devices:
            return
        self._start(
            self.client.run_state_stream(
                {
                    coordinator.device_id: StateSubscription(
                        coordinator._on_state,
                        DEVICE_TYPES.get(
                            coordinator.device_type, DEVICE_TYPES[P1_DEVICE_TYPE]
                        ).stale_after,
                        coordinator.device_type,
                    )
                    for coordinator in self.coordinators.values()
                },
                self._on_state_connection,
            ),
            "state",
        )
        for coordinator in self.coordinators.values():
            if coordinator.realtime_enabled:
                self._start(
                    self.client.run_realtime_stream(
                        coordinator.device_id,
                        coordinator.three_phases,
                        coordinator._on_realtime,
                        coordinator._on_realtime_connection,
                    ),
                    f"realtime_{coordinator.device_id}",
                )
        try:
            async with asyncio.timeout(FIRST_STATE_TIMEOUT):
                await asyncio.gather(
                    *(
                        coordinator._first_state.wait()
                        for coordinator in self.coordinators.values()
                    )
                )
        except TimeoutError:
            _LOGGER.warning(
                "No first state for every HomeWizard device within %s s",
                FIRST_STATE_TIMEOUT,
            )
        except BaseException:
            await self.async_shutdown()
            raise
        if not self._auth_failed:
            for coordinator in self.coordinators.values():
                coordinator.async_set_updated_data(coordinator._snapshot())

    def _start(self, stream: Coroutine[Any, Any, None], name: str) -> None:
        if self._auth_failed:
            stream.close()
            return
        self._tasks.append(
            self.entry.async_create_background_task(
                self.hass, self._guard(stream), f"{DOMAIN}_{name}_{self.entry.entry_id}"
            )
        )

    async def _guard(self, stream: Coroutine[Any, Any, None]) -> None:
        try:
            await stream
        except AuthenticationError:
            if not self._auth_failed:
                self._auth_failed = True
                for coordinator in self.coordinators.values():
                    coordinator._on_auth_failure()
                self.entry.async_start_reauth(self.hass)
                for task in self._tasks:
                    if task is not asyncio.current_task():
                        task.cancel()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("HomeWizard cloud stream stopped unexpectedly")
        finally:
            for coordinator in self.coordinators.values():
                coordinator._first_state.set()

    @callback
    def _on_state_connection(self, connected: bool) -> None:
        for coordinator in self.coordinators.values():
            coordinator._on_state_connection(connected)

    async def async_shutdown(self) -> None:
        """Stop all account streams and device timers."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for coordinator in self.coordinators.values():
            await coordinator.async_shutdown()
