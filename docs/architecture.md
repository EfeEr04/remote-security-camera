# Architecture

## Components

| Component | Entry point | Main libraries |
|---|---|---|
| Relay | `remote-camera-relay` | FastAPI, Uvicorn |
| Camera agent | `remote-camera-agent` | OpenCV, sounddevice, websockets |
| Viewer | `remote-camera-viewer` | PyQt5, sounddevice, websockets |

`protocol.py` is shared by all three, so the packet format is defined in one place.

## Session flow

```mermaid
sequenceDiagram
    participant A as Camera agent
    participant R as Relay
    participant V as Viewer
    A->>R: WS /ws/camera/front-door (Bearer camera token)
    R-->>A: viewers {count: 0}
    A->>R: stream_info {640x480, 15 fps, 16 kHz}
    Note over A: captures, but sends nothing
    V->>R: WS /ws/viewer/front-door (Bearer viewer token)
    R-->>V: camera_status {online: true}
    R-->>V: stream_info
    R-->>A: viewers {count: 1}
    loop while viewers > 0
        A->>R: binary video / audio packet
        R-->>V: same packet
    end
    V--xR: disconnect
    R-->>A: viewers {count: 0}
```

## Relay internals
- `Hub` keeps one `Room` per camera ID: the current camera session, the set of viewer outboxes and the last `stream_info`.
- Every connection has an `Outbox` (bounded deque + event). A sender task empties it into the WebSocket, so a slow client never blocks the camera or other viewers.
- When an outbox is full, the oldest binary packet is removed. Text control messages are never dropped.
- A connection handler runs a receiver and a sender and stops when the first one finishes (`aio.first_completed`).
- Close codes: 1008 bad token or ID, 1009 packet too large, 1003 invalid data, 1013 viewer limit, 4000 replaced by a newer camera with the same ID.

## Camera agent internals
- Video: `cv2.VideoCapture` read in a worker thread, resized and JPEG-encoded in a worker thread, paced to `VIDEO_FPS`.
- Audio: a PortAudio input stream calls back every 20 ms. Chunks are passed into the event loop with `call_soon_threadsafe` and kept in a bounded queue.
- Reconnect: exponential backoff from 1 s to 30 s, reset after a successful connection.

## Viewer internals
- A `QThread` runs an asyncio loop with the WebSocket client and sends decoded `QImage` frames to the GUI through Qt signals.
- Audio goes into a `JitterBuffer` (starts playing at 120 ms buffered, trims to 120 ms when above 600 ms). A PortAudio output stream reads it from its own thread.
- The camera list comes from `GET /api/cameras` with the viewer token.
