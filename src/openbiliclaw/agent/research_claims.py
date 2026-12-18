"""Bounded lexical checks for attributed claims, not general semantic entailment."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from openbiliclaw.sources.link_ingest import extract_urls

if TYPE_CHECKING:
    from collections.abc import Iterator

# A request can supply a numeric condition, but is not itself evidence for it.
_THRESHOLD = re.compile(
    r"(?P<op>不超过|不多于|不大于|不少于|不小于|超过|大于|小于|少于|多于|至少|至多|不满|上限|下限|>=|<=|[<>≤≥]|"
    r"\b(?:no more than|no less than|not over|not under|over|above|under|below|"
    r"more than|less than|at least|at most|exceeds?))"
    r"\s*(?P<value>\d{1,12}(?:\.\d{1,6})?)(?![\d.])"
    r"(?!\s*(?:个|条|点|项|份|方面|字(?!节)|段|句|sources?|points?|examples?))"
    r"(?:\s*(?P<unit>行|字节|页|秒|分钟|毫秒|小时|%|"
    r"(?:lines?|bytes?|pages?|seconds?|minutes?|milliseconds?|hours?)\b))?",
    re.I,
)
_THRESHOLD_OPS = {
    ">": ("超过", "大于", "多于", "over", "above", "more than", "exceed", "exceeds"),
    "<": ("小于", "少于", "不满", "under", "below", "less than"),
    ">=": ("≥", "至少", "下限", "不少于", "不小于", "at least", "no less than", "not under"),
    "<=": (
        "≤",
        "至多",
        "上限",
        "不超过",
        "不多于",
        "不大于",
        "at most",
        "no more than",
        "not over",
    ),
}
_THRESHOLD_UNITS = {
    "line": "行",
    "byte": "字节",
    "page": "页",
    "second": "秒",
    "minute": "分钟",
    "millisecond": "毫秒",
    "hour": "小时",
}


def conditions(text: str) -> set[tuple[str, str, str]]:
    """Recognize comparable numeric literals, not whether a claim is supported."""
    found = set()
    for match in _THRESHOLD.finditer(re.sub(r"https?://\S+", "", text)):
        op, value, unit = match["op"].casefold(), match["value"], (match["unit"] or "").casefold()
        op = next((key for key, aliases in _THRESHOLD_OPS.items() if op in aliases), op)
        if "." in value:
            value = value.rstrip("0").rstrip(".")
        found.add((op, value, _THRESHOLD_UNITS.get(unit.rstrip("s"), unit)))
    return found


_LINK = re.compile(r"\[[^\]\n]{1,160}\]\((https?://[^\s()]+)\)")
_BOUNDARY = re.compile(
    r"[。！？；;\n]|(?<=[.!?])\s+|[，,]\s*(?=但|而|版本|v\d|不支持|未提及|没有提及|无法核实)"
    r"|\s+(?:but|whereas|however)\s+",
    re.I,
)
_UNCERTAIN = re.compile(
    r"未(?:明确|直接|能)?(?:提及|出现|说明|写明|给出|指出|找到|提到|确认|证实|核实)"
    r"|(?:没有|没)(?:明确|直接)?(?:提及|提到|说明|写明|依据|证据|出现)"
    r"|(?:无法|不能|不足以)(?:直接|据此)?(?:判断|确认|确定|证实|核实|推断|证明)"
    r"|没有写|没写|不确定|not (?:mentioned|specified|stated|established)"
    r"|no evidence|cannot (?:verify|confirm)",
    re.I,
)
_CONSENSUS = re.compile(
    r"(?:两|双方|所有|各|全部|都).{0,10}(?:均|都|一致|同意|相同)|(?:均|都)(?:不|可|能|支持)"
    r"|\b(?:both|all sources|agree)\b",
    re.I,
)
_VERSION = re.compile(r"(?:\bversion\s*|版本\s*|(?<![a-z])v)(\d+(?:\.\d+)*)", re.I)
_VERSION_CONFLICT = re.compile(
    r"(?<!不)(?<!无)(?<!没有)(?:冲突|矛盾)|\b(?:contradict|conflict)(?:s|ing)?\b", re.I
)
_QUOTED = re.compile(
    r"""(?:原文|原句|逐字|verbatim|exact quote)[：:为是写道\s]*[“「"]([^”」"\n]{4,})[”」"]""", re.I
)
_PURPOSE = re.compile(r"用途是|旨在|专门用来|项目用于|设计用于|\bdesigned to\b", re.I)
_LATEST = re.compile(r"最新(?:版)?|当前版本|\b(?:latest|current) version\b", re.I)
# Only check distinctive identifiers; titles, URLs and Markdown labels aren't evidence.
_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_-])(?:[A-Z]{2,}[0-9]*|[a-z]+[A-Z]{2,})(?![A-Za-z0-9_-])")
_NAMED_OBJECT = re.compile(
    r"(?:支持|兼容|采用|接受|允许|基于|(?i:\bsupports?|\baccepts?|\buses?))"
    r"\s*(?:\*\*|\x60)?([A-Z][A-Za-z0-9]{2,})(?![A-Za-z0-9])"
)
_ACTIONS = {
    "import": re.compile(r"导入|\bimport(?:s|ed|ing)?\b", re.I),
    "export": re.compile(r"导出|\bexport(?:s|ed|ing)?\b", re.I),
    "upload": re.compile(r"上传|\bupload(?:s|ed|ing)?\b", re.I),
    "download": re.compile(r"下载|\bdownload(?:s|ed|ing)?\b", re.I),
}
_NEGATIVE = re.compile(
    r"(?:不再|未|不|取消|停止|移除)(?:支持|允许|提供|兼容|接受|可用|能|是|采用|基于|属于)"
    r"|(?<![\w-])(?:not|no longer|never|cannot|can't|doesn't|unsupported|dropped|removed)(?![\w-])",
    re.I,
)
_SUPPORT = re.compile(
    r"支持|兼容|允许|接受|可用|能用|可读|可以|可生成|采用|基于|属于|是"
    r"|\b(?:is|uses?|support\w*|accept\w*|allow\w*|available|dropped|removed)\b",
    re.I,
)
_REQUIRE = re.compile(r"需要?|必须|要求|\brequir(?:es?|ed)\b|\bmust\b", re.I)
_NO_REQUIRE = re.compile(
    r"(?:无需|不需要?|不必|不要求|免于)|(?:\bnot|\bnever|n't) requir(?:e|ed)\b"
    r"|\bno (?:review|confirmation) (?:is )?required\b",
    re.I,
)
_OFFLINE = re.compile(r"离线|\boffline\b", re.I)

_HTTP_ROUTING = re.compile(r"(?<![a-z0-9_])https?\s*(?:路由|routes?\b|routers?\b|routing\b)", re.I)
_WEB_FRAMEWORK = re.compile(
    r"(?<![a-z0-9_])(?:web|https?)\s*(?:(?:application|应用|服務|服务|开发|應用)\s*)?(?:框架|frameworks?\b)"
    r"|网页(?:应用|开发)?框架",
    re.I,
)


def _attributed(text: str, urls: tuple[str, ...]) -> Iterator[tuple[str, tuple[str, ...]]]:
    """Bind inline references by position, never by source number or model-given label."""
    for line in text.splitlines():
        links = list(_LINK.finditer(line))
        if len(links) > 1:
            prefix = not line[: links[0].start()].strip(" -*#>0123456789.、")
            suffix = not line[links[-1].end() :].strip("。 .，,;；")
            if prefix != suffix:
                for i, m in enumerate(links):
                    start = m.end() if prefix else links[i - 1].end() if i else 0
                    end = (
                        m.start()
                        if suffix
                        else links[i + 1].start()
                        if i + 1 < len(links)
                        else len(line)
                    )
                    yield line[start:end], (m[1],)
                continue
        cited = tuple(extract_urls(line))
        prose = _LINK.sub(" ", line)
        for url in cited:
            prose = prose.replace(url, " ")
        yield prose, cited or urls


def _matches(claim: str, sentences: list[str]) -> bool:
    """Reject high-confidence mismatches without requiring verbatim translations."""
    if (
        (purpose := _PURPOSE.search(claim))
        and sum(map(len, sentences)) < 20
        and not any(claim[purpose.end() :].strip() in s for s in sentences)
    ):
        return False
    versions = set(_VERSION.findall(claim))
    if versions:
        sentences = [s for s in sentences if versions.intersection(_VERSION.findall(s))]
        if not sentences:
            return False
    # HTTP in a link is not evidence of HTTP product functionality. Require
    # the specific translated capability in the cited passage, with its polarity.
    for capability in (_HTTP_ROUTING, _WEB_FRAMEWORK):
        if capability.search(claim) and not any(
            capability.search(sentence)
            and bool(_NEGATIVE.search(sentence)) == bool(_NEGATIVE.search(claim))
            for sentence in sentences
        ):
            return False
    identifiers = set(_IDENTIFIER.findall(claim) + _NAMED_OBJECT.findall(claim))
    identifiers -= {"URL", "README", "HTTP", "HTTPS"}
    anchors = [
        re.compile(r"(?<![a-z0-9_])" + re.escape(t) + r"(?![a-z0-9_])", re.I) for t in identifiers
    ]
    if _OFFLINE.search(claim):
        anchors.append(_OFFLINE)
    for anchor in anchors:
        hits = [s for s in sentences if anchor.search(s)]
        if not hits:
            return False
        if _SUPPORT.search(claim) or _NEGATIVE.search(claim):
            attributed = [s for s in hits if _SUPPORT.search(s) or _NEGATIVE.search(s)]
            if attributed and all(
                bool(_NEGATIVE.search(s)) != bool(_NEGATIVE.search(claim)) for s in attributed
            ):
                return False
    for op, value, unit in conditions(claim):
        actions = [p for p in _ACTIONS.values() if p.search(claim)]
        if not any(
            all(a.search(s) for a in actions)
            and not (
                _REQUIRE.search(claim)
                and _REQUIRE.search(s)
                and bool(_NO_REQUIRE.search(s)) != bool(_NO_REQUIRE.search(claim))
            )
            and any(o == op and v == value and (not unit or u == unit) for o, v, u in conditions(s))
            for s in sentences
        ):
            return False
    return True


def claim_gap(text: str, passages: dict[str, str], question: str = "") -> str:
    """Check concrete assertions against their own cited public excerpts, offline."""
    docs = {
        url: _BOUNDARY.split(re.sub(r"https?://[^\s，。；\]\)]+", " ", body))
        for url, body in passages.items()
    }
    versions = [set(_VERSION.findall(body)) for body in passages.values()]
    different_versions = len(versions) > 1 and all(versions) and not set.intersection(*versions)
    urls = tuple(docs)
    for block, cited in _attributed(text, urls):
        for quote in _QUOTED.findall(block):
            if not any(
                " ".join(quote.split()) in " ".join(passages.get(url, "").split()) for url in cited
            ):
                return "所引原文无法核实标成逐字引用的内容。"
        for claim in _BOUNDARY.split(block):
            if not claim.strip() or _UNCERTAIN.search(claim) or claim.strip().endswith("?"):
                continue
            consensus = bool(_CONSENSUS.search(claim))
            scope = urls if consensus else cited
            if different_versions and _VERSION_CONFLICT.search(claim):
                return "所引原文涉及不同版本，无法据此认定同一版本的说法冲突。"
            if _LATEST.search(claim) and different_versions and _SUPPORT.search(claim):
                return "原文涉及不同版本，无法据此核实最新版的情况。"
            matches = [_matches(claim, docs.get(url, [])) for url in scope]
            if consensus and not all(matches):
                return "所引原文无法核实一致结论，请分别查看各来源的说法。"
            if not any(matches):
                # Only echo a short identifier already in the user's question.
                for term in _IDENTIFIER.findall(claim):
                    if term in {"README", "URL", "HTTP", "HTTPS"} or not (
                        2 <= len(term) <= 24 and term in question
                    ):
                        continue
                    if not any(
                        term.casefold() in s.casefold() for rows in docs.values() for s in rows
                    ):
                        return f"已读片段中没有找到 {term}，无法据此核实。"
                return "部分结论无法从所引原文核实，以下仅列出实际读到的材料。"
    return ""
