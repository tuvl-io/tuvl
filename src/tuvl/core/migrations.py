"""App schema migrations: the SQL files a release brings, each applied once, before it serves.

The engine creates the tables a project's models need (``create_all``) and never alters one. A release
that changes a model carries the change as hand-written SQL in ``migrations/*.sql``; a host calls
:func:`apply` once per release, before the new version starts. See ``docs/migrations.md``.

Nothing here needs a served app: the database is reached through *connect*, an async callable that
returns a new asyncpg connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

FOLDER = "migrations"
TABLE = "tuvl_system_migrations"
LOCK_SECONDS = 120.0
#: A session advisory lock of its own, apart from the engine's schema and index locks.
LOCK_KEY = 0x7475766C_6D696700
#: Exists once the engine has started on a database.
_ENGINE_TABLE = "tuvl_system_runs"

# names and digests are written into SQL as literals: nothing outside these characters
_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*\.sql")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"[A-Za-z0-9.+_-]{1,64}")

_CREATE = f"""CREATE TABLE IF NOT EXISTS {TABLE} (
    name text PRIMARY KEY,
    sha256 text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now(),
    seconds double precision,
    engine_version text NOT NULL
)"""

Connect = Callable[[], Awaitable["asyncpg.Connection"]]


class MigrationError(Exception):
    """A run stopped. ``code`` is stable for machine output; ``name`` is the file concerned and
    ``applied`` the files this run applied before it stopped (they stay applied)."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        name: str | None = None,
        sqlstate: str | None = None,
        applied: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.name = name
        self.sqlstate = sqlstate
        self.applied = applied


@dataclass(frozen=True)
class Report:
    """What a run did, or with ``dry_run`` what it would do."""

    #: files run, in order
    applied: tuple[str, ...] = ()
    #: files recorded as applied without running them
    recorded: tuple[str, ...] = ()
    #: the engine never started on the database, so nothing ran
    fresh: bool = False
    dry_run: bool = False


def check_name(name: str) -> None:
    if not _NAME.fullmatch(name):
        raise MigrationError(
            "bad_migration_name",
            f"{name!r}: a migration is a .sql file named with letters, digits, '.', '_' and '-' only",
            name=name,
        )


def listing(folder: Path) -> list[dict[str, str]]:
    """``[{"name", "sha256"}]`` of the ``*.sql`` files directly in *folder*, in apply order: the byte
    order of the name. Hidden files and subdirectories are not read."""
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.iterdir(), key=lambda p: p.name):
        if path.name.startswith(".") or path.suffix != ".sql" or not path.is_file():
            continue
        check_name(path.name)
        out.append({"name": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    return out


def _checked(listed: Sequence[Mapping[str, str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for entry in listed:
        name, digest = entry.get("name"), entry.get("sha256")
        if not isinstance(name, str):
            raise MigrationError("bad_migration_list", f"an entry has no name: {sorted(entry)}")
        check_name(name)
        if not (isinstance(digest, str) and _SHA256.fullmatch(digest)):
            raise MigrationError("bad_migration_list", f"{name}: no sha256 digest", name=name)
        if out and name <= out[-1][0]:
            raise MigrationError(
                "bad_migration_list",
                f"{name}: the list is not in apply order (the byte order of the names)",
                name=name,
            )
        out.append((name, digest))
    return out


def plan(listed: Sequence[Mapping[str, str]], applied: Mapping[str, str]) -> list[str]:
    """The names in *listed* not yet in *applied* (name -> sha256), in apply order.

    Refuses a file applied with other content (``migration_changed``) and a pending file that sorts
    before the last applied one (``migration_out_of_order``).
    """
    last = max(applied, default="")
    pending = []
    for name, digest in _checked(listed):
        if name in applied:
            if applied[name] != digest:
                raise MigrationError(
                    "migration_changed",
                    f"{name} was applied with other content; an applied file never changes: "
                    "put the change in a new file",
                    name=name,
                )
            continue
        if name < last:
            raise MigrationError(
                "migration_out_of_order",
                f"{name} sorts before {last}, which is applied already; "
                "name a new file so that it sorts last",
                name=name,
            )
        pending.append(name)
    return pending


async def _state(conn: Any) -> tuple[bool, dict[str, str]]:
    """``(the engine has started here, applied name -> sha256)``."""
    started = await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", _ENGINE_TABLE)
    applied: dict[str, str] = {}
    if await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", TABLE):
        applied = {
            r["name"]: r["sha256"] for r in await conn.fetch(f"SELECT name, sha256 FROM {TABLE}")
        }
    return bool(started), applied


async def _read_state(connect: Connect) -> tuple[bool, dict[str, str]]:
    conn = await connect()
    try:
        return await _state(conn)
    finally:
        await conn.close()


@contextlib.asynccontextmanager
async def _locked(connect: Connect, seconds: float) -> AsyncIterator[Any]:
    """A connection holding the migration lock, for one run at a time across hosts.

    Tried in a loop rather than waited for, as the engine's schema lock is: a session blocked in
    ``pg_advisory_lock`` cannot give up. Closing the connection releases the lock.
    """
    conn = await connect()
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while not await conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY):
            if loop.time() >= deadline:
                raise MigrationError(
                    "migration_lock_timeout",
                    f"another migration run has held the lock for more than {seconds:g} s",
                )
            await asyncio.sleep(0.2)
        await conn.execute(_CREATE)
        yield conn
    finally:
        await conn.close()


def _engine_version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        found = version("tuvl")
    except PackageNotFoundError:
        return "unknown"
    return found if _VERSION.fullmatch(found) else "unknown"


async def _record(conn: Any, entries: Sequence[tuple[str, str]]) -> None:
    async with conn.transaction():
        await conn.executemany(
            f"INSERT INTO {TABLE} (name, sha256, engine_version) VALUES ($1, $2, $3)",
            [(name, digest, _engine_version()) for name, digest in entries],
        )


def _read(folder: Path, name: str, digest: str) -> str:
    try:
        data = (folder / name).read_bytes()
    except OSError as exc:
        raise MigrationError(
            "migration_missing", f"{name}: {exc.strerror or exc}", name=name
        ) from exc
    if hashlib.sha256(data).hexdigest() != digest:
        raise MigrationError(
            "migration_mismatch", f"{name}: the file is not the one listed (sha256)", name=name
        )
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MigrationError("bad_migration", f"{name}: not UTF-8 text", name=name) from exc


def _failure(name: str, text: str, exc: Any) -> str:
    """The database's message with the file's line: never the SQL, nor DETAIL (it can hold row values)."""
    where = ""
    position = str(getattr(exc, "position", None) or "")
    if position.isdigit() and 0 < int(position) <= len(text):
        where = f" line {text[: int(position) - 1].count(chr(10)) + 1}"
    message = getattr(exc, "message", None) or str(exc).splitlines()[0]
    hint = getattr(exc, "hint", None)
    return f"{name}{where}: {message}" + (f" (hint: {hint})" if hint else "")


async def _run(connect: Connect, name: str, digest: str, text: str, done: tuple[str, ...]) -> None:
    """Send the file and its record as one simple-protocol script on a new connection.

    PostgreSQL runs a multi-statement script as one transaction unless the script controls its own,
    so the file and its record commit together; nothing splits the statements (a ``DO $$ … $$`` body
    holds semicolons). The newline ends a trailing ``--`` comment, the ``;`` an unterminated statement.
    """
    import asyncpg

    record = (
        f"INSERT INTO {TABLE} (name, sha256, applied_at, seconds, engine_version) VALUES ("
        f"'{name}', '{digest}', clock_timestamp(), "
        f"extract(epoch FROM clock_timestamp() - statement_timestamp()), '{_engine_version()}')"
    )
    conn = await connect()
    try:
        try:
            await conn.execute(f"{text}\n;\n{record}")
        except asyncpg.PostgresError as exc:
            raise MigrationError(
                "migration_failed",
                _failure(name, text, exc),
                name=name,
                sqlstate=getattr(exc, "sqlstate", None),
                applied=done,
            ) from exc
        if conn.is_in_transaction():
            await conn.execute("ROLLBACK")
            raise MigrationError(
                "migration_open_transaction",
                f"{name} opened a transaction and did not close it: it was rolled back",
                name=name,
                applied=done,
            )
    finally:
        await conn.close()


async def apply(
    connect: Connect,
    folder: Path,
    listed: Sequence[Mapping[str, str]],
    *,
    lock_seconds: float = LOCK_SECONDS,
    dry_run: bool = False,
) -> Report:
    """Run the pending files of *listed* (``[{"name", "sha256"}]`` in apply order) from *folder*, in
    order, each once. A second call finds nothing to do.

    On a database the engine never started, nothing runs and every listed file is recorded as
    applied: the first start creates the current tables, on which the files would fail. The first
    file that fails stops the run (:class:`MigrationError`); the files before it stay applied.
    """
    entries = dict(_checked(listed))
    if dry_run:
        started, applied = await _read_state(connect)
        would = tuple(plan(listed, applied))
        if started:
            return Report(applied=would, dry_run=True)
        return Report(recorded=would, fresh=True, dry_run=True)
    async with _locked(connect, lock_seconds) as conn:
        started, applied = await _state(conn)
        pending = plan(listed, applied)
        if not started:
            await _record(conn, [(name, entries[name]) for name in pending])
            return Report(recorded=tuple(pending), fresh=True)
        texts = {name: _read(folder, name, entries[name]) for name in pending}
        done: list[str] = []
        for name in pending:
            await _run(connect, name, entries[name], texts[name], tuple(done))
            done.append(name)
        return Report(applied=tuple(done))


async def mark_applied(
    connect: Connect,
    listed: Sequence[Mapping[str, str]],
    *,
    through: str,
    lock_seconds: float = LOCK_SECONDS,
    dry_run: bool = False,
) -> Report:
    """Record the files of *listed* up to and including *through* as applied, without running them:
    once, for a database whose files were applied by other means before."""
    entries = _checked(listed)
    names = [name for name, _ in entries]
    if through not in names:
        raise MigrationError(
            "migration_unknown", f"{through} is not one of the listed migrations", name=through
        )
    upto = entries[: names.index(through) + 1]

    def new(applied: Mapping[str, str]) -> list[tuple[str, str]]:
        for name, digest in upto:
            if name in applied and applied[name] != digest:
                raise MigrationError(
                    "migration_changed", f"{name} was applied with other content", name=name
                )
        return [(name, digest) for name, digest in upto if name not in applied]

    if dry_run:
        _started, applied = await _read_state(connect)
        return Report(recorded=tuple(name for name, _ in new(applied)), dry_run=True)
    async with _locked(connect, lock_seconds) as conn:
        _started, applied = await _state(conn)
        missing = new(applied)
        await _record(conn, missing)
        return Report(recorded=tuple(name for name, _ in missing))
