import asyncio
import json

import pytest

from remote_camera.aio import first_completed
from remote_camera.relay.hub import Hub, Outbox


def drain(outbox: Outbox) -> list:
    items = []
    while len(outbox):
        items.append(asyncio.run(outbox.get()))
    return items


def controls(items: list) -> list[dict]:
    return [json.loads(item) for item in items if isinstance(item, str)]


def test_outbox_drops_oldest_media_but_keeps_control_messages():
    outbox = Outbox(capacity=3)
    outbox.offer("control")
    outbox.offer(b"frame-1")
    outbox.offer(b"frame-2")
    outbox.offer(b"frame-3")
    assert drain(outbox) == ["control", b"frame-2", b"frame-3"]
    assert outbox.dropped == 1


def test_outbox_get_waits_for_items():
    async def scenario():
        outbox = Outbox(capacity=2)
        waiter = asyncio.ensure_future(outbox.get())
        await asyncio.sleep(0)
        assert not waiter.done()
        outbox.offer(b"x")
        return await asyncio.wait_for(waiter, 1)

    assert asyncio.run(scenario()) == b"x"


def test_viewer_gets_status_and_stream_info_on_join():
    hub = Hub()
    camera = hub.attach_camera("door")
    hub.set_stream_info("door", camera, '{"type":"stream_info"}')
    viewer = hub.add_viewer("door")
    items = drain(viewer)
    assert controls(items)[0] == {"type": "camera_status", "online": True}
    assert items[1] == '{"type":"stream_info"}'


def test_camera_is_told_how_many_viewers_watch():
    hub = Hub()
    camera = hub.attach_camera("door")
    first = hub.add_viewer("door")
    hub.add_viewer("door")
    hub.remove_viewer("door", first)
    counts = [message["count"] for message in controls(drain(camera.outbox))]
    assert counts == [0, 1, 2, 1]


def test_publish_fans_out_to_all_viewers_of_that_camera_only():
    hub = Hub()
    camera = hub.attach_camera("door")
    viewers = [hub.add_viewer("door"), hub.add_viewer("door")]
    other = hub.add_viewer("garage")
    assert hub.publish("door", camera, b"\x01packet") == 2
    for viewer in viewers:
        assert drain(viewer)[-1] == b"\x01packet"
    assert all(not isinstance(item, bytes) for item in drain(other))


def test_new_camera_supersedes_old_session():
    hub = Hub()
    old = hub.attach_camera("door")
    new = hub.attach_camera("door")
    assert old.superseded.is_set()
    viewer = hub.add_viewer("door")
    drain(viewer)
    assert hub.publish("door", old, b"\x01stale") == 0
    hub.detach_camera("door", old)
    assert hub.snapshot()[0].online
    hub.publish("door", new, b"\x01fresh")
    assert drain(viewer) == [b"\x01fresh"]


def test_detach_notifies_viewers_and_cleans_up_rooms():
    hub = Hub()
    camera = hub.attach_camera("door")
    viewer = hub.add_viewer("door")
    drain(viewer)
    hub.detach_camera("door", camera)
    assert controls(drain(viewer)) == [{"type": "camera_status", "online": False}]
    assert [(c.camera_id, c.online, c.viewers) for c in hub.snapshot()] == [("door", False, 1)]
    hub.remove_viewer("door", viewer)
    assert hub.snapshot() == []


def test_viewer_limit():
    hub = Hub(max_viewers_per_camera=1)
    assert hub.add_viewer("door") is not None
    assert hub.add_viewer("door") is None


def test_first_completed_returns_first_result_and_cancels_others():
    async def scenario():
        cancelled = asyncio.Event()

        async def slow():
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        async def fast():
            return 7

        result = await first_completed(slow(), fast())
        return result, cancelled.is_set()

    assert asyncio.run(scenario()) == (7, True)


def test_first_completed_propagates_errors():
    async def boom():
        raise RuntimeError("boom")

    async def scenario():
        await first_completed(boom(), asyncio.sleep(10))

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(scenario())
