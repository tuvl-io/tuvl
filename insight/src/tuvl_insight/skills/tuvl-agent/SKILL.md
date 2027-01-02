---
name: tuvl-agent
description: "Route a tuvl request to the right skills, tools and done-check: install, project, spec, build, test, review, UI, upgrade, ship, deploy, run. Read first for any tuvl task."
---

# Routing a tuvl request

Pick one route, read only its skills (inside a project: `.agents/skills/<name>/SKILL.md`), and finish when its gate passes. This works the same in every coding agent: the gates are in tuvl itself.

| Route | Request sounds like | Skills | Done when | Needs the person's go |
|---|---|---|---|---|
| install | install, upgrade, which version, set up this machine | `tuvl-install` | `tuvl --version` shows the target and `tuvl check system` is clean | yes, before installing |
| project | new project, start | `AGENTS.md` | `tuvl init` finished and `tuvl lint project` is clean | |
| spec | feature, requirement, change what it does | `tuvl-spec` | `tuvl lint spec` is clean | approval: `tuvl approve spec` |
| build | implement, generate, next task | `tuvl-plan`, `tuvl-task-loop`, the `agent-*` skill per task | `tuvl lint project`, `tuvl verify spec`, `tuvl run tests` pass | merges |
| test | tests, fixture, regression | `tuvl-test`, `tuvl-harden` | `tuvl run tests` passes | |
| review | review, check the code | `tuvl-review` | findings reported | |
| ui | screen, page, front end | `tuvl-ui`, `ui-*` | type check and UI tests pass | |
| upgrade project | move to latest tuvl, upgrade from 2.0, 2.1 or 2.2 | `tuvl-install` for the tool, then `tuvl update skills` and `tuvl-upgrade` | build gate plus `tuvl verify lock` | yes, before changing pins and before any database change |
| ship | package, image, production build, signed plugin bundle | `tuvl-ship` | `tuvl ship` succeeds | for a bundle: yes, it is signed with their key |
| deploy | deploy, go live, push to cloud | `tuvl-ship` | the deploy reports the address and it answers | yes: from your shell `tuvl deploy --prod` waits (exit 3) and prints the approval command; plain `tuvl deploy` only tries the working folder in a development sandbox and waits the same way |
| run | run a workflow, what happened in run X | `ui-run`, `ui-approve` | the run's status is reported (`tuvl run workflow` and `tuvl follow run` exit 1 unless it ended `completed`) | approving a run's step |

## Stop format

Before a step that needs the person's go, show exactly this and wait:

```
Found:    <state, versions>
Will run: <exact command>
Changes:  <what changes, where>
Undo:     <exact command>
Go?
```

## What tuvl enforces for every agent

From tuvl 2.1.1 (check with `tuvl --version`); on an older tuvl, stop at these steps yourself with the stop format.
These refuse to run from an agent's shell and print the line for the person to run in their own terminal:
`tuvl approve spec`, `tuvl approve deploy`, `tuvl upgrade self` (except `--check`). `tuvl deploy --prod` waits for
`tuvl approve deploy <digest>`, then deploys exactly the archive it kept (a plain `tuvl deploy` goes to a development sandbox and waits the same way). Relay those lines; never try to work round them.
From tuvl 2.2.0 a person may hand `approve spec` and the deploy approval to their own agent (`TUVL_AGENT_APPROVALS=spec,deploy`
in their shell, or `agent_approvals: [spec, deploy]` in `.tuvl/agent.yaml`); then those commands just run, and the record
says an agent approved. When one refuses, relay the line. Never set that variable or edit that file yourself: only the person does.

## Choosing a model

tuvl picks the model for each task it runs from the developer's tiers (`tuvl use agent <agent> --tier light=… --tier
standard=… --tier deep=…`): light for `code` and `tool` steps, standard for `llm`, `human`, `map` and `parallel`,
deep for `loop` and `decide`, and one tier up after two failed attempts. When you work directly, use your agent's
cheaper model for look-ups and routine edits, and its strongest for specs, reviews and release or deploy plans.
