"""The release workflow builds the tag it publishes, restores no cache, and runs only pinned tools where it can publish."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PUBLISH: dict[str, Any] = yaml.safe_load(
    (ROOT / ".github" / "workflows" / "publish.yml").read_text()
)
JOBS: dict[str, Any] = PUBLISH["jobs"]
TAG_REF = "${{ github.event_name == 'workflow_dispatch' && format('refs/tags/{0}', inputs.tag) || github.ref }}"


def _steps(action: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (name, step)
        for name, job in JOBS.items()
        for step in job["steps"]
        if str(step.get("uses", "")).startswith(action)
    ]


def test_every_checkout_of_this_repository_takes_the_tag() -> None:
    checkouts = [
        (job, s)
        for job, s in _steps("actions/checkout")
        if "repository" not in (s.get("with") or {})
    ]
    assert len(checkouts) >= 6
    for job, step in checkouts:
        ref = (step.get("with") or {}).get("ref")
        assert ref in (TAG_REF, "${{ steps.tag.outputs.tag }}"), job


def test_tuvl_is_published_only_after_both_builds() -> None:
    assert set(JOBS["publish-tuvl"]["needs"]) == {"build-tuvl", "build-insight"}


def test_nothing_restores_a_cache() -> None:
    for job, step in _steps("actions/setup-node"):
        assert "cache" not in (step.get("with") or {}), job
    for job, step in _steps("astral-sh/setup-uv"):
        assert step["with"]["enable-cache"] is False, job
        assert step["with"]["version"], job


def test_the_publishing_jobs_run_only_pinned_tools() -> None:
    for name in ("publish-tuvl", "publish-insight"):
        job = JOBS[name]
        assert job["permissions"] == {"id-token": "write"}
        run = "\n".join(str(s.get("run", "")) for s in job["steps"])
        assert "uvx" not in run
        assert "--require-hashes -r scripts/release-tools.txt" in run
    requirements = (ROOT / "scripts" / "release-tools.txt").read_text()
    pins = [line for line in requirements.splitlines() if line and not line.startswith((" ", "#"))]
    assert pins and all("==" in p and p.endswith("\\") for p in pins)
