import json

import pytest
from conftest import FakeSource, make_service
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ultrasound_live.config import load_config
from ultrasound_live.hub import FRAME_HEADER, Frame
from ultrasound_live.server import create_app

URL = "http://127.0.0.1:8788"
WS = "ws://127.0.0.1:8788/ws"


@pytest.fixture
def page(tmp_path):
    (tmp_path / "index.html").write_text("<title>page</title>")
    return tmp_path


@pytest.fixture
def serve(page):
    clients = []

    def start(sources=None, password=""):
        app = create_app(make_service(sources or [FakeSource()]), password, page)
        client = TestClient(app, base_url=URL)
        client.__enter__()
        clients.append(client)
        return client

    yield start
    for client in clients:
        client.__exit__(None, None, None)


def test_stream_sends_frame_and_detection(serve):
    source = FakeSource()
    client = serve([source])
    with client.websocket_connect(WS) as socket:
        assert json.loads(socket.receive()["text"])["payload"]["device"]["status"] == "disconnected"
        connect = client.post("/api/connect", json={"ip": "192.168.1.1", "port": 5828}, headers={"Origin": URL})
        assert connect.status_code == 204
        frame = detection = None
        while not detection:
            message = socket.receive()
            if message.get("bytes"):
                frame = message["bytes"]
                continue
            event = json.loads(message["text"])
            if event["type"] == "state" and event["payload"]["device"]["status"] == "connected":
                client.portal.call(source.sink, Frame(b"jpeg", 1_700_000_000_000_000, 640, 480, 100.0))
            if event["type"] == "detection":
                detection = event["payload"]
        assert FRAME_HEADER.unpack(frame[:22]) == (1, 1, 1, 1_700_000_000_000_000, 640, 480, 100.0)
        assert frame[22:] == b"jpeg"
        assert detection["frame_seq"] == 1 and detection["results"][0]["class_name"] == "organs"


@pytest.mark.parametrize(
    "path, body",
    [
        ("/api/connect", {"ip": "clarius.local", "port": 1}),
        ("/api/connect", {"ip": "192.168.1.1", "port": 0}),
        ("/api/model", {"model": "other"}),
    ],
)
def test_invalid_input_is_rejected(serve, path, body):
    assert serve().post(path, json=body).status_code == 400


def test_oversized_body_is_rejected(serve):
    assert serve().post("/api/model", json={"model": "x" * 5000}).status_code == 413


def test_requests_from_other_websites_are_rejected(serve):
    client = serve()
    evil = {"Origin": "https://evil.example"}
    assert client.post("/api/disconnect", headers=evil).status_code == 403
    assert client.post("/api/disconnect", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert client.get("/").status_code == 200
    for headers in (evil, {"Host": "evil.example"}):
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(WS, headers=headers):
            pass


def test_password_protects_stream_and_controls(serve):
    client = serve(password="secret")
    controls = [("/api/disconnect", {}), ("/api/connect", {"ip": "192.168.1.1", "port": 1}), ("/api/model", {})]

    def locked():
        statuses = {client.post(path, json=body).status_code for path, body in controls}
        with pytest.raises(WebSocketDisconnect), client.websocket_connect(WS):
            pass
        return statuses == {401} and client.get("/api/session").json() == {"authenticated": False}

    assert locked()
    assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
    assert locked()
    response = client.post("/api/login", json={"password": "secret"})
    assert response.status_code == 204
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/session").json() == {"authenticated": True}
    assert client.post("/api/disconnect").status_code == 204
    with client.websocket_connect(WS) as socket:
        assert json.loads(socket.receive()["text"])["type"] == "state"


def test_security_headers(serve):
    headers = serve().get("/").headers
    assert "default-src 'self'" in headers["content-security-policy"] and headers["cache-control"] == "no-store"


def test_config_public_address_requires_password(monkeypatch):
    monkeypatch.delenv("LIVEVIEW_PASSWORD", raising=False)
    with pytest.raises(ValueError, match="LIVEVIEW_PASSWORD"):
        load_config(["--listen", "0.0.0.0:8788"])
    monkeypatch.setenv("LIVEVIEW_PASSWORD", "x")
    assert load_config(["--listen", "0.0.0.0:8788"]).password == "x"


def test_config_basic_auth_requires_tls(monkeypatch):
    monkeypatch.setenv("TRITON_USERNAME", "user")
    with pytest.raises(ValueError, match="TRITON_USE_TLS"):
        load_config([])
    monkeypatch.setenv("TRITON_USE_TLS", "true")
    monkeypatch.setenv("TRITON_TIMEOUT", "2.5s")
    assert load_config([]).triton.timeout == 2.5
