"""Offline contracts for Reddit native chat reads and archived evidence."""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.agent.research_turn import ResearchTurn
from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
from openbiliclaw.agent.tools.research_sources import ExtensionResearchSearch
from openbiliclaw.agent.tools.research_tools import ResearchSourceError
from openbiliclaw.discovery.inspiration_provider import RedditPlatformSearchBackend
from openbiliclaw.sources.research_documents import documents, open_document
from openbiliclaw.storage.content_research import find_content
from openbiliclaw.storage.database import Database

PATH = "/r/test/comments/abc123/toolkit/"
URL = "https://www.reddit.com" + PATH


@pytest.mark.parametrize("backend", ["rdt", "opencli", "extension"])
async def test_search_preserves_reddit_post_over_outbound_link(backend, monkeypatch):
    body = "First paragraph.\n\nSecond paragraph with a <tag> in a code sample."
    rows = [
        {
            "id": "abc123",
            "title": "Sketch",
            "permalink": PATH,
            "url": "https://example.org/external",
            "selftext": body,
        }
    ]

    def runner(args, *, timeout):
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(rows))

    if backend == "extension":
        source = ExtensionResearchSearch("reddit", None, None, None, None)
        monkeypatch.setattr(
            source, "search", AsyncMock(side_effect=lambda *a, **kw: source._previews(rows))
        )
    else:
        source = RedditPlatformSearchBackend(backend=backend, runner=runner)
    web = AsyncMock(side_effect=AssertionError("no anonymous refetch"))
    monkeypatch.setattr("openbiliclaw.agent.tools.research_tools.fetch_public_webpage", web)
    ctx = AgentToolContext(research_backends=(source,))
    turn = ResearchTurn("跨平台调研", build_agent_tool_registry(ctx))
    search = await turn.dispatch(
        "search_platform_content", {"platform": "reddit", "query": "Sketch"}
    )
    assert search.ok
    hit = json.loads(search.content)["items"][0]
    assert hit["url"] == URL
    read = await turn.dispatch("read_content", {"url": URL})
    assert read.ok
    data = json.loads(read.content)
    assert data["material"] == "body" and data["content"] == body
    web.assert_not_awaited()
    assert await open_document(URL) is None


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({"truncated": True}, "excerpt"),
        ({"selftext": "shortened…"}, "excerpt"),
        ({"selftext": "[removed]"}, None),
        ({"selftext": " [DELETED] "}, None),
        ({"id": "different"}, None),
        ({"id": "t1_abc123", "body": "comment"}, None),
    ],
)
async def test_reddit_evidence_respects_source_identity_and_truncation(extra, expected):
    reader = ExtensionResearchSearch("reddit", None, None, None, None)
    binding = documents.set({})
    try:
        reader._previews(
            [{"id": "abc123", "url": URL, "title": "Post", "selftext": "story", **extra}]
        )
        doc = await open_document(URL)
        assert (doc.material if doc else None) == expected
    finally:
        documents.reset(binding)


async def test_reddit_comment_never_borrows_the_parent_post_identity():
    reader = ExtensionResearchSearch("reddit", None, None, None, None)
    comment = {
        "name": "t1_foo",
        "permalink": PATH + "foo/",
        "link_id": "t3_abc123",
        "body": "reply",
    }
    binding = documents.set({})
    try:
        assert reader._previews([{**comment, "link_id": "t3_other"}]) == []
        assert (
            reader._previews(
                [{"title": "Not Reddit", "url": "https://example.org/comments/abc123/"}]
            )
            == []
        )
        rows = reader._previews(
            [comment, {"id": "abc123", "title": "Post", "url": "https://example.org/article"}]
        )
        assert [p.url for p in rows] == [URL + "foo/", "https://www.reddit.com/comments/abc123/"]
        assert (await open_document(rows[0].url)).text == "reply"
        assert await open_document(rows[1].url) is None
    finally:
        documents.reset(binding)


async def test_archive_ignores_unavailable_text_and_reads_next_body(tmp_path):
    async def blocked(*args, **kwargs):
        raise ResearchSourceError("需要登录", "login_required")

    db = Database(tmp_path / "research.db")
    db.initialize()
    try:
        for i, text in enumerate(["[removed]", " [Deleted]\n", "\t \n", "Saved post"]):
            key = f"t3_abc{i}"
            db.cache_content(
                "reddit:" + key,
                source_platform="reddit",
                content_id=key,
                title="Blender",
                content_url=f"https://www.reddit.com/comments/abc{i}/",
                body_text=text,
                description=text,
            )
        rows = find_content(db, platform="reddit", query="Blender", limit=5)
        assert [r["material"] for r in rows] == ["title", "title", "title", "body"]
        backend = SimpleNamespace(platform="reddit", search=blocked)
        ctx = AgentToolContext(database=db, research_backends=(backend,))
        turn = ResearchTurn("跨平台研究，在 Reddit 搜索「Blender」", build_agent_tool_registry(ctx))
        for _ in range(3):
            name, args = turn.next_action()
            result = await turn.dispatch(name, args)
            turn.observe(name, args, result)
        assert name == "read_content" and args["item_key"] == "reddit:t3_abc3"
        data = json.loads(result.content)
        assert data["material"] == "snapshot" and data["content"] == "Saved post"
        assert not next(iter(turn.materials.values())).primary
    finally:
        db.close()


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("forbidden", "access_blocked"),
        ("rate_limited", "rate_limited"),
        ("not_authenticated", "login_required"),
        ("api_error", "upstream_unavailable"),
        ("unknown_error", "unavailable"),
    ],
)
async def test_rdt_search_propagates_structured_failures_without_private_messages(raw, reason):
    def runner(args, *, timeout):
        data = {
            "ok": False,
            "schema_version": "1",
            "error": {"code": raw, "message": "Private upstream body"},
        }
        return subprocess.CompletedProcess(
            args, 1, stdout=json.dumps(data), stderr="Private detail"
        )

    backend = RedditPlatformSearchBackend(backend="rdt", runner=runner)
    ctx = AgentToolContext(research_backends=(backend,))
    turn = ResearchTurn("跨平台研究，在 Reddit 搜索 AI", build_agent_tool_registry(ctx))
    name, args = turn.next_action()
    result = await turn.dispatch(name, args)
    assert not result.ok and result.reason == reason
    assert "Private" not in result.content
    turn.observe(name, args, result)
    if reason == "access_blocked":
        assert "站点限制访问" in turn.channels.summary(name, args)
        assert "需要登录" not in turn.channels.summary(name, args)


def test_rdt_search_keeps_posts_when_cli_prints_pagination_hint_after_json():
    from openbiliclaw.sources.reddit_tasks import run_reddit_command

    entry = {"title": "A", "permalink": PATH, "id": "abc123"}
    payload = json.dumps({"kind": "Listing", "data": {"children": [{"kind": "t3", "data": entry}]}})

    def runner(args, *, timeout):
        return subprocess.CompletedProcess(
            args, 0, stdout=payload + '\n  ▸ More: rdt search "AI" --after t3_abc123\n'
        )

    assert run_reddit_command(["rdt", "search", "AI", "--json"], runner=runner) == [entry]


async def test_missing_or_stale_local_session_stops_before_rdt_attempts_profile_access(monkeypatch):
    from openbiliclaw.sources import reddit_tasks as rt

    monkeypatch.setattr(rt, "_rdt_saved_credential_state", lambda: ("expired", "stale"))
    monkeypatch.setattr(
        rt, "run_reddit_command", lambda *_a, **_kw: pytest.fail("must not start rdt")
    )
    ctx = AgentToolContext(research_backends=(RedditPlatformSearchBackend(backend="rdt"),))
    turn = ResearchTurn("跨平台研究，在 Reddit 搜索 AI", build_agent_tool_registry(ctx))
    name, args = turn.next_action()
    result = await turn.dispatch(name, args)
    assert not result.ok and result.reason == "login_required"


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ({"ok": False, "error": {"code": "forbidden"}}, "access_blocked"),
        ({"ok": True, "data": {"kind": "Listing", "data": {}}}, "invalid_response"),
        ({"unknown": []}, "invalid_response"),
        ({"ok": True, "data": {"kind": "Listing", "data": {"children": []}}}, ""),
    ],
)
def test_rdt_error_or_malformed_payload_is_not_a_valid_empty_listing(raw, reason):
    from openbiliclaw.sources.reddit_tasks import RedditCommandError, run_reddit_command

    def runner(args, *, timeout):
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(raw))

    args = ["rdt", "search", "AI", "--json"]
    if not reason:
        assert run_reddit_command(args, runner=runner) == []
        return
    with pytest.raises(RedditCommandError) as exc:
        run_reddit_command(args, runner=runner)
    assert exc.value.code == reason
