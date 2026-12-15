"""Read only the public caption of an exact, canonical TikTok video."""

from __future__ import annotations

import asyncio
import json
import re

import httpx

from openbiliclaw.network import outbound_httpx_kwargs

from .web_reading import MAX_RESPONSE_BYTES, WebReadingError

_VIDEO = re.compile(r"/@([A-Za-z0-9_.]{1,32})/video/([0-9]{8,24})/?")
_DATA = re.compile(
    r'<script\b[^>]*\bid="__UNIVERSAL_DATA_FOR_REHYDRATION__"[^>]*>(.*?)</script>', re.S
)


def _caption(html: str, handle: str, video_id: str) -> str:
    match = _DATA.search(html)
    if match:
        try:
            data = json.loads(match[1])
            item = data["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"]
            if (
                str(item["id"]) == video_id
                and item["author"]["uniqueId"].casefold() == handle.casefold()
                and isinstance(item["desc"], str)
                and item["desc"].strip()
            ):
                return str(item["desc"]).strip()
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass
    raise WebReadingError("no_caption", "TikTok 未返回这条作品可核对的公开简介。")


async def tiktok_document(path: str) -> tuple[str, str, str] | None:
    """Ignore tracking parameters and never follow an unverified redirect."""
    video = _VIDEO.fullmatch(path)
    if not video:
        return None
    handle, video_id = video.groups()
    url = f"https://www.tiktok.com/@{handle}/video/{video_id}"
    try:
        async with (
            asyncio.timeout(15),
            httpx.AsyncClient(
                timeout=12, follow_redirects=False, **outbound_httpx_kwargs()
            ) as client,
            client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response,
        ):
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise WebReadingError("unsupported_encoding", "TikTok 页面编码不受支持。")
            body = bytearray()
            async for chunk in response.aiter_raw():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise WebReadingError("too_large", "TikTok 页面超过读取上限。")
                body.extend(chunk)
    except (TimeoutError, httpx.TimeoutException):
        raise WebReadingError("timeout", "TikTok 作品页读取超时。") from None
    except httpx.HTTPError:
        raise WebReadingError("unavailable", "TikTok 作品页当前不可用。") from None
    text = _caption(body.decode("utf-8", "replace"), handle, video_id)
    return f"@{handle} · {text[:80]}", text, "description"
