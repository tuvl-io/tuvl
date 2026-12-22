"""Which redirect addresses an ``OIDCClient`` document may list."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tuvl.core.oidc.clients import (
    CLIENT_REGISTRY,
    _is_redirect,
    client_problems,
    register_client_from_dict,
)

REDIRECT = (
    "spec.redirect_uris must list https:// addresses (http only for localhost), without a fragment"
)
LOGOUT = "spec.post_logout_redirect_uris must list https:// addresses"


@pytest.mark.parametrize(
    "url",
    [
        "https://hr.corp.example/auth/oauth/central/callback",
        "https://hr.corp.example/cb?x=1",
        "https://hr.corp.example:8443/cb",
        "http://localhost:8902/cb",
        "http://127.0.0.1/cb",
        "http://[::1]:8902/cb",
        "http://localhost",
    ],
)
def test_redirect_is_accepted(url: str) -> None:
    assert _is_redirect(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:@evil.example/cb",
        "http://localhost@evil.example/cb",
        "http://@localhost/cb",
        "https://user:pw@hr.corp.example/cb",
        "https://user@hr.corp.example/cb",
        "http://hr.corp.example/cb",
        "http://localhost.evil.example/cb",
        "http://127.0.0.1.evil.example/cb",
        "https://",
        "https://:443/cb",
        "https:///cb",
        "https://hr.corp.example/cb#frag",
        "https://hr corp/cb",
        " https://hr.corp.example/cb",
        "ftp://localhost/cb",
        "localhost/cb",
        "http://localhost:port/cb",
        "http://[::1/cb",
        "",
    ],
)
def test_redirect_is_refused(url: str) -> None:
    assert not _is_redirect(url)


@pytest.mark.parametrize("value", [None, 1, b"https://hr.corp.example/cb", ["https://x/cb"], {}])
def test_redirect_that_is_not_a_string_is_refused(value: Any) -> None:
    assert not _is_redirect(value)


# ── an address that holds a ${VAR} ────────────────────────────────────────────


@pytest.fixture
def registry() -> Iterator[dict[str, Any]]:
    before = dict(CLIENT_REGISTRY)
    CLIENT_REGISTRY.clear()
    yield CLIENT_REGISTRY
    CLIENT_REGISTRY.clear()
    CLIENT_REGISTRY.update(before)


def _doc(redirect: Any, logout: Any = None) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "client_secret": "hr-secret-0123456789abcdef",
        "redirect_uris": [redirect],
    }
    if logout is not None:
        spec["post_logout_redirect_uris"] = [logout]
    return {"kind": "OIDCClient", "version": "v1", "metadata": {"name": "hr"}, "spec": spec}


@pytest.mark.parametrize(
    "url",
    [
        "${HR_URL}/auth/oauth/central/callback",
        "${HR_URL:https://hr.corp.example}/auth/oauth/central/callback",
        "https://${HR_HOST}/auth/oauth/central/callback",
        "https://${HR_HOST}:${HR_PORT:443}/cb",
        "${HR_CALLBACK}",
    ],
)
def test_an_address_with_a_variable_is_accepted_as_written(url: str) -> None:
    assert client_problems(_doc(url, logout=url), as_written=True) == []


@pytest.mark.parametrize(
    "url",
    [
        "${HR_URL}/#/signed-in",
        "${HR_URL}/signed in",
        "${HR_URL}/cb ",
        "#${HR_URL}",
        "hr.corp.example/cb",
        "http://hr.corp.example/cb",
        "$HR_URL/cb",
        "${}/cb",
        7,
    ],
)
def test_what_no_value_can_mend_is_refused_as_written(url: Any) -> None:
    assert client_problems(_doc(url, logout=url), as_written=True) == [REDIRECT, LOGOUT]


def test_a_variable_inside_the_reference_may_hold_what_the_rest_may_not() -> None:
    # the default is part of the reference: it is judged when it is read
    assert client_problems(_doc("${HR_URL:https://hr.corp.example/#x}/cb"), as_written=True) == []


def test_the_value_is_checked_when_the_document_loads(
    registry: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = _doc("${HR_URL}/auth/oauth/central/callback", logout="${HR_URL}/")
    monkeypatch.setenv("HR_URL", "https://hr.corp.example")
    register_client_from_dict(doc, "hr.yaml")
    assert registry["hr"].redirect_uris == ("https://hr.corp.example/auth/oauth/central/callback",)
    assert registry["hr"].post_logout_redirect_uris == ("https://hr.corp.example/",)


@pytest.mark.parametrize(
    "value",
    [
        "http://hr.corp.example",
        "hr.corp.example",
        "https://hr.corp.example/#",
        "https://hr corp",
        "",
    ],
)
def test_a_value_that_is_no_address_refuses_the_client(
    registry: dict[str, Any], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("HR_URL", value)
    register_client_from_dict(_doc("${HR_URL}/auth/oauth/central/callback"), "hr.yaml")
    assert registry == {}


def test_a_variable_that_is_not_set_refuses_the_client(
    registry: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HR_URL", raising=False)
    register_client_from_dict(_doc("${HR_URL}/auth/oauth/central/callback"), "hr.yaml")
    assert registry == {}


def test_a_reference_left_in_a_loaded_document_is_not_an_address() -> None:
    assert client_problems(_doc("${HR_URL}/cb", logout="${HR_URL}/")) == [REDIRECT, LOGOUT]
