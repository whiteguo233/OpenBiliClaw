"""Readers for specific works, separate from keyword search and chat pagination."""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import SplitResult, parse_qs

import httpx

from openbiliclaw.bilibili.api import SubtitleLoginRequiredError
from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.research_documents import Document
from openbiliclaw.sources.research_signals import engagement, promotion

from .common import require_component
from .registry import tool_user_message

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from openbiliclaw.sources.captions import CaptionTrack

    from .context import AgentToolContext


def _wants_speech(url: str) -> bool:
    request = tool_user_message.get()
    return (
        extract_urls(request) == [url]
        and bool(
            re.search(r"字幕|转写|转录|转文字|视频.{0,6}讲了什么|transcri(?:be|pt)", request, re.I)
        )
        and not re.search(
            r"不要|别|不必|不用|无需|仅限|只要.{0,5}(?:原|发布|官方)|do not|don't", request, re.I
        )
    )


async def _bilibili(
    client: Any, url: str, bvid: str, part: int, fetch: Callable[[str], Awaitable[CaptionTrack]]
) -> Document:
    view = await client.get_video_view_data(bvid)
    description = str(view.get("desc") or "").strip()
    stats = view.get("stat")
    signals = {
        "engagement": engagement("bilibili", stats),
        "promotion": promotion(description, "作品简介", allow_disclosure=True),
    }
    pages = view.get("pages") or [{"cid": view.get("cid")}]
    if not 1 <= part <= len(pages):
        raise ValueError("视频分集不存在")
    cid = int(pages[part - 1].get("cid") or 0)
    title = str(view.get("title") or "")
    if len(pages) > 1:
        title += f" P{part} " + str(pages[part - 1].get("part") or "")
    gap = "该分集未返回字幕"
    try:
        async with asyncio.timeout(20):
            tracks = await client.get_subtitle_tracks(bvid, cid) if cid else []
            if tracks:
                gap = "该分集的字幕轨暂不可读"

            def priority(track: dict[str, Any]) -> tuple[bool, bool]:
                language = str(track.get("lan", "")).lower()
                return ("zh" not in language, language.startswith("ai-"))

            for track in sorted(tracks, key=priority)[:3]:
                if not track.get("url"):
                    continue
                try:
                    subtitles = await fetch(track["url"])
                except (ValueError, RuntimeError, OSError, httpx.HTTPError):
                    continue
                if subtitles.cues:
                    language = str(track.get("lan") or "")
                    return Document(
                        title,
                        subtitles.text,
                        "subtitles",
                        "B 站自动字幕" if language.startswith("ai-") else "B 站发布字幕",
                        language=language,
                        track=subtitles,
                        complete=True,
                        signals=signals,
                    )
    except SubtitleLoginRequiredError:
        gap = "播放器要求登录才能读取该分集字幕"
    except (ValueError, RuntimeError, OSError, httpx.HTTPError):
        gap = "字幕服务暂不可用"
    if cid and _wants_speech(url):
        from openbiliclaw.bilibili.transcription import transcribe_preview

        request = tool_user_message.get()
        at = re.search(r"从第?\s*(\d{1,6})\s*秒", request)
        start = int(at[1]) if at else 0
        extended = bool(
            start
            or re.search(
                r"完整|全(?:片|部|程|集|文)|整(?:集|段|个|部)|继续转写|\bfull\b", request, re.I
            )
        )
        preview = await transcribe_preview(bvid, cid, title, extended=extended, start=start)
        if preview:
            return replace(preview, gap=gap + "。" + preview.gap, signals=signals)
        gap += "，本机未能生成音频转写"
    stats = stats if isinstance(stats, dict) else {}
    facts = []
    for key, label in (
        ("view", "播放"),
        ("like", "点赞"),
        ("coin", "投币"),
        ("favorite", "收藏"),
        ("reply", "评论"),
    ):
        value = stats.get(key)
        if type(value) is int and value >= 0:
            facts.append(f"{label} {value}")
    if facts:
        lines = ["作品数据（整部） " + " · ".join(facts)]
        if duration := pages[part - 1].get("duration"):
            lines.append(f"第 {part} 分集时长 {duration} 秒")
        if description:
            lines.append("简介\n" + description)
        return Document(title, "\n".join(lines), "catalog", "B 站作品数据", gap, signals=signals)
    return Document(
        title,
        description or title,
        "description" if description else "title",
        gap=gap,
        signals=signals,
    )


async def _bangumi(client: Any, subject_id: int) -> Document:
    row = await client.get_subject(subject_id)
    title = str(row.get("name_cn") or row.get("name") or "")
    summary = str(row.get("summary") or "").strip()
    facts = []
    if row.get("date"):
        facts.append("日期 " + str(row["date"]))
    rating = row.get("rating") or {}
    if rating.get("total") and rating.get("score") is not None:
        facts.append(f"Bangumi 评分 {rating['score']}（{rating['total']} 人打分）")
    total = row.get("total_episodes") or row.get("eps")
    if total:
        facts.append(f"集数 {total}")
    if row.get("type") in (2, 6) or total:
        try:
            async with asyncio.timeout(8):
                episodes = await client.get_subject_episodes(subject_id)
        except (RuntimeError, ValueError, OSError, httpx.HTTPError):
            episodes = []
        if episodes:
            facts.append(f"正篇分集资料（本次取得 {len(episodes)} 集）")
            for episode in episodes:
                name = episode.get("name_cn") or episode.get("name") or ""
                facts.append(
                    (
                        f"第 {episode.get('ep') or episode.get('sort')} 集 {name} "
                        f"{episode.get('airdate') or ''}\n{episode.get('desc') or ''}"
                    ).strip()
                )
    if not facts:
        return Document(title, summary or title, "description" if summary else "title")
    return Document(
        title,
        "\n".join(filter(None, [*facts, summary])),
        "catalog",
        "Bangumi 条目数据",
        "条目及分集资料不代表视频正文",
    )


async def read_work(
    ctx: AgentToolContext,
    url: str,
    parsed: SplitResult,
    fetch: Callable[[str], Awaitable[CaptionTrack]],
) -> Document | None:
    """Resolve a public work link using only its platform-specific identifiers."""
    host, path = parsed.hostname, parsed.path
    if host in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"} and (
        match := re.fullmatch(r"/video/(BV[A-Za-z0-9]{10})/?", path)
    ):
        part = int(parse_qs(parsed.query).get("p", ["1"])[0])
        return await _bilibili(
            require_component(ctx.research_bilibili, "B站"), url, match[1], part, fetch
        )
    if host in {"www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"}:
        video_id = ""
        if host == "youtu.be":
            video_id = path.strip("/")
        elif path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        elif match := re.fullmatch(r"/(?:shorts|embed|live)/([A-Za-z0-9_-]{11})/?", path):
            video_id = match[1]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            from openbiliclaw.youtube.captions import get_public_captions
            from openbiliclaw.youtube.client import get_public_video_metadata

            if captions := await get_public_captions(video_id):
                return captions
            title, author = await get_public_video_metadata(video_id)
            return Document(
                title,
                f"{title}\n{author}".strip(),
                "metadata",
                gap="仅取得视频标题和作者，未取得字幕或视频正文",
            )
    if (
        host in {"bgm.tv", "bangumi.tv", "chii.in"}
        and ctx.research_bangumi
        and (subject := re.fullmatch(r"/subject/([0-9]+)/?", path))
    ):
        return await _bangumi(ctx.research_bangumi, int(subject[1]))
    return None
