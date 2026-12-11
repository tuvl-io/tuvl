"""A late start against a real Postgres: the slot it catches up is enqueued once, as its UTC instant."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.contract import registry
from tuvl.contract.schema import WorkflowDocument
from tuvl.core.config import settings
from tuvl.core.engine import scheduler
from tuvl.runtime.host import RuntimeHost, set_host
from tuvl.runtime.models import SystemRun

pytestmark = pytest.mark.asyncio

NIGHTLY = WorkflowDocument.model_validate(
    {
        "kind": "Workflow",
        "version": "tuvl/v2",
        "metadata": {"name": "nightly"},
        "spec": {
            "trigger": {"schedule": {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"}},
            "agents": [
                {"id": "p", "description": "d", "engine": "pending", "routes": {"default": "END"}}
            ],
        },
    }
)


@pytest.fixture
def host(pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeHost]:
    from tuvl.core import bootstrap

    monkeypatch.setattr(bootstrap, "LOCKED_DEPLOYMENT_MODE", "single_tenant")
    monkeypatch.setattr(registry, "WORKFLOWS", {"nightly": NIGHTLY})
    runtime = RuntimeHost(pg_engine, workflows={"nightly": NIGHTLY}, role="api")
    set_host(runtime)
    yield runtime
    set_host(None)


def freeze(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return now.astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", Frozen)


async def triggers(engine: AsyncEngine) -> list[str]:
    async with AsyncSession(engine) as s:
        rows = (await s.exec(sa.select(SystemRun.trigger).order_by(SystemRun.created_at))).all()  # type: ignore[call-overload,arg-type]
    return [r[0] for r in rows]


async def test_two_processes_starting_late_enqueue_the_slot_once(
    host: RuntimeHost, pg_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tuvl_schedule_catch_up_seconds", 300)
    freeze(monkeypatch, datetime(2027, 1, 4, 6, 0, 20, tzinfo=UTC))  # 09:00:20 in Riyadh
    enqueue, attempts = scheduler.enqueue_scheduled, []

    async def counted(name: str, fire_at: datetime, tenant: str | None = None) -> bool:
        attempts.append(await enqueue(name, fire_at, tenant))
        return attempts[-1]

    monkeypatch.setattr(scheduler, "enqueue_scheduled", counted)
    loops = [asyncio.create_task(scheduler.scheduler_loop()) for _ in range(2)]
    try:
        for _ in range(20):
            await asyncio.sleep(0)
        await asyncio.gather(*list(scheduler._FIRE_TASKS))
    finally:
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
    assert sorted(attempts) == [False, True]
    assert await triggers(pg_engine) == ["schedule:2027-01-04T06:00:00+00:00"]


async def test_the_dev_report_gives_the_zone_and_utc_fire_times(host: RuntimeHost) -> None:
    from tuvl.api.dev.schedules import schedules

    out = await schedules()
    assert out["scheduler"]["timezone"] == "UTC"
    [row] = out["workflows"]
    assert row["timezone"] == "Asia/Riyadh" and row["firing"] is True
    assert [t[10:] for t in row["next"]] == ["T06:00:00+00:00"] * 3
