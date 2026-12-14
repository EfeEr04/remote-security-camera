# Requirements

## Goal
Watch and listen to a camera in real time from a computer on any other network.

## Functional requirements
- FR-1: A camera agent captures video from a webcam, an IP camera (RTSP/HTTP), a video file or a test pattern, and audio from a microphone.
- FR-2: The agent connects to a relay over WebSocket and authenticates with a camera token.
- FR-3: A desktop viewer connects to the relay with a viewer token, lists cameras and plays video and audio of the selected camera.
- FR-4: Several viewers can watch the same camera at once (configurable limit).
- FR-5: The camera streams only while at least one viewer is connected.
- FR-6: Camera and viewer reconnect automatically after network loss or relay restarts.
- FR-7: Viewers see whether the camera is online.
- FR-8: The viewer can mute audio and save snapshots.

## Non-functional requirements
- Networking: only outgoing connections from camera and viewer; TLS through `wss://`.
- Latency: slow viewers must not delay others; stale video frames are dropped.
- Security: separate tokens for cameras and viewers; size and format checks on all input; no secrets in code.
- Operations: relay ships as a Docker image with a health check; configuration through environment variables.
- Quality: automated unit, integration and end-to-end tests; ruff lint and format; CI on every push.

## Out of scope
- Recording and playback history.
- Motion detection and alerts.
- End-to-end encryption between camera and viewer.
- Browser and mobile viewers.
- Per-user accounts and permissions.
