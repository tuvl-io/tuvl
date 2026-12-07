"""What the server's logging set-up lets through."""

from __future__ import annotations

import logging

import httpx
import pytest

import tuvl.core.logger  # noqa: F401 - configures logging as the server does


async def test_an_outbound_url_with_a_key_in_it_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """httpx logs each request line with the full URL at INFO."""
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
    with caplog.at_level(logging.INFO):
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://maps.example.com/v1/geocode?q=Riyadh&api_key=SECRETKEY123")
    assert "SECRETKEY123" not in caplog.text and "maps.example.com" not in caplog.text


def test_a_logger_used_before_the_mode_is_known_still_carries_the_tenant() -> None:
    """The processor was added once the mode was known, and a logger caches its chain on first use: the
    main ``tuvl`` logger, used throughout the start, never got it."""
    import io
    import json

    from tuvl.core import logger as tl
    from tuvl.tenancy import tenant_scope

    handler = logging.getLogger().handlers[0]
    stream, renderer = handler.stream, handler.formatter.processors[-1]  # type: ignore[attr-defined,union-attr]
    handler.stream = captured = io.StringIO()  # type: ignore[attr-defined]
    handler.formatter.processors[-1] = tl.structlog.processors.JSONRenderer()  # type: ignore[union-attr]
    try:
        tl.logger.info("before any tenant")
        tl.configure_tenant_logging()
        with tenant_scope("acme"):
            tl.logger.info("for a tenant")
    finally:
        handler.stream = stream  # type: ignore[attr-defined]
        handler.formatter.processors[-1] = renderer  # type: ignore[union-attr]
    lines = {
        json.loads(line)["event"]: json.loads(line) for line in captured.getvalue().splitlines()
    }
    assert "tenant_id" not in lines["before any tenant"]
    assert lines["for a tenant"]["tenant_id"] == "acme"


def test_a_line_break_in_a_value_stays_on_its_line_in_the_development_log() -> None:
    from tuvl.core.logger import _format_kv_value

    assert _format_kv_value("a\nERROR forged line") == '"a\\nERROR forged line"'
    assert _format_kv_value("plain") == "plain"
