"""Carry out explicit requests to finish a saved list or open individual search results."""

from __future__ import annotations

import json
import re
from collections import deque
from typing import TYPE_CHECKING, Any

from openbiliclaw.sources.link_ingest import extract_urls

from .research_markdown import without_markdown_code

if TYPE_CHECKING:
    from collections.abc import Iterable

_ALL = re.compile(
    r"所有|全部|(?:收藏|再看)(?:夹|夾)?[里裡中内內]的?每[个個条條]|列全|列齐|列齊|\b(?:all|every)\b",
    re.I,
)
_SKIP_ALL = re.compile(r"不(?:需(?:要)?|必|用|要)(?:查|列|搜)?(?:全|所有)|不要逐条|不用逐条")
_TITLE_ASC = re.compile(
    r"(?:按|依)(?:项目名|項目名|标题|標題|名称|名稱|名字|字母)(?:字母)?(?:升序|顺序|順序)"
    r"|alphabetic(?:al(?:ly)?)?",
    re.I,
)
_ONE_PER_SOURCE = re.compile(
    r"各(?:取|选|選|找|给|給)(?:一|1)[个個条條项項]|one (?:per|from each)", re.I
)
_OPEN_EACH = re.compile(
    r"(?:逐[条條个個一项項]|每[个個条條项項](?:都)?)(?:打开|打開|查看|阅读|閱讀|核对|核對)"
    r"|(?:open|read|verify) each\b",
    re.I,
)

_FIRST = re.compile(
    r"(?:第[一1][条條个個项項]|首[条條])[^。！？]{0,22}(?:读|讀|阅读|打开|打開|查看)"
    r"|(?:打开|打開|阅读|閱讀|读|讀|查看)(?:一下)?(?:第[一1][条條个個项項]|首[条條])"
    r"|(?:open|read) the first\b",
    re.I,
)


_ORDINAL = r"第\s*(\d{1,2}|[一二三四五六七八九十])\s*[条條项項个個款篇份]"
_ORDINAL_SENTENCE = re.compile(
    r"^\s*(?:请)?(?:只|仅)?逐字(?:引用|摘录|摘錄|摘抄)\s*"
    + _ORDINAL
    + r"[^，,。！？；;\n]{0,32}?(?:一|1)\s*句",
    re.I,
)
_ONE_QUOTED_SENTENCE = re.compile(
    r"(?:逐字|原样|原樣)?(?:引用|摘录|摘錄|摘抄)(?:原文)?\s*(?:一|1)\s*句"
    r"|\bquote (?:one|a single) sentence\b",
    re.I,
)


def ordinal_sentence_request(request: str) -> bool:
    """Identify a literal single-sentence request pointing only to an earlier item."""
    return bool(_ORDINAL_SENTENCE.search(request)) and not extract_urls(request)


def _first_quoted_sentence(passage: str) -> str:
    """Select one original prose sentence from a single contiguous paragraph."""
    rst_indent: int | None = None
    paragraph: list[str] = []
    lines = without_markdown_code(passage, inline=False).splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            paragraph.clear()
            continue
        indent = len(raw) - len(raw.lstrip())
        if rst_indent is not None:
            if indent > rst_indent:
                continue
            rst_indent = None
        if line == ".." or line.startswith(".. "):
            rst_indent = indent
            paragraph.clear()
            continue
        underline = i + 1 < len(lines) and re.fullmatch(r"([=~^*-])\1{2,}", lines[i + 1].strip())
        if (
            underline
            or line.startswith(("#", ":", "|", "<", "[![", "[^"))
            or not any(char.isalpha() for char in line)
            or re.match(r"https?://", line, re.I)
        ):
            paragraph.clear()
            continue
        item = re.match(r"^(?:[-*+] |[0-9]+[.)] )", line)
        if item:
            paragraph.clear()
            raw = line[item.end() :]
        paragraph.append(raw)
        prose = "\n".join(paragraph).lstrip()
        if match := re.search(r"[。！？]|[.!?](?=\s|$)", prose):
            sentence = prose[: match.end()]
            if any(char.isalpha() for char in sentence):
                return sentence
    return ""


_RESUME = re.compile(r"(?:请|帮我)?(?:继续转写|接着转写|完整转写|转写整集)[吧。！! ]*")


def resume_transcription(
    request: str,
    previous_request: str,
    previous_reply: str,
    *,
    earlier: Iterable[tuple[str, str]] = (),
) -> str:
    """Resolve adjacent continuations back to a single link supplied by the user."""
    if not _RESUME.fullmatch(request.strip()):
        return request
    replies = [previous_reply]
    for question, answer in earlier:
        if not _RESUME.fullmatch(previous_request.strip()):
            break
        previous_request = question
        replies.append(answer)
    links = extract_urls(previous_request)
    if len(links) != 1 or not all(
        reply.startswith("本机 Whisper ") and f"[原链接]({links[0]})" in reply for reply in replies
    ):
        return request
    label = previous_reply.partition("\n")[0]
    if "继续" in request or "接着" in request:
        cursor = re.search(r"本次转写到第 (\d{1,6}) 秒", label)
        if not cursor:
            return request
        return f"从第 {cursor[1]} 秒继续转写 {links[0]}"
    return "完整转写 " + links[0]


_PROSE_LINK = re.compile(r"(?<![!\\])\[[^\[\]\n]+\]\((https?://[^\s()<>`]+)\)")
_LIST_ROW = re.compile(r"(?m)^[ \t]*(?:[-+*] |\d+[.、)]\s)")
_FLAT_BULLET = re.compile(r"[-+*] +(.+)")
_SOURCE_ROW = re.compile(r"(?:来源|來源)\s*(\d{1,2})[ :：]+(.+)")


def _cited_prose_url(reply: str, number: int) -> str:
    """Resolve only unambiguous prose paragraphs with one Markdown citation target each."""
    if _LIST_ROW.search(reply):
        return ""
    ordered: list[str] = []
    for paragraph in re.split(r"\n[ \t]*\n", reply):
        body = "\n".join(
            row for row in paragraph.splitlines() if not row.lstrip().startswith((">", "#"))
        ).strip()
        urls = set(extract_urls(body))
        if not urls:
            continue  # e.g. a heading or a conclusion with no separate source
        links = set(_PROSE_LINK.findall(body))
        if len(links) != 1 or links != urls:
            return ""
        url = next(iter(links))
        if url in ordered or not any(char.isalpha() for char in _PROSE_LINK.sub("", body)):
            return ""  # repeat or detached citation: no reliable item boundary
        ordered.append(url)
    return ordered[number - 1] if 1 <= number <= len(ordered) else ""


def _cited_bullet_url(reply: str, number: int) -> str:
    """Read unambiguous flat bullets, including prose followed by its citation."""
    ordered: list[str] = []
    for line in reply.splitlines():
        if not line.strip() or line.lstrip().startswith((">", "#")):
            continue
        if row := _FLAT_BULLET.fullmatch(line):
            urls = set(extract_urls(row[1]))
            links = set(_PROSE_LINK.findall(row[1]))
            if len(links) != 1 or links != urls:
                return ""
            url = next(iter(links))
            if url in ordered:
                return ""
            ordered.append(url)
        elif _LIST_ROW.match(line) or extract_urls(line):
            return ""  # nested list or a second citation scheme or an ungrouped URL
    return ordered[number - 1] if 1 <= number <= len(ordered) else ""


def _labelled_source_url(reply: str, number: int) -> str | None:
    """Resolve an explicit contiguous '来源 1:', '来源 2:' list or decline it."""
    rows = [(line, _SOURCE_ROW.fullmatch(line)) for line in reply.splitlines()]
    if not any(row for _, row in rows):
        return None
    ordered: list[str] = []
    for line, row in rows:
        if not row:
            if _LIST_ROW.match(line) or extract_urls(line):
                return ""
            continue
        urls = set(extract_urls(row[2]))
        links = set(_PROSE_LINK.findall(row[2]))
        if int(row[1]) != len(ordered) + 1 or len(links) != 1 or links != urls:
            return ""
        url = next(iter(links))
        if url in ordered:
            return ""
        ordered.append(url)
    return ordered[number - 1] if 1 <= number <= len(ordered) else ""


def previous_item_url(request: str, previous_reply: str) -> str:
    """Resolve an ordinal against displayed items or unambiguous cited prose."""
    if re.search(r"^(?:请)?(?:再试|重试|重新打开|重新读)", request) and not extract_urls(request):
        retry = re.fullmatch(
            r"未能读取这条引用的原文，无法逐字核对。\[原链接\]\((https?://[^\s]+)\)",
            previous_reply.strip(),
        )
        if retry:
            return retry[1]
    literal_ordinal = ordinal_sentence_request(request)
    if not literal_ordinal and not re.search(
        r"^\s*(?:(?:请|麻烦)?(?:接着|接著|继续|再|帮我|请)?(?:核对|核對|查看|阅读|打开|重读)?\s*)"
        r"第\s*[一二三四五六七八九十0-9]+\s*[条條項项个個款篇份]|"
        r"刚才|剛才|上[面次条條]|前面|清[单單]|你(?:说|說|列|给|給)的|previous|above",
        request,
        re.I,
    ):
        return ""
    ordinal = re.search(_ORDINAL, request)
    if not ordinal:
        return ""
    token = ordinal[1]
    number = int(token) if token.isdecimal() else "一二三四五六七八九十".index(token) + 1
    if literal_ordinal:
        previous_reply = without_markdown_code(previous_reply, keep_indented_lists=True)
        previous_reply = re.sub(r"<!--.*?(?:-->|\Z)", "", previous_reply, flags=re.S)
        if (labelled := _labelled_source_url(previous_reply, number)) is not None:
            return labelled
    item = re.search(rf"(?ms)^\s*{number}[.、)]\s*(.*?)(?=^\s*\d+[.、)]\s|\Z)", previous_reply)
    if item:
        entry = item[1]
    else:
        # Our price comparisons and partial answers use source-linked bullets.
        rows = re.findall(r"(?m)^[-*] +(\[[^\n]*?\]\(https?://[^\n]+)", previous_reply)
        if literal_ordinal:
            resolver = _cited_bullet_url if _LIST_ROW.search(previous_reply) else _cited_prose_url
            return resolver(previous_reply, number)
        if not 1 <= number <= len(rows) or re.search(r"(?m)^\d+[.、)]\s", previous_reply):
            return ""
        entry = rows[number - 1]
    if literal_ordinal:
        urls = extract_urls(entry)
        return urls[0] if len(urls) == 1 else ""
    link = re.search(r"https?://[^\s)<>\]，。；]+", entry)
    return link[0].rstrip(".,;") if link else ""


class ResearchFollowups:
    """Schedule bounded reads using cursors and URLs returned by the actual tools."""

    def __init__(self, request: str, scope: str, names: set[str], reference_url: str = "") -> None:
        self.enumerate = bool(
            scope
            and "search_local_content" in names
            and _ALL.search(request)
            and not _SKIP_ALL.search(request)
        )
        skip_read = re.search(
            r"(?:(?<![分特])[别別]|不(?:要|必|用|需要))(?:逐条|逐个|再|直接)?(?:打开|阅读|讀|读|核对)"
            r"|(?:do not|don't) (?:open|read)",
            request,
            re.I,
        )
        may_read = "read_content" in names and not skip_read
        self.may_read = may_read
        self.open_each = bool(may_read and _OPEN_EACH.search(request))
        self.open_first = bool(
            may_read
            and (_FIRST.search(request) or (self.open_each and _ONE_PER_SOURCE.search(request)))
        )
        self._sort_titles = self.enumerate and bool(_TITLE_ASC.search(request))
        self._titles: dict[str, str] = {}
        self._named_repos: set[str] = set()
        if may_read and re.search("打开|阅读|复核|读一下|\\b(?:open|read)\\b", request, re.I):
            self._named_repos = {
                match.casefold()
                for match in re.findall(
                    r"(?<![A-Za-z0-9_./-])([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)(?![A-Za-z0-9_/-])",
                    request,
                )
            }
        self._keys: set[str] = set()
        self._local_matches: set[str] = set()

        self.pending: deque[tuple[str, dict[str, Any]]] = deque()
        self._cursors: set[tuple[str, str, str]] = set()
        self._urls: set[str] = set()
        if not reference_url and not scope and may_read and "http" in request:
            wants_read = re.search(
                r"读取|阅读|打开|看一下|字幕|转写|转录|转文字|视频.{0,6}讲了什么|transcri(?:be|pt)|read_content|\b(?:read|open)\b",
                request,
                re.I,
            )
            restricted = re.search(r"本地|收藏|稍后再看|不要|不用|无需|do not|don't", request, re.I)
            if wants_read and not restricted:
                urls = extract_urls(request)
                if len(urls) == 1:
                    reference_url = urls[0]
        self.reference_url = reference_url if may_read else ""
        self.verbatim = bool(
            re.search(r"逐字|原样引用|原樣引用|verbatim", request, re.I)
        ) and not re.search(
            r"翻译|翻譯|分析|比较|比較|为什么|為什麼|translate|analy[sz]e|compare", request, re.I
        )
        self._one_quoted_sentence = self.verbatim and (
            ordinal_sentence_request(request) or bool(_ONE_QUOTED_SENTENCE.search(request))
        )
        self._readme_quote = self._one_quoted_sentence and bool(
            ordinal_sentence_request(request) and re.search(r"\bREADME\b", request, re.I)
        )
        self.caption_request = bool(
            self.reference_url
            and re.search(r"字幕|转写|转录|转文字|transcri(?:be|pt)", request, re.I)
            and not re.search(
                r"讲了什么|总结|概括|翻译|分析|比较|依据|根据|有哪些|为什么|材料|简介|summari[sz]e|compare|translate|analy[sz]e",
                request,
                re.I,
            )
        )
        self.quote_reply = ""
        self.show_material = bool(
            re.search(r"材料(?:类型|層級|层级)|标题.{0,8}简介.{0,8}字幕|简介.{0,8}字幕", request)
        )
        self.show_links = bool(
            re.search(r"原链接|原連結|仓库链接|附.{0,4}链接|source links?", request, re.I)
        )
        self.materials: dict[str, list[str]] = {}
        self._read_titles: dict[str, str] = {}
        self._local_excerpts: dict[str, str] = {}
        if self.reference_url:
            read_args: dict[str, Any] = {"url": self.reference_url}
            if self._one_quoted_sentence:
                # A README can begin with a long badge or directive preamble.
                read_args["chars"] = 3000
            self.pending.append(("read_content", read_args))

    def material_note(self, answer: str) -> str:
        """Restore a requested source or evidence level using only the actual reads."""
        parts = re.split(r"\n\s*\n|\n(?=\d+[.、)])", answer)
        notes = []
        for url, labels in self.materials.items():
            linked = url in answer
            title = self._read_titles.get(url, "")
            identified = bool(title and title.casefold() in answer.casefold()) or (
                self.show_links and len(self.materials) == 1
            )
            missing_link = self.show_links and not linked and identified
            missing_level = (
                self.show_material
                and linked
                and not all(
                    any(url in part and label in part for part in parts) for label in labels
                )
            )
            excerpt = self._local_excerpts.get(url, "")
            compare = len(labels) > 1 and bool(
                excerpt and (linked or identified) and excerpt not in answer
            )
            if missing_link or missing_level or compare:
                label = "、".join(labels)
                notes.append(f"- [{label}]({url})")
                if compare:
                    notes.append("  > " + excerpt.replace("\n", "\n  > "))
        return "\n\n实际读取的材料\n" + "\n".join(notes) if notes else ""

    def observe(self, name: str, args: dict[str, Any], content: str) -> list[str] | None:
        """Return the observed titles in the requested order once pagination finishes."""
        if name not in {"search_local_content", "search_platform_content", "read_content"}:
            return None
        try:
            data = json.loads(content)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        if name == "read_content":
            url = data.get("url") or args.get("url")
            if (
                (self.show_material or self.show_links)
                and isinstance(url, str)
                and data.get("material_label")
            ):
                label = str(data["material_label"])
                if data.get("item_key"):
                    label = "本地" + label
                    if data.get("material") == "description" and not data.get("truncated"):
                        self._local_excerpts[url] = str(data.get("content", ""))[:300]
                labels = self.materials.setdefault(url, [])
                if label not in labels:
                    labels.append(label)
                self._read_titles[url] = str(data.get("title", ""))
            if (
                self.caption_request
                and url == self.reference_url
                and data.get("material") not in {"subtitles", "transcript"}
            ):
                gap = data.get("gap") or "未取得可读字幕"
                self.quote_reply = f"{gap}。[原链接]({url})"
                return None
            if (
                self._readme_quote
                and url == self.reference_url
                and data.get("material") != "readme"
            ):
                self.quote_reply = f"未取得这条引用的 README，无法逐字摘录。[原链接]({url})"
                return None
            if (
                (self.verbatim or self.caption_request)
                and url == self.reference_url
                and isinstance(data.get("content"), str)
            ):
                passage = data["content"].strip()
                if self._one_quoted_sentence and not self.caption_request:
                    passage = _first_quoted_sentence(passage)
                    if not passage:
                        self.quote_reply = (
                            f"已读取原文，但在当前片段没找到完整的一句。[原链接]({url})"
                        )
                if passage:
                    quoted = "\n".join("> " + line for line in passage.splitlines())
                    label = data.get("provenance") or data.get("material_label") or "原文"
                    if data.get("language"):
                        label += f"（{data['language']}）"
                    if data.get("gap"):
                        label += "。" + str(data["gap"])
                    self.quote_reply = f"{label}\n\n{quoted}\n\n[原链接]({url})"
                    if data.get("truncated"):
                        self.quote_reply += "（当前读取的片段）"
            return None
        items = data.get("items")
        if not isinstance(items, list):
            return None
        exact = (
            [
                row
                for row in items
                if isinstance(row, dict)
                and str(row.get("title", "")).casefold() in self._named_repos
                and str(row.get("url", "")).startswith("https://github.com/")
            ]
            if self._named_repos
            else []
        )
        if name == "search_local_content":
            for row in exact:
                key = row.get("item_key")
                if isinstance(key, str) and key and key not in self._keys:
                    self._keys.add(key)
                    self._local_matches.add(str(row["title"]).casefold())
                    self.pending.append(("read_content", {"item_key": key, "scope": data["scope"]}))
            if self._sort_titles:
                for item in data.get("items", []):
                    if isinstance(item, dict) and item.get("item_key") and item.get("title"):
                        self._titles[item["item_key"]] = item["title"]
                if data.get("has_more") is False:
                    return sorted(self._titles.values(), key=str.casefold)
            cursor = data.get("next_after")
            next_page_needed = self.enumerate or bool(self._named_repos - self._local_matches)
            if next_page_needed and data.get("has_more") and isinstance(cursor, str) and cursor:
                marker = (args.get("platform", ""), args.get("query", ""), cursor)
                if marker not in self._cursors:
                    self._cursors.add(marker)
                    self.pending.append((name, {**args, "after": cursor}))
        else:
            rows = list(exact)
            if self.open_first:
                rows.extend(items[:1])
            elif self.open_each:
                rows.extend(items)
            for row in rows:
                url = row.get("url") if isinstance(row, dict) else None
                if isinstance(url, str) and url and url not in self._urls:
                    self._urls.add(url)
                    self.pending.append(("read_content", {"url": url}))
        return None
