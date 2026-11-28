"""Config flow for HomeWizard Cloud."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .account import device_entry_data, migrated_device_ids
from .api import AuthenticationError, CannotConnect, async_validate
from .const import (
    CONF_DEVICE_ID,
    CONF_DEVICE_TYPE,
    CONF_DEVICE_TYPES,
    CONF_REALTIME,
    CONF_REALTIME_INTERVAL,
    CONF_THREE_PHASES,
    DEFAULT_REALTIME,
    DEFAULT_REALTIME_INTERVAL,
    DEFAULT_THREE_PHASES,
    DOMAIN,
    MAX_REALTIME_INTERVAL,
    MIN_REALTIME_INTERVAL,
)
from .protocol import P1_DEVICE_TYPE, CloudAccount

_LOGGER = logging.getLogger(__name__)

CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
        ),
        vol.Required(CONF_PASSWORD): TextSelector(
            TextSelectorConfig(
                type=TextSelectorType.PASSWORD, autocomplete="current-password"
            )
        ),
    }
)


class HomeWizardCloudConfigFlow(ConfigFlow, domain=DOMAIN):
    """Log in once for every supported device of an account."""

    VERSION = 2

    async def _validate(
        self, email: str, password: str
    ) -> tuple[CloudAccount | None, str | None]:
        try:
            account = await async_validate(
                async_get_clientsession(self.hass), email, password
            )
        except AuthenticationError:
            return None, "invalid_auth"
        except CannotConnect:
            return None, "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error while logging in to HomeWizard")
            return None, "unknown"
        return account, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the HomeWizard Energy account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            account, error = await self._validate(
                user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if error:
                errors["base"] = error
            else:
                assert account is not None
                await self.async_set_unique_id(account.account_uuid)
                self._abort_if_unique_id_configured()
                excluded = migrated_device_ids(self.hass, user_input[CONF_EMAIL])
                devices = [
                    device
                    for device in account.devices
                    if device.device_id not in excluded
                ]
                if not account.devices:
                    errors["base"] = "no_devices"
                elif not devices:
                    return self.async_abort(reason="already_configured")
                else:
                    return self.async_create_entry(
                        title=(
                            account.location_names[0]
                            if len(account.location_names) == 1
                            else account.name
                        ),
                        data={
                            CONF_EMAIL: user_input[CONF_EMAIL],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            **device_entry_data(devices),
                        },
                    )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Credentials stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the account again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            account, error = await self._validate(
                user_input[CONF_EMAIL], user_input[CONF_PASSWORD]
            )
            if error:
                errors["base"] = error
            else:
                assert account is not None
                if CONF_DEVICE_ID in entry.data:
                    if entry.data[CONF_DEVICE_ID] not in {
                        device.device_id for device in account.devices
                    }:
                        errors["base"] = "device_not_found"
                else:
                    await self.async_set_unique_id(account.account_uuid)
                    self._abort_if_unique_id_mismatch()
                if not errors:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_EMAIL: user_input[CONF_EMAIL],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                        },
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                CREDENTIALS_SCHEMA, user_input or {CONF_EMAIL: entry.data[CONF_EMAIL]}
            ),
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Offer options only for P1 meters."""
        if CONF_DEVICE_ID in config_entry.data:
            return (
                config_entry.data.get(CONF_DEVICE_TYPE, P1_DEVICE_TYPE)
                == P1_DEVICE_TYPE
            )
        return P1_DEVICE_TYPE in config_entry.data.get(CONF_DEVICE_TYPES, {}).values()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return HomeWizardCloudOptionsFlow()


class HomeWizardCloudOptionsFlow(OptionsFlow):
    """Realtime stream settings."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            user_input[CONF_REALTIME_INTERVAL] = int(user_input[CONF_REALTIME_INTERVAL])
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_REALTIME, default=options.get(CONF_REALTIME, DEFAULT_REALTIME)
                ): BooleanSelector(),
                vol.Required(
                    CONF_THREE_PHASES,
                    default=options.get(CONF_THREE_PHASES, DEFAULT_THREE_PHASES),
                ): BooleanSelector(),
                vol.Required(
                    CONF_REALTIME_INTERVAL,
                    default=options.get(
                        CONF_REALTIME_INTERVAL, DEFAULT_REALTIME_INTERVAL
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_REALTIME_INTERVAL,
                        max=MAX_REALTIME_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
