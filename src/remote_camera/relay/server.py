from __future__ import annotations

import sys

import uvicorn

from remote_camera.config import ConfigError, RelaySettings, configure_logging
from remote_camera.relay.app import create_app

PACKET_HEADROOM_BYTES = 1024


def main() -> None:
    configure_logging()
    try:
        settings = RelaySettings.from_env()
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        ws_max_size=settings.max_packet_bytes + PACKET_HEADROOM_BYTES,
        ws_ping_interval=20,
        ws_ping_timeout=20,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        log_config=None,
    )
