"""Serve historical databases without reinterpreting old feedback or missing platforms."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import SoulProfile
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


def _write_old_pool(path: Path, last_platform: str | None) -> None:
    """Reduced v0.1.0 tables plus optional v0.3.166 columns, before item_key existed."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE schema_version (version INTEGER PRIMARY KEY);
            INSERT INTO schema_version VALUES (2);
            CREATE TABLE content_cache (
                bvid TEXT PRIMARY KEY, title TEXT, up_name TEXT, up_mid INTEGER,
                duration INTEGER, tags TEXT, topic_key TEXT, topic_group TEXT, style_key TEXT,
                description TEXT, cover_url TEXT, view_count INTEGER, like_count INTEGER,
                relevance_score REAL, relevance_reason TEXT, pool_expression TEXT,
                pool_topic_label TEXT, candidate_tier TEXT DEFAULT 'primary',
                discovered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_scored_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                pool_status TEXT DEFAULT 'fresh', source TEXT, feedback_type TEXT
            );
            CREATE TABLE recommendations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, bvid TEXT NOT NULL, expression TEXT,
                topic TEXT, confidence REAL, presented INTEGER, feedback TEXT,
                feedback_type TEXT, feedback_note TEXT, created_at TIMESTAMP,
                presented_at TIMESTAMP, feedback_at TIMESTAMP
            );
            CREATE TABLE events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT, url TEXT,
                title TEXT, context TEXT, metadata TEXT, created_at TIMESTAMP
            );
            INSERT INTO events VALUES
              (1,'view','https://www.bilibili.com/video/BV1OLD000001','已看','{}','{}','2025-01-01');
            INSERT INTO recommendations VALUES
              (17,'BV1OLD000000','旧文案','旧主题',0.96,1,'dislike','dislike','避开',
               '2025-01-01','2025-01-02','2025-01-03');
            """
        )
        conn.executemany(
            """INSERT INTO content_cache
               (bvid,title,topic_group,style_key,pool_expression,pool_topic_label,
                relevance_score,source)
               VALUES (?, ?, ?, 'daily_wander', '文案', '主题', ?, 'search')""",
            [(f"BV1OLD{i:06d}", f"卡片{i}", f"分组{i}", 0.99 - i * 0.01) for i in range(5)],
        )
        conn.execute(
            """UPDATE content_cache SET pool_status='feedbacked', feedback_type='dislike'
               WHERE bvid='BV1OLD000000'"""
        )
        if last_platform is not None:
            conn.executescript(
                """
                ALTER TABLE content_cache ADD COLUMN source_platform TEXT DEFAULT 'bilibili';
                ALTER TABLE content_cache ADD COLUMN content_id TEXT DEFAULT '';
                CREATE TABLE favorites (bvid TEXT PRIMARY KEY, added_at TIMESTAMP, note TEXT);
                INSERT INTO favorites VALUES ('BV1OLD000001','2025-01-01','旧收藏');
                """
            )
            conn.execute(
                "UPDATE content_cache SET source_platform=?, source='' WHERE bvid='BV1OLD000004'",
                (last_platform,),
            )


@pytest.mark.parametrize(
    ("platform", "cap", "second"),
    [
        pytest.param(None, 5, "bilibili:BV1OLD000003", id="single-source-schema"),
        pytest.param("", 5, "bilibili:BV1OLD000003", id="empty-source"),
        pytest.param("zhihu", 0, "bilibili:BV1OLD000003", id="legacy-mixed-disabled"),
        pytest.param("zhihu", 5, "zhihu:BV1OLD000004", id="legacy-mixed-enabled"),
    ],
)
async def test_legacy_history_survives_serve_and_restart(
    tmp_path: Path, platform: str | None, cap: int, second: str
) -> None:
    path = tmp_path / "old.db"
    _write_old_pool(path, platform)
    with closing(Database(path)) as db:
        db.initialize()
        engine = RecommendationEngine(llm=Mock(), database=db, batch_platform_cap=cap)
        selected = await engine.serve(SoulProfile(), limit=2)
        assert [c.content.scoring_key for c in selected] == ["bilibili:BV1OLD000002", second]

    with closing(Database(path)) as reopened:
        reopened.initialize()
        feed = reopened.get_recommendations(exclude_processed=True)
        assert [row["item_key"] for row in feed] == ["bilibili:BV1OLD000002", second]
        assert "BV1OLD000001" in reopened.get_seen_bvids()
        if platform is not None:
            assert reopened.is_in_favorites("BV1OLD000001")
        history = reopened.get_recommendations()
        assert len(history) == 3
        assert {item["item_key"] for item in history} == {
            "bilibili:BV1OLD000000",
            "bilibili:BV1OLD000002",
            second,
        }
        previous = next(item for item in history if item["id"] == 17)
        assert previous["expression"] == "旧文案"
        assert previous["feedback_type"] == "dislike"
        assert previous["feedback_note"] == "避开"
        assert previous["feedback_at"] == "2025-01-03"
