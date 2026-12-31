import os
import re
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote_plus

import yaml
from pydantic import computed_field, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from tuvl.core import env as runtime_env
from tuvl.core.logger import logger

# An embedding host (a bundle runtime) passes its environment explicitly at start.
_HOSTED = runtime_env.host_mode()

# The project directory is set by the CLI via TUVL_PROJECT_DIR.
# Falls back to CWD so the engine still works when run directly.
_PROJECT_DIR = Path("." if _HOSTED else os.environ.get("TUVL_PROJECT_DIR", ".")).resolve()

# Load .env from the project directory before Settings is instantiated.
if not _HOSTED:
    runtime_env.load_env_file(_PROJECT_DIR / ".env")


#: The values of ``TUVL_ENV`` the engine knows; any other is treated as not production.
KNOWN_ENVS = ("production", "development", "test", "staging")


_REDIS_KEY_PREFIX_RE = re.compile(r"[A-Za-z0-9_.:-]{0,63}:")

# A DNS host name or an IPv4 address: letters, digits, hyphens and dots, so nothing that can end a header value or
# add a source to a policy directive.
_FRAME_ANCESTOR_RE = re.compile(
    r"(?P<scheme>[Hh][Tt][Tt][Pp][Ss]?)://(?P<host>[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*)(?::(?P<port>[0-9]{1,5}))?"
)


def frame_ancestors(value: str) -> tuple[str, ...]:
    """The origins in *value* (comma-separated ``scheme://host[:port]``), validated; ``ValueError`` names the
    first one that is not an origin. Nothing else may reach a response header: a wildcard, a path, a quote, a
    semicolon, a space inside an origin and every control character are refused."""
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(
            "TUVL_UI_FRAME_ANCESTORS must not contain control characters or line breaks"
        )
    origins: list[str] = []
    for item in value.split(","):
        origin = item.strip(" ")
        if not origin:
            continue
        found = _FRAME_ANCESTOR_RE.fullmatch(origin)
        if found is None or (found["port"] is not None and not 0 < int(found["port"]) < 65536):
            raise ValueError(
                f"TUVL_UI_FRAME_ANCESTORS entry {origin[:60]!r} is not an origin: write "
                "scheme://host[:port] (http or https), comma-separated, with no path, wildcard, quote, "
                "semicolon or space"
            )
        normal = f"{found['scheme'].lower()}://{found['host'].lower()}" + (
            f":{int(found['port'])}" if found["port"] else ""
        )
        if normal not in origins:
            origins.append(normal)
    return tuple(origins)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_DIR / ".env"),
        env_file_encoding="utf-8",
        secrets_dir="/run/secrets" if Path("/run/secrets").is_dir() else None,
        extra="ignore",
    )

    # ── General ───────────────────────────────────────────────────────────────
    app_name: str = "tuvl"
    debug: bool = False

    # ── Project directory (set by CLI) ────────────────────────────────────────
    tuvl_project_dir: str = str(_PROJECT_DIR)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def project_dir(self) -> Path:
        return Path(self.tuvl_project_dir).resolve()

    @computed_field  # type: ignore[prop-decorator]
    @property
    def configs_dir(self) -> Path:
        return self.project_dir

    # ── Per-kind directory resolution (reads config.yaml if present) ──────────
    #   Default mapping (matches tuvl init scaffold):
    _DEFAULT_DIRS: dict[str, str] = {
        "models": "models",
        "workflows": "workflows",
        "datasources": "datasources",
        "llms": "llms",
        "nodes": "nodes",
        "federation": "federation",
        "storage": "storage",
        "artifacts": "artifacts",
        # embeddings.yaml and collections.yaml live inside the models dir
        "embeddings": "models",
        "collections": "models",
    }

    @cached_property
    def _project_config(self) -> dict:
        """Lazily parse config.yaml from the project root. Empty dict if absent."""
        cfg_path = self.project_dir / "config.yaml"
        if not cfg_path.exists():
            return {}
        try:
            with cfg_path.open() as f:
                data = yaml.safe_load(f) or {}
            if data.get("kind") != "ProjectConfig":
                logger.warning(
                    "config.yaml has unexpected kind, expected ProjectConfig, ignoring",
                    kind=data.get("kind"),
                )
                return {}
            logger.debug("Project config loaded", path=str(cfg_path))
            return data
        except Exception as exc:
            logger.warning("Could not parse config.yaml", error=exc)
            return {}

    def project_config_error(self) -> str | None:
        """Why ``config.yaml`` cannot be used as written, or ``None`` (also when there is none).

        Reading it never raises (the CLI works on a project that is being fixed): a file that does not
        parse is ignored with a warning, and with it ``artifact_sources``, ``dirs`` and
        ``vector_datasource``. A production server asks here and refuses to start."""
        cfg_path = self.project_dir / "config.yaml"
        if not cfg_path.exists():
            return None
        try:
            data = yaml.safe_load(cfg_path.read_text()) or {}
        except (OSError, yaml.YAMLError) as exc:
            return f"config.yaml cannot be read: {exc}"
        if not isinstance(data, dict) or data.get("kind") != "ProjectConfig":
            return "config.yaml is not a ProjectConfig document"
        return None

    def dir_for(self, kind: str) -> Path:
        """Return the absolute directory path for a config kind.

        Resolution order:
        1. ``dirs.<kind>`` in config.yaml (relative paths resolved against project_dir)
        2. Built-in default (``<project_dir>/<kind>``)
        """
        dirs = self._project_config.get("dirs", {})
        rel = dirs.get(kind) or self._DEFAULT_DIRS.get(kind, kind)
        return (self.project_dir / rel).resolve()

    @property
    def vector_datasource(self) -> str:
        """Name of the PostgreSQL datasource used for vector storage.

        Reads ``spec.vector_datasource`` from config.yaml.  Empty string means
        "use the primary datasource" (``metadata.primary: true``).
        """
        return str(self._project_config.get("spec", {}).get("vector_datasource", ""))

    # ── PostgreSQL ────────────────────────────────────────────────────────────
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "tuvl"
    postgres_user: str = "postgres"
    postgres_password: str = "postgres"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pg_database_url_rw(self) -> str:
        pw = quote_plus(self.postgres_password)
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{pw}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def pg_database_url_ro(self) -> str:
        pw = quote_plus(self.postgres_password)
        host = self.postgres_ro_host or self.postgres_host
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{pw}"
            f"@{host}:{self.postgres_port}/{self.postgres_db}"
        )

    postgres_ro_host: str | None = None

    # ── Embeddings ────────────────────────────────────────────────────────────
    # Default embedding model used when a collection does not specify one.
    # A ``provider/model`` id of an OpenAI-compatible embeddings endpoint.
    tuvl_default_embedding: str = "openai/text-embedding-3-small"
    tuvl_default_embedding_dimensions: int = 1536

    # ── LLM ───────────────────────────────────────────────────────────────────
    llm_default_model: str = "ollama/llama3"
    ollama_base_url: str = "http://localhost:11434"
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # ── Token / Auth ──────────────────────────────────────────────────────────
    # Access-token lifetime in seconds.  Set to 0 to disable expiry (not
    # recommended for production).  Default: 24 hours.
    tuvl_token_ttl_seconds: int = 86400
    #: Failed password attempts one client address may make in 15 minutes before it waits; 0 turns the
    #: per-address limit off (the per-login wait stays). Behind a proxy, set `--forwarded-allow-ips`.
    tuvl_login_ip_failures: int = 30
    #: A browser sign-in through a provider must finish in the browser that started it (a cookie bound to the
    #: state); turn it off only for a client that cannot keep cookies between the two requests.
    tuvl_oauth_state_cookie: bool = True

    # How long a worker trusts its own answer to "is this token still good?" when revocations and session ends
    # are kept in Postgres (no Redis datasource). 0 asks the database on every request.
    tuvl_session_cache_seconds: float = 5.0

    # First administrator for a fresh production database (see ``tuvl.core.auth.seed``).
    # Used once: ignored when the IAM tables already hold a user or a role.
    tuvl_bootstrap_admin_email: str | None = None
    tuvl_bootstrap_admin_password: str | None = None
    tuvl_bootstrap_admin_password_file: str | None = None

    # ── Multi-tenancy safety net ──────────────────────────────────────────
    # When the deployment mode is multi_tenant (locked via ``tuvl init
    # --multi-tenant``) and this flag is true, any request that reaches
    # ``get_session`` without ``current_tenant_id`` set raises HTTP 500.
    # This is the host application's protection against forgetting to wire
    # the tenant-extraction dependency on a new route.
    # Auto-defaults to ``true`` whenever multi_tenant mode is active; set
    # explicitly to ``false`` to opt out (not recommended).
    tuvl_require_tenant_context: bool = True

    # ── Testing / LLM-as-a-Judge ──────────────────────────────────────────
    # Default judge model used by ``tuvl run tests`` when a test case does not
    # specify its own ``judge_model``.  Override with TUVL_TEST_JUDGE env var.
    # Empty string means "no judge configured" — evaluations without a
    # per-evaluation judge_model will be skipped rather than calling an LLM.
    tuvl_test_judge: str = ""

    # ── Loop agents ───────────────────────────────────────────────────────
    # Timeout for one supervisor LLM-judge verdict. Without it the client's
    # default (600s) applies and a hung judge stalls supervision.
    tuvl_agent_judge_timeout_s: float = 30.0
    # Ceiling for a single loop tool call — a hung tool otherwise stalls the
    # loop, since control requests land between calls. 0 disables it.
    tuvl_agent_tool_timeout_s: float = 300.0

    # ── Telemetry (OpenTelemetry) ─────────────────────────────────────────
    # Set to true to enable OTLP span export in production mode.
    # Has no effect in dev mode (TUVL_DEV_MODE=true).
    tuvl_telemetry_enabled: bool = True

    # Runtime environment — controls log renderer:
    #   "development" → structlog ConsoleRenderer (coloured, human-readable)
    #   "production"  → structlog JSONRenderer (strict JSONL, one line per event)
    tuvl_env: str = "production"

    # Token revocation, session end and OAuth state live in Redis where a Redis
    # datasource is deployed and in the primary database otherwise, so they reach
    # every worker either way.  Set this to ``true`` in production to fail the boot
    # if a configured Redis datasource is unreachable, instead of using the database.
    tuvl_require_redis: bool = False
    #: Start of every key tuvl writes to Redis (``<prefix>blacklist:``, ``<prefix>sessions-ended:``,
    #: ``<prefix>oauth_state:``, ``<prefix>oauth_device:``). A Redis user limited to ``acme:*`` needs
    #: ``acme:tuvl:``. The default keeps the keys a running deployment already holds.
    tuvl_redis_key_prefix: str = "tuvl:"

    @field_validator("tuvl_redis_key_prefix")
    @classmethod
    def _redis_key_prefix_ok(cls, value: str) -> str:
        if not _REDIS_KEY_PREFIX_RE.fullmatch(value):
            raise ValueError(
                "TUVL_REDIS_KEY_PREFIX must be 1 to 64 characters of letters, digits, '_', '-', '.' "
                "and ':', and end with ':'"
            )
        return value

    # In-process cron scheduler for workflows with ``trigger.schedule``.
    # Single-fire across workers is enforced via Postgres advisory locks.
    tuvl_scheduler_enabled: bool = True
    #: The IANA time zone a schedule's cron is read in when the schedule names none.
    tuvl_schedule_timezone: str = "UTC"
    #: At start, the latest slot of each schedule still runs (once) when it passed at most this many
    #: seconds ago; 0: a slot missed while no process ran is skipped.
    tuvl_schedule_catch_up_seconds: float = 0.0
    #: Seconds the worker waits for running runs at shutdown before interrupting them.
    tuvl_shutdown_drain_seconds: float = 20.0
    #: Seconds an unused MCP session of a ``tool`` agent (``use: mcp``) stays open for reuse;
    #: 0 opens a new session for every call.
    tuvl_mcp_idle_seconds: float = 300.0
    #: Deliver the notifications workflows declare in ``spec.webhooks`` (off unless turned on).
    tuvl_webhooks_enabled: bool = False
    #: What this process does with 2.0 runs: serve HTTP and execute (all),
    #: serve HTTP and run synchronous requests only (api), or poll the queue
    #: without HTTP triggers mattering (worker).
    tuvl_role: Literal["all", "api", "worker"] = "all"
    tuvl_worker_concurrency: int = 8
    #: Runs that ended more than this many days ago are removed, with their journal, checkpoints, approvals,
    #: webhook deliveries and drafts, a batch at a time by the worker's sweep. 0 (the default): never.
    #: Uploaded files are not touched (``tuvl prune runs --with-uploads``).
    tuvl_run_retention_days: int = 0
    #: ``/health`` fails when the worker has made no poll attempt for this long (a hung loop, not a database outage)
    tuvl_worker_stall_seconds: float = 300.0
    #: Largest request body in bytes; larger is 413. An upload to a trigger is bounded by the trigger's
    #: upload settings instead. 0 turns the cap off.
    tuvl_max_body_bytes: int = 1_048_576
    #: Whether a run's error text goes to an anonymous caller (no token, public trigger). Unset: only in dev
    #: mode; otherwise the caller gets the error type and the run id, and the text stays in the journal.
    tuvl_expose_errors: bool | None = None
    #: Largest response body (bytes) a ``tool: http`` step reads; a larger one ends the step with ``too_large``.
    tuvl_http_tool_max_bytes: int = 10 * 1024 * 1024
    #: An ``http://host:port`` forward proxy for webhook deliveries and for the ``tool: http`` host that arrives
    #: through ``{{ }}``. Set, those two stop resolving names themselves and the proxy's allow-list decides which
    #: hosts are reached. ``HTTPS_PROXY`` is never read for them. Empty (the default): resolve, check, pin.
    tuvl_outbound_proxy: str = ""

    # OTLP collector endpoint (Jaeger, Grafana Tempo, etc.). The default protocol
    # is OTLP over HTTP (port 4318); "grpc" needs the ``tuvl[otel-grpc]`` extra.
    # Accepts the OTel standard env vars OTEL_EXPORTER_OTLP_ENDPOINT and
    # OTEL_EXPORTER_OTLP_PROTOCOL *and* the TUVL_OTLP_* aliases.
    tuvl_otlp_endpoint: str = "http://localhost:4318"
    otel_exporter_otlp_endpoint: str = ""  # standard OTel env var alias
    tuvl_otlp_protocol: str = "http/protobuf"
    otel_exporter_otlp_protocol: str = ""  # standard OTel env var alias
    # "otlp" (default; unset means otlp) sends spans and metrics to the collector; "none" keeps the tracer
    # and the trace ids in log lines but sends nothing. OTEL_TRACES_EXPORTER=none selects none when
    # TUVL_TELEMETRY_EXPORTER is not set.
    tuvl_telemetry_exporter: str = ""
    otel_traces_exporter: str = ""  # standard OTel env var alias

    @computed_field  # type: ignore[prop-decorator]
    @property
    def otlp_endpoint(self) -> str:
        """Resolved OTLP endpoint — standard OTel env var takes precedence."""
        return self.otel_exporter_otlp_endpoint or self.tuvl_otlp_endpoint

    @computed_field  # type: ignore[prop-decorator]
    @property
    def otlp_protocol(self) -> str:
        """Resolved OTLP protocol — standard OTel env var takes precedence."""
        return self.otel_exporter_otlp_protocol or self.tuvl_otlp_protocol

    @computed_field  # type: ignore[prop-decorator]
    @property
    def telemetry_exporter(self) -> str:
        """``TUVL_TELEMETRY_EXPORTER``, else ``none`` for ``OTEL_TRACES_EXPORTER=none``; empty when neither is set."""
        own = self.tuvl_telemetry_exporter.strip().lower()
        if own:
            return own
        return "none" if self.otel_traces_exporter.strip().lower() == "none" else ""

    # Service name attached to every span.  Useful when multiple tuvl
    # instances report to the same collector.
    tuvl_service_name: str = "tuvl"

    # ── Dev mode (set only by tuvl CLI, never in .env) ────────────────────
    tuvl_dev_mode: bool = False
    tuvl_dev_api_key: str = ""
    tuvl_dev_port: int = 8885
    dev_session_file: str = ".tuvl/.dev-session"
    #: Name of a request header that a front in charge of sign-in sets after its own check. In dev mode, with
    #: auto login on, a request carrying it with a value gets the Insight index the way a local one does.
    tuvl_dev_trusted_subject_header: str = ""

    # ── Access control ────────────────────────────────────────────────────────
    # Overrides spec.api.expose_model_crud in .tuvl/system.yaml when set;
    # unset (None) defers to the YAML. Ops kill-switch for the /models/* CRUD API.
    tuvl_expose_model_crud: bool | None = None
    # Override spec.api.expose / spec.api.docs in .tuvl/system.yaml when set.
    # TUVL_API_EXPOSE is a comma-separated list of system route groups to mount
    # (auth, runs, admin, artifacts, system); TUVL_API_DOCS is off | workflows | all.
    tuvl_api_expose: str | None = None
    tuvl_api_docs: str | None = None
    #: Serve the web UI a bundle carries on the API's origin; off for a host that serves the files itself.
    tuvl_serve_ui: bool = True
    #: Origins (``https://portal.example.com``, comma-separated) that may show the served web UI in a frame. Empty:
    #: none may (``X-Frame-Options: DENY`` and ``frame-ancestors 'none'``).
    tuvl_ui_frame_ancestors: str = ""
    # Browser origins allowed to call the API (comma-separated, e.g. "https://app.example.com").
    # Overrides spec.api.cors_origins; unset defers to the YAML, and none means no CORS headers.
    tuvl_cors_origins: str | None = None
    # When false the dev server mounts only what a production server would, instead of every
    # system route group. Overrides spec.api.dev_expose_all; unset defers to the YAML (default true).
    tuvl_dev_expose_all: bool | None = None
    # Comma-separated IPs / CIDR ranges permitted to access the engine remotely.
    # Localhost (127.0.0.0/8, ::1) is always allowed regardless of this value.
    # Example: "192.168.1.0/24,10.0.0.5"
    tuvl_allowed_hosts: str = ""
    # ── OpenID provider (central IAM) ────────────────────────────────
    #: This engine's public address as an OpenID provider (``https://iam.corp.example``); empty: not a provider.
    #: Clients are the project's ``kind: OIDCClient`` documents.
    tuvl_oidc_issuer: str = ""
    #: How long a browser stays signed in at the provider, and how long it may sit idle (0: no idle limit).
    tuvl_oidc_session_hours: int = 12
    tuvl_oidc_session_idle_minutes: int = 120
    #: Lifetime of the access and ID tokens a client receives; refresh tokens live while the session does,
    #: at most this many days.
    tuvl_oidc_access_token_seconds: int = 600
    tuvl_oidc_refresh_token_days: int = 14
    #: The workflow of this project that delivers an invitation (a client's ``POST /oidc/users``, an
    #: administrator's invite with ``deliver``). It is started with ``{invitation_id}``; empty: no delivery.
    tuvl_oidc_invite_workflow: str = ""
    #: One line under the provider's sign-in form, and the https address it links to (both optional).
    tuvl_oidc_help_text: str = ""
    tuvl_oidc_help_url: str = ""

    # ── OAuth2 / Federation ─────────────────────────────────────────
    # Public base URL used to construct OAuth2 redirect_uri values.
    # Must match what you register in the provider's console.
    tuvl_oauth_base_url: str = "http://localhost:8885"

    # After a successful OAuth2 login the server will redirect the browser to
    # this URL with ?token=<jwt> appended.  When unset the callback
    # returns raw JSON (useful for server-side / CLI flows).
    tuvl_oauth_ui_redirect_url: str = ""

    # Google OAuth2
    tuvl_oauth_google_client_id: str = ""
    tuvl_oauth_google_client_secret: str = ""

    # GitHub OAuth2
    tuvl_oauth_github_client_id: str = ""
    tuvl_oauth_github_client_secret: str = ""

    # Microsoft / Azure AD OAuth2
    tuvl_oauth_microsoft_client_id: str = ""
    tuvl_oauth_microsoft_client_secret: str = ""
    # Tenant: "common" (any MS account), "organizations", or a specific tenant UUID.
    tuvl_oauth_microsoft_tenant_id: str = "common"

    @field_validator("tuvl_ui_frame_ancestors")
    @classmethod
    def _ui_frame_ancestors_ok(cls, value: str) -> str:
        frame_ancestors(value)
        return value

    @field_validator("tuvl_schedule_timezone")
    @classmethod
    def _schedule_timezone(cls, value: str) -> str:
        from tuvl.schedules import is_zone

        value = value.strip() or "UTC"
        if value != "UTC" and not is_zone(value):
            raise ValueError("not an IANA time zone name, such as Europe/Berlin or UTC")
        return value

    @property
    def is_production(self) -> bool:
        """``TUVL_ENV`` names production. Case and padding do not matter; anything else is not production."""
        return self.tuvl_env.strip().lower() == "production"

    @property
    def env_is_known(self) -> bool:
        return self.tuvl_env.strip().lower() in KNOWN_ENVS


class _ExplicitSettings(Settings):
    """Settings from given values and defaults only: no ``os.environ``, ``.env`` or secrets dir."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        *_sources: PydanticBaseSettingsSource,
        **_kw: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


settings: Settings = _ExplicitSettings() if _HOSTED else Settings()


def use_project(project_dir: Path | str) -> None:
    """Point this process at *project_dir*: its ``.env``, the environment and
    the live ``settings`` (created at import, so setting the variable alone is
    too late)."""
    path = str(Path(project_dir).resolve())
    runtime_env.load_env_file(Path(path) / ".env")  # the project's own variables; real env wins
    os.environ["TUVL_PROJECT_DIR"] = path
    settings.tuvl_project_dir = path
    settings.__dict__.pop("_project_config", None)


def settings_from(env: Mapping[str, str], **overrides: Any) -> Settings:
    """A ``Settings`` built from *env* (names matched case-insensitively) and *overrides* alone."""
    fields = set(Settings.model_fields)
    values: dict[str, Any] = {k.lower(): v for k, v in env.items() if k.lower() in fields}
    values.update(overrides)
    return _ExplicitSettings(**values)


def replace_settings(new: Settings) -> dict[str, Any]:
    """Copy *new* into the live ``settings`` (imported by name everywhere); returns the old values."""
    old = {name: getattr(settings, name) for name in Settings.model_fields}
    for name in Settings.model_fields:
        setattr(settings, name, getattr(new, name))
    settings.__dict__.pop("_project_config", None)
    return old


def restore_settings(old: Mapping[str, Any]) -> None:
    for name, value in old.items():
        setattr(settings, name, value)
    settings.__dict__.pop("_project_config", None)
