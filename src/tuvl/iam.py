"""For the agents of a project that is an OpenID provider (``TUVL_OIDC_ISSUER``).

The provider delivers invitations itself: it queues a run of the workflow named by
``TUVL_OIDC_INVITE_WORKFLOW`` with ``{"invitation_id": "..."}``, and that workflow's agent takes the
set-password link here and sends it::

    from tuvl import Ctx, agent
    from tuvl.iam import take_invitation

    @agent("send_invitation")
    async def send_invitation(inp: SendInvitationIn, ctx: Ctx) -> SendInvitationOut:
        invitation = await take_invitation(inp.invitation_id)
        if invitation is None:              # nothing to send any more
            return SendInvitationOut(sent=False)
        link = f"https://iam.corp.example/set-password#token={invitation.token}"
        ...                                 # send it to invitation.email
        return SendInvitationOut(sent=True)

The token is the secret of the link. Keep it out of the agent's output, its logs and any URL the agent
calls: what an agent returns is stored with the run.

``invitation.reason`` says why the link is sent, for the words of the mail: ``invitation`` (a first
password for a new person), ``reset`` (a client or an administrator has a new link sent to a person who
has a password) or ``forgot`` (the person asked for it themself).
"""

from __future__ import annotations

import uuid

from tuvl.core.oidc.directory import InvitationLink

__all__ = ["InvitationLink", "take_invitation"]


async def take_invitation(invitation_id: str | uuid.UUID) -> InvitationLink | None:
    """The set-password link of an invitation and whom to send it to, or ``None`` when there is nothing
    to send: the invitation is unknown, expired or replaced by a newer one, the person is gone or
    switched off, or has signed in since a client asked.

    Each call makes a new link and ends the person's earlier ones (a link the person asked for themself
    ends no other), so a step that runs again after a failure sends a link that works.
    """
    from tuvl.core.datasources.postgres import get_primary_rw_session
    from tuvl.core.oidc.directory import take_link

    try:
        wanted = invitation_id if isinstance(invitation_id, uuid.UUID) else uuid.UUID(invitation_id)
    except ValueError:
        return None
    link: InvitationLink | None = None
    async for db in get_primary_rw_session():
        link = await take_link(db, wanted)
    return link
