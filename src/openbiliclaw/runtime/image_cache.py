"""Local cover-image disk cache: shared key primitives + cleanup.

The image proxy (``GET /api/image-proxy``) caches successfully fetched cover
images under ``data/image-cache/`` so covers keep loading after an upstream
CDN's signed URL token expires. This matters most for Xiaohongshu, whose
``sns-webpic-qc.xhscdn.com`` URLs carry a short-lived ``{timestamp}/{token}``
prefix — once it expires the only durable copy of the cover is the cached one.

This module owns the cache-key normalization (single source of truth, also
imported by :mod:`openbiliclaw.api.app`) and the consumption-aware cleanup that
bounds disk growth without deleting covers that can never be re-fetched.

Cleanup rules (unioned), see :func:`cleanup_image_cache`:

* **Consumed + unsaved** — covers of content whose ``pool_status`` is terminal
  (the user has seen / passed / it aged out) and that is not in favorites or
  watch-later are evicted. Re-fetchable covers (Bilibili etc., stable URLs) are
  always safe — they re-download on next view.
* **Un-refetchable protection** — covers carrying a rotating token (XHS) are
  protected from consumption eviction by default; the cache is their only copy.
* **Aged orphans** — cached files no live content row references are removed
  once older than ``max_age_days`` (bounded-growth backstop / degraded mode).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import os
import re
import tempfile
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from typing import TYPE_CHECKING, Any, Protocol

import httpx

from openbiliclaw.runtime.image_network import (
    ImageTransport,
    UnsafeImageAddressError,
    image_proxy_for_host,
    resolve_public_addresses,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

# Resolved lazily (and cached) under the configured data dir — NOT a relative
# "data/image-cache", which resolved against the process CWD (the read-only
# install dir on packaged Windows) instead of the user's data dir.
_CACHE_DIR: Path | None = None

# Retain only rendered bytes, never the potentially 10 MB source buffers.
# Both API modes use the same bounded cache; content hashes invalidate a render
# when a CDN changes bytes at the same URL. Rendering remains off the event loop.
_RENDER_CACHE_MAX_BYTES = 16 * 1024 * 1024
_RENDER_CACHE_MAX_ENTRIES = 128
_render_cache: OrderedDict[tuple[bytes, str], tuple[bytes, str]] = OrderedDict()
_render_cache_lock = Lock()


def _normalize_raster_content_type(content_type: str) -> str:
    """Validate and normalize a raster image MIME type against the explicit allowlist."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        raise CoverFetchError(400, "Unsupported image content type")
    return "image/jpeg" if media_type == "image/jpg" else media_type


def render_cover_for_display(data: bytes, content_type: str) -> tuple[bytes, str]:
    """Return a cached 640px cover rendition, bounded by both bytes and entries.

    Enforces the raster MIME allowlist and rejects payloads that Pillow cannot
    decode so active formats such as SVG can never be passed through raw.
    """
    media_type = _normalize_raster_content_type(content_type)
    if not data:
        raise CoverFetchError(400, "Empty image payload")
    key = (hashlib.sha256(data).digest(), media_type)
    with _render_cache_lock:
        cached = _render_cache.get(key)
        if cached is not None:
            _render_cache.move_to_end(key)
            return cached
    try:
        from PIL import Image

        with Image.open(BytesIO(data)) as source:
            source.load()
            image: Image.Image = source
            if image.width <= 640:
                return data, media_type
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            if image.mode in {"RGBA", "P", "LA"}:
                image = image.convert("RGB")
            out = BytesIO()
            image.save(out, format="JPEG", quality=80, optimize=True)
            rendered = (out.getvalue(), "image/jpeg")
    except CoverFetchError:
        raise
    except Exception as exc:
        raise CoverFetchError(400, "Invalid or unsupported image payload") from exc
    if len(rendered[0]) <= _RENDER_CACHE_MAX_BYTES:
        with _render_cache_lock:
            _render_cache[key] = rendered
            _render_cache.move_to_end(key)
            while (
                len(_render_cache) > _RENDER_CACHE_MAX_ENTRIES
                or sum(len(value[0]) for value in _render_cache.values()) > _RENDER_CACHE_MAX_BYTES
            ):
                _render_cache.popitem(last=False)
    return rendered


def _resolve_cache_dir() -> Path:
    """Locate the image cache under the configured data dir.

    Uses ``Config.data_path`` (which honours ``OPENBILICLAW_PROJECT_ROOT`` and a
    custom ``data_dir``), so the cache lives with the user's data — e.g.
    ``%LOCALAPPDATA%/OpenBiliClaw/data/image-cache`` — not next to the packaged
    executable. Falls back to the env-aware project root if config can't load yet.
    """
    try:
        from openbiliclaw.config import load_config

        return load_config().data_path / "image-cache"
    except Exception:  # noqa: BLE001 — config not ready → still env-aware fallback
        from openbiliclaw.config import _project_root

        return _project_root() / "data" / "image-cache"


# XHS CDN signed URL: https://sns-webpic-qc.xhscdn.com/{ts:12}/{token:hex}/{path}
# The {ts}/{token} prefix rotates on every regeneration; {path} is stable.
_XHS_TOKEN_RE = re.compile(r"(https?://[^/]*xhscdn\.com)/\d{12}/[0-9a-f]+/(.*)")

# content_cache.pool_status values that mean "the user is done with this item":
# it has been surfaced and acted on, or aged out. ``fresh`` (pending) and
# ``suppressed`` and ``temporal_review_hold`` (temporarily hidden and able to
# revive after maintenance/review) are intentionally excluded — their covers
# are still needed.
CONSUMED_POOL_STATUSES: frozenset[str] = frozenset(
    {"shown", "feedbacked", "stale", "purged_by_dislike"}
)

_VALID_IMAGE_EXTS: frozenset[str] = frozenset({"jpeg", "jpg", "png", "webp", "avif", "gif"})
_ORDERED_IMAGE_EXTS: tuple[str, ...] = ("jpeg", "jpg", "webp", "png", "avif", "gif")
ALLOWED_IMAGE_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/jpg",
        "image/png",
        "image/webp",
        "image/gif",
        "image/avif",
    }
)
_CONTENT_TYPE_BY_EXTENSION: dict[str, str] = {
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "avif": "image/avif",
    "gif": "image/gif",
}


def _https_normalize(url: str) -> str:
    """Mirror the frontend ``normalizeCoverUrl``: protocol-relative / http -> https.

    The browser applies this before building the proxy URL, so the cache is
    keyed on the https form. Cleanup reads raw ``content_cache.cover_url`` (which
    may be ``//…`` or ``http://…``) and must apply the same step to match.
    """
    u = (url or "").strip()
    if u.startswith("//"):
        return f"https:{u}"
    if u.startswith("http://"):
        return f"https://{u[len('http://') :]}"
    return u


def normalize_cache_url(url: str) -> str:
    """Normalize a cover URL to a stable cache identity (https + token-stripped)."""
    u = _https_normalize(url)
    m = _XHS_TOKEN_RE.match(u)
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return u


def image_cache_key(url: str) -> str:
    """SHA-256 of the normalized URL — the cache filename stem."""
    return hashlib.sha256(normalize_cache_url(url).encode()).hexdigest()


def image_log_identity(url: str) -> tuple[str, str]:
    """Return a safe ``(host, cache-hash-prefix)`` pair for diagnostics.

    Signed cover URLs contain expiring bearer-like tokens.  Logs must never
    include their path, query, or exception representations that echo them.
    """
    try:
        host = str(httpx.URL(_https_normalize(url)).host or "") or "<unparseable>"
    except Exception:  # noqa: BLE001 - logging helpers must never raise
        host = "<unparseable>"
    return host, image_cache_key(url)[:12]


def is_refetchable(url: str) -> bool:
    """Whether the cover can be re-fetched after eviction.

    False only for URLs carrying a rotating/expiring token (XHS) — the cached
    copy is their sole durable source, so cleanup must not delete them.
    """
    return _XHS_TOKEN_RE.match(_https_normalize(url)) is None


def image_cache_dir() -> Path:
    """Return the cache directory (resolved once, under the data dir), creating it."""
    global _CACHE_DIR
    if _CACHE_DIR is None:
        _CACHE_DIR = _resolve_cache_dir()
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _CACHE_DIR


def image_cache_extension(content_type: str) -> str:
    """Map a ``Content-Type`` to a cache file extension (defaults to ``jpg``)."""
    ext = content_type.split("/")[-1].split(";")[0].strip().lower()
    return ext if ext in _VALID_IMAGE_EXTS else "jpg"


@dataclass
class CleanupResult:
    """Outcome of one :func:`cleanup_image_cache` pass."""

    removed: int = 0
    freed_bytes: int = 0
    removed_consumed: int = 0
    removed_aged_orphans: int = 0
    protected_unrefetchable: int = 0


class CoverLifecycleSource(Protocol):
    """Minimal database surface required by :func:`cleanup_image_cache`."""

    def iter_cover_lifecycle(self) -> Iterable[tuple[str, str, bool]]:
        """Yield ``(cover_url, pool_status, is_saved)`` for every cached candidate."""
        ...


def cleanup_image_cache(
    *,
    database: CoverLifecycleSource | None = None,
    max_age_days: int = 30,
    consumed_statuses: Iterable[str] = CONSUMED_POOL_STATUSES,
    protect_unrefetchable: bool = True,
    cache_dir: Path | None = None,
    now: float | None = None,
) -> CleanupResult:
    """Prune cached cover images.

    Args:
        database: source of cover lifecycle rows. When ``None`` (degraded mode)
            only the aged-orphan backstop runs.
        max_age_days: aged-orphan cutoff for files no content row references.
        consumed_statuses: ``pool_status`` values treated as consumed.
        protect_unrefetchable: keep covers that cannot be re-fetched (XHS tokens)
            even when their content is consumed + unsaved.
        cache_dir: override the cache directory (tests).
        now: override the current epoch seconds (tests).

    Returns:
        A :class:`CleanupResult` with counts and freed bytes.
    """
    directory = cache_dir if cache_dir is not None else image_cache_dir()
    result = CleanupResult()
    current = time.time() if now is None else now
    cutoff = current - max_age_days * 86400

    files = [p for p in directory.glob("*.*") if p.is_file()]
    if not files:
        return result

    # Aggregate per cache key across all referencing content rows.
    needed: set[str] = set()  # some row is saved or still pending -> never evict
    consumed_only: set[str] = set()  # every referencing row is consumed + unsaved
    unrefetchable: set[str] = set()
    referenced: set[str] = set()
    consumed = frozenset(consumed_statuses)
    if database is not None:
        try:
            for cover_url, status, is_saved in database.iter_cover_lifecycle():
                if not cover_url:
                    continue
                key = image_cache_key(cover_url)
                referenced.add(key)
                if not is_refetchable(cover_url):
                    unrefetchable.add(key)
                if is_saved or status not in consumed:
                    needed.add(key)
                else:
                    consumed_only.add(key)
        except Exception:
            logger.warning(
                "image cache cleanup aborted: failed to read cover lifecycle from database",
                exc_info=True,
            )
            return result

    def _unlink(path: Path) -> int | None:
        try:
            size = path.stat().st_size
            path.unlink()
        except OSError:
            return None
        return size

    for path in files:
        key = path.stem
        if key not in referenced:
            # Orphan: no content row points here. Remove once aged out.
            with suppress(OSError):
                if path.stat().st_mtime >= cutoff:
                    continue
            size = _unlink(path)
            if size is not None:
                result.removed += 1
                result.freed_bytes += size
                result.removed_aged_orphans += 1
            continue
        if key in needed:
            # Still pending or saved (favorite / watch-later) — always keep.
            continue
        if key not in consumed_only:
            continue
        if protect_unrefetchable and key in unrefetchable:
            result.protected_unrefetchable += 1
            continue
        size = _unlink(path)
        if size is not None:
            result.removed += 1
            result.freed_bytes += size
            result.removed_consumed += 1

    return result


# ── Cover fetch (shared by the proxy route and the prefetch sweep) ──────────
#
# The whitelist + redirect + size/type validation below is the SSRF-protection
# boundary for every server-side image fetch. It lives here (single source of
# truth) so both ``api.app``'s ``/api/image-proxy`` route and RefreshRuntime's
# prefetch sweep share identical security checks. Failures raise CoverFetchError
# carrying the HTTP status the proxy exposes; the route maps it to HTTPException.

ALLOWED_IMAGE_HOST_SUFFIXES: tuple[str, ...] = (
    "hdslb.com",
    "xhscdn.com",
    "pstatp.com",
    "douyinpic.com",
    "douyinvod.com",
    "tiktokcdn.com",
    "tiktokcdn-us.com",
    "tiktokcdn-eu.com",
    "ytimg.com",
    "ggpht.com",
    "lain.bgm.tv",
    "sinaimg.cn",
    "cdninstagram.com",
    "fbcdn.net",
    "twimg.com",
    "zhimg.com",
    "reddit.com",
    "redd.it",
    "githubusercontent.com",
    "linux.do",
    "v2ex.com",
)
# CN CDNs must be fetched DIRECT, unconditionally: env/system proxies (Clash
# & co.) route them through exit IPs their risk control blocks or throttles —
# the same failure mode that broke the Bilibili login probe (see
# bilibili/api.py trust_env=False). Overseas CDNs (YouTube thumbnails,
# Bangumi covers) follow the process-wide ``[network]`` routing policy via
# ``outbound_httpx_kwargs()``. Hardwiring ``trust_env=True`` here broke custom
# mode: that proxy lives in openbiliclaw.network module state and is never
# written to os.environ, so trust_env saw no HTTP(S)_PROXY, i.ytimg.com was
# silently contacted direct from a CN network, and every cover fetch timed out.
# lain.bgm.tv (Bangumi covers) is deliberately NOT here: it is Cloudflare-
# fronted and resolves overseas, so a 2026-07-18 curl showed direct fetch
# timing out while the proxy returned 200 in ~0.5s — the ytimg overseas
# pattern, not the CN-CDN risk-control pattern. It rides the overseas
# ``[network]`` policy branch above.
_DIRECT_FETCH_HOST_SUFFIXES: tuple[str, ...] = (
    "hdslb.com",
    "xhscdn.com",
    "pstatp.com",
    "douyinpic.com",
    "douyinvod.com",
    "sinaimg.cn",
    "zhimg.com",
)

MAX_IMAGE_BYTES = 10 * 1024 * 1024
_FETCH_TIMEOUT_SECONDS = 10.0
_MAX_REDIRECTS = 3
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_UPSTREAM_HEADERS = {
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
    ),
}
_SINAIMG_REFERER = "https://weibo.com/"


class CoverFetchError(Exception):
    """A cover could not be fetched. ``status_code`` mirrors the proxy's HTTP semantics."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def is_allowed_image_host(hostname: str) -> bool:
    """Domain-boundary whitelist match (``host == suffix`` or ``*.suffix``)."""
    host = hostname.rstrip(".").lower()
    return any(
        host == suffix or host.endswith(f".{suffix}") for suffix in ALLOWED_IMAGE_HOST_SUFFIXES
    )


def _is_direct_fetch_host(hostname: str) -> bool:
    """Whether this host is a CN CDN that must bypass env/system proxies."""
    host = hostname.rstrip(".").lower()
    return any(
        host == suffix or host.endswith(f".{suffix}") for suffix in _DIRECT_FETCH_HOST_SUFFIXES
    )


def _httpx_client_kwargs(hostname: str) -> dict[str, Any]:
    """Build ``httpx.AsyncClient`` kwargs for one cover-fetch host.

    CN CDN hosts bypass every env/system proxy unconditionally; that branch
    deliberately never imports :mod:`openbiliclaw.network` (CN-direct
    isolation). Overseas hosts follow the process-wide ``[network]`` routing
    policy — ``custom`` passes the explicit proxy URL, ``system`` inherits
    environment proxies, ``direct`` forces a direct connection. The helper is
    consulted per fetch (not per process), so ``PUT /api/config`` hot-reload
    takes effect on the next cover without any client rebuild.
    """
    if _is_direct_fetch_host(hostname):
        return {"trust_env": False}
    from openbiliclaw.network import outbound_httpx_kwargs

    return outbound_httpx_kwargs()


def _upstream_headers_for_host(hostname: str) -> dict[str, str]:
    """Return upstream headers scoped to the current redirect target.

    Sinaimg rejects the browser-shaped user agent used by the shared image
    proxy unless the request also carries a Weibo Referer.  Build a fresh
    mapping for every redirect hop so that header is never forwarded to a
    different allowlisted CDN.
    """

    headers = dict(_UPSTREAM_HEADERS)
    host = hostname.rstrip(".").lower()
    if host == "sinaimg.cn" or host.endswith(".sinaimg.cn"):
        headers["Referer"] = _SINAIMG_REFERER
    return headers


def is_allowed_image_url(url: str) -> bool:
    """Cheap pre-check (no network) used to skip non-proxyable URLs.

    Accepts the protocol-relative ``//host/…`` and ``http://`` forms stored in
    ``content_cache.cover_url`` by normalizing to https first (mirrors the cache key).
    """
    try:
        parsed = httpx.URL(_https_normalize(url))
    except httpx.InvalidURL:
        return False
    return bool(
        parsed.scheme in {"http", "https"}
        and parsed.host
        and not parsed.userinfo
        and parsed.port in {None, 443}
        and is_allowed_image_host(parsed.host)
    )


def _parse_image_url(raw_url: str) -> httpx.URL:
    # Normalize //host and http:// to https first so the prefetch path (which reads
    # raw content_cache.cover_url) and the proxy path (already-normalized) agree, and
    # the fetched bytes cache under the same key the proxy looks up.
    try:
        parsed = httpx.URL(_https_normalize(raw_url))
    except httpx.InvalidURL as exc:
        raise CoverFetchError(400, "Invalid URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        raise CoverFetchError(400, "Invalid URL")
    if parsed.userinfo:
        raise CoverFetchError(400, "Invalid URL")
    if parsed.port not in {None, 443}:
        raise CoverFetchError(400, "Image destination port must be 443")
    if not is_allowed_image_host(parsed.host):
        raise CoverFetchError(403, "Domain not in whitelist")
    return parsed


def validate_image_url(url: str) -> None:
    """Raise :class:`CoverFetchError` unless ``url`` passes the fetch boundary."""
    _parse_image_url(url)


def _validate_content_headers(headers: httpx.Headers) -> str:
    content_type = str(headers.get("content-type", "")).strip()
    media_type = _normalize_raster_content_type(content_type)
    content_length = headers.get("content-length")
    if content_length:
        try:
            size = int(content_length)
        except ValueError as exc:
            raise CoverFetchError(502, "Invalid upstream content length") from exc
        if size > MAX_IMAGE_BYTES:
            raise CoverFetchError(413, "Image too large")
    return media_type


async def _send_with_redirects(client: httpx.AsyncClient, url: httpx.URL) -> httpx.Response:
    current = url
    seen: set[str] = set()
    for _ in range(_MAX_REDIRECTS + 1):
        current = _parse_image_url(str(current))
        current_key = str(current)
        if current_key in seen:
            raise CoverFetchError(502, "Redirect loop")
        seen.add(current_key)
        direct = _is_direct_fetch_host(current.host)
        proxy = image_proxy_for_host(current.host, direct=direct)
        try:
            addresses = await resolve_public_addresses(
                current.host, proxy=proxy, allow_cdn_fallback=True, direct_cdn=direct
            )
        except UnsafeImageAddressError as exc:
            raise CoverFetchError(403, "Image destination is not public") from exc
        request = client.build_request(
            "GET",
            current_key,
            headers=_upstream_headers_for_host(str(current.host or "")),
        )
        request.extensions["image_addresses"] = addresses
        request.extensions["image_proxy"] = proxy
        response = await client.send(request, stream=True)
        if response.status_code in _REDIRECT_STATUSES:
            location = response.headers.get("location", "").strip()
            await response.aclose()
            if not location:
                raise CoverFetchError(502, "Invalid redirect")
            current = current.join(location)
            continue
        return response
    raise CoverFetchError(502, "Too many redirects")


async def _read_bounded(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > MAX_IMAGE_BYTES:
            raise CoverFetchError(413, "Image too large")
        chunks.append(chunk)
    return b"".join(chunks)


# Per-host rate limiter for cover-fetch failure WARNINGs. This module was
# fully silent for years, which made the 2026-07 「小红书都没头图」 report
# undiagnosable from logs — the only signal was xhscdn's *absence* from the
# slow-miss lines while other CN CDN hosts appeared. First failure per host
# logs immediately; afterwards at most one WARNING per host per interval,
# carrying the suppressed-failure count.
_FAILURE_LOG_INTERVAL_SECONDS = 600.0
_failure_log_state: dict[str, tuple[int, float]] = {}


def _log_cover_fetch_failure(url: str, reason: str) -> None:
    host, cache_id = image_log_identity(url)
    count, last_log = _failure_log_state.get(host, (0, 0.0))
    count += 1
    now = time.monotonic()
    if last_log == 0.0 or now - last_log >= _FAILURE_LOG_INTERVAL_SECONDS:
        logger.warning(
            "cover fetch failed host=%s cache=%s kind=%s (%d failure(s) since last report)",
            host,
            cache_id,
            reason,
            count,
        )
        _failure_log_state[host] = (0, now)
    else:
        _failure_log_state[host] = (count, last_log)


async def fetch_cover_bytes(url: str) -> tuple[bytes, str]:
    """Fetch a whitelisted cover image, returning ``(data, content_type)``.

    Enforces scheme/host whitelist, manual redirect revalidation (max 3 hops),
    ``image/*`` content type, and a 10MB ceiling (rejected before reading the
    body when ``Content-Length`` says so, and during the read otherwise). Raises
    :class:`CoverFetchError` (400/403/413/502/504) on any failure. Upstream /
    network failures additionally emit a per-host rate-limited WARNING.
    """
    parsed = _parse_image_url(url)
    if any(
        parsed.host == suffix or parsed.host.endswith(f".{suffix}")
        for suffix in ("tiktokcdn.com", "tiktokcdn-us.com", "tiktokcdn-eu.com")
    ):
        from openbiliclaw.runtime.tiktok_images import fetch_tiktok_cover

        return await fetch_tiktok_cover(parsed)
    try:
        async with httpx.AsyncClient(
            timeout=_FETCH_TIMEOUT_SECONDS,
            follow_redirects=False,
            # The transport owns routing *per redirect*, with pinned numeric
            # destinations even through a proxy. Client proxy mounts must not
            # bypass it. CN-CDN direct routing remains unconditional.
            trust_env=False,
            transport=ImageTransport(_is_direct_fetch_host),
        ) as client:
            response = await _send_with_redirects(client, parsed)
            try:
                if response.status_code < 200 or response.status_code >= 300:
                    detail = f"Upstream request failed (HTTP {response.status_code})"
                    _log_cover_fetch_failure(url, detail)
                    raise CoverFetchError(502, detail)
                content_type = _validate_content_headers(response.headers)
                data = await _read_bounded(response)
            finally:
                await response.aclose()
    except httpx.TimeoutException as exc:
        _log_cover_fetch_failure(url, "timeout")
        raise CoverFetchError(504, "Upstream request timed out") from exc
    except httpx.HTTPError as exc:
        _log_cover_fetch_failure(url, type(exc).__name__)
        raise CoverFetchError(502, "Upstream request failed") from exc
    return data, content_type


def save_image_bytes(url: str, data: bytes, content_type: str) -> bool:
    """Atomically persist fetched cover bytes to the disk cache (best-effort)."""
    directory = image_cache_dir()
    key = image_cache_key(url)
    path = directory / f"{key}.{image_cache_extension(content_type)}"
    file_descriptor: int | None = None
    temp_path: Path | None = None
    try:
        file_descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{key}.",
            suffix=".tmp",
            dir=directory,
        )
        temp_path = directory / temp_name.rsplit(os.sep, 1)[-1]
        with os.fdopen(file_descriptor, "wb") as handle:
            file_descriptor = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
        temp_path = None
        # Persist the directory entry where the platform supports directory
        # fsync. Windows and some filesystems reject it, without invalidating
        # the already-atomic replace.
        with suppress(OSError):
            directory_fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        return True
    except OSError:
        return False
    finally:
        if file_descriptor is not None:
            with suppress(OSError):
                os.close(file_descriptor)
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink()


def is_cover_cached(url: str) -> bool:
    """True if a non-empty cached copy of this cover already exists on disk."""
    directory = image_cache_dir()
    key = image_cache_key(url)
    for ext in _ORDERED_IMAGE_EXTS:
        candidate = directory / f"{key}.{ext}"
        with suppress(OSError):
            if candidate.stat().st_size > 0:
                return True
    return False


def cached_cover_bytes(url: str) -> tuple[bytes, str] | None:
    """Return cached cover bytes when a non-empty cached file exists."""
    directory = image_cache_dir()
    key = image_cache_key(url)
    for ext in _ORDERED_IMAGE_EXTS:
        candidate = directory / f"{key}.{ext}"
        with suppress(OSError):
            data = candidate.read_bytes()
            if data:
                return data, _CONTENT_TYPE_BY_EXTENSION[ext]
    return None


async def get_or_fetch_cover_bytes(url: str) -> tuple[bytes, str]:
    """Return cover bytes from disk cache first, fetching and caching on miss."""
    _parse_image_url(url)
    cached = await asyncio.to_thread(cached_cover_bytes, url)
    if cached is not None:
        return cached

    data, content_type = await fetch_cover_bytes(url)
    await asyncio.to_thread(save_image_bytes, url, data, content_type)
    return data, content_type


def select_prefetch_targets(urls: Iterable[str], *, max_fetch: int) -> list[str]:
    """Pick which candidate cover URLs are worth prefetching right now.

    Keeps only whitelisted, not-yet-cached URLs (deduped, preserving input order),
    sorts un-refetchable (XHS rotating-token) covers first because they expire while
    re-fetchable ones do not, and caps the result at ``max_fetch``.
    """
    todo: list[str] = []
    seen: set[str] = set()
    for url in urls:
        key = image_cache_key(url)
        if key in seen:
            continue
        seen.add(key)
        if not is_allowed_image_url(url) or is_cover_cached(url):
            continue
        todo.append(url)
    # is_refetchable False (XHS token) sorts before True → fragile covers first.
    todo.sort(key=is_refetchable)
    return todo[:max_fetch]


async def prefetch_cover(url: str) -> bool:
    """Fetch + cache a cover while its CDN token is still fresh (best-effort).

    Returns True only when a new cache entry was written. Never raises — prefetch
    is opportunistic, so any whitelist / network / upstream failure is swallowed.
    """
    if not is_allowed_image_url(url) or await asyncio.to_thread(is_cover_cached, url):
        return False
    try:
        data, content_type = await fetch_cover_bytes(url)
    except Exception:
        return False
    return await asyncio.to_thread(save_image_bytes, url, data, content_type)


# Upload ceiling for extension-harvested covers. XHS covers are ~30-80KB webp;
# 1MB leaves headroom for large jpegs without letting a misbehaving client
# write arbitrary blobs. Deliberately far below the 10MB proxy-fetch ceiling —
# uploads are attacker-shaped input, fetches of whitelisted CDNs are not.
MAX_EXTENSION_COVER_BYTES = 1 * 1024 * 1024


def save_extension_cover(url: str, data_base64: str, content_type: str) -> bool:
    """Persist a cover image the browser extension fetched in the page context.

    Why this path exists: xhscdn cover URLs carry a short-lived rotating
    ``{timestamp}/{token}`` prefix, so a server-side fetch is a race the
    backend can lose — to token expiry, or to its own egress to the CDN
    (the 2026-07 「没头图」 field report's backend never landed a single
    xhscdn fetch while other CN CDNs worked). The extension fetches the
    bytes at scrape time, in the page, when the URL is freshest, and ships
    them with the note metadata — caching then cannot depend on this
    machine's later fetch succeeding.

    Returns True only when a new cache entry was written. Rejections (bad
    host, bad content type, oversize, undecodable base64) return False and
    log at DEBUG — this is best-effort enrichment, a bad cover must never
    break note ingestion.
    """
    if not is_allowed_image_url(url):
        logger.debug(
            "extension cover rejected kind=host_not_allowed host=%s cache=%s",
            *image_log_identity(url),
        )
        return False
    normalized_type = content_type.split(";", 1)[0].strip().lower()
    if normalized_type not in ALLOWED_IMAGE_CONTENT_TYPES:
        logger.debug(
            "extension cover rejected kind=content_type host=%s cache=%s",
            *image_log_identity(url),
        )
        return False
    if is_cover_cached(url):
        return False
    # ~4/3 base64 expansion; cheap pre-check before decoding.
    if len(data_base64) > MAX_EXTENSION_COVER_BYTES * 4 // 3 + 8:
        logger.debug(
            "extension cover rejected kind=oversize host=%s cache=%s",
            *image_log_identity(url),
        )
        return False
    try:
        data = base64.b64decode(data_base64, validate=True)
    except (binascii.Error, ValueError):
        logger.debug(
            "extension cover rejected kind=invalid_base64 host=%s cache=%s",
            *image_log_identity(url),
        )
        return False
    if not data or len(data) > MAX_EXTENSION_COVER_BYTES:
        logger.debug(
            "extension cover rejected kind=decoded_size host=%s cache=%s",
            *image_log_identity(url),
        )
        return False
    return save_image_bytes(url, data, normalized_type)
