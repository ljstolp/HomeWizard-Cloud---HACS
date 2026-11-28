"""Home Assistant tests for the HomeWizard Cloud integration.

Run with the Home Assistant test harness installed:

    pip install pytest-homeassistant-custom-component
    pytest tests/ha -o asyncio_mode=auto
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from aiohttp import web
from homeassistant.config_entries import (
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    STATE_UNAVAILABLE,
    EntityCategory,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
from homeassistant.helpers.icon import async_get_icons
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.homewizard_cloud import account as hwc_account
from custom_components.homewizard_cloud import api as hwc_api
from custom_components.homewizard_cloud import (
    async_migrate_entry,
    async_remove_config_entry_device,
)
from custom_components.homewizard_cloud.api import (
    AuthenticationError,
    CannotConnect,
    HomeWizardCloudClient,
    StateSubscription,
)
from custom_components.homewizard_cloud.const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_IDS,
    CONF_DEVICE_TYPE,
    CONF_DEVICE_TYPES,
    CONF_LOCATION_NAME,
    CONF_REALTIME,
    CONF_REALTIME_INTERVAL,
    CONF_THREE_PHASES,
    DOMAIN,
)
from custom_components.homewizard_cloud.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.homewizard_cloud.entity import HomeWizardCloudEntity
from custom_components.homewizard_cloud.protocol import (
    P1_DEVICE_TYPE,
    TMP_DEVICE_TYPE,
    CloudAccount,
    CloudDevice,
    RealtimeMeasurement,
)

ACCOUNT_ID = "24da461e-1731-4bea-8361-856f260bb191"
DEVICE_ID = "p1dongle/5c2faf3c6a8a"
DEVICE = CloudDevice(DEVICE_ID, "P1 meter", "p1dongle", "1", "Huis oma")
OTHER = CloudDevice("p1dongle/0011", "P1 boot", "p1dongle", "2", "Boot")

TMP_ID = "thermohygrometer/aabbcc000001"
TMP2_ID = "thermohygrometer/aabbcc000002"
TMP_DEVICE = CloudDevice(TMP_ID, "Kitchen", "thermohygrometer", "1", "Home")
TMP_MESSAGE = {
    "type": "thermohygrometer",
    "device": TMP_ID,
    "identifier": TMP_ID,
    "online": False,
    "ip_address": "192.0.2.10",
    "wifi_ssid": "example-ssid",
    "wifi_strength": 88,
    "state": {
        "metadata": {
            "$ip_address": "192.0.2.10",
            "$wifi_ssid": "example-ssid",
        },
        "batch_send_interval_m": 60,
        "active_temperature_ext_c": 20.28,
        "active_humidity_pct": 45.5,
        "battery": "high",
        "charging_percentage_pct": 0,
    },
}


STATE_MESSAGE: dict[str, Any] = {
    "type": "p1dongle",
    "device": DEVICE_ID,
    "online": True,
    "wifi_strength": 78,
    "state": {
        "smr_version": 50,
        "meter_model": "ISKRA 2M550T-101",
        "active_tariff": 2,
        "active_power_w": 1234,
        "active_power_l1_w": 400,
        "active_power_l2_w": 500,
        "active_power_l3_w": 334,
        "active_voltage_l1_v": 231.2,
        "active_current_l1_a": 1.8,
        "total_power_import_t1_kwh": 1000.5,
        "total_power_import_t2_kwh": 2000.25,
        "total_power_export_t1_kwh": 10.0,
        "total_power_export_t2_kwh": 20.0,
        "montly_power_peak_w": 4500,
        "montly_power_peak_timestamp": "261103181500",
        "total_gas_m3": 1.0,
        "external": [
            {
                "unique_id": "4730303339303031",
                "type": "gas_meter",
                "timestamp": 261106100000,
                "value": 1234.567,
                "unit": "m3",
            }
        ],
    },
}

ENTRY_DATA = {
    CONF_EMAIL: "maurits@example.com",
    CONF_PASSWORD: "secret",
    CONF_DEVICE_ID: DEVICE_ID,
    CONF_LOCATION_NAME: "Huis oma",
}


@pytest.fixture(autouse=True)
def first_state_timeout():
    """Bound missing-state setup waits in every HA test."""
    with patch.object(hwc_account, "FIRST_STATE_TIMEOUT", 1):
        yield


# --------------------------------------------------------------- config flow


def account(devices, locations=None, account_uuid=ACCOUNT_ID):
    return CloudAccount(
        account_uuid,
        "Family",
        "maurits@example.com",
        devices,
        locations if locations is not None else ["Huis oma"],
    )


@pytest.mark.parametrize(
    ("devices", "locations", "title"),
    [
        ([DEVICE], ["Huis oma"], "Huis oma"),
        ([DEVICE, OTHER, TMP_DEVICE], ["Huis oma", "Boot"], "Family"),
    ],
)
async def test_user_flow_account(
    hass: HomeAssistant, devices, locations, title
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with (
        patch(
            "custom_components.homewizard_cloud.config_flow.async_validate",
            return_value=account(devices, locations),
        ),
        patch(
            "custom_components.homewizard_cloud.async_setup_entry", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "maurits@example.com", CONF_PASSWORD: "secret"},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == title
    assert result["data"] == {
        CONF_EMAIL: "maurits@example.com",
        CONF_PASSWORD: "secret",
        CONF_DEVICE_IDS: [device.device_id for device in devices],
        CONF_DEVICE_TYPES: {device.device_id: device.device_type for device in devices},
    }
    assert result["result"].unique_id == ACCOUNT_ID
    assert result["result"].version == 2


@pytest.mark.parametrize(
    ("side_effect", "returned", "error"),
    [
        (AuthenticationError("x"), None, "invalid_auth"),
        (CannotConnect("x"), None, "cannot_connect"),
        (RuntimeError("x"), None, "unknown"),
        (None, account([]), "no_devices"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant, side_effect, returned, error
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        side_effect=side_effect,
        return_value=returned,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.nl", CONF_PASSWORD: "x"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_user_flow_already_configured(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_ID,
        version=2,
        data={CONF_EMAIL: "a@b.nl", CONF_DEVICE_IDS: [DEVICE_ID]},
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        return_value=account([DEVICE]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_EMAIL: "a@b.nl", CONF_PASSWORD: "x"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("version", [1, 2])
async def test_user_flow_excludes_migrated_device(hass: HomeAssistant, version) -> None:
    data = {**ENTRY_DATA, CONF_EMAIL: "MAURITS@example.com"}
    if version == 2:
        data[CONF_DEVICE_IDS] = [DEVICE_ID]
    MockConfigEntry(
        domain=DOMAIN, unique_id=DEVICE_ID, version=version, data=data
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with (
        patch(
            "custom_components.homewizard_cloud.config_flow.async_validate",
            return_value=account([DEVICE, TMP_DEVICE]),
        ),
        patch(
            "custom_components.homewizard_cloud.async_setup_entry", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "maurits@example.com", CONF_PASSWORD: "secret"},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ACCOUNT_ID
    assert result["data"][CONF_DEVICE_IDS] == [TMP_ID]
    assert result["data"][CONF_DEVICE_TYPES] == {TMP_ID: TMP_DEVICE_TYPE}


async def test_user_flow_all_devices_migrated(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain=DOMAIN, version=1, unique_id=DEVICE_ID, data=ENTRY_DATA
    ).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        return_value=account([DEVICE]),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "MAURITS@example.com", CONF_PASSWORD: "secret"},
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("device_type", "supported"), [(P1_DEVICE_TYPE, True), (TMP_DEVICE_TYPE, False)]
)
async def test_thermohygrometer_options_support(
    hass: HomeAssistant, device_type, supported
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_ID,
        version=2,
        data={
            CONF_DEVICE_IDS: [DEVICE_ID],
            CONF_DEVICE_TYPES: {DEVICE_ID: device_type},
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert entry.supports_options is supported


async def test_migration_keeps_device_and_options(hass: HomeAssistant, streams) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=DEVICE_ID,
        title="P1 meter (Huis oma)",
        data=ENTRY_DATA,
        options={CONF_REALTIME: False, CONF_REALTIME_INTERVAL: 12},
    )
    entry.add_to_hass(hass)
    devices = dr.async_get(hass)
    saved_device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, DEVICE_ID)},
        name=entry.title,
    )
    registry = er.async_get(hass)
    saved_entity = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        "5c2faf3c6a8a_active_power_w",
        config_entry=entry,
        device_id=saved_device.id,
        suggested_object_id="existing_power",
    )
    assert entry.version == 1
    with patch.object(HomeWizardCloudClient, "async_authenticate") as authenticate:
        assert await async_migrate_entry(hass, entry)
        authenticate.assert_not_called()
    assert entry.version == 2
    assert entry.unique_id == DEVICE_ID
    assert entry.data == {**ENTRY_DATA, CONF_DEVICE_IDS: [DEVICE_ID]}
    assert entry.options == {CONF_REALTIME: False, CONF_REALTIME_INTERVAL: 12}
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert set(entry.runtime_data.coordinators) == {DEVICE_ID}
    entity = registry.async_get(saved_entity.entity_id)
    assert entity.id == saved_entity.id
    assert entity.unique_id == "5c2faf3c6a8a_active_power_w"
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, "5c2faf3c6a8a_active_power_w")
        == saved_entity.entity_id
    )
    assert entity.device_id == saved_device.id
    assert hass.states.get(saved_entity.entity_id).state == "1234.0"
    device = devices.async_get(saved_device.id)
    assert device.identifiers == {(DOMAIN, DEVICE_ID)}
    assert device.name == "P1 meter (Huis oma)"
    assert not streams.realtime_started
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("migrated", [False, True])
async def test_reauth_wrong_account(hass: HomeAssistant, migrated) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=DEVICE_ID if migrated else ACCOUNT_ID,
        data={**ENTRY_DATA, CONF_DEVICE_IDS: [DEVICE_ID]}
        if migrated
        else {
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID],
        },
    )
    entry.add_to_hass(hass)
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow = next(
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f["context"]["source"] == "reauth"
    )
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        return_value=account([TMP_DEVICE], account_uuid="other-account"),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_EMAIL: "other@example.com", CONF_PASSWORD: "new"}
        )
    if migrated:
        assert result["errors"] == {"base": "device_not_found"}
    else:
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_PASSWORD] == "secret"
    assert entry.data[CONF_EMAIL] == "maurits@example.com"


# ------------------------------------------------------------------- set-up


class FakeStreams:
    """Replaces the WebSocket loops of the client."""

    def __init__(self) -> None:
        self.on_state = None
        self.on_state_connection = None
        self.on_realtime = None
        self.on_realtime_connection = None
        self.three_phases = None
        self.realtime_started = False
        self.auth_fail = False
        self.message = STATE_MESSAGE
        self.stale_after = None
        self.devices = [DEVICE, TMP_DEVICE]
        self.reject = asyncio.Event()
        self.messages = {}
        self.state_stopped = asyncio.Event()
        self.realtime_stopped = asyncio.Event()

    async def run_state_stream(self, client, devices, on_connection):
        subscription = next(iter(devices.values()))
        self.stale_after = subscription.stale_after
        self.on_state = subscription.on_state
        self.on_state_connection = on_connection
        if self.auth_fail:
            raise AuthenticationError("revoked")
        on_connection(True)
        for device_id, device in devices.items():
            device.on_state(
                json.loads(json.dumps(self.messages.get(device_id, self.message)))
            )
        try:
            await self.reject.wait()
        finally:
            self.state_stopped.set()
        raise AuthenticationError("revoked")

    async def run_realtime_stream(
        self, client, device_id, three_phases, on_measurement, on_connection
    ):
        self.realtime_started = True
        self.three_phases = three_phases
        self.on_realtime = on_measurement
        self.on_realtime_connection = on_connection
        try:
            await self.reject.wait()
        finally:
            self.realtime_stopped.set()
        raise AuthenticationError("revoked")


@pytest.fixture
def streams():
    fake = FakeStreams()

    async def _auth(self):
        self.account = account(fake.devices)
        return "token"

    async def _devices(self):
        return fake.devices

    async def _state(self, *args, **kwargs):
        return await fake.run_state_stream(self, *args, **kwargs)

    async def _realtime(self, *args):
        return await fake.run_realtime_stream(self, *args)

    with (
        patch.object(HomeWizardCloudClient, "async_authenticate", _auth),
        patch.object(HomeWizardCloudClient, "async_get_devices", _devices),
        patch.object(HomeWizardCloudClient, "run_state_stream", _state),
        patch.object(HomeWizardCloudClient, "run_realtime_stream", _realtime),
    ):
        yield fake


async def _setup(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        title="P1 meter (Huis oma)",
        data=ENTRY_DATA,
        options=options or {CONF_REALTIME_INTERVAL: 1},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def tmp_entry(hass: HomeAssistant, streams: FakeStreams):
    streams.message = TMP_MESSAGE
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TMP_ID,
        title="Kitchen",
        data={**ENTRY_DATA, CONF_DEVICE_ID: TMP_ID, CONF_DEVICE_TYPE: TMP_DEVICE_TYPE},
        options={
            CONF_REALTIME: True,
            CONF_THREE_PHASES: True,
            CONF_REALTIME_INTERVAL: 1,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_thermohygrometer_sensors(hass: HomeAssistant, tmp_entry) -> None:
    registry = er.async_get(hass)
    for key, value, unit, device_class, precision in (
        ("active_temperature_ext_c", "20.28", "°C", "temperature", 1),
        ("active_humidity_pct", "45.5", "%", "humidity", 0),
    ):
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"aabbcc000001_{key}"
        )
        state = hass.states.get(entity_id)
        assert state.state == value
        assert state.attributes["unit_of_measurement"] == unit
        assert state.attributes["device_class"] == device_class
        assert state.attributes["state_class"] == "measurement"
        assert (
            registry.async_get(entity_id).options["sensor"][
                "suggested_display_precision"
            ]
            == precision
        )
    wifi = registry.async_get_entity_id("sensor", DOMAIN, "aabbcc000001_wifi_strength")
    assert registry.async_get(wifi).disabled_by is er.RegistryEntryDisabler.INTEGRATION
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, TMP_ID)})
    assert device.model == "Temperature Humidity Meter (cloud)"


async def test_thermohygrometer_streams(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams
) -> None:
    assert not streams.realtime_started
    assert tmp_entry.runtime_data.coordinators[TMP_ID].three_phases is False
    assert streams.stale_after == 7200
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id(
            "binary_sensor", DOMAIN, "aabbcc000001_meter_online"
        )
        is None
    )
    cloud = registry.async_get_entity_id(
        "binary_sensor", DOMAIN, "aabbcc000001_cloud_connection"
    )
    assert hass.states.get(cloud).state == "on"


async def test_unknown_device_type(hass: HomeAssistant, streams: FakeStreams) -> None:
    streams.devices = [CloudDevice(DEVICE_ID, "Future", "future_device")]
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE_ID,
        data={**ENTRY_DATA, CONF_DEVICE_TYPE: "future_device"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entity = HomeWizardCloudEntity(
        entry.runtime_data.coordinators[DEVICE_ID], "cloud_connection"
    )
    assert entity.device_info["model"] == "HomeWizard device (cloud)"
    assert streams.stale_after == 120


async def test_thermohygrometer_battery(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams
) -> None:
    registry = er.async_get(hass)
    battery_id = registry.async_get_entity_id("sensor", DOMAIN, "aabbcc000001_battery")
    battery = hass.states.get(battery_id)
    assert registry.async_get(battery_id).entity_category is EntityCategory.DIAGNOSTIC
    assert registry.async_get(battery_id).disabled_by is None
    assert battery.state == "high"
    assert battery.attributes["device_class"] == "enum"
    assert battery.attributes["options"] == ["low", "medium", "high"]
    assert "unit_of_measurement" not in battery.attributes
    for value in ("low", "medium", "unexpected", None, 0, ["high"]):
        message = json.loads(json.dumps(TMP_MESSAGE))
        message["state"]["battery"] = value
        streams.on_state(message)
        tmp_entry.runtime_data.coordinators[TMP_ID]._push()
        await hass.async_block_till_done()
        assert hass.states.get(battery_id).state == (
            value if value in ("low", "medium") else "unknown"
        )


async def test_thermohygrometer_late_battery(
    hass: HomeAssistant, streams: FakeStreams
) -> None:
    message = json.loads(json.dumps(TMP_MESSAGE))
    del message["state"]["battery"]
    streams.message = message
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=TMP_ID,
        data={**ENTRY_DATA, CONF_DEVICE_ID: TMP_ID, CONF_DEVICE_TYPE: TMP_DEVICE_TYPE},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, "aabbcc000001_battery") is None
    )
    streams.on_state(TMP_MESSAGE)
    entry.runtime_data.coordinators[TMP_ID]._push()
    await hass.async_block_till_done()
    assert registry.async_get_entity_id("sensor", DOMAIN, "aabbcc000001_battery")


async def test_thermohygrometer_battery_icons(hass: HomeAssistant, tmp_entry) -> None:
    icons = await async_get_icons(hass, "entity", {DOMAIN})
    battery = icons[DOMAIN]["sensor"]["battery"]
    assert battery["default"] == "mdi:battery"
    for level in ("low", "medium", "high"):
        assert battery["state"][level] == f"mdi:battery-{level}"


@pytest.mark.parametrize(
    ("offline_since", "expected"),
    [
        ("2026-11-28T17:00:00Z", STATE_UNAVAILABLE),
        ("2026-11-28T19:00:00Z", "20.28"),
        ("", "20.28"),
    ],
)
async def test_thermohygrometer_batch_availability(
    hass: HomeAssistant,
    tmp_entry,
    streams: FakeStreams,
    freezer,
    offline_since,
    expected,
) -> None:
    freezer.move_to("2026-11-28T20:00:00Z")
    message = {**TMP_MESSAGE, "offline_since": offline_since}
    streams.on_state(message)
    tmp_entry.runtime_data.coordinators[TMP_ID]._push()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_temperature").state == expected


async def test_thermohygrometer_batch_expires(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams, freezer
) -> None:
    streams.on_state({**TMP_MESSAGE, "offline_since": dt_util.utcnow().isoformat()})
    tmp_entry.runtime_data.coordinators[TMP_ID]._push()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_temperature").state == "20.28"
    freezer.tick(timedelta(hours=2, minutes=5, seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_temperature").state == STATE_UNAVAILABLE


async def test_thermohygrometer_batch_timer_cancelled(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams, freezer
) -> None:
    streams.on_state({**TMP_MESSAGE, "offline_since": dt_util.utcnow().isoformat()})
    coordinator = tmp_entry.runtime_data.coordinators[TMP_ID]
    assert coordinator._batch_check is not None
    assert await hass.config_entries.async_unload(tmp_entry.entry_id)
    with patch.object(coordinator, "_push") as push:
        freezer.tick(timedelta(hours=3))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    push.assert_not_called()


async def test_thermohygrometer_online_flips(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams
) -> None:
    for online in (False, True, False):
        streams.on_state(
            {
                **TMP_MESSAGE,
                "online": online,
                "offline_since": "" if online else dt_util.utcnow().isoformat(),
            }
        )
        tmp_entry.runtime_data.coordinators[TMP_ID]._push()
        await hass.async_block_till_done()
        assert hass.states.get("sensor.kitchen_temperature").state == "20.28"


async def test_thermohygrometer_connection_lost(
    hass: HomeAssistant, tmp_entry, streams: FakeStreams
) -> None:
    streams.on_state_connection(False)
    tmp_entry.runtime_data.coordinators[TMP_ID]._state_lost_at -= 181
    tmp_entry.runtime_data.coordinators[TMP_ID]._push()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_temperature").state == STATE_UNAVAILABLE


async def test_thermohygrometer_reauth(hass: HomeAssistant, tmp_entry) -> None:
    tmp_entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow = next(
        f
        for f in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if f["context"]["source"] == "reauth"
    )
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        return_value=account([TMP_DEVICE]),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_EMAIL: "a@b.nl", CONF_PASSWORD: "new"}
        )
    assert result["reason"] == "reauth_successful"
    assert tmp_entry.data[CONF_PASSWORD] == "new"
    assert tmp_entry.data[CONF_DEVICE_TYPE] == TMP_DEVICE_TYPE


async def test_setup_creates_sensors(hass: HomeAssistant, streams: FakeStreams) -> None:
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert CONF_DEVICE_TYPE not in entry.data
    assert entry.runtime_data.coordinators[DEVICE_ID].device_type == P1_DEVICE_TYPE
    assert streams.stale_after == 120

    assert hass.states.get("sensor.p1_meter_huis_oma_power").state == "1234.0"
    assert hass.states.get("sensor.p1_meter_huis_oma_power_phase_2").state == "500.0"
    assert hass.states.get("sensor.p1_meter_huis_oma_voltage_phase_1").state == "231.2"
    total = hass.states.get("sensor.p1_meter_huis_oma_energy_import")
    assert float(total.state) == pytest.approx(3000.75)
    assert total.attributes["state_class"] == "total_increasing"
    assert total.attributes["unit_of_measurement"] == "kWh"
    assert (
        float(hass.states.get("sensor.p1_meter_huis_oma_energy_export").state) == 30.0
    )
    assert hass.states.get("sensor.p1_meter_huis_oma_tariff").state == "2"
    gas = hass.states.get("sensor.p1_meter_huis_oma_gas")
    assert float(gas.state) == pytest.approx(1234.567)
    assert gas.attributes["device_class"] == "gas"
    # The legacy total_gas_m3 is hidden when an external gas meter exists.
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, "5c2faf3c6a8a_total_gas_m3")
        is None
    )
    assert (
        hass.states.get("binary_sensor.p1_meter_huis_oma_cloud_connection").state
        == "on"
    )
    assert (
        hass.states.get("binary_sensor.p1_meter_huis_oma_p1_meter_online").state == "on"
    )
    assert streams.realtime_started and streams.three_phases is True


async def test_patch_updates_and_new_keys(
    hass: HomeAssistant, streams: FakeStreams
) -> None:
    await _setup(hass)
    message = json.loads(json.dumps(STATE_MESSAGE))
    message["state"]["active_power_w"] = -800
    message["state"]["active_frequency_hz"] = 50.01
    streams.on_state(message)
    await asyncio.sleep(1.1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.p1_meter_huis_oma_power").state == "-800.0"
    registry = er.async_get(hass)
    assert registry.async_get_entity_id(
        "sensor", DOMAIN, "5c2faf3c6a8a_active_frequency_hz"
    )


async def test_realtime_sensors(hass: HomeAssistant, streams: FakeStreams) -> None:
    await _setup(hass)
    assert hass.states.get("sensor.p1_meter_huis_oma_power_realtime") is None
    streams.on_realtime_connection(True)
    streams.on_realtime(RealtimeMeasurement(None, 777.0, [100.0, 200.0, 477.0]))
    await asyncio.sleep(1.1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.p1_meter_huis_oma_power_realtime").state == "777.0"
    assert (
        hass.states.get("sensor.p1_meter_huis_oma_power_phase_3_realtime").state
        == "477.0"
    )


async def test_realtime_disabled(hass: HomeAssistant, streams: FakeStreams) -> None:
    await _setup(hass, {CONF_REALTIME: False, CONF_THREE_PHASES: False})
    assert not streams.realtime_started


async def test_offline_meter_marks_state_unavailable(
    hass: HomeAssistant, streams: FakeStreams
) -> None:
    await _setup(hass)
    message = json.loads(json.dumps(STATE_MESSAGE))
    message["online"] = False
    streams.on_state(message)
    await asyncio.sleep(1.1)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.p1_meter_huis_oma_power").state == STATE_UNAVAILABLE
    assert (
        hass.states.get("binary_sensor.p1_meter_huis_oma_p1_meter_online").state
        == "off"
    )


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, streams: FakeStreams
) -> None:
    streams.auth_fail = True
    entry = await _setup(hass)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(flow["context"]["source"] == "reauth" for flow in flows)

    flow = next(f for f in flows if f["context"]["source"] == "reauth")
    with patch(
        "custom_components.homewizard_cloud.config_flow.async_validate",
        return_value=account([DEVICE]),
    ):
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_EMAIL: "maurits@example.com", CONF_PASSWORD: "new"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"


async def test_account_auth_failure_stays_unavailable(
    hass: HomeAssistant, streams
) -> None:
    streams.messages = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_ID,
        title="Home",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID, TMP_ID],
            CONF_DEVICE_TYPES: {DEVICE_ID: P1_DEVICE_TYPE, TMP_ID: TMP_DEVICE_TYPE},
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(
        entry, "async_start_reauth", wraps=entry.async_start_reauth
    ) as reauth:
        streams.reject.set()
        await hass.async_block_till_done()
        reauth.assert_called_once_with(hass)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1
    for coordinator in entry.runtime_data.coordinators.values():
        coordinator._schedule_push(force=True)
        coordinator._push()
        assert not coordinator.last_update_success
        assert not coordinator.data.state_available
        assert not coordinator.data.realtime_available
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.disabled_by is None:
            assert hass.states.get(entity.entity_id).state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("initial_devices", "devices", "initial_support", "support_after_restart"),
    [
        ([DEVICE, TMP_DEVICE], [TMP_DEVICE], True, False),
        ([TMP_DEVICE], [DEVICE, TMP_DEVICE], False, True),
    ],
)
async def test_account_options_require_restart_after_device_changes(
    hass: HomeAssistant,
    streams,
    initial_devices,
    devices,
    initial_support,
    support_after_restart,
) -> None:
    streams.devices = initial_devices
    streams.messages = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_ID,
        title="Home",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [device.device_id for device in initial_devices],
            CONF_DEVICE_TYPES: {
                device.device_id: device.device_type for device in initial_devices
            },
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert entry.supports_options is initial_support
    streams.devices = devices
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.supports_options is initial_support
    assert set(entry.runtime_data.coordinators) == {
        device.device_id for device in devices
    }
    restarted_entry = MockConfigEntry(
        domain=DOMAIN, version=2, unique_id=ACCOUNT_ID, data=dict(entry.data)
    )
    assert restarted_entry.supports_options is support_after_restart
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_account_mismatch(hass: HomeAssistant, streams) -> None:
    streams.messages = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="other-account",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID],
        },
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert streams.stale_after is None
    assert not streams.realtime_started


async def test_setup_login_rejected(hass: HomeAssistant) -> None:
    async def _auth(self):
        raise AuthenticationError("no")

    with patch.object(HomeWizardCloudClient, "async_authenticate", _auth):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=DEVICE_ID, data=ENTRY_DATA)
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_cloud_down(hass: HomeAssistant) -> None:
    async def _auth(self):
        raise CannotConnect("down")

    with patch.object(HomeWizardCloudClient, "async_authenticate", _auth):
        entry = MockConfigEntry(domain=DOMAIN, unique_id=DEVICE_ID, data=ENTRY_DATA)
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_options_flow_and_unload(
    hass: HomeAssistant, streams: FakeStreams
) -> None:
    entry = await _setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_REALTIME: False, CONF_THREE_PHASES: False, CONF_REALTIME_INTERVAL: 10.0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {
        CONF_REALTIME: False,
        CONF_THREE_PHASES: False,
        CONF_REALTIME_INTERVAL: 10,
    }
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_diagnostics_redacts(hass: HomeAssistant, streams: FakeStreams) -> None:
    entry = await _setup(hass)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(diag)
    assert "secret" not in text
    assert "maurits@example.com" not in text
    assert "5c2faf3c6a8a" not in text
    assert diag["devices"][0]["device_message"]["state"]["active_power_w"] == 1234


async def test_thermohygrometer_diagnostics(hass: HomeAssistant, tmp_entry) -> None:
    diag = await async_get_config_entry_diagnostics(hass, tmp_entry)
    text = json.dumps(diag)
    for sensitive in (
        "secret",
        "maurits@example.com",
        "aabbcc000001",
        "192.0.2.10",
        "example-ssid",
    ):
        assert sensitive not in text
    assert (
        diag["devices"][0]["device_message"]["state"]["active_temperature_ext_c"]
        == 20.28
    )


async def test_stale_device_removal(hass: HomeAssistant, streams) -> None:
    entry = await _setup(hass)
    registry = dr.async_get(hass)
    listed = registry.async_get_device(identifiers={(DOMAIN, DEVICE_ID)})
    assert not await async_remove_config_entry_device(hass, entry, listed)
    stale = registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "p1dongle/removed")}
    )
    assert await async_remove_config_entry_device(hass, entry, stale)


@pytest.fixture(params=[CONF_DEVICE_ID, CONF_DEVICE_IDS])
def holding_entry(hass, request):
    key = request.param
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1 if key == CONF_DEVICE_ID else 2,
        unique_id=DEVICE_ID if key == CONF_DEVICE_ID else "partner-account",
        disabled_by=ConfigEntryDisabler.USER,
        data={
            CONF_EMAIL: "partner@example.com",
            CONF_PASSWORD: "secret",
            key: DEVICE_ID if key == CONF_DEVICE_ID else [DEVICE_ID],
        },
    )
    entry.add_to_hass(hass)
    return entry


async def test_user_flow_excludes_other_entry_devices(
    hass: HomeAssistant, holding_entry
):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with (
        patch(
            "custom_components.homewizard_cloud.config_flow.async_validate",
            return_value=account([DEVICE, TMP_DEVICE]),
        ),
        patch(
            "custom_components.homewizard_cloud.async_setup_entry", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_EMAIL: "maurits@example.com", CONF_PASSWORD: "secret"},
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_IDS] == [TMP_ID]


async def test_setup_excludes_other_entry_devices(
    hass: HomeAssistant, streams, holding_entry
):
    streams.messages = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_ID,
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID, TMP_ID],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert set(entry.runtime_data.coordinators) == {TMP_ID}
    assert entry.data[CONF_DEVICE_IDS] == [TMP_ID]
    assert not streams.realtime_started
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_shared_device_keeps_registry_owner(hass: HomeAssistant, streams):
    streams.messages = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    old = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=DEVICE_ID,
        title="P1 meter (Huis oma)",
        data={**ENTRY_DATA, CONF_EMAIL: "partner@example.com"},
    )
    old.add_to_hass(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_ID,
        title="Home",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID, TMP_ID],
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(old.entry_id)
    await hass.async_block_till_done()
    assert set(old.runtime_data.coordinators) == {DEVICE_ID}
    assert set(entry.runtime_data.coordinators) == {TMP_ID}
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, DEVICE_ID)})
    assert device.config_entries == {old.entry_id}
    registry = er.async_get(hass)
    power = registry.async_get_entity_id(
        "sensor", DOMAIN, "5c2faf3c6a8a_active_power_w"
    )
    assert registry.async_get(power).config_entry_id == old.entry_id
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_unload(old.entry_id)


@pytest.mark.parametrize("auth_failed", [False, True])
async def test_manual_entity_refresh(hass: HomeAssistant, streams, auth_failed):
    entry = await _setup(hass)
    coordinator = entry.runtime_data.coordinators[DEVICE_ID]
    cloud_id = "binary_sensor.p1_meter_huis_oma_cloud_connection"
    entity = next(
        entity
        for platform in async_get_platforms(hass, DOMAIN)
        for entity in platform.entities.values()
        if entity.entity_id == cloud_id
    )
    if auth_failed:
        streams.reject.set()
        await hass.async_block_till_done()
        assert not coordinator.last_update_success
    await entity.async_update()
    await hass.async_block_till_done()
    assert coordinator.last_update_success is not auth_failed
    assert hass.states.get(cloud_id).state == (
        STATE_UNAVAILABLE if auth_failed else "on"
    )
    assert coordinator.data.device["state"]["active_power_w"] == 1234
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == int(auth_failed)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_account_shutdown_cancels_streams(hass: HomeAssistant, streams):
    entry = await _setup(hass)
    account = entry.runtime_data
    assert not streams.state_stopped.is_set()
    assert not streams.realtime_stopped.is_set()
    async with asyncio.timeout(0.5):
        await account.async_shutdown()
    assert streams.state_stopped.is_set()
    assert streams.realtime_stopped.is_set()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("previously_loaded", [False, True])
async def test_remove_device_refused_when_not_loaded(
    hass: HomeAssistant, streams, previously_loaded
):
    if previously_loaded:
        entry = await _setup(hass)
    else:
        entry = MockConfigEntry(
            domain=DOMAIN, version=2, unique_id=DEVICE_ID, data=ENTRY_DATA
        )
        entry.add_to_hass(hass)
    stale = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "p1dongle/removed")}
    )
    if previously_loaded:
        assert await hass.config_entries.async_unload(entry.entry_id)
    assert not await async_remove_config_entry_device(hass, entry, stale)


def test_state_socket_timeout_uses_shortest_device():
    subscriptions = {
        TMP_ID: StateSubscription(lambda _doc: None, 60, TMP_DEVICE_TYPE),
        DEVICE_ID: StateSubscription(lambda _doc: None, 10, P1_DEVICE_TYPE),
    }
    with patch.object(hwc_api, "STALE_GRACE", 3):
        assert hwc_api._state_timeout(subscriptions) == 13


# --------------------------------------------------------- client vs fake cloud


@pytest.fixture
async def fake_cloud(socket_enabled):
    """A local aiohttp server that speaks the cloud protocol."""
    seen: dict[str, Any] = {
        "hello": [],
        "subscribe": [],
        "realtime": [],
        "logins": 0,
        "state_connections": 0,
        "state_subscriptions": [],
    }
    state = {
        "reject_hello": 0,
        "password": "secret",
        "quiet": False,
        "ack_only": set(),
        "resubscribe_state": False,
        "resubscribe_messages": {},
        "message": STATE_MESSAGE,
        "reconnected": asyncio.Event(),
        "messages": None,
        "stream_p1": False,
        "devices": [
            {"type": P1_DEVICE_TYPE, "device_id": DEVICE_ID, "name": "P1 meter"},
            {"type": TMP_DEVICE_TYPE, "device_id": TMP_ID, "name": "Kitchen"},
            {"type": "watermeter", "device_id": "watermeter/0011", "name": "Water"},
        ],
        "account_uuid": ACCOUNT_ID,
        "sockets": [],
        "realtime_sockets": [],
        "patches": [],
    }

    async def token(request: web.Request) -> web.Response:
        seen["logins"] += 1
        auth = aiohttp.BasicAuth.decode(request.headers["Authorization"])
        if auth.password != state["password"]:
            return web.json_response({"error": "invalid"}, status=401)
        return web.json_response(
            {
                "access_token": f"tok{seen['logins']}",
                "expires_in": 3600,
                "account": {
                    "account_uuid": state["account_uuid"],
                    "username": "maurits@example.com",
                    "name": "Family",
                },
            }
        )

    async def locations(request: web.Request) -> web.Response:
        assert request.headers["Authorization"].startswith("Bearer tok")
        return web.json_response(
            [
                {
                    "id": 1,
                    "name": "Huis oma",
                    "devices": state["devices"],
                }
            ]
        )

    async def main_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        state["sockets"].append(ws)
        subscriptions = []
        seen["state_subscriptions"].append(subscriptions)
        seen["state_connections"] += 1
        hello = await ws.receive_json()
        seen["hello"].append(hello)
        if len(seen["hello"]) >= 2:
            state["reconnected"].set()
        if state["reject_hello"]:
            state["reject_hello"] -= 1
            await ws.send_json({"type": "response", "status": 401})
            await ws.close()
            return ws
        await ws.send_json(
            {"type": "response", "status": 200, "message_id": hello["message_id"]}
        )
        subscribed = set()

        async def push_p1():
            while True:
                await asyncio.sleep(0.005)
                while state["patches"]:
                    await ws.send_json(state["patches"].pop(0))
                if DEVICE_ID in subscribed and state["stream_p1"]:
                    await ws.send_json(
                        {
                            "type": "json_patch",
                            "device": DEVICE_ID,
                            "patch": [
                                {
                                    "op": "replace",
                                    "path": "/state/active_power_w",
                                    "value": -42,
                                }
                            ],
                        }
                    )

        push = asyncio.create_task(push_p1())
        try:
            async for raw in ws:
                if raw.type != aiohttp.WSMsgType.TEXT:
                    continue
                sub = json.loads(raw.data)
                seen["subscribe"].append(sub)
                subscriptions.append(sub)
                device_id = sub["device"]
                first = device_id not in subscribed
                subscribed.add(device_id)
                if state["messages"] is not None:
                    if not first and state["quiet"]:
                        continue
                    await ws.send_json(
                        {
                            "type": "response",
                            "status": 200,
                            "Stream ID": len(seen["subscribe"]),
                            "message_id": sub["message_id"],
                        }
                    )
                    if (
                        device_id not in state["ack_only"]
                        and (first or state["resubscribe_state"])
                        and device_id in state["messages"]
                    ):
                        message = state["messages"][device_id]
                        if not first:
                            message = state["resubscribe_messages"].get(
                                device_id, message
                            )
                        await ws.send_json(message)
                    continue
                if first:
                    await ws.send_json(state["message"])
                if state["quiet"]:
                    continue
                await ws.send_json(
                    {
                        "type": "json_patch",
                        "device": DEVICE_ID,
                        "patch": [
                            {
                                "op": "replace",
                                "path": "/state/active_power_w",
                                "value": -42,
                            }
                        ],
                    }
                )
                await ws.send_json(
                    {"type": "json_patch", "device": "p1dongle/other", "patch": []}
                )
                await ws.close()
                return ws
        finally:
            push.cancel()
            await asyncio.gather(push, return_exceptions=True)
        return ws

    async def realtime_ws(request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        state["realtime_sockets"].append(ws)
        seen["realtime"].append(await ws.receive_json())
        await ws.send_json(
            {"time": 1762425600000, "wattage": 321, "wattages": [1, 2, 318]}
        )
        await ws.send_json({"hello": "ignored"})
        if state["messages"] is not None:
            async for _message in ws:
                pass
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/token", token)
    app.router.add_get("/locations", locations)
    app.router.add_get("/ws", main_ws)
    app.router.add_get("/rt", realtime_ws)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    base = f"http://127.0.0.1:{port}"
    with (
        patch.object(hwc_api, "AUTH_URL", f"{base}/token"),
        patch.object(hwc_api, "LOCATIONS_URL", f"{base}/locations"),
        patch.object(hwc_api, "MAIN_WS_URL", f"{base}/ws"),
        patch.object(hwc_api, "REALTIME_WS_URL", f"{base}/rt"),
        patch.object(hwc_api, "BACKOFF_MIN", 0),
    ):
        try:
            yield seen, state
        finally:
            await asyncio.gather(
                *(ws.close() for ws in (*state["sockets"], *state["realtime_sockets"]))
            )
            await runner.cleanup()


async def test_client_against_fake_cloud(fake_cloud) -> None:
    seen, state = fake_cloud
    async with aiohttp.ClientSession() as session:
        result = await hwc_api.async_validate(session, "a@b.nl", "secret")
        assert result.account_uuid == ACCOUNT_ID
        assert [d.device_id for d in result.devices] == [DEVICE_ID, TMP_ID]

        client = HomeWizardCloudClient(session, "a@b.nl", "secret")
        states: list[int] = []
        connection: list[bool] = []
        state["reject_hello"] = 1

        def on_state(doc: dict[str, Any]) -> None:
            states.append(doc["state"]["active_power_w"])

        task = asyncio.create_task(
            client.run_state_stream(
                {DEVICE_ID: StateSubscription(on_state, 120, P1_DEVICE_TYPE)},
                connection.append,
            )
        )
        for _ in range(100):
            if len(states) >= 2:
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert states[:2] == [1234, -42]
        # First hello was rejected → fresh token for the second attempt.
        assert seen["hello"][0]["token"] != seen["hello"][1]["token"]
        assert seen["subscribe"][0] == {
            "type": "subscribe_device",
            "device": DEVICE_ID,
            "message_id": seen["subscribe"][0]["message_id"],
        }
        assert True in connection

        measurements: list[RealtimeMeasurement] = []
        rt_task = asyncio.create_task(
            client.run_realtime_stream(
                DEVICE_ID, True, measurements.append, lambda _c: None
            )
        )
        for _ in range(100):
            if measurements:
                break
            await asyncio.sleep(0.05)
        rt_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await rt_task
        assert measurements[0].power == 321
        assert measurements[0].phases == [1, 2, 318]
        assert seen["realtime"][0]["three_phases"] is True


async def test_client_bad_password(fake_cloud) -> None:
    async with aiohttp.ClientSession() as session:
        with pytest.raises(AuthenticationError):
            await hwc_api.async_validate(session, "a@b.nl", "wrong")


async def test_client_default_device_types(fake_cloud) -> None:
    async with aiohttp.ClientSession() as session:
        client = HomeWizardCloudClient(session, "a@b.nl", "secret")
        devices = await client.async_get_devices()
        assert [device.device_id for device in devices] == [DEVICE_ID, TMP_ID]
        devices = await client.async_get_devices({TMP_DEVICE_TYPE})
        assert [device.device_id for device in devices] == [TMP_ID]
        assert len(await client.async_get_devices(None)) == 3


@pytest.mark.parametrize(
    ("device_id", "message"), [(DEVICE_ID, STATE_MESSAGE), (TMP_ID, TMP_MESSAGE)]
)
async def test_state_stream_quiet_timeout(fake_cloud, device_id, message) -> None:
    seen, state = fake_cloud
    state["quiet"] = True
    state["message"] = message
    async with aiohttp.ClientSession() as session:
        client = HomeWizardCloudClient(session, "a@b.nl", "secret")
        states = []
        with (
            patch.object(hwc_api, "STALE_GRACE", 0.02),
            patch.object(hwc_api.random, "uniform", return_value=0),
        ):
            task = asyncio.create_task(
                client.run_state_stream(
                    {
                        device_id: StateSubscription(
                            lambda doc: states.append(json.loads(json.dumps(doc))),
                            0.02,
                            message["type"],
                        )
                    },
                    lambda _c: None,
                )
            )
            try:
                await asyncio.wait_for(state["reconnected"].wait(), 2)
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        assert states[0]["type"] == message["type"]
        assert [sub["device"] for sub in seen["subscribe"][:2]] == [
            device_id,
            device_id,
        ]
        assert len(seen["hello"]) >= 2


async def _wait_for(predicate):
    async with asyncio.timeout(2):
        for _ in range(200):
            if predicate():
                return
            await asyncio.sleep(0.01)
        assert predicate()


def _account_devices(state):
    state["devices"].append(
        {"type": TMP_DEVICE_TYPE, "device_id": TMP2_ID, "name": "Bedroom"}
    )
    state["messages"] = {
        DEVICE_ID: STATE_MESSAGE,
        TMP_ID: TMP_MESSAGE,
        TMP2_ID: {**TMP_MESSAGE, "device": TMP2_ID, "identifier": TMP2_ID},
        **(
            {OTHER.device_id: {**STATE_MESSAGE, "device": OTHER.device_id}}
            if any(
                device["device_id"] == OTHER.device_id for device in state["devices"]
            )
            else {}
        ),
    }


async def _setup_account(hass, state, options=None):
    _account_devices(state)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT_ID,
        version=2,
        title="Huis oma",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [DEVICE_ID, TMP_ID, TMP2_ID],
            CONF_DEVICE_TYPES: {
                DEVICE_ID: P1_DEVICE_TYPE,
                TMP_ID: TMP_DEVICE_TYPE,
                TMP2_ID: TMP_DEVICE_TYPE,
            },
        },
        options=options or {CONF_REALTIME_INTERVAL: 1},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_account_devices_one_socket(hass: HomeAssistant, fake_cloud):
    seen, state = fake_cloud
    entry = await _setup_account(hass, state)
    assert set(entry.runtime_data.coordinators) == {DEVICE_ID, TMP_ID, TMP2_ID}
    assert seen["state_connections"] == 1
    assert seen["logins"] == 1
    assert [sub["device"] for sub in seen["subscribe"]] == [DEVICE_ID, TMP_ID, TMP2_ID]
    registry = er.async_get(hass)
    for serial, key, expected in (
        ("5c2faf3c6a8a", "active_power_w", "1234.0"),
        ("aabbcc000001", "active_temperature_ext_c", "20.28"),
        ("aabbcc000002", "active_temperature_ext_c", "20.28"),
        ("aabbcc000001", "active_humidity_pct", "45.5"),
        ("aabbcc000002", "active_humidity_pct", "45.5"),
        ("aabbcc000001", "battery", "high"),
        ("aabbcc000002", "battery", "high"),
    ):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{serial}_{key}")
        assert hass.states.get(entity_id).state == expected
    await _wait_for(lambda: len(seen["realtime"]) == 1)
    assert seen["realtime"][0]["three_phases"] is True
    await _wait_for(
        lambda: (
            hass.states.get(
                registry.async_get_entity_id(
                    "sensor", DOMAIN, "5c2faf3c6a8a_realtime_power_w"
                )
                or ""
            )
            is not None
        )
    )
    realtime_id = registry.async_get_entity_id(
        "sensor", DOMAIN, "5c2faf3c6a8a_realtime_power_w"
    )
    assert hass.states.get(realtime_id).state == "321.0"
    for serial in ("5c2faf3c6a8a", "aabbcc000001", "aabbcc000002"):
        cloud_id = registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{serial}_cloud_connection"
        )
        assert hass.states.get(cloud_id).state == "on"
    state["patches"] = [
        {
            "type": "json_patch",
            "device": TMP2_ID,
            "patch": [
                {
                    "op": "replace",
                    "path": "/state/active_temperature_ext_c",
                    "value": 31.25,
                }
            ],
        }
    ]
    second = entry.runtime_data.coordinators[TMP2_ID]
    await _wait_for(
        lambda: second.snapshot().device["state"]["active_temperature_ext_c"] == 31.25
    )
    second._push()
    await hass.async_block_till_done()
    second_id = registry.async_get_entity_id(
        "sensor", DOMAIN, "aabbcc000002_active_temperature_ext_c"
    )
    assert hass.states.get(second_id).state == "31.25"
    assert (
        entry.runtime_data.coordinators[TMP_ID].data.device["state"][
            "active_temperature_ext_c"
        ]
        == 20.28
    )
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert len(diag["devices"]) == 3
    for secret in (
        ACCOUNT_ID,
        "maurits@example.com",
        "Family",
        "aabbcc000001",
        "aabbcc000002",
        "5c2faf3c6a8a",
    ):
        assert secret not in json.dumps(diag)
    assert diag["account"] == {
        "account_uuid": "**REDACTED**",
        "username": "**REDACTED**",
        "name": "**REDACTED**",
    }
    assert any(not ws.closed for ws in state["sockets"])
    assert any(not ws.closed for ws in state["realtime_sockets"])
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _wait_for(
        lambda: all(ws.closed for ws in (*state["sockets"], *state["realtime_sockets"]))
    )


@pytest.mark.parametrize(
    "probe_message",
    [TMP_MESSAGE, {"type": "json_patch", "device": TMP_ID, "patch": []}],
)
async def test_quiet_device_resubscribes_on_busy_socket(fake_cloud, probe_message):
    seen, state = fake_cloud
    state["messages"] = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    state["stream_p1"] = True
    state["resubscribe_state"] = True
    state["resubscribe_messages"] = {TMP_ID: probe_message}
    p1_states, tmp_states = [], []
    async with aiohttp.ClientSession() as session:
        client = HomeWizardCloudClient(session, "maurits@example.com", "secret")
        with patch.object(hwc_api, "STALE_GRACE", 0.2):
            task = asyncio.create_task(
                client.run_state_stream(
                    {
                        DEVICE_ID: StateSubscription(
                            lambda doc: p1_states.append(
                                doc["state"]["active_power_w"]
                            ),
                            0.2,
                            P1_DEVICE_TYPE,
                        ),
                        TMP_ID: StateSubscription(
                            tmp_states.append, 0.3, TMP_DEVICE_TYPE
                        ),
                    },
                    lambda _connected: None,
                )
            )
            try:
                await _wait_for(
                    lambda: (
                        sum(sub["device"] == TMP_ID for sub in seen["subscribe"]) >= 3
                    )
                )
                assert seen["state_connections"] == 1
                assert sum(sub["device"] == DEVICE_ID for sub in seen["subscribe"]) == 1
                assert p1_states == [1234, -42]
                assert tmp_states[0]["state"]["active_temperature_ext_c"] == 20.28
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


async def test_silent_account_socket_reconnects(fake_cloud):
    seen, state = fake_cloud
    state["messages"] = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    state["quiet"] = True
    async with aiohttp.ClientSession() as session:
        client = HomeWizardCloudClient(session, "maurits@example.com", "secret")
        with (
            patch.object(hwc_api, "STALE_GRACE", 0.15),
            patch.object(hwc_api.random, "uniform", return_value=0),
        ):
            task = asyncio.create_task(
                client.run_state_stream(
                    {
                        DEVICE_ID: StateSubscription(
                            lambda _doc: None, 0.15, P1_DEVICE_TYPE
                        ),
                        TMP_ID: StateSubscription(
                            lambda _doc: None, 0.8, TMP_DEVICE_TYPE
                        ),
                    },
                    lambda _connected: None,
                )
            )
            try:
                await asyncio.wait_for(state["reconnected"].wait(), 2)
                assert seen["state_connections"] >= 2
                assert [sub["device"] for sub in seen["subscribe"][:3]] == [
                    DEVICE_ID,
                    TMP_ID,
                    DEVICE_ID,
                ]
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task


async def test_account_runtime_password_rejected(hass: HomeAssistant, fake_cloud):
    _seen, state = fake_cloud
    with patch.object(hwc_api.random, "uniform", return_value=0):
        entry = await _setup_account(hass, state)
        state["password"] = "changed"
        entry.runtime_data.client.invalidate_token()
        for ws in state["sockets"]:
            await ws.close()
        await _wait_for(
            lambda: all(
                not coordinator.last_update_success
                for coordinator in entry.runtime_data.coordinators.values()
            )
        )
        await hass.async_block_till_done()
    flows = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == "reauth"
    ]
    assert len(flows) == 1
    assert flows[0]["context"]["entry_id"] == entry.entry_id
    for coordinator in entry.runtime_data.coordinators.values():
        coordinator._push()
        assert not coordinator.last_update_success
        assert not coordinator.data.state_available
        assert not coordinator.data.realtime_available
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.disabled_by is None:
            assert hass.states.get(entity.entity_id).state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_account_reload_discovers_new_device(hass: HomeAssistant, fake_cloud):
    seen, state = fake_cloud
    migrated_entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id=DEVICE_ID,
        data={**ENTRY_DATA, CONF_EMAIL: "MAURITS@example.com"},
    )
    migrated_entry.add_to_hass(hass)
    state["messages"] = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=ACCOUNT_ID,
        title="Huis oma",
        data={
            CONF_EMAIL: "maurits@example.com",
            CONF_PASSWORD: "secret",
            CONF_DEVICE_IDS: [TMP_ID],
            CONF_DEVICE_TYPES: {TMP_ID: TMP_DEVICE_TYPE},
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert set(migrated_entry.runtime_data.coordinators) == {DEVICE_ID}
    assert set(entry.runtime_data.coordinators) == {TMP_ID}
    _account_devices(state)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert set(entry.runtime_data.coordinators) == {TMP_ID, TMP2_ID}
    assert entry.data[CONF_DEVICE_IDS] == [TMP_ID, TMP2_ID]
    account_subscriptions = [
        [sub["device"] for sub in subscriptions]
        for subscriptions in seen["state_subscriptions"]
        if any(sub["device"] == TMP_ID for sub in subscriptions)
    ]
    assert account_subscriptions == [[TMP_ID], [TMP_ID, TMP2_ID]]
    migrated_subscriptions = [
        [sub["device"] for sub in subscriptions]
        for subscriptions in seen["state_subscriptions"]
        if any(sub["device"] == DEVICE_ID for sub in subscriptions)
    ]
    assert migrated_subscriptions == [[DEVICE_ID]]
    await _wait_for(lambda: len(seen["realtime"]) == 1)
    assert seen["realtime"][0]["devices"][0]["identifier"] == DEVICE_ID
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_unload(migrated_entry.entry_id)


async def test_account_realtime_options_apply_to_all_p1(
    hass: HomeAssistant, fake_cloud
):
    seen, state = fake_cloud
    state["devices"].append(
        {"type": P1_DEVICE_TYPE, "device_id": OTHER.device_id, "name": "P1 boot"}
    )
    entry = await _setup_account(
        hass,
        state,
        {CONF_REALTIME: True, CONF_THREE_PHASES: False, CONF_REALTIME_INTERVAL: 7},
    )
    await _wait_for(lambda: len(seen["realtime"]) == 2)
    assert all(message["three_phases"] is False for message in seen["realtime"])
    assert all(
        coordinator.min_interval == 7
        for coordinator in entry.runtime_data.coordinators.values()
        if coordinator.device_type == P1_DEVICE_TYPE
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("busy_p1", [False, True])
async def test_acknowledged_subscription_without_state_reconnects(fake_cloud, busy_p1):
    seen, state = fake_cloud
    state["messages"] = {DEVICE_ID: STATE_MESSAGE, TMP_ID: TMP_MESSAGE}
    state["stream_p1"] = busy_p1
    quiet_device = TMP_ID if busy_p1 else DEVICE_ID
    state["ack_only"] = {quiet_device}
    connection = []
    p1_states = []
    subscriptions = {
        DEVICE_ID: StateSubscription(p1_states.append, 0.1, P1_DEVICE_TYPE)
    }
    if busy_p1:
        subscriptions[TMP_ID] = StateSubscription(
            lambda _doc: None, 0.2, TMP_DEVICE_TYPE
        )
    async with aiohttp.ClientSession() as session:
        client = HomeWizardCloudClient(session, "maurits@example.com", "secret")
        with (
            patch.object(hwc_api, "STALE_GRACE", 0.15),
            patch.object(hwc_api.random, "uniform", return_value=0),
        ):
            task = asyncio.create_task(
                client.run_state_stream(subscriptions, connection.append)
            )
            try:
                await _wait_for(lambda: seen["state_connections"] >= 2)
                first_socket = [sub["device"] for sub in seen["state_subscriptions"][0]]
                assert first_socket.count(quiet_device) == 2
                assert False in connection
                if busy_p1:
                    assert first_socket.count(DEVICE_ID) == 1
                    assert p1_states
            finally:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
