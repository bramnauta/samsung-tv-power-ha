"""Talks to a Samsung TV (Tizen, 2016 and later) over the local network, and nothing more.

Three things: the power state from the REST API on port 8001, on with Wake-on-LAN, and the power key over the remote control
websocket on port 8002. The power key toggles, so it only goes over a connection that is already open, right after asking the state.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import json
import socket

import aiohttp

API_URL = "http://{host}:8001/api/v2/"
REMOTE_URL = "wss://{host}:8002/api/v2/channels/samsung.remote.control?name={name}"

STATE_ON = "on"
STATE_STANDBY = "standby"


# How long the TV may take to accept the remote control connection, including someone allowing it on screen.
CONNECT_TIME = 40


class TvError(Exception):
    """The TV could not be reached, or it refused."""


class TvNotAllowed(TvError):
    """The TV does not allow this client: trying again only brings the question back on its screen."""


class SamsungTv:
    """One TV."""

    def __init__(self, session: aiohttp.ClientSession, host: str, mac: str, name: str, token: str | None = None) -> None:
        self._session = session
        self.host = host
        self.mac = mac
        self.name = name
        self.token = token
        # Called with a new token, which has to be kept.
        self.on_token: Callable[[str], None] | None = None
        self._remote: aiohttp.ClientWebSocketResponse | None = None

    async def power_state(self, timeout: float = 2) -> str | None:
        """'on', 'standby', or None when the TV does not answer."""
        try:
            async with self._session.get(API_URL.format(host=self.host), timeout=aiohttp.ClientTimeout(total=timeout)) as response:
                info = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return None

        state = (info.get("device") or {}).get("PowerState")

        return state.lower() if isinstance(state, str) else None

    async def info(self) -> dict:
        """The device part of the API, for setting up."""
        try:
            async with self._session.get(API_URL.format(host=self.host), timeout=aiohttp.ClientTimeout(total=5)) as response:
                return (await response.json(content_type=None)).get("device") or {}
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise TvError(f"No answer from {self.host}") from error

    def wake(self) -> None:
        """Sends the Wake-on-LAN packet a few times, to the broadcast address."""
        mac = bytes.fromhex(self.mac.replace(":", "").replace("-", ""))
        packet = b"\xff" * 6 + mac * 16

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

            for _ in range(3):
                sock.sendto(packet, ("255.255.255.255", 9))

    async def pair(self, timeout: float = 60) -> str:
        """Connects without a token: the TV asks on screen whether to allow it, and hands a token when allowed."""
        async with self._connect(None, timeout) as connection:
            data = await self._wait_connected(connection, timeout)

        token = data.get("token")

        if not token:
            raise TvError("The TV gave no token")

        self.token = token

        return token

    @property
    def remote_ready(self) -> bool:
        """Whether a key can be sent right now, without connecting first."""
        return self._remote is not None and not self._remote.closed

    async def hold_remote(self) -> None:
        """
        Connects the remote control and keeps it open until the TV closes it. Connecting can take long (certainly when the TV asks on
        screen whether to allow it), too long for a key that toggles: the TV may be the other way round by the time it arrives.
        """
        try:
            async with asyncio.timeout(CONNECT_TIME):
                connection = await self._connect(self.token, 2)
        except (aiohttp.ClientError, OSError, TimeoutError) as error:
            raise TvError(f"No remote control connection: {error or 'timed out'}") from error

        try:
            data = await self._wait_connected(connection, CONNECT_TIME)

            # Once allowed on screen, the TV hands a new token. Connecting with the old one brings the question back every time.
            if (token := data.get("token")) and str(token) != str(self.token):
                self.token = str(token)

                if self.on_token is not None:
                    self.on_token(self.token)

            self._remote = connection

            async for _ in connection:
                pass
        except (aiohttp.ClientError, OSError) as error:
            raise TvError(f"Remote control connection lost: {error}") from error
        finally:
            if self._remote is connection:
                self._remote = None

            await connection.close()

    async def send_key(self, key: str) -> None:
        """One key press, only over a connection that is already open."""
        if (connection := self._remote) is None or connection.closed:
            raise TvError("The remote control is not connected")

        try:
            await connection.send_str(json.dumps({
                "method": "ms.remote.control",
                "params": {"Cmd": "Click", "DataOfCmd": key, "Option": "false", "TypeOfRemote": "SendRemoteKey"},
            }))
        except (aiohttp.ClientError, OSError) as error:
            raise TvError(f"The key was not sent: {error}") from error

    def _connect(self, token: str | None, timeout: float):
        name = base64.b64encode(self.name.encode()).decode()
        url = REMOTE_URL.format(host=self.host, name=name) + (f"&token={token}" if token else "")

        return self._session.ws_connect(url, ssl=False, timeout=aiohttp.ClientWSTimeout(ws_close=timeout), heartbeat=None)

    @staticmethod
    async def _wait_connected(connection: aiohttp.ClientWebSocketResponse, timeout: float) -> dict:
        try:
            async with asyncio.timeout(timeout):
                async for message in connection:
                    if message.type != aiohttp.WSMsgType.TEXT:
                        break

                    event = json.loads(message.data)

                    if event.get("event") == "ms.channel.connect":
                        return event.get("data") or {}

                    if event.get("event") == "ms.channel.unauthorized":
                        raise TvNotAllowed("Not allowed on the TV")

                    # The TV asked on screen whether to allow this client, and nobody answered (or the token is not for this one).
                    if event.get("event") == "ms.channel.timeOut":
                        raise TvNotAllowed("Not allowed on the TV: allow it on screen")
        except TimeoutError as error:
            raise TvNotAllowed("The TV did not answer in time: allow it on screen") from error

        raise TvError("The TV closed the connection")
