"""Bilibili QR login through the API, with no network or credential writes."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.api.source_auth import write
from openbiliclaw.bilibili.api import BilibiliAPIClient
from openbiliclaw.bilibili.auth import AuthManager, AuthStatus
from openbiliclaw.config import Config
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

_QR = "/api/bilibili/auth/qrcode"
_POLL = f"{_QR}/poll"
_KEY = "test-login-key"
_COOKIE = "SESSDATA=qr-session; bili_jct=qr-csrf; DedeUserID=123"


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FastAPI:
    cfg = Config()
    cfg.data_dir = str(tmp_path)
    cfg.api.auth.enabled = False
    cfg.api.auth.session_secret = "fixed-test-session-secret-for-qr-login"
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda *_a, **_kw: cfg)
    database = Database(tmp_path / "qr.db")
    database.initialize()
    return create_app(memory_manager=object(), database=database, soul_engine=object())


@pytest.fixture
def qr(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    client = AsyncMock(spec=BilibiliAPIClient)
    monkeypatch.setattr("openbiliclaw.bilibili.api.BilibiliAPIClient", Mock(return_value=client))
    return client


def test_bilibili_qrcode_create(app: FastAPI, qr: AsyncMock) -> None:
    url = f"https://example.test/scan?qrcode_key={_KEY}"
    qr.generate_qrcode.return_value = {"url": url, "qrcode_key": _KEY, "cookie": _COOKIE}
    response = TestClient(app).post(_QR)
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "qrcode_key": _KEY,
        "qrcode_url": url,
        "expires_in": 180,
        "expires_at": "",
    }
    qr.close.assert_awaited_once()


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_bilibili_qrcode_poll_statuses(app: FastAPI, qr: AsyncMock, method: str) -> None:
    client = TestClient(app)
    boundary_key = _KEY.ljust(256, "x")
    key = {"qrcode_key": boundary_key}
    for status in ("pending", "scanned", "expired", "confirmed"):
        qr.poll_qrcode.return_value = {"status": status, "message": "scan", **key}
        response = (
            client.get(_POLL, params=key) if method == "GET" else client.post(_POLL, json=key)
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True, "status": status, "user": None, "message": "scan"}
        qr.poll_qrcode.assert_awaited_with(boundary_key)
    assert qr.close.await_count == 4


def test_bilibili_qrcode_poll_rejects_invalid_keys(app: FastAPI, qr: AsyncMock) -> None:
    client = TestClient(app)
    for params in (
        {},
        {"qrcode_key": ""},
        {"qrcode_key": "  "},
        {"qrcode_key": _KEY.ljust(257, "x")},
    ):
        for response in (client.get(_POLL, params=params), client.post(_POLL, json=params)):
            assert response.status_code == 422
            assert _KEY not in response.text
    for body in (_KEY, {"qrcode_key": 123}, {"qrcode_key": [_KEY]}):
        response = client.post(_POLL, json=body)
        assert response.status_code == 422
        assert _KEY not in response.text
    assert client.post(_POLL, params={"qrcode_key": _KEY}).status_code == 422
    qr.poll_qrcode.assert_not_awaited()


@pytest.mark.parametrize(
    ("authenticated", "network_error"), [(False, False), (False, True), (True, False)]
)
def test_bilibili_qrcode_poll_requires_verified_login(
    app: FastAPI,
    qr: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    authenticated: bool,
    network_error: bool,
) -> None:
    # Exercise the real credential verdict, including acceptance on a network failure.
    status = AuthStatus(
        has_cookie=True,
        authenticated=authenticated,
        cookie_path=tmp_path / "bilibili_cookie.json",
        username="Alice",
        user_id=123,
        network_error=network_error,
    )
    validate = AsyncMock(return_value=status)
    monkeypatch.setattr(AuthManager, "validate_cookie", validate)
    monkeypatch.setattr(write, "_NETWORK_PROBE_RETRIES", 0)
    persist = Mock(return_value=write.PersistResult(persisted=False))
    monkeypatch.setattr(write, "persist_credential", persist)
    client = TestClient(app)
    for method in ("GET", "POST"):
        if method == "GET":
            url = "https://example.test/?SESSDATA=qr-session&bili_jct=qr-csrf&DedeUserID=123"
            qr.poll_qrcode.return_value = {"status": "confirmed", "url": url}
            response = client.get(_POLL, params={"qrcode_key": _KEY})
        else:
            qr.poll_qrcode.return_value = {"status": "confirmed", "cookie": _COOKIE}
            response = client.post(_POLL, json={"qrcode_key": _KEY})
        assert response.status_code == 200
        assert response.json() == {
            "ok": True,
            "status": "logged_in" if authenticated else "confirmed",
            "user": {"mid": 123, "name": "Alice", "face": "", "vip": False}
            if authenticated
            else None,
            "message": "",
        }
        validate.assert_awaited_once_with(_COOKIE)
        if authenticated or network_error:
            persist.assert_called_once()
            assert persist.call_args.args == ("bilibili", "cookie", _COOKIE)
        else:
            persist.assert_not_called()
        validate.reset_mock()
        persist.reset_mock()


@pytest.mark.parametrize("middleware", [True, False])
def test_bilibili_qrcode_routes_deny_remote_access(
    app: FastAPI, qr: AsyncMock, middleware: bool
) -> None:
    if not middleware:
        # Exercise the route guards even when the global auth middleware cannot intervene.
        app.user_middleware.clear()
    remote = TestClient(app, client=("192.0.2.1", 5000))
    for response in (
        remote.post(_QR),
        remote.get(_POLL, params={"qrcode_key": _KEY}),
        remote.post(_POLL, json={"qrcode_key": _KEY}),
    ):
        assert response.status_code == (401 if middleware else 403)
        assert response.json()["error"] == ("auth_setup_required" if middleware else "local_only")
        assert _KEY not in response.text
    qr.generate_qrcode.assert_not_awaited()
    qr.poll_qrcode.assert_not_awaited()
