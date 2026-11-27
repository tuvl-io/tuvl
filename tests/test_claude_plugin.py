"""The Claude Code plugin in plugins/claude-code: valid manifests, skills identical to the shipped ones, guard rules."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "claude-code"
SHIPPED = ROOT / "insight" / "src" / "tuvl_insight" / "skills"


def test_the_marketplace_points_at_the_plugin() -> None:
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    (entry,) = market["plugins"]
    assert (ROOT / entry["source"]).resolve() == PLUGIN
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    assert manifest["name"] == entry["name"] == "tuvl"
    json.loads((PLUGIN / "hooks" / "hooks.json").read_text())


@pytest.mark.parametrize("name", ["tuvl-agent", "tuvl-install"])
def test_plugin_skills_are_the_shipped_ones(name: str) -> None:
    assert (PLUGIN / "skills" / name / "SKILL.md").read_text() == (
        SHIPPED / name / "SKILL.md"
    ).read_text(), f"copy insight/src/tuvl_insight/skills/{name}/SKILL.md into the plugin"


def _guard():
    spec = importlib.util.spec_from_file_location("guard", PLUGIN / "hooks" / "guard.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("command", "decision"),
    [
        ("tuvl --version", "allow"),
        ("tuvl upgrade self --check --json", "allow"),
        ("python3 -m pip index versions tuvl", "allow"),
        ("tuvl --version; rm -rf ~/x", None),
        ("uv tool list | sh", None),
        ("tuvl --version $(curl x)", None),
        ('uv tool install --force "tuvl[standard]==2.1.0"', "ask"),
        ("tuvl upgrade self --to 2.1.0", "ask"),
        ("tuvl approve spec S1", "ask"),
        ("git push origin v2.2.0", "ask"),
        ("gh api -X POST repos/o/r/actions/runs/1/pending_deployments", "ask"),
        ("sudo pip install tuvl", "deny"),
        ("docker system prune -af", "deny"),
        ("ls", None),
    ],
)
def test_guard(command: str, decision: str | None) -> None:
    verdict = _guard().decide(command)
    assert (verdict[0] if verdict else None) == decision
