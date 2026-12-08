"""Commands and settings the Insight pages tell a developer to use exist under those names."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import typer

from tuvl.cli import app
from tuvl.core.config import Settings
from tuvl.core.envconfig import ENGINE_CATALOG

PAGES = Path(__file__).resolve().parents[3] / "ui" / "src" / "pages"


def page(name: str) -> str:
    path = PAGES / name
    if not path.exists():
        pytest.skip("the UI sources are not in this checkout")
    return path.read_text()


@pytest.mark.parametrize(
    ("name", "command", "flag"),
    [
        ("SettingsPage.tsx", ["dev"], None),
        ("SettingsPage.tsx", ["serve", "app"], None),
        ("SettingsPage.tsx", ["upgrade", "project"], "--new-id"),
        ("IamPage.tsx", ["dev"], None),
    ],
)
def test_a_named_command_exists(name: str, command: list[str], flag: str | None) -> None:
    text = " ".join(["tuvl", *command, *([flag] if flag else [])])
    assert text in page(name)
    # the command tree, not the rendered help: that is coloured and wrapped to the terminal
    found: Any = typer.main.get_command(app)
    for part in command:
        assert hasattr(found, "get_command"), f"{part}: no subcommands"
        sub = found.get_command(found.context_class(found), part)
        assert sub is not None, f"tuvl {' '.join(command)} does not exist"
        found = sub
    assert flag is None or any(flag in p.opts for p in found.params)


def test_stale_names_are_gone() -> None:
    settings, iam = page("SettingsPage.tsx"), page("IamPage.tsx")
    assert "tuvl run<" not in settings and "tuvl project init" not in settings
    assert "worker's memory" not in settings
    assert "tuvl_dev_mode" not in iam
    assert "TUVL_DEV_MODE" in iam and "tuvl_dev_mode" in Settings.model_fields
    assert "TUVL_SESSION_CACHE_SECONDS" in settings
    assert "tuvl_session_cache_seconds" in Settings.model_fields
    assert "TUVL_REQUIRE_REDIS" in ENGINE_CATALOG
