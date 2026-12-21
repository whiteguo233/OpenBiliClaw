"""Deterministic source-specific classification for chat research candidates."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from openbiliclaw.sources.platforms import infer_source_platform_from_url
from openbiliclaw.sources.research_signals import METRIC_LABELS, count

_METRICS = {
    "播放": "views",
    "views": "views",
    "点赞": "likes",
    "点贊": "likes",
    "likes": "likes",
    "投币": "coins",
    "投幣": "coins",
    "coins": "coins",
    "收藏": "favorites",
    "favorites": "favorites",
    "评论": "comments",
    "評論": "comments",
    "comments": "comments",
    "弹幕": "danmaku",
    "彈幕": "danmaku",
    "分享": "shares",
    "shares": "shares",
    "赞同": "upvotes",
    "贊同": "upvotes",
    "upvotes": "upvotes",
    "回复": "replies",
    "回覆": "replies",
    "replies": "replies",
    "净分": "score",
}
_LABEL = "|".join(map(re.escape, _METRICS))
_PROMO = re.compile(
    r"(?:标记|標記|标注|標註|标出|標出|筛选|篩選|判断|判斷|识别|識別|区分|區分)"
    r"[^。；\n]{0,18}(?:软广|軟廣|广告|廣告|商单|商單|推广|推廣|商业合作|真诚分享|真誠分享)"
    r"|\b(?:flag|label|identify)\b[^.;\n]{0,36}\b(?:sponsored|paid promotion|soft ads?)\b",
    re.I,
)
_SORT = re.compile(
    rf"(?:按|依)\s*({_LABEL})(?:量|数|數)?\s*"
    r"(?:排序|降序|升序|从高到低|從高到低|从低到高|從低到高)"
    rf"|\bsort\s+by\s+({_LABEL})\b",
    re.I,
)
_MIN = re.compile(
    rf"({_LABEL})(?:量|数|數)?\s*(至少|不低[于於]|大[于於]等[于於]|>=|≥|超过|超過|大[于於]|>)"
    r"\s*([0-9]{1,15})(?![0-9.,])\s*([万萬千kK]?)(?![0-9.,])",
    re.I,
)
_SHOW = re.compile(
    r"(?:列出|显示|顯示|标注|標註|展示|查看)\s*(?:每[条條项項个個]的)?"
    rf"\s*(?:互动|互動|({_LABEL})(?:量|数|數)?)"
    r"|\bengagement (?:metrics|stats|counts)\b",
    re.I,
)
_OMIT = re.compile(
    r"(?:排除|过滤掉|過濾掉|不看|剔除)[^。；\n]{0,8}(?:软广|軟廣|商单|商單|广告|廣告|推广|推廣)"
    r"|\b(?:hide|exclude|filter out) (?:paid |suspected )?(?:sponsored|ads?|promotion)\b",
    re.I,
)
_ONLY = re.compile(
    r"(?:只看|仅看|僅看|只列|仅列|僅列)[^。；\n]{0,8}(?:软广|軟廣|商单|商單|推广|推廣)"
    r"|\bonly (?:show )?(?:sponsored|paid promotion)\b",
    re.I,
)
_MARKDOWN = re.compile(r"([\\\[\]*_`|!~<>])")
_STATUS = {"disclosed": "明确披露商业合作", "possible": "疑似推广（不是定论）"}


def _plain(value: str, limit: int) -> str:
    return _MARKDOWN.sub(r"\\\1", " ".join(value.split())[:limit])


def _url(value: str, platform: str) -> bool:
    if len(value) > 320 or re.search(r"[\s<>()[\]`\\]", value):
        return False
    try:
        p = urlsplit(value)
        return (
            p.scheme == "https"
            and p.username is None
            and p.port in {None, 443}
            and infer_source_platform_from_url(value) == platform
        )
    except ValueError:
        return False


@dataclass
class Candidate:
    platform: str
    title: str
    url: str
    metrics: dict[str, tuple[int, str]] = field(default_factory=dict)
    promotion: tuple[str, str, str] = ("", "", "")


class ResearchScreening:
    """Bounded per-turn evidence; no model classification and no extra fetches."""

    def __init__(self, request: str):
        self.sort = _SORT.search(request)
        strict = {"超过", "超過", "大于", "大於", ">"}
        units = {"万": 10000, "萬": 10000, "千": 1000, "k": 1000}
        self.minimums: dict[str, int] = {}
        for match in _MIN.finditer(request):
            key = _METRICS[match[1].lower()]
            lower = int(match[3]) * units.get(match[4].lower(), 1) + int(match[2] in strict)
            self.minimums[key] = max(lower, self.minimums.get(key, 0))
        self.ascending = bool(self.sort and re.search(r"升序|从低到高|從低到高", self.sort[0]))
        self.filter = (
            "exclude" if _OMIT.search(request) else "only" if _ONLY.search(request) else ""
        )
        self.active = bool(
            self.sort
            or self.minimums
            or self.filter
            or _PROMO.search(request)
            or _SHOW.search(request)
        )
        self.results: dict[str, Candidate] = {}

    def record(self, platform: str, item: dict[str, Any], *, detail: bool = False) -> None:
        if not self.active:
            return
        url, title = item.get("url"), item.get("title")
        if not isinstance(url, str) or not isinstance(title, str) or not _url(url, platform):
            return
        if url not in self.results and len(self.results) >= 20:
            return
        row = self.results.setdefault(url, Candidate(platform, title, url))
        signals = item.get("research_signals")
        if not isinstance(signals, dict):
            return
        metrics = signals.get("engagement")
        if isinstance(metrics, dict):
            for key, value in metrics.items():
                if (
                    key not in METRIC_LABELS
                    or type(value) is not int
                    or count(value, signed=key == "score") is None
                ):
                    continue
                if key not in row.metrics or detail:
                    row.metrics[key] = (value, "作品详情" if detail else "平台检索结果")
        mark = signals.get("promotion")
        if isinstance(mark, dict):
            status, quote, source = (mark.get(k) for k in ("status", "quote", "source"))
            allowed_sources = ("作品简介", "平台原帖") if detail else ("平台检索片段",)
            if (
                isinstance(status, str)
                and status in _STATUS
                and isinstance(quote, str)
                and quote
                and isinstance(source, str)
                and source in allowed_sources
                and (status != "disclosed" or detail)
                and (not row.promotion[0] or detail)
            ):
                row.promotion = (status, quote[:100], source)

    def visible(self, row: Candidate) -> bool:
        for key, minimum in self.minimums.items():
            if key not in row.metrics or row.metrics[key][0] < minimum:
                return False
        return not self.filter or bool(row.promotion[0]) == (self.filter == "only")

    def filtered_urls(self) -> list[str] | None:
        if not self.results or not (self.minimums or self.filter):
            return None  # no filter: leave the original evidence cards in place
        return [row.url for row in self.results.values() if self.visible(row)]

    def report(self) -> str:
        if not self.active or not self.results:
            return ""
        groups: dict[str, list[Candidate]] = defaultdict(list)
        for row in self.results.values():
            groups[row.platform].append(row)
        lines = ["**本轮搜到的内容筛选**"]
        metric = _METRICS[(self.sort[1] or self.sort[2]).lower()] if self.sort else None
        if metric:
            lines.append(
                f"按平台分组，组内按{METRIC_LABELS[metric]}{'升' if self.ascending else '降'}序；"
                "缺失排最后。不做跨平台排名。"
            )
        if self.minimums:
            thresholds = "、".join(
                f"{METRIC_LABELS[key]} ≥ {value:,}" for key, value in self.minimums.items()
            )
            lines.append(f"仅列同时满足 {thresholds} 的结果；无数据不参与。")
        if self.filter:
            lines.append(
                "已隐藏有明确披露或疑似推广线索的结果（保留项不等于非广告）。"
                if self.filter == "exclude"
                else "仅显示已有明确披露或疑似推广线索的结果。"
            )
        for platform, rows in groups.items():
            visible = [row for row in rows if self.visible(row)]
            if metric:
                visible.sort(
                    key=lambda row: (
                        metric not in row.metrics,
                        (1 if self.ascending else -1) * row.metrics.get(metric, (0, ""))[0],
                    )
                )
            lines.append(
                f"\n**{_plain(platform, 30)}**（本轮 {len(rows)} 条，展示 {len(visible)} 条）"
            )
            if not visible:
                lines.append("- 本批没有满足条件且有对应证据的结果。")
            for row in visible:
                by_source: dict[str, list[str]] = defaultdict(list)
                for key, (value, source) in row.metrics.items():
                    by_source[source].append(f"{METRIC_LABELS[key]} {value:,}")
                metrics = "；".join(
                    f"{source}：{' · '.join(values)}" for source, values in by_source.items()
                )
                status, quote, source = row.promotion
                marker = (
                    f"{_STATUS[status]}，{source}：「{_plain(quote, 100)}」"
                    if status
                    else "推广证据不足"
                )
                lines.append(
                    f"- [{_plain(row.title, 90)}]({row.url})｜"
                    f"{metrics or '互动数据未取得'}｜{marker}"
                )
        lines.append("\n未显示的指标为未知；互动量不作为广告判断。没有推广证据不等于真实分享。")
        return "\n".join(lines)
