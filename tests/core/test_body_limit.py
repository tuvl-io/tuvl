"""A cap on the size of a request body, enforced before the application has read it all."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tuvl.core.body_limit import BodyLimitMiddleware, lift_body_limit

pytestmark = pytest.mark.asyncio

LIMIT = 1024
MULTIPART = {"content-type": "multipart/form-data; boundary=x"}
reached: list[int] = []


class Credentials(BaseModel):
    token: str
    password: str


async def echo(request: Request) -> JSONResponse:
    body = await request.body()
    reached.append(len(body))
    return JSONResponse({"bytes": len(body)})


async def upload(request: Request) -> JSONResponse:
    lift_body_limit(request.scope)
    return await echo(request)


def client(limit: int = LIMIT, uncapped: tuple[str, ...] = ()) -> httpx.AsyncClient:
    app = Starlette(
        routes=[
            Route("/upload", upload, methods=["POST"]),
            Route("/{path:path}", echo, methods=["POST"]),
        ]
    )
    app.add_middleware(BodyLimitMiddleware, limit=limit, uncapped=uncapped)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture(autouse=True)
def _clear() -> None:
    reached.clear()


async def test_a_body_within_the_limit_passes() -> None:
    async with client() as c:
        response = await c.post("/x", content=b"a" * LIMIT)
    assert response.status_code == 200 and response.json() == {"bytes": LIMIT}


async def test_a_declared_length_over_the_limit_is_refused_without_reading_it() -> None:
    async with client() as c:
        response = await c.post("/x", content=b"a" * (LIMIT + 1))
    assert response.status_code == 413
    assert reached == []


async def test_a_chunked_body_over_the_limit_is_refused() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"a" * 300

    async with client() as c:
        response = await c.post("/x", content=chunks())  # no Content-Length to check
    assert response.status_code == 413
    assert reached == []


async def test_a_route_that_bounds_its_own_body_lifts_the_limit() -> None:
    async with client() as c:
        response = await c.post("/upload", content=b"a" * (LIMIT * 4), headers=MULTIPART)
    assert response.status_code == 200 and reached == [LIMIT * 4]


async def test_a_content_type_does_not_lift_the_limit() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"a" * 300

    async with client() as c:
        declared = await c.post("/x", content=b"a" * (LIMIT * 4), headers=MULTIPART)
        chunked = await c.post("/x", content=chunks(), headers=MULTIPART)
    assert declared.status_code == 413 and chunked.status_code == 413
    assert reached == []


async def test_only_a_declared_length_lifts_nothing_for_a_route_that_is_not_multipart() -> None:
    async with client() as c:
        response = await c.post("/upload", content=b"a" * (LIMIT * 4))
    assert response.status_code == 413 and reached == []


async def test_an_uncapped_path_is_not_capped_and_a_path_that_starts_like_it_is() -> None:
    big = b"a" * (LIMIT * 4)
    async with client(uncapped=("/dev",)) as c:
        assert (await c.post("/dev/text/specs/big.md", content=big)).status_code == 200
        assert (await c.post("/dev", content=big)).status_code == 200
        assert (await c.post("/devices/register", content=big)).status_code == 413
        assert (await c.post("/developer", content=big)).status_code == 413
    async with client() as c:  # outside dev mode the dev API is not there to exempt
        assert (await c.post("/dev/text/specs/big.md", content=big)).status_code == 413


async def test_the_answer_is_413_when_the_application_answers_the_cut_off_body_itself() -> None:
    app = FastAPI()

    @app.post("/auth/password/set")
    async def set_password(body: Credentials) -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(BodyLimitMiddleware, limit=LIMIT)
    seen = 0

    async def counting(scope: Any, receive: Any, send: Any) -> None:
        async def counted() -> Any:
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            return message

        await app(scope, counted, send)

    chunk, count = b"x" * 100_000, 50

    async def body() -> AsyncIterator[bytes]:
        for _ in range(count):
            yield chunk

    length = {"content-length": str(len(chunk) * count)}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=counting), base_url="http://test"
    ) as c:
        as_json = await c.post(
            "/auth/password/set",
            content=body(),
            headers={"content-type": "application/json", **length},
        )
        assert as_json.status_code == 413 and seen == 0
        as_form = await c.post(
            "/auth/password/set", content=body(), headers={**MULTIPART, **length}
        )
    assert as_form.status_code == 413
    assert as_form.json() == {"detail": f"The request body is larger than {LIMIT} bytes."}
    assert seen == len(chunk)  # cut off at the first chunk that went over


async def test_a_limit_of_zero_turns_it_off() -> None:
    async with client(limit=0) as c:
        response = await c.post("/x", content=b"a" * (LIMIT * 4))
    assert response.status_code == 200
