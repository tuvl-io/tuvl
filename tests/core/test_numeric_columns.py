"""A ``bigint`` field is a BIGINT column and a ``numeric`` field an exact NUMERIC one (they were INTEGER and
FLOAT); the API and a workflow still see a JSON number, and a table made before 2.2 is reported, not altered."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl.core.api import crud_router
from tuvl.core.auth.access import dev_claims, verify_token
from tuvl.core.datasources import postgres
from tuvl.core.models.loader import (
    MODEL_DATASOURCE_MAP,
    MODEL_REGISTRY,
    MODEL_RELATIONS,
    MODEL_VERSION_REGISTRY,
    SCHEMA_REGISTRY,
    _register_model_from_dict,
    create_sqlmodel_class,
)

_REGISTRIES = (MODEL_REGISTRY, MODEL_VERSION_REGISTRY, SCHEMA_REGISTRY, MODEL_RELATIONS)
_BIG = 9_007_199_254_740_993  # past INTEGER, and past what a double holds exactly
_SPEC = {
    "kind": "ModelDefinition",
    "metadata": {"name": "Ledger"},
    "spec": {
        "tablename": "test_numeric_ledger",
        "fields": [
            {"name": "id", "type": "uuid", "primary_key": True},
            {"name": "units", "type": "bigint"},
            {"name": "amount", "type": "numeric", "required": True},
            {"name": "fee", "type": "numeric", "default": 0.1},
            {"name": "rate", "type": "float"},
        ],
        "api": {"crud": ["list", "read", "create"]},
    },
}


def test_bigint_and_numeric_columns() -> None:
    cls = create_sqlmodel_class({**_SPEC, "metadata": {"name": "LedgerCols"}})
    cols = cls.__table__.columns  # type: ignore[attr-defined]
    assert isinstance(cols["units"].type, sa.BigInteger)
    assert isinstance(cols["amount"].type.impl, sa.Numeric)
    assert not isinstance(cols["amount"].type.impl, sa.Float)
    assert isinstance(cols["rate"].type, sa.Float)
    assert cls(amount=1).fee == Decimal("0.1")


@pytest.fixture
async def client(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncClient]:
    saved = [dict(r) for r in _REGISTRIES]
    saved_ds = dict(MODEL_DATASOURCE_MAP)
    _register_model_from_dict(_SPEC)
    table = MODEL_REGISTRY["Ledger"].__table__  # type: ignore[attr-defined]
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: table.drop(c, checkfirst=True))
        await conn.run_sync(table.create)

    async def session() -> AsyncIterator[AsyncSession]:
        s = AsyncSession(pg_engine, expire_on_commit=False)
        try:
            yield s
        finally:
            await s.close()

    monkeypatch.setattr(crud_router, "model_session", lambda _name: session)
    app = FastAPI()
    app.include_router(crud_router._make_crud_router("Ledger"))
    app.dependency_overrides[verify_token] = dev_claims
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        c.app = app  # type: ignore[attr-defined]
        yield c
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: table.drop(c, checkfirst=True))
    for registry, before in zip(_REGISTRIES, saved, strict=True):
        registry.clear()
        registry.update(before)
    MODEL_DATASOURCE_MAP.clear()
    MODEL_DATASOURCE_MAP.update(saved_ds)


@pytest.mark.asyncio
async def test_values_are_stored_exactly_and_answered_as_numbers(
    client: AsyncClient,
    pg_engine: AsyncEngine,  # noqa: F811
) -> None:
    made = await client.post("/models/ledger/", json={"units": _BIG, "amount": 0.1, "rate": 0.5})
    assert made.status_code in (200, 201), made.text
    assert made.json()["units"] == _BIG
    assert made.json()["amount"] == 0.1
    async with pg_engine.connect() as conn:
        row = (
            await conn.execute(sa.text("SELECT units, amount, fee FROM test_numeric_ledger"))
        ).one()
    assert row == (_BIG, Decimal("0.1"), Decimal("0.1"))
    got = (await client.get(f"/models/ledger/{made.json()['id']}")).json()
    assert got["amount"] == 0.1 and got["fee"] == 0.1 and got["units"] == _BIG

    schema = client.app.openapi()["components"]["schemas"]  # type: ignore[attr-defined]
    amounts = [
        s["properties"]["amount"] for s in schema.values() if "amount" in s.get("properties", {})
    ]
    assert amounts and all(a.get("type") == "number" for a in amounts)


@pytest.mark.asyncio
async def test_an_older_column_type_is_logged(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cls = create_sqlmodel_class({**_SPEC, "metadata": {"name": "LedgerOld"}})
    async with pg_engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE IF EXISTS test_numeric_ledger"))
        await conn.execute(
            sa.text(
                "CREATE TABLE test_numeric_ledger "
                "(id uuid PRIMARY KEY, units integer, amount double precision, fee numeric, "
                "rate double precision)"
            )
        )
    warned: list[dict] = []
    monkeypatch.setattr(
        postgres.logger, "warning", lambda event, **kw: warned.append({"event": event, **kw})
    )
    try:
        await postgres.warn_column_type_drift(pg_engine, [cls.__table__])  # type: ignore[attr-defined]
    finally:
        async with pg_engine.begin() as conn:
            await conn.execute(sa.text("DROP TABLE IF EXISTS test_numeric_ledger"))
    assert {(w["column"], w["found"], w["expected"]) for w in warned} == {
        ("units", "integer", "bigint"),
        ("amount", "double precision", "numeric"),
    }
    assert 'ALTER TABLE "test_numeric_ledger" ALTER COLUMN "units" TYPE BIGINT' in {
        w["hint"] for w in warned
    }


@pytest.mark.asyncio
async def test_a_column_made_before_2_2_is_read_without_rounding(
    client: AsyncClient,
    pg_engine: AsyncEngine,  # noqa: F811
) -> None:
    async with pg_engine.begin() as conn:
        await conn.execute(sa.text("DROP TABLE test_numeric_ledger"))
        await conn.execute(
            sa.text(
                "CREATE TABLE test_numeric_ledger (id uuid PRIMARY KEY, units integer, "
                "amount double precision NOT NULL, fee double precision, rate double precision)"
            )
        )
        await conn.execute(
            sa.text(
                "INSERT INTO test_numeric_ledger VALUES "
                "(gen_random_uuid(), 7, 0.000012345678901234, 0.00000000001, 1.5)"
            )
        )
    [row] = (await client.get("/models/ledger/")).json()
    assert row["amount"] == 0.000012345678901234
    assert row["fee"] == 0.00000000001
    made = await client.post("/models/ledger/", json={"units": 5, "amount": 0.3})
    assert made.status_code in (200, 201), made.text
    assert made.json()["amount"] == 0.3
