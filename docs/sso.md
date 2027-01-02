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
  require_role: false               # default; true: only users who hold one of its roles get in
  # sign_in_page: https://hr.corp.example/sign-in   # the application shows the sign-in form itself (see below)
```

Redirect addresses are matched exactly and must be `https://` (`http://` only to `localhost`). An address
may hold a `${VAR}`, as in `${HR_URL}/auth/oauth/central/callback`, so one file serves several deployments:
`tuvl lint project` leaves the value to the load, which checks it, and a client whose value is no such address
is refused and logged as `oidc.client.refused`. A tuvl application needs `refresh_tokens: true` (the default):
without a refresh token it cannot ask again, and refusing is the only safe answer, so its users would be signed
out at every refresh.

A client can be switched per environment: `enabled: ${HR_SIGN_IN:false}` at the top of the document (beside
`kind`) is read from the environment when the file loads. `true` and `false` in any case are accepted, anything
else refuses the file, and a variable with no default that is not set does too. While a client is off its other
`${VAR}` values are not read, and with a default of `false` a [bundle](bundles.md) does not ask for them. The
provider mounts:

| Endpoint | |
|---|---|
| `GET /.well-known/openid-configuration` | discovery |
| `GET /auth/jwks.json` | the Ed25519 key and the RSA key of RS256 ID tokens |
| `GET /oidc/authorize` | `response_type=code`, PKCE `S256` required, `state`, `nonce`, `prompt=none\|login`, `max_age`, `provider` (go straight to one of the provider's own federation providers) |
| `POST /oidc/login` | the sign-in form posts here (`GET /oidc/authorize` shows it, or sends the browser to the application's [own page](#the-applications-own-sign-in-page)) |
| `POST /oidc/token` | `authorization_code` and `refresh_token`; `client_secret_basic` or `client_secret_post` |
| `GET /oidc/userinfo` (or `POST`) | claims for the access token's scopes |
| `GET /oidc/logout` | ends the single sign-on session (`client_id` or `id_token_hint`, `post_logout_redirect_uri`, `state`) |
| `POST /oidc/roles` | an application publishes its roles (client credentials) |
| `/oidc/users`, `/oidc/users/{id}…` | an application creates, invites and gives roles to its own users (client credentials; [below](#users-an-application-creates)) |
| `GET /oidc/forgot`, `POST /oidc/forgot` | the page where a person asks for a link to set a new password ([below](#forgot-password)) |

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

**The sign-in page** is served by the engine (an application can show the form on
[its own page](#the-applications-own-sign-in-page) instead): email and password, the provider's own federation providers (a
central IAM that signs in with Google shows "Continue with Google"), the tuvl theme in light and dark, and no
script. Its heading is the application's name, `APP_NAME`. Wrong passwords wait like `/auth/token` does. A
person one of those federation providers signs in and the provider turns away, for example with an address
outside `allowed_domains`, gets a page that says why and links back to the sign-in page. The form is protected
against cross-site requests and the page cannot be framed. Its Content-Security-Policy sets no `form-action`:
browsers apply that directive to the redirects after the form's POST, back to the application and on to wherever
it sends the browser, and would stop them. `TUVL_OIDC_HELP_TEXT` adds one line under the form, for example whom
to ask for access (plain text; its first 300 characters are shown). With `TUVL_OIDC_HELP_URL` the line is a
link; the address must be `https://`, or the provider refuses to start.

**Single sign-on.** After a sign-in the provider sets `tuvl_sso` (`HttpOnly`, `SameSite=Lax`, `Secure` on
https). A session lasts `TUVL_OIDC_SESSION_HOURS` (12) and ends after `TUVL_OIDC_SESSION_IDLE_MINUTES` (120;
0: no idle limit) without use. Disabling or deleting the user, or a new password (set by an administrator,
by the person with `POST /auth/password/change`, through a set-password link or by `tuvl iam reset-admin`), ends
the user's sessions and the tokens issued under them.

**Tokens.** Codes live 60 seconds and work once, only with their client, redirect address and PKCE
verifier. Access and ID tokens live `TUVL_OIDC_ACCESS_TOKEN_SECONDS` (600). Refresh tokens rotate on every
use and live while the session does (at most `TUVL_OIDC_REFRESH_TOKEN_DAYS`, 14); a used one presented again
revokes everything issued from it, also when the two requests arrive together. Only hashes of codes, tokens and
session cookies are stored.

### Applications added while it runs

An administrator can also register an application while the provider runs: no file, no restart. The provider
makes its client secret, shows it once and keeps only a hash. These calls need `iam:admin`, as the other
routes under `/auth/admin/oidc` do. A stored application is the same `OIDCClient` as a file's (same
`client_id` rules, same redirect checks, same endpoints), with three differences:

- **Nobody signs in until it is given access** to a [directory](#directories). With `write` it can also create
  people (its `assignable_roles` and `max_invitations_per_hour` are fields of the application); it has no
  `denied_email_domains`.
- **No `${VAR}` is read** in it. A value that holds `${` is refused.
- **A file wins.** When a file declares the same `client_id`, the file's application is served, the stored one
  is listed with `shadowed: true` and nobody can sign in through it. A file's application is changed in its
  file: `PATCH` and rotating its secret answer 409, and so does `DELETE`, unless a stored copy of the id exists: then
  `DELETE` removes that row only, and the file's application, with its tokens and roles, stays as it was.

```bash
IAM=https://iam.corp.example/auth/admin/oidc/clients
AUTH="Authorization: Bearer $ADMIN_TOKEN"

# register: 201 with "client_secret", shown this once (Cache-Control: no-store)
curl -X POST "$IAM" -H "$AUTH" -H 'Content-Type: application/json' -d '{
  "client_id": "crm",
  "description": "Customer relations",
  "redirect_uris": ["https://crm.corp.example/auth/oauth/central/callback"],
  "post_logout_redirect_uris": ["https://crm.corp.example/"]
}'

# the fields: description, redirect_uris (at least one), post_logout_redirect_uris, sign_in_page,
# id_token_alg, refresh_tokens, require_role and enabled, with the meaning they have in a file

curl "$IAM/crm" -H "$AUTH"                                   # one application, no secret
curl -X PATCH "$IAM/crm" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"require_role": true}'                                # the whole result is checked again
curl -X POST "$IAM/crm/secret" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"keep_old_hours": 24}'                                # a new secret, shown once
curl -X DELETE "$IAM/crm/old-secret" -H "$AUTH"              # end the old secret now (204)
curl -X PATCH "$IAM/crm" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"enabled": false}'                                    # switch off
curl -X DELETE "$IAM/crm" -H "$AUTH"                         # remove (204)
```

A body with a field the call does not know, including `client_secret`, is refused with 422: a secret is never
taken from the caller. A refusal of the values (an `http://` address that is not `localhost`, a fragment, no
`redirect_uris`) is a 422 whose `detail` lists the same sentences a broken file gets in the log; a wrong type
(a number for `require_role`) is the framework's own 422. An id a file or another stored application holds is a
409.

**The secret** is 256 random bits (`secrets.token_urlsafe(32)`) and appears twice in the provider's life: in the
answers to the register call and to a rotation. A listing or a read never holds it, nor does a log line or an
error. What is stored is its SHA-256, compared in constant time.

**Rotation.** `POST …/secret` makes a new secret. The one it replaces keeps working for `keep_old_hours` (0 to
168, default 24; 0 ends it at once), so the application can switch to the new one without a gap. A second
rotation ends the secret that was still waiting. `DELETE …/old-secret` ends it now. The listing says
`has_old_secret` and until when (`old_secret_expires_at`).

**Switching off against deleting.** `enabled: false` makes the application answer as one that does not exist:
`/oidc/authorize` says it is not registered, `/oidc/token` (a code or a refresh token) and the roles and users
endpoints refuse its credentials, `/oidc/userinfo` refuses its tokens and `/oidc/logout` sends nobody back to
it. Nothing is deleted: switched on again, a refresh token that is still alive works, and its roles and
holders are as they were. `DELETE` removes the registration and what was issued to it or published by it: its
codes and tokens, and its published roles with the assignments and grants of them. The users it made stay,
with `created_by_client` as history. Registering the same id again starts empty and with a new secret.

Every change is logged with the administrator's id and the application's (`oidc.client.created`,
`oidc.client.updated`, `oidc.client.secret_rotated`, `oidc.client.old_secret_ended`, `oidc.client.deleted`).
The table is `tuvl_system_oidc_clients`; a database made by an earlier version gets it at the next start.

### Directories

The provider holds one or more **directories** of people. A person is in exactly one, and an address stays
unique across all of them. One directory is built in, `default`: it holds everyone who existed before, it cannot
be removed, and every person lands in it unless something names another (the bootstrap and seeded
administrators, `tuvl iam`, `/auth/admin/users`, a first sign-in through the provider's own federation
providers). Directories split the provider's people. They have nothing to do with `multi_tenant` (the provider
stays `single_tenant`) and do not split an application's data.

Each application has, per directory, no access, `read` or `write`:

| Access | Their people sign in | Through `/oidc/users…` the application |
|---|---|---|
| none (no entry) | no: the same refusal as a missing role, and no code | sees nobody of it, creates nobody in it |
| `read` | yes (a role is still needed when `require_role` is true) | reads those who hold one of its roles or whom it made; gives and takes roles |
| `write` | yes | also creates and invites people into it and removes people it made |

An application gives or takes only the roles named in its `assignable_roles`, whatever its access. Access is
checked at every sign-in (the form, the application's own sign-in page, a return from a federation provider,
`prompt=none`, a single sign-on session that already exists) and at every refresh, as roles are; `userinfo`
asks too.

**A file's application** has its access to `default` from its file: `write` when `directory.create_users` is
true, `read` otherwise, and `assignable_roles` are its `directory.roles`. That entry cannot be changed through
the API (`409`). Entries for other directories can be set for it. **A stored application** has only the entries
set through the API (with none, nobody signs in to it) and `assignable_roles` and `max_invitations_per_hour` of
its own.

```bash
BASE=https://iam.corp.example/auth/admin
AUTH="Authorization: Bearer $ADMIN_TOKEN"

# a directory: id, name, optional description (409 when the id exists)
curl -X POST "$BASE/directories" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"id": "partners", "name": "Partners"}'
curl "$BASE/directories" -H "$AUTH"                  # id, name, description, built_in, people, created_at
curl -X PATCH "$BASE/directories/partners" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"name": "Partner staff"}'                      # the id cannot change
curl -X DELETE "$BASE/directories/partners" -H "$AUTH"   # 204; 409 while people are in it, or when built in

# access of an application: read or write (409 for the entry a file gives)
curl -X PUT "$BASE/oidc/clients/crm/directories/partners" -H "$AUTH" \
  -H 'Content-Type: application/json' -d '{"access": "write"}'
curl -X DELETE "$BASE/oidc/clients/crm/directories/partners" -H "$AUTH"

# people: put one in a directory when making them, list a directory, move a person
curl -X POST "$BASE/users" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"email": "sam@partner.example", "password": "…", "directory": "partners"}'
curl "$BASE/users?directory=partners" -H "$AUTH"
curl -X PATCH "$BASE/users/$USER_ID" -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"directory": "default"}'
```

A stored application can be given its entries and roles when it is added:
`{"client_id": "crm", …, "assignable_roles": ["editor"], "directories": {"partners": "write"}}`. Deleting a
stored application removes its entries; deleting a directory removes the entries to it. `tuvl iam
directories list` and `create`, `tuvl iam users create --directory` and the user listing do the same from the
command line.

**Moving a person** (`PATCH /auth/admin/users/{id}` with `directory`) ends no session. Each application asks
about the person's directory again at its next refresh and at `userinfo`, so an application that has no access
to the new one loses the person within an access token's life (`TUVL_OIDC_ACCESS_TOKEN_SECONDS`, 600), and one
that has access to both keeps them signed in. The ID token and `userinfo` carry `directory` with the scope
`profile`.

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

### Only users who hold a role

Without more, every user of the directory can sign in to every client, and an application that receives a
user without roles decides what to show. With `require_role: true` the central IAM turns away a user who
holds none of the client's roles (directly or through a role of the central IAM; retired roles do not count):

- **At sign-in.** After the password the browser gets a page, "This account has no access to Human
  resources", with the account's address and a link to sign in with another account. No code is issued. A
  request with `prompt=none` gets `error=access_denied` at the client's redirect address.
- **At the token endpoint.** Both grants answer `invalid_grant`, and a refresh also revokes what was issued
  from that refresh token. A user whose last role is taken is out at the application's next refresh, and signs
  in again once a role is back.

The single sign-on session is not ended: the user stays signed in to the other applications.

### The application's own sign-in page

By default people sign in on the central IAM's page. An application that is the only face its users know can
show the form on its own page instead, in its own design and under its own address; the central IAM still
holds the accounts, checks the password and keeps the single sign-on session. Name the page in the client:

```yaml
spec:
  sign_in_page: https://hr.corp.example/sign-in     # https (http only for localhost), no query, no fragment
```

A `${VAR}` is accepted as for redirect addresses. From then on `GET /oidc/authorize` answers a browser that has
to sign in with a redirect (303) to that page instead of the form. The query carries the request to send back
unchanged (`client_id`, `redirect_uri`, `response_type`, `scope`, `state`, `nonce`, `code_challenge`,
`code_challenge_method`) and what the page has to show:

| Parameter | |
|---|---|
| `providers` | the central IAM's own federation providers, comma-separated (`google,microsoft`); absent when it has none |
| `error`, `error_description` | why the last attempt was refused (below); the description is a sentence for the person |
| `retry_after` | with `too_many_attempts`: seconds to wait |
| `prompt` | `login` when the person must sign in again although a session exists; pass it on, as a hidden input of the form and on the provider links |
| `forgot` | `1` when the central IAM can send set-password links: the page may show a "Forgot password?" link ([below](#forgot-password)) |

The page then does two things, both as plain browser navigation (no script request, so no CORS setting):

- **The form.** `<form method="post" action="https://iam.corp.example/oidc/login">` with the eight request
  fields as hidden inputs and the inputs `email` and `password`. The browser is redirected to the application's
  redirect address with the code, or back to the page with `error`.
- **A provider button** for each name in `providers`: a link to
  `https://iam.corp.example/oidc/authorize?<the eight request fields>&provider=google` (and `prompt=login` when
  the page was given one, or the session the browser holds answers in the provider's place). A name the central
  IAM does not offer is ignored.

| `error` | |
|---|---|
| `invalid_credentials` | wrong address or password |
| `too_many_attempts` | wrong passwords wait as on the central IAM's page; `retry_after` says how long |
| `expired` | the form did not come from the registered page (see below); show the form again |
| `no_access` | `require_role`: the account holds none of the application's roles; the person is still signed in at the central IAM, so the page gets `prompt=login` |
| `refused` | a federation provider signed the person in and the central IAM turned the account away (for example an address outside `allowed_domains`) |

What the person typed never travels in an address: the page keeps the form empty after a refusal.

**What keeps this safe, and what the page must do.**

- The central IAM takes the form only when the browser's `Origin` header is the origin of `sign_in_page`; the
  form of the IAM's own page keeps its cross-site token. A page that sends `Referrer-Policy: no-referrer` makes
  browsers send `Origin: null`, and every sign-in then ends in `expired`: use `strict-origin-when-cross-origin`
  (the browsers' default) or `same-origin`.
- The page posts to the address of the central IAM it is **configured** with, never to one taken from its
  query. `GET /auth/sign-in-options` of the application's own backend gives it: the `issuer` of the provider
  whose `provider` is `tuvl`. The request fields in the query are untrusted text: put them into the hidden inputs as values and
  nowhere else. The central IAM checks `client_id` and `redirect_uri` again when the form arrives.
- If the page sends a Content-Security-Policy, its `form-action` must allow the central IAM and the
  application's own address (browsers apply the directive to the redirects after the POST). Refuse framing
  (`frame-ancestors 'none'`).
- The page sees every password typed into it, and that password opens every application of this directory. Give
  `sign_in_page` only to an application the organisation runs itself, and serve the page without third-party
  script.

A client without `sign_in_page` is not affected, and the two can live side by side: staff sign in to a console on
the central IAM's page while customers sign in on the page of the application they use.

### Users an application creates

An application that manages its own people (a customer's administrator adds colleagues) can create them at the
central IAM itself. What it may do is its access to each [directory](#directories) (a file's `create_users`
gives it `write` on `default`; an application [added through the API](#applications-added-while-it-runs) is given
entries) and its `assignable_roles`. Without that it may do nothing. A file says it like this:

```yaml
spec:
  require_role: true
  directory:
    create_users: true                     # default false: `write` on default, else `read`
    roles: [employee, manager]             # the roles of this client it may give and take; default none
    denied_email_domains: [corp.example]   # addresses it may not create, subdomains included
    max_invitations_per_hour: 60           # default 60; 1 to 10000
```

The values are written in the file (no `${VAR}`). The routes take the client's id and secret as HTTP Basic
credentials, and a body as `application/json`:

| Route | Does | Answers |
|---|---|---|
| `POST /oidc/users` | Creates a user without a password, gives the roles and has the invitation sent. Body: `email`, and optionally `first_name`, `last_name`, `roles`, `invite_ttl_hours` (1 to 720, default 72), `directory` (the one to create in; left out: the only directory it has `write` on, `422` when it has several, `403` when none) | `201` and the user. `200` and the user as stored, with nothing sent and nothing changed, when this client made that address before and the person has not signed in yet |
| `GET /oidc/users/{id}` | The user, as this client may see them | `200` |
| `POST /oidc/users/{id}/invite` | A new invitation (optional `invite_ttl_hours`), or the one an earlier call stored and could not queue. The earlier link stops working when the new one is sent | `200` `{id, state, invite_expires_at}` |
| `POST /oidc/users/{id}/password-link` | A new set-password link for a user who has a password already (optional `ttl_hours`, 1 to 720, default 24). Their present password works until they use it | `200` `{id, state, link_expires_at}` |
| `DELETE /oidc/users/{id}` | Removes a user who has not signed in yet (a wrong address) | `204` |
| `PUT /oidc/users/{id}/roles/{role}` | Gives a role | `204` |
| `DELETE /oidc/users/{id}/roles/{role}` | Takes a role | `204` |

```json
{"id": "6f1c…", "email": "mira@customer.example", "first_name": "Mira", "last_name": null,
 "state": "invited", "invite_expires_at": "2026-12-25T10:00:00", "roles": ["employee"]}
```

`state` is `invited` (no password yet and no sign-in through an outside provider), `active`, or `off` (an
administrator disabled the account). `invite_expires_at` (UTC) is there while a user this client created is
`invited`; a time in the past says the invitation has lapsed and a new one is needed.

**What the client reaches, and what it does not.**

- It creates only an address nobody holds, in a directory it has `write` access to. An address that exists
  answers `409 this address is taken`, whichever directory holds it, with nothing about the account: the client
  cannot adopt, change or look at it. An administrator of the central IAM gives that user the role instead.
- It sees a user, and gives and takes roles, when it created the user or the user holds one of its roles, and
  the user's directory is one it has access to. Anyone else answers `404`, the same as a user who does not exist.
- It invites again and removes only users it created, in a directory it has `write` access to, and only
  until they sign in. A user who was given
  roles by an administrator or by another client in the meantime is no longer its to remove.
- For a user it created who has a password it can have a new set-password link sent
  (`POST /oidc/users/{id}/password-link`), in a directory it has `write` access to. The link counts in its
  hour like an invitation. `409` for a user who has not signed in yet (invite them again), who signs in
  through a federation provider, or who is switched off.
- It gives and takes only its `assignable_roles` (a file's `directory.roles`), and only published ones. A role the user holds
  through a role of the central IAM is an administrator's to take.
- It never gets or sets a password, a set-password link or its token, and it cannot list users, switch one
  off, change an existing user's name or address, or touch another client's roles or the roles of the
  central IAM.

**Refusals** answer `{"error": "…", "error_description": "…"}`. Apart from `503`, a refused call changes no
user and no role:

| Status | `error` | When |
|---|---|---|
| `401` | `invalid_client` | wrong or missing credentials |
| `403` | `forbidden` | no `write` access to the directory, a role outside `assignable_roles`, a denied domain |
| `404` | `not_found` | a user this client may not see |
| `409` | `conflict` | the address is taken; a role that is not published; the user has signed in already; no delivery is set up; for a password link: the user has not signed in yet, signs in through another provider or is switched off |
| `415` | `unsupported_media_type` | a body that is not sent as `application/json` |
| `422` | `invalid_request` | an unknown field, an address the provider does not invite, a name over 100 characters, no `directory` named when it may write to several |
| `429` | `too_many_requests` | the hour's invitations and password links are used; `Retry-After` says when to try again |
| `503` | `temporarily_unavailable` | the user and the invitation are stored but the run could not be queued: repeat the same call, and it is queued then |

Addresses are plain ASCII (`name@domain.tld`); an administrator creates the others. The limit counts
invitations and password links over the last hour, first ones and repeated ones together, and a removed user
still counts: a
client secret in the wrong hands creates at most that many accounts and mails an hour. A `409` for a taken
address counts too, and a client that has used its hour gets `429` for every address, so the answer cannot be
used to test addresses without end. Calls and refusals are logged as `oidc.directory.*` with the client and
the user's id.

What a client reaches hangs on its id: the users it created and the roles given in it belong to whichever
application holds that `metadata.name`. Do not hand the id of a retired application to another one.

### Delivering invitations

The central IAM sends the invitation itself, so no application ever holds a set-password link. Name one of
the IAM project's workflows:

```bash
TUVL_OIDC_INVITE_WORKFLOW=send_invitation
```

For each invitation the provider queues one run of it with the input `{"invitation_id": "…"}` (trigger
`invitation`, no principal). The link does not exist yet at that moment. The workflow's code agent asks for
it with `tuvl.iam.take_invitation`, and it is made then, so the run's stored input, the journal and the
provider's tables never hold the token (only its SHA-256, as for every set-password link).

```yaml
# workflows/send_invitation.yaml
kind: Workflow
version: tuvl/v2
metadata:
  name: send_invitation
  description: Mail a set-password link to a person who was invited
spec:
  trigger:
    input: { invitation_id: str }       # no http trigger: only the provider starts it
  agents:
    - id: send
      description: Take the link of the invitation and mail it
      engine: code
      effect: write
      inputs: { invitation_id: str }
      outputs: { sent: bool }
      code:
        run: send_invitation
        with:
          page: "${IAM_SET_PASSWORD_URL}"       # https://iam.corp.example/set-password
          mail_api: "${MAIL_API_URL}"
          mail_key: "${MAIL_API_KEY}"
      routes: { default: END, error: END.failed }
  outputs:
    default: { body: { sent: "{{ sent }}" } }
    failed: { status: 500 }
```

```python
# agents/send_invitation.py
from tuvl import Ctx, agent
from tuvl.iam import take_invitation

from agents._generated.schemas import SendIn, SendOut


@agent("send_invitation")
async def send_invitation(inp: SendIn, ctx: Ctx) -> SendOut:
    """Take the link of the invitation and mail it"""
    link = await take_invitation(inp.invitation_id)
    if link is None:  # replaced by a newer invitation, expired, or the person has signed in
        return SendOut(sent=False)
    url = f"{ctx.params['page']}#token={link.token}"
    app = link.client_name or "our services"
    # a person who has a password (reason reset or forgot) is not told about a new account
    subject = f"Your account for {app}" if link.reason == "invitation" else f"A new password for {app}"
    sent = await ctx.http.post(
        ctx.params["mail_api"],
        headers={"Authorization": f"Bearer {ctx.params['mail_key']}"},
        json={
            "to": link.email,
            "subject": subject,
            "text": f"Choose a password: {url}\nThe link works until {link.expires_at:%d %B %Y, %H:%M} UTC.",
        },
    )
    sent.raise_for_status()
    return SendOut(sent=True)  # never the link or its token
```

`take_invitation` answers `email`, `first_name`, `last_name`, `expires_at` (UTC), `client_id` and
`client_name` (the client that asked; `None` when an administrator did), `reason` (below) and `token`, or
`None` when there is nothing to send: the invitation is unknown, expired or replaced by a newer one, the
person is gone or switched off, or a person a client invited has signed in since. Taking it makes the link
and ends the person's earlier links, except for a link the person asked for themself (`forgot`), which ends
no other; taking it again (a retried run) makes a new one.
The page behind the link calls `POST /auth/password/set` with
`{token, password}` ([Authentication](auth.md#6-the-iam-model)).

Keep the token where it belongs:

- Return and log nothing that holds it. An agent's outputs and its log lines are stored; `repr()` of the
  answer leaves the token out, the token itself does not.
- Put it in the fragment of the link (`#token=…`), which browsers do not send to servers or proxies.
- Give the workflow no public trigger. The provider refuses to deliver through a workflow with a `public`
  http trigger, because anyone could then have links sent. Whoever may start the workflow can have a pending
  invitation sent again, to the invited person only.

When the variable is not set, or the workflow is missing, disabled or cannot run, `POST /oidc/users`,
`POST /oidc/users/{id}/invite` and `POST /oidc/users/{id}/password-link` answer `409` and create nothing,
and the provider says why in its log at start and at each call (`oidc.invitation.no_delivery`);
`POST /auth/password/forgot` answers `409` too, and the sign-in page shows no "Forgot password?".
A delivery that fails is a failed run of that workflow,
found where every run is; the client sends a new invitation with `POST /oidc/users/{id}/invite`.

An administrator can use the same delivery: `POST /auth/admin/users/{id}/invite` with `{"deliver": true}`
answers `expires_at` and a `token` of `null`, and the workflow mails the link (to a user who has a password
too: a reset).

The link says why it is sent, so the mail can say the right thing: `take_invitation` answers `reason`.

| `reason` | |
|---|---|
| `invitation` | a first password for a new person; `client_id` is the client that asked, `None` for an administrator |
| `reset` | a client or an administrator has a new link sent to a person who has a password |
| `forgot` | the person asked for it themself; `client_id` is the application they came from, when they named one |

### Forgot password

A person who has a password and forgot it asks for a link with their address. The central IAM sends it
through the delivery above, so this works once `TUVL_OIDC_INVITE_WORKFLOW` is set; the answer never says
whether the address has an account ([Authentication](auth.md#6-the-iam-model) has the rules and the limits).

- **The central IAM's own page.** Its sign-in page shows "Forgot password?" while links can be sent. The link
  leads to `GET /oidc/forgot` with the authorization request's fields as the query; the page asks for the
  address, says the same sentence after every ask, and offers the way back to the sign-in.
- **An application's own sign-in page** is given `forgot=1` and links to
  `https://iam.corp.example/oidc/forgot?<the eight request fields>`, a plain link to the central IAM it is
  configured with. Without the fields the page still works and offers no way back. While the central IAM
  has no delivery the page answers `409` and shows no form.
- **A page of your own design** calls `POST /auth/password/forgot` with `{"email": "...", "client_id": "..."}`
  from the central IAM's own web UI.

The mail's link opens the same set-password page as an invitation. With the reason `forgot` the agent can
name the application in `client_id` and send the person back to it afterwards. A link the person asked for
ends no link a client or an administrator had sent, and is not counted in a client's hour.

The answer tells the person nothing, so the provider's log says what came of an ask: `oidc.forgot.asked`, or
`oidc.forgot.nothing_sent` with a `reason` (`unknown`, `off`, `no_password`, `no_delivery` or `limit`) and a
hash of the address, never the address.

### What an administrator sees

These routes are in the `iam` API group (`iam:admin`), which production mounts only where you expose it
([Authentication](auth.md#production-iam)).

`GET /auth/admin/oidc/clients` lists each client, declared by a file or [added while it runs](#applications-added-while-it-runs),
with `source` (`file` or `stored`), `enabled`, `people` (how many users hold one of its roles), `require_role`,
`sign_in_page`, its `directory` block, `directories` (its access to each [directory](#directories) and where
the entry comes from), `assignable_roles` and `max_invitations_per_hour`. A stored application also shows `created_at`, `updated_at`,
`has_old_secret` and `old_secret_expires_at`, and `shadowed: true` when a file declares its id. A stored
application that is switched off is listed. `GET /auth/admin/oidc/clients/{client_id}` reads one.
`GET /auth/admin/users?client=hr` lists those users, `?directory=partners` the people of one directory,
`?role=staff` the members of a role of the central IAM itself (the staff) and `?made_by=hr` the people the client
`hr` made (`?made_by=none`: the people no client made; a client whose id is `none` cannot be filtered this way).
With `limit` the answer carries `X-Total-Count`. `?include=app_roles` puts each person's client roles in the rows
(`{"hr": ["manager"]}`), so a page needs no request per person.
([Authentication](auth.md#6-the-iam-model) has the other filters and what a user carries: how they sign in,
when they last did, which client created them, their directory.) `GET /auth/admin/directories` lists the
directories with how many people each holds.

`tuvl generate ui-spec` lists these routes in the "Backend surface" of `ui/specs/README.md` when the project exposes
the `iam` group, so a UI built on the provider's pages calls only what is listed.

A person reads their own client roles, with whatever scopes they hold, at `GET /auth/me` (`app_roles`); an
administrator reads another person's at `GET /auth/admin/oidc/users/{id}/roles`.

`GET /auth/admin/oidc/users/{id}/role-details` says how each of a person's client roles is held and since when:
`direct` (given to them), `carried_by` (the active roles of the central IAM that carry it, a person may have
both), and, for a direct role, `given_by` with `given_by_kind` (`administrator`: the administrator's user id;
`client`: the application's id, when it gave the role or made the person with it; `command_line`: the address of the
administrator who ran `tuvl iam app-roles assign`) and `given_at`. A role given before this was recorded, or by a
`tuvl iam` call without an administrator's sign-in, has no giver and no time; a role that is only carried has none either. Giving a
role again changes neither. A database made by an earlier release gets the two columns at its next start.

`GET /auth/admin/oidc/users/{id}/sessions` lists a user's live single sign-on sessions (`started_at`,
`last_seen_at`, `expires_at` and the `clients` signed in under each; never a cookie or a token).
`DELETE /auth/admin/oidc/users/{id}/sessions` ends them all, with the tokens issued under them and the user's
own tokens at the central IAM: every application asks the user to sign in again at its next refresh. The
account stays active.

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
   the provider says `email_verified` and the account's own address is verified (otherwise the sign-in is
   refused with `403`), or created without a password. A name changed at the provider, or a verified new
   address, is taken over at the next sign-in.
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
password sign-in and without the central IAM. Set `enabled: false` in the file to run without it on purpose, or
`enabled: ${CENTRAL_SIGN_IN:false}` to decide per environment: the switch is read before the rest of the file,
so an environment where it is off needs none of the file's other variables (with the default `false`, a
[bundle](bundles.md) lists them as not required). A value that is not `true` or `false` refuses the file. In
development the server starts, with password sign-in off and refreshes answered `503`.

## Other applications

Any OpenID Connect client works with the code flow and PKCE: register it as an `OIDCClient`, point it at the
issuer (discovery fills in the rest) and use RS256. It receives the roles it was given in the `roles` claim;
to get a catalogue to assign from, it can `POST /oidc/roles` with its client credentials:

```json
{"roles": [{"name": "viewer", "description": "Read dashboards"}, {"name": "editor"}]}
```

## Limits in this version

- Directories split the provider's people, not an application's data: the central IAM runs as a `single_tenant`
  application (a `multi_tenant` one refuses to start with `TUVL_OIDC_ISSUER` set).
- No consent screen and no self-registration by applications (RFC 7591): every client is first-party, declared
  in a file or registered by an administrator.
- No back-channel logout: applications learn about a sign-out at their next refresh.
- `TUVL_OIDC_RSA_KEY` has no rotation list yet; a new key invalidates outstanding RS256 ID tokens (they are
  short-lived).
