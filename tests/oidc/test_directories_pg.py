"""Directories on Postgres: a database an earlier version made gets the column and the tables, and a
change of access or of a directory waits for the codes, tokens and people it would otherwise miss."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl.core.auth import directories, iam_service
from tuvl.core.auth.models import (
    IAMDirectory,
    IAMLoginAttempt,
    IAMOAuthState,
    IAMPasswordToken,
    IAMRevokedToken,
    IAMRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMUser,
    IAMUserRole,
)
from tuvl.core.datasources import postgres
from tuvl.core.oidc import stored_clients
from tuvl.core.oidc.clients import OIDCClient
from tuvl.core.oidc.models import CLIENT_TABLES, PROVIDER_TABLES, OIDCClientDirectory

IAM = (
    IAMDirectory,
    IAMUser,
    IAMRole,
    IAMUserRole,
    IAMRoleScope,
    IAMPasswordToken,
    IAMSessionEnd,
    IAMRevokedToken,
    IAMLoginAttempt,
    IAMOAuthState,
)
TABLES = [t.__table__ for t in (*IAM, *PROVIDER_TABLES, *CLIENT_TABLES)]
USERS = IAMUser.__table__.name
FILE_CLIENT = OIDCClient("hr", "s" * 20, ("https://hr.test/cb",), (), "RS256", True)


@pytest.fixture
async def hub(pg_engine: AsyncEngine) -> AsyncIterator[AsyncEngine]:  # noqa: F811
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
    yield pg_engine
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))


async def _columns(engine: AsyncEngine, table: str) -> dict[str, bool]:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda c: {col["name"]: col["nullable"] for col in sa.inspect(c).get_columns(table)}
        )


async def test_a_database_an_earlier_version_made_gets_the_column_and_the_tables(
    hub: AsyncEngine,
) -> None:
    older = [
        t
        for t in TABLES
        if t.name not in (IAMDirectory.__table__.name, OIDCClientDirectory.__table__.name)
    ]
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=older))
        await conn.execute(sa.text(f'DROP INDEX IF EXISTS "ix_{USERS}_directory"'))
        await conn.execute(sa.text(f'ALTER TABLE "{USERS}" DROP COLUMN directory'))
        for email in ("ada@corp.test", "bo@corp.test"):
            await conn.execute(
                sa.text(
                    f'INSERT INTO "{USERS}" (id, email, is_active, email_verified, created_at) '
                    "VALUES (gen_random_uuid(), :e, true, true, now())"
                ),
                {"e": email},
            )
    assert "directory" not in await _columns(hub, USERS)

    # what startup runs on the primary datasource (postgres.py: init_db, the IAM tables)
    await postgres.ensure_schema(hub, TABLES, extra=postgres.ensure_iam_columns)
    await postgres.ensure_iam_indexes(hub)

    columns = await _columns(hub, USERS)
    assert columns["directory"] is False
    async with AsyncSession(hub) as db:
        people = (await db.exec(select(IAMUser.email, IAMUser.directory))).all()
        assert sorted(people) == [("ada@corp.test", "default"), ("bo@corp.test", "default")]
        built_in = await db.get(IAMDirectory, "default")
        assert built_in is not None and built_in.name == "Default"
        assert [d.id for d, n in await directories.list_all(db)] == ["default"]
    async with hub.connect() as conn:
        indexes = await conn.run_sync(
            lambda c: {i["name"] for i in sa.inspect(c).get_indexes(USERS)}
        )
    assert f"ix_{USERS}_directory" in indexes

    # a second start changes nothing and does not repeat the built-in row
    await postgres.ensure_schema(hub, TABLES, extra=postgres.ensure_iam_columns)
    async with AsyncSession(hub) as db:
        assert len((await db.exec(select(IAMDirectory))).all()) == 1


async def test_a_database_with_no_directory_row_makes_it_on_demand(hub: AsyncEngine) -> None:
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    async with AsyncSession(hub) as db:
        assert await db.get(IAMDirectory, "default") is None
        assert [d.id for d, _ in await directories.list_all(db)] == ["default"]
        assert await db.get(IAMDirectory, "default") is not None


async def test_removing_a_directory_waits_for_a_person_being_put_in_it(hub: AsyncEngine) -> None:
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    async with AsyncSession(hub, expire_on_commit=False) as db:
        await directories.create(db, "staff", "Staff", None, "admin")

    putting = AsyncSession(hub, expire_on_commit=False)
    removing = AsyncSession(hub, expire_on_commit=False)
    try:
        # the person is not committed yet: the directory's row is held
        user = IAMUser(email="sam@corp.test", directory="staff")
        assert await directories.usable(putting, "staff")
        putting.add(user)
        await putting.flush()

        deleting = asyncio.create_task(directories.remove(removing, "staff"))
        await asyncio.sleep(0.5)
        assert not deleting.done(), "the removal did not wait for the person being put in"
        await putting.commit()
        with pytest.raises(directories.DirectoryInUseError):
            await asyncio.wait_for(deleting, 5)
    finally:
        await putting.close()
        await removing.close()
    async with AsyncSession(hub) as db:
        assert await db.get(IAMDirectory, "staff") is not None


async def test_a_change_of_access_waits_for_the_codes_being_issued(hub: AsyncEngine) -> None:
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    issuing = AsyncSession(hub, expire_on_commit=False)
    changing = AsyncSession(hub, expire_on_commit=False)
    try:
        # a file's application has no row: the issue holds it by an advisory lock
        assert await stored_clients.hold_enabled(issuing, FILE_CLIENT)
        change = asyncio.create_task(stored_clients.lock_for_change(changing, FILE_CLIENT))
        await asyncio.sleep(0.5)
        assert not change.done(), "the change did not wait for the code being issued"
        await issuing.commit()
        await asyncio.wait_for(change, 5)
    finally:
        await issuing.close()
        await changing.close()


async def test_a_person_is_made_in_a_directory_through_the_service(hub: AsyncEngine) -> None:
    async with hub.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))
    async with AsyncSession(hub, expire_on_commit=False) as db:
        await directories.create(db, "staff", "Staff", None, "admin")
        user, _ = await iam_service.create_user(
            db, email="sam@corp.test", password="pw-123456!", directory="staff"
        )
        assert user.directory == "staff"
        with pytest.raises(iam_service.ValidationError):
            await iam_service.create_user(db, email="x@corp.test", directory="nope")
