"""The current date policy applies to actionable cards without rewriting history."""

from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
from openbiliclaw.storage.database import Database


@pytest.fixture
def served_cards(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "served.db")
    db.initialize()
    try:
        for bvid, published, score, platform in [
            ("BVWITHIN", "2026-04-15T08:00:00Z", 0.90, "bilibili"),
            ("OTHER", "2024-04-15T08:00:00Z", 0.91, "zhihu"),
            ("BVMISSING", "", 0.97, "bilibili"),
            ("BVOLD", "2024-04-15T08:00:00Z", 0.99, "bilibili"),
        ]:
            db.cache_content(
                bvid,
                title=bvid,
                source="search",
                source_platform=platform,
                published_at=published,
                relevance_score=score,
            )
            db.insert_recommendation(bvid, confidence=score, presented=0, expression="值得一看")
        yield db
    finally:
        db.close()


def _since_2026(weight: float = 1.0) -> PublicationDatePreference:
    return PublicationDatePreference(preset="custom", start_date="2026-01-01", weight=weight)


def test_strict_window_filters_pending_before_limit_and_keeps_history(
    served_cards: Database,
) -> None:
    db = served_cards
    db.set_publication_date_preference(_since_2026())

    pending = db.get_recommendations(limit=2, exclude_processed=True)
    assert [row["bvid"] for row in pending] == ["OTHER", "BVWITHIN"]
    history = ["BVOLD", "BVMISSING", "OTHER", "BVWITHIN"]
    assert [row["bvid"] for row in db.get_recommendations()] == history

    db.set_publication_date_preference(_since_2026(weight=0.7))
    assert [row["bvid"] for row in db.get_recommendations(exclude_processed=True)] == history


def test_home_and_preview_apply_date_changes_inside_snapshot_ttl(
    served_cards: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openbiliclaw.api.app._RECOMMENDATION_SNAPSHOT_TTL_SECONDS", 60.0)
    db = served_cards
    soul = SimpleNamespace(is_profile_ready=lambda: True)
    with closing(TestClient(create_app(database=db, soul_engine=soul))) as client:

        def page(path: str = "") -> list[str]:
            response = client.get("/api/recommendations" + path)
            assert response.status_code == 200, response.text
            return [item["bvid"] for item in response.json()["items"]]

        all_ids = ["BVOLD", "BVMISSING", "OTHER", "BVWITHIN"]
        assert page() == all_ids
        db.set_publication_date_preference(_since_2026())
        assert page("/preview") == ["OTHER", "BVWITHIN"]
        assert page() == ["OTHER", "BVWITHIN"]
        db.set_publication_date_preference(None)
        assert page() == all_ids
        assert db.count_recommendations() == len(all_ids)


def test_home_rolls_the_seven_day_window_at_local_midnight(
    served_cards: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = served_cards
    published = datetime.fromisoformat("2026-04-15T08:00:00Z").astimezone()
    local_time = (published + timedelta(days=6)).replace(hour=23, minute=59, second=59)

    class WallClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return local_time.astimezone(tz)

    monkeypatch.setattr("openbiliclaw.api.app._RECOMMENDATION_SNAPSHOT_TTL_SECONDS", 60.0)
    monkeypatch.setattr("openbiliclaw.storage.database.datetime", WallClock)
    soul = SimpleNamespace(is_profile_ready=lambda: True)
    with closing(TestClient(create_app(database=db, soul_engine=soul))) as client:
        db.set_publication_date_preference(PublicationDatePreference("last_7_days", weight=1))

        def page() -> list[str]:
            return [item["bvid"] for item in client.get("/api/recommendations").json()["items"]]

        assert page() == ["OTHER", "BVWITHIN"]
        local_time += timedelta(seconds=1)
        assert page() == ["OTHER"]
        assert db.count_recommendations() == 4


def test_pending_legacy_platform_uses_original_strategy(served_cards: Database) -> None:
    db = served_cards
    db.conn.execute(
        """UPDATE content_cache SET source_platform = '', source_id = '',
           source = CASE bvid WHEN 'OTHER' THEN 'zhihu_search' ELSE 'search' END"""
    )
    db.conn.commit()
    db.set_publication_date_preference(_since_2026())

    rows = db.get_recommendations(exclude_processed=True)
    assert [row["bvid"] for row in rows] == ["OTHER", "BVWITHIN"]
