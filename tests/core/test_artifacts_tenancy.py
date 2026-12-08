"""Multi-tenant mode: an uploaded artifact belongs to the tenant that uploaded it.

The registry tests run here. What needs the artifacts table with its tenant column, the generated
policy and a role that does not bypass it runs in a fresh interpreter against a throwaway database (the
mode decides the table's columns when its model is imported), and reports what it saw as JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import uuid
from typing import Any

import pytest
from sqlalchemy.engine import make_url

from tuvl.core.artifacts import registry
from tuvl.tenancy import tenant_scope


@pytest.fixture
def multi_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tuvl.core.bootstrap.LOCKED_DEPLOYMENT_MODE", "multi_tenant")
    monkeypatch.setattr(registry, "ARTIFACT_REGISTRY", {})
    monkeypatch.setattr(registry, "TENANT_REGISTRY", {})


def _upload(name: str, content: Any, type_: str = "prompt", version: int = 1) -> None:
    registry.register_artifact(
        name=name, type_=type_, version=version, source="db", content=content
    )


def test_one_tenants_upload_is_not_another_tenants_artifact(multi_tenant: None) -> None:
    with tenant_scope("a"):
        _upload("triage", "tenant A's prompt")
        _upload("triage", "tenant A's second", version=2)
    with tenant_scope("b"):
        _upload("triage", "tenant B's prompt")
        assert (
            registry.resolve_prose("artifact://triage", site="prompt", where="t")
            == "tenant B's prompt"
        )
        assert sorted(registry.visible()) == ["triage"]
        assert registry.lookup("triage").latest == 1  # type: ignore[union-attr]
    with tenant_scope("a"):
        assert (
            registry.resolve_prose("artifact://triage", site="prompt", where="t")
            == "tenant A's second"
        )
    with (
        tenant_scope("c"),
        pytest.raises(registry.ArtifactResolutionError, match="unknown artifact"),
    ):
        registry.resolve_prose("artifact://triage", site="prompt", where="t")
    assert registry.lookup("triage") is None and registry.visible() == {}  # no tenant bound
    assert registry.ARTIFACT_REGISTRY == {}


def test_what_the_project_ships_is_everyones_and_an_upload_does_not_replace_it(
    multi_tenant: None,
) -> None:
    registry.register_artifact(
        name="house-style", type_="prompt", version=1, source="file", content="from the project"
    )
    for tenant in ("a", "b"):
        with tenant_scope(tenant):
            _upload("house-style", f"{tenant}'s own")
            assert registry.resolve_prose("artifact://house-style", site="prompt", where="t") == (
                "from the project"
            )
    assert registry.TENANT_REGISTRY == {}


def test_single_tenant_mode_keeps_one_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tuvl.core.bootstrap.LOCKED_DEPLOYMENT_MODE", "single_tenant")
    monkeypatch.setattr(registry, "ARTIFACT_REGISTRY", {})
    monkeypatch.setattr(registry, "TENANT_REGISTRY", {})
    _upload("triage", "the only one")
    assert registry.ARTIFACT_REGISTRY["triage"].source == "db" and registry.TENANT_REGISTRY == {}
    assert registry.resolve_prose("artifact://triage", site="prompt", where="t") == "the only one"


async def test_a_worker_loads_the_tenants_uploads_before_its_run(
    multi_tenant: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.ext.asyncio import create_async_engine

    from tuvl.core.artifacts import db
    from tuvl.runtime import queue

    seen: list[str] = []

    async def loaded() -> None:
        seen.append(f"uploads of {registry.upload_tenant()}")

    async def execute(run_id: uuid.UUID, lease: Any) -> None:
        seen.append(f"run under {registry.upload_tenant()}")

    async def tenant_of(session: Any, run_id: uuid.UUID) -> str:
        return "acme"

    monkeypatch.setattr(db, "ensure_tenant_artifacts", loaded)
    monkeypatch.setattr(queue, "run_tenant", tenant_of)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        worker = queue.Worker(engine, execute, owner="w1")
        await worker._run_as_tenant(uuid.uuid4(), None)  # type: ignore[arg-type]
    finally:
        await engine.dispose()
    assert seen == ["uploads of acme", "run under acme"]


# ── against Postgres, with the policy applied and a role that does not bypass it ─────────────

SCENARIO = textwrap.dedent(
    """
    import asyncio, json, sys

    import tuvl.core.bootstrap as bootstrap
    bootstrap.LOCKED_DEPLOYMENT_MODE = "multi_tenant"
    bootstrap._inject_tenant_columns_into_system_tables()

    import sqlalchemy as sa
    from fastapi import HTTPException
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlmodel.ext.asyncio.session import AsyncSession

    from tuvl.core.api.artifacts_router import ArtifactUpload, list_artifacts, upload_artifact
    from tuvl.core.artifacts import db, registry
    from tuvl.core.artifacts.models import SystemArtifact
    from tuvl.core.auth.schemas import TokenUser
    from tuvl.core.datasources import postgres, rls
    from tuvl.tenancy import tenant_scope

    out = {}
    TABLE = "tuvl_system_artifacts"
    WRITER = TokenUser(user_id="w", groups=[], scopes=["artifacts:write", "artifacts:read"])

    def constraints(conn):
        return sorted(c["name"] for c in sa.inspect(conn).get_unique_constraints(TABLE))

    async def upload(tenant, name, content):
        with tenant_scope(tenant):
            sessions = postgres.get_primary_rw_session()
            session = await sessions.__anext__()
            try:
                made = await upload_artifact(
                    ArtifactUpload(name=name, type="prompt", content=content), session=session, user=WRITER
                )
            finally:
                await sessions.aclose()
            return made["version"]

    async def sees(tenant):
        with tenant_scope(tenant):
            await db.ensure_tenant_artifacts()
            listed = await list_artifacts(WRITER)
            try:
                text = registry.resolve_prose("artifact://triage", site="prompt", where="t")
            except registry.ArtifactResolutionError:
                text = None
            return {"listed": [a["name"] for a in listed["artifacts"]], "triage": text}

    async def main():
        admin = create_async_engine(sys.argv[1])
        table = SystemArtifact.__table__
        async with admin.begin() as conn:
            await conn.run_sync(table.create)
            out["new database"] = await conn.run_sync(constraints)
            # as a database made before this: one constraint for every tenant
            await conn.execute(sa.text(f"ALTER TABLE {TABLE} DROP CONSTRAINT {bootstrap.ARTIFACT_TENANT_CONSTRAINT}"))
            await conn.execute(sa.text(f"ALTER TABLE {TABLE} ADD CONSTRAINT uq_tuvl_artifact_version UNIQUE (name, version)"))
        postgres._PRIMARY_DS = "main"
        postgres._engines_rw["main"] = admin
        await postgres.ensure_tenant_columns()
        await postgres.ensure_tenant_columns()  # and again: nothing left to do
        async with admin.begin() as conn:
            out["older database after a start"] = await conn.run_sync(constraints)
            policy = "\\n".join(l for l in rls.generate_rls_sql().splitlines() if not l.startswith("--"))
            for statement in filter(None, (s.strip() for s in policy.split(";"))):
                if TABLE in statement:
                    await conn.execute(sa.text(statement))
            await conn.execute(sa.text("CREATE ROLE p2_artifacts LOGIN PASSWORD 'p2' NOSUPERUSER NOBYPASSRLS"))
            await conn.execute(sa.text(f"GRANT SELECT, INSERT ON {TABLE} TO p2_artifacts"))
        app = create_async_engine(sa.make_url(sys.argv[1]).set(username="p2_artifacts", password="p2"))
        postgres._sessions_rw["main"] = async_sessionmaker(app, class_=AsyncSession, expire_on_commit=False)

        out["versions"] = [
            await upload("a", "triage", "A's prompt"),
            await upload("b", "triage", "B's prompt"),   # the same name and version, another tenant
            await upload("a", "triage", "A's second"),
            await upload("a", "only-a", "private to A"),
        ]
        out["this process"] = {t: await sees(t) for t in ("a", "b", "c")}

        db.forget_tenants()                 # a restart
        await db.merge_db_artifacts()       # no tenant at start: nothing to load, and no error
        out["at start"] = sorted(registry.visible()) + sorted(registry.TENANT_REGISTRY)
        out["after a restart"] = {t: await sees(t) for t in ("a", "b", "c")}

        await app.dispose()
        async with admin.begin() as conn:
            await conn.execute(sa.text(f"DROP TABLE {TABLE}"))
            await conn.execute(sa.text("DROP ROLE p2_artifacts"))
        await admin.dispose()

    asyncio.run(main())
    print("RESULT " + json.dumps(out))
    """
)


async def test_uploads_are_kept_stored_and_loaded_per_tenant() -> None:
    asyncpg = pytest.importorskip("asyncpg")
    base = os.environ.get("TUVL_TEST_PG_URL")
    if not base:
        pytest.skip("TUVL_TEST_PG_URL is not set")
    url = make_url(base)
    scratch = f"tuvl_art_{uuid.uuid4().hex[:10]}"
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    try:
        conn = await asyncpg.connect(admin)
    except Exception as exc:  # unreachable Postgres, like the pg_engine fixture
        pytest.skip(f"Postgres not available ({type(exc).__name__})")
    await conn.execute("DROP ROLE IF EXISTS p2_artifacts")
    await conn.execute(f'CREATE DATABASE "{scratch}"')
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                SCENARIO,
                url.set(database=scratch).render_as_string(hide_password=False),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        await conn.execute(f'DROP DATABASE IF EXISTS "{scratch}" WITH (FORCE)')
        await conn.execute("DROP ROLE IF EXISTS p2_artifacts")
        await conn.close()
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-3000:]
    got = json.loads(
        next(x for x in proc.stdout.splitlines() if x.startswith("RESULT ")).removeprefix("RESULT ")
    )

    per_tenant = ["uq_tuvl_artifact_tenant_version"]
    assert got["new database"] == per_tenant and got["older database after a start"] == per_tenant
    assert got["versions"] == [1, 1, 2, 1]
    expected = {
        "a": {"listed": ["only-a", "triage"], "triage": "A's second"},
        "b": {"listed": ["triage"], "triage": "B's prompt"},
        "c": {"listed": [], "triage": None},
    }
    assert got["this process"] == expected
    assert got["at start"] == []
    assert (
        got["after a restart"] == expected
    )  # they used to be gone: read with no tenant, under the policy
