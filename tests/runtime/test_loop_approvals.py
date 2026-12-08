# ruff: noqa: F811 — fixtures are imported by name from test_loop_engine
"""A loop runs an approved tool call once, and an operator's abort inside a loop ends the run as ``aborted``."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - fixture
from tests.runtime.test_loop_engine import (  # noqa: F401 - fixtures and helpers
    LEAD,
    Script,
    _pending,
    agents,
    call,
    drive,
    events,
    get,
    start,
    workflows,
)
from tuvl import llm as llm_client
from tuvl.contract.schema import WorkflowDocument
from tuvl.runtime import human, queue
from tuvl.runtime.code import AGENT_REGISTRY
from tuvl.runtime.loop import decide_tool
from tuvl.runtime.models import SystemApproval, SystemRun

pytestmark = pytest.mark.asyncio

SENT: list[int] = []


async def _pay(inp: Any, ctx: Any) -> dict[str, Any]:
    """A tool with an effect outside the database: the payment leaves when this is called."""
    SENT.append(inp.amount)
    return {"refund_id": f"rf-{inp.amount}"}


def _turns(monkeypatch: pytest.MonkeyPatch, *items: Any) -> Script:
    """Scripted model turns; an exception in the list is raised at that call."""
    script = Script(*[i for i in items if not isinstance(i, Exception)])
    left = list(items)

    async def fake(**kwargs: Any) -> Any:
        item = left.pop(0)
        if isinstance(item, Exception):
            raise item
        return await script(**kwargs)

    monkeypatch.setattr(llm_client, "acompletion", fake)
    return script


async def _approvals(db: AsyncEngine, run_id: Any) -> list[SystemApproval]:
    async with AsyncSession(db) as s:
        rows = await s.exec(
            sa.select(SystemApproval)
            .where(SystemApproval.run_id == run_id)
            .order_by(SystemApproval.created_at)
        )  # type: ignore[call-overload,arg-type]
        return [r[0] for r in rows.all()]


async def test_an_approved_tool_call_runs_once_when_the_step_is_retried(
    pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    SENT.clear()
    monkeypatch.setitem(AGENT_REGISTRY, "refund", _pay)
    slow = llm_client.Timeout("the provider did not answer")
    _turns(
        monkeypatch,
        [call("issue_refund", amount=900)],  # needs approval
        slow,  # after the approved call the next turn times out: the step is retried
        [call("finish", outcome="resolved", resolution="handled")],
    )
    wfs = workflows(
        budget={
            "max_iterations": 6,
            "max_tool_calls": 6,
            "timeout": "30s",
            "retry": {"attempts": 2},
        }
    )
    run = await start(pg_engine, wfs)
    assert run.status == "waiting_approval" and SENT == []
    request = await _pending(pg_engine, run.id)
    async with AsyncSession(pg_engine) as s:
        await decide_tool(s, request.id, "approve", LEAD)
        await s.commit()
    await drive(pg_engine, wfs, owner="w2")
    final = await get(pg_engine, run.id)
    assert final.status == "completed", final.error
    assert SENT == [900]  # one approval, one payment
    calls = await events(pg_engine, run.id, "tool_call")
    assert [c["approved"] for c in calls] == [True]
    [approval] = await _approvals(pg_engine, run.id)
    assert approval.payload["consumed"]["value"]["outputs"] == {"refund_id": "rf-900"}


async def _abort_then(db: AsyncEngine, run_id: Any, control: dict[str, Any] | None) -> None:
    async with AsyncSession(db) as s:
        await human.abort_run(s, run_id)
        await s.commit()
    if control is not None:  # a later request written past the route (the route itself refuses it)
        async with AsyncSession(db) as s:
            await s.exec(sa.update(SystemRun).where(SystemRun.id == run_id).values(control=control))  # type: ignore[call-overload,arg-type]
            await s.commit()


@pytest.mark.parametrize("after", [None, {"action": "steer", "message": "go"}, {"action": "pause"}])
async def test_a_cancelled_tool_approval_ends_the_run_aborted(
    pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, after: dict[str, Any] | None
) -> None:
    SENT.clear()
    monkeypatch.setitem(AGENT_REGISTRY, "refund", _pay)
    _turns(
        monkeypatch,
        [call("issue_refund", amount=900)],
        [call("finish", outcome="resolved", resolution="handled")],
    )
    wfs = workflows()
    run = await start(pg_engine, wfs)
    assert run.status == "waiting_approval"
    await _abort_then(pg_engine, run.id, after)
    await drive(pg_engine, wfs, owner="w2")
    if after == {"action": "pause"}:  # the pause is honoured first; the cancelled request on resume
        from tuvl.runtime.loop import resume_paused

        assert (await get(pg_engine, run.id)).status == "paused" and SENT == []
        async with AsyncSession(pg_engine) as s:
            await resume_paused(s, run.id)
            await queue.requeue(s, run.id)
            await s.commit()
        await drive(pg_engine, wfs, owner="w3")
    final = await get(pg_engine, run.id)
    assert final.status == "aborted", final.error
    assert SENT == []  # nobody approved the payment
    assert [a.status for a in await _approvals(pg_engine, run.id)] == ["cancelled"]
    assert await events(pg_engine, run.id, "run_aborted")


def _without_route(wfs: dict[str, WorkflowDocument], signal: str) -> dict[str, WorkflowDocument]:
    data = wfs["wf"].model_dump(mode="json", by_alias=True)
    del data["spec"]["agents"][0]["routes"][signal]
    return {"wf": WorkflowDocument.model_validate(data)}


@pytest.mark.parametrize("routed", [True, False])
async def test_an_operators_abort_inside_a_loop_ends_the_run_aborted(
    pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, routed: bool
) -> None:
    """The reserved signal `aborted` stays the supervisor's: a route on it does not catch an operator."""
    wfs = workflows() if routed else _without_route(workflows(), "aborted")
    script = Script(
        [call("lookup_order", order_id="o-1")],
        [call("finish", outcome="resolved", resolution="ok")],
    )

    async def model(**kwargs: Any) -> Any:
        if not script.seen:  # the operator's abort arrives during the first model turn
            async with AsyncSession(pg_engine) as s:
                run_id = (await s.exec(sa.select(SystemRun.id))).one()[0]  # type: ignore[call-overload]
                await human.abort_run(s, run_id)
                await s.commit()
        return await script(**kwargs)

    monkeypatch.setattr(llm_client, "acompletion", model)
    run = await start(pg_engine, wfs)
    assert run.status == "aborted" and run.control is None
    assert await events(pg_engine, run.id, "run_aborted")
    assert not await events(pg_engine, run.id, "run_completed")


async def test_a_control_request_on_a_queued_run_is_kept_for_the_worker(
    pg_engine: AsyncEngine,
) -> None:
    """A run that is queued holds its abort until a worker claims it; nothing re-queues it twice."""
    wfs = workflows()
    async with AsyncSession(pg_engine) as s:
        from tuvl.runtime.runner import workflow_hash

        run_id = await queue.enqueue(
            s, workflow="wf", workflow_hash=workflow_hash(wfs["wf"]), trigger="test", input={}
        )
        await human.abort_run(s, run_id)
        await s.commit()
    assert (await get(pg_engine, run_id)).control == human.ABORT
    await drive(pg_engine, wfs, owner="w1")
    assert (await get(pg_engine, run_id)).status == "aborted"


async def test_a_retried_step_follows_the_child_its_workflow_tool_started(
    pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    SENT.clear()
    monkeypatch.setitem(AGENT_REGISTRY, "refund", _pay)
    child = WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "refund_flow", "description": "Issue a refund"},
            "spec": {
                "trigger": {"input": {"amount": "int"}},
                "agents": [
                    {
                        "id": "pay",
                        "description": "pay",
                        "engine": "code",
                        "code": {"run": "refund"},
                        "inputs": {"amount": "int"},
                        "outputs": {"refund_id": "str"},
                        "routes": {"default": "END"},
                    }
                ],
                "outputs": {"default": {"body": "{{ refund_id }}"}},
            },
        }
    )
    slow = llm_client.Timeout("the provider did not answer")
    _turns(
        monkeypatch,
        [call("refund_flow", amount=75)],
        slow,  # the step is retried; the model asks for the same call again
        [call("refund_flow", amount=75)],
        [call("finish", outcome="resolved", resolution="child ok")],
    )
    wfs = workflows(
        tools=[{"workflow": "refund_flow"}],
        extra={"refund_flow": child},
        budget={
            "max_iterations": 6,
            "max_tool_calls": 6,
            "timeout": "30s",
            "retry": {"attempts": 2},
        },
    )
    run = await start(pg_engine, wfs)
    assert run.status == "completed", run.error
    assert SENT == [75]  # one child, one payment
    async with AsyncSession(pg_engine) as s:
        kids = (await s.exec(sa.select(SystemRun).where(SystemRun.parent_run_id == run.id))).all()  # type: ignore[call-overload,arg-type]
    assert len(kids) == 1
