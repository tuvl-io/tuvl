"""The tables RLS covers are real, and the role the engine connects as can be checked for bypassing it."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.runtime.conftest import PG_URL
from tuvl.core.datasources import rls

ROLES = {"tuvl_rls_plain": "NOBYPASSRLS", "tuvl_rls_bypass": "BYPASSRLS"}


def test_every_hand_listed_system_table_is_a_real_tenant_table() -> None:
    import tuvl.core.artifacts.models  # noqa: F401 — defines its tables
    import tuvl.core.models.system  # noqa: F401
    import tuvl.runtime.models  # noqa: F401
    from tuvl.core.models.base import tenant_tables

    real = {table.name for table in tenant_tables()}
    assert set(rls._SYSTEM_TENANT_TABLES) <= real, set(rls._SYSTEM_TENANT_TABLES) - real


@pytest.fixture
async def pg() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(PG_URL, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            for name, attribute in ROLES.items():
                await conn.execute(text(f"DROP ROLE IF EXISTS {name}"))
                await conn.execute(text(f"CREATE ROLE {name} NOLOGIN {attribute}"))
    except Exception as exc:  # no database, or a role that may not create roles
        await engine.dispose()
        pytest.skip(f"cannot prepare roles on Postgres at TUVL_TEST_PG_URL ({type(exc).__name__})")
    yield engine
    async with engine.begin() as conn:
        for name in ROLES:
            await conn.execute(text(f"DROP ROLE IF EXISTS {name}"))
    await engine.dispose()


async def _reason(engine: AsyncEngine, role: str | None = None) -> str | None:
    async with engine.begin() as conn:
        if role:
            await conn.execute(text(f"SET LOCAL ROLE {role}"))
        return await rls.rls_bypass_reason(conn)


async def test_a_role_that_is_neither_superuser_nor_bypassrls_is_enforced(pg: AsyncEngine) -> None:
    assert await _reason(pg, "tuvl_rls_plain") is None


async def test_a_bypassrls_role_ignores_the_policies(pg: AsyncEngine) -> None:
    assert await _reason(pg, "tuvl_rls_bypass") == "it has BYPASSRLS"


async def test_the_connecting_role_is_judged_by_its_own_attributes(pg: AsyncEngine) -> None:
    async with pg.begin() as conn:
        superuser = (
            await conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).scalar_one()
    assert await _reason(pg) == ("it is a superuser" if superuser else None)


async def test_the_boot_check_says_nothing_outside_multi_tenant_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tuvl.core.bootstrap.LOCKED_DEPLOYMENT_MODE", "single_tenant")
    assert await rls.check_tenant_isolation_at_boot(production=True) == []


async def _answer(value: object):  # noqa: ANN202
    return value


@pytest.mark.parametrize(
    ("bypass", "missing", "said"),
    [
        ("it is a superuser", [], "ignores row-level security because it is a superuser"),
        (None, ["invoice", "order"], "no tenant policy on invoice, order"),
    ],
)
async def test_a_production_start_refuses_a_database_that_does_not_isolate_tenants(
    monkeypatch: pytest.MonkeyPatch, bypass: str | None, missing: list[str], said: str
) -> None:
    monkeypatch.setattr("tuvl.core.bootstrap.LOCKED_DEPLOYMENT_MODE", "multi_tenant")
    monkeypatch.setattr(rls, "primary_role_bypass_reason", lambda: _answer(bypass))
    monkeypatch.setattr(rls, "find_tables_missing_rls_policy", lambda: _answer(missing))
    with pytest.raises(rls.TenantIsolationError, match=said):
        await rls.check_tenant_isolation_at_boot(production=True)
    [problem] = await rls.check_tenant_isolation_at_boot(
        production=False
    )  # development: it says so
    assert said in problem


async def test_a_start_goes_on_when_every_tenant_table_is_policed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tuvl.core.bootstrap.LOCKED_DEPLOYMENT_MODE", "multi_tenant")
    monkeypatch.setattr(rls, "primary_role_bypass_reason", lambda: _answer(None))
    monkeypatch.setattr(rls, "find_tables_missing_rls_policy", lambda: _answer([]))
    assert await rls.check_tenant_isolation_at_boot(production=True) == []


async def test_the_generated_policies_apply_to_a_table_named_like_a_reserved_word(
    pg: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model named Order has the table "order"; Invoice_Lines keeps its case."""
    tables = ["order", "Invoice_Lines", "p2_plain"]
    monkeypatch.setattr(rls, "_user_tenant_tables", lambda: tables)
    monkeypatch.setattr(rls, "_SYSTEM_TENANT_TABLES", ())
    async with pg.begin() as conn:
        for name in tables:
            await conn.execute(text(f'DROP TABLE IF EXISTS "{name}"'))
            await conn.execute(text(f'CREATE TABLE "{name}" (id int, tenant_id varchar)'))
    try:
        async with pg.begin() as conn:
            assert await rls.unprotected_tables(conn, tables) == sorted(tables)
            sql = "\n".join(
                line for line in rls.generate_rls_sql().splitlines() if not line.startswith("--")
            )
            for statement in filter(None, (part.strip() for part in sql.split(";"))):
                await conn.execute(text(statement))
            assert await rls.unprotected_tables(conn, [*tables, "no_such_table"]) == []
            # a policy alone protects nothing: the table has to enforce it, on its owner too
            await conn.execute(text('ALTER TABLE "order" NO FORCE ROW LEVEL SECURITY'))
            await conn.execute(text("ALTER TABLE p2_plain DISABLE ROW LEVEL SECURITY"))
            assert await rls.unprotected_tables(conn, tables) == ["order", "p2_plain"]
    finally:
        async with pg.begin() as conn:
            for name in tables:
                await conn.execute(text(f'DROP TABLE IF EXISTS "{name}"'))
