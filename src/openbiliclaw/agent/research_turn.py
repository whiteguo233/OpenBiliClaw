"""One research lifecycle shared by local, platform and web tools."""

from __future__ import annotations

import json
import re
from collections import Counter, deque
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit

from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.platforms import infer_source_platform_from_url
from openbiliclaw.sources.research_documents import Document, documents

from .purchase_research import INSTRUCTIONS, PurchaseResearch, purchase_request
from .research_channels import ResearchChannels, channel, issue_label
from .research_claims import claim_gap, conditions, explicit_use_case_example
from .research_followups import ResearchFollowups
from .research_markdown import unwrap_guided_citations, without_markdown_code
from .research_scope import (
    GITHUB_REPOSITORY_TERM,
    SourceScope,
    allowed_read_directions,
    cross_platform_request,
    explicit_search_term,
    named_platforms,
    restrict_collection_tools,
    search_directions,
    source_scope,
    split_platform_exclusions,
    supplemental_search_forbidden,
)
from .research_screening import ResearchScreening
from .tool_text import explicit_tool_requests
from .tools.product_offers import transaction_page
from .tools.registry import ToolRegistry, ToolResult, archived_platforms
from .tools.web_reading import redirect_allowed, same_public_document

_SEARCH = {"search_local_content", "search_platform_content", "search_web"}
_READ = {"read_content", "read_webpage"}
_DEEP = re.compile(r"深度(?:调研|研究|搜索|检索)|deep (?:research|search)", re.I)
_COMPARE = re.compile(r"对比|比较|异同|差异|区别|优缺点|compare|versus|difference", re.I)
_ORIGINAL_REQUEST = re.compile(
    r"(?:实际|真正|确实|已)?(?:读过|读到|已读|看过|看完|核实过)的?(?:原文|正文)"
    r"|(?:打开|阅读|核对|核实)(?:每份|每篇|一份|一篇|一下)?(?:原文|正文)"
    r"|只(?:读|阅读|打开)[^，。；\n]{0,24}(?:原文|正文|README)"
    r"|\b(?:open|read|verify) (?:the |each )?(?:original|full) (?:text|source|article)\b",
    re.I,
)
_SINGLE_AUTHORED_EXAMPLE = re.compile(
    r"(?:一|1)[个项条]\s*(?:帖子里)?作者(?:明确|明確)?(?:列出|提到|给出|給出)的?"
    r"\s*(?:(?:具体|明示)的?)?(?:使用场景|应用场景|用例)"
    r"|(?:作者明确(?:列出|提到|给出)的?)\s*(?:一个|一条)(?:使用场景|应用场景|用例)"
)
_EXAMPLE_ADDITIONAL_WORK = re.compile(
    r"对比|比较|分析|评估|翻译|逐字|所有|全部|多个|分别|各自|并(?:解释|说明|总结|评价|推断|给出|建议)"
)
_OTHER_PAGES_ONLY = re.compile(
    r"(?:^|(?<=[，。；！？,;!?\s]))(?:除此[之以]外\s*[，,]?\s*请?不要(?:打开|阅读)(?:任何|其他)?"
    r"|不要(?:打开|阅读)(?:任何)?其他)(?:网页|链接|页面)(?=[。；，、！？,;!?.\s]|$)"
)
_REPOSITORY = re.compile(r"https://github\.com/([a-z0-9-]+/[a-z0-9_.-]+)/?", re.I | re.ASCII)
_SINGLE_REPO = re.compile(
    r"只(?:允许|能)?(?:读|阅读|打开)\s*(?:一|1)[份篇个]\s*(?:README|仓库|项目)"
    r"|只打开[^，。；\n]{0,24}最相关的?(?:一|1)个仓库",
    re.I,
)
_SINGLE_ORIGINAL = re.compile(
    r"(?:只要|只(?:允许|能)?(?:读|阅读|打开))\s*(?:最相关的?)?\s*(?:一|1)[份篇条个]"
    r"[^，。；\n]{0,16}(?:原文|正文|全文|README|帖子)",
    re.I,
)
_TOP_REPO_README = re.compile(r"(?:读|阅读|打开)最相关的?(?:仓库|项目)的?\s*README", re.I)
_SKIP_SECOND_READ = re.compile(
    r"(?:不要|禁止|别|无需)(?:读|阅读|打开)(?:或引用)?第(?:二|2)[个份条](?:仓库|项目|链接|README)?",
    re.I,
)
_PAGE_CHARS = 3000
_MAX_CONTINUATIONS = 4
_MAX_PER_DOCUMENT = 2
_GUIDE = """
这是一次资料研究。先识别问题和限定范围，分开查找不同来源，用 read_content 打开原文，
再按缺口补查或改关键词。用本地 item_key 读历史材料，公开网页只传 url。优先覆盖用户点名的来源。
最后先回答用户想做的判断，说明理由、关键分歧和适用条件。每个关键判断紧跟本轮已读原文的
Markdown 链接，使用工具返回的完整 URL。只读到简介或检索摘要时要说明，不能当作原文。
本地历史收录只作为补充，不得推断平台现状，不要用其中的私有信息发起外部查询。
注意 provenance、gap 和时间码。本机转写仅覆盖标明的片段，不能代替发布字幕。
条目资料只证明所列平台数据。
逐项核对条件、数值和操作细节，不能把问题里的假设当事实。未在已读片段中找到依据的部分请明确说无法核实。
如覆盖不足，明确还缺什么。不要把两个同站链接说成跨平台验证。"""
Action = tuple[str, dict[str, Any]]


@dataclass(frozen=True)
class Material:
    """A document opened in this turn. Multiple offsets still count as one document."""

    url: str
    title: str
    kind: str
    local: bool
    excerpt: str
    offset: int
    more: bool = False
    cursor: int | None = None

    @property
    def primary(self) -> bool:
        return self.kind in {"subtitles", "body", "readme", "web_text"}

    def preview(self) -> str:
        """One short plain passage from a public document if synthesis is unavailable."""
        if self.local or not self.primary:
            return ""
        for paragraph in re.split(r"\n\s*\n", self.excerpt):
            text = " ".join(paragraph.split())
            if (
                len(text) < 30
                or re.search(r"[<>{}\x60]|https?://|!\[|\]\(", text)
                or not re.match(r"(?:\[\d+:\d{2}\] )?[\w一-龥]", text)
            ):
                continue
            sentence = re.split(r"(?<=[。！？])|(?<=[.!?])\s+", text, maxsplit=1)[0]
            if len(sentence) < 24:
                continue
            quote = sentence[:110]
            if len(sentence) > 110 or not sentence.endswith((".", "。", "!", "?", "！", "？")):
                quote += "…"
            return re.sub(r"([\\\[\]*_|])", r"\\\1", quote)
        return ""

    def threshold_quotes(self, requested: set[str], seen: set[str]) -> list[str]:
        """Return whole, plain lines only; never complete a clipped condition."""
        if self.local or not self.primary or not requested:
            return []
        lines = self.excerpt.split("\n")
        if self.more:
            lines.pop()
        quotes = []
        for line in lines[1 if self.offset else 0 :]:
            if len(seen) >= 4:
                break
            line = line.strip()
            if (
                not line.isprintable()
                or len(line) > 160
                or re.search(r"[<>{}\x60\[\]]|://|www\.", line, re.I)
            ):
                continue
            matches = requested.intersection(value for _, value, _ in conditions(line))
            if matches and not seen.intersection(matches):
                seen.update(matches)
                quotes.append(line)
        return quotes

    @property
    def source(self) -> str:
        return (
            "本地"
            if self.local
            else infer_source_platform_from_url(self.url)
            or (urlsplit(self.url).hostname or "").removeprefix("www.")
        )


class ResearchTurn:
    """Mediate plan, observed material and completion without owning the model protocol."""

    # Live local synthesis stalled for over ten minutes. Keep the successful
    # tool results available after a bounded wait for each follow-up completion.
    synthesis_timeout = 90.0
    turn_model_deadline = 120.0

    def __init__(
        self,
        request: str,
        registry: ToolRegistry,
        *,
        sources: SourceScope | None = None,
        saved_scope: str = "",
        reference_url: str = "",
        purchase_context: str = "",
    ) -> None:
        self.sources = sources or (
            SourceScope(local=saved_scope) if saved_scope else source_scope(request)
        )
        if not self.sources.no_web and not (_SEARCH | _READ).intersection(registry.names):
            self.sources = SourceScope()
        self.instructions = ""
        self.purchase: PurchaseResearch | None = None
        buying = purchase_context or purchase_request(request)
        if reference_url and re.search(r"逐字|原样引用|原樣引用|verbatim", request, re.I):
            buying = ""
        if self.sources.local:
            registry = restrict_collection_tools(registry, self.sources.local)
            self.instructions = "\n仅用指定的本地资料。不可声称核实了当前在线情况或售价。"
        elif "read_content" in registry and (buying or self.sources.restricted):
            names = _SEARCH | _READ
            if not self.sources.restricted:
                names = names | explicit_tool_requests(request, set(registry.names))
            registry = registry.subset(names)
            if buying:
                self.purchase = PurchaseResearch(buying, set(registry.names), self.sources)
                registry.register(self.purchase.tool())
                self.instructions += "\n" + INSTRUCTIONS
            if self.sources.online_only:
                registry = registry.subset(set(registry.names) - {"search_local_content"})
                self.instructions += "\n仅查在线来源，不得使用历史收录。"
            elif self.sources.restricted:
                self.instructions += "\n只能用指定的来源，禁止全网搜索或引用其他来源。"
        scoped, _ = split_platform_exclusions(request)
        direction = search_directions(scoped)
        self.screening = ResearchScreening(scoped)
        self.screening_comparison = bool(
            re.search(
                r"对比|比较|分析|总结|各自.{0,8}结论|compare|summarize|analyse", direction, re.I
            )
        )
        if self.sources.no_web:
            self.instructions += "\n不得访问网页或抓取链接；只能处理用户已经提供的文字。"
            registry = registry.subset(set())
        elif self.sources.denied_urls:
            self.instructions += "\n不要访问用户明确排除的链接，也不要用它们作为证据。"
        if self.sources.excluded:
            self.instructions += "\n排除平台：" + "、".join(sorted(self.sources.excluded))
            self.instructions += "。请仅使用其余允许的平台，不使用通用网页搜索。"
            registry = registry.subset(set(registry.names) - {"search_web"})
        self.registry = registry
        # “Do not open any OTHER page” reinforces an existing exact allow-list.
        # Only remove that modifier for scheduling, never from the user's prompt.
        literal_query = explicit_search_term(scoped)
        selected_platforms = tuple(
            p for p in self.sources.platforms if p not in self.sources.excluded
        )
        self._literal_query = self.sources.literal_search
        self._literal_initial = bool(self._literal_query and literal_query == self._literal_query)
        self._literal_hits: set[str] = set()
        self._literal_platforms = frozenset(selected_platforms)
        self._literal_outcomes: dict[str, str] = {}
        if self._literal_query and reference_url and self.sources.allows_url(reference_url):
            self._literal_hits.add(reference_url)
        self._single_platform = selected_platforms[0] if len(selected_platforms) == 1 else ""
        single_github = bool(literal_query and self._single_platform == "github")
        explicit_single = bool(
            literal_query and self._single_platform and _SINGLE_ORIGINAL.search(direction)
        )
        self._exact_github = bool(
            single_github
            and GITHUB_REPOSITORY_TERM.fullmatch(literal_query)
            and supplemental_search_forbidden(scoped)
        )
        comparing = bool(_COMPARE.search(direction) or cross_platform_request(direction))
        self._single_query = (
            literal_query
            if explicit_single
            or (
                single_github
                and (
                    self._exact_github
                    or _SINGLE_REPO.search(direction)
                    or (_TOP_REPO_README.search(direction) and not comparing)
                )
            )
            else ""
        )
        self._single_candidate = ""
        self._single_search_done = False
        self._single_stop = ""
        self._single_read_done = False
        if (
            self.sources.local
            and supplemental_search_forbidden(scoped)
            and GITHUB_REPOSITORY_TERM.fullmatch(literal_query)
            and named_platforms(direction) == ("github",)
        ):
            self._single_stop = "本轮没有进行 GitHub 在线检索，不能用本地收录判断项目是否存在。"
        scheduling = _SKIP_SECOND_READ.sub("", scoped) if self._single_query else scoped
        if self.sources.links_only and self.sources.urls:
            scheduling = allowed_read_directions(_OTHER_PAGES_ONLY.sub("", scoped))
        self.followups = ResearchFollowups(
            scheduling, self.sources.local, set(registry.names), reference_url
        )
        selected_sources = self.sources.platforms or named_platforms(direction)
        self.platforms = (
            tuple(p for p in selected_sources if p != "web" and p not in self.sources.excluded)
            if not self.sources.local
            else ()
        )
        # Reading deeply on one site is not the same contract as independent
        # cross-platform corroboration. Neither is decided by the model.
        deep = bool(_DEEP.search(direction))
        self.multiple = bool(
            cross_platform_request(direction)
            or len(self.platforms) > 1
            and (deep or explicit_search_term(scoped))
        )
        self._focus_repo = self.multiple and not re.search(
            r"(?:两个|多个|两份|不同|各个)\s*(?:仓库|项目|实现)|(?:repos|repositories|projects)\b",
            direction,
            re.I,
        )
        self._repo_background: dict[str, str] = {}
        self._repo_spare: tuple[str, list[str]] | None = None
        self._repo_spare_used = False
        self._broaden = deep or self.multiple
        platform_tool = registry.get("search_platform_content")
        available = platform_tool.source_platforms if platform_tool else ()
        self._all_platforms = bool(
            not self.purchase
            and (self.sources.permits("search_web", {}) or self.sources.remaining_platforms)
            and not self.platforms
            and not re.search(r"(?:禁止|不要|别|不用|无需|除了|排除)", direction)
            and re.search(r"全平台\s*(?:搜索|检索|搜一下)", direction)
        )
        if self._all_platforms:
            self.platforms = tuple(
                p
                for p in available or ()
                if p != "web" and self.sources.permits("search_platform_content", {"platform": p})
            )
        self.channels = ResearchChannels(self.platforms)
        if self.purchase and self.followups.may_read:
            defaults = (
                "bilibili",
                "zhihu",
                "v2ex",
                "youtube",
                "xiaohongshu",
                "reddit",
                "weibo",
                "douyin",
            )
            selected = [p for p in defaults if p in (available or ())][: 4 if self._broaden else 2]
            # A named channel is an explicit request even if its connector is unavailable.
            if platform_tool and self.platforms:
                selected = list(self.platforms)
            if available is not None or self.platforms:
                self.purchase.start(request, selected, explicit=bool(self.platforms))
        supplied = tuple(
            url
            for url in extract_urls(scoped)
            if not (
                self.sources.excluded
                or self.sources.links_only
                or self.sources.no_web
                or self.sources.denied_urls
            )
            or self.sources.allows_url(url)
        )
        urls = self.sources.urls or supplied
        if self.sources.excluded:
            urls = tuple(url for url in urls if self.sources.allows_url(url))
        # A follow-up ("the second one") inherits the allow-list, not a
        # requirement to re-open the entire previous comparison.
        self._required_links = frozenset(supplied if self.sources.links_only else ())
        self._direction = direction
        self._authored_example = bool(
            (len(self._required_links) == 1 or self._single_query)
            and not self.multiple
            and _SINGLE_AUTHORED_EXAMPLE.search(direction)
            and not _EXAMPLE_ADDITIONAL_WORK.search(direction)
        )
        self._thresholds = conditions(direction) if self._required_links else set()
        wants_original = bool(
            _ORIGINAL_REQUEST.search(direction)
            and not (self.followups.open_each or self.followups.open_first)
        )
        self._requires_original = wants_original
        direct_evidence = wants_original and not deep and not _COMPARE.search(direction)
        local_lookup = bool(
            self.sources.local in {"favorite", "watch_later"} and not _COMPARE.search(direction)
        )
        self._minimum = (
            1
            if not self.multiple
            and (not comparing or bool(self._required_links))
            and (
                len(self._required_links) == 1
                or (
                    not self._required_links
                    and (direct_evidence or self._single_query or local_lookup)
                )
            )
            else 2
        )
        self.research = bool(
            not self.purchase
            and self.followups.may_read
            and not self.followups.verbatim
            and not self.followups.enumerate
            and (
                self.multiple
                or (
                    self.screening.active
                    and bool(
                        self.platforms
                        or deep
                        or re.search(r"搜索|检索|查找|search", direction, re.I)
                    )
                )
                or bool(self._single_query)
                or deep
                or wants_original
                or bool(self._required_links)
                or (
                    _COMPARE.search(direction)
                    and (
                        len(urls) > 1
                        or self.platforms
                        or re.search(r"搜|查|资料|原文|来源|教程|收藏|本地", request)
                    )
                )
            )
        )
        if self.research:
            self.registry = registry.subset(
                _SEARCH | _READ | explicit_tool_requests(request, set(registry.names))
            )
        self._documents: dict[str, Document] = {}
        self._caption_sent = False
        self._archive_query = ""
        self._archive_sources: dict[str, bool] = {}
        self.materials: dict[tuple[str, bool], Material] = {}
        self.attempted: set[tuple[str, str, int]] = set()
        self.searched = self.channels.searches
        self._retries: set[str] = set()
        self._pages: deque[tuple[str, int]] = deque()
        self._continued: Counter[str] = Counter()
        self._repaired = False
        self.citation_only = False
        if self._single_query:
            self.instructions += (
                "\n仅使用指定关键词获取结果，最多打开一份实际命中的原文。"
                "不要补搜、使用本地历史或把预览当作原文。"
            )
            if "search_platform_content" in self.registry:
                self.followups.pending.append(
                    (
                        "search_platform_content",
                        {
                            "query": self._single_query,
                            "platform": self._single_platform,
                            "limit": 3,
                        },
                    )
                )
        if self._literal_query and not self._single_query:
            self.instructions += (
                "\n每个指定平台仅查一次用户指定的原词。不可补搜、换关键词、查其他平台或用本地历史。"
            )
            if self._literal_initial and "search_platform_content" in self.registry:
                for platform in selected_platforms:
                    self.followups.pending.append(
                        (
                            "search_platform_content",
                            {
                                "query": literal_query,
                                "platform": platform,
                                "limit": 3,
                            },
                        )
                    )
        if self.research:
            self.instructions += _GUIDE
            if self.screening.active and self.screening_comparison:
                self.instructions += (
                    "\n请回答内容问题并逐项引用来源。互动数字、推广标签及筛选结果由程序生成，"
                    "不要在正文复述、推断或补写这些字段。"
                )
            if self._required_links:
                self.instructions += (
                    "\n仅使用指定链接。逐项引用本轮实际读到的每份指定原文，不能省略 URL。"
                )
            if (
                not urls
                and not reference_url
                and not self._single_query
                and not self._literal_query
            ):
                self._explicit_search(scoped)
            if not self.sources.local:
                for url in urls[:6]:
                    args: dict[str, Any] = {"url": url}
                    if url in self._required_links:
                        args["chars"] = _PAGE_CHARS
                    self.followups.pending.append(("read_content", args))

    def _explicit_search(self, request: str) -> None:
        """Run one explicit query against the named sources, even if a source fails."""
        if re.search(
            r"(?:不要|禁止|别|不用|无需)(?:再)?(?:搜|查|检索)", search_directions(request)
        ):
            return
        query = explicit_search_term(request)
        if not query:
            return
        if (
            "search_local_content" in self.registry
            and not self.sources.restricted
            and not re.search(
                r"公开|在线|联网|本地|历史|已收录|收藏|稍后再看|只(?:搜|查|看|用|参考)|仅|实时|最新|今天|当前|现在"
                r"|online only|live only|cache|histor|local|latest|current|today",
                request,
                re.I,
            )
        ):
            self._archive_query = query
        # Only reuse a literal keyword chosen for this request. Never take text from
        # a local document, a note, an earlier query or an untrusted tool result.
        if "search_local_content" in self.registry and (
            self.sources.local
            or (
                re.search(r"本地|历史资料|已收录", request)
                and not re.search(
                    r"(?:不|别|无需|不要|禁止|排除).{0,8}(?:本地|历史资料|已收录)", request
                )
            )
        ):
            self.followups.pending.append(("search_local_content", {"query": query, "limit": 3}))
        if "search_platform_content" in self.registry:
            for platform in self.platforms:
                self.followups.pending.append(
                    ("search_platform_content", {"query": query, "platform": platform, "limit": 3})
                )
        if "search_web" in self.registry and (
            self._all_platforms or re.search(r"公开网页|全网|网页搜索|open web", request, re.I)
        ):
            self.followups.pending.append(("search_web", {"query": query, "limit": 3}))

    @property
    def guarded(self) -> bool:
        return self.research or self.purchase is not None

    @property
    def incomplete_fixed_plan(self) -> bool:
        """After scheduled work drains, never ask a model to invent missing originals."""
        if not self.research or not self._required_links or self.followups.caption_request:
            return False
        # A read can succeed with only metadata. Count it as attempted, not
        # evidence. More than six supplied links may leave valid work to do.
        completed = {url for url, scope, offset in self.attempted if not scope and not offset}
        completed.update(url for _, url in self.channels.read_failures)
        originals = {doc.url for doc in self._originals()}
        return self._required_links <= completed and not self._required_links <= originals

    @property
    def synthesis_only(self) -> bool:
        """After scheduled reads, do not repeat a completed fixed-source plan."""
        return (
            self.citation_only
            or bool(self._single_read_done and self._originals())
            or bool(
                self.research
                and self._required_links
                and self._required_links <= {doc.url for doc in self._originals()}
            )
        )

    def schemas(self, schemas: list[dict[str, Any]], required: set[str]) -> list[dict[str, Any]]:
        if self.synthesis_only and not required:
            # Use only the actual passages; a bounded read may still be partial.
            return []
        p = self.purchase
        if (
            p
            and p.web_allowed
            and (p.searches or p.corrections)
            and not required
            and not p.web_queries
        ):
            return [s for s in schemas if s["function"]["name"] == "search_web"]
        return schemas

    def _read_key(self, args: dict[str, Any]) -> tuple[str, str, int]:
        return (
            str(args.get("url") or args.get("item_key") or ""),
            str(self.sources.local or args.get("scope") or ""),
            int(args.get("offset") or 0),
        )

    def next_action(self, *, remaining: int = 2) -> Action | None:
        """Never charge another step for a duplicate automatic read."""
        while self.followups.pending:
            name, args = self.followups.pending.popleft()
            if name in _READ and self._read_key(args) in self.attempted:
                continue
            if name == "search_platform_content" and args.get("platform") in self.searched:
                continue
            if name == "search_web" and "网页" in self.searched:
                continue
            if self.sources.permits(name, args):
                return name, args
        while read := self.channels.take():
            if self._read_key(read) not in self.attempted and self.sources.permits(
                "read_content", read
            ):
                return "read_content", read
        if remaining > 1 and (extra := self._next_repository()):
            return "read_content", extra
        # Only after ordinary online reads, at most one local lookup per blocked platform.
        for platform, done in self._archive_sources.items():
            if not done:
                self._archive_sources[platform] = True
                if not self.channels.restricted_access(platform):
                    continue
                return "search_local_content", {
                    "query": self._archive_query,
                    "platform": platform,
                    "scope": "collected",
                    "limit": 5,
                }
        # First read across sources, then advance eligible cursors FIFO. Leave
        # one step for synthesis. Calls still pass through the ordinary dispatcher.
        while remaining > 1 and self._pages and self._continued.total() < _MAX_CONTINUATIONS:
            url, cursor = self._pages.popleft()
            doc = self.materials.get((url, False))
            page = {"url": url, "offset": cursor, "chars": _PAGE_CHARS}
            if (
                doc
                and doc.cursor == cursor
                and self._continued[url] < _MAX_PER_DOCUMENT
                and self._read_key(page) not in self.attempted
                and self.sources.permits("read_content", page)
            ):
                self._continued[url] += 1
                return "read_content", page
        return self.purchase.next_action() if self.purchase else None

    def next_batch(self, remaining: int) -> list[Action]:
        """Group only independent scheduled searches. Each still consumes one step."""
        first = self.next_action(remaining=remaining)
        if first is None:
            return []
        batch = [first]
        seen = {channel(*first)}
        pending = self.followups.pending
        if self.purchase and not pending:
            pending = self.purchase.pending
        while pending and len(batch) < min(remaining, 3):
            name, args = pending[0]
            if first[0] not in {"search_platform_content", "search_web"} or name not in {
                "search_platform_content",
                "search_web",
            }:
                break
            tool = self.registry.get(name)
            initial = self.registry.get(first[0])
            source = channel(name, args)
            if (
                source in seen
                or (
                    tool is not None
                    and source in tool.extension_platforms
                    and not seen.isdisjoint(tool.extension_platforms)
                )
                or source in self.searched
                or not self.sources.permits(name, args)
                or not initial
                or initial.permission_level != "read"
                or not tool
                or tool.permission_level != "read"
            ):
                break
            seen.add(source)
            batch.append(pending.popleft())
        return batch

    def _permits_single_lookup(self, name: str, args: dict[str, Any]) -> bool:
        if not self._single_query:
            return True
        if name == "search_platform_content":
            return (
                not self._single_search_done
                and args.get("platform") == self._single_platform
                and args.get("query") == self._single_query
            )
        if (
            name == "read_content"
            and self._single_candidate
            and args.get("url") == self._single_candidate
        ):
            offset = args.get("offset", 0)
            if type(offset) is not int or offset < 0:
                return False
            if not offset:
                return not self._single_read_done
            doc = self.materials.get((self._single_candidate, False))
            return bool(doc and doc.cursor == offset and offset > 0)
        return False

    def _select_single_github(self, result: ToolResult, page: dict[str, Any]) -> None:
        self._single_search_done = True
        rows = page.get("items", page.get("results"))
        if not result.ok or not isinstance(rows, list):
            self._single_stop = "未能完成这次 GitHub 检索，无法判断是否有该项目。"
            return
        incomplete = bool(page.get("degraded") or page.get("scope_complete") is False)
        term = self._single_query.casefold()
        candidates: list[tuple[str, bool]] = []
        for row in rows:
            url = row.get("url") if isinstance(row, dict) else None
            match = _REPOSITORY.fullmatch(url) if isinstance(url, str) else None
            if not url or not match or not self.sources.allows_url(url):
                continue
            path = match[1].casefold()
            candidates.append((url, term in (path, path.split("/")[1])))
        exact = [url for url, match in candidates if match]
        exact_requested = self._exact_github or (
            "/" in term and bool(GITHUB_REPOSITORY_TERM.fullmatch(term))
        )
        if exact_requested and not exact:
            self._single_stop = (
                "GitHub 搜索结果不完整，未能确认是否有该项目。"
                if incomplete
                else "本次使用指定关键词在 GitHub 的搜索结果中，没有找到这个项目。"
            )
            return
        if not candidates:
            self._single_stop = (
                "GitHub 搜索结果不完整，无法确认可打开的 README。"
                if incomplete
                else "本次 GitHub 搜索未找到可打开 README 的仓库。"
            )
            return
        if not self.followups.may_read:
            if exact:
                self._single_stop = f"GitHub 搜索结果中找到项目 [仓库]({exact[0]})，未读取原文。"
            else:
                self._single_stop = "按本轮限制没有打开仓库，无法基于 README 核对。"
            return
        self._single_candidate = exact[0] if exact else candidates[0][0]
        self.followups.pending.append(
            ("read_content", {"url": self._single_candidate, "chars": _PAGE_CHARS})
        )

    def _permits_literal_lookup(self, name: str, args: dict[str, Any]) -> bool:
        if not self._literal_query or self._single_query:
            return True
        if name == "search_platform_content":
            platform = str(args.get("platform", ""))
            return (
                self._literal_initial
                and platform not in self.searched
                and args.get("query") == self._literal_query
            )
        return name == "read_content" and args.get("url") in self._literal_hits

    def _select_single_public_post(self, result: ToolResult, page: dict[str, Any]) -> None:
        self._single_search_done = True
        rows = page.get("items", page.get("results"))
        if not result.ok or not isinstance(rows, list):
            self._single_stop = "未能完成指定平台检索，没有取得可核验的原文。"
            return
        if self.followups.may_read:
            for row in rows:
                url = row.get("url") if isinstance(row, dict) else None
                if (
                    isinstance(url, str)
                    and self.sources.allows_url(url)
                    and infer_source_platform_from_url(url) == self._single_platform
                    and (
                        self._single_platform != "v2ex"
                        or re.fullmatch(r"/t/\d+/?", urlsplit(url).path)
                    )
                ):
                    self._single_candidate = url
                    self.followups.pending.append(
                        ("read_content", {"url": url, "chars": _PAGE_CHARS})
                    )
                    return
        self._single_stop = "只取得搜索结果或预览，没有读到可核验的原文。"

    def _validate_read_identity(
        self, name: str, args: dict[str, Any], result: ToolResult
    ) -> ToolResult:
        requested = args.get("url")
        exact_read = bool(
            self.research
            or self._single_query
            or self._literal_query
            or self.sources.links_only
            or (self.followups.reference_url and requested == self.followups.reference_url)
        )
        if not (
            exact_read
            and result.ok
            and name in _READ
            and isinstance(requested, str)
            and requested
            and not (self.sources.local or args.get("scope") or args.get("item_key"))
        ):
            return result
        try:
            page = json.loads(result.content)
        except ValueError:
            page = None
        actual = page.get("url") if isinstance(page, dict) else None
        if not isinstance(actual, str) or not same_public_document(requested, actual):
            return ToolResult(
                ok=False,
                content="返回的原文地址无法与请求核对，未将它作为证据。",
                error="source_identity",
            )
        if actual != requested:
            page["url"] = requested
            return replace(result, content=json.dumps(page, ensure_ascii=False))
        return result

    async def dispatch(self, name: str, args: dict[str, Any]) -> ToolResult:
        if (
            not self.sources.permits(name, args)
            or not self._permits_single_lookup(name, args)
            or not self._permits_literal_lookup(name, args)
        ):
            return ToolResult(
                ok=False, content="本轮限定了资料来源，此请求未执行。", error="source_scope"
            )
        if prior := self.channels.prior_search(name, args):
            return prior
        # A model may page beyond the first auto-read or open another archived
        # hit by URL. Resolve its platform from the local row, not model arguments.
        archive = archived_platforms.set(
            frozenset(self._archive_sources) if name == "read_content" else frozenset()
        )
        active = documents.set(self._documents)
        try:
            if not self.sources.restricted or self.sources.local:
                result = await self.registry.dispatch(name, args)
            else:
                token = redirect_allowed.set(self.sources.allows_url)
                try:
                    result = await self.registry.dispatch(name, args)
                finally:
                    redirect_allowed.reset(token)
            if self.guarded and name in _SEARCH | _READ and result.error == "handler_error":
                # The registry logs exception diagnostics locally. Keep those
                # details out of both the chat stream and the model prompt.
                return replace(result, content=issue_label(result.reason))
            return self._validate_read_identity(name, args, result)
        finally:
            documents.reset(active)
            archived_platforms.reset(archive)

    def observe(
        self, name: str, args: dict[str, Any], result: ToolResult, *, result_visible: bool = True
    ) -> list[str] | None:
        """Advance the plan using only the actual result, before display truncation."""
        if result.error == "source_scope":
            # A model proposal blocked before I/O must never overwrite the
            # actual search result or change observed coverage.
            return None
        if self.purchase:
            self.purchase.observe(name, args, result.content, result.ok)
        f = self.followups
        if name in _READ and result.ok:
            self.attempted.add(self._read_key(args))
        # In the December 12 acceptance run two product pages timed out. Bound
        # retries to transient failures on explicit references and product pages.
        url = str(args.get("url") or "")
        if (
            name in _READ
            and not result.ok
            and result.retryable
            and url
            and url not in self._retries
            and len(self._retries) < 2
            and (
                url == f.reference_url
                or self.sources.links_only
                or (self.purchase and transaction_page(url))
            )
        ):
            self._retries.add(url)
            f.pending.append((name, args))
            return None
        if (
            not result.ok
            and (f.verbatim or f.caption_request)
            and f.reference_url
            and name == "read_content"
            and args.get("url") == f.reference_url
        ):
            f.quote_reply = (
                f"未能取得这条链接的字幕。[原链接]({f.reference_url})"
                if f.caption_request
                else f"未能读取这条引用的原文，无法逐字核对。[原链接]({f.reference_url})"
            )
        titles = (
            f.observe(name, args, result.content)
            if result.ok and not (self._single_query and name in _SEARCH)
            else None
        )
        if name not in _SEARCH | _READ:
            return titles
        try:
            raw_page = json.loads(result.content) if result.ok else None
        except ValueError:
            raw_page = None
        page = raw_page if isinstance(raw_page, dict) else {}
        self.channels.observe(name, args, result, page)
        if result.ok and self.screening.active and not self.purchase and not self.sources.local:
            if name == "search_platform_content":
                platform = str(args.get("platform") or "")
                items = page.get("items")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and self.sources.allows_url(
                            str(item.get("url") or "")
                        ):
                            self.screening.record(platform, item)
            elif name == "read_content" and not (args.get("scope") or args.get("item_key")):
                url = str(page.get("url") or "")
                platform = infer_source_platform_from_url(url)
                if platform and self.sources.allows_url(url) and url == args.get("url"):
                    self.screening.record(platform, page, detail=True)
        if self._literal_query and name == "search_platform_content":
            platform_name = str(args.get("platform", ""))
            rows = page.get("items", page.get("results"))
            if result.ok and isinstance(rows, list):
                self._literal_hits.update(
                    hit_url
                    for row in rows
                    if isinstance(row, dict)
                    and isinstance(hit_url := row.get("url"), str)
                    and self.sources.allows_url(hit_url)
                    and infer_source_platform_from_url(hit_url) == platform_name
                )
                status = (
                    "没有找到与原词匹配的结果"
                    if not rows
                    and page.get("scope_complete")
                    and page.get("affirmative_empty")
                    and not page.get("degraded")
                    else "在本次可查范围内未取得可核验结果"
                )
            else:
                status = "检索未完成，无法判断是否有匹配结果"
            self._literal_outcomes[platform_name] = status
        if self._single_query and result.error != "source_scope":
            if name == "search_platform_content":
                if self._single_platform == "github":
                    self._select_single_github(result, page)
                else:
                    self._select_single_public_post(result, page)
                return titles
            if name == "read_content":
                self._single_read_done = True
                if (
                    not result.ok
                    or page.get("material")
                    != ("readme" if self._single_platform == "github" else "body")
                    or not str(page.get("content", "")).strip()
                ):
                    self._single_stop = (
                        "已定位 GitHub 搜索结果，但没有读到可核验的 README；未改读其他仓库。"
                        if self._single_platform == "github"
                        else "已定位帖子，但没有读到可核验的原文正文；未改读其他帖子。"
                    )
        platform = str(args.get("platform") or "")
        if (
            self._archive_query
            and args.get("query") == self._archive_query
            and platform in self.platforms
        ):
            if name == "search_platform_content" and self.channels.restricted_access(platform):
                self._archive_sources.setdefault(platform, False)
            elif (
                name == "search_local_content"
                and self._archive_sources.get(platform)
                and args.get("scope") == "collected"
            ):
                # A saved description is a useful lead only if no post text was found.
                # Keep title-only hits out of read_content and the evidence count.
                rows = [
                    row
                    for row in page.get("items") or []
                    if isinstance(row, dict)
                    and row.get("url")
                    and str(row.get("item_key") or "").startswith(platform + ":")
                    and row.get("material") in {"body", "description"}
                ]
                if rows:
                    best = min(rows, key=lambda r: r["material"] != "body")
                    item_key = str(best["item_key"])
                    self.channels.offer("本地", {"scope": "collected", "item_key": item_key})
                return titles
        if not self.guarded:
            return titles
        if (
            name in _SEARCH
            and self.research
            and result.error not in {"source_scope", "invalid_arguments"}
        ):
            # A failed first provider must not cancel the other requested searches.
            self._extend(name, args, page)
        if not result.ok or not page:
            return titles
        if name in _READ and result_visible:
            self._record_passage(name, args, page)
        return titles

    def _record_passage(self, name: str, args: dict[str, Any], page: dict[str, Any]) -> None:
        """Only join contiguous primary text from the same public document."""
        url = str(page.get("url") or args.get("url") or "")
        text = page.get("content")
        if (
            not url.startswith(("https://", "http://"))
            or not isinstance(text, str)
            or not text.strip()
        ):
            return
        local = bool(
            page.get("item_key") or self.sources.local or args.get("scope") or args.get("item_key")
        )
        if not local and not self.sources.allows_url(url):
            return
        kind = str(page.get("material") or ("web_text" if name == "read_webpage" else ""))
        key = (url, local)
        prior = self.materials.get(key)
        offset = int(args.get("offset") or 0)
        if page.get("offset", offset) != offset:
            return
        # A valid cursor alone is not a snapshot. Never refetch an uncached
        # page or combine content from different documents or translations.
        cached = self._documents.get(url)
        same_snapshot = bool(
            cached
            and cached.material == kind
            and cached.provenance == str(page.get("provenance") or "")
            and cached.language == str(page.get("language") or "")
            and cached.text[offset : offset + len(text)] == text
        )
        if offset and args.get("url") and not local and args["url"] != url:
            return
        cursor = page.get("next_offset")
        more = bool(page.get("truncated") or cursor is not None)
        if (
            name != "read_content"
            or not same_snapshot
            or local
            or args.get("url") != url
            or page.get("truncated") is False
            or type(cursor) is not int
            or cursor != offset + len(text)
            or len(text) > _PAGE_CHARS
        ):
            cursor = None
        doc = Material(url, str(page.get("title") or url), kind, local, text, offset, more, cursor)
        if prior and doc.primary and prior.primary and offset > prior.offset:
            if (
                local
                or not same_snapshot
                or prior.cursor != offset
                or kind != prior.kind
                or args.get("url") != url
                or len(prior.excerpt) + len(text) > _PAGE_CHARS * (1 + _MAX_PER_DOCUMENT)
            ):
                return
            doc = replace(prior, excerpt=prior.excerpt + text, more=more, cursor=cursor)
        elif prior and (not doc.primary or (prior.primary and prior.offset <= offset)):
            return
        self.materials[key] = doc
        focus = self.materials.get((self._repo_background.get(url, ""), False))
        if (
            self.research
            and doc.primary
            and cursor is not None
            and not doc.offset
            and not (focus and focus.primary)
        ):
            self._pages.append((url, cursor))

    def caption_attachment(self, name: str, args: dict[str, Any]) -> dict[str, object] | None:
        """Offer one requested track for replay without putting it into model messages."""
        follow = self.followups
        if (
            name != "read_content"
            or self._caption_sent
            or not follow.caption_request
            or self.sources.local
            or args.get("scope")
            or args.get("url") != follow.reference_url
        ):
            return None
        doc = self._documents.get(follow.reference_url)
        if not doc or not doc.track or doc.material not in {"subtitles", "transcript"}:
            return None
        self._caption_sent = True
        attachment = doc.track.attachment(complete=doc.complete)
        if follow.quote_reply:
            if attachment:
                scope = (
                    ("整集转写" if doc.material == "transcript" else "完整字幕轨")
                    if doc.complete
                    else "本段转写"
                )
                follow.quote_reply += f"\n\n展开资料可保存{scope}。"
                if doc.material == "transcript" and "本次转写到第" in doc.gap:
                    follow.quote_reply += "可回复“继续转写”或“完整转写”。"
            else:
                follow.quote_reply += "\n\n字幕超出本轮附件上限，目前仅可保存展示的片段。"
        return attachment

    def _offer_repositories(self, query: str, urls: list[str]) -> None:
        """Rank the actual repository path, not title/snippet mentions or popularity."""
        term = query.strip().casefold()
        if not GITHUB_REPOSITORY_TERM.fullmatch(term):
            term = ""
        paths = {url: match[1].casefold() for url in urls if (match := _REPOSITORY.fullmatch(url))}
        exact = {url for url, path in paths.items() if term in (path, path.split("/")[1])}
        ordered = sorted(dict.fromkeys(urls), key=lambda u: u not in exact)
        if len(exact) == 1 and self._focus_repo:
            # Retain the initial sibling read; do not exhaust the continuation
            # budget on it when the named repository itself is available.
            self._repo_background.update(dict.fromkeys(paths.keys() - exact, ordered[0]))
        if (
            not self._repo_spare_used
            and not self._repo_spare
            and len(ordered) >= 3
            and all(u in paths for u in ordered[:3])
        ):
            self._repo_spare = (term, ordered[:3])
        for url in ordered:
            self.channels.offer("github", {"url": url})

    def _next_repository(self) -> dict[str, Any] | None:
        """After ordinary reads, at most one replacement within the shared budget."""
        if not self._repo_spare:
            return None
        term, hits = self._repo_spare
        self._repo_spare = None
        self._repo_spare_used = True
        docs = [self.materials.get((u, False)) for u in hits[:2]]
        missing = any(not doc or not doc.primary for doc in docs)
        # A literal miss is only a signal to inspect an existing hit, not
        # proof of irrelevance or permission to send another query.
        no_signal = term and not any(
            doc and (term in urlsplit(doc.url).path.casefold() or term in doc.excerpt.casefold())
            for doc in docs
        )
        spare = {"url": hits[2]}
        if (
            not (missing or no_signal)
            or "github" in self.channels.read_stopped
            or self._read_key(spare) in self.attempted
            or not self.sources.permits("read_content", spare)
        ):
            return None
        self.channels.offer("github", spare)
        return self.channels.take()

    def _extend(self, name: str, args: dict[str, Any], page: dict[str, Any]) -> None:
        # Reuse only a public search term, never a local query or raw conversation.
        if name == "search_platform_content" and args.get("query"):
            if (
                self._broaden
                and not self.platforms
                and self.sources.permits("search_web", {})
                and "search_web" in self.registry
                and "网页" not in self.searched
            ):
                self.followups.pending.append(("search_web", {"query": args["query"], "limit": 3}))
            for platform in self.platforms:
                if platform not in self.searched and not any(
                    n == name and a.get("platform") == platform for n, a in self.followups.pending
                ):
                    self.followups.pending.append(
                        (name, {"query": args["query"], "platform": platform})
                    )
        rows = page.get("items", page.get("results"))
        if not isinstance(rows, list) or self.followups.open_each or self.followups.open_first:
            return
        source = channel(name, args)
        repositories: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if name == "search_local_content" and row.get("item_key"):
                read = {"item_key": row["item_key"], "scope": page.get("scope", "collected")}
            elif name != "search_local_content" and row.get("url"):
                read = {"url": row["url"]}
            else:
                continue
            if self._read_key(read) not in self.attempted and self.sources.permits(
                "read_content", read
            ):
                if source == "github" and name == "search_platform_content":
                    if isinstance(read["url"], str):
                        repositories.append(read["url"])
                else:
                    self.channels.offer(source, read)
        if repositories:
            self._offer_repositories(str(args.get("query", "")), repositories)

    @property
    def can_salvage(self) -> bool:
        return self.guarded and bool(self.materials or self.searched or self.channels.read_failures)

    def initial_answer(self) -> str:
        return self._single_stop

    def early_answer(self) -> str:
        if p := self.purchase:
            if p.confirmed and not p.needs_comparison:
                return self.partial()
            if p.stalled and not p.pending:
                return self.partial()
            return ""
        if reply := self._single_stop or self.followups.quote_reply:
            return reply
        if (
            self._literal_initial
            and not self._single_query
            and not self._literal_hits
            and self._literal_platforms
            and self._literal_platforms <= self._literal_outcomes.keys()
        ):
            captions = {"github": "GitHub", "v2ex": "V2EX"}
            return "仅按指定平台和原词查询：\n" + "\n".join(
                f"- {captions.get(p, p)}：{description}。"
                for p, description in self._literal_outcomes.items()
            )
        if not self._authored_example:
            return ""
        originals = [doc for doc in self._originals() if not doc.local]
        if len(originals) != 1:
            return ""
        original = originals[0]
        if (
            original.kind not in {"body", "readme", "web_text"}
            or original.offset
            or original.url not in self._required_links | {self._single_candidate}
            or re.search(r"[\s<>()[\]`\\]", original.url)
        ):
            return ""
        example = explicit_use_case_example(original.excerpt, truncated=original.more)
        if not example:
            return ""
        quote = re.sub(r"([\\\[\]*_|])", r"\\\1", example)
        return f"作者明确列出的一个使用场景：\n\n> {quote}\n\n[查看原文]({original.url})"

    def _snapshot_notes(self) -> dict[str, str]:
        # Local and public copies of one URL may be compared as snapshots,
        # but must never count as two independent public sources.
        notes = {}
        for doc in self.materials.values():
            if not doc.local or not doc.primary:
                continue
            live = self.materials.get((doc.url, False))
            if live is None or not live.primary or doc.offset != live.offset:
                continue
            size = min(len(doc.excerpt), len(live.excerpt))
            if doc.excerpt[:size] == live.excerpt[:size]:
                comparison = (
                    f"本地与在线材料从第 {doc.offset + 1} 个字符起，"
                    f"已核对的 {size} 个字符一致。未比较其余部分。"
                )
            else:
                comparison = "本地与在线读取的片段有差异，排版或提取方式也可能影响结果。"
            notes[doc.url] = f"[同一条资料]({doc.url})的" + comparison
        return notes

    def _originals(self) -> list[Material]:
        """One evidence policy for the summary, repair prompt and final gate."""
        return [
            doc
            for doc in self.materials.values()
            if doc.primary
            and not (doc.local and (self.multiple or doc.url in self._required_links))
        ]

    def _missing_thresholds(self) -> set[str]:
        """Require the observed operator and unit, not an unrelated matching number."""
        if not self._thresholds:
            return set()
        found = {
            (op, value, unit)
            for doc in self._originals()
            if not doc.local and doc.url in self._required_links
            for op, value, unit in conditions(doc.excerpt)
        }
        return {
            value
            for op, value, unit in self._thresholds
            if (op, value, unit) not in found
            and (unit or not any(o == op and v == value for o, v, _ in found))
        }

    def _gap(self, *, include_notes: bool = True) -> str:
        originals = self._originals()
        sources = {doc.source for doc in originals}
        urls = {doc.url for doc in originals}
        gaps = []
        if unread := self._required_links - urls:
            gaps.append(f"还有 {len(unread)} 份指定原文未读到")
        elif len(urls) < self._minimum and (self.multiple or not self._snapshot_notes()):
            gaps.append(
                "还未读到可核验的原文" if self._minimum == 1 else "还缺少可相互核对的两份原文"
            )
        elif self.multiple and len(sources) < 2:
            gaps.append("原文只来自一个来源，尚未完成跨平台核对")
        missing = [p for p in self.platforms if p not in sources and self.channels.needs_read(p)]
        if missing:
            gaps.append("未读到这些平台的原文：" + "、".join(missing))
        if absent := self._missing_thresholds():
            gaps.append(
                "已读片段中未找到对应的数值条件，无法核实：" + "、".join(sorted(absent)[:8])
            )
        if include_notes and (partial := sum(doc.more for doc in originals)):
            gaps.append(f"有 {partial} 份原文未读完，以上仅依据已读片段")
        if include_notes and self.sources.excluded:
            gaps.append(
                "已排除 " + "、".join(sorted(self.sources.excluded)) + "，未使用通用网页搜索"
            )
        if include_notes and (notes := self.channels.notes()):
            gaps.append("检索范围与限制：" + notes)
        return "。".join(gaps) + ("。" if gaps else "")

    def partial(self, *, synthesis_failed: bool = False, explanation: str = "") -> str:
        if self.purchase:
            answer = self.purchase.partial()
            if restrictions := self.channels.notes():
                answer += "\n\n检索范围与限制：" + restrictions + "。"
            return answer
        if report := self.screening.report():
            note = (
                "未取得足以核验内容比较的原文，以下只列可核验的互动数据。\n\n"
                if self.screening_comparison
                else ""
            )
            return note + report + "\n\n资料范围：" + self._gap()
        if (
            self.screening.active
            and not self.screening_comparison
            and self.searched
            and not self.materials
            and (restriction := self.channels.notes())
        ):
            return "本轮未取得可展示的检索结果。\n\n检索范围与限制：" + restriction + "。"
        notes = self._snapshot_notes()
        default = "本轮未能完成原文核对。" if self._minimum == 1 else "本轮未能完成可靠对比。"
        lines = [*notes.values()] if notes else [explanation or default]
        lines.append(self._gap())
        quoted: set[str] = set()
        for doc in list(self.materials.values())[: max(8, len(self.platforms) + 2)]:
            if doc.url in notes:
                continue
            kind = (
                ("本地历史正文，未在线核实" if doc.local else "已读原文")
                if doc.primary
                else {
                    "title": "仅标题",
                    "description": "仅历史简介，未在线核实" if doc.local else "仅简介",
                    "metadata": "仅元数据",
                    "catalog": "条目与分集资料",
                    "transcript": "本机语音转写，可能有误",
                    "excerpt": "仅平台片段",
                    "snapshot": "历史收录，未在线核实",
                    "search_preview": "仅搜索摘要",
                }.get(doc.kind, "未核实正文")
            )
            title = re.sub(r"[\[\]\r\n]", "", doc.title[:100])
            lines.append(f"- [{title}]({doc.url})（{doc.source}，{kind}）")
            if notes:
                continue
            if (
                synthesis_failed
                and self._thresholds
                and doc.url in self._required_links
                and (matched := self._thresholds & conditions(doc.excerpt))
            ):
                for line in doc.threshold_quotes({value for _, value, _ in matched}, quoted):
                    lines.append(f"  > 原文摘录（仅数值匹配）：`{line}`")
            elif preview := doc.preview():
                lines.append(f"  > {preview}")
        if self._required_links:
            originals = {doc.url for doc in self._originals()}
            failures = {url: reason for (_, url), reason in self.channels.read_failures.items()}
            for i, url in enumerate(self.sources.urls, start=1):
                if i > 6:
                    break
                if url not in self._required_links or url in originals:
                    continue
                reason = failures.get(url, "未取得可核验的正文")
                lines.append(f"第 {i} 个指定链接：{reason}。")
        return "\n".join(filter(None, lines))

    def citation_guide(self) -> str:
        """Resurface eligible URLs after a long tool trace without copying page instructions."""
        docs = self._originals()
        required = self._required_links | (
            {self._single_candidate} if self._single_candidate else set()
        )
        fixed = bool(self.synthesis_only and required)
        if fixed:
            docs = [doc for doc in docs if not doc.local and doc.url in required]
        # Lead with one source each so a long same-site result set cannot crowd out the rest.
        first: dict[str, Material] = {}
        for doc in docs:
            first.setdefault(doc.source, doc)
        docs.sort(key=lambda doc: first[doc.source] is not doc)
        lines: list[str] = []
        for doc in docs:
            if len(lines) >= 12:
                break
            if len(doc.url) > 400 or re.search(r"[\s\x00-\x1f<>]", doc.url):
                continue
            if fixed:
                # Copy only literal, safe Markdown targets, never page-provided labels.
                if not doc.url.isprintable() or re.search(r"[\\()\[\]`]", doc.url):
                    continue
                lines.append(f"- [来源 {len(lines) + 1}]({doc.url})")
            else:
                lines.append(f"- {doc.source} {doc.url}")
        if not lines:
            return ""
        if fixed:
            return (
                "\n请直接回答原问题。把以下每个 Markdown 引用原样复制至少一次，"
                "在普通正文中使用可点击链接，不要把引用放入代码块或行内代码。紧跟在对应原文支持的结论后。若该原文没有依据，说明缺口并标注对应引用。"
                "一行一个来源，区分版本、否定、操作对象和单位；有冲突则分列，勿合并为共识。"
                "链接仅作引用，不能代替正文证据，不要使用指定链接以外的地址。\n" + "\n".join(lines)
            )
        return (
            "\n已读正文链接如下。链接仅作引用，按原始内容判断相关性。不要引用未读或仅命中预览的地址。\n"
            + "\n".join(lines)
        )

    def screening_answer(self, *, include_comparison: bool = False) -> str:
        if self.screening_comparison and not include_comparison:
            return ""
        if not (report := self.screening.report()):
            return ""
        gap = self.channels.notes()
        return report + ("\n\n检索范围与限制：" + gap if gap else "")

    def finish(self, text: str) -> tuple[str, str]:
        """Return either a checked answer or a bounded request for additional work."""
        if p := self.purchase:
            if p.corrections < 2 and (not p.confirmed or p.needs_comparison):
                p.corrections += 1
                return "", ("请再找另一款可比较的候选。" if p.confirmed else "") + (
                    "请以完整型号查原厂规格、在售商品页及实测，打开实际原文，调用 "
                    "submit_purchase_choice 引用已读材料。"
                    "网页不可读时换一个允许的来源；遵守原问题的来源限制。"
                )
            return self.partial(), ""
        if report := self.screening_answer():
            return report, ""
        if self._missing_thresholds() and self.synthesis_only:
            return self.partial(), ""
        eligible = self._originals()
        originals = {doc.url for doc in eligible}
        required = self._required_links | (
            {self._single_candidate} if self._single_candidate else set()
        )
        if required:
            text = unwrap_guided_citations(text, originals & required)
        prose = without_markdown_code(text)
        cited = set(extract_urls(prose))
        known = {doc.url for doc in self.materials.values()}
        cited_sources = {doc.source for doc in eligible if doc.url in cited}
        snapshots = self._snapshot_notes()
        matched_pair = not self.multiple and bool(cited.intersection(snapshots))
        enough = (
            (len(originals & cited) >= self._minimum or matched_pair)
            and required <= (originals & cited)
            and not (cited - known)
            and (not self.multiple or len(cited_sources) >= 2)
        )
        gap = self._gap()
        if not self._repaired and (not enough or self._gap(include_notes=False)):
            self._repaired = True
            if self._single_candidate and self._single_candidate in originals:
                self.citation_only = True
                return "", (
                    "不要再检索。请用一条 Markdown 链接引用本轮已读取的这份原文，"
                    "并只回答这份原文支持的内容。" + self.citation_guide()
                )
            if self._required_links and self._required_links <= originals:
                self.citation_only = True
                return "", (
                    "已取得指定原文的可用片段，勿重新检索。请重新作答，逐项用 [来源](完整URL) "
                    "引用每份指定原文，不得漏引或使用其他地址。" + self.citation_guide()
                )
            return (
                "",
                gap
                + "请在指定范围内补读缺少的原文，再回答。登录受限、冷却或不支持的渠道无需重复访问。"
                "用 [来源](完整URL) 逐项引用相关原文。跨平台对比须选不同在线来源。"
                "其他来源无法核对的部分请直接说明。" + self.citation_guide(),
            )
        if not enough:
            explanation = ""
            if len(originals) >= self._minimum and (
                cited - known
                or len(originals & cited) < self._minimum
                or self._required_links - cited
            ):
                explanation = "\n综合回答的引用未通过核对，以上仅列出实际读取的材料。"
            return self.partial() + explanation, ""
        if required or self._requires_original:
            # Never use titles, the request, local snapshots or unread continuation bytes.
            passages = {
                doc.url: doc.excerpt
                for doc in eligible
                if not doc.local and (not required or doc.url in required)
            }
            if passages and (reason := claim_gap(prose, passages, self._direction)):
                return self.partial(explanation=reason), ""
        reply = text + ("\n\n资料范围：" + gap if gap else "") + self.followups.material_note(text)
        if report := self.screening_answer(include_comparison=True):
            reply += "\n\n" + report
        return reply, ""
