from __future__ import annotations

import json
import re
import struct
import time
from dataclasses import dataclass
from enum import IntEnum, StrEnum
from typing import Any

HEADER = struct.Struct(">BQ")
CAMERA_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ProtocolError(ValueError):
    pass


class PacketKind(IntEnum):
    VIDEO = 1
    AUDIO = 2


class ControlType(StrEnum):
    STREAM_INFO = "stream_info"
    VIEWERS = "viewers"
    CAMERA_STATUS = "camera_status"


class Role(StrEnum):
    CAMERA = "camera"
    VIEWER = "viewer"


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def is_valid_camera_id(camera_id: str) -> bool:
    return CAMERA_ID_PATTERN.fullmatch(camera_id) is not None


def peek_kind(data: bytes) -> PacketKind:
    if len(data) <= HEADER.size:
        raise ProtocolError("Packet is too short")
    try:
        return PacketKind(data[0])
    except ValueError as exc:
        raise ProtocolError(f"Unknown packet kind {data[0]}") from exc


@dataclass(frozen=True, slots=True)
class MediaPacket:
    kind: PacketKind
    timestamp_ms: int
    payload: bytes

    def encode(self) -> bytes:
        return HEADER.pack(self.kind, self.timestamp_ms) + self.payload

    @classmethod
    def decode(cls, data: bytes) -> MediaPacket:
        kind = peek_kind(data)
        _, timestamp_ms = HEADER.unpack_from(data)
        return cls(kind, timestamp_ms, bytes(data[HEADER.size :]))


def encode_control(kind: ControlType, **fields: Any) -> str:
    return json.dumps({"type": kind.value, **fields}, separators=(",", ":"))


def decode_control(text: str) -> dict[str, Any]:
    try:
        message = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProtocolError("Control message is not valid JSON") from exc
    if not isinstance(message, dict) or message.get("type") not in set(ControlType):
        raise ProtocolError("Unknown control message")
    return message


def _bounded_int(message: dict[str, Any], key: str, low: int, high: int) -> int:
    value = message.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ProtocolError(f"Field {key!r} must be an integer between {low} and {high}")
    return value


@dataclass(frozen=True, slots=True)
class StreamInfo:
    width: int
    height: int
    fps: int
    audio_rate: int
    audio_channels: int

    @property
    def has_audio(self) -> bool:
        return self.audio_rate > 0

    def to_message(self) -> str:
        return encode_control(
            ControlType.STREAM_INFO,
            width=self.width,
            height=self.height,
            fps=self.fps,
            audio_rate=self.audio_rate,
            audio_channels=self.audio_channels,
        )

    @classmethod
    def from_message(cls, message: dict[str, Any]) -> StreamInfo:
        if message.get("type") != ControlType.STREAM_INFO:
            raise ProtocolError("Not a stream_info message")
        return cls(
            width=_bounded_int(message, "width", 16, 7680),
            height=_bounded_int(message, "height", 16, 4320),
            fps=_bounded_int(message, "fps", 1, 60),
            audio_rate=_bounded_int(message, "audio_rate", 0, 48000),
            audio_channels=_bounded_int(message, "audio_channels", 0, 2),
        )


def relay_ws_url(relay_url: str, role: Role, camera_id: str) -> str:
    return f"{relay_url.rstrip('/')}/ws/{role.value}/{camera_id}"


def relay_http_url(relay_url: str, path: str) -> str:
    base = relay_url.rstrip("/")
    if base.startswith("wss://"):
        base = "https://" + base[len("wss://") :]
    elif base.startswith("ws://"):
        base = "http://" + base[len("ws://") :]
    return base + path
