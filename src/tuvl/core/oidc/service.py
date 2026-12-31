"""The OpenID provider's state: single sign-on sessions, authorization codes, tokens and app roles."""

from __future__ import annotations

import base64
import datetime
import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import jwt
from sqlalchemy import delete, func, text, update
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth.models import IAMRole, IAMUser, IAMUserRole
from tuvl.core.config import settings
from tuvl.core.logger import logger
from tuvl.core.oidc import access
from tuvl.core.oidc.clients import OIDCClient
from tuvl.core.oidc.models import (
    OIDCAppRole,
    OIDCCode,
    OIDCRoleGrant,
    OIDCSession,
    OIDCToken,
    OIDCUserAppRole,
)
from tuvl.core.oidc.stored_clients import hold_enabled

CODE_SECONDS = 60
SUPPORTED_SCOPES = ("openid", "profile", "email", "roles", "offline_access")
ROLE_NAME_MAX = 128


class OAuthError(Exception):
    """An error answered as RFC 6749 ``{"error", "error_description"}``."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def issuer() -> str:
    return settings.tuvl_oidc_issuer.rstrip("/")


def check_issuer() -> None:
    """``RuntimeError`` unless ``TUVL_OIDC_ISSUER`` is an https address: the single sign-on cookie and every
    token travel over it. Plain http passes to this machine, and anywhere in development."""
    parts = urlsplit(settings.tuvl_oidc_issuer)
    try:
        host, _ = parts.hostname, parts.port
    except ValueError:
        host = None
    local = host in ("localhost", "127.0.0.1", "::1")
    scheme_ok = parts.scheme == "https" or (
        parts.scheme == "http" and (local or settings.tuvl_dev_mode)
    )
    if not host or not scheme_ok or parts.username or parts.query or parts.fragment:
        raise RuntimeError(
            "TUVL_OIDC_ISSUER must be this application's public https:// address, without a query or "
            f"fragment (http only for localhost): got {settings.tuvl_oidc_issuer!r}"
        )


def public_sid(session_id: str) -> str:
    """The ``sid`` claim: names the session without being its stored hash."""
    return digest("sid:" + session_id)[:32]


def granted_scopes(requested: str) -> str:
    asked = requested.split()
    if "openid" not in asked:
        raise OAuthError("invalid_scope", "scope must include openid")
    return " ".join(s for s in SUPPORTED_SCOPES if s in asked)


# ── Single sign-on sessions ───────────────────────────────────────────────────


async def start_session(db: AsyncSession, user: IAMUser) -> tuple[str, OIDCSession]:
    """A new signed-in browser for *user*; returns the cookie value (only its hash is kept)."""
    cookie = new_secret()
    at = now()
    row = OIDCSession(
        id=digest(cookie),
        user_id=user.id,
        auth_time=at,
        last_seen_at=at,
        expires_at=at + datetime.timedelta(hours=settings.tuvl_oidc_session_hours),
    )
    db.add(row)
    await db.exec(delete(OIDCSession).where(col(OIDCSession.expires_at) < at))
    await db.commit()
    logger.info("oidc.session.started", user_id=str(user.id))
    return cookie, row


def _alive(row: OIDCSession, at: datetime.datetime) -> bool:
    if row.ended_at is not None or row.expires_at <= at:
        return False
    idle = settings.tuvl_oidc_session_idle_minutes
    return not idle or row.last_seen_at + datetime.timedelta(minutes=idle) > at


async def find_session(
    db: AsyncSession, cookie: str | None, *, touch: bool = True
) -> tuple[OIDCSession, IAMUser] | None:
    """The live session behind *cookie* and its active user, or ``None``."""
    if not cookie:
        return None
    return await _session_by_id(db, digest(cookie), touch=touch)


async def _session_by_id(
    db: AsyncSession, session_id: str, *, touch: bool, commit: bool = True
) -> tuple[OIDCSession, IAMUser] | None:
    row = await db.get(OIDCSession, session_id, populate_existing=True)
    at = now()
    if row is None or not _alive(row, at):
        return None
    user = await db.get(IAMUser, row.user_id, populate_existing=True)
    if user is None or not user.is_active:
        return None
    if touch:
        row.last_seen_at = at
        if commit:
            await db.commit()
    return row, user


async def end_session(db: AsyncSession, session_id: str) -> None:
    """End a single sign-on session and every token issued under it."""
    row = await db.get(OIDCSession, session_id)
    if row is not None and row.ended_at is None:
        row.ended_at = now()
    # codes before tokens, the order removing an application takes them in
    await db.exec(delete(OIDCCode).where(col(OIDCCode.session_id) == session_id))
    await db.exec(
        update(OIDCToken).where(col(OIDCToken.session_id) == session_id).values(revoked=True)
    )
    await db.commit()
    logger.info("oidc.session.ended")


async def user_sessions(
    db: AsyncSession, user_id: uuid.UUID
) -> list[tuple[OIDCSession, list[str]]]:
    """The live sessions of *user_id*, newest first, each with the clients that hold tokens under it."""
    at = now()
    rows = await db.exec(
        select(OIDCSession)
        .where(OIDCSession.user_id == user_id, col(OIDCSession.ended_at).is_(None))
        .order_by(col(OIDCSession.auth_time).desc())
    )
    live = [row for row in rows.all() if _alive(row, at)]
    clients: dict[str, set[str]] = {}
    if live:
        tokens = await db.exec(
            select(OIDCToken.session_id, OIDCToken.client_id)
            .where(
                col(OIDCToken.session_id).in_([row.id for row in live]),
                col(OIDCToken.revoked).is_(False),
                col(OIDCToken.expires_at) > at,
            )
            .distinct()
        )
        for session_id, client_id in tokens.all():
            clients.setdefault(session_id, set()).add(client_id)
    return [(row, sorted(clients.get(row.id, ()))) for row in live]


async def end_user_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    """End every single sign-on session of *user_id* and what was issued under them (a new password, a
    disabled account). The caller commits, with the change that caused it."""
    await db.exec(
        update(OIDCSession)
        .where(col(OIDCSession.user_id) == user_id, col(OIDCSession.ended_at).is_(None))
        .values(ended_at=now())
    )
    # codes before tokens, as in end_session
    await db.exec(delete(OIDCCode).where(col(OIDCCode.user_id) == user_id))
    await db.exec(update(OIDCToken).where(col(OIDCToken.user_id) == user_id).values(revoked=True))
    logger.info("oidc.session.ended_for_user", user_id=str(user_id))


async def hold(db: AsyncSession, client: OIDCClient) -> None:
    """Refuse a stored application that was switched off or deleted since the request named it; see
    :func:`hold_enabled` for what holding its row does."""
    if not await hold_enabled(db, client):
        raise OAuthError("invalid_client", "client authentication failed", 401)


# ── Authorization codes ───────────────────────────────────────────────────────


async def issue_code(
    db: AsyncSession,
    *,
    client: OIDCClient,
    session: OIDCSession,
    redirect_uri: str,
    scope: str,
    nonce: str | None,
    code_challenge: str,
) -> str:
    await hold(db, client)
    code = new_secret()
    db.add(
        OIDCCode(
            code_hash=digest(code),
            client_id=client.client_id,
            user_id=session.user_id,
            session_id=session.id,
            redirect_uri=redirect_uri,
            scope=scope,
            nonce=nonce,
            code_challenge=code_challenge,
            auth_time=session.auth_time,
            expires_at=now() + datetime.timedelta(seconds=CODE_SECONDS),
        )
    )
    await db.exec(delete(OIDCCode).where(col(OIDCCode.expires_at) < now()))
    await db.commit()
    return code


def _s256(verifier: str) -> str:
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )


async def redeem_code(
    db: AsyncSession, *, client: OIDCClient, code: str, redirect_uri: str, verifier: str
) -> OIDCCode:
    """The code's grant, once: it is deleted whether or not the checks pass."""
    invalid = OAuthError("invalid_grant", "the code is unknown, used or expired")
    row = await db.get(OIDCCode, digest(code), populate_existing=True)
    if row is None:
        raise invalid
    grant = OIDCCode(**row.model_dump())
    # of two requests with the same code only one deletes a row
    claimed = await db.exec(delete(OIDCCode).where(col(OIDCCode.code_hash) == grant.code_hash))
    await db.commit()
    if claimed.rowcount != 1:
        raise invalid
    if grant.expires_at <= now() or grant.client_id != client.client_id:
        raise invalid
    if grant.redirect_uri != redirect_uri:
        raise OAuthError("invalid_grant", "redirect_uri does not match the authorization request")
    if not verifier or not secrets.compare_digest(_s256(verifier), grant.code_challenge):
        raise OAuthError("invalid_grant", "code_verifier does not match the code challenge")
    return grant


# ── Tokens ────────────────────────────────────────────────────────────────────


@dataclass
class Grant:
    client: OIDCClient
    user: IAMUser
    session_id: str
    scope: str
    auth_time: datetime.datetime
    nonce: str | None = None
    family: str | None = None


async def user_claims(
    db: AsyncSession, user: IAMUser, client_id: str, scope: str
) -> dict[str, Any]:
    scopes = scope.split()
    claims: dict[str, Any] = {"sub": str(user.id)}
    if "profile" in scopes:
        name = " ".join(p for p in (user.first_name, user.last_name) if p)
        claims.update(
            {
                "name": name or None,
                "given_name": user.first_name,
                "family_name": user.last_name,
                "directory": user.directory,
            }
        )
    if "email" in scopes:
        claims.update({"email": user.email, "email_verified": bool(user.email_verified)})
    if "roles" in scopes:
        claims["roles"] = await roles_for(db, user.id, client_id)
    return {k: v for k, v in claims.items() if v is not None}


def _sign_id_token(client: OIDCClient, claims: dict[str, Any]) -> str:
    if client.id_token_alg == "EdDSA":  # noqa: S105 — an algorithm name
        from tuvl.core.auth.keys import get_key_manager

        keys = get_key_manager()
        return jwt.encode(claims, keys.private_key, algorithm="EdDSA", headers={"kid": keys.kid})
    from tuvl.core.oidc.keys import get_rsa_key

    rsa_key = get_rsa_key()
    return jwt.encode(claims, rsa_key.private_key, algorithm="RS256", headers={"kid": rsa_key.kid})


async def issue_tokens(db: AsyncSession, grant: Grant) -> dict[str, Any]:
    """The token response: access token, ID token and (when the client takes them) a refresh token."""
    await hold(db, grant.client)
    at = now()
    ttl = settings.tuvl_oidc_access_token_seconds
    family = grant.family or uuid.uuid4().hex
    access = new_secret()
    db.add(
        OIDCToken(
            token_hash=digest(access),
            kind="access",
            client_id=grant.client.client_id,
            user_id=grant.user.id,
            session_id=grant.session_id,
            scope=grant.scope,
            family=family,
            expires_at=at + datetime.timedelta(seconds=ttl),
        )
    )
    issued = int(time.time())
    claims = await user_claims(db, grant.user, grant.client.client_id, grant.scope)
    claims.update(
        {
            "iss": issuer(),
            "aud": grant.client.client_id,
            "azp": grant.client.client_id,
            "iat": issued,
            "exp": issued + ttl,
            "auth_time": int(grant.auth_time.replace(tzinfo=datetime.UTC).timestamp()),
            "sid": public_sid(grant.session_id),
        }
    )
    if grant.nonce:
        claims["nonce"] = grant.nonce
    response: dict[str, Any] = {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ttl,
        "scope": grant.scope,
        "id_token": _sign_id_token(grant.client, claims),
    }
    if grant.client.refresh_tokens:
        refresh = new_secret()
        db.add(
            OIDCToken(
                token_hash=digest(refresh),
                kind="refresh",
                client_id=grant.client.client_id,
                user_id=grant.user.id,
                session_id=grant.session_id,
                scope=grant.scope,
                family=family,
                expires_at=at + datetime.timedelta(days=settings.tuvl_oidc_refresh_token_days),
            )
        )
        response["refresh_token"] = refresh
    await db.exec(delete(OIDCToken).where(col(OIDCToken.expires_at) < at))
    await db.commit()
    return response


async def _hold_family(db: AsyncSession, family: str) -> None:
    """Take *family* until the transaction ends, so that requests with its tokens run one after the other.

    A request that lost the claim of a token still holds that token's row, and revoking the family locks the
    family's rows in the order the scan meets them: two such requests wait for each other's rows."""
    connection = await db.connection()
    if connection.dialect.name != "postgresql":
        return
    key = int.from_bytes(hashlib.sha256(f"oidc-family:{family}".encode()).digest()[:8], "big")
    await connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key - (1 << 63)})


async def _hold_sign_in(db: AsyncSession, user_id: uuid.UUID, session_id: str) -> None:
    """Take the person's row and the session's row, the order a sign-out or the removal of the person takes
    them in, before the refresh claims a token: otherwise it holds that token while it waits for them."""
    await db.exec(
        select(IAMUser.id).where(IAMUser.id == user_id).with_for_update(read=True, key_share=True)
    )
    await db.exec(select(OIDCSession.id).where(OIDCSession.id == session_id).with_for_update())


async def _revoke_family(db: AsyncSession, family: str) -> None:
    await db.exec(update(OIDCToken).where(col(OIDCToken.family) == family).values(revoked=True))
    await db.commit()


async def refresh_grant(db: AsyncSession, *, client: OIDCClient, refresh_token: str) -> Grant:
    """The grant behind a refresh token, which is used up; a used one presented again revokes its family.

    The token is marked used in the transaction that :func:`issue_tokens` commits, so a second request
    with the same token waits for the new tokens and then revokes them with the rest of the family."""
    # the application's row first, as in every transaction that touches it, so that deleting it cannot
    # wait for a token row this one holds while this one waits for the application's
    await hold(db, client)
    invalid = OAuthError("invalid_grant", "the refresh token is not valid")
    token_hash = digest(refresh_token)
    named = await db.exec(
        select(OIDCToken.family, OIDCToken.user_id, OIDCToken.session_id).where(
            col(OIDCToken.token_hash) == token_hash
        )
    )
    found = named.first()
    if found is not None:
        family_named, user_named, session_named = found
        await _hold_family(db, family_named)
        await _hold_sign_in(db, user_named, session_named)
    row = await db.get(OIDCToken, token_hash, populate_existing=True)
    at = now()
    if row is None or row.kind != "refresh" or row.client_id != client.client_id:
        raise invalid
    family, session_id, scope, user_id = row.family, row.session_id, row.scope, row.user_id
    unused = row.used_at is None
    if unused:
        if row.revoked or row.expires_at <= at:
            raise invalid
        # of two requests with the same token only one marks it used; the other is a reuse
        claimed = await db.exec(
            update(OIDCToken)
            .where(col(OIDCToken.token_hash) == row.token_hash, col(OIDCToken.used_at).is_(None))
            .values(used_at=at)
        )
        unused = claimed.rowcount == 1
    if not unused:
        await _revoke_family(db, family)
        logger.warning("oidc.refresh.reused", client_id=client.client_id, user_id=str(user_id))
        raise invalid
    live = await _session_by_id(db, session_id, touch=True, commit=False)
    if live is None:
        await _revoke_family(db, family)
        raise OAuthError("invalid_grant", "the sign-in session has ended")
    session, user = live
    return Grant(
        client=client,
        user=user,
        session_id=session.id,
        scope=scope,
        auth_time=session.auth_time,
        family=family,
    )


async def access_grant(db: AsyncSession, access_token: str) -> tuple[OIDCToken, IAMUser] | None:
    row = await db.get(OIDCToken, digest(access_token), populate_existing=True)
    if row is None or row.kind != "access" or row.revoked or row.expires_at <= now():
        return None
    live = await _session_by_id(db, row.session_id, touch=False)
    if live is None:
        return None
    return row, live[1]


# ── Application roles ─────────────────────────────────────────────────────────


async def publish_catalogue(
    db: AsyncSession, client_id: str, roles: list[dict[str, Any]]
) -> dict[str, int]:
    """Replace *client_id*'s role catalogue; roles left out are retired, not deleted (assignments stay)."""
    existing = {
        r.name: r
        for r in (
            await db.exec(select(OIDCAppRole).where(OIDCAppRole.client_id == client_id))
        ).all()
    }
    seen: set[str] = set()
    added = 0
    for entry in roles:
        name = str(entry["name"])
        seen.add(name)
        row = existing.get(name)
        if row is None:
            row = OIDCAppRole(client_id=client_id, name=name)
            db.add(row)
            added += 1
        row.description = entry.get("description")
        row.scopes = list(entry.get("scopes") or [])
        row.retired = False
        row.updated_at = now()
    retired = 0
    for name, row in existing.items():
        if name not in seen and not row.retired:
            row.retired = True
            row.updated_at = now()
            retired += 1
    await db.commit()
    logger.info(
        "oidc.roles.published", client_id=client_id, roles=len(seen), added=added, retired=retired
    )
    return {"roles": len(seen), "added": added, "retired": retired}


async def catalogue(db: AsyncSession, client_id: str | None = None) -> list[OIDCAppRole]:
    query = select(OIDCAppRole)
    if client_id is not None:
        query = query.where(OIDCAppRole.client_id == client_id)
    rows = await db.exec(query.order_by(col(OIDCAppRole.client_id), col(OIDCAppRole.name)))
    return list(rows.all())


def _through_roles(user_id: uuid.UUID, client_id: str) -> Any:
    return (
        select(OIDCRoleGrant.app_role)
        .join(IAMUserRole, col(IAMUserRole.role_id) == OIDCRoleGrant.role_id)
        .join(IAMRole, col(IAMRole.id) == OIDCRoleGrant.role_id)
        .where(
            IAMUserRole.user_id == user_id,
            OIDCRoleGrant.client_id == client_id,
            col(IAMRole.is_active).is_(True),
        )
    )


async def held_through_a_role(
    db: AsyncSession, user_id: uuid.UUID, client_id: str, role: str
) -> bool:
    """Whether *user_id* holds *role* of *client_id* through an active provider role."""
    found = await db.exec(
        _through_roles(user_id, client_id).where(OIDCRoleGrant.app_role == role).limit(1)
    )
    return found.first() is not None


async def roles_for(db: AsyncSession, user_id: uuid.UUID, client_id: str) -> list[str]:
    """The roles of *client_id* that *user_id* holds, directly or through an active provider role;
    retired roles are left out."""
    direct = await db.exec(
        select(OIDCUserAppRole.role).where(
            OIDCUserAppRole.user_id == user_id, OIDCUserAppRole.client_id == client_id
        )
    )
    granted = await db.exec(_through_roles(user_id, client_id))
    names = set(direct.all()) | set(granted.all())
    if not names:
        return []
    live = await db.exec(
        select(OIDCAppRole.name).where(
            OIDCAppRole.client_id == client_id,
            col(OIDCAppRole.retired).is_(False),
        )
    )
    return sorted(names & set(live.all()))


def holders_of(client_id: str) -> Any:
    """A query of the ids of the users :func:`roles_for` answers a role of *client_id* for."""
    live = select(OIDCAppRole.name).where(
        OIDCAppRole.client_id == client_id, col(OIDCAppRole.retired).is_(False)
    )
    direct = select(OIDCUserAppRole.user_id).where(
        OIDCUserAppRole.client_id == client_id, col(OIDCUserAppRole.role).in_(live)
    )
    through = (
        select(IAMUserRole.user_id)
        .join(OIDCRoleGrant, col(OIDCRoleGrant.role_id) == IAMUserRole.role_id)
        .join(IAMRole, col(IAMRole.id) == IAMUserRole.role_id)
        .where(
            OIDCRoleGrant.client_id == client_id,
            col(IAMRole.is_active).is_(True),
            col(OIDCRoleGrant.app_role).in_(live),
        )
    )
    return direct.union(through)


async def holder_count(db: AsyncSession, client_id: str) -> int:
    found = holders_of(client_id).subquery()
    return int((await db.exec(select(func.count()).select_from(found))).one())


async def turned_away(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID) -> bool:
    """Whether *client* refuses this user: it asks for a role (``require_role``) and they hold none, or
    they are in a directory it has no access to."""
    if client.require_role and not await roles_for(db, user_id, client.client_id):
        return True
    return not await access.signs_in(db, client, user_id)


async def _known_role(db: AsyncSession, client_id: str, role: str) -> None:
    row = await db.get(OIDCAppRole, (client_id, role))
    if row is None or row.retired:
        raise LookupError(f"{client_id} has not published a role named {role!r}")


GIVER_KINDS = ("administrator", "client", "command_line")


def giver(kind: str, who: str) -> str:
    """What ``given_by`` stores: who gave a role, with the kind of giver, so an administrator's id and a
    client's id cannot be mistaken for each other."""
    if kind not in GIVER_KINDS:
        raise ValueError(f"unknown giver kind {kind!r}")
    return f"{kind}:{who}"


def split_giver(value: str | None) -> tuple[str | None, str | None]:
    """``(kind, who)`` of a stored ``given_by``; ``(None, None)`` when it is unknown."""
    kind, _, who = (value or "").partition(":")
    return (kind, who) if kind in GIVER_KINDS and who else (None, None)


async def assign_app_role(
    db: AsyncSession,
    user_id: uuid.UUID,
    client_id: str,
    role: str,
    *,
    given_by: str | None = None,
) -> bool:
    """True when the user did not hold it yet. *given_by* (see :func:`giver`) is recorded with the time;
    a role already held keeps its first giver."""
    await _known_role(db, client_id, role)
    if await db.get(OIDCUserAppRole, (user_id, client_id, role)) is not None:
        return False
    db.add(
        OIDCUserAppRole(
            user_id=user_id,
            client_id=client_id,
            role=role,
            given_by=given_by,
            given_at=now() if given_by else None,
        )
    )
    await db.commit()
    return True


async def revoke_app_role(db: AsyncSession, user_id: uuid.UUID, client_id: str, role: str) -> bool:
    row = await db.get(OIDCUserAppRole, (user_id, client_id, role))
    if row is None:
        return False
    await db.delete(row)
    await db.commit()
    return True


_IN_CHUNK = 5000  # ids per IN (...) list


async def app_roles_for_users(
    db: AsyncSession, user_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[str, list[str]]]:
    """Per user: client id -> the roles held there, directly or through an active provider role, as
    :func:`roles_for` answers. Retired roles are left out, and so are users who hold none. A query per few
    thousand users, not one each."""
    live = {
        (client_id, name)
        for client_id, name in (
            await db.exec(
                select(OIDCAppRole.client_id, OIDCAppRole.name).where(
                    col(OIDCAppRole.retired).is_(False)
                )
            )
        ).all()
    }
    held: dict[uuid.UUID, set[tuple[str, str]]] = {}
    for start in range(0, len(user_ids), _IN_CHUNK):
        chunk = user_ids[start : start + _IN_CHUNK]
        direct = await db.exec(
            select(OIDCUserAppRole.user_id, OIDCUserAppRole.client_id, OIDCUserAppRole.role).where(
                col(OIDCUserAppRole.user_id).in_(chunk)
            )
        )
        through = await db.exec(
            select(IAMUserRole.user_id, OIDCRoleGrant.client_id, OIDCRoleGrant.app_role)
            .join(OIDCRoleGrant, col(OIDCRoleGrant.role_id) == IAMUserRole.role_id)
            .join(IAMRole, col(IAMRole.id) == IAMUserRole.role_id)
            .where(col(IAMUserRole.user_id).in_(chunk), col(IAMRole.is_active).is_(True))
        )
        for user_id, client_id, role in (*direct.all(), *through.all()):
            if (client_id, role) in live:
                held.setdefault(user_id, set()).add((client_id, role))
    out: dict[uuid.UUID, dict[str, list[str]]] = {}
    for user_id, pairs in held.items():
        by_client: dict[str, list[str]] = {}
        for client_id, role in sorted(pairs):
            by_client.setdefault(client_id, []).append(role)
        out[user_id] = by_client
    return out


async def user_app_roles(db: AsyncSession, user_id: uuid.UUID) -> dict[str, list[str]]:
    """Client id -> the roles the user holds there (direct and through provider roles)."""
    return (await app_roles_for_users(db, [user_id])).get(user_id, {})


@dataclass
class AppRoleHolding:
    """One client role a user holds, and how."""

    client_id: str
    role: str
    #: held directly (and then ``given_by`` and ``given_at`` say by whom and since when, when known)
    direct: bool = False
    #: the active provider roles that carry it
    carried_by: list[str] = field(default_factory=list)
    given_by: str | None = None
    given_at: datetime.datetime | None = None


async def app_role_holdings(db: AsyncSession, user_id: uuid.UUID) -> list[AppRoleHolding]:
    """Every client role the user holds (the ones :func:`user_app_roles` names), each marked as held
    directly, carried by provider roles, or both."""
    live = {
        (client_id, name)
        for client_id, name in (
            await db.exec(
                select(OIDCAppRole.client_id, OIDCAppRole.name).where(
                    col(OIDCAppRole.retired).is_(False)
                )
            )
        ).all()
    }
    found: dict[tuple[str, str], AppRoleHolding] = {}
    direct = await db.exec(select(OIDCUserAppRole).where(OIDCUserAppRole.user_id == user_id))
    for row in direct.all():
        if (row.client_id, row.role) in live:
            found[(row.client_id, row.role)] = AppRoleHolding(
                row.client_id, row.role, True, [], row.given_by, row.given_at
            )
    through = await db.exec(
        select(OIDCRoleGrant.client_id, OIDCRoleGrant.app_role, IAMRole.name)
        .join(IAMUserRole, col(IAMUserRole.role_id) == OIDCRoleGrant.role_id)
        .join(IAMRole, col(IAMRole.id) == OIDCRoleGrant.role_id)
        .where(IAMUserRole.user_id == user_id, col(IAMRole.is_active).is_(True))
        .order_by(col(IAMRole.name))
    )
    for client_id, app_role, via in through.all():
        if (client_id, app_role) in live:
            found.setdefault((client_id, app_role), AppRoleHolding(client_id, app_role))
            found[(client_id, app_role)].carried_by.append(via)
    return [found[key] for key in sorted(found)]


async def grant_to_role(
    db: AsyncSession, role_id: uuid.UUID, client_id: str, app_role: str
) -> bool:
    await _known_role(db, client_id, app_role)
    if await db.get(OIDCRoleGrant, (role_id, client_id, app_role)) is not None:
        return False
    db.add(OIDCRoleGrant(role_id=role_id, client_id=client_id, app_role=app_role))
    await db.commit()
    return True


async def ungrant_from_role(
    db: AsyncSession, role_id: uuid.UUID, client_id: str, app_role: str
) -> bool:
    row = await db.get(OIDCRoleGrant, (role_id, client_id, app_role))
    if row is None:
        return False
    await db.delete(row)
    await db.commit()
    return True


async def role_grants(db: AsyncSession, role_id: uuid.UUID) -> list[OIDCRoleGrant]:
    rows = await db.exec(select(OIDCRoleGrant).where(OIDCRoleGrant.role_id == role_id))
    return list(rows.all())
