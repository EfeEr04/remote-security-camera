# Remote Security Camera

[![CI](https://github.com/EfeEr04/remote-security-camera/actions/workflows/ci.yml/badge.svg)](https://github.com/EfeEr04/remote-security-camera/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![License](https://img.shields.io/badge/license-MIT-green)

Real-time **video and audio** from a camera to a desktop viewer, even when the camera and the
viewer are on **different networks**, behind home routers, NAT or mobile data. No port forwarding,
no VPN and no shared Wi-Fi are needed.

Both the camera and the viewer open an **outgoing** WebSocket connection to a small relay server on
the internet. The relay passes the stream from the camera to every viewer.

![Viewer](docs/images/viewer.png)

*The PyQt5 viewer showing the built-in test pattern (`VIDEO_SOURCE=test`).*

## Features

- **Works across networks:** only outgoing connections, so NAT and firewalls are not a problem.
  TLS (`wss://`) is supported when the relay runs behind HTTPS.
- **Video + audio:** JPEG frames from a USB webcam, an IP camera (RTSP URL) or a test pattern,
  plus 16 kHz PCM audio from the microphone.
- **Low latency by design:** each viewer has a small queue. When a viewer falls behind, the oldest
  video frames are dropped, never control messages. Audio goes through a jitter buffer.
- **Saves bandwidth:** the camera sends nothing while no one is watching. The relay tells it the
  viewer count.
- **Automatic reconnect:** the camera and the viewer reconnect with exponential backoff after
  network loss or a relay restart.
- **Access control:** separate bearer tokens for cameras and viewers, compared in constant time.
  Packet sizes are limited and invalid messages close the connection.
- **Desktop viewer:** camera list from the relay, mute, snapshots, connection, FPS and resolution
  status.
- **Tested:** 57 tests, including end-to-end tests that run a real relay, a camera agent and a
  viewer client over WebSockets. CI runs them and builds the Docker image on every push.

## Architecture

```mermaid
flowchart LR
    subgraph SiteA ["Camera site (any network)"]
        CAM[Webcam / IP camera<br/>+ microphone] --> AG[Camera agent<br/>OpenCV, sounddevice]
    end
    subgraph Cloud ["Internet"]
        R[Relay server<br/>FastAPI + WebSockets]
    end
    subgraph SiteB ["Viewer site (any network)"]
        V[Desktop viewer<br/>PyQt5]
    end
    AG -- "outgoing wss:// (video, audio)" --> R
    R -- "outgoing wss:// (fan-out)" --> V
    R -. "viewer count" .-> AG
```

Messages on the wire:

| Direction | Frame | Content |
|---|---|---|
| camera to relay to viewers | binary | `1 byte kind` (1 video, 2 audio) + `8 byte timestamp (ms)` + payload |
| camera to relay to viewers | text | `stream_info`: resolution, fps, audio rate and channels |
| relay to camera | text | `viewers`: number of active viewers |
| relay to viewer | text | `camera_status`: camera online or offline |

Details are in [docs/architecture.md](docs/architecture.md). Decisions and alternatives
(such as WebRTC) are in [DECISIONS.md](DECISIONS.md).

## Quick start (all on one machine)

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/EfeEr04/remote-security-camera.git
cd remote-security-camera
uv sync --all-extras
cp .env.example .env
```

Generate two different tokens and put them into `.env` (`RELAY_CAMERA_TOKEN` = `CAMERA_TOKEN`,
`RELAY_VIEWER_TOKEN` = `VIEWER_TOKEN`):

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Then start the three parts in three terminals:

```bash
uv run remote-camera-relay
uv run remote-camera-agent
uv run remote-camera-viewer
```

With `RELAY_URL=ws://127.0.0.1:8080` and `VIDEO_SOURCE=test`, you see the test pattern right away.
Set `VIDEO_SOURCE=0` for the first webcam.

## Running across networks

1. **Deploy the relay** on a machine with a public address, for example a small VPS:

   ```bash
   docker build -t remote-camera-relay .
   docker run -d --restart unless-stopped -p 127.0.0.1:8080:8080 \
     -e RELAY_CAMERA_TOKEN=... -e RELAY_VIEWER_TOKEN=... remote-camera-relay
   ```

   Put it behind HTTPS. With [Caddy](https://caddyserver.com/) this is a two-line `Caddyfile`:

   ```text
   relay.example.com
   reverse_proxy 127.0.0.1:8080
   ```

   Platforms that set a `PORT` variable (Render, Fly.io, Railway) also work. The relay reads `PORT`.

2. **On the camera computer** (for example a Raspberry Pi or an old laptop at home):

   ```bash
   uv sync --extra camera
   uv run remote-camera-agent
   ```

   with `RELAY_URL=wss://relay.example.com`, `CAMERA_ID=front-door` and `CAMERA_TOKEN`.

3. **On the viewer computer** (any network):

   ```bash
   uv sync --extra viewer
   uv run remote-camera-viewer
   ```

   with `RELAY_URL=wss://relay.example.com` and `VIEWER_TOKEN`. Pick the camera from the list.

## Configuration

Settings come from environment variables or a `.env` file in the working directory.

**Relay**

| Variable | Default | Description |
|---|---|---|
| `RELAY_CAMERA_TOKEN` | none | Token cameras must send (min. 32 chars) |
| `RELAY_VIEWER_TOKEN` | none | Token viewers must send (min. 32 chars, different from the camera token) |
| `RELAY_HOST` / `RELAY_PORT` | `0.0.0.0` / `8080` | Listen address. `PORT` overrides `RELAY_PORT` |
| `RELAY_MAX_PACKET_BYTES` | `1048576` | Largest accepted media packet |
| `RELAY_VIEWER_QUEUE` | `64` | Packets buffered per viewer before old video frames are dropped |
| `RELAY_MAX_VIEWERS` | `10` | Viewers per camera |
| `RELAY_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies trusted for `X-Forwarded-For` |

**Camera agent**

| Variable | Default | Description |
|---|---|---|
| `RELAY_URL` | none | `wss://relay.example.com` (or `ws://` for local tests) |
| `CAMERA_ID` | none | Letters, digits, `-`, `_` (max. 64) |
| `CAMERA_TOKEN` | none | Same value as `RELAY_CAMERA_TOKEN` |
| `VIDEO_SOURCE` | `0` | Webcam index, RTSP/HTTP URL of an IP camera, a video file, or `test` |
| `VIDEO_WIDTH` / `VIDEO_HEIGHT` / `VIDEO_FPS` | `640` / `480` / `15` | Output size and rate |
| `JPEG_QUALITY` | `70` | 10 to 100 |
| `AUDIO_ENABLED` | `true` | Send microphone audio. Without a microphone the agent sends video only |
| `AUDIO_DEVICE` | system default | Input device index or name |
| `AUDIO_SAMPLE_RATE` | `16000` | Hz |

**Viewer**

| Variable | Default | Description |
|---|---|---|
| `RELAY_URL` | none | Same address as the camera uses |
| `VIEWER_TOKEN` | none | Same value as `RELAY_VIEWER_TOKEN` |
| `CAMERA_ID` | empty | Camera to open at start. If empty, the list is loaded from the relay |

## Development

```bash
uv sync --all-extras
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
```

## Project structure

```text
src/remote_camera/
├── protocol.py        packet format, control messages, URL helpers
├── config.py          settings for relay, camera and viewer
├── aio.py             asyncio helpers and reconnect backoff
├── relay/             FastAPI app, fan-out hub, server entry point
├── camera/            video/audio sources, JPEG encoding, streaming agent
└── viewer/            WebSocket client, jitter buffer and audio output, PyQt5 window
tests/                 unit, relay and end-to-end tests
docs/                  requirements, architecture, screenshot
Dockerfile             relay image
```

## Limits

- The relay can see the media it forwards. TLS protects it on the way, but this is not end-to-end
  encryption.
- Bandwidth: 640x480 at 15 fps with JPEG quality 70 needs roughly 2 to 4 Mbit/s per viewer, and
  audio about 256 kbit/s. A video codec such as H.264 would use less, at the cost of more complexity.
- One relay process keeps all state in memory. That is enough for a home or small office.
- No recording. Snapshots are saved from the viewer to `~/Pictures/RemoteCamera`.

## License

[MIT](LICENSE)
