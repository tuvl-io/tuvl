"""A module (HR) signed in through the central IAM: provider: tuvl federation, role publishing and sync,
refresh that asks the provider again, logout, and local sign-in turned off."""

from __future__ import annotations

from typing import Any

import jwt
import pytest
from sqlmodel import select

from tuvl.core.auth import iam_service
from tuvl.core.auth.federation_loader import (
    FEDERATION_FAILED,
    FEDERATION_REGISTRY,
    _register_federation_from_dict,
    provider_problems,
)
from tuvl.core.auth.models import IAMLoginAttempt, IAMRole, IAMUser
from tuvl.core.config import settings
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


async def test_an_address_the_hub_verified_does_not_join_an_unverified_account(
    world: World,
) -> None:
    FEDERATION_REGISTRY["central"] = federation(publish_roles=False)
    async with await world.module_session() as db:
        db.add(IAMUser(email="root@hr.test", federated_provider="other", federated_sub="other-1"))
        await db.commit()
    hub_user = await _hub_user_from_upstream(world, verified=True)

    callback = await _module_callback_with_hub_session(world, hub_user)
    assert callback.status_code == 403 and "never verified" in callback.json()["detail"]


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


def claims_of(token: str) -> dict[str, Any]:
    return jwt.decode(token, options={"verify_signature": False})


async def test_a_session_from_the_hub_lasts_as_long_as_its_answer(hr: World) -> None:
    await hr.hub_user()
    token = (await sign_in_to_module(hr))["access_token"]
    first = claims_of(token)
    assert first["idp"] == "central"
    assert (
        first["exp"] - int(first["iat"]) <= 600
    )  # the hub's token lifetime, not this module's 24 hours

    renewed = await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    second = claims_of(renewed.json()["access_token"])
    assert second["idp"] == "central" and second["exp"] - int(second["iat"]) <= 600


async def test_admins_mode_does_not_confirm_a_password(hr: World) -> None:
    FEDERATION_REGISTRY["central"] = federation(local_login="admins")
    async with await hr.module_session() as db:
        await iam_service.create_user(db, email="ops@hr.test", password="pw-123456!")
    wrong = await hr.module.post(
        "/auth/token", data={"username": "ops@hr.test", "password": "not-the-password"}
    )
    right = await hr.module.post(
        "/auth/token", data={"username": "ops@hr.test", "password": "pw-123456!"}
    )
    assert wrong.status_code == right.status_code == 401
    assert wrong.json() == right.json() == {"detail": "Incorrect email or password."}
    async with await hr.module_session() as db:
        attempt = await db.get(IAMLoginAttempt, iam_service._login_key("ops@hr.test"))
    assert attempt is not None and attempt.failures == 2  # both count


async def test_a_break_glass_session_is_refreshed_without_the_hub(hr: World) -> None:
    FEDERATION_REGISTRY["central"] = federation(local_login="admins")
    hub_user = await hr.hub_user()
    await sign_in_to_module(hr)  # the administrator has signed in through the hub before
    async with await hr.module_session() as db:
        local = (await db.exec(select(IAMUser))).one()
        await iam_service.update_user(db, local.id, password="pw-123456!")
        role, _ = await iam_service.create_role(db, name="admins", scopes=["iam:admin"])
        await iam_service.assign_role(db, local.id, role.id)
    async with await hr.hub_session() as db:
        await iam_service.update_user(db, hub_user.id, is_active=False)  # the hub says no

    login = await hr.module.post(
        "/auth/token", data={"username": "ada@corp.test", "password": "pw-123456!"}
    )
    assert login.status_code == 200 and "idp" not in claims_of(login.json()["access_token"])
    renewed = await hr.module.post(
        "/auth/refresh", headers={"Authorization": f"Bearer {login.json()['access_token']}"}
    )
    assert renewed.status_code == 200, renewed.text


async def test_a_failed_check_after_rotation_keeps_the_new_provider_token(
    hr: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hr.hub_user()
    token = (await sign_in_to_module(hr))["access_token"]
    real = connector.verify_id_token
    calls = 0

    async def keys_unreachable_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise connector.ProviderError("the keys could not be fetched")
        return await real(*args, **kwargs)

    monkeypatch.setattr(connector, "verify_id_token", keys_unreachable_once)
    headers = {"Authorization": f"Bearer {token}"}
    assert (await hr.module.post("/auth/refresh", headers=headers)).status_code == 503
    assert (await hr.module.post("/auth/refresh", headers=headers)).status_code == 200


async def test_a_central_iam_file_that_does_not_load_keeps_the_application_closed(
    hr: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await hr.hub_user()
    token = (await sign_in_to_module(hr))["access_token"]
    async with await hr.module_session() as db:
        await iam_service.create_user(db, email="ops@hr.test", password="pw-123456!")

    FEDERATION_REGISTRY.clear()
    _register_federation_from_dict(
        federation(client_secret="${CENTRAL_SECRET_THAT_IS_NOT_SET}"), "federation/central.yaml"
    )
    assert "central" not in FEDERATION_REGISTRY and "central" in FEDERATION_FAILED
    assert connector.local_login_mode() == "off"

    password = await hr.module.post(
        "/auth/token", data={"username": "ops@hr.test", "password": "pw-123456!"}
    )
    assert password.status_code == 403 and "could not be loaded" in password.json()["detail"]
    renewed = await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert renewed.status_code == 503

    monkeypatch.setattr(settings, "tuvl_dev_mode", False)
    with pytest.raises(RuntimeError, match="central.*CENTRAL_SECRET_THAT_IS_NOT_SET"):
        connector.check_providers_loaded()
    monkeypatch.setattr(settings, "tuvl_dev_mode", True)
    connector.check_providers_loaded()


async def test_a_session_whose_provider_was_removed_signs_in_again(hr: World) -> None:
    await hr.hub_user()
    token = (await sign_in_to_module(hr))["access_token"]
    FEDERATION_REGISTRY.clear()
    renewed = await hr.module.post("/auth/refresh", headers={"Authorization": f"Bearer {token}"})
    assert renewed.status_code == 401


def test_another_provider_that_does_not_load_changes_nothing() -> None:
    FEDERATION_REGISTRY.clear()
    FEDERATION_FAILED.clear()
    doc = federation(provider="custom", client_secret="${NOT_SET_EITHER}")
    _register_federation_from_dict(doc, "federation/other.yaml")
    assert not FEDERATION_FAILED and connector.local_login_mode() == "all"


async def test_roles_are_published_again_until_the_hub_takes_them(
    hr: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = connector.publish_roles
    attempts: list[str] = []
    waits: list[float] = []

    async def hub_down_twice(db: Any, provider: str) -> dict[str, Any]:
        attempts.append(provider)
        if len(attempts) < 3:
            raise connector.ProviderError("the provider is unreachable: ConnectError")
        return await real(db, provider)

    async def no_wait(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(connector, "publish_roles", hub_down_twice)
    monkeypatch.setattr(connector.asyncio, "sleep", no_wait)
    await connector.publish_at_boot()
    assert attempts == ["central"] * 3 and waits == [5.0, 10.0]


async def test_a_role_name_no_token_can_carry_is_left_out_of_the_catalogue(hr: World) -> None:
    async with await hr.module_session() as db:
        db.add(IAMRole(name="orders:*"))  # stored before names were checked
        await db.commit()
        names = [r["name"] for r in await connector.role_catalogue(db)]
        assert "orders:*" not in names and "manager" in names
        await connector.publish_roles(db, "central")


async def test_a_name_changed_at_the_hub_is_taken_over_at_the_next_sign_in(hr: World) -> None:
    hub_user = await hr.hub_user()
    await sign_in_to_module(hr)
    async with await hr.hub_session() as db:
        await iam_service.update_user(db, hub_user.id, last_name="King")
    await hr.hub.get("/oidc/logout")
    await sign_in_to_module(hr)
    async with await hr.module_session() as db:
        local = (await db.exec(select(IAMUser))).one()
    assert (local.first_name, local.last_name) == ("Ada", "King")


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
        ({"issuer": "http://localhost:@iam.elsewhere.example"}, "spec.issuer"),
        ({"issuer": "https://user:pw@iam.corp.example"}, "spec.issuer"),
        ({"local_login": "some"}, "local_login"),
        ({"local_login": 0}, "local_login"),
        ({"local_login": True}, "local_login"),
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


# ── what the application's sign-in page may offer ─────────────────────────────


async def test_the_sign_in_page_learns_its_options_from_the_application(world: World) -> None:
    alone = await world.module.get("/auth/sign-in-options")
    assert alone.status_code == 200 and alone.json() == {"password": "all", "providers": []}

    FEDERATION_REGISTRY["central"] = federation()
    FEDERATION_REGISTRY["google"] = {
        "metadata": {"name": "google", "description": "Google"},
        "spec": {"provider": "google", "client_id": "cid", "client_secret": "never-shown"},
    }
    told = await world.module.get("/auth/sign-in-options")
    assert told.json() == {
        "password": "off",
        "providers": [
            {
                "name": "central",
                "provider": "tuvl",
                "description": FEDERATION_REGISTRY["central"]
                .get("metadata", {})
                .get("description"),
                "issuer": ISSUER,
            },
            {"name": "google", "provider": "google", "description": "Google", "issuer": None},
        ],
    }
    assert SECRET not in told.text and "never-shown" not in told.text and "cid" not in told.text

    FEDERATION_REGISTRY["central"]["spec"]["local_login"] = "admins"
    assert (await world.module.get("/auth/sign-in-options")).json()["password"] == "admins"
