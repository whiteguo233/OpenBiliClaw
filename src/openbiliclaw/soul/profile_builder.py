"""Structured initial soul-profile generation."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

from openbiliclaw.llm.base import LLMProviderError, LLMResponse
from openbiliclaw.llm.json_utils import (
    DEFAULT_STRUCTURED_MAX_TOKENS,
    format_parse_failure,
    parse_llm_json_tolerant,
)
from openbiliclaw.llm.prompts import build_soul_profile_prompt
from openbiliclaw.llm.service import LLMServiceError
from openbiliclaw.llm.task_options import call_accepts_keyword, without_core_memory_kwargs
from openbiliclaw.sources.event_format import normalize_history_view

from .profile import SoulProfile, awareness_note_from_dict, insight_hypothesis_from_dict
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


def _history_weight(item: dict[str, Any]) -> float:
    """How representative this row is of the user, not how recent it is."""
    item = normalize_history_view(item)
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
    dated = [(idx, item, _history_timestamp(item)) for idx, item in enumerate(items)]
    timestamps = [ts for _, _, ts in dated if ts > 0]
    if len(timestamps) < len(dated) // 2:
        return items[:limit]  # not enough time signal to bucket honestly

    picked: list[tuple[int, dict[str, Any], float]] = []
    chosen: set[int] = set()

    reserve = int(limit * _HISTORY_STRONG_RESERVE)
    by_weight = sorted(dated, key=lambda row: (-_history_weight(row[1]), row[2], row[0]))
    for row in by_weight:
        if len(picked) >= reserve or _history_weight(row[1]) < _STRONG_HISTORY_WEIGHT:
            break
        picked.append(row)
        chosen.add(id(row[1]))

    remaining = limit - len(picked)
    if remaining > 0:
        ordered = sorted(
            (row for row in dated if id(row[1]) not in chosen),
            key=lambda row: (row[2], row[0]),
        )
        span = max(1, len(ordered))
        buckets: list[list[tuple[int, dict[str, Any], float]]] = [
            [] for _ in range(_HISTORY_TIME_BUCKETS)
        ]
        for position, row in enumerate(ordered):
            index = min(_HISTORY_TIME_BUCKETS - 1, position * _HISTORY_TIME_BUCKETS // span)
            buckets[index].append(row)
        for bucket_index, bucket in enumerate(buckets):
            share = remaining // max(1, _HISTORY_TIME_BUCKETS - bucket_index)
            ranked = sorted(bucket, key=lambda row: (-_history_weight(row[1]), row[2]))
            take = ranked[:share]
            picked.extend(take)
            chosen.update(id(taken[1]) for taken in take)
            remaining -= len(take)
        if remaining > 0:  # thin buckets left budget on the table
            leftovers = sorted(
                (row for row in dated if id(row[1]) not in chosen),
                key=lambda row: (-_history_weight(row[1]), row[2]),
            )
            picked.extend(leftovers[:remaining])
    return [row[1] for row in sorted(picked, key=lambda row: (row[2], row[0]))]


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
        history_summary = self._summarize_history(history)
        try:
            return await self._build_from_summary(
                history_summary=history_summary,
                preference=preference,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
            )
        except SoulProfileBuildError as exc:
            from openbiliclaw.llm.sponsored_adapter import uses_sponsored_route

            if (
                not preference
                and len(history) < 100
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
                        isinstance(exc, _MissingInformationPreferencesError)
                        or uses_sponsored_route(self.registry, "soul.profile_build")
                    ),
                ),
                preference=preference,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
            )

    async def _build_from_summary(
        self,
        *,
        history_summary: dict[str, object],
        preference: dict[str, Any],
        awareness_notes: list[dict[str, Any]],
        active_insights: list[dict[str, Any]],
    ) -> SoulProfile:
        from openbiliclaw.llm.sponsored_adapter import uses_sponsored_route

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
        source_grounding = uses_sponsored_route(self.registry, "soul.profile_build")
        passive_grounding = source_grounding and not personal_evidence
        raw_mix = preference.get("source_platform_mix") if isinstance(preference, dict) else None
        source_mix = raw_mix if isinstance(raw_mix, dict) and raw_mix else None
        messages = build_soul_profile_prompt(
            history_summary=history_summary,
            preference_summary=preference,
            recent_awareness=awareness_notes,
            active_insights=active_insights,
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
        payload = self._parse_response(response.content)
        if not personal_evidence:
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

    def _parse_response(self, content: str) -> dict[str, object]:
        if not content.strip():
            raise SoulProfileBuildError("LLM returned an empty soul profile.")
        parsed = parse_llm_json_tolerant(content)
        if parsed is None:
            exc = ValueError("unrecoverable JSON")
            logger.error(
                "%s",
                format_parse_failure(content, exc, label="soul profile"),
            )
            raise SoulProfileBuildError(
                f"LLM returned invalid JSON for soul profile (raw_len={len(content.strip())})"
            )
        if not isinstance(parsed, dict):
            raise SoulProfileBuildError("LLM soul profile response must be a JSON object.")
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

        if "life_stage" not in payload:
            payload["life_stage"] = ""
            defaulted.append("life_stage")
        if not str(payload.get("current_phase", "")).strip():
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
                try:
                    strength = float(entry.get("strength", 0.5))
                except (TypeError, ValueError):
                    strength = 0.5
                # A "pole strength" below 0.5 is self-contradictory (it would
                # argue for the other pole); 1.0 is the ceiling by schema.
                clamped = round(min(1.0, max(0.5, strength)), 4)
                dimensions[axis] = {"pole": pole, "strength": clamped}
                strengths[axis] = clamped

        declared = str(raw.get("type") or "").strip().upper()
        derived = "".join(str(dimensions[axis]["pole"]) for axis in axes if axis in dimensions)
        if dimensions and derived != declared:
            logger.warning(
                "soul profile mbti: declared type %r disagrees with dimension poles %r; "
                "using the dimensions",
                declared,
                derived,
            )
            declared = derived

        try:
            confidence = float(raw.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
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
            normalized["inferred_from"] = [str(item) for item in inferred_from if str(item)]
        payload["mbti"] = normalized

    def _validate_payload(self, payload: Mapping[str, object]) -> None:
        if "personality_portrait" not in payload:
            raise SoulProfileBuildError(
                "LLM soul profile response is missing fields: personality_portrait"
            )

        portrait = str(payload.get("personality_portrait", "")).strip()
        portrait_len = len(portrait)
        if portrait_len < 30 or portrait_len > 500:
            raise SoulProfileBuildError(
                f"LLM soul profile portrait length out of range "
                f"(got {portrait_len}, expected 30-500 chars)."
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
            if item.get("_favorites_summary"):
                favorites_summary = str(item["_favorites_summary"])
            elif item.get("_following_summary"):
                following_summary = str(item["_following_summary"])
            else:
                regular_items.append(item)

        # Representative sampling replaces "whatever arrived first". Everything
        # below derives from this sample, so titles / contexts / recent / older
        # all describe the same rows rather than three different prefixes.
        sampled_items = _sample_representative(regular_items, _HISTORY_SAMPLE_LIMIT)
        titles = [
            str(item.get("title", "")).strip()
            for item in sampled_items
            if item.get("title") and item.get("event_type") != "dialogue"
        ]
        # Extract authors from multiple possible field names
        authors: list[str] = []
        for item in regular_items:  # frequency ranking stays on the full set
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

        # v0.3.23+: per-item natural-language context. For history rows
        # that already carry ``context`` (xhs items, future sources that
        # plumbed through event_format) we use it verbatim. For raw B站
        # history items we synthesize from event_format.format_event_context
        # so the LLM sees a uniform stream of "在 X 平台干了 Y" sentences
        # regardless of where the signal originated. This makes
        # cross-platform behaviour readable instead of forcing the model
        # to reverse-engineer it from titles + author lists.
        from openbiliclaw.sources.event_format import (
            SOURCE_BILIBILI,
            format_event_context,
        )

        def _item_context(item: dict[str, Any]) -> str:
            existing = str(item.get("context", "")).strip()
            if existing:
                return existing
            raw_metadata = item.get("metadata")
            metadata: dict[str, Any] = raw_metadata if isinstance(raw_metadata, dict) else {}
            source_platform = (
                str(item.get("source_platform", "")).strip()
                or str(metadata.get("source_platform", "")).strip()
                or SOURCE_BILIBILI  # legacy raw-B站-history default
            )
            event_type = (
                str(item.get("event_type", "")).strip()
                or "view"  # raw history items are implicitly views
            )
            title = str(item.get("title", "")).strip()
            author = (
                str(item.get("author_name", "")).strip()
                or str(item.get("author", "")).strip()
                or str(item.get("up_name", "")).strip()
                or str(metadata.get("author", "") or metadata.get("up_name", "") or "").strip()
            )
            if not title:
                return ""
            return format_event_context(
                event_type=event_type,
                source_platform=source_platform,
                title=title,
                author=author,
            )

        # Only source timestamps establish chronology. Sampling is ascending,
        # so taking its first 30% used to label the oldest records as recent.
        # Unknown dates remain in the main summary; ties stay in one group.
        recent_titles: list[str] = []
        older_titles: list[str] = []
        recent_contexts: list[str] = []
        older_contexts: list[str] = []
        source_times = sorted(t for item in sampled_items if (t := _history_timestamp(item)) > 0)
        cutoff_time = (
            source_times[-max(1, math.ceil(len(source_times) * 0.3))] if source_times else None
        )
        for item in sampled_items:
            timestamp = _history_timestamp(item)
            if timestamp <= 0 or cutoff_time is None:
                continue
            title = str(item.get("title", "")).strip()
            if not title:
                continue
            ctx_line = _item_context(item)
            if timestamp >= cutoff_time:
                recent_titles.append(title)
                if ctx_line:
                    recent_contexts.append(ctx_line)
            else:
                older_titles.append(title)
                if ctx_line:
                    older_contexts.append(ctx_line)

        # Cap context lists to keep prompt token cost bounded. Each line
        # is ~30 chars Chinese ≈ 60-90 tokens; 50 + 50 + 100 ≈ 12k tokens
        # additional payload at the worst case, comparable to the existing
        # titles[:100] payload.
        all_contexts: list[str] = []
        for item in sampled_items:
            ctx_line = _item_context(item)
            if ctx_line:
                all_contexts.append(ctx_line)

        summary: dict[str, object] = {
            "count": len(regular_items),
            "titles": titles,
            "authors": top_authors,
        }
        from .event_provenance import event_metadata, event_type_of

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
                f"共 {len(regular_items)} 条历史，按「时间分布 + 代表性权重」抽取 "
                f"{len(sampled_items)} 条送入分析："
                "先按时间分成若干段保证长期兴趣不被最近行为淹没，"
                "段内优先收藏/点赞/投币等明确互动与高完播内容，"
                "短暂划走的内容只保留少量。titles / contexts 描述的是同一批被抽中的行为。"
            )
        if all_contexts:
            summary["contexts"] = all_contexts
            summary["contexts_hint"] = (
                "contexts 是 v0.3.22+ 跨源统一的事件自然语言摘要,"
                "每行一个'在 X 平台干了 Y'。优先以 contexts 来理解用户行为,"
                "titles / authors / favorites_summary / following_summary "
                "可作为细化的结构化补充。"
            )
        if recent_titles:
            summary["recent_titles"] = recent_titles
            summary["recent_hint"] = (
                f"以下{len(recent_titles)}条属于有来源时间的样本中较新的约30%；"
                "相同时间不拆分，未定时事件不参与新旧比较，不代表最近几天。"
            )
        if older_titles:
            summary["older_titles"] = older_titles
        if recent_contexts:
            summary["recent_contexts"] = recent_contexts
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
        return [str(item).strip() for item in raw_value if str(item).strip()]
