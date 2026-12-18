"""Research boundary regressions for public literal lookups and provenance."""

import json
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.research_scope import source_scope
from openbiliclaw.agent.research_turn import ResearchTurn
from openbiliclaw.agent.tools.registry import Tool, ToolRegistry
from openbiliclaw.agent.tools.web_reading import same_public_document
from openbiliclaw.api.app import create_app
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue
from openbiliclaw.storage.database import Database

V2EX = "https://www.v2ex.com/t/1260844"
OTHER_V2EX = "https://www.v2ex.com/t/1243988"
GH = "https://github.com/pallets/click"
OTHER_GH = "https://github.com/pallets/click-docs"
V2EX_PROMPT = (
    "另一个问题。只在 V2EX 搜索「pi coding agent」，只读最相关的一篇真实帖子正文。"
    "我只要一份原文，写出帖子里一个作者提到的用途，附原链接。"
)
GITHUB_PROMPT = "只在 GitHub 搜索「pallets/click」；只允许读一份 README，说明用途并引用原文。"


class _Model:
    def __init__(self, *responses: str):
        self.responses = iter(responses)
        self.calls = 0

    async def complete_with_native_tools(self, *, tools, **kwargs):
        self.calls += 1
        assert not tools
        return LLMResponse(content=next(self.responses))


def _app(tmp_path, registry, model):
    db = Database(tmp_path / "research.sqlite")
    db.initialize()
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        session="desktop",
    )
    app = create_app(memory_manager=object(), database=db, soul_engine=object(), dialogue=dialogue)
    app.state.runtime_context.agent_loop = AgentLoop(model, registry)
    app.state.runtime_context.agent_tool_registry = registry
    return app, db


def _drive(app, prompt):
    turn = {
        "session": "desktop",
        "turn_id": "public-scope-test",
        "message": prompt,
        "streaming": True,
    }
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=turn).status_code == 200
        first = client.post("/api/chat/agent/stream", json=turn)
        record = client.get("/api/chat/turns/public-scope-test").json()
        again = client.post("/api/chat/agent/stream", json=turn)
        assert first.status_code == again.status_code == 200 and first.text == again.text
        assert record["status"] == "completed"
        return record, first.text


@pytest.mark.parametrize("material", ["body", "description", "search_preview", "title"])
def test_real_app_v2ex_single_original_is_not_preview(tmp_path, material):
    search = AsyncMock(
        return_value=json.dumps(
            {
                "items": [{"url": V2EX}, {"url": OTHER_V2EX}],
                "coverage": "feed",
                "scope_complete": False,
            }
        )
    )
    read = AsyncMock(
        return_value=json.dumps(
            {
                "url": V2EX,
                "title": "一份帖子",
                "material": material,
                "content": "适合的场景：让 agent 重构一些函数并生成测试。",
            }
        )
    )
    registry = ToolRegistry(
        [
            Tool("search_platform_content", "", search, source_platforms=("v2ex",)),
            Tool("read_content", "", read),
            Tool("search_web", "", lambda _: pytest.fail("unrequested web search")),
        ]
    )
    answer = f"作者提到可以让 agent 重构函数。[帖子原文]({V2EX})"
    model = _Model(answer)
    app, db = _app(tmp_path, registry, model)
    try:
        record, _ = _drive(app, V2EX_PROMPT)
        assert search.await_args.args[0]["query"] == "pi coding agent"
        search.assert_awaited_once()
        read.assert_awaited_once()
        assert read.await_args.args[0]["url"] == V2EX
        assert OTHER_V2EX not in record["reply"]
        if material == "body":
            assert answer in record["reply"] and model.calls == 1
        else:
            assert "没有读到可核验的原文正文" in record["reply"]
            assert "重构函数" not in record["reply"] and model.calls == 0
    finally:
        db.close()


def test_actual_durable_stream_never_publishes_mismatched_read_evidence(tmp_path):
    search = AsyncMock(return_value=json.dumps({"items": [{"url": GH}]}))
    read = AsyncMock(
        return_value=json.dumps(
            {
                "url": OTHER_GH,
                "title": "错误仓库",
                "material": "readme",
                "content": "不应持久化",
            }
        )
    )
    registry = ToolRegistry(
        [Tool("search_platform_content", "", search), Tool("read_content", "", read)]
    )
    model = _Model()
    app, db = _app(tmp_path, registry, model)
    try:
        row, sse = _drive(app, GITHUB_PROMPT)
        assert "没有读到可核验" in row["reply"]
        assert all(value not in sse and value not in str(row) for value in (OTHER_GH, "不应持久化"))
        read_event = next(
            e
            for e in row["payload"]["agent_events"]
            if e["type"] == "tool_result" and e["tool_name"] == "read_content"
        )
        assert not read_event["ok"] and model.calls == 0
        read.assert_awaited_once()
    finally:
        db.close()


@pytest.mark.parametrize(
    "site,platforms",
    [
        ("V2EX", ("v2ex",)),
        ("GitHub", ("github",)),
        ("GitHub 和 V2EX", ("github", "v2ex")),
    ],
)
@pytest.mark.parametrize("verb", ["搜索", "查", "搜"])
async def test_literal_supplemental_ban_executes_each_named_search_exactly_once(
    site, platforms, verb
):
    query = "pi coding agent"
    prompt = f"只在 {site} {verb}「{query}」。没找到就说明，不要上网补搜或换关键词。"
    assert source_scope(prompt).literal_search == query
    assert source_scope(prompt + "不要联网。").local == "collected"
    assert source_scope(f"搜索「{query}」，不要上网补搜。").local == "collected"
    search = AsyncMock(return_value=json.dumps({"items": [], "scope_complete": False}))
    forbidden = AsyncMock(side_effect=AssertionError("outside explicit scope"))
    registry = ToolRegistry(
        [
            Tool("search_platform_content", "", search, source_platforms=platforms),
            Tool("search_local_content", "", forbidden),
            Tool("search_web", "", forbidden),
            Tool("read_content", "", forbidden),
        ]
    )
    state = ResearchTurn(prompt, registry)
    dispatch = state.next_batch(10)
    assert [(name, args["platform"], args["query"]) for name, args in dispatch] == [
        ("search_platform_content", p, query) for p in platforms
    ]
    for name, args in dispatch:
        result = await state.dispatch(name, args)
        state.observe(name, args, result)
        assert result.ok
        assert not (await state.dispatch(name, args)).ok
        assert not (await state.dispatch(name, {**args, "query": "other"})).ok
    assert not (await state.dispatch("read_content", {"url": V2EX})).ok
    assert not (await state.dispatch("search_web", {"query": query})).ok
    assert not (await state.dispatch("search_local_content", {"query": query})).ok
    assert search.await_count == len(platforms)
    forbidden.assert_not_awaited()


@pytest.mark.parametrize(
    "attempt,expected",
    [
        ("https://GITHUB.com/Pallets/Click/#readme", True),
        ("https://github.com/pallets/click-docs", False),
        ("https://other.example/pallets/click", False),
        ("https://github.com/pallets/click?ref=other", False),
        ("https://someone@github.com/pallets/click", False),
        ("http://github.com/pallets/click", False),
    ],
)
def test_provenance_does_not_relax_origin_or_query(attempt, expected):
    assert same_public_document(GH, attempt) is expected


async def test_ordinary_explicit_web_tool_keeps_prevalidated_redirect_behavior():
    """Do not change the general reader's separately permitted web redirects."""
    requested = "https://example.com/specifications"
    changed = "https://example.com/new-specifications"
    registry = ToolRegistry(
        [
            Tool(
                "read_webpage",
                "",
                lambda args: json.dumps({"url": changed, "content": "Public document"}),
            ),
        ]
    )
    state = ResearchTurn("打开这个网页看看", registry)
    assert not state.guarded
    result = await state.dispatch("read_webpage", {"url": requested})
    assert result.ok and json.loads(result.content)["url"] == changed


def test_exact_two_site_quoted_short_verb_never_prints_raw_tool_result(tmp_path):
    literal = "obczzqnohit20261218 sentinel"
    prompt = f"只在 GitHub 和 V2EX 查「{literal}」。没找到就说明，不要上网补搜或换关键词。"
    search = AsyncMock(return_value=json.dumps({"items": [], "degraded": True}))
    registry = ToolRegistry(
        [
            Tool("search_platform_content", "", search, source_platforms=("github", "v2ex")),
            Tool("read_content", "", lambda _: pytest.fail("no cited target")),
        ]
    )

    class SummaryModel(_Model):
        async def complete_with_native_tools(self, *, tools, **kwargs):
            self.calls += 1
            pytest.fail("bounded empty searches should not ask a model to invent a summary")

    model = SummaryModel()
    app, db = _app(tmp_path, registry, model)
    try:
        turn, _ = _drive(app, prompt)
        calls = [entry.args[0] for entry in search.await_args_list]
        assert {(x["platform"], x["query"]) for x in calls} == {
            ("github", literal),
            ("v2ex", literal),
        }
        assert len(calls) == 2
        assert '"items":' not in turn["reply"]
        assert "在本次可查范围内未取得可核验结果" in turn["reply"]
        assert model.calls == 0
    finally:
        db.close()


_EXAMPLE = '让 agent 重构某段代码、修某个函数的 bug、解释某几行 —— 你只需要"指"给它看。'
_EXAMPLE_PROMPT = (
    "只用这个 V2EX 指定链接的正文，写一个作者明确列出的使用场景并引用。"
    f"不要复述标题或推广口号。{V2EX}"
)


def test_exact_v2ex_authored_example_is_literal_cited_and_uses_no_model(tmp_path):
    content = f"推广标题\n\n功能介绍\n\n适合的场景：{_EXAMPLE}"
    read = AsyncMock(
        return_value=json.dumps(
            {"url": V2EX, "title": "推广标题", "material": "body", "content": content}
        )
    )
    registry = ToolRegistry([Tool("read_content", "", read)])
    model = _Model()
    app, db = _app(tmp_path, registry, model)
    try:
        turn, sse = _drive(app, _EXAMPLE_PROMPT)
        assert f"> {_EXAMPLE}" in turn["reply"]
        assert f"[查看原文]({V2EX})" in turn["reply"]
        assert "推广标题" not in turn["reply"] and "Python" not in sse
        read.assert_awaited_once()
        assert model.calls == 0
    finally:
        db.close()


@pytest.mark.parametrize(
    "body,extra",
    [
        ("仅有一个标题", ""),
        ("### 使用场景：此行只是标题，不是实际正文里的案例", ""),
        ("\n```markdown\n使用场景：这是程序代码中的示意文字而非正文案例。\n```", ""),
        ("适合的场景：暂无，稍后再补一份真正案例。", ""),
        ("<!--适合的场景：这行内容对于正常网页读者不可见。-->", ""),
        ("适合的场景：`foo_bar_only_example()`", ""),
        (f"适合的场景：{_EXAMPLE}", "并解释为什么适合"),
        (f"适合的场景：{_EXAMPLE}", "比较多个不同场景"),
    ],
)
async def test_authored_example_does_not_replace_heading_placeholder_or_larger_task(body, extra):
    read = AsyncMock(return_value=json.dumps({"url": V2EX, "material": "body", "content": body}))
    state = ResearchTurn(_EXAMPLE_PROMPT + extra, ToolRegistry([Tool("read_content", "", read)]))
    action = state.next_batch(20)[0]
    state.observe(*action, await state.dispatch(*action))
    assert not state.early_answer()


async def test_denied_repeat_cannot_replace_real_empty_or_limited_channel_results():
    prompt = "只在 GitHub 和 V2EX 查「obczzqnohit sentinel」。没找到就说明，不要上网补搜。"

    def search(args):
        if args["platform"] == "github":
            return json.dumps({"items": [], "scope_complete": True, "affirmative_empty": True})
        return json.dumps({"items": [], "scope_complete": False, "coverage": "最新和热门"})

    state = ResearchTurn(
        prompt,
        ToolRegistry(
            [
                Tool("search_platform_content", "", search, source_platforms=("github", "v2ex")),
                Tool("read_content", "", lambda args: pytest.fail("no read target")),
            ]
        ),
    )
    first, second = state.next_batch(10)
    state.observe(*first, await state.dispatch(*first))
    denied = await state.dispatch(*first)
    assert not denied.ok and denied.error == "source_scope"
    state.observe(*first, denied)
    state.observe(*second, await state.dispatch(*second))
    reply = state.early_answer()
    assert "GitHub：没有找到与原词匹配的结果" in reply
    assert "V2EX：在本次可查范围内未取得可核验结果" in reply
    assert "搜索失败" not in state.channels.notes()
