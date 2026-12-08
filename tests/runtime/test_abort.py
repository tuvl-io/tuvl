# ruff: noqa: F811 — fixtures are imported by name from test_runner
"""An operator's abort ends the run as ``aborted``: whenever it arrives, and for the runs under it too."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.test_runner import (  # noqa: F401 - fixtures and helpers
    _engine_registry,
    db,
    drive,
    get,
    run,
    start,
    workflow,
)
from tuvl.runtime import engines, human, journal, queue
from tuvl.runtime.engines import AgentResult, EngineContext
from tuvl.runtime.models import SystemApproval, SystemRun
from tuvl.runtime.runner import workflow_hash


def _review() -> dict[str, Any]:
    return {
        "id": "review",
        "description": "review",
        "engine": "human",
        "inputs": {"note": "str"},
        "outputs": {"approved": "bool"},
        "human": {"title": "Check", "show": ["note"], "route_on": "approved"},
        "routes": {"true": "END", "false": "END", "error": "END"},
    }


async def _approvals(db: AsyncEngine, run_id: Any) -> list[str]:
    async with AsyncSession(db) as s:
        rows = await s.exec(
            sa.select(SystemApproval.status).where(SystemApproval.run_id == run_id)  # type: ignore[call-overload,arg-type]
        )
        return [r[0] for r in rows.all()]


async def _abort(db: AsyncEngine, run_id: Any) -> None:
    """What ``POST /api/runs/{id}/abort`` does once it holds the run's row lock."""
    async with AsyncSession(db) as s:
        await human.abort_run(s, run_id)
        await s.commit()


async def test_an_abort_that_arrives_while_the_run_suspends_ends_it(db: AsyncEngine) -> None:
    real = engines.ENGINES["human"]

    async def human_with_abort_in_flight(agent: Any, view: Any, ctx: EngineContext) -> AgentResult:
        async with AsyncSession(db) as s:  # the abort lands while the run is still `running`
            await s.exec(
                sa.update(SystemRun).where(SystemRun.id == ctx.run_id).values(control=human.ABORT)
            )  # type: ignore[call-overload,arg-type]
            await s.commit()
        return await real(agent, view, ctx)

    engines.register_engine("human", human_with_abort_in_flight)
    try:
        result = await run(
            db, workflow(_review(), trigger={"input": {"note": "str"}}), {"note": "x"}
        )
    finally:
        engines.register_engine("human", real)
    assert result.status == "aborted" and result.control is None
    assert await _approvals(db, result.id) == []  # the request it was opening was not kept
    async with AsyncSession(db) as s:
        kinds = [e.type for e in await journal.events(s, result.id)]
    assert "run_aborted" in kinds


async def test_a_cancelled_request_ends_a_human_step_as_aborted(db: AsyncEngine) -> None:
    doc = workflow(_review(), trigger={"input": {"note": "str"}})
    waiting = await run(db, doc, {"note": "x"})
    assert waiting.status == "waiting_human"
    async with AsyncSession(db) as s:  # the abort's control lost (an old release, a manual edit)
        await human.cancel_pending(s, waiting.id)
        await queue.requeue(s, waiting.id)
        await s.commit()
    await drive(db, doc)
    assert (await get(db, waiting.id)).status == "aborted"


async def test_an_abort_reaches_the_runs_under_the_run(db: AsyncEngine) -> None:
    doc = workflow(_review(), trigger={"input": {"note": "str"}})
    parent = await start(db, doc, {"note": "parent"})
    async with AsyncSession(db) as s:
        child = await queue.enqueue(
            s, workflow="wf", workflow_hash=workflow_hash(doc), trigger="child:x", input={"note": "c"},
            parent_run_id=parent,
        )  # fmt: skip
        grandchild = await queue.enqueue(
            s, workflow="wf", workflow_hash=workflow_hash(doc), trigger="child:y", input={"note": "g"},
            parent_run_id=child,
        )  # fmt: skip
        await s.commit()
    await drive(db, doc)  # all three wait for a person
    for rid in (parent, child, grandchild):
        assert (await get(db, rid)).status == "waiting_human"
    await _abort(db, parent)
    await drive(db, doc)
    for rid in (parent, child, grandchild):
        final = await get(db, rid)
        assert final.status == "aborted" and final.control is None, (rid, final.error)
        assert await _approvals(db, rid) == ["cancelled"]


async def test_an_ended_run_is_not_touched_by_its_parents_abort(db: AsyncEngine) -> None:
    doc = workflow(_review(), trigger={"input": {"note": "str"}})
    parent = await start(db, doc, {"note": "parent"})
    async with AsyncSession(db) as s:
        done = await queue.enqueue(
            s,
            workflow="wf",
            workflow_hash=workflow_hash(doc),
            trigger="child:x",
            input={},
            parent_run_id=parent,
        )
        await s.exec(sa.update(SystemRun).where(SystemRun.id == done).values(status="completed"))  # type: ignore[call-overload,arg-type]
        await s.commit()
    await _abort(db, parent)
    finished = await get(db, done)
    assert finished.status == "completed" and finished.control is None


async def test_an_abort_whose_compensation_fails_is_reported_as_failed(db: AsyncEngine) -> None:
    """The status and the journal agree: the run ends `failed`, so the event (and the webhook) is `run_failed`."""
    from tests.runtime.test_runner import code, script

    @script("charged")
    async def _(view: dict, ctx: EngineContext) -> AgentResult:
        return AgentResult("default", outputs={"ref": "c-1"})

    @script("refund_breaks")
    async def _(view: dict, ctx: EngineContext) -> AgentResult:
        return AgentResult("error", error_type="http_error", message="refund service down")

    doc = workflow(
        code(
            "charged",
            {"default": "review", "error": "END"},
            outputs={"ref": "str"},
            compensate="refund_breaks",
        ),
        {**_review(), "inputs": {}, "human": {"title": "Check", "route_on": "approved"}},
        code("refund_breaks", {"default": "END"}, inputs={"ref": "str"}),
    )
    waiting = await run(db, doc)
    assert waiting.status == "waiting_human"
    await _abort(db, waiting.id)
    await drive(db, doc)
    final = await get(db, waiting.id)
    assert final.status == "failed" and final.error["compensation"] == "failed"  # type: ignore[index]
    async with AsyncSession(db) as s:
        kinds = [e.type for e in await journal.events(s, final.id)]
    assert "run_failed" in kinds and "run_aborted" not in kinds
