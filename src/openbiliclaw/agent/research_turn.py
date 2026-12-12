"""One research lifecycle shared by local, platform and web tools."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.platforms import infer_source_platform_from_url

from .purchase_research import INSTRUCTIONS, PurchaseResearch, purchase_request
from .research_followups import ResearchFollowups
from .research_scope import SourceScope, named_platforms, restrict_collection_tools, source_scope
from .tool_text import explicit_tool_requests
from .tools.product_offers import transaction_page
from .tools.registry import ToolRegistry, ToolResult
from .tools.web_reading import redirect_allowed

_SEARCH = {"search_local_content", "search_platform_content", "search_web"}
_READ = {"read_content", "read_webpage"}
_DEEP = re.compile(
    r"跨平台|多(?:个)?平台|全平台|多(?:个)?来源|深度(?:调研|研究|搜索)|交叉(?:验证|核对)"
    r"|deep research|cross.platform",
    re.I,
)
_COMPARE = re.compile(r"对比|比较|异同|差异|优缺点|compare|versus", re.I)
_GUIDE = """
这是一次资料研究。先识别问题和限定范围，分开查找不同来源，用 read_content 打开原文，
再按缺口补查或改关键词。用本地 item_key 读历史材料，公开网页只传 url。优先覆盖用户点名的来源。
最后先回答用户想做的判断，说明理由、关键分歧和适用条件。每个关键判断紧跟本轮已读原文的
Markdown 链接，使用工具返回的完整 URL。只读到简介或检索摘要时要说明，不能当作原文。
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

    @property
    def primary(self) -> bool:
        return self.kind in {"subtitles", "body", "readme", "web_text"}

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
        if not (_SEARCH | _READ).intersection(registry.names):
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
            if self.sources.restricted:
                self.instructions += "\n只能用指定的来源，禁止全网搜索或引用其他来源。"
        self.registry = registry
        self.followups = ResearchFollowups(
            request, self.sources.local, set(registry.names), reference_url
        )
        self.multiple = bool(_DEEP.search(request))
        self.platforms = self.sources.platforms or named_platforms(request)
        if self.purchase and self.multiple and self.followups.may_read:
            platform_tool = registry.get("search_platform_content")
            available = platform_tool.source_platforms if platform_tool else ()
            selected = self.platforms or ("bilibili", "zhihu", "v2ex", "youtube")
            self.purchase.start(request, [p for p in selected if p in available])
        urls = self.sources.urls or tuple(extract_urls(request))
        self.research = bool(
            not self.purchase
            and self.followups.may_read
            and not self.followups.verbatim
            and not self.followups.enumerate
            and (
                self.multiple
                or (
                    _COMPARE.search(request)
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
        self.materials: dict[tuple[str, bool], Material] = {}
        self.attempted: set[tuple[str, str, int]] = set()
        self.searched: set[str] = set()
        self.failures: set[str] = set()
        self._auto_reads = 0
        self._retries: set[str] = set()
        self._repaired = False
        if self.research:
            self.instructions += _GUIDE
            if not urls and not reference_url:
                self._explicit_search(request)
            if not self.sources.local:
                for url in urls[:6]:
                    self.followups.pending.append(("read_content", {"url": url}))

    def _explicit_search(self, request: str) -> None:
        """Run an explicitly quoted query against its named sources, even if one fails."""
        terms = re.findall(
            r"(?:搜索|搜一下|检索|关键词|search for)\s*[：:]?\s*[「“\"]([^」”\"\n]{1,120})[」”\"]",
            request,
            re.I,
        )
        if len(terms) != 1 or re.search(
            r"(?:不要|禁止|别|不用|无需)(?:再)?(?:搜|查|检索)", request
        ):
            return
        query = terms[0].strip()
        if not query:
            return
        # Only reuse a literal keyword chosen for this request. Never take text from
        # a local document, a note, an earlier query or an untrusted tool result.
        if "search_local_content" in self.registry and (
            self.sources.local or re.search(r"本地|历史资料|已收录", request)
        ):
            self.followups.pending.append(("search_local_content", {"query": query, "limit": 3}))
        if "search_platform_content" in self.registry:
            for platform in self.platforms[:4]:
                self.followups.pending.append(
                    ("search_platform_content", {"query": query, "platform": platform, "limit": 3})
                )
        if "search_web" in self.registry and re.search(
            r"公开网页|全网|网页搜索|open web", request, re.I
        ):
            self.followups.pending.append(("search_web", {"query": query, "limit": 3}))

    @property
    def guarded(self) -> bool:
        return self.research or self.purchase is not None

    def schemas(self, schemas: list[dict[str, Any]], required: set[str]) -> list[dict[str, Any]]:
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

    def next_action(self) -> Action | None:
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
        return self.purchase.next_action() if self.purchase else None

    async def dispatch(self, name: str, args: dict[str, Any]) -> ToolResult:
        if not self.sources.permits(name, args):
            return ToolResult(
                ok=False, content="本轮限定了资料来源，此请求未执行。", error="source_scope"
            )
        if not self.sources.restricted or self.sources.local:
            return await self.registry.dispatch(name, args)
        token = redirect_allowed.set(self.sources.allows_url)
        try:
            return await self.registry.dispatch(name, args)
        finally:
            redirect_allowed.reset(token)

    def observe(self, name: str, args: dict[str, Any], result: ToolResult) -> list[str] | None:
        """Advance the plan using only the actual result, before display truncation."""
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
            and f.verbatim
            and f.reference_url
            and name == "read_content"
            and args.get("url") == f.reference_url
        ):
            f.quote_reply = f"未能读取这条引用的原文，无法逐字核对。[原链接]({f.reference_url})"
        titles = f.observe(name, args, result.content) if result.ok else None
        if not self.guarded or name not in _SEARCH | _READ:
            return titles
        source = str(
            args.get("platform")
            or {"search_web": "网页", "search_local_content": "本地"}.get(name, "原文")
        )
        if name in _SEARCH:
            self.searched.add(source)
        if not result.ok:
            self.failures.add(source)
            return titles
        try:
            page = json.loads(result.content)
        except ValueError:
            return titles
        if not isinstance(page, dict):
            return titles
        if name in _READ:
            url = str(page.get("url") or args.get("url") or "")
            if url.startswith(("https://", "http://")) and str(page.get("content") or "").strip():
                local = bool(page.get("item_key") or self.sources.local)
                kind = str(page.get("material") or ("web_text" if name == "read_webpage" else ""))
                doc = Material(
                    url,
                    str(page.get("title") or url),
                    kind,
                    local,
                    str(page["content"]),
                    int(args.get("offset") or 0),
                )
                key = (url, local)
                prior = self.materials.get(key)
                if not prior or (doc.primary and (not prior.primary or doc.offset < prior.offset)):
                    self.materials[key] = doc
            return titles
        if self.research:
            self._extend(name, args, page)
        return titles

    def _extend(self, name: str, args: dict[str, Any], page: dict[str, Any]) -> None:
        # Reuse only a public search term, never a local query or raw conversation.
        if name == "search_platform_content" and args.get("query"):
            if (
                self.multiple
                and not self.platforms
                and not self.sources.restricted
                and "search_web" in self.registry
                and "网页" not in self.searched
            ):
                self.followups.pending.append(("search_web", {"query": args["query"], "limit": 3}))
            for platform in self.platforms[:4]:
                if platform not in self.searched:
                    self.followups.pending.append(
                        (name, {"query": args["query"], "platform": platform})
                    )
        rows = page.get("items", page.get("results"))
        if not isinstance(rows, list) or self.followups.open_each or self.followups.open_first:
            return
        for row in rows[:2]:
            if not isinstance(row, dict) or self._auto_reads >= 6:
                break
            if name == "search_local_content" and row.get("item_key"):
                read = {"item_key": row["item_key"], "scope": page.get("scope", "collected")}
            elif name != "search_local_content" and row.get("url"):
                read = {"url": row["url"]}
            else:
                continue
            if self._read_key(read) not in self.attempted and self.sources.permits(
                "read_content", read
            ):
                self.followups.pending.append(("read_content", read))
                self._auto_reads += 1

    @property
    def can_salvage(self) -> bool:
        return self.guarded and bool(self.materials or self.searched or self.failures)

    def early_answer(self) -> str:
        if p := self.purchase:
            if p.confirmed and not p.needs_comparison:
                return self.partial()
            if p.stalled and not p.pending:
                return self.partial()
            return ""
        return self.followups.quote_reply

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

    def _gap(self) -> str:
        originals = [doc for doc in self.materials.values() if doc.primary]
        sources = {doc.source for doc in originals}
        gaps = []
        if len({doc.url for doc in originals}) < 2 and (
            self.multiple or not self._snapshot_notes()
        ):
            gaps.append("还缺少可相互核对的两份原文")
        elif self.multiple and len(sources) < 2:
            gaps.append("原文只来自一个来源，尚未完成跨平台核对")
        missing = [p for p in self.platforms if p not in sources]
        if missing:
            gaps.append("未读到这些平台的原文：" + "、".join(missing))
        if self.failures:
            gaps.append("有请求未成功：" + "、".join(sorted(self.failures)))
        return "。".join(gaps) + ("。" if gaps else "")

    def partial(self) -> str:
        if self.purchase:
            answer = self.purchase.partial()
            if self.failures and "访问未取得材料的来源" not in answer:
                answer += "\n\n有请求未成功：" + "、".join(sorted(self.failures)) + "。"
            return answer
        notes = self._snapshot_notes()
        lines = [*notes.values()] if notes else ["本轮未能完成可靠对比。"]
        lines.append(self._gap())
        for doc in list(self.materials.values())[:8]:
            if doc.url in notes:
                continue
            kind = "已读原文" if doc.primary else "仅标题、简介或元数据"
            title = re.sub(r"[\[\]\r\n]", "", doc.title[:100])
            lines.append(f"- [{title}]({doc.url})（{doc.source}，{kind}）")
        return "\n".join(filter(None, lines))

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
        originals = {doc.url for doc in self.materials.values() if doc.primary}
        cited = set(extract_urls(text))
        known = {doc.url for doc in self.materials.values()}
        cited_sources = {
            doc.source for doc in self.materials.values() if doc.primary and doc.url in cited
        }
        snapshots = self._snapshot_notes()
        matched_pair = not self.multiple and bool(cited.intersection(snapshots))
        enough = (
            (len(originals & cited) >= 2 or matched_pair)
            and not (cited - known)
            and (not self.multiple or len(cited_sources) >= 2)
        )
        gap = self._gap()
        if not self._repaired and (not enough or gap):
            self._repaired = True
            return (
                "",
                gap + "请在指定范围内补读缺少的原文，再回答。"
                "至少引用两份实际读过的原文完整 URL，不能引用未读链接。",
            )
        if not enough:
            return self.partial(), ""
        return text + ("\n\n资料范围：" + gap if gap else "") + self.followups.material_note(
            text
        ), ""
