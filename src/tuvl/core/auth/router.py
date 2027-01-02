"""tuvl IAM router — authentication and user/role administration.

Covers the standard OAuth2 password flow (POST /auth/token), superadmin
bootstrap (POST /auth/bootstrap, served by a development server only) and full
user/role CRUD under /auth/admin/*.
Federated login (Google, GitHub, Microsoft) and federation-provider admin live
in :mod:`tuvl.core.auth.federation`.
"""

from __future__ import annotations

import datetime
import re
import uuid
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, BeforeValidator, Field
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import iam_service
from tuvl.core.auth.access import (
    Claims,
    _oauth2_scheme,
    require_scope,
    user_from_claims,
    verify_token,
)
from tuvl.core.auth.iam_service import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PersistenceError,
    ThrottledError,
    ValidationError,
)
from tuvl.core.auth.models import IAMUser
from tuvl.core.auth.schemas import TokenUser
from tuvl.core.config import settings
from tuvl.core.logger import logger

router = APIRouter(prefix="/auth", tags=["auth"])

#: IAM administration: user/role CRUD (federation-provider admin joins it from
#: ``federation.admin_router``). Mounted as its own API group (``iam``) that a production server leaves
#: out by default; production IAM is run in the cluster with ``tuvl iam``. Login, refresh and logout stay on ``router``.
iam_router = APIRouter(prefix="/auth", tags=["iam"])

#: The one-time setup route asks for no token, so it has a router of its own that only a development
#: server mounts. A production server makes its first administrator with ``TUVL_BOOTSTRAP_ADMIN_*`` or
#: ``tuvl iam reset-admin``.
bootstrap_router = APIRouter(prefix="/auth", tags=["iam"])


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class CreateUserRequest(BaseModel):
    email: str = Field(..., description="User email (used as login username).")
    phone_number: str | None = Field(default=None, description="Optional phone number for login.")
    first_name: str | None = None
    last_name: str | None = None
    password: str | None = Field(
        default=None,
        description="Plaintext password (will be hashed). Omit for federated-only accounts.",
    )
    is_active: bool = True
    directory: str = Field(
        default="default", max_length=64, description="The directory of people the user is put in."
    )


class InviteRequest(BaseModel):
    ttl_hours: int = Field(default=72, ge=1, le=720, description="How long the link works.")
    deliver: bool = Field(
        default=False,
        description=(
            "Have this application send the link itself (an OpenID provider with "
            "TUVL_OIDC_INVITE_WORKFLOW set); no token is returned then."
        ),
    )


class InviteResponse(BaseModel):
    token: str | None = Field(
        default=None,
        description="Give this to the user once; it cannot be read back. None when it is delivered.",
    )
    expires_at: datetime.datetime


class SetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)
    password: str = Field(..., min_length=1, max_length=200)


def _encodable(value: object) -> object:
    """A 422 answer repeats the value it refuses, which fails for a lone surrogate: a NUL stands in for
    it, and the route refuses that."""
    return re.sub(r"[\ud800-\udfff]", "\0", value) if isinstance(value, str) else value


class ForgotPasswordRequest(BaseModel):
    email: Annotated[str, BeforeValidator(_encodable)] = Field(..., min_length=3, max_length=254)
    client_id: Annotated[str | None, BeforeValidator(_encodable)] = Field(
        default=None,
        max_length=128,
        description="On an OpenID provider: the application the person came from.",
    )


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=200)
    new_password: str = Field(..., min_length=1, max_length=200)


class UpdateUserRequest(BaseModel):
    phone_number: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    password: str | None = Field(
        default=None,
        description="New plaintext password (will be hashed). Omit to leave unchanged.",
    )
    is_active: bool | None = Field(
        default=None,
        description="Set to false to disable login, true to re-enable.",
    )
    email_verified: bool | None = Field(
        default=None,
        description="Vouch for the address (true) or not: an OpenID provider sends it as email_verified.",
    )
    directory: str | None = Field(
        default=None,
        max_length=64,
        description="Move the user to this directory of people. Omit to leave unchanged.",
    )


class CreateRoleRequest(BaseModel):
    name: str = Field(..., description="Role name, e.g. 'hr_manager'.")
    description: str | None = None
    scopes: list[str] = Field(
        default_factory=list,
        description="Initial scope strings, e.g. ['requisition:write', 'candidate:read'].",
    )


class UpdateRoleRequest(BaseModel):
    description: str | None = Field(
        default=None,
        description="Role description. Pass null to clear when included; omit to leave unchanged.",
    )
    is_active: bool | None = Field(
        default=None,
        description="Set to false to disable the role (it grants nothing), true to re-enable.",
    )


class UpdateRoleScopesRequest(BaseModel):
    scopes: list[str] = Field(
        ...,
        description="Complete replacement set of scopes for this role.",
    )


#: What ``include`` may name on the people list.
LIST_INCLUDES = frozenset({"app_roles"})


class UserResponse(BaseModel):
    id: uuid.UUID
    email: str
    phone_number: str | None
    first_name: str | None
    last_name: str | None
    is_active: bool
    email_verified: bool = False
    roles: list[str]
    #: How the user can sign in: ``password``, a federation provider's name, both, or nothing yet.
    sign_in: list[str] = []
    created_at: datetime.datetime | None = None
    last_sign_in_at: datetime.datetime | None = None
    #: The OpenID client that made the account, when one did.
    created_by_client: str | None = None
    #: The directory of people the user is in.
    directory: str = "default"
    #: Until when an unused set-password link works.
    password_link_expires_at: datetime.datetime | None = None
    #: Client id -> the client roles the user holds, directly or through a role. Only the list, and only
    #: with ``include=app_roles``; ``None`` otherwise.
    app_roles: dict[str, list[str]] | None = None


def _user_response(
    user: IAMUser,
    roles: list[str],
    link_ends: datetime.datetime | None = None,
    app_roles: dict[str, list[str]] | None = None,
) -> UserResponse:
    sign_in = ["password"] if user.hashed_password else []
    if user.federated_provider:
        sign_in.append(user.federated_provider)
    return UserResponse(
        id=user.id,
        email=user.email,
        phone_number=user.phone_number,
        first_name=user.first_name,
        last_name=user.last_name,
        is_active=user.is_active,
        email_verified=user.email_verified,
        roles=roles,
        sign_in=sign_in,
        created_at=user.created_at,
        last_sign_in_at=user.last_sign_in_at,
        created_by_client=user.created_by_client,
        directory=user.directory,
        password_link_expires_at=link_ends,
        app_roles=app_roles,
    )


class RoleResponse(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    scopes: list[str]
    is_active: bool = True


class BootstrapRequest(BaseModel):
    email: str
    phone_number: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    password: str
    admin_scope: str = "iam:admin"


async def _get_iam_session() -> AsyncIterator[AsyncSession]:
    """Always-RW session on the primary datasource. Used by IAM routes."""
    from tuvl.core.datasources.postgres import get_primary_rw_session

    async for session in get_primary_rw_session():
        yield session


IamSession = Annotated[AsyncSession, Depends(_get_iam_session)]
AdminUser = Annotated[TokenUser, Depends(require_scope("iam:admin"))]


@bootstrap_router.post(
    "/bootstrap",
    response_model=TokenResponse,
    summary="Create first superadmin user (one-time setup)",
)
async def bootstrap(req: BootstrapRequest, session: IamSession) -> TokenResponse:
    """Bootstrap the IAM with the first administrator account.

    This endpoint is only available when the ``tuvl_system_iam_users`` table is empty.
    On all subsequent calls it returns **409 Conflict**.

    The created user automatically receives a ``superadmin`` role that carries
    the ``iam:admin`` scope (plus any additional scope provided in the request).
    """
    try:
        token = await iam_service.bootstrap(
            session,
            email=req.email,
            password=req.password,
            admin_scope=req.admin_scope,
            phone_number=req.phone_number,
            first_name=req.first_name,
            last_name=req.last_name,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return TokenResponse(access_token=token)


@router.post(
    "/password/set",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Set your own password with a one-time link token",
)
async def set_password(req: SetPasswordRequest, session: IamSession) -> None:
    """Public: the token is the credential. It works once and expires; the user's open sessions end."""
    try:
        await iam_service.set_password_with_token(session, req.token, req.password)
    except AuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


async def send_forgot_link(email: str, client_id: str | None) -> None:
    """After the answer has gone out, so its timing says nothing about the address."""
    from tuvl.core.oidc import directory

    try:
        async for session in _get_iam_session():
            await directory.forgot_password(session, email, client_id)
    except Exception as exc:
        # the kind only: a database error's text repeats the address it was given
        logger.error("auth.password_forgot.failed", error=type(exc).__name__)


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Ask for a link to set a new password",
)
async def forgot_password(
    req: ForgotPasswordRequest, request: Request, tasks: BackgroundTasks
) -> Response:
    """Public. The answer is **202** whoever the address belongs to, and is given before anything is
    looked up: it does not say whether the address has an account. A link is sent, by the application's
    delivery of invitations, only to an active person who has a password; their present password works
    until they use the link, which lasts one hour. One person is sent at most three links an hour.

    **429** with ``Retry-After`` when the asking network address has asked too often, **409** when this
    application sends no links (it is not an OpenID provider with ``TUVL_OIDC_INVITE_WORKFLOW``) and **422**
    for something that is not an email address or a malformed ``client_id``: none depends on whose address
    it is.
    """
    from tuvl.core.oidc import directory

    if directory.delivery_problem():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This application sends no set-password links.",
        )
    wait = iam_service.forgot_wait(request.client.host if request.client else None)
    if wait:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many requests. Try again in {wait} seconds.",
            headers={"Retry-After": str(wait)},
        )
    email = req.email.strip()
    if not directory.is_address(email):
        raise HTTPException(status_code=422, detail="Enter an email address.")
    if req.client_id is not None and not iam_service.is_plain_text(req.client_id):
        raise HTTPException(
            status_code=422, detail="The client_id holds characters that are not allowed."
        )
    tasks.add_task(send_forgot_link, email, req.client_id)
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post(
    "/password/change",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Change your own password",
)
async def change_password(
    req: ChangePasswordRequest,
    request: Request,
    claims: Annotated[Claims, Depends(verify_token)],
    session: IamSession,
) -> None:
    """For the signed-in person: the present password and the new one. Every session of the person
    ends, this one too, so the next step is to sign in with the new password.

    **400** when the present password is wrong; wrong ones count like wrong sign-ins, and **429** with
    ``Retry-After`` follows. **409** for an account without a password here (it signs in through another
    provider), **422** for a new password that breaks the rule or equals the present one.
    """
    try:
        user_id = uuid.UUID(user_from_claims(claims).user_id)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="This token is not a person's."
        ) from None
    try:
        await iam_service.change_own_password(
            session,
            user_id,
            req.current_password,
            req.new_password,
            client_ip=request.client.host if request.client else None,
        )
    except ThrottledError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="The present password is not correct."
        ) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/token",
    response_model=TokenResponse,
    summary="Exchange email + password for an access token (JWT)",
)
async def login(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    session: IamSession,
) -> TokenResponse:
    """Standard OAuth2 password-grant endpoint.

    The ``username`` field must be the user's **email address**.

    On success returns ``{"access_token": "<jwt>", "token_type": "bearer"}``: an
    Ed25519-signed JWT whose ``sub``, ``groups`` and ``scopes`` claims come from
    the user's roles.

    After 5 wrong passwords a login waits 2, 4, 8 ... seconds (up to 15 minutes) before the next
    attempt is judged, and answers **429** with ``Retry-After`` meanwhile, whether or not the login exists.
    **422** for a login with control characters or text that is not valid UTF-8.

    A module signed in through a central tuvl IAM (``provider: tuvl``) refuses it with **403** unless its
    federation file says ``local_login: admins`` (users holding ``iam:admin`` only) or ``all``.
    """
    from tuvl.core.oidc.connector import failed_providers, local_login_mode

    mode = local_login_mode()
    if mode == "off":
        detail = "Sign in through the organisation's sign-in page."
        if failed_providers():
            detail = (
                "Password sign-in is off: this application signs in through a central IAM, and its "
                "federation file could not be loaded (see the server log)."
            )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
    client_ip = request.client.host if request.client else None
    try:
        if mode == "admins":
            user = await iam_service.authenticate_admin(
                session,
                login_str=form.username,
                password=form.password,
                client_ip=client_ip,
                name_the_reason=False,
            )
            token = await iam_service.build_token_for_user(session, user)
            logger.info("auth.login.local_admin", user_id=str(user.id))
        else:
            token = await iam_service.login(
                session, login_str=form.username, password=form.password, client_ip=client_ip
            )
    except ThrottledError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return TokenResponse(access_token=token)


class MeResponse(BaseModel):
    user_id: str
    groups: list[str]
    scopes: list[str]
    #: Profile of the IAM user; ``None`` for a subject that is not one (the dev principal, a service).
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    federated_provider: str | None = None
    created_at: datetime.datetime | None = None
    #: The caller's own client roles, ``{client_id: [role]}``, read on every call; ``{}`` unless this
    #: application is an OpenID provider.
    app_roles: dict[str, list[str]] = {}


CurrentToken = Annotated[str, Depends(_oauth2_scheme)]


@router.get(
    "/jwks.json",
    summary="The public keys that verify tuvl access tokens (JWKS)",
)
async def jwks() -> dict[str, list[dict[str, str]]]:
    """Ed25519 public keys (RFC 8037) for gateways and services that verify tokens
    themselves: the current key first, then any retired key that still verifies tokens
    issued before a rotation (match on ``kid``). Verification alone can't see logouts or
    ended sessions — call ``/auth/me`` (or tuvl) when that matters. An OpenID provider
    (``TUVL_OIDC_ISSUER``) also lists the RSA key of its RS256 ID tokens."""
    from tuvl.core.auth.keys import get_key_manager

    keys = list(get_key_manager().jwks)
    if settings.tuvl_oidc_issuer:
        from tuvl.core.oidc.keys import get_rsa_key

        keys.append(get_rsa_key().jwk)
    return {"keys": keys}


@router.get(
    "/me",
    response_model=MeResponse,
    summary="Return the identity and permissions embedded in the current token",
)
async def get_me(
    claims: Annotated[Claims, Depends(verify_token)], session: IamSession
) -> MeResponse:
    """The calling token's user id, groups and scopes — after verification,
    revocation and session checks (the token's payload alone can't say whether
    it is still valid) — and the user's profile from the IAM directory.

    Groups and scopes are the token's, so they change only when the token is refreshed;
    the profile and, on an OpenID provider, the caller's own client roles (``app_roles``) are read on
    every call. Only the caller's own roles are ever answered."""
    token_user: TokenUser = user_from_claims(claims)
    me = MeResponse(
        user_id=token_user.user_id,
        groups=token_user.groups,
        scopes=token_user.scopes,
    )
    try:
        user_id = uuid.UUID(token_user.user_id)
    except ValueError:
        return me
    user = await iam_service.get_user_by_id(session, user_id)
    if user is None:
        return me
    app_roles: dict[str, list[str]] = {}
    if settings.tuvl_oidc_issuer:
        from tuvl.core.oidc import service as oidc

        app_roles = await oidc.user_app_roles(session, user.id)
    return me.model_copy(
        update={
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "federated_provider": user.federated_provider,
            "created_at": user.created_at,
            "app_roles": app_roles,
        }
    )


async def _recheck_with_provider(session: AsyncSession, user_id: str, provider: str) -> int | None:
    """A session that started at a tuvl provider (the token's ``idp``) is refreshed only while that
    provider still vouches for the user; their roles follow its answer. Returns how long the answer is
    good for. A session that started with a password here carries no ``idp`` and is not asked about."""
    from tuvl.core.oidc import connector
    from tuvl.core.oidc.models import OIDCLink

    unavailable = HTTPException(
        status_code=503, detail="The sign-in provider is unreachable; try again shortly."
    )
    if provider not in connector.tuvl_providers():
        if provider in connector.failed_providers():
            raise unavailable
        raise HTTPException(
            status_code=401, detail="This session's sign-in provider is gone; sign in again."
        )
    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        return None
    user = await iam_service.get_user_by_id(session, uid)
    if user is None:
        return None
    try:
        link = await session.get(OIDCLink, (uid, provider))
        if link is None:
            raise connector.RefreshRefusedError("no provider session is kept for this user")
        return await connector.refresh_with_provider(session, user, link)
    except connector.RefreshRefusedError as exc:
        await iam_service.end_sessions(session, [uid])
        await session.commit()
        logger.info("auth.refresh.provider_refused", user_id=user_id, provider=provider)
        raise HTTPException(status_code=401, detail="Signed out at the sign-in provider.") from exc
    except connector.ProviderError as exc:
        logger.warning("auth.refresh.provider_unreachable", provider=provider, error=str(exc))
        raise unavailable from exc


@router.post(
    "/refresh",
    response_model=TokenResponse,
    summary="Refresh an access token (revokes the old one)",
)
async def refresh_token(
    raw_token: CurrentToken,
    claims: Annotated[Claims, Depends(verify_token)],
    session: IamSession,
) -> TokenResponse:
    """Exchange a valid token for a fresh one with a new expiry.

    The old token is revoked at once, on every worker, so it cannot be reused.
    The caller should discard it after calling this endpoint.
    """
    current_user_info: TokenUser = user_from_claims(claims)
    idp = claims.get("idp")
    max_ttl = None
    if isinstance(idp, str) and idp:
        max_ttl = await _recheck_with_provider(session, current_user_info.user_id, idp)
    else:
        idp = None

    try:
        new_token = await iam_service.refresh(
            session,
            user_id=current_user_info.user_id,
            raw_token=raw_token,
            claims=claims,
            idp=idp,
            max_ttl=max_ttl,
        )
    except AuthenticationError as exc:
        # NOTE: deliberately no WWW-Authenticate header here — the original
        # REST handler never set one on this 401 (unlike /token's), and that
        # asymmetry is preserved exactly.
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return TokenResponse(access_token=new_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current token (logout)",
)
async def logout(
    raw_token: CurrentToken,
    claims: Annotated[Claims, Depends(verify_token)],
    session: IamSession,
) -> None:
    """Invalidate the current bearer token.

    After calling this endpoint every tuvl worker rejects the token (the
    revocation is kept in Redis where a Redis datasource is deployed, in the
    database otherwise).  Clients should discard the token immediately.
    """
    await iam_service.revoke_token(raw_token, claims, session=session)
    await session.commit()
    logger.info("Token revoked via logout.")


@iam_router.post(
    "/admin/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new IAM user",
)
async def create_user(
    req: CreateUserRequest,
    session: IamSession,
    _admin: AdminUser,
) -> UserResponse:
    try:
        user, roles = await iam_service.create_user(
            session,
            email=req.email,
            password=req.password,
            phone_number=req.phone_number,
            first_name=req.first_name,
            last_name=req.last_name,
            is_active=req.is_active,
            directory=req.directory,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PersistenceError as exc:
        raise HTTPException(status_code=500, detail=exc.detail) from exc

    return _user_response(user, roles)


@iam_router.post(
    "/admin/users/{user_id}/invite",
    response_model=InviteResponse,
    summary="Make a one-time link token for a user to set their own password",
)
async def invite_user(
    user_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
    req: InviteRequest | None = None,
) -> InviteResponse:
    if req is not None and req.deliver:
        from tuvl.core.oidc import directory

        try:
            invitation = await directory.invite_by_administrator(session, user_id, req.ttl_hours)
        except directory.DirectoryError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
        return InviteResponse(expires_at=invitation.expires_at)
    try:
        token, expires = await iam_service.issue_password_token(
            session, user_id, ttl_hours=(req.ttl_hours if req else 72)
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return InviteResponse(token=token, expires_at=expires)


@iam_router.get(
    "/admin/users",
    response_model=list[UserResponse],
    summary="List all IAM users",
)
async def list_users(
    session: IamSession,
    _admin: AdminUser,
    response: Response,
    limit: Annotated[
        int | None, Query(ge=1, le=1000, description="At most this many users; omit for all.")
    ] = None,
    offset: Annotated[int, Query(ge=0, description="Skip this many users (ordered by email).")] = 0,
    q: Annotated[
        str | None,
        Query(max_length=200, description="Only users whose address or name holds this."),
    ] = None,
    state: Annotated[
        str | None,
        Query(description="invited (no password and no provider yet), active or off (disabled)."),
    ] = None,
    client: Annotated[
        str | None,
        Query(max_length=64, description="Only users who hold a role of this OpenID client."),
    ] = None,
    directory: Annotated[
        str | None, Query(max_length=64, description="Only the people of this directory.")
    ] = None,
    role: Annotated[
        str | None,
        Query(max_length=128, description="Only members of this role of the provider (staff)."),
    ] = None,
    made_by: Annotated[
        str | None,
        Query(
            max_length=64,
            description="Only people this OpenID client made; none: people no client made.",
        ),
    ] = None,
    include: Annotated[
        str | None,
        Query(max_length=64, description="app_roles: add the client roles each user holds."),
    ] = None,
) -> list[UserResponse]:
    """With ``limit`` the ``X-Total-Count`` header carries how many users match in all."""
    wanted = {part.strip() for part in (include or "").split(",") if part.strip()}
    if wanted - LIST_INCLUDES:
        raise HTTPException(
            status_code=422, detail=f"include may name only: {', '.join(sorted(LIST_INCLUDES))}."
        )
    try:
        pairs = await iam_service.list_users(
            session,
            limit=limit,
            offset=offset,
            q=q,
            state=state,
            client=client,
            directory=directory,
            role=role,
            made_by=made_by,
        )
        if limit is not None:
            total = await iam_service.count_users(
                session,
                q=q,
                state=state,
                client=client,
                directory=directory,
                role=role,
                made_by=made_by,
            )
            response.headers["X-Total-Count"] = str(total)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ends = await iam_service.open_link_ends(session, [u.id for u, _ in pairs])
    held: dict[uuid.UUID, dict[str, list[str]]] | None = None
    if "app_roles" in wanted:
        from tuvl.core.oidc import service as oidc

        held = await oidc.app_roles_for_users(session, [u.id for u, _ in pairs])
    return [
        _user_response(u, roles, ends.get(u.id), None if held is None else held.get(u.id, {}))
        for u, roles in pairs
    ]


@iam_router.get(
    "/admin/users/{user_id}",
    response_model=UserResponse,
    summary="Get a single IAM user",
)
async def get_user(
    user_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
) -> UserResponse:
    try:
        user, roles = await iam_service.get_user(session, user_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    ends = await iam_service.open_link_ends(session, [user.id])
    return _user_response(user, roles, ends.get(user.id))


@iam_router.delete(
    "/admin/users/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete an IAM user",
)
async def delete_user(
    user_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
) -> None:
    try:
        await iam_service.delete_user(session, user_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@iam_router.patch(
    "/admin/users/{user_id}",
    response_model=UserResponse,
    summary="Update a user's password or active status",
)
async def update_user(
    user_id: uuid.UUID,
    req: UpdateUserRequest,
    session: IamSession,
    _admin: AdminUser,
) -> UserResponse:
    """Update an existing IAM user's password and/or ``is_active`` flag.

    Only fields provided (non-null) are changed.  To disable a user without
    changing their password, send ``{"is_active": false}``.
    """
    try:
        user, roles = await iam_service.update_user(
            session,
            user_id,
            password=req.password,
            is_active=req.is_active,
            first_name=req.first_name,
            last_name=req.last_name,
            phone_number=req.phone_number,
            email_verified=req.email_verified,
            directory=req.directory,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    ends = await iam_service.open_link_ends(session, [user.id])
    return _user_response(user, roles, ends.get(user.id))


@iam_router.post(
    "/admin/roles",
    response_model=RoleResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new role with scopes",
)
async def create_role(
    req: CreateRoleRequest,
    session: IamSession,
    _admin: AdminUser,
) -> RoleResponse:
    try:
        role, scopes = await iam_service.create_role(
            session, name=req.name, description=req.description, scopes=req.scopes
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return RoleResponse(
        id=role.id,
        name=role.name,
        description=role.description,
        scopes=scopes,
        is_active=role.is_active,
    )


@iam_router.get(
    "/admin/roles",
    response_model=list[RoleResponse],
    summary="List all roles with their scopes",
)
async def list_roles(
    session: IamSession,
    _admin: AdminUser,
    limit: Annotated[
        int | None, Query(ge=1, le=1000, description="At most this many roles; omit for all.")
    ] = None,
    offset: Annotated[int, Query(ge=0, description="Skip this many roles (ordered by name).")] = 0,
) -> list[RoleResponse]:
    pairs = await iam_service.list_roles(session, limit=limit, offset=offset)
    return [
        RoleResponse(
            id=role.id,
            name=role.name,
            description=role.description,
            scopes=scopes,
            is_active=role.is_active,
        )
        for role, scopes in pairs
    ]


@iam_router.delete(
    "/admin/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a role (and all its scope and user assignments)",
)
async def delete_role(
    role_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
) -> None:
    try:
        await iam_service.delete_role(session, role_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@iam_router.patch(
    "/admin/roles/{role_id}",
    response_model=RoleResponse,
    summary="Update a role's description or active status",
)
async def update_role(
    role_id: uuid.UUID,
    req: UpdateRoleRequest,
    session: IamSession,
    _admin: AdminUser,
) -> RoleResponse:
    """Update an existing IAM role's ``description`` and/or ``is_active`` flag.

    Only fields present in the request body are changed; passing ``{"description": null}``
    clears the description, while omitting ``description`` leaves it unchanged.
    """
    fields = req.model_fields_set
    try:
        role, scopes = await iam_service.update_role(
            session,
            role_id,
            description=req.description if "description" in fields else iam_service.UNSET,
            is_active=(
                req.is_active
                if "is_active" in fields and req.is_active is not None
                else iam_service.UNSET
            ),
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RoleResponse(
        id=role.id,
        name=role.name,
        description=role.description,
        scopes=scopes,
        is_active=role.is_active,
    )


@iam_router.patch(
    "/admin/roles/{role_id}/scopes",
    response_model=RoleResponse,
    summary="Replace all scopes on a role",
)
async def update_role_scopes(
    role_id: uuid.UUID,
    req: UpdateRoleScopesRequest,
    session: IamSession,
    _admin: AdminUser,
) -> RoleResponse:
    """Atomically replace the full scope set for a role.

    All existing ``IAMRoleScope`` rows for this role are deleted and replaced
    with the provided list.  An empty list removes all scopes.
    """
    try:
        role, scopes = await iam_service.update_role_scopes(session, role_id, req.scopes)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RoleResponse(
        id=role.id,
        name=role.name,
        description=role.description,
        scopes=scopes,
        is_active=role.is_active,
    )


@iam_router.post(
    "/admin/users/{user_id}/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Assign a role to a user",
)
async def assign_role(
    user_id: uuid.UUID,
    role_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
) -> None:
    try:
        await iam_service.assign_role(session, user_id, role_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@iam_router.delete(
    "/admin/users/{user_id}/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke a role from a user",
)
async def revoke_role(
    user_id: uuid.UUID,
    role_id: uuid.UUID,
    session: IamSession,
    _admin: AdminUser,
) -> None:
    try:
        await iam_service.revoke_role(session, user_id, role_id)
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
