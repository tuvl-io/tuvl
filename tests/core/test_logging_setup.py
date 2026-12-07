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
