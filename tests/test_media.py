import cv2
import numpy as np
import pytest

from remote_camera.camera.sources import TestPatternSource, encode_jpeg, open_video_source
from remote_camera.viewer.audio import JitterBuffer


class Clock:
    def __init__(self) -> None:
        self.now = 1_765_000_000.0

    def __call__(self) -> float:
        return self.now


def test_test_pattern_has_requested_size_and_moves():
    clock = Clock()
    source = TestPatternSource(320, 240, clock=clock)
    first = source.read()
    clock.now += 0.5
    second = source.read()
    assert first.shape == (240, 320, 3)
    assert not np.array_equal(first, second)


def test_open_video_source_selects_test_pattern():
    assert isinstance(open_video_source("TEST", 64, 48, 10), TestPatternSource)


def test_encode_jpeg_produces_decodable_image_at_target_size():
    frame = np.full((480, 640, 3), 128, dtype=np.uint8)
    data = encode_jpeg(frame, 320, 240, 70)
    assert data[:2] == b"\xff\xd8"
    decoded = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape == (240, 320, 3)


def test_jitter_buffer_waits_until_primed():
    buffer = JitterBuffer(frame_bytes=2, target_bytes=8, max_bytes=32)
    buffer.push(b"\x01\x01\x01\x01")
    assert buffer.read(4) == bytes(4)
    buffer.push(b"\x02\x02\x02\x02")
    assert buffer.read(4) == b"\x01\x01\x01\x01"


def test_jitter_buffer_pads_on_underrun_and_reprimes():
    buffer = JitterBuffer(frame_bytes=2, target_bytes=4, max_bytes=32)
    buffer.push(b"\x05" * 4)
    assert buffer.read(6) == b"\x05" * 4 + bytes(2)
    assert buffer.underruns == 1
    buffer.push(b"\x06" * 2)
    assert buffer.read(2) == bytes(2)


def test_jitter_buffer_trims_to_target_when_full_keeping_frame_alignment():
    buffer = JitterBuffer(frame_bytes=2, target_bytes=4, max_bytes=8)
    buffer.push(bytes(range(10)))
    assert len(buffer) == 4
    assert buffer.dropped_bytes == 6
    assert buffer.read(4) == bytes([6, 7, 8, 9])


def test_jitter_buffer_for_format_and_clear():
    buffer = JitterBuffer.for_format(16000, 1, target_ms=100, max_ms=500)
    buffer.push(bytes(3200))
    assert buffer.read(10) == bytes(10)
    buffer.clear()
    assert len(buffer) == 0
    with pytest.raises(ValueError):
        JitterBuffer(frame_bytes=0, target_bytes=0, max_bytes=0)
