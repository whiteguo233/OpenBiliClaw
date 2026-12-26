"""A delayed durable receipt cannot reverse a later decision."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.storage.database import Database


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
