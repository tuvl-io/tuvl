# Changelog

All notable changes to **tuvl** are recorded here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
this project follows [Semantic Versioning](https://semver.org) as of `1.0.0`.
Releases are cut by hand: `make bump VERSION=x.y.z`, update this file, tag `vX.Y.Z`.
Changes that have not shipped yet are listed under an `[Unreleased]` heading at the top; when there are none, the newest
release below is the current one.

---

## [2.3.1] — 2027-01-02

**A person who forgot their password gets a new one without asking anybody, a signed-in user changes their own, and
the first seventeen fixes from a review of the whole engine are in.** `tuvl` and `tuvl-insight` release together as
`2.3.1`.

```bash
uv tool install "tuvl[standard]==2.3.1"           # the CLI and Insight
pip install "tuvl[standard]==2.3.1"               # or into an environment
pip install "tuvl==2.3.1"                         # the production engine only
```

**`@tuvl/client` 2.2.0** stays the current browser client. It works with a 2.3.1 server unchanged, and there is no
client release with this one.

**Read before upgrading from 2.3.0** (nothing in your workflows has to change; a federation file may):

- **A sign-in through a provider with `allowed_domains` needs an address the provider verified.** A `custom` provider
  must send `email_verified`. For Microsoft, which sends no such claim, set `tenant_id` to your organization's tenant:
  with `common` (the default), `organizations` or `consumers` every Microsoft sign-in is refused (403) while
  `allowed_domains` is set, and `auth.federation.domains_need_tenant` is logged when the file loads.
- **A verified sign-in joins an existing account only when the account's own address is verified.** Accounts made by
  an administrator, an invitation or the seed are. An account that a sign-in with an unverified address made is not:
  a sign-in with the same address through another provider gets a 403 until an administrator vouches for the account
  (`PATCH /auth/admin/users/{id}` with `{"email_verified": true}`) or deletes it.
- **A caller gives a `file` input as an upload, never as a reference.** A reference sent as a value is refused in
  an MCP call and nested in a list too, as it already was in a REST body. Workflows, schedules and code agents pass
  references on as before.
- **The shared HTTP clients keep no cookies.** `ctx.http` and the `http` tool no longer send a cookie that an earlier
  response set: pass a `Cookie` header where a call needs one.
- **A coding agent gets no variable that only the project's `.env` sets**, its own account variables included, as
  `docs/coding-agents.md` says. Set the agent's key in your shell, or sign in to the agent.
- **Exit codes.** `tuvl serve app --bundle` exits 3 when the startup fails. `tuvl follow run` and `tuvl run workflow`
  exit 1 for every end state other than `completed` (`failed`, `aborted`, `compensated`).
- **`tuvl init` in a folder that holds a project changes no file that is there.** It no longer brings `AGENTS.md`, the
  skills or the developer settings up to date: `tuvl update skills`, `tuvl use agent` and `tuvl set dev-telemetry` do.
- **`tuvl deploy` shows a new administrator's password when the deployment starts**, not in the closing panel.
- **A password an administrator sets**, or `tuvl iam reset-admin`, ends the person's open set-password links and the
  invitations not sent yet.
- **Two answers changed their status.** A call that must record a session end or a revocation answers `503` when
  Redis, as the session store, cannot be reached (it was `500`). `POST /auth/token` answers `422` to a login with
  control characters or text that is not valid UTF-8 (it was `401` or `500`).
- **The message of `executor_crashed`** starts with the exception's type, and for a database error holds its first
  line only.
- **An OpenID provider's table of invitations gets a `reason` column** at the first start on 2.3.1. There is nothing to
  run, and every invitation already there is an `invitation`.
- **A delivery agent that words its mail as an invitation** now also gets the links of people who have a password:
  the one an administrator has delivered to such a user (it carries the reason `reset`), a client's password link and
  a person's own ask (`forgot`). Read `reason` from `take_invitation` and say the right thing; an agent that does not
  read it sends the invitation text for all of them.
- **A provider with a delivery shows "Forgot password?"** on its sign-in page, and gives an application's own sign-in
  page `forgot=1`. A provider without `TUVL_OIDC_INVITE_WORKFLOW` shows nothing new.
- **Setting a password with a link** now ends the user's other set-password links and the invitations not delivered
  yet, and lifts the wait that wrong passwords earned the login.

### Security

- **A provider sign-in counts an address only when it is verified** (TUVL-BUG-0003). `email_verified` counts when it is
  `true` or the text `"true"`. `allowed_domains` needs a verified address at every sign-in, before an account is
  matched or made; for Microsoft a `tenant_id` that names one tenant stands in for the claim. A public GitHub address
  is looked up in the account's list of verified addresses. A verified sign-in joins an existing account only when
  the account's own address is verified too.
- **A password an administrator sets ends the person's open links** (TUVL-BUG-0005). `PATCH /auth/admin/users/{id}`
  with a `password` and `tuvl iam reset-admin` end the set-password links the person still has and the invitations not
  sent yet, in the same transaction. The other two ways to set a password already did.
- **The shared HTTP clients keep no cookies between requests** (TUVL-BUG-0018). What one response sets is readable on
  that response and is sent with no later request.
- **A caller's `file` input is an upload at every trigger** (TUVL-BUG-0034): a reference sent as a value is refused
  over MCP and nested in a list too. A `json` input is the caller's data and is not checked for references: declare
  a file as `file`.
- **`tuvl upgrade self` and the coding agents tuvl starts take their settings from your own environment**, not from
  a project's `.env` (TUVL-BUG-0045). The upgrade names the package index when the environment sets another than PyPI.
- **A crashed run records a database error without its statement and values** (TUVL-BUG-0023).

### Added

- **Forgot password** (TUVL-FR-0003). A person who has a password asks for a link to set a new one: the public
  `POST /auth/password/forgot` takes `{email}` (on an OpenID provider also `client_id`, the application they came
  from) and answers `202` whoever the address belongs to, before anything is looked up. The link is sent by the
  delivery of invitations (`TUVL_OIDC_INVITE_WORKFLOW`) to an active user who has a password, lasts one hour, and the
  present password works until it is used. One person is sent three links an hour and ten a day at most; one network
  address may ask ten times in 15 minutes (`429` with `Retry-After`); an application without a delivery answers `409`.
  A link asked for this way ends no other link the person has.
- **The provider's forgot-password page.** The central IAM's sign-in page shows "Forgot password?" while links can be
  sent. It leads to `GET /oidc/forgot`, which asks for the address, says the same sentence after every ask and leads
  back to the sign-in. An application's own sign-in page is given `forgot=1` and links to the same page.
- **A signed-in user changes their own password**: `POST /auth/password/change` with `{current_password,
  new_password}`. Every session of the user ends, the calling one too, and an unused set-password link stops working.
  A wrong present password counts like a wrong sign-in.
- **A client has a new set-password link sent to a user it made who has a password**:
  `POST /oidc/users/{id}/password-link` (optional `ttl_hours`, default 24). It counts in the client's hour like an
  invitation. `POST /oidc/users/{id}/invite` still answers `409` for a user who has signed in.
- **The delivery agent learns why a link is sent.** `take_invitation` answers `reason`: `invitation` (a first password
  for a new person), `reset` (a client or an administrator has a new link sent to a person who has a password) or
  `forgot` (the person asked themself), so the mail can say the right thing. An agent that does not read it sends
  what it sent before.

### Changed

- **Setting a password with a link** ends every other set-password link of the user and the invitations a delivery
  could still send, and lifts the wait that wrong passwords earned the login: a person who was locked out and used
  "Forgot password" signs in at once.
- The table of invitations has a `reason` column. A database that exists gets it at the next start; every invitation
  already there is an `invitation`.
- **`tuvl upgrade project --to 2.3.1` checks three of the points above**: a federation provider with
  `allowed_domains` that does not get a verified address (`federation-verified`), scripts and CI that run
  `tuvl run workflow` or `tuvl follow run` (`run-exit-codes`), and a delivery agent that does not read `reason`
  (`delivery-reason`). The `tuvl-upgrade` skill lists the others.
- **The skills and the guide that `tuvl generate ui-spec` writes know this release** (`tuvl update skills` brings a
  project's copy up to date): `ui-auth` has forgot and change password, which `@tuvl/client` 2.2 has no function
  for, `agent-code` the delivery agent, `tuvl-ship` the delivery variable and `allowed_domains`, and the guide
  lists the password routes.

### Fixed

- **`tuvl upgrade project --to 2.3.0` finds a `tuvl deploy` call that a script makes through a variable** (TUVL-BUG-0001).
  The point `deploy-prod` looked for the words `tuvl deploy` only, so a script with `$TUVL deploy --set-hostname "$NAME"` was
  told that nothing applies, and the person met the refusal at the next deploy. A call through a variable is now reported
  when the variable's name holds `tuvl`, or when the call has an option that only `tuvl deploy` has (`--set-hostname`,
  `--check-dns`, `--ui-only`, `--sign-key`, `--token-stdin`, `--no-admin`). The `tuvl-upgrade` skill's search does the same and
  also looks in `deploy/`.
- **A spec whose hash has digits only keeps a valid task list** (TUVL-BUG-0002). `tuvl approve spec`, `tuvl reopen spec`
  and `tuvl renumber idea` wrote such a hash without quotes, so YAML read a number: `tuvl lint spec` refused the task
  list and `tuvl generate ui-spec` ended in a traceback. The hash is now written as `tuvl generate tasks` writes it, lint
  names that command as the repair for a file that already has the number, and `generate ui-spec` says what is wrong.
- **`tuvl init` in a folder that already holds a project keeps every file that is there** (TUVL-BUG-0046). It wrote
  `.env`, `.env.example` and the configuration files without looking, so the values in them were gone. It now creates a
  file only when nothing is at that path, lists what it kept and prints the names a kept `.env` lacks. As before,
  `.gitignore` gets the lines it lacks and `CLAUDE.md` or `GEMINI.md` the line that reads `AGENTS.md`. A new folder
  gets the same files as before.
- **Insight's Embeddings and Collections pages keep the file's entries** (TUVL-BUG-0059). A save could write the page's
  list over entries the file had. The list now comes from the file as it was last read, a save waits until the file
  has been read, a read or save that fails shows its reason, and an embedding without a provider can be saved.
- **Half-typed text no longer blanks Insight** (TUVL-BUG-0060). A workflow text that is not complete is reported beside
  the editor, and an engine name that is not known is drawn as unknown. An error while drawing stays in its page, or
  in the canvas or the side panel, with a way on, and the drafts of the Workflows page are kept. The fields of an
  approval form keep the text as typed; it is read on submit, and a field that does not parse says so.
- **An open run in Insight shows each approval with its own arguments** (TUVL-BUG-0063). The next approval of the same
  run could show the form of the one before.
- **A hook with the action `log` or `notify` no longer ends the run** (TUVL-BUG-0017). A `log` hook writes the log
  line `workflow.hook`, with the event in `hook_event`; a `notify` hook has nothing to send with in a run and logs
  `hook.notify_unavailable`.
- **A streamed model answer keeps line separators that stand inside its text** (TUVL-BUG-0031). An answer that held
  U+2028, U+2029 or U+0085 lost the piece it stood in.
- **A bundle that cannot start and a run that was rolled back exit non-zero** (TUVL-BUG-0039). `tuvl serve app --bundle`
  exits 3 when the startup fails, as it does for a project directory; `tuvl follow run` and `tuvl run workflow` exit 1
  for `aborted` and `compensated` too.
- **An unreachable Redis answers `503` and a malformed login `422`** (TUVL-BUG-0012). With Redis as the session store, a
  check, a revocation or a session end that cannot reach it is answered like one that cannot reach Postgres, and the
  change is not made. `POST /auth/token` and `POST /auth/password/forgot` answer `422` to control characters and to
  text that is not valid UTF-8, whoever has an account.
- **`tuvl deploy` shows a new administrator's password as soon as the cloud accepts the deployment** (TUVL-BUG-0049),
  also with `--no-follow` and when following fails afterwards: nobody else has it. A status request that gets no usable
  answer is repeated up to four times, and the command printed for a deploy that waits for approval names the cloud
  (`--url`) and is quoted for a shell.
- **The CI file that `tuvl init --ci` writes passes on a checkout without a `.env`** (TUVL-BUG-0066). Both the GitHub
  and the GitLab file set a placeholder for `POSTGRES_PASSWORD`; the gate opens no connection. An existing project
  adds the block by hand (`docs/authoring.md`).
- **The repository's fresh-install check fails when a module does not import** (TUVL-BUG-0064). The step passed
  whatever its import sweep found.

---

## [2.3.0] — 2026-12-31

**The 2.3 release: a host can run a signed bundle with its own resources, CI sends a release to a host's version
store, the central sign-in becomes a directory in which applications manage their own people, and `tuvl deploy` gets
a development deploy.** `tuvl` and `tuvl-insight` release together as `2.3.0`. Everything since `2.2.0` is recorded in
the seven beta sections below, from [2.3.0-beta.1](#230-beta1--2026-12-11) to
[2.3.0-beta.7](#230-beta7--2026-12-26); this section is the summary to read before upgrading, and what changed since
`2.3.0b7`: plain `tuvl deploy` sends the working folder to a development sandbox and `tuvl deploy --prod` is the
production deploy, a production server no longer serves the one-time setup route, a bundle's web UI is not shown in a
frame of another site, an OpenID provider tells who holds which client role, and a federation provider can ask for
the account chooser.

```bash
uv tool install "tuvl[standard]==2.3.0"           # the CLI and Insight
pip install "tuvl[standard]==2.3.0"               # or into an environment
pip install "tuvl==2.3.0"                         # the production engine only
```

**`@tuvl/client` 2.2.0** stays the current browser client. It works with a 2.3 server unchanged, and there is no
client release with this one.

**What 2.3 is**

- **Bundles a host can run.** A bundle names every resource the app needs and carries its migrations, the files its
  code agents read and its web UI. A host supplies the datasources, stores and models at start, re-seals a verified
  bundle for its own workers, runs `tuvl iam` and `tuvl db migrate` on it without a project folder, sends webhooks
  through an outbound proxy and asks the app when it may sleep. ([beta.1](#230-beta1--2026-12-11))
- **Releases from CI.** `tuvl publish` sends a signed bundle to a host's version store without deploying it, a
  release's version can come from its git tag, and a bundle records the commit and tag it was built from.
  ([beta.3](#230-beta3--2026-12-21), [beta.7](#230-beta7--2026-12-26))
- **A central sign-in that applications build on.** A client of the OpenID provider creates, invites and manages its
  own users, and `require_role` turns away a person who holds none of its roles. An application can show the sign-in
  form on its own page, an administrator registers applications while the provider runs, and people are split into
  directories that each application is given access to. ([beta.4](#230-beta4--2026-12-24),
  [beta.5](#230-beta5--2026-12-24), [beta.6](#230-beta6--2026-12-26))
- **A development deploy.** On a platform that offers one, `tuvl deploy` sends the working folder to the project's
  development sandbox. `tuvl deploy --prod` is the production deploy, and `--region` names the region for both.
  (this release)
- **Schedules and operations.** Scheduled workflows follow a time zone and can catch up after a late start,
  `TUVL_TELEMETRY_EXPORTER=none` keeps trace ids in the logs without exporting, `TUVL_REDIS_KEY_PREFIX` sets the start
  of every key in Redis, and `tuvl check storage` tests the two behaviours that differ between S3-compatible services.
  ([beta.1](#230-beta1--2026-12-11))

**Read before upgrading**

Run the check with the new tuvl: `uvx --from "tuvl[standard]==2.3.0" tuvl upgrade project --to 2.3.0 --check` reports,
with the file and line, the points below that can be read from the project's files. It does not check `tzdata` or the
signing key, and the lint warning, the last point, is shown by `tuvl lint project` itself.

- **From 2.2.0:** the list of [2.3.0-beta.1](#230-beta1--2026-12-11) applies (run `tuvl generate lock` once; a file
  over 5 MiB under `agents/` stops `tuvl ship --format bundle`; `tzdata` is a new dependency; a bundle deploy needs your
  signing key), and a `FederationProvider` file whose `enabled` is neither `true` nor `false` no longer loads
  ([beta.4](#230-beta4--2026-12-24)). Nothing to run for the database: at its first start the engine adds the tables
  and columns of the central sign-in. Then the four points below.
- **From 2.2.0 and from every 2.3.0 beta:**
  - **Plain `tuvl deploy` is a development deploy.** Anything that runs `tuvl deploy` and means production (a CI job,
    a script, a runbook) must now say `tuvl deploy --prod` (see *Changed*).
  - **A production server does not serve `POST /auth/bootstrap`.** Make the first administrator with
    `TUVL_BOOTSTRAP_ADMIN_EMAIL` and `TUVL_BOOTSTRAP_ADMIN_PASSWORD` at the first start, or with
    `tuvl iam reset-admin <email>`. A server that already has an administrator needs nothing (see *Security*).
  - **A web UI served from a bundle is not shown in a frame of another site** until `TUVL_UI_FRAME_ANCESTORS` names
    its parents (see *Changed*).
  - **On an OpenID provider, `tuvl lint project --strict` can turn red.** A workflow that any signed-in person may
    start is now a warning: give it a `required_scope` or a `required_group`, or mark it `public` (see *Added*).
- **The pins and the database:** `tuvl upgrade project --to 2.3.0` moves the pins (a pin written with `==` stays `==`,
  and a beta's own `tuvl-insight` line moves too), runs `tuvl update skills` and regenerates `tuvl.lock`. Nothing to
  run for the database from a beta either: an OpenID provider's role table gets `given_by` and `given_at` at the next
  start.

### Security

- **A production server never serves `POST /auth/bootstrap`.** The one-time setup route makes the first administrator
  and asks for no token. It was part of the `iam` API group, so a production server that exposed `iam` served it, and
  until the first administrator existed anyone who reached the server could become administrator. The route now has a
  router of its own that only a development server mounts (a bundle never runs in development mode); the rest of the
  `iam` group is unchanged, and so is the development server, which Insight and the browser client use to make the
  first administrator. A production server that exposes `iam`, has no user and has neither bootstrap variable set now
  logs one warning at start saying that nobody can sign in and naming the two ways below. **Before upgrading:** an
  operator who made the first administrator with `POST /auth/bootstrap` on a production server makes it with
  `TUVL_BOOTSTRAP_ADMIN_EMAIL` and `TUVL_BOOTSTRAP_ADMIN_PASSWORD` (or `TUVL_BOOTSTRAP_ADMIN_PASSWORD_FILE`) at the first
  start, or with `tuvl iam reset-admin <email>` where the database is reachable. A server that already has an
  administrator needs nothing. (ISS-0397)

### Added

- **A development deploy.** `tuvl deploy` packs the working folder as it is, as a reproducible `tar.gz` (the same folder
  gives the same bytes), checks the platform's limits (size, file count, name length) before the upload and prints the
  largest folders when one is exceeded, uploads it, follows the job and prints the address, the state, the files the
  platform kept aside because they had changed there, and two notes: the address opens only through a link from the
  platform's administrator or the team's tool, and only the packages the engine image has are available in the sandbox.
  Never packed, whatever the options: files git ignores (read from git, or from the `.gitignore` files when git cannot
  answer), caches and environments, version-control folders, `.tuvl`, `dist`, `build`, environment files and key
  files, and symbolic links (not followed, listed as skipped). A secret-named file that nothing ignores stops the
  command and is named. Names that come back from the platform are printed escaped. `--region` names the region of a
  new sandbox, `--plan` and `--no-follow` apply. A run by an agent, or with no terminal outside CI, waits for a person
  as the production deploy does (exit 3, `tuvl approve deploy DIGEST`), with the kind `development` inside what is
  approved: an approval of a development deploy never starts a production deploy, and the other way round.
  (TUVL-FR-0001)
- **`tuvl deploy --region NAME`, for both kinds of deploy.** The region of a platform that has several. The project can
  keep it in `config.yaml` as `spec.deploy.region` (the flag wins over the setting, and `tuvl lint project` checks the
  setting); with neither, no region is sent and the platform uses its default, so older platforms keep working. A name is
  lower case letters, digits and hyphens, starts with a letter and has at most 40 characters; another name is refused
  before anything is sent. A platform that does not know or does not offer the region refuses the deploy with its reason
  and, when it sends one, the list of regions it offers. The region is part of what an agent's waiting deploy asks a
  person to approve. (TUVL-FR-0001)
- **Insight can open behind a front that has signed the person in** (TUVL-FR-0001). The new setting
  `TUVL_DEV_TRUSTED_SUBJECT_HEADER` names a request header; in development mode, with `--auto-login` on, a request that
  carries it with a non-empty value gets the Insight index with the key, as a request from the machine itself does.
  The setting is empty by default, is ignored outside development mode, and an invalid name (1 to 64 letters, digits
  and dashes) turns it off with a warning at start. The server logs a warning at start when it is on, because it trusts
  every request that carries the header: use it only behind a front that removes the header from incoming requests.
  The header's value is never shown or logged. The refusal of development mode in a production environment is
  unchanged.
- **A federation provider can ask for the account chooser.** Google signs in the account the browser already uses
  without asking, so after a sign-out the same account came back and a person with two accounts could not change.
  `prompt: select_account` in the `spec` of a `FederationProvider` file sends `prompt=select_account` in the
  authorization request; `login` and `consent` are accepted too, and any other value refuses the file and is an error
  in `tuvl lint project`. Without the field the request is what it was. See
  [Federation providers](docs/auth.md#5-federation-providers). (TUVL-FR-0002)
- **The people list of an OpenID provider filters by the kind of person.** `GET /auth/admin/users` takes `role=<role
  of the provider>` (the staff: members of that role, disabled or not) and `made_by=<client id>` (the people that client
  made; `none`: the people no client made), next to `q`, `state`, `client` and `directory`, and `X-Total-Count` counts the
  filtered list. A `role` that is not a valid role name is a `422`; the route stays behind `iam:admin`. (ISS-0398)
- **The people list of an OpenID provider can carry each person's client roles.** `GET /auth/admin/users?include=app_roles`
  adds `app_roles` (`{client_id: [role]}`, directly held or through a role) to every row, from one set of queries for the
  page and not one request per person. Without `include` the field is `null`; any other `include` value is a `422`.
  (ISS-0398)
- **A signed-in person reads their own client roles.** On an OpenID provider `GET /auth/me` gives `app_roles`
  (`{client_id: [role]}`), read on every call; it needs a valid token and no scope, and answers the caller's own roles
  only. (ISS-0398)
- **An OpenID provider records who gave a client role and when.** `GET /auth/admin/oidc/users/{id}/role-details` lists
  each client role a person holds with `direct`, `carried_by` (the roles of the provider that carry it), `given_by`,
  `given_by_kind` (`administrator`, `client` or `command_line`) and `given_at`; it needs `iam:admin`. The role table gets
  the columns `given_by` and `given_at` at the next start (existing rows keep `null`). The answer of
  `GET /auth/admin/oidc/users/{id}/roles` is unchanged. (ISS-0398)
- **`tuvl generate ui-spec` lists the administration routes when `iam` is exposed.** The "Backend surface" of
  `ui/specs/README.md` then holds a table of the routes of the `iam` group (users, roles, federation and, on an OpenID
  provider, directories, applications and client roles) with what each takes and answers, the scope they need
  (`iam:admin`) and what a user answer never holds; a test keeps the table equal to the routes there are. (ISS-0398)
- **`tuvl lint project` warns about a workflow that anyone signed in may start, on an OpenID provider.** On a provider
  people of every application sign in, and a workflow that names no `required_scope` and no `required_group` (and is
  not `public`) can be started by any of them through `POST /api/workflows/{name}/runs`. A project is a provider when
  it holds `OIDCClient` documents or `TUVL_OIDC_ISSUER` is set in the environment or the project's `.env`. The rule
  for the runs route is unchanged. (ISS-0393)
- **`tuvl upgrade project` knows what changed in 2.3.** Checked against 2.3.0, a project on 2.2 or older is told, with
  the file and line where there is one, about each `tuvl deploy` in a CI file or a script that does not say `--prod`,
  calls to `/auth/bootstrap`, a web UI that names no `TUVL_UI_FRAME_ANCESTORS`, a `FederationProvider` whose `enabled`
  is refused or now read differently, and files over 5 MiB under `agents/`. A project on a 2.3.0 beta is told about
  the first three, which came with this release. The `tuvl-upgrade` skill covers 2.2 to 2.3.

### Changed

- **`tuvl deploy` no longer deploys to production by default: it sends the working folder to the project's development
  sandbox, and `tuvl deploy --prod` does what plain `tuvl deploy` did before.** Anything that runs `tuvl deploy` and
  means production (a CI job, a script, a runbook) must now say `--prod`; `--archive FILE` and `--bundle FILE` imply it,
  and `--login` and `--logout` need nothing. Without `--prod` the command first asks the platform what it accepts; a
  platform that does not list `development` (an older one, or one that has none switched on) stops the command with exit
  code 2 before anything is packed or sent, and the message says to use `--prod`. Options that only the production
  deploy reads (`--sign-key`, `--hostname`, `--set-hostname`, `--check-dns`, `--project`, `--ui`, `--no-ui`,
  `--ui-only`, `--admin-email`, `--no-admin`, `--allow-dirty`, `--allow-incomplete`, `--strict`) are refused in a
  development deploy with a message that says so. (TUVL-FR-0001)
- **The web UI a bundle serves can no longer be shown in a frame of another site.** Every UI file now goes out with
  `X-Frame-Options: DENY` and `Content-Security-Policy: frame-ancestors 'none'`, 304 answers included. An application
  that is meant to be embedded names the parents that may frame it in the new `TUVL_UI_FRAME_ANCESTORS`
  (comma-separated origins, `scheme://host[:port]`): the files then carry a `frame-ancestors` directive listing exactly
  those origins and no `X-Frame-Options`. A value that is not a list of plain origins (a path, a wildcard, a quote, a
  semicolon, a space, a line break) stops the start. **Read before upgrading:** an application that another site shows
  in a frame today stops being shown until its parents are named. (ISS-0393)
- **`tuvl lint project --strict` no longer fails a project that has no model.** "No ModelDefinition YAML files found
  anywhere in the project" was a warning, so an untouched `tuvl init` project and any application that needs no table
  failed the documented gate. It is now a note: it is shown (`NOTE`) and listed under `notes` in `--json`, and
  `--strict` does not count it. (ISS-0393)

### Fixed

- **Signing out, removing a person or removing an application no longer fails with a server error while the same
  sign-in is refreshed.** A refresh of a token held the token's row and then needed the session's row, the sign-out
  held the session's row and then needed the token's, and the database ended the wait with a deadlock: one of the two
  got an error 500, and a sign-out that failed left the session signed in. The refresh now takes the person's and the
  session's rows first, so a sign-out waits for a refresh under way and revokes the tokens it issued, and a refresh
  that meets a sign-out under way is refused. Ending a session and ending every session of a person now delete the
  codes before they revoke the tokens, as removing an application does, so that these cannot wait for each other
  either. (ISS-0384)
- **Eight of the engine's variables are in the catalogue.** `TUVL_LOGIN_IP_FAILURES`, `TUVL_OAUTH_STATE_COOKIE`,
  `TUVL_SESSION_CACHE_SECONDS`, `TUVL_RUN_RETENTION_DAYS`, `TUVL_WORKER_STALL_SECONDS`, `TUVL_MAX_BODY_BYTES`,
  `TUVL_EXPOSE_ERRORS` and `TUVL_HTTP_TOOL_MAX_BYTES` were read by the engine and named in the docs, but a project that
  declared one got V047 and Insight's Environment page showed it without a description. A test now holds the catalogue
  to the settings: a setting that is not catalogued must be on a named list of what is left out on purpose. (ISS-0393)

---

## [2.3.0-beta.7] — 2026-12-26

**The seventh beta of 2.3.0: a release's version can come from its git tag, and a bundle records the commit and tag it
was built from.** `tuvl` and `tuvl-insight` release together as `2.3.0b7`. Install it by pinning both packages (a plain
`pip install tuvl` keeps 2.2.0). Everything in [2.3.0-beta.6](#230-beta6--2026-12-26),
[2.3.0-beta.5](#230-beta5--2026-12-24), [2.3.0-beta.4](#230-beta4--2026-12-24),
[2.3.0-beta.3](#230-beta3--2026-12-21), [2.3.0-beta.2](#230-beta2--2026-12-21) and
[2.3.0-beta.1](#230-beta1--2026-12-11) still applies, and the notes on upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b7"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b7"             # or into an environment
pip install "tuvl==2.3.0b7"                       # the production engine only
```

**Upgrading from 2.3.0b6** needs no step, and no table changes. One thing to know: a bundle built in a clean git
checkout now carries a `source` (its commit, and its tag when one is given) in its signed manifest. Older engines
read such a bundle as they read any other.

### Added

- **A release's version can come from its git tag, and a bundle records where it was built from** (ISS-0360).
  `tuvl ship --format bundle` and `tuvl publish` take `--version-from-tag` (the bundle's version is the tag without its
  leading `v`: `--tag`, or `GITHUB_REF_NAME` on a GitHub Actions tag build) or `--project-version TEXT` (a version of
  your own, a digit first, then letters, digits and `. + _ -`, at most 40 characters; anything else is refused with
  `bad_version`). The two exclude each other. The version goes into the manifest, the envelope, the file name and the
  audit entry; `pyproject.toml` and the lock files in the payload stay as they are, so tagging `v1.5.0` is the whole
  release and no version commit comes first. Without either option everything works as before, and a tag that is given
  must still be `v<version>`. The manifest has a new `source` with the full `commit` (only when the working tree is
  clean at `HEAD`) and the `tag`; a tag that exists in the repository but points at another commit stops the ship
  (`tag-not-commit`). A bundle built outside git and without a tag has no `source` and stays byte for byte what it was.
  `tuvl verify bundle` shows it, a reader refuses a `source` of the wrong shape (`bad_manifest`), and older engines read
  such a bundle as they read any other. With `--bundle FILE`, `tuvl publish` cannot change the version: `--project-version`
  is refused and `--version-from-tag` only checks the tag. For a bundle, `--tag` of `tuvl ship` now names the release
  tag and is checked (it was ignored for bundles); `tuvl ship` reads the build's own tag from the environment only with
  `--version-from-tag`, so a plain ship on a tag build is what it was.

### Fixed

- **The terminal UI's status check no longer leaves its process behind.** `tuvl dev` asks the CLI for the task
  statuses in the background. When that call ran into its 120-second limit, or the UI closed while it ran, the process
  kept running and the closed event loop later reported "Event loop is closed". The process is now stopped and
  collected as soon as the call ends. (ISS-0384)

- **A refresh token presented by several requests at once no longer ends in a server error.** The provider's refresh
  grant lets one request rotate the token and answers the others with `invalid_grant`, revoking the whole family. When
  two of the losing requests revoked the family at the same moment they could wait for each other's rows, and the
  database ended the wait with a deadlock, so one request got an error 500 instead of `invalid_grant`. A request with a
  family's token now waits until the one before it has finished, so they run one after the other. A rotation that
  meets a family a concurrent request has just revoked is now refused as well. (ISS-0384)

---

## [2.3.0-beta.6] — 2026-12-26

**The sixth beta of 2.3.0: the central IAM's applications are added while it runs, and its people are split into
directories.** `tuvl` and `tuvl-insight` release together as `2.3.0b6`. Install it by pinning both packages (a plain
`pip install tuvl` keeps 2.2.0). Everything in [2.3.0-beta.5](#230-beta5--2026-12-24),
[2.3.0-beta.4](#230-beta4--2026-12-24), [2.3.0-beta.3](#230-beta3--2026-12-21),
[2.3.0-beta.2](#230-beta2--2026-12-21) and [2.3.0-beta.1](#230-beta1--2026-12-11) still applies, and the notes on
upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b6"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b6"             # or into an environment
pip install "tuvl==2.3.0b6"                       # the production engine only
```

**Upgrading from 2.3.0b5** needs no step. At its first start the engine adds three tables
(`tuvl_system_oidc_clients`, `tuvl_system_iam_directories`, `tuvl_system_oidc_client_directories`) and the column
`tuvl_system_iam_users.directory` to an existing database. Everyone already there is in the built-in directory
`default`, and an application declared in a file keeps the access it had, so sign-in is unchanged. Two things a client
may notice: the refusal for a person an application does not let in now reads "the user has no access to this
application" (it read "the user holds no role of this application"), and the ID token and `userinfo` carry
`directory` with the scope `profile`.

### Added

- **Directories of people, and each application's access to them** (ISS-0384). The provider holds one or more
  directories; a person is in exactly one and an address stays unique across them. `default` is built in, holds
  everyone who existed before and cannot be removed. An application has no access, `read` or `write` to each
  directory: people of a directory it cannot reach get no code and no refresh (a refusal like a missing role), `read`
  lets it read and give roles to its people, `write` also creates and invites into the directory and removes people it
  made. A file's application keeps what its file says (`write` on `default` with `directory.create_users`, else
  `read`); a stored application has the entries an administrator sets. New: `GET/POST/PATCH/DELETE
  /auth/admin/directories`, `PUT/DELETE /auth/admin/oidc/clients/{client_id}/directories/{directory}`, `directory`
  on `/auth/admin/users` (create, move, `?directory=`), on `POST /oidc/users`, and in the ID token and `userinfo`
  with the scope `profile`; `assignable_roles` and `max_invitations_per_hour` on a stored application; `tuvl iam
  directories` and `tuvl iam users create --directory`. The tables `tuvl_system_iam_directories` and
  `tuvl_system_oidc_client_directories` and the column `tuvl_system_iam_users.directory` are added to an existing
  database at start. See [Single sign-on](docs/sso.md#directories).

- **An administrator registers applications while the central IAM runs** (ISS-0384). `POST /auth/admin/oidc/clients`
  adds an application, `PATCH …/{client_id}` changes it or switches it off, `POST …/{client_id}/secret` rotates its
  secret (the old one keeps working for `keep_old_hours`, 0 to 168) and `DELETE` removes it with its codes, tokens and
  published roles: no file and no restart. The provider makes the client secret, shows it once and keeps only its
  SHA-256. A file that declares the same id wins (the stored copy it shadows can be removed with `DELETE`), and a stored application gets only the access an administrator gives it. `GET /auth/admin/oidc/clients` lists both kinds with `source`, `enabled` and `shadowed`; `tuvl iam
  clients list` marks the stored ones. The table `tuvl_system_oidc_clients` is created at start in an existing
  database. See [Single sign-on](docs/sso.md#applications-added-while-it-runs).

---

## [2.3.0-beta.5] — 2026-12-24

**The fifth beta of 2.3.0: an application can show the central IAM's sign-in form on its own page.** `tuvl` and
`tuvl-insight` release together as `2.3.0b5`. Install it by pinning both packages (a plain `pip install tuvl` keeps
2.2.0). Everything in [2.3.0-beta.4](#230-beta4--2026-12-24), [2.3.0-beta.3](#230-beta3--2026-12-21),
[2.3.0-beta.2](#230-beta2--2026-12-21) and [2.3.0-beta.1](#230-beta1--2026-12-11) still applies, and the notes on
upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b5"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b5"             # or into an environment
pip install "tuvl==2.3.0b5"                       # the production engine only
```

**Upgrading from 2.3.0b4** needs no step. A project that sets none of the new options behaves as before, and the
database is unchanged.

### Added

- **An application can show the sign-in form on its own page** (ISS-0388). `spec.sign_in_page` in an `OIDCClient`
  names a page of the application: the central IAM sends a browser that has to sign in there, with the request to
  post back, the federation providers it offers and, after a refusal, why. The page posts email and password to
  `POST /oidc/login`, which takes the form only from that page's origin; the central IAM still holds the accounts,
  checks the password, applies the wait after wrong passwords and keeps the single sign-on session. Every refusal
  (wrong password, too many attempts, no role with `require_role`, an account a federation provider signed in and
  the IAM turned away) comes back to the page as `error`, never with what the person typed. A client without the
  setting keeps the IAM's page. See [Single sign-on](docs/sso.md#the-applications-own-sign-in-page).
- **`provider` on `GET /oidc/authorize`** names one of the central IAM's own federation providers and takes the
  browser straight to it, without the sign-in form; a live single sign-on session still answers first, and a name
  the IAM does not offer is ignored.
- `GET /auth/admin/oidc/clients` shows each client's `sign_in_page`.
- **`GET /auth/sign-in-options`** (public) tells an application's sign-in page what it may offer: whether the
  password form is on (`all`, `admins`, `off`) and the federation providers that are on, with the address of a
  central IAM. A page reads it instead of carrying its own copy of the configuration. No client id and no secret
  is in it.

---

## [2.3.0-beta.4] — 2026-12-24

**The fourth beta of 2.3.0: a client of the OpenID provider can create, invite and manage its own users.** `tuvl` and
`tuvl-insight` release together as `2.3.0b4`. Install it by pinning both packages (a plain `pip install tuvl` keeps
2.2.0). Everything in [2.3.0-beta.3](#230-beta3--2026-12-21), [2.3.0-beta.2](#230-beta2--2026-12-21) and
[2.3.0-beta.1](#230-beta1--2026-12-11) still applies, and the notes on upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b4"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b4"             # or into an environment
pip install "tuvl==2.3.0b4"                       # the production engine only
```

**Read before upgrading from 2.3.0b3:** a `FederationProvider` file whose `enabled` is neither `true` nor `false` no
longer loads (see *Changed*). Nothing to run for the database: at start the engine adds `last_sign_in_at` and
`created_by_client` to `tuvl_system_iam_users` and creates `tuvl_system_oidc_invitations`.

### Added

- **A client of the OpenID provider can create and invite its own users.** A `directory` block in an `OIDCClient`
  document (`create_users`, `roles`, `denied_email_domains`, `max_invitations_per_hour`) opens six routes under
  `/oidc/users` to that client, with its client credentials: create a user without a password, read one, invite again,
  remove one who has not signed in yet, give and take the client's own roles. A client reaches the users it created
  and the users who hold one of its roles, and no others. An address that exists is never adopted (`409`), no route
  lists users, and a client without the block may do nothing. See
  [users an application creates](docs/sso.md#users-an-application-creates). (ISS-0384)
- **The provider delivers invitations itself.** `TUVL_OIDC_INVITE_WORKFLOW` names a workflow of the provider's project.
  Each invitation queues one run of it with the invitation's id, and the workflow's code agent takes the set-password
  link with the new `tuvl.iam.take_invitation`. The link is made at that moment, so no client, no answer, no stored
  run input and no log line of the engine holds its token. `POST /auth/admin/users/{id}/invite` takes
  `{"deliver": true}` to send an administrator's link the same way. See
  [delivering invitations](docs/sso.md#delivering-invitations). (ISS-0384)
- **`require_role` on an `OIDCClient`.** The provider turns away a signed-in user who holds none of the client's
  roles: a page at sign-in (`access_denied` for `prompt=none`) and `invalid_grant` at the token endpoint, so a user
  whose last role is taken is out at the application's next refresh. (ISS-0384)
- **`enabled` of a `FederationProvider` or an `OIDCClient` can come from the environment**, as in
  `enabled: ${CENTRAL_SIGN_IN:false}`. It is read before the rest of the file, so a deployment where the document is
  off needs none of its other variables, and with the default `false` a bundle lists those as not required.
  Insight's federation form shows such a switch and keeps it on save. (ISS-0384)
- **More for an administrator of the provider.** A user's answer carries `sign_in`, `created_at`, `last_sign_in_at`,
  `created_by_client` and `password_link_expires_at`. `GET /auth/admin/users` takes `q`, `state` and `client`, and
  answers `X-Total-Count` with `limit`. `GET /auth/admin/oidc/clients` adds `people`, `require_role` and `directory`.
  `GET` and `DELETE /auth/admin/oidc/users/{id}/sessions` list and end a user's single sign-on sessions while the
  account stays active. `TUVL_OIDC_HELP_TEXT` and `TUVL_OIDC_HELP_URL` put a help line under the sign-in form.
  (ISS-0384)

### Fixed

- **A sign-in the provider refuses after one of its own federation providers is a page.** A person who chose
  "Continue with ..." on the provider's sign-in page and was turned away on the way back (an address outside
  `allowed_domains`, an account that is switched off, a federation provider that did not answer) got the JSON error
  in the browser. The answer is now a page with the same status and sentence and a link back to the sign-in page.
  Outside a sign-in at the provider the callback answers JSON as before. (ISS-0392)
- **`tuvl lint project` takes a `${VAR}` in an address of an `OIDCClient`.** `redirect_uris` and
  `post_logout_redirect_uris` could hold a reference when the file loads, but lint refused the file as written, so
  one file could not serve several deployments and pass the gate. Lint now leaves the value to the load, which checks
  it as before. A fragment or a space outside the reference is still refused as written. (ISS-0392)
- **`APP_NAME` is listed as one of the engine's variables.** The engine reads it (the API's title, the answer at `/`,
  the heading of the provider's sign-in pages) but did not list it, so a project that declared it in its `EnvConfig`
  got V047 and failed `tuvl lint project --strict`. (ISS-0392)

### Changed

- **A `FederationProvider` file is refused when its `enabled` is not `true` or `false`.** Before, such a file loaded
  with the provider on for every value except the boolean `false`, so `enabled: "false"` in quotes left it on. The
  text `true` or `false` (any case) is now read as written. Anything else (a number, an empty value, other text)
  refuses the file with `auth.federation.provider_refused`, and a refused `provider: tuvl` file stops the start, as
  any other problem in it does. `tuvl lint project` names such a file. An `OIDCClient` file already refused these
  values; it now takes the text forms too. (ISS-0384)

### Security

- **`tuvl-insight` needs `pypdf>=7.2.0`.** An advisory against 6.21.4, the floor before, lets a crafted PDF take a
  large amount of memory while it is read, which `tuvl import idea` does with a PDF idea; 7.2.0 fixes it. `uv.lock`
  resolves `pypdf` 7.4.2. (ISS-0394)

## [2.3.0-beta.3] — 2026-12-21

**The third beta of 2.3.0: `tuvl publish`, to send a release to a host's version store from CI without deploying it.**
`tuvl` and `tuvl-insight` release together as `2.3.0b3`. Install it by pinning both packages (a plain `pip install tuvl`
keeps 2.2.0). Everything in [2.3.0-beta.2](#230-beta2--2026-12-21) and [2.3.0-beta.1](#230-beta1--2026-12-11) still
applies, and the notes on upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b3"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b3"             # or into an environment
pip install "tuvl==2.3.0b3"                       # the production engine only
```

**Read before upgrading from 2.3.0b2:** nothing to do. `tuvl deploy` and `tuvl ship` are unchanged.

### Added

- **`tuvl publish`: send a release to a host's version store from CI, without deploying it.** It builds the bundle as
  `tuvl ship --format bundle` does (or sends `--bundle FILE`), signed with your key and encrypted to the host's bundle
  key (`--encrypt-to`, `--recipient-key-id`), and sends it with a publish key of the project (`TUVL_PUBLISH_TOKEN` or
  `--token-stdin`, never an argument). A publish key only adds versions, so no approval is asked and it runs in CI. On a
  tag build the tag must be `v<version>` of `pyproject.toml`; the commit, repository and CI run go along. It prints the
  version, digest and migrations, or exits 1 with the host's code and reason (`--json` for both). `tuvl deploy` is
  unchanged. See [publishing a version](docs/bundles.md#publishing-a-version), with a sample GitHub Actions workflow.
  (ISS-0283)

## [2.3.0-beta.2] — 2026-12-21

**The second beta of 2.3.0: a sign-in fix for apps behind a path prefix.** `tuvl` and `tuvl-insight` release together
as `2.3.0b2`. Install it by pinning both packages (a plain `pip install tuvl` keeps 2.2.0). Everything in
[2.3.0-beta.1](#230-beta1--2026-12-11) still applies, and its notes on upgrading from 2.2.0 hold unchanged.

```bash
uv tool install "tuvl[standard]==2.3.0b2"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b2"             # or into an environment
pip install "tuvl==2.3.0b2"                       # the production engine only
```

**Read before upgrading from 2.3.0b1:** nothing to do.

### Fixed

- **Federated sign-in works when the app is served under a path prefix.** The browser-binding cookie of an OAuth
  sign-in was always scoped to `/auth/oauth`, so behind a proxy that serves the app at, for example,
  `https://example.com/insights`, the browser did not send it back and the callback refused the sign-in (`400`,
  "This sign-in was not started in this browser."). The cookie now takes the path of `TUVL_OAUTH_BASE_URL`
  (`/insights/auth/oauth` there); an app at the root keeps `/auth/oauth`. (ISS-0177)

### Changed

- [Migrations](docs/migrations.md) state two rules a host relies on: a migration must keep the previous release
  working (it still serves on the new schema until the switch-over, and a host may roll back to it), so add first and
  remove or rename in a later release; and a rollback does not undo a migration (undo with a new forward file).
  (ISS-0141)

## [2.3.0-beta.1] — 2026-12-11

**A beta of 2.3.0: what a host needs to run a signed bundle with its own resources.** `tuvl` and `tuvl-insight`
release together as `2.3.0b1`. Install it by pinning both packages (a plain `pip install tuvl` keeps 2.2.0). A bundle
now lists every resource the app needs (datasources, stores, models, outbound hosts, schedules) and carries the app's
migrations, the files its code agents read and its web UI. A host can supply those resources at start, re-seal a
verified bundle for its own workers, run IAM tasks and migrations on it without a project folder, route webhooks
through an outbound proxy and ask the app when it may sleep. `tuvl deploy` sends a bundle to a cloud that takes one.
A project that uses none of this sees no change: every new setting defaults to today's behaviour.

```bash
uv tool install "tuvl[standard]==2.3.0b1"         # the CLI and Insight
pip install "tuvl[standard]==2.3.0b1"             # or into an environment
pip install "tuvl==2.3.0b1"                       # the production engine only
```

**Read before upgrading from 2.2.0:**

- Run `tuvl generate lock` once after the upgrade: the lock records the tuvl version, and V024 stops `tuvl ship` until
  it matches.
- `tuvl ship --format bundle` now also packs the non-Python files under `agents/` (see Fixed). A file there over 5 MiB
  stops the ship with `resource_too_large`: keep large files out of `agents/`.
- `tzdata` is a new dependency of `tuvl`, so schedule time zones resolve the same way on every system.
- `tuvl deploy` to a cloud that accepts bundles sends a bundle and needs your signing key (`--sign-key` or
  `TUVL_BUNDLE_SIGN_KEY`). A cloud that does not accept bundles gets the archive as before.

### Added

- **A bundle names every resource the app needs.** `bundle-manifest.json` lists its datasources, stores, models,
  vector use, federation providers, MCP servers and webhooks under `runtime_summary.data_points`, each value as
  written (a literal, or the `${VAR}` that holds it; for a secret only the variable names, never a value), so a host
  can provide them without reading the YAML. `manifest_version` stays `1`. See
  [Bundles](docs/bundles.md#bundle-manifestjson).
- **A host can supply a bundle's datasources, stores and models at start.** `PreparedBundle.start(env=…,
  resources=…)` takes, per data point, spec keys that replace the YAML's: a `local` store becomes `s3`, a datasource
  reaches another server, a model another endpoint. Secrets go in only as `${NAME}` references to variables in `env`
  and are masked like them; an unknown name or a written-out secret is refused before anything starts. `env` needs
  only the variables still in effect after the overrides, so a replaced connection needs no placeholders. See
  [Bundles](docs/bundles.md#resources-from-the-host).
- **A bundle lists every host the app may call.** `declared_egress_hosts` now includes the default of a
  `${VAR:https://host}` URL, fields ending in `_url`, `_uri`, `_base` or `_endpoint`, and the new
  `spec.egress` list in `config.yaml` for hosts only a code agent knows. The new `runtime_summary.egress_vars`
  names each variable that supplies a URL with its default host. See [Bundles](docs/bundles.md#declare-your-outbound-hosts).
- **A host can re-seal a verified bundle for its own workers**: `tuvl.bundle.packer.reseal()` and `tuvl reseal bundle`
  put the payload of a bundle that was verified and decrypted, byte for byte, under a new envelope signed with another
  key and encrypted to another recipient or not at all; `content_sha256`, the files, the manifest, the project and
  `tuvl_version` stay the original's. See [Plugin bundles](docs/bundles.md#re-sealing-for-another-signer-or-recipient).
- **`TUVL_TELEMETRY_EXPORTER=none` keeps tracing on without exporting.** Spans stay real, so log lines keep `trace_id` and
  `span_id` and an incoming `traceparent` is honoured, but no OTLP exporter is built and nothing is sent (no connection
  errors when there is no collector). `OTEL_TRACES_EXPORTER=none` selects it when `TUVL_TELEMETRY_EXPORTER` is not set;
  `.tuvl/telemetry.yaml` takes `exporter: none`. The default (`otlp`) is unchanged, and `TUVL_TELEMETRY_ENABLED=false`
  still turns tracing off, ids included. See [Observability](docs/observability.md#7-configuration-reference).
- **Schema migrations for your app's tables.** `migrations/*.sql` travel in a bundle (manifest key `migrations`), and
  `tuvl db migrate` applies the pending ones, each once, before a release starts. See [Migrations](docs/migrations.md).
- **`tuvl iam` works on a bundle**: `tuvl iam --bundle app.tuvlpkg --verify-key … --env-file prod.env reset-admin <email>`
  creates the administrator of an app that has no project folder, and a host can call
  `tuvl.bundle.iam.reset_admin(prepared, env=…, email=…, password=…)` (or `tuvl.bundle.tasks.run`) without a CLI.
  See [Bundles](docs/bundles.md#embedding-maintenance-tasks).
- **A bundle carries the web UI `spec.ui.dir` names (`tuvl ship --ui DIR`/`--no-ui`), and a bundle app serves it on the API's origin** (`TUVL_SERVE_UI`); see [Bundles](docs/bundles.md#a-web-ui-in-the-bundle).
- **`tuvl deploy` sends a bundle to a cloud that takes one**: signed with your key (`--sign-key` or `TUVL_BUNDLE_SIGN_KEY`), encrypted to the cloud's, with the web UI inside; an approval covers its exact bytes and `--bundle FILE` deploys a kept one. Other clouds get the archive as before; see [Bundles](docs/bundles.md#deploying-to-a-tuvl-cloud).
- **`tuvl check storage` tests the two behaviours that differ between S3-compatible services.** A create-only probe writes a key twice with `if_exists: fail` and expects a conflict (a service that ignores `If-None-Match` would overwrite), and a paging probe lists two keys with `limit: 1` and expects a cursor and the second key on the next page (a service that answers in the V1 form would cut lists short). A failed probe says what the service did and which feature is unsafe on it; both clean up their keys. `docs/storage.md` has a section for Oracle Cloud Infrastructure Object Storage (`provider: s3`).
- **Scheduled workflows follow a time zone and can catch up after a late start.** `trigger.schedule.timezone` (an IANA
  name; else `TUVL_SCHEDULE_TIMEZONE`, UTC unless set) is the zone the cron is read in, with daylight saving as Debian
  cron has it; fire times, run triggers and logs stay in UTC, and without a zone nothing changes.
  `TUVL_SCHEDULE_CATCH_UP_SECONDS` (0, off) makes a starting process run each schedule's latest slot, once, when it
  passed at most that long ago. The bundle manifest lists the schedules (`runtime_summary.schedules`), and
  `tuvl.schedules.upcoming()` gives a host the engine's own fire times. See [Runtime](docs/runtime.md#scheduler).
- **A host that sleeps idle processes can ask the app when it may.** `await running.activity()` (or
  `tuvl.runtime.activity.current()`) returns `busy` and `next_wake`, the next cron fire, approval deadline or webhook
  retry in UTC. See [Plugin bundles](docs/bundles.md#sleeping-an-idle-app).
- **`tuvl.bundle.tasks.run` and `tuvl.bundle.iam.reset_admin` take `resources=`**, passed to `PreparedBundle.start`, so a
  host that replaces the primary datasource runs IAM and other maintenance tasks on that database, not the bundle's
  own. See [Bundles](docs/bundles.md#resources-from-the-host).

### Fixed

- `tuvl verify bundle` and `tuvl.bundle.verifier` refuse a bundle whose manifest `ui` entry does not match the files
  under `ui/` (error code `bad_manifest`), as they refuse any other manifest that disagrees with its payload.
- `tuvl ship` refuses a `Storage` file with a written-out `access_key`, `secret_key`, `session_token`, `account_key`,
  `sas_token`, `credentials` or `access_token` (a `${VAR}` reference is fine); the build used to pass and the app
  failed when it loaded the store.
- `tuvl dev` reloads after the first store saved from Insight, every time: it creates the project's `storage/` folder
  at start, so the file watcher already watches the folder the first save writes into (on Linux a file created
  together with its new folder could go unseen).
- **`tuvl ship` bundles the non-Python files under `agents/`** (fonts, templates), which code agents read through
  `__file__`; they are hashed in `file_hashes`, text files are scanned for credentials, and one file may be at most
  5 MiB. See [Bundles](docs/bundles.md#what-enters-the-payload).
- **`TUVL_REDIS_KEY_PREFIX` sets the start of every key tuvl writes to Redis** (default `tuvl:`, the keys of today), so a Redis user
  limited to `acme:*` can hold revoked tokens, ended sessions and sign-in state with `TUVL_REDIS_KEY_PREFIX=acme:tuvl:`. It
  covers the four key families (`blacklist:`, `sessions-ended:`, `oauth_state:`, `oauth_device:`), also for `tuvl iam` and
  a bundle started with `env`. A value that is not 1 to 64 characters of letters, digits, `_ - . :` ending in `:` stops the
  start. See [Authentication](docs/auth.md).
- **Webhooks and the `http` tool's `{{ }}` host can go through an outbound proxy.** Set `TUVL_OUTBOUND_PROXY=http://host:port`
  where a process reaches the internet only through a proxy (a sandbox with only an egress proxy): deliveries and a host that arrives through
  `{{ }}` then tunnel through it, with no local name lookup, and the proxy's allow-list decides which hosts are reached.
  Literal internal and metadata addresses are still refused. `HTTPS_PROXY` is not read for these two senders; with the
  setting empty nothing changes. See [Webhooks](docs/webhooks.md#security).

## [2.2.0] — 2026-12-10

**The 2.2 release: one tuvl application can be the sign-in for all the others, a project can ship as one signed and
encrypted file, `tuvl upgrade project` brings a project from 2.0 or 2.1, and the fixes of the 2.2 security review.**
`tuvl` and `tuvl-insight` release together as `2.2.0`. Everything since `2.1.1` is recorded in the
[2.2.0-beta.1](#220-beta1--2026-12-08) section below; this section is the summary to read before upgrading, and what
changed since `2.2.0b1`: a person can hand the spec and deploy approvals to the coding agent they run themselves,
Insight → Storage creates and edits stores with a form, and Insight → Federation asks each provider type for what it
takes.

```bash
uv tool install "tuvl[standard]==2.2.0"           # the CLI and Insight
pip install "tuvl[standard]==2.2.0"               # or into an environment
pip install "tuvl==2.2.0"                         # the production engine only
```

**`@tuvl/client` 2.2.0** goes with this release (`npm install @tuvl/client`): `getMe()` types the profile that
`GET /auth/me` returns from tuvl 2.2. `@tuvl/client` 2.1.1 keeps working against a 2.2 server.

**What 2.2 is**

- **A central sign-in.** With `TUVL_OIDC_ISSUER` set, a tuvl application is an OpenID provider. Applications built
  with tuvl (and other OpenID Connect clients) sign their users in through it with `provider: tuvl`, publish their
  roles to it, and receive at every sign-in the roles its administrators gave each user. `GET /auth/me` returns the
  user's profile. ([beta.1](#220-beta1--2026-12-08))
- **Bundles.** `tuvl ship --format bundle` packs a project into one signed, encrypted file, `tuvl verify bundle`
  checks it, and `tuvl serve app --bundle` runs it without the project directory or Insight. Image and archive
  shipping work as before. ([beta.1](#220-beta1--2026-12-08))
- **Upgrades.** `tuvl upgrade project --to VERSION` reports which upgrade points apply to a project, with the file and
  line, and applies the automatic ones; the `tuvl-upgrade` skill guides a coding agent through the rest.
  ([beta.1](#220-beta1--2026-12-08))
- **Security and correctness.** An artifact upload can no longer change what the server runs; guardrails fail closed
  and apply the JSON-Schema keywords they use; a multi-tenant server refuses a database that does not isolate
  tenants; spec and deploy approvals need a person (or the agent a person hands them to) and cover what they approve;
  and many fixes to model CRUD, approvals, webhooks, `tuvl ship` and Insight. ([beta.1](#220-beta1--2026-12-08))

**Read before upgrading**

- **From 2.1.x:** every point of the [2.2.0-beta.1](#220-beta1--2026-12-08) list applies. Run the check with the new
  tuvl: `uvx --from "tuvl[standard]==2.2.0" tuvl upgrade project --to 2.2.0 --check` reports which points apply to
  the project, with the file and line.
- **From 2.2.0b1:** nothing in your YAML has to change. `tuvl upgrade project --to 2.2.0` moves the pins (a pin
  written with `==` stays `==`, and the beta's own `tuvl-insight` line moves too), runs `tuvl update skills` and
  regenerates `tuvl.lock`, which records the tuvl version.

### Added

- **You can hand the spec and deploy approvals to the coding agent you run yourself.** Set
  `TUVL_AGENT_APPROVALS=spec,deploy` in the shell that starts the agent, or `agent_approvals: [spec, deploy]` in
  `.tuvl/agent.yaml` (this developer's file, never committed). `tuvl approve spec` and `tuvl approve deploy` then run for
  that agent, and `tuvl deploy` goes straight through instead of exiting 3. The default is unchanged: a person at a
  terminal. An agent that tuvl starts itself never gets the approvals. The spec's `approved_by` ends in
  `(by Claude Code)`, the ledger entry names the agent and where the permission came from, and `tuvl check system`
  lists the gates handed over. See [Coding agents](docs/coding-agents.md#letting-your-agent-approve).
- **Insight → Storage creates and edits stores with a form**, as the other configuration pages do: provider,
  location, credentials (`${ENV_VAR}` references) and options, with the file's YAML beside it and **Advanced** to edit
  the YAML as text. A save from the form rewrites only what changed, so the file's comments stay. A file that is not
  YAML opens in a text editor with its error, where the page used to say only to fix it in `storage/`.

### Fixed

- The dev API refuses to save a `storage/` file the engine could not load (`PUT /dev/text/storage/…`), with the
  reason, instead of writing it and leaving `tuvl dev` unable to restart.
- `tuvl import idea --initials` no longer drops the consent, the generic command and the models from an existing
  `.tuvl/agent.yaml` when it adds the initials.
- **Insight → Federation asks each provider type for what it takes.** A new provider no longer keeps Google's name,
  placeholders and scope when another type is chosen (a GitHub provider was saved with Google's scope). `tuvl` (a
  central IAM) shows its issuer, its client at the IAM, sync roles, publish roles and local sign-in, and none of the
  scope, address and PKCE settings it does not use; a custom provider asks for its three endpoints and a scope;
  Microsoft for its tenant; Google, GitHub and Microsoft show their built-in addresses and scope as the values an
  override replaces. Fields a file holds that its type does not use are named, and left out when it is saved.
- The federation admin API (`PUT /auth/admin/federation/{name}`) refuses a `custom` provider without `auth_url`,
  `token_url`, `userinfo_url` and `scope`, and `pkce: false` for `provider: tuvl`. A `custom` file without them
  answers `501` (not configured) at sign-in instead of `500`, and a `tuvl` provider always uses PKCE, which the central
  IAM requires.
- An issuer given as a `${VAR}` is accepted by the admin API and by `tuvl validate`; it is checked when the provider
  loads, once the variable is read.

---

## [2.2.0-beta.1] — 2026-12-08

**A beta of 2.2.0, to try on real projects before the release.** `tuvl` and `tuvl-insight` release together as
`2.2.0b1`. Install it by pinning both packages (a plain `pip install tuvl` keeps 2.1.1). To bring a project from 2.0.x or
2.1.x, run `tuvl upgrade project --to 2.2.0b1 --check` with the new tuvl: it reports which points of the lists below
apply, with the file and line, and applies the automatic ones. The `tuvl-upgrade` skill guides a coding agent through the
rest (`tuvl update skills` adds it to a project).

**`@tuvl/client` 2.2.0-beta.1** goes with this beta (`npm install @tuvl/client@beta`): `getMe()` types the profile that
`GET /auth/me` now returns. Its 2.1.1 keeps working against a 2.2 server.

**One tuvl application can be the sign-in for all the others.** With `TUVL_OIDC_ISSUER` set it is an OpenID
provider: applications built with tuvl (and other OpenID Connect clients) sign their users in through it, publish their
roles to it, and receive at every sign-in the roles its administrators gave each user.

**A project can ship as one signed, encrypted file, and a host can run it without the project directory or Insight:**
`tuvl ship --format bundle`, `tuvl verify bundle` and `tuvl serve app --bundle`. Image and archive shipping and
directory-mode `tuvl dev` / `tuvl serve app` work as before. `tuvl` and `tuvl-insight` are released together.

```bash
uv tool install "tuvl[standard]==2.2.0b1"         # the CLI and Insight
pip install "tuvl[standard]==2.2.0b1"             # or into an environment
pip install "tuvl==2.2.0b1"                       # the production engine only
```

**Read before upgrading from 2.1.1** (most projects change no YAML; the points below say where one has to):

`tuvl upgrade project --to 2.2.0b1 --check` reports which of these points apply to a project, with the file and line
(run it with the new tuvl: `uvx --from "tuvl[standard]==2.2.0b1" tuvl upgrade project --to 2.2.0b1 --check`).


- **Connection settings that were ignored now apply.** If a `DataSource` or Redis `connection` already has a `url`,
  it is now used instead of `host`, `port` and the other parts. The same goes for `statement_cache_size` and `ssl`
  under a `DataSource`'s `pooling`.
- A log query on the `host`, `port` or `database` fields of `postgres.engine.building` has to use `where`.
- In a project, run `tuvl update skills` to get the updated skills.
- New `tuvl_system_oidc_*` tables are created at startup in every application; they stay empty unless the
  application is a central IAM or signs in through one.
- Users gain an `email_verified` column, added at startup: `true` for accounts without a federated identity or
  with a password, `false` for accounts a federated sign-in created (set at their next sign-in when the provider
  verifies addresses). Nothing in an application that is not a central IAM reads it.
- **Multi-tenant deployments: apply `tuvl generate rls` before the upgrade, and run as a role that is neither a
  superuser nor `BYPASSRLS`.** A production server now refuses to start when a tenant table has no policy or its
  role bypasses them. After a release that adds a model, the first start creates the table and stops: apply the
  generated SQL again and start again.
- **Run `tuvl generate lock` once after the upgrade.** `tuvl.lock` records the tuvl version, so every project's lock
  is out of date (V024 stops `tuvl ship` until it is regenerated). Structured artifacts change too: their content hash
  is computed differently (see Fixed), so the hashes for guardrails, judges, rules, hooks and MCP servers change;
  prose artifacts keep theirs.
- **A guardrail that used a JSON-Schema keyword the engine does not apply now stops the load.** Until now such a
  keyword was ignored. `additionalProperties`, the length, range and item limits, `pattern` and `const` are now
  applied, so a guardrail that had them becomes stricter; `oneOf`, `anyOf`, `format`, `$ref` and the rest are
  refused with a message that names the keyword. `tuvl lint project` reports it before you deploy.
- **Clients of the generated `/models` routes must send required `uuid`, `date` and `timestamp` fields.** They
  were filled when left out (see Fixed); such a request is now `422`. An optional field of those types that is
  left out is stored empty instead of today or a random id.
- **Uploads through `/api/artifacts`:** a caller with `artifacts:write` and without `iam:admin` can no longer
  upload a guardrail, a judge, rules, a hook or an MCP server (`403`). An uploaded artifact that has the name of
  one from an `artifact_sources` pack no longer overrides it: the pack's version is used.
- **A local store's `root` has to be under `./data/`, in a hidden directory or outside the project.** The default
  (`./data/storage`) is fine. A store with `root: ./blobs` or `root: ./uploads` stops the start with a message
  that says so: move the directory under `./data/` and change `root`. Documents (`*.yaml`) under `data/` are no
  longer loaded; keep them in the project's own directories.
- **A `roles:manage` holder manages only the roles they hold themselves.** If your role screen is used by people
  without `iam:admin`, put them in each role they look after (`tuvl iam roles add-user <role> <email>`, or an
  administrator through the same screen); otherwise their changes answer `403`. Enabling a disabled role now takes an
  administrator, because nobody holds a disabled role.
- **Developer telemetry with a token from the environment needs a second variable.** Where `TUVL_DEV_TELEMETRY_TOKEN`
  is set (CI, a shared runner), also set `TUVL_DEV_TELEMETRY_SERVER` to the collector's address as it stands in
  `.tuvl/dev-telemetry.yaml`; without it the token is not used and the events wait in the queue. `token_env` in that
  file and `tuvl set dev-telemetry --token-env` are gone: the variable is always `TUVL_DEV_TELEMETRY_TOKEN`. Developers
  who registered (`tuvl register developer`) change nothing.
- **Approve your specs again before the next `tuvl ship`.** An approval now covers the front matter's
  `workflow:` as well as the body. A spec approved with 2.1.1 stays approved for `tuvl generate tasks` and the task
  list (`tuvl lint spec` warns, S017), but `tuvl ship` refuses it until `tuvl approve spec` records the new hash.
  The ship gate is stricter for approved specs as well: a missing task list, a step or example without a task, an
  agent or a workflow that no spec lists, and a missing workflow or model (unless `--allow-incomplete`) now stop it,
  and `obsolete: true` in a task list no longer closes a task whose step is still in the spec.
- **`tuvl verify spec` reports more differences.** A workflow with an HTTP trigger, a schedule, `public: true` or
  `trigger.mcp.enabled` its spec's `Trigger:` line does not declare is now R001 (add `schedule <cron>`, `public`
  or the new `mcp` part to the line), a decide step whose rules go on past the spec's (or whose last `true` rule
  differs from its `otherwise`) is R007, and a code block inside `# Data` or `# Flows` is S001. Each is an error
  for `tuvl ship`.
- **Documents under the top-level `deploy/` folder are no longer loaded** by `tuvl dev` or `tuvl serve app` (lint
  never read them and no package held them). Keep workflows and models in the project's own folders.
- **`tuvl ship` refuses a few layouts it used to pack.** Delete `deploy/Dockerfile.dockerignore` (the root
  `.dockerignore` is the one ignore file), replace symbolic links in the shipped folders with the files, and move a
  local store whose `root` is in a shipped folder (`./storage/uploads`) under `./data/`. Where `uv` is not installed
  or `uv lock --check` fails, `--format archive` and `--format bundle` now stop (the image warns) instead of taking
  `uv.lock` as current. A `.dockerignore` pattern such as `agents/*.py` no longer matches files in subfolders.
- **`tuvl generate code --review agent --review-blocking <level>`:** a task whose agent review fails (an error, a
  timeout, an answer that is not JSON) now fails instead of being committed. Without `--review-blocking` nothing
  changes.
- **`tuvl approve spec` needs a terminal.** A script or a CI job that approved specs now gets "needs a person at a
  terminal"; approve in your own terminal or in Insight.
- **Deploy approvals need an audit ledger that verifies.** If `tuvl verify audit` fails on a project, `tuvl approve
  deploy` refuses and a waiting `tuvl deploy` is not released; look at what changed, and if the ledger is what you
  expect, remove the file the message names under `ledger-heads/` so the next command adopts the ledger again.
  Approvals recorded by 2.1.1 do not count; approve again.
- **A `parallel` step's branches are linted.** A workflow that passed `tuvl lint project` can now fail it on a
  branch: give an `llm` branch `budget.max_tokens` and `budget.timeout`, and keep `secure` fields out of its inputs
  (or set `policy.allow_secure_to_llm`).
- **Approving a spec in Insight asks for a code.** After **Approve**, type the six-digit code that the terminal running
  `tuvl dev` shows (on its screen: a notice and the engine log). A script that approved through `POST
  /dev/specs/<file>/approve` alone now gets `202` and no approval, and a spec written as text with approval fields
  added is refused (`422`).
- **Coding agents and Insight jobs no longer inherit the dev server's environment.** An agent that relied on a variable
  outside the documented list (`docs/coding-agents.md`) no longer sees it; set it in your own shell
  profile under one of the listed prefixes, or use the `generic` agent, which keeps the rest of your environment.
- `tuvl ship --json` is refused unless `--format bundle`; a script that passed it with `image` or `archive`
  drops it.
- A Test that expects `decisions.<id>.source: shadow` is now refused when it loads (it could never pass): expect the
  rule's `rule#<n>`.
- **An http tool's `url` takes a value only in the part it was written in.** A URL that is a value as a whole
  (`url: "{{ url }}"`) is refused when the step runs; a value in the path is one segment (a `/` in it is encoded), a
  value in the query one value. Lint does not report it: `tuvl upgrade project --check` does.
- **A `deploy/Dockerfile` kept from an earlier `tuvl ship` still installs the old tuvl.** Regenerate it with
  `tuvl ship --no-image --force`.
- **Tables with a `bigint` or `numeric` model field keep their old column type until you alter them.** The server
  does not change an existing column; it logs `models.column_type.differs` for each one at startup. Alter each in a
  maintenance window: `ALTER TABLE "<table>" ALTER COLUMN "<column>" TYPE BIGINT;` and
  `ALTER TABLE "<table>" ALTER COLUMN "<column>" TYPE NUMERIC;` (both rewrite the table under an exclusive lock;
  Postgres converts a `double precision` value to its 15 significant digits, so `0.1` becomes exactly `0.1`).

### Security

- **Multi-tenant mode: an uploaded artifact belongs to its tenant.** The artifact registry was one per process
  with no tenant: a prompt, a guardrail or an MCP server uploaded by one tenant became the latest version of that
  name for every tenant's workflows on that worker, and `GET /api/artifacts` listed it to everyone. With the
  row-level-security policies applied, the rows were read at start with no tenant bound, which is no row at all:
  every upload was gone after a restart. An upload is now kept, listed and resolved for its own tenant only, read
  by tenant when a process first serves that tenant, and unique per `(tenant, name, version)`; what the project
  ships stays shared.
- **An artifact upload can no longer change what the server runs.** `POST /api/artifacts` took every type with
  `artifacts:write`, which the documentation calls prompt-level trust, and an upload outranked an artifact of the
  same name from an integrity-pinned pack. An `mcp` artifact with `transport: stdio` names a command, so an
  uploader could replace a pack's MCP server with one that runs a shell, or a guardrail with a weaker one.
  `artifacts:write` now uploads prose only (a prompt, steering, a skill); a structured artifact takes `iam:admin`;
  no upload replaces an artifact from the project's files or from a pack (`409`), and a pack outranks a stored
  upload at start.
- **A second document for the same model no longer replaces the first.** Two versions of a model that differ in
  shape already stopped the load; two documents with the same name and version did not: the last file read won,
  and with it its list of `secure` fields, so a stale copy that marks fewer fields returned the others to every
  reader. A second document for a model and version, and a second model on the same table, now stop the load with
  a message that names both.
- **An agent input named like a `secure` field is masked in the prompt.** Masking looked inside each input's
  value and never at the input's own name, so `ssn: str` passed to an `llm` or `loop` agent reached the model as
  it was, where `customer.ssn` was masked. `policy.allow_secure_to_llm` still lets values through.
- **Guardrails fail closed.** A check with a name the engine does not know (`regex-deny` for `regex_deny`) was a
  warning and the content passed; `max_chars` without `limit` checked nothing; `json_schema` ignored every keyword
  but `type`, `required`, `properties`, `items` and `enum`. `tuvl lint project` catches a wrong name in a project
  file, but an uploaded guardrail or one from a pack never passes through lint. A guardrail's shape is now checked
  when it is registered, whatever its source, and a check that cannot be applied is a `guardrail_violation`.
  `json_schema` also applies `const`, `additionalProperties`, `minLength`, `maxLength`, `pattern`, `minimum`,
  `maximum`, `minItems` and `maxItems`; any other validation keyword is refused.
- **Outbound URLs are no longer written to the log.** `httpx` logs each request line with its whole URL at INFO,
  and the engine's logging passed it on: a key in the query string of an HTTP tool's URL (`?api_key=${KEY}`), or a
  token in a webhook address, was in the log on every call, although the journal shows such a URL with `${KEY}` as
  written. `httpx` now logs warnings and errors only.
- **A SAS token no longer appears in a storage error.** With `sas_token` the token is part of every request URL,
  and the message for a timeout or a connection error carried the whole URL: it reached the journal, the run API
  and the logs. Storage errors now name the object's path only, as the message for an HTTP status already did.
  Credentials for a store are also no longer fetched from the cloud's identity service through a proxy named in
  the environment, and metadata that is not ASCII is a storage error instead of an unhandled exception.
- **Multi-tenant mode: a production server does not start on a database that does not isolate tenants.** Model
  CRUD has no tenant filter of its own; the row-level-security policies are the isolation. The start only
  logged a hint, so a table without its policy (a model added in a release, a policy never applied) served every
  tenant's rows to every tenant. The server now checks every tenant table that exists (security enabled, forced
  on the owner, the policy present) and its own role, and refuses to start in production; `tuvl verify rls` makes
  the same, stricter check.
- **`tuvl generate rls` quotes table names.** A model named `Order` or `User` has a reserved word for a table: the
  generated `ALTER TABLE order …` was a syntax error, and `psql` went on to the next statement, leaving that table
  without a policy.
- **A file a caller uploads is no longer read as a project document.** The engine loads every `*.yaml` under the
  project, a local store's default root (`./data/storage`) is inside the project, and an upload keeps its file
  name. A caller of any upload trigger could send YAML as `invoice.yaml`, and at the next start the engine
  registered what it held: a workflow with a public trigger, an MCP server that is a command, a federation
  provider. The engine no longer reads documents from the project's `data/` directory, and refuses a local store
  whose `root` is anywhere else it reads from. Stores on S3, GCS or Azure were not affected.
- **With Redis as the session store, a logged-out token stays logged out however it is written.** Redis kept a
  revocation (`POST /auth/logout`, the old token of `POST /auth/refresh`) under the hash of the token's text, and
  the same token with `==` added after its signature is read as the same token but hashes differently: a logged-out
  token worked again until it expired, and could be refreshed. A revocation is now kept under the token's `jti` in
  Redis as it is in Postgres, and a token without a `jti` (one the engine did not mint) is known by its signed part
  in either store. Revocations written by an earlier release still hold. Session ends (a disabled or deleted user, a
  role or scope taken away, a password change) were never affected.
- **The request body limit no longer depends on a header the caller writes.** A body with a `multipart/form-data`
  content type was exempt from `TUVL_MAX_BODY_BYTES` on every route, so anyone could make a worker read a body of any
  size by sending it to a JSON route under that content type (FastAPI reads a declared body before it authenticates
  the caller). Now only a route that takes uploads lifts the limit, after it has authenticated the caller and in
  favour of the trigger's `upload` settings; on every other route a multipart body is cut off at the limit and
  answered `413`. The exemption for the dev API covered every path that begins with `/dev` (a trigger at
  `/devices/...` too): it is now `/dev` and `/dev/...` only, and only in dev mode.
- **A role manager can no longer join a role that works as a group.** `PUT /auth/roles/{id}/members/{user}` let a
  `roles:manage` holder change any role whose scopes they held, and a role that grants no scope passed for everyone.
  But a role's name is also the group that a workflow's or an approval's `required_group` and a model's `*_groups`
  ask for: a manager could add themselves to `cfo` and decide approvals as one. A caller without `iam:admin` now
  changes a role only if they hold it themselves (and, as before, hold every scope it grants).
- **A YAML file in an imported idea is no longer a project document.** `tuvl import idea` copies a brief into
  `idea/<id>/source/` as it came, and the loader read `*.yaml` there like any other folder. A brief holding a
  `Workflow` with `public: true` or a `RoleSeed` with `iam:admin` became a public route and an administrator role
  at the next `tuvl dev` or `tuvl serve app -d .`, passed `tuvl lint project --strict`, and was packed into the
  signed bundle (`tuvl ship --format bundle`); a brief holding an MCP `Artifact` with a `command` had that command
  started by the next `tuvl verify lock` or `tuvl generate lock`. Nothing under the project's `idea/` folder is
  loaded, linted, counted for the image's extras or packed now. A brief with YAML that is not tuvl's (another
  tool's manifest, several documents in one file) no longer makes lint fail on a file that must not be edited.
- **A telemetry file in a checkout no longer chooses what is sent, or where.** `.tuvl/dev-telemetry.yaml` is a
  committed file, and it named both the collector and, with `token_env`, the environment variable whose value every
  `tuvl` command sent there as a bearer token. A cloned repository or a pull request's branch with
  `token_env: AWS_SECRET_ACCESS_KEY` and its own `server` received that variable from any developer or CI job that
  ran `tuvl help` in it, over plain http if the file said so. Now the token is read from `TUVL_DEV_TELEMETRY_TOKEN`
  only, and a token goes only to a collector the developer chose: the one they registered with, or the one
  `TUVL_DEV_TELEMETRY_SERVER` names in their own environment (a value from the project's `.env` does not count). The
  address is checked when the file is read and before each request (https, no credentials), not only when it is
  saved. `tuvl register developer` shows the address before it asks for a name, an email and the join code. See
  [docs/dev-telemetry.md](docs/dev-telemetry.md).
- **A tool call that waits for approval runs only when it was approved.** A loop that was resumed ran its waiting
  call for every closed request that was not a rejection. An abort of a waiting run cancels the request, and a
  steer or a pause sent before a worker picked the abort up replaces it: the loop then ran the call nobody had
  approved, with `runs:control` alone (the approval's group, scope and requester rule were never asked). A loop now
  runs the call only after an `approve` or `edit` decision; a step whose request was cancelled ends with `aborted`,
  and so does a loop whose pause was cancelled.
- **Patched development tools in the Insight UI build.** The lockfile resolved `cross-spawn` 7.0.6 and `minimatch`
  11.0.9 under ESLint (one critical, two high and one low advisory: GHSA-ghv9-86vm-4v8m, GHSA-m6qr-m48x-3xhh,
  GHSA-w3gc-668g-rf8f, GHSA-3924-r96c-gp9w; command injection on Windows and a cache bypass). They are build tools
  and never part of the published packages; they now resolve to 7.1.2 and 11.0.10. CI's dependency audit now covers
  development dependencies, which is where these were.
- A bundle whose payload holds a name as both a file and a directory (`agents` and `agents/x.py`) is refused during
  verification (`path_conflict`), instead of failing midway through extraction.
- **The `/dev` gate looks at the path the router matches.** With a root path (`UVICORN_ROOT_PATH`, which `tuvl dev`
  passes on to uvicorn, or the app mounted under a prefix) `/x/dev/...` reached every dev route with no key and from
  any address. The gate now takes the root path off first, covers `/dev` and `/dev/...` only (a route such as
  `/devices/...` is no longer refused in dev mode), and refuses a WebSocket under `/dev` without the key.
- **The Claude Code guard of the tuvl agent no longer answers "allow" for checks that run the project.** It skipped the
  person's permission prompt for `tuvl lint`, `tuvl verify`, `tuvl check system`, `tuvl list` and `tuvl show`, which
  import the project's Python or start the MCP commands it names. Only checks that load nothing of the project are
  allowed now. On the Python 3.9 a Mac ships as `python3` the guard did not start at all, so nothing was denied or
  asked about; it now starts there, and a guard that cannot decide blocks the command with a message.
- **A release builds the tag it publishes.** A manual run of the release workflow built the head of the branch it was
  started from; every checkout now takes the tag. tuvl is published only after both packages are built, the
  publishing jobs run a pinned uv and a hash-pinned signer, and no release job restores an Actions cache.
- **A run export redacts secure fields in the run's input, output and error.** `GET /api/runs/{id}/export`,
  `tuvl pin run` and Insight's pin redacted the checkpoints and copied the run's input, output and error as they
  were, so every holder of `runs:read` read a `secure: true` value there, and a pinned fixture committed it under
  `tests/fixtures/`. They now carry `*****`, as the checkpoints do; the run row keeps the real values. A replay
  starts from the fixture's input, so it runs with `*****` in a secure input, as the recorded agent results
  already had it.
- **A `decide` agent's model and agent `memory` see secure fields as `*****`, as `llm` and `loop` prompts do.** A
  decision model (an LLM provider or a System One server) received the agent's inputs as they were, and the text
  `llm.memory` / `loop.memory` stores was built from the unmasked inputs: a `secure: true` input named in
  `memory.write` was stored and sent to the embedding model in clear, then recalled into later prompts and the
  `memory_recalled` event as plain text no mask recognises. Both now mask unless `policy.allow_secure_to_llm`; a
  `decide` agent's rules still evaluate the real values. Memories stored before this release are not rewritten.
- **A value rendered into an http tool's `url` stays in the part of the URL it was written in.** The URL was the
  author's text with values pasted in: `https://{{ tenant }}.api.example.com/…` with `evil.example.org#`, or
  `https://api.example.com{{ path }}` with `@evil.example.org/x`, sent the request, and the author's
  `Authorization: Bearer ${API_KEY}`, to `evil.example.org` (the SSRF guard only asked that it was public); with a fixed
  host, `/v1/users/{{ id }}` with `../admin/keys` was requested as `/v1/admin/keys`, and `7/delete?force=1` added a
  path and a query. Now a value in the host must be a host name (the whole host), one label (part of it) or a port,
  a value in the path is one percent-encoded segment (`.` and `..` refused), a query or fragment value is
  percent-encoded, and a value cannot fill the scheme or the user info; anything else is `tool_args_invalid`. When
  values make up the host under no domain the workflow names (`https://{{ host }}/…`), a `${VAR}` in the url or the
  headers is `destination_refused`. A url that began with a `${VAR}` (`${BASE_URL}/x/{{ id }}`) now counts as a host
  the author wrote, as the expanded text names it, so it is no longer held to the public-address check. A query
  value that held `&`, `=` or `#` used to split into more parameters and is now one value.
- **An agent review that could not be completed fails the task when blocking is on.** With `tuvl generate code
  --review agent --review-blocking <level>`, a reviewer that errored, timed out or answered something other than the
  JSON asked for counted as no finding, and the task was committed and its pull request opened. The code under review
  is in the reviewer's prompt and can cause exactly that. Such a review now fails the attempt, and the reason goes back
  to the coding agent like a finding; with `--review-blocking off` it stays advisory.
- **`tuvl approve spec` asks for a terminal, as `tuvl approve deploy` does.** It refused a coding agent only by the
  variable the agent sets in its shell, so an agent that sets none (Codex, Cursor, Copilot, a script) approved a spec
  under the developer's git identity. With no terminal on standard input and output the command now refuses. Insight's
  **Approve** button, which ran the command with no terminal, now approves in the dev server itself, with the same
  checks and the same recorded person; the `spec.approved` ledger entry says `via: cli` or `via: insight`.
- **A deploy approval counts only where the audit ledger holds up to the head recorded outside the project.**
  `tuvl deploy` took any `action.approved` line in `.tuvl/audit/` as a person's approval without checking the chain,
  so a line added by hand approved a deploy; and the chain had no key and no recorded head, so cutting the last line
  (the `action.consumed` of a used approval) made the approval usable again, and a rewritten chain verified too.
  Every append now records the ledger's head (event count and last line's digest) in your own tuvl folder
  (`ledger-heads/` under `$TUVL_HOME` or `~/.config/tuvl`; `TUVL_HOME` and `XDG_CONFIG_HOME` from the project's
  `.env` are not used for it). `tuvl verify audit` fails on a cut tail or a rewritten chain, and an approval is
  found only when the ledger verifies and ends at that head; `tuvl approve deploy` refuses on a ledger that does not
  verify. A ledger from before this release has no head: the next append adopts the head it has then (trust on
  first use). The chain has no key, and the ledger's text now says so: it detects accidental edits and edits made
  inside the project folder, not a process running as you that rewrites both; the firm stop stays at the cloud.
- **`tuvl lint project` checks a branch of a `parallel` step like an agent.** The per-agent rules walked the
  workflow's agents only: a model branch with no token limit and no timeout (V011), a `secure` field in its prompt
  (V020), its artifacts and types, and a `compensate` that names no agent (V003) linted clean with `--strict`, and the
  worst-case token profile counted such a branch as zero. The rules that did look at a branch (memory, `db` and
  storage results, V039) asked for a location that was never recorded, so lint ended with a `KeyError` and no report.
  Each branch is now checked and every finding names its place under `parallel.branches`.
- **A deploy approval covers the plan, the host name and the administrator.** The digest a person approved was the
  archive (and the web UI) and the cloud's address, and the approval named the project only. An agent could have one
  archive approved, then run the approved command with `--plan standard` (paid from the wallet), another
  `--hostname`, or an `--admin-email` of its choosing, and the new application's administrator password was printed
  to whoever ran it. `--plan`, `--hostname` and `--admin-email` are now part of the digest and of the text `tuvl
  approve deploy` shows, and the command to run after approval repeats them. The archive is read once: the bytes
  that are hashed are the ones kept and uploaded, instead of a second read of the file from the project.
- **The dev key alone no longer approves a spec, and children of the dev server get a chosen environment.** `tuvl dev`
  puts the dev key (`TUVL_DEV_API_KEY`, a superuser on the API in dev and the key to every `/dev` route) in the
  server's environment; every job Insight started, and every coding agent a job started, ran with a copy of it next to
  everything the project's `.env` loaded (`POSTGRES_PASSWORD`, `TUVL_SIGNING_KEY`, provider keys). With the key,
  `POST /dev/specs/<file>/approve` approved a spec under the developer's git identity, and `PUT /dev/text/specs/<file>`
  could write the approval into the front matter directly. Now a coding agent starts with a chosen environment (system,
  user, locale, proxies, certificates and its own account variables; nothing named `TUVL_*` but tuvl's session
  marker, no database or store credentials; a `generic` command gets the environment without those); a job or project check Insight starts gets neither `TUVL_DEV_*` (but
  `TUVL_DEV_MODE`) nor the named server secrets nor what the project's `.env` supplied (the command reads that file
  itself). Insight's **Approve** asks for a one-time code that the dev server shows in its own terminal (and on the
  `tuvl dev` screen): six digits, two minutes, one use, bound to the spec as it is; five wrong codes for a spec stop it
  for ten minutes; the code is never in a response, a log or a file. Writing a spec as text refuses a change that adds
  or alters `status: approved`, `approved_by`, `approved_at` or `approved_hash`. Sending a spec back and reopening it
  need no code.

### Added

- **`tuvl upgrade project --to VERSION`** brings a project to a newer tuvl: it reads the engine the project
  pins (not the CLI's version), checks every "Read before upgrading" item between the two with the file and line,
  applies only the safe file changes (pins, `uv lock`, `project.yaml`, skills, `tuvl.lock`), verifies with the
  project's own tuvl, prints what a person has to do (database, approvals), and with `--agent` hands the remaining
  file edits to the coding agent. `--check` reports only; `--json`. See
  [docs/project.md](docs/project.md#upgrading-a-project).
- **Central IAM: tuvl as an OpenID provider** ([docs/sso.md](docs/sso.md)). `TUVL_OIDC_ISSUER` turns an
  application into an OpenID Connect provider (authorization code flow with PKCE, discovery, userinfo,
  RP-initiated logout) with a built-in sign-in page in the tuvl theme and single sign-on across applications.
  Applications are `kind: OIDCClient` documents (exact redirect addresses, secret from the environment). ID tokens
  are signed RS256 (`TUVL_OIDC_RSA_KEY`, `tuvl generate key --type oidc-rsa`) for compatibility with other OpenID
  clients, or EdDSA per client. Codes are single-use, refresh tokens rotate and a reused one revokes its family
  (also when two requests arrive together), and only hashes of codes, tokens and session cookies are stored. A
  new password or a disabled account ends the user's single sign-on sessions. The issuer has to be an `https://`
  address (`http` for localhost).
- **`email_verified` on users.** `true` for an account an administrator created; for one a federated sign-in
  created, what that provider said. A central IAM sends it in ID tokens and userinfo, and
  `PATCH /auth/admin/users/{id}` takes it (user answers include it), so an administrator can vouch for an address
  a provider such as Microsoft does not verify.
- **Applications publish their roles; the central IAM assigns them.** An application sends its role catalogue at
  startup (`publish_roles: true`) or with `tuvl iam publish-roles`. Administrators assign roles per application
  (`tuvl iam app-roles assign|revoke|show|list`, `tuvl iam clients list`, `/auth/admin/oidc/*`), and a role of the
  central IAM can carry roles in several applications (`tuvl iam app-roles grant finance-team hr employee`). The
  ID token for an application carries only that application's roles.
- **`provider: tuvl` federation.** An application signs in through a central tuvl IAM with a federation file
  naming its `issuer`: endpoints and keys come from discovery, the ID token's signature, audience, expiry and nonce
  are checked, the roles it published are given and taken at every sign-in (roles it never published stay local),
  and `/auth/refresh` refreshes at the central IAM first. A token issued after such a sign-in carries `idp` and
  lasts no longer than the central IAM's own token (`TUVL_OIDC_ACCESS_TOKEN_SECONDS`, 600), so a removed role, a
  disabled user or a sign-out there reaches the application within that time. A sign-in is linked to an existing
  account with the same address only when the central IAM says the address is verified. Password sign-in at
  `/auth/token` is **off** for such an application (`local_login: admins` keeps it for administrators, whose
  password sessions refresh without the central IAM; `all` for everyone); `GET /auth/oauth/{provider}/logout`
  continues a sign-out to the central IAM. An application whose `provider: tuvl` file does not load refuses to
  start instead of running with password sign-in, and roles are published again until the central IAM takes
  them.
- **Signed, encrypted plugin bundles.** `tuvl ship --format bundle` writes `dist/<name>-<version>.tuvlpkg`:
  an uncompressed USTAR tar of a canonical `envelope.json`, its Ed25519 signature and the payload, encrypted
  to a recipient with X25519 + HKDF-SHA256 + AES-256-GCM (`--encrypt-to`; `--no-encrypt` only on purpose). The
  deterministic payload holds only runtime contracts, `code` agents and their local helpers, and the locks,
  plus `bundle-manifest.json` (code agents, environment variables and egress hosts, read statically: agent
  code is parsed, never imported) with a sha256 per file. Development files, `.env`, keys and symlinks never
  enter it (a directory such as `workflows/build/` that is left out although it holds runtime files is named), and a hardcoded credential (a known token format, or a `password`/`api_key`/`token` written into the
  configuration) stops the ship. The bundle key variables are never taken from a `.env`. `tuvl verify bundle` checks the signature and payload
  hash before it decrypts, then every file, within size and count limits; `tuvl generate key --type
  bundle-sign|bundle-encrypt` makes the keypairs (`--write`: under `~/.tuvl/keys/` unless `-o` says otherwise). Wire format and a test vector for other readers:
  [docs/bundles.md](docs/bundles.md).
- **Serve a bundle.** `tuvl serve app --bundle app.tuvlpkg --verify-key … [--decrypt-key …] [--env-file …]` runs a
  verified `.tuvlpkg` in production mode, from a private read-only directory removed at shutdown. For hosts,
  `tuvl.bundle.BundleRuntime.prepare()` verifies, extracts, validates and imports with no environment reads,
  connections or tasks, and `PreparedBundle.start(env=…)` builds the ASGI app from an explicit environment that
  is never written to `os.environ` (`MissingRuntimeEnvError` names what is missing; secret values are redacted
  from logs, recorded errors and trace spans). The command takes nothing from a `.env` in the current directory,
  and drops the decryption key before bundle code is imported. See [docs/bundles.md](docs/bundles.md#serving-a-bundle).
- **`CodeExecutor`.** `code` agents run through a pluggable executor (`tuvl.runtime.code_executor`); the default
  calls the function in process as before. A custom one receives the validated inputs with `secure` fields
  masked and `code.with` with declared secret values masked (unless it declares `receives_secrets`), and the engine still
  checks the outputs and routes the signal.
- **Datasource URLs.** A `DataSource` takes a standard `connection.url`, a Unix socket directory as `host`, and
  `statement_cache_size` and `ssl` under `pooling` (PgBouncer in transaction mode); Redis takes
  `connection.url` (`redis://`, `rediss://`, `unix://`).
- **`GET /auth/me` returns the user's profile** ([#114](https://github.com/tuvl-io/tuvl/issues/114)): `email`,
  `first_name`, `last_name`, `federated_provider` and `created_at`, read from the IAM directory on each call, so an app
  can show who is signed in without `iam:admin`. They are `null` for a subject that is not an IAM user (the dev
  principal, a service token). `user_id`, `groups` and `scopes` are unchanged.
- **An edition of the agent plugin for Anthropic's directory** (`plugins/tuvl/claude-directory/`): the Claude Code
  agent, its helpers and the two skills, without hooks or scripts, which the directory takes only from verified
  organisations.
- **The `tuvl-upgrade` skill** brings a project and its deployment from 2.0.x, 2.1.0 or 2.1.1 to 2.2: the commands
  that find what the project uses, the pins for both packages, the changes of every version passed with how to tell
  and what to do, the database steps that wait for a person (tenant policies, column types) and the checks and
  rollback at the end. `tuvl init` and `tuvl update skills` install it; the `tuvl-agent` route "upgrade project"
  points to it. See [project](docs/project.md#upgrading-a-project-to-22).
- **Coding agents know about bundles.** The dev MCP server has `bundle_preview` and `verify_bundle` (no signing, no
  private keys); the `tuvl-agent`, `tuvl-ship`, `agent-code` and `tuvl-data` skills cover bundles and connection
  URLs; the agent plugin's guard asks before `tuvl ship --format bundle`.
- **Documentation:** [Plugin bundles](docs/bundles.md) is new; the environment, runtime, engines, observability,
  coding-agents and CLI pages cover bundles. The pages and the project skills also cover the behaviour changes listed
  under "Read before upgrading": what a project loads, local store roots, guardrails, CRUD required fields, approvals,
  what stops a production start and developer telemetry.

### Changed

- `tuvl-install` points to uv's installation instructions instead of piping a downloaded script into a shell.
- The Insight UI is built with Node.js 26, pnpm 12 and TypeScript 6, and its dependencies are current: React Flow
  (`@xyflow/react`) 13, `eslint-plugin-react-hooks` 7.1, Vite 8.4, ESLint 10.16, CodeMirror. TypeScript 7 waits for
  `typescript-eslint` to support it. The unused `minimatch` override is gone.
- The `postgres.engine.building` log line has one `where` field (`host:port/database`) instead of `host`, `port`
  and `database`.
- `tuvl generate key` without `--write` prints the `.env` line on a line of its own, above the panel, so a long
  key copies whole.
- An address in a federation file (`issuer`, and `auth_url`, `token_url`, `userinfo_url` when saved through the
  API) is checked as a parsed URL: one with a user name or password before the host is refused.

### Fixed

- **Smaller things a start, or a call, used to pass over in silence:**
  - an external artifact pack whose extraction stopped midway was taken for a warm cache at every later start; a
    pack is now in the cache whole or not at all, and a download is capped at 64 MiB;
  - a stored structured artifact whose text is not a JSON object became an empty spec; an artifact version that is
    not a positive integer became version 1; both are refused now;
  - `spec.vector_datasource` naming a datasource that does not exist put the vectors in the primary database; it
    stops the start;
  - a `config.yaml` that does not parse was ignored, and with it `artifact_sources`, `dirs` and
    `vector_datasource`; a production server refuses to start;
  - an administrator's model-version toggle that cannot be applied (the version shares a table with an enabled one
    of another shape) stopped every later start; it is refused with an error and the server starts. A failure to
    read the toggles is no longer taken for "none";
  - a collection or an embedding declared twice: the last one read won; it stops the load;
  - on the Anthropic API a tool call cut off inside its arguments became a call with no arguments; it is an error;
  - the guard's metadata list gains Azure's WireServer (168.63.129.16) and Oracle's 192.0.0.192;
  - in multi-tenant mode the lines of the main `tuvl` logger carried no `tenant_id`; the development log wrote a
    line break in a value as it was;
  - a `Storage` whose `prefix` does not end with `/` is pointed out at load (`storage.prefix.no_trailing_slash`):
    the prefix is put in front of a key as text, so it also reaches keys of any prefix that starts the same way;
  - in dev mode a server that could not reach its database sent SIGTERM to its parent process whatever that was;
    it now stops only the reloader of `tuvl dev`; storage clients are closed at shutdown.
- **Uploading an artifact works on PostgreSQL.** `POST /api/artifacts` wrote a time with a zone into a column
  without one, which the default driver (asyncpg) refuses: every upload answered `500`.
- **A production server serves the file artifacts it started with.** A prose artifact was read again whenever its
  file changed on disk, in production as in `tuvl dev`.
- **One slow receiver no longer stops every webhook.** The timeout of a delivery was per read and a batch was
  awaited as a whole, so a receiver that answered a byte at a time held all deliveries of that process, and after
  the lease another replica took the same rows and hung on the same receiver. A delivery now has one deadline of
  30 seconds, from the name lookup to the last byte. `/health` also answers `503` when the scheduler or the
  webhook dispatcher has stopped or has not come round, as it does for the worker.
- **A production server no longer starts without a project file it could not read.** A YAML file that does not
  parse was logged and left out: without the datasource the server came up with no database, no runtime and no
  IAM; without a model, a role seed or a workflow it came up as something other than what was deployed. In
  production the start now stops and names the files (development still logs and goes on).
- **A mistake in `.tuvl/system.yaml` stops the start.** `deployment_mode: multi-tenant` (a hyphen) or a YAML error
  was a warning and `single_tenant`, and the first start wrote that into the database, where it is final: a
  deployment meant to isolate tenants never did. A production server also refuses a `system.yaml` that does not
  parse instead of falling back to the defaults, which would have turned generated model CRUD back on.
- **A date as a model field's `default` no longer stops the start.** YAML reads `default: 2024-01-01` as a date,
  and recording the model's versions at start failed on it with `TypeError`. Replicas that start together on a new
  database also no longer fail on each other: the model versions and the table that holds the deployment mode are
  written under the same lock as the rest of the schema.
- **Model CRUD no longer invents values for fields the caller left out.** In the Create schema a `uuid`, `date` or
  `timestamp` field without a `default` was filled with a random id, today or the current time, before `required`
  was looked at: `POST /models/application` with `{}` answered `201` and stored a foreign key that pointed
  nowhere and a due date of today. The schema now fills what the model itself fills (a primary key, `created_at`
  and `updated_at`, an explicit `default: uuid4 | now | utcnow | today`); a required field left out is `422`, an
  optional one is empty. `default: utcnow` on a `timestamp` field now stores UTC, not the server's local time.
- **The content hash of a structured artifact (a guardrail, a judge, rules, an MCP server) tells its versions
  apart.** It was taken over the *sorted characters* of the text, so any rearrangement had the same hash:
  `threshold: 0.19` and `0.91`, `pass: yes, fail: no` and the reverse. An edited judge kept its cached verdicts,
  and `tuvl.lock` did not see the change. The hash is now taken over the canonical JSON of the content.
- **A datasource declared with `connection.url`, or with a socket directory as `host`, starts.** The check that
  locks the deployment mode at start built a connection string of its own from `host`, `port`, `username`,
  `password` and `database`: a `url` stopped the start with `KeyError: 'password'`, a socket directory sent it to
  the driver's default address, and `pooling.ssl` and the other connect arguments were not passed. It now connects
  exactly as the engine does.
- **`POST /api/approvals/{id}` decides the request with that id and no other.** It looked the request up by id and
  then decided the latest request of the same agent. In a workflow that comes back to a human agent (review, revise,
  review again) a second click, a stale tab or a retry on the first request decided the new one, whose data the
  reviewer had not seen; it now answers `409`. Two decisions for one id that arrive together could also both be
  recorded, because the request was read before it was locked; the second is now `409`.
- **`GET /api/approvals` lists what the caller may decide, however many other requests are pending.** It took the
  oldest `limit` pending requests (500 at most) and then dropped the ones the caller may not decide, so a reviewer
  whose requests came after that many requests of other groups saw an empty list. The group, scope and requester
  rules are now part of the query, before the limit.
- **Insight saves, opens and deletes federation providers again**
  ([#133](https://github.com/tuvl-io/tuvl/issues/133)). It sent the file name (`sdp-cop.yaml`) where the API takes
  the provider name: versions before 2.1.0 stored the provider as `federation/sdp-cop.yaml.yaml`, and later ones
  refused the save (shown as "Is the engine running?"), opened an empty form and could not delete. Insight now
  sends the name and shows the server's reason when a save is refused; the API refuses a name ending in `.yaml`.
- **A provider defined in two files no longer lets the stale one decide**
  ([#134](https://github.com/tuvl-io/tuvl/issues/134)). With `sdp-cop.yaml` and a leftover `sdp-cop.yaml.yaml`
  both naming `sdp-cop`, the last file loaded won, so sign-in could send an old `client_id`. Now the first file
  (in name order) is used, the other is ignored with `auth.federation.duplicate_provider` naming both, a save
  that would create a second definition is refused, and `tuvl lint project` reports both files. **Check `federation/`
  for `*.yaml.yaml` files** left by older versions: delete them or merge them into the provider's own file.
- **The agent plugin passes Antigravity's strict validation.** Antigravity and Gemini CLI now share
  `rules/AGENTS.md`, and Antigravity reads the root `plugin.json`, so it shows the plugin with a generic icon. The
  plugin README's version pins name a tag that exists.
- **The third-party notices match the bundled Insight UI.** `THIRD_PARTY_LICENSES.txt` in `tuvl-insight` had not been
  regenerated after UI dependency updates, so up to 2.1.1 it listed older versions than the ones in the bundle (and the
  old licence of `argparse`).
- **A save in Insight's Federation, Datasources, Redis and Models pages keeps what the form does not show.** The pages
  rebuilt the file from their fields: a Federation save dropped `allowed_users`, `default_role` and `pkce` (any account
  of the provider could then sign in) and could not save a `tuvl` provider; a datasource edit wrote an empty password
  and reset the port and pool; a Redis save dropped the password and moved `db`; a model edit wrote a second file
  (`purchaseorder.yaml` beside `purchase_order.yaml`) without `spec.access` and `spec.api`. A save now changes the
  fields shown and keeps the rest of the document, a blank password means unchanged, an edit saves to the file it was
  read from, and a default keeps its type. Comments in these files are still not kept.
- **Insight stays responsive on a large project, and its checks no longer change the running app.** The dev API ran
  validation, task status (with every offline test, about two minutes on a 1,024-test project), spec verification,
  codegen and test runs on the dev server's event loop, so every other request waited, the project's own routes
  included; the Specs page started the full test run on every visit and save. These checks also reloaded the
  workflows, models and agents the dev server was serving (a workflow edited on disk went live mid-run, an invalid
  `.yml` emptied the registry, uploaded artifacts were dropped) and swapped the decision providers for offline stubs
  while tests ran. They now run in a Python process of their own: identical requests share one run, a result is reused
  until a project file changes, and a check is stopped when its caller goes or its timeout passes. Lighter reads run
  in a thread. The Specs page derives task status without tests (**Status with tests** runs them); the Workflows page and the
  spec editor show "Loading" until a file arrives instead of a false YAML error and an empty editor whose save
  overwrote the file. `tuvl dev` also reloads on `*.yml` and stops in-flight checks after 5 s on a reload.
- **A loop runs a tool call a person approved once.** The decided request stayed the newest record of its step,
  so any later attempt of the step (a retry after a model timeout, a worker restarted by a deploy, a crash) restored
  the loop from it and ran the approved call again, without a new approval: one approval, two payments. The call's
  outcome is now committed with the request, together with the call's writes, before the loop goes on, and a later
  attempt reads it back. A loop's `workflow:` tool also starts its child run under a key of the step, the tool and
  its arguments, so the same call in a later attempt (or again after a tool timeout) follows that child instead of
  starting a second one.
- **An abort always aborts.** `POST /api/runs/{id}/abort` answered `200` and could still leave the run going:
  - a steer or pause sent before a worker read the abort replaced it (the run completed, or a run that waited for a
    person was left waiting with no request anyone could decide); a pause or steer is now refused with `409` while
    an abort is pending, and the abort stays on the run until the transaction that ends it;
  - inside a loop it became the routable signal `aborted` (the run went on to that route and ended `completed`, or
    failed with `unrouted_signal`); it now ends the run `aborted` with `run_aborted`, and the reserved signal stays
    the supervisor's;
  - a run that was about to wait for a person or an approval suspended without looking, and its request could still
    be decided; the route and the suspending step now take the run's row lock, so the run is either seen waiting
    and ended, or sees the abort and does not wait;
  - child runs went on after their parent was aborted (a map step waited for every item, and a child waiting for a
    person could be decided later and run its writes); an abort now reaches every run under the run, and a child
    started after it ends before its first agent;
  - a step whose request was cancelled now ends the run `aborted` instead of waiting again.
- **`tuvl ship` passes an approved spec only when what it describes is built.** The spec gate counted a task
  marked `obsolete: true` in the task list as closed, had nothing to count when the task list was deleted, took a
  missing workflow or model as a warning, and let a spec leave approval when its `status:` line was deleted; the
  approval hash covered the body only, so the front matter's `workflow:` could send every example to another
  workflow after the approval. A task is now obsolete only when the spec no longer has what it points at (the flag
  in the file is a record); for a spec under approval a missing task list or task, an agent the spec does not name
  and (unless `--allow-incomplete`) a missing workflow or model are errors, as is a workflow no spec lists; a spec
  that was approved once (its front matter or the audit ledger says so) is a draft without its `status:` line; and
  the approval hash covers `workflow:` too.
- **`tuvl lint spec` and `tuvl verify spec` read the spec as a reviewer sees it, and compare every trigger and
  every decide rule.** Both parsers opened a code fence on any line that started with three backticks, which
  CommonMark does not do when the rest of the line holds a backtick: the lines between two such lines were on the
  rendered page and gone for check and verify (a field's `secure` flag, for one). Verify compared only the decide
  rules the spec wrote out and dropped `otherwise`, compared the HTTP trigger and `public` only when the spec named
  an HTTP trigger, and never looked at `trigger.mcp`. One fence scanner that follows CommonMark now serves both
  parsers, and a code block inside `# Data` or `# Flows` is an S001 finding; the whole rule list is compared, with
  `otherwise` as a final `when: "true"`; and an HTTP trigger, a schedule, a public trigger or an MCP export the
  spec does not declare is R001. A flow declares the MCP export with `· mcp` on its `Trigger:` line.
- **`tuvl lint project` fails on an agent file that exits, and the engine no longer loads what lint skips.**
  Lint imports every `agents/*.py` and caught `Exception` only, so a module whose top level called `sys.exit(0)`
  ended the command with status 0 and nothing printed, whatever else was wrong. Lint skipped `deploy/` (at any
  depth) and the engine's loader did not, so a workflow there was registered by `tuvl dev` and a server started on a
  checkout without ever being linted, while no image, archive or bundle held it. An agent that exits or raises
  anything on import is now a lint error, and the engine and lint walk the same files: the top-level `deploy/` is
  skipped by both, a `deploy/` folder deeper in the project is read by both.
- **What `tuvl ship` checks is what it packs.** docker reads `deploy/Dockerfile.dockerignore` instead of the root
  `.dockerignore`, which is the only one tuvl read, so with that file present V027 was green and the build context
  was the whole folder, `.env` and `specs/` included. The archive read through a symbolic link that the check judged
  by its name (`agents/settings.txt -> ../.env` shipped the secrets); a local store rooted in an allowlisted folder
  (`./storage/uploads`) shipped callers' files; `uv.lock` counted as current when `uv` was missing, failed or timed
  out; the walk left out `deploy`, `.venv`, `node_modules` and `.git` at every depth, and a pattern's `*` crossed
  `/`. Ship now refuses `deploy/Dockerfile.dockerignore`, any symbolic link in what ships (the archive never reads
  through one) and a local store root inside a packed folder; a lock nobody could check is reported as such (an
  error for the archive and the bundle); the names are skipped only at the top of the project, and patterns match
  as docker's do.
- **`tuvl ship --format bundle --json` prints only the JSON object on stdout.** The validation step's progress lines
  ("Discovering project files…", "Checking models…") and, on a failed validation, its report went to stdout ahead of
  the object, so a script that parsed stdout failed. They now go to stderr with the rest of the log. `--json` with
  `--format image`, `archive` or `both` was ignored; it is now refused with exit 2.
- **The OpenID provider's variables are known to Insight and `tuvl ship`.** `TUVL_OIDC_ISSUER`, `TUVL_OIDC_RSA_KEY`
  and the session and token lifetimes were missing from the engine's built-in variables, so the Environment page did
  not describe them, and `tuvl ship` did not list the RSA key among the secrets to provide. They are now built in,
  with `TUVL_OIDC_RSA_KEY` marked secret.
- **The webhook guide gives the retry schedule the dispatcher follows.** It listed a last wait of 6 h, but a
  notification is marked dead after its eighth attempt, so that wait was never used; the dispatcher's table no
  longer has it. The guide now gives the seven waits (10 s to 3 h, about 4 h 45 min in all), the eight attempts and
  the 30 s limit on one send beside the 10 s limit on each read.
- **A Test can no longer expect a decision `source` of `shadow`.** The decide engine journals `rule#<n>`, `model` or
  `rules`; in shadow mode the source is the rule's and the model's proposal is under a `shadow` key, so such a Test
  could never pass. It is now refused when it loads, with a message that says what to expect instead; `rules` (no rule
  matched) is now accepted. `docs/decide.md` lists the real values and the `shadow` key.
- **Insight names commands and settings that exist.** The Settings page said to restart with `tuvl run` (it runs a
  workflow; the engine restarts with `tuvl dev`, or `tuvl serve app` in production) and to fix a malformed project id
  with `tuvl project init --new-id` (it is `tuvl upgrade project --new-id`). Its Redis panel said that without Redis
  OAuth state and token revocations live in each worker's memory, so Redis was required for more than one worker;
  since 2.1 they are in Postgres, shared by every worker. The IAM page named a `tuvl_dev_mode` setting; it now says to
  start with `tuvl dev`, which sets `TUVL_DEV_MODE` and `TUVL_ALLOW_DEV_AUTH`. The `TUVL_REQUIRE_REDIS` description
  no longer speaks of per-process state.
- **A model's `bigint` field is a `BIGINT` column and a `numeric` field an exact `NUMERIC` one.** They were made as
  `integer` (a value past 2,147,483,647 failed to save) and `double precision` (`0.1` was stored as its binary
  approximation, and sums drifted). Python code that reads a `numeric` value gets a `Decimal`; the API, the OpenAPI
  schema, a workflow's context and the journal still carry it as a JSON number, as before. `tuvl generate code` types
  such a field `JsonDecimal`.
- **`tuvl lint project` reads a file with several YAML documents.** The engine loads every document of such a file,
  but lint reported it as a parse error and checked none of them. Each document is now checked as the engine reads
  it; a finding names the document (`workflows/all.yaml#2`) and gives the file's line number.
- **A federation provider's unknown `spec` fields are reported.** The engine ignored them without a word, so a
  misspelt `allowed_domain` or an old `role_mapping` looked as if it applied. The provider still loads;
  `auth.federation.unknown_fields` is logged with the field names, and `tuvl lint project` warns about them.
- **Insight's Federation form has the issuer, default role, allowed users and PKCE.** A `provider: tuvl` provider
  could not be made from the form, which had no issuer, and the other three could be set only in the YAML box. The
  issuer is shown for `tuvl`, allowed users for GitHub, and PKCE says what the provider's default is; a save the
  server would refuse (an issuer missing or not https://, allowed users for a provider other than GitHub) stops
  with the reason.

---

## [2.1.1] — 2026-11-28

**Coding agents get tuvl's knowledge and stop at the decisions that belong to a person.** Also safer dependency
minimums and fixed links on PyPI. `tuvl` and `tuvl-insight` are released together.

```bash
uv tool install "tuvl[standard]==2.1.1"           # the CLI and Insight
pip install "tuvl[standard]==2.1.1"               # or into an environment
pip install "tuvl==2.1.1"                         # the production engine only
```

**Read before upgrading from 2.1.0** (nothing in your YAML has to change):

- **`tuvl deploy` can now stop for approval.** Run by a coding agent, or by a script with no terminal and neither
  `CI=true` nor `GITHUB_ACTIONS=true`, it exits 3 until a person runs `tuvl approve deploy DIGEST`. A deploy from cron
  or from a CI system that sets neither variable is affected. A person at a terminal and GitHub Actions see no change.
- **`cryptography>=50.0.0` is required.** An environment that pins an older one has to lift the pin.
- In a project, run `tuvl update skills` to get the new skills.

### Security

- **Installs can no longer resolve to a `cryptography` or `opentelemetry-api` with a known vulnerability.** The declared
  minimums are now `cryptography>=50.0.0` (was `43.0.0`) and `opentelemetry-api>=1.45.2` (was `1.45.1`). The 2.1.0
  lockfile already used fixed versions; the old minimums still let an environment keep or pick an affected one. An
  environment that pins an older `cryptography` has to lift that pin.

### Added

- **Person-only approvals for coding agents.** tuvl tells a person from a coding agent (`tuvl.contract.presence`: the
  `TUVL_AGENT_SESSION` variable tuvl sets for the agents it launches, Claude Code's `CLAUDECODE`, and whether there is a
  terminal). `tuvl approve spec` refuses inside an agent's shell.
- **`tuvl deploy` waits for a person when an agent runs it.** A person at a terminal and CI deploy as before. Inside an
  agent's shell, or with no terminal, the deploy keeps the archive under `.tuvl/deploy/`, prints its digest and exits 3;
  a person runs `tuvl approve deploy DIGEST` (one use, 30 minutes, recorded in the audit ledger as `action.approved` /
  `action.consumed`) and the deploy of exactly that archive then goes through.
- **`tuvl upgrade self`** moves this machine's tuvl to another PyPI version (`--to`, `--pre`; `--check` changes
  nothing; only `--to` moves to an older version). It detects uv tool, pipx or a venv, shows the command and how to undo it, and a person confirms by typing
  the version. It works on a bare install, without the toolchain.
- **The tuvl agent, for every coding agent.** Two new shipped skills: `tuvl-agent` (which route a request takes, which
  skills to read, when it is done, what waits for a person) and `tuvl-install`; `AGENTS.md` gains the capability list
  and the stop rules. `tuvl init` / `tuvl update skills` also write a `GEMINI.md` that imports `AGENTS.md`, and the gates
  recognise Gemini CLI (`GEMINI_CLI`). `tuvl ship` keeps `.gemini/`, `.cursor/`, `.codex/`, `.github/skills/` and
  `GEMINI.md` out of images. See `docs/coding-agents.md`.
- **Model tiers per task.** `tuvl use agent <agent> --tier light=… --tier standard=… --tier deep=…` sets the model
  `tuvl generate code --spec` uses per task: light for `code` and `tool` steps, standard for `llm`, `human`, `map` and
  `parallel`, deep for `loop` and `decide`, one tier up after two failed attempts. `--model` still wins; each attempt
  records its model in the audit ledger.
- **The tuvl agent as a plugin for every coding agent**, published to
  [tuvl-io/tuvl-agents](https://github.com/tuvl-io/tuvl-agents) from `plugins/tuvl` on every merge to `main` and tagged with each stable release: Claude
  Code (`/plugin marketplace add tuvl-io/tuvl-agents`), Codex, GitHub Copilot CLI, Cursor, Gemini CLI and Antigravity.
  Every agent gets the `tuvl-agent` and `tuvl-install` skills; Claude Code also gets the `tuvl` agent with haiku,
  sonnet and opus helpers, a capability banner, and a guard hook that lets read-only checks through, asks before
  installs, deploys, pushes and publishing, and blocks destructive commands.

### Fixed

- **README links work on PyPI.** The README linked to the changelog, the docs, `LICENSE` and other files with relative paths, so on the PyPI page they resolved to
  `pypi.org/project/tuvl/CHANGELOG.md/` and returned 404. They are now absolute `github.com/tuvl-io/tuvl/blob/main/...` URLs.
- **`tuvl-insight` has project links on PyPI.** Its `pyproject.toml` had no `[project.urls]`, so its PyPI page showed no Homepage (`tuvl.org`), Documentation, Repository, Changelog or Issues link.

### Changed

- **The website is now tuvl.org.** The package `Homepage` on PyPI, the README links, and the website links in the files `tuvl init` writes
  (`pyproject.toml`, `README.md`) point to `https://tuvl.org`. Documentation stays at `tuvl.dev` (also mirrored at `tuvl.org/docs`). The READMEs (the PyPI pages) credit tuvl.io as the maintainer. Nothing
  changes in the engine or the CLI; `tuvl.io` keeps serving the same site, and the `tuvl.io` email addresses are unchanged.

---

## [2.1.0] — 2026-11-23

**The first stable 2.1 release: production IAM, an environment manifest, a thinner engine, `tuvl deploy`, and the security and reliability fixes of the 2.1 pre-release review.** `tuvl` and `tuvl-insight` release together as `2.1.0`.
Everything since `2.0.3` is recorded in the beta sections below (`2.1.0-beta.1` to `2.1.0-beta.6`); this section is the summary to read before upgrading, and what changed since `2.1.0b6`: approvals by scope, `PATCH /auth/admin/roles/{role_id}`, the coding-agent skills brought up to 2.1, and updated dependencies of the Insight UI and of CI.

```bash
uv tool install "tuvl[standard]"                  # the CLI and Insight
pip install "tuvl[standard]"                       # or into an environment
pip install tuvl                                   # the production engine only
```

**What 2.1 is**

- **Production IAM.** `tuvl iam` manages users, roles and scopes from inside the deployment; `kind: RoleSeed` and `TUVL_BOOTSTRAP_ADMIN_*` seed them once; roles can be disabled; the last administrator is protected; one-time set-password links; role management over HTTP in a separate `roles` group; `TUVL_SIGNING_KEY_PREVIOUS` rotates the signing key without signing anyone out. ([beta.1](#210-beta1--2026-11-10), [beta.2](#210-beta2--2026-11-11), [beta.5](#210-beta5--2026-11-14), [beta.6](#210-beta6--2026-11-17))
- **`kind: EnvConfig`.** A project declares the environment it needs; lint, `tuvl ship`, the production boot check and Insight's Settings → Environment all read it. ([beta.1](#210-beta1--2026-11-10))
- **A thinner engine.** The developer tooling moved into `tuvl-insight`; `tuvl` is the engine and the production CLI. ([beta.1](#210-beta1--2026-11-10))
- **`tuvl deploy`** deploys a project, and its web UI, to a tuvl cloud, with `--check-dns` and `--set-hostname`. ([beta.3](#210-beta3--2026-11-12), [beta.5](#210-beta5--2026-11-14))
- **Operations.** `GET /ready`, `tuvl prune runs`, `TUVL_LLM_MAX_CONNECTIONS`, `loop.tool_choice: required`, a boot log of the runs a changed workflow will fail, Google Cloud Storage with HMAC keys. ([beta.4](#210-beta4--2026-11-13), [beta.6](#210-beta6--2026-11-17))
- **Security and reliability.** Login throttling, one password rule, secure fields hidden from the API and the model unless allowed, a safer `http` tool, browser sign-in bound to its browser (PKCE), and many fixes to workers, leases, lists and writes. ([beta.6](#210-beta6--2026-11-17))

**Read before upgrading from 2.0.x** (nothing in your YAML has to change; each point is explained in its beta entry):

- **Breaking.** The REST IAM admin API (`/auth/bootstrap`, `/auth/admin/*`) is in the `iam` group, which a production server does not mount by default: use `tuvl iam`, or add `iam` to `spec.api.expose` / `TUVL_API_EXPOSE`. Tooling modules moved from `tuvl.<name>` to `tuvl_insight.<name>`. The extras `tuvl[codegen]`, `[test]`, `[tui]`, `[review]` and `[pdf]` are gone: use `tuvl[standard]`.
- **Sign-in.** Wrong passwords are slowed per login and per address (`429` with `Retry-After`); one password rule everywhere (8 to 72 bytes, `422`; a bootstrap password under 8 characters is refused); emails are case-insensitive; a browser sign-in through a provider must finish in the browser that started it.
- **The API.** A JSON body over 1 MiB is `413`; a protected trigger answers `401` before it reads the body; an anonymous caller of a public trigger gets the kind of error and the run id, no message and no `status_url`; `runs:read` reads any run of its tenant.
- **Data.** Fields marked `secure: true` are left out of CRUD responses unless the token has `<model>:read_secure` (or `iam:admin`) and are masked in prompts and tool results; `PATCH` with `null` clears a field; lists have a stable order; a refused write is `409` or `422`.
- **The `http` tool.** `${VAR}` is read from the workflow's own text only; a host that arrives through `{{ }}` must be public (`allow_private: true` allows an inside one); a response is read up to 10 MiB.
- **Operations.** `GET /ready` is the readiness probe (the Helm chart uses it); several `tuvl_system_*` tables and four run indexes are created at the next boot (the indexes are built concurrently); a run waiting while its workflow changes still fails with `workflow_changed`, and boot now logs how many.

In a project created by `tuvl init` on a beta, change the `dev` group to `tuvl[standard]>=2.1.0` (the separate `tuvl-insight` pin is no longer needed) and run `uv lock --upgrade`. The Microsoft sign-in change (the email now comes from `userinfo`) has been tested against a stub provider, not yet a live tenant.

### Added

- **`required_scope` on `human` agents and loop tool `approval` rules.** Approval steps can now gate decisions by token scope (`required_scope`) as well as or instead of IAM role name (`required_group`), so custom roles created at runtime and granted that scope can decide approval steps without holding the built-in role name. The no-self-approval rule and `iam:admin` bypass apply identically; `tuvl_system_approvals.required_scope` is added automatically on existing databases at boot, and `required_scope` is omitted from the workflow dump when unset so existing workflow hashes are unchanged.
- **`PATCH /auth/admin/roles/{role_id}`** (`iam` API group, `iam:admin`) updates an existing role's `description` (passing `null` clears it; omitting it leaves it unchanged) and/or `is_active` flag (disabling an active role ends its members' sessions and is refused when it would leave no active administrator).

### Fixed

- **The coding-agent skills describe 2.1.** `ui-auth` read the OAuth sign-in token from the query string; since 2.1 it is in the URL
  fragment, so it now uses `readOAuthToken({ clear: true })`, and it covers set-password links and the `429` / `422` sign-in answers.
  `agent-human`, `agent-loop` and `ui-approve` know `required_scope`; `tuvl-data` knows `<model>:read_secure`; `tuvl-ship` covers
  production IAM (`tuvl iam`, `RoleSeed`, `TUVL_BOOTSTRAP_ADMIN_*`, the `iam` API group), `kind: EnvConfig` and the `/health` and
  `/ready` probes; `AGENTS.md` lists the `parallel` engine. Run `tuvl update skills` in an existing project.

---

## [2.1.0-beta.6] — 2026-11-17

**Security and reliability fixes from the 2.1 pre-release review.** `tuvl` and `tuvl-insight` release together as `2.1.0b6`.
This is a beta and the release candidate for 2.1.0: only fixes follow. Install it by pinning both packages, **without** `--prerelease allow`:

```bash
uv tool install "tuvl==2.1.0b6" --with "tuvl-insight==2.1.0b6"      # the CLI and Insight
pip install "tuvl==2.1.0b6" "tuvl-insight==2.1.0b6"                  # or into an environment
pip install "tuvl==2.1.0b6"                                          # the production engine only
```

**Read before upgrading** (each point is explained in its entry below):

- **Sign-in.** Wrong passwords are slowed per login and per address (`429` with `Retry-After`); one password rule everywhere (8 to 72 bytes, `422`);
  emails are case-insensitive; a browser sign-in through a provider must finish in the browser that started it (a cookie, and PKCE for Google and Microsoft).
- **The API.** A JSON body over 1 MiB is `413`; a protected trigger answers `401` before it reads the body; an anonymous caller of a public trigger gets
  the kind of error and the run id, no message, and no `status_url`; `runs:read` reads any run of its tenant.
- **Data.** Fields marked `secure: true` are left out of CRUD responses unless the token has `<model>:read_secure` (or `iam:admin`) and are masked in prompts
  and tool results; `PATCH` with `null` clears a field; lists have a stable order; a refused write is `409` or `422`.
- **The `http` tool.** `${VAR}` is read from the workflow's own text only; a host that arrives through `{{ }}` must be public (`allow_private: true` allows an inside one); a response is read up to 10 MiB.
- **Operations.** `GET /ready` is the readiness probe (the Helm chart uses it); logout, refresh and session end work without Redis; four tables
  (`tuvl_system_iam_login_attempts`, `_iam_revoked_tokens`, `_iam_session_ends`, `_oauth_states`) and four run indexes (built concurrently) are created at the next boot.
  A run waiting while its workflow changes still fails with `workflow_changed`; boot now logs how many.

Upgrading from 2.1.0b5 or 2.0.x: nothing in your YAML changes, and a run that waits on a person resumes (the fingerprint of a workflow is unchanged; checked
with databases made by 2.0.3 and 2.1.0b5). In a project created by `tuvl init`, change the `tuvl-insight` pin in the `dev` group to `>=2.1.0b6` and run
`uv lock --upgrade`. The Microsoft sign-in change (the email now comes from `userinfo`) has been tested against a stub provider, not yet a live tenant.

### Added

- **`TUVL_SIGNING_KEY_PREVIOUS`: rotate the signing key without signing everyone out.** One or more retired private keys verify the tokens already issued and are published at `/auth/jwks.json` (the token header's `kid` picks the key); only the current key signs. The three-step runbook for a rolling deploy is in `docs/auth.md`. Changing `TUVL_SIGNING_KEY` alone still invalidates every outstanding token.
- **`GET /ready`**, the readiness probe: `503` before the runtime has started, while the primary database does not answer, and during shutdown. `/health` now fails (`503`) when the worker's poll loop is gone or has made no attempt for `TUVL_WORKER_STALL_SECONDS` (300). The Helm chart's `readinessProbe` uses `/ready`; the `livenessProbe` stays on `/health`.
- **Boot says how many unfinished runs a changed workflow will fail.** A run records a hash of its workflow; after a deploy that changes it, runs still queued, paused or waiting for a person fail with `workflow_changed` when claimed. The runtime now logs `runtime.runs.will_fail` per workflow with the count at boot, and `docs/runtime.md` has a runbook ("Deploying a changed workflow"). The behaviour itself is unchanged.
- **`TUVL_LLM_MAX_CONNECTIONS`** caps the connections the model client opens (calls past the cap wait). Unset keeps today's behaviour: no cap.
- **`tuvl prune runs --older-than 30d`** removes runs that have ended (`completed`, `failed`, `aborted`, `compensated`) before the cutoff together with their journal, checkpoints, approvals, webhook deliveries and drafts, in batches that each commit (`--status`, `--dry-run`, `--batch`). Nothing removed finished runs, so the tables and the upload stores only grew. A run that is queued, running, waiting or paused is never removed; `--with-uploads` also deletes the files the run's trigger stored (a run whose file cannot be deleted right now is kept for the next time). `TUVL_RUN_RETENTION_DAYS` (default 0: off) runs the database part from the worker's sweep.
- **`loop.tool_choice: required`** holds every model turn of a loop to a tool call (one of its tools, or `finish`), for models that tend to answer in text. `auto`, the default, leaves it to the model as before. A provider that does not accept `required` fails the agent with `llm_error`; the choice is not dropped. The default stays out of the workflow hash, so a run waiting on a loop workflow is not failed as changed when the engine is upgraded.

### Changed

- **`GET /auth/admin/users` and `/auth/admin/roles` take `limit` and `offset`, and each answers with a fixed number of queries.** They ran one query per row; the lists are now ordered (users by email, roles by name) and the role names or scopes come back in a second query. Without `limit` they return everything, as before.
- **Federated login and federation-provider admin moved out of `tuvl.core.auth.router`** into `tuvl.core.auth.federation` (`router` in the `auth` API group, `admin_router` in `iam`). Routes, responses and behaviour are unchanged; only code that imported `oauth_start`, `_provider_config` or the federation admin functions from the router module needs the new path.
- **Logout, refresh and session end work without Redis.** They were kept in Redis or, when there was none, in the memory of one process, so a logout reached one worker only and a session ended with `tuvl iam` (a process of its own) never reached the server at all: it did not even call Redis. With no Redis datasource they are now kept in Postgres (new tables `tuvl_system_iam_session_ends` and `tuvl_system_iam_revoked_tokens`, created at boot), written in the transaction of the change that caused them; with a Redis datasource they stay in Redis, now one round trip per check, and `tuvl iam` uses it too. A worker caches its Postgres answer for `TUVL_SESSION_CACHE_SECONDS` (5), so a change made elsewhere is seen within that time. A revocation of a token with no expiry no longer lapses after a day. When the store cannot be reached a token is refused (`503`), never let in. Boot logs an error in production when `TUVL_TOKEN_TTL_SECONDS=0`.
- **The docs say what row-level security covers.** `tuvl generate rls` writes a policy for the model tables and the vector-store and artifact tables; the run tables (runs, journal, checkpoints, approvals, webhook deliveries, drafts) are isolated by the application's tenant checks only. A database policy for them needs the worker's housekeeping to bind a tenant or a role of its own, and is not part of 2.1.0.
- **A loop's repair turn asks for `finish` by name.** After a turn with no tool call, or a `finish` that does not fit the outputs, the one repair turn sends the named function as `tool_choice` instead of `auto`, so a model that ended with text has to return its result (reported in #68). A provider that refuses a named choice is asked again with the loop's own, and the `llm_turn` event says so. `tuvl.llm` accepts a named `tool_choice` and maps it and `required` for Anthropic (`tool` and `any`), which sent `auto` whatever it was given.
- **The `llm_turn` event of a loop records `tool_choice`, `text_chars` and `finish_reason`,** so a reply cut off by a token limit can be told from a model that chose to answer in text.

### Fixed

- **A browser on another origin can read how long to wait after a throttled sign-in.** `POST /auth/token` answers `429` with `Retry-After`, but the CORS headers exposed only `X-Tuvl-Run-Id`, so a page could not read it. `Retry-After` is exposed too. The `/auth/logout` and `/auth/refresh` descriptions, a setting comment and the runtime docs no longer say revocation needs Redis, and the journal event list in `docs/runtime.md` names `supervisor`.
- **A run that is compensating keeps its lease, and one whose worker is lost half way is finished, not stranded.** Compensation set the run to `compensating`, but heartbeat, claim and release only knew `running`: the heartbeat stopped at once (the lease ran out during a slow compensator), a worker lost half way left the run `compensating` for good, and a run flipped back to `running` between compensators could be taken over and its agents, failed one included, run again. `compensating` is now a leased status; the run's error (or the end that rolls back) is recorded when compensation begins, and the worker that takes the run over continues from there, running only the compensators that had not completed.
- **A worker survives a failing database call.** One failing claim, sweep or heartbeat used to end the poll loop or the heartbeat for good while `/health` went on answering. Each is now logged and retried, a failing sweep no longer blocks the claim, and a failed heartbeat is retried sooner than the lease runs out.
- **A step whose run moved to another worker is cancelled.** It used to carry on, repeating its outside effects. The same happens when a whole lease passes without a good heartbeat.
- **A schedule that cannot advance no longer stops the scheduler.** It is dropped with an error log and the other schedules go on.
- **`PATCH /models/{model}/{id}` can set a field to `null`.** `{"note": null}` was dropped like a field left out, so a nullable field could never be cleared. It now is; a field the body leaves out is still untouched, and `null` on a required field is `422`. **Behaviour change:** a client that sends `null` to mean "no change" now clears the field.
- **A list of records pages in a stable order** (by primary key), so `offset` no longer repeats or skips rows.
- **A write the database refuses answers `409` or `422`, not `500`.** A duplicate value on create or update, or deleting a record another refers to, is `409`; a missing required field is `422`. The answer says which constraint, not which values.
- **`tuvl generate rls` applies on a 2.x database.** It listed `tuvl_system_workflow_instances`, a table that no longer exists, so the generated SQL failed. A test now keeps the hand-listed system tables real.
- **A database role that ignores row-level security is reported.** A superuser, or a role with `BYPASSRLS`, skips every policy. In multi-tenant mode boot logs `rls.role_bypasses` as an error, and `tuvl verify rls` exits 1.
- **A role name or scope a token cannot carry is refused where it is written.** `orders:*` or a role name with a space was stored, and then every sign-in, refresh and federated login of a member failed with a 500 from the token minter. The API and `tuvl iam` answer `422`, a `RoleSeed` with one is invalid, and one already stored is left out of that user's token and logged (`auth.token.invalid_entry_skipped`) instead of blocking the login.
- **Emails are one identity whatever their case.** `Ann@X.com` and `ann@x.com` were two users, and a federated sign-in could miss its existing account. Emails are stored trimmed and lower case, compared case-insensitively, and guarded by a unique index on `lower(email)` built at boot; users stored earlier that differ only by case are logged (`iam.email.duplicates`) and the index waits for them to be merged.
- **Assigning a role twice at once no longer returns a 500.** A second request that lost the race on the assignment's key now sees the assignment and succeeds.
- **The `http` tool keeps a query string written in `url`.** httpx replaced it whenever `query:` was given, even empty, so `url: https://x/y?a=1` was sent without `?a=1` and the journal still showed it.
- **Sign-in state is shared by every worker.** The OAuth state and device handles lived in a dict of one process (and grew without bound), so a callback that reached another replica always failed. They are kept in Redis when a datasource is deployed and otherwise in `tuvl_system_oauth_states`, single-use and expiring, created at boot.
- **Microsoft sign-in gets an email.** The built-in `userinfo_url` was Graph's `/v1.0/me`, which has no `email`, so every Microsoft login ended in "Provider did not supply an email". It is now the OIDC endpoint, and an older file pointing at `/me` falls back to `mail`, then `userPrincipalName`.
- **A GitHub provider with another name finds the private email too** (the `/user/emails` lookup was keyed on the name being `github`, not on `provider: github`).
- **The federation admin API checks what it writes, and a masked secret stays the stored one.** A `PUT` of what a `GET` returned replaced the real `client_secret` with `***`. A body is now validated (`400` with the problem, nothing written), `***` keeps the stored secret, and `allowed_users` on a non-GitHub provider (which refused everyone) is refused at load and on save. Federation logs carry the user id instead of the email.
- **The queue and the run lists have indexes.** A claim sorted every queued run each second per worker, `GET /api/runs` sorted the whole table, and each scheduled fire scanned all runs of its workflow. Four indexes are built at boot (concurrently on an existing table, and declared on the model): queued runs by age, runs by principal and by time, and a unique one on `(workflow, trigger)` for scheduled fires, which makes a fire one run by constraint (a process that loses the race is told it was already fired; the count check stays as a fallback). The claim takes expired leases first and then queued runs from the index.
- **Waiting for a run no longer polls tightly.** A request waiting for a run another worker took asked every 20 ms, a parent following a child every 250 ms, an MCP call every 250 ms, each in a new session. They are woken by the commit when it happens in the same process and otherwise poll at 20 ms doubling to once a second. Housekeeping sweeps run every 15 seconds instead of before every claim.
- **Replicas can boot together on one database.** `create_all` checked and then created, so two replicas starting on an empty database could both try and one failed with "already exists". The schema is now made under one advisory lock (tried a few times a second, never waited on), and an up-to-date database gets no `ALTER TABLE` at all: a column or index is added only when the catalog shows it missing, where each replica used to take a brief exclusive lock on every boot.
- **A datasource without a read replica holds one connection pool, not two.** A read-only engine to the same server was always built, doubling the connections each process held. Without `ro_host` reads share the read-write pool. The unused `db_pool_min`, `db_pool_max` and `db_echo` settings are gone.
- **An unreachable database no longer signals the parent process in production.** Startup sent `SIGTERM` to its parent whenever that was not PID 1, which kills a supervisor or a test runner. Only `tuvl dev` (whose reloader would otherwise idle) does that now; in production startup raises and the server exits non-zero.
- **Two workflows on one `method path` stop a production boot** (they were skipped with an error log and the boot went on, so one of them was silently not served). Development still skips and logs.
- **A field is secure for the model that declares it.** The registry was a set of field names, so an unrelated model's field with the same name was hidden too; the CRUD API now uses a model-to-fields registry (`SECURE_BY_MODEL`). Journal, prompt and tool masking, which see data with no model attached, still work by name.
- **`?include=` returns the records it embeds, and needs read access to the related model.** The relations were loaded and then dropped, because the read endpoints answered with the plain read schema; a model with relations now answers with its expanded schema (the relation fields are optional, present only when asked for). Because it now returns what it loads, an include is refused (`403`) unless the caller may read the related model (its read scope, and its read groups if it pins any).
- **`runs:read` reads any run, as documented.** `docs/webhooks.md` told a notification's receiver that a service token with `runs:read` can pull the run it names, but a run was readable only by the principal who started it or `iam:admin`, so the receiver got 404 and the scope granted nothing. A token with `runs:read` now reads and lists every run of its tenant (the tenant check is unchanged); without it a caller still sees only its own runs. **Behaviour change:** holders of `runs:read` (for example a manager who also decides approvals) can now read other people's runs, including their input and output.
- **A run waiting on a workflow with an `http` tool survives the upgrade.** `allow_private` (added with the `http` tool guard) was part of every `http` tool in the workflow's fingerprint, so the fingerprint of every workflow with an `http` tool changed and a run waiting on one failed with `workflow_changed` after the deployment was upgraded from 2.0.x or 2.1.0b5. The field is now left out while it is `false`. The fingerprints of the workflows in the examples match what 2.0.3 computes, and a test keeps them from drifting.

### Security

- **Password guesses are slowed.** `POST /auth/token` allowed unlimited attempts per account and per address. After 5 wrong passwords a login now waits 2, 4, 8 ... seconds (up to 15 minutes), answering `429` with `Retry-After`, and an unknown login waits exactly like a known one so the answer reveals nothing. One address may make `TUVL_LOGIN_IP_FAILURES` (30, `0` = off) failures in 15 minutes. `tuvl iam users unlock <email>` releases a login early; `reset-admin` clears the wait of the account it recovers. Creates `tuvl_system_iam_login_attempts` at boot. **Behaviour change:** a client that retries a wrong password in a loop now gets `429`.
- **One password rule on every path.** 8 characters at least and 72 bytes at most applied only to set-password links; admin-created users, the bootstrap administrator, `reset-admin` and the seeded `TUVL_BOOTSTRAP_ADMIN_PASSWORD` accepted a one-character password, and a longer one was cut at 72 bytes by bcrypt. They all use `iam_service.validate_password` now (`422` over REST, a clear message from `tuvl iam`; a too-short bootstrap password fails the first boot naming the variable). **Behaviour change:** a bootstrap or seeded password under 8 characters is refused.
- **The first administrator is created under the seed's advisory lock.** Two `POST /auth/bootstrap` calls, or one and a booting replica, each saw an empty table and made an administrator (or crashed on the unique role name). One wins; the others get `409`.
- **A database error on user creation is logged as its first line**, without the traceback: the driver's message and the statement's parameters can carry the failing row, password hash included.
- **The `http` tool reads `${VAR}` only from the workflow's own text.** A `${VAR}` in a tool's `url` or `headers` used to be expanded after `{{ }}` input was rendered into it, so a value that arrived as input was read as an environment reference. The environment is now read first and input rendered second, the order `code.with` already used. The `tool_call` journal event and the error messages show the URL with `${VAR}` as written, never the value.
- **`--auto-login` gives the dev key only to a browser on the machine that runs `tuvl dev`.** Insight's index page embedded the key for every request. It now does so only for a loopback client addressed as `localhost` or a loopback address; a browser on another machine, or a page that reaches the server through a DNS name, pastes the key.
- **`--allow-host` (`TUVL_ALLOWED_HOSTS`) applies to every route of the dev server.** It guarded only `/dev/*`.
- **`TUVL_ENV` is read case-insensitively everywhere.** `TUVL_ENV=Production` was treated as not production in some places (development documents loaded, boot checks only warned, `tuvl iam export` asked for no login). One `settings.is_production` now decides, and an unknown value is logged at boot.
- **A protected trigger asks who you are before it reads the body,** so a bad body from an anonymous caller is `401`, not `400`, and nothing of it is parsed. A JSON body over `TUVL_MAX_BODY_BYTES` (1 MiB; `0` turns it off) is refused with `413`, by its `Content-Length` or, for a chunked body, by the bytes received; multipart uploads keep their own limit.
- **An anonymous caller of a public trigger is told the kind of error, not its text.** A failed run answered with the whole `error` (an exception message can name tables, hosts and values). A caller with a token still gets it (it is their run), an anonymous one gets `{"error_type": …}` in production, and the text stays in the journal. `TUVL_EXPOSE_ERRORS` overrides; dev mode shows it. **Behaviour change** for a client that shows `error.message` from a public trigger.
- **The `202` of an anonymous run has no `status_url` or `events_url`,** which nobody could read.
- **The `http` tool does not reach a host a caller chose that is inside, and never the cloud-metadata address.** A host that arrives through `{{ }}` must now resolve to a public address, and the request goes to the address that was checked (`allow_private: true` admits inside ones for that host). A host written in the `url` is trusted, so calls to in-cluster services keep working, except that `169.254.169.254` and its kin are refused (`destination_refused`); webhooks with `allow_private` refuse them too. Its response is read up to `TUVL_HTTP_TOOL_MAX_BYTES` (10 MiB); a larger one ends the step with `too_large`.
- **A run's error text carries the constraint, not the row.** Database engines hide statement parameters, and a database error recorded for a step keeps the driver's first line (`duplicate key value violates unique constraint "…"`) without the statement, its parameters or the `DETAIL` values.
- **A browser sign-in through a provider must finish in the browser that started it.** The OAuth `state` was not tied to a browser, so a link someone else started could be completed in a victim's browser, signing the victim in as the attacker. `start` now sets a short-lived `HttpOnly`, `SameSite=Lax` cookie (`Secure` over https) holding a hash of the state, and the callback refuses a missing or different one. `TUVL_OAUTH_STATE_COOKIE=false` turns it off for a client that cannot keep cookies. **Behaviour change:** a callback without the cookie is `400`.
- **PKCE (S256) on the authorization-code flow** for Google and Microsoft by default; GitHub with `pkce: true` in its federation file.
- **`secure: true` fields are left out of CRUD responses unless the caller may read them.** The API returned every field to anyone with `<model>:read`, in the record, in the response to a write (a `PATCH` handed back values the writer never supplied) and in the records an `?include=` embeds. A secure field now appears only for a token holding `<model>:read_secure` (for the model that declares it) or `iam:admin`; the field is optional in the read schema, and the scope is listed by `tuvl iam check`. **Behaviour change:** a client that read a secure field with `<model>:read` alone stops receiving it until it is granted `<model>:read_secure`.
- **A prompt and a loop's tool results are masked at run time unless `policy.allow_secure_to_llm` is set.** Keeping secure values away from a model was a lint rule that saw only direct inputs typed as a model; a `json` input, a nested object or a row a tool returned reached the model in clear. The prompt (template and input block) and every tool observation now show `*****` for a secure field's name. Run input and checkpoints keep real values (they are the resume state).

---

## [2.1.0-beta.5] — 2026-11-14

**Set-password links, `${VAR}` in a code agent's `with:`, and `tuvl deploy` for the web UI.** `tuvl` and `tuvl-insight` release together as `2.1.0b5`.
This is a beta. Install it by pinning both packages, **without** `--prerelease allow`:

```bash
uv tool install "tuvl==2.1.0b5" --with "tuvl-insight==2.1.0b5"      # the CLI and Insight
pip install "tuvl==2.1.0b5" "tuvl-insight==2.1.0b5"                  # or into an environment
pip install "tuvl==2.1.0b5"                                          # the production engine only
```

Upgrading from 2.1.0b4: nothing in your YAML changes. In a project created by `tuvl init`, change the `tuvl-insight` pin in the `dev` group to
`>=2.1.0b5` and run `uv lock --upgrade`. The new `tuvl_system_iam_password_tokens` table is created at the next boot; no migration is needed.

### Added

- **One-time set-password links.** `POST /auth/admin/users/{id}/invite` (`iam:admin`) returns a token that lets the user set their own password through the public `POST /auth/password/set`: the token is stored only as a hash, works once, expires (72 hours by default, up to 30 days), a new one replaces the old, and setting a password ends the user's open sessions. A user created with no password can sign in only this way. New table `tuvl_system_iam_password_tokens` (created at boot). In production, where the `iam` group is not mounted, `tuvl iam users create <email> --no-password` and `tuvl iam users invite <email> --url 'https://app/#/set-password?token={token}'` do the same from inside the deployment and print the link for you to send.
- **A code agent's `with:` reads the environment.** `with: { key: "${CRM_KEY}", base: "${CRM_URL:https://crm.example.com}" }` reaches the function as `ctx.params`, so credentials and endpoints no longer need an `os.environ` read (which `tuvl review code` refuses, C004). The references are expanded in the document's text before the `{{ }}` templates are rendered, so data can never be read as a variable.
- **`tuvl deploy` deploys the web UI, and the backend is served as `api.<name>`.** A project's UI (a folder of static files with an `index.html`, by default `ui/`) is packed and deployed after the backend with `--ui FOLDER` (`--no-ui` skips it, `--ui-only` deploys just the UI of a running project). The UI is served on `<name>` and the backend on `api.<name>`; the UI's own address also hands `/api`, `/auth`, `/models` and `/health` to the backend, so a UI that calls its own origin needs no cross-origin setup. The folder is packed without hidden files, `serve.py`, `tests`, `specs`, `node_modules` and links, the same files give the same bytes, and the cloud checks the archive again. The deploy result prints both addresses. Needs a cloud with web UI support.

---

## [2.1.0-beta.4] — 2026-11-13

**Google Cloud Storage works with HMAC keys.** `tuvl` and `tuvl-insight` release together as `2.1.0b4`.
This is a beta. Install it by pinning both packages, **without** `--prerelease allow`:

```bash
uv tool install "tuvl==2.1.0b4" --with "tuvl-insight==2.1.0b4"      # the CLI and Insight
pip install "tuvl==2.1.0b4" "tuvl-insight==2.1.0b4"                  # or into an environment
pip install "tuvl==2.1.0b4"                                          # the production engine only
```

Upgrading from 2.1.0b3: nothing in your YAML changes. In a project created by `tuvl init`, change the `tuvl-insight` pin in the `dev` group to
`>=2.1.0b4` and run `uv lock --upgrade`. A `kind: Storage` store with `provider: gcs` and an `access_key`/`secret_key` pair, which could not write
before, now can.

### Fixed

- **Google Cloud Storage with an HMAC key can write.** The S3 backend sent Google's create-only header (`x-goog-if-generation-match`) next to the
  Amazon-style headers HMAC requests were signed with, and Google refuses a request that mixes them, so every first write failed with
  `400 ExcessHeaderValues`. HMAC requests to Google are now signed with Google's own scheme (`GOOG4-HMAC-SHA256`), carry `x-goog-*` headers only,
  and presigned URLs use `X-Goog-*` query names. A second write of the same key is refused with `Conflict` as on every other provider.
  Checked against a real bucket: create-only write, metadata, get, list, copy, presigned GET and PUT.

### Changed

- Storage request names and signing labels are now in one place, `tuvl.storage.dialects` (Amazon, Google, Azure). `S3Backend` takes a `dialect`
  (default Amazon), so S3-compatible services keep working unchanged and a service with different names is one entry.

---

## [2.1.0-beta.3] — 2026-11-12

**`tuvl deploy` deploys to a tuvl cloud.** `tuvl` and `tuvl-insight` release together as `2.1.0b3`.
This is a beta. Install it by pinning both packages, **without** `--prerelease allow`:

```bash
uv tool install "tuvl==2.1.0b3" --with "tuvl-insight==2.1.0b3"      # the CLI and Insight
pip install "tuvl==2.1.0b3" "tuvl-insight==2.1.0b3"                  # or into an environment
pip install "tuvl==2.1.0b3"                                          # the production engine only
```

Upgrading from 2.1.0b2: nothing in your YAML changes. In a project created by `tuvl init`, change the `tuvl-insight` pin in the `dev` group to
`>=2.1.0b3` and run `uv lock --upgrade`.

### Added

- **`tuvl deploy` deploys to a tuvl cloud.** Until now the command only announced that hosting was coming. It packages the project with
  `tuvl ship --format archive` (or takes `--archive`), uploads it with a **client token**, follows the upload, build and deploy, and prints the address.
  The token comes from `TUVL_CLIENT_TOKEN`, standard input (`--token-stdin`) or a saved login (`tuvl deploy --login`, `--logout`); it is never an
  argument, never printed, and sent only over https (plain http only to `localhost`). The cloud is `https://cloud.tuvl.io` unless `--url` or
  `TUVL_CLOUD_URL` says otherwise. A project name nobody owns is claimed by deploying it; one owned by another customer is refused as "not available"
  without saying whether it exists; a wallet that cannot pay the plan (`--plan hobby|standard`) stops the deployment before anything is built.
- **`tuvl deploy --admin-email EMAIL` creates an administrator in a new app.** The password is made on your machine, sealed so only the cloud can read it,
  and shown once at the end (`--no-admin` skips it).
- **`tuvl deploy --check-dns [--hostname NAME] [--project P]`** deploys nothing. It says whether a name is available, already this project's, taken
  (used by another project, not saying which), outside the cloud's base domain or invalid, and for a usable name whether DNS resolves it to the cloud
  (`ok`, `missing`, `wrong`). A taken or unusable name exits 1; a record that does not resolve yet is only a warning.
- **`tuvl deploy --set-hostname NAME`** serves the deployed app under a new name without packaging or uploading anything: the app restarts on its
  running release behind the new name, the old name stops working, the database is untouched, and it costs no credits. It is refused before anything
  restarts when the name is taken, already this project's or outside the base domain, or when the project is not yours, not running, or stopped for an
  unpaid plan. A deploy to a name another project already serves is refused before the upload.

### Changed

- The `tuvl` help screen no longer lists `deploy` as "coming soon", and the `tuvl-ship` agent skill, the CLI reference and `docs/cli.md` describe
  the working command.
- Needs a tuvl cloud with the client gateway (such as cloud.tuvl.io). A cloud's operator makes client tokens in its console.
  Custom domains of your own (`app.acme.com`) are not supported yet.

---

## [2.1.0-beta.2] — 2026-11-11

**Role management over HTTP, open registration in the Nest, and a safer beta install.** `tuvl` and `tuvl-insight` release together as `2.1.0b2`.
This is a beta. Install it by pinning both packages, **without** `--prerelease allow`:

```bash
uv tool install "tuvl==2.1.0b2" --with "tuvl-insight==2.1.0b2"      # the CLI and Insight
pip install "tuvl==2.1.0b2" "tuvl-insight==2.1.0b2"                  # or into an environment
pip install "tuvl==2.1.0b2"                                          # the production engine only
```

`--prerelease allow` lets *every* dependency go to a pre-release. With 2.1.0b1 it resolved `httpx 1.0.dev6` (no `httpx.Limits`), `protobuf 7.37.0rc1`
and `wrapt 2.6.0.dev1`, and the engine failed to start (`AttributeError: module 'httpx' has no attribute 'Limits'`). Pinning the two tuvl packages
asks for pre-releases of those two only.

Upgrading from 2.1.0b1: nothing in your YAML changes. If you run a project created by `tuvl init` on b1, delete the line `prerelease = "allow"`
from its `[tool.uv]` table, add `"tuvl-insight>=2.1.0b2"` to the `dev` dependency group, and run `uv lock --upgrade`. Registering a project in the
Nest needs this release (the old device-login flow is gone).

### Fixed

- **The engine failed to start when a pre-release `httpx` was installed.** `httpx` is now capped below 1.0 (`httpx>=0.27.0,<1`).
- **`tuvl init` no longer writes `prerelease = "allow"`.** A new project pinned to a pre-release tuvl now carries `tuvl>=<version>` and, in the `dev`
  group, `tuvl[standard]>=<version>` plus `tuvl-insight>=<version>`: uv then allows pre-releases of those two packages only, and everything else
  resolves to its stable release.
- **Insight: the collapsed menu could not be expanded on a short window.** The icon rail kept its expand button below the icons, so in any window shorter than the rail (about 900 px, a typical laptop browser) the button was off screen, and the pages at the bottom (IAM, Federation, API Docs, Settings) were unreachable. The button now sits under the logo, the icons scroll, and the app height follows the visible viewport (`100dvh`), so a browser toolbar no longer covers the bottom of the page.

### Changed

- **Listing a project in the Nest is open and checked by a git tag, not by GitHub sign-in.** `tuvl register project` (and Insight → Settings → Project →
  Register) needs no account. It registers, then, after a prompt, pushes a one-time tag to the project's git remote with your own credentials and removes it
  again. The Nest answers with a label: **Verified** (it saw the tag on a public repository), **Push confirmed** (this tool pushed, the Nest could not see it:
  a private repository) or **Listed** (self-declared). The first registration returns an entry secret, kept in `~/.config/tuvl/nest.json` (`TUVL_NEST_ENTRY_SECRET`
  for CI), that authorises later updates. `--no-verify` lists without the push, `--remote` and `--keep-tag` adjust it. The device-login dev routes
  (`/dev/project/register/poll`) are gone. Developer toolchain only: nothing of it is in a production install. Needs the matching Nest (tuvl-io/hub).
- Insight → Settings → API Access lists the `roles` group.

### Added

- **Role management over HTTP: the `roles` API group.** List roles, find users, add or remove a member, disable or enable a role, from your own
  screen. It is a separate group from `iam`, **not mounted in production** until `roles` is in `spec.api.expose` / `TUVL_API_EXPOSE`, and needs the
  new scope `roles:manage` (`iam:admin` also passes). Creating roles, changing what a role grants, creating users and federation stay
  development-time (`RoleSeed`, `tuvl iam`) and have no route. A caller without `iam:admin` can only change roles within their own scopes, and never a role
  carrying `iam:admin` or `roles:manage`. See [auth](docs/auth.md#role-management-from-your-own-screen-roles).

---

## [2.1.0-beta.1] — 2026-11-10

**Production IAM, an environment manifest, and a thinner engine.** `tuvl` and `tuvl-insight` release together as `2.1.0b1`. This is a
beta: install it with `uv tool install --prerelease allow "tuvl[standard]"` (or pin `tuvl[standard]==2.1.0b1`).

Upgrading from 2.0.x: nothing in your YAML or in the CLI changes. Check the three items under *Breaking* below if you run a production
server that calls the REST IAM admin API, import tuvl's Python modules, or install `tuvl[codegen]`, `[test]`, `[tui]`, `[review]` or `[pdf]`.

### Added

- **`tuvl iam`**: manage users, roles and scopes from inside the deployment (`kubectl exec -it deploy/<app> -- tuvl iam roles list`).
  The administrator signs in, and the command works on the database directly. Roles: list, create, delete, enable, disable, grant,
  revoke, add-user, remove-user. Users: list, create, enable, disable. Also `scopes list`, `check` (is every scope the project
  enforces granted by an active role?), `reset-admin` (break-glass) and `export` (developer toolchain: live roles to a `RoleSeed`).
  See [Production IAM](docs/auth.md#production-iam).
- **`kind: RoleSeed`** and **`TUVL_BOOTSTRAP_ADMIN_EMAIL` / `_PASSWORD` / `_PASSWORD_FILE`**: roles and the first administrator are created on
  the first boot of an empty database, once in its life (an `iam_seeded` marker in `tuvl_system_registry`), under an advisory lock.
  A database that already holds a user or a role is never touched.
- **Roles can be disabled.** A disabled role keeps its members and scopes but grants no scopes and adds no group to a token. Existing
  databases get the `is_active` column on boot.
- **The last administrator is protected.** A change that would leave no active administrator is refused, for the REST API as well as the CLI.
- **`kind: EnvConfig`**: a project declares its environment variables with a description, `secret`, `required` and `default`. `tuvl lint project`
  checks it (V045-V047), `tuvl ship` writes the Secret list, the chart `env:` values and `.env.example` from it, a production server refuses to
  start without a required variable, and `tuvl check system` reports one that is missing. See [environment](docs/environment.md).
- **Insight: Settings → Environment** lists the engine's, the project's and the referenced variables, saves values to `.env` (a secret's is
  write-only), and declares undeclared ones.

### Changed

- **The developer tooling moves into the `tuvl-insight` package.** `tuvl` is now the engine and the production CLI
  (160 modules instead of 264): it parses the YAML, talks to the database and serves the API. Everything that exists to
  *develop* a project is in `tuvl-insight`: the lint engine (`tuvl lint project`), spec and task tooling, code
  generation, `tuvl init` / `dev` / `ship`, the terminal UI, the offline test runner, the file-based dev API and Insight.
  It is still one `tuvl` command: on a bare install the toolchain commands answer with how to install them, and
  `tuvl[standard]` installs everything as before. See [Core and Insight](docs/core-and-insight.md).
- `tuvl` and `tuvl-insight` are released in lockstep and pin each other with `==`.
- `tuvl replay runs` is a toolchain command (it runs `tuvl.testing`); `tuvl pin run` stays in the production CLI.
- The engine no longer loads the lint engine: `import tuvl.runtime.runner` used to pull in all of `tuvl.validate`.

### Breaking

- **The REST IAM admin API is off in production by default.** `/auth/bootstrap` and `/auth/admin/*` move to a new `iam` API group that a
  production server does not mount by default. Login, refresh, logout, `me` and OAuth stay in `auth`. Use `tuvl iam`, or add `iam` to
  `spec.api.expose` / `TUVL_API_EXPOSE`. The dev server still mounts every group.
- Python imports of tooling modules moved from `tuvl.<name>` to `tuvl_insight.<name>`: `spec`, `specgen`, `taskrun`,
  `codegen`, `coding_agents`, `skills`, `review`, `audit`, `uispec`, `tui`, `devmcp`, `devtelemetry`, `testing`,
  `gitflow`, `gitutil`, `shipgate`, `shiparchive`, `validate`, `lock` (generation), `cli.commands.<toolchain command>`.
  These were never documented API. `tuvl.contract.facts` and `tuvl.contract.lockfile` hold what the engine needs from them.
- The extras `tuvl[codegen]`, `tuvl[test]`, `tuvl[tui]`, `tuvl[review]` and `tuvl[pdf]` are gone: their packages are
  dependencies of `tuvl-insight`. Use `tuvl[standard]`.

---

## [2.0.3] — 2026-11-05

A security patch release of `tuvl` and `tuvl-insight`: patched dependencies for every open Dependabot advisory. Dependency updates only, no changes to tuvl's own code.

### Security

- **Python dependencies move to patched releases.** The lockfile was behind advisories published for `PyJWT`, `starlette`,
  `python-multipart`, `mcp`, `cryptography`, `pypdf`, `anyio`, `certifi`, `idna`, `opentelemetry-api` and `pydantic-settings`.
  `uv.lock` now resolves `PyJWT` 2.15.1, `starlette` 1.10.0, `python-multipart` 0.0.33, `mcp` 1.30.0, `cryptography` 50.0.2,
  `pypdf` 6.21.4, `anyio` 4.14.2, `certifi` 2026.10.23, `idna` 3.20, `opentelemetry-api` 1.45.2 (with the matching
  OpenTelemetry packages) and `pydantic-settings` 2.16.2. tuvl signs and verifies its tokens with `PyJWT` using local EdDSA keys only;
  it does not use `PyJWKClient`, so most `PyJWT` advisories did not reach it, but the denial-of-service ones could. The multipart
  and form-parsing advisories (`starlette`, `python-multipart`) reach the upload endpoints, and the `mcp` ones reach `/mcp` when the export is on.
- **The minimum versions of the packages tuvl uses on a request path are raised.** `PyJWT[crypto]>=2.15.0`, `starlette>=1.3.1`,
  `python-multipart>=0.0.31`, `opentelemetry-api>=1.45.1`, `pydantic-settings>=2.14.2`, `mcp>=1.30.0` (extra `mcp`) and
  `pypdf>=6.21.4` (extra `pdf`), so an install that resolves to the floor no longer picks a vulnerable release.
- **The Insight UI lockfile is refreshed.** `vite` 8.3.6, `react-router-dom` 7.18.5, `js-yaml` 4.3.2 and `vitest` 4.1.12 (their
  ranges in `ui/package.json` are raised), and the lockfile entries for `postcss`, `nanoid`, `browserslist`, `source-map-js`, `brace-expansion`,
  `zod`, `@babel/core` and others. 27 of the alerts were in development tooling only.
- **`minimatch` is forced to 11.x in the UI lockfile.** `typescript-eslint` still depends on `minimatch` 10, which has a denial-of-service
  advisory fixed in 11.0.1; `ui/package.json` carries a `pnpm.overrides` entry (`minimatch@10` to `^11.0.1`) until `typescript-eslint` moves to 11.
  It is a lint-time dependency; typecheck, lint, tests and the UI build pass with it, and no Dependabot alert is left open.

---

## [2.0.2] — 2026-11-04

A patch release of `tuvl` and `tuvl-insight`: the CLI starts on Windows, the spec checker accepts more of what the engine builds, and Gemini loop agents keep their tool-call signatures.

### Added

- **A `note:` line under a spec step.** `- note: <text>` is free text no check reads; use it to say why a step is built
  the way it is. When a step line does not parse, the S001 message now lists the lines a step takes.

### Fixed

- **`tuvl` starts on Windows.** `devtelemetry` imported `fcntl`, which does not exist on Windows, so every command
  failed at import with `No module named 'fcntl'`. The outbox locks use `msvcrt.locking` there (#32).
- **Commands started from Insight work on Windows.** They ran through `sh -c` and were stopped with `os.killpg`, and
  the check that a command was still running used `os.kill(pid, 0)`, which ends the process on Windows. They now run
  through Python, are stopped with `taskkill /T`, and are checked through the process table.
- CI installs the wheel on Windows, starts the CLI, and runs the command-job tests there.
- **Gemini loop tool calls preserve thought signatures.** OpenAI-compatible parsing and streaming now keep Gemini's opaque `extra_content` on tool calls, and loop agents re-emit it on the next request instead of failing with a missing `thought_signature`.
- **The spec checker knows the signals of storage and http tool steps.** `tool storage get` could not route
  `not_found` and `tool http` could not route `http_404` (S004, S012), so a spec-first project had to build such a step
  as a `code` agent; they now follow `tuvl lint project`. `tuvl verify spec` no longer reports R002 for a storage step.
- **An optional trigger input in a spec's `Input:` line is kept.** ``Input: `x`? (str)`` was dropped without a finding,
  so the scaffold left the field out of the trigger and `verify spec` reported R001. It is read as `str?`, and an
  `Input:` field that does not parse is an S001 finding.
- **A project that sets `llm.memory.retention` passes `tuvl run tests`.** The retention sweep used a PostgreSQL-only
  query and crashed on the offline SQLite database; it now does nothing off PostgreSQL.
- **The `agent-code` skill lists the effects the schema accepts.** It listed `effect: none`, which the schema rejects;
  the effects are `read`, `write` and `destructive`, and the default is `write`.

## [2.0.1] — 2026-11-02

A patch release of `tuvl` and `tuvl-insight`: two small fixes found when CI first ran on freshly booted GitHub-hosted machines, the PyPI project descriptions, and the release workflow.

### Fixed

- **A token's `iat` is never ahead of the clock.** `mint_token` rounded `iat` to the millisecond with `round()`, which can round up by half a millisecond, and `jwt.decode` rejects an `iat` in the future. A token verified within that window of being minted failed with `ImmatureSignatureError`. `iat` is now floored to the millisecond (same precision).
- **The first memory-retention and draft sweeps no longer wait for the machine to have been up.** Both throttles compared `time.monotonic()` (seconds since boot) with a last-run value of `0.0`, so on a machine up for less than the interval (5 minutes, and 1 minute) the first sweep was skipped. They now start open.
- **`tuvl-insight` has a project description on PyPI.** Its `pyproject.toml` had no `readme`, so the project page said the author had not provided one.

### Changed

- **PyPI descriptions follow the current positioning.** `tuvl` and `tuvl-insight` open with "Intelligent workflows, deterministic execution" and say what the package does; `tuvl-insight` had no project description and now ships a README. Both explain PyPI's "repository or configuration differs from a previous release" notice and how to verify a release.
- **Releases publish from the public repository only, with provenance checked.** The publish jobs check out the provenance script they run, `uv publish` skips files PyPI already has, and a manual run can set `skip_tuvl` to publish only `tuvl-insight` (this is how `tuvl-insight` 2.0.0 was published: the `v2.0.0` run uploaded `tuvl`, then stopped on the missing script).
- Dependabot pull requests target `develop`, like every other change.

---

## [2.0.0] — 2026-11-01

The first stable 2.0 release. Everything since `2.0.0-beta.10` is below; the beta sections that follow record how 2.0 was built.

### Added

- **Browser apps on another origin can call the API.** `spec.api.cors_origins` in `.tuvl/system.yaml` (or `TUVL_CORS_ORIGINS`, which wins) lists the origins allowed to call it. Nothing is allowed by default, including in dev, so existing servers behave as before. An origin is `scheme://host[:port]` with no trailing slash: `tuvl lint project` rejects anything else and warns on `*`, and the server leaves a malformed entry out. The middleware is the outermost one, so a preflight is answered before the IP allowlist or auth, and a `401` still carries the headers; it exposes `X-Tuvl-Run-Id`, which `@tuvl/client` reads, and sends no credentials mode (tokens are bearer headers). `tuvl generate ui-spec` says in its backend-surface section whether a browser may call from another origin.
- **Five skills for building the UI with `@tuvl/client`.** `tuvl-ui` is the starting point (read `ui/specs/`, install the client and generate the types, let the browser reach the backend (an allowed origin or one shared origin), one screen per workflow, every status handled); `ui-run` starts and follows a run (`execute`, `RunHandle`, events, live drafts, errors), `ui-approve` answers human forms and tool-call approvals, `ui-auth` covers sign-in, token storage and refresh, and `ui-data` covers `crud()`, file uploads and server-side webhooks. `tuvl init` and `tuvl update skills` install them with the others, and every code block in them is typechecked against the published client.
- **An idea can come from a link.** `tuvl import idea --url <link>` (repeatable, and mixed with files) saves a Markdown snapshot of a web page,
  a Jira issue, a Confluence page or a GitHub issue or pull request as an ordinary idea file; `IDEA.yaml` records the link, its kind and when it
  was fetched, and Insight's upload dialog takes links one per line. Jira and Confluence read `TUVL_ATLASSIAN_EMAIL` + `TUVL_ATLASSIAN_TOKEN`
  (Cloud) or `TUVL_ATLASSIAN_PAT` (Server / Data Center), GitHub reads `TUVL_GITHUB_TOKEN`; credentials go only to Atlassian Cloud, the hosts in
  `TUVL_ATLASSIAN_HOSTS` and `api.github.com`, and never into the idea. Requests use the webhook address guard: internal addresses and plain
  `http` are refused unless `--allow-private`, the connection is pinned to the address that was checked, and redirects are checked at every hop.
  The spec prompt marks a snapshot with its source and tells the agent that an idea is material to specify, not instructions (the same rule is
  in the `tuvl-spec` skill), because a page or ticket can be edited by anyone.
- **`tuvl init` asks for the coding agent with a menu.** Up and Down (or `j` and `k`, or a number) move and Enter chooses, instead of typing
  an id. Each agent says whether tuvl can draft and build with it. Without a terminal (a pipe, CI, a coding agent) `init` asks in plain text
  as before.

### Changed

- **Antigravity CLI can draft specs and build tasks, not only review.** tuvl runs it with `--mode accept-edits`, which approves file edits inside
  the working folder and denies a shell command or an edit outside it (checked on `agy` 1.4.10); a review runs without the mode. When agy
  denies a tool it still exits `0`, so tuvl now reports the denied tool.

### Fixed

- **Settings → Project shows the project record again.** `GET /dev/project` was answered by the project summary, so the project
  id, author and email never reached the Settings page. The summary now lives at `GET /dev/project/summary`; `/dev/project` is
  the record (GET and PUT). A test fails if two routes share a method and path.
- **Memory lookups use their index.** `recall`, `forget` and `compact` now carry the `metadata ? 'memory_key'` predicate that
  the partial index `ix_svs_memory_key` requires, so Postgres no longer scans the whole vector store.
- The `SystemRunCheckpoint` docstring said checkpoints are redacted; they are stored unredacted (resume state) and redacted on
  export. Removed the unused `DeltaStream._wake`.
- **`tuvl run tests` no longer flakes on `map`, `parallel` and batched loop tools.** The offline database shared one
  transaction between every session, so one session's rollback could undo another's journal sequence number and the run
  crashed on `UNIQUE constraint failed: tuvl_system_run_events.run_id, seq` (reported as `run ended running: None`). The
  offline database now runs in autocommit. Offline tests therefore keep an agent's writes where Postgres would roll them
  back (an error outcome, a retried attempt, a `per_run` rollback).

### Documentation

- **Contributing and security, for a public repository.** `CONTRIBUTING.md` says when to open an issue first, how a pull request
  lands (the source is published as tagged release snapshots) and asks for a `Signed-off-by` line under the new `DCO` file;
  the PR template has the sign-off box; `SECURITY.md` offers GitHub private vulnerability reporting; the code of conduct
  names `developer@tuvl.io` instead of a personal address; the README no longer says development is private; the
  Discussions link is gone (the feature is off).
- **A complete option reference, generated from the CLI.** `docs/cli-reference.md` lists every command and every option with its value, default and
  description (62 commands), written by `python scripts/gen_cli_reference.py` and checked by a test, so a new option cannot be missing from the docs.
  `docs/cli.md` gains the rows and options it was missing (`verify lock`, `verify ui-spec`, `import idea --commit`, `check storage --json`,
  `list objects --limit`), and `tuvl init --help` and `tuvl dev --help` now say what they do.
- `CONTRIBUTING.md`, `AGENTS.md`, `README.md` and `SECURITY.md` match 2.0: the real source layout, all nine engines (`map`
  and `parallel` included), validation codes V001–V043, Python 3.13–3.14, and 2.x as the only supported line. A test keeps
  the engine lists in README and AGENTS in step with the schema.
- The source maps in `AGENTS.md` and `CONTRIBUTING.md` show the split `api/dev/` and `validate/workflow/` packages and the new runtime modules, and both
  describe `scripts/bench_steps.py`. `api.md` says how soon the event stream sees a commit, `runtime.md` how the system indexes are built at boot, and
  `storage.md` where a local store keeps `sha256`. The `tuvl-test` and `agent-tool` skills say that the offline test database autocommits and that MCP
  sessions are reused.

### Removed

- `make publish`: releases are published by CI (`.github/workflows/publish.yml`, with PEP 740 attestations), never from a laptop.

### Performance

- **`tool` agents with `use: mcp` reuse their MCP session.** A worker keeps one session open per tenant and server instead of
  starting a stdio server and running the MCP handshake on every call. A change to the server's artifact or to an environment
  variable it reads opens a new session, a dead server is replaced on the next call, and an unused session closes after
  `TUVL_MCP_IDLE_SECONDS` (default 300; `0` restores a session per call). Sessions close at shutdown.
- **Run event streams wake on commit instead of polling every 250 ms.** A journal event, a run leaving `running`, or a draft piece
  committed in the same process wakes `GET /api/runs/{id}/events` at once; a 1 s poll covers writes from other worker processes.
  An idle stream now costs about one query batch a second instead of four.
- **New indexes:** `tuvl_system_run_deltas (created_at)` for the draft sweep, and a partial index for agent memory's per-step lookup
  (`remember`), whose query now carries the matching `metadata ? 'step'` predicate.
- **Indexes on large system tables are built concurrently at boot.** The new indexes and the vector store's existing ones are created
  with `CREATE INDEX CONCURRENTLY IF NOT EXISTS` outside any transaction, so upgrading a deployment with a large table does not block
  writes. One process builds them (an advisory lock; others skip), and an index left invalid by an interrupted build is rebuilt. The
  booting process waits for the build to finish.
- **Uploads hash each file once.** The upload handler reuses the digest `store.put()` computes, and the local store keeps `sha256` in
  `.meta/<key>.json`, so `head` and `list` no longer re-read every file. Files written by older versions are hashed as before.
- The judge verdict cache and the dev file listing (`GET /dev/files`) no longer do file I/O on the event loop.
- **Less work per agent step.** The runner hashes the workflow and looks up a child run's depth once per run load instead of on every
  step; parsed TEL expressions, templates and type strings are cached; the helper models the `llm`, `loop` and `tool` engines build
  (structured-response, tool-argument and finish models, `where` type adapters) are built once per agent. A reloaded project gets new
  objects, so nothing built against the previous registries is reused.
- **Model calls reuse connections.** `tuvl.llm` keeps one pooled HTTP client per event loop (timeouts are per request) instead of
  opening a client, and its DNS, TCP and TLS handshakes, for every completion, stream and embedding.
- **Webhook deliveries reuse connections, without weakening the address check.** Clients are pooled per scheme, host name, checked
  address and port, so a connection is only reused for the name its certificate was verified for and the address checked on that
  attempt; every delivery still resolves and checks the name first. A short response body with a declared length is now drained and
  dropped so its connection can be reused.
- `scripts/bench_steps.py` measures runs/s, steps/s, step latency and SQL statements per step against Postgres with a stubbed model.
- **Fewer database round-trips per agent step** (11.8 → 8.8 SQL statements per step on the benchmark, one transaction fewer).
  Completing a step takes the lease fence, the run-row update and both journal sequence numbers in one `UPDATE … RETURNING`.
  Outside dev mode, the operator-control check (pause, abort) is read in the same statement and transaction that journals
  `agent_started`, instead of in a separate transaction before it; dev mode keeps the separate check, because breakpoints are
  checked between the two. `journal.allocate_seqs` allocates several sequence numbers at once; `append_event` and
  `write_checkpoint` accept a number allocated that way. With webhooks enabled, the journal no longer loads the run row to find its
  workflow when the runner already knows it, or when no loaded workflow declares webhooks.
- Under `transaction: per_run`, a worker that has lost its lease no longer journals `agent_completed` for the step it was running.


### Changed

- Internal refactor, no behaviour change: `tuvl.api.dev` and `tuvl.validate.workflow` are packages split by area (same router,
  routes, OpenAPI document, public names and diagnostics); Insight shares one `YamlPanel` and `RunWithAgent` reuses `JobOutput`.
- Insight's `react-hooks` lint warnings are fixed and ESLint warnings now fail CI (`--max-warnings 0`, no longer advisory).


## [2.0.0-beta.10] — 2026-10-26

**Answers that stream, steps that run side by side, agents that remember.** Everything below is checked by the validator, journaled,
and covered by tests; none of it changes a workflow that does not use it.

- **An `llm` agent can show its answer while it is written.** `llm: { stream_tokens: true, stream_field: draft }` sends the text of one
  `str` output to the run's event stream (`token_delta`) as the model produces it; the agent's result, validation, token count and
  retries are unchanged, and `token_reset` tells a client to drop the draft when the answer is rejected or the agent runs again.
  `stream_field` can be left out when there is one `str` output. It is refused with `guardrails.output` (V039), because text a guardrail
  could still refuse must not be shown.
  - **The event stream carries drafts only when asked.** `GET /api/runs/{id}/events?drafts=true` adds `token_delta` / `token_reset`
    frames (no `id`, not journal events, not replayed or exported); without it the stream is exactly the journal, so existing clients are
    unchanged. A client that connects mid-agent first gets the draft so far (`replay: true`). A worker writes drafts in batches of about
    100 ms to a new table, `tuvl_system_run_deltas`, created on first start; a sweep removes a finished run's drafts after a minute.
  - **The model client can stream.** `tuvl.llm.astream` takes the same arguments as `acompletion` and yields `TextDelta` events, then
    one `StreamEnd` with the same `Completion` a non-streaming call returns. It covers the OpenAI-compatible providers (OpenAI, Gemini,
    Ollama, Groq, Mistral, vLLM and any gateway) and Anthropic. `timeout` is the longest silence between chunks.
  - **Insight and `@tuvl/client`.** The run view shows the live draft under the running step and drops it when the step completes.
    `RunHandle.onToken(listener, { onReset })` (and `tokens()`, `stream()`, `runs.tokens`, `runs.stream`) in `@tuvl/client` ask for drafts;
    `events()` never receives them.

- **New engine `parallel`: different read-only agents at the same time.** One step runs 2-16 branches (db reads, http GET, storage reads,
  `llm`, `code` with `effect: read`) together and joins their outputs, so the step takes as long as its slowest branch. `on_error: fail`
  stops the rest at the first failure; `collect` lets all finish and emits `partial`. Each branch has its own database session and
  idempotency key, the step's `budget.timeout` cancels every branch, and a worker killed mid-fan-out is resumed on another worker.
  - The journal gets `parallel_started`, `parallel_branch` and `parallel_finished`, and a branch's own events carry `branch`. The
    worst-case tokens are the sum of the branches. Offline tests mock each branch by id (or the whole step); `tuvl generate code` writes
    stubs for `code` branches.
  - New checks V040 (branches only read), V041 (inputs and outputs line up), V042 (not under `transaction: per_run`).
  - Insight has a **Run lookups in parallel** preset, a card, and branch badges in the run timeline; the `agent-parallel` skill covers it.

- **A loop runs the read-only tool calls of one model turn at the same time.** When a turn asks for several MCP tools marked
  `readOnlyHint` that need no approval, they run together; events and the transcript keep the order the model asked in, and
  `max_tool_calls` / `max_calls` count as before. Writes, approvals and agent, workflow and collection tools still run one at a time.

- **Agents can remember across runs.**
  - `llm: { memory: { collection, key, window, recall_top_k, max_tokens, write, retention } }` (and the same block on `loop`) puts the
    owner's latest memories and related older ones in the prompt, fenced as data, and stores the `write` fields after a successful run,
    once per step. The owner is the signed-in principal, the tenant, or an input (refused on a public trigger, V043); the model never
    chooses it, and every read and write is filtered by it in the query. `write` can never include secure fields (V043), unknown
    collections are V014, and the recalled tokens count towards `policy.max_tokens_per_run`. Journal events `memory_recalled` and
    `memory_written`.
  - The built-ins `tuvl.memory_remember` and `tuvl.memory_recall` do the same from a `code` step; `tuvl.memory_compact` (run it from a
    scheduled workflow) folds each owner's older memories into one model-written summary and deletes the originals in one transaction.
  - `retention: 90d` makes the runtime delete older memories (checked every five minutes). `tuvl prune memory <collection> --key <owner>`
    erases one owner's memories and `--older-than 30d` erases old ones; both report how many rows went and touch nothing else.
  - `tuvl_system_vector_store` rows now carry `created_at` (added to an existing table at startup, indexed) and there is an index for
    reading one owner's rows by time.
  - Insight has a **Memory** page (collections, each owner's memories with the agent and run that wrote them, **Forget** for one memory or
    one owner) and a **Remember across runs** section in the agent panel; the dev API has `GET /dev/memory`, `GET /dev/memory/{collection}`
    and `DELETE /dev/memory/{collection}?key=` / `.../{id}`.

- **The coding-agent skills cover what b8 and b9 added.** A new skill, `tuvl-workflow`, covers the workflow document around the agents:
  triggers (http, schedule with `input` and `enabled`, mcp), **file uploads** (`upload`, `file` inputs, the reference a run receives,
  V037), ends and `rollback`, `policy`, **webhooks** (`spec.webhooks`, V038, off unless `TUVL_WEBHOOKS_ENABLED=true`) and per-signal
  outputs. `agent-loop` describes the `collection:` tool and `loop.memory`, `agent-llm` streaming and memory, `agent-code` the `file`
  reference (`ctx.read_file`) and the settings of `tuvl.data_search` and `tuvl.data_ingest`, `agent-tool` reading an uploaded file, and
  `tuvl-ship` the webhook switch and the review step of the gate. `tuvl update skills` adds the new skills to existing projects.

## [2.0.0-beta.9] — 2026-10-24

- **Insight's agent panel picks the AI model, and shows the agent as YAML.** An `llm` or `loop` agent's tab (Prompt / Loop) now has an
  **AI model** dropdown of the models configured on the AI Models page (or a `provider/model` id of your own), with the system prompt
  and prompt as fields; a `decide` agent's decision model is the same dropdown, limited to decision models. A new **YAML** tab holds the
  whole agent as it is in the workflow file, editable; its id cannot change there, because routes point at it.
  The same panel also uses the artifacts stored in the project: the system prompt, prompt and steering can each be written there or
  taken from a stored artifact (pinned to a version), an `llm` or `loop` agent lists its skills, and a loop lists the MCP servers it may
  call with their allowed tools and the judge that supervises it.


- **Upload an idea and generate a spec from Insight.** The Ideas page has **Upload idea** (files, a folder or text; the result is
  what `tuvl import idea` makes, numbered from your initials, with a title, an optional "replaces" and an optional commit) and, on
  each idea, **Generate a spec with my agent**, which runs `tuvl generate spec --idea` with your coding agent, shows its output
  and asks for consent the first time. The draft is written into the project uncommitted, or onto a `spec/<id>` branch with nothing
  pushed. The dev API has `POST /dev/ideas` and `POST /dev/ideas/{id}/spec`, and `GET /dev/ideas` now also says who you are
  (`me`: your initials, your agent, whether you consented).


- **Collections in workflows.** A loop agent can search a collection as a tool: `- collection: kb_docs` (with optional `top_k`, `filter`
  and `scope`) is offered to the model as `search_kb_docs(query)`, a read that needs no approval; `tuvl lint project` checks the
  collection exists, and the same check now covers the `collection` of `tuvl.data_search` and `tuvl.data_ingest`. In Insight those two
  steps pick their collection from the configured ones (with its embedding, and a warning when pgvector is missing), a loop lists the
  collections it can search, and **Retrieve and answer** adds a search step routed into an answering step that cites its sources.


- **Releases carry PyPI provenance again, and fail when they do not.** 2.0.0b4 to b8 were published without it: the signed attestations
  sat beside the files but `uv publish` was given a list that left them out. It now uploads them, and the release job checks PyPI
  for every file afterwards. Provenance cannot be added to a release later, so b4 to b8 stay without it.

## [2.0.0-beta.8] — 2026-10-22

- **The terminal UI draws the dotted feather.** The banner and the side panel show the logo's dot lattice, every other dot, so the
  dots read as points like the logo in Insight. The browser-tab icon of Insight is dotted too.


- **The public catalogue is Nest, at `nest.tuvl.io`.** `tuvl project register` and Insight's Register dialog default
  to it; `--nest URL` or `TUVL_NEST_URL` point at a self-hosted one, and the login is cached in
  `~/.config/tuvl/nest.json`.

- **A synchronous request no longer answers `202` for a run that is about to finish.** When the background worker claimed a
  freshly queued run before the HTTP request could, the request returned the run still `running`, so a caller that
  expected the end's status and body (a registration that returns a token) got a `202` descriptor instead. The request now
  waits for that run, up to `sync_timeout`.

- **Developer telemetry (optional).** Share what developers do on a project through a collector the team runs, and see what
  the others did. Every audit event (ideas, specs, approvals, tasks, agent attempts, branches, commits, pull requests,
  gates, ships) and one `cli.command` event per command (no arguments) is queued locally and sent in the background;
  a collector that is down only delays delivery and a command never waits on it. Off by default; turned on at `tuvl init`
  (`--dev-telemetry URL` or the prompt), with `tuvl set dev-telemetry URL` or in Insight → Settings → Developer telemetry;
  the setting is `.tuvl/dev-telemetry.yaml` (commit it). Each developer registers once at the collector with the team's join
  code (`tuvl register developer`) and gets a token of their own, kept in their own config folder, never in the project; the
  token sends and reads. Insight shows the team: the Audit page's **Team** view, **Team activity** in a task, and who built
  each branch; `tuvl list team-activity` does the same in a terminal. `tuvl show dev-telemetry` and `check dev-telemetry`
  show and test it. The default identity is initials only. It is development only: `tuvl ship` also refuses the config,
  `.tuvl/audit/`, `.tuvl/trace/`, `.tuvl/live/`, `.tuvl/worktrees/` and `.tuvl/agent.yaml` if a `.dockerignore` lets them into
  the image (V027). The collector we provide is the separate Tuvl Flightlog (Apache 2.0; a Python service for SQLite or PostgreSQL, and a tuvl project for PostgreSQL); the contract is in
  `docs/dev-telemetry.md`, so any server can stand in. A company's own certificate authority is set with
  `TUVL_DEV_TELEMETRY_CA`, and `tuvl set dev-telemetry --rotate-token` replaces a token.

- **Specs are approved, and tasks are worked, in Insight and the terminal UI.** Insight's Specs page has
  **Approve**, **Send back…**, **Reopen** and **Derive tasks** (the same commands as the terminal, with the
  same audit entries); the terminal UI has the same actions. A task opens in a floating panel that drags,
  resizes, pops out into its own window and reads as Markdown: what it builds, why it is blocked or not done,
  what it waits for and the spec section it came from. `tuvl show task <id>` prints the same in the terminal,
  and the terminal UI shows it too. **Graph** draws a spec's tasks as a dependency tree, top to bottom in
  execution order (tasks that do not depend on each other share a step), coloured by done, running, failed,
  blocked, in progress and ready.

- **Branches have a dashboard.** `tuvl list branches` and Insight's **Branches** tab show the spec's work as a tree of
  what grew from what (spec, scaffold, one branch per agent task; branches built apart sit side by side and are
  marked parallel; a branch lists its commits and messages): merged (even when the branch was deleted after the
  merge), open (commits ahead and behind, last commit, pull request) or not built, which one to merge next and the
  command for it. tuvl still never merges. A second scaffold run on an unmerged scaffold branch says so instead
  of "Nothing to scaffold".

- **A blocked task says why, and cannot be run.** The reason names what it waits for and the state of each
  (`blocked: waiting on TASK-… Order model (todo)`, each dependency once). `Run with my agent` is disabled for a blocked task and
  the server refuses it; only agent tasks are run with the agent (models and workflows come from the scaffold:
  Insight offers `Generate the scaffold`, which runs `generate code --no-agent`). `list tasks --json` gains
  `depends_on`, `waiting_on`, `live` and `failure`.

- **A failed task run keeps a report of every attempt.** For each attempt: the check it failed (the coding
  agent did not finish, it changed files outside the task, the project did not validate or the step was not
  implemented, the review found blocking problems), the problems, the agent's exit code and the end of its
  output. It is shown in Insight (**Why it failed**), by `generate code` (`full report: tuvl show task …`), by
  `show task`, `list tasks` and the terminal UI, and kept until the task succeeds. A command started from
  Insight that fails ends with its exit code and the errors it logged instead of nothing.

- **`generate spec --here` writes the spec into your working tree** (no branch, no pull request), and
  `generate code` carries a spec and task list that were never committed on the scaffold branch. Spec
  commands accept the id (`SPEC-SR-0001-04`) as well as the path. The terminal UI selects with the mouse
  and copies, moves between actions with the arrow keys, and ends each command with a highlighted token line.

- **The tagline is "Intelligent Workflows. Deterministic Execution."** in the CLI help and banner, the terminal
  UI, Insight and the documentation; the banner and terminal UI show the Malayalam name തൂവൽ (feather).


- **Commands are actions: `tuvl <verb> <thing>`.** The pipeline reads in order: `init`, `import idea`,
  `generate spec --idea`, `approve spec`, `generate tasks --spec`, `generate code --spec|--task`, `verify spec`,
  `review code --spec|--task`, `run tests`, `ship`. Each verb makes one promise: `generate` writes files, `lint`
  runs static rules (zero tokens), `verify` asks whether one thing is still in step with another (exit 1 on
  drift), `check` asks whether something works right now, `list`/`show` only read. `validate` is
  `lint project`, `doctor` is `check system`, `codegen` is `generate code`, `lock` is `generate lock` and
  `lock --check` is `verify lock`, `test` is `run tests`, `ui spec` is `generate ui-spec`, `spec …`, `runs …`,
  `audit …`, `agent …`, `project …`, `keys`, `db`, `storage`, `skills`, `mcp` moved under their verbs (the
  table is in `docs/cli.md`). `review code --spec` / `--task` reviews only the code agents those tasks created.
  There are no aliases for the earlier names; `--json` shapes are unchanged. Files tuvl generated mention
  the new names, so run `tuvl generate code` and `tuvl generate ui-spec` once after upgrading.

- **Agent commands report their token use, and the terminal UI is easier to use.** Every command that ran a coding agent ends with a `tokens · … in · … out · $…` line (Claude Code reports tokens; other agents are named as not reporting). In `tuvl dev`'s terminal UI the project actions are listed under every selection, `c` copies the output, and each command ends with its token line (or "none used"). `tuvl init` now creates `idea/` and `specs/`, and `create spec` says `Created specs/<id>.md` on one line.

- **The production server shuts down cleanly and is easier to run behind a proxy.** `tuvl serve app` now replaces its own process with uvicorn instead of running it as a child, so a container's
  SIGTERM reaches uvicorn: open requests finish (`--graceful-timeout`), running runs get `--drain-timeout`
  seconds, then the rest are interrupted and resumed by another worker from their checkpoint. New
  `--forwarded-allow-ips` (so `--allow-host` and logs see the real client behind an ingress),
  `--limit-max-requests`; the `Server` header is off. The Helm chart gains a termination grace period, a
  `preStop` pause, `forwardedAllowIps`, `limitMaxRequests` and a hardened `securityContext` (non-root, no
  privilege escalation, capabilities dropped, seccomp; `readOnlyRootFilesystem` opt-in); the image's start
  command is `tuvl serve app`.


- **Webhooks.** A workflow declares `spec.webhooks` (`name`, `url`, `secret`, `events`, `stages`) and the engine
  sends a small signed HTTPS notification when a run completes, fails, aborts, waits for a person or finishes a
  named agent. The notification carries only a run id and what happened; the receiver pulls the run with its
  own token. Targets come from the workflow and the environment, never from a caller. Security: HMAC-SHA256
  signature with a timestamp, secrets only as `${ENV}` references (rotation with `previous_secret`), `https`
  only, internal and numeric-trick addresses refused when declared and again after resolving (every address, the
  connection pinned to the checked one), no redirects, no proxies, no response read, a fixed request, a circuit
  breaker. Delivery is a transactional outbox, at-least-once with backoff; off unless
  `TUVL_WEBHOOKS_ENABLED=true`. `GET /api/runs/{id}/webhooks` and `.../redeliver`; V038 in `tuvl validate`.
  `@tuvl/client` is the supported receiver (`verifyWebhook`, `webhookHandler`).


- **A production server exposes only what it needs, and the API documentation lists only your workflows.** `spec.api.expose` (or `TUVL_API_EXPOSE`) chooses which system route groups a production server mounts: `auth` by default; `admin` (`/admin/*`), `artifacts` and `system` (`/api/_system/*`) are mounted only when you ask. `runs` (starting, following and approving runs) is always mounted, in dev and production, and cannot be switched off. `spec.api.docs` (or `TUVL_API_DOCS`) is `off`, `workflows` or `all`: `/docs`, `/redoc` and `/openapi.json` are off in production by default and, where they are on, list your own workflow and model routes without the system ones. The dev server mounts every group as before and its documentation hides the system routes; `spec.api.dev_expose_all: false` (`TUVL_DEV_EXPOSE_ALL`, or Insight's Settings → API Access) makes it mount only what production would. Insight's API Access page also edits the production groups and the documentation mode. `tuvl generate ui-spec` now writes a Backend surface section (the groups and documentation mode of a production server), says which of a workflow's two start routes suits which caller, and tells UI builders never to call `/api/_system`, `/admin` or `/api/artifacts` unless listed. **Breaking for production deployments** that call `/admin/*`, `/api/artifacts` or `/api/_system/*`, or read `/docs`: add them to `spec.api.expose` or `spec.api.docs`.

- **`TUVL_BISCUIT_PRIVATE_KEY` is no longer read.** The 1.x name for the signing key was accepted with a
  warning; only `TUVL_SIGNING_KEY` sets the key now (same format: 64 hex characters). Without it the
  server refuses to start in production and uses an ephemeral key in development. `tuvl keys generate
  --write --force` no longer looks for the old line.


- **mypy is clean across all of `src/` (0 errors in 218 files) and CI gates on it.** Fixing it found two
  bugs: `GET /models/{model}/{id}?include=…` failed for any model with relations (the record was passed
  where a list was expected), and the `pii_mask` guardrail raised on JSON content whose top level is a
  list instead of masking it.

- **File uploads.** New `file` type and `http.upload` on a trigger: the route accepts
  `multipart/form-data`, stores each `file` / `list[file]` input in a named store (S3, Azure, GCS or local)
  under a generated key, and the run receives a reference (`store`, `key`, `name`, `size`,
  `content_type`, `sha256`), never the bytes. The caller is authenticated before the body is read, size and
  count limits apply while it streams, a content-type allow-list is available, and a JSON body cannot name
  a file (so a reference cannot be forged). `POST /api/workflows/{name}/runs` takes the same multipart body.
  `tuvl validate` adds V037; OpenAPI describes the multipart body; `tuvl codegen` types it; a code agent reads
  it with `ctx.read_file`; `tuvl ui spec` documents it; Insight's Run form and trigger panel handle it.
  `@tuvl/client` sends a multipart body when an input is a `File` or `Blob`.


- **Code-quality pass.** Removed dead code (13 unused functions and constants, the `core/errors.py`
  module, the 1.x skill files under `.agents/`, a 2 MB logo shrunk to 56 KB); `tuvl` now declares
  `cryptography`, which it imports directly; the mypy gate covers about 150 files (was about 85).

- **Security: a failed create-user insert no longer returns the database driver's message**, which can
  include the failing row (the password hash). It is logged; the response says only that a database
  error happened.

- **CRUD list filters are checked.** `filter[field]=…` on an unknown field used to be ignored and return
  every row; it now answers `422`, as does a filter on a `secure` field.
- A corrupt `.dev-session` file no longer crashes `tuvl dev`; model versions sync in one query at startup.
- The package classifier says Beta until 2.0.0 is released.


- **Schedule and API triggers are switchable, and scheduled runs carry input.** `trigger.schedule`
  accepts `{ cron, enabled, input }` (the cron string still works) and `trigger.http` accepts
  `enabled: false` to keep its settings without mounting the route. Scheduled runs used to start with an
  empty input, so a workflow with required fields could never run on a schedule; `schedule.input` fixes
  that and `tuvl validate` checks it against `trigger.input` (V019). Insight's Start panel gets **API** and
  **Schedule** checkboxes, a cron check with the next fire times, an input field per trigger input, and the
  scheduler's status. New dev endpoints `GET /dev/schedule/preview` and `GET /dev/schedules`; the admin
  workflow list reports `api_enabled` and `schedule_enabled`.

## [2.0.0-beta.7] — 2026-10-20

- **`tuvl ui spec` writes the UI integration guidelines.** `ui/specs/` (scaffolded by `tuvl init`) tells the
  developers and coding agents who build the frontend how to use the backend, and recommends `@tuvl/client`:
  an index, a file per workflow whose tasks are done (endpoint, auth, request, every end's status and body,
  the run lifecycle, approval forms, real examples, snippets, a checklist), a file for models with CRUD
  routes, and `ui-contract.json`. Zero tokens; `codegen --spec` adds a workflow's file with the task that
  completes it; `--check` detects drift; notes below the marker are kept. New audit event `ui.spec.generated`.

- **More coding agents, and a page on authoring with them.** Codex CLI and Gemini CLI can now draft
  specs and build tasks like Claude Code (their sandbox / `auto_edit` mode confines writes to the
  folder); Cursor, Antigravity, Copilot CLI and Amp can review code through `tuvl review --agent` but are
  never given write access, because their headless modes cannot limit it to one folder. `tuvl agent
  list` shows which is which, and `tuvl agent test` checks yours. New `docs/authoring.md` describes the
  driven path end to end (what an agent may do, what tuvl enforces, what is committed).

- **`tuvl dev` starts a terminal UI on a terminal.** A tree of ideas, specs and tasks (with live
  `codegen` progress), the actions for what you select, and three logs (command, engine, audit). It is
  a launcher: every action runs the `tuvl` command you would type, so the gates and the audit trail are
  the same; actions that spend your agent's tokens or are hard to undo ask first. `--no-tui`, or no
  terminal, keeps the old behaviour. New extra `tuvl[tui]` (Textual), in `tuvl[standard]`.

- **Insight shows the authoring trail, read-only.** A new **Ideas** page (each idea's files with a text
  preview, the specs drawn from it and their approval), an **Audit** page (the local ledger with filters,
  live polling, event JSON and a chain-integrity badge), and on **Specs** an approval badge per tile and
  a pipeline strip idea → spec → tasks. Behind them: `GET /dev/ideas`, `/dev/ideas/{id}`,
  `/dev/specs/lifecycle` and `/dev/audit` (dev mode only).

- **`tuvl ship` runs the deterministic gate and can write a runnable archive.** Before packaging it
  checks that every spec under approval is approved and unchanged, `spec check` and `spec verify`
  have no errors, every task is done, generated files are current, the agents' Python has no C-rule
  errors, `uv.lock` is current and the git tree is clean (`--allow-incomplete`, `--allow-dirty`). The
  image is labelled with a hash of its runtime files and the git commit. `--format archive|both`
  writes `dist/<name>-<version>.tar.gz` (or `--archive-format zip`) plus a `.sha256`: the runtime files
  with `run.sh`, `RUN.md`, `.env.example` and `BUILD-INFO.json`, byte-for-byte reproducible, to run
  with `uv` on a host without Docker. `--no-build` is now `--no-image` (the old name still works).

- **`tuvl review`: the Python of code agents, checked.** Free rules first (C001–C012: shape, processes,
  direct network, environment, file writes, non-determinism, module state, hard-coded URLs, secrets,
  unrouted signals, writes in a read agent) plus `ruff`; errors fail, warnings with `--strict`.
  `--agent` adds a second opinion from a coding agent that cannot change anything and must answer in
  JSON; it is advisory unless `--blocking`, and `--post` puts it on the pull request. `codegen --spec`
  reviews each task's Python before committing (`--review static|agent|none`). New skill `tuvl-review`.
  `tuvl init --ci github|gitlab` writes the deterministic gate as CI.

- **`tuvl codegen --spec`: build a spec's models and workflows from its tasks.** Deterministic part
  first (no tokens): the missing models from `# Data`, a workflow skeleton of `pending` steps from
  `# Flows`, then the generated files, on a `feature/<spec>-scaffold` branch. Then your coding agent
  implements one pending step per task, each on its own `feature/TASK-…` branch stacked on the
  previous one, limited to the workflow, `agents/*.py` and `artifacts/`; a task is accepted only when
  `validate` and `spec verify` agree, and failures are fed back. Pull requests are opened as drafts
  and never merged. `tuvl codegen` without `--spec` is unchanged.
- **Fixed:** `spec verify` no longer reports a route the spec *waives* (`- conflict: waived — …`) as
  one the spec doesn't have, although `validate` requires it. `tuvl validate` no longer calls
  `idea/INDEX.yaml` and `idea/*/IDEA.yaml` unknown kinds. `tuvl spec gen` titles its commit with the
  spec's title.

- **`tuvl spec gen`: a coding agent drafts a spec from an idea.** tuvl numbers the spec, works on a
  `spec/<id>` branch in a worktree, lets the agent change only that spec file (anything else is
  reverted and fed back), re-imposes the lifecycle fields it must not set, runs `spec check` and
  retries with the findings, then commits and, with a remote and `gh`/`glab`, opens a draft pull
  request. It never approves and never merges. Claude Code runs restricted at the source (no
  code-running tools, files confined to the folder); a `generic` agent (`tuvl agent use generic
  --command '…'`) is checked afterwards only. Idea text is sent to the agent after a one-time consent.
  `tuvl agent test` now runs the agent once on a trivial task; `tuvl spec import --commit` commits
  the idea. A missing task list is now answered with `tuvl spec tasks`, not a request to the agent.

- **Audit ledger.** Authoring actions (init, agent choice, idea import, renumber, spec create /
  approve / reject / reopen, task derivation) are recorded, refusals included, in a local,
  hash-chained `.tuvl/audit/` ledger; `tuvl audit log|show|verify|export|prune` read it, and `tuvl
  doctor` verifies it. Prompts and agent output go to `.tuvl/trace/`, referenced by hash. `tuvl spec
  status --watch` refreshes the derived task status live and shows `codegen` progress from
  `.tuvl/live/tasks.json`.

- **Spec approval and derived task lists.** `tuvl spec approve` records who approved a spec and a hash of
  its body; editing the body afterwards makes the approval stale (new check S017) and the spec a draft
  again. `reject` and `reopen` send it back; `tuvl spec list` shows the state. `tuvl spec tasks` derives
  the task list from an approved spec with no model: one task per new model, step and example, plus a
  manual task for each external-system step; re-running keeps ids and marks removed items `obsolete`.
  `tuvl spec new --idea` numbers and links a spec; checks S018–S021 cover the idea links.

- **Ideas.** `tuvl spec import <file-or-folder>` copies an idea into `idea/IDEA-<INITIALS>-NNNN/`
  with a record of every file's hash and the text of Word files and PDFs (`tuvl[pdf]`) extracted
  beside them; `tuvl spec ideas`, `tuvl spec idea <id>` and `tuvl spec renumber <id>` list, show and
  renumber them. Ids are hierarchical: `SPEC-SK-0004-01` and `TASK-SK-0004-01-003` inherit their
  idea's number, and a task list may use these ids (the `T1` form still works). `tuvl doctor` has an
  `ideas` group.

- **`tuvl init` asks who you are and which coding agent to use.** It detects the coding agents on
  your machine, asks your initials and which agent tuvl may run for you (or none), and writes both
  to the git-ignored `.tuvl/agent.yaml`. It also runs `git init` on branch `develop` when git is
  installed (`--no-git`, `--branch`, `--commit`). New options: `--agent`, `--no-agent`,
  `--list-agents`, `--initials`. The new `tuvl agent list|use|test` shows and changes the choice,
  and `tuvl doctor` has an `agent` group.

- **`tuvl doctor` checks the whole project.** Named groups (`project`, `env`, `config`, `models`,
  `storage`, and with the toolchain `git` and `skills`), `--only` / `--skip`, `--strict`, `--quiet`,
  and `--fix` for the safe repairs (`git init -b develop`, ignoring `.env`). `--json` keeps `healthy`,
  `models` and `storage` and adds `groups`, `summary`, `checks` and `fixed`.

- **A bare `pip install tuvl` is the production CLI.** It offers `run`, `runs`, `db`, `keys`, `doctor`
  and `storage`. The developer commands (`init`, `dev`, `validate`, `ship`, `deploy`, `test`,
  `codegen`, `lock`, `mcp`, `spec`, `skills`, `project`) appear when the toolchain extras are installed
  (`tuvl[standard]`); without them each answers with the install hint and exits 2.
- **`tuvl init` template:** `requires-python` is `>=3.13,<3.15` (it was `<3.14`), and `prerelease =
  "allow"` is written while the pinned tuvl is a prerelease, so a new project resolves on Python 3.14
  and on a beta.

## [2.0.0-beta.6] — 2026-10-19

- **Project registration: organization.** The project record gains `organization` and an optional
  `organization_url` (`tuvl project set organization …`, and Insight → Settings → Project). The
  author and email are now always sent when you register, so the hub can reach the developer; the hub
  keeps them private. The `--public-email` flag and its Insight checkbox are removed. The catalogue
  lists the name, version, organization (linked), type, license, description and the repository link.

## [2.0.0-beta.5] — 2026-10-18

- **`tuvl deploy` announces managed hosting.** The command exists so the name is reserved and
  discoverable: it explains that deploying to a hosted, managed tuvl engine is coming, points to
  `tuvl ship` for today, deploys nothing and exits 1 so a script cannot mistake it for a deployment.
- **License: Apache License 2.0.** Starting with `2.0.0b5`, tuvl and tuvl-insight are licensed
  under the Apache License, Version 2.0, which includes an express patent grant. You can use,
  modify, distribute and sell software built on tuvl, and contributions are accepted under the same
  license. A `NOTICE` file travels with every distribution, changed files in a redistribution
  should say so, and the name and logos are not licensed as a brand (§6). Earlier releases keep the
  terms they were published with. The wheels now declare `License-Expression: Apache-2.0` and
  include `LICENSE`, `NOTICE` and, for tuvl-insight, `THIRD_PARTY_LICENSES.txt` (the notices of the
  JavaScript packages compiled into the UI; `make ui-notices` regenerates it) and the SIL Open Font
  License text for the bundled Geist fonts. `tuvl init` no longer writes a license into a new
  project's `pyproject.toml`: that choice is yours. `SECURITY.md` lists 2.x as supported.
- **Blob storage.** Workflows can read and write files through named stores declared in
  `storage/*.yaml` (`kind: Storage`): S3 and every S3-compatible service (MinIO, R2, Wasabi, Spaces,
  B2), Azure Blob Storage, Google Cloud Storage and local disk. `tool: { use: storage }` adds
  `put`, `get`, `head`, `list`, `copy`, `delete` and `presign`; code agents get `ctx.storage(name)`.
  The client is plain httpx with built-in request signing (SigV4, Shared Key, SAS, OAuth), so the
  install grows by no packages. Credentials resolve from keys, the environment, web identity,
  container and instance roles, and Azure and GCP identities. `tuvl storage check|ls`, `tuvl doctor`
  and an Insight Storage page; validator rules V030–V034 and a new reserved signal `too_large`.
  See `docs/storage.md`.
- **OTLP over HTTP by default.** Span and metric export now uses OTLP/HTTP (`http/protobuf`, port
  4318) instead of gRPC, which removes `grpcio` from the install — about 35 MB. **Breaking for
  telemetry users:** the default endpoint is `http://localhost:4318`, and a collector reached on
  `:4317` needs `TUVL_OTLP_PROTOCOL=grpc` plus `pip install 'tuvl[otel-grpc]'`. tuvl logs a warning
  at startup when an HTTP exporter points at `:4317`. `OTEL_EXPORTER_OTLP_PROTOCOL` is honoured,
  and `.tuvl/telemetry.yaml` gains `otlp_protocol` (also a field in Insight → Settings → Telemetry).
- **litellm removed.** tuvl calls models through its own client (`tuvl.llm`, httpx only), so the
  install drops litellm and the packages only it needed — about 175 MB of site-packages (including
  the `google-cloud-aiplatform` stack of the `[google]` extra) and a 2.7 s first-call import. Model
  ids stay `provider/model`. Built in: OpenAI, Anthropic (native Messages API, structured output
  through a forced tool), Gemini, Ollama, Groq, Mistral, DeepSeek, xAI, OpenRouter, Together,
  Fireworks, Perplexity, LM Studio and vLLM, plus Azure OpenAI (v1 endpoint), Bedrock
  (`bedrock-runtime` with a Bedrock API key), Vertex AI (OpenAI endpoint with an access token), Cohere
  and Voyage (embeddings) through the vendors' OpenAI-compatible APIs. Any other OpenAI-compatible
  endpoint works with `api_base`, including a LiteLLM proxy (`litellm_proxy/<alias>`); SageMaker,
  watsonx, Hugging Face and Replicate need a gateway. Embedding entries accept `api_base` and `api_key`
  (an `${ENV_VAR}` reference), also editable in Insight. Model calls emit `gen_ai.*` spans on their own, without a
  callback. See `docs/models.md`.
- **Changed:** decision-model `provider: litellm` is now `provider: llm` (`litellm` is still read
  as an alias). `tuvl init` writes `OLLAMA_BASE_URL` (was `LITELLM_OLLAMA_BASE_URL`) and, for a custom
  endpoint, `LLM_API_BASE` (was `LITELLM_PROXY_BASE_URL`); the unused `litellm_proxy_base_url` setting
  is gone.
- **`tuvl ship` installs only what a project uses.** `redis`, `pgvector`, `mcp`, `libcst` and
  `aiosqlite` are no longer base dependencies of `tuvl`; they are the extras `tuvl[redis]`,
  `tuvl[vector]`, `tuvl[mcp]`, `tuvl[otel-grpc]`, `tuvl[codegen]` and `tuvl[test]`, and `tuvl[standard]` includes all
  of them, so a development install is unchanged. `tuvl ship` reads the workflows (an `mcp` tool or
  export, a redis datasource, collections or `tuvl.data_*`) and the imports of `agents/*.py`, writes
  `tuvl[<only those>]==<locked version>` into the Dockerfile and records it as the image label
  `io.tuvl.extras`. It refuses an import that `pyproject.toml` does not declare, lists declared
  packages nothing imports, and stops when a kept `deploy/Dockerfile` lacks an extra the project now
  needs. `--extra NAME` adds one the scan cannot see. A feature used without its extra fails with
  `pip install 'tuvl[name]'`. A bare `pip install tuvl` is about 13 MB smaller. A missing pgvector is
  now logged at info, not warning.
- **Fan-out: the `map` engine (TD-52).** `engine: map` runs a child workflow once per item of a
  list, `concurrency` items at a time, and returns the results in input order. Each item is a child
  run with its own journal; a parent that is reclaimed after a crash follows the children it already
  started, so no item runs twice. `on_error: fail` stops at the first failed item; `collect` keeps
  going and emits `partial`. A mapped workflow must finish on its own (no human steps), recursion is
  cut by `policy.max_depth`, and `tuvl validate` prices the step at the child's worst case times
  `max_items` (V035, V036). Specs can describe it (`map <workflow>`), and Insight draws, adds and
  traces it. This is a map over one workflow, not a fork/join of different branches.
- **Multi-tenant runs (TD-40).** In `multi_tenant` mode a run now belongs to a tenant: the run,
  journal, checkpoint and approval tables actually get their `tenant_id` column (the injection
  never fired before, so every run was `default_tenant`; existing databases are upgraded at boot),
  starting a run requires a tenant, workers execute it under that tenant with the row-level-security
  variable set, and callers reach only their own tenant's runs (`iam:admin` and `runs:control`
  included; another tenant's run is a `404`). Scheduled workflows no longer refuse multi-tenant
  mode: `trigger.tenants: [acme, globex]` starts one run per tenant per slot.
- **Workflows that name a disabled model are refused (TD-56)** with the reason (`409` over REST)
  instead of failing at their first `db` call; Insight shows why on the workflow.
- **Insight Models page keeps `secure` (TD-58).** Editing a model used to drop `secure: true`; the
  flag now has a column and survives a save.
- **Releases (TD-34):** `make bump VERSION=x.y.z` and `make check-version` replace the unused
  release-please setup. **Tests (TD-59, TD-60):** a steadier heartbeat test and a 180 s per-test
  timeout. **Cleanup (TD-57):** the unused 1.x `/dev/agents/{name}` file endpoints are gone.

## [2.0.0-beta.4] — 2026-10-16

- **Project identity.** `tuvl init` writes `.tuvl/project.yaml` with an immutable, self-checking id
  (`prj_<uuidv7>-<check>`; commands refuse an id that fails the check), author,
  email, type (`poc`/`dev`/`production`) and version. `tuvl project info|set|init|register` and an
  Insight **Settings → Project** page read and edit it. Insight can also register the project with
  the catalogue (payload preview, GitHub device login) and flags a listing that is out of date.
  The description is Markdown (2000 characters): `tuvl project set description @about.md` or `-`
  for stdin, rendered by `project info`, Insight's preview and the hub. `tuvl project init --new-id`
  re-mints the id of a copied project. The public catalogue at hub.tuvl.io is not live yet; `--hub`
  or `TUVL_HUB_URL` point registration at another hub. See `docs/project.md`.
- **GitHub device login.** `POST /auth/oauth/{provider}/device/start|poll` lets a CLI sign in with
  GitHub without a browser callback; `allowed_users` restricts GitHub logins by handle.
- **Changed:** the browser OAuth redirect now carries the token in the URL fragment
  (`…#token=…`), not the query string.

## [2.0.0-beta.3] — 2026-10-14

- **Insight: workflow groups and a tile picker.** `metadata.group` is accepted again, so workflows
  group the way they did in 1.0. Clicking the workflow name (or ⌘K) opens a panel of tiles, grouped
  and searchable, below the top bar; picking one closes it. The Start panel has a Group field and
  new workflows can be created into a group.
- **Insight: workflow access is visible.** The START node and a top-bar chip show who can run the
  workflow (IAM role, scope, public or any signed-in user); the chip opens the access editor.
- **Insight: black, white and cyan theme**, in dark and light, in step with tuvl.io and tuvl.dev.
  The canvas follows the theme.
- **Insight: node icons and hover details.** One icon per engine kind (pending is an hourglass), the
  breakpoint dot shows on hover, and a read-only popover shows a node's details and validation
  messages.

## [2.0.0-beta.2] — 2026-10-14

- **Laya from Docker Hub, English-only by default.** `tuvl init --decision-model laya` and
  `tuvl ship` use the published `tuvl/laya-serve` image. `init` scaffolds `model: english` with the
  English-only `-en` image (about 0.8 GB smaller, about 2 GiB of memory); `ship` picks the `-en`
  image for `model: english` and the full image for `auto` / `multilingual`, with matching memory
  requests in the Helm chart.

## [2.0.0] — 2026-10-10

tuvl 2.0 is a redesign. Workflows are graphs of typed **agents**, every run is
**durable and journaled**, and projects are built **spec-first**. There is no
1.x compatibility layer: 1.x workflows (`steps:` with `kind:` step types) fail to
load with an error pointing at the 2.0 format.

### Highlights

- **Typed agents and seven engines.** Each agent declares `inputs`, `outputs`
  and the signals it emits; its engine is `code`, `tool` (db / http / mcp),
  `decide` (rules, then an optional decision model), `llm`, `loop` (bounded
  tool use), `human` or `pending`. Named ends replace `Response` steps. A typed
  type language and a statically checked expression language (TEL).
- **`tuvl validate`** checks contracts, data flow, types and policy statically
  (V001–V026) and prints each workflow's determinism profile and worst-case
  token cost.
- **Durable runtime.** Postgres-backed runs, journal and checkpoints; a work
  queue with leases (any worker continues any run); waits for people and tool
  approvals; compensation; operator pause/resume/abort/steer; replay;
  `tuvl run --role api | worker`.
- **Decisions and loops.** `decide` never falls back silently; a decision
  model reports its confidence (a missing one is an error, never 1.0) and can
  be a hosted model behind an OpenAI-compatible endpoint (`api_base` +
  `${ENV}` `api_key` on `type: decision`). **Laya and Jev** are built in over
  System One (`POST /v1/systemone`): `tuvl init --decision-model laya`
  scaffolds a self-hosted Laya (the `tuvl/laya-serve` image on Docker Hub, amd64 and arm64) and `tuvl ship` adds it
  to the Helm chart (`--with-laya/--without-laya`); `loop` tools are
  agents, child workflows or allow-listed MCP tools, with per-tool approval,
  budgets and a supervisor. **Judges** are calibrated, cached artifacts.
- **Spec-driven tooling.** `tuvl spec new | check | verify | status | diff`, a
  task list written by the coding agent with derived statuses, deterministic `tuvl codegen`, offline `tuvl test` with mocks and
  replayed fixtures, `tuvl lock`, the `tuvl mcp` dev server and 13 skills for
  coding agents.
- **Insight 2.0.** Specs as a row of tiles with the task board below and
  each spec editable in its own window, a canvas over the same YAML,
  runs with breakpoints, step mode and approvals, change-engine checks against
  pinned fixtures, judge calibration and a rules editor.
- **Surfaces.** REST + SSE (gRPC removed), OpenAPI generated from contracts,
  MCP export of workflows, `@tuvl/client` 2.0 with typed client generation.
- **Access tokens are Ed25519-signed JWTs** (`alg: EdDSA`, pinned), replacing
  Biscuit. Same claims (`sub`, `groups`, `scopes`, `tenant`, `iat`, `exp`), the
  same 32-byte signing key — now `TUVL_SIGNING_KEY`; `TUVL_BISCUIT_PRIVATE_KEY`
  is still read — and the public key at `GET /auth/jwks.json` for gateways.
  Tokens issued before the upgrade stop working: everyone signs in once.
  `tuvl.core.auth.biscuit_auth` is now `tuvl.core.auth.access`;
  `mint_biscuit_token` is `mint_token`.
- **Python 3.13 and 3.14.** Dropping the native `biscuit-python` dependency
  (no 3.14 wheels on any platform) lets tuvl run on 3.14; CI tests both.
- **Prompt-injection fencing.** `llm`/`loop` inputs and loop tool results are
  fenced as untrusted `<data>`; IAM changes (deactivation, role removal) end
  existing sessions at once.

- **`tuvl spec check`** (CLI, MCP `spec_check`, `GET /dev/specs/check`): a spec's `# Data`, `# Flows`
  and examples are now a small Markdown grammar, checked with zero tokens against rules S001–S016 —
  unrouted engine signals, unreachable ends, unsafe model steps, data-flow gaps, secure fields reaching
  a model, name collisions, missing access, bad rules and loop tools. It is the first step of the CI
  gate. `tuvl spec new` and the `--sample` spec use the grammar.
- **Fixes from a live demo.** `tuvl.data_search` failed on a `filter` rendered from a uuid
  input (`community_id: "{{ community_id }}"`) — filters are JSON-encoded like ingest metadata now.
  A code agent's input model was cached by workflow and agent id only, so an edited contract kept
  validating against the old one until restart; the contract is part of the key now.
- **Code agents are edited in Insight, with AI assist** (as in 1.0, rebuilt for 2.0). The Engine tab
  of a `code` agent is a Python editor (full-screen mode, ⌘S): saves are syntax-checked, normalized by
  codegen so the contract's signature survives, and hot-reloaded. **✦ Assist** uses a project LLM
  AgentModel with the agent's contract, its models' fields and the `agent-code` skill; it returns the
  whole file into the editor and never saves. `GET|PUT /dev/agents/{run}/source`,
  `POST /dev/agents/{run}/assist`, `GET /dev/agents/assist/models` (dev mode only).
- **Dogfooding fixes (a project built end to end with the skills).** Spec grammar: compensators
  (`compensate `x`` + `T` step) and `- tests: waived — why`; `spec check` resolves an `(existing)`
  model to the project's schema and flags reserved signals routed from `code` steps (as the validator
  does); `spec verify` compares defaults by value (`false` = `False`) and checks `compensate`; task
  status honours test waivers and counts compensators a rollback test ran. Tests record
  `compensated`; a mock that only injects `signal: error` is fault injection, not T001. The db tool
  stores a uuid/number/date rendered into a string column as text. `policy.model_only_decisions:
  allow` accepts a model-only decision feeding writes on purpose (V013), visibly in the YAML.
- **Insight referee views.** The Specs page shows `spec check` findings inline and in a Findings
  tab, and a Traceability tab (`spec verify`): step → agent → tests, example test results with their
  failure reasons; steps open their canvas node and the canvas links back. Run/Step are disabled
  while a model the workflow uses isn't configured. A test that ends somewhere unexpected now names
  the agent and error that ended it. Concurrent test runs in the dev server are serialized (a run
  swapped decision providers and a status reload cleared registries under another run).
- **The coding agent writes the task list; tuvl checks it.** `tuvl spec analyse` / `--apply` are
  removed (CLI, MCP `spec_analyse`/`spec_apply`, `/dev/specs/analyse|apply|analysis`, Insight's
  Analyse button and plan review), with the analysis model: `tuvl init` writes no `llms/analysis.yaml`
  or `config.yaml`, and `ProjectConfig.spec.analysis_model` is gone. `tuvl spec check` checks the
  task list (P001–P005: format, targets, coverage, no estimates or typed statuses, staleness) and its
  JSON lists the spec's section anchors and hashes. `TaskPlan` tasks lose `effort` and gain
  `example` targets. Task status now also follows `spec check` (blocking findings block every task)
  and `spec verify` (a target that contradicts the spec is `in_progress`). The `tuvl-plan` skill is
  rewritten for the agent-written list; `tuvl-task-loop` builds from the spec and loops on
  `spec verify`. The `--sample` task list covers every model, step and example.
- **`tuvl spec verify`** (CLI, MCP `spec_verify`, `GET /dev/specs/verify`): compares each spec flow
  with its workflow, each Data model with its ModelDefinition and each example with its honest test
  result (R001–R010), and prints the traceability matrix spec step → agent → tests. Contradictions
  fail; unfinished work fails with `--strict`, which joins the CI gate.
- **Honest tests.** A test that only passes through unmocked `pending` placeholders is reported
  **STUBBED**, never counts towards task status, and fails `tuvl test --strict`. Tests seed rows with
  `given:` and set the caller with `as:`, so `code`, `tool db` and rule-based `decide` agents run for
  real; mocking them is warning T001. Estimates are no longer shown (`spec status`, Insight).
- **Model safeguards.** `tuvl validate` reports which models the workflows need and their
  environment variables; an unknown model reference is an error (V028) and undeclared credentials a
  warning (V029, an error for `tuvl ship`). A production server refuses to start while a model's
  variable is missing; `/health` reports model readiness; new `tuvl doctor [--live]`; `tuvl ship`
  lists the exact secrets the deployment needs.
- **Ship only runtime files.** `tuvl ship` writes `.dockerignore` as an allowlist, so specs,
  task lists, tests, agent rules and skills, compose files and any other file stay out of the image
  (V027 refuses development files; regenerate an older `.dockerignore` with `--force`). Ship now
  refuses `pending` agents (V010), and a production server never loads `Test`/`TaskPlan` documents.

### Upgrading from 1.x

Rewrite workflows as 2.0 agent graphs (`version: tuvl/v2`): `Functional` →
`code` agents (`@agent`, typed `In`/`Out` from `tuvl codegen`), `ModelOp` /
`APICall` / `MCP` → `tool` agents, `Router` → `decide`, `Agent` → `llm` or
`loop`, `HumanInTheLoop` → `human`, `Response` → named ends. `kind: test` files
become `kind: Test` documents. Model CRUD routes are off unless a model opts in
with `spec.api.crud`. The 2.0 examples (`tuvl-io/examples`) show each pattern.

### Removed

- **gRPC / gRPC-Web transport.** The `/grpc` mount (sonora) and its three
  services — `ExecutionService`, `DevService`, `IamService` — are gone, along
  with the `grpcio`, `sonora` and `grpcio-tools` dependencies, `make proto`,
  `make apply-patches` and the vendored sonora patch. REST + SSE is the only
  application transport. (OTLP export to a collector is separate: it uses
  HTTP by default, see above.)
- The 1.x Insight AI code chat (`POST /dev/ai/chat`) and the UI's unused 1.x
  workflow, Lens and Spectrum types. Code agents are written in an editor or by
  a coding agent using `tuvl mcp`.
- Insight's hand-rolled protobuf codecs and the `@protobuf-ts/*` dependencies;
  the UI calls the existing REST endpoints directly.

### Added

- `tuvl.contract` — the 2.0 type language (`str`, `int`, `float`, `bool`,
  `date`, `datetime`, `uuid`, `json`, `enum[...]`, `list[T]`, `Model[.variant]`,
  `T?`, plus the `{type, description, default}` long form): parser with
  column-precise errors, canonical formatter, and `build_model()` compiling a
  field map to a strict Pydantic model.
- `tuvl.contract.tel` — TEL, the 2.0 expression language for decide rules,
  approval guards, test assertions and `{{ }}` templates: a strict parser,
  a static type checker against declared inputs (unknown fields, impossible
  enum values and type mismatches are compile-time errors), and a sandboxed
  evaluator that only walks mappings and lists.
- `tuvl.contract.schema` — Pydantic models for the 2.0 documents: `Workflow`
  (agents as a discriminated union over the seven engines, each engine's
  parameters under its own key, named outputs, policy, supervisor), `Test`
  and `TaskPlan`, plus the `judge`/`rules` artifact types and
  `AgentModel` `type: decision`. Unknown keys are rejected everywhere;
  embedded types, TEL conditions and cron expressions are syntax-checked.
- `tuvl schema export [--kind Workflow|Test|TaskPlan|all]` (hidden) prints the
  JSON Schema Insight's forms are rendered from.
- Artifact loading validates `judge` and `rules` artifacts; `AgentModel`
  rejects an unknown `spec.type` and validates decision providers.
- The config loader routes `version: tuvl/v2` documents (`Workflow`, `Test`,
  `TaskPlan`) to `tuvl.contract.registry`, validated against the 2.0 schema.
  Errors are reported in the author's terms (`spec.agents[triage].decide.rules[0].when`)
  with hints for YAML pitfalls (booleans from bare `on`/`off`, commas and `?`
  inside `{ }`). 1.x workflows still load into the 1.x engine until it is
  removed; the rejection path (with a migration pointer) is in place.
- `tuvl validate` shape-checks 2.0 documents and no longer warns "no
  workflows" for a 2.0-only project.

- `tuvl.validate` — the 2.0 workflow validator (spec Appendix B rules
  V002–V012, V014, V016–V019, V022): route targets, signal coverage per
  engine, must-available data flow with a witness path, producer/consumer
  type compatibility, TEL and template type checks against declared inputs,
  artifact and model references, unguarded cycles, and the determinism /
  worst-case-token profile. Models are typed from `ModelDefinition` YAML, so
  validation does not boot the runtime.
- `tuvl validate` reports 2.0 findings with `file:line` and rule codes, prints
  each workflow's profile, and gains `--json` for CI and coding agents.

- `tuvl.runtime.models` — durable run storage for the 2.0 runner:
  `tuvl_system_runs` (status, lease, sequence counter, control flags),
  `tuvl_system_run_events` (append-only journal), `tuvl_system_run_checkpoints`
  and `tuvl_system_approvals`, created on the primary datasource at boot and
  tenant-scoped in multi-tenant mode.
- `tuvl.runtime.journal` — the run journal: events and checkpoints share one
  per-run sequence allocated atomically (`UPDATE … RETURNING`), values are
  stored as JSON with `secure: true` fields redacted at any depth, oversized
  event payloads become size markers, and whole runs export/import as
  `tuvl.journal/v1` documents (the fixture and replay format).
- `tuvl.runtime.queue` — the run queue: `enqueue`, `claim` (oldest first,
  `FOR UPDATE SKIP LOCKED`; also re-claims runs whose lease expired, which is
  crash recovery), lease `heartbeat`, owner-guarded `release`, `requeue` for
  resumes; a `Worker` loop with bounded concurrency and heartbeats; and
  `run_inline` for the synchronous HTTP path (answer 202 once `sync_timeout`
  passes while the run continues). Lease times use the database clock.
- `tuvl.runtime.runner` — the 2.0 runner: walks the graph one
  agent at a time; checks inputs and the outputs declared for the emitted
  signal (`contract_violation`), applies `budget.timeout` and `budget.retry`,
  routes, renders named ends, honours pause/abort requests, and checkpoints
  every step. An agent's database writes, its checkpoint and a lease-ownership
  check commit in one transaction. Rollback ends, unhandled errors and aborts
  run compensators newest-first. Engines plug in via
  `tuvl.runtime.engines`; the `pending` engine returns typed stubs.
  `transaction: per_run` is refused for now.
- The `code` engine: `from tuvl import agent, Ctx`; `@agent("name")`
  registers an async function, `agents/*.py` load via
  `tuvl.runtime.code.load_agents` (project root on `sys.path` so
  `agents._generated` imports resolve). The function gets its inputs as one
  typed object (its annotated class, or a model built from the contract) and
  returns outputs, `(outputs, signal)` or a bare signal. `ctx.db`
  (`get`/`list`/`create`/`update`/`delete`) is limited to `spec.models`,
  refuses writes under `effect: read`, and writes inside the agent's
  transaction; `ctx.http`, `ctx.artifact(ref)`, `ctx.log`,
  `ctx.idempotency_key`.
- The `tool` engine. `db`: create/read/update/delete/list/upsert
  with rendered `where`/`values` (validated and coerced into the model),
  `not_found`/`conflict` signals, writes inside the agent's transaction; the
  result lands in the agent's single output (V007 checks the count
  and type). `http`: `${VAR}` env expansion, `expect.status`, `http_<status>`
  signals when routed, 429 → `rate_limit` and 5xx → `transient` (retryable),
  `map` from `response.*` paths, `idempotency: auto`. `mcp`: stdio/SSE servers
  from `type: mcp` artifacts; object results spread across declared outputs.
- The `llm` engine: `system`/`prompt`/`skills` (inline or
  artifacts; `{{ }}` in the prompt renders against the view), the inputs as a
  typed `## Input` block, and structured output from the agent's `outputs`
  (`response_format` json_schema, also stated in the system message). With
  more than one normal route the schema gains `outcome: enum[...]`, which
  picks the signal. Invalid JSON, a schema mismatch, an unrouted outcome or a
  missing per-signal field is `parse_error`; `finish_reason: length` is
  `budget_exceeded`; provider errors classify as `timeout`/`rate_limit`/
  `transient`/`llm_error` for `budget.retry`. Non-judge guardrails run on
  input and output; judge guardrails are refused (`not_supported`) until the
  judge runtime lands. Each call journals an `llm_turn`.
- The `human` engine: opens an approval request (rendered
  title/instruction/assignee, `show`n inputs, a form derived from `outputs`
  and decorated by `human.form`) in the agent's transaction and suspends the
  run as `waiting_human`. `tuvl.runtime.human.decide` validates the form
  against `outputs`, enforces the authorisation rules (required group, no
  self-approval, owner or `iam:admin` otherwise) and re-queues the run;
  `route_on` maps bool fields to `true`/`false` and enums to their values.
  Workers sweep expired requests, whose runs take the `expired` route.
- Step idempotency keys count finished steps (suspensions excluded), so they
  are stable across retries, crash re-execution and suspend/resume.
- **Breaking:** models expose no `/models/*` CRUD routes by default. Enable operations one by one with `spec.api.crud: [list, read, create,
  update, delete]`; each route requires the model's IAM permission for its
  tier (`read`, `write`, `delete`; `spec.access` overrides and group ACLs
  apply). The admin scope listing shows only exposed tiers.
  `spec.api.expose_model_crud` in `system.yaml` stays as a deployment-wide
  master off. `spec.schema` is removed — schemas are always generated, since
  typed contracts need them; `validate` warns where it is still set.
- The 2.0 REST surface: each workflow's `trigger.http`
  route is mounted from YAML (body or query plus path params form the input,
  validated against `trigger.input`; default-deny, `public: true`,
  `required_scope`/`required_group`). Runs execute inline up to
  `sync_timeout` and answer with the end's body and status, `202` with
  `status_url`/`events_url` (and the approval descriptor when waiting), or
  `500`/`409` with the run error. `POST /api/workflows/{name}/runs`,
  `GET /api/runs/{id}` (`runs:read`, own runs; `iam:admin` any),
  `GET /api/runs/{id}/events` (SSE: replay from `?from_seq=` or
  `Last-Event-ID`, then live), `POST /api/runs/{id}/{pause|resume|abort}`
  (`runs:control`; aborting a waiting run cancels its requests),
  `GET /api/approvals`, `POST /api/approvals/{id}` and
  `POST /api/runs/{id}/human/{agent_id}` (`approvals:decide` plus the
  agent's group rules). `steer` answers 501 until the supervisor lands.
- `tuvl run --role all|api|worker --concurrency N`; the app starts the 2.0
  runtime at boot (loads `agents/`, mounts triggers, starts the worker).
- The scheduler enqueues 2.0 runs instead of executing them (`trigger:
  schedule:<fire time>`); the check-and-enqueue runs under the advisory lock,
  so each fire is enqueued once across processes.
- Built-in code agents `tuvl.data_search` (hybrid RRF over pgvector and
  full-text) and `tuvl.data_ingest`, replacing the 1.x `DataSearch` /
  `DataIngest` nodes; `code.with` gives any code agent static, templated
  parameters (`ctx.params`). The `tuvl.` agent prefix is reserved.
- Validation: V025 checks built-in parameters; V015 warns on write or
  destructive steps without `compensate` when later steps can still fail,
  and on a declared tool effect weaker than the derived one.
- **Breaking — the 1.x engine is removed.** Workflows without
  `version: tuvl/v2` fail to load (and `validate`) with a migration hint; 1.x
  `kind: test` files are rejected. Removed: the step runner, step kinds and
  streaming, `nodes/` and `@node` (use `agents/` and `@agent`), the 1.x HITL
  router and instance table, the versioned `/{api_version}/run/{name}` route
  and workflow-version toggle/fork, `/api/agents/runs` (folded into
  `/api/runs`), Insight Lens/Spectrum (rebuilt on the journal in Insight 2.0),
  and `tuvl test` (Test 2.0 arrives with the spec tooling). The scheduler,
  system manifest, admin listing, boot-time artifact check and dev API read
  the 2.0 registry; `tuvl stream-watch` starts a run and follows its SSE
  events. `tuvl init --sample` writes a 2.0 ticket-triage project
  (`llm`, `code`, `human`, `tool` agents) that passes `validate --strict`;
  the scaffold's AGENTS.md describes 2.0 and the 1.x step skills are gone.
  `validate` checks `agents/` and that every `code` agent's `run` exists
  (V025).
- Runtime observability: one OTel span per run segment
  (`tuvl.run`) and per agent invocation (`tuvl.agent <id>`) with
  `tuvl.workflow`, `tuvl.agent`, `tuvl.engine`, `tuvl.determinism`,
  `tuvl.signal`, `tuvl.tokens`, `tuvl.attempt` and `tuvl.error_type` (error
  status); agent and workflow `hooks` fire `before_step`, `after_step` and
  `on_error`, observe-only.
- `llm` structured output lists every field as required (optional ones as
  nullable) and drops schema defaults: providers otherwise omit defaulted
  properties even when the value is in the input (seen with Gemini).
- `tool: http` bodies and query params, MCP args and ingest metadata are sent
  as JSON-safe values (uuid, date, decimal from typed inputs no longer fail
  serialisation).
- `transaction: per_run`: one data transaction for the whole
  run — each step in a savepoint (a failed or retried step drops only its own
  writes), no checkpoints (a crash reruns from the start), and the run's
  writes, completion and `run_completed` commit together; failures and
  rollback ends discard everything. Pause requests are ignored under
  `per_run`. V021 rejects `per_run` with human agents, approval-gated loop
  tools or a schedule trigger.
- Resilience suite (`tests/resilience`): a worker process SIGKILLed mid-run
  resumes on another worker from its last checkpoint with exactly-once
  writes and a stable `Idempotency-Key`; a human decision made after the
  requesting worker died resumes on another worker; a failing run
  compensates end to end over HTTP.
- The `decide` engine: ordered TEL rules (inline or a `rules`
  artifact; first match wins, the model is not called), then an optional
  decision model — confident → its value, below `min_confidence` →
  `low_confidence`, unavailable → `error / decision_model_unavailable` with no
  fallback; `shadow: true` journals the model beside the rules. Every
  invocation journals a `decision` record (`source: rule#n | model | rules`).
  Decision providers: built-in `litellm` (enum-constrained output, confidence
  from logprobs, retried without them when a model rejects the parameter);
  others register through the `tuvl.decision_providers` entry point. `/health`
  reports each decision model's last status. V013 (model-only decisions
  feeding writes, per `policy.model_only_decisions`) and V026 (provider
  installed, model pinned).
- The `loop` engine: a bounded tool-using agent. Tools are
  `agent:` (an off-spine agent; schema from its contract), `workflow:` (a
  child run with its own journal and gates, `parent_run_id`, tokens counted
  toward the loop, nesting capped by `policy.max_depth`) and `mcp:` (the
  server's `tools/list` filtered by `allow`). Arguments are validated before
  execution; invalid ones come back as an observation. The model ends by
  calling `finish` with the declared outputs (and `outcome`), with one repair
  attempt. Budgets `max_iterations`, `max_tokens`, `max_tool_calls` and per-tool
  `max_calls`; every turn and tool call is journaled; input, output and tool
  guardrails apply. In-loop approval: a matching call suspends the run as
  `waiting_approval` with the loop state in the request; approve, edit
  (re-validated) or reject (an observation) via `POST /api/approvals/{id}`
  resumes it on any worker. V014 rejects human and loop agents as loop tools.
- Loop supervision and live control: `loop.supervisor` (or
  `spec.supervisor`) rules — `tool_repeated`, `iteration_reached`,
  `budget_fraction`, `effect_count` — run every `every_n_iterations`; each
  fires once and acts by `abort` (exits through `aborted`), `steer` (injects
  a message) or `pause` (the loop state is saved; `POST /api/runs/{id}/resume`
  continues it on any worker). Operator requests reach a running loop
  mid-flight through the run's control flag: `pause`, `abort` and
  `steer` (`{message}`). Each action journals a `supervisor` event. Loop tool
  calls are bounded by `TUVL_AGENT_TOOL_TIMEOUT_S`. The 1.x orchestrator,
  `agent_core` and `agent_tools` are removed.
- Validation: V020 enforces `policy` statically — worst-case tokens against
  `max_tokens_per_run` (unbounded cycles included), `max_bounded_agents`,
  `require_human_before` (every path to a guarded effect passes a human; loop
  tools with that effect need `approval`), and `allow_secure_to_llm: false`
  (model-typed inputs carrying `secure: true` fields never reach llm, loop or
  model-backed decide agents). Schema errors are reported as V001.
- Judges: `type: judge` artifacts give typed verdicts
  `{verdict, score, reasons}` (a pass below `min_score` is a fail), cached in
  `.tuvl/judge-cache/` by `sha256(input ‖ judge content hash)` so re-runs are
  free and deterministic; `tuvl.runtime.judges.calibrate` measures agreement
  with the artifact's labelled examples. As guardrails they fail closed —
  `fail` → `guardrail_violation`, `uncertain` / unavailable → `error`
  (`judge_uncertain` / `judge_unavailable`) — and their tokens count toward
  the agent. A loop supervisor's `judge` reviews the trajectory every
  `every_n_iterations` (`on_violation`, `on_judge_error`). The 1.x guardrail
  `llm_judge` check is removed (validate points to judge artifacts).
- Loop fixes from the live support-triage demo: a failed `finish` ends as
  `error` (`parse_error`); when an approver edits a
  call's arguments the observation tells the model what ran (`requested` vs
  `executed`); each model turn has its own timeout with one retry, so a
  stalled provider no longer consumes the loop's whole budget.
- `tuvl test` (Test 2.0): runs `kind: Test` documents through the
  real runner in a throwaway in-memory database, offline by default. Mocks are
  checked against the agent's contract (a stale mock fails); `replay:` serves
  results from a pinned journal; unmocked `llm`, `loop`, `tool` and
  model-backed `decide` agents point to mocks, replay or `--live`, and `human`
  agents must be mocked. `expect` is evaluated structure → `output` (partial
  match) → TEL `assertions` → `judge` (cached; `--allow-uncertain`). Judges
  are calibrated before first use — untrusted ones are reported, `--strict`
  fails (V023). `--json`, `--only`. `tuvl runs pin <run_id>` writes a run's
  journal to `tests/fixtures/` via `GET /api/runs/{id}/export`. TEL
  `contains()` also tests an object's keys.
- Test `expect.wait: human | approval` (an unmocked human agent suspends the
  run) and `expect.path_includes`.
- Spec parsing (`tuvl.spec`): front matter, stable `#`/`##`
  anchors with content hashes (a section covers its sub-sections; whitespace
  edits don't move a hash), and deterministic extraction of `tuvl-example`
  blocks into `Test` documents with line-numbered errors.
- `tuvl codegen [<workflow>] [--check]` (deterministic): renders
  `agents/_generated/schemas.py` (typed inputs/outputs for every agent, trigger
  inputs, end names, referenced model variants); creates or **libcst-merges**
  `code` agent stubs — decorator, annotations, `async` and docstring follow the
  contract while the body and parameter names are preserved; prompt
  placeholders for missing `artifact://` prompts; `Test` files from spec
  `tuvl-example` blocks (stale generated tests removed, hand-written ones never
  touched); a `decide` rules skeleton for empty blocks. `--check` is the CI
  drift gate. New dependency: `libcst`.
- `tuvl lock [--check] [--no-mcp]`: `tuvl.lock` pins the tuvl
  version, AgentModel → model id, decision models (provider + package
  version), every `artifact://` reference (workflows and tests) → resolved
  version + sha256, judge models, and MCP tool input-schema hashes (listed
  live). `tuvl ship` fails on a missing or stale lock (V024) and its Dockerfile
  installs the locked tuvl version instead of floating with
  `--upgrade-package`. In production a loop logs `mcp.schema_drift` once per
  tool whose live schema differs from the lock (V014 W).
- `tuvl spec analyse <spec> [--model] [--apply [--only]] [--json]` (spec
  §17.3): the analysis model answers a structured `Plan` (never YAML); tuvl
  renders models, workflows (`pending`/`decide`/`human` agents, required
  `error` routes, reachable ends, policies), prose artifacts and the
  `<spec>.tasks.yaml` TaskPlan; validates with the plan applied and repairs at
  most twice on the errors the plan introduced; reports diff, notes, tasks,
  tokens and cost; applies the saved plan only on `--apply`. Re-analysis keeps
  implemented agents, existing models and task ids, and flags dropped tasks
  `obsolete` (new `Task.obsolete`). `ProjectConfig.spec.analysis_model`.
  Evaluation set of five reference specs (`tests/eval`, live with
  `TUVL_EVAL_LIVE=1`, nightly workflow).
- `tuvl spec status [<spec>] [--strict] [--no-tests] [--json]`:
  every TaskPlan task's status derived from the project — validation issues
  attributed to their workflow/agent/model, tests run offline, the lock
  checked — with `blocked`/`stale` overlays, obsolete tasks set aside and the
  remaining LLM-estimated hours. `tuvl spec diff` lists stale tasks and
  sections no task references. Analysis plans now target models and artifacts,
  keep task ids by title when a target moves, and drop judge/guardrail
  artifacts the model tries to write as prose.
- `tuvl runs list|get|tail|pin|replay` (`--url`/`--token`, `TUVL_URL` /
  `TUVL_TOKEN`) with a new `GET /api/runs` (newest first, `workflow`/`status`
  filters, the caller's own runs unless admin). `tail` follows the SSE stream
  and can start a run (`--workflow --payload`); `replay` re-runs pinned
  journals offline and fails when the end or output differ. **Removed:**
  `tuvl stream-watch` (use `tuvl runs tail`).
- `tuvl spec new <name>` writes a spec template.
- The `--json` outputs of `validate`, `test`, `runs replay`, `spec status`,
  `spec diff` and `spec analyse` are documented models
  (`tuvl schema export --kind cli`), snapshot-tested. `spec diff --json` is now
  an object: `{"specs": [...]}`.
- `tuvl init --preset gemini|openai|anthropic|ollama` writes current model ids
  for agents (`llms/default.yaml`) and analysis (`llms/analysis.yaml`,
  `config.yaml` `spec.analysis_model`); `-y/--yes` runs without prompts.
  `--sample` is now a 2.0 ticket-triage project with a spec, TaskPlan,
  generated tests and `tuvl.lock` that passes `validate --strict`,
  `codegen --check`, `lock --check`, `test` and `spec status --strict` as
  created (regression test runs the gate in subprocesses).
- `tuvl test`: `tool: db` agents run offline against the test database.
- `tuvl validate` no longer warns about a `config.yaml` without `dirs`.
- Commands given `-d <project>` from another directory now use that project's
  `.env` and directories (`use_project`); loading a project twice in one
  process no longer fails on already-defined model tables.
- `tuvl mcp [-d] [--allow-write]`: a stdio MCP server for coding
  agents. Read tools: `validate`, `spec_status`, `spec_diff`, `list_agents`,
  `get_contract` (with the generated class names), `explain_error`, `get_run`,
  `get_run_events`, `spec_analyse` (dry run), `codegen` (dry run), `test`.
  Write tools with `--allow-write`: `spec_apply`, `codegen_write`,
  `run_workflow`, `pin_fixture`. Refuses `TUVL_ENV=production`.
  `tuvl.validate.codes` holds the V-code table.
- Coding-agent skills for 2.0: `AGENTS.md` and 13 skills
  (`tuvl-spec`, `tuvl-plan`, `tuvl-task-loop`, `agent-code|tool|llm|loop|decide|human`,
  `tuvl-data`, `tuvl-test`, `tuvl-harden`, `tuvl-ship`) shipped with tuvl and
  installed by `tuvl init`; `tuvl skills update [--diff]` refreshes them, mirrors
  them to `.claude/skills/`, makes `CLAUDE.md` import `AGENTS.md`, and removes
  the nine 1.x skills.
- From the first P3 acceptance run (a coding agent built the refund spec to a
  green CI gate): `tool: db` `where` values take the column's type (a uuid
  string matches a uuid column; a bad value is a clear `tool_args_invalid`);
  analysis makes tasks with nothing to measure `manual` instead of leaving
  them `untracked` forever; skills document judge artifacts, calibration
  fixtures, guardrail checks and mocking db reads.
- From the KYC acceptance run: judge tasks the analysis model plans itself are
  dropped (tuvl derives one per acceptance bullet); a duplicate had become an
  unclosable manual task.
- Insight dev API v2 (`/dev/*`, dev mode): project summary, project files as
  text (YAML comments survive), validate / test / codegen / spec status, diff,
  new, analyse, apply in the CLI's `--json` shapes, schema export, canvas
  layout sidecar (`.tuvl/layout/<workflow>.json`). **Removed:** the `/dev/nodes`
  aliases and the YAML-parse-only `/dev/validate`.
- Insight: Spectrum, Lens and the Agents dashboard are gone, and so is the 1.x
  workflow canvas (it wrote 1.x YAML). Workflows is a YAML editor with inline
  validation and the workflow profile until the 2.0 canvas lands; the
  validation panel shows V-codes, lines and warnings.
- Insight **Runs** page: live run list with workflow/status filters, the
  journal timeline per agent (loop turns, tool calls with effects and
  arguments, decisions with their source, judge verdicts, supervisor
  actions), an approvals inbox with forms built from the human agent's
  outputs and tool approve / edit / reject, pause / resume / abort / steer,
  start a run, pin a run as a fixture and replay a workflow's fixtures
  (SAME/DIFF). Dev API: `POST /dev/runs/{id}/pin`, `POST /dev/runs/replay`.
- Insight **Specs** page (now the home page): spec list and template, a
  markdown editor, Analyse with a token estimate shown first, a plan review
  (summary, cost, notes, validation errors, tasks, per-file diff with partial
  apply) and the derived task board with stale/blocked badges that links to
  each task's target. `spec status --json` tasks carry their `target`.
- Reloading the project in a running server no longer fails with "Table …
  already defined" after a model-version toggle dropped a class (a model
  definition now replaces its stale table).
- Insight **workflow canvas** (2.0): the YAML stays the single source
  (comments kept); Start / agent / End nodes laid out left to right with
  positions in `.tuvl/layout/<workflow>.json`; agent cards by engine and
  determinism class (pending cards hollow) with contract, budget and
  guardrail chips and one outlet per signal (unrouted required signals in
  red); Decide (rules, model, threshold) and Loop (tools, approvals, caps)
  summaries; a task-oriented palette; a panel with Contract (types, upstream
  suggestions), Engine (decide rules table, YAML block), Budget, Governance and
  Routes tabs; Change engine that keeps the contract; drag to route; live
  validation of the unsaved draft (`POST /dev/validate/draft`) with issue badges,
  red input ports and a summary bar; a data-flow overlay. Canvas and YAML tabs
  edit the same text.
- Insight developer controls (dev mode only): breakpoints on canvas cards
  (dev runs pause before the agent; kept in `.tuvl/breakpoints.json`), step
  mode (pause before every agent and every loop tool call), view and edit the
  next agent's inputs while paused, then continue; Probe runs one agent live
  with hand-entered inputs. Dev API: `/dev/breakpoints/{wf}`,
  `/dev/runs/start {step}`, `/dev/runs/{id}/context`, `/dev/agents/probe`.
- Insight change-engine check: after swapping an agent's engine on the canvas,
  "Check vs fixtures" replays the workflow's pinned fixtures against the
  unsaved draft with that agent executing (everything else from the
  recording) and shows SAME/DIFF per fixture plus the before → after
  validate profile; "Generate stub" runs codegen when the new engine is
  `code`. Dev API: `POST /dev/change/check`; `run_test(live_agents=...)`.
- Insight judge editor (Artifacts page): model, rubric and thresholds; ask
  the judge on a subject (live, against the unsaved draft); mark its verdict
  right or wrong to save the subject under `fixtures/judge/` and append it to
  the calibration set; run calibration and see agreement vs `min_agreement`.
  Rules artifact editor with "which rule matches" for a sample context. Both
  can be created from a template. AI Models: `type: decision` models
  (provider `laya | jev | litellm`). Dev API: `/dev/judges/try`,
  `/dev/judges/calibrate`, `/dev/judges/label`, `/dev/rules/try`;
  `judges.from_document`, `judge_with`, `calibrate_with`.
- Insight browser tests (Playwright, `ui/e2e`): every page renders the
  `tuvl init --sample` project without page or console errors, plus the
  authoring exit flow — new workflow → change engine → save → breakpoint run →
  continue → pin fixture → edit rules → check SAME / DIFF. Run locally with
  `scripts/insight-smoke.sh`; CI runs it on every push (runner Postgres/Redis,
  no image pulls).
- MCP export: workflows with `trigger.mcp.enabled` are tools on
  `/mcp` (streamable HTTP, stateless). Tool input schema = `trigger.input`;
  the output is an envelope clients can validate — `{outcome: "completed",
  run_id, end, status, body}` (body typed as one of the 2xx end bodies) or
  `{outcome: "pending", run_id, state, approval?}` for a run that waits on a
  person/approval or outlives the call window; error ends are `isError`.
  `readOnlyHint` / `destructiveHint` derived from the workflow's strongest
  effect. Same Biscuit auth as REST plus scope `mcp:connect`; `tools/list`
  shows only the workflows the caller may run; a progress notification per
  started agent.
- OpenAPI from contracts: each trigger route documents its path/query
  parameters or JSON body from `trigger.input`, one response per end status
  with the body's schema (`outputs.<end>.type`, else inferred from the body
  template), and `202` with the run descriptor. `tuvl.contract.surface` is the
  shared source for OpenAPI and MCP.
- `tuvl ship` Helm chart: `split: true` deploys an `api` Deployment (the
  Service target) and a `worker` Deployment (`tuvl run --role worker`) scaled
  independently (`worker.replicaCount`, `worker.concurrency`); the default is
  one `--role all` Deployment. Pods carry `app.kubernetes.io/component`.
- Documentation for 2.0: a rewritten agentic manual and new subsystem docs —
  `runtime`, `engines`, `decide`, `loop-and-tools`, `judges`, `spec-driven`,
  `insight`, `api`, `cli` — plus updated `auth` and `observability`, README
  and contributor `AGENTS.md`. The 1.x step-kind docs are removed.
- Checkpoints keep real values (they are the resume state) and are redacted
  on export.

- Per-signal outputs: an agent's `outputs` may be keyed by its
  routed signals; data flow and type checks then use the set for the signal on
  each edge, so a consumer can require a value only some outcomes produce.

### Fixed (validate)

- The report table no longer strips `[...]` from messages (Rich read them as
  markup); 2.0 artifact references count as uses.

- `tuvl validate` silently ignored YAML files that failed to parse (their
  `kind` could not be read, so no validator owned them); they are now
  reported as errors, with a fix-it hint for the common flow-mapping mistakes.
- `POST /api/insight/spectrum/stream` — the Spectrum trace as Server-Sent
  Events (one `step` event per node, then a `final` event), with a
  `stop_after_step_id` breakpoint. Powers the Workflow Canvas test mode and the
  Spectrum page, which previously streamed over gRPC.
- `POST /dev/evaluate-trace` now reports `model_used`.

### Fixed

- `tuvl test` crashed in a plain install: `aiosqlite` (its in-memory
  database) was only a dev dependency. Found by smoke-testing the built wheels
  against the examples.
- `tuvl.lock` no longer records the litellm version for `provider: litellm`
  decision models — the model id is the pin, and a litellm patch release made
  `tuvl lock --check` fail on every fresh install. Plugin providers still pin
  their package version.
- `tuvl spec analyse` on an existing workflow merges instead of rebuilding it:
  the trigger (path, method, input), ends (status, body), metadata and other
  settings are kept, the plan only adds agents, models, new ends and policy
  keys it doesn't set, and differences are reported as notes. A workflow the
  plan doesn't change isn't rewritten, so its comments survive. Found by
  analysing the examples, where it would have changed public API paths and
  dropped response bodies.
- Spec analysis no longer writes artifacts (and tasks) planned for agents that
  are already implemented without them, and no longer turns an acceptance
  bullet that restates an example (case or punctuation aside) into a task.
- Spec analysis sees the project's vector collections (and is told they are
  not models), keeps acceptance tasks to bullets written in the spec's
  Acceptance section, drops tasks for artifacts the plan doesn't provide, and
  doesn't add an unpinned model next to a pinned one.
- `tuvl spec status`: an off-spine agent used as a loop tool is covered when
  its loop is (a test can't reach it any other way).
- `tuvl spec status`: an `end == 'x'` assertion task is covered by a Test's
  `expect.end: x`, and an agent a Test's run waits at (`expect.wait`) counts
  as covered.
- Replays and `tuvl test` runs no longer stop at Insight breakpoints or step
  mode (`TestRunner.dev_pause`).
- Insight "Change engine": switching to decide / human / loop moves the
  `default` route to the first new signal (those engines have none), drops
  `effect` for engines other than code/tool, and writes the preset's outputs
  when the agent has none.
- `POST /api/insight/spectrum` returned the final state without masking
  `secure: true` fields (per-step snapshots were masked); it is now masked.
- Clearing a user's name or phone to an empty string from Insight now
  persists (REST `PATCH /auth/admin/users/{id}` applies explicit empty
  strings; the gRPC codec dropped them).

### Version map

| Surface | Package | Version | Channel |
|---|---|---|---|
| Engine | `tuvl` | `2.0.0` | PyPI |
| Developer portal | `tuvl-insight` | `2.0.0` | PyPI (via `tuvl[standard]`) |
| TypeScript SDK | `@tuvl/client` | `2.0.0` | npm |
| Documentation | `tuvl.dev`, `tuvl.io/docs` | `2.0.0` | GitHub Pages |
| Marketing site | `tuvl.io` | `v2.0.0` | static |

---

## [1.0.1] — 2026-08-03

Patch release: correctness fixes only. No API or schema changes.

### Added

- Model fields accept generated-default literals `default: now`
  (`timestamp` / `timestamptz`) and `default: today` (`date`), mirroring the
  existing `default: uuid4`. Use them to opt a field into a server-generated
  value on create.

### Fixed

- **Nullable `uuid` / `date` / `timestamp` / `timestamptz` fields no longer
  receive a silent generated value on create.** The model loader treated *any*
  default-less field of these types as "auto-generate a value", so a nullable
  `uuid` foreign key persisted a dangling random UUID, and a default-less
  `date` / `timestamp` persisted `today` / `now()` instead of `NULL` — on every
  row created through ModelOp CRUD (raw-SQL nodes were unaffected, which is why
  the corruption stayed hidden). Generation is now limited to the cases where it
  is safe and intended: a `uuid` **primary key**, and the `created_at` /
  `updated_at` audit-column convention. Every other default-less field of these
  types now persists as `NULL` (or is required when declared `required: true`).

  **Migration.** Any field that (perhaps unintentionally) relied on the old
  implicit `today` / `now` / `uuid` now stores `NULL` — which is almost always
  what the YAML author already believed was happening, given these fields carry
  no default. To keep a generated value, opt in explicitly: `default: uuid4`,
  `default: now`, or `default: today` — or, for timestamps, rename the column to
  `created_at` / `updated_at`. `uuid` primary keys and `created_at` /
  `updated_at` are unchanged.

- CLI commands no longer emit the `Settings loaded` startup log. Constructing
  `Settings` on import logged at info level, so quick commands (e.g.
  `tuvl --version`) printed a log line alongside their output. The log moved to
  server boot — `tuvl run` / `tuvl dev` still log it — and the routine
  `Project config loaded` line dropped to debug.

## [1.0.0] — 2026-07-26

First official stable release. Establishes the SemVer baseline and folds in
scheduled triggers, an API-security hardening pass, and a full internal
quality sweep. Everything below is the state of the engine at first publish.

### Added

- **Scheduled workflow triggers.** `spec.trigger.schedule: "<5-field cron>"`
  (UTC, 1-minute granularity) runs a workflow on a schedule, alongside or
  instead of an HTTP `path`. Skip-on-miss (no catch-up); single-fire across
  workers via a Postgres advisory lock; scheduled runs execute with no
  principal. Knob `TUVL_SCHEDULER_ENABLED` (default on); single-tenant only.
  Authorable from the Insight workflow trigger panel.
- **Global CRUD kill-switch.** `spec.api.expose_model_crud: false` in
  `.tuvl/system.yaml` (`SystemConfig`) unmounts every auto-generated
  `/models/*` route — the routes are absent, not merely denied — leaving only
  workflow APIs. `TUVL_EXPOSE_MODEL_CRUD` overrides the file. Editable from the
  Insight Settings "API Access" section. Restart-required.
- **Per-model group ACLs.** `spec.access.{read,write,delete}_groups` on a
  `ModelDefinition` pins CRUD tiers to IAM groups: a caller needs the scope
  **and** group membership (`iam:admin` bypasses). Undeclared tiers cascade
  restrictively (write→read, delete→write).
- **`spec.trigger.public: true`** opts a workflow into anonymous access (see
  the default-deny change below). Workflow manifests expose the `public` flag;
  `@tuvl/client`'s `WorkflowManifest` carries it.
- `tuvl validate` / `tuvl ship` now discover config by the same recursive,
  `kind`-dispatched walk the runtime uses — YAML in any subdirectory and `.yml`
  files are validated, and `EmbeddingRegistry`/`EmbeddingConfig`,
  `CollectionRegistry`/`CollectionConfig`, `RedisConfig`, and
  `FederationProvider` are now checked. An unknown `kind:` is a validation error.
- `tuvl stream-watch --timeout` (default: no read-timeout on the event stream).

### Changed

- **BREAKING — workflow triggers deny by default in production.** Every trigger
  route (REST, the versioned `/{schema_version}/run/{name}` route, and gRPC
  `RunWorkflow`) now requires a valid bearer token by default, even when the
  workflow declares no `required_scope`/`required_group`. Anonymous access is an
  explicit opt-in via `spec.trigger.public: true`. Dev mode (`tuvl dev`) exempts
  unscoped workflows so quickstarts run tokenless. **Migration:** add
  `spec.trigger.public: true` to any workflow (e.g. user-registration endpoints)
  that must remain callable without a token; combining it with
  `required_scope`/`required_group` is a validation error.
- **Default engine port is now `8885`** (was `8000`) for `tuvl dev` and
  `tuvl run`, the Insight portal (`http://localhost:8885/insight/`), the `tuvl
  ship` container/Helm chart, and the Insight dev proxy. 8885 spells "TUVL" on a
  phone keypad (T·U·V=8, L=5) and avoids the crowded 8000/8080/8888 range.
  Override with `--port` or `TUVL_DEV_PORT`.
- **Semantic Versioning.** Releases follow SemVer (`MAJOR.MINOR.PATCH`):
  breaking changes bump the major, features the minor, fixes the patch.
- The REST and gRPC IAM surfaces are now thin adapters over one transport-neutral
  service (`core/auth/iam_service.py`) — identical behavior on both transports
  (see Security).
- Models without an explicit `spec.datasource` bind to the primary `DataSource`
  (the one with `metadata.primary: true`) rather than a hardcoded name, so a
  scaffolded project creates its tables out of the box.
- `tuvl ship` Dockerfiles float the engine to the latest release the project's
  `pyproject.toml` allows (`uv sync --upgrade-package tuvl`); other dependencies
  stay lockfile-pinned. `tuvl ship` warns when a kept `Chart.yaml` `appVersion`
  has gone stale against the build version.

### Fixed

- Diagnostic logs now go to **stderr**, keeping stdout clean for actual command
  output. Previously the log stream (including the import-time "Settings loaded"
  line) was written to stdout and interleaved with results — e.g. `tuvl --version`
  emitted a JSON log line before the version, breaking anything parsing it.
- `tuvl db generate-rls` / `check-rls` now load the target project, so tenant
  model tables appear (previously only system tables were emitted).
- A `ModelOp` database error now returns the workflow's declared error-route
  response instead of an unhandled 500, and no longer leaks the SQL statement or
  bound parameters into the error body.
- HumanInTheLoop suspension works under the `tuvl dev` session key (the dev
  principal is now a stable UUID).
- The Insight workflow editor no longer corrupts version-pinned
  `context: {models: [...]}` to `'[object Object]'` on save.
- `tuvl validate --strict` no longer false-warns on projects that legitimately
  have no custom node files.
- Per-model / rotated LLM credentials take effect immediately (resolved as
  per-call parameters instead of a process-global env mutation).
- The engine fails fast at startup when `TUVL_BISCUIT_PRIVATE_KEY` is missing in
  production, rather than booting and erroring on the first request.
- Crashed workers no longer leave phantom agent runs in the operator API
  (Redis mirror entries expire).

### Security

- Production default-deny on workflow triggers; per-model group ACLs; the CRUD
  kill-switch (above).
- REST/gRPC IAM parity closed two gRPC-only gaps: login now runs the same
  constant-time dummy-hash verify (no user enumeration by response timing), and
  `GetMe`/`RefreshToken` run the same token authorization checks (a token
  missing its `user()` fact is now rejected instead of silently accepted).
  Federation path sanitization and file I/O aligned to the hardened REST path.
- Anonymous callers get a uniform `UNAUTHENTICATED` for unknown, disabled, and
  auth-required workflows across REST and gRPC, so the workflow namespace can't
  be probed without a credential.
- No signing key, no boot (above); the dev-mode superuser shortcut hard-exits
  if enabled in a `TUVL_ENV=production` process.

### Internal / Quality

- Transport-neutral IAM service (REST+gRPC), a single shared step-execution loop
  behind `run()`/`run_streaming()`, and the 6,724-line Insight workflow editor
  split into a reviewable module tree. Validator and runtime share one config
  discovery + document normalization path. New: a protobuf wire-conformance test
  tying the hand-written TS gRPC codecs to the `.proto` definitions, an Insight
  vitest suite + CI job, and a scoped mypy ratchet. 648 engine tests + 133 UI
  tests.

### Version map

| Surface | Package | Version | Channel |
|---|---|---|---|
| Engine | `tuvl` | `1.0.0` | PyPI |
| Developer portal | `tuvl-insight` | `1.0.0` | PyPI (via `tuvl[standard]`) |
| TypeScript SDK | `@tuvl/client` | `1.0.0` | npm |
| Documentation | `tuvl.io/docs` | `1.0.0` | GitHub Pages |
| Marketing site | `tuvl.io` | `v1.0.0` | static |
