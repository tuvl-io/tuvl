import asyncio
import contextlib
import os
import re
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import Any

import sqlalchemy as sa
from fastapi import Request
from sqlalchemy import event, text
from sqlalchemy.exc import IllegalStateChangeError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.context import current_tenant_id
from tuvl.core.datasources.loader import DATASOURCE_REGISTRY
from tuvl.core.logger import logger
from tuvl.core.models.tables import table_of

# Strict allowlist for tenant identifiers used inside ``SET LOCAL ...``.
# Postgres does not support bind parameters in SET statements, so the value
# must be interpolated.  Enforcing a narrow character class makes injection
# structurally impossible — a rogue tenant id is rejected before it ever
# reaches the database driver.
_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,128}$")


# Pool defaults applied to every engine — keeps long-idle connections from
# being silently severed by cloud Postgres idle-timeout policies.
def _pool_seconds(name: str, default: str) -> int:
    from tuvl.core import env as runtime_env

    return int(runtime_env.get(name) or default)


class PostgresStartupError(Exception):
    """Raised when PostgreSQL is unreachable at startup."""


class DatasourceNotInitialisedError(RuntimeError):
    """A session was asked for on a datasource whose engine has not been built."""


# ---------------------------------------------------------------------------
# Per-datasource engine / session-factory registries
# ---------------------------------------------------------------------------

_engines_rw: dict[str, AsyncEngine] = {}
_engines_ro: dict[str, AsyncEngine] = {}
_sessions_rw: dict[str, async_sessionmaker] = {}
_sessions_ro: dict[str, async_sessionmaker] = {}

# Primary datasource name (used by the FastAPI get_session dependency for
# backward-compatible single-DB requests).
# Resolved dynamically in _build_engines() from loader.PRIMARY_DS so it
# honours the ``metadata.primary: true`` flag or the first-postgres fallback.
_PRIMARY_DS: str = ""

# Set to True by init_db() once the pgvector extension + SystemVectorStore table
# are confirmed ready.  Checked by DataIngest / DataSearch nodes at call time.
_VECTOR_STORE_READY: bool = False

# The datasource that actually hosts the vector store.  Determined at init_db()
# time from settings.vector_datasource (falls back to _PRIMARY_DS).
_VECTOR_DS: str = ""


def _get_dsn(conn: dict, driver: str, *, host: str | None = None) -> str:
    """The SQLAlchemy URL of a ``connection`` block: a standard ``url``, or its parts.

    A ``host`` that is a directory path is a Unix socket directory (``?host=/run/postgresql``).
    """
    from sqlalchemy.engine import URL, make_url

    if conn.get("url"):
        url = make_url(str(conn["url"]))
        url = url.set(drivername=f"postgresql+{driver}")
        if host is not None:
            url = url.set(host=host)
        return url.render_as_string(hide_password=False)
    host = host if host is not None else str(conn.get("host", "localhost"))
    port = int(conn.get("port") or 5432)
    username = None if conn.get("username") is None else str(conn["username"])
    password = None if conn.get("password") is None else str(conn["password"])
    database = None if conn.get("database") is None else str(conn["database"])
    socket = host.startswith("/")
    url = URL.create(
        f"postgresql+{driver}",
        username=username,
        password=password,
        database=database,
        host=None if socket else host,
        port=None if socket else port,
        query={"host": host, "port": str(port)} if socket else {},
    )
    return url.render_as_string(hide_password=False)


def connect_arguments(spec: dict) -> dict[str, Any]:
    """The driver's connect arguments of a datasource ``spec``: its ``pooling.connect_args``, with the
    common asyncpg ones also read from ``pooling`` itself."""
    pool = spec.get("pooling", {})
    connect_args = dict(pool.get("connect_args", {}))
    if spec.get("driver", "asyncpg") == "asyncpg":
        if "command_timeout" in pool and "command_timeout" not in connect_args:
            connect_args["command_timeout"] = float(pool["command_timeout"])
        if "server_settings" in pool and "server_settings" not in connect_args:
            connect_args["server_settings"] = pool["server_settings"]
        # 0 for PgBouncer in transaction mode: prepared statements do not survive it.
        if "statement_cache_size" in pool and "statement_cache_size" not in connect_args:
            connect_args["statement_cache_size"] = int(pool["statement_cache_size"])
        if "ssl" in pool and "ssl" not in connect_args:
            connect_args["ssl"] = pool["ssl"]
    return connect_args


def _where(conn: dict) -> str:
    """Host and database of a connection block, for logs: never the password."""
    if conn.get("url"):
        from sqlalchemy.engine import make_url

        url = make_url(str(conn["url"]))
        return f"{url.host or url.query.get('host', '')}/{url.database or ''}"
    return f"{conn.get('host', '')}:{conn.get('port', '')}/{conn.get('database', '')}"


# ── Transaction-scoped tenant isolation (Phase 0) ────────────────────────────


class MissingTenantContextError(RuntimeError):
    """Raised when a database session is opened in multi-tenant mode without
    the host having set ``current_tenant_id``.

    Failing closed at the session boundary prevents queries from accidentally
    running with no tenant predicate — which, on a misconfigured RLS policy,
    could expose cross-tenant rows.  The host application is expected to
    populate the tenant ContextVar (via :func:`tuvl.tenancy.set_tenant_context`
    or :func:`tuvl.tenancy.tenant_scope`) before any TUVL handler executes.
    """


def _bind_tenant_isolation(session: AsyncSession) -> None:
    """Install a per-transaction ``SET LOCAL app.current_tenant_id`` hook.

    SQLAlchemy 2.0 auto-begins a new transaction on the first statement after
    each ``commit()`` / ``rollback()``.  This helper hooks the
    ``after_begin`` session event so the tenant id is rebound to **every**
    transaction the session enters during its lifetime — not only the first.

    In single-tenant mode this function is a deliberate no-op so that
    deployments without tenancy incur zero overhead and never raise the
    safety-net error.
    """
    # Local import: ``bootstrap`` is the single source of truth for the locked
    # deployment mode and must not be evaluated at module import time
    # (postgres.py is imported during bootstrap itself).
    import tuvl.core.bootstrap as _bootstrap

    if _bootstrap.LOCKED_DEPLOYMENT_MODE != "multi_tenant":
        return

    from tuvl.core.config import settings

    require_tenant = getattr(settings, "tuvl_require_tenant_context", True)

    def _after_begin(_session, _transaction, connection) -> None:  # noqa: ANN001
        tid = current_tenant_id.get("")
        if not tid or not _TENANT_ID_RE.fullmatch(tid):
            if require_tenant:
                raise MissingTenantContextError(
                    "Multi-tenant mode is active but `current_tenant_id` is "
                    "missing or malformed for this transaction. The host "
                    "application must call `tuvl.tenancy.set_tenant_context()` "
                    "before opening a TUVL database session."
                )
            return
        # Validated via the strict regex above — interpolation is safe.
        connection.exec_driver_sql(f"SET LOCAL app.current_tenant_id = '{tid}'")

    event.listen(session.sync_session, "after_begin", _after_begin)


def primary_ds_name() -> str:
    """Return the resolved primary datasource name (honours metadata.primary)."""
    return _PRIMARY_DS or "main_postgres"


def _build_engines() -> None:
    """Build RW + RO engine pairs for every postgres datasource in the registry."""
    global _PRIMARY_DS

    from tuvl.core.datasources.loader import PRIMARY_DS

    _PRIMARY_DS = PRIMARY_DS

    if not DATASOURCE_REGISTRY:
        logger.info("postgres.setup.skipped", reason="no datasources registered")
        return

    pid = os.getpid()
    built: list[str] = []

    for ds_name, ds_config in DATASOURCE_REGISTRY.items():
        spec = ds_config.get("spec", {})
        ds_type = spec.get("type", "postgres")
        if ds_type not in ("postgres", "postgresql"):
            logger.debug("Skipping non-postgres datasource", datasource=ds_name, type=ds_type)
            continue

        conn = spec["connection"]
        pool = spec.get("pooling", {})
        driver = spec.get("driver", "asyncpg")

        pool_size = int(pool.get("min_size", 5))
        max_overflow = max(0, int(pool.get("max_size", 20)) - pool_size)
        connect_args = connect_arguments(spec)

        logger.info(
            "postgres.engine.building",
            pid=pid,
            datasource=ds_name,
            where=_where(conn),
        )

        rw_dsn = _get_dsn(conn, driver)
        ro_dsn = _get_dsn(conn, driver, host=conn.get("ro_host"))

        # Allow skipping the QueuePool completely (e.g. for PgBouncer / serverless)
        poolclass_name = pool.get("poolclass", "QueuePool")
        if poolclass_name == "NullPool":
            from sqlalchemy.pool import NullPool

            pool_kwargs: dict[str, Any] = {"poolclass": NullPool}
            pool_desc = "NullPool (external pooling)"
        else:
            pool_kwargs = {
                "pool_size": pool_size,
                "max_overflow": max_overflow,
                "pool_recycle": _pool_seconds("TUVL_DB_POOL_RECYCLE", "1800"),
                "pool_timeout": _pool_seconds("TUVL_DB_POOL_TIMEOUT", "30"),
            }
            pool_desc = f"{pool_size}…{pool_size + max_overflow}"

        _engines_rw[ds_name] = create_async_engine(
            rw_dsn,
            echo=False,
            hide_parameters=True,  # an error must not carry the row's values
            pool_pre_ping=True,
            connect_args=connect_args,
            **pool_kwargs,
        )
        _sessions_rw[ds_name] = async_sessionmaker(
            _engines_rw[ds_name], class_=AsyncSession, expire_on_commit=False
        )
        if conn.get("ro_host") and conn["ro_host"] != conn.get("host"):
            _engines_ro[ds_name] = create_async_engine(
                ro_dsn,
                echo=False,
                hide_parameters=True,
                pool_pre_ping=True,
                connect_args=connect_args,
                **pool_kwargs,
            )
            _sessions_ro[ds_name] = async_sessionmaker(
                _engines_ro[ds_name], class_=AsyncSession, expire_on_commit=False
            )
        else:  # no read replica: reads use the same pool, not a second one to the same server
            _engines_ro[ds_name] = _engines_rw[ds_name]
            _sessions_ro[ds_name] = _sessions_rw[ds_name]

        logger.info(
            "postgres.engine.ready",
            pid=pid,
            datasource=ds_name,
            pool=pool_desc,
        )
        built.append(ds_name)

        # Isolation is applied per-transaction via the ``after_begin`` session
        # event (see ``_bind_tenant_isolation``).
        import tuvl.core.bootstrap as _bootstrap

        if _bootstrap.LOCKED_DEPLOYMENT_MODE == "multi_tenant":
            logger.info(
                "postgres.multi_tenant.active",
                pid=pid,
                datasource=ds_name,
                detail="sessions will issue SET LOCAL app.current_tenant_id per request",
            )

    if not built:
        logger.info("postgres.setup.skipped", reason="no postgres-type datasources found")


def get_session_factory(ds_name: str, is_write: bool) -> async_sessionmaker:
    """
    Return the session factory for *ds_name*.

    Parameters
    ----------
    ds_name:
        Name matching a key in ``DATASOURCE_REGISTRY``.
    is_write:
        ``True``  → use the read-write engine (primary).
        ``False`` → use the read-only engine (replica, falls back to primary
                    when ``ro_host`` is not configured).

    Raises
    ------
    RuntimeError
        When *ds_name* has not been initialised (engine not built).
    """
    pool = _sessions_rw if is_write else _sessions_ro
    if ds_name not in pool:
        registered = list(_sessions_rw.keys()) or ["(none)"]
        raise DatasourceNotInitialisedError(
            f"Datasource '{ds_name}' is not initialised. "
            f"Registered datasources: {registered}. "
            f"Check that a datasource YAML with metadata.name='{ds_name}' exists."
        )
    return pool[ds_name]


async def _close_session_safely(session: AsyncSession) -> None:
    """Close an async session, surviving mid-state-transition cancellations.

    SQLAlchemy 2.0+ raises ``IllegalStateChangeError`` if ``close()`` is
    invoked while the session is mid ``PROVISIONING_CONNECTION`` (very common
    when a FastAPI request is cancelled by uvicorn's hot-reload, by a
    client disconnect mid-stream, or by a browser tab close in the middle
    of a SQL round-trip).  We catch that, attempt a rollback to release
    the connection back to the pool, and swallow further errors so the
    cleanup doesn't shadow whatever cancellation triggered it.

    Any leaked connections still get reclaimed by SQLAlchemy's
    ``AsyncAdaptedQueuePool`` on the next GC pass — but explicit best-effort
    cleanup keeps the noisy "trying to clean up non-checked-in connection"
    warnings out of the logs in the common case.
    """
    try:
        await session.close()
    except IllegalStateChangeError:
        with contextlib.suppress(Exception):
            await session.rollback()
    except Exception:
        # Best-effort: anything else (network error during close, etc.)
        # is suppressed so this finalizer can't mask the original error.
        pass


class SessionRouter:
    """FastAPI dependency that yields a session for the primary datasource."""

    async def __call__(self, request: Request) -> AsyncGenerator[AsyncSession]:
        if _PRIMARY_DS not in _sessions_rw:
            from fastapi import HTTPException

            raise HTTPException(
                status_code=503,
                detail=(
                    f"Primary datasource '{_PRIMARY_DS}' is not initialised. "
                    "Ensure a datasource YAML with that name exists and the engine was built."
                ),
            )

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            factory, target = _sessions_rw[_PRIMARY_DS], f"{_PRIMARY_DS} (RW)"
        else:
            factory, target = _sessions_ro[_PRIMARY_DS], f"{_PRIMARY_DS} (RO)"

        # Manual session lifecycle (no `async with`) so cancellation mid-yield
        # can't trip the AsyncSession.__aexit__ → close() → IllegalStateChangeError
        # chain.  Cleanup runs in `finally` via _close_session_safely.
        session = factory()
        try:
            _bind_tenant_isolation(session)
            logger.debug("DB session opened", target=target)
            yield session
        except OSError as exc:
            logger.error("Network error on DB session", target=target, error=str(exc))
            raise
        except SQLAlchemyError as exc:
            logger.error("Unexpected DB error on session", target=target, error=str(exc))
            raise
        except Exception:
            # Not a DB error — e.g. a pydantic ValidationError surfacing as a
            # client-side 422. Re-raise as-is so it isn't mislabeled as a DB
            # failure in the logs.
            raise
        finally:
            await _close_session_safely(session)


get_session = SessionRouter()


def model_session(model_name: str) -> Callable[..., Any]:
    """
    Return a FastAPI dependency that yields a session routed to the datasource
    declared in the model's own config (``spec.datasource``).

    This is the single entry-point for the CRUD routers — no caller needs to
    know which database a model lives on.

    Parameters
    ----------
    model_name:
        The canonical model name (must exist in ``MODEL_DATASOURCE_MAP``).
    """

    async def _dep(request: Request) -> AsyncGenerator[AsyncSession]:
        from tuvl.core.models.loader import MODEL_DATASOURCE_MAP

        ds_name = MODEL_DATASOURCE_MAP.get(model_name, _PRIMARY_DS)
        is_write = request.method in ("POST", "PUT", "PATCH", "DELETE")
        factory = get_session_factory(ds_name, is_write)
        session = factory()
        try:
            _bind_tenant_isolation(session)
            logger.debug("DB session opened", datasource=ds_name, model=model_name)
            yield session
        except OSError as exc:
            logger.error("Network error on DB session", datasource=ds_name, error=str(exc))
            raise
        except SQLAlchemyError as exc:
            logger.error("Unexpected DB error on session", datasource=ds_name, error=str(exc))
            raise
        except Exception:
            # Not a DB error — e.g. a pydantic ValidationError surfacing as a
            # client-side 422. Re-raise as-is so it isn't mislabeled as a DB
            # failure in the logs.
            raise
        finally:
            await _close_session_safely(session)

    return _dep


async def check_connection() -> bool:
    """Ping every initialised RW engine."""
    if not _engines_rw:
        raise RuntimeError("No database engines initialised.")
    pid = os.getpid()
    for ds_name, engine in _engines_rw.items():
        logger.info("Pinging datasource", datasource=ds_name, pid=pid)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except OperationalError as exc:
            cause = exc.orig if exc.orig else exc
            logger.error(
                "Datasource connection failed",
                datasource=ds_name,
                pid=pid,
                error=cause,
            )
            raise ConnectionError(f"Cannot reach '{ds_name}': {cause}") from exc
        except OSError as exc:
            logger.error(
                "Network error connecting to datasource",
                datasource=ds_name,
                pid=pid,
                error=exc,
            )
            raise ConnectionError(f"Network error reaching '{ds_name}': {exc}") from exc
        except SQLAlchemyError as exc:
            logger.error(
                "Unexpected database error pinging datasource",
                datasource=ds_name,
                pid=pid,
                error=exc,
            )
            raise
        logger.info("Datasource ping successful", datasource=ds_name, pid=pid)
    return True


def _tables_for_datasource(ds_name: str) -> list[sa.Table]:
    """Tables to create on *ds_name* — models with no explicit spec.datasource
    belong to the resolved primary datasource."""
    from tuvl.core.models.loader import MODEL_DATASOURCE_MAP, MODEL_REGISTRY

    return [
        table_of(cls)
        for name, cls in MODEL_REGISTRY.items()
        if MODEL_DATASOURCE_MAP.get(name, _PRIMARY_DS) == ds_name
    ]


#: Indexes on system tables that can already be large when an upgrade adds the index. They are
#: built with ``CREATE INDEX CONCURRENTLY`` outside any transaction, so writes go on meanwhile.
#: A runtime index is also declared on its model, so a fresh database gets it from ``create_all``.
RUNTIME_INDEXES: tuple[tuple[str, str] | tuple[str, str, bool], ...] = (
    ("ix_tuvl_run_deltas_created", "ON tuvl_system_run_deltas (created_at)"),
    (
        "ix_tuvl_runs_queued_created",
        "ON tuvl_system_runs (created_at) WHERE status = 'queued'",
    ),
    ("ix_tuvl_runs_principal_created", "ON tuvl_system_runs (principal, created_at DESC)"),
    ("ix_tuvl_runs_created", "ON tuvl_system_runs (created_at DESC)"),
    (
        "uq_tuvl_runs_schedule",
        "ON tuvl_system_runs (workflow, trigger) WHERE trigger LIKE 'schedule:%'",
        True,
    ),
)
VECTOR_INDEXES: tuple[tuple[str, str], ...] = (
    ("ix_svs_created_at", "ON tuvl_system_vector_store (created_at)"),
    (
        "ix_svs_memory_key",
        "ON tuvl_system_vector_store (collection, (metadata->>'memory_key'), created_at) "
        "WHERE metadata ? 'memory_key'",
    ),
    (
        "ix_svs_memory_step",
        "ON tuvl_system_vector_store (collection, (metadata->>'step')) WHERE metadata ? 'step'",
    ),
    (
        "ix_svs_embedding_hnsw",
        "ON tuvl_system_vector_store USING hnsw (embedding vector_l2_ops) "
        "WITH (m = 16, ef_construction = 64)",
    ),
)
_INDEX_LOCK = 0x7475766C_69647800


async def ensure_indexes(
    engine: AsyncEngine,
    indexes: tuple[tuple[str, str] | tuple[str, str, bool], ...],
    *,
    unique: bool = False,
) -> None:
    """Create the missing *indexes* concurrently; rebuild one left invalid by a build that died.

    An entry is ``(name, body)``, or ``(name, body, True)`` for a unique index (or pass *unique* for all).

    One process at a time, on an advisory lock: another would see an index still being built (it
    exists, not yet valid) and drop it. A process that finds the lock taken skips the work rather
    than wait: a session blocked in ``pg_advisory_lock`` holds a snapshot that the concurrent build
    must outwait, which deadlocks. A failure is logged, never fatal.
    """
    async with engine.connect() as base:
        conn = await base.execution_options(isolation_level="AUTOCOMMIT")
        locked = (
            await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _INDEX_LOCK})
        ).scalar_one()
        if not locked:
            logger.info("db.index.skipped", reason="another process is building indexes")
            return
        try:
            for name, body, *flags in indexes:
                is_unique = unique or bool(flags and flags[0])
                try:
                    valid = (
                        await conn.execute(
                            text(
                                "SELECT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:n)"
                            ),
                            {"n": name},
                        )
                    ).scalar_one_or_none()
                    if valid is True:
                        continue
                    if valid is False:
                        await conn.execute(text(f"DROP INDEX CONCURRENTLY IF EXISTS {name}"))
                    logger.info("db.index.building", index=name)
                    kind = "UNIQUE INDEX" if is_unique else "INDEX"
                    await conn.execute(
                        text(f"CREATE {kind} CONCURRENTLY IF NOT EXISTS {name} {body}")
                    )
                except SQLAlchemyError as exc:
                    logger.warning("db.index.failed", index=name, error=str(exc))
        finally:
            await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _INDEX_LOCK})


#: Held (as a transaction-scoped advisory lock) while the schema is created or altered; distinct from
#: ``_INDEX_LOCK``. Tried in a loop, never waited for: see :func:`ensure_schema`.
_SCHEMA_LOCK = 0x7475766C_73636D00
SCHEMA_LOCK_SECONDS = 120.0


@contextlib.asynccontextmanager
async def _schema_transaction(
    engine: AsyncEngine, *, timeout: float = SCHEMA_LOCK_SECONDS
) -> AsyncIterator[AsyncConnection]:
    """A transaction that holds the schema lock, for one process at a time across the replicas.

    The lock is tried, not waited for: a session blocked in ``pg_advisory_lock`` holds a snapshot that a
    ``CREATE INDEX CONCURRENTLY`` in another process waits on, which deadlocks (see ``ensure_indexes``).
    A process that finds it taken tries again a few times a second, and gives up after *timeout*.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        async with engine.connect() as conn, conn.begin():
            got = (
                await conn.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK}
                )
            ).scalar_one()
            if got:
                yield conn
                return
        if loop.time() >= deadline:
            raise PostgresStartupError(
                "another process has held the schema lock for too long; the schema was not checked"
            )
        await asyncio.sleep(0.2)


async def ensure_schema(
    engine: AsyncEngine,
    tables: list[Any],
    *,
    extra: Callable[[AsyncConnection], Awaitable[None]] | None = None,
    timeout: float = SCHEMA_LOCK_SECONDS,
) -> None:
    """Create the missing *tables*, then run *extra* in the same transaction, one process at a time.

    Replicas starting together on an empty database each found no tables and each tried to create them:
    one failed with "already exists" and did not boot. Under the lock the second finds them made.
    """
    async with _schema_transaction(engine, timeout=timeout) as conn:
        await conn.run_sync(
            lambda sync_conn: SQLModel.metadata.create_all(
                sync_conn, tables=tables, checkfirst=True
            )
        )
        if extra is not None:
            await extra(conn)


async def _has_column(conn: AsyncConnection, table: str, column: str) -> bool:
    """Whether *table* has *column*, from the catalog. ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS`` takes
    a brief exclusive lock even when the column is there, so it is only sent when it is not."""
    found = await conn.execute(
        text(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema() "
            "AND table_name = :t AND column_name = :c"
        ),
        {"t": table, "c": column},
    )
    return found.first() is not None


def _expected_pg_type(column: Any) -> str | None:
    """The catalog's ``data_type`` for a model column whose type changed in 2.2, or ``None``."""
    kind = column.type
    kind = getattr(kind, "impl", kind) if isinstance(kind, sa.TypeDecorator) else kind
    if isinstance(kind, sa.BigInteger):
        return "bigint"
    if isinstance(kind, sa.Numeric) and not isinstance(kind, sa.Float):
        return "numeric"
    return None


async def warn_column_type_drift(engine: AsyncEngine, tables: list[Any]) -> None:
    """Log each ``bigint`` / ``numeric`` model column that an existing table holds with another type.

    ``create_all`` never alters a column: a table made before 2.2 keeps ``integer`` / ``double precision``
    until it is altered by hand (CHANGELOG, "Read before upgrading").
    """
    wanted = {
        (t.name, c.name): pg
        for t in tables
        for c in t.columns
        if (pg := _expected_pg_type(c)) is not None
    }
    if not wanted:
        return
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT table_name, column_name, data_type FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = ANY(:t)"
                    ),
                    {"t": sorted({t for t, _ in wanted})},
                )
            ).all()
    except SQLAlchemyError as exc:
        logger.warning("models.column_types.unchecked", error=str(exc))
        return
    for table, column, found in rows:
        expected = wanted.get((table, column))
        if expected is not None and found != expected:
            logger.warning(
                "models.column_type.differs",
                table=table,
                column=column,
                found=found,
                expected=expected,
                hint=f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE {expected.upper()}',
            )


async def ensure_iam_indexes(engine: AsyncEngine) -> None:
    """Make an email one identity whatever its case: a unique index on ``lower(email)``.

    Users stored before emails were normalised may already differ only by case. Then no index is built,
    the number of such emails is logged, and every lookup still answers; remove or merge them and restart.
    """
    from tuvl.core.auth.models import IAMUser

    users = table_of(IAMUser).name
    await ensure_indexes(
        engine, ((f"ix_{users}_directory", f'ON "{users}" (directory)'),), unique=False
    )
    async with engine.connect() as conn:
        groups = (
            await conn.execute(
                text(
                    f'SELECT count(*) FROM (SELECT 1 FROM "{users}" '
                    "GROUP BY lower(email) HAVING count(*) > 1) d"
                )
            )
        ).scalar_one()
    if groups:
        logger.warning(
            "iam.email.duplicates",
            groups=groups,
            hint="users whose emails differ only by case: remove or merge them, then restart "
            "to make an email unique whatever its case",
        )
        return
    await ensure_indexes(
        engine,
        (("uq_tuvl_iam_users_email_lower", f'ON "{users}" (lower(email))'),),
        unique=True,
    )


async def _ensure_default_directory(conn: AsyncConnection) -> None:
    """The built-in directory ``default`` exists after every start (a request also makes it when it is
    missing)."""
    from tuvl.core.auth.models import DEFAULT_DIRECTORY, IAMDirectory

    table = table_of(IAMDirectory).name
    if (await conn.execute(text("SELECT to_regclass(:t)"), {"t": table})).scalar_one() is None:
        return
    await conn.execute(
        text(
            f'INSERT INTO "{table}" (id, name, description, created_at, updated_at, created_by) '
            "VALUES (:id, 'Default', 'Everyone who existed before directories did.', "
            "now() AT TIME ZONE 'utc', now() AT TIME ZONE 'utc', 'system') "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {"id": DEFAULT_DIRECTORY},
    )


async def ensure_iam_columns(conn: AsyncConnection) -> None:
    """Add the columns IAM tables gained after a database was first booted (``create_all`` never alters).

    Idempotent. Roles can be disabled since 2.1; an older database has no ``is_active`` on its roles.
    Users carry ``email_verified`` since 2.2, ``last_sign_in_at``, ``created_by_client`` and ``directory``
    since 2.3; everyone already there is in the built-in directory ``default``. The roles a user holds directly
    at a client of an OpenID provider record who gave them and when (``given_by``, ``given_at``) since 2.3.
    An invitation says why its link is sent (``reason``); every one already there is an invitation.
    """
    from tuvl.core.auth.models import IAMRole, IAMUser

    users = table_of(IAMUser).name
    if await _has_column(conn, users, "email") and not await _has_column(
        conn, users, "email_verified"
    ):
        await conn.execute(
            text(
                f'ALTER TABLE "{users}" ADD COLUMN IF NOT EXISTS '
                "email_verified BOOLEAN NOT NULL DEFAULT false"
            )
        )
        # accounts an administrator made or gave a password; one a federated sign-in made is marked at its next
        await conn.execute(
            text(
                f'UPDATE "{users}" SET email_verified = true '
                "WHERE federated_provider IS NULL OR hashed_password IS NOT NULL"
            )
        )
    if await _has_column(conn, users, "email"):
        for column, kind in (("last_sign_in_at", "TIMESTAMP"), ("created_by_client", "VARCHAR")):
            if not await _has_column(conn, users, column):
                await conn.execute(
                    text(f'ALTER TABLE "{users}" ADD COLUMN IF NOT EXISTS {column} {kind}')
                )
        if not await _has_column(conn, users, "directory"):
            await conn.execute(
                text(
                    f'ALTER TABLE "{users}" ADD COLUMN IF NOT EXISTS '
                    "directory VARCHAR NOT NULL DEFAULT 'default'"
                )
            )
    await _ensure_default_directory(conn)
    from tuvl.core.oidc.models import OIDCUserAppRole

    held = table_of(OIDCUserAppRole).name
    if await _has_column(conn, held, "role"):
        for column, kind in (("given_by", "VARCHAR"), ("given_at", "TIMESTAMP")):
            if not await _has_column(conn, held, column):
                await conn.execute(
                    text(f'ALTER TABLE "{held}" ADD COLUMN IF NOT EXISTS {column} {kind}')
                )
    from tuvl.core.oidc.models import OIDCInvitation

    invitations = table_of(OIDCInvitation).name
    if await _has_column(conn, invitations, "user_id") and not await _has_column(
        conn, invitations, "reason"
    ):
        await conn.execute(
            text(
                f'ALTER TABLE "{invitations}" ADD COLUMN IF NOT EXISTS '
                "reason VARCHAR NOT NULL DEFAULT 'invitation'"
            )
        )
    roles = table_of(IAMRole).name
    if not await _has_column(conn, roles, "is_active"):
        await conn.execute(
            text(
                f'ALTER TABLE "{roles}" ADD COLUMN IF NOT EXISTS '
                "is_active BOOLEAN NOT NULL DEFAULT true"
            )
        )


async def ensure_runtime_columns(conn: AsyncConnection) -> None:
    """Add the columns runtime tables gained after a database was first booted (``create_all`` never alters).

    Idempotent. Approvals can require a scope as well as a group; an older database has no ``required_scope``
    on ``tuvl_system_approvals``.
    """
    from tuvl.runtime.models import SystemApproval

    approvals = table_of(SystemApproval).name
    if not await _has_column(conn, approvals, "required_scope"):
        await conn.execute(
            text(f'ALTER TABLE "{approvals}" ADD COLUMN IF NOT EXISTS required_scope VARCHAR')
        )


async def init_db() -> None:
    _build_engines()
    if not _engines_rw:
        return  # no postgres datasources registered — nothing to do
    try:
        await check_connection()
    except (ConnectionError, SQLAlchemyError) as exc:
        raise PostgresStartupError(str(exc)) from exc
    # Admin-toggled `enabled` flags win over YAML; must run before create_all
    # so a toggled-on version gets its table created this boot.
    from tuvl.core.models.model_version import apply_db_enabled_overrides

    await apply_db_enabled_overrides()
    pid = os.getpid()
    # Create only the tables that belong to each datasource.
    # MODEL_DATASOURCE_MAP is populated by load_all_models() before init_db() runs.
    for ds_name, engine in _engines_rw.items():
        tables = _tables_for_datasource(ds_name)
        if not tables:
            logger.info(
                "No models assigned to datasource, skipping create_all", datasource=ds_name, pid=pid
            )
            continue
        table_names = ", ".join(t.name for t in tables)
        logger.info(
            "Creating tables on datasource", datasource=ds_name, pid=pid, tables=table_names
        )
        await ensure_schema(engine, tables)
        await warn_column_type_drift(engine, tables)
        logger.info("Schema ready", datasource=ds_name, pid=pid)

    # Always create IAM tables on the primary datasource when it exists.
    if _PRIMARY_DS in _engines_rw:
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
        from tuvl.core.oidc.models import CLIENT_TABLES, PROVIDER_TABLES

        iam_tables = [
            table_of(IAMDirectory),
            table_of(IAMUser),
            table_of(IAMRole),
            table_of(IAMUserRole),
            table_of(IAMRoleScope),
            table_of(IAMPasswordToken),
            table_of(IAMSessionEnd),
            table_of(IAMRevokedToken),
            table_of(IAMLoginAttempt),
            table_of(IAMOAuthState),
            *(table_of(t) for t in (*PROVIDER_TABLES, *CLIENT_TABLES)),
        ]
        await ensure_schema(_engines_rw[_PRIMARY_DS], iam_tables, extra=ensure_iam_columns)
        await ensure_iam_indexes(_engines_rw[_PRIMARY_DS])
        logger.info("IAM tables ready", datasource=_PRIMARY_DS, pid=pid)

    # Create tuvl_system_model_versions tracking table on the primary datasource.
    if _PRIMARY_DS in _engines_rw:
        from tuvl.core.models.model_version import ModelVersion

        await ensure_schema(_engines_rw[_PRIMARY_DS], [table_of(ModelVersion)])
        logger.info("Model version tracking table ready", datasource=_PRIMARY_DS, pid=pid)

    # Create tuvl_system_artifacts (DB-source artifact uploads) on the primary.
    if _PRIMARY_DS in _engines_rw:
        from tuvl.core.artifacts.models import SystemArtifact

        await ensure_schema(_engines_rw[_PRIMARY_DS], [table_of(SystemArtifact)])
        logger.info("Artifact table ready", datasource=_PRIMARY_DS, pid=pid)

    # 2.0 durable runtime: runs, journal, checkpoints, approvals (spec §14.2).
    if _PRIMARY_DS in _engines_rw:
        from tuvl.runtime.models import RUNTIME_TABLES

        await ensure_schema(
            _engines_rw[_PRIMARY_DS],
            [table_of(m) for m in RUNTIME_TABLES],
            extra=ensure_runtime_columns,
        )
        await ensure_indexes(_engines_rw[_PRIMARY_DS], RUNTIME_INDEXES)
        logger.info("Runtime tables ready", datasource=_PRIMARY_DS, pid=pid)

    # Create RAG vector store table on the selected (or primary) datasource.
    # Also enables the pgvector extension and creates the HNSW index.
    # Both the pgvector Python package AND the PostgreSQL server extension are
    # required.  Either may be absent, so we degrade gracefully and track
    # readiness in the module-level _VECTOR_STORE_READY flag.
    global _VECTOR_STORE_READY, _VECTOR_DS
    from tuvl.core.config import settings as _cfg

    _preferred = _cfg.vector_datasource or _PRIMARY_DS
    if _cfg.vector_datasource and _preferred not in _engines_rw:
        # the vectors would quietly go to the primary database instead
        raise PostgresStartupError(
            f"spec.vector_datasource names '{_preferred}', which is not a declared Postgres datasource "
            f"(declared: {', '.join(sorted(_engines_rw)) or 'none'})"
        )
    _VECTOR_DS = _preferred
    if _VECTOR_DS in _engines_rw:
        from tuvl.core.models.system import _PGVECTOR_AVAILABLE, SystemVectorStore

        if not _PGVECTOR_AVAILABLE:
            logger.info(
                "rag.pgvector.python_package_missing",
                pid=pid,
                consequence="RAG vector features disabled",
                hint="pip install 'tuvl[vector]'",
            )
        else:
            try:

                async def _vector_extras(conn: AsyncConnection) -> None:
                    # A table made before memory existed has no timestamp: add it without
                    # touching the rows (its indexes follow, built concurrently).
                    if not await _has_column(conn, "tuvl_system_vector_store", "created_at"):
                        await conn.execute(
                            text(
                                "ALTER TABLE tuvl_system_vector_store ADD COLUMN IF NOT EXISTS "
                                "created_at timestamptz NOT NULL DEFAULT now()"
                            )
                        )

                async def _vector_schema(conn: AsyncConnection) -> None:
                    # Enable pgvector extension (requires pg_vector server extension); the table's
                    # column type needs it, so it comes before the table
                    await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

                async with _schema_transaction(_engines_rw[_VECTOR_DS]) as conn:
                    await _vector_schema(conn)
                    await conn.run_sync(
                        lambda sync_conn: SQLModel.metadata.create_all(
                            sync_conn,
                            tables=[table_of(SystemVectorStore)],
                            checkfirst=True,
                        )
                    )
                    await _vector_extras(conn)
                _dim = _cfg.tuvl_default_embedding_dimensions
                await ensure_indexes(_engines_rw[_VECTOR_DS], VECTOR_INDEXES)
                _VECTOR_STORE_READY = True
                logger.info(
                    "rag.vector_store.ready",
                    pid=pid,
                    datasource=_VECTOR_DS,
                    dimensions=_dim,
                )
            except Exception as _vec_err:
                _VECTOR_STORE_READY = False
                logger.warning(
                    "rag.pgvector.server_extension_missing",
                    pid=pid,
                    consequence="RAG features DataIngest and DataSearch disabled",
                    hint="install pgvector server extension: https://github.com/pgvector/pgvector#installation",
                    error=str(_vec_err),
                )

    await ensure_tenant_columns()


async def ensure_tenant_columns() -> list[str]:
    """Add ``tenant_id`` to system tables created before the column was injected.

    ``create_all`` never alters an existing table, so a database first booted in multi-tenant mode
    on an earlier build has none. Idempotent; a no-op in single-tenant mode.
    """
    import tuvl.core.bootstrap as _bootstrap
    from tuvl.core.models.base import DEFAULT_TENANT, tenant_tables

    if _bootstrap.LOCKED_DEPLOYMENT_MODE != "multi_tenant" or _PRIMARY_DS not in _engines_rw:
        return []
    names = sorted(t.name for t in tenant_tables() if "tenant_id" in t.c)
    async with _schema_transaction(_engines_rw[_PRIMARY_DS]) as conn:
        existing = {
            row[0]
            for row in await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"
                )
            )
        }
        indexed = {
            row[0]
            for row in await conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )
        }
        for name in (n for n in names if n in existing):
            if not await _has_column(conn, name, "tenant_id"):
                await conn.execute(
                    text(
                        f'ALTER TABLE "{name}" ADD COLUMN IF NOT EXISTS tenant_id VARCHAR '
                        f"NOT NULL DEFAULT '{DEFAULT_TENANT}'"
                    )
                )
            if f"ix_{name}_tenant_id" not in indexed:
                await conn.execute(
                    text(
                        f'CREATE INDEX IF NOT EXISTS "ix_{name}_tenant_id" ON "{name}" (tenant_id)'
                    )
                )
        if "tuvl_system_artifacts" in existing:
            await _artifact_versions_per_tenant(conn)
    return names


async def _artifact_versions_per_tenant(conn: AsyncConnection) -> None:
    """An uploaded artifact's version is unique within its tenant: replace the constraint a database
    made before that still has, which let one tenant's ``triage`` v1 refuse another's."""
    from tuvl.core.bootstrap import ARTIFACT_TENANT_CONSTRAINT

    constraints = {
        row[0]
        for row in await conn.execute(
            text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = to_regclass('tuvl_system_artifacts')"
            )
        )
    }
    if "uq_tuvl_artifact_version" in constraints:
        await conn.execute(
            text("ALTER TABLE tuvl_system_artifacts DROP CONSTRAINT uq_tuvl_artifact_version")
        )
    if ARTIFACT_TENANT_CONSTRAINT not in constraints:
        await conn.execute(
            text(
                f"ALTER TABLE tuvl_system_artifacts ADD CONSTRAINT {ARTIFACT_TENANT_CONSTRAINT} "
                "UNIQUE (tenant_id, name, version)"
            )
        )


async def get_primary_rw_session() -> AsyncGenerator[AsyncSession]:
    """Yield an always-RW ``AsyncSession`` on the primary datasource.

    Used by IAM routes that must write regardless of the HTTP method.

    Uses the manual try/finally lifecycle (not ``async with``) so the
    session close survives a mid-yield cancellation — see
    ``_close_session_safely`` for the rationale.
    """
    if _PRIMARY_DS not in _sessions_rw:
        raise DatasourceNotInitialisedError(
            f"Primary datasource '{_PRIMARY_DS}' is not initialised. "
            "Ensure a datasource YAML with that name exists."
        )
    session = _sessions_rw[_PRIMARY_DS]()
    _bind_tenant_isolation(session)  # no-op in single-tenant mode
    try:
        yield session
    finally:
        await _close_session_safely(session)


async def close_db() -> None:
    pid = os.getpid()
    logger.info("Disposing PostgreSQL connection pools", pid=pid)
    for engine in {id(e): e for e in (*_engines_rw.values(), *_engines_ro.values())}.values():
        await engine.dispose()
    _engines_rw.clear()
    _engines_ro.clear()
    _sessions_rw.clear()
    _sessions_ro.clear()
    logger.info("Connection pools disposed", pid=pid)
