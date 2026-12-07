"""Which redirect addresses an ``OIDCClient`` document may list."""

from __future__ import annotations

from typing import Any

import pytest

from tuvl.core.oidc.clients import _is_redirect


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
