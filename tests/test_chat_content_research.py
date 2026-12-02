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
        "openbiliclaw.agent.tools.research_tools.fetch_subtitle_text",
        AsyncMock(return_value="分集二的字幕"),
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
            self.references.extend(item["url"] for item in page["items"])
            if page["has_more"]:
                return tool_call("search_local_content", limit=2, after=page["next_after"])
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
