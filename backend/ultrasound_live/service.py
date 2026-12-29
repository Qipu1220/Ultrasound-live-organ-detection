"""Keeps the probe and Triton connected and publishes frames, state and detections.

All state is touched only on the event loop thread, so no locks are needed around it.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace

from .detector import MODELS, Detector, DetectorError
from .hub import Frame, Hub
from .source import FrameSource, SourceError

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Link:
    status: str  # disconnected | connecting | connected | error
    error: str = ""


@dataclass(frozen=True)
class State:
    device: Link = Link("disconnected")
    ai: Link = Link("connecting")
    model: str = "organs"
    # Changes whenever older detections stop being valid.
    generation: int = 0
    demo_source: bool = False
    demo_ai: bool = False


def encode(kind: str, payload: object) -> str:
    return json.dumps({"type": kind, "payload": payload}, separators=(",", ":"))


class Service:
    def __init__(
        self,
        open_source: Callable[[str, int], FrameSource],
        open_detector: Callable[[], Awaitable[Detector]],
        *,
        demo_source: bool = False,
        demo_ai: bool = False,
        retry_delay: float = 5.0,
        poll_interval: float = 1.0,
        inference_pause: float = 0.05,
    ) -> None:
        self._open_source = open_source
        self._open_detector = open_detector
        self._retry_delay = retry_delay
        self._poll_interval = poll_interval
        self._inference_pause = inference_pause
        self.state = State(demo_source=demo_source, demo_ai=demo_ai)
        self.hub = Hub()
        self._ai_task: asyncio.Task | None = None
        # Skips the retry delay after the user picks another model.
        self._retry_ai = asyncio.Event()
        # Serializes connect and disconnect; the Clarius SDK is a process singleton.
        self._link_lock = asyncio.Lock()
        self._link_stop = asyncio.Event()
        self._link_task: asyncio.Task | None = None

    def start(self) -> None:
        self._ai_task = asyncio.create_task(self._run_ai())

    async def close(self) -> None:
        await self.disconnect()
        if self._ai_task:
            self._ai_task.cancel()
            await asyncio.gather(self._ai_task, return_exceptions=True)

    def _update(self, **changes: object) -> None:
        state = replace(self.state, **changes)
        if state != self.state:
            self.state = state
            self.hub.publish("state", self.state_message())

    def state_message(self) -> str:
        return encode("state", asdict(self.state))

    # ---- controls ----

    def select_model(self, name: str) -> None:
        if name == self.state.model:
            return
        ai = self.state.ai
        if ai.status == "error":
            ai = Link("connecting")
            self._retry_ai.set()
        self._update(model=name, generation=self.state.generation + 1, ai=ai)

    async def connect(self, ip: str, port: int) -> None:
        async with self._link_lock:
            await self._disconnect()
            self._link_stop = asyncio.Event()
            self._update(device=Link("connecting"))
            self._link_task = asyncio.create_task(self._run_device(ip, port, self._link_stop))

    async def disconnect(self) -> None:
        async with self._link_lock:
            await self._disconnect()

    async def _disconnect(self) -> None:
        if self._link_task is None:
            return
        # The task is asked to stop rather than cancelled, so SDK calls always finish in order.
        self._link_stop.set()
        await asyncio.gather(self._link_task, return_exceptions=True)
        self._link_task = None
        self.hub.clear()
        self._update(device=Link("disconnected"), generation=self.state.generation + 1)

    # ---- probe ----

    async def _run_device(self, ip: str, port: int, stop: asyncio.Event) -> None:
        """Keeps the probe connected until the user disconnects."""

        def sink(frame: Frame) -> None:
            if not stop.is_set():
                self.hub.publish_frame(frame)

        while True:
            source = self._open_source(ip, port)
            try:
                await source.start(sink)
                if not stop.is_set():
                    self._update(device=Link("connected"))
                while not await _wait(stop, self._poll_interval):
                    if not await source.connected():
                        break
                error = "lost connection to the probe"
            except SourceError as failure:
                error = str(failure)
            except Exception:
                log.exception("probe failed")
                error = "unexpected probe error; see the server log"
            try:
                await source.stop()
            except Exception:
                log.exception("stop source")
            if stop.is_set():
                return
            log.warning("probe unavailable; retrying: %s", error)
            self.hub.clear()
            self._update(device=Link("error", error), generation=self.state.generation + 1)
            if await _wait(stop, self._retry_delay):
                return

    # ---- AI ----

    async def _run_ai(self) -> None:
        inference_failed = False
        while True:
            self._retry_ai.clear()
            detector = None
            try:
                detector = await self._open_detector()
                # A live server can still reject the model: keep that error until a result arrives.
                if not inference_failed:
                    self._update(ai=Link("connected"))
                await self._analyze(detector)
            except DetectorError as failure:
                error = str(failure)
            except Exception:
                log.exception("AI failed")
                error = "unexpected AI error; see the server log"
            finally:
                if detector:
                    await detector.close()
            log.error("AI unavailable; retrying: %s", error)
            self._update(ai=Link("error", error))
            retried_by_user = await _wait(self._retry_ai, self._retry_delay)
            inference_failed = detector is not None and not retried_by_user

    async def _analyze(self, detector: Detector) -> None:
        """Keeps one inference in flight and always analyzes the newest frame."""
        while True:
            _, frame = await self.hub.ai.get()
            generation, model = self.state.generation, MODELS[self.state.model]
            started = time.monotonic()
            result = await detector.detect(frame, model, generation)
            latency_ms = round((time.monotonic() - started) * 1000)
            self._update(ai=Link("connected"))
            if generation == self.state.generation and self.hub.latest:
                payload = {
                    "step_generation": generation,
                    "frame_seq": frame.seq,
                    "capture_ts": frame.capture_ts,
                    "latency_ms": latency_ms,
                    "microns_per_pixel": frame.microns_per_pixel,
                    "results": [{"class_name": model.name, "result": result}],
                }
                self.hub.publish("detection", encode("detection", payload))
            await asyncio.sleep(self._inference_pause)


async def _wait(event: asyncio.Event, seconds: float) -> bool:
    """Wait for the event for at most this long; return whether it was set."""
    try:
        await asyncio.wait_for(event.wait(), seconds)
        return True
    except TimeoutError:
        return False
