"""Is a person at the keyboard, or is a coding agent running this command?

Approvals, deploys and upgrades must come from a person. Locally the signal is imperfect (an agent
runs as the same OS user), so this guards against an agent acting on its own initiative, not against
one set on forging the signal. Firm stops live at the remote end (environment reviewers on PyPI,
console approval on a tuvl cloud).

A person may hand the spec and deploy approvals to the agents they run themselves (:data:`ALLOW_ENV`, or
``agent_approvals`` in ``.tuvl/agent.yaml``). The default is that nobody did, and an agent tuvl launched
itself is never handed them.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterable, Mapping

#: Set by tuvl in the environment of every coding agent it launches.
SESSION_ENV = "TUVL_AGENT_SESSION"

#: Environment variables a coding agent documents setting in the shells it runs. Agents that document
#: none (Codex, Cursor, Copilot) are covered when tuvl launches them (SESSION_ENV) and, otherwise, by
#: the terminal check: their command runner has no TTY.
AGENT_MARKERS: dict[str, str] = {
    SESSION_ENV: "a coding agent launched by tuvl",
    "CLAUDECODE": "Claude Code",
    "GEMINI_CLI": "Gemini CLI",
}


#: Read by the environment's owner: the gates the coding agents they run themselves may pass.
ALLOW_ENV = "TUVL_AGENT_APPROVALS"

#: The person-only steps a person may hand to their own agent: ``approve spec`` and the deploy approval.
GATES = ("spec", "deploy")


class PersonRequiredError(RuntimeError):
    """The action needs a person, and this process is an agent or has no terminal."""


def _set(env: Mapping[str, str], var: str) -> bool:
    return env.get(var, "").strip() not in ("", "0", "false")


def agent_marker(environ: Mapping[str, str] | None = None) -> str | None:
    """The name of the agent this process runs under, or None."""
    env = os.environ if environ is None else environ
    for var, label in AGENT_MARKERS.items():
        if _set(env, var):
            return label
    return None


def started_by_tuvl(environ: Mapping[str, str] | None = None) -> bool:
    """Whether tuvl launched this agent itself (`tuvl generate code`): it never gets a person's gates."""
    return _set(os.environ if environ is None else environ, SESSION_ENV)


def _named(value: str | Iterable[str]) -> set[str]:
    words = re.split(r"[,\s]+", value) if isinstance(value, str) else [str(v) for v in value]
    return {w.strip().lower() for w in words if w.strip()}


def parse_gates(value: str | Iterable[str]) -> frozenset[str]:
    """The gates *value* names, as a list or as text split on commas and spaces; ``all`` names every gate."""
    named = _named(value)
    return frozenset(GATES) if "all" in named else frozenset(named & set(GATES))


def unknown_gates(value: str | Iterable[str]) -> list[str]:
    """What *value* names that is not a gate, so a typo can be shown instead of silently doing nothing."""
    return sorted(_named(value) - {*GATES, "all"})


def env_allows(gate: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether the environment's owner let their agents pass *gate* (:data:`ALLOW_ENV`).

    Never for an agent tuvl launched itself: what that agent builds is held to a person's approvals.
    """
    env = os.environ if environ is None else environ
    return not started_by_tuvl(env) and gate in parse_gates(env.get(ALLOW_ENV, ""))


def acting_agent(environ: Mapping[str, str] | None = None) -> str | None:
    """Who runs this where a person would: the agent's name, or ``a process with no terminal``; None for a person."""
    return agent_marker(environ) or (None if interactive() else "a process with no terminal")


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def in_ci(environ: Mapping[str, str] | None = None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("CI", "").lower() in ("1", "true", "yes") or env.get("GITHUB_ACTIONS") == "true"


def refuse_agent(action: str, run_yourself: str) -> None:
    """Raise :class:`PersonRequiredError` when an agent runs this command."""
    agent = agent_marker()
    if agent:
        raise PersonRequiredError(
            f"{action} needs a person, and this command is running inside {agent}. "
            f"Run it yourself in your own terminal: {run_yourself}"
        )


def require_person(action: str, run_yourself: str, *, delegated_by: str | None = None) -> None:
    """Raise :class:`PersonRequiredError` unless a person at a terminal runs this command.

    *delegated_by* names where a person allowed their own agents to pass this gate (an environment variable
    or a settings file): an agent, or a process with no terminal, then passes.
    """
    if delegated_by:
        return
    refuse_agent(action, run_yourself)
    if not interactive():
        raise PersonRequiredError(
            f"{action} needs a person at a terminal. Run it yourself: {run_yourself}"
        )


def confirm(
    action: str,
    code: str,
    run_yourself: str,
    *,
    ask: Callable[[str], str] = input,
) -> None:
    """A person confirms by typing *code* back. Raises :class:`PersonRequiredError` otherwise."""
    require_person(action, run_yourself)
    typed = ask(f"Type {code} to confirm {action}: ").strip()
    if typed != code:
        raise PersonRequiredError(f"{action} cancelled: the confirmation did not match.")
