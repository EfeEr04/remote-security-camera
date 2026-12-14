from __future__ import annotations

import hmac
import logging
from contextlib import suppress
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, WebSocket, status
from starlette.websockets import WebSocketDisconnect, WebSocketState

from remote_camera import __version__
from remote_camera.aio import first_completed
from remote_camera.config import RelaySettings
from remote_camera.protocol import (
    ProtocolError,
    StreamInfo,
    decode_control,
    is_valid_camera_id,
    peek_kind,
)
from remote_camera.relay.hub import CameraSession, Hub, Outbox

logger = logging.getLogger(__name__)

NORMAL_CLOSURE = 1000
UNSUPPORTED_DATA = 1003
POLICY_VIOLATION = 1008
MESSAGE_TOO_BIG = 1009
TRY_AGAIN_LATER = 1013
SUPERSEDED = 4000


def _bearer_token(header: str | None) -> str:
    scheme, _, token = (header or "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _token_matches(provided: str, expected: str) -> bool:
    return bool(provided) and hmac.compare_digest(provided.encode(), expected.encode())


async def _send_forever(outbox: Outbox, websocket: WebSocket) -> None:
    while True:
        item = await outbox.get()
        if isinstance(item, bytes):
            await websocket.send_bytes(item)
        else:
            await websocket.send_text(item)


async def _close(websocket: WebSocket, code: int) -> None:
    if (
        websocket.application_state == WebSocketState.CONNECTED
        and websocket.client_state == WebSocketState.CONNECTED
    ):
        with suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=code)


def create_app(settings: RelaySettings, hub: Hub | None = None) -> FastAPI:
    hub = hub or Hub(
        viewer_queue_size=settings.viewer_queue_size,
        max_viewers_per_camera=settings.max_viewers_per_camera,
    )
    app = FastAPI(
        title="Remote Security Camera Relay",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.hub = hub

    async def accept_if_authorized(websocket: WebSocket, camera_id: str, expected: str) -> bool:
        provided = _bearer_token(websocket.headers.get("authorization"))
        if not is_valid_camera_id(camera_id) or not _token_matches(provided, expected):
            client = websocket.client.host if websocket.client else "unknown"
            logger.warning(
                "Rejected %s for camera %r from %s", websocket.url.path, camera_id, client
            )
            await websocket.close(code=POLICY_VIOLATION)
            return False
        await websocket.accept()
        return True

    async def receive_from_camera(websocket: WebSocket, camera_id: str, session: CameraSession):
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return NORMAL_CLOSURE
            data = message.get("bytes")
            if data is not None:
                if len(data) > settings.max_packet_bytes:
                    logger.warning("Camera %s sent %d bytes, closing", camera_id, len(data))
                    return MESSAGE_TOO_BIG
                try:
                    peek_kind(data)
                except ProtocolError as exc:
                    logger.warning("Camera %s sent an invalid packet: %s", camera_id, exc)
                    return UNSUPPORTED_DATA
                hub.publish(camera_id, session, data)
                continue
            text = message.get("text")
            if text is not None:
                try:
                    info = StreamInfo.from_message(decode_control(text))
                except ProtocolError as exc:
                    logger.warning("Camera %s sent an invalid control message: %s", camera_id, exc)
                    return UNSUPPORTED_DATA
                hub.set_stream_info(camera_id, session, info.to_message())

    async def wait_until_superseded(session: CameraSession) -> int:
        await session.superseded.wait()
        return SUPERSEDED

    async def drain_viewer(websocket: WebSocket) -> int:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return NORMAL_CLOSURE

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/cameras")
    async def list_cameras(authorization: Annotated[str | None, Header()] = None) -> dict:
        if not _token_matches(_bearer_token(authorization), settings.viewer_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                headers={"WWW-Authenticate": "Bearer"},
            )
        return {
            "cameras": [
                {"id": c.camera_id, "online": c.online, "viewers": c.viewers}
                for c in hub.snapshot()
            ]
        }

    @app.websocket("/ws/camera/{camera_id}")
    async def camera_endpoint(websocket: WebSocket, camera_id: str) -> None:
        if not await accept_if_authorized(websocket, camera_id, settings.camera_token):
            return
        session = hub.attach_camera(camera_id)
        logger.info("Camera %s connected", camera_id)
        code = NORMAL_CLOSURE
        try:
            code = await first_completed(
                receive_from_camera(websocket, camera_id, session),
                _send_forever(session.outbox, websocket),
                wait_until_superseded(session),
            )
        except (WebSocketDisconnect, RuntimeError):
            code = NORMAL_CLOSURE
        finally:
            hub.detach_camera(camera_id, session)
            await _close(websocket, code)
            logger.info("Camera %s disconnected (code %d)", camera_id, code)

    @app.websocket("/ws/viewer/{camera_id}")
    async def viewer_endpoint(websocket: WebSocket, camera_id: str) -> None:
        if not await accept_if_authorized(websocket, camera_id, settings.viewer_token):
            return
        outbox = hub.add_viewer(camera_id)
        if outbox is None:
            logger.warning("Viewer limit reached for camera %s", camera_id)
            await _close(websocket, TRY_AGAIN_LATER)
            return
        logger.info("Viewer joined camera %s", camera_id)
        code = NORMAL_CLOSURE
        try:
            code = await first_completed(drain_viewer(websocket), _send_forever(outbox, websocket))
        except (WebSocketDisconnect, RuntimeError):
            code = NORMAL_CLOSURE
        finally:
            hub.remove_viewer(camera_id, outbox)
            await _close(websocket, code)
            logger.info("Viewer left camera %s (dropped %d packets)", camera_id, outbox.dropped)

    return app
