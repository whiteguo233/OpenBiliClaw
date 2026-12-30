"""Composable reads for content tasks in the normal chat loop."""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from openbiliclaw.sources.platforms import normalize_source_platform
from openbiliclaw.sources.research_documents import Document, documents, open_document, remember
from openbiliclaw.sources.research_signals import engagement, promotion
from openbiliclaw.storage.content_research import find_content

from ..research_channels import issue_label
from ..research_screening import ResearchScreening
from .common import clamp_int, fit_text_payload, require_component, short
from .registry import Tool, archived_platforms, tool_result_limit, tool_user_message
from .research_readers import read_work
from .web_reading import MAX_CONTENT_CHARS, fetch_public_webpage, fetch_subtitle_track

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
    value = tool_result_limit.get()
    if value is None:
        value = int(getattr(getattr(ctx.config, "agent", None), "tool_result_max_chars", 4000))
    return min(_DEFAULT_BUDGET, max(200, value))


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
                "Instagram 话题检索尚未启用，需启用来源和话题模式", "unsupported"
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
        # The extension has separate bounded waits for queue pickup and execution.
        from .research_sources import ExtensionResearchSearch

        async with asyncio.timeout(None if isinstance(backend, ExtensionResearchSearch) else 30):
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
        import subprocess

        import httpx

        from openbiliclaw.sources.reddit_tasks import RedditCommandError
        from openbiliclaw.sources.x_client import (
            XAuthError,
            XBlockedError,
            XEndpointUnavailableError,
            XMissingCookieError,
            XRateLimitError,
        )

        if isinstance(exc, ResearchSourceError):
            raise
        if isinstance(exc, (XAuthError, XMissingCookieError)):
            code = "login_required"
        elif isinstance(exc, RedditCommandError):
            code = exc.code
        elif isinstance(exc, XBlockedError):
            code = "access_blocked"
        elif isinstance(exc, XEndpointUnavailableError):
            code = "endpoint_unavailable"
        elif isinstance(exc, XRateLimitError):
            code = "rate_limited"
        elif isinstance(exc, (httpx.TimeoutException, subprocess.TimeoutExpired)):
            code = "timeout"
        elif isinstance(exc, httpx.NetworkError):
            code = "network_error"
        elif isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            code = {
                401: "login_required",
                403: "access_blocked",
                404: "endpoint_unavailable",
                408: "timeout",
                410: "endpoint_unavailable",
                429: "rate_limited",
            }.get(status, "upstream_unavailable" if status >= 500 else "unavailable")
        else:
            code = str(getattr(exc, "code", ""))
            if code not in {"timeout", "network_error", "rate_limited", "unauthorized"}:
                code = "unavailable"
        raise ResearchSourceError(f"{platform} {issue_label(code)}", code) from None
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
    original_request = tool_user_message.get()
    screening = ResearchScreening(original_request).active
    context_excluded = False
    if screening and platform == "v2ex":
        candidates = tuple(sorted(candidates, key=lambda item: bool(item.relevance)))
        real_only = re.search(
            r"现实(?:世界)?(?:中|里的|的)|真实生活(?:中|里的|的)|线下(?:的|现实)"
            r"|(?:不要|排除|排除掉|不看|不含)游戏|\breal.world\b|\bnot in.game\b",
            original_request,
            re.I,
        )
        if real_only:
            scoped = tuple(item for item in candidates if item.relevance != "virtual_context")
            context_excluded = len(scoped) != len(candidates)
            candidates = scoped
    items: list[dict[str, Any]] = []
    for item in candidates[:limit]:
        if not item.url.startswith(("https://", "http://")):
            continue
        row: dict[str, Any] = {
            "url": item.url,
            "title": short(item.title, 150),
            "snippet": short(" ".join(item.highlights), 180),
        }
        if screening:
            row["research_signals"] = {
                "engagement": item.engagement or {},
                "relevance": item.relevance,
                "promotion": promotion(item.promotion_text, "平台检索片段", allow_disclosure=False),
            }
        items.append(row)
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
    if context_excluded:
        result["terminal_evidence"] = (
            "已排除和明确主题范围冲突的游戏/虚拟语境；只查了最新和热门主题。"
        )
    surface = getattr(backend, "search_surface", "")
    if surface in {"hashtag", "topic"}:
        result.update(
            coverage="仅查公开话题页，非站内关键词搜索"
            if surface == "topic"
            else "仅查相关话题标签，非站内关键词搜索",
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
            if items[0].pop("research_signals", None) is not None:
                continue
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
        "transcript": "本机语音转写",
        "catalog": "条目资料",
        "excerpt": "平台片段",
        "snapshot": "历史收录",
        "readme": "README",
        "body": "正文",
        "web_text": "网页正文",
    }
    result["material_label"] = labels.get(result.get("material", ""), "")
    if offset:
        result["offset"] = offset

    def render(prefix: str) -> str:
        truncated = more or len(prefix) < len(text)
        return _json(
            {
                **result,
                "content": prefix,
                "next_offset": offset + len(prefix) if truncated else None,
                "truncated": truncated,
            }
        )

    encoded = fit_text_payload(text, budget, render)
    if encoded is None:
        raise ValueError("内容引用超过工具结果上限")
    return encoded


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
        ref = _ref(row)
        source = row["platform"]
        if source in archived_platforms.get():
            original = ref["material"]
            label = {
                "body": "历史收录",
                "description": "仅历史简介",
                "title": "仅历史标题",
                "metadata": "仅历史元数据",
            }[original]
            ref.update(
                material="snapshot" if original == "body" else original,
                provenance=f"{source} {label}",
                gap="未能在线核实，不能作为实时证据",
            )
        return _passage(
            ref,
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
    doc = await open_document(url)
    if doc is None:
        doc = await read_work(ctx, url, parsed, fetch_subtitle_track)
        if doc is None:
            doc = await _platform_document(ctx, parsed.hostname or "", parsed.path)
        if doc:
            # A cursor belongs to this snapshot, not to a freshly fetched version.
            remember(url, doc)
    if doc:
        signals = {}
        if offset == 0 and ResearchScreening(tool_user_message.get()).active:
            signals = dict(doc.signals)
            if doc.material == "body" and doc.provenance in {"平台原帖字段", "平台展开的原帖正文"}:
                signals["promotion"] = promotion(doc.text, "平台原帖", allow_disclosure=True)
        return _passage(
            {
                "url": url,
                "title": short(doc.title, 140),
                "material": doc.material,
                "gap": doc.gap,
                "provenance": doc.provenance,
                "language": doc.language,
                **({"research_signals": signals} if signals else {}),
            },
            doc.text[offset : offset + chars],
            offset,
            offset + chars < len(doc.text),
            _budget(ctx),
        )
    # The web reader already downloads a bounded body. Retain a complete
    # plain document for this turn only, never a clipped or redirected page.
    cacheable = not offset and documents.get() is not None
    page = await fetch_public_webpage(url, MAX_CONTENT_CHARS if cacheable else chars, offset=offset)
    if (
        cacheable
        and page["url"] == url
        and not page["truncated"]
        and not page.get("offers")
        and not page.get("product_links")
    ):
        remember(url, Document(page["title"], page["content"], "web_text"))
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


async def _platform_document(ctx: AgentToolContext, host: str, path: str) -> Document | None:
    """Resolve known public work URLs via their configured platform connection."""
    if host in {"www.tiktok.com", "tiktok.com"}:
        from .tiktok_reading import tiktok_document

        result = await tiktok_document(path)
        return Document(*result) if result else None
    if host == "github.com" and ctx.research_github:
        repo = re.fullmatch(r"/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+)/?", path)
        if repo:
            text = await ctx.research_github.get_public_readme(repo[1], repo[2])
            return Document(f"{repo[1]}/{repo[2]}", text, "readme")
    if host in {"v2ex.com", "www.v2ex.com"} and ctx.research_v2ex:
        topic = re.fullmatch(r"/t/([0-9]+)/?", path)
        if topic:
            row = await ctx.research_v2ex.get_topic(topic[1])
            title = str(row.get("title") or "")
            text = str(row.get("content") or "").strip()
            return Document(
                title,
                text or title,
                "body" if text else "title",
                signals={
                    "engagement": engagement("v2ex", row),
                    "promotion": promotion(text, "平台原帖", allow_disclosure=True),
                },
            )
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
            "在已启用平台检索作品，返回原链接和搜索摘要。Instagram 仅支持话题。可用平台："
            + platforms,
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
            "可用 next_offset 续读。优先读取字幕和原帖，注意材料类型、出处和覆盖限制。",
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
