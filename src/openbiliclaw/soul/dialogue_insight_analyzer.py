"""Structured extraction of dialogue-derived insight candidates."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Protocol

from openbiliclaw.llm.base import LLMProviderError, LLMResponse
from openbiliclaw.llm.json_utils import (
    DEFAULT_STRUCTURED_MAX_TOKENS,
    extract_llm_json_groups,
    finite_model_number,
    format_parse_failure,
    model_text,
)
from openbiliclaw.llm.prompts import build_dialogue_insight_prompt
from openbiliclaw.llm.service import LLMServiceError
from openbiliclaw.llm.task_options import without_core_memory_kwargs
from openbiliclaw.soul.meta_usage import should_drop_dialogue_candidate

logger = logging.getLogger(__name__)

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


def _quote_text(text: str) -> str:
    """Match literal quotations across spacing and sentence boundaries."""
    return "".join(text.split()).strip("。.!！?？“”‘’「」\"'")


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
    ) -> LLMResponse: ...


class DialogueInsightAnalysisError(Exception):
    """Raised when dialogue insight extraction fails or returns invalid data."""


@dataclass
class DialogueInsightAnalyzer:
    """Extract structured insight candidates from chat turns."""

    registry: SupportsCoreMemoryTask

    def __post_init__(self) -> None:
        if not hasattr(self.registry, "complete_structured_task"):
            raise TypeError(
                "DialogueInsightAnalyzer requires a service with complete_structured_task()."
            )

    _ALLOWED_KINDS = frozenset({"interest", "dislike", "goal", "value", "state"})
    _ALLOWED_SETTLE_KINDS = frozenset({"speculation", "insight", "confusion"})
    _ALLOWED_SETTLE_VERDICTS = frozenset({"confirm", "reject"})
    _ALLOWED_ANCHOR_RELATIONS = frozenset(
        {"support", "contradict", "revise", "answer", "ambiguous", "unrelated"}
    )
    _ANCHOR_RELATIONS_BY_KIND = {
        "hypothesis": frozenset({"support", "contradict", "revise", "ambiguous", "unrelated"}),
        "confusion": frozenset({"answer", "ambiguous", "unrelated"}),
    }
    _CONFUSION_INTERPRETATIONS = frozenset({"real_interest", "proxy_behavior", "dismissed"})

    async def extract(
        self,
        *,
        user_message: str,
        assistant_reply: str,
        core_memory: dict[str, object],
        active_list: dict[str, object] | None = None,
        anchor: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Extract candidate insights + settles from a single chat exchange.

        Returns ``{"candidates": [...], "settles": [...]}``. ``active_list``
        (speculations / insights / confusions) is injected so the LLM can
        reference active objects by their natural keys in ``settles``.
        """
        text = user_message.strip()
        if not anchor and (
            _SOCIAL_OR_UNCERTAIN.fullmatch(text) or _IDENTITY_OR_CAPABILITIES.fullmatch(text)
        ):
            return {"candidates": [], "settles": []}

        messages = build_dialogue_insight_prompt(
            user_message=user_message,
            assistant_reply=assistant_reply,
            core_memory=core_memory,
            active_list=active_list or {},
            anchor=anchor,
        )
        try:
            # The builder already serializes structured_core_memory. Do not
            # inject the profile again through the service.
            response = await self.registry.complete_structured_task(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=DEFAULT_STRUCTURED_MAX_TOKENS,
                caller="soul.dialogue_insight",
                **without_core_memory_kwargs(self.registry.complete_structured_task),
            )
        except (LLMProviderError, LLMServiceError) as exc:
            raise DialogueInsightAnalysisError(str(exc)) from exc

        parsed = self._parse_response(
            response.content,
            anchor_kind=str(anchor.get("kind", "")) if anchor else "",
        )
        user = _quote_text(user_message)
        assistant = _quote_text(assistant_reply)

        def assistant_only(row: dict[str, object]) -> bool:
            # A long literal echo of the reply needs independent user evidence.
            # Leave short topic names and supported paraphrases alone.
            claim = _quote_text(str(row["content"]))
            if len(claim) < 6 or claim in user or claim not in assistant:
                return False
            quote = _quote_text(str(row["evidence"]))
            return len(quote) < 4 or quote not in user

        decision = parsed.get("anchor")
        if isinstance(decision, dict) and decision.get("derived"):
            decision["derived"] = [row for row in decision["derived"] if not assistant_only(row)]

        # Talking about configuring / testing / deploying this product is not a
        # taste. Candidates raised in such a turn are dropped when they are
        # themselves operational ("系统配置与测试"), while a genuine interest
        # mentioned in the same turn survives. Settles are untouched: they
        # answer existing hypotheses rather than adding new ones.
        candidates = parsed.get("candidates")
        if isinstance(candidates, list):
            kept = [
                candidate
                for candidate in candidates
                if not assistant_only(candidate)
                and not should_drop_dialogue_candidate(
                    str(candidate.get("content", "")),
                    user_message=user_message,
                )
            ]
            dropped = len(candidates) - len(kept)
            if dropped:
                logger.info(
                    "dialogue insight: dropped %d assistant-only or meta-usage candidate(s)",
                    dropped,
                )
            parsed["candidates"] = kept[:3]
        return parsed

    def _parse_response(self, content: str, *, anchor_kind: str = "") -> dict[str, object]:
        parsed = extract_llm_json_groups(
            content,
            group_keys=("candidates", "settles"),
            object_keys=("anchor",) if anchor_kind else (),
            item_predicate=lambda row: (
                not row
                or isinstance(row.get("candidates"), list)
                or isinstance(row.get("settles"), list)
                or (bool(anchor_kind) and isinstance(row.get("anchor"), dict))
            ),
        )
        if parsed is None:
            exc = ValueError("unrecoverable JSON")
            logger.error(
                "%s",
                format_parse_failure(content, exc, label="dialogue insight analysis"),
            )
            raise DialogueInsightAnalysisError(
                f"LLM returned invalid JSON for dialogue insight analysis "
                f"(raw_len={len(content.strip())})"
            )
        result: dict[str, object] = {
            "candidates": self._signals(parsed.get("candidates"), with_kind=True),
            "settles": self._parse_settles(parsed.get("settles")),
        }
        if anchor_kind:
            result["anchor"] = self._parse_anchor_decision(
                parsed.get("anchor"),
                anchor_kind=anchor_kind,
            )
        return result

    def _parse_anchor_decision(
        self,
        raw_anchor: object,
        *,
        anchor_kind: str,
    ) -> dict[str, object] | None:
        """Whitelist an anchor decision and coerce matrix violations to unrelated."""
        if not isinstance(raw_anchor, dict):
            logger.warning("dialogue anchor decision dropped: missing object")
            return None
        raw_relation = raw_anchor.get("relation")
        relation = raw_relation.strip() if isinstance(raw_relation, str) else ""
        if relation not in self._ALLOWED_ANCHOR_RELATIONS:
            logger.warning("dialogue anchor decision dropped: bad relation=%r", raw_relation)
            return None
        allowed = self._ANCHOR_RELATIONS_BY_KIND.get(anchor_kind)
        if allowed is None:
            logger.warning("dialogue anchor decision dropped: bad kind=%r", anchor_kind)
            return None
        if relation not in allowed:
            logger.warning(
                "dialogue anchor relation outside kind matrix: kind=%s relation=%s; "
                "coercing to unrelated",
                anchor_kind,
                relation,
            )
            relation = "unrelated"
        interpretation = model_text(raw_anchor.get("interpretation"))
        if (
            anchor_kind == "confusion"
            and relation == "answer"
            and interpretation not in self._CONFUSION_INTERPRETATIONS
        ):
            logger.warning(
                "dialogue anchor decision dropped: bad confusion interpretation=%r",
                interpretation,
            )
            return None
        derived = (
            self._signals(raw_anchor.get("derived"), with_kind=False)
            if relation == "revise"
            else []
        )
        return {
            "relation": relation,
            "interpretation": interpretation,
            "derived": derived[:3],
        }

    def _signals(self, rows: object, *, with_kind: bool) -> list[dict[str, object]]:
        """Count a claim once per turn, using the same identity as SoulEngine."""
        if not isinstance(rows, list):
            return []
        unique: dict[tuple[str, str], dict[str, object]] = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            kind = model_text(item.get("kind")) if with_kind else ""
            if with_kind and kind not in self._ALLOWED_KINDS:
                continue
            content = model_text(item.get("content"))
            confidence = finite_model_number(item.get("confidence", 0.0))
            if not content or confidence is None or not 0 <= confidence <= 1:
                continue
            signal: dict[str, object] = {
                "content": content,
                "confidence": round(confidence, 4),
                "evidence": model_text(item.get("evidence")),
            }
            if with_kind:
                signal["kind"] = kind
            unique.setdefault((kind, "".join(content.split())), signal)
        opposite = {"interest": "dislike", "dislike": "interest"}
        return [
            signal
            for (kind, text), signal in unique.items()
            if kind not in opposite or (opposite[kind], text) not in unique
        ]

    def _parse_settles(self, raw_settles: object) -> list[dict[str, object]]:
        """Whitelist/validate settles; drop malformed rows (parse-failure = drop)."""
        if not isinstance(raw_settles, list):
            return []
        settles: dict[tuple[str, str], dict[str, object] | None] = {}
        for item in raw_settles:
            if not isinstance(item, dict):
                continue
            kind = model_text(item.get("kind"))
            raw_ref = item.get("ref")
            ref = model_text(raw_ref)
            if kind == "confusion" and type(raw_ref) is int:
                ref = str(raw_ref)
            verdict = model_text(item.get("verdict"))
            if kind not in self._ALLOWED_SETTLE_KINDS:
                logger.warning("dialogue settle dropped: bad kind=%r", kind)
                continue
            if verdict not in self._ALLOWED_SETTLE_VERDICTS:
                logger.warning("dialogue settle dropped: bad verdict=%r (ref=%r)", verdict, ref)
                continue
            if not ref:
                continue
            key = kind, ref
            if key not in settles:
                settles[key] = {
                    "kind": kind,
                    "ref": ref,
                    "verdict": verdict,
                    "note": model_text(item.get("note")),
                }
            elif (prior := settles[key]) is not None and prior["verdict"] != verdict:
                # A later duplicate must not break the tie either.
                settles[key] = None
        return [row for row in settles.values() if row is not None]
