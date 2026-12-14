from __future__ import annotations

import logging
from threading import Lock

logger = logging.getLogger(__name__)

SAMPLE_BYTES = 2
TARGET_MS = 120
MAX_MS = 600


class JitterBuffer:
    def __init__(self, frame_bytes: int, target_bytes: int, max_bytes: int) -> None:
        if frame_bytes <= 0 or target_bytes < 0 or max_bytes < target_bytes:
            raise ValueError("Invalid jitter buffer sizes")
        self._frame_bytes = frame_bytes
        self._target = target_bytes - target_bytes % frame_bytes
        self._max = max_bytes
        self._data = bytearray()
        self._primed = False
        self._lock = Lock()
        self.dropped_bytes = 0
        self.underruns = 0

    @classmethod
    def for_format(
        cls, sample_rate: int, channels: int, target_ms: int = TARGET_MS, max_ms: int = MAX_MS
    ) -> JitterBuffer:
        frame_bytes = SAMPLE_BYTES * channels
        bytes_per_ms = sample_rate * frame_bytes / 1000
        return cls(frame_bytes, int(bytes_per_ms * target_ms), int(bytes_per_ms * max_ms))

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def push(self, chunk: bytes) -> None:
        with self._lock:
            self._data += chunk
            if len(self._data) > self._max:
                excess = len(self._data) - self._target
                excess -= excess % self._frame_bytes
                del self._data[:excess]
                self.dropped_bytes += excess
            if not self._primed and len(self._data) >= self._target:
                self._primed = True

    def read(self, size: int) -> bytes:
        with self._lock:
            if not self._primed:
                return bytes(size)
            chunk = bytes(self._data[:size])
            del self._data[:size]
            if len(chunk) < size:
                self._primed = False
                self.underruns += 1
                chunk += bytes(size - len(chunk))
            return chunk

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._primed = False


class AudioPlayer:
    def __init__(self) -> None:
        self._lock = Lock()
        self._stream = None
        self._buffer: JitterBuffer | None = None
        self._muted = False

    @property
    def available(self) -> bool:
        return self._stream is not None

    def configure(self, sample_rate: int, channels: int) -> None:
        self.close()
        if sample_rate <= 0 or channels <= 0:
            return
        buffer = JitterBuffer.for_format(sample_rate, channels)
        try:
            import sounddevice

            stream = sounddevice.RawOutputStream(
                samplerate=sample_rate,
                channels=channels,
                dtype="int16",
                callback=self._callback,
            )
        except Exception as exc:
            logger.warning("Audio output unavailable: %s", exc)
            return
        with self._lock:
            self._buffer = buffer
            self._stream = stream
        stream.start()

    def push(self, pcm: bytes) -> None:
        buffer = self._buffer
        if buffer is not None and not self._muted:
            buffer.push(pcm)

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        buffer = self._buffer
        if muted and buffer is not None:
            buffer.clear()

    def _callback(self, outdata, _frames, _time_info, _status) -> None:
        buffer = self._buffer
        size = len(outdata)
        outdata[:] = buffer.read(size) if buffer is not None else bytes(size)

    def close(self) -> None:
        with self._lock:
            stream, self._stream, self._buffer = self._stream, None, None
        if stream is not None:
            stream.stop()
            stream.close()
