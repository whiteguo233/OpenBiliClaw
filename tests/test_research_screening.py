"""#282: honest source data and deterministic filters in the native chat loop."""

import json
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.research_screening import ResearchScreening
from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
from openbiliclaw.discovery.inspiration_provider import BilibiliPlatformSearchBackend
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.sources.research_signals import count, engagement, promotion

A = "https://www.bilibili.com/video/BV1234567890"
B = "https://www.bilibili.com/video/BV1234567891"
C = "https://www.bilibili.com/video/BV1234567892"
QUESTION = "深度研究：仅在B站搜索「剪辑教程」，显示互动量，按播放量排序并标注疑似软广"


@pytest.mark.parametrize("value", [True, None, "-1", "2.5W", "1.2K views", "hidden", {}])
def test_unavailable_counts_never_become_zero(value):
    assert count(value) is None


def test_native_counts_preserve_zero_and_do_not_equate_platform_semantics():
    assert engagement("bilibili", {"play": "1,234", "like": 0, "video_review": 23}) == {
        "views": 1234,
        "likes": 0,
        "danmaku": 23,
    }
    assert engagement("youtube", {"viewCountText": {"runs": [{"text": "1,234 views"}]}}) == {
        "views": 1234
    }
    assert engagement("reddit", {"score": -2, "num_comments": 0, "ups": 6}) == {
        "score": -2,
        "comments": 0,
    }
    assert engagement("zhihu", {"voteup_count": 7}) == {"upvotes": 7}
    # Existing browser transport aliases follows and answer counts onto
    # favorites/comments. Do not reuse those ambiguous counts in research.
    assert engagement(
        "zhihu_extension", {"voteup": 0, "favorite_count": 15, "comment_count": 2}
    ) == {"upvotes": 0}


@pytest.mark.parametrize(
    "text",
    [
        "本视频不是品牌赞助。",
        "如何用优惠码 AB123 判断广告？",
        "「本期视频由甲厂赞助」是虚构案例。",
        "不要使用优惠码 CLEAR20。",
        "评论区有人留言：使用优惠码 CLEAR20。",
        "一位读者说：使用优惠码 CLEAR20。",
        "我看到一句广告‘优惠’，它是「使用优惠码 CLEAR20」。",
        "平台广告规则要求披露：本期视频由某品牌赞助。",
        'An article about ad policy cites "Use my code EXAMPLE".',
        "普通测评：点赞一百万，自费购买。",
    ],
)
def test_promotion_does_not_infer_authenticity_or_ads_from_unrelated_language(text):
    assert promotion(text, "作品简介", allow_disclosure=True) == {}


def test_promotion_requires_authored_evidence_for_explicit_disclosure():
    description = "本期视频由样例品牌独家赞助。欢迎观看。"
    assert promotion(description, "平台检索片段", allow_disclosure=False) == {}
    mark = promotion(description, "作品简介", allow_disclosure=True)
    assert mark == {
        "status": "disclosed",
        "quote": "本期视频由样例品牌独家赞助",
        "source": "作品简介",
    }
    assert promotion("使用优惠码 TEST20 下单。", "平台检索片段", allow_disclosure=False) == {
        "status": "possible",
        "quote": "使用优惠码 TEST20",
        "source": "平台检索片段",
    }


@pytest.mark.parametrize(
    "text, quote",
    [
        ("本期为故事分享。（本期视频由样例品牌赞助）", "本期视频由样例品牌赞助"),
        (
            "We compare two coffee grinders (This video is sponsored by Sample).",
            "This video is sponsored by Sample",
        ),
    ],
)
def test_parenthetical_disclosure_is_recognized_in_native_authored_text(text, quote):
    assert promotion(text, "平台原帖", allow_disclosure=True) == {
        "status": "disclosed",
        "quote": quote,
        "source": "平台原帖",
    }
    assert promotion(text, "平台检索片段", allow_disclosure=False) == {}


@pytest.mark.parametrize(
    "text",
    [
        "评述「广告样式（本期视频由样例品牌赞助）」而已",
        "评述「广告格式很长。继续引用（本期视频由样例品牌赞助）」而已",
        "广告政策示例（本期视频由样例品牌赞助）",
        "读者说：（本期视频由样例品牌赞助）",
        "分享一些经验（本期视频并非由样例品牌赞助）",
        "本视频没有商业合作（本期视频由样例品牌赞助）",
        "转录的他人字幕写道：（本期视频由样例品牌赞助）",
    ],
)
def test_parenthetical_examples_attributions_and_denials_are_not_disclosures(text):
    assert promotion(text, "作品简介", allow_disclosure=True) == {}


def test_only_observed_candidates_participate_and_urls_are_bound_to_platform():
    screen = ResearchScreening("播放至少1万，只看疑似软广，按播放量升序")
    good = {
        "engagement": {"views": 10_000},
        "promotion": {"status": "possible", "quote": "使用优惠码 ABC", "source": "平台检索片段"},
    }
    screen.record("bilibili", {"url": A, "title": "符合", "research_signals": good})
    screen.record("bilibili", {"url": B, "title": "未获取"})
    screen.record("bilibili", {"url": "https://example.org/evil", "title": "错平台"})
    result = screen.report()
    assert A in result and B not in result and "example.org" not in result
    assert "10,000" in result and "升序" in result and "无数据不参与" in result
    assert ResearchScreening("点赞大于100").minimums == {"likes": 101}
    assert ResearchScreening("点赞大于等于100").minimums == {"likes": 100}
    assert ResearchScreening("显示待办事项").active is False
    assert ResearchScreening("深度研究商业合作史").active is False


class OfflinePlanner:
    def __init__(self):
        self.calls = 0

    async def complete_with_native_tools(self, **_kwargs):
        self.calls += 1
        return LLMResponse(content="模型把所有高播放都说成了广告（不应传给用户）。")


def backend():
    return BilibiliPlatformSearchBackend(
        type(
            "BiliSearch",
            (),
            {
                "search": AsyncMock(
                    return_value=[
                        {"title": "剪辑教程 低播放", "arcurl": A, "play": 100, "favorites": 0},
                        {"title": "剪辑教程 高播放", "arcurl": B, "play": 9000, "video_review": 22},
                        {
                            "title": "剪辑教程 未知播放",
                            "arcurl": C,
                            "description": "使用优惠码 CLIP20。",
                        },
                    ]
                )
            },
        )(),
    )


async def test_search_and_native_detail_through_real_agent_loop():
    client = AsyncMock()
    high = {
        "title": "剪辑教程 高播放",
        "desc": "本视频由样例品牌赞助。",
        "stat": {"coin": 18, "view": 9010, "like": 0, "reply": 4},
    }
    client.get_video_view_data.side_effect = lambda bvid: (
        high if bvid == B.rsplit("/", 1)[-1] else {"title": "剪辑教程"}
    )
    source = backend()
    registry = build_agent_tool_registry(
        AgentToolContext(research_backends=(source,), research_bilibili=client)
    )
    planner = OfflinePlanner()
    messages = [
        event
        async for event in AgentLoop(planner, registry).run(
            system_instruction="",
            user_message=QUESTION,
        )
    ]
    assert planner.calls == 0
    search = [entry for entry in messages if entry.tool_name == "search_platform_content"]
    assert len([entry for entry in search if entry.type == "tool_call"]) == 1
    payload = json.loads(next(entry.text for entry in search if entry.type == "tool_result"))
    assert payload["items"][0]["research_signals"]["engagement"]["favorites"] == 0
    reply = messages[-1].text
    assert "本轮搜到的内容筛选" in reply and "不应传给用户" not in reply
    assert reply.index(B) < reply.index(A) < reply.index(C)
    assert "疑似推广" in reply and "CLIP20" in reply and "收藏 0" in reply
    # Exact URL resolves native Bili stat, leaving search-play and detail-play distinguishable.
    details = [
        event
        async for event in AgentLoop(OfflinePlanner(), registry).run(
            system_instruction="",
            user_message=f"只打开 {B}，显示互动量并标注疑似软广",
        )
    ]
    assert "作品详情" in details[-1].text
    assert "投币 18" in details[-1].text and "点赞 0" in details[-1].text
    assert "明确披露商业合作" in details[-1].text
    assert A not in details[-1].text and "没有推广证据不等于真实分享" in details[-1].text


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_screening_in_existing_chat_ui(tmp_path, monkeypatch, mobile):
    """Actual Chromium UI, FastAPI SSE and SQLite; only the inputs are fixtures."""
    import asyncio
    import socket
    import threading
    import time

    import uvicorn

    from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

    from .test_api_auth import _build_app

    playwright = pytest.importorskip("playwright.sync_api")
    app, db = _build_app(tmp_path, monkeypatch, enabled=False, password=None)
    model = OfflinePlanner()
    source = backend()
    source_search = source.search
    blocked = threading.Event()
    stopped = threading.Event()

    async def search(query, **kwargs):
        if query == "慢测试":
            blocked.set()
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()
        return await source_search(query, **kwargs)

    monkeypatch.setattr(source, "search", search)
    registry = build_agent_tool_registry(AgentToolContext(database=db, research_backends=(source,)))
    context = app.state.runtime_context
    context.agent_tool_registry = registry
    context.agent_loop = AgentLoop(model, registry)
    context.dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        database=db,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.03)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390 if mobile else 1250, "height": 900})
            chat = page.locator("#mobile-shell-tab-chat" if mobile else "#chatBtn")
            page.goto(base + ("/m/" if mobile else "/web/"))
            chat.click()
            page.locator("#chat-input" if mobile else "#chatInput").fill(
                QUESTION + "，排除疑似软广"
            )
            page.locator("#chat-send" if mobile else "#chatForm button[type=submit]").click()
            outcome = page.locator('strong:visible:text-is("本轮搜到的内容筛选")').first
            playwright.expect(outcome).to_be_visible(timeout=15000)
            playwright.expect(
                page.get_by_text("保留项不等于非广告", exact=False).first
            ).to_be_visible()
            playwright.expect(
                page.get_by_role("link", name="剪辑教程 高播放").first
            ).to_have_attribute("href", B)
            assert page.locator(f'.research-source-cards a[href="{C}"]').count() == 0
            rows = db.conn.execute(
                "SELECT reply FROM chat_turns WHERE status='completed' ORDER BY created_at DESC"
            ).fetchall()
            assert rows and B in rows[0][0] and C not in rows[0][0] and "弹幕 22" in rows[0][0]
            page.reload()
            chat.click()
            playwright.expect(outcome).to_be_visible()
            before_calls = model.calls
            # Same durable conversation, different order, no new platform read or model call.
            request = "沿用上一轮的推广筛选，只改成按播放升序。不要联网补查，用刚才的结果。"
            page.locator("#chat-input" if mobile else "#chatInput").fill(request)
            page.locator("#chat-send" if mobile else "#chatForm button[type=submit]").click()
            playwright.expect(
                page.get_by_text("沿用本会话上一轮取得的数据，未联网补查。", exact=False).first
            ).to_be_visible(timeout=12000)
            result = db.conn.execute(
                "SELECT reply FROM chat_turns WHERE message=? AND status='completed'", (request,)
            ).fetchone()[0]
            assert result.index(A) < result.index(B) and C not in result
            assert model.calls == before_calls
            if mobile:
                question = "仅在B站搜索「慢测试」，显示互动量"
                page.locator("#chat-input").fill(question)
                page.locator("#chat-send").click()
                assert blocked.wait(5)
                page.get_by_role("button", name="停止回复").click()
                label = page.get_by_text("回复已停止", exact=True)
                playwright.expect(label).to_be_visible()
                assert stopped.wait(5)
                page.reload()
                chat.click()
                playwright.expect(label).to_be_visible()
                assert (
                    db.conn.execute(
                        "SELECT status FROM chat_turns WHERE message=?", (question,)
                    ).fetchone()[0]
                    == "cancelled"
                )
                page.locator("#chat-input").fill(QUESTION + "，显示原链接")
                page.locator("#chat-send").click()
                playwright.expect(
                    page.get_by_role("link", name="剪辑教程 高播放").last
                ).to_be_visible()
            browser.close()
    finally:
        server.should_exit = True
        worker.join(timeout=5)


def test_unsupported_counts_and_approximate_values_are_not_invented():
    assert engagement("github", {"stargazers_count": 100, "like_count": 5}) == {}
    assert engagement("instagram", {"like_count": None}) == {}
    assert engagement("youtube", {"viewCountText": {"simpleText": "1.2K views"}}) == {}
    screening = ResearchScreening("显示互动量并标注疑似软广")
    screening.record("github", {"url": "https://github.com/org/project", "title": "Project"})
    reply = screening.report()
    assert "互动数据未取得" in reply and "推广证据不足" in reply
    assert "点赞 0" not in reply and "明确披露商业合作" not in reply


def test_gaps_report_distinct_unsupported_channels_without_cross_platform_sort():
    screen = ResearchScreening("按播放量排序")
    for i, (p, u) in enumerate(
        [
            ("bilibili", A),
            ("bilibili", B),
            ("youtube", "https://www.youtube.com/watch?v=abcdefghijk"),
        ]
    ):
        p = str(p)
        screen.record(
            p,
            {
                "url": u,
                "title": str(i),
                "research_signals": {
                    "engagement": {"views": i * 500},
                    "promotion": {},
                },
            },
        )
    reply = screen.report()
    assert reply.index(B) < reply.index(A) < reply.index("https://www.youtube.com/")
    assert "不做跨平台排名" in reply


def test_multiple_metric_conditions_are_anded():
    screen = ResearchScreening("点赞至少100，收藏超过200")
    for url, likes, saves in [(A, 100, 201), (B, 100, 200), (C, 99, 500)]:
        screen.record(
            "bilibili",
            {
                "url": url,
                "title": "材料",
                "research_signals": {
                    "engagement": {"likes": likes, "favorites": saves},
                },
            },
        )
    assert screen.filtered_urls() == [A]
    assert "同时满足" in screen.report()


def test_upper_range_equality_and_ties():
    urls = [f"https://www.v2ex.com/t/{i}" for i in range(6)]
    for query, expected in [
        ("回复不超过0", [0]),
        ("回复大于0且小于9", [2, 3, 4]),
        ("回复等于8", [2, 4]),
        ("回复在2到8", [2, 3, 4]),
        ("回复至少4且不超过0", []),
    ]:
        screen = ResearchScreening(query + "，按回复升序")
        for i, (url, n) in enumerate(zip(urls, [0, None, 8, 2, 8, 9], strict=True)):
            evidence = {"replies": n} if n is not None else {}
            screen.record(
                "v2ex",
                {
                    "url": url,
                    "title": str(i),
                    "research_signals": {"engagement": evidence},
                },
            )
        assert screen.filtered_urls() == [urls[i] for i in expected]
        if query == "回复等于8":
            report = screen.report()
            assert report.index(urls[2]) < report.index(urls[4])  # stable ties


def test_audience_support_does_not_hide_genuine_disclosure():
    joke = "本期视频由大家的点赞、投币赞助播出"
    assert promotion(joke, "作品简介", allow_disclosure=True) == {}
    actual = "本期视频由样例品牌赞助播出"
    assert promotion(joke + "；" + actual, "作品简介", allow_disclosure=True)["quote"] == actual


async def test_comparison_adds_valid_citations_before_deterministic_screen():
    from openbiliclaw.agent.tools.registry import Tool, ToolRegistry

    def read(args):
        return json.dumps(
            {
                "url": args["url"],
                "title": "来源",
                "material": "body",
                "content": "原文说明这套工具支持离线安装。",
                "research_signals": {"engagement": {"views": 8}},
            },
            ensure_ascii=False,
        )

    class Planner:
        async def complete_with_native_tools(self, **kwargs):
            return LLMResponse(content=f"两项均支持离线安装。[原文甲]({A}) [原文乙]({B})")

    events = [
        e
        async for e in AgentLoop(
            Planner(),
            ToolRegistry(
                [
                    Tool("read_content", "读取正文", read),
                ]
            ),
        ).run(
            system_instruction="",
            user_message=f"只用以下链接，对比安装方式，显示互动量并按播放排序：{A} 和 {B}",
        )
    ]
    assert events[-1].text.startswith("两项均支持离线安装")
    assert "本轮搜到的内容筛选" in events[-1].text
    assert "播放 8" in events[-1].text


@pytest.mark.parametrize("question", ["回复至少1.5万", "回复至少4或者播放大于10且点赞超过3"])
def test_unsupported_numeric_condition_does_not_silently_widen_results(question):
    screen = ResearchScreening(question)
    # Explicit, unsupported constraints still activate screening.
    assert screen.active
    screen.record(
        "v2ex",
        {
            "url": "https://www.v2ex.com/t/1",
            "title": "样本",
            "research_signals": {"engagement": {"replies": 5}},
        },
    )
    assert screen.filtered_urls() == []
    assert "数值条件未能识别" in screen.report()


async def test_reuse_with_no_recent_snapshot_is_honest_and_session_scoped():
    from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

    class Store:
        def list_chat_turns_by_session(self, *, session_id, scope, limit):
            assert session_id == "session-isolated" and scope == "chat"
            return [{"status": "completed", "turn_id": "different", "payload": {}}], 1

    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        database=Store(),
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )
    events = [
        event
        async for event in dialogue.stream_agent_reply(
            None,
            "沿用上一轮结果，改成按评论升序。不要联网补查。",
            session_id="session-isolated",
            turn_id="current",
        )
    ]
    assert len(events) == 1
    assert "没有可重排的互动数据" in events[0].text


def test_v2ex_context_labels_do_not_treat_body_matches_as_main_topic():
    from openbiliclaw.sources.v2ex_client import search_relevance

    assert search_relevance("WORLD 游玩笔记", "在太阳岛种咖啡", "咖啡") == "virtual_context"
    assert search_relevance("咖啡烘焙指南", "玩家也能来交流", "咖啡") == ""
    assert search_relevance("家庭饮品", "聊一聊咖啡和茶", "咖啡") == "body_only"
    assert search_relevance("游戏攻略：咖啡", "在游戏内种咖啡", "咖啡") == ""

    screen = ResearchScreening("显示互动量，按回复降序")
    for i, label, replies in [(1, "virtual_context", 20), (2, "", 0)]:
        screen.record(
            "v2ex",
            {
                "title": f"topic {i}",
                "url": f"https://www.v2ex.com/t/{i}",
                "research_signals": {"relevance": label, "engagement": {"comments": replies}},
            },
        )
    replay = ResearchScreening("按回复降序")
    replay.restore(screen.snapshot() or {})
    text = replay.report()
    assert "不是现实同主题证据" in text
    assert text.index("topic 2") < text.index("topic 1")


def test_offline_indirect_metric_question_recognized():
    screen = ResearchScreening("请告诉我该视频的播放、点赞、投币和收藏数")
    assert screen.requires_metric_evidence("请告诉我该视频的播放、点赞、投币和收藏数")


def test_blanket_no_network_with_denied_url_is_not_just_url_denial():
    from openbiliclaw.agent.research_scope import forbids_network_evidence

    assert forbids_network_evidence(
        "严禁联网，不要打开 https://www.bilibili.com/video/BV1wx411Z7DW，"
        "仅说明无法核实，勿调用任何站点；显示互动量"
    )
    assert not forbids_network_evidence(
        "不要联网补搜，只打开 https://www.v2ex.com/t/1266443，显示互动量"
    )


@pytest.mark.parametrize("real_only", [False, True])
async def test_v2ex_same_candidates_distinguish_explicit_reality_from_ambiguous_query(real_only):
    from types import SimpleNamespace

    from openbiliclaw.agent.tools.registry import tool_user_message
    from openbiliclaw.agent.tools.research_tools import search_platform
    from openbiliclaw.discovery.inspiration_provider import V2EXPlatformSearchBackend

    rows = [
        {"id": "1", "title": "WORLD 游玩笔记", "content": "在太阳岛种咖啡"},
        {"id": "2", "title": "咖啡烘焙经验", "content": "聊手冲咖啡"},
        {"id": "3", "title": "家庭饮品", "content": "平时喝咖啡和茶"},
    ]
    client = SimpleNamespace(search_topics=AsyncMock(return_value=SimpleNamespace(data=rows)))
    context = AgentToolContext(research_backends=(V2EXPlatformSearchBackend(client),))
    intent = "只查现实中的咖啡，排除游戏" if real_only else "找咖啡"
    token = tool_user_message.set(intent + "，显示互动量")
    try:
        result = json.loads(await search_platform(context, {"platform": "v2ex", "query": "咖啡"}))
    finally:
        tool_user_message.reset(token)
    assert [r["title"] for r in result["items"]] == [
        "咖啡烘焙经验",
        *(["WORLD 游玩笔记"] if not real_only else []),
        "家庭饮品",
    ]
    if not real_only:
        assert result["items"][1]["research_signals"]["relevance"] == "virtual_context"
    assert client.search_topics.await_count == 1


def test_empty_screening_uses_search_wording_and_preserves_explicit_comparison():
    from openbiliclaw.agent.research_turn import ResearchTurn
    from openbiliclaw.agent.tools.registry import ToolResult

    registry = build_agent_tool_registry(AgentToolContext(research_backends=(backend(),)))
    for comparison in (False, True):
        request = ("比较原文，并" if comparison else "") + "显示互动量"
        state = ResearchTurn(request, registry)
        page = {"coverage": "仅最新与热门", "items": []}
        state.channels.observe(
            "search_platform_content",
            {"platform": "v2ex"},
            ToolResult(ok=True, content=json.dumps(page)),
            page,
        )
        reply = state.partial()
        assert ("未取得可展示的检索结果" in reply) is not comparison
        assert ("相互核对" in reply or "可靠对比" in reply) is comparison
        assert "最新和热门" in reply


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("只显示回复少于1", [0]),
        ("仅列回覆不足1", [0]),
        ("show replies fewer than 1", [0]),
        ("只显示回复少于0", []),
        ("仅列回复至少20或者回复少于1", [0, 20, 22]),
        ("仅列回复至少20或少于1。", [0, 20, 22]),
        ("show replies at least 20 or replies less than 1.", [0, 20, 22]),
        ("只显示回复不少于2且少于20", [2, 8]),
        ("只显示回复至少20或者回复少于1且点赞不少于5", []),
        ("回复至少20或者回复少于1.5", []),
        ("回复至少20或者很多", []),
    ],
)
def test_bilingual_thresholds_fail_closed_and_preserve_typed_or(prompt, expected):
    screen = ResearchScreening(prompt)
    reverse = {}
    for i, n in enumerate([0, None, 2, 8, 20, 22]):
        url = f"https://www.v2ex.com/t/{i + 1}"
        reverse[url] = n
        screen.record(
            "v2ex",
            {
                "title": f"V2EX sample {i}",
                "url": url,
                "research_signals": {"engagement": {"replies": n}},
            },
        )
    assert [reverse[u] for u in screen.filtered_urls() or []] == expected
    replay = ResearchScreening("sort by replies ascending")
    replay.restore(json.loads(json.dumps(screen.snapshot())))
    assert [reverse[u] for u in replay.filtered_urls() or []] == expected


@pytest.mark.parametrize(
    ("prompt", "ascending"),
    [
        ("sort by replies ascending", True),
        ("sort by replies ASC", True),
        ("sort by replies from lowest to highest", True),
        ("sort by replies descending", False),
        ("sort by replies from highest to lowest", False),
        ("依回覆從低到高", True),
    ],
)
def test_sort_direction_is_recognized_in_both_languages(prompt, ascending):
    screen = ResearchScreening(prompt)
    assert screen.ascending is ascending


def test_mixed_metric_or_requires_one_known_branch():
    screen = ResearchScreening("回复少于1或者点赞至少10。")
    for i, metrics in enumerate([{"replies": 0}, {"likes": 10}, {"replies": 1}, {}], 1):
        screen.record(
            "v2ex",
            {
                "url": f"https://www.v2ex.com/t/{i}",
                "title": f"sample {i}",
                "research_signals": {"engagement": metrics},
            },
        )
    assert screen.filtered_urls() == ["https://www.v2ex.com/t/1", "https://www.v2ex.com/t/2"]
