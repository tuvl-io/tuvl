"""``tuvl lint project`` checks ``spec.egress`` in config.yaml."""

from __future__ import annotations

from pathlib import Path

from tuvl_insight.cli.commands.validate import ValidateResult, _validate_project_config


def _check(tmp_path: Path, egress: str) -> ValidateResult:
    (tmp_path / "config.yaml").write_text(f"kind: ProjectConfig\nspec:\n  egress: {egress}\n")
    result = ValidateResult()
    _validate_project_config(tmp_path, result)
    return result


def test_good_egress_entries_pass(tmp_path: Path) -> None:
    result = _check(tmp_path, "[api.example.com, '*.example.org']")
    assert not result.errors and not result.warnings


def test_a_bad_egress_entry_is_an_error_naming_it(tmp_path: Path) -> None:
    result = _check(tmp_path, "['https://x.example']")
    assert any("'https://x.example'" in str(issue) for issue in result.errors)
