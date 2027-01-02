"""`tuvl init --sample` passes the full CI gate as created (P3.7, the TD-46 class of bug).

Each command runs in its own process, as a user or CI would run it.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.requires_insight


GATE = [
    ["lint", "project", "--strict"],
    ["generate", "code", "--check"],
    ["generate", "lock", "--check"],
    ["run", "tests"],
    ["list", "tasks", "--strict"],
]


def tuvl(cwd: Path, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("TUVL_", "GEMINI_", "POSTGRES_"))
    } | extra
    return subprocess.run(
        [sys.executable, "-c", "from tuvl.cli import app; app()", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


@pytest.mark.parametrize("preset", ["gemini", "ollama"])
def test_sample_passes_the_ci_gate(tmp_path: Path, preset: str) -> None:
    created = tuvl(tmp_path, "init", "demo", "--sample", "--preset", preset, "-y")
    assert created.returncode == 0, created.stdout + created.stderr
    project = tmp_path / "demo"
    assert (project / "tuvl.lock").is_file() and (
        project / "specs" / "triage-ticket.tasks.yaml"
    ).is_file()
    assert not (project / "llms" / "analysis.yaml").exists()  # no planning model: the agent plans
    for command in GATE:
        result = tuvl(project, *command)
        assert result.returncode == 0, (
            f"tuvl {' '.join(command)}:\n{result.stdout[-3000:]}\n{result.stderr[-2000:]}"
        )
    for command in (
        ["run", "tests", "-d", "demo"],
        ["list", "tasks", "--strict", "-d", "demo"],
    ):  # from elsewhere
        result = tuvl(tmp_path, *command)
        assert result.returncode == 0, f"tuvl {' '.join(command)}:\n{result.stdout[-3000:]}"


def _commands(steps: list[str]) -> list[str]:
    assert steps[0] == "uv sync"
    return [s.removeprefix("uv run tuvl ") for s in steps[1:]]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_generated_ci_passes_on_an_untouched_sample_without_an_env_file(tmp_path: Path) -> None:
    created = tuvl(tmp_path, "init", "demo", "--sample", "--ci", "github", "-y")
    assert created.returncode == 0, created.stdout + created.stderr
    project = tmp_path / "demo"
    # what git ignores is not in a checkout: .env, .tuvl/agent.yaml, caches
    subprocess.run(["git", "clean", "-fdXq"], cwd=project, check=True)
    assert not (project / ".env").exists()
    workflow = yaml.safe_load((project / ".github" / "workflows" / "tuvl.yml").read_text())
    for job in ("gate", "strict"):
        for command in _commands([s["run"] for s in workflow["jobs"][job]["steps"] if "run" in s]):
            result = tuvl(project, *command.split(), **workflow["env"])
            assert result.returncode == 0, (
                f"{job}: tuvl {command}:\n{result.stdout[-3000:]}\n{result.stderr[-2000:]}"
            )


def test_the_gitlab_pipeline_runs_the_github_gate_with_the_same_variables() -> None:
    from tuvl_insight.cli.commands import init_templates

    github = yaml.safe_load(init_templates.github_workflow())
    gitlab = yaml.safe_load(init_templates.gitlab_pipeline())
    assert gitlab["variables"] == github["env"]
    for job in ("gate", "strict"):
        steps = [s["run"] for s in github["jobs"][job]["steps"] if "run" in s]
        assert _commands(gitlab[job]["script"]) == _commands(steps)
