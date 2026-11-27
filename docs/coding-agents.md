# Coding agents

tuvl works with the coding agent you already use. Everything that matters lives in tuvl itself, so every agent gets
the same knowledge, the same tools and the same gates:

- **Knowledge:** `tuvl init` and `tuvl update skills` write `AGENTS.md` and the skills (`.agents/skills/`) into the
  project. Skill `tuvl-agent` routes every request; `tuvl-install` installs and upgrades tuvl.
- **Tools:** the CLI (`--json` on every read command) and the development MCP server, `tuvl serve mcp`.
- **Gates:** `tuvl approve spec`, `tuvl approve deploy` and `tuvl upgrade self` run only for a person at a terminal;
  `tuvl deploy` from an agent's shell waits (exit 3) for `tuvl approve deploy <digest>`.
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

`tuvl deploy` and `tuvl upgrade self` need a terminal, so every agent above is held at them. `tuvl approve spec`
checks only the shell variables: an agent that sets none of them and that a developer started themselves can approve a
spec. Keep spec approval in your own terminal, and keep your agent's own prompt for shell commands switched on.

## Connecting `tuvl serve mcp`

The server is read-only unless started with `--allow-write`, and it refuses `TUVL_ENV=production`.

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

## The Claude Code plugin

For Claude Code there is also a plugin with the tuvl agent itself: a main agent and three helpers on fixed models
(haiku for look-ups, sonnet for building, opus for specs, reviews and plans), a capability banner, and a guard that
lets read-only checks through, asks before installs, deploys, pushes and publishing, and blocks destructive commands.
It works before tuvl is installed, so it can install tuvl.

```
/plugin marketplace add tuvl-io/tuvl
/plugin install tuvl@tuvl
claude --agent tuvl
```

The plugin lives in this repository under `plugins/claude-code/` and is released with tuvl. Its two skills are copies
of the shipped `tuvl-agent` and `tuvl-install`; a test keeps them identical.
