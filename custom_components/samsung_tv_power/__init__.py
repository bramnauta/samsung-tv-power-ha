"""Samsung TV Power: on with Wake-on-LAN, off with the power key, and the power state from the TV's own API. Nothing else.

The power key toggles, so it is only sent to a TV that has just said it is on; Wake-on-LAN does nothing to a TV that is on.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_TOKEN, DOMAIN
from .tv import SamsungTv

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [Platform.SWITCH]

type SamsungTvPowerEntry = ConfigEntry[SamsungTv]


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry) -> bool:
    """Set up one TV."""
    entry.runtime_data = SamsungTv(
        async_get_clientsession(hass, verify_ssl=False),
        entry.data[CONF_HOST],
        entry.data[CONF_MAC],
        entry.data[CONF_NAME],
        entry.data[CONF_TOKEN],
    )
    entry.runtime_data.on_token = lambda token: hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry) -> bool:
    """Unload one TV."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
