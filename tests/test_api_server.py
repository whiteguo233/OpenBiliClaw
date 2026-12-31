from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import uvicorn

from openbiliclaw.runtime import api_server


class _FakeSocket:
    def __init__(self, family: int, *, ipv6_bind_error: bool = False) -> None:
        self.family = family
        self.ipv6_bind_error = ipv6_bind_error
        self.bound: tuple[Any, ...] | None = None
        self.closed = False

    def setsockopt(self, *args: object) -> None:
        pass

    def bind(self, address: tuple[Any, ...]) -> None:
        if self.family == socket.AF_INET6 and self.ipv6_bind_error:
            raise OSError("IPv6 disabled")
        self.bound = address

    def listen(self, backlog: int) -> None:
        pass

    def setblocking(self, enabled: bool) -> None:
        pass

    def getsockname(self) -> tuple[str, int]:
        return ("0.0.0.0", 18420)

    def close(self) -> None:
        self.closed = True


def test_default_wildcard_creates_separate_ipv4_and_ipv6_listeners(monkeypatch) -> None:
    created: list[_FakeSocket] = []

    def _socket(family: int, kind: int) -> _FakeSocket:
        item = _FakeSocket(family)
        created.append(item)
        return item

    monkeypatch.setattr(api_server.socket, "has_ipv6", True)
    monkeypatch.setattr(api_server.socket, "socket", _socket)

    listeners = api_server.create_wildcard_listener_sockets("0.0.0.0", 18420)

    assert listeners == created
    assert [item.family for item in created] == [socket.AF_INET, socket.AF_INET6]
    assert created[0].bound == ("0.0.0.0", 18420)
    assert created[1].bound == ("::", 18420)


def test_ipv6_listener_failure_keeps_ipv4_available(monkeypatch) -> None:
    created: list[_FakeSocket] = []

    def _socket(family: int, kind: int) -> _FakeSocket:
        item = _FakeSocket(family, ipv6_bind_error=True)
        created.append(item)
        return item

    monkeypatch.setattr(api_server.socket, "has_ipv6", True)
    monkeypatch.setattr(api_server.socket, "socket", _socket)

    listeners = api_server.create_wildcard_listener_sockets("0.0.0.0", 18420)

    assert listeners == [created[0]]
    assert created[1].closed is True


def test_non_ipv4_wildcard_uses_uvicorn_normal_binding() -> None:
    assert api_server.create_wildcard_listener_sockets("127.0.0.1", 8420) is None
    assert api_server.create_wildcard_listener_sockets("::", 8420) is None


def _accept_error(winerror: int) -> OSError:
    error = OSError(22, "AcceptEx failed")
    error.winerror = winerror
    return error


async def test_proactor_rearms_each_listener_after_resets_and_restores_loop(monkeypatch) -> None:
    loop = asyncio.get_running_loop()
    listener4, listener6 = Mock(), Mock()
    listener4.fileno.return_value = 10
    listener6.fileno.return_value = 11
    pending = asyncio.Event()
    attempts = {listener4: [64, 10054], listener6: [10054]}

    async def accept(listener):
        if attempts[listener]:
            raise _accept_error(attempts[listener].pop())
        if listener is listener6:
            pending.set()
            await asyncio.Future()
        return ("connection", "peer")

    proactor = SimpleNamespace(accept=accept)
    monkeypatch.setattr(loop, "_proactor", proactor, raising=False)

    async def serve(server, sockets):
        assert sockets == [listener4, listener6]
        waiting = proactor.accept(listener6)
        assert isinstance(waiting, asyncio.Future)
        assert await proactor.accept(listener4) == ("connection", "peer")
        await asyncio.wait_for(pending.wait(), 1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    await api_server._WindowsServer(uvicorn.Config(Mock())).serve([listener4, listener6])
    assert proactor.accept is accept
    listener4.close.assert_not_called()
    listener6.close.assert_not_called()


@pytest.mark.parametrize(("winerror", "fileno"), [(64, -1), (10054, -1), (10022, 10)])
async def test_closed_listener_and_non_reset_errors_are_not_retried(winerror, fileno) -> None:
    listener = Mock()
    listener.fileno.return_value = fileno
    error = _accept_error(winerror)
    accept = AsyncMock(side_effect=[error, ("unexpected", "retry")])
    with pytest.raises(OSError) as exc:
        await api_server._accept_client(accept, listener)
    assert exc.value is error
    accept.assert_awaited_once_with(listener)


async def test_windows_server_reports_listener_loss_after_shutdown(monkeypatch) -> None:
    server = api_server._WindowsServer(uvicorn.Config(Mock()))
    first, second = Mock(), Mock()
    first.fileno.return_value = -1
    second.fileno.return_value = 8
    server.servers = [SimpleNamespace(sockets=[first]), SimpleNamespace(sockets=[second])]
    monkeypatch.setattr(uvicorn.Server, "on_tick", AsyncMock(return_value=False))
    stopped = False

    async def serve(self, sockets):
        nonlocal stopped
        assert not await self.on_tick(10)
        assert self.config.timeout_graceful_shutdown is None
        second.fileno.return_value = -1
        assert await self.on_tick(20)
        assert self.config.timeout_graceful_shutdown == 5
        stopped = True

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    with pytest.raises(RuntimeError, match="All API listeners"):
        await server.serve()
    assert stopped


def test_windows_service_uses_guard_and_preserves_proxy_header_policy(monkeypatch) -> None:
    monkeypatch.setattr(api_server, "sys", SimpleNamespace(platform="win32"))
    started = []

    def run(server):
        server.started = True
        started.append(server)

    monkeypatch.setattr(api_server._WindowsServer, "run", run)
    api_server.run_api_service(Mock(), host="127.0.0.1", port=8424, proxy_headers=False)
    assert len(started) == 1 and started[0].config.proxy_headers is False
    assert started[0].config.port == 8424


async def test_listener_guard_serves_http_and_detects_a_closed_server(monkeypatch) -> None:
    """Exercise real Uvicorn startup, sockets and shutdown without a public port."""
    import httpx
    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/health")
    async def health() -> str:
        return "ok"

    # On Windows inject a single failed completion before the real AcceptEx.
    loop = asyncio.get_running_loop()
    proactor = getattr(loop, "_proactor", None)
    reset = False
    if proactor is not None:
        original = proactor.accept

        def accept(listener):
            nonlocal reset
            if reset:
                return original(listener)
            reset = True
            failed = loop.create_future()
            failed.set_exception(_accept_error(64))
            return failed

        monkeypatch.setattr(proactor, "accept", accept)
    server = api_server._WindowsServer(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_config=None, ws="none")
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started and not serving.done():
                await asyncio.sleep(0.01)
            assert server.started
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.get(f"http://127.0.0.1:{port}/health")
                assert response.json() == "ok"
            if proactor is not None:
                assert reset
            for listener in server.servers:
                listener.close()
            with pytest.raises(RuntimeError, match="All API listeners"):
                await serving
    finally:
        if not serving.done():
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=3)
