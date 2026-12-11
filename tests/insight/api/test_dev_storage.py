"""Dev API: the Storage page's endpoints — list, check, browse — over a local store."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from tests.insight.dev_app import router
from tuvl.core.config import use_project


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    (tmp_path / "storage").mkdir()
    (tmp_path / "storage" / "files.yaml").write_text(
        "kind: Storage\nversion: v1\nmetadata: { name: files }\n"
        "spec: { provider: local, root: ./data/blobs, prefix: up/ }\n"
    )
    (tmp_path / "storage" / "cloud.yaml").write_text(
        "kind: Storage\nversion: v1\nmetadata: { name: cloud }\n"
        "spec: { provider: s3, bucket: b, access_key: '${NEEDED_KEY}', secret_key: '${NEEDED_SECRET:x}' }\n"
    )
    (tmp_path / "storage" / "bad.yaml").write_text(
        "kind: Storage\nversion: v1\nmetadata: { name: bad }\nspec: { provider: s3 }\n"
    )
    use_project(tmp_path)
    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://dev"
    ) as c:
        yield c


async def test_list_reports_stores_and_problems(client: httpx.AsyncClient) -> None:
    rows = {r["name"]: r for r in (await client.get("/dev/storage")).json()}
    assert rows["files"]["provider"] == "local" and rows["files"]["missing"] == []
    assert rows["cloud"]["missing"] == ["NEEDED_KEY"]
    assert "needs 'bucket'" in rows["bad"]["error"]


async def test_check_and_browse_roundtrip(client: httpx.AsyncClient, tmp_path: Path) -> None:
    checked = (await client.post("/dev/storage/files/check")).json()
    assert checked["ok"] is True
    assert [s["step"] for s in checked["steps"]] == [
        "list",
        "put",
        "head",
        "get",
        "create-only",
        "delete",
        "paging",
    ]
    (tmp_path / "data" / "blobs" / "up").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data" / "blobs" / "up" / "a.txt").write_text("hi")
    listed = (await client.get("/dev/storage/files/objects", params={"prefix": ""})).json()
    assert [o["key"] for o in listed["items"]] == ["a.txt"]
    assert listed["items"][0]["size"] == 2


async def test_unknown_or_invalid_store_is_404(client: httpx.AsyncClient) -> None:
    assert (await client.post("/dev/storage/nope/check")).status_code == 404
    assert (await client.post("/dev/storage/bad/check")).status_code == 404
    assert (
        await client.get("/dev/storage/files/objects", params={"prefix": "../x"})
    ).status_code == 400


async def test_storage_files_are_editable_as_text(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    body = "kind: Storage\nversion: v1\nmetadata: { name: new }\nspec: { provider: local }\n"
    saved = await client.put(
        "/dev/text/storage/new.yaml", content=body, headers={"content-type": "text/plain"}
    )
    assert saved.status_code == 200
    assert (tmp_path / "storage" / "new.yaml").read_text() == body
    assert "new.yaml" in (await client.get("/dev/text/storage")).json()


async def test_a_store_the_engine_cannot_load_is_refused_not_saved(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    before = (tmp_path / "storage" / "files.yaml").read_text()
    literal = (
        "kind: Storage\nversion: v1\nmetadata: { name: files }\n"
        "spec: { provider: s3, bucket: b, access_key: AKIA-LITERAL }\n"
    )
    refused = await client.put(
        "/dev/text/storage/files.yaml", content=literal, headers={"content-type": "text/plain"}
    )
    assert refused.status_code == 422
    assert "access_key must be an ${ENV_VAR} reference" in refused.json()["detail"]
    assert (tmp_path / "storage" / "files.yaml").read_text() == before

    nameless = "kind: Storage\nversion: v1\nspec: { provider: local }\n"
    refused = await client.put(
        "/dev/text/storage/files.yaml", content=nameless, headers={"content-type": "text/plain"}
    )
    assert refused.status_code == 422 and "metadata.name" in refused.json()["detail"]

    fixed = (
        "kind: Storage\nversion: v1\nmetadata: { name: bad }\nspec: { provider: s3, bucket: b }\n"
    )
    saved = await client.put(
        "/dev/text/storage/bad.yaml", content=fixed, headers={"content-type": "text/plain"}
    )
    assert saved.status_code == 200
    rows = {r["name"]: r for r in (await client.get("/dev/storage")).json()}
    assert rows["bad"]["error"] is None
