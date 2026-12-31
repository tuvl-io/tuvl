"""`tuvl validate` names a provider defined twice and a doubled .yaml file name (#133, #134)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tuvl_insight.cli.commands.validate import ValidateResult, _validate_federation


def _write(path: Path, name: str, client_id: str) -> Path:
    path.write_text(
        yaml.safe_dump(
            {
                "kind": "FederationProvider",
                "metadata": {"name": name},
                "spec": {"provider": "custom", "client_id": client_id, "client_secret": "x"},
            }
        )
    )
    return path


def test_a_provider_in_two_files_is_an_error(tmp_path: Path) -> None:
    fed = tmp_path / "federation"
    fed.mkdir()
    files = [
        _write(fed / "sdp-cop.yaml", "sdp-cop", "cop-client"),
        _write(fed / "sdp-cop.yaml.yaml", "sdp-cop", "sdp-cop"),
    ]
    result = ValidateResult()
    _validate_federation(files, tmp_path, result)
    errors = [str(e) for e in result.errors]
    warnings = [str(w) for w in result.warnings]
    assert any("also defined in" in e and "sdp-cop.yaml" in e for e in errors), errors
    assert any("rename it to one .yaml" in w for w in warnings), warnings


def test_one_file_per_provider_is_fine(tmp_path: Path) -> None:
    fed = tmp_path / "federation"
    fed.mkdir()
    files = [_write(fed / "a.yaml", "a", "x"), _write(fed / "b.yaml", "b", "y")]
    result = ValidateResult()
    _validate_federation(files, tmp_path, result)
    assert not result.errors and not result.warnings


def test_unknown_spec_fields_are_a_warning(tmp_path: Path) -> None:
    path = tmp_path / "old.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "kind": "FederationProvider",
                "metadata": {"name": "old"},
                "spec": {
                    "provider": "google",
                    "client_id": "x",
                    "client_secret": "y",
                    "role_mapping": {"admins": "admin"},
                },
            }
        )
    )
    result = ValidateResult()
    _validate_federation([path], tmp_path, result)
    assert not result.errors
    assert [w.message for w in result.warnings] == [
        "[old] unknown spec field(s): role_mapping — the engine ignores them"
    ]


@pytest.mark.parametrize(
    ("prompt", "errors"),
    [
        ("select_account", []),
        ("${SIGN_IN_PROMPT}", []),
        ("chooser", ["[g] spec.prompt must be one of login, consent, select_account"]),
    ],
)
def test_a_prompt_is_checked(tmp_path: Path, prompt: str, errors: list[str]) -> None:
    path = tmp_path / "g.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "kind": "FederationProvider",
                "metadata": {"name": "g"},
                "spec": {
                    "provider": "google",
                    "client_id": "x",
                    "client_secret": "y",
                    "prompt": prompt,
                },
            }
        )
    )
    result = ValidateResult()
    _validate_federation([path], tmp_path, result)
    assert [e.message for e in result.errors] == errors
    assert not result.warnings
