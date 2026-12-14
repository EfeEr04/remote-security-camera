from __future__ import annotations

import asyncio
import socket
import threading

import cv2
import numpy as np
import uvicorn

from remote_camera.camera.agent import CameraAgent
from remote_camera.camera.sources import TestPatternSource
from remote_camera.config import CameraSettings, RelaySettings, ViewerSettings
from remote_camera.protocol import StreamInfo
from remote_camera.relay.app import create_app
from remote_camera.viewer.client import ConnectionState, run_viewer

CAMERA_TOKEN = "c" * 40
VIEWER_TOKEN = "v" * 40
TIMEOUT = 15


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class FakeMicrophone:
    def __init__(self, on_chunk) -> None:
        self._on_chunk = on_chunk
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._produce, daemon=True)

    def _produce(self) -> None:
        while not self._stopped.wait(0.02):
            self._on_chunk(b"\x10\x00" * 320)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._stopped.set()
        if self._thread.is_alive():
            self._thread.join()


class Recorder:
    def __init__(self, frames: int = 3, chunks: int = 3) -> None:
        self.states: list[ConnectionState] = []
        self.camera_online: list[bool] = []
        self.info: StreamInfo | None = None
        self.frames: list[bytes] = []
        self.chunks: list[bytes] = []
        self._wanted = (frames, chunks)
        self.done = asyncio.Event()
        self.rejected = asyncio.Event()

    def on_connection(self, state, detail) -> None:
        self.states.append(state)
        if state is ConnectionState.REJECTED:
            self.rejected.set()

    def on_camera_status(self, online) -> None:
        self.camera_online.append(online)

    def on_stream_info(self, info) -> None:
        self.info = info

    def on_video(self, jpeg, timestamp_ms) -> None:
        self.frames.append(jpeg)
        self._check()

    def on_audio(self, pcm, timestamp_ms) -> None:
        self.chunks.append(pcm)
        self._check()

    def _check(self) -> None:
        if len(self.frames) >= self._wanted[0] and len(self.chunks) >= self._wanted[1]:
            self.done.set()


class Relay:
    def __init__(self) -> None:
        self.port = free_port()
        settings = RelaySettings(camera_token=CAMERA_TOKEN, viewer_token=VIEWER_TOKEN)
        config = uvicorn.Config(
            create_app(settings),
            host="127.0.0.1",
            port=self.port,
            log_level="warning",
            lifespan="off",
        )
        self._server = uvicorn.Server(config)
        self._task: asyncio.Task | None = None

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    async def __aenter__(self) -> Relay:
        self._task = asyncio.create_task(self._server.serve())
        while not self._server.started:
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *exc_info) -> None:
        self._server.should_exit = True
        await self._task


def camera_settings(url: str, camera_id: str = "lab", token: str = CAMERA_TOKEN) -> CameraSettings:
    return CameraSettings(
        relay_url=url,
        camera_id=camera_id,
        token=token,
        video_source="test",
        width=320,
        height=240,
        fps=20,
    )


def test_video_and_audio_reach_the_viewer_through_the_relay():
    async def scenario() -> Recorder:
        async with Relay() as relay:
            stop = asyncio.Event()
            agent = CameraAgent(
                camera_settings(relay.url), TestPatternSource(320, 240), FakeMicrophone
            )
            recorder = Recorder()
            tasks = [
                asyncio.create_task(agent.run(stop)),
                asyncio.create_task(
                    run_viewer(ViewerSettings(relay.url, VIEWER_TOKEN), "lab", recorder, stop)
                ),
            ]
            await asyncio.wait_for(recorder.done.wait(), TIMEOUT)
            stop.set()
            await asyncio.wait_for(asyncio.gather(*tasks), TIMEOUT)
            return recorder

    recorder = asyncio.run(scenario())
    assert ConnectionState.CONNECTED in recorder.states
    assert recorder.camera_online[-1] is True
    assert recorder.info == StreamInfo(320, 240, 20, 16000, 1)
    image = cv2.imdecode(np.frombuffer(recorder.frames[-1], dtype=np.uint8), cv2.IMREAD_COLOR)
    assert image.shape == (240, 320, 3)
    assert recorder.chunks[0] == b"\x10\x00" * 320


def test_camera_sends_nothing_without_viewers():
    async def scenario() -> CameraAgent:
        async with Relay() as relay:
            stop = asyncio.Event()
            agent = CameraAgent(camera_settings(relay.url), TestPatternSource(320, 240))
            task = asyncio.create_task(agent.run(stop))
            await asyncio.sleep(0.5)
            stop.set()
            await asyncio.wait_for(task, TIMEOUT)
            return agent

    agent = asyncio.run(scenario())
    assert agent.frames_sent == 0


def test_viewer_with_wrong_token_is_rejected():
    async def scenario() -> Recorder:
        async with Relay() as relay:
            stop = asyncio.Event()
            recorder = Recorder()
            task = asyncio.create_task(
                run_viewer(ViewerSettings(relay.url, "w" * 40), "lab", recorder, stop)
            )
            await asyncio.wait_for(recorder.rejected.wait(), TIMEOUT)
            stop.set()
            await asyncio.wait_for(task, TIMEOUT)
            return recorder

    assert ConnectionState.CONNECTED not in asyncio.run(scenario()).states


def test_duplicate_camera_agent_stops_itself():
    async def scenario() -> None:
        async with Relay() as relay:
            stop = asyncio.Event()
            first = CameraAgent(camera_settings(relay.url), TestPatternSource(320, 240))
            first_task = asyncio.create_task(first.run(stop))
            await asyncio.sleep(0.3)
            second = CameraAgent(camera_settings(relay.url), TestPatternSource(320, 240))
            second_task = asyncio.create_task(second.run(stop))
            await asyncio.wait_for(first_task, TIMEOUT)
            assert not second_task.done()
            stop.set()
            await asyncio.wait_for(second_task, TIMEOUT)

    asyncio.run(scenario())
