"""What an application may do with the people of each directory: nothing, ``read`` or ``write``.

``read``: their people may sign in to it, and it sees those who hold one of its roles or whom it made.
``write``: it also creates and invites people into the directory and removes people it made. A file
gives its application an entry for ``default`` only (``write`` when ``directory.create_users`` is true,
else ``read``); every other entry is a row of ``tuvl_system_oidc_client_directories``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth.models import DEFAULT_DIRECTORY, IAMUser
from tuvl.core.oidc.clients import OIDCClient
from tuvl.core.oidc.models import OIDCClientDirectory

READ = "read"
WRITE = "write"
LEVELS = (READ, WRITE)


@dataclass(frozen=True)
class Entry:
    directory: str
    access: str
    source: Literal["file", "stored"]


def file_entry(client: OIDCClient) -> Entry:
    return Entry(DEFAULT_DIRECTORY, WRITE if client.directory.create_users else READ, "file")


def _gives_default(client: OIDCClient) -> bool:
    return not client.stored


async def entries_of(db: AsyncSession, client: OIDCClient) -> list[Entry]:
    found = await db.exec(
        select(OIDCClientDirectory)
        .where(OIDCClientDirectory.client_id == client.client_id)
        .execution_options(populate_existing=True)
    )
    entries = [Entry(r.directory, r.access, "stored") for r in found.all()]
    if _gives_default(client):
        entries = [e for e in entries if e.directory != DEFAULT_DIRECTORY]
        entries.append(file_entry(client))
    return sorted(entries, key=lambda e: e.directory)


async def access_of(db: AsyncSession, client: OIDCClient, directory: str) -> str | None:
    if _gives_default(client) and directory == DEFAULT_DIRECTORY:
        return file_entry(client).access
    row = await db.get(OIDCClientDirectory, (client.client_id, directory), populate_existing=True)
    return row.access if row is not None else None


async def writable(db: AsyncSession, client: OIDCClient) -> list[str]:
    return [e.directory for e in await entries_of(db, client) if e.access == WRITE]


async def directory_of(db: AsyncSession, user_id: uuid.UUID) -> str | None:
    found = await db.exec(select(IAMUser.directory).where(col(IAMUser.id) == user_id))
    return found.first()


async def signs_in(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID) -> bool:
    """Whether the person's directory is one *client* has any access to."""
    directory = await directory_of(db, user_id)
    return directory is not None and await access_of(db, client, directory) is not None


async def set_access(db: AsyncSession, client_id: str, directory: str, access: str) -> None:
    row = await db.get(OIDCClientDirectory, (client_id, directory), populate_existing=True)
    if row is None:
        db.add(OIDCClientDirectory(client_id=client_id, directory=directory, access=access))
    else:
        row.access = access


async def remove_access(db: AsyncSession, client_id: str, directory: str) -> bool:
    row = await db.get(OIDCClientDirectory, (client_id, directory), populate_existing=True)
    if row is not None:
        await db.delete(row)
    return row is not None
