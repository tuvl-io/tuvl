"""Requests that change the same sign-in take its rows in one order (Postgres: real concurrent connections).

Each test stops one request after it took some rows and starts the other, so that the interleaving that
makes two requests wait for each other is the same on every run."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.oidc.test_single_use_pg import (  # noqa: F401 - the shared fixture and helpers
    CLIENT,
    _a_request_waits_for_a_lock,
    _signed_in,
    hub,
)
from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMSessionEnd, IAMUser
from tuvl.core.oidc import service
from tuvl.core.oidc import stored_clients as stored
from tuvl.core.oidc.models import OIDCCode, OIDCSession, OIDCToken


async def _tokens(
    engine: AsyncEngine, client: Any = CLIENT, *, sso: Any, user: Any
) -> dict[str, Any]:
    async with AsyncSession(engine, expire_on_commit=False) as db:
        return await service.issue_tokens(
            db,
            service.Grant(
                client=client, user=user, session_id=sso.id, scope="openid", auth_time=sso.auth_time
            ),
        )


async def test_a_sign_out_and_a_refresh_of_one_session_do_not_wait_for_each_other(
    hub: AsyncEngine,  # noqa: F811
) -> None:
    """The refresh holds the token it claimed and then touches the session; the sign-out holds the session
    and then revokes its tokens."""
    user, sso = await _signed_in(hub)
    first = await _tokens(hub, sso=sso, user=user)
    refreshing, signing_out = AsyncSession(hub, expire_on_commit=False), AsyncSession(hub)

    grant = await service.refresh_grant(
        refreshing, client=CLIENT, refresh_token=first["refresh_token"]
    )
    ending = asyncio.create_task(service.end_session(signing_out, sso.id))
    await _a_request_waits_for_a_lock(hub)
    issued = await service.issue_tokens(refreshing, grant)
    await refreshing.close()
    await ending

    async with AsyncSession(hub) as db:
        session = await db.get(OIDCSession, sso.id)
        assert session is not None and session.ended_at is not None
        # the refresh finished first, and the sign-out revoked what it issued
        assert issued["refresh_token"]
        live = await db.exec(select(OIDCToken).where(col(OIDCToken.revoked).is_(False)))
        assert live.all() == []
    await signing_out.close()


async def test_removing_a_person_and_a_refresh_of_their_session_do_not_wait_for_each_other(
    hub: AsyncEngine,  # noqa: F811
) -> None:
    """Removing a person holds their row and then the rows of their sessions and tokens that go with it; a
    refresh needs their row again when it stores the new tokens."""
    ends = IAMSessionEnd.__table__  # type: ignore[attr-defined]
    async with hub.begin() as conn:
        await conn.run_sync(ends.create, checkfirst=True)
    user, sso = await _signed_in(hub)
    first = await _tokens(hub, sso=sso, user=user)
    refreshing, removing = AsyncSession(hub, expire_on_commit=False), AsyncSession(hub)

    grant = await service.refresh_grant(
        refreshing, client=CLIENT, refresh_token=first["refresh_token"]
    )
    removal = asyncio.create_task(iam_service.delete_user(removing, user.id))
    await _a_request_waits_for_a_lock(hub)
    await service.issue_tokens(refreshing, grant)
    await refreshing.close()
    await removal

    async with AsyncSession(hub) as db:
        assert await db.get(IAMUser, user.id) is None
        assert (await db.exec(select(OIDCToken))).all() == []
        assert (await db.exec(select(OIDCSession))).all() == []
    await removing.close()
    async with hub.begin() as conn:
        await conn.run_sync(ends.drop, checkfirst=True)


async def _end_one(db: AsyncSession, sso: Any, user: Any) -> None:
    await service.end_session(db, sso.id)


async def _end_all_of_a_person(db: AsyncSession, sso: Any, user: Any) -> None:
    await service.end_user_sessions(db, user.id)
    await db.commit()


@pytest.mark.parametrize("sign_out", [_end_one, _end_all_of_a_person])
async def test_a_sign_out_and_the_removal_of_an_application_do_not_wait_for_each_other(
    hub: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    sign_out: Any,
) -> None:
    """Removing an application deletes its codes and then its tokens; ending a session, or every session
    of a person, must take the same two in that order. The removal is stopped after the codes."""
    user, sso = await _signed_in(hub)
    async with AsyncSession(hub, expire_on_commit=False) as db:
        row, _ = await stored.create(
            db, "stored-hr", {"redirect_uris": ["https://hr.test/cb"]}, "admin"
        )
        app = stored.to_client(row)
        await service.issue_code(
            db,
            client=app,
            session=sso,
            redirect_uri="https://hr.test/cb",
            scope="openid",
            nonce=None,
            code_challenge="c" * 43,
        )
    await _tokens(hub, app, sso=sso, user=user)

    removing_session = AsyncSession(hub, expire_on_commit=False)
    after_codes, release = asyncio.Event(), asyncio.Event()
    run = removing_session.exec

    async def stopped_after_the_codes(statement: Any, *args: Any, **kwargs: Any) -> Any:
        result = await run(statement, *args, **kwargs)
        if OIDCCode.__tablename__ in str(statement):
            after_codes.set()
            await release.wait()
        return result

    monkeypatch.setattr(removing_session, "exec", stopped_after_the_codes)

    locked = await stored.get_row(removing_session, "stored-hr", lock=True)
    assert locked is not None
    removal = asyncio.create_task(stored.remove(removing_session, locked))
    await after_codes.wait()
    signing_out = AsyncSession(hub)
    ending = asyncio.create_task(sign_out(signing_out, sso, user))
    await _a_request_waits_for_a_lock(hub)
    release.set()
    await asyncio.gather(removal, ending)

    async with AsyncSession(hub) as db:
        assert (await db.exec(select(OIDCToken))).all() == []
        session = await db.get(OIDCSession, sso.id)
        assert session is not None and session.ended_at is not None
    await removing_session.close()
    await signing_out.close()


async def test_a_refresh_that_meets_a_sign_out_under_way_is_refused(
    hub: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, sso = await _signed_in(hub)
    first = await _tokens(hub, sso=sso, user=user)
    signing_out, refreshing = AsyncSession(hub), AsyncSession(hub, expire_on_commit=False)
    revoked, release = asyncio.Event(), asyncio.Event()
    run = signing_out.exec

    async def stopped_after_the_tokens(statement: Any, *args: Any, **kwargs: Any) -> Any:
        result = await run(statement, *args, **kwargs)
        if OIDCToken.__tablename__ in str(statement):
            revoked.set()
            await release.wait()
        return result

    monkeypatch.setattr(signing_out, "exec", stopped_after_the_tokens)

    ending = asyncio.create_task(service.end_session(signing_out, sso.id))
    await revoked.wait()
    refresh = asyncio.create_task(
        service.refresh_grant(refreshing, client=CLIENT, refresh_token=first["refresh_token"])
    )
    await _a_request_waits_for_a_lock(hub)
    release.set()
    await ending
    with pytest.raises(service.OAuthError) as refused:
        await refresh

    assert refused.value.error == "invalid_grant"
    async with AsyncSession(hub) as db:
        live = await db.exec(select(OIDCToken).where(col(OIDCToken.revoked).is_(False)))
        assert live.all() == []
    await signing_out.close()
    await refreshing.close()
