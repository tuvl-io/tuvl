"""Is a person at the keyboard, or is a coding agent running this command?

Approvals, deploys and upgrades must come from a person. Locally the signal is imperfect (an agent
runs as the same OS user), so this guards against an agent acting on its own initiative, not against
one set on forging the signal. Firm stops live at the remote end (environment reviewers on PyPI,
console approval on a tuvl cloud).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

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


class PersonRequiredError(RuntimeError):
    """The action needs a person, and this process is an agent or has no terminal."""


def agent_marker(environ: dict[str, str] | None = None) -> str | None:
    """The name of the agent this process runs under, or None."""
    env = os.environ if environ is None else environ
    for var, label in AGENT_MARKERS.items():
        if env.get(var, "").strip() not in ("", "0", "false"):
            return label
    return None


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def in_ci(environ: dict[str, str] | None = None) -> bool:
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


def require_person(action: str, run_yourself: str) -> None:
    """Raise :class:`PersonRequiredError` unless a person at a terminal runs this command."""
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
