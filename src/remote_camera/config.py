from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from dotenv import find_dotenv, load_dotenv

from remote_camera.protocol import is_valid_camera_id

MIN_TOKEN_LENGTH = 32


class ConfigError(RuntimeError):
    pass


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)-8s %(name)s: %(message)s")


def load_env_file() -> None:
    load_dotenv(find_dotenv(usecwd=True))


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _require(name: str) -> str:
    value = _get(name)
    if not value:
        raise ConfigError(f"Environment variable {name} is required")
    return value


def _require_token(name: str) -> str:
    value = _require(name)
    if len(value) < MIN_TOKEN_LENGTH:
        raise ConfigError(f"{name} must be at least {MIN_TOKEN_LENGTH} characters long")
    return value


def _get_int(name: str, default: int, low: int, high: int) -> int:
    raw = _get(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if not low <= value <= high:
        raise ConfigError(f"{name} must be between {low} and {high}, got {value}")
    return value


def _get_bool(name: str, default: bool) -> bool:
    raw = _get(name).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _relay_url() -> str:
    url = _require("RELAY_URL").rstrip("/")
    if not url.startswith(("wss://", "ws://")):
        raise ConfigError("RELAY_URL must start with wss:// or ws://")
    return url


def _camera_id(name: str = "CAMERA_ID", required: bool = True) -> str:
    value = _require(name) if required else _get(name)
    if value and not is_valid_camera_id(value):
        raise ConfigError(f"{name} may only contain letters, digits, '-' and '_' (max 64)")
    return value


@dataclass(frozen=True)
class RelaySettings:
    camera_token: str
    viewer_token: str
    host: str = "0.0.0.0"
    port: int = 8080
    max_packet_bytes: int = 1_048_576
    viewer_queue_size: int = 64
    max_viewers_per_camera: int = 10
    forwarded_allow_ips: str = "127.0.0.1"

    @classmethod
    def from_env(cls) -> RelaySettings:
        load_env_file()
        camera_token = _require_token("RELAY_CAMERA_TOKEN")
        viewer_token = _require_token("RELAY_VIEWER_TOKEN")
        if camera_token == viewer_token:
            raise ConfigError("RELAY_CAMERA_TOKEN and RELAY_VIEWER_TOKEN must be different")
        return cls(
            camera_token=camera_token,
            viewer_token=viewer_token,
            host=_get("RELAY_HOST") or "0.0.0.0",
            port=_get_int("PORT", _get_int("RELAY_PORT", 8080, 1, 65535), 1, 65535),
            max_packet_bytes=_get_int("RELAY_MAX_PACKET_BYTES", 1_048_576, 1024, 16_777_216),
            viewer_queue_size=_get_int("RELAY_VIEWER_QUEUE", 64, 4, 4096),
            max_viewers_per_camera=_get_int("RELAY_MAX_VIEWERS", 10, 1, 1000),
            forwarded_allow_ips=_get("RELAY_FORWARDED_ALLOW_IPS") or "127.0.0.1",
        )


@dataclass(frozen=True)
class CameraSettings:
    relay_url: str
    camera_id: str
    token: str
    video_source: str = "0"
    width: int = 640
    height: int = 480
    fps: int = 15
    jpeg_quality: int = 70
    audio_enabled: bool = True
    audio_device: str = ""
    audio_rate: int = 16000

    @classmethod
    def from_env(cls) -> CameraSettings:
        load_env_file()
        return cls(
            relay_url=_relay_url(),
            camera_id=_camera_id(),
            token=_require_token("CAMERA_TOKEN"),
            video_source=_get("VIDEO_SOURCE") or "0",
            width=_get_int("VIDEO_WIDTH", 640, 16, 7680),
            height=_get_int("VIDEO_HEIGHT", 480, 16, 4320),
            fps=_get_int("VIDEO_FPS", 15, 1, 60),
            jpeg_quality=_get_int("JPEG_QUALITY", 70, 10, 100),
            audio_enabled=_get_bool("AUDIO_ENABLED", True),
            audio_device=_get("AUDIO_DEVICE"),
            audio_rate=_get_int("AUDIO_SAMPLE_RATE", 16000, 8000, 48000),
        )


@dataclass(frozen=True)
class ViewerSettings:
    relay_url: str
    token: str
    camera_id: str = ""

    @classmethod
    def from_env(cls) -> ViewerSettings:
        load_env_file()
        return cls(
            relay_url=_relay_url(),
            token=_require_token("VIEWER_TOKEN"),
            camera_id=_camera_id(required=False),
        )
