"""``BundleRuntime``: a pure prepare, an explicit environment at start, the executor seam, teardown."""

from __future__ import annotations

import asyncio
import os
import re
import socket
import stat
import subprocess
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from typer.testing import CliRunner

from tests.bundle import runtime_project, vector
from tuvl.bundle import BundleError, collector, crypto, packer
from tuvl.bundle.runtime import (
    BundleRuntime,
    BundleRuntimeError,
    BundleVersionError,
    MissingRuntimeEnvError,
    check_engine_version,
)
from tuvl.runtime.code_executor import (
    CodeInvocation,
    CodeResult,
    InProcessCodeExecutor,
    LocalCall,
)

VERIFY = crypto.sign_public(vector.SIGN_SEED)
DECRYPT = vector.RECIPIENT_PRIVATE
APP_SECRETS = ("APP_TOKEN", "POSTGRES_PASSWORD", "TUVL_SIGNING_KEY", "POSTGRES_HOST")
PG_URL = os.environ.get(
    "TUVL_TEST_PG_URL", "postgresql+asyncpg://tuvl:tuvl@localhost:5432/tuvl_test"
)


@pytest.fixture
def bundle_file(tmp_path: Path) -> Path:
    return runtime_project.bundle(tmp_path / "src", tmp_path / "screening.tuvlpkg")


@pytest.fixture
def prepared(bundle_file: Path) -> Iterator[Any]:
    bundle = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
    yield bundle
    bundle.cleanup()


def runtime_env(database: str | None = None, **extra: str) -> dict[str, str]:
    from tuvl.core.auth.keys import generate_private_key_hex

    url = urlsplit(PG_URL.replace("postgresql+asyncpg", "postgresql"))
    return {
        "POSTGRES_HOST": url.hostname or "localhost",
        "POSTGRES_PORT": str(url.port or 5432),
        "POSTGRES_DB": database or url.path.lstrip("/"),
        "POSTGRES_USER": url.username or "",
        "POSTGRES_PASSWORD": url.password or "",
        "APP_TOKEN": "app-token-value-123",
        "TUVL_SIGNING_KEY": generate_private_key_hex(),
        "TUVL_TELEMETRY_ENABLED": "false",
        "TUVL_SCHEDULER_ENABLED": "false",
        **extra,
    }


async def _admin_connection() -> Any:
    import asyncpg

    url = urlsplit(PG_URL.replace("postgresql+asyncpg", "postgresql"))
    return await asyncpg.connect(
        host=url.hostname,
        port=url.port,
        user=url.username,
        password=url.password,
        database=url.path.lstrip("/"),
        timeout=2,
    )


@pytest.fixture
async def own_database() -> Any:
    """A database of this test's own: a full boot creates every system table and must not leave
    them in the shared test database."""
    import uuid

    try:
        conn = await _admin_connection()
    except Exception:
        pytest.skip("Postgres not available at TUVL_TEST_PG_URL")
    name = f"tuvl_bundle_{uuid.uuid4().hex[:12]}"
    try:
        await conn.execute(f'CREATE DATABASE "{name}"')
    except Exception as exc:
        await conn.close()
        pytest.skip(f"cannot create a database: {type(exc).__name__}")
    try:
        yield name
    finally:
        await conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await conn.close()


# ── phase 1: prepare is pure ─────────────────────────────────────────────────


class _SpyEnviron(dict[str, str]):
    def __init__(self, base: Mapping[str, str]) -> None:
        super().__init__(base)
        self.read: set[str] = set()

    def __getitem__(self, key: str) -> str:
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        self.read.add(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        self.read.add(str(key))
        return super().__contains__(key)


def _forbid(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("prepare() must not open a connection")


def test_prepare_reads_no_secret_and_opens_nothing(
    bundle_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncpg
    import redis.asyncio
    import sqlalchemy.ext.asyncio

    import tuvl.core.app
    import tuvl.core.datasources.postgres
    import tuvl.core.infra.redis  # noqa: F401 — imported before the patches bind

    spy = _SpyEnviron({**os.environ, **dict.fromkeys(APP_SECRETS, "decoy")})
    monkeypatch.setattr(os, "environ", spy)
    monkeypatch.setattr(socket, "create_connection", _forbid)
    monkeypatch.setattr(socket.socket, "connect", _forbid)
    monkeypatch.setattr(asyncpg, "create_pool", _forbid)
    monkeypatch.setattr(asyncpg, "connect", _forbid)
    monkeypatch.setattr(redis.asyncio, "from_url", _forbid)
    monkeypatch.setattr(sqlalchemy.ext.asyncio, "create_async_engine", _forbid)

    bundle = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
    try:
        assert not spy.read & set(APP_SECRETS)
        root = bundle.extract_dir
        assert stat.S_IMODE(root.stat().st_mode) == 0o700
        agent_file = root / "agents" / "score_applicant.py"
        assert stat.S_IMODE(agent_file.stat().st_mode) == 0o444
        assert stat.S_IMODE((root / "agents").stat().st_mode) == 0o555
        assert set(bundle.agents) == {"score_applicant", "label_score"}
        assert sys.modules["agents.score_applicant"].__file__ == str(agent_file)
        assert "screen" in bundle.workflows
        connection = next(d for rel, d in bundle.documents if rel == "datasources/postgres.yaml")[
            "spec"
        ]["connection"]
        assert connection["password"] == "${POSTGRES_PASSWORD}"
        names = {v["name"] for v in bundle.declared_env_vars if v["required"]}
        assert {"APP_TOKEN", "POSTGRES_PASSWORD"} <= names
    finally:
        bundle.cleanup()
    assert not root.exists()
    assert "agents.score_applicant" not in sys.modules


def test_the_agents_of_two_bundles_do_not_mix(bundle_file: Path, tmp_path: Path) -> None:
    from tuvl.runtime.code import AGENT_REGISTRY

    first = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
    first.cleanup()
    second = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
    try:
        assert second.agents["score_applicant"] is not first.agents["score_applicant"]
        assert "score_applicant" not in AGENT_REGISTRY
    finally:
        second.cleanup()


# ── fail-closed gates ────────────────────────────────────────────────────────


def test_no_verify_key_fails_before_reading(tmp_path: Path) -> None:
    with pytest.raises(BundleError) as caught:
        BundleRuntime.prepare(tmp_path / "missing.tuvlpkg", verify_key=None)
    assert caught.value.code == "verify_key_missing"


def test_an_encrypted_bundle_needs_its_key(bundle_file: Path) -> None:
    with pytest.raises(BundleError) as caught:
        BundleRuntime.prepare(bundle_file, verify_key=VERIFY)
    assert caught.value.code == "decrypt_key_missing"


@pytest.mark.parametrize(
    ("verify", "decrypt", "code"),
    [
        (crypto.generate_sign_keypair()[1], DECRYPT, "bad_signature"),
        (VERIFY, crypto.generate_encrypt_keypair()[0], "decrypt_failed"),
    ],
    ids=["wrong-verify-key", "wrong-decrypt-key"],
)
def test_wrong_keys_fail_before_extraction_or_import(
    bundle_file: Path, tmp_path: Path, verify: bytes, decrypt: bytes, code: str
) -> None:
    dest = tmp_path / "out"
    dest.mkdir(mode=0o700)
    with pytest.raises(BundleError) as caught:
        BundleRuntime.prepare(bundle_file, verify_key=verify, decrypt_key=decrypt, extract_dir=dest)
    assert caught.value.code == code
    assert list(dest.iterdir()) == [] and "agents.score_applicant" not in sys.modules


def test_a_tampered_bundle_fails_before_extraction(bundle_file: Path, tmp_path: Path) -> None:
    data = bytearray(bundle_file.read_bytes())
    data[3000] ^= 1
    bundle_file.write_bytes(bytes(data))
    dest = tmp_path / "out"
    with pytest.raises(BundleError):
        BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT, extract_dir=dest)
    assert not dest.exists() or list(dest.iterdir()) == []


def test_an_extract_dir_others_can_read_is_refused(bundle_file: Path, tmp_path: Path) -> None:
    dest = tmp_path / "shared"
    dest.mkdir(mode=0o755)
    dest.chmod(0o755)
    with pytest.raises(BundleError, match="0700"):
        BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT, extract_dir=dest)


def test_without_owner_ids_a_given_extract_dir_is_still_checked(
    bundle_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.bundle.runtime import _private_dir

    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    shared.chmod(0o755)
    assert _private_dir(shared) == (shared, False)
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("x")
    (tmp_path / "file").write_text("x")
    for bad, reason in (("full", "not empty"), ("file", "not a directory")):
        with pytest.raises(BundleError, match=reason):
            _private_dir(tmp_path / bad)
    if hasattr(os, "symlink"):
        (tmp_path / "link").symlink_to(shared, target_is_directory=True)
        with pytest.raises(BundleError, match="symlink"):
            _private_dir(tmp_path / "link")
    bundle = BundleRuntime.prepare(
        bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT, extract_dir=shared
    )
    bundle.cleanup()
    assert (shared / "workflows" / "screen.yaml").exists()


def test_an_agent_reads_its_bundled_files_through_file(tmp_path: Path) -> None:
    src = runtime_project.write(tmp_path / "src")
    (src / "agents" / "_fonts").mkdir()
    (src / "agents" / "_fonts" / "a.ttf").write_bytes(b"\x00\x01 font")
    (src / "agents" / "_templates").mkdir()
    (src / "agents" / "_templates" / "t.json").write_text('{"title": "PO"}')
    (src / "agents" / "notes.txt").write_text("notes")
    (src / "agents" / "reader.py").write_text(
        "from pathlib import Path\n"
        "from tuvl import agent\n\n"
        "HERE = Path(__file__).parent\n\n\n"
        '@agent("reader")\n'
        "async def reader(inp, ctx):\n"
        '    names = ["_fonts/a.ttf", "_templates/t.json", "notes.txt"]\n'
        "    return {n: (HERE / n).read_bytes() for n in names}\n"
    )
    path = tmp_path / "res.tuvlpkg"
    packed = packer.pack(
        collector.collect(src),
        project=collector.project_info(src),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=None,
    )
    path.write_bytes(packed.data)
    bundle = BundleRuntime.prepare(path, verify_key=VERIFY)
    try:
        assert set(bundle.manifest["file_hashes"]) >= {
            "agents/_fonts/a.ttf",
            "agents/_templates/t.json",
            "agents/notes.txt",
        }
        module = sys.modules["agents.reader"]
        assert Path(module.__file__).parent == bundle.extract_dir / "agents"
        found = asyncio.run(bundle.agents["reader"](None, None))
        assert found == {
            "_fonts/a.ttf": b"\x00\x01 font",
            "_templates/t.json": b'{"title": "PO"}',
            "notes.txt": b"notes",
        }
    finally:
        bundle.cleanup()


def test_a_given_extract_dir_is_left_to_the_caller(bundle_file: Path, tmp_path: Path) -> None:
    dest = tmp_path / "mine"
    bundle = BundleRuntime.prepare(
        bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT, extract_dir=dest
    )
    bundle.cleanup()
    assert (dest / "workflows" / "screen.yaml").exists()


@pytest.mark.parametrize(
    ("required", "strict"), [("3.0.0", False), ("1.9.0", False), ("2.99.0", True)]
)
def test_an_incompatible_engine_version_is_refused(required: str, strict: bool) -> None:
    with pytest.raises(BundleVersionError):
        check_engine_version(required, "2.1.1", strict=strict)


def test_an_older_bundle_runs_on_a_newer_engine() -> None:
    check_engine_version("2.0.3", "2.1.1", strict=True)
    check_engine_version("2.99.0", "2.1.1", strict=False)


def test_a_bundle_for_another_major_version_is_refused(tmp_path: Path) -> None:
    path = runtime_project.bundle(tmp_path / "src", tmp_path / "b.tuvlpkg", tuvl_version="3.0.0")
    with pytest.raises(BundleVersionError):
        BundleRuntime.prepare(path, verify_key=VERIFY, decrypt_key=DECRYPT)


def test_missing_variables_are_named_without_values(prepared: Any) -> None:
    env = runtime_env()
    del env["APP_TOKEN"], env["TUVL_SIGNING_KEY"]
    with pytest.raises(MissingRuntimeEnvError) as caught:
        prepared.start(env=env)
    assert caught.value.missing_vars == ["APP_TOKEN", "TUVL_SIGNING_KEY"]
    assert env["POSTGRES_PASSWORD"] not in str(caught.value) or not env["POSTGRES_PASSWORD"]


# ── phase 2: the explicit environment ────────────────────────────────────────


async def test_start_reads_only_the_given_environment(
    prepared: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.core.config import settings
    from tuvl.core.engine.templating import expand_env

    monkeypatch.setenv("APP_TOKEN", "decoy-from-os-environ")
    monkeypatch.setenv("TUVL_ROLE", "worker")
    before = dict(os.environ)
    project_before = settings.tuvl_project_dir
    running = prepared.start(env=runtime_env(), role="api")
    try:
        assert expand_env("${APP_TOKEN}") == "app-token-value-123"
        assert settings.tuvl_role == "api" and not settings.tuvl_dev_mode
        assert settings.tuvl_project_dir == str(prepared.extract_dir)
        assert running.context.resolve("x-${APP_TOKEN}") == "x-app-token-value-123"
        assert dict(os.environ) == before
        with pytest.raises(BundleRuntimeError):
            prepared.start(env=runtime_env())
    finally:
        await running.close()
    assert expand_env("${APP_TOKEN}") == "decoy-from-os-environ"
    assert settings.tuvl_project_dir == project_before
    assert not prepared.extract_dir.exists()


async def test_the_redis_key_prefix_is_the_one_given_at_start(prepared: Any) -> None:
    from tuvl.core.config import settings
    from tuvl.core.infra.redis import redis_key

    assert redis_key("blacklist:", "j") == "tuvl:blacklist:j"
    running = prepared.start(env=runtime_env(TUVL_REDIS_KEY_PREFIX="acme:tuvl:"))
    try:
        assert settings.tuvl_redis_key_prefix == "acme:tuvl:"
        assert redis_key("blacklist:", "j") == "acme:tuvl:blacklist:j"
    finally:
        await running.close()
    assert redis_key("blacklist:", "j") == "tuvl:blacklist:j"


async def test_a_bad_redis_key_prefix_stops_the_start_naming_it_without_the_value(
    prepared: Any,
) -> None:
    with pytest.raises(BundleError) as caught:
        prepared.start(env=runtime_env(TUVL_REDIS_KEY_PREFIX="no-colon-secret"))
    assert "TUVL_REDIS_KEY_PREFIX" in str(caught.value)
    assert "no-colon-secret" not in str(caught.value)


async def test_a_bundle_does_not_see_the_cached_oidc_rsa_key(
    bundle_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from tuvl.core.oidc import keys

    def pem() -> str:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        return key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()

    cached = keys.RSAKey(
        rsa.generate_private_key(public_exponent=65537, key_size=2048), ephemeral=True
    )
    original = keys.swap_rsa_key(cached)
    try:
        first = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
        running = first.start(env=runtime_env(TUVL_OIDC_RSA_KEY=pem()))
        try:
            assert keys._key is None
            assert keys.get_rsa_key().kid != cached.kid
        finally:
            await running.close()
        assert keys.get_rsa_key() is cached

        second = BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT)
        seen: list[Any] = []

        def failing(*_a: Any, **_k: Any) -> Any:
            seen.append(keys._key)
            raise RuntimeError("app failed")

        monkeypatch.setattr("tuvl.core.app.create_app", failing)
        with pytest.raises(RuntimeError, match="app failed"):
            second.start(env=runtime_env())
        second.cleanup()
        assert seen == [None] and keys.get_rsa_key() is cached
    finally:
        keys.swap_rsa_key(original)


async def test_no_dev_routes_in_a_bundle_app(prepared: Any) -> None:
    running = prepared.start(env=runtime_env())
    try:
        paths = {getattr(r, "path", "") for r in running.asgi_app.routes}
        assert not [p for p in paths if p.startswith(("/dev", "/insight", "/api/insight"))]
    finally:
        await running.close()


def test_secret_values_are_redacted_from_logs(prepared: Any) -> None:
    from tuvl.core import env as runtime_env_module
    from tuvl.core.logger import redact_secrets

    env = runtime_env()
    runtime_env_module.install(env, secret_names=prepared.secret_names(env))
    try:
        event = redact_secrets(None, "info", {"event": f"token is {env['APP_TOKEN']}"})
        assert event["event"] == "token is *****"
    finally:
        runtime_env_module.uninstall()


# ── the executor seam ────────────────────────────────────────────────────────


class RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[CodeInvocation] = []

    async def invoke(self, call: CodeInvocation) -> CodeResult:
        self.calls.append(call)
        if call.agent_id == "score_applicant":
            return CodeResult({"score": 42}, "default", 1.0)
        return CodeResult({"label": f"scored {call.inputs['score']}"}, "default", 1.0)


async def _post(app: Any, body: dict[str, Any]) -> httpx.Response:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
            return await client.post("/api/screen", json=body)


async def test_a_custom_executor_runs_behind_the_contract(prepared: Any, own_database: str) -> None:
    executor = RecordingExecutor()
    running = prepared.start(env=runtime_env(own_database), code_executor=executor)
    try:
        response = await _post(running.asgi_app, {"name": "Ada", "ssn": "123-45-6789"})
    finally:
        await running.close()
    assert response.status_code == 200, response.text
    assert response.json()["label"] == "scored 42"
    first, second = executor.calls
    assert isinstance(first, CodeInvocation) and first.local is None
    assert (first.module, first.function) == ("agents.score_applicant", "score_applicant")
    assert first.inputs == {"name": "Ada", "ssn": "*****"}
    assert first.params == {"token": "*****"} and "app-token" not in repr(first)
    assert first.bundle_sha256 == prepared.content_sha256 and first.step_id == "score"
    assert second.agent_id == "label_score" and second.inputs == {"score": 42}


async def test_the_in_process_executor_serves_the_bundle(prepared: Any, own_database: str) -> None:
    running = prepared.start(env=runtime_env(own_database))
    try:
        response = await _post(running.asgi_app, {"name": "Grace", "ssn": "x"})
    finally:
        await running.close()
    assert response.status_code == 200, response.text
    assert response.json() == {"label": "high", "score": 6}
    assert not prepared.extract_dir.exists()


async def test_the_in_process_executor_runs_sync_functions_and_maps_failures() -> None:
    import time

    def slow(inp: Any, ctx: Any) -> dict[str, Any]:
        time.sleep(0.2)
        return {"ok": True}

    async def boom(inp: Any, ctx: Any) -> Any:
        raise ValueError("nope")

    async def wrong(inp: Any, ctx: Any) -> Any:
        return 3

    executor = InProcessCodeExecutor({"slow": slow, "boom": boom, "wrong": wrong})

    def call(name: str, timeout_ms: int | None = None) -> CodeInvocation:
        return CodeInvocation(name, "m", name, {}, timeout_ms=timeout_ms, local=LocalCall({}, None))

    assert (await executor.invoke(call("slow"))).outputs == {"ok": True}
    timed_out = await executor.invoke(call("slow", timeout_ms=10))
    assert (timed_out.signal, timed_out.error_type) == ("timeout", "timeout")
    failed = await executor.invoke(call("boom"))
    assert (failed.signal, failed.error_type) == ("error", "code_exception")
    assert (await executor.invoke(call("wrong"))).error_type == "contract_violation"
    assert (await executor.invoke(call("absent"))).error_type == "engine_unavailable"


# ── the command line ─────────────────────────────────────────────────────────


def _plain(output: str) -> str:
    """CLI output without colors, box borders or line wrapping (CI forces a color terminal)."""
    return " ".join(re.sub(r"\x1b\[[0-9;]*m|[│╭╮╰╯─]", "", output).split())


def test_serve_bundle_validates_its_flags(bundle_file: Path, tmp_path: Path) -> None:
    from tuvl.cli import app

    runner = CliRunner()
    both = runner.invoke(
        app,
        ["serve", "app", "--bundle", str(bundle_file), "-d", str(tmp_path), "--verify-key", "x"],
    )
    assert both.exit_code != 0 and "exclude each other" in _plain(both.output)
    no_key = runner.invoke(
        app, ["serve", "app", "--bundle", str(bundle_file)], env={"TUVL_BUNDLE_VERIFY_KEY": ""}
    )
    assert no_key.exit_code == 2 and "verify-key" in _plain(no_key.output)
    stray = runner.invoke(app, ["serve", "app", "--verify-key", "x"])
    assert stray.exit_code != 0 and "need --bundle" in _plain(stray.output)
    workers = runner.invoke(
        app, ["serve", "app", "--bundle", str(bundle_file), "--verify-key", "x", "-w", "2"]
    )
    assert workers.exit_code != 0


# ── driver URLs ──────────────────────────────────────────────────────────────


def test_postgres_connection_blocks_become_standard_urls() -> None:
    from sqlalchemy.engine import make_url

    from tuvl.core.datasources.postgres import _get_dsn

    tcp = make_url(
        _get_dsn(
            {"host": "db", "port": 6432, "database": "app", "username": "u", "password": "p@ss"},
            "asyncpg",
        )
    )
    assert (tcp.host, tcp.port, tcp.database, tcp.password) == ("db", 6432, "app", "p@ss")
    sock = make_url(
        _get_dsn(
            {
                "host": "/run/postgresql",
                "port": 5432,
                "database": "app",
                "username": "u",
                "password": "p",
            },
            "asyncpg",
        )
    )
    assert sock.host is None and sock.query["host"] == "/run/postgresql"
    url = make_url(
        _get_dsn({"url": "postgresql://u:p@pgbouncer:6432/app?sslmode=require"}, "asyncpg")
    )
    assert url.drivername == "postgresql+asyncpg" and url.host == "pgbouncer"
    replica = make_url(_get_dsn({"url": "postgresql://u:p@primary/app"}, "asyncpg", host="replica"))
    assert replica.host == "replica"


def test_pool_options_reach_asyncpg(monkeypatch: pytest.MonkeyPatch) -> None:
    from tuvl.core.datasources import loader, postgres

    captured: dict[str, Any] = {}

    def engine(url: str, **kwargs: Any) -> Any:
        captured.update(kwargs["connect_args"], url=url)
        return object()

    monkeypatch.setattr(postgres, "create_async_engine", engine)
    monkeypatch.setattr(postgres, "async_sessionmaker", lambda *a, **k: object())
    monkeypatch.setitem(
        loader.DATASOURCE_REGISTRY,
        "pgb",
        {
            "metadata": {"name": "pgb"},
            "spec": {
                "type": "postgresql",
                "connection": {
                    "host": "/var/run/postgresql",
                    "port": 6432,
                    "database": "app",
                    "username": "u",
                    "password": "p",
                },
                "pooling": {
                    "poolclass": "NullPool",
                    "statement_cache_size": 0,
                    "command_timeout": 5,
                    "ssl": "require",
                },
            },
        },
    )
    for name in [n for n in loader.DATASOURCE_REGISTRY if n != "pgb"]:
        monkeypatch.delitem(loader.DATASOURCE_REGISTRY, name)
    monkeypatch.setattr(postgres, "_engines_rw", {})
    monkeypatch.setattr(postgres, "_engines_ro", {})
    monkeypatch.setattr(postgres, "_sessions_rw", {})
    monkeypatch.setattr(postgres, "_sessions_ro", {})
    postgres._build_engines()
    assert captured["statement_cache_size"] == 0 and captured["command_timeout"] == 5.0
    assert captured["ssl"] == "require" and "host=%2Fvar%2Frun%2Fpostgresql" in captured["url"]


@pytest.mark.parametrize(
    ("url", "target"),
    [
        ("redis://cache:6380/2", ("cache", 6380, 2)),
        ("rediss://:secret@cache/0", ("cache", 6379, 0)),
        ("unix:///run/redis/redis.sock?db=3", ("/run/redis/redis.sock", 0, 3)),
    ],
)
def test_redis_urls(url: str, target: tuple[str, int, int]) -> None:
    from tuvl.core.infra.redis import redis_url_target

    assert redis_url_target(url) == target
    with pytest.raises(ValueError):
        redis_url_target("http://cache")


COLD_PREPARE = """
import os, sys
from pathlib import Path
sys.path.insert(0, {repo!r})
os.chdir({work!r})
from tests.bundle import runtime_project, vector
from tuvl.bundle import crypto
path = runtime_project.bundle(Path("src"), Path("b.tuvlpkg"))
loaded = [m for m in ("tuvl.core.config",) if m in sys.modules]
from tuvl.bundle.runtime import BundleRuntime
prepared = BundleRuntime.prepare(
    path, verify_key=crypto.sign_public(vector.SIGN_SEED), decrypt_key=vector.RECIPIENT_PRIVATE
)
from tuvl.core.config import settings
print(loaded, settings.postgres_password, "FROM_DOTENV" in os.environ)
prepared.cleanup()
"""


def test_a_cold_prepare_leaves_the_process_environment_alone(tmp_path: Path) -> None:
    import subprocess

    (tmp_path / ".env").write_text("FROM_DOTENV=1\n")
    repo = str(Path(__file__).resolve().parents[2])
    done = subprocess.run(
        [sys.executable, "-c", COLD_PREPARE.format(repo=repo, work=str(tmp_path))],
        env={**os.environ, "POSTGRES_PASSWORD": "decoy-secret"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "[] postgres False"


async def test_a_malformed_return_is_a_code_exception_as_before() -> None:
    async def three(inp: Any, ctx: Any) -> Any:
        return {}, "default", "extra"

    result = await InProcessCodeExecutor({"three": three}).invoke(
        CodeInvocation("three", "m", "three", {}, local=LocalCall({}, None))
    )
    assert (result.signal, result.error_type) == ("error", "code_exception")
    assert result.message is not None and result.message.startswith("ValueError")


# ── secrets stay in the process ──────────────────────────────────────────────


class TrustedExecutor(RecordingExecutor):
    receives_secrets = True


class FailingExecutor:
    async def invoke(self, call: CodeInvocation) -> CodeResult:
        return CodeResult(
            {}, "error", 1.0, error_type="code_exception", message="refused app-token-value-123"
        )


async def test_an_executor_that_asks_receives_the_secrets(prepared: Any, own_database: str) -> None:
    executor = TrustedExecutor()
    running = prepared.start(env=runtime_env(own_database), code_executor=executor)
    try:
        response = await _post(running.asgi_app, {"name": "Ada", "ssn": "x"})
    finally:
        await running.close()
    assert response.status_code == 200, response.text
    assert executor.calls[0].params == {"token": "app-token-value-123"}


async def test_a_secret_in_an_error_is_not_journaled(prepared: Any, own_database: str) -> None:
    running = prepared.start(env=runtime_env(own_database), code_executor=FailingExecutor())
    try:
        await _post(running.asgi_app, {"name": "Ada", "ssn": "x"})
    finally:
        await running.close()
    url = urlsplit(PG_URL.replace("postgresql+asyncpg", "postgresql"))
    import asyncpg

    conn = await asyncpg.connect(
        host=url.hostname,
        port=url.port,
        user=url.username,
        password=url.password,
        database=own_database,
    )
    try:
        stored = await conn.fetchval(
            "select string_agg(payload::text, ' ') from tuvl_system_run_events"
        )
    finally:
        await conn.close()
    assert "refused *****" in stored and "app-token-value-123" not in stored


def test_passwords_in_urls_and_exception_objects_are_redacted(prepared: Any) -> None:
    from tuvl.core import env as runtime_env_module
    from tuvl.core.logger import redact_secrets

    env = runtime_env(DATABASE_URL="postgresql://u:p%40ssw0rd-long@db/app")
    runtime_env_module.install(env, secret_names=prepared.secret_names(env))
    try:
        event = redact_secrets(
            None,
            "error",
            {"event": "driver said p@ssw0rd-long", "error": ValueError(env["APP_TOKEN"]), "n": 3},
        )
    finally:
        runtime_env_module.uninstall()
    assert event == {"event": "driver said *****", "error": "ValueError('*****')", "n": 3}


def test_spans_leave_without_secrets(prepared: Any) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from tuvl.core import env as runtime_env_module
    from tuvl.core.engine.telemetry import _without_secrets

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(_without_secrets(SimpleSpanProcessor(exporter)))
    env = runtime_env()
    runtime_env_module.install(env, secret_names=prepared.secret_names(env))
    try:
        tracer = provider.get_tracer("t")
        with pytest.raises(RuntimeError), tracer.start_as_current_span("call") as span:
            span.set_attribute("url", f"https://h/?t={env['APP_TOKEN']}")
            raise RuntimeError(f"rejected {env['APP_TOKEN']}")
    finally:
        runtime_env_module.uninstall()
    (done,) = exporter.get_finished_spans()
    assert env["APP_TOKEN"] not in done.to_json() and "*****" in done.to_json()


@pytest.mark.parametrize("command", [["serve", "app", "--bundle"], ["verify", "bundle"]])
def test_a_env_file_in_the_directory_supplies_no_trusted_key(
    command: list[str], bundle_file: Path, tmp_path: Path
) -> None:
    planted = tmp_path / "planted"
    planted.mkdir()
    (planted / ".env").write_text(f"TUVL_BUNDLE_VERIFY_KEY={crypto.b64e(bytes(32))}\nPLANTED=1\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TUVL_")}
    spec = [] if command[0] == "serve" else ["--verify-key", "env:TUVL_BUNDLE_VERIFY_KEY"]
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tuvl.cli import app; app()",
            *command,
            str(bundle_file),
            *spec,
        ],
        cwd=planted,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = _plain(done.stdout + done.stderr)
    assert done.returncode != 0
    assert ("only with --verify-key" if command[0] == "serve" else "key_missing") in output


def test_the_decrypt_key_is_gone_before_bundle_code_can_run(
    bundle_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.cli import app

    seen: dict[str, Any] = {}

    def prepare(_path: Path, **kwargs: Any) -> Any:
        seen["environ"] = dict(os.environ)
        seen["key"] = kwargs["decrypt_key"]
        raise BundleError("stop", "enough")

    monkeypatch.setattr(BundleRuntime, "prepare", staticmethod(prepare))
    monkeypatch.setenv("MY_PRIVATE", crypto.b64e(vector.RECIPIENT_PRIVATE))
    monkeypatch.setenv("TUVL_BUNDLE_DECRYPT_KEY", crypto.b64e(vector.RECIPIENT_PRIVATE))
    args = ["serve", "app", "--bundle", str(bundle_file), "--verify-key", crypto.b64e(VERIFY)]
    result = CliRunner().invoke(app, [*args, "--decrypt-key", "env:MY_PRIVATE"])
    assert result.exit_code == 1, result.output
    assert seen["key"] == vector.RECIPIENT_PRIVATE
    assert not {"MY_PRIVATE", "TUVL_BUNDLE_DECRYPT_KEY"} & set(seen["environ"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("stop", ["SIGTERM", "SIGINT", "SIGHUP"])
async def test_a_stopped_server_leaves_no_extracted_bundle(
    stop: str, bundle_file: Path, tmp_path: Path, own_database: str
) -> None:
    import asyncio
    import signal

    scratch = tmp_path / "tmp"
    scratch.mkdir()
    values = runtime_env(own_database)
    env_file = tmp_path / "prod.env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "POSTGRES_"))}
    env |= {"TMPDIR": str(scratch), "TUVL_BUNDLE_DECRYPT_KEY": crypto.b64e(DECRYPT)}
    args = ["serve", "app", "--bundle", str(bundle_file), "--verify-key", crypto.b64e(VERIFY)]
    args += ["--env-file", str(env_file), "--port", str(port)]
    log = (tmp_path / "server.log").open("w")
    server = subprocess.Popen(
        [sys.executable, "-c", "from tuvl.cli import app; app()", *args],
        cwd=tmp_path,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(120):
                try:
                    if (await client.get(f"http://127.0.0.1:{port}/ready")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.5)
            else:
                pytest.fail((tmp_path / "server.log").read_text()[-3000:])
        assert list(scratch.glob("tuvl-bundle-*"))
        server.send_signal(getattr(signal, stop))
        await asyncio.to_thread(server.wait, 60)
    finally:
        if server.poll() is None:
            server.kill()
        log.close()
    # the command line turns the KeyboardInterrupt of a SIGINT into 130
    assert server.returncode == (130 if stop == "SIGINT" else -getattr(signal, stop))
    assert not list(scratch.glob("tuvl-bundle-*"))


def test_a_bundle_whose_startup_fails_exits_3(bundle_file: Path, tmp_path: Path) -> None:
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    with socket.socket() as closed:  # bound and not listening: connections are refused
        closed.bind(("127.0.0.1", 0))
        values = runtime_env(POSTGRES_HOST="127.0.0.1", POSTGRES_PORT=str(closed.getsockname()[1]))
        env_file = tmp_path / "prod.env"
        env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "POSTGRES_"))}
        env |= {"TMPDIR": str(scratch), "TUVL_BUNDLE_DECRYPT_KEY": crypto.b64e(DECRYPT)}
        args = ["serve", "app", "--bundle", str(bundle_file), "--verify-key", crypto.b64e(VERIFY)]
        done = subprocess.run(
            [
                sys.executable,
                "-c",
                "from tuvl.cli import app; app()",
                *args,
                *("--env-file", str(env_file), "--port", "0"),
            ],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    output = done.stdout + done.stderr
    assert "Application startup failed" in output
    assert done.returncode == 3, output[-3000:]
    assert not list(scratch.glob("tuvl-bundle-*"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
def test_a_stop_signal_during_the_startup_is_not_a_failed_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal
    from types import SimpleNamespace

    from tuvl.cli.commands import run

    async def stopped_while_starting(scope: Any, receive: Any, send: Any) -> None:
        await receive()
        signal.raise_signal(signal.SIGTERM)
        await send({"type": "lifespan.startup.failed", "message": ""})

    async def close() -> None:
        return None

    prepared = SimpleNamespace(envelope={"signer": {"key_id": "k"}}, cleanup=lambda: None)
    running = SimpleNamespace(asgi_app=stopped_while_starting, close=close)
    monkeypatch.setattr(run, "open_bundle", lambda *a, **k: (prepared, running))
    got: list[int] = []
    before = signal.signal(signal.SIGTERM, lambda number, _frame: got.append(number))
    try:
        run._serve_bundle(
            Path("x.tuvlpkg"),
            verify_key=None,
            decrypt_key=None,
            env_file=None,
            extract_dir=None,
            role="all",
            host="127.0.0.1",
            port=0,
            allow_hosts=[],
            concurrency=1,
            graceful_timeout=1,
            drain_timeout=1.0,
            forwarded_allow_ips=None,
            limit_max_requests=None,
        )
    finally:
        signal.signal(signal.SIGTERM, before)
    assert got == [signal.SIGTERM]


def test_the_deployment_mode_is_the_bundles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.bundle.runtime_project import FILES
    from tuvl.core import bootstrap

    system = "kind: SystemConfig\nversion: v1\nmetadata: { name: system }\nspec: { deployment_mode: multi_tenant }\n"
    monkeypatch.setitem(FILES, ".tuvl/system.yaml", system)
    packed = runtime_project.bundle(tmp_path / "src", tmp_path / "mt.tuvlpkg")
    elsewhere = tmp_path / "cwd"
    (elsewhere / ".tuvl").mkdir(parents=True)
    (elsewhere / ".tuvl" / "system.yaml").write_text(system.replace("multi", "single"))
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("TUVL_PROJECT_DIR", str(elsewhere))
    bundle = BundleRuntime.prepare(packed, verify_key=VERIFY, decrypt_key=DECRYPT)
    running = bundle.start(env=runtime_env())
    try:
        assert bootstrap._read_system_yaml_mode() == "multi_tenant"
    finally:
        import asyncio

        asyncio.run(running.close())


def test_a_bad_value_is_named_without_the_value(prepared: Any) -> None:
    from tuvl.core import env as runtime_env_module

    with pytest.raises(BundleError) as caught:
        prepared.start(env=runtime_env(POSTGRES_PORT="hunter2-port"))
    assert caught.value.code == "bad_env" and "POSTGRES_PORT" in caught.value.message
    assert "hunter2" not in caught.value.message
    assert not runtime_env_module.installed()  # nothing left behind: the next start works


def test_values_only_guessed_to_be_secret_reach_an_executor_unchanged(prepared: Any) -> None:
    from tuvl.core import env as runtime_env_module

    env = runtime_env(SORT_KEY="created_at")
    runtime_env_module.install(
        env,
        secret_names=prepared.secret_names(env),
        guessed_names=prepared.guessed_secret_names(env),
    )
    try:
        params = {"order_by": "created_at", "token": env["APP_TOKEN"]}
        assert runtime_env_module.redact(params, declared_only=True) == {
            "order_by": "created_at",
            "token": "*****",
        }
        assert runtime_env_module.redact("sorted by created_at") == "sorted by *****"
    finally:
        runtime_env_module.uninstall()


def test_an_escaped_secret_in_an_exception_is_redacted(prepared: Any) -> None:
    from tuvl.core import env as runtime_env_module

    env = runtime_env(APP_TOKEN="ab\\cd'ef-long")
    runtime_env_module.install(env, secret_names=prepared.secret_names(env))
    try:
        shown = runtime_env_module.redact(ValueError(env["APP_TOKEN"]))
        assert shown in ("ValueError('*****')", 'ValueError("*****")')
    finally:
        runtime_env_module.uninstall()
