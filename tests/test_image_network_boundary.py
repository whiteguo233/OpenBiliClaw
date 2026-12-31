"""SSRF regressions at the real shared cover-fetch entry point."""

from __future__ import annotations

import asyncio
import socket
import ssl
from typing import Any

import httpcore
import httpx
import pytest

from openbiliclaw.runtime import image_cache
from openbiliclaw.runtime import image_network as network


@pytest.fixture(autouse=True)
def isolated_network_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("openbiliclaw.network._outbound_mode", "direct")
    monkeypatch.setattr("openbiliclaw.network._outbound_proxy", None)


@pytest.mark.parametrize("host", ["pic1.zhimg.com", "pica.zhimg.com", "picx.zhimg.com"])
async def test_zhihu_cover_bypasses_overseas_proxy_and_doh(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setattr(
        "openbiliclaw.network.outbound_httpx_kwargs",
        lambda: pytest.fail("Domestic CDN consulted overseas policy"),
    )

    def resolve(name: str, *args: Any, **kwargs: Any) -> list[Any]:
        assert name == host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        assert request.url.host == host
        assert request.extensions["image_proxy"] is None
        assert request.extensions["image_addresses"] == ("1.1.1.1",)
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"demo")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    assert await image_cache.fetch_cover_bytes(f"https://{host}/a.jpg") == (b"demo", "image/jpeg")


@pytest.mark.parametrize("mode", ["system", "custom"])
@pytest.mark.parametrize("host", ["pic1.zhimg.com", "i2.hdslb.com"])
async def test_synthetic_dns_uses_proxy_only_for_verification_of_direct_cover(
    monkeypatch: pytest.MonkeyPatch, mode: str, host: str
) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr("openbiliclaw.network._outbound_mode", mode)
    monkeypatch.setattr("openbiliclaw.network._outbound_proxy", proxy)
    monkeypatch.setattr(network, "getproxies", lambda: {"https": proxy})
    monkeypatch.setattr(network, "proxy_bypass", lambda name: False)
    resolved: list[str] = []
    queries: list[int] = []
    client_class = httpx.AsyncClient

    def resolve(name: str, *args: Any, **kwargs: Any) -> list[Any]:
        resolved.append(name)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
            for ip in ["198.18.0.6", "198.19.255.254"]
        ]

    def client(**kwargs: Any) -> httpx.AsyncClient:
        if "transport" not in kwargs:
            assert kwargs.pop("proxy") == proxy
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client_class(**kwargs)

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        if request.url.host == host:
            assert request.extensions["image_proxy"] is None
            assert request.extensions["image_addresses"] == ("1.1.1.1",)
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"demo")
        assert request.url.host == "1.1.1.1" and request.url.params["name"] == host
        assert "token" not in str(request.url) and "cookie" not in request.headers
        kind = int(request.url.params["type"])
        queries.append(kind)
        return httpx.Response(
            200,
            request=request,
            json={
                "Status": 0,
                "TC": False,
                "Question": [{"name": host, "type": kind}],
                "Answer": [{"type": 1, "data": "1.1.1.1"}] if kind == 1 else [],
            },
        )

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(client_class, "send", send)
    assert await image_cache.fetch_cover_bytes(f"https://{host}/a.jpg?token=123") == (
        b"demo",
        "image/jpeg",
    )
    assert resolved == [host] and queries == [1, 28]


@pytest.mark.parametrize(
    ("mode", "bypass", "answers"),
    [
        ("system", False, []),
        ("system", False, ["198.18.1.1", "93.184.215.14"]),
        ("system", False, ["198.18.1.1", "10.0.0.1"]),
        ("system", False, ["127.0.0.1"]),
        ("system", False, ["192.168.0.1"]),
        ("direct", False, ["198.18.1.1"]),
        ("system", True, ["198.18.1.1"]),
        ("custom", True, ["198.18.1.1"]),
    ],
)
async def test_direct_cover_rejects_invalid_dns_or_unapproved_proxy_without_sending(
    monkeypatch: pytest.MonkeyPatch, mode: str, bypass: bool, answers: list[str]
) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr("openbiliclaw.network._outbound_mode", mode)
    monkeypatch.setattr("openbiliclaw.network._outbound_proxy", proxy)
    monkeypatch.setattr(network, "getproxies", lambda: {"https": proxy})
    monkeypatch.setattr(network, "proxy_bypass", lambda host: bypass)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in answers],
    )
    monkeypatch.setattr(httpx.AsyncClient, "send", lambda *a, **kw: pytest.fail("No requests"))
    with pytest.raises(image_cache.CoverFetchError) as error:
        await image_cache.fetch_cover_bytes("https://pic1.zhimg.com/a.jpg")
    assert error.value.status_code == 403


@pytest.mark.parametrize("mode", ["system", "custom"])
async def test_fake_ip_absolute_host_respects_no_proxy(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    proxy = "http://127.0.0.1:7897"
    monkeypatch.setattr("openbiliclaw.network._outbound_mode", mode)
    monkeypatch.setattr("openbiliclaw.network._outbound_proxy", proxy)
    monkeypatch.setattr(network, "getproxies", lambda: {"https": proxy})
    monkeypatch.setattr(network, "proxy_bypass", lambda host: host == "pic1.zhimg.com")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.7", 443))],
    )
    monkeypatch.setattr(httpx.AsyncClient, "send", lambda *a, **kw: pytest.fail("No requests"))
    with pytest.raises(image_cache.CoverFetchError) as error:
        await image_cache.fetch_cover_bytes("https://pic1.zhimg.com./a.jpg")
    assert error.value.status_code == 403


@pytest.mark.parametrize("failure", ["timeout", "connect", "rate_limit", "unavailable"])
async def test_proxy_cover_retries_both_dns_families_within_one_budget(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    proxy = "http://127.0.0.1:7897"
    queries: list[tuple[str, int]] = []
    hosts = {"1.1.1.1": "/dns-query", "dns.google": "/resolve"}
    both_started = asyncio.Event()

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        host = request.url.host
        if host == "i.ytimg.com":
            assert request.extensions["image_proxy"] == proxy
            assert request.extensions["image_addresses"] == ("1.1.1.1", "2606:4700:4700::1111")
            return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"demo")
        assert request.url.path == hosts[host]
        assert request.url.params["name"] == "i.ytimg.com"
        assert "secret" not in str(request.url)
        assert "cookie" not in request.headers and "authorization" not in request.headers
        kind = int(request.url.params["type"])
        queries.append((host, kind))
        if host == "1.1.1.1":
            if failure == "timeout":
                await asyncio.Event().wait()
            if failure == "connect":
                raise httpx.ConnectError("unreachable")
            return httpx.Response(429 if failure == "rate_limit" else 503, request=request)
        assert request.url.params["edns_client_subnet"] == "0.0.0.0/0"
        if kind == 28:
            both_started.set()
        await both_started.wait()
        return httpx.Response(
            200,
            request=request,
            json={
                "Status": 0,
                "TC": False,
                "Question": [{"name": "i.ytimg.com.", "type": kind}],
                "Answer": [
                    {"type": kind, "data": "1.1.1.1" if kind == 1 else "2606:4700:4700::1111"}
                ],
            },
        )

    monkeypatch.setattr(network, "_DNS_TIMEOUT_SECONDS", 0.4)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("No local DNS"))
    monkeypatch.setattr(image_cache, "image_proxy_for_host", lambda *a, **kw: proxy)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    async with asyncio.timeout(1):
        assert await image_cache.fetch_cover_bytes(
            "https://i.ytimg.com/secret.jpg?token=secret"
        ) == (b"demo", "image/jpeg")
    assert queries == [(host, kind) for host in hosts for kind in (1, 28)]


@pytest.mark.parametrize("fallback", ["private", "timeout", "wrong_question", "disabled"])
async def test_proxy_dns_never_uses_an_unverified_address_or_an_unapproved_provider(
    monkeypatch: pytest.MonkeyPatch, fallback: str
) -> None:
    queried: set[str] = set()

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        queried.add(request.url.host)
        if request.url.host == "1.1.1.1" or fallback == "timeout":
            raise httpx.ConnectTimeout("unavailable")
        kind = int(request.url.params["type"])
        return httpx.Response(
            200,
            request=request,
            json={
                "Status": 0,
                "TC": False,
                "Question": [
                    {
                        "name": "bad.example" if fallback == "wrong_question" else "i.ytimg.com",
                        "type": kind,
                    }
                ],
                "Answer": [{"type": 1, "data": "127.0.0.1" if fallback == "private" else "1.1.1.1"}]
                if kind == 1
                else [],
            },
        )

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("No local DNS"))
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises((network.UnsafeImageAddressError, httpx.HTTPError)):
        await network.resolve_public_addresses(
            "i.ytimg.com", proxy="http://127.0.0.1:7897", allow_cdn_fallback=fallback != "disabled"
        )
    assert queried == ({"1.1.1.1"} if fallback == "disabled" else {"1.1.1.1", "dns.google"})


@pytest.mark.parametrize("suffix", ["", "."])
async def test_proxied_cover_resolves_through_proxy_without_using_poisoned_local_dns(
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    sent: list[str] = []

    def poisoned(*args: Any, **kwargs: Any) -> list[Any]:
        pytest.fail("Proxied CDN must not use the poisoned/fake-IP system resolver")

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        sent.append(request.url.host)
        if request.url.host == "1.1.1.1":
            kind = int(request.url.params["type"])
            return httpx.Response(
                200,
                request=request,
                json={
                    "Status": 0,
                    "TC": False,
                    "Question": [{"name": "media.cdninstagram.com" + suffix, "type": kind}],
                    "Answer": [
                        {
                            "name": "media.cdninstagram.com.",
                            "type": kind,
                            "data": "157.240.209.63"
                            if kind == 1
                            else "2a03:2880:f10b:83:face:b00c:0:25de",
                        }
                    ],
                },
            )
        assert request.extensions["image_addresses"] == (
            "157.240.209.63",
            "2a03:2880:f10b:83:face:b00c:0:25de",
        )
        assert request.extensions["image_proxy"] == "http://127.0.0.1:7897"
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"demo")

    monkeypatch.setattr(socket, "getaddrinfo", poisoned)
    monkeypatch.setattr(network, "getproxies", lambda: {"https": "http://127.0.0.1:7897"})
    monkeypatch.setattr(network, "proxy_bypass", lambda host: False)
    monkeypatch.setattr("openbiliclaw.network.outbound_httpx_kwargs", lambda: {"trust_env": True})
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    assert await image_cache.fetch_cover_bytes("https://media.cdninstagram.com/a.jpg") == (
        b"demo",
        "image/jpeg",
    )
    assert sent == ["1.1.1.1", "1.1.1.1", "media.cdninstagram.com"]


@pytest.mark.parametrize(
    "bad",
    [
        "private",
        "mixed",
        "private_ipv6",
        "timeout_and_private",
        "wrong_question",
        "truncated",
        "nxdomain",
        "boolean_status",
        "oversized",
        "malformed",
        "redirect",
        "empty",
    ],
)
async def test_proxy_dns_fails_closed_without_local_or_hostname_fallback(
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    client_class = httpx.AsyncClient
    queried: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "1.1.1.1" and request.url.path == "/dns-query"
        assert "cookie" not in request.headers and "authorization" not in request.headers
        assert "user-agent" not in request.headers
        queried.append(str(request.url.params["type"]))
        kind = int(request.url.params["type"])
        data: dict[str, Any] = {
            "Status": 0,
            "TC": False,
            "Question": [{"name": "media.cdninstagram.com", "type": kind}],
            "Answer": [{"type": 1, "data": "157.240.209.63"}],
        }
        if bad == "redirect":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/"})
        if bad == "oversized":
            return httpx.Response(200, content=b"x" * 65537)
        if bad == "malformed":
            return httpx.Response(200, content=b"not-json")
        if bad == "private":
            data["Answer"] = [{"type": 1, "data": "127.0.0.1"}]
        if bad == "mixed":
            data["Answer"].append({"type": 1, "data": "169.254.169.254"})
        if bad == "timeout_and_private" and kind == 1:
            raise httpx.ConnectTimeout("primary unavailable")
        if bad in {"private_ipv6", "timeout_and_private"} and kind == 28:
            data["Answer"] = [{"type": 28, "data": "::ffff:127.0.0.1"}]
        if bad == "wrong_question":
            data["Question"][0]["name"] = "unrelated.example"
        if bad == "truncated":
            data["TC"] = True
        if bad == "nxdomain":
            data["Status"] = 3
        if bad == "boolean_status":
            data["Status"] = False
        if bad == "empty":
            data["Answer"] = []
        return httpx.Response(200, json=data)

    def client(**kwargs: Any) -> httpx.AsyncClient:
        assert kwargs.pop("proxy") == "http://127.0.0.1:7897"
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client_class(transport=httpx.MockTransport(reply), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("No DNS fallback"))
    with pytest.raises((network.UnsafeImageAddressError, httpx.HTTPError)):
        await network.resolve_public_addresses(
            "media.cdninstagram.com", proxy="http://127.0.0.1:7897", allow_cdn_fallback=True
        )
    assert 1 <= len(queried) <= 2


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "198.18.0.1"])
async def test_allowed_hostname_cannot_connect_to_nonpublic_ip(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    sent: list[str] = []

    def resolve(*args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=b"x")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(image_cache.CoverFetchError) as error:
        await image_cache.fetch_cover_bytes("https://media.cdninstagram.com/image.jpg")
    assert error.value.status_code == 403
    assert sent == []


@pytest.mark.parametrize(
    "address",
    [
        "::1",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "64:ff9b::a00:1",
        "2002:7f00:1::",
        "2001::1",
        "0.0.0.0",
        "224.0.0.1",
        "100.64.0.1",
        "192.0.2.1",
        "2001:db8::1",
        "255.255.255.255",
    ],
)
def test_special_address_ranges_are_not_public(address: str) -> None:
    assert not network.is_public_address(address)


class Stream(httpcore.AsyncNetworkStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks
        self.writes: list[bytes] = []
        self.names: list[str | None] = []
        self.closed = False

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        if len(chunk) > max_bytes:
            self.chunks.insert(0, chunk[max_bytes:])
        return chunk[:max_bytes]

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.writes.append(buffer)

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> Stream:
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        self.names.append(server_hostname)
        return self

    async def aclose(self) -> None:
        self.closed = True


_IMAGE = b"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: 4\r\n\r\ndemo"


async def test_repeated_covers_reuse_default_tls_context_but_revalidate_and_close_each_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    cached_factory = getattr(network, "_cached_default_ssl_context", None)
    if cached_factory is not None:
        cached_factory.cache_clear()
    contexts: list[ssl.SSLContext] = []
    original_factory = httpx.create_ssl_context
    resolutions: list[str] = []
    streams: list[Stream] = []

    def create_context(*args: Any, **kwargs: Any) -> ssl.SSLContext:
        context = original_factory(*args, **kwargs)
        contexts.append(context)
        return context

    def resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        resolutions.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]

    async def connect(_self: Any, host: str, port: int, **kwargs: Any) -> Stream:
        assert (host, port) == ("1.1.1.1", 443)
        stream = Stream([_IMAGE])
        streams.append(stream)
        return stream

    monkeypatch.setattr(httpx, "create_ssl_context", create_context)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    for index in range(2):
        assert await image_cache.fetch_cover_bytes(f"https://i0.hdslb.com/{index}.jpg") == (
            b"demo",
            "image/jpeg",
        )
    assert len(contexts) == 1
    assert contexts[0].verify_mode == ssl.CERT_REQUIRED and contexts[0].check_hostname
    assert resolutions == ["i0.hdslb.com", "i0.hdslb.com"]
    assert len(streams) == 2
    assert all(stream.closed and stream.names == ["i0.hdslb.com"] for stream in streams)


@pytest.mark.parametrize(
    "proxy",
    [
        None,
        "http://127.0.0.1:7897",
        "https://127.0.0.1:7897",
        "socks5://127.0.0.1:7897",
        "socks5h://127.0.0.1:7897",
    ],
)
async def test_real_transport_pins_destination_and_keeps_tls_and_host(
    monkeypatch: pytest.MonkeyPatch, proxy: str | None
) -> None:
    connections: list[tuple[str, int]] = []
    resolutions: list[str] = []
    handshake = (
        [b"\x05\x00", b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00"]
        if proxy and proxy.startswith("socks")
        else [b"HTTP/1.1 200 Connection established\r\n\r\n"]
        if proxy
        else []
    )
    stream = Stream([*handshake, _IMAGE])

    def resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        resolutions.append(host)
        # Rebinding on a second lookup would be private. The dialer must only
        # see the numeric first answer, never perform that second hostname lookup.
        ip = "1.1.1.1" if len(resolutions) == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))]

    async def connect(_self: Any, host: str, port: int, **kwargs: Any) -> Stream:
        connections.append((host, port))
        return stream

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)

    async def proxy_resolve(
        host: str, selected_proxy: str, *, allow_cdn_fallback: bool
    ) -> tuple[str, ...]:
        assert allow_cdn_fallback
        assert selected_proxy == proxy
        return await network.resolve_public_addresses(host)

    monkeypatch.setattr(network, "_resolve_proxy_addresses", proxy_resolve)
    monkeypatch.setattr(image_cache, "image_proxy_for_host", lambda *args, **kwargs: proxy)
    assert await image_cache.fetch_cover_bytes("https://media.cdninstagram.com/a.jpg") == (
        b"demo",
        "image/jpeg",
    )
    assert resolutions == ["media.cdninstagram.com"]
    assert connections == [("127.0.0.1", 7897)] if proxy else connections == [("1.1.1.1", 443)]
    assert stream.names[-1] == "media.cdninstagram.com"
    assert b"Host: media.cdninstagram.com" in b"".join(stream.writes)
    if proxy and proxy.startswith("http"):
        assert stream.writes[0].startswith(b"CONNECT 1.1.1.1:443 HTTP/1.1")
    if proxy and proxy.startswith("socks"):
        assert stream.writes[1] == b"\x05\x01\x00\x01\x01\x01\x01\x01\x01\xbb"
    assert stream.closed


async def test_redirect_rechecks_dns_and_never_connects_private_hop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[str] = []
    resolved: list[str] = []

    def resolve(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        resolved.append(host)
        ips = ["1.1.1.1"] if host == "media.cdninstagram.com" else ["1.1.1.1", "10.0.0.1"]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ips]

    async def send(_self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        sent.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://other.fbcdn.net/a.jpg"})

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    with pytest.raises(image_cache.CoverFetchError) as error:
        await image_cache.fetch_cover_bytes("https://media.cdninstagram.com/a.jpg")
    assert error.value.status_code == 403
    assert sent == ["media.cdninstagram.com"]
    assert resolved == ["media.cdninstagram.com", "other.fbcdn.net"]


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("mode", ["direct", "system", "custom"])
def test_original_host_owns_proxy_policy(
    monkeypatch: pytest.MonkeyPatch, direct: bool, mode: str
) -> None:
    from openbiliclaw import network as policy

    monkeypatch.setattr(policy, "_outbound_mode", mode)
    monkeypatch.setattr(policy, "_outbound_proxy", "http://127.0.0.1:9998")
    monkeypatch.setattr(network, "getproxies", lambda: {"https": "http://127.0.0.1:9999"})
    monkeypatch.setattr(network, "proxy_bypass", lambda host: False)
    result = network.image_proxy_for_host("media.cdninstagram.com", direct=direct)
    expected = (
        None
        if direct or mode == "direct"
        else ("http://127.0.0.1:9998" if mode == "custom" else "http://127.0.0.1:9999")
    )
    assert result == expected


@pytest.mark.parametrize(
    "url", ["https://media.cdninstagram.com:22/x", "https://media.fbcdn.net:8443/x"]
)
async def test_nonstandard_ports_rejected_without_dns(url: str) -> None:
    with pytest.raises(image_cache.CoverFetchError) as error:
        await image_cache.fetch_cover_bytes(url)
    assert error.value.status_code == 400
