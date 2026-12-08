"""Applying the automatic steps, verifying with the project's own tuvl, and the coding-agent hand-off.

Only reversible project-file changes are made here: the engine pin, ``uv.lock`` (and the project's
virtual environment), ``.tuvl/project.yaml``, the skills and ``tuvl.lock``. Databases, deployments,
approvals and workflow logic are never touched.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from tuvl_insight.upgrade.project import Project
from tuvl_insight.upgrade.steps import Item, _same, _toolchain_version, pin_problems

Run = Callable[[list[str], Path], subprocess.CompletedProcess[str]]

#: What the upgrade asks the project's own tuvl to check afterwards (offline: no MCP, no live calls).
VERIFY: tuple[tuple[str, ...], ...] = (
    ("lint", "project"),
    ("lint", "spec"),
    ("verify", "lock", "--no-mcp"),
    ("run", "tests"),
)


def default_run(argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    return subprocess.run(  # noqa: S603 — argv built here from fixed parts
        argv, cwd=cwd, capture_output=True, text=True, check=False, timeout=1800, env=env
    )


def _which(name: str) -> str | None:
    return shutil.which(name)


def _tail(text: str, lines: int = 12) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


@dataclass
class Applied:
    step: str
    ok: bool
    message: str
    commands: list[str] = field(default_factory=list)
    output: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.step,
            "ok": self.ok,
            "message": self.message,
            "commands": self.commands,
            "output": self.output,
        }


@dataclass
class Checked:
    command: str
    ok: bool | None  # None: not run
    returncode: int | None = None
    output: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "ok": self.ok,
            "returncode": self.returncode,
            "output": self.output,
        }


class Applier:
    def __init__(
        self,
        project: Project,
        *,
        run: Run | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> None:
        self.project = project
        self.run = run or default_run
        self.which = which or _which
        self.uv = self.which("uv")
        self.synced = False
        self.uv_failed = False

    # ── the project's own tuvl ───────────────────────────────────────────────────────────────

    def env_mode(self) -> Literal["uv", "self", "none"]:
        """``uv``: the project's environment (uv.lock + uv); ``self``: this tuvl, which is the
        target; ``none``: neither can be trusted to be the target."""
        root = self.project.root
        if self.uv and not self.uv_failed and (root / "uv.lock").is_file():
            return "uv"
        if _toolchain_version() == self.project.target and self._self_tuvl():
            return "self"
        return "none"

    def _self_tuvl(self) -> str | None:
        here = Path(sys.executable).parent / "tuvl"
        return str(here) if here.is_file() else self.which("tuvl")

    def shown(self, *args: str) -> str:
        """The command a person runs in the project."""
        prefix = "uv run tuvl" if (self.project.root / "uv.lock").is_file() else "tuvl"
        return f"{prefix} {' '.join(args)}"

    def tuvl(self, *args: str) -> tuple[list[str] | None, str]:
        """``(argv, why not)``: the project's tuvl running *args*, synced first when needed."""
        mode = self.env_mode()
        if mode == "uv":
            assert self.uv is not None
            if not self.synced:
                done = self.run([self.uv, "sync", "--frozen"], self.project.root)
                if done.returncode != 0:
                    self.uv_failed = True
                    return (
                        None,
                        f"`uv sync --frozen` failed: {_tail(done.stderr or done.stdout, 4)}",
                    )
                self.synced = True
            return [self.uv, "run", "--frozen", "--no-sync", "tuvl", *args], ""
        if mode == "self":
            exe = self._self_tuvl()
            assert exe is not None
            return [exe, *args], ""
        return None, (
            f"neither uv with a uv.lock nor tuvl {self.project.target} is available to run it"
        )

    # ── fixers ───────────────────────────────────────────────────────────────────────────────

    def fix(self, item: Item) -> Applied:
        name = item.step.fix
        method = getattr(self, f"_fix_{name.replace('-', '_')}")
        result: Applied = method()
        return result

    def _fix_pin(self) -> Applied:
        path = self.project.root / "pyproject.toml"
        text = path.read_text()
        changed = []
        target = self.project.target
        problems = pin_problems(self.project)
        for pin in self.project.pins:
            for ev, want in problems:
                if ev.line == pin.line and not ev.text.startswith("add "):
                    for quote in ('"', "'"):
                        old = f"{quote}{pin.raw}{quote}"
                        if old in text:
                            text = text.replace(old, f"{quote}{want}{quote}", 1)
                            changed.append(f"{pin.raw} → {want}")
                            break
        lines = text.splitlines(keepends=True)
        for ev, want in sorted(
            (p for p in problems if p[0].text.startswith("add ")), key=lambda p: -p[0].line
        ):
            anchor = lines[ev.line - 1]
            indent = anchor[: len(anchor) - len(anchor.lstrip())]
            lines.insert(ev.line, f'{indent}"{want}",\n')
            changed.append(f"added {want}")
        path.write_text("".join(lines))
        for cached in ("pyproject", "pins"):
            self.project.__dict__.pop(cached, None)
        left = [e.text for e, _ in pin_problems(self.project)]
        if left:
            return Applied("engine-pin", False, "could not rewrite: " + "; ".join(left))
        return Applied(
            "engine-pin", True, f"pyproject.toml: {'; '.join(changed) or 'already ' + str(target)}"
        )

    def _fix_uv_lock(self) -> Applied:
        root = self.project.root
        if not self.uv:
            self.uv_failed = True
            return Applied(
                "uv-lock",
                False,
                "uv is not installed (https://docs.astral.sh/uv/): install it, then run the commands",
                ["uv lock --upgrade-package tuvl --upgrade-package tuvl-insight", "uv sync"],
            )
        steps = [
            [self.uv, "lock", "--upgrade-package", "tuvl", "--upgrade-package", "tuvl-insight"],
            [self.uv, "sync", "--frozen"],
        ]
        shown = []
        for argv in steps:
            shown.append(" ".join(["uv", *argv[1:]]))
            done = self.run(argv, root)
            if done.returncode != 0:
                self.uv_failed = True
                return Applied(
                    "uv-lock",
                    False,
                    f"`{shown[-1]}` failed (exit {done.returncode})",
                    shown,
                    _tail(done.stderr or done.stdout),
                )
        self.synced = True
        self.project.__dict__.pop("locked", None)
        versions = ", ".join(f"{k} {v}" for k, v in sorted(self.project.locked.items()))
        locked = self.project.locked.get("tuvl")
        if locked and not _same(locked, self.project.target):
            return Applied(
                "uv-lock", False, f"uv.lock holds {versions}, not {self.project.target}", shown
            )
        return Applied("uv-lock", True, f"uv.lock: {versions}", shown)

    def _fix_project_yaml(self) -> Applied:
        from tuvl.core.project_info import create_project, default_identity, load_project

        existing = load_project(self.project.root)
        if existing and existing.get("id"):
            return Applied("project-yaml", True, f"already {existing['id']}")
        who = default_identity(self.project.root)
        record = create_project(
            self.project.root, name=self.project.root.name, author=who["author"], email=who["email"]
        )
        return Applied("project-yaml", True, f".tuvl/project.yaml: id {record['id']}")

    def _in_env(self, step: str, *args: str) -> Applied:
        argv, why = self.tuvl(*args)
        shown = self.shown(*args)
        if argv is None:
            return Applied(step, False, f"not run: {why}", [shown])
        done = self.run(argv, self.project.root)
        out = _tail(done.stdout + ("\n" + done.stderr if done.stderr else ""))
        if done.returncode != 0:
            return Applied(step, False, f"`{shown}` failed (exit {done.returncode})", [shown], out)
        return Applied(step, True, f"`{shown}`", [shown], out)

    def _fix_skills(self) -> Applied:
        return self._in_env("skills", "update", "skills")

    def _fix_lock(self) -> Applied:
        return self._in_env("tuvl-lock", "generate", "lock", "--no-mcp")

    # ── verification ─────────────────────────────────────────────────────────────────────────

    def verify(self) -> list[Checked]:
        out = []
        for args in VERIFY:
            shown = self.shown(*args)
            argv, why = self.tuvl(*args)
            if argv is None:
                out.append(Checked(shown, None, output=f"not run: {why}"))
                continue
            done = self.run(argv, self.project.root)
            text = _tail(done.stdout + ("\n" + done.stderr if done.stderr else ""))
            out.append(Checked(shown, done.returncode == 0, done.returncode, text))
        return out


def git_state(root: Path, run: Run | None = None) -> tuple[bool, str]:
    """``(clean, why not)`` of the git working tree at *root*."""
    git = shutil.which("git")
    if not git:
        return False, "git is not installed"
    done = (run or default_run)([git, "status", "--porcelain"], root)
    if done.returncode != 0:
        return False, "not a git repository"
    dirty = [line for line in done.stdout.splitlines() if line.strip()]
    if dirty:
        return False, f"{len(dirty)} uncommitted change(s)"
    return True, ""


# ── the coding-agent hand-off ─────────────────────────────────────────────────────────────────


def agent_prompt(project: Project, current: str, items: list[Item]) -> str:
    edits = [i for i in items if i.open and i.step.kind == "edit"]
    person = [i for i in items if i.open and i.step.kind == "person"]

    def block(item: Item) -> str:
        lines = [f"### {item.step.id}: {item.step.title}", f"What to do: {item.step.action}"]
        if item.finding.detail:
            lines.append(f"Note: {item.finding.detail}")
        lines += [f"- {e.render()}" for e in item.finding.evidence]
        return "\n".join(lines)

    parts = [
        f"Upgrade this tuvl project from tuvl {current} to tuvl {project.target}.",
        "Follow the tuvl-upgrade skill (.agents/skills/tuvl-upgrade/SKILL.md) where it is installed. "
        "`tuvl upgrade project` has already pinned the engine, refreshed uv.lock, the skills and "
        "tuvl.lock. Make only the file edits listed below, each as small as it can be, and keep each "
        "workflow's behaviour: change how a value reaches a URL or what a Test expects, never what the "
        "workflow decides.",
        "Do not: change a database, deploy, approve a spec or a deploy (`tuvl approve` belongs to a "
        "person), push, or commit. Leave the items for a person alone.",
        "## Edits",
        *[block(i) for i in edits],
    ]
    if person:
        parts += [
            "## For a person (do not do these)",
            *[f"- {i.step.id}: {i.step.title}" for i in person],
        ]
    parts.append(
        "When done, run `uv run tuvl lint project` and `uv run tuvl run tests`, and list what you "
        "changed and what is left."
    )
    return "\n\n".join(parts) + "\n"
