"""Check buying advice against the actual messages, reader output and stock offer."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.purchase_research import PurchaseResearch, purchase_request
from openbiliclaw.agent.tools.product_offers import product_offers, visible_offer
from openbiliclaw.agent.tools.registry import Tool, ToolRegistry
from openbiliclaw.llm.base import LLMResponse, LLMStreamChunk

SHOP = "https://store.example/products/m27p"
SPEC = "https://brand.example/m27p"
REVIEW = "https://lab.example/tests/m27p"
MODEL = "View M27P"
REQUEST = "我想买显示器，预算人民币1000到2000元，从多个平台搜集信息推荐哪款？"
SPEC_QUOTE = "View M27P 支持 USB-C 供电。"
REVIEW_QUOTE = "View M27P 的文字在办公距离清晰，支架高度可调。"


def offer_json(**changes):
    offer = {
        "@type": "Offer",
        "availability": "https://schema.org/InStock",
        "price": "1499",
        "priceCurrency": "CNY",
        "url": SHOP,
        **changes,
    }
    product = {"@type": "Product", "name": MODEL, "offers": offer}
    return '<script type="application/ld+json">' + json.dumps(product) + "</script>"


@pytest.mark.parametrize(
    "invalid",
    [
        {"priceValidUntil": "2000-01-01"},
        {"availability": "https://schema.org/OutOfStock"},
        {"@type": "AggregateOffer"},
        {"url": SHOP + "?variant=large"},
        {"price": "NaN"},
    ],
)
def test_unusable_offer_never_establishes_current_price(invalid):
    assert product_offers(offer_json(**invalid), SHOP) == []


def test_only_explicit_visible_transaction_price_on_product_page_counts():
    text = "现价 ￥1499 加入购物车"
    assert visible_offer(SHOP, MODEL, text) == [
        {"product": MODEL, "price": "1499", "currency": "CNY"}
    ]
    for detail in ["售罄", "会员价", "预售", "选择规格", "销售价 1199 元"]:
        assert not visible_offer(SHOP, MODEL, text + " " + detail)
    assert not visible_offer(REVIEW, MODEL, text)
    assert not visible_offer(SHOP, MODEL, "建议零售价 1499 元 加入购物车")
    assert not visible_offer(SHOP, MODEL, "售价 ￥1499")


@pytest.mark.parametrize(
    ("request_text", "low", "high"),
    [
        (REQUEST, "1000", "2000"),
        ("想买个显示器，24–27英寸，预算 1500 元", "0", "1500"),
        ("想买显示器，价位一千到两千元", "1000", "2000"),
        ("想买显示器，1-2千元", "1000", "2000"),
    ],
)
def test_budget_includes_amount_unit_not_screen_dimensions(request_text, low, high):
    e = PurchaseResearch(request_text, {"search_web"})
    assert (e.minimum, e.maximum) == (Decimal(low), Decimal(high))


def test_ordinary_recommendation_and_followup_intent():
    assert not purchase_request("推荐三个显示器评测视频")
    assert not purchase_request("我不想买显示器，请解释面板类型")
    assert not purchase_request("换个话题，讲个笑话", REQUEST)
    assert purchase_request("那款多少钱？", REQUEST).startswith(REQUEST)


def opened(model=MODEL, review_url=REVIEW, currency="CNY", price="1499"):
    e = PurchaseResearch(REQUEST, {"search_web"})
    for url, quote in [(SPEC, SPEC_QUOTE), (review_url, REVIEW_QUOTE), (SHOP, "加入购物车")]:
        p = {"url": url, "title": model, "material": "web_text", "content": quote}
        if url == SHOP:
            p["offers"] = [{"product": model, "price": price, "currency": currency}]
        e.observe("read_content", {"url": url}, json.dumps(p), True)
    return e


def choice(review_url=REVIEW):
    return dict(
        model=MODEL,
        spec_url=SPEC,
        spec_quote=SPEC_QUOTE,
        review_url=review_url,
        review_quote=REVIEW_QUOTE,
        offer_url=SHOP,
    )


def test_same_model_price_and_independent_quotes_are_required():
    e = opened()
    e.submit(choice())
    assert all(s in e.confirmed for s in (SHOP, SPEC, REVIEW, MODEL, "1499", REVIEW_QUOTE))
    for state, args in [
        (opened(price="2099"), choice()),
        (opened(currency="USD"), choice()),
        (opened(model=MODEL + " Pro"), choice()),
        (
            opened(review_url="https://news.brand.example/m27p"),
            choice("https://news.brand.example/m27p"),
        ),
    ]:
        state.submit(args)
        assert not state.confirmed
    with pytest.raises(ValueError):
        opened().submit({**choice(), "spec_quote": "OLED 面板刷新率 360Hz"})
    with pytest.raises(ValueError):
        opened().submit({**choice(), "spec_url": SHOP})


async def test_stream_never_exposes_confident_unverified_advice_or_model_protocol():
    candidate = "https://lab.example/article"
    preview = json.dumps({"items": [{"url": candidate, "title": MODEL}]})
    reads = []

    def read(args):
        reads.append(args["url"])
        return json.dumps(
            {"url": candidate, "title": MODEL, "material": "description", "content": "宣传简介"}
        )

    tools = ToolRegistry(
        [
            Tool("search_platform_content", "", lambda _: preview),
            Tool("read_content", "", read),
            Tool("search_web", "", lambda _: json.dumps({"results": []})),
        ]
    )

    class Model:
        async def stream_complete_with_native_tools(self, *, messages, tools, **kwargs):
            names = {t["function"]["name"] for t in tools}
            if not any(m["role"] == "tool" for m in messages):
                calls = [
                    {
                        "id": "one",
                        "name": "search_platform_content",
                        "arguments": {"platform": "bilibili", "query": "显示器"},
                    }
                ]
            elif names == {"search_web"}:
                calls = [
                    {"id": "two", "name": "search_web", "arguments": {"query": "显示器 官网 在售"}}
                ]
            else:
                calls = []
            yield LLMStreamChunk(delta="马上下单，编造的 OLED 只要 1000 元。")
            yield LLMStreamChunk(response=LLMResponse(content="马上下单。", tool_calls=calls))

    events = [
        e async for e in AgentLoop(Model(), tools).run(system_instruction="", user_message=REQUEST)
    ]
    assert reads == [candidate]
    assert any(e.tool_name == "search_web" for e in events)
    assert not any("马上下单" in e.text for e in events)
    assert (
        events[-1].type == "final"
        and "无法确认" in events[-1].text
        and candidate in events[-1].text
    )
    assert "submit_purchase_choice" not in tools


async def test_chat_returns_verified_choice_from_three_real_tool_results():
    pages = {
        SPEC: {"url": SPEC, "title": MODEL, "material": "web_text", "content": SPEC_QUOTE},
        REVIEW: {"url": REVIEW, "title": MODEL, "material": "web_text", "content": REVIEW_QUOTE},
        SHOP: {
            "url": SHOP,
            "title": MODEL,
            "material": "web_text",
            "content": "加入购物车",
            "offers": product_offers(offer_json(), SHOP),
        },
    }

    class Model:
        async def complete_with_native_tools(self, *, messages, **kwargs):
            read = sum(m["role"] == "tool" for m in messages)
            if read < 3:
                name, args = "read_content", {"url": list(pages)[read]}
            else:
                name, args = "submit_purchase_choice", choice()
            return LLMResponse(tool_calls=[{"id": str(read), "name": name, "arguments": args}])

    tools = ToolRegistry([Tool("read_content", "", lambda args: json.dumps(pages[args["url"]]))])
    events = [
        e async for e in AgentLoop(Model(), tools).run(system_instruction="", user_message=REQUEST)
    ]
    assert "首选" in events[-1].text
    assert all(s in events[-1].text for s in [SHOP, SPEC, REVIEW, "1499 CNY", MODEL])


def test_product_markup_absence_does_not_hide_a_readable_store_price():
    assert (
        product_offers(
            '<script type="application/ld+json">{"@type":"BreadcrumbList"}</script>', SHOP
        )
        is None
    )
    assert product_offers(offer_json(validFrom="2999-01-01"), SHOP) == []


def test_realistic_spec_table_quotes_and_localized_brand_position():
    state = PurchaseResearch(REQUEST, {"search_web"})
    row = {
        "url": SPEC,
        "material": "web_text",
        "title": "G72护瞳版-深圳盛色科技有限公司",
        "content": "SANC盛色官方网站\nG72护瞳版\n尺寸：27英寸\n面板：Fast-IPS\n"
        "刷新率：200Hz (DP超频210Hz)",
    }
    state.observe("read_content", {"url": SPEC}, json.dumps(row), True)
    state.submit(
        {
            "model": "SANC G72 护瞳版",
            "spec_url": SPEC,
            "spec_quote": "尺寸：27英寸，面板：Fast-IPS，刷新率：不实的 400Hz",
        }
    )
    assert "Fast-IPS" in state.partial() and "400Hz" not in state.partial()
    assert "独立实测" in state.missing and "规格" not in state.missing
    assert state.next_action()[0] == "search_web"


def test_price_list_leads_to_targeted_lookup_and_never_counts_as_a_seller():
    state = PurchaseResearch(REQUEST, {"search_web"})
    state.observe(
        "search_platform_content",
        {"platform": "bilibili", "query": "显示器 1000元"},
        '{"items":[]}',
        True,
    )
    assert state.next_action() == ("search_web", {"query": "显示器 1000元", "limit": 4})
    state.observe(
        "read_content",
        {"url": REVIEW},
        json.dumps(
            {
                "url": REVIEW,
                "material": "web_text",
                "title": "本周比价榜",
                "content": "促销时期的折后价\nView M27P\n￥1499 券后",
            }
        ),
        True,
    )
    assert MODEL in state.partial() and not state.confirmed
    actions = [state.next_action() for _ in range(3)]
    assert all(action and action[1]["query"].startswith(MODEL) for action in actions)
    assert not state.next_action()
    limited = PurchaseResearch("只看 B 站，" + REQUEST, {"search_web"})
    limited.observe("search_platform_content", {"query": "显示器"}, '{"items":[]}', True)
    assert not limited.next_action()
    assert PurchaseResearch("只看低于两千元的显示器", {"search_web"}).web_allowed


def test_missing_model_summary_still_discloses_the_observed_store_price():
    state = opened()
    assert "1499 CNY" in state.partial() and "首选" not in state.partial()
    case = choice()
    del case["offer_url"]
    state.submit(case)
    assert "首选" in state.confirmed and SHOP in state.confirmed


def test_written_out_version_of_a_single_product_can_match_its_review():
    from openbiliclaw.agent.purchase_research import _identity

    assert _identity("PINECIL – Smart Mini Portable Soldering Iron (Version 2)", "Pinecil V2")
    assert not _identity("Pinecil Pro soldering iron (Version 2)", "Pinecil V2")
    assert not _identity("View M27P Mini", "View M27P")


def test_conditional_price_cannot_put_regular_retail_price_inside_budget():
    state = opened()
    datum = state.pages[SHOP][0]["offers"][0]
    datum["terms"] = "Community price: ￥1499 (Retail price: 2099)"
    state.submit(choice())
    assert not state.confirmed and "2099" in state.partial()
    datum["terms"] = "会员价：￥1499"
    state.submit(choice())
    assert not state.confirmed and "会员价" in state.partial()


def test_interrupted_turn_compares_budget_with_ordinary_price():
    state = opened()
    state.pages[SHOP][0]["offers"][0]["terms"] = "Community price: ￥1499 (Retail price: 2099)"
    reply = state.partial()
    assert "普通零售价 **2099 CNY**" in reply and "超出预算上限" in reply
    assert "首选" not in reply


def test_model_name_alone_is_not_a_verified_specification():
    state = opened()
    state.pages[SPEC][0]["content"] = MODEL
    with pytest.raises(ValueError):
        state.submit({**choice(), "spec_quote": MODEL})
    assert "规格" in state.missing


def test_article_headline_repeated_in_body_is_not_review_evidence():
    state = opened()
    headline = MODEL + "！一款可以360°旋转的办公显示器！"
    state.pages[REVIEW][0].update(title=headline, content=headline + "\n" + REVIEW_QUOTE)
    with pytest.raises(ValueError, match="正文"):
        state.submit({**choice(), "review_quote": "一款可以360°旋转的办公显示器！"})
    assert not state.confirmed
    state.submit(choice())
    assert REVIEW_QUOTE in state.confirmed


def test_named_links_are_read_in_order_without_expanding_to_the_entire_site():
    url = "https://www.bilibili.com/video/BV123456"
    state = PurchaseResearch(f"{REQUEST}。只用以下两个链接：{url} 和 {REVIEW}", {"read_content"})
    assert [args["url"] for _, args in state.pending] == [url, REVIEW]
    assert not state.permits("read_content", {"url": "https://www.bilibili.com/video/elsewhere"})


def test_restricted_platform_prevents_other_searches_and_reads():
    s = PurchaseResearch("只看B站和知乎，我想买显示器，预算1500元", {"search_web"})
    assert s.permits("search_platform_content", {"platform": "bilibili"})
    assert s.permits("read_content", {"url": "https://www.zhihu.com/question/1"})
    assert not s.permits("search_web", {"query": "显示器"})
    assert not s.permits("read_content", {"url": "https://news.example/other"})
    assert not s.permits("search_platform_content", {"platform": "weibo"})


async def test_explicit_platform_limit_does_not_send_a_web_request():
    class Model:
        async def complete_with_native_tools(self, *, messages, **kwargs):
            if not any(m["role"] == "tool" for m in messages):
                return LLMResponse(
                    tool_calls=[
                        {"id": "s", "name": "search_web", "arguments": {"query": "monitor"}}
                    ]
                )
            return LLMResponse(content="没有报价")

    def no_web(_):
        pytest.fail("a restricted search reached the network")

    tools = ToolRegistry([Tool("search_web", "", no_web), Tool("read_content", "", no_web)])
    events = [
        e
        async for e in AgentLoop(Model(), tools).run(
            system_instruction="", user_message="只看B站，" + REQUEST
        )
    ]
    assert [e.ok for e in events if e.type == "tool_result"] == [False]
    assert events[-1].type == "final"


def test_reference_to_previous_budget_does_not_discard_it():
    state = PurchaseResearch(REQUEST + "\n刚才那款在原来的预算内能买到吗？", {"search_web"})
    assert state.budget_known and (state.minimum, state.maximum) == (1000, 2000)


def test_partial_submissions_accumulate_for_one_model_only():
    state = opened()
    state.submit({"model": MODEL, "spec_url": SPEC, "spec_quote": SPEC_QUOTE})
    assert not state.confirmed
    with pytest.raises(ValueError):
        state.submit({"model": MODEL + " Pro", "review_url": REVIEW, "review_quote": REVIEW_QUOTE})
    state.submit({"model": MODEL, "review_url": REVIEW, "review_quote": REVIEW_QUOTE})
    assert SHOP in state.confirmed and SPEC_QUOTE in state.confirmed


def test_bad_spec_citation_can_only_be_replaced_by_an_actual_seller_spec_line():
    state = opened()
    state.pages[SHOP][0]["content"] = "电源：USB-C PD 20V 3A\n现价 1499 元"
    state.submit(
        {
            **choice(),
            "spec_url": "https://unread.example/spec",
            "spec_quote": "性能最好，原厂宣称 USB-C 20V 500A",
        }
    )
    assert "电源：USB-C PD 20V 3A" in state.confirmed
    assert "500A" not in state.confirmed and "unread.example" not in state.confirmed
    bad = opened()
    bad.observe("read_content", {"url": "https://["}, "invalid_url", False)
    assert not bad.confirmed


def test_public_seller_edition_and_short_review_title_identify_the_same_variant():
    from openbiliclaw.agent.purchase_research import _identity

    title = "PINECIL – Smart Mini Portable Soldering Iron (Version 2)"
    assert _identity("Pinecil V2 Review", title)
    assert not _identity("Pinecil V3 Review", title)


def test_rereading_identical_material_does_not_reset_failed_submission_budget():
    state = opened()
    for _ in range(3):
        state.observe("read_content", {"url": SPEC}, json.dumps(state.pages[SPEC][0]), True)
        with pytest.raises(ValueError):
            state.submit({"model": MODEL, "spec_url": SPEC, "spec_quote": "没有读到的原文"})
    assert state.stalled
    assert len(state.pages[SPEC]) == 1


def test_dell_store_can_supply_visible_price_when_markup_is_only_descriptive():
    url = "https://www.dell.com/zh-cn/shop/monitors/apd/dell-qhd-s2725dc/s2725dc/-"
    data = {"@type": "Product", "name": "Dell S2725DC", "offers": {"@type": "Offer", "url": url}}
    block = '<script type="application/ld+json">' + json.dumps(data) + "</script>"
    assert product_offers(block * 2, url) is None
    page = "戴尔价格 ¥ 1,849.00\n加入购物车"
    assert visible_offer(url, data["name"], page) == [
        {"product": data["name"], "currency": "CNY", "price": "1849.00"}
    ]
    assert not visible_offer(url.replace("zh-cn", "ja-jp"), data["name"], page)
    unavailable = block.replace('"url":', '"availability": "OutOfStock", "url":')
    assert product_offers(block + unavailable, url) == []


@pytest.mark.parametrize("wrong_spec", ["View 27 QHD monitor - M27P", "戴尔价格 ¥ 1,499.00"])
def test_long_english_excerpt_and_seller_heading_retain_concrete_evidence(wrong_spec):
    state = opened()
    heading = "View 27 QHD monitor - M27P"
    state.pages[SHOP][0]["content"] = (
        heading + "\n戴尔价格 ¥ 1,499.00\n分辨率/刷新率\n2560 x 1440（144Hz）"
    )
    paragraph = (
        "After several weeks of use, the monitor remained easy to adjust in a bright office. " * 3
    )
    paragraph += "One USB-C cable charged our laptop during the test."
    state.pages[REVIEW][0]["content"] = paragraph
    state.submit(
        {**choice(), "spec_url": SHOP, "spec_quote": wrong_spec, "review_quote": paragraph}
    )
    assert "2560 x 1440（144Hz）" in state.confirmed and heading not in state.confirmed
    assert "One USB-C cable charged our laptop during the test." in state.confirmed


def test_general_verdict_needs_a_concrete_observation_in_the_read_paragraph():
    state = opened()
    verdict = "This is the kind of monitor that most people actually need."
    observation = "One USB-C cable charged the laptop throughout our test."
    state.pages[REVIEW][0]["content"] = verdict + " " + observation
    state.submit({**choice(), "review_quote": verdict})
    assert observation in state.confirmed and verdict not in state.confirmed
    state = opened()
    state.pages[REVIEW][0]["content"] = verdict
    with pytest.raises(ValueError, match="实测"):
        state.submit({**choice(), "review_quote": verdict})
    assert not state.confirmed


def test_three_line_catalogue_uses_identifier_not_measurements_and_checks_two_candidates():
    state = PurchaseResearch(REQUEST, {"search_web", "read_content"})
    state.observe("search_web", {"query": "显示器"}, '{"results":[]}', True)
    page = {
        "url": SHOP,
        "title": "商城目录",
        "material": "web_text",
        "content": "拯救者 LEGION 34W-2c 34英寸WQHD 240Hz超宽电竞带鱼屏 显示器\n"
        "WQHD(3440x1440) | 1500R 21:9 | 硬件护眼\n￥1899\n"
        "联想Lenovo L24-4e 23.8英寸FHD 100Hz高色域三边窄显示器\n"
        "原生240Hz刷新率丨1ms GTG响应时间丨QHD IPS技术面板\n￥1499\n"
        "Any E72D\n￥3000",
    }
    state.observe("read_content", {"url": SHOP}, json.dumps(page), True)
    queries = [args["query"] for name, args in state.pending if name == "search_web"]
    assert any("34W-2c" in q for q in queries)
    assert any("L24-4e" in q for q in queries)
    assert not any("240Hz" in q or "E72D" in q or "1ms" in q for q in queries)
    assert not state.confirmed


def test_multi_candidate_verdict_persists_after_over_budget_alternative():
    state = PurchaseResearch(REQUEST, {"search_web", "read_content"})
    for index, model in enumerate((MODEL, "View M29P")):
        proposal = {
            k: v.replace(MODEL, model).replace("m27p", "m29p" if index else "m27p")
            for k, v in choice().items()
        }
        for role in ("spec", "review", "offer"):
            url = proposal[role + "_url"]
            page = {
                "url": url,
                "title": model,
                "material": "web_text",
                "content": proposal.get(role + "_quote", "加入购物车"),
            }
            if role == "offer":
                page["offers"] = [
                    {"product": model, "price": "2099" if index else "1499", "currency": "CNY"}
                ]
            state.observe("read_content", {"url": url}, json.dumps(page), True)
        state.submit(proposal)
        assert state.needs_comparison == (index == 0)
    answer = state.partial()
    assert all(x in answer for x in ["首选 **View M27P**", "View M29P", "1499", "2099", "超出预算"])
    assert "首选 **View M29P**" not in answer


def test_automatic_discovery_uses_only_public_subject_and_limited_sources():
    request = "我现在想买一台显示器，价位一千到两千元，全平台比较。附言：内部工单2345。"
    state = PurchaseResearch(request, {"search_web", "search_platform_content"})
    state.start(request, ["bilibili", "v2ex", "youtube"])
    assert len(state.pending) == 3
    assert all(
        "内部" not in args["query"] and "2345" not in args["query"] for _, args in state.pending
    )
    assert "1000-2000元" in state.pending[-1][1]["query"]
    restricted = PurchaseResearch("只看B站，" + request, {"search_web", "search_platform_content"})
    restricted.start(request, ["bilibili"])
    assert not restricted.pending


def test_offer_prompts_independent_review_not_repeated_catalogue_or_seller():
    state = PurchaseResearch(REQUEST, {"search_web", "read_content"})
    item = {
        "url": SHOP,
        "title": MODEL,
        "content": "加入购物车",
        "material": "web_text",
        "offers": [{"product": "View Monitor - M27P", "price": "1600", "currency": "CNY"}],
    }
    for _ in range(2):
        state.observe("read_content", {"url": SHOP}, json.dumps(item), True)
    action = state.next_action()
    assert action[0] == "search_web" and "M27P independent review" in action[1]["query"]
    assert not state.next_action()


def test_price_only_comparison_does_not_claim_a_winner_or_use_a_conditional_quote():
    state = PurchaseResearch(REQUEST, {"read_content"})
    for index, (price, spec) in enumerate(
        [("1899", "3840 x 2160（120 Hz）"), ("1209", "1920 x 1080 120 Hz"), ("1099", "X")]
    ):
        model = f"Test M{index}Q"
        offer = {"price": price, "currency": "CNY", "product": model}
        if index == 2:
            offer["terms"] = "会员价"
        url = f"https://seller.example/products/{index}"
        page = {
            "url": url,
            "title": model,
            "material": "web_text",
            "content": "分辨率/刷新率\n" + spec,
            "offers": [offer],
        }
        state.observe("read_content", {"url": url}, json.dumps(page), True)
    text = state.partial()
    assert all(
        t in text
        for t in ["Test M1Q", "Test M0Q", "690 CNY", "3840 x 2160", "1920 x 1080", "独立实测"]
    )
    assert "首选" not in text and "Test M2Q" not in text


@pytest.mark.parametrize(
    "title,show",
    [
        ("Acme Monitor Review (H2700X)", True),
        ("Other Monitor Review (H2700X)", False),
        ("Acme Monitor Review (H2700X Pro)", False),
        ("Acme H2700X vs H2700Z Review", False),
        ("Acme H2700X sponsored review", False),
    ],
)
def test_office_comparison_cites_resolution_and_checks_review_variant(title, show):
    state = PurchaseResearch(REQUEST + "主要办公和表格。", {"read_content"})
    for model, price, pixels in [
        ("Acme Display - H2400X", "1150", "1920 x 1080"),
        ("Acme Display - H2700X", "1680", "3840 × 2160"),
    ]:
        url = f"https://shop.example/{price}"
        state.pages[url] = [
            {
                "url": url,
                "title": model,
                "material": "web_text",
                "content": "分辨率\n" + pixels,
                "offers": [{"product": model, "price": price, "currency": "CNY"}],
            }
        ]
    review = "https://lab.example/article"
    state.pages[review] = [
        {"title": title, "material": "web_text", "content": "No USB ports. Extra unrelated text."}
    ]
    text = state.partial()
    assert "同一缩放比例" in text and "530 CNY" in text and "尚未核对每款" in text
    assert ("No USB ports." in text) == show and (review in text) == show
    assert not state.confirmed


def test_budgeted_purchase_replaces_failed_platform_without_expanding_an_explicit_scope():
    for explicit in [False, True]:
        state = PurchaseResearch(REQUEST, {"read_content", "search_platform_content", "search_web"})
        state.start(REQUEST, ["bilibili", "zhihu", "v2ex", "youtube"], explicit=explicit)
        start = [state.next_action(), state.next_action()]
        assert start[0][1]["platform"] == "bilibili"
        state.observe("search_platform_content", start[0][1], "", False)
        state.observe("search_platform_content", start[1][1], '{"items":[]}', True)
        assert sorted(
            a["platform"] for n, a in state.pending if n == "search_platform_content"
        ) == ["v2ex", "youtube"]
