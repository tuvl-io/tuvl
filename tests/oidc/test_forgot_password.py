"""A person who forgot their password asks for a link with their address, a signed-in person changes
their own password, and a client or an administrator has a new link sent to a person who has one.

The provider's delivery of invitations sends every link; the answer to an ask never says whether the
address has an account."""

from __future__ import annotations

import datetime
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import iam_service
from tuvl.core.auth.models import IAMPasswordToken, IAMUser
from tuvl.core.oidc import directory, pages, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, register_client_from_dict
from tuvl.core.oidc.models import OIDCInvitation

from .conftest import CALLBACK, SECRET, Delivery, World, admin, client_doc, form_fields

HR = ("hr", SECRET)
ADA = "ada@corp.test"
PASSWORD = "pw-123456!"
NEW_PASSWORD = "a-new-password-1"
REQUEST = {
    "client_id": "hr",
    "redirect_uri": CALLBACK,
    "response_type": "code",
    "scope": "openid",
    "state": "s-1",
    "code_challenge": "c" * 43,
    "code_challenge_method": "S256",
}


def hr_doc(**block: Any) -> dict[str, Any]:
    return client_doc(directory={"create_users": True, "roles": ["employee"], **block})


@pytest.fixture
async def hub(world: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch) -> World:
    """A provider with a delivery; what runs after an answer reads the provider's database."""
    import tuvl.core.datasources.postgres as pg

    async def hub_rw() -> AsyncIterator[AsyncSession]:
        session = await world.hub_session()
        try:
            yield session
        finally:
            await session.close()

    monkeypatch.setattr(pg, "get_primary_rw_session", hub_rw)
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc())
    async with await world.hub_session() as db:
        await service.publish_catalogue(db, "hr", [{"name": "employee"}])
    return world


async def invitations(world: World) -> list[OIDCInvitation]:
    async with await world.hub_session() as db:
        rows = await db.exec(select(OIDCInvitation).order_by(OIDCInvitation.created_at))  # type: ignore[arg-type]
        return list(rows.all())


async def take(world: World, invitation_id: uuid.UUID) -> directory.InvitationLink | None:
    async with await world.hub_session() as db:
        return await directory.take_link(db, invitation_id)


async def ask(world: World, email: str = ADA, **more: Any) -> Any:
    return await world.hub.post("/auth/password/forgot", json={"email": email, **more})


async def set_password(world: World, token: str, password: str = NEW_PASSWORD) -> int:
    answer = await world.hub.post("/auth/password/set", json={"token": token, "password": password})
    return answer.status_code


async def signs_in(world: World, password: str, email: str = ADA) -> bool:
    answer = await world.hub.post("/auth/token", data={"username": email, "password": password})
    return answer.status_code == 200


async def token_of(world: World, email: str = ADA, password: str = PASSWORD) -> dict[str, str]:
    answer = await world.hub.post("/auth/token", data={"username": email, "password": password})
    assert answer.status_code == 200, answer.text
    return {"Authorization": f"Bearer {answer.json()['access_token']}"}


async def change(world: World, headers: dict[str, str], current: str, new: str) -> Any:
    return await world.hub.post(
        "/auth/password/change",
        json={"current_password": current, "new_password": new},
        headers=headers,
    )


async def made_by_hr(world: World, delivery: Delivery, *, signed_in: bool = True) -> str:
    """A person the client made; with *signed_in* they have set a password."""
    created = await world.hub.post("/oidc/users", json={"email": "mira@customer.test"}, auth=HR)
    assert created.status_code == 201, created.text
    if signed_in:
        link = await take(world, delivery.invitations[-1])
        assert link is not None and await set_password(world, link.token, PASSWORD) == 204
    return str(created.json()["id"])


# ── a person asks for a link ──────────────────────────────────────────────────


async def test_a_person_who_forgot_their_password_is_sent_a_link(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    answer = await ask(hub, "Ada@Corp.Test")
    assert answer.status_code == 202 and answer.content == b""
    (invitation,) = await invitations(hub)
    assert (invitation.reason, invitation.client_id) == ("forgot", None)
    assert invitation.expires_at - invitation.created_at == datetime.timedelta(hours=1)
    assert delivery.runs == [
        {
            "workflow": "send_invitation",
            "input": {"invitation_id": str(invitation.id)},
            "principal": None,
            "trigger": "invitation",
        }
    ]
    link = await take(hub, invitation.id)
    assert link is not None and (link.email, link.reason) == (ADA, "forgot")
    assert (link.client_id, link.client_name) == (None, None)
    assert link.expires_at.replace(tzinfo=None) == invitation.expires_at

    # the present password works until the link is used
    assert await signs_in(hub, PASSWORD)
    assert await set_password(hub, link.token) == 204
    assert await signs_in(hub, NEW_PASSWORD) and not await signs_in(hub, PASSWORD)
    assert await set_password(hub, link.token, "another-password-2") == 400


async def test_the_answer_is_the_same_whoever_the_address_belongs_to(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    async with await hub.hub_session() as db:
        await iam_service.create_user(db, email="invited@corp.test", password=None)
        off, _ = await iam_service.create_user(db, email="off@corp.test", password=PASSWORD)
        await iam_service.update_user(db, off.id, is_active=False)
        db.add(IAMUser(email="google@corp.test", federated_provider="google", federated_sub="g-1"))
        await db.commit()
    known = await ask(hub)
    assert len(delivery.runs) == 1
    for address in ("nobody@corp.test", "invited@corp.test", "off@corp.test", "google@corp.test"):
        answer = await ask(hub, address)
        assert (answer.status_code, answer.content) == (known.status_code, known.content)
        assert dict(answer.headers) == dict(known.headers)
    assert len(delivery.runs) == 1 and len(await invitations(hub)) == 1
    async with await hub.hub_session() as db:
        assert (await db.exec(select(IAMPasswordToken))).all() == []


async def test_one_person_is_sent_three_links_an_hour(hub: World, delivery: Delivery) -> None:
    await hub.hub_user()
    answers = [await ask(hub) for _ in range(5)]
    assert {a.status_code for a in answers} == {202}
    assert len(delivery.runs) == 3 and len(await invitations(hub)) == 3
    # an hour later there is room again
    async with await hub.hub_session() as db:
        for row in (await db.exec(select(OIDCInvitation))).all():
            row.created_at -= datetime.timedelta(minutes=61)
            db.add(row)
        await db.commit()
    assert (await ask(hub)).status_code == 202
    assert len(delivery.runs) == 4


async def test_a_later_ask_ends_no_link_and_using_one_ends_the_rest(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    await ask(hub)
    first = await take(hub, delivery.invitations[0])
    await ask(hub)
    assert await take(hub, delivery.invitations[0]) is None  # only the newest ask is sent
    second = await take(hub, delivery.invitations[1])
    assert first is not None and second is not None
    assert await set_password(hub, first.token) == 204
    assert await set_password(hub, second.token, "another-password-2") == 400


async def test_an_ask_ends_no_link_an_administrator_or_a_client_had_sent(
    hub: World, delivery: Delivery
) -> None:
    ada = await hub.hub_user()
    handed = await hub.hub.post(f"/auth/admin/users/{ada.id}/invite", headers=admin())
    assert handed.status_code == 200, handed.text
    user_id = await made_by_hr(hub, delivery)
    assert (await hub.hub.post(f"/oidc/users/{user_id}/password-link", auth=HR)).status_code == 200
    queued = delivery.invitations[-1]
    # anyone who knows the two addresses asks, and both asks are sent
    for address in (ADA, "mira@customer.test"):
        assert (await ask(hub, address)).status_code == 202
    for invitation_id in delivery.invitations[-2:]:
        assert await take(hub, invitation_id) is not None
    # the administrator's link still sets the password, and the client's is still sent
    assert await set_password(hub, handed.json()["token"]) == 204
    link = await take(hub, queued)
    assert link is not None and link.reason == "reset"


async def test_no_link_is_made_once_the_password_was_changed_or_a_link_was_used(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    await ask(hub)  # on its way, not taken yet
    assert (await change(hub, await token_of(hub), PASSWORD, NEW_PASSWORD)).status_code == 204
    assert await take(hub, delivery.invitations[0]) is None
    # a delivery step that runs again after its link was used sends no second one
    await ask(hub)
    link = await take(hub, delivery.invitations[1])
    assert link is not None and await set_password(hub, link.token, "another-password-2") == 204
    assert await take(hub, delivery.invitations[1]) is None
    async with await hub.hub_session() as db:
        assert None not in (await db.exec(select(IAMPasswordToken.used_at))).all()  # no open link


async def test_no_link_is_made_once_an_administrator_set_the_password(
    hub: World, delivery: Delivery
) -> None:
    ada = await hub.hub_user()
    await ask(hub)  # on its way, not taken yet
    changed = await hub.hub.patch(
        f"/auth/admin/users/{ada.id}", json={"password": NEW_PASSWORD}, headers=admin()
    )
    assert changed.status_code == 200, changed.text
    assert await take(hub, delivery.invitations[0]) is None

    await ask(hub)
    async with await hub.hub_session() as db:
        await iam_service.reset_admin(db, email=ADA, password=PASSWORD)
    assert await take(hub, delivery.invitations[1]) is None
    assert await signs_in(hub, PASSWORD)


async def test_a_new_password_by_link_lifts_the_wait_that_wrong_sign_ins_earned(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    for _ in range(iam_service.LOGIN_FREE_FAILURES + 3):
        assert not await signs_in(hub, "not-the-password")
    waiting = await hub.hub.post("/auth/token", data={"username": ADA, "password": PASSWORD})
    assert waiting.status_code == 429
    await ask(hub)
    link = await take(hub, delivery.invitations[0])
    assert link is not None and await set_password(hub, link.token) == 204
    assert await signs_in(hub, NEW_PASSWORD)


async def test_asks_made_while_the_queue_was_down_are_sent_by_the_next_one(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    delivery.down = True
    for _ in range(4):
        assert (await ask(hub)).status_code == 202
    assert delivery.runs == [] and len(await invitations(hub)) == 1
    delivery.down = False
    assert (await ask(hub)).status_code == 202
    (invitation,) = await invitations(hub)
    assert invitation.started_at is not None and len(delivery.runs) == 1
    assert await take(hub, invitation.id) is not None


async def test_one_person_is_sent_ten_links_a_day(hub: World, delivery: Delivery) -> None:
    await hub.hub_user()
    for _ in range(directory.FORGOT_LINKS_PER_DAY):
        iam_service.reset_login_throttle()  # the asking address is not what this test is about
        assert (await ask(hub)).status_code == 202
        async with await hub.hub_session() as db:  # the next ask comes an hour later
            for row in (await db.exec(select(OIDCInvitation))).all():
                row.created_at -= datetime.timedelta(minutes=61)
                db.add(row)
            await db.commit()
    assert len(delivery.runs) == directory.FORGOT_LINKS_PER_DAY
    assert (await ask(hub)).status_code == 202
    assert len(delivery.runs) == directory.FORGOT_LINKS_PER_DAY


async def test_the_answer_goes_out_before_anything_is_looked_up(
    hub: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl.core.auth import router as auth_router
    from tuvl.core.oidc import router as oidc_router

    later: list[tuple[str, str | None]] = []

    async def record(email: str, client_id: str | None) -> None:
        later.append((email, client_id))

    monkeypatch.setattr(auth_router, "send_forgot_link", record)
    monkeypatch.setattr(oidc_router, "send_forgot_link", record)
    await hub.hub_user()
    assert (await ask(hub, client_id="hr")).status_code == 202
    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    sent = await hub.hub.post("/oidc/forgot", data={**form_fields(page.text), "email": ADA})
    assert sent.status_code == 200 and pages.FORGOT_SENT in sent.text
    # the routes only queued the work: the answers were made without reading or storing anything
    assert later == [(ADA, "hr"), (ADA, "hr")] and await invitations(hub) == []


async def test_an_asking_address_is_stopped_after_ten_asks_whoever_it_asks_for(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    for i in range(iam_service.FORGOT_IP_ASKS):
        assert (await ask(hub, f"nobody{i}@corp.test")).status_code == 202
    for address in (ADA, "nobody@corp.test"):
        answer = await ask(hub, address)
        assert answer.status_code == 429
        assert 0 < int(answer.headers["retry-after"]) <= iam_service.LOGIN_IP_WINDOW_SECONDS
    assert delivery.runs == []


async def test_what_is_not_an_address_is_refused_before_anything_is_looked_up(
    hub: World, delivery: Delivery
) -> None:
    for wrong in ("ada", "ada@corp", "a b@corp.test", "ada@corp.test\r\nBcc: x@y.test"):
        answer = await ask(hub, wrong)
        assert answer.status_code == 422, wrong
        assert wrong not in answer.text
    assert delivery.runs == []


async def test_malformed_text_is_refused_the_same_whoever_has_an_account(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    headers = {"content-type": "application/json"}
    for known, unknown in (
        (r'{"email": "ada\ud800@corp.test"}', r'{"email": "nobody\ud800@corp.test"}'),
        (r'{"email": "ada\u0000@corp.test"}', r'{"email": "nobody\u0000@corp.test"}'),
        *(
            tuple(f'{{"email": "{who}", "client_id": "{bad}"}}' for who in (ADA, "no@corp.test"))
            for bad in (r"h\ud800r", r"h\u0000r")
        ),
    ):
        answers = [
            await hub.hub.post("/auth/password/forgot", content=body, headers=headers)
            for body in (known, unknown)
        ]
        assert [a.status_code for a in answers] == [422, 422], known
        assert answers[0].content == answers[1].content
    assert delivery.runs == []


async def test_the_sign_in_form_refuses_a_malformed_address_like_a_wrong_one(hub: World) -> None:
    page = await hub.hub.get("/oidc/authorize", params=REQUEST)
    form = {**form_fields(page.text), "email": "ada\0@corp.test", "password": PASSWORD}
    answer = await hub.hub.post("/oidc/login", data=form)
    assert answer.status_code == 401 and "Incorrect email or password." in answer.text


async def test_an_application_without_a_delivery_says_so_for_every_address(world: World) -> None:
    await world.hub_user()
    for address in (ADA, "nobody@corp.test"):
        answer = await ask(world, address)
        assert answer.status_code == 409
        assert answer.json() == {"detail": "This application sends no set-password links."}
    assert await invitations(world) == []


async def test_the_application_the_person_came_from_is_named_and_uses_none_of_its_hour(
    hub: World, delivery: Delivery
) -> None:
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(max_invitations_per_hour=1))
    await hub.hub_user()
    for _ in range(2):
        assert (await ask(hub, client_id="hr")).status_code == 202
    link = await take(hub, delivery.invitations[-1])
    assert link is not None
    assert (link.client_id, link.client_name, link.reason) == ("hr", "HR module", "forgot")
    created = await hub.hub.post("/oidc/users", json={"email": "mira@customer.test"}, auth=HR)
    assert created.status_code == 201, created.text


async def test_an_application_nobody_registered_is_left_out(hub: World, delivery: Delivery) -> None:
    await hub.hub_user()
    assert (await ask(hub, client_id="no-such-client")).status_code == 202
    (invitation,) = await invitations(hub)
    assert invitation.client_id is None and invitation.reason == "forgot"


async def test_neither_the_answer_nor_the_logs_hold_the_link_or_the_address(
    hub: World, delivery: Delivery, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    await hub.hub_user()
    answers = [await ask(hub), await ask(hub, "nobody@corp.test")]
    link = await take(hub, delivery.invitations[0])
    assert link is not None
    for answer in answers:
        assert link.token not in answer.text and "corp.test" not in answer.text
    # what the engine writes; the test database's driver logs its own statements at this level
    ours = "\n".join(
        r.getMessage()
        for r in caplog.records
        if r.name.split(".")[0] not in ("aiosqlite", "sqlalchemy")
    )
    assert link.token not in ours and "corp.test" not in ours
    assert "oidc.forgot.asked" in ours and "oidc.forgot.nothing_sent" in ours
    for run in delivery.runs:
        assert set(run["input"]) == {"invitation_id"}


async def test_a_person_whose_password_went_meanwhile_is_sent_nothing(
    hub: World, delivery: Delivery
) -> None:
    user = await hub.hub_user()
    await ask(hub)
    async with await hub.hub_session() as db:
        row = await iam_service.get_user_by_id(db, user.id)
        assert row is not None
        row.hashed_password, row.federated_provider, row.federated_sub = None, "google", "g-1"
        db.add(row)
        await db.commit()
    assert await take(hub, delivery.invitations[0]) is None


# ── a signed-in person changes their own password ─────────────────────────────


async def test_a_signed_in_person_changes_their_password_and_every_session_ends(
    hub: World, delivery: Delivery
) -> None:
    user = await hub.hub_user()
    headers, other = await token_of(hub), await token_of(hub)
    async with await hub.hub_session() as db:
        open_link, _ = await iam_service.issue_password_token(db, user.id)
    answer = await change(hub, headers, PASSWORD, NEW_PASSWORD)
    assert answer.status_code == 204 and answer.content == b""
    for held in (headers, other):
        assert (await hub.hub.get("/auth/me", headers=held)).status_code == 401
    assert await signs_in(hub, NEW_PASSWORD) and not await signs_in(hub, PASSWORD)
    # a link that was open before the change is not a way around it
    assert await set_password(hub, open_link, "another-password-2") == 400


async def test_a_wrong_present_password_changes_nothing_and_counts_like_a_wrong_sign_in(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    headers = await token_of(hub)
    for _ in range(iam_service.LOGIN_FREE_FAILURES + 1):
        answer = await change(hub, headers, "not-the-password", NEW_PASSWORD)
        assert answer.status_code == 400
        assert answer.json() == {"detail": "The present password is not correct."}
    waiting = await change(hub, headers, PASSWORD, NEW_PASSWORD)
    assert waiting.status_code == 429 and int(waiting.headers["retry-after"]) > 0
    async with await hub.hub_session() as db:
        assert await iam_service.unlock_login(db, ADA)
    assert (await hub.hub.get("/auth/me", headers=headers)).status_code == 200
    assert await signs_in(hub, PASSWORD) and not await signs_in(hub, NEW_PASSWORD)


@pytest.mark.parametrize(
    ("new", "fragment"),
    [("short", "at least 8"), (PASSWORD, "differ from the present one"), ("x" * 73, "at most 72")],
)
async def test_a_new_password_that_breaks_the_rule_is_refused(
    hub: World, delivery: Delivery, new: str, fragment: str
) -> None:
    await hub.hub_user()
    headers = await token_of(hub)
    answer = await change(hub, headers, PASSWORD, new)
    assert answer.status_code == 422 and fragment in answer.json()["detail"]
    assert await signs_in(hub, PASSWORD)


async def test_an_account_without_a_password_here_has_none_to_change(
    hub: World, delivery: Delivery
) -> None:
    async with await hub.hub_session() as db:
        user = IAMUser(email="google@corp.test", federated_provider="google", federated_sub="g-1")
        db.add(user)
        await db.commit()
        headers = {"Authorization": f"Bearer {await iam_service.build_token_for_user(db, user)}"}
    answer = await change(hub, headers, PASSWORD, NEW_PASSWORD)
    assert answer.status_code == 409
    assert "signs in through google" in answer.json()["detail"]


async def test_changing_a_password_wants_a_persons_token(hub: World, delivery: Delivery) -> None:
    await hub.hub_user()
    body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert (await hub.hub.post("/auth/password/change", json=body)).status_code == 401
    # a token that is nobody's (an administrator's script) has no password to change
    assert (await change(hub, admin(), PASSWORD, NEW_PASSWORD)).status_code == 409
    assert await signs_in(hub, PASSWORD)


# ── a client or an administrator has a new link sent ──────────────────────────


async def test_a_client_has_a_new_link_sent_to_a_person_it_made_who_has_signed_in(
    hub: World, delivery: Delivery
) -> None:
    user_id = await made_by_hr(hub, delivery)
    # an invitation is still refused for them, as before
    again = await hub.hub.post(f"/oidc/users/{user_id}/invite", auth=HR)
    assert again.status_code == 409 and "signed in already" in again.text

    answer = await hub.hub.post(f"/oidc/users/{user_id}/password-link", auth=HR)
    assert answer.status_code == 200, answer.text
    assert answer.headers["cache-control"] == "no-store"
    invitation = (await invitations(hub))[-1]
    assert (invitation.reason, invitation.client_id) == ("reset", "hr")
    assert answer.json() == {
        "id": user_id,
        "state": "active",
        "link_expires_at": invitation.expires_at.isoformat(),
    }
    assert invitation.expires_at - invitation.created_at == datetime.timedelta(hours=24)
    link = await take(hub, delivery.invitations[-1])
    assert link is not None
    assert (link.reason, link.client_id, link.email) == ("reset", "hr", "mira@customer.test")
    assert link.token not in answer.text
    assert await signs_in(hub, PASSWORD, "mira@customer.test")
    assert await set_password(hub, link.token) == 204
    assert await signs_in(hub, NEW_PASSWORD, "mira@customer.test")


async def test_the_clients_link_takes_its_lifetime_and_refuses_what_it_does_not_know(
    hub: World, delivery: Delivery
) -> None:
    user_id = await made_by_hr(hub, delivery)
    path = f"/oidc/users/{user_id}/password-link"
    answer = await hub.hub.post(path, json={"ttl_hours": 2}, auth=HR)
    assert answer.status_code == 200, answer.text
    invitation = (await invitations(hub))[-1]
    assert invitation.expires_at - invitation.created_at == datetime.timedelta(hours=2)
    for wrong in ({"ttl_hours": 0}, {"ttl_hours": 721}, {"invite_ttl_hours": 2}):
        assert (await hub.hub.post(path, json=wrong, auth=HR)).status_code == 422
    assert (await hub.hub.post(path)).status_code == 401
    assert (await hub.hub.post(path, auth=("hr", "wrong-secret"))).status_code == 401


async def test_a_person_who_has_not_signed_in_is_invited_again_instead(
    hub: World, delivery: Delivery
) -> None:
    user_id = await made_by_hr(hub, delivery, signed_in=False)
    answer = await hub.hub.post(f"/oidc/users/{user_id}/password-link", auth=HR)
    assert answer.status_code == 409 and "invite them again" in answer.text
    assert len(delivery.runs) == 1


async def test_the_clients_link_is_for_the_people_it_made_and_uses_its_hour(
    hub: World, delivery: Delivery
) -> None:
    ada = await hub.hub_user()
    answer = await hub.hub.post(f"/oidc/users/{ada.id}/password-link", auth=HR)
    assert answer.status_code == 404

    user_id = await made_by_hr(hub, delivery)  # the invitation is the first of the hour
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc(max_invitations_per_hour=2))
    path = f"/oidc/users/{user_id}/password-link"
    assert (await hub.hub.post(path, auth=HR)).status_code == 200
    limited = await hub.hub.post(path, auth=HR)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    assert len(delivery.runs) == 2


async def test_the_clients_link_needs_write_access_an_allowed_domain_and_a_password(
    hub: World, delivery: Delivery
) -> None:
    user_id = await made_by_hr(hub, delivery)
    path = f"/oidc/users/{user_id}/password-link"
    for doc in (
        hr_doc(denied_email_domains=["customer.test"]),
        client_doc(directory={"roles": ["employee"]}),  # may give roles, not create or invite
    ):
        CLIENT_REGISTRY.clear()
        register_client_from_dict(doc)
        assert (await hub.hub.post(path, auth=HR)).status_code == 403
    CLIENT_REGISTRY.clear()
    register_client_from_dict(hr_doc())
    async with await hub.hub_session() as db:
        row = await iam_service.get_user_by_id(db, uuid.UUID(user_id))
        assert row is not None
        row.hashed_password, row.federated_provider, row.federated_sub = None, "google", "g-9"
        db.add(row)
        await db.commit()
    answer = await hub.hub.post(path, auth=HR)
    assert answer.status_code == 409 and "another provider" in answer.text
    assert len(delivery.runs) == 1


async def test_a_person_switched_off_is_sent_no_link(hub: World, delivery: Delivery) -> None:
    user_id = await made_by_hr(hub, delivery)
    async with await hub.hub_session() as db:
        await iam_service.update_user(db, uuid.UUID(user_id), is_active=False)
    answer = await hub.hub.post(f"/oidc/users/{user_id}/password-link", auth=HR)
    assert answer.status_code == 409 and "switched off" in answer.text


async def test_an_administrators_link_says_whether_it_is_a_first_password_or_a_new_one(
    hub: World, delivery: Delivery
) -> None:
    ada = await hub.hub_user()
    async with await hub.hub_session() as db:
        invited, _ = await iam_service.create_user(db, email="invited@corp.test", password=None)
    for user, reason in ((ada, "reset"), (invited, "invitation")):
        answer = await hub.hub.post(
            f"/auth/admin/users/{user.id}/invite", json={"deliver": True}, headers=admin()
        )
        assert answer.status_code == 200, answer.text
        link = await take(hub, delivery.invitations[-1])
        assert link is not None and (link.reason, link.client_id) == (reason, None)


# ── the provider's own pages ──────────────────────────────────────────────────


async def test_the_sign_in_page_links_to_the_forgot_page_when_links_can_be_sent(
    hub: World, delivery: Delivery, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = await hub.hub.get("/oidc/authorize", params=REQUEST)
    assert page.status_code == 200
    assert 'href="/oidc/forgot?client_id=hr&amp;redirect_uri=' in page.text
    assert ">Forgot password?</a>" in page.text

    monkeypatch.setattr("tuvl.core.config.settings.tuvl_oidc_invite_workflow", "")
    page = await hub.hub.get("/oidc/authorize", params=REQUEST)
    assert page.status_code == 200 and "Forgot password?" not in page.text


async def test_the_forgot_page_sends_the_link_and_leads_back_to_the_sign_in(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    assert page.status_code == 200 and 'action="/oidc/forgot"' in page.text
    assert "form-action 'self'" in page.headers["content-security-policy"]
    assert page.headers["cache-control"] == "no-store"
    fields = form_fields(page.text)
    assert {k: fields[k] for k in REQUEST} == REQUEST and fields["csrf"]

    sent = await hub.hub.post("/oidc/forgot", data={**fields, "email": ADA})
    assert sent.status_code == 200 and pages.FORGOT_SENT in sent.text
    assert ADA not in sent.text
    assert 'href="/oidc/authorize?client_id=hr&amp;redirect_uri=' in sent.text
    (invitation,) = await invitations(hub)
    assert (invitation.reason, invitation.client_id) == ("forgot", "hr")
    link = await take(hub, delivery.invitations[0])
    assert link is not None and link.email == ADA

    # the same page for an address nobody has, and nothing is sent
    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    other = await hub.hub.post(
        "/oidc/forgot", data={**form_fields(page.text), "email": "nobody@corp.test"}
    )
    assert (other.status_code, other.text) == (sent.status_code, sent.text)
    assert len(delivery.runs) == 1


async def test_the_forgot_page_leaves_an_open_sign_in_form_working(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    form = form_fields((await hub.hub.get("/oidc/authorize", params=REQUEST)).text)
    assert (await hub.hub.get("/oidc/forgot", params=REQUEST)).status_code == 200
    answer = await hub.hub.post("/oidc/login", data={**form, "email": ADA, "password": PASSWORD})
    assert answer.status_code == 303, answer.text


async def test_the_forgot_page_without_a_sign_in_to_return_to(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    page = await hub.hub.get("/oidc/forgot")
    assert page.status_code == 200 and "Back to sign-in" not in page.text
    sent = await hub.hub.post("/oidc/forgot", data={**form_fields(page.text), "email": ADA})
    assert sent.status_code == 200 and "Back to sign-in" not in sent.text
    (invitation,) = await invitations(hub)
    assert invitation.client_id is None


async def test_a_forgot_form_from_elsewhere_or_not_an_address_sends_nothing(
    hub: World, delivery: Delivery
) -> None:
    await hub.hub_user()
    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    fields = form_fields(page.text)
    forged = await hub.hub.post("/oidc/forgot", data={**fields, "csrf": "guessed", "email": ADA})
    assert forged.status_code == 400 and "The form expired" in forged.text
    hub.hub.cookies.clear()
    bare = await hub.hub.post("/oidc/forgot", data={**fields, "email": ADA})
    assert bare.status_code == 400

    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    wrong = await hub.hub.post(
        "/oidc/forgot", data={**form_fields(page.text), "email": "<b>not an address</b>"}
    )
    assert wrong.status_code == 422 and "Enter an email address." in wrong.text
    assert "not an address" not in wrong.text
    assert delivery.runs == []


async def test_the_forgot_page_of_a_provider_without_a_delivery_says_so(world: World) -> None:
    await world.hub_user()
    page = await world.hub.get("/oidc/forgot", params=REQUEST)
    sent = await world.hub.post("/oidc/forgot", data={"csrf": "x", "email": ADA})
    for answer in (page, sent):
        assert answer.status_code == 409 and "sends no set-password links" in answer.text
        assert "<form" not in answer.text and "set-cookie" not in answer.headers
    assert await invitations(world) == []


async def test_the_forgot_page_stops_an_address_that_asks_too_often(
    hub: World, delivery: Delivery
) -> None:
    for _ in range(iam_service.FORGOT_IP_ASKS):
        assert (await ask(hub, "nobody@corp.test")).status_code == 202
    page = await hub.hub.get("/oidc/forgot", params=REQUEST)
    stopped = await hub.hub.post("/oidc/forgot", data={**form_fields(page.text), "email": ADA})
    assert stopped.status_code == 429 and int(stopped.headers["retry-after"]) > 0
    assert "Too many requests" in stopped.text and delivery.runs == []
