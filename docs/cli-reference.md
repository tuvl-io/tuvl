# CLI reference (every command and option)

This page is generated from the command line itself (`python scripts/gen_cli_reference.py`), so it lists every
command and every option that exists. [CLI reference](cli.md) says what each command is for.

- `-d/--project-dir` defaults to the current directory on every command that works on a project.
- `-u/--url` (`TUVL_URL`) and `--token` (`TUVL_TOKEN`) are how the commands that talk to a running server find it.
- Options written `--x/--no-x` are on/off switches; the one shown in **Default** is on unless you switch it.
- Commands marked *toolchain* need the developer toolchain (`uv tool install "tuvl[standard]"`).


## Commands without a verb


### `tuvl init` *(toolchain)*

Scaffold a new tuvl project: its folders, a database connection, AI model presets and the coding-agent rules and skills; --sample adds a working example.

Arguments: `[name]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY |  | Alias for the NAME argument — path to scaffold the project into. |
| `--sample` |  |  | A 2.0 sample: ticket triage with a spec, task plan, tests and lock that pass the CI gate. |
| `--multi-tenant` |  |  | Enable multi-tenancy. Requires a PostgreSQL datasource to be configured at init time. The mode is locked into the database on first boot and cannot be changed without re-initialising. |
| `--no-ai-skills` |  |  | Skip scaffolding the .agents/ directory containing AI agent rules and skills. |
| `--preset` | TEXT |  | LLM preset: gemini, openai, anthropic or ollama (current model ids; the key is read from the environment, else left blank in .env). |
| `--yes`, `-y` |  |  | Accept every default without prompting (CI, coding agents). |
| `--decision-model` | TEXT |  | Decision model for `decide` agents: laya (a self-hosted laya-serve container, added to `tuvl ship`) or none. |
| `--agent` | TEXT |  | Coding agent tuvl may run for you (see --list-agents), or `none`. Asked when omitted. |
| `--no-agent` |  |  | Same as --agent none. |
| `--list-agents` |  |  | Show the coding agents found on this machine and exit. |
| `--initials` | TEXT |  | Your initials (2-4 letters/digits); they stamp the ids of ideas and specs you create. |
| `--git/--no-git` |  | on | Run `git init` on the project when git is installed. |
| `--branch` | TEXT | `develop` | The initial git branch. |
| `--commit` |  |  | Make an initial commit. |
| `--ci` | TEXT | `none` | Write the deterministic gate as CI: github (.github/workflows/tuvl.yml), gitlab (.gitlab-ci.yml) or none. |
| `--dev-telemetry` | TEXT |  | https address of your team's telemetry collector (optional; tuvl set dev-telemetry changes it later). |


### `tuvl dev` *(toolchain)*

Run the engine in development mode: hot reload, the Insight editor at /insight and the terminal UI.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--port`, `-p` | INTEGER | `8885` | Port to bind the engine on. |
| `--project-dir`, `-d` | DIRECTORY |  | Path to the tuvl project directory (contains models/, workflows/, etc.). Defaults to current directory. |
| `--no-browser` |  |  | Skip opening the UI in a browser. |
| `--allow-host`, `-H` | TEXT (repeatable) |  | Allow remote connections from this IP or CIDR (e.g. --allow-host 192.168.1.0/24). Can be repeated. Localhost is always permitted. |
| `--show-key` |  |  | Print the generated dev API key to the terminal. Off by default so the key is not captured by shell history, recording tools, or shared screens. The key is always persisted to <project-dir>/.tuvl/.dev-session (mode 0600). |
| `--auto-login` |  |  | Automatically bypass the security screen in Tuvl Insight. |
| `--no-tui` |  |  | Run the engine in this terminal as before, without the terminal UI that starts on a terminal. |


### `tuvl ship` *(toolchain)*

Package the project for production — validate, containerize, and emit a Helm chart.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Path to the tuvl project directory (contains config.yaml, models/, workflows/, etc.). |
| `--tag`, `-t` | TEXT |  | Image reference to build. Defaults to <project>:<version>. bundle: the release tag, recorded in the bundle; it must be v<version>. |
| `--no-build`, `--no-image` |  |  | Write the Dockerfile and Helm chart but skip the docker build. |
| `--format` | TEXT | `image` | image (a docker image and a Helm chart), archive (the runtime files as a project you run with uv), both, or bundle (a signed, encrypted .tuvlpkg plugin bundle). |
| `--archive-format` | TEXT | `tar.gz` | tar.gz or zip. |
| `--out` | PATH | `dist` | Where the archive is written. |
| `--allow-incomplete` |  |  | Ship although some spec tasks are not done. |
| `--allow-dirty` |  |  | Ship although the working tree has uncommitted changes. |
| `--push` |  |  | Push the image after a successful build. |
| `--force` |  |  | Overwrite existing generated files (deploy/, .dockerignore). |
| `--strict` |  |  | Treat validation warnings as errors. |
| `--extra` | TEXT (repeatable) |  | Also install this tuvl extra (mcp, redis, vector) — for a feature the project turns on in a way `tuvl ship` cannot see. Repeatable. |
| `--with-laya/--without-laya` |  |  | Add a Laya decision server (laya-serve) to the Helm chart. Default: on when an AgentModel uses provider: laya. |
| `--output`, `-o` | PATH |  | bundle: where the .tuvlpkg is written (default dist/<name>-<version>.tuvlpkg). |
| `--sign-key` | TEXT |  | bundle: Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY. Required. |
| `--encrypt-to` | TEXT |  | bundle: recipient X25519 public key (a file holding base64, or base64). Default: TUVL_BUNDLE_ENCRYPT_TO. |
| `--recipient-key-id` | TEXT |  | bundle: the recipient key's name in the envelope (default: its fingerprint). |
| `--no-encrypt` |  |  | bundle: write the payload unencrypted, on purpose. |
| `--allow-unlocked-deps` |  |  | bundle: ship although uv.lock is missing or stale. |
| `--project-version` | TEXT |  | bundle: the version the bundle carries, in place of the one in pyproject.toml (a digit first, then letters, digits and . + _ -, at most 40 characters). |
| `--version-from-tag` |  |  | bundle: the version the bundle carries is the tag without its leading v (--tag, or GITHUB_REF_NAME on a GitHub Actions tag build). |
| `--ui` | PATH |  | bundle: carry this web UI folder (in the project, relative to it) under ui/. Default: spec.ui.dir in config.yaml. |
| `--no-ui` |  |  | bundle: leave the web UI out, whatever config.yaml says. |
| `--json` |  |  | bundle: print the result as JSON on stdout (logs go to stderr). |


### `tuvl deploy` *(toolchain)*

Send this project to a tuvl cloud with a client token (cloud.tuvl.io by default): the working folder to a development sandbox, or with --prod the signed bundle to production.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Path to the tuvl project. |
| `--prod` |  |  | Deploy the project to production: the signed bundle (or archive) the platform takes, as `tuvl deploy` did before development sandboxes. Without it, the working folder goes to the project's development sandbox. --archive and --bundle imply it. |
| `--region` | TEXT |  | The region to deploy to, for a platform with several (lower case letters, digits and hyphens, starting with a letter, at most 40 characters). Default: spec.deploy.region in config.yaml, then the platform's own default; nothing is sent when neither names one. |
| `--archive` | FILE |  | Deploy this archive (made by `tuvl ship --format archive`) to production instead of packaging the project. |
| `--bundle` | FILE |  | Deploy this bundle (a .tuvlpkg encrypted to this cloud's key, such as the one a waiting deploy kept) instead of packaging the project. |
| `--sign-key` | TEXT |  | For a cloud that takes bundles: sign the bundle with this Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY. |
| `--url` | TEXT |  | The cloud to deploy to (default: $TUVL_CLOUD_URL, then https://cloud.tuvl.io). |
| `--plan` | TEXT | `hobby` | The hosting plan for a new project (hobby or standard); its price is taken from your wallet. |
| `--hostname` | TEXT |  | The name to serve a new deployment on (default: <project>.<the cloud's base domain>). |
| `--set-hostname` | TEXT |  | Change the name the deployed app is served on, and nothing else: nothing is packaged or uploaded. The app restarts behind the new name; the old name stops working. |
| `--check-dns` |  |  | Check that a name is available and points at the cloud (the name of --hostname or --set-hostname, else the project's default name). Nothing is deployed. |
| `--project` | TEXT |  | The project to check or rename (default: the name in pyproject.toml). |
| `--ui` | PATH |  | The folder holding the project's web UI (static files, index.html at its top). Default: ui/ in the project when it has an index.html. |
| `--no-ui` |  |  | Deploy the backend only, even if the project has a ui/ folder. |
| `--ui-only` |  |  | Deploy only the web UI of a project that is already running; the backend is not packaged or uploaded. |
| `--admin-email` | TEXT |  | Create an administrator with this email in the new app; its password is made here, shown once, and kept nowhere. (`TUVL_ADMIN_EMAIL`) |
| `--no-admin` |  |  | Do not create an administrator in the app. |
| `--login` |  |  | Save a client token for this cloud (asked for with a hidden prompt) and exit. |
| `--logout` |  |  | Forget the saved token for this cloud and exit. |
| `--token-stdin` |  |  | Read the client token from standard input (for CI). It is never taken from an argument. |
| `--no-follow` |  |  | Start the deployment and return; it continues on the cloud. |
| `--allow-dirty` |  |  | Pass to `tuvl ship`: package although the working tree has uncommitted changes. |
| `--allow-incomplete` |  |  | Pass to `tuvl ship`: package although some spec tasks are not done. |
| `--strict` |  |  | Pass to `tuvl ship`: treat validation warnings as errors. |


## `tuvl create`


### `tuvl create spec` *(toolchain)*

Write specs/<name>.md from the template (numbered and linked to its idea with --idea).

Arguments: `<name>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--owner` | TEXT |  | Owning team |
| `--workflow` | TEXT |  | Workflow the examples run (default: from name) |
| `--idea` | TEXT (repeatable) |  | The idea(s) it comes from; numbers the spec SPEC-XX-NNNN-NN |


## `tuvl import`


### `tuvl import idea` *(toolchain)*

Copy an idea (files, a folder, or a snapshot of a URL) into idea/IDEA-<initials>-NNNN/ as a numbered, immutable record.

Arguments: `[paths]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--url` | TEXT (repeatable) |  | A web page, Jira issue, Confluence page or GitHub issue to snapshot (repeatable) |
| `--allow-private` |  |  | Let --url reach internal addresses (your own Jira or wiki) |
| `--title` | TEXT |  | Idea title (default: first heading) |
| `--supersedes` | TEXT |  | The idea this one replaces (IDEA-XX-NNNN) |
| `--initials` | TEXT |  | Your initials (saved on first use) |
| `--include` | TEXT (repeatable) |  | Only these globs |
| `--exclude` | TEXT (repeatable) |  | Skip these globs |
| `--max-size` | INTEGER | `10` | Largest file, in MB |
| `--dry-run` |  |  | Show what would be imported |
| `--commit` |  |  | Commit the new idea (needed before `generate spec` can use it) |
| `--json` |  |  | Machine-readable result |


## `tuvl use`


### `tuvl use agent` *(toolchain)*

Choose the coding agent tuvl may run for you, or `none`. Stored in `.tuvl/agent.yaml`.

Arguments: `<agent>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--force` |  |  | Select an agent that was not found on this machine |
| `--command` | TEXT |  | For `generic`: the command to run. It reads the prompt on stdin and edits the working directory, e.g. --command 'mytool --yes'. |
| `--tier` | TEXT (repeatable) |  | Model for a tier of task, TIER=MODEL (repeatable): light (code and tool steps), standard (llm, human, map, parallel), deep (loop, decide; and any task after two failed attempts). An unset tier uses the agent's default model. |


## `tuvl set`


### `tuvl set dev-telemetry` *(toolchain)*

Turn developer telemetry on, off or change it. Commit the file; your token stays in your own config folder.

Arguments: `[server]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--off` |  |  | Stop sending (the settings stay) |
| `--identity` | TEXT |  | What the events say about you: initials (default) or full (name and email) |
| `--commands/--no-commands` |  |  | Also send one event per command run |
| `--forget` |  |  | Delete your registered token for this collector from this machine |
| `--rotate-token` |  |  | Get a new token from the collector; the old one stops working |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


### `tuvl set project` *(toolchain)*

Update one field. The description is Markdown.

Arguments: `<field>` `<value>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |


## `tuvl upgrade`


### `tuvl upgrade project` *(toolchain)*

Bring an older project up to date.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |
| `--to` | TEXT |  | Upgrade the project to this tuvl version (for example 2.2.0). |
| `--check` |  |  | Report only; change nothing. Exit 1 when manual steps remain. |
| `--json` |  |  | One JSON document on stdout (messages go to stderr). |
| `--yes`, `-y` |  |  | Apply without asking. |
| `--agent` |  |  | Hand the remaining file edits to your coding agent (`tuvl use agent`). |
| `--consent` |  |  | Agree that project files are sent to your coding agent. |
| `--allow-dirty` |  |  | Apply although the git working tree has changes. |
| `--no-verify` |  |  | Skip lint, lock and test runs after applying. |
| `--name` | TEXT |  | Without --to: the project name (defaults to the directory). |
| `--new-id` |  |  | Without --to: replace the id (copied project) and clear its registration. |


### `tuvl upgrade self`

Install another tuvl version from PyPI on this machine. A person confirms in their terminal.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--to` | TEXT |  | The version to install (default: the latest stable). |
| `--pre` |  |  | Consider pre-releases for the latest version. |
| `--check` |  |  | Show the plan and change nothing. |
| `--json` |  |  | Print the plan as JSON (with --check). |


## `tuvl register`


### `tuvl register developer` *(toolchain)*

Register yourself at the team's collector and keep your token (it sends and reads for you).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--name` | TEXT |  | Your name (default: your git name) |
| `--email` | TEXT |  | Your email (default: your git email) |
| `--code` | TEXT |  | The team's join code, from whoever runs the collector |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


### `tuvl register project` *(toolchain)*

List this project in the public catalogue. Optional, open, no sign-in.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |
| `--nest` | TEXT |  | Registry URL (TUVL_NEST_URL). |
| `--remote` | TEXT | `origin` | The git remote that holds the project's repository. |
| `--no-verify` |  |  | List the project without pushing the one-time tag. |
| `--keep-tag` |  |  | Leave the one-time tag on the remote. |
| `--yes`, `-y` |  |  | Skip the confirmations. |


## `tuvl update`


### `tuvl update skills` *(toolchain)*

Refresh AGENTS.md and the skills to this tuvl version (removes the retired skills).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--diff` |  |  | Show what would change; write nothing |


## `tuvl generate`


### `tuvl generate code` *(toolchain)*

Generate schemas, stubs, prompts and tests (zero tokens); with --spec, build a spec's models and workflows.

Arguments: `[workflow]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--check` |  |  | Write nothing; exit 1 if anything would change |
| `--spec` | TEXT |  | An approved spec (id, name or file): build its models and workflows from its tasks |
| `--task` | TEXT (repeatable) |  | Task(s) for the agent: 3, T3, 1,3 or a full id (repeatable) |
| `--all` |  |  | With --spec: every agent task not yet implemented |
| `--no-agent` |  |  | With --spec: only the deterministic part, no agent |
| `--agent` | TEXT |  | With --spec: the coding agent (default: yours) |
| `--max-attempts` | INTEGER | `3` | Tries per task |
| `--budget` | FLOAT | `1.0` | Most USD one attempt may spend (Claude Code) |
| `--timeout` | FLOAT | `900` | Seconds per attempt |
| `--model` | TEXT |  | Model, if the agent takes one |
| `--base` | TEXT |  | Branch to start from (default develop) |
| `--no-pr` |  |  | Commit on the branches; push nothing |
| `--ready` |  |  | Open pull requests ready for review, not as drafts |
| `--continue` |  |  | After a failed task go on with those independent of it |
| `--keep-worktree` |  |  | Leave the work folders in .tuvl/worktrees |
| `--consent` |  |  | Agree that spec and project files are sent to your agent |
| `--review` | TEXT | `static` | With --spec, review each task's Python before committing: none, static (the C-rules and ruff, free) or agent (static plus a second opinion from a coding agent) |
| `--review-blocking` | TEXT | `off` | Agent findings at least this severe fail the task: off, high, medium or low |
| `--reviewer` | TEXT |  | The reviewing agent (default: another one if you have it) |


### `tuvl generate key`

Generate a key: the access-token signing key, or a bundle signing or encryption keypair.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--write`, `-w` |  |  | Write TUVL_SIGNING_KEY into the project .env instead of only printing it. |
| `--force`, `-f` |  |  | Overwrite an existing TUVL_SIGNING_KEY in .env (use with --write). |
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory whose .env to update (with --write). |
| `--type` | TEXT | `signing` | signing (TUVL_SIGNING_KEY for access tokens), oidc-rsa (TUVL_OIDC_RSA_KEY for an OpenID provider's RS256 ID tokens), bundle-sign (Ed25519 keypair) or bundle-encrypt (X25519 keypair) for `tuvl ship --format bundle`. |
| `--out`, `-o` | PATH |  | Bundle keys with --write: path stem for <stem>.key and <stem>.pub (default: ~/.tuvl/keys/<type>). Keep it outside the project. |
| `--json` |  |  | Bundle keys: machine-readable output. |


### `tuvl generate lock` *(toolchain)*

Pin model ids, artifact hashes, judge/decision models and MCP schemas.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--check` |  |  | Write nothing; exit 1 if tuvl.lock is missing or stale |
| `--mcp/--no-mcp` |  | on | List MCP servers live to pin/verify tool schemas |


### `tuvl generate rls`

Print idempotent RLS-enable + tenant-isolation policy SQL for every tenant-scoped table.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY |  | Path to the tuvl project directory. Defaults to current directory. |
| `--out`, `-o` | PATH |  | Write the SQL to this file instead of stdout. |


### `tuvl generate spec` *(toolchain)*

A coding agent writes a draft spec from an idea, on a spec/<id> branch with a pull request.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--idea` | TEXT (repeatable) |  | Idea(s) to write the spec from (repeatable) |
| `--from` | PATH (repeatable) |  | Import this file/folder as a new idea (and commit it) first |
| `--title` | TEXT |  | Spec title (default: the idea's) |
| `--agent` | TEXT |  | Coding agent for this run (default: yours) |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--max-attempts` | INTEGER | `3` | Tries before giving up |
| `--budget` | FLOAT | `1.0` | Most USD one attempt may spend (Claude Code) |
| `--timeout` | FLOAT | `600` | Seconds per attempt |
| `--model` | TEXT |  | Model, if the agent takes one |
| `--base` | TEXT |  | Branch to start from (default develop) |
| `--dry-run` |  |  | Show the plan and what would be sent; run nothing |
| `--show-prompt` |  |  | Print the exact prompt |
| `--yes`, `-y` |  |  | Do not ask before committing the draft |
| `--consent` |  |  | Agree that idea files are sent to your coding agent |
| `--no-pr` |  |  | Commit on the branch; push nothing |
| `--ready` |  |  | Open the pull request ready for review, not as a draft |
| `--keep-worktree` |  |  | Leave the work folder in .tuvl/worktrees |
| `--here` |  |  | Write the draft into this folder, uncommitted: no branch, no pull request |


### `tuvl generate tasks` *(toolchain)*

Derive the task list from an approved spec: one task per new model, step and example. Zero tokens.

Arguments: `<spec>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--dry-run` |  |  | Print the task list; needs no approval, writes nothing |


### `tuvl generate ui-spec` *(toolchain)*

Write ui/specs/: how to build the UI on this backend (zero tokens).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--workflow`, `-w` | TEXT (repeatable) |  | Only this workflow (repeatable) |
| `--all` |  |  | Also write workflows whose tasks are not all done |
| `--no-tests` |  |  | Do not run the tests: implemented tasks count as done |
| `--base-url` | TEXT | `http://localhost:8885` | The backend URL shown in the snippets |
| `--check` |  |  | Write nothing; exit 1 if ui/specs/ is not what would be written |
| `--json` |  |  | Machine-readable result |


## `tuvl approve`


### `tuvl approve deploy` *(toolchain)*

Approve one waiting deploy: exactly what it will send, to that cloud, once, within 30 minutes.

Arguments: `<code>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | Path to the tuvl project. |


### `tuvl approve spec` *(toolchain)*

Approve a spec: record who, when and a hash of the body. Any later edit makes it a draft again.

Arguments: `<spec>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--force` |  |  | Approve although `lint spec` reports errors |


## `tuvl reject`


### `tuvl reject spec` *(toolchain)*

Send a spec back to draft with a reason (clears any approval).

Arguments: `<spec>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--reason` | TEXT |  | Why it goes back to draft |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


## `tuvl reopen`


### `tuvl reopen spec` *(toolchain)*

Withdraw an approval so the spec can be edited.

Arguments: `<spec>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


## `tuvl renumber`


### `tuvl renumber idea` *(toolchain)*

Give an idea a new number (after a duplicate) and rewrite every spec and task id derived from it.

Arguments: `<idea>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--to` | TEXT |  | New idea id (default: the next free one) |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


## `tuvl lint`


### `tuvl lint project` *(toolchain)*

Validate a tuvl project — YAMLs, code agents, workflow contracts, and more.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Path to the tuvl project directory (contains config.yaml, models/, workflows/, etc.). |
| `--strict` |  |  | Treat warnings as errors (non-zero exit if any warnings). |
| `--json` |  |  | Print a machine-readable report (for CI and coding agents). |


### `tuvl lint spec` *(toolchain)*

Is the spec complete and consistent? Deterministic, zero tokens (S001–S021).

Arguments: `[paths]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--strict` |  |  | Warnings fail too |
| `--json` |  |  | Machine-readable report |


## `tuvl verify`


### `tuvl verify audit` *(toolchain)*

Check the ledger's hash chain, schema, order and recorded head. Exit 1 if it was altered.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


### `tuvl verify bundle`

Verify a bundle: signature and payload hash first, then (with a key) decrypt and check every file.

Arguments: `<path>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--verify-key` | TEXT |  | Trusted Ed25519 public key: a file holding base64, a base64 literal, or env:NAME. |
| `--decrypt-key` | TEXT |  | X25519 private key (file or env:NAME) to decrypt and check the payload. Default: TUVL_BUNDLE_DECRYPT_KEY when set. |
| `--json` |  |  | Machine-readable result |


### `tuvl verify lock` *(toolchain)*

Is tuvl.lock up to date? Exits 1 if it is missing or stale.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--mcp/--no-mcp` |  | on | List MCP servers live to verify tool schemas |


### `tuvl verify rls`

Verify every tenant-scoped table has the ``tuvl_tenant_isolation`` RLS policy installed.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY |  | Path to the tuvl project directory. Defaults to current directory. |


### `tuvl verify spec` *(toolchain)*

Does the implementation match the spec, step by step? Zero tokens (R001–R010).

Arguments: `[paths]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--strict` |  |  | Unfinished work (pending, untested) fails too |
| `--no-tests` |  |  | Skip running tests (R009/R010 not checked) |
| `--json` |  |  | Machine-readable report |


### `tuvl verify ui-spec` *(toolchain)*

Is ui/specs/ what `tuvl generate ui-spec` would write now? Exits 1 if not.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--no-tests` |  |  | Do not run the tests: implemented counts as done |
| `--base-url` | TEXT |  | The backend URL in the snippets |
| `--json` |  |  | Machine-readable result |


## `tuvl check`


### `tuvl check agent` *(toolchain)*

Check the selected agent starts, then run it once on a trivial task in a scratch folder.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--yes`, `-y` |  |  | Do not ask before spending tokens |


### `tuvl check dev-telemetry` *(toolchain)*

Ask the collector who your token is; exits 1 when it does not accept it.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--flush` |  |  | Also send everything that is queued |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


### `tuvl check storage`

Write, read and delete a probe object in each store (read-only stores: list only).

Arguments: `[name]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |
| `--json` |  |  | Machine-readable output. |


### `tuvl check system`

Check the project: configuration, models, storage, git and coding-agent files.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--live` |  |  | Also make one minimal call per model (spends a few tokens) |
| `--json` |  |  | Machine-readable report |
| `--only` | TEXT |  | Run only these check groups (comma-separated) |
| `--skip` | TEXT |  | Skip these check groups (comma-separated) |
| `--strict` |  |  | Exit 2 when there are warnings (and no failures) |
| `--fix` |  |  | Apply the safe fixes some checks offer, then re-check |
| `--quiet`, `-q` |  |  | Show only warnings and failures |
| `--verbose` |  |  | Show the detail of passing checks too |


## `tuvl review`


### `tuvl review code` *(toolchain)*

Check the Python of code agents against tuvl's rules (C001…) and ruff. Zero tokens.

Arguments: `[paths]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--base` | TEXT |  | Only files changed since this branch or commit |
| `--strict` |  |  | Warnings fail too |
| `--no-ruff` |  |  | Skip the ruff pass |
| `--agent` |  |  | Also ask a coding agent for a second opinion (spends tokens) |
| `--reviewer` | TEXT |  | The reviewing agent (implies --agent) |
| `--spec` | TEXT |  | Only the code of this spec's tasks (id, name or file); with --agent, also the spec the code is judged against |
| `--task` | TEXT (repeatable) |  | Only the code of these tasks: 3, T3, 1,3 or a full id (repeatable) |
| `--blocking` | TEXT | `off` | Agent findings at least this severe fail: off, high, medium, low |
| `--post` |  |  | With --agent: comment the review on this branch's pull request |
| `--consent` |  |  | Agree that the code is sent to the reviewing agent |
| `--budget` | FLOAT | `1.0` | Most USD the review may spend (Claude Code) |
| `--timeout` | FLOAT | `600` | Seconds for the review |
| `--explain` | TEXT |  | Explain a rule code (C001…) and exit |
| `--json` |  |  | Machine-readable report |


## `tuvl run`


### `tuvl run tests` *(toolchain)*

Run the project's tests (offline unless --live).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--live` |  |  | Let unmocked model and tool agents call out |
| `--allow-uncertain` |  |  | An 'uncertain' judge verdict passes |
| `--strict` |  |  | Also fail on stubbed results and untrusted judge calibration (CI) |
| `--only`, `-k` | TEXT |  | Run tests whose name contains this |
| `--json` |  |  | Machine-readable report |


### `tuvl run workflow`

Start a run of a workflow on a running server and follow it. Exits 1 if it fails.

Arguments: `<name>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--payload`, `-p` | TEXT | `{}` | The workflow's input, as JSON |
| `--url`, `-u` | TEXT | `http://localhost:8885` | tuvl server base URL (`TUVL_URL`) |
| `--token` | TEXT |  | Access token (`TUVL_TOKEN`) |


## `tuvl serve`


### `tuvl serve app`

Start the engine in production mode (uvicorn).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--port`, `-p` | INTEGER | `8885` | Port to bind the engine on. |
| `--host` | TEXT | `0.0.0.0` | Host interface to bind. |
| `--workers`, `-w` | INTEGER | `1` | Number of uvicorn workers. |
| `--project-dir`, `-d` | DIRECTORY |  | Path to the tuvl project directory (contains models/, workflows/, etc.). Defaults to current directory. |
| `--allow-host`, `-H` | TEXT (repeatable) |  | Restrict access to this IP or CIDR (e.g. --allow-host 10.0.0.0/8). Can be repeated. When set, all other IPs (except localhost) are rejected. |
| `--role` | TEXT | `all` | all: serve HTTP and execute queued runs; api: serve HTTP, executing only synchronous requests inline; worker: execute queued runs (HTTP still serves health). |
| `--concurrency`, `-c` | INTEGER RANGE | `8` | Runs each process executes at once. |
| `--graceful-timeout` | INTEGER RANGE | `20` | Seconds to let open requests finish after SIGTERM, before the runtime drains. |
| `--drain-timeout` | FLOAT RANGE | `20.0` | Seconds the worker waits for running runs at shutdown. A run still going is interrupted; its lease expires and another worker resumes it. |
| `--forwarded-allow-ips` | TEXT |  | Proxies (IPs or CIDRs, comma-separated) whose X-Forwarded-For is trusted, so --allow-host sees the real client. Behind an ingress set the ingress network; '*' trusts every sender and lets a client spoof its address. Default: 127.0.0.1. |
| `--limit-max-requests` | INTEGER RANGE |  | Restart each worker after this many requests (bounds slow memory growth). |
| `--bundle` | FILE |  | Serve a signed .tuvlpkg bundle instead of a project directory. |
| `--verify-key` | TEXT |  | With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). Default: TUVL_BUNDLE_VERIFY_KEY. Required. |
| `--decrypt-key` | TEXT |  | With --bundle: the X25519 private key (file, base64 or env:NAME). Default: TUVL_BUNDLE_DECRYPT_KEY. |
| `--env-file` | FILE |  | With --bundle: variables added to the environment the bundle runs with. |
| `--extract-dir` | PATH |  | With --bundle: extract here (empty, or private to you) and keep it; default: a private temporary directory removed at shutdown. |


### `tuvl serve mcp` *(toolchain)*

Serve development tools to a coding agent over MCP (stdio).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--allow-write` |  |  | Also offer codegen_write, run_workflow, pin_fixture |


## `tuvl follow`


### `tuvl follow run`

Follow a run's events until it ends. Exits 1 if it fails.

Arguments: `<run_id>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--url`, `-u` | TEXT | `http://localhost:8885` | tuvl server base URL (`TUVL_URL`) |
| `--token` | TEXT |  | Access token (`TUVL_TOKEN`) |


## `tuvl pin`


### `tuvl pin run`

Export a run's journal to tests/fixtures/<workflow>/<name>.journal.json for `replay:`.

Arguments: `<run_id>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--name`, `-n` | TEXT |  | Fixture name (default: the run id) |
| `--project-dir`, `-d` | PATH | `.` |  |
| `--url`, `-u` | TEXT | `http://localhost:8885` | tuvl server base URL (`TUVL_URL`) |
| `--token`, `-t` | TEXT |  | Bearer token (a run you started, or iam:admin) (`TUVL_TOKEN`) |


## `tuvl replay`


### `tuvl replay runs` *(toolchain)*

Re-run pinned journals through the local project; fail if the end or output differ.

Arguments: `<fixtures>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` |  |
| `--json` |  |  |  |


## `tuvl list`


### `tuvl list agents` *(toolchain)*

Show every known coding agent, whether it is installed, and which one is selected.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable list |


### `tuvl list branches` *(toolchain)*

Where the branches of each spec's work stand: spec, scaffold and one per task, and what to merge next.

Arguments: `[spec_file]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable report |


### `tuvl list ideas` *(toolchain)*

List the project's ideas and the specs generated from each.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable list |


### `tuvl list objects`

List objects in a store.

Arguments: `<name>` `[prefix]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--limit`, `-n` | INTEGER RANGE | `100` |  |
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |


### `tuvl list runs`

Recent runs, newest first.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--workflow`, `-w` | TEXT |  | Only this workflow |
| `--status`, `-s` | TEXT |  | Only this status |
| `--limit`, `-n` | INTEGER | `20` |  |
| `--json` |  |  |  |
| `--url`, `-u` | TEXT | `http://localhost:8885` | tuvl server base URL (`TUVL_URL`) |
| `--token`, `-t` | TEXT |  | Bearer token (a run you started, or iam:admin) (`TUVL_TOKEN`) |


### `tuvl list specs` *(toolchain)*

List the specs with their id, status (approved / draft / stale) and approver.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable list |


### `tuvl list tasks` *(toolchain)*

Derive every task's status from the project (validate, tests, lock).

Arguments: `[spec_file]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--strict` |  |  | Exit 1 unless every task is done (none blocked or stale) |
| `--no-tests` |  |  | Skip running tests (nothing reaches tested/done) |
| `--json` |  |  | Machine-readable status |
| `--watch`, `-w` |  |  | Keep refreshing, with live codegen progress, until Ctrl-C |
| `--interval` | FLOAT | `2.0` | Seconds between refreshes |


### `tuvl list team-activity` *(toolchain)*

The team's recent development actions, from the collector (what everyone on the project did).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--actor` | TEXT |  | Only this developer (name or initials) |
| `--entity` | TEXT |  | Only events about this idea, spec or task |
| `--kind` | TEXT |  | Only this event kind, e.g. task.failed |
| `--limit`, `-n` | INTEGER | `30` | How many events |
| `--json` |  |  | Machine-readable events |


## `tuvl show`


### `tuvl show audit` *(toolchain)*

Show recorded events, oldest first.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--entity` | TEXT |  | An idea, spec or task id; an idea covers its specs and tasks |
| `--actor` | TEXT |  | Initials or name |
| `--kind` | TEXT |  | Event kind or prefix, e.g. spec. |
| `--since` | TEXT |  | 2d, 12h, 30m or a date |
| `--limit`, `-n` | INTEGER | `50` | Newest N events (0 = all) |
| `--follow`, `-f` |  |  | Keep printing new events |
| `--json` |  |  | Machine-readable events |


### `tuvl show dev-telemetry` *(toolchain)*

Show whether developer telemetry is on, where it goes, who you are there and what is waiting to be sent.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable status |


### `tuvl show drift` *(toolchain)*

Show how each spec moved since its plan: stale tasks, uncovered sections.

Arguments: `[spec_file]`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable diff |


### `tuvl show event` *(toolchain)*

Show one event in full, or every event about an idea, spec or task.

Arguments: `<ref>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |


### `tuvl show idea` *(toolchain)*

Show one idea: its files, their hashes and the specs generated from it.

Arguments: `<idea>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable record |


### `tuvl show project` *(toolchain)*

Print the project record.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |
| `--json` |  |  | Machine-readable output. |


### `tuvl show run`

One run: status, end, output, cost (JSON).

Arguments: `<run_id>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--url`, `-u` | TEXT | `http://localhost:8885` | tuvl server base URL (`TUVL_URL`) |
| `--token`, `-t` | TEXT |  | Bearer token (a run you started, or iam:admin) (`TUVL_TOKEN`) |


### `tuvl show task` *(toolchain)*

Show one task in full: what it builds, what it waits for and the spec section it came from.

Arguments: `<task>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--spec` | TEXT |  | The spec (default: the task's own) |
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--json` |  |  | Machine-readable record |


## `tuvl export`


### `tuvl export audit` *(toolchain)*

Export the ledger (optionally one entity's history) as JSON or CSV.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--format` | TEXT | `json` | json or csv |
| `--output`, `-o` | PATH |  | Write here instead of stdout |
| `--entity` | TEXT |  |  |


## `tuvl prune`


### `tuvl prune memory`

Erase memories: all of one owner's (--key), or those older than an age (--older-than). Not both.

Arguments: `<collection>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--key`, `-k` | TEXT |  | Erase every memory of this owner. |
| `--older-than` | TEXT |  | Erase memories older than this (30d, 12h). |
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |


### `tuvl prune runs`

Remove runs that ended before --older-than, with their journal, checkpoints, approvals, webhook deliveries and drafts. A run that is queued, running, waiting or paused is never removed. Uploaded files stay unless --with-uploads. Try --dry-run first.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--older-than` | TEXT |  | Remove runs that ended longer ago than this (30d, 12h). |
| `--status`, `-s` | TEXT (repeatable) |  | Only runs that ended this way (repeatable): completed, failed, aborted, compensated. |
| `--dry-run` |  |  | Say what would be removed and remove nothing. |
| `--with-uploads` |  |  | Also delete the files the runs' triggers stored in a store. |
| `--batch` | INTEGER RANGE | `500` | Runs removed per commit. |
| `--project-dir`, `-d` | DIRECTORY | `.` | Project directory. |


### `tuvl prune traces` *(toolchain)*

Delete trace files (prompts, agent output) older than N days. The ledger is kept.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH | `.` | tuvl project directory |
| `--older-than` | FLOAT | `30` | Days; the trace only, never the ledger |


## `tuvl db`


### `tuvl db migrate`

Apply the pending migrations/*.sql to the primary database, in order and once each.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY |  | The project whose migrations/ to apply. Defaults to the current directory. |
| `--bundle` | FILE |  | Apply the migrations of a signed .tuvlpkg bundle instead of a project directory. |
| `--verify-key` | TEXT |  | With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). Default: TUVL_BUNDLE_VERIFY_KEY. Required. |
| `--decrypt-key` | TEXT |  | With --bundle: the X25519 private key (file, base64 or env:NAME). Default: TUVL_BUNDLE_DECRYPT_KEY. |
| `--env-file` | FILE |  | Variables added to the environment the datasource is read with; with --bundle, the environment the bundle is served with. |
| `--dry-run` |  |  | Say what would run or be recorded; change nothing. |
| `--mark-applied` | TEXT |  | Record the migrations up to and including NAME as applied without running them: once, for a database whose files were applied by other means. |


## `tuvl iam`

Options for every `tuvl iam` command:

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | PATH |  | tuvl project directory |
| `--email`, `-u` | TEXT |  | Administrator email to sign in as. (`TUVL_IAM_EMAIL`) |
| `--password-stdin` |  |  | Read the administrator password from stdin (else TUVL_IAM_PASSWORD, else a prompt). |
| `--bundle` | FILE |  | Work on a signed .tuvlpkg bundle instead of a project directory. |
| `--verify-key` | TEXT |  | With --bundle: the trusted Ed25519 public key (file, base64 or env:NAME). Default: TUVL_BUNDLE_VERIFY_KEY. Required. |
| `--decrypt-key` | TEXT |  | With --bundle: the X25519 private key (file, base64 or env:NAME). Default: TUVL_BUNDLE_DECRYPT_KEY. |
| `--env-file` | FILE |  | With --bundle: the environment the bundle is served with, over the process's. |


### `tuvl iam app-roles assign`

Give a user a client application's role.

Arguments: `<email>` `<client>` `<role>`


### `tuvl iam app-roles grant`

Make a role here carry a client role: everyone holding it gets that role in the client.

Arguments: `<role>` `<client>` `<app_role>`


### `tuvl iam app-roles list`

List the roles client applications published.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--client` | TEXT |  | Only this client's roles. |


### `tuvl iam app-roles revoke`

Take a client role from a user (a role that carries it still gives it).

Arguments: `<email>` `<client>` `<role>`


### `tuvl iam app-roles show`

The client roles a user holds, directly or through their roles.

Arguments: `<email>`


### `tuvl iam app-roles ungrant`

Stop a role here carrying a client role.

Arguments: `<role>` `<client>` `<app_role>`


### `tuvl iam check`

Is every scope this project enforces granted by an active role? Exits 1 if not.


### `tuvl iam clients list`

List the OIDCClient applications (files, and the ones an administrator registered) and how many roles each published.


### `tuvl iam directories create`

Add a directory of people.

Arguments: `<directory_id>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--name` | TEXT |  | The name people see. |
| `--description` | TEXT |  |  |


### `tuvl iam directories list`

List the directories of people and how many people each holds.


### `tuvl iam export` *(toolchain)*

Write the live roles as a RoleSeed document for the next fresh database.

| Option | Value | Default | What it does |
|---|---|---|---|
| `--out`, `-o` | PATH |  | Write to this file instead of stdout. |


### `tuvl iam publish-roles`

Send this module's roles to its central tuvl IAM (federation files with provider: tuvl).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--provider` | TEXT |  | Only this federation provider. |


### `tuvl iam reset-admin`

Break-glass: make EMAIL an active administrator with a new password. Asks for no login.

Arguments: `<email>`


### `tuvl iam roles add-user`

Give a user a role.

Arguments: `<name>` `<email>`


### `tuvl iam roles create`

Create a role.

Arguments: `<name>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--description` | TEXT |  | What the role is for. |
| `--scope`, `-s` | TEXT (repeatable) |  | A scope to grant (repeatable). |


### `tuvl iam roles delete`

Delete a role (refused while it has members unless --force).

Arguments: `<name>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--force` |  |  | Delete even when users still hold the role. |
| `--yes`, `-y` |  |  | Do not ask to confirm. |


### `tuvl iam roles disable`

Disable a role: it keeps its members and scopes but grants nothing until enabled.

Arguments: `<name>`


### `tuvl iam roles enable`

Enable a role again.

Arguments: `<name>`


### `tuvl iam roles grant`

Grant a scope to a role.

Arguments: `<name>` `<scope>`


### `tuvl iam roles list`

List roles with their scopes and member counts.


### `tuvl iam roles remove-user`

Take a role away from a user (they are signed out).

Arguments: `<name>` `<email>`


### `tuvl iam roles revoke`

Take a scope away from a role (its holders are signed out).

Arguments: `<name>` `<scope>`


### `tuvl iam scopes list`

List the scopes this project enforces and what each guards.


### `tuvl iam users create`

Create a user. The password is prompted (or TUVL_IAM_NEW_PASSWORD) unless --no-password.

Arguments: `<email>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--first-name` | TEXT |  |  |
| `--last-name` | TEXT |  |  |
| `--phone` | TEXT |  |  |
| `--role`, `-r` | TEXT (repeatable) |  | A role to give (repeatable). |
| `--no-password` |  |  | Create the user with no password; give them `users invite`. |
| `--directory` | TEXT | `default` | The directory of people to put the user in. |


### `tuvl iam users disable`

Stop a user signing in (their sessions end).

Arguments: `<email>`


### `tuvl iam users enable`

Let a disabled user sign in again.

Arguments: `<email>`


### `tuvl iam users invite`

Make a one-time link for a user to set their own password, and print it.

Arguments: `<email>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--url` | TEXT |  | Your app's set-password address with {token} where the token goes, for example 'https://app.example.com/#/set-password?token={token}'. Without it only the token is printed. |
| `--hours` | INTEGER | `72` | How long the link works (1 to 720). |


### `tuvl iam users list`

List users with their directory and roles.


### `tuvl iam users unlock`

Let a user who is made to wait after failed sign-ins try again now.

Arguments: `<email>`


### `tuvl publish` *(toolchain)*

Send a signed bundle to a host's version store with a publish key, without deploying it (for CI).

| Option | Value | Default | What it does |
|---|---|---|---|
| `--project-dir`, `-d` | DIRECTORY | `.` | The tuvl project to publish. |
| `--bundle` | FILE |  | Send this bundle (.tuvlpkg, signed and encrypted to the host's key) as it is, instead of building one. |
| `--url` | TEXT |  | The host (https://host). Default: TUVL_CLOUD_URL. Required. |
| `--token-stdin` |  |  | Read the publish key from standard input. Default: TUVL_PUBLISH_TOKEN. It is never taken from an argument. |
| `--sign-key` | TEXT |  | Sign with this Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY. |
| `--encrypt-to` | TEXT |  | The host's bundle key (X25519, a file holding base64, or base64). Default: TUVL_BUNDLE_ENCRYPT_TO. |
| `--recipient-key-id` | TEXT |  | The host's bundle key id, as its console shows it. |
| `--tag` | TEXT |  | The release tag; refused unless it is v<version>. Default: GITHUB_REF_NAME on a tag build, else none. |
| `--project-version` | TEXT |  | The version the bundle carries, in place of the one in pyproject.toml (a digit first, then letters, digits and . + _ -, at most 40 characters). Not with --bundle. |
| `--version-from-tag` |  |  | The version the bundle carries is the tag without its leading v. With --bundle: only checks that the tag is v<the bundle's version>. |
| `--commit` | TEXT |  | The commit, for the host to show. Default: GITHUB_SHA. |
| `--repository` | TEXT |  | The repository, for the host to show. Default: from GitHub Actions. |
| `--ci-run` | TEXT |  | A link to the CI run. Default: from GitHub Actions. |
| `--ui` | PATH |  | Carry this web UI folder. Default: spec.ui.dir in config.yaml. |
| `--no-ui` |  |  | Leave the web UI out. |
| `--allow-dirty` |  |  | Build although the working tree has uncommitted changes. |
| `--allow-incomplete` |  |  | Build although some spec tasks are not done. |
| `--strict` |  |  | Treat validation warnings as errors. |
| `--json` |  |  | Print the host's answer as JSON on stdout. |


## `tuvl reseal`


### `tuvl reseal bundle`

Sign a verified bundle again for another host or recipient; the payload stays byte for byte.

Arguments: `<path>`

| Option | Value | Default | What it does |
|---|---|---|---|
| `--output`, `-o` | FILE |  | Where the re-sealed .tuvlpkg is written. |
| `--verify-key` | TEXT |  | The original signer's trusted Ed25519 public key: a file holding base64, a base64 literal, or env:NAME. |
| `--decrypt-key` | TEXT |  | X25519 private key (file or env:NAME) that opens an encrypted bundle. Default: TUVL_BUNDLE_DECRYPT_KEY when set. |
| `--sign-key` | TEXT |  | The new signer's Ed25519 private key (a file holding base64, or env:NAME). Default: TUVL_BUNDLE_SIGN_KEY. Required. |
| `--encrypt-to` | TEXT |  | The new recipient's X25519 public key (a file holding base64, or base64). Default: TUVL_BUNDLE_ENCRYPT_TO. |
| `--recipient-key-id` | TEXT |  | The recipient key's name in the envelope (default: its fingerprint). |
| `--no-encrypt` |  |  | Write the payload unencrypted, on purpose. |
| `--json` |  |  | Machine-readable result |
