import asyncio
import ctypes as c

import pytest

from ultrasound_live import clarius
from ultrasound_live.source import SourceError

INSTALLED = any(path.exists() for path in clarius.LIBRARIES.values())


def test_struct_layout_matches_the_header():
    # Offsets of the C structs in cast.h and cast_def.h on 64-bit platforms.
    assert clarius.ProcessedImageInfo.microns_per_pixel.offset == 16
    assert clarius.ProcessedImageInfo.format.offset == 68
    assert (clarius.InitParams.store_dir.offset, clarius.InitParams.width.offset) == (16, 96)
    assert c.sizeof(clarius.InitParams) == 104


async def test_missing_sdk_is_explained(monkeypatch, tmp_path):
    clarius.load_cast.cache_clear()
    monkeypatch.setattr(clarius, "LIBRARIES", {key: tmp_path / "none" for key in clarius.LIBRARIES})
    source = clarius.ClariusSource("127.0.0.1", 1, str(tmp_path))
    with pytest.raises(SourceError, match="SDK unavailable"):
        await source.start(lambda frame: None)
    await source.stop()


@pytest.mark.skipif(not INSTALLED, reason="Clarius SDK not installed")
async def test_real_sdk_reports_an_unreachable_probe_twice(tmp_path):
    for _ in range(2):  # The service retries, so init and destroy must be repeatable.
        source = clarius.ClariusSource("127.0.0.1", 1, str(tmp_path))
        with pytest.raises(SourceError, match="failed to connect"):
            await source.start(lambda frame: None)
        assert not await source.connected()
        await source.stop()


@pytest.mark.skipif(not INSTALLED, reason="Clarius SDK not installed")
async def test_image_callback_copies_jpeg_from_an_sdk_thread():
    clarius.load_cast.cache_clear()
    cast, received = clarius.load_cast(), []
    data = c.create_string_buffer(b"jpegdata", 8)
    info = clarius.ProcessedImageInfo(width=640, height=480, image_size=8, microns_per_pixel=100, format=2)
    pointer = c.cast(data, c.c_void_p)
    cast.set_sink(lambda *args: received.append(args))
    await asyncio.to_thread(cast._on_image, pointer, c.byref(info), 0, None)
    info.format = 0  # Uncompressed images are ignored.
    cast._on_image(pointer, c.byref(info), 0, None)
    cast.set_sink(None)
    info.format = 2
    cast._on_image(pointer, c.byref(info), 0, None)
    assert received == [(b"jpegdata", 100.0)]
