"""Tests for the Bilibili extension-search task API endpoints."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from pathlib import Path

    from openbiliclaw.storage.database import Database


class RecordingRuntimeController:
    def __init__(self) -> None:
        self.memory_manager = SimpleNamespace(load_discovery_runtime_state=lambda: {})
        self.drain_calls: list[dict[str, object]] = []

    async def drain_discovery_candidates_once(self, **kwargs: object) -> dict[str, int]:
        self.drain_calls.append(dict(kwargs))
        return {"evaluated": 1, "cached": 1, "rejected": 0}


class RecordingEventHub:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []

    async def publish(self, event: dict[str, object]) -> None:
        self.events.append(event)


class ReadySoulEngine:
    def is_profile_ready(self) -> bool:
        return True


@pytest.fixture
def bili_task_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub]:
    from openbiliclaw.storage.database import Database

    db = Database(tmp_path / "bili-task.db")
    db.initialize()
    runtime = RecordingRuntimeController()
    hub = RecordingEventHub()

    fake_config = SimpleNamespace(
        data_path=tmp_path,
        bilibili=SimpleNamespace(cookie="", browser_executable="", browser_headed=False),
        sources=SimpleNamespace(
            browser_cdp_url="",
            browser_headed=False,
            bilibili=SimpleNamespace(enabled=True),
            xiaohongshu=SimpleNamespace(
                enabled=False,
                daily_search_budget=20,
                daily_creator_budget=10,
                task_interval_seconds=45,
            ),
            douyin=SimpleNamespace(enabled=False),
            youtube=SimpleNamespace(enabled=False),
            twitter=SimpleNamespace(enabled=False),
        ),
        scheduler=SimpleNamespace(pool_target_count=300, account_sync_interval_hours=24),
    )
    monkeypatch.setattr("openbiliclaw.config.load_config", lambda: fake_config)

    from openbiliclaw.api.app import create_app

    app = create_app(
        database=db,
        memory_manager=runtime.memory_manager,
        soul_engine=ReadySoulEngine(),
        runtime_controller=runtime,
        runtime_event_hub=hub,
        recommendation_engine=None,
    )
    return TestClient(app), db, runtime, hub


def _enqueue_bili_search_task(
    db: Database,
    payload: dict[str, object] | None = None,
) -> str:
    from openbiliclaw.sources.bili_tasks import BiliTaskQueue

    task_id = BiliTaskQueue(db).enqueue_with_id(
        "search",
        payload or {"query": "机械键盘", "limit": 10},
        daily_budget=10,
    )
    assert task_id is not None
    return task_id


def test_bili_next_task_returns_204_when_empty(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, _db, _runtime, _hub = bili_task_client

    response = client.get("/api/sources/bili/next-task")

    assert response.status_code == 204


def test_bili_next_task_returns_pending_task_payload(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)

    response = client.get("/api/sources/bili/next-task")

    assert response.status_code == 200
    body = response.json()
    assert body["id"].split("~")[0] == task_id
    assert body["id"].split("~")[1]
    assert body["type"] == "search"
    assert body["query"] == "机械键盘"
    assert body["limit"] == 10


def test_bili_task_result_rejects_missing_task_id(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, _db, _runtime, _hub = bili_task_client

    response = client.post("/api/sources/bili/task-result", json={"status": "ok"})

    assert response.status_code == 422


def test_bili_task_result_enqueues_videos_into_discovery_candidates(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, db, runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db, {"query": "机械键盘", "source_keyword_id": 7})
    scheduled: list[Any] = []

    def _capture_task(coro: Any) -> object:
        scheduled.append(coro)
        return SimpleNamespace()

    monkeypatch.setattr("asyncio.create_task", _capture_task)

    claimed_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert claimed_id.startswith(task_id + "~")
    response = client.post(
        "/api/sources/bili/task-result",
        json={
            "task_id": claimed_id,
            "status": "ok",
            "videos": [
                {
                    "bvid": "BV1abc",
                    "title": "客制化机械键盘入门",
                    "up_name": "键盘研究所",
                    "url": "https://www.bilibili.com/video/BV1abc",
                    "cover_url": "https://i0.hdslb.com/bfs/archive/demo.jpg",
                    "duration": 321,
                    "view_count": 1234,
                    "like_count": 88,
                    "favorite_count": 77,
                    "danmaku_count": 66,
                    "comment_count": 55,
                    "share_count": 44,
                    "description": "轴体与配列",
                    "published_at": 1783492200,
                    "published_label": "3小时前",
                }
            ],
        },
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "enqueued": 1}
    row = db.conn.execute(
        "SELECT * FROM discovery_candidates WHERE candidate_key = 'bilibili:BV1abc'"
    ).fetchone()
    assert row is not None
    assert row["source_platform"] == "bilibili"
    assert row["source_strategy"] == "bili-extension-search"
    assert row["source_context"] == "bili-extension-search"
    assert row["bvid"] == "BV1abc"
    assert row["content_id"] == "BV1abc"
    assert row["content_url"] == "https://www.bilibili.com/video/BV1abc"
    assert row["title"] == "客制化机械键盘入门"
    assert row["up_name"] == "键盘研究所"
    assert row["author_name"] == "键盘研究所"
    assert row["duration"] == 321
    assert row["view_count"] == 1234
    assert row["like_count"] == 88
    assert row["favorite_count"] == 77
    assert row["danmaku_count"] == 66
    assert row["comment_count"] == 55
    assert row["share_count"] == 44
    assert row["published_at"] == "2026-07-08T06:30:00Z"
    assert row["published_label"] == "3小时前"
    assert row["score_threshold"] == 0.60
    assert row["source_keyword_id"] == 7
    raw_payload = json.loads(str(row["raw_payload"]))
    assert raw_payload["query"] == "机械键盘"
    assert raw_payload["score_threshold"] == 0.60
    assert scheduled
    for coro in scheduled:
        asyncio.run(coro)
    assert runtime.drain_calls == [{"batch_size": 30}]


def test_bili_task_result_marks_keyword_used_on_terminal_ok(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, db, _runtime, _hub = bili_task_client
    db.insert_pending_keywords("bilibili", ["机械键盘"], "digest")
    claimed = db.claim_keywords("bilibili", 1)[0]
    db.mark_keyword_executing(int(claimed["id"]))
    task_id = _enqueue_bili_search_task(
        db,
        {"query": "机械键盘", "source_keyword_id": int(claimed["id"])},
    )

    claimed_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert claimed_id.startswith(task_id + "~")
    response = client.post(
        "/api/sources/bili/task-result",
        json={"task_id": claimed_id, "status": "ok", "videos": []},
    )

    assert response.status_code == 200
    status = db.conn.execute(
        "SELECT status FROM discovery_keywords WHERE id = ?",
        (int(claimed["id"]),),
    ).fetchone()["status"]
    assert status == "used"


def test_bili_recent_task_result_preserves_lane_provenance(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(
        db,
        {
            "query": "大模型",
            "order": "pubdate",
            "discovery_lane": "recent",
        },
    )

    claimed_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert claimed_id.startswith(task_id + "~")
    response = client.post(
        "/api/sources/bili/task-result",
        json={
            "task_id": claimed_id,
            "status": "ok",
            "videos": [{"bvid": "BVRECENT", "title": "刚刚发布"}],
        },
    )

    assert response.status_code == 200
    row = db.conn.execute(
        "SELECT source_strategy, source_context, raw_payload "
        "FROM discovery_candidates WHERE candidate_key = 'bilibili:BVRECENT'"
    ).fetchone()
    assert row["source_strategy"] == "bili-extension-search"
    assert row["source_context"] == "bili-extension-search:recent"
    assert json.loads(str(row["raw_payload"]))["discovery_lane"] == "recent"


def test_bili_task_result_marks_failed_and_keyword_failed(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, db, _runtime, _hub = bili_task_client
    db.insert_pending_keywords("bilibili", ["机械键盘"], "digest")
    claimed = db.claim_keywords("bilibili", 1)[0]
    db.mark_keyword_executing(int(claimed["id"]))
    task_id = _enqueue_bili_search_task(
        db,
        {"query": "机械键盘", "source_keyword_id": int(claimed["id"])},
    )

    claimed_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert claimed_id.startswith(task_id + "~")
    response = client.post(
        "/api/sources/bili/task-result",
        json={
            "task_id": claimed_id,
            "status": "failed",
            "error": "search_page_failed",
            "debug": {"stage": "dom"},
        },
    )

    assert response.status_code == 200
    task = db.conn.execute("SELECT status, result_json FROM bili_tasks WHERE id = ?", (task_id,))
    row = task.fetchone()
    assert row["status"] == "failed"
    payload = json.loads(str(row["result_json"]))
    assert payload["error"] == "search_page_failed"
    keyword = db.conn.execute(
        "SELECT status, attempts FROM discovery_keywords WHERE id = ?",
        (int(claimed["id"]),),
    ).fetchone()
    assert keyword["status"] == "failed"
    assert keyword["attempts"] == 1


def test_bili_kick_broadcasts_task_available(
    bili_task_client: tuple[TestClient, Database, RecordingRuntimeController, RecordingEventHub],
) -> None:
    client, _db, _runtime, hub = bili_task_client

    response = client.post("/api/sources/bili/kick")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert hub.events == [{"type": "bili_task_available", "source": "task_kick"}]


@pytest.mark.parametrize("status", ["partial", "ok"])
def test_bili_result_replays_after_projection_failure(bili_task_client, monkeypatch, status):
    import sqlite3

    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)
    wire_id = client.get("/api/sources/bili/next-task").json()["id"]
    original = db.enqueue_discovery_candidates

    def fail_write(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic projection failure")

    monkeypatch.setattr(db, "enqueue_discovery_candidates", fail_write)
    payload = {
        "task_id": wire_id,
        "status": status,
        "videos": [{"bvid": "BVREPLAY", "title": "test recovery"}],
    }
    with pytest.raises(sqlite3.OperationalError):
        client.post("/api/sources/bili/task-result", json=payload)
    assert (
        db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[0]
        == "in_progress"
    )
    monkeypatch.setattr(db, "enqueue_discovery_candidates", original)
    assert client.post("/api/sources/bili/task-result", json=payload).json()["enqueued"] == 1
    assert client.post("/api/sources/bili/task-result", json=payload).json()["enqueued"] == 0
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM discovery_candidates WHERE candidate_key='bilibili:BVREPLAY'"
        ).fetchone()[0]
        == 1
    )
    final = dict(payload, status="ok", videos=[])
    assert client.post("/api/sources/bili/task-result", json=final).status_code == 200
    assert (
        db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[0]
        == "completed"
    )


def test_bili_staged_final_recovered_without_browser_rescrape(bili_task_client, monkeypatch):
    import sqlite3

    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)
    wire_id = client.get("/api/sources/bili/next-task").json()["id"]
    original = db.enqueue_discovery_candidates

    def fail_write(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic projection failure")

    monkeypatch.setattr(db, "enqueue_discovery_candidates", fail_write)
    with pytest.raises(sqlite3.OperationalError):
        client.post(
            "/api/sources/bili/task-result",
            json={
                "task_id": wire_id,
                "status": "ok",
                "videos": [{"bvid": "BVRECOVER", "title": "recover"}],
            },
        )
    monkeypatch.setattr(db, "enqueue_discovery_candidates", original)
    assert (
        db.conn.execute("SELECT claimed_at FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[0]
        is None
    )
    # The next poll replays locally and does not open another search tab.
    assert client.get("/api/sources/bili/next-task").status_code == 204
    assert (
        db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[0]
        == "completed"
    )
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM discovery_candidates WHERE candidate_key='bilibili:BVRECOVER'"
        ).fetchone()[0]
        == 1
    )


@pytest.mark.parametrize("stale_status", ["partial", "ok", "failed"])
def test_bili_reclaim_fences_all_stale_callbacks(bili_task_client, stale_status):
    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)
    first_id = client.get("/api/sources/bili/next-task").json()["id"]
    db.conn.execute("UPDATE bili_tasks SET claimed_at='2000-01-01 00:00:00' WHERE id=?", (task_id,))
    db.conn.commit()
    current_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert first_id != current_id
    stale = client.post(
        "/api/sources/bili/task-result",
        json={
            "task_id": first_id,
            "status": stale_status,
            "videos": [{"bvid": "BVOLD", "title": "stale"}],
        },
    )
    assert stale.status_code == 409
    assert (
        client.post(
            "/api/sources/bili/task-result",
            json={
                "task_id": task_id,
                "status": "ok",
                "videos": [{"bvid": "BVOLD", "title": "unfenced"}],
            },
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/sources/bili/task-result",
            json={
                "task_id": current_id,
                "status": "ok",
                "videos": [{"bvid": "BVNEW", "title": "new"}],
            },
        ).json()["enqueued"]
        == 1
    )
    assert (
        db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[0]
        == "completed"
    )
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM discovery_candidates WHERE candidate_key='bilibili:BVOLD'"
        ).fetchone()[0]
        == 0
    )


def test_bili_upgrade_reclaims_unfenced_inflight_tasks(bili_task_client):
    client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)
    db.conn.execute(
        "UPDATE bili_tasks SET status='in_progress',claimed_at=CURRENT_TIMESTAMP WHERE id=?",
        (task_id,),
    )
    db.conn.commit()
    wire_id = client.get("/api/sources/bili/next-task").json()["id"]
    assert wire_id.startswith(task_id + "~")
    assert (
        client.post(
            "/api/sources/bili/task-result", json={"task_id": task_id, "status": "failed"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/sources/bili/task-result", json={"task_id": wire_id, "status": "empty"}
        ).status_code
        == 200
    )


def test_bili_actual_http_socket_recovers_projection(bili_task_client, monkeypatch):
    import socket
    import sqlite3
    import threading
    import time

    import httpx
    import uvicorn

    test_client, db, _runtime, _hub = bili_task_client
    task_id = _enqueue_bili_search_task(db)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(test_client.app, log_level="critical", access_log=False, lifespan="off")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    original = db.enqueue_discovery_candidates

    def fail_write(*args, **kwargs):
        raise sqlite3.OperationalError("synthetic projection unavailable")

    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            wire_id = client.get("/api/sources/bili/next-task").json()["id"]
            monkeypatch.setattr(db, "enqueue_discovery_candidates", fail_write)
            payload = {
                "task_id": wire_id,
                "status": "ok",
                "videos": [{"bvid": "BVSOCKET", "title": "socket recovery"}],
            }
            assert client.post("/api/sources/bili/task-result", json=payload).status_code == 500
            assert (
                db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[
                    0
                ]
                == "in_progress"
            )
            monkeypatch.setattr(db, "enqueue_discovery_candidates", original)
            # A replay by the current lease succeeds without re-fetching.
            assert (
                client.post("/api/sources/bili/task-result", json=payload).json()["enqueued"] == 1
            )
            assert (
                client.post("/api/sources/bili/task-result", json=payload).json()["enqueued"] == 0
            )
            assert (
                db.conn.execute("SELECT status FROM bili_tasks WHERE id=?", (task_id,)).fetchone()[
                    0
                ]
                == "completed"
            )
    finally:
        server.should_exit = True
        thread.join(10)
        listener.close()
    assert not thread.is_alive()
