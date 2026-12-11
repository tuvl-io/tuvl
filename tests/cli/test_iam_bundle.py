"""``tuvl iam --bundle`` and ``tuvl.bundle.iam``: the administrator of an app that is a bundle."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel
from typer.testing import CliRunner

from tests.bundle import runtime_project, vector
from tests.cli.test_db_migrate import PG_URL, _dsn, _env_file, _plain
from tuvl.bundle import BundleError, crypto, tasks
from tuvl.bundle import iam as bundle_iam
from tuvl.bundle.runtime import BundleRuntime
from tuvl.core.auth import iam_service
from tuvl.core.auth.crypto import verify_password
from tuvl.core.auth.models import (
    IAMLoginAttempt,
    IAMPasswordToken,
    IAMRevokedToken,
    IAMRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMUser,
    IAMUserRole,
)

IAM_TABLES = [
    m.__table__  # type: ignore[attr-defined]
    for m in (
        IAMUser,
        IAMRole,
        IAMUserRole,
        IAMRoleScope,
        IAMPasswordToken,
        IAMSessionEnd,
        IAMRevokedToken,
        IAMLoginAttempt,
    )
]
EMAIL = "first.admin@example.com"
FIRST = "first-password-1234"
SECOND = "second-password-5678"
VERIFY = crypto.b64e(crypto.sign_public(vector.SIGN_SEED))


@pytest.fixture
async def database() -> AsyncIterator[str]:
    try:
        admin = await asyncpg.connect(_dsn(), timeout=2)
    except (OSError, asyncpg.PostgresError):
        pytest.skip("Postgres not available at TUVL_TEST_PG_URL")
    name = f"{make_url(PG_URL).database}_iam_{uuid.uuid4().hex[:8]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    engine = create_async_engine(make_url(PG_URL).set(database=name))
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all, tables=IAM_TABLES)
    await engine.dispose()
    try:
        yield name
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    return runtime_project.bundle(tmp_path / "src", tmp_path / "screening.tuvlpkg")


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    path = tmp_path / "tmp"
    path.mkdir()
    return path


def _iam(
    tmp_path: Path,
    scratch: Path,
    *args: str,
    stdin: str = "",
    env_extra: dict[str, str] | None = None,
) -> tuple[int, str]:
    """``tuvl iam`` in a process of its own, configured by its options only."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "POSTGRES_"))}
    env |= {
        "TMPDIR": str(scratch),
        "TUVL_BUNDLE_DECRYPT_KEY": crypto.b64e(vector.RECIPIENT_PRIVATE),
        **(env_extra or {}),
    }
    done = subprocess.run(
        [sys.executable, "-c", "from tuvl.cli import app; app()", "iam", *args],
        cwd=tmp_path,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert not list(scratch.glob("tuvl-bundle-*")), "an extracted bundle was left behind"
    return done.returncode, _plain(done.stdout + done.stderr)


async def _admin(database: str) -> tuple[Any, list[str]] | None:
    conn = await asyncpg.connect(_dsn(database))
    try:
        user = await conn.fetchrow("SELECT * FROM tuvl_system_iam_users WHERE email = $1", EMAIL)
        if user is None:
            return None
        roles = await conn.fetch(
            "SELECT r.name FROM tuvl_system_iam_roles r JOIN tuvl_system_iam_user_roles ur ON ur.role_id = r.id "
            "WHERE ur.user_id = $1",
            user["id"],
        )
        return user, [r["name"] for r in roles]
    finally:
        await conn.close()


async def _tables(database: str) -> list[str]:
    conn = await asyncpg.connect(_dsn(database))
    try:
        rows = await conn.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        )
        return [r["tablename"] for r in rows]
    finally:
        await conn.close()


async def test_reset_admin_on_a_bundle_with_an_env_file(
    tmp_path: Path, scratch: Path, bundle: Path, database: str
) -> None:
    options = [
        "--bundle",
        str(bundle),
        "--verify-key",
        VERIFY,
        "--env-file",
        str(_env_file(tmp_path, database)),
    ]
    tables = await _tables(database)
    code, out = _iam(tmp_path, scratch, *options, "reset-admin", EMAIL, stdin=f"{FIRST}\n{FIRST}\n")
    assert code == 0 and f"{EMAIL} is an active administrator" in out, out
    created = await _admin(database)
    assert created is not None
    user, roles = created
    assert verify_password(FIRST, user["hashed_password"])
    assert roles == ["superadmin"] and user["is_active"]
    assert FIRST not in out and "app-token-value-123" not in out
    # the deployment-mode pre-flight records itself; no model table is created
    assert set(await _tables(database)) - set(tables) <= {"tuvl_system_registry"}

    code, out = _iam(
        tmp_path, scratch, *options, "reset-admin", EMAIL, stdin=f"{SECOND}\n{SECOND}\n"
    )
    assert code == 0, out
    again = await _admin(database)
    assert again is not None
    assert verify_password(SECOND, again[0]["hashed_password"])
    assert not verify_password(FIRST, again[0]["hashed_password"])
    assert again[0]["id"] == user["id"]


async def test_other_iam_commands_work_on_a_bundle(
    tmp_path: Path, scratch: Path, bundle: Path, database: str
) -> None:
    options = [
        "--bundle",
        str(bundle),
        "--verify-key",
        VERIFY,
        "--env-file",
        str(_env_file(tmp_path, database)),
    ]
    code, out = _iam(tmp_path, scratch, *options, "reset-admin", EMAIL, stdin=f"{FIRST}\n{FIRST}\n")
    assert code == 0, out
    env = {"TUVL_IAM_EMAIL": EMAIL, "TUVL_IAM_PASSWORD": FIRST}
    code, out = _iam(tmp_path, scratch, *options, "roles", "list", env_extra=env)
    assert code == 0 and "superadmin" in out, out
    code, out = _iam(tmp_path, scratch, *options, "scopes", "list", env_extra=env)
    assert code == 1 and "does not take --bundle" in out, out


async def test_a_refused_bundle_changes_nothing(
    tmp_path: Path, scratch: Path, bundle: Path, database: str
) -> None:
    env_file = _env_file(tmp_path, database)
    stdin = f"{FIRST}\n{FIRST}\n"
    base = ["--bundle", str(bundle), "--env-file", str(env_file)]
    no_key = _iam(
        tmp_path,
        scratch,
        *base,
        "reset-admin",
        EMAIL,
        stdin=stdin,
        env_extra={"TUVL_BUNDLE_VERIFY_KEY": ""},
    )
    assert no_key[0] == 2 and "--verify-key" in no_key[1]

    wrong = crypto.b64e(crypto.sign_public(b"\x07" * 32))
    bad_signature = _iam(
        tmp_path, scratch, *base, "--verify-key", wrong, "reset-admin", EMAIL, stdin=stdin
    )
    assert bad_signature[0] == 1 and "bad_signature" in bad_signature[1], bad_signature

    lacking = tmp_path / "lacking.env"
    lacking.write_text(
        "".join(
            line
            for line in env_file.read_text().splitlines(keepends=True)
            if not line.startswith("APP_TOKEN")
        )
    )
    missing = _iam(
        tmp_path,
        scratch,
        "--bundle",
        str(bundle),
        "--verify-key",
        VERIFY,
        "--env-file",
        str(lacking),
        "reset-admin",
        EMAIL,
        stdin=stdin,
    )
    assert missing[0] == 1 and "APP_TOKEN" in missing[1], missing
    assert await _admin(database) is None


def test_the_flags_are_checked(tmp_path: Path, bundle: Path) -> None:
    from tuvl.cli import app

    runner = CliRunner()
    both = runner.invoke(
        app, ["iam", "--bundle", str(bundle), "-d", str(tmp_path), "roles", "list"]
    )
    assert both.exit_code != 0 and "exclude each other" in _plain(both.output)
    stray = runner.invoke(app, ["iam", "--decrypt-key", "x", "roles", "list"])
    assert stray.exit_code != 0 and "need --bundle" in _plain(stray.output)


@pytest.fixture
def restored_registries() -> Iterator[None]:
    """A started bundle loads its documents into process-wide registries; put them back."""
    from tuvl.core.datasources import loader, postgres

    saved = dict(loader.DATASOURCE_REGISTRY)
    primary = loader.PRIMARY_DS, postgres._PRIMARY_DS
    yield
    loader.DATASOURCE_REGISTRY.clear()
    loader.DATASOURCE_REGISTRY.update(saved)
    loader.PRIMARY_DS, postgres._PRIMARY_DS = primary


def _prepare(bundle: Path) -> Any:
    return BundleRuntime.prepare(
        bundle,
        verify_key=VERIFY,
        decrypt_key=crypto.b64e(vector.RECIPIENT_PRIVATE),
        preimport_agents=False,
    )


async def test_reset_admin_through_the_python_function_twice_in_one_process(
    tmp_path: Path, bundle: Path, database: str, restored_registries: None
) -> None:
    from tests.bundle.test_bundle_runtime import runtime_env
    from tuvl.bundle import runtime
    from tuvl.core.config import settings

    env = runtime_env(database)
    before = {n: getattr(settings, n) for n in ("tuvl_project_dir", "tuvl_role", "tuvl_env")}
    folders: list[Path] = []

    for password in (FIRST, SECOND):
        prepared = _prepare(bundle)
        folders.append(prepared.extract_dir)
        roles = await bundle_iam.reset_admin(prepared, env=env, email=EMAIL, password=password)
        assert roles == ["superadmin"]
        assert not folders[-1].exists()
        assert runtime._running is None
        assert {n: getattr(settings, n) for n in before} == before
        found = await _admin(database)
        assert found is not None and verify_password(password, found[0]["hashed_password"])


async def test_the_python_function_refuses_before_changing_anything(
    tmp_path: Path, bundle: Path, database: str, restored_registries: None
) -> None:
    from tests.bundle.test_bundle_runtime import runtime_env
    from tuvl.bundle import runtime
    from tuvl.core.config import settings

    env = runtime_env(database)
    prepared = _prepare(bundle)
    folder = prepared.extract_dir
    with pytest.raises(iam_service.ValidationError):
        await bundle_iam.reset_admin(prepared, env=env, email=EMAIL, password="short")
    assert not folder.exists() and runtime._running is None
    assert await _admin(database) is None

    lacking = {k: v for k, v in env.items() if k != "APP_TOKEN"}
    prepared = _prepare(bundle)
    folder = prepared.extract_dir
    with pytest.raises(runtime.MissingRuntimeEnvError) as raised:
        await bundle_iam.reset_admin(prepared, env=lacking, email=EMAIL, password=FIRST)
    assert "APP_TOKEN" in str(raised.value) and env["APP_TOKEN"] not in str(raised.value)
    assert not folder.exists() and runtime._running is None
    assert settings.tuvl_project_dir != str(folder)
    assert await _admin(database) is None


async def test_redis_configured_but_unreachable_refuses(
    tmp_path: Path,
    bundle: Path,
    database: str,
    restored_registries: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tuvl.core.infra.redis as redis_infra
    from tests.bundle.test_bundle_runtime import runtime_env

    monkeypatch.setattr(redis_infra, "redis_configured", lambda: True)
    prepared = _prepare(bundle)
    folder = prepared.extract_dir
    with pytest.raises(BundleError) as raised:
        await bundle_iam.reset_admin(
            prepared, env=runtime_env(database), email=EMAIL, password=FIRST
        )
    assert raised.value.code == "redis_unreachable"
    assert not folder.exists()
    assert await _admin(database) is None


async def test_a_failing_task_still_closes_everything(
    tmp_path: Path, bundle: Path, database: str, restored_registries: None
) -> None:
    from tests.bundle.test_bundle_runtime import runtime_env
    from tuvl.bundle import runtime

    prepared = _prepare(bundle)
    folder = prepared.extract_dir

    async def boom(_session: Any) -> None:
        raise RuntimeError("task failed")

    with pytest.raises(RuntimeError, match="task failed"):
        await tasks.run(prepared, env=runtime_env(database), task=boom)
    assert not folder.exists() and runtime._running is None


async def test_a_task_runs_on_the_database_the_host_resources_name(
    bundle: Path, database: str, restored_registries: None
) -> None:
    from tests.bundle.test_bundle_runtime import _admin_connection, runtime_env

    other = f"{database}_host"
    admin = await _admin_connection()
    await admin.execute(f'CREATE DATABASE "{other}"')
    try:
        real = runtime_env(database)
        resources = {
            "datasources": {
                "main": {
                    "connection": {
                        "host": real["POSTGRES_HOST"],
                        "port": int(real["POSTGRES_PORT"]),
                        "database": other,
                        "username": real["POSTGRES_USER"],
                        "password": "${HOST_DB_PASSWORD}",
                    }
                }
            }
        }
        env = {k: v for k, v in real.items() if not k.startswith("POSTGRES_")}
        env["HOST_DB_PASSWORD"] = real["POSTGRES_PASSWORD"]
        seen: list[str] = []

        async def current(session: Any) -> None:
            seen.append((await session.exec(text("SELECT current_database()"))).scalar_one())

        await tasks.run(_prepare(bundle), env=env, task=current, resources=resources)
        assert seen == [other]

        seen.clear()
        await tasks.run(_prepare(bundle), env=runtime_env(database), task=current)
        assert seen == [database]
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{other}" WITH (FORCE)')
        await admin.close()
