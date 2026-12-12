"""Bind explicit saved-list restrictions to the current content task."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.platforms import (
    SOURCE_FAMILY_RULES,
    infer_source_platform_from_url,
    normalize_source_platform,
)

from .tools.registry import ToolRegistry

# Common explicit source selections. Ordinary mentions ("我收藏过…最近有什么新的？")
# leave all tools available. Only the user's own turns can select/release a scope.
_COLLECTION = re.compile(
    r"(?:(?:只(?:能|允许|許)?|仅|僅)(?:用|使用|参考|參考|从|從|在|看|查|搜索|搜尋|读|讀|检索)"
    r"|仅限|僅限|限定(?:于|於)?)(?:在|从|從)?"
    r"(?:我(?:之前|以前)?(?:的)?|本地)?(收藏|稍[后後]再看)"
    r"|(?:列出|列举|列舉|找出|整理)(?:我(?:的)?)?(收藏|稍[后後]再看)(?:夹|夾)?[里裡中内內]的?(?:全部|所有|每[个個条條])"
    r"|(?:only (?:use|search|read)|exclusively (?:from|in)) "
    r"(?:my |the )?(favorites|favourites|watch later)",
    re.I,
)
_EXPAND = re.compile(
    r"(?<!不)(?:允许|可以|也|继续|再)(?:到|去)?(?:联网|上网|全网|跨平台)"
    r"|解除限制|放开限制|也(?:搜|查|看)其他|换个(?:话题|任务)|new task|(?<!not )search online",
    re.I,
)
_FOLLOWUP = re.compile(
    r"刚才|剛才|上[一面述]|第[\d一二三四五六七八九十]+[个条项個條項款]"
    r"|^那(?:么|款|再|价格)|^(?:请)?再(?:查|搜|看|比较|试)|^(?:请)?重(?:试|新打开|新读)|^其中|这[些几个条]|那[些几个条]"
    r"|^继续|^只[看要]|the (first|second|third)|^continue",
    re.I,
)


def collection_scope(request: str, prior_user_turns: Iterable[str] = ()) -> str:
    """Recognize an explicit collection scope and carry it across referential followups."""
    for text in (request, *reversed(tuple(prior_user_turns))):
        if _EXPAND.search(text):
            return ""
        match = _COLLECTION.search(text)
        if match and not re.search(r"(?:不(?:要|用)?|别|別)$", text[: match.start()]):
            kind = next(group.lower() for group in match.groups() if group)
            return "favorite" if kind in {"收藏", "favorites", "favourites"} else "watch_later"
        if not _FOLLOWUP.search(text):
            break
    return ""


def _in_collection(
    handler: Callable[[dict[str, Any]], Any], scope: str, args: dict[str, Any]
) -> Any:
    return handler({**args, "scope": scope})


def restrict_collection_tools(tools: ToolRegistry, scope: str) -> ToolRegistry:
    """Limit this invocation to local lookup and reads of actual list members."""
    subset = ToolRegistry()
    for name in ("search_local_content", "read_content"):
        tool = tools.get(name)
        if tool is not None:
            subset.register(
                replace(
                    tool,
                    handler=partial(_in_collection, tool.handler, scope),
                )
            )
    return subset


_OFFLINE = re.compile(
    r"(?:别|不要|不必|不用|无需|禁止)(?:去|再)?(?:上网|联网|查网)|"
    r"(?:只|仅)(?:限|使用|参考|看|查|用|搜|在|从)(?:我(?:的)?)?本地|"
    r"\boffline only\b|only (?:use|search) local|do not (?:search|browse)",
    re.I,
)
_ONLY = re.compile(
    r"(?<!不)(?<!不要)(?<!别)(?:(?:只|仅)(?:能|允许)?(?:限于?|使用|参考|根据|搜索|在|看|用|查|搜|从)|"
    r"\bonly (?:use|on|from|search)\b)\s*(?:在|从)?",
    re.I,
)
_LINKS = re.compile(
    r"^(?:我给的|下[面列]|以下|这|给定的|these|the)?.{0,8}(?:链接|页面|网址|links?|pages?)|^https?://",
    re.I,
)
_PLATFORM_NAMES = {
    "bilibili": r"B\s*站|哔哩哔哩",
    "xiaohongshu": "小红书",
    "douyin": "抖音",
    "zhihu": "知乎",
    "weibo": "微博",
    "youtube": "油管",
    "twitter": r"推特|(?<![A-Za-z0-9])X(?![A-Za-z0-9]|\s*\d)",
    "linuxdo": "L站",
}
_STORES = {"京东": "jd.com", "天猫": "tmall.com", "淘宝": "taobao.com"}


def named_platforms(text: str) -> tuple[str, ...]:
    """Return supported source names in the order the user requested them."""
    # Quoted keywords are data. Searching for “GitHub” on Bilibili must
    # not implicitly add GitHub as a destination.
    text = re.sub(
        r'(?:搜索|搜一下|检索|关键词|search for)\s*[：:]?\s*[「“"]([^」”"\n]+)[」”"]',
        " ",
        text,
        flags=re.I,
    )
    found = []
    for rule in SOURCE_FAMILY_RULES:
        aliases = [re.escape(alias) for alias in rule.platform_aliases if len(alias) > 2]
        pattern = r"(?<![A-Za-z0-9])(?:" + "|".join(aliases) + r")(?![A-Za-z0-9])"
        if rule.family in _PLATFORM_NAMES:
            pattern += "|" + _PLATFORM_NAMES[rule.family]
        if aliases and (match := re.search(pattern, text, re.I)):
            found.append((match.start(), rule.family))
    return tuple(name for _, name in sorted(found))


@dataclass(frozen=True)
class SourceScope:
    """User-selected sources for one turn, independent of the model and research task."""

    local: str = ""
    platforms: tuple[str, ...] = ()
    urls: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    links_only: bool = False

    @property
    def restricted(self) -> bool:
        return bool(self.local or self.platforms or self.domains or self.links_only)

    def allows_url(self, url: str) -> bool:
        if not self.restricted:
            return True
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            return bool(
                parsed.scheme in {"http", "https"}
                and host
                and (
                    url in self.urls
                    or infer_source_platform_from_url(url) in self.platforms
                    or any(host == d or host.endswith("." + d) for d in self.domains)
                )
            )
        except ValueError:
            return False

    def permits(self, name: str, args: dict[str, Any]) -> bool:
        """Apply before dispatch, including automatic follow-ups and explicit tools."""
        if not self.restricted:
            return True
        if self.local:
            # The per-turn registry binds both handlers to the selected local scope.
            return name in {"read_content", "search_local_content"}
        if name == "search_platform_content":
            return normalize_source_platform(args.get("platform")) in self.platforms
        if name in {"read_content", "read_webpage"}:
            return not ("scope" in args or args.get("item_key")) and self.allows_url(
                str(args.get("url") or "")
            )
        return name == "submit_purchase_choice"


def source_scope(request: str, prior_user_turns: Iterable[str] = ()) -> SourceScope:
    """A new choice replaces a previous one. Only referential turns inherit restrictions."""
    for text in (request, *reversed(tuple(prior_user_turns))):
        if local := collection_scope(text):
            return SourceScope(local=local)
        if _OFFLINE.search(text):
            return SourceScope(local="collected")
        if match := _ONLY.search(text):
            clause = re.split(r"[，。；！？?!;\n]", text[match.end() :], maxsplit=1)[0]
            if _LINKS.search(clause):
                return SourceScope(urls=tuple(extract_urls(text)), links_only=True)
            platforms = named_platforms(clause)
            domains = tuple(domain for name, domain in _STORES.items() if name in clause)
            if platforms or domains:
                return SourceScope(platforms=platforms, domains=domains)
        if _EXPAND.search(text) or not _FOLLOWUP.search(text):
            break
    return SourceScope()
