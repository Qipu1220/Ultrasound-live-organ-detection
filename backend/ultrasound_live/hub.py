"""Frames and the latest-only mailboxes that carry them to the AI and to each viewer.

Everything here runs on the event loop thread.
"""

import asyncio
import struct
from dataclasses import dataclass, replace

# version, type, seq, capture_ts (Unix microseconds), width, height, microns per pixel.
# frontend/src/protocol.ts reads this header.
FRAME_HEADER = struct.Struct("<BBIqHHf")


@dataclass(frozen=True)
class Frame:
    jpeg: bytes
    capture_ts: int
    width: int = 640
    height: int = 480
    microns_per_pixel: float = 0.0
    seq: int = 0

    def binary(self) -> bytes:
        header = FRAME_HEADER.pack(1, 1, self.seq, self.capture_ts, self.width, self.height, self.microns_per_pixel)
        return header + self.jpeg


class Mailbox:
    """Keeps only the newest message of each kind, so a slow reader skips instead of falling behind."""

    # Read order. State comes first because the page drops detections of another generation; a frame
    # comes before its detection because the analyzed-frames view looks the frame up.
    KINDS = ("state", "frame", "detection")

    def __init__(self) -> None:
        self._items: dict[str, object] = {}
        self._ready = asyncio.Event()

    def put(self, kind: str, item: object) -> None:
        self._items[kind] = item
        self._ready.set()

    def drop(self, kind: str) -> None:
        self._items.pop(kind, None)

    async def get(self) -> tuple[str, object]:
        while True:
            for kind in self.KINDS:
                if kind in self._items:
                    return kind, self._items.pop(kind)
            self._ready.clear()
            await self._ready.wait()


class Hub:
    def __init__(self) -> None:
        self.latest: Frame | None = None
        self._seq = 0
        self._viewers: set[Mailbox] = set()
        self.ai = Mailbox()

    def subscribe(self) -> Mailbox:
        box = Mailbox()
        self._viewers.add(box)
        return box

    def unsubscribe(self, box: Mailbox) -> None:
        self._viewers.discard(box)

    def publish_frame(self, frame: Frame) -> None:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        frame = replace(frame, seq=self._seq)
        self.latest = frame
        for box in (self.ai, *self._viewers):
            box.put("frame", frame)

    def publish(self, kind: str, text: str) -> None:
        for box in self._viewers:
            box.put(kind, text)

    def clear(self) -> None:
        """Forget frames of a connection that has ended."""
        self.latest = None
        for box in (self.ai, *self._viewers):
            box.drop("frame")
