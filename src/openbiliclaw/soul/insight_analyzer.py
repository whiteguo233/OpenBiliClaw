"""Insight-layer generation from awareness and preference context."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from difflib import SequenceMatcher
from typing import Protocol

from openbiliclaw.llm.base import LLMBudgetExhaustedError, LLMProviderError, LLMResponse
from openbiliclaw.llm.json_utils import (
    DEFAULT_STRUCTURED_MAX_TOKENS,
    extract_llm_json_groups_with_stats,
    extract_llm_json_list,
    finite_model_number,
    format_parse_failure,
    model_text,
    model_text_items,
)
from openbiliclaw.llm.prompts import build_insight_prompt
from openbiliclaw.llm.service import LLMServiceError
from openbiliclaw.llm.task_options import without_core_memory_kwargs
from openbiliclaw.soul.event_prompt_views import normalize_cognition_input_view

from .profile import AwarenessNote, InsightHypothesis
from .provenance_repair import is_mbti_evidence

logger = logging.getLogger(__name__)

# Default production dedup similarity. Calibrated to collapse obvious wording
# variants without merging distinct directions; can be tuned if users want
# even tighter integration.
_INSIGHT_DEDUP_SIMILARITY_THRESHOLD = 0.65
# A bare status message is not evidence about the user. Match the entire
# field, never a negative phrase inside an observation or a user quote.
_NO_UPDATE = re.compile(
    r"(?:本次|本批次?|本轮)?(?:暂无|没有|无)(?:新(?:增)?的?)?(?:数据|记录|更新(?:记录)?)[。.!！]?"
)
_DATE_ONLY = re.compile(r"(?:\d{4}-\d{2}-\d{2}|\d{4}年\d{1,2}月\d{1,2}日)[。.]?")
_INSIGHT_ARRAY_KEYS = (
    "results",
    "items",
    "insights",
    "hypotheses",
    "data",
    "output",
    "list",
    "array",
)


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


class InsightGenerationError(Exception):
    """Raised when insight generation fails or returns invalid data."""


@dataclass
class InsightAnalyzer:
    """Generate and merge structured insight hypotheses."""

    registry: SupportsCoreMemoryTask
    cognition_prompt_view: str = "legacy"

    def __post_init__(self) -> None:
        if not hasattr(self.registry, "complete_structured_task"):
            raise TypeError("InsightAnalyzer requires a service with complete_structured_task().")
        self.cognition_prompt_view = normalize_cognition_input_view(self.cognition_prompt_view)

    async def analyze(
        self,
        *,
        awareness_notes: list[AwarenessNote],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_insights: list[InsightHypothesis] | None = None,
        max_tokens: int = DEFAULT_STRUCTURED_MAX_TOKENS,
    ) -> list[InsightHypothesis]:
        if awareness_notes:
            awareness_notes = [
                note
                for note in awareness_notes
                if note.trend.strip()
                or note.emotion_guess.strip()
                or not _NO_UPDATE.fullmatch(note.observation.strip())
            ]
            if not awareness_notes:
                return []
        messages = build_insight_prompt(
            awareness_notes=[self._note_to_dict(note) for note in awareness_notes],
            preference_summary=preference,
            soul_profile=soul_profile,
            existing_hypotheses=[
                self._hypothesis_to_context_dict(item) for item in (existing_insights or [])
            ],
            input_view=self.cognition_prompt_view,
        )
        try:
            complete_structured = self.registry.complete_structured_task
            response = await complete_structured(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=max_tokens,
                caller="soul.insight",
                **without_core_memory_kwargs(complete_structured),
            )
        except LLMBudgetExhaustedError:
            # Local admission control: stop the insight chunks without a retry.
            raise
        except (LLMProviderError, LLMServiceError) as exc:
            raise InsightGenerationError(str(exc)) from exc
        payload = self._parse_response(response.content)
        core = soul_profile.get("core")
        mbti = core.get("mbti") if isinstance(core, dict) else soul_profile.get("mbti")
        label = model_text(mbti.get("type")) if isinstance(mbti, dict) else ""
        hypotheses = [
            self._build_hypothesis(item, mbti_type=label)
            for item in payload
            if isinstance(item, dict) and model_text(item.get("hypothesis"))
        ]
        # A model can quote a rejected claim or cite its own answer. Only
        # exempt a verbatim observation, never a substring of a user denial.
        claims = {self._normalize_text(row.hypothesis) for row in existing_insights or ()}
        claims.update(self._normalize_text(row.hypothesis) for row in hypotheses)
        claims.difference_update(self._normalize_text(row.observation) for row in awareness_notes)
        for item in hypotheses:
            item.evidence = [
                line for line in item.evidence if self._normalize_text(line) not in claims
            ]
        # Normalization can discard every evidence element, e.g. when a model
        # copies note objects or emits only placeholders. Do not promote a
        # guess or consume the batch if it produced no supported hypotheses.
        supported = [item for item in hypotheses if item.evidence]
        if payload and not supported:
            raise InsightGenerationError("LLM returned no hypothesis with text evidence.")
        return supported

    @staticmethod
    def _merge_confidence(
        current: InsightHypothesis,
        incoming: InsightHypothesis,
        verdict: str,
    ) -> float:
        """Combine an existing score with a fresh pass, respecting user verdicts.

        - ``rejected``: the user said 不准. A later pass is the same model
          re-reading the same kind of behaviour, so it must not talk the score
          back up — that silently undid the rejection and re-queued the
          hypothesis in the 待聊 list. The score may still fall further.
        - ``confirmed``: the user said 准. One weak pass should not demote it
          below the confirm floor, but it can still rise.
        - never judged: track the latest evidence in *both* directions. The old
          ``max()`` meant a hypothesis that scored high once stayed high forever
          no matter how the behaviour changed.
        """
        if verdict == "rejected":
            return round(min(current.confidence, incoming.confidence), 4)
        if verdict == "confirmed":
            return round(max(current.confidence, incoming.confidence), 4)
        return round(incoming.confidence, 4)

    @staticmethod
    def _dedupe_norm_title(value: str) -> str:
        return re.sub(r"[\W_]+", "", value).lower()

    @staticmethod
    def _same_semantic_state(current: InsightHypothesis, incoming: InsightHypothesis) -> bool:
        """Whether two near-duplicate hypotheses can fold without losing verdict state.

        Conflicting explicit verdicts (``confirmed`` vs ``rejected``) stay
        separate, whereas an unjudged LLM rephrasing (``user_verdict == ""``)
        folds into an existing judged entry so rejected hypotheses cannot
        resurrect through minor wording changes.
        """
        if current.user_verdict and incoming.user_verdict:
            return current.user_verdict == incoming.user_verdict
        if current.user_verdict and not incoming.user_verdict:
            return not (current.user_verdict == "rejected" and incoming.validated)
        if not current.user_verdict and incoming.user_verdict:
            return not (incoming.user_verdict == "rejected" and current.validated)
        return current.validated == incoming.validated

    @staticmethod
    def _merged_validated(
        current: InsightHypothesis,
        incoming: InsightHypothesis,
        verdict: str,
    ) -> bool:
        if verdict == "rejected":
            return False
        if verdict == "confirmed":
            return True
        return current.validated or incoming.validated

    @classmethod
    def _is_near_duplicate(
        cls,
        existing: InsightHypothesis,
        incoming: InsightHypothesis,
    ) -> bool:
        left = cls._dedupe_norm_title(existing.hypothesis)
        right = cls._dedupe_norm_title(incoming.hypothesis)
        if left == right:
            return True
        # Keep short labels apart; they are usually deliberate distinct topics.
        if len(left) < 20 or len(right) < 20:
            return False
        return SequenceMatcher(None, left, right).ratio() >= _INSIGHT_DEDUP_SIMILARITY_THRESHOLD

    @classmethod
    def dedupe_hypotheses(
        cls,
        insights: list[InsightHypothesis],
    ) -> list[InsightHypothesis]:
        """Deduplicate one stored insight list in-place style.

        This is used at persistence boundaries so the production backlog does
        not keep growing with near-copies.  Conflicting user states are kept
        separate because they represent different semantic information.
        """
        kept: list[InsightHypothesis] = []
        for item in insights:
            match_index = None
            for index, current in enumerate(kept):
                if not cls._is_near_duplicate(current, item):
                    continue
                if cls._dedupe_norm_title(current.hypothesis) != cls._dedupe_norm_title(
                    item.hypothesis
                ) and not cls._same_semantic_state(current, item):
                    continue
                match_index = index
                break
            if match_index is None:
                kept.append(item)
                continue
            current = kept[match_index]
            verdict = current.user_verdict or item.user_verdict
            kept[match_index] = InsightHypothesis(
                hypothesis=current.hypothesis or item.hypothesis,
                evidence=sorted({*current.evidence, *item.evidence}),
                confidence=cls._merge_confidence(current, item, verdict),
                validated=cls._merged_validated(current, item, verdict),
                created_at=current.created_at or item.created_at,
                user_verdict=verdict,
                last_seen_at=max(current.last_seen_at, item.last_seen_at),
            )
        return kept

    def merge_insights(
        self,
        existing: list[InsightHypothesis],
        incoming: list[InsightHypothesis],
    ) -> list[InsightHypothesis]:
        """Merge hypotheses by normalized text and near-duplicate wording.

        Production-stage deduplication happens here, before new hypotheses are
        persisted, so the insight layer does not accumulate a dozen copies of
        the same observation with slightly different wording.  Conflicting user
        states (confirmed vs rejected vs unjudged) are kept separate because
        they carry different semantic signal.
        """
        merged: list[InsightHypothesis] = list(existing)
        for item in incoming:
            match_index = None
            for index, current in enumerate(merged):
                if not self._is_near_duplicate(current, item):
                    continue
                # Exact matches keep the existing merge semantics even across
                # states.  Near-duplicate matches are only folded when both
                # sides are in the same semantic state, otherwise we would
                # collapse a reject into a confirm and lose the user verdict.
                if self._dedupe_norm_title(current.hypothesis) != self._dedupe_norm_title(
                    item.hypothesis
                ) and not self._same_semantic_state(current, item):
                    continue
                match_index = index
                break
            if match_index is None:
                merged.append(item)
                continue
            current = merged[match_index]
            verdict = current.user_verdict or item.user_verdict
            merged[match_index] = InsightHypothesis(
                hypothesis=current.hypothesis or item.hypothesis,
                evidence=sorted({*current.evidence, *item.evidence}),
                confidence=self._merge_confidence(current, item, verdict),
                validated=self._merged_validated(current, item, verdict),
                created_at=current.created_at or item.created_at,
                user_verdict=verdict,
                last_seen_at=max(current.last_seen_at, item.last_seen_at),
            )
        return merged

    def _parse_response(self, content: str) -> list[object]:
        payload = extract_llm_json_list(
            content,
            wrapper_keys=_INSIGHT_ARRAY_KEYS,
            allow_singleton=True,
            item_predicate=lambda item: bool(model_text(item.get("hypothesis"))),
            preserve_invalid_slots=True,
        )
        if payload is not None:
            return list(payload)

        # An explicit [] consumes the note batch. Repairing a truncated root
        # here would silently advance the durable cursor or invent a claim.
        empty = extract_llm_json_groups_with_stats(
            content,
            group_keys=_INSIGHT_ARRAY_KEYS,
            root_list_key="hypotheses",
            item_predicate=lambda obj: [obj[k] for k in _INSIGHT_ARRAY_KEYS if k in obj] == [[]],
        )
        if empty.payload is not None and not empty.salvaged:
            return []
        exc = ValueError("no complete hypotheses or explicit empty array")
        logger.error("%s", format_parse_failure(content, exc, label="insight generation"))
        raise InsightGenerationError(
            f"LLM returned invalid JSON for insight generation (raw_len={len(content.strip())})"
        )

    @staticmethod
    def _build_hypothesis(raw_item: dict[str, object], *, mbti_type: str = "") -> InsightHypothesis:
        today = datetime.now().date().isoformat()
        evidence = dict.fromkeys(model_text_items(raw_item.get("evidence")))
        return InsightHypothesis(
            hypothesis=model_text(raw_item.get("hypothesis")),
            evidence=[
                line
                for line in evidence
                if not _DATE_ONLY.fullmatch(line)
                and not _NO_UPDATE.fullmatch(line)
                and not is_mbti_evidence(line, mbti_type)
            ],
            confidence=InsightAnalyzer._clamp_confidence(raw_item.get("confidence")),
            validated=False,
            created_at=today,
            last_seen_at=today,
        )

    @staticmethod
    def _note_to_dict(note: AwarenessNote) -> dict[str, object]:
        return {
            "date": note.date,
            "observation": note.observation,
            "trend": note.trend,
            "emotion_guess": note.emotion_guess,
        }

    @staticmethod
    def _hypothesis_to_context_dict(item: InsightHypothesis) -> dict[str, object]:
        """Compact view of an existing hypothesis for the prompt's context block.

        Only the fields the LLM needs to avoid restating / to refine an
        existing hypothesis — keeps the incremental prompt cheap.
        """
        return {
            "hypothesis": item.hypothesis,
            "confidence": round(float(item.confidence), 4),
            "validated": bool(item.validated),
            "user_verdict": str(item.user_verdict or "").strip(),
        }

    @staticmethod
    def _normalize_text(value: str) -> str:
        return " ".join(value.split()).rstrip("。.!！?？ ")

    @staticmethod
    def _clamp_confidence(raw_value: object) -> float:
        value = finite_model_number(raw_value)
        return max(0.0, min(1.0, round(value, 4))) if value is not None else 0.5
