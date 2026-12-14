"""Separate actual upstream evidence from authentication guesses in chat."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.agent.research_turn import ResearchTurn
from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
from openbiliclaw.agent.tools.research_sources import ExtensionResearchSearch
from openbiliclaw.agent.tools.research_tools import ResearchSourceError
from openbiliclaw.config import Config
from openbiliclaw.sources.x_client import XAuthError, XBlockedError, XRateLimitError
from openbiliclaw.storage.database import Database


@pytest.fixture
def library(tmp_path):
    db = Database(tmp_path / "access.db")
    db.initialize()
    yield db
    db.close()


@pytest.mark.parametrize(
    ("source", "raw", "expected"),
    [
        ("zhihu", "zhihu_login_required", "login_required"),
        ("zhihu", "zhihu_verification_required", "verification_required"),
        ("zhihu", "zhihu_rate_limited", "rate_limited"),
        ("reddit", "http_403", "access_blocked"),
        ("reddit", "reddit_access_blocked", "access_blocked"),
        ("reddit", "reddit_request_timeout", "timeout"),
        ("linuxdo", "linuxdo_rate_limited", "rate_limited"),
        ("linuxdo", "linuxdo_network_error", "network_error"),
        ("linuxdo", "linuxdo_request_timeout", "timeout"),
        ("linuxdo", "linuxdo_upstream_unavailable", "upstream_unavailable"),
        ("xiaohongshu", "xhs_rate_limited", "rate_limited"),
        ("douyin", "captcha_required", "verification_required"),
        ("douyin", "search_navigation_failed", "navigation_failed"),
        ("douyin", "api_rate_limited", "rate_limited"),
        ("zhihu", "task_timeout", "timeout"),
        ("douyin", "sendMessage_failed: redact-this", "disconnected"),
        ("douyin", "http_429", "rate_limited"),
        ("douyin", "redact-this-login_required", "unavailable"),
    ],
)
async def test_extension_search_failures_keep_evidence_but_never_raw_payload(
    library, source, raw, expected
):
    from openbiliclaw.agent.tools.research_sources import _QUEUES

    queue_cls, _, event = _QUEUES[source]
    queue = queue_cls(library)
    table = {"douyin": "dy", "xiaohongshu": "xhs"}.get(source, source) + "_tasks"

    async def deliver(message):
        assert message["type"] == event
        current = library.conn.execute(f"SELECT id FROM {table} WHERE status='pending'").fetchone()
        queue.fail(current[0], error=raw)

    provider = ExtensionResearchSearch(
        source,
        library,
        Config(),
        SimpleNamespace(is_present=lambda _: True),
        SimpleNamespace(publish=deliver),
    )
    turn = ResearchTurn(
        "跨平台研究",
        build_agent_tool_registry(
            AgentToolContext(database=library, research_backends=(provider,))
        ),
    )
    name = "search_platform_content"
    args = {"platform": source, "query": "AI"}
    result = await turn.dispatch(name, args)
    assert not result.ok and result.reason == expected
    turn.observe(name, args, result)
    assert "redact-this" not in result.content
    if expected != "unavailable":
        assert turn.channels.restricted_access(source)
    if expected != "login_required":
        assert "需要登录" not in turn.channels.summary(name, args)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (XAuthError, "login_required"),
        (XBlockedError, "access_blocked"),
        (XRateLimitError, "rate_limited"),
    ],
)
async def test_native_x_error_state_is_not_lost(library, error, expected):
    from openbiliclaw.discovery.inspiration_provider import XPlatformSearchBackend

    client = SimpleNamespace(search=AsyncMock(side_effect=error("must-not-leak")))
    t = ResearchTurn(
        "跨平台研究，在 X 搜索 AI",
        build_agent_tool_registry(
            AgentToolContext(database=library, research_backends=(XPlatformSearchBackend(client),))
        ),
    )
    name, args = t.next_action()
    result = await t.dispatch(name, args)
    t.observe(name, args, result)
    assert result.reason == expected and "must-not-leak" not in result.content
    assert t.next_action()[0] == "search_local_content"
    assert (await t.dispatch(name, args)).reason == expected
    assert client.search.await_count == 1


async def test_x_search_endpoint_404_is_not_an_empty_result_or_expired_session(
    library, monkeypatch
):
    from twitter_cli.client import TwitterAPIError

    from openbiliclaw.discovery.inspiration_provider import XPlatformSearchBackend
    from openbiliclaw.sources.x_client import XClient

    def removed(*args, **kwargs):
        raise TwitterAPIError(404, "must-not-leak")

    client = XClient(cookie="auth_token=a; ct0=b")
    monkeypatch.setattr(client, "_raw_search", removed)
    t = ResearchTurn(
        "跨平台研究，在 X 搜索 AI",
        build_agent_tool_registry(
            AgentToolContext(database=library, research_backends=(XPlatformSearchBackend(client),))
        ),
    )
    name, args = t.next_action()
    result = await t.dispatch(name, args)
    t.observe(name, args, result)
    assert result.reason == "endpoint_unavailable"
    assert "搜索接口不可用" in t.channels.summary(name, args)
    assert "must-not-leak" not in result.content
    assert t.next_action()[0] == "search_local_content"


@pytest.mark.parametrize(
    ("body", "description", "chosen"),
    [
        ("", "AI 公开简介", "description"),
        ("", "", None),
        ("", "AI 视频", None),
        ("内容", "AI 公开简介", "snapshot"),
    ],
)
async def test_history_prefers_body_over_description_and_never_reads_a_title(
    library, body, description, chosen
):
    library.cache_content(
        "douyin:1111",
        source_platform="douyin",
        content_id="1111",
        title="AI 视频",
        content_url="https://www.douyin.com/video/1111",
        description=description,
    )
    if body:
        library.cache_content(
            "douyin:2222",
            source_platform="douyin",
            content_id="2222",
            title="AI 视频",
            content_url="https://www.douyin.com/video/2222",
            body_text=body,
        )

    async def blocked(*args, **kwargs):
        raise ResearchSourceError("验证", "verification_required")

    t = ResearchTurn(
        "跨平台研究，在抖音搜索 AI",
        build_agent_tool_registry(
            AgentToolContext(
                database=library,
                research_backends=(SimpleNamespace(platform="douyin", search=blocked),),
            )
        ),
    )
    reads = []
    while task := t.next_action():
        name, args = task
        result = await t.dispatch(name, args)
        t.observe(name, args, result)
        if name == "read_content":
            assert args["scope"] == "collected"
            reads.append(json.loads(result.content))
    if chosen:
        assert len(reads) == 1 and reads[0]["material"] == chosen
        assert "历史" in reads[0]["provenance"] and "未能在线核实" in reads[0]["gap"]
        assert "历史" in t.partial()
        assert not any(d.primary for d in t.materials.values())
    else:
        assert not reads and "仅标题" in t.partial()


@pytest.mark.parametrize("claim", [True, False])
async def test_queue_and_execution_have_distinct_deadlines(library, monkeypatch, claim):
    from openbiliclaw.agent.tools import research_sources
    from openbiliclaw.sources.dy_tasks import DyTaskQueue

    queue = DyTaskQueue(library)
    monkeypatch.setattr(research_sources, "_CLAIM_WAIT", 0.08)
    monkeypatch.setattr(research_sources, "_POLL_INTERVAL", 0.005)
    assert research_sources._execution_wait("douyin", {}) >= 180
    reply = None

    async def respond(task_id):
        await asyncio.sleep(0.12)
        queue.fail(task_id, error="search_navigation_failed")

    async def deliver(message):
        nonlocal reply
        if claim:
            task = queue.next_pending()
            reply = asyncio.create_task(respond(task["id"]))

    bridge = ExtensionResearchSearch(
        "douyin",
        library,
        Config(),
        SimpleNamespace(is_present=lambda _: True),
        SimpleNamespace(publish=deliver),
    )
    t = ResearchTurn(
        "跨平台研究，在抖音搜索 AI",
        build_agent_tool_registry(AgentToolContext(database=library, research_backends=(bridge,))),
    )
    name, args = t.next_action()
    result = await asyncio.wait_for(t.dispatch(name, args), 1.0)
    if reply:
        await reply
    t.observe(name, args, result)
    assert not result.ok and result.reason == ("navigation_failed" if claim else "timeout")
    assert library.conn.execute("select status from dy_tasks").fetchone()[0] == "failed"
    assert t.next_action()[0] == "search_local_content"


@pytest.mark.parametrize("use_url", [False, True])
async def test_archive_followup_stays_unverified_for_any_hit_or_offset(library, use_url):
    """A second hit selected by the model must not become a second live source."""
    urls = {}
    for key in ("1111", "2222", "3333"):
        urls[key] = f"https://www.zhihu.com/question/{key}"
        library.cache_content(
            f"zhihu:{key}",
            source_platform="zhihu",
            content_id=key,
            title="Blender",
            content_url=urls[key],
            body_text="Stored body" if key != "3333" else "",
        )

    async def blocked(*args, **kwargs):
        raise ResearchSourceError("站点限制访问", "access_blocked")

    backend = SimpleNamespace(platform="zhihu", search=blocked)
    t = ResearchTurn(
        "跨平台研究，在知乎搜索 Blender",
        build_agent_tool_registry(AgentToolContext(database=library, research_backends=(backend,))),
    )
    while task := t.next_action():
        name, args = task
        result = await t.dispatch(name, args)
        t.observe(name, args, result)
    assert len(t.materials) == 1
    for key, kind in [("2222", "snapshot"), ("3333", "title")]:
        identity = {"url": urls[key]} if use_url else {"item_key": f"zhihu:{key}"}
        args = {**identity, "scope": "collected", "offset": 1}
        result = await t.dispatch("read_content", args)
        assert result.ok
        t.observe("read_content", args, result)
        row = json.loads(result.content)
        assert row["material"] == kind
        assert "未能在线核实" in row["gap"]
        if kind == "title":
            assert "标题" in row["provenance"]
    assert not any(doc.primary for doc in t.materials.values())
    assert t.citation_guide() == ""


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "login_required"),
        (403, "access_blocked"),
        (404, "endpoint_unavailable"),
        (429, "rate_limited"),
        (503, "upstream_unavailable"),
    ],
)
async def test_http_search_failures_report_status_without_request_details(status, reason):
    import httpx

    async def rejected(*args, **kwargs):
        request = httpx.Request("GET", "https://example.org/search?q=private-text")
        httpx.Response(status, request=request).raise_for_status()

    backend = SimpleNamespace(platform="github", search=rejected)
    t = ResearchTurn(
        "跨平台研究，在 GitHub 搜索 Blender",
        build_agent_tool_registry(AgentToolContext(research_backends=(backend,))),
    )
    name, args = t.next_action()
    result = await t.dispatch(name, args)
    assert not result.ok and result.reason == reason
    assert "private-text" not in result.content


async def test_v2ex_reuses_only_successful_identical_bounded_search_within_turn():
    import httpx

    search = AsyncMock(side_effect=[httpx.ConnectError("offline"), [], [], [], []])
    backend = SimpleNamespace(platform="v2ex", search=search)
    tools = build_agent_tool_registry(AgentToolContext(research_backends=(backend,)))
    question = "只查 V2EX，深度搜索「示例」"
    turn = ResearchTurn(question, tools)
    name, args = turn.next_action()

    async def run(state, params):
        result = await state.dispatch(name, params)
        state.observe(name, params, result)
        return result

    failure = await run(turn, args)
    assert not failure.ok and failure.reason == "network_error"
    good = await run(turn, args)
    assert good.ok and "最新和热门" in good.content
    duplicate = await run(turn, dict(reversed(list(args.items()))))
    assert duplicate.ok and good.content == duplicate.content
    assert "复用本轮结果" in turn.channels.summary(name, args)
    assert search.await_count == 2
    assert (await run(turn, dict(args, extra=True))).error == "invalid_arguments"
    assert (await run(turn, dict(args, limit=1))).ok
    assert (await run(turn, dict(args, query="其他"))).ok
    assert search.await_count == 4
    assert (await run(ResearchTurn(question, tools), args)).ok
    assert search.await_count == 5
    excluded = ResearchTurn("只查 GitHub 和 V2EX，排除 V2EX，深度搜索「示例」", tools)
    assert (await excluded.dispatch(name, args)).error == "source_scope"
    assert search.await_count == 5


async def test_cached_v2ex_result_never_overrides_a_later_cooldown():
    from openbiliclaw.discovery.inspiration_provider import PlatformSearchOutcome

    search = AsyncMock(
        side_effect=[
            PlatformSearchOutcome(degraded=True),
            [],
            ResearchSourceError("wait", "rate_limited"),
        ]
    )
    backend = SimpleNamespace(platform="v2ex", search=search)
    tools = build_agent_tool_registry(AgentToolContext(research_backends=(backend,)))
    state = ResearchTurn("只查 V2EX，深度搜索「示例」", tools)
    name, args = state.next_action()
    for params in [args, args, dict(args, query="其他")]:
        state.observe(name, params, await state.dispatch(name, params))
    blocked = await state.dispatch(name, args)
    assert not blocked.ok and blocked.reason == "rate_limited"
    assert search.await_count == 3
