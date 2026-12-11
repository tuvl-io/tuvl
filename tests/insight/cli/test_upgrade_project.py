"""`tuvl upgrade project --to VERSION`: findings, --check exit codes, JSON, applying and --agent."""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from tuvl.cli import app
from tuvl_insight.spec import lifecycle
from tuvl_insight.upgrade import apply as upgrade_apply
from tuvl_insight.upgrade.steps import url_placeholder_kinds, wanted_requirement

pytestmark = pytest.mark.requires_insight
runner = CliRunner()


@pytest.fixture(scope="module")
def sample(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("sample")
    done = runner.invoke(
        app, ["init", str(base / "demo"), "--sample", "-y", "--preset", "ollama", "--no-git"]
    )
    assert done.exit_code == 0, done.output
    return base / "demo"


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tuvl_insight.coding_agents.detect", lambda *a, **k: [])


def _uv_lock(version: str) -> str:
    return (
        "version = 1\n\n"
        f'[[package]]\nname = "tuvl"\nversion = "{version}"\n\n'
        f'[[package]]\nname = "tuvl-insight"\nversion = "{version}"\n'
    )


#: the tuvl these tests run with: a project already on it has nothing left to do
HERE = importlib.metadata.version("tuvl")


def make(sample: Path, tmp_path: Path, version: str, *, extras: str = "standard") -> Path:
    """The sample project as an older tuvl wrote it: its pins, uv.lock and tuvl.lock."""
    project = tmp_path / "proj"
    shutil.copytree(sample, project, symlinks=True)
    py = project / "pyproject.toml"
    # whatever version the sample was written with (this tuvl's own: 2.2.0, a beta, …)
    text = re.sub(r'"tuvl>=[^"]+"', f'"tuvl>={version}"', py.read_text())
    text = re.sub(r'"tuvl\[standard\]>=[^"]+"', f'"tuvl[{extras}]>={version}"', text)
    py.write_text(text)
    (project / "uv.lock").write_text(_uv_lock(version))
    lock = project / "tuvl.lock"
    lock.write_text(re.sub(r"(?m)^tuvl: .*$", f"tuvl: {version}", lock.read_text()))
    if version != HERE:  # an older tuvl wrote older skills
        skill = project / ".agents" / "skills" / "tuvl-agent" / "SKILL.md"
        skill.write_text(skill.read_text() + f"\n<!-- as tuvl {version} wrote it -->\n")
    return project


def add_2_2_items(project: Path) -> None:
    """One of each 2.2.0 upgrade item."""
    (project / "deploy").mkdir()
    (project / "deploy" / "flow.yaml").write_text(
        "kind: Workflow\nversion: tuvl/v2\nmetadata:\n  name: hidden\nspec: {}\n"
    )
    (project / "deploy" / "Dockerfile").write_text(
        'FROM python:3.13\nRUN uv pip install "tuvl[standard]==2.1.0"\n'
    )
    (project / "deploy" / "Dockerfile.dockerignore").write_text("*\n")
    wf = project / "workflows" / "fetch.yaml"
    wf.write_text(
        "kind: Workflow\nversion: tuvl/v2\nmetadata:\n  name: fetch\nspec:\n  agents:\n"
        "    - id: get\n      engine: tool\n      tool:\n        use: http\n        method: GET\n"
        '        url: "{{ input.url }}"\n'
        "    - id: user\n      engine: tool\n      tool:\n        use: http\n        method: GET\n"
        '        url: "https://api.example.com/users/{{ input.id }}?q={{ input.q }}"\n'
    )
    (project / "tests" / "shadow.yaml").write_text(
        "kind: Test\nversion: tuvl/v2\nmetadata:\n  name: shadowed\nspec:\n  workflow: triage_ticket\n"
        "  expect:\n    decisions:\n      prioritise:\n        source: shadow\n"
    )
    (project / ".tuvl" / "dev-telemetry.yaml").write_text(
        "enabled: true\nserver: https://collector.example.com\ntoken_env: MY_TOKEN\n"
    )
    (project / "workflows" / "linked.yaml").symlink_to(project / "workflows" / "fetch.yaml")
    (project / "artifacts" / "shape.yaml").write_text(
        "kind: Artifact\nmetadata:\n  name: shape\nspec:\n  type: guardrail\n  checks:\n"
        "    - check: json_schema\n      schema:\n        type: object\n        oneOf: []\n"
    )
    (project / "storage").mkdir(exist_ok=True)
    (project / "storage" / "files.yaml").write_text(
        "kind: Storage\nversion: v1\nmetadata:\n  name: files\nspec:\n  provider: local\n"
        "  root: ./uploads\n"
    )
    spec = project / "specs" / "triage-ticket.md"
    text = spec.read_text()
    spec.write_text(
        lifecycle.with_front(
            text,
            {
                "status": "approved",
                "approved_by": "Ada",
                "approved_at": "2026-11-01T00:00:00Z",
                "approved_hash": lifecycle.body_hash(text),
            },
        )
    )
    (project / ".github" / "workflows").mkdir(parents=True)
    (project / ".github" / "workflows" / "ci.yml").write_text(
        "jobs:\n  t:\n    steps:\n      - run: pip install 'tuvl[standard]==2.1.0'\n"
        "      - run: tuvl approve spec specs/triage-ticket.md\n"
    )


def check(project: Path, version: str = "2.2.0b1", *args: str) -> tuple[int, dict[str, Any]]:
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", version, "--check", "--json", *args]
    )
    return done.exit_code, json.loads(done.stdout)


def by_id(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {f["id"]: f for f in doc["findings"]}


# ── findings ──────────────────────────────────────────────────────────────────────────────────


def test_a_2_1_0_project_with_every_2_2_item(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.1.0")
    add_2_2_items(project)
    code, doc = check(project)
    assert code == 1
    assert doc["current"] == {"version": "2.1.0", "source": "uv.lock"}
    found = by_id(doc)
    applies = {k for k, v in found.items() if v["status"] == "applies"}
    assert {"engine-pin", "uv-lock", "tuvl-lock", "deploy-dockerfile", "ci-pins"} <= applies
    assert {
        "deploy-documents",
        "dockerfile-dockerignore",
        "http-urls",
        "shadow-tests",
        "dev-telemetry-token-env",
        "symlinks",
        "guardrail-keywords",
        "store-root",
        "spec-approvals",
        "wide-columns",
        "scripted-approvals",
    } <= applies
    # items of earlier releases are not checked
    assert "tooling-imports" not in found and "iam-api-group" not in found
    assert found["cryptography-pin"]["status"] == "not_applies"

    urls = found["http-urls"]["evidence"]
    assert urls[0]["path"] == "workflows/fetch.yaml" and urls[0]["line"] == 12
    assert "whole URL" in urls[0]["text"]
    assert "one percent-encoded segment" in urls[1]["text"] and "query" in urls[1]["text"]
    root = found["store-root"]["evidence"][0]
    assert (root["path"], root["line"]) == ("storage/files.yaml", 7)
    assert found["shadow-tests"]["evidence"][0]["line"] == 10
    assert "oneOf" in found["guardrail-keywords"]["evidence"][0]["text"]
    assert found["symlinks"]["evidence"][0]["path"] == "workflows/linked.yaml"
    assert "2.1 hash" in found["spec-approvals"]["evidence"][0]["text"]
    assert found["deploy-dockerfile"]["evidence"][0]["line"] == 2
    assert (
        'ALTER TABLE "candidates" ALTER COLUMN "score" TYPE NUMERIC;'
        in found["wide-columns"]["commands"]
    )
    assert "MY_TOKEN" in found["dev-telemetry-token-env"]["evidence"][0]["text"]
    assert any("approving a spec" in e["text"] for e in found["scripted-approvals"]["evidence"])
    assert set(doc["plan"]) >= {"engine-pin", "uv-lock", "tuvl-lock"}
    assert "spec-approvals" in doc["manual"] and "engine-pin" not in doc["manual"]


def test_a_2_0_project_gets_the_2_1_items_too(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.0.3", extras="codegen")
    (project / "scripts").mkdir()
    (project / "scripts" / "check.py").write_text("from tuvl.validate import run\n")
    (project / "ui").mkdir(exist_ok=True)
    (project / "ui" / "admin.ts").write_text("fetch('/auth/admin/users')\n")
    py = project / "pyproject.toml"
    py.write_text(
        py.read_text().replace('    "tuvl>=2.0.3",', '    "tuvl>=2.0.3",\n    "cryptography<46",')
    )
    code, doc = check(project)
    found = by_id(doc)
    assert code == 1
    assert found["tooling-imports"]["evidence"][0] == {
        "path": "scripts/check.py",
        "line": 1,
        "text": "from tuvl.validate import run",
    }
    assert found["iam-api-group"]["evidence"][0]["path"] == "ui/admin.ts"
    assert found["cryptography-pin"]["status"] == "applies"
    pins = [e["text"] for e in found["engine-pin"]["evidence"]]
    assert any('"tuvl[standard]>=2.2.0b1"' in t for t in pins)


def test_a_2_1_1_project_checks_only_the_2_2_items(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.1.1")
    _, doc = check(project)
    found = by_id(doc)
    assert "cryptography-pin" not in found and "scripted-deploy" not in found
    assert "wide-columns" in found and found["store-root"]["status"] == "not_applies"


def test_a_project_already_on_the_target_has_nothing_left(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, HERE)
    code, doc = check(project, HERE)
    assert code == 0, [f for f in doc["findings"] if f["status"] != "not_applies"]
    assert doc["plan"] == [] and doc["manual"] == []


def test_an_unknown_engine_is_said_and_everything_is_checked(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.1.0")
    (project / "pyproject.toml").unlink()
    (project / "uv.lock").unlink()
    code, doc = check(project)
    assert doc["current"]["version"] is None
    found = by_id(doc)
    assert found["engine-pin"]["status"] == "unknown"
    assert "tooling-imports" in found  # every release's items
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--check"]
    )
    assert "unknown tuvl version" in done.output


def test_errors_exit_2(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.1.0")
    code, doc = check(project, "2.0.0")
    assert code == 2 and "does not downgrade" in doc["error"]
    code, doc = check(project, "not-a-version")
    assert code == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    code, doc = check(empty)
    assert code == 2 and "tuvl project" in doc["error"]


def test_without_to_it_creates_project_yaml(sample: Path, tmp_path: Path) -> None:
    project = make(sample, tmp_path, "2.1.0")
    (project / ".tuvl" / "project.yaml").unlink()
    done = runner.invoke(app, ["upgrade", "project", "-d", str(project)])
    assert done.exit_code == 0, done.output
    assert (project / ".tuvl" / "project.yaml").is_file()


def test_requirements_and_url_parts() -> None:
    from packaging.requirements import Requirement
    from packaging.version import Version

    v = Version("2.2.0b1")
    assert (
        wanted_requirement(Requirement("tuvl[codegen,test]>=2.0.3"), v) == "tuvl[standard]>=2.2.0b1"
    )
    assert wanted_requirement(Requirement("tuvl==2.1.0"), v) == "tuvl==2.2.0b1"
    assert url_placeholder_kinds("{{ u }}") == ["scheme"]
    assert url_placeholder_kinds("https://{{ h }}/x") == ["host"]
    assert url_placeholder_kinds("https://{{ t }}.api.example.com:{{ p }}/a") == ["label", "port"]
    assert url_placeholder_kinds("${BASE}/x/{{ id }}?a={{ q }}#{{ f }}") == [
        "path",
        "query",
        "fragment",
    ]


# ── applying ──────────────────────────────────────────────────────────────────────────────────


class FakeRun:
    """Records commands; plays uv (writing uv.lock) and the project's tuvl; git is real."""

    def __init__(self, version: str, fail: str = "") -> None:
        self.version = version
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        if Path(argv[0]).name == "git":
            return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
        self.calls.append(argv)
        joined = " ".join(argv[1:])
        code = 1 if self.fail and self.fail in joined else 0
        if argv[1:2] == ["lock"] and not code:
            (cwd / "uv.lock").write_text(_uv_lock(self.version))
        return subprocess.CompletedProcess(argv, code, "fine\n", "")


def git_repo(project: Path) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}  # fmt: skip
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-qm", "start"]):
        subprocess.run(["git", *args], cwd=project, check=True, env=env, capture_output=True)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    run = FakeRun("2.2.0b1")
    monkeypatch.setattr(upgrade_apply, "default_run", run)
    monkeypatch.setattr(upgrade_apply, "_which", lambda name: f"/fake/{name}")
    return run


def test_apply_rewrites_the_pin_locks_and_verifies(
    sample: Path, tmp_path: Path, fake: FakeRun
) -> None:
    project = make(sample, tmp_path, "2.1.0")
    git_repo(project)
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes", "--json"]
    )
    doc = json.loads(done.stdout)
    assert done.exit_code == 1  # the bigint columns are a person's step
    assert doc["manual"] == ["wide-columns"]
    text = (project / "pyproject.toml").read_text()
    assert '"tuvl>=2.2.0b1"' in text and '"tuvl[standard]>=2.2.0b1"' in text
    assert '    "tuvl-insight>=2.2.0b1",' in text
    assert "# Development" in text  # comments kept
    applied = {a["id"]: a for a in doc["applied"]}
    assert all(a["ok"] for a in applied.values()), applied
    assert set(applied) == {"engine-pin", "uv-lock", "skills", "tuvl-lock"}
    commands = [" ".join(c[1:]) for c in fake.calls]
    assert commands[:3] == [
        "lock --upgrade-package tuvl --upgrade-package tuvl-insight",
        "sync --frozen",
        "run --frozen --no-sync tuvl update skills",
    ]
    assert "run --frozen --no-sync tuvl generate lock --no-mcp" in commands
    assert [v["command"] for v in doc["verification"]] == [
        "uv run tuvl lint project",
        "uv run tuvl lint spec",
        "uv run tuvl verify lock --no-mcp",
        "uv run tuvl run tests",
    ]
    assert all(v["ok"] for v in doc["verification"])


def test_apply_refuses_a_dirty_tree(sample: Path, tmp_path: Path, fake: FakeRun) -> None:
    project = make(sample, tmp_path, "2.1.0")
    git_repo(project)
    (project / "notes.txt").write_text("wip\n")
    before = (project / "pyproject.toml").read_text()
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes"]
    )
    assert done.exit_code == 2
    assert "uncommitted" in done.output and "--allow-dirty" in done.output
    assert (project / "pyproject.toml").read_text() == before and fake.calls == []
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes", "--allow-dirty"]
    )
    assert (project / "pyproject.toml").read_text() != before


def test_apply_without_uv_says_so(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = FakeRun("2.2.0b1")
    monkeypatch.setattr(upgrade_apply, "default_run", run)
    monkeypatch.setattr(upgrade_apply, "_which", lambda name: None)
    # an older tool than the target: it cannot stand in for the project's own tuvl
    monkeypatch.setattr(upgrade_apply, "_toolchain_version", lambda: "2.1.1")
    project = make(sample, tmp_path, "2.1.0")
    git_repo(project)
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes", "--json"]
    )
    applied = {a["id"]: a for a in json.loads(done.stdout)["applied"]}
    assert applied["engine-pin"]["ok"]
    assert not applied["uv-lock"]["ok"] and "uv is not installed" in applied["uv-lock"]["message"]
    assert applied["skills"]["message"].startswith("not run")
    assert run.calls == []
    assert done.exit_code == 1


def test_a_failed_verification_exits_1(
    sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = FakeRun(HERE, fail="run tests")
    monkeypatch.setattr(upgrade_apply, "default_run", run)
    monkeypatch.setattr(upgrade_apply, "_which", lambda name: f"/fake/{name}")
    project = make(sample, tmp_path, HERE)
    lock = project / "tuvl.lock"
    text = lock.read_text()
    assert f"tuvl: {HERE}" in text
    lock.write_text(text.replace(f"tuvl: {HERE}", "tuvl: 2.1.1"))
    git_repo(project)
    done = runner.invoke(
        app, ["upgrade", "project", "-d", str(project), "--to", HERE, "--yes", "--json"]
    )
    doc = json.loads(done.stdout)
    assert doc["manual"] == [] and doc["plan"] == ["tuvl-lock"]
    assert [v["ok"] for v in doc["verification"]] == [True, True, True, False]
    assert done.exit_code == 1


# ── --agent ───────────────────────────────────────────────────────────────────────────────────


def test_agent_gets_the_edits(
    sample: Path, tmp_path: Path, fake: FakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tuvl_insight.cli import agent_run
    from tuvl_insight.coding_agents import runner as agents

    project = make(sample, tmp_path, "2.1.0")
    add_2_2_items(project)
    settings = yaml.safe_load((project / ".tuvl" / "agent.yaml").read_text()) or {}
    settings.update(agent="claude")
    (project / ".tuvl" / "agent.yaml").write_text(yaml.safe_dump(settings))
    git_repo(project)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        agent_run, "choose_agent", lambda p, o: agent_run.Chosen("claude", (), "Claude Code")
    )
    monkeypatch.setattr(agents, "adapter_for", lambda *a, **k: object())
    monkeypatch.setattr(agents, "binary_for", lambda *a, **k: "/fake/claude")

    def run_agent(adapter: Any, binary: str, prompt: str, *, workdir: Path, limits: Any) -> Any:
        seen.update(prompt=prompt, workdir=workdir)
        return agents.RunResult(True, text="moved the workflow")

    monkeypatch.setattr(agents, "run_agent", run_agent)
    done = runner.invoke(
        app,
        ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes", "--json",
         "--agent", "--consent", "--no-verify"],
    )  # fmt: skip
    doc = json.loads(done.stdout)
    assert doc["agent"]["ok"] and "http-urls" in doc["agent"]["items"]
    assert "spec-approvals" not in doc["agent"]["items"]
    prompt = seen["prompt"]
    assert "tuvl-upgrade" in prompt and "workflows/fetch.yaml:12" in prompt
    assert "Do not: change a database" in prompt
    assert "## For a person (do not do these)" in prompt and "spec-approvals" in prompt
    assert seen["workdir"] == project.resolve()
    assert yaml.safe_load((project / ".tuvl" / "agent.yaml").read_text()).get("consent")


def test_agent_not_configured(sample: Path, tmp_path: Path, fake: FakeRun) -> None:
    project = make(sample, tmp_path, "2.1.0")
    add_2_2_items(project)
    (project / ".tuvl" / "agent.yaml").unlink(missing_ok=True)
    done = runner.invoke(
        app,
        [
            "upgrade",
            "project",
            "-d",
            str(project),
            "--to",
            "2.2.0b1",
            "--check",
            "--json",
            "--agent",
        ],
    )
    doc = json.loads(done.stdout)
    assert done.exit_code == 1
    assert "agent" not in doc  # --check hands nothing over
    git_repo(project)
    done = runner.invoke(
        app,
        ["upgrade", "project", "-d", str(project), "--to", "2.2.0b1", "--yes", "--json", "--agent", "--no-verify"],
    )  # fmt: skip
    assert "tuvl use agent" in json.loads(done.stdout)["agent"]["message"]
