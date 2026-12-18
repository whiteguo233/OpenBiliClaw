"""Turn-local channel coverage and bounded, fair selection of search hits."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from openbiliclaw.sources.platforms import (
    SOURCE_FAMILY_RULES,
    infer_source_platform_from_url,
    normalize_source_platform,
)

if TYPE_CHECKING:
    from .tools.registry import ToolResult

_STOP = {
    "login_required",
    "unauthorized",
    "verification_required",
    "access_blocked",
    "navigation_failed",
    "endpoint_unavailable",
    "unsupported",
    "disabled",
    "cooldown",
    "rate_limited",
    "disconnected",
    "unconfirmed",
    "public_page_unavailable",
}
_REASONS = {
    "login_required": "需要登录",
    "unauthorized": "需要登录",
    "verification_required": "需要人工验证",
    "access_blocked": "站点限制访问",
    "endpoint_unavailable": "搜索接口不可用",
    "navigation_failed": "浏览器未能打开搜索页",
    "disconnected": "扩展未连接到页面",
    "unsupported": "不支持关键词搜索",
    "disabled": "没有启用搜索连接",
    "cooldown": "平台正在冷却",
    "rate_limited": "达到请求限额",
    "timeout": "请求超时",
    "network_error": "网络连接失败",
    "upstream_unavailable": "站点服务暂不可用",
    "invalid_response": "返回内容无法解析",
    "connection_failed": "网络连接失败",
    "blocked_target": "未通过公开地址校验，未读取网页",
    "unresolved_host": "域名解析失败",
    "unconfirmed": "搜索页未返回可核验的内容",
    "public_page_unavailable": "公开话题页暂不可用",
    "not_found": "未找到可公开读取的原文",
}


def issue_label(reason: str) -> str:
    """Only display recognized problems; providers may include private response data."""
    return _REASONS.get(reason, "搜索失败")


def channel(name: str, args: dict[str, Any]) -> str:
    """Identify the actual destination even for a failed read with no response."""
    if name == "search_local_content" or args.get("item_key") or args.get("scope"):
        return "本地"
    if name == "search_web":
        return "网页"
    if name == "search_platform_content":
        family = normalize_source_platform(args.get("platform"))
        return family if any(r.family == family for r in SOURCE_FAMILY_RULES) else "平台"
    url = str(args.get("url") or "")
    try:
        return infer_source_platform_from_url(url) or (
            urlsplit(url).hostname or "原文"
        ).removeprefix("www.")
    except ValueError:
        return "原文"


@dataclass
class _Search:
    issue: str = ""
    hits: bool = False
    coverage: str = ""
    last_count: int = 0
    last_issue: str = ""
    blocked: str = ""
    connection_issue: bool = False
    reused: bool = False


class ResearchChannels:
    """Separate discovery failures from document evidence. Never echo upstream errors."""

    def __init__(self, requested: tuple[str, ...]) -> None:
        self.searches: dict[str, _Search] = {}
        self.read_failures: dict[tuple[str, str], str] = {}
        self.read_stopped: set[str] = set()
        self._v2ex_results: dict[str, ToolResult] = {}
        self._pending: dict[str, deque[dict[str, Any]]] = {}
        self._title_only: set[str] = set()
        self._seen: set[tuple[str, str]] = set()
        self._per_source: dict[str, int] = {}
        # The initial pass can open at least one hit per named platform plus
        # local and web. A repeated URL never spends a slot.
        self._remaining = max(6, len(requested) + 2)

    def observe(
        self, name: str, args: dict[str, Any], result: ToolResult, page: dict[str, Any]
    ) -> None:
        # An action denied by the turn policy never reached the upstream.
        # It must not overwrite an earlier real result or imply a site failure.
        if result.error == "source_scope":
            return
        source = channel(name, args)
        if name.startswith("search_"):
            state = self.searches.setdefault(source, _Search())
            state.reused = result.reason == "turn_cache"
            state.connection_issue = not result.ok and result.reason in {
                "timeout",
                "network_error",
                "connection_failed",
                "upstream_unavailable",
                "invalid_response",
            }
            if not result.ok:
                if result.reason in _STOP:
                    state.blocked = result.reason
                state.issue = state.last_issue = issue_label(result.reason)
                return
            rows = page.get("items", page.get("results"))
            # V2EX searches the latest/hot feeds. Repeating identical tool
            # arguments in this turn cannot extend that bounded scope.
            if (
                source == "v2ex"
                and page.get("coverage")
                and isinstance(rows, list)
                and not page.get("degraded")
                and not state.reused
                and len(self._v2ex_results) < 4
            ):
                self._v2ex_results[json.dumps(args, sort_keys=True)] = result
            if page.get("coverage"):
                state.coverage = {
                    "v2ex": "只查了最新和热门主题",
                    "tiktok": "只查了相关话题标签",
                    "instagram": "只查了公开话题页",
                }.get(source, "")
            state.last_count = len(rows) if isinstance(rows, list) else 0
            if rows and isinstance(rows, list):
                if name == "search_local_content" and args.get("platform"):
                    platform = normalize_source_platform(args["platform"])
                    if all(isinstance(r, dict) and r.get("material") == "title" for r in rows):
                        self._title_only.add(platform)
                    else:
                        self._title_only.discard(platform)
                state.hits = True
                state.issue = ""
            elif page.get("terminal_evidence") == "cooldown":
                state.blocked = "cooldown"
                state.issue = _REASONS["cooldown"]
            else:
                if page.get("affirmative_empty") and not page.get("degraded"):
                    state.issue = "本次检索范围内无匹配"
                elif page.get("degraded") or not isinstance(rows, list):
                    state.issue = "结果不完整，无法确认有无匹配"
                else:
                    state.issue = "本批未找到匹配"
            state.last_issue = state.issue
            if state.hits and not state.last_count and not page.get("degraded"):
                state.issue = ""
            return
        if not result.ok and result.reason in _STOP:
            self.read_stopped.add(source)
        key = (source, str(args.get("item_key") or args.get("url") or ""))
        if result.ok and str(page.get("content") or "").strip():
            self.read_failures.pop(key, None)
        else:
            self.read_failures[key] = _REASONS.get(result.reason, "部分链接未能读取原文")

    def prior_search(self, name: str, args: dict[str, Any]) -> ToolResult | None:
        """After scope checks, honor existing restrictions before reusing a result."""
        from .tools.registry import ToolResult

        if name != "search_platform_content":
            return None
        source = channel(name, args)
        state = self.searches.get(source)
        if not state or not state.blocked or source == "平台":
            if source == "v2ex" and (
                prior := self._v2ex_results.get(json.dumps(args, sort_keys=True))
            ):
                return replace(prior, reason="turn_cache")
            return None
        return ToolResult(
            ok=False,
            content=f"{source} {_REASONS[state.blocked]}，本轮不重复请求。",
            error="source_unavailable",
            reason=state.blocked,
        )

    def summary(self, name: str, args: dict[str, Any]) -> str:
        """A safe, compact per-search label for the saved SSE event."""
        if name not in {"search_platform_content", "search_web", "search_local_content"}:
            return ""
        source = channel(name, args)
        state = self.searches.get(source)
        if state is None:
            return ""
        status = state.last_issue or f"本批 {state.last_count} 条"
        if state.reused:
            status = "复用本轮结果，" + status
        if name == "search_local_content" and args.get("platform"):
            platform = normalize_source_platform(args["platform"])
            status = f"{platform} 历史收录，{status}"
            if platform in self._title_only and not state.last_issue:
                status += "，仅标题"
        return " · ".join(filter(None, (source, status, state.coverage)))

    def restricted_access(self, source: str) -> bool:
        """Distinguish unavailable connections from an actual empty search."""
        state = self.searches.get(source)
        return bool(
            state
            and not state.hits
            and (
                state.connection_issue
                or state.blocked
                and state.blocked not in {"unsupported", "disabled"}
            )
        )

    def needs_read(self, source: str) -> bool:
        """A known block or empty batch cannot be repaired by repeating the same plan."""
        state = self.searches.get(source)
        return state is None or (not state.blocked and (state.hits or not state.issue))

    def notes(self) -> str:
        notes = []
        for source, state in self.searches.items():
            parts = [p for p in (state.coverage, state.issue) if p]
            if parts:
                notes.append(f"{source}（{'，'.join(parts)}）")
        for (src, _), reason in self.read_failures.items():
            search = self.searches.get(src)
            prefix = f"本批命中 {search.last_count} 条，" if search and search.last_count else ""
            notes.append(f"{src}（{prefix}{reason}）")
        notes.extend(f"{source}（本批历史收录仅标题）" for source in sorted(self._title_only))
        return "、".join(dict.fromkeys(notes))

    def offer(self, source: str, read: dict[str, Any]) -> None:
        """Keep a small reserve per source for a second pass through the results."""
        key = (str(read.get("scope") or ""), str(read.get("item_key") or read.get("url")))
        if key in self._seen or not self._remaining:
            return
        pool = self._pending.setdefault(source, deque())
        if len(pool) < 2:
            pool.append(read)
            self._seen.add(key)

    def take(self) -> dict[str, Any] | None:
        if not self._remaining:
            return None
        source = min(
            (s for s, q in self._pending.items() if q),
            key=lambda s: self._per_source.get(s, 0),
            default=None,
        )
        if source is None:
            return None
        self._remaining -= 1
        self._per_source[source] = self._per_source.get(source, 0) + 1
        return self._pending[source].popleft()
