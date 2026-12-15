"""Read current, single-product offers published in a public product page."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit


class _ProductMarkup(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.active = False
        self.blocks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.active = (dict(attrs).get("type") or "").lower() == "application/ld+json"

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.active = False

    def handle_data(self, data: str) -> None:
        if self.active:
            self.blocks.append(data)


def _nodes(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return [value] if isinstance(value, dict) else []


def _has_type(node: dict[str, Any], kind: str) -> bool:
    types = node.get("@type")
    return kind in (types if isinstance(types, list) else [types])


def product_offers(html: str, url: str) -> list[dict[str, str]] | None:
    """Accept in-stock offers for the page's product, excluding lists and expired prices."""
    if "application/ld+json" not in html.lower():
        return None
    parser = _ProductMarkup()
    parser.feed(html)
    nodes = []
    for block in parser.blocks:
        try:
            roots = _nodes(json.loads(block))
        except (ValueError, RecursionError):
            continue
        for root in roots:
            nodes.extend([root, *_nodes(root.get("@graph"))])
    products = [item for item in nodes if _has_type(item, "Product")]
    if any(_has_type(item, "ItemList") or _has_type(item, "ProductGroup") for item in nodes):
        return []
    if not products:
        return None
    # Some detail pages publish the same product twice with descriptive markup
    # only. If neither record makes a price or stock claim, check the visible
    # transaction price. Conflicting product names and any offer data stay closed.
    if len({str(item.get("name", "")) for item in products}) == 1 and all(
        _has_type(offer, "Offer") and set(offer) <= {"@type", "@id", "url", "itemCondition"}
        for item in products
        for offer in _nodes(item.get("offers"))
    ):
        return None
    if len(products) != 1:
        return []
    product = products[0]
    name = product.get("name")
    if not isinstance(name, str) or not name.strip():
        return []
    result = []
    today = datetime.now(UTC).date().isoformat()
    for offer in _nodes(product.get("offers")):
        if not _has_type(offer, "Offer"):
            continue
        availability = str(offer.get("availability", "")).rsplit("/", 1)[-1]
        if availability not in {"InStock", "LimitedAvailability", "OnlineOnly"}:
            continue
        until = str(offer.get("priceValidUntil") or offer.get("availabilityEnds") or "")[:10]
        starts = str(offer.get("validFrom") or offer.get("availabilityStarts") or "")[:10]
        if (until and until < today) or (starts and starts > today):
            continue
        # Another variant or a third-party checkout URL is not this page's offer.
        link = urlsplit(urljoin(url, str(offer.get("url") or product.get("url") or url)))
        page = urlsplit(url)
        if (link.netloc, link.path.rstrip("/"), link.query) != (
            page.netloc,
            page.path.rstrip("/"),
            page.query,
        ):
            continue
        try:
            price = Decimal(str(offer.get("price")))
        except InvalidOperation:
            continue
        currency = str(offer.get("priceCurrency", ""))
        if (
            not price.is_finite()
            or not 0 < price < 10**12
            or not re.fullmatch("[A-Z]{3}", currency)
        ):
            continue
        record = {"product": name[:240], "price": str(price), "currency": currency}
        if record not in result:
            result.append(record)
    return result if len(result) == 1 else []


def store_search_site(url: str, subject: str) -> str:
    """Narrow observed catalogue hosts to their corresponding detail pages."""
    try:
        page = urlsplit(url)
    except ValueError:
        return ""
    host = page.hostname or ""
    if host == "www.dell.com" and page.path.startswith("/zh-cn/shop/"):
        return host + "/zh-cn/shop/monitors/apd/" if "显示器" in subject else host
    if host == "jd.com" or host.endswith(".jd.com"):
        return "item.jd.com"
    if host == "tmall.com" or host.endswith(".tmall.com"):
        return "detail.tmall.com"
    if host == "s.lenovo.com.cn":
        return "item.lenovo.com.cn"
    return host


def transaction_page(url: str) -> bool:
    """Recognize individual merchant detail pages eligible for a visible offer."""
    try:
        page = urlsplit(url)
    except ValueError:
        return False
    return bool(
        (page.hostname == "item.jd.com" and re.fullmatch(r"/\d+\.html", page.path))
        or (page.hostname in {"detail.tmall.com", "item.taobao.com"} and page.path == "/item.htm")
        or re.search(r"/(?:products?|goods|item)/[^/]+/?$", page.path, re.I)
        or (
            page.hostname == "www.dell.com"
            and re.fullmatch(r"/zh-cn/shop/monitors/apd/[^/]+/[\w-]+/-/?", page.path)
        )
    )


def visible_offer(url: str, title: str, text: str) -> list[dict[str, str]]:
    """Accept an explicit unambiguous shelf price on a transactional product detail page."""
    if (
        not transaction_page(url)
        or not title
        or not re.search(r"加入购物车|立即购买|add to (?:cart|bag)|buy now", text, re.I)
    ):
        return []
    if re.search(
        r"缺货|无货|售罄|已下架|预售|券后|会员价|选择规格|"
        r"out of stock|sold out|pre.?order|choose (?:a )?variant",
        text,
        re.I,
    ):
        return []
    text = re.sub(
        r"(?:历史|首发|曾经的?|参考|建议零售|原始|上市)(?:售价|价格|现价)"
        r"|(?:previous|historical|launch|suggested) (?:sale |current )?price",
        "",
        text,
        flags=re.I,
    )
    prices = re.findall(
        r"(?<![建议原零])(?:现价|售价|京东价|销售价|戴尔价格|current price|sale price)"
        r"[：:\s]*(人民币|CNY|RMB|[￥¥]|USD|EUR|GBP|€|£)?\s*"
        r"(\d+(?:,\d{3})*(?:\.\d{1,2})?)(?![\d.])\s*(元)?",
        text,
        re.I,
    )
    offers = set()
    for unit, raw, yuan in prices:
        currency = {"￥": "CNY", "人民币": "CNY", "RMB": "CNY", "€": "EUR", "£": "GBP"}.get(
            unit.upper(), unit.upper()
        )
        if unit == "¥":
            currency = (
                "CNY" if "戴尔价格" in text and urlsplit(url).path.startswith("/zh-cn/") else ""
            )
        if not currency and yuan:
            currency = "CNY"
        if currency and Decimal(raw.replace(",", "")) > 0:
            offers.add((raw.replace(",", ""), currency))
    if len(offers) != 1:
        return []
    price, currency = offers.pop()
    return [{"product": title.partition(" | ")[0][:240], "price": price, "currency": currency}]


def offer_terms(text: str, price: str) -> str:
    """Retain nearby buyer-specific price labels when displaying structured prices."""
    for match in re.finditer(r"(?<![\d.])" + re.escape(price) + r"(?![\d.])", text):
        before = text[max(0, match.start() - 65) : match.start()]
        label = re.search(
            r"(?:community price|member(?:ship)? price|coupon price|会员价|券后价|补贴价)"
            r"\s*[：:]?\s*[$￥¥€£]?\s*$",
            before,
            re.I,
        )
        if label:
            tail = text[match.end() : match.end() + 70]
            alternative = re.match(r"\s*[(（]?retail price\s*:\s*[$£€]?[\d.,]+[)）]?", tail, re.I)
            excerpt = before[label.start() :] + match[0] + (alternative[0] if alternative else "")
            return " ".join(excerpt.split())
    return ""
