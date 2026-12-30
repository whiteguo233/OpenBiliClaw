"""Re-rank previously returned lists with earlier feedback, offline.

Run `python -m scripts.benchmark_recommendation_history path/to/openbiliclaw.db`.
This measures positions within the observed lists only. Unopened cards have
unknown utility. The original candidate pool, embeddings, profile, scoring
inputs and actual impressions cannot be reconstructed from these tables.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from bisect import bisect_left
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.benchmark_recommendation_quality import _ModelCounter

from openbiliclaw.recommendation.curator import (
    PoolCurator,
    _sibling_keys,
    candidate_feedback_topics,
    normalize_amplification_key,
)
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.storage.database import Database


@dataclass
class Positions:
    """Count later actions anywhere, in first place and in the first three."""

    total: int = 0
    first: int = 0
    top3: int = 0

    def record(self, rank: int | None) -> None:
        """Count one action even when the new policy omitted that card."""
        self.total += 1
        if rank is None:
            return
        self.first += rank == 1
        self.top3 += rank <= 3


@dataclass
class HistoryReport:
    """Aggregate results only. Never write the ranking inputs or action log."""

    windows: int = 0
    inferred_windows: int = 0
    slots: int = 0
    distinct_groups: int = 0
    positive: Positions = field(default_factory=Positions)
    negative: Positions = field(default_factory=Positions)
    opened: Positions = field(default_factory=Positions)
    similar_to_disliked: Positions = field(default_factory=Positions)
    fresh_strong_top3: int = 0
    model_requests: int = 0
    unranked: int = 0


def _read(path: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("BEGIN")
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(recommendations)")}
        batch_column = "r.serve_batch_start_id" if "serve_batch_start_id" in columns else "NULL"
        cache_columns = {r["name"] for r in conn.execute("PRAGMA table_info(content_cache)")}
        keyword_column = "c.source_keyword_id" if "source_keyword_id" in cache_columns else "NULL"
        rows = [
            dict(r)
            for r in conn.execute(f"""
            SELECT r.id, r.item_key, {batch_column} AS batch_id,
                   r.feedback_type, unixepoch(r.feedback_at) AS action_at,
                   (r.bvid = c.bvid AND r.confidence = c.relevance_score
                    AND julianday(c.last_scored_at) <= julianday(r.created_at)
                    AND julianday(c.discovered_at) <= julianday(r.created_at)
                    AND COALESCE(r.feedback_type, '') != 'suppressed_low_score') AS valid,
                   unixepoch(r.created_at) AS ts, c.bvid, c.title, c.up_mid, c.up_name,
                   c.source, c.source_platform, c.content_id, c.content_type, c.author_name,
                   {keyword_column} AS source_keyword_id,
                   c.topic_key, c.topic_group, c.franchise_key, c.style_key, c.candidate_tier,
                   c.published_at, c.discovered_at, c.last_scored_at, c.relevance_score,
                   c.tags, c.temporal_class, c.temporal_confidence,
                   julianday(c.temporal_evaluated_at) <= julianday(r.created_at) AS dated
            FROM recommendations r
            LEFT JOIN content_cache c ON c.item_key = r.item_key AND c.item_key != ''
            ORDER BY ts, r.id
        """)
        ]
        # Match the serving reader's source/lease/timestamp checks. Older
        # snapshots can lack the keyword ledger. Never migrate them or
        # infer missing subjects from the current profile or a later search.
        try:
            rows = Database._with_search_topics_on(conn, rows.copy())
        except sqlite3.OperationalError as exc:
            if not str(exc).startswith(("no such table:", "no such column:")):
                raise
        events = conn.execute("""
            WITH clicks AS (
              SELECT unixepoch(created_at) AS ts,
                     CASE WHEN json_valid(metadata) THEN metadata END AS meta
              FROM events WHERE event_type = 'click'
            )
            SELECT ts, json_extract(meta,'$.recommendation_id'), json_extract(meta,'$.bvid')
            FROM clicks WHERE json_type(meta,'$.recommendation_id') = 'integer'
        """)
        by_id = {r["id"]: r for r in rows}
        for ts, rid, bvid in events:
            r = by_id.get(rid)
            if r and ts and r["ts"] and bvid and bvid == r["bvid"] and 0 < ts - r["ts"] <= 86400:
                r["opened"] = True
    return rows


def _earlier(
    rows: list[dict[str, Any]], timestamp: str, ts: int, targets: set[str]
) -> list[dict[str, object]]:
    """Take the previous 30 signals or last vote per item, as in PoolCurator."""
    before = bisect_left(rows, ts, key=lambda r: r[timestamp])
    out: list[dict[str, object]] = []
    fields: tuple[str, ...] = ("topic_key", "topic_group", "source")
    votes = timestamp == "action_at"
    if votes:
        fields += (
            "up_mid",
            "up_name",
            "author_name",
            "source_platform",
            "franchise_key",
            "title",
            "feedback_type",
        )
    seen = targets.copy()
    for i in range(before - 1, -1, -1):
        r = rows[i]
        if r["item_key"] in seen:
            continue
        if votes:
            seen.add(r["item_key"])
        out.append({name: r[name] for name in fields})
        if len(out) == 30:
            break
    return out


def replay_history(path: Path) -> HistoryReport:
    """Read one snapshot without migrations, profile access or model requests."""
    rows = _read(path)
    report = HistoryReport()
    llm = _ModelCounter()
    # No initialize(). An accidental extra read must fail, never access live state.
    db = Database(":memory:")
    curator = PoolCurator(db)
    engine = RecommendationEngine(llm=llm, database=db, curator=curator)
    signals = [r for r in rows if r["valid"] and r["ts"]]
    votes = sorted(
        (
            r
            for r in signals
            if (r["action_at"] or 0) > r["ts"] and r["feedback_type"] in ("like", "save", "dislike")
        ),
        key=lambda r: (r["action_at"], r["id"]),
    )
    anchors = {r["batch_id"] for r in rows if r["batch_id"] is not None}
    groups: dict[tuple[bool, int], list[dict[str, Any]]] = {}
    for r in rows:
        if not r["dated"]:
            del r["temporal_class"], r["temporal_confidence"]
        anchor = r["batch_id"]
        if anchor is None and r["id"] in anchors:
            anchor = r["id"]
        key = (True, r["ts"]) if anchor is None else (False, anchor)
        groups.setdefault(key, []).append(r)

    for (inferred, key_id), batch in groups.items():
        ts = batch[0]["ts"]
        if not inferred and batch[0]["id"] != key_id:
            continue
        if not ts or not 3 <= len(batch) <= 10:
            continue
        if not all(r["valid"] and r["ts"] == ts for r in batch):
            continue
        targets = {r["item_key"] for r in batch}
        if len(targets) != len(batch):
            continue
        recent = _earlier(signals, "ts", ts, targets)
        feedback = _earlier(votes, "action_at", ts, targets)
        ctx = replace(
            curator.build_context_from_rows(recent, feedback), now=datetime.fromtimestamp(ts, UTC)
        )
        items = engine._rows_to_discovered(
            [
                {k: v for k, v in r.items() if k not in ("feedback_type", "action_at", "opened")}
                for r in batch
            ]
        )
        if len({item.scoring_key for item in items}) != len(items):
            continue
        ranked = engine._select_diversified_batch(
            items,
            limit=len(items),
            score_override=curator.score_candidates(items, ctx),
            recent_feedback=feedback,
        )
        report.windows += 1
        report.inferred_windows += inferred
        report.slots += len(items)
        report.distinct_groups += len({x.topic_group for x in ranked[:3] if x.topic_group})
        positions = {item.scoring_key: i for i, item in enumerate(ranked, 1)}
        dislikes = {
            k for r in feedback if r["feedback_type"] == "dislike" for k in _sibling_keys(r)
        }
        seen = {
            normalize_amplification_key(t)
            for t in (*ctx.recent_topic_keys, *ctx.recent_topic_groups)
        }
        # Hold #385's five-point margin fixed across ranker revisions.
        best = max(x.relevance_score for x in items)
        for row, item in zip(batch, items, strict=True):
            # A hard topic cap can leave an observed card out of the replay.
            # Keep its later actions in the denominator without inventing a rank.
            rank = positions.get(item.scoring_key)
            report.unranked += rank is None
            if _sibling_keys(row) & dislikes:
                report.similar_to_disliked.record(rank)
            topics = candidate_feedback_topics(item)
            if rank is not None and rank <= 3 and topics and topics.isdisjoint(seen):
                adjustment = curator._feedback_adjustment(item, ctx.feedback)
                if adjustment > 0 or (
                    adjustment == 0 and best - item.relevance_score <= 0.05 + 1e-9
                ):
                    report.fresh_strong_top3 += 1
            if row.get("opened"):
                report.opened.record(rank)
            if (row["action_at"] or 0) <= ts:
                continue
            if row["feedback_type"] in ("like", "save"):
                report.positive.record(rank)
            elif row["feedback_type"] == "dislike":
                report.negative.record(rank)
    report.model_requests = llm.calls
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    print(json.dumps(asdict(replay_history(parser.parse_args().database)), indent=2))
