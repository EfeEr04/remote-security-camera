# DECISIONS.md

Project decisions for Remote Security Camera. Appended, never silently edited.

### P-001: Rebuild of the 2025 project
- Date: 2026-12-14
- Status: Accepted
- Context: The source code of the 2025 version was lost. The system is rebuilt from its description: real-time audio and video between a camera and a computer on different networks, without a shared local network.
- Decision: New implementation as a tested Python package.

### P-002: Relay server instead of peer-to-peer
- Date: 2026-12-14
- Status: Accepted
- Options: WebSocket relay; WebRTC peer-to-peer (aiortc) with STUN/TURN; port forwarding or VPN.
- Decision: WebSocket relay.
- Rationale: Works behind any NAT, including mobile networks, because both sides only open outgoing connections. One small server to run. Easy to test end to end. WebRTC needs a TURN server for symmetric NAT anyway, which is also a relay, and adds much more complexity.
- Consequences: Media goes through the relay, so its bandwidth and the trust in it matter. Latency is a little higher than a direct P2P connection.

### P-003: Media format
- Date: 2026-12-14
- Status: Accepted
- Options: JPEG frames + raw PCM; H.264 + Opus.
- Decision: JPEG frames and 16 kHz mono 16-bit PCM in 20 ms chunks, each with a 9-byte header (kind, timestamp).
- Rationale: No native codec libraries are needed beyond OpenCV. Every frame decodes on its own, so dropping frames for slow viewers is trivial.
- Consequences: Higher bandwidth than a video codec (see README limits).

### P-004: Backpressure
- Date: 2026-12-14
- Status: Accepted
- Decision: Each viewer has a bounded queue. On overflow the oldest media packet is dropped, and control messages are always kept. The camera streams only while the relay reports at least one viewer.

### P-005: Authentication
- Date: 2026-12-14
- Status: Accepted
- Decision: Two shared bearer tokens (cameras, viewers), at least 32 characters, compared in constant time, sent in the `Authorization` header over TLS. A second camera with the same ID replaces the first (close code 4000), and the replaced agent stops instead of reconnecting.
- Consequences: No per-user accounts. Changing a token means updating every device.

### P-006: Desktop viewer
- Date: 2026-12-14
- Status: Accepted
- Options: PyQt5 desktop app; browser page; both.
- Decision: PyQt5 desktop viewer.
