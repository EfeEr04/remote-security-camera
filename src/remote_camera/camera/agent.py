from __future__ import annotations

import asyncio
import logging
import signal
import sys
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from remote_camera.aio import Backoff, first_completed
from remote_camera.camera.sources import (
    AudioSource,
    CaptureError,
    MicrophoneSource,
    VideoSource,
    encode_jpeg,
    open_video_source,
)
from remote_camera.config import CameraSettings, ConfigError, configure_logging
from remote_camera.protocol import (
    ControlType,
    MediaPacket,
    PacketKind,
    ProtocolError,
    Role,
    StreamInfo,
    decode_control,
    now_ms,
    relay_ws_url,
)

logger = logging.getLogger(__name__)

AUDIO_CHANNELS = 1
AUDIO_FRAME_MS = 20
AUDIO_QUEUE_CHUNKS = 50
SUPERSEDED_CODE = 4000
NO_FRAME_RETRY_SECONDS = 1.0

AudioFactory = Callable[[Callable[[bytes], None]], AudioSource]


def _offer(queue: asyncio.Queue[bytes], chunk: bytes) -> None:
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(chunk)


class CameraAgent:
    def __init__(
        self,
        settings: CameraSettings,
        video: VideoSource,
        audio_factory: AudioFactory | None = None,
        connector: Callable[..., Any] = connect,
    ) -> None:
        self._settings = settings
        self._video = video
        self._audio_factory = audio_factory
        self._connector = connector
        self._url = relay_ws_url(settings.relay_url, Role.CAMERA, settings.camera_id)
        self._viewers = 0
        self.frames_sent = 0
        self.audio_chunks_sent = 0

    @property
    def viewers(self) -> int:
        return self._viewers

    async def run(self, stop: asyncio.Event) -> None:
        backoff = Backoff()
        while not stop.is_set():
            try:
                async with self._connector(
                    self._url,
                    additional_headers={"Authorization": f"Bearer {self._settings.token}"},
                    open_timeout=10,
                    ping_interval=20,
                    ping_timeout=20,
                    max_size=2**20,
                ) as websocket:
                    backoff.reset()
                    logger.info("Connected to relay as camera %s", self._settings.camera_id)
                    await self._stream(websocket, stop)
            except ConnectionClosed as exc:
                if exc.rcvd is not None and exc.rcvd.code == SUPERSEDED_CODE:
                    logger.error(
                        "Another agent connected with camera ID %s. Stopping this one.",
                        self._settings.camera_id,
                    )
                    return
                logger.warning("Relay connection closed: %s", exc)
            except InvalidStatus as exc:
                logger.error(
                    "Relay refused the connection (HTTP %s). Check CAMERA_TOKEN and CAMERA_ID.",
                    exc.response.status_code,
                )
            except (OSError, TimeoutError, WebSocketException) as exc:
                logger.warning("Relay connection failed: %s", exc)
            if stop.is_set():
                return
            delay = backoff.next()
            logger.info("Reconnecting in %.0f s", delay)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), delay)

    async def _stream(self, websocket: ClientConnection, stop: asyncio.Event) -> None:
        self._viewers = 0
        loop = asyncio.get_running_loop()
        audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=AUDIO_QUEUE_CHUNKS)
        audio = self._open_audio(
            lambda chunk: loop.call_soon_threadsafe(_offer, audio_queue, chunk)
        )
        settings = self._settings
        info = StreamInfo(
            width=settings.width,
            height=settings.height,
            fps=settings.fps,
            audio_rate=settings.audio_rate if audio else 0,
            audio_channels=AUDIO_CHANNELS if audio else 0,
        )
        try:
            await websocket.send(info.to_message())
            tasks = [self._receive_control(websocket), self._send_video(websocket), stop.wait()]
            if audio is not None:
                audio.start()
                tasks.append(self._send_audio(websocket, audio_queue))
            await first_completed(*tasks)
        finally:
            if audio is not None:
                audio.close()

    def _open_audio(self, on_chunk: Callable[[bytes], None]) -> AudioSource | None:
        if self._audio_factory is None:
            return None
        try:
            return self._audio_factory(on_chunk)
        except Exception as exc:
            logger.warning("Microphone unavailable, streaming video only: %s", exc)
            return None

    async def _receive_control(self, websocket: ClientConnection) -> None:
        async for message in websocket:
            if not isinstance(message, str):
                continue
            try:
                control = decode_control(message)
            except ProtocolError as exc:
                logger.warning("Ignoring control message: %s", exc)
                continue
            if control["type"] == ControlType.VIEWERS:
                count = control.get("count")
                if isinstance(count, int) and count != self._viewers:
                    self._viewers = count
                    logger.info("Viewers watching: %d", count)

    async def _send_video(self, websocket: ClientConnection) -> None:
        settings = self._settings
        interval = 1.0 / settings.fps
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            frame = await asyncio.to_thread(self._video.read)
            if frame is None:
                logger.warning("No frame from the video source, retrying")
                await asyncio.sleep(NO_FRAME_RETRY_SECONDS)
                continue
            if self._viewers > 0:
                payload = await asyncio.to_thread(
                    encode_jpeg, frame, settings.width, settings.height, settings.jpeg_quality
                )
                await websocket.send(MediaPacket(PacketKind.VIDEO, now_ms(), payload).encode())
                self.frames_sent += 1
            await asyncio.sleep(max(0.0, interval - (loop.time() - started)))

    async def _send_audio(self, websocket: ClientConnection, queue: asyncio.Queue[bytes]) -> None:
        while True:
            chunk = await queue.get()
            if self._viewers > 0:
                await websocket.send(MediaPacket(PacketKind.AUDIO, now_ms(), chunk).encode())
                self.audio_chunks_sent += 1


def build_audio_factory(settings: CameraSettings) -> AudioFactory | None:
    if not settings.audio_enabled:
        return None

    def factory(on_chunk: Callable[[bytes], None]) -> AudioSource:
        return MicrophoneSource(
            settings.audio_rate, AUDIO_CHANNELS, AUDIO_FRAME_MS, settings.audio_device, on_chunk
        )

    return factory


async def _run(settings: CameraSettings) -> None:
    video = open_video_source(settings.video_source, settings.width, settings.height, settings.fps)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(signum, stop.set)
    try:
        await CameraAgent(settings, video, build_audio_factory(settings)).run(stop)
    finally:
        video.close()


def main() -> None:
    configure_logging()
    try:
        settings = CameraSettings.from_env()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    try:
        asyncio.run(_run(settings))
    except CaptureError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        pass
