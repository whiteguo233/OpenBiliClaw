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
    expected = {
        "description": "仅简介",
        "metadata": "仅元数据",
        "title": "仅标题",
        "search_preview": "仅搜索摘要",
    }
    assert expected[kind] in events[-1].text
    assert "已读原文" not in events[-1].text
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


async def test_parallel_search_pairs_results_and_rotates_sources_before_second_reads():
    import asyncio

    active = peak = 0
    calls = []
    opened = []
    ready = asyncio.Event()
    hosts = {
        "github": "github.com",
        "v2ex": "v2ex.com",
        "bilibili": "www.bilibili.com",
        "zhihu": "www.zhihu.com",
        "bangumi": "bgm.tv",
    }

    async def search(args):
        nonlocal active, peak
        source = args["platform"]
        calls.append(source)
        active += 1
        peak = max(peak, active)
        if active == 3:
            ready.set()
        try:
            await asyncio.wait_for(ready.wait(), timeout=2)
            a, b = [f"https://{hosts[source]}/{n}" for n in (1, 2)]
            return json.dumps({"items": [{"url": a}, {"url": a}, {"url": b}]})
        finally:
            active -= 1

    def read(args):
        opened.append(args["url"])
        return document(args["url"])

    events = await run(
        Model(LLMProviderError("down")),
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        "请在 GitHub、V2EX、B站、知乎和 Bangumi 搜索「Python」，跨平台比较",
        limit=20,
    )
    assert peak == 3
    assert calls == list(hosts)
    assert opened[:5] == [f"https://{host}/1" for host in hosts.values()]
    assert len(opened) == len(set(opened)) == 7
    for i, source in enumerate(hosts, 1):
        step = [e for e in events if e.step == i]
        assert [e.type for e in step] == ["tool_call", "tool_result"]
        assert step[0].arguments["platform"] == source
        assert step[1].to_dict()["summary"].startswith(source)


async def test_budget_and_cancellation_cover_all_inflight_searches():
    import asyncio

    started = asyncio.Event()
    running = set()
    released = set()

    async def wait(args):
        platform = args["platform"]
        running.add(platform)
        if len(running) == 2:
            started.set()
        try:
            await asyncio.Event().wait()
        finally:
            released.add(platform)

    task = asyncio.create_task(
        run(
            Model(),
            [Tool("search_platform_content", "", wait), Tool("read_content", "", lambda _: "")],
            "在 GitHub、V2EX、B站搜索「AI」，跨平台比较",
            limit=2,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert running == released == {"github", "v2ex"}


async def test_channel_recovery_and_safe_diagnostics_after_initial_failure():
    from openbiliclaw.agent.tools.research_tools import ResearchSourceError

    seen = []

    def search(args):
        platform = args["platform"]
        seen.append(platform)
        if platform == "zhihu":
            raise ResearchSourceError("must-not-echo", "login_required")
        if platform == "v2ex":
            return json.dumps({"items": [], "coverage": "latest_hot"})
        if platform == "bilibili":
            return json.dumps({"items": [], "degraded": True, "terminal_evidence": "cooldown"})
        return json.dumps({"items": [{"url": A}]})

    events = await run(
        Model(
            call("search_platform_content", platform="zhihu", query="fastapi"),
            LLMProviderError("down"),
        ),
        [
            Tool("search_platform_content", "", search),
            Tool("read_content", "", lambda _: document(A)),
        ],
        "跨平台对比知乎、GitHub、V2EX、B站的资料",
    )
    assert seen == ["zhihu", "github", "v2ex", "bilibili"]
    answer = events[-1].text
    assert all(x in answer for x in ["需要登录", "最新和热门主题", "本批未找到匹配", "正在冷却", A])
    assert "must-not-echo" not in answer


def test_public_search_term_omits_personal_context_and_multi_term_requests():
    from openbiliclaw.agent.research_scope import explicit_search_term

    assert explicit_search_term("请跨平台检索：显示器。") == "显示器"
    assert explicit_search_term("深度研究，在知乎搜索 Blender") == "Blender"
    assert not explicit_search_term("在知乎搜索 Blender，附言：公司编号 789")
    assert not explicit_search_term("搜索「公开资料」再搜索 私有材料")
    assert not explicit_search_term("帮我搜索一下之前分享过的工作记录")
    assert not explicit_search_term("全平台搜索 我的笔记")


def test_destinations_do_not_come_from_quoted_keywords():
    scope = source_scope("只在 X 和 L站搜索「GitHub」，跨平台比较")
    assert scope.platforms == ("twitter", "linuxdo")
    assert source_scope("只在知乎搜索 GitHub").platforms == ("zhihu",)
    assert scope.permits("search_platform_content", {"platform": "x"})
    assert not scope.permits("search_platform_content", {"platform": "github"})
    assert not scope.permits("search_web", {})
    assert source_scope("只用“知乎”搜索「B站」").platforms == ("zhihu",)


async def test_ordinary_budget_question_starts_with_public_terms_and_web_only_is_supported():
    from openbiliclaw.agent.research_turn import ResearchTurn

    request = "我想买一台显示器，预算1000到2000元，推荐哪款？附言：公司代码789。"
    for available in [(), ("v2ex", "bilibili")]:
        registry = ToolRegistry(
            [
                Tool("search_platform_content", "", lambda _: "", source_platforms=available),
                Tool("search_web", "", lambda _: ""),
                Tool("read_content", "", lambda _: ""),
            ]
        )
        turn = ResearchTurn(request, registry)
        actions = turn.next_batch(3)
        assert {a.get("platform") for _, a in actions} == {None, *available}
        assert actions[-1][0] == "search_web"
        assert all("显示器" in a["query"] and "789" not in a["query"] for _, a in actions)
        assert not ResearchTurn("不要联网，" + request, registry).next_batch(3)


async def test_explicit_all_uses_registered_channels_and_never_exports_local_only_keyword():
    from openbiliclaw.agent.research_turn import ResearchTurn

    platform = Tool(
        "search_platform_content",
        "",
        lambda _: "{}",
        source_platforms=("bilibili", "github", "v2ex"),
    )
    tools = ToolRegistry(
        [
            platform,
            Tool("search_web", "", lambda _: "{}"),
            Tool("read_content", "", lambda _: "{}"),
            Tool("search_local_content", "", lambda _: "{}"),
        ]
    )
    request = "全平台搜索「FastAPI」，对比入门资料"
    state = ResearchTurn(request, tools)
    assert [a["platform"] for n, a in state.next_batch(4)] == list(platform.source_platforms)
    assert state.next_action()[0] == "search_web"
    scoped = ResearchTurn("不要联网，" + request, tools)
    assert [a[0] for a in scoped.next_batch(4)] == ["search_local_content"]
    assert not scoped.next_action()
    only = ResearchTurn("只看B站，我想买显示器，预算1000到2000元，推荐哪款？", tools)
    assert only.next_action()[1]["platform"] == "bilibili"
    assert only.next_action() is None


async def test_repeated_login_required_does_not_poll_extension_again_and_new_turn_can_retry():
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools.research_tools import ResearchSourceError

    send_count = 0

    def search(args):
        nonlocal send_count
        send_count += 1
        raise ResearchSourceError("登录", "login_required")

    name = "search_platform_content"
    tools = ToolRegistry([Tool(name, "", search), Tool("read_content", "", lambda _: "")])
    for i in range(2):
        state = ResearchTurn("在知乎跨平台比较", tools)
        args = {"platform": "zhihu", "query": "Python"}
        state.observe(name, args, await state.dispatch(name, args))
        blocked = await state.dispatch(name, dict(args, query="Go"))
        assert not blocked.ok and blocked.reason == "login_required"
        assert send_count == i + 1


def test_shared_extension_worker_never_receives_competing_searches():
    from openbiliclaw.agent.research_turn import ResearchTurn

    platforms = ("github", "zhihu", "reddit", "linuxdo")
    registry = ToolRegistry(
        [
            Tool(
                "search_platform_content",
                "",
                lambda _: "",
                source_platforms=platforms,
                extension_platforms=frozenset({"zhihu", "reddit", "linuxdo"}),
            ),
            Tool("read_content", "", lambda _: ""),
        ]
    )
    turn = ResearchTurn("全平台搜索「编程」，交叉核对", registry)
    batches = [[a["platform"] for _, a in turn.next_batch(10)] for _ in range(3)]
    assert batches == [["github", "zhihu"], ["reddit"], ["linuxdo"]]


def test_repair_guide_lists_only_primary_material_and_never_copies_tool_text():
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools.registry import ToolResult

    registry = ToolRegistry([Tool("read_content", "", lambda _: "")])
    state = ResearchTurn("跨平台比较这些原文", registry)
    for url, kind in [(A, "readme"), (B, "body"), ("https://example.com/", "description")]:
        state.observe("read_content", {"url": url}, ToolResult(True, document(url, kind)))
    _, guide = state.finish("没有引用的回答")
    assert A in guide and B in guide
    assert "有原文内容" not in guide and "example.com" not in guide
    text = f"[项目]({A})和[讨论]({B})"
    assert state.finish(text) == (text, "")


async def test_in_depth_is_not_the_same_as_cross_platform():
    """Two same-site originals satisfy a deep dive restricted to that one site."""
    other = "https://github.com/org/b"
    answer = f"适用条件：[甲]({A})、[乙]({other})"
    searches = []

    def search(args):
        searches.append(args["platform"])
        return json.dumps({"items": [{"url": A}, {"url": other}]})

    events = await run(
        Model(LLMResponse(content=answer), LLMResponse(content=answer)),
        [
            Tool("search_platform_content", "", search),
            Tool("search_web", "", lambda _: pytest.fail("out of scope")),
            Tool("read_content", "", lambda a: document(a["url"])),
        ],
        "只在 GitHub 深度搜索「Python」，比较这两个项目",
    )
    assert searches == ["github"]
    assert events[-1].text == answer


async def test_only_one_allowed_link_does_not_demand_an_unrelated_second_source():
    answer = f"原文说：[甲]({A})"
    events = await run(
        Model(LLMResponse(content=answer), LLMResponse(content=answer)),
        [Tool("read_content", "", lambda a: document(a["url"]))],
        "只用这个链接深度研究：" + A,
    )
    assert events[-1].text == answer


async def test_local_body_does_not_complete_a_cross_platform_claim():
    def read(args):
        if args.get("item_key"):
            return json.dumps(
                {"url": B, "item_key": "v2ex:123", "content": "本地材料", "material": "body"}
            )
        return document(A)

    overclaim = LLMResponse(content=f"跨站确认 [甲]({A}) [乙]({B})")
    events = await run(
        Model(
            call("read_content", item_key="v2ex:123"),
            call("read_content", url=A),
            overclaim,
            overclaim,
        ),
        [Tool("read_content", "", read)],
        "跨平台研究，核对本地与线上材料",
    )
    assert "跨站确认" not in events[-1].text
    assert "未在线核实" in events[-1].text
    assert A in events[-1].text and B in events[-1].text


@pytest.mark.parametrize("verb", ["只对比", "只比较", "只核对", "只参考"])
def test_explicit_verbs_keep_supplied_links_restricted(verb):
    scope = source_scope(f"{verb}下面两个链接：{A} 和 {B}")
    assert scope.links_only and scope.allows_url(A) and scope.allows_url(B)
    assert not scope.permits("search_web", {})
    assert not scope.allows_url("https://github.com/org/c")


async def test_three_link_brief_cannot_hide_an_uncited_third_original():
    third = "https://docs.python.org/3/"
    draft = LLMResponse(content=f"三者均一致 [甲]({A}) [乙]({B})")
    events = await run(
        Model(draft, draft),
        [Tool("read_content", "", lambda a: document(a["url"]))],
        f"只用以下三个链接，分别概括主要用途，分别引用。{A} {B} {third}",
    )
    assert "三者均一致" not in events[-1].text
    assert all(url in events[-1].text for url in (A, B, third))
    assert "引用未通过核对" in events[-1].text


async def test_blocked_public_page_is_not_reported_as_empty_or_unknown():
    from openbiliclaw.agent.tools.web_reading import WebReadingError

    def read(args):
        raise WebReadingError("blocked_target", "do-not-include-origin")

    events = await run(Model(LLMProviderError("offline")), [Tool("read_content", "", read)])
    assert "公开地址" in events[-1].text and "do-not-include-origin" not in events[-1].text


@pytest.mark.parametrize(
    "question",
    ["只在 GitHub 深度搜索「Python」，不要跨平台", "只在 GitHub 深度搜索「跨平台」"],
)
async def test_negated_or_quoted_cross_platform_is_not_a_source_requirement(question):
    other = "https://github.com/org/b"
    answer = f"[甲]({A}) 和 [乙]({other})"
    events = await run(
        Model(LLMResponse(content=answer), LLMResponse(content=answer)),
        [
            Tool(
                "search_platform_content",
                "",
                lambda _: json.dumps({"items": [{"url": A}, {"url": other}]}),
            ),
            Tool("read_content", "", lambda a: document(a["url"])),
        ],
        question,
    )
    assert events[-1].text == answer


async def test_no_reopen_if_provider_emits_calls_during_citation_repair():
    reads = []
    model = Model(LLMResponse(content="no citations"), call("read_content", url=A))

    def read(args):
        reads.append(args["url"])
        return document(args["url"])

    events = await run(model, [Tool("read_content", "", read)])
    assert reads == [A, B]
    assert "引用未通过核对" in events[-1].text and "no citations" not in events[-1].text


@pytest.mark.parametrize(
    "restriction",
    [
        "排除 GitHub",
        "不要搜 GitHub",
        "不要搜索 GitHub",
        "别在 GitHub 搜",
        "不要再去 GitHub 搜索",
        "除了 GitHub 以外",
        "不要阅读 GitHub",
        "do not search GitHub",
        "do not search on GitHub",
        "do not read GitHub",
        "don't browse GitHub",
    ],
)
def test_all_except_one_platform_plans_only_allowed_registered_sources(restriction):
    from openbiliclaw.agent.research_turn import ResearchTurn

    tools = ToolRegistry(
        [
            Tool(
                "search_platform_content",
                "",
                lambda _: "",
                source_platforms=("github", "reddit", "v2ex", "web"),
            ),
            Tool("search_web", "", lambda _: ""),
            Tool("read_content", "", lambda _: ""),
        ]
    )
    request = "全平台搜索「Python」，" + restriction
    state = ResearchTurn(request, tools)
    assert state.next_batch(3) == [
        ("search_platform_content", {"query": "Python", "platform": p, "limit": 3})
        for p in ("reddit", "v2ex")
    ]
    assert state.next_action() is None
    for scope in [state.sources, source_scope("继续查第二条", [request])]:
        assert not scope.local and scope.permits("search_platform_content", {"platform": "v2ex"})
        assert scope.allows_url(B)
        assert not scope.allows_url(A)
        assert not scope.allows_url("https://api.github.com/repos/org/a")
        assert not scope.permits("search_web", {})
        assert not scope.permits("search_platform_content", {"platform": "gh"})
        assert not scope.permits("search_platform_content", {"platform": "web"})
        assert not scope.permits("read_webpage", {"url": A})
        assert not scope.permits("read_content", {"url": A})


def test_platform_exclusions_do_not_expand_scope_or_interpret_quoted_search_text():
    assert not source_scope("全平台搜索「排除 GitHub」").restricted
    assert not source_scope("除了 GitHub，还要搜 V2EX").restricted
    assert not source_scope("不用排除 GitHub").restricted
    assert not source_scope("排除 GitHub", ["只在 GitHub 和 V2EX 搜索「Python」"]).allows_url(
        "https://www.reddit.com/"
    )
    assert source_scope("全平台搜索「Python」，排除 GitHub，不要联网").local == "collected"
    assert source_scope("offline only, do not search GitHub").local == "collected"
    assert source_scope("do not search the web").local == "collected"
    assert not source_scope("可以联网再查其他来源了", ["排除 GitHub"]).restricted
    for scope in [
        source_scope("只在 GitHub 和 V2EX 搜索「Python」，排除 GitHub"),
        source_scope("继续核对，排除 GitHub", ["只在 GitHub 和 V2EX 搜索「Python」"]),
        source_scope(f"只用以下两个链接：{A} 和 {B}，不访问 GitHub"),
    ]:
        assert scope.allows_url(B)
        assert not scope.allows_url(A)
        assert not scope.allows_url("https://www.reddit.com/r/python/")
    both = source_scope("跨平台搜公开信息，排除 GitHub、B站和 X")
    assert both.allows_url(B)
    for alias in ("github", "bilibili", "twitter"):
        assert not both.permits("search_platform_content", {"platform": alias})
    assert not both.allows_url("https://b23.tv/short")
    assert not both.allows_url("https://x.com/a/status/123")


def test_exclusion_in_literal_is_not_a_scope_and_conflicts_never_expand():
    from openbiliclaw.agent.research_turn import ResearchTurn

    tools = ToolRegistry(
        [
            Tool(
                "search_platform_content", "", lambda _: "", source_platforms=("github", "reddit")
            ),
            Tool("search_web", "", lambda _: ""),
            Tool("read_content", "", lambda _: ""),
        ]
    )
    state = ResearchTurn("全平台搜索「排除 GitHub」", tools)
    plan = state.next_batch(3)
    assert [a.get("platform") for n, a in plan] == ["github", "reddit", None]
    assert all(a["query"] == "排除 GitHub" for n, a in plan)
    for prompt in [
        "全平台搜索「Python」，只在 GitHub，排除 GitHub",
        "全平台搜索「Python」，排除 GitHub 和 Reddit",
    ]:
        state = ResearchTurn(prompt, tools)
        assert not state.next_batch(3)
        assert not state.sources.permits("search_web", {})


@pytest.mark.parametrize("limit,expected", [(4, [A]), (12, [A, B, A, B])])
async def test_cursor_budget_is_fair_reserves_synthesis_and_keeps_evidence_local(limit, expected):
    from openbiliclaw.sources.research_documents import Document, remember

    seen = []

    def read(args):
        remember(args["url"], Document("缓存的原文", "abcde" * 10, "body"))
        offset = args.get("offset", 0)
        seen.append((args["url"], offset))
        return json.dumps(
            {
                "url": args["url"],
                "content": "abcde",
                "material": "body",
                "truncated": True,
                "next_offset": offset + 5,
            }
        )

    reply = f"可确认的部分 [甲]({A}) [乙]({B})"
    events = await run(
        Model(LLMResponse(content=reply)), [Tool("read_content", "", read)], limit=limit
    )
    assert seen == [(A, 0), (B, 0)] + [(url, 5 + 5 * (i // 2)) for i, url in enumerate(expected)]
    assert events[-1].text.startswith(reply)
    assert "未读完" in events[-1].text


@pytest.mark.parametrize("cursor", [0, -1, 4, 10000000, "5", True, None])
async def test_invalid_or_noncontiguous_cursor_never_schedules_a_read(cursor):
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools.registry import ToolResult

    registry = ToolRegistry([Tool("read_content", "", lambda _: "")])
    from openbiliclaw.sources.research_documents import Document

    state = ResearchTurn("只用这个链接深度研究：" + A, registry)
    state._documents[A] = Document("原文", "abcde12345", "body")
    name, args = state.next_action()
    page = {
        "url": A,
        "content": "abcde",
        "material": "body",
        "truncated": True,
        "next_offset": cursor,
    }
    state.observe(name, args, ToolResult(True, json.dumps(page)))
    assert not state.next_action()
    assert "未读完" in state.partial()


async def test_native_pages_keep_per_turn_cache_and_one_contiguous_document():
    from types import SimpleNamespace

    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.sources.research_documents import documents

    fetch = AsyncMock(side_effect=["x" * 6200 + "end", "new revision"])
    tools = build_agent_tool_registry(
        AgentToolContext(research_github=SimpleNamespace(get_public_readme=fetch))
    )
    for turn, expected in enumerate(["x" * 6200 + "end", "new revision"], 1):
        state = ResearchTurn("只用这个链接深度研究：" + A, tools)
        while action := state.next_action():
            name, args = action
            state.observe(name, args, await state.dispatch(name, args))
        assert list(state.materials) == [(A, False)]
        assert state.materials[(A, False)].excerpt == expected
        assert fetch.await_count == turn and documents.get() is None


@pytest.mark.parametrize(
    "change",
    [
        {"offset": 6},
        {"url": "https://example.org/another"},
        {"material": "subtitles"},
        {"provenance": "另一个来源"},
        {"language": "fr"},
        {"content": "changed"},
    ],
)
def test_continuation_cannot_replace_the_original_or_cross_scope(change):
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools.registry import ToolResult
    from openbiliclaw.sources.research_documents import Document

    registry = ToolRegistry([Tool("read_content", "", lambda _: "")])
    state = ResearchTurn("只用这个链接深度研究：" + A, registry)
    state._documents[A] = Document("原文", "abcde12345", "body", provenance="来源", language="zh")
    name, args = state.next_action()
    page = {
        "url": A,
        "content": "abcde",
        "provenance": "来源",
        "language": "zh",
        "material": "body",
        "next_offset": 5,
    }
    state.observe(name, args, ToolResult(True, json.dumps(page)))
    name, args = state.next_action()
    second = {**page, "content": "12345", "offset": 5, "next_offset": None, **change}
    state.observe(name, args, ToolResult(True, json.dumps(second)))
    assert not state.next_action()
    assert list(state.materials) == [(A, False)]
    assert state.materials[(A, False)].excerpt == "abcde" and "未读完" in state.partial()


@pytest.mark.parametrize("clipped", [False, True])
async def test_public_html_only_pages_a_complete_cached_snapshot(monkeypatch, clipped):
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry

    url = "https://example.org/page"
    fetch = AsyncMock(
        return_value={"url": url, "title": "页面", "content": "example" * 800, "truncated": clipped}
    )
    monkeypatch.setattr("openbiliclaw.agent.tools.research_tools.fetch_public_webpage", fetch)
    state = ResearchTurn(
        "只用这个链接深度研究：" + url, build_agent_tool_registry(AgentToolContext())
    )
    while action := state.next_action():
        name, args = action
        state.observe(name, args, await state.dispatch(name, args))
    fetch.assert_awaited_once()
    assert len(state.attempted) == (1 if clipped else 2)
    assert ("未读完" in state.partial()) is clipped


async def test_empty_fixed_plan_does_not_cancel_an_explicitly_required_tool():
    read = AsyncMock(return_value=document(A, "metadata"))
    events = await run(
        Model(call("read_webpage", url=A)),
        [
            Tool("read_content", "", lambda a: document(a["url"], "metadata")),
            Tool("read_webpage", "", read),
        ],
        "请调用 read_webpage。" + REQUEST,
    )
    read.assert_awaited_once_with({"url": A})
    assert "2 份指定原文未读到" in events[-1].text


async def test_empty_first_six_does_not_strand_remaining_allowed_link():
    urls = [f"https://example.org/{i}" for i in range(7)]
    read = AsyncMock(side_effect=lambda a: document(a["url"], "metadata"))
    events = await run(
        Model(call("read_content", url=urls[-1])),
        [Tool("read_content", "", read)],
        "只用以下链接，深度研究：" + " ".join(urls),
    )
    assert [entry.args[0]["url"] for entry in read.await_args_list] == urls
    assert "7 份指定原文未读到" in events[-1].text


async def test_timeout_quotes_short_observed_threshold_lines_once_without_markup():
    proof = "- Files over 450 lines require a second review."
    other = "最多导出五张；超过 19 页需要新建文件。"
    rejected = [
        "Files over 450 lines: [follow me](https://other.invalid/)",
        "Files over 450 lines: <img src=x>",
        "Files over 450 lines: " + "x" * 190,
        "Files over 450 lines: \u202ehidden",
        "Files over 450 lines: `code`",
    ]
    intro = "Opening paragraph that is unrelated to this question."
    result = "\n".join([intro, "", *rejected, proof, proof, other])
    events = await run(
        Model(TimeoutError()),
        [
            Tool(
                "read_content",
                "",
                lambda a: json.dumps({"url": a["url"], "material": "body", "content": result}),
            )
        ],
        f"超过 450 行、超过 19 页怎么办？{REQUEST}",
    )
    answer = events[-1].text
    assert "模型服务" in answer and answer.count("原文摘录（仅数值匹配）") == 2
    assert answer.count(proof) == answer.count(other) == 1
    assert answer.index(A) < answer.index(proof) < answer.index(B)
    assert not any(s in answer for s in rejected)


async def test_timeout_does_not_quote_unfinished_line_or_non_primary_text():
    rule = "Files over 450 lines require review"
    sample = "A different opening paragraph that is available as context.\n\n" + rule

    def read(args):
        return json.dumps(
            {
                "url": args["url"],
                "content": sample,
                "truncated": args["url"] == A,
                "material": "body" if args["url"] == A else "metadata",
            }
        )

    events = await run(
        Model(TimeoutError()), [Tool("read_content", "", read)], f"超过 450 行？{REQUEST}"
    )
    assert "未读完" in events[-1].text
    assert "原文摘录" not in events[-1].text and rule not in events[-1].text


def test_threshold_quotes_are_bounded_and_never_from_local_or_offscreen_text():
    from dataclasses import replace

    from openbiliclaw.agent.research_turn import Material

    lines = [f"Over {n} lines: rule {n}" for n in range(6)]
    values = {str(i) for i in range(6)}
    doc = Material(A, "Title", "body", False, "\n".join(lines), 0)
    assert not replace(doc, local=True).threshold_quotes(values, set())
    assert doc.threshold_quotes(values, set()) == lines[:4]
    assert replace(doc, offset=400, more=True).threshold_quotes(values, set()) == lines[1:-1]


@pytest.mark.parametrize(
    "prefix",
    [
        "只用以下两个指定的 GitHub 链接",
        "只用下列两条来自 GitHub 的公开网址",
        "仅参考这两个 GitHub 原始 URL",
        "only use the following two specified GitHub links",
    ],
)
def test_named_platform_qualifies_fixed_links_instead_of_granting_site_access(prefix):
    other = "https://github.com/org/b"
    question = f"{prefix}，比较两份原文。{A}、{other}。另有一条其他平台资料 {B}"
    for scope in [source_scope(question), source_scope("继续核对第一条", [question])]:
        assert scope.links_only and scope.urls == (A, other)
        assert scope.allows_url(A) and not scope.allows_url(B)
        assert not scope.allows_url("https://github.com/org/c")
        assert not scope.permits("search_platform_content", {"platform": "github"})
        assert not scope.permits("search_web", {})
    assert not source_scope(question + "，排除 GitHub").allows_url(A)


def test_fixed_link_qualifier_neither_loosens_exclusions_nor_hijacks_keyword_search():
    scope = source_scope(f"只用以下两个指定的 GitHub 和 V2EX 链接，排除 GitHub。{A}、{B}")
    assert scope.links_only and scope.allows_url(B) and not scope.allows_url(A)
    assert not scope.allows_url("https://www.v2ex.com/t/456")
    for request in ["只在 GitHub 搜索「链接」", "只查 GitHub，搜索「Python」，附原始链接"]:
        site = source_scope(request)
        assert not site.links_only and site.permits(
            "search_platform_content", {"platform": "github"}
        )


@pytest.mark.parametrize("term", ["Sample-Tool", "NEEDLE/SAMPLE-tool"])
async def test_repo_priority_matches_name_or_owner_path_not_title_or_substring(term):
    exact = "https://github.com/needle/sample-tool"
    prefix = "https://github.com/org/sample-toolkit"
    title_only = "https://github.com/org/list"
    seen = []

    def search(args):
        return json.dumps(
            {"items": [{"url": u, "title": term} for u in (prefix, title_only, exact)]}
        )

    def read(args):
        seen.append(args["url"])
        return document(args["url"])

    await run(
        Model(LLMResponse(content=f"说明 [A]({exact}) [B]({prefix})")),
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        f"只查 GitHub 深度搜索「{term}」，比较用途。",
    )
    assert seen == [exact, prefix]


@pytest.mark.parametrize(
    "problem", ["unreadable", "unrelated", "metadata", "healthy", "rate_limited", "tight"]
)
async def test_github_spare_read_is_one_existing_hit_only_after_a_gap(problem):
    from openbiliclaw.agent.tools.research_tools import ResearchSourceError

    urls = [f"https://github.com/org/tool{i}" for i in range(4)]
    queries = []
    seen = []

    def search(args):
        queries.append(args["query"])
        return json.dumps({"items": [{"url": u} for u in [urls[0], *urls]]})

    def read(args):
        url = args["url"]
        seen.append(url)
        if url == urls[0] and problem in {"unreadable", "tight", "rate_limited"}:
            reason = "rate_limited" if problem == "rate_limited" else "unavailable"
            raise ResearchSourceError("cannot read", reason)
        kind = "metadata" if problem == "metadata" and url == urls[0] else "readme"
        content = "unrelated" if problem == "unrelated" else "needle-package"
        return json.dumps({"url": url, "material": kind, "content": content})

    draft = LLMResponse(content="信息不足")
    await run(
        Model(draft, draft),
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        "只查 GitHub，深度搜索「needle-package」，比较用途。私有说明：不要发送本句。",
        limit=4 if problem == "tight" else 12,
    )
    assert queries == ["needle-package"]
    assert seen == urls[: 3 if problem in {"unreadable", "unrelated", "metadata"} else 2]


@pytest.mark.parametrize(
    "guard", ["除此之外不要打开任何网页", "除此以外，请不要打开任何链接", "不要打开其他网页"]
)
async def test_only_other_pages_guard_preserves_fixed_plan_and_no_model(guard):
    read = AsyncMock(side_effect=ValueError("unreadable"))
    events = await run(Model(), [Tool("read_content", "", read)], f"{REQUEST}。{guard}。")
    assert [r.args[0]["url"] for r in read.await_args_list] == [A, B]
    assert "2 份指定原文未读到" in events[-1].text


@pytest.mark.parametrize(
    "guard", ["不要打开任何网页", "不要打开网页", "不要打开其他网页。不要阅读", "不要联网"]
)
def test_other_pages_exception_does_not_override_blanket_read_prohibition(guard):
    from openbiliclaw.agent.research_turn import ResearchTurn

    tools = ToolRegistry([Tool("read_content", "", lambda _: "")])
    turn = ResearchTurn(f"{REQUEST}。{guard}。", tools)
    assert turn.next_action() is None


@pytest.mark.parametrize("compare_repos,missing_target", [(True, False), (False, True)])
async def test_other_repo_can_continue_for_an_explicit_comparison_or_missing_target(
    compare_repos, missing_target
):
    from openbiliclaw.sources.research_documents import Document, remember

    first, second = "https://github.com/acme/process", "https://github.com/org/other"
    reads = []

    def search(args):
        hits = [second, first] if args["platform"] == "github" else [B]
        return json.dumps({"items": [{"url": u} for u in hits]})

    def read(args):
        url, start = args["url"], args.get("offset", 0)
        reads.append((url, start))
        if url == first and missing_target:
            raise ValueError("not found")
        if url != second:
            return document(url)
        remember(url, Document("Sibling", "firstlater", "readme"))
        return json.dumps(
            {
                "url": url,
                "material": "readme",
                "content": "later" if start else "first",
                "next_offset": None if start else 5,
            }
        )

    detail = "比较两个仓库" if compare_repos else "介绍用途"
    await run(
        Model(LLMResponse(content=f"资料 [仓库]({second}) [讨论]({B})")),
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        f"只查 GitHub 和 V2EX，搜索「process」，跨平台{detail}。",
    )
    assert reads == [(first, 0), (B, 0), (second, 0), (second, 5)]


@pytest.mark.parametrize(
    ("question", "sites"),
    [
        ("只在 GitHub 搜索 V2EX 的项目", ("github",)),
        ("只用 V2EX 解释 GitHub 上的项目", ("v2ex",)),
        ("只在 GitHub 上聊一下 V2EX 的项目", ("github",)),
        ("只查公开的 GitHub 资料来核实 V2EX 说法", ("github",)),
        ("只在 GitHub 搜索 pytest 和 V2EX 的案例", ("github",)),
        ("只在 GitHub 和 V2EX 分别查 Python", ("github", "v2ex")),
        ("只用“知乎”查 B站 项目", ("zhihu",)),
        ("only use GitHub and V2EX to compare Reddit projects", ("github", "v2ex")),
    ],
)
def test_site_selection_does_not_treat_subject_as_another_destination(question, sites):
    assert source_scope(question).platforms == sites


@pytest.mark.parametrize("verb", ["分别核对", "分别打开", "特別核对"])
async def test_individually_is_not_a_negation_on_fixed_link_reads(verb):
    opened = []

    def read(args):
        opened.append(args["url"])
        return document(args["url"])

    answer = f"比较 [甲]({A}) 和 [乙]({B})"
    events = await run(
        Model(LLMResponse(content=answer)),
        [Tool("read_content", "", read)],
        f"只用下面两个链接，{verb}原文：{A} 和 {B}",
    )
    assert opened == [A, B]
    assert events[-1].text == answer


@pytest.mark.parametrize("followup", ["第二篇呢？", "原文是怎么写的？", "继续。"])
def test_scope_survives_two_natural_continuations(followup):
    scope = source_scope(followup, [REQUEST, "接着说详细点"])
    assert scope.links_only and scope.allows_url(A) and scope.allows_url(B)
    assert not scope.allows_url("https://github.com/org/other")


def test_second_reference_can_be_reopened_by_natural_followup():
    prior = f"1. [甲]({A})\n2. [乙]({B})"
    assert previous_item_url("接着核对第二条原文，逐字引用一句。", prior) == B
    assert previous_item_url("请打开第二篇", prior) == B
    assert previous_item_url("介绍第二条铁路", prior) == ""


async def test_single_fixed_link_is_read_without_waiting_for_model_tool_selection():
    question = f"只读这个链接，说明用途并引用原文。{A}"
    answer = f"根据[原文]({A})，这是示例材料。"
    seen = []

    def read(args):
        seen.append(args["url"])
        return document(args["url"])

    events = await run(
        Model(LLMResponse(content=answer)), [Tool("read_content", "", read)], question
    )
    assert seen == [A]
    assert events[-1].text == answer


def test_combined_offline_modifier_never_inherits_public_scope():
    scope = source_scope("不用再去联网，仅用本地资料", [REQUEST])
    assert scope.local == "collected" and not scope.permits("search_web", {})


async def test_fixed_link_partial_failure_returns_primary_excerpt_without_model():
    from openbiliclaw.agent.tools.web_reading import WebReadingError

    proof = "This repository is a minimal example of the source workflow."
    opened = []

    def read(args):
        opened.append(args["url"])
        if args["url"] == B:
            raise WebReadingError("public_page_unavailable", "provider error detail")
        return json.dumps({"url": A, "content": proof, "material": "readme"})

    events = await run(Model(), [Tool("read_content", "", read)])
    assert opened == [A, B]
    answer = events[-1].text
    assert A in answer and proof in answer and "第 2 个指定链接" in answer
    assert "未能完成可靠对比" in answer and "provider error detail" not in answer


@pytest.mark.parametrize("kind", ["readme", "metadata"])
async def test_requested_original_is_required_even_without_deep_search_keyword(kind):
    searched = []
    opened = []
    candidate = f"已核实项目用途。[原文]({A})"

    def search(args):
        searched.append(args["platform"])
        return json.dumps({"items": [{"url": A}]})

    def read(args):
        opened.append(args["url"])
        return document(A, kind)

    events = await run(
        Model(LLMResponse(content=candidate), LLMResponse(content=candidate)),
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)],
        "只查 GitHub 和 V2EX，排除 V2EX，搜索「project」，只需给出一个实际读过的原文链接和用途。",
    )
    assert searched == ["github"] and opened == [A]
    if kind == "readme":
        assert candidate in events[-1].text
    else:
        assert candidate not in events[-1].text and "还未读到可核验的原文" in events[-1].text


@pytest.mark.parametrize("proof", ["This is the first complete sentence.", "It works.", "可以。"])
async def test_followup_quotes_only_one_complete_sentence_from_second_source(proof):
    another = "This later sentence must not be returned."
    registry = ToolRegistry(
        [
            Tool(
                "read_content",
                "",
                lambda a: json.dumps(
                    {
                        "url": a["url"],
                        "material": "readme",
                        "content": f"## Heading!\n{proof} {another}",
                    }
                ),
            )
        ]
    )
    model = Model()
    q = "接着核对第二条原文，逐字引用一句。"
    second = previous_item_url(q, f"1. [甲]({A})\n2. [乙]({B})")
    events = [
        e
        async for e in AgentLoop(model, registry).run(
            system_instruction="",
            user_message=q,
            reference_url=second,
            sources=source_scope(q, [REQUEST]),
        )
    ]
    assert second == B and events[-1].type == "final"
    assert proof in events[-1].text and B in events[-1].text
    assert not any(part in events[-1].text for part in (A, "Heading!", another))


@pytest.mark.parametrize(
    "unsupported",
    [
        "Selections under 200 lines need confirmation.",
        "Selections over 200 bytes need confirmation.",
        "Selections at least 200 lines need confirmation.",
    ],
)
async def test_threshold_must_match_source_operator_and_unit(unsupported):
    invented = f"可以确认超过 200 行会触发确认。[甲]({A}) [乙]({B})"
    events = await run(
        Model(LLMResponse(content=invented)),
        [
            Tool(
                "read_content",
                "",
                lambda a: json.dumps({"url": a["url"], "content": unsupported, "material": "body"}),
            )
        ],
        "超过 200 行要二次确认吗？" + REQUEST,
    )
    assert "无法核实：200" in events[-1].text
    assert all(invented not in e.text for e in events)


def test_individual_link_deny_also_rejects_fragment_and_alternate_read_tool():
    scope = source_scope(f"不要打开这个链接：{A}")
    assert scope.restricted
    assert scope.permits("read_content", {"url": B})
    for tool in ("read_content", "read_webpage"):
        assert not scope.permits(tool, {"url": A})
        assert not scope.permits(tool, {"url": A + "#history"})


async def test_blanket_read_ban_is_kept_when_a_role_only_has_other_tools():
    tool = Tool("custom_read", "", lambda _: pytest.fail("must not dispatch"))
    events = await run(
        Model(call("custom_read"), LLMResponse(content="没有读取网页。")),
        [tool],
        f"不要打开任何网页：{A}",
    )
    assert all(not e.ok for e in events if e.type == "tool_result")
    assert events[-1].text == "没有读取网页。"


def test_explicit_link_cannot_use_archived_body_to_support_live_claim():
    from openbiliclaw.agent.research_turn import Material, ResearchTurn

    turn = ResearchTurn(
        f"只用这个公开链接核实是否支持 CSV。{A}",
        ToolRegistry([Tool("read_content", "", lambda _: "")]),
    )
    turn.materials[A, True] = Material(A, "cached", "body", True, "Supports CSV.", 0)
    answer = f"[仓库]({A}) 支持 CSV。"
    assert not turn.synthesis_only
    assert A not in turn.citation_guide()
    _, repair = turn.finish(answer)
    assert repair
    fallback, _ = turn.finish(answer)
    assert answer not in fallback and "未在线核实" in fallback


@pytest.mark.parametrize("guard", ["不要上网补搜", "不用再联网补查", "别上网补充搜索"])
async def test_no_supplemental_search_keeps_two_fixed_links(guard):
    question = (
        f"做深度研究，只读下面两个指定公开链接，不要打开其他网页；"
        f"两个都读不到就明确说明，{guard}。{A} {B}"
    )
    scope = source_scope(question)
    assert scope.links_only and scope.urls == (A, B)
    read = AsyncMock(side_effect=ValueError("unreadable"))
    search = AsyncMock(side_effect=AssertionError("no supplemental search"))
    events = await run(
        Model(), [Tool("read_content", "", read), Tool("search_web", "", search)], question
    )
    assert [r.args[0]["url"] for r in read.await_args_list] == [A, B]
    search.assert_not_awaited()
    assert "2 份指定原文未读到" in events[-1].text


def test_no_supplemental_search_does_not_override_an_explicit_offline_rule():
    assert source_scope(f"{REQUEST}。不要上网补搜，也不要联网。").local == "collected"
    assert source_scope("只查 GitHub。不要上网补搜。").local == "collected"
    assert source_scope(f"{REQUEST}。不要上网补搜。不要打开任何网页。").no_web


_ORDINAL_QUOTE = "只逐字摘录第二份 README 中一句介绍该项目原文，并引用链接；不要新增来源。"


@pytest.mark.parametrize(
    "prior",
    [f"1. [甲]({A})\n2. [乙]({B})", f"- [甲]({A})\n  > 甲的原文\n- [乙]({B})\n  > 乙的原文"],
)
async def test_natural_ordinal_quotes_prose_not_rst_or_code_and_keeps_fixed_scope(prior):
    opened = []
    sentence = "The pytest framework makes it easy to write small,\nreadable tests."
    content = (
        ".. image:: https://example.com/badge.svg\n"
        "   :target: https://example.com\n"
        "   Fake badge description.\n\n"
        "===\n"
        "~~~rst\nNot source prose.\n```\nStill code.\n~~~\n"
        "...\n"
        ":alt: Another directive.\n"
        "pytest\n======\n"
        f"{sentence} This sentence must not appear."
    )

    def read(args):
        opened.append(args["url"])
        return json.dumps({"url": args["url"], "material": "readme", "content": content})

    registry = ToolRegistry([Tool("read_content", "", read)])
    scope = source_scope(_ORDINAL_QUOTE, [REQUEST])
    assert scope.links_only and scope.urls == (A, B)
    reference = previous_item_url(_ORDINAL_QUOTE, prior)
    events = [
        e
        async for e in AgentLoop(Model(), registry).run(
            system_instruction="",
            user_message=_ORDINAL_QUOTE,
            sources=scope,
            reference_url=reference,
        )
    ]
    answer = events[-1].text
    assert reference == B and opened == [B]
    assert "\n".join("> " + line for line in sentence.splitlines()) in answer
    assert f"[原链接]({B})" in answer
    assert not any(
        word in answer for word in (A, "badge", "Still code", "Another directive", "must not")
    )


@pytest.mark.parametrize(
    "prior",
    [
        f"- [甲]({A})",
        f"1. [甲]({A})\n2. [乙]({B}) 和 [甲]({A})",
        f"1. [甲]({A})\n```markdown\n2. [乙]({B})\n```",
    ],
)
async def test_missing_or_ambiguous_ordinal_asks_for_url_without_tools_or_model(prior):
    reference = previous_item_url(_ORDINAL_QUOTE, prior)
    assert not reference
    events = await run(
        Model(),
        [Tool("read_content", "", lambda _: pytest.fail("unresolved read"))],
        _ORDINAL_QUOTE,
    )
    assert len(events) == 1 and events[0].research_incomplete
    assert "请贴出那一项的链接" in events[0].text


@pytest.mark.parametrize("scope", ("favorite", "watch_later"))
def test_search_shorthand_does_not_widen_saved_list_or_enable_online(scope):
    name = {"favorite": "收藏", "watch_later": "稍后再看"}[scope]
    prompt = (
        f"做深度研究，只搜本地{name}中 obc-qa-nonexistent 的相关资料，禁止联网；没找到就说没找到。"
    )
    selected = source_scope(prompt)
    assert selected.local == scope
    assert not selected.permits("search_web", {"query": "obc-qa-nonexistent"})
    assert not selected.permits("search_platform_content", {"platform": "github"})


async def test_fixed_answer_unwraps_only_exact_guided_citations_without_touching_code():
    cite = f"- [来源 1]({A})"
    original_code = "```python\nprint('Keep this code intact.')\n```"
    raw = f"已读取原文。\n\n{original_code}\n\n```markdown\n{cite}\n```"
    reads = []

    def read(args):
        reads.append(args["url"])
        return document(A, "readme")

    events = await run(
        Model(LLMResponse(content=raw)),
        [Tool("read_content", "", read)],
        f"做深度研究，只用以下指定链接：{A}",
    )
    assert reads == [A]
    assert cite in events[-1].text and "```markdown" not in events[-1].text
    assert original_code in events[-1].text


@pytest.mark.parametrize(
    "template",
    [
        "这不是普通链接。\n```python\nurl = '[来源 1]({url})'\n```",
        "这不是普通链接。 `[来源 1]({url})`",
        "这不是普通链接。\n```markdown\n表述示例：\n- [来源 1]({url})\n```",
        "这不是普通链接。\n```markdown\n- [来源 1]({url})\n- [来源 2](https://example.com)\n```",
    ],
)
async def test_code_only_citations_are_rejected_after_one_bounded_correction(template):
    raw = template.format(url=A)
    reads = []

    def read(args):
        reads.append(args["url"])
        return document(A, "readme")

    events = await run(
        Model(LLMResponse(content=raw), LLMResponse(content=raw)),
        [Tool("read_content", "", read)],
        f"做深度研究，只用以下指定链接：{A}",
    )
    assert reads == [A]
    assert "这不是普通链接。" not in events[-1].text
    assert "引用未通过核对" in events[-1].text and A in events[-1].text


@pytest.mark.parametrize("restriction", ["禁止联网", "排除 V2EX"])
async def test_natural_ordinal_does_not_override_excluded_prior_link(restriction):
    q = _ORDINAL_QUOTE + restriction
    ref = previous_item_url(q, f"1. [甲]({A})\n2. [乙]({B})")
    scope = source_scope(q, [REQUEST])
    assert ref == B and not scope.allows_url(ref)
    registry = ToolRegistry([Tool("read_content", "", lambda _: pytest.fail("excluded read"))])
    events = [
        e
        async for e in AgentLoop(Model(), registry).run(
            system_instruction="", user_message=q, sources=scope, reference_url=ref
        )
    ]
    assert len(events) == 1 and events[0].research_incomplete
    assert "没有读取其他来源" in events[0].text


async def test_requested_readme_does_not_quote_metadata_or_guess():
    registry = ToolRegistry([Tool("read_content", "", lambda a: document(a["url"], "description"))])
    events = [
        e
        async for e in AgentLoop(Model(), registry).run(
            system_instruction="", user_message=_ORDINAL_QUOTE, reference_url=B
        )
    ]
    assert "未取得这条引用的 README" in events[-1].text
    assert "有原文内容" not in events[-1].text


_CLICK_README = "https://github.com/pallets/click"
_PYTEST_README = "https://github.com/pytest-dev/pytest"
_PROSE_RESEARCH_ANSWER = (
    f"Click 是一个用于创建命令行界面的 Python 包。 [{_CLICK_README}]({_CLICK_README})\n\n"
    f"pytest 框架能支持复杂功能测试。 [{_PYTEST_README}]({_PYTEST_README})"
)


_BULLET_RESEARCH_ANSWER = (
    f"- Click 是一个用于创建命令行界面的 Python 包。[来源 1]({_CLICK_README})\n"
    f"- Pytest 框架使编写小型测试变得容易。[来源 2]({_PYTEST_README})"
)


@pytest.mark.parametrize("prior", [_PROSE_RESEARCH_ANSWER, _BULLET_RESEARCH_ANSWER])
async def test_ordinal_in_ordinary_research_reply_reads_only_second_github_source(prior):
    reference = previous_item_url(_ORDINAL_QUOTE, prior)
    assert reference == _PYTEST_README
    scope = source_scope(
        _ORDINAL_QUOTE,
        [f"只用下面两个链接做深度研究：{_CLICK_README} 和 {_PYTEST_README}"],
    )
    reads = []

    def read(args):
        reads.append(args["url"])
        return json.dumps(
            {
                "url": args["url"],
                "material": "readme",
                "content": "The pytest framework supports functional testing. Next sentence.",
            }
        )

    events = [
        event
        async for event in AgentLoop(Model(), ToolRegistry([Tool("read_content", "", read)])).run(
            system_instruction="",
            user_message=_ORDINAL_QUOTE,
            reference_url=reference,
            sources=scope,
        )
    ]
    assert reads == [_PYTEST_README]
    assert "The pytest framework supports functional testing." in events[-1].text
    assert _PYTEST_README in events[-1].text and _CLICK_README not in events[-1].text


@pytest.mark.parametrize(
    "second",
    [
        f"这是一个裸网址 {_PYTEST_README}",
        f"只有代码示例 `[pytest]({_PYTEST_README})`",
        f"```markdown\npytest 支持测试。 [pytest]({_PYTEST_README})\n```",
        f"> pytest 支持测试。 [pytest]({_PYTEST_README})",
        f"<!-- pytest 支持测试。 [pytest]({_PYTEST_README}) -->",
        f"这两个链接放在同一段。 [pytest]({_PYTEST_README}) [Click]({_CLICK_README})",
        f"重复同一个来源。 [Click]({_CLICK_README})",
        f"- [pytest]({_PYTEST_README})",
        f"网址文字和目标不一致。 [{_CLICK_README}]({_PYTEST_README})",
        f"[pytest]({_PYTEST_README})",
    ],
)
def test_ordinal_prose_does_not_guess_from_ambiguous_or_nonprose_links(second):
    first = _PROSE_RESEARCH_ANSWER.partition("\n\n")[0]
    assert not previous_item_url(_ORDINAL_QUOTE, f"{first}\n\n{second}")


@pytest.mark.parametrize(
    "separator",
    [
        "  - [嵌套条目](https://example.com)",
        "    - [深层条目](https://example.com)",
        "这里改用另一段。[引用](https://example.com)",
        "- 没有引用，不能跳过这一项",
        "- [两个引用](https://example.com) [同时引用 Click](" + _CLICK_README + ")",
        "- [重复引用 Click](" + _CLICK_README + ")",
    ],
)
def test_ordinal_flat_bullets_decline_nested_uncited_or_mixed_items(separator):
    first, _, second = _BULLET_RESEARCH_ANSWER.partition("\n")
    assert not previous_item_url(_ORDINAL_QUOTE, f"{first}\n{separator}\n{second}")


@pytest.mark.parametrize(
    "prompt",
    [
        "只在 GitHub 搜索「pallets/click」，做深度研究。只允许读一份 README，"
        "只打开搜索结果中最相关的一个仓库。用一句话解释用途并引用。",
        "只在 GitHub 搜索「pallets/click」，做深度研究。只允许读一份 README，"
        "只打开搜索结果中最相关的一个仓库。用一句话解释用途并引用。不要读或引用第二个。",
        "只在 GitHub 深度搜索「pallets/click」。先搜索再读最相关项目的 README，"
        "一句话说明 Click 的用途并引用原文，不要查别站。",
    ],
)
async def test_only_one_github_readme_ranks_exact_plus_keeps_second_out(prompt):
    target, distractor = _CLICK_README, "https://github.com/another/click"
    dispatched = []

    def search(args):
        dispatched.append(("search", args["query"]))
        return json.dumps(
            {
                "items": [{"url": distractor}, {"url": target}],
                "degraded": True,
                "scope_complete": False,
            }
        )

    def read(args):
        dispatched.append(("read", args["url"]))
        return document(args["url"], "readme")

    answer = f"Click 资料中的用途说明。[来源 1]({target})"
    events = await run(
        Model(LLMResponse(content=answer)),
        [
            Tool("search_platform_content", "", search),
            Tool("read_content", "", read),
            Tool("search_web", "", lambda _: pytest.fail("alternate source")),
        ],
        prompt,
    )
    assert dispatched == [("search", "pallets/click"), ("read", target)]
    assert events[-1].text == answer


@pytest.mark.parametrize("failed", (False, True))
async def test_supplemental_search_ban_preserves_one_literal_online_request_and_true_gap(failed):
    literal = "obczzqnohit20261218ax53"
    query = (
        f"另一个问题。只在 GitHub 搜索「{literal}」，核对有没有这个项目。"
        "没命中就说没有找到，不要上网补搜或换关键词。"
    )
    assert source_scope(query).platforms == ("github",)
    assert source_scope(query + "不要联网。").local == "collected"
    assert source_scope(f"搜索「{literal}」，不要上网补搜。").local == "collected"
    calls = []

    def search(args):
        calls.append(args)
        if failed:
            raise ValueError("no connection")
        return json.dumps({"items": [], "scope_complete": True, "affirmative_empty": True})

    events = await run(
        Model(),
        [
            Tool("search_platform_content", "", search),
            Tool("read_content", "", lambda _: pytest.fail("unobserved read")),
            Tool("search_local_content", "", lambda _: pytest.fail("local downgrade")),
            Tool("search_web", "", lambda _: pytest.fail("supplemental search")),
        ],
        query,
    )
    assert [(x["platform"], x["query"]) for x in calls] == [("github", literal)]
    assert ("没有找到" if not failed else "无法判断") in events[-1].text
    assert "GitHub" in events[-1].text and "不存在" not in events[-1].text


@pytest.mark.parametrize(
    "prior,expected",
    [
        (f"来源 1: 项目甲。[查看原文]({A})\n来源 2: 项目乙。[查看原文]({B})", B),
        (f"来源 1: 项目甲。[原文]({A})\n来源 3: 项目乙。[原文]({B})", ""),
        (f"来源 1: 项目甲。[原文]({A})\n来源 2: 项目乙。[原文]({A})", ""),
        (f"来源 1: 项目甲。[原文]({A})\n- [另一个项目]({B})", ""),
        (f"来源 1: 项目甲。[原文]({A})\n```md\n来源 2: 项目乙。[原文]({B})\n```", ""),
    ],
)
def test_numbered_source_label_requires_distinct_contiguous_observed_citations(prior, expected):
    assert previous_item_url(_ORDINAL_QUOTE, prior) == expected


async def test_keyword_single_read_boundary_denies_unobserved_tools_and_capped_miss():
    from openbiliclaw.agent.research_turn import ResearchTurn

    search = AsyncMock(
        return_value=json.dumps(
            {
                "items": [{"url": "https://github.com/other/click"}],
                "scope_complete": False,
                "terminal_evidence": "search_capped",
                "degraded": True,
            }
        )
    )
    never = AsyncMock(side_effect=AssertionError("outside single lookup"))
    prompt = "只在 GitHub 搜索「pallets/click」。只允许读一份 README。"
    state = ResearchTurn(
        prompt,
        ToolRegistry(
            [
                Tool("search_platform_content", "", search),
                Tool("read_content", "", never),
                Tool("search_web", "", never),
                Tool("search_local_content", "", never),
            ]
        ),
    )
    jump = await state.dispatch("read_content", {"url": _CLICK_README})
    assert not jump.ok and jump.error == "source_scope"
    change = await state.dispatch(
        "search_platform_content", {"platform": "github", "query": "other"}
    )
    assert not change.ok and change.error == "source_scope"
    name, args = state.next_batch(10)[0]
    result = await state.dispatch(name, args)
    state.observe(name, args, result)
    assert "无法判断" in state.early_answer() or "未能确认" in state.early_answer()
    assert "没有找到" not in state.early_answer()
    blocked = await state.dispatch("read_content", {"url": "https://github.com/other/click"})
    assert not blocked.ok
    assert not (await state.dispatch("search_platform_content", args)).ok
    assert not (await state.dispatch("search_web", {"query": "pallets/click"})).ok
    assert not (await state.dispatch("search_local_content", {"query": "pallets/click"})).ok
    never.assert_not_awaited()
    search.assert_awaited_once()


async def test_blanket_offline_never_infers_online_absence_from_local_empty():
    from openbiliclaw.agent.research_turn import ResearchTurn

    query = "只在 GitHub 搜索「pallets/click」。不要上网补搜；不要联网。"
    never = AsyncMock(
        side_effect=AssertionError("offline should not check online or infer absence")
    )
    tools = [
        Tool("search_local_content", "", never),
        Tool("read_content", "", never),
        Tool("search_platform_content", "", never),
    ]
    events = await run(Model(), tools, query)
    assert "没有进行 GitHub 在线检索" in events[-1].text
    assert "不存在" not in events[-1].text and "没有找到" not in events[-1].text
    never.assert_not_awaited()
    assert ResearchTurn(query, ToolRegistry(tools)).sources.local == "collected"


@pytest.mark.parametrize(
    "claim,original,unsupported",
    [
        (
            "Click 创建简单命令行应用程序的HTTP路由。",
            "Click creates command line interfaces.",
            True,
        ),
        ("Click 是一个Web应用框架。", "Click creates command line interfaces.", True),
        ("该项目提供 HTTP 路由。", "This package does not provide HTTP routing.", True),
        ("该项目不提供 HTTP 路由。", "This package does not provide HTTP routing.", False),
        ("该项目提供 HTTP 路由。", "This package provides HTTP routing.", False),
        ("该项目是 Web 应用框架。", "This is a web application framework.", False),
        ("Click 用于创建命令行界面。", "Click creates command line interfaces.", False),
    ],
)
def test_specific_web_capability_has_literal_support_and_polarity(claim, original, unsupported):
    from openbiliclaw.agent.research_claims import claim_gap

    assert bool(claim_gap(f"{claim}[原文]({A})", {A: original})) is unsupported
    if unsupported:
        other = "This is a Web application framework and provides HTTP routing."
        assert claim_gap(f"{claim}[原文]({A})", {A: original, B: other})
