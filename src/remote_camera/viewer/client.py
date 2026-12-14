from __future__ import annotations

import asyncio
import json
import logging
import urllib.request
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from remote_camera.aio import Backoff
from remote_camera.config import ViewerSettings
from remote_camera.protocol import (
    ControlType,
    MediaPacket,
    PacketKind,
    ProtocolError,
    Role,
    StreamInfo,
    decode_control,
    relay_http_url,
    relay_ws_url,
)

logger = logging.getLogger(__name__)

MAX_INCOMING_BYTES = 4 * 1024 * 1024
TRY_AGAIN_LATER = 1013


class ConnectionState(StrEnum):
    CONNECTING = "connecting"
    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    REJECTED = "rejected"


class ViewerEvents(Protocol):
    def on_connection(self, state: ConnectionState, detail: str) -> None: ...

    def on_camera_status(self, online: bool) -> None: ...

    def on_stream_info(self, info: StreamInfo) -> None: ...

    def on_video(self, jpeg: bytes, timestamp_ms: int) -> None: ...

    def on_audio(self, pcm: bytes, timestamp_ms: int) -> None: ...


@dataclass(frozen=True)
class CameraEntry:
    camera_id: str
    online: bool
    viewers: int


def dispatch(message: str | bytes, events: ViewerEvents) -> None:
    if isinstance(message, bytes):
        packet = MediaPacket.decode(message)
        if packet.kind is PacketKind.VIDEO:
            events.on_video(packet.payload, packet.timestamp_ms)
        else:
            events.on_audio(packet.payload, packet.timestamp_ms)
        return
    control = decode_control(message)
    if control["type"] == ControlType.CAMERA_STATUS:
        events.on_camera_status(bool(control.get("online")))
    elif control["type"] == ControlType.STREAM_INFO:
        events.on_stream_info(StreamInfo.from_message(control))


async def run_viewer(
    settings: ViewerSettings,
    camera_id: str,
    events: ViewerEvents,
    stop: asyncio.Event,
    connector: Callable[..., Any] = connect,
) -> None:
    url = relay_ws_url(settings.relay_url, Role.VIEWER, camera_id)
    backoff = Backoff()
    while not stop.is_set():
        events.on_connection(ConnectionState.CONNECTING, settings.relay_url)
        try:
            async with connector(
                url,
                additional_headers={"Authorization": f"Bearer {settings.token}"},
                open_timeout=10,
                ping_interval=20,
                ping_timeout=20,
                max_size=MAX_INCOMING_BYTES,
            ) as websocket:
                backoff.reset()
                events.on_connection(ConnectionState.CONNECTED, camera_id)
                receiver = asyncio.ensure_future(_receive(websocket, events))
                stopper = asyncio.ensure_future(stop.wait())
                await asyncio.wait({receiver, stopper}, return_when=asyncio.FIRST_COMPLETED)
                for task in (receiver, stopper):
                    task.cancel()
                await asyncio.gather(receiver, stopper, return_exceptions=True)
                if websocket.close_code == TRY_AGAIN_LATER:
                    events.on_connection(ConnectionState.REJECTED, "Viewer limit reached")
                else:
                    events.on_connection(ConnectionState.DISCONNECTED, "Connection closed")
        except InvalidStatus as exc:
            status = exc.response.status_code
            logger.error("Relay refused the viewer (HTTP %s)", status)
            events.on_connection(ConnectionState.REJECTED, f"Access denied (HTTP {status})")
        except (OSError, TimeoutError, WebSocketException) as exc:
            logger.warning("Relay connection failed: %s", exc)
            events.on_connection(ConnectionState.DISCONNECTED, str(exc) or type(exc).__name__)
        if stop.is_set():
            return
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), backoff.next())


async def _receive(websocket, events: ViewerEvents) -> None:
    async for message in websocket:
        try:
            dispatch(message, events)
        except ProtocolError as exc:
            logger.warning("Ignoring invalid message: %s", exc)


def fetch_cameras(settings: ViewerSettings, timeout: float = 5.0) -> list[CameraEntry]:
    request = urllib.request.Request(
        relay_http_url(settings.relay_url, "/api/cameras"),
        headers={"Authorization": f"Bearer {settings.token}"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.load(response)
    return [
        CameraEntry(str(item["id"]), bool(item["online"]), int(item["viewers"]))
        for item in payload.get("cameras", [])
    ]
