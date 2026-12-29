"""Records per-call LLM usage to the database for cost tracking.

Records terminal successes and explicit receipts from discarded attempts.
Price each response separately, since requests can differ in model,
cache hits and input tiers. ``openbiliclaw cost`` reads back the
``llm_usage`` table for daily summaries.

Failures are deliberately swallowed inside ``record()`` — billing
should never block a successful LLM response from reaching the
caller.

Two side-channels for real-time observability:

- INFO log on every recorded call:
  ``[llm-cost] caller=discovery.evaluate model=deepseek-v4-flash 850→230 tok ≈ ¥0.0010``
  Lets you ``tail -f`` daemon logs and see cost flowing in live.
- WARN log when a *single* call exceeds ``EXPENSIVE_CALL_CNY_THRESHOLD``
  (default ¥0.10). This catches runaway prompts (a 32K-token reasoning
  call costs ~¥0.5 silently otherwise).
"""

from __future__ import annotations

import logging
import math
import os
from typing import TYPE_CHECKING, Protocol

from openbiliclaw.llm.pricing import estimate_cost

if TYPE_CHECKING:
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.llm.rate_card import RateCatalog

logger = logging.getLogger(__name__)

# Single-call threshold above which we WARN. Most legitimate
# OpenBiliClaw calls cost <¥0.01; ¥0.10 is ~10x that, well above
# any expected per-call cost and into "something's wrong" territory.
# Override via env var if a deployment runs higher-quality models on
# purpose (Opus 4.7 alone can exceed this on a long prompt).
_EXPENSIVE_THRESHOLD_DEFAULT = 0.10
EXPENSIVE_CALL_CNY_THRESHOLD = float(
    os.environ.get("OPENBILICLAW_LLM_EXPENSIVE_CNY", _EXPENSIVE_THRESHOLD_DEFAULT)
)


class _UsageSink(Protocol):
    """Minimal contract the recorder needs from a database-like object."""

    def insert_llm_usage(
        self,
        *,
        provider: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        estimated_cost_cny: float,
        caller: str = "",
        success: bool = True,
        cached_input_tokens: int = 0,
        cost_confidence: str = "",
    ) -> int: ...


class UsageRecorder:
    """Append per-call usage rows to the LLM ledger.

    Constructed once per process (typically by ``runtime_context``) and
    passed into ``LLMService``. ``record()`` is called from the service
    on every response — the recorder pulls token counts out of the
    response's ``usage`` dict, estimates cost via ``pricing``, and
    appends one row.
    """

    def __init__(
        self,
        sink: _UsageSink | None,
        *,
        cost_multiplier: float = 1.0,
        catalog: RateCatalog | None = None,
    ) -> None:
        self._sink = sink
        # ``llm.cost_multiplier`` (issue #353): a measured calibration
        # between the static pricing table and the provider invoice. Applied
        # at write time so every stored row is already in "invoice currency"
        # and the daily budget gate needs no second multiplier.
        try:
            multiplier = float(cost_multiplier)
        except (TypeError, ValueError, OverflowError):
            multiplier = 1.0
        self._cost_multiplier = (
            multiplier if math.isfinite(multiplier) and 0 < multiplier <= 20.0 else 1.0
        )
        # Price catalog resolved per provider/model/time. ``None`` keeps the
        # legacy static-table path (tests, minimal CLI commands).
        self._catalog = catalog

    @property
    def catalog(self) -> RateCatalog | None:
        """The rate catalog used for settlement, when one is wired."""

        return self._catalog

    @property
    def enabled(self) -> bool:
        return self._sink is not None

    def record(
        self,
        response: LLMResponse | None,
        *,
        caller: str = "",
    ) -> None:
        """Persist the usage row for one LLM response.

        ``response`` may be None (degenerate path) — we silently no-op
        rather than raising, since the caller is in a hot path.
        """
        if response is not None:
            self._record(response, caller=caller, success=True)

    def record_discarded(self, response: LLMResponse, *, caller: str = "") -> None:
        """Account for an unused provider response only when it reported tokens."""
        self._record(response, caller=caller, success=False)

    def _record(self, response: LLMResponse, *, caller: str, success: bool) -> None:
        usage = getattr(response, "usage", None) or {}
        provider = str(getattr(response, "provider", "") or "").strip().lower()
        model = str(getattr(response, "model", "") or "").strip()

        prompt_tokens = int(usage.get("prompt_tokens", 0) or 0)
        completion_tokens = int(usage.get("completion_tokens", 0) or 0)
        missing_usage = prompt_tokens <= 0 and completion_tokens <= 0
        if missing_usage and not success:
            # An internal retry without a receipt is not evidence of a charge.
            return
        if missing_usage:
            # A compatible gateway can reject stream_options and then return a
            # stream with no usage object. Recording ¥0 would let such calls
            # bypass the daily cap indefinitely; charge a conservative fallback
            # instead and expose the low confidence to cost/status views.
            completion_tokens = max(1, len(str(getattr(response, "content", "") or "")) // 4)
            prompt_tokens = max(2048, completion_tokens)
            logger.warning(
                "LLM usage missing for provider=%r model=%r; recording a "
                "conservative fallback estimate",
                provider,
                model,
            )
        # Normalized cache field — providers populate when their backend
        # served some input tokens from prompt cache. ``cached_input_tokens``
        # is always <= prompt_tokens. See provider docs in
        # openai_provider.py / claude_provider.py / gemini_provider.py.
        cached_tokens = int(usage.get("cached_input_tokens", 0) or 0)
        cache_write_tokens = int(usage.get("cache_creation_input_tokens", 0) or 0)
        # Anthropic's ``input_tokens`` excludes both cache reads and cache
        # writes; OpenAI/Gemini include reads in prompt_tokens.
        if provider in {"claude", "anthropic"} and (cached_tokens or cache_write_tokens):
            prompt_tokens += cached_tokens + cache_write_tokens

        cost_confidence = "fallback"
        cost: float | None = None
        if self._catalog is not None:
            try:
                effective = self._catalog.resolve(
                    provider,
                    model,
                    prompt_tokens=prompt_tokens,
                )
            except Exception:
                logger.debug("rate catalog lookup failed", exc_info=True)
                effective = None
            if effective is not None:
                cost = effective.cost(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    cache_write_tokens=cache_write_tokens,
                    usd_cny=self._catalog.usd_cny,
                )
                cost_confidence = effective.confidence
        if cost is None:
            try:
                cost = estimate_cost(
                    provider,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    cached_tokens=cached_tokens,
                    cache_write_tokens=cache_write_tokens,
                )
            except Exception:
                logger.debug("estimate_cost failed", exc_info=True)
                return
        if missing_usage:
            cost_confidence = "fallback"
        cost *= self._cost_multiplier

        # Real-time INFO log so `journalctl -fu openbiliclaw` /
        # `docker logs -f` shows cost as it accrues. Caller defaults
        # to "?" when untagged so the log reads consistently. Cache hit
        # ratio annotated when present so you can spot a builder that
        # poisoned its prompt prefix.
        caller_tag = caller or "?"
        cache_note = ""
        if cached_tokens > 0 and prompt_tokens > 0:
            hit = cached_tokens / prompt_tokens * 100
            cache_note = f" cache_hit={cached_tokens}/{prompt_tokens} ({hit:.0f}%)"
        logger.info(
            "[llm-cost] caller=%s model=%s tokens=%d→%d ≈ ¥%.4f%s conf=%s",
            caller_tag,
            model or "(unknown)",
            prompt_tokens,
            completion_tokens,
            cost,
            cache_note,
            cost_confidence,
        )

        # Anomaly WARN — single call over threshold is almost always a
        # runaway prompt (forgotten history truncation, oversized batch,
        # accidentally enabled reasoning budget, etc.). Worth logging
        # loudly so it's noticed before $$ accumulate.
        if cost >= EXPENSIVE_CALL_CNY_THRESHOLD:
            logger.warning(
                "[llm-cost] expensive single call: caller=%s model=%s "
                "%d→%d tokens ≈ ¥%.4f (threshold ¥%.2f, override via "
                "OPENBILICLAW_LLM_EXPENSIVE_CNY)",
                caller_tag,
                model or "(unknown)",
                prompt_tokens,
                completion_tokens,
                cost,
                EXPENSIVE_CALL_CNY_THRESHOLD,
            )

        if self._sink is None:
            return

        try:
            self._sink.insert_llm_usage(
                provider=provider or "unknown",
                model=model or "",
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_input_tokens=cached_tokens,
                estimated_cost_cny=cost,
                caller=caller,
                success=success,
                cost_confidence=cost_confidence,
            )
        except Exception:
            # Never block the LLM hot path on billing-table writes.
            # Worst case: a partial row is missed; ledger drifts ~0.1%.
            logger.debug("UsageRecorder.record failed", exc_info=True)
