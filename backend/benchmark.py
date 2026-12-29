"""Measures AI latency per model and the live stream end to end, and prints Markdown tables.

Uses generated images, so it needs Triton but no probe: TRITON_URL=host:8001 make bench
"""

import argparse
import asyncio
import io
import json
import math
import socket
import sys
import time
from dataclasses import replace
from statistics import mean, quantiles

import numpy as np
import uvicorn
import websockets
from PIL import Image, ImageFilter

from ultrasound_live.config import TritonConfig, load_config
from ultrasound_live.detector import MODELS, DetectorError, Model, TritonDetector
from ultrasound_live.hub import FRAME_HEADER, Frame
from ultrasound_live.main import build_service
from ultrasound_live.server import create_app
from ultrasound_live.source import demo_jpeg

WARM_UP = 5
OVERLAY_MAX_AGE_MS = 500  # MAX_OVERLAY_AGE_US in frontend/src/Viewer.tsx


def gallbladder_jpeg(phase: float) -> bytes:
    """A dark oval with a bright wall, which the gallbladder models detect, so that every stage of them runs."""
    y, x = np.mgrid[0:480, 0:640].astype(float)
    dx, dy = x - 320, y + 60
    radius = np.hypot(dx, dy)
    level = 105 - radius / 9
    u, v = dx - 4 * math.sin(phase), y - 230
    tilt = 0.35
    along, across = u * math.cos(tilt) + v * math.sin(tilt), v * math.cos(tilt) - u * math.sin(tilt)
    oval = np.hypot(along / (80 * (1 + along / 640)), across / 35)
    level[oval < 1.12] = 190
    level[oval < 1] = 3
    level[(oval >= 1.12) & (np.abs(dx) < 64) & (y > 230)] *= 1.5
    level *= 0.55 + np.random.default_rng(int(phase * 1000)).random(level.shape) * 0.9
    level[(radius < 100) | (radius > 520) | (np.abs(np.arctan2(dx, dy)) > 0.62)] = 0
    image = Image.fromarray(level.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def summary(values: list[float]) -> str:
    """p50 | p95 | max"""
    cuts = quantiles(values, n=20, method="inclusive")
    return f"{cuts[9]:.0f} | {cuts[18]:.0f} | {max(values):.0f}"


async def timed(call) -> tuple[float, object]:
    started = time.perf_counter()
    result = await call
    return (time.perf_counter() - started) * 1000, result


async def measure_model(detector: TritonDetector, model: Model, samples: int) -> str:
    draw = gallbladder_jpeg if model.name == "gallbladder" else demo_jpeg
    frames = [Frame(draw(i / 10 * math.tau), 0) for i in range(10)]
    times, found = [], 0
    for i in range(WARM_UP + samples):
        elapsed, result = await timed(detector.detect(frames[i % len(frames)], model, 0))
        if i >= WARM_UP:
            times.append(elapsed)
            steps = result if isinstance(result, list) else result.values()
            found += any(step.get("results") for step in steps)
    return f"{summary(times)} | {1000 / mean(times):.1f} | {found}/{samples}"


async def measure_models(config: TritonConfig, samples: int) -> None:
    detector = await TritonDetector.connect(config)
    try:
        # A health check does no work on the GPU, so it shows the share of the network.
        network = [(await timed(detector.is_live()))[0] for _ in range(20)]
        print("| Request | p50 ms | p95 ms | Max ms | Requests/s | Frames with a result |")
        print("| --- | --- | --- | --- | --- | --- |")
        print(f"| Health check (network only) | {summary(network)} | | |")
        for model in MODELS.values():
            print(f"| `{model.pipeline}` | {await measure_model(detector, model, samples)} |", flush=True)
    finally:
        await detector.close()


async def measure_stream(config, seconds: float) -> None:
    """Runs the real app and reads its WebSocket as the page does. Drawing in a browser is not included."""
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    service = build_service(config)
    options = uvicorn.Config(create_app(service), log_config=None, ws_max_size=1024, ws_per_message_deflate=False)
    server = uvicorn.Server(options)
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    frame_delays, result_ages, overlay = [], [], []
    try:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws", compression=None) as viewer:
            await service.connect("127.0.0.1", 1)
            analyzed_ts = started = None
            while started is None or time.monotonic() - started < seconds:
                message = await asyncio.wait_for(viewer.recv(), 10)
                now = time.time_ns() // 1000
                if isinstance(message, bytes):
                    capture_ts = FRAME_HEADER.unpack_from(message)[3]
                    if started:
                        frame_delays.append((now - capture_ts) / 1000)
                        overlay.append(capture_ts - analyzed_ts <= OVERLAY_MAX_AGE_MS * 1000)
                    continue
                event = json.loads(message)
                if event["type"] == "state" and event["payload"]["ai"]["status"] == "error":
                    raise DetectorError(event["payload"]["ai"]["error"])
                if event["type"] == "detection":
                    analyzed_ts = event["payload"]["capture_ts"]
                    if started:
                        result_ages.append((now - analyzed_ts) / 1000)
                    started = started or time.monotonic()  # The first result ends the warm-up.
            elapsed = time.monotonic() - started
    finally:
        server.should_exit = True
        await serving
    print(f"\n| Live stream, {seconds:.0f} s, kidney model | Result |")
    print("| --- | --- |")
    print(f"| Frames delivered per second | {len(frame_delays) / elapsed:.1f} |")
    print(f"| Frames analyzed per second | {len(result_ages) / elapsed:.1f} |")
    print(f"| Capture to WebSocket client, p50 / p95 / max ms | {summary(frame_delays).replace('|', '/')} |")
    print(f"| Capture to AI result, p50 / p95 / max ms | {summary(result_ages).replace('|', '/')} |")
    print(f"| Frames with an AI overlay (result under {OVERLAY_MAX_AGE_MS} ms old) | {mean(overlay):.0%} |")


async def run(args: argparse.Namespace, config) -> None:
    await measure_models(config.triton, args.samples)
    await measure_stream(config, args.seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--samples", type=int, default=60, help="timed requests per model")
    parser.add_argument("--seconds", type=float, default=20, help="length of the live stream test")
    args, rest = parser.parse_known_args()
    if args.samples < 2 or args.seconds <= 0:
        parser.error("--samples must be at least 2 and --seconds positive")
    try:
        config = replace(load_config(rest), demo_source=True, demo_ai=False)
        asyncio.run(run(args, config))
    except (DetectorError, ValueError) as error:
        sys.exit(f"benchmark: {error}")


if __name__ == "__main__":
    main()
