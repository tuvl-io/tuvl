# Environment variables

A tuvl project reads its environment in three ways: the engine's own settings (`TUVL_*`, `POSTGRES_*`),
`${VAR}` references in its YAML, and `os.environ` reads in its Python. `kind: EnvConfig` is where a project
says what it needs, so that `tuvl ship`, Insight and the production boot all agree.

## Declaring variables

```yaml
kind: EnvConfig
spec:
  variables:
    - name: GEMINI_API_KEY
      description: Gemini key for the triage model
      secret: true
      required: true
    - name: ESCALATION_SCORE
      description: Score above which a ticket escalates
      default: "0.8"
```

| Field | Meaning |
|---|---|
| `name` | The variable, such as `CRM_TOKEN`. |
| `description` | Shown in Insight and written above the variable in `.env.example`. |
| `secret` | A secret is declared, never given a value in YAML: its value lives in `.env` locally and in the cluster Secret. A secret cannot have a `default`. |
| `required` | A production server refuses to start while it is unset. `tuvl check system` fails on it in development. A required variable cannot have a `default`. |
| `default` | The value used when nothing sets the variable. Plain variables only; it also goes into the chart values. |
| `example` | Shown as the placeholder in Insight. |

Put it anywhere under the project (`config/env.yaml` is where Insight creates it). The order of
resolution is the engine's own: the real environment, then `.env`, then the declared default.
Knobs that `.tuvl/system.yaml` already holds (`spec.api.*`) stay there; the manifest describes a variable, it
does not replace a setting.

The engine's own variables (about seventy, among them `TUVL_ENV`, `APP_NAME`, `TUVL_SIGNING_KEY`, `POSTGRES_*`,
`TUVL_CORS_ORIGINS`, the limits `TUVL_MAX_BODY_BYTES`, `TUVL_HTTP_TOOL_MAX_BYTES`, `TUVL_RUN_RETENTION_DAYS` and `TUVL_WORKER_STALL_SECONDS`, the sign-in settings `TUVL_LOGIN_IP_FAILURES`, `TUVL_OAUTH_STATE_COOKIE` and `TUVL_SESSION_CACHE_SECONDS`, `TUVL_EXPOSE_ERRORS`, the first-boot `TUVL_BOOTSTRAP_ADMIN_*` and the OpenID provider's `TUVL_OIDC_*`, of which
`TUVL_OIDC_RSA_KEY` is secret) are built in, with a description and whether they are secret, so you declare only
your own. A test holds the list to the engine's settings: a setting that is not in it must be left out on purpose, with a reason (the `TUVL_DEV_*` ones that `tuvl dev` sets, and the older `TUVL_OAUTH_<PROVIDER>_*` ones). You may still declare one of them, for example as `required`, so that a deployment asks for it.

## What the project is checked against

`tuvl lint project` reads every `${VAR}` in your YAML (and the literal `os.environ[...]` /
`os.environ.get(...)` / `os.getenv(...)` reads in your Python outside `tests/`):

- **V045** the `EnvConfig` is malformed, or a variable is declared twice, or a secret or required variable has a default;
- **V046** a variable is used but declared nowhere, **once the project has an `EnvConfig`**;
- **V047** a variable is declared but nothing refers to it (warning).

A project without an `EnvConfig` is not held to V046 or V047, so adding the file is a choice.

## Insight

**Settings → Environment** (development only) lists the engine's variables, yours and every `${VAR}`
found in the YAML, each marked set, missing or undeclared.

- Saving writes the project's `.env` (created with mode 0600; your other lines and comments are kept).
- A secret's value is **write-only**: it is written, and never returned or shown again.
- A change reaches the dev server at its next start.
- **Declare** adds an undeclared variable to your `EnvConfig`.
- Insight warns when `.env` is not in `.gitignore`.

## Shipping

`tuvl ship` builds from the manifest instead of a models-only list:

- the Secret list it prints, and the comment in the chart's `values.yaml`, name every secret;
- non-secret variables with a `default` are written into the chart's `env:` block;
- `.env.example` in the archive carries each variable with its description, and a plain variable's default.

An existing `values.yaml` is kept unless you pass `--force`, as before.

A [plugin bundle](bundles.md) carries the variables as names and flags in its manifest
(`declared_env_vars`), never values: a host reads from it what it has to provide.

### Bundle keys

Each is read when the matching option is not given. The value is the base64 key, the path of a file holding it, or `env:NAME` (the key is read from the variable `NAME`).

| Variable | Option | Read by |
|---|---|---|
| `TUVL_BUNDLE_SIGN_KEY` | `--sign-key` | `tuvl ship --format bundle` |
| `TUVL_BUNDLE_ENCRYPT_TO` | `--encrypt-to` | `tuvl ship --format bundle` |
| `TUVL_BUNDLE_VERIFY_KEY` | `--verify-key` | `tuvl serve app --bundle` |
| `TUVL_BUNDLE_DECRYPT_KEY` | `--decrypt-key` | `tuvl serve app --bundle`, `tuvl verify bundle` |

These variables are never taken from a `.env` file. `tuvl serve app --bundle` reads the two it uses from the
process environment, not from `--env-file`.

## Production

A production server refuses to start while a variable declared `required` is unset, and names every one
that is missing. Models are checked the same way (a missing provider key stops the start); the
manifest extends that to any variable you decide the project cannot run without.

A bundle is served with the process environment plus `--env-file`; no `.env` in the current directory is used,
and a bundle carries none. It needs every required variable and `TUVL_SIGNING_KEY`.
An embedding host that calls `BundleRuntime` passes the environment itself, and no `.env` is loaded.
