"""App schema migrations: each file once, in order, in one transaction with its record, under a lock."""

from __future__ import annotations

import asyncio
import os
import textwrap
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from tuvl.core import migrations
from tuvl.core.migrations import MigrationError, Report

PG_URL = os.environ.get(
    "TUVL_TEST_PG_URL", "postgresql+asyncpg://tuvl:tuvl@localhost:5432/tuvl_test"
)


def _dsn(database: str | None = None) -> str:
    url = make_url(PG_URL).set(drivername="postgresql")
    if database:
        url = url.set(database=database)
    return url.render_as_string(hide_password=False)


@pytest.fixture
async def connect() -> AsyncIterator[migrations.Connect]:
    """New connections to an empty database of this test's own."""
    try:
        admin = await asyncpg.connect(_dsn(), timeout=2)
    except (OSError, asyncpg.PostgresError):
        pytest.skip("Postgres not available at TUVL_TEST_PG_URL")
    name = f"{make_url(PG_URL).database}_mig_{uuid.uuid4().hex[:8]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    dsn = _dsn(name)

    async def new() -> Any:
        return await asyncpg.connect(dsn)

    try:
        yield new
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def _sql(connect: migrations.Connect, query: str) -> list[Any]:
    conn = await connect()
    try:
        return list(await conn.fetch(query))
    finally:
        await conn.close()


async def _engine_started(connect: migrations.Connect, *setup: str) -> None:
    """The engine has run here: its runs table exists (and the app tables *setup* makes)."""
    conn = await connect()
    try:
        for script in ("CREATE TABLE tuvl_system_runs (id int)", *setup):
            await conn.execute(script)
    finally:
        await conn.close()


async def _recorded(connect: migrations.Connect) -> list[str]:
    rows = await _sql(connect, "SELECT name FROM tuvl_system_migrations ORDER BY name")
    return [r["name"] for r in rows]


def _write(folder: Path, files: dict[str, str]) -> list[dict[str, str]]:
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(textwrap.dedent(text))
    return migrations.listing(folder)


async def test_files_apply_in_order_and_a_second_run_applies_nothing(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect)
    listed = _write(
        tmp_path,
        {
            "0001_items.sql": "CREATE TABLE items (id int PRIMARY KEY, name text);",
            "0002_price.sql": """\
                ALTER TABLE items ADD COLUMN price numeric NOT NULL DEFAULT 0;
                INSERT INTO items VALUES (1, 'pen', 2) -- no semicolon, a trailing comment
                """,
            "0003_own.sql": "BEGIN;\nUPDATE items SET price = 3;\nCOMMIT;\n",
        },
    )
    first = await migrations.apply(connect, tmp_path, listed)
    assert first == Report(applied=("0001_items.sql", "0002_price.sql", "0003_own.sql"))
    assert await migrations.apply(connect, tmp_path, listed) == Report()
    rows = await _sql(
        connect,
        "SELECT name, sha256, seconds, engine_version FROM tuvl_system_migrations ORDER BY applied_at",
    )
    assert [(r["name"], r["sha256"]) for r in rows] == [(e["name"], e["sha256"]) for e in listed]
    assert all(r["seconds"] >= 0 and r["engine_version"] for r in rows)
    assert [tuple(r) for r in await _sql(connect, "SELECT id, price FROM items")] == [(1, 3)]


async def test_a_fresh_database_records_every_file_and_runs_none(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    listed = _write(
        tmp_path,
        {
            "0001_a.sql": "ALTER TABLE not_made_yet ADD COLUMN x int;",
            "0002_b.sql": "CREATE TABLE never (id int);",
        },
    )
    report = await migrations.apply(connect, tmp_path, listed)
    assert report == Report(recorded=("0001_a.sql", "0002_b.sql"), fresh=True)
    assert await _sql(connect, "SELECT to_regclass('never') AS t") == [(None,)]
    rows = await _sql(connect, "SELECT seconds FROM tuvl_system_migrations")
    assert [r["seconds"] for r in rows] == [None, None]

    # the first start creates the current tables; a later release brings a new file
    await _engine_started(connect)
    listed = _write(tmp_path, {"0003_c.sql": "CREATE TABLE later (id int);"})
    assert await migrations.apply(connect, tmp_path, listed) == Report(applied=("0003_c.sql",))
    assert await _recorded(connect) == ["0001_a.sql", "0002_b.sql", "0003_c.sql"]


async def test_a_new_enum_value_is_usable_after_a_commit_in_the_same_file(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(
        connect,
        "CREATE TYPE po_status AS ENUM ('draft')",
        "CREATE TABLE po (id int, status po_status); INSERT INTO po VALUES (1, 'draft')",
    )
    add = "ALTER TYPE po_status ADD VALUE IF NOT EXISTS 'approved';\n"
    use = "UPDATE po SET status = 'approved' WHERE id = 1;\n"
    listed = _write(tmp_path, {"0001_approved.sql": add + use})
    with pytest.raises(MigrationError) as failed:
        await migrations.apply(connect, tmp_path, listed)
    assert failed.value.code == "migration_failed" and failed.value.sqlstate == "55P04"
    assert failed.value.message.startswith("0001_approved.sql")
    assert (
        "unsafe use of new value" in failed.value.message and "UPDATE" not in failed.value.message
    )
    labels = "SELECT enumlabel FROM pg_enum JOIN pg_type t ON t.oid = enumtypid WHERE typname = 'po_status'"
    assert [r[0] for r in await _sql(connect, labels)] == ["draft"]
    assert await _recorded(connect) == []

    listed = _write(tmp_path, {"0001_approved.sql": add + "COMMIT;\n" + use})
    assert await migrations.apply(connect, tmp_path, listed) == Report(
        applied=("0001_approved.sql",)
    )
    assert await _sql(connect, "SELECT status::text FROM po") == [("approved",)]


async def test_a_do_block_applies_and_a_failing_file_leaves_no_change_and_no_record(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect, "CREATE TABLE t (id int PRIMARY KEY)")
    listed = _write(
        tmp_path,
        {
            "0001_do.sql": """\
                DO $$
                BEGIN
                  IF NOT EXISTS (SELECT 1 FROM t WHERE id = 1) THEN
                    INSERT INTO t VALUES (1);
                  END IF;
                END $$;
                """,
            "0002_fails.sql": "INSERT INTO t VALUES (2);\nINSERT INTO t VALUES (1);\n",
        },
    )
    with pytest.raises(MigrationError) as failed:
        await migrations.apply(connect, tmp_path, listed)
    error = failed.value
    assert (error.code, error.name, error.sqlstate) == (
        "migration_failed",
        "0002_fails.sql",
        "23505",
    )
    assert error.applied == ("0001_do.sql",)
    assert "Key (id)" not in error.message  # DETAIL holds row values
    assert [r["id"] for r in await _sql(connect, "SELECT id FROM t ORDER BY id")] == [1]
    assert await _recorded(connect) == ["0001_do.sql"]


async def test_a_failure_names_the_file_and_its_line(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect, "CREATE TABLE t (id int)")
    listed = _write(tmp_path, {"0001_typo.sql": "SELECT 1;\n\nSELECT missing FROM t;\n"})
    with pytest.raises(MigrationError) as failed:
        await migrations.apply(connect, tmp_path, listed)
    assert failed.value.message == '0001_typo.sql line 3: column "missing" does not exist'


async def test_a_file_that_leaves_a_transaction_open_is_rolled_back(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect)
    listed = _write(tmp_path, {"0001_open.sql": "BEGIN;\nCREATE TABLE half (id int);\n"})
    with pytest.raises(MigrationError) as failed:
        await migrations.apply(connect, tmp_path, listed)
    assert (failed.value.code, failed.value.name) == (
        "migration_open_transaction",
        "0001_open.sql",
    )
    assert await _sql(connect, "SELECT to_regclass('half') AS t") == [(None,)]
    assert await _recorded(connect) == []


async def test_a_changed_file_and_an_out_of_order_name_are_refused(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect)
    listed = _write(tmp_path, {"0002_b.sql": "CREATE TABLE b (id int);"})
    await migrations.apply(connect, tmp_path, listed)

    changed = _write(tmp_path, {"0002_b.sql": "CREATE TABLE b (id bigint);"})
    with pytest.raises(MigrationError) as refused:
        await migrations.apply(connect, tmp_path, changed)
    assert (refused.value.code, refused.value.name) == ("migration_changed", "0002_b.sql")

    late = _write(
        tmp_path,
        {"0002_b.sql": "CREATE TABLE b (id int);", "0001_a.sql": "CREATE TABLE a (id int);"},
    )
    with pytest.raises(MigrationError) as refused:
        await migrations.apply(connect, tmp_path, late)
    assert (refused.value.code, refused.value.name) == ("migration_out_of_order", "0001_a.sql")
    assert await _sql(connect, "SELECT to_regclass('a') AS t") == [(None,)]


async def test_mark_applied_then_apply_runs_only_the_later_files(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    # a database moved under the runner: its first two files were applied by hand
    await _engine_started(connect, "CREATE TABLE moved (id int, note text)")
    listed = _write(
        tmp_path,
        {
            "0001_moved.sql": "CREATE TABLE moved (id int);",
            "0002_note.sql": "ALTER TABLE moved ADD COLUMN note text;",
            "0003_extra.sql": "ALTER TABLE moved ADD COLUMN extra int;",
        },
    )
    dry = await migrations.mark_applied(connect, listed, through="0002_note.sql", dry_run=True)
    assert dry == Report(recorded=("0001_moved.sql", "0002_note.sql"), dry_run=True)
    assert await _sql(connect, "SELECT to_regclass('tuvl_system_migrations') AS t") == [(None,)]

    marked = await migrations.mark_applied(connect, listed, through="0002_note.sql")
    assert marked == Report(recorded=("0001_moved.sql", "0002_note.sql"))
    assert await migrations.mark_applied(connect, listed, through="0002_note.sql") == Report()
    assert await migrations.apply(connect, tmp_path, listed) == Report(applied=("0003_extra.sql",))
    with pytest.raises(MigrationError) as unknown:
        await migrations.mark_applied(connect, listed, through="0004_none.sql")
    assert unknown.value.code == "migration_unknown"


async def test_two_runners_at_once_apply_each_file_once(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect, "CREATE TABLE hits (n int)")
    listed = _write(
        tmp_path,
        {
            "0001_slow.sql": "INSERT INTO hits VALUES (1);\nSELECT pg_sleep(0.5);",
            "0002_more.sql": "INSERT INTO hits VALUES (2);",
        },
    )
    first, second = await asyncio.gather(
        migrations.apply(connect, tmp_path, listed), migrations.apply(connect, tmp_path, listed)
    )
    assert sorted([first.applied, second.applied]) == [(), ("0001_slow.sql", "0002_more.sql")]
    assert [r["n"] for r in await _sql(connect, "SELECT n FROM hits ORDER BY n")] == [1, 2]


async def test_a_runner_gives_up_when_the_lock_stays_taken(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect)
    listed = _write(tmp_path, {"0001_a.sql": "CREATE TABLE a (id int);"})
    holder = await connect()
    try:
        await holder.execute("SELECT pg_advisory_lock($1)", migrations.LOCK_KEY)
        with pytest.raises(MigrationError) as busy:
            await migrations.apply(connect, tmp_path, listed, lock_seconds=0.3)
        assert busy.value.code == "migration_lock_timeout"
    finally:
        await holder.close()
    assert await migrations.apply(connect, tmp_path, listed) == Report(applied=("0001_a.sql",))


async def test_a_dry_run_changes_nothing(tmp_path: Path, connect: migrations.Connect) -> None:
    listed = _write(tmp_path, {"0001_a.sql": "CREATE TABLE a (id int);"})
    fresh = await migrations.apply(connect, tmp_path, listed, dry_run=True)
    assert fresh == Report(recorded=("0001_a.sql",), fresh=True, dry_run=True)
    await _engine_started(connect)
    started = await migrations.apply(connect, tmp_path, listed, dry_run=True)
    assert started == Report(applied=("0001_a.sql",), dry_run=True)
    tables = "SELECT to_regclass('a') AS a, to_regclass('tuvl_system_migrations') AS m"
    assert await _sql(connect, tables) == [(None, None)]


async def test_every_pending_file_is_checked_before_the_first_runs(
    tmp_path: Path, connect: migrations.Connect
) -> None:
    await _engine_started(connect)
    listed = _write(tmp_path, {"0001_a.sql": "CREATE TABLE a (id int);", "0002_b.sql": "SELECT 1;"})
    (tmp_path / "0002_b.sql").write_text("DROP TABLE a;")
    with pytest.raises(MigrationError) as mismatch:
        await migrations.apply(connect, tmp_path, listed)
    assert (mismatch.value.code, mismatch.value.name) == ("migration_mismatch", "0002_b.sql")
    assert await _sql(connect, "SELECT to_regclass('a') AS t") == [(None,)]


def test_names_and_the_listing_order_are_checked(tmp_path: Path) -> None:
    for bad in ("0001 a.sql", "0001'a.sql", ".hidden.sql", "0001_ä.sql", "0001_a.txt"):
        with pytest.raises(MigrationError) as refused:
            migrations.check_name(bad)
        assert refused.value.code == "bad_migration_name"
    migrations.check_name("2026-12-10_multi-po.templates.sql")

    _write(tmp_path, dict.fromkeys(("a.sql", "_c.sql", "B.sql", "-d.sql"), "SELECT 1;"))
    (tmp_path / "README.md").write_text("notes")
    (tmp_path / ".editor.sql").write_text("SELECT 1;")
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "0000.sql").write_text("SELECT 1;")
    assert [e["name"] for e in migrations.listing(tmp_path)] == [
        "-d.sql",
        "B.sql",
        "_c.sql",
        "a.sql",
    ]

    digest = "0" * 64
    for listed in (
        [{"name": "b.sql", "sha256": digest}, {"name": "a.sql", "sha256": digest}],
        [{"name": "a.sql", "sha256": digest}, {"name": "a.sql", "sha256": digest}],
        [{"name": "a.sql", "sha256": "not-a-digest"}],
    ):
        with pytest.raises(MigrationError) as refused:
            migrations.plan(listed, {})
        assert refused.value.code == "bad_migration_list"
