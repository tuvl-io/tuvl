"""``runtime_summary.data_points``: every resource the contracts name, with values as written."""

from __future__ import annotations

import dataclasses
import datetime
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.bundle import runtime_project, vector
from tuvl.bundle import collector, crypto, packer

FILES: dict[str, str] = {
    "pyproject.toml": '[project]\nname = "resources"\nversion = "0.1.0"\n',
    "uv.lock": "version = 1\n",
    "tuvl.lock": "tuvl: 2.2.0\n",
    "config.yaml": """\
        kind: ProjectConfig
        spec: { vector_datasource: vectors }
        """,
    "datasources/postgres.yaml": """\
        kind: DataSource
        metadata: { name: main, primary: true }
        spec:
          type: postgresql
          connection:
            host: ${PGHOST:localhost}
            port: 5432
            database: app
            username: ${PGUSER}
            password: ${PGPASSWORD:dev-only-password}
          pooling: { min_size: 1, max_size: 8 }
          options: { ssl: true, timeout: 2.5, note: null }
        ---
        kind: DataSource
        metadata: { name: vectors }
        spec:
          type: postgresql
          connection: { url: "postgresql://${VEC_USER}@${VEC_HOST}/vec" }
        ---
        kind: DataSource
        enabled: false
        metadata: { name: spare }
        spec: { type: postgresql, connection: { host: "${SPARE_HOST}" } }
        """,
    "datasources/redis.yaml": """\
        kind: RedisConfig
        metadata: { name: cache }
        spec:
          type: redis
          connection: { url: "${REDIS_URL:redis://localhost:6379/0}", password: "${REDIS_PASSWORD:}" }
        """,
    "storage/stores.yaml": """\
        kind: Storage
        metadata: { name: files }
        spec: { provider: local, root: "${FILES_ROOT:./data/storage}", prefix: docs/ }
        ---
        kind: Storage
        metadata: { name: archive }
        spec:
          provider: s3
          bucket: ${ARCHIVE_BUCKET}
          region: eu-west-1
          access_key: ${S3_KEY}
          secret_key: ${S3_SECRET:not-for-production}
          session_token: ${S3_SESSION:temporary-session}
          max_object_bytes: 1048576
        ---
        kind: Storage
        enabled: false
        metadata: { name: old }
        spec: { provider: local }
        """,
    "llms/models.yaml": """\
        kind: AgentModel
        metadata: { name: default }
        spec: { model: gemini/gemini-2.5-flash, temperature: 0.2 }
        ---
        kind: AgentModel
        metadata: { name: gateway }
        spec: { model: openai/gpt-4o, api_base: "${GATEWAY_URL}", api_key: "${GATEWAY_KEY}" }
        ---
        kind: AgentModel
        metadata: { name: local }
        spec: { provider: ollama, model: llama3 }
        ---
        kind: AgentModel
        metadata: { name: regional }
        spec: { model: bedrock/anthropic.claude-sonnet }
        ---
        kind: AgentModel
        enabled: false
        metadata: { name: retired }
        spec: { model: anthropic/claude-3-opus }
        """,
    "models/embeddings.yaml": """\
        kind: EmbeddingRegistry
        metadata: { name: embeddings }
        spec:
          embeddings:
            - { name: small, model: openai/text-embedding-3-small, dimensions: 1536 }
            - { name: voyage, model: voyage/voyage-3, api_key: "${VOYAGE_KEY}" }
        ---
        kind: EmbeddingConfig
        metadata: { name: nomic }
        spec: { provider: ollama, model: nomic-embed-text, dimensions: 768 }
        """,
    "federation/google.yaml": """\
        kind: FederationProvider
        metadata: { name: google }
        spec:
          provider: google
          client_id: ${GOOGLE_CLIENT_ID}
          client_secret: ${GOOGLE_CLIENT_SECRET}
          allowed_domains: [example.com]
        """,
    "artifacts/mcp/servers.yaml": """\
        kind: Artifact
        metadata: { name: search }
        spec:
          type: mcp
          url: https://mcp.example.com/sse
          headers: { Authorization: "Bearer ${SEARCH_TOKEN}" }
        ---
        kind: Artifact
        metadata: { name: files }
        spec:
          type: mcp
          transport: stdio
          command: npx
          args: ["-y", "@modelcontextprotocol/server-filesystem", /data]
          env: { TOKEN: "${FS_TOKEN:local-dev-token}" }
        ---
        kind: Artifact
        metadata: { name: unused }
        spec: { type: mcp, url: "https://unused.example.com/sse" }
        """,
    "workflows/flow.yaml": """\
        kind: Workflow
        version: tuvl/v2
        metadata: { name: flow }
        spec:
          agents:
            - id: look
              engine: tool
              tool: { use: mcp, server: "artifact://search@1", name: find, args: { q: "{{ q }}" } }
            - id: work
              engine: loop
              loop:
                tools:
                  - { mcp: "artifact://files", allow: [read_file] }
          webhooks:
            - { name: ops, url: "${OPS_URL}", secret: "${OPS_SECRET}" }
            - { name: audit, url: "https://audit.example.com/hook", secret: "${AUDIT_SECRET}" }
        ---
        kind: Workflow
        version: tuvl/v2
        enabled: false
        metadata: { name: old }
        spec:
          agents:
            - { id: x, engine: tool, tool: { use: mcp, server: "artifact://unused", name: y } }
          webhooks:
            - { name: legacy, url: "${LEGACY_URL}", secret: "${LEGACY_SECRET}" }
        """,
}


def write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")
    return root


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write(tmp_path / "resources", FILES)


def test_every_kind_is_listed_with_its_values_as_written(project: Path) -> None:
    points = collector.collect(project).data_points

    assert points["datasources"] == [
        {
            "name": "cache",
            "kind": "RedisConfig",
            "type": "redis",
            "primary": False,
            "spec": {
                "type": "redis",
                "connection": {
                    "url": {"var": "REDIS_URL", "default": "redis://localhost:6379/0"},
                    "password": {"var": "REDIS_PASSWORD", "optional": True},
                },
            },
        },
        {
            "name": "main",
            "kind": "DataSource",
            "type": "postgresql",
            "primary": True,
            "spec": {
                "type": "postgresql",
                "connection": {
                    "host": {"var": "PGHOST", "default": "localhost"},
                    "port": 5432,
                    "database": "app",
                    "username": {"var": "PGUSER"},
                    "password": {"var": "PGPASSWORD", "optional": True},
                },
                "pooling": {"min_size": 1, "max_size": 8},
                "options": {"ssl": True, "timeout": 2.5, "note": None},
            },
        },
        {
            "name": "vectors",
            "kind": "DataSource",
            "type": "postgresql",
            "primary": False,
            "spec": {
                "type": "postgresql",
                "connection": {"url": {"template": "postgresql://${VEC_USER}@${VEC_HOST}/vec"}},
            },
        },
    ]

    assert points["stores"] == [
        {
            "name": "archive",
            "provider": "s3",
            "spec": {
                "provider": "s3",
                "bucket": {"var": "ARCHIVE_BUCKET"},
                "region": "eu-west-1",
                "access_key": {"var": "S3_KEY"},
                "secret_key": {"var": "S3_SECRET", "optional": True},
                "session_token": {"var": "S3_SESSION", "optional": True},
                "max_object_bytes": 1048576,
            },
        },
        {
            "name": "files",
            "provider": "local",
            "spec": {
                "provider": "local",
                "root": {"var": "FILES_ROOT", "default": "./data/storage"},
                "prefix": "docs/",
            },
        },
    ]

    models = {(m["name"], m["kind"]): m for m in points["models"]}
    assert [m["name"] for m in points["models"]] == [
        "default",
        "gateway",
        "local",
        "nomic",
        "regional",
        "small",
        "voyage",
    ]
    assert models["default", "AgentModel"] == {
        "name": "default",
        "kind": "AgentModel",
        "spec": {"model": "gemini/gemini-2.5-flash", "temperature": 0.2},
        "key_env": "GEMINI_API_KEY",
        "default_host": "generativelanguage.googleapis.com",
    }
    gateway = models["gateway", "AgentModel"]
    assert gateway["spec"]["api_base"] == {"var": "GATEWAY_URL"}
    assert gateway["spec"]["api_key"] == {"var": "GATEWAY_KEY"}
    assert (gateway["key_env"], gateway["default_host"]) == (None, None)
    assert (
        models["local", "AgentModel"]["key_env"],
        models["local", "AgentModel"]["default_host"],
    ) == (
        None,
        "localhost",
    )
    regional = models["regional", "AgentModel"]
    assert (regional["key_env"], regional["default_host"]) == ("AWS_BEARER_TOKEN_BEDROCK", None)
    assert models["small", "EmbeddingRegistry"]["key_env"] == "OPENAI_API_KEY"
    assert models["small", "EmbeddingRegistry"]["default_host"] == "api.openai.com"
    assert models["voyage", "EmbeddingRegistry"]["spec"]["api_key"] == {"var": "VOYAGE_KEY"}
    assert models["voyage", "EmbeddingRegistry"]["key_env"] is None
    assert models["nomic", "EmbeddingConfig"]["spec"]["dimensions"] == 768

    assert points["vector"] == {"needed": True, "datasource": "vectors"}

    assert points["federation"] == [
        {
            "name": "google",
            "spec": {
                "provider": "google",
                "client_id": {"var": "GOOGLE_CLIENT_ID"},
                "client_secret": {"var": "GOOGLE_CLIENT_SECRET"},
                "allowed_domains": ["example.com"],
            },
        }
    ]

    assert points["mcp_servers"] == [
        {
            "name": "files",
            "transport": "stdio",
            "spec": {
                "type": "mcp",
                "transport": "stdio",
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"],
                "env": {"TOKEN": {"var": "FS_TOKEN", "optional": True}},
            },
        },
        {
            "name": "search",
            "transport": "sse",
            "spec": {
                "type": "mcp",
                "url": "https://mcp.example.com/sse",
                "headers": {"Authorization": {"template": "Bearer ${SEARCH_TOKEN}"}},
            },
        },
    ]

    assert points["webhooks"] == [
        {"workflow": "flow", "name": "audit", "url": "https://audit.example.com/hook"},
        {"workflow": "flow", "name": "ops", "url": {"var": "OPS_URL"}},
    ]


def test_disabled_documents_are_left_out(project: Path) -> None:
    points = collector.collect(project).data_points
    names = {p["name"] for key in ("datasources", "stores", "models") for p in points[key]}
    assert not names & {"spare", "old", "retired"}
    # referenced only by a disabled workflow
    assert "unused" not in {s["name"] for s in points["mcp_servers"]}
    assert "legacy" not in {w["name"] for w in points["webhooks"]}


def test_secret_defaults_and_the_environment_never_reach_the_manifest(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGHOST", "db.internal.example")
    monkeypatch.setenv("GEMINI_API_KEY", "value-from-the-environment")
    raw = packer.canonical_json(collector.collect(project).data_points)
    for text in (
        b"dev-only-password",
        b"not-for-production",
        b"temporary-session",
        b"local-dev-token",
        b"db.internal.example",
        b"value-from-the-environment",
    ):
        assert text not in raw


@pytest.mark.parametrize(
    ("value", "secret", "expected"),
    [
        ("asyncpg", False, "asyncpg"),
        ("${HOST}", False, {"var": "HOST"}),
        ("${HOST:localhost}", False, {"var": "HOST", "default": "localhost"}),
        ("${HOST:}", False, {"var": "HOST", "default": ""}),
        ("https://${HOST}/v1", False, {"template": "https://${HOST}/v1"}),
        ("${A}${B}", False, {"template": "${A}${B}"}),
        (5432, False, 5432),
        (2.5, False, 2.5),
        (True, False, True),
        (None, False, None),
        (datetime.date(2026, 12, 10), False, "2026-12-10"),
        ("${PASSWORD}", True, {"var": "PASSWORD"}),
        ("${PASSWORD:hunter2}", True, {"var": "PASSWORD", "optional": True}),
        ("${PASSWORD:}", True, {"var": "PASSWORD", "optional": True}),
        ("Bearer ${TOKEN:hunter2}", True, {"vars": ["TOKEN"]}),
        ("postgresql://u:literalpass@${HOST}/db", True, {"vars": ["HOST"]}),
        ("${B}-${A:x}-${B}", True, {"vars": ["A", "B"]}),
        ("hunter2", True, {"literal": True}),
        ("${not a reference}", True, {"literal": True}),
        (271828, True, {"literal": True}),
        (2.5, True, {"literal": True}),
        (datetime.date(2026, 12, 10), True, {"literal": True}),
        ("", True, ""),
        (True, True, True),
        (None, True, None),
    ],
)
def test_each_value_is_written_by_one_rule(value: Any, secret: bool, expected: Any) -> None:
    assert collector._as_written(value, secret) == expected


def test_a_secret_key_is_known_by_name_at_any_depth() -> None:
    spec = {
        "Password": "${PW:x}",
        "sas_token": "${SAS:y}",
        "token": {"inner": "${T:z}"},
        "headers": {"X-Key": "${K:w}"},
    }
    assert collector._as_written(spec) == {
        "Password": {"var": "PW", "optional": True},
        "sas_token": {"var": "SAS", "optional": True},
        "token": {"inner": {"var": "T", "optional": True}},
        "headers": {"X-Key": {"var": "K", "default": "w"}},
    }


def test_no_literal_under_a_secret_key_reaches_the_manifest(tmp_path: Path) -> None:
    # the build stops only on a text or whole-number literal under a key of _SECRET_KEYS: these get through
    base = {k: FILES[k] for k in ("pyproject.toml", "uv.lock", "tuvl.lock")}
    root = write(
        tmp_path / "d",
        {
            **base,
            "storage/blobs.yaml": """\
                kind: Storage
                metadata: { name: blobs }
                spec:
                  provider: azure
                  account: acme
                  container: docs
                  account_key: literal-account-key-value
                  sas_token: "sv=2024-01-01&sig=literal-signature${SAS_SUFFIX}"
                """,
            "datasources/db.yaml": """\
                kind: DataSource
                metadata: { name: db }
                spec:
                  type: postgresql
                  connection: { host: "${PGHOST}", password: "literalpass-${PW_SUFFIX}" }
                ---
                kind: RedisConfig
                metadata: { name: cache }
                spec:
                  type: redis
                  connection: { host: localhost, password: 2.71828 }
                """,
        },
    )
    points = collector.collect(root).data_points
    store = points["stores"][0]["spec"]
    assert store["account_key"] == {"literal": True}
    assert store["sas_token"] == {"vars": ["SAS_SUFFIX"]}
    connections = {d["name"]: d["spec"]["connection"] for d in points["datasources"]}
    assert connections["db"]["password"] == {"vars": ["PW_SUFFIX"]}
    assert connections["cache"]["password"] == {"literal": True}
    raw = packer.canonical_json(points)
    for text in (b"literal-account-key-value", b"literal-signature", b"literalpass", b"2.71828"):
        assert text not in raw


def test_a_whole_number_under_a_password_is_written_as_a_literal() -> None:
    doc = {
        "kind": "DataSource",
        "metadata": {"name": "db"},
        "spec": {"type": "postgresql", "connection": {"host": "db", "password": 271828}},
    }
    assert collector._literal_secrets(doc) == ["spec.connection.password"]  # the build stops first
    points = collector._data_points({"datasources/db.yaml": [doc]})
    assert points["datasources"][0]["spec"]["connection"] == {
        "host": "db",
        "password": {"literal": True},
    }


def test_vector_use_needs_an_enabled_embedding_or_collection(tmp_path: Path) -> None:
    base = {k: FILES[k] for k in ("pyproject.toml", "uv.lock", "tuvl.lock")}
    only_collection = write(
        tmp_path / "a",
        {**base, "models/c.yaml": "kind: CollectionConfig\nmetadata: { name: docs }\nspec: {}\n"},
    )
    disabled = write(
        tmp_path / "b",
        {
            **base,
            "models/e.yaml": "kind: EmbeddingConfig\nenabled: false\nmetadata: { name: e }\n"
            "spec: { model: openai/text-embedding-3-small }\n",
        },
    )
    assert collector.collect(only_collection).data_points["vector"] == {
        "needed": True,
        "datasource": "",
    }
    assert collector.collect(disabled).data_points == {
        "datasources": [],
        "stores": [],
        "models": [],
        "vector": {"needed": False, "datasource": ""},
        "federation": [],
        "mcp_servers": [],
        "webhooks": [],
    }


def test_a_malformed_list_is_not_listed_and_does_not_stop_the_build(tmp_path: Path) -> None:
    base = {k: FILES[k] for k in ("pyproject.toml", "uv.lock", "tuvl.lock")}
    root = write(
        tmp_path / "c",
        {
            **base,
            "workflows/w.yaml": "kind: Workflow\nmetadata: { name: w }\nspec: { webhooks: 5 }\n",
        },
    )
    assert collector.collect(root).data_points["webhooks"] == []


def test_two_builds_give_the_same_bytes(project: Path) -> None:
    def build() -> packer.Packed:
        return packer.pack(
            collector.collect(project),
            project=collector.project_info(project),
            tuvl_version="2.2.0",
            extras=[],
            sign_key=vector.SIGN_SEED,
            encrypt_to=None,
            timestamp=vector.TIMESTAMP,
        )

    first, second = build(), build()
    assert first.manifest["runtime_summary"]["data_points"]["stores"]
    assert first.data == second.data
    assert packer.canonical_json(first.manifest) == packer.canonical_json(second.manifest)


# ── the runtime reads them back ──────────────────────────────────────────────


@pytest.fixture
def prepared(tmp_path: Path) -> Iterator[Any]:
    from tuvl.bundle.runtime import BundleRuntime

    bundle_file = runtime_project.bundle(tmp_path / "src", tmp_path / "screening.tuvlpkg")
    bundle = BundleRuntime.prepare(
        bundle_file,
        verify_key=crypto.sign_public(vector.SIGN_SEED),
        decrypt_key=vector.RECIPIENT_PRIVATE,
    )
    yield bundle
    bundle.cleanup()


def test_a_prepared_bundle_names_its_data_points(prepared: Any) -> None:
    points = prepared.data_points
    assert [(d["name"], d["primary"]) for d in points["datasources"]] == [("main", True)]
    assert points["datasources"][0]["spec"]["connection"]["password"] == {
        "var": "POSTGRES_PASSWORD"
    }
    assert points["stores"] == [] and points["vector"] == {"needed": False, "datasource": ""}


def test_a_bundle_from_before_data_points_lists_none(prepared: Any) -> None:
    older = {**prepared.manifest, "runtime_summary": {"workflows": ["screen"]}}
    assert dataclasses.replace(prepared, manifest=older).data_points == {}
