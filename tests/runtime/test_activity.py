"""What a host that sleeps idle processes asks: is the engine busy, and when must it run next."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from tuvl.contract import registry
from tuvl.contract.schema import WorkflowDocument
from tuvl.core.engine import scheduler
from tuvl.runtime import activity, human, queue
from tuvl.runtime.activity import Activity
from tuvl.runtime.host import RuntimeHost, set_host
from tuvl.runtime.models import SystemApproval, SystemRun, SystemWebhookDelivery
from tuvl.webhooks import dispatcher

NIGHTLY = "0 2 * * *"
IDLE = Activity(busy=False, next_wake=None)


def _nightly() -> WorkflowDocument:
    return WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "nightly"},
            "spec": {
                "trigger": {"schedule": NIGHTLY},
                "agents": [
                    {
                        "id": "p",
                        "description": "d",
                        "engine": "pending",
                        "routes": {"default": "END"},
                    }
                ],
            },
        }
    )


def _hosted(engine: AsyncEngine) -> Iterator[RuntimeHost]:
    runtime = RuntimeHost(engine, workflows={"nightly": _nightly()}, role="api")
    set_host(runtime)
    try:
        yield runtime
    finally:
        set_host(None)


@pytest.fixture
def host(engine: AsyncEngine) -> Iterator[RuntimeHost]:
    yield from _hosted(engine)


@pytest.fixture
def pg_host(pg_engine: AsyncEngine) -> Iterator[RuntimeHost]:
    yield from _hosted(pg_engine)


async def add(engine: AsyncEngine, *rows: Any) -> None:
    async with AsyncSession(engine) as s:
        s.add_all(rows)
        await s.commit()


def run(status: str) -> SystemRun:
    return SystemRun(workflow="nightly", workflow_hash="h", trigger="api", status=status)


def approval(
    expires_at: datetime | None, *, status: str = "pending", run_id: uuid.UUID | None = None
) -> SystemApproval:
    return SystemApproval(
        run_id=run_id or uuid.uuid4(),
        agent_id="review",
        kind="human",
        status=status,
        expires_at=expires_at,
    )


def delivery(next_attempt_at: datetime, *, status: str = "pending") -> SystemWebhookDelivery:
    return SystemWebhookDelivery(
        run_id=uuid.uuid4(),
        workflow="nightly",
        webhook="audit",
        type="run.completed",
        seq=1,
        status=status,
        next_attempt_at=next_attempt_at,
    )


def soon(**delta: float) -> datetime:
    return datetime.now(UTC).replace(microsecond=0) + timedelta(**delta)


async def test_a_cron_app_with_no_run_is_idle_until_its_next_fire(
    pg_host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry, "WORKFLOWS", {"nightly": _nightly()})
    before = datetime.now(UTC)
    loop = asyncio.create_task(scheduler.scheduler_loop())
    try:
        report = await activity.current()  # straight away: the loop has not run a step yet
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
    assert report == Activity(busy=False, next_wake=scheduler.upcoming(NIGHTLY, 1, after=before)[0])
    assert report.next_wake is not None and report.next_wake.tzinfo is UTC


@pytest.mark.parametrize(
    ("status", "busy"),
    [
        ("queued", True),
        ("running", True),
        ("compensating", True),
        ("waiting_human", False),
        ("waiting_approval", False),
        ("paused", False),
        ("completed", False),
    ],
)
async def test_runs_in_progress_or_waiting_for_a_worker_are_busy(
    host: RuntimeHost, status: str, busy: bool
) -> None:
    await add(host.engine, run(status))
    assert await activity.current() == (
        Activity(busy=True, next_wake=None, reasons=("runs",)) if busy else IDLE
    )


async def test_an_approval_deadline_is_the_next_wake_when_it_comes_before_the_cron(
    host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    fire = soon(hours=6)
    monkeypatch.setattr(scheduler, "_next_wake", fire)
    await add(
        host.engine,
        approval(fire + timedelta(hours=1)),
        approval(None),
        approval(fire - timedelta(hours=3), status="approved"),
    )
    assert await activity.current() == Activity(busy=False, next_wake=fire)
    await add(host.engine, approval(fire - timedelta(hours=2)))
    assert await activity.current() == Activity(busy=False, next_wake=fire - timedelta(hours=2))


async def test_an_approval_past_its_deadline_is_busy_until_the_sweep_requeues_its_run(
    host: RuntimeHost,
) -> None:
    waiting = run("waiting_human")
    run_id = waiting.id
    await add(host.engine, waiting)
    await add(host.engine, approval(soon(seconds=-1), run_id=run_id))
    assert await activity.current() == Activity(busy=True, next_wake=None, reasons=("approvals",))
    async with AsyncSession(host.engine) as s:
        assert await human.expire_due(s) == 1
        await s.commit()
    assert (await activity.current()).reasons == ("runs",)


async def test_a_webhook_retry_is_busy_when_due_and_the_next_wake_when_later(
    host: RuntimeHost,
) -> None:
    retry = soon(minutes=10)
    await add(
        host.engine,
        delivery(retry),
        delivery(retry - timedelta(minutes=5), status="delivered"),
        delivery(retry - timedelta(minutes=5), status="dead"),
    )
    assert await activity.current() == Activity(busy=False, next_wake=retry)
    await add(host.engine, delivery(soon(seconds=-1)))
    assert await activity.current() == Activity(busy=True, next_wake=retry, reasons=("webhooks",))


async def test_a_notification_this_process_is_sending_is_busy(
    pg_host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(pg_host.engine, delivery(soon(seconds=-1)))
    started, release = asyncio.Event(), asyncio.Event()

    async def send(row: Any) -> dispatcher.Outcome:
        started.set()
        await release.wait()
        return dispatcher.Outcome(delivered=True, status=200)

    monkeypatch.setattr(dispatcher, "_send", send)
    sending = asyncio.create_task(dispatcher.dispatch_once(pg_host.engine))
    await started.wait()
    report = await activity.current()
    assert report.reasons == ("webhooks",)
    lease_end = report.next_wake
    assert lease_end is not None and lease_end > datetime.now(UTC)
    release.set()
    assert await sending == 1
    assert dispatcher.sending() == 0 and await activity.current() == IDLE


async def test_a_claim_committed_during_the_query_is_counted(
    pg_host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    claimed = delivery(soon(seconds=60))  # as a claim leaves it: the lease end reads as a retry
    await add(pg_host.engine, claimed)

    def claimed_meanwhile(*_a: Any) -> None:
        monkeypatch.setattr(dispatcher, "_sending", 1)

    event.listen(pg_host.engine.sync_engine, "before_cursor_execute", claimed_meanwhile)
    try:
        report = await activity.current()
    finally:
        event.remove(pg_host.engine.sync_engine, "before_cursor_execute", claimed_meanwhile)
    assert report.reasons == ("webhooks",)


async def test_a_run_this_process_executes_is_busy(pg_host: RuntimeHost) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(run_id: uuid.UUID, lease: queue.Lease) -> None:
        started.set()
        await release.wait()
        async with AsyncSession(pg_host.engine) as s:
            await queue.release(s, run_id, lease.owner, "completed")
            await s.commit()

    pg_host.worker = queue.Worker(pg_host.engine, execute)
    await add(pg_host.engine, run("queued"))
    assert await pg_host.worker.claim_some() == 1
    await started.wait()
    assert (await activity.current()).reasons == ("runs", "worker")
    release.set()
    await pg_host.worker.drain()
    assert await activity.current() == IDLE


async def test_a_process_without_a_worker_reports_the_database(pg_host: RuntimeHost) -> None:
    assert pg_host.worker_state(60) == "none"
    deadline = soon(hours=1)
    await add(pg_host.engine, run("queued"), approval(deadline))  # left by another process
    assert await activity.current() == Activity(busy=True, next_wake=deadline, reasons=("runs",))


async def test_busy_holds_from_the_due_time_of_a_fire_until_its_run_is_queued(
    pg_host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    due = datetime.now(UTC) + timedelta(seconds=0.5)

    class OneSlot:
        def __init__(self, expr: str, now: datetime) -> None:
            self.slots = iter([due])

        def __iter__(self) -> OneSlot:
            return self

        def __next__(self) -> datetime:
            return next(self.slots, due + timedelta(days=1))

    enqueue = pg_host.enqueue
    in_the_window = asyncio.Event()

    async def held_enqueue(*args: Any, **kwargs: Any) -> uuid.UUID:
        await asyncio.wait_for(in_the_window.wait(), 10)  # no run row until the host has asked
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(scheduler, "CronSim", OneSlot)
    monkeypatch.setattr(scheduler, "schedulable", lambda: {"nightly": NIGHTLY})
    monkeypatch.setattr(pg_host, "enqueue", held_enqueue)
    seen: list[tuple[datetime, datetime, Activity]] = []
    loop = asyncio.create_task(scheduler.scheduler_loop())
    try:
        while not seen or "runs" not in seen[-1][2].reasons:
            asked = datetime.now(UTC)
            assert asked < due + timedelta(seconds=20), seen[-1]
            report = await activity.current()
            seen.append((asked, datetime.now(UTC), report))
            if asked >= due and report.reasons == ("schedule",):
                in_the_window.set()
            await asyncio.sleep(0.005)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
    before = [a for _, answered, a in seen if answered < due]
    after = [a for asked, _, a in seen if asked >= due]
    assert before and all(a == Activity(busy=False, next_wake=due) for a in before)
    assert after and all(a.busy for a in after)
    assert in_the_window.is_set()


async def test_a_fire_that_completes_during_the_query_is_still_busy(
    pg_host: RuntimeHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    due = datetime.now(UTC) - timedelta(milliseconds=1)
    monkeypatch.setattr(scheduler, "_next_wake", due)

    def fired_meanwhile(*_a: Any) -> None:
        # the loop starts the fire and moves on; its run row is committed after this query's snapshot
        monkeypatch.setattr(scheduler, "_next_wake", due + timedelta(days=1))

    event.listen(pg_host.engine.sync_engine, "before_cursor_execute", fired_meanwhile)
    try:
        report = await activity.current()
    finally:
        event.remove(pg_host.engine.sync_engine, "before_cursor_execute", fired_meanwhile)
    assert report == Activity(busy=True, next_wake=due, reasons=("schedule",))


async def test_an_unreachable_database_raises() -> None:
    engine = create_async_engine(
        "postgresql+asyncpg://tuvl:tuvl@127.0.0.1:1/none", poolclass=NullPool
    )
    set_host(RuntimeHost(engine, role="api"))
    try:
        with pytest.raises((OSError, SQLAlchemyError)):
            await activity.current()
    finally:
        set_host(None)
        await engine.dispose()
    with pytest.raises(RuntimeError, match="not started"):
        await activity.current()


MULTI_TENANT = textwrap.dedent(
    """
    import asyncio, json, sys
    from datetime import UTC, datetime, timedelta

    import tuvl.core.bootstrap as bootstrap
    bootstrap.LOCKED_DEPLOYMENT_MODE = "multi_tenant"
    bootstrap._inject_tenant_columns_into_system_tables()

    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlmodel import SQLModel

    from tuvl.runtime import activity, models, queue
    from tuvl.runtime.host import RuntimeHost, set_host
    from tuvl.tenancy import tenant_scope

    async def main():
        engine = create_async_engine(sys.argv[1])
        tables = [m.__table__ for m in models.RUNTIME_TABLES]
        async with engine.begin() as c:
            await c.run_sync(lambda sc: SQLModel.metadata.create_all(sc, tables=tables))
        set_host(RuntimeHost(engine, role="api"))
        deadline = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
        with tenant_scope("acme"):
            async with AsyncSession(engine) as s:
                run_id = await queue.enqueue(s, workflow="w", workflow_hash="h", trigger="api", input={})
                s.add(models.SystemApproval(run_id=run_id, agent_id="a", kind="human", expires_at=deadline))
                await s.commit()
        out = {"deadline": deadline.isoformat()}
        report = await activity.current()
        out["no_tenant"] = [report.busy, list(report.reasons), report.next_wake.isoformat()]
        with tenant_scope("globex"):
            report = await activity.current()
        out["globex"] = [report.busy, list(report.reasons), report.next_wake.isoformat()]
        await engine.dispose()
        print("RESULT " + json.dumps(out))

    asyncio.run(main())
    """
)


async def test_multi_tenant_mode_sees_the_work_of_every_tenant() -> None:
    asyncpg = pytest.importorskip("asyncpg")
    from sqlalchemy.engine import make_url

    base = os.environ.get("TUVL_TEST_PG_URL")
    if not base:
        pytest.skip("TUVL_TEST_PG_URL is not set")
    url = make_url(base)
    scratch = f"tuvl_activity_{uuid.uuid4().hex[:10]}"
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    try:
        conn = await asyncpg.connect(admin)
    except Exception as exc:
        pytest.skip(f"Postgres not available ({type(exc).__name__})")
    await conn.execute(f'CREATE DATABASE "{scratch}"')
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                MULTI_TENANT,
                url.set(database=scratch).render_as_string(hide_password=False),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        await conn.execute(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)')
        await conn.close()
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-3000:]
    line = next(x for x in proc.stdout.splitlines() if x.startswith("RESULT "))
    got = json.loads(line.removeprefix("RESULT "))
    expected = [True, ["runs"], got["deadline"]]
    assert got["no_tenant"] == expected  # no tenant bound: nothing refused
    assert got["globex"] == expected  # another tenant's request still sees acme's work
