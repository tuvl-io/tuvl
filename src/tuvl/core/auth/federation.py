"""Federated login: OAuth 2.0 authorization-code and device flows, and federation-provider admin.

Google, GitHub and Microsoft sign in through ``GET /auth/oauth/{provider}/start`` and ``/callback``;
GitHub also offers a device flow for CLIs (``POST /auth/oauth/{provider}/device/start`` and ``/poll``).
Provider settings come from the project's ``federation/*.yaml`` files (``FEDERATION_REGISTRY``) or, for
the built-in providers, from ``TUVL_OAUTH_*`` settings. ``router`` belongs to the ``auth`` API group;
``admin_router`` (``/auth/admin/federation``) to the ``iam`` group.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from typing import Annotated, Any
from urllib.parse import quote_plus, urlencode, urlparse

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from tuvl.core.auth import iam_service
from tuvl.core.auth.iam_service import NotFoundError, ParseError, ValidationError
from tuvl.core.auth.models import IAMRole, IAMUser, IAMUserRole
from tuvl.core.auth.router import AdminUser, IamSession, TokenResponse
from tuvl.core.auth.state_store import oauth_state_store
from tuvl.core.config import settings
from tuvl.core.infra.http_client import get_http_client
from tuvl.core.logger import logger

router = APIRouter(prefix="/auth", tags=["auth"])
admin_router = APIRouter(prefix="/auth", tags=["iam"])


# Built-in URL/scope defaults for well-known providers.
# Can be overridden per-provider in the YAML spec.
_BUILTIN_URLS: dict[str, dict[str, str]] = {
    "google": {
        "auth_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
    },
    "github": {
        "auth_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "userinfo_url": "https://api.github.com/user",
        "scope": "read:user user:email",
    },
    "microsoft": {
        "auth_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        "token_url": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "userinfo_url": "https://graph.microsoft.com/oidc/userinfo",
        "scope": "openid email profile User.Read",
    },
}


def _provider_config(provider: str) -> tuple[dict[str, str], str, str]:
    """Return (urls_dict, client_id, client_secret) for *provider* or raise 404/501.

    Resolution order:
    1. FEDERATION_REGISTRY (YAML files in project's federation/ directory)
    2. Legacy env-var fallback (TUVL_OAUTH_<PROVIDER>_* settings)
    """
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    reg_entry = FEDERATION_REGISTRY.get(provider)

    if reg_entry is not None:
        spec = reg_entry.get("spec", {})
        provider_type: str = spec.get("provider", provider)
        tenant: str = spec.get("tenant_id", "common")

        # Start from built-in defaults for this provider type, then overlay YAML overrides
        base = {
            k: v.replace("{tenant}", tenant)
            for k, v in _BUILTIN_URLS.get(provider_type, {}).items()
        }
        for key in ("auth_url", "token_url", "userinfo_url", "scope"):
            if spec.get(key):
                base[key] = spec[key]

        client_id: str = spec.get("client_id", "")
        client_secret: str = spec.get("client_secret", "")
        missing = [
            key
            for key in ("auth_url", "token_url", "userinfo_url", "scope")
            if provider_type != "tuvl" and not base.get(key)
        ]
        if missing:
            raise HTTPException(
                status_code=501,
                detail=(
                    f"Federation provider '{provider}' is not fully configured: "
                    f"{', '.join('spec.' + key for key in missing)} missing. "
                    f"Edit federation/{provider}.yaml."
                ),
            )
    else:
        # Legacy env-var fallback (settings-based, no YAML)
        builtin = _BUILTIN_URLS.get(provider)
        if builtin is None:
            raise HTTPException(
                status_code=404,
                detail=f"Unknown provider '{provider}'. Configure a federation/{provider}.yaml or use: {list(_BUILTIN_URLS)}.",
            )
        tenant = settings.tuvl_oauth_microsoft_tenant_id or "common"
        base = {k: v.replace("{tenant}", tenant) for k, v in builtin.items()}
        client_id = getattr(settings, f"tuvl_oauth_{provider}_client_id", "")
        client_secret = getattr(settings, f"tuvl_oauth_{provider}_client_secret", "")

    if not client_id or not client_secret:
        raise HTTPException(
            status_code=501,
            detail=(
                f"Federation provider '{provider}' is not fully configured — "
                f"client_id or client_secret is missing. "
                f"Edit federation/{provider}.yaml and set the credentials."
            ),
        )

    return base, client_id, client_secret


async def _resolve(provider: str) -> tuple[dict[str, str], str, str]:
    """:func:`_provider_config`, with a tuvl provider's addresses from its discovery document."""
    urls, client_id, client_secret = _provider_config(provider)
    if _provider_type(provider) == "tuvl":
        from tuvl.core.oidc.connector import ProviderError, discover

        try:
            urls = await discover(provider)
        except ProviderError as exc:
            logger.warning("auth.federation.discovery_failed", provider=provider, error=str(exc))
            raise HTTPException(
                status_code=502, detail="The sign-in provider is unreachable."
            ) from exc
    return urls, client_id, client_secret


#: Cookie that ties a browser sign-in to the browser that started it (holds a hash of the state).
STATE_COOKIE = "tuvl_oauth_state"
_STATE_COOKIE_PATH = "/auth/oauth"
#: Providers that take PKCE unless the federation file says ``pkce: false``.
_PKCE_BY_DEFAULT = frozenset({"google", "microsoft", "tuvl"})


def _state_cookie_path() -> str:
    """The callback's path as the browser sees it, behind a proxy that serves the app under a prefix."""
    prefix = urlparse(settings.tuvl_oauth_base_url).path.rstrip("/")
    return f"{prefix}{_STATE_COOKIE_PATH}"


def _provider_type(provider: str) -> str:
    """What kind of provider *provider* is (``google``, ``github``, ``microsoft``, ``custom``): its
    federation file may give it another name."""
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    entry = FEDERATION_REGISTRY.get(provider)
    return str((entry or {}).get("spec", {}).get("provider", provider))


def _pkce_enabled(provider: str) -> bool:
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    if _provider_type(provider) == "tuvl":
        return True  # the central IAM refuses an authorization request without it
    spec = (FEDERATION_REGISTRY.get(provider) or {}).get("spec", {})
    return bool(spec["pkce"]) if "pkce" in spec else _provider_type(provider) in _PKCE_BY_DEFAULT


def _prompt(provider: str) -> str | None:
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    prompt: str | None = (FEDERATION_REGISTRY.get(provider) or {}).get("spec", {}).get("prompt")
    return prompt


def _state_binding(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _pkce_pair() -> tuple[str, str]:
    """A PKCE verifier and its S256 challenge (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _says_verified(claim: Any) -> bool:
    """Whether an ``email_verified`` claim says yes: ``true``, or the text some providers send for it."""
    return claim is True or (isinstance(claim, str) and claim.strip().lower() == "true")


async def _github_emails(urls: dict[str, str], access_token: str | None) -> list[dict[str, Any]]:
    """The account's addresses, each with GitHub's ``primary`` and ``verified``; empty when it gives none."""
    profile_url = urls.get("userinfo_url") or _BUILTIN_URLS["github"]["userinfo_url"]
    try:
        resp = await get_http_client(timeout=15.0).get(
            f"{profile_url.rstrip('/')}/emails",
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )
        entries: list[dict[str, Any]] = resp.json() if resp.status_code == 200 else []
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("auth.federation.emails_unavailable", error=type(exc).__name__)
        return []
    return entries


async def _login_with_access_token(
    provider: str, urls: dict[str, str], access_token: str, session: AsyncSession
) -> str:
    """Profile → verified identity → IAM user (create/link) → tuvl access token."""
    user = await _federated_user(provider, urls, access_token, session)
    tuvl_token = await iam_service.build_token_for_user(session, user)
    logger.info("auth.federation.login", user_id=str(user.id), provider=provider)
    return tuvl_token


async def _federated_user(
    provider: str,
    urls: dict[str, str],
    access_token: str | None,
    session: AsyncSession,
    *,
    profile: dict[str, Any] | None = None,
) -> IAMUser:
    """Profile (fetched with *access_token*, or verified claims given as *profile*) → verified identity →
    IAM user, created or linked."""
    if profile is None:
        client = get_http_client(timeout=15.0)
        profile_resp = await client.get(
            urls["userinfo_url"],
            headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
        )

        if profile_resp.status_code != 200:
            raise HTTPException(
                status_code=502, detail="Failed to fetch user profile from provider."
            )

        profile = profile_resp.json()

    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY as _FED

    provider_type = _provider_type(provider)

    allowed_users = [
        str(u).lower()
        for u in ((_FED.get(provider) or {}).get("spec", {}).get("allowed_users") or [])
    ]
    if allowed_users and str(profile.get("login") or "").lower() not in allowed_users:
        logger.warning("Federated login blocked: user not in allowed_users", provider=provider)
        raise HTTPException(
            status_code=403, detail="This account is not permitted for this provider."
        )

    # Normalize email + subject across providers
    email: str | None = profile.get("email")
    # Whether the identity provider asserts this email is verified. OIDC carries
    # the standard ``email_verified`` claim; for GitHub the /user/emails list below
    # says it. Defaults to False so an unverified email can never auto-link to an
    # existing account.
    email_verified = _says_verified(profile.get("email_verified"))
    if not email and provider_type == "microsoft":
        # Graph's /me has no ``email``: the mailbox address is ``mail``; a work or school account without
        # one is still signed in as its principal name, when that is an address.
        principal = profile.get("userPrincipalName")
        email = profile.get("mail") or (
            principal if isinstance(principal, str) and "@" in principal else None
        )
    first_name: str | None = (
        profile.get("given_name") or profile.get("first_name") or profile.get("givenName")
    )
    last_name: str | None = (
        profile.get("family_name") or profile.get("last_name") or profile.get("surname")
    )
    if not first_name and not last_name and profile.get("name"):
        parts = profile["name"].split(" ", 1)
        first_name = parts[0]
        if len(parts) > 1:
            last_name = parts[1]
    if provider_type == "github" and not email_verified:
        # The profile holds the public address, if any, without saying whether it is
        # verified; the list of addresses says it, and holds the private ones too.
        verified = [e for e in await _github_emails(urls, access_token) if e.get("verified")]
        if email:
            email_verified = any(
                iam_service.normalize_email(e["email"]) == iam_service.normalize_email(email)
                for e in verified
            )
        elif verified:
            email = next((e for e in verified if e.get("primary")), verified[0])["email"]
            email_verified = True

    if not email:
        raise HTTPException(
            status_code=400,
            detail="Provider did not supply an email address. Ensure the email scope is granted.",
        )

    # Domain restriction: check allowed_domains from FEDERATION_REGISTRY
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY as _FED_REG
    from tuvl.core.auth.federation_loader import names_one_tenant

    _reg_entry = _FED_REG.get(provider)
    if _reg_entry is not None:
        _allowed_domains: list[str] = _reg_entry.get("spec", {}).get("allowed_domains") or []
        if _allowed_domains:
            _email_domain = email.split("@")[-1].lower()
            if _email_domain not in [d.lower() for d in _allowed_domains]:
                logger.warning(
                    "auth.federation.domain_refused", domain=_email_domain, provider=provider
                )
                raise HTTPException(
                    status_code=403,
                    detail=(
                        f"Your email domain '{_email_domain}' is not permitted for this provider. "
                        f"Contact your administrator."
                    ),
                )
            # Microsoft sends no claim: an organization's own tenant answers for its people's addresses
            vouched = email_verified or (
                provider_type == "microsoft"
                and "email_verified" not in profile
                and names_one_tenant(_reg_entry.get("spec", {}))
            )
            if not vouched:
                logger.warning("auth.federation.address_unverified", provider=provider)
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "This sign-in is limited to certain email domains, and the identity provider "
                        "did not confirm that your email address is verified. Contact your administrator."
                    ),
                )

    sub = str(profile.get("sub") or profile.get("id") or email)

    # Upsert: find by federated sub, fall back to email
    result = await session.exec(
        select(IAMUser).where(
            IAMUser.federated_provider == provider,
            IAMUser.federated_sub == sub,
        )
    )
    user = result.first()

    if user is None:
        # An account with this email may already exist (e.g. a password account
        # or a different federated identity). Only auto-link to it when the IdP
        # has VERIFIED the email — otherwise an attacker who registers an
        # unverified IdP identity using a victim's email address could take
        # over the victim's account.
        existing_by_email = await iam_service.get_user_by_login(session, email)
        if existing_by_email is not None:
            if not email_verified:
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "An account with this email already exists, but the identity "
                        "provider did not verify the email address. Sign in with your "
                        "existing credentials and link this provider from account settings."
                    ),
                )
            if not existing_by_email.email_verified:
                # an administrator, an invitation and the seed make verified accounts: this one
                # belongs to an identity whose provider did not verify the address
                logger.warning(
                    "auth.federation.account_unverified",
                    user_id=str(existing_by_email.id),
                    provider=provider,
                )
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "An account with this email already exists, but its email address was never "
                        "verified. Sign in the way you did before, or ask an administrator to check "
                        "the account."
                    ),
                )
            user = existing_by_email

    if user is None:
        # Create new federated user (no password)
        user = IAMUser(
            email=email,
            first_name=first_name,
            last_name=last_name,
            federated_provider=provider,
            federated_sub=sub,
            is_active=True,
            email_verified=email_verified,
        )
        session.add(user)
        await session.commit()
        await session.refresh(user)
        logger.info("auth.federation.user_created", user_id=str(user.id), provider=provider)

        # Auto-assign default_role if the provider YAML specifies one.
        # This prevents new federated users from arriving with zero permissions.
        _default_role_name: str | None = (
            _FED_REG.get(provider, {}).get("spec", {}).get("default_role")
        )
        if provider_type == "tuvl" and _FED_REG.get(provider, {}).get("spec", {}).get(
            "sync_roles", True
        ):
            _default_role_name = None  # the provider assigns the roles
        if _default_role_name:
            default_role_result = await session.exec(
                select(IAMRole).where(IAMRole.name == _default_role_name)
            )
            default_role = default_role_result.first()
            if default_role:
                session.add(IAMUserRole(user_id=user.id, role_id=default_role.id))
                await session.commit()
                logger.info(
                    "auth.federation.role_assigned",
                    role=_default_role_name,
                    user_id=str(user.id),
                )
            else:
                logger.warning(
                    "auth.federation.default_role_missing",
                    role=_default_role_name,
                    user_id=str(user.id),
                )
    else:
        # Stitch federation info onto existing account if missing
        if user.federated_provider is None:
            user.federated_provider = provider
            user.federated_sub = sub
            await session.commit()
        if (
            email_verified
            and not user.email_verified
            and iam_service.normalize_email(email) == iam_service.normalize_email(user.email)
        ):
            user.email_verified = True
            await session.commit()

    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is disabled.")
    await iam_service.note_sign_in(session, user)
    return user


class SignInProvider(BaseModel):
    #: the ``{provider}`` of ``/auth/oauth/{provider}/start``
    name: str
    #: ``google``, ``github``, ``microsoft``, ``custom`` or ``tuvl`` (a central IAM)
    provider: str
    description: str | None = None
    #: a central IAM's address: where the sign-in form posts when this application shows the form itself
    issuer: str | None = None


class SignInOptions(BaseModel):
    #: who may sign in with a password here: ``all``, ``admins`` (the emergency door) or ``off``
    password: str
    providers: list[SignInProvider]


@router.get(
    "/sign-in-options",
    response_model=SignInOptions,
    summary="The ways to sign in here, for the application's sign-in page",
)
async def sign_in_options() -> SignInOptions:
    """Public, and nothing in it is a secret: the federation providers that are on and whether the
    password form is. A sign-in page reads it instead of carrying its own copy of the configuration."""
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY
    from tuvl.core.oidc.connector import local_login_mode

    providers = []
    for name, entry in sorted(FEDERATION_REGISTRY.items()):
        spec = entry.get("spec", {})
        kind = str(spec.get("provider", name))
        providers.append(
            SignInProvider(
                name=name,
                provider=kind,
                description=entry.get("metadata", {}).get("description"),
                issuer=str(spec["issuer"]).rstrip("/")
                if kind == "tuvl" and spec.get("issuer")
                else None,
            )
        )
    return SignInOptions(password=local_login_mode(), providers=providers)


@router.get(
    "/oauth/{provider}/start",
    summary="Redirect to an OAuth2 provider for federated login",
    response_class=RedirectResponse,
)
async def oauth_start(
    provider: str,
    session: IamSession,
    continue_: Annotated[str | None, Query(alias="continue", max_length=4096)] = None,
) -> RedirectResponse:
    """Redirect the browser to the OAuth2 provider's authorization page.

    Supported providers: ``google``, ``github``, ``microsoft``. The state is kept for the callback (with a
    PKCE verifier where the provider takes one) and a cookie ties it to this browser, so a link someone else
    started cannot be finished here.

    ``continue`` is used by this engine's own OpenID sign-in page: after the provider, the browser goes
    back to the interrupted authorization request instead of receiving a token.
    """
    urls, client_id, _ = await _resolve(provider)
    payload: dict[str, Any] = {}
    if _pkce_enabled(provider):
        verifier, challenge = _pkce_pair()
        payload["verifier"] = verifier
    else:
        challenge = None
    if _provider_type(provider) == "tuvl":
        payload["nonce"] = secrets.token_urlsafe(24)
    if continue_ is not None:
        if not settings.tuvl_oidc_issuer or not continue_.startswith("/oidc/authorize?"):
            raise HTTPException(
                status_code=400, detail="continue must be an authorization request."
            )
        payload["continue"] = continue_
    state = await oauth_state_store.new_state(provider, payload, session=session)
    redirect_uri = f"{settings.tuvl_oauth_base_url}/auth/oauth/{provider}/callback"

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": urls["scope"],
        "state": state,
    }
    if challenge:
        params["code_challenge"] = challenge
        params["code_challenge_method"] = "S256"
    if payload.get("nonce"):
        params["nonce"] = payload["nonce"]
    if prompt := _prompt(provider):
        params["prompt"] = prompt
    qs = urlencode(params, quote_via=quote_plus)
    response = RedirectResponse(url=f"{urls['auth_url']}?{qs}", status_code=302)
    if settings.tuvl_oauth_state_cookie:
        response.set_cookie(
            STATE_COOKIE,
            _state_binding(state),
            max_age=600,
            path=_state_cookie_path(),
            httponly=True,
            samesite="lax",
            secure=settings.tuvl_oauth_base_url.startswith("https://"),
        )
    return response


async def _signed_in(
    provider: str,
    code: str,
    state: str,
    payload: dict[str, Any],
    request: Request,
    session: AsyncSession,
) -> tuple[IAMUser, str | None, int | None]:
    """The user a provider's answer signs in, then the provider and the seconds its session may last
    (both ``None`` unless it is a tuvl provider). ``HTTPException`` for every refusal."""
    if settings.tuvl_oauth_state_cookie and not hmac.compare_digest(
        request.cookies.get(STATE_COOKIE, ""), _state_binding(state)
    ):
        logger.warning("auth.federation.state_cookie_mismatch", provider=provider)
        raise HTTPException(status_code=400, detail="This sign-in was not started in this browser.")

    urls, client_id, client_secret = await _resolve(provider)
    redirect_uri = f"{settings.tuvl_oauth_base_url}/auth/oauth/{provider}/callback"

    form = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
    if payload.get("verifier"):
        form["code_verifier"] = payload["verifier"]
    client = get_http_client(timeout=15.0)
    token_resp = await client.post(
        urls["token_url"], data=form, headers={"Accept": "application/json"}
    )

    if token_resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Failed to exchange code with provider.")

    token_data: dict[str, Any] = token_resp.json()
    access_token = token_data.get("access_token")
    if not access_token:
        raise HTTPException(status_code=502, detail="Provider returned no access_token.")

    if _provider_type(provider) == "tuvl":
        from tuvl.core.oidc.connector import token_seconds

        user = await _tuvl_provider_user(provider, urls, token_data, payload, session)
        # the session is the provider's: it lasts as long as its answer, and a refresh asks again
        return user, provider, token_seconds(token_data)
    return await _federated_user(provider, urls, access_token, session), None, None


@router.get(
    "/oauth/{provider}/callback",
    response_model=TokenResponse,
    summary="Handle OAuth2 provider callback and return an access token",
)
async def oauth_callback(
    provider: str,
    code: str,
    state: str,
    request: Request,
    response: Response,
    session: IamSession,
) -> TokenResponse | Response:
    """Exchange authorization code for user profile, upsert the IAM user,
    and return an access token with the same claims as a password-grant token.

    A sign-in that left this engine's own OpenID sign-in page (``continue``) goes back to the authorization
    request it interrupted, or to a page when it is refused.
    """
    payload = await oauth_state_store.consume_state(state, provider, session=session)
    if payload is None:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")
    resume = payload.get("continue")
    try:
        user, idp, max_ttl = await _signed_in(provider, code, state, payload, request, session)
    except HTTPException as exc:
        if not resume:
            raise
        from tuvl.core.oidc.router import federated_sign_in_refused

        refused = await federated_sign_in_refused(
            session, str(resume), str(exc.detail), exc.status_code
        )
        refused.delete_cookie(STATE_COOKIE, path=_state_cookie_path())
        return refused
    if resume:
        from tuvl.core.oidc.router import start_federated_session

        redirect = await start_federated_session(user, session, str(resume))
        redirect.delete_cookie(STATE_COOKIE, path=_state_cookie_path())
        return redirect
    tuvl_token = await iam_service.build_token_for_user(session, user, idp=idp, max_ttl=max_ttl)
    logger.info("auth.federation.login", user_id=str(user.id), provider=provider)

    # If a UI redirect URL is configured, send the browser back with the token in the URL fragment
    # (never sent to a server or written to access logs); otherwise the callback returns JSON.
    if settings.tuvl_oauth_ui_redirect_url:
        redirect_url = f"{settings.tuvl_oauth_ui_redirect_url}#{urlencode({'token': tuvl_token})}"
        redirect = RedirectResponse(url=redirect_url, status_code=302)
        redirect.delete_cookie(STATE_COOKIE, path=_state_cookie_path())
        return redirect

    response.delete_cookie(STATE_COOKIE, path=_state_cookie_path())
    return TokenResponse(access_token=tuvl_token)


async def _tuvl_provider_user(
    provider: str,
    urls: dict[str, str],
    token_data: dict[str, Any],
    payload: dict[str, Any],
    session: AsyncSession,
) -> IAMUser:
    """A sign-in through a tuvl provider: the ID token checked, the user created or linked, the roles
    the provider manages synced, and its refresh token kept for later refreshes here."""
    from tuvl.core.oidc import connector

    try:
        claims = await connector.verify_id_token(
            provider, urls, str(token_data.get("id_token") or ""), nonce=payload.get("nonce")
        )
    except connector.ProviderError as exc:
        logger.warning("auth.federation.id_token_refused", provider=provider, error=str(exc))
        raise HTTPException(status_code=502, detail="The provider's ID token was refused.") from exc
    user = await _federated_user(provider, urls, None, session, profile=claims)
    await _follow_directory(session, user, provider, claims)
    if connector.spec_of(provider).get("sync_roles", True):
        await connector.sync_roles(
            session, user, provider, [str(r) for r in claims.get("roles") or []]
        )
    await connector.remember(
        session, user, provider, token_data.get("refresh_token"), subject=str(claims["sub"])
    )
    return user


async def _follow_directory(
    session: AsyncSession, user: IAMUser, provider: str, claims: dict[str, Any]
) -> None:
    """The provider is the directory: a name or a verified address changed there is taken over for the
    account it signs in (not for one that was only matched by its address)."""
    if user.federated_provider != provider or user.federated_sub != str(claims.get("sub")):
        return
    changed = False
    for field, claim in (("first_name", "given_name"), ("last_name", "family_name")):
        value = claims.get(claim)
        if isinstance(value, str) and value and value != getattr(user, field):
            setattr(user, field, value)
            changed = True
    email = claims.get("email")
    if (
        isinstance(email, str)
        and claims.get("email_verified") is True
        and iam_service.normalize_email(email) != iam_service.normalize_email(user.email)
    ):
        if await iam_service.get_user_by_login(session, email) is None:
            user.email = iam_service.normalize_email(email)
            user.email_verified = True
            changed = True
        else:
            logger.warning("auth.federation.address_taken", user_id=str(user.id), provider=provider)
    if changed:
        await session.commit()


@router.get(
    "/oauth/{provider}/logout",
    summary="Sign out at a tuvl provider too (continues to its end-session endpoint)",
    response_class=RedirectResponse,
)
async def oauth_logout(
    provider: str,
    post_logout_redirect_uri: Annotated[str | None, Query(max_length=2048)] = None,
) -> RedirectResponse:
    """Send the browser to the provider's end-session endpoint, which ends the single sign-on session and
    returns to *post_logout_redirect_uri* when the provider has it registered for this client. Call
    ``POST /auth/logout`` first to end the session here."""
    if _provider_type(provider) != "tuvl":
        raise HTTPException(status_code=404, detail=f"'{provider}' is not a tuvl provider.")
    urls, client_id, _ = await _resolve(provider)
    if not urls.get("end_session_url"):
        raise HTTPException(status_code=501, detail="The provider has no end-session endpoint.")
    params = {"client_id": client_id}
    if post_logout_redirect_uri:
        params["post_logout_redirect_uri"] = post_logout_redirect_uri
    return RedirectResponse(f"{urls['end_session_url']}?{urlencode(params)}", status_code=302)


_DEVICE_URLS: dict[str, str] = {"github": "https://github.com/login/device/code"}
_DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


class DeviceStartResponse(BaseModel):
    handle: str
    user_code: str
    verification_uri: str
    interval: int
    expires_in: int


class DevicePollRequest(BaseModel):
    handle: str = Field(min_length=16, max_length=128)


def _device_url(provider: str) -> str:
    from tuvl.core.auth.federation_loader import FEDERATION_REGISTRY

    entry = FEDERATION_REGISTRY.get(provider)
    kind = (entry or {}).get("spec", {}).get("provider", provider)
    url = _DEVICE_URLS.get(kind)
    if url is None:
        raise HTTPException(
            status_code=404, detail=f"Device login is not supported for '{provider}'."
        )
    return url


@router.post(
    "/oauth/{provider}/device/start",
    response_model=DeviceStartResponse,
    summary="Start a device-flow login for a CLI or other headless client",
)
async def oauth_device_start(provider: str, session: IamSession) -> DeviceStartResponse:
    """Begin GitHub's device authorization. The device code never leaves the server."""
    device_url = _device_url(provider)
    urls, client_id, _ = _provider_config(provider)
    client = get_http_client(timeout=15.0)
    resp = await client.post(
        device_url,
        data={"client_id": client_id, "scope": urls["scope"]},
        headers={"Accept": "application/json"},
    )
    data: dict[str, Any] = resp.json() if resp.status_code == 200 else {}
    if not data.get("device_code") or not data.get("user_code"):
        raise HTTPException(
            status_code=502,
            detail=(
                "The provider refused the device request. Enable Device Flow on the "
                "OAuth app's settings page."
            ),
        )
    interval = int(data.get("interval", 5))
    expires_in = int(data.get("expires_in", 900))
    handle = await oauth_state_store.new_device(
        provider,
        {"device_code": data["device_code"], "interval": interval},
        ttl=expires_in,
        session=session,
    )
    return DeviceStartResponse(
        handle=handle,
        user_code=data["user_code"],
        verification_uri=data.get("verification_uri", "https://github.com/login/device"),
        interval=interval,
        expires_in=expires_in,
    )


@router.post(
    "/oauth/{provider}/device/poll",
    response_model=TokenResponse,
    summary="Poll a device-flow login; 428 while the user has not approved yet",
)
async def oauth_device_poll(
    provider: str, body: DevicePollRequest, session: IamSession
) -> TokenResponse:
    pending = await oauth_state_store.get_device(body.handle, provider, session=session)
    if pending is None:
        raise HTTPException(status_code=400, detail="Unknown or expired device login.")
    urls, client_id, _ = _provider_config(provider)
    client = get_http_client(timeout=15.0)
    resp = await client.post(
        urls["token_url"],
        data={
            "client_id": client_id,
            "device_code": pending["device_code"],
            "grant_type": _DEVICE_GRANT,
        },
        headers={"Accept": "application/json"},
    )
    data: dict[str, Any] = resp.json() if resp.status_code == 200 else {}
    error = data.get("error")
    if error in ("authorization_pending", "slow_down"):
        raise HTTPException(
            status_code=428,
            detail=error,
            headers={
                "Retry-After": str(int(pending["interval"]) + (5 if error == "slow_down" else 0))
            },
        )
    if error or not data.get("access_token"):
        await oauth_state_store.drop_device(body.handle, session=session)
        raise HTTPException(status_code=400, detail=f"Device login failed: {error or 'no token'}.")
    await oauth_state_store.drop_device(body.handle, session=session)
    tuvl_token = await _login_with_access_token(provider, urls, data["access_token"], session)
    return TokenResponse(access_token=tuvl_token)


# These endpoints manage the YAML files in the project's federation/ directory.
# They require the ``iam:admin`` scope and replace the dev-file-bridge paths
# (/dev/files/federation/*) for production deployments where /dev is not mounted.
#
# The path-sanitization regex, threadpool file I/O, and registry-reload logic
# live once in iam_service —
# see iam_service.safe_federation_path / list_federation_providers / etc.


@admin_router.get(
    "/admin/federation",
    response_model=list[str],
    summary="List configured federation providers",
)
async def list_federation_providers(_admin: AdminUser) -> list[str]:
    """Return the names (without .yaml extension) of all configured federation providers."""
    return await iam_service.list_federation_providers()


@admin_router.get(
    "/admin/federation/{name}",
    summary="Get a federation provider config",
)
async def get_federation_provider(name: str, _admin: AdminUser) -> dict:
    try:
        return await iam_service.get_federation_provider(name)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ParseError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@admin_router.put(
    "/admin/federation/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Save (create or update) a federation provider config",
)
async def save_federation_provider(name: str, body: dict, _admin: AdminUser) -> None:
    try:
        await iam_service.save_federation_provider(name, body)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@admin_router.delete(
    "/admin/federation/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a federation provider config",
)
async def delete_federation_provider(name: str, _admin: AdminUser) -> None:
    try:
        await iam_service.delete_federation_provider(name)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
