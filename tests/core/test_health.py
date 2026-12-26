"""``/health`` says whether the worker loop is alive; ``/ready`` whether this process can serve."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tuvl.core.app import app
from tuvl.core.datasources import postgres
from tuvl.runtime import host as host_module


class FakeHost:
    def __init__(self, role: str = "all", state: str = "ok") -> None:
        self.role = role
        self._state = state

    def worker_state(self, stall_seconds: float) -> str:
        return self._state


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture(autouse=True)
def _not_draining():
    app.state.draining = False
    yield
    app.state.draining = False


def test_health_is_ok_while_the_runtime_is_still_starting(client, monkeypatch):
    monkeypatch.setattr(host_module, "_HOST", None)
    assert client.get("/health").status_code == 200


def test_health_is_ok_while_the_worker_polls(client, monkeypatch):
    monkeypatch.setattr(host_module, "_HOST", FakeHost(state="ok"))
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("state", ["stopped", "stalled"])
def test_health_fails_when_the_worker_is_gone_or_stuck(client, monkeypatch, state):
    monkeypatch.setattr(host_module, "_HOST", FakeHost(state=state))
    response = client.get("/health")
    assert response.status_code == 503 and response.json()["worker"] == state


class _Task:
    def __init__(self, *, done: bool = False, error: BaseException | None = None) -> None:
        self._done, self._error = done, error

    def done(self) -> bool:
        return self._done

    def cancelled(self) -> bool:
        return False

    def exception(self) -> BaseException | None:
        return self._error


@pytest.mark.parametrize(
    ("attribute", "name"), [("workflow_scheduler", "scheduler"), ("webhook_dispatcher", "webhooks")]
)
def test_health_fails_when_the_scheduler_or_the_dispatcher_is_gone_or_stuck(
    client, monkeypatch, attribute, name
):
    from datetime import UTC, datetime, timedelta

    from tuvl.core.config import settings
    from tuvl.core.engine import scheduler
    from tuvl.webhooks import dispatcher

    monkeypatch.setattr(host_module, "_HOST", FakeHost(state="ok"))
    monkeypatch.setattr(settings, "tuvl_worker_stall_seconds", 300.0)
    late = datetime.now(UTC) - timedelta(seconds=301)
    monkeypatch.setattr(scheduler, "_next_wake", datetime.now(UTC) + timedelta(hours=6))
    monkeypatch.setattr(dispatcher, "_last_tick", __import__("time").monotonic())

    monkeypatch.setattr(app.state, attribute, _Task(), raising=False)
    assert client.get("/health").status_code == 200  # running, or asleep until its next fire

    monkeypatch.setattr(scheduler, "_next_wake", late)
    monkeypatch.setattr(dispatcher, "_last_tick", __import__("time").monotonic() - 301)
    response = client.get("/health")
    assert response.status_code == 503 and response.json()[name] == "stalled"

    monkeypatch.setattr(
        app.state, attribute, _Task(done=True, error=RuntimeError("boom")), raising=False
    )
    response = client.get("/health")
    assert response.status_code == 503 and response.json()[name] == "stopped"

    # the scheduler ends by itself where no workflow has a schedule
    monkeypatch.setattr(app.state, attribute, _Task(done=True), raising=False)
    assert client.get("/health").status_code == 200


def test_health_ignores_the_worker_of_an_api_only_process(client, monkeypatch):
    monkeypatch.setattr(host_module, "_HOST", FakeHost(role="api", state="none"))
    assert client.get("/health").status_code == 200


def _primary(monkeypatch, engine) -> None:
    monkeypatch.setattr(postgres, "_PRIMARY_DS", "main")
    monkeypatch.setitem(postgres._engines_rw, "main", engine)
    monkeypatch.setattr(host_module, "_HOST", FakeHost())


def test_ready_pings_the_database(client, monkeypatch):
    _primary(monkeypatch, create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=NullPool))
    response = client.get("/ready")
    assert response.status_code == 200 and response.json()["status"] == "ready"


def test_ready_fails_when_the_database_does_not_answer(client, monkeypatch):
    async def refuse():
        raise sqlite3.OperationalError("unable to open database file")

    _primary(monkeypatch, create_async_engine("sqlite+aiosqlite://", async_creator=refuse))
    assert client.get("/ready").status_code == 503


def test_ready_fails_before_the_runtime_has_started(client, monkeypatch):
    _primary(monkeypatch, create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=NullPool))
    monkeypatch.setattr(host_module, "_HOST", None)
    assert client.get("/ready").status_code == 503


def test_ready_fails_while_draining(client, monkeypatch):
    _primary(monkeypatch, create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=NullPool))
    app.state.draining = True
    assert client.get("/ready").status_code == 503


def test_dev_mode_says_which_process_answers(client, monkeypatch):
    from tuvl.core.config import settings

    monkeypatch.setattr(settings, "tuvl_dev_mode", True)
    assert isinstance(client.get("/health").json()["started"], float)
    monkeypatch.setattr(settings, "tuvl_dev_mode", False)
    assert "started" not in client.get("/health").json()
