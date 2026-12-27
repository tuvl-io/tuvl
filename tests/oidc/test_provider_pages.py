"""What the provider's own pages read: the filters of the people list, the client roles in it and in
``/auth/me``, who gave a client role and when."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMUser
from tuvl.core.auth.token import mint_token
from tuvl.core.oidc import service
from tuvl.core.oidc.admin import admin_router as oidc_admin_router
from tuvl.core.oidc.admin import directories_router
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict

from .conftest import SECRET, Delivery, World, admin, client_doc

HR = ("hr", SECRET)
FORBIDDEN_FIELDS = {"hashed_password", "password", "token", "token_hash", "client_secret", "secret"}


@pytest.fixture
async def hub(world: World, delivery: Delivery) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(directory={"create_users": True, "roles": ["employee"]}))
    register_client_from_dict(client_doc("pay", client_secret="pay-secret-0123456789abcdef"))
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}, {"name": "manager"}])
        await service.publish_catalogue(db, "pay", [{"name": "clerk"}])
    return world


def bearer(user_id: str, scopes: list[str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {mint_token(user_id, [], scopes, ttl_seconds=60)}"}


async def users(world: World, **params: Any) -> Any:
    return await world.hub.get("/auth/admin/users", params=params, headers=admin())


def emails(answer: Any) -> list[str]:
    return [u["email"] for u in answer.json()]


async def people(hub: World) -> dict[str, IAMUser]:
    """ada: member of the role ``staff`` (which carries hr:manager) and holds pay:clerk directly;
    bo: made by hr, holds hr:employee; cy: nobody's, holds nothing; di: made by pay."""
    ada = await hub.hub_user()
    made = await hub.hub.post(
        "/oidc/users",
        json={"email": "bo@customer.test", "first_name": "Bo", "roles": ["employee"]},
        auth=HR,
    )
    assert made.status_code == 201
    cy = await hub.hub_user(email="cy@corp.test")
    async with await hub.hub_session() as db:
        role, _ = await iam_service.create_role(db, name="staff")
        await iam_service.assign_role(db, ada.id, role.id)
        await service.grant_to_role(db, role.id, "hr", "manager")
        await service.assign_app_role(db, ada.id, "pay", "clerk")
        bo = await iam_service.get_user_by_login(db, "bo@customer.test")
        assert bo is not None
    return {"ada": ada, "bo": bo, "cy": cy}


# ── filters: role and made_by ─────────────────────────────────────────────────


async def test_the_list_narrows_to_the_members_of_a_provider_role(hub: World) -> None:
    await people(hub)
    assert emails(await users(hub, role="staff")) == ["ada@corp.test"]
    assert emails(await users(hub, role="nobody-has-it")) == []
    assert emails(await users(hub, role="staff", made_by="none")) == ["ada@corp.test"]


async def test_the_role_filter_counts_for_the_whole_list(hub: World) -> None:
    await people(hub)
    answer = await users(hub, role="staff", limit=1)
    assert emails(answer) == ["ada@corp.test"] and answer.headers["X-Total-Count"] == "1"


async def test_the_role_filter_takes_a_role_name_only(hub: World) -> None:
    await people(hub)
    for bad in ("two words", "a;b", "x' OR '1'='1"):
        assert (await users(hub, role=bad)).status_code == 422
    assert (await users(hub, role="r" * 129)).status_code == 422


async def test_the_list_narrows_to_the_people_a_client_made(hub: World) -> None:
    await people(hub)
    assert emails(await users(hub, made_by="hr")) == ["bo@customer.test"]
    assert emails(await users(hub, made_by="pay")) == []
    assert emails(await users(hub, made_by="none")) == ["ada@corp.test", "cy@corp.test"]
    answer = await users(hub, made_by="none", limit=1)
    assert answer.headers["X-Total-Count"] == "2" and len(answer.json()) == 1


async def test_the_filters_stay_behind_the_administrator_scope(hub: World) -> None:
    ada = (await people(hub))["ada"]
    for params in ({"role": "staff"}, {"made_by": "hr"}, {}):
        for headers in (bearer(str(ada.id), ["reports:read"]), bearer(str(ada.id), [])):
            denied = await hub.hub.get("/auth/admin/users", params=params, headers=headers)
            assert denied.status_code == 403
        assert (await hub.hub.get("/auth/admin/users", params=params)).status_code == 401


# ── client roles in the people list ───────────────────────────────────────────


async def test_the_list_carries_each_persons_client_roles_when_asked(hub: World) -> None:
    await people(hub)
    plain = {u["email"]: u for u in (await users(hub)).json()}
    assert all(u["app_roles"] is None for u in plain.values())

    asked = {u["email"]: u for u in (await users(hub, include="app_roles")).json()}
    assert asked["ada@corp.test"]["app_roles"] == {"hr": ["manager"], "pay": ["clerk"]}
    assert asked["bo@customer.test"]["app_roles"] == {"hr": ["employee"]}
    assert asked["cy@corp.test"]["app_roles"] == {}
    for person in asked.values():
        assert not FORBIDDEN_FIELDS & set(person)


async def test_the_list_roles_are_the_ones_the_single_route_gives(hub: World) -> None:
    for_each = await people(hub)
    async with await hub.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])  # manager is retired
    asked = {u["email"]: u for u in (await users(hub, include="app_roles")).json()}
    assert asked["ada@corp.test"]["app_roles"] == {"pay": ["clerk"]}
    for name, user in for_each.items():
        one = await hub.hub.get(f"/auth/admin/oidc/users/{user.id}/roles", headers=admin())
        assert one.json() == asked[user.email]["app_roles"], name


async def test_the_list_roles_follow_a_page_and_a_filter(hub: World) -> None:
    await people(hub)
    page = await users(hub, include="app_roles", made_by="hr", limit=5)
    assert [(u["email"], u["app_roles"]) for u in page.json()] == [
        ("bo@customer.test", {"hr": ["employee"]})
    ]
    both = await users(hub, include="app_roles,app_roles")
    assert both.status_code == 200


async def test_the_list_refuses_what_it_cannot_include(hub: World) -> None:
    await people(hub)
    for bad in ("hashed_password", "app_roles,secrets", "x" * 65):
        assert (await users(hub, include=bad)).status_code == 422


async def test_the_list_roles_stay_behind_the_administrator_scope(hub: World) -> None:
    ada = (await people(hub))["ada"]
    denied = await hub.hub.get(
        "/auth/admin/users",
        params={"include": "app_roles"},
        headers=bearer(str(ada.id), ["hr:read"]),
    )
    assert denied.status_code == 403
    assert "app_roles" not in denied.text


# ── a signed-in person reads their own client roles ───────────────────────────


async def me(world: World, user_id: str, scopes: list[str] | None = None) -> Any:
    return await world.hub.get("/auth/me", headers=bearer(user_id, scopes or []))


async def test_me_gives_the_callers_own_client_roles_without_any_scope(hub: World) -> None:
    some = await people(hub)
    ada = (await me(hub, str(some["ada"].id))).json()
    assert ada["app_roles"] == {"hr": ["manager"], "pay": ["clerk"]}
    assert ada["email"] == "ada@corp.test" and ada["scopes"] == []
    assert (await me(hub, str(some["bo"].id))).json()["app_roles"] == {"hr": ["employee"]}
    assert (await me(hub, str(some["cy"].id))).json()["app_roles"] == {}
    assert not FORBIDDEN_FIELDS & set(ada)


async def test_me_follows_a_role_given_or_taken_without_a_new_token(hub: World) -> None:
    some = await people(hub)
    cy = str(some["cy"].id)
    token = bearer(cy, [])
    async with await hub.hub_session() as db:
        await service.assign_app_role(db, some["cy"].id, "pay", "clerk")
    assert (await hub.hub.get("/auth/me", headers=token)).json()["app_roles"] == {"pay": ["clerk"]}
    async with await hub.hub_session() as db:
        await service.revoke_app_role(db, some["cy"].id, "pay", "clerk")
    assert (await hub.hub.get("/auth/me", headers=token)).json()["app_roles"] == {}


async def test_me_has_nothing_to_say_for_a_subject_that_is_not_a_person(hub: World) -> None:
    assert (await me(hub, "a-service")).json()["app_roles"] == {}


async def test_an_application_that_is_not_a_provider_answers_no_client_roles(
    hub: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.core.config import settings

    some = await people(hub)
    monkeypatch.setattr(settings, "tuvl_oidc_issuer", "")
    assert (await me(hub, str(some["ada"].id))).json()["app_roles"] == {}


async def test_me_needs_a_token(hub: World) -> None:
    assert (await hub.hub.get("/auth/me")).status_code == 401


# ── who gave a client role, and since when ────────────────────────────────────


async def details(world: World, user_id: Any, headers: dict[str, str] | None = None) -> Any:
    return await world.hub.get(
        f"/auth/admin/oidc/users/{user_id}/role-details", headers=headers or admin()
    )


def by_role(answer: Any) -> dict[str, dict[str, Any]]:
    return {f"{r['client_id']}:{r['role']}": r for r in answer.json()}


async def test_a_role_an_administrator_gives_names_them_and_the_time(hub: World) -> None:
    some = await people(hub)
    boss = "11111111-1111-1111-1111-111111111111"
    headers = bearer(boss, ["iam:admin"])
    given = await hub.hub.post(
        f"/auth/admin/oidc/users/{some['cy'].id}/roles",
        json={"client_id": "hr", "role": "employee"},
        headers=headers,
    )
    assert given.status_code == 204
    held = by_role(await details(hub, some["cy"].id))["hr:employee"]
    assert held["direct"] is True and held["carried_by"] == []
    assert held["given_by"] == boss and held["given_by_kind"] == "administrator"
    assert held["given_at"]
    # giving it again changes nothing, not even who gave it first
    other = bearer("22222222-2222-2222-2222-222222222222", ["iam:admin"])
    await hub.hub.post(
        f"/auth/admin/oidc/users/{some['cy'].id}/roles",
        json={"client_id": "hr", "role": "employee"},
        headers=other,
    )
    again = by_role(await details(hub, some["cy"].id))["hr:employee"]
    assert again["given_by"] == boss and again["given_at"] == held["given_at"]


async def test_a_role_a_client_gives_names_the_client(hub: World) -> None:
    some = await people(hub)
    # bo was made by hr with the role employee
    made = by_role(await details(hub, some["bo"].id))["hr:employee"]
    assert (made["given_by"], made["given_by_kind"]) == ("hr", "client")
    assert made["given_at"]
    put = await hub.hub.put(f"/oidc/users/{some['bo'].id}/roles/employee", auth=HR)
    assert put.status_code == 204
    async with await hub.hub_session() as db:
        await service.revoke_app_role(db, some["bo"].id, "hr", "employee")
    await hub.hub.put(f"/oidc/users/{some['bo'].id}/roles/employee", auth=HR)
    again = by_role(await details(hub, some["bo"].id))["hr:employee"]
    assert (again["given_by"], again["given_by_kind"]) == ("hr", "client")


async def test_a_carried_role_is_marked_and_has_no_giver(hub: World) -> None:
    some = await people(hub)
    held = by_role(await details(hub, some["ada"].id))
    assert held["hr:manager"]["direct"] is False
    assert held["hr:manager"]["carried_by"] == ["staff"]
    assert held["hr:manager"]["given_by"] is None and held["hr:manager"]["given_at"] is None
    assert held["pay:clerk"]["direct"] is True and held["pay:clerk"]["carried_by"] == []
    assert held["pay:clerk"]["given_by"] is None  # given in the test setup without a giver


async def test_a_role_held_both_ways_says_so_and_a_disabled_role_carries_nothing(
    hub: World,
) -> None:
    some = await people(hub)
    async with await hub.hub_session() as db:
        await service.assign_app_role(
            db,
            some["ada"].id,
            "hr",
            "manager",
            given_by=service.giver("command_line", "root@x.test"),
        )
    held = by_role(await details(hub, some["ada"].id))["hr:manager"]
    assert held["direct"] is True and held["carried_by"] == ["staff"]
    assert (held["given_by"], held["given_by_kind"]) == ("root@x.test", "command_line")
    async with await hub.hub_session() as db:
        staff = await iam_service.get_role_by_name(db, "staff")
        assert staff is not None
        await iam_service.update_role(db, staff.id, is_active=False)
    held = by_role(await details(hub, some["ada"].id))["hr:manager"]
    assert held["carried_by"] == [] and held["direct"] is True
    assert set(by_role(await details(hub, some["bo"].id))) == {"hr:employee"}


async def test_the_details_agree_with_the_plain_answer(hub: World) -> None:
    some = await people(hub)
    async with await hub.hub_session() as db:
        await service.publish_catalogue(db, "pay", [])  # clerk is retired
    for user in some.values():
        plain = (
            await hub.hub.get(f"/auth/admin/oidc/users/{user.id}/roles", headers=admin())
        ).json()
        rows = (await details(hub, user.id)).json()
        folded: dict[str, list[str]] = {}
        for row in rows:
            folded.setdefault(row["client_id"], []).append(row["role"])
        assert {k: sorted(v) for k, v in folded.items()} == plain


async def test_the_details_stay_behind_the_administrator_scope_and_hold_no_secret(
    hub: World,
) -> None:
    some = await people(hub)
    url = f"/auth/admin/oidc/users/{some['ada'].id}/role-details"
    assert (await hub.hub.get(url)).status_code == 401
    for scopes in ([], ["hr:read"], ["roles:manage"]):
        denied = await hub.hub.get(url, headers=bearer(str(some["ada"].id), scopes))
        assert denied.status_code == 403
        assert "manager" not in denied.text
    ok = await details(hub, some["ada"].id)
    assert ok.status_code == 200
    for row in ok.json():
        assert not FORBIDDEN_FIELDS & set(row)
    missing = await details(hub, "00000000-0000-0000-0000-0000000000ff")
    assert missing.status_code == 404
    assert (await details(hub, "not-an-id")).status_code == 422


async def test_a_giver_is_a_kind_and_a_name() -> None:
    assert service.split_giver(service.giver("client", "hr")) == ("client", "hr")
    assert service.split_giver(service.giver("administrator", "a:b")) == ("administrator", "a:b")
    for odd in (None, "", "hr", "client:", "robot:x"):
        assert service.split_giver(odd) == (None, None)
    with pytest.raises(ValueError):
        service.giver("robot", "x")


# ── every administrator route is default-deny ─────────────────────────────────

SAMPLE_ARGS = {
    "user_id": "00000000-0000-0000-0000-0000000000aa",
    "role_id": "00000000-0000-0000-0000-0000000000bb",
}


def _filled(path: str) -> str:
    for name in re.findall(r"{(\w+)}", path):
        path = path.replace("{" + name + "}", SAMPLE_ARGS.get(name, "x"))
    return path


async def test_every_administrator_route_refuses_a_caller_without_the_scope(hub: World) -> None:
    from fastapi import FastAPI

    from tuvl.core.auth import router as auth_router
    from tuvl.core.auth.federation import admin_router as federation_admin_router

    from .conftest import _session_dep

    app = FastAPI()
    for r in (
        auth_router.iam_router,
        federation_admin_router,
        oidc_admin_router,
        directories_router,
    ):
        app.include_router(r)
    app.dependency_overrides[auth_router._get_iam_session] = _session_dep(hub.hub_db)
    ada = (await people(hub))["ada"]
    weak = bearer(str(ada.id), ["roles:manage", "hr:read"])
    seen = 0
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://x.test"
    ) as c:
        for route in app.routes:
            path = getattr(route, "path", "")
            if not path.startswith("/auth/") or path == "/auth/bootstrap":
                continue
            for method in sorted(route.methods):  # type: ignore[attr-defined]
                url = _filled(path)
                body = {"json": {}} if method in {"POST", "PUT", "PATCH"} else {}
                refused = await c.request(method, url, **body)
                denied = await c.request(method, url, headers=weak, **body)
                assert refused.status_code == 401, (method, path)
                assert denied.status_code == 403, (method, path, denied.text)
                seen += 1
    assert seen >= 40
