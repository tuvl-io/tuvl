"""A throwaway git repository around a project, for the tests that ship from one."""

from __future__ import annotations

import subprocess
from pathlib import Path

_QUIET = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def git(project: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *_QUIET, *args], cwd=project, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def init(project: Path) -> str:
    """``git init`` and one commit of everything; the full commit."""
    git(project, "init", "-q", "-b", "main")
    return commit(project, "first")


def commit(project: Path, message: str) -> str:
    git(project, "add", "-A")
    git(project, "commit", "-q", "-m", message, "--allow-empty")
    return git(project, "rev-parse", "HEAD")
