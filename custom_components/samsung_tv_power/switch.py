"""The TV as a switch: on, off, and its real power state.

The state is the TV's own power state, asked every half second. On sends the power key to a TV in standby, and Wake-on-LAN to a
TV that does not answer; off sends the power key to a TV that is on. Each only when the TV really is the other way round, so the
toggling power key never does the opposite. A command that comes while the other one is still under way waits for it to finish
first, so the last command always wins.

A TV takes some thirty seconds after waking before its API says "on". So after our own "on" the switch is on at once, and stays so
until the TV says it is on; when it has not said so after ON_TIME, the switch shows what the TV says again.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import SamsungTvPowerEntry
from .const import DOMAIN
from .tv import STATE_ON, STATE_STANDBY, SamsungTv, TvError

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = timedelta(milliseconds=500)

# A TV that was on and stops answering stays on this long; after that it is unknown, never off: that may be the network.
# A TV that was in standby and stops answering is off: it switches its network off some time after going to standby.
MISSING_GRACE = 10

# How long a TV may take to show that a command of ours worked: about 30 seconds after Wake-on-LAN.
ON_TIME = 45
OFF_TIME = 20


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    async_add_entities([TvPower(entry.unique_id or entry.entry_id, entry.title, entry.runtime_data)])


class TvPower(SwitchEntity):
    """On, off, or unknown when a TV that was on stops answering."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_icon = "mdi:television"

    def __init__(self, unique_id: str, title: str, tv: SamsungTv) -> None:
        self._tv = tv
        self._attr_unique_id = f"{unique_id}_power"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, unique_id)}, name=title, manufacturer="Samsung")
        self._power: str | None = None
        self._last_answer = 0.0
        self._polling = False
        self._command = asyncio.Lock()
        self._assumed_on_until = 0.0
        self._on_sent = 0.0

    @property
    def is_on(self) -> bool | None:
        return None if self._power is None else self._power == STATE_ON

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
        answer = await self._tv.power_state(timeout=1)
        before = self._power

        now = time.monotonic()

        if answer == STATE_ON:
            self._assumed_on_until = 0.0

        if answer is not None:
            self._last_answer = now

        if now < self._assumed_on_until:
            # Switched on by us, and still starting up.
            self._power = STATE_ON
        elif answer is not None:
            self._power = STATE_ON if answer == STATE_ON else STATE_STANDBY
        elif self._power != STATE_ON or self._last_answer < self._on_sent:
            # Not on before, or our "on" never came through: a TV that does not answer is off.
            self._power = STATE_STANDBY
        elif now - self._last_answer > MISSING_GRACE:
            self._power = None

        if self._power != before:
            self.async_write_ha_state()

        return answer

    async def _async_wait_for(self, wanted: str, seconds: float) -> bool:
        """Waits until the TV says it is on, or in standby."""
        deadline = time.monotonic() + seconds

        while time.monotonic() < deadline:
            if await self._tv.power_state(timeout=1) == wanted:
                return True

            await asyncio.sleep(0.25)

        return False

    async def async_turn_on(self, **kwargs: Any) -> None:
        async with self._command:
            answer = await self._async_refresh()

            if answer == STATE_ON:
                return

            if answer == STATE_STANDBY:
                # Just gone to standby, the TV still listens: the power key is the fastest way on, and safe now that it said standby.
                try:
                    await self._tv.send_key("KEY_POWER")
                except TvError:
                    await self.hass.async_add_executor_job(self._tv.wake)
            else:
                # Not answering: its network sleeps, and only Wake-on-LAN reaches it.
                await self.hass.async_add_executor_job(self._tv.wake)

            self._on_sent = time.monotonic()
            self._assumed_on_until = self._on_sent + ON_TIME
            self._power = STATE_ON
            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        async with self._command:
            if time.monotonic() < self._assumed_on_until:
                # Our "on" is still under way: the TV only takes the power key once it is on, so wait for that.
                self._assumed_on_until = 0.0

                if not await self._async_wait_for(STATE_ON, ON_TIME):
                    await self._async_refresh()

                    return

            # The power key toggles: only a TV that says it is on gets it, and only once.
            if await self._async_refresh() != STATE_ON:
                return

            try:
                await self._tv.send_key("KEY_POWER")
            except TvError as error:
                raise HomeAssistantError(f"TV could not be switched off: {error}. Add the integration again to allow it on the TV.") from error

            if not await self._async_wait_for(STATE_STANDBY, OFF_TIME):
                _LOGGER.warning("%s did not go off within %s seconds", self.entity_id, OFF_TIME)

            await self._async_refresh()
