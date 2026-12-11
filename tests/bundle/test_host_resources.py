"""``PreparedBundle.start(resources=...)``: the host supplies data points in place of the YAML."""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from tests.bundle import runtime_project, vector
from tests.bundle.test_bundle_runtime import (  # noqa: F401 - shared fixture
    DECRYPT,
    VERIFY,
    own_database,
    runtime_env,
)
from tests.storage.fakes import FakeS3
from tuvl.bundle import BundleError, collector, crypto, packer
from tuvl.bundle.runtime import BundleRuntime, MissingRuntimeEnvError
from tuvl.core import config_loader

STORE = """\
    kind: Storage
    metadata: { name: receipts }
    spec: { provider: local, prefix: receipts/, root: "${RECEIPTS_ROOT:./data/storage}" }
    """
KEEP = """\
    kind: Workflow
    version: tuvl/v2
    metadata: { name: keep }
    spec:
      models: []
      trigger:
        http: { path: /api/keep, method: POST, public: true }
        input: { text: str }
      agents:
        - id: save
          description: Store the text
          engine: tool
          tool: { use: storage, store: receipts, op: put, key: note.txt, body: "{{ text }}" }
          inputs: { text: str }
          outputs: { blob: json }
          routes: { default: load, conflict: END.failed, error: END.failed }
        - id: load
          description: Read it back
          engine: tool
          tool: { use: storage, store: receipts, op: get, key: note.txt }
          inputs: { blob: json }
          outputs: { content: str }
          routes: { default: END, not_found: END.failed, error: END.failed }
      outputs:
        default: { status: 200, body: { content: "{{ content }}" } }
        failed: { status: 422, body: { error: failed } }
    """
MODELS = """\
    kind: AgentModel
    version: v1
    metadata: { name: default }
    spec: { provider: gemini, model: gemini/gemini-3.1-flash-lite, api_key: "${GEMINI_API_KEY}" }
    ---
    kind: EmbeddingRegistry
    version: v1
    metadata: { name: embeddings }
    spec:
      embeddings:
        - { name: small, model: openai/text-embedding-3-small, dimensions: 1536 }
    """
MODEL_KEYS = {"GEMINI_API_KEY": "customer-gemini-key", "OPENAI_API_KEY": "customer-openai-key"}
SECRET = "s3cret-literal-value"
UNSPELLED = """\
    kind: AgentModel
    metadata: { name: gateway }
    spec:
      model: openai/gpt-4o-mini
      api_base: https://gateway.example.com/v1
      api_key: "${GATEWAY_KEY_ID}:${GATEWAY_SECRET}"
    ---
    kind: Storage
    metadata: { name: archive }
    spec: { provider: s3, bucket: b, endpoint: "https://s3.example.com", session_token: "${ARCHIVE_TOKEN}" }
    """


def _bundle(root: Path, extra: dict[str, str]) -> Path:
    runtime_project.write(root / "src")
    for rel, text in extra.items():
        path = root / "src" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))
    packed = packer.pack(
        collector.collect(root / "src"),
        project=collector.project_info(root / "src"),
        tuvl_version="2.1.1",
        extras=[],
        sign_key=vector.SIGN_SEED,
        encrypt_to=crypto.encrypt_public(vector.RECIPIENT_PRIVATE),
    )
    out = root / "app.tuvlpkg"
    out.write_bytes(packed.data)
    return out


@pytest.fixture
def prepare(tmp_path: Path) -> Iterator[Callable[..., Any]]:
    """A prepared bundle of the runtime project plus *extra* files."""
    made: list[Any] = []

    def make(extra: dict[str, str] | None = None) -> Any:
        bundle_file = _bundle(tmp_path / f"b{len(made)}", extra or {})
        made.append(BundleRuntime.prepare(bundle_file, verify_key=VERIFY, decrypt_key=DECRYPT))
        return made[-1]

    yield make
    for bundle in made:
        bundle.cleanup()


async def _serve(app: Any, path: str, body: dict[str, Any]) -> httpx.Response:
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bundle") as client:
            return await client.post(path, json=body)


# ── the engine uses what the host gives ──────────────────────────────────────


async def test_a_local_store_runs_on_s3_given_only_at_start(
    prepare: Callable[..., Any],
    own_database: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tuvl.storage as storage
    from tuvl.storage import STORE_REGISTRY

    fake = FakeS3(bucket="b")
    build = storage.build_backend
    monkeypatch.setattr(
        storage,
        "build_backend",
        lambda name, spec, transport=None: build(name, spec, transport=fake.transport()),
    )
    prepared = prepare({"storage/receipts.yaml": STORE, "workflows/keep.yaml": KEEP})
    assert prepared.data_points["stores"][0]["provider"] == "local"
    resources = {
        "stores": {
            "receipts": {
                "provider": "s3",
                "endpoint": "http://127.0.0.1:9000",
                "bucket": "b",
                "region": "us-east-1",
                "prefix": "app/receipts/",
                "path_style": True,
                "access_key": "${X_ACCESS_KEY}",
                "secret_key": "${X_SECRET_KEY}",
            }
        }
    }
    env = runtime_env(own_database, X_ACCESS_KEY="AKIDEXAMPLE", X_SECRET_KEY="s3-secret-123456")
    running = prepared.start(env=env, resources=resources)
    try:
        response = await _serve(running.asgi_app, "/api/keep", {"text": "kept"})
        spec = STORE_REGISTRY["receipts"]
        local_data = (prepared.extract_dir / "data").exists()
    finally:
        await running.close()
    assert response.status_code == 200, response.text
    assert response.json() == {"content": "kept"}
    assert (spec.provider, spec.prefix, spec.root) == (
        "s3",
        "app/receipts/",
        "${RECEIPTS_ROOT:./data/storage}",
    )
    assert {k: o.data for k, o in fake.objects.items()} == {"app/receipts/note.txt": b"kept"}
    assert not local_data


async def test_a_datasource_is_fed_by_name(
    prepare: Callable[..., Any],
    own_database: str,  # noqa: F811
) -> None:
    from tuvl.core.datasources.loader import DATASOURCE_REGISTRY

    real = runtime_env(own_database)
    if not real["POSTGRES_PASSWORD"]:
        pytest.skip("the test database has no password to pass by reference")
    connection = {
        "host": real["POSTGRES_HOST"],
        "port": int(real["POSTGRES_PORT"]),
        "database": own_database,
        "username": real["POSTGRES_USER"],
        "password": "${HOST_DB_PASSWORD}",
    }
    resources = {
        "datasources": {
            "main": {"connection": connection, "pooling": {"min_size": 1, "max_size": 3}}
        }
    }
    env = {k: v for k, v in real.items() if not k.startswith("POSTGRES_")}
    running = prepare().start(
        env={**env, "HOST_DB_PASSWORD": real["POSTGRES_PASSWORD"]}, resources=resources
    )
    try:
        response = await _serve(running.asgi_app, "/api/screen", {"name": "Grace", "ssn": "x"})
        spec = DATASOURCE_REGISTRY["main"]["spec"]
    finally:
        await running.close()
    assert response.status_code == 200, response.text
    assert spec["connection"] == {**connection, "password": real["POSTGRES_PASSWORD"]}
    assert spec["pooling"] == {"min_size": 1, "max_size": 3}


async def test_a_model_override_moves_its_endpoint_and_key(prepare: Callable[..., Any]) -> None:
    from tuvl.core.models.agent_models import resolve_call_params
    from tuvl.core.models.embeddings_loader import EMBEDDING_REGISTRY
    from tuvl.llm.routes import resolve

    def route() -> tuple[str, str | None]:
        model, _timeout, extra = resolve_call_params({"model": "default"}, "step")
        found = resolve(model, extra.get("api_base"), extra.get("api_key"))
        return found.base_url, found.api_key

    resources = {
        "models": {
            "default": {
                "api_base": "http://127.0.0.1:9101/v1beta/openai",
                "api_key": "${MODEL_PROXY_TOKEN}",
            },
            "small": {"api_base": "http://127.0.0.1:9102/v1"},
        }
    }
    env = runtime_env(**MODEL_KEYS, MODEL_PROXY_TOKEN="run-token-123")
    prepared = prepare({"llms/models.yaml": MODELS})
    running = prepared.start(env=env, resources=resources)
    try:
        config_loader.load_all_configs(prepared.extract_dir)
        moved, embedding = route(), dict(EMBEDDING_REGISTRY["small"])
    finally:
        await running.close()
    assert moved == ("http://127.0.0.1:9101/v1beta/openai", "run-token-123")
    assert embedding["api_base"] == "http://127.0.0.1:9102/v1"

    prepared = prepare({"llms/models.yaml": MODELS})
    running = prepared.start(env=env)
    try:
        config_loader.load_all_configs(prepared.extract_dir)
        as_written = route()
    finally:
        await running.close()
    assert as_written == (
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "customer-gemini-key",
    )


async def test_a_secret_the_manifest_does_not_spell_out_is_replaced_all_the_same(
    prepare: Callable[..., Any],
) -> None:
    from tuvl.core.models.agent_models import AGENT_MODEL_REGISTRY
    from tuvl.storage import STORE_REGISTRY

    prepared = prepare({"llms/gateway.yaml": UNSPELLED})
    points = prepared.data_points
    model = next(m for m in points["models"] if m["name"] == "gateway")
    assert model["spec"]["api_key"] == {"vars": ["GATEWAY_KEY_ID", "GATEWAY_SECRET"]}
    assert points["stores"][0]["spec"]["session_token"] == {"var": "ARCHIVE_TOKEN"}
    resources = {
        "models": {"gateway": {"api_key": "${PROXY_KEY}"}},
        "stores": {"archive": {"session_token": "${HOST_SESSION_TOKEN}"}},
    }
    env = runtime_env(PROXY_KEY="proxy-key-123", HOST_SESSION_TOKEN="session-123")
    running = prepared.start(env=env, resources=resources)
    try:
        config_loader.load_all_configs(prepared.extract_dir)
        api_key = AGENT_MODEL_REGISTRY["gateway"]["api_key"]
        session_token = STORE_REGISTRY["archive"].session_token
    finally:
        await running.close()
    assert (api_key, session_token) == ("${PROXY_KEY}", "${HOST_SESSION_TOKEN}")


async def test_a_variable_an_override_refers_to_is_masked(prepare: Callable[..., Any]) -> None:
    from tuvl.core import env as runtime_env_module

    resources = {"datasources": {"main": {"connection": {"password": "${HOST_DB_PASS}"}}}}
    running = prepare().start(
        env=runtime_env(HOST_DB_PASS="pass-from-the-host"), resources=resources
    )
    try:
        masked = runtime_env_module.redact("dsn pass-from-the-host", declared_only=True)
    finally:
        await running.close()
    assert masked == "dsn *****"


# ── what env must hold ───────────────────────────────────────────────────────

POOLED_DATASOURCE = """\
    kind: DataSource
    version: v1
    metadata: { name: main, primary: true }
    spec:
      type: postgresql
      driver: asyncpg
      connection:
        host: ${POSTGRES_HOST:localhost}
        port: ${POSTGRES_PORT:5432}
        database: ${POSTGRES_DB:app}
        username: ${POSTGRES_USER:app}
        password: ${POSTGRES_PASSWORD}
      pooling: { min_size: "${PG_POOL_MIN}", max_size: "${PG_POOL_MAX}" }
    """


async def test_a_variable_counts_only_where_it_is_still_in_effect(
    prepare: Callable[..., Any],
) -> None:
    prepared = prepare({"datasources/postgres.yaml": POOLED_DATASOURCE})
    connection = {"host": "db.host", "port": 5432, "database": "app", "username": "app"}
    resources = {
        "datasources": {"main": {"connection": {**connection, "password": "${HOST_DB_PASSWORD}"}}}
    }
    as_written = ["APP_TOKEN", "PG_POOL_MAX", "PG_POOL_MIN", "POSTGRES_PASSWORD"]
    assert prepared.missing_env({}, production=False) == as_written
    assert (
        prepared.missing_env({}, production=False, resources={"datasources": {"main": {}}})
        == as_written
    )
    assert prepared.missing_env({}, production=True, resources=resources) == [
        "APP_TOKEN",
        "HOST_DB_PASSWORD",
        "PG_POOL_MAX",
        "PG_POOL_MIN",
        "TUVL_SIGNING_KEY",
    ]

    env = {k: v for k, v in runtime_env().items() if not k.startswith("POSTGRES_")}
    with pytest.raises(MissingRuntimeEnvError) as caught:
        prepared.start(env=env, resources=resources)
    assert caught.value.missing_vars == ["HOST_DB_PASSWORD", "PG_POOL_MAX", "PG_POOL_MIN"]
    assert "HOST_DB_PASSWORD (datasources.main.connection.password)" in caught.value.message
    pooling = {"PG_POOL_MIN": "1", "PG_POOL_MAX": "2", "HOST_DB_PASSWORD": "from-the-host"}
    running = prepared.start(env={**env, **pooling}, resources=resources)
    await running.close()


# ── refusals ─────────────────────────────────────────────────────────────────


def _main(**connection: Any) -> dict[str, Any]:
    return {"datasources": {"main": {"connection": connection}}}


@pytest.mark.parametrize(
    ("resources", "code", "named"),
    [
        ({"queues": {"main": {}}}, "unknown_data_point", "'queues'"),
        ({"stores": {"main": {"provider": "s3"}}}, "unknown_data_point", "stores.main"),
        ({"datasources": {"nope": {"pooling": {}}}}, "unknown_data_point", "datasources.nope"),
        (_main(password=SECRET), "literal_secret", "datasources.main.connection.password"),
        (
            _main(password="${PW:" + SECRET + "}"),
            "literal_secret",
            "datasources.main.connection.password",
        ),
        (
            _main(url=f"postgresql://u:{SECRET}@db/app"),
            "literal_secret",
            "datasources.main.connection.url",
        ),
        (
            _main(password="${NOT_IN_ENV}"),
            "missing_env",
            "NOT_IN_ENV (datasources.main.connection.password)",
        ),
        ({"datasources": {"main": SECRET}}, "bad_resources", "datasources.main"),
    ],
)
def test_a_wrong_override_is_refused_by_name_without_its_value(
    prepare: Callable[..., Any], resources: dict[str, Any], code: str, named: str
) -> None:
    from tuvl.core import env as runtime_env_module

    prepared = prepare()
    with structlog.testing.capture_logs() as logs, pytest.raises(BundleError) as caught:
        prepared.start(env=runtime_env(), resources=resources)
    assert caught.value.code == code and named in caught.value.message, caught.value.message
    assert SECRET not in str(caught.value) and SECRET not in repr(logs)
    assert not runtime_env_module.installed() and config_loader._overrides == {}
    if code == "missing_env":
        assert isinstance(caught.value, MissingRuntimeEnvError)
        assert caught.value.missing_vars == ["NOT_IN_ENV"]


# ── the holder ───────────────────────────────────────────────────────────────


async def test_after_close_the_next_start_reads_the_yaml_again(prepare: Callable[..., Any]) -> None:
    from tuvl.core.datasources.loader import DATASOURCE_REGISTRY

    env = runtime_env(POSTGRES_HOST="host-in-env")
    first = prepare()
    running = first.start(env=env, resources=_main(host="host-from-start"))
    try:
        config_loader.load_all_configs(first.extract_dir)
        replaced = DATASOURCE_REGISTRY["main"]["spec"]["connection"]
    finally:
        await running.close()
    assert replaced == {"host": "host-from-start"}
    assert config_loader._overrides == {}

    second = prepare()
    running = second.start(env=env)
    try:
        config_loader.load_all_configs(second.extract_dir)
        as_written = DATASOURCE_REGISTRY["main"]["spec"]["connection"]
    finally:
        await running.close()
    assert as_written["host"] == "host-in-env" and as_written["database"] == env["POSTGRES_DB"]


def test_without_a_bundle_documents_load_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.core.datasources.loader import DATASOURCE_REGISTRY

    for name, value in runtime_env().items():
        monkeypatch.setenv(name, value)
    root = runtime_project.write(tmp_path / "plain")
    doc = {"kind": "DataSource", "metadata": {"name": "main"}, "spec": {"type": "postgresql"}}
    assert config_loader._overrides == {}
    assert config_loader.overridden("DataSource", doc) is doc
    config_loader.load_all_configs(root)
    assert (
        DATASOURCE_REGISTRY["main"]["spec"]["connection"]["host"] == runtime_env()["POSTGRES_HOST"]
    )
