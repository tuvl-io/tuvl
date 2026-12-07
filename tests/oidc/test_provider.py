"""The OpenID provider: discovery, sign-in, single sign-on, codes, tokens, userinfo, logout, app roles."""

from __future__ import annotations

import jwt
import pytest

from tuvl.core.auth import iam_service
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, client_problems, register_client_from_dict

from .conftest import CALLBACK, ISSUER, SECRET, World, client_doc, form_fields, pkce, query


async def _id_claims(world: World, id_token: str, audience: str = "hr") -> dict:
    jwks = (await world.hub.get("/auth/jwks.json")).json()["keys"]
    kid = jwt.get_unverified_header(id_token)["kid"]
    key = jwt.PyJWK(next(k for k in jwks if k["kid"] == kid)).key
    alg = jwt.get_unverified_header(id_token)["alg"]
    return jwt.decode(id_token, key, algorithms=[alg], audience=audience, issuer=ISSUER)


async def test_discovery_names_the_endpoints(world: World) -> None:
    meta = (await world.hub.get("/.well-known/openid-configuration")).json()
    assert meta["issuer"] == ISSUER
    assert meta["authorization_endpoint"] == f"{ISSUER}/oidc/authorize"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert "RS256" in meta["id_token_signing_alg_values_supported"]
    jwks = (await world.hub.get("/auth/jwks.json")).json()["keys"]
    assert {k["kty"] for k in jwks} == {"OKP", "RSA"}


async def test_sign_in_code_and_tokens(world: World) -> None:
    user = await world.hub_user()
    code, verifier = await world.sign_in()
    resp = await world.exchange(code, verifier)
    assert resp.status_code == 200, resp.text
    assert resp.headers["cache-control"] == "no-store"
    body = resp.json()
    assert body["token_type"] == "Bearer" and body["refresh_token"]
    claims = await _id_claims(world, body["id_token"])
    assert jwt.get_unverified_header(body["id_token"])["alg"] == "RS256"
    assert claims["sub"] == str(user.id) and claims["nonce"] == "n-1"
    assert claims["email"] == "ada@corp.test" and claims["email_verified"] is True
    assert claims["given_name"] == "Ada" and claims["roles"] == []
    assert claims["azp"] == "hr" and claims["sid"]

    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {body['access_token']}"}
    )
    assert info.status_code == 200 and info.json()["sub"] == str(user.id)
    bad = await world.hub.get("/oidc/userinfo", headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401 and "invalid_token" in bad.headers["www-authenticate"]


async def test_a_code_works_once_and_only_with_its_verifier(world: World) -> None:
    await world.hub_user()
    code, verifier = await world.sign_in()
    wrong = await world.exchange(code, "x" * 50)
    assert wrong.json()["error"] == "invalid_grant"
    again = await world.exchange(code, verifier)  # a failed attempt used the code up
    assert again.json()["error"] == "invalid_grant"


async def test_client_authentication(world: World) -> None:
    await world.hub_user()
    code, verifier = await world.sign_in()
    resp = await world.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
        },
        auth=("hr", "wrong-secret-0123456789"),
    )
    assert resp.status_code == 401 and resp.json()["error"] == "invalid_client"
    by_post = await world.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
            "client_id": "hr",
            "client_secret": SECRET,
        },
    )
    assert by_post.status_code == 200


async def test_single_sign_on_needs_no_second_password(world: World) -> None:
    await world.hub_user()
    await world.sign_in()
    _, challenge = pkce()
    resp = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "s-2",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert resp.status_code == 303 and query(resp.headers["location"])["code"]


async def test_prompt_none_without_a_session(world: World) -> None:
    _, challenge = pkce()
    resp = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "s",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "none",
        },
    )
    assert resp.status_code == 303
    assert query(resp.headers["location"])["error"] == "login_required"


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"scope": "profile"}, "invalid_scope"),
        ({"response_type": "token"}, "unsupported_response_type"),
    ],
)
async def test_bad_requests_go_back_to_the_client(world: World, change: dict, error: str) -> None:
    _, challenge = pkce()
    params = {
        "client_id": "hr",
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid",
        "state": "s",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **change,
    }
    resp = await world.hub.get("/oidc/authorize", params={k: v for k, v in params.items() if v})
    assert resp.status_code == 303
    got = query(resp.headers["location"])
    assert got["error"] == error and got["state"] == "s"


@pytest.mark.parametrize(
    "params",
    [
        {"client_id": "nobody", "redirect_uri": CALLBACK},
        {"client_id": "hr", "redirect_uri": "https://evil.test/cb"},
        {"client_id": "hr", "redirect_uri": CALLBACK + "/extra"},
    ],
)
async def test_unknown_clients_and_redirects_are_never_redirected_to(
    world: World, params: dict
) -> None:
    resp = await world.hub.get("/oidc/authorize", params={**params, "response_type": "code"})
    assert resp.status_code == 400 and "location" not in resp.headers
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]


async def test_the_sign_in_form(world: World) -> None:
    await world.hub_user()
    _, challenge = pkce()
    page = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "state": "<script>",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert page.status_code == 200 and "Built on" in page.text
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
    # a form-action here would stop the browser following the redirect back to the application
    assert "form-action" not in policy
    fields = form_fields(page.text)

    wrong = await world.hub.post(
        "/oidc/login", data={**fields, "email": "ada@corp.test", "password": "no"}
    )
    assert wrong.status_code == 401 and "Incorrect email or password" in wrong.text

    world.hub.cookies.delete("tuvl_oidc_csrf")
    stale = await world.hub.post(
        "/oidc/login", data={**fields, "email": "ada@corp.test", "password": "pw-123456!"}
    )
    assert stale.status_code == 400 and "expired" in stale.text


async def test_pages_without_a_form_take_no_form_posts(world: World) -> None:
    refused = await world.hub.get("/oidc/authorize", params={"client_id": "nobody"})
    assert refused.status_code == 400
    assert "form-action 'none'" in refused.headers["content-security-policy"]


async def test_refresh_rotates_and_a_reused_token_ends_the_family(world: World) -> None:
    await world.hub_user()
    code, verifier = await world.sign_in()
    first = (await world.exchange(code, verifier)).json()

    async def refresh(token: str):
        return await world.hub.post(
            "/oidc/token",
            data={"grant_type": "refresh_token", "refresh_token": token},
            auth=("hr", SECRET),
        )

    second = await refresh(first["refresh_token"])
    assert second.status_code == 200 and second.json()["id_token"]
    replay = await refresh(first["refresh_token"])
    assert replay.json()["error"] == "invalid_grant"
    # the copy was detected: the token issued with the rotation is revoked too
    assert (await refresh(second.json()["refresh_token"])).json()["error"] == "invalid_grant"


async def test_logout_ends_the_session_and_its_tokens(world: World) -> None:
    await world.hub_user()
    code, verifier = await world.sign_in()
    tokens = (await world.exchange(code, verifier)).json()
    out = await world.hub.get(
        "/oidc/logout",
        params={"client_id": "hr", "post_logout_redirect_uri": "https://hr.test/", "state": "x"},
    )
    assert out.status_code == 303 and out.headers["location"] == "https://hr.test/?state=x"
    refused = await world.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=("hr", SECRET),
    )
    assert refused.json()["error"] == "invalid_grant"
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401
    # an unregistered return address is not followed
    page = await world.hub.get(
        "/oidc/logout", params={"client_id": "hr", "post_logout_redirect_uri": "https://evil.test/"}
    )
    assert page.status_code == 200 and "signed out" in page.text


async def test_a_disabled_user_loses_the_session(world: World) -> None:
    user = await world.hub_user()
    code, verifier = await world.sign_in()
    tokens = (await world.exchange(code, verifier)).json()
    async with await world.hub_session() as db:
        await iam_service.update_user(db, user.id, is_active=False)
    refused = await world.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=("hr", SECRET),
    )
    assert refused.json()["error"] == "invalid_grant"


async def test_a_new_password_ends_the_session_and_its_tokens(world: World) -> None:
    user = await world.hub_user()
    code, verifier = await world.sign_in()
    tokens = (await world.exchange(code, verifier)).json()
    async with await world.hub_session() as db:
        await iam_service.update_user(db, user.id, password="a-new-password-1!")

    _, challenge = pkce()
    again = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert again.status_code == 200 and "Sign in" in again.text  # the old browser session is over
    refreshed = await world.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=("hr", SECRET),
    )
    assert refreshed.status_code == 400 and refreshed.json()["error"] == "invalid_grant"
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401


async def test_a_disabled_then_enabled_user_signs_in_again(world: World) -> None:
    user = await world.hub_user()
    await world.sign_in()
    async with await world.hub_session() as db:
        await iam_service.update_user(db, user.id, is_active=False)
        await iam_service.update_user(db, user.id, is_active=True)
    _, challenge = pkce()
    again = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    assert again.status_code == 200  # the session from before did not come back


async def test_a_csrf_value_that_is_not_ascii_is_refused_not_an_error(world: World) -> None:
    await world.hub_user()
    _, challenge = pkce()
    page = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": "hr",
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "scope": "openid",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    fields = {**form_fields(page.text), "csrf": "\u00e9", "email": "ada@corp.test", "password": "x"}
    refused = await world.hub.post("/oidc/login", data=fields)
    assert refused.status_code == 400 and "expired" in refused.text


async def test_expired_sessions_are_removed_at_the_next_sign_in(world: World) -> None:
    import datetime

    from sqlmodel import select

    from tuvl.core.oidc.models import OIDCSession

    user = await world.hub_user()
    async with await world.hub_session() as db:
        _, old = await service.start_session(db, user)
        old.expires_at = service.now() - datetime.timedelta(minutes=1)
        db.add(old)
        await db.commit()
        await service.start_session(db, user)
        assert len((await db.exec(select(OIDCSession))).all()) == 1


@pytest.mark.parametrize(
    ("issuer", "dev", "accepted"),
    [
        ("https://iam.corp.example", False, True),
        ("https://iam.corp.example/", False, True),
        ("http://localhost:8901", False, True),
        ("http://127.0.0.1:8901", False, True),
        ("http://iam.corp.example", False, False),
        ("http://iam.corp.example", True, True),
        ("iam.corp.example", False, False),
        ("https://iam.corp.example?x=1", False, False),
        ("https://user@iam.corp.example", False, False),
        ("https://", False, False),
    ],
)
def test_the_issuer_is_an_https_address(
    monkeypatch: pytest.MonkeyPatch, issuer: str, dev: bool, accepted: bool
) -> None:
    from tuvl.core.config import settings

    monkeypatch.setattr(settings, "tuvl_oidc_issuer", issuer)
    monkeypatch.setattr(settings, "tuvl_dev_mode", dev)
    if accepted:
        service.check_issuer()
    else:
        with pytest.raises(RuntimeError, match="TUVL_OIDC_ISSUER"):
            service.check_issuer()


@pytest.mark.parametrize("name", ["hr/manager", "_internal", "مدير", "finance.ap:approver"])
async def test_role_names_follow_the_rule_applications_use(world: World, name: str) -> None:
    assert iam_service.validate_role_name(name) == name
    resp = await world.hub.post(
        "/oidc/roles", json={"roles": [{"name": name}]}, auth=("hr", SECRET)
    )
    assert resp.status_code == 200, resp.text


@pytest.mark.parametrize(
    ("roles", "fragment"),
    [
        ([{"name": "a b"}], "invalid role names"),
        ([{"name": "viewer"}, {"name": "viewer"}], "sent twice"),
    ],
)
async def test_bad_role_catalogues_are_refused(world: World, roles: list, fragment: str) -> None:
    resp = await world.hub.post("/oidc/roles", json={"roles": roles}, auth=("hr", SECRET))
    assert resp.status_code == 400 and fragment in resp.json()["error_description"]


async def test_published_roles_reach_the_id_token(world: World) -> None:
    user = await world.hub_user()
    publish = await world.hub.post(
        "/oidc/roles",
        json={
            "roles": [
                {"name": "manager", "scopes": ["leave:approve"]},
                {"name": "employee"},
                {"name": "auditor"},
            ]
        },
        auth=("hr", SECRET),
    )
    assert publish.status_code == 200 and publish.json()["added"] == 3
    refused = await world.hub.post(
        "/oidc/roles", json={"roles": []}, auth=("hr", "nope-nope-nope-nope")
    )
    assert refused.status_code == 401

    async with await world.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "manager")
        role, _ = await iam_service.create_role(db, name="finance-team")
        await iam_service.assign_role(db, user.id, role.id)
        await service.grant_to_role(db, role.id, "hr", "employee")
        with pytest.raises(LookupError):
            await service.assign_app_role(db, user.id, "hr", "ceo")

    code, verifier = await world.sign_in()
    claims = await _id_claims(world, (await world.exchange(code, verifier)).json()["id_token"])
    assert claims["roles"] == ["employee", "manager"]

    # a role the client stops publishing is retired: kept, but no longer sent
    await world.hub.post("/oidc/roles", json={"roles": [{"name": "employee"}]}, auth=("hr", SECRET))
    code, verifier = await world.sign_in()
    claims = await _id_claims(world, (await world.exchange(code, verifier)).json()["id_token"])
    assert claims["roles"] == ["employee"]


async def test_admin_api_assigns_client_roles(world: World) -> None:
    from tuvl.core.auth.token import mint_token

    user = await world.hub_user()
    await world.hub.post("/oidc/roles", json={"roles": [{"name": "manager"}]}, auth=("hr", SECRET))
    admin = {"Authorization": f"Bearer {mint_token('admin', [], ['iam:admin'], ttl_seconds=60)}"}
    clients = (await world.hub.get("/auth/admin/oidc/clients", headers=admin)).json()
    assert clients[0]["client_id"] == "hr" and clients[0]["roles"] == 1
    url = f"/auth/admin/oidc/users/{user.id}/roles"
    assert (
        await world.hub.post(url, json={"client_id": "hr", "role": "manager"}, headers=admin)
    ).status_code == 204
    assert (await world.hub.get(url, headers=admin)).json() == {"hr": ["manager"]}
    assert (
        await world.hub.post(url, json={"client_id": "hr", "role": "x"}, headers=admin)
    ).status_code == 404
    assert (await world.hub.delete(f"{url}/hr/manager", headers=admin)).status_code == 204
    assert (await world.hub.get(url)).status_code == 401


async def test_email_verified_is_what_the_directory_vouches_for(world: World) -> None:
    from tuvl.core.auth.models import IAMUser
    from tuvl.core.auth.token import mint_token

    made_by_admin = await world.hub_user()
    assert made_by_admin.email_verified is True
    async with await world.hub_session() as db:
        unverified = IAMUser(email="eve@elsewhere.test", federated_provider="up", federated_sub="1")
        db.add(unverified)
        await db.commit()
        claims = await service.user_claims(db, unverified, "hr", "openid email")
    assert claims["email_verified"] is False

    admin = {"Authorization": f"Bearer {mint_token('admin', [], ['iam:admin'], ttl_seconds=60)}"}
    vouched = await world.hub.patch(
        f"/auth/admin/users/{unverified.id}", json={"email_verified": True}, headers=admin
    )
    assert vouched.status_code == 200 and vouched.json()["email_verified"] is True
    async with await world.hub_session() as db:
        user = await iam_service.get_user_by_id(db, unverified.id)
        assert (await service.user_claims(db, user, "hr", "openid email"))["email_verified"] is True


async def test_an_eddsa_client_gets_ed25519_id_tokens(world: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(id_token_alg="EdDSA"))
    await world.hub_user()
    code, verifier = await world.sign_in()
    id_token = (await world.exchange(code, verifier)).json()["id_token"]
    assert jwt.get_unverified_header(id_token)["alg"] == "EdDSA"
    assert (await _id_claims(world, id_token))["aud"] == "hr"


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"metadata": {"name": "HR!"}}, "metadata.name"),
        ({"spec": {"client_secret": "short", "redirect_uris": [CALLBACK]}}, "client_secret"),
        (
            {"spec": {"client_secret": SECRET, "redirect_uris": ["http://hr.test/cb"]}},
            "redirect_uris",
        ),
        ({"spec": {"client_secret": SECRET, "redirect_uris": [CALLBACK + "#x"]}}, "redirect_uris"),
        (
            {
                "spec": {
                    "client_secret": SECRET,
                    "redirect_uris": [CALLBACK],
                    "id_token_alg": "HS256",
                }
            },
            "id_token_alg",
        ),
        (
            {"spec": {"client_secret": SECRET, "redirect_uris": [CALLBACK], "grant": "x"}},
            "unknown spec",
        ),
    ],
)
def test_client_documents_are_checked(change: dict, fragment: str) -> None:
    doc = {**client_doc(), **change}
    problems = client_problems(doc)
    assert any(fragment in p for p in problems), problems


def test_localhost_redirects_are_allowed_for_development() -> None:
    doc = client_doc()
    doc["spec"]["redirect_uris"] = ["http://localhost:5173/auth/oauth/central/callback"]
    assert client_problems(doc) == []
