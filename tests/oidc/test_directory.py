"""A client creates its own users at the provider, has them invited and gives its own roles
(``spec.directory`` and the ``/oidc/users`` routes). The provider delivers the invitation: the
set-password link never reaches the client."""

from __future__ import annotations

import datetime
import logging
import uuid
from typing import Any

import pytest
from sqlmodel import select

from tuvl.core.auth import federation, iam_service
from tuvl.core.auth.models import IAMPasswordToken, IAMUser
from tuvl.core.config import settings
from tuvl.core.oidc import directory, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, client_problems, register_client_from_dict
from tuvl.core.oidc.models import OIDCInvitation, OIDCUserAppRole

from .conftest import SECRET, Delivery, World, admin, client_doc, delivery_workflow

HR = ("hr", SECRET)
PAY_SECRET = "pay-secret-0123456789abcdef"
PAY = ("pay", PAY_SECRET)
NEW = {"email": "Mira@Customer.Test", "first_name": "Mira", "last_name": "Nair"}


def hr_doc(**block: Any) -> dict[str, Any]:
    return client_doc(
        directory={
            "create_users": True,
            "roles": ["employee"],
            "denied_email_domains": ["corp.test"],
            **block,
        }
    )


def pay_doc(**spec: Any) -> dict[str, Any]:
    return client_doc(
        "pay",
        client_secret=PAY_SECRET,
        directory={"create_users": True, "roles": ["clerk"]},
        **spec,
    )


@pytest.fixture
async def hub(world: World, delivery: Delivery) -> World:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc())
    register_client_from_dict(pay_doc())
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}, {"name": "manager"}])
        await service.publish_catalogue(db, "pay", [{"name": "clerk"}])
    return world


async def people(world: World) -> list[str]:
    async with await world.hub_session() as db:
        return sorted((await db.exec(select(IAMUser.email))).all())


async def invitations(world: World) -> list[OIDCInvitation]:
    async with await world.hub_session() as db:
        return list((await db.exec(select(OIDCInvitation))).all())


async def take(world: World, invitation_id: uuid.UUID) -> directory.InvitationLink | None:
    async with await world.hub_session() as db:
        return await directory.take_link(db, invitation_id)


async def create(world: World, auth: tuple[str, str] = HR, **body: Any) -> Any:
    return await world.hub.post("/oidc/users", json={**NEW, **body}, auth=auth)


async def set_password(world: World, token: str, password: str = "a-new-password-1") -> int:
    answer = await world.hub.post("/auth/password/set", json={"token": token, "password": password})
    return answer.status_code


# ── creating a person ─────────────────────────────────────────────────────────


async def test_a_client_creates_a_person_and_the_provider_has_them_invited(
    hub: World, delivery: Delivery
) -> None:
    answer = await create(hub, roles=["employee"])
    assert answer.status_code == 201, answer.text
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["email"] == "mira@customer.test" and body["state"] == "invited"
    assert body["first_name"] == "Mira" and body["roles"] == ["employee"]
    assert set(body) == {
        "id",
        "email",
        "first_name",
        "last_name",
        "state",
        "invite_expires_at",
        "roles",
    }
    async with await hub.hub_session() as db:
        user = await iam_service.get_user_by_id(db, uuid.UUID(body["id"]))
        assert user is not None and user.hashed_password is None and user.email_verified
        assert user.created_by_client == "hr" and user.is_active
        # the link does not exist until the delivery workflow takes it
        assert (await db.exec(select(IAMPasswordToken))).all() == []
    (invitation,) = await invitations(hub)
    assert invitation.client_id == "hr" and invitation.started_at is not None
    assert invitation.taken_at is None
    assert body["invite_expires_at"] == invitation.expires_at.isoformat()
    assert delivery.runs == [
        {
            "workflow": "send_invitation",
            "input": {"invitation_id": str(invitation.id)},
            "principal": None,
            "trigger": "invitation",
        }
    ]


async def test_an_invited_person_may_first_sign_in_through_a_provider(
    hub: World, delivery: Delivery
) -> None:
    body = (await create(hub)).json()
    async with await hub.hub_session() as db:
        user = await federation._federated_user(
            "google",
            {},
            None,
            db,
            profile={"sub": "g-1", "email": body["email"], "email_verified": True},
        )
    assert str(user.id) == body["id"] and user.federated_provider == "google"


async def test_the_delivery_workflow_takes_the_link_and_the_person_sets_a_password(
    hub: World, delivery: Delivery
) -> None:
    created = (await create(hub, roles=["employee"], invite_ttl_hours=24)).json()
    link = await take(hub, delivery.invitations[0])
    assert link is not None
    assert (link.email, link.first_name, link.last_name) == ("mira@customer.test", "Mira", "Nair")
    assert (link.client_id, link.client_name) == ("hr", "HR module")
    assert link.expires_at.tzinfo is datetime.UTC
    assert link.expires_at.replace(tzinfo=None).isoformat() == created["invite_expires_at"]
    assert link.token not in repr(link) and link.token not in str(link)

    assert await set_password(hub, link.token) == 204
    seen = (await hub.hub.get(f"/oidc/users/{created['id']}", auth=HR)).json()
    assert seen["state"] == "active" and seen["invite_expires_at"] is None
    code, verifier = await hub.sign_in(email="mira@customer.test", password="a-new-password-1")
    assert (await hub.exchange(code, verifier)).status_code == 200
    # nothing is left to send once they have signed in
    assert await take(hub, delivery.invitations[0]) is None


async def test_taking_the_link_again_makes_a_new_one_and_ends_the_earlier(
    hub: World, delivery: Delivery
) -> None:
    await create(hub)
    first = await take(hub, delivery.invitations[0])
    second = await take(hub, delivery.invitations[0])
    assert first is not None and second is not None and first.token != second.token
    assert await set_password(hub, first.token) == 400
    assert await set_password(hub, second.token) == 204


async def test_neither_the_answers_nor_the_logs_hold_the_link(
    hub: World, delivery: Delivery, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    created = await create(hub, roles=["employee"])
    user_id = created.json()["id"]
    again = await hub.hub.post(f"/oidc/users/{user_id}/invite", auth=HR)
    link = await take(hub, delivery.invitations[1])
    assert link is not None
    seen = await hub.hub.get(f"/oidc/users/{user_id}", auth=HR)
    listed = await hub.hub.get("/auth/admin/users", headers=admin())
    for answer in (created, again, seen, listed):
        assert link.token not in answer.text
    assert link.token not in caplog.text
    assert "oidc.invitation.taken" in caplog.text
    for run in delivery.runs:
        assert link.token not in str(run) and set(run["input"]) == {"invitation_id"}
    async with await hub.hub_session() as db:
        stored = (await db.exec(select(IAMPasswordToken))).one()
        assert stored.token_hash != link.token


async def test_a_repeated_call_answers_the_same_person_and_sends_nothing(
    hub: World, delivery: Delivery
) -> None:
    first = await create(hub, roles=["employee"])
    again = await create(hub, roles=["employee"], first_name="Someone", invite_ttl_hours=1)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json() == first.json()
    assert len(delivery.runs) == 1 and len(await invitations(hub)) == 1
    assert await people(hub) == ["mira@customer.test"]


async def test_a_call_that_failed_before_delivery_is_finished_by_repeating_it(
    hub: World, delivery: Delivery
) -> None:
    delivery.down = True
    failed = await create(hub, roles=["employee"])
    assert failed.status_code == 503 and failed.json()["error"] == "temporarily_unavailable"
    assert "id" not in failed.json() and delivery.runs == []
    assert await people(hub) == ["mira@customer.test"]
    (invitation,) = await invitations(hub)
    assert invitation.started_at is None

    delivery.down = False
    again = await create(hub, roles=["employee"])
    assert again.status_code == 200 and again.json()["roles"] == ["employee"]
    assert delivery.invitations == [invitation.id]
    assert (await invitations(hub))[0].started_at is not None
    assert (await create(hub)).status_code == 200 and len(delivery.runs) == 1


# ── refusals: each changes nothing ────────────────────────────────────────────


async def test_a_client_without_the_block_may_do_nothing(world: World, delivery: Delivery) -> None:
    user = await world.hub_user()
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])
        await service.assign_app_role(db, user.id, "hr", "employee")
    assert CLIENT_REGISTRY["hr"].directory == directory.CLIENT_REGISTRY["hr"].directory
    assert not CLIENT_REGISTRY["hr"].directory.create_users
    for answer in (
        await world.hub.post("/oidc/users", json=NEW, auth=HR),
        await world.hub.put(f"/oidc/users/{user.id}/roles/employee", auth=HR),
        await world.hub.delete(f"/oidc/users/{user.id}/roles/employee", auth=HR),
        await world.hub.post(f"/oidc/users/{user.id}/invite", auth=HR),
        await world.hub.delete(f"/oidc/users/{user.id}", auth=HR),
    ):
        assert answer.status_code in (403, 404), answer.text
    assert await people(world) == ["ada@corp.test"] and delivery.runs == []
    async with await world.hub_session() as db:
        assert await service.roles_for(db, user.id, "hr") == ["employee"]


@pytest.mark.parametrize(
    ("body", "status", "error"),
    [
        ({"roles": ["manager"]}, 403, "forbidden"),  # published, but not in its list
        ({"roles": ["employee", "clerk"]}, 403, "forbidden"),  # another client's role
        ({"email": "new@corp.test"}, 403, "forbidden"),
        ({"email": "new@mail.CORP.test"}, 403, "forbidden"),  # a subdomain of a denied one
        ({"email": "not-an-address"}, 422, "invalid_request"),
        ({"email": "two@@customer.test"}, 422, "invalid_request"),
        ({"email": "new@customer"}, 422, "invalid_request"),
        ({"email": "a b@customer.test"}, 422, "invalid_request"),
        ({"email": "new@customer.test\r\nBcc: x@evil.test"}, 422, "invalid_request"),
        ({"email": "<new@customer.test>"}, 422, "invalid_request"),
        ({"email": "new@customer.test", "first_name": "Mi\nra"}, 422, "invalid_request"),
        ({"first_name": "x" * 101}, 422, "invalid_request"),
        ({"invite_ttl_hours": 0}, 422, "invalid_request"),
        ({"invite_ttl_hours": 721}, 422, "invalid_request"),
        ({"password": "let-me-choose-it"}, 422, "invalid_request"),
        ({"is_active": False}, 422, "invalid_request"),
        ({"roles": "employee"}, 422, "invalid_request"),
    ],
)
async def test_a_refused_creation_changes_nothing(
    hub: World, delivery: Delivery, body: dict[str, Any], status: int, error: str
) -> None:
    answer = await create(hub, **body)
    assert answer.status_code == status, answer.text
    assert answer.json()["error"] == error and "id" not in answer.json()
    assert await people(hub) == [] and await invitations(hub) == [] and delivery.runs == []


async def test_a_body_that_is_not_json_is_refused(hub: World) -> None:
    as_json = {"content-type": "application/json; charset=utf-8"}
    answer = await hub.hub.post("/oidc/users", content=b"email=x", auth=HR, headers=as_json)
    assert answer.status_code == 422
    assert answer.json()["error_description"].startswith("body: Invalid JSON")
    # what a form in a browser can send is not taken, whatever it holds
    body = b'{"email": "mira@customer.test"}'
    for kind in ("text/plain", "application/x-www-form-urlencoded", None):
        headers = {"content-type": kind} if kind else {}
        answer = await hub.hub.post("/oidc/users", content=body, auth=HR, headers=headers)
        assert answer.status_code == 415 and answer.json()["error"] == "unsupported_media_type"
    assert await people(hub) == []
    assert (
        await hub.hub.post("/oidc/users", content=body, auth=HR, headers=as_json)
    ).status_code == 201


async def test_a_refusal_names_the_field_and_not_what_was_sent(
    hub: World, caplog: pytest.LogCaptureFixture
) -> None:
    answer = await create(hub, password="let-me-choose-it", roles=[7])
    assert answer.status_code == 422
    assert sorted(answer.json()["error_description"].split("; ")) == [
        "password: Extra inputs are not permitted",
        "roles.0: Input should be a valid string",
    ]
    assert "let-me-choose-it" not in answer.text and "let-me-choose-it" not in caplog.text
    assert "oidc.directory.refused" in caplog.text


async def test_a_role_the_client_has_not_published_is_refused(
    hub: World, delivery: Delivery
) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(roles=["employee", "intern"]))
    answer = await create(hub, roles=["intern"])
    assert answer.status_code == 409 and "intern" in answer.json()["error_description"]
    assert await people(hub) == [] and delivery.runs == []


@pytest.mark.parametrize(
    "break_it",
    ["unset", "unknown", "disabled", "public", "no_runtime", "not_a_provider"],
)
async def test_without_a_delivery_nobody_is_created(
    hub: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch, break_it: str
) -> None:
    from tuvl.runtime.host import set_host

    if break_it == "unset":
        monkeypatch.setattr(settings, "tuvl_oidc_invite_workflow", "")
    elif break_it == "unknown":
        delivery.workflows.clear()
    elif break_it == "disabled":
        delivery.workflows["send_invitation"] = delivery_workflow().model_copy(
            update={"enabled": False}
        )
    elif break_it == "public":
        delivery.workflows["send_invitation"] = delivery_workflow(public=True)
    elif break_it == "not_a_provider":
        monkeypatch.setattr(settings, "tuvl_oidc_issuer", "")
    else:
        set_host(None)
    assert directory.delivery_problem() is not None
    answer = await create(hub)
    assert answer.status_code == 409 and answer.json()["error"] == "conflict"
    # the reason stays in the provider's log
    assert answer.json()["error_description"] == (
        "the provider has no delivery of invitations set up"
    )
    assert await people(hub) == [] and delivery.runs == []


async def test_a_workflow_with_a_protected_http_trigger_delivers(
    hub: World, delivery: Delivery
) -> None:
    delivery.workflows["send_invitation"] = delivery_workflow(public=False)
    assert directory.delivery_problem() is None
    assert (await create(hub)).status_code == 201


async def test_an_address_that_exists_is_never_touched(hub: World, delivery: Delivery) -> None:
    existing = await hub.hub_user(email="mira@customer.test")
    answer = await create(hub, roles=["employee"])
    assert answer.status_code == 409
    assert answer.json() == {"error": "conflict", "error_description": "this address is taken"}
    assert str(existing.id) not in answer.text and delivery.runs == []
    async with await hub.hub_session() as db:
        user = await iam_service.get_user_by_id(db, existing.id)
        assert user is not None and user.created_by_client is None and user.first_name == "Ada"
        assert await service.roles_for(db, existing.id, "hr") == []


async def test_a_person_another_client_made_is_taken_too(hub: World, delivery: Delivery) -> None:
    assert (await create(hub, auth=PAY, roles=["clerk"])).status_code == 201
    answer = await create(hub, roles=["employee"])
    assert answer.status_code == 409 and "id" not in answer.json()
    assert len(delivery.runs) == 1


async def test_a_person_who_has_signed_in_is_taken_for_the_client_that_made_them(
    hub: World, delivery: Delivery
) -> None:
    await create(hub)
    link = await take(hub, delivery.invitations[0])
    assert link is not None and await set_password(hub, link.token) == 204
    assert (await create(hub)).status_code == 409


async def test_the_hourly_limit_counts_invitations_and_removal_does_not_reset_it(
    hub: World, delivery: Delivery
) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(max_invitations_per_hour=3))
    register_client_from_dict(pay_doc())
    first = (await create(hub, email="one@customer.test")).json()
    assert (await hub.hub.post(f"/oidc/users/{first['id']}/invite", auth=HR)).status_code == 200
    assert (await hub.hub.delete(f"/oidc/users/{first['id']}", auth=HR)).status_code == 204
    assert (await create(hub, email="two@customer.test")).status_code == 201
    refused = await create(hub, email="three@customer.test")
    assert refused.status_code == 429 and refused.json()["error"] == "too_many_requests"
    assert 1 <= int(refused.headers["retry-after"]) <= 3601
    assert await people(hub) == ["two@customer.test"] and len(delivery.runs) == 3
    two = (await hub.hub.get("/auth/admin/users", headers=admin())).json()[0]["id"]
    assert (await hub.hub.post(f"/oidc/users/{two}/invite", auth=HR)).status_code == 429
    # another client has its own count
    assert (await create(hub, auth=PAY, email="four@customer.test")).status_code == 201

    async with await hub.hub_session() as db:
        for row in (await db.exec(select(OIDCInvitation))).all():
            row.created_at -= datetime.timedelta(minutes=61)
            db.add(row)
        await db.commit()
    assert (await create(hub, email="three@customer.test")).status_code == 201


async def test_asking_about_taken_addresses_uses_the_hour(hub: World, delivery: Delivery) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(max_invitations_per_hour=3))
    await hub.hub_user(email="staff@elsewhere.test")
    await hub.hub_user(email="other@elsewhere.test")
    for _ in range(2):
        taken = await create(hub, email="staff@elsewhere.test")
        assert taken.status_code == 409
    assert (await create(hub, email="new@customer.test")).status_code == 201
    # the hour is used: an address that exists and one that does not get the same answer
    for email in ("staff@elsewhere.test", "other@elsewhere.test", "nobody@customer.test"):
        refused = await create(hub, email=email)
        assert refused.status_code == 429, email
        assert refused.json()["error_description"] == (
            "this client has sent its invitations for this hour"
        )
    assert len(delivery.runs) == 1
    assert await people(hub) == [
        "new@customer.test",
        "other@elsewhere.test",
        "staff@elsewhere.test",
    ]
    # a row of a refused call is never an invitation to deliver
    for row in await invitations(hub):
        if row.user_id is None:
            assert await take(hub, row.id) is None


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/oidc/users"),
        ("GET", "/oidc/users/{id}"),
        ("POST", "/oidc/users/{id}/invite"),
        ("DELETE", "/oidc/users/{id}"),
        ("PUT", "/oidc/users/{id}/roles/employee"),
        ("DELETE", "/oidc/users/{id}/roles/employee"),
    ],
)
async def test_every_route_wants_the_clients_secret(
    hub: World, delivery: Delivery, method: str, path: str
) -> None:
    made = (await create(hub, roles=["employee"])).json()
    url = path.format(id=made["id"])
    for auth in (None, ("hr", "wrong-secret-0123456789"), ("nobody", SECRET), ("hr", "")):
        answer = await hub.hub.request(
            method, url, json=NEW if url == "/oidc/users" else None, auth=auth
        )
        assert answer.status_code == 401, (auth, answer.text)
        assert answer.json()["error"] == "invalid_client"
    bearer = await hub.hub.request(method, url, headers=admin())
    assert bearer.status_code == 401  # an administrator's token is not a client
    assert await people(hub) == ["mira@customer.test"] and len(delivery.runs) == 1
    assert (await hub.hub.get(f"/oidc/users/{made['id']}", auth=HR)).json()["roles"] == ["employee"]


# ── one client cannot reach another's people ──────────────────────────────────


async def test_a_client_cannot_see_or_change_a_person_another_client_made(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub, roles=["employee"])).json()
    url = f"/oidc/users/{made['id']}"
    for answer in (
        await hub.hub.get(url, auth=PAY),
        await hub.hub.post(f"{url}/invite", auth=PAY),
        await hub.hub.delete(url, auth=PAY),
        await hub.hub.put(f"{url}/roles/clerk", auth=PAY),
        await hub.hub.delete(f"{url}/roles/clerk", auth=PAY),
    ):
        assert answer.status_code == 404, answer.text
        assert answer.json() == {"error": "not_found", "error_description": "User not found."}
    # its own list decides before the person is looked at: hr's role is not pay's to give
    for answer in (
        await hub.hub.put(f"{url}/roles/employee", auth=PAY),
        await hub.hub.delete(f"{url}/roles/employee", auth=PAY),
    ):
        assert answer.status_code == 403
    # a person who does not exist looks the same as one the client may not see
    hidden = await hub.hub.get(url, auth=PAY)
    missing = await hub.hub.get(f"/oidc/users/{uuid.uuid4()}", auth=PAY)
    assert missing.status_code == 404 and missing.json() == hidden.json()
    assert (await hub.hub.get("/oidc/users/not-an-id", auth=HR)).status_code == 404

    assert await people(hub) == ["mira@customer.test"] and len(delivery.runs) == 1
    assert (await hub.hub.get(url, auth=HR)).json()["roles"] == ["employee"]
    async with await hub.hub_session() as db:
        assert await service.roles_for(db, uuid.UUID(made["id"]), "pay") == []


async def test_a_person_an_administrator_gave_a_role_is_seen_but_not_invited_or_removed(
    hub: World, delivery: Delivery
) -> None:
    user = await hub.hub_user(email="lin@customer.test")
    url = f"/oidc/users/{user.id}"
    assert (await hub.hub.get(url, auth=HR)).status_code == 404
    assert (await hub.hub.put(f"{url}/roles/employee", auth=HR)).status_code == 404
    async with await hub.hub_session() as db:
        await service.assign_app_role(db, user.id, "hr", "manager")

    seen = await hub.hub.get(url, auth=HR)
    assert seen.status_code == 200 and seen.json()["roles"] == ["manager"]
    assert seen.json()["state"] == "active"
    assert (await hub.hub.put(f"{url}/roles/employee", auth=HR)).status_code == 204
    assert (await hub.hub.put(f"{url}/roles/manager", auth=HR)).status_code == 403
    assert (await hub.hub.delete(f"{url}/roles/manager", auth=HR)).status_code == 403
    assert (await hub.hub.post(f"{url}/invite", auth=HR)).status_code == 404
    assert (await hub.hub.delete(url, auth=HR)).status_code == 404
    assert await people(hub) == ["lin@customer.test"] and delivery.runs == []
    async with await hub.hub_session() as db:
        assert await service.roles_for(db, user.id, "hr") == ["employee", "manager"]


# ── inviting again, removing, roles ───────────────────────────────────────────


async def test_an_administrators_invitation_is_not_the_clients_to_know_about(
    hub: World, delivery: Delivery
) -> None:
    async with await hub.hub_session() as db:
        user, _ = await iam_service.create_user(db, email="lin@customer.test")
        await service.assign_app_role(db, user.id, "hr", "manager")
    sent = await hub.hub.post(
        f"/auth/admin/users/{user.id}/invite", json={"deliver": True}, headers=admin()
    )
    assert sent.status_code == 200 and sent.json()["expires_at"]
    seen = (await hub.hub.get(f"/oidc/users/{user.id}", auth=HR)).json()
    assert seen["state"] == "invited" and seen["invite_expires_at"] is None
    assert seen["roles"] == ["manager"]


async def test_an_invitation_that_was_not_handed_over_is_sent_by_asking_again(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub)).json()
    url = f"/oidc/users/{made['id']}/invite"
    delivery.down = True
    for _ in range(3):
        failed = await hub.hub.post(url, auth=HR)
        assert failed.status_code == 503
    assert len(await invitations(hub)) == 2 and len(delivery.runs) == 1

    delivery.down = False
    again = await hub.hub.post(url, auth=HR)
    assert again.status_code == 200
    stored = sorted(await invitations(hub), key=lambda row: row.created_at)
    assert len(stored) == 2 and delivery.invitations == [stored[0].id, stored[1].id]
    assert again.json()["invite_expires_at"] == stored[1].expires_at.isoformat()
    # it is sent now: the next call is a new invitation
    assert (await hub.hub.post(url, auth=HR)).status_code == 200
    assert len(await invitations(hub)) == 3 and len(delivery.runs) == 3


async def test_a_domain_denied_since_is_not_invited_again(hub: World, delivery: Delivery) -> None:
    made = (await create(hub)).json()
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(denied_email_domains=["customer.test"]))
    refused = await hub.hub.post(f"/oidc/users/{made['id']}/invite", auth=HR)
    assert refused.status_code == 403 and len(delivery.runs) == 1


async def test_a_new_invitation_replaces_the_earlier_one(hub: World, delivery: Delivery) -> None:
    made = (await create(hub)).json()
    first = await take(hub, delivery.invitations[0])
    assert first is not None
    again = await hub.hub.post(
        f"/oidc/users/{made['id']}/invite", json={"invite_ttl_hours": 2}, auth=HR
    )
    assert again.status_code == 200 and again.json()["state"] == "invited"
    assert again.json()["id"] == made["id"] and again.json()["invite_expires_at"]
    assert len(delivery.runs) == 2
    # a run of the earlier invitation that is still queued sends nothing
    assert await take(hub, delivery.invitations[0]) is None
    assert (
        await set_password(hub, first.token) == 204
    )  # until the new link is made, the old one works


async def test_the_new_link_ends_the_earlier_link(hub: World, delivery: Delivery) -> None:
    made = (await create(hub)).json()
    first = await take(hub, delivery.invitations[0])
    await hub.hub.post(f"/oidc/users/{made['id']}/invite", auth=HR)
    second = await take(hub, delivery.invitations[1])
    assert first is not None and second is not None
    assert await set_password(hub, first.token) == 400
    assert await set_password(hub, second.token) == 204
    refused = await hub.hub.post(f"/oidc/users/{made['id']}/invite", auth=HR)
    assert refused.status_code == 409 and len(delivery.runs) == 2


async def test_a_person_switched_off_is_not_invited(hub: World, delivery: Delivery) -> None:
    made = (await create(hub)).json()
    off = await hub.hub.patch(
        f"/auth/admin/users/{made['id']}", json={"is_active": False}, headers=admin()
    )
    assert off.status_code == 200
    assert (await hub.hub.get(f"/oidc/users/{made['id']}", auth=HR)).json()["state"] == "off"
    assert (await hub.hub.post(f"/oidc/users/{made['id']}/invite", auth=HR)).status_code == 409
    assert await take(hub, delivery.invitations[0]) is None
    assert (await create(hub)).status_code == 200 and len(delivery.runs) == 1


async def test_a_wrong_address_is_removed_until_the_person_signs_in(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub, roles=["employee"])).json()
    await take(hub, delivery.invitations[0])
    removed = await hub.hub.delete(f"/oidc/users/{made['id']}", auth=HR)
    assert removed.status_code == 204 and removed.headers["cache-control"] == "no-store"
    assert await people(hub) == []
    async with await hub.hub_session() as db:
        assert (await db.exec(select(OIDCUserAppRole))).all() == []
        assert (await db.exec(select(IAMPasswordToken))).all() == []
    assert (await hub.hub.get(f"/oidc/users/{made['id']}", auth=HR)).status_code == 404
    assert await take(hub, delivery.invitations[0]) is None

    kept = (await create(hub)).json()
    link = await take(hub, delivery.invitations[1])
    assert link is not None and await set_password(hub, link.token) == 204
    refused = await hub.hub.delete(f"/oidc/users/{kept['id']}", auth=HR)
    assert refused.status_code == 409 and await people(hub) == ["mira@customer.test"]


async def test_a_client_gives_and_takes_the_roles_on_its_list(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub)).json()
    url = f"/oidc/users/{made['id']}/roles"
    assert made["roles"] == []
    for _ in range(2):  # a repeated call is safe
        assert (await hub.hub.put(f"{url}/employee", auth=HR)).status_code == 204
    assert (await hub.hub.get(f"/oidc/users/{made['id']}", auth=HR)).json()["roles"] == ["employee"]
    assert (await hub.hub.put(f"{url}/manager", auth=HR)).status_code == 403
    assert (await hub.hub.put(f"{url}/clerk", auth=HR)).status_code == 403
    for _ in range(2):
        assert (await hub.hub.delete(f"{url}/employee", auth=HR)).status_code == 204
    assert (await hub.hub.get(f"/oidc/users/{made['id']}", auth=HR)).json()["roles"] == []

    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(roles=["employee", "intern"]))
    unpublished = await hub.hub.put(f"{url}/intern", auth=HR)
    assert unpublished.status_code == 409


async def test_a_role_held_through_a_provider_role_is_not_the_clients_to_take(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub, roles=["employee"])).json()
    user_id = uuid.UUID(made["id"])
    async with await hub.hub_session() as db:
        role, _ = await iam_service.create_role(db, name="staff")
        await iam_service.assign_role(db, user_id, role.id)
        await service.grant_to_role(db, role.id, "hr", "employee")
    answer = await hub.hub.delete(f"/oidc/users/{made['id']}/roles/employee", auth=HR)
    assert answer.status_code == 409 and "provider role" in answer.json()["error_description"]
    async with await hub.hub_session() as db:
        assert await service.roles_for(db, user_id, "hr") == ["employee"]
        # refused whole: what the client gave directly is still there
        assert await db.get(OIDCUserAppRole, (user_id, "hr", "employee")) is not None
        await iam_service.set_role_active(db, role.id, False)
    # a provider role that is switched off gives nothing: the role is the client's to take again
    assert (
        await hub.hub.delete(f"/oidc/users/{made['id']}/roles/employee", auth=HR)
    ).status_code == 204
    async with await hub.hub_session() as db:
        assert await service.roles_for(db, user_id, "hr") == []


@pytest.mark.parametrize("given", ["provider_role", "another_clients_role"])
async def test_a_person_given_roles_elsewhere_is_not_the_clients_to_remove(
    hub: World, delivery: Delivery, given: str
) -> None:
    made = (await create(hub, roles=["employee"])).json()
    user_id = uuid.UUID(made["id"])
    async with await hub.hub_session() as db:
        if given == "provider_role":
            role, _ = await iam_service.create_role(db, name="staff")
            await iam_service.assign_role(db, user_id, role.id)
        else:
            await service.assign_app_role(db, user_id, "pay", "clerk")
    refused = await hub.hub.delete(f"/oidc/users/{made['id']}", auth=HR)
    assert refused.status_code == 409 and "administrator" in refused.json()["error_description"]
    assert await people(hub) == ["mira@customer.test"]
    async with await hub.hub_session() as db:
        assert await service.roles_for(db, user_id, "hr") == ["employee"]


# ── the link ──────────────────────────────────────────────────────────────────


async def test_nothing_is_sent_for_an_invitation_that_is_unknown_or_over(
    hub: World, delivery: Delivery
) -> None:
    await create(hub)
    assert await take(hub, uuid.uuid4()) is None
    async with await hub.hub_session() as db:
        row = (await db.exec(select(OIDCInvitation))).one()
        row.expires_at = service.now() - datetime.timedelta(seconds=1)
        db.add(row)
        await db.commit()
    assert await take(hub, delivery.invitations[0]) is None
    async with await hub.hub_session() as db:
        assert (await db.exec(select(IAMPasswordToken))).all() == []


async def test_the_link_ends_when_the_client_was_told_it_would(
    hub: World, delivery: Delivery
) -> None:
    made = (await create(hub, invite_ttl_hours=5)).json()
    await take(hub, delivery.invitations[0])
    async with await hub.hub_session() as db:
        token = (await db.exec(select(IAMPasswordToken))).one()
    assert token.expires_at.isoformat() == made["invite_expires_at"]
    left = token.expires_at - service.now()
    assert datetime.timedelta(hours=4, minutes=59) < left <= datetime.timedelta(hours=5)


async def test_the_agents_function_reads_the_providers_database(
    hub: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tuvl.core.datasources.postgres as pg
    from tuvl.iam import take_invitation

    async def hub_rw():
        session = await hub.hub_session()
        try:
            yield session
        finally:
            await session.close()

    monkeypatch.setattr(pg, "get_primary_rw_session", hub_rw)
    await create(hub)
    assert await take_invitation("not-an-id") is None
    assert await take_invitation(uuid.uuid4()) is None
    link = await take_invitation(str(delivery.invitations[0]))
    assert link is not None and link.email == "mira@customer.test"
    assert await set_password(hub, link.token) == 204
    (invitation,) = await invitations(hub)
    assert invitation.taken_at is not None


# ── the document ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("block", "fragment"),
    [
        ("yes", "spec.directory must be a mapping"),
        ({"create_user": True}, "unknown spec.directory field(s): create_user"),
        ({"create_users": "yes"}, "create_users must be true or false"),
        ({"roles": "employee"}, "spec.directory.roles"),
        ({"roles": ["employee", "employee"]}, "spec.directory.roles"),
        ({"roles": ["has space"]}, "spec.directory.roles"),
        ({"roles": [7]}, "spec.directory.roles"),
        ({"denied_email_domains": ["@corp.test"]}, "denied_email_domains"),
        ({"denied_email_domains": ["corp"]}, "denied_email_domains"),
        ({"denied_email_domains": "corp.test"}, "denied_email_domains"),
        ({"max_invitations_per_hour": 0}, "max_invitations_per_hour"),
        ({"max_invitations_per_hour": True}, "max_invitations_per_hour"),
        ({"max_invitations_per_hour": "60"}, "max_invitations_per_hour"),
        ({"max_new_users_per_hour": 60}, "unknown spec.directory field(s)"),
    ],
)
def test_a_wrong_directory_block_is_refused(block: Any, fragment: str) -> None:
    problems = client_problems(client_doc(directory=block))
    assert len(problems) == 1 and fragment in problems[0]
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(directory=block))
    assert CLIENT_REGISTRY == {}


def test_the_block_is_read_with_its_defaults() -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(client_doc(directory={"roles": ["employee"]}))
    block = CLIENT_REGISTRY["hr"].directory
    assert not block.create_users and block.roles == {"employee"}
    assert block.max_invitations_per_hour == 60 and block.denied_email_domains == ()

    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(denied_email_domains=[" Corp.Test "]))
    block = CLIENT_REGISTRY["hr"].directory
    assert block.denies("x@corp.test") and block.denies("x@MAIL.corp.test")
    assert not block.denies("x@notcorp.test") and not block.denies("x@corp.test.example")
