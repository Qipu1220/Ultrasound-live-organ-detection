import asyncio
import json

from conftest import FakeDetector, FakeSource, eventually

from ultrasound_live.detector import DetectorError
from ultrasound_live.hub import Frame, Hub
from ultrasound_live.service import Link


def frame(jpeg=b"jpeg"):
    return Frame(jpeg, capture_ts=1)


async def connected(service):
    await service.connect("192.168.1.1", 5828)
    await eventually(lambda: service.state.device.status == "connected", "connected")


async def test_hub_slow_viewer_gets_only_the_newest_frame():
    hub = Hub()
    slow, fast = hub.subscribe(), hub.subscribe()
    for number in range(1, 101):
        hub.publish_frame(frame())
        assert (await fast.get())[1].seq == number
    assert (await slow.get())[1].seq == 100
    assert hub.latest.seq == 100


async def test_mailbox_delivers_state_then_frame_then_detection():
    hub = Hub()
    box = hub.subscribe()
    hub.publish("detection", "d")
    hub.publish_frame(frame())
    hub.publish("state", "s")
    assert [(await box.get())[0] for _ in range(3)] == ["state", "frame", "detection"]


async def test_probe_reconnects_after_failure_and_drop_until_disconnected(run_service):
    bad, first, second = FakeSource("no probe"), FakeSource(), FakeSource()
    service = run_service([bad, first, second])
    await service.connect("192.168.1.1", 1)
    await eventually(lambda: first.up, "first connection")
    first.up = False
    await eventually(lambda: second.up and service.state.device.status == "connected", "reconnection")
    await service.disconnect()
    assert bad.stopped and first.stopped and second.stopped
    assert service.state.device == Link("disconnected")


async def test_disconnect_drops_late_frames(run_service):
    source = FakeSource()
    service = run_service([source])
    await connected(service)
    source.sink(frame())
    await service.disconnect()
    source.sink(frame())
    assert service.hub.latest is None


async def test_ai_error_stays_visible_until_a_result_arrives(run_service):
    broken = True

    def respond(*_):
        if broken:
            raise DetectorError("model not found")
        return {}

    source = FakeSource()
    service = run_service([source], FakeDetector(respond))
    await connected(service)
    source.sink(frame())
    await eventually(lambda: service.state.ai == Link("error", "model not found"), "error")
    seen = service.hub.subscribe()
    await eventually(lambda: not service._retry_ai.is_set(), "retry")
    await asyncio.sleep(0.03)
    assert service.state.ai.status == "error" and "state" not in seen._items
    broken = False
    source.sink(frame())
    await eventually(lambda: service.state.ai == Link("connected"), "recovery")


async def test_selecting_a_model_uses_its_pipeline_and_retries_at_once(run_service):
    used = []

    def respond(_, model, generation):
        used.append((model.pipeline, generation))
        if model.name == "gallbladder":
            raise DetectorError("not found")
        return {}

    source = FakeSource()
    service = run_service([source], FakeDetector(respond), retry_delay=3600)
    service.select_model("gallbladder_supine")
    await connected(service)
    source.sink(frame())
    await eventually(lambda: service.state.ai.status == "error", "error")
    service.select_model("organs")
    await eventually(lambda: service.state.ai == Link("connected"), "recovery")
    source.sink(frame())
    await eventually(lambda: len(used) == 2, "second inference")
    assert [name for name, _ in used] == ["acr_gallbladder_supine_pipeline_orchestrator", "organs_inference_pipeline"]


async def test_result_of_the_previous_model_is_not_published(run_service):
    source = FakeSource()

    def respond(*_):
        service.select_model("gallbladder_lld")
        return {}

    service = run_service([source], FakeDetector(respond))
    await connected(service)
    box = service.hub.subscribe()
    source.sink(frame())
    await eventually(lambda: service.state.model == "gallbladder_lld", "model change")
    source.sink(frame())
    kinds = {}
    for _ in range(3):
        kind, item = await box.get()
        kinds.setdefault(kind, item)
    assert json.loads(kinds["detection"])["payload"]["step_generation"] == service.state.generation
