"""Config flow for WaterGuru."""
from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN
from .waterguru import WaterGuru, WaterGuruApiError, WaterGuruAuthError

_LOGGER = logging.getLogger(__name__)

WATERGURU_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)

REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


class WaterguruConfigFlow(ConfigFlow, domain=DOMAIN):
    """Config Waterguru config entry."""

    VERSION = 1

    DOMAIN = DOMAIN

    async def _async_validate(self, username: str, password: str) -> dict[str, str]:
        """Try to log in and fetch data, returning any form errors."""
        waterguru = WaterGuru(
            username=username,
            password=password,
            session=async_get_clientsession(self.hass),
        )
        try:
            await waterguru.get()
        except WaterGuruAuthError:
            return {"base": "invalid_auth"}
        except WaterGuruApiError:
            return {"base": "cannot_connect"}
        return {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get configuration from the user."""
        errors = {}
        if user_input:
            if user_input[CONF_USERNAME] is not None:
                user_input[CONF_USERNAME] = user_input[CONF_USERNAME].lower()

            self._async_abort_entries_match({CONF_USERNAME: user_input[CONF_USERNAME]})

            errors = await self._async_validate(
                user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
            if not errors:
                await self.async_set_unique_id(user_input[CONF_USERNAME])
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=f"WaterGuru: {user_input[CONF_USERNAME]}",
                    data=user_input,
                )

        return self.async_show_form(
            step_id="user",
            data_schema=WATERGURU_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication after WaterGuru rejected the stored password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()
        username = reauth_entry.data[CONF_USERNAME]

        if user_input is not None:
            errors = await self._async_validate(username, user_input[CONF_PASSWORD])
            if not errors:
                return self.async_update_reload_and_abort(
                    reauth_entry,
                    data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            description_placeholders={"username": username},
            errors=errors,
        )
