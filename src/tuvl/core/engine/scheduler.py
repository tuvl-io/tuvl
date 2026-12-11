"""In-process cron scheduler for workflows declaring ``trigger.schedule``.

A workflow may carry a 5-field cron expression alongside — or instead
of — its HTTP trigger::

    trigger:
      schedule: "*/5 * * * *"

or, with the input every run starts with and an off switch::

    trigger:
      schedule:
        cron: "*/5 * * * *"
        enabled: true
        input: {report: daily}
        timezone: Asia/Riyadh

The cron is read in the schedule's ``timezone``, else ``TUVL_SCHEDULE_TIMEZONE``
(UTC unless set); every fire time is UTC from then on (``tuvl.schedules``).

One asyncio task per process sleeps until the nearest fire time. A fire
enqueues a run (no principal, the schedule's ``input``) whose trigger is
``schedule:<fire time in UTC>``; the workers execute it. Every process wakes, and
the check-and-enqueue runs under a Postgres advisory lock keyed on
(workflow, fire time), so a fire is enqueued once even when another process
takes the lock after the first released it. A fire missed while no process
ran is skipped, except that at start the latest slot of each schedule runs
when it passed at most ``TUVL_SCHEDULE_CATCH_UP_SECONDS`` ago (0, off, by default).

Multi-tenant mode: a scheduled run has no request to take a tenant from, so the
workflow lists its tenants::

    trigger:
      schedule: "0 6 * * *"
      tenants: [acme, globex]

Each fire enqueues one run per tenant (trigger ``schedule:<fire time>:<tenant>``),
created under that tenant's scope. A scheduled workflow with no ``tenants`` is not
scheduled in multi-tenant mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime

import structlog
from cronsim import CronSim, CronSimError
from sqlalchemy import text

import tuvl.schedules
from tuvl.tenancy import tenant_scope

logger = structlog.get_logger(__name__)

# Strong refs to in-flight fire tasks (create_task results are weakly held).
_FIRE_TASKS: set[asyncio.Task] = set()


def collect_schedules() -> dict[str, str]:
    """Return {workflow_name: cron_expr} for every scheduled, valid workflow."""
    from tuvl.contract.registry import WORKFLOWS

    schedules: dict[str, str] = {}
    for name, doc in WORKFLOWS.items():
        schedule = doc.spec.trigger.active_schedule
        if not doc.enabled or schedule is None:
            continue
        expr = schedule.cron
        try:
            CronSim(expr, datetime.now(UTC))
        except CronSimError as exc:
            logger.error("workflow.schedule_invalid", workflow=name, schedule=expr, error=str(exc))
            continue
        schedules[name] = expr
    return schedules


def _multi_tenant() -> bool:
    from tuvl.core import bootstrap

    return bootstrap.LOCKED_DEPLOYMENT_MODE == "multi_tenant"


def tenants_for(name: str) -> list[str | None]:
    """Who a fire of *name* runs for: ``[None]`` (single-tenant), or its listed tenants."""
    from tuvl.contract.registry import WORKFLOWS

    doc = WORKFLOWS.get(name)
    listed = list(doc.spec.trigger.tenants) if doc else []
    if not _multi_tenant():
        return [None]
    return list(listed)


def zone_for(name: str) -> str:
    """The time zone *name*'s cron is read in: its schedule's ``timezone``, else ``TUVL_SCHEDULE_TIMEZONE``."""
    from tuvl.contract.registry import WORKFLOWS

    doc = WORKFLOWS.get(name)
    schedule = doc.spec.trigger.schedule if doc else None
    return effective_zone(schedule.timezone if schedule else None)


def effective_zone(own: str | None) -> str:
    from tuvl.core.config import settings

    return own or settings.tuvl_schedule_timezone or "UTC"


def upcoming(
    expr: str, count: int, after: datetime | None = None, timezone: str | None = None
) -> list[datetime]:
    """The next *count* fire times of cron *expr* read in *timezone* (``None``: UTC), in UTC.
    Raises ``CronSimError`` if invalid."""
    return tuvl.schedules.upcoming(expr, timezone, after or datetime.now(UTC), count)


def _fires(expr: str, zone: str, now: datetime) -> Iterator[datetime]:
    if zone == "UTC":  # as before zones existed: the same fire times and trigger strings
        return CronSim(expr, now)
    return tuvl.schedules.fire_times(expr, zone, now)


def _lock_key(workflow: str, fire_at: datetime, tenant: str | None = None) -> int:
    suffix = f":{tenant}" if tenant else ""
    digest = hashlib.sha256(
        f"tuvl:sched:{workflow}:{fire_at.isoformat()}{suffix}".encode()
    ).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _next_after(iterator: Iterator[datetime], now: datetime) -> datetime:
    """Advance the cron iterator past every slot <= *now* — skip, no catch-up."""
    upcoming = next(iterator)
    while upcoming <= now:
        upcoming = next(iterator)
    return upcoming


def schedule_trigger(fire_at: datetime, tenant: str | None = None) -> str:
    return f"schedule:{fire_at.isoformat()}" + (f":{tenant}" if tenant else "")


async def enqueue_scheduled(name: str, fire_at: datetime, tenant: str | None = None) -> bool:
    """Enqueue the 2.0 run for this fire (and tenant) unless one exists. True when enqueued."""
    import sqlalchemy as sa
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    from tuvl.runtime.host import InputError, WorkflowUnavailableError, get_host
    from tuvl.runtime.models import SystemRun

    host = get_host()
    doc = host.registry().get(name)
    if doc is None:
        return False
    trigger = schedule_trigger(fire_at, tenant)
    schedule = doc.spec.trigger.schedule
    payload = dict(schedule.input) if schedule else {}
    key = _lock_key(name, fire_at, tenant)
    async with AsyncSession(host.engine) as lock_session:
        got = (
            await lock_session.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": key})
        ).scalar()
        if not got:
            return False
        try:
            existing = await lock_session.execute(
                sa.select(sa.func.count())
                .select_from(SystemRun)
                .where(
                    SystemRun.workflow == name,  # type: ignore[arg-type]
                    SystemRun.trigger == trigger,  # type: ignore[arg-type]
                    SystemRun.trigger.like("schedule:%"),  # type: ignore[attr-defined]  # the index's predicate
                )
            )
            if existing.scalar_one():
                return False
            try:
                with tenant_scope(tenant) if tenant else contextlib.nullcontext():
                    run_id = await host.enqueue(doc, payload, principal=None, trigger=trigger)
            except IntegrityError:
                return (
                    False  # the unique index on (workflow, trigger): another process fired it first
                )
            except InputError as exc:
                logger.error("workflow.scheduled_input_invalid", workflow=name, errors=exc.errors)
                return False
            except WorkflowUnavailableError as exc:
                logger.error("workflow.scheduled_unavailable", workflow=name, reasons=exc.reasons)
                return False
            logger.info(
                "workflow.scheduled_enqueued",
                workflow=name,
                tenant=tenant,
                fire_at=str(fire_at),
                run_id=str(run_id),
            )
            return True
        finally:
            await lock_session.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            await lock_session.commit()


async def _fire(name: str, fire_at: datetime) -> None:
    for tenant in tenants_for(name):
        try:
            await enqueue_scheduled(name, fire_at, tenant)
        except Exception:  # one tenant's failure must not skip the others
            logger.exception("workflow.scheduled_fire_failed", workflow=name, tenant=tenant)


def _start_fire(name: str, fire_at: datetime) -> None:
    task = asyncio.create_task(_fire(name, fire_at))
    _FIRE_TASKS.add(task)
    task.add_done_callback(_FIRE_TASKS.discard)


def _catch_up(schedules: dict[str, str], zones: dict[str, str], now: datetime) -> None:
    """Fire each schedule's latest slot when it passed at most ``TUVL_SCHEDULE_CATCH_UP_SECONDS`` ago.

    One slot per schedule, never a backlog. The run is the slot's own (``enqueue_scheduled`` is once
    only), so a slot this or another process already fired is not fired again."""
    from tuvl.core.config import settings

    window = settings.tuvl_schedule_catch_up_seconds
    if window <= 0:
        return
    for name, expr in schedules.items():
        try:
            slot = tuvl.schedules.latest(expr, zones[name], now)
        except Exception:
            logger.exception("scheduler.catch_up_failed", workflow=name, cron=expr)
            continue
        if slot is None or (now - slot).total_seconds() > window:
            continue
        logger.info(
            "scheduler.catch_up",
            workflow=name,
            slot=slot.isoformat(),
            late_seconds=round((now - slot).total_seconds(), 3),
        )
        _start_fire(name, slot)


def schedulable() -> dict[str, str]:
    """The schedules this process will fire: ``collect_schedules`` minus what the mode rules out.

    Multi-tenant mode has no request to take a tenant from, so a workflow that lists no
    ``trigger.tenants`` is not scheduled. In single-tenant mode ``tenants`` has no meaning.
    """
    from tuvl.contract.registry import WORKFLOWS

    schedules = collect_schedules()
    for name in list(schedules):
        listed = WORKFLOWS[name].spec.trigger.tenants
        if _multi_tenant() and not listed:
            logger.error(
                "workflow.schedule_needs_tenants",
                workflow=name,
                reason="multi_tenant mode: list the tenants to run for in trigger.tenants",
            )
            del schedules[name]
        elif not _multi_tenant() and listed:
            logger.warning(
                "workflow.schedule_tenants_ignored",
                workflow=name,
                reason="trigger.tenants only applies in multi_tenant mode",
            )
    return schedules


#: When the loop is next due to wake; ``None`` while it does not run.
_next_wake: datetime | None = None


def loop_state(stall_seconds: float) -> str | None:
    """``running`` or ``stalled`` for ``/health``: stalled when a fire is overdue by *stall_seconds*.
    ``None`` where the loop does not run (no workflow has a schedule)."""
    if _next_wake is None:
        return None
    late = (datetime.now(UTC) - _next_wake).total_seconds()
    return "stalled" if late > stall_seconds else "running"


def next_fire() -> datetime | None:
    """When the loop fires next, in UTC; ``None`` where it does not run. It stays at a due slot until the loop
    has started that fire (see :func:`firing`), so it can be in the past."""
    return None if _next_wake is None else _next_wake.astimezone(UTC)


def firing() -> bool:
    """Whether a fire is still enqueueing its runs."""
    return bool(_FIRE_TASKS)


async def scheduler_loop() -> None:
    """Lifespan background task — see module docstring."""
    schedules = schedulable()
    if not schedules:
        logger.info("scheduler.no_scheduled_workflows")
        return
    zones = {name: zone_for(name) for name in schedules}
    logger.info("scheduler.started", schedules=schedules, timezones=zones)

    now = datetime.now(UTC)
    iterators: dict[str, Iterator[datetime]] = {}
    next_fire: dict[str, datetime] = {}
    for name, expr in schedules.items():
        try:
            iterators[name] = _fires(expr, zones[name], now)
            next_fire[name] = next(iterators[name])
        except Exception:  # an expression that never matches must not stop the other schedules
            logger.exception("scheduler.schedule_dropped", workflow=name, cron=expr)
    _catch_up({name: schedules[name] for name in next_fire}, zones, now)

    global _next_wake
    try:
        while next_fire:
            _next_wake = min(next_fire.values())
            try:
                await _wait_and_fire(iterators, next_fire)
            except Exception:
                logger.exception("scheduler.tick_failed")
                await asyncio.sleep(5)
    finally:
        _next_wake = None
    logger.error("scheduler.no_schedules_left")


async def _wait_and_fire(
    iterators: dict[str, Iterator[datetime]], next_fire: dict[str, datetime]
) -> None:
    soonest = min(next_fire.values())
    delay = (soonest - datetime.now(UTC)).total_seconds()
    if delay > 0:
        await asyncio.sleep(delay)

    now = datetime.now(UTC)
    for name, fire_at in list(next_fire.items()):
        if fire_at > now:
            continue
        _start_fire(name, fire_at)
        try:
            next_fire[name] = _next_after(iterators[name], now)
        except Exception:
            logger.exception("scheduler.schedule_dropped", workflow=name)
            del next_fire[name]
