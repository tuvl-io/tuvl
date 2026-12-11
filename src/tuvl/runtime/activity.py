"""Whether the engine has work now and when it next will, for a host that stops or freezes idle processes.

A host asks (every few seconds if it likes); nothing is pushed, because work can start in another process and
only the database knows. Open HTTP requests are not counted: the host sees those itself.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection

from tuvl.core.engine import scheduler
from tuvl.runtime import queue
from tuvl.runtime.host import get_host
from tuvl.runtime.models import SystemApproval, SystemRun, SystemWebhookDelivery
from tuvl.webhooks import dispatcher

_RUNS = SystemRun.__table__  # type: ignore[attr-defined]
_APPROVALS = SystemApproval.__table__  # type: ignore[attr-defined]
_DELIVERIES = SystemWebhookDelivery.__table__  # type: ignore[attr-defined]


@dataclass(frozen=True)
class Activity:
    """Whether the process may sleep now, and when it must run again."""

    #: Work is in progress or due now: keep the process running.
    busy: bool
    #: The earliest time known work comes due, timezone-aware UTC; ``None`` when no work is scheduled.
    #: In the past only while ``busy``.
    next_wake: datetime | None
    #: What makes it busy, in this order: ``runs``, ``worker``, ``schedule``, ``approvals``, ``webhooks``.
    reasons: tuple[str, ...] = ()


async def current() -> Activity:
    """The activity of this engine.

    ``busy`` when a run is queued, running or compensating (in any process, for any tenant: ``runs``); this
    process executes a run (``worker``); a cron slot is due or its fire is still enqueueing runs
    (``schedule``); a pending approval is past its deadline and waits for the sweep that expires it
    (``approvals``); a webhook notification is due or this process is sending one (``webhooks``).

    ``next_wake`` is the earliest of the scheduler's next fire, the nearest deadline of a pending approval and
    the next retry of a pending webhook notification.

    One database query. Raises when the runtime is not started or the database cannot be read: a host treats
    that as busy.
    """
    host = get_host()
    # lets a scheduler task created just before this call compute its first fire
    await asyncio.sleep(0)
    # Read before the query: a fire is in memory until its run row is committed, then only in the table.
    fire_at, firing = scheduler.next_fire(), scheduler.firing()
    async with host.engine.connect() as conn:
        row = (await conn.execute(_query(_now(conn)))).one()
    # Read after it: a notification is counted as being sent before its claim is committed.
    sending = dispatcher.sending()
    now = datetime.now(UTC)
    held = (
        ("runs", row.runs),
        ("worker", host.worker.executing > 0),
        ("schedule", firing or (fire_at is not None and fire_at <= now)),
        ("approvals", row.approvals_due),
        ("webhooks", row.webhooks_due or sending > 0),
    )
    reasons = tuple(word for word, on in held if on)
    wakes = [_utc(t) for t in (fire_at, row.approval_at, row.webhook_at) if t is not None]
    return Activity(busy=bool(reasons), next_wake=min(wakes, default=None), reasons=reasons)


def _now(conn: AsyncConnection) -> Any:
    # the clock the approval sweep and the webhook claim compare with
    return sa.func.now() if conn.dialect.name == "postgresql" else datetime.now(UTC)


def _query(now: Any) -> sa.Select[Any]:
    approval = _APPROVALS.c.status == "pending"
    delivery = _DELIVERIES.c.status == "pending"
    return sa.select(
        sa.exists().where(_RUNS.c.status.in_(queue._LIVE)).label("runs"),
        sa.exists().where(approval, _APPROVALS.c.expires_at <= now).label("approvals_due"),
        sa.select(sa.func.min(_APPROVALS.c.expires_at))
        .where(approval, _APPROVALS.c.expires_at > now)
        .scalar_subquery()
        .label("approval_at"),
        sa.exists().where(delivery, _DELIVERIES.c.next_attempt_at <= now).label("webhooks_due"),
        sa.select(sa.func.min(_DELIVERIES.c.next_attempt_at))
        .where(delivery, _DELIVERIES.c.next_attempt_at > now)
        .scalar_subquery()
        .label("webhook_at"),
    )


def _utc(moment: datetime) -> datetime:
    # SQLite gives back naive UTC
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
