"""Directories of people: the built-in ``default`` and those an administrator adds.

A person is in exactly one directory, and an address stays unique across all of them. Directories split
the provider's people; they have nothing to do with ``multi_tenant``.
"""

from __future__ import annotations

import datetime
import re
import unicodedata

from sqlalchemy import delete, func
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth.models import DEFAULT_DIRECTORY, IAMDirectory, IAMUser

ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
NAME_MAX = 100
DESCRIPTION_MAX = 500


class DirectoryNotFoundError(LookupError):
    """No directory has this id."""


class DirectoryExistsError(Exception):
    """The id is taken."""


class DirectoryInUseError(Exception):
    """The directory cannot be removed: it is built in, or it holds people."""


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


def problems(*, name: str | None, description: str | None) -> list[str]:
    out: list[str] = []
    if name is not None and (
        not name.strip()
        or len(name.strip()) > NAME_MAX
        or any(unicodedata.category(c).startswith("C") for c in name)
    ):
        out.append(f"name must be 1 to {NAME_MAX} characters, without control characters")
    if description is not None and (
        len(description) > DESCRIPTION_MAX
        or any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in description)
    ):
        out.append(f"description must be at most {DESCRIPTION_MAX} characters")
    return out


def id_problem(directory_id: str) -> str | None:
    if ID_RE.fullmatch(directory_id):
        return None
    return "id must be lowercase letters, digits, '_' or '-', starting with a letter"


async def ensure_default(db: AsyncSession) -> IAMDirectory:
    """The built-in directory, made when it is missing."""
    row = await db.get(IAMDirectory, DEFAULT_DIRECTORY)
    if row is not None:
        return row
    at = _now()
    row = IAMDirectory(
        id=DEFAULT_DIRECTORY,
        name="Default",
        description="Everyone who existed before directories did.",
        created_at=at,
        updated_at=at,
        created_by="system",
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()  # a request that arrived together made it
        found = await db.get(IAMDirectory, DEFAULT_DIRECTORY)
        if found is None:
            raise
        return found
    return row


async def get(db: AsyncSession, directory_id: str, *, lock: bool = False) -> IAMDirectory | None:
    """The directory, or ``None``. With *lock* it is held with a shared lock until the transaction ends:
    removing it waits for the people being put into it."""
    if directory_id == DEFAULT_DIRECTORY:
        return await ensure_default(db)
    if not ID_RE.fullmatch(directory_id):
        return None
    query = select(IAMDirectory).where(IAMDirectory.id == directory_id)
    if lock:
        query = query.with_for_update(read=True)
    return (await db.exec(query.execution_options(populate_existing=True))).first()


async def usable(db: AsyncSession, directory_id: str) -> bool:
    """Whether people may be put into *directory_id*. The built-in one always exists: no lookup. Another
    is held with a shared lock until the transaction ends: removing it waits for them."""
    return directory_id == DEFAULT_DIRECTORY or await get(db, directory_id, lock=True) is not None


async def require(db: AsyncSession, directory_id: str) -> None:
    if not await usable(db, directory_id):
        raise DirectoryNotFoundError(directory_id)


async def list_all(db: AsyncSession) -> list[tuple[IAMDirectory, int]]:
    await ensure_default(db)
    counts = dict(
        (
            await db.exec(select(IAMUser.directory, func.count()).group_by(col(IAMUser.directory)))
        ).all()
    )
    rows = (await db.exec(select(IAMDirectory).order_by(col(IAMDirectory.id)))).all()
    return [(row, int(counts.get(row.id, 0))) for row in rows]


async def count_people(db: AsyncSession, directory_id: str) -> int:
    found = await db.exec(select(func.count()).where(IAMUser.directory == directory_id))
    return int(found.one())


async def create(
    db: AsyncSession, directory_id: str, name: str, description: str | None, admin: str
) -> IAMDirectory:
    await ensure_default(db)
    if await db.get(IAMDirectory, directory_id) is not None:
        raise DirectoryExistsError(directory_id)
    at = _now()
    row = IAMDirectory(
        id=directory_id,
        name=name.strip(),
        description=description,
        created_at=at,
        updated_at=at,
        created_by=admin,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise DirectoryExistsError(directory_id) from exc
    return row


async def update(
    db: AsyncSession, row: IAMDirectory, fields: dict[str, str | None]
) -> IAMDirectory:
    if "name" in fields and fields["name"] is not None:
        row.name = fields["name"].strip()
    if "description" in fields:
        row.description = fields["description"]
    row.updated_at = _now()
    await db.commit()
    return row


async def remove(db: AsyncSession, directory_id: str) -> None:
    """Delete a directory that holds nobody, with the access applications had to it."""
    from tuvl.core.oidc.models import OIDCClientDirectory

    if directory_id == DEFAULT_DIRECTORY:
        raise DirectoryInUseError("the built-in directory cannot be removed")
    # the row is held until the commit: a person put into it in the meantime waits, and finds it gone
    row = (
        await db.exec(
            select(IAMDirectory)
            .where(IAMDirectory.id == directory_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).first()
    if row is None:
        raise DirectoryNotFoundError(directory_id)
    if await count_people(db, directory_id):
        raise DirectoryInUseError("the directory still holds people: move or remove them first")
    await db.exec(
        delete(OIDCClientDirectory).where(col(OIDCClientDirectory.directory) == directory_id)
    )
    await db.delete(row)
    await db.commit()
