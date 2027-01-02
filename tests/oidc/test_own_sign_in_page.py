"""An application that shows the sign-in form on its own page (``spec.sign_in_page``): the provider sends
the browser there, takes the form only from that page, and answers every refusal on that page too."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

import pytest

from tuvl.core.auth import iam_service
from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import (
    CLIENT_REGISTRY,
    client_problems,
    origin_of,
    register_client_from_dict,
)
from tuvl.core.oidc.router import SSO_COOKIE

from .conftest import CALLBACK, ISSUER, MODULE, Delivery, World, admin, client_doc, pkce, query

PAGE = f"{MODULE}/sign-in"
FROM_THE_PAGE = {"Origin": MODULE}


def _request(**extra: str) -> dict[str, str]:
    _, challenge = pkce()
    return {
        "client_id": "hr",
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid email",
        "state": "s-1",
        "nonce": "n-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **extra,
    }


def _at_the_page(resp: Any) -> dict[str, str]:
    """What the application's page is given; fails unless the browser was sent there."""
    assert resp.status_code == 303, resp.text
    where = resp.headers["location"]
    assert where.split("?")[0] == PAGE, where
    assert resp.headers["cache-control"] == "no-store"
    return query(where)


@pytest.fixture
async def own(world: World) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(sign_in_page=PAGE))
    await world.hub_user()
    return world


async def _open(world: World, **extra: str) -> dict[str, str]:
    return _at_the_page(await world.hub.get("/oidc/authorize", params=_request(**extra)))


async def _post(world: World, fields: dict[str, str], **form: str) -> Any:
    headers = form.pop("headers", FROM_THE_PAGE)  # type: ignore[arg-type]
    data = {"email": "ada@corp.test", "password": "pw-123456!", **fields, **form}
    return await world.hub.post("/oidc/login", data=data, headers=headers)


async def test_the_browser_is_sent_to_the_applications_page(own: World) -> None:
    asked = _request()
    resp = await own.hub.get("/oidc/authorize", params=asked)
    # the request comes back unchanged for the form to carry; no provider is offered, no form cookie set
    assert _at_the_page(resp) == asked
    assert "set-cookie" not in resp.headers


async def test_the_page_is_told_when_the_provider_sends_set_password_links(
    own: World, delivery: Delivery
) -> None:
    asked = _request()
    given = _at_the_page(await own.hub.get("/oidc/authorize", params=asked))
    assert given == {**asked, "forgot": "1"}
    # the page's link: the provider's own forgot page, with the request to come back to
    page = await own.hub.get("/oidc/forgot", params=asked)
    assert page.status_code == 200 and 'href="/oidc/authorize?client_id=hr&amp;' in page.text


async def test_the_form_on_that_page_signs_in(own: World) -> None:
    verifier, challenge = pkce()
    fields = await _open(own, code_challenge=challenge)
    resp = await _post(own, fields)
    assert resp.status_code == 303 and resp.headers["location"].startswith(CALLBACK)
    got = query(resp.headers["location"])
    assert got["state"] == "s-1" and got["iss"] == ISSUER
    assert own.hub.cookies.get(SSO_COOKIE)
    tokens = await own.exchange(got["code"], verifier)
    assert tokens.status_code == 200 and tokens.json()["id_token"]

    # single sign-on: the next request needs no page at all
    again = await own.hub.get("/oidc/authorize", params=_request())
    assert again.status_code == 303 and again.headers["location"].startswith(CALLBACK)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "null"},
        {"Origin": "https://elsewhere.test"},
        {"Origin": f"{MODULE}.elsewhere.test"},
        {"Origin": MODULE.replace("https://", "http://")},
        {"Origin": f"{MODULE}:8443"},
        {"Origin": ISSUER},
    ],
)
async def test_a_form_from_anywhere_else_signs_nobody_in(
    own: World, headers: dict[str, str]
) -> None:
    fields = await _open(own)
    resp = await _post(own, fields, headers=headers)  # type: ignore[arg-type]
    told = _at_the_page(resp)
    assert told["error"] == "expired" and "code" not in told
    assert not own.hub.cookies.get(SSO_COOKIE)


async def test_a_wrong_password_comes_back_to_the_page(own: World) -> None:
    fields = await _open(own)
    told = _at_the_page(await _post(own, fields, password="no"))
    assert told["error"] == "invalid_credentials"
    assert told["error_description"] == "Incorrect email or password."
    # what was typed never travels in an address
    assert "ada" not in str(told) and "email" not in told and "password" not in told
    # the request is still there for the next attempt
    assert {k: told[k] for k in fields} == fields
    assert query((await _post(own, fields)).headers["location"])["code"]


async def test_too_many_attempts_say_how_long_to_wait(own: World) -> None:
    fields = await _open(own)
    told: dict[str, str] = {}
    for _ in range(8):
        told = _at_the_page(await _post(own, fields, password="no"))
        if told["error"] == "too_many_attempts":
            break
    assert told["error"] == "too_many_attempts" and int(told["retry_after"]) > 0
    iam_service.reset_login_throttle()


async def test_an_application_without_the_setting_keeps_the_providers_page(world: World) -> None:
    await world.hub_user()
    page = await world.hub.get("/oidc/authorize", params=_request())
    assert page.status_code == 200 and 'action="/oidc/login"' in page.text
    # and its form is not taken on the word of an Origin header
    resp = await _post(world, _request())
    assert resp.status_code == 400 and "expired" in resp.text


async def test_a_user_the_application_turns_away_is_told_on_the_page(world: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(sign_in_page=PAGE, require_role=True))
    await world.hub_user()
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])
    fields = await _open(world)
    told = _at_the_page(await _post(world, fields))
    assert told["error"] == "no_access" and "HR module" in told["error_description"]
    # the session stays, so the page's links have to ask for a sign-in
    assert told["prompt"] == "login" and "code" not in told
    again = _at_the_page(await world.hub.get("/oidc/authorize", params=_request()))
    assert again["error"] == "no_access"
    fresh = _at_the_page(await world.hub.get("/oidc/authorize", params=_request(prompt="login")))
    assert "error" not in fresh and fresh["prompt"] == "login"
    # the form carries it, so a wrong password does not lose it
    wrong = _at_the_page(await _post(world, fields, password="no", prompt="login"))
    assert wrong["error"] == "invalid_credentials" and wrong["prompt"] == "login"

    quiet = await world.hub.get("/oidc/authorize", params=_request(prompt="none"))
    assert quiet.headers["location"].startswith(CALLBACK)
    assert query(quiet.headers["location"])["error"] == "access_denied"


# ── the provider's own federation providers ───────────────────────────────────


def _google() -> None:
    FEDERATION_REGISTRY["google"] = {
        "metadata": {"name": "google", "description": "Google"},
        "spec": {"provider": "google", "client_id": "cid", "client_secret": "csecret"},
    }
    FEDERATION_REGISTRY["central"] = {
        "metadata": {"name": "central"},
        "spec": {"provider": "tuvl", "issuer": "https://other.test", "client_id": "x"},
    }


async def test_the_page_is_told_which_providers_it_can_offer(own: World) -> None:
    _google()
    assert (await _open(own))["providers"] == "google"


async def test_a_named_provider_skips_the_form(own: World) -> None:
    _google()
    asked = _request()
    resp = await own.hub.get("/oidc/authorize", params={**asked, "provider": "google"})
    assert resp.status_code == 303
    start = urlsplit(resp.headers["location"])
    assert start.path == "/auth/oauth/google/start" and not start.netloc
    resume = query(resp.headers["location"])["continue"]
    assert resume.startswith("/oidc/authorize?")
    # it comes back to the request as it was asked, without the provider's name: no second trip
    assert query(resume) == asked


@pytest.mark.parametrize("name", ["github", "central", "../google", ""])
async def test_a_provider_this_iam_does_not_offer_is_not_followed(own: World, name: str) -> None:
    _google()
    told = await _open(own, provider=name)
    assert "error" not in told and "provider" not in told


async def test_a_named_provider_works_for_the_providers_own_page_too(world: World) -> None:
    _google()
    resp = await world.hub.get("/oidc/authorize", params=_request(provider="google"))
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/auth/oauth/google/start?")


async def test_a_session_answers_before_a_named_provider(own: World) -> None:
    _google()
    await _post(own, await _open(own))
    resp = await own.hub.get("/oidc/authorize", params=_request(provider="google"))
    assert resp.headers["location"].startswith(CALLBACK)


# ── the document ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "page",
    [
        "http://hr.test/sign-in",
        "https://hr.test/sign-in?next=1",
        "https://hr.test/sign-in#form",
        "https://user:pw@hr.test/sign-in",
        "//hr.test/sign-in",
        "/sign-in",
        "",
        ["https://hr.test/sign-in"],
        True,
    ],
)
def test_the_page_must_be_one_plain_https_address(page: Any) -> None:
    problems = client_problems(client_doc(sign_in_page=page))
    assert any("sign_in_page" in p for p in problems), problems


@pytest.mark.parametrize(
    "page", ["https://hr.test/sign-in", "https://hr.test/", "http://localhost:5173/sign-in"]
)
def test_pages_that_are_taken(page: str) -> None:
    assert client_problems(client_doc(sign_in_page=page)) == []


def test_the_page_can_come_from_a_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = client_doc(sign_in_page="${HR_SIGN_IN_PAGE}")
    assert client_problems(doc, as_written=True) == []
    assert any("sign_in_page" in p for p in client_problems(doc))
    CLIENT_REGISTRY.clear()
    monkeypatch.setenv("HR_SIGN_IN_PAGE", "https://hr.test/welcome")
    register_client_from_dict(doc)
    assert CLIENT_REGISTRY["hr"].sign_in_page == "https://hr.test/welcome"
    CLIENT_REGISTRY.clear()
    # a value that is no address leaves the client out, it does not fall back to the provider's page
    monkeypatch.setenv("HR_SIGN_IN_PAGE", "hr.test/welcome")
    register_client_from_dict(doc)
    assert "hr" not in CLIENT_REGISTRY


@pytest.mark.parametrize(
    ("address", "origin"),
    [
        ("https://hr.test/sign-in", "https://hr.test"),
        ("https://HR.test:443/sign-in", "https://hr.test"),
        ("https://hr.test:8443/a/b", "https://hr.test:8443"),
        ("http://localhost:5173/sign-in", "http://localhost:5173"),
        ("http://localhost:80", "http://localhost"),
        ("http://[::1]:5173/x", "http://[::1]:5173"),
        ("null", None),
        ("", None),
        (None, None),
        ("ftp://hr.test", None),
        ("https://hr.test:port", None),
    ],
)
def test_origins(address: str | None, origin: str | None) -> None:
    assert origin_of(address) == origin


async def test_the_administrator_sees_the_page(own: World) -> None:
    listed = await own.hub.get("/auth/admin/oidc/clients", headers=admin())
    assert listed.status_code == 200, listed.text
    assert [c["sign_in_page"] for c in listed.json()] == [PAGE]
