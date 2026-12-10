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

A failure prints `{"ok": false, "error": {"code": …, "message": …}}` and exits 1.

## What enters the payload

Only these, and only as regular files (a symlink anywhere stops the ship):

- `pyproject.toml`, `tuvl.lock`, `uv.lock`, `config.yaml`, `.tuvl/system.yaml`, `.tuvl/telemetry.yaml`
- every YAML file whose documents are all runtime kinds: `Workflow`, `ModelDefinition`, `AgentModel`,
  `DataSource`, `RedisConfig`, `EmbeddingRegistry`, `EmbeddingConfig`, `CollectionRegistry`,
  `CollectionConfig`, `FederationProvider`, `OIDCClient`, `RoleSeed`, `EnvConfig`, `Artifact`, `Storage`,
  `SystemConfig`, `TelemetryConfig`, `ProjectConfig` (a file that mixes these with other kinds stops
  the ship)
- prose artifacts `artifacts/**/*.md`
- `agents/**/*.py` and the project modules agent code imports (followed transitively)

Never: `.env*`, keys and certificates (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*signing_key*`,
`id_ed25519*` — one among the collected files stops the ship), `idea/`, `specs/`, `tests/`, `fixtures/`,
`deploy/`, hidden directories (`.agents/`, `.claude/`, `.git/`, `.github/`, `.venv/`, …), caches,
`dist/`, `build/`, `env/`, `venv/`, `node_modules/`, `AGENTS.md`, `CLAUDE.md`, `README.md`, `RUN.md`,
`run.sh`, `Dockerfile`, and `Test` / `TaskPlan` documents. These directory names are skipped at any
depth; `tuvl ship` lists each skipped directory below the top level that holds runtime files, such as
`workflows/build/`.

Before packing, every collected file is scanned for hardcoded credentials (`sk-…`, `sk_live_…`, `AKIA…`,
`AIza…`, `ghp_…`, `xox…-`, private key blocks), and a key such as `password`, `api_key`, `secret` or `token` that
holds a value instead of a `${VAR}` reference also counts (in a workflow, only where values are sent: `with`,
`headers`, `auth`, `env`). A match stops the ship and names the file and the line or key, not the value; use an
`${ENV_VAR}` reference instead. The scan knows these forms only: it is a safety net, not a guarantee.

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
out. The folder ships as it is, with no build step, and the same files `tuvl deploy` would send: every regular file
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
  `X-Content-Type-Options: nosniff`, `Cache-Control: no-cache` and its sha256 as `ETag`, so a browser revalidates
  and gets a 304 for a file it holds;
- at start the engine logs `ui.file.shadowed` for each UI file a route answers instead.

`TUVL_SERVE_UI=false` turns this off, for a host that serves the files itself (from `ui_dir`).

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

`tuvl verify bundle` does all of this in memory. Without a decryption key it stops after step 3 and
says the payload was not checked.

## `bundle-manifest.json`

```json
{
  "manifest_version": "1",
  "project": {"name": "refund_flow", "version": "0.1.0", "python_requires": ">=3.13",
              "tuvl_version": "2.2.0", "extras": ["mcp"]},
  "locks": {"tuvl_lock_sha256": "…", "uv_lock_sha256": "…", "pyproject_sha256": "…"},
  "runtime_summary": {
    "has_code_agents": true,
    "code_agents": [{"agent_id": "score_ticket", "module": "agents.score_ticket",
                     "function": "score_ticket", "file": "agents/score_ticket.py",
                     "is_async": true, "imports": ["decimal", "httpx", "tuvl"]}],
    "workflows": ["refund_flow"],
    "models": ["Order", "Refund"],
    "declared_env_vars": [{"name": "OPENAI_API_KEY", "secret": true, "required": true}],
    "declared_egress_hosts": ["api.openai.com", "api.stripe.com", "mcp.internal.example.com"]
  },
  "file_hashes": {"agents/score_ticket.py": "…", "pyproject.toml": "…"}
}
```

- `code_agents`: `@agent("…")` functions in the top-level `agents/*.py` files the runtime loads. The
  name must be a string literal.
- `declared_env_vars`: `EnvConfig` variables, then every other `${VAR}` reference in the contracts and
  each model provider's key variable. Names and flags only, never values. A reference with a default
  (`${VAR:…}`) is not required; for undeclared variables `secret` is guessed from the name.
- `declared_egress_hosts`: hosts of literal `http(s)`/`ws(s)` URLs under `url`, `base_url`, `api_base`,
  `endpoint` and `server_url` keys (`http` tools, MCP artifacts, webhooks), plus each model provider's
  default endpoint. A host written as `${VAR}` cannot be known statically and is left out.
- `file_hashes`: every payload file except the manifest.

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
instances to scale.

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
running = prepared.start(env=secrets, role="all", code_executor=None, production=True)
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
written to `os.environ`. A value that does not fit a setting (a port that is not a number) raises a `BundleError`
naming the variable, not the value. Secret values (declared secrets, engine secrets, any variable named like a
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

## Deploying to a tuvl cloud

`tuvl deploy` sends a bundle to a cloud whose `GET /client/v1/me` lists `bundle` in `accepts`; a cloud that answers
without `accepts` gets the archive, as before. The bundle is built the way `tuvl ship --format bundle` builds it (the same
gate, in the same process), signed with your key and encrypted to the key the cloud publishes:

```bash
tuvl generate key --type bundle-sign --write                        # once: ~/.tuvl/keys/bundle-sign.key and .pub
export TUVL_BUNDLE_SIGN_KEY="$(cat ~/.tuvl/keys/bundle-sign.key)"   # or pass --sign-key FILE
# register ~/.tuvl/keys/bundle-sign.pub in the cloud's console: Settings, Bundle signing keys
tuvl deploy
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

A refusal is `422` with `{"detail": "<message>", "code": "<code>"}`; `tuvl deploy` prints the message, what to do, and
exits 1:

| `code` | Also printed |
|---|---|
| `signer-unknown` (with `key_id`) | the key id and the `.pub` file to register: beside the `--sign-key` file, or `~/.tuvl/keys/bundle-sign.pub` |
| `missing-secrets` (with `names`) | the names, never a value, to enter on the app's page in the console |
| `engine-too-old`, `bundle-too-old` | the tuvl version the bundle was made for; the message names the cloud's engine |
| `cannot-decrypt`, `bad-bundle` | the recipient key id, and how to build the bundle again |

A new project cannot hold secrets before it exists, so for one the cloud registers the project and ends the job as
failed, naming what is missing; `tuvl deploy` prints that message and exits 1.

## Test vector

`tests/bundle/vectors/v1/` holds a fixed encrypted bundle for other implementations:
`bundle.tuvlpkg`, `verify_key.b64` (Ed25519 public), `decrypt_key.b64` (X25519 private) and
`expected.json` (the envelope, `content_sha256` and the manifest). Regenerate it with
`uv run python -m tests.bundle.vector tests/bundle/vectors/v1`.
