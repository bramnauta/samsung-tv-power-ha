"""The TV as a switch: on, off, and its real power state.

The state is the TV's own power state, asked every half second. A command shows at once and is then carried out in the background,
until the TV says it worked or the time for it is over; after that the switch shows what the TV says again. A new command replaces
the one under way, so the last one always wins.

On is Wake-on-LAN, repeated until the TV says it is on: a TV that has just gone off misses the first ones, and a TV that is on
ignores them. Off is the power key, which toggles. So that key only goes out over a connection that is already open, right after the
TV said it is on. The connection is kept open while the TV is on, because making one can take long, and something else (the
receiver, over HDMI-CEC) may have switched the TV by then.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import SamsungTvPowerEntry
from .const import DOMAIN
from .tv import STATE_ON, STATE_STANDBY, SamsungTv, TvError, TvNotAllowed

_LOGGER = logging.getLogger(__name__)

POLL_INTERVAL = timedelta(milliseconds=500)

# A TV that was on and stops answering stays on this long; after that it is unknown, never off: that may be the network.
# A TV that was in standby and stops answering is off: it switches its network off some time after going to standby.
MISSING_GRACE = 10

# How long a command may take: a TV says "on" about 30 seconds after Wake-on-LAN, and the remote control may have to connect first.
ON_TIME = 60
OFF_TIME = 45

# How often Wake-on-LAN goes out until the TV is on.
WAKE_INTERVAL = 2

# A TV says "standby" within a second after the power key. Still on this long after it, the key was lost.
KEY_TIME = 6

# A receiver that goes off takes the TV along over HDMI-CEC within a second. The power key waits for that: sent to a TV that is just
# going off, it would switch it on again.
SETTLE_TIME = 2

# How long to wait before connecting the remote control again.
RECONNECT_TIME = 5


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    if entry.runtime_data.frame is None:
        async_add_entities([TvPower(entry.unique_id or entry.entry_id, entry.title, entry.runtime_data.tv)])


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
        # The command under way, and what the switch shows meanwhile.
        self._command: asyncio.Task | None = None
        self._wanted: str | None = None
        # An "on" of ours that the TV has not confirmed yet, and when the power key last went out to switch it off.
        self._starting_until = 0.0
        self._off_sent = float("-inf")
        self._remote: asyncio.Task | None = None
        self._not_allowed = False

    @property
    def is_on(self) -> bool | None:
        shown = self._wanted or self._power

        return None if shown is None else shown == STATE_ON

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL, cancel_on_shutdown=True))
        await self._async_poll()

    async def async_will_remove_from_hass(self) -> None:
        for task in (self._command, self._remote):
            if task is not None:
                task.cancel()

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
        before = self.is_on
        now = time.monotonic()

        if answer is not None:
            self._last_answer = now
            self._power = STATE_ON if answer == STATE_ON else STATE_STANDBY
        elif self._power != STATE_ON:
            # Not on before: a TV that does not answer is off.
            self._power = STATE_STANDBY
        elif now - self._last_answer > MISSING_GRACE:
            self._power = None

        self._keep_remote(answer)

        if self.is_on != before:
            self.async_write_ha_state()

        return answer

    def _keep_remote(self, answer: str | None) -> None:
        """The remote control is connected from the moment the TV is on until it no longer answers."""
        running = self._remote is not None and not self._remote.done()

        if self._power != STATE_ON:
            self._not_allowed = False

        if answer == STATE_ON and not running and not self._not_allowed:
            self._remote = self.hass.async_create_background_task(self._async_hold_remote(), f"{self.entity_id} remote control")
        elif running and answer is None and time.monotonic() - self._last_answer > MISSING_GRACE:
            self._remote.cancel()

    async def _async_hold_remote(self) -> None:
        try:
            await self._tv.hold_remote()
        except TvNotAllowed as error:
            # Not again until the TV has been off or must go off: every try puts the question back on its screen.
            self._not_allowed = True
            _LOGGER.warning("%s cannot be switched off: %s", self.entity_id, error)
        except TvError as error:
            _LOGGER.debug("%s: %s", self.entity_id, error)

        # Ends only after a pause; the next answer "on" then connects again.
        await asyncio.sleep(RECONNECT_TIME)

    def _start(self, wanted: str, command: Callable[[], Awaitable[bool]]) -> None:
        """Shows the command at once and carries it out in the background, instead of the one under way."""
        if self._command is not None:
            self._command.cancel()

        self._wanted = wanted
        self.async_write_ha_state()
        self._command = self.hass.async_create_background_task(self._async_run(wanted, command), f"{self.entity_id} {wanted}")

    async def _async_run(self, wanted: str, command: Callable[[], Awaitable[bool]]) -> None:
        task = asyncio.current_task()

        try:
            if not await command():
                _LOGGER.warning("%s did not go to %s", self.entity_id, wanted)
        finally:
            # Not when a newer command took over: what is shown is then that one's.
            if self._command is task:
                self._wanted = None
                self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        self._start(STATE_ON, self._async_switch_on)

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._not_allowed = False
        self._start(STATE_STANDBY, self._async_switch_off)

    async def _async_switch_on(self) -> bool:
        deadline = time.monotonic() + ON_TIME
        next_wake = 0.0

        while (now := time.monotonic()) < deadline:
            # Before asking the TV: one that sleeps takes a second not to answer.
            if self._power != STATE_ON and now >= next_wake:
                self._starting_until = now + ON_TIME
                next_wake = now + WAKE_INTERVAL
                await self.hass.async_add_executor_job(self._tv.wake)

            answer = await self._async_refresh()

            # Right after our power key the TV may still say "on" while it is going off.
            if answer == STATE_ON and now - self._off_sent > KEY_TIME:
                self._starting_until = 0.0

                return True

            await asyncio.sleep(0.25)

        self._starting_until = 0.0

        return False

    async def _async_switch_off(self) -> bool:
        # A TV that is still starting up only takes the power key once it is on, so that comes on top.
        started = time.monotonic()
        deadline = max(started, self._starting_until) + OFF_TIME
        key_sent = False

        while (now := time.monotonic()) < deadline:
            answer = await self._async_refresh()

            if answer == STATE_ON:
                self._starting_until = 0.0

                if key_sent and now - self._off_sent > KEY_TIME:
                    # Still on: the connection was dead without showing it. A new one is made by itself.
                    key_sent = False

                    if self._remote is not None:
                        self._remote.cancel()
                # Connecting happens in the background; meanwhile the TV is asked again every time, so the key never comes late.
                elif not key_sent and now - started >= SETTLE_TIME and now - self._off_sent > KEY_TIME and self._tv.remote_ready:
                    key_sent = True
                    self._off_sent = now

                    try:
                        await self._tv.send_key("KEY_POWER")
                    except TvError as error:
                        _LOGGER.debug("%s: %s", self.entity_id, error)
            elif now >= self._starting_until and (answer == STATE_STANDBY or self._power != STATE_ON):
                return True

            await asyncio.sleep(0.25)

        return False
