"""Bind explicit saved-list restrictions to the current content task."""

from __future__ import annotations

import re
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

from .tools.registry import ToolRegistry

# Common explicit source selections. Ordinary mentions ("我收藏过…最近有什么新的？")
# leave all tools available. Only the user's own turns can select/release a scope.
_COLLECTION = re.compile(
    r"(?:(?:只(?:能|允许|許)?|仅|僅)(?:用|使用|参考|參考|从|從|在|看|查|搜索|搜尋|读|讀|检索)"
    r"|仅限|僅限|限定(?:于|於)?)(?:在|从|從)?"
    r"(?:我(?:的)?|本地)?(收藏|稍[后後]再看)"
    r"|(?:列出|列举|列舉|找出|整理)(?:我(?:的)?)?(收藏|稍[后後]再看)(?:夹|夾)?[里裡中内內]的?(?:全部|所有|每[个個条條])"
    r"|(?:only (?:use|search|read)|exclusively (?:from|in)) "
    r"(?:my |the )?(favorites|favourites|watch later)",
    re.I,
)
_EXPAND = re.compile(
    r"(?<!不)(?:允许|可以|也|继续|再)(?:到|去)?(?:联网|上网|全网|跨平台)"
    r"|换个(?:话题|任务)|new task|(?<!not )search online",
    re.I,
)
_FOLLOWUP = re.compile(
    r"刚才|剛才|上[一面述]|第[\d一二三四五六七八九十]+[个条项個條項]"
    r"|这[些几个条]|那[些几个条]|^继续|^只[看要]|the (first|second|third)|^continue",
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
