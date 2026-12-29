"""Clarius probe through the Cast SDK's C library.

The SDK also ships a Python module, but it carries a second copy of Qt next to the one in libcast,
which macOS warns can crash. Calling libcast directly avoids that and works on any Python version.
"""

import asyncio
import ctypes as c
import logging
import platform
import queue
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path

from .hub import Frame
from .source import Sink, SourceError, now_us

log = logging.getLogger(__name__)

WIDTH, HEIGHT = 640, 480
CONNECT_TIMEOUT = 5
DISCONNECT_TIMEOUT = 3
FORMAT_JPEG = 2

SDK_ROOT = Path(__file__).resolve().parents[2] / "third_party" / "clarius-cast"
LIBRARIES = {
    ("Darwin", "arm64"): SDK_ROOT / "macos-arm64" / "libcast.dylib",
    ("Linux", "aarch64"): SDK_ROOT / "linux-aarch64" / "libcast.so",
}


class ProcessedImageInfo(c.Structure):
    """CusProcessedImageInfo up to `format`; the depth gain points after it are not used."""

    _fields_ = [
        ("width", c.c_int),
        ("height", c.c_int),
        ("bits_per_pixel", c.c_int),
        ("image_size", c.c_int),
        ("microns_per_pixel", c.c_double),
        ("origin_x", c.c_double),
        ("origin_y", c.c_double),
        ("tm", c.c_longlong),
        ("angle", c.c_double),
        ("fps", c.c_double),
        ("overlay", c.c_int),
        ("format", c.c_int),
    ]


ConnectFn = c.CFUNCTYPE(None, c.c_int, c.c_int, c.c_int)
ReturnFn = c.CFUNCTYPE(None, c.c_int)
ImageFn = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(ProcessedImageInfo), c.c_int, c.c_void_p)
ErrorFn = c.CFUNCTYPE(None, c.c_char_p)


class InitParams(c.Structure):
    """CusInitParams. Callbacks that are not used stay null."""

    _fields_ = [
        ("argc", c.c_int),
        ("argv", c.c_void_p),
        ("store_dir", c.c_char_p),
        ("new_processed_image", ImageFn),
        ("new_raw_image", c.c_void_p),
        ("new_spectral_image", c.c_void_p),
        ("new_image_ready", c.c_void_p),
        ("new_imu_data", c.c_void_p),
        ("freeze", c.c_void_p),
        ("button", c.c_void_p),
        ("progress", c.c_void_p),
        ("error", ErrorFn),
        ("width", c.c_int),
        ("height", c.c_int),
    ]


class Cast:
    """The Cast library is a process singleton, so there is one of these per process.

    All calls go through one worker thread. Callbacks arrive on the SDK's own threads and the
    callback objects live as long as the process, so the SDK never holds a dangling pointer.
    """

    def __init__(self, path: Path) -> None:
        self._lib = lib = c.CDLL(str(path))
        lib.castDefaultInitParams.argtypes = []
        lib.castDefaultInitParams.restype = InitParams
        lib.castInit.argtypes = [c.POINTER(InitParams)]
        lib.castConnect.argtypes = [c.c_char_p, c.c_uint, c.c_char_p, ConnectFn]
        lib.castDisconnect.argtypes = [ReturnFn]
        lib.castSetFormat.argtypes = [c.c_int]
        lib.castSetOutputSize.argtypes = [c.c_int, c.c_int]
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="clarius")
        self._connect_result: queue.Queue[tuple[int, int]] = queue.Queue()
        self._return_result: queue.Queue[int] = queue.Queue()
        self._sink_lock = threading.Lock()
        self._sink: Callable[[bytes, float], None] | None = None
        self._on_connect = ConnectFn(lambda port, _imu, sw_match: self._connect_result.put((port, sw_match)))
        self._on_return = ReturnFn(self._return_result.put)
        self._on_image = ImageFn(self._image)
        self._on_error = ErrorFn(lambda text: log.error("Clarius SDK: %s", (text or b"").decode(errors="replace")))

    async def run(self, function: Callable, *args):
        return await asyncio.get_running_loop().run_in_executor(self._thread, function, *args)

    def set_sink(self, sink: Callable[[bytes, float], None] | None) -> None:
        with self._sink_lock:
            self._sink = sink

    def _image(self, data, info, _count, _positions) -> None:
        if not data or not info:
            return
        info = info.contents
        if info.format != FORMAT_JPEG or (info.width, info.height) != (WIDTH, HEIGHT) or info.image_size <= 0:
            return
        with self._sink_lock:
            if self._sink:
                self._sink(c.string_at(data, info.image_size), info.microns_per_pixel)

    def init(self, store_dir: Path) -> None:
        store_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        params = self._lib.castDefaultInitParams()
        params.store_dir = str(store_dir.resolve()).encode()
        params.width, params.height = WIDTH, HEIGHT
        params.new_processed_image = self._on_image
        params.error = self._on_error
        if self._lib.castInit(c.byref(params)) != 0:
            raise SourceError("failed to initialize the Clarius SDK")

    def connect(self, ip: str, port: int) -> None:
        if self._lib.castSetFormat(FORMAT_JPEG) != 0 or self._lib.castSetOutputSize(WIDTH, HEIGHT) != 0:
            raise SourceError("failed to set the Clarius image format")
        _drain(self._connect_result)
        failed = SourceError("failed to connect to the Clarius probe")
        # "research" skips certificate authentication.
        if self._lib.castConnect(ip.encode(), port, b"research", self._on_connect) != 0:
            raise failed
        try:
            udp_port, sw_match = self._connect_result.get(timeout=CONNECT_TIMEOUT)
        except queue.Empty:
            raise failed from None
        if udp_port < 0:
            raise failed
        if sw_match != 0:
            log.warning("Clarius App and Cast SDK versions differ")

    def is_connected(self) -> bool:
        return self._lib.castIsConnected() == 1

    def shutdown(self) -> None:
        _drain(self._return_result)
        if self._lib.castDisconnect(self._on_return) == 0:
            try:
                self._return_result.get(timeout=DISCONNECT_TIMEOUT)
            except queue.Empty:
                log.warning("Clarius SDK did not confirm the disconnect")
        if self._lib.castDestroy() != 0:
            log.warning("failed to destroy the Clarius SDK")


def _drain(results: queue.Queue) -> None:
    while not results.empty():
        results.get_nowait()


@cache
def load_cast() -> Cast:
    path = LIBRARIES.get((platform.system(), platform.machine()))
    if path is None:
        raise SourceError("Clarius SDK unavailable: it supports macOS arm64 and Linux arm64 only")
    if not path.exists():
        raise SourceError("Clarius SDK unavailable: run tools/setup-cast.sh")
    try:
        return Cast(path)
    except OSError as error:
        raise SourceError(f"Clarius SDK unavailable: {error}") from None


class ClariusSource:
    def __init__(self, ip: str, port: int, store_dir: str) -> None:
        self._ip, self._port, self._store_dir = ip, port, Path(store_dir)
        self._cast: Cast | None = None

    async def start(self, sink: Sink) -> None:
        cast = load_cast()
        loop = asyncio.get_running_loop()

        def on_image(jpeg: bytes, microns_per_pixel: float) -> None:
            frame = Frame(jpeg, now_us(), WIDTH, HEIGHT, microns_per_pixel)
            loop.call_soon_threadsafe(sink, frame)

        await cast.run(cast.init, self._store_dir)
        self._cast = cast
        cast.set_sink(on_image)
        await cast.run(cast.connect, self._ip, self._port)

    async def connected(self) -> bool:
        return self._cast is not None and await self._cast.run(self._cast.is_connected)

    async def stop(self) -> None:
        if cast := self._cast:
            self._cast = None
            cast.set_sink(None)
            await cast.run(cast.shutdown)
