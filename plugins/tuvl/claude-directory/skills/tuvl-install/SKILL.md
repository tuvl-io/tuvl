---
name: tuvl-install
description: "Check the machine and install or upgrade tuvl from PyPI with uv: prerequisites, latest version, plan, the person's go, verify, undo."
---

# Installing or upgrading tuvl

## 1. Check (read-only, run freely)

Run each as its own command, one per call, so each can be checked and approved on its own:

```bash
tuvl --version
command -v tuvl
uv tool list
uv python list --only-installed
docker --version
df -h ~
tuvl upgrade self --check --json
```

On a tuvl older than 2.1.1, `upgrade self` is absent; read the latest stable version with `python3 -m pip index versions tuvl` (first line; add `--pre` for betas).

tuvl needs Python 3.13 or 3.14. Postgres and Redis run in Docker for local work.

## 2. Plan

If tuvl is installed (2.1.1 or later), let it make the plan: `tuvl upgrade self --check --json` (add `--pre` for betas). The person then runs `tuvl upgrade self --to <version>` in their own terminal; tuvl refuses it inside an agent's shell. On older versions, or with no tuvl, plan by hand:


- How tuvl is installed now: `uv tool` (the expected way), pipx, a venv, or absent. A system-Python install is moved to `uv tool`.
- Target: the latest stable version from PyPI, or the beta the person asked for.
- If `uv` is absent, install it as uv's own instructions describe (https://docs.astral.sh/uv/getting-started/installation/); it needs the person's go like any install.
- Docker and Postgres need admin rights on the machine: report them as missing and let the person install them.

## 3. Ask

Show the stop format from `tuvl-agent` and wait for the person's go.

| Situation | Command | Undo |
|---|---|---|
| fresh install | `uv tool install "tuvl[standard]==<target>"` | `uv tool uninstall tuvl` |
| upgrade | `uv tool install --force "tuvl[standard]==<target>"` | `uv tool install --force "tuvl[standard]==<current>"` |

## 4. Verify

```bash
tuvl --version
tuvl check system
```

Inside a project, then run `tuvl update skills` so its skills match the new version, and report what changed.
