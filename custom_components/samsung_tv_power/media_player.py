"""The Frame as a media player: off, art, an input, or something else on the TV, and only what the TV itself says.

- off: it sleeps. After a while without movement a Frame leaves the network until there is movement again.
- idle: it shows art.
- on: it shows something; the source is the input, or none for an app or a menu of the TV.
- unknown: it was showing something and stopped answering, or it does not tell what it shows.

"Off" means art, as on the remote of the TV. A command is done when the TV says so; until then it is repeated, and when its time is
over it fails with an error. Every command can be repeated without harm. A new command replaces the one under way.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
import logging
import time

from homeassistant.components.media_player import MediaPlayerDeviceClass, MediaPlayerEntity, MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval

from . import SamsungTvPowerEntry
from .const import CONF_SOURCES, DOMAIN
from .frame import HDMI_PREFIX, FrameTv, IpControl
from .tv import STATE_ON, TvError, TvNotAllowed

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

POLL_INTERVAL = timedelta(seconds=1)
VOLUME_INTERVAL = 5

# A Frame that stops answering while it shows something keeps its state this long.
MISSING_GRACE = 10

# A Frame that is on but does not say what it shows is unknown after this long. Longer than MISSING_GRACE: going to sleep comes first.
SILENT_GRACE = 20

# Between two inputs there is a moment without one; only after this long it is something else.
BETWEEN_TIME = 2.5

# How long a command may take. A Frame that sleeps has to start first.
COMMAND_TIME = 20
WAKE_TIME = 90

WAKE_INTERVAL = 2
POWER_ON_INTERVAL = 5
REPEAT_INTERVAL = 4

# A Frame that wakes can still go to art by itself: what was asked has to stay for a moment.
CONFIRM_TIME = 2

DEFAULT_INPUT = f"{HDMI_PREFIX}HDMI1"

OFF = "off"
ART = "art"
OTHER = "other"
UNKNOWN = None


async def async_setup_entry(hass: HomeAssistant, entry: SamsungTvPowerEntry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    data = entry.runtime_data

    if data.frame is not None and data.control is not None:
        async_add_entities([FramePlayer(entry, data.frame, data.control, hass.config.language)])


class FramePlayer(MediaPlayerEntity):
    """What the Frame shows."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_device_class = MediaPlayerDeviceClass.TV
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
    )

    def __init__(self, entry: SamsungTvPowerEntry, frame: FrameTv, control: IpControl, language: str) -> None:
        unique_id = entry.unique_id or entry.entry_id
        self._entry = entry
        self._frame = frame
        self._control = control
        dutch = language.startswith("nl")
        self._art_title = "Kunst" if dutch else "Art"
        self._other_title = "Iets anders op de tv" if dutch else "Something else on the TV"
        self._attr_unique_id = f"{unique_id}_player"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, unique_id)}, name=entry.title, manufacturer="Samsung", model="The Frame")
        # What it shows: OFF, ART, OTHER, the id of an input, or UNKNOWN.
        self._shows: str | None = UNKNOWN
        self._power: str | None = None
        self._started = False
        self._last_answer = 0.0
        self._without_input_since: float | None = None
        self._polling = False
        self._written = False
        self._listed = self.source_list
        # The number of the last command, and whether none is under way.
        self._command = 0
        self._command_done = True
        self._attr_volume_level = None
        self._attr_is_volume_muted = None
        self._volume_task: asyncio.Task | None = None
        self._volume_at = float("-inf")
        self._control_allowed = True

    # What Home Assistant shows.

    @property
    def state(self) -> MediaPlayerState | None:
        if self._shows is UNKNOWN:
            return None

        return {OFF: MediaPlayerState.OFF, ART: MediaPlayerState.IDLE}.get(self._shows, MediaPlayerState.ON)

    @property
    def source_list(self) -> list[str]:
        return [source.title for source in self._frame.sources] + [self._art_title]

    @property
    def source(self) -> str | None:
        if self._shows == ART:
            return self._art_title

        return next((source.title for source in self._frame.sources if source.id == self._shows), None)

    @property
    def media_title(self) -> str | None:
        return self._other_title if self._shows == OTHER else self.source

    # What the TV says.

    async def async_added_to_hass(self) -> None:
        self._frame.on_change = self._update
        self.async_on_remove(async_track_time_interval(self.hass, self._async_poll, POLL_INTERVAL, cancel_on_shutdown=True))
        await self._async_poll()

    async def async_will_remove_from_hass(self) -> None:
        self._command += 1
        self._frame.on_change = lambda: None
        self._frame.stop()

        if self._volume_task is not None:
            self._volume_task.cancel()

    async def _async_poll(self, _now=None) -> None:
        if self._polling:
            return

        self._polling = True

        try:
            answer = await self._frame.tv.power_state(timeout=2)
            now = time.monotonic()

            if answer is not None:
                self._last_answer = now
                self._power = answer
            elif not self._started:
                # Never answered since Home Assistant started: it sleeps.
                self._power = OFF
            elif now - self._last_answer > MISSING_GRACE:
                # A Frame leaves the network from art when it goes to sleep. Anything else may be the network.
                self._power = OFF if self._shows in (OFF, ART) else UNKNOWN

            self._started = True

            if self._power == STATE_ON:
                self._frame.start(lambda coroutine, name: self.hass.async_create_background_task(coroutine, f"{self.entity_id} {name}"))
            else:
                self._frame.stop()

            self._update()

            if self.state == MediaPlayerState.ON and self._control_allowed and now - self._volume_at > VOLUME_INTERVAL:
                self._read_volume()
        finally:
            self._polling = False

    def _find_out(self) -> str | None:
        """What it shows now, or the same as before while that is being found out."""
        if self._power is UNKNOWN:
            return UNKNOWN

        if self._power != STATE_ON:
            return OFF

        frame = self._frame

        if frame.current is not None:
            self._without_input_since = None

            return frame.current.id

        if frame.art:
            self._without_input_since = None

            return ART

        now = time.monotonic()

        if self._without_input_since is None:
            self._without_input_since = now

        waited = now - self._without_input_since

        if frame.ready and frame.art is False:
            return OTHER if waited > BETWEEN_TIME else self._shows

        # It is on, but does not say what it shows (yet).
        return UNKNOWN if waited > SILENT_GRACE else self._shows

    @callback
    def _update(self) -> None:
        before = (self._shows, self._listed)
        self._listed = self.source_list
        self._shows = self._find_out()

        if before[1] != self.source_list:
            # Kept for after a restart: in art mode the TV does not list them.
            self.hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, CONF_SOURCES: [[source.id, source.title] for source in self._frame.sources]}
            )

        if before[1] != self.source_list or before[0] != self._shows or not self._written:
            self._written = True
            self.async_write_ha_state()

    # Commands.

    async def async_turn_on(self) -> None:
        """To its first HDMI input, unless it shows something already."""
        if self.state == MediaPlayerState.ON and self._command_done:
            return

        first = next((source.id for source in self._frame.sources if source.id.startswith(HDMI_PREFIX)), DEFAULT_INPUT)
        await self._async_show(first)

    async def async_turn_off(self) -> None:
        """To art; a Frame that sleeps is left asleep."""
        if self._shows in (OFF, ART) and self._command_done:
            return

        await self._async_show(ART)

    async def async_select_source(self, source: str) -> None:
        if source == self._art_title:
            await self._async_show(ART)

            return

        source_id = next((known.id for known in self._frame.sources if known.title.casefold() == source.casefold()), None)

        if source_id is None:
            raise HomeAssistantError(f"{self.entity_id} has no source {source}")

        await self._async_show(source_id)

    async def _async_show(self, wanted: str) -> None:
        """Wakes the Frame when it sleeps, switches it, and returns when the TV says it shows what was asked."""
        self._command += 1
        command = self._command
        self._command_done = False
        send: Callable[[], Awaitable[None]] = self._frame.show_art if wanted == ART else lambda: self._frame.select(wanted)
        started = time.monotonic()
        deadline = started + (COMMAND_TIME if self._power == STATE_ON else WAKE_TIME)
        next_wake = next_power_on = next_send = 0.0
        shown_since: float | None = None

        try:
            while (now := time.monotonic()) < deadline:
                if self._power != STATE_ON:
                    shown_since = None

                    if now >= next_wake:
                        next_wake = now + WAKE_INTERVAL
                        await self.hass.async_add_executor_job(self._frame.tv.wake)

                    # In standby it stays on the network for a while, and ignores Wake-on-LAN.
                    if self._power not in (OFF, UNKNOWN) and self._control_allowed and now >= next_power_on:
                        next_power_on = now + POWER_ON_INTERVAL
                        await self._async_power_on()
                elif self._shows == wanted:
                    shown_since = shown_since or now

                    if now - shown_since >= CONFIRM_TIME:
                        return
                else:
                    shown_since = None

                    if now >= next_send:
                        try:
                            await send()
                            next_send = now + REPEAT_INTERVAL
                        except TvError as error:
                            # Its channels open a moment after the TV says it is on.
                            _LOGGER.debug("%s: %s", self.entity_id, error)

                await asyncio.sleep(0.25)

                if command != self._command:
                    # A newer command took over.
                    return
        finally:
            if command == self._command:
                self._command_done = True

        raise HomeAssistantError(f"{self.entity_id} did not do it: the TV does not say it shows {wanted}")

    async def _async_power_on(self) -> None:
        try:
            await self._control.power_on()
        except TvNotAllowed as error:
            self._not_allowed(error)
        except TvError as error:
            _LOGGER.debug("%s: %s", self.entity_id, error)

    # The volume.

    def _read_volume(self) -> None:
        if self._volume_task is None or self._volume_task.done():
            self._volume_at = time.monotonic()
            self._volume_task = self.hass.async_create_background_task(self._async_read_volume(), f"{self.entity_id} volume")

    async def _async_read_volume(self) -> None:
        try:
            volume, muted = await self._control.volume()
        except TvNotAllowed as error:
            self._not_allowed(error)

            return
        except TvError as error:
            _LOGGER.debug("%s: %s", self.entity_id, error)

            return

        level = None if volume is None else volume / 100

        if (level, muted) != (self._attr_volume_level, self._attr_is_volume_muted):
            self._attr_volume_level = level
            self._attr_is_volume_muted = muted
            self.async_write_ha_state()

    @callback
    def _not_allowed(self, error: TvError) -> None:
        self._control_allowed = False
        _LOGGER.warning("IP Control of %s cannot be used: %s", self.entity_id, error)
        self._entry.async_start_reauth(self.hass)

    async def _async_volume_command(self, command: Callable[[], Awaitable[None]]) -> None:
        try:
            await command()
            await self._async_read_volume()
        except TvNotAllowed as error:
            self._not_allowed(error)

            raise HomeAssistantError(str(error)) from error
        except TvError as error:
            raise HomeAssistantError(str(error)) from error

    async def async_set_volume_level(self, volume: float) -> None:
        await self._async_volume_command(lambda: self._control.set_volume(round(volume * 100)))

    async def async_mute_volume(self, mute: bool) -> None:
        await self._async_volume_command(lambda: self._control.mute(mute))

    async def async_volume_up(self) -> None:
        await self._async_step(1)

    async def async_volume_down(self) -> None:
        await self._async_step(-1)

    async def _async_step(self, step: int) -> None:
        async def change() -> None:
            # From what the TV says now: its own remote may have changed it since.
            volume, _ = await self._control.volume()

            if volume is None:
                raise TvError("The TV does not say its volume")

            await self._control.set_volume(volume + step)

        await self._async_volume_command(change)
