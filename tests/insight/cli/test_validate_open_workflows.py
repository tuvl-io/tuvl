"""ISS-0393: on an OpenID provider a workflow that names no scope and no group is open to every signed-in person of
every application, so `tuvl lint project` warns; elsewhere the rule stays as documented and nothing is said."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from tuvl_insight.cli.commands.validate import run_validation

NEEDLE = "names no required_scope and no required_group"


def _workflow(name: str, *, public: bool = False, enabled: bool = True, **metadata: Any) -> dict:
    http: dict[str, Any] = {"path": f"/api/{name}", "method": "POST"}
    if public:
        http["public"] = True
    doc: dict[str, Any] = {
        "kind": "Workflow",
        "version": "tuvl/v2",
        "metadata": {"name": name, **metadata},
        "spec": {
            "trigger": {"http": http, "input": {"text": "str"}},
            "agents": [
                {
                    "id": "label",
                    "description": "Label the text",
                    "engine": "llm",
                    "inputs": {"text": "str"},
                    "outputs": {"label": "enum[good, bad]"},
                    "budget": {"max_tokens": 200, "timeout": "10s"},
                    "llm": {"model": "openai/gpt-5", "prompt": "Label {{ text }}"},
                    "routes": dict.fromkeys(
                        ("good", "bad", "parse_error", "timeout", "budget_exceeded", "error"), "END"
                    ),
                }
            ],
        },
    }
    if not enabled:
        doc["enabled"] = False
    return doc


def _client() -> dict:
    return {
        "kind": "OIDCClient",
        "version": "v1",
        "metadata": {"name": "hr", "description": "HR"},
        "spec": {
            "client_secret": "${HR_CLIENT_SECRET}",
            "redirect_uris": ["https://hr.example.com/auth/oauth/central/callback"],
        },
    }


def _project(tmp_path: Path, *workflows: dict, provider: bool) -> Path:
    (tmp_path / "workflows").mkdir()
    for doc in workflows:
        (tmp_path / "workflows" / f"{doc['metadata']['name']}.yaml").write_text(yaml.safe_dump(doc))
    if provider:
        (tmp_path / "clients").mkdir()
        (tmp_path / "clients" / "hr.yaml").write_text(yaml.safe_dump(_client()))
    return tmp_path


def _open(project: Path) -> list[str]:
    result, *_ = run_validation(project, echo=False)
    return [i.message.split("'")[1] for i in result.warnings if NEEDLE in i.message]


def test_a_provider_warns_for_each_workflow_that_names_neither(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        _workflow("open_one"),
        _workflow("with_scope", required_scope="invite:send"),
        _workflow("with_group", required_group="staff"),
        _workflow("public_one", public=True),
        _workflow("switched_off", enabled=False),
        provider=True,
    )
    assert _open(project) == ["open_one"]
    result, *_ = run_validation(project, echo=False)
    message = next(i.message for i in result.warnings if NEEDLE in i.message)
    assert "OpenID provider" in message and "/api/workflows/open_one/runs" in message
    assert result.errors == []


def test_a_project_that_is_no_provider_is_not_warned(tmp_path: Path) -> None:
    assert _open(_project(tmp_path, _workflow("open_one"), provider=False)) == []


def test_the_issuer_in_the_environment_or_the_env_file_makes_a_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path, _workflow("open_one"), provider=False)
    monkeypatch.delenv("TUVL_OIDC_ISSUER", raising=False)
    assert _open(project) == []
    (project / ".env").write_text("TUVL_OIDC_ISSUER=https://iam.example.com\n")
    assert _open(project) == ["open_one"]
    (project / ".env").unlink()
    monkeypatch.setenv("TUVL_OIDC_ISSUER", "https://iam.example.com")
    assert _open(project) == ["open_one"]
