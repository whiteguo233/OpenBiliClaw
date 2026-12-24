"""Recover missing metadata from matching local records without guessing facts."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openbiliclaw.discovery.temporal import evaluate_temporal_eligibility
from openbiliclaw.published_time import normalize_published_time
from openbiliclaw.sources.platforms import normalize_source_platform

FIELDS = ("author_name", "published_at", "description", "body_text", "tags")

_TEMPORAL_COLUMNS = (
    "temporal_class",
    "temporal_confidence",
    "temporal_reason",
    "temporal_policy_version",
    "temporal_validity_mode",
    "temporal_valid_until",
    "temporal_scope",
    "temporal_state",
    "temporal_evidence",
    "temporal_next_review_at",
    "temporal_evaluated_at",
    "temporal_evidence_complete",
    "temporal_review_attempts",
    "temporal_review_retry_at",
    "pool_status",
)


def _valid(field: str, value: Any) -> str:
    if field == "tags":
        try:
            tags = json.loads(value) if isinstance(value, str) else value
        except (ValueError, TypeError):
            return ""
        if not isinstance(tags, list):
            return ""
        names = list(
            dict.fromkeys(v.strip()[:128] for v in tags if isinstance(v, str) and v.strip())
        )[:32]
        return json.dumps(names, ensure_ascii=False) if names else ""
    if field == "published_at":
        return normalize_published_time(value).published_at
    if not isinstance(value, str):
        return ""
    limit = 8000 if field in {"description", "body_text"} else 256
    return value.strip()[:limit]


def _identity(row: dict[str, Any]) -> tuple[str, str] | None:
    platform = normalize_source_platform(row.get("source_platform", ""), default="unknown")
    if platform == "unknown":
        return None
    content_id = str(row.get("content_id") or row.get("bvid") or "").strip()
    # Never correlate by title, author, cover or partial URL.
    return (platform, content_id) if content_id else None


def _recompute_temporal_updates(
    row: dict[str, Any],
    *,
    published_at: str,
    columns: set[str],
    now: datetime,
) -> dict[str, Any]:
    """Recompute temporal_* fields when published_at is repaired."""
    if not ({"temporal_class", "temporal_confidence"} <= columns):
        return {}

    raw_complete = row.get("temporal_evidence_complete")
    evidence_complete: bool | None = None
    if raw_complete is not None:
        evidence_complete = bool(raw_complete) and raw_complete in (1, True)

    decision = evaluate_temporal_eligibility(
        temporal_class=row.get("temporal_class", "unknown"),
        temporal_confidence=row.get("temporal_confidence", 0.0),
        published_at=published_at,
        temporal_validity_mode=row.get("temporal_validity_mode", "none"),
        temporal_valid_until=row.get("temporal_valid_until", ""),
        temporal_scope=row.get("temporal_scope", "none"),
        temporal_evidence=row.get("temporal_evidence", ""),
        temporal_state=row.get("temporal_state", "unknown"),
        temporal_next_review_at=row.get("temporal_next_review_at", ""),
        temporal_evaluated_at=row.get("temporal_evaluated_at", ""),
        temporal_policy_version=row.get("temporal_policy_version", "v1"),
        evidence_complete=evidence_complete,
        now=now,
    )

    updates: dict[str, Any] = {}
    policy_version = str(row.get("temporal_policy_version") or "v1").strip().lower()
    if (
        "temporal_validity_mode" in columns
        and decision.temporal_validity_mode
        and (policy_version != "v2" or not str(row.get("temporal_validity_mode") or "").strip())
    ):
        updates["temporal_validity_mode"] = decision.temporal_validity_mode
    if "temporal_next_review_at" in columns and decision.trigger_at:
        updates["temporal_next_review_at"] = decision.trigger_at
    if decision.disposition == "review_due":
        if "temporal_review_attempts" in columns:
            updates["temporal_review_attempts"] = 0
        if "temporal_review_retry_at" in columns:
            updates["temporal_review_retry_at"] = ""
    elif decision.disposition == "expired":
        if "temporal_state" in columns and str(row.get("temporal_state") or "") != "superseded":
            updates["temporal_state"] = "expired"
    elif str(row.get("temporal_class") or "unknown").strip().lower() == "unknown" or (
        policy_version == "v2" and evidence_complete is not True
    ):
        # Reset incomplete/unclassified temporal review clocks so the row can be
        # re-evaluated cleanly with its newly repaired publication date.
        if "temporal_next_review_at" in columns:
            updates["temporal_next_review_at"] = ""
        if "temporal_review_attempts" in columns:
            updates["temporal_review_attempts"] = 0
        if "temporal_review_retry_at" in columns:
            updates["temporal_review_retry_at"] = ""

    return updates


def repair_metadata(
    database: Path, *, apply: bool = False, backup: Path | None = None
) -> dict[str, Any]:
    """Preview/apply additive repairs with a consistent backup and race-safe writes.

    Only matching canonical source + content ID records can supply missing fields.
    Conflicting witnesses are left unresolved. Scores, statuses and user actions
    are never changed, and no upstream or model request is made.
    """
    if not database.is_file():
        raise ValueError("database does not exist")
    if apply and (backup is None or backup.exists() or backup.resolve() == database.resolve()):
        raise ValueError("apply requires a new backup path")
    db = sqlite3.connect(
        f"{database.resolve().as_uri()}?mode={'rw' if apply else 'ro'}",
        uri=True,
        timeout=30.0,
        isolation_level=None,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout = 30000")
    try:
        if apply:
            assert backup is not None
            backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            # Reserve path exclusively; never overwrite a prior backup.
            with backup.open("xb"):
                pass
            backup.chmod(0o600)
            destination = sqlite3.connect(backup)
            try:
                db.backup(destination)
            finally:
                destination.close()

        table_columns: dict[str, set[str]] = {}
        records: list[tuple[str, dict[str, Any]]] = []
        available: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )
        planned: list[tuple[str, dict[str, Any], str, str]] = []
        counts: Counter[str] = Counter()
        unknown: Counter[str] = Counter()
        conflicts: Counter[str] = Counter()
        applied = 0

        if apply:
            db.execute("BEGIN IMMEDIATE")
        try:
            for table in ("discovery_candidates", "content_cache"):
                columns = {str(v[1]) for v in db.execute(f"PRAGMA table_info({table})")}
                if not {"bvid", "source_platform"} <= columns:
                    continue
                table_columns[table] = columns
                selected = sorted(
                    (
                        {"rowid", "content_id", "bvid", "source_platform", "raw_payload"}
                        | set(FIELDS)
                        | set(_TEMPORAL_COLUMNS)
                    )
                    & (columns | {"rowid"})
                )
                projection = ",".join(
                    "rowid AS repair_rowid" if col == "rowid" else col for col in selected
                )
                for result in db.execute(f"SELECT {projection} FROM {table}"):
                    row = dict(result)
                    identity = _identity(row)
                    if identity is None:
                        continue
                    records.append((table, row))
                    # Only existing canonical fields, not arbitrary nested raw APIs.
                    try:
                        raw = json.loads(row.get("raw_payload") or "{}")
                    except (ValueError, TypeError):
                        raw = {}
                    if not isinstance(raw, dict):
                        raw = {}
                    for field in FIELDS:
                        for value in (row.get(field), raw.get(field)):
                            if valid := _valid(field, value):
                                available[identity][field].add(valid)

            for table, row in records:
                identity = _identity(row)
                assert identity is not None
                for field in FIELDS:
                    if field not in row or _valid(field, row.get(field)):
                        continue
                    values = available[identity][field]
                    label = f"{identity[0]}.{field}"
                    if len(values) == 1:
                        planned.append((table, row, field, next(iter(values))))
                        counts[label] += 1
                    elif len(values) > 1:
                        conflicts[label] += 1
                    else:
                        unknown[label] += 1

            if apply:
                now = datetime.now(UTC)
                for table, row, field, value in planned:
                    set_clauses = [f"{field}=?"]
                    params: list[Any] = [value]
                    if field == "published_at":
                        temporal_updates = _recompute_temporal_updates(
                            row,
                            published_at=value,
                            columns=table_columns.get(table, set()),
                            now=now,
                        )
                        for col_name, col_value in temporal_updates.items():
                            set_clauses.append(f"{col_name}=?")
                            params.append(col_value)
                    # Guard by rowid + bvid + source_platform + old value so concurrent
                    # rowid reuse cannot mutate an unrelated record.
                    params.extend(
                        [
                            row["repair_rowid"],
                            row.get("bvid"),
                            row.get("source_platform"),
                            row.get(field),
                        ]
                    )
                    applied += db.execute(
                        f"UPDATE {table} SET {', '.join(set_clauses)} "
                        f"WHERE rowid=? AND bvid IS ? AND source_platform IS ? AND {field} IS ?",
                        params,
                    ).rowcount
                db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        return {
            "records": len(records),
            "planned_fields": len(planned),
            "applied_fields": applied,
            "recoverable": dict(counts),
            "unknown": dict(unknown),
            "conflicts": dict(conflicts),
            "network_requests": 0,
            "model_requests": 0,
        }
    finally:
        db.close()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            repair_metadata(args.database, apply=args.apply, backup=args.backup),
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
