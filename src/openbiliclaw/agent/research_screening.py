"""Deterministic source-specific classification for chat research candidates."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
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
    rf"|\bsort\s+by\s+({_LABEL})\b"
    r"(?:\s+(?P<direction>ascending|descending|asc|desc|"
    r"(?:from\s+)?(?:low(?:est)?\s+to\s+high(?:est)?|high(?:est)?\s+to\s+low(?:est)?))\b)?",
    re.I,
)
_LOWER = "至少|不少[于於]|不低[于於]|大[于於]等[于於]|>=|≥|at least"
_LOWER_STRICT = "超过|超過|多[于於]|大[于於]|>|more than|greater than|over"
_UPPER = "至多|不超过|不超過|不多[于於]|不高[于於]|小[于於]等[于於]|<=|≤|at most|no more than"
_UPPER_STRICT = "低[于於]|小[于於]|少[于於]|不足|<|less than|fewer than|under"
_EQUAL = "等[于於]|恰好|=|为|為|exactly|equals?"
_OPERATOR = "|".join((_LOWER, _UPPER, _LOWER_STRICT, _UPPER_STRICT, _EQUAL))
_MIN = re.compile(
    rf"({_LABEL})(?:量|数|數)?\s*({_OPERATOR})"
    r"\s*([0-9]{1,15})(?![0-9]|[.,][0-9])\s*([万萬千kK]?)(?![0-9]|[.,][0-9])",
    re.I,
)
_RANGE = re.compile(
    rf"({_LABEL})(?:量|数|數)?\s*(?:介于|介於|在|between)?\s*"
    r"([0-9]{1,15})\s*([万萬千kK]?)\s*(?:到|至|[~～—–-]|and|to)\s*"
    r"([0-9]{1,15})\s*([万萬千kK]?)(?![0-9]|[.,][0-9])",
    re.I,
)
_BOUND_CUE = re.compile(
    rf"({_LABEL})(?:量|数|數)?\s*(?:{_OPERATOR}|介[于於]|between|不少|不多)",
    re.I,
)
_JOIN = re.compile(r"\s*(或(?:者|是)?|(?:并|並)?且|\bor\b|\band\b)\s*", re.I)
_OR = re.compile(r"或(?:者|是)?|\bor\b", re.I)
_SIMPLE_END = re.compile(r"(?:\s*(?:[。；，：.!?;,]|$)|\s*$)")
_UNITS = {"万": 10000, "萬": 10000, "千": 1000, "k": 1000}

Bounds = tuple[dict[str, int], dict[str, int]]


def _bounds(match: re.Match[str], *, interval: bool = False) -> Bounds:
    key = _METRICS[match[1].lower()]
    if interval:
        lo = int(match[2]) * _UNITS.get((match[3] or match[5]).lower(), 1)
        hi = int(match[4]) * _UNITS.get((match[5] or match[3]).lower(), 1)
        return {key: lo}, {key: hi}
    op = match[2].lower()
    value = int(match[3]) * _UNITS.get(match[4].lower(), 1)
    if re.fullmatch(_LOWER_STRICT, op):
        return {key: value + 1}, {}
    if re.fullmatch(_UPPER_STRICT, op):
        return {}, {key: value - 1}
    if re.fullmatch(_UPPER, op):
        return {}, {key: value}
    if re.fullmatch(_EQUAL, op):
        return {key: value}, {key: value}
    return {key: value}, {}


_SHOW = re.compile(
    r"(?:列出|显示|顯示|标注|標註|展示|查看)\s*(?:每[条條项項个個]的)?"
    rf"\s*(?:互动|互動|({_LABEL})(?:量|数|數)?)"
    r"|\bengagement (?:metrics|stats|counts)\b",
    re.I,
)
_METRIC_QUESTION = re.compile(
    rf"(?:{_LABEL})(?:量|数|數)?(?:是多少|有多少|多少)"
    rf"|(?:告诉我|告訴我|给我|給我|核实|核實)[^。！？\n]{{0,45}}(?:{_LABEL})(?:数|數|量)"
    r"|\b(?:how many|what are the)\s+(?:likes|views|comments|replies|favorites)\b",
    re.I,
)
OFFLINE_METRIC_REPLY = "本轮没有联网查证，无法核实互动数据。"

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
    relevance: str = ""


class ResearchScreening:
    """Bounded per-turn evidence; no model classification and no extra fetches."""

    def __init__(self, request: str):
        self.sort = _SORT.search(request)
        self.minimums: dict[str, int] = {}
        self.maximums: dict[str, int] = {}
        self.any_of: list[Bounds] = []
        atoms = sorted(
            [(m.start(), m.end(), _bounds(m), m[1]) for m in _MIN.finditer(request)]
            + [
                (m.start(), m.end(), _bounds(m, interval=True), m[1])
                for m in _RANGE.finditer(request)
            ]
        )
        starts = {atom[0] for atom in atoms}
        self.unsupported_bound = any(
            cue.start() not in starts for cue in _BOUND_CUE.finditer(request)
        )
        joins: list[tuple[int, re.Match[str]]] = []
        # An elided second metric is only inherited with an explicit logical join.
        for _, end, _, metric in list(atoms):
            join = _JOIN.match(request, end)
            if not join:
                continue
            joins.append((end, join))
            if join.end() in starts:
                continue
            tail = request[join.end() :]
            if elided := _MIN.match(metric + tail):
                e = join.end() + elided.end() - len(metric)
                atoms.append((join.end(), e, _bounds(elided), metric))
                if _JOIN.match(request, e):
                    self.unsupported_bound = True
            else:
                self.unsupported_bound = True
        atoms.sort()
        loose_or = any(
            _OR.search(request[left[1] : right[0]])
            for left, right in zip(atoms, atoms[1:], strict=False)
        )
        if loose_or or any(_OR.fullmatch(join[1]) for _, join in joins):
            simple = (
                len(atoms) == 2
                and len(joins) == 1
                and not self.unsupported_bound
                and _OR.fullmatch(joins[0][1][1])
                and joins[0][1].end() == atoms[1][0]
                and _SIMPLE_END.match(request, atoms[1][1])
                and not re.search(r"[()（）]", request[atoms[0][0] : atoms[1][1]])
            )
            if simple:
                self.any_of = [atom[2] for atom in atoms]
            else:
                self.unsupported_bound = True
        else:
            for _, _, (minimums, maximums), _ in atoms:
                for key, val in minimums.items():
                    self.minimums[key] = max(val, self.minimums.get(key, val))
                for key, val in maximums.items():
                    self.maximums[key] = min(val, self.maximums.get(key, val))
        self.ascending = bool(
            self.sort
            and (
                re.search(r"升序|从低到高|從低到高", self.sort[0])
                or re.match(r"(?:from\s+)?(?:asc|low)", self.sort["direction"] or "", re.I)
            )
        )
        self.filter = (
            "exclude" if _OMIT.search(request) else "only" if _ONLY.search(request) else ""
        )
        self.active = bool(
            self.sort
            or self.minimums
            or self.maximums
            or self.any_of
            or self.unsupported_bound
            or self.filter
            or _PROMO.search(request)
            or _SHOW.search(request)
        )
        self.results: dict[str, Candidate] = {}

    def requires_metric_evidence(self, request: str) -> bool:
        return self.active or bool(_METRIC_QUESTION.search(request))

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
        relevance = signals.get("relevance")
        if relevance in ("body_only", "virtual_context"):
            row.relevance = relevance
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

    def snapshot(self) -> dict[str, Any] | None:
        if not self.results:
            return None
        return {
            "rows": [asdict(row) for row in self.results.values()],
            "minimums": self.minimums,
            "maximums": self.maximums,
            "any_of": self.any_of,
            "unsupported_bound": self.unsupported_bound,
            "filter": self.filter,
        }

    def restore(self, snapshot: dict[str, Any]) -> None:
        for bound_kind in ("minimums", "maximums"):
            prior = snapshot.get(bound_kind, {})
            if isinstance(prior, dict):
                current = getattr(self, bound_kind)
                for key, bound in prior.items():
                    if key in METRIC_LABELS and type(bound) is int:
                        current.setdefault(key, bound)
        prior_any = snapshot.get("any_of")
        if isinstance(prior_any, (list, tuple)) and len(prior_any) == 2:
            clean: list[Bounds] = []
            for branch in prior_any:
                if (
                    isinstance(branch, (list, tuple))
                    and len(branch) == 2
                    and all(isinstance(part, dict) for part in branch)
                ):
                    lo, hi = (
                        {k: v for k, v in part.items() if k in METRIC_LABELS and type(v) is int}
                        for part in branch
                    )
                    if lo or hi:
                        clean.append((lo, hi))
            if len(clean) == 2 and self.any_of and self.any_of != clean:
                self.unsupported_bound = True
            elif len(clean) == 2:
                self.any_of = clean
        self.unsupported_bound |= snapshot.get("unsupported_bound") is True
        if not self.filter and snapshot.get("filter") in {"only", "exclude"}:
            self.filter = snapshot["filter"]
        for row in snapshot.get("rows", [])[:20]:
            if not isinstance(row, dict) or not isinstance(platform := row.get("platform"), str):
                continue
            for detail, origin in ((False, "平台检索结果"), (True, "作品详情")):
                metrics = {
                    key: v[0]
                    for key, v in row.get("metrics", {}).items()
                    if isinstance(v, (list, tuple)) and len(v) == 2 and v[1] == origin
                }
                marker = row.get("promotion", ())
                mark = (
                    dict(zip(("status", "quote", "source"), marker, strict=True))
                    if len(marker) == 3
                    else {}
                )
                self.record(
                    platform,
                    {
                        **row,
                        "research_signals": {
                            "engagement": metrics,
                            "promotion": mark,
                            "relevance": row.get("relevance"),
                        },
                    },
                    detail=detail,
                )

    def visible(self, row: Candidate) -> bool:
        if self.unsupported_bound:
            return False
        for key, minimum in self.minimums.items():
            if key not in row.metrics or row.metrics[key][0] < minimum:
                return False
        for key, maximum in self.maximums.items():
            if key not in row.metrics or row.metrics[key][0] > maximum:
                return False
        if self.any_of and not any(
            all(key in row.metrics and row.metrics[key][0] >= val for key, val in lo.items())
            and all(key in row.metrics and row.metrics[key][0] <= val for key, val in hi.items())
            for lo, hi in self.any_of
        ):
            return False
        return not self.filter or bool(row.promotion[0]) == (self.filter == "only")

    def filtered_urls(self) -> list[str] | None:
        if not self.results or not (
            self.minimums or self.maximums or self.any_of or self.filter or self.unsupported_bound
        ):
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
        if self.unsupported_bound:
            lines.append(
                "有数值条件未能识别，未按不完整条件展示结果。"
                "请明确写出整数下限、上限、范围或两个简单的「或者」条件。"
            )
        if self.any_of and not self.unsupported_bound:
            branches = [
                " 且 ".join(
                    [f"{METRIC_LABELS[key]} ≥ {val:,}" for key, val in lo.items()]
                    + [f"{METRIC_LABELS[key]} ≤ {val:,}" for key, val in hi.items()]
                )
                for lo, hi in self.any_of
            ]
            lines.append("仅列满足任一条件的结果：" + " 或 ".join(branches) + "；无数据不参与。")
        if (self.minimums or self.maximums) and not self.unsupported_bound:
            thresholds = "、".join(
                [f"{METRIC_LABELS[key]} ≥ {value:,}" for key, value in self.minimums.items()]
                + [f"{METRIC_LABELS[key]} ≤ {value:,}" for key, value in self.maximums.items()]
            )
            if any(self.minimums.get(key, 0) > maximum for key, maximum in self.maximums.items()):
                lines.append("上下限互相冲突，没有可满足的结果。")
            lines.append(f"仅列同时满足 {thresholds} 的结果；无数据不参与。")
        if self.filter:
            lines.append(
                "已隐藏有明确披露或疑似推广线索的结果（保留项不等于非广告）。"
                if self.filter == "exclude"
                else "仅显示已有明确披露或疑似推广线索的结果。"
            )
        for platform, rows in groups.items():
            visible = [row for row in rows if self.visible(row)]
            if metric or any(row.relevance for row in visible):
                visible.sort(
                    key=lambda row: (
                        bool(row.relevance),
                        bool(metric and metric not in row.metrics),
                        (1 if self.ascending else -1)
                        * (row.metrics.get(metric, (0, ""))[0] if metric else 0),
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
                caveat = {
                    "virtual_context": "｜词仅见于正文，涉及游戏/虚拟场景，不是现实同主题证据",
                    "body_only": "｜词仅见于正文，主主题相关性待确认",
                }.get(row.relevance, "")
                lines.append(
                    f"- [{_plain(row.title, 90)}]({row.url})｜"
                    f"{metrics or '互动数据未取得'}｜{marker}{caveat}"
                )
        lines.append("\n未显示的指标为未知；互动量不作为广告判断。没有推广证据不等于真实分享。")
        return "\n".join(lines)
