# Coding agents

tuvl works with the coding agent you already use. Everything that matters lives in tuvl itself, so every agent gets
the same knowledge, the same tools and the same gates:

- **Knowledge:** `tuvl init` and `tuvl update skills` write `AGENTS.md` and the skills (`.agents/skills/`) into the
  project (in a folder that already holds a project `tuvl init` adds only the missing ones, and `tuvl update skills`
  brings them up to date). Skill `tuvl-agent` routes every request; `tuvl-install` installs and upgrades tuvl;
  `tuvl-upgrade` moves a project and its deployment to a newer tuvl.
- **Tools:** the CLI (`--json` on every read command) and the development MCP server, `tuvl serve mcp`.
- **Gates:** `tuvl approve spec`, `tuvl approve deploy` and `tuvl upgrade self` run only for a person at a terminal;
  `tuvl deploy --prod` (and a plain `tuvl deploy`, which goes to a development sandbox) from an agent's shell waits (exit 3) for `tuvl approve deploy <digest>`. You can
  [hand the spec and deploy approvals to your own agent](#letting-your-agent-approve).
- **Models:** `tuvl use agent <agent> --tier light=… --tier standard=… --tier deep=…` sets the model per kind of task
  for the tasks tuvl runs (`tuvl generate code --spec`).

## What each agent reads

| Agent | Instructions | Skills | How tuvl's gates recognise it |
|---|---|---|---|
| Claude Code | `CLAUDE.md` (written by tuvl, imports `AGENTS.md`) | `.claude/skills/` (a mirror tuvl writes) | `CLAUDECODE` in its shell |
| Gemini CLI | `GEMINI.md` (written by tuvl, imports `AGENTS.md`) | `.agents/skills/` | `GEMINI_CLI` in its shell |
| OpenAI Codex | `AGENTS.md` | `.agents/skills/` | no terminal in its shell |
| Cursor | `AGENTS.md` | `.agents/skills/` | no terminal in its shell |
| GitHub Copilot | `AGENTS.md` | `.agents/skills/` | no terminal in its shell |
| Antigravity | `AGENTS.md` | `.agents/skills/` | no terminal in its shell |
| any agent tuvl starts | the prompt tuvl gives it | as above | `TUVL_AGENT_SESSION`, set by tuvl |

`tuvl upgrade self` and `tuvl approve deploy` need a terminal, so every agent above is held at them. `tuvl deploy` (with or without `--prod`) is
held for every agent that sets one of the variables above, whether or not `CI` is set. An agent recognised only by
having no terminal is held **unless `CI=true` (or `GITHUB_ACTIONS=true`) is set in its shell**: it then counts as CI,
and the deploy goes through. Do not set `CI` in an agent's shell, and check that the agent does not set it itself.

These checks stop an agent acting on its own initiative. They are not a security boundary: an agent runs as your user
and can forge the signal. Put the stop that must hold on the remote side (a protected environment in CI, approval on
the deploy target). `tuvl approve spec`
checks the shell variables and the terminal, like `tuvl approve deploy`: with no terminal it refuses. Insight's
**Approve** button does not go through that command: the dev server shows a one-time code (six digits, two minutes, one
use, for that spec as it is now) in the terminal running `tuvl dev` (on its screen, a notice and the engine log), and
the spec is approved when that code is typed back in Insight; five wrong codes for a spec stop it for ten minutes. The
code is never in a response, a log or a file, so the dev key alone does not approve; an agent that started `tuvl dev`
itself sees its terminal, so start it yourself. The ledger entry says `via: insight`. Writing a spec as text in Insight
(`PUT /dev/text/specs/...`) cannot add or change `status: approved`, `approved_by`, `approved_at` or `approved_hash`;
keeping them or removing them is allowed. Keep spec approval in your own terminal or Insight, and keep your agent's
own prompt for shell commands switched on.

### Letting your agent approve

By default only you approve. If you want the agent you run yourself to approve specs, or to deploy without waiting
for `tuvl approve deploy`, say so where only you set it. Either of these, or both:

```bash
export TUVL_AGENT_APPROVALS=spec,deploy      # in the shell that starts your agent
```

```yaml
# .tuvl/agent.yaml: this developer, this machine, never committed
agent_approvals: [spec, deploy]
```

| Name | Hands over |
|---|---|
| `spec` | `tuvl approve spec`. `tuvl ship` needs no approval of its own: its gate passes once every spec is approved and unchanged |
| `deploy` | `tuvl approve deploy`, and `tuvl deploy --prod` and the development `tuvl deploy` go straight through instead of exiting 3 |
| `all` | both |

Names are separated by commas or spaces; a name that is no gate allows nothing, and `tuvl check system` says so. `tuvl
upgrade self` stays yours, and so does Insight's one-time code.

What stays the same:

- **An agent tuvl starts itself never gets it** (`tuvl generate code`, `tuvl review code --agent`, Insight's build
  buttons): what those agents build is held to your approval, whatever your shell or file says. The variable is not
  passed to them either.
- **It is recorded.** The spec's `approved_by` reads `Ada <ada@example.com> (by Claude Code)`; the ledger's
  `spec.approved` or `action.approved` entry carries `agent` and `delegated_by` (the variable or `.tuvl/agent.yaml`).
  You, at a terminal, are recorded as yourself even with the variable set. The review of the commit that records an
  approval is still the control, so look for `(by …)` in it.
- **Only you turn it on.** The refusal an agent gets does not name the switch, and the shipped agent instructions tell
  an agent never to set the variable or edit the file. Like the other checks it stops an agent acting on its own
  initiative; an agent running as your user can still write the file, so keep the stop that must hold on the remote
  side (a protected CI environment, approval on the deploy target).

`tuvl check system` shows which gates are handed over and where from.

### What an agent and a job get in their environment

A coding agent tuvl starts (`tuvl generate code`, `tuvl review code --agent`, Insight's build buttons) gets a chosen
environment: `PATH`, `HOME`, the user and shell, temporary folders, locale (`LANG`, `LC_*`), terminal, proxies and
certificate files, `XDG_*` folders, `GIT_CONFIG_GLOBAL`, and its own account and configuration variables
(`ANTHROPIC_*`, `CLAUDE_*`, `AWS_*` and the Vertex variables for Claude Code; `OPENAI_*` and `CODEX_*` for Codex;
`GEMINI_*` and `GOOGLE_*` for Gemini and Antigravity; `CURSOR_*`; `COPILOT_*`, `GH_*` and `GITHUB_*` for Copilot;
`AMP_*`). A `generic` command, whose needs tuvl does not know, gets your environment without what follows. Nothing named `TUVL_*` reaches it but the session marker tuvl sets (`TUVL_AGENT_SESSION`): not the dev key
(`TUVL_DEV_API_KEY`), the signing key or the IAM passwords; nor the database, Redis or other variables the project's
`.env` or `tuvl dev` set (a variable from the list above that the project's `.env` set is left out too: set the agent's key in your shell,
or sign in to the agent). A `tuvl`
command Insight starts (a job, a project check) runs without `TUVL_DEV_*` (except `TUVL_DEV_MODE`), without the named
server secrets (`TUVL_SIGNING_KEY`, `POSTGRES_PASSWORD`, `DATABASE_URL`, `REDIS_URL`, ...) and without what the
project's `.env` supplied: it reads that `.env` itself.

## Connecting `tuvl serve mcp`

The server is read-only unless started with `--allow-write`, and it refuses `TUVL_ENV=production`. For
[plugin bundles](bundles.md) it has `bundle_preview` (what would be packed, nothing signed or written) and
`verify_bundle` (signature and payload hash, with a public key only). It has no tool that signs or ships.

**Claude Code** — `.mcp.json`

```json
{ "mcpServers": { "tuvl": { "command": "tuvl", "args": ["serve", "mcp"] } } }
```

**Gemini CLI** — `.gemini/settings.json`

```json
{ "mcpServers": { "tuvl": { "command": "tuvl", "args": ["serve", "mcp"] } } }
```

**Codex** — `.codex/config.toml` (Codex reads a project's file once you trust the project)

```toml
[mcp_servers.tuvl]
command = "tuvl"
args = ["serve", "mcp"]
```

**Cursor** — `.cursor/mcp.json`

```json
{ "mcpServers": { "tuvl": { "command": "tuvl", "args": ["serve", "mcp"] } } }
```

**GitHub Copilot in VS Code** — `.vscode/mcp.json`

```json
{ "servers": { "tuvl": { "type": "stdio", "command": "tuvl", "args": ["serve", "mcp"] } } }
```

`tuvl ship` keeps all of these files, and the agents' folders, out of the production image.

## The tuvl agent plugin

For the work before a project exists (installing tuvl, choosing a version), install the tuvl agent as a plugin. It is
published at [tuvl-io/tuvl-agents](https://github.com/tuvl-io/tuvl-agents) and tagged there with each stable tuvl release.

| Coding agent | Install |
|---|---|
| Claude Code | `/plugin marketplace add tuvl-io/tuvl-agents`, then `/plugin install tuvl@tuvl`, then `claude --agent tuvl` |
| OpenAI Codex | `codex plugin marketplace add tuvl-io/tuvl-agents`, then install **tuvl** from `/plugins` |
| GitHub Copilot CLI | `copilot plugin install tuvl-io/tuvl-agents` |
| Cursor | import `https://github.com/tuvl-io/tuvl-agents` as a team marketplace |
| Gemini CLI | `gemini extensions install https://github.com/tuvl-io/tuvl-agents` |
| Antigravity | `agy plugin install https://github.com/tuvl-io/tuvl-agents` |

Every agent gets the `tuvl-agent` and `tuvl-install` skills. Claude Code also gets the tuvl agent itself: a main agent
and three helpers on fixed models (haiku for look-ups, sonnet for building, opus for specs, reviews and plans), a
capability banner, and a guard that lets version checks through, asks before installs, deploys, bundle signing, pushes and
publishing, and blocks destructive commands. Checks that load the project's code (`tuvl lint`, `tuvl verify`,
`tuvl check system`) are left to the person's permission settings; a guard that cannot run blocks the command.

The source is `plugins/tuvl/` in this repository, and tuvl-agents is a one-way copy of it. Every merge to `main`
that touches the plugin is synced (`.github/workflows/sync-agents.yml`, `scripts/publish_agents.sh`); after a stable
release reaches PyPI, the release workflow tags tuvl-agents with the plugin as released. To get the plugin that
matches one release, install that tag. The plugin's two skills are copies of the shipped ones and its versions follow
`make bump`; `tests/test_agent_plugin.py` checks both.

`plugins/tuvl/claude-directory/` is a second Claude Code edition, for Anthropic's plugin directory: the same agent and
skills with no hooks or scripts, so it has no start-up banner and no command guard. Its version also follows
`make bump`.
