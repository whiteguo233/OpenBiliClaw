"""Initialization must observe successful prompt-sized work, not just 200-row groups."""

import asyncio
import json
from typing import Any

import pytest

from openbiliclaw.cli import _await_with_progress_deadline, _InitProgressMarker
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.prompts import build_preference_analysis_prompt
from openbiliclaw.llm.service import is_llm_rate_limit_error
from openbiliclaw.soul.preference_analyzer import PreferenceAnalyzer


@pytest.mark.asyncio
async def test_prompt_splits_keep_guided_init_alive_and_report_actual_batches() -> None:
    completed = 0

    class RespondingService:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            nonlocal completed
            await asyncio.sleep(0)
            completed += 1
            return LLMResponse(
                content=json.dumps(
                    {"interests": [{"name": "编程", "category": "科技", "weight": 0.7}]}
                ),
                provider="siliconflow_free",
            )

    base = build_preference_analysis_prompt(events=[], existing_preference={})
    analyzer = PreferenceAnalyzer(
        RespondingService(), max_prompt_chars=sum(len(m["content"]) for m in base) + 1800
    )
    events = [
        {"event_type": "view", "title": f"编程 {i}", "context": "示例上下文" * 180}
        for i in range(16)
    ]
    # Each model response advances the watchdog clock by 20 ms. Host scheduling
    # delays must not count as a stall in this simulated model.
    marker = _InitProgressMarker(clock=lambda: completed * 0.02)
    idle_seconds = 0.12
    progress: list[tuple[int, int]] = []

    async def report(done: int, total: int) -> None:
        progress.append((done, total))
        marker.touch()

    result = await _await_with_progress_deadline(
        analyzer.analyze_events(
            events=events,
            existing_preference={},
            event_chunk_size=16,
            progress_callback=report,
            llm_concurrency=1,
        ),
        marker=marker,
        idle_seconds=idle_seconds,
        absolute_seconds=3,
        poll_seconds=0,
    )
    assert result["interests"]
    assert completed >= 8
    assert marker.last == marker.now() > idle_seconds
    assert len(progress) == completed
    assert progress == [(i, completed) for i in range(1, completed + 1)]
    assert analyzer.planned_batch_count(events, event_chunk_size=16) == completed


@pytest.mark.asyncio
@pytest.mark.parametrize("chunk_size", [0, 2])
async def test_free_context_guard_splits_at_the_preference_call_site(chunk_size: int) -> None:
    from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
    from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError

    calls: list[str] = []

    class GuardedService:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            text = kwargs["user_input"]
            calls.append(text)
            if "EVENT_A" in text and "EVENT_B" in text:
                SponsoredChatAdapter._raise(
                    SponsoredRequestTooLargeError("Qwen/Qwen3-8B context budget exceeded")
                )
            return LLMResponse(content='{"interests": []}', provider="siliconflow_free")

    await PreferenceAnalyzer(GuardedService()).analyze_events(
        events=[{"title": "EVENT_A"}, {"title": "EVENT_B"}],
        existing_preference={},
        event_chunk_size=chunk_size,
    )
    assert len(calls) == 3


@pytest.mark.parametrize("failure", ["timeout", "tls_disconnect"])
@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("chunk_size", [0, 2])
async def test_free_timeout_recovers_once_with_smaller_read_only_batches(
    persistent: bool, chunk_size: int, failure: str
) -> None:
    from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
    from openbiliclaw.llm.sponsored_errors import SponsoredUnavailableError, SponsoredUpstreamError
    from openbiliclaw.soul.preference_analyzer import PreferenceAnalysisError

    calls: list[str] = []

    class TimingOutService:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            text = kwargs["user_input"]
            calls.append(text)
            if persistent or ("EVENT_A" in text and "EVENT_B" in text):
                SponsoredChatAdapter._raise(
                    SponsoredUnavailableError("sponsored runtime timed out")
                    if failure == "timeout"
                    else SponsoredUpstreamError(
                        "transport error: Network Error: Error encountered in the status line: "
                        "peer closed connection without sending TLS close_notify"
                    )
                )
            return LLMResponse(content='{"interests": []}', provider="siliconflow_free")

    work = PreferenceAnalyzer(TimingOutService()).analyze_events(
        events=[{"title": "EVENT_A"}, {"title": "EVENT_B"}],
        existing_preference={},
        event_chunk_size=chunk_size,
    )
    if persistent:
        with pytest.raises(PreferenceAnalysisError):
            await work
        assert len(calls) == 2
    else:
        await work
        assert len(calls) == 3


def test_initialization_deadline_scales_with_actual_prompt_batches() -> None:
    from openbiliclaw.cli import _profile_analysis_deadlines

    _, original = _profile_analysis_deadlines(event_count=200, requested=None, concurrency=1)
    _, actual = _profile_analysis_deadlines(
        event_count=200, requested=None, concurrency=1, batch_count=40
    )
    assert actual > original
    assert _profile_analysis_deadlines(event_count=200, requested=7, batch_count=40) == (None, 7)


@pytest.mark.parametrize("chunk_size", [0, 2])
@pytest.mark.parametrize(
    "code", ["AUTH_FAILED", "QUOTA_EXCEEDED", "BALANCE_LOW", "POLICY_INVALID", "LEDGER_TAMPERED"]
)
async def test_free_permanent_error_is_not_retried_even_with_timeout_text(
    chunk_size: int, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
    from openbiliclaw.llm.sponsored_errors import _ERROR_TYPES
    from openbiliclaw.soul.preference_analyzer import PreferenceAnalysisError

    async def unexpected_wait(seconds: float) -> None:
        pytest.fail(f"Permanent {code} triggered a {seconds}s cooldown")

    monkeypatch.setattr(asyncio, "sleep", unexpected_wait)
    calls = 0

    class RejectedService:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            nonlocal calls
            calls += 1
            SponsoredChatAdapter._raise(_ERROR_TYPES[code]("operation timed out"))
            raise AssertionError("unreachable")

    with pytest.raises(PreferenceAnalysisError):
        await PreferenceAnalyzer(RejectedService()).analyze_events(
            events=[{"title": "EVENT_A"}, {"title": "EVENT_B"}],
            existing_preference={},
            event_chunk_size=chunk_size,
        )
    assert calls == 1


@pytest.mark.parametrize(
    ("message", "expected_calls"),
    [("local rate limit reached", 1), ("upstream rate limit reached", 2)],
)
async def test_chunked_free_rate_limit_respects_transport_retry(
    message: str, expected_calls: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openbiliclaw.llm.base import LLMRateLimitError
    from openbiliclaw.llm.service import LLMProviderExecutionError
    from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
    from openbiliclaw.llm.sponsored_errors import SponsoredRateLimitedError
    from openbiliclaw.soul.preference_analyzer import PreferenceAnalysisError

    monkeypatch.setattr(
        "openbiliclaw.soul.preference_analyzer.PREFERENCE_RATE_LIMIT_RETRY_SECONDS", 0
    )
    calls = 0

    class LimitedService:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            nonlocal calls
            calls += 1
            if calls == 1:
                try:
                    SponsoredChatAdapter._raise(SponsoredRateLimitedError(message))
                except LLMRateLimitError as exc:
                    raise LLMProviderExecutionError("rate limited") from exc
            return LLMResponse(content='{"interests": []}', provider="siliconflow_free")

    work = PreferenceAnalyzer(LimitedService()).analyze_events(
        events=[{"title": "EVENT_A"}],
        existing_preference={},
        event_chunk_size=1,
    )
    if expected_calls == 1:
        with pytest.raises(PreferenceAnalysisError, match="rate limited"):
            await work
    else:
        await work
    assert calls == expected_calls


@pytest.mark.parametrize(
    ("code", "message", "retryable"),
    [
        ("QUOTA_EXCEEDED", "not enough quota", False),
        ("BALANCE_LOW", "low balance", False),
        ("RATE_LIMITED", "local rate limit reached", False),
        ("RATE_LIMITED", "upstream rate limit reached", True),
    ],
)
async def test_retry_policy_survives_registry_cooldown(
    code: str, message: str, retryable: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openbiliclaw.llm.base import LLMProviderError, LLMRegistry
    from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
    from openbiliclaw.llm.sponsored_errors import _ERROR_TYPES

    calls = 0

    async def reject(*args: Any, **kwargs: Any) -> LLMResponse:
        nonlocal calls
        calls += 1
        SponsoredChatAdapter._raise(_ERROR_TYPES[code](message))

    adapter = SponsoredChatAdapter()
    monkeypatch.setattr(adapter, "complete", reject)
    registry = LLMRegistry()
    registry.register(adapter, name="test-free")
    alerts: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "openbiliclaw.llm.base.record_diagnostics_alert", lambda **kw: alerts.append(kw)
    )
    for route in ("chain", "exact", "chain"):
        with pytest.raises(LLMProviderError) as failure:
            if route == "exact":
                await registry.complete_provider("test-free", [])
            else:
                await registry.complete_chain(["test-free"], [])
        assert is_llm_rate_limit_error(failure.value)
        assert is_llm_rate_limit_error(failure.value, retryable_only=True) is retryable
        if code in {"QUOTA_EXCEEDED", "BALANCE_LOW"}:
            from openbiliclaw.llm.base import safe_llm_failure_message

            detail = safe_llm_failure_message(failure.value)
            assert ("共享" if code == "BALANCE_LOW" else "额度") in detail
            assert "429" not in detail
            assert alerts[0]["code"] == f"sponsored_{code.lower()}"
            assert all("429" not in a["message"] for a in alerts)
    assert calls == 1


def test_local_budget_refusal_is_not_a_retryable_provider_limit() -> None:
    from openbiliclaw.llm.base import LLMDailyBudgetExceededError
    from openbiliclaw.llm.service import LLMProviderExecutionError

    failure = LLMProviderExecutionError("rate limited")
    failure.__cause__ = LLMDailyBudgetExceededError("daily budget exceeded")
    assert is_llm_rate_limit_error(failure)
    assert not is_llm_rate_limit_error(failure, retryable_only=True)


@pytest.mark.parametrize("model", ["Qwen/Qwen3-8B", "Qwen/Qwen3.5-4B"])
async def test_free_preference_wire_disables_thinking_and_bounds_output(model: str) -> None:
    from openbiliclaw.llm.base import LLMRegistry
    from openbiliclaw.llm.service import LLMService
    from openbiliclaw.llm.sponsored_profiles import approved_registry
    from openbiliclaw.llm.sponsored_provider import SponsoredProvider

    captured: list[dict[str, Any]] = []

    class Capture(SponsoredProvider):
        async def _execute_task_once(self, **kwargs: Any) -> LLMResponse:
            captured.append(kwargs["user_payload"])
            return LLMResponse(content='{"interests": []}', provider="sponsored", model=model)

    sdk = Capture(["unused"], registry=approved_registry(), model=model)
    service = LLMService(registry=LLMRegistry(), memory=None, sponsored_provider=sdk)
    analyzer = PreferenceAnalyzer(service)
    await analyzer.analyze_events(events=[{"title": "Rust 入门"}], existing_preference={})
    assert captured[0]["reasoning_effort"] == ""
    assert captured[0]["max_tokens"] <= 4096


@pytest.mark.parametrize(
    "message",
    [
        "transport error: certificate verify failed",
        "completion was truncated or rejected",
        "completion model mismatch",
        "invalid JSON response",
    ],
)
def test_free_recovery_does_not_hide_permanent_or_invalid_upstream_responses(message):
    from openbiliclaw.llm.sponsored_errors import SponsoredUpstreamError

    assert not PreferenceAnalyzer._is_free_transient_error(SponsoredUpstreamError(message))
