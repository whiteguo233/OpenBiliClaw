"""A delayed durable receipt cannot reverse a later decision."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.storage.database import Database

pytestmark = pytest.mark.usefixtures("isolated_api_runtime")


@pytest.mark.parametrize("same_card", [True, False], ids=["same-card", "shared-content"])
def test_feedback_retry_after_new_action_preserves_latest_choice(
    tmp_path: Path, same_card: bool
) -> None:
    db = Database(tmp_path / "history.db")
    memory = MemoryManager(tmp_path / "data", database=db)
    memory.initialize()
    db.cache_content("BV1RETRY", title="SQLite")
    a = db.insert_recommendation("BV1RETRY", confidence=0.9)
    b = a if same_card else db.insert_recommendation("BV1RETRY", confidence=0.8)
    client = TestClient(create_app(memory_manager=memory, database=db, soul_engine=object()))
    first = {"recommendation_id": a, "feedback_type": "like", "request_id": "first-action"}
    latest = {"recommendation_id": b, "feedback_type": "dislike", "request_id": "second-action"}
    try:
        first_response = client.post("/api/feedback", json=first)
        assert first_response.status_code == 200
        event_id = first_response.json()["event_id"]
        assert client.post("/api/feedback", json=latest).status_code == 200
        replay = client.post("/api/feedback", json=first)
        assert replay.status_code == 200 and replay.json()["duplicate"]
        assert replay.json()["event_id"] == event_id
        assert len(memory.query_events(event_types=["feedback"], limit=10)) == 2
        assert db.get_recommendation_by_id(b)["feedback_type"] == "dislike"
        assert db.conn.execute("SELECT feedback_type FROM content_cache").fetchone()[0] == "dislike"
        if a != b:
            assert db.get_recommendation_by_id(a)["feedback_type"] == "like"
    finally:
        client.close()
        db.close()


@pytest.mark.parametrize(
    ("first_channel", "latest_channel"),
    [("delight", "delight"), ("delight", "card"), ("card", "delight")],
)
@pytest.mark.parametrize("first_kind", ["like", "dislike"])
def test_delayed_response_across_surprises_and_regular_cards(
    tmp_path: Path, first_channel: str, latest_channel: str, first_kind: str
) -> None:
    db = Database(tmp_path / "surprises.db")
    memory = MemoryManager(tmp_path / "data", database=db)
    memory.initialize()
    db.cache_content("BV1RETRY", title="SQLite")
    card = db.insert_recommendation("BV1RETRY", confidence=0.9)
    client = TestClient(create_app(memory_manager=memory, database=db, soul_engine=object()))

    def post(channel: str, kind: str) -> dict[str, object]:
        if channel == "card":
            path = "/api/feedback"
            body = {"recommendation_id": card, "feedback_type": kind}
        else:
            path = "/api/delight/respond"
            body = {"bvid": "BV1RETRY", "response": kind}
        response = client.post(path, json={**body, "request_id": f"action-{kind}"})
        assert response.status_code == 200
        return dict(response.json())

    try:
        first = post(first_channel, first_kind)
        latest = "dislike" if first_kind == "like" else "like"
        post(latest_channel, latest)
        sql = "SELECT feedback_type, feedback_at, pool_status, relevance_score FROM content_cache"
        expected = tuple(db.conn.execute(sql).fetchone())
        assert expected[0] == latest
        retried = post(first_channel, first_kind)
        assert retried["duplicate"] is True and retried["event_id"] == first["event_id"]
        assert tuple(db.conn.execute(sql).fetchone()) == expected
        assert len(memory.query_events(event_types=["feedback"], limit=10)) == 2
    finally:
        client.close()
        db.close()


def test_repeated_surprise_views_and_dismissals_only_wake_for_pending_work(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    database = Database(tmp_path / "seen.db")
    memory = MemoryManager(tmp_path / "data", database=database)
    memory.initialize()
    database.cache_content("BVread", title="日落")
    wakeups: list[str] = []
    consumed: list[str] = []

    def dismiss(key: str) -> None:
        consumed.append(key)
        database.mark_delight_seen(key)

    controller = SimpleNamespace(
        candidate_eval_coordinator=SimpleNamespace(notify=wakeups.append),
        mark_delight_seen=dismiss,
    )
    app = create_app(
        memory_manager=memory,
        database=database,
        soul_engine=object(),
        runtime_controller=controller,
    )
    publish = AsyncMock()
    app.state.runtime_context.event_hub = SimpleNamespace(publish=publish)
    client = TestClient(app)
    try:
        for action in ("view", "dismiss"):
            data = {"bvid": "BVread", "response": action, "request_id": f"first-{action}"}
            for index in range(3):
                response = client.post("/api/delight/respond", json=data)
                assert response.status_code == 200
                assert response.json()["action"] == f"{action}ed"
                if action == "dismiss":
                    assert response.json()["duplicate"] is (index > 0)
                else:
                    assert database.get_seen_content_keys() == set()
        assert database.get_seen_content_keys() == {"BVread", "bilibili:BVread"}
        assert len(memory.query_events(event_types=["feedback"], limit=10)) == 1
        assert consumed == ["BVread"]
        assert wakeups.count("delight_consumed") == 2
        assert (
            sum(call.args[0]["type"] == "delight.refreshed" for call in publish.call_args_list) == 2
        )
    finally:
        client.close()
        database.close()


def test_surprise_dismiss_retry_finishes_a_partially_recorded_view(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    database = Database(tmp_path / "interrupted.db")
    memory = MemoryManager(tmp_path / "data", database=database)
    memory.initialize()
    database.cache_content("BVrepair", title="晚霞")
    wakeups: list[str] = []
    controller = SimpleNamespace(candidate_eval_coordinator=SimpleNamespace(notify=wakeups.append))
    client = TestClient(
        create_app(
            memory_manager=memory,
            database=database,
            soul_engine=object(),
            runtime_controller=controller,
        )
    )
    payload = {"bvid": "BVrepair", "response": "dismiss", "request_id": "dismiss-repair"}

    def interrupted(_key: str) -> None:
        raise RuntimeError("interrupted after recording seen item")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(database, "mark_delight_viewed", interrupted)
            assert client.post("/api/delight/respond", json=payload).status_code == 500
        assert database.find_seen_item_keys(["bilibili:BVrepair"]) == {"bilibili:BVrepair"}
        assert "delight_consumed" not in wakeups
        for _ in range(2):
            result = client.post("/api/delight/respond", json=payload)
            assert result.status_code == 200 and result.json()["duplicate"]
        assert database.conn.execute("SELECT delight_seen FROM content_cache").fetchone()[0]
        assert wakeups.count("delight_consumed") == 1
    finally:
        client.close()
        database.close()


def test_completed_dislike_retry_does_not_restart_delight_cooldown_or_refill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "delight.db")
    memory = MemoryManager(tmp_path / "data", database=db)
    memory.initialize()
    db.cache_content("BV1IDLE", title="晚霞")
    from types import SimpleNamespace

    wakeups: list[str] = []
    controller = SimpleNamespace(candidate_eval_coordinator=SimpleNamespace(notify=wakeups.append))
    app = create_app(
        memory_manager=memory, database=db, soul_engine=object(), runtime_controller=controller
    )
    client = TestClient(app)
    notifications: list[str] = []
    mark = db.mark_delight_notified

    def count(bvid: str) -> None:
        notifications.append(bvid)
        mark(bvid)

    monkeypatch.setattr(db, "mark_delight_notified", count)
    vote = {"bvid": "BV1IDLE", "response": "dislike", "request_id": "one-vote"}
    try:
        first = client.post("/api/delight/respond", json=vote)
        retry = client.post("/api/delight/respond", json=vote)
        assert first.status_code == retry.status_code == 200
        assert retry.json()["event_id"] == first.json()["event_id"]
        assert retry.json()["duplicate"] and notifications == ["BV1IDLE"]
        assert wakeups.count("delight_consumed") == 1
    finally:
        client.close()
        db.close()


def test_surprise_retry_after_failed_cache_write_repairs_with_original_time(
    tmp_path: Path,
) -> None:
    path = tmp_path / "recovery.db"
    db = Database(path)
    memory = MemoryManager(tmp_path / "data", database=db)
    memory.initialize()
    db.cache_content("BV1FIX", title="摄影")
    payload = {"bvid": "BV1FIX", "response": "dislike", "request_id": "lost-response"}
    client = TestClient(
        create_app(memory_manager=memory, database=db, soul_engine=object()),
        raise_server_exceptions=False,
    )
    try:
        db.conn.execute(
            """CREATE TRIGGER abort_cache BEFORE UPDATE OF feedback_type ON content_cache
            BEGIN SELECT RAISE(ABORT, 'interrupted cache write'); END"""
        )
        assert client.post("/api/delight/respond", json=payload).status_code == 500
        assert db.conn.execute("SELECT feedback_type FROM content_cache").fetchone()[0] is None
        db.conn.execute("DROP TRIGGER abort_cache")
        db.conn.execute("UPDATE events SET created_at = '2026-01-10 12:00:00'")
        db.conn.commit()
    finally:
        client.close()
        db.close()

    db = Database(path)
    memory = MemoryManager(tmp_path / "data", database=db)
    memory.initialize()
    client = TestClient(create_app(memory_manager=memory, database=db, soul_engine=object()))
    try:
        response = client.post("/api/delight/respond", json=payload)
        assert response.status_code == 200 and response.json()["duplicate"]
        count = db.conn.execute("SELECT count(*) FROM events WHERE event_type='feedback'")
        assert count.fetchone()[0] == 1
        current = db.conn.execute(
            "SELECT feedback_type, feedback_at, pool_status, delight_notified FROM content_cache"
        ).fetchone()
        assert tuple(current) == ("dislike", "2026-01-10 12:00:00", "purged_by_dislike", 1)
    finally:
        client.close()
        db.close()


def test_committed_feedback_repair_uses_original_time_and_skips_unrelated_events(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "legacy.db")
    db.initialize()
    try:
        db.cache_content("BV1TIME", title="SQLite")
        card = db.insert_recommendation("BV1TIME", confidence=0.8)
        event_id = db.insert_event(
            "feedback",
            metadata={
                "event_namespace": "recommendation",
                "recommendation_id": card,
                "feedback_type": "comment",
                "feedback_note": "first",
            },
        )
        stamp = "2021-05-04 03:02:01"
        db.conn.execute("UPDATE events SET created_at = ? WHERE id = ?", (stamp, event_id))
        db.conn.execute("INSERT INTO events(event_type,metadata) VALUES ('feedback','bad-json')")
        db.conn.commit()
        db.insert_event(
            "feedback",
            metadata={"event_namespace": "hypothesis", "recommendation_id": card},
        )
        for _ in range(2):
            db.update_recommendation_feedback(
                card, feedback_type="comment", feedback_note="first", event_id=event_id
            )
            row = db.get_recommendation_by_id(card)
            assert row and row["feedback_at"] == stamp and row["feedback_note"] == "first"
            assert db.conn.execute("SELECT feedback_at FROM content_cache").fetchone()[0] == stamp

        with pytest.raises(ValueError, match="Mismatched"):
            db.update_recommendation_feedback(card, feedback_type="dislike", event_id=event_id)
    finally:
        db.close()


def test_pre_namespace_feedback_survives_delayed_repair(tmp_path: Path) -> None:
    """The 0.3.180 HTTP writer included bvid and card ID but no namespace."""
    db = Database(tmp_path / "older-writer.db")
    db.initialize()
    try:
        db.cache_content("BV1OLD", title="SQLite")
        card = db.insert_recommendation("BV1OLD", confidence=0.8)
        event_id = db.insert_event(
            "feedback",
            metadata={
                "event_namespace": "recommendation",
                "recommendation_id": card,
                "feedback_type": "like",
            },
        )
        db.update_recommendation_feedback(card, feedback_type="dislike")
        db.insert_event(
            "feedback",
            metadata={
                "recommendation_id": card,
                "bvid": "BV1OLD",
                "feedback_type": "dislike",
                "feedback_note": "",
            },
        )
        db.update_recommendation_feedback(card, feedback_type="like", event_id=event_id)
        assert db.get_recommendation_by_id(card)["feedback_type"] == "dislike"
        assert db.conn.execute("SELECT feedback_type FROM content_cache").fetchone()[0] == "dislike"
    finally:
        db.close()


def test_feedback_projection_rolls_back_both_writes_then_repairs_after_restart(
    tmp_path: Path,
) -> None:
    import sqlite3

    path = tmp_path / "repair.db"
    db = Database(path)
    db.initialize()
    try:
        db.cache_content("BV1FAIL", title="SQLite")
        card = db.insert_recommendation("BV1FAIL", confidence=0.8)
        db.update_recommendation_feedback(card, feedback_type="like")
        event = db.insert_event(
            "feedback",
            metadata={
                "event_namespace": "recommendation",
                "recommendation_id": card,
                "feedback_type": "dislike",
            },
        )
        db.conn.execute(
            """CREATE TRIGGER abort_cache BEFORE UPDATE OF feedback_type ON content_cache
            BEGIN SELECT RAISE(ABORT, 'interrupted cache write'); END"""
        )
        with pytest.raises(sqlite3.IntegrityError, match="interrupted cache write"):
            db.update_recommendation_feedback(card, feedback_type="dislike", event_id=event)
        assert db.get_recommendation_by_id(card)["feedback_type"] == "like"
        assert db.conn.execute("SELECT feedback_type FROM content_cache").fetchone()[0] == "like"
        db.conn.execute("DROP TRIGGER abort_cache")
    finally:
        db.close()

    reopened = Database(path)
    reopened.initialize()
    try:
        reopened.update_recommendation_feedback(card, feedback_type="dislike", event_id=event)
        assert reopened.get_recommendation_by_id(card)["feedback_type"] == "dislike"
        row = reopened.conn.execute("SELECT feedback_type FROM content_cache").fetchone()
        assert row[0] == "dislike"
        assert reopened.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 1
    finally:
        reopened.close()
