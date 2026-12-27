"""Select behavior evidence for profile history and filter inferred satisfaction.

The classifier in ``openbiliclaw.sources.event_format`` tags every event
at ingest time. Downstream consumers (preference analyzer, awareness
analyzer, ...) call ``filter_events_by_satisfaction`` to drop rows the
classifier marked as quick-exit or explicit-negative before feeding the
LLM.

The aliasing rule: requesting ``"unknown"`` also matches rows whose
``inferred_satisfaction`` is missing or ``None``. This lets callers opt
in to unclassified legacy events (pre-migration rows) without writing
the NULL branch by hand.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from openbiliclaw.sources.event_format import NON_PROFILE_EVENT_TYPES, SOURCE_DOUYIN

from .event_provenance import event_metadata, event_source_platform, event_type_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


def _is_search_button_click(event: Mapping[str, Any]) -> bool:
    """Recognize the extension's bare Douyin search control on a feed page.

    The collector uses the current page title. Either the user or the
    discovery dispatcher can press the same button. A query, content target
    or dwell measurement is separate evidence, so keep ambiguous clicks.
    """
    metadata = event_metadata(event)
    if (
        metadata.get("tagName") != "BUTTON"
        or metadata.get("text") != "搜索"
        or event_source_platform(event) != SOURCE_DOUYIN
        or event.get("inferred_satisfaction") not in (None, "", "unknown")
    ):
        return False
    try:
        page = urlsplit(str(event.get("url") or ""))
    except ValueError:
        return False
    if (
        page.scheme not in {"http", "https"}
        or page.hostname not in {"www.douyin.com", "douyin.com"}
        or page.path.rstrip("/") not in {"", "/jingxuan"}
        or page.query
        or page.fragment
    ):
        return False
    for key in (
        "query",
        "search_query",
        "href",
        "content_id",
        "aweme_id",
        "video_id",
        "target_url",
        "recommendation_id",
        "watch_seconds",
        "dwell_source",
        "feedback_type",
        "reaction",
        "comment_text",
        "user_message",
    ):
        if event.get(key) not in (None, "") or metadata.get(key) not in (None, ""):
            return False
    return True


def eligible_for_profile_history(event: Mapping[str, Any]) -> bool:
    """Keep content actions and authored words separate from UI and profile verdicts.

    An insight may have been corrected after the event. Its current verdict
    belongs to the insight layer, never to a list of viewed or liked titles.
    Explicit feedback about content stays available for preference analysis.
    """
    kind = event_type_of(event)
    if kind in NON_PROFILE_EVENT_TYPES:
        return False
    if kind == "click":
        return not _is_search_button_click(event)
    if kind != "feedback":
        return True
    metadata = event_metadata(event)
    namespace = str(metadata.get("event_namespace") or "").strip().lower()
    if namespace in {"hypothesis", "probe"}:
        return False
    # Older insight feedback stored the hypothesis and signal directly.
    return not (metadata.get("hypothesis") and metadata.get("signal"))


def filter_events_by_satisfaction(
    events: Iterable[dict[str, Any]],
    *,
    modes: frozenset[str],
) -> list[dict[str, Any]]:
    """Return only the events whose ``inferred_satisfaction`` is in ``modes``.

    Order is preserved. An empty ``modes`` set returns ``[]`` (caller
    explicitly asked for nothing — do not silently fall back to "all").

    A row whose ``inferred_satisfaction`` is ``None`` or missing is
    treated as ``"unknown"`` so legacy rows survive when the caller
    opts into them with ``modes={"positive", "unknown"}``.
    """
    if not modes:
        return []
    keep: list[dict[str, Any]] = []
    for row in events:
        raw = row.get("inferred_satisfaction")
        category = raw if isinstance(raw, str) and raw else "unknown"
        if category in modes:
            keep.append(row)
    return keep
