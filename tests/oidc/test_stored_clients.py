"""Applications an administrator registers while the provider runs: the whole sign-in for one, its secret
(shown once, kept as a hash, rotated), switching it off and deleting it, and the files that win."""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
from typing import Any

import httpx
import pytest
from sqlmodel import col, select

from tuvl.core.oidc import service, stored_clients
from tuvl.core.oidc.clients import (
    CLIENT_REGISTRY,
    OIDCClient,
    client_problems,
    register_client_from_dict,
)
from tuvl.core.oidc.models import (
    OIDCAppRole,
    OIDCCode,
    OIDCRoleGrant,
    OIDCStoredClient,
    OIDCToken,
    OIDCUserAppRole,
)

from .conftest import SECRET, World, admin, client_doc, form_fields, pkce, query

CLIENTS = "/auth/admin/oidc/clients"
REDIRECT = "https://crm.corp.example/callback"
LOGOUT = "https://crm.corp.example/"


async def create(world: World, client_id: str = "crm", **fields: Any) -> httpx.Response:
    body = {
        "client_id": client_id,
        "description": "CRM",
        "redirect_uris": [REDIRECT],
        "post_logout_redirect_uris": [LOGOUT],
        "directories": {"default": "read"},
        **fields,
    }
    return await world.hub.post(CLIENTS, json=body, headers=admin())


async def registered(world: World, client_id: str = "crm", **fields: Any) -> str:
    made = await create(world, client_id, **fields)
    assert made.status_code == 201, made.text
    return made.json()["client_secret"]


async def authorize(world: World, client_id: str = "crm") -> tuple[httpx.Response, str]:
    verifier, challenge = pkce()
    answer = await world.hub.get(
        "/oidc/authorize",
        params={
            "client_id": client_id,
            "redirect_uri": REDIRECT,
            "response_type": "code",
            "scope": "openid profile email roles offline_access",
            "state": "s-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
    )
    if answer.status_code == 200:
        fields = form_fields(answer.text)
        fields.update({"email": "ada@corp.test", "password": "pw-123456!"})
        answer = await world.hub.post("/oidc/login", data=fields)
    return answer, verifier


async def sign_in(world: World, client_id: str = "crm") -> tuple[str, str]:
    if not await _has_user(world):
        await world.hub_user()
    answer, verifier = await authorize(world, client_id)
    assert answer.status_code == 303, answer.text
    return query(answer.headers["location"])["code"], verifier


async def _has_user(world: World) -> bool:
    from tuvl.core.auth.models import IAMUser

    async with await world.hub_session() as db:
        return (await db.exec(select(IAMUser))).first() is not None


async def redeem(
    world: World, code: str, verifier: str, secret: str, client_id: str = "crm"
) -> httpx.Response:
    return await world.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT,
            "code_verifier": verifier,
        },
        auth=(client_id, secret),
    )


async def refresh(
    world: World, refresh_token: str, secret: str, client_id: str = "crm"
) -> httpx.Response:
    return await world.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": refresh_token},
        auth=(client_id, secret),
    )


async def tokens_of(world: World, secret: str, client_id: str = "crm") -> dict[str, Any]:
    code, verifier = await sign_in(world, client_id)
    done = await redeem(world, code, verifier, secret, client_id)
    assert done.status_code == 200, done.text
    return done.json()


async def row(world: World, client_id: str = "crm") -> OIDCStoredClient:
    async with await world.hub_session() as db:
        found = await db.get(OIDCStoredClient, client_id)
        assert found is not None
        return found


async def patch(world: World, name: str = "crm", **fields: Any) -> httpx.Response:
    return await world.hub.patch(f"{CLIENTS}/{name}", json=fields, headers=admin())


async def rotate(world: World, client_id: str = "crm", **body: Any) -> httpx.Response:
    return await world.hub.post(f"{CLIENTS}/{client_id}/secret", json=body, headers=admin())


# ── Creating, and a whole sign-in ─────────────────────────────────────────────


async def test_a_registered_application_signs_people_in(world: World) -> None:
    made = await create(world)
    assert made.status_code == 201
    assert made.headers["cache-control"] == "no-store"
    body = made.json()
    secret = body["client_secret"]
    assert len(secret) >= 43
    assert body["source"] == "stored" and body["enabled"] is True and body["shadowed"] is False
    assert body["has_old_secret"] is False and body["created_at"] and body["updated_at"]

    tokens = await tokens_of(world, secret)
    assert tokens["id_token"] and tokens["refresh_token"]
    userinfo = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert userinfo.status_code == 200 and userinfo.json()["email"] == "ada@corp.test"
    again = await refresh(world, tokens["refresh_token"], secret)
    assert again.status_code == 200 and again.json()["refresh_token"] != tokens["refresh_token"]


async def test_a_wrong_secret_and_another_applications_secret_are_refused(world: World) -> None:
    secret = await registered(world)
    code, verifier = await sign_in(world)
    for wrong in ("not-the-secret", SECRET, secret + "x", secret[:-1]):
        refused = await redeem(world, code, verifier, wrong)
        assert refused.status_code == 401 and refused.json()["error"] == "invalid_client"
    # the hr file application's secret does not open crm, and crm's does not open hr
    assert (await redeem(world, code, verifier, secret, "hr")).status_code == 401
    assert (await redeem(world, code, verifier, secret)).status_code == 200


async def test_the_database_holds_no_secret(world: World) -> None:
    secret = await registered(world)
    stored_row = await row(world)
    assert stored_row.secret_hash == hashlib.sha256(secret.encode()).hexdigest()
    assert stored_row.secret_hash != secret
    dump = json.dumps(stored_row.model_dump(mode="json"))
    assert secret not in dump
    await rotate(world)
    assert secret not in json.dumps((await row(world)).model_dump(mode="json"))


async def test_the_secret_is_shown_by_create_and_rotate_only(world: World) -> None:
    secret = await registered(world)
    new = (await rotate(world)).json()["client_secret"]
    for url in (CLIENTS, f"{CLIENTS}/crm"):
        shown = await world.hub.get(url, headers=admin())
        assert secret not in shown.text and new not in shown.text
        assert "client_secret" not in shown.text and "secret_hash" not in shown.text


async def test_no_log_line_holds_a_secret(world: World, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    first = await registered(world)
    second = (await rotate(world)).json()["client_secret"]
    third = (await rotate(world, keep_old_hours=0)).json()["client_secret"]
    await tokens_of(world, third)
    await world.hub.get(CLIENTS, headers=admin())
    await patch(world, description="CRM, second")
    await redeem(world, "x", "y", first)
    for secret in (first, second, third):
        assert secret not in caplog.text
    assert "oidc.client.created" in caplog.text and "oidc.client.secret_rotated" in caplog.text
    assert "admin=admin" in caplog.text or "'admin': 'admin'" in caplog.text


async def test_every_change_is_logged_with_the_administrator_and_the_application(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    await registered(world)
    await patch(world, require_role=True)
    await rotate(world)
    await world.hub.delete(f"{CLIENTS}/crm/old-secret", headers=admin())
    await world.hub.delete(f"{CLIENTS}/crm", headers=admin())
    for event in ("created", "updated", "secret_rotated", "old_secret_ended", "deleted"):
        lines = [r.getMessage() for r in caplog.records if f"oidc.client.{event}" in r.getMessage()]
        assert len(lines) == 1, event
        assert "crm" in lines[0] and "admin" in lines[0]


# ── Rotation ──────────────────────────────────────────────────────────────────


async def test_after_a_rotation_the_old_secret_works_until_its_time(world: World) -> None:
    old = await registered(world)
    answer = await rotate(world, keep_old_hours=2)
    assert answer.status_code == 200 and answer.headers["cache-control"] == "no-store"
    new = answer.json()["client_secret"]
    assert new != old
    shown = (await world.hub.get(f"{CLIENTS}/crm", headers=admin())).json()
    assert shown["has_old_secret"] is True and shown["old_secret_expires_at"]

    await tokens_of(world, old)
    await tokens_of(world, new)

    async with await world.hub_session() as db:
        stored_row = await db.get(OIDCStoredClient, "crm")
        assert stored_row is not None
        stored_row.old_secret_expires_at = service.now() - datetime.timedelta(seconds=1)
        db.add(stored_row)
        await db.commit()
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, old)).status_code == 401
    assert (await redeem(world, code, verifier, new)).status_code == 200
    shown = (await world.hub.get(f"{CLIENTS}/crm", headers=admin())).json()
    assert shown["has_old_secret"] is False and shown["old_secret_expires_at"] is None


async def test_the_old_secret_can_be_ended_at_once(world: World) -> None:
    old = await registered(world)
    new = (await rotate(world)).json()["client_secret"]
    ended = await world.hub.delete(f"{CLIENTS}/crm/old-secret", headers=admin())
    assert ended.status_code == 204
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, old)).status_code == 401
    assert (await redeem(world, code, verifier, new)).status_code == 200
    # ending it again changes nothing
    assert (await world.hub.delete(f"{CLIENTS}/crm/old-secret", headers=admin())).status_code == 204


async def test_keeping_the_old_secret_for_no_hours_ends_it_at_once(world: World) -> None:
    old = await registered(world)
    new = (await rotate(world, keep_old_hours=0)).json()
    assert new["old_secret_expires_at"] is None
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, old)).status_code == 401
    assert (await redeem(world, code, verifier, new["client_secret"])).status_code == 200


async def test_a_second_rotation_drops_the_secret_before_the_previous_one(world: World) -> None:
    first = await registered(world)
    second = (await rotate(world)).json()["client_secret"]
    third = (await rotate(world)).json()["client_secret"]
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, first)).status_code == 401
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, second)).status_code == 200
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, third)).status_code == 200


@pytest.mark.parametrize("hours", [0, 1, 24, 168])
async def test_keep_old_hours_inside_its_bounds(world: World, hours: int) -> None:
    await registered(world)
    assert (await rotate(world, keep_old_hours=hours)).status_code == 200


@pytest.mark.parametrize("hours", [-1, 169, 1.5, "24", True, None])
async def test_keep_old_hours_outside_its_bounds(world: World, hours: Any) -> None:
    secret = await registered(world)
    refused = await rotate(world, keep_old_hours=hours)
    assert refused.status_code == 422 and "client_secret" not in refused.text
    # nothing rotated
    await tokens_of(world, secret)


async def test_rotation_takes_no_body_or_the_default_one(world: World) -> None:
    await registered(world)
    bare = await world.hub.post(f"{CLIENTS}/crm/secret", headers=admin())
    assert bare.status_code == 200
    assert (await rotate(world)).status_code == 200
    assert (await rotate(world, secret="mine")).status_code == 422
    expires = (await rotate(world)).json()["old_secret_expires_at"]
    left = datetime.datetime.fromisoformat(expires) - service.now()
    assert datetime.timedelta(hours=23) < left <= datetime.timedelta(hours=24)


# ── Switching off ─────────────────────────────────────────────────────────────


async def test_an_application_switched_off_answers_as_one_that_does_not_exist(
    world: World,
) -> None:
    secret = await registered(world)
    tokens = await tokens_of(world, secret)
    code, verifier = await sign_in(world)

    assert (await patch(world, enabled=False)).status_code == 200
    listed = {c["client_id"]: c for c in (await world.hub.get(CLIENTS, headers=admin())).json()}
    assert listed["crm"]["enabled"] is False and listed["crm"]["source"] == "stored"

    # authorize
    shown, _ = await authorize(world)
    assert shown.status_code == 400 and "not registered" in shown.text
    unknown, _ = await authorize(world, "never-made")
    assert unknown.status_code == shown.status_code and unknown.text == shown.text
    # token: a code, and a refresh token
    by_code = await redeem(world, code, verifier, secret)
    assert by_code.status_code == 401 and by_code.json()["error"] == "invalid_client"
    by_refresh = await refresh(world, tokens["refresh_token"], secret)
    assert by_refresh.status_code == 401 and by_refresh.json()["error"] == "invalid_client"
    # userinfo with a token it issued
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401 and info.json() == {"error": "invalid_token"}
    # logout with its id sends nobody back to it
    out = await world.hub.get(
        "/oidc/logout", params={"client_id": "crm", "post_logout_redirect_uri": LOGOUT}
    )
    assert out.status_code == 200 and "location" not in out.headers
    # the roles and the users endpoints
    roles = await world.hub.post("/oidc/roles", json={"roles": []}, auth=("crm", secret))
    assert roles.status_code == 401 and roles.json()["error"] == "invalid_client"
    people = await world.hub.post("/oidc/users", json={"email": "x@y.test"}, auth=("crm", secret))
    assert people.status_code == 401 and people.json()["error"] == "invalid_client"
    assert (await world.hub.get("/oidc/users/x", auth=("crm", secret))).status_code == 401


async def test_switching_it_on_again_restores_what_was_not_deleted(world: World) -> None:
    secret = await registered(world)
    tokens = await tokens_of(world, secret)
    code, verifier = await sign_in(world)
    await patch(world, enabled=False)
    await patch(world, enabled=True)
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 200
    assert (await refresh(world, tokens["refresh_token"], secret)).status_code == 200
    assert (await redeem(world, code, verifier, secret)).status_code == 200
    roles = await world.hub.post("/oidc/roles", json={"roles": []}, auth=("crm", secret))
    assert roles.status_code == 200
    people = await world.hub.post("/oidc/users", json={"email": "x@y.test"}, auth=("crm", secret))
    assert people.status_code == 403  # a stored application may not create people


async def test_an_application_created_switched_off_serves_nobody(world: World) -> None:
    secret = await registered(world, enabled=False)
    shown, _ = await authorize(world)
    assert shown.status_code == 400
    refused = await world.hub.post("/oidc/roles", json={"roles": []}, auth=("crm", secret))
    assert refused.status_code == 401


# ── Deleting ──────────────────────────────────────────────────────────────────


async def _counts(world: World, client_id: str = "crm") -> dict[str, int]:
    async with await world.hub_session() as db:
        out = {}
        for label, table in (
            ("registration", OIDCStoredClient),
            ("codes", OIDCCode),
            ("tokens", OIDCToken),
            ("app_roles", OIDCAppRole),
            ("user_roles", OIDCUserAppRole),
            ("grants", OIDCRoleGrant),
        ):
            found = await db.exec(select(table).where(col(table.client_id) == client_id))
            out[label] = len(found.all())
        return out


async def test_deleting_removes_everything_issued_to_it_or_published_by_it(world: World) -> None:
    from tuvl.core.auth import iam_service

    secret = await registered(world)
    tokens = await tokens_of(world, secret)
    await authorize(world)  # a code nobody redeems
    published = await world.hub.post(
        "/oidc/roles",
        json={"roles": [{"name": "editor"}, {"name": "viewer"}]},
        auth=("crm", secret),
    )
    assert published.status_code == 200
    async with await world.hub_session() as db:
        ada = await iam_service.get_user_by_login(db, "ada@corp.test")
        assert ada is not None
        staff, _ = await iam_service.create_role(db, name="staff")
        await service.assign_app_role(db, ada.id, "crm", "editor")
        await service.grant_to_role(db, staff.id, "crm", "viewer")
        # another application's rows stay
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])
        await service.assign_app_role(db, ada.id, "hr", "employee")
    before = await _counts(world)
    assert all(count > 0 for count in before.values()), before

    gone = await world.hub.delete(f"{CLIENTS}/crm", headers=admin())
    assert gone.status_code == 204
    assert await _counts(world) == dict.fromkeys(before, 0)
    assert (await _counts(world, "hr"))["app_roles"] == 1
    assert (await _counts(world, "hr"))["user_roles"] == 1
    assert (await world.hub.get(f"{CLIENTS}/crm", headers=admin())).status_code == 404
    assert "crm" not in [
        c["client_id"] for c in (await world.hub.get(CLIENTS, headers=admin())).json()
    ]
    shown, _ = await authorize(world)
    assert shown.status_code == 400
    assert (await refresh(world, tokens["refresh_token"], secret)).status_code == 401
    assert (await world.hub.delete(f"{CLIENTS}/crm", headers=admin())).status_code == 404

    # the same id made again starts empty: nobody holds a role of the old one
    fresh = await registered(world)
    assert fresh != secret
    assert (await refresh(world, tokens["refresh_token"], fresh)).json()["error"] == "invalid_grant"
    held = await world.hub.get(f"/auth/admin/oidc/users/{ada.id}/roles", headers=admin())
    assert held.json() == {"hr": ["employee"]}
    assert (
        await world.hub.get("/auth/admin/oidc/roles?client_id=crm", headers=admin())
    ).json() == []
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 401


async def test_a_person_an_application_made_stays_when_it_goes(world: World) -> None:
    from tuvl.core.auth import iam_service

    await registered(world)
    async with await world.hub_session() as db:
        user, _ = await iam_service.create_user(db, email="bo@corp.test", password="pw-123456!")
        user.created_by_client = "crm"
        db.add(user)
        await db.commit()
    await world.hub.delete(f"{CLIENTS}/crm", headers=admin())
    async with await world.hub_session() as db:
        kept = await iam_service.get_user_by_login(db, "bo@corp.test")
        assert kept is not None and kept.created_by_client == "crm"


# ── Files win ─────────────────────────────────────────────────────────────────


async def test_an_application_a_file_declares_is_changed_in_the_file(world: World) -> None:
    for call in (
        world.hub.patch(f"{CLIENTS}/hr", json={"description": "x"}, headers=admin()),
        world.hub.post(f"{CLIENTS}/hr/secret", json={}, headers=admin()),
        world.hub.delete(f"{CLIENTS}/hr/old-secret", headers=admin()),
        world.hub.delete(f"{CLIENTS}/hr", headers=admin()),
    ):
        refused = await call
        assert refused.status_code == 409 and "defined by a file" in refused.json()["detail"]
    assert (await create(world, "hr")).status_code == 409
    # the file application is untouched
    assert (await world.hub.get(f"{CLIENTS}/hr", headers=admin())).json()["source"] == "file"
    assert (
        await world.hub.post(
            "/oidc/token",
            data={"grant_type": "authorization_code", "code": "x"},
            auth=("hr", SECRET),
        )
    ).json()["error"] == "invalid_grant"


async def test_a_stored_application_with_a_files_id_is_not_served(world: World) -> None:
    async with await world.hub_session() as db:
        db.add(
            OIDCStoredClient(
                client_id="hr",
                redirect_uris=["https://elsewhere.corp.example/cb"],
                secret_hash=hashlib.sha256(b"stored-secret").hexdigest(),
                created_by="admin",
                updated_by="admin",
            )
        )
        await db.commit()
    listed = [
        c for c in (await world.hub.get(CLIENTS, headers=admin())).json() if c["client_id"] == "hr"
    ]
    assert [(c["source"], c["shadowed"]) for c in listed] == [("file", False), ("stored", True)]
    await world.hub_user()
    code, verifier = await world.sign_in()
    assert (await world.exchange(code, verifier)).status_code == 200
    code, verifier = await world.sign_in()
    stolen = await world.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "https://hr.test/auth/oauth/central/callback",
            "code_verifier": verifier,
        },
        auth=("hr", "stored-secret"),
    )
    assert stolen.status_code == 401
    # its redirect address does not open a sign-in either
    asked, _ = await authorize(world, "hr")
    assert asked.status_code == 400


async def test_a_stored_application_registered_before_a_file_names_its_id(world: World) -> None:
    secret = await registered(world)
    register_client_from_dict(
        client_doc("crm", client_secret="file-secret-0123456789abcdef", redirect_uris=[REDIRECT])
    )
    listed = [
        c for c in (await world.hub.get(CLIENTS, headers=admin())).json() if c["client_id"] == "crm"
    ]
    assert [(c["source"], c["shadowed"]) for c in listed] == [("file", False), ("stored", True)]
    code, verifier = await sign_in(world)
    assert (await redeem(world, code, verifier, secret)).status_code == 401


# ── Who may ───────────────────────────────────────────────────────────────────

_ROUTES = [
    ("GET", CLIENTS, None),
    ("POST", CLIENTS, {"client_id": "crm", "redirect_uris": [REDIRECT]}),
    ("GET", f"{CLIENTS}/hr", None),
    ("PATCH", f"{CLIENTS}/hr", {"description": "x"}),
    ("POST", f"{CLIENTS}/hr/secret", {}),
    ("DELETE", f"{CLIENTS}/hr/old-secret", None),
    ("DELETE", f"{CLIENTS}/hr", None),
]


@pytest.mark.parametrize(("method", "url", "body"), _ROUTES)
async def test_only_an_administrator_may(
    world: World, method: str, url: str, body: dict[str, Any] | None
) -> None:
    from tuvl.core.auth.token import mint_token

    plain = {"Authorization": f"Bearer {mint_token('bob', [], ['hr:read'], ttl_seconds=60)}"}
    refused = await world.hub.request(method, url, json=body, headers=plain)
    assert refused.status_code == 403
    anonymous = await world.hub.request(method, url, json=body)
    assert anonymous.status_code == 401
    assert "crm" not in [
        c["client_id"] for c in (await world.hub.get(CLIENTS, headers=admin())).json()
    ]


# ── What is accepted ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "fields",
    [
        {"redirect_uris": ["http://crm.corp.example/callback"]},
        {"redirect_uris": [f"{REDIRECT}#frag"]},
        {"redirect_uris": ["https://${CRM_HOST}/callback"]},
        {"redirect_uris": []},
        {"redirect_uris": ["https://crm.corp.example/a b"]},
        {"post_logout_redirect_uris": ["http://crm.corp.example/"]},
        {"post_logout_redirect_uris": ["https://${CRM_HOST}/"]},
        {"sign_in_page": "https://crm.corp.example/in?x=1"},
        {"sign_in_page": "https://${CRM_HOST}/in"},
        {"description": "${CRM_NAME}"},
        {"id_token_alg": "HS256"},
        {"require_role": "yes"},
        {"refresh_tokens": 1},
        {"enabled": "false"},
        {"client_id": "Not Valid"},
        {"client_id": "1crm"},
        {"client_secret": "chosen-by-the-caller-0123456789"},
        {"directory": {"create_users": True}},
        {"unheard_of": True},
    ],
)
async def test_what_a_file_would_refuse_is_refused(world: World, fields: dict[str, Any]) -> None:
    refused = await create(world, **fields)
    assert refused.status_code == 422, refused.text
    assert "chosen-by-the-caller" not in refused.text
    assert [c["client_id"] for c in (await world.hub.get(CLIENTS, headers=admin())).json()] == [
        "hr"
    ]


async def test_the_sentences_are_the_ones_a_file_gets(world: World) -> None:
    document = client_doc("crm", redirect_uris=["http://crm.corp.example/callback"])
    document["spec"]["client_secret"] = SECRET
    file_says = client_problems(document)
    refused = await create(world, redirect_uris=["http://crm.corp.example/callback"])
    assert file_says and refused.json()["detail"] == file_says
    unknown = await create(world, unheard_of=1)
    assert unknown.json()["detail"] == ["unknown field(s): unheard_of"]


async def test_http_is_for_localhost_only(world: World) -> None:
    ok = await create(world, redirect_uris=["http://localhost:3000/callback"])
    assert ok.status_code == 201


async def test_an_id_that_exists_is_refused(world: World) -> None:
    await registered(world)
    assert (await create(world)).status_code == 409
    assert (await create(world, "hr")).status_code == 409


async def test_a_change_is_checked_as_a_whole(world: World) -> None:
    secret = await registered(world)
    changed = await patch(world, description="CRM two", require_role=True, refresh_tokens=False)
    assert changed.status_code == 200
    body = changed.json()
    assert body["description"] == "CRM two" and body["require_role"] is True
    assert body["refresh_tokens"] is False and body["redirect_uris"] == [REDIRECT]
    tokens = await tokens_of_without_role(world, secret)
    assert "refresh_token" not in tokens

    for bad in (
        {"redirect_uris": []},
        {"redirect_uris": ["http://crm.corp.example/x"]},
        {"client_id": "other"},
        {"client_secret": "chosen-by-the-caller-0123456789"},
        {"description": "${X}"},
        {},
        {"enabled": None},
    ):
        refused = await patch(world, **bad)
        assert refused.status_code == 422, bad
    kept = (await world.hub.get(f"{CLIENTS}/crm", headers=admin())).json()
    assert kept["redirect_uris"] == [REDIRECT] and kept["description"] == "CRM two"
    assert (await patch(world, "never-made", enabled=False)).status_code == 404

    cleared = await patch(world, sign_in_page="https://crm.corp.example/sign-in")
    assert cleared.json()["sign_in_page"] == "https://crm.corp.example/sign-in"
    assert (await patch(world, sign_in_page=None)).json()["sign_in_page"] is None
    assert (await row(world)).updated_by == "admin"


async def tokens_of_without_role(world: World, secret: str) -> dict[str, Any]:
    """With ``require_role`` on and no role held, the application gets no code: an administrator gives
    one first."""
    from tuvl.core.auth import iam_service

    await world.hub_user()
    await world.hub.post("/oidc/roles", json={"roles": [{"name": "all"}]}, auth=("crm", secret))
    async with await world.hub_session() as db:
        ada = await iam_service.get_user_by_login(db, "ada@corp.test")
        assert ada is not None
        await service.assign_app_role(db, ada.id, "crm", "all")
    return await tokens_of(world, secret)


# ── The resolver ──────────────────────────────────────────────────────────────


async def test_the_resolver_prefers_a_file_and_reads_the_database_each_time(world: World) -> None:
    async with await world.hub_session() as db:
        assert (await stored_clients.find_client(db, "hr")) is CLIENT_REGISTRY["hr"]
        assert await stored_clients.find_client(db, "crm") is None
        assert await stored_clients.find_client(db, "NOT VALID") is None
    await registered(world)
    async with await world.hub_session() as db:
        found = await stored_clients.find_client(db, "crm")
        assert found is not None and found.stored and found.secret == ""
    await patch(world, enabled=False)
    async with await world.hub_session() as db:
        assert await stored_clients.find_client(db, "crm") is None


def test_both_kinds_of_application_check_a_secret_the_same_way() -> None:
    kind = {
        "redirect_uris": ("https://a.corp.example/cb",),
        "post_logout_redirect_uris": (),
        "id_token_alg": "RS256",
        "refresh_tokens": True,
    }
    file = OIDCClient("hr", "file-secret-0123456789", **kind)  # type: ignore[arg-type]
    assert file.secret_matches("file-secret-0123456789") and not file.secret_matches("other")
    until = service.now() + datetime.timedelta(hours=1)
    digest = lambda v: hashlib.sha256(v.encode()).hexdigest()  # noqa: E731
    stored = OIDCClient(
        "crm",
        "",
        **kind,  # type: ignore[arg-type]
        stored=True,
        secret_hash=digest("new"),
        old_secret_hash=digest("old"),
        old_secret_expires_at=until,
    )
    assert stored.secret_matches("new") and stored.secret_matches("old")
    assert not stored.secret_matches("") and not stored.secret_matches("other")
    expired = OIDCClient(
        "crm",
        "",
        **kind,  # type: ignore[arg-type]
        stored=True,
        secret_hash=digest("new"),
        old_secret_hash=digest("old"),
        old_secret_expires_at=service.now() - datetime.timedelta(seconds=1),
    )
    assert expired.secret_matches("new") and not expired.secret_matches("old")
    none_yet = OIDCClient("crm", "", **kind, stored=True, secret_hash=digest("new"))  # type: ignore[arg-type]
    assert not none_yet.secret_matches("") and none_yet.secret_matches("new")
    no_hash = OIDCClient("crm", "", **kind, stored=True)  # type: ignore[arg-type]
    assert not no_hash.secret_matches("")


async def test_the_listing_keeps_what_it_always_had(world: World) -> None:
    await registered(world)
    listed = {c["client_id"]: c for c in (await world.hub.get(CLIENTS, headers=admin())).json()}
    for entry in listed.values():
        assert {
            "client_id",
            "description",
            "redirect_uris",
            "id_token_alg",
            "roles",
            "people",
            "require_role",
            "sign_in_page",
            "directory",
            "source",
            "enabled",
            "shadowed",
            "created_at",
            "updated_at",
            "has_old_secret",
            "old_secret_expires_at",
        } <= set(entry)
    assert listed["hr"]["source"] == "file" and listed["hr"]["created_at"] is None
    assert listed["crm"]["source"] == "stored" and listed["crm"]["directory"] is None


async def test_the_stored_copy_of_a_files_application_can_be_removed(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    await world.hub_user()
    code, verifier = await world.sign_in()
    tokens = (await world.exchange(code, verifier)).json()
    published = await world.hub.post(
        "/oidc/roles", json={"roles": [{"name": "employee"}]}, auth=("hr", SECRET)
    )
    assert published.status_code == 200
    async with await world.hub_session() as db:
        db.add(
            OIDCStoredClient(
                client_id="hr",
                redirect_uris=["https://elsewhere.corp.example/cb"],
                secret_hash=hashlib.sha256(b"stored-secret").hexdigest(),
                created_by="admin",
                updated_by="admin",
            )
        )
        await db.commit()
    before = await _counts(world, "hr")

    gone = await world.hub.delete(f"{CLIENTS}/hr", headers=admin())
    assert gone.status_code == 204
    async with await world.hub_session() as db:
        assert await db.get(OIDCStoredClient, "hr") is None
    after = await _counts(world, "hr")
    assert after == {**before, "registration": 0}
    assert after["tokens"] > 0 and after["app_roles"] == 1
    listed = [
        c for c in (await world.hub.get(CLIENTS, headers=admin())).json() if c["client_id"] == "hr"
    ]
    assert [(c["source"], c["shadowed"]) for c in listed] == [("file", False)]
    info = await world.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.status_code == 200
    code, verifier = await world.sign_in()
    assert (await world.exchange(code, verifier)).status_code == 200
    assert (await world.hub.delete(f"{CLIENTS}/hr", headers=admin())).status_code == 409
    lines = [r.getMessage() for r in caplog.records if "oidc.client.deleted" in r.getMessage()]
    assert len(lines) == 1 and "'shadowed': True" in lines[0]
