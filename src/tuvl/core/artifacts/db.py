"""DB-source artifact loading — merge ``tuvl_system_artifacts`` rows into the
in-memory registry at boot (after ``init_db``), below files and packs in precedence."""

from __future__ import annotations

import json
from typing import Any

import structlog

from tuvl.core.artifacts.kinds import PROSE_TYPES
from tuvl.core.artifacts.registry import register_artifact

logger = structlog.get_logger(__name__)


def _decode_content(type_: str, content: str) -> Any:
    """The stored text as the artifact's content; ``None`` for a structured artifact whose text is not a
    JSON object (an empty spec would stand in for it: a guardrail with no checks)."""
    if type_ in PROSE_TYPES:
        return content
    try:
        decoded = json.loads(content)
    except json.JSONDecodeError:
        return None
    return decoded if isinstance(decoded, dict) else None


def _register(row: Any, tenant: str | None = None) -> None:
    content = _decode_content(row.type, row.content)
    if content is None:
        logger.error("artifacts.db.unreadable", name=row.name, version=row.version, type=row.type)
        return
    register_artifact(
        name=row.name,
        type_=row.type,
        version=row.version,
        content=content,
        source="db",
        description=row.description or "",
        enabled=row.enabled,
        tenant=tenant,
    )


async def merge_db_artifacts() -> None:
    """Load enabled DB-source artifact rows into the registry.

    File and pack names shadow DB rows (precedence file → external → db, warned
    by ``register_artifact``). Skipped entirely when no Postgres datasource is registered.

    In multi-tenant mode nothing is loaded here: an upload belongs to its tenant, and a start has none.
    Each tenant's rows are loaded when that tenant first needs them (:func:`ensure_tenant_artifacts`).
    """
    from tuvl.core.artifacts.models import SystemArtifact
    from tuvl.core.artifacts.registry import upload_tenant
    from tuvl.core.datasources.postgres import _PRIMARY_DS, _engines_rw, _sessions_rw

    if not _engines_rw or _PRIMARY_DS not in _engines_rw:
        return
    if upload_tenant() is not None:
        logger.info("artifacts.db_merge.per_tenant")
        return

    from sqlalchemy import select
    from sqlmodel import col

    # the table exists by now (``init_db``): a failure here is a failure, not a first start
    async with _sessions_rw[_PRIMARY_DS]() as session:
        result = await session.execute(
            select(SystemArtifact).where(col(SystemArtifact.enabled).is_(True))
        )
        rows = list(result.scalars().all())

    for row in rows:
        _register(row)
    if rows:
        logger.info("artifacts.db_merged", count=len(rows))


#: Tenants whose uploads this process has loaded.
_LOADED: set[str] = set()


def forget_tenants() -> None:
    """A reload starts over: the tenants' uploads are read again when next needed."""
    from tuvl.core.artifacts.registry import TENANT_REGISTRY

    _LOADED.clear()
    TENANT_REGISTRY.clear()


async def ensure_tenant_artifacts() -> None:
    """Multi-tenant mode: the bound tenant's uploaded artifacts are in the registry, read once per
    process. The rows are asked for by tenant and under that tenant's row-level-security scope, so the
    answer does not rest on the policy alone."""
    from tuvl.core.artifacts.registry import upload_tenant
    from tuvl.core.datasources.postgres import _PRIMARY_DS, _TENANT_ID_RE, _sessions_rw

    tenant = upload_tenant()
    if not tenant or tenant in _LOADED or _PRIMARY_DS not in _sessions_rw:
        return
    if not _TENANT_ID_RE.fullmatch(tenant):
        raise ValueError(f"unsafe tenant id {tenant!r}")

    import sqlalchemy as sa

    from tuvl.core.artifacts.models import SystemArtifact

    table: Any = SystemArtifact.__table__  # type: ignore[attr-defined]
    async with _sessions_rw[_PRIMARY_DS]() as session:
        if session.get_bind().dialect.name == "postgresql":
            await session.execute(sa.text(f"SET LOCAL app.current_tenant_id = '{tenant}'"))
        result = await session.execute(
            sa.select(table).where(table.c.enabled.is_(True), table.c.tenant_id == tenant)
        )
        rows = result.all()
    for row in rows:
        _register(row, tenant)
    _LOADED.add(tenant)
    if rows:
        logger.info("artifacts.tenant_loaded", tenant=tenant, count=len(rows))
