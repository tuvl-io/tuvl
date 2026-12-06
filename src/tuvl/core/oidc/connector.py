"""A module signed in through a tuvl provider (``provider: tuvl`` in a federation file).

The provider's addresses come from its discovery document, its ID tokens are checked against its JWKS,
the roles this module published are given and taken at every sign-in, and the provider's refresh token
is kept (encrypted) so a refresh here asks the provider again.
"""

from __future__ import annotations

import base64
import datetime
import os
import time
import uuid
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlmodel import col, delete, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth.models import IAMRole, IAMRoleScope, IAMUser, IAMUserRole
from tuvl.core.infra.http_client import get_http_client
from tuvl.core.logger import logger
from tuvl.core.oidc.models import OIDCLink, OIDCManagedRole

SCOPE = "openid profile email roles"
LOCAL_LOGIN_MODES = ("off", "admins", "all")
_CACHE_SECONDS = 300
_cache: dict[str, tuple[float, dict[str, Any]]] = {}


class ProviderError(Exception):
    """The provider could not be reached or answered something unusable."""


def spec_of(provider: str) -> dict[str, Any]:
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    return dict((FEDERATION_REGISTRY.get(provider) or {}).get("spec", {}))


def tuvl_providers() -> list[str]:
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    return sorted(
        name
        for name, entry in FEDERATION_REGISTRY.items()
        if entry.get("spec", {}).get("provider") == "tuvl"
    )


def local_login_mode() -> str:
    """``all`` without a tuvl provider; otherwise the most open ``local_login`` of them (default ``off``)."""
    modes = [
        "off" if (mode := spec_of(p).get("local_login", "off")) is False else str(mode)
        for p in tuvl_providers()
    ]
    if not modes:
        return "all"
    return max(modes, key=LOCAL_LOGIN_MODES.index)


async def _get_json(url: str) -> dict[str, Any]:
    try:
        response = await get_http_client(timeout=10.0).get(
            url, headers={"Accept": "application/json"}
        )
    except httpx.HTTPError as exc:
        raise ProviderError(f"{url} is unreachable: {type(exc).__name__}") from exc
    if response.status_code != 200:
        raise ProviderError(f"{url} answered {response.status_code}")
    data = response.json()
    if not isinstance(data, dict):
        raise ProviderError(f"{url} did not answer a JSON object")
    return data


async def _cached(url: str, *, refresh: bool = False) -> dict[str, Any]:
    hit = _cache.get(url)
    if hit is not None and not refresh and hit[0] > time.monotonic():
        return hit[1]
    data = await _get_json(url)
    _cache[url] = (time.monotonic() + _CACHE_SECONDS, data)
    return data


async def discover(provider: str) -> dict[str, str]:
    """The provider's endpoints, from ``{issuer}/.well-known/openid-configuration``."""
    issuer = str(spec_of(provider)["issuer"]).rstrip("/")
    meta = await _cached(f"{issuer}/.well-known/openid-configuration")
    if str(meta.get("issuer", "")).rstrip("/") != issuer:
        raise ProviderError("the discovery document names another issuer")
    try:
        return {
            "issuer": issuer,
            "auth_url": str(meta["authorization_endpoint"]),
            "token_url": str(meta["token_endpoint"]),
            "userinfo_url": str(meta["userinfo_endpoint"]),
            "jwks_uri": str(meta["jwks_uri"]),
            "end_session_url": str(meta.get("end_session_endpoint") or ""),
            "roles_url": f"{issuer}/oidc/roles",
            "scope": SCOPE,
        }
    except KeyError as exc:
        raise ProviderError(f"the discovery document has no {exc.args[0]}") from exc


async def _signing_key(jwks_uri: str, kid: str | None) -> Any:
    for refresh in (False, True):  # a key the cache does not know yet: fetch once more
        keys = (await _cached(jwks_uri, refresh=refresh)).get("keys", [])
        for jwk in keys:
            if isinstance(jwk, dict) and jwk.get("kid") == kid:
                return jwt.PyJWK(jwk).key
    raise ProviderError("the ID token is signed with a key the provider does not publish")


async def verify_id_token(
    provider: str, urls: dict[str, str], id_token: str, *, nonce: str | None
) -> dict[str, Any]:
    """The checked claims of an ID token from *provider*: signature, issuer, audience, expiry, nonce."""
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise ProviderError("the ID token is malformed") from exc
    if header.get("alg") not in ("RS256", "EdDSA"):
        raise ProviderError("the ID token uses an algorithm this module does not accept")
    key = await _signing_key(urls["jwks_uri"], header.get("kid"))
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key,
            algorithms=[header["alg"]],
            audience=str(spec_of(provider)["client_id"]),
            issuer=urls["issuer"],
            leeway=30,
            options={"require": ["exp", "iat", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise ProviderError(f"the ID token was refused: {exc}") from exc
    if nonce is not None and claims.get("nonce") != nonce:
        raise ProviderError("the ID token does not carry this sign-in's nonce")
    return claims


# ── Roles ─────────────────────────────────────────────────────────────────────


async def sync_roles(db: AsyncSession, user: IAMUser, provider: str, roles: list[str]) -> None:
    """Give *user* exactly the provider-managed roles in *roles*; roles this module never published to
    *provider* are left as they are."""
    managed = set(
        (
            await db.exec(select(OIDCManagedRole.role).where(OIDCManagedRole.provider == provider))
        ).all()
    )
    if not managed:
        return
    local = {
        r.name: r.id
        for r in (await db.exec(select(IAMRole).where(col(IAMRole.name).in_(managed)))).all()
    }
    wanted = {name for name in roles if name in local}
    unknown = sorted(set(roles) - set(local))
    if unknown:
        logger.warning("oidc.roles.unknown", provider=provider, roles=unknown[:20])
    held = set(
        (
            await db.exec(
                select(IAMRole.name)
                .join(IAMUserRole, col(IAMUserRole.role_id) == IAMRole.id)
                .where(IAMUserRole.user_id == user.id, col(IAMRole.name).in_(managed))
            )
        ).all()
    )
    for name in wanted - held:
        db.add(IAMUserRole(user_id=user.id, role_id=local[name]))
    for name in held - wanted:
        await db.exec(
            delete(IAMUserRole).where(
                col(IAMUserRole.user_id) == user.id, col(IAMUserRole.role_id) == local[name]
            )
        )
    if wanted != held:
        await db.commit()
        logger.info(
            "oidc.roles.synced",
            provider=provider,
            user_id=str(user.id),
            given=sorted(wanted - held),
            taken=sorted(held - wanted),
        )


async def role_catalogue(db: AsyncSession) -> list[dict[str, Any]]:
    """This module's roles, as published to a provider."""
    roles = (await db.exec(select(IAMRole).order_by(col(IAMRole.name)))).all()
    scopes: dict[uuid.UUID, list[str]] = {}
    for row in (await db.exec(select(IAMRoleScope))).all():
        scopes.setdefault(row.role_id, []).append(row.scope_name)
    return [
        {"name": r.name, "description": r.description, "scopes": sorted(scopes.get(r.id, []))}
        for r in roles
        if r.is_active
    ]


async def publish_roles(db: AsyncSession, provider: str) -> dict[str, Any]:
    """Send this module's role catalogue to *provider*; it then decides who holds those roles."""
    spec = spec_of(provider)
    urls = await discover(provider)
    catalogue = await role_catalogue(db)
    try:
        response = await get_http_client(timeout=15.0).post(
            urls["roles_url"],
            json={"roles": catalogue},
            auth=(str(spec["client_id"]), str(spec["client_secret"])),
        )
    except httpx.HTTPError as exc:
        raise ProviderError(f"the provider is unreachable: {type(exc).__name__}") from exc
    if response.status_code != 200:
        raise ProviderError(
            f"the provider refused the roles ({response.status_code}): {response.text[:300]}"
        )
    await db.exec(delete(OIDCManagedRole).where(col(OIDCManagedRole.provider) == provider))
    for entry in catalogue:
        db.add(OIDCManagedRole(provider=provider, role=entry["name"]))
    await db.commit()
    logger.info("oidc.roles.published_to_provider", provider=provider, roles=len(catalogue))
    return dict(response.json())


async def publish_at_boot() -> None:
    """Publish to every tuvl provider whose file says ``publish_roles: true``; a provider that is down
    is logged, not fatal (``tuvl iam publish-roles`` sends them again)."""
    from tuvl.core.datasources.postgres import get_primary_rw_session

    for provider in tuvl_providers():
        if not spec_of(provider).get("publish_roles"):
            continue
        try:
            async for db in get_primary_rw_session():
                await publish_roles(db, provider)
        except Exception as exc:
            logger.warning("oidc.roles.publish_failed", provider=provider, error=str(exc)[:300])


# ── The provider's refresh token, kept encrypted ──────────────────────────────


def _sealing_key() -> bytes:
    from cryptography.hazmat.primitives import serialization

    from tuvl.core.auth.keys import get_key_manager

    raw = get_key_manager().private_key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
    )
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"tuvl.oidc.link/v1").derive(
        raw
    )


def seal(value: str, user_id: uuid.UUID) -> str:
    nonce = os.urandom(12)
    sealed = AESGCM(_sealing_key()).encrypt(nonce, value.encode(), str(user_id).encode())
    return base64.urlsafe_b64encode(nonce + sealed).decode()


def unseal(value: str, user_id: uuid.UUID) -> str | None:
    """``None`` when it cannot be opened (another signing key since): the user signs in again."""
    try:
        raw = base64.urlsafe_b64decode(value.encode())
        return AESGCM(_sealing_key()).decrypt(raw[:12], raw[12:], str(user_id).encode()).decode()
    except Exception:
        return None


async def remember(
    db: AsyncSession,
    user: IAMUser,
    provider: str,
    refresh_token: str | None,
    *,
    subject: str | None = None,
) -> None:
    row = await db.get(OIDCLink, (user.id, provider))
    if row is None:
        row = OIDCLink(user_id=user.id, provider=provider, subject=subject or "")
        db.add(row)
    if subject:
        row.subject = subject
    row.refresh_token = seal(refresh_token, user.id) if refresh_token else None
    row.updated_at = datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
    await db.commit()


async def links(db: AsyncSession, user_id: uuid.UUID) -> list[OIDCLink]:
    rows = await db.exec(select(OIDCLink).where(OIDCLink.user_id == user_id))
    return [r for r in rows.all() if r.provider in tuvl_providers()]


class RefreshRefusedError(Exception):
    """The provider no longer vouches for the user (signed out, disabled, session over)."""


async def refresh_with_provider(db: AsyncSession, user: IAMUser, link: OIDCLink) -> None:
    """Ask the provider again before this module refreshes a token: the roles are synced from its answer,
    :class:`RefreshRefusedError` when it says no, :class:`ProviderError` when it cannot be asked.

    The link row stays locked until the new token is stored: two refreshes of one user at once would
    otherwise both spend the same provider token, and the provider revokes everything at a reused one."""
    locked = await db.exec(
        select(OIDCLink)
        .where(OIDCLink.user_id == user.id, OIDCLink.provider == link.provider)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    link = locked.one_or_none() or link
    stored = unseal(link.refresh_token, user.id) if link.refresh_token else None
    if stored is None:
        raise RefreshRefusedError("no provider session is kept for this user")
    spec = spec_of(link.provider)
    urls = await discover(link.provider)
    try:
        response = await get_http_client(timeout=15.0).post(
            urls["token_url"],
            data={"grant_type": "refresh_token", "refresh_token": stored},
            auth=(str(spec["client_id"]), str(spec["client_secret"])),
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise ProviderError(f"the provider is unreachable: {type(exc).__name__}") from exc
    if response.status_code in (400, 401):
        await remember(db, user, link.provider, None)
        raise RefreshRefusedError("the provider refused the refresh")
    if response.status_code != 200:
        raise ProviderError(f"the provider answered {response.status_code}")
    body = response.json()
    claims = await verify_id_token(link.provider, urls, str(body.get("id_token", "")), nonce=None)
    if not link.subject or claims.get("sub") != link.subject:
        raise RefreshRefusedError("the provider answered for another user")
    await remember(db, user, link.provider, body.get("refresh_token"))
    if spec.get("sync_roles", True):
        await sync_roles(db, user, link.provider, [str(r) for r in claims.get("roles") or []])
