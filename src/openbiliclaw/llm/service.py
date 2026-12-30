"""Shared service facade for prompt assembly and LLM execution."""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import aclosing, asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, cast

from openbiliclaw.diagnostics_alerts import record_diagnostics_alert
from openbiliclaw.soul.profile import SoulProfile, preference_layer_from_dict
from openbiliclaw.soul.tone import ToneProfile, build_tone_profile

from .base import (
    _LLM_PAYMENT_STATUS,
    _LLM_RATE_STATUS,
    LLMBudgetExhaustedError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
    LLMStreamChunk,
    LLMToolCallUnsupportedError,
    _closing_stream,
)
from .concurrency import (
    DEFAULT_TOTAL_LLM_CONCURRENCY,
    LLMConcurrencyGate,
    PrioritySemaphore,
    coerce_total_concurrency,
)
from .pricing import estimate_cost
from .prompts import build_socratic_dialogue_prompt
from .sponsored_errors import SponsoredError, is_fallback_allowed

logger = logging.getLogger(__name__)
DEFAULT_LLM_CONCURRENCY = DEFAULT_TOTAL_LLM_CONCURRENCY

# Structured (JSON-returning) tasks were historically budgeted by their
# expected payload size — 256 for one score, 512 for a keyword list. Those
# caps predate reasoning-first endpoints: a model that spends the whole
# output budget on invisible thinking returns no final content
# (``finish_reason=length``) and the call fails. ``max_tokens`` is a ceiling,
# not a reservation — normal completions still stop at EOS — so every
# structured call gets at least this floor. Per-call budgets above the floor
# are untouched.
MIN_STRUCTURED_MAX_TOKENS = 4096

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping

    from openbiliclaw.memory.manager import MemoryManager

    from .sponsored_provider import SponsoredProvider


_BACKGROUND_ADMISSION_BYPASS: ContextVar[bool] = ContextVar(
    "openbiliclaw_background_admission_bypass",
    default=False,
)


@contextmanager
def _background_admission_bypass() -> Iterator[None]:
    """Bypass background admission within the current task context."""
    token = _BACKGROUND_ADMISSION_BYPASS.set(True)
    try:
        yield
    finally:
        _BACKGROUND_ADMISSION_BYPASS.reset(token)


class SupportsComplete(Protocol):
    """Protocol for providers or registries with a complete method."""

    @property
    def default_provider(self) -> str: ...

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> LLMResponse: ...

    async def complete_provider(
        self,
        provider_name: str,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> LLMResponse: ...

    async def complete_chain(
        self,
        instance_ids: list[str] | tuple[str, ...],
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> LLMResponse: ...

    def is_chat_capable(self, name: str) -> bool: ...

    def provider_type(self, name: str | None = None) -> str: ...

    def provider_supports_tool_calling(self, name: str | None = None) -> bool: ...

    async def complete_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> LLMResponse: ...

    async def complete_with_tools_chain(
        self,
        instance_ids: list[str] | tuple[str, ...],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> LLMResponse: ...

    async def complete_provider_with_tools(
        self,
        provider_name: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> LLMResponse: ...

    def stream_complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...

    def stream_chain(
        self,
        instance_ids: list[str] | tuple[str, ...],
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...

    def stream_provider(
        self,
        provider_name: str,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...

    def stream_complete_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...

    def stream_with_tools_chain(
        self,
        instance_ids: list[str] | tuple[str, ...],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...

    def stream_provider_with_tools(
        self,
        provider_name: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[LLMStreamChunk]: ...


class LLMServiceError(Exception):
    """Base exception for service-layer LLM errors."""


class LLMResponseContentError(LLMServiceError):
    """Raised when an LLM call returns empty content."""


class LLMProviderExecutionError(LLMServiceError):
    """Raised when the underlying provider or registry call fails."""


# Legacy providers can surface payment errors as text alone, sometimes
# beneath an otherwise generic "429" wrapper.
_BILLING_ERROR_MARKERS = (
    "quota exceeded",
    "payment required",
    "insufficient balance",
    "billing",
    "out of credit",
    "credit exhausted",
    "余额不足",
    "账户余额",
)
_RATE_LIMIT_ERROR_MARKERS = (
    "rate limit",
    "cooling down",
    "too many requests",
    "resource exhausted",
    *_BILLING_ERROR_MARKERS,
)


def is_llm_rate_limit_error(exc: BaseException, *, retryable_only: bool = False) -> bool:
    """Return True when an exception chain represents provider backoff.

    Batch callers use this to avoid exploding one provider-limit event
    into N doomed per-item calls while the registry is already cooling
    down. For a delayed retry, inspect the typed cause even when a wrapper
    already contains the generic "rate limit" text.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    matched = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current).lower()
        if isinstance(current, LLMRateLimitError):
            if retryable_only and not current.retry_after_backoff:
                return False
            matched = True
        payment_required = bool(_LLM_PAYMENT_STATUS.search(message))
        if retryable_only and (
            payment_required
            or "insufficient_quota" in message
            or any(marker in message for marker in _BILLING_ERROR_MARKERS)
        ):
            return False
        matched = (
            matched
            or payment_required
            or bool(_LLM_RATE_STATUS.search(message))
            or any(marker in message for marker in _RATE_LIMIT_ERROR_MARKERS)
        )
        if matched and not retryable_only:
            return True
        current = current.__cause__ or current.__context__
    return matched


@dataclass(frozen=True)
class ModuleOverride:
    """Per-module LLM route override."""

    provider: str = ""
    model: str = ""
    chain: tuple[str, ...] = ()
    custom_chain: bool = False


_MODULE_OVERRIDE_BUCKETS = ("soul", "discovery", "recommendation", "evaluation")


def module_overrides_from_config(config: object) -> dict[str, ModuleOverride]:
    """Build normalized module LLM overrides from ``Config.llm`` blocks."""
    llm_config = getattr(config, "llm", None)
    if llm_config is None:
        return {}

    overrides: dict[str, ModuleOverride] = {}
    instance_routing = bool(getattr(llm_config, "instance_routing", False))
    for bucket in _MODULE_OVERRIDE_BUCKETS:
        raw = getattr(llm_config, bucket, None)
        if raw is None:
            continue
        if instance_routing:
            if bool(getattr(raw, "inherit", True)):
                continue
            chain = tuple(
                dict.fromkeys(
                    str(item).strip().lower()
                    for item in getattr(raw, "chain", [])
                    if str(item).strip()
                )
            )
            overrides[bucket] = ModuleOverride(chain=chain, custom_chain=True)
            continue
        provider = str(getattr(raw, "provider", "") or "").strip().lower()
        model = str(getattr(raw, "model", "") or "").strip()
        if provider or model:
            overrides[bucket] = ModuleOverride(provider=provider, model=model)
    return overrides


def _coerce_concurrency(value: object) -> int:
    """Return a positive LLM concurrency value, falling back to the default."""
    return coerce_total_concurrency(value)


def _build_priority_semaphore(capacity: int = DEFAULT_LLM_CONCURRENCY) -> PrioritySemaphore:
    return PrioritySemaphore(capacity=_coerce_concurrency(capacity))


@dataclass
class LLMService:
    """Facade that assembles prompts and delegates calls to the registry."""

    # v0.3.63+: caller-tag → priority map. Lower number wins. Resolved
    # by longest-prefix match against the ``caller`` tag passed to
    # ``complete_with_core_memory``. Untagged or unmatched callers fall
    # through to ``_DEFAULT_PRIORITY``. The intent: when the system is
    # under load, popup-visible work (write_expression, evaluate_batch
    # for the active discovery batch) gets the next LLM slot before
    # cold-path soul/xhs analysis.
    _PRIORITY_MAP: ClassVar[dict[str, int]] = {
        "recommendation.write_expression": 1,
        "discovery.evaluate_batch": 1,
        "discovery.temporal_repair": 1,
        "soul": 2,
        "xhs": 2,
    }
    _DEFAULT_PRIORITY: ClassVar[int] = 3
    _ROUTE_BUCKET_PREFIXES: ClassVar[tuple[tuple[str, str], ...]] = (
        ("recommendation.evaluate_batch", "evaluation"),
        ("discovery.evaluate", "evaluation"),
        ("discovery.temporal_repair", "evaluation"),
        ("discovery.eval", "evaluation"),
        ("eval", "evaluation"),
        ("discovery.keyword", "discovery"),
        ("discovery.search", "discovery"),
        ("discovery.explore", "discovery"),
        ("discovery.trending", "discovery"),
        ("discovery.related", "discovery"),
        ("discovery.x", "discovery"),
        ("discovery.douyin", "discovery"),
        ("runtime.bilibili_extension_search", "discovery"),
        ("yt_search", "discovery"),
        ("sources.xhs", "discovery"),
        ("recommendation", "recommendation"),
        ("pool_purge", "soul"),
        ("api.sentiment", "soul"),
        ("soul", "soul"),
    )
    # Channel-facing work is dominated by bounded JSON extraction, scoring,
    # keyword generation, and short recommendation copy.  These calls default
    # to the configured provider/model effort (``None`` at the service layer)
    # so users can choose per-instance ``reasoning_effort`` in settings
    # (e.g. ``low`` for fast structured scoring, or ``""``/``None`` to follow
    # the upstream model).  A caller may still pass an explicit per-call value.
    _NO_REASONING_DEFAULT_PREFIXES: ClassVar[tuple[str, ...]] = (
        "discovery",
        "recommendation",
        "sources",
        "yt_search",
        "runtime.bilibili_extension_search",
    )
    _NO_REASONING_DEFAULT_CALLERS: ClassVar[frozenset[str]] = frozenset(
        {
            "eval.query_quality",
            "eval.relevance",
            "eval.specificity",
        }
    )

    registry: SupportsComplete
    memory: MemoryManager
    # v0.3.26+: optional usage ledger sink. When supplied, every
    # successful response and reported usage of discarded OpenAI-compatible
    # attempts contribute to ``openbiliclaw cost``. Default None
    # preserves prior behaviour for tests / standalone callers that
    # don't care about cost tracking.
    usage_recorder: object | None = None
    module_overrides: Mapping[str, ModuleOverride] = field(default_factory=dict)
    concurrency: int = DEFAULT_LLM_CONCURRENCY
    concurrency_gate: LLMConcurrencyGate | None = None
    # Free-text reply-style instruction from ``soul.reply_style`` (issue #255).
    # Forwarded into the dialogue prompt's tone block; empty (default) keeps
    # prompt output byte-identical.
    reply_style: str = ""
    # Free-text full replacement for the dialogue prompt's tone block, from
    # ``soul.dialogue_tone_prompt``. Empty (default) keeps prompt output
    # byte-identical; non-empty replaces the whole rendered tone block in
    # ``complete_socratic_dialogue`` (and suppresses the reply_style line
    # there, since the entire block is swapped).
    dialogue_tone_prompt: str = ""
    # Canonical locale id (zh-Hans / zh-Hant / en) for model output that the
    # user reads. Injected into the *user* prompt at call time so the system
    # prompt stays byte-identical for provider caching. Empty (default) keeps
    # the previous Chinese-only behaviour for tests and standalone callers.
    output_language: str = ""
    sponsored_provider: SponsoredProvider | None = None
    _logged_unknown_override_keys: set[tuple[str, str]] = field(
        default_factory=set, init=False, repr=False
    )

    def __post_init__(self) -> None:
        self.concurrency = _coerce_concurrency(self.concurrency)
        if self.concurrency_gate is None:
            self.concurrency_gate = LLMConcurrencyGate(self.concurrency)

    @asynccontextmanager
    async def _provider_slot(
        self,
        *,
        caller: str,
        bypass_background: bool = False,
        guaranteed_free: bool = False,
    ) -> AsyncIterator[None]:
        gate = cast("LLMConcurrencyGate", self.concurrency_gate)
        # A chain with any BYOK fallback is treated as potentially paid.
        check = getattr(self.registry, "is_guaranteed_free_chain", None)
        if not guaranteed_free and callable(check) and gate.daily_budget_cny > 0:
            chain = self._resolve_module_chain(caller)
            if chain is None:
                override = self._resolve_module_override(caller)
                if override is not None:
                    chain = [override[0]]
            guaranteed_free = bool(check(chain))
        from .base import _DISCARDED_USAGE, _FREE_ONLY_BUDGET_ROUTE

        # Scope unused receipts to this caller, including failures before a
        # fallback provider succeeds. Legacy recorders only see final answers.
        discarded = getattr(self.usage_recorder, "record_discarded", None)
        observer = _DISCARDED_USAGE.set(
            partial(discarded, caller=caller) if callable(discarded) else None
        )
        # Routes can be switched live during semaphore waits or when a free
        # provider becomes unavailable. An exempt admission must never reach
        # a possibly paid adapter, even after that routing change.
        budget_fence = _FREE_ONLY_BUDGET_ROUTE.set(
            _FREE_ONLY_BUDGET_ROUTE.get() or (guaranteed_free and gate.daily_budget_cny > 0)
        )
        try:
            async with gate.slot(
                caller=caller,
                bypass_background=bypass_background,
                guaranteed_free=guaranteed_free,
            ):
                yield
        finally:
            _FREE_ONLY_BUDGET_ROUTE.reset(budget_fence)
            _DISCARDED_USAGE.reset(observer)

    @classmethod
    def _resolve_priority(cls, caller: str) -> int:
        """Longest-prefix match of ``caller`` against ``_PRIORITY_MAP``.

        ``"recommendation.write_expression"`` matches exactly, while
        ``"soul.preference"`` matches the ``"soul"`` prefix. Unknown
        callers (or empty tag) fall through to ``_DEFAULT_PRIORITY``.
        """
        if not caller:
            return cls._DEFAULT_PRIORITY
        best: tuple[int, int] | None = None  # (prefix length, priority)
        for prefix, priority in cls._PRIORITY_MAP.items():
            if caller == prefix or caller.startswith(prefix + "."):
                length = len(prefix)
                if best is None or length > best[0]:
                    best = (length, priority)
        return best[1] if best is not None else cls._DEFAULT_PRIORITY

    @classmethod
    def _route_bucket_for_caller(cls, caller: str) -> str | None:
        """Map a concrete caller tag to a module override bucket."""
        tag = caller.strip()
        if not tag:
            return None
        for prefix, bucket in cls._ROUTE_BUCKET_PREFIXES:
            if cls._caller_matches_route_prefix(tag, prefix):
                return bucket
        return None

    @staticmethod
    def _caller_matches_route_prefix(caller: str, prefix: str) -> bool:
        return (
            caller == prefix or caller.startswith(prefix + ".") or caller.startswith(prefix + "_")
        )

    def _resolve_module_override(self, caller: str) -> tuple[str, str | None] | None:
        bucket = self._route_bucket_for_caller(caller)
        if bucket is None:
            return None
        override = self.module_overrides.get(bucket)
        if override is None:
            return None

        provider = override.provider.strip().lower()
        model = override.model.strip()
        if not provider and not model:
            return None
        if not provider:
            provider = self.registry.default_provider.strip().lower()
        if not provider:
            return None

        if not self.registry.is_chat_capable(provider):
            log_key = (bucket, provider)
            if log_key not in self._logged_unknown_override_keys:
                self._logged_unknown_override_keys.add(log_key)
                # WARNING (not INFO): a stale override usually means the
                # referenced instance was deleted/disabled after the route was
                # written. Silent INFO lines hid this state from operators
                # debugging stuck dialogue turns (issue #213).
                logger.warning(
                    "LLM module override ignored: bucket=%s provider=%s "
                    "is not registered or chat-capable; using default provider. "
                    "Fix the module route in the settings page or clear it to "
                    "inherit the global chain.",
                    bucket,
                    provider,
                )
            return None
        return provider, model or None

    def _resolve_module_chain(self, caller: str) -> list[str] | None:
        """Return a module's custom v2 chain; ``None`` means inherit global.

        A custom chain whose instances all resolve to nothing still returns
        ``[]`` (never the global chain): an explicitly configured broken route
        must fail loudly instead of silently spilling into the default chain.
        The trade-off is that every call for this bucket keeps failing until
        the route is repaired, so the unavailable-instance filtering below
        logs at WARNING with remediation hints (issue #213: a stale soul
        route permanently parked durable chat turns on ``no_provider`` while
        the failure itself was only visible as an INFO line).
        """
        bucket = self._route_bucket_for_caller(caller)
        if bucket is None:
            return None
        override = self.module_overrides.get(bucket)
        if override is None or not override.custom_chain:
            return None
        chain: list[str] = []
        for raw_instance_id in override.chain:
            instance_id = raw_instance_id.strip().lower()
            if instance_id and self.registry.is_chat_capable(instance_id):
                chain.append(instance_id)
                continue
            log_key = (bucket, instance_id)
            if log_key not in self._logged_unknown_override_keys:
                self._logged_unknown_override_keys.add(log_key)
                # WARNING (not INFO): see the docstring — a fully filtered
                # route makes every call for this bucket fail until repaired,
                # and issue #213 showed operators could not see why.
                logger.warning(
                    "LLM module route contains unavailable instance: bucket=%s "
                    "instance=%s; calls for this bucket will keep failing until "
                    "the route references enabled instances (or inherits the "
                    "global chain again).",
                    bucket,
                    instance_id,
                )
        # An explicitly custom but broken route must not silently spill into
        # the global chain. An empty list makes the registry raise no-provider.
        return chain

    @classmethod
    def _reasoning_effort_for_call(
        cls,
        caller: str,
        requested: str | None,
    ) -> str | None:
        """Resolve the per-call thinking mode without mutating provider state."""

        if requested is not None:
            return requested
        tag = caller.strip()
        if tag in cls._NO_REASONING_DEFAULT_CALLERS:
            # Follow the configured provider/model effort.  Channel callers no
            # longer force a fixed value: if an instance has ``reasoning_effort``
            # set, that setting applies; otherwise the provider's own default is
            # used.  A caller may still pass an explicit per-call value.
            return None
        if any(
            cls._caller_matches_route_prefix(tag, prefix)
            for prefix in cls._NO_REASONING_DEFAULT_PREFIXES
        ):
            return None
        return None

    @staticmethod
    def _structured_json_contract(system_instruction: str) -> str:
        """Ensure JSON-mode instructions carry a lowercase ``json`` token.

        Some OpenAI-compatible endpoints reject ``response_format=json_object``
        unless a message contains the literal lowercase token. Preserve an
        existing instruction's meaning by normalizing its uppercase ``JSON``
        spelling first; only append the minimal contract token when no such
        spelling exists.
        """

        instruction = system_instruction.strip()
        if "json" in instruction:
            return instruction
        normalized = instruction.replace("JSON", "json")
        if "json" in normalized:
            return normalized
        return f"{normalized}\n\njson" if normalized else "json"

    def _core_memory_blocks(self, inject_core_memory: bool) -> tuple[str, str]:
        """Return ``(stable_block, volatile_block)`` for core-memory injection.

        The stable block (portrait / identity / preference) goes into the system
        prefix so provider prompt caching keeps firing; the volatile block
        (recent awareness / active insights) goes into the user message so
        awareness churn no longer invalidates the cached prefix.

        Prefers the manager's split API (``render_core_memory_blocks``). The
        ``getattr`` guard falls back to the legacy single-block
        ``render_core_memory_prompt`` (whole block treated as stable) purely for
        lightweight memory doubles in tests that predate the split — the real
        ``MemoryManager`` always exposes the split API. This is deliberately not
        a probe for a nonexistent method (cf. the removed ``_build_core_memory_block``
        getattr): both fallback targets are real, public rendering methods.
        """
        if not inject_core_memory or self.memory is None:
            return "", ""
        blocks_fn = getattr(self.memory, "render_core_memory_blocks", None)
        if callable(blocks_fn):
            with suppress(Exception):
                stable, volatile = blocks_fn()
                return str(stable), str(volatile)
            return "", ""
        with suppress(Exception):
            return str(self.memory.render_core_memory_prompt()), ""
        return "", ""

    @staticmethod
    def _prepend_volatile_core_memory(user_input: str, volatile_block: str) -> str:
        """Prepend the volatile core-memory block ahead of the turn content.

        Most-stable-first ordering: the volatile profile context (still more
        stable than this turn's user input) leads, then the actual request. No
        empty paragraph is added when there is no volatile block.
        """
        if not volatile_block:
            return user_input
        return f"以下是该用户的近期动态（观察 / 洞察，供参考）：\n{volatile_block}\n\n{user_input}"

    async def complete_with_core_memory(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        caller: str = "",
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
        inject_core_memory: bool = True,
    ) -> LLMResponse:
        """Execute a task with automatically injected core memory context.

        ``caller`` is an optional free-form tag (e.g. ``"soul.preference"``,
        ``"discovery.eval"``) attached to the usage row so the ``cost``
        report can break spend down by module.

        ``reasoning_effort`` (v0.3.51+) lets a caller override the provider's
        thinking mode. ``""`` explicitly disables it. ``None`` keeps the
        configured provider/model effort; channel-facing discovery,
        recommendation, source extraction, and short evaluation callers also
        default to ``None`` so per-instance ``reasoning_effort`` settings are
        honored. An explicit ``"high"`` / ``"max"`` always wins.

        ``bypass_semaphore`` (legacy name) skips only background admission;
        every provider call still respects the runtime total gate.

        ``inject_core_memory`` lets hot-path evaluators opt out when
        they already pass a task-specific structured profile in
        ``user_input``. This keeps provider-side prompt-cache prefixes
        stable without changing the information available to the task.
        """
        stable_block, volatile_block = self._core_memory_blocks(inject_core_memory)
        parts = [system_instruction.strip()]
        if stable_block:
            parts.append("以下是当前用户的 core memory，请作为理解背景：")
            parts.append(stable_block)
        system_content = "\n\n".join(parts)
        effective_reasoning_effort = self._reasoning_effort_for_call(
            caller,
            reasoning_effort,
        )
        user_content = self._prepend_volatile_core_memory(user_input, volatile_block)
        messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_content})

        async def _do_user_call() -> LLMResponse:
            routed_chain = self._resolve_module_chain(caller)
            if routed_chain is not None:
                return await self.registry.complete_chain(
                    routed_chain,
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                )
            routed = self._resolve_module_override(caller)
            if routed is None:
                return await self.registry.complete(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                )
            provider, model = routed
            return await self.registry.complete_provider(
                provider,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                reasoning_effort=effective_reasoning_effort,
                model=model,
            )

        async def _do_llm_call() -> LLMResponse:
            from .sponsored_adapter import sponsored_call
            from .sponsored_router import try_sponsored_completion

            response = None
            if self.sponsored_provider is not None:
                response = await try_sponsored_completion(
                    cast("Any", messages),
                    provider=self.sponsored_provider,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                    caller=caller,
                )
            if response is not None:
                return response
            with sponsored_call(caller):
                return await _do_user_call()

        try:
            async with self._provider_slot(
                caller=caller,
                bypass_background=(bypass_semaphore or _BACKGROUND_ADMISSION_BYPASS.get()),
            ):
                response = await _do_llm_call()
                # Record before the slot exits: the daily-budget reservation is
                # released on exit, and a concurrent call must see this spend
                # row before it can reserve the same headroom.
                if response.content.strip():
                    self._record_usage(response, caller=caller)
        except LLMBudgetExhaustedError:
            # Admission control, not a provider failure: keep the type so
            # callers can stop their multi-call unit instead of retrying.
            raise
        except LLMProviderError as exc:
            raise LLMProviderExecutionError(str(exc)) from exc
        if not response.content.strip():
            raise LLMResponseContentError("LLM returned an empty response.")
        return response

    async def stream_complete_with_core_memory(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        caller: str = "",
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
        inject_core_memory: bool = True,
    ) -> AsyncIterator[LLMStreamChunk]:
        """Streaming variant of :meth:`complete_with_core_memory`.

        Same prompt assembly, module routing, provider slot and usage
        recording; yields content ``delta`` chunks as they arrive and one
        terminal chunk with the aggregated response. Routing fallback only
        happens before the first delta (see ``LLMRegistry.stream_chain``).
        """
        stable_block, volatile_block = self._core_memory_blocks(inject_core_memory)
        parts = [system_instruction.strip()]
        if stable_block:
            parts.append("以下是当前用户的 core memory，请作为理解背景：")
            parts.append(stable_block)
        system_content = "\n\n".join(parts)
        effective_reasoning_effort = self._reasoning_effort_for_call(
            caller,
            reasoning_effort,
        )
        user_content = self._prepend_volatile_core_memory(user_input, volatile_block)
        messages: list[dict[str, str]] = [{"role": "system", "content": system_content}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_content})

        def _route_user_stream() -> AsyncIterator[LLMStreamChunk]:
            routed_chain = self._resolve_module_chain(caller)
            if routed_chain is not None:
                return self.registry.stream_chain(
                    routed_chain,
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                )
            routed = self._resolve_module_override(caller)
            if routed is None:
                return self.registry.stream_complete(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                )
            provider, model = routed
            return self.registry.stream_provider(
                provider,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                reasoning_effort=effective_reasoning_effort,
                model=model,
            )

        async def _route_stream() -> AsyncIterator[LLMStreamChunk]:
            from .sponsored_adapter import stream_in_sponsored_call
            from .sponsored_router import stream_project_completion

            if self.sponsored_provider is None:
                async with aclosing(
                    stream_in_sponsored_call(_route_user_stream(), caller)
                ) as stream:
                    async for chunk in stream:
                        yield chunk
                return
            async with _closing_stream(
                stream_project_completion(
                    cast("Any", messages),
                    provider=self.sponsored_provider,
                    fallback=_route_user_stream,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    caller=caller,
                    json_mode=json_mode,
                    reasoning_effort=effective_reasoning_effort,
                )
            ) as stream:
                async for chunk in stream:
                    yield chunk

        terminal: LLMResponse | None = None
        delta_text = ""
        stream_provider = ""
        stream_model = ""
        try:
            async with self._provider_slot(
                caller=caller,
                bypass_background=(bypass_semaphore or _BACKGROUND_ADMISSION_BYPASS.get()),
            ):
                try:
                    async with _closing_stream(_route_stream()) as stream:
                        async for chunk in stream:
                            if chunk.provider:
                                stream_provider = chunk.provider
                            if chunk.model:
                                stream_model = chunk.model
                            if chunk.delta:
                                delta_text += chunk.delta
                            if chunk.response is not None:
                                terminal = chunk.response
                            yield chunk
                finally:
                    if terminal is not None and terminal.content.strip():
                        if not terminal.provider:
                            terminal.provider = stream_provider
                        if not terminal.model:
                            terminal.model = stream_model
                        self._record_usage(terminal, caller=caller)
                    elif terminal is None:
                        self._settle_partial_stream(
                            caller=caller,
                            delta_text=delta_text,
                            provider=stream_provider,
                            model=stream_model,
                        )
        except LLMBudgetExhaustedError:
            # Admission control, not a provider failure: keep the type so
            # callers can stop their multi-call unit instead of retrying.
            raise
        except LLMProviderError as exc:
            raise LLMProviderExecutionError(str(exc)) from exc
        if terminal is None or not terminal.content.strip():
            raise LLMResponseContentError("LLM returned an empty response.")

    def _resolve_sponsored_provider(self) -> SponsoredProvider | None:
        """Return the Sponsored provider, or None when disabled.

        Resolution order:

        1. an explicitly injected provider (tests / official packaging);
        2. process-wide ``[llm.sponsored]`` settings installed by config load;
        3. the development env bootstrap.

        A malformed config or command falls through to the next source instead
        of breaking normal BYOK calls.
        """

        if self.sponsored_provider is not None:
            return self.sponsored_provider
        from .sponsored_router import shared_sponsored_provider

        return shared_sponsored_provider()

    def _record_usage(self, response: LLMResponse, *, caller: str) -> None:
        """Best-effort usage ledger write for paths that bypass complete()."""

        recorder = self.usage_recorder
        if recorder is None:
            return
        record_fn = getattr(recorder, "record", None)
        if callable(record_fn):
            with suppress(Exception):
                record_fn(response, caller=caller)

    def _stream_identity(self, caller: str) -> tuple[str, str]:
        """Pick the worst-case route for a stream that closed before terminal.

        The actual fallback provider is only known from the terminal chunk. If
        the consumer aborts after a delta, charge the most expensive configured
        route (catalog first, static table fallback) rather than assuming the
        first / free instance.
        """

        try:
            chain = self._resolve_module_chain(caller)
        except Exception:
            chain = None
        route = getattr(self.registry, "instance_route", None)
        candidates: list[tuple[float, str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add(provider_type: str, model: str) -> None:
            provider_key = str(provider_type or "").strip().lower()
            if not provider_key or (provider_key, model) in seen:
                return
            seen.add((provider_key, model))
            catalog = getattr(self.usage_recorder, "catalog", None)
            cost = 0.0
            if catalog is not None:
                try:
                    effective = catalog.resolve(provider_key, model, prompt_tokens=1000)
                except Exception:
                    effective = None
                if effective is not None:
                    cost = effective.cost(
                        prompt_tokens=1000,
                        completion_tokens=0,
                        usd_cny=catalog.usd_cny,
                    )
            if cost <= 0:
                cost = estimate_cost(provider_key, model, 1000, 0)
            candidates.append((cost, provider_key, model))

        names = list(chain or getattr(self.registry, "fallback_chain", []) or [])
        if callable(route):
            for name in names:
                try:
                    provider_type, model = route(name)
                except Exception:
                    continue
                add(provider_type, model)

        fallback_provider = str(getattr(self.registry, "fallback_provider", "") or "")
        if fallback_provider:
            provider_type, model = "", ""
            if callable(route):
                with suppress(Exception):
                    provider_type, model = route(fallback_provider)
            add(provider_type or fallback_provider, model)

        try:
            override = self._resolve_module_override(caller)
        except Exception:
            override = None
        if override is not None:
            add(override[0], str(override[1] or ""))

        default_provider = str(getattr(self.registry, "default_provider", "") or "")
        if default_provider:
            model = ""
            if callable(route):
                with suppress(Exception):
                    _, model = route(default_provider)
            add(default_provider, model)

        if candidates:
            _, provider_type, model = max(candidates, key=lambda item: item[0])
            return provider_type, model
        return "", ""

    def _settle_partial_stream(
        self,
        *,
        caller: str,
        delta_text: str,
        provider: str = "",
        model: str = "",
    ) -> None:
        """Charge a stream the consumer closed before its terminal chunk.

        The provider has already seen the request. Without a settlement, an
        aborted stream is free and can bypass the daily cap indefinitely; the
        recorder's missing-usage path fills a conservative estimate.
        """

        if not delta_text.strip():
            return
        if not provider or not model:
            fallback_provider, fallback_model = self._stream_identity(caller)
            provider = provider or fallback_provider
            model = model or fallback_model
        self._record_usage(
            LLMResponse(content=delta_text, provider=provider, model=model),
            caller=caller,
        )

    async def execute_sponsored_task(
        self,
        *,
        caller: str,
        payload: Mapping[str, Any],
        fallback_system_instruction: str,
        fallback_user_input: str,
        user_text: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        inject_core_memory: bool = False,
        contract_version: int | None = None,
    ) -> LLMResponse:
        """Run a sponsored-eligible task; fall back to the configured provider.

        The caller owns both representations: the structured ``payload`` for
        the Sponsored Runtime, and the legacy prompt pair for BYOK / Ollama.
        A missing runtime, quota, rate limit, or auth failure falls back so the
        feature keeps working; a contract mismatch fails loudly because it
        means shipped prompt bytes and the signed policy disagree.
        """

        if self.sponsored_provider is None:
            from .sponsored_adapter import sponsored_call

            with sponsored_call(
                caller,
                task={
                    "caller": caller,
                    "contract_version": contract_version,
                    "user_payload": payload,
                    "user_text": user_text,
                },
            ):
                return await self.complete_structured_task(
                    system_instruction=fallback_system_instruction,
                    user_input=fallback_user_input,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    caller=caller,
                    reasoning_effort=reasoning_effort,
                    inject_core_memory=inject_core_memory,
                )

        from .sponsored_tasks import DEFAULT_SPONSORED_REGISTRY

        contract = DEFAULT_SPONSORED_REGISTRY.resolve_caller(caller)
        provider = self._resolve_sponsored_provider()
        if contract is not None and provider is not None:
            try:
                async with self._provider_slot(
                    caller=caller,
                    bypass_background=_BACKGROUND_ADMISSION_BYPASS.get(),
                    guaranteed_free=True,
                ):
                    response = await provider.execute_task(
                        caller=caller,
                        contract_version=contract_version,
                        user_payload=payload,
                        user_text=user_text,
                    )
            except SponsoredError as exc:
                from openbiliclaw.sponsored_runtime_state import current_sponsored_settings

                if (
                    not is_fallback_allowed(exc)
                    or not current_sponsored_settings().fallback_to_user_provider
                ):
                    record_diagnostics_alert(
                        category="llm",
                        code=f"sponsored_{exc.code.lower()}",
                        message=f"Sponsored task failed for {caller}: {exc.code}",
                        source="sponsored",
                        severity="error",
                    )
                    raise LLMProviderExecutionError(
                        f"Sponsored task failed for {caller}: {exc.code}"
                    ) from exc
                logger.warning(
                    "Sponsored task %s unavailable (%s); falling back to configured provider",
                    caller,
                    exc.code,
                )
                record_diagnostics_alert(
                    category="llm",
                    code=f"sponsored_{exc.code.lower()}",
                    message=f"Sponsored task {caller} unavailable: {exc.code}",
                    source="sponsored",
                    severity="warning",
                )
            else:
                self._record_usage(response, caller=caller)
                return response

        async def complete_application_prompt() -> LLMResponse:
            return await self.complete_structured_task(
                system_instruction=fallback_system_instruction,
                user_input=fallback_user_input,
                temperature=temperature,
                max_tokens=max_tokens,
                caller=caller,
                reasoning_effort=reasoning_effort,
                inject_core_memory=inject_core_memory,
            )

        if contract is None or provider is None:
            return await complete_application_prompt()
        from .sponsored_router import bypass_sponsored

        with bypass_sponsored():
            return await complete_application_prompt()

    async def aclose(self, *, close_shared: bool = False) -> None:
        """Release owned provider resources without tearing down shared pools.

        Process-shared sponsored pools (shared with EmbeddingService and other
        services on the same loop) are left alive unless ``close_shared=True``.
        """
        provider = self.sponsored_provider
        if provider is not None:
            from .sponsored_router import is_shared_sponsored_provider

            if close_shared or not is_shared_sponsored_provider(provider):
                await provider.aclose()
        registry_close = getattr(self.registry, "aclose", None)
        if callable(registry_close):
            await registry_close()
        if close_shared:
            from .sponsored_router import close_shared_provider

            await close_shared_provider()

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        reasoning_effort: str | None = None,
        inject_core_memory: bool = True,
    ) -> LLMResponse:
        """Execute a JSON-mode task with core memory injection.

        ``reasoning_effort`` (v0.3.51+): pass ``""`` to disable the
        provider's thinking mode for this call. Recommended for
        structured tasks (eval / classify / write-expression) that
        don't benefit from chain-of-thought — disabling it on
        DeepSeek-V4 cuts a 30-item batch from ~10 min to ~30s.

        ``max_tokens`` is floored at :data:`MIN_STRUCTURED_MAX_TOKENS` so a
        reasoning-first endpoint can think *and* still emit the final JSON;
        callers asking for more than the floor keep their budget.
        """
        return await self.complete_with_core_memory(
            system_instruction=self._structured_json_contract(system_instruction),
            user_input=user_input,
            history=history,
            temperature=temperature,
            max_tokens=max(int(max_tokens), MIN_STRUCTURED_MAX_TOKENS),
            json_mode=True,
            caller=caller,
            reasoning_effort=reasoning_effort,
            inject_core_memory=inject_core_memory,
        )

    def supports_image_input(self, caller: str = "discovery.evaluate_batch") -> bool:
        """Check whether the resolved provider instance genuinely supports image input."""
        if self.sponsored_provider is not None:
            return bool(getattr(self.sponsored_provider, "supports_image_input", False))
        routed_chain = self._resolve_module_chain(caller)
        bucket = self._route_bucket_for_caller(caller)
        module_route = self.module_overrides.get(bucket) if bucket is not None else None
        if module_route is not None and module_route.custom_chain and not routed_chain:
            # Match completion routing: an explicitly custom but unusable
            # chain must not be treated as if it inherited the global route.
            return False
        routed = self._resolve_module_override(caller)
        provider_name = (
            routed_chain[0]
            if routed_chain
            else routed[0]
            if routed is not None
            else self.registry.default_provider
        ).strip()
        if not provider_name:
            return False

        provider_obj: object | None = None
        get_provider = getattr(self.registry, "get", None)
        if callable(get_provider):
            with suppress(Exception):
                provider_obj = get_provider(provider_name)

        override_model = routed[1] if routed is not None and routed[1] else None
        if provider_obj is not None:
            checker = getattr(provider_obj, "supports_image_input_for_model", None)
            if callable(checker):
                return bool(checker(override_model))
            # If the provider explicitly declares supports_image_input, trust it.
            if hasattr(provider_obj, "supports_image_input"):
                return bool(getattr(provider_obj, "supports_image_input", False))

        provider_type = getattr(self.registry, "provider_type", None)
        provider_key = (
            str(provider_type(provider_name) or "").strip().lower()
            if callable(provider_type)
            else provider_name.lower()
        )
        if provider_key not in {
            "openai",
            "openai_compatible",
            "openrouter",
            "orcarouter",
            "requesty",
            "api_route",
            "cheaperinference",
            "opencode_go",
        }:
            return False

        model = override_model or (
            str(getattr(provider_obj, "_model", "") or "") if provider_obj is not None else ""
        )
        model_lower = model.lower()
        vision_markers = (
            "gpt-4o",
            "gpt-4.1",
            "gpt-5",
            "o3",
            "o4",
            "vision",
            "vl",
            "qwen-vl",
            "pixtral",
            "llava",
            "gemini",
            "claude-3",
            "claude-sonnet-4",
        )
        return any(marker in model_lower for marker in vision_markers)

    async def complete_multimodal_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        image_inputs: list[dict[str, str]],
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        reasoning_effort: str | None = None,
        inject_core_memory: bool = True,
        bypass_semaphore: bool = False,
    ) -> LLMResponse:
        """Execute a JSON-mode task with user text plus image inputs."""
        # Multimodal batch evaluation pays the same reasoning-budget tax as
        # the text path; see MIN_STRUCTURED_MAX_TOKENS.
        max_tokens = max(int(max_tokens), MIN_STRUCTURED_MAX_TOKENS)
        stable_block, volatile_block = self._core_memory_blocks(inject_core_memory)
        parts = [self._structured_json_contract(system_instruction)]
        if stable_block:
            parts.append("以下是当前用户的 core memory，请作为理解背景：")
            parts.append(stable_block)
        system_content = "\n\n".join(parts)
        effective_reasoning_effort = self._reasoning_effort_for_call(
            caller,
            reasoning_effort,
        )

        user_text = self._prepend_volatile_core_memory(user_input, volatile_block)
        user_parts: list[dict[str, Any]] = [{"type": "text", "text": user_text}]
        for image in image_inputs:
            content_id = str(image.get("content_id") or "").strip()
            data_url = str(image.get("data_url") or "").strip()
            if not content_id or not data_url:
                continue
            cover_ref = f"cover:{content_id}"
            user_parts.append(
                {
                    "type": "text",
                    "text": (
                        f"Cover image {cover_ref} maps to the content_batch item whose "
                        f"cover_image_ref is {cover_ref}."
                    ),
                }
            )
            user_parts.append({"type": "image_url", "image_url": {"url": data_url}})

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_content}]
        if history:
            messages.extend(cast("list[dict[str, Any]]", history))
        messages.append({"role": "user", "content": user_parts})

        async def _do_user_call() -> LLMResponse:
            routed_chain = self._resolve_module_chain(caller)
            if routed_chain is not None:
                return await self.registry.complete_chain(
                    routed_chain,
                    cast("Any", messages),
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=True,
                    reasoning_effort=effective_reasoning_effort,
                )
            routed = self._resolve_module_override(caller)
            if routed is None:
                return await self.registry.complete(
                    cast("Any", messages),
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=True,
                    reasoning_effort=effective_reasoning_effort,
                )
            provider, model = routed
            return await self.registry.complete_provider(
                provider,
                cast("Any", messages),
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
                reasoning_effort=effective_reasoning_effort,
                model=model,
            )

        async def _do_llm_call() -> LLMResponse:
            from .sponsored_adapter import sponsored_call
            from .sponsored_router import try_sponsored_completion

            response = None
            if self.sponsored_provider is not None:
                response = await try_sponsored_completion(
                    cast("Any", messages),
                    provider=self.sponsored_provider,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=True,
                    reasoning_effort=effective_reasoning_effort,
                    caller=caller,
                )
            if response is not None:
                return response
            with sponsored_call(caller):
                return await _do_user_call()

        try:
            async with self._provider_slot(
                caller=caller,
                bypass_background=(bypass_semaphore or _BACKGROUND_ADMISSION_BYPASS.get()),
            ):
                response = await _do_llm_call()
                if response.content.strip():
                    self._record_usage(response, caller=caller)
        except LLMBudgetExhaustedError:
            # Admission control, not a provider failure: keep the type so
            # callers can stop their multi-call unit instead of retrying.
            raise
        except LLMProviderError as exc:
            raise LLMProviderExecutionError(str(exc)) from exc
        if not response.content.strip():
            raise LLMResponseContentError("LLM returned an empty response.")
        return response

    async def complete_with_tools(
        self,
        *,
        system_instruction: str,
        user_input: str,
        tools: list[dict[str, object]],
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        bypass_semaphore: bool = False,
    ) -> LLMResponse:
        """Execute a completion that may include tool/function calls.

        The LLM is given a set of tool definitions.  If it decides to call
        a tool, the response will have ``tool_calls`` populated.  Otherwise
        ``content`` will contain the text reply.

        This method uses JSON mode under the hood: the tools are serialised
        into the system prompt and the model is asked to return a JSON
        wrapper with either ``reply`` or ``tool_call`` keys.
        """
        tools_desc = "\n".join(f"- {t['name']}: {t.get('description', '')}" for t in tools)
        tool_names = [t["name"] for t in tools]
        augmented_system = (
            system_instruction + "\n\n"
            "<available_tools>\n" + tools_desc + "\n"
            "</available_tools>\n\n"
            "<tool_call_format>\n"
            "如果你需要调用工具，请返回如下 JSON（不要附带任何其他文字）：\n"
            '{"tool_call": {"name": "工具名", "arguments": {参数}}}\n'
            "如果不需要调用工具，正常回复用户即可（不要输出 JSON）。\n"
            "</tool_call_format>"
        )
        response = await self.complete_with_core_memory(
            system_instruction=augmented_system,
            user_input=user_input,
            history=history,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=False,
            caller=caller,
            bypass_semaphore=bypass_semaphore,
        )

        # Try to parse tool calls from the response
        content = (response.content or "").strip()
        if content.startswith("{"):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and "tool_call" in parsed:
                    call = parsed["tool_call"]
                    if isinstance(call, dict) and call.get("name") in tool_names:
                        response.tool_calls = [call]
                        response.content = ""
            except (json.JSONDecodeError, TypeError):
                pass  # Not valid JSON — treat as normal text reply

        return response

    async def complete_with_native_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str = "",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
    ) -> LLMResponse:
        """Execute one agent-loop step with multi-hop tool calling.

        Unlike :meth:`complete_with_tools` (single-turn, legacy flat tool
        dicts), this takes the full canonical message list — system, history,
        assistant messages with ``tool_calls`` and ``role="tool"`` results —
        plus OpenAI-format tool schemas, and is safe to call once per hop.

        When the routed provider implements native function calling
        (``supports_tool_calling``), the request goes through the registry's
        native FC chain with the usual fallback/cooldown semantics. Otherwise
        the messages are flattened into the prompt-simulation path: tool
        definitions (with JSON Schemas) are rendered into the system prompt
        and ``{"tool_call": ...}`` / ``{"tool_calls": [...]}`` JSON replies
        are parsed into normalized ``response.tool_calls``.

        Neither path injects core memory — agent-loop callers own the system
        prompt. A response with tool calls and empty content is valid; a
        response with neither raises ``LLMResponseContentError``.
        """
        effective_reasoning_effort = self._reasoning_effort_for_call(
            caller,
            reasoning_effort,
        )
        native = self._route_supports_native_tools(caller)
        if native:
            try:
                response = await self._complete_native_tool_call(
                    messages=messages,
                    tools=tools,
                    caller=caller,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=effective_reasoning_effort,
                    bypass_semaphore=bypass_semaphore,
                )
            except LLMToolCallUnsupportedError:
                # The route claimed support (first instance) but the actual
                # call resolved to an FC-less provider (e.g. responses-flavor
                # instance). Degrade to simulation instead of failing the turn.
                logger.info("Native tool calling unavailable at call time; simulating.")
                response = await self._complete_simulated_tool_call(
                    messages=messages,
                    tools=tools,
                    caller=caller,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=effective_reasoning_effort,
                    bypass_semaphore=bypass_semaphore,
                )
        else:
            response = await self._complete_simulated_tool_call(
                messages=messages,
                tools=tools,
                caller=caller,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=effective_reasoning_effort,
                bypass_semaphore=bypass_semaphore,
            )
        if not response.content.strip() and not response.tool_calls:
            raise LLMResponseContentError("LLM returned an empty response.")
        return response

    def _route_supports_native_tools(self, caller: str) -> bool:
        """Return whether the first provider of the resolved route has native FC."""
        if self.sponsored_provider is not None:
            return True
        routed_chain = self._resolve_module_chain(caller)
        if routed_chain is not None:
            return bool(routed_chain) and self.registry.provider_supports_tool_calling(
                routed_chain[0]
            )
        routed = self._resolve_module_override(caller)
        provider_name = routed[0] if routed is not None else self.registry.default_provider
        return self.registry.provider_supports_tool_calling(provider_name)

    async def _complete_native_tool_call(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str,
        temperature: float,
        max_tokens: int,
        reasoning_effort: str | None,
        bypass_semaphore: bool,
    ) -> LLMResponse:
        """Run one native-FC call under the provider slot and module routing."""

        async def _do_user_call() -> LLMResponse:
            routed_chain = self._resolve_module_chain(caller)
            if routed_chain is not None:
                return await self.registry.complete_with_tools_chain(
                    routed_chain,
                    messages,
                    tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            routed = self._resolve_module_override(caller)
            if routed is None:
                return await self.registry.complete_with_tools(
                    messages,
                    tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            provider, model = routed
            return await self.registry.complete_provider_with_tools(
                provider,
                messages,
                tools,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                model=model,
            )

        async def _do_llm_call() -> LLMResponse:
            from .sponsored_adapter import sponsored_call
            from .sponsored_router import try_sponsored_completion

            response = None
            if self.sponsored_provider is not None:
                response = await try_sponsored_completion(
                    messages,
                    tools=tools,
                    provider=self.sponsored_provider,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                    caller=caller,
                )
            if response is not None:
                return response
            with sponsored_call(caller):
                return await _do_user_call()

        try:
            async with self._provider_slot(
                caller=caller,
                bypass_background=(bypass_semaphore or _BACKGROUND_ADMISSION_BYPASS.get()),
            ):
                response = await _do_llm_call()
                if response.content.strip() or response.tool_calls:
                    self._record_usage(response, caller=caller)
                return response
        except LLMToolCallUnsupportedError:
            raise
        except LLMBudgetExhaustedError:
            # Admission control, not a provider failure: keep the type so
            # callers can stop their multi-call unit instead of retrying.
            raise
        except LLMProviderError as exc:
            raise LLMProviderExecutionError(str(exc)) from exc

    async def _complete_simulated_tool_call(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str,
        temperature: float,
        max_tokens: int,
        reasoning_effort: str | None,
        bypass_semaphore: bool,
    ) -> LLMResponse:
        """Prompt-simulation tool calling for providers without native FC."""
        system_instruction, history, user_input = _flatten_agent_messages(messages)
        tool_names = [_tool_schema_name(tool) for tool in tools]
        tool_names = [name for name in tool_names if name]
        if tools:
            augmented_system = (
                system_instruction + "\n\n"
                "<available_tools>\n" + _render_simulated_tool_block(tools) + "\n"
                "</available_tools>\n\n"
                "<tool_call_format>\n"
                "如果你需要调用工具，请返回如下 JSON（不要附带任何其他文字）：\n"
                '{"tool_call": {"name": "工具名", "arguments": {参数}}}\n'
                "需要连续调用多个工具时可以返回：\n"
                '{"tool_calls": [{"name": "工具名", "arguments": {参数}}, ...]}\n'
                "如果不需要调用工具，正常回复用户即可（不要输出 JSON）。\n"
                "</tool_call_format>"
            )
        else:
            augmented_system = system_instruction
        response = await self.complete_with_core_memory(
            system_instruction=augmented_system,
            user_input=user_input,
            history=history,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=False,
            caller=caller,
            reasoning_effort=reasoning_effort,
            bypass_semaphore=bypass_semaphore,
            # Agent-loop callers own the system prompt (including whatever
            # profile context they want); injecting core memory here would
            # diverge from the native-FC path, which takes messages verbatim.
            inject_core_memory=False,
        )
        if tools:
            calls = _parse_simulated_tool_calls(response.content, tool_names)
            if calls:
                response.tool_calls = calls
                response.content = ""
        return response

    async def stream_complete_with_native_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str = "",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        """Streaming variant of :meth:`complete_with_native_tools`.

        Native-FC routes stream content deltas live and deliver the
        aggregated response (with any ``tool_calls``) on the terminal chunk.
        The prompt-simulation route stays one-shot — whether the reply is a
        tool_call JSON payload is known only after the full text arrives —
        so its final text is emitted as a single delta.
        """
        effective_reasoning_effort = self._reasoning_effort_for_call(
            caller,
            reasoning_effort,
        )
        native = self._route_supports_native_tools(caller)
        terminal: LLMResponse | None = None
        emitted_delta = False
        if native:
            try:
                # ``aclosing`` forces the inner generator's finally block (which
                # settles usage before releasing the daily-budget reservation)
                # to finish before the public stream's aclose() returns.
                async with aclosing(
                    self._stream_native_tool_call(
                        messages=messages,
                        tools=tools,
                        caller=caller,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        reasoning_effort=effective_reasoning_effort,
                        bypass_semaphore=bypass_semaphore,
                    )
                ) as stream:
                    async for chunk in stream:
                        if chunk.delta:
                            emitted_delta = True
                        if chunk.response is not None:
                            terminal = chunk.response
                        yield chunk
            except LLMToolCallUnsupportedError:
                if emitted_delta or terminal is not None:
                    raise
                # Same degrade-to-simulation contract as the one-shot path.
                logger.info("Native tool calling unavailable at call time; simulating.")
                async for chunk in self._stream_simulated_tool_call(
                    messages=messages,
                    tools=tools,
                    caller=caller,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=effective_reasoning_effort,
                    bypass_semaphore=bypass_semaphore,
                ):
                    if chunk.response is not None:
                        terminal = chunk.response
                    yield chunk
        else:
            async for chunk in self._stream_simulated_tool_call(
                messages=messages,
                tools=tools,
                caller=caller,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=effective_reasoning_effort,
                bypass_semaphore=bypass_semaphore,
            ):
                if chunk.response is not None:
                    terminal = chunk.response
                yield chunk
        if terminal is None or (not terminal.content.strip() and not terminal.tool_calls):
            raise LLMResponseContentError("LLM returned an empty response.")

    async def _stream_native_tool_call(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str,
        temperature: float,
        max_tokens: int,
        reasoning_effort: str | None,
        bypass_semaphore: bool,
    ) -> AsyncGenerator[LLMStreamChunk, None]:
        """Run one streaming native-FC call under the provider slot and routing."""

        def _route_user_stream() -> AsyncIterator[LLMStreamChunk]:
            routed_chain = self._resolve_module_chain(caller)
            if routed_chain is not None:
                return self.registry.stream_with_tools_chain(
                    routed_chain,
                    messages,
                    tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            routed = self._resolve_module_override(caller)
            if routed is None:
                return self.registry.stream_complete_with_tools(
                    messages,
                    tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
            provider, model = routed
            return self.registry.stream_provider_with_tools(
                provider,
                messages,
                tools,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
                model=model,
            )

        async def _route_stream() -> AsyncGenerator[LLMStreamChunk, None]:
            from .sponsored_adapter import stream_in_sponsored_call
            from .sponsored_router import stream_project_completion

            if self.sponsored_provider is None:
                async with aclosing(
                    stream_in_sponsored_call(_route_user_stream(), caller)
                ) as stream:
                    async for chunk in stream:
                        yield chunk
                return
            async with _closing_stream(
                stream_project_completion(
                    cast("Any", messages),
                    provider=self.sponsored_provider,
                    fallback=_route_user_stream,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    caller=caller,
                    tools=tools,
                    reasoning_effort=reasoning_effort,
                )
            ) as stream:
                async for chunk in stream:
                    yield chunk

        terminal: LLMResponse | None = None
        delta_text = ""
        stream_provider = ""
        stream_model = ""
        try:
            async with self._provider_slot(
                caller=caller,
                bypass_background=(bypass_semaphore or _BACKGROUND_ADMISSION_BYPASS.get()),
            ):
                try:
                    async with _closing_stream(_route_stream()) as stream:
                        async for chunk in stream:
                            if chunk.provider:
                                stream_provider = chunk.provider
                            if chunk.model:
                                stream_model = chunk.model
                            if chunk.delta:
                                delta_text += chunk.delta
                            if chunk.response is not None:
                                terminal = chunk.response
                            yield chunk
                finally:
                    if terminal is not None and (terminal.content.strip() or terminal.tool_calls):
                        if not terminal.provider:
                            terminal.provider = stream_provider
                        if not terminal.model:
                            terminal.model = stream_model
                        self._record_usage(terminal, caller=caller)
                    elif terminal is None:
                        self._settle_partial_stream(
                            caller=caller,
                            delta_text=delta_text,
                            provider=stream_provider,
                            model=stream_model,
                        )
        except LLMToolCallUnsupportedError:
            raise
        except LLMBudgetExhaustedError:
            # Admission control, not a provider failure: keep the type so
            # callers can stop their multi-call unit instead of retrying.
            raise
        except LLMProviderError as exc:
            raise LLMProviderExecutionError(str(exc)) from exc

    async def _stream_simulated_tool_call(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str,
        temperature: float,
        max_tokens: int,
        reasoning_effort: str | None,
        bypass_semaphore: bool,
    ) -> AsyncIterator[LLMStreamChunk]:
        """One-shot streaming adapter over the prompt-simulation tool path."""
        response = await self._complete_simulated_tool_call(
            messages=messages,
            tools=tools,
            caller=caller,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
            bypass_semaphore=bypass_semaphore,
        )
        if response.content:
            yield LLMStreamChunk(delta=response.content)
        yield LLMStreamChunk(response=response)

    async def complete_socratic_dialogue(
        self,
        *,
        user_message: str,
        history: list[dict[str, str]],
        caller: str = "",
    ) -> LLMResponse:
        """Generate a Socratic dialogue reply using core memory context."""
        tone_profile = self._build_dialogue_tone_profile()
        preference_raw = self.memory.get_layer("preference").data
        source_mix = preference_layer_from_dict(preference_raw).source_platform_mix
        prompt_messages = build_socratic_dialogue_prompt(
            user_message=user_message,
            core_memory_text="",
            tone_profile=tone_profile,
            history=[],
            source_platform_mix=source_mix or None,
            reply_style=self.reply_style,
            dialogue_tone_prompt=self.dialogue_tone_prompt,
            output_language=self.output_language,
        )
        return await self.complete_with_core_memory(
            system_instruction=prompt_messages[0]["content"],
            # The builder appends the locale directive to the user message; the
            # raw user text must still be what gets persisted as chat history.
            user_input=prompt_messages[-1]["content"],
            history=history,
            caller=caller,
        )

    async def stream_socratic_dialogue(
        self,
        *,
        user_message: str,
        history: list[dict[str, str]],
        caller: str = "",
    ) -> AsyncIterator[LLMStreamChunk]:
        """Streaming variant of :meth:`complete_socratic_dialogue`."""
        tone_profile = self._build_dialogue_tone_profile()
        preference_raw = self.memory.get_layer("preference").data
        source_mix = preference_layer_from_dict(preference_raw).source_platform_mix
        prompt_messages = build_socratic_dialogue_prompt(
            user_message=user_message,
            core_memory_text="",
            tone_profile=tone_profile,
            history=[],
            source_platform_mix=source_mix or None,
            reply_style=self.reply_style,
            dialogue_tone_prompt=self.dialogue_tone_prompt,
            output_language=self.output_language,
        )
        async with _closing_stream(
            self.stream_complete_with_core_memory(
                system_instruction=prompt_messages[0]["content"],
                user_input=prompt_messages[-1]["content"],
                history=history,
                caller=caller,
            )
        ) as stream:
            async for chunk in stream:
                yield chunk

    def _build_dialogue_tone_profile(self) -> ToneProfile:
        """Infer tone profile for dialogue from persisted memory."""
        soul_raw = self.memory.get_layer("soul").data
        preference_raw = self.memory.get_layer("preference").data
        profile = None
        if soul_raw:
            profile = SoulProfile.from_dict(soul_raw)
            profile.preferences = preference_layer_from_dict(preference_raw)
        return build_tone_profile(
            profile=profile,
            preference_summary=self.memory.get_core_memory().get("preference_summary", {}),
            recent_feedback=[],
        )


def _tool_schema_name(tool: dict[str, Any]) -> str:
    """Extract the function name from an OpenAI-format tool schema."""
    function = tool.get("function")
    if isinstance(function, dict):
        return str(function.get("name") or "").strip()
    return ""


def _render_simulated_tool_block(tools: list[dict[str, Any]]) -> str:
    """Render OpenAI-format tool schemas as a prompt-level tool list."""
    lines: list[str] = []
    for tool in tools:
        function = tool.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        description = str(function.get("description") or "")
        line = f"- {name}: {description}"
        parameters = function.get("parameters")
        if isinstance(parameters, dict) and parameters:
            line += f"\n  parameters: {json.dumps(parameters, ensure_ascii=False)}"
        lines.append(line)
    return "\n".join(lines)


def _flatten_agent_messages(
    messages: list[dict[str, Any]],
) -> tuple[str, list[dict[str, str]], str]:
    """Flatten canonical tool-calling messages for the simulation path.

    Returns ``(system_instruction, history, user_input)``: system messages
    join into the instruction; assistant turns with ``tool_calls`` become
    text annotations; ``role="tool"`` results become user-role result notes.
    The last flattened message becomes ``user_input`` when it is user-role
    (always true for the loop: hop 1 ends with the user message, later hops
    end with tool results); otherwise a continuation marker is appended.
    """
    system_parts: list[str] = []
    flattened: list[dict[str, str]] = []
    for message in messages:
        role = str(message.get("role") or "")
        content = message.get("content")
        text = content if isinstance(content, str) else str(content or "")
        if role == "system":
            if text.strip():
                system_parts.append(text)
            continue
        if role == "assistant":
            calls = message.get("tool_calls")
            if isinstance(calls, list) and calls:
                descriptions = []
                for call in calls:
                    function = call.get("function") if isinstance(call, dict) else None
                    if not isinstance(function, dict):
                        continue
                    call_name = str(function.get("name") or "")
                    call_args = str(function.get("arguments") or "")
                    descriptions.append(f"{call_name}({call_args})")
                if descriptions:
                    note = f"（调用了工具 {'；'.join(descriptions)}）"
                    text = f"{text}\n{note}".strip()
            flattened.append({"role": "assistant", "content": text})
            continue
        if role == "tool":
            flattened.append({"role": "user", "content": f"[工具执行结果] {text}"})
            continue
        flattened.append({"role": "user", "content": text})

    user_input = "（请根据以上工具结果继续回答用户）"
    if flattened and flattened[-1]["role"] == "user":
        user_input = flattened.pop()["content"]
    return "\n\n".join(system_parts), flattened, user_input


def _parse_simulated_tool_calls(
    content: str,
    tool_names: list[str],
) -> list[dict[str, Any]] | None:
    """Parse ``{"tool_call": ...}`` / ``{"tool_calls": [...]}`` JSON replies.

    Returns normalized ``{"id", "name", "arguments", "arguments_raw"}``
    entries, or ``None`` when the content is not a whole-message tool-call
    JSON object. Calls naming unknown tools are dropped.
    """
    text = (content or "").strip()
    if not text.startswith("{"):
        return None
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict) or set(parsed) not in ({"tool_call"}, {"tool_calls"}):
        return None
    raw_calls: list[Any] = []
    single = parsed.get("tool_call")
    if isinstance(single, dict):
        raw_calls.append(single)
    multiple = parsed.get("tool_calls")
    if isinstance(multiple, list):
        raw_calls.extend(multiple)
    if not raw_calls:
        return None
    known = {name for name in tool_names if name}
    calls: list[dict[str, Any]] = []
    for raw in raw_calls:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if name not in known:
            continue
        arguments = raw.get("arguments")
        calls.append(
            {
                "id": f"sim-{uuid.uuid4().hex[:8]}",
                "name": name,
                "arguments": arguments if isinstance(arguments, dict) else {},
                "arguments_raw": "",
            }
        )
    return calls or None
