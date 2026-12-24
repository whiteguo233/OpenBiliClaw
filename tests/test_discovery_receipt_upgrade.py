"""Compatibility regressions for a legacy receipt recovered by a leased browser."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.sources.reddit_tasks import RedditTaskQueue
from openbiliclaw.sources.zhihu_tasks import ZhihuTaskQueue
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    ("site", "queue_type"), [("zhihu", ZhihuTaskQueue), ("reddit", RedditTaskQueue)]
)
def test_upgraded_browser_completes_legacy_staged_discovery_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: str, queue_type: type
) -> None:
    cfg = Config(data_dir=str(tmp_path / "data"))
    cfg.sources.zhihu.enabled = True
    cfg.sources.reddit.enabled = True
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "unused-test"
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda *_a, **_kw: cfg)
    db = Database(tmp_path / f"{site}.sqlite3")
    db.initialize()
    memory = MemoryManager(tmp_path / "memory")
    memory.initialize()
    app = create_app(database=db, memory_manager=memory)
    app.state.runtime_context.config = cfg
    api = TestClient(app, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8420")
    queue = queue_type(db)
    prefix = f"/api/sources/{site}"
    try:
        task_id = queue.enqueue_with_id("hot", {"max_items": 1})
        assert task_id
        first = api.get(prefix + "/next-task")
        assert first.status_code == 200 and first.json()["id"] == task_id
        assert "claim_token" not in first.json()

        original = {"scope": f"{site}_hot", "content_id": "canonical-post"}
        queue.stage_final_result(task_id, terminal_status="ok", items=[original])
        assert queue.get(task_id)["status"] == "in_progress"
        db.conn.execute(
            f"UPDATE {site}_tasks SET claimed_at=datetime('now','-16 minutes') WHERE id=?",
            (task_id,),
        )
        db.conn.commit()

        new_claim = api.get(prefix + "/next-task", params={"discovery_lease": True}).json()
        assert new_claim["id"] == task_id
        token = new_claim["claim_token"]
        assert token
        endpoint = prefix + "/task-result"
        assert api.post(endpoint, json={"task_id": task_id, "status": "empty"}).status_code == 409
        body = {"task_id": task_id, "claim_token": token, "status": "empty", "items": []}
        response = api.post(endpoint, json=body)
        assert response.status_code == 200
        task = queue.get(task_id)
        assert task["status"] == "completed"
        assert json.loads(task["result_json"])["items"] == [original]
        assert response.json() == {"ok": True, "ignored": False}
        assert api.post(endpoint, json=body).json() == {"ok": True, "ignored": True}
    finally:
        api.close()
        db.close()


@pytest.mark.parametrize(
    ("site", "queue_type"), [("zhihu", ZhihuTaskQueue), ("reddit", RedditTaskQueue)]
)
@pytest.mark.parametrize(
    ("status", "queue_method"),
    [("failed", "fail"), ("empty", "stage_final_result"), ("partial", "merge_result")],
)
def test_legacy_result_cannot_change_task_reclaimed_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    site: str,
    queue_type: type,
    status: str,
    queue_method: str,
) -> None:
    cfg = Config(data_dir=str(tmp_path / "data"))
    cfg.sources.zhihu.enabled = True
    cfg.sources.reddit.enabled = True
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "unused-test"
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda *_a, **_kw: cfg)
    db = Database(tmp_path / "test.sqlite3")
    db.initialize()
    memory = MemoryManager(tmp_path / "memory")
    memory.initialize()
    app = create_app(database=db, memory_manager=memory)
    app.state.runtime_context.config = cfg
    queue = queue_type(db)
    prefix = f"/api/sources/{site}"
    original_mutation = getattr(queue_type, queue_method)
    newly_claimed: list[str] = []

    def reclaim_before_write(current_queue, *args, **kwargs):
        claimed = queue.next_pending(discovery_lease=True)
        assert claimed is not None and claimed["claim_token"]
        newly_claimed.append(claimed["claim_token"])
        return original_mutation(current_queue, *args, **kwargs)

    api = TestClient(app, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8420")
    try:
        task_id = queue.enqueue_with_id("hot", {"max_items": 1})
        assert task_id
        assert api.get(prefix + "/next-task").status_code == 200
        db.conn.execute(
            f"UPDATE {site}_tasks SET claimed_at=datetime('now','-16 minutes') WHERE id=?",
            (task_id,),
        )
        db.conn.commit()
        monkeypatch.setattr(queue_type, queue_method, reclaim_before_write)
        response = api.post(
            prefix + "/task-result",
            json={"task_id": task_id, "status": status, "items": [{"content_id": "old"}]},
        )
        assert response.status_code == 409
        assert response.json() == {"detail": "task_claim_conflict"}
        task = queue.get(task_id)
        assert task["claim_token"] == newly_claimed[0]
        assert task["status"] == "in_progress"
        assert json.loads(task["result_json"] or "{}").get("items", []) == []

        assert (
            api.post(
                prefix + "/task-result",
                json={"task_id": task_id, "status": "empty", "claim_token": newly_claimed[0]},
            ).status_code
            == 200
        )
        assert queue.get(task_id)["status"] == "completed"
    finally:
        api.close()
        db.close()
