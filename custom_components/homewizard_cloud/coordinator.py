"""Device snapshots and push updates for the HomeWizard cloud."""

from __future__ import annotations

import asyncio
import copy
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import AuthenticationError
from .const import (
    CONF_DEVICE_ID,
    CONF_REALTIME,
    CONF_REALTIME_INTERVAL,
    CONF_THREE_PHASES,
    DEFAULT_REALTIME,
    DEFAULT_REALTIME_INTERVAL,
    DEFAULT_THREE_PHASES,
    DOMAIN,
)
from .protocol import (
    P1_DEVICE_TYPE,
    TMP_DEVICE_TYPE,
    CloudDevice,
    RealtimeMeasurement,
    batch_deadline,
    batch_overdue,
)

if TYPE_CHECKING:
    from .account import HomeWizardCloudAccount

_LOGGER = logging.getLogger(__name__)

# Entities stay available through short reconnects.
AVAILABILITY_GRACE = 180


@dataclass
class CloudData:
    """Snapshot handed to the entities."""

    device: dict[str, Any] = field(default_factory=dict)
    realtime: RealtimeMeasurement | None = None
    state_available: bool = False
    realtime_available: bool = False
    state_connected: bool = False
    last_state_update: float | None = None


type HomeWizardCloudConfigEntry = ConfigEntry[HomeWizardCloudAccount]


class HomeWizardCloudCoordinator(DataUpdateCoordinator[CloudData]):
    """Keep one device snapshot and push updates to its entities."""

    config_entry: HomeWizardCloudConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: HomeWizardCloudConfigEntry,
        device: CloudDevice,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device.device_id}",
            update_interval=None,
        )
        self.device_id = device.device_id
        self.device_type = device.device_type
        self.device_name = (
            entry.title
            if CONF_DEVICE_ID in entry.data
            else (
                f"{device.name} ({device.location_name})"
                if device.location_name and device.location_name != device.name
                else device.name
            )
        )
        options = entry.options
        self.realtime_enabled: bool = (
            self.device_type == P1_DEVICE_TYPE
            and options.get(CONF_REALTIME, DEFAULT_REALTIME)
        )
        self.three_phases: bool = self.device_type == P1_DEVICE_TYPE and options.get(
            CONF_THREE_PHASES, DEFAULT_THREE_PHASES
        )
        self.min_interval: float = float(
            options.get(CONF_REALTIME_INTERVAL, DEFAULT_REALTIME_INTERVAL)
        )

        self._device: dict[str, Any] = {}
        self._realtime: RealtimeMeasurement | None = None
        self._state_connected = False
        self._state_lost_at: float | None = time.monotonic()
        self._realtime_connected = False
        self._realtime_lost_at: float | None = time.monotonic()
        self._last_state_update: float | None = None
        self.setup_ready = asyncio.Event()

        self._last_push = 0.0
        self._pending_push: CALLBACK_TYPE | None = None
        self._availability_check: CALLBACK_TYPE | None = None
        self._batch_check: CALLBACK_TYPE | None = None
        self._auth_failed = False
        self.async_set_updated_data(self.snapshot())

    # --------------------------------------------------------------- setup

    async def _async_update_data(self) -> CloudData:
        """Return the current snapshot without clearing an authentication failure."""
        if self._auth_failed:
            raise UpdateFailed("HomeWizard login rejected")
        return self.snapshot()

    async def async_shutdown(self) -> None:
        """Stop streams and timers."""
        for unsub in (self._pending_push, self._availability_check, self._batch_check):
            if unsub is not None:
                unsub()
        self._pending_push = None
        self._availability_check = None
        self._batch_check = None
        await super().async_shutdown()

    @callback
    def on_auth_failure(self) -> None:
        self._auth_failed = True
        self._state_connected = False
        self._realtime_connected = False
        self.data = self.snapshot()
        self.async_set_update_error(AuthenticationError("HomeWizard login rejected"))

    # ------------------------------------------------------------ callbacks

    @callback
    def on_state(self, document: dict[str, Any]) -> None:
        # Deep copy: the client keeps mutating its document with later patches.
        self._device = copy.deepcopy(document)
        self._last_state_update = time.time()
        self.setup_ready.set()
        self._schedule_batch_check()
        self._schedule_push()

    @callback
    def on_state_connection(self, connected: bool) -> None:
        if connected == self._state_connected:
            return
        self._state_connected = connected
        self._state_lost_at = None if connected else time.monotonic()
        self._schedule_availability_check()
        self._schedule_push(force=True)

    @callback
    def on_realtime(self, measurement: RealtimeMeasurement) -> None:
        self._realtime = measurement
        self._schedule_push()

    @callback
    def on_realtime_connection(self, connected: bool) -> None:
        if connected == self._realtime_connected:
            return
        self._realtime_connected = connected
        self._realtime_lost_at = None if connected else time.monotonic()
        self._schedule_availability_check()
        self._schedule_push(force=True)

    # ----------------------------------------------------------- fan-out

    @callback
    def _schedule_push(self, force: bool = False) -> None:
        """Push to entities at most once per ``min_interval`` seconds."""
        if self._auth_failed:
            return
        now = time.monotonic()
        wait = self.min_interval - (now - self._last_push)
        if force or wait <= 0:
            self._push()
            return
        if self._pending_push is None:
            self._pending_push = async_call_later(self.hass, wait, self._delayed_push)

    @callback
    def _delayed_push(self, _now: Any) -> None:
        self._pending_push = None
        self._push()

    @callback
    def _push(self) -> None:
        if self._auth_failed:
            return
        if self._pending_push is not None:
            self._pending_push()
            self._pending_push = None
        self._last_push = time.monotonic()
        self.async_set_updated_data(self.snapshot())

    @callback
    def _schedule_availability_check(self) -> None:
        """Re-evaluate availability once the grace period of a drop has passed."""
        if self._availability_check is not None:
            self._availability_check()
            self._availability_check = None
        if self._state_lost_at is None and self._realtime_lost_at is None:
            return

        @callback
        def _check(_now: Any) -> None:
            self._availability_check = None
            self._push()

        self._availability_check = async_call_later(
            self.hass, AVAILABILITY_GRACE + 1, _check
        )

    @callback
    def _schedule_batch_check(self) -> None:
        """Re-evaluate availability when a sleeping device misses two batches."""
        if self._batch_check is not None:
            self._batch_check()
            self._batch_check = None
        if self.device_type != TMP_DEVICE_TYPE:
            return
        deadline = batch_deadline(self._device)
        if deadline is None:
            return
        delay = (deadline - dt_util.utcnow()).total_seconds()
        if delay <= 0:
            return

        @callback
        def _check(_now: Any) -> None:
            self._batch_check = None
            self._push()

        self._batch_check = async_call_later(self.hass, delay, _check)

    def _available(
        self, connected: bool, lost_at: float | None, has_data: bool
    ) -> bool:
        if self._auth_failed or not has_data:
            return False
        if connected or lost_at is None:
            return True
        return time.monotonic() - lost_at < AVAILABILITY_GRACE

    def snapshot(self) -> CloudData:
        return CloudData(
            device=self._device,
            realtime=self._realtime,
            state_available=self._available(
                self._state_connected, self._state_lost_at, bool(self._device)
            )
            and (
                self.device_type != TMP_DEVICE_TYPE
                or not batch_overdue(self._device, dt_util.utcnow())
            ),
            realtime_available=self._available(
                self._realtime_connected,
                self._realtime_lost_at,
                self._realtime is not None,
            ),
            state_connected=self._state_connected,
            last_state_update=self._last_state_update,
        )
