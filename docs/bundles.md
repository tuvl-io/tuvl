# Plugin bundles (`.tuvlpkg`)

`tuvl ship --format bundle` packages a validated project as a **signed, encrypted plugin bundle**: only
the runtime contracts, the Python `code` agents and the dependency locks, plus a static manifest that
describes them. A host that runs bundles checks the signature and the payload hash before it decrypts
anything, so a bundle can travel through untrusted storage.

```bash
tuvl generate key --type bundle-sign --write -o ~/.tuvl/keys/sign        # Ed25519: sign.key, sign.pub
tuvl generate key --type bundle-encrypt --write -o ~/.tuvl/keys/host     # X25519 (the host keeps host.key)

tuvl ship --format bundle --sign-key ~/.tuvl/keys/sign.key \
  --encrypt-to ~/.tuvl/keys/host.pub --recipient-key-id host-2026-q4 --json

tuvl verify bundle dist/refund_flow-0.1.0.tuvlpkg \
  --verify-key ~/.tuvl/keys/sign.pub --decrypt-key ~/.tuvl/keys/host.key
```

Keep private keys outside the project. A key option takes a file holding the base64 key, a base64
literal (public keys), or `env:NAME`. The `TUVL_BUNDLE_*` variables are never taken from a `.env` file, and
`tuvl verify bundle` reads nothing from one.

## What ship requires

- **A signing key.** `--sign-key`, or `TUVL_BUNDLE_SIGN_KEY`. Without one nothing is written.
- **A decision about encryption.** `--encrypt-to` (or `TUVL_BUNDLE_ENCRYPT_TO`) encrypts the payload;
  `--no-encrypt` writes it in the clear on purpose. With neither, the ship stops.
- **The usual gate**: validation (`--strict` fails on warnings, `pending` agents are errors), a current
  `tuvl.lock`, declared imports for `agents/*.py`, the spec gate, a clean git tree, and a current
  `uv.lock` (`--allow-unlocked-deps` lets a missing or stale one through).

`--recipient-key-id` names the recipient key in the envelope (default: its fingerprint).

**The version a bundle carries** is `[project].version` of `pyproject.toml`, unless one of two options sets it. The
file and the lock files inside the payload stay as they are; the version goes into the manifest's `project.version`,
the envelope's `project_version`, the default file name (`dist/<name>-<version>.tuvlpkg`) and the audit entry.

- `--project-version TEXT` names it. A version starts with a digit, then letters, digits and `. + _ -`, at most 40
  characters (`^[0-9][A-Za-z0-9.+_-]{0,39}$`); anything else is refused with `bad_version`.
- `--version-from-tag` takes it from the tag: `--tag` without its leading `v`, or on a GitHub Actions tag build
  `GITHUB_REF_NAME`. With no tag, a tag that is not `v` and a valid version, or together with `--project-version`, it
  is refused (`no_tag`, `bad_tag` or `bad_version`, `version_conflict`).

Without either option a tag that is given must be `v<version>` of `pyproject.toml`. `--tag` names the release tag for
a bundle (for the other formats it keeps naming the image). `tuvl ship` reads the build's own tag from the environment
only with `--version-from-tag`, so a plain ship on a tag build records no tag; `tuvl publish` always reads it. Both options are for bundles: with `--format image`,
`archive` or `both` they are refused (exit 2).

**Where it was built from** goes into the manifest as [`source`](#bundle-manifestjson): the full commit of `HEAD`, when
the working tree is clean at it (`--allow-dirty` on a changed tree records none), and the tag. A tag that exists in the
repository must point at `HEAD`, or the ship stops with `tag-not-commit`; a tag that does not exist there is taken as
given. A bundle built outside git and without a tag has no `source`.

`--json` prints one object on stdout and nothing else; progress, the validation report and errors go to
stderr. `--json` is for bundles only: with `--format image` or `archive` it is refused (exit 2).

| Field | |
|---|---|
| `output_path` | the `.tuvlpkg` written |
| `format` | `tuvl.bundle/v1` |
| `encrypted` | whether the payload is encrypted |
| `payload_sha256` | sha256 of the payload entry as stored (ciphertext when encrypted) |
| `content_sha256` | sha256 of the plain `payload.tar.gz`, the same for the same files |
| `signer_key_id`, `recipient_key_id` | key fingerprints / names (`recipient_key_id` is `null` unencrypted) |
| `tuvl_version` | the tuvl version pinned in `tuvl.lock` |
| `extras` | the tuvl extras the project needs |
| `has_code_agents` | whether any `@agent` function was found |
| `file_count` | files in the payload, the manifest included |
| `source` | what the manifest records of where the bundle was built from (`commit`, `tag`); absent when it records nothing |

A failure prints `{"ok": false, "error": {"code": …, "message": …}}` and exits 1.

## What enters the payload

Only these, and only as regular files (a symlink anywhere stops the ship):

- `pyproject.toml`, `tuvl.lock`, `uv.lock`, `config.yaml`, `.tuvl/system.yaml`, `.tuvl/telemetry.yaml`
- every YAML file whose documents are all runtime kinds: `Workflow`, `ModelDefinition`, `AgentModel`,
  `DataSource`, `RedisConfig`, `EmbeddingRegistry`, `EmbeddingConfig`, `CollectionRegistry`,
  `CollectionConfig`, `FederationProvider`, `OIDCClient`, `RoleSeed`, `EnvConfig`, `Artifact`, `Storage`,
  `SystemConfig`, `TelemetryConfig`, `ProjectConfig` (a file that mixes these with other kinds stops
  the ship)
- the app's schema migrations, `migrations/*.sql` (see [migrations](migrations.md))
- prose artifacts `artifacts/**/*.md`
- `agents/**/*.py` and the project modules agent code imports (followed transitively)
- every other regular file under `agents/` (fonts, templates and the like), so code that reads
  `Path(__file__).parent / "_fonts" / …` finds them in the bundle; hidden files, caches and the development
  files below are left out, one file may be at most 5 MiB (the error names it), and a file that should not
  ship belongs outside `agents/`

Never: `.env*`, keys and certificates (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*signing_key*`,
`id_ed25519*` — one among the collected files stops the ship), `idea/`, `specs/`, `tests/`, `fixtures/`,
`deploy/`, hidden directories (`.agents/`, `.claude/`, `.git/`, `.github/`, `.venv/`, …), caches,
`dist/`, `build/`, `env/`, `venv/`, `node_modules/`, `AGENTS.md`, `CLAUDE.md`, `README.md`, `RUN.md`,
`run.sh`, `Dockerfile`, and `Test` / `TaskPlan` documents. These directory names are skipped at any
depth; `tuvl ship` lists each skipped directory below the top level that holds runtime files, such as
`workflows/build/`.

Before packing, every collected text file is scanned for hardcoded credentials (`sk-…`, `sk_live_…`, `AKIA…`,
`AIza…`, `ghp_…`, `xox…-`, private key blocks), and a key such as `password`, `api_key`, `secret` or `token` that
holds a value instead of a `${VAR}` reference also counts (in a workflow, only where values are sent: `with`,
`headers`, `auth`, `env`). A match stops the ship and names the file and the line or key, not the value; use an
`${ENV_VAR}` reference instead. A file under `agents/` that is not UTF-8 text (a font, an image) is not scanned. The scan knows
these forms only: it is a safety net, not a guarantee.

Agent code is read with `ast.parse` only. Nothing in the project is imported or run while bundling.

## A web UI in the bundle

A project's browser UI, a folder of static files with `index.html` at its top, travels in the bundle when
`config.yaml` names it; without the setting nothing changes:

```yaml
kind: ProjectConfig
spec:
  ui:
    dir: ui        # a folder inside the project: no `..`, not reached through a link
```

`tuvl ship --format bundle --ui DIR` takes another folder (relative to the project) and `--no-ui` leaves the UI
out. The folder ships as it is, with no build step, and the same files `tuvl deploy --prod` would send: every regular file
except hidden files, links, `serve.py` (the dev proxy), `tests/`, `specs/`, `node_modules/`, `__pycache__/` and
`Thumbs.db`. In the payload the files sit under `ui/`, whatever the folder is called; they are hashed in
`file_hashes`, count toward the 2000-file and 50 MiB limits like any file (ship checks both before it writes), text
files are scanned for credentials and a key file stops the ship, as above. The ship also stops when the folder has
no `index.html` at its top, when a UI path starts with a segment the engine answers itself (`admin`, `api`, `auth`,
`dev`, `health`, `insight`, `mcp`, `models`, `oidc`, `ready`, `registry`), or when another file of the bundle is under
`ui/` or inside the folder. `tuvl validate` checks the setting.

The manifest gets a `ui` key (`manifest_version` stays `1`; a bundle without a UI has none):

```json
"ui": {"dir": "ui", "index": "ui/index.html", "files": 57, "sha256": "…"}
```

`sha256` is the sha256 of the lines `<path> <sha256>\n` (one space) of every payload file under `ui/`, sorted by
path, with the hashes `file_hashes` holds; a host that is sent the UI separately can check it against the bundle.
`PreparedBundle.ui_dir` is the extracted folder, or `None`.

A bundle app serves the UI on the API's own origin, so the page calls the API without CORS (`apiBase: ""`):

- every engine and workflow route wins: the UI answers only a GET or HEAD no route matched, with exactly the files
  the manifest lists; a route that takes another method still answers 405;
- `GET /` is `index.html` instead of the JSON status (`/health` and `/ready` keep theirs);
- a path that is no file is `index.html` when the request asks for `text/html` (a page the browser opens), and the
  engine's 404 otherwise, always under the segments listed above;
- each file goes out with the content type of its extension (an unknown one is `application/octet-stream`),
  `X-Content-Type-Options: nosniff`, `Cache-Control: no-cache`, its sha256 as `ETag` (so a browser revalidates
  and gets a 304 for a file it holds) and the framing headers below;
- at start the engine logs `ui.file.shadowed` for each UI file a route answers instead.

`TUVL_SERVE_UI=false` turns this off, for a host that serves the files itself (from `ui_dir`).

**Framing.** Every file the engine serves from the UI, the 304 answers included, carries `X-Frame-Options: DENY` and
`Content-Security-Policy: frame-ancestors 'none'`, so no other site can show the UI in a frame. An application that is
meant to be embedded names the parents that may frame it in `TUVL_UI_FRAME_ANCESTORS`, comma-separated origins
(`https://portal.example.com,https://admin.example.com:8443`). Then the files carry `Content-Security-Policy:
frame-ancestors` followed by exactly those origins, and no `X-Frame-Options` (it cannot name several parents, and a
browser that reads both obeys the policy). An origin is `http://` or `https://`, a host name or an IPv4 address and
an optional port, nothing else: no path, wildcard, quote, semicolon, space or control character. A value that breaks
this stops the start with a message naming the setting, and the values of the headers are built from the checked
setting only: nothing a request sends changes them. The engine sends no other `Content-Security-Policy` with a UI
file, so a policy of the application's own (a `<meta http-equiv>` tag in `index.html`, or the host's) still applies
beside this one. The sign-in pages of an OpenID provider are never framed whatever the setting says.

## Wire format `tuvl.bundle/v1`

A `.tuvlpkg` is an **uncompressed POSIX USTAR tar** with exactly three regular-file entries, in order:

1. `envelope.json` (at most 64 KiB)
2. `envelope.sig`: the raw 64-byte Ed25519 signature over the exact bytes of `envelope.json`
3. `payload.tar.gz.enc` when encrypted, otherwise `payload.tar.gz`

Every header has uid/gid 0, empty user and group names, mtime 0 and mode `0644`.

### `envelope.json`

UTF-8 JSON with sorted keys and no whitespace (`json.dumps(sort_keys=True, separators=(",", ":"))`).
It names no project files.

```json
{
  "created_at": "2026-12-03T14:00:00Z",
  "encrypted": true,
  "encryption": {
    "alg": "X25519-HKDF-SHA256-AES256GCM",
    "ephemeral_pub": "<base64, 32 bytes>",
    "nonce": "<base64, 12 bytes>",
    "recipient_key_id": "host-2026-q4"
  },
  "extras": ["mcp"],
  "format": "tuvl.bundle/v1",
  "payload_name": "payload.tar.gz.enc",
  "payload_sha256": "<hex sha256 of entry 3>",
  "payload_size_bytes": 184320,
  "project_name": "refund_flow",
  "project_version": "0.1.0",
  "signer": {
    "alg": "Ed25519",
    "key_id": "<first 16 hex chars of sha256(raw public key)>",
    "public_key": "<base64, 32 bytes>"
  },
  "tuvl_version": "2.2.0"
}
```

Unencrypted: `"encrypted": false`, `"encryption": null`, `"payload_name": "payload.tar.gz"`.
`created_at` follows `SOURCE_DATE_EPOCH` when it is set.

Keys are raw 32-byte values in standard RFC 4648 base64 (with padding).

### Payload

`payload.tar.gz` is a USTAR tar of the collected files plus `bundle-manifest.json`, members sorted by
path (relative POSIX paths), headers normalized as above, compressed with gzip at level 9 with mtime 0
and an empty file name. The same files give the same `content_sha256`.

### Encryption

1. A fresh X25519 ephemeral key; `shared = X25519(ephemeral_priv, recipient_pub)`.
2. `key = HKDF-SHA256(shared, length=32, salt=ephemeral_pub ‖ recipient_pub, info="tuvl.bundle/v1:enc")`.
3. A random 12-byte nonce.
4. `aad = "tuvl.bundle/v1|" ‖ recipient_key_id ‖ "|" ‖ signer_key_id ‖ "|" ‖ ephemeral_pub ‖ recipient_pub`
   (strings UTF-8, keys raw bytes).
5. `payload.tar.gz.enc = AES-256-GCM(key, nonce, payload.tar.gz, aad)`, the 16-byte tag appended.

The signer's key id is bound into the AAD, so a ciphertext re-signed under another key does not decrypt.

### Reading a bundle

A reader rejects the bundle at the first failure, in this order:

1. The outer tar is USTAR with exactly the three entries above, regular files only, sizes within limits.
2. `envelope.sig` verifies over the raw `envelope.json` bytes with the **trusted** public key, before
   the JSON is parsed. The envelope's `signer` must match that key.
3. `payload_name`, `payload_sha256` and `payload_size_bytes` match entry 3.
4. Decrypt (recompute the AAD from the envelope and the trusted signer key).
5. Gunzip with a cap of 50 MiB; the inner tar holds at most 2000 regular files with safe relative
   names (no `..`, `.`, empty segments, leading `/`, backslashes, case-insensitive duplicates,
   or a name that is both a file and a directory).
6. `bundle-manifest.json` lists exactly the other files, and each sha256 matches.

`tuvl verify bundle` does all of this in memory and prints the manifest's `source` when it has one (`source` in its
`--json` result). Without a decryption key it stops after step 3 and says the payload was not checked.

When the manifest has a `source`, it must be an object whose `commit`, if present, is 40 or 64 hexadecimal characters
and whose `tag`, if present, is a string of at most 100 characters; otherwise the reader refuses with `bad_manifest`.
Other keys inside `source` are ignored.

## `bundle-manifest.json`

```json
{
  "manifest_version": "1",
  "project": {"name": "refund_flow", "version": "0.1.0", "python_requires": ">=3.13",
              "tuvl_version": "2.2.0", "extras": ["mcp"]},
  "locks": {"tuvl_lock_sha256": "…", "uv_lock_sha256": "…", "pyproject_sha256": "…"},
  "migrations": [{"name": "0001_refund_reason.sql", "sha256": "…"}],
  "source": {"commit": "0f1e2d3c4b5a69788796a5b4c3d2e1f001122334", "tag": "v0.1.0"},
  "runtime_summary": {
    "has_code_agents": true,
    "code_agents": [{"agent_id": "score_ticket", "module": "agents.score_ticket",
                     "function": "score_ticket", "file": "agents/score_ticket.py",
                     "is_async": true, "imports": ["decimal", "httpx", "tuvl"]}],
    "workflows": ["refund_flow"],
    "schedules": [{"workflow": "refund_flow", "cron": "0 6 * * *", "timezone": "Europe/Berlin",
                   "tenants": []}],
    "models": ["Order", "Refund"],
    "declared_env_vars": [{"name": "OPENAI_API_KEY", "secret": true, "required": true}],
    "declared_egress_hosts": ["api.openai.com", "api.stripe.com", "mcp.internal.example.com"],
    "data_points": {
      "datasources": [{"name": "main_postgres", "kind": "DataSource", "type": "postgresql", "primary": true,
                       "spec": {"type": "postgresql",
                                "connection": {"host": {"var": "POSTGRES_HOST", "default": "localhost"},
                                               "port": 5432, "password": {"var": "POSTGRES_PASSWORD"}},
                                "pooling": {"max_size": 20}}}],
      "stores": [{"name": "receipts", "provider": "local",
                  "spec": {"provider": "local", "prefix": "receipts/",
                           "root": {"var": "RECEIPTS_ROOT", "default": "./data/storage"}}}],
      "models": [{"name": "default", "kind": "AgentModel", "spec": {"model": "openai/gpt-4o"},
                  "key_env": "OPENAI_API_KEY", "default_host": "api.openai.com"}],
      "vector": {"needed": false, "datasource": ""},
      "federation": [],
      "mcp_servers": [],
      "webhooks": [{"workflow": "refund_flow", "name": "ops", "url": {"var": "OPS_WEBHOOK_URL"}}]
    },
    "egress_vars": [{"var": "OPS_WEBHOOK_URL", "default_host": null}]
  },
  "file_hashes": {"agents/score_ticket.py": "…", "pyproject.toml": "…"}
}
```

- `migrations`: the `migrations/*.sql` files in apply order (the byte order of the name), each with its sha256;
  absent when there are none (`PreparedBundle.migrations` is then empty). A host applies them before the bundle
  serves: `tuvl db migrate --bundle`, or `tuvl.core.migrations.apply` (see [migrations](migrations.md)).
- `source`: where the bundle was built from: `commit` (the full commit of `HEAD`, only when the working tree was clean
  at it) and `tag` (the release tag). Only the keys that have a value are written, and the key is absent when there is
  nothing to record, so a bundle built outside git without a tag is what older engines wrote, byte for byte. It is part of the
  signed payload.
- `code_agents`: `@agent("…")` functions in the top-level `agents/*.py` files the runtime loads. The
  name must be a string literal.
- `declared_env_vars`: `EnvConfig` variables, then every other `${VAR}` reference in the contracts and
  each model provider's key variable. Names and flags only, never values. A reference with a default
  (`${VAR:…}`) is not required; for undeclared variables `secret` is guessed from the name. A
  `FederationProvider` or `OIDCClient` with `enabled: ${VAR:false}` is off wherever a deployment does not turn
  it on, so none of its variables is listed as required. With any other switch (`${VAR:true}`, `${VAR}`) they
  stay required.
- `declared_egress_hosts`: a sorted list of plain host names (or `*.example.com` patterns) the app may
  call: hosts of literal `http(s)`/`ws(s)` URLs in fields named `url`, `base_url`, `api_base`,
  `endpoint`, `server_url` or ending in `_url`, `_uri`, `_base` or `_endpoint` (`http` tools, MCP
  artifacts, webhooks); the host of the default in `${VAR:https://host/path}`; each model provider's
  default endpoint; and `spec.egress` in `config.yaml`. A host written inside a URL as `${VAR}` or
  `{{ … }}` cannot be known statically and is left out. The list is an allow-list for a host to show
  for review, not a record of calls: it can hold a host the server never contacts.
- `egress_vars`: one `{"var", "default_host"}` entry per variable that supplies a URL field, sorted by
  `var`. `default_host` is the host of the variable's default, or `null` when it has none. A host that
  builds an allow-list resolves each variable's deploy-time value and allows that host too.
- `schedules`: the schedules that fire, one per workflow whose document and `trigger.schedule` are both enabled,
  sorted by workflow: the `cron`, its `timezone` (`null` when the schedule names none and follows the deployment's
  `TUVL_SCHEDULE_TIMEZONE`, UTC unless set) and the workflow's `tenants` (`multi_tenant` mode). A host computes the
  fire times with `tuvl.schedules.upcoming` ([runtime](runtime.md#scheduler)); `prepared.schedules` returns the
  list. A bundle from an engine without this key lists none: read it with a default, as every key here.
- `data_points`: every resource the contracts name, for a host that provides them. Each document's `spec` is
  copied as written, and nothing is read from the environment. A string that is exactly one `${NAME}` or
  `${NAME:default}` becomes `{"var": "NAME", "default": "…"}` (no `default` without one), a string with no `${`
  stays as it is, and text mixed with `${…}` becomes `{"template": "<the string>"}`; numbers and booleans stay.
  Under a secret key (`password`, `api_key`, `client_secret`, `token`, `secret_key`, `access_key`, the
  `Storage` credential fields, …) only variable names are written, never a value or a default: exactly one
  reference is `{"var": "NAME"}`, with `"optional": true` when it has a default; text mixed with references is
  `{"vars": ["NAME", …]}` (the names, sorted); text or a number with no reference is `{"literal": true}`. An empty
  string, `true`/`false` and `null` stay as they are. Lists are sorted by name; a document with `enabled: false` is
  left out (a `FederationProvider` or `OIDCClient` also with the text `"false"`, which its loader reads the same).
  - `datasources`: `DataSource` and `RedisConfig`; `primary` is `metadata.primary`.
  - `stores`: `Storage`.
  - `models`: `AgentModel`, `EmbeddingConfig` and each entry of an `EmbeddingRegistry`. `key_env` is the
    provider's key variable when the spec sets no `api_key`; `default_host` is the host of the provider's endpoint
    when it sets no `api_base` (`null` when the endpoint is built from the environment, as for `bedrock`).
  - `vector`: `needed` when an `EmbeddingConfig`, `EmbeddingRegistry`, `CollectionConfig` or
    `CollectionRegistry` is enabled (the vector store needs pgvector); `datasource` is `spec.vector_datasource` of
    `config.yaml`, `""` for the primary.
  - `federation`: `FederationProvider`.
  - `mcp_servers`: the `type: mcp` artifacts a workflow reaches (`tool.server`, loop `tools[].mcp`);
    `transport` is `sse` unless the artifact says `stdio`.
  - `webhooks`: `spec.webhooks` of each workflow, with its `url`.

  `PreparedBundle.data_points` returns this mapping. A bundle built by an older tuvl has none: a reader takes a
  missing key as "not listed" (`manifest_version` stays `"1"`).
- `file_hashes`: every payload file except the manifest.

### Declare your outbound hosts

Hosts named in contracts are found for you. A Python code agent that calls out through `ctx.http`
names no host in any file, so list its hosts in `config.yaml`:

```yaml
kind: ProjectConfig
spec:
  egress:
    - api.partner.example
    - "*.cdn.partner.example"   # any subdomain
```

Each entry is a lower-case host name of at least two labels (letters, digits and `-`), with no scheme,
port or path. `tuvl lint project` and `tuvl ship` refuse any other entry and name it.

## Serving a bundle

```bash
tuvl serve app --bundle dist/refund_flow-0.1.0.tuvlpkg \
  --verify-key ~/.tuvl/keys/sign.pub --decrypt-key ~/.tuvl/keys/host.key --env-file prod.env
```

The bundle is verified and decrypted, extracted read-only into a private (`0700`) temporary directory,
its contracts are validated and its code agents imported; then the engine starts in production mode with
`os.environ` plus `--env-file`, and the directory is removed at shutdown. Nothing from an unverified
bundle is ever imported. `--extract-dir` extracts into a directory you own (missing, or empty and `0700`)
and leaves it there. The directory is removed when the server
stops, also on `SIGINT`, `SIGTERM` and `SIGHUP`; a process killed outright (`SIGKILL`, power loss) leaves it behind. `TUVL_BUNDLE_VERIFY_KEY` and
`TUVL_BUNDLE_DECRYPT_KEY` can stand in for the two key options; they are read from the process environment, not
from `--env-file`. Nothing from a `.env` in the current directory is used: not the keys, not any other variable
(pass a file with `--env-file`). The decryption key is taken out of `os.environ` before any bundle code is imported, so
child processes do not inherit it. Code running in the same process can still reach it (on Linux,
`/proc/self/environ` keeps the environment the process started with): to keep it from bundle code, give the key
as a file the bundle's user cannot read, or run the code in another process. A bundle app never has dev routes or Insight. One process serves one bundle; run more
instances to scale. When the startup fails (the database cannot be reached, for example) the command exits 3, as
`tuvl serve app` does for a project directory.

### Embedding: `BundleRuntime`

The same in two phases, for a host that manages processes itself:

```python
from tuvl.bundle import BundleRuntime

prepared = BundleRuntime.prepare(
    Path("dist/refund_flow-0.1.0.tuvlpkg"),
    verify_key=verify_pub,             # Path, raw bytes, base64, or "env:NAME"
    decrypt_key=decrypt_priv,          # None for an unencrypted bundle
    extract_dir=None,                  # default: a private temporary directory
    preimport_agents=True,
    strict_version_check=True,
)
running = prepared.start(env=secrets, resources=None, role="all", code_executor=None, production=True)
# serve running.asgi_app with any ASGI server; pools open in its lifespan
await running.close()
```

A host must reach `close()` itself on every way out. uvicorn, for one, raises a stop signal again as soon as it has
shut down, which ends the process unless the host catches the signal first.

`prepare()` reads no environment variable, opens no connection, starts no task and binds nothing:
`${VAR}` references stay as written (`prepared.documents`), the workflows are validated
(`prepared.workflows`) and the `@agent` functions are imported into a registry of the bundle's own
(`prepared.agents`). Engine modules imported from then on start from default settings and do not load a
`.env`. It refuses a bundle for another major tuvl version and, with `strict_version_check`, one that
needs a newer engine (`BundleVersionError`). `prepared.cleanup()` undoes it when the bundle is never
started.

`start(env=…)` checks every required variable of the manifest (and `TUVL_SIGNING_KEY` when `production`)
and raises `MissingRuntimeEnvError` naming the missing ones, never a value. The engine then reads its
configuration from `env` alone (not from `/run/secrets` either: put what you keep there into `env`); nothing is
written to `os.environ`. A value that does not fit a setting (a port that is not a number, a `TUVL_REDIS_KEY_PREFIX` that is not a valid
prefix) raises a `BundleError` naming the variable, not the value. `TUVL_REDIS_KEY_PREFIX` in `env` is the start of every
Redis key the bundle's engine writes (default `tuvl:`), for a Redis user limited to one prefix. Secret values (declared secrets, engine secrets, any variable named like a
key, token or password, and the password inside any connection URL) are replaced by `*****` in logs, in the error
messages a run records and returns, and in trace spans. Values shorter than six characters, and anything derived
from a secret (encoded, truncated), are not recognised. A secret an agent puts in its own outputs is data: it is
recorded and returned as the agent wrote it.
`running.context` holds the role, the executor and the environment; `running.close()` closes pools and
background work if the server did not, restores the process and removes the temporary directory.

The engine keeps registries, settings and SQL metadata per process, so one bundle runs at a time: a
second `start()` before `close()` raises `BundleRuntimeError`. Bundles started and closed one after
another share nothing. Code imported by `prepare()` runs with the host's privileges; isolate it with a
custom `CodeExecutor` (see [engines](engines.md#where-the-function-runs)) or at the process level.

#### Resources from the host

`start(resources=…)` supplies data points in place of what the YAML says, by group and by the names `data_points`
lists:

```python
running = prepared.start(env=secrets, resources={
    "datasources": {"main_postgres": {
        "connection": {"host": "127.0.0.1", "port": 5432, "database": "d", "username": "u",
                       "password": "${POSTGRES_PASSWORD}"},
        "pooling": {"min_size": 1, "max_size": 5}}},
    "stores": {"po_documents": {
        "provider": "s3", "endpoint": "http://127.0.0.1:9000", "bucket": "b", "prefix": "app/purchase-orders/",
        "path_style": True, "access_key": "${X_ACCESS_KEY}", "secret_key": "${X_SECRET_KEY}"}},
    "models": {"default": {"api_base": "http://127.0.0.1:9101/v1beta/openai", "api_key": "${LLM_KEY}"}},
})
```

- `datasources` are `DataSource` and `RedisConfig` documents, `stores` are `Storage`, and `models` are `AgentModel`,
  `EmbeddingConfig` and the entries of an `EmbeddingRegistry` (by their `name`). A name that two documents of a group
  share is replaced in both.
- Each key given replaces that key of the document's `spec` (of the entry, in an `EmbeddingRegistry`); a block such as
  `connection` or `pooling` is replaced whole, not merged. Keys not given stay as written. The engine applies them
  each time it loads the extracted contracts, before it registers any of them: a `local` store becomes `s3`, a
  datasource reaches another server and a model another endpoint, and the bundle stays as it was signed.
- Values go through the same `${NAME}` expansion as the YAML. A secret key (`password`, `api_key`, `token`,
  `client_secret`, `access_key`, `secret_key` and the other `Storage` credential fields) takes only a `${NAME}`
  reference to a variable in `env` (or `""` or `null` for none), neither the value nor a default; so does a password
  inside a URL. Every variable an override refers to is masked like a declared secret.
- `start()` checks them before it installs anything, and its messages name the data point and the key, never a
  value: a group or a name the bundle does not have is `unknown_data_point`, a value that is not a mapping where one
  belongs is `bad_resources`, a secret written out is `literal_secret`, and a `${NAME}` without a default that `env`
  does not set (or sets empty) raises `MissingRuntimeEnvError` (`missing_env`).
- With `resources`, `env` needs only the variables still in effect: one that only a replaced key refers to is no
  longer required, one in a key you left as written still is, and so is every `${NAME}` without a default in your
  keys. Replace `connection` and keep `pooling`, and the `POSTGRES_*` names of the connection are not needed while
  the pooling variables are; no placeholders. `missing_env(env, production=..., resources=...)` gives the same list
  without starting; without `resources` it counts every required variable the manifest lists.
- `close()` removes them, so a bundle started after it without `resources` reads its YAML as written. A project
  served from its directory (`tuvl dev`, `tuvl serve app`) has none.

An outbound proxy is not a resource. `httpx` reads `HTTPS_PROXY`, `HTTP_PROXY` and `NO_PROXY` from `os.environ` when a
client is created, and `env` is never written there: export them into the process environment before `start()`.
Webhook deliveries and `http` tools to a host that arrives through `{{ }}` never read those variables; they use
`TUVL_OUTBOUND_PROXY`, set in `env` like any variable (see [Webhooks](webhooks.md#security) and
[the `http` tool](engines.md#use-http)).

#### Re-sealing for another signer or recipient

A host that hands a developer's bundle to workers it does not give its own decryption key re-seals it: it verifies
and decrypts the bundle, then puts the same payload under a new envelope, signed with a key the workers trust and
encrypted to the workers' key or not at all.

```python
from tuvl.bundle import packer, verifier

verified = verifier.verify(data, verify_key=developer_pub, decrypt_key=host_priv)
packed = packer.reseal(
    verified,
    sign_key=release_priv,             # raw Ed25519 private key of the new signer
    encrypt_to=None,                   # or the workers' raw X25519 public key
    recipient_key_id=None,             # with encrypt_to: its name in the envelope (default: its fingerprint)
    timestamp=None,                    # default: now, or SOURCE_DATE_EPOCH
)
# packed.data is the new .tuvlpkg; a worker loads it with release_pub alone
```

What stays equal: the payload byte for byte, so `content_sha256`, every file and `bundle-manifest.json` with its
`file_hashes`; and from the envelope `project_name`, `project_version`, `extras` and `tuvl_version`, the engine the
code was shipped for, which `prepare()` checks. What is new: the signer, the encryption (and with it the payload
entry's name, `payload_sha256` and size), `created_at` and the signature. The old signature and signer are not
kept: record `verified.signer_key_id` beside the release to keep the origin.

`reseal()` takes only a payload that `verify()` decrypted and checked (`not_decrypted` otherwise) and refuses one
whose payload, files, manifest or envelope changed after verification (`reseal_mismatch`): a changed bundle is a
new ship. The payload's gzip bytes are kept, not rebuilt, so a host whose zlib compresses differently gets the same
`content_sha256`. On the command line:

```bash
tuvl reseal bundle dist/refund_flow-0.1.0.tuvlpkg -o release/refund_flow-0.1.0.tuvlpkg \
  --verify-key developer.pub --decrypt-key ~/.tuvl/keys/host.key \
  --sign-key ~/.tuvl/keys/release.key --no-encrypt --json
```

It takes the key options of `tuvl ship --format bundle` for the new seal (`--sign-key`, `--encrypt-to` or
`--no-encrypt`, `--recipient-key-id`, with the same `TUVL_BUNDLE_*` defaults) and those of `tuvl verify bundle`
for the bundle it opens, writes nothing unless every check passes, and reads nothing from a `.env` file. `--json`
names the original signer as `previous_signer_key_id`.

#### Sleeping an idle app

A host that stops or freezes idle processes asks `await running.activity()` (the same as
`tuvl.runtime.activity.current()`) whether the process may sleep and when it must run again. Ask on the event loop
that serves `asgi_app`, once its lifespan has started. Each answer is one database query plus the process's own
state, so asking every few seconds is fine. It returns `Activity(busy, next_wake, reasons)`:

- `busy`: there is work now; keep the process running. A run is queued, running or compensating (in any process,
  for any tenant); this process executes a run; a cron slot is due or its fire is still enqueueing runs; an
  approval is past its deadline and waits for the sweep that expires it; a webhook notification is due or this
  process is sending one.
- `next_wake`: the earliest time known work comes due, a timezone-aware UTC `datetime`: the next cron fire, the
  nearest deadline of a pending approval, the next retry of a pending webhook notification. Have the process
  running by then. `None` when no work is scheduled: only a request brings new work. It is in the past only
  while `busy`.
- `reasons`: what makes it busy, for logs: `runs`, `worker`, `schedule`, `approvals`, `webhooks`.

When `activity()` raises (the database does not answer, the runtime has not started or has stopped) or does not
return within the time the host allows, treat the process as busy. Open HTTP requests are not counted: the host
sees those itself. Each process reports the database and its own work, so a host that sleeps an app of several
processes asks each of them.

### Embedding: maintenance tasks

A host that holds a bundle and no project folder can run one task against the app's database, with no HTTP
server: `tuvl.bundle.tasks.run` starts the bundle with `env` (as above), loads its configuration from the
extracted folder, opens the primary datasource and Redis, hands `task` a session, then closes everything and
removes the extracted folder, also when the task fails. No table is created.

```python
from tuvl.bundle import iam, tasks

roles = await iam.reset_admin(prepared, env=env, email="admin@example.com", password=password)

async def task(session):                      # any other work on the session
    ...
await tasks.run(prepared, env=env, task=task)
```

Both take `resources=` (the shape [`start()`](#resources-from-the-host) takes, `None` by default): a host that replaces
the primary datasource runs the task on that database. `prepared` is used up by the call. It is safe to call again in
the same process with a new `prepare()`. When a Redis datasource is configured but cannot be reached the call raises
`BundleError` (`redis_unreachable`) before the task runs, so a change never leaves the server's Redis copy stale. Errors
name variables, never values. Pass the password in memory, not on a command line.

The same from a shell, for people: `tuvl iam --bundle app.tuvlpkg --verify-key … --env-file prod.env reset-admin
admin@example.com` (also `--decrypt-key`; the key rules are those of `serve app --bundle`, and `--bundle` and
`--project-dir` exclude each other). The new password is read from stdin (twice) or `TUVL_IAM_NEW_PASSWORD`.
`iam scopes list` reads the project folder and does not take `--bundle`.

## Deploying to a tuvl cloud

`tuvl deploy --prod` sends a bundle to a cloud whose `GET /client/v1/me` lists `bundle` in `accepts` (plain `tuvl deploy` sends the working folder to a development sandbox instead; see [the CLI page](cli.md)); a cloud that answers
without `accepts` gets the archive, as before. The bundle is built the way `tuvl ship --format bundle` builds it (the same
gate, in the same process), signed with your key and encrypted to the key the cloud publishes:

```bash
tuvl generate key --type bundle-sign --write                        # once: ~/.tuvl/keys/bundle-sign.key and .pub
export TUVL_BUNDLE_SIGN_KEY="$(cat ~/.tuvl/keys/bundle-sign.key)"   # or pass --sign-key FILE
# register ~/.tuvl/keys/bundle-sign.pub in the cloud's console: Settings, Bundle signing keys
tuvl deploy --prod
```

Without a signing key the deploy stops and prints these steps; it never makes a key. The web UI travels inside the bundle
(`spec.ui.dir`, `--ui DIR`, `--no-ui`) and is not uploaded on its own; `--ui-only`, and `--archive` with a web UI,
are refused unless the cloud also lists `ui-upload`. Each build encrypts with a fresh key, so the bundle is built
once: the approval a coding agent waits for covers exactly its bytes, kept as `.tuvl/deploy/<digest>.tuvlpkg`, and
`tuvl deploy --bundle FILE` uploads such a file unchanged (`--bundle` and `--archive` exclude each other). Only the
bundle leaves your machine: no private key and no secret value.

| Request | |
|---|---|
| `GET /client/v1/me` | adds `"accepts": ["archive", "bundle"]`, with `"ui-upload"` when the cloud takes a UI on its own |
| `GET /client/v1/bundle-key` | `{"public_key": "<base64 X25519>", "key_id": "…"}`; the envelope names `key_id` as the recipient |
| `POST /client/v1/deployments` | the file field `bundle` (the `.tuvlpkg`) in place of `archive`; `plan`, `hostname`, `admin_email` and `admin_envelope` as for an archive; `202` with the job |
| the job's `result` | `release` and `unset` (names still without a value) are printed when present |

A refusal is `422` with `{"detail": "<message>", "code": "<code>"}`; `tuvl deploy --prod` prints the message, what to do, and
exits 1:

| `code` | Also printed |
|---|---|
| `signer-unknown` (with `key_id`) | the key id and the `.pub` file to register: beside the `--sign-key` file, or `~/.tuvl/keys/bundle-sign.pub` |
| `missing-secrets` (with `names`) | the names, never a value, to enter on the app's page in the console |
| `engine-too-old`, `bundle-too-old` | the tuvl version the bundle was made for; the message names the cloud's engine |
| `cannot-decrypt`, `bad-bundle` | the recipient key id, and how to build the bundle again |

A new project cannot hold secrets before it exists, so for one the cloud registers the project and ends the job as
failed, naming what is missing; `tuvl deploy --prod` prints that message and exits 1.

## Publishing a version

`tuvl publish` sends a bundle to a host's version store and deploys nothing: the host keeps the version, and its owner
upgrades an app to it later (host name, plan and administrator are chosen then; the bundle carries none of them). It
sends with a **publish key** of the project (`tvp_<key id>_<secret>`), which the host's console makes. A publish key can
only add versions of its own project: it cannot deploy, roll back or read anything, so publishing needs no approval and
runs in CI.

- The bundle is built as `tuvl ship --format bundle` builds it (the same gate), signed with your key
  (`--sign-key` or `TUVL_BUNDLE_SIGN_KEY`) and encrypted to the host's bundle key. A publish key cannot read that key
  from the host, so pass it as the console shows it: `--encrypt-to` (or `TUVL_BUNDLE_ENCRYPT_TO`) and
  `--recipient-key-id`. `--bundle FILE` sends a bundle you built, unchanged; it must be encrypted.
- The publish key comes from `TUVL_PUBLISH_TOKEN` or standard input (`--token-stdin`), never from an argument. The host
  comes from `--url` or `TUVL_CLOUD_URL`; there is no default.
- **The tag decides the version.** On a tag build of GitHub Actions the tag is `GITHUB_REF_NAME`, or pass `--tag`. With
  `--version-from-tag` the bundle carries the tag without its leading `v` as its version, so tagging `v1.5.0` on main
  is the whole release and no version commit comes first; `--project-version TEXT` names a version by hand instead
  (the two exclude each other; see [the version a bundle carries](#what-ship-requires)). Without either option the tag
  must equal `v<version>` of `pyproject.toml`. A tag that is not the version is refused before anything is built. The
  bundle records the commit and the tag it was built from in its manifest (`source`); the commit, repository and a
  link to the CI run are also sent along for the host to show (`--commit`, `--repository`, `--ci-run`; on GitHub
  Actions read from the run; a commit nothing names is the one of the build).
- **A bundle you built earlier** (`--bundle FILE`) cannot change: `--project-version` is refused with it, and
  `--version-from-tag` only checks that the tag is `v<the bundle's version>`.
- It prints the version, the digest and the migration files the version carries, or the host's code and reason and
  exits 1. `--json` prints the host's answer (`{"ok": true, …}`) or the refusal (`{"ok": false, "code", "detail"}`).
  Sending the same version with the same content again says it was stored already; the same version with other
  content is refused: a stored version never changes.

```yaml
# .github/workflows/publish.yml
on:
  push:
    tags: ["v*"]
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: astral-sh/setup-uv@v7
      - run: uv sync --frozen
      - name: Publish the version
        env:
          TUVL_CLOUD_URL: https://host.example.com
          TUVL_PUBLISH_TOKEN: ${{ secrets.TUVL_PUBLISH_TOKEN }}
          TUVL_BUNDLE_SIGN_KEY: ${{ secrets.TUVL_BUNDLE_SIGN_KEY }}
          TUVL_BUNDLE_ENCRYPT_TO: ${{ vars.TUVL_BUNDLE_ENCRYPT_TO }}
        run: uv run tuvl publish --version-from-tag --recipient-key-id ${{ vars.TUVL_BUNDLE_KEY_ID }}
```

| Request | |
|---|---|
| `POST /client/v1/projects/<name>/versions` | `Authorization: Bearer <publish key>`; the file field `bundle`, and `tag`, `commit`, `repository`, `ci_run` when known. `201` with the stored version (`project`, `version`, `content_sha256`, `migrations`, …), `200` when that very content is stored already. `<name>` is the bundle's project name |

A refusal is `{"detail": "<message>", "code": "<code>"}` (`422`, or `401` / `403` / `413` / `429` for the key, the
project and the size); `tuvl publish` prints both and exits 1.

## Test vector

`tests/bundle/vectors/v1/` holds a fixed encrypted bundle for other implementations:
`bundle.tuvlpkg`, `verify_key.b64` (Ed25519 public), `decrypt_key.b64` (X25519 private) and
`expected.json` (the envelope, `content_sha256` and the manifest). Regenerate it with
`uv run python -m tests.bundle.vector tests/bundle/vectors/v1`.
