"""Keep the serving order across a database round trip to the home feed."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.recommendation.curator import PoolCurator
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
