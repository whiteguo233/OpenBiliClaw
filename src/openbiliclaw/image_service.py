"""Standalone OpenBiliClaw image proxy service.

This process owns cover-image fetching, disk caching and mobile compression.
It runs on a separate port from the main API so heavy image work cannot
squeeze recommendation serving / reshuffle / chats in the API process.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time

from fastapi import FastAPI, HTTPException, Query, Response

from openbiliclaw.config import load_config
from openbiliclaw.image_service_port import (
    IMAGE_SERVICE_PORT_FILE_ENV,
    preferred_port,
    publish_port,
)
from openbiliclaw.network import set_outbound_proxy
from openbiliclaw.runtime import image_cache
from openbiliclaw.runtime.api_server import run_api_service
from openbiliclaw.runtime.image_fetch import ImageFetchCoordinator

logger = logging.getLogger(__name__)

app = FastAPI(title="OpenBiliClaw Image Proxy")
coordinator = ImageFetchCoordinator()


_resize_cover_for_mobile = image_cache.render_cover_for_display


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "openbiliclaw-image-proxy"}


@app.get("/api/image-proxy", response_model=None)
async def image_proxy(url: str = Query(...)) -> Response:
    started = time.monotonic()
    try:
        result = await coordinator.fetch(url)
    except image_cache.CoverFetchError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    data, content_type = await asyncio.to_thread(
        _resize_cover_for_mobile,
        result.data,
        result.content_type,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if not result.cache_hit and elapsed_ms > 800:
        logger.debug(
            "image-service MISS elapsed_ms=%d host=%s",
            elapsed_ms,
            url[:64],
        )
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "X-Image-Cache": "hit" if result.cache_hit else "miss",
        },
    )


_MAX_TCP_PORT = 65535


def _port_available(host: str, port: int) -> bool:
    """Report whether ``host:port`` can still be bound.

    The default port is only a preference: on a busy machine something else
    (another OpenBiliClaw instance, or an unrelated loopback listener) may
    already hold it. Probing first turns a hard crash-loop into a fallback.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def resolve_port(host: str, preferred: int, span: int = 16) -> int:
    """Return the first bindable port at or after ``preferred``.

    Raises when the whole window is taken, so the caller still fails loudly
    instead of silently serving nowhere. The window is clamped to the valid TCP
    range: probing past 65535 raises ``OverflowError`` (not ``OSError``, so the
    probe's handler would miss it) and produced a confusing crash.
    """
    if not 0 < preferred <= _MAX_TCP_PORT:
        raise ValueError(f"image-service port must be within 1..{_MAX_TCP_PORT}, got {preferred}")
    last = min(_MAX_TCP_PORT, preferred + max(1, span) - 1)
    for candidate in range(preferred, last + 1):
        if _port_available(host, candidate):
            return candidate
    raise RuntimeError(f"no free port in {preferred}..{last} for the image service")


def main() -> None:
    raw_preferred = preferred_port()
    try:
        preferred = int(raw_preferred)
    except ValueError:
        raise SystemExit(
            f"OPENBILICLAW_IMAGE_SERVICE_PORT must be an integer, got {raw_preferred!r}"
        ) from None
    host = os.environ.get("OPENBILICLAW_IMAGE_SERVICE_HOST", "127.0.0.1")
    # The parent's process-local network policy is not inherited by this child.
    network = load_config().network
    set_outbound_proxy(network.proxy, mode=network.mode)
    port = resolve_port(host, preferred)
    if port != preferred:
        logger.warning("image-service port %d is busy, falling back to %d", preferred, port)
    # Publish the effective port so the parent can reach this instance even when
    # the fallback moved it. A configured-but-unwritable handoff must be loud:
    # the parent then waits out its timeout and proxies to the port we just
    # proved is busy. Running the module standalone has no handoff at all.
    port_file = os.environ.get(IMAGE_SERVICE_PORT_FILE_ENV, "").strip()
    if port_file and not publish_port(port):
        logger.warning(
            "image-service bound %d but could not publish it to %r; "
            "the parent will fall back to its configured port",
            port,
            port_file,
        )
    run_api_service(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
