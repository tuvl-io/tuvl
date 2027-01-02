"""The OpenID provider endpoints (OpenID Connect Core, authorization code flow with PKCE).

Mounted when ``TUVL_OIDC_ISSUER`` is set. Clients are the project's ``kind: OIDCClient`` documents.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hmac
import secrets
import uuid
from typing import Annotated, Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import jwt
from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import iam_service
from tuvl.core.auth.iam_service import AuthenticationError, ThrottledError
from tuvl.core.auth.router import IamSession, send_forgot_link
from tuvl.core.auth.schemas import SCOPE_NAME_RE
from tuvl.core.logger import logger
from tuvl.core.oidc import access, directory, pages, service
from tuvl.core.oidc.clients import OIDCClient, origin_of
from tuvl.core.oidc.directory import DirectoryError
from tuvl.core.oidc.service import OAuthError
from tuvl.core.oidc.stored_clients import find_client

router = APIRouter(tags=["oidc"])

SSO_COOKIE = "tuvl_sso"
CSRF_COOKIE = "tuvl_oidc_csrf"
#: its own, so that opening the forgot page leaves a sign-in form in another tab working
FORGOT_CSRF_COOKIE = "tuvl_oidc_forgot_csrf"
#: what the sign-in form carries back unchanged, to repeat the authorization request after it
REQUEST_FIELDS = (
    "client_id",
    "redirect_uri",
    "response_type",
    "scope",
    "state",
    "nonce",
    "code_challenge",
    "code_challenge_method",
)
_NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache"}


def _secure() -> bool:
    return service.issuer().startswith("https://")


def _set_sso_cookie(response: Response, cookie: str) -> None:
    from tuvl.core.config import settings

    response.set_cookie(
        SSO_COOKIE,
        cookie,
        max_age=settings.tuvl_oidc_session_hours * 3600,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_secure(),
    )


# ── Discovery ─────────────────────────────────────────────────────────────────


@router.get("/.well-known/openid-configuration", summary="OpenID provider metadata")
async def discovery() -> JSONResponse:
    base = service.issuer()
    return JSONResponse(
        {
            "issuer": base,
            "authorization_endpoint": f"{base}/oidc/authorize",
            "token_endpoint": f"{base}/oidc/token",
            "userinfo_endpoint": f"{base}/oidc/userinfo",
            "end_session_endpoint": f"{base}/oidc/logout",
            "jwks_uri": f"{base}/auth/jwks.json",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256", "EdDSA"],
            "scopes_supported": list(service.SUPPORTED_SCOPES),
            "claims_supported": [
                "sub",
                "iss",
                "aud",
                "exp",
                "iat",
                "auth_time",
                "nonce",
                "sid",
                "azp",
                "name",
                "given_name",
                "family_name",
                "directory",
                "email",
                "email_verified",
                "roles",
            ],
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "prompt_values_supported": ["none", "login"],
        },
        headers={"Cache-Control": "public, max-age=300"},
    )


# ── Authorization ─────────────────────────────────────────────────────────────


def _not_registered() -> Response:
    return pages.message_page(
        "Sign-in request refused", "This application is not registered.", status=400
    )


async def _client_and_redirect(
    db: AsyncSession, params: dict[str, str]
) -> tuple[OIDCClient, str] | Response:
    """The client and its registered redirect URI, or the error page: these two are never redirected to
    before they are known to be the client's own."""
    client = await find_client(db, params.get("client_id", ""))
    if client is None:
        return _not_registered()
    redirect_uri = params.get("redirect_uri", "")
    if redirect_uri not in client.redirect_uris:
        return pages.message_page(
            "Sign-in request refused",
            "This application asked to return to an address it has not registered.",
            status=400,
        )
    return client, redirect_uri


def _redirect(redirect_uri: str, values: dict[str, str | None]) -> RedirectResponse:
    values = {**values, "iss": service.issuer()}
    query = urlencode({k: v for k, v in values.items() if v is not None})
    joiner = "&" if "?" in redirect_uri else "?"
    return RedirectResponse(f"{redirect_uri}{joiner}{query}", status_code=303, headers=_NO_STORE)


def _error_redirect(redirect_uri: str, state: str | None, error: OAuthError) -> RedirectResponse:
    return _redirect(
        redirect_uri, {"error": error.error, "error_description": error.description, "state": state}
    )


def _check_request(params: dict[str, str]) -> str:
    """The granted scope; :class:`OAuthError` for anything the client got wrong."""
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "only response_type=code is supported")
    scope = service.granted_scopes(params.get("scope", ""))
    if params.get("code_challenge_method") != "S256" or not params.get("code_challenge"):
        raise OAuthError("invalid_request", "PKCE is required: code_challenge with method S256")
    if not 43 <= len(params["code_challenge"]) <= 128:
        raise OAuthError("invalid_request", "code_challenge is malformed")
    for key in ("state", "nonce"):
        if len(params.get(key) or "") > 512:
            raise OAuthError("invalid_request", f"{key} is too long")
    return scope


def _own_providers() -> list[tuple[str, str]]:
    """This provider's own federation providers (Google, Microsoft ...): name and label."""
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    return [
        (name, entry.get("metadata", {}).get("description") or name.capitalize())
        for name, entry in sorted(FEDERATION_REGISTRY.items())
        if entry.get("spec", {}).get("provider") != "tuvl"
    ]


def _provider_start(name: str, params: dict[str, str]) -> str:
    """Where a sign-in through one of this provider's own federation providers starts: it comes back to
    the authorization request it interrupts."""
    resume = "/oidc/authorize?" + urlencode(
        {k: v for k, v in params.items() if k in REQUEST_FIELDS}
    )
    return f"/auth/oauth/{name}/start?" + urlencode({"continue": resume})


def _provider_links(params: dict[str, str]) -> list[tuple[str, str]]:
    """Sign-in buttons for this provider's own federation (Google, Microsoft ...)."""
    return [(label, _provider_start(name, params)) for name, label in _own_providers()]


def _to_sign_in_page(
    client: OIDCClient, params: dict[str, str], **say: str | None
) -> RedirectResponse:
    """Send the browser to the application's own sign-in page, with the authorization request to post
    back and, in *say*, what the page has to tell the person. Never an address or anything the person
    typed: the page shows its own form."""
    values: dict[str, str | None] = {k: params[k] for k in REQUEST_FIELDS if params.get(k)}
    values["providers"] = ",".join(name for name, _ in _own_providers()) or None
    # the page may link to /oidc/forgot here, with the request's fields as its query
    values["forgot"] = None if directory.delivery_problem() else "1"
    if "login" in (params.get("prompt") or "").split():
        values["prompt"] = "login"
    values.update(say)
    query = urlencode({k: v for k, v in values.items() if v is not None})
    return RedirectResponse(f"{client.sign_in_page}?{query}", status_code=303, headers=_NO_STORE)


#: what the application's own sign-in page is told (``error``), for each answer of the provider's form
_PAGE_ERRORS = {400: "expired", 401: "invalid_credentials", 429: "too_many_attempts"}


def _login_form(
    params: dict[str, str],
    client: OIDCClient,
    *,
    email: str = "",
    error: str | None = None,
    status: int = 200,
    retry_after: int | None = None,
) -> Response:
    if client.sign_in_page:
        if error is None:
            return _to_sign_in_page(client, params)
        return _to_sign_in_page(
            client,
            params,
            error=_PAGE_ERRORS.get(status, "refused"),
            error_description=error,
            retry_after=str(retry_after) if retry_after is not None else None,
        )
    csrf = secrets.token_urlsafe(24)
    fields = {k: params[k] for k in REQUEST_FIELDS if params.get(k)}
    response = pages.login_page(
        request_fields=fields,
        csrf=csrf,
        client_name=client.description or client.client_id,
        email=email,
        error=error,
        providers=_provider_links(params),
        status=status,
        forgot=None if directory.delivery_problem() else "/oidc/forgot?" + urlencode(fields),
    )
    _set_csrf_cookie(response, csrf)
    return response


def _set_csrf_cookie(response: Response, csrf: str, name: str = CSRF_COOKIE) -> None:
    response.set_cookie(
        name,
        csrf,
        max_age=1800,
        path="/oidc",
        httponly=True,
        samesite="strict",
        secure=_secure(),
    )


_NO_ACCESS = OAuthError("access_denied", "the user has no access to this application")


async def _no_access(
    db: AsyncSession, client: OIDCClient, session: Any, params: dict[str, str]
) -> Response:
    """The answer to a signed-in user a ``require_role`` client turns away: no code is issued."""
    logger.warning(
        "oidc.authorize.no_role", client_id=client.client_id, user_id=str(session.user_id)
    )
    if "none" in (params.get("prompt") or "").split():
        return _error_redirect(params["redirect_uri"], params.get("state"), _NO_ACCESS)
    if client.sign_in_page:
        # prompt=login: the page's links ask for a sign-in, or the session this browser holds would
        # answer in its place
        return _to_sign_in_page(
            client,
            params,
            error="no_access",
            error_description=(
                f"This account has no access to {client.description or client.client_id}. "
                "Ask the person who manages it there to add you."
            ),
            prompt="login",
        )
    user = await iam_service.get_user_by_id(db, session.user_id)
    again = "/oidc/authorize?" + urlencode(
        {**{k: v for k, v in params.items() if k in REQUEST_FIELDS}, "prompt": "login"}
    )
    return pages.no_access_page(
        client_name=client.description or client.client_id,
        email=user.email if user else "",
        sign_in_again=again,
    )


async def _finish(
    db: AsyncSession, client: OIDCClient, session: Any, params: dict[str, str], scope: str
) -> Response:
    try:
        # before the check: a change of the application's access waits for this issue, or is seen by it
        await service.hold(db, client)
    except OAuthError:
        return _not_registered()
    if await service.turned_away(db, client, session.user_id):
        return await _no_access(db, client, session, params)
    try:
        code = await service.issue_code(
            db,
            client=client,
            session=session,
            redirect_uri=params["redirect_uri"],
            scope=scope,
            nonce=params.get("nonce") or None,
            code_challenge=params["code_challenge"],
        )
    except OAuthError:
        return _not_registered()
    logger.info(
        "oidc.authorize.code_issued", client_id=client.client_id, user_id=str(session.user_id)
    )
    return _redirect(params["redirect_uri"], {"code": code, "state": params.get("state")})


@router.get("/oidc/authorize", summary="Start an OpenID sign-in (authorization code flow)")
async def authorize(request: Request, db: IamSession) -> Response:
    params = dict(request.query_params.items())
    checked = await _client_and_redirect(db, params)
    if isinstance(checked, Response):
        return checked
    client, redirect_uri = checked
    state = params.get("state")
    try:
        scope = _check_request(params)
    except OAuthError as exc:
        return _error_redirect(redirect_uri, state, exc)
    prompt = set((params.get("prompt") or "").split())
    live = (
        None
        if "login" in prompt
        else await service.find_session(db, request.cookies.get(SSO_COOKIE))
    )
    if live is not None and params.get("max_age", "").isdigit():
        age = service.now() - live[0].auth_time
        if age > datetime.timedelta(seconds=int(params["max_age"])):
            live = None
    if live is not None:
        return await _finish(db, client, live[0], params, scope)
    if "none" in prompt:
        return _error_redirect(
            redirect_uri, state, OAuthError("login_required", "the user is not signed in")
        )
    wanted = params.get("provider")
    if wanted and wanted in {name for name, _ in _own_providers()}:
        return RedirectResponse(_provider_start(wanted, params), status_code=303, headers=_NO_STORE)
    return _login_form(params, client)


@router.post("/oidc/login", include_in_schema=False)
async def login(request: Request, db: IamSession) -> Response:
    form = await request.form()
    params = {k: str(form.get(k, "")) for k in REQUEST_FIELDS if form.get(k)}
    checked = await _client_and_redirect(db, params)
    if isinstance(checked, Response):
        return checked
    client, redirect_uri = checked
    try:
        scope = _check_request(params)
    except OAuthError as exc:
        return _error_redirect(redirect_uri, params.get("state"), exc)
    if client.sign_in_page:
        # The form is on the application's page, which holds no cookie of this provider: the browser
        # says where the form was, and only the registered page's own origin is taken.
        ours = origin_of(request.headers.get("origin")) == client.sign_in_origin
        if "login" in str(form.get("prompt", "")).split():
            params["prompt"] = "login"
    else:
        csrf = str(form.get("csrf", ""))
        cookie_csrf = request.cookies.get(CSRF_COOKIE, "")
        ours = bool(csrf) and hmac.compare_digest(csrf.encode(), cookie_csrf.encode())
    if not ours:
        return _login_form(params, client, error="The sign-in form expired. Try again.", status=400)
    email = str(form.get("email", "")).strip()
    try:
        user = await iam_service._verified_user(
            db,
            login_str=email,
            password=str(form.get("password", "")),
            client_ip=request.client.host if request.client else None,
        )
    except ThrottledError as exc:
        return _login_form(
            params,
            client,
            email=email,
            error=f"Too many attempts. Try again in {exc.retry_after} seconds.",
            status=429,
            retry_after=int(exc.retry_after),
        )
    except (AuthenticationError, iam_service.ValidationError):
        shown = email if iam_service.is_plain_text(email) else ""
        return _login_form(
            params, client, email=shown, error="Incorrect email or password.", status=401
        )
    await iam_service.note_sign_in(db, user)
    cookie, session = await service.start_session(db, user)
    response = await _finish(db, client, session, params, scope)
    _set_sso_cookie(response, cookie)
    response.delete_cookie(CSRF_COOKIE, path="/oidc")
    logger.info("oidc.login.password", user_id=str(user.id), client_id=client.client_id)
    return response


# ── Forgot password ───────────────────────────────────────────────────────────


def _forgot_form(
    fields: dict[str, str], *, error: str | None = None, status: int = 200
) -> Response:
    csrf = secrets.token_urlsafe(24)
    response = pages.forgot_page(
        request_fields=fields,
        csrf=csrf,
        sign_in=_back_to_sign_in(fields),
        error=error,
        status=status,
    )
    _set_csrf_cookie(response, csrf, FORGOT_CSRF_COOKIE)
    return response


def _sign_in_fields(values: Any) -> dict[str, str]:
    return {k: str(values[k])[:2000] for k in REQUEST_FIELDS if values.get(k)}


def _back_to_sign_in(fields: dict[str, str]) -> str | None:
    """The sign-in the person came from; it is checked again when they follow the link."""
    if not (fields.get("client_id") and fields.get("redirect_uri")):
        return None
    return "/oidc/authorize?" + urlencode(fields)


@router.get("/oidc/forgot", include_in_schema=False)
async def forgot_form(request: Request) -> Response:
    """The provider's page to ask for a link to set a new password. A sign-in page, the provider's own
    or an application's, links here with the authorization request's fields as the query. A provider that
    sends no links says so here (409), before anybody types an address: a page of an application's own
    can ask this route whether to offer the link."""
    return _sends_no_links() or _forgot_form(_sign_in_fields(request.query_params))


def _sends_no_links() -> Response | None:
    if not directory.delivery_problem():
        return None
    return pages.message_page(
        "Set a new password",
        "This application sends no set-password links. Ask its administrator for one.",
        status=409,
    )


@router.post("/oidc/forgot", include_in_schema=False)
async def forgot(request: Request, tasks: BackgroundTasks) -> Response:
    if (no_links := _sends_no_links()) is not None:
        return no_links
    form = await request.form()
    fields = _sign_in_fields(form)
    csrf = str(form.get("csrf", ""))
    cookie_csrf = request.cookies.get(FORGOT_CSRF_COOKIE, "")
    if not (csrf and hmac.compare_digest(csrf.encode(), cookie_csrf.encode())):
        return _forgot_form(fields, error="The form expired. Try again.", status=400)
    wait = iam_service.forgot_wait(request.client.host if request.client else None)
    if wait:
        response = _forgot_form(
            fields, error=f"Too many requests. Try again in {wait} seconds.", status=429
        )
        response.headers["Retry-After"] = str(wait)
        return response
    email = str(form.get("email", "")).strip()
    if not directory.is_address(email):
        return _forgot_form(fields, error="Enter an email address.", status=422)
    tasks.add_task(send_forgot_link, email, fields.get("client_id"))
    response = pages.forgot_sent_page(sign_in=_back_to_sign_in(fields))
    response.delete_cookie(FORGOT_CSRF_COOKIE, path="/oidc")
    return response


async def start_federated_session(user: Any, db: AsyncSession, resume: str) -> RedirectResponse:
    """After a sign-in through one of this provider's own federation providers: the single sign-on
    session, then back to the authorization request it interrupted."""
    if not resume.startswith("/oidc/authorize?"):
        raise ValueError("not an authorization request")
    cookie, _ = await service.start_session(db, user)
    response = RedirectResponse(resume, status_code=303, headers=_NO_STORE)
    _set_sso_cookie(response, cookie)
    return response


async def federated_sign_in_refused(
    db: AsyncSession, resume: str, message: str, status: int
) -> Response:
    """The answer when a sign-in through one of this provider's own federation providers is refused: the
    browser left the sign-in page, so it gets a page. Its link asks for the sign-in page again
    (``prompt=login``), or a session the browser still holds would answer in its place."""
    fields = {k: v for k, v in parse_qsl(urlsplit(resume).query) if k in REQUEST_FIELDS}
    client = await find_client(db, fields.get("client_id", ""))
    if (
        client is not None
        and client.sign_in_page
        and fields.get("redirect_uri") in client.redirect_uris
    ):
        return _to_sign_in_page(
            client, fields, error="refused", error_description=message, prompt="login"
        )
    again = "/oidc/authorize?" + urlencode({**fields, "prompt": "login"})
    return pages.refused_page(message, sign_in_again=again, status=status)


# ── Token ─────────────────────────────────────────────────────────────────────


def _oauth_error(exc: OAuthError) -> JSONResponse:
    headers = dict(_NO_STORE)
    if exc.error == "invalid_client":
        headers["WWW-Authenticate"] = 'Basic realm="oidc"'
    return JSONResponse(
        {"error": exc.error, "error_description": exc.description},
        status_code=exc.status,
        headers=headers,
    )


async def _authenticate_client(
    db: AsyncSession, request: Request, form: dict[str, str]
) -> OIDCClient:
    client_id = secret = None
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode()
            left, _, right = raw.partition(":")
            client_id, secret = unquote(left), unquote(right)
        except (binascii.Error, UnicodeDecodeError) as exc:
            raise OAuthError("invalid_client", "client authentication failed", 401) from exc
    elif form.get("client_secret"):
        client_id, secret = form.get("client_id"), form.get("client_secret")
    client = await find_client(db, client_id or "")
    if client is None or not secret or not client.secret_matches(secret):
        logger.warning("oidc.client.auth_failed", client_id=(client_id or "")[:64])
        raise OAuthError("invalid_client", "client authentication failed", 401)
    if form.get("client_id") and form["client_id"] != client.client_id:
        raise OAuthError("invalid_client", "client_id does not match the authenticated client", 401)
    return client


@router.post("/oidc/token", summary="Exchange a code or refresh token for tokens")
async def token(request: Request, db: IamSession) -> JSONResponse:
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        client = await _authenticate_client(db, request, form)
        grant_type = form.get("grant_type")
        if grant_type == "authorization_code":
            code = await service.redeem_code(
                db,
                client=client,
                code=form.get("code", ""),
                redirect_uri=form.get("redirect_uri", ""),
                verifier=form.get("code_verifier", ""),
            )
            live = await service._session_by_id(db, code.session_id, touch=False)
            if live is None or live[1].id != code.user_id:
                raise OAuthError("invalid_grant", "the sign-in session has ended")
            grant = service.Grant(
                client=client,
                user=live[1],
                session_id=code.session_id,
                scope=code.scope,
                auth_time=code.auth_time,
                nonce=code.nonce,
            )
        elif grant_type == "refresh_token":
            if not client.refresh_tokens:
                raise OAuthError("unauthorized_client", "this client does not use refresh tokens")
            grant = await service.refresh_grant(
                db, client=client, refresh_token=form.get("refresh_token", "")
            )
        else:
            raise OAuthError("unsupported_grant_type", "use authorization_code or refresh_token")
        await service.hold(db, client)
        if await service.turned_away(db, client, grant.user.id):
            # the answer an ended session gets: the application signs the user out
            if grant.family:
                await service._revoke_family(db, grant.family)
            logger.warning(
                "oidc.token.no_role", client_id=client.client_id, user_id=str(grant.user.id)
            )
            raise OAuthError("invalid_grant", _NO_ACCESS.description)
        body = await service.issue_tokens(db, grant)
    except OAuthError as exc:
        return _oauth_error(exc)
    logger.info("oidc.token.issued", client_id=client.client_id, grant_type=grant_type)
    return JSONResponse(body, headers=_NO_STORE)


# ── UserInfo ──────────────────────────────────────────────────────────────────


async def _userinfo(request: Request, db: AsyncSession) -> JSONResponse:
    header = request.headers.get("authorization", "")
    token_value = header[7:].strip() if header.lower().startswith("bearer ") else ""
    found = await service.access_grant(db, token_value) if token_value else None
    # the tokens of an application that is switched off or gone are not honoured
    client = await find_client(db, found[0].client_id) if found is not None else None
    if found is None or client is None or not await access.signs_in(db, client, found[1].id):
        return JSONResponse(
            {"error": "invalid_token"},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"', **_NO_STORE},
        )
    row, user = found
    return JSONResponse(
        await service.user_claims(db, user, row.client_id, row.scope), headers=_NO_STORE
    )


@router.get("/oidc/userinfo", summary="Claims about the signed-in user")
async def userinfo_get(request: Request, db: IamSession) -> JSONResponse:
    return await _userinfo(request, db)


@router.post("/oidc/userinfo", include_in_schema=False)
async def userinfo_post(request: Request, db: IamSession) -> JSONResponse:
    return await _userinfo(request, db)


# ── Logout ────────────────────────────────────────────────────────────────────


def _hinted_client(id_token_hint: str | None) -> str | None:
    """The audience of an ID token this provider issued (expired is fine)."""
    if not id_token_hint:
        return None
    try:
        header = jwt.get_unverified_header(id_token_hint)
        if header.get("alg") == "EdDSA":
            from tuvl.core.auth.keys import get_key_manager

            key: Any = get_key_manager().verification_key(header.get("kid"))
        else:
            from tuvl.core.oidc.keys import get_rsa_key

            key = get_rsa_key().private_key.public_key()
        claims = jwt.decode(
            id_token_hint,
            key,
            algorithms=["EdDSA", "RS256"],
            issuer=service.issuer(),
            options={"verify_exp": False, "verify_aud": False},
        )
    except jwt.PyJWTError:
        return None
    aud = claims.get("aud")
    return aud if isinstance(aud, str) else None


@router.get("/oidc/logout", summary="End the single sign-on session (RP-initiated logout)")
async def logout(
    request: Request,
    db: IamSession,
    client_id: str | None = None,
    post_logout_redirect_uri: str | None = None,
    state: str | None = None,
    id_token_hint: str | None = None,
) -> Response:
    cookie = request.cookies.get(SSO_COOKIE)
    if cookie:
        await service.end_session(db, service.digest(cookie))
    client = await find_client(db, client_id or _hinted_client(id_token_hint) or "")
    if client is not None and post_logout_redirect_uri in client.post_logout_redirect_uris:
        target = post_logout_redirect_uri
        if state:
            target += ("&" if "?" in target else "?") + urlencode({"state": state})
        response: Response = RedirectResponse(target, status_code=303, headers=_NO_STORE)
    else:
        response = pages.message_page(
            "Signed out", "You are signed out. You can close this window."
        )
    response.delete_cookie(SSO_COOKIE, path="/")
    return response


# ── A client publishes its roles ──────────────────────────────────────────────


class PublishedRole(BaseModel):
    name: str = Field(max_length=128)
    description: str | None = Field(default=None, max_length=500)
    scopes: list[Annotated[str, Field(max_length=256)]] = Field(
        default_factory=list, max_length=200
    )


class PublishRolesRequest(BaseModel):
    roles: list[PublishedRole] = Field(max_length=500)


@router.post("/oidc/roles", summary="A client application publishes its role catalogue")
async def publish_roles(request: Request, db: IamSession) -> JSONResponse:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        body = PublishRolesRequest.model_validate(await request.json())
    except ValueError as exc:
        return JSONResponse(
            {"error": "invalid_request", "error_description": str(exc)[:500]}, status_code=400
        )
    names = [r.name for r in body.roles]
    # the rule every tuvl application applies to its own role names
    bad = [n for n in names if not SCOPE_NAME_RE.fullmatch(n)]
    repeated = sorted({n for n in names if names.count(n) > 1})
    if bad or repeated:
        problem = (
            f"invalid role names: {bad[:10]}" if bad else f"role names sent twice: {repeated[:10]}"
        )
        return JSONResponse(
            {"error": "invalid_request", "error_description": problem}, status_code=400
        )
    result = await service.publish_catalogue(
        db, client.client_id, [r.model_dump() for r in body.roles]
    )
    return JSONResponse({"client_id": client.client_id, **result})


# ── A client creates its own users and gives its own roles ────────────────────

_TTL = Field(
    default=iam_service.PASSWORD_TOKEN_DEFAULT_HOURS, ge=1, le=iam_service.PASSWORD_TOKEN_MAX_HOURS
)
_REFUSALS = {
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    415: "unsupported_media_type",
    422: "invalid_request",
    429: "too_many_requests",
    503: "temporarily_unavailable",
}


class NewUserRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(max_length=254)
    first_name: str | None = Field(default=None, max_length=directory.NAME_MAX)
    last_name: str | None = Field(default=None, max_length=directory.NAME_MAX)
    roles: list[Annotated[str, Field(max_length=128)]] = Field(default_factory=list, max_length=50)
    invite_ttl_hours: int = _TTL
    #: the directory of people the new person goes into; left out: the one it may write to
    directory: str | None = Field(default=None, max_length=64)


class InviteAgainRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invite_ttl_hours: int = _TTL


class PasswordLinkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ttl_hours: int = Field(default=24, ge=1, le=iam_service.PASSWORD_TOKEN_MAX_HOURS)


def _refused(client: OIDCClient, exc: DirectoryError, user_id: str | None = None) -> JSONResponse:
    logger.warning(
        "oidc.directory.refused",
        client_id=client.client_id,
        user_id=user_id,
        status=exc.status,
        reason=exc.detail,
    )
    headers = dict(_NO_STORE)
    if exc.retry_after is not None:
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse(
        {"error": _REFUSALS.get(exc.status, "error"), "error_description": exc.detail},
        status_code=exc.status,
        headers=headers,
    )


async def _body[T: BaseModel](request: Request, model: type[T]) -> T:
    raw = await request.body()
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if raw and kind != "application/json":
        # a form posted from a page in a browser cannot say application/json
        raise DirectoryError(415, "send the body as application/json")
    try:
        return model.model_validate_json(raw or b"{}")
    except ValidationError as exc:
        # the field and the rule only: pydantic's own text repeats the value that was sent
        problems = "; ".join(
            f"{'.'.join(str(part) for part in e['loc']) or 'body'}: {e['msg']}"
            for e in exc.errors()[:5]
        )
        raise DirectoryError(422, problems) from exc


def _user_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise DirectoryError(404, "User not found.") from None


def _person(person: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(jsonable_encoder(person), status_code=status, headers=_NO_STORE)


def _done() -> Response:
    return Response(status_code=204, headers=_NO_STORE)


@router.post("/oidc/users", summary="A client application creates a user and has them invited")
async def create_client_user(request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        body = await _body(request, NewUserRequest)
        user, created = await directory.create_person(
            db,
            client,
            email=body.email,
            first_name=body.first_name,
            last_name=body.last_name,
            roles=body.roles,
            ttl_hours=body.invite_ttl_hours,
            directory_id=body.directory,
        )
        return _person(await directory.describe(db, client, user), 201 if created else 200)
    except DirectoryError as exc:
        return _refused(client, exc)


@router.get("/oidc/users/{user_id}", summary="A user a client application made or gave a role")
async def get_client_user(user_id: str, request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        user = await directory.visible(db, client, _user_id(user_id))
        return _person(await directory.describe(db, client, user))
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])


@router.post(
    "/oidc/users/{user_id}/invite",
    summary="A client application has a user it made invited again",
)
async def invite_client_user(user_id: str, request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        body = await _body(request, InviteAgainRequest)
        invitation = await directory.invite_again(
            db, client, _user_id(user_id), body.invite_ttl_hours
        )
        return _person(
            {
                "id": invitation.user_id,
                "state": "invited",
                "invite_expires_at": invitation.expires_at,
            }
        )
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])


@router.post(
    "/oidc/users/{user_id}/password-link",
    summary="A client application has a new set-password link sent to a user it made",
)
async def reset_client_user(user_id: str, request: Request, db: IamSession) -> Response:
    """For a person who has a password already: their present one works until they use the link."""
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        body = await _body(request, PasswordLinkRequest)
        invitation = await directory.reset_by_client(db, client, _user_id(user_id), body.ttl_hours)
        return _person(
            {"id": invitation.user_id, "state": "active", "link_expires_at": invitation.expires_at}
        )
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])


@router.delete(
    "/oidc/users/{user_id}",
    summary="A client application removes a user it made who has not signed in",
)
async def remove_client_user(user_id: str, request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        await directory.remove_person(db, client, _user_id(user_id))
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])
    return _done()


@router.put(
    "/oidc/users/{user_id}/roles/{role}", summary="A client application gives one of its roles"
)
async def give_client_role(user_id: str, role: str, request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        await directory.give_role(db, client, _user_id(user_id), role)
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])
    return _done()


@router.delete(
    "/oidc/users/{user_id}/roles/{role}", summary="A client application takes one of its roles"
)
async def take_client_role(user_id: str, role: str, request: Request, db: IamSession) -> Response:
    try:
        client = await _authenticate_client(db, request, {})
    except OAuthError as exc:
        return _oauth_error(exc)
    try:
        await directory.take_role(db, client, _user_id(user_id), role)
    except DirectoryError as exc:
        return _refused(client, exc, user_id[:64])
    return _done()
