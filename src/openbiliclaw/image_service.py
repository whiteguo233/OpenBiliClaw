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

import uvicorn
from fastapi import FastAPI, HTTPException, Query, Response

from openbiliclaw.runtime import image_cache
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
    instead of silently serving nowhere.
    """
    for candidate in range(preferred, preferred + max(1, span)):
        if _port_available(host, candidate):
            return candidate
    raise RuntimeError(
        f"no free port in {preferred}..{preferred + span - 1} for the image service"
    )


def main() -> None:
    preferred = int(os.environ.get("OPENBILICLAW_IMAGE_SERVICE_PORT", "8421"))
    host = os.environ.get("OPENBILICLAW_IMAGE_SERVICE_HOST", "127.0.0.1")
    port = resolve_port(host, preferred)
    if port != preferred:
        logger.warning(
            "image-service port %d is busy, falling back to %d", preferred, port
        )
    # Publish the effective port so the parent can reach this instance even
    # when the fallback moved it. cli.py reads this file instead of assuming
    # the configured default.
    _publish_port(port)
    uvicorn.run(app, host=host, port=port, log_level="warning")


def _publish_port(port: int) -> None:
    """Write the bound port next to the project's runtime state."""
    target = os.environ.get("OPENBILICLAW_IMAGE_SERVICE_PORT_FILE", "").strip()
    if target == "":
        return
    try:
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(str(port))
    except OSError:
        logger.debug("could not publish image-service port to %s", target)


if __name__ == "__main__":
    main()
