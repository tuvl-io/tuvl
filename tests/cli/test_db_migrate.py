"""``tuvl db migrate``: a project's or a bundle's migrations, applied to the primary datasource."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy.engine import make_url
from typer.testing import CliRunner

from tests.bundle import runtime_project, vector
from tuvl.bundle import crypto

PG_URL = os.environ.get(
    "TUVL_TEST_PG_URL", "postgresql+asyncpg://tuvl:tuvl@localhost:5432/tuvl_test"
)
DATASOURCE = """\
kind: DataSource
version: v1
metadata: { name: main, primary: true }
spec:
  type: postgresql
  driver: asyncpg
  connection:
    host: ${POSTGRES_HOST}
    port: ${POSTGRES_PORT}
    database: ${POSTGRES_DB}
    username: ${POSTGRES_USER}
    password: ${POSTGRES_PASSWORD}
  pooling: { min_size: 1, max_size: 2, command_timeout: 1 }
"""


def _plain(output: str) -> str:
    return " ".join(re.sub(r"\x1b\[[0-9;]*m|[│╭╮╰╯─]", "", output).split())


def _dsn(database: str | None = None) -> str:
    url = make_url(PG_URL).set(drivername="postgresql")
    if database:
        url = url.set(database=database)
    return url.render_as_string(hide_password=False)


@pytest.fixture
async def database() -> AsyncIterator[str]:
    try:
        admin = await asyncpg.connect(_dsn(), timeout=2)
    except (OSError, asyncpg.PostgresError):
        pytest.skip("Postgres not available at TUVL_TEST_PG_URL")
    name = f"{make_url(PG_URL).database}_mig_{uuid.uuid4().hex[:8]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


def _env_file(tmp_path: Path, database: str) -> Path:
    from tuvl.core.auth.keys import generate_private_key_hex

    url = make_url(PG_URL)
    values = {
        "POSTGRES_HOST": url.host or "localhost",
        "POSTGRES_PORT": str(url.port or 5432),
        "POSTGRES_DB": database,
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "APP_TOKEN": "app-token-value-123",
        "TUVL_SIGNING_KEY": generate_private_key_hex(),
    }
    path = tmp_path / "prod.env"
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    return path


def _migrate(tmp_path: Path, *args: str) -> tuple[int, str]:
    """``tuvl db migrate`` in a process of its own, configured by its options and env file only."""
    scratch = tmp_path / "tmp"
    scratch.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "POSTGRES_"))}
    env |= {
        "TMPDIR": str(scratch),
        "TUVL_BUNDLE_DECRYPT_KEY": crypto.b64e(vector.RECIPIENT_PRIVATE),
    }
    done = subprocess.run(
        [sys.executable, "-c", "from tuvl.cli import app; app()", "db", "migrate", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert not list(scratch.glob("tuvl-bundle-*")), "an extracted bundle was left behind"
    return done.returncode, _plain(done.stdout + done.stderr)


async def _names(conn: asyncpg.Connection) -> list[str]:
    rows = await conn.fetch("SELECT name FROM tuvl_system_migrations ORDER BY name")
    return [r["name"] for r in rows]


def test_db_migrate_checks_its_flags(tmp_path: Path) -> None:
    from tuvl.cli import app

    bundle = tmp_path / "app.tuvlpkg"
    bundle.write_bytes(b"")
    runner = CliRunner()
    both = runner.invoke(app, ["db", "migrate", "--bundle", str(bundle), "-d", str(tmp_path)])
    assert both.exit_code != 0 and "exclude each other" in _plain(both.output)
    stray = runner.invoke(app, ["db", "migrate", "--decrypt-key", "x"])
    assert stray.exit_code != 0 and "need --bundle" in _plain(stray.output)
    no_key = runner.invoke(
        app, ["db", "migrate", "--bundle", str(bundle)], env={"TUVL_BUNDLE_VERIFY_KEY": ""}
    )
    assert no_key.exit_code == 2 and "verify-key" in _plain(no_key.output)


async def test_db_migrate_on_a_project_directory(tmp_path: Path, database: str) -> None:
    project = tmp_path / "app"
    (project / "datasources").mkdir(parents=True)
    (project / "datasources" / "postgres.yaml").write_text(DATASOURCE)
    options = ["-d", str(project), "--env-file", str(_env_file(tmp_path, database))]
    code, out = _migrate(tmp_path, *options)
    assert code == 0 and "nothing to apply" in out, out

    conn = await asyncpg.connect(_dsn(database))
    try:
        await conn.execute("CREATE TABLE tuvl_system_runs (id int); CREATE TABLE a (id int)")
        (project / "migrations").mkdir()
        for name, text in {
            "0001_a.sql": "CREATE TABLE a (id int);",  # applied by hand before
            "0002_b.sql": "SELECT pg_sleep(1.5);\nCREATE TABLE b (id int);",  # outlasts command_timeout
            "0003_bad.sql": "ALTER TABLE nope ADD COLUMN x int;",
        }.items():
            (project / "migrations" / name).write_text(text)

        code, out = _migrate(tmp_path, *options, "--mark-applied", "0001_a.sql")
        assert code == 0 and "Recorded 1 migration(s) as applied without running them" in out, out
        code, out = _migrate(tmp_path, *options)
        assert code == 1, out
        assert 'migration_failed: 0003_bad.sql: relation "nope" does not exist' in out
        assert "Applied before it stopped, and kept: 0002_b.sql" in out
        assert await _names(conn) == ["0001_a.sql", "0002_b.sql"]
    finally:
        await conn.close()


async def test_db_migrate_applies_a_bundles_migrations(tmp_path: Path, database: str) -> None:
    root = runtime_project.write(tmp_path / "src")
    (root / "migrations").mkdir()
    (root / "migrations" / "0001_note.sql").write_text(
        "ALTER TABLE bundle_applicants ADD COLUMN IF NOT EXISTS note text;\n"
    )
    (root / "migrations" / "0002_fill.sql").write_text(
        "UPDATE bundle_applicants SET note = 'moved' WHERE note IS NULL;\n"
    )
    bundle = runtime_project.bundle(root, tmp_path / "screening.tuvlpkg")
    options = [
        "--bundle",
        str(bundle),
        "--verify-key",
        crypto.b64e(crypto.sign_public(vector.SIGN_SEED)),
    ]
    options += ["--env-file", str(_env_file(tmp_path, database))]

    conn = await asyncpg.connect(_dsn(database))
    try:
        # the release before served this database: its tables, without the new column
        await conn.execute(
            "CREATE TABLE tuvl_system_runs (id int);"
            "CREATE TABLE bundle_applicants (id uuid PRIMARY KEY, name text, ssn text);"
            "INSERT INTO bundle_applicants VALUES (gen_random_uuid(), 'Ada', 'x')"
        )
        code, out = _migrate(tmp_path, *options, "--dry-run")
        assert code == 0 and "Would apply 2 migration(s): 0001_note.sql 0002_fill.sql" in out, out
        assert await conn.fetchval("SELECT to_regclass('tuvl_system_migrations')") is None

        code, out = _migrate(tmp_path, *options)
        assert code == 0 and "Applied 2 migration(s): 0001_note.sql 0002_fill.sql" in out, out
        assert await conn.fetchval("SELECT note FROM bundle_applicants") == "moved"
        code, out = _migrate(tmp_path, *options)
        assert code == 0 and "The database is current: all 2 migration(s) are applied" in out, out
        assert await _names(conn) == ["0001_note.sql", "0002_fill.sql"]
    finally:
        await conn.close()
