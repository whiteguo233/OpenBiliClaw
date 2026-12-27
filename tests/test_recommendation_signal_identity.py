"""Ranking and feedback must agree when platforms reuse native IDs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def shared_id_pool(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "feed.db")
    db.initialize()
    try:
        for platform, topic in (("twitter", "河流"), ("douyin", "声乐")):
            item = DiscoveredContent(
                content_id="123",
                source_platform=platform,
                title=topic,
                topic_group=topic,
                relevance_score=0.85,
                cover_url=f"https://example.com/{platform}.jpg",
            )
            db.cache_content(item.item_key, **item.to_cache_kwargs())
        yield db
    finally:
        db.close()


def test_history_and_feedback_use_the_recommended_platform(shared_id_pool: Database) -> None:
    db = shared_id_pool
    rid = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    db.update_recommendation_feedback(rid, feedback_type="dislike")

    snapshot = db.load_pool_serve_snapshot(limit=10)
    recent = db.get_recent_recommendation_signals_since(since=datetime(2020, 1, 1, tzinfo=UTC))

    assert [r["topic_group"] for r in snapshot.feedback_signals] == ["声乐"]
    assert [r["topic_group"] for r in snapshot.curator_signals] == ["声乐"]
    assert [r["topic_group"] for r in recent] == ["声乐"]


def test_feedback_target_does_not_follow_newer_unrelated_card(shared_id_pool: Database) -> None:
    db = shared_id_pool
    older = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    db.insert_recommendation("123", item_key="twitter:123", confidence=0.85)

    by_key = db.get_recommendation_by_identity(bvid="123", item_key="douyin:123")
    by_id = db.get_recommendation_by_id(older)

    assert by_key and by_key["id"] == older
    assert by_id and by_id["source_platform"] == by_key["source_platform"] == "douyin"
    assert db.get_recommendation_by_identity(bvid="123", item_key="youtube:123") is None


def test_notification_and_cover_feedback_use_resolved_cache_key(shared_id_pool: Database) -> None:
    db = shared_id_pool
    rid = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)

    notification = db.get_notification_candidate()
    assert notification and notification["title"] == "声乐"
    db.mark_notification_sent(notification["bvid"])
    assert db.get_notification_candidate() is None

    db.update_recommendation_feedback(rid, feedback_type="like")
    assert db.get_feedback_covers() == [
        {
            "bvid": "douyin:123",
            "cover_url": "https://example.com/douyin.jpg",
            "feedback_type": "like",
        }
    ]


def test_native_id_feedback_fallback_requires_an_unambiguous_target(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    latest = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    target = db.get_recommendation_by_identity(bvid="123")
    assert target and target["id"] == latest

    db.insert_recommendation("123", item_key="twitter:123", confidence=0.85)

    assert db.get_recommendation_by_identity(bvid="123") is None


def test_legacy_feedback_updates_only_its_platform_cache(shared_id_pool: Database) -> None:
    db = shared_id_pool
    rid = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)

    db.update_recommendation_feedback(rid, feedback_type="dislike")

    actions = {row["item_key"]: row["feedback_type"] for row in db.get_cached_content()}
    assert actions["douyin:123"] == "dislike"
    assert not actions["twitter:123"]


def test_unkeyed_legacy_feedback_needs_a_unique_cache_match(shared_id_pool: Database) -> None:
    db = shared_id_pool
    item = DiscoveredContent(
        content_id="456", source_platform="twitter", title="料理", topic_group="料理"
    )
    db.cache_content(item.item_key, **item.to_cache_kwargs())
    # Pre-item_key rows stored a bare native ID. New inserts fill the key.
    with db.conn:
        db.conn.executemany(
            "INSERT INTO recommendations (bvid, feedback_type) VALUES (?, 'dislike')",
            [("123",), ("456",)],
        )

    assert [row["topic_group"] for row in db.get_feedback_signals()] == ["料理"]
    assert db.get_recommendation_by_identity(bvid="123") is None
    found = db.get_recommendation_by_identity(item_key="twitter:456")
    assert found and found["title"] == "料理"


def _record_vote(db: Database, rid: int, action: str) -> int:
    return db.insert_event(
        "feedback",
        metadata={
            "event_namespace": "recommendation",
            "recommendation_id": rid,
            "feedback_type": action,
        },
    )


def test_correcting_a_repeated_card_replaces_old_ranking_and_cover_signals(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    key = "douyin:123"
    older = db.insert_recommendation(key, item_key=key, confidence=0.85)
    newer = db.insert_recommendation(key, item_key=key, confidence=0.85)
    # Revisit the older history card last. IDs alone do not express vote order.
    db.update_recommendation_feedback(newer, feedback_type="dislike")
    db.update_recommendation_feedback(older, feedback_type="like")

    assert [r["feedback_type"] for r in db.get_feedback_signals()] == ["like"]
    assert [r["feedback_type"] for r in db.get_feedback_covers()] == ["like"]
    assert [r["feedback_type"] for r in db.get_recommendations()] == ["dislike", "like"]


def test_delayed_feedback_cannot_cross_platforms_or_overwrite_a_correction(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    first = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    other = db.insert_recommendation("123", item_key="twitter:123", confidence=0.85)
    negative = _record_vote(db, first, "dislike")
    positive = _record_vote(db, other, "like")
    db.update_recommendation_feedback(other, feedback_type="like", event_id=positive)
    db.update_recommendation_feedback(first, feedback_type="dislike", event_id=negative)
    actions = {row["item_key"]: row["feedback_type"] for row in db.get_cached_content()}
    assert actions == {"twitter:123": "like", "douyin:123": "dislike"}

    later = db.insert_recommendation("douyin:123", item_key="douyin:123", confidence=0.85)
    correction = _record_vote(db, later, "like")
    db.update_recommendation_feedback(later, feedback_type="like", event_id=correction)
    db.update_recommendation_feedback(first, feedback_type="dislike", event_id=negative)

    assert all(row["feedback_type"] == "like" for row in db.get_cached_content())
