"""`tuvl validate` reads an ``OIDCClient`` document as it is written: ``enabled`` and an address may wait
for a variable, ``require_role`` and the ``directory`` block are checked."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tuvl_insight.cli.commands.validate import ValidateResult, _validate_oidc_clients


def _check(tmp_path: Path, **spec: Any) -> list[str]:
    doc: dict[str, Any] = {
        "kind": "OIDCClient",
        "version": "v1",
        "metadata": {"name": "hr", "description": "HR"},
        "spec": {
            "client_secret": "${HR_CLIENT_SECRET}",
            "redirect_uris": ["https://hr.example.com/auth/oauth/central/callback"],
            **spec,
        },
    }
    enabled = doc["spec"].pop("enabled", None)
    if enabled is not None:
        doc["enabled"] = enabled
    path = tmp_path / "hr.yaml"
    path.write_text(yaml.safe_dump(doc))
    result = ValidateResult()
    _validate_oidc_clients([path], tmp_path, result)
    assert not result.warnings
    return [e.message for e in result.errors]


def test_a_client_that_creates_its_own_users_passes(tmp_path: Path) -> None:
    assert (
        _check(
            tmp_path,
            enabled="${HR_SIGN_IN:false}",
            require_role=True,
            directory={
                "create_users": True,
                "roles": ["employee", "manager"],
                "denied_email_domains": ["corp.example.com"],
                "max_invitations_per_hour": 30,
            },
        )
        == []
    )


def test_what_is_wrong_in_the_new_fields_is_named(tmp_path: Path) -> None:
    errors = _check(
        tmp_path,
        enabled="sometimes",
        require_role="yes",
        directory={"create_users": True, "roles": ["employee"], "max_users": 5},
    )
    assert errors == [
        "enabled must be true or false",
        "spec.require_role must be true or false",
        "unknown spec.directory field(s): max_users",
    ]


def test_an_address_may_wait_for_a_variable(tmp_path: Path) -> None:
    assert (
        _check(
            tmp_path,
            redirect_uris=[
                "${HR_URL}/auth/oauth/central/callback",
                "https://hr.example.com/auth/oauth/central/callback",
            ],
            post_logout_redirect_uris=["${HR_URL:https://hr.example.com}/"],
        )
        == []
    )


def test_an_address_no_variable_can_mend_is_named(tmp_path: Path) -> None:
    errors = _check(
        tmp_path,
        redirect_uris=["${HR_URL}/#/signed-in"],
        post_logout_redirect_uris=["hr.example.com"],
    )
    assert errors == [
        "spec.redirect_uris must list https:// addresses (http only for localhost), "
        "without a fragment",
        "spec.post_logout_redirect_uris must list https:// addresses",
    ]
