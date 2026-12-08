"""plugins/tuvl, published as tuvl-io/tuvl-agents: one manifest per coding agent, skills identical to the shipped
ones, guard rules."""

from __future__ import annotations

import ast
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "tuvl"
SHIPPED = ROOT / "insight" / "src" / "tuvl_insight" / "skills"
MANIFESTS = (
    ".claude-plugin/plugin.json",
    "plugin.json",
    ".cursor-plugin/plugin.json",
    "gemini-extension.json",
)


def _json(path: str) -> dict:
    return json.loads((PLUGIN / path).read_text())


@pytest.mark.parametrize("path", MANIFESTS)
def test_each_manifest_names_tuvl_at_the_release_version(path: str) -> None:
    manifest = _json(path)
    assert manifest["name"] == "tuvl"
    assert manifest["version"] == _json("plugin.json")["version"]


def test_the_marketplaces_point_at_the_repository_root() -> None:
    (claude,) = _json(".claude-plugin/marketplace.json")["plugins"]
    (codex,) = _json(".agents/plugins/marketplace.json")["plugins"]
    assert claude["source"] == codex["source"]["path"] == "./"
    assert claude["name"] == codex["name"] == "tuvl"


def test_the_claude_manifest_lists_files_that_exist() -> None:
    manifest = _json(".claude-plugin/plugin.json")
    for agent in manifest["agents"]:
        assert (PLUGIN / agent).is_file(), agent
    hooks = json.loads((PLUGIN / manifest["hooks"]).read_text())
    for groups in hooks["hooks"].values():
        for hook in (h for g in groups for h in g["hooks"]):
            script = hook["command"].split("${CLAUDE_PLUGIN_ROOT}/")[1].rstrip('"')
            assert (PLUGIN / script).is_file(), script


def test_gemini_and_antigravity_share_one_small_context_file() -> None:
    assert _json("gemini-extension.json")["contextFileName"] == "rules/AGENTS.md"
    assert len((PLUGIN / "rules" / "AGENTS.md").read_text().splitlines()) <= 12


def test_nothing_that_fails_antigravity_strict_validation() -> None:
    # it loads rules only from rules/, and its own manifest would shadow the root plugin.json
    assert not (PLUGIN / "GEMINI.md").exists()
    assert not (PLUGIN / ".antigravity-plugin").exists()


@pytest.mark.parametrize("name", ["tuvl-agent", "tuvl-install"])
def test_plugin_skills_are_the_shipped_ones(name: str) -> None:
    assert (PLUGIN / "skills" / name / "SKILL.md").read_text() == (
        SHIPPED / name / "SKILL.md"
    ).read_text(), f"copy insight/src/tuvl_insight/skills/{name}/SKILL.md into the plugin"


DIRECTORY = PLUGIN / "claude-directory"


def test_the_directory_edition_holds_no_scripts_or_hooks() -> None:
    # Anthropic's directory takes hooks, scripts and other file types only from verified organisations
    files = sorted(p.relative_to(DIRECTORY).as_posix() for p in DIRECTORY.rglob("*") if p.is_file())
    assert files == [
        ".claude-plugin/icon.png",
        ".claude-plugin/plugin.json",
        "README.md",
        "agents/tuvl-architect.md",
        "agents/tuvl-builder.md",
        "agents/tuvl-scout.md",
        "agents/tuvl.md",
        "skills/tuvl-agent/SKILL.md",
        "skills/tuvl-install/SKILL.md",
    ]


def test_the_directory_edition_matches_the_full_claude_plugin() -> None:
    full = _json(".claude-plugin/plugin.json")
    slim = _json("claude-directory/.claude-plugin/plugin.json")
    assert slim == {k: v for k, v in full.items() if k not in ("agents", "hooks")}
    sources = [PLUGIN / a for a in full["agents"]] + sorted((PLUGIN / "skills").rglob("SKILL.md"))
    for source in sources:
        relative = source.relative_to(PLUGIN).as_posix().removeprefix("claude/")
        assert (DIRECTORY / relative).read_text() == source.read_text(), (
            f"copy {source} into claude-directory"
        )


def _guard():
    spec = importlib.util.spec_from_file_location("guard", PLUGIN / "claude" / "hooks" / "guard.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        ("tuvl --version", "allow"),
        ("tuvl check system", None),
        ("tuvl lint project --strict --json", None),
        ("tuvl verify lock", None),
        ("tuvl verify spec -d ../other", None),
        ("tuvl list tasks --json", None),
        ("tuvl upgrade self --check --json", "allow"),
        ("python3 -m pip index versions tuvl", "allow"),
        ("tuvl --version; rm -rf ~/x", None),
        ("uv tool list | sh", None),
        ("tuvl --version $(curl x)", None),
        ('uv tool install --force "tuvl[standard]==2.1.0"', "ask"),
        ("tuvl upgrade self --to 2.1.0", "ask"),
        ("tuvl approve spec S1", "ask"),
        ("tuvl ship --format bundle --sign-key k.key --no-encrypt", "ask"),
        ("tuvl ship --strict --format=bundle", "ask"),
        ("tuvl ship --format archive", None),
        ("git push origin v2.2.0", "ask"),
        ("gh api -X POST repos/o/r/actions/runs/1/pending_deployments", "ask"),
        ("sudo pip install tuvl", "deny"),
        ("docker system prune -af", "deny"),
        ("ssh ubuntu@example.org", "ask"),
        ("rsync -a dist/ example.org:/srv", "ask"),
        ("rsync -a dist/ backup/", None),
        ("ls", None),
    ],
)
def test_guard(command: str, decision: str | None) -> None:
    verdict = _guard().decide(command)
    assert (verdict[0] if verdict else None) == decision


GUARD = PLUGIN / "claude" / "hooks" / "guard.py"


def _run_guard(python: str, stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - a known interpreter and the plugin's own hook
        [python, str(GUARD)], input=stdin, capture_output=True, text=True, timeout=30, check=False
    )


def test_the_guard_reads_as_python_3_9() -> None:
    tree = ast.parse(GUARD.read_text(), feature_version=(3, 9))
    futures = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == "__future__"]
    assert any(a.name == "annotations" for n in futures for a in n.names)


@pytest.mark.parametrize("python", ["python3.9", "/usr/bin/python3", sys.executable])
def test_the_guard_answers_on_each_python_found(python: str) -> None:
    found = shutil.which(python)
    if not found:
        pytest.skip(f"no {python} here")
    event = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git push origin main"}})
    done = _run_guard(found, event)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_a_guard_that_cannot_decide_blocks() -> None:
    done = _run_guard(sys.executable, "not json")
    assert done.returncode == 2
    assert "tuvl guard could not check" in done.stderr
