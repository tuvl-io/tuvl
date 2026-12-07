"""``kind: OIDCClient``: an application allowed to sign its users in through this provider.

kind: OIDCClient
version: v1
metadata:
  name: hr                      # the client_id, and the namespace of the roles it publishes
  description: HR module        # optional; shown on the sign-in page
enabled: true                   # optional
spec:
  client_secret: ${HR_CLIENT_SECRET}
  redirect_uris:
    - https://hr.corp.example/auth/oauth/central/callback
  post_logout_redirect_uris:    # optional
    - https://hr.corp.example/
  id_token_alg: RS256           # RS256 (default, what most libraries expect) or EdDSA
  refresh_tokens: true          # optional, default true
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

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
    }
)
_LOCAL_HTTP_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_MIN_SECRET = 16


@dataclass(frozen=True)
class OIDCClient:
    client_id: str
    secret: str
    redirect_uris: tuple[str, ...]
    post_logout_redirect_uris: tuple[str, ...]
    id_token_alg: str
    refresh_tokens: bool
    description: str | None = None

    def secret_matches(self, given: str) -> bool:
        return hmac.compare_digest(self.secret.encode(), given.encode())


#: client_id -> client, filled by the config loader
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


def client_problems(data: Any) -> list[str]:
    """What is wrong with an ``OIDCClient`` document, one sentence each (empty: usable)."""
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
    if "enabled" in data and not isinstance(data["enabled"], bool):
        problems.append("enabled must be true or false")
    spec = data.get("spec")
    if not isinstance(spec, dict):
        return [*problems, "spec must be a mapping"]
    unknown = sorted(set(spec) - _SPEC_FIELDS)
    if unknown:
        problems.append(f"unknown spec field(s): {', '.join(unknown)}")
    secret = spec.get("client_secret")
    if not isinstance(secret, str) or len(secret.strip()) < _MIN_SECRET:
        problems.append(
            f"spec.client_secret must be at least {_MIN_SECRET} characters (use a ${{VAR}})"
        )
    uris = spec.get("redirect_uris")
    if not isinstance(uris, list) or not uris or not all(_is_redirect(u) for u in uris):
        problems.append(
            "spec.redirect_uris must list https:// addresses (http only for localhost), "
            "without a fragment"
        )
    logout = spec.get("post_logout_redirect_uris", [])
    if not isinstance(logout, list) or not all(_is_redirect(u) for u in logout):
        problems.append("spec.post_logout_redirect_uris must list https:// addresses")
    if spec.get("id_token_alg", "RS256") not in ID_TOKEN_ALGS:
        problems.append(f"spec.id_token_alg must be one of {', '.join(ID_TOKEN_ALGS)}")
    if "refresh_tokens" in spec and not isinstance(spec["refresh_tokens"], bool):
        problems.append("spec.refresh_tokens must be true or false")
    return problems


def register_client_from_dict(data: dict[str, Any], filename: str = "<unknown>") -> None:
    """Register one ``OIDCClient`` document; a broken one is logged and left out."""
    from tuvl.core.auth.federation_loader import _resolve_env

    if not isinstance(data, dict) or data.get("kind") != KIND:
        return
    if data.get("enabled", True) is False:
        logger.info("oidc.client.disabled", file=filename)
        return
    try:
        resolved = _resolve_env(data)
    except OSError as exc:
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
    )
    logger.info("oidc.client.loaded", client_id=client_id)
