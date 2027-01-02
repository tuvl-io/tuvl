"""``tuvl follow run`` and ``tuvl run workflow`` against a real server: the exit code is the run's final state."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from typer.testing import CliRunner

from tests.api.test_runs_api import ADMIN, _code, _doc, drain
from tuvl.api.runs import router
from tuvl.cli import app as cli
from tuvl.runtime.code import AGENT_REGISTRY
from tuvl.runtime.host import RuntimeHost, set_host

TOKEN = ADMIN["Authorization"].removeprefix("Bearer ")


def _workflow(name: str, end: str) -> Any:
    return _doc(
        name,
        {
            "agents": [
                _code("charge", {"default": "decide"}, compensate="refund"),
                _code("decide", {"default": end}),
                _code("refund", {"default": "END"}),
            ],
            "outputs": {"default": {}, "undone": {"status": 500, "rollback": True}},
        },
    )


WORKFLOWS = {"keeps": _workflow("keeps", "END"), "undoes": _workflow("undoes", "END.undone")}


@pytest.fixture
async def served(
    pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[RuntimeHost, str]]:
    async def nothing(inp: Any, ctx: Any) -> dict[str, Any]:
        return {}

    for name in ("charge", "decide", "refund"):
        monkeypatch.setitem(AGENT_REGISTRY, name, nothing)
    host = RuntimeHost(pg_engine, workflows=WORKFLOWS, role="api")
    set_host(host)
    app = FastAPI()
    app.include_router(router)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    serving = asyncio.create_task(server._serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield host, f"http://127.0.0.1:{port}"
    server.should_exit = True
    await serving
    await host.stop()
    set_host(None)


@pytest.mark.parametrize(
    ("workflow", "status", "code"), [("keeps", "completed", 0), ("undoes", "compensated", 1)]
)
async def test_the_exit_code_is_the_final_state_of_the_run(
    served: tuple[RuntimeHost, str], workflow: str, status: str, code: int
) -> None:
    host, url = served
    command = ["run", "workflow", workflow, "--url", url, "--token", TOKEN]
    started = asyncio.create_task(asyncio.to_thread(CliRunner().invoke, cli, command))
    async with asyncio.timeout(20):
        while not started.done():
            await drain(host)
            await asyncio.sleep(0.05)
    result = started.result()
    assert result.exit_code == code, result.output
    assert "run_completed" in result.output

    run_id = result.output.split()[1]
    again = ["follow", "run", run_id, "--url", url, "--token", TOKEN]
    followed = await asyncio.to_thread(CliRunner().invoke, cli, again)
    assert followed.exit_code == code, followed.output
    assert (f"the run ended {status}" in followed.output) is bool(code)
