"""Regression tests for P0/P1 audit fixes across sources, bilibili, packaging, docker & tailnet."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from openbiliclaw import network
from openbiliclaw.bilibili import search_backoff
from openbiliclaw.bilibili.api import BilibiliAPIClient, BilibiliAPIError
from openbiliclaw.bilibili.auth import AuthManager
from openbiliclaw.bilibili.browser import BilibiliBrowser, BrowserCommandError
from openbiliclaw.sources import browser as browser_module
from openbiliclaw.sources import reddit_tasks, source_bootstrap
from openbiliclaw.sources.bangumi import (
    bangumi_collection_to_event,
    fetch_bangumi_public_collection_events,
)
from openbiliclaw.sources.bili_tasks import BiliTaskQueue
from openbiliclaw.sources.browser import BrowserManager
from openbiliclaw.sources.browser_workflow import BrowserWorkflowItem, BrowserWorkflowResult
from openbiliclaw.sources.douyin_auth import DouyinCookieManager
from openbiliclaw.sources.dy_tasks import DyTaskQueue
from openbiliclaw.sources.identity_keys import dedup_key, tweet_id_from_url
from openbiliclaw.sources.instagram_tasks import INSTAGRAM_BOOTSTRAP_SCOPES, InstagramTaskQueue
from openbiliclaw.sources.link_ingest import LinkIngestor, _link_ingest_proxy_for_url
from openbiliclaw.sources.linuxdo_tasks import LinuxdoTaskQueue
from openbiliclaw.sources.llm_extractor import extract_content_from_page
from openbiliclaw.sources.secret_store import SecretJsonStore
from openbiliclaw.sources.task_result_protocol import (
    complete_staged_result,
    mutate_unstaged_result,
)
from openbiliclaw.sources.tiktok_auth import TiktokCookieManager
from openbiliclaw.sources.tiktok_web import TiktokWebIdentity, _probe_tiktok_sync
from openbiliclaw.sources.tools import SourceToolDispatcher
from openbiliclaw.sources.v2ex_tasks import (
    V2EXTaskQueue,
    _merge_v2ex_result_payload,
    v2ex_bootstrap_items_to_events,
)
from openbiliclaw.sources.workflow_service import WorkflowService
from openbiliclaw.sources.x_auth import XCookieManager
from openbiliclaw.sources.x_client import XClient, XClientError, _map_exception
from openbiliclaw.sources.xhs_tasks import XhsTaskQueue
from openbiliclaw.storage.database import Database

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    database.initialize()
    return database


# ── P0-3: llm_extractor protocol validation ──────────────────────────────────


async def test_llm_extractor_rejects_non_http_urls() -> None:
    class _FakeLLM:
        async def complete_structured_task(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                content=json.dumps(
                    [
                        {"title": "XSS 1", "url": "javascript:alert(1)"},
                        {"title": "XSS 2", "url": "  JaVaScRiPt:alert(document.cookie)"},
                        {"title": "Data URI", "url": "data:text/html,<script>alert(1)</script>"},
                        {"title": "File URI", "url": "file:///etc/passwd"},
                        {"title": "Safe HTTPS", "url": "https://example.com/ok"},
                        {"title": "Safe Relative", "url": "/post/42"},
                    ]
                )
            )

    items = await extract_content_from_page(
        "long enough page content " * 10,
        source_platform="web",
        llm_service=_FakeLLM(),
        base_url="https://example.com/list",
    )
    by_title = {item.title: item.content_url for item in items}
    assert by_title["XSS 1"] == ""
    assert by_title["XSS 2"] == ""
    assert by_title["Data URI"] == ""
    assert by_title["File URI"] == ""
    assert by_title["Safe HTTPS"] == "https://example.com/ok"
    assert by_title["Safe Relative"] == "https://example.com/post/42"


# ── P0-5: link_ingest SSRF protection & overseas proxy routing ───────────────


@pytest.mark.parametrize(
    "ssrf_url",
    [
        "http://127.0.0.1:8420/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/admin",
        "http://10.0.0.1/secret",
        "http://[::1]/secret",
    ],
)
async def test_link_ingest_blocks_direct_ssrf_urls(ssrf_url: str) -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(
            200, content=b"<title>Leaked</title>", headers={"content-type": "text/html"}
        )

    ingestor = LinkIngestor(transport=httpx.MockTransport(handler))
    link = await ingestor._ingest_one(ssrf_url)
    assert link.status == "failed"
    assert called is False


async def test_link_ingest_blocks_ssrf_redirect_hop() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if str(request.url) == "https://b23.tv/evil":
            return httpx.Response(
                302,
                headers={"Location": "http://169.254.169.254/latest/meta-data/"},
            )
        return httpx.Response(
            200, content=b"<title>Metadata</title>", headers={"content-type": "text/html"}
        )

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    ingestor = LinkIngestor(
        transport=httpx.MockTransport(handler),
        resolver=public_resolver,
    )
    result = await ingestor.ingest("https://b23.tv/evil")
    assert result.links[0].status == "failed"
    assert requested == ["https://b23.tv/evil"]


async def test_link_ingest_blocks_dns_resolving_to_private_ip() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(
            200, content=b"<title>Internal</title>", headers={"content-type": "text/html"}
        )

    async def private_resolver(_host: str, _port: int) -> list[str]:
        return ["10.0.0.5"]

    ingestor = LinkIngestor(
        transport=httpx.MockTransport(handler),
        resolver=private_resolver,
    )
    result = await ingestor.ingest("https://rebind.example.com/page")
    assert result.links[0].status == "failed"
    assert called is False


def test_link_ingest_routes_proxy_by_requires_overseas_network() -> None:
    network.set_outbound_proxy("http://127.0.0.1:7890", mode="custom")
    try:
        assert _link_ingest_proxy_for_url("https://www.bilibili.com/video/BV1xx411c7mD") is None
        assert _link_ingest_proxy_for_url("https://www.zhihu.com/question/123") is None
        assert _link_ingest_proxy_for_url("https://www.xiaohongshu.com/explore/abc") is None
        assert (
            _link_ingest_proxy_for_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
            == "http://127.0.0.1:7890"
        )
        assert (
            _link_ingest_proxy_for_url("https://x.com/user/status/123") == "http://127.0.0.1:7890"
        )
    finally:
        network.set_outbound_proxy("", mode="direct")


# ── P0-15: reddit_tasks removes in-process CliRunner ─────────────────────────


def test_reddit_tasks_removes_clirunner_and_enforces_subprocess_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert not hasattr(reddit_tasks, "_run_rdt_cli_in_process")
    captured: dict[str, Any] = {}
    orig_stdout = sys.stdout
    orig_stderr = sys.stderr

    monkeypatch.setattr(reddit_tasks, "_default_which", lambda _name: None)
    monkeypatch.setattr(reddit_tasks, "_rdt_cli_module_available", lambda: True)
    monkeypatch.setattr(
        reddit_tasks,
        "outbound_cli_environment",
        lambda: {"PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy:7890"},
    )

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["cmd"] = cmd
        captured.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"ok": true}', stderr="")

    monkeypatch.setattr(reddit_tasks.subprocess, "run", fake_run)
    completed = reddit_tasks._subprocess_run(["rdt", "status", "--json"], timeout=7.5)

    assert completed.returncode == 0
    assert captured["timeout"] == 7.5
    assert captured["env"]["HTTPS_PROXY"] == "http://proxy:7890"
    assert sys.stdout is orig_stdout
    assert sys.stderr is orig_stderr


# ── P1: sources/tools.py whitespace approval bypass ──────────────────────────


def test_source_tool_dispatcher_strips_whitespace_before_web_approval_check(db: Database) -> None:
    dispatcher = SourceToolDispatcher(db)
    res_create = dispatcher.dispatch(
        {
            "name": " create_source ",
            "arguments": {"source_type": "  web  ", "url": "https://example.com/rss.xml"},
        }
    )
    assert "确认卡" in res_create
    assert db.get_all_recipes() == []

    res_blank = dispatcher.dispatch(
        {
            "name": "create_source",
            "arguments": {"source_type": "   ", "url": "https://example.com/rss.xml"},
        }
    )
    assert "确认卡" in res_blank

    db.save_source_recipe(
        {"id": "web-r1", "source_type": "web", "name": "Example", "strategy": "feed"}
    )
    res_toggle = dispatcher.dispatch(
        {
            "name": " toggle_source ",
            "arguments": {"id": "  web-r1  ", "enabled": False},
        }
    )
    assert "确认卡" in res_toggle
    assert db.get_all_recipes()[0]["enabled"] is True


# ── P1: SecretJsonStore & 5 credential stores ────────────────────────────────


def test_secret_json_store_atomic_0600_and_corrupt_json_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_path = tmp_path / "secret.json"
    store = SecretJsonStore(secret_path)
    store.save({"token": "abc"})
    if os.name != "nt":
        assert stat.S_IMODE(secret_path.stat().st_mode) == 0o600
    assert store.load() == {"token": "abc"}

    # Corrupt JSON returns None without raising.
    secret_path.write_text("{corrupt", encoding="utf-8")
    assert store.load() is None

    # All 4 cookie managers + reddit credential store handle corrupt JSON safely & set 0o600.
    bili_auth = AuthManager(tmp_path)
    bili_auth.set_cookie("SESSDATA=1")
    if os.name != "nt":
        assert stat.S_IMODE((tmp_path / "bilibili_cookie.json").stat().st_mode) == 0o600
    (tmp_path / "bilibili_cookie.json").write_text("{broken", encoding="utf-8")
    assert bili_auth.load_cookie() == ""

    dy_mgr = DouyinCookieManager(tmp_path)
    dy_mgr.set_cookie("sessionid=2")
    if os.name != "nt":
        assert stat.S_IMODE(dy_mgr.cookie_path.stat().st_mode) == 0o600
    dy_mgr.cookie_path.write_text("{broken", encoding="utf-8")
    assert dy_mgr.load_cookie() == ""
    assert dy_mgr.load_record() is None

    tt_mgr = TiktokCookieManager(tmp_path)
    tt_mgr.set_cookie("sessionid=3")
    if os.name != "nt":
        assert stat.S_IMODE(tt_mgr.cookie_path.stat().st_mode) == 0o600
    tt_mgr.cookie_path.write_text("{broken", encoding="utf-8")
    assert tt_mgr.load_cookie() == ""

    x_mgr = XCookieManager(tmp_path)
    x_mgr.set_cookie("auth_token=a; ct0=b")
    if os.name != "nt":
        assert stat.S_IMODE(x_mgr.cookie_path.stat().st_mode) == 0o600
    x_mgr.cookie_path.write_text("{broken", encoding="utf-8")
    assert x_mgr.load_cookie() == ""

    rdt_file = tmp_path / "rdt_cred.json"
    monkeypatch.setattr(reddit_tasks, "_rdt_credential_file", lambda: rdt_file)
    sync_res = reddit_tasks.sync_rdt_credential_from_cookie_header("reddit_session=xyz")
    assert sync_res.has_cookie is True
    if os.name != "nt":
        assert stat.S_IMODE(rdt_file.stat().st_mode) == 0o600
    rdt_file.write_text("{broken", encoding="utf-8")
    assert reddit_tasks.rdt_credential_cookie_names() == ()
    assert reddit_tasks.rdt_credential_saved_at() == ""


# ── P1: No executescript() implicit commit + no xhs INSERT OR IGNORE on init ─


def test_task_queues_do_not_implicitly_commit_caller_transaction_or_write_on_init(
    db: Database,
) -> None:
    # First instantiation creates tables once per Database instance.
    xhs_q = XhsTaskQueue(db)
    DyTaskQueue(db)
    BiliTaskQueue(db)
    V2EXTaskQueue(db)

    # Subsequent XhsTaskQueue.__init__ + runtime_state() must NOT perform
    # per-instantiation INSERT OR IGNORE writes.
    db.conn.execute("DELETE FROM xhs_task_runtime_state")
    db.conn.commit()
    xhs_q2 = XhsTaskQueue(db)
    assert db.conn.execute("SELECT COUNT(*) FROM xhs_task_runtime_state").fetchone()[0] == 0
    assert xhs_q.runtime_state()["rate_limited"] is False
    assert xhs_q2.runtime_state()["rate_limited"] is False
    assert db.conn.execute("SELECT COUNT(*) FROM xhs_task_runtime_state").fetchone()[0] == 0

    # Second instantiation inside an active caller transaction must NOT commit it!
    db.conn.execute("CREATE TABLE IF NOT EXISTS _tx_probe (v TEXT)")
    db.conn.commit()
    db.conn.execute("BEGIN")
    db.conn.execute("INSERT INTO _tx_probe (v) VALUES ('uncommitted')")
    XhsTaskQueue(db)
    DyTaskQueue(db)
    BiliTaskQueue(db)
    V2EXTaskQueue(db)
    assert db.conn.in_transaction is True
    db.conn.rollback()
    assert db.conn.execute("SELECT COUNT(*) FROM _tx_probe").fetchone()[0] == 0


# ── P1: bilibili search backoff cross-process clear + api locks/signing/checks


def test_bilibili_search_backoff_clear_propagates_and_does_not_resurrect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_file = tmp_path / "backoff.json"
    search_backoff.configure_search_backoff_state_path(state_file)
    try:
        for attr, val in (
            ("_search_cooldown_until", 0.0),
            ("_search_cooldown_level", 0),
            ("_search_voucher_block_streak", 0),
            ("_search_dom_fallback_until", 0.0),
            ("_search_cooldown_activated_mono", 0.0),
            ("_search_cooldown_activated_wall", 0.0),
            ("_search_cooldown_probe_used", False),
            ("_search_backoff_cleared_wall", 0.0),
            ("_search_backoff_generation", 0),
        ):
            monkeypatch.setattr(BilibiliAPIClient, attr, val)

        BilibiliAPIClient._activate_search_cooldown(base_seconds=600.0)
        # Snapshot Process B's in-memory state while cooldown is active.
        proc_b_until = BilibiliAPIClient._search_cooldown_until
        proc_b_activated_wall = BilibiliAPIClient._search_cooldown_activated_wall
        proc_b_level = BilibiliAPIClient._search_cooldown_level

        # Process A clears the cooldown after a successful probe.
        BilibiliAPIClient._clear_search_cooldown_after_probe()

        # Restore Process B's stale in-memory state (before it noticed the clear).
        monkeypatch.setattr(BilibiliAPIClient, "_search_cooldown_until", proc_b_until)
        monkeypatch.setattr(
            BilibiliAPIClient, "_search_cooldown_activated_wall", proc_b_activated_wall
        )
        monkeypatch.setattr(BilibiliAPIClient, "_search_cooldown_level", proc_b_level)
        monkeypatch.setattr(BilibiliAPIClient, "_search_backoff_cleared_wall", 0.0)
        monkeypatch.setattr(BilibiliAPIClient, "_search_backoff_generation", 0)

        # Process B persisting its stale snapshot must NOT resurrect the cleared cooldown.
        BilibiliAPIClient._persist_search_backoff()
        shared = search_backoff.read_shared_backoff()
        assert shared is not None
        assert shared.cooldown_until == 0.0

        # Process B checking remaining cooldown adopts Process A's clear immediately.
        assert BilibiliAPIClient.search_cooldown_remaining() == 0.0
    finally:
        search_backoff.configure_search_backoff_state_path(None)


def test_search_backoff_state_path_does_not_permanently_cache_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_backoff, "_state_path_override", search_backoff._UNSET)
    monkeypatch.setattr(search_backoff, "_default_path_resolved", False)
    monkeypatch.setattr(search_backoff, "_resolved_default_path", None)

    attempts = {"n": 0}

    def flaky_load_config() -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("config not ready yet")
        return SimpleNamespace(data_path=tmp_path)

    monkeypatch.setattr("openbiliclaw.config.load_config", flaky_load_config)
    assert search_backoff._state_path() is None
    assert search_backoff._state_path() == tmp_path / "bilibili_search_backoff.json"


async def test_bilibili_api_wbi_lock_json_error_signing_and_code_checks() -> None:
    nav_calls = 0
    seen_player_params: dict[str, Any] = {}

    class _FakeResp:
        def __init__(self, payload: Any, *, invalid_json: bool = False) -> None:
            self._payload = payload
            self._invalid_json = invalid_json

        def raise_for_status(self) -> None:
            return None

        def json(self) -> Any:
            if self._invalid_json:
                raise ValueError("not json")
            return self._payload

    class _FakeClient:
        headers: dict[str, str] = {"User-Agent": "test"}

        async def get(self, url: str, params: Any = None, headers: Any = None) -> _FakeResp:
            nonlocal nav_calls
            if url.endswith("/x/web-interface/nav"):
                nav_calls += 1
                await asyncio.sleep(0.02)
                return _FakeResp(
                    {
                        "code": 0,
                        "data": {
                            "wbi_img": {
                                "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                                "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                            }
                        },
                    }
                )
            if url.endswith("/x/player/pagelist"):
                return _FakeResp(
                    {"code": 0, "data": [{"cid": 99, "page": 1, "part": "P1", "duration": 60}]}
                )
            if url.endswith("/x/player/wbi/playurl"):
                return _FakeResp(
                    {
                        "code": 0,
                        "data": {
                            "timelength": 60000,
                            "accept_quality": [],
                            "accept_description": [],
                        },
                    }
                )
            if url.endswith("/x/player/wbi/v2"):
                seen_player_params.update(params or {})
                return _FakeResp({"code": 0, "data": {"subtitle": {"subtitles": []}}})
            if url.endswith("/x/web-interface/archive/related"):
                return _FakeResp({"code": -412, "message": "blocked"})
            if url.endswith("/x/web-interface/ranking/v2"):
                return _FakeResp(None, invalid_json=True)
            return _FakeResp({"code": 0, "data": {}})

        async def aclose(self) -> None:
            return None

    client = BilibiliAPIClient(min_request_interval=0.0)
    client._client = _FakeClient()  # type: ignore[assignment]

    # Concurrent _get_wbi_keys calls only hit /nav once due to _wbi_lock.
    k1, k2, k3 = await asyncio.gather(
        client._get_wbi_keys(),
        client._get_wbi_keys(),
        client._get_wbi_keys(),
    )
    assert k1 == k2 == k3
    assert nav_calls == 1

    # get_play_info signs /x/player/wbi/v2 with WBI w_rid & wts.
    await client.get_play_info("BV1xx411c7mD", cid=99)
    assert "w_rid" in seen_player_params
    assert "wts" in seen_player_params

    # get_related_videos checks code != 0.
    with pytest.raises(BilibiliAPIError):
        await client.get_related_videos("BV1xx411c7mD")

    # get_ranking wraps invalid JSON in BilibiliAPIError.
    with pytest.raises(BilibiliAPIError, match="invalid JSON"):
        await client.get_ranking()


async def test_bilibili_browser_communicate_timeout_kills_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed = False

    class _HangingProcess:
        returncode = None

        async def communicate(self) -> tuple[bytes, bytes]:
            await asyncio.sleep(10)
            return b"", b""

        def kill(self) -> None:
            nonlocal killed
            killed = True

        async def wait(self) -> int:
            return -9

    async def fake_exec(*_cmd: str, **_kwargs: Any) -> _HangingProcess:
        return _HangingProcess()

    monkeypatch.setattr("openbiliclaw.bilibili.browser.asyncio.create_subprocess_exec", fake_exec)
    browser = BilibiliBrowser(executable="agent-browser", timeout=0.05)
    with pytest.raises(BrowserCommandError, match="timed out"):
        await browser.navigate("https://www.bilibili.com")
    assert killed is True


# ── P1: source_bootstrap stale reclaim, failed dedupe exclusion, weibo seed ──


def test_source_bootstrap_reclaims_stale_in_progress_across_platforms(db: Database) -> None:
    dy_q = DyTaskQueue(db)
    stale_id = dy_q.enqueue_with_id("bootstrap_profile", {"scopes": ["dy_like"]}, daily_budget=10)
    assert stale_id is not None
    # Simulate a wedged MV3 task claimed 2 hours ago.
    db.conn.execute(
        "UPDATE dy_tasks SET status = 'in_progress', "
        "claimed_at = datetime('now', '-2 hours') WHERE id = ?",
        (stale_id,),
    )
    db.conn.commit()

    # Another platform (xhs) must not be deadlocked by dy's stale in_progress task.
    res = source_bootstrap.enqueue_xhs_bootstrap(db)
    assert res.created is True
    assert res.reason == "created"
    assert dy_q.get(stale_id)["status"] == "failed"


def test_source_bootstrap_excludes_failed_from_dedup_and_seeds_weibo(db: Database) -> None:
    assert "failed" not in source_bootstrap._RECENT_TASK_STATUSES

    xhs_q = XhsTaskQueue(db)
    failed_id = xhs_q.enqueue_with_id("bootstrap_profile", {"scopes": ["saved"]}, daily_budget=10)
    assert failed_id is not None
    xhs_q.fail(failed_id, error="transient_error")

    res = source_bootstrap.enqueue_xhs_bootstrap(db, force=False)
    assert res.created is True
    assert res.task_id != failed_id

    class _Mem:
        def __init__(self) -> None:
            self.state: dict[str, Any] = {}

        def update_source_bootstrap_state(self, mutator: Any) -> None:
            self.state = mutator(dict(self.state))

    mem = _Mem()
    seeded = source_bootstrap.seed_guided_init_attempts(mem, {"weibo": "ok"})
    assert seeded == ("weibo",)
    assert "weibo" in mem.state["source_incremental"]["last_success_at"]


# ── P1: identity_keys & v2ex_tasks ───────────────────────────────────────────


def test_identity_keys_domain_check_and_v2ex_dedup() -> None:
    assert tweet_id_from_url("https://weibo.com/status/123456") == ""
    assert tweet_id_from_url("https://m.weibo.cn/status/123456") == ""
    assert dedup_key("https://weibo.com/status/123456") == ""
    assert dedup_key("https://x.com/alice/status/999") == "x:999"
    assert dedup_key("https://twitter.com/i/status/888") == "x:888"
    assert dedup_key("https://www.v2ex.com/t/123456#reply10") == "v2ex:topic:123456"
    assert dedup_key("https://www.v2ex.com/go/Python") == "v2ex:node:python"


def test_v2ex_tasks_preserves_multi_replies_sanitizes_fail_and_timestamps_events(
    db: Database,
) -> None:
    merged, _added = _merge_v2ex_result_payload(
        {},
        items=[
            {"scope": "public_replies", "topic_id": "101", "title": "T", "reply_text": "Reply 1"},
            {"scope": "public_replies", "topic_id": "101", "title": "T", "reply_text": "Reply 2"},
        ],
    )
    assert len(merged["items"]) == 1
    assert merged["items"][0]["reply_excerpts"] == ["Reply 1", "Reply 2"]

    events = v2ex_bootstrap_items_to_events(merged["items"])
    assert events[0]["metadata"]["reply_excerpts"] == ["Reply 1", "Reply 2"]
    assert events[0]["metadata"]["timestamp"]

    q = V2EXTaskQueue(db)
    task_id = q.enqueue_with_id("bootstrap_profile", {"scopes": ["favorite_topics"]})
    assert task_id is not None
    q.fail(
        task_id,
        error="net_err",
        debug={
            "cookie": "secret=1",
            "html": "<html>raw</html>",
            "headers": {"Authorization": "Bearer x"},
            "username": "alice",
        },
    )
    row = q.get(task_id)
    assert row is not None
    result = json.loads(str(row["result_json"]))
    assert result["error"] == "net_err"
    assert "cookie" not in result.get("debug", {})
    assert "html" not in result.get("debug", {})
    assert "headers" not in result.get("debug", {})
    assert result["debug"]["username"] == "alice"


# ── P1: x_client cookie stripping, session close, safe _map_exception ────────


def test_x_client_strips_cookie_validates_host_closes_session_and_maps_import_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from twitter_cli import client as twitter_client

    # 1. Proxy change closes old session.
    closed = {"called": False}

    class _OldSession:
        def close(self) -> None:
            closed["called"] = True

    class _FakeTC:
        def __init__(self, _a: str, _c: str) -> None:
            pass

    with monkeypatch.context() as mp:
        mp.setattr(twitter_client, "TwitterClient", _FakeTC)
        mp.setattr(twitter_client, "_cffi_session", _OldSession())
        mp.setattr(twitter_client, "_openbiliclaw_proxy", "http://old:1", raising=False)
        mp.setattr(XClient, "_build_transaction", lambda _self: None)
        try:
            network.set_outbound_proxy("http://new:2", mode="custom")
            XClient(cookie="auth_token=a; ct0=b")._client()
        finally:
            network.set_outbound_proxy("", mode="direct")
    assert closed["called"] is True

    # 2. _build_transaction strips cookie for abs.twimg.com and blocks untrusted hosts.
    sent_headers: list[tuple[str, dict[str, str]]] = []

    class _FakeSess:
        def get(self, url: str, headers: dict[str, str], timeout: int = 15) -> Any:
            sent_headers.append((url, dict(headers)))
            return SimpleNamespace(content=b"<html></html>", text="js")

    monkeypatch.setattr(twitter_client, "_get_cffi_session", lambda: _FakeSess())
    import x_client_transaction.utils as xct_utils

    monkeypatch.setattr(
        xct_utils,
        "get_ondemand_file_url",
        lambda **_kw: "https://evil.example.com/ondemand.js",
    )
    assert XClient(cookie="auth_token=secret; ct0=csrf")._build_transaction() is None
    # Only x.com/home was requested; evil host was blocked before session.get!
    assert [url for url, _ in sent_headers] == ["https://x.com/home"]

    sent_headers.clear()
    monkeypatch.setattr(
        xct_utils,
        "get_ondemand_file_url",
        lambda **_kw: "https://abs.twimg.com/responsive-web/client-web/ondemand.s.123a.js",
    )
    import x_client_transaction as xct_mod

    monkeypatch.setattr(xct_mod, "ClientTransaction", lambda **_kw: object())
    assert XClient(cookie="auth_token=secret; ct0=csrf")._build_transaction() is not None
    assert len(sent_headers) == 2
    assert "cookie" in {k.lower() for k in sent_headers[0][1]}
    assert "cookie" not in {k.lower() for k in sent_headers[1][1]}

    # 3. _map_exception handles missing twitter_cli gracefully.
    monkeypatch.setitem(sys.modules, "twitter_cli", None)
    monkeypatch.setitem(sys.modules, "twitter_cli.client", None)
    mapped = _map_exception(ModuleNotFoundError("No module named 'twitter_cli'"))
    assert isinstance(mapped, XClientError)


# ── P1: tiktok_web locking, invalidate clears msToken & rotates device_id ────


def test_tiktok_web_invalidate_rotates_device_id_and_probe_closes_session() -> None:
    closed_count = 0

    class _FakeCookies:
        def __init__(self) -> None:
            self._data: dict[str, str] = {"msToken": "stale-token"}

        def get(self, key: str) -> str | None:
            return self._data.get(key)

        def set(self, key: str, value: str, **_kw: Any) -> None:
            self._data[key] = value

        def delete(self, key: str) -> None:
            self._data.pop(key, None)

    class _FakeSession:
        def __init__(self) -> None:
            self.cookies = _FakeCookies()
            self.headers: dict[str, str] = {}

        def get(self, _url: str, **_kw: Any) -> Any:
            return SimpleNamespace(status_code=200, content=b'{"message": "success"}', headers={})

        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1

    identity = TiktokWebIdentity(session_factory=_FakeSession)
    old_device_id = identity.device_id
    identity._ensure_session()
    assert identity.ms_token() == "stale-token"
    identity.invalidate()
    assert identity.ms_token() == ""
    assert identity.device_id != old_device_id
    assert closed_count == 1

    status = _probe_tiktok_sync("sessionid=abc", session_factory=_FakeSession)
    assert status.authenticated is True
    assert closed_count == 2


# ── P1: task_result_protocol, bili_tasks, linuxdo_tasks ──────────────────────


def test_task_result_protocol_rejects_empty_claim_token_and_protects_terminal(
    db: Database,
) -> None:
    ig_q = InstagramTaskQueue(db)
    task_id = ig_q.enqueue_with_id("bootstrap_events", {"scopes": list(INSTAGRAM_BOOTSTRAP_SCOPES)})
    assert task_id is not None

    # Unclaimed pending row has empty claim_token: empty candidate must be rejected!
    with pytest.raises(PermissionError, match="task_claim_conflict"):
        mutate_unstaged_result(
            db,
            table="instagram_tasks",
            task_id=task_id,
            mutate=lambda cur: cur,
            expected_claim_token="",
        )

    # Linuxdo fail enforces claim token and complete_staged_result is idempotent on failed.
    ld_q = LinuxdoTaskQueue(db)
    ld_id = ld_q.enqueue_with_id("bootstrap_events", {"scopes": ["linuxdo_bookmarks"]})
    assert ld_id is not None
    claimed = ld_q.next_pending()
    assert claimed is not None
    token = str(claimed["claim_token"])
    with pytest.raises(PermissionError, match="task_claim_conflict"):
        ld_q.fail(ld_id, error="bad", expected_claim_token="wrong-token")
    assert ld_q.fail(ld_id, error="real_err", expected_claim_token=token) is True
    # Idempotent retry of complete_staged_result on failed-staged task returns False.
    assert (
        complete_staged_result(db, table="linuxdo_tasks", task_id=ld_id, expected_claim_token=token)
        is False
    )

    # BiliTaskQueue refuses to overwrite completed -> failed or failed -> completed.
    bili_q = BiliTaskQueue(db)
    b_id = bili_q.enqueue_with_id("search", {"query": "test"}, daily_budget=0)
    assert b_id is not None
    bili_q.merge_result(b_id, videos=[{"bvid": "BV1", "title": "t"}], complete=True)
    assert bili_q.fail(b_id, error="late_error") is False
    assert bili_q.get(b_id)["status"] == "completed"

    b_id2 = bili_q.enqueue_with_id("search", {"query": "test2"}, daily_budget=0)
    assert b_id2 is not None
    assert bili_q.fail(b_id2, error="failed_first") is True
    assert bili_q.merge_result(b_id2, videos=[{"bvid": "BV2", "title": "t"}], complete=True) == []
    assert bili_q.get(b_id2)["status"] == "failed"


# ── P1: bangumi, douyin_plugin_search, sources/browser, ego, workflow_service


async def test_bangumi_build_event_tags_validation_and_max_pages() -> None:
    ev_str_tags = bangumi_collection_to_event(
        {
            "subject_id": 100,
            "type": 1,
            "subject": {"type": 2, "name_cn": "攻壳机动队"},
            "tags": "anime",
        },
        username="u1",
    )
    assert ev_str_tags is not None
    assert ev_str_tags["source_platform"] == "bangumi"
    assert ev_str_tags["content_id"] == "100"
    assert ev_str_tags["context"] != ""
    assert ev_str_tags["metadata"]["collection_tags"] == []

    ev_int_tags = bangumi_collection_to_event(
        {"subject_id": 101, "type": 1, "subject": {"type": 2, "name_cn": "星际牛仔"}, "tags": 123},
        username="u1",
    )
    assert ev_int_tags is not None
    assert ev_int_tags["metadata"]["collection_tags"] == []

    calls = 0

    class _InfinitePrivateClient:
        async def get_user_collections(self, *_args: Any, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            return SimpleNamespace(
                data=[
                    {
                        "subject_id": calls,
                        "type": 1,
                        "private": True,
                        "subject": {"type": 2, "name": "x"},
                    }
                ],
                limit=1,
                total=10_000,
            )

    events = await fetch_bangumi_public_collection_events(
        _InfinitePrivateClient(),
        username="u1",
        subject_types=("anime",),
        limit=10,
        max_pages=3,
    )
    assert events == []
    assert calls == 3


async def test_sources_browser_cdp_validates_url_and_closes_new_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx_closed = False

    class _Page:
        async def goto(self, _url: str, **_kw: Any) -> None:
            return None

        async def wait_for_load_state(self, *_a: Any, **_kw: Any) -> None:
            return None

        async def evaluate(self, _script: str) -> dict[str, Any]:
            return {"text": "ok", "anchors": []}

        async def close(self) -> None:
            return None

    class _Ctx:
        async def new_page(self) -> _Page:
            return _Page()

        async def close(self) -> None:
            nonlocal ctx_closed
            ctx_closed = True

    class _Browser:
        contexts: list[Any] = []

        async def new_context(self) -> _Ctx:
            return _Ctx()

        async def close(self) -> None:
            return None

    class _PW:
        def __init__(self) -> None:
            self.chromium = SimpleNamespace(connect_over_cdp=self._connect)

        async def _connect(self, _url: str) -> _Browser:
            return _Browser()

        async def __aenter__(self) -> _PW:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(browser_module, "_async_playwright", lambda: _PW())

    async def public_resolver(_host: str, _port: int) -> list[str]:
        return ["93.184.216.34"]

    bm = BrowserManager(cdp_url="http://127.0.0.1:9222", resolver=public_resolver)
    with pytest.raises(ValueError):
        await bm.get_page_snapshot("file:///etc/passwd")
    with pytest.raises(ValueError):
        await bm.get_page_snapshot("http://127.0.0.1:8420/api/health")
    with pytest.raises(ValueError):
        await bm.get_page_snapshot("http://169.254.169.254/latest/meta-data/")

    snap = await bm.get_page_snapshot("https://example.com/")
    assert snap.text == "ok"
    assert ctx_closed is True


def test_workflow_service_handles_non_default_port_urls() -> None:
    result = BrowserWorkflowResult(
        status="ok",
        items=[
            BrowserWorkflowItem(
                title="Internal Port Article",
                url="https://example.com:8443/post/1",
            )
        ],
    )
    fetched = WorkflowService._browser_fetch_result(
        {"origin": "https://example.com:8443"},
        result,
        limit=10,
    )
    assert len(fetched.items) == 1
    assert fetched.items[0].content_url == "https://example.com:8443/post/1"
    assert fetched.items[0].content_id.startswith("url-")


# ── P1: Ego host/setup, packaging, docker, install.ps1, Go tailnet ───────────


def test_ego_host_sets_utf8_and_ego_setup_shields_detach_without_force() -> None:
    ego_host = (REPO_ROOT / "src/openbiliclaw/sources/ego_host.mjs").read_text(encoding="utf-8")
    assert "connection.setEncoding('utf8')" in ego_host

    ego_setup = (REPO_ROOT / "src/openbiliclaw/sources/ego_setup.py").read_text(encoding="utf-8")
    assert "asyncio.shield(detach_task)" in ego_setup
    assert '"-force"' not in ego_setup


def test_packaging_entry_quotes_log_path_and_stops_tray_on_system_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location(
        "obc_packaging_entry_audit", REPO_ROOT / "packaging" / "entry.py"
    )
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    evil_dir = tmp_path / 'bad$(touch_pwn)"dir'
    evil_dir.mkdir(parents=True)
    evil_log = evil_dir / "desktop.log"
    evil_log.write_text("hi\n", encoding="utf-8")

    monkeypatch.setattr(entry.sys, "platform", "darwin")
    monkeypatch.setattr(entry.os, "name", "posix")
    monkeypatch.setattr(
        entry.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess([], 0, "", ""),
    )
    entry._view_runtime_logs(evil_log)
    script = (evil_dir / "view-logs.command").read_text(encoding="utf-8")
    assert f'"{evil_log}"' not in script
    assert "'" in script

    # Verify entry.py registers SIGTERM and catches BaseException in tray _serve.
    entry_src = (REPO_ROOT / "packaging/entry.py").read_text(encoding="utf-8")
    assert "signal.SIGTERM" in entry_src
    assert "except BaseException" in entry_src
    assert "icon.stop()" in entry_src


def test_packaging_iss_install_ps1_docker_and_tailnet_hardening() -> None:
    iss = (REPO_ROOT / "packaging/openbiliclaw.iss").read_text(encoding="utf-8")
    assert "[InstallDelete]" in iss
    assert "{app}\\sponsored" in iss

    ps1 = (REPO_ROOT / "scripts/install.ps1").read_text(encoding="utf-8")
    assert "sys.executable" in ps1
    assert "$ErrorActionPreference = 'Continue'" in ps1

    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER openbiliclaw" in dockerfile
    assert "rm -rf /app/.sponsored" in dockerfile
    assert "ProxyHandler({})" in dockerfile

    compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:8420:8420"' in compose
    assert "ProxyHandler({})" in compose

    prebuilt = (REPO_ROOT / "docker-compose.prebuilt.yml").read_text(encoding="utf-8")
    assert "openbiliclaw-backend:${OPENBILICLAW_VERSION:-latest}" in prebuilt
    assert '"127.0.0.1:8420:8420"' in prebuilt
    assert "ProxyHandler({})" in prebuilt

    https_compose = (REPO_ROOT / "docker-compose.https.yml").read_text(encoding="utf-8")
    assert "--noproxy '*'" in https_compose

    relay_compose = (REPO_ROOT / "deploy/sponsored-relay/compose.yaml").read_text(encoding="utf-8")
    assert "--signature /runtime/sponsored-policy.sig" in relay_compose
    assert "pids_limit: 512" in relay_compose
    assert "ProxyHandler({})" in relay_compose

    tailnet_go = (REPO_ROOT / "cmd/openbiliclaw-tailnet/main.go").read_text(encoding="utf-8")
    assert "shutdownTimeout    = 2 * time.Second" in tailnet_go
    assert "httpServer.Close()" in tailnet_go


@pytest.mark.asyncio
async def test_safe_web_transport_decompresses_gzip_and_deflate_and_blocks_zip_bombs() -> None:
    import gzip
    import zlib

    from openbiliclaw.sources.web_public import SafeWebTransport, WebFetchError

    class _ChunkedStream(httpx.AsyncByteStream):
        def __init__(self, payload: bytes, chunk_size: int = 32) -> None:
            self._payload = payload
            self._chunk_size = chunk_size

        async def __aiter__(self):  # type: ignore[override]
            for idx in range(0, len(self._payload), self._chunk_size):
                yield self._payload[idx : idx + self._chunk_size]

        async def aclose(self) -> None:
            return None

    async def _public_resolver(_host: str, _port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)

    html_body = b"<html><head><title>Gzipped Public Page</title></head><body>ok</body></html>"
    gzipped = gzip.compress(html_body)
    deflated = zlib.compress(html_body)
    zip_bomb = gzip.compress(b"A" * (2 * 1024 * 1024))
    assert len(zip_bomb) < 4096

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/gzip":
            return httpx.Response(
                200,
                stream=_ChunkedStream(gzipped, chunk_size=17),
                headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
            )
        if request.url.path == "/deflate":
            return httpx.Response(
                200,
                stream=_ChunkedStream(deflated, chunk_size=19),
                headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "deflate"},
            )
        if request.url.path == "/bomb":
            return httpx.Response(
                200,
                stream=_ChunkedStream(zip_bomb, chunk_size=256),
                headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
            )
        return httpx.Response(
            200,
            stream=_ChunkedStream(b"br-bytes"),
            headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "br"},
        )

    async with SafeWebTransport(
        allowed_origins={"https://example.com"},
        transport=httpx.MockTransport(handler),
        resolver=_public_resolver,
        respect_robots=False,
    ) as client:
        ok_gzip = await client.fetch("https://example.com/gzip", expected="html", max_bytes=4096)
        assert ok_gzip.body == html_body

        ok_deflate = await client.fetch(
            "https://example.com/deflate", expected="html", max_bytes=4096
        )
        assert ok_deflate.body == html_body

        with pytest.raises(WebFetchError) as bomb_err:
            await client.fetch("https://example.com/bomb", expected="html", max_bytes=4096)
        assert bomb_err.value.code == "response_too_large"

        truncated = await client.fetch(
            "https://example.com/bomb",
            expected="html",
            max_bytes=4096,
            truncate_on_limit=True,
        )
        assert len(truncated.body) == 4096
        assert truncated.body == b"A" * 4096

        with pytest.raises(WebFetchError) as br_err:
            await client.fetch("https://example.com/br", expected="html", max_bytes=4096)
        assert br_err.value.code == "unsupported_content_encoding"


@pytest.mark.asyncio
async def test_link_ingestor_handles_forced_gzip_public_html(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gzip

    from openbiliclaw.sources.link_ingest import LinkIngestor
    from openbiliclaw.sources.web_public import SafeWebTransport

    class _RawStream(httpx.AsyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def __aiter__(self):  # type: ignore[override]
            yield self._data

        async def aclose(self) -> None:
            return None

    async def _public_resolver(_host: str, _port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)

    page_html = (
        b"<!doctype html><html><head>"
        b"<title>Forced Gzip Bilibili Page</title>"
        b'<meta name="description" content="Compressed public HTML summary">'
        b"</head><body><main><p>Hello from forced gzip CDN.</p></main></body></html>"
    )
    gzipped_page = gzip.compress(page_html)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_RawStream(gzipped_page),
            headers={"Content-Type": "text/html; charset=utf-8", "Content-Encoding": "gzip"},
        )

    ingestor = LinkIngestor(bilibili_client=None)
    monkeypatch.setattr(
        ingestor,
        "_new_safe_transport",
        lambda: SafeWebTransport(
            allow_any_public_origin=True,
            transport=httpx.MockTransport(handler),
            resolver=_public_resolver,
            respect_robots=False,
        ),
    )
    result = await ingestor.ingest("https://www.bilibili.com/video/BV1GJ411x7h7")
    assert len(result.links) == 1
    item = result.links[0]
    assert item.status == "ok"
    assert "Forced Gzip Bilibili Page" in item.title
    assert "Compressed public HTML summary" in item.summary or "forced gzip CDN" in item.summary
