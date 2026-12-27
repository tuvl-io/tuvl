"""Insight's index.html is never cached: it names the build's hashed bundles."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def _insight_from_source() -> ModuleType:
    """This repo's tuvl_insight (an installed wheel may be older)."""
    path = Path(__file__).resolve().parents[2] / "insight" / "src" / "tuvl_insight" / "__init__.py"
    spec = importlib.util.spec_from_file_location("tuvl_insight_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_index_html_is_served_no_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tuvl_insight = _insight_from_source()

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><head></head><body>insight</body></html>")
    monkeypatch.setattr(tuvl_insight, "_STATIC_DIR", tmp_path)
    app = FastAPI()
    tuvl_insight.mount(app)
    client = TestClient(app)
    for path in ("/insight/", "/insight/workflows"):
        response = client.get(path)
        assert response.status_code == 200 and "insight" in response.text
        assert response.headers["cache-control"] == "no-cache"


DEV_KEY = "dev-key-for-the-test"
KEY_TAG = f'<meta name="tuvl-dev-key" content="{DEV_KEY}">'


def _auto_login_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from tuvl.core.config import settings

    tuvl_insight = _insight_from_source()
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><head></head><body>insight</body></html>")
    monkeypatch.setattr(tuvl_insight, "_STATIC_DIR", tmp_path)
    monkeypatch.setattr(settings, "tuvl_dev_api_key", DEV_KEY)
    monkeypatch.setenv("TUVL_DEV_AUTO_LOGIN", "1")
    app = FastAPI()
    tuvl_insight.mount(app)
    return app


@pytest.mark.parametrize(
    ("client", "host", "gets_the_key"),
    [
        ("127.0.0.1", "localhost:8885", True),
        ("127.0.0.1", "127.0.0.1:8885", True),
        ("::1", "[::1]:8885", True),
        ("203.0.113.9", "localhost:8885", False),  # another machine
        ("203.0.113.9", "203.0.113.5:8885", False),
        ("127.0.0.1", "rebound.example:8885", False),  # a DNS name that resolved to loopback
    ],
)
@pytest.mark.parametrize("path", ["/insight/", "/insight/workflows"])
def test_auto_login_hands_the_key_only_to_this_machine(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    client: str,
    host: str,
    gets_the_key: bool,
    path: str,
) -> None:
    app = _auto_login_app(tmp_path, monkeypatch)
    response = TestClient(app, base_url=f"http://{host}", client=(client, 50000)).get(path)
    assert response.status_code == 200
    assert (KEY_TAG in response.text) is gets_the_key
    assert DEV_KEY not in response.text or gets_the_key


def test_the_key_is_not_injected_without_auto_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _auto_login_app(tmp_path, monkeypatch)
    monkeypatch.delenv("TUVL_DEV_AUTO_LOGIN")
    response = TestClient(app, base_url="http://localhost:8885", client=("127.0.0.1", 1)).get(
        "/insight/"
    )
    assert DEV_KEY not in response.text


SUBJECT_HEADER = "X-Authenticated-Subject"
SUBJECT_VALUE = "subject-value-never-shown"
REMOTE = ("203.0.113.9", 50000)
FRONT_HOST = "http://app.example.test"


def _trusted_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    header: str = SUBJECT_HEADER,
    dev_mode: bool = True,
    auto_login: bool = True,
) -> FastAPI:
    from tuvl.core.config import settings

    monkeypatch.setattr(settings, "tuvl_dev_mode", dev_mode)
    monkeypatch.setattr(settings, "tuvl_dev_trusted_subject_header", header)
    app = _auto_login_app(tmp_path, monkeypatch)
    if not auto_login:
        monkeypatch.delenv("TUVL_DEV_AUTO_LOGIN")
    return app


def _from_front(app: FastAPI, headers: dict[str, str], path: str = "/insight/") -> str:
    client = TestClient(app, base_url=FRONT_HOST, client=REMOTE)
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    assert SUBJECT_VALUE not in response.text
    assert SUBJECT_VALUE not in str(response.headers)
    return response.text


@pytest.mark.parametrize("path", ["/insight/", "/insight/workflows"])
@pytest.mark.parametrize("name", [SUBJECT_HEADER, SUBJECT_HEADER.lower(), SUBJECT_HEADER.upper()])
def test_a_request_that_carries_the_trusted_header_gets_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, name: str
) -> None:
    app = _trusted_app(tmp_path, monkeypatch)
    assert KEY_TAG in _from_front(app, {name: SUBJECT_VALUE}, path)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {SUBJECT_HEADER: ""},
        {SUBJECT_HEADER: "   "},
        {"X-Another-Subject": SUBJECT_VALUE},
        {"Authorization": f"Bearer {SUBJECT_VALUE}"},
    ],
)
def test_a_request_without_a_value_in_the_trusted_header_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]
) -> None:
    app = _trusted_app(tmp_path, monkeypatch)
    assert DEV_KEY not in _from_front(app, headers)


def test_a_repeated_header_with_one_empty_value_does_not_get_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _trusted_app(tmp_path, monkeypatch)
    client = TestClient(app, base_url=FRONT_HOST, client=REMOTE)
    response = client.get(
        "/insight/", headers=[(SUBJECT_HEADER, SUBJECT_VALUE), (SUBJECT_HEADER, "")]
    )
    assert DEV_KEY not in response.text


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"auto_login": False}, "auto login off"),
        ({"dev_mode": False}, "development mode off"),
        ({"header": ""}, "setting unset"),
    ],
)
def test_the_trusted_header_changes_nothing_unless_all_conditions_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, object], why: str
) -> None:
    app = _trusted_app(tmp_path, monkeypatch, **kwargs)  # type: ignore[arg-type]
    assert DEV_KEY not in _from_front(app, {SUBJECT_HEADER: SUBJECT_VALUE}), why


@pytest.mark.parametrize(
    "header",
    [
        "X Subject",
        "X_Subject",
        "X-Subject:",
        "X-Sübject",
        "X-Subject\n",
        " X-Subject",
        "A" * 65,
        "-" * 65,
    ],
)
def test_an_invalid_header_name_turns_the_feature_off_with_one_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    header: str,
) -> None:
    with caplog.at_level("WARNING", logger="tuvl_insight_under_test"):
        app = _trusted_app(tmp_path, monkeypatch, header=header)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and header not in warnings[0]
    headers = dict.fromkeys((SUBJECT_HEADER, "X-Subject", "X_Subject", "A" * 65), SUBJECT_VALUE)
    assert DEV_KEY not in _from_front(app, headers)


def test_the_start_warns_once_that_the_header_is_trusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO", logger="tuvl_insight_under_test"):
        app = _trusted_app(tmp_path, monkeypatch)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert SUBJECT_HEADER in warnings[0] and "removes the header" in warnings[0]
    caplog.clear()
    with caplog.at_level("DEBUG"):
        assert KEY_TAG in _from_front(app, {SUBJECT_HEADER: SUBJECT_VALUE})
    assert SUBJECT_VALUE not in caplog.text and DEV_KEY not in caplog.text


@pytest.mark.parametrize("setting", [{"header": ""}, {"dev_mode": False}])
def test_no_warning_without_the_setting_or_outside_dev_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    setting: dict[str, object],
) -> None:
    with caplog.at_level("INFO", logger="tuvl_insight_under_test"):
        _trusted_app(tmp_path, monkeypatch, **{"header": SUBJECT_HEADER, **setting})  # type: ignore[arg-type]
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


@pytest.mark.parametrize("with_setting", [True, False])
@pytest.mark.parametrize(
    ("client", "host", "gets_the_key"),
    [
        ("127.0.0.1", "localhost:8885", True),
        ("::1", "[::1]:8885", True),
        ("203.0.113.9", "localhost:8885", False),
        ("127.0.0.1", "rebound.example:8885", False),
    ],
)
def test_the_loopback_rule_is_the_same_with_the_setting_on_and_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_setting: bool,
    client: str,
    host: str,
    gets_the_key: bool,
) -> None:
    app = _trusted_app(tmp_path, monkeypatch, header=SUBJECT_HEADER if with_setting else "")
    response = TestClient(app, base_url=f"http://{host}", client=(client, 1)).get("/insight/")
    assert (KEY_TAG in response.text) is gets_the_key


def test_the_setting_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from tuvl.core.config import Settings

    assert Settings().tuvl_dev_trusted_subject_header == ""
    monkeypatch.setenv("TUVL_DEV_TRUSTED_SUBJECT_HEADER", SUBJECT_HEADER)
    assert Settings().tuvl_dev_trusted_subject_header == SUBJECT_HEADER
