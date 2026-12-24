"""Comprehensive regression tests for Audit 26 storage / saved_sync / eval fixes.

Covers P0-7, P0-8, P0-9, P0-10, P0-14 and all associated P1 stability fixes.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import sqlite3
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.discovery.candidate_pool import DiscoveryCandidateWrite
from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.discovery.inspiration import AxisRow
from openbiliclaw.eval.discovery_evaluator import (
    _score_diversity,
    _score_filter_precision,
    _score_novelty,
)
from openbiliclaw.eval.discovery_optimizer import create_discovery_optimizer
from openbiliclaw.eval.evaluator import (
    FIELD_TO_PARAM,
    EvalReport,
    FieldScore,
    ProfileEvaluator,
    _score_interest_tree,
)
from openbiliclaw.eval.loop import OptimizationConfig, OptimizationLoop
from openbiliclaw.eval.optimizer import ContinuousParam, ParamChange, PromptOptimizer
from openbiliclaw.eval.run_logger import setup_logging
from openbiliclaw.saved_sync.adapters.bilibili import BilibiliNativeSaveAdapter
from openbiliclaw.saved_sync.adapters.extension import build_extension_native_save_adapters
from openbiliclaw.saved_sync.extension_broker import (
    ExtensionNativeSaveBroker,
    ExtensionNativeSaveResultIn,
)
from openbiliclaw.saved_sync.identity import is_native_save_local_only
from openbiliclaw.saved_sync.models import (
    NativeSaveAction,
    NativeSaveCapability,
    NativeSaveResult,
    NativeSaveRoute,
    SavedItemInput,
)
from openbiliclaw.saved_sync.router import NativeSaveRouter
from openbiliclaw.saved_sync.service import SavedSyncService
from openbiliclaw.soul.profile import OnionProfile
from openbiliclaw.sources.x_client import XRateLimitError
from openbiliclaw.storage.database import Database
from openbiliclaw.storage.maintenance import (
    check_database_integrity,
    create_database_backup,
    list_database_holders,
    repair_database,
    rotate_database_backups,
)
from openbiliclaw.storage.metadata_repair import repair_metadata
from openbiliclaw.storage.x_health import XSourceHealthStore

if TYPE_CHECKING:
    from pathlib import Path


# ---------------------------------------------------------------------------
# P0-7: _ensure_fresh_read() rollback & write_tx() multi-step atomicity
# ---------------------------------------------------------------------------


def test_p0_7_ensure_fresh_read_rolls_back_uncommitted_write(tmp_path: Path) -> None:
    db = Database(tmp_path / "p0_7_rollback.db")
    db.initialize()
    db.replace_user_visual_clusters(
        [{"polarity": "pos", "centroid": [1.0, 2.0], "member_count": 3}]
    )
    assert len(db.get_user_visual_clusters()) == 1

    # Simulate a leaked uncommitted DELETE on self.conn.
    db.conn.execute("DELETE FROM user_visual_clusters")
    assert db.conn.in_transaction is True

    # Calling _ensure_fresh_read() must rollback, never silently commit!
    db._ensure_fresh_read()
    assert db.conn.in_transaction is False
    assert len(db.get_user_visual_clusters()) == 1
    db.close()


def test_p0_7_replace_user_visual_clusters_rolls_back_on_error(tmp_path: Path) -> None:
    db = Database(tmp_path / "p0_7_clusters.db")
    db.initialize()
    db.replace_user_visual_clusters(
        [{"polarity": "pos", "centroid": [0.5, 0.5], "member_count": 2}]
    )

    with pytest.raises(ValueError):
        db.replace_user_visual_clusters(
            [
                {"polarity": "pos", "centroid": [1.0, 2.0], "member_count": 1},
                {"polarity": "neg", "centroid": ["not-a-float"], "member_count": 1},
            ]
        )

    # Subsequent reads must still see the original cluster intact.
    db._ensure_fresh_read()
    clusters = db.get_user_visual_clusters()
    assert len(clusters) == 1
    assert clusters[0]["polarity"] == "pos"
    assert clusters[0]["centroid"] == [0.5, 0.5]
    db.close()


def test_p0_7_write_tx_atomic_helpers_commit_and_rollback(tmp_path: Path) -> None:
    db = Database(tmp_path / "p0_7_write_tx.db")
    db.initialize()
    db.cache_content("BV1WTX", title="tx test", source="search")

    assert db.mark_items_seen("bilibili", ["BV1WTX"]) == 1
    db.mark_keyframes_fetched("BV1WTX", keyframe_count=4, embedding_fingerprint="fp1")
    db.update_danmaku_text("BV1WTX", danmaku_text="弹幕摘要", embedding_fingerprint="fp1")
    db.update_danmaku_embedding_provenance(
        "BV1WTX", embedding_fingerprint="fp2", embedding_dimension=128
    )

    now = datetime.now(UTC)
    db.upsert_inspiration_axes(
        [
            AxisRow(
                axis_id="axis:test:1",
                interest_label="科技",
                interest_id="tech",
                axis_label="芯片工艺",
                axis_kind="topic",
                example_terms=("光刻机",),
                evidence_refs=(),
                source="interest",
                time_sensitive=False,
                freshness_ttl_days=30,
                yield_score=0.5,
                admissions=0,
                use_count=0,
                status="active",
                created_at=now.isoformat(),
                last_used_at="",
                last_refreshed_at=now.isoformat(),
            )
        ]
    )
    yield_summary = db.backfill_inspiration_axis_yield(now=now)
    lifecycle_summary = db.apply_inspiration_axis_lifecycle(now=now)
    assert yield_summary["axes"] == 1
    assert lifecycle_summary["purged"] == 0

    with pytest.raises(RuntimeError), db.write_tx() as conn:
        conn.execute("DELETE FROM seen_items")
        raise RuntimeError("boom")
    assert "BV1WTX" in db.get_seen_bvids()
    db.close()


# ---------------------------------------------------------------------------
# P0-8: Online WAL backup, atomic repair, cross-platform holders, ro check
# ---------------------------------------------------------------------------


def test_p0_8_online_backup_captures_live_wal_and_ro_check_does_not_create_file(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does-not-exist.db"
    missing_report = check_database_integrity(missing)
    assert missing_report.healthy is False
    assert not missing.exists()

    db_path = tmp_path / "live-wal.db"
    writer = sqlite3.connect(db_path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    writer.execute("INSERT INTO notes VALUES (1, 'committed-in-wal')")
    writer.commit()
    try:
        backup = create_database_backup(
            db_path,
            tmp_path / "backups",
            timestamp="20260401-120000",
        )
    finally:
        writer.close()

    assert backup.wal_backup is None
    assert check_database_integrity(backup.db_backup).healthy is True
    verify = sqlite3.connect(backup.db_backup)
    try:
        assert verify.execute("SELECT body FROM notes").fetchall() == [("committed-in-wal",)]
    finally:
        verify.close()


def test_p0_8_repair_database_atomic_replace_cleans_wal_and_shm_and_handles_oserror(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "openbiliclaw.db"
    db_path.write_text("corrupt", encoding="utf-8")
    wal_path = tmp_path / "openbiliclaw.db-wal"
    shm_path = tmp_path / "openbiliclaw.db-shm"
    wal_path.write_text("stale-wal", encoding="utf-8")
    shm_path.write_text("stale-shm", encoding="utf-8")

    repaired = repair_database(
        db_path,
        backup_dir=tmp_path / "backups",
        holders=[],
        integrity_error="database disk image is malformed",
        recovered_sql=(
            "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);"
            "INSERT INTO items VALUES (1, 'ok');"
        ),
    )
    assert repaired.status == "repaired"
    assert repaired.repaired_db == db_path
    assert not wal_path.exists()
    assert not shm_path.exists()
    assert check_database_integrity(db_path).healthy is True

    # Simulate OSError during os.replace: original DB remains intact and status="failed".
    db2 = tmp_path / "oserror.db"
    db2.write_text("corrupt2", encoding="utf-8")
    import os as _os

    real_replace = _os.replace

    def fail_on_target(src: object, dst: object) -> None:
        if str(dst) == str(db2):
            raise OSError("disk full")
        real_replace(src, dst)  # type: ignore[arg-type]

    monkeypatch.setattr(_os, "replace", fail_on_target)
    failed = repair_database(
        db2,
        backup_dir=tmp_path / "backups2",
        holders=[],
        integrity_error="malformed",
        recovered_sql="CREATE TABLE t (x INT);",
    )
    assert failed.status == "failed"
    assert db2.read_text(encoding="utf-8") == "corrupt2"


def test_p0_8_list_holders_falls_back_to_exclusive_lock_when_lsof_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess as _subprocess

    db_path = tmp_path / "held.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (x INT)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()

    def missing_lsof(*args: object, **kwargs: object) -> object:
        raise FileNotFoundError("lsof not installed")

    monkeypatch.setattr(_subprocess, "run", missing_lsof)
    try:
        holders_while_open = list_database_holders(db_path)
        assert holders_while_open, "Expected exclusive-lock fallback to detect open WAL holder"
    finally:
        conn.close()

    assert list_database_holders(db_path) == []


def test_p0_8_rotate_backups_handles_hyphens_same_day_burst_and_now(tmp_path: Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    names = [
        "my-custom-app-20260301-010000.db",
        "my-custom-app-20260308-010000.db",
        "my-custom-app-20260309-010000.db",
        "my-custom-app-20260310-010000.db",
        "my-custom-app-20260310-020000.db",
        "my-custom-app-20260310-030000.db",
        "my-custom-app-20260320-010000.db",  # future relative to now=2026-03-15
    ]
    for name in names:
        (backup_dir / name).write_text("db", encoding="utf-8")

    rotate_database_backups(
        backup_dir,
        keep_daily=2,
        keep_weekly=1,
        now=datetime(2026, 3, 15, 0, 0, 0, tzinfo=UTC),
    )
    kept = sorted(p.name for p in backup_dir.glob("*.db"))
    # Keeps future (03-20), 2 daily days (03-10 latest + 03-09), and 1 weekly (03-08).
    # Same-day older backups on 03-10 (01:00, 02:00) do not evict 03-09 or 03-08.
    assert "my-custom-app-20260320-010000.db" in kept
    assert "my-custom-app-20260310-030000.db" in kept
    assert "my-custom-app-20260309-010000.db" in kept
    assert "my-custom-app-20260308-010000.db" in kept
    assert "my-custom-app-20260310-010000.db" not in kept
    assert "my-custom-app-20260301-010000.db" not in kept


# ---------------------------------------------------------------------------
# P0-9: Database.initialize() concurrency safety & schema_version gating
# ---------------------------------------------------------------------------


def test_p0_9_initialize_skips_drop_index_and_legacy_style_updates_when_current(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "p0_9.db"
    first = Database(db_path)
    first.initialize()
    first.close()

    # Second initialize on current schema_version must NOT DROP uq_discovery_keywords_inflight
    # and must NOT run _normalize_legacy_style_keys full-table UPDATEs.
    traced_sql: list[str] = []
    second = Database(db_path)
    orig_new_conn = second._new_connection

    def traced_new_connection(*, enforce_foreign_keys: bool) -> sqlite3.Connection:
        conn = orig_new_conn(enforce_foreign_keys=enforce_foreign_keys)
        conn.set_trace_callback(traced_sql.append)
        return conn

    second._new_connection = traced_new_connection  # type: ignore[method-assign]
    second.initialize()
    second.close()

    lowered = [stmt.lower() for stmt in traced_sql]
    assert not any(
        "drop index" in stmt and "uq_discovery_keywords_inflight" in stmt for stmt in lowered
    )
    assert not any("update content_cache set style_key" in stmt for stmt in lowered)


def test_p0_9_concurrent_initialize_is_serialized(tmp_path: Path) -> None:
    db_path = tmp_path / "p0_9_concurrent.db"
    barrier = threading.Barrier(6)

    def init_once(_: int) -> bool:
        barrier.wait()
        db = Database(db_path)
        db.initialize()
        db.close()
        return True

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(init_once, range(6)))
    assert all(results)


# ---------------------------------------------------------------------------
# P0-10: Database.conn dead-thread connection reclamation & close() safety
# ---------------------------------------------------------------------------


def test_p0_10_reclaims_dead_thread_connections_and_closes_safely(tmp_path: Path) -> None:
    db = Database(tmp_path / "p0_10.db")
    db.initialize()

    def worker() -> None:
        db.conn.execute("SELECT 1").fetchone()

    for _ in range(8):
        t = threading.Thread(target=worker)
        t.start()
        t.join()

    # Accessing db.conn on main thread reaps exited worker connections.
    _ = db.conn
    assert len(db._connections_by_thread) == 1
    db.close()
    assert db._connections_by_thread == {}


# ---------------------------------------------------------------------------
# P0-14 & P1: saved_sync timeout, cancellation, serial, hard deadline, claim lost
# ---------------------------------------------------------------------------


async def test_p0_14_extension_adapter_declares_timeout_ge_425s(tmp_path: Path) -> None:
    db = Database(tmp_path / "p0_14_timeout.db")
    db.initialize()
    broker = ExtensionNativeSaveBroker(db, wake_platform=AsyncMock())
    adapters = build_extension_native_save_adapters(broker)
    service = SavedSyncService(db, NativeSaveRouter(adapters))

    assert broker.timeout_seconds >= 425.0
    assert adapters[0].timeout_seconds >= 425.0
    assert service._effective_adapter_timeout(adapters[0]) >= 425.0
    db.close()


async def test_p0_14_shared_pending_job_cancel_does_not_abort_second_waiter(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "p0_14_shared.db")
    db.initialize()
    broker = ExtensionNativeSaveBroker(
        db,
        wake_platform=AsyncMock(),
        dispatch_deadline_seconds=2.0,
        execution_deadline_seconds=2.0,
        poll_interval_seconds=0.005,
    )
    item = SavedItemInput("reddit", "t3_shared1", "https://www.reddit.com/comments/shared1/")
    route = NativeSaveRoute("favorite", "favorite", "Reddit Saved")

    waiter_a = asyncio.create_task(broker.save(item, route))
    waiter_b = asyncio.create_task(broker.save(item, route))
    await asyncio.sleep(0.02)

    # Cancel waiter A while waiter B is still active on the reused pending job.
    waiter_a.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter_a

    claimed = broker.claim_next("reddit")
    assert claimed is not None
    assert broker.submit_result(
        "reddit", ExtensionNativeSaveResultIn(claimed.job_id, item.item_key, "synced")
    )
    result_b = await asyncio.wait_for(waiter_b, timeout=1.0)
    assert result_b.status == "synced"
    db.close()


async def test_p0_14_detached_preserves_platform_serial_and_honors_hard_deadline(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "p0_14_detached.db")
    db.initialize()
    calls: list[str] = []

    class WedgedAdapter:
        capability = NativeSaveCapability("bilibili", True, True, True)

        def target_label(self, action: NativeSaveAction) -> str:
            return "B站 OpenBiliClaw 收藏夹"

        async def save(self, item: SavedItemInput, route: NativeSaveRoute) -> NativeSaveResult:
            calls.append(item.item_key)
            while True:
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    # First cancel suppressed; loop simulates a hung adapter.
                    await asyncio.sleep(10)

    service = SavedSyncService(
        db,
        NativeSaveRouter([WedgedAdapter()]),
        claim_heartbeat_interval_seconds=0.01,
        adapter_timeout_seconds=0.02,
        detached_hard_deadline_seconds=0.06,
    )
    first = SavedItemInput("bilibili", "BV1SERIAL1")
    second = SavedItemInput("bilibili", "BV1SERIAL2")
    service.save_local("favorite", first)
    service.save_local("favorite", second)
    task = service.create_sync_task("favorite", [first.item_key, second.item_key], "manual_batch")

    await service.run_sync_task(task.task_id)
    # Single-platform serial semantics: item 2 must NOT have been started concurrently!
    assert calls == [first.item_key]

    # Wait for detached watchdog hard deadline to fire and persist timeout failure.
    for _ in range(100):
        if not service._detached_attempts:
            break
        await asyncio.sleep(0.01)
    assert service._detached_attempts == set()
    final = service.get_sync_task(task.task_id)
    first_state = next(i for i in final.items if i.item_key == first.item_key)
    assert first_state.status == "failed"
    assert first_state.error_code == "adapter_timeout"
    db.close()


async def test_p1_claim_lost_aborts_single_item_without_breaking_other_platforms(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = Database(tmp_path / "p1_claim_lost.db")
    db.initialize()
    bili_gate = asyncio.Event()
    reddit_done = asyncio.Event()

    class SlowBiliAdapter:
        capability = NativeSaveCapability("bilibili", True, True, True)

        def target_label(self, action: NativeSaveAction) -> str:
            return "B站 OpenBiliClaw 收藏夹"

        async def save(self, item: SavedItemInput, route: NativeSaveRoute) -> NativeSaveResult:
            await bili_gate.wait()
            return NativeSaveResult(
                item.item_key, "synced", route.resolved_action, route.resolved_target
            )

    class OkRedditAdapter:
        capability = NativeSaveCapability("reddit", True, False, False)

        def target_label(self, action: NativeSaveAction) -> str:
            return "Reddit Saved"

        async def save(self, item: SavedItemInput, route: NativeSaveRoute) -> NativeSaveResult:
            await asyncio.sleep(0.05)
            reddit_done.set()
            return NativeSaveResult(
                item.item_key, "synced", route.resolved_action, route.resolved_target
            )

    service = SavedSyncService(
        db,
        NativeSaveRouter([SlowBiliAdapter(), OkRedditAdapter()]),
        claim_heartbeat_interval_seconds=0.01,
    )
    bili_item = SavedItemInput("bilibili", "BV1LOSTCLAIM")
    reddit_item = SavedItemInput(
        "reddit", "t3_survivor", "https://www.reddit.com/comments/survivor/"
    )
    service.save_local("favorite", bili_item)
    service.save_local("favorite", reddit_item)
    task = service.create_sync_task(
        "favorite", [bili_item.item_key, reddit_item.item_key], "manual_batch"
    )

    real_hb = db.heartbeat_native_save_claim

    def lose_bili_claim(list_kind: str, item_key: str, task_id: str, execution_id: str) -> bool:
        if item_key == bili_item.item_key:
            return False
        return real_hb(list_kind, item_key, task_id, execution_id)

    monkeypatch.setattr(db, "heartbeat_native_save_claim", lose_bili_claim)
    result = await asyncio.wait_for(service.run_sync_task(task.task_id), timeout=2.0)
    assert reddit_done.is_set()
    reddit_res = next(i for i in result.items if i.item_key == reddit_item.item_key)
    assert reddit_res.status == "synced"
    db.close()


async def test_p1_local_only_platforms_and_bilibili_empty_content_id(tmp_path: Path) -> None:
    for platform in ("bangumi", "linuxdo", "v2ex", "web", "github", "weibo", "instagram"):
        assert is_native_save_local_only(platform) is True

    db = Database(tmp_path / "p1_local_only.db")
    db.initialize()
    service = SavedSyncService(db, NativeSaveRouter())
    res = service.save_local("favorite", SavedItemInput("bangumi", "12345"))
    assert res.sync_status == "unsupported"
    with pytest.raises(ValueError, match="local-only"):
        service.create_sync_task("favorite", [res.item_key], "manual_single")
    db.close()

    # Empty content_id protection in BilibiliNativeSaveAdapter
    client = AsyncMock()
    adapter = BilibiliNativeSaveAdapter(client)
    route = NativeSaveRoute("watch_later", "watch_later", "B站稍后再看")

    url_only = SavedItemInput("bilibili", "", "https://www.bilibili.com/video/BV1xx411c7mD")
    ok_res = await adapter.save(url_only, route)
    assert ok_res.status == "synced"
    client.add_video_to_watch_later.assert_awaited_once_with("BV1xx411c7mD")

    client.reset_mock()
    no_bvid = SavedItemInput("bilibili", "", "https://www.bilibili.com/read/cv12345")
    fail_res = await adapter.save(no_bvid, route)
    assert fail_res.status == "failed"
    assert fail_res.error_code == "missing_content_id"
    client.add_video_to_watch_later.assert_not_awaited()


# ---------------------------------------------------------------------------
# P1: storage/ isolation, UTC queries, rating preservation, x_health, metadata_repair, IN chunking
# ---------------------------------------------------------------------------


def test_p1_storage_seen_cache_isolation_utc_rating_and_in_chunking(tmp_path: Path) -> None:
    db = Database(tmp_path / "p1_storage.db")
    db.initialize()

    # 1. _isolated_database() has an independent _seen_state_cache
    isolated = db._isolated_database(busy_timeout_ms=1000)
    try:
        assert isolated._seen_state_cache is not db._seen_state_cache
        assert isolated._seen_state_lock is not db._seen_state_lock
    finally:
        isolated.close()

    # Cross-process mark_items_seen (last_event_id=0) busts cache via row_count
    assert db.get_seen_bvids() == set()
    db2 = Database(tmp_path / "p1_storage.db")
    db2.initialize()
    db2.mark_items_seen("bilibili", ["BV1XPROC"])
    db2.close()
    assert "BV1XPROC" in db.get_seen_bvids()

    # 2. Rating fields preserved on rediscovery with default 0
    db.cache_content(
        "BV1RATE",
        title="Rated",
        source="search",
        rating_score=9.2,
        rating_count=1500,
        source_rank=3,
    )
    db.cache_content("BV1RATE", title="Rated rediscovered", source="search")
    row = db.conn.execute(
        "SELECT rating_score, rating_count, source_rank FROM content_cache WHERE bvid = 'BV1RATE'"
    ).fetchone()
    assert row["rating_score"] == 9.2
    assert row["rating_count"] == 1500
    assert row["source_rank"] == 3

    cand = DiscoveryCandidateWrite(
        candidate_key="bangumi:999",
        source_platform="bangumi",
        source_strategy="bangumi",
        content_id="999",
        title="Anime",
        rating_score=8.9,
        rating_count=3200,
        source_rank=5,
    )
    db.enqueue_discovery_candidates([cand])
    redisc = DiscoveryCandidateWrite(
        candidate_key="bangumi:999",
        source_platform="bangumi",
        source_strategy="bangumi",
        content_id="999",
        title="Anime",
    )
    db.enqueue_discovery_candidates([redisc])
    crow = db.conn.execute(
        "SELECT rating_score, rating_count, source_rank FROM discovery_candidates "
        "WHERE candidate_key = 'bangumi:999'"
    ).fetchone()
    assert crow["rating_score"] == 8.9
    assert crow["rating_count"] == 3200
    assert crow["source_rank"] == 5

    # 3. UTC queries (no 'localtime' skew on UTC CURRENT_TIMESTAMP)
    db.insert_llm_usage(
        provider="openai",
        model="gpt-4o-mini",
        prompt_tokens=10,
        completion_tokens=5,
        estimated_cost_cny=0.01,
        caller="test",
    )
    assert db.query_llm_usage_total(days=1)["calls"] == 1
    assert len(db.query_llm_usage_by_provider(days=1)) == 1
    assert len(db.query_llm_usage_by_caller(days=1)) == 1
    assert len(db.query_llm_usage_by_day(days=1)) == 1

    # 4. Large IN (...) chunking (>1000 parameters)
    many_keys = [f"web:item-{i}" for i in range(1200)]
    assert db.web_seen_item_keys("recipe-1", many_keys) == set()
    assert db.list_native_sync_eligible("favorite", many_keys) == []

    # 5. discard_native_sync_task cascades to native_save_task_items (FK ON)
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", "BV1FKCASCADE"))
    db.create_native_sync_task_snapshot(
        "favorite", ["bilibili:BV1FKCASCADE"], "task-fk-1", "manual"
    )
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM native_save_task_items WHERE task_id = 'task-fk-1'"
        ).fetchone()[0]
        == 1
    )
    assert db.discard_native_sync_task("task-fk-1") is True
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM native_save_task_items WHERE task_id = 'task-fk-1'"
        ).fetchone()[0]
        == 0
    )
    db.close()


def test_p1_x_health_ignores_non_x_errors_and_rolls_back(tmp_path: Path) -> None:
    db = Database(tmp_path / "p1_x_health.db")
    db.initialize()
    store = XSourceHealthStore(db, feed_pause_after=1)

    # Non-XClientError must NOT increment failures or pause For-You.
    assert store.record_error(RuntimeError("local bug"), strategy="feed") == "ok"
    health = store.get()
    assert health["state"] == "ok"
    assert health["consecutive_failures"] == 0
    assert health["feed_paused"] is False

    # Genuine XClientError still records and pauses For-You.
    assert store.record_error(XRateLimitError("429"), strategy="feed") == "rate_limited"
    assert store.get()["feed_paused"] is True
    db.close()


def test_p1_metadata_repair_recomputes_temporal_fields_on_published_at_repair(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "p1_meta.db"
    db = Database(db_path)
    db.initialize()
    db.cache_content(
        "x:tweet1",
        source_platform="twitter",
        content_id="tweet1",
        title="breaking news",
        source="x",
        published_at="",
        temporal_class="breaking",
        temporal_confidence=0.95,
        temporal_reason="时效新闻",
    )
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="twitter:tweet1",
                source_platform="twitter",
                source_strategy="x",
                content_id="tweet1",
                bvid="x:tweet1",
                title="breaking news",
                published_at="2025-01-01T00:00:00Z",
            )
        ]
    )
    db.close()

    report = repair_metadata(db_path, apply=True, backup=tmp_path / "meta-backup.db")
    assert report["applied_fields"] >= 1
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT published_at, temporal_next_review_at, temporal_validity_mode "
            "FROM content_cache WHERE bvid = 'x:tweet1'"
        ).fetchone()
        assert row["published_at"] == "2025-01-01T00:00:00Z"
        assert row["temporal_next_review_at"] != ""
        assert row["temporal_validity_mode"] == "freshness_only"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# P1: eval/ fixes (loop, optimizer, evaluator, discovery_evaluator, run_logger)
# ---------------------------------------------------------------------------


def test_p1_optimizer_continuous_accessor_boundary_rollback_and_fuzzy_prompt(
    tmp_path: Path,
) -> None:
    target_rel = "src/openbiliclaw/soul/preference_analyzer.py"
    target_file = tmp_path / target_rel
    target_file.parent.mkdir(parents=True, exist_ok=True)
    original_src = (
        "OTHER_WEIGHT = 0.95\n"
        "decay_factor_per_week = 0.9\n"
        'PROMPT = """line one   \nline two""" + " KEEP_ME"\n'
    )
    target_file.write_text(original_src, encoding="utf-8")

    param = ContinuousParam(
        name="interest_decay_factor",
        file_path=target_rel,
        accessor="decay_factor_per_week",
        current=0.9,
        min_val=0.7,
        max_val=0.99,
        step=0.03,
    )
    opt = PromptOptimizer(
        llm=object(),
        use_agent_sdk=False,
        project_root=tmp_path,
        continuous_params=[param],
        modifiable_files=[target_rel],
    )
    change = opt._perturb_continuous(param, direction="improve")
    assert change is not None
    assert param.current == pytest.approx(0.93)
    assert opt.apply([change]) == 1

    updated_src = target_file.read_text(encoding="utf-8")
    # 0.95 must NOT be corrupted into 0.935!
    assert "OTHER_WEIGHT = 0.95" in updated_src
    assert "decay_factor_per_week = 0.93" in updated_src

    # rollback() must restore BOTH file content AND param.current!
    opt.rollback()
    assert param.current == pytest.approx(0.9)
    assert target_file.read_text(encoding="utf-8") == original_src

    # Fuzzy whitespace prompt replacement must NOT truncate ' + " KEEP_ME"' on the matched line!
    prompt_change = ParamChange(
        param_name="p",
        change_type="prompt",
        old_value='"""line one\nline two"""',
        new_value='"""line one updated\nline two"""',
        file_path=target_rel,
    )
    assert opt.apply([prompt_change]) == 1
    assert '+ " KEEP_ME"' in target_file.read_text(encoding="utf-8")


async def test_p1_discovery_optimizer_keeps_empty_continuous_and_uses_discovery_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.eval.agents as agents_mod

    called = False

    async def fake_discovery_agent(eval_data: dict[str, Any], root: Path) -> dict[str, Any]:
        nonlocal called
        called = True
        return {"changes": []}

    monkeypatch.setattr(agents_mod, "run_discovery_optimizer_agent", fake_discovery_agent)
    opt = create_discovery_optimizer(project_root=tmp_path, use_agent_sdk=True)
    assert opt._continuous == []
    await opt.exploit([FieldScore(layer="search", field="diversity", score=0.3)])
    assert called is True


async def test_p1_optimization_loop_baseline_applied_gate_test_gate_and_reload(
    tmp_path: Path,
) -> None:
    # Create a dynamic module on sys.path to verify importlib.reload is invoked.
    mod_file = tmp_path / "src" / "openbiliclaw_dummy_mod.py"
    mod_file.parent.mkdir(parents=True, exist_ok=True)
    mod_file.write_text("VALUE = 1\n", encoding="utf-8")
    sys.path.insert(0, str(tmp_path / "src"))
    try:
        mod = importlib.import_module("openbiliclaw_dummy_mod")
        assert mod.VALUE == 1

        class FakePersonaGen:
            async def generate_batch(self, n: int) -> list[OnionProfile]:
                return [OnionProfile() for _ in range(n)]

        class FakeEventSim:
            async def simulate(self, persona: OnionProfile, *, event_count: int) -> list[Any]:
                return []

        class FakePipeline:
            async def ingest_batch(self, signals: Any) -> None:
                pass

            async def flush(self) -> None:
                pass

            def _load_profile(self) -> OnionProfile:
                return OnionProfile()

        class FakeEval:
            async def evaluate(self, expected: OnionProfile, predicted: OnionProfile) -> EvalReport:
                # Score reads reloaded module value!
                score = 0.5 if mod.VALUE == 1 else 0.9
                return EvalReport(overall_score=score, worst_fields=[])

        class FakeOptimizer:
            _project_root = tmp_path
            committed = False
            rolled_back = False
            validated = False

            async def exploit(self, worst: Any) -> list[ParamChange]:
                return [
                    ParamChange(
                        param_name="dummy",
                        change_type="prompt",
                        old_value="VALUE = 1",
                        new_value="VALUE = 2",
                        file_path="src/openbiliclaw_dummy_mod.py",
                    )
                ]

            async def explore(self) -> list[ParamChange]:
                return await self.exploit([])

            def apply(self, changes: list[ParamChange]) -> int:
                mod_file.write_text("VALUE = 2\n", encoding="utf-8")
                return 1

            def validate_with_tests(self) -> tuple[bool, str]:
                self.validated = True
                return True, "ok"

            def commit(self) -> None:
                self.committed = True

            def rollback(self) -> None:
                self.rolled_back = True
                mod_file.write_text("VALUE = 1\n", encoding="utf-8")

        fake_opt = FakeOptimizer()
        loop = OptimizationLoop(
            config=OptimizationConfig(
                batch_size=3,
                max_epochs=1,
                validation_split=1,
                exploration_rate=0.0,
                score_target=0.95,
            ),
            evaluator=cast("ProfileEvaluator", FakeEval()),
            persona_generator=cast("Any", FakePersonaGen()),
            event_simulator=cast("Any", FakeEventSim()),
            optimizer=cast("PromptOptimizer", fake_opt),
            pipeline_factory=FakePipeline,
            data_dir=tmp_path / "data",
        )
        result = await loop.run()
        assert fake_opt.validated is True
        assert fake_opt.committed is True
        assert mod.VALUE == 2
        assert result.best_score == pytest.approx(0.9)
    finally:
        sys.path.remove(str(tmp_path / "src"))
        sys.modules.pop("openbiliclaw_dummy_mod", None)


async def test_p1_evaluator_and_discovery_evaluator_and_run_logger(tmp_path: Path) -> None:
    # 1. Zero-match interest tree scores 0.0 (not 0.60)
    score, _ = _score_interest_tree(
        [{"domain": "科技", "weight": 0.9, "specifics": [{"name": "AI"}]}],
        [{"domain": "美食", "weight": 0.9, "specifics": [{"name": "川菜"}]}],
    )
    assert score == 0.0

    # 2. evaluate_with_human preserves 0.0 and normalizes by participating layer weights
    evaluator = ProfileEvaluator()
    report = await evaluator.evaluate_with_human(
        OnionProfile(),
        {"core.mbti.type": {"score": 0.0, "actual": "INTP", "note": "wrong"}},
    )
    assert report.overall_score == 0.0
    assert report.worst_fields[0].score == 0.0
    assert "portrait.personality_portrait" in FIELD_TO_PARAM

    # 3. _score_diversity does not give 1.0 for 20 items across only 2 topics
    two_topic_items = [
        DiscoveredContent(bvid=f"BV{i}", title="t", topic_key="A" if i < 10 else "B")
        for i in range(20)
    ]
    assert _score_diversity(two_topic_items) < 0.3

    # 4. _score_novelty does not count empty topic_key as novel
    empty_topic_items = [DiscoveredContent(bvid="BV1", title="t", topic_key="")]
    fake_persona = types.SimpleNamespace(
        preferences=types.SimpleNamespace(interests=[types.SimpleNamespace(name="科技")])
    )
    assert _score_novelty(empty_topic_items, fake_persona) == 0.0

    # 5. _score_filter_precision counts filtered-out positives as FN
    passed_items = [DiscoveredContent(bvid="BV1", title="t", relevance_score=0.9)]
    gt = {"BV1": 0.9, "BV2": 0.9, "BV3": 0.1}
    f1 = _score_filter_precision(passed_items, gt)
    # tp=1, fp=0, fn=1 -> precision=1.0, recall=0.5, f1=2/3
    assert f1 == pytest.approx(2 / 3, rel=1e-3)

    # 6. setup_logging closes removed FileHandlers
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    try:
        log1 = tmp_path / "run1.log"
        log2 = tmp_path / "run2.log"
        setup_logging(log_file=log1)
        fh1 = next(h for h in root.handlers if isinstance(h, logging.FileHandler))
        assert fh1.stream is not None
        setup_logging(log_file=log2)
        assert fh1.stream is None
    finally:
        for h in root.handlers[:]:
            root.removeHandler(h)
            h.close()
        for h in saved_handlers:
            root.addHandler(h)


def test_review2_scoped_continuous_accessor_skips_comments_and_handles_int_literals(
    tmp_path: Path,
) -> None:
    target_rel = "src/openbiliclaw/soul/engine.py"
    target_file = tmp_path / target_rel
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text(
        "# Doc comment: confidence >= 0.8 (vs 0.75) and occurrences >= 2\n"
        "def other_func(confidence: float = 0.8) -> bool:\n"
        "    return confidence >= 0.8\n\n"
        "def _candidate_ready_for_learning(confidence: float, occurrences: int) -> bool:\n"
        "    return confidence >= 0.8 and occurrences >= 2\n",
        encoding="utf-8",
    )
    conf_param = ContinuousParam(
        name="candidate_confidence_threshold",
        file_path=target_rel,
        accessor="_candidate_ready_for_learning.confidence",
        current=0.8,
        min_val=0.5,
        max_val=0.95,
        step=0.05,
    )
    occ_param = ContinuousParam(
        name="candidate_occurrence_threshold",
        file_path=target_rel,
        accessor="_candidate_ready_for_learning.occurrences",
        current=2.0,
        min_val=1.0,
        max_val=5.0,
        step=1.0,
    )
    opt = PromptOptimizer(
        llm=object(),
        use_agent_sdk=False,
        project_root=tmp_path,
        continuous_params=[conf_param, occ_param],
        modifiable_files=[target_rel],
    )
    c1 = opt._perturb_continuous(conf_param, direction="improve")
    c2 = opt._perturb_continuous(occ_param, direction="improve")
    assert c1 is not None and c2 is not None
    assert opt.apply([c1, c2]) == 2

    updated = target_file.read_text(encoding="utf-8")
    # Comment and other_func must remain untouched.
    assert "# Doc comment: confidence >= 0.8 (vs 0.75) and occurrences >= 2" in updated
    assert (
        "def other_func(confidence: float = 0.8) -> bool:\n    return confidence >= 0.8" in updated
    )
    # Target function updated cleanly, preserving integer literal style `3`.
    assert "return confidence >= 0.85 and occurrences >= 3" in updated


async def test_review2_optimization_loop_rolls_back_on_module_reload_error(
    tmp_path: Path,
) -> None:
    mod_file = tmp_path / "src" / "openbiliclaw_reload_fail_mod.py"
    mod_file.parent.mkdir(parents=True, exist_ok=True)
    mod_file.write_text("VALUE = 1\n", encoding="utf-8")
    sys.path.insert(0, str(tmp_path / "src"))
    try:
        importlib.import_module("openbiliclaw_reload_fail_mod")

        class FakePersonaGen:
            async def generate_batch(self, n: int) -> list[OnionProfile]:
                return [OnionProfile() for _ in range(n)]

        class FakeEventSim:
            async def simulate(self, persona: OnionProfile, *, event_count: int) -> list[Any]:
                return []

        class FakePipeline:
            async def ingest_batch(self, signals: Any) -> None:
                pass

            async def flush(self) -> None:
                pass

            def _load_profile(self) -> OnionProfile:
                return OnionProfile()

        class FakeEval:
            async def evaluate(self, expected: OnionProfile, predicted: OnionProfile) -> EvalReport:
                return EvalReport(overall_score=0.5, worst_fields=[])

        class FailingReloadOptimizer:
            _project_root = tmp_path
            committed = False
            rolled_back = False

            async def exploit(self, worst: Any) -> list[ParamChange]:
                return [
                    ParamChange(
                        param_name="broken",
                        change_type="prompt",
                        old_value="VALUE = 1",
                        new_value="raise RuntimeError('import boom')",
                        file_path="src/openbiliclaw_reload_fail_mod.py",
                    )
                ]

            async def explore(self) -> list[ParamChange]:
                return await self.exploit([])

            def apply(self, changes: list[ParamChange]) -> int:
                # Valid syntax (passes py_compile), fails at importlib.reload().
                mod_file.write_text("raise RuntimeError('import boom')\n", encoding="utf-8")
                return 1

            def validate_with_tests(self) -> tuple[bool, str]:
                return True, "ok"

            def commit(self) -> None:
                self.committed = True

            def rollback(self) -> None:
                self.rolled_back = True
                mod_file.write_text("VALUE = 1\n", encoding="utf-8")

        fake_opt = FailingReloadOptimizer()
        loop = OptimizationLoop(
            config=OptimizationConfig(
                batch_size=3,
                max_epochs=1,
                validation_split=1,
                exploration_rate=0.0,
            ),
            evaluator=cast("ProfileEvaluator", FakeEval()),
            persona_generator=cast("Any", FakePersonaGen()),
            event_simulator=cast("Any", FakeEventSim()),
            optimizer=cast("PromptOptimizer", fake_opt),
            pipeline_factory=FakePipeline,
            data_dir=tmp_path / "data",
        )
        result = await loop.run()
        assert fake_opt.rolled_back is True
        assert fake_opt.committed is False
        assert result.history[0].accepted is False
        assert mod_file.read_text(encoding="utf-8") == "VALUE = 1\n"
    finally:
        sys.path.remove(str(tmp_path / "src"))
        sys.modules.pop("openbiliclaw_reload_fail_mod", None)


def test_review2_owner_thread_gc_reuse_replaces_primary_and_fast_identity_init_skips_write_lock(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "review2_db.db"
    db = Database(db_path)
    db.initialize()
    old_primary = db._conn
    assert old_primary is not None

    # Simulate a GC'd owner Thread whose thread_id was reused by the current thread.
    owner_tid = db._connection_owner_thread_id
    assert owner_tid is not None
    db._connection_threads[owner_tid] = cast("Any", lambda: None)

    new_conn = db.conn
    assert new_conn is not old_primary
    assert db._conn is new_conn
    db.close()

    # Subsequent _ensure_content_identity_columns() on a clean DB should NOT take BEGIN IMMEDIATE.
    db2 = Database(db_path)
    db2.initialize()
    traced: list[str] = []
    db2.conn.set_trace_callback(traced.append)
    db2._ensure_content_identity_columns()
    db2.conn.set_trace_callback(None)
    db2.close()
    assert not any("begin immediate" in s.lower() for s in traced)
