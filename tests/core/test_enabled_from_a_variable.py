"""``enabled`` of a federation provider or an OpenID client, as ``true``/``false`` or a ``${VAR}``."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tuvl.bundle import collector
from tuvl.core.auth.federation_loader import (
    FEDERATION_FAILED,
    FEDERATION_REGISTRY,
    FEDERATION_SOURCES,
    _register_federation_from_dict,
    enabled_problem,
    provider_problems,
    read_enabled,
)
from tuvl.core.oidc.clients import CLIENT_REGISTRY, client_problems, register_client_from_dict


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    saved = (dict(FEDERATION_REGISTRY), dict(FEDERATION_SOURCES), dict(FEDERATION_FAILED))
    clients = dict(CLIENT_REGISTRY)
    for registry in (FEDERATION_REGISTRY, FEDERATION_SOURCES, FEDERATION_FAILED, CLIENT_REGISTRY):
        registry.clear()
    yield
    for registry, before in zip(
        (FEDERATION_REGISTRY, FEDERATION_SOURCES, FEDERATION_FAILED), saved, strict=True
    ):
        registry.clear()
        registry.update(before)
    CLIENT_REGISTRY.clear()
    CLIENT_REGISTRY.update(clients)


def central(**top: Any) -> dict[str, Any]:
    return {
        "kind": "FederationProvider",
        "version": "v1",
        "metadata": {"name": "central"},
        "spec": {
            "provider": "tuvl",
            "issuer": "https://iam.corp.example",
            "client_id": "hr",
            "client_secret": "${CENTRAL_CLIENT_SECRET}",
        },
        **top,
    }


def client(**top: Any) -> dict[str, Any]:
    return {
        "kind": "OIDCClient",
        "version": "v1",
        "metadata": {"name": "hr"},
        "spec": {
            "client_secret": "${HR_CLIENT_SECRET}",
            "redirect_uris": ["https://hr.corp.example/auth/oauth/central/callback"],
        },
        **top,
    }


@pytest.mark.parametrize("value", [True, False, "true", "false", " TRUE ", "False"])
def test_true_and_false_are_accepted_as_a_boolean_or_as_text(value: Any) -> None:
    assert enabled_problem(value) is None
    assert read_enabled({"enabled": value}) is (str(value).strip().lower() == "true")


@pytest.mark.parametrize("value", [None, 0, 1, "", "yes", "no", "on", "1", ["true"], {}, "tru"])
def test_any_other_value_is_refused(value: Any) -> None:
    assert enabled_problem(value) == "enabled must be true or false"
    with pytest.raises(ValueError, match="enabled must be true or false"):
        read_enabled({"enabled": value})


def test_a_document_without_the_key_is_enabled() -> None:
    assert read_enabled({}) is True


def test_a_reference_is_accepted_only_as_written() -> None:
    assert enabled_problem("${X_ENABLED:false}", as_written=True) is None
    assert enabled_problem("${X_ENABLED:false}") == "enabled must be true or false"
    assert enabled_problem("maybe", as_written=True) == "enabled must be true or false"


def test_the_variable_decides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("X_ENABLED", raising=False)
    assert read_enabled({"enabled": "${X_ENABLED:false}"}) is False
    assert read_enabled({"enabled": "${X_ENABLED:true}"}) is True
    monkeypatch.setenv("X_ENABLED", "TRUE")
    assert read_enabled({"enabled": "${X_ENABLED:false}"}) is True
    monkeypatch.setenv("X_ENABLED", "false")
    assert read_enabled({"enabled": "${X_ENABLED:true}"}) is False
    monkeypatch.setenv("X_ENABLED", "sometimes")
    with pytest.raises(ValueError, match="enabled must be true or false"):
        read_enabled({"enabled": "${X_ENABLED:true}"})
    monkeypatch.delenv("X_ENABLED")
    with pytest.raises(OSError, match="X_ENABLED"):
        read_enabled({"enabled": "${X_ENABLED}"})


# ── a federation provider ─────────────────────────────────────────────────────


def test_a_provider_that_is_off_needs_none_of_its_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CENTRAL_ENABLED", raising=False)
    monkeypatch.delenv("CENTRAL_CLIENT_SECRET", raising=False)
    _register_federation_from_dict(central(enabled="${CENTRAL_ENABLED:false}"), "central.yaml")
    assert FEDERATION_REGISTRY == {} and FEDERATION_FAILED == {}


def test_the_same_provider_file_loads_once_its_variable_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CENTRAL_ENABLED", "true")
    monkeypatch.setenv("CENTRAL_CLIENT_SECRET", "central-secret-0123456789")
    _register_federation_from_dict(central(enabled="${CENTRAL_ENABLED:false}"), "central.yaml")
    loaded = FEDERATION_REGISTRY["central"]
    assert loaded["enabled"] is True and FEDERATION_FAILED == {}
    assert loaded["spec"]["client_secret"] == "central-secret-0123456789"


def test_a_provider_that_is_on_still_needs_its_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CENTRAL_ENABLED", "true")
    monkeypatch.delenv("CENTRAL_CLIENT_SECRET", raising=False)
    _register_federation_from_dict(central(enabled="${CENTRAL_ENABLED:false}"), "central.yaml")
    assert FEDERATION_REGISTRY == {}
    assert "CENTRAL_CLIENT_SECRET" in FEDERATION_FAILED["central"][0]


@pytest.mark.parametrize("value", ["sometimes", "${CENTRAL_ENABLED}", 0, None])
def test_a_central_provider_with_an_unreadable_switch_counts_as_failed(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    """Not as off: the application would otherwise start with password sign-in."""
    monkeypatch.delenv("CENTRAL_ENABLED", raising=False)
    monkeypatch.setenv("CENTRAL_CLIENT_SECRET", "central-secret-0123456789")
    _register_federation_from_dict(central(enabled=value), "central.yaml")
    assert FEDERATION_REGISTRY == {} and list(FEDERATION_FAILED) == ["central"]


def test_text_false_turns_a_provider_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before, the text "false" (what a variable gives) was read as on."""
    monkeypatch.setenv("CENTRAL_CLIENT_SECRET", "central-secret-0123456789")
    _register_federation_from_dict(central(enabled="false"), "central.yaml")
    assert FEDERATION_REGISTRY == {} and FEDERATION_FAILED == {}


def test_the_provider_checks_know_the_switch() -> None:
    assert provider_problems(central(enabled="${CENTRAL_ENABLED:false}"), as_written=True) == []
    assert provider_problems(central(enabled="sometimes"), as_written=True) == [
        "enabled must be true or false"
    ]
    strict = provider_problems(
        central(enabled="${CENTRAL_ENABLED:false}"), name="central", strict=True, as_written=True
    )
    assert strict == []
    strict = provider_problems(central(enabled="no"), name="central", strict=True, as_written=True)
    assert strict == ["enabled must be true or false"]


# ── an OpenID client ──────────────────────────────────────────────────────────


def test_a_client_that_is_off_needs_none_of_its_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HR_ENABLED", raising=False)
    monkeypatch.delenv("HR_CLIENT_SECRET", raising=False)
    register_client_from_dict(client(enabled="${HR_ENABLED:false}"), "hr.yaml")
    assert CLIENT_REGISTRY == {}


def test_the_same_client_file_loads_once_its_variable_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HR_CLIENT_SECRET", "hr-secret-0123456789abcdef")
    monkeypatch.setenv("HR_ENABLED", "true")
    register_client_from_dict(client(enabled="${HR_ENABLED:false}"), "hr.yaml")
    assert CLIENT_REGISTRY["hr"].secret == "hr-secret-0123456789abcdef"


def test_a_client_is_on_by_default_and_with_a_default_of_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HR_CLIENT_SECRET", "hr-secret-0123456789abcdef")
    monkeypatch.delenv("HR_ENABLED", raising=False)
    register_client_from_dict(client(enabled="${HR_ENABLED:true}"), "hr.yaml")
    assert "hr" in CLIENT_REGISTRY


@pytest.mark.parametrize("value", ["sometimes", "${HR_ENABLED}", 0, None])
def test_a_client_with_an_unreadable_switch_is_refused(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    monkeypatch.delenv("HR_ENABLED", raising=False)
    monkeypatch.setenv("HR_CLIENT_SECRET", "hr-secret-0123456789abcdef")
    register_client_from_dict(client(enabled=value), "hr.yaml")
    assert CLIENT_REGISTRY == {}


def test_the_client_checks_know_the_switch() -> None:
    doc = client(enabled="${HR_ENABLED:true}")
    doc["spec"]["client_secret"] = "x" * 16
    assert client_problems(doc, as_written=True) == []
    assert client_problems(doc) == ["enabled must be true or false"]
    assert client_problems({**doc, "enabled": "sometimes"}, as_written=True) == [
        "enabled must be true or false"
    ]


# ── a bundle ──────────────────────────────────────────────────────────────────

_BASE = {
    "pyproject.toml": '[project]\nname = "switch"\nversion = "0.1.0"\n',
    "uv.lock": "version = 1\n",
    "tuvl.lock": "tuvl: 2.3.0\n",
}
_CENTRAL = """\
kind: FederationProvider
version: v1
metadata: {{ name: central }}
enabled: {enabled}
spec:
  provider: tuvl
  issuer: ${{CENTRAL_ISSUER}}
  client_id: hr
  client_secret: ${{CENTRAL_CLIENT_SECRET}}
"""


def _collect(tmp_path: Path, enabled: str) -> collector.Collection:
    for rel, text in {**_BASE, "federation/central.yaml": _CENTRAL.format(enabled=enabled)}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return collector.collect(tmp_path)


def _required(collection: collector.Collection) -> dict[str, bool]:
    return {v["name"]: v["required"] for v in collection.env_vars}


@pytest.mark.parametrize("enabled", ["${CENTRAL_ENABLED:false}", '"${CENTRAL_ENABLED: False }"'])
def test_a_bundle_does_not_require_the_variables_of_a_document_that_is_off_unless_set(
    tmp_path: Path, enabled: str
) -> None:
    got = _collect(tmp_path, enabled)
    assert _required(got) == {
        "CENTRAL_ENABLED": False,
        "CENTRAL_ISSUER": False,
        "CENTRAL_CLIENT_SECRET": False,
    }
    assert [p["name"] for p in got.data_points["federation"]] == ["central"]


@pytest.mark.parametrize(
    ("enabled", "switch_required"),
    [
        ("${CENTRAL_ENABLED:true}", False),  # on unless a deployment turns it off
        ("${CENTRAL_ENABLED}", True),  # the deployment decides: it may well be on
        ("${CENTRAL_ENABLED:}", False),
        ("${CENTRAL_ENABLED:false}x", False),  # not a switch the loader reads
    ],
)
def test_a_document_that_may_be_on_keeps_its_variables_required(
    tmp_path: Path, enabled: str, switch_required: bool
) -> None:
    assert _required(_collect(tmp_path, enabled)) == {
        "CENTRAL_ENABLED": switch_required,
        "CENTRAL_ISSUER": True,
        "CENTRAL_CLIENT_SECRET": True,
    }


def test_a_document_that_is_always_on_requires_its_variables(tmp_path: Path) -> None:
    assert _required(_collect(tmp_path, "true")) == {
        "CENTRAL_ISSUER": True,
        "CENTRAL_CLIENT_SECRET": True,
    }


@pytest.mark.parametrize("enabled", ["false", '"false"', '"FALSE"'])
def test_a_document_that_is_off_is_left_out_of_a_bundle(tmp_path: Path, enabled: str) -> None:
    got = _collect(tmp_path, enabled)
    assert got.env_vars == [] and got.data_points["federation"] == []
