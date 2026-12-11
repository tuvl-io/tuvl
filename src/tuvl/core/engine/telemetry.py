"""OpenTelemetry initialisation for tuvl.

Call ``init_telemetry()`` once during the FastAPI startup lifecycle
(``app.py`` lifespan).  All configuration is read from ``settings``
(``src/tuvl/core/config.py``) which respects ``.env`` files and
environment variables via pydantic-settings.

Dev mode (``TUVL_DEV_MODE=true``)
    ``init_telemetry`` is a no-op.  The default OTel SDK yields
    ``NonRecordingSpan`` objects — no exporter is attached, so zero bytes leave
    the process.  Insight reads runs from the journal, not from spans.

Prod mode (``TUVL_DEV_MODE=false``)
    When ``TUVL_TELEMETRY_ENABLED=true`` (the default) a ``TracerProvider``
    backed by a ``BatchSpanProcessor`` + an OTLP span exporter is installed as
    the global SDK provider.  Set ``TUVL_TELEMETRY_ENABLED=false`` to disable
    export while remaining in production mode. Set ``TUVL_TELEMETRY_EXPORTER=none`` to keep tracing on
    without exporting: spans are real, ``trace_id`` / ``span_id`` stay in log lines, an incoming
    ``traceparent`` is honoured, and nothing leaves the process.

Configuration (all read from ``.env`` or environment)
    ============================================  ============================
    Variable                                      Default
    ============================================  ============================
    ``TUVL_TELEMETRY_ENABLED``                    ``true``
    ``TUVL_OTLP_ENDPOINT``                        ``http://localhost:4318``
    ``TUVL_OTLP_PROTOCOL``                        ``http/protobuf``
    ``TUVL_TELEMETRY_EXPORTER``                   ``otlp`` (or ``none``)
    ``TUVL_SERVICE_NAME``                         ``tuvl``
    ============================================  ============================

Protocol
    ``http/protobuf`` (default) posts to ``<endpoint>/v1/traces`` and
    ``<endpoint>/v1/metrics``. ``grpc`` needs ``pip install 'tuvl[otel-grpc]'``.

Idempotency
    The function is guarded by a module-level flag so repeated calls (e.g. in
    test environments) do not reinstall the provider.
"""

from __future__ import annotations

from typing import Any

import structlog

from tuvl.core import env as runtime_env

logger = structlog.get_logger(__name__)

_initialized = False

PROTOCOLS = ("http/protobuf", "grpc")
EXPORTERS = ("otlp", "none")
_SIGNAL_PATHS = ("traces", "metrics", "logs")
_GRPC_PORT = ":4317"


def signal_url(endpoint: str, signal: str) -> str:
    """``<base>/v1/<signal>`` for an OTLP/HTTP endpoint given as a base URL or a full signal URL."""
    base = endpoint.rstrip("/")
    for known in _SIGNAL_PATHS:
        suffix = f"/v1/{known}"
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return f"{base}/v1/{signal}"


def build_exporters(protocol: str, endpoint: str) -> tuple[Any, Any]:
    """The span and metric exporters for *protocol*; raises ``RuntimeError`` when it can't be used."""
    if protocol == "http/protobuf":
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        return (
            OTLPSpanExporter(endpoint=signal_url(endpoint, "traces")),
            OTLPMetricExporter(endpoint=signal_url(endpoint, "metrics")),
        )
    if protocol == "grpc":
        try:
            from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import (
                OTLPMetricExporter as GrpcMetricExporter,
            )
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
                OTLPSpanExporter as GrpcSpanExporter,
            )
        except ImportError as exc:
            raise RuntimeError(
                "OTLP protocol 'grpc' needs the gRPC exporter: pip install 'tuvl[otel-grpc]'"
            ) from exc
        return GrpcSpanExporter(endpoint=endpoint), GrpcMetricExporter(endpoint=endpoint)
    raise RuntimeError(f"unsupported OTLP protocol '{protocol}' (one of: {', '.join(PROTOCOLS)})")


def _load_yaml_config() -> dict:
    """Read ``.tuvl/telemetry.yaml`` from the project directory if it exists.

    Returns an empty dict when the file is absent or unparseable so callers
    can treat missing file as "use defaults" without special-casing.
    """
    import yaml

    from tuvl.core.config import settings

    path = settings.project_dir / ".tuvl" / "telemetry.yaml"
    if not path.exists():
        return {}
    try:
        raw = yaml.safe_load(path.read_text()) or {}
        # Support full-structured (kind/version/metadata/spec) and legacy
        # flat formats.
        return raw.get("spec", raw) if isinstance(raw, dict) else {}
    except Exception as exc:
        logger.warning("telemetry.config.unreadable", path=str(path), error=str(exc))
        return {}


def _resolve_exporter(file_cfg: dict) -> str:
    """``otlp`` or ``none``: environment, then ``exporter`` in ``telemetry.yaml``, then ``otlp``."""
    from tuvl.core.config import settings

    exporter = settings.telemetry_exporter
    if not exporter and file_cfg.get("exporter") is not None:
        exporter = str(file_cfg["exporter"]).strip().lower()
    exporter = exporter or "otlp"
    if exporter not in EXPORTERS:
        raise RuntimeError(
            f"unsupported telemetry exporter '{exporter}' (TUVL_TELEMETRY_EXPORTER, or exporter in "
            f".tuvl/telemetry.yaml); one of: {', '.join(EXPORTERS)}"
        )
    return exporter


def _without_secrets(inner: Any) -> Any:
    """A span processor that replaces installed secret values before *inner* sees a span."""
    from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor
    from opentelemetry.trace import Status

    def clean(span: Any) -> Any:
        if not runtime_env.secret_values():
            return span
        description = span.status.description
        return ReadableSpan(
            name=runtime_env.redact(span.name),
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=runtime_env.redact(dict(span.attributes or {})),
            events=[
                Event(e.name, runtime_env.redact(dict(e.attributes or {})), e.timestamp)
                for e in span.events
            ],
            links=span.links,
            kind=span.kind,
            status=Status(
                span.status.status_code,
                runtime_env.redact(description) if description else None,
            ),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    class Redacting(SpanProcessor):
        def on_start(self, span: Any, parent_context: Any = None) -> None:
            inner.on_start(span, parent_context)

        def on_end(self, span: Any) -> None:
            inner.on_end(clean(span))

        def shutdown(self) -> None:
            inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return bool(inner.force_flush(timeout_millis))

    return Redacting()


def init_telemetry() -> None:
    """Configure the global OTel ``TracerProvider`` from tuvl settings.

    Config resolution order (first wins):
      1. Environment variable (``TUVL_TELEMETRY_ENABLED``, ``TUVL_TELEMETRY_EXPORTER``,
         ``TUVL_OTLP_ENDPOINT``, ``TUVL_SERVICE_NAME``) — set in shell or ``.env``.
      2. ``{project_dir}/.tuvl/telemetry.yaml`` — written by ``tuvl dev`` UI.
      3. Hardcoded defaults (enabled=true, endpoint=localhost:4318, protocol=http/protobuf, service=tuvl).
    """
    global _initialized

    from tuvl.core.config import settings

    if settings.tuvl_dev_mode:
        logger.debug("OTel: dev mode — TracerProvider not configured (NonRecordingSpan in effect)")
        return

    # Layer 2: YAML file values (only when no env var explicitly set).
    file_cfg = _load_yaml_config()

    enabled = settings.tuvl_telemetry_enabled
    if "TUVL_TELEMETRY_ENABLED" not in runtime_env.environ() and "enabled" in file_cfg:
        enabled = bool(file_cfg["enabled"])

    if not enabled:
        logger.info("OTel: telemetry disabled")
        return

    if _initialized:
        logger.debug("OTel: already initialised — skipping")
        return

    exporter = _resolve_exporter(file_cfg)

    endpoint = settings.otlp_endpoint
    if (
        "TUVL_OTLP_ENDPOINT" not in runtime_env.environ()
        and "OTEL_EXPORTER_OTLP_ENDPOINT" not in runtime_env.environ()
        and "otlp_endpoint" in file_cfg
    ):
        endpoint = str(file_cfg["otlp_endpoint"])

    protocol = settings.otlp_protocol
    if (
        "TUVL_OTLP_PROTOCOL" not in runtime_env.environ()
        and "OTEL_EXPORTER_OTLP_PROTOCOL" not in runtime_env.environ()
        and "otlp_protocol" in file_cfg
    ):
        protocol = str(file_cfg["otlp_protocol"])
    span_exporter = metric_exporter = None
    if exporter == "otlp":
        if protocol == "http/protobuf" and endpoint.rstrip("/").endswith(_GRPC_PORT):
            logger.warning(
                "OTel: endpoint uses the gRPC port 4317 but the protocol is http/protobuf; use "
                "port 4318, or set TUVL_OTLP_PROTOCOL=grpc (pip install 'tuvl[otel-grpc]')",
                endpoint=endpoint,
            )
        span_exporter, metric_exporter = build_exporters(protocol, endpoint)

    service_name = settings.tuvl_service_name
    if "TUVL_SERVICE_NAME" not in runtime_env.environ() and "service_name" in file_cfg:
        service_name = str(file_cfg["service_name"])

    _initialized = True

    import opentelemetry.trace as trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.semconv.resource import ResourceAttributes

    resource = Resource.create(
        {
            ResourceAttributes.SERVICE_NAME: service_name,
        }
    )

    provider = TracerProvider(resource=resource)
    if span_exporter is not None:
        provider.add_span_processor(_without_secrets(BatchSpanProcessor(span_exporter)))
    trace.set_tracer_provider(provider)

    # Metrics — loop agents and hooks emit counters (iterations, tool calls,
    # aborts, budget-exceeded, supervisor actions) so agent health is
    # dashboardable and alertable, not just buried in span attributes.
    from opentelemetry import metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

    metric_readers = (
        [PeriodicExportingMetricReader(metric_exporter)] if metric_exporter is not None else []
    )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=metric_readers))
    logger.info("OTel MeterProvider initialised")

    # Install the W3C TraceContext propagator so inbound ``traceparent`` /
    # ``tracestate`` headers are read and outbound requests carry them.
    from opentelemetry.propagate import set_global_textmap
    from opentelemetry.propagators.composite import CompositePropagator
    from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

    set_global_textmap(CompositePropagator([TraceContextTextMapPropagator()]))

    if exporter == "none":
        logger.info(
            "OTel TracerProvider initialised: tracer on, exporter none", service=service_name
        )
    else:
        logger.info("OTel TracerProvider initialised", service=service_name, endpoint=endpoint)
