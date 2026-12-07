"""A module (HR) signed in through the central IAM: provider: tuvl federation, role publishing and sync,
refresh that asks the provider again, logout, and local sign-in turned off."""

from __future__ import annotations

from typing import Any

import jwt
import pytest
from sqlmodel import select

from tuvl.core.auth import iam_service
from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY, provider_problems
from tuvl.core.auth.models import IAMUser
from tuvl.core.oidc import connector, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY
from tuvl.core.oidc.models import OIDCLink

from .conftest import ISSUER, SECRET, World, form_fields, query


def federation(**spec: Any) -> dict[str, Any]:
    return {
        "kind": "FederationProvider",
        "version": "v1",
        "metadata": {"name": "central"},
        "spec": {
            "provider": "tuvl",
            "issuer": ISSUER,
            "client_id": "hr",
            "client_secret": SECRET,
            "publish_roles": True,
            **spec,
        },
    }


@pytest.fixture
async def hr(world: World) -> World:
    FEDERATION_REGISTRY["central"] = federation()
    async with await world.module_session() as db:
        await iam_service.create_role(db, name="manager", scopes=["leave:approve"])
        await iam_service.create_role(db, name="employee", scopes=["leave:request"])
        await iam_service.create_role(db, name="service-bot", scopes=["sync:run"])
        await connector.publish_roles(db, "central")
    return world


async def sign_in_to_module(world: World, password: str = "pw-123456!") -> dict[str, Any]:
    """The browser's whole trip: module → provider sign-in → module callback; returns the module token."""
    start = await world.module.get("/auth/oauth/central/start")
    assert start.status_code == 302, start.text
    to_provider = start.headers["location"]
    assert to_provider.startswith(f"{ISSUER}/oidc/authorize?")
    params = query(to_provider)
    assert params["nonce"] and params["code_challenge_method"] == "S256"
    page = await world.hub.get("/oidc/authorize", params=params)
    if page.status_code == 200:
        fields = form_fields(page.text)
        page = await world.hub.post(
            "/oidc/login", data={**fields, "email": "ada@corp.test", "password": password}
        )
    assert page.status_code == 303, page.text
    back = query(page.headers["location"])
    callback = await world.module.get(
        "/auth/oauth/central/callback", params={"code": back["code"], "state": back["state"]}
    )
    assert callback.status_code == 200, callback.text
    return callback.json()


def groups(token: str) -> list[str]:
    return jwt.decode(token, options={"verify_signature": False})["groups"]


async def test_roles_are_published_with_their_scopes(hr: World) -> None:
    async with await hr.hub_session() as db:
        published = await service.catalogue(db, "hr")
    assert [(r.name, r.scopes) for r in published] == [
        ("employee", ["leave:request"]),
        ("manager", ["leave:approve"]),
        ("service-bot", ["sync:run"]),
    ]


async def test_sign_in_through_the_provider_creates_the_user_with_its_roles(hr: World) -> None:
    hub_user = await hr.hub_user()
    async with await hr.hub_session() as db:
        await service.assign_app_role(db, hub_user.id, "hr", "manager")

    token = (await sign_in_to_module(hr))["access_token"]
    assert groups(token) == ["manager"]
    async with await hr.module_session() as db:
        local = (await db.exec(select(IAMUser))).one()
        link = await db.get(OIDCLink, (local.id, "central"))
    assert local.email == "ada@corp.test" and local.federated_provider == "central"
    assert local.first_name == "Ada" and local.hashed_password is None
    assert link is not None and link.subject == str(hub_user.id)
    assert link.refresh_token and "." not in link.refresh_token  # sealed, not the token itself

    me = await hr.module.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["federated_provider"] == "central"


async def test_roles_follow_the_provider_and_local_ones_stay(hr: World) -> None:
    hub_user = await hr.hub_user()
    async with await hr.hub_session() as db:
        await service.assign_app_role(db, hub_user.id, "hr", "manager")
    token = (await sign_in_to_module(hr))["access_token"]

    async with await hr.module_session() as db:
        local = (await db.exec(select(IAMUser))).one()
        # a role this module did not publish is the module's own business
        role, _ = await iam_service.create_role(db, name="local-only")
        await iam_service.assign_role(db, local.id, role.id)
    async with await hr.hub_session() as db:
        await service.revoke_app_role(db, hub_user.id, "hr", "manager")
        await service.assign_app_role(db, hub_user.id, "hr", "employee")

    # the next refresh asks the provider: manager goes, employee comes, local-only stays
    token = (
        await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    ).json()["access_token"]
    token = (
        await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    ).json()["access_token"]
    assert sorted(groups(token)) == ["employee", "local-only"]


async def test_sign_out_at_the_provider_ends_the_module_session_at_refresh(hr: World) -> None:
    await hr.hub_user()
    token = (await sign_in_to_module(hr))["access_token"]
    out = await hr.module.get(
        "/auth/oauth/central/logout", params={"post_logout_redirect_uri": "https://hr.test/"}
    )
    assert out.status_code == 302
    assert out.headers["location"].startswith(f"{ISSUER}/oidc/logout?client_id=hr")
    done = await hr.hub.get(out.headers["location"].removeprefix(ISSUER))
    assert done.status_code == 303 and done.headers["location"] == "https://hr.test/"

    refused = await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert refused.status_code == 401 and "provider" in refused.json()["detail"]
    # and the token in hand is refused from now on
    me = await hr.module.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 401


async def test_single_sign_on_across_modules(hr: World) -> None:
    await hr.hub_user()
    await sign_in_to_module(hr)
    # a second sign-in (another module or tab) passes the provider without the password form
    start = await hr.module.get("/auth/oauth/central/start")
    page = await hr.hub.get("/oidc/authorize", params=query(start.headers["location"]))
    assert page.status_code == 303 and query(page.headers["location"])["code"]


async def test_a_forged_id_token_is_refused(hr: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await hr.hub_user()
    real = connector.verify_id_token

    async def other_audience(provider, urls, id_token, *, nonce):
        claims = jwt.decode(id_token, options={"verify_signature": False})
        forged = jwt.encode({**claims, "aud": "sales"}, "x" * 32, algorithm="HS256")
        return await real(provider, urls, forged, nonce=nonce)

    monkeypatch.setattr(connector, "verify_id_token", other_audience)
    start = await hr.module.get("/auth/oauth/central/start")
    page = await hr.hub.get("/oidc/authorize", params=query(start.headers["location"]))
    fields = form_fields(page.text)
    page = await hr.hub.post(
        "/oidc/login", data={**fields, "email": "ada@corp.test", "password": "pw-123456!"}
    )
    back = query(page.headers["location"])
    callback = await hr.module.get(
        "/auth/oauth/central/callback", params={"code": back["code"], "state": back["state"]}
    )
    assert callback.status_code == 502


async def test_wrong_nonce_is_refused(hr: World) -> None:
    hub_user = await hr.hub_user()
    async with await hr.hub_session() as db:
        user = await iam_service.get_user_by_id(db, hub_user.id)
        _, session = await service.start_session(db, user)
        grant = service.Grant(
            client=CLIENT_REGISTRY["hr"],
            user=user,
            session_id=session.id,
            scope="openid",
            auth_time=session.auth_time,
            nonce="other",
        )
        id_token = (await service.issue_tokens(db, grant))["id_token"]
    urls = await connector.discover("central")
    with pytest.raises(connector.ProviderError, match="nonce"):
        await connector.verify_id_token("central", urls, id_token, nonce="mine")


async def _hub_user_from_upstream(world: World, *, verified: bool) -> IAMUser:
    """A hub account made by the hub's own federation, as a provider that does or does not verify addresses."""
    from tuvl.core.auth import federation as hub_federation

    FEDERATION_REGISTRY["upstream"] = {
        "kind": "FederationProvider",
        "metadata": {"name": "upstream"},
        "spec": {"provider": "custom", "client_id": "x", "client_secret": "y"},
    }
    try:
        async with await world.hub_session() as db:
            return await hub_federation._federated_user(
                "upstream",
                {},
                None,
                db,
                profile={"sub": "up-1", "email": "root@hr.test", "email_verified": verified},
            )
    finally:
        del FEDERATION_REGISTRY["upstream"]


async def _module_callback_with_hub_session(world: World, hub_user: IAMUser) -> Any:
    async with await world.hub_session() as db:
        cookie, _ = await service.start_session(db, hub_user)
    world.hub.cookies.set("tuvl_sso", cookie)
    start = await world.module.get("/auth/oauth/central/start")
    page = await world.hub.get("/oidc/authorize", params=query(start.headers["location"]))
    assert page.status_code == 303, page.text
    back = query(page.headers["location"])
    return await world.module.get(
        "/auth/oauth/central/callback", params={"code": back["code"], "state": back["state"]}
    )


async def _module_administrator(world: World) -> IAMUser:
    async with await world.module_session() as db:
        admin, _ = await iam_service.create_user(db, email="root@hr.test", password="pw-123456!")
        role, _ = await iam_service.create_role(db, name="admins", scopes=["iam:admin"])
        await iam_service.assign_role(db, admin.id, role.id)
        return admin


async def test_an_address_the_hub_never_verified_does_not_link_an_account(world: World) -> None:
    FEDERATION_REGISTRY["central"] = federation(publish_roles=False)
    await _module_administrator(world)
    hub_user = await _hub_user_from_upstream(world, verified=False)
    assert hub_user.email_verified is False

    callback = await _module_callback_with_hub_session(world, hub_user)
    assert callback.status_code == 403 and "did not verify" in callback.json()["detail"]


async def test_an_address_the_hub_verified_links_the_account(world: World) -> None:
    FEDERATION_REGISTRY["central"] = federation(publish_roles=False)
    admin = await _module_administrator(world)
    hub_user = await _hub_user_from_upstream(world, verified=True)
    assert hub_user.email_verified is True

    callback = await _module_callback_with_hub_session(world, hub_user)
    assert callback.status_code == 200, callback.text
    claims = jwt.decode(callback.json()["access_token"], options={"verify_signature": False})
    assert claims["sub"] == str(admin.id)


async def test_local_sign_in_is_off_by_default(hr: World) -> None:
    async with await hr.module_session() as db:
        await iam_service.create_user(db, email="ops@hr.test", password="pw-123456!")
    resp = await hr.module.post(
        "/auth/token", data={"username": "ops@hr.test", "password": "pw-123456!"}
    )
    assert resp.status_code == 403


async def test_local_sign_in_for_admins_only(hr: World) -> None:
    FEDERATION_REGISTRY["central"] = federation(local_login="admins")
    async with await hr.module_session() as db:
        await iam_service.create_user(db, email="ops@hr.test", password="pw-123456!")
        admin, _ = await iam_service.create_user(db, email="root@hr.test", password="pw-123456!")
        role, _ = await iam_service.create_role(db, name="admins", scopes=["iam:admin"])
        await iam_service.assign_role(db, admin.id, role.id)
    user = await hr.module.post(
        "/auth/token", data={"username": "ops@hr.test", "password": "pw-123456!"}
    )
    assert user.status_code == 401
    root = await hr.module.post(
        "/auth/token", data={"username": "root@hr.test", "password": "pw-123456!"}
    )
    assert root.status_code == 200


def test_yaml_off_is_read_as_off() -> None:
    FEDERATION_REGISTRY.clear()
    FEDERATION_REGISTRY["central"] = federation(local_login=False)
    try:
        assert connector.local_login_mode() == "off"
    finally:
        FEDERATION_REGISTRY.clear()
    assert connector.local_login_mode() == "all"


@pytest.mark.parametrize(
    ("spec", "fragment"),
    [
        ({"issuer": None}, "spec.issuer"),
        ({"issuer": "http://iam.corp"}, "spec.issuer"),
        ({"local_login": "some"}, "local_login"),
        ({"sync_roles": "yes"}, "sync_roles"),
    ],
)
def test_tuvl_federation_files_are_checked(spec: dict, fragment: str) -> None:
    doc = federation(**spec)
    doc["spec"] = {k: v for k, v in doc["spec"].items() if v is not None}
    assert any(fragment in p for p in provider_problems(doc)), provider_problems(doc)


def test_tuvl_only_fields_on_another_provider() -> None:
    doc = {
        "kind": "FederationProvider",
        "metadata": {"name": "g"},
        "spec": {"provider": "google", "client_id": "x", "client_secret": "y", "sync_roles": True},
    }
    assert any("provider: tuvl" in p for p in provider_problems(doc))
