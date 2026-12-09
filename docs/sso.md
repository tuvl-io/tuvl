# Single sign-on with a central tuvl IAM

One tuvl application can be the directory of an organisation: an **OpenID provider** (OpenID Connect Core,
authorization code flow with PKCE). Other applications, tuvl or not, sign their users in through it. A user
signs in once; every application then lets them in without asking for the password again.

Each tuvl application keeps its own roles, because its workflows are written against them. It **publishes**
those roles to the central IAM, where administrators decide who holds which role in which application. At
every sign-in the central IAM tells the application which of its roles the user holds, and the application
applies them.

```
              central IAM (tuvl app, TUVL_OIDC_ISSUER)
              users · sign-in page · single sign-on · clients/*.yaml
              ada → hr:manager, sales:viewer
                  ▲                              ▲
   publish roles  │  sign in (code + PKCE)       │
          ┌───────┴──────┐               ┌───────┴──────┐
          │ HR (tuvl)    │               │ Sales (tuvl) │
          │ manager,     │               │ viewer, rep  │
          │ employee     │               │              │
          └──────────────┘               └──────────────┘
```

The central IAM is the hub: applications talk only to it, never to each other.

## The central IAM

Set its public address and an RSA key, and declare one `OIDCClient` per application:

```bash
TUVL_OIDC_ISSUER=https://iam.corp.example                # https (http only for localhost): refuses to start otherwise
TUVL_OIDC_RSA_KEY="-----BEGIN PRIVATE KEY-----\n..."   # tuvl generate key --type oidc-rsa --write
TUVL_SIGNING_KEY=...                                   # as for any tuvl app
```

```yaml
# clients/hr.yaml
kind: OIDCClient
version: v1
metadata:
  name: hr                          # the client_id
  description: Human resources      # shown on the sign-in page
spec:
  client_secret: ${HR_CLIENT_SECRET}            # at least 16 characters
  redirect_uris:
    - https://hr.corp.example/auth/oauth/central/callback
  post_logout_redirect_uris:
    - https://hr.corp.example/
  id_token_alg: RS256               # default; EdDSA for clients that take Ed25519
  refresh_tokens: true              # default
```

Redirect addresses are matched exactly and must be `https://` (`http://` only to `localhost`). A tuvl
application needs `refresh_tokens: true` (the default): without a refresh token it cannot ask again, and
refusing is the only safe answer, so its users would be signed out at every refresh. The provider
mounts:

| Endpoint | |
|---|---|
| `GET /.well-known/openid-configuration` | discovery |
| `GET /auth/jwks.json` | the Ed25519 key and the RSA key of RS256 ID tokens |
| `GET /oidc/authorize` | `response_type=code`, PKCE `S256` required, `state`, `nonce`, `prompt=none\|login`, `max_age` |
| `POST /oidc/login` | the sign-in form posts here (`GET /oidc/authorize` shows it) |
| `POST /oidc/token` | `authorization_code` and `refresh_token`; `client_secret_basic` or `client_secret_post` |
| `GET /oidc/userinfo` (or `POST`) | claims for the access token's scopes |
| `GET /oidc/logout` | ends the single sign-on session (`client_id` or `id_token_hint`, `post_logout_redirect_uri`, `state`) |
| `POST /oidc/roles` | an application publishes its roles (client credentials) |

Scopes: `openid` (required), `profile` (`name`, `given_name`, `family_name`), `email` (`email`,
`email_verified`), `roles` (this client's roles only).
ID tokens carry `iss`, `sub` (the user's id), `aud` and `azp` (the client), `auth_time`, `nonce` and `sid`.
Authorization responses carry `iss` (RFC 9207).

**`email_verified`** says whether the directory vouches for the address. It is `true` for a user an
administrator created (`tuvl iam`, `/auth/admin/users`, the bootstrap and seeded administrators). For a user who
signed in through the provider's own federation it is what that provider said: Google and GitHub verify
addresses; Microsoft and most `custom` providers send no such claim, so those users are `false` until an
administrator vouches for them with `PATCH /auth/admin/users/{id}` `{"email_verified": true}`. Applications use
the claim to decide whether a sign-in may be linked to an account they already hold with that address.

**The sign-in page** is served by the engine: email and password, the provider's own federation providers
(a central IAM that signs in with Google shows "Continue with Google"), the tuvl theme in light and dark,
and no script. Wrong passwords wait like `/auth/token` does. The form is protected against cross-site
requests and the page cannot be framed. Its Content-Security-Policy sets no `form-action`: browsers apply
that directive to the redirects after the form's POST, back to the application and on to wherever it sends the
browser, and would stop them.

**Single sign-on.** After a sign-in the provider sets `tuvl_sso` (`HttpOnly`, `SameSite=Lax`, `Secure` on
https). A session lasts `TUVL_OIDC_SESSION_HOURS` (12) and ends after `TUVL_OIDC_SESSION_IDLE_MINUTES` (120;
0: no idle limit) without use. Disabling or deleting the user, or a new password (set by an administrator,
through a set-password link or by `tuvl iam reset-admin`), ends the user's sessions and the tokens issued under
them.

**Tokens.** Codes live 60 seconds and work once, only with their client, redirect address and PKCE
verifier. Access and ID tokens live `TUVL_OIDC_ACCESS_TOKEN_SECONDS` (600). Refresh tokens rotate on every
use and live while the session does (at most `TUVL_OIDC_REFRESH_TOKEN_DAYS`, 14); a used one presented again
revokes everything issued from it, also when the two requests arrive together. Only hashes of codes, tokens and
session cookies are stored.

### Roles the applications publish

Each application sends its role catalogue (name, description, scopes) at startup and with
`tuvl iam publish-roles`. When the central IAM is down at that moment the application tries again (after 5
seconds, then at growing intervals up to 5 minutes) until it is taken. Role names follow the rule every tuvl
application uses (letters, digits and `_ : . - /`); a name sent twice is refused. A role it stops sending is
**retired**: its assignments stay, but it is no longer
sent. Administrators then assign roles:

```bash
tuvl iam clients list
tuvl iam app-roles list --client hr
tuvl iam app-roles assign ada@corp.example hr manager
tuvl iam app-roles revoke ada@corp.example hr manager
tuvl iam app-roles show ada@corp.example

# a role of the central IAM can carry application roles: one assignment for a new hire
tuvl iam roles create finance-team
tuvl iam app-roles grant finance-team hr employee
tuvl iam app-roles grant finance-team sales viewer
tuvl iam roles add-user finance-team ada@corp.example
```

The same is available over `/auth/admin/oidc/*` (`iam` API group, `iam:admin`).

## An application (module)

Declare the central IAM as a federation provider:

```yaml
# federation/central.yaml
kind: FederationProvider
version: v1
metadata:
  name: central                      # /auth/oauth/central/...
spec:
  provider: tuvl
  issuer: https://iam.corp.example   # endpoints and keys come from its discovery document
  client_id: hr
  client_secret: ${CENTRAL_CLIENT_SECRET}
  publish_roles: true                # send this application's roles at startup
  sync_roles: true                   # default: the central IAM decides who holds them
  local_login: "off"                 # default; "admins" or "all" re-open /auth/token
```

The issuer can be a `${VAR}` (checked when the file loads). In Insight, Federation → **+** → *tuvl central IAM*
writes this file: the issuer, the client and its secret, the role options and local sign-in.

Set `TUVL_OAUTH_BASE_URL` to the application's public address (the redirect is
`{TUVL_OAUTH_BASE_URL}/auth/oauth/central/callback`) and `TUVL_OAUTH_UI_REDIRECT_URL` to the page that takes
the token from the URL fragment, as for any federation provider ([Authentication](auth.md#5-federation-providers)).
The UI sends the browser to `/auth/oauth/central/start`.

What happens at sign-in:

1. The ID token is checked against the provider's keys: signature, issuer, audience, expiry and the nonce of
   this sign-in. PKCE is always used.
2. The user is found by their id at the provider, or linked to an existing account with the same address when
   the provider says `email_verified` (otherwise the sign-in is refused with `403`), or created without a
   password. A name changed at the provider, or a verified new address, is taken over at the next sign-in.
3. **Roles.** The roles this application published are the provider's to give: the user gets exactly those
   the ID token names, and loses the others. Roles it never published (a local service role) are left alone.
   A name the application does not know is logged and ignored.
4. The application issues its usual token, so workflows, scopes and `@tuvl/client` work unchanged.

**Refresh asks the provider again.** The provider's refresh token is kept, encrypted with a key derived from
`TUVL_SIGNING_KEY`. `POST /auth/refresh` first refreshes at the provider: the roles follow its answer, and when
the provider says no (the user signed out there, was disabled, or the session ended) the application ends the
user's sessions and answers `401`. When the provider cannot be reached it answers `503`.

**A session lasts as long as the provider's answer.** A token issued after a sign-in through the provider
carries `idp` (the federation provider's name) and expires with the provider's own token: after
`TUVL_OIDC_ACCESS_TOKEN_SECONDS` at the central IAM (600), or `TUVL_TOKEN_TTL_SECONDS` here when that is
shorter. So a sign-out, a disabled user or a removed role reaches every application within that time, and the
UI has to refresh before it. Raise the setting at the central IAM to refresh less often. A new
`TUVL_SIGNING_KEY` makes the kept tokens unreadable: users sign in again.

**Sign out.** `POST /auth/logout` ends the session in the application; then send the browser to
`GET /auth/oauth/central/logout?post_logout_redirect_uri=…` to end the single sign-on session (the address
must be in the client's `post_logout_redirect_uris`). Other applications notice at their next refresh.

**Local sign-in is off.** With a `provider: tuvl` file, `POST /auth/token` answers `403`. `local_login: admins`
lets users holding `iam:admin` in, for a break-glass administrator (anyone else gets the same answer as for a
wrong password); `all` restores password sign-in for everyone. A session that started with a password carries
no `idp`: it is refreshed here, without the provider, so it also works while the provider is down. Write
`"off"` in quotes or `false`: YAML reads a bare `off` as false, which means the same.
`tuvl iam publish-roles` asks for no sign-in; the other `tuvl iam` commands need a local administrator, and
`tuvl iam reset-admin` inside the deployment makes one when there is none.

**A provider file that does not load.** When a `provider: tuvl` file cannot be loaded (a `${VAR}` that is not
set, an invalid value) the application refuses to start, naming the file's problem, rather than run with
password sign-in and without the central IAM. Set `enabled: false` in the file to run without it on purpose. In
development the server starts, with password sign-in off and refreshes answered `503`.

## Other applications

Any OpenID Connect client works with the code flow and PKCE: register it as an `OIDCClient`, point it at the
issuer (discovery fills in the rest) and use RS256. It receives the roles it was given in the `roles` claim;
to get a catalogue to assign from, it can `POST /oidc/roles` with its client credentials:

```json
{"roles": [{"name": "viewer", "description": "Read dashboards"}, {"name": "editor"}]}
```

## Limits in this version

- One directory: the central IAM runs as a `single_tenant` application (a `multi_tenant` one refuses to start
  with `TUVL_OIDC_ISSUER` set).
- No consent screen and no dynamic client registration: every client is first-party, declared in YAML.
- No back-channel logout: applications learn about a sign-out at their next refresh.
- `TUVL_OIDC_RSA_KEY` has no rotation list yet; a new key invalidates outstanding RS256 ID tokens (they are
  short-lived).
