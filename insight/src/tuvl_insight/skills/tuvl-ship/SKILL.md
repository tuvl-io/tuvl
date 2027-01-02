---
name: tuvl-ship
description: "Prepare a tuvl project for production: lock, the CI gate, tuvl ship and the extras an image installs, IAM on a fresh database, EnvConfig, probes and tuvl deploy --prod."
---
# Shipping

1. `tuvl generate lock` — pins the tuvl version, model ids, artifact hashes, judges and MCP tool schemas.
   Commit `tuvl.lock`.
2. The CI gate (all must pass):
   ```bash
   tuvl lint spec && tuvl lint project --strict && tuvl generate code --check && tuvl verify lock && tuvl run tests --strict && tuvl verify spec --strict && tuvl list tasks --strict && tuvl review code --strict
   ```
   A CI checkout has no `.env`: give `POSTGRES_PASSWORD`, and every other `${VAR}` without a default, a placeholder in the job (the gate opens no
   connection). `tuvl init --ci` writes it into a new CI file; add it to an existing one by hand.
3. `tuvl ship [--no-image] [--format image|archive|both|bundle] [--push] [--extra NAME] [--force] [--allow-incomplete] [--allow-dirty]` validates, refuses a missing or stale lock
   (V024), writes `deploy/Dockerfile` and a Helm chart, then builds the image.

After any engine upgrade, run `tuvl generate lock` once: the lock records the tuvl version (and from 2.2.0 structured artifacts hash differently).
Developer telemetry in CI needs both `TUVL_DEV_TELEMETRY_TOKEN` and `TUVL_DEV_TELEMETRY_SERVER` (the address in
`.tuvl/dev-telemetry.yaml`) in the job's own environment.

## What the image installs
`tuvl` itself is lean. These features are extras, and `tuvl ship` installs only the ones the project uses:

| Extra | Installed when |
|---|---|
| `mcp` | a `use: mcp` tool, a loop MCP server, or a workflow with `trigger.mcp.enabled` |
| `redis` | a `kind: DataSource` with `type: redis`, or `agents/*.py` imports `redis` |
| `vector` | a Collection or Embedding document, `tuvl.data_search`/`tuvl.data_ingest`, or an import of `pgvector` |
| `otel-grpc` | `.tuvl/telemetry.yaml` sets `otlp_protocol: grpc` |

`codegen` and `test` are development extras and never reach an image. Providers, storage (S3, Azure, GCS)
and every model provider need no extra.
- `tuvl ship` prints the extras it chose and why, and records them as the image label `io.tuvl.extras`.
  If a feature is turned on in a way the scan cannot see (for example by an environment variable), pass
  `--extra NAME`.
- It stops when `agents/*.py` imports a package `pyproject.toml` does not declare: `uv add <package>`.
  Declared packages that no agent imports are listed, not removed.
- A kept `deploy/Dockerfile` that lacks an extra the project now needs stops the ship: use `--force`
  (a changed `values.yaml` and chart are kept unless forced too).
- A feature used without its extra fails with `pip install 'tuvl[name]'`; `tuvl[standard]` installs all
  of them plus Insight for development.

## Plugin bundles
From tuvl 2.2.0 (check with `tuvl --version`). `tuvl ship --format bundle --sign-key <file> --encrypt-to <host.pub>`
runs the same gate and writes `dist/<name>-<version>.tuvlpkg`: the runtime contracts, `code` agents and locks, signed and encrypted.
- It needs a signing key, and either a recipient (`--encrypt-to`) or `--no-encrypt`. Use `--no-encrypt` only when the
  person asks for an unencrypted bundle.
- Keys come from `tuvl generate key --type bundle-sign` (and `bundle-encrypt`) with `--write`; keep private keys outside
  the project and never print or commit them.
- A hardcoded credential or a symlink stops the ship: use an `${ENV_VAR}` reference, do not work around the scan.
- `tuvl verify bundle <file> --verify-key <sign.pub>` checks one; `tuvl serve app --bundle <file> --verify-key …` runs it in
  production mode (exit 3 when the startup fails).
- Before shipping, look with the `tuvl serve mcp` tool `bundle_preview`: the files that would be packed, the variable names and
  the outbound hosts, with nothing signed or written. `verify_bundle` checks a signature without a private key.
- **Signing waits for the person.** It uses their private key, and the host trusts what it signs: show the stop format and let
  them run the ship, or wait for their go. Serving a bundle runs its code: only one whose signer the person trusts.
- Bundle key variables (`TUVL_BUNDLE_*`) come from the options or the shell, never from a `.env`, and a served bundle takes
  nothing from the `.env` of the directory it is started in (use `--env-file`).
- On a host with its own `CodeExecutor`, secret values in `code.with` arrive masked unless that executor asks for them.

## Production rules
- Production refuses dev keys and needs a real signing key (`TUVL_SIGNING_KEY`, from `tuvl generate key`); triggers require a token unless
  `trigger.http.public: true`.
- No `pending` agents may remain (V010) — `tuvl list tasks` shows them as `todo`.
- Local-disk storage stores get a volume in the chart; cloud stores need none. A trigger with `upload` needs its store's credentials in the
  deployment's environment like any other storage.
- Webhooks (`spec.webhooks`) are off until the server runs with `TUVL_WEBHOOKS_ENABLED=true`: without it nothing is queued or sent, whatever the
  workflows declare. Set each `${ENV}` url and secret in the deployment too; a delivery whose variable is unset is retried until you do.
- A browser app on another origin is blocked unless `spec.api.cors_origins` lists its origin. `.tuvl/system.yaml` goes into the image, so origins written there ship with it;
  `TUVL_CORS_ORIGINS` in the chart's `env:` overrides them per environment. Nothing is allowed by default.
- A production server mounts only what it needs: no Insight or dev routes, and the OpenAPI pages and admin routes are off unless exposed.
  The IAM admin API (`/auth/admin/*`) is the `iam` group and is off: manage users and roles with `tuvl iam` inside the
  deployment, or add the group to `spec.api.expose` / `TUVL_API_EXPOSE` (the list replaces the default, so keep `auth`).
  `POST /auth/bootstrap` is never mounted in production, even with `iam` exposed: make the first administrator with
  `TUVL_BOOTSTRAP_ADMIN_EMAIL` and `TUVL_BOOTSTRAP_ADMIN_PASSWORD`, or `tuvl iam reset-admin` (it also ends that person's sessions and open
  set-password links).
- A central tuvl IAM (2.2.0+, `docs/sso.md`) needs `TUVL_OIDC_ISSUER` (its public https address), `TUVL_OIDC_RSA_KEY`
  (`tuvl generate key --type oidc-rsa`) and each `OIDCClient` secret in the cluster Secret, and runs single-tenant. An app that signs in
  through one (`provider: tuvl`) needs its client secret, `TUVL_OAUTH_BASE_URL` and `TUVL_OAUTH_UI_REDIRECT_URL`; keep
  `TUVL_TOKEN_TTL_SECONDS` short (900) so a role change there arrives within one refresh. `tuvl iam publish-roles` resends its roles.
- A central IAM sends set-password links (invitations, a client's password link, "Forgot password?") only with `TUVL_OIDC_INVITE_WORKFLOW` set to
  a workflow without a public trigger: without it those calls answer `409` and the sign-in page shows no link. Its agent reads `reason` (`agent-code`).
- A federation file with `allowed_domains` signs in only an address the provider verified (from 2.3.1). For Microsoft set `tenant_id` to your own
  tenant: with `common`, `organizations` or `consumers` every sign-in is `403` and the log says `auth.federation.domains_need_tenant`. A provider of
  your own must send `email_verified`.
- IAM in a fresh database: keep the starting roles in a `kind: RoleSeed` file (`tuvl iam export --out iam/roles.yaml` writes it from
  development), and set `TUVL_BOOTSTRAP_ADMIN_EMAIL` and `TUVL_BOOTSTRAP_ADMIN_PASSWORD` (or `_PASSWORD_FILE`) in the cluster Secret. They are
  applied once in the life of a database; later changes go through `tuvl iam` (`tuvl iam check` reports drift from the seed).
- Declare the project's own variables in a `kind: EnvConfig` file (`config/env.yaml`): a `required` one that is unset stops a
  production boot, a `secret` one never has a value in YAML. Once the file exists, `tuvl lint project` requires every `${VAR}` to be
  declared (V045–V047); `tuvl ship` prints the secrets the deployment needs and writes the plain defaults into the chart.
- Probes: `GET /health` for liveness, `GET /ready` for readiness (`503` while starting, while the database does not answer, or while
  shutting down); the chart uses both.
- A workflow naming a disabled or undefined model is refused with the reason (HTTP 409), not run.
- A production server stops at start on a project file, `config.yaml` or `.tuvl/system.yaml` that does not parse, and in
  multi-tenant mode on a tenant table without its policy: apply `tuvl generate rls` before the deploy.
- `/api/artifacts` with `artifacts:write` uploads prose only (prompt, steering, skill); a guardrail, judge, rules, hook or MCP
  server takes `iam:admin`, and nothing replaces an artifact that ships with the project or a pack (`409`).
- A `roles:manage` holder without `iam:admin` changes only roles they hold themselves.
- `tuvl deploy --prod` ships the project as an archive (or a signed bundle) and deploys it to production on a tuvl cloud (cloud.tuvl.io by default) with a client token; plain `tuvl deploy` sends the working folder to a development sandbox instead, and stops with exit 2, before packing anything, on a platform that has none
  (`TUVL_CLIENT_TOKEN`, standard input or `tuvl deploy --login`; never an argument). The backend is served at `api.<name>`; a `ui/` folder with an `index.html`
  is deployed too, on `<name>` (`--ui FOLDER`, `--no-ui`, `--ui-only`). To run it yourself instead, deploy the chart
  that ship writes with `helm`.
- With `--admin-email` the new administrator's password is printed once, when the deployment starts (also with `--no-follow`), and the cloud keeps no
  copy: hand that output to the person at once.
- From tuvl 2.1.1, `tuvl deploy --prod` (and a plain `tuvl deploy`) run by a coding agent, or with no terminal outside CI, exits 3 and prints
  `tuvl approve deploy <digest>`. A person runs that in their own terminal; relay the line and wait. Never set `CI` or
  change the shell's variables to get past it, and never set `TUVL_AGENT_APPROVALS` or edit `agent_approvals` in
  `.tuvl/agent.yaml`: only the person hands the deploy approval to an agent, and then both go straight through.
- `tuvl publish` (from 2.3) sends a signed bundle to a host's version store and deploys nothing, for a release tag's CI:
  a publish key in `TUVL_PUBLISH_TOKEN`, the host in `TUVL_CLOUD_URL`, the host's bundle key in `--encrypt-to` and
  `--recipient-key-id`. A tag must be `v<version>` of `pyproject.toml`, or with `--version-from-tag` the tag is the version
  (no version commit); let the person tag it; never make or ask for a publish key yourself.
