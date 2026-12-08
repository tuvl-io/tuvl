"""The /dev gate looks at the path the router matches: with a root path, at /dev only, and for WebSockets too."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.websockets import WebSocketDisconnect

from tuvl.core.config import settings
from tuvl.core.dev.artifacts import router as dev_router
from tuvl.core.dev.middleware import DevMiddleware

KEY = "dev-key-for-the-gate"


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setattr(settings, "tuvl_dev_api_key", KEY)
    app = FastAPI()
    app.include_router(dev_router)  # GET /dev/ping

    @app.get("/devices/{device_id}")
    async def device(device_id: str) -> dict[str, str]:
        return {"device": device_id}

    @app.websocket("/dev/socket")
    async def socket(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_text("open")
        await ws.close()

    app.add_middleware(DevMiddleware)
    return app


async def _get(
    app: FastAPI, path: str, *, root_path: str = "", host: str = "127.0.0.1", **kw
) -> int:
    transport = ASGITransport(app=app, root_path=root_path, client=(host, 50000))
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        return (await client.get(path, **kw)).status_code


async def test_a_root_path_does_not_skip_the_gate(app: FastAPI) -> None:
    assert await _get(app, "/x/dev/ping", root_path="/x") == 401
    assert await _get(app, "/x/dev/ping", root_path="/x", host="203.0.113.9") == 403
    auth = {"authorization": f"Bearer {KEY}"}
    assert await _get(app, "/x/dev/ping", root_path="/x", headers=auth) == 200


async def test_only_dev_and_what_is_under_it_is_gated(app: FastAPI) -> None:
    assert await _get(app, "/devices/7") == 200
    assert await _get(app, "/dev/ping") == 401
    assert await _get(app, "/dev") == 401


def test_a_websocket_under_dev_needs_the_key(app: FastAPI) -> None:
    client = TestClient(app, client=("127.0.0.1", 50000))
    with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect("/dev/socket"):
        pass
    assert refused.value.code == 1008
    with client.websocket_connect("/dev/socket", headers={"authorization": f"Bearer {KEY}"}) as ws:
        assert ws.receive_text() == "open"
