# tuvl agents

The tuvl agent for your coding agent. One install teaches Claude Code, Codex, GitHub Copilot, Cursor, Gemini CLI or
Antigravity to do tuvl work end to end: check the machine, install or upgrade [tuvl](https://tuvl.org) from PyPI,
start a project, write the spec, build through the task loop, test, review, ship and deploy. Every outward step waits
for your go.

> This repository is a copy of `plugins/tuvl/` in [tuvl-io/tuvl](https://github.com/tuvl-io/tuvl), synced on every
> merge to tuvl's `main` and tagged with each stable tuvl release. Send issues and pull requests there; changes made
> only here are overwritten.

## Install

| Coding agent | Install |
|---|---|
| Claude Code | `/plugin marketplace add tuvl-io/tuvl-agents`, then `/plugin install tuvl@tuvl` |
| OpenAI Codex | `codex plugin marketplace add tuvl-io/tuvl-agents`, then install **tuvl** from `/plugins` |
| GitHub Copilot CLI | `copilot plugin install tuvl-io/tuvl-agents` |
| Cursor | import `https://github.com/tuvl-io/tuvl-agents` as a team marketplace, or copy the repository to `~/.cursor/plugins/local/tuvl` |
| Gemini CLI | `gemini extensions install https://github.com/tuvl-io/tuvl-agents` |
| Antigravity | `agy plugin install https://github.com/tuvl-io/tuvl-agents` |

Pin a release with its tag: `--ref v2.3.1` (Codex, Gemini CLI), `tuvl-io/tuvl-agents#v2.3.1` (Copilot).

Already in a tuvl project? You may need nothing from here: `tuvl init` wrote `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and the
skills into the project, `tuvl update skills` brings them up to date, and every coding agent above reads them. Install the plugin
for the work that comes before a project (installing tuvl, choosing a version) and for the Claude Code agent below.

## What it can do

Ask your agent *"what can the tuvl agent do?"*. The answer:

1. Check the machine; install or upgrade tuvl from PyPI
2. Create a project (`tuvl init`)
3. Write, check and propose specs
4. Plan and build through the task loop
5. Test and harden
6. Review code
7. Build the UI with `@tuvl/client`
8. Move a project to the latest tuvl
9. Package for production (`tuvl ship`: image, archive or signed plugin bundle)
10. Deploy to a tuvl cloud (`tuvl deploy --prod`; plain `tuvl deploy` tries the working folder in a development sandbox)
11. Run workflows, follow runs, answer approvals

## What waits for you

Before installing or upgrading software, deploying, publishing, tagging, merging or touching a shared host, the agent
stops and shows:

```
Found:    tuvl 2.1.0b6 (uv tool); PyPI has 2.1.0
Will run: uv tool install --force "tuvl[standard]==2.1.0"
Changes:  the tuvl command on this machine
Undo:     uv tool install --force "tuvl[standard]==2.1.0b6"
Go?
```

From tuvl 2.1.1, tuvl itself holds the decisions that belong to a person, whichever agent is driving:

- `tuvl approve spec`, `tuvl approve deploy` and `tuvl upgrade self` run only for a person at a terminal. Inside an
  agent's shell they print the line for you to run.
- `tuvl deploy --prod` (and a plain `tuvl deploy`) from an agent's shell waits (exit 3) for `tuvl approve deploy <digest>`, then deploys exactly the
  archive you approved.
- Approvals are recorded in the project's hash-chained audit ledger.

This stops an agent acting on its own initiative; it is not a security boundary. Codex, Cursor, Copilot CLI and
Antigravity are recognised only by having no terminal, and a shell without a terminal that has `CI=true` set counts as
CI, so `tuvl deploy` and `tuvl deploy --prod` go through there. Do not set `CI` in an agent's shell. Put the stop that must hold on the remote
side.

## What each agent gets

| | Skills `tuvl-agent`, `tuvl-install` | Always-on context | Agent and helpers | Command guard |
|---|---|---|---|---|
| Claude Code | yes | | `claude --agent tuvl`, with helpers on haiku, sonnet and opus | yes |
| Codex | yes | | | |
| Copilot CLI | yes | | | |
| Cursor | yes | | | |
| Gemini CLI | yes | `rules/AGENTS.md` (8 lines) | | |
| Antigravity | yes | `rules/AGENTS.md` (8 lines) | | |

The skills load only when a request needs them, so the plugin costs almost no context until you use it.

**Claude Code** gets the most:

- `claude --agent tuvl` starts the tuvl agent, with a capability banner at zero model tokens.
- Three helpers on fixed models: `tuvl-scout` (haiku) for look-ups, `tuvl-builder` (sonnet) for one build task,
  `tuvl-architect` (opus) for specs, reviews and release or deploy plans.
- A guard on shell commands: version checks such as `tuvl --version` run freely; installs, deploys, approvals,
  pushes and publishing ask you first; destructive commands such as `sudo pip install` or `docker system prune` are
  blocked. `tuvl lint`, `tuvl verify` and `tuvl check system` load the project's own code, so your permission
  settings decide them. If the guard cannot run, it blocks the command and says why.

## Choosing models for the tasks tuvl runs

When tuvl runs build tasks through your coding agent (`tuvl generate code --spec`), it picks the model per task:

```
tuvl use agent claude --tier light=haiku --tier standard=sonnet --tier deep=opus
```

Light covers `code` and `tool` steps, standard `llm`, `human`, `map` and `parallel`, deep `loop` and `decide`. A task
moves up one tier after two failed attempts. From tuvl 2.1.1.

## Requirements

- Python 3.13 or 3.14 and [uv](https://docs.astral.sh/uv/) to install tuvl; the agent offers to install uv.
- Docker for local Postgres and Redis.
- Python 3 on `PATH` for the Claude Code banner and guard.

## Layout

```
skills/                      tuvl-agent, tuvl-install (copies of the skills tuvl ships)
claude/agents/, claude/hooks/ Claude Code agent, helpers, banner and guard
claude-directory/            the edition for Anthropic's plugin directory: agents and skills only, no scripts
.claude-plugin/              Claude Code plugin and marketplace
plugin.json                  Agent Plugins manifest (Codex, Copilot, Cursor, Antigravity)
.agents/plugins/             Codex marketplace
.cursor-plugin/              Cursor plugin
rules/                       the always-on rule, for Antigravity and Gemini CLI
gemini-extension.json        Gemini CLI extension
```

## License

[Apache-2.0](LICENSE)
