"""Structured initial soul-profile generation."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

from openbiliclaw.llm.base import LLMProviderError, LLMResponse, blocks_structured_repair
from openbiliclaw.llm.json_utils import (
    DEFAULT_STRUCTURED_MAX_TOKENS,
    extract_llm_json_groups_with_stats,
    extract_llm_json_object,
    finite_model_number,
    format_parse_failure,
    model_text_items,
    parse_complete_llm_json_object,
    parse_llm_json_tolerant,
)
from openbiliclaw.llm.prompts import build_soul_profile_prompt
from openbiliclaw.llm.service import LLMServiceError
from openbiliclaw.llm.task_options import call_accepts_keyword, without_core_memory_kwargs
from openbiliclaw.sources.event_format import classify_event_satisfaction

from .event_filters import eligible_for_profile_history
from .event_provenance import (
    TIME_QUALITY_METADATA_KEY,
    TIME_QUALITY_SOURCE,
    event_metadata,
    event_source_platform,
    event_source_time,
    event_type_of,
    is_snapshot_event,
    normalize_ledger_view,
)
from .profile import SoulProfile, awareness_note_from_dict, insight_hypothesis_from_dict
from .profile_views import build_profile_rebuild_awareness, build_profile_rebuild_insights
from .tone import build_tone_profile

logger = logging.getLogger(__name__)

# MBTI dimension letters, in type-string order. A pole outside its axis is
# dropped rather than coerced: a wrong letter is worse than a missing one.
_MBTI_POLES: dict[str, frozenset[str]] = {
    "EI": frozenset({"E", "I"}),
    "SN": frozenset({"S", "N"}),
    "TF": frozenset({"T", "F"}),
    "JP": frozenset({"J", "P"}),
}
# Calibration (reopen on any provider/model swap): 0.60 is the first strength a
# pole can carry and still mean "leaning this way". The real-account ENTP that
# triggered this rule rested on EI=0.55 — a letter produced by a coin flip.
# 0.55 keeps a weak type visible (confidence reflects it) without letting it
# claim the same certainty as a 0.8 dimension.
_MBTI_WEAK_DIMENSION_STRENGTH = 0.60
_MBTI_WEAK_CONFIDENCE_CAP = 0.55

# Passive history can support tentative information preferences, not a life
# story. Closed wording prevents a small model smuggling invented experiences
# back into the portrait after its unsupported structured fields are cleared.
_INFORMATION_PREFERENCES = {
    "principles": "讲清原理的解释",
    "examples": "结合具体例子的说明",
    "steps": "按步骤展开的内容",
    "comparison": "对不同方案的比较",
    "visual": "重视画面与表达细节的内容",
    "story": "有叙事和人物线索的内容",
    "concise": "简洁直接的信息",
    "exploration": "介绍新概念与不同视角的内容",
}


# These are narrow, reversible content-choice hypotheses, not psychological
# diagnoses. Only a model-selected kind with a validated source can seed them.
# Keep the uncertainty in the persisted text: all four clients and downstream
# prompt views must retain it, rather than upgrading an import to a known fact.
_INFORMATION_PROFILE_SEEDS: dict[str, tuple[str, str, str, str]] = {
    "principles": (
        "在内容选择上可能偏爱追根问底",
        "可能希望解释能回答为什么",
        "在内容里可能看重有依据的解释",
        "可能想把零散信息连成理解",
    ),
    "examples": (
        "在内容选择上可能偏爱具体可感的说明",
        "可能需要用具体例子帮助理解",
        "在内容里可能看重具体而清楚的表达",
        "可能想借案例理解抽象问题",
    ),
    "steps": (
        "在内容选择上可能偏爱清晰有序的展开",
        "可能希望说明提供可跟随的步骤",
        "在内容里可能看重方法的可操作性",
        "可能想了解一件事如何一步步完成",
    ),
    "comparison": (
        "在内容选择上可能偏爱多方比较",
        "可能希望看清不同方案的取舍",
        "在内容里可能看重多角度的依据",
        "可能想通过对照形成自己的判断",
    ),
    "visual": (
        "在内容选择上可能留意视觉表达",
        "可能希望信息也有舒服的呈现方式",
        "在内容里可能看重画面与表达的质感",
        "可能想从视觉细节中获得感受",
    ),
    "story": (
        "在内容选择上可能容易被叙事吸引",
        "可能需要人物与情境帮助进入内容",
        "在内容里可能看重叙事的连贯与感染力",
        "可能想通过故事接近不同的体验",
    ),
    "concise": (
        "在内容选择上可能偏爱直接切入重点",
        "可能希望快速找到关键信息",
        "在内容里可能看重表达清楚而精练",
        "可能想用较少的信息负担抓住要点",
    ),
    "exploration": (
        "在内容选择上可能愿意接触新视角",
        "可能希望持续接触不熟悉的想法",
        "在内容里可能看重视角的多样性",
        "可能想扩展已有的理解边界",
    ),
}


class SupportsCoreMemoryTask(Protocol):
    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        inject_core_memory: bool = True,
    ) -> LLMResponse: ...


class SoulProfileBuildError(Exception):
    """Raised when soul-profile generation fails or returns invalid data."""


class _MissingInformationPreferencesError(SoulProfileBuildError):
    """Free-model output supplied no usable evidence for the initial profile."""


def _has_portrait(payload: Mapping[str, object]) -> bool:
    """Apply the existing 30–500 character profile contract to candidate JSON objects."""
    portrait = payload.get("personality_portrait")
    return isinstance(portrait, str) and 30 <= len(portrait.strip()) <= 500


def _mbti_number(raw: object, default: float) -> float:
    """Avoid treating non-numeric values or infinity as confident evidence."""
    value = finite_model_number(raw)
    if value is not None:
        return value
    logger.warning("Invalid numeric MBTI field, using %s", default)
    return default


# Init history sampling (2026-07-26). The profile builder used to feed the LLM
# the first N rows of history — titles[:100], contexts[:100], recent/older[:50]
# — i.e. whatever the fetch happened to return first. On a real account that is
# the newest slice only: with 1000 rows of history the model saw ~100 and every
# long-standing interest older than that window was invisible, no matter how
# strongly the user had engaged with it.
#
# Selection now mirrors what the incremental path already believes:
#   * weight  — the same satisfaction semantics preference analysis uses
#               (explicit interaction > finished watch > bounced), so a
#               collected/liked item outranks a 10-second bounce.
#   * spread  — history is bucketed by time and every bucket gets a quota, so
#               the profile covers the whole span instead of the newest tail.
# Rows without usable timestamps keep arrival order (degrade, never drop).
_HISTORY_TIME_BUCKETS = 6
# Prompt budget: ~100 rows of titles+contexts is what the previous slicing
# already cost, so this keeps token spend flat while changing *which* rows.
_HISTORY_SAMPLE_LIMIT = 100
# Share of the budget held for explicit interactions before time bucketing.
# 0.4 leaves the majority to time coverage while guaranteeing that a burst
# of collects is never scheduled away by other buckets' quotas.
_HISTORY_STRONG_RESERVE = 0.4
_STRONG_HISTORY_WEIGHT = 3.0
# Explicit acts of intent. Kept in sync with cognition_cycle's strong-signal
# notion: these are the events a user had to choose to perform.
_STRONG_HISTORY_EVENTS = frozenset(
    {"favorite", "like", "coin", "feedback", "comment", "reply", "danmaku", "collect"}
)


def _history_timestamp(item: dict[str, Any]) -> float:
    """Best-effort epoch seconds for a history row (0.0 when unknown).

    The metadata reader is shared with the event layer so every interaction-time
    key (``view_at`` / ``fav_time`` / ``mtime`` / ``watched_at`` /
    ``interaction_time`` / ``starred_at``) buckets identically — a row was
    falling out of the time buckets whenever its producer picked a different
    key name.
    """
    from openbiliclaw.sources.event_format import parse_event_timestamp

    raw_metadata = item.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    parsed = parse_event_timestamp(metadata)
    if parsed is not None:
        return parsed.timestamp()
    for value in (
        item.get("view_at"),
        # Favourites timestamp themselves with fav_time; without it every
        # favourite would look undated and fall out of the time bucketing that
        # keeps early behaviour represented.
        item.get("fav_time"),
        # Follows date themselves with Bilibili's mtime. A creator row without
        # it was undated and dropped out of the time buckets, which is how a
        # years-old following list came to look like one day of activity.
        item.get("mtime"),
        item.get("timestamp"),
        metadata.get("timestamp"),
        metadata.get("view_at"),
        metadata.get("fav_time"),
        metadata.get("mtime"),
    ):
        if isinstance(value, bool) or value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number) or number <= 0:
            continue
        # Extension events arrive in epoch milliseconds; history rows in seconds.
        return number / 1000.0 if number > 1e11 else number
    return 0.0


def _eligible_for_title_grounding(item: dict[str, Any]) -> bool:
    """Exclude actions whose meaning would be lost in a bare list of titles."""
    kind = event_type_of(item)
    if kind in {"dislike", "dismiss", "retraction"}:
        return False
    metadata = event_metadata(item)
    if metadata.get("retracted") or metadata.get("discounted_by_confusion"):
        return False
    if item.get("inferred_satisfaction") == "negative":
        return False
    if kind in {"feedback", "click"}:
        category, _ = classify_event_satisfaction(
            {**item, "event_type": kind, "metadata": metadata}
        )
        if kind == "feedback":
            # A dismissal, comment or withdrawal is not an endorsement.
            return category == "positive"
        return category != "negative"
    return True


def _feedback_action(item: dict[str, Any]) -> str:
    """Recover the content action when a producer recorded generic feedback."""
    metadata = event_metadata(item)
    category, reason = classify_event_satisfaction(
        {**item, "event_type": "feedback", "metadata": metadata}
    )
    if reason == "retraction":
        return "retraction"
    if reason == "explicit_negative":
        return "dislike"
    if category == "positive":
        return "like"
    kind = str(metadata.get("feedback_type") or "").strip().lower()
    return kind if kind in {"dismiss", "comment"} else "feedback"


def _history_context(item: dict[str, Any]) -> str:
    """Render one action while preserving source wording, notes and corrections."""
    from openbiliclaw.sources.event_format import (
        RETRACTION_RENDER_MARKER,
        SOURCE_BILIBILI,
        format_event_context,
    )

    kind = event_type_of(item) or "view"
    action = _feedback_action(item) if kind == "feedback" else kind
    metadata = event_metadata(item)
    platform = event_source_platform(item)
    if not platform and kind != "feedback":
        platform = SOURCE_BILIBILI  # Raw Bilibili history predates source attribution.
    title = str(item.get("title") or "").strip()
    context = str(item.get("context") or "").strip()
    if not context:
        if not title:
            return ""
        author = (
            str(item.get("author_name") or "").strip()
            or str(item.get("author") or "").strip()
            or str(item.get("up_name") or "").strip()
            or str(metadata.get("author", "") or metadata.get("up_name", "") or "").strip()
        )
        context = format_event_context(
            event_type=action, source_platform=platform, title=title, author=author
        )
    elif action != kind and action != "retraction":
        # The API supplies an action and possibly a note. CLI / chat can
        # supply just the generic prefix. Never substitute inside a title.
        generic = format_event_context(event_type=kind, source_platform=platform, title=title)
        if context.startswith(generic):
            specific = format_event_context(
                event_type=action, source_platform=platform, title=title
            )
            context = specific + context[len(generic) :]

    if action == "retraction" or metadata.get("retracted"):
        marker = RETRACTION_RENDER_MARKER
    elif metadata.get("discounted_by_confusion"):
        marker = "(因误判降权)"
    else:
        return context
    return context if context.endswith(marker) else context + marker


def _history_weight(item: dict[str, Any]) -> float:
    """How representative this row is of the user, not how recent it is."""
    item = normalize_ledger_view(item)
    raw_metadata = item.get("metadata")
    metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
    event_type = str(item.get("event_type", "") or "").strip().lower()
    if event_type in _STRONG_HISTORY_EVENTS:
        return 3.0

    def _number(*candidates: object) -> float:
        for value in candidates:
            if isinstance(value, bool) or not isinstance(value, int | float | str):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                return number
        return 0.0

    duration = _number(item.get("duration"), metadata.get("video_duration_seconds"))
    watched = _number(item.get("watch_seconds"), metadata.get("watch_seconds"))
    if duration <= 0 or watched <= 0:
        return 1.0  # unknown completion — treat as an ordinary view
    ratio = watched / duration
    if ratio >= 0.8:
        return 2.0
    if ratio >= 0.3:
        return 1.0
    return 0.3  # bounced: still evidence, just weak


def _has_explicit_history_action(item: dict[str, Any]) -> bool:
    """Require an active and identifiable interaction for a reserved slot."""
    kind = event_type_of(item)
    if kind not in _STRONG_HISTORY_EVENTS and kind != "dislike":
        return False
    metadata = event_metadata(item)
    if metadata.get("retracted") or metadata.get("discounted_by_confusion"):
        return False
    if kind == "feedback" and _feedback_action(item) not in {"like", "dislike"}:
        return False
    return bool(str(item.get("title") or "").strip())


def _history_content_key(item: dict[str, Any]) -> tuple[str, str] | None:
    """Only a stable, platform-scoped identifier can establish a repeat."""
    platform = event_source_platform(item)
    value = item.get("content_id") or event_metadata(item).get("content_id")
    if not platform or platform == "unknown" or not isinstance(value, str):
        return None
    content_id = value.strip()
    return (platform, content_id) if content_id else None


def _uncorrected_dislike(votes: list[tuple[dict[str, Any], bool]]) -> bool:
    """Require a demonstrably later like to clear a dislike in title-only evidence."""
    if not any(negative for _, negative in votes):
        return False
    if all(negative for _, negative in votes):
        return True
    # Prefer the time the user acted, including when imports arrive in reverse.
    now = datetime.now(UTC)
    dated = [
        (when, negative)
        for row, negative in votes
        if event_metadata(row).get(TIME_QUALITY_METADATA_KEY) in (None, "", TIME_QUALITY_SOURCE)
        if (when := event_source_time(row, not_after=now)) is not None
    ]
    if len(dated) == len(votes):
        return max(dated)[1]
    # Local feedback may lack source times. Use the same ledger order as
    # negative exemplars, never the order a caller supplied the history in.
    ledger = [
        (created, number, negative)
        for row, negative in votes
        if event_type_of(row) == "feedback"
        and not is_snapshot_event(row)
        and isinstance((created := row.get("created_at")), str)
        and created
        and type(number := row.get("id")) is int
        and number > 0
    ]
    return len(ledger) != len(votes) or max(ledger)[2]


def _title_grounding_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep a rejected item out of a title list that loses action direction."""
    votes: dict[tuple[str, str], list[tuple[dict[str, Any], bool]]] = {}
    eligible: list[dict[str, Any]] = []
    for row in history:
        metadata = event_metadata(row)
        if metadata.get("profile_inactive"):
            continue
        if "metadata" in row and not isinstance(row["metadata"], dict):
            row = {**row, "metadata": metadata}
        if _eligible_for_title_grounding(row):
            eligible.append(row)
        kind = event_type_of(row)
        if kind not in {"feedback", "like", "dislike"} or not eligible_for_profile_history(row):
            continue
        action = _feedback_action(row) if kind == "feedback" else kind
        if action not in {"like", "dislike"}:
            continue
        if metadata.get("retracted") or metadata.get("discounted_by_confusion"):
            continue
        if key := _history_content_key(row):
            votes.setdefault(key, []).append((row, action == "dislike"))
    rejected = {key for key, rows in votes.items() if _uncorrected_dislike(rows)}
    if not rejected:
        return eligible

    kept: list[dict[str, Any]] = []
    for row in eligible:
        if _history_content_key(row) not in rejected:
            kept.append(row)
        elif event_type_of(row) in {"dialogue", "search", "comment", "reply", "danmaku"}:
            # The user's words remain evidence independent of the title.
            kept.append({**row, "title": ""})
    return kept


def _is_passive_history_view(item: dict[str, Any]) -> bool:
    """Protect measured engagement alongside deliberate acts and authored words."""
    kind = event_type_of(item) or "view"
    if kind not in {"view", "click"} or item.get("inferred_satisfaction") == "positive":
        return False
    category, _ = classify_event_satisfaction(
        {**item, "event_type": kind, "metadata": event_metadata(item)}
    )
    return category != "positive"


def _sample_in_arrival_order(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Keep the original prefix except where passive views can yield to explicit intent."""
    prefix = items[:limit]
    reserve = int(limit * _HISTORY_STRONG_RESERVE)
    needed = reserve - sum(_has_explicit_history_action(item) for item in prefix)
    if needed <= 0:
        return prefix
    replaceable = []
    seen = set()
    for i, item in enumerate(prefix):
        if _is_passive_history_view(item):
            replaceable.append(i)
        elif event_type_of(item) != "dialogue":
            seen.add(_history_content_key(item))
    needed = min(needed, len(replaceable))
    if not needed:
        return prefix
    extra: list[dict[str, Any]] = []
    for i in range(limit, len(items)):
        if _has_explicit_history_action(items[i]):
            extra.append(items[i])
            if len(extra) == needed:
                break
    if not extra:
        return prefix
    # Mark later passive repeats, including views of an item whose explicit
    # action just entered the sample. Two titles alone cannot prove identity.
    seen.update(_history_content_key(item) for item in extra)
    repeats: set[int] = set()
    for i in replaceable:
        key = _history_content_key(prefix[i])
        if key is not None:
            if key in seen:
                repeats.add(i)
            seen.add(key)
    replaceable.sort(key=lambda i: (i not in repeats, _history_weight(prefix[i]), -i))
    removed = set(replaceable[: len(extra)])
    return [item for i, item in enumerate(prefix) if i not in removed] + extra


def _sample_representative(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Pick ``limit`` rows spread across time, preferring representative ones.

    Two passes, because time coverage and representativeness genuinely compete:
    a burst of collects inside one week would otherwise be crowded out by the
    per-bucket quota of every other week.

    1. Reserve up to ``_HISTORY_STRONG_RESERVE`` of the budget for explicit acts
       of intent (collect / like / coin ...). Those are rows the user chose to
       perform; losing them to a scheduling rule is the same class of bug as
       burying confusions under high-confidence hypotheses.
    2. Spend the rest bucketed by time so long-standing interests survive a
       recent binge.

    Returns rows in chronological order so the model reads a coherent stream.
    Falls back to arrival order when there is not enough time signal to bucket.
    """
    if limit <= 0 or len(items) <= limit:
        return list(items)
    timestamps = [_history_timestamp(item) for item in items]
    if sum(ts > 0 for ts in timestamps) * 2 < len(items):
        return _sample_in_arrival_order(items, limit)

    # Select input positions, not object identities. Equal timestamps keep
    # the caller's order even when the same mapping occurs more than once.
    ordered = sorted(range(len(items)), key=timestamps.__getitem__)
    weights = [_history_weight(item) for item in items]
    reserve = int(limit * _HISTORY_STRONG_RESERVE)
    strong = [i for i in ordered if weights[i] >= _STRONG_HISTORY_WEIGHT]
    chosen = set(strong[:reserve])
    seen = {_history_content_key(items[i]) for i in chosen}

    def take(indices: list[int], quota: int) -> None:
        if quota <= 0 or not indices:
            return
        ranked = sorted(indices, key=weights.__getitem__, reverse=True)
        cutoff = weights[ranked[min(quota, len(ranked)) - 1]]
        deferred: list[int] = []
        for i in ranked:
            if not quota or weights[i] < cutoff:
                break
            key = _history_content_key(items[i])
            # Only the tied rows at the quota boundary compete. Keep stronger
            # interactions, and backfill repeats before accepting weaker ones.
            if (
                weights[i] == cutoff
                and key is not None
                and key in seen
                and _is_passive_history_view(items[i])
            ):
                deferred.append(i)
                continue
            chosen.add(i)
            seen.add(key)
            quota -= 1
        chosen.update(deferred[:quota])

    remaining = [i for i in ordered if i not in chosen]
    buckets: list[list[int]] = [[] for _ in range(_HISTORY_TIME_BUCKETS)]
    for position, i in enumerate(remaining):
        buckets[position * _HISTORY_TIME_BUCKETS // len(remaining)].append(i)
    for j, bucket in enumerate(buckets):
        take(bucket, (limit - len(chosen)) // (_HISTORY_TIME_BUCKETS - j))
    if len(chosen) < limit:
        take([i for i in remaining if i not in chosen], limit - len(chosen))
    return [items[i] for i in ordered if i in chosen]


@dataclass
class ProfileBuilder:
    """Generate an initial soul profile from history and preference context."""

    registry: SupportsCoreMemoryTask
    # Free-text reply-style instruction (issue #255), injected into the
    # profile prompt's tone block. Empty (default) is byte-identical.
    reply_style: str = ""

    def __post_init__(self) -> None:
        if not hasattr(self.registry, "complete_structured_task"):
            raise TypeError("ProfileBuilder requires a service with complete_structured_task().")

    async def build(
        self,
        *,
        history: list[dict[str, Any]],
        preference: dict[str, Any],
        awareness_notes: list[dict[str, Any]],
        active_insights: list[dict[str, Any]],
    ) -> SoulProfile:
        from openbiliclaw.llm.sponsored_adapter import uses_sponsored_route

        source_grounding = uses_sponsored_route(self.registry, "soul.profile_build")
        if source_grounding:
            # Only this route reduces content actions to index + title.
            # Filter before sampling and use the same list for validation
            # and compact retry, so source_index always means the same thing.
            history = _title_grounding_history(history)
        history_summary = self._summarize_history(history)
        try:
            return await self._build_from_summary(
                history_summary=history_summary,
                source_grounding=source_grounding,
                preference=preference,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
            )
        except SoulProfileBuildError as exc:
            # Less history can repair a size or response-format problem,
            # never an unavailable route, credentials or quota. Only look at
            # provider causes, not arbitrary words in model output.
            if exc.__cause__ is not None and blocks_structured_repair(exc.__cause__):
                raise
            # Only rows eligible for the portrait can justify a size retry.
            evidence_count = history_summary["count"]
            if (
                not preference
                and isinstance(evidence_count, int)
                and evidence_count < _HISTORY_SAMPLE_LIMIT
                and not isinstance(exc, _MissingInformationPreferencesError)
            ):
                raise
            logger.warning(
                "soul profile build failed; retrying with compact history summary",
                exc_info=True,
            )
            return await self._build_from_summary(
                history_summary=self._compact_history_summary(
                    history_summary,
                    original_count=len(history),
                    preserve_sources=(
                        isinstance(exc, _MissingInformationPreferencesError) or source_grounding
                    ),
                ),
                source_grounding=source_grounding,
                preference=preference,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
            )

    async def _build_from_summary(
        self,
        *,
        history_summary: dict[str, object],
        source_grounding: bool,
        preference: dict[str, Any],
        awareness_notes: list[dict[str, Any]],
        active_insights: list[dict[str, Any]],
    ) -> SoulProfile:
        # User confirmation is evidence; model confidence or auto-validation
        # alone is not. Preserve this distinction on history-free rebuilds.
        confirmed = [
            str(item["hypothesis"]).strip()
            for item in active_insights
            if item.get("user_verdict") == "confirmed"
            and isinstance(item.get("hypothesis"), str)
            and str(item["hypothesis"]).strip()
        ]
        history_summary = {**history_summary, "confirmed_self_descriptions": confirmed}
        personal_evidence = bool(history_summary.get("authored_expressions") or confirmed)
        passive_grounding = source_grounding and not personal_evidence
        if passive_grounding and not history_summary.get("titles"):
            # This route accepts only choices citing a visible title. With
            # zero choices the existing neutral projection is deterministic.
            neutral: dict[str, object] = {}
            self._apply_information_profile(
                neutral, history_summary, personal_evidence=False, require_evidence=True
            )
            return self._assemble_profile(neutral, awareness_notes, active_insights)

        raw_mix = preference.get("source_platform_mix") if isinstance(preference, dict) else None
        source_mix = raw_mix if isinstance(raw_mix, dict) and raw_mix else None
        messages = build_soul_profile_prompt(
            history_summary=history_summary,
            preference_summary=preference,
            recent_awareness=build_profile_rebuild_awareness(awareness_notes),
            active_insights=build_profile_rebuild_insights(active_insights),
            tone_profile=build_tone_profile(
                profile=None,
                preference_summary=preference,
                recent_feedback=[],
            ),
            source_platform_mix=source_mix,
            reply_style=self.reply_style,
            passive_grounding=passive_grounding,
            authored_grounding=source_grounding and personal_evidence,
        )
        try:
            complete_structured = self.registry.complete_structured_task
            task_options = without_core_memory_kwargs(complete_structured)
            if source_grounding and call_accepts_keyword(complete_structured, "reasoning_effort"):
                task_options["reasoning_effort"] = ""
            response = await complete_structured(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=2048 if source_grounding else DEFAULT_STRUCTURED_MAX_TOKENS,
                caller="soul.profile_build",
                temperature=0.5,
                **task_options,
            )
        except (LLMProviderError, LLMServiceError) as exc:
            raise SoulProfileBuildError(str(exc)) from exc
        payload = (
            self._parse_passive_choices(response.content)
            if passive_grounding
            else self._parse_response(response.content)
        )
        if not personal_evidence and not passive_grounding:
            # Consumption does not establish social behaviour or identity.
            mbti = payload.get("mbti")
            if isinstance(mbti, dict) and isinstance(mbti.get("dimensions"), dict):
                mbti["confidence"] = min(
                    float(mbti.get("confidence", 0.0)), _MBTI_WEAK_CONFIDENCE_CAP
                )
                ei = mbti["dimensions"].get("EI")
                if isinstance(ei, dict):
                    ei["strength"] = 0.5
                self._normalize_mbti_payload(payload)
        if source_grounding or response.provider in {"sponsored", "siliconflow_free"}:
            self._apply_information_profile(
                payload,
                history_summary,
                personal_evidence=personal_evidence,
                require_evidence=source_grounding,
            )
            if passive_grounding:
                self._validate_payload(payload)
        return self._assemble_profile(payload, awareness_notes, active_insights)

    def _assemble_profile(
        self,
        payload: dict[str, object],
        awareness_notes: list[dict[str, Any]],
        active_insights: list[dict[str, Any]],
    ) -> SoulProfile:
        """Carry the same cognition and source references into every snapshot."""
        profile = SoulProfile(
            personality_portrait=str(payload.get("personality_portrait", "")),
            core_traits=self._as_str_list(payload.get("core_traits")),
            cognitive_style=self._as_str_list(payload.get("cognitive_style")),
            motivational_drivers=self._as_str_list(payload.get("motivational_drivers")),
            current_phase=str(payload.get("current_phase", "")),
            values=self._as_str_list(payload.get("values")),
            life_stage=str(payload.get("life_stage", "")),
            deep_needs=self._as_str_list(payload.get("deep_needs")),
            # The summary API reads the soul snapshot. Passing cognition only
            # into the prompt left these sections empty until the next cycle.
            # Match the existing cognition-sync display windows (8 / 6).
            recent_awareness=[
                awareness_note_from_dict(note)
                for note in awareness_notes
                if str(note.get("observation", "")).strip()
            ][-8:],
            active_insights=[
                insight_hypothesis_from_dict(insight)
                for insight in active_insights
                if str(insight.get("hypothesis", "")).strip()
                and insight.get("user_verdict") != "rejected"
            ][-6:],
        )
        # Attach raw MBTI data so OnionProfile.from_legacy() can pick it up
        profile._raw_mbti = payload.get("mbti")  # type: ignore[attr-defined]
        return profile

    @staticmethod
    def _apply_information_profile(
        payload: dict[str, object],
        history_summary: dict[str, object],
        *,
        personal_evidence: bool,
        require_evidence: bool,
    ) -> None:
        """Project source-validated information choices into tentative layers."""
        titles = history_summary.get("titles")
        source_titles = {str(t) for t in titles} if isinstance(titles, list) else set()
        preferences = payload.get("information_preferences")
        kinds: list[str] = []
        if isinstance(preferences, list):
            for entry in preferences:
                if not isinstance(entry, dict):
                    continue
                kind, evidence = entry.get("kind"), entry.get("evidence")
                source_index = entry.get("source_index")
                has_source = (
                    isinstance(titles, list)
                    and type(source_index) is int
                    and 0 <= source_index < len(titles)
                ) or (isinstance(evidence, str) and evidence in source_titles)
                if isinstance(kind, str) and kind in _INFORMATION_PREFERENCES and has_source:
                    if kind not in kinds:
                        kinds.append(kind)
                else:
                    logger.warning(
                        "soul profile: ignored information preference without valid source/kind"
                    )
        # Three distinct supported choices bound the initial hypothesis set;
        # this mirrors the free-model prompt contract, not a confidence cutoff.
        kinds = kinds[:3]
        if not personal_evidence:
            payload["life_stage"] = "暂无明确自述"
            payload["mbti"] = {"type": "", "confidence": 0.0, "dimensions": {}}
        if not kinds:
            if require_evidence and titles:
                raise _MissingInformationPreferencesError(
                    "LLM returned no source-grounded information preferences; "
                    "cannot save a complete initial profile."
                )
            if not personal_evidence:
                for name in (
                    "core_traits",
                    "deep_needs",
                    "values",
                    "motivational_drivers",
                    "cognitive_style",
                ):
                    payload[name] = []
                payload["current_phase"] = "暂无明确自述"
                payload["personality_portrait"] = (
                    "目前我主要了解你的内容选择，现有线索还不足以判断你的性格和生活经历。"
                    "我会继续整理你的信息偏好，也欢迎你用自己的话补充或纠正这个初步印象。"
                )
            return
        supported = [_INFORMATION_PREFERENCES[kind] for kind in kinds]
        for index, name in enumerate(
            ("core_traits", "deep_needs", "values", "motivational_drivers")
        ):
            if not personal_evidence or not payload.get(name):
                payload[name] = [
                    _INFORMATION_PROFILE_SEEDS[kind][index] + "（内容侧初步推测，待确认）"
                    for kind in kinds
                ]
        if not personal_evidence or not payload.get("cognitive_style"):
            payload["cognitive_style"] = supported
        if not personal_evidence or payload.get("current_phase") in (
            None,
            "",
            "暂无明确自述",
            "还在根据最近的行为信号整理当前阶段。",
        ):
            payload["current_phase"] = (
                "从已有内容选择看，你可能更关注"
                + "、".join(supported)
                + "；这是内容侧的初步观察，待确认，不代表现实生活阶段或兴趣变化。"
            )
        if not personal_evidence:
            payload["personality_portrait"] = (
                "从你关注的内容看，你可能更喜欢" + "、".join(supported) + "。"
                "下面的特质、需求与价值偏好是内容侧的初步推测，仍待你确认；"
                "你的实际生活经历和个性还需要听你自己说。"
            )

    @staticmethod
    def _compact_history_summary(
        history_summary: dict[str, object],
        *,
        original_count: int,
        preserve_sources: bool = False,
    ) -> dict[str, object]:
        """Build a low-risk retry summary that avoids raw titles/contexts."""
        raw_count = history_summary.get("count")
        count = (
            raw_count
            if isinstance(raw_count, int) and not isinstance(raw_count, bool)
            else original_count
        )
        compact: dict[str, object] = {
            "count": count,
            "fallback": "history omitted after profile-build retry",
            "fallback_hint": (
                "原始 history_summary 在画像生成时触发了模型安全/格式失败。"
                "本次重试只使用结构化 preference_summary、来源分布、"
                "awareness 和 insight 来生成人格画像。"
            ),
        }
        for key in ("favorites_summary", "following_summary"):
            value = history_summary.get(key)
            if isinstance(value, str) and value.strip():
                compact[f"{key}_present"] = True
        # Keep a small source set for the free model's source_index contract.
        # Omitting every title made the retry incapable of grounding any field.
        titles = history_summary.get("titles")
        if preserve_sources and isinstance(titles, list):
            compact["titles"] = titles[:12]
        compact["authored_expressions"] = history_summary.get("authored_expressions", [])
        return compact

    def _parse_passive_choices(self, content: str) -> dict[str, object]:
        """Read whole citations only. All portrait fields are written locally."""
        result = extract_llm_json_groups_with_stats(
            content,
            group_keys=("information_preferences",),
            item_predicate=lambda obj: isinstance(obj.get("information_preferences"), list),
        )
        if result.payload is not None:
            if result.salvaged:
                logger.warning(
                    "Recovered complete portrait choices, discarded %d damaged entries",
                    result.dropped_count,
                )
            return {"information_preferences": result.payload["information_preferences"]}
        # Older providers sometimes wrap a full portrait in "profile" or
        # "soul_profile". Never use tolerant repair on a partial source index.
        if parse_complete_llm_json_object(content) is None:
            raise SoulProfileBuildError("LLM returned invalid JSON for title-only soul profile.")
        return self._parse_response(content)

    def _parse_response(self, content: str) -> dict[str, object]:
        if not content.strip():
            raise SoulProfileBuildError("LLM returned an empty soul profile.")
        parsed = parse_llm_json_tolerant(content)
        if isinstance(parsed, list):
            # The service contracts for one person. Do not extract an
            # arbitrary portrait from an array of answers.
            raise SoulProfileBuildError("LLM soul profile response must be a JSON object.")
        if parsed is None or not _has_portrait(parsed):
            # A prose prefix, echoed schema or provider wrapper can precede a
            # usable answer. If no such answer exists, retain the original
            # validation diagnostic instead of reporting generic invalid JSON.
            recovered = extract_llm_json_object(
                content, wrapper_keys=("profile", "soul_profile"), item_predicate=_has_portrait
            )
            if recovered is not None:
                parsed = recovered
        if parsed is None:
            exc = ValueError("unrecoverable JSON")
            logger.error(
                "%s",
                format_parse_failure(content, exc, label="soul profile"),
            )
            raise SoulProfileBuildError(
                f"LLM returned invalid JSON for soul profile (raw_len={len(content.strip())})"
            )
        payload: dict[str, object] = {key: value for key, value in parsed.items()}
        payload = self._normalize_payload(payload)
        self._validate_payload(payload)
        return payload

    def _normalize_payload(self, payload: dict[str, object]) -> dict[str, object]:
        optional_list_fields = (
            "core_traits",
            "cognitive_style",
            "motivational_drivers",
            "values",
            "deep_needs",
        )
        defaulted: list[str] = []
        for field in optional_list_fields:
            if field not in payload:
                payload[field] = []
                defaulted.append(field)
                continue
            value = payload[field]
            if isinstance(value, list):
                continue
            if isinstance(value, str) and value.strip():
                payload[field] = [value.strip()]
            else:
                payload[field] = []
            defaulted.append(field)

        if not isinstance(payload.get("life_stage"), str):
            payload["life_stage"] = ""
            defaulted.append("life_stage")
        phase = payload.get("current_phase")
        if not isinstance(phase, str) or not phase.strip():
            payload["current_phase"] = "还在根据最近的行为信号整理当前阶段。"
            defaulted.append("current_phase")
        self._normalize_mbti_payload(payload)

        if defaulted:
            logger.warning(
                "LLM soul profile response missing/invalid optional fields; defaulted fields: %s",
                ", ".join(defaulted),
            )
        return payload

    @staticmethod
    def _normalize_mbti_payload(payload: dict[str, object]) -> None:
        """Make ``mbti.type`` agree with the dimension strengths it ships with.

        Two failure modes were observed on a real account: the model emitted a
        type letter on a dimension that sat at 0.55 (a dead-zone coin flip), and
        its ``type`` string could disagree with its own ``dimensions[].pole``.
        Downstream surfaces (portrait page, dialogue) trust ``type``, so the two
        must never drift apart.

        Normalization only clamps and reconciles — it never invents a pole and
        never flips a letter. Weak dimensions are surfaced instead: confidence
        is capped and a WARNING is logged so the caller can see that the letter
        rests on thin evidence.
        """
        raw = payload.get("mbti")
        if not isinstance(raw, dict):
            payload.pop("mbti", None)
            return
        raw_dimensions = raw.get("dimensions")
        dimensions: dict[str, dict[str, object]] = {}
        strengths: dict[str, float] = {}
        axes = ("EI", "SN", "TF", "JP")
        if isinstance(raw_dimensions, dict):
            for axis in axes:
                entry = raw_dimensions.get(axis)
                if not isinstance(entry, dict):
                    continue
                pole = str(entry.get("pole") or "").strip().upper()
                allowed = _MBTI_POLES[axis]
                if pole not in allowed:
                    logger.warning(
                        "soul profile mbti: dropping %s dimension with invalid pole %r", axis, pole
                    )
                    continue
                strength = _mbti_number(entry.get("strength", 0.5), 0.5)
                # A "pole strength" below 0.5 is self-contradictory (it would
                # argue for the other pole); 1.0 is the ceiling by schema.
                clamped = round(min(1.0, max(0.5, strength)), 4)
                dimensions[axis] = {"pole": pole, "strength": clamped}
                strengths[axis] = clamped

        raw_type = raw.get("type")
        declared = raw_type.strip().upper() if isinstance(raw_type, str) else ""
        derived = "".join(str(dimensions[axis]["pole"]) for axis in axes if axis in dimensions)
        if dimensions and derived != declared:
            logger.warning(
                "soul profile mbti: declared type %r disagrees with dimension poles %r; "
                "using the dimensions",
                declared,
                derived,
            )
            declared = derived

        confidence = _mbti_number(raw.get("confidence", 0.0), 0.0)
        # Calibration (reopen on any provider/model swap): 0.60 is the first
        # strength at which a pole is meaningfully off the midpoint. Anything
        # below it is a coin flip with a decimal point, so the whole type must
        # not be reported as confident.
        weak = sorted(
            axis for axis, strength in strengths.items() if strength < _MBTI_WEAK_DIMENSION_STRENGTH
        )
        if weak:
            confidence = min(confidence, _MBTI_WEAK_CONFIDENCE_CAP)
            logger.warning(
                "soul profile mbti: dimensions %s sit below %.2f strength; "
                "capping confidence at %.2f (declared %r)",
                ", ".join(weak),
                _MBTI_WEAK_DIMENSION_STRENGTH,
                _MBTI_WEAK_CONFIDENCE_CAP,
                declared,
            )

        normalized: dict[str, object] = {
            "type": declared,
            "confidence": round(min(1.0, max(0.0, confidence)), 4),
            "dimensions": dimensions,
        }
        inferred_from = raw.get("inferred_from")
        if isinstance(inferred_from, list):
            normalized["inferred_from"] = ProfileBuilder._as_str_list(inferred_from)
        payload["mbti"] = normalized

    def _validate_payload(self, payload: Mapping[str, object]) -> None:
        if "personality_portrait" not in payload:
            raise SoulProfileBuildError(
                "LLM soul profile response is missing fields: personality_portrait"
            )

        portrait = payload.get("personality_portrait")
        if not isinstance(portrait, str):
            raise SoulProfileBuildError("LLM soul profile portrait must be text.")
        if not _has_portrait(payload):
            raise SoulProfileBuildError(
                f"LLM soul profile portrait length out of range "
                f"(got {len(portrait.strip())}, expected 30-500 chars)."
            )

        list_fields = (
            "core_traits",
            "cognitive_style",
            "motivational_drivers",
            "values",
            "deep_needs",
        )
        for field in list_fields:
            if not isinstance(payload.get(field), list):
                raise SoulProfileBuildError(f"LLM soul profile field '{field}' must be a list.")

    @staticmethod
    def _summarize_history(history: list[dict[str, Any]]) -> dict[str, object]:
        # Separate enriched items (favorites/following summaries) from regular history
        regular_items: list[dict[str, Any]] = []
        favorites_summary: str = ""
        following_summary: str = ""
        for item in history:
            # Match the incremental learning gate before rows can take a
            # representative slot or make an incidental author look frequent.
            if not eligible_for_profile_history(item):
                continue
            if item.get("_favorites_summary"):
                favorites_summary = str(item["_favorites_summary"])
            elif item.get("_following_summary"):
                following_summary = str(item["_following_summary"])
            else:
                # Ledger reads supply JSON while live events already carry
                # mappings. Decode once, without changing the source event.
                if "metadata" in item and not isinstance(item["metadata"], dict):
                    item = {**item, "metadata": event_metadata(item)}
                regular_items.append(item)

        # Representative sampling replaces "whatever arrived first". Everything
        # below derives from this sample, so titles / contexts / recent / older
        # all describe the same rows rather than three different prefixes.
        sampled_items = _sample_representative(regular_items, _HISTORY_SAMPLE_LIMIT)
        # A conversation is evidence only through the user's own words. Its
        # title, reply and generated context must not become a watched item.
        content_items = [item for item in sampled_items if event_type_of(item) != "dialogue"]
        titles = [
            title for item in content_items if (title := str(item.get("title") or "").strip())
        ]
        # Extract authors from multiple possible field names
        authors: list[str] = []
        for item in regular_items:  # frequency ranking stays on the full set
            if event_type_of(item) == "dialogue":
                continue
            author = (
                item.get("author_name")
                or item.get("author")
                or item.get("up_name")
                or (item.get("metadata") or {}).get("author", "")
                or (item.get("metadata") or {}).get("up_name", "")
            )
            if author and str(author).strip():
                authors.append(str(author).strip())
        # Deduplicate while preserving order for frequency ranking
        from collections import Counter

        author_counts = Counter(authors)
        top_authors = [name for name, _ in author_counts.most_common(50)]

        # Only source timestamps establish chronology. Keep undated events
        # out of both comparison groups. Equal timestamps stay together.
        contexts = [
            (_history_timestamp(item), str(item.get("title") or "").strip(), line)
            for item in content_items
            if (line := _history_context(item))
        ]
        recent_titles: list[str] = []
        older_titles: list[str] = []
        recent_contexts: list[str] = []
        older_contexts: list[str] = []
        source_times = sorted(timestamp for timestamp, _, _ in contexts if timestamp > 0)
        cutoff_time = (
            source_times[-max(1, math.ceil(len(source_times) * 0.3))] if source_times else None
        )
        for timestamp, title, ctx_line in contexts:
            if timestamp <= 0 or cutoff_time is None:
                continue
            if timestamp >= cutoff_time:
                recent_contexts.append(ctx_line)
                if title:
                    recent_titles.append(title)
            else:
                older_contexts.append(ctx_line)
                if title:
                    older_titles.append(title)

        summary: dict[str, object] = {
            "count": len(regular_items),
            "titles": titles,
            "authors": top_authors,
        }
        # Titles name someone else's content; only typed, user-authored text
        # can supply self-description. Never promote assistant dialogue text.
        expressions = []
        for item in sampled_items:
            metadata = event_metadata(item)
            kind = event_type_of(item)
            text = ""
            if kind == "dialogue":
                text = str(metadata.get("user_message") or "").strip()
            elif kind in {"comment", "reply", "danmaku"}:
                text = str(metadata.get("comment_text") or item.get("comment_text") or "").strip()
            elif kind == "search":
                text = str(metadata.get("query") or item.get("query") or "").strip()
            if text:
                expressions.append(text[:2000])
        summary["authored_expressions"] = expressions
        if len(sampled_items) < len(regular_items):
            summary["sampling_hint"] = (
                f"共 {len(regular_items)} 条历史，抽取 {len(sampled_items)} 条，优先明确互动。"
                "仅在来源时间充足时分时段抽取，不能从排列顺序推断新旧。"
            )
        if contexts:
            summary["contexts"] = [line for _, _, line in contexts]
            summary["contexts_hint"] = (
                "contexts 是 v0.3.22+ 跨源统一的事件自然语言摘要,"
                "每行一个'在 X 平台干了 Y'。优先以 contexts 来理解用户行为,"
                "titles / authors / favorites_summary / following_summary "
                "可作为细化的结构化补充。"
            )
        if recent_titles:
            summary["recent_titles"] = recent_titles
        if recent_contexts:
            summary["recent_contexts"] = recent_contexts
            summary["recent_hint"] = (
                f"recent_contexts 的{len(recent_contexts)}条属于有来源时间的样本中较新的约30%；"
                "相同时间不拆分，未定时事件不参与新旧比较，不代表最近几天。"
            )
        if older_titles:
            summary["older_titles"] = older_titles
        if older_contexts:
            summary["older_contexts"] = older_contexts
        if favorites_summary:
            summary["favorites_summary"] = favorites_summary
        if following_summary:
            summary["following_summary"] = following_summary
        return summary

    @staticmethod
    def _as_str_list(raw_value: object) -> list[str]:
        if not isinstance(raw_value, list):
            return []
        items = model_text_items(raw_value)
        if len(items) != len(raw_value):
            logger.warning("Discarded empty or non-text profile entries")
        return items
