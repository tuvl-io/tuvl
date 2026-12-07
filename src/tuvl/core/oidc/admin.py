"""Administration of the provider (``iam`` API group, ``iam:admin``): clients, the roles they published,
and who holds which of them."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from tuvl.core.auth import iam_service
from tuvl.core.auth.router import AdminUser, IamSession
from tuvl.core.oidc import service
from tuvl.core.oidc.clients import CLIENT_REGISTRY

admin_router = APIRouter(prefix="/auth/admin/oidc", tags=["iam"])


class ClientSummary(BaseModel):
    client_id: str
    description: str | None
    redirect_uris: list[str]
    id_token_alg: str
    roles: int


class AppRole(BaseModel):
    client_id: str
    name: str
    description: str | None
    scopes: list[str]
    retired: bool


class AppRoleRef(BaseModel):
    client_id: str
    role: str


@admin_router.get(
    "/clients", response_model=list[ClientSummary], summary="Registered OpenID clients"
)
async def list_clients(db: IamSession, _admin: AdminUser) -> list[ClientSummary]:
    published = await service.catalogue(db)
    return [
        ClientSummary(
            client_id=c.client_id,
            description=c.description,
            redirect_uris=list(c.redirect_uris),
            id_token_alg=c.id_token_alg,
            roles=sum(1 for r in published if r.client_id == c.client_id and not r.retired),
        )
        for c in sorted(CLIENT_REGISTRY.values(), key=lambda c: c.client_id)
    ]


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


@admin_router.post(
    "/users/{user_id}/roles",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Give a user a client role",
)
async def assign_user_app_role(
    user_id: uuid.UUID, body: AppRoleRef, db: IamSession, _admin: AdminUser
) -> None:
    await _user(db, user_id)
    try:
        await service.assign_app_role(db, user_id, body.client_id, body.role)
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
