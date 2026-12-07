"""The pre-flight check, which locks the deployment mode, talks to the database the engine talks to."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.runtime.conftest import PG_URL, pg_engine  # noqa: F401 - shared fixture
from tuvl.core import bootstrap
from tuvl.core.datasources import loader, postgres

pytestmark = pytest.mark.asyncio


@pytest.fixture
def datasource(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    saved = dict(loader.DATASOURCE_REGISTRY)
    primary, explicit = loader.PRIMARY_DS, loader._EXPLICIT_PRIMARY_DS
    monkeypatch.setattr(bootstrap, "LOCKED_DEPLOYMENT_MODE", "single_tenant")

    def declare(connection: dict[str, Any], **pooling: Any) -> dict[str, Any]:
        loader.DATASOURCE_REGISTRY.clear()
        loader._reset_primary_state()
        spec: dict[str, Any] = {"type": "postgres", "connection": connection}
        if pooling:
            spec["pooling"] = pooling
        loader._register_datasource_from_dict(
            {"kind": "DataSource", "metadata": {"name": "main", "primary": True}, "spec": spec}
        )
        loader._finalize_primary_ds()
        return loader.DATASOURCE_REGISTRY["main"]["spec"]

    yield declare
    loader.DATASOURCE_REGISTRY.clear()
    loader.DATASOURCE_REGISTRY.update(saved)
    loader.PRIMARY_DS, loader._EXPLICIT_PRIMARY_DS = primary, explicit


PARTS = {"host": "db", "port": 5432, "username": "app", "password": "p@ss/word", "database": "tuvl"}


@pytest.mark.parametrize(
    ("connection", "pooling"),
    [
        (PARTS, {}),
        ({"url": "postgresql://app:secret@db.internal:6432/tuvl"}, {}),
        ({**PARTS, "host": "/run/postgresql"}, {}),
        (PARTS, {"ssl": "require", "server_settings": {"application_name": "tuvl"}}),
    ],
)
async def test_the_preflight_connects_as_the_engine_does(
    datasource: Any, monkeypatch: pytest.MonkeyPatch, connection: dict[str, Any], pooling: Any
) -> None:
    spec = datasource(connection, **pooling)
    seen: dict[str, Any] = {}

    class StopError(Exception):
        pass

    def capture(dsn: str, **kwargs: Any) -> Any:
        seen.update(dsn=dsn, **kwargs)
        raise StopError

    monkeypatch.setattr(bootstrap, "create_async_engine", capture)
    with pytest.raises(StopError):
        await bootstrap.run_pre_flight()
    assert seen["dsn"] == postgres._get_dsn(spec["connection"], "asyncpg")
    assert seen["connect_args"] == postgres.connect_arguments(spec) == pooling


async def test_a_datasource_declared_with_a_url_starts(
    datasource: Any,
    pg_engine: AsyncEngine,  # noqa: F811
) -> None:
    url = sa.make_url(PG_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    datasource({"url": url})
    async with pg_engine.begin() as conn:
        await conn.execute(sa.text(f"DROP TABLE IF EXISTS {bootstrap._REGISTRY_TABLE}"))
    try:
        await bootstrap.run_pre_flight()
        assert bootstrap.LOCKED_DEPLOYMENT_MODE == "single_tenant"
        async with pg_engine.connect() as conn:
            row = (
                await conn.execute(sa.text(f"SELECT value FROM {bootstrap._REGISTRY_TABLE}"))
            ).one()
        assert row[0] == "single_tenant"
    finally:
        async with pg_engine.begin() as conn:
            await conn.execute(sa.text(f"DROP TABLE IF EXISTS {bootstrap._REGISTRY_TABLE}"))


async def test_replicas_starting_together_on_a_new_database_all_start(
    datasource: Any,
    pg_engine: AsyncEngine,  # noqa: F811
) -> None:
    """Each saw no registry table and each tried to create it; the table is now made under the schema lock."""
    import asyncio

    url = sa.make_url(PG_URL).set(drivername="postgresql").render_as_string(hide_password=False)
    datasource({"url": url})
    async with pg_engine.begin() as conn:
        await conn.execute(sa.text(f"DROP TABLE IF EXISTS {bootstrap._REGISTRY_TABLE}"))
    try:
        await asyncio.gather(*(bootstrap.run_pre_flight() for _ in range(6)))
        async with pg_engine.connect() as conn:
            rows = (
                await conn.execute(sa.text(f"SELECT value FROM {bootstrap._REGISTRY_TABLE}"))
            ).all()
        assert [tuple(r) for r in rows] == [("single_tenant",)]
    finally:
        async with pg_engine.begin() as conn:
            await conn.execute(sa.text(f"DROP TABLE IF EXISTS {bootstrap._REGISTRY_TABLE}"))
