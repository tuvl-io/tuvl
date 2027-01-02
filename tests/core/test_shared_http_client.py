"""The process-wide HTTP clients keep no cookies: each request carries only what its caller gave it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

import httpx
import pytest

from tuvl.core.infra import http_client


class Server(asyncio.Protocol):
    """Answers every request (also one sent to it as a proxy) with a cookie, and keeps the headers it got."""

    seen: list[list[str]] = []

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def data_received(self, data: bytes) -> None:
        lines = data.decode().split("\r\n")
        self.seen.append([v for v in lines if v.lower().startswith(("cookie:", "authorization:"))])
        self.transport.write(  # type: ignore[attr-defined]
            b"HTTP/1.1 200 OK\r\nSet-Cookie: session=one; Path=/\r\nContent-Length: 0\r\n\r\n"
        )


@pytest.fixture
async def origin() -> AsyncIterator[str]:
    Server.seen = []
    server = await asyncio.get_running_loop().create_server(Server, "127.0.0.1", 0)
    yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    await http_client.aclose_all()
    server.close()


CLIENTS: dict[str, Callable[[str], httpx.AsyncClient]] = {
    "direct": lambda origin: http_client.get_http_client(),
    "proxied": lambda origin: http_client.get_proxied_http_client(origin),
}


@pytest.mark.parametrize("kind", CLIENTS)
async def test_a_cookie_from_one_answer_is_not_sent_with_the_next_request(
    origin: str, kind: str
) -> None:
    client = CLIENTS[kind](origin)
    for who in ("a", "b"):
        response = await client.get(f"{origin}/me", headers={"Authorization": who})
        assert response.cookies["session"] == "one"
    assert Server.seen == [["Authorization: a"], ["Authorization: b"]]
    assert not list(client.cookies.jar)


@pytest.mark.parametrize("kind", CLIENTS)
async def test_a_cookie_header_the_caller_gives_is_sent(origin: str, kind: str) -> None:
    client = CLIENTS[kind](origin)
    await client.get(f"{origin}/me", headers={"Cookie": "mine=1"})
    await client.get(f"{origin}/me")
    assert Server.seen == [["Cookie: mine=1"], []]
