"""Run one maintenance task against a bundle's database, without serving HTTP.

A host that holds a bundle (a hosting platform, for example) calls :func:`run` with the prepared bundle,
the environment the app would be served with and an async function of a database session::

    async def task(session):
        await iam_service.reset_admin(session, email=email, password=password)

    await tasks.run(prepared, env=env, task=task)

The bundle is started the way ``tuvl serve app --bundle`` does, its configuration is loaded from the
extracted folder and the primary datasource and Redis are opened; no server runs and no table is
created. Everything is closed afterwards, also when the task fails, and the extracted folder is removed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from tuvl.bundle import BundleError

if TYPE_CHECKING:
    from sqlmodel.ext.asyncio.session import AsyncSession

    from tuvl.bundle.runtime import PreparedBundle, Role, RunningBundle


@asynccontextmanager
async def primary_session() -> AsyncIterator[AsyncSession]:
    """A session on the loaded primary datasource, with Redis open; both are closed on exit.

    Refuses when Redis is configured but unreachable: an administrative change must reach the
    sessions and revocations the server keeps there.
    """
    from tuvl.core.datasources import postgres
    from tuvl.core.infra.redis import (
        close_redis,
        init_redis,
        is_redis_available,
        redis_configured,
    )

    try:
        if postgres._PRIMARY_DS not in postgres._sessions_rw:
            raise BundleError(
                "no_datasource",
                "No primary PostgreSQL datasource is configured. Check the datasource files and "
                "the database settings in the environment.",
            )
        await init_redis()
        if redis_configured() and not is_redis_available():
            raise BundleError(
                "redis_unreachable",
                "A Redis datasource is configured but cannot be reached from here, so this change "
                "could not end the sessions the server keeps in Redis. Fix the connection and run "
                "it again.",
            )
        generator = postgres.get_primary_rw_session()
        session = await generator.__anext__()
        try:
            yield session
        finally:
            await generator.aclose()
    finally:
        await close_redis()
        await postgres.close_db()


async def run_started[T](running: RunningBundle, task: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """:func:`run` for a bundle that is already started: hand *task* a session, then close it all.

    ``running.close()`` restores the process and removes the extracted folder, whatever happens.
    """
    try:
        from tuvl.core.bootstrap import run_pre_flight
        from tuvl.core.config_loader import load_all_configs
        from tuvl.core.datasources.postgres import _build_engines

        load_all_configs()  # the bundle's, with its environment: start() installed both
        await run_pre_flight()
        _build_engines()
        async with primary_session() as session:
            return await task(session)
    finally:
        await running.close()


async def run[T](
    prepared: PreparedBundle,
    *,
    env: Mapping[str, str],
    task: Callable[[AsyncSession], Awaitable[T]],
    role: Role = "all",
    resources: Mapping[str, Any] | None = None,
) -> T:
    """Start *prepared* with *env*, run ``await task(session)`` on its primary database, close everything.

    Raises ``MissingRuntimeEnvError`` (names only) or ``BundleError`` when the bundle cannot start,
    and ``BundleError`` when the datasource is missing or Redis is configured but unreachable. A
    prepared bundle is used up by this call, successful or not.

    *resources* is the host's replacement for spec keys of data points, in the shape
    :meth:`PreparedBundle.start` takes (``{"datasources": {...}, "stores": {...}, "models": {...}}``);
    a replaced primary datasource is the database the task's session talks to.
    """
    try:
        running = prepared.start(env=env, role=role, resources=resources)
    except BaseException:
        prepared.cleanup()
        raise
    return await run_started(running, task)
