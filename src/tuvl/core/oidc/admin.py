"""Administration of the provider (``iam`` API group, ``iam:admin``): clients, the roles they published,
who holds which of them, and a user's single sign-on sessions."""

from __future__ import annotations

import datetime
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from tuvl.core.auth import directories, iam_service
from tuvl.core.auth.models import DEFAULT_DIRECTORY
from tuvl.core.auth.router import AdminUser, IamSession
from tuvl.core.logger import logger
from tuvl.core.oidc import access, service
from tuvl.core.oidc import stored_clients as stored
from tuvl.core.oidc.clients import CLIENT_REGISTRY, OIDCClient
from tuvl.core.oidc.models import OIDCStoredClient

admin_router = APIRouter(prefix="/auth/admin/oidc", tags=["iam"])
directories_router = APIRouter(prefix="/auth/admin/directories", tags=["iam"])


class ClientDirectory(BaseModel):
    """What the client may do to the provider's people (``spec.directory`` of its document)."""

    create_users: bool
    roles: list[str]
    denied_email_domains: list[str]
    max_invitations_per_hour: int


class DirectoryAccess(BaseModel):
    directory: str
    access: Literal["read", "write"]
    #: ``file``: the entry a file gives (``default`` only); ``stored``: set through this API
    source: Literal["file", "stored"]


class ClientSummary(BaseModel):
    client_id: str
    description: str | None
    redirect_uris: list[str]
    id_token_alg: str
    roles: int
    #: users who hold one of its roles, directly or through a provider role
    people: int = 0
    require_role: bool = False
    #: the application's own sign-in page, when it shows the form itself
    sign_in_page: str | None = None
    directory: ClientDirectory | None = None
    post_logout_redirect_uris: list[str] = []
    refresh_tokens: bool = True
    #: ``file``: declared by a document; ``stored``: registered through this API
    source: Literal["file", "stored"] = "file"
    #: a stored application that is switched off answers as one that does not exist
    enabled: bool = True
    #: a stored application whose id a file also declares: the file is served, this one is not
    shadowed: bool = False
    created_at: datetime.datetime | None = None
    updated_at: datetime.datetime | None = None
    has_old_secret: bool = False
    old_secret_expires_at: datetime.datetime | None = None
    #: what the application may do with the people of each directory; a directory not listed: nothing
    directories: list[DirectoryAccess] = []
    #: the roles of its own the application may give and take (a file's ``directory.roles``)
    assignable_roles: list[str] = []
    max_invitations_per_hour: int = 60


class ClientCreated(ClientSummary):
    #: shown this once; only its hash is kept
    client_secret: str


class ClientSecret(BaseModel):
    client_id: str
    #: shown this once; only its hash is kept
    client_secret: str
    old_secret_expires_at: datetime.datetime | None = None


_Address = Annotated[str, Field(max_length=2048)]
_Addresses = Annotated[list[_Address], Field(max_length=50)]
_Roles = Annotated[list[Annotated[str, Field(max_length=128)]], Field(max_length=200)]
_Invitations = Annotated[int, Field(strict=True)]


class NewClient(BaseModel):
    """An application to register. A secret is never taken from the caller."""

    model_config = ConfigDict(extra="allow")

    client_id: str = Field(max_length=64)
    description: str | None = None
    redirect_uris: _Addresses = Field(default_factory=list)
    post_logout_redirect_uris: _Addresses = Field(default_factory=list)
    sign_in_page: _Address | None = None
    id_token_alg: str = "RS256"  # noqa: S105 — an algorithm name
    refresh_tokens: StrictBool = True
    require_role: StrictBool = False
    assignable_roles: _Roles = Field(default_factory=list)
    max_invitations_per_hour: _Invitations = stored.DEFAULT_INVITATIONS_PER_HOUR
    enabled: StrictBool = True
    #: access to directories, ``{"<directory id>": "read" | "write"}``
    directories: dict[str, Literal["read", "write"]] = Field(default_factory=dict)


class ClientChange(BaseModel):
    """What to change; what is left out stays. The whole result is checked again."""

    model_config = ConfigDict(extra="allow")

    description: str | None = None
    redirect_uris: _Addresses = Field(default_factory=list)
    post_logout_redirect_uris: _Addresses = Field(default_factory=list)
    sign_in_page: _Address | None = None
    id_token_alg: str = "RS256"  # noqa: S105 — an algorithm name
    refresh_tokens: StrictBool = True
    require_role: StrictBool = False
    assignable_roles: _Roles = Field(default_factory=list)
    max_invitations_per_hour: _Invitations = stored.DEFAULT_INVITATIONS_PER_HOUR
    enabled: StrictBool = True


class AccessBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access: Literal["read", "write"]


class SecretRotation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: how long the secret being replaced keeps working; 0 ends it at once
    keep_old_hours: Annotated[int, Field(strict=True, ge=0, le=stored.MAX_KEEP_OLD_HOURS)] = (
        stored.DEFAULT_KEEP_OLD_HOURS
    )


class UserSession(BaseModel):
    """A browser signed in at the provider. No cookie, token or hash of one."""

    started_at: datetime.datetime
    last_seen_at: datetime.datetime
    expires_at: datetime.datetime
    #: the clients that hold tokens issued under it
    clients: list[str]


class AppRole(BaseModel):
    client_id: str
    name: str
    description: str | None
    scopes: list[str]
    retired: bool


class AppRoleRef(BaseModel):
    client_id: str
    role: str


class AppRoleDetail(BaseModel):
    """A client role a user holds: directly, carried by roles of the provider, or both."""

    client_id: str
    role: str
    direct: bool
    #: the active roles of the provider that carry it (the user is a member of each)
    carried_by: list[str]
    #: who gave it directly: an administrator's user id, a client's id, or the address of the
    #: administrator who ran ``tuvl iam``; ``None`` when carried only, or given before this was recorded
    given_by: str | None = None
    given_by_kind: Literal["administrator", "client", "command_line"] | None = None
    given_at: datetime.datetime | None = None


async def _summary(
    db: IamSession,
    client: OIDCClient,
    published: list[Any],
    row: OIDCStoredClient | None = None,
    *,
    shadowed: bool = False,
) -> ClientSummary:
    c = client
    alive = row is not None and stored.has_old_secret(row)
    return ClientSummary(
        client_id=c.client_id,
        description=c.description,
        redirect_uris=list(c.redirect_uris),
        id_token_alg=c.id_token_alg,
        roles=sum(1 for r in published if r.client_id == c.client_id and not r.retired),
        people=await service.holder_count(db, c.client_id),
        require_role=c.require_role,
        sign_in_page=c.sign_in_page,
        directory=ClientDirectory(
            create_users=c.directory.create_users,
            roles=sorted(c.directory.roles),
            denied_email_domains=list(c.directory.denied_email_domains),
            max_invitations_per_hour=c.directory.max_invitations_per_hour,
        )
        if row is None and (c.directory.create_users or c.directory.roles)
        else None,
        directories=[
            DirectoryAccess(directory=e.directory, access=e.access, source=e.source)  # type: ignore[arg-type]
            for e in await access.entries_of(db, c)
        ],
        assignable_roles=sorted(c.directory.roles),
        max_invitations_per_hour=c.directory.max_invitations_per_hour,
        post_logout_redirect_uris=list(c.post_logout_redirect_uris),
        refresh_tokens=c.refresh_tokens,
        source="stored" if row is not None else "file",
        enabled=row.enabled if row is not None else True,
        shadowed=shadowed,
        created_at=row.created_at if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        has_old_secret=alive,
        old_secret_expires_at=row.old_secret_expires_at if row is not None and alive else None,
    )


@admin_router.get(
    "/clients", response_model=list[ClientSummary], summary="Registered OpenID clients"
)
async def list_clients(db: IamSession, _admin: AdminUser) -> list[ClientSummary]:
    published = await service.catalogue(db)
    entries: list[tuple[str, int, ClientSummary]] = [
        (c.client_id, 0, await _summary(db, c, published)) for c in CLIENT_REGISTRY.values()
    ]
    for row in await stored.list_rows(db):
        summary = await _summary(
            db, stored.to_client(row), published, row, shadowed=row.client_id in CLIENT_REGISTRY
        )
        entries.append((row.client_id, 1, summary))
    return [summary for _, _, summary in sorted(entries, key=lambda e: e[:2])]


def _file_application() -> HTTPException:
    return HTTPException(
        status_code=409, detail="This application is defined by a file: change the file."
    )


async def _stored_row(db: IamSession, client_id: str) -> OIDCStoredClient:
    """A stored application, its row held until the transaction ends (404: there is none; 409: a file
    declares the id, and a file's application is changed in the file)."""
    if client_id in CLIENT_REGISTRY:
        raise _file_application()
    row = await stored.get_row(db, client_id, lock=True)
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found.")
    return row


def _unprocessable(problems: list[str]) -> HTTPException:
    return HTTPException(status_code=422, detail=problems)


def _unknown(model: BaseModel) -> list[str]:
    extra = sorted(model.model_extra or {})
    return [f"unknown field(s): {', '.join(extra)}"] if extra else []


def _given(model: BaseModel) -> dict[str, Any]:
    return {name: getattr(model, name) for name in model.model_fields_set if name in stored.FIELDS}


_NO_STORE = {"Cache-Control": "no-store"}


@admin_router.post(
    "/clients",
    response_model=ClientCreated,
    status_code=status.HTTP_201_CREATED,
    summary="Register an application; its secret is shown once",
)
async def create_client(
    body: NewClient, response: Response, db: IamSession, admin: AdminUser
) -> ClientCreated:
    response.headers.update(_NO_STORE)
    fields = {name: getattr(body, name) for name in stored.FIELDS}
    problems = _unknown(body) + stored.problems_of(body.client_id, fields)
    for directory in body.directories:
        # held until the commit below: a directory being removed waits for this entry
        if not await directories.usable(db, directory):
            problems.append(f"unknown directory '{directory[:64]}'")
    if problems:
        raise _unprocessable(problems)
    try:
        row, secret = await stored.create(
            db, body.client_id, fields, admin.user_id, dict(body.directories)
        )
    except stored.ClientExistsError:
        raise HTTPException(status_code=409, detail="An application with this id exists.") from None
    logger.info("oidc.client.created", client_id=row.client_id, admin=admin.user_id)
    if "write" in body.directories.values():
        _warn_without_delivery(row.client_id)
    summary = await _summary(db, stored.to_client(row), [], row)
    return ClientCreated(**summary.model_dump(), client_secret=secret)


@admin_router.get(
    "/clients/{client_id}", response_model=ClientSummary, summary="One registered OpenID client"
)
async def get_client(client_id: str, db: IamSession, _admin: AdminUser) -> ClientSummary:
    return await _application(db, client_id)


def _warn_without_delivery(client_id: str) -> None:
    """An application that may write somewhere creates people only where invitations can be delivered:
    say now, as the start-time check knows files only."""
    from tuvl.core.oidc.directory import delivery_problem

    problem = delivery_problem()
    if problem:
        logger.warning("oidc.invitation.no_delivery", client_id=client_id, reason=problem)


async def _application(db: IamSession, client_id: str) -> ClientSummary:
    published = await service.catalogue(db, client_id)
    declared = CLIENT_REGISTRY.get(client_id)
    if declared is not None:
        return await _summary(db, declared, published)
    row = await stored.get_row(db, client_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found.")
    return await _summary(db, stored.to_client(row), published, row)


@admin_router.patch(
    "/clients/{client_id}",
    response_model=ClientSummary,
    summary="Change a stored application, or switch it on or off",
)
async def change_client(
    client_id: str, body: ClientChange, db: IamSession, admin: AdminUser
) -> ClientSummary:
    row = await _stored_row(db, client_id)
    given = _given(body)
    merged = {**stored.fields_of(row), **given}
    problems = _unknown(body) or stored.problems_of(client_id, merged)
    if not given and not problems:
        problems = ["nothing to change"]
    if problems:
        raise _unprocessable(problems)
    await stored.update(db, row, given, admin.user_id)
    logger.info(
        "oidc.client.updated", client_id=client_id, admin=admin.user_id, fields=sorted(given)
    )
    return await _summary(db, stored.to_client(row), await service.catalogue(db, client_id), row)


@admin_router.post(
    "/clients/{client_id}/secret",
    response_model=ClientSecret,
    summary="Make a new client secret; the old one keeps working for a while",
)
async def rotate_client_secret(
    client_id: str,
    response: Response,
    db: IamSession,
    admin: AdminUser,
    body: Annotated[SecretRotation, Body()] = SecretRotation(),
) -> ClientSecret:
    response.headers.update(_NO_STORE)
    row = await _stored_row(db, client_id)
    secret = await stored.rotate(db, row, body.keep_old_hours, admin.user_id)
    logger.info(
        "oidc.client.secret_rotated",
        client_id=client_id,
        admin=admin.user_id,
        keep_old_hours=body.keep_old_hours,
    )
    return ClientSecret(
        client_id=client_id, client_secret=secret, old_secret_expires_at=row.old_secret_expires_at
    )


@admin_router.delete(
    "/clients/{client_id}/old-secret",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="End the secret a rotation left working, now",
)
async def end_old_client_secret(client_id: str, db: IamSession, admin: AdminUser) -> None:
    row = await _stored_row(db, client_id)
    await stored.end_old_secret(db, row, admin.user_id)
    logger.info("oidc.client.old_secret_ended", client_id=client_id, admin=admin.user_id)


@admin_router.put(
    "/clients/{client_id}/directories/{directory}",
    response_model=ClientSummary,
    summary="Give an application access to a directory of people",
)
async def set_directory_access(
    client_id: str, directory: str, body: AccessBody, db: IamSession, admin: AdminUser
) -> ClientSummary:
    await _lock_access(db, client_id, directory)
    await access.set_access(db, client_id, directory, body.access)
    await db.commit()
    logger.info(
        "oidc.client.access_set",
        client_id=client_id,
        directory=directory,
        access=body.access,
        admin=admin.user_id,
    )
    if body.access == access.WRITE:
        _warn_without_delivery(client_id)
    return await _application(db, client_id)


@admin_router.delete(
    "/clients/{client_id}/directories/{directory}",
    response_model=ClientSummary,
    summary="Take an application's access to a directory away",
)
async def remove_directory_access(
    client_id: str, directory: str, db: IamSession, admin: AdminUser
) -> ClientSummary:
    await _lock_access(db, client_id, directory)
    removed = await access.remove_access(db, client_id, directory)
    await db.commit()
    logger.info(
        "oidc.client.access_removed",
        client_id=client_id,
        directory=directory,
        held=removed,
        admin=admin.user_id,
    )
    return await _application(db, client_id)


async def _lock_access(db: IamSession, client_id: str, directory: str) -> None:
    """Check the call may change this entry and hold the application against codes and tokens being
    issued until the change commits: 404 for an unknown application or directory, 409 for the entry a
    file gives."""
    declared = CLIENT_REGISTRY.get(client_id)
    if declared is not None:
        if directory == DEFAULT_DIRECTORY:
            raise HTTPException(
                status_code=409,
                detail="This entry is given by the application's file: change the file.",
            )
        await stored.lock_for_change(db, declared)
    else:
        row = await stored.get_row(db, client_id, lock=True)
        if row is None:
            raise HTTPException(status_code=404, detail="Application not found.")
    if not await directories.usable(db, directory):
        raise HTTPException(status_code=404, detail="Directory not found.")


@admin_router.delete(
    "/clients/{client_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a stored application with its codes, tokens and published roles (a file's shadowed copy: the row only)",
)
async def delete_client(client_id: str, db: IamSession, admin: AdminUser) -> None:
    if client_id in CLIENT_REGISTRY:
        # the stored copy a file shadows: its codes, tokens and roles belong to the file's application
        shadow = await stored.get_row(db, client_id, lock=True)
        if shadow is None:
            raise _file_application()
        await db.delete(shadow)
        await db.commit()
        logger.info("oidc.client.deleted", client_id=client_id, admin=admin.user_id, shadowed=True)
        return
    row = await _stored_row(db, client_id)
    removed = await stored.remove(db, row)
    logger.info(
        "oidc.client.deleted",
        client_id=client_id,
        admin=admin.user_id,
        removed=removed,
        shadowed=False,
    )


@admin_router.get("/roles", response_model=list[AppRole], summary="Roles the clients published")
async def list_app_roles(
    db: IamSession, _admin: AdminUser, client_id: str | None = None
) -> list[AppRole]:
    return [
        AppRole(
            client_id=r.client_id,
            name=r.name,
            description=r.description,
            scopes=list(r.scopes),
            retired=r.retired,
        )
        for r in await service.catalogue(db, client_id)
    ]


async def _user(db: IamSession, user_id: uuid.UUID) -> None:
    if await iam_service.get_user_by_id(db, user_id) is None:
        raise HTTPException(status_code=404, detail="User not found.")


@admin_router.get(
    "/users/{user_id}/roles",
    response_model=dict[str, list[str]],
    summary="The client roles a user holds, directly or through a role",
)
async def get_user_app_roles(
    user_id: uuid.UUID, db: IamSession, _admin: AdminUser
) -> dict[str, list[str]]:
    await _user(db, user_id)
    return await service.user_app_roles(db, user_id)


@admin_router.get(
    "/users/{user_id}/role-details",
    response_model=list[AppRoleDetail],
    summary="The client roles a user holds, each with how it is held, who gave it and since when",
)
async def get_user_app_role_details(
    user_id: uuid.UUID, db: IamSession, _admin: AdminUser
) -> list[AppRoleDetail]:
    await _user(db, user_id)
    details = []
    for held in await service.app_role_holdings(db, user_id):
        kind, who = service.split_giver(held.given_by)
        details.append(
            AppRoleDetail(
                client_id=held.client_id,
                role=held.role,
                direct=held.direct,
                carried_by=held.carried_by,
                given_by=who,
                given_by_kind=kind,  # type: ignore[arg-type]
                given_at=held.given_at,
            )
        )
    return details


@admin_router.post(
    "/users/{user_id}/roles",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Give a user a client role",
)
async def assign_user_app_role(
    user_id: uuid.UUID, body: AppRoleRef, db: IamSession, admin: AdminUser
) -> None:
    await _user(db, user_id)
    try:
        await service.assign_app_role(
            db,
            user_id,
            body.client_id,
            body.role,
            given_by=service.giver("administrator", admin.user_id),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@admin_router.delete(
    "/users/{user_id}/roles/{client_id}/{role}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Take a client role from a user",
)
async def revoke_user_app_role(
    user_id: uuid.UUID, client_id: str, role: str, db: IamSession, _admin: AdminUser
) -> None:
    if not await service.revoke_app_role(db, user_id, client_id, role):
        raise HTTPException(status_code=404, detail="The user does not hold this role directly.")


@admin_router.get(
    "/users/{user_id}/sessions",
    response_model=list[UserSession],
    summary="A user's live single sign-on sessions",
)
async def get_user_sessions(
    user_id: uuid.UUID, db: IamSession, _admin: AdminUser
) -> list[UserSession]:
    await _user(db, user_id)
    return [
        UserSession(
            started_at=row.auth_time,
            last_seen_at=row.last_seen_at,
            expires_at=row.expires_at,
            clients=clients,
        )
        for row, clients in await service.user_sessions(db, user_id)
    ]


@admin_router.delete(
    "/users/{user_id}/sessions",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign a user out everywhere; the account stays active",
)
async def end_user_sessions(user_id: uuid.UUID, db: IamSession, admin: AdminUser) -> None:
    """Ends the user's single sign-on sessions and every token issued under them, and refuses the
    tokens this application itself gave the user. An application signed in through this provider
    ends its own session at its next refresh."""
    await _user(db, user_id)
    await iam_service.end_sessions(db, [user_id])
    await service.end_user_sessions(db, user_id)
    await db.commit()
    logger.info("oidc.session.ended_by_admin", user_id=str(user_id), admin=admin.user_id)


async def _role_id(db: IamSession, name: str) -> uuid.UUID:
    role = await iam_service.get_role_by_name(db, name)
    if role is None:
        raise HTTPException(status_code=404, detail=f"Role {name!r} not found.")
    return role.id


@admin_router.get(
    "/role-grants/{role_name}",
    response_model=list[AppRoleRef],
    summary="The client roles a provider role carries",
)
async def get_role_grants(role_name: str, db: IamSession, _admin: AdminUser) -> list[AppRoleRef]:
    rows = await service.role_grants(db, await _role_id(db, role_name))
    return [AppRoleRef(client_id=r.client_id, role=r.app_role) for r in rows]


@admin_router.post(
    "/role-grants/{role_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Make a provider role carry a client role",
)
async def add_role_grant(
    role_name: str, body: AppRoleRef, db: IamSession, _admin: AdminUser
) -> None:
    try:
        await service.grant_to_role(db, await _role_id(db, role_name), body.client_id, body.role)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@admin_router.delete(
    "/role-grants/{role_name}/{client_id}/{role}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Stop a provider role carrying a client role",
)
async def remove_role_grant(
    role_name: str, client_id: str, role: str, db: IamSession, _admin: AdminUser
) -> None:
    if not await service.ungrant_from_role(db, await _role_id(db, role_name), client_id, role):
        raise HTTPException(status_code=404, detail="The role does not carry this client role.")


# ── Directories of people ─────────────────────────────────────────────────────


class DirectoryView(BaseModel):
    id: str
    name: str
    description: str | None
    #: the built-in directory, which cannot be removed
    built_in: bool
    #: people in it
    people: int
    created_at: datetime.datetime


class NewDirectory(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field(max_length=64)
    name: str = Field(max_length=200)
    description: str | None = Field(default=None, max_length=1000)


class DirectoryChange(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(default="", max_length=200)
    description: str | None = Field(default=None, max_length=1000)


def _directory_view(row: Any, people: int) -> DirectoryView:
    return DirectoryView(
        id=row.id,
        name=row.name,
        description=row.description,
        built_in=row.id == DEFAULT_DIRECTORY,
        people=people,
        created_at=row.created_at,
    )


async def _directory(db: IamSession, directory_id: str) -> Any:
    row = await directories.get(db, directory_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Directory not found.")
    return row


@directories_router.get("", response_model=list[DirectoryView], summary="The directories of people")
async def list_directories(db: IamSession, _admin: AdminUser) -> list[DirectoryView]:
    return [_directory_view(row, people) for row, people in await directories.list_all(db)]


@directories_router.get(
    "/{directory_id}", response_model=DirectoryView, summary="One directory of people"
)
async def get_directory(directory_id: str, db: IamSession, _admin: AdminUser) -> DirectoryView:
    row = await _directory(db, directory_id)
    return _directory_view(row, await directories.count_people(db, directory_id))


@directories_router.post(
    "",
    response_model=DirectoryView,
    status_code=status.HTTP_201_CREATED,
    summary="Add a directory of people",
)
async def create_directory(body: NewDirectory, db: IamSession, admin: AdminUser) -> DirectoryView:
    problems = _unknown(body)
    if (problem := directories.id_problem(body.id)) is not None:
        problems.append(problem)
    problems += directories.problems(name=body.name, description=body.description)
    if problems:
        raise _unprocessable(problems)
    try:
        row = await directories.create(db, body.id, body.name, body.description, admin.user_id)
    except directories.DirectoryExistsError:
        raise HTTPException(status_code=409, detail="A directory with this id exists.") from None
    logger.info("oidc.directory.created", directory=row.id, admin=admin.user_id)
    return _directory_view(row, 0)


@directories_router.patch(
    "/{directory_id}", response_model=DirectoryView, summary="Rename a directory of people"
)
async def change_directory(
    directory_id: str, body: DirectoryChange, db: IamSession, admin: AdminUser
) -> DirectoryView:
    row = await _directory(db, directory_id)
    given = {k: getattr(body, k) for k in body.model_fields_set if k in ("name", "description")}
    problems = _unknown(body) + directories.problems(
        name=given.get("name"), description=given.get("description")
    )
    if not given and not problems:
        problems = ["nothing to change"]
    if problems:
        raise _unprocessable(problems)
    await directories.update(db, row, given)
    logger.info(
        "oidc.directory.updated", directory=directory_id, admin=admin.user_id, fields=sorted(given)
    )
    return _directory_view(row, await directories.count_people(db, directory_id))


@directories_router.delete(
    "/{directory_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a directory that holds nobody",
)
async def delete_directory(directory_id: str, db: IamSession, admin: AdminUser) -> None:
    try:
        await directories.remove(db, directory_id)
    except directories.DirectoryNotFoundError:
        raise HTTPException(status_code=404, detail="Directory not found.") from None
    except directories.DirectoryInUseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    logger.info("oidc.directory.deleted", directory=directory_id, admin=admin.user_id)
