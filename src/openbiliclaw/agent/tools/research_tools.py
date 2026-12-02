"""Composable reads for content tasks in the normal chat loop."""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from openbiliclaw.sources.platforms import normalize_source_platform
from openbiliclaw.storage.content_research import find_content

from .common import clamp_int, require_component, short
from .registry import Tool
from .web_reading import fetch_public_webpage, fetch_subtitle_text

if TYPE_CHECKING:
    from .context import AgentToolContext

_SCOPES = ["collected", "favorite", "watch_later"]
_STRING = {"type": "string"}
_SCOPE = {"type": "string", "enum": _SCOPES}
_LIMIT = {"type": "integer", "description": "本批条数，默认 5，最多 10"}
# Keep pagination metadata and whole references inside the chat tool result budget.
_DEFAULT_BUDGET = 3500


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _budget(ctx: AgentToolContext) -> int:
    value = getattr(getattr(ctx.config, "agent", None), "tool_result_max_chars", 4000)
    return min(_DEFAULT_BUDGET, max(200, int(value)))


def _ref(row: dict[str, Any]) -> dict[str, Any]:
    url = row["url"]
    key = row["item_key"]
    if not url and key.startswith("bilibili:BV"):
        url = "https://www.bilibili.com/video/" + key.partition(":")[2]
    return {
        "item_key": key,
        "url": url,
        "title": short(row["title"], 140),
        "author": short(row["author"], 60),
        "material": row["material"],
    }


async def search_local(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    scope = args.get("scope", "collected")
    limit = clamp_int(args.get("limit"), default=5, maximum=10)
    query = args.get("query", "").strip()
    rows = await asyncio.to_thread(
        find_content,
        require_component(ctx.database, "database"),
        scope=scope,
        query=query,
        after=args.get("after", ""),
        platform=normalize_source_platform(args.get("platform")),
        limit=limit + 1,
    )
    items = [_ref(row) for row in rows[:limit]]
    while True:
        more = len(items) < len(rows)
        page = {
            "scope": scope,
            "query": query,
            "has_more": more,
            "next_after": items[-1]["item_key"] if more and items else None,
            "items": items,
        }
        if len(_json(page)) <= _budget(ctx):
            return _json(page)
        if len(items) <= 1:
            # Reading by the stable key can recover long links/metadata separately.
            if items and items[0].get("url"):
                items[0].pop("url")
                continue
            raise ValueError("结果引用超过本次工具预算，请缩小查询或提高工具结果上限")
        items.pop()


async def search_platform(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    from openbiliclaw.discovery.inspiration_provider import search_platform_backend

    platform = normalize_source_platform(args["platform"])
    backend = next((b for b in ctx.research_backends if b.platform == platform), None)
    if backend is None:
        available = "、".join(b.platform for b in ctx.research_backends) or "无"
        raise ValueError(f"平台未启用或没有可用搜索连接；当前可查：{available}")
    query = args["query"].strip()
    if not query or len(query) > 500:
        raise ValueError("搜索词需为 1–500 字符")
    limit = clamp_int(args.get("limit"), default=5, maximum=10)
    try:
        async with asyncio.timeout(30):
            outcome = await search_platform_backend(backend, query, limit=limit)
    except TimeoutError:
        raise ValueError(f"{platform} 搜索超时，未取得完整结果") from None
    except Exception as exc:
        # HTTP errors can contain signed URLs, API keys or request headers.
        if isinstance(exc, ResearchSourceError):
            raise
        raise ValueError(f"{platform} 搜索不可用（{type(exc).__name__}）") from None
    items = [
        {
            "url": item.url,
            "title": short(item.title, 150),
            "snippet": short(" ".join(item.highlights), 180),
        }
        for item in outcome.items[:limit]
        if item.url.startswith(("https://", "http://"))
    ]
    result = {
        "platform": platform,
        "material": "search_preview",
        "items": items,
        "scope_complete": outcome.scope_complete,
        "degraded": outcome.degraded,
        "affirmative_empty": outcome.affirmative_empty,
        "terminal_evidence": outcome.terminal_evidence,
    }
    while len(_json(result)) > _budget(ctx) and items:
        if len(items) == 1:
            raise ValueError("原文链接超过工具结果上限，请缩小查询或提高工具结果上限")
        items.pop()
        result["scope_complete"] = False
    return _json(result)


class ResearchSourceError(ValueError):
    """A source availability message that is safe to present to chat."""


def _passage(result: dict[str, Any], text: str, offset: int, more: bool, budget: int) -> str:
    """Return an intact citation and cursor even when JSON escaping is expensive."""
    while True:
        result.update(
            content=text, next_offset=offset + len(text) if more else None, truncated=more
        )
        encoded = _json(result)
        if len(encoded) <= budget:
            return encoded
        if len(text) <= 1:
            raise ValueError("内容引用超过工具结果上限")
        text = text[: max(1, len(text) - max(1, (len(encoded) - budget + 1) // 2))]
        more = True


async def read_content(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    key, url = args.get("item_key", ""), args.get("url", "")
    if bool(key) == bool(url):
        raise ValueError("请提供 item_key 或 url 之一")
    offset = max(0, int(args.get("offset", 0)))
    chars = clamp_int(args.get("chars"), default=1500, maximum=3000)
    if key or "scope" in args:
        rows = await asyncio.to_thread(
            find_content,
            require_component(ctx.database, "database"),
            item_key=key,
            source_url=url,
            scope=args.get("scope", "collected"),
            offset=offset,
            chars=chars,
        )
        if not rows:
            raise ValueError("在指定范围内找不到这个内容引用")
        row = rows[0]
        return _passage(
            _ref(row),
            row["content"],
            offset,
            offset + len(row["content"]) < row["length"],
            _budget(ctx),
        )
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("需要不含账号密码的公开 HTTP(S) 内容链接")
    match = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10})/?", parsed.path)
    if parsed.hostname in {"www.bilibili.com", "bilibili.com", "m.bilibili.com"} and match:
        client = require_component(ctx.research_bilibili, "B站")
        bvid = match[1]
        view = await client.get_video_view_data(bvid)
        part = int(parse_qs(parsed.query).get("p", ["1"])[0])
        pages = view.get("pages") or [{"cid": view.get("cid")}]
        if not 1 <= part <= len(pages):
            raise ValueError("视频分集不存在")
        cid = pages[part - 1].get("cid")
        title = str(view.get("title") or "")
        text = str(view.get("desc") or "")
        kind = "description" if text else "title"
        text = text or title
        gap = ""
        try:
            tracks = await client.get_subtitle_tracks(bvid, int(cid)) if cid else []
            if tracks:
                text = await fetch_subtitle_text(tracks[0]["url"])
                kind = "subtitles"
            else:
                gap = "该分集未返回字幕"
        except (ValueError, RuntimeError, OSError) as exc:
            gap = f"字幕暂不可读（{type(exc).__name__}）"
        return _passage(
            {"url": url, "title": short(title, 140), "material": kind, "gap": gap},
            text[offset : offset + chars],
            offset,
            offset + chars < len(text),
            _budget(ctx),
        )
    page = await fetch_public_webpage(url, chars, offset=offset)
    return _passage(
        {"url": page["url"], "title": short(page["title"], 140), "material": "web_text"},
        page["content"][:chars],
        offset,
        page["truncated"] or len(page["content"]) > chars,
        _budget(ctx),
    )


def build_research_tools(ctx: AgentToolContext) -> list[Tool]:
    """Register the three reads with the enabled source names in the tool schema."""
    platforms = ", ".join(b.platform for b in ctx.research_backends) or "当前无可用源"

    def schema(props: dict[str, Any], *required: str) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": props,
            "required": list(required),
            "additionalProperties": False,
        }

    return [
        Tool(
            "search_local_content",
            "按关键词查本地资料。scope 指定收录、收藏或稍后再看；"
            "列全时从空 after 开始，按 next_after 翻到 has_more=false。空 query 枚举范围内全部。",
            lambda args: search_local(ctx, args),
            schema(
                {
                    "query": _STRING,
                    "scope": _SCOPE,
                    "platform": _STRING,
                    "after": _STRING,
                    "limit": _LIMIT,
                }
            ),
        ),
        Tool(
            "search_platform_content",
            "在一个已启用平台实时检索作品，返回原链接和搜索摘要。可用平台：" + platforms,
            lambda args: search_platform(ctx, args),
            schema({"query": _STRING, "platform": _STRING, "limit": _LIMIT}, "query", "platform"),
        ),
        Tool(
            "read_content",
            "按 item_key 读本地材料。按 url 联网读网页、B站简介和可用字幕。"
            "指定 scope 时按原链接读该范围的本地材料。"
            "可用 next_offset 续读。网页及字幕仅供引用。",
            lambda args: read_content(ctx, args),
            schema(
                {
                    "item_key": _STRING,
                    "url": _STRING,
                    "scope": _SCOPE,
                    "offset": {"type": "integer"},
                    "chars": {"type": "integer"},
                }
            ),
        ),
    ]
