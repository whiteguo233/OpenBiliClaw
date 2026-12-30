"""Offline recommendation replays must never consult or change the live profile."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from typing import TYPE_CHECKING

from scripts.benchmark_recommendation_history import replay_history

from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


def _stock(path: Path, count: int = 4) -> None:
    with closing(Database(path)) as db:
        db.initialize()
        for i in range(1, count + 1):
            key = f"bilibili:BVsensitive{i}"
            bvid = f"BVsensitive{i}"
            score = 1 - 0.09 * i
            db.conn.execute(
                """INSERT INTO content_cache
                    (item_key,bvid,title,topic_key,topic_group,relevance_score,
                     source,discovered_at,last_scored_at)
                   VALUES (?,?,?,?,?,?,'search','2025-12-01','2025-12-02')""",
                (key, bvid, f"private title {i}", f"fine{i}", f"group{i}", score),
            )
            db.conn.execute(
                """INSERT INTO recommendations (item_key,bvid,confidence,created_at)
                   VALUES (?,?,?,'2026-01-01')""",
                (key, bvid, score),
            )
        db.conn.commit()


def test_only_aggregate_results_include_later_actions_but_never_rank_with_them(
    tmp_path: Path,
) -> None:
    path = tmp_path / "history?local#.db"
    _stock(path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """UPDATE recommendations
               SET feedback_type=CASE id WHEN 1 THEN 'dislike' WHEN 4 THEN 'save' END,
                   feedback_at='2026-01-02'"""
        )
        for value in [
            "invalid",
            json.dumps({"recommendation_id": 2, "bvid": "BVsensitive3"}),
            json.dumps({"recommendation_id": 3, "bvid": "BVsensitive3"}),
            json.dumps({"recommendation_id": 3, "bvid": "BVsensitive3"}),
        ]:
            conn.execute(
                """INSERT INTO events (event_type,metadata,created_at)
                   VALUES ('click',?,'2026-01-01 10:00')""",
                (value,),
            )
        conn.commit()
    before = path.read_bytes()
    report = replay_history(path)
    assert (report.windows, report.inferred_windows, report.slots) == (1, 1, 4)
    assert report.negative.total == report.negative.first == report.negative.top3 == 1
    assert report.positive.total == 1
    assert report.positive.top3 == 0
    assert report.opened.total == report.opened.top3 == 1
    assert report.opened.first == 0
    assert report.distinct_groups == 3
    assert report.model_requests == 0
    assert "sensitive" not in json.dumps(asdict(report))
    assert "private" not in json.dumps(asdict(report))
    assert path.read_bytes() == before


def test_separate_same_second_batches_and_exclude_partial_lists(tmp_path: Path) -> None:
    path = tmp_path / "groups.db"
    _stock(path, 8)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """UPDATE recommendations
               SET serve_batch_start_id = CASE
                 WHEN id BETWEEN 2 AND 4 THEN 1 WHEN id BETWEEN 6 AND 8 THEN 5 END"""
        )
        conn.commit()
        result = replay_history(path)
        assert (result.windows, result.inferred_windows, result.slots) == (2, 0, 8)
        conn.execute("UPDATE recommendations SET feedback_type='suppressed_low_score' WHERE id=3")
        conn.commit()
        result = replay_history(path)
        assert (result.windows, result.inferred_windows, result.slots) == (1, 0, 4)
        conn.execute(
            "UPDATE content_cache SET last_scored_at='2026-01-03' WHERE bvid='BVsensitive6'"
        )
        conn.commit()
        assert replay_history(path).windows == 0


def test_later_actions_on_cards_omitted_by_topic_caps_stay_in_the_denominator(
    tmp_path: Path,
) -> None:
    path = tmp_path / "omitted.db"
    _stock(path, 5)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE content_cache SET topic_group='same topic'")
        conn.execute(
            """UPDATE recommendations SET feedback_type='save',feedback_at='2026-01-02'
               WHERE id=5"""
        )
        conn.commit()
    report = replay_history(path)
    assert (report.windows, report.slots) == (1, 5)
    assert report.unranked == 1
    assert report.positive.total == 1
    assert report.positive.first == report.positive.top3 == 0
    assert report.distinct_groups == 1
    assert report.model_requests == 0


def test_replay_recovers_search_topics_only_with_matching_earlier_admission_evidence(
    tmp_path: Path,
) -> None:
    from openbiliclaw.discovery.candidate_pool import DiscoveryCandidateWrite

    path = tmp_path / "keywords.db"
    _stock(path, 5)
    with closing(Database(path)) as db:
        db.initialize()
        db.insert_pending_keywords("bilibili", ["风景摄影"], "dig")
        kid = db.conn.execute("SELECT id FROM discovery_keywords").fetchone()[0]
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"bilibili:BVsensitive{i}",
                    source_platform="bilibili",
                    source_strategy="search",
                    bvid=f"BVsensitive{i}",
                    content_id=f"BVsensitive{i}",
                    source_keyword_id=kid,
                    title="旧记录",
                )
                for i in (1, 5)
            ]
        )
        db.conn.execute(
            """UPDATE discovery_keywords SET created_at='2025-11-20',used_at='2025-11-21'"""
        )
        db.conn.execute(
            """UPDATE discovery_candidates SET status='cached',created_at='2025-11-22'"""
        )
        db.conn.execute(
            """UPDATE content_cache SET topic_key='',source_keyword_id=?
               WHERE bvid IN ('BVsensitive1','BVsensitive5')""",
            (kid,),
        )
        db.conn.execute(
            """UPDATE recommendations SET created_at='2025-12-04',feedback_type='dislike',
               feedback_at='2025-12-05' WHERE id=5"""
        )
        db.conn.commit()

    before = path.read_bytes()
    report = replay_history(path)
    assert report.similar_to_disliked.total == 1
    assert "风景摄影" not in json.dumps(asdict(report), ensure_ascii=False)
    assert path.read_bytes() == before
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("UPDATE discovery_keywords SET used_at='2026-03-01'")
        conn.commit()
    assert replay_history(path).similar_to_disliked.total == 0
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("ALTER TABLE discovery_keywords RENAME TO old_keywords")
        conn.commit()
    old = replay_history(path)
    assert old.windows == 1
    assert old.similar_to_disliked.total == 0


def test_creator_feedback_only_changes_lists_after_the_action(tmp_path: Path) -> None:
    path = tmp_path / "time.db"
    _stock(path, 5)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "UPDATE content_cache SET up_mid=315 WHERE bvid IN ('BVsensitive1','BVsensitive5')"
        )
        conn.execute(
            """UPDATE recommendations SET created_at='2025-12-04',feedback_type='dislike',
               feedback_at='2026-01-01 00:00:01' WHERE id=5"""
        )
        conn.execute(
            """UPDATE recommendations SET feedback_type='like',
               feedback_at='2026-02-04' WHERE id=1"""
        )
        conn.commit()
        before = replay_history(path)
        assert before.positive.first == 1
        conn.execute("UPDATE recommendations SET feedback_at='2025-12-31' WHERE id=5")
        conn.commit()
    after = replay_history(path)
    assert after.positive.top3 == 0
    assert before.similar_to_disliked.total == 0
    assert after.similar_to_disliked.total == 1
    assert after.similar_to_disliked.top3 == 0
    assert (before.fresh_strong_top3, after.fresh_strong_top3) == (1, 0)


def test_undated_and_later_review_cannot_add_freshness_bonus(tmp_path: Path) -> None:
    path = tmp_path / "temporal.db"
    _stock(path)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """UPDATE content_cache SET temporal_class='breaking',
               temporal_confidence=1, published_at='2025-12-31T23:50:00Z'
               WHERE bvid='BVsensitive2'"""
        )
        conn.execute(
            "UPDATE recommendations SET feedback_type='save',feedback_at='2026-01-02' WHERE id=2"
        )
        conn.commit()
        assert replay_history(path).positive.first == 0
        conn.execute("UPDATE content_cache SET temporal_evaluated_at='2026-01-01 00:00:00.50'")
        conn.commit()
        assert replay_history(path).positive.first == 0
        conn.execute("UPDATE content_cache SET temporal_evaluated_at='2025-12-31 23:59:59'")
        conn.commit()
        assert replay_history(path).positive.first == 1
