"""Talks to a Samsung The Frame over the local network: what it shows, its input, art mode and its volume.

Three channels of the TV itself, none of which needs the Samsung cloud:

- the quick settings (websocket, port 8002) list the inputs, say which one is on screen, and switch to one;
- the art channel (websocket, port 8002) says whether art is shown, pushes changes, and switches to art;
- IP Control (JSON-RPC, port 1516) has the volume, and switches on a TV that is in standby but still on the network, which ignores
  Wake-on-LAN. It needs a token, which the TV hands after a question on its screen.

The websockets need no token, but the TV only lets clients in from its own subnet. IP Control could switch art mode as well; that is
left alone on purpose, because it is known to break art mode on some firmware.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass
import json
import logging
import ssl
import time
from typing import Any
import uuid

import aiohttp

from .tv import SamsungTv, TvError, TvNotAllowed

_LOGGER = logging.getLogger(__name__)

CHANNEL_URL = "wss://{host}:8002/api/v2/channels/{channel}?name={name}"
CONTROL_URL = "https://{host}:1516/"

SOURCES_CHANNEL = "com.samsung.tv.mobilebff"
SOURCES_EVENT = "/sec/tv/appdata/mobilebff"
ART_CHANNEL = "com.samsung.art-app"
ART_EVENT = "art_app_request"

SOURCE_PREFIXES = ("s/source.layer.hdmi@", "s/source.layer.tv@")
HDMI_PREFIX = SOURCE_PREFIXES[0]

# How often the inputs are asked, and art mode (which is pushed as well) while an input is on screen or art is shown.
SOURCES_INTERVAL = 1
ART_INTERVAL = 30

# A channel that says nothing for this long is dead, whatever the socket says.
SILENCE_TIME = 10

# Right after the TV says it shows art, its list can still name the input from before.
ART_SETTLE_TIME = 3

CONNECT_TIME = 10
RECONNECT_TIME = 3

# A TV that refuses is not asked again every few seconds: it may be putting a question on its screen each time.
REFUSED_TIME = 60


@dataclass(frozen=True)
class Source:
    """An input as the TV lists it, with the name it has on the TV."""

    id: str
    title: str


def parse_sources(response: Any) -> tuple[tuple[Source, ...], Source | None] | None:
    """The inputs and the one on screen (None: art, an app or a menu). DLNA servers are in the list too; those are no inputs."""
    if not isinstance(response, list):
        return None

    sources = []
    current = None

    for item in response:
        source_id = item.get("sourceId") if isinstance(item, dict) else None

        if not isinstance(source_id, str) or not source_id.startswith(SOURCE_PREFIXES):
            continue

        title = item.get("title")
        source = Source(source_id, title.strip() if isinstance(title, str) and title.strip() else source_id.rpartition("@")[2])
        sources.append(source)

        if str(item.get("currentSource")).lower() == "true":
            current = source

    return tuple(sources), current


def parse_art(data: dict) -> bool | None:
    """Whether art is shown, from an answer or a pushed change; None when the message is about something else."""
    value = {"art_mode_changed": data.get("status"), "get_artmode_status": data.get("value")}.get(data.get("event"))

    return {"on": True, "off": False}.get(value) if isinstance(value, str) else None


class FrameTv:
    """One Frame. Keeps its channels open while the TV is on and tells its listener about every change."""

    def __init__(self, session: aiohttp.ClientSession, tv: SamsungTv, sources: tuple[Source, ...] = ()) -> None:
        self._session = session
        self.tv = tv
        self.on_change: Callable[[], None] = lambda: None
        self.sources = sources
        # What the TV last said: art or not (None: not known), and the input on screen.
        self.art: bool | None = None
        self.current: Source | None = None
        self._sources_at: float | None = None
        self._art_asked_at = float("-inf")
        self._art_since = float("-inf")
        self._sockets: dict[str, aiohttp.ClientWebSocketResponse] = {}
        self._tasks: list[asyncio.Task] = []
        # The last messages, for the diagnostics.
        self.last: dict[str, Any] = {}

    @property
    def ready(self) -> bool:
        """Whether the TV answers about its inputs now."""
        return SOURCES_CHANNEL in self._sockets and self._sources_at is not None and time.monotonic() - self._sources_at < SILENCE_TIME

    def start(self, create_task: Callable[..., asyncio.Task]) -> None:
        if not self._tasks:
            self._tasks = [
                create_task(self._keep(SOURCES_CHANNEL, self._ask_sources, self._handle_sources), "Frame inputs"),
                create_task(self._keep(ART_CHANNEL, self._ask_art, self._handle_art), "Frame art mode"),
            ]

    def stop(self) -> None:
        """Closes the channels and forgets what the TV said: a TV that is off shows nothing."""
        for task in self._tasks:
            task.cancel()

        self._tasks = []
        self._sockets = {}
        self._forget()

    def _forget(self) -> None:
        self.art = None
        self.current = None
        self._sources_at = None

    async def select(self, source_id: str) -> None:
        """Puts an input on screen; also straight from art."""
        await self._emit_sources("launch.extsource", {"requestId": source_id})

    async def show_art(self) -> None:
        """
        Switches to art. There is no counterpart: the "off" of this channel ends on a settings page of art mode, so selecting an
        input is the way out.
        """
        await self._emit_art("set_artmode_status", value="on")

    async def _keep(self, channel: str, ask: Callable, handle: Callable[[dict], None]) -> None:
        while True:
            pause = RECONNECT_TIME

            try:
                await self._session_once(channel, ask, handle)
            except TvNotAllowed as error:
                pause = REFUSED_TIME
                self.last[f"{channel} error"] = repr(error)
                _LOGGER.warning("%s refuses %s; is Home Assistant in the same subnet?", self.tv.host, channel)
            except (TvError, aiohttp.ClientError, OSError, TimeoutError) as error:
                self.last[f"{channel} error"] = repr(error)
                _LOGGER.debug("%s of %s: %r", channel, self.tv.host, error)
            finally:
                # A newer task may have its own socket by now; that one is not ours to remove.
                if asyncio.current_task() in self._tasks:
                    self._sockets.pop(channel, None)

                    if channel == SOURCES_CHANNEL:
                        self._forget()
                        self.on_change()

            await asyncio.sleep(pause)

    async def _session_once(self, channel: str, ask: Callable, handle: Callable[[dict], None]) -> None:
        name = base64.urlsafe_b64encode(self.tv.name.encode()).decode()
        url = CHANNEL_URL.format(host=self.tv.host, channel=channel, name=name)

        async with asyncio.timeout(CONNECT_TIME):
            socket = await self._session.ws_connect(url, ssl=False, heartbeat=20)

        try:
            await self.tv.wait_connected(socket, CONNECT_TIME)
            self._sockets[channel] = socket
            self._art_asked_at = float("-inf")
            asking = asyncio.ensure_future(self._ask_forever(ask))

            try:
                while True:
                    message = await socket.receive(timeout=ART_INTERVAL + SILENCE_TIME if channel == ART_CHANNEL else SILENCE_TIME)

                    if message.type != aiohttp.WSMsgType.TEXT:
                        return

                    if (data := _inner(message.data)) is not None:
                        self.last[f"{channel} {data.get('id') or data.get('event')}"] = data
                        handle(data)
            finally:
                asking.cancel()
        finally:
            await socket.close()

    @staticmethod
    async def _ask_forever(ask: Callable) -> None:
        try:
            while True:
                await asyncio.sleep(await ask())
        except (TvError, aiohttp.ClientError, OSError):
            # The reading side sees the same and connects again.
            pass

    async def _ask_sources(self) -> float:
        await self._emit_sources("get.extsources")

        return SOURCES_INTERVAL

    async def _ask_art(self) -> float:
        # Without an input on screen it matters whether that is art; otherwise the TV tells changes itself.
        if not (self.current is not None or self.art) or time.monotonic() - self._art_asked_at >= ART_INTERVAL:
            self._art_asked_at = time.monotonic()
            await self._emit_art("get_artmode_status")

        return SOURCES_INTERVAL

    def _handle_sources(self, data: dict) -> None:
        if data.get("id") != "get.extsources" or (parsed := parse_sources(data.get("response"))) is None:
            return

        self._sources_at = time.monotonic()
        before = (self.sources, self.current, self.art)
        sources, current = parsed

        # In art mode the list is empty; the inputs are still there.
        if sources:
            self.sources = sources

        if current is not None and self.art and time.monotonic() - self._art_since < ART_SETTLE_TIME:
            current = None

        self.current = current

        if current is not None:
            # An input on screen is no art, also when that news has not come yet.
            self.art = False

        if before != (self.sources, self.current, self.art):
            self.on_change()

    def _handle_art(self, data: dict) -> None:
        art = parse_art(data)

        if art is None or art == self.art:
            return

        self.art = art

        if art:
            self.current = None
            self._art_since = time.monotonic()

        self.on_change()

    async def _emit_sources(self, request: str, params: dict | None = None) -> None:
        await self._emit(SOURCES_CHANNEL, SOURCES_EVENT, {"version": "0.2", "id": request, "seqId": uuid.uuid4().hex, "params": params or {}})

    async def _emit_art(self, request: str, **params: str) -> None:
        request_id = str(uuid.uuid4())
        await self._emit(ART_CHANNEL, ART_EVENT, {"request": request, **params, "id": request_id, "request_id": request_id})

    async def _emit(self, channel: str, event: str, data: dict) -> None:
        if (socket := self._sockets.get(channel)) is None or socket.closed:
            raise TvError(f"{channel} is not connected")

        try:
            await socket.send_str(json.dumps({
                "method": "ms.channel.emit",
                "params": {"event": event, "to": "host", "data": json.dumps(data)},
            }))
        except (aiohttp.ClientError, OSError) as error:
            raise TvError(f"Not sent: {error}") from error


def _inner(text: str) -> dict | None:
    """The message inside a channel message; it comes as text."""
    try:
        data = json.loads(text).get("data")
        data = json.loads(data) if isinstance(data, str) else data
    except (ValueError, AttributeError):
        return None

    return data if isinstance(data, dict) else None


class IpControl:
    """Power on and the volume, over the JSON-RPC service of the TV. "IP Remote" has to be on in the network settings of the TV."""

    def __init__(self, session: aiohttp.ClientSession, host: str, token: str | None = None) -> None:
        self._session = session
        self._host = host
        self._token = token
        # Its certificate is its own, and older than what OpenSSL accepts by default.
        self._ssl: ssl.SSLContext | None = None

    async def pair(self) -> str:
        """The TV asks on screen whether to allow this; it has to show a normal picture, no art."""
        token = (await self._call("createAccessToken", None, timeout=75)).get("AccessToken")

        if not token:
            raise TvError("The TV gave no token")

        self._token = token

        return token

    async def power_on(self) -> None:
        """On, also when it is on already: this is no toggle."""
        await self._call("powerControl", {"power": "powerOn"})

    async def volume(self) -> tuple[int | None, bool | None]:
        """The volume (0-100) and whether it is muted."""
        states = await self._call("getTVStates", {})
        volume = states.get("volume")

        try:
            volume = int(volume)
        except (TypeError, ValueError):
            volume = None

        return volume, {"muteOn": True, "muteOff": False}.get(states.get("mute"))

    async def set_volume(self, volume: int) -> None:
        await self._call("directVolumeControl", {"volume": max(0, min(100, volume))})

    async def mute(self, mute: bool) -> None:
        await self._call("muteControl", {"mute": "muteOn" if mute else "muteOff"})

    async def _call(self, method: str, params: dict | None, timeout: float = 5) -> dict:
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}

        if params is not None:
            body["params"] = {"AccessToken": self._token, **params}

        if self._ssl is None:
            self._ssl = await asyncio.get_running_loop().run_in_executor(None, _control_ssl)

        try:
            # The TV refuses requests with headers it does not expect.
            async with self._session.post(
                CONTROL_URL.format(host=self._host),
                data=json.dumps(body).encode(),
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                skip_auto_headers=("User-Agent", "Accept-Encoding"),
                ssl=self._ssl,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                answer = await response.json(content_type=None)
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as error:
            raise TvError(f"No answer from IP Control: {error!r}") from error

        if not isinstance(answer, dict):
            raise TvError("No answer from IP Control")

        # An error comes in the envelope, or (with a wrong token) on its own.
        error = answer.get("error") or (answer if "code" in answer else None)

        if error is not None:
            code = error.get("code") if isinstance(error, dict) else None

            if code in (-32010, -32700):
                raise TvNotAllowed("IP Control does not accept the token")

            raise TvError(f"IP Control refused {method}: {error}")

        result = answer.get("result")

        return result if isinstance(result, dict) else {}


def _control_ssl() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.set_ciphers("DEFAULT:@SECLEVEL=0")

    return context
