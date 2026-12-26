"""Offline rotation of explicitly approved interests, without changing profile weights.

Callers resolve topic identities, approvals and vetoes before projecting evidence.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

T = TypeVar("T")


def _calendar_day(value: str) -> date:
    """Accept only calendar dates, excluding compact ISO dates and week numbers."""
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("expected YYYY-MM-DD")
    return parsed


def _confirmation_day(value: str) -> date:
    # Legacy exports also use ISO timestamps. Keep their local calendar day,
    # just as the old month prefix did. Validate the entire timestamp first.
    if len(value) == 7:
        return _calendar_day(value + "-01")
    if value[10:11] in {"T", " "}:
        _calendar_day(value[:10])
        return datetime.fromisoformat(value).date()
    return _calendar_day(value)


def evidence_months(
    active: Iterable[str],
    references: Iterable[tuple[str, str]],
    excluded: Iterable[str] = (),
    *,
    revoked_at: Mapping[str, str] | None = None,
) -> dict[str, set[str]]:
    """Count distinct confirmation months for currently approved topics.

    Use the last revocation day (YYYY-MM-DD) as an exclusive lower bound
    after reapproval. Invalid bounds raise rather than restoring old evidence.
    """
    eligible = {k for k in active if k} - set(excluded)
    cutoffs = {k: _calendar_day(day) for k, day in (revoked_at or {}).items() if k in eligible}
    result: dict[str, set[str]] = {k: set() for k in sorted(eligible)}
    for key, value in references:
        if key not in result:
            continue
        # A month-only record cannot prove it followed a revocation that month.
        try:
            day = _confirmation_day(value)
        except ValueError:
            continue
        if key not in cutoffs or day > cutoffs[key]:
            result[key].add(value[:7])
    return result


def rotation_order(
    months: Mapping[str, set[str]],
    recent: Iterable[tuple[str, int | None]],
    *,
    unavailable: Iterable[str] = (),
    complete_history: bool = False,
) -> list[str]:
    """Order by waiting time, then month count and stable topic ID.

    Supply elapsed days since coverage. An absent key means outside the
    original 30-day window or never covered with complete history. Use None
    for unknown ages and unavailable for cooldowns or missing inventory.
    """
    skip = set(unavailable)
    age: dict[str, int] = {}
    for key, days in recent:
        if key not in months:
            continue
        if days is None or (complete_history and days < 0):
            skip.add(key)
            continue
        if days >= 0:
            age[key] = min(days, age.get(key, days))

    # Preserve ties at the old query boundary for partial-history callers.
    # With a complete ledger, an unserved topic comes before any finite wait.
    def priority(key: str) -> tuple[float, int, str]:
        wait = age.get(key, float("inf"))
        return (-(wait if complete_history else min(wait, 30)), -len(months[key]), key)

    return sorted((key for key in months if key not in skip), key=priority)


def promote_one(
    items: Sequence[T], keys: Sequence[str], order: Sequence[str], *, fixed_prefix: int = 0
) -> list[T]:
    """Move one eligible item after the fixed prefix, skipping topics already there."""
    if len(items) != len(keys):
        raise ValueError("one topic key required per item")
    if not 0 <= fixed_prefix <= len(items):
        raise ValueError("fixed_prefix must be within the item list")
    result = list(items)
    positions: dict[str, int] = {}
    for i, key in enumerate(keys):
        if key:
            positions.setdefault(key, i)
    for key in order:
        if key in positions and positions[key] >= fixed_prefix:
            result.insert(fixed_prefix, result.pop(positions[key]))
            break
    return result
