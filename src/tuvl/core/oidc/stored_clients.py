"""Applications an administrator registers while the provider runs (``tuvl_system_oidc_clients``).

A file that declares a ``client_id`` always wins over a stored application of the same id. The client
secret is made here, handed out once, and kept as its SHA-256 only.
"""

from __future__ import annotations

import datetime
import hashlib
import secrets
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.oidc.clients import (
    CLIENT_ID_RE,
    CLIENT_REGISTRY,
    DEFAULT_INVITATIONS_PER_HOUR,
    KIND,
    Directory,
    OIDCClient,
    client_problems,
    secret_digest,
)
from tuvl.core.oidc.models import (
    OIDCAppRole,
    OIDCClientDirectory,
    OIDCCode,
    OIDCRoleGrant,
    OIDCStoredClient,
    OIDCToken,
    OIDCUserAppRole,
)

MAX_KEEP_OLD_HOURS = 168
DEFAULT_KEEP_OLD_HOURS = 24

#: what an administrator may set, with the value a new application gets
FIELDS: dict[str, Any] = {
    "description": None,
    "redirect_uris": [],
    "post_logout_redirect_uris": [],
    "sign_in_page": None,
    "id_token_alg": "RS256",
    "refresh_tokens": True,
    "require_role": False,
    "assignable_roles": [],
    "max_invitations_per_hour": DEFAULT_INVITATIONS_PER_HOUR,
    "enabled": True,
}


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def new_client_secret() -> str:
    return secrets.token_urlsafe(32)


def to_client(row: OIDCStoredClient) -> OIDCClient:
    return OIDCClient(
        client_id=row.client_id,
        secret="",
        redirect_uris=tuple(row.redirect_uris),
        post_logout_redirect_uris=tuple(row.post_logout_redirect_uris),
        id_token_alg=row.id_token_alg,
        refresh_tokens=row.refresh_tokens,
        description=row.description,
        require_role=row.require_role,
        sign_in_page=row.sign_in_page,
        directory=Directory(
            roles=frozenset(row.assignable_roles),
            max_invitations_per_hour=row.max_invitations_per_hour,
        ),
        stored=True,
        secret_hash=row.secret_hash,
        old_secret_hash=row.old_secret_hash,
        old_secret_expires_at=row.old_secret_expires_at,
    )


async def find_client(db: AsyncSession, client_id: str) -> OIDCClient | None:
    """The application a request names: the one a file declares, else the stored one when it is switched
    on, else ``None``. The database is read on every call, so a change holds at once in every process."""
    declared = CLIENT_REGISTRY.get(client_id)
    if declared is not None:
        return declared
    if not CLIENT_ID_RE.fullmatch(client_id):
        return None
    row = await db.get(OIDCStoredClient, client_id, populate_existing=True)
    return to_client(row) if row is not None and row.enabled else None


async def _advisory(db: AsyncSession, client_id: str, *, shared: bool) -> None:
    connection = await db.connection()
    if connection.dialect.name != "postgresql":
        return
    key = int.from_bytes(hashlib.sha256(f"oidc-client:{client_id}".encode()).digest()[:8], "big")
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    await connection.execute(text(f"SELECT {function}(:k)"), {"k": key - (1 << 63)})


async def lock_for_change(db: AsyncSession, client: OIDCClient) -> None:
    """Hold *client* until the transaction ends against codes and tokens being issued, so that a change
    of its access is seen by every issue that starts after it and waits for those under way."""
    if client.stored:
        await db.exec(
            select(OIDCStoredClient.client_id)
            .where(OIDCStoredClient.client_id == client.client_id)
            .with_for_update()
        )
    else:
        await _advisory(db, client.client_id, shared=False)


async def hold_enabled(db: AsyncSession, client: OIDCClient) -> bool:
    """Whether *client* may be given a code or tokens now. A stored application's row is read with a
    shared lock that lasts until the caller's commit: switching it off or deleting it waits for the
    codes and tokens being issued, and what it then removes includes them. The same for the access an
    administrator changes, of a file's application too, which has no row: see :func:`lock_for_change`."""
    if not client.stored:
        await _advisory(db, client.client_id, shared=True)
        return True
    found = await db.exec(
        select(OIDCStoredClient.enabled)
        .where(OIDCStoredClient.client_id == client.client_id)
        .with_for_update(read=True)
    )
    return found.first() is True


async def get_row(
    db: AsyncSession, client_id: str, *, lock: bool = False
) -> OIDCStoredClient | None:
    """The stored application, enabled or not. With *lock* the row is held until the transaction ends."""
    if not CLIENT_ID_RE.fullmatch(client_id):
        return None
    query = select(OIDCStoredClient).where(OIDCStoredClient.client_id == client_id)
    if lock:
        query = query.with_for_update()
    return (await db.exec(query.execution_options(populate_existing=True))).first()


async def list_rows(db: AsyncSession) -> list[OIDCStoredClient]:
    found = await db.exec(select(OIDCStoredClient).order_by(col(OIDCStoredClient.client_id)))
    return list(found.all())


def fields_of(row: OIDCStoredClient) -> dict[str, Any]:
    return {name: getattr(row, name) for name in FIELDS}


def problems_of(client_id: str, fields: dict[str, Any]) -> list[str]:
    """What is wrong with *fields*, by the rules a file is held to (``client_problems``)."""
    metadata: dict[str, Any] = {"name": client_id}
    if fields.get("description") is not None:
        metadata["description"] = fields["description"]
    spec = {
        key: fields[key]
        for key in (
            "redirect_uris",
            "post_logout_redirect_uris",
            "sign_in_page",
            "id_token_alg",
            "refresh_tokens",
            "require_role",
        )
        if key in fields
    }
    document = {"kind": KIND, "version": "v1", "metadata": metadata, "enabled": fields["enabled"]}
    directory = {
        "roles": fields["assignable_roles"],
        "max_invitations_per_hour": fields["max_invitations_per_hour"],
    }
    return client_problems({**document, "spec": {**spec, "directory": directory}}, stored=True)


class ClientExistsError(Exception):
    """The ``client_id`` is taken, by a file or by a stored application."""


async def create(
    db: AsyncSession,
    client_id: str,
    fields: dict[str, Any],
    admin: str,
    access: dict[str, str] | None = None,
) -> tuple[OIDCStoredClient, str]:
    """Store a new application, with its access to directories, and the secret it is given (shown once,
    never kept)."""
    if client_id in CLIENT_REGISTRY or await get_row(db, client_id) is not None:
        raise ClientExistsError(client_id)
    secret = new_client_secret()
    at = _now()
    row = OIDCStoredClient(
        client_id=client_id,
        **{**FIELDS, **fields},
        secret_hash=secret_digest(secret),
        created_at=at,
        updated_at=at,
        created_by=admin,
        updated_by=admin,
    )
    db.add(row)
    for directory, level in (access or {}).items():
        db.add(OIDCClientDirectory(client_id=client_id, directory=directory, access=level))
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # two requests with one id: the second finds the row the first made
        if await get_row(db, client_id) is None:
            raise
        raise ClientExistsError(client_id) from exc
    return row, secret


async def update(
    db: AsyncSession, row: OIDCStoredClient, fields: dict[str, Any], admin: str
) -> OIDCStoredClient:
    for name, value in fields.items():
        setattr(row, name, value)
    row.updated_at = _now()
    row.updated_by = admin
    await db.commit()
    return row


async def rotate(db: AsyncSession, row: OIDCStoredClient, keep_old_hours: int, admin: str) -> str:
    """A new secret. The current one stays valid for *keep_old_hours* (0: it ends now); an older one
    that was still alive ends."""
    secret = new_client_secret()
    at = _now()
    keep = keep_old_hours > 0
    row.old_secret_hash = row.secret_hash if keep else None
    row.old_secret_expires_at = at + datetime.timedelta(hours=keep_old_hours) if keep else None
    row.secret_hash = secret_digest(secret)
    row.updated_at = at
    row.updated_by = admin
    await db.commit()
    return secret


async def end_old_secret(db: AsyncSession, row: OIDCStoredClient, admin: str) -> None:
    row.old_secret_hash = None
    row.old_secret_expires_at = None
    row.updated_at = _now()
    row.updated_by = admin
    await db.commit()


def has_old_secret(row: OIDCStoredClient) -> bool:
    return bool(
        row.old_secret_hash
        and row.old_secret_expires_at is not None
        and row.old_secret_expires_at > _now()
    )


async def remove(db: AsyncSession, row: OIDCStoredClient) -> dict[str, int]:
    """Delete the registration and everything issued to the application or published by it, in one
    transaction. How many rows went from each table is returned."""
    client_id = row.client_id
    counts: dict[str, int] = {}
    for label, table in (
        ("codes", OIDCCode),
        ("tokens", OIDCToken),
        ("user_roles", OIDCUserAppRole),
        ("role_grants", OIDCRoleGrant),
        ("roles", OIDCAppRole),
        ("directories", OIDCClientDirectory),
    ):
        done = await db.exec(delete(table).where(col(table.client_id) == client_id))
        counts[label] = done.rowcount
    await db.delete(row)
    await db.commit()
    return counts
