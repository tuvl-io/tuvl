"""An invitation delivered by a real run (Postgres): the provider queues the workflow it names, the
workflow's agent takes the link and sends it, and the link's token is in nothing the provider keeps."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlmodel import SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tests.runtime.conftest import pg_engine  # noqa: F401 - shared fixture
from tuvl import Ctx, agent
from tuvl.core.auth import iam_service
from tuvl.core.auth import router as auth_router
from tuvl.core.auth.models import (
    IAMLoginAttempt,
    IAMPasswordToken,
    IAMRevokedToken,
    IAMRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMUser,
    IAMUserRole,
)
from tuvl.core.config import settings
from tuvl.core.oidc import keys as oidc_keys
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.models import PROVIDER_TABLES, OIDCInvitation
from tuvl.core.oidc.router import router as oidc_router
from tuvl.iam import take_invitation
from tuvl.runtime.code import AGENT_REGISTRY
from tuvl.runtime.host import RuntimeHost, set_host
from tuvl.runtime.models import RUNTIME_TABLES, SystemRun

from .conftest import SECRET, client_doc, delivery_workflow

TABLES = [
    t.__table__
    for t in (
        IAMUser,
        IAMRole,
        IAMUserRole,
        IAMRoleScope,
        IAMPasswordToken,
        IAMSessionEnd,
        IAMRevokedToken,
        IAMLoginAttempt,
        *PROVIDER_TABLES,
    )
]
HR = ("hr", SECRET)


class SendInvitationIn(BaseModel):
    invitation_id: str


@dataclass
class Provider:
    engine: AsyncEngine
    http: httpx.AsyncClient
    host: RuntimeHost
    outbox: list[dict[str, str]]

    async def work(self) -> None:
        await self.host.worker.claim_some()
        await self.host.worker.drain()

    async def kept(self) -> str:
        """Every row the provider keeps about runs, invitations and links, as text."""
        tables = [m.__table__ for m in RUNTIME_TABLES] + TABLES
        async with self.engine.connect() as conn:
            rows = [
                str(row)
                for table in tables
                for row in (await conn.execute(text(f'SELECT * FROM "{table.name}"'))).all()
            ]
        return "\n".join(rows)


@pytest.fixture
async def provider(
    pg_engine: AsyncEngine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Provider]:
    import tuvl.core.datasources.postgres as pg

    monkeypatch.setattr(settings, "tuvl_oidc_issuer", "https://iam.test")
    monkeypatch.setattr(settings, "tuvl_oidc_invite_workflow", "send_invitation")
    oidc_keys.reset()
    iam_service.reset_login_throttle()
    async with pg_engine.begin() as conn:
        await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
        await conn.run_sync(lambda c: SQLModel.metadata.create_all(c, tables=TABLES))

    async def rw() -> AsyncIterator[AsyncSession]:
        session = AsyncSession(pg_engine, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()

    monkeypatch.setattr(pg, "get_primary_rw_session", rw)
    outbox: list[dict[str, str]] = []
    saved_agents = dict(AGENT_REGISTRY)

    @agent("send_invitation")
    async def send_invitation(inp: SendInvitationIn, ctx: Ctx) -> dict[str, Any]:
        link = await take_invitation(inp.invitation_id)
        if link is None:
            return {"sent": False}
        ctx.log.info("invitation.sending", to=link.email, link=str(link))
        outbox.append(
            {"to": link.email, "url": f"https://iam.test/set-password#token={link.token}"}
        )
        return {"sent": True}

    saved_clients = dict(CLIENT_REGISTRY)
    CLIENT_REGISTRY.clear()
    register_client_from_dict(
        client_doc(require_role=True, directory={"create_users": True, "roles": ["employee"]})
    )
    host = RuntimeHost(pg_engine, workflows={"send_invitation": delivery_workflow()}, role="api")
    set_host(host)
    app = FastAPI()
    for r in (oidc_router, auth_router.router, auth_router.iam_router):
        app.include_router(r)
    app.dependency_overrides[auth_router._get_iam_session] = rw
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://iam.test")
    async with AsyncSession(pg_engine, expire_on_commit=False) as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])
    try:
        yield Provider(pg_engine, http, host, outbox)
    finally:
        await http.aclose()
        set_host(None)
        AGENT_REGISTRY.clear()
        AGENT_REGISTRY.update(saved_agents)
        CLIENT_REGISTRY.clear()
        CLIENT_REGISTRY.update(saved_clients)
        async with pg_engine.begin() as conn:
            await conn.run_sync(lambda c: SQLModel.metadata.drop_all(c, tables=TABLES))
        oidc_keys.reset()


async def test_the_run_sends_the_link_and_nothing_kept_holds_its_token(
    provider: Provider, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    created = await provider.http.post(
        "/oidc/users",
        json={"email": "mira@customer.test", "first_name": "Mira", "roles": ["employee"]},
        auth=HR,
    )
    assert created.status_code == 201, created.text
    assert provider.outbox == []  # queued, not sent by the request
    await provider.work()

    (mail,) = provider.outbox
    assert mail["to"] == "mira@customer.test"
    token = re.fullmatch(r"https://iam\.test/set-password#token=(\S+)", mail["url"])
    assert token is not None
    secret = token.group(1)

    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        (run,) = (await db.exec(select(SystemRun))).all()
        (stored,) = (await db.exec(select(IAMPasswordToken))).all()
    assert run.workflow == "send_invitation" and run.status == "completed", run
    assert run.trigger == "invitation" and run.principal is None
    assert set(run.input) == {"invitation_id"}
    assert stored.token_hash == iam_service._digest(secret)

    kept = await provider.kept()
    assert run.input["invitation_id"] in kept and stored.token_hash in kept
    assert secret not in kept
    assert secret not in created.text and secret not in caplog.text
    assert "invitation.sending" in caplog.text  # the agent logged the link's repr: no token in it

    done = await provider.http.post(
        "/auth/password/set", json={"token": secret, "password": "a-new-password-1"}
    )
    assert done.status_code == 204
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        user = await iam_service._verified_user(
            db, login_str="mira@customer.test", password="a-new-password-1"
        )
        assert user.created_by_client == "hr"
        assert await service.roles_for(db, user.id, "hr") == ["employee"]


async def test_a_run_of_a_replaced_invitation_sends_nothing(provider: Provider) -> None:
    created = await provider.http.post("/oidc/users", json={"email": "mira@customer.test"}, auth=HR)
    again = await provider.http.post(f"/oidc/users/{created.json()['id']}/invite", auth=HR)
    assert again.status_code == 200
    await provider.work()

    assert len(provider.outbox) == 1  # two runs, one mail: the newer invitation's
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        runs = (await db.exec(select(SystemRun))).all()
        tokens = (await db.exec(select(IAMPasswordToken))).all()
    assert sorted(r.status for r in runs) == ["completed", "completed"]
    assert len(tokens) == 1


async def test_calls_arriving_together_cannot_pass_the_hourly_limit(provider: Provider) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(
        client_doc(
            directory={"create_users": True, "roles": ["employee"], "max_invitations_per_hour": 3}
        )
    )
    answers = await asyncio.gather(
        *(
            provider.http.post("/oidc/users", json={"email": f"p{i}@customer.test"}, auth=HR)
            for i in range(8)
        )
    )
    assert sorted(a.status_code for a in answers) == [201] * 3 + [429] * 5
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        assert len((await db.exec(select(IAMUser))).all()) == 3
        assert len((await db.exec(select(SystemRun))).all()) == 3


async def test_asks_arriving_together_cannot_pass_a_persons_hour(provider: Provider) -> None:
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        await iam_service.create_user(db, email="ada@corp.test", password="pw-123456!")
    answers = await asyncio.gather(
        *(
            provider.http.post("/auth/password/forgot", json={"email": "ada@corp.test"})
            for _ in range(8)
        )
    )
    assert [a.status_code for a in answers] == [202] * 8
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        invitations = (await db.exec(select(OIDCInvitation))).all()
        # an ask that finds the one before it still on its way to delivery joins it
        assert 1 <= len(invitations) <= 3 and {i.reason for i in invitations} == {"forgot"}
        assert all(i.started_at is not None for i in invitations)
        assert len((await db.exec(select(SystemRun))).all()) == len(invitations)
    # the run of the newest ask sends the link, and it sets a new password
    await provider.work()
    (mail,) = provider.outbox
    token = mail["url"].partition("#token=")[2]
    answer = await provider.http.post(
        "/auth/password/set", json={"token": token, "password": "a-new-password-1"}
    )
    assert answer.status_code == 204
    assert token not in await provider.kept()


async def test_an_older_database_gets_the_reason_of_its_invitations(provider: Provider) -> None:
    import tuvl.core.datasources.postgres as pg

    created = await provider.http.post("/oidc/users", json={"email": "mira@customer.test"}, auth=HR)
    assert created.status_code == 201, created.text
    table = OIDCInvitation.__table__.name
    async with provider.engine.begin() as conn:
        await conn.execute(text(f'ALTER TABLE "{table}" DROP COLUMN reason'))
    async with provider.engine.begin() as conn:
        await pg.ensure_iam_columns(conn)
        await pg.ensure_iam_columns(conn)  # a second start changes nothing
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        assert [i.reason for i in (await db.exec(select(OIDCInvitation))).all()] == ["invitation"]


async def test_the_same_address_created_by_calls_arriving_together_is_one_person_and_one_mail(
    provider: Provider,
) -> None:
    answers = await asyncio.gather(
        *(
            provider.http.post(
                "/oidc/users", json={"email": "mira@customer.test", "roles": ["employee"]}, auth=HR
            )
            for _ in range(6)
        )
    )
    assert sorted(a.status_code for a in answers) == [200] * 5 + [201]
    assert len({a.json()["id"] for a in answers}) == 1
    async with AsyncSession(provider.engine, expire_on_commit=False) as db:
        assert len((await db.exec(select(IAMUser))).all()) == 1
        assert len((await db.exec(select(SystemRun))).all()) == 1
    await provider.work()
    assert len(provider.outbox) == 1


async def test_the_start_check_names_a_workflow_that_is_missing(
    provider: Provider, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from tuvl.core.oidc import directory

    directory.check_delivery_at_boot()
    assert "oidc.invitation.no_delivery" not in caplog.text
    monkeypatch.setattr(settings, "tuvl_oidc_invite_workflow", "send_invitations")
    directory.check_delivery_at_boot()
    assert "oidc.invitation.no_delivery" in caplog.text and "send_invitations" in caplog.text
    refused = await provider.http.post("/oidc/users", json={"email": "x@customer.test"}, auth=HR)
    assert refused.status_code == 409
