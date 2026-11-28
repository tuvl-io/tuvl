from pathlib import Path

import pytest
from typer.testing import CliRunner

from tuvl.cli import app
from tuvl_insight.coding_agents import read_settings, tiers

pytestmark = pytest.mark.requires_insight


@pytest.mark.parametrize(
    ("engine", "attempt", "tier"),
    [
        ("code", 1, "light"),
        ("tool", 2, "light"),
        ("code", 3, "standard"),
        ("llm", 1, "standard"),
        ("human", 3, "deep"),
        ("loop", 1, "deep"),
        ("decide", 5, "deep"),
    ],
)
def test_tier_for(engine: str, attempt: int, tier: str) -> None:
    assert tiers.tier_for(engine, attempt) == tier


def test_model_for_prefers_an_explicit_model() -> None:
    mapping = {"light": "haiku", "deep": "opus"}
    assert tiers.model_for("code", 1, mapping, None) == "haiku"
    assert tiers.model_for("llm", 1, mapping, None) is None  # unmapped: the agent's default
    assert tiers.model_for("loop", 1, mapping, "sonnet") == "sonnet"


def test_parse_rejects_bad_pairs() -> None:
    assert tiers.parse(["light=haiku", "Deep = opus"]) == {"light": "haiku", "deep": "opus"}
    for bad in ("light", "huge=x", "light="):
        with pytest.raises(ValueError):
            tiers.parse([bad])


def test_use_agent_stores_and_keeps_tiers(tmp_path: Path) -> None:
    runner = CliRunner()
    first = runner.invoke(
        app, ["use", "agent", "claude", "--force", "-d", str(tmp_path), "--tier", "light=haiku"]
    )
    assert first.exit_code == 0, first.output
    again = runner.invoke(
        app, ["use", "agent", "claude", "--force", "-d", str(tmp_path), "--tier", "deep=opus"]
    )
    assert again.exit_code == 0, again.output
    settings = read_settings(tmp_path)
    assert settings is not None
    assert settings.tier_map() == {"light": "haiku", "deep": "opus"}
    other = runner.invoke(app, ["use", "agent", "codex", "--force", "-d", str(tmp_path)])
    assert other.exit_code == 0, other.output
    assert read_settings(tmp_path).tier_map() == {}  # tiers belong to the agent they were set for
