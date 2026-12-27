"""LLM-based xiaohongshu-style keyword generator.

Rewrites SoulProfile interest tags into xhs-flavored search queries —
concrete, lifestyle-oriented, long-tail — so the extension's background
dispatcher can search xhs in a way that matches how real users browse.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from openbiliclaw.llm.task_options import without_core_memory_kwargs
from openbiliclaw.soul.profile_views import ranked_query_interest_names

if TYPE_CHECKING:
    from openbiliclaw.llm.service import LLMService
    from openbiliclaw.soul.profile import OnionProfile, SoulProfile

logger = logging.getLogger(__name__)


_SYSTEM_PROMPT = """\
请根据 user 消息的 <profile_summary> 生成指定数量的小红书搜索词。
优先从不同兴趣中各选一个具体对象，结合生活场景、操作方法或真实体验来写。口语化，以 2–8 个字为主，\
避开 disliked_topics、宽泛分类和照搬的 B 站标题。
只返回 JSON 对象，唯一字段 "keywords" 为不重复的字符串数组。"""


def _build_user_prompt(profile: SoulProfile | OnionProfile, count: int) -> str:
    # Query-trimmed profile: the same MMR-reduced taste shape the main
    # search/explore/keyword_planner paths use for query generation. Lazy import
    # keeps sources/ off discovery/ at module load. Deterministic (no embedding
    # lookup passed) so the prompt-cache prefix stays byte-stable.
    from openbiliclaw.discovery.strategies._utils import (
        build_query_generation_profile_summary,
    )
    from openbiliclaw.llm.prompts import render_platform_query_json

    # The helper is annotated for SoulProfile but supports OnionProfile too
    # (back-compat properties); the producer hands us either.
    summary = build_query_generation_profile_summary(cast("SoulProfile", profile))
    return (
        "<profile_summary>\n"
        + render_platform_query_json(summary)
        + "\n</profile_summary>\n\n"
        + "请基于上面画像里的兴趣（interests / interest_domains），避开 disliked_topics，"
        + f"输出 {count} 个小红书风格关键词。"
    )


async def generate_xhs_keywords(
    llm_service: LLMService,
    profile: SoulProfile | OnionProfile,
    *,
    count: int = 5,
) -> list[str]:
    """Generate up to ``count`` xhs-style search keywords from *profile*.

    Falls back to the profile's interest names (deterministic) when the LLM is
    unavailable / fails / returns nothing usable, so the unified keyword planner
    (and the legacy path) never loses xhs to a transient LLM failure. Returns an
    empty list when the request is empty or the profile has no usable interests.
    """
    fallback = ranked_query_interest_names(profile, count)
    if not fallback:
        return []
    keywords = await _llm_xhs_keywords(llm_service, profile, count)
    return keywords or fallback


async def _llm_xhs_keywords(
    llm_service: LLMService,
    profile: SoulProfile | OnionProfile,
    count: int,
) -> list[str]:
    """The LLM attempt; returns ``[]`` on any failure so the caller can fall back."""
    try:
        complete_structured = llm_service.complete_structured_task
        response = await complete_structured(
            system_instruction=_SYSTEM_PROMPT,
            user_input=_build_user_prompt(profile, count),
            temperature=0.8,
            max_tokens=512,
            caller="sources.xhs.keyword_gen",
            **without_core_memory_kwargs(complete_structured),
        )
    except Exception as exc:
        logger.warning("xhs keyword LLM call failed: %s", exc)
        return []

    from openbiliclaw.llm.prompts import parse_platform_search_terms

    return (parse_platform_search_terms(response, key="keywords") or [])[:count]
