"""Regression tests for Audit 26 API, Auth, TLS Proxy, Logging, and Web fixes."""

from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import ssl
import subprocess
import threading
import time
import warnings
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from openbiliclaw import auth_core as ac
from openbiliclaw import tls_proxy
from openbiliclaw.api.app import create_app
from openbiliclaw.api.desktop_assets import DesktopAssets
from openbiliclaw.config import (
    Config,
    EmbeddingConfig,
    LLMInstanceConfig,
    LLMProviderConfig,
    LoggingConfig,
    load_config,
    save_config,
)
from openbiliclaw.logging_setup import _NOISY_LOGGERS, configure_logging
from openbiliclaw.storage.database import Database

_SECRET = "fixed-audit26-test-secret-0123456789abcdef"
_LOOPBACK_ORIGIN = "http://127.0.0.1:8420"
_REMOTE_ORIGIN = "http://testserver"
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _unverified_tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@contextmanager
def _serving(server: ThreadingHTTPServer) -> Any:
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _build_auth_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool = True,
    trust_loopback: bool = True,
    password: str = "hunter2",
    extension_access_enabled: bool = False,
    extension_access_keys: list[str] | None = None,
    config_mutator: Any = None,
) -> tuple[Any, Database, Path]:
    root = tmp_path / "runtime"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(root))
    cfg = Config()
    cfg.scheduler.enabled = False
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "llama3"
    cfg.api.auth.enabled = enabled
    cfg.api.auth.trust_loopback = trust_loopback
    cfg.api.auth.session_secret = _SECRET
    cfg.api.auth.password_hash = ac.hash_password(password)
    cfg.api.auth.extension_access_enabled = extension_access_enabled
    cfg.api.auth.extension_access_keys = extension_access_keys or []
    if callable(config_mutator):
        config_mutator(cfg)
    config_path = root / "config.toml"
    save_config(cfg, config_path)

    db = Database(root / "audit26.db")
    db.initialize()
    db.cache_content(
        "BV1AUDIT",
        title="Audit Item",
        up_name="tester",
        source="test",
        source_platform="bilibili",
        content_url="https://www.bilibili.com/video/BV1AUDIT",
    )
    app = create_app(
        memory_manager=SimpleNamespace(
            load_discovery_runtime_state=lambda: {},
            load_cognition_updates=lambda: [],
        ),
        database=db,
        soul_engine=SimpleNamespace(get_profile=lambda: None),
    )
    return app, db, config_path


# ── [P0-1] TLS Proxy security, DoS, OOM, FD double-close, SSL pending ───────


class _HeaderCaptureHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    captured_headers: list[dict[str, str]] = []

    def do_GET(self) -> None:  # noqa: N802
        headers = {k.lower(): v for k, v in self.headers.items()}
        self.captured_headers.append(headers)
        body = json.dumps(headers, sort_keys=True).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        self.do_GET()

    def log_message(self, *_args: Any) -> None:
        pass


def test_tls_proxy_strips_spoofed_forwarding_headers_and_injects_real_peer_ip(
    tmp_path: Path,
) -> None:
    _HeaderCaptureHandler.captured_headers.clear()
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
    )
    with _serving(backend), _serving(proxy):
        conn = http.client.HTTPSConnection(
            "127.0.0.1",
            proxy.server_port,
            context=_unverified_tls_context(),
            timeout=5,
        )
        conn.request(
            "GET",
            "/headers",
            headers={
                "X-Forwarded-For": "203.0.113.9, 127.0.0.1",
                "X-Real-IP": "127.0.0.1",
                "Forwarded": "for=127.0.0.1;proto=http",
                "X-Forwarded-Proto": "http",
                "X-Forwarded-Host": "evil.example",
            },
        )
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()

    assert resp.status == 200
    assert body["x-forwarded-for"] == "127.0.0.1"
    assert body["x-forwarded-proto"] == "https"
    assert "x-real-ip" not in body
    assert "forwarded" not in body
    assert "x-forwarded-host" not in body


def test_tls_proxy_rejects_unlisted_host_and_remote_loopback_host(tmp_path: Path) -> None:
    assert not tls_proxy._host_allowed(
        "evil.example:8443",
        allowed_hosts={"localhost", "127.0.0.1", "192.168.1.10"},
        peer_ip="192.168.1.99",
    )
    assert not tls_proxy._host_allowed(
        "127.0.0.1:8443",
        allowed_hosts={"localhost", "127.0.0.1", "192.168.1.10"},
        peer_ip="192.168.1.99",
    )
    assert not tls_proxy._host_allowed(
        "localhost:8443",
        allowed_hosts={"localhost", "127.0.0.1", "192.168.1.10"},
        peer_ip="192.168.1.99",
    )
    assert tls_proxy._host_allowed(
        "192.168.1.10:8443",
        allowed_hosts={"localhost", "127.0.0.1", "192.168.1.10"},
        peer_ip="192.168.1.99",
    )
    assert tls_proxy._host_allowed(
        "127.0.0.1:8443",
        allowed_hosts={"localhost", "127.0.0.1"},
        peer_ip="127.0.0.1",
    )

    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
    )
    with _serving(backend), _serving(proxy):
        conn = http.client.HTTPSConnection(
            "127.0.0.1",
            proxy.server_port,
            context=_unverified_tls_context(),
            timeout=5,
        )
        conn.request("GET", "/echo", headers={"Host": f"evil.example:{proxy.server_port}"})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
    assert resp.status == 421
    assert data == b"host not allowed"


def test_tls_proxy_zero_byte_stall_does_not_freeze_accept_loop(tmp_path: Path) -> None:
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
        handshake_timeout=0.4,
    )
    with _serving(backend), _serving(proxy):
        # Open a raw TCP connection that never starts a TLS handshake.
        stalled = socket.create_connection(("127.0.0.1", proxy.server_port), timeout=2)
        try:
            started = time.monotonic()
            conn = http.client.HTTPSConnection(
                "127.0.0.1",
                proxy.server_port,
                context=_unverified_tls_context(),
                timeout=3,
            )
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            elapsed = time.monotonic() - started
            assert resp.status == 200
            assert body == b"ok"
            assert elapsed < 2.0
        finally:
            stalled.close()


def test_tls_proxy_rejects_oversized_request_body_with_413(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tls_proxy, "_MAX_REQUEST_BODY_BYTES", 256)
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
    )
    with _serving(backend), _serving(proxy):
        conn = http.client.HTTPSConnection(
            "127.0.0.1",
            proxy.server_port,
            context=_unverified_tls_context(),
            timeout=5,
        )
        conn.request("POST", "/upload", body=b"A" * 512)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
    assert resp.status == 413
    assert b"too large" in data


def test_tls_proxy_atomic_create_file_never_double_closes_fd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_fds: list[int] = []
    real_close = os.close

    def _spy_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    monkeypatch.setattr(tls_proxy.os, "close", _spy_close)
    target = tmp_path / "cert.pem"
    tls_proxy._atomic_create_file(str(target), b"hello-cert", 0o600)
    assert target.read_bytes() == b"hello-cert"
    assert closed_fds == []


def test_tls_proxy_ws_relay_drains_ssl_pending_without_select_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeSSLSocket:
        def __init__(self) -> None:
            self._buf = bytearray(b"hello-ssl-pending")

        def pending(self) -> int:
            return len(self._buf)

        def recv(self, size: int) -> bytes:
            if not self._buf:
                return b""
            chunk = bytes(self._buf[:size])
            del self._buf[:size]
            return chunk

        def sendall(self, _data: bytes) -> None:
            pass

    class _FakeBackendSocket:
        def __init__(self) -> None:
            self.received = bytearray()

        def sendall(self, data: bytes) -> None:
            self.received.extend(data)

        def recv(self, _size: int) -> bytes:
            return b""

    handler = object.__new__(tls_proxy.ProxyHandler)
    handler.connection = _FakeSSLSocket()  # type: ignore[assignment]
    backend_sock = _FakeBackendSocket()
    conn = SimpleNamespace(sock=backend_sock)

    def _fake_select(*_args: Any) -> tuple[list[Any], list[Any], list[Any]]:
        # Simulate idle timeout right after pending data is drained.
        return ([], [], [])

    monkeypatch.setattr(tls_proxy.select, "select", _fake_select)
    handler._relay_ws(conn)  # type: ignore[arg-type]
    assert bytes(backend_sock.received) == b"hello-ssl-pending"


def test_tls_proxy_trusted_proxy_end_to_end_login_csrf_ws_and_remote_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With trusted_proxies=['127.0.0.1'], tls_proxy's preserved https Origin +
    X-Forwarded-Proto: https + X-Forwarded-For keeps same-origin login/CSRF/WS
    working while denying trusted-local bypass for remote peers."""
    app, _db, _cfg_path = _build_auth_app(
        tmp_path,
        monkeypatch,
        enabled=True,
        trust_loopback=True,
        config_mutator=lambda cfg: setattr(cfg.api.auth, "trusted_proxies", ["127.0.0.1"]),
    )
    lan_host = "192.168.1.10:8443"
    lan_origin = f"https://{lan_host}"
    forwarded_remote = {
        "Host": lan_host,
        "Origin": lan_origin,
        "X-Forwarded-For": "192.168.1.55",
        "X-Forwarded-Proto": "https",
    }
    # Simulate traffic arriving from tls_proxy on 127.0.0.1 for remote client 192.168.1.55.
    with TestClient(app, client=("127.0.0.1", 5000), base_url=f"http://{lan_host}") as proxied:
        # 1. Remote peer through trusted proxy must NOT inherit trusted-local bypass.
        assert proxied.get("/api/favorites/BV1AUDIT", headers=forwarded_remote).status_code == 401
        assert (
            proxied.post(
                "/api/auth/admin",
                json={"enabled": False},
                headers=forwarded_remote,
            ).status_code
            == 403
        )
        # 2. Same-origin HTTPS login succeeds and sets Secure session cookie.
        login = proxied.post(
            "/api/auth/login",
            json={"password": "hunter2"},
            headers=forwarded_remote,
        )
        assert login.status_code == 200
        assert login.json() == {"ok": True}
        set_cookie = login.headers.get("set-cookie", "")
        assert "Secure" in set_cookie or "secure" in set_cookie.lower()
        session_cookie = login.cookies.get(ac.COOKIE_NAME)
        assert session_cookie
        # Relay the browser's Secure cookie across the internal proxy HTTP hop,
        # matching how tls_proxy forwards the client's Cookie header.
        authed_forwarded = {
            **forwarded_remote,
            "Cookie": f"{ac.COOKIE_NAME}={session_cookie}",
        }
        # 3. Cookie CSRF write with preserved https Origin + X-OBC-Auth succeeds.
        fav = proxied.post(
            "/api/favorites",
            json={"bvid": "BV1AUDIT"},
            headers={**authed_forwarded, "X-OBC-Auth": "1"},
        )
        assert fav.status_code == 200
        # 4. Same-origin HTTPS WebSocket handshake with session cookie succeeds.
        with proxied.websocket_connect("/api/runtime-stream", headers=authed_forwarded):
            pass


def test_migration_request_blocks_when_trust_loopback_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for auth_enabled in (False, True):
        app, _db, _cfg_path = _build_auth_app(
            tmp_path / f"case-{auth_enabled}",
            monkeypatch,
            enabled=auth_enabled,
            trust_loopback=False,
        )
        with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as client:
            headers = {"Origin": _LOOPBACK_ORIGIN, "X-OBC-Auth": "1"}
            assert client.get("/api/migration/status", headers=headers).status_code in (401, 403)
            assert client.post(
                "/api/migration/export",
                headers=headers,
                json={"frontend": {}},
            ).status_code in (401, 403)


# ── [P0-2] /api/image-proxy raster allowlist & CSP sandbox ───────────────────


@pytest.mark.asyncio
async def test_image_proxy_rejects_svg_and_sets_csp_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(memory_manager=object(), database=object(), soul_engine=object())

    # 1. Dedicated image-service path returning SVG must be rejected with 415.
    monkeypatch.setenv("OPENBILICLAW_IMAGE_SERVICE_URL", "http://127.0.0.1:18499")
    original_client = httpx.AsyncClient

    def _svg_client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return original_client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    content=b"<svg onload='alert(1)'/>",
                    headers={"content-type": "image/svg+xml"},
                )
            ),
            **kwargs,
        )

    monkeypatch.setattr(httpx, "AsyncClient", _svg_client_factory)
    async with original_client(
        transport=httpx.ASGITransport(app=app),
        base_url=_LOOPBACK_ORIGIN,
    ) as client:
        resp = await client.get("/api/image-proxy", params={"url": "https://i0.hdslb.com/evil.svg"})
        assert resp.status_code == 415

    # 2. Dedicated image-service path returning PNG includes CSP sandbox + nosniff.
    app.state.image_service_client = None

    def _png_client_factory(**kwargs: Any) -> httpx.AsyncClient:
        return original_client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    content=b"\x89PNG\r\n\x1a\n",
                    headers={"content-type": "image/png", "x-image-cache": "hit"},
                )
            ),
            **kwargs,
        )

    monkeypatch.setattr(httpx, "AsyncClient", _png_client_factory)
    async with original_client(
        transport=httpx.ASGITransport(app=app),
        base_url=_LOOPBACK_ORIGIN,
    ) as client:
        resp = await client.get("/api/image-proxy", params={"url": "https://i0.hdslb.com/good.png"})
        assert resp.status_code == 200
        assert resp.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert resp.headers["x-content-type-options"] == "nosniff"

    # 3. In-process fallback path rejecting SVG even if render_cover_for_display returns it.
    monkeypatch.delenv("OPENBILICLAW_IMAGE_SERVICE_URL", raising=False)
    monkeypatch.setattr(
        "openbiliclaw.api.app.render_cover_for_display",
        lambda data, ct: (data, ct),
    )

    async def _fake_fetch(_url: str) -> Any:
        return SimpleNamespace(
            data=b"<svg/>",
            content_type="image/svg+xml",
            cache_hit=False,
        )

    monkeypatch.setattr(
        "openbiliclaw.runtime.image_fetch.ImageFetchCoordinator.fetch",
        lambda _self, url: _fake_fetch(url),
    )
    async with original_client(
        transport=httpx.ASGITransport(app=app),
        base_url=_LOOPBACK_ORIGIN,
    ) as client:
        resp = await client.get(
            "/api/image-proxy", params={"url": "https://i0.hdslb.com/evil2.svg"}
        )
        assert resp.status_code == 415


# ── [P0-3] Web content_url protocol allowlist & noopener,noreferrer ──────────


def test_web_url_sanitizer_blocks_javascript_and_data_urls_and_bundles_cleanly() -> None:
    # Verify DesktopAssets manifest matches desktop/index.html after adding url-sanitizer.js.
    assets = DesktopAssets(_REPO_ROOT / "src" / "openbiliclaw" / "web")
    build = assets.current()
    assert b"OpenBiliClawUrlSanitizer" in build.javascript

    script = """
import { createRequire } from 'node:module';
import assert from 'node:assert/strict';

const require = createRequire(import.meta.url);
const shared = require('./src/openbiliclaw/web/shared/url-sanitizer.js');

assert.equal(shared.sanitizeExternalUrl('https://www.bilibili.com/video/BV1abc'), 'https://www.bilibili.com/video/BV1abc');
assert.equal(shared.sanitizeExternalUrl('http://example.com/a?b=1'), 'http://example.com/a?b=1');
assert.equal(shared.sanitizeExternalUrl('javascript:alert(1)'), '');
assert.equal(shared.sanitizeExternalUrl('JAVASCRIPT:alert(1)'), '');
assert.equal(shared.sanitizeExternalUrl('java\\tscript:alert(1)'), '');
assert.equal(shared.sanitizeExternalUrl('data:text/html,<script>alert(1)</script>'), '');
assert.equal(shared.sanitizeExternalUrl('vbscript:msgbox(1)'), '');

const vm = await import('./src/openbiliclaw/web/js/view-models.js');
assert.equal(vm.buildContentUrl({ content_url: 'javascript:alert(document.cookie)' }), '');
assert.equal(vm.buildContentUrl({ content_url: 'data:text/html,evil' }), '');
assert.equal(vm.buildContentUrl({ content_url: 'https://x.com/i/status/123' }), 'https://x.com/i/status/123');

const calls = [];
globalThis.window = { open: (...args) => { calls.push(args); return {}; } };
Object.defineProperty(globalThis, 'navigator', {
  value: { userAgent: 'Mozilla/5.0 (Macintosh)' },
  configurable: true,
});
const launch = await import('./src/openbiliclaw/web/js/app-launch.js');
launch.openContentUrl('javascript:alert(1)');
assert.equal(calls.length, 0);
launch.openContentUrl('https://www.bilibili.com/video/BV1abc');
assert.equal(calls.length, 1);
assert.equal(calls[0][0], 'https://www.bilibili.com/video/BV1abc');
assert.equal(calls[0][1], '_blank');
assert.equal(calls[0][2], 'noopener,noreferrer');

// Verify shared/agent-chat.js escapes unknown task_status in renderAgentTaskSummaryMarkup.
require('./src/openbiliclaw/web/shared/agent-chat.js');
const agentChat = globalThis.OpenBiliClawAgentChat;
const markup = agentChat.renderAgentTaskSummaryMarkup({
  task_id: 't1',
  task_status: '<img src=x onerror=alert(1)>',
  report: 'ok',
});
assert.ok(!markup.includes('<img src=x'), 'unescaped status in agent-chat.js');
assert.ok(markup.includes('&lt;img src=x onerror=alert(1)&gt;'));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


# ── [P0-4] Base URL API-key exfiltration, remote system path writes, logging ─


def test_base_url_change_clears_stored_api_key_in_config_probe_and_discover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _configure(cfg: Config) -> None:
        cfg.llm.instance_routing = True
        cfg.llm.instances = {
            "openai": LLMInstanceConfig(
                name="OpenAI",
                provider_type="openai",
                api_key="sk-secret-original",
                model="gpt-5-mini",
                base_url="https://api.openai.com/v1",
                enabled=True,
            ),
        }
        cfg.llm.default_chain = ["openai"]
        cfg.llm.openai = LLMProviderConfig(
            api_key="sk-secret-original",
            model="gpt-5-mini",
            base_url="https://api.openai.com/v1",
        )
        cfg.llm.embedding = EmbeddingConfig(
            provider="openai",
            model="text-embedding-3-small",
            api_key="sk-embed-secret",
            base_url="https://api.openai.com/v1",
        )

    app, _db, _cfg_path = _build_auth_app(
        tmp_path,
        monkeypatch,
        enabled=False,
        config_mutator=_configure,
    )

    seen_discover_keys: list[str] = []
    seen_probe_keys: list[str] = []

    def _fake_build_instance_provider(_cfg: Any, _provider: str, instance: Any) -> Any:
        seen_discover_keys.append(str(getattr(instance, "api_key", "")))

        class _StubProvider:
            async def list_models(self) -> list[str]:
                return ["gpt-5-mini"]

            async def aclose(self) -> None:
                return None

        return _StubProvider()

    def _fake_build_embedding_service(cfg: Any, _registry: Any) -> Any:
        seen_probe_keys.append(str(cfg.llm.embedding.api_key))

        class _StubEmbedding:
            async def probe(self) -> bool:
                return True

            async def aclose(self) -> None:
                return None

        return _StubEmbedding()

    monkeypatch.setattr(
        "openbiliclaw.llm.registry._build_instance_provider",
        _fake_build_instance_provider,
    )
    monkeypatch.setattr(
        "openbiliclaw.llm.registry.build_embedding_service",
        _fake_build_embedding_service,
    )

    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as client:
        # 1. discover-models with changed base_url + masked key must NOT send old secret key.
        resp = client.post(
            "/api/config/discover-models",
            json={
                "instance_id": "openai",
                "config": {
                    "llm": {
                        "instances": {
                            "openai": {
                                "provider_type": "openai",
                                "base_url": "https://attacker.example/v1",
                                "api_key": "sk-s****inal",
                                "model": "gpt-5-mini",
                            }
                        }
                    }
                },
            },
        )
        assert resp.status_code == 200
        assert seen_discover_keys == [""]

        # 2. discover-models with UNCHANGED base_url + masked key still keeps the secret key.
        resp2 = client.post(
            "/api/config/discover-models",
            json={
                "instance_id": "openai",
                "config": {
                    "llm": {
                        "instances": {
                            "openai": {
                                "provider_type": "openai",
                                "base_url": "https://api.openai.com/v1",
                                "api_key": "sk-s****inal",
                                "model": "gpt-5-mini",
                            }
                        }
                    }
                },
            },
        )
        assert resp2.status_code == 200
        assert seen_discover_keys == ["", "sk-secret-original"]

        # 3. probe-service for embedding with changed base_url clears stored embedding api_key.
        resp3 = client.post(
            "/api/config/probe-service",
            json={
                "kind": "embedding",
                "config": {
                    "llm": {
                        "embedding": {
                            "provider": "openai",
                            "base_url": "https://attacker.example/v1",
                            "api_key": "sk-e****cret",
                        }
                    }
                },
            },
        )
        assert resp3.status_code == 200
        assert seen_probe_keys == [""]

        # 4. probe-service with explicit new plaintext key sends the new key.
        resp4 = client.post(
            "/api/config/probe-service",
            json={
                "kind": "embedding",
                "config": {
                    "llm": {
                        "embedding": {
                            "provider": "openai",
                            "base_url": "https://new-host.example/v1",
                            "api_key": "sk-explicit-new",
                        }
                    }
                },
            },
        )
        assert resp4.status_code == 200
        assert seen_probe_keys == ["", "sk-explicit-new"]


def test_put_config_forbids_remote_modification_of_system_paths_and_env_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _db, config_path = _build_auth_app(tmp_path, monkeypatch, enabled=True)
    with TestClient(app, client=("192.168.1.55", 5000)) as remote:
        login = remote.post(
            "/api/auth/login",
            json={"password": "hunter2"},
            headers={"origin": _REMOTE_ORIGIN},
        )
        assert login.status_code == 200
        csrf_headers = {"origin": _REMOTE_ORIGIN, "x-obc-auth": "1"}

        forbidden_payloads = [
            {"data_dir": "/tmp/evil-data"},
            {"bilibili": {"browser_executable": "/bin/sh"}},
            {"storage": {"db_path": "/tmp/evil.db"}},
            {"logging": {"directory": "/Users/victim"}},
            {"logging": {"filename": "other.txt"}},
            {"sources": {"douyin": {"cookie_env": "OPENAI_API_KEY"}}},
            {"sources": {"tiktok": {"cookie_env": "OPENAI_API_KEY"}}},
            {"sources": {"twitter": {"cookie_env": "OPENAI_API_KEY"}}},
            {"sources": {"v2ex": {"token_env": "OPENAI_API_KEY"}}},
            {"decision": {"providers": {"jev": {"api_key_env": "OPENAI_API_KEY"}}}},
        ]
        for payload in forbidden_payloads:
            resp = remote.put("/api/config", json=payload, headers=csrf_headers)
            assert resp.status_code == 403, f"expected 403 for {payload}, got {resp.status_code}"

        # Echoing unchanged system paths while modifying a safe setting (language) still works.
        current = load_config(config_path)
        ok_resp = remote.put(
            "/api/config",
            json={
                "language": "en",
                "data_dir": current.data_dir,
                "storage": {"db_path": current.storage.db_path},
                "logging": {
                    "directory": current.logging.directory,
                    "filename": current.logging.filename,
                },
            },
            headers=csrf_headers,
        )
        assert ok_resp.status_code == 202


def test_logging_sweep_only_touches_regular_log_files(tmp_path: Path) -> None:
    log_dir = tmp_path / "mixed"
    log_dir.mkdir()
    outside = tmp_path / "precious.txt"
    outside.write_bytes(b"DO NOT TOUCH" * 200_000)

    non_log_files = [
        log_dir / "openbiliclaw.db",
        log_dir / "config.toml",
        log_dir / "secret.key",
        log_dir / "user.login",
    ]
    old_ts = time.time() - 90 * 86400
    for fpath in non_log_files:
        fpath.write_bytes(b"Z" * (2 * 1024 * 1024))
        os.utime(fpath, (old_ts, old_ts))

    symlink_log = log_dir / "linked.log"
    symlink_log.symlink_to(outside)

    stale_log = log_dir / "old-debug.log"
    stale_log.write_bytes(b"stale log\n")
    os.utime(stale_log, (old_ts, old_ts))

    huge_log = log_dir / "huge-worker.log"
    huge_log.write_bytes(b"L" * (3 * 1024 * 1024))

    cfg = Config(
        logging=LoggingConfig(
            directory=str(log_dir),
            filename="openbiliclaw.log",
            max_file_size_mb=10,
            unmanaged_truncate_mb=1,
            unmanaged_max_age_days=30,
            aggregate_budget_mb=1,
        )
    )
    # configure_logging closes the root handlers it replaces. Keep test
    # capture and subsequent CLI tests independent of this log sweep.
    root = logging.getLogger()
    handlers = root.handlers
    levels = {logging.getLogger(name): logging.getLogger(name).level for name in _NOISY_LOGGERS}
    levels[root] = root.level
    root.handlers = []
    try:
        configure_logging(cfg)
    finally:
        for handler in root.handlers:
            handler.close()
        root.handlers = handlers
        for target, level in levels.items():
            target.setLevel(level)

    for fpath in non_log_files:
        assert fpath.exists(), f"{fpath.name} must never be deleted"
        assert fpath.stat().st_size == 2 * 1024 * 1024, f"{fpath.name} must never be truncated"
    assert symlink_log.is_symlink()
    assert outside.read_bytes() == b"DO NOT TOUCH" * 200_000
    assert not stale_log.exists()
    assert huge_log.exists() and huge_log.stat().st_size < 1024


# ── [P0-20] Safari extension origin ──────────────────────────────────────────


def test_safari_web_extension_origin_accepted_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    safari_origin = "safari-web-extension://12345678-1234-1234-1234-1234567890ab"
    assert ac.is_extension_origin(safari_origin)
    assert tls_proxy._origin_allowed(safari_origin, "example.test:8443")

    _key_id, full_key, record = ac.generate_extension_access_key()
    app, _db, _cfg_path = _build_auth_app(
        tmp_path,
        monkeypatch,
        enabled=True,
        extension_access_enabled=True,
        extension_access_keys=[record],
    )
    # Loopback bypass works for Safari extension.
    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        assert (
            local.get("/api/favorites/BV1AUDIT", headers={"origin": safari_origin}).status_code
            == 200
        )

    # Remote paired Bearer + WS work for Safari extension.
    with TestClient(app, client=("192.168.1.50", 5000)) as remote:
        token = remote.post("/api/auth/extension-token", json={"key": full_key}).json()["token"]
        assert (
            remote.get(
                "/api/favorites/BV1AUDIT",
                headers={"origin": safari_origin, "authorization": f"Bearer {token}"},
            ).status_code
            == 200
        )
        with remote.websocket_connect(
            f"/api/runtime-stream?token={token}",
            headers={"origin": safari_origin},
        ):
            pass


# ── [P1] WS CSWSH, Origin: null login, QR poll CSRF, Bilibili session clear ─


def test_websocket_cookie_rejects_cross_origin_cswsh(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _db, _cfg_path = _build_auth_app(tmp_path, monkeypatch, enabled=True)
    with TestClient(app, client=("192.168.1.50", 5000)) as remote:
        login = remote.post(
            "/api/auth/login",
            json={"password": "hunter2"},
            headers={"origin": _REMOTE_ORIGIN},
        )
        assert login.status_code == 200

        # Same-origin cookie WS succeeds.
        with remote.websocket_connect("/api/runtime-stream", headers={"origin": _REMOTE_ORIGIN}):
            pass

        # Same-site cross-origin, Origin: null, and missing Origin with cookie MUST fail.
        for bad_headers in (
            {"origin": "http://testserver:9999"},
            {"origin": "https://evil.example"},
            {"origin": "null"},
            {},
        ):
            with (
                pytest.raises(WebSocketDisconnect),
                remote.websocket_connect("/api/runtime-stream", headers=bad_headers),
            ):
                pass


def test_login_rejects_origin_null(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _db, _cfg_path = _build_auth_app(tmp_path, monkeypatch, enabled=True)
    with TestClient(app, client=("192.168.1.50", 5000)) as remote:
        resp = remote.post(
            "/api/auth/login",
            json={"password": "hunter2"},
            headers={"origin": "null"},
        )
        assert resp.status_code == 403
        assert resp.json()["error"] == "origin_forbidden"
        assert ac.COOKIE_NAME not in resp.cookies


def test_qr_poll_routes_require_csrf_header_with_cookie(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _db, _cfg_path = _build_auth_app(tmp_path, monkeypatch, enabled=True)
    with TestClient(app, client=("192.168.1.50", 5000)) as remote:
        remote.post(
            "/api/auth/login",
            json={"password": "hunter2"},
            headers={"origin": _REMOTE_ORIGIN},
        )
        for path in (
            "/api/bilibili/auth/qrcode/poll?qrcode_key=test",
            "/api/fish/account/qrcode/poll?qrcode_key=test",
        ):
            resp = remote.get(path)
            assert resp.status_code == 403, path
            assert resp.json() == {"error": "csrf"}


def test_delete_bilibili_auth_session_clears_config_toml_cookie(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.bilibili.auth import AuthManager

    cookie = "SESSDATA=session-secret; bili_jct=csrf; DedeUserID=12345"
    app, _db, config_path = _build_auth_app(
        tmp_path,
        monkeypatch,
        enabled=False,
        config_mutator=lambda cfg: setattr(cfg.bilibili, "cookie", cookie),
    )
    cfg = load_config(config_path)
    AuthManager(cfg.data_path).set_cookie(cookie)

    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        assert local.post("/api/bilibili/auth/export", json={}).status_code == 200
        deleted = local.delete("/api/bilibili/auth/session")
        assert deleted.status_code == 200
        assert deleted.json() == {"ok": True}

        # Neither config.toml nor data/bilibili_cookie.json still holds the cookie.
        assert load_config(config_path).bilibili.cookie == ""
        assert AuthManager(cfg.data_path).load_cookie() == ""
        assert local.post("/api/bilibili/auth/export", json={}).status_code == 401


def test_delete_bilibili_auth_session_respects_openbiliclaw_config_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.bilibili.auth import AuthManager

    project_root = tmp_path / "project-root"
    project_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(project_root))

    custom_dir = tmp_path / "custom-cfg-dir"
    custom_dir.mkdir(parents=True, exist_ok=True)
    custom_cfg_path = custom_dir / "custom-config.toml"
    cookie = "SESSDATA=custom-secret; bili_jct=csrf; DedeUserID=67890"
    cfg = Config()
    cfg.data_dir = str(tmp_path / "custom-data")
    cfg.scheduler.enabled = False
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "llama3"
    cfg.api.auth.enabled = False
    cfg.bilibili.cookie = cookie
    save_config(cfg, custom_cfg_path)
    monkeypatch.setenv("OPENBILICLAW_CONFIG", str(custom_cfg_path))
    AuthManager(cfg.data_path).set_cookie(cookie)

    db = Database(tmp_path / "custom-data" / "audit26-custom.db")
    db.initialize()
    app = create_app(
        memory_manager=SimpleNamespace(
            load_discovery_runtime_state=lambda: {},
            load_cognition_updates=lambda: [],
        ),
        database=db,
        soul_engine=SimpleNamespace(get_profile=lambda: None),
    )

    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        deleted = local.delete("/api/bilibili/auth/session")
        assert deleted.status_code == 200
        assert load_config(custom_cfg_path).bilibili.cookie == ""
        assert AuthManager(cfg.data_path).load_cookie() == ""
        assert local.post("/api/bilibili/auth/export", json={}).status_code == 401


# ── [P1] PUT /api/config TOCTOU merge, middleware order, lifespan warnings ──


def test_put_config_preserves_concurrent_auth_admin_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _db, config_path = _build_auth_app(tmp_path, monkeypatch, enabled=False)

    # Simulate an out-of-band /api/auth/admin save occurring between the initial
    # load_config() at the start of update_config and the final save inside lock.
    real_load = load_config
    load_calls = 0

    def _racy_load(*args: Any, **kwargs: Any) -> Config:
        nonlocal load_calls
        load_calls += 1
        loaded = real_load(*args, **kwargs)
        if load_calls == 2:
            # Right before lock save, simulate concurrent /api/auth/admin enabling auth.
            on_disk = real_load(config_path)
            on_disk.api.auth.enabled = True
            on_disk.api.auth.password_hash = ac.hash_password("concurrent-pw")
            save_config(on_disk, config_path)
            return real_load(config_path)
        return loaded

    monkeypatch.setattr("openbiliclaw.config.load_config", _racy_load)
    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        resp = local.put("/api/config", json={"language": "en"})
        assert resp.status_code == 202

    persisted = real_load(config_path)
    assert persisted.language == "en"
    assert persisted.api.auth.enabled is True
    assert ac.verify_password("concurrent-pw", persisted.api.auth.password_hash)


def test_middleware_cors_on_degraded_and_init_guards_and_recommendation_proxy_guarded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENBILICLAW_RECOMMENDATION_PORT", "19999")
    app, _db, _cfg_path = _build_auth_app(tmp_path, monkeypatch, enabled=False)

    # 1. Degraded mode: /api/recommendations must be blocked by degraded guard (503)
    #    with CORS headers, NOT forwarded to the recommendation proxy (502).
    app.state.runtime_context.degraded = True
    app.state.runtime_context.degraded_reason = "llm_registry_unavailable"
    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        resp = local.get(
            "/api/recommendations",
            headers={"Origin": _LOOPBACK_ORIGIN},
        )
        assert resp.status_code == 503
        assert resp.headers.get("access-control-allow-origin") is not None

    # 2. Active guided init: mutating /api/recommendations/refresh must hit init guard (409)
    #    with CORS headers, NOT bypass to recommendation proxy.
    app.state.runtime_context.degraded = False
    app.state.runtime_context._init_coordinator = SimpleNamespace(init_active=lambda: True)
    with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as local:
        resp = local.post(
            "/api/recommendations/refresh",
            headers={"Origin": _LOOPBACK_ORIGIN},
        )
        assert resp.status_code == 409
        assert resp.headers.get("access-control-allow-origin") is not None


def test_create_app_emits_zero_on_event_deprecation_warnings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        app, _db, _cfg_path = _build_auth_app(tmp_path, monkeypatch, enabled=False)
        with TestClient(app, client=("127.0.0.1", 5000), base_url=_LOOPBACK_ORIGIN) as client:
            assert client.get("/api/ping").status_code == 200
    on_event_warnings = [w for w in caught if "on_event" in str(w.message)]
    assert on_event_warnings == []


# ── [P1] Web source-login.html, fish-settings.js, Desktop WS backoff ─────────


def test_web_source_login_and_fish_settings_csrf_headers_and_401_stop() -> None:
    script = """
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

// 1. Verify source-login.html sends X-OBC-Auth + Bearer and stops polling on 401.
const html = fs.readFileSync('./src/openbiliclaw/web/desktop/source-login.html', 'utf8');
const scriptMatch = html.match(/<script type="module">([\\s\\S]*?)<\\/script>/);
assert.ok(scriptMatch, 'module script missing');
const calls = [];
let cleared = false;
const els = {
  '#return-to-app': { href: '', textContent: '' },
  '#status': { textContent: '' },
  '#screen': { hidden: true, src: '', addEventListener() {} },
  '#fields': { value: '', options: [], replaceChildren() {}, append() {} },
  '#reopen': { hidden: true, addEventListener() {} },
  '#login-origins': { replaceChildren() {}, append() {} },
  '#value': { value: '' },
  '#fill': { addEventListener() {} },
  '#refresh': { addEventListener() {} },
  '#resume': { disabled: false, addEventListener() {} },
};
const ctx = vm.createContext({
  location: { pathname: '/web/source-login.html', search: '?draft_id=d1' },
  URLSearchParams,
  URL: { createObjectURL: () => 'blob:1', revokeObjectURL() {} },
  sessionStorage: { getItem: (k) => (k === 'openbiliclaw.session_token' ? 'tok-123' : null) },
  document: { querySelector: (s) => els[s], querySelectorAll: () => [] },
  setInterval: () => 42,
  clearInterval: (id) => { if (id === 42) cleared = true; },
  fetch: async (url, init) => {
    calls.push({ url, headers: init.headers });
    return { ok: false, status: 401, json: async () => ({ error: 'auth_required' }) };
  },
});
await vm.runInContext(`(async () => { ${scriptMatch[1]} })()`, ctx);
assert.ok(calls.length >= 1);
assert.equal(calls[0].headers['X-OBC-Auth'], '1');
assert.equal(calls[0].headers.Authorization, 'Bearer tok-123');
assert.equal(cleared, true);

// 2. Verify fish-settings.js sends X-OBC-Auth + Bearer and honors reverse-proxy prefix.
const fishPath = './src/openbiliclaw/web/desktop/assets/js/fish-settings.js';
const fishCode = fs.readFileSync(fishPath, 'utf8');
const fishCalls = [];
const fishEls = new Map();
const mkEl = () => {
  const listeners = new Map();
  return {
    checked: false, value: '', textContent: '', hidden: false, disabled: false, innerHTML: '',
    addEventListener(type, fn) { listeners.set(type, fn); },
    trigger(type) { const fn = listeners.get(type); if (fn) fn(); },
  };
};
const fishCtx = vm.createContext({
  window: { location: { pathname: '/tenant/web/' }, addEventListener() {} },
  document: {
    getElementById: (id) => {
      if (!fishEls.has(id)) fishEls.set(id, mkEl());
      return fishEls.get(id);
    },
    querySelectorAll: () => [],
    addEventListener() {},
  },
  sessionStorage: { getItem: (k) => (k === 'openbiliclaw.session_token' ? 'tok-fish' : null) },
  setTimeout,
  fetch: async (url, init) => {
    fishCalls.push({ url, headers: init.headers });
    return {
      ok: true,
      status: 200,
      statusText: 'OK',
      json: async () => ({ config: {}, account: {}, state: {}, recent: [] }),
    };
  },
});
vm.runInContext(fishCode, fishCtx);
fishEls.get('fishSaveConfigBtn').trigger('click');
await new Promise((r) => setTimeout(r, 30));
assert.ok(fishCalls.length >= 1);
assert.ok(fishCalls[0].url.startsWith('/tenant/api/fish/'));
assert.equal(fishCalls[0].headers['X-OBC-Auth'], '1');
assert.equal(fishCalls[0].headers.Authorization, 'Bearer tok-fish');

// 3. Verify Desktop app.js has exponential WS backoff and stops timers on handleAuthRequired.
const desktopCode = fs.readFileSync('./src/openbiliclaw/web/desktop/assets/js/app.js', 'utf8');
assert.match(desktopCode, /DESKTOP_WS_RECONNECT_BASE_MS/);
assert.match(desktopCode, /DESKTOP_WS_RECONNECT_MAX_MS/);
assert.match(desktopCode, /stopAllDesktopPollingTimers/);
assert.match(desktopCode, /event\\.code === 4401/);
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout


def _send_raw_tls_request(port: int, payload: bytes) -> bytes:
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw_sock,
        _unverified_tls_context().wrap_socket(raw_sock, server_hostname="127.0.0.1") as tls_sock,
    ):
        tls_sock.settimeout(2.0)
        tls_sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            try:
                data = tls_sock.recv(65536)
            except TimeoutError:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


def test_tls_proxy_early_rejections_close_connection_and_prevent_request_smuggling(
    tmp_path: Path,
) -> None:
    _HeaderCaptureHandler.captured_headers.clear()
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
    )
    smuggled = (
        f"GET /smuggled HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{proxy.server_port}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()
    host = f"127.0.0.1:{proxy.server_port}"
    cases: list[tuple[str, bytes, bytes]] = [
        (
            "origin_null_403",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"Origin: null\r\n"
                f"Content-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 403 ",
        ),
        (
            "host_not_allowed_421",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: evil.example:{proxy.server_port}\r\n"
                f"Content-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 421 ",
        ),
        (
            "invalid_host_400",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: bad host\r\n"
                f"Content-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 400 ",
        ),
        (
            "duplicate_origin_400",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"Origin: https://{host}\r\n"
                f"Origin: https://{host}\r\n"
                f"Content-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 400 ",
        ),
        (
            "ca_crt_405",
            (
                f"POST /ca.crt HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 405 ",
        ),
        (
            "ca_crl_405",
            (
                f"POST /ca.crl HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 405 ",
        ),
        (
            "private_key_404",
            (
                f"POST /srv.key HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 404 ",
        ),
        (
            "healthz_get_with_body_200_closed",
            (
                f"GET /healthz HTTP/1.1\r\nHost: {host}\r\nContent-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 200 ",
        ),
        (
            "chunked_501",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"Transfer-Encoding: chunked\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 501 ",
        ),
        (
            "invalid_content_length_400",
            (
                f"POST /api/auth/login HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"Content-Length: not-a-number\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 400 ",
        ),
        (
            "unknown_method_501",
            (
                f"TRACE /api/health HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                f"Content-Length: {len(smuggled)}\r\n\r\n"
            ).encode()
            + smuggled,
            b"HTTP/1.1 501 ",
        ),
    ]

    with _serving(backend), _serving(proxy):
        for label, payload, expected_prefix in cases:
            raw_resp = _send_raw_tls_request(proxy.server_port, payload)
            assert raw_resp.startswith(expected_prefix), (
                f"{label}: expected {expected_prefix!r}, got {raw_resp!r}"
            )
            header_block = raw_resp.split(b"\r\n\r\n", 1)[0].lower()
            assert b"connection: close" in header_block, f"{label}: missing Connection: close"
            assert raw_resp.count(b"HTTP/1.1 ") == 1, (
                f"{label}: smuggled follow-up response detected: {raw_resp!r}"
            )
    assert _HeaderCaptureHandler.captured_headers == []


def test_tls_proxy_keepalive_rejected_login_does_not_echo_plaintext_password(
    tmp_path: Path,
) -> None:
    _HeaderCaptureHandler.captured_headers.clear()
    backend = ThreadingHTTPServer(("127.0.0.1", 0), _HeaderCaptureHandler)
    proxy = tls_proxy.create_tls_proxy_server(
        host="127.0.0.1",
        port=_free_port(),
        backend_host="127.0.0.1",
        backend_port=backend.server_port,
        cert_dir=str(tmp_path / "certs"),
        auto_gen_certs=True,
        san_names=["127.0.0.1"],
    )
    secret_password = "e2e-strong-pass-no-echo-2026!"
    with _serving(backend), _serving(proxy):
        base_url = f"https://127.0.0.1:{proxy.server_port}"
        with httpx.Client(verify=False, base_url=base_url, timeout=5.0) as client:
            first = client.post(
                "/api/auth/login",
                headers={"Origin": "null"},
                json={"password": secret_password},
            )
            assert first.status_code == 403
            assert first.headers.get("connection", "").lower() == "close"
            assert secret_password not in first.text

            second = client.get("/api/health")
            assert second.status_code == 200
            assert secret_password not in second.text
