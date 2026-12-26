"""A stored application on Postgres: its table appears in a database an earlier version made, and the
row of an application is held while a code or tokens are issued (needs real concurrent connections)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMLoginAttempt, IAMRole, IAMRoleScope, IAMUser, IAMUserRole
from tuvl.core.config import settings
from tuvl.core.datasources import postgres
from tuvl.core.oidc import keys as oidc_keys
from tuvl.core.oidc import service, stored_clients
from tuvl.core.oidc.clients import secret_digest
from tuvl.core.oidc.models import CLIENT_TABLES, PROVIDER_TABLES, OIDCStoredClient, OIDCToken

IAM = (IAMUser, IAMRole, IAMUserRole, IAMRoleScope, IAMLoginAttempt)
TABLES = [t.__table__ for t in (*IAM, *PROVIDER_TABLES, *CLIENT_TABLES)]


@pytest.fixture
async def hub(pg_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:  # noqa: F811
    monkey = pytest.MonkeyPatch()
    monkey.setattr(settings, "tuvl_oidc_issuer", "https://iam.test")
    oidc_keys.reset()
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
    yield pg_engine
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
    oidc_keys.reset()
    monkey.undo()


async def test_the_table_is_made_in_a_database_an_earlier_version_made(hub: AsyncEngine) -> None:
    earlier = [t for t in TABLES if t.name != OIDCStoredClient.__table__.name]
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=earlier))
        found = await conn.run_sync(
            lambda c: sa.inspect(c).has_table(OIDCStoredClient.__table__.name)
        )
    assert not found

    # what startup runs on the primary datasource (postgres.py: init_db, the IAM tables)
    await postgres.ensure_schema(hub, TABLES, extra=postgres.ensure_iam_columns)

    async with hub.connect() as conn:
        columns = await conn.run_sync(
            lambda c: {
                col["name"]: col["nullable"]
                for col in sa.inspect(c).get_columns(OIDCStoredClient.__table__.name)
            }
        )
    assert set(columns) == {
        "client_id",
        "description",
        "enabled",
        "redirect_uris",
        "post_logout_redirect_uris",
        "sign_in_page",
        "id_token_alg",
        "refresh_tokens",
        "require_role",
        "assignable_roles",
        "max_invitations_per_hour",
        "secret_hash",
        "old_secret_hash",
        "old_secret_expires_at",
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
    }
    assert columns["old_secret_hash"] and columns["sign_in_page"] and not columns["secret_hash"]


async def test_deleting_an_application_waits_for_the_tokens_being_issued(hub: AsyncEngine) -> None:
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    async with AsyncSession(hub, expire_on_commit=False) as db:
        user, _ = await iam_service.create_user(db, email="ada@corp.test", password="pw-123456!")
        _, sso = await service.start_session(db, user)
        row, secret = await stored_clients.create(
            db,
            "crm",
            {**stored_clients.FIELDS, "redirect_uris": ["https://crm.corp.example/cb"]},
            "admin",
        )
        assert row.secret_hash == secret_digest(secret)
    client = stored_clients.to_client(row)

    issuing = AsyncSession(hub, expire_on_commit=False)
    removing = AsyncSession(hub, expire_on_commit=False)
    try:
        grant = service.Grant(
            client=client,
            user=user,
            session_id=sso.id,
            scope="openid offline_access",
            auth_time=sso.auth_time,
        )
        # the tokens are added and not yet committed: the application's row is held
        await stored_clients.hold_enabled(issuing, client)
        issuing.add(
            OIDCToken(
                token_hash="t" * 64,
                kind="access",
                client_id="crm",
                user_id=user.id,
                session_id=sso.id,
                scope=grant.scope,
                family="f",
                expires_at=service.now(),
            )
        )
        await issuing.flush()

        async def delete() -> dict[str, int]:
            locked = await stored_clients.get_row(removing, "crm", lock=True)
            assert locked is not None
            return await stored_clients.remove(removing, locked)

        deleting = asyncio.create_task(delete())
        await asyncio.sleep(0.5)
        assert not deleting.done(), "the delete did not wait for the tokens being issued"
        await issuing.commit()
        await asyncio.wait_for(deleting, 5)
    finally:
        await issuing.close()
        await removing.close()

    async with AsyncSession(hub) as db:
        assert (await db.exec(select(OIDCToken))).all() == []
        assert await stored_clients.get_row(db, "crm") is None
        # an issue that arrives after the delete is refused
        assert not await stored_clients.hold_enabled(db, client)
