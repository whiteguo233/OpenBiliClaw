"""Bind explicit saved-list restrictions to the current content task."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

from openbiliclaw.sources.link_ingest import extract_urls
from openbiliclaw.sources.platforms import (
    CANONICAL_SOURCE_FAMILIES,
    SOURCE_FAMILY_RULES,
    infer_source_platform_from_url,
    normalize_source_platform,
)

from .tools.registry import ToolRegistry

# Common explicit source selections. Ordinary mentions ("我收藏过…最近有什么新的？")
# leave all tools available. Only the user's own turns can select/release a scope.
_COLLECTION = re.compile(
    r"(?:(?:只(?:能|允许|許)?|仅|僅)(?:用|使用|参考|參考|从|從|在|看|查|搜(?:索|尋)?|读|讀|检索)"
    r"|仅限|僅限|限定(?:于|於)?)(?:在|从|從)?"
    r"(?:我(?:之前|以前)?(?:的)?|本地)?(收藏|稍[后後]再看)"
    r"|(?:列出|列举|列舉|找出|整理)(?:我(?:的)?)?(收藏|稍[后後]再看)(?:夹|夾)?[里裡中内內]的?(?:全部|所有|每[个個条條])"
    r"|(?:only (?:use|search|read)|exclusively (?:from|in)) "
    r"(?:my |the )?(favorites|favourites|watch later)",
    re.I,
)
_EXPAND = re.compile(
    r"(?<!不)(?:允许|可以|也|继续|再)(?:到|去)?(?:联网|上网|全网|跨平台)"
    r"|解除限制|放开限制|也(?:搜|查|看)其他|换个(?:话题|任务)|new task|(?<!not )search online",
    re.I,
)
_FOLLOWUP = re.compile(
    r"刚才|剛才|上[一面述]|第[\d一二三四五六七八九十]+[个条项個條項款篇份]"
    r"|^那(?:么|款|再|价格)|^(?:请)?再(?:查|搜|看|比较|试)|^(?:请)?重(?:试|新打开|新读)|^其中|这[些几个条]|那[些几个条]"
    r"|^(?:请)?(?:继续|接着|接著)|^原文(?:是|怎么|怎麼|呢|如何|在哪里|在哪裡)"
    r"|^只[看要]|the (first|second|third)|^continue",
    re.I,
)


def collection_scope(request: str, prior_user_turns: Iterable[str] = ()) -> str:
    """Recognize an explicit collection scope and carry it across referential followups."""
    for text in (request, *reversed(tuple(prior_user_turns))):
        if _EXPAND.search(text):
            return ""
        match = _COLLECTION.search(text)
        if match and not re.search(r"(?:不(?:要|用)?|别|別)$", text[: match.start()]):
            kind = next(group.lower() for group in match.groups() if group)
            return "favorite" if kind in {"收藏", "favorites", "favourites"} else "watch_later"
        if not _FOLLOWUP.search(text):
            break
    return ""


def _in_collection(
    handler: Callable[[dict[str, Any]], Any], scope: str, args: dict[str, Any]
) -> Any:
    return handler({**args, "scope": scope})


def restrict_collection_tools(tools: ToolRegistry, scope: str) -> ToolRegistry:
    """Limit this invocation to local lookup and reads of actual list members."""
    subset = ToolRegistry()
    for name in ("search_local_content", "read_content"):
        tool = tools.get(name)
        if tool is not None:
            subset.register(
                replace(
                    tool,
                    handler=partial(_in_collection, tool.handler, scope),
                )
            )
    return subset


_ONLINE = re.compile(
    r"(?:只|仅)(?:限|使用|参考|看|查|用|搜|在|从)(?:实时|在线|线上|公开网页|联网)"
    r"|(?:不要|不用|不查|别|无需|禁止|排除)(?:再|使用|查|用|搜索|参考|看|读|我的){0,3}(?:本地|历史收录|已收录|缓存)"
    r"|\b(?:online|live) only\b|(?:do not|don't) (?:use|search|read) (?:local|cached)\b",
    re.I,
)
_NETWORK_STOP = r"(?:别|不要|不必|不用|无需|禁止)(?:再)?(?:去)?(?:上网|联网|查网)"
_NO_EXTRA_NETWORK_SEARCH = re.compile(rf"{_NETWORK_STOP}\s*补(?:充)?(?:搜索|检索|搜|查)")
_OFFLINE = re.compile(
    rf"{_NETWORK_STOP}|"
    r"(?:只|仅)(?:限|使用|参考|看|查|用|搜|在|从)(?:我(?:的)?)?本地|"
    r"\boffline only\b|only (?:use|search) local|do not (?:search|browse)(?! (?:local|cached))",
    re.I,
)
_ONLY = re.compile(
    r"(?<!不)(?<!不要)(?<!别)(?:(?:只|仅)(?:能|允许)?(?:限于?|使用|参考|根据|搜索|在|看|用|查|搜|从)|"
    r"(?:只|仅)(?:对比|比较|核对|分析|阅读|打开|读|讀)|"
    r"\bonly (?:use|on|from|search|compare|read|open)\b)\s*(?:在|从)?",
    re.I,
)
_LINKS = re.compile(
    r"^(?:我给的|下[面列]|以下|这|给定的|these|the)?.{0,8}(?:链接|页面|网址|links?|pages?|readmes?)|^https?://",
    re.I,
)
_LINK_NOUN = re.compile(
    r"链接|页面|网址|(?<![a-z0-9])(?:links?|pages?|urls?|readmes?)(?![a-z0-9])", re.I
)
_LINK_MODIFIERS = re.compile(
    r"我给的|下[面列]|以下|这|给定|指定|提供|来自|公开|原始|项目|文档|仓库|的|[\d一二两三四五六七八九十个条份页些]"
    r"|[\s、,/&和与或]|\b(?:the|this|these|following|specified|provided|public|original|one|two|three|and|or)\b",
    re.I,
)
_PLATFORM_NAMES = {
    "bilibili": r"B\s*站|哔哩哔哩",
    "xiaohongshu": "小红书",
    "douyin": "抖音",
    "zhihu": "知乎",
    "weibo": "微博",
    "youtube": "油管",
    "twitter": r"推特|(?<![A-Za-z0-9])X(?![A-Za-z0-9]|\s*\d)",
    "linuxdo": "L站",
}
_STORES = {"京东": "jd.com", "天猫": "tmall.com", "淘宝": "taobao.com"}


# A short bare term must end the request. Never send a trailing instruction
# or personal context as part of an automatic multi-platform query.
_SEARCH_TERM = re.compile(
    r'(?:搜索|搜一下|检索|关键词|search for|[查搜](?=\s*[：:]?\s*[「“"]))'
    r'(?:\s*[：:]?\s*[「“"]([^」”"\n]{1,120})[」”"]'
    r"|(?:[ \t]+|[：:][ \t]*)([\w][\w+#.-]{0,39})[ \t]*[。！!？?]?\s*$)",
    re.I,
)


def explicit_search_term(request: str) -> str:
    """Reuse only a single user-selected literal from a search command."""
    matches = list(_SEARCH_TERM.finditer(request))
    if len(matches) != 1:
        return ""
    bare = matches[0][2]
    if bare and re.search(
        r"我的|我(?:的)?(?:历史|资料|收藏|私信|笔记)|本地|私有|内部|密码|密钥|token|password",
        bare,
        re.I,
    ):
        return ""
    return (matches[0][1] or bare).strip()


GITHUB_REPOSITORY_TERM = re.compile(r"(?:[a-z0-9-]+/)?[a-z0-9_][a-z0-9_.-]*", re.I | re.ASCII)


def supplemental_search_forbidden(request: str) -> bool:
    """Recognize a supplemental-search ban without treating the literal as a direction."""
    direction = search_directions(request)
    return bool(_NO_EXTRA_NETWORK_SEARCH.search(direction))


def search_directions(text: str) -> str:
    """Keep a search verb but not the supplied literal when identifying intent."""

    def verb(match: re.Match[str]) -> str:
        return text[match.start() : match.start(1 if match[1] else 2)]

    return _SEARCH_TERM.sub(verb, text)


def cross_platform_request(text: str) -> bool:
    """Keep explicit negative instructions and search literals out of evidence policy."""
    direction = _SEARCH_TERM.sub(" ", text)
    direction = re.sub(
        r"(?:不要|不用|无需|不必|禁止|别)\s*(?:再)?(?:跨(?:多(?:个)?)?平台|跨站|多(?:个)?(?:平台|来源)|全平台|交叉(?:验证|核对))",
        "",
        direction,
    )
    return bool(
        re.search(
            r"跨平台|跨站|多(?:个)?平台|全平台|多(?:个)?来源|交叉(?:验证|核对)|cross.platform",
            direction,
            re.I,
        )
    )


def _platform_pattern() -> re.Pattern[str]:
    patterns = []
    for rule in SOURCE_FAMILY_RULES:
        aliases = [re.escape(alias) for alias in rule.platform_aliases if len(alias) > 2]
        pattern = r"(?<![A-Za-z0-9])(?:" + "|".join(aliases) + r")(?![A-Za-z0-9])"
        if rule.family in _PLATFORM_NAMES:
            pattern += "|" + _PLATFORM_NAMES[rule.family]
        if aliases:
            patterns.append(f"(?P<{rule.family}>{pattern})")
    return re.compile("|".join(patterns), re.I)


_PLATFORM = _platform_pattern()
_EXCLUDE = re.compile(
    r"(?<!不)(?<!不要)(?<!不用)(?<!无需)(?<!别)(?:排除掉?|(?P<except_for>(?<!排)除了?)|"
    r"不(?:搜(?:索)?|查|看|访问|读|检索|使用)|"
    r"(?:不要|不用|不必|禁止|(?<![分特])[别別]|无需)(?:再)?(?:去|在|从)?"
    r"(?:搜索|搜|查|检索|使用|参考|访问|打开|阅读|看|读|用)?|"
    r"\b(?:exclude|excluding|except|skip|(?:do not|don't) "
    r"(?:search|browse|use|read|visit|open)(?: on)?)\b)"
    r"\s*[:：]?\s*",
    re.I,
)
_SEPARATOR = re.compile(r"\s*(?:[、，,/&]|和|或|与|以及|\b(?:and|or)\b)\s*", re.I)
_SITE_QUOTE = re.compile(r"""["'“”「」『』]""")
_SITE_PREFIX = re.compile(r"^(?:(?:公开的?|官方的?|以下|下列)\s*[:：]?\s*)+")
_SITE_TRAILER = re.compile(r"\s*(?:网站|平台|站点|(?:sites?|platforms?)\b)", re.I)


def _selected_sites(clause: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read the named source list, not site names in the subsequent request."""
    text = _SITE_PREFIX.sub("", _SITE_QUOTE.sub("", clause).lstrip())
    sites: dict[str, None] = {}
    domains: dict[str, None] = {}
    pos = 0
    while True:
        match = _PLATFORM.match(text, pos)
        stores = next((site for site in _STORES if text.startswith(site, pos)), "")
        if match and match.lastgroup:
            sites[match.lastgroup] = None
            pos = match.end()
        elif stores:
            domains[_STORES[stores]] = None
            pos += len(stores)
        else:
            break
        if trailer := _SITE_TRAILER.match(text, pos):
            pos = trailer.end()
        if not (separator := _SEPARATOR.match(text, pos)):
            break
        pos = separator.end()
    return tuple(sites), tuple(domains)


def split_platform_exclusions(text: str) -> tuple[str, frozenset[str]]:
    """Only consume explicit site lists, not negated keywords or general offline rules."""
    if not _EXCLUDE.search(text):
        return text, frozenset()
    # Ignore directives inside a chosen literal, but keep bare site names after
    # negative verbs (e.g. 不要搜索 GitHub) visible to the exclusion parser.
    literals = [m.span(1) for m in _SEARCH_TERM.finditer(text) if m[1]]
    excluded: set[str] = set()
    parts = []
    end = 0
    for marker in _EXCLUDE.finditer(text):
        if marker.start() < end or any(a <= marker.start() < b for a, b in literals):
            continue
        sites = []
        pos = stop = marker.end()
        while match := _PLATFORM.match(text, pos):
            if not match.lastgroup or match.lastgroup == "web":
                break
            sites.append(match.lastgroup)
            stop = match.end()
            if not (sep := _SEPARATOR.match(text, stop)):
                break
            pos = sep.end()
        if not sites:
            continue
        # “除了甲，还要乙” is additive, unlike “除了甲以外”.
        if marker["except_for"]:
            suffix = re.match(r"\s*(?:以外|之外|外|$)", text[stop:])
            if not suffix:
                continue
            stop += suffix.end()
        parts.append(text[end : marker.start()].rstrip("，。；、！？"))
        excluded.update(sites)
        end = stop
    parts.append(text[end:])
    return " ".join(parts), frozenset(excluded)


def named_platforms(text: str) -> tuple[str, ...]:
    """Return supported source names in the order the user requested them."""
    # Searching for GitHub on Bilibili must not add GitHub as a destination.
    matches = _PLATFORM.finditer(_SEARCH_TERM.sub(" ", text))
    return tuple(dict.fromkeys(m.lastgroup for m in matches if m.lastgroup))


def _link_selection(clause: str) -> tuple[str, ...] | None:
    """Recognize a fixed-link noun phrase, never a site-wide search instruction."""
    if clause.startswith(("https://", "http://")):
        return ()
    noun = _LINK_NOUN.search(clause, 0, 80)
    if not noun:
        return () if _LINKS.match(clause) else None
    prefix = clause[: noun.start()]
    # Preserve the old short forms, but only extend them for explicit
    # modifiers and registered platform names, not arbitrary intervening text.
    if not _LINKS.match(clause) and _LINK_MODIFIERS.sub("", _PLATFORM.sub("", prefix)):
        return None
    return tuple(p for p in named_platforms(prefix) if p != "web")


# Parse directives outside the URLs themselves. Keep the input URLs byte-exact
# for evidence and citations; ordinal references follow their displayed order.
_BLANKET_NETWORK_DENIAL = re.compile(
    r"^\s*(?:请\s*)?(?:严禁|嚴禁|禁止|不要|不得|别|別|不准)(?:再)?\s*"
    r"(?:访问网络|訪問網路|上网|上網|联网|聯網|查网|查網)\s*$"
    r"|^\s*(?:please\s+)?(?:never|do not|don['’]t)\s+"
    r"(?:go online|use the (?:web|internet)|access the (?:web|internet))\s*$",
    re.I,
)
_READ_DENIAL = re.compile(
    r"(?<![分特])(?:不要|禁止|别|別|不许|不用|无需)\s*(?:再\s*)?"
    r"(?:打开|访问|阅读|读取|查看|读)(?!完)"
    r"|\b(?:do not|don['’]t|never)\s+(?:open|visit|read|fetch)\b",
    re.I,
)
_BACKGROUND = re.compile(
    r"不(?:作(?:为)?|是)\s*(?:资料)?来源|(?:仅|只)(?:作|作为|供|是|用作)背景|"
    r"\b(?:background only|not a source)\b",
    re.I,
)
_ALL_PAGES = re.compile(
    r"^\s*(?:(?:任何|所有|一切)(?:网页|网站|页面|网址|链接|原文)"
    r"|(?:网页|网站|页面|网址|链接|原文)\s*$)"
    r"|^\s*(?:网页|页面|链接|原文)\s*(?:都|一律)"
    r"|^\s*(?:any|all)\s+(?:web\s*)?(?:pages?|links?|urls?|websites?)\b",
    re.I,
)
_OTHER_PAGES = re.compile(
    r"(?:除此[之以]外|except for (?:these|the specified))"
    r"|^\s*(?:(?:任何|所有)?其他|(?:any\s+)?other\s+(?:web\s*)?)"
    r"(?:网页|网站|页面|网址|链接|原文|pages?|links?|urls?|websites?)",
    re.I,
)
_ORDINAL = re.compile(
    r"第\s*(?P<n>[1-9]\d?|[一二三四五六七八九十])\s*[个条项份篇]?"
    r"|\b(?P<en>first|second|third|fourth|fifth|sixth)\b",
    re.I,
)
_READ_ONLY_ORDINAL = re.compile(
    r"(?:只|仅)(?:能)?(?:读|读取|阅读|打开|访问)\s*(?:下面的?)?\s*第\s*"
    r"|\bonly\s+(?:read|open|visit)\s+the\s+(?:first|second|third|fourth|fifth|sixth)\b",
    re.I,
)
_DECLARED_LINK_COUNT = re.compile(
    r"(?P<n>[1-9]\d?|[一二两三四五六七八九十])\s*(?:个|条|份|篇|页)"
    r"|\b(?P<en>one|two|three|four|five|six)\b",
    re.I,
)
_URL_SLOT = re.compile(r"\ue000([0-9]{1,7})\ue001")


def _ordinal_index(match: re.Match[str]) -> int:
    token = (match["n"] or match["en"]).casefold()
    if token.isdecimal():
        return int(token) - 1
    if token in "一二两三四五六七八九十":
        return "一二三四五六七八九十".index(token.replace("两", "二"))
    return {
        "first": 0,
        "second": 1,
        "third": 2,
        "fourth": 3,
        "fifth": 4,
        "sixth": 5,
        "one": 0,
        "two": 1,
        "three": 2,
        "four": 3,
        "five": 4,
        "six": 5,
    }[token]


def _link_read_limits(text: str) -> tuple[bool, frozenset[str], tuple[str, ...] | None]:
    """Return a blanket ban, individually denied URLs, and any ordinal allow-list."""
    urls = extract_urls(text)
    masked = _URL_SLOT.sub(" ", text)
    for i, url in sorted(enumerate(urls), key=lambda item: -len(item[1])):
        masked = masked.replace(url, f"\ue000{i}\ue001")
    denied: set[str] = set()
    selected: tuple[str, ...] | None = None
    if ordinal_only := _READ_ONLY_ORDINAL.search(masked):
        index = _ORDINAL.search(masked, ordinal_only.start())
        if index:
            n = _ordinal_index(index)
            selected = (urls[n],) if n < len(urls) else ()
    masked = re.sub(r"(除此[之以]外)\s*[,，]\s*", r"\1 ", masked)
    # "B 仅作背景，不要打开" names B, not a new ban on every supplied URL.
    # Join only an adjacent *bare* imperative; an explicit blanket ban still wins.
    masked = re.sub(
        rf"({_URL_SLOT.pattern}\s*(?:{_BACKGROUND.pattern}))\s*[,，]\s*"
        rf"(?=(?:{_READ_DENIAL.pattern})\s*(?:[。；！？.;!?\n]|$))",
        r"\1 ",
        masked,
        flags=re.I,
    )
    for clause in re.split(r"[，。；！？,;!?\n]|\.(?=\s|$)", masked):
        ban = _READ_DENIAL.search(clause)
        if not ban and not _BACKGROUND.search(clause):
            continue
        after = clause[ban.end() :] if ban else ""
        if ban and (_OTHER_PAGES.search(clause[: ban.start()]) or _OTHER_PAGES.match(after)):
            # The general ban names other pages, not the fixed sources.
            continue
        if ban and _ALL_PAGES.match(after):
            return True, frozenset(), ()
        slots = [int(m[1]) for m in _URL_SLOT.finditer(clause)]
        if ban and not after.strip() and not slots and not _ORDINAL.search(clause):
            return True, frozenset(), ()
        if slots:
            denied.update(urls[n] for n in slots)
        elif ban:
            denied.update(
                urls[n] for m in _ORDINAL.finditer(clause) if (n := _ordinal_index(m)) < len(urls)
            )
    return False, frozenset(denied), selected


def forbids_network_evidence(request: str) -> bool:
    """Detect an explicit network ban without changing local-source routing."""
    if source_scope(request).no_web:
        return True
    clean = _SEARCH_TERM.sub(" ", request)
    return any(
        _BLANKET_NETWORK_DENIAL.fullmatch(clause)
        for clause in re.split(r"[，。；！？,;!?\n]|\.(?=\s|$)", clean)
    )


def allowed_read_directions(request: str) -> str:
    """Remove narrow deny phrases only from an already-enforced fixed read plan."""
    return _READ_DENIAL.sub("", request)


def _exact_url_key(url: str) -> tuple[str, str, str]:
    # Fragments never change what the server receives. Do not expand a ban to
    # unrelated paths or overwrite the exact citation string.
    parsed = urlsplit(url)
    return (parsed.netloc.casefold(), parsed.path.rstrip("/"), parsed.query)


@dataclass(frozen=True)
class SourceScope:
    """User-selected sources for one turn, independent of the model and research task."""

    local: str = ""
    platforms: tuple[str, ...] = ()
    urls: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    links_only: bool = False
    online_only: bool = False
    excluded: frozenset[str] = frozenset()
    denied_urls: frozenset[str] = frozenset()
    no_web: bool = False
    literal_search: str = ""

    @property
    def remaining_platforms(self) -> bool:
        """Excluding a site never expands an explicit positive scope."""
        return bool(
            self.excluded
            and not (self.local or self.platforms or self.links_only or self.domains or self.no_web)
        )

    def _permits_platform(self, platform: str) -> bool:
        if platform in self.excluded:
            return False
        if self.remaining_platforms:
            return platform in CANONICAL_SOURCE_FAMILIES and platform != "web"
        return platform in self.platforms

    @property
    def restricted(self) -> bool:
        return bool(
            self.local
            or self.platforms
            or self.domains
            or self.links_only
            or self.online_only
            or self.excluded
            or self.denied_urls
            or self.no_web
        )

    def allows_url(self, url: str) -> bool:
        if self.no_web or self.local:
            return False
        if not self.restricted:
            return True
        try:
            if any(_exact_url_key(url) == _exact_url_key(denied) for denied in self.denied_urls):
                return False
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            platform = infer_source_platform_from_url(url)
            if platform in self.excluded:
                return False
            return bool(
                parsed.scheme in {"http", "https"}
                and host
                and (
                    url in self.urls
                    or (
                        not (self.links_only or self.platforms or self.domains or self.excluded)
                        and (self.online_only or self.denied_urls)
                    )
                    or self._permits_platform(platform)
                    or any(host == d or host.endswith("." + d) for d in self.domains)
                )
            )
        except ValueError:
            return False

    def permits(self, name: str, args: dict[str, Any]) -> bool:
        """Apply before dispatch, including automatic follow-ups and explicit tools."""
        if not self.restricted:
            return True
        if self.no_web:
            return False
        if self.local:
            # The per-turn registry binds both handlers to the selected local scope.
            return name in {"read_content", "search_local_content"}
        # Generic web search cannot enforce site exclusions. Use only known
        # platform adapters and check URLs again before reads and redirects.
        if (
            (self.online_only or self.denied_urls)
            and not (self.excluded or self.platforms or self.links_only or self.domains)
            and name in {"search_web", "search_platform_content"}
        ):
            return True
        if name == "search_platform_content":
            return self._permits_platform(normalize_source_platform(args.get("platform")))
        if name in {"read_content", "read_webpage"}:
            return not ("scope" in args or args.get("item_key")) and self.allows_url(
                str(args.get("url") or "")
            )
        return name == "submit_purchase_choice"


def source_scope(request: str, prior_user_turns: Iterable[str] = ()) -> SourceScope:
    """A new choice replaces a previous one. Only referential turns inherit restrictions."""
    excluded: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()
    for original in (request, *reversed(tuple(prior_user_turns))):
        scoped, negative = split_platform_exclusions(original)
        text = search_directions(scoped)
        excluded |= negative
        no_web, denied_here, ordinal_urls = _link_read_limits(_SEARCH_TERM.sub(" ", original))
        denied |= denied_here
        if no_web:
            return SourceScope(no_web=True)
        if local := collection_scope(text):
            return SourceScope(local=local)
        # A ban on *supplemental search* is not a ban on opening the
        # explicitly selected links. Still honor blanket offline language,
        # and keep the prior offline behavior if no fixed selection exists.
        offline = _OFFLINE.search(text)
        if offline and _OFFLINE.search(_NO_EXTRA_NETWORK_SEARCH.sub(" ", text)):
            return SourceScope(local="collected")
        if ordinal_urls is not None:
            bound = SourceScope(denied_urls=denied, excluded=excluded)
            urls = tuple(url for url in ordinal_urls if bound.allows_url(url))
            return SourceScope(urls=urls, links_only=True, excluded=excluded, denied_urls=denied)
        if match := _ONLY.search(text):
            clause = re.split(r"[，。；！？?!;\n]", text[match.end() :], maxsplit=1)[0]
            if (sites := _link_selection(clause)) is not None:
                # “指定的 GitHub 链接” is an intersection, not a grant to all of GitHub.
                bound = SourceScope(platforms=sites, excluded=excluded, denied_urls=denied)
                positive = _ONLY.search(scoped)
                after_positive = extract_urls(scoped[positive.end() :]) if positive else []
                candidates = after_positive or extract_urls(scoped)
                noun = _LINK_NOUN.search(clause)
                prefix = clause[: noun.start()] if noun else ""
                if declared := _DECLARED_LINK_COUNT.search(prefix):
                    candidates = candidates[: _ordinal_index(declared) + 1]
                elif re.search(r"(?:这[个一份条篇]|這[個一份條篇]|\bthis\b)", prefix, re.I):
                    candidates = candidates[:1]
                urls = tuple(url for url in candidates if bound.allows_url(url))
                return SourceScope(
                    urls=urls, links_only=True, excluded=excluded, denied_urls=denied
                )
            platforms, domains = _selected_sites(clause)
            # Keep recognized natural forms that put a qualifier before the list.
            if not (platforms or domains):
                platforms = named_platforms(clause)
                domains = tuple(domain for name, domain in _STORES.items() if name in clause)
            literal = explicit_search_term(scoped) if offline and not domains else ""
            # Literal supplemental-only plans can use supported public search
            # adapters, never a generic Web/source extension or a local archive.
            if literal and not all(
                p in CANONICAL_SOURCE_FAMILIES and p != "web" for p in platforms
            ):
                literal = ""
            if (platforms or domains) and (not offline or literal):
                return SourceScope(
                    platforms=platforms,
                    domains=domains,
                    excluded=excluded,
                    denied_urls=denied,
                    literal_search=literal,
                )
        if offline:
            return SourceScope(local="collected")
        if _ONLINE.search(text):
            return SourceScope(online_only=True, excluded=excluded, denied_urls=denied)
        narrowing = negative and not text.strip(" ，。；、！？.?!,;\t\n")
        if _EXPAND.search(text) or not (_FOLLOWUP.search(text) or narrowing):
            break
    return SourceScope(excluded=excluded, denied_urls=denied)
