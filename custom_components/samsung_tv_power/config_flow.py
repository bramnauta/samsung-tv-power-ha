"""Adding a TV: its address, then allowing Home Assistant on the TV's screen."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_TOKEN, DOMAIN
from .tv import SamsungTv, TvError

CLIENT_NAME = "Home Assistant TV Power"


class SamsungTvPowerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Address and name first, then the question on the TV."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}
        self._title = ""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            tv = SamsungTv(async_get_clientsession(self.hass, verify_ssl=False), user_input[CONF_HOST], "", CLIENT_NAME)

            try:
                info = await tv.info()
            except TvError:
                errors["base"] = "cannot_connect"
            else:
                mac = (user_input.get(CONF_MAC) or info.get("wifiMac") or "").lower()

                if not mac:
                    errors[CONF_MAC] = "no_mac"
                else:
                    await self.async_set_unique_id((info.get("udn") or mac).removeprefix("uuid:"))
                    self._abort_if_unique_id_configured(updates={CONF_HOST: user_input[CONF_HOST], CONF_MAC: mac})
                    self._title = user_input[CONF_NAME]
                    self._data = {CONF_HOST: user_input[CONF_HOST], CONF_MAC: mac, CONF_NAME: CLIENT_NAME}

                    return await self.async_step_pair()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({
                    vol.Required(CONF_HOST): str,
                    vol.Required(CONF_NAME): str,
                    vol.Optional(CONF_MAC): str,
                }),
                user_input or {CONF_NAME: "TV Woonkamer"},
            ),
            errors=errors,
        )

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The TV must be on: it asks on its screen whether to allow Home Assistant."""
        errors: dict[str, str] = {}

        if user_input is not None:
            tv = SamsungTv(async_get_clientsession(self.hass, verify_ssl=False), self._data[CONF_HOST], self._data[CONF_MAC], CLIENT_NAME)

            try:
                token = await tv.pair()
            except TvError:
                errors["base"] = "not_allowed"
            else:
                return self.async_create_entry(title=self._title, data={**self._data, CONF_TOKEN: token})

        return self.async_show_form(step_id="pair", errors=errors)
