"""Bilibili extension-search task queue.

This queue is intentionally separate from ``xhs_tasks`` / ``dy_tasks`` even
though the state machine is the same. A Bilibili search task is a fallback for
when the backend WBI search API is cooling down; the browser extension executes
the real rendered search page and posts video metadata back here.
"""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from openbiliclaw.sources._schema_once import ensure_schema_once
from openbiliclaw.sources.task_result_protocol import (
    mutate_unstaged_result,
    stage_terminal_result,
    staged_terminal_status,
)

if TYPE_CHECKING:
    from openbiliclaw.storage.database import Database

logger = logging.getLogger(__name__)
_RECENT_TASK_STATUSES = ("pending", "in_progress", "completed", "failed")


def bili_search_video_key(video: dict[str, Any]) -> str:
    """Return the stable identity key for one Bilibili search result."""

    for key in ("bvid", "content_id", "url", "content_url", "title"):
        value = str(video.get(key, "") or "").strip()
        if value:
            return value
    return ""


def _merge_bili_result_payload(
    current: dict[str, Any],
    *,
    videos: list[dict[str, Any]] | None = None,
    debug: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    merged_videos: list[dict[str, Any]] = []
    seen: set[str] = set()
    for video in current.get("videos") or []:
        if not isinstance(video, dict):
            continue
        key = bili_search_video_key(video)
        if not key or key in seen:
            continue
        seen.add(key)
        merged_videos.append(video)

    added: list[dict[str, Any]] = []
    for video in videos or []:
        if not isinstance(video, dict):
            continue
        key = bili_search_video_key(video)
        if not key or key in seen:
            continue
        seen.add(key)
        merged_videos.append(video)
        added.append(video)

    merged: dict[str, Any] = {}
    if merged_videos:
        merged["videos"] = merged_videos

    if isinstance(current.get("debug"), dict) or isinstance(debug, dict):
        merged_debug: dict[str, Any] = {}
        if isinstance(current.get("debug"), dict):
            merged_debug.update(current["debug"])
        if isinstance(debug, dict):
            merged_debug.update(debug)
        merged["debug"] = merged_debug

    return merged, added


class BiliTaskQueue:
    """Manages the ``bili_tasks`` table."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._ensure_table()

    def _ensure_table(self) -> None:
        def migrate(conn: Any) -> None:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(bili_tasks)")}
            if "claim_token" not in columns:
                try:
                    conn.execute("ALTER TABLE bili_tasks ADD COLUMN claim_token TEXT")
                except sqlite3.OperationalError:
                    # Another runtime process may have migrated between PRAGMA
                    # and ALTER; only swallow a confirmed concurrent success.
                    if "claim_token" not in {
                        row[1] for row in conn.execute("PRAGMA table_info(bili_tasks)")
                    }:
                        raise

        ensure_schema_once(
            self._db,
            "bili_tasks",
            (
                """
                CREATE TABLE IF NOT EXISTS bili_tasks (
                    id           TEXT PRIMARY KEY,
                    type         TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    status       TEXT NOT NULL DEFAULT 'pending',
                    result_json  TEXT,
                    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    claimed_at   TIMESTAMP,
                    completed_at TIMESTAMP,
                    claim_token TEXT
                )
                """,
                """
                CREATE INDEX IF NOT EXISTS idx_bili_tasks_status
                    ON bili_tasks (status, created_at)
                """,
            ),
            post_init=migrate,
        )

    def enqueue(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        daily_budget: int = 100,
    ) -> bool:
        """Enqueue a task if today's budget for this type allows it."""

        return self.enqueue_with_id(task_type, payload, daily_budget=daily_budget) is not None

    def enqueue_with_id(
        self,
        task_type: str,
        payload: dict[str, Any],
        *,
        daily_budget: int = 100,
    ) -> str | None:
        """Enqueue a task and return its id, or ``None`` when budget is exhausted."""

        today = datetime.now(UTC).strftime("%Y-%m-%d")
        if daily_budget > 0:
            count_today = self._db.conn.execute(
                "SELECT COUNT(*) FROM bili_tasks WHERE type = ? AND created_at >= ?",
                (task_type, today),
            ).fetchone()[0]
        else:
            count_today = 0

        if daily_budget > 0 and count_today >= daily_budget:
            logger.info(
                "bili task budget exhausted: type=%s, count=%d, budget=%d",
                task_type,
                count_today,
                daily_budget,
            )
            return None

        task_id = str(uuid.uuid4())
        self._db.conn.execute(
            "INSERT INTO bili_tasks (id, type, payload_json) VALUES (?, ?, ?)",
            (task_id, task_type, json.dumps(payload, ensure_ascii=False)),
        )
        self._db.conn.commit()
        return task_id

    def next_pending(self) -> dict[str, Any] | None:
        """Claim and return the oldest runnable task, or ``None``."""

        stale_before = (datetime.now(UTC) - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        conn = self._db.open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM bili_tasks
                WHERE status = 'pending'
                   OR (status = 'in_progress' AND
                       (claim_token IS NULL OR claimed_at IS NULL OR claimed_at <= ?))
                ORDER BY created_at ASC
                LIMIT 1
                """,
                (stale_before,),
            ).fetchone()
            if row is None:
                conn.commit()
                return None
            task_id = str(row["id"])
            conn.execute(
                "UPDATE bili_tasks SET status = 'in_progress', claimed_at = CURRENT_TIMESTAMP, "
                "claim_token = ? WHERE id = ?",
                (secrets.token_urlsafe(24), task_id),
            )
            claimed = conn.execute("SELECT * FROM bili_tasks WHERE id = ?", (task_id,)).fetchone()
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()
        return dict(claimed) if claimed is not None else None

    def find_recent_task(
        self,
        task_type: str,
        *,
        recent_hours: float,
        statuses: tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        """Return a recent task of this type for idempotent enqueue paths."""

        if recent_hours <= 0:
            return None
        selected_statuses = statuses or _RECENT_TASK_STATUSES
        if not selected_statuses:
            return None
        placeholders = ",".join("?" for _ in selected_statuses)
        cutoff = (datetime.now(UTC) - timedelta(hours=recent_hours)).strftime("%Y-%m-%d %H:%M:%S")
        row = self._db.conn.execute(
            f"""
            SELECT *
            FROM bili_tasks
            WHERE type = ?
              AND created_at >= ?
              AND status IN ({placeholders})
            ORDER BY
              CASE
                WHEN status IN ('pending', 'in_progress') THEN 0
                WHEN status = 'completed' THEN 1
                ELSE 2
              END,
              created_at DESC
            LIMIT 1
            """,
            (task_type, cutoff, *selected_statuses),
        ).fetchone()
        return dict(row) if row is not None else None

    def get(self, task_id: str) -> dict[str, Any] | None:
        """Return a task by id, or ``None``."""

        row = self._db.conn.execute(
            "SELECT * FROM bili_tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def callback_id(task: dict[str, Any]) -> str:
        """Expose the lease as an opaque ID, compatible with older extensions."""
        return f"{task['id']}~{task['claim_token']}"

    def stage_callback(
        self,
        task_id: str,
        claim_token: str,
        *,
        status: str,
        videos: list[dict[str, Any]],
        debug: dict[str, Any] | None,
        error: str,
    ) -> dict[str, Any]:
        """Persist canonical partial data or a final receipt before projection."""

        def merge(current: dict[str, Any]) -> dict[str, Any]:
            merged, _ = _merge_bili_result_payload(current, videos=videos, debug=debug)
            if status == "failed":
                merged["error"] = error
            return merged

        if status == "partial":
            _changed, canonical = mutate_unstaged_result(
                self._db,
                table="bili_tasks",
                task_id=task_id,
                mutate=merge,
                expected_claim_token=claim_token,
            )
            return canonical
        return stage_terminal_result(
            self._db,
            table="bili_tasks",
            task_id=task_id,
            terminal_status=status,
            merge=merge,
            expected_claim_token=claim_token,
        )

    def release_projection_retry(self, task_id: str, claim_token: str) -> None:
        """Allow the next poll to recover a durable receipt without waiting for lease expiry."""
        conn = self._db.open_connection()
        try:
            conn.execute(
                "UPDATE bili_tasks SET claimed_at=NULL WHERE id=? AND claim_token=? "
                "AND status='in_progress'",
                (task_id, claim_token),
            )
            conn.commit()
        finally:
            conn.close()

    def complete_projected_callback(self, task_id: str, claim_token: str) -> bool:
        """Settle the keyword and task atomically after durable candidate projection."""
        conn = self._db.open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, result_json, payload_json, claim_token FROM bili_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
            if row is None or not secrets.compare_digest(
                str(row["claim_token"] or ""), claim_token
            ):
                raise PermissionError("task_claim_conflict")
            if row["status"] in {"completed", "failed"}:
                conn.commit()
                return False
            status = staged_terminal_status(row["result_json"])
            if not status:
                conn.commit()
                return False
            keyword_id = source_keyword_id_from_bili_task(row["payload_json"])
            if keyword_id is not None:
                if status == "ok":
                    conn.execute(
                        "UPDATE discovery_keywords SET status='used',used_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND status IN ('claimed','executing')",
                        (keyword_id,),
                    )
                else:
                    conn.execute(
                        "UPDATE discovery_keywords SET status='failed',attempts=attempts+1 "
                        "WHERE id=? AND status IN ('claimed','executing')",
                        (keyword_id,),
                    )
            conn.execute(
                "UPDATE bili_tasks SET status=?,completed_at=CURRENT_TIMESTAMP WHERE id=?",
                ("failed" if status == "failed" else "completed", task_id),
            )
            conn.commit()
            return True
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def merge_result(
        self,
        task_id: str,
        *,
        videos: list[dict[str, Any]] | None = None,
        debug: dict[str, Any] | None = None,
        complete: bool = False,
    ) -> list[dict[str, Any]]:
        """Merge a partial/final result and optionally mark the task complete."""

        conn = self._db.open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, result_json FROM bili_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None:
                conn.commit()
                return []
            if str(row["status"] or "").strip() in {"completed", "failed"}:
                conn.commit()
                return []
            current: dict[str, Any] = {}
            if row["result_json"]:
                try:
                    parsed = json.loads(str(row["result_json"]))
                    if isinstance(parsed, dict):
                        current = parsed
                except json.JSONDecodeError:
                    current = {}

            merged, added = _merge_bili_result_payload(current, videos=videos, debug=debug)
            result = json.dumps(merged, ensure_ascii=False)
            if complete:
                conn.execute(
                    "UPDATE bili_tasks SET status = 'completed', result_json = ?, "
                    "completed_at = CURRENT_TIMESTAMP WHERE id = ? "
                    "AND status NOT IN ('completed', 'failed')",
                    (result, task_id),
                )
            else:
                conn.execute(
                    "UPDATE bili_tasks SET result_json = ? WHERE id = ? "
                    "AND status NOT IN ('completed', 'failed')",
                    (result, task_id),
                )
            conn.commit()
            return added
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def fail(
        self,
        task_id: str,
        *,
        error: str = "",
        debug: dict[str, Any] | None = None,
    ) -> bool:
        """Mark a non-terminal task as failed while preserving prior partial data."""

        conn = self._db.open_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, result_json FROM bili_tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if row is None or str(row["status"] or "").strip() in {"completed", "failed"}:
                conn.commit()
                return False
            current: dict[str, Any] = {}
            if row["result_json"]:
                try:
                    parsed = json.loads(str(row["result_json"]))
                    if isinstance(parsed, dict):
                        current = parsed
                except json.JSONDecodeError:
                    current = {}
            merged, _ = _merge_bili_result_payload(current, debug=debug)
            merged["error"] = error
            cursor = conn.execute(
                "UPDATE bili_tasks SET status = 'failed', result_json = ?, "
                "completed_at = CURRENT_TIMESTAMP WHERE id = ? "
                "AND status NOT IN ('completed', 'failed')",
                (json.dumps(merged, ensure_ascii=False), task_id),
            )
            conn.commit()
            return int(cursor.rowcount or 0) == 1
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


def source_keyword_id_from_bili_task(payload_json: str | None) -> int | None:
    """Read ``source_keyword_id`` off a Bili task payload, or ``None``."""

    if not payload_json:
        return None
    try:
        payload = json.loads(payload_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("source_keyword_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None
