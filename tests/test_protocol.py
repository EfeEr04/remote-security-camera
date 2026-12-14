import pytest

from remote_camera.aio import Backoff
from remote_camera.protocol import (
    ControlType,
    MediaPacket,
    PacketKind,
    ProtocolError,
    Role,
    StreamInfo,
    decode_control,
    encode_control,
    is_valid_camera_id,
    peek_kind,
    relay_http_url,
    relay_ws_url,
)


def test_media_packet_round_trip():
    packet = MediaPacket(PacketKind.VIDEO, 1_734_000_000_123, b"\xff\xd8jpeg")
    decoded = MediaPacket.decode(packet.encode())
    assert decoded == packet
    assert peek_kind(packet.encode()) is PacketKind.VIDEO


@pytest.mark.parametrize("data", [b"", b"\x01" * 9, b"\x07" + b"\x00" * 8 + b"x"])
def test_invalid_packets_are_rejected(data):
    with pytest.raises(ProtocolError):
        MediaPacket.decode(data)


def test_control_round_trip_and_validation():
    message = encode_control(ControlType.VIEWERS, count=2)
    assert decode_control(message) == {"type": "viewers", "count": 2}
    for bad in ["not json", "[]", '{"type": "unknown"}', '{"count": 1}']:
        with pytest.raises(ProtocolError):
            decode_control(bad)


def test_stream_info_round_trip():
    info = StreamInfo(width=640, height=480, fps=15, audio_rate=16000, audio_channels=1)
    assert StreamInfo.from_message(decode_control(info.to_message())) == info
    assert info.has_audio
    assert not StreamInfo(640, 480, 15, 0, 0).has_audio


@pytest.mark.parametrize(
    "field, value",
    [
        ("width", 8),
        ("fps", 0),
        ("fps", 120),
        ("audio_rate", 96000),
        ("height", "480"),
        ("fps", True),
    ],
)
def test_stream_info_rejects_out_of_range_values(field, value):
    message = decode_control(StreamInfo(640, 480, 15, 16000, 1).to_message())
    message[field] = value
    with pytest.raises(ProtocolError):
        StreamInfo.from_message(message)


@pytest.mark.parametrize("camera_id", ["front-door", "cam_01", "A" * 64])
def test_valid_camera_ids(camera_id):
    assert is_valid_camera_id(camera_id)


@pytest.mark.parametrize("camera_id", ["", "a b", "../etc", "kameraş", "A" * 65])
def test_invalid_camera_ids(camera_id):
    assert not is_valid_camera_id(camera_id)


def test_url_helpers():
    assert relay_ws_url("wss://relay.example.com/", Role.CAMERA, "door") == (
        "wss://relay.example.com/ws/camera/door"
    )
    assert relay_http_url("wss://relay.example.com", "/api/cameras") == (
        "https://relay.example.com/api/cameras"
    )
    assert relay_http_url("ws://127.0.0.1:8080/", "/healthz") == "http://127.0.0.1:8080/healthz"


def test_backoff_grows_until_maximum_and_resets():
    backoff = Backoff(initial=1, maximum=8, factor=2)
    assert [backoff.next() for _ in range(6)] == [1, 2, 4, 8, 8, 8]
    backoff.reset()
    assert backoff.next() == 1
    with pytest.raises(ValueError):
        Backoff(initial=0)
