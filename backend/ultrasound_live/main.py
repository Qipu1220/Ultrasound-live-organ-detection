import logging
import sys

import uvicorn

from .clarius import ClariusSource
from .config import Config, load_config
from .detector import Detector, ScenarioDetector, TritonDetector
from .server import create_app
from .service import Service
from .source import DemoSource, FrameSource


def build_service(config: Config) -> Service:
    """Wires the real probe and Triton, or their demo replacements."""

    def open_source(ip: str, port: int) -> FrameSource:
        return DemoSource() if config.demo_source else ClariusSource(ip, port, config.sdk_dir)

    async def open_detector() -> Detector:
        return ScenarioDetector() if config.demo_ai else await TritonDetector.connect(config.triton)

    return Service(open_source, open_detector, demo_source=config.demo_source, demo_ai=config.demo_ai)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        config = load_config()
    except ValueError as error:
        sys.exit(f"ultrasound-live: {error}")
    host = f"[{config.host}]" if ":" in config.host else config.host
    logging.getLogger(__name__).info("open http://%s:%d", host, config.port)
    uvicorn.run(
        create_app(build_service(config), config.password),
        host=config.host,
        port=config.port,
        log_config=None,
        access_log=False,
        proxy_headers=False,
        ws_max_size=1024,
        ws_per_message_deflate=False,  # JPEG does not compress further.
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
