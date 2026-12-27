"""Starting several replicas on one database: the schema is made once, no ALTER runs on an up-to-date
database, a datasource without a read replica holds one pool, and a database that cannot be reached
stops the process it started in rather than the process that started it."""

from __future__ import annotations

import asyncio
import os
import signal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel import SQLModel

from tests.runtime.conftest import PG_URL, pg_engine  # noqa: F401 - shared fixture
from tuvl.core.auth.models import IAMRole, IAMUser
from tuvl.core.config import Settings, settings
from tuvl.core.datasources import loader, postgres

pytestmark = pytest.mark.asyncio

TABLES = [IAMUser.__table__, IAMRole.__table__]


@pytest.fixture
async def empty(pg_engine: AsyncEngine):  # noqa: F811
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
    yield pg_engine
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))


async def test_replicas_starting_together_create_the_schema_once(empty: AsyncEngine) -> None:
    engines = [create_async_engine(PG_URL) for _ in range(6)]
    try:
        await asyncio.gather(*(postgres.ensure_schema(e, TABLES) for e in engines))
    finally:
        for e in engines:
            await e.dispose()
    async with empty.connect() as conn:
        found = await conn.run_sync(
            lambda c: (
                sa.inspect(c).has_table(IAMUser.__table__.name)
                and sa.inspect(c).has_table(IAMRole.__table__.name)
            )
        )
    assert found


async def test_a_process_waits_for_the_schema_lock_without_holding_a_snapshot(
    empty: AsyncEngine,
) -> None:
    holder = await empty.connect()
    try:
        await holder.execute(sa.text("SELECT pg_advisory_lock(:k)"), {"k": postgres._SCHEMA_LOCK})
        with pytest.raises(postgres.PostgresStartupError, match="schema"):
            await postgres.ensure_schema(empty, TABLES, timeout=0.6)
        await holder.execute(sa.text("SELECT pg_advisory_unlock(:k)"), {"k": postgres._SCHEMA_LOCK})
    finally:
        await holder.close()
    await postgres.ensure_schema(empty, TABLES, timeout=5)  # the lock is free: it goes through


async def test_an_up_to_date_database_is_not_altered(empty: AsyncEngine) -> None:
    await postgres.ensure_schema(empty, TABLES)
    seen: list[str] = []

    def record(conn, cursor, statement, *_):
        seen.append(statement)

    event.listen(empty.sync_engine, "before_cursor_execute", record)
    try:
        async with empty.begin() as conn:
            await postgres.ensure_iam_columns(conn)
        await postgres.ensure_schema(empty, TABLES, extra=postgres.ensure_iam_columns)
    finally:
        event.remove(empty.sync_engine, "before_cursor_execute", record)
    assert not [s for s in seen if "ALTER TABLE" in s.upper()]


async def test_a_column_a_table_lacks_is_added(empty: AsyncEngine) -> None:
    await postgres.ensure_schema(empty, TABLES)
    async with empty.begin() as conn:
        await conn.execute(sa.text(f'ALTER TABLE "{IAMRole.__table__.name}" DROP COLUMN is_active'))
    async with empty.begin() as conn:
        await postgres.ensure_iam_columns(conn)
    async with empty.connect() as conn:
        columns = await conn.run_sync(
            lambda c: {col["name"] for col in sa.inspect(c).get_columns(IAMRole.__table__.name)}
        )
    assert "is_active" in columns


async def test_users_of_an_older_database_get_email_verified(empty: AsyncEngine) -> None:
    from tuvl.core.auth.models import IAMUser

    users = IAMUser.__table__.name
    await postgres.ensure_schema(empty, TABLES)
    async with empty.begin() as conn:
        await conn.execute(sa.text(f'ALTER TABLE "{users}" DROP COLUMN email_verified'))
        for email, password, provider in (
            ("made-by-admin@x.test", "hash", None),
            ("federated-only@x.test", None, "google"),
            ("linked@x.test", "hash", "google"),
        ):
            await conn.execute(
                sa.text(
                    f'INSERT INTO "{users}" (id, email, hashed_password, federated_provider, is_active, created_at) '
                    "VALUES (gen_random_uuid(), :e, :p, :f, true, now())"
                ),
                {"e": email, "p": password, "f": provider},
            )
    async with empty.begin() as conn:
        await postgres.ensure_iam_columns(conn)
    async with empty.connect() as conn:
        rows = await conn.execute(sa.text(f'SELECT email, email_verified FROM "{users}"'))
        assert dict(rows.all()) == {
            "made-by-admin@x.test": True,
            "federated-only@x.test": False,
            "linked@x.test": True,
        }


async def test_users_of_an_older_database_get_the_sign_in_time_and_the_maker(
    empty: AsyncEngine,
) -> None:
    from sqlmodel import select
    from sqlmodel.ext.asyncio.session import AsyncSession

    from tuvl.core.auth import iam_service
    from tuvl.core.auth.models import IAMUser

    users = IAMUser.__table__.name
    await postgres.ensure_schema(empty, TABLES)
    async with empty.begin() as conn:
        for column in ("last_sign_in_at", "created_by_client"):
            await conn.execute(sa.text(f'ALTER TABLE "{users}" DROP COLUMN {column}'))
        await conn.execute(
            sa.text(
                f'INSERT INTO "{users}" (id, email, hashed_password, is_active, email_verified, created_at) '
                "VALUES (gen_random_uuid(), 'old@x.test', 'hash', true, true, now())"
            )
        )
    async with empty.begin() as conn:
        await postgres.ensure_iam_columns(conn)
    async with AsyncSession(empty, expire_on_commit=False) as db:
        old = (await db.exec(select(IAMUser))).one()
        assert old.last_sign_in_at is None and old.created_by_client is None
        await iam_service.note_sign_in(db, old)
        old.created_by_client = "hr"
        db.add(old)
        await db.commit()
    async with AsyncSession(empty, expire_on_commit=False) as db:
        seen = (await db.exec(select(IAMUser))).one()
        assert seen.last_sign_in_at is not None and seen.last_sign_in_at.tzinfo is None
        assert seen.created_by_client == "hr"


# ── one pool unless there is a read replica ───────────────────────────────────


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch):
    def declare(**connection: Any) -> None:
        entry = {
            "spec": {
                "type": "postgres",
                "connection": {
                    "host": "db.internal",
                    "port": 5432,
                    "database": "d",
                    "username": "u",
                    "password": "p",
                    **connection,
                },
            }
        }
        monkeypatch.setattr(postgres, "DATASOURCE_REGISTRY", {"main": entry})
        monkeypatch.setattr(loader, "PRIMARY_DS", "main")

    for store in (postgres._engines_rw, postgres._engines_ro):
        store.clear()
    for store in (postgres._sessions_rw, postgres._sessions_ro):
        store.clear()
    yield declare
    for store in (postgres._engines_rw, postgres._engines_ro):
        store.clear()
    for store in (postgres._sessions_rw, postgres._sessions_ro):
        store.clear()


async def test_without_a_read_replica_there_is_one_pool(registry) -> None:
    registry()
    postgres._build_engines()
    assert postgres._engines_ro["main"] is postgres._engines_rw["main"]
    assert postgres._sessions_ro["main"] is postgres._sessions_rw["main"]
    await postgres.close_db()


async def test_with_a_read_replica_there_are_two(registry) -> None:
    registry(ro_host="replica.internal")
    postgres._build_engines()
    assert postgres._engines_ro["main"] is not postgres._engines_rw["main"]
    assert "replica.internal" in str(postgres._engines_ro["main"].url)
    await postgres.close_db()


def test_the_pool_settings_nothing_read_are_gone() -> None:
    for name in ("db_echo", "db_pool_min", "db_pool_max"):
        assert name not in Settings.model_fields


# ── a database that cannot be reached ─────────────────────────────────────────


async def test_in_development_the_reloader_is_stopped_and_the_process_exits(monkeypatch) -> None:
    from tuvl.core import app as app_module

    killed: list[tuple[int, int]] = []
    exited: list[int] = []
    monkeypatch.setattr(settings, "tuvl_dev_mode", True)
    monkeypatch.setenv("TUVL_DEV_RELOADER", "1")  # set by `tuvl dev` for its children
    monkeypatch.setattr(app_module.os, "getppid", lambda: 4242)
    monkeypatch.setattr(app_module.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(app_module.os, "_exit", lambda code: exited.append(code))
    await app_module._database_unreachable(postgres.PostgresStartupError("down"))
    assert killed == [(4242, signal.SIGTERM)] and exited == [1]


async def test_in_production_the_startup_fails_without_touching_the_parent(monkeypatch) -> None:
    from tuvl.core import app as app_module

    killed: list[int] = []
    monkeypatch.setattr(settings, "tuvl_dev_mode", False)
    monkeypatch.setattr(app_module.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(app_module.os, "_exit", lambda code: killed.append(-code))
    assert os.getppid() != 0
    with pytest.raises(postgres.PostgresStartupError, match="down"):
        await app_module._database_unreachable(postgres.PostgresStartupError("down"))
    assert killed == []


async def test_model_versions_are_recorded_once_by_replicas_and_survive_a_date_default(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two replicas on a new database both inserted the same rows and one died on the unique constraint;
    and YAML reads ``default: 2024-01-01`` as a date, which json.dumps refused."""
    import datetime as dt
    import json

    from tuvl.core.models import loader as model_loader
    from tuvl.core.models.model_version import ModelVersion, sync_model_versions

    table = ModelVersion.__table__  # type: ignore[attr-defined]
    document = {
        "kind": "ModelDefinition",
        "metadata": {"name": "Contract"},
        "spec": {"fields": [{"name": "starts_on", "type": "date", "default": dt.date(2024, 1, 1)}]},
    }
    monkeypatch.setattr(model_loader, "MODEL_VERSION_REGISTRY", {"Contract": {"v1": document}})
    monkeypatch.setattr(postgres, "_engines_rw", {"main": pg_engine})
    monkeypatch.setattr(postgres, "_PRIMARY_DS", "main")
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: table.drop(c, checkfirst=True))
        await conn.run_sync(table.create)
    try:
        await asyncio.gather(*(sync_model_versions() for _ in range(6)))
        async with pg_engine.begin() as conn:
            await conn.execute(sa.update(table).values(enabled=False))  # an administrator's toggle
        await sync_model_versions()  # the next start keeps it
        async with pg_engine.connect() as conn:
            rows = (
                await conn.execute(sa.select(table.c.name, table.c.enabled, table.c.config_json))
            ).all()
        assert [(r.name, r.enabled) for r in rows] == [("Contract", False)]
        assert json.loads(rows[0].config_json)["spec"]["fields"][0]["default"] == "2024-01-01"
    finally:
        async with pg_engine.begin() as conn:
            await conn.run_sync(lambda c: table.drop(c, checkfirst=True))


async def test_a_toggle_that_cannot_be_applied_does_not_stop_the_start(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An administrator turned on a version that shares a table with an enabled one of another shape:
    the next start raised in init_db and the server could not come up to undo it."""
    import sqlmodel
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlmodel.ext.asyncio.session import AsyncSession
    from structlog.testing import capture_logs

    from tuvl.core.models import loader as model_loader
    from tuvl.core.models.model_version import ModelVersion, apply_db_enabled_overrides

    def document(version: str, enabled: bool, extra: list[dict[str, Any]]) -> dict[str, Any]:
        fields = [{"name": "id", "type": "uuid", "primary_key": True}, *extra]
        return {
            "kind": "ModelDefinition",
            "enabled": enabled,
            "metadata": {"name": "Toggled", "schema_version": version},
            "spec": {"tablename": "toggled", "fields": fields},
        }

    for name in (
        "MODEL_REGISTRY",
        "MODEL_VERSION_REGISTRY",
        "MODEL_DATASOURCE_MAP",
        "MODEL_RELATIONS",
    ):
        monkeypatch.setattr(model_loader, name, {})
    monkeypatch.setattr(model_loader, "SCHEMA_REGISTRY", {})
    monkeypatch.setattr(sqlmodel.SQLModel, "metadata", sa.MetaData())
    model_loader._register_model_from_dict(document("v1", True, []), "v1.yaml")
    model_loader._register_model_from_dict(
        document("v2", False, [{"name": "score", "type": "integer", "required": True}]), "v2.yaml"
    )
    table = ModelVersion.__table__  # type: ignore[attr-defined]
    monkeypatch.setattr(postgres, "_engines_rw", {"main": pg_engine})
    monkeypatch.setattr(
        postgres,
        "_sessions_rw",
        {"main": async_sessionmaker(pg_engine, class_=AsyncSession, expire_on_commit=False)},
    )
    monkeypatch.setattr(postgres, "_PRIMARY_DS", "main")
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: table.drop(c, checkfirst=True))
    await apply_db_enabled_overrides()  # a first start: no table yet, nothing to apply
    async with pg_engine.begin() as conn:
        await conn.run_sync(table.create)
        await conn.execute(
            sa.insert(table).values(
                name="Toggled", schema_version="v2", enabled=True, config_json="{}"
            )
        )
    try:
        with capture_logs() as logs:
            await apply_db_enabled_overrides()
        assert [e["event"] for e in logs if e["log_level"] == "error"] == [
            "model_versions.override.refused"
        ]
        assert model_loader.MODEL_REGISTRY["Toggled"].__schema_version__ == "v1"  # type: ignore[attr-defined]
    finally:
        async with pg_engine.begin() as conn:
            await conn.run_sync(lambda c: table.drop(c, checkfirst=True))


async def test_client_roles_of_an_older_database_get_who_gave_them(empty: AsyncEngine) -> None:
    from tuvl.core.oidc.models import OIDCUserAppRole

    held = OIDCUserAppRole.__table__
    tables = [*TABLES, held]
    users = IAMUser.__table__.name
    try:
        await postgres.ensure_schema(empty, tables)
        async with empty.begin() as conn:
            for column in ("given_by", "given_at"):
                await conn.execute(sa.text(f'ALTER TABLE "{held.name}" DROP COLUMN {column}'))
            await conn.execute(
                sa.text(
                    f'INSERT INTO "{users}" (id, email, is_active, email_verified, created_at) '
                    "VALUES ('00000000-0000-0000-0000-000000000001', 'a@x.test', true, true, now())"
                )
            )
            await conn.execute(
                sa.text(
                    f'INSERT INTO "{held.name}" (user_id, client_id, role) '
                    "VALUES ('00000000-0000-0000-0000-000000000001', 'hr', 'employee')"
                )
            )
        async with empty.begin() as conn:
            await postgres.ensure_iam_columns(conn)
        async with empty.connect() as conn:
            row = (
                await conn.execute(sa.text(f'SELECT role, given_by, given_at FROM "{held.name}"'))
            ).one()
        assert tuple(row) == ("employee", None, None)
        seen: list[str] = []

        def record(conn, cursor, statement, *_):
            seen.append(statement)

        event.listen(empty.sync_engine, "before_cursor_execute", record)
        try:
            async with empty.begin() as conn:
                await postgres.ensure_iam_columns(conn)
        finally:
            event.remove(empty.sync_engine, "before_cursor_execute", record)
        assert not [s for s in seen if "ALTER TABLE" in s.upper()]
    finally:
        async with empty.begin() as conn:
            await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=tables))
