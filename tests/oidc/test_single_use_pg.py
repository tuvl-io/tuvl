"""Codes and refresh tokens are used once, also when two requests arrive together (Postgres: needs real
concurrent connections)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMLoginAttempt, IAMRole, IAMRoleScope, IAMUser, IAMUserRole
from tuvl.core.config import settings
from tuvl.core.oidc import keys as oidc_keys
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import OIDCClient
from tuvl.core.oidc.models import PROVIDER_TABLES, OIDCToken

TABLES = [
    t.__table__
    for t in (IAMUser, IAMRole, IAMUserRole, IAMRoleScope, IAMLoginAttempt, *PROVIDER_TABLES)
]
CLIENT = OIDCClient("hr", "s" * 20, ("https://hr.test/cb",), (), "RS256", True)
PARALLEL = 6


@pytest.fixture
async def hub(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncEngine]:
    monkeypatch.setattr(settings, "tuvl_oidc_issuer", "https://iam.test")
    oidc_keys.reset()
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    yield pg_engine
    async with pg_engine.begin() as conn:
        # a test that failed leaves its transactions open, and dropping the tables would wait for them for ever
        await conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                "AND (state LIKE 'idle in transaction%' OR wait_event_type = 'Lock')"
            )
        )
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
    oidc_keys.reset()


async def _connected(engine: AsyncEngine) -> list[AsyncSession]:
    """Sessions whose connections are already open, so the requests below really overlap."""
    sessions = [AsyncSession(engine, expire_on_commit=False) for _ in range(PARALLEL)]
    for db in sessions:
        await db.exec(text("SELECT 1"))  # type: ignore[call-overload]
        await db.rollback()
    return sessions


async def _signed_in(engine: AsyncEngine):
    async with AsyncSession(engine, expire_on_commit=False) as db:
        user, _ = await iam_service.create_user(db, email="ada@corp.test", password="pw-123456!")
        _, sso = await service.start_session(db, user)
    return user, sso


async def test_a_code_redeemed_by_several_requests_at_once_works_once(hub: AsyncEngine) -> None:
    _, sso = await _signed_in(hub)
    verifier = "v" * 50
    async with AsyncSession(hub, expire_on_commit=False) as db:
        code = await service.issue_code(
            db,
            client=CLIENT,
            session=sso,
            redirect_uri="https://hr.test/cb",
            scope="openid",
            nonce=None,
            code_challenge=service._s256(verifier),
        )

    async def redeem(db: AsyncSession) -> str:
        try:
            await service.redeem_code(
                db, client=CLIENT, code=code, redirect_uri="https://hr.test/cb", verifier=verifier
            )
            return "redeemed"
        except service.OAuthError as exc:
            return exc.error
        finally:
            await db.close()

    results = await asyncio.gather(*(redeem(db) for db in await _connected(hub)))
    assert sorted(results) == ["invalid_grant"] * (PARALLEL - 1) + ["redeemed"]


async def test_a_refresh_token_used_by_several_requests_at_once_ends_the_family(
    hub: AsyncEngine,
) -> None:
    user, sso = await _signed_in(hub)
    async with AsyncSession(hub, expire_on_commit=False) as db:
        first = await service.issue_tokens(
            db,
            service.Grant(
                client=CLIENT, user=user, session_id=sso.id, scope="openid", auth_time=sso.auth_time
            ),
        )

    async def rotate(db: AsyncSession) -> str:
        try:
            grant = await service.refresh_grant(
                db, client=CLIENT, refresh_token=first["refresh_token"]
            )
            await service.issue_tokens(db, grant)
            return "rotated"
        except service.OAuthError as exc:
            return exc.error
        finally:
            await db.close()

    results = await asyncio.gather(*(rotate(db) for db in await _connected(hub)))
    assert sorted(results) == ["invalid_grant"] * (PARALLEL - 1) + ["rotated"]
    async with AsyncSession(hub) as db:
        live = await db.exec(
            select(OIDCToken).where(col(OIDCToken.revoked).is_(False), OIDCToken.kind == "refresh")
        )
        # the one that got through is revoked with the rest: the token had been copied
        assert live.all() == []


async def _a_request_waits_for_a_lock(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        for _ in range(250):
            waiting = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
            if waiting:
                return
            # a transaction keeps the list of connections it saw first; the request may connect after that
            await conn.rollback()
            await asyncio.sleep(0.02)
    raise AssertionError("no request is waiting for a lock")


async def test_requests_that_lost_a_refresh_token_do_not_wait_for_each_other(
    hub: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request that lost the claim still holds the token's row, and a request that revokes the family
    locks the family's rows from the first one on; with both under way each waits for the other's row
    (a deadlock, which one request would see as a server error). The loser is held back just before it
    revokes, so that the interleaving is the same on every run."""
    user, sso = await _signed_in(hub)
    async with AsyncSession(hub, expire_on_commit=False) as db:
        first = await service.issue_tokens(
            db,
            service.Grant(
                client=CLIENT, user=user, session_id=sso.id, scope="openid", auth_time=sso.auth_time
            ),
        )
    winner, loser, late = (AsyncSession(hub, expire_on_commit=False) for _ in range(3))
    at_the_gate, release = asyncio.Event(), asyncio.Event()
    revoke_family = service._revoke_family

    async def held_back(db: AsyncSession, family: str) -> None:
        if db is loser:
            at_the_gate.set()
            await release.wait()
        await revoke_family(db, family)

    monkeypatch.setattr(service, "_revoke_family", held_back)

    async def present(db: AsyncSession) -> str:
        try:
            await service.refresh_grant(db, client=CLIENT, refresh_token=first["refresh_token"])
            return "rotated"
        except service.OAuthError as exc:
            return exc.error
        finally:
            await db.close()

    grant = await service.refresh_grant(winner, client=CLIENT, refresh_token=first["refresh_token"])
    losing = asyncio.create_task(present(loser))
    await _a_request_waits_for_a_lock(hub)
    await service.issue_tokens(winner, grant)
    await winner.close()
    await at_the_gate.wait()
    reusing = asyncio.create_task(present(late))
    await _a_request_waits_for_a_lock(hub)
    release.set()

    assert await asyncio.gather(losing, reusing) == ["invalid_grant", "invalid_grant"]
    async with AsyncSession(hub) as db:
        live = await db.exec(
            select(OIDCToken).where(col(OIDCToken.revoked).is_(False), OIDCToken.kind == "refresh")
        )
        assert live.all() == []
