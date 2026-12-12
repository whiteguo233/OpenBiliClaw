"""Read public JSON3 caption cues. Never download video, playlists or account data."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from openbiliclaw.sources.research_documents import Document, timed_line

from .client import _ytdlp_options

_MAX_BYTES = 2 * 1024 * 1024


def _cues(raw: bytes) -> str:
    if not raw or len(raw) > _MAX_BYTES:
        return ""
    data = json.loads(raw)
    lines = []
    for event in data.get("events", []):
        if not isinstance(event, dict) or not isinstance(event.get("segs"), list):
            continue
        text = "".join(
            s["utf8"]
            for s in event["segs"]
            if isinstance(s, dict) and isinstance(s.get("utf8"), str)
        ).strip()
        start = event.get("tStartMs")
        if text and isinstance(start, int) and start >= 0:
            lines.append(timed_line(start / 1000, text))
    return "\n".join(lines)


def _tracks(info: dict[str, Any]) -> list[tuple[bool, str, str]]:
    tracks = []
    for automatic, field in ((False, "subtitles"), (True, "automatic_captions")):
        for lang, formats in (info.get(field) or {}).items():
            for fmt in formats:
                if fmt.get("ext") != "json3" or not fmt.get("url"):
                    continue
                url = fmt["url"]
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https"
                    or parsed.hostname not in {"www.youtube.com", "youtube.com"}
                    or parsed.port not in (None, 443)
                    or parsed.username is not None
                    or parsed.path != "/api/timedtext"
                    or "tlang" in parse_qs(parsed.query)
                ):
                    continue
                tracks.append((automatic, lang, url))
                break

    def preference(track: tuple[bool, str, str]) -> tuple[bool, int]:
        lang = track[1].lower()
        return (track[0], 0 if lang.startswith("zh") else 1 if lang.startswith("en") else 2)

    return sorted(tracks, key=preference)


class _QuietLogger:
    # Extractor diagnostics can contain signed media URLs.
    def debug(self, message: str) -> None:
        pass

    warning = error = debug


def _read(video_id: str) -> Document | None:
    from yt_dlp import YoutubeDL  # type: ignore[import-untyped]

    options = _ytdlp_options(
        extract_flat=False,
        noplaylist=True,
        cachedir=False,
        logger=_QuietLogger(),
        socket_timeout=7,
        retries=0,
        extractor_retries=0,
        ignoreerrors=False,
        skip_download=True,
        ignore_no_formats_error=True,
    )
    with YoutubeDL(options) as client:
        info = client.extract_info("https://www.youtube.com/watch?v=" + video_id, download=False)
        if not info or info.get("id") != video_id:
            return None
        for automatic, lang, url in _tracks(info)[:3]:
            try:
                with client.urlopen(url) as response:
                    text = _cues(response.read(_MAX_BYTES + 1))
            except Exception:
                continue
            if text:
                return Document(
                    str(info.get("title") or video_id),
                    text,
                    "subtitles",
                    "YouTube 自动字幕" if automatic else "YouTube 发布字幕",
                    language=lang,
                )
    return None


async def get_public_captions(video_id: str) -> Document | None:
    """Return a readable original-language track or allow the caller to use metadata."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        return None
    try:
        async with asyncio.timeout(24):
            return await asyncio.to_thread(_read, video_id)
    except Exception:
        return None
