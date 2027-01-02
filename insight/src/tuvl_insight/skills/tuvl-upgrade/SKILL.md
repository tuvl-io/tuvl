---
name: tuvl-upgrade
description: "Bring a tuvl project and its deployment from 2.0.x, 2.1.x, 2.2.x or 2.3.0 to 2.3.1: find what it uses, pin both packages, the changes of every version passed, database steps, verify, roll back."
---

# Upgrading a project to tuvl 2.3

`tuvl-install` moves the tool on this machine; this skill moves a project and its deployment. Work on a branch
(`git switch -c upgrade/tuvl-2.3`). Reading and checking run freely. Changing pins, installing, deploying and
changing a database each wait for the person's go (stop format in `tuvl-agent`); `tuvl approve spec` and
`tuvl upgrade self` are theirs to run in their own terminal. The full lists are in `CHANGELOG.md` under
"Read before upgrading from …" for each version passed.

## 1. Where the project stands (read-only)

Start with the command, run with the tuvl you are moving to (it reads the engine the project pins, so a 2.3 CLI
checks a project still on 2.2.0):

```bash
uvx --from "tuvl[standard]==2.3.1" tuvl upgrade project --to 2.3.1 --check   # or --json
```

It reports every point below that applies, with the file and line, as automatic, a file edit, or for a person.
Without `--check`, after the person's go, it applies the automatic group (pins, `uv lock`, skills, `tuvl.lock`) on
a clean git tree and runs the checks of §5. The rest of this skill is what each point means and how to do it by
hand; the greps below find the same things if the command cannot run.

```bash
tuvl --version                                          # the tool on this machine
grep -nE 'tuvl(-insight)?(\[[a-z,-]+\])? *[=<>~]' pyproject.toml
grep -A1 -E '^name = "tuvl(-insight)?"$' uv.lock        # what `uv sync` installs
grep -n '^tuvl:' tuvl.lock                              # what the lock was made with
grep -n 'tuvl==' deploy/Dockerfile                      # what the image installs
git status --short
```

Then what the project uses. Each finding names the rows of §3 and §4 to do; skip the rest.

```bash
grep -n '^ *deployment_mode:' .tuvl/system.yaml                         # [tenant] multi_tenant
ls federation/; grep -rln 'kind: OIDCClient' --include='*.yaml' .       # [federation]
grep -rlE 'type: *(guardrail|judge|rules|hook|mcp)\b' artifacts/        # [artifacts]
grep -rnE 'type: *(bigint|numeric)\b' models/                           # [columns]
grep -rnE 'type: *(uuid|date|timestamp|timestamptz)\b' models/          # [crud] with required: true
grep -rn --include='*.yaml' -A6 '^kind: Storage' .                      # [stores] provider: local, root
grep -rnE 'url: .*\{\{' workflows/                                      # [http]
grep -rlE '^kind: *(Workflow|ModelDefinition|Artifact|Test|AgentModel|DataSource|Storage|RoleSeed|EnvConfig|FederationProvider|OIDCClient)\b' deploy data idea --include='*.yaml'   # [moved]
grep -l '^status: approved' specs/*.md                                  # [specs]
grep -rn 'source: *shadow' tests/                                       # [shadow]
grep -rnE '^ +aborted:' workflows/                                      # [abort]
cat .tuvl/dev-telemetry.yaml; grep -rn TUVL_DEV_TELEMETRY .github/      # [telemetry]
grep -rn --include='*.yaml' 'roles:manage' .                            # [roles]
grep -rnE 'tuvl (approve|deploy|ship|generate code)|/dev/specs/' .github/ scripts/ Makefile   # [scripts]
grep -rnE '/auth/(admin|bootstrap)' ui/ scripts/                        # [iam-api] from 2.0.x
grep -rnE '^(from|import) tuvl\.(spec|specgen|taskrun|codegen|coding_agents|skills|review|audit|uispec|tui|devmcp|devtelemetry|testing|gitflow|gitutil|shipgate|shiparchive|validate|lock)\b' agents/ tests/ scripts/   # [imports] from 2.0.x
grep -rnE '(tuvl|[$][{]?[A-Za-z_]+[}]?"?) +deploy' .github/ .gitlab-ci.yml scripts/ deploy/ Makefile   # [deploy] without --prod, also through a variable
grep -rn --exclude-dir=specs '/auth/bootstrap' .github/ scripts/ docs/ deploy/ ui/ agents/   # [bootstrap]
grep -n -A3 '^  ui:' config.yaml; grep -n TUVL_UI_FRAME_ANCESTORS .env.example   # [frame] a UI and no such name
grep -rn '^enabled:' federation/                                        # [enabled] not true or false
find agents -type f -size +5M ! -name '*.py'                            # [large]
grep -rn -B4 -A4 'allowed_domains' federation/                          # [verified] microsoft without one tenant_id, or a provider of your own
grep -rnE '(tuvl|[$][{]?[A-Za-z_]+[}]?"?) +(run workflow|follow run)' .github/ .gitlab-ci.yml scripts/ Makefile   # [exit]
grep -rn 'take_invitation' agents/                                      # [delivery] a file that never reads `reason`
```

A missing folder is fine (no finding). Client code (the UI, other services) is read by hand for [crud], [abort] and [iam-api].

## 2. Pin 2.3.1 (the person's go)

1. Before the first 2.3 start against a database that matters, the person backs it up (`pg_dump -Fc`).
2. The tool: on 2.1.1 or later the person runs `tuvl upgrade self --to 2.3.1` (`tuvl upgrade self --to 2.3.1 --check`
   shows the plan); older: `uv tool install --force "tuvl[standard]==2.3.1"`. Undo: the same with the old version.
3. The project: `tuvl` and `tuvl-insight` release together, and the `standard` extra pins the matching
   `tuvl-insight`. In `pyproject.toml`:
   ```toml
   dependencies = ["tuvl>=2.3.1"]                           # keep extras it had: "tuvl[mcp]>=2.3.1"
   [dependency-groups]
   dev = ["tuvl[standard]>=2.3.1"]
   ```
   A pin written with `==` stays `==`. A project on a 2.3.0 beta moves its own `tuvl-insight` line (such as
   `>=2.3.0b7`) to `2.3.1` as well; from a 2.3.0 beta the command reports the three points that came with the
   final 2.3.0 ([deploy], [bootstrap], [frame]) and those of 2.3.1, the others were already in effect there.
   Delete `prerelease = "allow"` under `[tool.uv]` and the gone extras `codegen`, `test`, `tui`, `review`, `pdf`. Then `uv lock -P tuvl -P tuvl-insight`, `uv sync`; `uv run tuvl --version` shows `2.3.1`.
4. `tuvl update skills --diff`, then `tuvl update skills`; from here read the project's copy of this skill.
5. `tuvl generate lock`, once in every project (the automatic group does it): `tuvl.lock` records the tuvl version, so `tuvl verify lock` reports V024
   until it is regenerated. With [artifacts] their hashes change too.
6. A kept `deploy/Dockerfile` still installs the old version, and `tuvl ship` keeps it. Regenerate it with
   `tuvl ship --no-image --force` (rewrites `deploy/` and `.dockerignore`) and put your own edits back from `git diff`.

## 3. The changes, for every version passed

**2.0.x → 2.1.0**

| Finding | What changed | Do |
|---|---|---|
| [iam-api] | `/auth/admin/*` is the `iam` group, off in production (for `/auth/bootstrap` see [bootstrap]) | `tuvl iam` inside the deployment, or `iam` in `spec.api.expose` (keep `auth`) |
| [imports] | tooling moved from `tuvl.<name>` to `tuvl_insight.<name>` | change the import |
| `secure: true` in `models/` | secure fields are left out of CRUD answers without `<model>:read_secure` | grant that scope to roles that must read them |
| clients | `PATCH` with `null` clears a field; a JSON body over 1 MiB is `413`; `runs:read` reads every run of its tenant; sign-in answers `429` after wrong passwords | send only changed fields; review who holds `runs:read`; show `Retry-After` |
| bootstrap admin | passwords are 8 to 72 bytes | a longer `TUVL_BOOTSTRAP_ADMIN_PASSWORD` |
| [http] | `${VAR}` is read from the workflow's text only; a host from `{{ }}` must be public | `allow_private: true` for an inside host a value chooses |
| your own chart | readiness is `GET /ready`; new `tuvl_system_*` tables and run indexes are made at start | point readiness at `/ready` |

**2.1.0 → 2.1.1**

| Finding | What changed | Do |
|---|---|---|
| [scripts] with `tuvl deploy --prod` | without a terminal and outside CI (`CI=true`, `GITHUB_ACTIONS=true`) a deploy exits 3 and waits for `tuvl approve deploy` | a person approves each such deploy |
| `cryptography` pinned in `pyproject.toml` | needs `>=50.0.0` | lift the pin |

**2.1.1 → 2.2**

| Finding | What changed | Do |
|---|---|---|
| [specs] | an approval also covers `workflow:`; `tuvl lint spec` warns S017 and `tuvl ship` refuses the spec until it is approved again | the person runs `tuvl approve spec specs/<file>.md` in a terminal, or **Approve** in Insight and types the six-digit code the `tuvl dev` terminal shows |
| [specs] | the ship gate for approved specs also stops on a missing task list, a step without a task, an agent or workflow no spec lists, a missing workflow or model; `tuvl verify spec` adds R001 (undeclared HTTP trigger, schedule, `public`, MCP export), R007 (decide rules) and S001 (code block in `# Data` / `# Flows`) | add the tasks; add `schedule <cron>`, `public` or `mcp` to the spec's `Trigger:` line; align the rules |
| [scripts] | `tuvl approve spec` and the Insight approve route need a person; `tuvl ship --json` needs `--format bundle`; `--review-blocking` fails a review that could not finish | approvals by a person; drop `--json` |
| [artifacts] | guardrail `json_schema` applies `additionalProperties`, the length, range and item limits, `pattern`, `const`; `oneOf`, `anyOf`, `format`, `$ref` and the rest stop the load | `tuvl lint project` names the keyword: rewrite with supported ones |
| [artifacts] | `artifacts:write` uploads prose only; a pack's artifact wins over an upload | structured uploads with `iam:admin`, or ship them in the project |
| [crud] | `/models` create answers `422` when a required `uuid`, `date` or `timestamp` is left out; optional ones stay empty | clients send them, or the field gets `default: uuid4`, `now`, `utcnow` or `today` |
| [stores] | a local store's `root` must be under `./data/`, hidden or outside the project; lint does not report it, the start stops | move the files under `./data/` and change `root` |
| [moved] | documents under `data/`, `idea/` and the top-level `deploy/` are not loaded | move them into the project's own folders |
| `tuvl ship` | refuses `deploy/Dockerfile.dockerignore`, symbolic links in shipped folders and a store root in a shipped folder; archive and bundle stop when `uv lock --check` fails | delete the file, copy the link's target, move the store, `uv lock` |
| [http] | a value fills only the URL part it is in: `url: "{{ url }}"` is refused (write the scheme); a path value is one encoded segment (`..` refused); a query value is one value | write scheme and host; one `{{ }}` per segment; extra parameters under `query:` |
| [http] with `https://{{ host }}/…` | `${VAR}` in the url or headers is `destination_refused` when values make up the host under no domain the workflow names | name the domain: `https://{{ tenant }}.api.example.com/…` |
| [shadow] | a Test expecting `source: shadow` is refused at load | expect `rule#<n>` (or `rules`) |
| [abort] | pause or steer after an abort is `409`; an operator abort ends the run `aborted` and no longer takes an `aborted` route (a loop supervisor's still does) | clients handle `409`; nothing relies on `aborted` routes for operator aborts |
| fixtures | run exports and `tuvl pin run` write `*****` for secure input, output and error | re-pin a fixture that needed a secure value |
| [tenant] | a production start refuses missing tenant policies and a superuser or `BYPASSRLS` role | §4 |
| [columns] | `bigint` is `BIGINT`, `numeric` exact `NUMERIC`; existing columns keep their type until altered; Python reads `numeric` as `Decimal` | §4; in `agents/*.py` convert before mixing with `float` |
| [telemetry] | a token from `TUVL_DEV_TELEMETRY_TOKEN` also needs `TUVL_DEV_TELEMETRY_SERVER` (the file's `server`); `token_env` is gone | set both in CI's own environment |
| [roles] | a `roles:manage` holder manages only roles they hold; enabling a disabled role takes an administrator | `tuvl iam roles add-user <role> <email>` for each manager |
| `url`, `ssl`, `statement_cache_size` in `datasources/` | a connection `url` now wins over `host`/`port`; `pooling.ssl` and `statement_cache_size` apply | check the `url` is the one meant |
| deploy approvals | they need an audit ledger that verifies; 2.1.1 approvals do not count | `tuvl verify audit`; approve again |
| `parallel` steps | branches are linted | `budget.max_tokens` and `budget.timeout` on `llm` branches |
| [federation] | a duplicate provider file is ignored, unknown `spec` fields warned | delete leftover `federation/*.yaml.yaml` |
| coding agents | agents and Insight jobs get a chosen environment | variables an agent needs go under a prefix listed in `docs/coding-agents.md` |
| log queries | `postgres.engine.building` has one `where` field | query `where` |

**2.2 → 2.3**

| Finding | What changed | Do |
|---|---|---|
| [deploy] | plain `tuvl deploy` goes to the project's development sandbox, no longer to production | add `--prod` where production is meant; `--archive` and `--bundle` imply it, `--login` and `--logout` need nothing |
| [bootstrap] | a production server never serves `POST /auth/bootstrap`, even with `iam` exposed | the person sets `TUVL_BOOTSTRAP_ADMIN_EMAIL` with `TUVL_BOOTSTRAP_ADMIN_PASSWORD` (or `…_PASSWORD_FILE`) for the first start, or runs `tuvl iam reset-admin <email>`; nothing when an administrator exists |
| [frame] | the web UI of a bundle is refused in a frame of another site | only if one shows it: the person sets `TUVL_UI_FRAME_ANCESTORS` to that site's origin (`scheme://host[:port]`, comma-separated) |
| [enabled] | a `FederationProvider` loads only when `enabled` is `true` or `false`, also as text or from `${VAR:false}`; before, everything but the boolean `false` meant on, `"false"` too | write what is meant |
| [large] | `tuvl ship --format bundle` packs the non-Python files under `agents/` and stops on one over 5 MiB (`resource_too_large`) | keep large files out of `agents/` |
| OpenID provider (`kind: OIDCClient` or `TUVL_OIDC_ISSUER`) | `tuvl lint project` warns about a workflow any signed-in person may start, and `--strict` counts it: the gate can turn red | `required_scope` or `required_group` in each workflow's `metadata`; the person says who may start it |

**2.3.0 → 2.3.1**

| Finding | What changed | Do |
|---|---|---|
| [verified] | a sign-in through a provider with `allowed_domains` needs an address the provider verified; Microsoft sends no such claim | the person sets `tenant_id` to the organization's tenant: with `common`, `organizations` or `consumers` every sign-in is `403` (`auth.federation.domains_need_tenant` in the log); a provider of your own must send `email_verified` |
| [federation] | a verified sign-in joins an existing account only when the account's own address is verified | an account that a sign-in with an unverified address made answers `403` to another provider: an administrator vouches for it (`PATCH /auth/admin/users/{id}` with `{"email_verified": true}`) or deletes it |
| [exit] | `tuvl run workflow` and `tuvl follow run` exit 1 for `aborted` and `compensated` too; `tuvl serve app --bundle` exits 3 when the startup fails | a script that goes on after such a run on purpose says so (`\|\| true`, or it reads `tuvl show run --json`) |
| [delivery] | the agent of `TUVL_OIDC_INVITE_WORKFLOW` also gets the links of people who have a password | read `reason` from `take_invitation` (`invitation`, `reset`, `forgot`) and word the message for each |
| `ctx.http`, `use: http` | the shared HTTP clients keep no cookies between calls | pass a `Cookie` header where a call needs one |
| a caller's `file` input | a reference sent as a value is refused at every trigger, nested in a list too; a `json` input is not checked | callers upload (`multipart/form-data`); declare a file as `file` |
| coding agents | an agent tuvl starts gets no variable that only the project's `.env` sets, its own account key included | the person sets the agent's key in their shell, or signs in to the agent |
| `tuvl init` in a project's folder | it changes no file that is there | `tuvl update skills`, `tuvl use agent` and `tuvl set dev-telemetry` bring those up to date |
| clients | `503` (it was `500`) when Redis, as the session store, cannot be reached; `POST /auth/token` answers `422` to control characters | treat `503` as "try again", not as signed out |
| `tuvl deploy --admin-email` | the new administrator's password is shown when the deployment starts, not at the end | keep that output |
| log queries | the message of `executor_crashed` starts with the exception's type and holds only the first line of a database error | change a query that matched the old text |

New and optional: `tuvl ship --format bundle`, a central IAM (`TUVL_OIDC_ISSUER`) and `provider: tuvl` (see `tuvl-ship`); from 2.3.1 forgot and
change password (`ui-auth`; a central IAM sends the links with `TUVL_OIDC_INVITE_WORKFLOW`).

## 4. Database and deployment (the person's go, backup first)

- Made at start, nothing to do: the `tuvl_system_oidc_*` tables and `email_verified` on users, and from 2.3 the
  directory tables (`tuvl_system_iam_directories`, `tuvl_system_oidc_client_directories`), the invitations table and
  the new columns on users and on a provider's role table, and from 2.3.1 the `reason` column of the invitations table; the database role
  needs the right to create them.
- [tenant]: before deploying 2.2 or later the person applies `tuvl generate rls -o rls.sql` with `psql`, and the app connects as
  a role that is neither superuser nor `BYPASSRLS`; `tuvl verify rls` checks both. When a release adds a model, the
  first start creates its table and stops: apply the SQL again and start again.
- [columns]: start the new version (staging first). The log has one `models.column_type.differs` per column, with a `hint` such
  as `ALTER TABLE "ledger_entries" ALTER COLUMN "views" TYPE BIGINT`. Run each in a maintenance window: it rewrites
  the table under an exclusive lock. Until then the app runs on the old types.
- Deploy after §5 passes: `tuvl ship`, or `tuvl deploy --prod` (it waits for `tuvl approve deploy`; plain `tuvl deploy` only tries the working folder in a development sandbox).

## 5. Verify

Commit first (`tuvl ship` refuses a dirty tree without `--allow-dirty`), then:

```bash
tuvl check system
tuvl lint spec
tuvl lint project --strict
tuvl run tests
tuvl verify spec --strict
tuvl verify lock
tuvl ship --no-image             # the gate, lock, extras and image contents; writes deploy/, builds nothing
tuvl dev --no-tui --no-browser   # stop it once it is up
```

Read every `WARN` and `ERROR` in the `tuvl dev` log (and in the first production start): `models.column_type.differs`,
`rls.not_enforced`, `runtime.runs.will_fail` (runs waiting on a changed workflow), `auth.federation.duplicate_provider`,
`auth.federation.unknown_fields`, `auth.federation.domains_need_tenant`, `storage.prefix.no_trailing_slash`, `iam.email.duplicates`. A start that stops names
the file or setting. Report what passed and what waits for the person.

## 6. Roll back

- Code and pins: revert the upgrade commits (`pyproject.toml`, `uv.lock`, `tuvl.lock`, `deploy/`, specs, skills) and
  `uv sync`; the tool: `uv tool install --force "tuvl[standard]==<old>"`. Approvals made since go with the revert.
- Database: 2.1 ignores the new tables and the `email_verified` column (it has a default). After an
  `ALTER … TYPE` or applied RLS policies, the way back is the backup from §2.
