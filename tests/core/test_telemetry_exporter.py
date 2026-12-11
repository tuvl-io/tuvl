"""``TUVL_TELEMETRY_EXPORTER=none``: tracing stays on, nothing is exported."""

from __future__ import annotations

import re
import socket
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import metrics, propagate, trace
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

from tuvl.core import config
from tuvl.core.config import Settings, settings
from tuvl.core.engine import telemetry
from tuvl.core.logger import inject_otel_context


class Installed:
    def __init__(self) -> None:
        self.tracer_provider: Any = None
        self.meter_provider: Any = None


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> Installed:
    """Run ``init_telemetry`` in production mode without touching the process-wide OTel providers."""
    got = Installed()
    monkeypatch.setattr(trace, "set_tracer_provider", lambda p: setattr(got, "tracer_provider", p))
    monkeypatch.setattr(metrics, "set_meter_provider", lambda p: setattr(got, "meter_provider", p))
    monkeypatch.setattr(propagate, "set_global_textmap", lambda _: None)
    monkeypatch.setattr(telemetry, "_initialized", False)
    monkeypatch.setattr(telemetry, "_load_yaml_config", lambda: {})
    monkeypatch.setattr(settings, "tuvl_dev_mode", False)
    monkeypatch.setattr(settings, "tuvl_telemetry_enabled", True)
    monkeypatch.setattr(settings, "tuvl_telemetry_exporter", "")
    monkeypatch.setattr(settings, "otel_traces_exporter", "")
    return got


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a connection was attempted")

    def no_exporters(*_a: Any, **_k: Any) -> None:
        raise AssertionError("build_exporters was called")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(telemetry, "build_exporters", no_exporters)


def processors(provider: Any) -> tuple[Any, ...]:
    return tuple(provider._active_span_processor._span_processors)


def test_none_keeps_real_spans_and_sends_nothing(installed: Installed, no_network: None) -> None:
    settings.tuvl_telemetry_exporter = "none"
    telemetry.init_telemetry()

    provider = installed.tracer_provider
    assert processors(provider) == ()
    assert not installed.meter_provider._all_metric_readers
    with provider.get_tracer("t").start_as_current_span("work") as span:
        assert span.is_recording()
        fields = inject_otel_context(None, "info", {})
    assert re.fullmatch(r"[0-9a-f]{32}", fields["trace_id"])
    assert re.fullmatch(r"[0-9a-f]{16}", fields["span_id"])


def test_request_log_carries_ids_and_the_incoming_traceparent(
    installed: Installed, no_network: None
) -> None:
    settings.tuvl_telemetry_exporter = "none"
    telemetry.init_telemetry()
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, str]:
        return inject_otel_context(None, "info", {})

    FastAPIInstrumentor.instrument_app(app, tracer_provider=installed.tracer_provider)
    client = TestClient(app)

    plain = client.get("/ping").json()
    assert re.fullmatch(r"[0-9a-f]{32}", plain["trace_id"])
    assert re.fullmatch(r"[0-9a-f]{16}", plain["span_id"])

    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    inbound = client.get("/ping", headers={"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"})
    assert inbound.json()["trace_id"] == trace_id


def test_otlp_is_the_default_and_installs_exporters(
    installed: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, str]] = []

    def fake(protocol: str, endpoint: str) -> tuple[Any, Any]:
        calls.append((protocol, endpoint))
        return _NoSpans(), _MetricSink()

    monkeypatch.setattr(telemetry, "build_exporters", fake)
    telemetry.init_telemetry()

    assert calls == [("http/protobuf", "http://localhost:4318")]
    assert len(processors(installed.tracer_provider)) == 1
    assert len(installed.meter_provider._all_metric_readers) == 1


class _MetricSink:
    _preferred_temporality: dict = {}
    _preferred_aggregation: dict = {}

    def export(self, *_a: Any, **_k: Any) -> Any:
        return None

    def force_flush(self, *_a: Any, **_k: Any) -> bool:
        return True

    def shutdown(self, *_a: Any, **_k: Any) -> None:
        return None


def test_disabled_still_means_no_ids(installed: Installed, no_network: None) -> None:
    settings.tuvl_telemetry_enabled = False
    settings.tuvl_telemetry_exporter = "none"
    telemetry.init_telemetry()

    assert installed.tracer_provider is None
    assert "trace_id" not in inject_otel_context(None, "info", {})


def test_standard_otel_variable_alone_selects_none(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TUVL_TELEMETRY_EXPORTER", "OTEL_TRACES_EXPORTER"):
        monkeypatch.delenv(name, raising=False)
    assert Settings().telemetry_exporter == ""

    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    assert Settings().telemetry_exporter == "none"

    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "otlp")
    assert Settings().telemetry_exporter == ""

    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "none")
    monkeypatch.setenv("TUVL_TELEMETRY_EXPORTER", "otlp")
    assert Settings().telemetry_exporter == "otlp"


def test_otel_none_reaches_init(installed: Installed, no_network: None) -> None:
    settings.otel_traces_exporter = "none"
    telemetry.init_telemetry()
    assert processors(installed.tracer_provider) == ()


def test_tuvl_exporter_otlp_wins_over_otel_none(
    installed: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.otel_traces_exporter = "none"
    settings.tuvl_telemetry_exporter = "otlp"
    monkeypatch.setattr(telemetry, "build_exporters", lambda *_: (_NoSpans(), _MetricSink()))
    telemetry.init_telemetry()
    assert len(processors(installed.tracer_provider)) == 1


class _NoSpans:
    def export(self, *_a: Any, **_k: Any) -> Any:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, *_a: Any, **_k: Any) -> bool:
        return True


def test_yaml_exporter_applies_only_when_the_environment_is_silent(
    installed: Installed, monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    monkeypatch.setattr(telemetry, "_load_yaml_config", lambda: {"exporter": "none"})
    telemetry.init_telemetry()
    assert processors(installed.tracer_provider) == ()

    assert telemetry._resolve_exporter({"exporter": "none"}) == "none"
    settings.tuvl_telemetry_exporter = "otlp"
    assert telemetry._resolve_exporter({"exporter": "none"}) == "otlp"


@pytest.mark.parametrize("value", ["console", "NONE-ish"])
def test_unknown_value_names_the_setting(installed: Installed, value: str) -> None:
    settings.tuvl_telemetry_exporter = value
    with pytest.raises(RuntimeError, match="TUVL_TELEMETRY_EXPORTER"):
        telemetry.init_telemetry()
    assert installed.tracer_provider is None


def test_value_is_case_insensitive() -> None:
    assert Settings(tuvl_telemetry_exporter=" None ").telemetry_exporter == "none"


def test_bundle_start_env_is_used(installed: Installed, no_network: None) -> None:
    explicit = config.settings_from({"TUVL_TELEMETRY_EXPORTER": "none", "OTEL_TRACES_EXPORTER": ""})
    previous = config.replace_settings(explicit)
    try:
        assert settings.telemetry_exporter == "none"
        telemetry.init_telemetry()
        assert processors(installed.tracer_provider) == ()
    finally:
        config.restore_settings(previous)
