"""The catalogue of the engine's variables is held to the settings: a setting nobody listed, or a listed variable
nothing reads, fails here (ISS-0393)."""

from __future__ import annotations

from pathlib import Path

import tuvl
from tuvl.core.config import Settings
from tuvl.core.envconfig import ENGINE_CATALOG

#: Settings left out of the catalogue on purpose, each with the reason.
LEFT_OUT = {
    "DEBUG": "an internal flag, not part of the deployment surface",
    "DEV_SESSION_FILE": "set by the CLI for `tuvl dev`",
    "TUVL_PROJECT_DIR": "set by the CLI from `--project-dir`",
    "TUVL_DEV_MODE": "set by `tuvl dev`; a production server refuses to start with it",
    "TUVL_DEV_API_KEY": "set by `tuvl dev`",
    "TUVL_DEV_PORT": "set by `tuvl dev`",
    "TUVL_DEV_EXPOSE_ALL": "dev-only; production mounts only what `TUVL_API_EXPOSE` names",
    "TUVL_DEV_TRUSTED_SUBJECT_HEADER": "dev-only; set by the front that signs the person in, never by a project",
    "TUVL_TEST_JUDGE": "read by `tuvl run tests` on a developer's machine",
    "TUVL_OAUTH_GOOGLE_CLIENT_ID": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_GOOGLE_CLIENT_SECRET": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_GITHUB_CLIENT_ID": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_GITHUB_CLIENT_SECRET": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_MICROSOFT_CLIENT_ID": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_MICROSOFT_CLIENT_SECRET": "older provider setting; a `FederationProvider` document names its own variables",
    "TUVL_OAUTH_MICROSOFT_TENANT_ID": "older provider setting; a `FederationProvider` document names its own variables",
}

#: Catalogued variables that are not a field of ``Settings``: another module reads them from the environment.
READ_ELSEWHERE = {
    "TUVL_SIGNING_KEY",
    "TUVL_SIGNING_KEY_PREVIOUS",
    "TUVL_OIDC_RSA_KEY",
    "TUVL_LLM_MAX_CONNECTIONS",
}

#: Where the catalogue states a default differently from the field, and why.
DEFAULT_DIFFERS = {
    "POSTGRES_PASSWORD": "a secret is catalogued without a value",
    "TUVL_TELEMETRY_EXPORTER": "unset means `otlp`",
}


def _settings() -> dict[str, object]:
    return {name.upper(): field for name, field in Settings.model_fields.items()}


def test_every_setting_is_in_the_catalogue_or_left_out_on_purpose() -> None:
    missing = sorted(set(_settings()) - set(ENGINE_CATALOG) - set(LEFT_OUT))
    assert not missing, (
        f"add to ENGINE_CATALOG (src/tuvl/core/envconfig.py), or to LEFT_OUT with a reason: {missing}"
    )


def test_what_is_left_out_is_a_setting_that_the_catalogue_does_not_hold() -> None:
    stale = sorted(n for n in LEFT_OUT if n not in _settings())
    held = sorted(n for n in LEFT_OUT if n in ENGINE_CATALOG)
    assert not stale, f"no longer a setting: {stale}"
    assert not held, f"listed in the catalogue, so not left out: {held}"


def test_every_catalogued_variable_is_a_setting_or_read_by_name_elsewhere() -> None:
    unknown = sorted(set(ENGINE_CATALOG) - set(_settings()) - READ_ELSEWHERE)
    assert not unknown, f"nothing reads these: {unknown}"
    source = [
        path.read_text()
        for path in Path(tuvl.__file__).parent.rglob("*.py")
        if path.name != "envconfig.py"
    ]
    unread = sorted(n for n in READ_ELSEWHERE if not any(n in text for text in source))
    assert not unread, f"no module reads these: {unread}"


def test_a_catalogued_default_is_the_settings_default() -> None:
    wrong = {}
    for name, field in Settings.model_fields.items():
        var = ENGINE_CATALOG.get(name.upper())
        if var is None or var.name in DEFAULT_DIFFERS:
            continue
        default = field.default
        shown = (
            ("true" if default else "false")
            if isinstance(default, bool)
            else (None if default in (None, "") else str(default))
        )
        if var.default != shown:
            wrong[var.name] = (var.default, shown)
    assert not wrong, f"(catalogue, setting): {wrong}"


def test_every_catalogued_variable_says_what_it_does() -> None:
    assert [n for n, v in ENGINE_CATALOG.items() if not v.description.strip()] == []


def test_the_eight_variables_a_first_application_needed_are_catalogued() -> None:
    for name in (
        "TUVL_LOGIN_IP_FAILURES",
        "TUVL_OAUTH_STATE_COOKIE",
        "TUVL_SESSION_CACHE_SECONDS",
        "TUVL_RUN_RETENTION_DAYS",
        "TUVL_WORKER_STALL_SECONDS",
        "TUVL_MAX_BODY_BYTES",
        "TUVL_EXPOSE_ERRORS",
        "TUVL_HTTP_TOOL_MAX_BYTES",
    ):
        assert not ENGINE_CATALOG[name].secret
        assert ENGINE_CATALOG[name].description
