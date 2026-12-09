"""The developer's own settings, ``.tuvl/agent.yaml`` — never committed.

Initials stamp the ids of ideas and specs this developer creates; ``agent`` is the coding agent
tuvl may run for them (``none`` when they drive their agent themselves); ``agent_approvals`` lists the
person-only steps (``spec``, ``deploy``) this developer lets the agents they run themselves take.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from tuvl.contract import presence

SETTINGS_RELPATH = ".tuvl/agent.yaml"
_INITIALS = re.compile(r"^[A-Z][A-Z0-9]{1,3}$")


@dataclass(frozen=True)
class Settings:
    initials: str = ""
    agent: str = "none"
    #: when this developer agreed that idea and project files may be sent to their coding agent
    consent: str = ""
    #: argv of the `generic` agent: any CLI that reads a prompt on stdin and edits the working directory
    command: tuple[str, ...] = ()
    #: model per tier (light, standard, deep) for tasks this agent runs
    tiers: tuple[tuple[str, str], ...] = ()
    #: gates (``spec``, ``deploy``) the agents this developer runs themselves may pass
    agent_approvals: tuple[str, ...] = ()

    def tier_map(self) -> dict[str, str]:
        return dict(self.tiers)


def valid_initials(value: str) -> bool:
    return _INITIALS.match(value) is not None


def initials_from(name: str) -> str:
    """``Ada Lovelace`` → ``AL``; empty when no usable letters."""
    letters = [w[0] for w in re.findall(r"[A-Za-z0-9]+", name)][:3]
    out = "".join(letters).upper()
    return out if valid_initials(out) else ""


def read_settings(project: Path | str) -> Settings | None:
    path = Path(project) / SETTINGS_RELPATH
    if not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    dev = data.get("developer")
    dev = dev if isinstance(dev, dict) else {}
    command = data.get("command")
    models = data.get("models")
    approvals = data.get("agent_approvals")
    return Settings(
        str(dev.get("initials", "")),
        str(data.get("agent") or "none"),
        str(data.get("consent") or ""),
        tuple(str(c) for c in command) if isinstance(command, list) else (),
        tuple((str(k), str(v)) for k, v in models.items()) if isinstance(models, dict) else (),
        tuple(str(a) for a in approvals)
        if isinstance(approvals, list)
        else ((str(approvals),) if approvals else ()),
    )


def write_settings(project: Path | str, settings: Settings) -> Path:
    path = Path(project) / SETTINGS_RELPATH
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "kind": "DeveloperSettings",
        "version": "tuvl/v2",
        "developer": {"initials": settings.initials},
        "agent": settings.agent,
    }
    if settings.command:
        body["command"] = list(settings.command)
    if settings.consent:
        body["consent"] = settings.consent
    if settings.tiers:
        body["models"] = dict(settings.tiers)
    if settings.agent_approvals:
        body["agent_approvals"] = list(settings.agent_approvals)
    path.write_text(
        "# This developer's settings on this machine; git-ignored.\n"
        + yaml.safe_dump(body, sort_keys=False)
    )
    return path


def grant_consent(project: Path | str, *, now: str) -> Settings:
    """Record that the developer agreed idea and project files may be sent to their coding agent."""
    updated = replace(read_settings(project) or Settings(), consent=now)
    write_settings(project, updated)
    return updated


def delegated_by(project: Path | str, gate: str) -> str | None:
    """Where this developer let the agents they run themselves pass *gate*, or None.

    The environment variable, or ``agent_approvals`` in ``.tuvl/agent.yaml``. Never for an agent tuvl launched.
    """
    if presence.started_by_tuvl():
        return None
    if presence.env_allows(gate):
        return presence.ALLOW_ENV
    settings = read_settings(project)
    if settings and gate in presence.parse_gates(settings.agent_approvals):
        return SETTINGS_RELPATH
    return None
