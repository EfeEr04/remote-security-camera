from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

import cv2
import numpy as np

logger = logging.getLogger(__name__)

TEST_PATTERN = "test"
COLOR_BARS = (
    (192, 192, 192),
    (0, 192, 192),
    (192, 192, 0),
    (0, 192, 0),
    (192, 0, 192),
    (0, 0, 192),
    (192, 0, 0),
)


class CaptureError(RuntimeError):
    pass


class VideoSource(Protocol):
    def read(self) -> np.ndarray | None: ...

    def close(self) -> None: ...


class AudioSource(Protocol):
    def start(self) -> None: ...

    def close(self) -> None: ...


class CaptureVideoSource:
    def __init__(self, source: str, width: int, height: int, fps: int) -> None:
        target: int | str = int(source) if source.isdigit() else source
        self._capture = cv2.VideoCapture(target)
        if not self._capture.isOpened():
            raise CaptureError(f"Cannot open video source {source!r}")
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        self._capture.set(cv2.CAP_PROP_FPS, fps)

    def read(self) -> np.ndarray | None:
        ok, frame = self._capture.read()
        return frame if ok else None

    def close(self) -> None:
        self._capture.release()


class TestPatternSource:
    __test__ = False

    def __init__(self, width: int, height: int, clock: Callable[[], float] = time.time) -> None:
        self._width = width
        self._height = height
        self._clock = clock
        self._background = np.zeros((height, width, 3), dtype=np.uint8)
        bar_width = width / len(COLOR_BARS)
        for index, color in enumerate(COLOR_BARS):
            start, end = int(index * bar_width), int((index + 1) * bar_width)
            self._background[:, start:end] = color

    def read(self) -> np.ndarray:
        frame = self._background.copy()
        now = self._clock()
        x = int((now * 120) % self._width)
        cv2.rectangle(
            frame, (x, 0), (min(x + 12, self._width - 1), self._height - 1), (255, 255, 255), -1
        )
        label = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")
        band_top = self._height - 56
        cv2.rectangle(frame, (0, band_top), (self._width - 1, self._height - 1), (20, 20, 20), -1)
        cv2.putText(
            frame,
            label,
            (16, self._height - 18),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        return frame

    def close(self) -> None:
        return None


class MicrophoneSource:
    def __init__(
        self,
        sample_rate: int,
        channels: int,
        frame_ms: int,
        device: str,
        on_chunk: Callable[[bytes], None],
    ) -> None:
        import sounddevice

        self._on_chunk = on_chunk
        self._stream = sounddevice.RawInputStream(
            samplerate=sample_rate,
            channels=channels,
            dtype="int16",
            blocksize=sample_rate * frame_ms // 1000,
            device=int(device) if device.isdigit() else (device or None),
            callback=self._callback,
        )

    def _callback(self, indata, _frames, _time_info, status) -> None:
        if status:
            logger.debug("Audio input status: %s", status)
        self._on_chunk(bytes(indata))

    def start(self) -> None:
        self._stream.start()

    def close(self) -> None:
        self._stream.stop()
        self._stream.close()


def open_video_source(source: str, width: int, height: int, fps: int) -> VideoSource:
    if source.lower() == TEST_PATTERN:
        return TestPatternSource(width, height)
    return CaptureVideoSource(source, width, height, fps)


def encode_jpeg(frame: np.ndarray, width: int, height: int, quality: int) -> bytes:
    if frame.shape[1] != width or frame.shape[0] != height:
        frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
    ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise CaptureError("JPEG encoding failed")
    return buffer.tobytes()
