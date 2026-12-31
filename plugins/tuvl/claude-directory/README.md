# tuvl

The tuvl agent for Claude Code. [tuvl](https://tuvl.org) is an open-source engine that runs AI workflows declared in
YAML. This plugin teaches Claude to do tuvl work: check the machine, install or upgrade tuvl from PyPI, start a
project, write the spec, build through the task loop, test, review, ship and deploy.

- Agent `tuvl`, with the helpers `tuvl-scout` (haiku), `tuvl-builder` (sonnet) and `tuvl-architect` (opus).
- Skills `tuvl-agent` (routes a tuvl request) and `tuvl-install` (installs and upgrades tuvl).

Start it with `claude --agent tuvl:tuvl`, or ask Claude for tuvl work.

## What waits for you

The instructions tell the agent to stop before it installs, upgrades, deploys, publishes, tags, merges or touches a
shared host, and to show what it will run, what changes and how to undo it. These are instructions; Claude Code's
permission prompts decide what runs. From tuvl 2.1.1, tuvl itself also holds `tuvl approve ...`,
`tuvl upgrade self` and `tuvl deploy` (with or without `--prod`) for a person. That is not a security boundary: do not set `CI` in the agent's
shell.

## What this edition leaves out

It has no hooks or scripts. The edition at [tuvl-io/tuvl-agents](https://github.com/tuvl-io/tuvl-agents) also has a
start-up banner and a guard that asks before, or blocks, certain shell commands. To use that one instead:
`/plugin marketplace add tuvl-io/tuvl-agents`, then `/plugin install tuvl@tuvl`.

## Network and data

The plugin has no code of its own and keeps no data. With your go, the agent downloads tuvl from PyPI (and uv, if it
is missing), and `tuvl deploy --prod` uploads your project to the tuvl cloud you choose (plain `tuvl deploy` uploads the working folder to a development sandbox there).

## Requirements

Python 3.13 or 3.14 and [uv](https://docs.astral.sh/uv/) to install tuvl; Docker for local Postgres and Redis.

License: Apache-2.0.
