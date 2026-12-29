"""Where frames come from: the interface, and the simulated probe used by --demo-source."""

import asyncio
import io
import math
import time
from collections.abc import Callable
from typing import Protocol

import numpy as np
from PIL import Image

from .hub import Frame

Sink = Callable[[Frame], None]


class SourceError(Exception):
    """A message that can be shown to the user."""


class FrameSource(Protocol):
    async def start(self, sink: Sink) -> None:
        """Connect. The sink is then called on the event loop thread for every frame."""

    async def connected(self) -> bool: ...

    async def stop(self) -> None:
        """Release everything. Also called after start() failed."""


def now_us() -> int:
    return time.time_ns() // 1000


class DemoSource:
    COUNT, FPS = 30, 15

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    async def start(self, sink: Sink) -> None:
        frames = await asyncio.to_thread(lambda: [demo_jpeg(i / self.COUNT * math.tau) for i in range(self.COUNT)])
        self._task = asyncio.create_task(self._play(frames, sink))

    async def _play(self, frames: list[bytes], sink: Sink) -> None:
        index = 0
        while True:
            await asyncio.sleep(1 / self.FPS)
            sink(Frame(frames[index % self.COUNT], now_us()))
            index += 1

    async def connected(self) -> bool:
        return self._task is not None and not self._task.done()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None


def demo_jpeg(phase: float) -> bytes:
    """A synthetic fan-shaped image with one dark ellipse that drifts sideways."""
    y, x = np.mgrid[0:480, 0:640].astype(float)
    dx, dy = x - 320, y + 60
    radius = np.hypot(dx, dy)
    level = 95 - radius / 9
    ellipse = ((dx - 6 * math.sin(phase)) / 115) ** 2 + ((y - 240) / 65) ** 2
    level[ellipse < 1] = 22
    level[ellipse < 0.2] = 110
    level *= 0.55 + np.random.default_rng(int(phase * 1000)).random(level.shape) * 0.9
    level[(radius < 100) | (radius > 520) | (np.abs(np.arctan2(dx, dy)) > 0.62)] = 0
    buffer = io.BytesIO()
    Image.fromarray(level.clip(0, 255).astype(np.uint8)).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()
