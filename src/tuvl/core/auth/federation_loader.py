"""Loader for federation provider YAML files.

Each YAML in the project's ``federation/`` directory must have:

    kind: FederationProvider
    version: v1
    metadata:
      name: google          # matches the URL param: /auth/oauth/google/...
      description: ...      # optional
    enabled: true           # default true; false disables without deleting; ${VAR:false} is read at load
    spec:
      provider: google      # google | github | microsoft | custom
      client_id: ${GOOGLE_CLIENT_ID}
      client_secret: ${GOOGLE_CLIENT_SECRET}
      # Optional overrides (defaults are built-in for google/github/microsoft)
      auth_url: https://...
      token_url: https://...
      userinfo_url: https://...
      scope: "openid email profile"
      # Microsoft-only
      tenant_id: common
      # Restrict login to users whose email domain is in this list.
      # Omit to allow any email address from the provider. The provider must have verified the
      # address; for microsoft, a tenant_id that names one tenant stands in for that.
      # allowed_domains:
      #   - example.com
      # Role to assign automatically when a new federated user logs in for the
      # first time.  The role must already exist in the IAM database.
      # Omit to leave new users unprivileged (an admin must assign roles manually).
      # default_role: member
      # GitHub only: allow only these GitHub logins (case-insensitive). Other providers have no
      # login handle, so a file that sets it for them is refused; use allowed_domains instead.
      # allowed_users: [octocat]
      # PKCE (S256) on the authorization-code flow. On by default for google and microsoft; GitHub
      # only when set to true. Set false for a custom provider that rejects it.
      # pkce: true
      # Sent as the authorization request's `prompt`: login, consent or select_account (the account
      # chooser). Omit to send none.
      # prompt: select_account

A central tuvl IAM (another tuvl app with ``TUVL_OIDC_ISSUER`` set) is ``provider: tuvl``:

    spec:
      provider: tuvl
      issuer: https://iam.corp.example     # endpoints and keys come from its discovery document
      client_id: hr                        # this module's OIDCClient name at the provider
      client_secret: ${CENTRAL_CLIENT_SECRET}
      publish_roles: true                  # send this module's roles to the provider at startup
      sync_roles: true                     # default: the provider decides who holds them
      local_login: off                     # default; admins or all re-open /auth/token
"""

from __future__ import annotations

import pathlib
import re
from typing import Any
from urllib.parse import urlsplit

import yaml

from tuvl.core import env as runtime_env
from tuvl.core.logger import logger

# Registry: name → resolved YAML dict
FEDERATION_REGISTRY: dict[str, dict[str, Any]] = {}
#: name → the file it came from, to name both files when a second one defines the same provider
FEDERATION_SOURCES: dict[str, str] = {}
#: name (or file) → why a ``provider: tuvl`` document could not be loaded. Such an application is meant to
#: sign in through a central IAM: without the provider it must not fall back to password sign-in.
FEDERATION_FAILED: dict[str, list[str]] = {}

_ENV_PATTERN = re.compile(r"\$\{([^}:]+)(?::([^}]*))?\}")

PROVIDER_TYPES = ("google", "github", "microsoft", "custom", "tuvl")
#: OpenID Connect's ``none`` is left out: its usual answer is an error, which the callback cannot finish.
PROMPTS = ("login", "consent", "select_account")
_TOP_FIELDS = frozenset({"kind", "version", "metadata", "enabled", "spec"})
_SPEC_FIELDS = frozenset(
    {
        "provider",
        "client_id",
        "client_secret",
        "auth_url",
        "token_url",
        "userinfo_url",
        "scope",
        "tenant_id",
        "allowed_domains",
        "allowed_users",
        "default_role",
        "pkce",
        "prompt",
        "issuer",
        "publish_roles",
        "sync_roles",
        "local_login",
    }
)
#: Microsoft ``tenant_id`` values that accept accounts of more than one organization; the last is the id of
#: the tenant that holds all personal accounts.
_SHARED_TENANTS = frozenset(
    {"", "common", "organizations", "consumers", "9188040d-6c67-4c5b-b112-36a304b66dad"}
)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _is_endpoint(url: Any) -> bool:
    """https, or plain http to this machine (a provider stand-in in development)."""
    if not isinstance(url, str) or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return False
    # the part before an "@" is not the host: http://localhost:@elsewhere is elsewhere
    if not host or parts.username is not None or parts.password is not None:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL_HOSTS)


def enabled_problem(value: Any, *, as_written: bool = False) -> str | None:
    """Why *value* cannot be a document's ``enabled`` (``None``: it can). *as_written*: a ``${VAR}``
    reference is accepted, and read when the document loads."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and (
        value.strip().lower() in ("true", "false") or (as_written and _ENV_PATTERN.search(value))
    ):
        return None
    return "enabled must be true or false"


def read_enabled(data: dict[str, Any]) -> bool:
    """A document's ``enabled`` (default true), with a ``${VAR}`` in it read first.

    Read on its own, before the rest of the document: a document that is off may name variables that are
    not set. ``OSError`` for an unset variable without a default, ``ValueError`` for any other value.
    """
    if "enabled" not in data:
        return True
    value = _resolve_env(data["enabled"])
    problem = enabled_problem(value)
    if problem:
        raise ValueError(problem)
    return value if isinstance(value, bool) else value.strip().lower() == "true"


def names_one_tenant(spec: dict[str, Any]) -> bool:
    """Whether a Microsoft provider's ``spec`` signs in the accounts of one named tenant only. An
    ``auth_url`` or ``token_url`` of its own must name that tenant too."""
    tenant = str(spec.get("tenant_id") or "").strip().lower()
    if tenant in _SHARED_TENANTS:
        return False
    try:
        return all(
            urlsplit(str(spec[key])).path.lower().startswith(f"/{tenant}/")
            for key in ("auth_url", "token_url")
            if spec.get(key)
        )
    except ValueError:  # not an address
        return False


def unknown_spec_fields(data: Any) -> list[str]:
    """The ``spec`` keys of a provider document that the engine does not read (a typo, or a field an older
    release had, such as ``role_mapping``)."""
    spec = data.get("spec") if isinstance(data, dict) else None
    return sorted(set(spec) - _SPEC_FIELDS) if isinstance(spec, dict) else []


def provider_problems(
    data: Any, *, name: str | None = None, strict: bool = False, as_written: bool = False
) -> list[str]:
    """What is wrong with a federation provider document, one sentence each (empty: usable).

    Without *strict* only what makes a provider unusable or silently locks everyone out is checked, so a
    file that worked before keeps loading. With it (the admin API) the whole shape is checked. *as_written*
    is the document before its ``${VAR}`` references are read: an issuer given as one is checked when the
    provider loads.
    """
    problems: list[str] = []
    if not isinstance(data, dict):
        return ["the document must be a mapping"]
    spec = data.get("spec")
    spec_map: dict[str, Any] = spec if isinstance(spec, dict) else {}
    if spec_map.get("allowed_users") is not None and spec_map.get("provider") != "github":
        problems.append(
            "spec.allowed_users works for provider: github only (other providers have no login "
            "handle, so it would refuse everyone); use allowed_domains"
        )
    if spec_map.get("provider") == "tuvl":
        issuer = spec_map.get("issuer")
        if not _is_endpoint(issuer) and not (
            as_written and isinstance(issuer, str) and _ENV_PATTERN.search(issuer)
        ):
            problems.append("spec.issuer (the tuvl provider's https:// address) is required")
        for key in ("publish_roles", "sync_roles"):
            if key in spec_map and not isinstance(spec_map[key], bool):
                problems.append(f"spec.{key} must be true or false")
        mode = spec_map.get("local_login", "off")
        # YAML reads a bare `off` as false
        if mode is not False and not (isinstance(mode, str) and mode in ("off", "admins", "all")):
            problems.append("spec.local_login must be off, admins or all")
    elif any(k in spec_map for k in ("issuer", "publish_roles", "sync_roles", "local_login")):
        problems.append("issuer, publish_roles, sync_roles and local_login are for provider: tuvl")
    prompt = spec_map.get("prompt")
    if (
        prompt is not None
        and prompt not in PROMPTS
        and not (as_written and isinstance(prompt, str) and _ENV_PATTERN.search(prompt))
    ):
        problems.append(f"spec.prompt must be one of {', '.join(PROMPTS)}")
    if "enabled" in data and (problem := enabled_problem(data["enabled"], as_written=as_written)):
        problems.append(problem)
    if not strict:
        return problems
    if data.get("kind") != "FederationProvider":
        problems.append("kind must be FederationProvider")
    extra = sorted(set(data) - _TOP_FIELDS)
    if extra:
        problems.append(f"unknown field(s): {', '.join(extra)}")
    metadata = data.get("metadata")
    if not isinstance(metadata, dict) or (name is not None and metadata.get("name") != name):
        problems.append(f"metadata.name must be '{name}' (the provider's name in the URL)")
    if not isinstance(spec, dict):
        problems.append("spec must be a mapping")
        return problems
    unknown = unknown_spec_fields(data)
    if unknown:
        problems.append(f"unknown spec field(s): {', '.join(unknown)}")
    if spec.get("provider") not in PROVIDER_TYPES:
        problems.append(f"spec.provider must be one of {', '.join(PROVIDER_TYPES)}")
    for key in ("client_id", "client_secret"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            problems.append(f"spec.{key} is required")
    for key in ("auth_url", "token_url", "userinfo_url"):
        if key in spec and not _is_endpoint(spec[key]):
            problems.append(f"spec.{key} must be an https:// address")
    if spec.get("provider") == "custom":
        # no built-in addresses or scope: sign-in would fail on the first one missing
        missing = [k for k in ("auth_url", "token_url", "userinfo_url", "scope") if k not in spec]
        if isinstance(spec.get("scope"), str) and not spec["scope"].strip():
            missing.append("scope")
        problems.extend(f"spec.{key} is required for provider: custom" for key in missing)
    if spec.get("provider") == "tuvl" and spec.get("pkce") is False:
        problems.append(
            "spec.pkce cannot be false for provider: tuvl: the central IAM requires PKCE"
        )
    for key in ("scope", "tenant_id", "default_role"):
        if key in spec and not isinstance(spec[key], str):
            problems.append(f"spec.{key} must be text")
    for key in ("allowed_domains", "allowed_users"):
        value = spec.get(key)
        if value is not None and (
            not isinstance(value, list) or not all(isinstance(v, str) for v in value)
        ):
            problems.append(f"spec.{key} must be a list of text")
    if "pkce" in spec and not isinstance(spec["pkce"], bool):
        problems.append("spec.pkce must be true or false")
    return problems


def _resolve_env(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(item) for item in value]
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match) -> str:
        var_name: str = match.group(1)
        default: str | None = match.group(2)
        if default is not None:
            return runtime_env.get(var_name, default)
        val = runtime_env.get(var_name)
        if val is None:
            raise OSError(
                f"Federation config references undefined environment variable "
                f"'${{{var_name}}}'. Set it in your .env file or environment."
            )
        return val

    return _ENV_PATTERN.sub(_replace, value)


def _note_failed(data: dict[str, Any], filename: str, problems: list[str]) -> None:
    spec = data.get("spec")
    if not isinstance(spec, dict) or spec.get("provider") != "tuvl":
        return
    metadata = data.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    FEDERATION_FAILED[name if isinstance(name, str) and name else filename] = problems


def _register_federation_from_dict(data: dict[str, Any], filename: str = "<unknown>") -> None:
    """Register a single ``FederationProvider`` dict into :data:`FEDERATION_REGISTRY`."""
    if not isinstance(data, dict) or data.get("kind") != "FederationProvider":
        return

    try:
        enabled = read_enabled(data)
    except (OSError, ValueError) as exc:
        logger.error("auth.federation.provider_refused", file=filename, problems=[str(exc)])
        _note_failed(data, filename, [str(exc)])
        return
    if not enabled:
        logger.info("Skipped federation provider (enabled: false)", file=filename)
        return

    try:
        resolved = _resolve_env(data)
    except OSError as exc:
        logger.warning(
            "Skipping federation provider, env resolution failed", file=filename, error=exc
        )
        _note_failed(data, filename, [str(exc)])
        return
    if "enabled" in resolved:
        resolved["enabled"] = True

    problems = provider_problems(resolved)
    if problems:
        logger.error("auth.federation.provider_refused", file=filename, problems=problems)
        _note_failed(data, filename, problems)
        return

    name: str = resolved["metadata"]["name"]
    if unknown := unknown_spec_fields(resolved):
        logger.warning(
            "auth.federation.unknown_fields",
            provider=name,
            file=filename,
            fields=unknown,
            hint="the engine ignores these fields; remove them or correct their names",
        )
    first = FEDERATION_SOURCES.get(name)
    if name in FEDERATION_REGISTRY and first != filename:
        # last-one-wins made a stale copy (from an old `name.yaml.yaml` save) silently decide the client id
        logger.error(
            "auth.federation.duplicate_provider",
            provider=name,
            kept=first,
            ignored=filename,
            hint="two files define this provider; delete or rename one",
        )
        return
    FEDERATION_REGISTRY[name] = resolved
    FEDERATION_SOURCES[name] = filename
    spec = resolved.get("spec", {})
    provider_type = spec.get("provider", name)
    if provider_type == "microsoft" and spec.get("allowed_domains") and not names_one_tenant(spec):
        logger.warning(
            "auth.federation.domains_need_tenant",
            provider=name,
            file=filename,
            hint="Microsoft does not say whether it verified an address, so allowed_domains refuses "
            "these sign-ins; set tenant_id to your organization's tenant",
        )
    logger.info("Federation provider loaded", name=name, type=provider_type)


def load_all_federation_providers(config_dir: pathlib.Path | str | None = None) -> None:
    """Walk *config_dir* (defaults to ``<project>/federation/``) and populate
    :data:`FEDERATION_REGISTRY` from every ``kind: FederationProvider`` YAML."""

    FEDERATION_REGISTRY.clear()
    FEDERATION_SOURCES.clear()
    FEDERATION_FAILED.clear()

    if config_dir is None:
        from tuvl.core.config import settings

        config_dir = settings.dir_for("federation")

    base_path = pathlib.Path(config_dir)
    if not base_path.exists():
        logger.debug("No federation directory found, skipping", path=str(base_path))
        return

    yaml_files = sorted(base_path.glob("*.yaml"))
    if not yaml_files:
        logger.debug("No YAML files in federation directory, skipping", path=str(base_path))
        return

    for yaml_file in yaml_files:
        with open(yaml_file) as f:
            try:
                raw = yaml.safe_load(f)
            except yaml.YAMLError as exc:
                logger.warning(
                    "Skipping federation YAML, parse error", file=yaml_file.name, error=exc
                )
                continue

        _register_federation_from_dict(raw, yaml_file.name)

    if FEDERATION_REGISTRY:
        logger.info("Federation registry loaded", providers=list(FEDERATION_REGISTRY.keys()))
