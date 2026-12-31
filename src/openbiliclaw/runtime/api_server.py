"""Socket helpers for serving the local API over IPv4 and IPv6."""

from __future__ import annotations

import asyncio
import logging
import socket
import sys
from contextlib import suppress
from typing import TYPE_CHECKING, Any

import uvicorn

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


def create_wildcard_listener_sockets(host: str, port: int) -> list[socket.socket] | None:
    """Create separate IPv4 and IPv6 listeners for the default wildcard host.

    Uvicorn creates one address-family socket from ``host``.  Binding to
    ``0.0.0.0`` therefore excludes IPv6, while relying on an ``::`` socket to
    accept IPv4-mapped connections is platform-dependent.  Separate sockets,
    with ``IPV6_V6ONLY`` enabled on the IPv6 listener, provide predictable
    dual-stack behaviour.  IPv4 remains available when the OS has no IPv6.
    """
    if host != "0.0.0.0":
        return None

    listeners: list[socket.socket] = []
    ipv4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        ipv4.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ipv4.bind(("0.0.0.0", port))
        ipv4.listen(socket.SOMAXCONN)
        ipv4.setblocking(False)
        listeners.append(ipv4)
        listener_port = int(ipv4.getsockname()[1])

        if not socket.has_ipv6:
            return listeners

        ipv6: socket.socket | None = None
        try:
            ipv6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            ipv6.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            ipv6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            ipv6.bind(("::", listener_port))
            ipv6.listen(socket.SOMAXCONN)
            ipv6.setblocking(False)
            listeners.append(ipv6)
        except OSError as exc:
            if ipv6 is not None:
                ipv6.close()
            logger.warning("IPv6 API listener unavailable on [::]:%d: %s", listener_port, exc)
        return listeners
    except BaseException:
        for listener in listeners:
            with suppress(OSError):
                listener.close()
        if not listeners:
            with suppress(OSError):
                ipv4.close()
        raise


def close_listener_sockets(listeners: list[socket.socket] | None) -> None:
    """Close listener sockets created by :func:`create_wildcard_listener_sockets`."""
    for listener in listeners or []:
        with suppress(OSError):
            listener.close()


async def _accept_client(
    accept: Callable[[socket.socket], Awaitable[tuple[socket.socket, Any]]],
    listener: socket.socket,
) -> tuple[socket.socket, Any]:
    """Retry only peer resets while the Windows listening socket is still live."""
    while True:
        try:
            return await accept(listener)
        except OSError as exc:
            # ERROR_NETNAME_DELETED and WSAECONNRESET on a pending AcceptEx.
            # Let cancellation, a closed socket and all other errors reach asyncio.
            if getattr(exc, "winerror", None) not in (64, 10054) or listener.fileno() < 0:
                raise
            # AcceptEx may also fail synchronously. Allow shutdown between retries.
            await asyncio.sleep(0)


class _WindowsServer(uvicorn.Server):
    """Keep Proactor pipes/subprocesses and isolate the AcceptEx fix to this loop."""

    _lost_listeners = False

    async def serve(self, sockets: list[socket.socket] | None = None) -> None:
        # CPython 3.12 closes the listener if the future returned by
        # IocpProactor.accept raises OSError. Wrap that future before startup,
        # keeping the cancellable Future interface used by _stop_serving.
        loop = asyncio.get_running_loop()
        proactor = getattr(loop, "_proactor", None)
        accept = getattr(proactor, "accept", None)
        if proactor is not None and accept is not None:

            def retry(listener: socket.socket) -> asyncio.Task[tuple[socket.socket, Any]]:
                return loop.create_task(_accept_client(accept, listener))

            proactor.accept = retry
        try:
            await super().serve(sockets=sockets)
        finally:
            if proactor is not None and accept is not None:
                proactor.accept = accept
        if self._lost_listeners:
            raise RuntimeError("All API listeners closed unexpectedly")

    async def on_tick(self, counter: int) -> bool:
        """Use Uvicorn's normal shutdown path before reporting a dead server."""
        if await super().on_tick(counter):
            return True
        # Check on Uvicorn's once-per-second housekeeping tick. A single
        # working address family is enough to continue serving.
        if counter % 10 == 0 and not any(
            sock.fileno() >= 0 for server in self.servers for sock in server.sockets or ()
        ):
            logger.error("All API listeners closed unexpectedly; shutting down")
            # A partial request may wait forever for more body bytes. Bound
            # this failure path to one default supervisor polling interval.
            if self.config.timeout_graceful_shutdown is None:
                self.config.timeout_graceful_shutdown = 5
            self._lost_listeners = True
            return True
        return False


def create_api_server(config: uvicorn.Config) -> uvicorn.Server:
    """Build the TCP server used by the CLI, tray and standalone children."""
    if sys.platform == "win32":
        return _WindowsServer(config)
    return uvicorn.Server(config)


def run_api_service(app: Any, **kwargs: Any) -> None:
    """Run a single-process service without pre-bound sockets."""
    if sys.platform != "win32":
        uvicorn.run(app, **kwargs)
        return
    server = create_api_server(uvicorn.Config(app, **kwargs))
    server.run()
    if not server.started:
        raise RuntimeError("API server failed to start")
