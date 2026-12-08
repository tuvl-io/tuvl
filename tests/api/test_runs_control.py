# ruff: noqa: F811 — fixtures are imported by name from test_runs_api
"""``POST /api/runs/{id}/abort``: a later steer or pause cannot replace the abort, and a waiting run ends aborted."""

from __future__ import annotations

import httpx
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from tests.api.test_runs_api import (  # noqa: F401 - fixtures
    ADMIN,
    MANAGER,
    OPERATOR,
    client,
    drain,
    host,
    token,
)
from tests.runtime.conftest import pg_engine  # noqa: F401 - fixture
from tuvl.runtime.host import RuntimeHost
from tuvl.runtime.models import SystemApproval


async def _approvals(host: RuntimeHost, run_id: str) -> list[str]:
    async with AsyncSession(host.engine) as s:
        rows = await s.execute(
            sa.select(SystemApproval.status).where(SystemApproval.run_id == run_id)  # type: ignore[arg-type]
        )
        return [r[0] for r in rows.all()]


async def test_a_steer_or_pause_after_an_abort_is_refused(
    client: httpx.AsyncClient, host: RuntimeHost
) -> None:
    queued = await client.post(
        "/api/workflows/slow/runs", params={"wait": "false"}, json={"input": {}}, headers=ADMIN
    )
    url = f"/api/runs/{queued.json()['run_id']}"
    assert (await client.post(f"{url}/abort", headers=OPERATOR)).status_code == 200
    steered = await client.post(f"{url}/steer", json={"message": "hurry"}, headers=OPERATOR)
    assert steered.status_code == 409 and "abort" in steered.json()["detail"]
    assert (await client.post(f"{url}/pause", headers=OPERATOR)).status_code == 409
    assert (
        await client.post(f"{url}/abort", headers=OPERATOR)
    ).status_code == 200  # again: harmless
    await drain(host)
    assert (await client.get(url, headers=ADMIN)).json()["status"] == "aborted"
    assert (await client.post(f"{url}/abort", headers=OPERATOR)).status_code == 409  # it has ended


async def test_an_aborted_waiting_run_ends_aborted_with_its_request_closed(
    client: httpx.AsyncClient, host: RuntimeHost
) -> None:
    waiting = (await client.post("/t/refund", json={"amount": 5}, headers=token("cust"))).json()
    url = f"/api/runs/{waiting['run_id']}"
    assert (await client.post(f"{url}/abort", headers=OPERATOR)).status_code == 200
    await drain(host)
    assert (await client.get(url, headers=ADMIN)).json()["status"] == "aborted"
    assert await _approvals(host, waiting["run_id"]) == ["cancelled"]
    assert (await client.get("/api/approvals", headers=MANAGER)).json() == []
