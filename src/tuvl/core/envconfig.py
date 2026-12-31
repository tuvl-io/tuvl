"""The environment a project declares: the engine's own variables and ``kind: EnvConfig``.

Two things say what the engine reads from its environment:

* the engine's own variables (``TUVL_*``, ``POSTGRES_*``), listed in :data:`ENGINE_CATALOG`;
* the project's ``EnvConfig`` documents, which declare its own variables with a description and
  whether they are secret or required.

A production server refuses to start while a variable declared ``required`` is missing
(:func:`check_at_boot`). Scanning a project for ``${VAR}`` references, the inventory that Insight shows, the
``.env.example`` that ``tuvl ship`` writes and writing ``.env`` are tooling: see
:mod:`tuvl_insight.envconfig_tools`.

A secret is declared, never given a value in YAML: it has a name and metadata only, and its value
lives in ``.env`` locally and in the Secret in the cluster. A non-secret may carry a ``default``.
The order of resolution stays the one the engine already uses: real environment, then ``.env``,
then the declared default.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from tuvl.core import env as runtime_env
from tuvl.core.logger import logger

ENV_CONFIG_KIND = "EnvConfig"


VARIABLE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class EnvVar:
    name: str
    description: str = ""
    secret: bool = False
    required: bool = False
    default: str | None = None
    example: str | None = None
    group: str = "project"
    #: read once, on the first boot of a database (the value does nothing afterwards)
    first_boot: bool = False


def _v(name: str, description: str, **kw: Any) -> tuple[str, EnvVar]:
    return name, EnvVar(name, description, group=kw.pop("group", "engine"), **kw)


#: Variables the engine itself reads. Dev-only ones (``TUVL_DEV_*``) are set by the CLI and left out.
ENGINE_CATALOG: dict[str, EnvVar] = dict(
    [
        _v(
            "TUVL_ENV",
            "`development` for readable logs, `production` for JSON logs and strict boot checks.",
            default="production",
        ),
        _v(
            "APP_NAME",
            "The application's name: the title of its API, the answer at `/` and the heading of the "
            "OpenID provider's sign-in pages.",
            default="tuvl",
        ),
        _v(
            "TUVL_SIGNING_KEY",
            "Ed25519 private key (64 hex characters) that signs access tokens. Make one with `tuvl generate key`.",
            secret=True,
            required=True,
        ),
        _v(
            "TUVL_SIGNING_KEY_PREVIOUS",
            "Retired Ed25519 private key(s), 64 hex characters each, comma-separated: they sign nothing but "
            "still verify tokens issued before a rotation. Remove them once the token lifetime has passed.",
            secret=True,
        ),
        _v(
            "TUVL_LLM_MAX_CONNECTIONS",
            "Most simultaneous connections the model client opens; calls past it wait. Unset: no cap.",
        ),
        _v(
            "TUVL_TOKEN_TTL_SECONDS",
            "Access-token lifetime in seconds; 0 disables expiry (not recommended).",
            default="86400",
        ),
        _v(
            "TUVL_BOOTSTRAP_ADMIN_EMAIL",
            "Email of the first administrator, created on the first boot of an empty IAM database.",
            first_boot=True,
            group="iam",
        ),
        _v(
            "TUVL_BOOTSTRAP_ADMIN_PASSWORD",
            "Password of the first administrator. Prefer the `_FILE` variant with a mounted secret.",
            secret=True,
            first_boot=True,
            group="iam",
        ),
        _v(
            "TUVL_BOOTSTRAP_ADMIN_PASSWORD_FILE",
            "Path of a file holding the first administrator's password; wins over the plain variable.",
            first_boot=True,
            group="iam",
        ),
        _v("POSTGRES_HOST", "PostgreSQL host.", group="database", default="localhost"),
        _v("POSTGRES_PORT", "PostgreSQL port.", group="database", default="5432"),
        _v("POSTGRES_DB", "PostgreSQL database name.", group="database", default="tuvl"),
        _v("POSTGRES_USER", "PostgreSQL user.", group="database", default="postgres"),
        _v("POSTGRES_PASSWORD", "PostgreSQL password.", secret=True, group="database"),
        _v(
            "POSTGRES_RO_HOST",
            "Read-replica host; reads use the primary when unset.",
            group="database",
        ),
        _v(
            "TUVL_LOGIN_IP_FAILURES",
            "Failed password attempts one client address may make in 15 minutes before it waits; 0 turns the "
            "per-address limit off (the per-login wait stays). Behind a proxy, set `--forwarded-allow-ips`.",
            default="30",
            group="iam",
        ),
        _v(
            "TUVL_SESSION_CACHE_SECONDS",
            'Seconds a worker trusts its own answer to "is this token still good?" when revocations and session '
            "ends are kept in Postgres (no Redis datasource); 0 asks the database on every request.",
            default="5.0",
            group="iam",
        ),
        _v(
            "TUVL_REQUIRE_REDIS",
            "Refuse to start when a configured Redis is unreachable, instead of keeping sessions and sign-in "
            "state in Postgres.",
            default="false",
        ),
        _v(
            "TUVL_REDIS_KEY_PREFIX",
            "Start of every key tuvl writes to Redis, for a Redis user limited to one prefix (`acme:tuvl:` for "
            "`acme:*`). Letters, digits, `_ - . :`, up to 64 characters, ending in `:`.",
            default="tuvl:",
        ),
        _v(
            "TUVL_REQUIRE_TENANT_CONTEXT",
            "In multi-tenant mode, fail a request that reaches the database without a tenant.",
            default="true",
        ),
        _v(
            "TUVL_ROLE",
            "What this process does with runs: `all`, `api` (HTTP and synchronous runs only) or `worker` (queue only).",
            default="all",
        ),
        _v("TUVL_WORKER_CONCURRENCY", "Runs one worker executes at once.", default="8"),
        _v(
            "TUVL_RUN_RETENTION_DAYS",
            "Runs that ended more than this many days ago are removed, with their journal, checkpoints, approvals, "
            "webhook deliveries and drafts, by the worker's sweep. 0: never. Uploaded files are not touched.",
            default="0",
        ),
        _v(
            "TUVL_WORKER_STALL_SECONDS",
            "`/health` fails when the worker (or the webhook dispatcher) has made no poll attempt for this many "
            "seconds.",
            default="300.0",
        ),
        _v(
            "TUVL_SCHEDULER_ENABLED",
            "Run the cron scheduler for workflows with `trigger.schedule`.",
            default="true",
        ),
        _v(
            "TUVL_SCHEDULE_TIMEZONE",
            "IANA time zone a schedule's cron is read in when `trigger.schedule.timezone` names none.",
            default="UTC",
            example="Asia/Riyadh",
        ),
        _v(
            "TUVL_SCHEDULE_CATCH_UP_SECONDS",
            "At start, run each schedule's latest slot once when it passed at most this many seconds ago; 0: skip it.",
            default="0.0",
        ),
        _v(
            "TUVL_WEBHOOKS_ENABLED",
            "Deliver the notifications workflows declare in `spec.webhooks`.",
            default="false",
        ),
        _v(
            "TUVL_OUTBOUND_PROXY",
            "`http://host:port` proxy for webhook deliveries and for a `tool: http` host that comes from a `{{ }}` value. "
            "Set, the proxy's allow-list decides which hosts are reached; empty, tuvl resolves, checks and pins the address.",
        ),
        _v(
            "TUVL_SHUTDOWN_DRAIN_SECONDS",
            "Seconds the worker waits for running runs at shutdown.",
            default="20.0",
        ),
        _v(
            "TUVL_MCP_IDLE_SECONDS",
            "Seconds an unused MCP session stays open for reuse; 0 opens one per call.",
            default="300.0",
        ),
        _v(
            "TUVL_ALLOWED_HOSTS",
            "Comma-separated IPs or CIDR ranges allowed to reach the engine remotely (localhost is always allowed).",
            example="10.0.0.0/8,192.168.1.5",
        ),
        _v(
            "TUVL_CORS_ORIGINS",
            "Comma-separated browser origins allowed to call the API, as `scheme://host[:port]`; none sends no CORS headers.",
            example="https://app.example.com",
        ),
        _v(
            "TUVL_MAX_BODY_BYTES",
            "Largest request body in bytes; a larger one is `413`. An upload to a trigger is bounded by the "
            "trigger's upload settings instead. 0 turns the cap off.",
            default="1048576",
        ),
        _v(
            "TUVL_EXPOSE_ERRORS",
            "Whether a run's error text goes to an anonymous caller (no token, public trigger). Unset: only in "
            "development; otherwise the caller gets the error type and the run id and the text stays in the journal.",
            example="false",
        ),
        _v(
            "TUVL_HTTP_TOOL_MAX_BYTES",
            "Largest response body in bytes a `tool: http` step reads; a larger one ends the step with `too_large`.",
            default="10485760",
        ),
        _v(
            "TUVL_SERVE_UI",
            "Serve the web UI a bundle carries on the API's origin; `false` when the host serves the files itself.",
            default="true",
        ),
        _v(
            "TUVL_UI_FRAME_ANCESTORS",
            "Comma-separated origins (`scheme://host[:port]`) that may show the served web UI in a frame; none: "
            "no site may (`X-Frame-Options: DENY`, `frame-ancestors 'none'`).",
            example="https://portal.example.com",
        ),
        _v(
            "TUVL_API_EXPOSE",
            "Comma-separated system route groups to mount: auth, iam, roles, admin, artifacts, system. Overrides `spec.api.expose`.",
        ),
        _v(
            "TUVL_API_DOCS",
            "What /docs shows: `off`, `workflows` or `all`. Overrides `spec.api.docs`.",
        ),
        _v(
            "TUVL_EXPOSE_MODEL_CRUD",
            "Mount the generated /models routes. Overrides `spec.api.expose_model_crud`.",
        ),
        _v("TUVL_TELEMETRY_ENABLED", "Export OpenTelemetry spans in production.", default="true"),
        _v("TUVL_OTLP_ENDPOINT", "OTLP collector endpoint.", default="http://localhost:4318"),
        _v(
            "TUVL_OTLP_PROTOCOL",
            "OTLP protocol: `http/protobuf` or `grpc` (needs the `otel-grpc` extra).",
            default="http/protobuf",
        ),
        _v(
            "OTEL_EXPORTER_OTLP_ENDPOINT",
            "Standard OpenTelemetry endpoint; wins over TUVL_OTLP_ENDPOINT.",
        ),
        _v(
            "OTEL_EXPORTER_OTLP_PROTOCOL",
            "Standard OpenTelemetry protocol; wins over TUVL_OTLP_PROTOCOL.",
        ),
        _v(
            "TUVL_TELEMETRY_EXPORTER",
            "`otlp` sends spans and metrics to the collector; `none` keeps tracing and the trace ids in "
            "log lines but sends nothing.",
            default="otlp",
        ),
        _v(
            "OTEL_TRACES_EXPORTER",
            "Standard OpenTelemetry exporter; `none` selects none when TUVL_TELEMETRY_EXPORTER is not set.",
        ),
        _v("TUVL_SERVICE_NAME", "Service name attached to every span.", default="tuvl"),
        _v(
            "TUVL_DEFAULT_EMBEDDING",
            "Embedding model for a collection that names none, as `provider/model`.",
            default="openai/text-embedding-3-small",
            group="models",
        ),
        _v(
            "TUVL_DEFAULT_EMBEDDING_DIMENSIONS",
            "Vector size of that embedding model.",
            default="1536",
            group="models",
        ),
        _v(
            "LLM_DEFAULT_MODEL",
            "Model used when a workflow names none.",
            default="ollama/llama3",
            group="models",
        ),
        _v(
            "OLLAMA_BASE_URL",
            "Ollama server URL.",
            default="http://localhost:11434",
            group="models",
        ),
        _v("OPENAI_API_KEY", "OpenAI API key.", secret=True, group="models"),
        _v("ANTHROPIC_API_KEY", "Anthropic API key.", secret=True, group="models"),
        _v(
            "TUVL_AGENT_TOOL_TIMEOUT_S",
            "Ceiling in seconds for one loop tool call; 0 disables it.",
            default="300.0",
        ),
        _v(
            "TUVL_AGENT_JUDGE_TIMEOUT_S",
            "Timeout in seconds for one supervisor judge verdict.",
            default="30.0",
        ),
        _v(
            "TUVL_OAUTH_BASE_URL",
            "Public base URL used to build OAuth2 redirect URIs.",
            default="http://localhost:8885",
            group="federation",
        ),
        _v(
            "TUVL_OAUTH_UI_REDIRECT_URL",
            "Where the browser goes after an OAuth2 login, with `?token=` appended.",
            group="federation",
        ),
        _v(
            "TUVL_OAUTH_STATE_COOKIE",
            "A browser sign-in through a provider must finish in the browser that started it (a cookie bound to the "
            "state). Turn it off only for a client that cannot keep cookies between the two requests.",
            default="true",
            group="federation",
        ),
        _v(
            "TUVL_OIDC_ISSUER",
            "This application's public https address as an OpenID provider (central IAM); unset: not a provider.",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_RSA_KEY",
            "PEM RSA private key that signs the provider's RS256 ID tokens; required in production with "
            "`TUVL_OIDC_ISSUER`. Make one with `tuvl generate key --type oidc-rsa`.",
            secret=True,
            group="iam",
        ),
        _v(
            "TUVL_OIDC_SESSION_HOURS",
            "How long a browser stays signed in at the provider.",
            default="12",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_SESSION_IDLE_MINUTES",
            "Idle minutes after which a provider session ends; 0: no idle limit.",
            default="120",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_ACCESS_TOKEN_SECONDS",
            "Lifetime in seconds of the access and ID tokens a client receives.",
            default="600",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_REFRESH_TOKEN_DAYS",
            "Most days a refresh token lives; it also ends with the provider session.",
            default="14",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_INVITE_WORKFLOW",
            "The workflow of this project that sends a set-password link to a user a client or an "
            "administrator has invited; unset: clients cannot create users.",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_HELP_TEXT",
            "One line under the provider's sign-in form, such as whom to ask for access.",
            group="iam",
        ),
        _v(
            "TUVL_OIDC_HELP_URL",
            "An https address the help line of the sign-in form links to.",
            group="iam",
        ),
    ]
)


#: variables declared by ``EnvConfig`` documents; cleared and refilled by ``load_all_configs``
MANIFEST: dict[str, EnvVar] = {}


_FIELDS = {"name", "description", "secret", "required", "default", "example"}


def parse_env_config(data: dict[str, Any]) -> list[EnvVar]:
    """The variables of one ``EnvConfig`` document; ``ValueError`` says what is wrong."""
    spec = data.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("spec must be a mapping with a `variables` list")
    extra = set(spec) - {"variables"}
    if extra:
        raise ValueError(f"unknown spec field(s): {', '.join(sorted(extra))}")
    items = spec.get("variables")
    if not isinstance(items, list) or not items:
        raise ValueError("spec.variables must be a non-empty list")
    out: list[EnvVar] = []
    seen: set[str] = set()
    for i, raw in enumerate(items):
        where = f"spec.variables[{i}]"
        if not isinstance(raw, dict):
            raise ValueError(f"{where} must be a mapping with a `name`")
        unknown = set(raw) - _FIELDS
        if unknown:
            raise ValueError(f"{where} has unknown field(s): {', '.join(sorted(unknown))}")
        name = raw.get("name")
        if not isinstance(name, str) or not VARIABLE_NAME.match(name):
            raise ValueError(
                f"{where}.name must be an environment variable name such as MY_API_KEY"
            )
        if name in seen:
            raise ValueError(f"{where}: '{name}' is declared twice")
        seen.add(name)
        for flag in ("secret", "required"):
            if flag in raw and not isinstance(raw[flag], bool):
                raise ValueError(f"{where}.{flag} must be true or false")
        for text in ("description", "default", "example"):
            if raw.get(text) is not None and not isinstance(raw[text], (str, int, float, bool)):
                raise ValueError(f"{where}.{text} must be a scalar")
        default = None if raw.get("default") is None else str(raw["default"])
        if raw.get("secret") and default is not None:
            raise ValueError(
                f"{where}: '{name}' is secret and has a default; a secret is declared without a "
                "value (its value lives in .env or the cluster Secret)"
            )
        if raw.get("required") and default is not None:
            raise ValueError(f"{where}: '{name}' is required and has a default; pick one")
        example = raw.get("example")
        out.append(
            EnvVar(
                name=name,
                description=str(raw.get("description") or ""),
                secret=bool(raw.get("secret", False)),
                required=bool(raw.get("required", False)),
                default=default,
                example=None if example is None else str(example),
            )
        )
    return out


def register_env_config_from_dict(data: dict[str, Any], filename: str = "<unknown>") -> None:
    try:
        variables = parse_env_config(data)
    except ValueError as exc:
        raise ValueError(f"{filename}: {exc}") from exc
    for var in variables:
        if var.name in MANIFEST:
            raise ValueError(f"{filename}: '{var.name}' is already declared by another EnvConfig")
        MANIFEST[var.name] = var


def yaml_files(root: Path) -> Iterator[Path]:
    """The project's YAML documents, without the `deploy/` directory that `tuvl ship` writes."""
    from tuvl.core.config_loader import walk_yaml_files

    for path in walk_yaml_files(root):
        if "deploy" not in path.relative_to(root).parts[:-1]:
            yield path


def load_manifest(project_dir: Path) -> dict[str, EnvVar]:
    """The variables the project's ``EnvConfig`` files declare, read from disk now.

    Unlike :data:`MANIFEST` (filled once at boot) this follows edits made while the server runs;
    a malformed or duplicated declaration is left out here and reported by ``tuvl lint project``.
    """
    root = Path(project_dir).resolve()
    out: dict[str, EnvVar] = {}
    for path in yaml_files(root):
        try:
            documents = [d for d in yaml.safe_load_all(path.read_text()) if d is not None]
        except (yaml.YAMLError, OSError, UnicodeDecodeError):
            continue
        for document in documents:
            if not isinstance(document, dict) or document.get("kind") != ENV_CONFIG_KIND:
                continue
            try:
                variables = parse_env_config(document)
            except ValueError:
                continue
            for var in variables:
                out.setdefault(var.name, var)
    return out


def dotenv_path(project_dir: Path) -> Path:
    return Path(project_dir) / ".env"


def read_dotenv(project_dir: Path) -> dict[str, str]:
    from dotenv import dotenv_values

    path = dotenv_path(project_dir)
    if not path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(path).items() if v is not None}


class EnvConfigError(RuntimeError):
    """A production server was started without a variable the project declared required."""


def missing_required(environ: Mapping[str, str] | None = None) -> list[str]:
    environ = runtime_env.environ() if environ is None else environ
    return [
        name
        for name, var in MANIFEST.items()
        if var.required and var.default is None and not environ.get(name)
    ]


def check_at_boot(*, production: bool, environ: Mapping[str, str] | None = None) -> None:
    """Production refuses to start without a variable the project declared `required`; development warns."""
    missing = missing_required(environ)
    if not missing:
        return
    if production:
        raise EnvConfigError(
            "refusing to start — required environment variable(s) not set: "
            + ", ".join(missing)
            + " (declared by the project's EnvConfig)"
        )
    for name in missing:
        logger.warning("env.required_missing", variable=name)
