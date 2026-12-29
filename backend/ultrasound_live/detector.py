"""Runs the abdomen models on Triton, or a mock of them for demos."""

import asyncio
import base64
import json
import random
import ssl
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Protocol

import grpc
import numpy as np
from cryptography import x509

from . import triton_pb2 as pb
from .config import TritonConfig, split_host_port
from .hub import Frame

MAX_MESSAGE = 50 * 1024 * 1024


@dataclass(frozen=True)
class Model:
    name: str  # the logical name sent to the page
    pipeline: str  # the model name on Triton
    scenario: str  # the mock used by --demo-ai
    organ: str


MODELS = {
    "organs": Model("organs", "organs_inference_pipeline", "kidney-happy", "kidney"),
    "gallbladder_lld": Model(
        "gallbladder", "acr_gallbladder_lld_pipeline_orchestrator", "gallbladder-lld", "gallbladder"
    ),
    "gallbladder_supine": Model(
        "gallbladder", "acr_gallbladder_supine_pipeline_orchestrator", "gallbladder-supine", "gallbladder"
    ),
}


class DetectorError(Exception):
    """A message that can be shown to the user."""


class Detector(Protocol):
    async def detect(self, frame: Frame, model: Model, generation: int) -> dict | list: ...
    async def close(self) -> None: ...


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")  # Browsers reject NaN and Infinity.


def extract_results(response: pb.ModelInferResponse) -> dict | list:
    """Read results_json, sent either as a length-prefixed raw tensor or as bytes_contents.

    Schema v2 is a list with one entry per image; the older format is an object keyed "0", "1"...
    The page reads both.
    """
    if response.raw_output_contents:
        raw = response.raw_output_contents[0]
        length = int.from_bytes(raw[:4], "little")
        if len(raw) < 4 or 4 + length > len(raw):
            raise DetectorError(f"raw output length mismatch: prefix={length} available={len(raw) - 4}")
        text = raw[4 : 4 + length]
    else:
        for output in response.outputs:
            if output.name == "results_json" and output.contents.bytes_contents:
                text = output.contents.bytes_contents[0]
                break
        else:
            raise DetectorError("results_json output not found in Triton response")
    try:
        result = json.loads(text, parse_constant=_reject_constant)
    except ValueError as error:
        raise DetectorError("Triton returned invalid results_json") from error
    entries = result if isinstance(result, list) else [result]
    if not entries or not all(isinstance(entry, dict) for entry in entries):
        raise DetectorError("Triton returned invalid results_json")
    return result


class TritonDetector:
    def __init__(self, channel: grpc.aio.Channel, config: TritonConfig) -> None:
        self._channel = channel
        self._timeout = config.timeout
        self._metadata = []
        if config.username:
            token = base64.b64encode(f"{config.username}:{config.password}".encode()).decode()
            self._metadata = [("authorization", f"Basic {token}")]
        service = "/inference.GRPCInferenceService/"
        self._live = channel.unary_unary(
            service + "ServerLive", pb.ServerLiveRequest.SerializeToString, pb.ServerLiveResponse.FromString
        )
        self._infer = channel.unary_unary(
            service + "ModelInfer", pb.ModelInferRequest.SerializeToString, pb.ModelInferResponse.FromString
        )

    @classmethod
    async def connect(cls, config: TritonConfig) -> "TritonDetector":
        options = [
            ("grpc.max_receive_message_length", MAX_MESSAGE),
            ("grpc.max_send_message_length", MAX_MESSAGE),
            ("grpc.keepalive_time_ms", 30_000),
            ("grpc.keepalive_timeout_ms", 5_000),
            ("grpc.keepalive_permit_without_calls", 1),
        ]
        if config.use_tls:
            credentials, tls_options = await _tls(config)
            channel = grpc.aio.secure_channel(config.url, credentials, options=options + tls_options)
        else:
            channel = grpc.aio.insecure_channel(config.url, options=options)
        detector = cls(channel, config)
        try:
            if not await detector.is_live():
                raise DetectorError("triton health check: server not live")
        except grpc.aio.AioRpcError as error:
            await detector.close()
            raise DetectorError(f"triton health check: {_describe(error)}") from None
        except BaseException:
            await detector.close()
            raise
        return detector

    async def is_live(self) -> bool:
        response = await self._live(pb.ServerLiveRequest(), timeout=2, metadata=self._metadata)
        return response.live

    async def detect(self, frame: Frame, model: Model, generation: int) -> dict | list:
        request = pb.ModelInferRequest(
            model_name=model.pipeline,
            inputs=[
                pb.ModelInferRequest.InferInputTensor(name="raw_images", datatype="UINT8", shape=[1, len(frame.jpeg)])
            ],
            outputs=[pb.ModelInferRequest.InferRequestedOutputTensor(name="results_json")],
            raw_input_contents=[frame.jpeg],
        )
        try:
            response = await self._infer(request, timeout=self._timeout, metadata=self._metadata)
        except grpc.aio.AioRpcError as error:
            raise DetectorError(f"triton inference failed: {_describe(error)}") from None
        return extract_results(response)

    async def close(self) -> None:
        await self._channel.close()


def _describe(error: grpc.aio.AioRpcError) -> str:
    return f"{error.code().name}: {error.details()}"


async def _tls(config: TritonConfig) -> tuple[grpc.ChannelCredentials, list]:
    if not config.tls_skip_verify:
        if not config.ca_file:
            return grpc.ssl_channel_credentials(), []
        try:
            roots = await asyncio.to_thread(Path(config.ca_file).read_bytes)
        except OSError as error:
            raise DetectorError(f"read TRITON_CA_FILE: {error.strerror}") from None
        if b"BEGIN CERTIFICATE" not in roots:
            raise DetectorError("TRITON_CA_FILE contains no certificates")
        return grpc.ssl_channel_credentials(roots), []
    # gRPC for Python cannot turn verification off, so trust whatever certificate the server shows now.
    host, port = split_host_port(config.url)
    try:
        pem = await asyncio.to_thread(ssl.get_server_certificate, (host, port), timeout=2)
    except OSError as error:
        raise DetectorError(f"triton health check: {error}") from None
    options = []
    if name := _certificate_name(pem):
        options.append(("grpc.ssl_target_name_override", name))
    return grpc.ssl_channel_credentials(pem.encode()), options


def _certificate_name(pem: str) -> str:
    """A name the certificate is valid for, so the host name check passes too."""
    certificate = x509.load_pem_x509_certificate(pem.encode())
    try:
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        found = [str(name.value) for name in names if isinstance(name, x509.DNSName | x509.IPAddress)]
    except x509.ExtensionNotFound:
        found = [str(name.value) for name in certificate.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
    return found[0].replace("*", "triton", 1) if found else ""


class ScenarioDetector:
    """Plays back a scripted result for each model. Only used with --demo-ai."""

    def __init__(self, delay: float = 0.08) -> None:
        self._delay = delay
        self._key: tuple[str, int] | None = None
        self._index = 0
        self._random = random.Random(0)

    async def detect(self, frame: Frame, model: Model, generation: int) -> dict:
        await asyncio.sleep(self._delay)
        if self._key != (model.scenario, generation):
            self._key, self._index, self._random = (model.scenario, generation), 0, random.Random(0)
        phase = self._phase(model.scenario)
        self._index += 1
        segmentation = model.name == "gallbladder"
        results = [] if phase.get("missing") else [self._result(phase, frame, model)]
        step = {"output_type": "segmentation" if segmentation else "detection", "results": results}
        if not segmentation:
            step["doppler"] = {"doppler": phase.get("doppler", False)}
        return {"0": step}

    async def close(self) -> None:
        pass

    def _phase(self, scenario: str) -> dict:
        path = resources.files(__package__) / "scenarios" / f"{scenario}.json"
        phases = json.loads(path.read_text())["phases"]
        index = self._index
        for phase in phases:
            if index < phase["frames"]:
                return phase
            index -= phase["frames"]
        return phases[-1]

    def _result(self, phase: dict, frame: Frame, model: Model) -> dict:
        (cx, cy), (w, h) = phase["center"], phase["size"]
        box = [(cx - w / 2) * frame.width, (cy - h / 2) * frame.height]
        box += [(cx + w / 2) * frame.width, (cy + h / 2) * frame.height]
        result = {"class_name": model.organ, "score": self._random.uniform(*phase["score"]), "bbox": box}
        if model.name != "gallbladder":
            labels = sorted(phase.get("labels", {}).items())
            result["metadata"] = [{"class_name": name, "score": score, "bbox": box} for name, score in labels]
            return result

        mask = np.zeros((120, 160), np.uint8)
        x = (np.arange(160) + 0.5) * frame.width / 160
        y = (np.arange(120) + 0.5) * frame.height / 120
        dx = (x - cx * frame.width) / (w * frame.width / 2)
        dy = (y - cy * frame.height) / (h * frame.height / 2)
        mask[dx**2 + dy[:, None] ** 2 <= 1] = 1
        result["metadata"] = {
            "view_type": phase["view_type"],
            "seg_mask_b64": base64.b64encode(mask.tobytes()).decode(),
            "seg_mask_shape": mask.shape,
        }
        if model.scenario == "gallbladder-lld":
            pixels = {"length": box[2] - box[0], "wall_thickness": 3.0, "diameter": box[3] - box[1]}
            millimeters = frame.microns_per_pixel / 1000 or None
            result["measurement"] = {f"{key}_px": value for key, value in pixels.items()} | {
                f"{key}_mm": millimeters and value * millimeters for key, value in pixels.items()
            }
            x, y = cx * frame.width, cy * frame.height
            wall_x = (box[0] + x) / 2
            result["measurement"] |= {
                "length_line": [[box[0], y], [box[2], y]],
                "wall_line": [[wall_x, box[1]], [wall_x, box[1] + 3]],
                "diameter_line": [[x, box[1]], [x, box[3]]],
            }
        return result
