"""Keep purchase advice tied to a specific product and sources actually opened in this turn."""

from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

from openbiliclaw.sources.link_ingest import extract_urls

from .research_scope import SourceScope, source_scope
from .tools.product_offers import store_search_site, transaction_page
from .tools.registry import Tool

_BUY = re.compile(
    r"(?:想|要|打算|准备|应该|值得|推荐|建议|现在|预算|能|该)\s*(?:入手|[购購]?买)|"
    r"买(?:一[台个部款]|哪款|哪个|什么)|哪[一款个]+.{0,10}(?:值得买|买得到|买到|入手)|"
    r"选购|求购|购买建议|到手价|"
    r"\b(?:should I buy|looking to buy|want to buy|which .{1,45} to buy)\b",
    re.I,
)
_BUDGET_BUY = re.compile(
    r"(?:预算|价位|元以内|budget).{0,60}(?:推荐|选哪|哪款|recommend)|(?:推荐|选哪|哪款).{0,60}(?:预算|价位|元以内)",
    re.I | re.S,
)
_FOLLOW = re.compile(
    r"刚才|那款|这[款些几]|其中|上面|首选|第一款|第二款|多少钱|那(?:价格|预算)|办公为主|"
    r"核[实对].{0,10}价格|which of|what about",
    re.I,
)
_NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
_AMOUNT = rf"{_NUMBER}\s*[万千kK]?"
_RANGE = re.compile(
    rf"(?P<low>{_AMOUNT})\s*(?:元|块|人民币)?\s*[-~～–—至到]\s*"
    rf"(?:[¥￥$€£]\s*)?(?P<high>{_AMOUNT})"
)
_CAP = re.compile(
    r"(?:预算(?:为|是|改成|改为|调整到)?|不超过|最多|up to|budget(?: of)?|under)"
    rf"\s*(?:人民币|[¥￥$€£])?\s*({_AMOUNT})|({_AMOUNT})\s*(?:元|块)以内",
    re.I,
)
_MONEY = re.compile(r"预算|价位|价格|人民币|[元块¥￥$€£]|USD|CNY|budget|dollars?", re.I)


def _amount(raw: str) -> Decimal:
    value = raw.replace(",", "").strip()
    scale = {"k": 1000, "千": 1000, "万": 10000}.get(value[-1].lower(), 1)
    return Decimal(value[:-1].strip() if scale != 1 else value) * scale


INSTRUCTIONS = (
    "本次是购买决策。先用用户授权的来源找候选，按完整型号分别核对。"
    "在允许公开搜索时，用 search_web 分开找厂商规格、独立实测、当地在售商品页，"
    "用 read_content 打开；搜索预览只用于发现。卖家价格不可读时补查厂商直营商城。"
    "用户没指定型号时，优先查询有标价的厂商直营商品页，至少比较两款，分别提交，明确差异。"
    "不得拼接不同后缀、套装或地区型号。讨论或发布时的价格不能证明现价。"
    "用 submit_purchase_choice 提交具体型号和从原文逐字摘录的规格、实测依据，"
    "每次至少一项有依据即可提交候选。找到同一型号的在售报价则填写其页面 URL。"
    "最后缺价时给有原文的条件性结论，说明缺口。只查询当前问题的公开商品关键词。"
)


def purchase_request(request: str, prior_user: str = "") -> str:
    """Return the buying context for direct requests and immediate purchase follow-ups."""
    if re.search(r"帮我(?:记住|保存|收藏|订阅)|并(?:添加|保存|收藏|订阅)|记下来", request):
        return ""
    if re.search(
        r"不想买|不打算买|假如你是|翻译(?:这|下)|怎么买票|怎么下单|"
        r"(?:推荐|找|搜).{0,8}(?:几篇|几条|几部|几个).{0,8}(?:文章|评测|教程|视频)",
        request,
    ):
        return ""
    previous_buy = bool(_BUY.search(prior_user) or _BUDGET_BUY.search(prior_user))
    if previous_buy and _FOLLOW.search(request):
        return prior_user + "\n" + request
    if _BUY.search(request) or _BUDGET_BUY.search(request):
        return request
    return ""


def _identity(text: str, model: str, *, brand_context: str = "") -> bool:
    # A brand can appear after the SKU on its Chinese product page. Retain the
    # complete variant suffix and require a named brand to appear in the source.
    expanded = re.fullmatch(r"([\w ]{3,40}) [–—] (.+?) \(Version (\d+)\)", model, re.I)
    if (
        expanded
        and not re.search(r"\b(?:pro|max|plus|ultra|v\d+)\b", expanded[2], re.I)
        and _identity(text, f"{expanded[1]} V{expanded[3]}", brand_context=brand_context)
    ):
        return True
    version = re.fullmatch(r"(.+?)\s+(?:v|version\s*)(\d+)", model.strip(), re.I)
    if version and len(text) < 250:
        base, number = version.groups()
        if re.search(rf"\b{re.escape(base)}\b.{{0,85}}?\b(?:v|version\s*){number}\b", text, re.I):
            editions = re.findall(
                r"\b(?:pro|max|mini(?=\s+v)|ultra|plus|v\d+|version\s*\d+)\b", text, re.I
            )
            if len(editions) == 1:
                return True
    words = model.strip().split()
    for i, word in enumerate(words):
        if i and not (re.search(r"[A-Za-z]", word) and re.search(r"\d", word)):
            continue
        if i and any(re.search(r"\d", brand) for brand in words[:i]):
            break
        if i and not any(
            brand.casefold() in (text + " " + brand_context).casefold() for brand in words[:i]
        ):
            continue
        token = r"\s*".join(re.escape(w) for w in words[i:])
        if re.search(
            rf"(?<![\w/-]){token}(?![a-z0-9]|[./-][a-z0-9]|\s+(?:pro|max|mini|plus|ultra)\b"
            r"|[ -]?(?:护瞳|升级|青春|增强|标准|专业)版)",
            text,
            re.I | re.ASCII,
        ):
            return True
    return False


def _site(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower().split(".")
    count = (
        3 if len(host) > 2 and ".".join(host[-2:]) in {"com.cn", "co.uk", "co.jp", "com.au"} else 2
    )
    return ".".join(host[-count:])


@dataclass(frozen=True)
class Candidate:
    """A snapshot backed by validated material for a single product variant."""

    model: str
    evidence: str
    missing: str
    verified: str = ""


class PurchaseResearch:
    """Per-turn search, read, and quote evidence. Store only actual tool returns."""

    def __init__(self, request: str, names: set[str], scope: SourceScope | None = None) -> None:
        self.pending: deque[tuple[str, dict[str, Any]]] = deque()
        self.pages: dict[str, list[dict[str, Any]]] = {}
        self._opened: set[str] = set()
        self._scheduled: set[str] = set()
        self._html_alternatives: set[str] = set()
        self.failed: set[str] = set()
        self.web_queries = 0
        self._queries: set[str] = set()
        self._discovery_search_queued = False
        self.searches = 0
        self.corrections = 0
        self.scope = scope or source_scope(request)
        self.web_allowed = "search_web" in names and self.scope.permits("search_web", {})
        if not self.scope.local and (
            self.scope.urls
            or re.search(r"打开|阅读|核对|参考|\b(?:open|read|verify)\b", request, re.I)
        ):
            for link in extract_urls(request)[:4]:
                if self.scope.allows_url(link):
                    self._scheduled.add(link)
                    self.pending.append(("read_content", {"url": link, "chars": 2800}))
        self.candidate = ""
        self.model = ""
        self.missing = "同款规格、独立实测和预算内在售价"
        self._probed: set[str] = set()
        self._citations: dict[str, dict[str, tuple[str, str]]] = {}
        self._power_requested = bool(
            re.search(r"供电|充电|续航|电源|USB|power|charg", request, re.I)
        )
        self._submissions: dict[tuple[str, int], int] = {}
        self.stalled = False
        self.confirmed = ""
        self._candidates: dict[str, Candidate] = {}
        self._compare = bool(
            re.search(r"推荐哪|推荐一|哪[款个]|对比|比较|挑选|which|compare", request, re.I)
        )
        self._review_probes: set[str] = set()
        self._catalog_reads = 0
        self._store_searches: set[str] = set()
        self._subject = ""
        self._backup_platforms: deque[str] = deque()
        self._office_display = bool(
            re.search("显示器", request) and re.search("办公|表格|文档|编程|写代码", request)
        )
        self.minimum, self.maximum = Decimal(0), Decimal("Infinity")
        self.currency = next(
            (
                code
                for pat, code in [
                    (r"美元|USD|\$", "USD"),
                    (r"欧元|EUR|€", "EUR"),
                    (r"英镑|GBP|£", "GBP"),
                    (r"人民币|中国大陆|[元块￥¥]|CNY", "CNY"),
                ]
                if re.search(pat, request, re.I)
            ),
            "",
        )
        self.budget_known = True
        # Bind numbers to budget/currency, so a size or refresh-rate range cannot set a price.
        words = dict(zip("一二三四五六七八九两", "1234567892", strict=True))
        for line in request.splitlines():
            if not _MONEY.search(line):
                continue
            normalized = re.sub(r"[一二三四五六七八九两](?=[千万元])", lambda m: words[m[0]], line)
            for match in _RANGE.finditer(normalized):
                before, after = (
                    normalized[max(0, match.start() - 12) : match.start()],
                    normalized[match.end() :],
                )
                if _MONEY.search(before) or re.match(
                    r"\s*(?:元|块|美元|人民币|dollars?)", after, re.I
                ):
                    low, high = match["low"].strip(), match["high"].strip()
                    if high[-1] in "千kK万" and low.isdigit() and _amount(low) < 100:
                        low += high[-1]
                    self.minimum, self.maximum = _amount(low), _amount(high)
                    self.budget_known = True
                    break
            else:
                if cap := _CAP.search(normalized):
                    self.minimum, self.maximum = Decimal(0), _amount(cap[1] or cap[2])
                    self.budget_known = True
                elif re.search(r"预算|价位|budget", line, re.I) and not re.search(
                    r"(?:原来|先前|刚才|上述|之前|前面|原有|同样|相同)(?:的)?预算|same budget",
                    line,
                    re.I,
                ):
                    self.budget_known = False

    def start(self, request: str, platforms: list[str], *, explicit: bool = False) -> None:
        """Start bounded buying tasks with only the public product noun and price range."""
        if (
            (not self.web_allowed and not (explicit and self.scope.platforms))
            or re.search(r"不要搜|不要查|别搜|别查|禁止搜|无需搜", request)
            or not self.budget_known
            or not self.maximum.is_finite()
            or extract_urls(request)
        ):
            return
        # No raw user sentence, notes, URL parameters or prior history in scheduled searches.
        match = re.search(
            r"买(?:一[台个款部双套副])?([\u4e00-\u9fff]{2,8}?)(?:的话)?(?=[，。！？、,\s]|$)",
            request,
        )
        if not match or self.currency != "CNY":
            return
        self._subject = match[1]
        if re.search(r"我的|我们|公司|联系|地址|号码|账号|订单|(?:预算|价格|价位)", self._subject):
            self._subject = ""
            return
        if not explicit:
            self._backup_platforms.extend(platforms[2:4])
        for platform in platforms if explicit else platforms[:2]:
            if not self.scope.permits("search_platform_content", {"platform": platform}):
                continue
            self.pending.append(
                (
                    "search_platform_content",
                    {"query": self._subject + " 评测", "platform": platform, "limit": 3},
                )
            )
        if not self.web_allowed:
            return
        self._discovery_search_queued = True
        self.pending.append(
            (
                "search_web",
                {
                    "query": f"{self._subject} {self.minimum}-{self.maximum}元 "
                    "价格 官网商城 加入购物车",
                    "limit": 5,
                },
            )
        )

    def _replace_unavailable_platform(self) -> None:
        if self._backup_platforms:
            self.pending.appendleft(
                (
                    "search_platform_content",
                    {
                        "platform": self._backup_platforms.popleft(),
                        "query": self._subject + " 评测",
                        "limit": 3,
                    },
                )
            )

    def _catalog(self, data: dict[str, Any]) -> None:
        """Only follow a bounded selection of public, same-origin catalogue links."""
        for link in data.get("product_links", []):
            if self._catalog_reads >= 3 or len(self._scheduled) >= 12:
                break
            if link not in self._opened | self._scheduled and transaction_page(link):
                self._catalog_reads += 1
                self._scheduled.add(link)
                self.pending.append(("read_content", {"url": link, "chars": 2800}))

    def permits(self, name: str, args: dict[str, Any]) -> bool:
        """Respect explicit platform/link restrictions before dispatching a model call."""
        return self.scope.permits(name, args)

    def tool(self) -> Tool:
        fields = {
            "model": "单一完整商品型号，保留后缀",
            "spec_url": "已打开的规格页 URL",
            "spec_quote": "原文逐字摘录的一项规格",
            "review_url": "已打开的独立实测页 URL",
            "review_quote": "逐字摘录对用户所述用途有影响的一项实测体验或取舍",
            "offer_url": "已打开且返回同款在售 offers 的商品页 URL",
        }
        return Tool(
            "submit_purchase_choice",
            "按本轮已读原文核对候选；可先交已核对的部分，再补独立资料和现价。",
            self.submit,
            {
                "type": "object",
                "properties": {k: {"type": "string", "description": v} for k, v in fields.items()},
                "required": ["model"],
                "additionalProperties": False,
            },
        )

    def observe(self, name: str, args: dict[str, Any], result: str, ok: bool) -> None:
        if name not in {"read_content", "read_webpage", "search_web", "search_platform_content"}:
            return
        reading = name in {"read_content", "read_webpage"}
        url = str(args.get("url", ""))
        if reading:
            self._opened.add(url)
        else:
            self.searches += 1
            query = str(args.get("query", "")).strip()
            if name == "search_web":
                self.web_queries += 1
                self._queries.add(query.casefold())
            elif (
                self.web_allowed
                and query
                and not self.web_queries
                and not self._discovery_search_queued
            ):
                # The planner already chose these public search terms. Reuse the subject,
                # not the raw message or private conversation context, for open-web discovery.
                self.pending.append(("search_web", {"query": query, "limit": 4}))
                self._discovery_search_queued = True
        if not ok:
            if name == "search_platform_content":
                self._replace_unavailable_platform()
            try:
                host = urlsplit(url).hostname if url.startswith(("https://", "http://")) else None
            except ValueError:
                host = None
            if (
                reading
                and host
                and self.web_allowed
                and self.model
                and (".pdf" in url.lower() or "pdfexport" in url.lower())
                and host not in self._html_alternatives
                and len(self._html_alternatives) < 2
            ):
                self._html_alternatives.add(host)
                self.pending.append(
                    (
                        "search_web",
                        {
                            "query": f"site:{_site(url)} {self.model} 产品规格 -filetype:pdf",
                            "limit": 3,
                        },
                    )
                )
            self.failed.add(str(args.get("platform") or ("网页读取" if reading else "网页搜索")))
            return
        try:
            data = json.loads(result)
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        if reading:
            final_url = str(data.get("url") or "")
            if (
                final_url.startswith(("https://", "http://"))
                and data.get("content")
                and not data.get("item_key")
            ):
                passages = self.pages.setdefault(final_url, [])
                if data not in passages:
                    passages.append(data)
                    self.stalled = False
                self._opened.add(final_url)
                if self.web_allowed:
                    self._check_offers(data, final_url)
                    if not data.get("offers"):
                        self._catalog(data)
                if data.get("material") == "web_text" and len(self._probed) < 2 and self.searches:
                    # A price table's label is a lead, not a verified merchant quote.
                    self._price_table(data["content"])
            return
        if name == "search_web" and not self.web_allowed:
            return
        # Allocate reads across searches instead of exhausting the budget on one platform.
        batch = 2 if name == "search_web" else 1
        items = data.get("results", data.get("items"))
        if name == "search_platform_content" and not items:
            self._replace_unavailable_platform()
        if not isinstance(items, list):
            return
        if name == "search_web" and self._subject and not self._store_searches:
            # A search may only surface oversized category pages. Ask for actual product
            # pages from observed stores, including those whose categories could not open.
            for row in items:
                if not isinstance(row, dict) or transaction_page(str(row.get("url", ""))):
                    continue
                url = str(row.get("url", ""))
                host = store_search_site(url, self._subject)
                if not re.fullmatch(r"[a-z0-9./-]+", host) or host in self._store_searches:
                    continue
                if not re.search(
                    r"官网|官方|商城|商店|专卖|旗舰店|直营|/shop/", str(row.get("title", "")) + url
                ):
                    continue
                self._store_searches.add(host)
                self.pending.append(
                    (
                        "search_web",
                        {
                            "query": f"site:{host} {self._subject} "
                            f"{self.minimum}-{self.maximum}元 加入购物车 现价 ¥ 产品详情",
                            "limit": 4,
                        },
                    )
                )
                if len(self._store_searches) >= 2:
                    break
        if name == "search_web":
            items = sorted(
                (item for item in items if isinstance(item, dict)),
                key=lambda item: not transaction_page(str(item.get("url", ""))),
            )
        for item in items:
            link = item.get("url") if isinstance(item, dict) else None
            if (
                not isinstance(link, str)
                or link in self._scheduled
                or link in self._opened
                or not self.scope.allows_url(link)
            ):
                continue
            if not batch or len(self._scheduled) >= 14:
                break
            if len(self._scheduled) >= 10 and not (
                transaction_page(link)
                or any(sku in str(item).casefold() for sku in self._review_probes)
            ):
                continue
            self.pending.append(("read_content", {"url": link, "chars": 2800}))
            self._scheduled.add(link)
            batch -= 1

    def _price_table(self, content: str) -> None:
        """Read a possible SKU above a price. A measurement is not an identifier."""
        lines = content.splitlines()
        for i, entry in enumerate(lines):
            amount = re.match(rf"\s*[¥￥$€£]\s*({_NUMBER})", entry)
            if (
                not amount
                or self.budget_known
                and not self.minimum <= _amount(amount[1]) <= self.maximum
            ):
                continue
            for label in reversed(lines[max(0, i - 2) : i]):
                if not label or len(label) > 140 or re.match(r"\s*[¥￥$€£]", label):
                    break
                # Exclude 240Hz, 1ms, 4K and long spec lines. Keep variant suffixes.
                sku = re.search(
                    r"(?<![A-Za-z0-9./-])(?=[A-Za-z0-9/-]{3,}(?![A-Za-z0-9/-]))"
                    r"(?=[A-Za-z0-9/-]*\d)(?=[A-Za-z0-9/-]*[A-Za-z])"
                    r"[A-Za-z0-9]+(?:[-/][A-Za-z0-9]+)*(?![A-Za-z0-9./-])",
                    label,
                )
                if not sku or re.fullmatch(
                    r"\d+(?:Hz|ms|nit|inch|W|GB|TB|K|bit|mm|cm|P|R|x\d+)", sku[0], re.I
                ):
                    continue
                name = (
                    label.strip() if re.fullmatch(r"[\w .+/-]{4,40}", label, re.ASCII) else sku[0]
                )
                self._probe_model(name)
                break
            if len(self._probed) >= 2:
                return

    def _check_offers(self, data: dict[str, Any], url: str) -> None:
        # Prefer an in-budget, observed product identifier to a price-list lead.
        for offer in data.get("offers", []):
            if len(self._review_probes) >= 2 or not self._offer_note(offer, url)[1]:
                continue
            model = re.split(r"\s+[-–—]\s+", offer["product"])[-1].strip()
            if (
                not re.fullmatch(r"[\w .+/-]{4,65}", model)
                or not re.search(r"[A-Za-z]", model)
                or not re.search(r"\d", model)
            ):
                continue
            if model.casefold() not in self._review_probes:
                self._review_probes.add(model.casefold())
                self.pending.appendleft(
                    (
                        "search_web",
                        {"query": f"{model} independent review 测试 使用体验", "limit": 4},
                    )
                )

    def next_action(self) -> tuple[str, dict[str, Any]] | None:
        while self.pending:
            name, args = self.pending.popleft()
            if name == "search_web" and args["query"].casefold() in self._queries:
                continue
            if name != "read_content" or args["url"] not in self._opened:
                return name, args
        return None

    def _probe_model(self, model: str) -> None:
        # Only search identifiers supported by public source text, never the user's private context.
        if not re.fullmatch(r"[\w .+/-]{3,80}", model) or not re.search(r"[A-Za-z]", model):
            return
        match_page = next(
            (
                (url, p)
                for url, passages in self.pages.items()
                for p in passages
                if _identity(p.get("title", ""), model, brand_context=p["content"])
                or _identity(p["content"], model)
            ),
            None,
        )
        if match_page is None:
            return
        url, page = match_page
        if not self.candidate:
            self.model = model
            self.candidate = f"已在[原始资料]({url})找到候选 **{model}**。"
            sentences = re.split(r"(?<=[。！？])|\n+", page["content"])
            excerpt = next(
                (
                    s.strip()
                    for s in sentences
                    if _identity(s, model) and 12 <= len(s.strip()) <= 180
                ),
                "",
            )
            if excerpt:
                self.candidate += "\n\n原文摘录：“" + excerpt + "”"
        key = model.casefold()
        if (
            self.web_allowed
            and key not in self._probed | self._review_probes
            and len(self._probed) < 2
        ):
            self._probed.add(key)
            qualifiers = (
                (
                    "官网直营商城 京东 天猫 在售 商品详情 价格",
                    "厂商 官网 规格参数",
                    "独立实测 使用体验",
                )
                if self.currency == "CNY"
                else (
                    "buy current price retailer product page",
                    "manufacturer specifications",
                    "independent review",
                )
            )
            for qualifier in qualifiers:
                self.pending.append(("search_web", {"query": f"{model} {qualifier}", "limit": 3}))

    def _quote(self, url: str, quote: str, model: str, *, review: bool = False) -> str:
        # Providers often turn a table's line breaks into commas. Cite only fragments
        # found verbatim in the source, never the provider's rewritten paragraph.
        fragments = [quote] if 5 <= len(quote) <= 220 else []
        parts = re.split(r"[，。；;\n]+|(?<=[.!?])\s+", quote[:2000])
        # Long verbatim English paragraphs often end with the concrete observation.
        fragments += list(reversed(parts)) if len(quote) > 220 else parts
        for page in self.pages.get(url, []):
            if page.get("material", "web_text") not in {"web_text", "body", "subtitles", "readme"}:
                continue
            content, title = page["content"], page.get("title", "")
            single_title = _identity(title, model, brand_context=content) and not re.search(
                r"横评|对比|大盘点|\bvs\b|roundup", title, re.I
            )
            # Extractors often include the article headline as the first body line.
            # Its repetition cannot establish a measured result or specification.
            if title:
                content = "\n".join(line for line in content.splitlines() if line.strip() != title)
            matched = []
            for part in dict.fromkeys(f.strip() for f in fragments):
                if (
                    re.sub(r"[\W_]", "", part.casefold()) != re.sub(r"[\W_]", "", model.casefold())
                    and 5 <= len(part) <= 220
                    and part in content
                    and (single_title or _identity(part, model))
                ):
                    excerpt = part
                    if single_title and len(part) < 20:
                        # A short match such as “使用红蜘蛛校色仪” identifies a method.
                        # Keep the adjacent measured result in its original sentence.
                        sentence = next(
                            (
                                s.strip()
                                for s in re.split(r"(?<=[。！？])|\n+", content)
                                if part in s and len(s.strip()) <= 180
                            ),
                            part,
                        )
                        excerpt = sentence
                    if review and re.search(
                        r"most people (?:actually )?need|highly recommend|适合大多数人|值得入手",
                        excerpt,
                        re.I,
                    ):
                        # An editorial verdict can precede the actual observation in the
                        # same paragraph. Cite the observation if the article supplies it.
                        after = content.partition(part)[2].partition("\n")[0].lstrip(" 。.!?！？")
                        adjacent = re.split(r"(?<=[.!?。！？])\s*|\n", after, maxsplit=2)[:2]
                        observation = max(
                            (
                                line
                                for line in adjacent
                                if 8 <= len(line) <= 180
                                and re.search(
                                    r"USB|充电|充電|charg|测得|measur|port|text clarity|\d",
                                    line,
                                    re.I,
                                )
                            ),
                            key=lambda line: bool(re.search(r"charg|measur|充电|测得", line, re.I)),
                            default="",
                        )
                        if not single_title or not observation:
                            continue
                        excerpt = observation
                    if excerpt not in matched:
                        matched.append(excerpt)
                    if part == quote or len(quote) > 220 or len(matched) == 3:
                        break
            if matched:
                return "；".join("“" + part + "”" for part in matched)
        return ""

    def _product_spec(self, model: str, proposal: str) -> tuple[str, str]:
        # If a proposed spec was misquoted, a single-product seller page may already
        # contain the relevant datasheet row. Publish that exact row with its own URL.
        terms = set(re.findall(r"\d+(?:\.\d+)?[A-Za-z]{1,5}\b|\b[A-Z]{2,8}\b", proposal))
        best = (0, "", "")
        for url, pages in self.pages.items():
            for page in pages:
                if not any(_identity(o["product"], model) for o in page.get("offers", [])):
                    continue
                lines = page["content"].splitlines()
                for label, value in zip(lines, lines[1:], strict=False):
                    if (
                        best[0] < 1
                        and 2 <= len(value) <= 80
                        and re.fullmatch(
                            r"分辨率(?:/刷新率)?|面板技术|刷新率|Resolution|Panel Type", label, re.I
                        )
                        and re.search(r"\d|IPS|OLED|VA|TN", value, re.I)
                    ):
                        best = (1, url, "“" + value + "”")
                for line in lines:
                    if 6 <= len(line) <= 180 and re.match(r"[^:：]{2,30}[:：]", line):
                        label, value = re.split(r"[:：]", line, maxsplit=1)
                        if not value.strip() or re.search(
                            r"价格|型号|编码|售价|\b(price|retail|SKU|model)\b", label, re.I
                        ):
                            continue
                        score = sum(term.casefold() in line.casefold() for term in terms)
                        if re.search(
                            r"USB|power input|resolution|material|panel|capacity|compatibility|"
                            r"面板|分辨率|输入|材质|容量|兼容|接口",
                            label,
                            re.I,
                        ):
                            score += 1
                        if self._power_requested and re.search(
                            r"USB|power input|供电|充电", label, re.I
                        ):
                            score += 2
                        if score > best[0]:
                            best = (score, url, "“" + line + "”")
        return best[1], best[2]

    def _offer_note(self, offer: dict[str, str], url: str) -> tuple[str, bool]:
        terms = offer.get("terms", "")
        source = f"[{_site(url)}]({url})"
        if terms:
            retail = re.search(r"retail price:\s*[$£€]?([\d,]+(?:\.\d+)?)", terms, re.I)
            if retail is None:
                return f"商家只列出有条件的报价：“{terms}”。 {source}", False
            price = Decimal(retail[1].replace(",", ""))
            note = f"按普通零售价 **{price} {offer['currency']}** 核对预算。"
            note += f"商家列出的价格条件为“{terms}”。"
        else:
            price = Decimal(offer["price"])
            note = f"商品页标价 **{price} {offer['currency']}**。"
        comparable = self.budget_known and (not self.currency or self.currency == offer["currency"])
        in_budget = bool(comparable and self.minimum <= price <= self.maximum)
        if comparable and not in_budget:
            note += (
                "按这个价格购买会超出预算上限。" if price > self.maximum else "该价格低于指定范围。"
            )
        return note + " " + source, in_budget

    def submit(self, args: dict[str, Any]) -> str:
        model = str(args.get("model", "")).strip()
        if not (3 <= len(model) <= 100) or re.search(r"[\n\[\]<>]", model):
            raise ValueError("请提供同一个完整商品型号。")
        if not re.search(r"\d", model) and len(model.split()) < 2:
            raise ValueError("需要能区分商品的具体型号或完整名称。")
        self._probe_model(model)
        attempt = (model.casefold(), sum(map(len, self.pages.values())))
        self._submissions[attempt] = self._submissions.get(attempt, 0) + 1
        self.stalled = self._submissions[attempt] > 2
        # A candidate can be submitted in several hops. Keep only validated
        # citations for that particular SKU, including a seller's expanded name.
        identities = {
            offer["product"].casefold()
            for pages in self.pages.values()
            for page in pages
            for offer in page.get("offers", [])
            if _identity(offer["product"], model)
        }
        key = next(iter(identities)) if len(identities) == 1 else model.casefold()
        receipts = self._citations.setdefault(key, {})
        if key != model.casefold():
            receipts.update(self._citations.pop(model.casefold(), {}))
        rejected = []
        roles = [("spec", "规格"), ("review", "实测")]
        for role, label in roles:
            url = str(args.get(role + "_url") or "")
            quote = str(args.get(role + "_quote") or "").strip()
            if not (url or quote):
                continue
            passage = self._quote(url, quote, model, review=role == "review")
            if role == "spec" and (
                re.search(
                    r"价格|售价|标价|报价|历史价|券后|[￥¥$€£]\s*\d|\b(?:prices?|costs?)\b",
                    passage,
                    re.I,
                )
                or re.fullmatch(r"“[^。；:：]+\s[-–—]\s[\w-]*\d[\w-]*”", passage)
            ):
                passage = ""
            if role == "spec" and not passage:
                url, passage = self._product_spec(model, quote)
            if passage:
                receipts[role] = (url, passage)
            else:
                rejected.append(label)
        if not receipts:
            raise ValueError("需要同款已读正文或字幕中的逐字短摘，请核对页面和原文。")
        sources = {role: pair[0] for role, pair in receipts.items()}
        body = "\n".join(
            f"- {label}原文：{receipts[role][1]} [{_site(sources[role])}]({sources[role]})"
            for role, label in roles
            if role in receipts
        )
        self.model = model
        self.candidate = f"可继续比较的型号是 **{model}**。\n\n{body}"
        missing = [
            label
            for role, label in [("spec", "规格"), ("review", "独立实测")]
            if role not in sources
        ]
        spec_url = sources.get("spec", "")
        if spec_url and any(
            re.search(
                r"比价|券后|价格走势|历史最低|价格对比|price comparison|price history",
                str(p.get("title", "")),
                re.I,
            )
            for p in self.pages[spec_url]
        ):
            missing.append("厂商规格")
        review_url = sources.get("review", "")
        review_site = _site(review_url)
        if review_url and any(p.get("offers") for p in self.pages[review_url]):
            missing.append("独立于商品页的实测")
        if (
            "spec" in sources
            and "review" in sources
            and receipts["spec"][1] == receipts["review"][1]
        ):
            missing.append("独立的实测原文")
        if review_site and review_site == _site(sources.get("spec", "")):
            missing.append("来自另一来源的独立实测")
        requested_url = str(args.get("offer_url") or "")
        offer_urls = [requested_url] if requested_url else list(self.pages)
        missing.append("预算内在售价")
        for offer_url in offer_urls:
            for page in self.pages.get(offer_url, []):
                for offer in page.get("offers", []):
                    if not _identity(offer["product"], model) or (
                        self.currency and offer["currency"] != self.currency
                    ):
                        continue
                    shelf, in_budget = self._offer_note(offer, offer_url)
                    self.candidate += "\n\n" + shelf
                    if not in_budget:
                        continue
                    missing = [part for part in missing if part != "预算内在售价"]
                    if review_site == _site(offer_url):
                        missing.append("独立于商家的实测")
                    if not missing:
                        verified = f"**{model}**。{shelf}\n\n{body}"
                        self._candidates[key] = Candidate(model, self.candidate, "", verified)
                        self.confirmed = "首选 " + verified
                        return "已核对同款规格、独立资料与在售价格。"
        self.missing = "、".join(dict.fromkeys(missing))
        if key not in self._candidates or not self._candidates[key].verified:
            self._candidates[key] = Candidate(model, self.candidate, self.missing)
        if rejected:
            raise ValueError(
                "已保留可核对的原文。请重新核对"
                + "、".join(rejected)
                + "的正文短摘和原网址，请引用标题以外的原文。"
            )
        return f"已保存有原文的候选。仍待核实：{self.missing}。"

    @property
    def needs_comparison(self) -> bool:
        """Allow a second proposal for an open-ended choice, within the turn budget."""
        return (
            self._compare
            and self.web_allowed
            and len(self._candidates) < 2
            and self.corrections < 2
            and not self.stalled
        )

    def partial(self) -> str:
        """Retain all supported candidates even when a later attempt fails."""
        if not self._candidates:
            return self._unsubmitted()
        verified = [c for c in self._candidates.values() if c.verified]
        if len(verified) > 1:
            parts = ["以下型号均有预算内报价、规格和独立实测。可按使用需求对照原文选择。"]
            parts.extend(c.verified for c in verified[:3])
        elif verified:
            parts = ["首选 " + verified[0].verified]
            if self._compare:
                parts.append("本轮只有这一款完成了三项核对，无法据此认定它优于所有同价位产品。")
        else:
            parts = ["现有材料只支持列出候选，尚不能确定哪款适合下单。"]
        incomplete = [c for c in self._candidates.values() if not c.verified]
        for candidate in incomplete[:3]:
            parts.append(f"{candidate.evidence}\n\n仍待核实：{candidate.missing}。")
        displayed = "\n".join(parts)
        other_prices = []
        for url, pages in self.pages.items():
            for page in pages:
                for offer in page.get("offers", []):
                    note, _ = self._offer_note(offer, url)
                    if note not in displayed and note not in other_prices:
                        other_prices.append(f"- {offer['product']}。{note}")
        if other_prices:
            parts.append(
                "其他读到的标价（尚未完成同款核对）\n" + "\n".join(dict.fromkeys(other_prices[:3]))
            )
        return "\n\n".join(parts)

    def _review_excerpt(self, product: str, store: str) -> str:
        """Keep a concrete same-variant observation, without certifying a recommendation."""
        parts = re.split(r"\s+[-–—]\s+", product)
        brand = parts[0].split()[0] if parts[0].strip() else ""
        sku = parts[-1].strip()
        if not (
            re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,30}", brand)
            and re.fullmatch(r"[A-Za-z0-9-]{5,28}", sku)
            and re.search(r"\d", sku)
            and re.search("[A-Za-z]", sku)
        ):
            return ""
        for url, pages in self.pages.items():
            if _site(url) == _site(store) or any(row.get("offers") for row in pages):
                continue
            for page in pages:
                title = str(page.get("title", ""))
                if (
                    page.get("material") not in {"web_text", "body", "subtitles"}
                    or not re.search(r"\breview\b|评测|实测", title, re.I)
                    or not re.search(rf"\b{re.escape(brand)}\b", title, re.I)
                    or not _identity(title, sku)
                    or re.search(
                        r"横评|对比|合集|赞助|广告|\b(?:vs|roundup|sponsored|comparison)\b",
                        title,
                        re.I,
                    )
                ):
                    continue
                for sentence in re.split(r"\n|(?<=[。！？])|(?<=\.)\s+", page["content"]):
                    excerpt = sentence.strip()
                    if (
                        12 <= len(excerpt) <= 105
                        and not re.search(r"[<>\[\]\x60*]|https?://|[$¥￥]", excerpt)
                        and not re.search(r"\b[A-Za-z]+\d{2,}[A-Za-z0-9-]*\b", excerpt)
                        and re.search(
                            r"测得|实测|文字清晰|没有.{0,8}接口|text clarity|measured"
                            r"|no USB ports?|feels? .{0,20}responsive",
                            excerpt,
                            re.I,
                        )
                        and self._quote(url, excerpt, sku, review=True)
                    ):
                        return f"。[{_site(url)} 评测]({url})提到“{excerpt}”"
        return ""

    def _priced_comparison(self) -> str:
        """Give a price-only decision when no grounded synthesis is available."""
        offers: dict[str, tuple[Decimal, str, str, str]] = {}
        conflicts: set[str] = set()
        for url, pages in self.pages.items():
            for page in pages:
                for offer in page.get("offers", []):
                    if offer.get("terms") or not self._offer_note(offer, url)[1]:
                        continue
                    model = offer["product"]
                    price = Decimal(offer["price"])
                    if model in offers and price != offers[model][0]:
                        conflicts.add(model)
                    offers[model] = (price, model, url, offer["currency"])
        ranked = sorted(value for name, value in offers.items() if name not in conflicts)
        if len(ranked) < 2 or len({row[3] for row in ranked}) != 1:
            return ""
        low, high = ranked[0], ranked[1]
        currency = low[3]
        if low[0] == high[0]:
            lead = "两款预算内商品的标价相同，单看价格无法区分。"
        else:
            lead = (
                f"如果优先省钱，已核价的候选中 **{low[1]}** 标价最低，"
                f"比 **{high[1]}** 少 **{high[0] - low[0]} {currency}**。"
            )
        rows = [lead]
        resolutions = []
        for price, model, url, _ in ranked[:3]:
            spec_url, spec = self._product_spec(model, "")
            details = f"。商品页规格 {spec}" if spec and spec_url == url else ""
            if self._office_display and details:
                match = re.search(r"(\d{3,5})\s*[xX×]\s*(\d{3,5})", spec)
                if match:
                    resolutions.append((int(match[1]), int(match[2]), model, url))
            review = self._review_excerpt(model, url)
            rows.append(f"- [{model}]({url}) **{price} {currency}**{details}{review}")
        if len(resolutions) == len(ranked[:3]) and len(resolutions) > 1:
            best = max(resolutions)
            if all(best[0] > r[0] and best[1] > r[1] for r in resolutions if r != best):
                rows.insert(
                    0,
                    f"办公时如果更看重同一缩放比例下能显示的内容，我会选 [{best[2]}]({best[3]})。"
                    f"商品页标明 {best[0]} × {best[1]}，横纵像素数都高于其余列出的候选。",
                )
        rows.append(
            "以上按商品页标价和已核实的规格比较，尚未核对每款的独立实测，不能据此判断综合体验。"
        )
        return "\n\n".join(rows)

    def _unsubmitted(self) -> str:
        if comparison := self._priced_comparison():
            return comparison
        prices = []
        for url, pages in self.pages.items():
            for page in pages:
                for offer in page.get("offers", []):
                    note, _ = self._offer_note(offer, url)
                    line = f"- {offer['product']}。{note}"
                    if note not in self.candidate and line not in prices:
                        prices.append(line)
        if self.candidate and not prices:
            details = self.candidate
            related = []
            for url, pages in self.pages.items():
                page = pages[0]
                title = str(page.get("title", ""))
                if url not in details and _identity(
                    title, self.model, brand_context=page["content"]
                ):
                    related.append(
                        f"- [{title}]({url})（{page.get('material_label') or '网页正文'}）"
                    )
            if related:
                details += "\n\n本轮打开的同款资料\n" + "\n".join(related[:3])
            return details + f"\n\n仍待核实：{self.missing}。现有材料只支持把它列为候选。"
        if prices:
            parts = [
                "本轮查到了商品页标价，但还没有把同款规格、独立体验和预算全部核对好。",
                *prices[:3],
            ]
        else:
            parts = [
                "目前无法确认哪一款值得在这个预算内下单。还缺少能相互核对的同款规格、独立实测和当前在售价。"
            ]
        if prices and self.candidate:
            parts.append(self.candidate)
        if self.pages:
            parts.append("本次打开的资料")
            for url, pages in list(self.pages.items())[:4]:
                p = pages[0]
                title = str(p.get("title") or _site(url)).replace("[", "").replace("]", "")
                parts.append(f"- [{title}]({url})（{p.get('material_label') or '网页正文'}）")
        if self.failed:
            parts.append("访问未取得材料的来源：" + "、".join(sorted(self.failed)) + "。")
        return "\n".join(parts)
