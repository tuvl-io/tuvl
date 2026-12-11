"""Schedules read in a time zone, the fire-time helper hosts call, and the catch-up after a late start."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from cronsim import CronSim
from pydantic import ValidationError
from structlog.testing import capture_logs

from tuvl import schedules
from tuvl.contract import registry
from tuvl.contract.registry import DocumentLoadError, parse_document
from tuvl.contract.schema import WorkflowDocument
from tuvl.core.config import settings, settings_from
from tuvl.core.engine import scheduler as sched


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)  # type: ignore[misc]


def iso(times: list[datetime]) -> list[str]:
    return [t.isoformat() for t in times]


def workflow(name: str, schedule: Any, **trigger: Any) -> dict[str, Any]:
    return {
        "kind": "Workflow",
        "version": "tuvl/v2",
        "metadata": {"name": name},
        "spec": {
            "trigger": {"schedule": schedule, **trigger},
            "agents": [
                {"id": "a", "description": "d", "engine": "pending", "routes": {"default": "END"}}
            ],
        },
    }


def doc(name: str, schedule: Any) -> WorkflowDocument:
    return WorkflowDocument.model_validate(workflow(name, schedule))


# ── tuvl.schedules: the fire times a host computes ───────────────────────────


def test_a_time_that_does_not_exist_fires_after_the_gap() -> None:
    fires = schedules.upcoming("30 2 * * *", "Europe/Berlin", utc(2027, 3, 26, 12), 3)
    assert iso(fires) == [
        "2027-03-27T01:30:00+00:00",
        "2027-03-28T01:00:00+00:00",  # 03:00 local: 02:30 does not exist that day
        "2027-03-29T00:30:00+00:00",
    ]


def test_a_time_that_exists_twice_fires_once_and_an_hourly_job_every_real_hour() -> None:
    fires = schedules.upcoming("30 2 * * *", "Europe/Berlin", utc(2027, 10, 29, 12), 3)
    assert iso(fires) == [
        "2027-10-30T00:30:00+00:00",
        "2027-10-31T00:30:00+00:00",
        "2027-11-01T01:30:00+00:00",
    ]
    hourly = schedules.upcoming("0 * * * *", "Europe/Berlin", utc(2027, 10, 30, 22, 30), 4)
    assert iso(hourly) == [
        "2027-10-30T23:00:00+00:00",
        "2027-10-31T00:00:00+00:00",
        "2027-10-31T01:00:00+00:00",
        "2027-10-31T02:00:00+00:00",
    ]


def test_nine_in_riyadh_is_six_utc() -> None:
    assert schedules.upcoming("0 9 * * *", "Asia/Riyadh", utc(2027, 1, 1), 2) == [
        utc(2027, 1, 1, 6),
        utc(2027, 1, 2, 6),
    ]


@pytest.mark.parametrize("zone", [None, "UTC"])
def test_utc_gives_exactly_what_cronsim_gave_before(zone: str | None) -> None:
    after = datetime(2026, 7, 25, 12, 0, 30, 123456, tzinfo=UTC)
    sim = CronSim("*/7 3-5 * * 1-5", after)
    before = [next(sim) for _ in range(10)]
    now = schedules.upcoming("*/7 3-5 * * 1-5", zone, after, 10)
    assert now == before and iso(now) == iso(before)


def test_every_fire_time_is_utc_whatever_zone_it_started_from() -> None:
    after = datetime(2027, 3, 1, tzinfo=ZoneInfo("America/New_York"))
    for fire in schedules.upcoming("15 */6 * * *", "Australia/Sydney", after, 8):
        assert fire.tzinfo is UTC and fire.isoformat().endswith("+00:00")


def test_zone_names_are_tzdata_names_on_every_system() -> None:
    for name in ("UTC", "Asia/Riyadh", "US/Eastern", "Asia/Calcutta", "Europe/Kiev"):
        assert schedules.is_zone(name), name
    for name in ("localtime", "posixrules", "asia/riyadh", "Mars/Olympus", ""):
        assert not schedules.is_zone(name), name


def test_an_unknown_zone_and_a_naive_time_are_refused() -> None:
    with pytest.raises(ValueError, match="unknown time zone 'Asia/Ryadh'"):
        schedules.upcoming("0 9 * * *", "Asia/Ryadh", utc(2027, 1, 1), 1)
    with pytest.raises(ValueError, match="naive"):
        schedules.upcoming("0 9 * * *", None, datetime(2027, 1, 1), 1)  # noqa: DTZ001


def test_latest_includes_a_fire_in_the_same_second() -> None:
    assert schedules.latest("0 * * * *", None, utc(2027, 1, 1, 10)) == utc(2027, 1, 1, 10)
    at = datetime(2027, 1, 1, 10, 0, 0, 500000, tzinfo=UTC)
    assert schedules.latest("0 * * * *", None, at) == utc(2027, 1, 1, 10)
    at = datetime(2027, 1, 1, 9, 59, 59, 999999, tzinfo=UTC)
    assert schedules.latest("0 * * * *", None, at) == utc(2027, 1, 1, 9)


def test_latest_follows_daylight_saving() -> None:
    berlin = "Europe/Berlin"
    assert schedules.latest("30 2 * * *", berlin, utc(2027, 3, 28, 1, 0, 20)) == utc(2027, 3, 28, 1)
    assert schedules.latest("30 2 * * *", berlin, utc(2027, 10, 31, 1, 30, 20)) == utc(
        2027, 10, 31, 0, 30
    )


def test_latest_and_the_next_fire_leave_no_slot_out_and_none_twice() -> None:
    start = utc(2027, 3, 28, 0, 58)
    for step in range(0, 400, 7):
        now = start + timedelta(seconds=step, microseconds=(step * 7919) % 1_000_000)
        for expr, zone in (
            ("* * * * *", "Europe/Berlin"),
            ("0 3 * * *", "Europe/Berlin"),
            ("*/2 * * * *", None),
        ):
            last = schedules.latest(expr, zone, now)
            [following] = schedules.upcoming(expr, zone, now, 1)
            assert last is not None and last <= now < following
            assert schedules.upcoming(expr, zone, last, 1) == [following]


def test_the_helper_needs_no_app() -> None:
    code = (
        "import sys, tuvl.schedules; print(sorted(m for m in sys.modules if m.startswith('tuvl.')))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60
    )
    assert out.stdout.strip() == "['tuvl.schedules']"


# ── the contract and the setting ─────────────────────────────────────────────


def test_a_schedule_names_its_zone_and_without_one_its_dump_is_unchanged() -> None:
    zoned = doc("w", {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"})
    assert zoned.spec.trigger.schedule is not None
    assert zoned.spec.trigger.schedule.timezone == "Asia/Riyadh"
    plain = doc("w", "0 9 * * *").model_dump(mode="json")["spec"]["trigger"]["schedule"]
    assert plain == {"cron": "0 9 * * *", "enabled": True, "input": {}}


def test_an_unknown_zone_is_refused_at_load_naming_the_workflow() -> None:
    data = workflow("nightly", {"cron": "0 9 * * *", "timezone": "Asia/Ryadh"})
    with pytest.raises(DocumentLoadError) as err:
        parse_document(data, "workflows/nightly.yaml")
    assert "Workflow 'nightly'" in str(err.value)
    assert "unknown time zone 'Asia/Ryadh'" in str(err.value)


def test_the_setting_takes_an_iana_name_and_defaults_to_utc() -> None:
    assert settings_from({}).tuvl_schedule_timezone == "UTC"
    assert settings_from({}).tuvl_schedule_catch_up_seconds == 0
    assert settings_from({"TUVL_SCHEDULE_TIMEZONE": "Asia/Riyadh"}).tuvl_schedule_timezone == (
        "Asia/Riyadh"
    )
    assert settings_from({"TUVL_SCHEDULE_TIMEZONE": " "}).tuvl_schedule_timezone == "UTC"
    with pytest.raises(ValidationError, match="IANA time zone"):
        settings_from({"TUVL_SCHEDULE_TIMEZONE": "localtime"})


def test_the_zone_is_the_schedules_own_then_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        registry,
        "WORKFLOWS",
        {
            "own": doc("own", {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"}),
            "plain": doc("plain", "0 9 * * *"),
        },
    )
    assert (sched.zone_for("own"), sched.zone_for("plain")) == ("Asia/Riyadh", "UTC")
    monkeypatch.setattr(settings, "tuvl_schedule_timezone", "Europe/Berlin")
    assert (sched.zone_for("own"), sched.zone_for("plain")) == ("Asia/Riyadh", "Europe/Berlin")


async def test_the_preview_reads_the_cron_in_the_zone() -> None:
    from tuvl.api.dev.schedules import schedule_preview

    out = await schedule_preview(cron="0 9 * * *", count=2, timezone="Asia/Riyadh")
    assert out["ok"] and out["timezone"] == "Asia/Riyadh"
    assert [t[10:] for t in out["next"]] == ["T06:00:00+00:00", "T06:00:00+00:00"]
    bad = await schedule_preview(cron="0 9 * * *", count=2, timezone="Mars/Olympus")
    assert not bad["ok"] and "unknown time zone" in bad["error"]


async def test_the_admin_list_names_the_zone_a_cron_is_read_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tuvl.core.api.admin_router import admin_list_workflows

    monkeypatch.setattr(
        registry,
        "WORKFLOWS",
        {
            "own": doc("own", {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"}),
            "plain": doc("plain", "0 9 * * *"),
        },
    )
    monkeypatch.setattr(settings, "tuvl_schedule_timezone", "Europe/Berlin")
    rows = {r["name"]: r for r in await admin_list_workflows()}
    assert rows["own"]["schedule_timezone"] == "Asia/Riyadh"
    assert rows["plain"]["schedule_timezone"] == "Europe/Berlin"


# ── the loop: a zone from the setting, the catch-up ──────────────────────────


def freeze(monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    class Frozen(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
            return now.astimezone(tz)

    monkeypatch.setattr(sched, "datetime", Frozen)


async def start_loop(
    monkeypatch: pytest.MonkeyPatch,
    now: datetime,
    workflows: dict[str, WorkflowDocument],
    *,
    window: float = 0,
) -> tuple[list[tuple[str, datetime]], datetime | None]:
    """Start the loop at *now*, let it fire what it fires at start, stop it: its fires and next wake."""
    from tuvl.core import bootstrap

    fired: list[tuple[str, datetime]] = []

    async def fire(name: str, fire_at: datetime) -> None:
        fired.append((name, fire_at))

    monkeypatch.setattr(bootstrap, "LOCKED_DEPLOYMENT_MODE", "single_tenant")
    monkeypatch.setattr(registry, "WORKFLOWS", workflows)
    monkeypatch.setattr(settings, "tuvl_schedule_catch_up_seconds", window)
    monkeypatch.setattr(sched, "_fire", fire)
    freeze(monkeypatch, now)
    loop = asyncio.create_task(sched.scheduler_loop())
    for _ in range(20):
        await asyncio.sleep(0)
        if sched._next_wake is not None:
            break
    await asyncio.gather(*list(sched._FIRE_TASKS))
    next_wake = sched._next_wake
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    return fired, next_wake


async def test_a_schedule_without_a_zone_follows_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tuvl_schedule_timezone", "Asia/Riyadh")
    daily = {"daily": doc("daily", "0 9 * * *")}
    fired, next_wake = await start_loop(monkeypatch, utc(2027, 1, 1), daily)
    assert fired == [] and next_wake == utc(2027, 1, 1, 6)
    assert sched.schedule_trigger(next_wake) == "schedule:2027-01-01T06:00:00+00:00"


async def test_a_start_20_seconds_late_fires_the_slot_once(monkeypatch: pytest.MonkeyPatch) -> None:
    hourly = {"hourly": doc("hourly", "0 * * * *")}
    with capture_logs() as logs:
        fired, _ = await start_loop(monkeypatch, utc(2027, 1, 1, 10, 0, 20), hourly, window=300)
    assert fired == [("hourly", utc(2027, 1, 1, 10))]
    [line] = [e for e in logs if e["event"] == "scheduler.catch_up"]
    assert line["workflow"] == "hourly" and line["slot"] == "2027-01-01T10:00:00+00:00"
    assert line["late_seconds"] == 20


async def test_a_start_400_seconds_late_skips_the_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    hourly = {"hourly": doc("hourly", "0 * * * *")}
    fired, _ = await start_loop(monkeypatch, utc(2027, 1, 1, 10, 6, 40), hourly, window=300)
    assert fired == []


async def test_without_the_setting_a_late_start_skips_the_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hourly = {"hourly": doc("hourly", "0 * * * *")}
    fired, _ = await start_loop(monkeypatch, utc(2027, 1, 1, 10, 0, 20), hourly)
    assert fired == []


async def test_only_the_latest_slot_is_caught_up(monkeypatch: pytest.MonkeyPatch) -> None:
    minutely = {"minutely": doc("minutely", "* * * * *")}
    fired, _ = await start_loop(monkeypatch, utc(2027, 1, 1, 10, 0, 20), minutely, window=3600)
    assert fired == [("minutely", utc(2027, 1, 1, 10))]


async def test_a_zoned_slot_is_caught_up_as_its_utc_instant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daily = {"daily": doc("daily", {"cron": "0 9 * * *", "timezone": "Asia/Riyadh"})}
    fired, _ = await start_loop(monkeypatch, utc(2027, 1, 4, 6, 0, 20), daily, window=300)
    assert fired == [("daily", utc(2027, 1, 4, 6))]
    assert sched.schedule_trigger(fired[0][1]) == "schedule:2027-01-04T06:00:00+00:00"
