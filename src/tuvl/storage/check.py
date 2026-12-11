"""Connectivity check: list, write, read back and delete a probe object, then probe create-only writes and paging."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from tuvl.storage.errors import Conflict, StorageError
from tuvl.storage.store import Store

PAYLOAD = b"tuvl check storage"
OTHER = b"tuvl check storage, second write"


async def check_store(store: Store) -> list[tuple[str, str | None]]:
    """Each step as ``(name, error or None)``; a read-only store is only listed."""
    key = f".tuvl-check/{uuid.uuid4().hex}"
    steps: list[tuple[str, str | None]] = []

    async def step(label: str, call: Callable[[], Awaitable[Any]]) -> bool:
        try:
            await call()
        except StorageError as exc:
            steps.append((label, f"{type(exc).__name__}: {exc}"))
            return False
        steps.append((label, None))
        return True

    async def read_back() -> None:
        data, _ = await store.get(key)
        if data != PAYLOAD:
            raise StorageError("the object read back differs from what was written")

    async def create_only() -> None:
        # A different body: a put refused for an identical body is taken for a retry of its own first attempt.
        try:
            await store.put(key, OTHER, content_type="text/plain")
        except Conflict:
            return
        except StorageError as exc:
            raise StorageError(
                f"the service rejected the second write with {exc}; put with if_exists: fail "
                "(the default) cannot be relied on to refuse an overwrite"
            ) from exc
        raise StorageError(
            "the service accepted a second write to the same key and overwrote the object "
            "(it ignores the create-only header); put with if_exists: fail (the default) "
            "overwrites silently on this service"
        )

    async def paging() -> None:
        prefix = f"{key}-pages/"
        first, second = f"{prefix}a", f"{prefix}b"
        written: list[str] = []
        try:
            for name in (first, second):
                await store.put(name, PAYLOAD, content_type="text/plain", if_exists="overwrite")
                written.append(name)
            page = await store.list(prefix=prefix, limit=1)
            names = [b.key for b in page.items]
            if len(names) > 1:
                raise StorageError(
                    f"a list with limit 1 returned {len(names)} keys (the service ignores max-keys); "
                    "list limits and cursors are unreliable on it"
                )
            if page.cursor is None:
                raise StorageError(
                    f"a list with limit 1 returned {len(names)} of 2 keys and no continuation token "
                    "(the service answers ListObjectsV2 in the version 1 form); a list longer than "
                    "one page is cut short without a sign, so list and cursor paging are unsafe on it"
                )
            nxt = await store.list(prefix=prefix, limit=1, cursor=page.cursor)
            if names != [first] or [b.key for b in nxt.items] != [second]:
                raise StorageError(
                    f"paging with the cursor returned {names} then {[b.key for b in nxt.items]}, "
                    f"expected [{first!r}] then [{second!r}]; cursor paging is unsafe on this service"
                )
        finally:
            for name in written:
                try:
                    await store.delete(name)
                except StorageError as exc:
                    steps.append(("paging cleanup", f"{type(exc).__name__}: {exc}; remove {name}"))

    if not await step("list", lambda: store.list(limit=1)) or store.spec.readonly:
        return steps
    if await step("put", lambda: store.put(key, PAYLOAD, content_type="text/plain")):
        await step("head", lambda: store.head(key))
        await step("get", read_back)
        await step("create-only", create_only)
        await step("delete", lambda: store.delete(key))
        await step("paging", paging)
    return steps
