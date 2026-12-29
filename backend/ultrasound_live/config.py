"""Command-line flags, with environment variables as defaults."""

import argparse
import ipaddress
import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class TritonConfig:
    url: str = "localhost:8001"
    use_tls: bool = False
    username: str = ""
    password: str = field(default="", repr=False)
    ca_file: str = ""
    tls_skip_verify: bool = False
    timeout: float = 5.0


@dataclass(frozen=True)
class Config:
    host: str
    port: int
    password: str = field(repr=False)
    sdk_dir: str
    demo_source: bool
    demo_ai: bool
    triton: TritonConfig


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def split_host_port(address: str) -> tuple[str, int]:
    host, separator, port = address.rpartition(":")
    if not separator or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError(f"{address!r} must be host:port")
    return host.strip("[]"), int(port)


def _env_bool(name: str) -> bool:
    value = os.environ.get(name, "false").lower()
    if value in ("1", "t", "true"):
        return True
    if value in ("0", "f", "false"):
        return False
    raise ValueError(f"invalid {name}")


def _env_seconds(name: str, default: str) -> float:
    try:
        seconds = float(os.environ.get(name, default).removesuffix("s"))
    except ValueError:
        seconds = 0
    if not 0 < seconds < float("inf"):
        raise ValueError(f"invalid {name}")
    return seconds


def load_config(argv: list[str] | None = None) -> Config:
    env = os.environ.get
    parser = argparse.ArgumentParser(prog="ultrasound-live", description=__doc__)
    parser.add_argument(
        "--listen",
        default=env("LIVEVIEW_LISTEN", "127.0.0.1:8788"),
        help="web address; a non-loopback address requires LIVEVIEW_PASSWORD",
    )
    parser.add_argument("--triton", default=env("TRITON_URL", "localhost:8001"), help="Triton gRPC host:port")
    parser.add_argument(
        "--sdk-dir", default=env("LIVEVIEW_SDK_DIR", ".data/liveview"), help="working directory of the Clarius SDK"
    )
    parser.add_argument("--demo-source", action="store_true", help="use generated images instead of a Clarius probe")
    parser.add_argument("--demo-ai", action="store_true", help="use mock results instead of Triton")
    args = parser.parse_args(argv)

    host, port = split_host_port(args.listen)
    split_host_port(args.triton)
    password = env("LIVEVIEW_PASSWORD", "")
    if not is_loopback(host) and not password:
        raise ValueError("LIVEVIEW_PASSWORD is required when listening outside this machine")
    triton = TritonConfig(
        url=args.triton,
        use_tls=_env_bool("TRITON_USE_TLS"),
        username=env("TRITON_USERNAME", ""),
        password=env("TRITON_PASSWORD", ""),
        ca_file=env("TRITON_CA_FILE", ""),
        tls_skip_verify=_env_bool("TRITON_TLS_SKIP_VERIFY"),
        timeout=_env_seconds("TRITON_TIMEOUT", "5s"),
    )
    if triton.username and not triton.use_tls:
        raise ValueError("TRITON_USERNAME requires TRITON_USE_TLS=true")
    return Config(host, port, password, args.sdk_dir, args.demo_source, args.demo_ai, triton)
