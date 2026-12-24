"""Sign-in at the provider through one of its own federation providers ("Continue with Google"): the
browser left the provider's sign-in page, so it comes back to the application or to a page, never to JSON."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from html import escape, unescape
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from tuvl.core.auth import federation, iam_service
from tuvl.core.auth import router as auth_router
from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY
from tuvl.core.config import settings
from tuvl.core.oidc import keys as oidc_keys
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.router import SSO_COOKIE
from tuvl.core.oidc.router import router as oidc_router

from .conftest import CALLBACK, ISSUER, _engine, _session_dep, client_doc, pkce, query

REFUSED = (
    "Your email domain 'elsewhere.test' is not permitted for this provider. "
    "Contact your administrator."
)


class _Answer:
    def __init__(self, data: Any, status: int = 200) -> None:
        self._data, self.status_code = data, status

    def json(self) -> Any:
        return self._data


class Google:
    """Stands in for the federation provider's token and userinfo endpoints."""

    def __init__(self) -> None:
        self.email = "ada@corp.test"
        self.token_status = 200

    async def post(self, url: str, **_: Any) -> _Answer:
        return _Answer({"access_token": "tok"}, self.token_status)

    async def get(self, url: str, **_: Any) -> _Answer:
        return _Answer({"sub": self.email, "email": self.email, "email_verified": True})


class Iam:
    def __init__(self, app: FastAPI, google: Google) -> None:
        self._app, self.google = app, google
        self.browser = self.another_browser()

    def another_browser(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self._app), base_url=ISSUER)

    def request(self) -> dict[str, str]:
        _, challenge = pkce()
        return {
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid email",
            "state": "s-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }

    async def leave_for_google(self, **extra: str) -> str:
        """Open the sign-in page, follow "Continue with Google"; returns the state Google sends back."""
        page = await self.browser.get("/oidc/authorize", params={**self.request(), **extra})
        assert page.status_code == 200, page.text
        link = re.search(r'<a class="alt" href="([^"]+)">Continue with Google</a>', page.text)
        assert link, page.text
        away = await self.browser.get(unescape(link.group(1)))
        assert away.status_code == 302
        return query(away.headers["location"])["state"]

    async def come_back(
        self, state: str, browser: httpx.AsyncClient | None = None
    ) -> httpx.Response:
        return await (browser or self.browser).get(
            "/auth/oauth/google/callback", params={"code": "c-1", "state": state}
        )


@pytest.fixture
async def iam(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Iam]:
    monkeypatch.setattr(settings, "tuvl_oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "tuvl_oauth_base_url", ISSUER)
    monkeypatch.setattr(settings, "tuvl_oauth_ui_redirect_url", "")
    monkeypatch.setattr(settings, "tuvl_oauth_state_cookie", True)
    oidc_keys.reset()
    iam_service.reset_login_throttle()
    clients, providers = dict(CLIENT_REGISTRY), dict(FEDERATION_REGISTRY)
    CLIENT_REGISTRY.clear()
    FEDERATION_REGISTRY.clear()
    register_client_from_dict(client_doc())
    FEDERATION_REGISTRY["google"] = {
        "metadata": {"name": "google", "description": "Google"},
        "spec": {
            "provider": "google",
            "client_id": "cid",
            "client_secret": "csecret",
            "allowed_domains": ["corp.test"],
        },
    }
    google = Google()
    monkeypatch.setattr(federation, "get_http_client", lambda timeout=30.0: google)

    db = await _engine()
    app = FastAPI()
    for r in (oidc_router, auth_router.router, federation.router):
        app.include_router(r)
    app.dependency_overrides[auth_router._get_iam_session] = _session_dep(db)
    world = Iam(app, google)
    try:
        yield world
    finally:
        await world.browser.aclose()
        await db.dispose()
        for registry, before in ((CLIENT_REGISTRY, clients), (FEDERATION_REGISTRY, providers)):
            registry.clear()
            registry.update(before)
        oidc_keys.reset()


async def test_an_account_the_provider_takes_goes_on_to_the_application(iam: Iam) -> None:
    back = await iam.come_back(await iam.leave_for_google())
    assert back.status_code == 303
    assert back.headers["location"].startswith("/oidc/authorize?client_id=hr&")
    assert iam.browser.cookies.get(SSO_COOKIE)
    done = await iam.browser.get(back.headers["location"])
    assert done.status_code == 303 and done.headers["location"].startswith(f"{CALLBACK}?code=")


async def test_an_account_the_provider_refuses_gets_a_page(iam: Iam) -> None:
    iam.google.email = "eve@elsewhere.test"
    back = await iam.come_back(await iam.leave_for_google())

    assert back.status_code == 403
    assert back.headers["content-type"].startswith("text/html")
    assert back.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in back.headers["content-security-policy"]
    assert '"detail"' not in back.text
    assert f'<div class="error" role="alert">{escape(REFUSED)}</div>' in back.text
    assert not iam.browser.cookies.get(SSO_COOKIE)
    assert 'tuvl_oauth_state=""' in back.headers["set-cookie"]

    link = re.search(r'<a class="alt" href="([^"]+)">Back to sign-in</a>', back.text)
    assert link
    again = await iam.browser.get(unescape(link.group(1)))
    assert again.status_code == 200 and "Continue with Google" in again.text


async def test_the_link_asks_for_the_sign_in_page_even_with_an_earlier_session(iam: Iam) -> None:
    await iam.come_back(await iam.leave_for_google())
    assert iam.browser.cookies.get(SSO_COOKIE)

    iam.google.email = "eve@elsewhere.test"
    back = await iam.come_back(await iam.leave_for_google(prompt="login"))
    assert back.status_code == 403
    href = unescape(re.search(r'href="([^"]+)">Back to sign-in', back.text).group(1))  # type: ignore[union-attr]
    asked = query(href)
    assert href.startswith("/oidc/authorize?") and asked["prompt"] == "login"
    assert (
        asked["client_id"] == "hr" and asked["redirect_uri"] == CALLBACK and asked["state"] == "s-1"
    )
    again = await iam.browser.get(href)
    assert again.status_code == 200 and "Continue with Google" in again.text
    # without it the earlier session would answer, as the account the person tried to leave
    silent = await iam.browser.get("/oidc/authorize", params=iam.request())
    assert silent.status_code == 303


async def test_what_the_page_shows_is_escaped(iam: Iam) -> None:
    iam.google.email = "eve@<b>elsewhere.test"
    back = await iam.come_back(await iam.leave_for_google())
    assert back.status_code == 403
    assert "<b>elsewhere" not in back.text and "&lt;b&gt;elsewhere.test" in back.text


async def test_a_provider_that_fails_gets_a_page_too(iam: Iam) -> None:
    iam.google.token_status = 500
    back = await iam.come_back(await iam.leave_for_google())
    assert back.status_code == 502 and back.headers["content-type"].startswith("text/html")
    assert "Failed to exchange code with provider." in back.text
    assert "Back to sign-in" in back.text


async def test_an_answer_in_another_browser_gets_a_page_too(iam: Iam) -> None:
    state = await iam.leave_for_google()
    async with iam.another_browser() as other:
        back = await iam.come_back(state, other)
    assert back.status_code == 400 and back.headers["content-type"].startswith("text/html")
    assert "This sign-in was not started in this browser." in back.text


async def test_outside_a_sign_in_at_the_provider_the_refusal_stays_json(iam: Iam) -> None:
    iam.google.email = "eve@elsewhere.test"
    away = await iam.browser.get("/auth/oauth/google/start")
    back = await iam.come_back(query(away.headers["location"])["state"])
    assert back.status_code == 403
    assert back.json() == {"detail": REFUSED}


async def test_an_unknown_state_stays_json(iam: Iam) -> None:
    back = await iam.come_back("never-issued")
    assert back.status_code == 400
    assert back.json() == {"detail": "Invalid or expired OAuth state."}


# ── an application that shows the sign-in form on its own page ────────────────

OWN_PAGE = "https://hr.test/sign-in"


async def test_an_application_with_its_own_page_gets_the_refusal_there(iam: Iam) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(sign_in_page=OWN_PAGE))
    iam.google.email = "eve@elsewhere.test"
    away = await iam.browser.get("/oidc/authorize", params={**iam.request(), "provider": "google"})
    assert away.status_code == 303
    off = await iam.browser.get(away.headers["location"])
    assert off.status_code == 302
    back = await iam.come_back(query(off.headers["location"])["state"])
    assert back.status_code == 303 and back.headers["location"].split("?")[0] == OWN_PAGE
    told = query(back.headers["location"])
    assert told["error"] == "refused" and told["error_description"] == REFUSED
    assert told["prompt"] == "login" and told["providers"] == "google"
    assert "eve" not in str(told) and not iam.browser.cookies.get(SSO_COOKIE)


async def test_an_application_with_its_own_page_gets_the_code(iam: Iam) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(sign_in_page=OWN_PAGE))
    away = await iam.browser.get("/oidc/authorize", params={**iam.request(), "provider": "google"})
    off = await iam.browser.get(away.headers["location"])
    back = await iam.come_back(query(off.headers["location"])["state"])
    assert back.status_code == 303 and back.headers["location"].startswith("/oidc/authorize?")
    done = await iam.browser.get(back.headers["location"])
    assert done.headers["location"].startswith(CALLBACK)
    assert query(done.headers["location"])["code"]
