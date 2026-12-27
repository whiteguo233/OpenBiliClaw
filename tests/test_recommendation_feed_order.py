"""Keep the serving order across a database round trip to the home feed."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.recommendation.curator import PoolCurator, prioritize_batch_alternatives
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import SoulProfile
from openbiliclaw.storage.database import Database


class _Soul:
    def is_profile_ready(self) -> bool:
        return True

    async def get_profile(self) -> SoulProfile:
        return SoulProfile()


def _stock(db: Database, prefix: str) -> None:
    topics = ["考古", "天文", "建筑", "潜水", "音乐", "音乐"]
    for i, topic in enumerate(topics):
        db.cache_content(
            f"{prefix}{i}",
            title=f"{topic} {i}",
            up_mid=i + 1,
            topic_group=topic,
            style_key=("deep_focus", "hands_on", "daily_wander")[i % 3],
            pool_expression=f"看看{topic} {i}",
            pool_topic_label=topic,
            relevance_score=0.96 - 0.04 * i,
            source="search",
        )


def test_home_reacts_to_dislike_without_reordering_other_batches_or_history(tmp_path: Path) -> None:
    from openbiliclaw.memory.manager import MemoryManager

    with closing(Database(tmp_path / "respond.db")) as db:
        memory = MemoryManager(tmp_path, database=db)
        memory.initialize()

        def batch(prefix: str) -> list[int]:
            signals = [
                ("街头 摄影", "城市纪实", 101),
                ("街头  摄影", "", 102),
                ("纪录片", "城市纪实", 103),
                ("旅行", "", 101),
                ("星空摄影", "", 104),
                ("木工", "", 105),
                ("咖啡", "", 106),
            ]
            rows = []
            for i, (topic, series, author) in enumerate(signals):
                key = f"{prefix}{i}"
                db.cache_content(
                    key,
                    title=topic,
                    topic_key=topic,
                    topic_group="摄影" if i in (0, 1, 4) else topic,
                    franchise_key=prefix + series if series else "",
                    up_mid=author,
                    relevance_score=0.9,
                    pool_expression="看看" + topic,
                    pool_topic_label=topic,
                    source="search",
                )
                rows.append({"bvid": key, "expression": "看看" + topic, "confidence": 0.9})
            saved = db.persist_pool_serve(rows, [str(row["bvid"]) for row in rows])
            return list(saved.recommendation_ids)

        old = batch("BVearlier")
        new = batch("BVnew")
        app = create_app(database=db, memory_manager=memory, soul_engine=_Soul())
        with closing(TestClient(app)) as client:

            def ids(path: str = "/api/recommendations") -> list[int]:
                result = client.get(path, params={"limit": 20})
                assert result.status_code == 200
                return [row["id"] for row in result.json()["items"]]

            assert ids() == new + old
            result = client.post(
                "/api/feedback",
                json={
                    "recommendation_id": new[0],
                    "feedback_type": "dislike",
                    "request_id": "home-dislike",
                },
            )
            assert result.status_code == 200
            expected = new[4:] + new[1:4] + old
            assert ids() == expected
            assert ids("/api/recommendations/preview") == expected
            assert [r["id"] for r in db.get_recommendations(limit=20)] == list(reversed(old + new))
            changed = client.post(
                "/api/feedback",
                json={
                    "recommendation_id": new[0],
                    "feedback_type": "like",
                    "request_id": "home-change-mind",
                },
            )
            assert changed.status_code == 200
            assert ids() == new[1:] + old


@pytest.mark.parametrize(
    ("platform", "author_id", "confidence", "order"),
    [
        ("bilibili", 12, 0.88, [2, 1]),
        ("bilibili", 12, 0.879, [1, 2]),
        ("douyin", 12, 0.90, [1, 2]),
        ("bilibili", 0, 0.90, [1, 2]),
    ],
)
def test_batch_dislike_requires_a_close_alternative_and_strong_identity(
    platform: str, author_id: int, confidence: float, order: list[int]
) -> None:
    rows = [
        dict(id=1, source_platform=platform, up_mid=author_id, up_name="同名", confidence=0.9),
        dict(id=2, confidence=confidence),
    ]
    signals = [
        dict(recommendation_id=i, batch_id=1, source_platform="bilibili", up_mid=12, up_name="同名")
        for i in (1, 2)
    ]
    result = prioritize_batch_alternatives(rows, signals)
    assert [r["id"] for r in result] == order
    assert [r["id"] for r in rows] == [1, 2]


@pytest.mark.parametrize(
    ("groups", "expected"),
    [
        (["甲", "乙", "甲"], [1, 2, 3]),
        (["甲", "乙", "丙", "乙", "丁"], [2, 3, 1, 4, 5]),
    ],
)
def test_batch_dislike_never_clusters_topics_or_adds_repeats_to_the_first_three(
    groups: list[str], expected: list[int]
) -> None:
    rows = [
        dict(id=i, topic_key=f"主题{i}", topic_group=group, confidence=0.9)
        for i, group in enumerate(groups, 1)
    ]
    signals = [dict(recommendation_id=row["id"], batch_id=1, topic_key="主题1") for row in rows]
    result = prioritize_batch_alternatives(rows, signals)
    assert [r["id"] for r in result] == expected


@pytest.mark.parametrize("start", [1, 2])
def test_batch_feedback_preserves_spacing_across_the_visible_batch_boundary(start: int) -> None:
    rows = [
        dict(id=i, topic_key=f"主题{i}", topic_group=topic, confidence=0.9)
        for i, topic in enumerate(["摄影", "木工", "摄影"], 1)
    ]
    signals = [
        dict(recommendation_id=i, batch_id=start, topic_key=f"主题{start}")
        for i in [start, start + 1]
    ]
    assert prioritize_batch_alternatives(rows, signals) == rows


@pytest.mark.parametrize(
    ("blocked", "shared_series", "visible", "new"),
    [(12, False, 0, 6), (0, True, 2, 6), (3, False, 9, 6), (2, False, 10, 0)],
)
def test_home_tops_up_based_on_visible_cards_after_dislikes_and_series_cap(
    tmp_path: Path, blocked: int, shared_series: bool, visible: int, new: int
) -> None:
    class Soul(_Soul):
        def get_effective_disliked_topics(self) -> list[str]:
            return ["广告"]

        async def get_profile(self) -> SoulProfile:
            profile = SoulProfile()
            profile.preferences.disliked_topics = self.get_effective_disliked_topics()
            return profile

    with closing(Database(tmp_path / "visible.db")) as db:
        db.initialize()
        for i in range(12):
            key = f"BVpast{i}"
            topic = "广告" if i < blocked else f"天文{i}"
            db.cache_content(
                key,
                title=key,
                pool_status="shown",
                topic_group=topic,
                franchise_key="同一系列" if shared_series else "",
                relevance_score=0.9,
            )
            db.insert_recommendation(key, topic=topic, confidence=0.9)
        _stock(db, "BVfresh")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=Soul(), recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            preview = client.get("/api/recommendations/preview", params={"limit": 20})
            assert len(preview.json()["items"]) == visible
            assert db.count_recommendations() == 12
            cards = client.get("/api/recommendations").json()["items"]
            assert len(cards) == visible + new
            assert all(card["topic_label"] != "广告" for card in cards)
            assert [c["bvid"] for c in cards[new:]] == [c["bvid"] for c in preview.json()["items"]]
            assert db.count_recommendations() == 12 + new


def test_hidden_history_cannot_bypass_top_up_debounce_when_a_snapshot_changes(
    tmp_path: Path,
) -> None:
    class UnavailableSoul(_Soul):
        reads = 0
        topics = ["广告"]

        def get_effective_disliked_topics(self) -> list[str]:
            return self.topics

        async def get_profile(self) -> SoulProfile:
            self.reads += 1
            raise RuntimeError("profile unavailable")

    with closing(Database(tmp_path / "debounce.db")) as db:
        db.initialize()
        for i in range(12):
            db.insert_recommendation(f"BVpast{i}", topic="广告", confidence=0.9)
        _stock(db, "BVnew")
        soul = UnavailableSoul()
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=soul, recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            assert client.get("/api/recommendations").json()["items"] == []
            assert soul.reads == 1
            # A different digest forces a cache miss without waiting for the TTL.
            soul.topics = ["广告", "综艺"]
            assert client.get("/api/recommendations").json()["items"] == []
            assert soul.reads == 1
            assert db.count_recommendations() == 12


def test_card_expiring_while_checking_empty_stock_is_not_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial = datetime.now(UTC)
    clock = initial
    advance_on_read = False

    class Clock:
        @classmethod
        def now(cls, tz: object) -> datetime:
            return clock

    class EmptyStock(Database):
        def count_pool_candidates(self, *args: object, **kwargs: object) -> int:
            nonlocal clock
            if advance_on_read:
                clock = initial + timedelta(hours=2)
            return 0

    with closing(EmptyStock(tmp_path / "expiry.db")) as db:
        db.initialize()
        db.cache_content(
            "BVsoon",
            title="临近失效",
            pool_status="shown",
            relevance_score=0.9,
            temporal_class="breaking",
            temporal_confidence=0.95,
            temporal_reason="当日新闻，采用三天时效",
            temporal_policy_version="v1",
            published_at=(initial - timedelta(days=3) + timedelta(hours=1)).isoformat(),
        )
        db.insert_recommendation("BVsoon", confidence=0.9)
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        monkeypatch.setattr("openbiliclaw.api.app.datetime", Clock)
        with closing(TestClient(app)) as client:
            assert len(client.get("/api/recommendations/preview").json()["items"]) == 1
            advance_on_read = True
            home = client.get("/api/recommendations").json()["items"]
            assert clock > initial
            assert home == []


@pytest.mark.parametrize(("stored_floor", "floor"), [(0.60, 0.60), (0.72, 0.72), (0.60, 0.72)])
def test_home_and_preview_follow_the_exact_exploration_floor(
    tmp_path: Path, stored_floor: float, floor: float
) -> None:
    with closing(Database(tmp_path / "admission.db")) as db:
        db.initialize()
        db.set_admission_min_score(stored_floor)
        cases = [
            ("allow", "explore", 0.58),
            ("lower", "explore", 0.5799),
            ("normalized", "  EXPLORE  ", 0.59),
            ("prefix", "explore-backfill", floor - 0.001),
            ("regular", "search", floor),
            ("under", "search", floor - 0.001),
        ]
        for name, source, score in cases:
            db.cache_content(
                name, title=name, relevance_score=0.95, source=source, pool_status="shown"
            )
            db.insert_recommendation(name, confidence=score)
        expected = ["regular", "normalized", "allow"]
        stored = db.get_recommendations(exclude_processed=True)
        # A config refresh can make the API's check stricter than this read.
        db_expected = (
            expected
            if floor == stored_floor
            else ["under", "regular", "prefix", "normalized", "allow"]
        )
        assert [row["bvid"] for row in stored] == db_expected
        assert all("source_strategy" not in row for row in db.get_recommendations())

        app = create_app(database=db, soul_engine=_Soul())
        cfg = Config()
        cfg.discovery.admission_min_score = floor
        app.state.runtime_context.config = cfg
        with closing(TestClient(app)) as client:
            for endpoint in ("/api/recommendations/preview", "/api/recommendations"):
                response = client.get(endpoint)
                assert response.status_code == 200
                cards = response.json()["items"]
                assert [card["bvid"] for card in cards] == expected
                assert all("source_strategy" not in card for card in cards)


def test_home_bootstrap_preserves_curator_and_diversity_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "home.db")
    db.initialize()
    try:
        _stock(db, "BVhome")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        # Exercise the actual top-up without a concurrent background refill
        # or a startup pass reserving the strongest card for Delight.
        with closing(TestClient(app)) as client:
            response = client.get("/api/recommendations")
            assert response.status_code == 200
            cards = response.json()["items"]
            # The two music cards need the diving card between them.
            expected = [f"BVhome{i}" for i in (0, 1, 2, 4, 3, 5)]
            assert [card["bvid"] for card in cards] == expected
            history = db.get_recommendations()
            assert [row["bvid"] for row in history] == expected[::-1]
            assert [card["id"] for card in cards] == [row["id"] for row in reversed(history)]
            preview = client.get("/api/recommendations/preview", params={"limit": 3})
            assert [card["bvid"] for card in preview.json()["items"]] == expected[:3]
            assert db.count_recommendations() == len(expected)
    finally:
        db.close()


def test_reshuffle_stays_ahead_of_the_previous_batch_and_feedback_tracks_its_id(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "reshuffle.db")
    db.initialize()
    try:
        _stock(db, "BVprior")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            first = client.get("/api/recommendations").json()["items"]
            assert len(first) == 6
            _stock(db, "BVfresh")
            response = client.post("/api/recommendations/reshuffle", json={})
            assert response.status_code == 200
            new = response.json()["items"]
            assert len(new) == 6
            # Reproduce two batches landing in the same second.
            db.conn.execute("UPDATE recommendations SET created_at = '2026-06-01 09:00:00'")
            db.conn.commit()
            db.update_recommendation_feedback(new[1]["id"], feedback_type="dislike")
            saved = db.get_recommendation_by_id(new[1]["id"])
            assert saved and saved["bvid"] == new[1]["bvid"]
            assert saved["feedback_type"] == "dislike"
            preview = client.get("/api/recommendations/preview", params={"limit": 20})
            remaining = [new[0], *new[2:], *first]
            assert [(x["bvid"], x["id"]) for x in preview.json()["items"]] == [
                (x["bvid"], x["id"]) for x in remaining
            ]
            assert db.count_recommendations() == 12
    finally:
        db.close()


def test_partial_commit_preserves_first_duplicate_and_ranked_id_mapping(tmp_path: Path) -> None:
    db = Database(tmp_path / "partial.db")
    db.initialize()
    try:
        _stock(db, "BVpartial")
        db.insert_recommendation("BVpartial1", confidence=0.95)
        items = [
            {"bvid": bvid, "confidence": 0.9, "expression": f"文案 {i}"}
            for i, bvid in enumerate(
                ["BVpartial2", "BVpartial1", "BVpartial2", "BVmissing", "BVpartial0", "BVpartial4"]
            )
        ]
        result = db.persist_pool_serve(items, [str(item["bvid"]) for item in items])
        assert result.skipped_bvids == ("BVpartial1", "BVmissing")
        assert result.committed_bvids == ("BVpartial2", "BVpartial0", "BVpartial4")
        rows = db.get_recommendations(limit=3, exclude_processed=True)
        assert tuple(row["bvid"] for row in rows) == result.committed_bvids
        assert tuple(row["id"] for row in rows) == result.recommendation_ids
        assert [row["expression"] for row in rows] == ["文案 0", "文案 4", "文案 5"]
        assert db.count_recommendations() == 4
        db.update_recommendation_feedback(result.recommendation_ids[0], feedback_type="like")
        assert [row["bvid"] for row in db.get_recommendations(limit=2, exclude_processed=True)] == [
            "BVpartial0",
            "BVpartial4",
        ]
    finally:
        db.close()


def test_batch_anchor_is_private_and_single_inserts_stay_newest_first(tmp_path: Path) -> None:
    with closing(Database(tmp_path / "history.db")) as db:
        db.initialize()
        _stock(db, "BVlegacy")
        ids = [db.insert_recommendation(f"BVlegacy{i}", confidence=0.9) for i in range(2)]
        batch = ["BVlegacy2", "BVlegacy3"]
        result = db.persist_pool_serve(
            [{"bvid": bvid, "confidence": 0.9} for bvid in batch],
            batch,
        )
        db.conn.execute("UPDATE recommendations SET created_at = '2026-06-01 09:00:00'")
        db.conn.commit()
        feed = db.get_recommendations(exclude_processed=True)
        assert [row["id"] for row in feed] == [*result.recommendation_ids, *reversed(ids)]
        by_id = db.get_recommendation_by_id(result.recommendation_ids[-1])
        by_item = db.get_recommendation_by_identity(bvid=batch[-1])
        assert by_id and by_id == by_item
        assert "serve_batch_start_id" not in by_id
        assert all("serve_batch_start_id" not in row for row in feed)


@pytest.mark.parametrize("limit", [-1, 0, 1, 2])
def test_home_reads_only_through_the_last_needed_eligible_row(tmp_path: Path, limit: int) -> None:
    with closing(Database(tmp_path / "page.db")) as db:
        db.initialize()
        _stock(db, "BVpage")
        for i in range(6):
            db.insert_recommendation(f"BVpage{i}", confidence=0.9)
        db.conn.execute(
            "UPDATE content_cache SET temporal_class='breaking', temporal_confidence=0.95,"
            " published_at='2000-01-01T00:00:00Z' WHERE bvid IN ('BVpage5','BVpage3')"
        )
        db.conn.commit()
        materialized: list[str] = []

        def observe(cursor: sqlite3.Cursor, values: tuple[object, ...]) -> sqlite3.Row:
            row = sqlite3.Row(cursor, values)
            if {"bvid", "confidence"}.issubset(row.keys()):
                materialized.append(row["bvid"])
            return row

        db.conn.row_factory = observe
        page = db.get_recommendations(limit=limit, exclude_processed=True)
        assert [row["bvid"] for row in page] == ["BVpage4", "BVpage2"][: max(0, limit)]
        assert materialized == ["BVpage5", "BVpage4", "BVpage3", "BVpage2"][: 2 * max(0, limit)]
