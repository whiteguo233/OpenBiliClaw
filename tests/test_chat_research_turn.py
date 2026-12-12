"""Research contracts across dialogue, tool dispatch, evidence and terminal failures."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.research_followups import previous_item_url
from openbiliclaw.agent.research_scope import source_scope
from openbiliclaw.agent.tools.registry import Tool, ToolRegistry
from openbiliclaw.agent.tools.web_reading import _product_links, redirect_allowed
from openbiliclaw.llm.base import LLMProviderError, LLMResponse
from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

A = "https://github.com/org/a"
B = "https://www.v2ex.com/t/123"
REQUEST = f"只用以下两个链接，跨平台对比两种实现：{A} 和 {B}"


def call(name, **args):
    return LLMResponse(tool_calls=[{"id": name, "name": name, "arguments": args}])


class Model:
    def __init__(self, *responses):
        self.responses = iter(responses)

    async def complete_with_native_tools(self, **kwargs):
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response


def document(url, kind="body"):
    return json.dumps({"url": url, "title": "资料", "content": "有原文内容", "material": kind})


async def run(model, tools, question=REQUEST, limit=10):
    return [
        event
        async for event in AgentLoop(model, ToolRegistry(tools), max_steps=limit).run(
            system_instruction="", user_message=question
        )
    ]


def test_reference_follows_user_scope_only_until_expansion_or_topic_change():
    prior = ["仅限京东，查售价", "继续核对第二条"]
    scope = source_scope("那价格呢？", prior)
    assert scope.allows_url("https://item.jd.com/123.html")
    assert not scope.allows_url("https://jd.com.invalid/123")
    assert not scope.permits("search_web", {})
    assert not source_scope("请介绍一下音乐剧", prior).restricted
    assert not source_scope("可以联网再查其他来源了", prior).restricted
    assert source_scope("那再查一下", ["只看B站和知乎"]).platforms == ("bilibili", "zhihu")
    assert source_scope("只用我之前的收藏").local == "favorite"
    assert source_scope("只用以下链接").restricted
    assert not source_scope("只用以下链接").allows_url(A)
    assert not source_scope("只看低于两千的显示器").restricted
    assert previous_item_url("第二条是什么？", f"1. {A}\n2. {B}") == B
    comparison = f"- [型号甲]({A}) 1209 元\n\n- [型号乙]({B}) 1899 元"
    assert previous_item_url("第二款的原文", comparison) == B
    assert not previous_item_url("第0条", comparison)


async def test_explicit_links_only_skip_ingestion_reject_redirect_and_inherit(monkeypatch):
    seen = []

    def read(args):
        allow = redirect_allowed.get()
        assert allow and allow(A) and not allow("https://github.com/org/other")
        seen.append(args["url"])
        return document(args["url"])

    tools = ToolRegistry(
        [Tool("read_content", "", read), Tool("search_web", "", lambda _: pytest.fail("leak"))]
    )
    model = Model(
        LLMResponse(content=f"比较 [甲]({A})、[乙]({B})。"),
        call("search_web", query="bad"),
        LLMResponse(content="未扩展"),
    )
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        session="desktop",
    )
    ingest = AsyncMock()
    monkeypatch.setattr(dialogue, "_ingest_message_links", ingest)
    for question in [REQUEST, "继续核对"]:
        events = [
            e
            async for e in dialogue.stream_agent_reply(
                AgentLoop(model, tools), question, tools=tools, session_id="limited"
            )
        ]
        assert events[-1].type == "final"
    assert seen == [A, B]
    assert not next(e for e in events if e.type == "tool_result").ok
    assert redirect_allowed.get() is None
    ingest.assert_not_called()


async def test_local_never_falls_through_to_network():
    seen = []

    def read(args):
        seen.append(args)
        return document(A)

    events = await run(
        Model(call("read_content", url=A), LLMResponse(content="已读")),
        [Tool("read_content", "", read), Tool("search_web", "", lambda _: pytest.fail("leak"))],
        f"不要联网，从本地找 {A}",
    )
    assert events[-1].text == "已读"
    assert seen == [{"url": A, "scope": "collected"}]


@pytest.mark.parametrize("kind", ["description", "metadata", "title", "search_preview"])
async def test_previews_and_fabricated_links_cannot_be_promoted(kind):
    bad = LLMResponse(content=f"未验证的推断 [甲]({A}) [乙]({B}) [丙](https://made.up/)")
    events = await run(
        Model(bad, bad), [Tool("read_content", "", lambda a: document(a["url"], kind))]
    )
    assert not any("未验证的推断" in e.text or "made.up" in e.text for e in events)
    assert "仅标题" in events[-1].text
    assert A in events[-1].text and B in events[-1].text


async def test_unread_reference_is_repaired_before_streaming():
    bad = LLMResponse(content=f"有问题 [{A}]({A}) [乙]({B}) https://other.invalid/")
    good = LLMResponse(content=f"按使用场景 [甲]({A}) [乙]({B})")
    events = await run(Model(bad, good), [Tool("read_content", "", lambda a: document(a["url"]))])
    assert events[-1].text == good.content
    assert all("有问题" not in e.text for e in events)


async def test_multi_platform_reads_selected_sources_without_repeating_duplicate_urls():
    searches = []
    reads = []

    def search(args):
        searches.append(args)
        url = A if args["platform"] == "github" else B
        return json.dumps({"items": [{"url": url}, {"url": url}]})

    def read(args):
        reads.append(args["url"])
        return document(args["url"])

    model = Model(
        call("search_platform_content", platform="github", query="剪辑"),
        LLMResponse(content=f"[工具]({A}) 与 [讨论]({B})"),
    )
    events = await run(
        model,
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        "跨平台对比 GitHub 和 V2EX 的剪辑资料",
    )
    assert searches == [{"platform": p, "query": "剪辑"} for p in ("github", "v2ex")]
    assert reads == [A, B]
    assert "工具" in events[-1].text


@pytest.mark.parametrize("limit", [1, 10])
async def test_interrupted_research_keeps_only_actual_reads(limit):
    events = await run(
        Model(LLMProviderError("unavailable")),
        [Tool("read_content", "", lambda a: document(a["url"]))],
        limit=limit,
    )
    assert events[-1].type == "final" and A in events[-1].text
    assert (B in events[-1].text) == (limit > 1)
    assert ("模型服务" in events[-1].text) == (limit > 1)


def test_catalogue_only_follows_bounded_same_origin_product_pages():
    links = _product_links(
        httpx.URL("https://store.example/list"),
        [
            "javascript:alert(1)",
            "//evil.example/products/a",
            "/products/a",
            "/products/a#details",
            "/news/b",
            "http://store.example/products/b",
            "//u@store.example/products/b",
            *[f"/products/{i}" for i in range(8)],
        ],
    )
    assert links == [f"https://store.example/products/{i}" for i in ("a", "0", "1", "2")]


async def test_stalled_synthesis_keeps_evidence_but_user_cancellation_propagates(monkeypatch):
    import asyncio

    from openbiliclaw.agent.research_turn import ResearchTurn

    class Stalled:
        async def complete_with_native_tools(self, **kwargs):
            await asyncio.Event().wait()

    monkeypatch.setattr(ResearchTurn, "synthesis_timeout", 0.01)
    tools = [Tool("read_content", "", lambda a: document(a["url"]))]
    events = await run(Stalled(), tools)
    assert "模型服务" in events[-1].text and A in events[-1].text
    with pytest.raises(asyncio.CancelledError):
        await run(Model(asyncio.CancelledError()), tools)


async def test_two_documents_from_one_site_do_not_establish_cross_platform_agreement():
    url = "https://github.com/org/b"
    draft = LLMResponse(content=f"所有平台一致 [{A}]({A}) [乙]({url})")
    events = await run(
        Model(draft, draft),
        [Tool("read_content", "", lambda a: document(a["url"]))],
        REQUEST.replace(B, url),
    )
    assert "所有平台一致" not in events[-1].text and "只来自一个来源" in events[-1].text


@pytest.mark.parametrize(
    "reason,count",
    [("connection_failed", 2), ("timeout", 2), ("rate_limited", 1), ("source_scope", 1)],
)
async def test_only_retry_transient_read_failures_once(reason, count):
    from openbiliclaw.agent.tools.web_reading import WebReadingError

    reads = []

    def read(args):
        reads.append(args["url"])
        if args["url"] == A:
            raise WebReadingError(reason, "page not available")
        return document(B)

    events = await run(Model(LLMProviderError("unavailable")), [Tool("read_content", "", read)])
    assert reads.count(A) == count and reads.count(B) == 1
    assert B in events[-1].text and A not in events[-1].text


async def test_general_cross_platform_search_adds_public_source_from_public_terms_only():
    searched = []

    def public(args):
        searched.append(args["query"])
        return json.dumps({"results": [{"url": B}]})

    platform = Tool("search_platform_content", "", lambda _: json.dumps({"items": [{"url": A}]}))
    events = await run(
        Model(
            call("search_platform_content", platform="github", query="public-query"),
            LLMResponse(content=f"项目 [源码]({A}) 和 [讨论]({B})"),
        ),
        [
            platform,
            Tool("search_web", "", public),
            Tool("read_content", "", lambda args: document(args["url"])),
        ],
        "做一次跨平台调研，个人背景不需要提供给搜索服务",
    )
    assert searched == ["public-query"]
    assert events[-1].text.startswith("项目")


async def test_quote_followup_overrides_carried_purchase_context():
    tools = ToolRegistry([Tool("read_content", "", lambda args: document(args["url"]))])
    events = [
        e
        async for e in AgentLoop(Model(), tools).run(
            system_instruction="",
            user_message="刚才第二款，逐字引用原文",
            reference_url=B,
            purchase_context="我想买显示器，预算两千元。刚才第二款，逐字引用原文",
        )
    ]
    assert B in events[-1].text and "有原文内容" in events[-1].text
    assert "预算" not in events[-1].text


async def test_referenced_quote_retries_once_and_can_resume_the_same_item():
    from openbiliclaw.agent.tools.web_reading import WebReadingError

    reads = []

    def read(args):
        reads.append(args["url"])
        if len(reads) <= 2:
            raise WebReadingError("timeout", "暂时无法读取")
        return document(args["url"])

    async def quote(request, reference):
        tools = ToolRegistry([Tool("read_content", "", read)])
        events = [
            e
            async for e in AgentLoop(Model(), tools).run(
                system_instruction="",
                user_message=request,
                reference_url=reference,
            )
        ]
        return events[-1].text

    error = await quote("第二款，逐字引用", B)
    assert "未能读取" in error and reads == [B, B]
    request = "请再试一下，逐字引用"
    assert source_scope(
        request, ["只用以下两个链接：" + A + " 和 " + B, "第二款，逐字引用"]
    ).links_only
    answer = await quote(request, previous_item_url(request, error))
    assert "有原文内容" in answer and reads == [B, B, B]


async def test_explicit_cross_platform_keyword_survives_one_unavailable_source():
    seen = []

    def local(args):
        seen.append(("local", args["query"]))
        return json.dumps({"scope": "collected", "items": [{"item_key": "cached"}]})

    def platform(args):
        seen.append((args["platform"], args["query"]))
        if args["platform"] == "github":
            raise ValueError("temporarily unavailable")
        return json.dumps({"items": [{"url": B}]})

    def read(args):
        if args.get("item_key"):
            return json.dumps(
                {"item_key": "cached", "url": A, "content": "私有收藏里的信息", "material": "body"}
            )
        return document(B)

    tools = [
        Tool("search_platform_content", "", platform),
        Tool("search_local_content", "", local),
        Tool("read_content", "", read),
    ]
    events = await run(
        Model(LLMProviderError("unavailable")),
        tools,
        "请在本地、GitHub 和 V2EX 搜索「剪辑」，跨平台比较",
    )
    assert seen == [("local", "剪辑"), ("github", "剪辑"), ("v2ex", "剪辑")]
    assert all(s in events[-1].text for s in [A, B, "github", "本地"])


async def test_offline_quoted_query_never_uses_named_live_source():
    seen = []
    tools = [
        Tool("search_local_content", "", lambda args: seen.append(args) or '{"items":[]}'),
        Tool("search_platform_content", "", lambda _: pytest.fail("leak")),
        Tool("read_content", "", lambda _: pytest.fail("leak")),
    ]
    await run(
        Model(LLMProviderError("unavailable")),
        tools,
        "不要联网，只用本地搜索「V2EX」，做一次跨平台比较",
    )
    assert seen == [{"query": "V2EX", "limit": 3, "scope": "collected"}]


@pytest.mark.parametrize(
    "online,expected", [("同一份内容还有更多", "5 个字符一致"), ("版本更新了", "片段有差异")]
)
async def test_compare_stored_and_live_snapshot_bound_to_one_url(online, expected):
    def read(args):
        if args.get("item_key"):
            return json.dumps(
                {"url": A, "item_key": "k", "material": "body", "content": "同一份内容"}
            )
        return json.dumps({"url": A, "material": "readme", "content": online})

    tools = [
        Tool("search_local_content", "", lambda args: '{"items":[{"item_key":"k"}]}'),
        Tool("search_platform_content", "", lambda args: json.dumps({"items": [{"url": A}]})),
        Tool("read_content", "", read),
    ]
    question = "请在本地历史资料和 GitHub 搜索「FastAPI」，对比两处原文。"
    events = await run(Model(LLMProviderError("down")), tools, question)
    assert expected in events[-1].text and events[-1].text.count(A) == 1
    if "一致" in expected:
        assert "未比较其余部分" in events[-1].text
    answer = f"两份摘录见 [链接]({A})。"
    checked = await run(Model(LLMResponse(content=answer)), tools, question)
    assert checked[-1].text == answer
