"""What the provider's own pages read: the filters of the people list, the client roles in it and in
``/auth/me``, who gave a client role and when."""

from __future__ import annotations

from typing import Any

import pytest

from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMUser
from tuvl.core.auth.token import mint_token
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict

from .conftest import SECRET, Delivery, World, admin, client_doc

HR = ("hr", SECRET)
FORBIDDEN_FIELDS = {"hashed_password", "password", "token", "token_hash", "client_secret", "secret"}


@pytest.fixture
async def hub(world: World, delivery: Delivery) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(
        client_doc(directory={"create_users": True, "roles": ["employee"]})
    )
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
