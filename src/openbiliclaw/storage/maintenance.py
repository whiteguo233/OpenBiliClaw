"""SQLite maintenance helpers for integrity checks, backups, and repair."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from openbiliclaw.proc import no_window_kwargs

_BACKUP_TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"
_BACKUP_TIMESTAMP_SUFFIX_RE = re.compile(r"-(\d{8}-\d{6})$")
_RETENTION_DAYS = 7
_RETENTION_WEEKS = 4
_DEFAULT_BACKUP_INTERVAL = timedelta(hours=24)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path


@dataclass(frozen=True)
class IntegrityReport:
    healthy: bool
    error: str = ""


@dataclass(frozen=True)
class BackupResult:
    db_backup: Path
    wal_backup: Path | None


@dataclass(frozen=True)
class RepairResult:
    status: str
    message: str
    repaired_db: Path | None
    db_backup: Path | None
    wal_backup: Path | None


def check_database_integrity(db_path: Path) -> IntegrityReport:
    """Return whether a SQLite database passes integrity check (read-only)."""
    if not db_path.is_file():
        return IntegrityReport(healthy=False, error="database file does not exist")
    ro_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    try:
        connection = sqlite3.connect(ro_uri, uri=True, timeout=5.0)
    except sqlite3.DatabaseError as exc:
        return IntegrityReport(healthy=False, error=str(exc))
    try:
        row = connection.execute("PRAGMA integrity_check").fetchone()
    except sqlite3.DatabaseError as exc:
        return IntegrityReport(healthy=False, error=str(exc))
    finally:
        connection.close()

    if row is None:
        return IntegrityReport(healthy=False, error="integrity_check returned no rows")
    result = str(row[0]).strip()
    if result.lower() == "ok":
        return IntegrityReport(healthy=True, error="")
    return IntegrityReport(healthy=False, error=result)


def create_database_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    timestamp: str | None = None,
) -> BackupResult:
    """Create a consistent online backup using SQLite's Online Backup API."""
    if not db_path.is_file():
        raise FileNotFoundError(f"database does not exist: {db_path}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or _timestamp_now()
    backup_db = backup_dir / f"{_backup_base_name(db_path, stamp)}.db"
    tmp_backup = backup_dir / f".{backup_db.name}.tmp-{os.getpid()}-{threading.get_ident()}"
    tmp_backup.unlink(missing_ok=True)

    source: sqlite3.Connection | None = None
    destination: sqlite3.Connection | None = None
    try:
        ro_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        try:
            source = sqlite3.connect(ro_uri, uri=True, timeout=30.0)
        except sqlite3.OperationalError:
            # WAL-mode DBs missing a -shm file may need recovery on open.
            source = sqlite3.connect(str(db_path), timeout=30.0)
        source.execute("PRAGMA busy_timeout = 30000")
        destination = sqlite3.connect(str(tmp_backup))
        source.backup(destination)
        destination.commit()
    except Exception:
        if destination is not None:
            destination.close()
            destination = None
        if source is not None:
            source.close()
            source = None
        tmp_backup.unlink(missing_ok=True)
        raise
    finally:
        if destination is not None:
            destination.close()
        if source is not None:
            source.close()

    os.replace(tmp_backup, backup_db)
    return BackupResult(db_backup=backup_db, wal_backup=None)


def _backup_corrupt_database_files(
    db_path: Path,
    backup_dir: Path,
    *,
    timestamp: str | None = None,
) -> BackupResult:
    """Forensic fallback copy used only by offline repair_database on damaged files."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = timestamp or _timestamp_now()
    base = _backup_base_name(db_path, stamp)
    backup_db = backup_dir / f"{base}.db"
    tmp_db = backup_dir / f".{backup_db.name}.tmp-{os.getpid()}-{threading.get_ident()}"
    try:
        shutil.copy2(db_path, tmp_db)
        os.replace(tmp_db, backup_db)
    except Exception:
        tmp_db.unlink(missing_ok=True)
        raise

    wal_path = db_path.with_name(f"{db_path.name}-wal")
    backup_wal: Path | None = None
    if wal_path.exists():
        backup_wal = backup_dir / f"{base}.db-wal"
        tmp_wal = backup_dir / f".{backup_wal.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        try:
            shutil.copy2(wal_path, tmp_wal)
            os.replace(tmp_wal, backup_wal)
        except Exception:
            tmp_wal.unlink(missing_ok=True)
            raise

    return BackupResult(db_backup=backup_db, wal_backup=backup_wal)


def rotate_database_backups(
    backup_dir: Path,
    *,
    keep_daily: int = _RETENTION_DAYS,
    keep_weekly: int = _RETENTION_WEEKS,
    now: datetime | None = None,
) -> None:
    """Keep recent daily backups (one per calendar day) and weekly backups."""
    if not backup_dir.exists():
        return

    reference_now = _to_utc(now) if now is not None else datetime.now(UTC)

    parsed_backups: list[tuple[datetime, Path]] = []
    for path in backup_dir.glob("*.db"):
        parsed = _parse_backup_timestamp(path)
        if parsed is not None:
            parsed_backups.append((parsed, path))
    if not parsed_backups:
        return

    keep: set[Path] = set()
    daily_dates: set[tuple[int, int, int]] = set()
    weekly_groups: set[tuple[int, int]] = set()

    for stamp, path in sorted(
        parsed_backups, key=lambda item: (item[0], item[1].name), reverse=True
    ):
        if stamp > reference_now:
            # Never prune backups timestamped after the reference clock.
            keep.add(path)
            continue

        day_key = (stamp.year, stamp.month, stamp.day)
        if day_key in daily_dates:
            # Same-day extra backup: already represented by a newer backup on this day.
            continue
        if len(daily_dates) < keep_daily:
            keep.add(path)
            daily_dates.add(day_key)
            continue

        iso_year, iso_week, _ = stamp.isocalendar()
        week_key = (iso_year, iso_week)
        if len(weekly_groups) >= keep_weekly or week_key in weekly_groups:
            continue
        keep.add(path)
        weekly_groups.add(week_key)

    for _, path in parsed_backups:
        if path in keep:
            continue
        path.unlink(missing_ok=True)
        path.with_name(f"{path.name}-wal").unlink(missing_ok=True)
        path.with_name(f"{path.name}-shm").unlink(missing_ok=True)


def repair_database(
    db_path: Path,
    *,
    backup_dir: Path,
    holders: Sequence[str] | None = None,
    integrity_error: str | None = None,
    recovered_sql: str | None = None,
) -> RepairResult:
    """Repair a damaged database into a fresh file and replace atomically."""
    active_holders = list(holders) if holders is not None else list_database_holders(db_path)
    if active_holders:
        return RepairResult(
            status="in_use",
            message=f"数据库仍在被这些进程占用：{', '.join(active_holders)}",
            repaired_db=None,
            db_backup=None,
            wal_backup=None,
        )

    if integrity_error is None:
        report = check_database_integrity(db_path)
        if report.healthy:
            return RepairResult(
                status="healthy",
                message="数据库完整，无需修复。",
                repaired_db=None,
                db_backup=None,
                wal_backup=None,
            )
        integrity_error = report.error or "database integrity check failed"

    try:
        backup = create_database_backup(db_path, backup_dir)
    except sqlite3.DatabaseError:
        # The DB image itself may be too corrupted for SQLite Online Backup API.
        # Because active_holders is already verified empty, preserve the raw offline files.
        backup = _backup_corrupt_database_files(db_path, backup_dir)
    rotate_database_backups(backup_dir)

    recovered_sql_text = (
        recovered_sql if recovered_sql is not None else recover_database_sql(db_path)
    )
    if not recovered_sql_text:
        return RepairResult(
            status="failed",
            message=f"数据库修复失败：{integrity_error}",
            repaired_db=None,
            db_backup=backup.db_backup,
            wal_backup=backup.wal_backup,
        )

    staged_repaired_db = db_path.parent / (
        f".{db_path.stem}.repaired-{os.getpid()}-{threading.get_ident()}.db"
    )
    staged_repaired_db.unlink(missing_ok=True)
    try:
        connection = sqlite3.connect(str(staged_repaired_db))
        try:
            connection.executescript(recovered_sql_text)
            connection.commit()
        finally:
            connection.close()
        repaired_report = check_database_integrity(staged_repaired_db)
        if not repaired_report.healthy:
            staged_repaired_db.unlink(missing_ok=True)
            return RepairResult(
                status="failed",
                message=f"数据库修复失败：{repaired_report.error}",
                repaired_db=None,
                db_backup=backup.db_backup,
                wal_backup=backup.wal_backup,
            )

        # Preserve a copy of the broken file without leaving db_path missing.
        original_backup = db_path.with_suffix(".broken.db")
        tmp_broken = db_path.parent / (
            f".{original_backup.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        try:
            shutil.copy2(db_path, tmp_broken)
            os.replace(tmp_broken, original_backup)
        except OSError:
            tmp_broken.unlink(missing_ok=True)
            raise

        # Atomically swap the validated repaired DB into place in the same directory.
        os.replace(staged_repaired_db, db_path)
        db_path.with_name(f"{db_path.name}-wal").unlink(missing_ok=True)
        db_path.with_name(f"{db_path.name}-shm").unlink(missing_ok=True)
        return RepairResult(
            status="repaired",
            message="数据库已恢复并完成切换。",
            repaired_db=db_path,
            db_backup=backup.db_backup,
            wal_backup=backup.wal_backup,
        )
    except (sqlite3.DatabaseError, OSError) as exc:
        staged_repaired_db.unlink(missing_ok=True)
        staged_repaired_db.with_name(f"{staged_repaired_db.name}-wal").unlink(missing_ok=True)
        staged_repaired_db.with_name(f"{staged_repaired_db.name}-shm").unlink(missing_ok=True)
        return RepairResult(
            status="failed",
            message=f"数据库修复失败：{exc}",
            repaired_db=None,
            db_backup=backup.db_backup,
            wal_backup=backup.wal_backup,
        )


def _probe_exclusive_lock_holders(db_path: Path) -> list[str]:
    """Cross-platform fallback holder detection via exclusive SQLite & OS file locks."""
    if not db_path.exists():
        return []

    # 1. Probe OS-level non-blocking exclusive lock on Windows (or POSIX fallback).
    if sys.platform == "win32":
        try:
            import msvcrt

            with db_path.open("r+b") as handle:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError:
                    return ["exclusive_lock_held"]
                else:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            return ["exclusive_lock_held"]

    # 2. Probe SQLite exclusive locking mode (detects active WAL/journal readers & writers).
    probe: sqlite3.Connection | None = None
    try:
        probe = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
        probe.execute("PRAGMA busy_timeout = 0")
        probe.execute("PRAGMA locking_mode = EXCLUSIVE")
        probe.execute("BEGIN EXCLUSIVE")
        probe.execute("ROLLBACK")
        probe.execute("PRAGMA locking_mode = NORMAL")
        return []
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "locked" in msg or "busy" in msg:
            return ["sqlite_exclusive_lock_held"]
        return []
    except sqlite3.DatabaseError:
        # Corrupt/non-SQLite image that is not locked can still proceed to offline repair.
        return []
    finally:
        if probe is not None:
            with suppress(sqlite3.Error):
                probe.close()


def list_database_holders(db_path: Path) -> list[str]:
    """Return processes currently holding the database or WAL/SHM files."""
    if not db_path.exists():
        return []

    if os.name == "nt":
        return _probe_exclusive_lock_holders(db_path)

    targets = [str(db_path)]
    for suffix in ("-wal", "-shm"):
        companion = db_path.with_name(f"{db_path.name}{suffix}")
        if companion.exists():
            targets.append(str(companion))
    try:
        result = subprocess.run(
            ["lsof", *targets],
            check=False,
            capture_output=True,
            text=True,
            **no_window_kwargs(),
        )
    except (FileNotFoundError, OSError):
        return _probe_exclusive_lock_holders(db_path)
    if result.returncode not in {0, 1}:
        return _probe_exclusive_lock_holders(db_path)
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) <= 1:
        return []

    holders: list[str] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        holders.append(f"{parts[0]}:{parts[1]}")
    return holders


def recover_database_sql(db_path: Path) -> str | None:
    """Try to recover SQL statements from a damaged SQLite database."""
    try:
        result = subprocess.run(
            ["sqlite3", str(db_path), ".recover"],
            check=False,
            capture_output=True,
            text=True,
            **no_window_kwargs(),
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    recovered = result.stdout.strip()
    return recovered or None


def maybe_create_scheduled_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    now: datetime | None = None,
    minimum_interval: timedelta = _DEFAULT_BACKUP_INTERVAL,
) -> BackupResult | None:
    """Create an online backup when enough time has elapsed and DB is healthy."""
    report = check_database_integrity(db_path)
    if not report.healthy:
        return None
    current = _to_utc(now) if now is not None else datetime.now(UTC)
    latest = latest_backup_timestamp(backup_dir)
    if latest is not None and current - latest < minimum_interval:
        return None
    backup = create_database_backup(
        db_path,
        backup_dir,
        timestamp=current.strftime(_BACKUP_TIMESTAMP_FORMAT),
    )
    rotate_database_backups(backup_dir, now=current)
    return backup


def latest_backup_timestamp(backup_dir: Path) -> datetime | None:
    """Return the newest timestamp among stored backups."""
    if not backup_dir.exists():
        return None
    stamps = [
        parsed
        for parsed in (_parse_backup_timestamp(path) for path in backup_dir.glob("*.db"))
        if parsed is not None
    ]
    return max(stamps) if stamps else None


def _backup_base_name(db_path: Path, timestamp: str) -> str:
    stem = db_path.stem or "openbiliclaw"
    return f"{stem}-{timestamp}"


def _parse_backup_timestamp(path: Path) -> datetime | None:
    if path.suffix != ".db":
        return None
    match = _BACKUP_TIMESTAMP_SUFFIX_RE.search(path.stem)
    if match is None:
        return None
    stamp = match.group(1)
    try:
        parsed = datetime.strptime(stamp, _BACKUP_TIMESTAMP_FORMAT)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC)


def _timestamp_now() -> str:
    return datetime.now(UTC).strftime(_BACKUP_TIMESTAMP_FORMAT)


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
