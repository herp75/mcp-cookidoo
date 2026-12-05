"""
The Cookidoo session uses the HTTP proxy from the environment, and failed calls name the
network error and host without secrets. Offline: the "internet" here is a local proxy that
records what it is asked for and refuses everything.
"""

import asyncio
import socket

import aiohttp
import pytest
from aiohttp import ClientResponseError, RequestInfo
from cookidoo_api import CookidooAuthException
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

import cookidoo_service
from cookidoo_service import CookidooService, CookidooSettings
from security import network_cause, tool_error

EMAIL = "proxy-test@example.com"
PASSWORD = "fake-password-for-proxy-0001"
PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")
CIAM = "ciam.prod.cookidoo.vorwerk-digital.com"


class Recorder:
    """A local TCP server that records each request line and answers with a fixed reply."""

    def __init__(self, reply: bytes):
        self.reply = reply
        self.lines: list[str] = []
        self.server: asyncio.Server | None = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            self.lines.append(head.split(b"\r\n", 1)[0].decode())
            writer.write(self.reply)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def __aenter__(self) -> "Recorder":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc):
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    @property
    def url(self) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"


def proxy() -> Recorder:
    return Recorder(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")


def web() -> Recorder:
    return Recorder(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")


@pytest.fixture
def offline(monkeypatch):
    """Real aiohttp sessions, but name lookups fail: a request that skips the proxy can't leave."""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cookidoo_service, "ClientSession", aiohttp.ClientSession)
    real = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise socket.gaierror(socket.EAI_NONAME, f"offline test: no lookup of {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)


def test_session_reads_the_proxy_from_the_environment(monkeypatch):
    made = []

    class Recording:
        def __init__(self, *args, **kwargs):
            made.append(kwargs)

    monkeypatch.setattr(cookidoo_service, "ClientSession", Recording)
    cookidoo_service.new_session()
    assert made[0]["trust_env"] is True
    # Default TLS verification: no connector, ssl or SSLContext of our own
    assert not {"connector", "ssl", "verify_ssl", "ssl_context"} & made[0].keys()


async def test_login_goes_through_the_proxy(offline, monkeypatch):
    async with proxy() as p:
        monkeypatch.setenv("HTTPS_PROXY", p.url)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
        service = CookidooService(
            CookidooSettings(email=EMAIL, password=PASSWORD, country="ch", language="de-CH")
        )
        try:
            with pytest.raises(Exception) as caught:
                await service.login()
        finally:
            await service.close()

    # The first login request is the OIDC discovery on Vorwerk's login host
    assert p.lines == [f"CONNECT {CIAM}:443 HTTP/1.1"]
    message = str(tool_error("Connection failed", caught.value))
    assert f"ClientHttpProxyError to {CIAM}:443" in message
    assert EMAIL not in message and PASSWORD not in message


async def test_no_proxy_hosts_are_reached_directly(offline, monkeypatch):
    async with proxy() as p, web() as site:
        monkeypatch.setenv("HTTPS_PROXY", p.url)
        monkeypatch.setenv("HTTP_PROXY", p.url)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")
        async with cookidoo_service.new_session() as session, session.get(site.url) as response:
            assert await response.text() == "ok"
    assert site.lines == ["GET / HTTP/1.1"]
    assert p.lines == []


async def test_without_no_proxy_local_requests_use_the_proxy(offline, monkeypatch):
    """The control for the test above: the same request does go to the proxy."""
    async with proxy() as p, web() as site:
        monkeypatch.setenv("HTTP_PROXY", p.url)
        async with cookidoo_service.new_session() as session, session.get(site.url) as response:
            assert response.status == 403
        target = site.url
    assert len(p.lines) == 1 and p.lines[0].startswith(f"GET {target}")
    assert site.lines == []


async def test_timeouts_name_their_host(offline):
    """A timeout carries no host itself: the session's trace adds it."""

    async def never_answers(reader, writer):
        await asyncio.sleep(5)
        writer.close()

    server = await asyncio.start_server(never_answers, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with cookidoo_service.new_session() as session:
            with pytest.raises(TimeoutError) as caught:
                await session.get(
                    f"http://127.0.0.1:{port}/", timeout=aiohttp.ClientTimeout(total=0.2)
                )
    finally:
        server.close()
    error = RuntimeError("Authentication failed due to connection timeout.")
    error.__cause__ = caught.value
    assert network_cause(error) == f"{type(caught.value).__name__} to 127.0.0.1:{port}"


def test_network_cause_shows_only_class_and_host():
    url = URL(f"https://cookidoo.ch/profile/de-CH/login?email={EMAIL}&password={PASSWORD}")
    info = RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
    error = RuntimeError("wrapped")
    error.__cause__ = ClientResponseError(info, (), status=502, message=f"bad {EMAIL}")
    assert network_cause(error) == "ClientResponseError to cookidoo.ch:443"
    message = str(tool_error("Search failed", error))
    assert message == "Search failed: wrapped (ClientResponseError to cookidoo.ch:443)"


def test_errors_without_a_network_cause_are_unchanged():
    assert network_cause(ValueError("bad id")) is None
    assert str(tool_error("Search failed", ValueError("bad id"))) == "Search failed: bad id"


def test_refused_logins_get_no_network_cause():
    """Refused credentials are not a network error: no cause is added."""
    assert network_cause(CookidooAuthException("Cookidoo rejected the email or password")) is None
