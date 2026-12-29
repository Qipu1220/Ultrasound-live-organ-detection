import asyncio

import pytest

from ultrasound_live.service import Service
from ultrasound_live.source import SourceError


class FakeSource:
    def __init__(self, error: str = "") -> None:
        self.error, self.sink, self.up, self.stopped = error, None, False, False

    async def start(self, sink):
        if self.error:
            raise SourceError(self.error)
        self.sink, self.up = sink, True

    async def connected(self):
        return self.up

    async def stop(self):
        self.up, self.stopped = False, True


class FakeDetector:
    """Calls `respond(frame, model, generation)`; it may raise."""

    def __init__(self, respond=None) -> None:
        self.respond = respond or (lambda *_: {"0": {"output_type": "detection", "results": []}})

    async def detect(self, frame, model, generation):
        return self.respond(frame, model, generation)

    async def close(self):
        pass


async def eventually(check, what="condition"):
    for _ in range(1500):
        if check():
            return
        await asyncio.sleep(0.002)
    raise AssertionError(f"timed out: {what}")


def make_service(sources, detector=None, retry_delay=0.005):
    remaining = list(sources)

    async def open_detector():
        return detector or FakeDetector()

    return Service(
        lambda ip, port: remaining.pop(0) if len(remaining) > 1 else remaining[0],
        open_detector,
        retry_delay=retry_delay,
        poll_interval=0.005,
        inference_pause=0,
    )


@pytest.fixture
async def run_service():
    started = []

    def run(*args, **kwargs):
        service = make_service(*args, **kwargs)
        service.start()
        started.append(service)
        return service

    yield run
    for service in started:
        await service.close()
