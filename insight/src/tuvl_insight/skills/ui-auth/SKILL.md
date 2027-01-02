---
name: ui-auth
description: "Sign users in from a UI with @tuvl/client: TuvlAuth password and OAuth login, set-password links, forgot and change password, where the token lives, refresh before expiry, current user and scopes, 401 and 403."
---
# Sign-in and tokens

```ts
import { TuvlAuth, isTokenExpired, readOAuthToken, readToken } from "@tuvl/client";
const auth = new TuvlAuth({ baseUrl: BASE });
```
| Call | Use |
|---|---|
| `auth.loginWithPassword(email, password)` | `{ access_token }` |
| `auth.getOAuthLoginUrl("google" \| "github" \| "microsoft")` | send the browser there; the provider returns to `TUVL_OAUTH_UI_REDIRECT_URL#token=…` |
| `readOAuthToken({ clear: true })` | on that landing page: the token from the URL fragment, then removed from the address bar and history; `undefined` when the page was not reached by a sign-in |
| `auth.setPassword(linkToken, password)` | the page a set-password link opens (`#/set-password?token=…`); `400` for a used, expired or wrong link, `422` for a password that breaks the rules |
| `auth.getMe(token)` | `{ user_id, groups, scopes }` and, from tuvl 2.2.0, `email`, `first_name`, `last_name`, `federated_provider`, `created_at` (typed from `@tuvl/client` 2.2.0-beta.1); fails for a revoked token or ended session |
| `auth.refresh(token)` | a new `{ access_token }` |
| `auth.logout(token)` | ends the session |
| `auth.bootstrap(...)` | never part of a product UI: a production server does not mount it (the first admin comes from `TUVL_BOOTSTRAP_ADMIN_*`) |

## Flow
1. Sign in → `client.setToken(access_token)`.
2. On the OAuth landing page call `readOAuthToken({ clear: true })` before anything else runs (the token is in the fragment, never the query string).
   Open the provider's start URL in the same browser that lands: the server binds the sign-in to that browser and refuses a callback without it.
3. Load `getMe` once to learn `groups` and `scopes`; use them to hide screens and buttons. The server still answers `403` when they were wrong.
4. Refresh **before** the token expires: `if (isTokenExpired(token)) token = (await auth.refresh(token)).access_token; client.setToken(token)`.
   `isTokenExpired` is true when the token is expired or within 30 s of it. Refresh needs a token that is still valid and revokes the old one,
   so store the new token everywhere at once and never refresh twice in parallel.
5. Sign out → `auth.logout(token)`, then drop the token from memory and storage.

## Central sign-in (a tuvl IAM for several apps)
From tuvl 2.2.0. When the project has a `provider: tuvl` federation file (say `central`), users sign in at the organisation's tuvl IAM:
- The sign-in button opens `${BASE}/auth/oauth/central/start` (`getOAuthLoginUrl` takes any provider name); the landing page reads the token as above.
- Password sign-in (`loginWithPassword`) answers `403` there unless the file says `local_login: admins` or `all`: do not show the password form.
- Roles come from the IAM at every sign-in and refresh; a `401` from `refresh` with "Signed out at the sign-in provider" means sign in again,
  a `503` means the IAM is unreachable (offer a retry).
- Sign out: `auth.logout(token)`, then send the browser to `${BASE}/auth/oauth/central/logout?post_logout_redirect_uri=<your page>` to end the
  single sign-on session too. Details: https://github.com/tuvl-io/tuvl/blob/main/docs/sso.md

## Forgot and change password
From tuvl 2.3.1. `@tuvl/client` 2.2 has no function for these two: call them with `fetch` (the one exception to "no hand-written `fetch`").
- `POST ${BASE}/auth/password/change` with the token and `{ current_password, new_password }` → `204`, and **every session of the person ends, this one too**:
  drop the token and show sign-in. `400`: the present password is wrong (it counts like a wrong sign-in; `429` follows). `409`: the account has no password
  here (it signs in through a provider).
- `POST ${BASE}/auth/password/forgot` with `{ email }`, no token → `202` whoever the address belongs to: show one sentence and never say whether it has an
  account. The mail's link opens the set-password page above and works for one hour. `409`: this backend sends no links (only an OpenID provider with
  `TUVL_OIDC_INVITE_WORKFLOW` does): show no "Forgot password?" there. `429`: wait `Retry-After`.
- With central sign-in people ask at the IAM, whose sign-in page shows "Forgot password?" itself. An app that serves the IAM's sign-in page (`sign_in_page`)
  shows the link only when its query has `forgot=1`, and links to `<IAM>/oidc/forgot?<the request fields it was given>`.

## Status handling
- `401`: no token, or it expired or was revoked (logout, refresh, a deactivated user) → show sign-in. An expired token cannot be refreshed; do not retry in a loop.
- `403`: signed in but not allowed (missing scope or group) → a no-access state, do not retry, do not sign out.
- `429` on sign-in: too many wrong passwords for that login or address. Show a wait message using `Retry-After` (seconds); do not retry automatically.
- `422` when setting or changing a password: it breaks the rule (8 characters to 72 bytes), or equals the present one. Say so next to the field.
  On sign-in: control characters in the login; show it like a wrong login. Emails are case-insensitive.
- `503`: the session store cannot be reached and nothing was changed. Keep the token and offer a retry; it is not a sign-out.

## Where the token lives
- In memory (a module variable or state) or in an `HttpOnly` cookie set by your own backend. Not in `localStorage`, the repository, the bundle, logs or analytics.
- `readToken(token)` decodes the claims (`sub`, `groups`, `scopes`, `exp`) for display only. It does **not** verify the signature; never make an access decision from it.
- Server-rendered or shared code serving several users: build a client per request, or pass `{ token }` per call. One shared client holds one user's token.
- A workflow with `trigger.http.public: true` (its spec file's Auth row says so) needs no token; a client without one is fine there. Every other route needs a verified token.
- The token travels in the `Authorization` header, so a browser on another origin needs the backend to allow that origin first (`tuvl-ui`, `spec.api.cors_origins`). Without it, sign-in itself fails in the browser.
