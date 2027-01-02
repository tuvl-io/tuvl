"""Process-wide shared ``httpx.AsyncClient`` singletons.

Re-creating an ``AsyncClient`` for every outbound request defeats HTTP
connection pooling, forces a fresh TLS handshake each call, and adds
unnecessary GC pressure.  This module hands out long-lived clients keyed by
their effective timeout so that the engine's outbound API-call step and the
OAuth federation router share TCP+TLS state across requests.

Lifecycle
---------
Clients are created lazily on first use and closed by ``aclose_all()``,
which is invoked from the FastAPI lifespan shutdown handler in
``tuvl.core.app``.  Until shutdown, the same client instance is reused for
every caller with a matching timeout value.

Cookies
-------
The clients keep no cookies: what one response sets is readable on that
response (``resp.cookies``) and is not sent with any later request.

Usage
-----
>>> from tuvl.core.infra.http_client import get_http_client
>>> client = get_http_client(timeout=15.0)
>>> resp = await client.get("https://example.com")
"""

from __future__ import annotations

import asyncio
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx

# Keyed by timeout (rounded to 1 decimal) \u2192 long-lived AsyncClient.
_clients: dict[float, httpx.AsyncClient] = {}
_proxied: dict[tuple[str, float], httpx.AsyncClient] = {}
_lock = asyncio.Lock()


def _no_cookies() -> CookieJar:
    """A jar that stores nothing a response sets: these clients serve every run, user and tenant."""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=()))


def get_http_client(timeout: float = 30.0) -> httpx.AsyncClient:
    """Return a process-wide ``httpx.AsyncClient`` for the given timeout.

    The returned client must **not** be closed by the caller \u2014 it is owned
    by this module and reused across requests.  Use it directly without an
    ``async with`` block::

        client = get_http_client(timeout=15.0)
        resp = await client.get(url)

    Parameters
    ----------
    timeout:
        Per-request timeout in seconds.  Clients with distinct timeout
        values are kept as separate pools (rounded to one decimal place).
    """
    key = round(float(timeout), 1)
    client = _clients.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(timeout=key, cookies=_no_cookies())
        _clients[key] = client
    return client


def get_proxied_http_client(proxy: str, timeout: float = 30.0) -> httpx.AsyncClient:
    """A process-wide client that sends everything through *proxy* and reads nothing from the environment.

    Owned by this module like ``get_http_client``'s clients: do not close it."""
    key = (proxy, round(float(timeout), 1))
    client = _proxied.get(key)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            timeout=key[1], proxy=proxy, trust_env=False, cookies=_no_cookies()
        )
        _proxied[key] = client
    return client


async def aclose_all() -> None:
    """Close every cached client.  Intended for FastAPI lifespan shutdown."""
    import contextlib

    for client in [*_clients.values(), *_proxied.values()]:
        with contextlib.suppress(Exception):
            await client.aclose()
    _clients.clear()
    _proxied.clear()
