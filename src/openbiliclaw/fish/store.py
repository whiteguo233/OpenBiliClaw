"""Append-only ledger for the Blue Fish Lab.

One file under ``<data_dir>/fish/``: ``ledger.jsonl``. Every attempt — even a
``skip`` — appends one line, so "nothing happened" is always inspectable.

Each write is reserved in the ledger before dispatch. The single-writer
engine holds an OS lock through acknowledgement. An interrupted or ambiguous
write stays reserved, never earns XP, and cannot be silently replayed.
The owner's feedback and profile are not involved.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from .config import fish_home

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

LEDGER_FILENAME = "ledger.jsonl"
REPORT_DIRNAME = "out"

# Level pacing is a product choice, not a calibrated threshold: one real
# published reply = 3 XP and one level every 12 XP, i.e. roughly four
# genuine comment-section conversations per level. The numbers are derived
# from the ledger, so retuning them re-labels history instead of rewriting it.
_XP_PER_LEVEL = 12
_XP_PER_PUBLISHED = 3


def _report_line(record: dict[str, Any], when: datetime) -> str:
    """Format one ledger row as a Markdown bullet."""

    stamp = when.astimezone().strftime("%H:%M")
    status = str(record.get("status") or "")
    title = str(record.get("video_title") or record.get("bvid") or "").strip() or "（无视频）"
    reply = " ".join(str(record.get("reply") or "").split())[:120]
    detail = f" · {reply}" if reply else ""
    error = str(record.get("error") or "").strip()
    suffix = f" · 失败原因：{error}" if error else ""
    bvid = str(record.get("bvid") or "").strip()
    link = f" · https://www.bilibili.com/video/{bvid}" if bvid else ""
    return f"- {stamp} [{status}] 《{title}》{detail}{suffix}{link}"


def level_for_xp(xp: int) -> int:
    """Map total XP onto a 1-based level."""
    return 1 + max(0, int(xp)) // _XP_PER_LEVEL


@dataclass(frozen=True)
class FishStats:
    """Everything the fish "is" today, derived from the ledger."""

    xp: int = 0
    level: int = 1
    published_total: int = 0
    today_published: int = 0
    # Owner-notification comments posted today. A separate counter from
    # ``today_published``: the notification has its own daily cap and does not
    # consume the reply quota, but it is a public comment all the same.
    today_notified: int = 0
    # Reservations are intentionally not reported as successful deliveries.
    today_reserved: int = 0
    today_notice_reserved: int = 0
    uncertain_total: int = 0
    last_run_at: str = ""
    last_published_at: datetime | None = None
    # Trailing run of ``failed`` ledger rows. The engine refuses new publisher
    # runs while this is high and recent (see ``fish.guard``), so a broken
    # cookie / changed API cannot turn into a retry loop against B站.
    failure_streak: int = 0
    last_failure_at: datetime | None = None


@dataclass(frozen=True)
class FishLedgerView:
    """One ledger scan, shared by every check in a single run."""

    stats: FishStats
    answered: frozenset[str]
    per_video_total: dict[str, int]
    uncertain_videos: frozenset[str] = frozenset()
    healthy: bool = True
    recent: tuple[dict[str, Any], ...] = ()


class FishStore:
    """Filesystem-backed ledger with derived stats."""

    def __init__(self, data_dir: Path) -> None:
        self._home = fish_home(data_dir)
        self._ledger_path = self._home / LEDGER_FILENAME

    @property
    def home(self) -> Path:
        return self._home

    @property
    def ledger_path(self) -> Path:
        return self._ledger_path

    @property
    def run_lock(self) -> Path:
        """One lock per data directory, including across reloads/processes."""
        return self._home / "run.lock"

    def append(self, record: dict[str, Any]) -> bool:
        """Return success only after flushing a complete record to disk."""
        try:
            self._home.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
            with self._ledger_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            return True
        except (OSError, ValueError, TypeError, RecursionError):
            logger.warning("Blue Fish ledger append failed")
            return False

    def append_report(self, record: dict[str, Any], *, when: datetime) -> None:
        """Append one human-readable line to ``out/<day>.md``.

        The ledger is the source of truth; the daily report is just the same
        act written for a person: one bullet per attempt, so "今天它做了什么"
        can be read without parsing JSONL. Never raises into the run loop.
        """
        day = when.date().isoformat()
        try:
            self._home.mkdir(parents=True, exist_ok=True)
            report_dir = self._home / REPORT_DIRNAME
            report_dir.mkdir(parents=True, exist_ok=True)
            path = report_dir / f"{day}.md"
            created = not path.exists()
            line = _report_line(record, when)
            with open(path, "a", encoding="utf-8") as handle:
                if created:
                    handle.write(f"# 大肥鱼日报 {day}\n\n")
                handle.write(line)
                handle.write("\n")
        except (OSError, UnicodeError) as exc:
            logger.warning("Blue Fish report write failed: %s", exc)

    def report_path(self, day: date) -> Path:
        """Path of the human-readable report for ``day``."""

        return self._home / REPORT_DIRNAME / f"{day.isoformat()}.md"

    def read_report(self, day: date, *, max_chars: int = 8_000) -> str:
        """Return the daily report text (empty when nothing happened yet)."""

        path = self.report_path(day)
        if not path.exists():
            return ""
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            logger.warning("Blue Fish report unreadable: %s", exc)
            return ""
        return text[-max_chars:] if len(text) > max_chars else text

    def _scan(self) -> tuple[list[dict[str, Any]], bool]:
        """Fold a write-ahead record and its outcome into one logical action.

        Keep valid rows visible for diagnosis, but never let a damaged ledger
        look like a fresh quota. A crash before the terminal row is equivalent
        to losing the response after dispatch.
        """
        rows: list[dict[str, Any]] = []
        pending: dict[str, int] = {}
        healthy = True
        try:
            with self._ledger_path.open("rb") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line.decode("utf-8"))
                    except (ValueError, RecursionError):
                        healthy = False
                        continue
                    if not isinstance(item, dict) or not line.endswith(b"\n"):
                        healthy = False
                        continue
                    status = str(item.get("status") or "")
                    if status not in {
                        "sending",
                        "published",
                        "notified",
                        "uncertain",
                        "preview",
                        "failed",
                        "skipped",
                    }:
                        healthy = False
                        continue
                    if status in {"sending", "published", "notified", "uncertain"}:
                        stamp = _parse_dt(item.get("ts"))
                        if (
                            stamp is None
                            or not item.get("bvid")
                            or item.get("day") != stamp.date().isoformat()
                        ):
                            healthy = False
                    attempt = str(item.get("attempt_id") or "")
                    if status == "sending":
                        if not attempt or attempt in pending:
                            healthy = False
                            continue
                        pending[attempt] = len(rows)
                        rows.append(
                            {
                                **item,
                                "status": "uncertain",
                                "error": "未收到最终回执，已保留名额，不自动重发。",
                            }
                        )
                    elif attempt:
                        index = pending.pop(attempt, None)
                        if index is None or status not in {
                            "published",
                            "notified",
                            "failed",
                            "uncertain",
                        }:
                            healthy = False
                            continue
                        rows[index] = item
                    else:
                        rows.append(item)
        except FileNotFoundError:
            return [], True
        except OSError:
            logger.warning("Blue Fish ledger unreadable")
            healthy = False
        return rows, healthy

    def read(self, *, limit: int | None = None) -> list[dict[str, Any]]:
        """Read logical actions, oldest first; corrupt rows halt future writes."""
        rows, _ = self._scan()
        return rows[-limit:] if limit is not None and limit > 0 else rows

    def recent(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return the newest ``limit`` records, newest first."""
        rows = self.read(limit=limit)
        rows.reverse()
        return rows

    def view(self, today: date) -> FishLedgerView:
        """Scan the ledger once and derive every per-run check from it."""
        rows, healthy = self._scan()
        published = [row for row in rows if str(row.get("status") or "") == "published"]
        notified = [row for row in rows if str(row.get("status") or "") == "notified"]
        uncertain = [row for row in rows if row.get("status") == "uncertain"]
        uncertain_videos = frozenset(
            str(row["bvid"])
            for row in rows
            if row.get("bvid")
            and (row.get("status") == "uncertain" or row.get("uncertain_delivery"))
        )
        today_key = today.isoformat()

        answered: set[str] = set()
        per_video_total: dict[str, int] = {}
        published_today = 0
        notified_today = 0
        last_published_at: datetime | None = None
        reserved = 0
        notice_reserved = 0
        for row in [*published, *(row for row in uncertain if row.get("mode") != "notify")]:
            bvid = str(row.get("bvid") or "")
            rpid = str(row.get("target_rpid") or "")
            if bvid and rpid:
                answered.add(f"{bvid}:{rpid}")
            if bvid:
                per_video_total[bvid] = per_video_total.get(bvid, 0) + 1
            if str(row.get("day") or "") == today_key:
                if row["status"] == "uncertain":
                    reserved += 1
                else:
                    published_today += 1
            parsed = _parse_dt(row.get("ts"))
            if parsed is not None and (last_published_at is None or parsed > last_published_at):
                last_published_at = parsed
        for row in [*notified, *(row for row in uncertain if row.get("mode") == "notify")]:
            bvid = str(row.get("bvid") or "")
            delivery = str(row.get("delivery") or "comment")
            if bvid and "comment" in delivery:
                # Only a notification that actually left a public comment
                # under the video counts toward ``per_video_limit``; a DM-only
                # notice never touched the comment section, so it must not
                # block the next reply under the same video.
                per_video_total[bvid] = per_video_total.get(bvid, 0) + 1
            if str(row.get("day") or "") == today_key:
                if row["status"] == "uncertain":
                    notice_reserved += 1
                else:
                    notified_today += 1
            parsed = _parse_dt(row.get("ts"))
            if parsed is not None and (last_published_at is None or parsed > last_published_at):
                # The min-interval gate is about public acts, not about replies
                # specifically.
                last_published_at = parsed

        xp = len(published) * _XP_PER_PUBLISHED
        last_run_at = ""
        for row in reversed(rows):
            candidate = str(row.get("ts") or "")
            if candidate:
                last_run_at = candidate
                break

        # Count failures since the last successful publish. Dry-run previews
        # and model ``skipped`` rows are transparent: they neither prove the
        # pipeline is healthy nor count as failures, so clicking "preview"
        # cannot mask a broken account and reset the breaker.
        failure_streak = 0
        last_failure_at: datetime | None = None
        for row in reversed(rows):
            status = str(row.get("status") or "")
            if status in {"published", "notified"}:
                break
            if status not in {"failed", "uncertain"} or row.get("dry_run"):
                continue
            failure_streak += 1
            if last_failure_at is None:
                last_failure_at = _parse_dt(row.get("ts"))

        return FishLedgerView(
            stats=FishStats(
                xp=xp,
                level=level_for_xp(xp),
                published_total=len(published),
                today_published=published_today,
                today_notified=notified_today,
                today_reserved=reserved,
                today_notice_reserved=notice_reserved,
                uncertain_total=len(uncertain)
                + sum(bool(row.get("uncertain_delivery")) for row in notified),
                last_run_at=last_run_at,
                last_published_at=last_published_at,
                failure_streak=failure_streak,
                last_failure_at=last_failure_at,
            ),
            answered=frozenset(answered),
            per_video_total=per_video_total,
            healthy=healthy,
            recent=tuple(reversed(rows[-20:])),
            uncertain_videos=uncertain_videos,
        )


def _parse_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    except ValueError:
        return None
