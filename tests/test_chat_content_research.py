"""End-to-end tool composition and read-only provenance for chat content tasks."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.skill import load_skill_catalog
from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
from openbiliclaw.agent.tools.research_sources import ExtensionResearchSearch
from openbiliclaw.config import Config
from openbiliclaw.discovery.inspiration import ExaPreviewItem
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.saved_sync.models import SavedItemInput
from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue
from openbiliclaw.sources.captions import CaptionTrack, Cue
from openbiliclaw.storage.database import Database


@pytest.fixture
def library(tmp_path):
    db = Database(tmp_path / "library.db")
    db.initialize()
    for index in range(4):
        item = SavedItemInput(
            "github", str(index), f"https://github.com/test/tool{index}", title=f"剪辑 {index}"
        )
        db.upsert_saved_membership("favorite" if index < 3 else "watch_later", item)
        db.cache_content(
            f"github:{index}",
            source_platform="github",
            content_id=str(index),
            content_url=item.content_url,
            title=item.title,
            body_text="项目已改名 NovaCut。",
        )
    db.conn.execute("""
        INSERT INTO discovery_candidates(candidate_key,source_platform,content_id,title,body_text)
        VALUES ('bilibili:BV1234567890','bilibili','BV1234567890','剪辑旧稿','原稿内容')""")
    db.conn.commit()
    yield db
    db.close()


async def call(registry, name, **args):
    result = await registry.dispatch(name, args)
    assert result.ok, result.content
    return json.loads(result.content)


@pytest.mark.parametrize("pattern", ["原文  甲", '"\\\n\t', "A\x03B\x07\x12\r\n"])
def test_passage_fills_each_page_and_round_trips_exact_raw_character_offsets(pattern):
    from openbiliclaw.agent.tools.research_tools import _passage

    text = (pattern * 1000)[:3000]
    ref = {"url": "https://public.example/guide", "title": "指南", "material": "web_text"}
    budget = 620
    offset = 0
    while offset < len(text):
        wire = _passage(dict(ref), text[offset:], offset, False, budget)
        page = json.loads(wire)
        assert len(wire) <= budget and page["url"] == ref["url"]
        assert page.get("offset", 0) == offset
        assert page["content"] and text[offset:].startswith(page["content"])
        offset += len(page["content"])
        if offset == len(text):
            assert not page["truncated"] and page["next_offset"] is None
            break
        assert page["truncated"] and page["next_offset"] == offset
        # One further decoded character would exceed the JSON budget.
        page["content"] += text[offset]
        page["truncated"] = offset + 1 < len(text)
        page["next_offset"] = offset + 1 if page["truncated"] else None
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":"))) > budget


async def test_saved_and_collected_search_are_distinct_and_page_by_stable_key(library):
    registry = build_agent_tool_registry(AgentToolContext(database=library))
    first = await call(registry, "search_local_content", scope="favorite", query="NovaCut", limit=2)
    second = await call(
        registry,
        "search_local_content",
        scope="favorite",
        query="NovaCut",
        after=first["next_after"],
    )
    assert first["has_more"] and not second["has_more"]
    assert [r["item_key"] for r in first["items"] + second["items"]] == [
        "github:0",
        "github:1",
        "github:2",
    ]
    all_items = await call(registry, "search_local_content", query="剪辑")
    assert len(all_items["items"]) == 5
    assert await call(registry, "search_local_content", query="%") == {
        "scope": "collected",
        "query": "%",
        "has_more": False,
        "next_after": None,
        "items": [],
    }
    item = await call(registry, "read_content", item_key="bilibili:BV1234567890", chars=2)
    assert item["content"] == "原稿" and item["next_offset"] == 2
    assert (await call(registry, "read_content", item_key=item["item_key"], offset=2))[
        "content"
    ] == "内容"
    denied = await registry.dispatch("read_content", {"item_key": "github:3", "scope": "favorite"})
    assert not denied.ok
    assert library.conn.execute("SELECT count(*) FROM recommendations").fetchone()[0] == 0


def tool_call(name, **args):
    return LLMResponse(content="", tool_calls=[{"id": name, "name": name, "arguments": args}])


async def test_chat_search_uses_results_for_next_tool_and_keeps_original_reference(
    library, monkeypatch
):
    """Script decisions from real tool results, including an offline-only follow-up."""
    backend = SimpleNamespace(
        platform="github",
        search=AsyncMock(
            return_value=[
                ExaPreviewItem("NovaCut release", "https://github.com/test/release", ("版本说明",))
            ]
        ),
    )
    tools = build_agent_tool_registry(
        AgentToolContext(database=library, research_backends=(backend,))
    )
    skill = load_skill_catalog().get("taste-companion")
    tools = tools.subset(skill.tools)
    fetched = AsyncMock(
        return_value={
            "url": "https://github.com/test/release",
            "title": "版本",
            "content": "已支持离线剪辑。",
            "truncated": False,
        }
    )
    monkeypatch.setattr("openbiliclaw.agent.tools.research_tools.fetch_public_webpage", fetched)

    class Model:
        async def complete_with_native_tools(self, *, messages, tools, **kwargs):
            names = {t["function"]["name"] for t in tools}
            if names == {"read_content", "search_local_content"}:
                if messages[-1]["role"] == "user":
                    return tool_call("read_content", url="https://github.com/test/tool1")
                assert json.loads(messages[-1]["content"])["material"] == "body"
                return LLMResponse(content="第二条收藏原文提到了 NovaCut。")
            if messages[-1]["role"] == "user":
                return tool_call("search_local_content", scope="favorite", query="剪辑", limit=3)
            result = json.loads(messages[-1]["content"])
            if "has_more" in result:
                assert len(result["items"]) == 3
                return tool_call("read_content", item_key=result["items"][1]["item_key"])
            if result.get("material") == "body":
                assert "NovaCut" in result["content"]
                return tool_call("search_platform_content", platform="github", query="NovaCut")
            if result.get("material") == "search_preview":
                return tool_call("read_content", url=result["items"][0]["url"])
            assert result["content"] == "已支持离线剪辑。"
            return LLMResponse(
                content="三条收藏中，第二条 https://github.com/test/tool1 提到 NovaCut，"
                "版本资料 https://github.com/test/release 说明它支持离线。"
            )

    model = Model()
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        session="desktop",
    )
    loop = AgentLoop(model, tools)

    async def run(message):
        return [
            e
            async for e in dialogue.stream_agent_reply(
                loop, message, skill=skill, tools=tools, session_id="research"
            )
        ]

    events = await run("找三个我收藏的教程，再查一下其中改名的项目是否支持离线")
    assert [e.tool_name for e in events if e.type == "tool_call"] == [
        "search_local_content",
        "read_content",
        "search_platform_content",
        "read_content",
    ]
    assert "支持离线" in events[-1].text
    followup = await run("只用我的收藏，核对刚才第二条原话")
    assert followup[-1].text == "第二条收藏原文提到了 NovaCut。"
    fetched.assert_awaited_once()
    backend.search.assert_awaited_once()


async def test_restricted_scope_blocks_model_network_and_nonmember_reads(library):
    from openbiliclaw.agent.research_scope import collection_scope, restrict_collection_tools

    tools = build_agent_tool_registry(AgentToolContext(database=library))
    assert collection_scope("刚才第二条呢", ["只用我的收藏"]) == "favorite"
    assert collection_scope("也联网查一下", ["只用收藏"]) == ""
    assert collection_scope("列出我的稍后再看里所有相关教程") == "watch_later"
    assert collection_scope("only use my favorites") == "favorite"
    assert collection_scope("我曾经收藏过，有更新吗？") == ""
    assert collection_scope("只收藏第二条") == ""
    assert collection_scope("只用我的收藏，不可以联网") == "favorite"
    scoped = restrict_collection_tools(tools, "favorite")
    assert not (await scoped.dispatch("search_web", {"query": "编辑器"})).ok
    assert not (
        await scoped.dispatch(
            "read_content", {"url": "https://github.com/test/tool3", "scope": "collected"}
        )
    ).ok
    assert (await call(scoped, "search_local_content", scope="collected"))["scope"] == "favorite"


async def test_source_error_is_not_empty_and_bilibili_subtitles_reference_exact_part(
    library, monkeypatch
):
    config = Config()
    bridge = ExtensionResearchSearch("xiaohongshu", library, config, None, None)
    bili = SimpleNamespace(
        get_video_view_data=AsyncMock(
            return_value={"title": "分集演示", "desc": "简介", "pages": [{"cid": 1}, {"cid": 22}]}
        ),
        get_subtitle_tracks=AsyncMock(return_value=[{"url": "https://example.com/subtitle"}]),
    )
    tools = build_agent_tool_registry(
        AgentToolContext(database=library, research_backends=(bridge,), research_bilibili=bili)
    )
    error = await tools.dispatch(
        "search_platform_content", {"platform": "xiaohongshu", "query": "剪辑"}
    )
    assert not error.ok and "未连接" in error.content
    error = await tools.dispatch("search_platform_content", {"platform": "zhihu", "query": "剪辑"})
    assert not error.ok and "未启用" in error.content
    monkeypatch.setattr(
        "openbiliclaw.agent.tools.research_tools.fetch_subtitle_track",
        AsyncMock(return_value=CaptionTrack((Cue("分集二的字幕", None, None),))),
    )
    url = "https://www.bilibili.com/video/BV1234567890?p=2"
    page = await call(tools, "read_content", url=url)
    assert (page["material"], page["url"], page["content"]) == ("subtitles", url, "分集二的字幕")
    bili.get_subtitle_tracks.assert_awaited_once_with("BV1234567890", 22)
    bili.get_subtitle_tracks.return_value = []
    assert (await call(tools, "read_content", url=url))["material"] == "description"


async def test_extension_search_reads_correlated_reply_and_releases_cancelled_task(library):
    from openbiliclaw.sources.xhs_tasks import XhsTaskQueue

    queue = XhsTaskQueue(library)
    config = Config()
    presence = SimpleNamespace(is_present=lambda grace: True)
    hub = SimpleNamespace(publish=AsyncMock())
    bridge = ExtensionResearchSearch("xiaohongshu", library, config, presence, hub)

    def pending_id():
        return library.conn.execute("SELECT id FROM xhs_tasks WHERE status='pending'").fetchone()[0]

    async def deliver(event):
        assert event["type"] == "xhs_task_available"
        queue.merge_result(
            pending_id(),
            notes=[
                {
                    "note_id": "note1",
                    "title": "剪辑",
                    "url": "https://www.xiaohongshu.com/explore/note1",
                }
            ],
            complete=True,
        )

    hub.publish.side_effect = deliver
    rows = await bridge.search("剪辑", limit=3)
    assert [row.title for row in rows] == ["剪辑"]
    hub.publish.side_effect = None
    task = asyncio.create_task(bridge.search("再次搜索", limit=1))
    await asyncio.sleep(0)
    task_id = pending_id()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert queue.get(task_id)["status"] == "failed"


async def test_bilibili_live_search_links_can_be_read_by_the_subtitle_tool():
    from openbiliclaw.discovery.inspiration_provider import BilibiliPlatformSearchBackend

    client = SimpleNamespace(
        search=AsyncMock(
            return_value=[
                {
                    "arcurl": "http://www.bilibili.com/video/av1500511020",
                    "bvid": "BV1qU421o7XD",
                    "title": "剪辑教程",
                }
            ]
        )
    )
    tools = build_agent_tool_registry(
        AgentToolContext(research_backends=(BilibiliPlatformSearchBackend(client),))
    )
    page = await call(tools, "search_platform_content", platform="bilibili", query="剪辑")
    assert page["items"][0]["url"] == "https://www.bilibili.com/video/BV1qU421o7XD"


@pytest.mark.usefixtures("isolated_api_runtime")
def test_desktop_chat_stream_pages_all_favorites_and_replays_the_same_result(library):
    from fastapi.testclient import TestClient

    from openbiliclaw.api.app import create_app

    class PagedModel:
        def __init__(self):
            self.references = []

        async def complete_with_native_tools(self, *, messages, tools, **_kwargs):
            assert {s["function"]["name"] for s in tools} == {
                "search_local_content",
                "read_content",
            }
            if messages[-1]["role"] == "user":
                return tool_call("search_local_content", limit=2)
            page = json.loads(messages[-1]["content"])
            assert page["scope"] == "favorite"
            assert not page["has_more"]
            self.references = [
                item["url"]
                for message in messages
                if message["role"] == "tool"
                for item in json.loads(message["content"])["items"]
            ]
            return LLMResponse(content="\n".join(self.references))

    model = PagedModel()
    context = AgentToolContext(database=library)
    registry = build_agent_tool_registry(context)
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        session="desktop",
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )
    app = create_app(
        memory_manager=object(), database=library, soul_engine=object(), dialogue=dialogue
    )
    app.state.runtime_context.agent_tool_registry = registry
    app.state.runtime_context.agent_loop = AgentLoop(model, registry)
    message = "列出我收藏里所有教程和原链接"
    turn = {"turn_id": "research-pages", "session": "desktop", "message": message}
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json={**turn, "streaming": True}).status_code == 200
        stream = client.post("/api/chat/agent/stream", json=turn)
        assert stream.status_code == 200
        assert "event: done" in stream.text
        record = client.get("/api/chat/turns/research-pages").json()
        events = record["payload"]["agent_events"]
        assert [e["tool_name"] for e in events if e["type"] == "tool_call"] == [
            "search_local_content"
        ] * 2
        assert record["reply"].splitlines() == [
            f"https://github.com/test/tool{i}" for i in range(3)
        ]
        assert client.post("/api/chat/agent/stream", json=turn).status_code == 200
        assert len(model.references) == 3


async def test_explicit_per_item_read_uses_only_urls_from_the_platform(library):
    hits = [ExaPreviewItem(f"参考 {n}", f"https://bgm.tv/subject/{n}", ()) for n in [12, 34]]
    details = SimpleNamespace(
        get_subject=AsyncMock(
            side_effect=[
                {"name": "条目甲", "summary": "甲的原文简介"},
                {"name": "条目乙", "summary": "乙的原文简介"},
            ]
        )
    )
    backend = SimpleNamespace(platform="bangumi", search=AsyncMock(return_value=hits))
    registry = build_agent_tool_registry(
        AgentToolContext(
            database=library,
            research_backends=(backend,),
            research_bangumi=details,
        )
    )

    class Model:
        async def complete_with_native_tools(self, *, messages, **kwargs):
            if messages[-1]["role"] == "user":
                return tool_call("search_platform_content", platform="bangumi", query="条目")
            passages = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            assert [p["content"] for p in passages[1:]] == ["甲的原文简介", "乙的原文简介"]
            return LLMResponse(content="两个条目均已依原文复核。")

    events = [
        e
        async for e in AgentLoop(Model(), registry).run(
            system_instruction="",
            user_message="搜索条目，逐条打开原文。",
        )
    ]
    assert [e.tool_name for e in events if e.type == "tool_call"] == [
        "search_platform_content",
        "read_content",
        "read_content",
    ]
    assert events[-1].type == "final"


@pytest.mark.asyncio
async def test_youtube_metadata_preserves_link_and_discloses_missing_transcript(monkeypatch):
    from openbiliclaw.agent.tools.research_tools import read_content

    monkeypatch.setattr(
        "openbiliclaw.youtube.captions.get_public_captions", AsyncMock(return_value=None)
    )
    metadata = AsyncMock(return_value=("A Blender film", "Blender"))
    monkeypatch.setattr("openbiliclaw.youtube.client.get_public_video_metadata", metadata)
    url = "https://www.youtube.com/watch?v=Y-rmzh0PI3c"
    doc = json.loads(await read_content(AgentToolContext(), {"url": url}))

    metadata.assert_awaited_once_with("Y-rmzh0PI3c")
    assert doc["url"] == url and doc["material"] == "metadata"
    assert doc["content"] == "A Blender film\nBlender"
    assert "未取得字幕" in doc["gap"]


@pytest.mark.asyncio
async def test_bilibili_chat_prefers_tutorial_titles_over_ads_in_descriptions(library):
    hits = [
        ExaPreviewItem("Blender 基础教程", "https://www.bilibili.com/video/BV1234567890", ()),
        ExaPreviewItem(
            "短片", "https://www.bilibili.com/video/BV1234567891", ("片尾推广 Blender 教程",)
        ),
        ExaPreviewItem("Blender 材质教程", "https://www.bilibili.com/video/BV1234567892", ()),
    ]
    backend = SimpleNamespace(platform="bilibili", search=AsyncMock(return_value=hits))
    registry = build_agent_tool_registry(
        AgentToolContext(database=library, research_backends=(backend,))
    )
    page = await call(
        registry, "search_platform_content", platform="bilibili", query="Blender 教程", limit=2
    )
    assert [row["title"] for row in page["items"]] == ["Blender 基础教程", "Blender 材质教程"]


def test_saved_titles_sorted_across_cursor_pages():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    task = ResearchFollowups(
        "列出收藏里所有项目，按项目名升序", "favorite", {"search_local_content"}
    )
    for name, more in [("z", True), ("A", False)]:
        page = {
            "items": [{"title": name, "item_key": name}],
            "has_more": more,
            "next_after": "z" if more else None,
        }
        ordered = task.observe("search_local_content", {}, json.dumps(page))
    assert ordered == ["A", "z"]


@pytest.mark.asyncio
async def test_numbered_followup_quotes_only_material_read_by_prior_url(library):
    from openbiliclaw.agent.research_followups import previous_item_url

    history = "1. [甲](https://github.com/test/tool2)\n2. 项目乙\n   原链接：https://github.com/test/tool0"
    request = "只用收藏，逐字引用刚才第二条的原文"
    url = previous_item_url(request, history)
    model = AsyncMock()
    registry = build_agent_tool_registry(AgentToolContext(database=library))
    events = [
        e
        async for e in AgentLoop(model, registry).run(
            system_instruction="",
            user_message=request,
            reference_url=url,
            saved_scope="favorite",
        )
    ]
    assert [e.arguments for e in events if e.type == "tool_call"] == [
        {"url": "https://github.com/test/tool0"}
    ]
    assert "项目已改名 NovaCut。" in events[-1].text and url in events[-1].text
    assert not model.mock_calls


def test_research_evidence_note_only_labels_output_links_missing_material_type():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    url = "https://example.com/film"
    task = ResearchFollowups("写明读到的是简介还是字幕", "", {"read_content"})
    task.observe("read_content", {"url": url}, json.dumps({"url": url, "material_label": "简介"}))
    assert "[简介]" in task.material_note("这部作品 " + url)
    assert task.material_note("实际看到了简介 " + url) == ""
    assert task.material_note("没有符合条件的作品") == ""


def test_request_for_three_saved_items_does_not_walk_the_whole_collection():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    task = ResearchFollowups(
        "只用收藏，找三个教程，每条给链接", "favorite", {"search_local_content"}
    )
    assert not task.enumerate


@pytest.mark.usefixtures("isolated_api_runtime")
def test_xhs_explicit_chat_search_can_be_claimed_with_background_scheduler_off(library):
    from fastapi.testclient import TestClient

    from openbiliclaw.api.app import create_app
    from openbiliclaw.sources.xhs_tasks import XhsTaskQueue

    app = create_app(
        database=library, memory_manager=object(), soul_engine=object(), dialogue=object()
    )
    config = Config()
    config.sources.xiaohongshu.enabled = True
    config.scheduler.enabled = False
    app.state.runtime_context.config = config
    queue = XhsTaskQueue(library)
    auto = queue.enqueue_with_id("search", {"keyword": "后台"}, daily_budget=5)
    chat = queue.enqueue_with_id(
        "search", {"keyword": "咖啡", "purpose": "chat_research"}, daily_budget=5
    )
    assert auto and chat
    with TestClient(app) as client:
        response = client.get("/api/sources/xhs/next-task")
        assert response.status_code == 200, response.text
        assert response.json()["id"] == chat
        assert client.get("/api/sources/xhs/next-task").status_code == 204
    assert queue.get(auto)["status"] == "pending"


@pytest.mark.asyncio
async def test_local_query_words_can_match_across_title_and_content(library):
    registry = build_agent_tool_registry(AgentToolContext(database=library))
    page = await call(
        registry, "search_local_content", scope="favorite", platform="github", query="剪辑 NovaCut"
    )
    assert page["platform"] == "github" and len(page["items"]) == 3
    miss = await call(
        registry, "search_local_content", scope="favorite", platform="bilibili", query="NovaCut"
    )
    assert miss["platform"] == "bilibili" and miss["items"] == [] and miss["hint"]


def test_named_repository_is_read_from_local_and_live_materials():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    task = ResearchFollowups(
        "读一下 pallets/flask 的本地记录，再打开原文 README", "", {"read_content"}
    )
    url = "https://github.com/pallets/flask"
    items = [
        {"title": "pallets/flask-docs", "url": url + "-docs", "item_key": "github:1"},
        {"title": "pallets/flask", "url": url, "item_key": "github:2"},
    ]
    task.observe("search_local_content", {}, json.dumps({"items": items, "scope": "collected"}))
    task.observe("search_platform_content", {}, json.dumps({"items": items}))
    assert list(task.pending) == [
        ("read_content", {"item_key": "github:2", "scope": "collected"}),
        ("read_content", {"url": url}),
    ]


@pytest.mark.asyncio
async def test_github_named_source_repository_uses_github_name_search(library):
    hits = [
        ExaPreviewItem("other/mcp-for-blender", "https://github.com/other/mcp-for-blender"),
        ExaPreviewItem("blender/blender", "https://github.com/blender/blender"),
    ]
    backend = SimpleNamespace(platform="github", search=AsyncMock(return_value=hits))
    registry = build_agent_tool_registry(
        AgentToolContext(database=library, research_backends=(backend,))
    )
    page = await call(
        registry,
        "search_platform_content",
        platform="github",
        query="Blender 官方源码仓库",
        limit=1,
    )
    assert page["query"] == "Blender in:name"
    assert backend.search.await_args.args[0] == page["query"]
    assert [item["title"] for item in page["items"]] == ["blender/blender"]


def test_comparing_saved_description_and_readme_restores_the_shared_reference():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    task = ResearchFollowups("请附仓库原链接", "", {"read_content"})
    ref = {"title": "pallets/flask", "url": "https://github.com/pallets/flask"}
    task.observe(
        "read_content",
        {},
        json.dumps(
            {
                **ref,
                "item_key": "github:1",
                "material": "description",
                "material_label": "简介",
                "content": "The Python micro framework.",
            }
        ),
    )
    task.observe("read_content", {}, json.dumps({**ref, "material_label": "README"}))
    note = task.material_note("两份资料都介绍了 Flask。")
    assert "[本地简介、README](https://github.com/pallets/flask)" in note
    assert "> The Python micro framework." in note


def test_explicit_public_url_read_omits_local_membership_filter():
    from openbiliclaw.agent.research_followups import ResearchFollowups

    task = ResearchFollowups("请对 https://example.com/ 调用 read_content", "", {"read_content"})
    assert list(task.pending) == [("read_content", {"url": "https://example.com/"})]
    local = ResearchFollowups("只在本地查看 https://example.com/", "", {"read_content"})
    assert not local.pending


@pytest.mark.parametrize(
    "handle,identifier",
    [
        ("coffee", "7083620430933970222"),
        ("other", "7083620430933970222"),
        ("coffee", "7083620430933970223"),
    ],
)
def test_tiktok_public_caption_requires_an_exact_work_and_author(handle, identifier):
    from openbiliclaw.agent.tools.tiktok_reading import _caption
    from openbiliclaw.agent.tools.web_reading import WebReadingError

    video = {"author": {"uniqueId": "coffee"}, "id": "7083620430933970222", "desc": "研磨手冲"}
    payload = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": video}}}}
    markup = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">' + json.dumps(payload) + "</script>"
    if handle == "coffee" and identifier == video["id"]:
        assert _caption(markup, handle, identifier) == "研磨手冲"
    else:
        with pytest.raises(WebReadingError):
            _caption(markup, handle, identifier)


@pytest.mark.parametrize(
    ("name", "scope", "expected"),
    [
        ("收藏", "favorite", ["github:0", "github:1", "github:2"]),
        ("稍后再看", "watch_later", ["github:3"]),
    ],
)
async def test_shorthand_search_keeps_sqlite_list_membership(library, name, scope, expected):
    from openbiliclaw.agent.research_scope import restrict_collection_tools, source_scope

    registry = build_agent_tool_registry(AgentToolContext(database=library))
    prompt = f"做深度研究，只搜本地{name}中「剪辑」的资料，禁止联网。"
    selected = source_scope(prompt)
    scoped = restrict_collection_tools(registry, selected.local)
    result = await call(scoped, "search_local_content", scope="collected", query="剪辑")
    assert result["scope"] == scope
    assert [item["item_key"] for item in result["items"]] == expected
    denied = await scoped.dispatch(
        "read_content", {"item_key": "bilibili:BV1234567890", "scope": "collected"}
    )
    assert not denied.ok
