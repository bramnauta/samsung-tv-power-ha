"""Samsung TV Power: switches a Samsung TV over the local network, with a state that comes from the TV itself.

Most TVs get a switch: on with Wake-on-LAN, off with the power key, and the power state from the TV's own API. That key toggles, so it
is only sent to a TV that has just said it is on; Wake-on-LAN does nothing to a TV that is on.

The Frame gets a media player instead: off, art, or the input it shows, and commands that only count when the TV confirms them.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_MAC, CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_KIND, CONF_SOURCES, CONF_TOKEN, DOMAIN, KIND_FRAME
from .frame import FrameTv, IpControl, Source
from .tv import SamsungTv

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [Platform.MEDIA_PLAYER, Platform.SWITCH]


@dataclass
class TvData:
    """One TV; the last two only for a Frame."""

    tv: SamsungTv
    frame: FrameTv | None = None
    control: IpControl | None = None


type SamsungTvPowerEntry = ConfigEntry[TvData]


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry) -> bool:
    """Set up one TV."""
    session = async_get_clientsession(hass, verify_ssl=False)
    host, token = entry.data[CONF_HOST], entry.data[CONF_TOKEN]

    if entry.data.get(CONF_KIND) == KIND_FRAME:
        # The token is the one of IP Control; the remote control is not used.
        tv = SamsungTv(session, host, entry.data[CONF_MAC], entry.data[CONF_NAME])
        sources = tuple(Source(source_id, title) for source_id, title in entry.data.get(CONF_SOURCES, []))
        entry.runtime_data = TvData(tv, FrameTv(session, tv, sources), IpControl(session, host, token))
    else:
        tv = SamsungTv(session, host, entry.data[CONF_MAC], entry.data[CONF_NAME], token)
        tv.on_token = lambda new: hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: new})
        entry.runtime_data = TvData(tv)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry) -> bool:
    """Unload one TV."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
