"""Search terms that share a cooldown across generation and queueing."""

import re


def keyword_family_key(value: object) -> str:
    """Collapse a query plus generic trailing style markers to one family.

    The rule stays intentionally narrow: only suffixes that add no new
    search subject are stripped. Different entities or mechanisms remain
    distinct, while ``同一事件 争议`` and ``同一事件 争议 复盘`` share a
    cooldown family.
    """

    key = re.sub(r"[\W_]+", "", str(value or "").strip().casefold())
    if not key:
        return ""
    suffixes = (
        "深度解析",
        "技术解析",
        "原理解析",
        "复盘分析",
        "实测评测",
        "入门教程",
        "完整教程",
        "详细教程",
        "教程",
        "复盘",
        "解析",
        "分析",
        "盘点",
        "解说",
        "科普",
        "测评",
        "评测",
        "实测",
        "推荐",
        "攻略",
        "教学",
        "explained",
        "tutorial",
        "analysis",
        "review",
        "guide",
        "tips",
    )
    changed = True
    while changed:
        changed = False
        for suffix in suffixes:
            if key.endswith(suffix) and len(key) > len(suffix):
                key = key[: -len(suffix)]
                changed = True
                break
    return key
