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
    platform = normalize_source_platform(args.get("platform"))
    rows = await asyncio.to_thread(
        find_content,
        require_component(ctx.database, "database"),
        scope=scope,
        query=query,
        after=args.get("after", ""),
        platform=platform,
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
        if platform:
            page["platform"] = platform
        if not items and platform:
            page["hint"] = "本次只查了所列平台。用户未限定平台时可省略 platform 再查。"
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
        if platform == "instagram":
            raise ResearchSourceError(
                "Instagram 当前只支持话题和作者发现，未提供关键词搜索", "unsupported"
            )
        twitter = getattr(getattr(ctx.config, "sources", None), "twitter", None)
        if platform == "twitter" and getattr(twitter, "enabled", False):
            raise ResearchSourceError("X 关键词搜索需要可用的站点登录连接", "login_required")
        available = "、".join(b.platform for b in ctx.research_backends) or "无"
        raise ResearchSourceError(
            f"平台未启用或没有可用搜索连接；当前可查：{available}", "disabled"
        )
    query = args["query"].strip()
    if not query or len(query) > 500:
        raise ValueError("搜索词需为 1–500 字符")
    limit = clamp_int(args.get("limit"), default=5, maximum=10)
    search_query = query
    repository_name = ""
    if platform == "github":
        project = re.fullmatch(
            r"([A-Za-z0-9][A-Za-z0-9_.-]*)\s*(?:的)?(?:官方|official)\s*(?:源码|源代码|代码|source)?\s*(?:仓库|repository|repo)",
            query,
            re.I,
        )
        if project:
            repository_name = project[1].casefold()
            search_query = f"{project[1]} in:name"
    try:
        async with asyncio.timeout(30):
            # Bilibili also matches promotional links in descriptions. The live
            # Blender query put an unrelated animation between two tutorials.
            pool_limit = min(10, limit * 2) if platform == "bilibili" else limit
            if repository_name:
                # A popular add-on ranked above the actual Blender repository in live search.
                pool_limit = max(5, limit)
            outcome = await search_platform_backend(backend, search_query, limit=pool_limit)
    except TimeoutError:
        raise ResearchSourceError(f"{platform} 搜索超时，未取得完整结果", "timeout") from None
    except Exception as exc:
        # HTTP errors can contain signed URLs, API keys or request headers.
        from openbiliclaw.sources.x_client import XMissingCookieError

        if isinstance(exc, XMissingCookieError):
            raise ResearchSourceError(
                "X 关键词搜索需要可用的站点登录连接", "login_required"
            ) from None
        if isinstance(exc, ResearchSourceError):
            raise
        code = str(getattr(exc, "code", ""))
        if code in {"timeout", "network_error", "rate_limited", "unauthorized"}:
            raise ResearchSourceError(f"{platform} 搜索不可用（{code}）", code) from None
        raise ResearchSourceError(f"{platform} 搜索不可用（{type(exc).__name__}）") from None
    candidates = outcome.items
    if repository_name:
        candidates = tuple(
            item
            for item in candidates
            if item.title.rsplit("/", 1)[-1].casefold() == repository_name
        )
    if platform == "bilibili":
        terms = set(re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", query.casefold()))
        candidates = tuple(
            sorted(
                candidates,
                key=lambda item: sum(word in item.title.casefold() for word in terms),
                reverse=True,
            )
        )
    items = [
        {
            "url": item.url,
            "title": short(item.title, 150),
            "snippet": short(" ".join(item.highlights), 180),
        }
        for item in candidates[:limit]
        if item.url.startswith(("https://", "http://"))
    ]
    result = {
        "platform": platform,
        "query": search_query,
        "material": "search_preview",
        "items": items,
        "scope_complete": False if len(candidates) > limit else outcome.scope_complete,
        "degraded": outcome.degraded,
        "affirmative_empty": outcome.affirmative_empty,
        "terminal_evidence": outcome.terminal_evidence,
        **(
            {
                "coverage": "仅在最新和热门主题中筛选，不代表站内全文搜索",
                "scope_complete": False,
                "affirmative_empty": False,
            }
            if platform == "v2ex"
            else {}
        ),
    }
    if getattr(backend, "search_surface", "") == "hashtag":
        result.update(
            coverage="仅查相关话题标签，非站内关键词搜索",
            scope_complete=False,
            affirmative_empty=False,
        )
    if repository_name and not candidates:
        result.update(
            scope_complete=False,
            affirmative_empty=False,
            degraded=True,
            terminal_evidence="在本批候选里未核实同名源码仓库，可用作者名或项目网址继续核对",
        )
    while len(_json(result)) > _budget(ctx) and items:
        if len(items) == 1:
            raise ValueError("原文链接超过工具结果上限，请缩小查询或提高工具结果上限")
        items.pop()
        result["scope_complete"] = False
    return _json(result)


class ResearchSourceError(ValueError):
    """A source availability message that is safe to present to chat."""

    def __init__(self, message: str, code: str = "unavailable") -> None:
        super().__init__(message)
        self.code = code


def _passage(result: dict[str, Any], text: str, offset: int, more: bool, budget: int) -> str:
    """Return an intact citation and cursor even when JSON escaping is expensive."""
    labels = {
        "title": "标题",
        "metadata": "元数据",
        "description": "简介",
        "subtitles": "字幕",
        "readme": "README",
        "body": "正文",
        "web_text": "网页正文",
    }
    result["material_label"] = labels.get(result.get("material", ""), "")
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
    if parsed.port not in {None, 80, 443}:
        raise ValueError("仅支持标准网页端口（80 或 443）")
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
    if parsed.hostname in {"www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"}:
        if parsed.hostname == "youtu.be":
            video_id = parsed.path.strip("/")
        elif parsed.path == "/watch":
            video_id = parse_qs(parsed.query).get("v", [""])[0]
        else:
            video_id = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            from openbiliclaw.youtube.client import get_public_video_metadata

            title, author = await get_public_video_metadata(video_id)
            text = f"{title}\n{author}".strip()
            return _passage(
                {
                    "url": url,
                    "title": short(title, 140),
                    "material": "metadata",
                    "gap": "仅取得视频标题和作者，未取得字幕或视频正文",
                },
                text[offset : offset + chars],
                offset,
                offset + chars < len(text),
                _budget(ctx),
            )
    original = await _platform_document(ctx, parsed.hostname or "", parsed.path)
    if original:
        title, text, material = original
        return _passage(
            {"url": url, "title": short(title, 140), "material": material},
            text[offset : offset + chars],
            offset,
            offset + chars < len(text),
            _budget(ctx),
        )
    page = await fetch_public_webpage(url, chars, offset=offset)
    return _passage(
        {
            "url": page["url"],
            "title": short(page["title"], 140),
            "material": "web_text",
            **({"offers": page["offers"]} if page.get("offers") else {}),
            **({"product_links": page["product_links"]} if page.get("product_links") else {}),
        },
        page["content"][:chars],
        offset,
        page["truncated"] or len(page["content"]) > chars,
        _budget(ctx),
    )


async def _platform_document(
    ctx: AgentToolContext, host: str, path: str
) -> tuple[str, str, str] | None:
    """Resolve known public work URLs via their configured platform connection."""
    if host in {"www.tiktok.com", "tiktok.com"}:
        from .tiktok_reading import tiktok_document

        return await tiktok_document(path)
    if host == "github.com" and ctx.research_github:
        repo = re.fullmatch(r"/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/?", path)
        if repo:
            text = await ctx.research_github.get_public_readme(repo[1], repo[2])
            return f"{repo[1]}/{repo[2]}", text, "readme"
    if host in {"bgm.tv", "bangumi.tv", "chii.in"} and ctx.research_bangumi:
        subject = re.fullmatch(r"/subject/([0-9]+)/?", path)
        if subject:
            row = await ctx.research_bangumi.get_subject(int(subject[1]))
            title = str(row.get("name_cn") or row.get("name") or "")
            description = str(row.get("summary") or "").strip()
            return title, description or title, "description" if description else "title"
    if host in {"v2ex.com", "www.v2ex.com"} and ctx.research_v2ex:
        topic = re.fullmatch(r"/t/([0-9]+)/?", path)
        if topic:
            row = await ctx.research_v2ex.get_topic(topic[1])
            title = str(row.get("title") or "")
            text = str(row.get("content") or "").strip()
            return title, text or title, "body" if text else "title"
    return None


def build_research_tools(ctx: AgentToolContext) -> list[Tool]:
    """Register the three reads with the enabled source names in the tool schema."""
    enabled = tuple(dict.fromkeys(b.platform for b in ctx.research_backends))
    platforms = ", ".join(enabled) or "当前无可用源"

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
            "未限定本地平台时省略 platform。多个词用空格分开。"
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
            schema(
                {
                    "query": _STRING,
                    "platform": _STRING,
                    "limit": _LIMIT,
                },
                "query",
                "platform",
            ),
            source_platforms=enabled,
            extension_platforms=frozenset(
                b.platform for b in ctx.research_backends if getattr(b, "uses_extension", False)
            ),
        ),
        Tool(
            "read_content",
            "按 item_key 读本地材料。按公网 URL 阅读时只传 url，省略 scope 和 item_key。"
            "只有要在本地按原链接复核时才指定 scope。"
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
