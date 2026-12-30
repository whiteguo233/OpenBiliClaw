"""End-to-end smoke test for the xhs safe-discovery pipeline.

Set ``XHS_E2E_SMOKE=1`` to exercise the API and SQLite queue locally.
No external account or running server is required.

Usage::

    XHS_E2E_SMOKE=1 .venv/bin/pytest tests/test_xhs_e2e_smoke.py -q
"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.sources.xhs_tasks import XhsTaskQueue
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_SMOKE_ENABLED = os.environ.get("XHS_E2E_SMOKE", "") == "1"

pytestmark = pytest.mark.skipif(
    not _SMOKE_ENABLED,
    reason="XHS_E2E_SMOKE=1 not set; skipping local smoke test",
)


@pytest.fixture
def smoke_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    config = Config(data_dir=str(tmp_path / "data"))
    config.sources.xiaohongshu.enabled = True
    config.scheduler.enabled = True
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda *_a, **_kw: config)
    db = Database(tmp_path / "smoke.db")
    db.initialize()
    app = create_app(database=db, memory_manager=object(), soul_engine=object())
    app.state.runtime_context.config = config
    client = TestClient(app)
    try:
        yield client
    finally:
        client.close()
        db.close()


@pytest.mark.integration
def test_observed_urls_accepted(smoke_client: TestClient) -> None:
    """Backend accepts observed xhs URLs and stores them."""
    url = "https://www.xiaohongshu.com/explore/abc123def456"
    resp = smoke_client.post(
        "/api/sources/xhs/observed-urls", json={"urls": [url], "page_type": "search"}
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["accepted"] == 1
    db = smoke_client.app.state.runtime_context.database
    row = db.conn.execute(
        "SELECT page_type FROM xhs_observed_urls WHERE url = ?", (url,)
    ).fetchone()
    assert row is not None and row["page_type"] == "search"


@pytest.mark.integration
@pytest.mark.parametrize(
    "urls", [["https://www.xiaohongshu.com/explore/e2etest"], []], ids=["found", "empty"]
)
def test_task_queue_round_trip(smoke_client: TestClient, urls: list[str]) -> None:
    assert_claimed_search_result(smoke_client, urls)


def assert_claimed_search_result(smoke_client: TestClient, urls: list[str]) -> None:
    """Exercise the actual claim and receipt API without consuming a user's tasks."""
    prefix = "/api/sources/xhs"
    queue = XhsTaskQueue(smoke_client.app.state.runtime_context.database)
    assert smoke_client.get(f"{prefix}/next-task").status_code == 204
    task_id = queue.enqueue_with_id("search", {"keyword": "smoke"}, daily_budget=0)
    assert task_id
    claimed = smoke_client.get(f"{prefix}/next-task")
    assert claimed.status_code == 200
    assert claimed.json()["id"] == task_id

    result = {"task_id": "e2e-fake", "status": "ok" if urls else "empty", "urls": urls}
    assert smoke_client.post(f"{prefix}/task-result", json=result).status_code == 409
    assert queue.get(task_id)["status"] == "in_progress"
    result["task_id"] = task_id
    resp = smoke_client.post(f"{prefix}/task-result", json=result)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    stored = queue.get(task_id)
    assert stored is not None
    receipt = json.loads(stored["result_json"])
    if urls:
        assert stored["status"] == "completed"
        assert receipt["urls"] == urls
    else:
        assert stored["status"] == "failed"
        assert receipt["error"] == "xhs_empty_result"


@pytest.mark.integration
def test_creator_subscription_lifecycle(smoke_client: TestClient) -> None:
    """Add → list → delete creator subscription."""
    resp = smoke_client.post(
        "/api/sources/xhs/creators",
        json={
            "creator_id": "e2e_user",
            "creator_url": "https://www.xiaohongshu.com/user/profile/e2e_user",
            "display_name": "E2E Test User",
        },
    )
    assert resp.status_code == 201

    resp = smoke_client.get("/api/sources/xhs/creators")
    items = resp.json()["items"]
    assert len(items) == 1

    resp = smoke_client.delete(f"/api/sources/xhs/creators/{items[0]['id']}")
    assert resp.status_code == 200
