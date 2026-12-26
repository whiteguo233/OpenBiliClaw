"""Read native documents through the chat boundary, without real accounts or media."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.research_turn import ResearchTurn
from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
from openbiliclaw.agent.tools.research_sources import (
    ExtensionResearchSearch,
    chat_platform_backends,
)
from openbiliclaw.agent.tools.research_tools import read_content
from openbiliclaw.bilibili import transcription
from openbiliclaw.bilibili.api import BilibiliAPIClient, SubtitleLoginRequiredError
from openbiliclaw.config import Config
from openbiliclaw.discovery.inspiration_provider import WeiboPlatformSearchBackend
from openbiliclaw.sources.captions import CaptionTrack, Cue
from openbiliclaw.sources.instagram_tasks import InstagramTaskQueue
from openbiliclaw.sources.research_documents import (
    Document,
    documents,
    open_document,
    remember_post,
)
from openbiliclaw.sources.weibo_client import WeiboClient
from openbiliclaw.storage.database import Database
from openbiliclaw.youtube import captions

BILI = "https://www.bilibili.com/video/BV1234567890?p=2"
YT = "https://www.youtube.com/shorts/Y-rmzh0PI3c"


def turn(ctx, request="多平台搜索"):
    return ResearchTurn(request, build_agent_tool_registry(ctx))


async def dispatch(t, name="read_content", **args):
    result = await t.dispatch(name, args)
    assert result.ok, result.content
    t.observe(name, args, result)
    return json.loads(result.content)


@pytest.mark.parametrize(
    "expanded", ["第一段\n后续可读内容", "另一篇完全无关的帖子", "", RuntimeError("secret")]
)
async def test_weibo_folded_post_expands_once_only_for_matching_body_in_same_turn(expanded):
    client = SimpleNamespace(
        search_posts=AsyncMock(
            return_value=[
                {
                    "id": "12345",
                    "user": {"id": "76"},
                    "bid": "post",
                    "text": "第一段",
                    "isLongText": True,
                }
            ]
        ),
        get_long_text=AsyncMock(
            return_value=expanded, side_effect=expanded if isinstance(expanded, Exception) else None
        ),
    )
    ctx = AgentToolContext(research_backends=(WeiboPlatformSearchBackend(client),))
    t = turn(ctx)
    search = await dispatch(t, "search_platform_content", platform="weibo", query="内容")
    url = search["items"][0]["url"]
    assert search["material"] == "search_preview" and not t.materials
    client.get_long_text.assert_not_called()
    page = await dispatch(t, url=url, chars=2)
    next_page = await dispatch(t, url=url, offset=page["next_offset"])
    client.get_long_text.assert_awaited_once_with("12345")
    valid = str(expanded).startswith("第一段")
    assert page["content"] + next_page["content"] == (expanded if valid else "第一段")
    assert page["material"] == ("body" if valid else "excerpt")
    assert t.materials[(url, False)].primary is valid
    assert documents.get() is None and url not in turn(ctx)._documents


async def test_weibo_validates_mid_before_access_and_cleans_html(monkeypatch):
    async with WeiboClient() as c:
        fetch = AsyncMock(
            return_value={"ok": 1, "data": {"longTextContent": "<b>正文</b><br>下一行"}}
        )
        monkeypatch.setattr(c, "_mobile_json", fetch)
        with pytest.raises(ValueError):
            await c.get_long_text("123&token=1")
        assert await c.get_long_text("1234") == "正文\n下一行"
        fetch.assert_awaited_once()
        assert str(fetch.await_args.args[0]) == "https://m.weibo.cn/statuses/extend?id=1234"


async def test_caption_paging_is_per_turn_and_does_not_repeat_fetch(monkeypatch):
    fetch = AsyncMock(
        return_value=Document(
            "Film", "[00:12] hello\n[00:13] world", "subtitles", "发布字幕", language="en"
        )
    )
    monkeypatch.setattr(captions, "get_public_captions", fetch)
    t = turn(AgentToolContext())
    first = await dispatch(t, url=YT, chars=13)
    second = await dispatch(t, url=YT, offset=first["next_offset"])
    assert first["content"] + second["content"] == fetch.return_value.text
    assert first["language"] == "en" and second["next_offset"] is None
    assert len(t.materials) == 1
    fetch.assert_awaited_once_with("Y-rmzh0PI3c")
    await dispatch(turn(AgentToolContext()), url=YT)
    assert fetch.await_count == 2


def test_youtube_real_cues_ignore_empty_events_and_use_source_time():
    events = [
        {},
        {"tStartMs": 3000, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 140320, "segs": [{"utf8": "一"}, {"utf8": "二"}]},
    ]
    assert captions._track(json.dumps({"events": events}).encode()).text == "[02:20] 一二"
    assert captions._track(b"x" * (captions._MAX_BYTES + 1)).text == ""


def test_youtube_uses_first_readable_track_and_never_exposes_signed_url(monkeypatch):
    import yt_dlp

    def track(lang):
        return [
            {"ext": "json3", "url": f"https://www.youtube.com/api/timedtext?lang={lang}&key=secret"}
        ]

    client = MagicMock()
    client.extract_info.return_value = {
        "id": "Y-rmzh0PI3c",
        "title": "video",
        "subtitles": {
            "en": track("en"),
            "zh-CN": track("zh-CN"),
            "xx": [{"ext": "json3", "url": "http://127.0.0.1/"}],
        },
        "automatic_captions": {"zh": track("zh&tlang=zh")},
    }
    client.urlopen.return_value.__enter__.return_value.read.side_effect = [
        b"",
        b'{"events":[{"tStartMs":2000,"segs":[{"utf8":"real"}]}]}',
    ]
    constructor = MagicMock()
    constructor.return_value.__enter__.return_value = client
    monkeypatch.setattr(yt_dlp, "YoutubeDL", constructor)
    doc = captions._read("Y-rmzh0PI3c")
    assert doc.language == "en" and doc.text == "[00:02] real" and "secret" not in repr(doc)
    assert "zh-CN" in client.urlopen.call_args_list[0].args[0]
    assert client.extract_info.call_args.kwargs["download"] is False
    assert constructor.call_args.args[0]["skip_download"]


def _bili(tracks):
    return SimpleNamespace(
        get_video_view_data=AsyncMock(
            return_value={"title": "课程", "desc": "课程简介", "pages": [{"cid": 1}, {"cid": 92}]}
        ),
        get_subtitle_tracks=AsyncMock(return_value=tracks),
    )


async def test_bili_prefers_chinese_and_retries_empty_track_for_same_part(monkeypatch):
    c = _bili([{"url": "english", "lan": "en"}, {"url": "china", "lan": "zh-CN"}])
    fetch = AsyncMock(
        side_effect=[CaptionTrack(()), CaptionTrack((Cue("actual", 131000, 132000),))]
    )
    monkeypatch.setattr("openbiliclaw.agent.tools.research_tools.fetch_subtitle_track", fetch)
    page = json.loads(await read_content(AgentToolContext(research_bilibili=c), {"url": BILI}))
    assert [call.args[0] for call in fetch.await_args_list] == ["china", "english"]
    c.get_subtitle_tracks.assert_awaited_once_with("BV1234567890", 92)
    assert page["language"] == "en" and page["content"] == "[02:11] actual"


async def test_bili_player_login_is_not_missing_captions():
    client = SimpleNamespace(
        _get_wbi_keys=AsyncMock(return_value=("a" * 32, "b" * 32)),
        _sign_wbi_params=BilibiliAPIClient._sign_wbi_params,
        _get_json=AsyncMock(
            return_value={"need_login_subtitle": True, "subtitle": {"subtitles": []}}
        ),
    )
    with pytest.raises(SubtitleLoginRequiredError):
        await BilibiliAPIClient.get_subtitle_tracks(client, "BV1234567890", 92)
    params = client._get_json.await_args.kwargs["params"]
    assert params["bvid"] == "BV1234567890" and params["cid"] == "92"


async def test_explicit_caption_request_gets_labeled_speech_despite_prompt_wrapper(monkeypatch):
    c = _bili([])
    c.get_subtitle_tracks.side_effect = SubtitleLoginRequiredError("login")
    asr = AsyncMock(
        return_value=Document(
            "课程", "[00:10] 讲解内容", "transcript", "本机转写前 26 秒", "可能有误", "zh"
        )
    )
    monkeypatch.setattr(transcription, "transcribe_preview", asr)
    tools = build_agent_tool_registry(AgentToolContext(research_bilibili=c))
    message = "给我这个视频的字幕 " + BILI
    loop = AgentLoop(llm=AsyncMock(), tools=tools)
    events = [
        e
        async for e in loop.run(
            system_instruction="",
            user_message="不要添加解释\n" + message,
            original_user_message=message,
        )
    ]
    answer = events[-1].text
    assert all(text in answer for text in ("登录", "前 26 秒", "可能有误", "[00:10]", BILI))
    assert "课程简介" not in answer
    asr.assert_awaited_once()
    assert asr.await_args.args[:2] == ("BV1234567890", 92)
    await dispatch(turn(AgentToolContext(research_bilibili=c)), url=BILI)
    asr.assert_awaited_once()


async def test_local_transcription_requires_preinstalled_tools(monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(transcription.shutil, "which", lambda _: None)
    monkeypatch.setattr(transcription, "_public_clip", fetch)
    assert await transcription.transcribe_preview("BV1234567890", 92, "课程") is None
    fetch.assert_not_called()


async def test_clip_rejects_unknown_media_hosts(monkeypatch, tmp_path):
    c = SimpleNamespace(
        close=AsyncMock(),
        get_play_info=AsyncMock(
            return_value={"audio": {"url": "https://bilivideo.com.evil.test/file"}}
        ),
    )
    monkeypatch.setattr(transcription, "BilibiliAPIClient", lambda: c)
    assert not await transcription._public_clip(
        "BV1234567890", 92, tmp_path / "test.mp4", limit=400
    )
    c.close.assert_awaited_once()


async def test_bangumi_returns_rating_and_episode_data_without_claiming_to_read_the_show():
    c = SimpleNamespace(
        get_subject=AsyncMock(
            return_value={
                "name": "剧集",
                "date": "2025-10-01",
                "type": 2,
                "rating": {"score": 8, "total": 925},
            }
        ),
        get_subject_episodes=AsyncMock(
            return_value=[{"ep": 1, "name_cn": "相遇", "desc": "分集介绍"}]
        ),
    )
    t = turn(AgentToolContext(research_bangumi=c))
    url = "https://bgm.tv/subject/1234"
    page = await dispatch(t, url=url)
    assert page["material"] == "catalog"
    assert all(x in page["content"] for x in ["925", "第 1 集 相遇", "分集介绍"])
    assert not t.materials[(url, False)].primary


async def test_post_cache_is_isolated_across_overlapping_searches_and_rejects_foreign_hosts():
    url = "https://weibo.com/1/abc"

    async def run(text):
        token = documents.set({})
        try:
            remember_post("weibo", url, "标题", text, complete=True)
            remember_post("weibo", YT, "标题", text, complete=True)
            await asyncio.sleep(0)
            assert await open_document(YT) is None
            return (await open_document(url)).text
        finally:
            documents.reset(token)

    assert await asyncio.gather(run("甲"), run("乙")) == ["甲", "乙"]


async def test_instagram_chat_uses_bounded_topic_queue_not_keyword_claim(tmp_path):
    db = Database(tmp_path / "chat.db")
    db.initialize()
    config = Config()
    queue = InstagramTaskQueue(db)

    async def deliver(event):
        assert event["type"] == "instagram_task_available"
        task = queue.next_pending()
        assert task["mode"] == "topic" and task["topic"] == "Blender" and task["max_pages"] == 1
        queue.stage_final_result(
            task["id"],
            claim_token=task["claim_token"],
            terminal_status="ok",
            items=[
                {
                    "id": "3712345678901234567",
                    "code": "DAb_cd-123",
                    "content_type": "reel",
                    "url": "https://www.instagram.com/reel/DAb_cd-123/",
                    "description": "Blender 教程",
                    "author_name": "artist",
                    "author_id": "25025320",
                }
            ],
            debug={
                "response_observed": True,
                "terminal_evidence": "recognized_envelope_has_next_page_false",
            },
        )
        queue.complete(task["id"], claim_token=task["claim_token"])

    try:
        config.sources.instagram.enabled = True
        backends = chat_platform_backends(
            [],
            config,
            db,
            SimpleNamespace(is_present=lambda grace: True),
            SimpleNamespace(publish=deliver),
        )
        assert any(
            isinstance(b, ExtensionResearchSearch) and b.platform == "instagram" for b in backends
        )
        t = turn(AgentToolContext(research_backends=backends))
        page = await dispatch(
            t,
            "search_platform_content",
            platform="instagram",
            query="Blender",
        )
        assert not page["scope_complete"] and "公开话题页" in page["coverage"]
        url = page["items"][0]["url"]
        assert url == "https://www.instagram.com/reel/DAb_cd-123/"
        read = await dispatch(t, url=url)
        assert read["material"] == "excerpt" and read["content"] == "Blender 教程"
    finally:
        db.close()


async def test_bilibili_public_stats_are_not_speech_or_review_evidence():
    c = _bili([])
    c.get_video_view_data.return_value.update(stat={"view": 9021, "like": 3, "favorite": 0})
    c.get_video_view_data.return_value["pages"][1]["duration"] = 312
    t = turn(AgentToolContext(research_bilibili=c))
    page = await dispatch(t, url=BILI)
    assert page["material"] == "catalog"
    assert all(
        s in page["content"] for s in ("播放 9021", "点赞 3", "收藏 0", "312 秒", "课程简介")
    )
    assert not t.materials[(BILI, False)].primary


async def test_instagram_cancelled_read_releases_exact_queue_task(tmp_path):
    db = Database(tmp_path / "cancel.db")
    db.initialize()
    queue = InstagramTaskQueue(db)
    claimed = asyncio.Event()

    async def active(event):
        assert queue.next_pending()["mode"] == "topic"
        claimed.set()

    try:
        backend = ExtensionResearchSearch(
            "instagram",
            db,
            Config(),
            SimpleNamespace(is_present=lambda grace: True),
            SimpleNamespace(publish=active),
        )
        pending = asyncio.create_task(backend.search("technology", limit=1))
        await asyncio.wait_for(claimed.wait(), timeout=2)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert db.conn.execute("SELECT status FROM instagram_tasks").fetchone()[0] == "failed"
    finally:
        db.close()


async def test_reddit_selftext_is_distinct_from_preview_and_deleted_post():
    url = "https://www.reddit.com/r/blender/comments/abc123/"
    reader = ExtensionResearchSearch("reddit", None, None, None, None)
    binding = documents.set({})
    try:
        rows = reader._previews(
            [
                {"id": "abc123", "url": url, "title": "Sketch", "selftext": "full story"},
                {
                    "id": "def456",
                    "url": url.replace("abc123", "def456"),
                    "title": "Removed",
                    "selftext": "[removed]",
                },
            ]
        )
        assert len(rows) == 2
        assert (await open_document(url)).material == "body"
        assert await open_document(rows[1].url) is None
    finally:
        documents.reset(binding)


async def test_track_attachment_is_complete_but_tool_results_stay_paged(monkeypatch):
    cues = tuple(Cue(f"line {i}", i * 1000, i * 1000 + 500) for i in range(500))
    track = CaptionTrack(cues)
    fetch = AsyncMock(
        return_value=Document(
            "film",
            track.text,
            "subtitles",
            "YouTube 发布字幕",
            language="en",
            track=track,
            complete=True,
        )
    )
    monkeypatch.setattr(captions, "get_public_captions", fetch)
    tools = build_agent_tool_registry(AgentToolContext())
    events = [
        e
        async for e in AgentLoop(llm=AsyncMock(), tools=tools).run(
            system_instruction="", user_message="请给我完整字幕 " + YT
        )
    ]
    event = next(e for e in events if e.type == "tool_result")
    assert "line 499" not in event.text and json.loads(event.text)["truncated"]
    assert "line 499" not in events[-1].text and "完整字幕轨" in events[-1].text
    assert event.to_dict()["caption_track"]["cues"][-1] == (499000, 499500, "line 499")
    t = turn(AgentToolContext(), "跨平台研究 " + YT)
    await dispatch(t, url=YT)
    assert t.caption_attachment("read_content", {"url": YT}) is None


def test_oversize_captions_do_not_truncate_into_a_false_full_download():
    track = CaptionTrack((Cue("甲" * 190000, 0, 1000),))
    assert track.attachment(complete=True) is None


def test_asr_uses_absolute_times_and_never_calls_a_partial_track_complete():
    data = {
        "segments": [
            {"text": "speech", "start": 0.1, "end": 1.0},
            {"text": "ignored", "start": 8.0, "end": 9.0},
        ]
    }
    clip = transcription._Clip(70, True)
    part = transcription._result("test", data, clip, 65, 5.0)
    assert part.track.cues == (Cue("speech", 65100, 66000),)
    assert part.text.startswith("[01:05]") and not part.complete
    assert transcription._result("test", data, clip, 0, 70.0).complete
    incomplete = transcription._result("test", data, transcription._Clip(70, False), 0, 60.0)
    assert not incomplete.complete and "第 60 秒" in incomplete.gap


def test_continuation_binds_only_the_original_user_link():
    from openbiliclaw.agent.research_followups import resume_transcription

    label = f"本机 Whisper 片段转写 00:00–00:50（zh）。本次转写到第 50 秒\n\n[原链接]({BILI})"
    prior = "给我字幕 " + BILI
    assert resume_transcription("继续转写", prior, label) == f"从第 50 秒继续转写 {BILI}"
    assert resume_transcription("完整转写", prior, label) == "完整转写 " + BILI
    assert resume_transcription("继续转写", prior, label.replace(BILI, YT)) == "继续转写"
    assert resume_transcription("继续转写", prior + " " + YT, label) == "继续转写"
    assert resume_transcription("继续转写", "无链接", label) == "继续转写"
    next_label = label.replace("第 50 秒", "第 1850 秒")
    assert (
        resume_transcription("继续转写", "继续转写", next_label, earlier=[(prior, label)])
        == f"从第 1850 秒继续转写 {BILI}"
    )
    assert (
        resume_transcription("完整转写", "继续转写", next_label, earlier=[(prior, label)])
        == "完整转写 " + BILI
    )
    assert (
        resume_transcription("继续转写", "讲个笑话", next_label, earlier=[(prior, label)])
        == "继续转写"
    )
    assert (
        resume_transcription(
            "继续转写", "继续转写", next_label.replace(BILI, YT), earlier=[(prior, label)]
        )
        == "继续转写"
    )


async def test_bili_cdn_redirect_rechecks_origin_before_any_more_io(monkeypatch, tmp_path):
    import httpx

    seen = []

    async def send(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://other.example/file"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(send))
    monkeypatch.setattr(transcription.httpx, "AsyncClient", lambda **kwargs: client)
    bili = SimpleNamespace(
        DEFAULT_USER_AGENT="test",
        get_play_info=AsyncMock(return_value={"audio": {"url": "https://cdn.bilivideo.com/item"}}),
        close=AsyncMock(),
    )
    monkeypatch.setattr(transcription, "BilibiliAPIClient", lambda: bili)
    assert not await transcription._public_clip("BV1234567890", 44, tmp_path / "demo", limit=100)
    assert seen == ["cdn.bilivideo.com"]


def test_two_named_sources_can_start_from_a_simple_keyword_without_research_phrasing():
    session = turn(AgentToolContext(), "请在知乎和 Reddit 搜索 Blender")
    actions = [session.next_action(), session.next_action()]
    assert [a[1]["platform"] for a in actions] == ["zhihu", "reddit"]
    assert all(a[1]["query"] == "Blender" for a in actions)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [
        ("跨平台研究，", True),
        ("跨平台研究，只", False),
        ("跨平台研究，只查最新数据，", False),
        ("跨平台研究，不要用本地资料，", False),
    ],
)
@pytest.mark.parametrize(
    ("reason", "issue"), [("login_required", "需要登录"), ("timeout", "请求超时")]
)
async def test_limited_live_sources_fall_back_to_matching_snapshots_only_when_allowed(
    tmp_path, prefix, expected, reason, issue
):
    from openbiliclaw.agent.tools.research_tools import ResearchSourceError

    db = Database(tmp_path / "local.db")
    db.initialize()
    try:
        db.cache_content(
            "zhihu:1234",
            source_platform="zhihu",
            content_id="1234",
            title="Blender",
            content_url="https://www.zhihu.com/question/1234",
            body_text="historical only",
        )
        db.cache_content(
            "github:12",
            source_platform="github",
            content_id="12",
            title="Blender",
            content_url="https://github.com/test/12",
            body_text="unrelated platform",
        )

        async def blocked(*args, **kwargs):
            raise ResearchSourceError(issue, reason)

        source = SimpleNamespace(platform="zhihu", search=blocked)
        t = turn(
            AgentToolContext(database=db, research_backends=(source,)),
            prefix + ("在知乎搜索「Blender」" if reason == "timeout" else "在知乎搜索 Blender"),
        )
        if "不要用本地" in prefix:
            assert "search_local_content" not in t.registry.names
            refused = await t.dispatch(
                "read_content", {"item_key": "zhihu:1234", "scope": "collected"}
            )
            assert not refused.ok and refused.error == "source_scope"
            assert t.sources.permits("search_web", {"query": "Blender"})
        actions = []
        results = []
        while action := t.next_action():
            name, args = action
            actions.append(name)
            result = await t.dispatch(name, args)
            t.observe(name, args, result)
            results.append(result.content)
            assert len(actions) <= 3
        assert actions[0] == "search_platform_content"
        if expected:
            assert actions == ["search_platform_content", "search_local_content", "read_content"]
            read = json.loads(results[-1])
            assert read["material"] == "snapshot" and read["content"] == "historical only"
            assert "unrelated platform" not in str(results)
            assert issue in t.partial() and "历史收录" in t.partial()
            assert not next(iter(t.materials.values())).primary
        else:
            assert actions == ["search_platform_content"]
    finally:
        db.close()
