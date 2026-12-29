"""Select one pending recommendation without restoring disliked phrases."""

from __future__ import annotations

from typing import TYPE_CHECKING

from openbiliclaw.recommendation.exclusion import DislikeMatcher

if TYPE_CHECKING:
    from collections.abc import Sequence


def select_pending_notification(
    database: object,
    *,
    disliked_topics: Sequence[str],
    min_confidence: float = 0.82,
) -> dict[str, object] | None:
    """Select with current preferences or check the single row from an older adapter."""
    select = getattr(database, "get_eligible_notification_candidate", None)
    if callable(select):
        candidate = select(disliked_topics=disliked_topics, min_confidence=min_confidence)
    else:
        legacy = getattr(database, "get_notification_candidate", None)
        if not callable(legacy):
            return None
        candidate = legacy(min_confidence=min_confidence)
        if candidate is not None and DislikeMatcher(disliked_topics).match(candidate):
            return None
    if candidate is None:
        return None
    return {
        "recommendation_id": int(candidate["id"]),
        "bvid": str(candidate.get("bvid", "")),
        "title": str(candidate.get("title", "")),
        "reason": str(candidate.get("expression", "")),
    }
