"""The current date policy applies to actionable cards without rewriting history."""

from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
from openbiliclaw.storage.database import Database

pytestmark = pytest.mark.usefixtures("isolated_api_runtime")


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


def test_policy_change_between_snapshot_and_commit_does_not_consume_the_card(
    tmp_path: Path,
) -> None:
    with closing(Database(tmp_path / "commit.db")) as db:
        db.initialize()
        for bvid, platform in [("BVOLD", "bilibili"), ("OTHER", "zhihu")]:
            db.cache_content(
                bvid,
                title=bvid,
                source_platform=platform,
                source="search",
                published_at="2024-04-15T08:00:00Z",
                relevance_score=0.95,
                style_key="tutorial",
                topic_group="风景摄影",
                pool_topic_label="风景摄影",
                pool_expression="一起看风景",
                content_url="https://www.zhihu.com/question/1/answer/2" if bvid == "OTHER" else "",
            )
        snapshot = db.load_pool_serve_snapshot(limit=10)
        ids = [row["bvid"] for row in snapshot.candidate_rows]
        assert set(ids) == {"BVOLD", "OTHER"}
        db.set_publication_date_preference(_since_2026())
        items = [{"bvid": bvid, "confidence": 0.95} for bvid in ids]
        result = db.persist_pool_serve(items, ids)

        assert result.committed_bvids == ("OTHER",)
        assert result.skipped_bvids == ("BVOLD",)
        assert not result.temporally_stale_bvids
        assert db.count_recommendations() == 1
        db.set_publication_date_preference(None)
        assert [row["bvid"] for row in db.load_pool_serve_snapshot(limit=10).candidate_rows] == [
            "BVOLD"
        ]
        restored = db.persist_pool_serve(items, ids)
        assert restored.committed_bvids == ("BVOLD",)
        assert db.count_recommendations() == 2


def test_unread_and_notification_skip_strict_date_misses_before_picking_best(
    served_cards: Database,
) -> None:
    db = served_cards
    db.set_publication_date_preference(_since_2026())
    assert db.count_unread_recommendations() == 2
    candidate = db.get_notification_candidate()
    assert candidate is not None and candidate["bvid"] == "OTHER"
    db.mark_notification_sent("OTHER")
    assert db.get_notification_candidate(min_confidence=0.95) is None
    candidate = db.get_notification_candidate()
    assert candidate is not None and candidate["bvid"] == "BVWITHIN"
    db.set_publication_date_preference(_since_2026(weight=0.7))
    assert db.count_unread_recommendations() == 4
    candidate = db.get_notification_candidate()
    assert candidate is not None and candidate["bvid"] == "BVOLD"


@pytest.mark.parametrize("action", ["dislike", "dismiss", "like"])
def test_a_vote_before_the_presentation_receipt_stops_notifications(
    served_cards: Database, action: str
) -> None:
    db = served_cards
    db.set_publication_date_preference(_since_2026())
    first = db.get_notification_candidate()
    assert first is not None and first["bvid"] == "OTHER"
    db.update_recommendation_feedback(first["id"], feedback_type=action)

    candidate = db.get_notification_candidate()
    assert candidate is not None and candidate["bvid"] == "BVWITHIN"
    assert db.count_unread_recommendations() == 1
    assert db.count_recommendations() == 4


@pytest.mark.parametrize(("weight", "expected", "resolutions"), [(1.0, 2, 1), (0.7, 4, 0)])
def test_unread_resolves_date_window_at_most_once_per_scan(
    served_cards: Database, weight: float, expected: int, resolutions: int
) -> None:
    from openbiliclaw.recommendation import publication_preference as dates

    db = served_cards
    db.set_publication_date_preference(_since_2026(weight))
    with patch.object(
        dates, "resolve_publication_window", wraps=dates.resolve_publication_window
    ) as resolve:
        assert db.count_unread_recommendations() == expected
        assert resolve.call_count == resolutions
        db.set_publication_date_preference(None)
        assert db.count_unread_recommendations() == 4
        assert resolve.call_count == resolutions


def test_pending_and_alert_reuse_a_date_window_only_within_one_read(
    served_cards: Database,
) -> None:
    from openbiliclaw.recommendation import publication_preference as dates

    db = served_cards
    db.set_publication_date_preference(_since_2026())
    with patch.object(
        dates, "resolve_publication_window", wraps=dates.resolve_publication_window
    ) as resolve:
        assert len(db.get_recommendations(exclude_processed=True)) == 2
        assert resolve.call_count == 1
        db.set_publication_date_preference(
            PublicationDatePreference(preset="custom", start_date="2027-01-01", weight=1)
        )
        candidate = db.get_notification_candidate()
        assert candidate is not None and candidate["bvid"] == "OTHER"
        assert resolve.call_count == 2
