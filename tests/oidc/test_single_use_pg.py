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
