"""What a TV last said, for when its state is not what the TV shows."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant

from . import SamsungTvPowerEntry
from .const import CONF_TOKEN


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: SamsungTvPowerEntry) -> dict[str, Any]:
    data = entry.runtime_data
    result: dict[str, Any] = {
        "entry": async_redact_data(dict(entry.data), {CONF_TOKEN, CONF_MAC}),
        "power": await data.tv.power_state(),
    }

    if (frame := data.frame) is not None:
        result["frame"] = {
            "ready": frame.ready,
            "art": frame.art,
            "current": frame.current.id if frame.current else None,
            "sources": [[source.id, source.title] for source in frame.sources],
            "last": frame.last,
        }

    return result
