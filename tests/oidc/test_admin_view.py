"""What an administrator of the provider sees and can do: how a user signs in, who made them, their
sessions, the people of each client, an invitation the provider delivers, the help line of the sign-in
page."""

from __future__ import annotations

import datetime
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMPasswordToken, IAMUser
from tuvl.core.config import settings
from tuvl.core.oidc import directory, pages, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.models import OIDCInvitation, OIDCSession, OIDCToken

from .conftest import CALLBACK, SECRET, Delivery, World, admin, client_doc, form_fields, pkce

HR = ("hr", SECRET)


@pytest.fixture
async def hub(world: World, delivery: Delivery) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(
        client_doc(
            require_role=True,
            directory={"create_users": True, "roles": ["employee"], "max_invitations_per_hour": 9},
        )
    )
    register_client_from_dict(client_doc("pay", client_secret="pay-secret-0123456789abcdef"))
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}, {"name": "manager"}])
        await service.publish_catalogue(db, "pay", [{"name": "clerk"}])
    return world


async def users(world: World, **params: Any) -> Any:
    return await world.hub.get("/auth/admin/users", params=params, headers=admin())


def emails(answer: Any) -> list[str]:
    return [u["email"] for u in answer.json()]


async def _people(hub: World) -> dict[str, IAMUser]:
    """ada (password, manager through a provider role), bo (invited by hr), cy (off), di (google)."""
    ada = await hub.hub_user()
    made = await hub.hub.post(
        "/oidc/users",
        json={"email": "bo@customer.test", "first_name": "Bo", "roles": ["employee"]},
        auth=HR,
    )
    assert made.status_code == 201
    cy = await hub.hub_user(email="cy@corp.test")
    async with await hub.hub_session() as db:
        di = IAMUser(
            email="di@corp.test",
            first_name="Di",
            last_name="Ada-Lovelace",
            federated_provider="google",
            federated_sub="g-1",
            email_verified=True,
        )
        db.add(di)
        await db.commit()
        role, _ = await iam_service.create_role(db, name="staff")
        await iam_service.assign_role(db, ada.id, role.id)
        await service.grant_to_role(db, role.id, "hr", "manager")
        await service.assign_app_role(db, cy.id, "hr", "employee")
        await service.assign_app_role(db, cy.id, "pay", "clerk")
        await iam_service.update_user(db, cy.id, is_active=False)
        bo = await iam_service.get_user_by_login(db, "bo@customer.test")
        assert bo is not None
    return {"ada": ada, "bo": bo, "cy": cy, "di": di}


# ── a user ────────────────────────────────────────────────────────────────────


async def test_a_user_says_how_they_sign_in_and_who_made_them(hub: World) -> None:
    people = await _people(hub)
    by_email = {u["email"]: u for u in (await users(hub)).json()}
    assert by_email["ada@corp.test"]["sign_in"] == ["password"]
    assert by_email["bo@customer.test"]["sign_in"] == []
    assert by_email["di@corp.test"]["sign_in"] == ["google"]
    assert by_email["bo@customer.test"]["created_by_client"] == "hr"
    assert by_email["ada@corp.test"]["created_by_client"] is None
    for user in by_email.values():
        assert user["created_at"] and user["last_sign_in_at"] is None
        assert user["password_link_expires_at"] is None
        assert not {"hashed_password", "token", "token_hash"} & set(user)

    async with await hub.hub_session() as db:
        await iam_service.update_user(db, people["di"].id, password="pw-123456!")
    one = await hub.hub.get(f"/auth/admin/users/{people['di'].id}", headers=admin())
    assert one.json()["sign_in"] == ["password", "google"]


async def test_an_open_set_password_link_is_shown_until_it_is_used(
    hub: World, delivery: Delivery
) -> None:
    people = await _people(hub)
    async with await hub.hub_session() as db:
        link = await directory.take_link(db, delivery.invitations[0])
    assert link is not None
    listed = {u["email"]: u for u in (await users(hub)).json()}
    assert listed["bo@customer.test"]["password_link_expires_at"] == (
        link.expires_at.replace(tzinfo=None).isoformat()
    )
    assert listed["ada@corp.test"]["password_link_expires_at"] is None
    url = f"/auth/admin/users/{people['bo'].id}"
    assert (await hub.hub.get(url, headers=admin())).json()["password_link_expires_at"]

    done = await hub.hub.post(
        "/auth/password/set", json={"token": link.token, "password": "a-new-password-1"}
    )
    assert done.status_code == 204
    after = (await hub.hub.get(url, headers=admin())).json()
    assert after["password_link_expires_at"] is None and after["sign_in"] == ["password"]

    # an expired one is not open either
    token = (await hub.hub.post(f"{url}/invite", headers=admin())).json()
    assert (
        token["token"]
        and (await hub.hub.get(url, headers=admin())).json()["password_link_expires_at"]
    )
    async with await hub.hub_session() as db:
        for row in (await db.exec(select(IAMPasswordToken))).all():
            row.expires_at = service.now() - datetime.timedelta(seconds=1)
            db.add(row)
        await db.commit()
    assert (await hub.hub.get(url, headers=admin())).json()["password_link_expires_at"] is None


async def test_a_sign_in_is_recorded_and_a_refresh_is_not(hub: World) -> None:
    ada = await hub.hub_user()
    async with await hub.hub_session() as db:
        await service.assign_app_role(db, ada.id, "hr", "employee")
    url = f"/auth/admin/users/{ada.id}"
    assert (await hub.hub.get(url, headers=admin())).json()["last_sign_in_at"] is None

    wrong = await hub.hub.post(
        "/auth/token", data={"username": "ada@corp.test", "password": "not-the-password"}
    )
    assert wrong.status_code == 401
    assert (await hub.hub.get(url, headers=admin())).json()["last_sign_in_at"] is None

    code, verifier = await hub.sign_in()
    tokens = (await hub.exchange(code, verifier)).json()
    first = (await hub.hub.get(url, headers=admin())).json()["last_sign_in_at"]
    assert first is not None
    async with await hub.hub_session() as db:
        row = await iam_service.get_user_by_id(db, ada.id)
        assert row is not None
        row.last_sign_in_at = datetime.datetime(2026, 1, 1)
        db.add(row)
        await db.commit()

    refreshed = await hub.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=HR,
    )
    assert refreshed.status_code == 200
    # a new authorization with the same single sign-on session asks for no password: not a sign-in
    code, verifier = await hub.sign_in()
    assert (await hub.exchange(code, verifier)).status_code == 200
    seen = (await hub.hub.get(url, headers=admin())).json()["last_sign_in_at"]
    assert seen == "2026-01-01T00:00:00"

    direct = await hub.hub.post(
        "/auth/token", data={"username": "ada@corp.test", "password": "pw-123456!"}
    )
    assert direct.status_code == 200
    assert (await hub.hub.get(url, headers=admin())).json()["last_sign_in_at"] != seen


# ── the list ──────────────────────────────────────────────────────────────────


async def test_the_list_is_searched_by_address_and_name(hub: World) -> None:
    await _people(hub)
    assert emails(await users(hub, q="CUSTOMER")) == ["bo@customer.test"]
    assert emails(await users(hub, q="lovelace")) == [
        "ada@corp.test",
        "cy@corp.test",
        "di@corp.test",
    ]
    assert emails(await users(hub, q="Bo")) == ["bo@customer.test"]
    assert emails(await users(hub, q="%")) == []  # a wildcard is a character here
    assert emails(await users(hub, q="nobody")) == []
    assert (await users(hub, q="x" * 201)).status_code == 422


async def test_the_list_is_narrowed_by_state(hub: World) -> None:
    await _people(hub)
    assert emails(await users(hub, state="invited")) == ["bo@customer.test"]
    assert emails(await users(hub, state="active")) == ["ada@corp.test", "di@corp.test"]
    assert emails(await users(hub, state="off")) == ["cy@corp.test"]
    refused = await users(hub, state="asleep")
    assert refused.status_code == 422 and "invited, active, off" in refused.json()["detail"]


async def test_the_list_is_narrowed_by_client(hub: World) -> None:
    await _people(hub)
    # directly, through a provider role, and whatever their state
    assert emails(await users(hub, client="hr")) == [
        "ada@corp.test",
        "bo@customer.test",
        "cy@corp.test",
    ]
    assert emails(await users(hub, client="pay")) == ["cy@corp.test"]
    assert emails(await users(hub, client="unknown")) == []
    assert emails(await users(hub, client="hr", state="active")) == ["ada@corp.test"]
    assert emails(await users(hub, client="hr", q="customer")) == ["bo@customer.test"]

    async with await hub.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "manager"}])  # employee is retired
    assert emails(await users(hub, client="hr")) == ["ada@corp.test"]
    async with await hub.hub_session() as db:
        staff = await iam_service.get_role_by_name(db, "staff")
        assert staff is not None
        await iam_service.set_role_active(db, staff.id, False)
    assert emails(await users(hub, client="hr")) == []


async def test_a_page_says_how_many_match_in_all(hub: World) -> None:
    await _people(hub)
    page = await users(hub, limit=2)
    assert emails(page) == ["ada@corp.test", "bo@customer.test"]
    assert page.headers["x-total-count"] == "4"
    page = await users(hub, limit=2, offset=2, client="hr")
    assert emails(page) == ["cy@corp.test"] and page.headers["x-total-count"] == "3"
    assert "x-total-count" not in (await users(hub)).headers


# ── clients ───────────────────────────────────────────────────────────────────


async def test_a_client_says_how_many_people_it_has_and_what_it_may_do(hub: World) -> None:
    await _people(hub)
    listed = await hub.hub.get("/auth/admin/oidc/clients", headers=admin())
    assert listed.status_code == 200
    hr, pay = listed.json()
    assert (hr["client_id"], hr["people"], hr["roles"], hr["require_role"]) == ("hr", 3, 2, True)
    assert hr["directory"] == {
        "create_users": True,
        "roles": ["employee"],
        "denied_email_domains": [],
        "max_invitations_per_hour": 9,
    }
    assert (pay["client_id"], pay["people"], pay["require_role"]) == ("pay", 1, False)
    assert pay["directory"] is None
    assert SECRET not in listed.text


# ── sessions ──────────────────────────────────────────────────────────────────


async def test_an_administrator_sees_a_users_sessions(hub: World) -> None:
    ada = await hub.hub_user()
    async with await hub.hub_session() as db:
        await service.assign_app_role(db, ada.id, "hr", "employee")
    url = f"/auth/admin/oidc/users/{ada.id}/sessions"
    assert (await hub.hub.get(url, headers=admin())).json() == []

    code, verifier = await hub.sign_in()
    cookie = hub.hub.cookies.get("tuvl_sso")
    (session,) = (await hub.hub.get(url, headers=admin())).json()
    assert session["clients"] == [] and set(session) == {
        "started_at",
        "last_seen_at",
        "expires_at",
        "clients",
    }
    tokens = (await hub.exchange(code, verifier)).json()
    answer = await hub.hub.get(url, headers=admin())
    (session,) = answer.json()
    assert session["clients"] == ["hr"] and session["started_at"] <= session["last_seen_at"]
    async with await hub.hub_session() as db:
        stored = (await db.exec(select(OIDCSession))).one()
        hashes = list((await db.exec(select(OIDCToken.token_hash))).all())
    for secret in (cookie, stored.id, tokens["access_token"], tokens["refresh_token"], *hashes):
        assert secret and secret not in answer.text

    missing = "/auth/admin/oidc/users/00000000-0000-0000-0000-000000000000/sessions"
    assert (await hub.hub.get(missing, headers=admin())).status_code == 404
    assert (await hub.hub.delete(missing, headers=admin())).status_code == 404
    assert (await hub.hub.get(url)).status_code == 401


async def test_a_session_that_ended_or_went_idle_is_not_listed(hub: World) -> None:
    ada = await hub.hub_user()
    url = f"/auth/admin/oidc/users/{ada.id}/sessions"
    async with await hub.hub_session() as db:
        await service.start_session(db, ada)
        _, idle = await service.start_session(db, ada)
        _, over = await service.start_session(db, ada)
        cookie, ended = await service.start_session(db, ada)
        idle.last_seen_at = service.now() - datetime.timedelta(
            minutes=settings.tuvl_oidc_session_idle_minutes + 1
        )
        over.expires_at = service.now() - datetime.timedelta(seconds=1)
        db.add(idle)
        db.add(over)
        await db.commit()
        await service.end_session(db, ended.id)
    assert len((await hub.hub.get(url, headers=admin())).json()) == 1


async def test_ending_a_users_sessions_signs_them_out_and_leaves_the_account_on(
    hub: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tuvl.core.datasources.postgres as pg

    async def hub_rw() -> AsyncIterator[AsyncSession]:
        session = await hub.hub_session()
        try:
            yield session
        finally:
            await session.close()

    # the provider's own tokens are checked against its primary database
    monkeypatch.setattr(pg, "get_primary_rw_session", hub_rw)
    ada = await hub.hub_user()
    async with await hub.hub_session() as db:
        await service.assign_app_role(db, ada.id, "hr", "employee")
    code, verifier = await hub.sign_in()
    tokens = (await hub.exchange(code, verifier)).json()
    own = await hub.hub.post(
        "/auth/token", data={"username": "ada@corp.test", "password": "pw-123456!"}
    )
    own_token = {"Authorization": f"Bearer {own.json()['access_token']}"}
    assert (await hub.hub.get("/auth/me", headers=own_token)).status_code == 200

    url = f"/auth/admin/oidc/users/{ada.id}/sessions"
    assert (await hub.hub.delete(url)).status_code == 401
    ended = await hub.hub.delete(url, headers=admin())
    assert ended.status_code == 204
    assert (await hub.hub.get(url, headers=admin())).json() == []

    refresh = await hub.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=HR,
    )
    assert refresh.status_code == 400 and refresh.json()["error"] == "invalid_grant"
    info = await hub.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401
    assert (await hub.hub.get("/auth/me", headers=own_token)).status_code == 401
    # the browser's single sign-on is over: the next authorization asks for the password
    _, challenge = pkce()
    asked = await hub.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "s-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert asked.status_code == 200 and 'name="password"' in asked.text

    seen = (await hub.hub.get(f"/auth/admin/users/{ada.id}", headers=admin())).json()
    assert seen["is_active"] is True
    code, verifier = await hub.sign_in()
    assert (await hub.exchange(code, verifier)).status_code == 200


# ── an invitation the provider delivers for an administrator ──────────────────


async def test_an_administrator_has_the_link_delivered_in_place_of_getting_it(
    hub: World, delivery: Delivery
) -> None:
    ada = await hub.hub_user()
    url = f"/auth/admin/users/{ada.id}/invite"
    answer = await hub.hub.post(url, json={"deliver": True, "ttl_hours": 2}, headers=admin())
    assert answer.status_code == 200 and answer.json()["token"] is None
    assert answer.json()["expires_at"]
    async with await hub.hub_session() as db:
        (invitation,) = (await db.exec(select(OIDCInvitation))).all()
        assert (await db.exec(select(IAMPasswordToken))).all() == []
    assert invitation.client_id is None and invitation.user_id == ada.id
    assert delivery.invitations == [invitation.id]

    # a person who has a password gets a link too: this one is a reset
    async with await hub.hub_session() as db:
        link = await directory.take_link(db, invitation.id)
    assert link is not None and (link.client_id, link.client_name) == (None, None)
    done = await hub.hub.post(
        "/auth/password/set", json={"token": link.token, "password": "another-password-2"}
    )
    assert done.status_code == 204

    # without deliver the route answers the token, as before
    plain = await hub.hub.post(url, headers=admin())
    assert plain.status_code == 200 and plain.json()["token"] and len(delivery.runs) == 1


async def test_delivery_for_an_administrator_needs_the_workflow_and_an_active_user(
    hub: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await hub.hub_user()
    url = f"/auth/admin/users/{ada.id}/invite"
    missing = "/auth/admin/users/00000000-0000-0000-0000-000000000000/invite"
    assert (await hub.hub.post(missing, json={"deliver": True}, headers=admin())).status_code == 404
    assert (await hub.hub.post(url, json={"deliver": True})).status_code == 401
    async with await hub.hub_session() as db:
        await iam_service.update_user(db, ada.id, is_active=False)
    assert (await hub.hub.post(url, json={"deliver": True}, headers=admin())).status_code == 422
    async with await hub.hub_session() as db:
        await iam_service.update_user(db, ada.id, is_active=True)

    monkeypatch.setattr(settings, "tuvl_oidc_invite_workflow", "")
    refused = await hub.hub.post(url, json={"deliver": True}, headers=admin())
    assert refused.status_code == 409 and "delivery" in refused.json()["detail"]
    async with await hub.hub_session() as db:
        assert (await db.exec(select(OIDCInvitation))).all() == []
    assert delivery.runs == []


# ── the help line of the sign-in page ─────────────────────────────────────────


async def _form(world: World) -> str:
    _, challenge = pkce()
    page = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "s-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert page.status_code == 200 and form_fields(page.text)
    return page.text


async def test_the_sign_in_page_has_no_help_line_unless_one_is_set(world: World) -> None:
    assert 'class="help"' not in await _form(world)


async def test_the_help_line_is_escaped_text_and_an_https_link(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tuvl_oidc_help_text", 'Trouble? <b>Ask</b> "IT" & co')
    html = await _form(world)
    assert '<p class="help">Trouble? &lt;b&gt;Ask&lt;/b&gt; &quot;IT&quot; &amp; co</p>' in html

    monkeypatch.setattr(settings, "tuvl_oidc_help_url", "https://help.corp.example/sign-in?a=1&b=2")
    html = await _form(world)
    assert (
        '<p class="help"><a href="https://help.corp.example/sign-in?a=1&amp;b=2" target="_blank" '
        'rel="noopener noreferrer">Trouble? &lt;b&gt;Ask&lt;/b&gt; &quot;IT&quot; &amp; co</a></p>'
    ) in html

    monkeypatch.setattr(settings, "tuvl_oidc_help_text", "")
    assert ">Help</a></p>" in await _form(world)


@pytest.mark.parametrize(
    "url",
    [
        "http://help.corp.example/",
        "javascript:alert(1)",
        "//help.corp.example/",
        "https://",
        "https://user@help.corp.example/",
        "https://help.corp.example/ x",
        'https://help.corp.example/"><script>',
        "mailto:it@corp.example",
        "https://help.corp.example/" + "x" * 500,
    ],
)
async def test_a_help_address_that_is_not_plain_https_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(settings, "tuvl_oidc_help_text", "Need help?")
    monkeypatch.setattr(settings, "tuvl_oidc_help_url", url)
    if pages.help_link(url) is None:
        with pytest.raises(RuntimeError, match="TUVL_OIDC_HELP_URL"):
            pages.check_help_line()
        html = await _form(world)
        assert '<p class="help">Need help?</p>' in html and "<a href" not in html.split("help")[1]
    else:  # quotes in an https address are escaped, not refused
        html = await _form(world)
        assert "<script>" not in html and "&quot;&gt;&lt;script&gt;" in html


def test_the_start_check_accepts_no_address_and_an_https_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "tuvl_oidc_help_url", "")
    pages.check_help_line()
    monkeypatch.setattr(settings, "tuvl_oidc_help_url", " https://help.corp.example/ ")
    pages.check_help_line()
