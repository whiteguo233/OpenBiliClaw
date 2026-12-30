"""Ranking and feedback must agree when platforms reuse native IDs."""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.recommendation.curator import PoolCurator
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile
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


@pytest.mark.parametrize("exploring", ["bilibili", "douyin"])
def test_startup_applies_the_floor_to_the_recommended_item_key(
    tmp_path: Path, exploring: str
) -> None:
    path = tmp_path / "restart.db"
    with closing(Database(path)) as db:
        db.initialize()
        for platform in ("bilibili", "douyin"):
            item = DiscoveredContent(
                bvid="123" if platform == "bilibili" else "",
                content_id="123",
                source_platform=platform,
                source_strategy="explore" if platform == exploring else "search",
                title=platform,
                relevance_score=0.9,
            )
            storage_key = "123" if platform == "bilibili" else item.item_key
            db.cache_content(storage_key, **item.to_cache_kwargs())
            db.insert_recommendation("123", item_key=item.item_key, confidence=0.59)
        expected = [f"{exploring}:123"]
        assert [r["item_key"] for r in db.get_recommendations(exclude_processed=True)] == expected

    with closing(Database(path)) as reopened:
        reopened.initialize()
        page = reopened.get_recommendations(exclude_processed=True)
        assert [row["item_key"] for row in page] == expected
        blocked = reopened.conn.execute(
            "SELECT item_key FROM recommendations WHERE feedback_type = 'suppressed_low_score'"
        ).fetchall()
        assert [row[0] for row in blocked] == [
            f"{platform}:123" for platform in ("bilibili", "douyin") if platform != exploring
        ]


def test_startup_floor_requires_a_unique_legacy_match_and_respects_recorded_votes(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    item = DiscoveredContent(
        content_id="456", source_platform="twitter", title="星图", source_strategy="explore"
    )
    db.cache_content(item.item_key, **item.to_cache_kwargs())
    with db.conn:
        db.conn.execute("UPDATE content_cache SET source='explore'")
        db.conn.executemany(
            "INSERT INTO recommendations (bvid, item_key, confidence, feedback_type)"
            " VALUES (?, ?, 0.59, ?)",
            [
                ("456", "", None),
                ("123", "", None),
                ("456", "douyin:456", None),
                ("123", "", "like"),
                ("456", "", "dislike"),
            ],
        )
    assert db.suppress_low_confidence_recommendations() == 2
    assert db.suppress_low_confidence_recommendations() == 0
    assert [
        r[0] for r in db.conn.execute("SELECT feedback_type FROM recommendations ORDER BY id")
    ] == [None, "suppressed_low_score", "suppressed_low_score", "like", "dislike"]
    assert db.suppress_low_confidence_recommendations(0.60) == 1


@pytest.mark.parametrize("floor", [0.50, 0.58, 0.60, 0.92])
def test_cleanup_only_reads_a_source_when_it_can_change_the_decision(
    tmp_path: Path, floor: float
) -> None:
    with closing(Database(tmp_path / "scores.db")) as db:
        db.initialize()
        db.set_admission_min_score(floor)
        low, high = sorted((floor, 0.58))
        expected: set[str] = set()
        lookups: set[str] = set()
        for strategy in ("search", "explore"):
            for i, score in enumerate([0.1, low - 0.001, low, (low + high) / 2, high, 1.0]):
                key = f"BV{strategy}{i}"
                db.cache_content(key, title=key, relevance_score=1.0, source=strategy)
                db.insert_recommendation(key, confidence=score)
                if score >= (0.58 if strategy == "explore" else floor):
                    expected.add(key)
                if low <= score < high:
                    lookups.add(key)

        observed: list[str] = []

        def read_strategy(key: str, source: str) -> str:
            observed.append(key)
            return source

        # Observe source reads without relying on a particular index or query plan.
        db.conn.create_function("read_strategy", 2, read_strategy)
        db.conn.execute(
            "CREATE TEMP VIEW content_cache AS SELECT item_key, bvid, content_id,"
            " read_strategy(bvid, source) AS source FROM main.content_cache"
        )
        db.suppress_low_confidence_recommendations()
        db.conn.execute("DROP VIEW temp.content_cache")
        kept = db.conn.execute("SELECT bvid FROM recommendations WHERE feedback_type IS NULL")
        assert {row[0] for row in kept} == expected
        assert set(observed) == lookups


def test_pending_history_drops_other_copies_of_a_disliked_item_only(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    older = db.insert_recommendation("123", item_key="douyin:123", confidence=0.95)
    other = db.insert_recommendation("123", item_key="twitter:123", confidence=0.83)
    newer = db.insert_recommendation("douyin:123", confidence=0.99)

    db.update_recommendation_feedback(older, feedback_type="dislike")
    assert [row["id"] for row in db.get_recommendations(exclude_processed=True)] == [other]
    assert [row["id"] for row in db.get_recommendations()] == [newer, other, older]

    # A corrected vote must not leave the newer, untouched card permanently blocked.
    db.update_recommendation_feedback(older, feedback_type="like")
    assert [row["id"] for row in db.get_recommendations(exclude_processed=True)] == [newer, other]


@pytest.mark.parametrize("surface", ["unread", "notification", "snapshot"])
def test_item_dislike_applies_across_recommendation_surfaces(
    shared_id_pool: Database, surface: str
) -> None:
    db = shared_id_pool
    older = db.insert_recommendation("123", item_key="douyin:123", confidence=0.95)
    other = db.insert_recommendation("123", item_key="twitter:123", confidence=0.83)
    newer = db.insert_recommendation("douyin:123", confidence=0.99)
    assert db.get_recommendation_feed_version([other, newer]) == newer

    db.update_recommendation_feedback(older, feedback_type="dislike")
    if surface == "unread":
        assert db.count_unread_recommendations() == 1
    elif surface == "notification":
        candidate = db.get_eligible_notification_candidate(disliked_topics=[])
        assert candidate and candidate["bvid"] == "twitter:123"
    else:
        assert db.get_recommendation_feed_version([other, newer]) is None
        assert db.get_recommendation_feed_version([other]) == newer


@pytest.mark.parametrize("action", ["snapshot", "dismiss"])
def test_consumed_items_leave_all_pending_surfaces_but_other_platforms_stay(
    shared_id_pool: Database, action: str
) -> None:
    db = shared_id_pool
    other = db.insert_recommendation("123", item_key="twitter:123", confidence=0.83)
    seen = db.insert_recommendation("123", item_key="douyin:123", confidence=0.99)
    if action == "snapshot":
        db.mark_items_seen("douyin", ["123"])
    else:
        assert db.mark_delight_seen("douyin:123")

    rows = db.get_recommendations(limit=1, exclude_processed=True)
    assert [row["id"] for row in rows] == [other]
    assert db.count_unread_recommendations() == 1
    assert db.get_recommendation_feed_version([other, seen]) is None
    assert db.get_recommendation_feed_version([other]) == seen
    candidate = db.get_eligible_notification_candidate(disliked_topics=[])
    assert candidate and candidate["id"] == other
    assert [row["id"] for row in db.get_recommendations()] == [seen, other]


@pytest.mark.parametrize("event", ["view", "like", "favorite", "coin"])
def test_pending_history_recognizes_consumption_with_one_missing_identity(
    tmp_path: Path, event: str
) -> None:
    with closing(Database(tmp_path / "seen.db")) as db:
        db.initialize()
        db.cache_content("BValready", title="已看", relevance_score=0.9)
        legacy = db.insert_recommendation("BValready", confidence=0.9)
        db._execute_write("UPDATE recommendations SET item_key = '' WHERE id = ?", (legacy,))
        uncached = db.insert_recommendation("BVmissing", confidence=0.9)
        ids = [uncached, legacy]
        assert [row["id"] for row in db.get_recommendations(exclude_processed=True)] == ids
        for key in ("BValready", "BVmissing"):
            db.insert_event(
                event, url=f"https://www.bilibili.com/video/{key}", metadata={"bvid": key}
            )

        assert db.get_recommendations(exclude_processed=True) == []
        assert db.get_recommendation_feed_version(ids) is None
        assert db.count_unread_recommendations() == 0
        assert [row["id"] for row in db.get_recommendations()] == ids


def test_history_and_feedback_use_the_recommended_platform(shared_id_pool: Database) -> None:
    db = shared_id_pool
    rid = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    db.update_recommendation_feedback(rid, feedback_type="dislike")

    snapshot = db.load_pool_serve_snapshot(limit=10)
    recent = db.get_recent_recommendation_signals_since(since=datetime(2020, 1, 1, tzinfo=UTC))

    assert [r["topic_group"] for r in snapshot.feedback_signals] == ["声乐"]
    assert [r["topic_group"] for r in snapshot.curator_signals] == ["声乐"]
    assert [r["topic_group"] for r in recent] == ["声乐"]


def test_author_dislike_only_breaks_close_ties_on_the_same_platform(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    rejected = DiscoveredContent(
        content_id="old",
        title="老片",
        author_name="  城市   WALK ",
        source_platform="youtube",
    )
    db.cache_content(rejected.item_key, **rejected.to_cache_kwargs())
    rid = db.insert_recommendation("old", item_key=rejected.item_key, confidence=0.85)
    db.update_recommendation_feedback(rid, feedback_type="dislike")
    curator = PoolCurator(db)

    def card(
        key: str, score: float, name: str = "城市 walk", platform: str = "youtube"
    ) -> DiscoveredContent:
        return DiscoveredContent(
            content_id=key, title=key, up_name=name, source_platform=platform, relevance_score=score
        )

    close = card("same", 0.88)
    strong = card("excellent", 0.96)
    alternate = card("other", 0.85, "其他作者")
    unrelated = card("foreign", 0.88, platform="douyin")
    cards = [close, strong, alternate, unrelated]
    snapshot = db.load_pool_serve_snapshot(limit=10)
    ctx = curator.build_context_from_rows([], list(snapshot.feedback_signals))
    scores = curator.score_candidates(cards, ctx)

    assert scores[close.scoring_key] < scores[alternate.scoring_key] < scores[strong.scoring_key]
    assert scores[unrelated.scoring_key] > scores[alternate.scoring_key]

    db.update_recommendation_feedback(rid, feedback_type="like")
    restored = curator.score_candidates(cards, curator.build_context())
    assert restored[close.scoring_key] > restored[alternate.scoring_key]


@pytest.mark.parametrize("platform, other", [("bilibili", "douyin"), ("douyin", "bilibili")])
def test_numeric_author_feedback_is_also_scoped_to_its_platform(
    shared_id_pool: Database, platform: str, other: str
) -> None:
    curator = PoolCurator(shared_id_pool)
    ctx = curator.build_context_from_rows(
        [],
        [
            {
                "up_mid": 42,
                "up_name": "轻舟",
                "source_platform": platform,
                "feedback_type": "dislike",
            }
        ],
    )

    def card(key: str, site: str, mid: int) -> DiscoveredContent:
        return DiscoveredContent(
            content_id=key, source_platform=site, up_mid=mid, up_name="轻舟", relevance_score=0.9
        )

    same = card("same", platform, 42)
    distinct = card("distinct", platform, 77)
    foreign = card("foreign", other, 42)
    unknown = card("unknown", platform, 0)
    scores = curator.score_candidates([same, distinct, foreign, unknown], ctx)
    assert scores[same.scoring_key] < scores[distinct.scoring_key]
    assert (
        scores[foreign.scoring_key] == scores[distinct.scoring_key] == scores[unknown.scoring_key]
    )


def test_author_placeholders_never_link_unrelated_items(shared_id_pool: Database) -> None:
    curator = PoolCurator(shared_id_pool)
    examples = [
        ("reddit", "[deleted]"),
        ("reddit", "u/[removed]"),
        ("zhihu", "匿名用户"),
        ("douyin", "未知作者"),
        ("youtube", "YouTube"),
        ("twitter", "None"),
        ("xiaohongshu", "   "),
        ("web", "站内编辑"),
        ("unknown", "账号名"),
    ]
    rows = [
        {"source_platform": site, "author_name": author, "feedback_type": "dislike"}
        for site, author in examples
    ]
    cards = [
        DiscoveredContent(
            content_id=str(index), source_platform=site, author_name=author, relevance_score=0.85
        )
        for index, (site, author) in enumerate(examples)
    ]
    clean = curator.score_candidates(cards, curator.build_context_from_rows([], []))
    after = curator.score_candidates(cards, curator.build_context_from_rows([], rows))
    assert after == clean


def test_feedback_target_does_not_follow_newer_unrelated_card(shared_id_pool: Database) -> None:
    db = shared_id_pool
    older = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    db.insert_recommendation("123", item_key="twitter:123", confidence=0.85)

    by_key = db.get_recommendation_by_identity(bvid="123", item_key="douyin:123")
    by_id = db.get_recommendation_by_id(older)

    assert by_key and by_key["id"] == older
    assert by_id and by_id["source_platform"] == by_key["source_platform"] == "douyin"
    assert db.get_recommendation_by_identity(bvid="123", item_key="youtube:123") is None


@pytest.mark.parametrize("surface", ["notification", "history"])
@pytest.mark.parametrize("legacy_name", ["", "另一种作者名"])
def test_pending_cards_check_the_platform_author_even_with_a_legacy_name(
    tmp_path: Path, surface: str, legacy_name: str
) -> None:
    from openbiliclaw.recommendation.exclusion import filter_recommendation_rows

    topics = ["手柄开箱攻略"]
    with closing(Database(tmp_path / "creator.db")) as db:
        db.initialize()
        for key, name, score in (("safe", "技术志", 0.85), ("avoid", "手柄 开箱攻略组", 0.99)):
            card = DiscoveredContent(
                source_platform="youtube",
                content_id=key,
                title="硬件实测",
                up_name=legacy_name,
                author_name=name,
                relevance_score=score,
            )
            db.cache_content(card.item_key, **card.to_cache_kwargs())
            db.insert_recommendation(card.item_key, confidence=score)

        if surface == "notification":
            candidate = db.get_eligible_notification_candidate(disliked_topics=topics)
            assert candidate and candidate["bvid"] == "youtube:safe"
            assert "author_name" not in candidate
        else:
            rows = db.get_recommendations(exclude_processed=True)
            safe = filter_recommendation_rows(rows, topics)
            assert [row["bvid"] for row in safe] == ["youtube:safe"]
            assert all("author_name" not in row for row in db.get_recommendations())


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


def _surprise_vote(db: Database, key: str, action: str) -> None:
    event_id = db.insert_event(
        "feedback",
        metadata={
            "source": "delight_response",
            "event_namespace": "recommendation",
            "bvid": key,
            "feedback_type": action,
        },
    )
    assert db.project_delight_feedback(event_id) == key


def test_surprise_votes_reach_ranking_and_cover_history_without_a_regular_card(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    _surprise_vote(db, "douyin:123", "dislike")
    snapshot = db.load_pool_serve_snapshot(limit=10, curator_history_limit=3)
    assert [(r["feedback_type"], r["title"]) for r in snapshot.feedback_signals] == [
        ("dislike", "声乐")
    ]
    assert db.get_feedback_covers() == [
        {
            "bvid": "douyin:123",
            "cover_url": "https://example.com/douyin.jpg",
            "feedback_type": "dislike",
        }
    ]
    assert db.latest_feedback_at()
    assert not db.get_recommendations()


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


def test_surprise_dislike_and_change_of_mind_move_related_cards(tmp_path: Path) -> None:
    with closing(Database(tmp_path / "refresh.db")) as db:
        db.initialize()
        db.cache_content("BVphoto", title="镜头对比", topic_key="相机测评", topic_group="摄影")
        db.cache_content("BVfilm", title="冲卷", topic_key="胶片冲洗", topic_group="摄影")
        _surprise_vote(db, "BVphoto", "dislike")
        _surprise_vote(db, "BVfilm", "like")
        curator = PoolCurator(db)
        cards = [
            DiscoveredContent(
                bvid=f"BVnext{i}", topic_key=topic, topic_group="摄影", relevance_score=0.91
            )
            for i, topic in enumerate(("相机测评", "胶片冲洗", "建筑构图"))
        ]
        scores = curator.score_candidates(cards, curator.build_context())
        equipment, film, architecture = [scores[card.scoring_key] for card in cards]
        assert equipment < architecture < film

        _surprise_vote(db, "BVphoto", "like")
        corrected = curator.score_candidates(cards, curator.build_context())
        assert corrected[cards[0].scoring_key] > equipment
        assert len(db.get_feedback_signals()) == 2


def test_delight_correction_stops_batch_penalty_without_rewriting_card_history(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    db.cache_content("BVstart", title="开场", relevance_score=0.9)
    db.cache_content("BVend", title="结尾", relevance_score=0.9)
    keys = ["BVstart", "douyin:123", "BVend"]
    saved = db.persist_pool_serve([{"bvid": key, "confidence": 0.9} for key in keys], keys)
    start, negative, end = saved.recommendation_ids
    db.update_recommendation_feedback(negative, feedback_type="dislike")
    _surprise_vote(db, "twitter:123", "like")
    assert len(db.get_batch_dislike_signals([start, end])) == 2
    _surprise_vote(db, "douyin:123", "like")
    with db.conn:
        db.conn.execute("UPDATE recommendations SET feedback_at='2026-01-01 12:00:00'")
        db.conn.execute("UPDATE content_cache SET feedback_at='2026-01-01 12:00:00'")
    assert db.get_batch_dislike_signals([start, end]) == []
    assert db.get_recommendation_by_id(negative)["feedback_type"] == "dislike"
    assert [row["feedback_type"] for row in db.get_feedback_signals()] == ["like", "like"]
    assert [row["feedback_type"] for row in db.get_feedback_covers()] == ["like", "like"]


def test_unstamped_and_older_projections_do_not_displace_newer_card_votes(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    _surprise_vote(db, "douyin:123", "dislike")
    _surprise_vote(db, "twitter:123", "dislike")
    with db.conn:
        db.conn.execute("UPDATE content_cache SET feedback_at=NULL WHERE item_key='twitter:123'")
        db.conn.execute(
            "INSERT INTO recommendations (bvid, item_key, feedback_type, feedback_at) "
            "VALUES ('123','douyin:123','like',datetime('now', '+1 minute'))"
        )
    assert [(row["title"], row["feedback_type"]) for row in db.get_feedback_signals()] == [
        ("声乐", "like")
    ]
    assert [row["feedback_type"] for row in db.get_feedback_covers()] == ["like"]


def test_batch_dislikes_respect_canonical_identity_and_same_second_corrections(
    shared_id_pool: Database,
) -> None:
    db = shared_id_pool
    prior = db.insert_recommendation("123", item_key="douyin:123", confidence=0.85)
    other = db.insert_recommendation("123", item_key="twitter:123", confidence=0.85)
    db.cache_content("BVstart", title="开场", relevance_score=0.9)
    db.cache_content("BVend", title="结尾", relevance_score=0.9)
    keys = ["BVstart", "douyin:123", "BVend"]
    saved = db.persist_pool_serve([{"bvid": key, "confidence": 0.9} for key in keys], keys)
    start, negative, end = saved.recommendation_ids
    db.update_recommendation_feedback(negative, feedback_type="dislike")
    db.update_recommendation_feedback(other, feedback_type="like")
    matches = db.get_batch_dislike_signals([start, end])
    assert {(r["recommendation_id"], r["source_platform"]) for r in matches} == {
        (start, "douyin"),
        (end, "douyin"),
    }
    # The correction arrived on an older card in the same second.
    db.update_recommendation_feedback(prior, feedback_type="like")
    with db.conn:
        db.conn.execute("UPDATE recommendations SET feedback_at='2026-01-01 12:00:00'")
    assert db.get_batch_dislike_signals([start, end]) == []


@pytest.mark.parametrize("ambiguous", [False, True])
def test_legacy_native_correction_only_cancels_unambiguous_batch_dislikes(
    shared_id_pool: Database, ambiguous: bool
) -> None:
    db = shared_id_pool
    db.cache_content("BVstart", title="开场", relevance_score=0.9)
    db.cache_content("BVend", title="结尾", relevance_score=0.9)
    keys = ["douyin:123", "BVstart", "BVend"]
    saved = db.persist_pool_serve([{"bvid": key, "confidence": 0.9} for key in keys], keys)
    negative, start, end = saved.recommendation_ids
    db.update_recommendation_feedback(negative, feedback_type="dislike")
    with db.conn:
        if not ambiguous:
            db.conn.execute(
                "UPDATE content_cache SET content_id='456' WHERE item_key='twitter:123'"
            )
        db.conn.execute(
            "INSERT INTO recommendations (bvid, feedback_type, feedback_at) "
            "VALUES ('123', 'like', datetime('now', '+1 minute'))"
        )
    assert bool(db.get_batch_dislike_signals([start, end])) is ambiguous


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


@pytest.mark.parametrize("positive", ["like", "save"])
@pytest.mark.parametrize("swap", [False, True])
def test_mixed_group_votes_distinguish_the_liked_subject_from_the_disliked_one(
    tmp_path: Path, positive: str, swap: bool
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    feedback = [
        {"feedback_type": positive, "topic_key": "胶片冲洗", "topic_group": " 摄影 "},
        {"feedback_type": "dislike", "topic_key": "相机测评", "topic_group": "摄影"},
    ]
    if swap:
        feedback.reverse()
    ctx = curator.build_context_from_rows([], feedback)
    cards = [
        DiscoveredContent(bvid=f"BV{i}", topic_key=topic, topic_group=group, relevance_score=0.9)
        for i, (topic, group) in enumerate(
            [("胶片冲洗", "摄影"), ("相机测评", "摄影"), ("建筑构图", "摄影"), ("陶瓷修复", "工艺")]
        )
    ]
    scores = curator.score_candidates(cards, ctx)
    liked, disliked, novel, unrelated = [scores[item.scoring_key] for item in cards]
    assert liked > novel == unrelated > disliked


def test_only_available_topic_is_still_evidence_even_with_mixed_votes(tmp_path: Path) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    card = DiscoveredContent(bvid="BVphoto", topic_group="摄影", relevance_score=0.9)
    positive = {"feedback_type": "save", "topic_key": "胶片冲洗", "topic_group": "摄影"}
    negative = {"feedback_type": "dislike", "topic_key": "相机测评", "topic_group": "摄影"}

    def score(*signals: dict[str, str]) -> float:
        ctx = curator.build_context_from_rows([], list(signals))
        return curator.score_candidates([card], ctx)[card.scoring_key]

    assert score(negative) < score() < score(positive)
    for key in ("", "  ", "摄影"):
        assert score(negative | {"topic_key": key}, positive) < score()


async def test_mixed_group_votes_do_not_need_extra_embedding_calls(tmp_path: Path) -> None:
    class Embeddings:
        similarity_threshold = 0.9

        async def embed(self, text: str) -> list[float]:
            pytest.fail(f"already covered by explicit feedback: {text}")

    curator = PoolCurator(Database(tmp_path / "feed.db"))
    ctx = curator.build_context_from_rows(
        [],
        [
            {"feedback_type": "like", "topic_key": "胶片冲洗", "topic_group": "摄影"},
            {"feedback_type": "dislike", "topic_key": "相机测评", "topic_group": "摄影"},
        ],
    )
    cards = [
        DiscoveredContent(bvid=f"BV{i}", topic_key=topic, topic_group="摄影", relevance_score=0.9)
        for i, topic in enumerate(("胶片冲洗", "建筑构图", "相机测评"))
    ]
    scores = await curator.score_candidates_async(cards, ctx, embedding_service=Embeddings())
    assert scores == curator.score_candidates(cards, ctx)
    liked, novel, disliked = [scores[c.scoring_key] for c in cards]
    assert liked > novel > disliked


@pytest.mark.parametrize("history_size", [1, 5, 10])
def test_first_reshuffle_still_prefers_a_strong_new_subject_in_a_familiar_group(
    tmp_path: Path, history_size: int
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    history = [{"topic_key": "胶片显影", "topic_group": "摄影"}]
    history.extend(
        {"topic_key": f"乐器{i}", "topic_group": "音乐"} for i in range(history_size - 1)
    )
    ctx = curator.build_context_from_rows(history, [])
    candidates = [
        DiscoveredContent(bvid=f"BV{i}", topic_key=subject, topic_group=group, relevance_score=rel)
        for i, (subject, group, rel) in enumerate(
            [
                ("候鸟抓拍", "摄影", 0.94),
                ("摇滚演出", "演出", 0.92),
                ("车展速报", "汽车", 0.67),
                ("胶片显影", "摄影", 0.94),
            ]
        )
    ]
    scores = curator.score_candidates(candidates, ctx)
    adjacent, fresh, weak, repeated = [scores[c.scoring_key] for c in candidates]
    assert fresh > adjacent > weak > repeated


@pytest.mark.parametrize(
    ("previous", "current", "repeat", "negative"),
    [
        ("", "候鸟抓拍", False, False),
        ("摄影", "候鸟抓拍", False, False),
        ("胶片显影", "", False, False),
        ("胶片显影", "摄影", False, False),
        ("胶片显影", " 候鸟抓拍 ", True, False),
        ("胶片显影", "候鸟抓拍", False, True),
    ],
)
def test_short_history_still_protects_repeated_disliked_and_unknown_subjects(
    tmp_path: Path, previous: str, current: str, repeat: bool, negative: bool
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    history = [{"topic_key": previous, "topic_group": "摄影"}]
    if repeat:
        history.append({"topic_key": "人像", "topic_group": "摄影"})
    votes = [history[0] | {"feedback_type": "dislike"}] if negative else []
    ctx = curator.build_context_from_rows(history, votes)
    familiar = DiscoveredContent(
        bvid="BVphoto", topic_group="摄影", topic_key=current, relevance_score=0.94
    )
    fresh = DiscoveredContent(bvid="BVfilm", topic_group="电影", relevance_score=0.67)
    scores = curator.score_candidates([familiar, fresh], ctx)
    assert scores[familiar.scoring_key] < scores[fresh.scoring_key]


@pytest.mark.parametrize("vote", ["like", "save"])
async def test_one_well_matched_followup_can_compete_after_positive_feedback(
    tmp_path: Path, vote: str
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    first = {"topic_key": "收音机修复", "topic_group": "音频"}
    ctx = curator.build_context_from_rows([first], [first | {"feedback_type": vote}])
    weaker = DiscoveredContent(
        bvid="BVwood", topic_key="收音机修复", topic_group="木工", relevance_score=0.94
    )
    best = DiscoveredContent(
        bvid="BVradio", topic_key=" 收音机修复 ", topic_group="音频", relevance_score=0.96
    )
    fresh = DiscoveredContent(bvid="BVfield", topic_group="观鸟", relevance_score=0.87)
    equal = DiscoveredContent(bvid="BVnew", topic_group="建筑", relevance_score=0.96)
    for cards in ([weaker, best, fresh, equal], [equal, best, fresh, weaker]):
        scores = curator.score_candidates(cards, ctx)
        assert await curator.score_candidates_async(cards, ctx) == scores
        assert scores[best.scoring_key] == pytest.approx(scores[equal.scoring_key])
        assert scores[best.scoring_key] > scores[fresh.scoring_key] > scores[weaker.scoring_key]


@pytest.mark.parametrize(
    "conflict",
    ["creator", "name", "series", "subject", "group", "repeated", "broad", "only_category"],
)
def test_liked_followup_does_not_bypass_negative_or_repeated_signals(
    tmp_path: Path, conflict: str
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    first = {"topic_key": "收音机修复", "topic_group": "音频"}
    history = [first]
    votes = [first | {"feedback_type": "like"}]
    candidate = DiscoveredContent(
        bvid="BVrepair",
        source_platform="bilibili",
        topic_key="收音机修复",
        topic_group="音频",
        relevance_score=0.96,
        up_mid=5,
        up_name="维修店",
        franchise_key="修复日志",
    )
    if conflict == "repeated":
        history.append(first)
    elif conflict == "broad":
        history.append({"topic_key": "磁带", "topic_group": "音频"})
    elif conflict == "only_category":
        votes = [{"feedback_type": "like", "topic_group": "收音机修复"}]
    else:
        negative: dict[str, object] = {
            "creator": {"up_mid": 5},
            "name": {"up_name": "维修店"},
            "series": {"franchise_key": "修复日志"},
            "subject": {"topic_key": "收音机修复"},
            "group": {"topic_group": "音频"},
        }[conflict]
        if conflict == "name":
            candidate.up_mid = 0
        votes.append({"feedback_type": "dislike", "source_platform": "bilibili", **negative})
    fresh = DiscoveredContent(bvid="BVfield", topic_group="观鸟", relevance_score=0.83)
    ctx = curator.build_context_from_rows(history, votes)
    scores = curator.score_candidates([candidate, fresh], ctx)
    assert scores[candidate.scoring_key] < scores[fresh.scoring_key]


def test_only_competitive_followups_get_a_second_look(tmp_path: Path) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    first = {"topic_key": "玻璃烧制", "topic_group": "手工"}
    ctx = curator.build_context_from_rows([first], [first | {"feedback_type": "like"}])
    best = DiscoveredContent(bvid="BVfirst", topic_group="建筑", relevance_score=0.95)
    another = DiscoveredContent(bvid="BVsky", topic_group="观星", relevance_score=0.81)
    familiar = DiscoveredContent(
        bvid="BVglass", topic_key="玻璃烧制", topic_group="手工", relevance_score=0.90
    )
    cards = [familiar, best, another]
    scores = curator.score_candidates(cards, ctx)
    assert scores[best.scoring_key] > scores[familiar.scoring_key] > scores[another.scoring_key]
    familiar.relevance_score = 0.89
    scores = curator.score_candidates(cards, ctx)
    assert scores[familiar.scoring_key] < scores[another.scoring_key]


def _new_subject_cards() -> list[DiscoveredContent]:
    return [
        DiscoveredContent(
            bvid=f"BV{i}",
            topic_key=subject,
            topic_group=group,
            relevance_score=score,
            source_strategy="search",
            up_mid=10 + i,
        )
        for i, (subject, group, score) in enumerate(
            [
                ("海边录音", "声音", 0.94),
                ("修复壁画", "美术", 0.91),
                ("车展速报", "汽车", 0.77),
                ("候鸟抓拍", "摄影", 0.92),
                ("星野追踪", "摄影", 0.91),
            ]
        )
    ]


def test_profile_dislike_preempts_followup_without_hiding_a_compatible_subtopic(
    tmp_path: Path,
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    ctx = curator.build_context_from_rows([{"topic_key": "胶片显影", "topic_group": "摄影"}], [])
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("摄影", "爱好", weight=0.9),
                InterestTag("天文摄影", "摄影", weight=0.8),
            ],
            disliked_topics=[" 摄 影 "],
        )
    )
    cards = _new_subject_cards()
    base = curator.score_candidates(cards, ctx)
    current = ctx.with_profile(profile)
    assert curator.score_candidates(cards, current) == base
    assert current.active_interests == current.strong_interests == frozenset({"天文摄影"})
    profile.preferences.disliked_topics.clear()
    assert curator.score_candidates(cards, ctx.with_profile(profile)) != base


async def test_active_interest_recovers_only_one_new_subject_after_two_fresh_leaders(
    tmp_path: Path,
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    ctx = curator.build_context_from_rows([{"topic_key": "胶片显影", "topic_group": "摄影"}], [])
    profile = SoulProfile(
        preferences=PreferenceLayer(interests=[InterestTag(" 摄影 ", "爱好", weight=0.7)])
    )
    cards = _new_subject_cards()
    original = curator.score_candidates(cards, ctx)
    assert original[cards[2].scoring_key] > original[cards[3].scoring_key]
    enriched = ctx.with_profile(profile)
    profile.preferences.interests.clear()
    for batch in (cards, list(reversed(cards))):
        scores = curator.score_candidates(batch, enriched)
        assert scores == await curator.score_candidates_async(batch, enriched)
        assert sorted(scores, key=scores.__getitem__, reverse=True) == [
            cards[i].scoring_key for i in (0, 1, 3, 2, 4)
        ]
        assert {k for k in original if original[k] != scores[k]} == {cards[3].scoring_key}
    assert curator.score_candidates(cards, enriched.with_profile(profile)) == original


@pytest.mark.parametrize(
    "reason",
    [
        "weak",
        "trial",
        "archived",
        "decaying",
        "disliked_author",
        "disliked_key",
        "disliked_group",
        "same_key",
        "same_as_leader",
        "same_leaders",
        "unknown_history",
        "twice",
        "leaders_repeat",
        "first_active",
        "second_active",
        "third_active",
        "third_liked",
        "third_explore",
        "third_close",
        "guarded",
        "not_competitive",
    ],
)
def test_interest_followup_does_not_override_a_protected_or_ambiguous_choice(
    tmp_path: Path, reason: str
) -> None:
    curator = PoolCurator(Database(tmp_path / "feed.db"))
    interests = [InterestTag("摄影", "爱好", weight=0.9)]
    history = [{"topic_key": "胶片显影", "topic_group": "摄影"}]
    votes: list[dict[str, object]] = []
    first, second, third, candidate = _new_subject_cards()[:4]
    if reason == "weak":
        interests[0].weight = 0.69
    elif reason in ("trial", "archived", "decaying"):
        interests[0].state = reason
    elif reason.startswith("disliked"):
        negative: dict[str, object] = {
            "disliked_author": {"up_mid": candidate.up_mid},
            "disliked_key": {"topic_key": candidate.topic_key},
            "disliked_group": {"topic_group": candidate.topic_group},
        }[reason]
        votes.append({"feedback_type": "dislike", "source_platform": "bilibili", **negative})
    elif reason == "same_key":
        candidate.topic_key = " 胶片显影 "
    elif reason == "same_as_leader":
        candidate.topic_key = first.topic_key
    elif reason == "same_leaders":
        second.topic_key = first.topic_key
    elif reason == "unknown_history":
        history[0]["topic_key"] = ""
    elif reason == "twice":
        history.append({"topic_key": "相纸放大", "topic_group": "摄影"})
    elif reason == "leaders_repeat":
        second.topic_group = first.topic_group
    elif reason == "first_active":
        interests.append(InterestTag("海边录音", "爱好", weight=0.8))
    elif reason == "second_active":
        interests.append(InterestTag("美术", "爱好", weight=0.3))
    elif reason == "third_active":
        interests.append(InterestTag("汽车", "爱好", weight=0.3))
    elif reason == "third_liked":
        votes.append({"feedback_type": "save", "topic_key": third.topic_key})
    elif reason == "third_explore":
        third.source_strategy = "explore"
    elif reason == "third_close":
        third.relevance_score = 0.83
    elif reason == "not_competitive":
        candidate.relevance_score = 0.87
        third.relevance_score = 0.71

    ctx = curator.build_context_from_rows(history, votes)
    if reason == "guarded":
        ctx = replace(ctx, over_budget_amplification_keys=frozenset({"摄影"}))
    profile = SoulProfile(preferences=PreferenceLayer(interests=interests))
    cards = [first, second, third, candidate]
    assert curator.score_candidates(cards, ctx.with_profile(profile)) == curator.score_candidates(
        cards, ctx
    )
