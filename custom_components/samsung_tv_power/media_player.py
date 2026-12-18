"""The TV as a media player that can only go on and off.

The state is the TV's own power state, asked every second. On sends Wake-on-LAN and off the power key, each only when the TV
really is the other way round, so neither ever does the opposite. A command that comes while the other one is still under way
waits for it to finish first, so the last command always wins.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import time

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import SamsungTvPowerEntry
from .const import DOMAIN
from .tv import STATE_ON, STATE_STANDBY, SamsungTv, TvError

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = timedelta(seconds=1)

# A TV that was on and stops answering keeps "on" this long; after that it is unknown, never off: that may be the network.
# A TV that was in standby and stops answering is off: it switches its network off some time after going to standby.
MISSING_GRACE = 10

# How long a TV may take to show that a command of ours worked.
COMMAND_TIME = 20


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    async_add_entities([TvPower(entry.unique_id or entry.entry_id, entry.title, entry.runtime_data)])


class TvPower(MediaPlayerEntity):
    """On, off, or unknown when a TV that was on stops answering."""

    _attr_has_entity_name = True
    _attr_name = "Aan/uit"
    _attr_should_poll = False
    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_supported_features = MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.TURN_OFF

    def __init__(self, unique_id: str, title: str, tv: SamsungTv) -> None:
        self._tv = tv
        self._attr_unique_id = unique_id
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, unique_id)}, name=title, manufacturer="Samsung")
        self._power: str | None = None
        self._last_answer = 0.0
        self._polling = False
        self._command = asyncio.Lock()

    @property
    def state(self) -> MediaPlayerState | None:
        if self._power == STATE_ON:
            return MediaPlayerState.ON

        if self._power is not None:
            return MediaPlayerState.OFF

        return None

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL, cancel_on_shutdown=True))
        await self._async_poll()

    async def _async_poll(self, _now=None) -> None:
        if self._polling:
            return

        self._polling = True

        try:
            await self._async_refresh()
        finally:
            self._polling = False

    async def _async_refresh(self) -> str | None:
        """Asks the TV now; returns what it said (None when it did not answer)."""
        answer = await self._tv.power_state()
        before = self._power

        if answer is not None:
            self._last_answer = time.monotonic()
            self._power = STATE_ON if answer == STATE_ON else STATE_STANDBY
        elif self._power != STATE_ON:
            self._power = STATE_STANDBY
        elif time.monotonic() - self._last_answer > MISSING_GRACE:
            self._power = None

        if self._power != before:
            self.async_write_ha_state()

        return answer

    async def _async_wait_for(self, wanted: str) -> bool:
        """Waits until the TV says it is on, or in standby."""
        deadline = time.monotonic() + COMMAND_TIME

        while time.monotonic() < deadline:
            if await self._async_refresh() == wanted:
                return True

            await asyncio.sleep(0.5)

        return False

    async def async_turn_on(self) -> None:
        async with self._command:
            if await self._async_refresh() == STATE_ON:
                return

            # Wake-on-LAN only wakes; to a TV that is on (or already coming on) it does nothing.
            await self.hass.async_add_executor_job(self._tv.wake)

            if not await self._async_wait_for(STATE_ON):
                _LOGGER.warning("%s did not come on within %s seconds", self.entity_id, COMMAND_TIME)

    async def async_turn_off(self) -> None:
        async with self._command:
            # The power key toggles: only a TV that says it is on gets it, and only once.
            if await self._async_refresh() != STATE_ON:
                return

            try:
                await self._tv.send_key("KEY_POWER")
            except TvError as error:
                raise HomeAssistantError(f"TV could not be switched off: {error}. Add the integration again to allow it on the TV.") from error

            if not await self._async_wait_for(STATE_STANDBY):
                _LOGGER.warning("%s did not go off within %s seconds", self.entity_id, COMMAND_TIME)
