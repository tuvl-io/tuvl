"""Directories of people, and what each application may do with each: signing in, reading, creating."""

from __future__ import annotations

import logging
from typing import Any

import httpx
import jwt
import pytest
from sqlmodel import select

from tuvl.core.auth import iam_service
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.models import OIDCClientDirectory, OIDCStoredClient

from .conftest import CALLBACK, SECRET, Delivery, World, admin, client_doc, form_fields, pkce, query

DIRS = "/auth/admin/directories"
CLIENTS = "/auth/admin/oidc/clients"
HR = ("hr", SECRET)
STAFF_PASSWORD = "staff-pw-123456!"


async def add_directory(world: World, directory_id: str = "staff", name: str = "Staff") -> Any:
    return await world.hub.post(DIRS, json={"id": directory_id, "name": name}, headers=admin())


async def add_person(
    world: World,
    email: str = "sam@corp.test",
    directory: str = "staff",
    password: str = STAFF_PASSWORD,
) -> dict[str, Any]:
    made = await world.hub.post(
        "/auth/admin/users",
        json={"email": email, "password": password, "directory": directory},
        headers=admin(),
    )
    assert made.status_code == 201, made.text
    return made.json()


async def attempt(
    world: World,
    client_id: str = "hr",
    *,
    email: str = "sam@corp.test",
    password: str = STAFF_PASSWORD,
    **params: str,
) -> tuple[httpx.Response, str]:
    """Authorize and sign in; the last answer, and the PKCE verifier."""
    verifier, challenge = pkce()
    asked = {
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "response_type": "code",
        "scope": "openid profile email roles",
        "state": "s-1",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        **params,
    }
    answer = await world.hub.get("/oidc/authorize", params=asked)
    if answer.status_code == 200 and "csrf" in answer.text:
        fields = form_fields(answer.text)
        fields.update({"email": email, "password": password})
        answer = await world.hub.post("/oidc/login", data=fields)
    return answer, verifier


def code_of(answer: httpx.Response) -> str:
    assert answer.status_code == 303, answer.text
    return query(answer.headers["location"])["code"]


async def exchange(world: World, answer: httpx.Response, verifier: str) -> httpx.Response:
    return await world.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code_of(answer),
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
        },
        auth=HR,
    )


async def grant(world: World, directory: str, access: str, client_id: str = "hr") -> httpx.Response:
    return await world.hub.put(
        f"{CLIENTS}/{client_id}/directories/{directory}", json={"access": access}, headers=admin()
    )


def refused(answer: httpx.Response) -> bool:
    """The page or redirect a person with no access gets: no code anywhere in it."""
    location = answer.headers.get("location", "")
    return "code=" not in location and (answer.status_code == 403 or "error=" in location)


@pytest.fixture
async def hub(world: World) -> World:
    return world


# ── The directories ───────────────────────────────────────────────────────────


async def test_the_built_in_directory_is_there_and_holds_everyone(hub: World) -> None:
    await hub.hub_user()
    listed = (await hub.hub.get(DIRS, headers=admin())).json()
    assert [d["id"] for d in listed] == ["default"]
    assert listed[0]["built_in"] is True and listed[0]["people"] == 1 and listed[0]["created_at"]
    one = await hub.hub.get(f"{DIRS}/default", headers=admin())
    assert one.status_code == 200 and one.json()["name"] == "Default"
    person = (await hub.hub.get("/auth/admin/users", headers=admin())).json()[0]
    assert person["directory"] == "default"


async def test_directories_are_added_renamed_and_removed(hub: World) -> None:
    made = await hub.hub.post(
        DIRS, json={"id": "staff", "name": "Staff", "description": "Employees"}, headers=admin()
    )
    assert made.status_code == 201
    assert made.json() | {"created_at": None} == {
        "id": "staff",
        "name": "Staff",
        "description": "Employees",
        "built_in": False,
        "people": 0,
        "created_at": None,
    }
    assert (await add_directory(hub)).status_code == 409
    assert (await add_directory(hub, "default")).status_code == 409
    changed = await hub.hub.patch(f"{DIRS}/staff", json={"name": "Employees"}, headers=admin())
    assert changed.status_code == 200 and changed.json()["name"] == "Employees"
    assert changed.json()["description"] == "Employees"
    gone = await hub.hub.delete(f"{DIRS}/staff", headers=admin())
    assert gone.status_code == 204
    assert (await hub.hub.get(f"{DIRS}/staff", headers=admin())).status_code == 404
    assert (await hub.hub.delete(f"{DIRS}/staff", headers=admin())).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"id": "Staff", "name": "x"},
        {"id": "1staff", "name": "x"},
        {"id": "staff", "name": "  "},
        {"id": "staff", "name": "a\nb"},
        {"id": "staff", "name": "x", "unheard_of": 1},
    ],
)
async def test_a_directory_must_be_well_formed(hub: World, body: dict[str, Any]) -> None:
    refused_ = await hub.hub.post(DIRS, json=body, headers=admin())
    assert refused_.status_code == 422 and isinstance(refused_.json()["detail"], list)


async def test_a_directory_keeps_its_id_and_the_built_in_one_stays(hub: World) -> None:
    await add_directory(hub)
    for body in ({"id": "other"}, {}):
        assert (await hub.hub.patch(f"{DIRS}/staff", json=body, headers=admin())).status_code == 422
    assert (await hub.hub.delete(f"{DIRS}/default", headers=admin())).status_code == 409
    assert (
        await hub.hub.patch(f"{DIRS}/nope", json={"name": "x"}, headers=admin())
    ).status_code == 404


async def test_a_directory_with_people_is_not_removed(hub: World) -> None:
    await add_directory(hub)
    person = await add_person(hub)
    held = await hub.hub.delete(f"{DIRS}/staff", headers=admin())
    assert held.status_code == 409 and "people" in held.json()["detail"]
    assert (await hub.hub.get(f"{DIRS}/staff", headers=admin())).json()["people"] == 1
    moved = await hub.hub.patch(
        f"/auth/admin/users/{person['id']}", json={"directory": "default"}, headers=admin()
    )
    assert moved.status_code == 200 and moved.json()["directory"] == "default"
    assert (await hub.hub.delete(f"{DIRS}/staff", headers=admin())).status_code == 204


async def test_removing_a_directory_removes_the_access_to_it(hub: World) -> None:
    await add_directory(hub)
    assert (await grant(hub, "staff", "read")).status_code == 200
    stored = await hub.hub.post(
        CLIENTS,
        json={
            "client_id": "crm",
            "redirect_uris": [CALLBACK],
            "directories": {"staff": "write", "default": "read"},
        },
        headers=admin(),
    )
    assert stored.status_code == 201
    await hub.hub.delete(f"{DIRS}/staff", headers=admin())
    async with await hub.hub_session() as db:
        rows = (await db.exec(select(OIDCClientDirectory))).all()
    assert [(r.client_id, r.directory) for r in rows] == [("crm", "default")]


_ROUTES = [
    ("GET", DIRS, None),
    ("GET", f"{DIRS}/default", None),
    ("POST", DIRS, {"id": "staff", "name": "Staff"}),
    ("PATCH", f"{DIRS}/default", {"name": "x"}),
    ("DELETE", f"{DIRS}/staff", None),
    ("PUT", f"{CLIENTS}/hr/directories/staff", {"access": "read"}),
    ("DELETE", f"{CLIENTS}/hr/directories/staff", None),
]


@pytest.mark.parametrize(("method", "url", "body"), _ROUTES)
async def test_only_an_administrator_may_use_the_directory_routes(
    hub: World, method: str, url: str, body: dict[str, Any] | None
) -> None:
    from tuvl.core.auth.token import mint_token

    plain = {"Authorization": f"Bearer {mint_token('bob', [], ['hr:read'], ttl_seconds=60)}"}
    assert (await hub.hub.request(method, url, json=body, headers=plain)).status_code == 403
    assert (await hub.hub.request(method, url, json=body)).status_code == 401


# ── The people ────────────────────────────────────────────────────────────────


async def test_a_person_is_made_listed_and_moved_by_directory(hub: World) -> None:
    await add_directory(hub)
    await hub.hub_user()
    sam = await add_person(hub)
    assert sam["directory"] == "staff"
    only = (
        await hub.hub.get("/auth/admin/users", params={"directory": "staff"}, headers=admin())
    ).json()
    assert [u["email"] for u in only] == ["sam@corp.test"]
    paged = await hub.hub.get(
        "/auth/admin/users", params={"directory": "default", "limit": 5}, headers=admin()
    )
    assert [u["email"] for u in paged.json()] == ["ada@corp.test"]
    assert paged.headers["x-total-count"] == "1"
    unknown = await hub.hub.post(
        "/auth/admin/users",
        json={"email": "x@corp.test", "password": STAFF_PASSWORD, "directory": "nope"},
        headers=admin(),
    )
    assert unknown.status_code == 422
    moved = await hub.hub.patch(
        f"/auth/admin/users/{sam['id']}", json={"directory": "nope"}, headers=admin()
    )
    assert moved.status_code == 422
    # an address stays unique across directories
    again = await hub.hub.post(
        "/auth/admin/users",
        json={"email": "sam@corp.test", "password": STAFF_PASSWORD, "directory": "default"},
        headers=admin(),
    )
    assert again.status_code == 409


# ── Signing in ────────────────────────────────────────────────────────────────


async def test_a_person_of_a_directory_the_application_cannot_reach_gets_no_code(
    hub: World,
) -> None:
    await add_directory(hub)
    await add_person(hub)
    answer, _ = await attempt(hub)
    assert refused(answer) and "code=" not in answer.text
    assert "no access" in answer.text.lower()

    assert (await grant(hub, "staff", "read")).status_code == 200
    answer, verifier = await attempt(hub)
    assert (await exchange(hub, answer, verifier)).status_code == 200


async def test_the_other_ways_to_a_code_ask_too(hub: World) -> None:
    await add_directory(hub)
    await add_person(hub)
    await grant(hub, "staff", "read")
    answer, verifier = await attempt(hub)
    assert (
        await exchange(hub, answer, verifier)
    ).status_code == 200  # a single sign-on session now
    await hub.hub.delete(f"{CLIENTS}/hr/directories/staff", headers=admin())

    # the session the browser holds answers: still no code
    answer, _ = await attempt(hub)
    assert refused(answer)
    # prompt=none is an error answer
    silent, _ = await attempt(hub, prompt="none")
    assert silent.status_code == 303
    assert query(silent.headers["location"])["error"] == "access_denied"
    assert "code" not in query(silent.headers["location"])


async def test_the_applications_own_sign_in_page_is_told(hub: World) -> None:
    page = "https://hr.test/sign-in"
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(sign_in_page=page))
    await add_directory(hub)
    await add_person(hub)
    asked, _ = await attempt(hub)
    assert asked.status_code == 303 and asked.headers["location"].startswith(page)
    fields = {
        k: v
        for k, v in query(asked.headers["location"]).items()
        if k
        in (
            "client_id",
            "redirect_uri",
            "response_type",
            "scope",
            "state",
            "code_challenge",
            "code_challenge_method",
        )
    }
    fields.update({"email": "sam@corp.test", "password": STAFF_PASSWORD})
    posted = await hub.hub.post("/oidc/login", data=fields, headers={"Origin": "https://hr.test"})
    told = query(posted.headers["location"])
    assert told["error"] == "no_access" and "code" not in told


async def test_a_refresh_asks_again(hub: World) -> None:
    await add_directory(hub)
    sam = await add_person(hub)
    await grant(hub, "staff", "read")
    answer, verifier = await attempt(hub, scope="openid profile offline_access")
    tokens = (await exchange(hub, answer, verifier)).json()

    def refresh(token: str) -> Any:
        return hub.hub.post(
            "/oidc/token",
            data={"grant_type": "refresh_token", "refresh_token": token},
            auth=HR,
        )

    ok = await refresh(tokens["refresh_token"])
    assert ok.status_code == 200
    # the person moves to a directory hr cannot reach: the next refresh is refused
    await add_directory(hub, "partners", "Partners")
    moved = await hub.hub.patch(
        f"/auth/admin/users/{sam['id']}", json={"directory": "partners"}, headers=admin()
    )
    assert moved.status_code == 200
    gone = await refresh(ok.json()["refresh_token"])
    assert gone.status_code == 400 and gone.json()["error"] == "invalid_grant"
    info = await hub.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {ok.json()['access_token']}"}
    )
    assert info.status_code == 401


async def test_moving_a_person_keeps_their_sessions_where_access_remains(hub: World) -> None:
    await add_directory(hub)
    await add_directory(hub, "partners", "Partners")
    sam = await add_person(hub)
    await grant(hub, "staff", "read")
    await grant(hub, "partners", "read")
    answer, verifier = await attempt(hub, scope="openid offline_access")
    tokens = (await exchange(hub, answer, verifier)).json()
    await hub.hub.patch(
        f"/auth/admin/users/{sam['id']}", json={"directory": "partners"}, headers=admin()
    )
    kept = await hub.hub.post(
        "/oidc/token",
        data={"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]},
        auth=HR,
    )
    assert kept.status_code == 200
    again, _ = await attempt(hub)
    assert again.status_code == 303 and "code" in query(again.headers["location"])


async def test_the_id_token_and_userinfo_carry_the_directory_with_profile(hub: World) -> None:
    await add_directory(hub)
    await add_person(hub)
    await grant(hub, "staff", "read")
    answer, verifier = await attempt(hub)
    tokens = (await exchange(hub, answer, verifier)).json()
    claims = jwt.decode(tokens["id_token"], options={"verify_signature": False})
    assert claims["directory"] == "staff"
    info = await hub.hub.get(
        "/oidc/userinfo", headers={"Authorization": f"Bearer {tokens['access_token']}"}
    )
    assert info.json()["directory"] == "staff"
    answer, verifier = await attempt(hub, scope="openid email")
    bare = (await exchange(hub, answer, verifier)).json()
    assert "directory" not in jwt.decode(bare["id_token"], options={"verify_signature": False})
    assert (
        "directory"
        in (await hub.hub.get("/.well-known/openid-configuration")).json()["claims_supported"]
    )


async def test_require_role_is_still_asked_with_access(hub: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(require_role=True))
    await add_directory(hub)
    await add_person(hub)
    await grant(hub, "staff", "write")
    answer, _ = await attempt(hub)
    assert refused(answer)


# ── A file application, and a stored one ──────────────────────────────────────


async def test_a_file_application_gets_its_entry_from_its_file(hub: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc())
    register_client_from_dict(
        client_doc(
            "pay",
            client_secret="pay-secret-0123456789abcdef",
            directory={"create_users": True, "roles": ["clerk"], "max_invitations_per_hour": 7},
        )
    )
    listed = {c["client_id"]: c for c in (await hub.hub.get(CLIENTS, headers=admin())).json()}
    assert listed["hr"]["directories"] == [
        {"directory": "default", "access": "read", "source": "file"}
    ]
    assert listed["pay"]["directories"] == [
        {"directory": "default", "access": "write", "source": "file"}
    ]
    assert listed["pay"]["assignable_roles"] == ["clerk"]
    assert (
        listed["pay"]["max_invitations_per_hour"] == 7
        and listed["hr"]["max_invitations_per_hour"] == 60
    )
    for call in (
        grant(hub, "default", "read", "pay"),
        hub.hub.delete(f"{CLIENTS}/pay/directories/default", headers=admin()),
    ):
        answer = await call
        assert answer.status_code == 409 and "file" in answer.json()["detail"]

    await add_directory(hub)
    done = await grant(hub, "staff", "write", "pay")
    assert done.status_code == 200
    assert done.json()["directories"] == [
        {"directory": "default", "access": "write", "source": "file"},
        {"directory": "staff", "access": "write", "source": "stored"},
    ]
    gone = await hub.hub.delete(f"{CLIENTS}/pay/directories/staff", headers=admin())
    assert [e["directory"] for e in gone.json()["directories"]] == ["default"]


async def test_the_access_routes_check_what_they_are_given(hub: World) -> None:
    await add_directory(hub)
    assert (await grant(hub, "nope", "read")).status_code == 404
    assert (await grant(hub, "staff", "read", "never-made")).status_code == 404
    assert (await grant(hub, "staff", "admin")).status_code == 422
    assert (
        await hub.hub.put(
            f"{CLIENTS}/hr/directories/staff", json={"access": "read", "x": 1}, headers=admin()
        )
    ).status_code == 422
    assert (
        await hub.hub.delete(f"{CLIENTS}/hr/directories/nope", headers=admin())
    ).status_code == 404
    # taking away an entry that is not there answers with the application
    assert (
        await hub.hub.delete(f"{CLIENTS}/hr/directories/staff", headers=admin())
    ).status_code == 200


async def test_a_stored_application_has_only_the_entries_set_for_it(hub: World) -> None:
    await add_directory(hub)
    await add_person(hub)
    made = await hub.hub.post(
        CLIENTS,
        json={"client_id": "crm", "redirect_uris": [CALLBACK]},
        headers=admin(),
    )
    secret = made.json()["client_secret"]
    assert made.json()["directories"] == []
    answer, _ = await attempt(hub, "crm")
    assert refused(answer)

    set_ = await hub.hub.put(
        f"{CLIENTS}/crm/directories/staff", json={"access": "read"}, headers=admin()
    )
    assert set_.json()["directories"] == [
        {"directory": "staff", "access": "read", "source": "stored"}
    ]
    answer, verifier = await attempt(hub, "crm")
    done = await hub.hub.post(
        "/oidc/token",
        data={
            "grant_type": "authorization_code",
            "code": code_of(answer),
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
        },
        auth=("crm", secret),
    )
    assert done.status_code == 200
    # a stored application's entry for default is its own to set
    assert (
        await hub.hub.put(
            f"{CLIENTS}/crm/directories/default", json={"access": "read"}, headers=admin()
        )
    ).status_code == 200


async def test_deleting_a_stored_application_removes_its_access_but_not_a_files(hub: World) -> None:
    await add_directory(hub)
    await hub.hub.post(
        CLIENTS,
        json={"client_id": "crm", "redirect_uris": [CALLBACK], "directories": {"staff": "read"}},
        headers=admin(),
    )
    await grant(hub, "staff", "read")  # hr is a file
    await hub.hub.delete(f"{CLIENTS}/crm", headers=admin())
    async with await hub.hub_session() as db:
        rows = (await db.exec(select(OIDCClientDirectory))).all()
    assert [(r.client_id, r.directory) for r in rows] == [("hr", "staff")]
    # the stored copy a file shadows goes alone: what the file's application was given stays
    async with await hub.hub_session() as db:
        db.add(
            OIDCStoredClient(
                client_id="hr",
                redirect_uris=["https://x.corp.example/cb"],
                secret_hash="0" * 64,
                created_by="admin",
                updated_by="admin",
            )
        )
        await db.commit()
    assert (await hub.hub.delete(f"{CLIENTS}/hr", headers=admin())).status_code == 204
    async with await hub.hub_session() as db:
        rows = (await db.exec(select(OIDCClientDirectory))).all()
    assert [(r.client_id, r.directory) for r in rows] == [("hr", "staff")]


async def test_a_stored_application_takes_roles_and_a_limit(hub: World) -> None:
    made = await hub.hub.post(
        CLIENTS,
        json={
            "client_id": "crm",
            "redirect_uris": [CALLBACK],
            "assignable_roles": ["editor", "viewer"],
            "max_invitations_per_hour": 5,
        },
        headers=admin(),
    )
    assert made.status_code == 201
    assert made.json()["assignable_roles"] == ["editor", "viewer"]
    assert made.json()["max_invitations_per_hour"] == 5 and made.json()["directory"] is None
    changed = await hub.hub.patch(
        f"{CLIENTS}/crm",
        json={"assignable_roles": ["editor"], "max_invitations_per_hour": 9},
        headers=admin(),
    )
    assert changed.json()["assignable_roles"] == ["editor"]
    assert changed.json()["max_invitations_per_hour"] == 9
    for bad in (
        {"assignable_roles": ["a b"]},
        {"assignable_roles": ["editor", "editor"]},
        {"max_invitations_per_hour": 0},
        {"max_invitations_per_hour": 100000},
        {"max_invitations_per_hour": "5"},
    ):
        assert (await hub.hub.patch(f"{CLIENTS}/crm", json=bad, headers=admin())).status_code == 422
    unknown = await hub.hub.post(
        CLIENTS,
        json={"client_id": "wiki", "redirect_uris": [CALLBACK], "directories": {"nope": "read"}},
        headers=admin(),
    )
    assert unknown.status_code == 422 and "nope" in unknown.json()["detail"][0]
    assert (
        await hub.hub.post(
            CLIENTS,
            json={
                "client_id": "wiki",
                "redirect_uris": [CALLBACK],
                "directories": {"default": "all"},
            },
            headers=admin(),
        )
    ).status_code == 422


# ── What an application does with people ──────────────────────────────────────


@pytest.fixture
async def writer(world: World, delivery: Delivery) -> World:
    """``hr`` may create people in ``default`` (its file) and give ``employee``; ``staff`` exists."""
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(directory={"create_users": True, "roles": ["employee"]}))
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}, {"name": "manager"}])
    await add_directory(world)
    return world


NEW = {"email": "mira@customer.test", "first_name": "Mira"}


async def make(world: World, **body: Any) -> httpx.Response:
    return await world.hub.post("/oidc/users", json={**NEW, **body}, auth=HR)


async def test_create_needs_write_on_the_directory(writer: World) -> None:
    done = await make(writer)
    assert done.status_code == 201
    async with await writer.hub_session() as db:
        mira = await iam_service.get_user_by_login(db, "mira@customer.test")
        assert mira is not None and mira.directory == "default"
    # another directory it cannot write to
    none = await make(writer, email="b@customer.test", directory="staff")
    assert none.status_code == 403
    await grant(writer, "staff", "read")
    assert (await make(writer, email="b@customer.test", directory="staff")).status_code == 403
    assert (await make(writer, email="b@customer.test", directory="nope")).status_code == 403
    # several writable: it must say which
    await grant(writer, "staff", "write")
    several = await make(writer, email="b@customer.test")
    assert several.status_code == 422 and "directory" in several.json()["error_description"]
    named = await make(writer, email="b@customer.test", directory="staff")
    assert named.status_code == 201
    async with await writer.hub_session() as db:
        b = await iam_service.get_user_by_login(db, "b@customer.test")
        assert b is not None and b.directory == "staff"


async def test_the_only_writable_directory_is_the_default_one(writer: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc("pay", client_secret="pay-secret-0123456789abcdef"))
    await grant(writer, "staff", "write", "pay")
    done = await writer.hub.post(
        "/oidc/users", json=NEW, auth=("pay", "pay-secret-0123456789abcdef")
    )
    assert done.status_code == 201
    async with await writer.hub_session() as db:
        mira = await iam_service.get_user_by_login(db, "mira@customer.test")
        assert mira is not None and mira.directory == "staff"


async def test_a_read_only_application_creates_nobody(writer: World) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(directory={"roles": ["employee"]}))
    made = await make(writer)
    assert made.status_code == 403
    assert "may not create" in made.json()["error_description"]


async def test_reading_inviting_and_removing_follow_the_access(writer: World) -> None:
    await grant(writer, "staff", "write")
    made = await make(writer, directory="staff")
    assert made.status_code == 201
    person = made.json()["id"]
    assert (await writer.hub.get(f"/oidc/users/{person}", auth=HR)).status_code == 200
    # read: still visible, and roles can be given, but no invitation and no removal
    await grant(writer, "staff", "read")
    assert (await writer.hub.get(f"/oidc/users/{person}", auth=HR)).status_code == 200
    assert (
        await writer.hub.put(f"/oidc/users/{person}/roles/employee", auth=HR)
    ).status_code == 204
    assert (
        await writer.hub.post(f"/oidc/users/{person}/invite", json={}, auth=HR)
    ).status_code == 403
    assert (await writer.hub.delete(f"/oidc/users/{person}", auth=HR)).status_code == 403
    # no access: the person does not exist for it
    await writer.hub.delete(f"{CLIENTS}/hr/directories/staff", headers=admin())
    for call in (
        writer.hub.get(f"/oidc/users/{person}", auth=HR),
        writer.hub.post(f"/oidc/users/{person}/invite", json={}, auth=HR),
        writer.hub.delete(f"/oidc/users/{person}", auth=HR),
        writer.hub.put(f"/oidc/users/{person}/roles/employee", auth=HR),
        writer.hub.delete(f"/oidc/users/{person}/roles/employee", auth=HR),
    ):
        answer = await call
        assert answer.status_code == 404, answer.text
    # write again: a person it made who has not signed in is removed
    await grant(writer, "staff", "write")
    assert (await writer.hub.delete(f"/oidc/users/{person}", auth=HR)).status_code == 204


async def test_a_person_who_has_signed_in_is_not_removed_by_an_application(writer: World) -> None:
    await grant(writer, "staff", "write")
    person = (await make(writer, directory="staff")).json()["id"]
    async with await writer.hub_session() as db:
        user = await iam_service.get_user_by_login(db, "mira@customer.test")
        assert user is not None
        await iam_service.update_user(db, user.id, password="a-new-password-1")
    assert (await writer.hub.delete(f"/oidc/users/{person}", auth=HR)).status_code == 409


async def test_a_taken_address_answers_the_same_whatever_directory_holds_it(writer: World) -> None:
    # an address in default, made by nobody
    await writer.hub_user(email="taken@customer.test")
    in_default = await make(writer, email="taken@customer.test")
    # the same address in a directory hr cannot reach
    async with await writer.hub_session() as db:
        await iam_service.create_user(
            db, email="hidden@customer.test", password="pw-123456!", directory="staff"
        )
    in_staff = await make(writer, email="hidden@customer.test")
    assert in_default.status_code == in_staff.status_code == 409
    assert in_default.json() == in_staff.json()
    assert in_staff.json()["error_description"] == "this address is taken"
    # nothing was created, and nothing about the person reached the application
    async with await writer.hub_session() as db:
        hidden = await iam_service.get_user_by_login(db, "hidden@customer.test")
        assert (
            hidden is not None and hidden.directory == "staff" and hidden.created_by_client is None
        )


async def test_what_it_made_in_one_directory_is_not_made_again_in_another(writer: World) -> None:
    await grant(writer, "staff", "write")
    first = await make(writer, directory="staff")
    assert first.status_code == 201
    same = await make(writer, directory="staff")
    assert same.status_code == 200 and same.json()["id"] == first.json()["id"]
    elsewhere = await make(writer, directory="default")
    assert elsewhere.status_code == 409


async def test_only_assignable_roles_are_given_whatever_the_access(writer: World) -> None:
    await grant(writer, "staff", "write")
    person = (await make(writer, directory="staff")).json()["id"]
    assert (await writer.hub.put(f"/oidc/users/{person}/roles/manager", auth=HR)).status_code == 403
    assert (
        await make(writer, email="d@customer.test", roles=["manager"], directory="staff")
    ).status_code == 403
    await grant(writer, "staff", "read")
    assert (await writer.hub.put(f"/oidc/users/{person}/roles/manager", auth=HR)).status_code == 403
    assert (
        await writer.hub.put(f"/oidc/users/{person}/roles/employee", auth=HR)
    ).status_code == 204


async def test_a_stored_application_with_write_creates_people(
    hub: World, delivery: Delivery
) -> None:
    await add_directory(hub)
    made = await hub.hub.post(
        CLIENTS,
        json={
            "client_id": "crm",
            "redirect_uris": [CALLBACK],
            "assignable_roles": ["editor"],
            "directories": {"staff": "write"},
            "max_invitations_per_hour": 1,
        },
        headers=admin(),
    )
    secret = made.json()["client_secret"]
    auth = ("crm", secret)
    await hub.hub.post("/oidc/roles", json={"roles": [{"name": "editor"}]}, auth=auth)
    done = await hub.hub.post("/oidc/users", json={**NEW, "roles": ["editor"]}, auth=auth)
    assert done.status_code == 201 and done.json()["roles"] == ["editor"]
    assert len(delivery.runs) == 1
    again = await hub.hub.post("/oidc/users", json={**NEW, "email": "e@customer.test"}, auth=auth)
    assert again.status_code == 429  # its own limit, set in the API
    outside = await hub.hub.post(
        "/oidc/users", json={**NEW, "email": "f@customer.test", "roles": ["admin"]}, auth=auth
    )
    assert outside.status_code == 403


async def test_a_stored_application_without_write_creates_nobody(
    hub: World, delivery: Delivery
) -> None:
    made = await hub.hub.post(
        CLIENTS,
        json={"client_id": "crm", "redirect_uris": [CALLBACK], "directories": {"default": "read"}},
        headers=admin(),
    )
    refused_ = await hub.hub.post(
        "/oidc/users", json=NEW, auth=("crm", made.json()["client_secret"])
    )
    assert refused_.status_code == 403


async def test_without_delivery_a_stored_application_is_told_so(
    hub: World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    made = await hub.hub.post(
        CLIENTS,
        json={"client_id": "crm", "redirect_uris": [CALLBACK], "directories": {"default": "write"}},
        headers=admin(),
    )
    assert made.status_code == 201
    assert "oidc.invitation.no_delivery" in caplog.text
    answer = await hub.hub.post("/oidc/users", json=NEW, auth=("crm", made.json()["client_secret"]))
    assert answer.status_code == 409
    assert (
        answer.json()["error_description"] == "the provider has no delivery of invitations set up"
    )
