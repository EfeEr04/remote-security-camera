from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field

from remote_camera.protocol import ControlType, encode_control

Message = bytes | str


class Outbox:
    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("capacity must be positive")
        self._capacity = capacity
        self._items: deque[Message] = deque()
        self._ready = asyncio.Event()
        self.dropped = 0

    def __len__(self) -> int:
        return len(self._items)

    def offer(self, item: Message) -> None:
        if len(self._items) >= self._capacity:
            for index, existing in enumerate(self._items):
                if isinstance(existing, bytes):
                    del self._items[index]
                    self.dropped += 1
                    break
        self._items.append(item)
        self._ready.set()

    async def get(self) -> Message:
        while not self._items:
            self._ready.clear()
            await self._ready.wait()
        return self._items.popleft()


@dataclass(eq=False)
class CameraSession:
    outbox: Outbox
    superseded: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class Room:
    camera: CameraSession | None = None
    viewers: set[Outbox] = field(default_factory=set)
    stream_info: str | None = None


@dataclass(frozen=True)
class CameraSummary:
    camera_id: str
    online: bool
    viewers: int


class Hub:
    def __init__(
        self,
        viewer_queue_size: int = 64,
        camera_queue_size: int = 16,
        max_viewers_per_camera: int = 10,
    ) -> None:
        self._viewer_queue_size = viewer_queue_size
        self._camera_queue_size = camera_queue_size
        self._max_viewers = max_viewers_per_camera
        self._rooms: dict[str, Room] = {}

    def attach_camera(self, camera_id: str) -> CameraSession:
        room = self._rooms.setdefault(camera_id, Room())
        if room.camera is not None:
            room.camera.superseded.set()
        session = CameraSession(Outbox(self._camera_queue_size))
        room.camera = session
        room.stream_info = None
        session.outbox.offer(_viewers_message(len(room.viewers)))
        self._broadcast(room, _status_message(True))
        return session

    def detach_camera(self, camera_id: str, session: CameraSession) -> None:
        room = self._rooms.get(camera_id)
        if room is None or room.camera is not session:
            return
        room.camera = None
        room.stream_info = None
        self._broadcast(room, _status_message(False))
        self._discard_if_empty(camera_id)

    def set_stream_info(self, camera_id: str, session: CameraSession, message: str) -> None:
        room = self._rooms.get(camera_id)
        if room is None or room.camera is not session:
            return
        room.stream_info = message
        self._broadcast(room, message)

    def publish(self, camera_id: str, session: CameraSession, packet: bytes) -> int:
        room = self._rooms.get(camera_id)
        if room is None or room.camera is not session:
            return 0
        self._broadcast(room, packet)
        return len(room.viewers)

    def add_viewer(self, camera_id: str) -> Outbox | None:
        room = self._rooms.setdefault(camera_id, Room())
        if len(room.viewers) >= self._max_viewers:
            self._discard_if_empty(camera_id)
            return None
        outbox = Outbox(self._viewer_queue_size)
        outbox.offer(_status_message(room.camera is not None))
        if room.stream_info is not None:
            outbox.offer(room.stream_info)
        room.viewers.add(outbox)
        self._notify_camera(room)
        return outbox

    def remove_viewer(self, camera_id: str, outbox: Outbox) -> None:
        room = self._rooms.get(camera_id)
        if room is None or outbox not in room.viewers:
            return
        room.viewers.discard(outbox)
        self._notify_camera(room)
        self._discard_if_empty(camera_id)

    def snapshot(self) -> list[CameraSummary]:
        return [
            CameraSummary(camera_id, room.camera is not None, len(room.viewers))
            for camera_id, room in sorted(self._rooms.items())
        ]

    @staticmethod
    def _broadcast(room: Room, message: Message) -> None:
        for outbox in room.viewers:
            outbox.offer(message)

    @staticmethod
    def _notify_camera(room: Room) -> None:
        if room.camera is not None:
            room.camera.outbox.offer(_viewers_message(len(room.viewers)))

    def _discard_if_empty(self, camera_id: str) -> None:
        room = self._rooms.get(camera_id)
        if room is not None and room.camera is None and not room.viewers:
            del self._rooms[camera_id]


def _status_message(online: bool) -> str:
    return encode_control(ControlType.CAMERA_STATUS, online=online)


def _viewers_message(count: int) -> str:
    return encode_control(ControlType.VIEWERS, count=count)
