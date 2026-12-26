"""A central IAM (OpenID provider) and a module signed in through it, in one process.

Each has its own SQLite database. The module reaches the provider through an ASGI transport, so the whole
flow (authorize, sign in, code, tokens, role sync, refresh, logout) runs without a network.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.contract.schema import WorkflowDocument
from tuvl.core.auth import iam_service
from tuvl.core.auth import router as auth_router
from tuvl.core.auth.blacklist import token_blacklist
from tuvl.core.auth.federation import router as federation_router
from tuvl.core.auth.federation_loader import FEDERATION_FAILED, FEDERATION_REGISTRY
from tuvl.core.auth.models import (
    IAMDirectory,
    IAMLoginAttempt,
    IAMOAuthState,
    IAMPasswordToken,
    IAMRevokedToken,
    IAMRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMUser,
    IAMUserRole,
)
from tuvl.core.config import settings
from tuvl.core.oidc import connector
from tuvl.core.oidc import keys as oidc_keys
from tuvl.core.oidc.admin import admin_router as oidc_admin_router
from tuvl.core.oidc.admin import directories_router
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.models import CLIENT_TABLES, PROVIDER_TABLES
from tuvl.core.oidc.router import router as oidc_router
from tuvl.runtime.host import set_host

ISSUER = "https://iam.test"
MODULE = "https://hr.test"
CALLBACK = f"{MODULE}/auth/oauth/central/callback"
SECRET = "hr-secret-0123456789abcdef"

_TABLES = [
    IAMDirectory,
    IAMUser,
    IAMRole,
    IAMUserRole,
    IAMRoleScope,
    IAMSessionEnd,
    IAMRevokedToken,
    IAMLoginAttempt,
    IAMOAuthState,
    IAMPasswordToken,
    *PROVIDER_TABLES,
    *CLIENT_TABLES,
]


async def _engine() -> AsyncEngine:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all, tables=[t.__table__ for t in _TABLES])
    return engine


def _session_dep(engine: AsyncEngine):
    async def dep() -> AsyncIterator[AsyncSession]:
        session = AsyncSession(engine, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()

    return dep


def client_doc(name: str = "hr", **spec: Any) -> dict[str, Any]:
    return {
        "kind": "OIDCClient",
        "version": "v1",
        "metadata": {"name": name, "description": "HR module"},
        "spec": {
            "client_secret": SECRET,
            "redirect_uris": [CALLBACK],
            "post_logout_redirect_uris": [f"{MODULE}/"],
            **spec,
        },
    }


def admin() -> dict[str, str]:
    from tuvl.core.auth.token import mint_token

    return {"Authorization": f"Bearer {mint_token('admin', [], ['iam:admin'], ttl_seconds=60)}"}


def delivery_workflow(**http: Any) -> WorkflowDocument:
    """The workflow a provider project names in ``TUVL_OIDC_INVITE_WORKFLOW``."""
    trigger: dict[str, Any] = {"input": {"invitation_id": "str"}}
    if http:
        trigger["http"] = {"path": "/api/invitations", **http}
    return WorkflowDocument.model_validate(
        {
            "kind": "Workflow",
            "version": "tuvl/v2",
            "metadata": {"name": "send_invitation"},
            "spec": {
                "trigger": trigger,
                "agents": [
                    {
                        "id": "send",
                        "description": "send the invitation",
                        "engine": "code",
                        "code": {"run": "send_invitation"},
                        "inputs": {"invitation_id": "str"},
                        "outputs": {"sent": "bool"},
                        "routes": {"default": "END", "error": "END.failed"},
                    }
                ],
                "outputs": {"default": {"body": {"sent": "{{ sent }}"}}, "failed": {"status": 500}},
            },
        }
    )


class Delivery:
    """Stands in for the runtime: records the runs the provider queues, without running them."""

    def __init__(self) -> None:
        self.workflows: dict[str, WorkflowDocument] = {"send_invitation": delivery_workflow()}
        self.runs: list[dict[str, Any]] = []
        self.down = False

    def registry(self) -> dict[str, WorkflowDocument]:
        return self.workflows

    async def enqueue(
        self, doc: WorkflowDocument, payload: Any, *, principal: str | None, trigger: str
    ) -> uuid.UUID:
        if self.down:
            raise RuntimeError("the queue is down")
        self.runs.append(
            {
                "workflow": doc.metadata.name,
                "input": dict(payload),
                "principal": principal,
                "trigger": trigger,
            }
        )
        return uuid.uuid4()

    @property
    def invitations(self) -> list[uuid.UUID]:
        return [uuid.UUID(run["input"]["invitation_id"]) for run in self.runs]


@pytest.fixture
def delivery(monkeypatch: pytest.MonkeyPatch) -> Iterator[Delivery]:
    host = Delivery()
    monkeypatch.setattr(settings, "tuvl_oidc_invite_workflow", "send_invitation")
    set_host(host)  # type: ignore[arg-type]
    try:
        yield host
    finally:
        set_host(None)


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return verifier, challenge.decode()


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def form_fields(html: str) -> dict[str, str]:
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', html))


@dataclass
class World:
    hub_db: AsyncEngine
    module_db: AsyncEngine
    hub: httpx.AsyncClient  # a browser talking to the provider
    module: httpx.AsyncClient  # a browser talking to the module

    async def hub_session(self) -> AsyncSession:
        return AsyncSession(self.hub_db, expire_on_commit=False)

    async def module_session(self) -> AsyncSession:
        return AsyncSession(self.module_db, expire_on_commit=False)

    async def hub_user(self, email: str = "ada@corp.test", password: str = "pw-123456!") -> IAMUser:
        async with await self.hub_session() as db:
            user, _ = await iam_service.create_user(
                db, email=email, password=password, first_name="Ada", last_name="Lovelace"
            )
            return user

    async def sign_in(
        self,
        *,
        email: str = "ada@corp.test",
        password: str = "pw-123456!",
        scope: str = "openid profile email roles",
        nonce: str | None = "n-1",
        client_id: str = "hr",
    ) -> tuple[str, str]:
        """Authorize at the provider (signing in when asked); returns (code, verifier)."""
        verifier, challenge = pkce()
        params = {
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": scope,
            "state": "s-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if nonce:
            params["nonce"] = nonce
        resp = await self.hub.get("/oidc/authorize", params=params)
        if resp.status_code == 200:
            fields = form_fields(resp.text)
            fields.update({"email": email, "password": password})
            resp = await self.hub.post("/oidc/login", data=fields)
        assert resp.status_code == 303, resp.text
        got = query(resp.headers["location"])
        assert got["state"] == "s-1" and got["iss"] == ISSUER
        return got["code"], verifier

    async def exchange(self, code: str, verifier: str) -> httpx.Response:
        return await self.hub.post(
            "/oidc/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": CALLBACK,
                "code_verifier": verifier,
            },
            auth=("hr", SECRET),
        )


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    monkeypatch.setattr(settings, "tuvl_oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "tuvl_oauth_base_url", MODULE)
    monkeypatch.setattr(settings, "tuvl_oauth_ui_redirect_url", "")
    oidc_keys.reset()
    connector._cache.clear()
    token_blacklist.reset_cache()
    iam_service.reset_login_throttle()
    CLIENT_REGISTRY.clear()
    FEDERATION_REGISTRY.clear()
    FEDERATION_FAILED.clear()
    register_client_from_dict(client_doc())

    hub_db, module_db = await _engine(), await _engine()
    hub_app = FastAPI()
    for r in (
        oidc_router,
        auth_router.router,
        auth_router.iam_router,
        oidc_admin_router,
        directories_router,
    ):
        hub_app.include_router(r)
    hub_app.dependency_overrides[auth_router._get_iam_session] = _session_dep(hub_db)
    module_app = FastAPI()
    for r in (auth_router.router, federation_router):
        module_app.include_router(r)
    module_app.dependency_overrides[auth_router._get_iam_session] = _session_dep(module_db)

    # revocations and session ends of the module's own tokens live in its database
    import tuvl.core.datasources.postgres as pg

    async def module_rw():
        session = AsyncSession(module_db, expire_on_commit=False)
        try:
            yield session
        finally:
            await session.close()

    monkeypatch.setattr(pg, "get_primary_rw_session", module_rw)

    # the module reaches the provider over HTTP
    server_side = httpx.AsyncClient(transport=httpx.ASGITransport(app=hub_app), base_url=ISSUER)
    monkeypatch.setattr(connector, "get_http_client", lambda timeout=30.0: server_side)
    import tuvl.core.auth.federation as federation

    monkeypatch.setattr(federation, "get_http_client", lambda timeout=30.0: server_side)

    hub = httpx.AsyncClient(transport=httpx.ASGITransport(app=hub_app), base_url=ISSUER)
    module = httpx.AsyncClient(transport=httpx.ASGITransport(app=module_app), base_url=MODULE)
    try:
        yield World(hub_db, module_db, hub, module)
    finally:
        for c in (hub, module, server_side):
            await c.aclose()
        await hub_db.dispose()
        await module_db.dispose()
        CLIENT_REGISTRY.clear()
        FEDERATION_REGISTRY.clear()
        FEDERATION_FAILED.clear()
        oidc_keys.reset()
        connector._cache.clear()
