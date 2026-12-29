import base64

import grpc
import pytest
import trustme

from ultrasound_live import triton_pb2 as pb
from ultrasound_live.config import TritonConfig
from ultrasound_live.detector import MODELS, DetectorError, ScenarioDetector, TritonDetector, extract_results
from ultrasound_live.hub import Frame

FRAME = Frame(b"\xff\xd8jpeg", capture_ts=1, microns_per_pixel=100)


class FakeTriton:
    """A local gRPC server that records what it receives."""

    def __init__(self) -> None:
        self.requests, self.metadata, self.missing = [], [], False

    async def live(self, _, context):
        self.metadata.append(dict(context.invocation_metadata()))
        return pb.ServerLiveResponse(live=True)

    async def infer(self, request, context):
        self.requests.append(request)
        if self.missing:
            await context.abort(grpc.StatusCode.NOT_FOUND, "Request for unknown model: 'x' is not found")
        text = b'{"0":{"results":[]}}'
        return pb.ModelInferResponse(raw_output_contents=[len(text).to_bytes(4, "little") + text])

    async def serve(self, credentials=None):
        server = grpc.aio.server()
        unary = grpc.unary_unary_rpc_method_handler
        handlers = {
            "ServerLive": unary(self.live, pb.ServerLiveRequest.FromString, pb.ServerLiveResponse.SerializeToString),
            "ModelInfer": unary(self.infer, pb.ModelInferRequest.FromString, pb.ModelInferResponse.SerializeToString),
        }
        server.add_registered_method_handlers("inference.GRPCInferenceService", handlers)
        server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler("inference.GRPCInferenceService", handlers),)
        )
        address = "127.0.0.1:0"
        port = server.add_secure_port(address, credentials) if credentials else server.add_insecure_port(address)
        await server.start()
        return server, f"127.0.0.1:{port}"


@pytest.fixture
async def triton():
    fake, servers = FakeTriton(), []

    async def serve(credentials=None):
        server, url = await fake.serve(credentials)
        servers.append(server)
        return url

    fake.start = serve
    yield fake
    for server in servers:
        await server.stop(None)


async def test_triton_sends_the_original_jpeg_to_the_pipeline(triton):
    detector = await TritonDetector.connect(TritonConfig(url=await triton.start()))
    assert await detector.detect(FRAME, MODELS["gallbladder_lld"], 1) == {"0": {"results": []}}
    request = triton.requests[0]
    assert request.model_name == "acr_gallbladder_lld_pipeline_orchestrator"
    assert list(request.raw_input_contents) == [FRAME.jpeg]
    assert (request.inputs[0].name, request.inputs[0].datatype) == ("raw_images", "UINT8")
    assert list(request.inputs[0].shape) == [1, len(FRAME.jpeg)]
    assert request.outputs[0].name == "results_json"
    # The page recognizes this text and explains it.
    triton.missing = True
    with pytest.raises(DetectorError, match="unknown model:"):
        await detector.detect(FRAME, MODELS["organs"], 1)
    await detector.close()


async def test_triton_unreachable_reports_health_check():
    with pytest.raises(DetectorError, match="triton health check"):
        await TritonDetector.connect(TritonConfig(url="127.0.0.1:1"))


async def test_triton_tls_private_certificate(triton, tmp_path):
    authority = trustme.CA()
    certificate = authority.issue_cert("triton.internal", "127.0.0.1")
    key, chain = certificate.private_key_pem.bytes(), certificate.cert_chain_pems[0].bytes()
    url = await triton.start(grpc.ssl_server_credentials([(key, chain)]))
    ca_file = tmp_path / "ca.pem"
    authority.cert_pem.write_to_path(ca_file)

    with pytest.raises(DetectorError):
        await TritonDetector.connect(TritonConfig(url=url, use_tls=True))
    for options in ({"ca_file": str(ca_file)}, {"tls_skip_verify": True}):
        login = {"username": "user", "password": "pass"}
        detector = await TritonDetector.connect(TritonConfig(url=url, use_tls=True, **login, **options))
        await detector.close()
        assert triton.metadata[-1]["authorization"] == "Basic " + base64.b64encode(b"user:pass").decode()


@pytest.mark.parametrize(
    "raw", [b"", b"\x05\0\0\0{}", b"\x02\0\0\0no", b"\x02\0\0\0[]", b"\x07\0\0\0" + b'{"a":NaN}'[:7]]
)
def test_invalid_results_are_rejected(raw):
    with pytest.raises(DetectorError):
        extract_results(pb.ModelInferResponse(raw_output_contents=[raw]))


def test_results_from_bytes_contents():
    response = pb.ModelInferResponse()
    response.outputs.add(name="results_json").contents.bytes_contents.append(b'{"0":{}}')
    assert extract_results(response) == {"0": {}}
    response.outputs[0].contents.bytes_contents[0] = b'[{"schema_version":2}]'
    assert extract_results(response) == [{"schema_version": 2}]
    with pytest.raises(DetectorError, match="not found"):
        extract_results(pb.ModelInferResponse())


async def test_scenarios_match_what_the_page_expects():
    detector = ScenarioDetector(delay=0)
    for name, model in MODELS.items():
        for _ in range(20):
            step = (await detector.detect(FRAME, model, 1))["0"]
        result = step["results"][0]
        assert len(result["bbox"]) == 4
        if name == "organs":
            assert step["output_type"] == "detection" and result["metadata"][0]["class_name"] == "stone"
            assert step["doppler"] == {"doppler": True}
        else:
            height, width = result["metadata"]["seg_mask_shape"]
            mask = base64.b64decode(result["metadata"]["seg_mask_b64"])
            assert step["output_type"] == "segmentation" and len(mask) == width * height and any(mask)
        assert ("measurement" in result) == (name == "gallbladder_lld")
        if name == "gallbladder_lld":
            assert result["measurement"]["length_px"] == 320 and result["measurement"]["length_mm"] == 32
            assert result["measurement"]["length_line"] == [[160, 240], [480, 240]]
