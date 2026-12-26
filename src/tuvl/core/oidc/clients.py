"""``kind: OIDCClient``: an application allowed to sign its users in through this provider.

kind: OIDCClient
version: v1
metadata:
  name: hr                      # the client_id, and the namespace of the roles it publishes
  description: HR module        # optional; shown on the sign-in page
enabled: true                   # optional; ${HR_ENABLED:true} is read when the file loads
spec:
  client_secret: ${HR_CLIENT_SECRET}
  redirect_uris:
    - https://hr.corp.example/auth/oauth/central/callback
  post_logout_redirect_uris:    # optional
    - https://hr.corp.example/
  id_token_alg: RS256           # RS256 (default, what most libraries expect) or EdDSA
  refresh_tokens: true          # optional, default true
  require_role: false           # optional; true refuses a user who holds none of this client's roles
  sign_in_page: https://hr.corp.example/sign-in   # optional; the application shows the sign-in form itself
  directory:                    # optional; without it the client changes nothing at the provider
    create_users: true          # may create a person and have them invited (POST /oidc/users)
    roles: [employee]           # of the roles it published, the ones it may give and take
    denied_email_domains: [corp.example]   # it never creates an address there (or in a subdomain)
    max_invitations_per_hour: 60           # default 60
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from tuvl.core.auth.schemas import SCOPE_NAME_RE
from tuvl.core.logger import logger

KIND = "OIDCClient"
ID_TOKEN_ALGS = ("RS256", "EdDSA")
CLIENT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
_TOP_FIELDS = frozenset({"kind", "version", "metadata", "enabled", "spec"})
_SPEC_FIELDS = frozenset(
    {
        "client_secret",
        "redirect_uris",
        "post_logout_redirect_uris",
        "id_token_alg",
        "refresh_tokens",
        "require_role",
        "sign_in_page",
        "directory",
    }
)
_DIRECTORY_FIELDS = frozenset(
    {"create_users", "roles", "denied_email_domains", "max_invitations_per_hour"}
)
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MIN_SECRET = 16
_ROLE_NAME_MAX = 128
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
)
DEFAULT_INVITATIONS_PER_HOUR = 60
_MAX_INVITATIONS_PER_HOUR = 10_000


@dataclass(frozen=True)
class Directory:
    """What a client may do to the provider's people (``spec.directory``): nothing, without the block."""

    create_users: bool = False
    roles: frozenset[str] = frozenset()
    denied_email_domains: tuple[str, ...] = ()
    max_invitations_per_hour: int = DEFAULT_INVITATIONS_PER_HOUR

    def denies(self, email: str) -> bool:
        domain = email.rpartition("@")[2].lower()
        return any(domain == d or domain.endswith("." + d) for d in self.denied_email_domains)


@dataclass(frozen=True)
class OIDCClient:
    client_id: str
    secret: str
    redirect_uris: tuple[str, ...]
    post_logout_redirect_uris: tuple[str, ...]
    id_token_alg: str
    refresh_tokens: bool
    description: str | None = None
    require_role: bool = False
    directory: Directory = Directory()
    sign_in_page: str | None = None
    #: registered through the administrator API: it holds hashes, never the secret itself
    stored: bool = False
    secret_hash: str | None = None
    old_secret_hash: str | None = None
    old_secret_expires_at: datetime.datetime | None = None

    def secret_matches(self, given: str) -> bool:
        if not self.stored:
            return hmac.compare_digest(self.secret.encode(), given.encode())
        given_hash = secret_digest(given).encode()
        # both comparisons always run, so the time taken does not say whether an old secret is alive
        current = hmac.compare_digest(given_hash, (self.secret_hash or "").encode())
        older = hmac.compare_digest(given_hash, (self.old_secret_hash or "").encode())
        until = self.old_secret_expires_at
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        old_alive = bool(self.old_secret_hash) and until is not None and now < until
        return (current and bool(self.secret_hash)) or (older and old_alive)

    @property
    def sign_in_origin(self) -> str | None:
        """The origin a browser names when the application's own sign-in page posts its form."""
        return origin_of(self.sign_in_page) if self.sign_in_page else None


def secret_digest(secret: str) -> str:
    """The hex SHA-256 a stored secret is kept as. The provider's secrets are 256 random bits, so a plain
    hash cannot be guessed back; a slow one would only slow every token request."""
    return hashlib.sha256(secret.encode()).hexdigest()


#: client_id -> client, filled by the config loader (the clients declared by files)
CLIENT_REGISTRY: dict[str, OIDCClient] = {}


def _is_redirect(url: Any) -> bool:
    if not isinstance(url, str) or "#" in url or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        _ = parts.port  # a port that is not a number raises only when read
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and parts.hostname in _LOCAL_HTTP_HOSTS


def origin_of(url: str | None) -> str | None:
    """``scheme://host[:port]`` of an address as a browser writes it in ``Origin`` (no default port), or
    None for anything that is not one http(s) address."""
    try:
        parts = urlsplit(url or "")
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")


def _awaits_a_variable(url: Any) -> bool:
    """*url* as written holds a ``${VAR}``: its value is read, and checked, when the document loads. What
    no value can mend, a fragment or a space outside the reference, is refused as written."""
    from tuvl.core.auth.federation_loader import _ENV_PATTERN

    if not isinstance(url, str) or not _ENV_PATTERN.search(url):
        return False
    rest = _ENV_PATTERN.sub("", url)
    return "#" not in rest and not any(c.isspace() for c in rest)


def _directory_problems(block: Any) -> list[str]:
    if not isinstance(block, dict):
        return ["spec.directory must be a mapping"]
    problems: list[str] = []
    unknown = sorted(set(block) - _DIRECTORY_FIELDS)
    if unknown:
        problems.append(f"unknown spec.directory field(s): {', '.join(unknown)}")
    if "create_users" in block and not isinstance(block["create_users"], bool):
        problems.append("spec.directory.create_users must be true or false")
    roles = block.get("roles", [])
    if (
        not isinstance(roles, list)
        or len(set(map(str, roles))) != len(roles)
        or not all(
            isinstance(r, str) and len(r) <= _ROLE_NAME_MAX and SCOPE_NAME_RE.fullmatch(r)
            for r in roles
        )
    ):
        problems.append(
            "spec.directory.roles must list role names (letters, digits and _ : . - /), each once"
        )
    domains = block.get("denied_email_domains", [])
    if not isinstance(domains, list) or not all(
        isinstance(d, str) and _DOMAIN_RE.fullmatch(d.strip().lower()) for d in domains
    ):
        problems.append("spec.directory.denied_email_domains must list domain names (corp.example)")
    limit = block.get("max_invitations_per_hour", DEFAULT_INVITATIONS_PER_HOUR)
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= _MAX_INVITATIONS_PER_HOUR
    ):
        problems.append(
            f"spec.directory.max_invitations_per_hour must be a whole number from 1 to {_MAX_INVITATIONS_PER_HOUR}"
        )
    return problems


def _directory(block: dict[str, Any] | None) -> Directory:
    if not block:
        return Directory()
    return Directory(
        create_users=block.get("create_users", False),
        roles=frozenset(block.get("roles", [])),
        denied_email_domains=tuple(
            d.strip().lower() for d in block.get("denied_email_domains", [])
        ),
        max_invitations_per_hour=block.get(
            "max_invitations_per_hour", DEFAULT_INVITATIONS_PER_HOUR
        ),
    )


STORED_DESCRIPTION_MAX = 500


def _stored_problems(data: dict[str, Any]) -> list[str]:
    """What only a stored application must satisfy: no ``${VAR}`` is read in it, and no directory rights."""
    metadata = data.get("metadata")
    spec = data.get("spec")
    spec = spec if isinstance(spec, dict) else {}
    description = metadata.get("description") if isinstance(metadata, dict) else None
    problems: list[str] = []
    if description is not None and (
        not isinstance(description, str) or len(description) > STORED_DESCRIPTION_MAX
    ):
        problems.append(f"description must be text of at most {STORED_DESCRIPTION_MAX} characters")
    values: list[Any] = [description, spec.get("sign_in_page")]
    for key in ("redirect_uris", "post_logout_redirect_uris"):
        listed = spec.get(key)
        values += listed if isinstance(listed, list) else []
    if any(isinstance(v, str) and "${" in v for v in values):
        problems.append("a value must not contain '${': variables are read in files only")
    block = spec.get("directory")
    if isinstance(block, dict) and set(block) - {"roles", "max_invitations_per_hour"}:
        problems.append(
            "a stored application's directory holds only roles and max_invitations_per_hour"
        )
    return problems


def client_problems(data: Any, *, as_written: bool = False, stored: bool = False) -> list[str]:
    """What is wrong with an ``OIDCClient`` document, one sentence each (empty: usable). *as_written* is
    the document before its ``${VAR}`` references are read: ``enabled`` or an address given with one is
    checked at load. *stored*: a document built from the administrator API, which holds no secret (the
    provider makes it) and in which no ``${VAR}`` is read."""
    from tuvl.core.auth.federation_loader import enabled_problem

    def address(url: Any) -> bool:
        return _is_redirect(url) or (as_written and _awaits_a_variable(url))

    if not isinstance(data, dict):
        return ["the document must be a mapping"]
    problems: list[str] = []
    extra = sorted(set(data) - _TOP_FIELDS)
    if extra:
        problems.append(f"unknown field(s): {', '.join(extra)}")
    metadata = data.get("metadata")
    name = metadata.get("name") if isinstance(metadata, dict) else None
    if not isinstance(name, str) or not CLIENT_ID_RE.fullmatch(name):
        problems.append(
            "metadata.name (the client_id) must be lowercase letters, digits, '_' or '-', "
            "starting with a letter"
        )
    if "enabled" in data and (problem := enabled_problem(data["enabled"], as_written=as_written)):
        problems.append(problem)
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return [*problems, "spec must be a mapping"]
    unknown = sorted(set(spec) - _SPEC_FIELDS)
    if unknown:
        problems.append(f"unknown spec field(s): {', '.join(unknown)}")
    secret = spec.get("client_secret")
    if not stored and (not isinstance(secret, str) or len(secret.strip()) < _MIN_SECRET):
        problems.append(
            f"spec.client_secret must be at least {_MIN_SECRET} characters (use a ${{VAR}})"
        )
    uris = spec.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(address(u) for u in uris):
        problems.append(
            "spec.redirect_uris must list https:// addresses (http only for localhost), "
            "without a fragment"
        )
    logout = spec.get("post_logout_redirect_uris", [])
    if not isinstance(logout, list) or not all(address(u) for u in logout):
        problems.append("spec.post_logout_redirect_uris must list https:// addresses")
    if spec.get("id_token_alg", "RS256") not in ID_TOKEN_ALGS:
        problems.append(f"spec.id_token_alg must be one of {', '.join(ID_TOKEN_ALGS)}")
    for key in ("refresh_tokens", "require_role"):
        if key in spec and not isinstance(spec[key], bool):
            problems.append(f"spec.{key} must be true or false")
    page = spec.get("sign_in_page")
    if page is not None and (not address(page) or "?" in str(page)):
        problems.append(
            "spec.sign_in_page must be one https:// address (http only for localhost), "
            "without a query or a fragment"
        )
    if spec.get("directory") is not None:
        problems += _directory_problems(spec["directory"])
    if stored:
        problems += _stored_problems(data)
    return problems


def register_client_from_dict(data: dict[str, Any], filename: str = "<unknown>") -> None:
    """Register one ``OIDCClient`` document; a broken one is logged and left out."""
    from tuvl.core.auth.federation_loader import _resolve_env, read_enabled

    if not isinstance(data, dict) or data.get("kind") != KIND:
        return
    try:
        if not read_enabled(data):
            logger.info("oidc.client.disabled", file=filename)
            return
        resolved = _resolve_env(data)
    except (OSError, ValueError) as exc:
        logger.error("oidc.client.refused", file=filename, problems=[str(exc)])
        return
    problems = client_problems(resolved)
    if problems:
        logger.error("oidc.client.refused", file=filename, problems=problems)
        return
    spec = resolved["spec"]
    client_id = resolved["metadata"]["name"]
    if client_id in CLIENT_REGISTRY:
        logger.error(
            "oidc.client.refused", file=filename, problems=[f"{client_id} is defined twice"]
        )
        return
    CLIENT_REGISTRY[client_id] = OIDCClient(
        client_id=client_id,
        secret=spec["client_secret"].strip(),
        redirect_uris=tuple(spec["redirect_uris"]),
        post_logout_redirect_uris=tuple(spec.get("post_logout_redirect_uris", [])),
        id_token_alg=spec.get("id_token_alg", "RS256"),
        refresh_tokens=spec.get("refresh_tokens", True),
        description=resolved["metadata"].get("description"),
        require_role=spec.get("require_role", False),
        directory=_directory(spec.get("directory")),
        sign_in_page=spec.get("sign_in_page"),
    )
    logger.info("oidc.client.loaded", client_id=client_id)
