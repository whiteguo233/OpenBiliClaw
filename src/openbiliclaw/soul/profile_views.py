"""Profile → prompt serialization views (the single serializer façade).

Every function that turns a profile object into prompt-bound text/dict lives
here (spec invariant V1 / CLAUDE.md prompt conventions). Content-pipeline code
in ``discovery`` / ``recommendation`` / ``runtime`` / ``sources`` consumes these
views instead of inventing private serializers; the legacy
``discovery/strategies/_utils.py`` import path re-exports the same objects for
backward compatibility.

The core public structured views:

* :func:`build_profile_summary` — canonical structured profile (portrait
  excluded); every source-platform content prompt feeds on this.
* :func:`compact_content_prompt_profile_summary` — caps a
  ``build_profile_summary`` dict for high-volume content prompts.
* :func:`omit_empty_content_profile_fields` — drops optional placeholders
  on the model wire, without changing the canonical summary.
* :func:`build_query_generation_profile_summary` — query-trimmed taste shape for
  discovery keyword/domain generation (MMR-diversified, embedding-optional).
* :func:`build_cognition_profile_view_v1` — uncapped, deterministic cognition
  projection split into cache-stable soul/preference and volatile context;
  archived positive interests are filtered, and the unbounded
  ``archived_interests`` ledger never reaches a prompt.

This module was carved out of ``discovery/strategies/_utils.py`` verbatim
(Task 5, Wave B of the profile-views plan) — a mechanical move with zero
behaviour change, byte-equivalence-gated by ``tests/test_profile_views.py``.
Two leaf utilities that discovery-side callers still need
(:func:`normalize_match_text`, :func:`_coerce_query_embedding_vector`) live here
too and are re-exported from ``_utils``: the query-generation view depends on
them, and ``soul`` (this layer) must not import ``discovery``.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, TypedDict, runtime_checkable

from openbiliclaw.recommendation.exclusion import DislikeMatcher

if TYPE_CHECKING:
    from collections.abc import Callable

    from openbiliclaw.llm.embedding import PreparedEmbedding
    from openbiliclaw.soul.profile import InterestDomain, InterestTag, OnionProfile, SoulProfile

# Profile-summary truncation caps. Lists are weight-sorted before
# truncation so the strongest interests survive the cut, not whichever
# happened to be listed first.
_INTEREST_DOMAIN_CAP = 128
_SPECIFICS_PER_DOMAIN = 30
_INTEREST_TAG_CAP = 256
# Matches _DISLIKED_TOPICS_STORE_CAP so avoid-topics are NEVER cut from
# prompts: the store predates the recency-ordered union (v0.3.121), so
# legacy entries sit in alphabetical order and any cut below the store
# cap would drop topics by codepoint, not by relevance.
_DISLIKED_TOPICS_CAP = 128
_QUERY_PROFILE_LIST_CAP = 8
_QUERY_INTEREST_DOMAIN_CAP = 16
_QUERY_SPECIFICS_PER_DOMAIN = 8
_QUERY_INTEREST_TAG_CAP = 64
_QUERY_INTEREST_CANDIDATE_POOL_CAP = 128
_QUERY_DISLIKED_TOPICS_CAP = 64
_QUERY_DISLIKED_TOPIC_CANDIDATE_POOL_CAP = 128
_QUERY_SPECULATIVE_INTEREST_CAP = 8
_CONTENT_PROMPT_CORE_CAP = 20
_CONTENT_PROMPT_INTEREST_CAP = 48
# Same 256-tag candidate window used by discovery and live copy before
# the shared matcher. Recheck recall cost when changing embedding models.
CONTENT_INTEREST_POOL_CAP = 256
_CONTENT_PROMPT_DOMAIN_CAP = 32
_CONTENT_PROMPT_SPECIFICS_PER_DOMAIN_CAP = 16
_CONTENT_PROMPT_RECENT_CAP = 12
_CONTENT_PROMPT_EVIDENCE_CAP = 8
_CONTENT_PROMPT_SPECULATION_CAP = 12
_RECENT_CONTEXT_VOLATILE_KEYS = {
    "created_at",
    "date",
    "session_context",
    "session_id",
    "timestamp",
    "updated_at",
}


def normalize_match_text(value: str) -> str:
    """Collapse whitespace and lowercase for fuzzy matching."""
    return re.sub(r"\s+", "", value).strip().lower()


@runtime_checkable
class SupportsIsoformat(Protocol):
    def isoformat(self) -> str: ...


@dataclass(frozen=True)
class _QueryInterestCandidate:
    output: dict[str, object]
    text: str
    category: str
    weight: float
    priority: float
    vector: PreparedEmbedding | None


@dataclass(frozen=True)
class _QueryTextCandidate:
    text: str
    priority: float
    vector: PreparedEmbedding | None


def _format_profile_timestamp(value: object) -> str:
    """Serialize a profile timestamp-like value for JSON prompt summaries."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, SupportsIsoformat):
        return value.isoformat()
    return str(value)


_CHAT_EMPTY_PROFILE = "（尚未建立完整画像）"


@dataclass(frozen=True)
class ChatCoreMemory:
    """Chat core-memory split into a cache-stable prefix + a volatile tail.

    ``stable_block`` (portrait / identity / preference) is byte-stable across
    awareness churn, so it belongs in the system prompt where provider prompt
    caching keys on a byte-identical prefix. ``volatile_block`` (recent
    awareness + active insights) is rewritten every cognition cycle and moves to
    the user message, ahead of the turn content (most-stable-first ordering).
    """

    stable_block: str
    volatile_block: str


# Profile storage repeats the full interest tree under ``soul.interest`` even
# though cognition callers send the canonical preference layer beside it.  The
# compact cognition view removes that duplicate and storage-only revision
# markers, but deliberately does not cap active interests, dislikes, evidence,
# or unknown semantic fields.  Lifecycle evidence (state/count/first/last
# evidence times/parent) remains model-visible; it affects confidence and is
# not equivalent to a storage revision timestamp.
_COGNITION_PROFILE_INTERNAL_FIELDS = frozenset(
    {
        "_init_cognition_context",
        "awareness_candidates",
        "created_at",
        "insight_candidates",
        "profile_ready",
        "updated_at",
        "version",
    }
)
_COGNITION_SOUL_DUPLICATE_FIELDS = frozenset(
    {
        "active_insights",
        "interest",
        "preferences",
        "recent_awareness",
    }
)
# Record-level bookkeeping that must never reach a prompt. ``last_decay_at``
# is the incremental weight-decay cursor written by the preference analyzer:
# it changes on every merge, describes storage behaviour rather than user
# behaviour, and would otherwise spend prompt budget and shift the analyzer's
# ``max_prompt_chars`` chunking decision. The lifecycle evidence fields
# (``state`` / ``evidence_count`` / ``last_evidence_at`` / ``parent_topic``)
# stay model-visible on purpose; this one is a storage cursor.
_COGNITION_INTERNAL_RECORD_FIELDS = frozenset({"last_decay_at"})
# Lifecycle ledger collections that stay out of every prompt payload while
# remaining in persisted profile storage. ``archived_interests`` grows without
# bound — every consolidation over-watermark pass and every 12h lifecycle scan
# appends to it and nothing prunes it — so serializing it makes prompt cost a
# function of account age, not of current understanding. On one deployment
# 4,752 entries (~1.6 MB) were re-sent on every awareness/confusion call
# (issue #342: 145 calls / ~103.4M input tokens in 16 hours).
#
# Omitting it loses no behavioural signal: the preference analyzer merges
# against ``archived_interests`` read from *storage* (``_merge_preference_output``)
# and applies alias dedupe + evidence-driven reactivation there. The model's
# input contract never referenced the archive, so the archive is pure payload
# weight for both views.
_PROMPT_EXCLUDED_PREFERENCE_FIELDS = frozenset({"archived_interests"})


def _prompt_interest(item: Mapping[str, object]) -> dict[str, object]:
    return {
        key: value for key, value in item.items() if key not in _COGNITION_INTERNAL_RECORD_FIELDS
    }


def preference_prompt_payload(preference: Mapping[str, object]) -> dict[str, object]:
    """Return the LLM-facing projection of a persisted preference payload.

    Drops storage-only data that no prompt contract reads: the
    ``last_decay_at`` decay cursor on ``interests``, ``state="archived"``
    lifecycle rows inside ``interests``, and the append-only
    ``archived_interests`` ledger. Every remaining field passes through
    unchanged and in its original order, so a payload without those fields
    renders byte-identically. Callers that serialize a preference payload
    outside :func:`build_cognition_profile_view_v1` — notably the legacy JSON
    dumps in ``llm.prompts`` — must run it through this helper first.

    Archived rows stay in storage (the lifecycle design never deletes them) and
    the analyzer merges/reactivates from that stored list, so a prompt does not
    need the tombstone to keep lifecycle semantics (v0.3.236).
    """
    projected = {
        key: value
        for key, value in preference.items()
        if key not in _PROMPT_EXCLUDED_PREFERENCE_FIELDS
    }
    interests = projected.get("interests")
    if not isinstance(interests, list | tuple):
        return projected
    cleaned: list[object] = []
    changed = False
    for item in interests:
        if isinstance(item, Mapping):
            state = str(item.get("state", "") or "").strip().lower()
            if state == "archived":
                # Lifecycle tombstone: persisted history, not live preference.
                changed = True
                continue
            if any(key in item for key in _COGNITION_INTERNAL_RECORD_FIELDS):
                item = _prompt_interest(item)
                changed = True
        cleaned.append(item)
    if not changed:
        return projected
    projected["interests"] = cleaned
    return projected


def legacy_cognition_soul_view(
    soul_profile: Mapping[str, object], preference_summary: Mapping[str, object]
) -> dict[str, object]:
    """Keep independent profile evidence beside the projected preference block.

    Legacy cognition reads both a persisted soul snapshot and the current
    preference layer. Omit only known mirrors. A different order, weight,
    source, or an additional record field makes the snapshot independent.
    """
    view = dict(soul_profile)
    flat = view.get("preferences")
    if isinstance(flat, dict):
        projected = preference_prompt_payload(flat)
        for key in ("favorite_up_users", "disliked_topics", "interests"):
            rows = projected.get(key)
            current = preference_summary.get(key)
            if (
                isinstance(rows, list)
                and rows
                and rows == current
                # Equality alone can conflate booleans and numeric weights.
                and json.dumps(rows, ensure_ascii=False) == json.dumps(current, ensure_ascii=False)
            ):
                del projected[key]
        view["preferences"] = projected

    interest = view.get("interest")
    if isinstance(interest, dict):
        tree = dict(interest)
        authors = preference_summary.get("favorite_up_users")
        if (
            isinstance(authors, list)
            and authors
            and all(isinstance(name, str) for name in authors)
            and authors == tree.get("favorite_up_users")
        ):
            del tree["favorite_up_users"]
        topics = preference_summary.get("disliked_topics")
        # Exact mirror of OnionProfile.populate_from_flat_preference().
        # 0.9 is the synthetic import weight, never a confidence cutoff.
        if (
            isinstance(topics, list)
            and topics
            and all(isinstance(name, str) for name in topics)
            and tree.get("dislikes")
            == [
                {
                    "domain": name,
                    "weight": 0.9,
                    "specifics": [],
                    "first_seen": "",
                    "last_seen": "",
                    "source": "",
                }
                for name in topics
            ]
        ):
            del tree["dislikes"]
        view["interest"] = tree
    return view


def _cognition_value_is_empty(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, (list, tuple, dict)) and not value


def _cognition_profile_value(value: object) -> object:
    if isinstance(value, Mapping):
        return _cognition_profile_mapping(value, omit=_COGNITION_INTERNAL_RECORD_FIELDS)
    if isinstance(value, list | tuple):
        projected: list[object] = []
        for item in value:
            if _cognition_value_is_empty(item):
                continue
            detached = _cognition_profile_value(item)
            if not _cognition_value_is_empty(detached):
                projected.append(detached)
        return projected
    return value


def _cognition_profile_mapping(
    value: Mapping[str, object],
    *,
    omit: frozenset[str] = frozenset(),
) -> dict[str, object]:
    projected: dict[str, object] = {}
    for raw_key in sorted(value, key=str):
        key = str(raw_key)
        item = value[raw_key]
        if (
            key in omit
            or key in _COGNITION_PROFILE_INTERNAL_FIELDS
            or _cognition_value_is_empty(item)
        ):
            continue
        detached = _cognition_profile_value(item)
        if not _cognition_value_is_empty(detached):
            projected[key] = detached
    return projected


def _cognition_profile_sequence(value: object) -> list[object]:
    if not isinstance(value, list | tuple):
        return []
    projected: list[object] = []
    for item in value:
        if _cognition_value_is_empty(item):
            continue
        if isinstance(item, Mapping):
            state = str(item.get("state", "") or "").strip().lower()
            if state == "archived":
                continue
        detached = _cognition_profile_value(item)
        if not _cognition_value_is_empty(detached):
            projected.append(detached)
    return projected


def summarize_interest_times(preference: dict[str, object]) -> dict[str, object]:
    """Show local interest times to seconds unless two observations would tie.

    Apply after selecting portrait or compact observation evidence. Preference
    extraction must retain the original length when choosing its batch plan.
    """
    interests = preference.get("interests")
    if not isinstance(interests, list | tuple):
        return preference
    fields = ("first_seen", "last_seen", "last_evidence_at")
    # The analyzer records local datetime.isoformat() values. Keep imported
    # formats, offsets and invalid timestamps verbatim. Check across rows too.
    instants: dict[str, set[str]] = {}
    for item in interests:
        if not isinstance(item, Mapping):
            continue
        for key in fields:
            value = item.get(key)
            if not isinstance(value, str) or len(value) < 19:
                continue
            try:
                instant = datetime.fromisoformat(value)
            except ValueError:
                continue
            if instant.tzinfo is None:
                instants.setdefault(instant.isoformat(timespec="seconds"), set()).add(value)

    shorter = {
        value: second
        for second, originals in instants.items()
        if len(originals) == 1
        for value in originals
        if value.startswith(second + ".") and len(value) == 26
    }
    if not shorter:
        return preference
    rows: list[object] = []
    for item in interests:
        if isinstance(item, Mapping):
            item = dict(item)
            for key in fields:
                raw = item.get(key)
                if isinstance(raw, str) and raw in shorter:
                    item[key] = shorter[raw]
        rows.append(item)
    return {**preference, "interests": rows}


def _cognition_preference_mapping(value: Mapping[str, object]) -> dict[str, object]:
    # ``archived_interests`` is a bounded-by-nothing lifecycle ledger. Prompt
    # builders already strip it via ``preference_prompt_payload``; strip it here
    # too so this public view stays safe for callers that hand it a raw
    # persisted payload. Persisted storage is untouched, and the analyzer still
    # merges/reactivates from the stored list.
    projected = _cognition_profile_mapping(value, omit=_PROMPT_EXCLUDED_PREFERENCE_FIELDS)
    # Only positive/active-interest collections apply lifecycle filtering.
    # Negative evidence is intentionally copied whole and never capped.
    for key in ("interest_domains", "interests", "likes", "speculative_interests"):
        raw_items = value.get(key)
        if isinstance(raw_items, list | tuple):
            items = _cognition_profile_sequence(raw_items)
            if items:
                projected[key] = items
            else:
                projected.pop(key, None)
    return projected


@dataclass(frozen=True)
class CognitionProfileViewV1:
    """Stable profile blocks plus uncapped volatile cognition context."""

    stable_soul: dict[str, object]
    stable_preference: dict[str, object]
    recent_awareness: tuple[object, ...]
    active_insights: tuple[object, ...]

    def volatile_cognition(self) -> dict[str, object]:
        """Return a detached JSON-ready volatile block."""

        result: dict[str, object] = {}
        if self.recent_awareness:
            result["recent_awareness"] = [
                _cognition_profile_value(item) for item in self.recent_awareness
            ]
        if self.active_insights:
            result["active_insights"] = [
                _cognition_profile_value(item) for item in self.active_insights
            ]
        return result


def build_cognition_profile_view_v1(
    *,
    soul_profile: Mapping[str, object] | None = None,
    preference_summary: Mapping[str, object] | None = None,
    recent_awareness: Sequence[object] | None = None,
    active_insights: Sequence[object] | None = None,
) -> CognitionProfileViewV1:
    """Build the named compact cognition profile view without mutating input.

    ``None`` for a volatile list means "derive it from the persisted soul
    snapshot".  Passing an explicit empty list suppresses that snapshot when a
    caller already supplies the authoritative current batch separately.

    The preference block carries current understanding only: positive-interest
    collections are lifecycle-filtered (``state="archived"`` entries dropped)
    and the ``archived_interests`` ledger is omitted entirely. That ledger is
    append-only history (issue #342), so including it would make every cognition
    prompt scale with account age; storage keeps it for the analyzer's
    archive-dedupe / reactivation merge.
    """

    raw_soul = soul_profile or {}
    raw_preference = preference_summary or {}
    derived_awareness = raw_soul.get("recent_awareness")
    derived_insights = raw_soul.get("active_insights")
    awareness_source: object = derived_awareness if recent_awareness is None else recent_awareness
    insights_source: object = derived_insights if active_insights is None else active_insights
    return CognitionProfileViewV1(
        stable_soul=_cognition_profile_mapping(
            raw_soul,
            omit=_COGNITION_SOUL_DUPLICATE_FIELDS,
        ),
        stable_preference=_cognition_preference_mapping(raw_preference),
        recent_awareness=tuple(_cognition_profile_sequence(awareness_source)),
        active_insights=tuple(_cognition_profile_sequence(insights_source)),
    )


def _chat_str_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _chat_mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _chat_dict_list(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _rejected_insight(item: object) -> bool:
    """A user rejection wins over confidence in views that omit verdicts."""
    verdict = (
        item.get("user_verdict") if isinstance(item, Mapping) else getattr(item, "user_verdict", "")
    )
    return str(verdict or "").strip().casefold() == "rejected"


def chat_core_memory(core_memory: Mapping[str, object]) -> ChatCoreMemory:
    """Render the chat core-memory dict into stable + volatile prompt blocks.

    Consumes the ``MemoryManager.get_core_memory()`` shape (``soul_summary`` /
    ``preference_summary`` / ``recent_awareness`` / ``active_insights``). That
    dict already reflects the *effective* profile (AI ⊕ user overrides): the
    manager applies overrides before calling this view (see
    ``MemoryManager.get_core_memory``), so chat honours manual profile edits.

    The stable block reproduces the pre-split render's portrait + 偏好摘要 verbatim
    and additionally surfaces the stable identity fields (核心特质 / 价值观 /
    深层需求 / MBTI) that are safe to cache; the volatile block carries exactly the
    近期观察 / 当前洞察 sections the pre-split render placed inline. Section titles
    match the historical ``## …`` headings to minimise model-visible drift.
    """
    soul = _chat_mapping(core_memory.get("soul_summary"))
    preference = _chat_mapping(core_memory.get("preference_summary"))
    recent_awareness = _chat_dict_list(core_memory.get("recent_awareness"))
    active_insights = [
        item
        for item in _chat_dict_list(core_memory.get("active_insights"))
        if not _rejected_insight(item)
    ]

    top_interests = _chat_dict_list(preference.get("top_interests"))
    disliked_topics = _chat_str_list(preference.get("disliked_topics"))
    favorite_up_users = _chat_str_list(preference.get("favorite_up_users"))

    has_soul = any(soul.values())
    has_preference = bool(top_interests or disliked_topics or favorite_up_users)
    if not has_soul and not has_preference and not recent_awareness and not active_insights:
        return ChatCoreMemory(stable_block=_CHAT_EMPTY_PROFILE, volatile_block="")

    stable_sections: list[str] = []

    portrait = soul.get("personality_portrait")
    if portrait:
        stable_sections.append(f"## 用户画像\n{portrait}")

    identity_lines: list[str] = []
    core_traits = _chat_str_list(soul.get("core_traits"))
    if core_traits:
        identity_lines.append(f"核心特质: {', '.join(core_traits)}")
    values = _chat_str_list(soul.get("values"))
    if values:
        identity_lines.append(f"价值观: {', '.join(values)}")
    deep_needs = _chat_str_list(soul.get("deep_needs"))
    if deep_needs:
        identity_lines.append(f"深层需求: {', '.join(deep_needs)}")
    mbti_type = str(soul.get("mbti_type") or "").strip()
    if mbti_type:
        identity_lines.append(f"MBTI: {mbti_type}")
    if identity_lines:
        stable_sections.append("## 核心特质\n" + "\n".join(identity_lines))

    preference_lines: list[str] = []
    if top_interests:
        interest_text = ", ".join(str(item["name"]) for item in top_interests if item.get("name"))
        if interest_text:
            preference_lines.append(f"兴趣标签: {interest_text}")
    if disliked_topics:
        preference_lines.append(f"不喜欢: {', '.join(disliked_topics)}")
    if favorite_up_users:
        preference_lines.append(f"常看UP主: {', '.join(favorite_up_users)}")
    if preference_lines:
        stable_sections.append("## 偏好摘要\n" + "\n".join(preference_lines))

    volatile_sections: list[str] = []
    if recent_awareness:
        awareness_text = "\n".join(
            f"- [{item.get('date', '')}] {item.get('observation', '')}".strip()
            for item in recent_awareness
        )
        volatile_sections.append(f"## 近期观察\n{awareness_text}")
    if active_insights:
        insights_text = "\n".join(
            f"- {item.get('hypothesis', '')} "
            f"(置信度: {_coerce_profile_float(item.get('confidence', 0.0)):.0%})"
            for item in active_insights
        )
        volatile_sections.append(f"## 当前洞察\n{insights_text}")

    return ChatCoreMemory(
        stable_block="\n\n".join(stable_sections),
        volatile_block="\n\n".join(volatile_sections),
    )


def _coerce_profile_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _coerce_profile_str_list(value: object, limit: int = 5) -> list[str]:
    if not isinstance(value, list):
        return []
    values: list[str] = []
    for item in value[:limit]:
        text = str(item).strip()
        if text:
            values.append(text)
    return values


# Topic-lifecycle serialization switch (Phase 4 / Task 8). Off by default so
# ``build_profile_summary`` stays byte-identical to the pre-lifecycle shape.
# When on, archived topics are excluded from the LLM-facing profile.
_TOPIC_LIFECYCLE_SERIALIZATION_ON = False


def set_topic_lifecycle_serialization(enabled: bool) -> None:
    """Toggle whether archived topics are excluded from profile serialization."""
    global _TOPIC_LIFECYCLE_SERIALIZATION_ON
    _TOPIC_LIFECYCLE_SERIALIZATION_ON = bool(enabled)


def topic_lifecycle_serialization_enabled() -> bool:
    """Return the current process-level archived-topic serialization switch."""
    return _TOPIC_LIFECYCLE_SERIALIZATION_ON


def _is_archived_state(value: object) -> bool:
    return str(value or "").strip().lower() == "archived"


def _core_top_interests(
    interests: list[dict[str, object]], dislikes: list[str]
) -> list[dict[str, object]]:
    # Check the full effective list, even when the negative summary can only
    # display five labels. Preserve narrower interests under a broad label.
    exclusions = InterestExclusions(dislikes)
    selected: list[dict[str, object]] = []
    seen: set[str] = set()
    ranked = sorted(
        interests, key=lambda item: _coerce_profile_float(item.get("weight")), reverse=True
    )
    for item in ranked:
        raw = item.get("name")
        if not isinstance(raw, str):
            continue
        name = raw.strip()
        key = name.casefold()
        if not key or key in seen or exclusions.blocks(name):
            continue
        seen.add(key)
        selected.append(_prompt_interest({**item, "name": name}))
        if len(selected) == 5:
            break
    return selected


def core_preference_summary(
    preference: Mapping[str, object],
    *,
    onion_interest: Mapping[str, object] | None = None,
    manual_dislikes: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Project the effective preference layer for chat and dialogue learning."""
    exclude_archived = topic_lifecycle_serialization_enabled()

    def eligible(row: Mapping[str, object]) -> bool:
        return not (exclude_archived and _is_archived_state(row.get("state")))

    if onion_interest is None:
        interests = [
            item for item in _chat_dict_list(preference.get("interests")) if eligible(item)
        ]
        raw_dislikes = preference.get("disliked_topics")
        dislikes = (
            [t for t in raw_dislikes if isinstance(t, str)]
            if isinstance(raw_dislikes, list)
            else []
        )
        all_dislikes = dislikes
        authors = preference.get("favorite_up_users")
    else:
        interests = []
        for domain in _chat_dict_list(onion_interest.get("likes")):
            # Keep the chat convention of preferring specifics over a parent
            # label, but never flatten an excluded domain into live specifics.
            if not eligible(domain):
                continue
            name = domain.get("domain", "")
            specifics = _chat_dict_list(domain.get("specifics"))
            for item in specifics or [domain]:
                if eligible(item):
                    interests.append(
                        {
                            "name": item.get("name", "") if specifics else name,
                            "category": name,
                            "weight": _coerce_profile_float(item.get("weight")),
                        }
                    )
        domains = _chat_dict_list(onion_interest.get("dislikes"))
        dislikes = [str(row.get("domain") or "") for row in domains]
        # Preserve broad labels for inferred topics. A specific the user
        # explicitly added must compete for a slot even when its parent is late.
        specifics_to_avoid = [
            str(spec.get("name") or "")
            for row in domains
            for spec in _chat_dict_list(row.get("specifics"))
        ]
        all_dislikes = dislikes + specifics_to_avoid
        dislikes.extend(t for t in specifics_to_avoid if t.strip().lower() in manual_dislikes)
        authors = onion_interest.get("favorite_up_users")

    displayed: dict[str, str] = {}
    for topic in _prioritize_manual_dislikes(dislikes, manual_dislikes):
        if label := topic.strip():
            displayed.setdefault(label.casefold(), label)
            if len(displayed) == 5:
                break
    return {
        "top_interests": _core_top_interests(interests, all_dislikes),
        "style": preference.get("style", {}),
        "exploration_openness": preference.get("exploration_openness", 0.5),
        "disliked_topics": list(displayed.values()),
        "favorite_up_users": _chat_str_list(authors)[:5],
    }


def eligible_interest_domains(profile: SoulProfile | OnionProfile) -> list[InterestDomain]:
    """Return the original domain order before any child expansion or sampling."""
    domains = list(getattr(getattr(profile, "interest", None), "likes", None) or [])
    if topic_lifecycle_serialization_enabled():
        domains = [domain for domain in domains if not _is_archived_state(domain.state)]
    return domains


def eligible_content_interests(
    profile: SoulProfile | OnionProfile, *, exclude_disliked: bool = False
) -> list[InterestTag]:
    """Keep original order, excluding conflicts when selecting positive ranking signals."""
    from openbiliclaw.soul.profile import OnionProfile

    exclude_archived = topic_lifecycle_serialization_enabled()
    if exclude_archived and isinstance(profile, OnionProfile):
        # Flattening first would discard the parent state of each specific.
        active = eligible_interest_domains(profile)
        profile = replace(profile, interest=replace(profile.interest, likes=active))
    preference = profile.preferences
    interests = preference.interests
    if exclude_archived:
        interests = [tag for tag in interests if not _is_archived_state(tag.state)]
    if exclude_disliked and preference.disliked_topics:
        exclusions = InterestExclusions(preference.disliked_topics)
        return [tag for tag in interests if not exclusions.blocks(tag.name)]
    return list(interests)


def ranked_content_interests(
    profile: SoulProfile | OnionProfile, *, exclude_disliked: bool = False
) -> list[InterestTag]:
    """Rank eligible interest tags for content matching before applying any cap."""
    return sorted(
        eligible_content_interests(profile, exclude_disliked=exclude_disliked),
        key=lambda tag: _coerce_profile_float(tag.weight),
        reverse=True,
    )


class InterestExclusions:
    """Check named positive evidence against one effective dislike snapshot."""

    def __init__(self, topics: Sequence[str]) -> None:
        self._matcher = DislikeMatcher(topics)
        # Single letters are too broad for serving but an identical positive
        # and negative label should not coexist in the same prompt.
        self._names = {topic.strip().casefold() for topic in topics if topic.strip()}
        self._matches: dict[str, bool] = {}

    def blocks(self, name: object) -> bool:
        """Check an interest or derived alias before it can add positive weight."""
        if not self._names or not isinstance(name, str):
            return False
        if name not in self._matches:
            self._matches[name] = (
                name.strip().casefold() in self._names
                or self._matcher.match_topic(name) is not None
            )
        return self._matches[name]

    def select(
        self,
        value: object,
        cap: int,
        *,
        field: str = "name",
        preserve_order: bool = False,
    ) -> list[object]:
        """Filter each level before its cap, preserving compatible subtopics."""
        if not isinstance(value, list):
            return []
        ranked = value if preserve_order else sorted(value, key=_profile_weight, reverse=True)
        selected: list[object] = []
        for entry in ranked:
            name = entry.get(field) if isinstance(entry, dict) else entry
            if self.blocks(name):
                continue
            if isinstance(entry, dict) and self.blocks(entry.get("category")):
                entry = {**entry, "category": ""}
            selected.append(entry)
            if len(selected) == cap:
                break
        return selected


def prioritize_automatic_search_terms(
    profile: SoulProfile | OnionProfile, terms: Sequence[str]
) -> list[str]:
    """Prefer other automatic queries before capping, without vetoing a search."""
    preferred, deferred = _automatic_search_term_groups(profile, terms)
    # Matching queries can still supply adjacent content. Keep all terms,
    # preserving the original order inside each group.
    return preferred + deferred


def _automatic_search_term_groups(
    profile: SoulProfile | OnionProfile, terms: Sequence[str]
) -> tuple[list[str], list[str]]:
    if not terms:
        return [], []

    # A query is a complete topic. The serving matcher keeps broad labels
    # exact and also checks qualified phrases inside a more specific query.
    # The prompt view can omit exclusions, so use the full effective profile.
    matcher = DislikeMatcher(profile.preferences.disliked_topics)
    preferred: list[str] = []
    deferred: list[str] = []
    for term in terms:
        if matcher.match_topic(term) is None:
            preferred.append(term)
        else:
            deferred.append(term)
    return preferred, deferred


def ranked_query_interest_names(profile: SoulProfile | OnionProfile, limit: int) -> list[str]:
    """Return distinct usable search seeds, ranking before deduplication and limiting."""
    return query_interest_names(profile, limit, rank_by_weight=True)


def query_interest_names(
    profile: SoulProfile | OnionProfile, limit: int, *, rank_by_weight: bool = False
) -> list[str]:
    """Select distinct fallback queries, keeping profile order within each priority by default."""
    if limit <= 0:
        return []
    preferred, deferred = query_interest_name_groups(profile, rank_by_weight=rank_by_weight)
    return (preferred + deferred)[:limit]


def query_interest_name_groups(
    profile: SoulProfile | OnionProfile, *, rank_by_weight: bool = False
) -> tuple[list[str], list[str]]:
    """Split distinct fallback names before applying each platform's cooldown and cap."""
    tags = (
        ranked_content_interests(profile) if rank_by_weight else eligible_content_interests(profile)
    )
    names = dict.fromkeys(name for tag in tags if (name := str(tag.name or "").strip()))
    return _automatic_search_term_groups(profile, list(names))


class ContentInterest(TypedDict):
    """A prompt-ready interest with its original category and weight."""

    name: str
    category: str
    weight: float


def content_interest_candidates(
    profile: SoulProfile | OnionProfile, *, skip_visible: bool = False
) -> list[ContentInterest]:
    """Return distinct positive hints, optionally skipping names in the compact block."""
    interests: list[ContentInterest] = []
    ranked = ranked_content_interests(profile)[:CONTENT_INTEREST_POOL_CAP]
    exclusions = InterestExclusions(profile.preferences.disliked_topics)
    seen: set[str] = set()
    if skip_visible:
        # A removed tag can move a tail item into the shared block. Skip
        # actual names, including the domain-first ordering for tied weights.
        tags = _extract_interest_tags(
            profile, exclude_archived=topic_lifecycle_serialization_enabled()
        )
        for item in exclusions.select(tags, _CONTENT_PROMPT_INTEREST_CAP):
            if isinstance(item, dict) and isinstance(name := item.get("name"), str):
                seen.add(name.strip().casefold())
    for interest in ranked:
        name = (interest.name or "").strip()
        if not name or name.casefold() in seen or exclusions.blocks(name):
            continue
        seen.add(name.casefold())
        category = (interest.category or "").strip()
        interests.append(
            {
                "name": name,
                "category": "" if exclusions.blocks(category) else category,
                "weight": _coerce_profile_float(interest.weight),
            }
        )
    return interests


def _likes_by_weight(
    profile: OnionProfile, *, exclude_archived: bool = False
) -> list[InterestDomain]:
    """Return non-blank interest domains in descending weight order."""
    return sorted(
        (
            dom
            for dom in profile.interest.likes
            if dom.domain.strip() and not (exclude_archived and _is_archived_state(dom.state))
        ),
        key=lambda dom: dom.weight,
        reverse=True,
    )


def _entry_weight(entry: dict[str, object]) -> float:
    weight = entry.get("weight")
    return float(weight) if isinstance(weight, (int, float)) else 0.0


def _extract_interest_domains(
    profile: SoulProfile, *, exclude_archived: bool = False
) -> list[dict[str, object]]:
    """Extract domain-level (一级) interest hierarchy from profile.

    Returns a list like:
    [{"domain": "AI/ML", "weight": 0.9, "specifics": ["强化学习", "ppo算法"]}, ...]

    This gives LLM prompts visibility into both broad domains AND
    specific sub-interests, enabling queries at different granularity.
    """
    from openbiliclaw.soul.profile import OnionProfile

    # OnionProfile has the tree structure directly
    if isinstance(profile, OnionProfile):
        return [
            {
                "domain": dom.domain,
                "weight": dom.weight,
                "specifics": [s.name for s in dom.specifics[:_SPECIFICS_PER_DOMAIN]],
                "first_seen": _format_profile_timestamp(dom.first_seen),
                "last_seen": _format_profile_timestamp(dom.last_seen),
                "source": dom.source,
            }
            for dom in _likes_by_weight(profile, exclude_archived=exclude_archived)[
                :_INTEREST_DOMAIN_CAP
            ]
        ]

    # Flat SoulProfile: reconstruct domains from category grouping
    ranked_tags = sorted(
        (
            tag
            for tag in profile.preferences.interests
            if not (exclude_archived and _is_archived_state(getattr(tag, "state", "active")))
        ),
        key=lambda tag: tag.weight,
        reverse=True,
    )
    domain_map: dict[str, dict[str, object]] = {}
    for tag in ranked_tags[:_INTEREST_TAG_CAP]:
        key = tag.category or tag.name
        if key not in domain_map:
            domain_map[key] = {
                "domain": key,
                "weight": tag.weight,
                "specifics": [],
                "first_seen": _format_profile_timestamp(tag.first_seen),
                "last_seen": _format_profile_timestamp(tag.last_seen),
                "source": tag.source,
            }
        existing = domain_map[key]
        if tag.name != key:
            specs = existing["specifics"]
            if isinstance(specs, list) and len(specs) < _SPECIFICS_PER_DOMAIN:
                specs.append(tag.name)
        existing_weight = existing.get("weight", 0)
        if tag.weight > (
            float(existing_weight) if isinstance(existing_weight, (int, float)) else 0
        ):
            existing["weight"] = tag.weight
            existing["source"] = tag.source
        if not existing.get("first_seen"):
            existing["first_seen"] = _format_profile_timestamp(tag.first_seen)
        existing["last_seen"] = _format_profile_timestamp(tag.last_seen) or existing.get(
            "last_seen", ""
        )
    return sorted(domain_map.values(), key=_entry_weight, reverse=True)[:_INTEREST_DOMAIN_CAP]


def _extract_interest_tags(
    profile: SoulProfile | OnionProfile, *, exclude_archived: bool = False
) -> list[dict[str, object]]:
    """Extract flat interest tags with provenance metadata."""
    from openbiliclaw.soul.profile import OnionProfile

    if isinstance(profile, OnionProfile):
        ranked = _likes_by_weight(profile, exclude_archived=exclude_archived)
        interests: list[dict[str, object]] = []
        seen_names: set[str] = set()
        # Domain tags first: every ranked domain keeps tag-level exposure
        # even when higher-weight domains carry many specifics.
        for dom in ranked:
            if len(interests) >= _INTEREST_TAG_CAP:
                break
            interests.append(
                {
                    "name": dom.domain,
                    "category": dom.domain,
                    "weight": dom.weight,
                    "first_seen": _format_profile_timestamp(dom.first_seen),
                    "last_seen": _format_profile_timestamp(dom.last_seen),
                    "source": dom.source,
                }
            )
            seen_names.add(dom.domain)
        # Remaining slots: specifics ranked by their OWN weight across all
        # domains. A per-domain quota here let umbrella domains (200+
        # specifics on real profiles) hide 0.8-weight tags behind their
        # top-5 while 0.4-weight tags from tiny domains got in. Per-domain
        # exposure is already guaranteed by the domain tags above and the
        # interest_domains section, so the flat list can be purely
        # weight-ranked.
        all_specifics = sorted(
            ((spec, dom) for dom in ranked for spec in dom.specifics if spec.name.strip()),
            key=lambda pair: pair[0].weight,
            reverse=True,
        )
        for spec, dom in all_specifics:
            if len(interests) >= _INTEREST_TAG_CAP:
                break
            if spec.name in seen_names:
                continue
            seen_names.add(spec.name)
            interests.append(
                {
                    "name": spec.name,
                    "category": dom.domain,
                    "weight": spec.weight,
                    "first_seen": _format_profile_timestamp(dom.first_seen),
                    "last_seen": _format_profile_timestamp(dom.last_seen),
                    "source": dom.source,
                }
            )
        return interests

    ranked_flat = sorted(
        (
            tag
            for tag in profile.preferences.interests
            if tag.name.strip()
            and not (exclude_archived and _is_archived_state(getattr(tag, "state", "active")))
        ),
        key=lambda tag: tag.weight,
        reverse=True,
    )
    return [
        {
            "name": interest.name,
            "category": interest.category,
            "weight": interest.weight,
            "first_seen": _format_profile_timestamp(interest.first_seen),
            "last_seen": _format_profile_timestamp(interest.last_seen),
            "source": interest.source,
        }
        for interest in ranked_flat[:_INTEREST_TAG_CAP]
    ]


def _summarize_mbti(profile: SoulProfile) -> dict[str, object] | None:
    """Return compact MBTI context when available."""
    from openbiliclaw.soul.profile import OnionProfile

    if isinstance(profile, OnionProfile):
        mbti = profile.core.mbti
        if not mbti.type.strip():
            return None
        return {
            "type": mbti.type,
            "confidence": mbti.confidence,
            "dimensions": {
                key: {"pole": dim.pole, "strength": dim.strength}
                for key, dim in mbti.dimensions.items()
            },
            "inferred_from": mbti.inferred_from[:30],
        }

    raw_mbti = getattr(profile, "_raw_mbti", None)
    if not isinstance(raw_mbti, dict):
        return None
    raw_type = raw_mbti.get("type")
    mbti_type = raw_type if isinstance(raw_type, str) else ""
    if not mbti_type.strip():
        return None

    dimensions: dict[str, dict[str, object]] = {}
    raw_dimensions = raw_mbti.get("dimensions")
    if isinstance(raw_dimensions, dict):
        for key, raw_dimension in raw_dimensions.items():
            if not isinstance(key, str) or not isinstance(raw_dimension, dict):
                continue
            dimensions[key] = {
                "pole": str(raw_dimension.get("pole", "")),
                "strength": _coerce_profile_float(raw_dimension.get("strength", 0.5), 0.5),
            }

    return {
        "type": mbti_type,
        "confidence": _coerce_profile_float(raw_mbti.get("confidence", 0.0), 0.0),
        "dimensions": dimensions,
        "inferred_from": _coerce_profile_str_list(raw_mbti.get("inferred_from"), limit=30),
    }


# Match the existing content-profile window and the 20 + 20 fixed insight
# control in cognition_cycle (2026-08-06 replay). They fit all init drafts
# (12 / 8) and exceed the snapshot's 8 / 6 rows. Recheck after model changes.
_RECENT_AWARENESS_CAP = 30
_REBUILD_RECENT_INSIGHTS = 20
_REBUILD_JUDGED_INSIGHTS = 20
_AWARENESS_TRACE_FIELDS = frozenset({"note_id", "source_event_ids", "source_event_ids_approximate"})


def _observation_without_links(note: Mapping[str, object]) -> dict[str, object]:
    return {key: value for key, value in note.items() if key not in _AWARENESS_TRACE_FIELDS}


def structured_core_memory(core: Mapping[str, object]) -> dict[str, object]:
    """Project core memory for dialogue learning and posture gates without ledger links."""
    view = dict(core)
    insights = core.get("active_insights")
    if isinstance(insights, list):
        view["active_insights"] = [item for item in insights if not _rejected_insight(item)]
    notes = core.get("recent_awareness")
    if isinstance(notes, list):
        view["recent_awareness"] = [
            _observation_without_links(note) if isinstance(note, Mapping) else note
            for note in notes
        ]
    return view


def build_profile_rebuild_preference(preference: Mapping[str, object]) -> dict[str, object]:
    """Exclude creator inventory and stale init drafts from portrait evidence.

    History already identifies the authors of sampled events. The engine merges
    current init drafts into awareness and insights with user verdicts applied.
    """
    projected = preference_prompt_payload(preference)
    projected.pop("favorite_up_users", None)
    projected.pop("_init_cognition_context", None)
    return summarize_interest_times(projected)


def build_profile_rebuild_awareness(
    notes: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Keep recent observations for portrait writing, leaving raw event links in storage."""
    recent = []
    for note in reversed(notes):
        if not str(note.get("observation") or "").strip():
            continue
        recent.append(_observation_without_links(note))
        if len(recent) == _RECENT_AWARENESS_CAP:
            break
    recent.reverse()
    return recent


def build_profile_rebuild_insights(
    insights: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    """Keep recent and validated evidence in source order, excluding rejected claims.

    All user confirmations also travel separately in confirmed_self_descriptions.
    Validation alone must never promote a model inference to a self-description.
    """
    recent = judged = 0
    selected = []
    for item in reversed(insights):
        verdict = item.get("user_verdict")
        if _rejected_insight(item) or not str(item.get("hypothesis") or "").strip():
            continue
        is_judged = verdict == "confirmed" or item.get("validated") is True
        if recent < _REBUILD_RECENT_INSIGHTS or (is_judged and judged < _REBUILD_JUDGED_INSIGHTS):
            selected.append(dict(item))
        recent += 1
        judged += int(is_judged)
        if recent >= _REBUILD_RECENT_INSIGHTS and judged >= _REBUILD_JUDGED_INSIGHTS:
            break
    selected.reverse()
    return selected


def _summarize_recent_awareness(profile: SoulProfile) -> list[dict[str, str]]:
    notes: list[dict[str, str]] = []
    # The window is chronological oldest→newest, so the newest notes live
    # at the tail — [:5] would feed the LLM the *stalest* observations.
    for note in profile.recent_awareness[-_RECENT_AWARENESS_CAP:]:
        item = {
            "date": note.date,
            "observation": note.observation,
            "trend": note.trend,
            "emotion_guess": note.emotion_guess,
        }
        if any(value.strip() for value in item.values()):
            notes.append(item)
    return notes


def _summarize_active_insights(profile: SoulProfile) -> list[dict[str, object]]:
    insights: list[dict[str, object]] = []
    # Filter before taking the chronological window. These prompts carry no
    # verdict field, so a rejected item would read as a positive hypothesis.
    active = [item for item in profile.active_insights if not _rejected_insight(item)]
    for insight in active[-30:]:
        item: dict[str, object] = {
            "hypothesis": insight.hypothesis,
            "evidence": insight.evidence[:30],
            "confidence": insight.confidence,
            "validated": insight.validated,
        }
        if insight.created_at:
            item["created_at"] = insight.created_at
        if insight.hypothesis.strip() or insight.evidence:
            insights.append(item)
    return insights


def _is_manual_dislike(profile: SoulProfile, topic: str) -> bool:
    return topic.strip().lower() in getattr(profile, "_manual_dislikes", ())


def _prioritize_manual_dislikes(topics: list[str], manual_keys: frozenset[str]) -> list[str]:
    manual: list[str] = []
    seen_manual: set[str] = set()
    others: list[str] = []
    for topic in topics:
        key = topic.strip().lower()
        if key in manual_keys:
            if key not in seen_manual:
                seen_manual.add(key)
                manual.append(topic)
        else:
            others.append(topic)
    return manual + others


def build_profile_summary(
    profile: SoulProfile,
    *,
    interests: list[dict[str, object]] | None = None,
    exclude_archived_topics: bool | None = None,
) -> dict[str, object]:
    """Build the canonical structured profile input shared by every prompt.

    This is the single profile representation fed to the LLM across all
    source-platform content calls — discovery (search / trending / explore /
    evaluation) and recommendation (evaluation / expression / reason) alike.

    The free-form ``personality_portrait`` narrative is deliberately excluded:
    the structured fields below already carry the same signal, and the prose
    summary only duplicated it (and biased query/expression generation with its
    decorative metaphors). The portrait is still generated and shown in the
    profile UI — it just no longer enters any LLM prompt.

    Includes both domain-level (一级) and specific (二级) interests so that
    discovery prompts can generate queries at different granularity levels.
    Pass ``interests`` to override the default weight-ranked tag list (e.g.
    recommendation's embedding-selected, content-relevant interests).
    """
    if exclude_archived_topics is None:
        exclude_archived_topics = _TOPIC_LIFECYCLE_SERIALIZATION_ON
    interest_domains = _extract_interest_domains(
        profile,
        exclude_archived=exclude_archived_topics,
    )
    # OnionProfile synthesizes a new flat preference layer on every read.
    # Reuse it for this request only so later edits always take effect.
    preference = profile.preferences
    summary: dict[str, object] = {
        "core_traits": profile.core_traits[:30],
        "cognitive_style": profile.cognitive_style[:30],
        "values": profile.values[:30],
        "motivational_drivers": profile.motivational_drivers[:30],
        "current_phase": profile.current_phase,
        "life_stage": profile.life_stage,
        "interest_domains": interest_domains,
        "interests": interests
        if interests is not None
        else _extract_interest_tags(profile, exclude_archived=exclude_archived_topics),
        # favorite_up_users is intentionally excluded from the LLM-facing
        # profile output: "常看某创作者" ≠ "对该创作者内容类型感兴趣", and it
        # only invited the model to back-derive interests from creator names.
        # The user's UP list still lives in /api/profile-summary (their own
        # view) and seeds related_chain directly — just not here.
        "disliked_topics": _prioritize_manual_dislikes(
            preference.disliked_topics, getattr(profile, "_manual_dislikes", frozenset())
        )[:_DISLIKED_TOPICS_CAP],
        "deep_needs": profile.deep_needs[:30],
        "style": {
            "preferred_duration": preference.style.preferred_duration,
            "preferred_pace": preference.style.preferred_pace,
            "quality_sensitivity": preference.style.quality_sensitivity,
            "humor_preference": preference.style.humor_preference,
            "depth_preference": preference.style.depth_preference,
        },
        "context": {
            "weekday_patterns": preference.context.weekday_patterns,
            "weekend_patterns": preference.context.weekend_patterns,
            "time_of_day_patterns": preference.context.time_of_day_patterns,
            "session_type": preference.context.session_type,
        },
        "exploration_openness": preference.exploration_openness,
        "source_platform_mix": dict(preference.source_platform_mix),
        "recent_awareness": _summarize_recent_awareness(profile),
        "active_insights": _summarize_active_insights(profile),
    }
    mbti = _summarize_mbti(profile)
    if mbti:
        summary["mbti"] = mbti
    # Include active speculative interests if available
    speculations = getattr(profile, "_active_speculations", None)
    if speculations:
        summary["speculative_interests"] = [
            {
                "domain": s.domain if hasattr(s, "domain") else str(s.get("domain", "")),
                "reason": s.reason if hasattr(s, "reason") else str(s.get("reason", "")),
            }
            for s in speculations[:30]
        ]
    return summary


def _cap_profile_sequence(value: object, cap: int, *, newest: bool = False) -> object:
    if not isinstance(value, list):
        return value if value is not None else []
    if len(value) <= cap:
        return list(value)
    return list(value[-cap:] if newest else value[:cap])


def _strip_volatile_profile_entry_fields(value: object) -> object:
    if not isinstance(value, list):
        return value if value is not None else []
    compacted: list[object] = []
    for entry in value:
        if not isinstance(entry, dict):
            compacted.append(entry)
            continue
        compacted.append(
            {
                key: entry_value
                for key, entry_value in entry.items()
                if key not in _RECENT_CONTEXT_VOLATILE_KEYS
            }
        )
    return compacted


def _profile_weight(value: object) -> float:
    if not isinstance(value, dict):
        return 0.0
    try:
        return float(value.get("weight", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _cap_weighted_profile_dicts(value: object, cap: int) -> list[object]:
    if not isinstance(value, list):
        return []
    return sorted(list(value), key=_profile_weight, reverse=True)[:cap]


def _compact_interest_domains(value: object, exclusions: InterestExclusions) -> list[object]:
    domains = exclusions.select(value, _CONTENT_PROMPT_DOMAIN_CAP, field="domain")
    compacted: list[object] = []
    for domain in domains:
        if not isinstance(domain, dict):
            compacted.append(domain)
            continue
        item = dict(domain)
        specifics = item.get("specifics")
        item["specifics"] = exclusions.select(
            specifics,
            _CONTENT_PROMPT_SPECIFICS_PER_DOMAIN_CAP,
        )
        compacted.append(item)
    return compacted


def _compact_active_insights(value: object) -> list[object]:
    if not isinstance(value, list):
        return []
    insights = [item for item in value if not _rejected_insight(item)]
    compacted: list[object] = []
    for insight in insights[-_CONTENT_PROMPT_RECENT_CAP:]:
        if not isinstance(insight, dict):
            compacted.append(insight)
            continue
        item = dict(insight)
        for key in _RECENT_CONTEXT_VOLATILE_KEYS:
            item.pop(key, None)
        evidence = item.get("evidence")
        if isinstance(evidence, list):
            item["evidence"] = list(evidence[:_CONTENT_PROMPT_EVIDENCE_CAP])
        compacted.append(item)
    return compacted


def compact_content_prompt_profile_summary(
    profile_summary: dict[str, object],
    *,
    preserve_interest_order: bool = False,
    effective_dislikes: Sequence[str] | None = None,
) -> dict[str, object]:
    """Return a smaller profile summary for high-volume content prompts.

    Discovery evaluation, recommendation expression, and pool classification
    all pay profile context repeatedly. Keep the highest-signal interests plus
    the newest awareness/insight windows, while preserving hard negatives such
    as ``disliked_topics`` unchanged. When live copy has already ranked the
    interests for a specific card, keep that order while applying the same cap.
    Pass effective_dislikes to check positive labels against the full list,
    including any exclusions beyond the serialized window.
    """

    compacted = dict(profile_summary)
    for key in ("core_traits", "cognitive_style", "values", "motivational_drivers", "deep_needs"):
        compacted[key] = _cap_profile_sequence(
            profile_summary.get(key),
            _CONTENT_PROMPT_CORE_CAP,
        )
    topics = profile_summary.get("disliked_topics")
    if effective_dislikes is None:
        effective_dislikes = (
            [term for term in topics if isinstance(term, str)] if isinstance(topics, list) else []
        )
    exclusions = InterestExclusions(effective_dislikes)
    compacted["interests"] = exclusions.select(
        profile_summary.get("interests"),
        _CONTENT_PROMPT_INTEREST_CAP,
        preserve_order=preserve_interest_order,
    )
    compacted["interest_domains"] = _compact_interest_domains(
        profile_summary.get("interest_domains"), exclusions
    )
    compacted["recent_awareness"] = _strip_volatile_profile_entry_fields(
        _cap_profile_sequence(
            profile_summary.get("recent_awareness"),
            _CONTENT_PROMPT_RECENT_CAP,
            newest=True,
        )
    )
    compacted["active_insights"] = _compact_active_insights(
        profile_summary.get("active_insights"),
    )
    compacted["speculative_interests"] = exclusions.select(
        profile_summary.get("speculative_interests"),
        _CONTENT_PROMPT_SPECULATION_CAP,
        field="domain",
        preserve_order=True,
    )
    return compacted


def omit_empty_content_profile_fields(summary: dict[str, object]) -> dict[str, object]:
    """Omit unused fields from sparse scoring and recommendation copy.

    Keep interest and avoidance collections explicit, including empty ones.
    Style scores of zero and false flags carry information. Only remove empty
    text in the style and context blocks, never inside a user's evidence.
    """
    view = dict(summary)
    for key in ("style", "context"):
        block = summary.get(key)
        if isinstance(block, dict):
            view[key] = {name: value for name, value in block.items() if value != ""}
    for key in (
        "core_traits",
        "cognitive_style",
        "values",
        "motivational_drivers",
        "deep_needs",
        "current_phase",
        "life_stage",
        "style",
        "context",
        "source_platform_mix",
        "recent_awareness",
        "active_insights",
        "speculative_interests",
    ):
        value = view.get(key)
        if isinstance(value, str | list | dict) and not value:
            del view[key]
    for field_name in ("interests", "interest_domains"):
        entries = summary.get(field_name)
        if not isinstance(entries, list):
            continue
        view[field_name] = [
            {
                key: value
                for key, value in entry.items()
                if key not in ("first_seen", "last_seen") or value != ""
            }
            if isinstance(entry, dict)
            else entry
            for entry in entries
        ]
    return view


def build_director_profile_view(profile: SoulProfile, *, fast: bool = False) -> dict[str, object]:
    """Recommendation-specific stable taste and recent concerns, without portrait.

    Engineering context caps (not calibrated): fast decisions retain 12 interests
    and 3 recent observations, slow planning 32 and 6. Explicit dislikes are never
    truncated. Caller payload limits must reject oversize inputs, not erase bans.
    """
    summary = compact_content_prompt_profile_summary(
        build_profile_summary(profile, exclude_archived_topics=True),
        effective_dislikes=profile.preferences.disliked_topics,
    )
    stable = {
        key: summary[key]
        for key in (
            "cognitive_style",
            "core_traits",
            "values",
            "deep_needs",
            "style",
            "context",
            "exploration_openness",
            "source_platform_mix",
        )
    }
    for key in ("cognitive_style", "core_traits", "values", "deep_needs"):
        stable[key] = _cap_profile_sequence(stable[key], 4 if fast else 8)
    stable["interests"] = _cap_weighted_profile_dicts(summary["interests"], 12 if fast else 32)
    stable["interest_domains"] = _cap_weighted_profile_dicts(
        summary["interest_domains"], 6 if fast else 12
    )
    stable["disliked_topics"] = list(profile.preferences.disliked_topics)
    recent = {
        "current_phase": summary["current_phase"],
        "life_stage": summary["life_stage"],
        "awareness": _cap_profile_sequence(
            summary["recent_awareness"], 3 if fast else 6, newest=True
        ),
        "insights": [
            {
                "hypothesis": insight.hypothesis,
                "evidence": insight.evidence[:4],
                "confidence": insight.confidence,
                "validated": insight.validated,
                "user_verdict": insight.user_verdict,
            }
            for insight in profile.active_insights
            if not _rejected_insight(insight)
        ][-(3 if fast else 6) :],
        "speculative_interests": _cap_profile_sequence(
            summary.get("speculative_interests", []), 3 if fast else 6
        ),
    }
    return {"schema_version": "director-profile.v1", "stable": stable, "recent": recent}


PROFILE_CATALOG_VERSION = "on-demand-profile-catalog.v1"
PROFILE_CONTEXT_VERSION = "on-demand-profile-context.v1"
# Engineering selection policy, not a calibrated relevance score: alternate
# task-related facts with two global taste anchors before filling spare space.
# These versions must change when projection/selection semantics change.
_PROFILE_GLOBAL_ANCHORS = 2
_PROFILE_OPTIONAL_FIELDS = (
    "core_traits",
    "cognitive_style",
    "values",
    "motivational_drivers",
    "deep_needs",
    "current_phase",
    "life_stage",
    "style",
    "context",
    "exploration_openness",
    "source_platform_mix",
)


def _profile_context_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _profile_context_copy(value: dict[str, object]) -> dict[str, object]:
    copied: dict[str, object] = json.loads(_profile_context_json(value))
    return copied


def _profile_catalog_record(value: object) -> dict[str, object]:
    """Detach a semantic record, omitting only empty/storage-only fields."""
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if not isinstance(value, dict):
        return {}
    # ``last_seen_at`` only feeds the pending-inbox staleness window (issue
    # #352); keeping it out of the catalog keeps prompt bytes unchanged for
    # newly generated hypotheses.
    storage_only = {"last_decay_at", "last_seen_at", "favorite_up_users", "personality_portrait"}
    return {
        str(key): item
        for key, item in value.items()
        if key not in storage_only and item not in ("", None, [], {})
    }


def _profile_catalog_records(
    value: object, *, active_only: bool = False
) -> list[dict[str, object]]:
    if not isinstance(value, list | tuple):
        return []
    records: list[dict[str, object]] = []
    seen: set[str] = set()
    for item in value:
        record = _profile_catalog_record(item)
        if not record:
            continue
        if active_only and (
            _is_archived_state(record.get("state"))
            or _rejected_insight(record)
            or str(record.get("status", "")).casefold()
            in {"rejected", "deferred", "archived", "promoted"}
        ):
            continue
        identity = _profile_context_json(record)
        if identity not in seen:
            seen.add(identity)
            records.append(record)
    return records


def build_profile_catalog(profile: SoulProfile | OnionProfile) -> dict[str, object]:
    """Build an uncapped local retrieval catalog, never a whole-model prompt.

    Unlike the legacy compact views, this traverses all active positive records
    directly. Negative scopes stay intact, archived/rejected hypotheses cannot
    be resurrected, and portrait/creator lists never enter this content view.
    Callers must pass the effective profile (including user overrides).
    """
    from openbiliclaw.soul.profile import OnionProfile

    raw = profile.to_dict()
    preference = profile.preferences
    interests: list[dict[str, object]] = []
    mandatory: dict[str, object]
    if isinstance(profile, OnionProfile):
        interest_tree = raw.get("interest")
        assert isinstance(interest_tree, dict)
        # Do not use the compatibility shim's flattened disliked_topics: it
        # erases the relationship between a domain and its scoped specifics.
        mandatory = {"disliked_domains": _profile_catalog_records(interest_tree.get("dislikes"))}
        for domain in _profile_catalog_records(interest_tree.get("likes"), active_only=True):
            name = domain.get("domain")
            if not isinstance(name, str) or not name.strip():
                continue
            interests.append(
                {
                    **{key: value for key, value in domain.items() if key != "specifics"},
                    "name": name,
                    "category": name,
                }
            )
            interests[-1].pop("domain", None)
            for specific in _profile_catalog_records(domain.get("specifics"), active_only=True):
                if not isinstance(specific.get("name"), str) or not str(specific["name"]).strip():
                    continue
                # A specific inherits lifecycle from its parent, not evidence
                # counts that were measured only for the domain as a whole.
                interests.append(
                    {"category": name, "state": domain.get("state", "active"), **specific}
                )
    else:
        raw_preference = raw.get("preferences")
        assert isinstance(raw_preference, dict)
        interests = [
            item
            for item in _profile_catalog_records(raw_preference.get("interests"), active_only=True)
            if isinstance(item.get("name"), str) and str(item["name"]).strip()
        ]
        mandatory = {"disliked_topics": list(preference.disliked_topics)}
    core: dict[str, object] = {
        key: getattr(profile, key)
        for key in (
            "core_traits",
            "cognitive_style",
            "values",
            "motivational_drivers",
            "deep_needs",
            "current_phase",
            "life_stage",
        )
    }
    core.update(
        {
            "exploration_openness": preference.exploration_openness,
            "source_platform_mix": dict(preference.source_platform_mix),
        }
    )
    # Explicit duration/pace/session conditions cannot disappear merely
    # because the optional positive-interest budget is small.
    mandatory["style"] = _profile_catalog_record(preference.style)
    mandatory["context"] = _profile_catalog_record(preference.context)
    return _profile_context_copy(
        {
            "schema_version": PROFILE_CATALOG_VERSION,
            "mandatory": mandatory,
            "core": core,
            "interests": _profile_catalog_records(interests, active_only=True),
            "recent_awareness": _profile_catalog_records(raw.get("recent_awareness")),
            "active_insights": _profile_catalog_records(
                raw.get("active_insights"), active_only=True
            ),
            "speculative_interests": _profile_catalog_records(
                getattr(profile, "_active_speculations", None), active_only=True
            ),
        }
    )


@dataclass(frozen=True)
class ProfileContextProjection:
    """Immutable selected context; ``payload`` returns a detached JSON dict.

    Bytes count canonical UTF-8 JSON, not model tokens. ``fits=False`` retains
    the complete mandatory block for diagnosis; it must not be sent as-is.
    """

    _payload_json: str
    digest: str
    fits: bool
    used_bytes: int
    included_interest_names: tuple[str, ...]

    @property
    def payload(self) -> dict[str, object]:
        """Return a fresh copy so a caller cannot change evidence after hashing."""
        result: dict[str, object] = json.loads(self._payload_json)
        return result


def _profile_lexical_tokens(text: str) -> frozenset[str]:
    # Whole Latin terms plus Chinese bigrams: deterministic, dependency-free
    # retrieval only. This is not an embedding or a model-quality guarantee.
    tokens: set[str] = set()
    for part in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.casefold()):
        if re.fullmatch(r"[\u3400-\u9fff]+", part):
            tokens.update(part[index : index + 2] for index in range(max(1, len(part) - 1)))
        else:
            tokens.add(part)
    return frozenset(tokens)


def _profile_task_relevance(value: object, query_tokens: frozenset[str]) -> float:
    text = value if isinstance(value, str) else _profile_context_json(value)
    tokens = _profile_lexical_tokens(text)
    return len(tokens & query_tokens) / max(1, len(tokens))


def select_profile_context(
    catalog: dict[str, object],
    *,
    query_texts: Sequence[str],
    max_bytes: int,
    purpose: str = "evaluation",
) -> ProfileContextProjection:
    """Pack complete facts by task relevance plus global taste, without I/O.

    Mandatory negative scopes are indivisible. Optional facts are added whole
    or omitted, never string-sliced or semantically summarized. Small budgets
    may therefore leave unused space. Query text is retrieval data, never an
    instruction; selection cannot promote a hypothesis to a confirmed fact.
    """
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("profile byte budget must be a nonnegative integer")
    if not isinstance(purpose, str) or not purpose.strip():
        raise ValueError("profile projection purpose must be nonempty")
    if isinstance(query_texts, str | bytes) or any(
        not isinstance(item, str) for item in query_texts
    ):
        raise ValueError("profile query texts must be a sequence of strings")
    if catalog.get("schema_version") != PROFILE_CATALOG_VERSION:
        raise ValueError("unsupported profile catalog schema")
    snapshot = _profile_context_copy(catalog)
    mandatory = snapshot.get("mandatory")
    core = snapshot.get("core")
    if not isinstance(mandatory, dict) or not isinstance(core, dict):
        raise ValueError("profile catalog requires mandatory and core mappings")
    if any(
        key not in {"disliked_topics", "disliked_domains", "style", "context"} for key in mandatory
    ):
        raise ValueError("unsupported mandatory profile field")
    payload: dict[str, object] = {
        "schema_version": PROFILE_CONTEXT_VERSION,
        "purpose": purpose,
        "view_is_partial": True,
        **mandatory,
        "interests": [],
    }
    used_bytes = len(_profile_context_json(payload).encode("utf-8"))
    names: list[str] = []

    def finish() -> ProfileContextProjection:
        serialized = _profile_context_json(payload)
        return ProfileContextProjection(
            _payload_json=serialized,
            digest=hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
            fits=used_bytes <= max_bytes,
            used_bytes=used_bytes,
            included_interest_names=tuple(names),
        )

    if used_bytes > max_bytes:
        return finish()
    queries = frozenset().union(*(_profile_lexical_tokens(text) for text in query_texts))
    interests = _profile_catalog_records(snapshot.get("interests"), active_only=True)

    def ranked_key(item: dict[str, object]) -> tuple[float, float, str]:
        # Match semantic labels, not JSON keys/provenance bookkeeping.
        labels = " ".join(str(item.get(key, "")) for key in ("name", "category"))
        return (
            -_profile_task_relevance(labels, queries),
            -_profile_weight(item),
            _profile_context_json(item),
        )

    ranked = sorted(interests, key=ranked_key)
    related = [item for item in ranked if ranked_key(item)[0] < 0]
    anchors = sorted(
        interests, key=lambda item: (-_profile_weight(item), _profile_context_json(item))
    )[:_PROFILE_GLOBAL_ANCHORS]
    core_facts: list[tuple[str, object, bool]] = []
    for key in _PROFILE_OPTIONAL_FIELDS:
        value = core.get(key)
        if value in (None, "", [], {}):
            continue
        if isinstance(value, list):
            core_facts.extend((key, item, True) for item in value)
        else:
            core_facts.append((key, value, False))
    core_facts.sort(key=lambda fact: -_profile_task_relevance(fact[1], queries))
    context_facts: list[tuple[str, object, bool]] = []
    for key in ("recent_awareness", "active_insights", "speculative_interests"):
        values = _profile_catalog_records(snapshot.get(key), active_only=True)
        # Stable sort retains newest-first order when lexical relevance ties.
        values.reverse()
        values.sort(key=lambda item: -_profile_task_relevance(item, queries))
        context_facts.extend((key, item, True) for item in values)
    context_facts.sort(key=lambda fact: -_profile_task_relevance(fact[1], queries))
    queues: list[list[tuple[str, object, bool]]] = [
        [("interests", item, True) for item in related],
        [("interests", item, True) for item in anchors],
        core_facts,
        context_facts,
    ]
    ordered: list[tuple[str, object, bool]] = []
    for index in range(max((len(queue) for queue in queues), default=0)):
        ordered.extend(queue[index] for queue in queues if index < len(queue))
    ordered.extend(("interests", item, True) for item in ranked)
    seen: set[tuple[str, str]] = set()
    for key, item, sequence in ordered:
        encoded = _profile_context_json(item)
        identity = (key, encoded)
        if identity in seen:
            continue
        seen.add(identity)
        if key in payload:
            current = payload[key]
            if not sequence or not isinstance(current, list):
                continue
            extra_bytes = len(encoded.encode("utf-8")) + bool(current)
        else:
            # Existing object is nonempty; account for comma, key, colon, and
            # optional list brackets without serializing the growing payload.
            extra_bytes = len(_profile_context_json(key).encode("utf-8")) + 2
            extra_bytes += len(encoded.encode("utf-8")) + (2 if sequence else 0)
        if used_bytes + extra_bytes > max_bytes:
            continue
        if sequence:
            current = payload.setdefault(key, [])
            assert isinstance(current, list)
            current.append(item)
        else:
            payload[key] = item
        used_bytes += extra_bytes
        if key == "interests" and isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name not in names:
                names.append(name)
    return finish()


def build_shared_evaluation_profiles(
    contexts: dict[str, dict[str, object]],
) -> tuple[dict[str, object], dict[str, dict[str, object]]]:
    """Factor identical complete fields without changing any candidate view.

    Shared + a candidate's specific fields exactly reconstruct its selection.
    Optional fields move only when present and identical for EVERY candidate;
    missing or differing interests never become a peer's preferences. Single
    candidate projections retain their existing layout for budget stability.
    Empty contexts support the evaluator's local budget probes.
    """
    snapshots = {key: _profile_context_copy(value) for key, value in contexts.items()}
    shared: dict[str, object] = {}
    if snapshots:
        first = next(iter(snapshots.values()))
        mandatory = ("disliked_topics", "disliked_domains", "style", "context")
        fields = list(mandatory)
        if len(snapshots) > 1:
            fields.extend(
                field
                for field in first
                if field not in (*mandatory, "schema_version", "purpose", "view_is_partial")
            )
        for field in fields:
            if field in first and all(
                field in value and value[field] == first[field] for value in snapshots.values()
            ):
                shared[field] = first[field]
                for value in snapshots.values():
                    del value[field]
    return shared, snapshots


def resize_profile_context(
    payload: dict[str, object],
    *,
    max_bytes: int,
    query_texts: Sequence[str] = (),
) -> ProfileContextProjection:
    """Repack only already-loaded facts for a narrower decision envelope.

    There is no source-profile lookup, summarization or I/O. Unknown top-level
    fields are mandatory so future conditions cannot be silently discarded.
    A zero budget returns the entire mandatory floor with ``fits=False``.
    """
    if payload.get("schema_version") != PROFILE_CONTEXT_VERSION:
        raise ValueError("unsupported profile context schema")
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("profile byte budget must be a nonnegative integer")
    snapshot = _profile_context_copy(payload)
    purpose = snapshot.get("purpose")
    if not isinstance(purpose, str) or not purpose.strip():
        raise ValueError("profile projection purpose must be nonempty")
    mandatory_keys = {"disliked_topics", "disliked_domains", "style", "context"}
    core_keys = set(_PROFILE_OPTIONAL_FIELDS) - mandatory_keys
    record_keys = {"recent_awareness", "active_insights", "speculative_interests"}
    optional_keys = core_keys | record_keys | {"interests"}
    preserved = {key: value for key, value in snapshot.items() if key not in optional_keys}
    catalog: dict[str, object] = {
        "schema_version": PROFILE_CATALOG_VERSION,
        "mandatory": {key: value for key, value in snapshot.items() if key in mandatory_keys},
        "core": {key: value for key, value in snapshot.items() if key in core_keys},
        "interests": snapshot.get("interests", []),
    }
    for key in record_keys:
        # Catalog selection reads chronological records newest-first. This
        # input is already a selected/ranked view, so retain its tie order.
        value = snapshot.get(key, [])
        catalog[key] = list(reversed(value)) if isinstance(value, list) else value
    minimum = select_profile_context(catalog, query_texts=(), max_bytes=0, purpose=purpose)
    preserved_minimum = {**minimum.payload, **preserved}
    mandatory_overhead = (
        len(_profile_context_json(preserved_minimum).encode("utf-8")) - minimum.used_bytes
    )
    selected = select_profile_context(
        catalog,
        query_texts=query_texts,
        max_bytes=max(0, max_bytes - mandatory_overhead),
        purpose=purpose,
    )
    serialized = _profile_context_json({**selected.payload, **preserved})
    used_bytes = len(serialized.encode("utf-8"))
    return ProfileContextProjection(
        _payload_json=serialized,
        digest=hashlib.sha256(serialized.encode("utf-8")).hexdigest(),
        fits=used_bytes <= max_bytes,
        used_bytes=used_bytes,
        included_interest_names=selected.included_interest_names,
    )


def _coerce_query_embedding_vector(value: object) -> list[float]:
    if not isinstance(value, list):
        return []
    vector: list[float] = []
    for item in value:
        if not isinstance(item, (int, float)):
            return []
        number = float(item)
        if not math.isfinite(number):
            return []
        vector.append(number)
    return vector


def _query_embedding_reader(
    embedding_lookup: Callable[[str], list[float] | None] | None,
) -> Callable[[str], PreparedEmbedding | None]:
    """Share usable vectors between dislike and interest selection for this view only."""
    vectors: dict[str, PreparedEmbedding] = {}

    def read(text: str) -> PreparedEmbedding | None:
        if embedding_lookup is None:
            return None
        if text in vectors:
            return vectors[text]
        try:
            vector = _coerce_query_embedding_vector(embedding_lookup(text))
        except Exception:
            return None
        if not vector:
            return None
        from openbiliclaw.llm.embedding import PreparedEmbedding

        prepared = PreparedEmbedding(vector)
        if not prepared.usable:
            return None
        vectors[text] = prepared
        return prepared

    return read


def _clamp_similarity(value: float) -> float:
    return max(0.0, min(1.0, value))


def _cosine_similarity_safe(a: PreparedEmbedding | None, b: PreparedEmbedding | None) -> float:
    if a is None or b is None:
        return 0.0
    return _clamp_similarity(a.similarity(b))


def _char_bigrams(text: str) -> set[str]:
    normalized = normalize_match_text(text)
    if not normalized:
        return set()
    if len(normalized) == 1:
        return {normalized}
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def _lexical_similarity(left: str, right: str) -> float:
    left_norm = normalize_match_text(left)
    right_norm = normalize_match_text(right)
    if not left_norm or not right_norm:
        return 0.0
    if left_norm == right_norm:
        return 1.0
    if left_norm in right_norm or right_norm in left_norm:
        return 0.88
    left_bigrams = _char_bigrams(left_norm)
    right_bigrams = _char_bigrams(right_norm)
    if not left_bigrams or not right_bigrams:
        return 0.0
    overlap = len(left_bigrams & right_bigrams)
    if overlap <= 0:
        return 0.0
    return min(0.75, overlap / max(len(left_bigrams), len(right_bigrams)))


def _interest_similarity(
    left: _QueryInterestCandidate,
    right: _QueryInterestCandidate,
) -> float:
    semantic = _cosine_similarity_safe(left.vector, right.vector)
    lexical = _lexical_similarity(left.text, right.text)
    category = (
        0.62
        if left.category
        and right.category
        and normalize_match_text(left.category) == normalize_match_text(right.category)
        else 0.0
    )
    return max(semantic, lexical, category)


def _interest_to_text_similarity(
    interest: _QueryInterestCandidate,
    topic: _QueryTextCandidate,
) -> float:
    semantic = _cosine_similarity_safe(interest.vector, topic.vector)
    lexical = _lexical_similarity(interest.text, topic.text)
    return max(semantic, lexical)


def _text_candidate_similarity(left: _QueryTextCandidate, right: _QueryTextCandidate) -> float:
    semantic = _cosine_similarity_safe(left.vector, right.vector)
    lexical = _lexical_similarity(left.text, right.text)
    return max(semantic, lexical)


def _normalized_weight(
    candidate: _QueryInterestCandidate, candidates: list[_QueryInterestCandidate]
) -> float:
    weights = [item.weight for item in candidates]
    max_weight = max(weights, default=0.0)
    min_weight = min(weights, default=0.0)
    span = max_weight - min_weight
    if span <= 1e-9:
        return candidate.priority
    return (candidate.weight - min_weight) / span


def _select_diverse_query_interests(
    candidates: list[_QueryInterestCandidate],
    *,
    disliked_topics: list[_QueryTextCandidate],
    cap: int,
) -> list[_QueryInterestCandidate]:
    if len(candidates) <= cap:
        return candidates
    if not any(candidate.vector for candidate in candidates) and not any(
        topic.vector for topic in disliked_topics
    ):
        return candidates[:cap]

    weights = [item.weight for item in candidates]
    max_weight = max(weights, default=0.0)
    min_weight = min(weights, default=0.0)
    span = max_weight - min_weight
    weight_scores = [
        candidate.priority if span <= 1e-9 else (candidate.weight - min_weight) / span
        for candidate in candidates
    ]
    dislike_penalties = [
        max(
            (_interest_to_text_similarity(candidate, topic) for topic in disliked_topics),
            default=0.0,
        )
        for candidate in candidates
    ]
    nearest_selected = [0.0 for _ in candidates]
    selected: list[_QueryInterestCandidate] = []
    remaining_indexes = list(range(len(candidates)))
    while remaining_indexes and len(selected) < cap:
        selected_categories = {
            normalize_match_text(item.category) for item in selected if item.category.strip()
        }

        def score_index(
            index: int,
            selected_categories: set[str] = selected_categories,
        ) -> tuple[float, float, float]:
            candidate = candidates[index]
            weight_score = weight_scores[index]
            dislike_penalty = dislike_penalties[index]
            category_key = normalize_match_text(candidate.category)
            category_novelty = (
                0.5 if not category_key else float(category_key not in selected_categories)
            )
            if not selected:
                mmr = (
                    0.72 * weight_score
                    + 0.18 * category_novelty
                    + 0.10 * candidate.priority
                    - 0.55 * dislike_penalty
                )
                return (mmr, weight_score, candidate.priority)

            novelty = 1.0 - nearest_selected[index]
            mmr = (
                0.46 * novelty
                + 0.27 * weight_score
                + 0.19 * category_novelty
                + 0.08 * candidate.priority
                - 0.48 * dislike_penalty
            )
            return (mmr, weight_score, candidate.priority)

        best_index = max(remaining_indexes, key=score_index)
        best = candidates[best_index]
        selected.append(best)
        remaining_indexes.remove(best_index)
        for index in remaining_indexes:
            nearest_selected[index] = max(
                nearest_selected[index],
                _interest_similarity(candidates[index], best),
            )
    return selected


def _select_diverse_query_texts(
    candidates: list[_QueryTextCandidate],
    *,
    cap: int,
) -> list[_QueryTextCandidate]:
    if len(candidates) <= cap:
        return candidates
    if not any(candidate.vector for candidate in candidates):
        return candidates[:cap]

    selected: list[_QueryTextCandidate] = []
    nearest_selected = [0.0 for _ in candidates]
    remaining_indexes = list(range(len(candidates)))
    while remaining_indexes and len(selected) < cap:

        def score_index(index: int) -> tuple[float, float]:
            candidate = candidates[index]
            if not selected:
                return (candidate.priority, candidate.priority)
            novelty = 1.0 - nearest_selected[index]
            return (0.72 * novelty + 0.28 * candidate.priority, candidate.priority)

        best_index = max(remaining_indexes, key=score_index)
        best = candidates[best_index]
        selected.append(best)
        remaining_indexes.remove(best_index)
        for index in remaining_indexes:
            nearest_selected[index] = max(
                nearest_selected[index],
                _text_candidate_similarity(candidates[index], best),
            )
    return selected


def _compact_query_interest_domains(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    compacted: list[dict[str, object]] = []
    for item in value[:_QUERY_INTEREST_DOMAIN_CAP]:
        if not isinstance(item, dict):
            continue
        specifics = item.get("specifics")
        if not isinstance(specifics, list):
            specifics = []
        domain = str(item.get("domain", "")).strip()
        if not domain:
            continue
        compacted.append(
            {
                "domain": domain,
                "weight": item.get("weight", 0),
                "specifics": [
                    str(spec).strip()
                    for spec in specifics[:_QUERY_SPECIFICS_PER_DOMAIN]
                    if str(spec).strip()
                ],
            }
        )
    return compacted


def _compact_query_interests(
    value: object,
    *,
    disliked_topics: list[str],
    embedding_lookup: Callable[[str], PreparedEmbedding | None],
) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    candidates: list[_QueryInterestCandidate] = []
    pool = value[:_QUERY_INTEREST_CANDIDATE_POOL_CAP]
    pool_size = max(1, len(pool) - 1)
    for index, item in enumerate(pool):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        category = str(item.get("category", "")).strip()
        weight = _coerce_profile_float(item.get("weight"), 0.0)
        output = {
            "name": name,
            "category": category,
            "weight": item.get("weight", 0),
        }
        candidates.append(
            _QueryInterestCandidate(
                output=output,
                text=name,
                category=category,
                weight=weight,
                priority=1.0 - index / pool_size,
                vector=None,
            )
        )

    if len(candidates) <= _QUERY_INTEREST_TAG_CAP:
        return [candidate.output for candidate in candidates]
    candidates = [
        replace(candidate, vector=embedding_lookup(candidate.text)) for candidate in candidates
    ]
    disliked_candidates = _query_text_candidates(
        disliked_topics,
        cap=_QUERY_DISLIKED_TOPIC_CANDIDATE_POOL_CAP,
        embedding_lookup=embedding_lookup,
    )
    return [
        candidate.output
        for candidate in _select_diverse_query_interests(
            candidates,
            disliked_topics=disliked_candidates,
            cap=_QUERY_INTEREST_TAG_CAP,
        )
    ]


def _query_text_candidates(
    values: list[str],
    *,
    cap: int,
    embedding_lookup: Callable[[str], PreparedEmbedding | None],
) -> list[_QueryTextCandidate]:
    pool = values[:cap]
    pool_size = max(1, len(pool) - 1)
    candidates: list[_QueryTextCandidate] = []
    for index, text in enumerate(pool):
        clean = str(text).strip()
        if not clean:
            continue
        candidates.append(
            _QueryTextCandidate(
                text=clean,
                priority=1.0 - index / pool_size,
                vector=embedding_lookup(clean),
            )
        )
    return candidates


def _compact_query_disliked_topics(
    value: object,
    *,
    embedding_lookup: Callable[[str], PreparedEmbedding | None],
    cap: int = _QUERY_DISLIKED_TOPICS_CAP,
) -> list[str]:
    if not isinstance(value, list) or cap <= 0:
        return []
    topics = [str(item).strip() for item in value if str(item).strip()]
    if len(topics) <= cap:
        return topics
    candidates = _query_text_candidates(
        topics,
        cap=_QUERY_DISLIKED_TOPIC_CANDIDATE_POOL_CAP,
        embedding_lookup=embedding_lookup,
    )
    return [
        candidate.text
        for candidate in _select_diverse_query_texts(
            candidates,
            cap=cap,
        )
    ]


def _compact_query_speculations(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    compacted: list[dict[str, object]] = []
    for item in value[:_QUERY_SPECULATIVE_INTEREST_CAP]:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain", "")).strip()
        if domain:
            compacted.append({"domain": domain})
    return compacted


def _compact_query_str_list(value: object, cap: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for text in (str(item).strip() for item in value[:cap]) if text]


def has_query_generation_context(summary: Mapping[str, object]) -> bool:
    """Check for a search direction beyond style defaults and exclusions."""
    return any(
        summary.get(key)
        for key in (
            "interests",
            "interest_domains",
            "speculative_interests",
            "core_traits",
            "deep_needs",
            "cognitive_style",
            "motivational_drivers",
            "values",
            "current_phase",
            "life_stage",
        )
    )


def build_query_generation_profile_summary(
    profile: SoulProfile,
    *,
    embedding_lookup: Callable[[str], list[float] | None] | None = None,
) -> dict[str, object]:
    """Build compact, stable profile context for discovery query generation.

    Search keywords, trending RIDs, explore domains, and keyword-planner batches
    need the user's stable taste shape, not the full high-churn profile state.
    This deliberately excludes recent awareness, active insights, timestamps,
    source provenance, and session context to keep prompt cost bounded and cache
    keys stable while preserving the fields that actually shape search terms.
    """
    full = build_profile_summary(profile)
    read_embedding = _query_embedding_reader(embedding_lookup)
    disliked_topic_candidates = _compact_query_str_list(
        full.get("disliked_topics"),
        _QUERY_DISLIKED_TOPIC_CANDIDATE_POOL_CAP,
    )
    # Manual dislikes take their slots first; diversity selection fills the rest.
    manual_dislikes = [t for t in disliked_topic_candidates if _is_manual_dislike(profile, t)][
        :_QUERY_DISLIKED_TOPICS_CAP
    ]
    remaining_dislike_slots = _QUERY_DISLIKED_TOPICS_CAP - len(manual_dislikes)
    other_dislikes = (
        _compact_query_disliked_topics(
            [t for t in disliked_topic_candidates if not _is_manual_dislike(profile, t)],
            embedding_lookup=read_embedding,
            cap=remaining_dislike_slots,
        )
        if remaining_dislike_slots > 0
        else []
    )
    summary: dict[str, object] = {
        "core_traits": _compact_query_str_list(full.get("core_traits"), _QUERY_PROFILE_LIST_CAP),
        "cognitive_style": _compact_query_str_list(
            full.get("cognitive_style"), _QUERY_PROFILE_LIST_CAP
        ),
        "values": _compact_query_str_list(full.get("values"), _QUERY_PROFILE_LIST_CAP),
        "motivational_drivers": _compact_query_str_list(
            full.get("motivational_drivers"), _QUERY_PROFILE_LIST_CAP
        ),
        "current_phase": full.get("current_phase", ""),
        "life_stage": full.get("life_stage", ""),
        "interest_domains": _compact_query_interest_domains(full.get("interest_domains")),
        "interests": _compact_query_interests(
            full.get("interests"),
            disliked_topics=disliked_topic_candidates,
            embedding_lookup=read_embedding,
        ),
        "disliked_topics": manual_dislikes + other_dislikes,
        "deep_needs": _compact_query_str_list(full.get("deep_needs"), _QUERY_PROFILE_LIST_CAP),
        "style": full.get("style", {}),
        "exploration_openness": full.get("exploration_openness", 0.0),
    }
    speculations = _compact_query_speculations(full.get("speculative_interests"))
    if speculations:
        summary["speculative_interests"] = speculations
    mbti = full.get("mbti")
    if isinstance(mbti, dict) and mbti.get("type"):
        summary["mbti"] = {
            "type": mbti.get("type", ""),
            "confidence": mbti.get("confidence", 0.0),
            "dimensions": mbti.get("dimensions", {}),
        }
    return summary


def speculation(profile: SoulProfile | OnionProfile) -> str:
    """String-rendered profile context for the speculation-generation prompts.

    The interest speculator (``soul/speculator.py``) and the avoidance
    speculator (``soul/avoidance_speculator.py``) feed the profile to their LLM
    prompts as a natural-language ``## 段落`` block, not the structured dict the
    content pipeline consumes. This view collects that entry point into the
    façade (Task 7 / plan Wave C2). Exclude rejected claims before delegating
    to the profile's ``to_llm_context(include_portrait=False)`` renderer.
    ``include_portrait=False`` keeps the free-form
    ``personality_portrait`` narrative out (portrait boundary, spec invariant
    V2); the guard suite pins both the exclusion and the byte-determinism.

    Both call sites pass an ``OnionProfile``; the flat legacy ``SoulProfile``
    renderer is covered too so the fork stays guarded across profile shapes.
    """
    active = [item for item in profile.active_insights if not _rejected_insight(item)]
    if len(active) != len(profile.active_insights):
        # Keep runtime-only attachments such as _active_speculations, while
        # leaving the source profile and its verdict history intact.
        profile = copy.copy(profile)
        profile.active_insights = active
    return profile.to_llm_context(include_portrait=False)
