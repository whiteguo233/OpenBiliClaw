"""Pure, opt-in helpers for an evidence-based interest rotation experiment.

Only pass user-approved topic IDs here. Absence of a recent search is not
negative evidence. Callers retain responsibility for eligibility and vetoes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

T = TypeVar("T")


def evidence_months(
    active: Iterable[str], references: Iterable[tuple[str, str]], excluded: Iterable[str] = ()
) -> dict[str, set[str]]:
    """Project confirmed (topic ID, ISO date) pairs onto the current eligible set."""
    eligible = {k for k in active if k} - set(excluded)
    result: dict[str, set[str]] = {k: set() for k in sorted(eligible)}
    for key, date in references:
        month = date[:7]
        if (
            key in result
            and len(month) == 7
            and month[4] == "-"
            and month[:4].isdigit()
            and month[5:].isdigit()
            and 1 <= int(month[5:]) <= 12
        ):
            result[key].add(month)
    return result


def rotation_order(months: Mapping[str, set[str]], recent: Iterable[tuple[str, int]]) -> list[str]:
    """Least recently covered first, with cross-month support breaking ties."""
    age: dict[str, int] = {}
    for key, days in recent:
        if key in months and 0 <= days < 30:
            age[key] = min(days, age.get(key, 30))
    return sorted(months, key=lambda k: (-age.get(k, 30), -len(months[k]), k))


def promote_one(items: Sequence[T], keys: Sequence[str], order: Sequence[str]) -> list[T]:
    """Move at most one existing item. Preserve cardinality and other ranks."""
    if len(items) != len(keys):
        raise ValueError("one topic key required per item")
    result = list(items)
    positions = {k: i for i, k in reversed(list(enumerate(keys))) if k}
    for key in order:
        if key in positions:
            result.insert(0, result.pop(positions[key]))
            break
    return result
