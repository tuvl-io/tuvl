"""TUVL_OUTBOUND_PROXY: webhook deliveries and a ``tool: http`` host from ``{{ }}`` go through a CONNECT
proxy, and the address check stays where the proxy cannot do it."""

from __future__ import annotations

import asyncio
import datetime as dt
import ssl
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.runtime import test_tool_engine
from tests.runtime.test_tool_engine import HTTP_ENDS, _echo_agent, execute, workflow
from tests.webhooks import test_delivery
from tests.webhooks.test_delivery import SECRET, Receiver, make_due, rows, run_once
from tuvl.core.config import settings
from tuvl.core.infra import http_client
from tuvl.runtime import journal
from tuvl.runtime.host import RuntimeHost
from tuvl.webhooks import dispatcher, signing

db = test_tool_engine.db
host = test_delivery.host
tokens = test_delivery.tokens

NAMES = ("hooks-a.test", "api.partner.test", "blocked.test")


@pytest.fixture(scope="module")
def pki(tmp_path_factory: pytest.TempPathFactory) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "tuvl test")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in NAMES]), False)
        .sign(key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("pki")
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    client = ssl.create_default_context(cafile=str(folder / "cert.pem"))
    return server, client


@pytest.fixture(autouse=True)
def trusts_the_test_certificate(
    pki: tuple[ssl.SSLContext, ssl.SSLContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Client(httpx.AsyncClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(verify=pki[1], **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Client)


@pytest.fixture(autouse=True)
async def _clean_clients() -> AsyncIterator[None]:
    yield
    await http_client.aclose_all()


@pytest.fixture
async def receiver(pki: tuple[ssl.SSLContext, ssl.SSLContext]) -> AsyncIterator[Receiver]:
    r = Receiver()
    await r.start(ssl=pki[0])
    yield r
    await dispatcher.aclose()
    await r.stop()


class Proxy:
    """A CONNECT proxy with an allow-list: host name → local port the tunnel really goes to."""

    def __init__(self, allowed: dict[str, int]) -> None:
        self.allowed = allowed
        self.connects: list[str] = []

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode()
            method, target, _ = head.split("\r\n")[0].split(" ")
            name = target.rpartition(":")[0]
            if method != "CONNECT" or name not in self.allowed:
                writer.write(b"HTTP/1.1 403 Forbidden\r\ncontent-length: 0\r\n\r\n")
                await writer.drain()
                writer.close()
                return
            self.connects.append(name)
            up_reader, up_writer = await asyncio.open_connection("127.0.0.1", self.allowed[name])
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while data := await source.read(65536):
            sink.write(data)
            await sink.drain()
    except ConnectionError:
        pass
    finally:
        sink.close()


@pytest.fixture
async def proxy(receiver: Receiver) -> AsyncIterator[Proxy]:
    p = Proxy({"hooks-a.test": receiver.port, "api.partner.test": receiver.port})
    await p.start()
    yield p
    await p.stop()


@pytest.fixture
def proxied(proxy: Proxy, monkeypatch: pytest.MonkeyPatch) -> Proxy:
    monkeypatch.setattr(settings, "tuvl_outbound_proxy", proxy.url)

    async def no_lookup(*_: Any, **__: Any) -> list[str]:
        raise AssertionError("a name was looked up locally")

    monkeypatch.setattr(dispatcher, "resolve", no_lookup)
    monkeypatch.setattr("tuvl.webhooks.guard.resolve", no_lookup)
    return proxy


@pytest.fixture
def strict_hook(host: RuntimeHost) -> RuntimeHost:
    for hook in host.registry()["greet"].spec.webhooks:
        hook.allow_private = False
    return host


# ── webhooks ───────────────────────────────────────────────────────────────


async def test_a_webhook_reaches_an_allowed_host_through_the_proxy(
    strict_hook: RuntimeHost,
    receiver: Receiver,
    proxied: Proxy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WH_URL", "https://hooks-a.test/hook?k=v")
    await run_once(strict_hook)
    assert await dispatcher.dispatch_once(strict_hook.engine) == 2
    assert len(receiver.requests) == 2
    for req in receiver.requests:
        assert req["line"] == "POST /hook?k=v HTTP/1.1"
        assert req["headers"]["host"] == "hooks-a.test"
        assert signing.verify(req["headers"]["tuvl-signature"], req["body"], [SECRET])
    assert {r.status for r in await rows(strict_hook.engine)} == {"delivered"}
    assert set(proxied.connects) == {"hooks-a.test"}


async def test_a_host_the_proxy_refuses_fails_the_attempt_and_is_retried(
    strict_hook: RuntimeHost, proxied: Proxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WH_URL", "https://blocked.test/hook")
    await run_once(strict_hook)
    await dispatcher.dispatch_once(strict_hook.engine)
    first = await rows(strict_hook.engine)
    assert {r.status for r in first} == {"pending"}
    assert all(r.attempts == 1 and "403" in r.last_error for r in first)
    assert proxied.connects == []

    await make_due(strict_hook.engine)
    assert await dispatcher.dispatch_once(strict_hook.engine) == 2
    assert {r.attempts for r in await rows(strict_hook.engine)} == {2}


@pytest.mark.parametrize(
    "url", ["https://10.1.2.3/hook", "https://[::1]/hook", "https://localhost/hook"]
)
async def test_a_private_address_is_still_refused_before_the_proxy_is_asked(
    strict_hook: RuntimeHost, proxied: Proxy, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setenv("WH_URL", url)
    await run_once(strict_hook)
    await dispatcher.dispatch_once(strict_hook.engine)
    found = await rows(strict_hook.engine)
    assert {r.status for r in found} == {"dead"}
    assert all(r.last_error.startswith("url refused") for r in found)
    assert proxied.connects == []


async def test_the_metadata_address_is_refused_even_with_allow_private(
    host: RuntimeHost, proxied: Proxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WH_URL", "https://169.254.169.254/hook")
    await run_once(host)
    await dispatcher.dispatch_once(host.engine)
    assert {r.status for r in await rows(host.engine)} == {"dead"}
    assert proxied.connects == []


async def test_a_proxy_variable_in_the_environment_does_not_switch_the_pinning_off(
    strict_hook: RuntimeHost,
    receiver: Receiver,
    proxy: Proxy,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(var, proxy.url)
    monkeypatch.setattr(settings, "tuvl_outbound_proxy", "")
    asked: list[str] = []

    async def fake(host_: str, port: int, *, allow_private: bool = False) -> list[str]:
        asked.append(host_)
        return ["127.0.0.1"]

    monkeypatch.setattr(dispatcher, "resolve", fake)
    monkeypatch.setenv("WH_URL", f"https://hooks-a.test:{receiver.port}/hook")
    await run_once(strict_hook)
    await dispatcher.dispatch_once(strict_hook.engine)
    assert asked == ["hooks-a.test"] * 2 and proxy.connects == []
    assert {r.status for r in await rows(strict_hook.engine)} == {"delivered"}


def test_allow_private_declarations_are_listed(host: RuntimeHost) -> None:
    from tuvl.webhooks import allow_private_declared

    assert allow_private_declared() == ["greet/ops", "greet/alerts"]


# ── the http tool ──────────────────────────────────────────────────────────


async def test_the_http_tool_reaches_an_allowed_host_through_the_proxy(
    db: AsyncEngine, receiver: Receiver, proxied: Proxy
) -> None:
    doc = workflow(_echo_agent(url="https://{{ host }}/refunds"), {"host": "str"}, HTTP_ENDS)
    run = await execute(db, doc, {"host": "api.partner.test"})
    assert run.end_name == "default"
    assert receiver.requests[0]["line"] == "GET /refunds HTTP/1.1"
    assert receiver.requests[0]["headers"]["host"] == "api.partner.test"
    assert proxied.connects == ["api.partner.test"]


async def test_the_http_tool_fails_for_a_host_the_proxy_refuses(
    db: AsyncEngine, receiver: Receiver, proxied: Proxy
) -> None:
    doc = workflow(_echo_agent(url="https://{{ host }}/refunds"), {"host": "str"}, HTTP_ENDS)
    run = await execute(db, doc, {"host": "blocked.test"})
    assert run.end_name == "failed" and receiver.requests == []
    from sqlmodel.ext.asyncio.session import AsyncSession

    async with AsyncSession(db) as s:
        done = [e for e in await journal.events(s, run.id) if e.type == "agent_completed"]
    assert done[0].payload["error_type"] == "transient"
    assert "403" in done[0].payload["message"]


@pytest.mark.parametrize("name", ["10.1.2.3", "[::1]", "localhost", "169.254.169.254"])
async def test_the_http_tool_still_refuses_an_inside_host_it_can_read_from_the_text(
    db: AsyncEngine, receiver: Receiver, proxied: Proxy, name: str
) -> None:
    doc = workflow(_echo_agent(url="https://{{ host }}/refunds"), {"host": "str"}, HTTP_ENDS)
    run = await execute(db, doc, {"host": name})
    assert run.end_name == "failed" and proxied.connects == []
    from sqlmodel.ext.asyncio.session import AsyncSession

    async with AsyncSession(db) as s:
        done = [e for e in await journal.events(s, run.id) if e.type == "agent_completed"]
    assert done[0].payload["error_type"] == "destination_refused"


async def test_a_host_the_author_wrote_does_not_use_the_proxy(
    db: AsyncEngine, receiver: Receiver, proxied: Proxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    shared = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("tuvl.core.infra.http_client.get_http_client", lambda timeout=30.0: shared)
    doc = workflow(_echo_agent(url="https://pay.test/refunds"), {}, HTTP_ENDS)
    run = await execute(db, doc, {})
    assert run.end_name == "default" and len(seen) == 1 and proxied.connects == []


async def test_the_http_tool_pins_the_address_while_the_setting_is_empty(
    db: AsyncEngine, monkeypatch: pytest.MonkeyPatch, proxy: Proxy
) -> None:
    from tuvl.webhooks import guard

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200)

    async def resolved(host_: str, port: int, *, allow_private: bool = False) -> list[str]:
        return ["93.184.216.34"]

    shared = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr("tuvl.core.infra.http_client.get_http_client", lambda timeout=30.0: shared)
    monkeypatch.setattr(guard, "resolve", resolved)
    monkeypatch.setenv("HTTPS_PROXY", proxy.url)
    monkeypatch.setattr(settings, "tuvl_outbound_proxy", "")
    doc = workflow(_echo_agent(url="https://{{ host }}/refunds"), {"host": "str"}, HTTP_ENDS)
    run = await execute(db, doc, {"host": "api.partner.test"})
    assert run.end_name == "default"
    assert seen[0].url.host == "93.184.216.34" and proxy.connects == []
