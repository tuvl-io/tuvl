"""People a client makes at the provider, and the invitations the provider delivers itself.

A client with ``write`` access to a directory (see :mod:`tuvl.core.oidc.access`; a file gives it ``write``
on ``default`` with ``spec.directory.create_users``) may create a person there, have them invited and
remove people it made; with any access it reads the people it made or whose roles it gave, and gives and
takes the roles named in ``assignable_roles`` (the ``/oidc/users`` routes). The set-password link never reaches the client: the provider queues a
run of the workflow named by ``TUVL_OIDC_INVITE_WORKFLOW`` with the invitation's id, and that workflow's
agent takes the link (``tuvl.iam.take_invitation``) and sends it. The run's stored input holds the id only.

The same delivery sends a new link to a person who has a password already: one a client or an administrator
asks for (``reset``), and one the person asks for with their address (``forgot``, :func:`forgot_password`).
"""

from __future__ import annotations

import datetime
import hashlib
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import directories, iam_service
from tuvl.core.auth.models import IAMPasswordToken, IAMUser, IAMUserRole
from tuvl.core.config import settings
from tuvl.core.logger import logger
from tuvl.core.oidc import access, service
from tuvl.core.oidc.clients import CLIENT_REGISTRY, OIDCClient
from tuvl.core.oidc.models import OIDCInvitation, OIDCUserAppRole
from tuvl.core.oidc.stored_clients import find_client

#: the ``trigger`` of a delivery run
DELIVERY_TRIGGER = "invitation"
NAME_MAX = 100
#: ASCII only, and nothing a mail header could be split on: the address goes to a mail sender
_EMAIL_RE = re.compile(
    r"^(?=.{3,254}$)[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_KEEP = datetime.timedelta(days=90)
_HOUR = datetime.timedelta(hours=1)
#: why a link is sent (``OIDCInvitation.reason``)
INVITATION, RESET, FORGOT = "invitation", "reset", "forgot"
#: how long the link a person asked for works, and how many one person is sent in an hour
FORGOT_LINK_HOURS = 1
FORGOT_LINKS_PER_HOUR = 3
FORGOT_LINKS_PER_DAY = 10


def is_address(value: str) -> bool:
    """Whether *value* is an email address a link may be sent to."""
    return _EMAIL_RE.match(value) is not None


class DirectoryError(Exception):
    """A refusal, answered with *status* and *detail*."""

    def __init__(self, status: int, detail: str, *, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


# ── Delivery ──────────────────────────────────────────────────────────────────


def delivery_problem() -> str | None:
    """Why an invitation cannot be handed to the delivery workflow now (``None``: it can)."""
    if not settings.tuvl_oidc_issuer:
        return "this application is not an OpenID provider (TUVL_OIDC_ISSUER is not set)"
    name = settings.tuvl_oidc_invite_workflow.strip()
    if not name:
        return "TUVL_OIDC_INVITE_WORKFLOW is not set"
    from tuvl.runtime.host import get_host, unavailable_reasons

    try:
        doc = get_host().registry().get(name)
    except RuntimeError:
        return "the workflow runtime is not started"
    if doc is None:
        return f"workflow '{name}' (TUVL_OIDC_INVITE_WORKFLOW) is not loaded"
    if not doc.enabled:
        return f"workflow '{name}' is disabled"
    http = doc.spec.trigger.active_http
    if http is not None and http.public:
        return f"workflow '{name}' has a public http trigger: anyone could have links sent"
    reasons = unavailable_reasons(doc)
    return f"workflow '{name}' is unavailable: {'; '.join(reasons)}" if reasons else None


def check_delivery_at_boot() -> None:
    """Say at start that invitations cannot be delivered, when a client may create users or the
    workflow is named: the first call would otherwise be where it shows."""
    wanted = settings.tuvl_oidc_invite_workflow.strip() or any(
        c.directory.create_users for c in CLIENT_REGISTRY.values()
    )
    problem = delivery_problem() if wanted else None
    if problem:
        logger.error("oidc.invitation.no_delivery", reason=problem)


async def _queue_run(invitation_id: uuid.UUID) -> uuid.UUID:
    from tuvl.runtime.host import get_host

    host = get_host()
    doc = host.registry().get(settings.tuvl_oidc_invite_workflow.strip())
    if doc is None:
        raise LookupError("the delivery workflow is not loaded")
    return await host.enqueue(
        doc, {"invitation_id": str(invitation_id)}, principal=None, trigger=DELIVERY_TRIGGER
    )


async def _hand_over(db: AsyncSession, invitation: OIDCInvitation) -> None:
    """Queue the delivery run of *invitation*, once: a repeated call that arrives while the first is
    still here waits for it and finds the run queued. The invitation is stored first, so a failure
    here leaves one that the same call, repeated, hands over."""
    invitation_id, user_id = invitation.id, invitation.user_id
    held = (
        await db.exec(
            select(OIDCInvitation)
            .where(OIDCInvitation.id == invitation_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).first()
    if held is None or held.started_at is not None:
        await db.commit()
        return
    try:
        run_id = await _queue_run(invitation_id)
    except Exception as exc:
        await db.commit()
        logger.error(
            "oidc.invitation.not_handed_over",
            invitation_id=str(invitation_id),
            user_id=str(user_id),
            error=f"{type(exc).__name__}: {exc}"[:300],
        )
        raise DirectoryError(
            503, "the invitation is recorded but could not be handed to delivery: repeat the call"
        ) from exc
    held.started_at = service.now()
    await db.commit()
    logger.info(
        "oidc.invitation.handed_over",
        invitation_id=str(invitation_id),
        user_id=str(user_id),
        run_id=str(run_id),
    )


def _require_delivery() -> None:
    problem = delivery_problem()
    if problem:
        logger.error("oidc.invitation.no_delivery", reason=problem)
        raise DirectoryError(409, "the provider has no delivery of invitations set up")


# ── Invitations ───────────────────────────────────────────────────────────────


def pending(user: IAMUser) -> bool:
    """Not signed in yet: no password and no outside provider."""
    return user.hashed_password is None and user.federated_provider is None


def state_of(user: IAMUser) -> str:
    if not user.is_active:
        return "off"
    return "invited" if pending(user) else "active"


async def latest_invitation(
    db: AsyncSession, user_id: uuid.UUID, *, forgot: bool = False
) -> OIDCInvitation | None:
    """The newest invitation a client or an administrator asked for; with *forgot* the newest the person
    asked for themself. The two never replace each other: an ask that needs nothing but an address must
    not stop a link someone with authority had sent."""
    asked = col(OIDCInvitation.reason) == FORGOT
    rows = await db.exec(
        select(OIDCInvitation)
        .where(OIDCInvitation.user_id == user_id, asked if forgot else ~asked)
        .order_by(col(OIDCInvitation.created_at).desc(), col(OIDCInvitation.id).desc())
        .limit(1)
    )
    return rows.first()


async def _one_at_a_time(db: AsyncSession, what: str) -> None:
    """Hold *what* until this transaction ends, so calls arriving together count one after the other
    (PostgreSQL)."""
    connection = await db.connection()
    if connection.dialect.name == "postgresql":
        key = hashlib.sha256(what.encode()).digest()[:8]
        await connection.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": int.from_bytes(key, "big", signed=True)},
        )


async def _check_limit(db: AsyncSession, client: OIDCClient) -> None:
    """Refuse when *client* has used its hour. The caller stores its invitation in this transaction:
    until then other calls of the client wait, so calls arriving together cannot all find room
    (PostgreSQL). A link a person asked for themself is not the client's and uses none of its hour."""
    await _one_at_a_time(db, f"oidc-invitations:{client.client_id}")
    since = service.now() - _HOUR
    row = (
        await db.exec(
            select(func.count(), func.min(OIDCInvitation.created_at)).where(
                OIDCInvitation.client_id == client.client_id,
                col(OIDCInvitation.reason) != FORGOT,
                col(OIDCInvitation.created_at) > since,
            )
        )
    ).one()
    count, oldest = int(row[0]), row[1]
    if count < client.directory.max_invitations_per_hour:
        return
    wait = max(1, int((oldest + _HOUR - service.now()).total_seconds()) + 1) if oldest else 60
    logger.warning("oidc.directory.limit", client_id=client.client_id, invitations=count)
    raise DirectoryError(
        429, "this client has sent its invitations for this hour", retry_after=wait
    )


def _new_invitation(
    db: AsyncSession,
    user_id: uuid.UUID,
    client_id: str | None,
    ttl_hours: int,
    reason: str = INVITATION,
) -> OIDCInvitation:
    at = service.now()
    invitation = OIDCInvitation(
        user_id=user_id,
        client_id=client_id,
        created_at=at,
        expires_at=at + datetime.timedelta(hours=ttl_hours),
        reason=reason,
    )
    db.add(invitation)
    return invitation


async def _forget_old(db: AsyncSession) -> None:
    await db.exec(
        delete(OIDCInvitation).where(col(OIDCInvitation.created_at) < service.now() - _KEEP)
    )


# ── What a client may do ──────────────────────────────────────────────────────


def _clean_name(value: str | None, what: str) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if len(value) > NAME_MAX or any(unicodedata.category(c).startswith("C") for c in value):
        raise DirectoryError(
            422, f"{what} must be at most {NAME_MAX} characters, without control characters"
        )
    return value or None


async def _made_by(
    db: AsyncSession, client: OIDCClient, user_id: uuid.UUID, *, lock: bool = False
) -> IAMUser:
    """The person, when *client* made them. With *lock* the row is held until the transaction ends:
    a password set or a role given in the meantime waits, and is then seen or finds the person gone."""
    if lock:
        found = await db.exec(
            select(IAMUser)
            .where(IAMUser.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        user = found.first()
    else:
        user = await iam_service.get_user_by_id(db, user_id)
    if (
        user is None
        or user.created_by_client != client.client_id
        or await access.access_of(db, client, user.directory) is None
    ):
        raise DirectoryError(404, "User not found.")
    return user


async def _may_write(db: AsyncSession, client: OIDCClient, user: IAMUser) -> None:
    """The person's directory is one *client* has ``write`` access to (the person is already visible)."""
    if await access.access_of(db, client, user.directory) != access.WRITE:
        raise DirectoryError(403, "this client may not create users")


async def visible(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID) -> IAMUser:
    """The person, when *client* made them or they hold one of its roles and is in a directory it has
    access to; a 404 otherwise, the same for a person who does not exist."""
    user = await iam_service.get_user_by_id(db, user_id)
    if (
        user is not None
        and await access.access_of(db, client, user.directory) is not None
        and (
            user.created_by_client == client.client_id
            or await service.roles_for(db, user.id, client.client_id)
        )
    ):
        return user
    raise DirectoryError(404, "User not found.")


async def describe(db: AsyncSession, client: OIDCClient, user: IAMUser) -> dict[str, Any]:
    # an invitation of a person the client did not make is not its to know about
    own = user.created_by_client == client.client_id
    invitation = await latest_invitation(db, user.id) if own and pending(user) else None
    return {
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "state": state_of(user),
        "invite_expires_at": invitation.expires_at if invitation else None,
        "roles": await service.roles_for(db, user.id, client.client_id),
    }


async def _target_directory(db: AsyncSession, client: OIDCClient, directory_id: str | None) -> str:
    """The directory a new person goes into: the one named, or the only one *client* may write to."""
    writable = await access.writable(db, client)
    if directory_id is None:
        if not writable:
            raise DirectoryError(403, "this client may not create users")
        if len(writable) > 1:
            raise DirectoryError(
                422, "this client may create users in several directories: name one in 'directory'"
            )
        return writable[0]
    if directory_id not in writable:
        raise DirectoryError(403, "this client may not create users in that directory")
    return directory_id


async def create_person(
    db: AsyncSession,
    client: OIDCClient,
    *,
    email: str,
    first_name: str | None,
    last_name: str | None,
    roles: list[str],
    ttl_hours: int,
    directory_id: str | None = None,
) -> tuple[IAMUser, bool]:
    """Create a person without a password in a directory *client* may write to, give them *roles* and
    have them invited. The second value is false when the same client had already made this address in
    that directory and the person has not signed in yet: nothing is sent then, unless the earlier call
    never reached delivery."""
    directory = client.directory
    target = await _target_directory(db, client, directory_id)
    email = iam_service.normalize_email(email)
    if not _EMAIL_RE.fullmatch(email):
        raise DirectoryError(422, "email is not an address this provider can invite")
    first_name, last_name = (
        _clean_name(first_name, "first_name"),
        _clean_name(last_name, "last_name"),
    )
    wanted = sorted(set(roles))
    outside = [r for r in wanted if r not in directory.roles]
    if outside:
        raise DirectoryError(403, f"this client may not give the role(s): {', '.join(outside)}")
    if directory.denies(email):
        raise DirectoryError(403, "this client may not create an address in that domain")
    _require_delivery()
    for role in wanted:
        try:
            await service._known_role(db, client.client_id, role)
        except LookupError as exc:
            raise DirectoryError(409, str(exc)) from exc

    existing = await iam_service.get_user_by_login(db, email)
    if existing is None:
        await _check_limit(db, client)
        await _forget_old(db)
        # held until the commit: a directory being removed waits for this person
        if not await directories.usable(db, target):
            raise DirectoryError(403, "this client may not create users")
        user = IAMUser(
            directory=target,
            email=email,
            first_name=first_name,
            last_name=last_name,
            is_active=True,
            email_verified=True,
            created_by_client=client.client_id,
        )
        db.add(user)
        try:
            await db.flush()
        except IntegrityError:
            # a call that arrived together made this address: answer as for one that was there
            await db.rollback()
            existing = await iam_service.get_user_by_login(db, email)
            if existing is None:
                raise DirectoryError(409, "this address is taken") from None
        else:
            for role in wanted:
                db.add(
                    OIDCUserAppRole(
                        user_id=user.id,
                        client_id=client.client_id,
                        role=role,
                        given_by=service.giver("client", client.client_id),
                        given_at=service.now(),
                    )
                )
            invitation = _new_invitation(db, user.id, client.client_id, ttl_hours)
            await db.commit()
            logger.info(
                "oidc.directory.user_created",
                client_id=client.client_id,
                user_id=str(user.id),
                roles=wanted,
            )
            await _hand_over(db, invitation)
            return user, True

    if (
        existing.created_by_client != client.client_id
        or not pending(existing)
        or existing.directory != target
    ):
        # counted, and refused as any call when the hour is used: no asking without end; the same
        # answer whatever directory the person is in
        await _check_limit(db, client)
        at = service.now()
        db.add(OIDCInvitation(client_id=client.client_id, created_at=at, expires_at=at))
        await db.commit()
        raise DirectoryError(409, "this address is taken")
    latest = await latest_invitation(db, existing.id)
    if latest is None:
        await _check_limit(db, client)
        latest = _new_invitation(db, existing.id, client.client_id, ttl_hours)
        await db.commit()
    if latest.started_at is None and existing.is_active:
        await _hand_over(db, latest)
    return existing, False


async def _has_roles_elsewhere(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID) -> bool:
    """What an administrator or another client gave since: not this client's to delete."""
    provider_role = await db.exec(
        select(IAMUserRole.role_id).where(IAMUserRole.user_id == user_id).limit(1)
    )
    other_client = await db.exec(
        select(OIDCUserAppRole.role)
        .where(OIDCUserAppRole.user_id == user_id, OIDCUserAppRole.client_id != client.client_id)
        .limit(1)
    )
    return provider_role.first() is not None or other_client.first() is not None


async def invite_again(
    db: AsyncSession, client: OIDCClient, user_id: uuid.UUID, ttl_hours: int
) -> OIDCInvitation:
    """A new invitation for a person *client* made who has not signed in yet. One that an earlier
    call stored and could not hand to delivery is handed over in its place."""
    user = await _made_by(db, client, user_id)
    await _may_write(db, client, user)
    if not pending(user):
        raise DirectoryError(409, "this person has signed in already")
    if not user.is_active:
        raise DirectoryError(409, "this person is switched off")
    if client.directory.denies(user.email):
        raise DirectoryError(403, "this client may not invite an address in that domain")
    _require_delivery()
    latest = await latest_invitation(db, user.id)
    if (
        latest is None
        or latest.client_id != client.client_id
        or latest.reason != INVITATION
        or latest.started_at is not None
        or latest.expires_at <= service.now()
    ):
        await _check_limit(db, client)
        await _forget_old(db)
        latest = _new_invitation(db, user.id, client.client_id, ttl_hours)
        await db.commit()
        logger.info(
            "oidc.directory.invited_again", client_id=client.client_id, user_id=str(user.id)
        )
    await _hand_over(db, latest)
    return latest


async def reset_by_client(
    db: AsyncSession, client: OIDCClient, user_id: uuid.UUID, ttl_hours: int
) -> OIDCInvitation:
    """A new set-password link for a person *client* made who has a password already. Their present
    password works until they use the link. It uses the client's hour like an invitation."""
    user = await _made_by(db, client, user_id)
    await _may_write(db, client, user)
    if pending(user):
        raise DirectoryError(409, "this person has not signed in yet: invite them again")
    if user.hashed_password is None:
        raise DirectoryError(409, "this person signs in through another provider")
    if not user.is_active:
        raise DirectoryError(409, "this person is switched off")
    if client.directory.denies(user.email):
        raise DirectoryError(403, "this client may not invite an address in that domain")
    _require_delivery()
    latest = await latest_invitation(db, user.id)
    if (
        latest is None
        or latest.client_id != client.client_id
        or latest.reason != RESET
        or latest.started_at is not None
        or latest.expires_at <= service.now()
    ):
        await _check_limit(db, client)
        await _forget_old(db)
        latest = _new_invitation(db, user.id, client.client_id, ttl_hours, RESET)
        await db.commit()
        logger.info("oidc.directory.reset", client_id=client.client_id, user_id=str(user.id))
    await _hand_over(db, latest)
    return latest


async def remove_person(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID) -> None:
    """Remove a person *client* made who has not signed in yet (a wrong address)."""
    user = await _made_by(db, client, user_id, lock=True)
    await _may_write(db, client, user)
    if not pending(user):
        raise DirectoryError(409, "this person has signed in: an administrator removes them")
    if await _has_roles_elsewhere(db, client, user.id):
        raise DirectoryError(
            409, "this person holds roles outside this client: an administrator removes them"
        )
    # not left to the foreign keys: a database made before they cascaded refuses the delete
    await db.exec(delete(OIDCUserAppRole).where(col(OIDCUserAppRole.user_id) == user.id))
    await db.exec(delete(IAMPasswordToken).where(col(IAMPasswordToken.user_id) == user.id))
    await iam_service.delete_user(db, user.id)
    logger.info("oidc.directory.user_removed", client_id=client.client_id, user_id=str(user_id))


def _own_role(client: OIDCClient, role: str) -> None:
    if role not in client.directory.roles:
        raise DirectoryError(403, f"this client may not give or take the role {role!r}")


async def give_role(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID, role: str) -> None:
    _own_role(client, role)
    user = await visible(db, client, user_id)
    try:
        given = await service.assign_app_role(
            db, user.id, client.client_id, role, given_by=service.giver("client", client.client_id)
        )
    except LookupError as exc:
        raise DirectoryError(409, str(exc)) from exc
    logger.info(
        "oidc.directory.role_given",
        client_id=client.client_id,
        user_id=str(user_id),
        role=role,
        new=given,
    )


async def take_role(db: AsyncSession, client: OIDCClient, user_id: uuid.UUID, role: str) -> None:
    _own_role(client, role)
    user = await visible(db, client, user_id)
    if await service.held_through_a_role(db, user.id, client.client_id, role):
        raise DirectoryError(
            409, "the person holds this role through a provider role: an administrator takes it"
        )
    taken = await service.revoke_app_role(db, user.id, client.client_id, role)
    logger.info(
        "oidc.directory.role_taken",
        client_id=client.client_id,
        user_id=str(user_id),
        role=role,
        held=taken,
    )


# ── What an administrator may do ──────────────────────────────────────────────


async def invite_by_administrator(
    db: AsyncSession, user_id: uuid.UUID, ttl_hours: int
) -> OIDCInvitation:
    """Have the provider send *user_id* a set-password link, in place of handing the link to the
    administrator."""
    user = await iam_service.get_user_by_id(db, user_id)
    if user is None:
        raise DirectoryError(404, "User not found.")
    if not user.is_active:
        raise DirectoryError(422, "An inactive user cannot be given a link.")
    _require_delivery()
    await _forget_old(db)
    invitation = _new_invitation(
        db, user.id, None, ttl_hours, INVITATION if pending(user) else RESET
    )
    await db.commit()
    await _hand_over(db, invitation)
    return invitation


# ── What a person may do without signing in ───────────────────────────────────


async def forgot_password(db: AsyncSession, email: str, client_id: str | None = None) -> bool:
    """Send the person with this address a link to set a new password; whether one was handed to delivery.

    Nothing is sent, and the caller is told nothing, when the address has no account, the account is
    switched off or has no password (a person who was invited and has not signed in asks whoever invited
    them; one who signs in through another provider has none here), or the person was sent
    ``FORGOT_LINKS_PER_HOUR`` already in this hour or ``FORGOT_LINKS_PER_DAY`` in this day. The present
    password and every link the person already has work until one link is used. *client_id* is the
    application the person came from, for the delivery to say and to return them to.
    """
    who = hashlib.sha256(iam_service.normalize_email(email).encode()).hexdigest()[:16]
    user = await iam_service.get_user_by_login(db, email) if is_address(email) else None
    if user is None or not user.is_active or user.hashed_password is None or delivery_problem():
        nothing = (
            "unknown"
            if user is None
            else "off"
            if not user.is_active
            else "no_password"
            if user.hashed_password is None
            else "no_delivery"
        )
        logger.info("oidc.forgot.nothing_sent", login_hash=who, reason=nothing)
        return False
    user_id = user.id
    await _one_at_a_time(db, f"oidc-forgot:{user_id}")
    at = service.now()
    waiting = await latest_invitation(db, user_id, forgot=True)
    if waiting is not None and waiting.started_at is None and waiting.created_at > at - _HOUR:
        # an earlier ask that delivery could not take (the queue was down): it is counted, send that one
        waiting.expires_at = at + datetime.timedelta(hours=FORGOT_LINK_HOURS)
        db.add(waiting)
        await db.commit()
        await _hand_over(db, waiting)
        return True

    async def sent_since(since: datetime.datetime) -> int:
        count = await db.exec(
            select(func.count()).where(
                OIDCInvitation.user_id == user_id,
                OIDCInvitation.reason == FORGOT,
                col(OIDCInvitation.created_at) > since,
            )
        )
        return int(count.one())

    if (
        await sent_since(at - _HOUR) >= FORGOT_LINKS_PER_HOUR
        or await sent_since(at - datetime.timedelta(days=1)) >= FORGOT_LINKS_PER_DAY
    ):
        await db.commit()
        logger.warning(
            "oidc.forgot.nothing_sent", login_hash=who, reason="limit", user_id=str(user_id)
        )
        return False
    client = await find_client(db, client_id) if client_id else None
    await _forget_old(db)
    invitation = _new_invitation(
        db, user_id, client.client_id if client else None, FORGOT_LINK_HOURS, FORGOT
    )
    await db.commit()
    logger.info("oidc.forgot.asked", user_id=str(user_id), client_id=invitation.client_id)
    await _hand_over(db, invitation)
    return True


# ── What the delivery workflow's agent gets ───────────────────────────────────


@dataclass(frozen=True)
class InvitationLink:
    """What a delivery agent needs to send one invitation. ``token`` is the secret of the set-password
    link: it is left out of ``repr``, and must stay out of the agent's output and its logs."""

    email: str
    first_name: str | None
    last_name: str | None
    #: until when the link works (UTC)
    expires_at: datetime.datetime
    #: the client that asked for the invitation and its description; ``None``: an administrator.
    #: With the reason ``forgot``: the application the person came from, if they named one
    client_id: str | None
    client_name: str | None
    token: str = field(repr=False)
    #: ``invitation``: a first password for a new person. ``reset``: a client or an administrator has
    #: a new link sent to a person who has a password. ``forgot``: the person asked for it themself
    reason: str = INVITATION


async def take_link(db: AsyncSession, invitation_id: uuid.UUID) -> InvitationLink | None:
    """Make the set-password link of an invitation and say whom to send it to. Earlier links of the
    person stop working (not for a link the person asked for themself, which ends no other); taking it
    again makes a new one.

    ``None`` when there is nothing to send: the invitation is unknown, expired or replaced by a newer
    one, the person is gone or switched off, or (an invitation a client asked for) has signed in since.
    A link the person asked for is sent only while they have a password.
    """
    invitation = await db.get(OIDCInvitation, invitation_id, populate_existing=True)
    at = service.now()
    if invitation is None or invitation.user_id is None or invitation.expires_at <= at:
        return None
    asked = invitation.reason == FORGOT
    latest = await latest_invitation(db, invitation.user_id, forgot=asked)
    user = await iam_service.get_user_by_id(db, invitation.user_id)
    if latest is None or latest.id != invitation.id or user is None or not user.is_active:
        return None
    if invitation.reason == INVITATION and invitation.client_id is not None and not pending(user):
        return None
    if asked and user.hashed_password is None:
        return None
    try:
        token, _ = await iam_service.issue_password_token(
            db, user.id, until=invitation.expires_at, keep_earlier=asked
        )
    except (iam_service.ValidationError, iam_service.NotFoundError):
        return None  # it ended, or the person went, in this very moment
    client = await find_client(db, invitation.client_id or "")
    link = InvitationLink(
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        expires_at=invitation.expires_at.replace(tzinfo=datetime.UTC),
        client_id=invitation.client_id,
        client_name=(client.description or client.client_id) if client else None,
        token=token,
        reason=invitation.reason,
    )
    invitation.taken_at = service.now()
    await db.commit()
    logger.info(
        "oidc.invitation.taken", invitation_id=str(invitation_id), user_id=str(invitation.user_id)
    )
    return link
