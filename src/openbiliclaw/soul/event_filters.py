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

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from openbiliclaw.sources.event_format import NON_PROFILE_EVENT_TYPES, SOURCE_DOUYIN

from .event_provenance import event_metadata, event_source_platform, event_type_of

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


# Match an entire standalone turn. In particular, short affirmations, refusals
# and corrections can settle existing hypotheses and must reach the model.
_SOCIAL_OR_UNCERTAIN = re.compile(
    r"(?:你好|您好|早安|早上好|午安|下午好|晚上好|晚安|再见|谢谢你?|多谢|"
    r"hi|hello|thanks|thank you|"
    r"(?:我)?(?:暂时)?还?不确定(?:[，,]\s*先看看再说)?)"
    r"[。！!.～~]*",
    re.IGNORECASE,
)


# A request to describe the assistant or recall the current profile supplies
# no new preference. A named topic, correction or reply to an open question
# still needs the full analysis, even when it starts with the same words.
_IDENTITY_OR_CAPABILITIES = re.compile(
    r"(?:你是谁|你叫什么名字|你的名字是什么|你能做什么|你会做什么|你有什么功能|"
    r"我是谁|我是什么样的人|你觉得我是(?:个|一个)?(?:怎么样|什么样|怎样)的人|"
    r"你怎么看我|你还?记得我吗|你了解我吗|你了解我多少|你知道我是谁吗|"
    r"who are you|who am i|what can you do)"
    r"[。！!.～~?？]*",
    re.IGNORECASE,
)


_CARD_WITHDRAWAL = re.compile(r"(?:请)?撤回长期偏好[：:]([a-z0-9一-鿿+·-]+)")


def card_withdrawal_topic(note: object) -> str | None:
    """Recognize a standalone card control without inferring a negative opinion."""
    if not isinstance(note, str):
        return None
    normalized = "".join(note.casefold().split()).rstrip("。！!~～")
    match = _CARD_WITHDRAWAL.fullmatch(normalized)
    return match[1] if match else None


def is_noncommittal_dialogue(user_message: str) -> bool:
    """Recognize whole standalone turns without a statement or verdict."""
    text = user_message.strip()
    return bool(_SOCIAL_OR_UNCERTAIN.fullmatch(text) or _IDENTITY_OR_CAPABILITIES.fullmatch(text))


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
    if kind == "dialogue":
        metadata = event_metadata(event)
        # Bound replies need their question for interpretation. Do not infer a
        # personal statement from the assistant's answer or the stored title.
        if any(
            metadata.get(key)
            for key in ("anchor_ref", "anchor_generation", "reply_to_turn_id", "anchor_kind")
        ):
            return True
        text = metadata.get("user_message")
        return not isinstance(text, str) or not is_noncommittal_dialogue(text)
    if kind != "feedback":
        return True
    metadata = event_metadata(event)
    # The stored context also contains the note. Omit the entire control
    # from model history, while the durable feedback owner still consumes it.
    if metadata.get("feedback_type") == "comment" and card_withdrawal_topic(
        metadata.get("feedback_note")
    ):
        return False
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
