import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from remote_camera.config import RelaySettings
from remote_camera.protocol import MediaPacket, PacketKind, StreamInfo
from remote_camera.relay.app import create_app

CAMERA_TOKEN = "c" * 40
VIEWER_TOKEN = "v" * 40
CAMERA_AUTH = {"Authorization": f"Bearer {CAMERA_TOKEN}"}
VIEWER_AUTH = {"Authorization": f"Bearer {VIEWER_TOKEN}"}


@pytest.fixture
def client():
    settings = RelaySettings(
        camera_token=CAMERA_TOKEN, viewer_token=VIEWER_TOKEN, max_packet_bytes=2048
    )
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_health(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_camera_list_requires_viewer_token(client):
    assert client.get("/api/cameras").status_code == 401
    assert client.get("/api/cameras", headers=CAMERA_AUTH).status_code == 401
    response = client.get("/api/cameras", headers=VIEWER_AUTH)
    assert response.status_code == 200
    assert response.json() == {"cameras": []}


@pytest.mark.parametrize(
    "path, headers",
    [
        ("/ws/camera/door", {}),
        ("/ws/camera/door", VIEWER_AUTH),
        ("/ws/viewer/door", CAMERA_AUTH),
        ("/ws/viewer/door", {"Authorization": "Basic abc"}),
        ("/ws/camera/bad%20id", CAMERA_AUTH),
    ],
)
def test_websockets_reject_wrong_credentials(client, path, headers):
    with (
        pytest.raises(WebSocketDisconnect) as error,
        client.websocket_connect(path, headers=headers),
    ):
        pass
    assert error.value.code == 1008


def test_media_flows_from_camera_to_viewer(client):
    info = StreamInfo(320, 240, 10, 16000, 1)
    packet = MediaPacket(PacketKind.VIDEO, 123, b"jpeg-bytes").encode()
    with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as camera:
        assert json.loads(camera.receive_text()) == {"type": "viewers", "count": 0}
        camera.send_text(info.to_message())
        with client.websocket_connect("/ws/viewer/door", headers=VIEWER_AUTH) as viewer:
            assert json.loads(viewer.receive_text()) == {"type": "camera_status", "online": True}
            assert StreamInfo.from_message(json.loads(viewer.receive_text())) == info
            assert json.loads(camera.receive_text()) == {"type": "viewers", "count": 1}
            camera.send_bytes(packet)
            assert viewer.receive_bytes() == packet

            cameras = client.get("/api/cameras", headers=VIEWER_AUTH).json()["cameras"]
            assert cameras == [{"id": "door", "online": True, "viewers": 1}]
        assert json.loads(camera.receive_text()) == {"type": "viewers", "count": 0}


def test_viewer_is_told_when_camera_goes_offline(client):
    with client.websocket_connect("/ws/viewer/door", headers=VIEWER_AUTH) as viewer:
        assert json.loads(viewer.receive_text()) == {"type": "camera_status", "online": False}
        with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as camera:
            camera.receive_text()
            assert json.loads(viewer.receive_text())["online"] is True
        assert json.loads(viewer.receive_text())["online"] is False


def test_oversized_packet_closes_camera(client):
    with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as camera:
        camera.receive_text()
        camera.send_bytes(MediaPacket(PacketKind.VIDEO, 1, b"x" * 4096).encode())
        with pytest.raises(WebSocketDisconnect) as error:
            camera.receive_text()
    assert error.value.code == 1009


@pytest.mark.parametrize("payload", [b"\x09" + b"\x00" * 9, "not json", '{"type":"stream_info"}'])
def test_invalid_camera_messages_close_the_connection(client, payload):
    with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as camera:
        camera.receive_text()
        if isinstance(payload, bytes):
            camera.send_bytes(payload)
        else:
            camera.send_text(payload)
        with pytest.raises(WebSocketDisconnect) as error:
            camera.receive_text()
    assert error.value.code == 1003


def test_second_camera_with_same_id_replaces_the_first(client):
    with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as first:
        first.receive_text()
        with client.websocket_connect("/ws/camera/door", headers=CAMERA_AUTH) as second:
            second.receive_text()
            with pytest.raises(WebSocketDisconnect) as error:
                first.receive_text()
            assert error.value.code == 4000
