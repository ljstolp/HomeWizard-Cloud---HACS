"""Read supported HomeWizard devices through their account's cloud streams.

Use the official HomeWizard integration for P1 meters with a reachable local API.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .account import HomeWizardCloudAccount
from .api import HomeWizardCloudClient
from .const import CONF_DEVICE_ID, CONF_DEVICE_IDS, DOMAIN
from .coordinator import HomeWizardCloudConfigEntry

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(
    hass: HomeAssistant, entry: HomeWizardCloudConfigEntry
) -> bool:
    """Set up the devices of one HomeWizard account."""
    client = HomeWizardCloudClient(
        async_get_clientsession(hass), entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
    )
    account = HomeWizardCloudAccount(hass, entry, client)
    await account.async_setup()
    entry.runtime_data = account

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: HomeWizardCloudConfigEntry
) -> bool:
    """Unload a config entry and stop its streams."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_shutdown()
    return unloaded


async def _async_reload_entry(
    hass: HomeAssistant, entry: HomeWizardCloudConfigEntry
) -> None:
    """Reload when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(
    hass: HomeAssistant, entry: HomeWizardCloudConfigEntry
) -> bool:
    """Keep the device scope, identity and options of a version-1 entry."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_DEVICE_IDS: [entry.data[CONF_DEVICE_ID]]},
            version=2,
        )
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HomeWizardCloudConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow removal only when the loaded account no longer lists the device."""
    if entry.state is not ConfigEntryState.LOADED:
        return False
    return not any(
        domain == DOMAIN and device_id in entry.runtime_data.listed_device_ids
        for domain, device_id in device_entry.identifiers
    )
