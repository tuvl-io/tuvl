# Project identity and the catalogue

Every project made by `tuvl init` carries `.tuvl/project.yaml`: who built it, what it is, and a
stable id. A project can optionally be listed in the public catalogue (nest.tuvl.io). Nothing is sent
anywhere unless you register.

## The file

```yaml
kind: Project
version: v1
metadata:
  name: screening
spec:
  id: prj_01a141a1-9446-74f6-81e4-bc37135cfcf1-f8
  author: Jane Doe
  organization: Acme
  organization_url: https://acme.example   # optional
  email: jane@example.com
  type: dev                # poc | dev | production
  version: 0.1.0           # the app's own semver, not the engine's
  description: |
    Screens **candidate** applications.

    - scores CVs
    - routes edge cases to a human
  license: Apache-2.0             # optional
  repo: https://github.com/acme/screening
  registry:                # written by register, not by hand
    url: https://nest.tuvl.io
    id: prj_01a141a1-9446-74f6-81e4-bc37135cfcf1-f8
    registered_at: 2026-10-15T10:00:00Z
    digest: 3f9a1c0b7d2e4a55
```

| Field | Rules |
|---|---|
| `id` | Minted once by `tuvl init`; never changes. `prj_` + a UUIDv7 + two check characters |
| `name` | Required |
| `type` | `poc`, `dev` or `production` |
| `version` | Semver (`1.2.3`, `1.2.3-rc.1`) |
| `author`, `email` | Captured and sent to the Nest on registration so the owner can be reached; the Nest keeps them private and never shows them. The email must be a valid address if set |
| `organization`, `organization_url` | The organization the project belongs to, and an optional `http(s)` link to it. Both are shown in the catalogue |
| `description` | **Markdown**, up to 2000 characters |
| `repo` | `http(s)` URL if set |

The file is read fail-open: a project without it boots normally and `tuvl upgrade project` creates it.

### The id is self-checking

The two trailing characters are derived from the UUID. A typo or a half-edited id fails the check
and every project command (`show`, `set`, `register`), Insight and register refuse it. This guards against accidents and
copy-paste damage; it is **not a signature**: anyone can recompute the check. Ownership of a
listing is decided by the Nest: whoever holds the listing's entry secret may update it, and a claim on a listed id counts only if the Nest itself sees the verification tag.

A copied project shares its id with the original. Run `tuvl upgrade project --new-id` in the copy to
mint its own (this also clears the registration).

## Command line

```bash
tuvl show project [--json]            # the record; description rendered as Markdown
tuvl set project author "Jane Doe"
tuvl set project description @about.md          # read from a file
cat README.md | tuvl set project description -  # or stdin
tuvl upgrade project [--name N] [--new-id]   # create project.yaml
tuvl upgrade project --to VERSION [--check] [--json] [--yes] [--agent]
tuvl register project [--nest URL] [--remote NAME] [--no-verify] [--keep-tag] [-y]
```

`show project` also reports the registry state (not registered, up to date, changed since the last
registration, or id differs from the registered one) and the listing's label.

Listing is **optional and developer-only**: `register project` exists only where `tuvl-insight` is
installed, never in a production install. There is no account and no sign-in; see
[Listing and labels](#listing-and-labels).

## Upgrading a project

`tuvl upgrade project --to VERSION` brings a project to a newer tuvl. The CLI and the project's engine
are separate installs: the command reads the engine the project pins (`uv.lock` first, then `.venv`,
then the lowest version `pyproject.toml` allows) and says so when it cannot tell. Run it with the tuvl
you are moving to, so it knows that version's upgrade items. A project on 2.2.0, checked against
2.3.1:

```bash
uvx --from "tuvl[standard]==2.3.1" tuvl upgrade project --to 2.3.1 --check
```

It checks one item per change between the two versions (the "Read before upgrading" lists of the
changelog; from a beta of the target, only what came with the final release) and reports each
as applies, does not apply or cannot tell, with the file and line, in three groups:

- **Automatic**: the `tuvl` / `tuvl-insight` pins in `pyproject.toml` (released together; the removed
  extras become `standard`; a pre-release target adds `tuvl-insight` beside `tuvl[standard]`), `uv lock`
  and `uv sync`, `.tuvl/project.yaml`, `tuvl update skills` and `tuvl generate lock --no-mcp`
  (`tuvl.lock` records the tuvl version).
- **File edits**, for you or your coding agent: tuvl pins in CI, Dockerfiles and requirements files, a
  `deploy/Dockerfile` kept from an older `tuvl ship` (regenerate it with `tuvl ship --no-image --force`),
  documents under `deploy/` or `data/`, `deploy/Dockerfile.dockerignore`, symbolic links in shipped
  folders, guardrail keywords the engine refuses, http tool URLs built from values, Tests that expect
  `source: shadow`, scripts that approve specs, scripts and CI that run `tuvl deploy` without `--prod`,
  a `FederationProvider` whose `enabled` is not `true` or `false`, files over 5 MiB under `agents/`, scripts and
  CI that run `tuvl run workflow` or `tuvl follow run` (they exit 1 for every run that did not complete), a
  delivery agent that does not read why a set-password link is sent.
- **For a person**, printed and never done: `ALTER TABLE` for `bigint` and `numeric` columns, local
  store roots outside `./data/`, specs to approve again, row-level security in multi-tenant mode,
  `roles:manage` holders, `token_env` in `.tuvl/dev-telemetry.yaml`, calls to `/auth/bootstrap` (a production
  server never serves it), a web UI that another site may show in a frame (`TUVL_UI_FRAME_ANCESTORS`), a federation provider with
  `allowed_domains` that does not get a verified address (a Microsoft `tenant_id`, a provider of your own).

Without `--check` it shows the plan, asks (or `--yes`), and applies the automatic group only; it
refuses a git working tree with uncommitted changes unless `--allow-dirty`, so the upgrade is one diff
to review (a branch such as `upgrade/tuvl-2.3.1` is a good place). The automatic steps that need the
new engine, and the verification after them (`tuvl lint project`, `tuvl lint spec`,
`tuvl verify lock --no-mcp`, `tuvl run tests`, all offline), run as `uv run tuvl …` in the project's
own environment after `uv sync`; without `uv` and a `uv.lock` the command prints them instead. It never
runs `tuvl ship`, touches a database, deploys or approves.

`--agent` hands the remaining file edits to your coding agent (`tuvl use agent`), as `tuvl generate code`
does, with the same consent (`--consent`); the prompt names the `tuvl-upgrade` skill and each finding,
and leaves the steps for a person alone. Nothing is committed. `--json` writes one document (findings,
plan, applied, verification) to stdout. Exit codes: 0 nothing left, 1 manual steps remain (or a fix or
a check failed), 2 an error or a refusal.

The `tuvl-upgrade` skill (`.agents/skills/tuvl-upgrade/SKILL.md` after `tuvl update skills`) is the same upgrade
written for a coding agent and a person: it starts from this command's report and adds what each step means and how
to check it by hand.

## Insight

**Settings → Project** edits every field above. The description has an Edit / Preview toggle.

The **Catalogue** card shows the listing state, its label and a **Register** button (**Update listing**
once listed, and the card says when the project changed since). The dialog shows the exact payload and, when
verification can run, a checkbox: push a one-time tag to the project's git remote with your own git credentials,
then remove it. **Send** registers and, if that is ticked, verifies; the result names the label. The dialog says
why verification cannot run when it cannot (no repository URL, an `http` URL, no matching remote).

## What registration sends

```json
{
  "id": "01a141a1-9446-74f6-81e4-bc37135cfcf1",
  "name": "screening", "author": "Jane Doe", "organization": "Acme", "organization_url": "https://acme.example", "type": "dev", "version": "0.1.0",
  "description": "…", "license": "Apache-2.0", "repo": "https://…", "tuvl_version": "2.2.0"
}
```

plus `contact_email` when the email is set. The Nest lists the name, version, organization (with its link), type, licence, description and, once verified, the repository link; the author and email stay private. The Nest keys the entry by the
bare UUID; the check characters never leave your machine. The Nest is `https://nest.tuvl.io`, or `TUVL_NEST_URL` / `--nest` for a self-hosted one.

### Listing and labels

Registration is open: no account, no sign-in. The first registration returns an **entry secret**, shown once; it is what lets this
machine update the listing, and it is kept in `~/.config/tuvl/nest.json` (mode 0600), never in the project. In CI, set
`TUVL_NEST_ENTRY_SECRET`. Whoever holds the secret may update the listing; changing the repository URL resets its label.

The Nest also returns a one-time **challenge**. Unless `--no-verify` is given, `register project` shows the command, asks, then
creates the tag `tuvl-nest-verify-<hash>` on `HEAD`, pushes it to the remote (`--remote`, default `origin`, which must be the
project's `repo`) with your own git credentials, tells the Nest, and removes the tag again (`--keep-tag` leaves it). The tag
name is derived from a hash, so seeing it never reveals the challenge. The Nest then answers with a label:

| Label | Meaning |
|---|---|
| **Listed** | Self-declared. No push, or the push failed, or `--no-verify` |
| **Push confirmed** | This tool reported a successful push, but the Nest could not see it (a private repository), so it is not independently checked |
| **Verified** | The Nest itself ran `git ls-remote` on the public repository and found the tag |

Verified means the registrant controlled the repository when it was listed, not that the code is safe, and only a Verified listing
shows its repository link. Registering an id that is already listed without its entry secret is a **claim**: it changes nothing
unless the Nest sees its tag, and then it replaces an unverified owner; a Verified listing for another repository is never displaced.
A copied project shares its id (see above), so run `tuvl upgrade project --new-id` in the copy before listing it.

## Dev API (Insight)

Served by `tuvl dev` only; not mounted in production.

| Route | |
|---|---|
| `GET /dev/project` | the record plus `registration_state` (404 if the project has none) |
| `GET /dev/project/summary` | what the project holds: workflows, models, specs, tests, lock |
| `PUT /dev/project` | update editable fields; the id and registry block are ignored |
| `POST /dev/project/register/preview` | also returns what verification would do (`verification`: remote, URL, whether it matches `repo`, why not) |
| `POST /dev/project/register` | register; with `verify: true` (the developer's consent) also push the tag and report. Returns `label`, `claim`, `applied`, `pushed`, `notes` |
