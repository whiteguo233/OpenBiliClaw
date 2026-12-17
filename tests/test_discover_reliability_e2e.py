"""Discover E2E: real ASGI routes / SQLite / evaluator / recommendation / Chromium.

The external website and model are deterministic doubles. No external requests.
"""

from __future__ import annotations

import asyncio
import os
import socket
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING

import httpx
import pytest
import uvicorn

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.runtime.reddit_producer import RedditDiscoveryProducer
from openbiliclaw.runtime.zhihu_producer import ZhihuDiscoveryProducer
from openbiliclaw.sources.reddit_tasks import RedditTaskQueue
from openbiliclaw.sources.zhihu_tasks import ZhihuTaskQueue
from openbiliclaw.storage.database import Database

from .test_jev_evaluator_http_pipeline import build_pipeline, mock_success
from .test_recommendation_engine import _CopyReadyExpressionLLM
from .test_search_strategy import _build_profile

if TYPE_CHECKING:
    from pathlib import Path


class _LocalSoul:
    def __init__(self):
        self.profile = _build_profile()

    def is_profile_ready(self):
        return True

    async def get_profile(self):
        return self.profile


@asynccontextmanager
async def _loopback(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(app, log_level="error", lifespan="off", timeout_graceful_shutdown=2)
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        for _ in range(100):
            if server.started:
                break
            await asyncio.sleep(0.01)
        assert server.started
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 5)
        sock.close()


def _fixture_item(site: str, suffix: str) -> dict[str, str]:
    if site == "zhihu":
        return {
            "scope": "zhihu_hot",
            "content_type": "answer",
            "content_id": suffix,
            "title": f"知乎验收 {suffix}",
            "summary": "用 Python 理解数据结构，先比较顺序表和链表，再用示例解释时间复杂度。",
            "url": f"https://www.zhihu.com/question/123456/answer/{suffix}",
        }
    return {
        "scope": "reddit_hot",
        "id": f"t3_{suffix}",
        "title": f"Reddit 验收 {suffix}",
        "selftext": "Python discussion of the fundamentals of data structures: lists and trees.",
        "permalink": f"/r/Python/comments/{suffix}/qa/",
        "subreddit": "Python",
        "author": "test-fixture",
    }


async def _render_in_chromium(origin: str, title: str) -> None:
    api = pytest.importorskip("playwright.async_api")
    options = {"args": ["--no-sandbox", "--disable-background-networking"]}
    if executable := os.environ.get("OPENBILICLAW_E2E_CHROMIUM"):
        options["executable_path"] = executable
    async with api.async_playwright() as pw:
        try:
            browser = await pw.chromium.launch(**options)
        except api.Error as exc:
            if "executable_path" not in options and "Executable doesn't exist" in str(exc):
                pytest.skip("Install Playwright Chromium or set OPENBILICLAW_E2E_CHROMIUM")
            raise
        try:
            page = await browser.new_page(viewport={"width": 1440, "height": 960})

            async def local_only(route):
                if route.request.url.startswith(origin + "/"):
                    await route.continue_()
                else:
                    await route.abort()

            await page.route("**/*", local_only)
            await page.goto(origin + "/web/", wait_until="domcontentloaded")
            card = page.locator("#videoGrid .video-card").filter(has_text=title)
            await api.expect(card).to_be_visible(timeout=10_000)
            if evidence_dir := os.environ.get("OPENBILICLAW_E2E_SCREENSHOT_DIR"):
                os.makedirs(evidence_dir, exist_ok=True)
                await card.screenshot(
                    path=os.path.join(evidence_dir, title.rsplit(" ", 1)[-1] + ".png")
                )
        finally:
            await browser.close()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("site", ["zhihu", "reddit"])
async def test_partial_success_already_reaches_recommendations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str
) -> None:
    monkeypatch.setenv("OPENBILICLAW_WORKER", "1")
    cfg = Config(data_dir=str(tmp_path / "runtime"))
    cfg.sources.zhihu.enabled = True
    cfg.sources.reddit.enabled = True
    cfg.director.enabled = False
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "unused-test"
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda *args, **kwargs: cfg)
    memory = MemoryManager(tmp_path / "memory")
    memory.initialize()
    database = Database(tmp_path / "discover.db")
    database.initialize()
    profile = _LocalSoul()
    evaluator_requests = []
    waiting_for_branch = asyncio.Event()
    slow: dict = {}
    outer = None
    start = time.monotonic()

    def evaluate(req):
        evaluator_requests.append(req)
        return mock_success(req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(evaluate), trust_env=False) as wire:
        pipeline, wire_runtime, forbidden_llm = build_pipeline(database, wire)
        rec = RecommendationEngine(llm=_CopyReadyExpressionLLM(), database=database)
        app = create_app(
            database=database,
            memory_manager=memory,
            soul_engine=profile,
            recommendation_engine=rec,
            runtime_controller=SimpleNamespace(memory_manager=memory, candidate_pipeline=pipeline),
        )
        app.state.runtime_context.config = cfg
        try:
            async with (
                _loopback(app) as root,
                httpx.AsyncClient(base_url=root, timeout=4.0, trust_env=False) as api,
            ):
                source_api = f"/api/sources/{site}"
                fixture = _fixture_item(site, "998711" if site == "zhihu" else "th9987")

                async def browser_fixture():
                    response = await api.get(
                        source_api + "/next-task", params={"discovery_lease": True}
                    )
                    assert response.status_code == 200, response.text
                    task = response.json()
                    assert len(task["claim_token"]) == 32
                    if task["type"] != "hot":
                        slow.update(task)
                        waiting_for_branch.set()
                        return
                    payload = {
                        "task_id": task["id"],
                        "claim_token": task["claim_token"],
                        "status": "ok",
                        "items": [fixture],
                    }
                    assert (await api.post(source_api + "/task-result", json=payload)).json()["ok"]
                    changed = {**payload, "items": [_fixture_item(site, "foreign")]}
                    response = await api.post(source_api + "/task-result", json=changed)
                    assert response.json()["ignored"]
                    assert (
                        await api.post(
                            source_api + "/task-result", json={**payload, "claim_token": "stale"}
                        )
                    ).status_code == 409

                base = dict(
                    soul_engine=profile,
                    database=database,
                    enabled=True,
                    min_interval_minutes=0,
                    wait_seconds=20,
                    poll_interval_seconds=0.01,
                    candidate_pipeline=pipeline,
                    kick=browser_fixture,
                )
                if site == "zhihu":
                    producer = ZhihuDiscoveryProducer(
                        **base,
                        task_queue=ZhihuTaskQueue(database),
                        sources=("hot", "feed"),
                        candidate_evaluation_owned_by_coordinator=True,
                    )
                else:
                    producer = RedditDiscoveryProducer(
                        **base,
                        task_queue=RedditTaskQueue(database),
                        backend="extension",
                        sources=("hot", "subreddit"),
                        subreddit_seed_loader=lambda: ["Python"],
                    )

                outer = asyncio.create_task(producer.produce_if_due(limit=8))
                await asyncio.wait_for(waiting_for_branch.wait(), 4)
                candidates = database.conn.execute(
                    "SELECT status,title FROM discovery_candidates"
                ).fetchall()
                assert [r["status"] for r in candidates] == ["pending_eval"]
                assert fixture["title"] in candidates[0]["title"]
                assert (
                    not outer.done()
                )  # earlier row has reached real DB but later branch remains held

                result = await pipeline.drain_pending(
                    profile=profile.profile, batch_size=8, flush=True
                )
                assert result["cached"] == 1, result
                assert len(evaluator_requests) == 1 and forbidden_llm.calls == 0
                copy_count = await rec._drain_expression_copy(
                    profile=profile.profile, limit=8, batch_size=8
                )
                assert copy_count == 1
                response = await api.post(
                    "/api/recommendations/append",
                    json={"source_platform": site, "excluded_bvids": []},
                )
                assert response.status_code == 200, response.text
                items = response.json()["items"]
                assert len(items) == 1, response.text
                item = items[0]
                assert item["source_platform"] == site and fixture["title"] in item["title"]
                assert item["expression"]
                assert not outer.done()
                print(f"{site}: served before slow branch: {time.monotonic() - start:.3f}s")

                fail = await api.post(
                    source_api + "/task-result",
                    json={
                        "task_id": slow["id"],
                        "claim_token": slow["claim_token"],
                        "status": "failed",
                        "error": "synthetic_upstream_timeout",
                        "items": [],
                    },
                )
                assert fail.status_code == 200, fail.text
                producer_result = await outer
                assert producer_result["reason"] == "partial"
                assert producer_result["enqueued"] == 1

                response = await api.get("/api/recommendations")
                assert response.status_code == 200 and item["title"] in response.text, response.text
                await _render_in_chromium(root, fixture["title"])
                print(f"{site}: real /web/ Chromium card visible={fixture['title']}")
        finally:
            if outer is not None and not outer.done():
                outer.cancel()
                await asyncio.gather(outer, return_exceptions=True)
            database.close()
