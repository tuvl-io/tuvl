"""``require_role``: a client that turns away a signed-in user who holds none of its roles."""

from __future__ import annotations

import pytest

from tuvl.core.auth import iam_service
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, client_problems, register_client_from_dict

from .conftest import CALLBACK, SECRET, World, client_doc, form_fields, pkce, query


@pytest.fixture
async def strict(world: World) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(require_role=True))
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}, {"name": "manager"}])
    return world


def _authorize(**extra: str) -> dict[str, str]:
    _, challenge = pkce()
    return {
        "client_id": "hr",
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid email roles",
        "state": "s-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **extra,
    }


async def _refresh(world: World, refresh_token: str):
    return await world.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        auth=("hr", SECRET),
    )


async def test_a_user_without_a_role_gets_a_page_and_no_code(strict: World) -> None:
    await strict.hub_user()
    form = await strict.hub.get("/oidc/authorize", params=_authorize())
    fields = form_fields(form.text)
    answer = await strict.hub.post(
        "/oidc/login", data={**fields, "email": "ada@corp.test", "password": "pw-123456!"}
    )
    assert answer.status_code == 403 and "location" not in answer.headers
    assert "This account has no access to HR module" in answer.text
    assert "ada@corp.test" in answer.text
    assert answer.headers["cache-control"] == "no-store"
    async with await strict.hub_session() as db:
        from sqlmodel import select

        from tuvl.core.oidc.models import OIDCCode

        assert (await db.exec(select(OIDCCode))).all() == []
        # the password was right: it is a sign-in at the provider, whatever the client then said
        ada = await iam_service.get_user_by_login(db, "ada@corp.test")
        assert ada is not None and ada.last_sign_in_at is not None


async def test_the_page_offers_another_account_and_that_shows_the_form(strict: World) -> None:
    await strict.hub_user()
    await strict.hub_user(email="grace@corp.test")
    async with await strict.hub_session() as db:
        grace = await iam_service.get_user_by_login(db, "grace@corp.test")
        assert grace is not None
        await service.assign_app_role(db, grace.id, "hr", "employee")
    form = await strict.hub.get("/oidc/authorize", params=_authorize())
    refused = await strict.hub.post(
        "/oidc/login",
        data={**form_fields(form.text), "email": "ada@corp.test", "password": "pw-123456!"},
    )
    link = refused.text.split('<a class="alt" href="')[1].split('"')[0].replace("&amp;", "&")
    assert link.startswith("/oidc/authorize?") and "prompt=login" in link
    # signed in at the provider all the same: the same request is refused without a form
    assert (await strict.hub.get("/oidc/authorize", params=_authorize())).status_code == 403

    again = await strict.hub.get(link)
    assert again.status_code == 200 and 'name="password"' in again.text
    signed_in = await strict.hub.post(
        "/oidc/login",
        data={**form_fields(again.text), "email": "grace@corp.test", "password": "pw-123456!"},
    )
    assert signed_in.status_code == 303 and query(signed_in.headers["location"])["code"]


async def test_prompt_none_gets_an_error_at_the_client_not_a_page(strict: World) -> None:
    await strict.hub_user()
    form = await strict.hub.get("/oidc/authorize", params=_authorize())
    await strict.hub.post(
        "/oidc/login",
        data={**form_fields(form.text), "email": "ada@corp.test", "password": "pw-123456!"},
    )
    silent = await strict.hub.get("/oidc/authorize", params=_authorize(prompt="none"))
    assert silent.status_code == 303
    got = query(silent.headers["location"])
    assert got["error"] == "access_denied" and got["state"] == "s-1" and "code" not in got


async def test_a_user_with_a_role_signs_in(strict: World) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
    code, verifier = await strict.sign_in()
    assert (await strict.exchange(code, verifier)).status_code == 200


async def test_a_role_through_a_provider_role_counts(strict: World) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        role, _ = await iam_service.create_role(db, name="staff")
        await iam_service.assign_role(db, user.id, role.id)
        await service.grant_to_role(db, role.id, "hr", "employee")
    code, verifier = await strict.sign_in()
    assert (await strict.exchange(code, verifier)).status_code == 200


async def test_a_retired_role_does_not_count(strict: World) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
        await service.publish_catalogue(db, "hr", [{"name": "manager"}])
    form = await strict.hub.get("/oidc/authorize", params=_authorize())
    answer = await strict.hub.post(
        "/oidc/login",
        data={**form_fields(form.text), "email": "ada@corp.test", "password": "pw-123456!"},
    )
    assert answer.status_code == 403


async def test_a_role_taken_after_sign_in_ends_it_at_the_next_refresh(strict: World) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
    code, verifier = await strict.sign_in()
    tokens = (await strict.exchange(code, verifier)).json()
    assert (await _refresh(strict, tokens["refresh_token"])).status_code == 200

    code, verifier = await strict.sign_in()
    tokens = (await strict.exchange(code, verifier)).json()
    async with await strict.hub_session() as db:
        await service.revoke_app_role(db, user.id, "hr", "employee")
    refused = await _refresh(strict, tokens["refresh_token"])
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_grant"
    # what was issued with that refresh token is over too
    info = await strict.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401
    # and the role back does not revive it: the user signs in again
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
    assert (await _refresh(strict, tokens["refresh_token"])).status_code == 400
    code, verifier = await strict.sign_in()
    assert (await strict.exchange(code, verifier)).status_code == 200


async def test_an_access_token_issued_before_lasts_until_it_expires(strict: World) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
    code, verifier = await strict.sign_in()
    tokens = (await strict.exchange(code, verifier)).json()
    async with await strict.hub_session() as db:
        await service.revoke_app_role(db, user.id, "hr", "employee")
    info = await strict.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    # the short-lived token still says who the user is, with no role; the refresh is what ends it
    assert info.status_code == 200 and info.json()["roles"] == []


async def test_a_role_taken_before_the_code_is_exchanged_refuses_the_exchange(
    strict: World,
) -> None:
    user = await strict.hub_user()
    async with await strict.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "employee")
    code, verifier = await strict.sign_in()
    async with await strict.hub_session() as db:
        await service.revoke_app_role(db, user.id, "hr", "employee")
    refused = await strict.exchange(code, verifier)
    assert refused.status_code == 400 and refused.json()["error"] == "invalid_grant"
    assert "refresh_token" not in refused.json()


async def test_without_require_role_a_user_without_a_role_still_signs_in(world: World) -> None:
    await world.hub_user()
    code, verifier = await world.sign_in()
    tokens = (await world.exchange(code, verifier)).json()
    assert (await _refresh(world, tokens["refresh_token"])).status_code == 200


def test_require_role_must_be_true_or_false() -> None:
    assert client_problems(client_doc(require_role=True)) == []
    assert client_problems(client_doc(require_role="yes")) == [
        "spec.require_role must be true or false"
    ]
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc())
    assert CLIENT_REGISTRY["hr"].require_role is False
