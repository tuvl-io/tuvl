"""Tables of the OpenID provider (the central IAM) and of a module signed in through one.

Every secret handed out (session cookie, code, access and refresh token) is stored as its SHA-256 only.
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC).replace(tzinfo=None)


class OIDCStoredClient(SQLModel, table=True):
    """An application an administrator registered while the provider runs. A file that declares the same
    ``client_id`` wins over the row. The client secret is stored as its SHA-256 only."""

    __tablename__ = "tuvl_system_oidc_clients"

    client_id: str = Field(primary_key=True)
    description: str | None = Field(default=None)
    enabled: bool = Field(default=True)
    redirect_uris: list[str] = Field(
        default_factory=list, sa_column=sa.Column(_JSON, nullable=False)
    )
    post_logout_redirect_uris: list[str] = Field(
        default_factory=list, sa_column=sa.Column(_JSON, nullable=False)
    )
    sign_in_page: str | None = Field(default=None)
    id_token_alg: str = Field(default="RS256")
    refresh_tokens: bool = Field(default=True)
    require_role: bool = Field(default=False)
    #: the roles of its own the application may give and take through ``/oidc/users``
    assignable_roles: list[str] = Field(
        default_factory=list, sa_column=sa.Column(_JSON, nullable=False)
    )
    max_invitations_per_hour: int = Field(default=60)
    secret_hash: str = Field()
    old_secret_hash: str | None = Field(default=None)
    old_secret_expires_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )
    created_at: datetime.datetime = Field(
        default_factory=_now, sa_column=sa.Column(sa.DateTime, nullable=False)
    )
    updated_at: datetime.datetime = Field(
        default_factory=_now, sa_column=sa.Column(sa.DateTime, nullable=False)
    )
    created_by: str = Field()
    updated_by: str = Field()


class OIDCClientDirectory(SQLModel, table=True):
    """What an application may do with the people of one directory: ``read`` or ``write``. No row: nothing.
    The entry a file gives an application for ``default`` is not a row."""

    __tablename__ = "tuvl_system_oidc_client_directories"

    client_id: str = Field(primary_key=True)
    directory: str = Field(primary_key=True)
    access: str = Field()


class OIDCSession(SQLModel, table=True):
    """A browser signed in at the provider: the single sign-on every client shares."""

    __tablename__ = "tuvl_system_oidc_sessions"

    id: str = Field(primary_key=True)  # sha256 of the cookie value
    user_id: uuid.UUID = Field(
        foreign_key="tuvl_system_iam_users.id", ondelete="CASCADE", index=True
    )
    auth_time: datetime.datetime = Field(sa_column=sa.Column(sa.DateTime, nullable=False))
    last_seen_at: datetime.datetime = Field(sa_column=sa.Column(sa.DateTime, nullable=False))
    expires_at: datetime.datetime = Field(
        sa_column=sa.Column(sa.DateTime, nullable=False, index=True)
    )
    ended_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )


class OIDCCode(SQLModel, table=True):
    """An authorization code: single use, short-lived, bound to its client, redirect and PKCE challenge."""

    __tablename__ = "tuvl_system_oidc_codes"

    code_hash: str = Field(primary_key=True)
    client_id: str = Field()
    user_id: uuid.UUID = Field(foreign_key="tuvl_system_iam_users.id", ondelete="CASCADE")
    session_id: str = Field()
    redirect_uri: str = Field()
    scope: str = Field()
    nonce: str | None = Field(default=None)
    code_challenge: str = Field()
    auth_time: datetime.datetime = Field(sa_column=sa.Column(sa.DateTime, nullable=False))
    expires_at: datetime.datetime = Field(
        sa_column=sa.Column(sa.DateTime, nullable=False, index=True)
    )


class OIDCToken(SQLModel, table=True):
    """An access token (``kind`` access) or refresh token (``kind`` refresh) issued to a client.

    Refresh tokens rotate: each use marks the old one used and issues one of the same ``family``. A used
    one presented again revokes the family (it was copied)."""

    __tablename__ = "tuvl_system_oidc_tokens"

    token_hash: str = Field(primary_key=True)
    kind: str = Field(index=True)
    client_id: str = Field(index=True)
    user_id: uuid.UUID = Field(
        foreign_key="tuvl_system_iam_users.id", ondelete="CASCADE", index=True
    )
    session_id: str = Field(index=True)
    scope: str = Field()
    family: str = Field(index=True)
    expires_at: datetime.datetime = Field(
        sa_column=sa.Column(sa.DateTime, nullable=False, index=True)
    )
    used_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )
    revoked: bool = Field(default=False)


class OIDCAppRole(SQLModel, table=True):
    """A role a client application published: the catalogue administrators assign from."""

    __tablename__ = "tuvl_system_oidc_app_roles"

    client_id: str = Field(primary_key=True)
    name: str = Field(primary_key=True)
    description: str | None = Field(default=None)
    scopes: list[str] = Field(default_factory=list, sa_column=sa.Column(_JSON, nullable=False))
    #: no longer in the client's latest catalogue; assignments stay, nothing is sent for it
    retired: bool = Field(default=False)
    updated_at: datetime.datetime = Field(
        default_factory=_now, sa_column=sa.Column(sa.DateTime, nullable=False)
    )


class OIDCUserAppRole(SQLModel, table=True):
    """A user holds a client application's role directly."""

    __tablename__ = "tuvl_system_oidc_user_app_roles"

    user_id: uuid.UUID = Field(
        foreign_key="tuvl_system_iam_users.id", primary_key=True, ondelete="CASCADE"
    )
    client_id: str = Field(primary_key=True)
    role: str = Field(primary_key=True)
    #: ``<kind>:<who>`` (see ``service.giver``): who gave it, and when. ``None``: given before this was
    #: recorded.
    given_by: str | None = Field(default=None)
    given_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )


class OIDCRoleGrant(SQLModel, table=True):
    """A provider role carries a client application's role: every holder gets it (one assignment for a
    new hire across modules)."""

    __tablename__ = "tuvl_system_oidc_role_grants"

    role_id: uuid.UUID = Field(
        foreign_key="tuvl_system_iam_roles.id", primary_key=True, ondelete="CASCADE"
    )
    client_id: str = Field(primary_key=True)
    app_role: str = Field(primary_key=True)


class OIDCInvitation(SQLModel, table=True):
    """An invitation the provider delivers itself: who it is for, who asked, until when its link works.
    The link's token is made when the delivery workflow takes it and is never stored here. A row outlives
    its user, so a client cannot reset its hourly count by removing the people it made."""

    __tablename__ = "tuvl_system_oidc_invitations"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True)
    #: ``None``: a client asked for an address that was taken. Nothing is sent; the row uses one of
    #: the client's hour, so the answer cannot be used to ask about addresses without end.
    user_id: uuid.UUID | None = Field(default=None, index=True)
    #: the client that asked; ``None``: an administrator
    client_id: str | None = Field(default=None, index=True)
    created_at: datetime.datetime = Field(
        default_factory=_now, sa_column=sa.Column(sa.DateTime, nullable=False, index=True)
    )
    expires_at: datetime.datetime = Field(sa_column=sa.Column(sa.DateTime, nullable=False))
    #: when the delivery workflow's run was queued, and when its agent took the link
    started_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )
    taken_at: datetime.datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime, nullable=True)
    )
    #: ``invitation``: a first password for a new person. ``reset``: a client or an administrator has
    #: a new link sent to a person who has signed in before. ``forgot``: the person asked themself;
    #: ``client_id`` is then where they came from and uses none of that client's hour.
    reason: str = Field(
        default="invitation",
        sa_column=sa.Column(sa.String, nullable=False, server_default="invitation"),
    )


# ── A module signed in through a tuvl provider ────────────────────────────────


class OIDCLink(SQLModel, table=True):
    """What a module keeps about a user signed in through a ``provider: tuvl`` federation: the provider's
    refresh token (encrypted), so a refresh here asks the provider again."""

    __tablename__ = "tuvl_system_oidc_links"

    user_id: uuid.UUID = Field(
        foreign_key="tuvl_system_iam_users.id", primary_key=True, ondelete="CASCADE"
    )
    provider: str = Field(primary_key=True)
    #: the user's ``sub`` at the provider
    subject: str = Field(default="")
    refresh_token: str | None = Field(default=None)  # sealed, see tuvl.core.oidc.connector
    updated_at: datetime.datetime = Field(
        default_factory=_now, sa_column=sa.Column(sa.DateTime, nullable=False)
    )


class OIDCManagedRole(SQLModel, table=True):
    """A role this module published to a provider: the provider decides who holds it."""

    __tablename__ = "tuvl_system_oidc_managed_roles"

    provider: str = Field(primary_key=True)
    role: str = Field(primary_key=True)


PROVIDER_TABLES: tuple[Any, ...] = (
    OIDCStoredClient,
    OIDCClientDirectory,
    OIDCSession,
    OIDCCode,
    OIDCToken,
    OIDCAppRole,
    OIDCUserAppRole,
    OIDCRoleGrant,
    OIDCInvitation,
)
CLIENT_TABLES: tuple[Any, ...] = (OIDCLink, OIDCManagedRole)
