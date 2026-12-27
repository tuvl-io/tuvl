"""ISS-0393: a project with no table gets a note, which `--strict` does not count, so the documented gate passes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tuvl.cli import app
from tuvl_insight.cli.commands.validate import Issue, ValidateResult, run_validation

runner = CliRunner()


@pytest.fixture(autouse=True)
def _no_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tuvl_insight.coding_agents.detect", lambda *a, **k: [])


def test_no_model_is_a_note_and_not_a_warning(tmp_path: Path) -> None:
    result, *_ = run_validation(tmp_path, echo=False)
    assert [i.severity for i in result.notes] == ["note"]
    assert "No ModelDefinition" in result.notes[0].message
    assert result.warnings == [] and result.errors == []


def test_strict_passes_for_a_project_with_no_table(tmp_path: Path) -> None:
    target = tmp_path / "app"
    made = runner.invoke(app, ["init", str(target), "-y"], input="n\nn\nn\n\n")
    assert made.exit_code == 0, made.output
    res = runner.invoke(app, ["lint", "project", "--project-dir", str(target), "--strict"])
    assert res.exit_code == 0, res.output
    assert "NOTE" in res.output and "No ModelDefinition" in res.output
    assert "Validation passed" in res.output

    as_json = runner.invoke(
        app, ["lint", "project", "--project-dir", str(target), "--strict", "--json"]
    )
    assert as_json.exit_code == 0, as_json.output
    report = json.loads(as_json.output)
    assert report["valid"] is True and report["warnings"] == []
    assert [n["severity"] for n in report["notes"]] == ["note"]


def test_a_real_warning_still_fails_strict_beside_the_note(tmp_path: Path) -> None:
    (tmp_path / ".tuvl").mkdir()
    (tmp_path / ".tuvl" / "system.yaml").write_text(
        "kind: SystemConfig\nspec:\n  api:\n    cors_origins: ['*']\n"
    )
    result, *_ = run_validation(tmp_path, echo=False)
    assert len(result.notes) == 1 and len(result.warnings) == 1
    res = runner.invoke(app, ["lint", "project", "--project-dir", str(tmp_path), "--strict"])
    assert res.exit_code == 1, res.output
    assert runner.invoke(app, ["lint", "project", "--project-dir", str(tmp_path)]).exit_code == 0


def test_a_note_is_neither_an_error_nor_a_warning() -> None:
    result = ValidateResult()
    result.note("models/", "n")
    result.warn("a.yaml", "w")
    assert [i.message for i in result.notes] == ["n"]
    assert [i.message for i in result.warnings] == ["w"]
    assert Issue("note", "f", "m").to_json()["severity"] == "note"
