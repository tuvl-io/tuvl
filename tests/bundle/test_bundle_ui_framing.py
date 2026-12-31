"""ISS-0393: every file of a served web UI says who may frame it; the parents come from one validated setting."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.bundle.test_bundle_ui import SERVED, _get, _served_app
from tuvl.api.webui import mount_ui
from tuvl.core.config import frame_ancestors, settings, settings_from

PATHS = ("/index.html", "/assets/app.css", "/js/app.js", "/data/blob.bin")


async def test_by_default_no_page_may_frame_the_ui(tmp_path: Path) -> None:
    app = _served_app(tmp_path, SERVED)
    assert mount_ui(app) is not None
    for path in PATHS:
        got = await _get(app, path)
        assert got.status_code == 200, path
        assert got.headers["x-frame-options"] == "DENY", path
        assert got.headers["content-security-policy"] == "frame-ancestors 'none'", path
    page = await _get(app, "/orders/42/edit", accept="text/html")
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["content-security-policy"] == "frame-ancestors 'none'"
    css = await _get(app, "/assets/app.css")
    same = await _get(app, "/assets/app.css", **{"If-None-Match": css.headers["etag"]})
    assert same.status_code == 304
    assert same.headers["x-frame-options"] == "DENY"


async def test_named_parents_replace_both_headers_with_one_directive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        settings, "tuvl_ui_frame_ancestors", "https://Portal.example.com, http://localhost:3000,"
    )
    app = _served_app(tmp_path, SERVED)
    assert mount_ui(app) is not None
    for path in PATHS:
        got = await _get(app, path)
        assert "x-frame-options" not in got.headers, path
        assert got.headers["content-security-policy"] == (
            "frame-ancestors https://portal.example.com http://localhost:3000"
        )
    page = await _get(app, "/orders/42/edit", accept="text/html")
    assert "x-frame-options" not in page.headers
    assert page.headers["content-security-policy"].startswith("frame-ancestors https://portal")


async def test_a_request_cannot_change_the_framing_headers(tmp_path: Path) -> None:
    app = _served_app(tmp_path, SERVED)
    assert mount_ui(app) is not None
    got = await _get(
        app,
        "/index.html",
        **{
            "Origin": "https://evil.example",
            "Referer": "https://evil.example/",
            "Host": "evil.example",
            "X-Forwarded-Host": "evil.example",
            "Sec-Fetch-Dest": "iframe",
        },
    )
    assert got.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert got.headers["x-frame-options"] == "DENY"
    assert "evil" not in str(got.headers)


@pytest.mark.parametrize(
    "bad",
    [
        "https://a.example.com\r\nX-Injected: 1",
        "https://a.example.com\nSet-Cookie: x=1",
        "https://a.example.com\x00",
        "https://a.example.com; script-src *",
        "https://a.example.com;",
        "https://a.example.com 'self'",
        "'self'",
        "'none'",
        "'https://a.example.com'",
        '"https://a.example.com"',
        "https://a.example.com https://b.example.com",
        "https://*.example.com",
        "*",
        "https://a.example.com/",
        "https://a.example.com/path",
        "https://a.example.com/*",
        "https://a.example.com?x=1",
        "https://a.example.com#x",
        "https://user@a.example.com",
        "https://a.example.com:",
        "https://a.example.com:0",
        "https://a.example.com:70000",
        "https://a.example.com:8o",
        "https://",
        "ftp://a.example.com",
        "javascript:alert(1)",
        "a.example.com",
        "https://a_b.example.com",
        "https://-a.example.com",
        "https://a.example.com\u2028",
        "https://a.example.com\t",
    ],
)
def test_a_bad_value_is_refused_at_start_and_never_reaches_a_header(bad: str) -> None:
    with pytest.raises(ValidationError) as caught:
        settings_from({"TUVL_UI_FRAME_ANCESTORS": bad})
    assert "TUVL_UI_FRAME_ANCESTORS" in str(caught.value)
    with pytest.raises(ValueError):
        frame_ancestors(bad)


async def test_a_bad_value_set_around_the_validator_still_stops_the_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tuvl_ui_frame_ancestors", "https://a.example.com\r\nX-Evil: 1")
    app = _served_app(tmp_path, SERVED)
    with pytest.raises(ValueError, match="TUVL_UI_FRAME_ANCESTORS"):
        mount_ui(app)
    assert not hasattr(app.state, "web_ui")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("", ()),
        (" , ", ()),
        ("https://a.example.com", ("https://a.example.com",)),
        ("HTTPS://A.Example.com:8443", ("https://a.example.com:8443",)),
        ("https://a.example.com,https://a.example.com", ("https://a.example.com",)),
        (
            "http://127.0.0.1:5173, https://b.example.org",
            ("http://127.0.0.1:5173", "https://b.example.org"),
        ),
        ("https://a.example.com:0443", ("https://a.example.com:443",)),
    ],
)
def test_origins_are_read_and_normalised(value: str, expected: tuple[str, ...]) -> None:
    assert frame_ancestors(value) == expected
    assert settings_from({"TUVL_UI_FRAME_ANCESTORS": value}).tuvl_ui_frame_ancestors == value
