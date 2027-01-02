"""The one-time setup route (ISS-0397): a development server serves it, a production server never does.

A production server makes its first administrator with ``TUVL_BOOTSTRAP_ADMIN_*`` at start or with
``tuvl iam reset-admin``; both are checked here against a production app that exposes ``iam``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
import structlog
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession
from typer.testing import CliRunner

from tuvl.cli import app as cli_app
from tuvl.cli.commands import iam as iam_cli
from tuvl.core.app import create_app
from tuvl.core.auth import iam_service
from tuvl.core.auth.blacklist import token_blacklist
from tuvl.core.auth.models import (
    IAMDirectory,
    IAMLoginAttempt,
    IAMPasswordToken,
    IAMRevokedToken,
    IAMRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMUser,
    IAMUserRole,
)
from tuvl.core.auth.seed import (
    NO_ADMINISTRATOR_WARNING,
    seed_iam,
    warn_at_boot_if_nobody_can_sign_in,
    warn_if_nobody_can_sign_in,
)
from tuvl.core.bootstrap import SystemRegistry
from tuvl.core.config import settings
from tuvl.core.datasources import postgres

pytestmark = pytest.mark.asyncio

ADMIN = "root@example.com"
PASSWORD = "setup-route-pw-1"
TABLES = [
    IAMDirectory.__table__,
    IAMUser.__table__,
    IAMRole.__table__,
    IAMUserRole.__table__,
    IAMRoleScope.__table__,
    IAMPasswordToken.__table__,
    IAMSessionEnd.__table__,
    IAMRevokedToken.__table__,
    IAMLoginAttempt.__table__,
    SystemRegistry.__table__,
]


@pytest.fixture(autouse=True)
def _clean_blacklist() -> Iterator[None]:
    token_blacklist.reset_cache()
    yield
    token_blacklist.reset_cache()


@pytest.fixture
def db_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """An empty IAM database in a file, opened anew on every call as the command and the server do."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'iam.db'}"

    async def create() -> None:
        engine = create_async_engine(url)
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all, tables=TABLES)
        await engine.dispose()

    asyncio.run(create())

    async def session_gen() -> AsyncIterator[AsyncSession]:
        engine = create_async_engine(url)
        session = AsyncSession(engine, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()
            await engine.dispose()

    async def no_close() -> None:
        return None

    monkeypatch.setattr(postgres, "_PRIMARY_DS", "main")
    monkeypatch.setitem(postgres._sessions_rw, "main", object())
    monkeypatch.setattr(postgres, "get_primary_rw_session", session_gen)
    monkeypatch.setattr(postgres, "close_db", no_close)
    monkeypatch.setattr(iam_cli, "_load_project", lambda _dir: None)
    monkeypatch.setattr(iam_cli, "_load_config", lambda _dir: None)
    return url


def _server(
    monkeypatch: pytest.MonkeyPatch, *, production: bool, expose: str = "auth,iam"
) -> FastAPI:
    monkeypatch.setattr(settings, "tuvl_dev_mode", not production)
    monkeypatch.setattr(settings, "tuvl_api_expose", expose)
    return create_app()


async def _call(app: FastAPI, method: str, path: str, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


async def _sign_in(app: FastAPI, password: str = PASSWORD):
    return await _call(app, "POST", "/auth/token", data={"username": ADMIN, "password": password})


async def test_a_session_store_that_is_down_answers_503_and_changes_nothing(db_url, monkeypatch):
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    from tuvl.core.auth import iam_service
    from tuvl.core.infra import redis as redis_infra

    async for session in postgres.get_primary_rw_session():
        user, _ = await iam_service.create_user(session, email=ADMIN, password=PASSWORD)
        link, _ = await iam_service.issue_password_token(session, user.id)
    app = _server(monkeypatch, production=True)
    with monkeypatch.context() as down:
        down.setattr(
            redis_infra,
            "_redis_client",
            Redis(host="127.0.0.1", port=1, retry=Retry(NoBackoff(), 0)),
        )
        down.setattr(redis_infra, "_redis_available", True)
        # signing in asks the store nothing; using a token does, and so does ending sessions
        token = (await _sign_in(app)).json()["access_token"]
        me = await _call(app, "GET", "/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 503, me.text
        body = {"token": link, "password": "another-password-1"}
        refused = await _call(app, "POST", "/auth/password/set", json=body)
        assert refused.status_code == 503, refused.text
    assert (await _sign_in(app)).status_code == 200
    assert (await _call(app, "POST", "/auth/password/set", json=body)).status_code == 204


async def test_a_production_server_that_exposes_iam_has_no_setup_route(db_url, monkeypatch):
    app = _server(monkeypatch, production=True)
    paths = {(m, r.path) for r in app.routes for m in getattr(r, "methods", ())}
    assert ("POST", "/auth/bootstrap") not in paths
    assert ("GET", "/auth/admin/users") in paths

    body = {"email": ADMIN, "password": PASSWORD}
    assert (await _call(app, "POST", "/auth/bootstrap", json=body)).status_code == 404
    assert (await _call(app, "GET", "/auth/admin/users")).status_code == 401


async def test_a_development_server_still_serves_the_setup_route(db_url, monkeypatch):
    app = _server(monkeypatch, production=False)
    body = {"email": ADMIN, "password": PASSWORD}
    first = await _call(app, "POST", "/auth/bootstrap", json=body)
    assert first.status_code == 200 and first.json()["access_token"]
    assert (await _call(app, "POST", "/auth/bootstrap", json=body)).status_code == 409


async def test_the_start_variables_make_the_first_administrator_in_production(db_url, monkeypatch):
    app = _server(monkeypatch, production=True)
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_email", ADMIN)
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_password", PASSWORD)
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_password_file", None)

    from tuvl.core.auth.seed import seed_iam_at_boot

    result = await seed_iam_at_boot()
    assert result is not None and result.status == "seeded" and result.admin_email == ADMIN

    signed_in = await _sign_in(app)
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["access_token"]
    users = await _call(
        app, "GET", "/auth/admin/users", headers={"Authorization": f"Bearer {token}"}
    )
    assert users.status_code == 200


async def test_the_cli_command_makes_the_first_administrator_in_production(db_url, monkeypatch):
    app = _server(monkeypatch, production=True)
    assert (await _sign_in(app)).status_code == 401

    done = await asyncio.to_thread(
        CliRunner().invoke,
        cli_app,
        ["iam", "reset-admin", ADMIN],
        env={"TUVL_IAM_NEW_PASSWORD": PASSWORD},
    )
    assert done.exit_code == 0, done.output

    signed_in = await _sign_in(app)
    assert signed_in.status_code == 200, signed_in.text
    token = signed_in.json()["access_token"]
    users = await _call(
        app, "GET", "/auth/admin/users", headers={"Authorization": f"Bearer {token}"}
    )
    assert users.status_code == 200


@pytest.fixture
async def session(db_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(db_url)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


def _admin_variables(monkeypatch: pytest.MonkeyPatch, email: str | None, password: str | None):
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_email", email)
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_password", password)
    monkeypatch.setattr(settings, "tuvl_bootstrap_admin_password_file", None)


async def _warnings(call) -> tuple[bool, list[dict]]:
    with structlog.testing.capture_logs() as logs:
        warned = await call()
    return warned, [e for e in logs if e["event"] == "iam.no_administrator"]


async def test_the_warning_names_both_ways_in_one_sentence():
    assert NO_ADMINISTRATOR_WARNING.count(". ") == 0
    assert "nobody can sign in" in NO_ADMINISTRATOR_WARNING
    assert "TUVL_BOOTSTRAP_ADMIN_EMAIL" in NO_ADMINISTRATOR_WARNING
    assert "tuvl iam reset-admin" in NO_ADMINISTRATOR_WARNING


async def test_it_warns_when_there_is_no_user_and_no_variables(session, monkeypatch):
    _admin_variables(monkeypatch, None, None)
    warned, logs = await _warnings(lambda: warn_if_nobody_can_sign_in(session))
    assert warned and len(logs) == 1 and logs[0]["note"] == NO_ADMINISTRATOR_WARNING
    assert logs[0]["log_level"] == "warning"


async def test_it_warns_when_only_one_variable_is_set(session, monkeypatch):
    _admin_variables(monkeypatch, ADMIN, None)
    warned, _ = await _warnings(lambda: warn_if_nobody_can_sign_in(session))
    assert warned


async def test_it_is_quiet_when_both_variables_are_set(session, monkeypatch):
    _admin_variables(monkeypatch, ADMIN, PASSWORD)
    warned, logs = await _warnings(lambda: warn_if_nobody_can_sign_in(session))
    assert not warned and not logs


async def test_it_is_quiet_when_a_user_exists(session, monkeypatch):
    _admin_variables(monkeypatch, None, None)
    await iam_service.bootstrap(session, email=ADMIN, password=PASSWORD)
    warned, logs = await _warnings(lambda: warn_if_nobody_can_sign_in(session))
    assert not warned and not logs


async def test_it_is_quiet_after_the_seed_made_the_administrator(session, monkeypatch):
    _admin_variables(monkeypatch, ADMIN, PASSWORD)
    await seed_iam(session, roles=[], admin_email=ADMIN, admin_password=PASSWORD)
    await session.commit()
    _admin_variables(monkeypatch, None, None)
    warned, _ = await _warnings(lambda: warn_if_nobody_can_sign_in(session))
    assert not warned


@pytest.mark.parametrize(
    ("production", "expose", "warns"),
    [
        (True, "auth,iam", True),
        (True, "auth", False),
        (False, "auth,iam", False),
    ],
)
async def test_the_start_warns_only_where_a_production_server_exposes_iam(
    db_url, monkeypatch, production, expose, warns
):
    _admin_variables(monkeypatch, None, None)
    monkeypatch.setattr(settings, "tuvl_dev_mode", not production)
    monkeypatch.setattr(settings, "tuvl_api_expose", expose)
    warned, logs = await _warnings(warn_at_boot_if_nobody_can_sign_in)
    assert warned is warns and len(logs) == int(warns)
