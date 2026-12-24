"""Extract native, available engagement and conservative promotion evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

METRIC_LABELS = {
    "views": "播放",
    "likes": "点赞",
    "coins": "投币",
    "favorites": "收藏",
    "comments": "评论",
    "danmaku": "弹幕",
    "shares": "分享",
    "score": "Reddit 净分",
    "upvotes": "赞同",
    "replies": "回复",
}
# Adapters opt into field mappings rather than treating every platform's
# aggregate as a Bilibili like. Unknown, approximate and hidden are not zero.
FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "bilibili": {
        "views": ("play", "view"),
        "likes": ("like",),
        "coins": ("coin",),
        "favorites": ("favorites", "favorite"),
        "comments": ("reply",),
        "danmaku": ("video_review", "danmaku"),
        "shares": ("share",),
    },
    "youtube": {
        "views": ("view_count", "viewCount", "viewCountText"),
        "likes": ("like_count",),
        "comments": ("comment_count",),
    },
    "douyin": {
        "views": ("play_count", "view_count"),
        "likes": ("digg_count", "like_count"),
        "favorites": ("collect_count",),
        "comments": ("comment_count",),
        "shares": ("share_count",),
    },
    "xiaohongshu": {
        "views": ("view_count",),
        "likes": ("liked_count", "like_count"),
        "favorites": ("collected_count", "collect_count", "favorite_count"),
        "comments": ("comment_count",),
        "shares": ("share_count",),
    },
    "tiktok": {
        "views": ("view_count",),
        "likes": ("like_count",),
        "favorites": ("collect_count", "favorite_count"),
        "comments": ("comment_count",),
        "shares": ("share_count",),
    },
    "twitter": {
        "views": ("viewCount", "view_count", "views"),
        "likes": ("likeCount", "like_count", "favorite_count", "likes"),
        "favorites": ("bookmarkCount", "bookmark_count", "bookmarks"),
        "replies": ("replyCount", "reply_count", "replies"),
    },
    "reddit": {"score": ("score",), "comments": ("num_comments", "comment_count")},
    "v2ex": {"replies": ("replies",)},
    "weibo": {"likes": ("attitudes_count",), "comments": ("comments_count",)},
    # The extension reuses favorite/comment fields for follows/answers.
    "zhihu_extension": {"upvotes": ("voteup",)},
    "zhihu": {
        "upvotes": ("voteup_count", "like_count"),
        "comments": ("comment_count",),
        "favorites": ("favorite_count", "collect_count"),
    },
}
CONTENT_FIELDS = {
    "views": "view_count",
    "likes": "like_count",
    "favorites": "collect_count",
    "comments": "comment_count",
    "shares": "share_count",
    "replies": "reply_count",
}

_DISCLOSURE = re.compile(
    r"^(?:(?:本(?:视频|期(?:视频)?|条(?:视频)?|文|帖|篇(?:内容)?|内容))\s*"
    r"(?:为|是|含有?|包含|由)|(?:this (?:video|post|episode) (?:is|contains|includes)\s+))"
    r"(?:\s*(?:付费合作|商业合作|付费推广)|[^，。；\n]{1,32}?(?:赞助|独家赞助)(?:播出|支持)?"
    r"|\s*(?:a paid (?:promotion|partnership)|sponsored by\b[^.!?\n]{1,48}|paid promotion))"
    r"|^(?:广告声明|商业合作声明|赞助声明)\s*[:：]\s*[^。\n]{2,50}"
    r"|^(?:paid partnership with|paid promotion by|sponsored by)\s+[^.!?\n]{1,48}",
    re.I,
)
_INDIRECT = (
    re.compile(
        r"(?:使用|输入|用)(?:我的|专属|下方的)?(?:优惠码|折扣码|推广码)"
        r"\s*[:：]?\s*[A-Za-z0-9_-]{3,18}"
        r"|(?:use my|use code)\s+(?:code\s+)?[A-Za-z0-9_-]{3,18}",
        re.I,
    ),
    re.compile(
        r"通过(?:我的|下方|这个|此)?链接(?:购买|下单)[^。\n]{0,22}(?:返佣|佣金|分成)"
        r"|(?:i may earn|i earn|i receive) a commission\b",
        re.I,
    ),
    re.compile(
        r"品牌(?:方)?(?:寄送|赠送|提供)(?:了)?(?:测评|评测)?样品"
        r"|(?:review )?sample (?:was )?provided by\b[^.!?\n]{1,40}",
        re.I,
    ),
)
_NEGATED = re.compile(
    r"不是|并非|未获|无赞助|没有|不要|勿用|别用|虛構|虚构|比如|例如|示例|假设|如何|请|引用|网友|转载|"
    r"评论区|評論區|文案|规则|規則|教程|提醒|转述|轉述|声明写道|宣稱|"
    r"\b(?:not|no|example|hypothetical|quote|how to|if you|what is|ad policy)\b",
    re.I,
)
_ATTRIBUTED = re.compile(
    r"(?:说|說|称|稱|写道|寫道|读到|讀到|回复|回覆)[：:\s]+"
    r"|\b(?:said|wrote|commented|claims?|read)\s*[:：]",
    re.I,
)
_QUOTED = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|‘[^’]*’|\"[^\"]*\"|`[^`]*`")


# Common editorial style is to place the uploader's disclosure in a bounded
# parenthetical after the actual introduction. Do not generalize this to an
# arbitrary interior substring or any quoted / attributed material.
_AUDIENCE_SUPPORT = re.compile(
    r"(?:大家|观众|觀眾|粉丝|粉絲|各位|你们|你們|网友|網友)(?:的)?"
    r"[^。；]{0,18}(?:点赞|點讚|投币|投幣|三连|三連|关注|關注)"
)
_PAREN_DISCLOSURE = re.compile(r"（([^（）]{1,100})）|\(([^()]{1,100})\)")


def count(value: object, *, signed: bool = False) -> int | None:
    if isinstance(value, Mapping):
        raw = value.get("simpleText")
        runs = value.get("runs")
        value = (
            raw
            if isinstance(raw, str)
            else (
                "".join(str(piece.get("text", "")) for piece in runs if isinstance(piece, Mapping))
                if isinstance(runs, list)
                else None
            )
        )
    if isinstance(value, str):
        s = value.strip()
        if not re.fullmatch(r"-?(?:\d{1,16}|\d{1,3}(?:,\d{3}){1,5})(?:\s+views?)?", s, re.I):
            return None
        value = int(s.split()[0].replace(",", ""))
    if type(value) is int and -(10**15) <= value <= 10**15 and (signed or value >= 0):
        return value
    return None


def engagement(platform: str, *rows: object) -> dict[str, int]:
    result = {}
    for metric, aliases in FIELDS.get(platform, {}).items():
        value = next(
            (
                parsed
                for row in rows
                if isinstance(row, Mapping)
                for field in aliases
                if (parsed := count(row.get(field), signed=metric == "score")) is not None
            ),
            None,
        )
        if value is not None:
            result[metric] = value
    return result


def content_engagement(content: Any) -> dict[str, int]:
    available = getattr(content, "engagement_available", ())
    if not isinstance(available, (list, tuple)):
        return {}
    result = {}
    for metric, field in CONTENT_FIELDS.items():
        if field in available and (value := count(getattr(content, field, None))) is not None:
            result[metric] = value
    if "favorite_count" in available and "favorites" not in result:
        value = count(getattr(content, "favorite_count", None))
        if value is not None:
            result["favorites"] = value
    return result


def promotion(text: str, source: str, *, allow_disclosure: bool) -> dict[str, str]:
    """Classify narrow verbatim evidence, never popularity or inferred intent."""
    possible: dict[str, str] = {}
    excerpt = text[:2000]
    quoted = [match.span() for match in _QUOTED.finditer(excerpt)]
    for sentence in re.finditer(r"[^。！？；\n]+", excerpt):
        raw = sentence[0]
        line = raw.strip()
        start = sentence.start() + len(raw) - len(raw.lstrip())

        def in_quote(left: int, right: int, start: int = start) -> bool:
            return any(start + left < end and begin < start + right for begin, end in quoted)

        if (
            not line
            or _NEGATED.search(line)
            or _ATTRIBUTED.search(line)
            or in_quote(0, 1)
            or line.startswith(("「", "『", "“", ">", '"', "'", "【", "`"))
        ):
            continue
        if allow_disclosure:
            disclosure = _DISCLOSURE.match(line)
            if (
                disclosure
                and not in_quote(0, disclosure.end())
                and not _AUDIENCE_SUPPORT.search(disclosure[0])
            ):
                return {
                    "status": "disclosed",
                    "quote": " ".join(line.split())[:100],
                    "source": source,
                }
            for parenthetical in _PAREN_DISCLOSURE.finditer(line):
                if in_quote(*parenthetical.span()):
                    continue
                statement = (parenthetical[1] or parenthetical[2]).strip()
                if (inner := _DISCLOSURE.match(statement)) and not _AUDIENCE_SUPPORT.search(
                    inner[0]
                ):
                    return {
                        "status": "disclosed",
                        "quote": " ".join(statement.split()),
                        "source": source,
                    }
        if not possible:
            for pattern in _INDIRECT:
                match = next(
                    (match for match in pattern.finditer(line) if not in_quote(*match.span())), None
                )
                if match:
                    possible = {
                        "status": "possible",
                        "quote": " ".join(match[0].split()),
                        "source": source,
                    }
                    break
    return possible
