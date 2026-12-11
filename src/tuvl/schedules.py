"""Fire times of a ``trigger.schedule``: a 5-field cron read in an IANA time zone, given in UTC.

The engine's scheduler fires from these functions, and a host that has to know when an app's
schedules fire (to wake it, say) calls the same ones, so host and engine never disagree. Nothing here
needs an app, settings or a database::

    from datetime import UTC, datetime
    from tuvl.schedules import upcoming

    upcoming("0 9 * * *", "Asia/Riyadh", datetime(2027, 1, 1, tzinfo=UTC), 2)
    # [datetime(2027, 1, 1, 6, 0, tzinfo=UTC), datetime(2027, 1, 2, 6, 0, tzinfo=UTC)]

Daylight saving follows Debian cron: a job at a fixed time that does not exist that day runs at the
first minute after the gap ("30 2 * * *" in Europe/Berlin runs at 03:00 local on the day clocks go
forward), one at a time that exists twice runs once, and a job with ``*`` in its minute or hour field
runs on every real minute or hour.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from importlib import resources
from itertools import islice
from zoneinfo import ZoneInfo

from cronsim import CronSim

__all__ = ["fire_times", "is_zone", "latest", "upcoming"]


@functools.cache
def _zone_names() -> frozenset[str]:
    # The tzdata package's list, not the operating system's: a slim image lacks the old aliases a
    # laptop has, and a system database also holds names such as "localtime".
    text = resources.files("tzdata").joinpath("zones").read_text(encoding="utf-8")
    return frozenset(line.strip() for line in text.splitlines() if line.strip())


def is_zone(name: str) -> bool:
    """Whether *name* is an IANA time zone name (``Asia/Riyadh``, ``UTC``); the same answer everywhere."""
    return name in _zone_names()


def _local(when: datetime, timezone: str | None) -> datetime:
    if when.utcoffset() is None:
        raise ValueError("a naive datetime: give an aware one, such as datetime.now(UTC)")
    if timezone is None or timezone == "UTC":
        return when.astimezone(UTC)
    if not is_zone(timezone):
        raise ValueError(f"unknown time zone {timezone!r}")
    return when.astimezone(ZoneInfo(timezone))


def fire_times(cron: str, timezone: str | None, after: datetime) -> Iterator[datetime]:
    """Every fire time of *cron* in *timezone* (``None``: UTC) after *after*, in order, in UTC.

    Raises ``ValueError`` for an unknown zone or a naive *after*, ``cronsim.CronSimError`` for an
    invalid expression."""
    start = _local(after, timezone)
    sim = CronSim(cron, start)
    if start.tzinfo is UTC:
        return sim
    return (fire.astimezone(UTC) for fire in sim)


def upcoming(cron: str, timezone: str | None, after: datetime, count: int) -> list[datetime]:
    """The next *count* fire times of *cron* in *timezone* (``None``: UTC) after *after*, in UTC.

    Fewer when the expression has no more fires (cron gives up after 50 years without a match).
    Raises like :func:`fire_times`."""
    return list(islice(fire_times(cron, timezone, after), count))


def latest(cron: str, timezone: str | None, at: datetime) -> datetime | None:
    """The last fire time of *cron* in *timezone* at or before *at*, in UTC; ``None`` if there is none."""
    local = _local(at, timezone)
    # Reversing from *at* itself would skip a fire in that same second: cronsim steps back first.
    start = (local.astimezone(UTC) + timedelta(seconds=1)).astimezone(local.tzinfo)
    try:
        return next(CronSim(cron, start, reverse=True)).astimezone(UTC)
    except StopIteration:
        return None
