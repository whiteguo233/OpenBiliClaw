"""Tests for LLM providers."""

from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from openbiliclaw.llm.api_route_provider import ApiRouteProvider
from openbiliclaw.llm.base import (
    LLM_CONNECTIVITY_PROBE_MAX_TOKENS,
    LLMAuthError,
    LLMInvalidRequestError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponseError,
    LLMTimeoutError,
    is_reasoning_budget_exhausted,
)
from openbiliclaw.llm.cheaperinference_provider import CheaperInferenceProvider
from openbiliclaw.llm.claude_provider import ClaudeProvider
from openbiliclaw.llm.gemini_provider import GeminiProvider, gemini_sdk_available
from openbiliclaw.llm.ollama_provider import OllamaProvider
from openbiliclaw.llm.openai_provider import DeepSeekProvider, OpenAIProvider
from openbiliclaw.llm.opencode_go_provider import OpenCodeGoProvider
from openbiliclaw.llm.openrouter_provider import OpenRouterProvider
from openbiliclaw.llm.orcarouter_provider import OrcaRouterProvider
from openbiliclaw.llm.requesty_provider import RequestyProvider


def _openai_response(content: str = "ok") -> SimpleNamespace:
    return SimpleNamespace(
        model="gpt-4o",
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        ),
    )


def test_connectivity_probe_token_budget_is_4096() -> None:
    assert LLM_CONNECTIVITY_PROBE_MAX_TOKENS == 4096


@pytest.mark.asyncio
async def test_openai_provider_normalizes_response(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_create(**_: object) -> SimpleNamespace:
        return _openai_response("hello")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "hello"
    assert response.provider == "openai"
    assert response.model == "gpt-4o"
    assert response.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
    }


@pytest.mark.asyncio
async def test_openai_reasoning_model_defaults_to_medium_and_channel_empty_omits_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", model="gpt-5.5")
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "deep"}])
    await provider.complete(
        [{"role": "user", "content": "channel"}],
        reasoning_effort="",
    )

    assert calls[0]["reasoning_effort"] == "medium"
    assert "reasoning_effort" not in calls[1]


@pytest.mark.asyncio
async def test_openai_reasoning_model_preserves_explicit_documented_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", model="gpt-5.5")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete(
        [{"role": "user", "content": "deep"}],
        reasoning_effort="xhigh",
    )

    assert captured["reasoning_effort"] == "xhigh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("model", "base_url", "provider_name", "reasoning_effort"),
    [
        ("gpt-4o", "", "openai", "medium"),
        ("gpt-5.5", "https://relay.example.com/v1", "openai_compatible", ""),
    ],
)
async def test_openai_does_not_send_effort_to_nonreasoning_or_compatible_routes(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    base_url: str,
    provider_name: str,
    reasoning_effort: str,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model=model,
        base_url=base_url,
        provider_name=provider_name,
        reasoning_effort=reasoning_effort,
    )
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "hi"}])

    assert "reasoning_effort" not in captured


@pytest.mark.asyncio
async def test_openai_compatible_passes_through_explicit_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model="vendor-reasoning-model",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
        reasoning_effort="high",
    )
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "hi"}])

    assert captured["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_openai_compatible_empty_reasoning_effort_stays_wire_compatible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model="vendor-model",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
        reasoning_effort="",
    )
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "hi"}])

    assert "reasoning_effort" not in captured


@pytest.mark.asyncio
async def test_openai_provider_lists_sorted_unique_model_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_list() -> SimpleNamespace:
        return SimpleNamespace(
            data=[
                SimpleNamespace(id="z-model"),
                SimpleNamespace(id="a-model"),
                SimpleNamespace(id="z-model"),
                SimpleNamespace(id=""),
            ]
        )

    monkeypatch.setattr(provider, "_create_model_list", fake_list)

    assert await provider.list_models() == ["a-model", "z-model"]


@pytest.mark.asyncio
async def test_openai_provider_accepts_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", model="default-model")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("override-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="override-model",
    )

    assert response.content == "override-ok"
    assert captured["model"] == "override-model"
    assert provider._model == "default-model"


@pytest.mark.asyncio
async def test_openai_provider_skips_response_format_for_lm_studio_json_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LM Studio loses content with both json_object and json_schema, so we skip response_format."""
    provider = OpenAIProvider(
        api_key="lm-studio",
        model="qwen3.5-9b",
        base_url="http://127.0.0.1:1234/v1",
        provider_name="openai_compatible",
    )
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response('{"ok": true}')

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    assert "response_format" not in captured


@pytest.mark.asyncio
async def test_openai_provider_retries_json_mode_with_schema_when_json_object_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        base_url="http://localhost:8000/v1",
        provider_name="openai_compatible",
    )
    response_formats: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        response_format = kwargs["response_format"]
        assert isinstance(response_format, dict)
        response_formats.append(response_format)
        if response_format["type"] == "json_object":
            raise LLMProviderError(
                "openai_compatible request failed: HTTP 400: "
                '"response_format.type" must be "json_schema" or "text"'
            )
        return _openai_response('{"ok": true}')

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    assert response.content == '{"ok": true}'
    assert [item["type"] for item in response_formats] == ["json_object", "json_schema"]


@pytest.mark.asyncio
async def test_openai_provider_retries_transient_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")
    calls = {"count": 0}

    async def fake_sleep(_: float) -> None:
        return None

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        if calls["count"] == 1:
            raise LLMProviderError("temporary")
        return _openai_response("retry-ok")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "retry-ok"
    assert calls["count"] == 2


@pytest.mark.asyncio
async def test_openai_provider_refreshes_token_once_on_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_calls: list[bool] = []

    async def token_provider(force_refresh: bool = False) -> str:
        token_calls.append(force_refresh)
        return "fresh-token" if force_refresh else "initial-token"

    provider = OpenAIProvider(api_key="stale-token", token_provider=token_provider)
    calls = {"count": 0}

    class UnauthorizedError(Exception):
        status_code = 401

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        if calls["count"] == 1:
            raise UnauthorizedError("unauthorized")
        assert provider._client.api_key == "fresh-token"
        return _openai_response("after-refresh")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "after-refresh"
    assert calls["count"] == 2
    assert token_calls == [False, True]


@pytest.mark.asyncio
async def test_openai_provider_maps_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_sleep(_: float) -> None:
        return None

    async def fake_create(**_: object) -> SimpleNamespace:
        raise TimeoutError("slow")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMTimeoutError):
        await provider.complete([{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_openai_provider_does_not_retry_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")
    calls = {"count": 0}

    class RateLimitError(Exception):
        status_code = 429

    async def fake_sleep(_: float) -> None:
        pytest.fail("rate-limited requests should not sleep for provider retries")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise RateLimitError("too many requests")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMRateLimitError):
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_openai_provider_does_not_retry_unauthorized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 401 is terminal until the user edits config.

    Retrying it three times per shard multiplied the rejected requests visible
    in the provider console — a reporter saw "my token has usage records" while
    init still failed with 401 — and stretched the perceived hang.
    """
    provider = OpenAIProvider(
        api_key="test-key",
        base_url="https://api.sensenova.cn/compatible-mode/v1",
        provider_name="openai_compatible",
    )
    calls = {"count": 0}

    class UnauthorizedError(Exception):
        status_code = 401
        body = {"error": {"message": "invalid token", "type": "authentication_error"}}

    async def fake_sleep(_: float) -> None:
        pytest.fail("auth failures should not burn provider retries")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise UnauthorizedError("Error code: 401")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMAuthError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1
    # The identity travels with the error so user-facing copy can name which
    # of several configured keys was rejected.
    assert exc_info.value.provider_name == "openai_compatible"
    assert exc_info.value.endpoint == "https://api.sensenova.cn/compatible-mode/v1"


@pytest.mark.asyncio
async def test_openai_provider_does_not_retry_missing_model_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        base_url="https://api.sensenova.cn/compatible-mode/v1",
        provider_name="openai_compatible",
    )
    calls = {"count": 0}

    class NotFoundError(Exception):
        status_code = 404
        body = {
            "error": {
                "message": "model route not found",
                "type": "not_found_error",
                "code": "5",
            }
        }

    async def fake_sleep(_: float) -> None:
        pytest.fail("a missing model route should fail fast until config changes")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise NotFoundError("Error code: 404")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMProviderError, match="model route not found"):
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_openai_provider_treats_insufficient_balance_as_provider_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key")
    calls = {"count": 0}

    class PaymentRequiredError(Exception):
        status_code = 402
        body = {
            "error": {
                "message": "Insufficient Balance",
                "type": "unknown_error",
                "code": "invalid_request_error",
            }
        }

    async def fake_sleep(_: float) -> None:
        pytest.fail("billing/quota failures should not burn provider retries")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise PaymentRequiredError("Error code: 402 - Insufficient Balance")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.openai_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMRateLimitError):
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_openai_provider_rejects_empty_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_create(**_: object) -> SimpleNamespace:
        return _openai_response("")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)

    with pytest.raises(LLMResponseError):
        await provider.complete([{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_openai_provider_reports_reasoning_only_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        provider_name="openai_compatible",
    )

    async def fake_create(**_: object) -> SimpleNamespace:
        return SimpleNamespace(
            model="reasoning-model",
            choices=[
                SimpleNamespace(
                    finish_reason="length",
                    message=SimpleNamespace(
                        content="",
                        reasoning_content="reasoning tokens were returned",
                    ),
                )
            ],
            usage=SimpleNamespace(
                prompt_tokens=10,
                completion_tokens=4096,
                total_tokens=4106,
            ),
        )

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])

    message = str(exc_info.value)
    assert "returned reasoning but no final content" in message
    assert "finish_reason=length" in message


@pytest.mark.asyncio
async def test_openai_compatible_retries_explicit_no_reasoning_with_disabled_thinking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gateway that ignores an omitted effort gets one explicit disable retry."""
    provider = OpenAIProvider(
        api_key="test-key",
        model="deepseek-v4-flash",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
    )
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) < 3:
            return SimpleNamespace(
                model="deepseek-v4-flash",
                choices=[
                    SimpleNamespace(
                        finish_reason="length",
                        message=SimpleNamespace(
                            content="",
                            reasoning_content="reasoning exhausted the output budget",
                        ),
                    )
                ],
                usage=SimpleNamespace(
                    prompt_tokens=10,
                    completion_tokens=4096,
                    total_tokens=4106,
                ),
            )
        return _openai_response('{"keywords":["并发控制"]}')

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "return json"}],
        json_mode=True,
        reasoning_effort="",
    )

    assert response.content == '{"keywords":["并发控制"]}'
    assert len(calls) == 3
    assert calls[0]["response_format"] == calls[1]["response_format"] == {"type": "json_object"}
    assert "extra_body" not in calls[0]
    assert "response_format" not in calls[2]
    assert calls[1]["extra_body"] == calls[2]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in calls[2]


@pytest.mark.asyncio
async def test_compatible_explicit_no_reasoning_keeps_json_after_thoughts_hit_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", provider_name="openai_compatible")
    calls: list[dict[str, object]] = []

    async def request(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        if kwargs.get("extra_body") != {"thinking": {"type": "disabled"}}:
            return _length_exhausted_response()
        if "response_format" not in kwargs:
            return _openai_response("Here are your scores.")
        return _openai_response('{"results":[{"id":"0","score":0.84}]}')

    monkeypatch.setattr(provider, "_request_with_retry", request)
    for _ in range(2):
        response = await provider.complete(
            [{"role": "user", "content": "return json"}],
            json_mode=True,
            reasoning_effort="",
            max_tokens=8192,
        )
        assert response.content == '{"results":[{"id":"0","score":0.84}]}'
    assert len(calls) == 3
    assert all(call["response_format"] == {"type": "json_object"} for call in calls)
    assert all(call["max_tokens"] == 8192 for call in calls)
    assert "extra_body" not in calls[0]
    await provider.aclose()


@pytest.mark.asyncio
async def test_compatible_rejected_thinking_option_allows_format_only_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", provider_name="openai_compatible")
    calls: list[dict[str, object]] = []

    async def request(**kwargs: object) -> SimpleNamespace:
        calls.append(kwargs)
        if "extra_body" in kwargs:
            raise LLMInvalidRequestError("Unsupported parameter: 'thinking'")
        if "response_format" in kwargs:
            return _length_exhausted_response()
        return _openai_response('{"score":0.71}')

    monkeypatch.setattr(provider, "_request_with_retry", request)
    for _ in range(2):
        response = await provider.complete(
            [{"role": "user", "content": "return json"}],
            json_mode=True,
            reasoning_effort="",
        )
        assert response.content == '{"score":0.71}'
    assert len(calls) == 4
    assert sum("extra_body" in call for call in calls) == 1
    assert all("response_format" not in call for call in calls[-2:])
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        LLMInvalidRequestError("Unknown parameter: 'tools'. Model: thinking"),
        LLMInvalidRequestError("HTTP 403: thinking not allowed for this account"),
        LLMRateLimitError("thinking not supported: daily limit"),
        LLMProviderError("thinking not supported: no route"),
    ],
)
async def test_compatible_thinking_probe_stops_on_unrelated_errors(
    monkeypatch: pytest.MonkeyPatch, error: LLMProviderError
) -> None:
    provider = OpenAIProvider(api_key="test-key", provider_name="openai_compatible")
    attempts = 0

    async def request(**kwargs: object) -> SimpleNamespace:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return _length_exhausted_response()
        raise error

    monkeypatch.setattr(provider, "_request_with_retry", request)
    with pytest.raises(LLMProviderError) as raised:
        await provider.complete(
            [{"role": "user", "content": "return json"}], json_mode=True, reasoning_effort=""
        )
    assert raised.value is error
    assert attempts == 2
    await provider.aclose()


def _length_exhausted_response() -> SimpleNamespace:
    return SimpleNamespace(
        model="reasoning-model",
        choices=[
            SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(
                    content="",
                    reasoning_content="reasoning exhausted the output budget",
                ),
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=8192,
            total_tokens=8202,
        ),
    )


@pytest.mark.asyncio
async def test_openai_compatible_retries_length_exhausted_reasoning_with_larger_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keyword-planner shape: configured effort, reasoning-only length truncation.

    The generic recovery for callers that keep the provider's configured
    ``reasoning_effort`` is a doubled output budget, not a thinking-disable
    retry (which only applies to explicit no-reasoning calls).
    """
    provider = OpenAIProvider(
        api_key="test-key",
        model="reasoning-model",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
        reasoning_effort="low",
    )
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) < 3:
            return _length_exhausted_response()
        return _openai_response('{"keywords":["并发控制"]}')

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "return json"}],
        json_mode=True,
        max_tokens=8192,
    )

    assert response.content == '{"keywords":["并发控制"]}'
    assert len(calls) == 3
    # Ladder: original ask → empty-content retry without response_format →
    # length retry with a doubled budget (routing params preserved).
    assert calls[0]["max_tokens"] == 8192
    assert "response_format" not in calls[1]
    assert calls[1]["max_tokens"] == 8192
    assert calls[2]["max_tokens"] == 16384
    assert calls[2]["reasoning_effort"] == "low"


@pytest.mark.parametrize("flavor", ["chat_completions", "responses"])
@pytest.mark.parametrize(
    ("first", "retry"),
    [
        ('{"keywords":["并发控制"]}  \n', False),
        ('[{"score":0,"reason":""}]', False),
        ('{"ok":false}', False),
        ('{"results":[{}]}', True),
        ('{"keywords":[]}', True),
        ("{}", True),
        ("[]", True),
        ('"scalar"', True),
        ('{"score":0.3,"score":0.6}', True),
        ('{"score":NaN}', True),
        ('{"score":1e999}', True),
        ('{"keywords":["词"]} {"more":', True),
        ('{"nested":{"score":0.9}', True),
    ],
)
@pytest.mark.asyncio
async def test_output_cap_reuses_only_a_complete_json_answer(
    monkeypatch: pytest.MonkeyPatch, flavor: str, first: str, retry: bool
) -> None:
    provider = OpenAIProvider(api_key="test-key", api_flavor=flavor)
    budgets: list[object] = []
    repaired = '{"keywords":["补发"]}'

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        budgets.append(kwargs.get("max_output_tokens", kwargs.get("max_tokens")))
        initial = len(budgets) == 1
        text = first if initial else repaired
        if flavor == "responses":
            return _responses_response(text, truncated=initial)
        response = _openai_response(text)
        response.choices[0].finish_reason = "max_tokens" if initial else "stop"
        return response

    monkeypatch.setattr(provider._client.responses, "create", fake_request)
    monkeypatch.setattr(provider._client.chat.completions, "create", fake_request)
    response = await provider.complete(
        [{"role": "user", "content": "return json"}], json_mode=True, max_tokens=512
    )
    assert budgets == ([512, 1024] if retry else [512])
    assert response.content.strip() == (repaired if retry else first.strip())


@pytest.mark.parametrize("flavor", ["chat_completions", "responses"])
@pytest.mark.parametrize(
    ("payload", "answer"),
    [
        ('```json\n{"score":0}\n```', '{"score":0}'),
        (' ```JSON\r\n[{"ok":false}]\r\n```\n', '[{"ok":false}]'),
        ('```\n{"reason":"include ``` as text"}\n```', '{"reason":"include ``` as text"}'),
        ('```json\n{"score":0.8}', None),
        ('```json\n{"score":0\n```', None),
        ('```json\n{"score":1,"score":0}\n```', None),
        ('```json\n{"scores":[]}\n```', None),
        ('```json\n{"score":0.1}\n```\n```json\n{"score":0.9}\n```', None),
        ('```python\n{"score":0}\n```', None),
        ('```json\n{"score":0}\n```\ncomment', None),
    ],
)
async def test_output_cap_accepts_one_complete_fenced_json_value(
    monkeypatch: pytest.MonkeyPatch, flavor: str, payload: str, answer: str | None
) -> None:
    provider = OpenAIProvider(api_key="test-key", api_flavor=flavor)
    replies: list[SimpleNamespace] = []
    repaired = '{"score":0.8}'

    async def request(**kwargs: object) -> SimpleNamespace:
        initial = not replies
        text = payload if initial else repaired
        if flavor == "responses":
            response = _responses_response(text, truncated=initial)
        else:
            response = _openai_response(text)
            response.choices[0].finish_reason = "length" if initial else "stop"
        replies.append(response)
        return response

    monkeypatch.setattr(provider._client.responses, "create", request)
    monkeypatch.setattr(provider._client.chat.completions, "create", request)
    response = await provider.complete(
        [{"role": "user", "content": "return json"}], json_mode=True, max_tokens=512
    )
    assert len(replies) == (2 if answer is None else 1)
    assert response.content == (answer or repaired)
    assert response.raw is replies[-1]
    assert response.usage and response.usage["total_tokens"] == 15


@pytest.mark.parametrize("flavor", ["chat_completions", "responses"])
@pytest.mark.parametrize(
    ("first_content", "reported"), [('{"items":[', True), ("", True), ("", False)]
)
@pytest.mark.asyncio
async def test_structured_retry_records_only_reported_receipts_separately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flavor: str, first_content: str, reported: bool
) -> None:
    from contextlib import closing

    from openbiliclaw.llm.base import LLMRegistry
    from openbiliclaw.llm.service import LLMService
    from openbiliclaw.llm.usage_recorder import UsageRecorder
    from openbiliclaw.storage.database import Database

    provider = OpenAIProvider(api_key="test-key", api_flavor=flavor)
    registry = LLMRegistry()
    registry.register(provider, default=True)
    count = 0

    async def request(**kwargs: object) -> SimpleNamespace:
        nonlocal count
        count += 1
        first = count == 1
        content = first_content if first else '{"items":[1]}'
        if flavor == "responses":
            response = _responses_response(content, truncated=first)
        else:
            response = _openai_response(content)
            response.choices[0].finish_reason = "length" if first else "stop"
        if first:
            response.model = "initial-model"
            response.usage = SimpleNamespace(
                prompt_tokens=103,
                completion_tokens=28,
                prompt_cache_hit_tokens=77,
                input_tokens=103,
                output_tokens=28,
                input_tokens_details=SimpleNamespace(cached_tokens=77),
                total_tokens=131,
            )
            if not reported:
                response.usage = None
        else:
            response.model = "final-model"
        return response

    monkeypatch.setattr(provider._client.responses, "create", request)
    monkeypatch.setattr(provider._client.chat.completions, "create", request)
    with closing(Database(tmp_path / "retry.db")) as db:
        db.initialize()
        service = LLMService(
            registry=registry, memory=object(), usage_recorder=UsageRecorder(sink=db)
        )
        response = await service.complete_structured_task(
            system_instruction="Return JSON",
            user_input="sample",
            caller="discovery.evaluate_batch",
            inject_core_memory=False,
        )
        assert response.content == '{"items":[1]}'
        assert response.usage and response.usage["total_tokens"] == 15
        assert count == 2
        rows = db.conn.execute(
            "SELECT caller, model, prompt_tokens, completion_tokens, cached_input_tokens, success "
            "FROM llm_usage ORDER BY id"
        )
        expected = [
            ("discovery.evaluate_batch", "initial-model", 103, 28, 77, 0),
            (
                "discovery.evaluate_batch",
                "final-model",
                10,
                5,
                4 if flavor == "responses" else 0,
                1,
            ),
        ]
        assert [tuple(row) for row in rows] == (expected if reported else expected[1:])
    await provider.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["chat_completions", "responses", "no_choices", "tools"])
async def test_unusable_provider_response_reports_counts_inside_the_service_call_only(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    from openbiliclaw.llm.base import LLMRegistry, LLMResponse
    from openbiliclaw.llm.service import LLMProviderExecutionError, LLMService

    records: list[tuple[str, int]] = []

    class Observer:
        def record_discarded(self, response: LLMResponse, *, caller: str) -> None:
            if response.usage and response.raw is None and not response.content:
                records.append((caller, response.usage["total_tokens"]))

    async def request(**kwargs: object) -> SimpleNamespace:
        if case == "responses":
            return _responses_response("")
        answer = _openai_response("")
        if case == "no_choices":
            answer.choices = []
        return answer

    provider = OpenAIProvider(
        api_key="test-key", api_flavor="responses" if case == "responses" else "chat_completions"
    )
    monkeypatch.setattr(provider._client.responses, "create", request)
    monkeypatch.setattr(provider._client.chat.completions, "create", request)
    registry = LLMRegistry()
    registry.register(provider, default=True)
    service = LLMService(registry=registry, memory=object(), usage_recorder=Observer())
    with pytest.raises(LLMProviderExecutionError):
        if case == "tools":
            await service.complete_with_native_tools(
                messages=[{"role": "user", "content": "hello"}],
                tools=[
                    {
                        "type": "function",
                        "function": {"name": "count", "parameters": {"type": "object"}},
                    }
                ],
                caller="test.empty",
            )
        else:
            await service.complete_with_core_memory(
                system_instruction="test",
                user_input="hello",
                caller="test.empty",
                inject_core_memory=False,
            )
    with pytest.raises(LLMResponseError):
        await provider.complete([{"role": "user", "content": "hello"}])
    assert records == [("test.empty", 15)]
    await provider.aclose()


@pytest.mark.asyncio
async def test_openai_provider_retries_length_truncated_json_with_larger_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON payload cut off mid-stream (finish_reason=length) is retried once
    with a doubled budget instead of being handed to the parser truncated."""
    provider = OpenAIProvider(
        api_key="test-key",
        provider_name="openai_compatible",
    )
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return SimpleNamespace(
                model="gpt-4o",
                choices=[
                    SimpleNamespace(
                        finish_reason="length",
                        message=SimpleNamespace(content='{"keywords":["并发'),
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=512, total_tokens=522),
            )
        return _openai_response('{"keywords":["并发控制"]}')

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "return json"}],
        json_mode=True,
        max_tokens=512,
    )

    assert response.content == '{"keywords":["并发控制"]}'
    assert len(calls) == 2
    assert calls[1]["max_tokens"] == 1024
    assert calls[1]["response_format"] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_openai_provider_raises_reasoning_error_when_length_retry_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When even the doubled budget comes back length-truncated and empty, the
    original reasoning-budget error (and downstream fallback) is unchanged."""
    provider = OpenAIProvider(
        api_key="test-key",
        provider_name="openai_compatible",
        reasoning_effort="low",
    )
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _length_exhausted_response()

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "return json"}],
            json_mode=True,
            max_tokens=8192,
        )

    message = str(exc_info.value)
    assert "returned reasoning but no final content" in message
    assert "finish_reason=length" in message
    assert len(calls) == 3
    assert calls[-1]["max_tokens"] == 16384


@pytest.mark.asyncio
async def test_openai_provider_skips_length_retry_when_budget_at_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At or above the retry cap a retry would resend the same request, so the
    call fails directly on the reasoning-only error."""
    provider = OpenAIProvider(
        api_key="test-key",
        provider_name="openai_compatible",
        reasoning_effort="low",
    )
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _length_exhausted_response()

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "hi"}],
            max_tokens=32768,
        )

    assert "returned reasoning but no final content" in str(exc_info.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_compatible_successful_empty_response_workaround_is_reused_per_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model="deepseek-v4-flash",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
    )
    calls: list[dict[str, object]] = []

    async def request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if (
            kwargs["model"] == "deepseek-v4-flash"
            and (
                "response_format" in kwargs
                or kwargs.get("extra_body") != {"thinking": {"type": "disabled"}}
            )
            and "reasoning_effort" not in kwargs
        ):
            response = _openai_response("")
            response.choices[0].message.reasoning_content = "budget spent reasoning"
            return response
        return _openai_response('{"ok":true}')

    monkeypatch.setattr(provider, "_request_with_retry", request)
    for _ in range(2):
        await provider.complete(
            [{"role": "user", "content": "return JSON"}], json_mode=True, reasoning_effort=""
        )
    assert len(calls) == 4, "only the first call may pay for the two compatibility retries"
    assert "response_format" not in calls[-1]
    assert calls[-1]["extra_body"] == {"thinking": {"type": "disabled"}}

    await provider.complete(
        [{"role": "user", "content": "return JSON"}],
        json_mode=True,
        reasoning_effort="",
        model="different-model",
    )
    assert "response_format" in calls[-1]
    assert "extra_body" not in calls[-1], "learned hints must not leak to another model"


@pytest.mark.asyncio
async def test_claude_provider_normalizes_response(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = ClaudeProvider(api_key="test-key")

    async def fake_create(**_: object) -> SimpleNamespace:
        return SimpleNamespace(
            model="claude-sonnet",
            content=[SimpleNamespace(text="hello"), SimpleNamespace(text=" world")],
            usage=SimpleNamespace(input_tokens=12, output_tokens=8),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    response = await provider.complete(
        [
            {"role": "system", "content": "You are helpful"},
            {"role": "user", "content": "hi"},
        ]
    )

    assert response.content == "hello world"
    assert response.provider == "claude"
    assert response.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 8,
        "total_tokens": 20,
    }


@pytest.mark.asyncio
async def test_claude_provider_accepts_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = ClaudeProvider(api_key="test-key", model="claude-default")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            model="claude-override",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="claude-override",
    )

    assert response.content == "ok"
    assert captured["model"] == "claude-override"
    assert provider._model == "claude-default"


@pytest.mark.asyncio
async def test_claude_supported_model_defaults_to_medium_and_channel_empty_maps_low(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = ClaudeProvider(api_key="test-key", model="claude-sonnet-4-6")
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "deep"}])
    await provider.complete(
        [{"role": "user", "content": "channel"}],
        reasoning_effort="",
    )

    assert calls[0]["output_config"] == {"effort": "medium"}
    assert calls[1]["output_config"] == {"effort": "low"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5.5"],
)
async def test_claude_5_5_models_omit_temperature(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
) -> None:
    """Issue #355: sending ``temperature`` to the 5.5 generation is a 400."""
    provider = ClaudeProvider(api_key="test-key", model=model)
    captured: dict[str, object] = {}

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            model=model,
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    await provider.complete([{"role": "user", "content": "hi"}], temperature=0.2)

    assert "temperature" not in captured


@pytest.mark.asyncio
async def test_claude_legacy_models_still_send_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fix must not silently drop temperature for older generations."""
    provider = ClaudeProvider(api_key="test-key", model="claude-sonnet-4-6")
    captured: dict[str, object] = {}

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    await provider.complete([{"role": "user", "content": "hi"}], temperature=0.2)

    assert captured["temperature"] == 0.2


@pytest.mark.asyncio
async def test_claude_rejected_temperature_is_retried_once_and_remembered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model missing from the capability table is learned after one 400."""
    from openbiliclaw.llm import claude_provider as claude_provider_mod

    monkeypatch.setattr(claude_provider_mod, "_SAMPLING_UNSUPPORTED_MODELS", set())
    provider = ClaudeProvider(api_key="test-key", model="claude-haiku-5-6")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if "temperature" in kwargs:
            raise RuntimeError(
                "Error code: 400 - {'type': 'error', 'error': {'type': "
                "'invalid_request_error', 'message': '`temperature` is deprecated "
                "for this model.'}}"
            )
        return SimpleNamespace(
            model="claude-haiku-5-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    await provider.complete([{"role": "user", "content": "hi"}], temperature=0.3)
    await provider.complete([{"role": "user", "content": "again"}])

    assert "temperature" in calls[0]
    assert "temperature" not in calls[1]
    assert len(calls) == 3, "second completion must skip the doomed first attempt"
    assert "temperature" not in calls[2]
    assert "claude-haiku-5-6" in claude_provider_mod._SAMPLING_UNSUPPORTED_MODELS


@pytest.mark.asyncio
async def test_claude_unrelated_400_is_not_retried_without_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the sampling-parameter rejection may drop temperature."""
    provider = ClaudeProvider(api_key="test-key", model="claude-sonnet-4-6")
    calls: list[dict[str, object]] = []

    class FakeBadRequestError(Exception):
        status_code = 400

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        raise FakeBadRequestError("Error code: 400 - max_tokens: too large for this model")

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    with pytest.raises(LLMInvalidRequestError):
        await provider.complete([{"role": "user", "content": "hi"}])

    # Not a sampling rejection: the request body is never rewritten, and the
    # 4xx is terminal so there is exactly one attempt.
    assert len(calls) == 1
    assert "temperature" in calls[0]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Error code: 400 - `temperature` is deprecated for this model.", True),
        ("Unsupported parameter: temperature", True),
        ("sampling params are not supported by claude-haiku-5-6", True),
        ("Error code: 400 - max_tokens: too large for this model", False),
        ("connection reset by peer", False),
    ],
)
def test_claude_sampling_rejection_detection(message: str, expected: bool) -> None:
    """Relays word the same 400 differently; only sampling wording may match."""
    assert ClaudeProvider._is_sampling_rejection(RuntimeError(message)) is expected


@pytest.mark.asyncio
async def test_claude_sampling_rejection_wins_over_terminal_4xx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The drop-and-retry must still fire now that 4xx is terminal.

    ``_create_message`` handles the sampling 400 before ``_map_error`` sees
    it, so the terminal classification applies to every *other* 4xx only.
    """
    from openbiliclaw.llm import claude_provider as claude_provider_mod

    monkeypatch.setattr(claude_provider_mod, "_SAMPLING_UNSUPPORTED_MODELS", set())
    provider = ClaudeProvider(api_key="test-key", model="claude-haiku-5-6")
    calls: list[dict[str, object]] = []

    class FakeBadRequestError(Exception):
        status_code = 400

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if "temperature" in kwargs:
            raise FakeBadRequestError(
                "Error code: 400 - `temperature` is deprecated for this model."
            )
        return SimpleNamespace(
            model="claude-haiku-5-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "ok"
    assert len(calls) == 2
    assert "temperature" in calls[0]
    assert "temperature" not in calls[1]


@pytest.mark.asyncio
async def test_claude_transient_retry_reuses_the_same_request_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retries must not rebuild the body by hand — that drift caused #355."""
    provider = ClaudeProvider(api_key="test-key", model="claude-sonnet-4-6")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            raise ConnectionError("connection reset")
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(provider._client.messages, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.claude_provider.asyncio.sleep", fake_sleep)

    await provider.complete([{"role": "user", "content": "hi"}], temperature=0.3)

    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert calls[1]["temperature"] == 0.3


@pytest.mark.asyncio
async def test_claude_provider_marks_system_with_ephemeral_cache_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v0.3.29+: ``system`` must reach Anthropic as a list of typed
    blocks with ``cache_control: {"type": "ephemeral"}`` so prompt cache
    fires (90% off on cached input). Plain string ``system="..."`` is
    NEVER cached by Anthropic, regardless of length.
    """
    provider = ClaudeProvider(api_key="test-key")

    captured_kwargs: dict[str, object] = {}

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        captured_kwargs.update(kwargs)
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    await provider.complete(
        [
            {"role": "system", "content": "static rules text"},
            {"role": "user", "content": "hi"},
        ]
    )

    system_param = captured_kwargs["system"]
    # Must be the list-of-blocks form, not a plain string
    assert isinstance(system_param, list), (
        f"system must be list for cache_control, got {type(system_param).__name__}"
    )
    assert len(system_param) == 1
    block = system_param[0]
    assert block["type"] == "text"
    assert block["text"] == "static rules text"
    # The actual cache marker
    assert block["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_claude_provider_extracts_cache_read_and_creation_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Anthropic reports cache hit/write tokens, normalize them
    under ``cached_input_tokens`` and ``cache_creation_input_tokens``."""
    provider = ClaudeProvider(api_key="test-key")

    async def fake_create(**_: object) -> SimpleNamespace:
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(
                input_tokens=2000,
                output_tokens=300,
                cache_read_input_tokens=1500,
                cache_creation_input_tokens=400,
            ),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.usage["cached_input_tokens"] == 1500
    assert response.usage["cache_creation_input_tokens"] == 400


@pytest.mark.asyncio
async def test_claude_provider_maps_provider_error(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = ClaudeProvider(api_key="test-key")

    async def fake_sleep(_: float) -> None:
        return None

    async def fake_create(**_: object) -> SimpleNamespace:
        raise RuntimeError("boom")

    monkeypatch.setattr(provider._client.messages, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.claude_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMProviderError):
        await provider.complete([{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_claude_provider_does_not_retry_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = ClaudeProvider(api_key="test-key")
    calls = {"count": 0}

    async def fake_sleep(_: float) -> None:
        pytest.fail("rate-limited requests should not sleep for provider retries")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise RuntimeError("rate limit exceeded")

    monkeypatch.setattr(provider._client.messages, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.claude_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMRateLimitError):
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [400, 404, 422])
async def test_claude_provider_does_not_retry_client_errors(
    monkeypatch: pytest.MonkeyPatch,
    status_code: int,
) -> None:
    """A 4xx means the request itself is wrong; resending it is pure noise."""
    provider = ClaudeProvider(api_key="test-key")
    calls = {"count": 0}

    class FakeClientError(Exception):
        def __init__(self, message: str, *, code: int) -> None:
            super().__init__(message)
            self.status_code = code

    async def fake_sleep(_: float) -> None:
        pytest.fail("4xx responses should not sleep for provider retries")

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise FakeClientError(
            f"Error code: {status_code} - invalid_request_error: bad parameter",
            code=status_code,
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.claude_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMInvalidRequestError) as excinfo:
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1
    assert f"HTTP {status_code}" in str(excinfo.value)


def test_claude_keeps_transient_client_statuses_retryable() -> None:
    """408/409 are 4xx but still transient; only body-level errors are terminal."""
    provider = ClaudeProvider(api_key="test-key")

    class FakeClientError(Exception):
        def __init__(self, message: str, *, code: int) -> None:
            super().__init__(message)
            self.status_code = code

    for status_code in (408, 409):
        mapped = provider._map_error(FakeClientError("try again", code=status_code))
        assert not isinstance(mapped, LLMInvalidRequestError)
        assert provider._is_retryable(mapped) is True


@pytest.mark.asyncio
async def test_claude_provider_still_retries_server_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = ClaudeProvider(api_key="test-key")
    calls = {"count": 0}

    class FakeServerError(Exception):
        status_code = 500

    async def fake_sleep(_: float) -> None:
        return None

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        if calls["count"] == 1:
            raise FakeServerError("Error code: 500 - overloaded")
        return SimpleNamespace(
            model="claude-sonnet-4-6",
            content=[SimpleNamespace(text="ok")],
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    monkeypatch.setattr(provider._client.messages, "create", fake_create)
    monkeypatch.setattr("openbiliclaw.llm.claude_provider.asyncio.sleep", fake_sleep)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "ok"
    assert calls["count"] == 2


def test_deepseek_provider_defaults() -> None:
    provider = DeepSeekProvider(api_key="test-key")
    assert provider.name == "deepseek"
    assert provider._reasoning_effort == "medium"
    assert str(provider._client.base_url).rstrip("/") == "https://api.deepseek.com"


@pytest.mark.asyncio
async def test_deepseek_provider_sends_medium_thinking_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete([{"role": "user", "content": "hi"}])

    assert captured["max_tokens"] == 16384
    assert captured["extra_body"] == {
        "thinking": {"type": "enabled"},
        "reasoning_effort": "high",
    }


def test_deepseek_provider_accepts_custom_base_url() -> None:
    provider = DeepSeekProvider(
        api_key="test-key",
        base_url="https://deepseek-relay.example.com/v1",
    )

    assert provider.base_url == "https://deepseek-relay.example.com/v1"
    assert str(provider._client.base_url).rstrip("/") == "https://deepseek-relay.example.com/v1"


@pytest.mark.asyncio
async def test_deepseek_health_check_disables_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key", reasoning_effort="max")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    assert await provider.health_check() is True
    assert captured["max_tokens"] == LLM_CONNECTIVITY_PROBE_MAX_TOKENS
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}}
    assert provider._reasoning_effort == "max"


@pytest.mark.asyncio
async def test_deepseek_provider_accepts_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key", model="deepseek-default")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("deepseek-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="deepseek-override",
        reasoning_effort="",
    )

    assert response.content == "deepseek-ok"
    assert captured["model"] == "deepseek-override"
    assert provider._model == "deepseek-default"


@pytest.mark.asyncio
async def test_deepseek_provider_sends_disabled_thinking_for_empty_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key", reasoning_effort="max")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("deepseek-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="",
    )

    assert response.content == "deepseek-ok"
    assert captured["extra_body"] == {"thinking": {"type": "disabled"}}
    assert provider._reasoning_effort == "max"


@pytest.mark.asyncio
async def test_deepseek_provider_retries_empty_response_once_without_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = DeepSeekProvider(api_key="test-key")
    calls = {"count": 0}

    async def fake_create(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        if calls["count"] == 1:
            return _openai_response("")
        return _openai_response("retry-ok")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "retry-ok"
    assert calls["count"] == 2


def test_openai_provider_disables_sdk_retries() -> None:
    provider = OpenAIProvider(api_key="test-key")

    assert provider._client.max_retries == 0


def test_openai_provider_logs_http_400_response_body(
    caplog: pytest.LogCaptureFixture,
) -> None:
    provider = OpenAIProvider(api_key="test-key", provider_name="openai_compatible")

    class BadRequestError(Exception):
        status_code = 400
        response = SimpleNamespace(
            text='{"error":{"message":"MiMo rejected request: invalid response_format"}}'
        )

    caplog.set_level("WARNING", logger="openbiliclaw.llm.openai_provider")

    mapped = provider._map_error(BadRequestError("Error code: 400"))

    assert "MiMo rejected request" in str(mapped)
    assert "MiMo rejected request" in caplog.text


def test_ollama_provider_defaults() -> None:
    provider = OllamaProvider(model="llama3")
    assert provider.name == "ollama"


def test_ollama_provider_requires_explicit_model() -> None:
    with pytest.raises(ValueError, match="explicitly configured"):
        OllamaProvider()


@pytest.mark.asyncio
async def test_ollama_provider_accepts_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OllamaProvider(model="llama3")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ollama-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="llama3.1",
    )

    assert response.content == "ollama-ok"
    assert captured["model"] == "llama3.1"
    assert provider._model == "llama3"


def test_ollama_provider_native_root_strips_v1_suffix() -> None:
    provider = OllamaProvider(model="qwen2.5:7b", base_url="http://localhost:11434/v1")
    assert provider._native_root() == "http://localhost:11434"
    # Trailing slash also handled
    provider2 = OllamaProvider(model="qwen2.5:7b", base_url="http://localhost:11434/v1/")
    assert provider2._native_root() == "http://localhost:11434"


@pytest.mark.asyncio
async def test_ollama_provider_embed_calls_native_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify embed() POSTs to /api/embeddings (Ollama's native route),
    sends {model, prompt}, and returns the embedding vector."""
    import httpx

    captured_url: list[str] = []
    captured_payload: list[dict[str, object]] = []

    class _FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            return

        def json(self) -> dict[str, object]:
            return {"embedding": [0.1, 0.2, 0.3, 0.4]}

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, json: dict[str, object]) -> _FakeResponse:
            captured_url.append(url)
            captured_payload.append(json)
            return _FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    provider = OllamaProvider(model="bge-m3", base_url="http://localhost:11434/v1")
    result = await provider.embed("hello world", model="bge-m3")

    assert captured_url == ["http://localhost:11434/api/embeddings"]
    assert captured_payload == [{"model": "bge-m3", "prompt": "hello world"}]
    assert result == [0.1, 0.2, 0.3, 0.4]


@pytest.mark.asyncio
async def test_ollama_provider_embed_returns_empty_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Ollama isn't reachable, embed() should return [] not raise."""
    import httpx

    class _FailingClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _FailingClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, *args: object, **kwargs: object) -> object:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)

    provider = OllamaProvider(model="bge-m3", base_url="http://localhost:11434/v1")
    result = await provider.embed("hello", model="bge-m3")
    assert result == []


class _FakeChatResponse:
    def __init__(self, body: dict[str, object]) -> None:
        self._body = body
        self.status_code = 200

    def raise_for_status(self) -> None:
        return

    def json(self) -> dict[str, object]:
        return self._body


def _install_fake_chat_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    body: dict[str, object],
    captured_url: list[str],
    captured_payload: list[dict[str, object]],
) -> None:
    import httpx

    class _FakeClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, json: dict[str, object]) -> _FakeChatResponse:
            captured_url.append(url)
            captured_payload.append(json)
            return _FakeChatResponse(body)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)


@pytest.mark.asyncio
async def test_ollama_provider_num_ctx_routes_chat_to_native_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With num_ctx>0, complete() must POST to native /api/chat with
    options.num_ctx so the context window actually applies (the /v1 shim
    silently ignores it), and map prompt_eval_count/eval_count to usage."""
    captured_url: list[str] = []
    captured_payload: list[dict[str, object]] = []
    _install_fake_chat_client(
        monkeypatch,
        body={
            "model": "qwen2.5:7b",
            "message": {"role": "assistant", "content": "好的"},
            "prompt_eval_count": 1234,
            "eval_count": 56,
        },
        captured_url=captured_url,
        captured_payload=captured_payload,
    )

    provider = OllamaProvider(
        model="qwen2.5:7b", base_url="http://localhost:11434/v1", num_ctx=8192
    )
    response = await provider.complete(
        [{"role": "user", "content": "hi"}], max_tokens=512, temperature=0.3
    )

    assert captured_url == ["http://localhost:11434/api/chat"]
    payload = captured_payload[0]
    assert payload["model"] == "qwen2.5:7b"
    assert payload["stream"] is False
    assert payload["options"] == {"temperature": 0.3, "num_ctx": 8192, "num_predict": 512}
    assert "format" not in payload  # json_mode defaults to False
    assert response.content == "好的"
    assert response.provider == "ollama"
    assert response.usage == {
        "prompt_tokens": 1234,
        "completion_tokens": 56,
        "total_tokens": 1290,
    }


@pytest.mark.asyncio
async def test_ollama_provider_native_json_mode_sets_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """json_mode on the native path maps to Ollama's format='json'."""
    captured_payload: list[dict[str, object]] = []
    _install_fake_chat_client(
        monkeypatch,
        body={"message": {"content": "[]"}, "prompt_eval_count": 1, "eval_count": 1},
        captured_url=[],
        captured_payload=captured_payload,
    )

    provider = OllamaProvider(
        model="qwen2.5:7b", base_url="http://localhost:11434/v1", num_ctx=4096
    )
    await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    assert captured_payload[0]["format"] == "json"


@pytest.mark.asyncio
async def test_ollama_provider_default_num_ctx_uses_openai_shim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """num_ctx=0 (default) keeps the OpenAI-compat /v1 path untouched —
    the native /api/chat client must never be constructed."""
    import httpx

    provider = OllamaProvider(model="llama3", base_url="http://localhost:11434/v1")
    assert provider._trust_env is False

    class _ExplodingClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("native /api/chat client built when num_ctx=0")

    monkeypatch.setattr(httpx, "AsyncClient", _ExplodingClient)

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        return _openai_response("shim-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete([{"role": "user", "content": "hi"}])
    assert response.content == "shim-ok"


@pytest.mark.asyncio
async def test_ollama_provider_native_retries_without_format_on_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty content under format=json triggers one unconstrained retry —
    parity with the OpenAI-shim empty-content recovery."""
    captured_payload: list[dict[str, object]] = []

    class _TwoShotClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        async def __aenter__(self) -> _TwoShotClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, json: dict[str, object]) -> _FakeChatResponse:
            captured_payload.append(dict(json))
            if len(captured_payload) == 1:
                return _FakeChatResponse({"message": {"content": "   "}})
            return _FakeChatResponse(
                {"message": {"content": "recovered"}, "prompt_eval_count": 5, "eval_count": 2}
            )

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _TwoShotClient)

    provider = OllamaProvider(
        model="qwen2.5:7b", base_url="http://localhost:11434/v1", num_ctx=4096
    )
    response = await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    assert len(captured_payload) == 2
    assert captured_payload[0]["format"] == "json"  # first attempt constrained
    assert "format" not in captured_payload[1]  # retry unconstrained
    assert response.content == "recovered"


@pytest.mark.asyncio
async def test_ollama_provider_native_reports_thinking_only_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OllamaProvider(
        model="qwen2.5:7b", base_url="http://localhost:11434/v1", num_ctx=4096
    )

    async def fake_post_chat(_: dict[str, object]) -> dict[str, object]:
        return {
            "model": "qwen3",
            "done_reason": "length",
            "message": {
                "content": "",
                "thinking": "reasoning tokens were returned",
            },
        }

    monkeypatch.setattr(provider, "_post_chat", fake_post_chat)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])

    message = str(exc_info.value)
    assert "returned reasoning but no final content" in message
    assert "finish_reason=length" in message


def test_openrouter_provider_defaults_and_headers() -> None:
    provider = OpenRouterProvider(
        api_key="test-key",
        model="openai/gpt-4o-mini",
        http_referer="https://example.com",
        x_title="OpenBiliClaw",
    )

    assert provider.name == "openrouter"
    assert provider.base_url == "https://openrouter.ai/api/v1"
    assert provider._extra_headers() == {
        "HTTP-Referer": "https://example.com",
        "X-Title": "OpenBiliClaw",
    }


@pytest.mark.asyncio
async def test_openrouter_provider_inherits_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenRouterProvider(api_key="test-key", model="openai/default")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("openrouter-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="anthropic/claude-sonnet-4.5",
    )

    assert response.content == "openrouter-ok"
    assert captured["model"] == "anthropic/claude-sonnet-4.5"
    assert captured["extra_body"] == {"reasoning": {"effort": "medium"}}
    assert provider._model == "openai/default"


@pytest.mark.asyncio
async def test_openrouter_channel_empty_omits_unsafe_disable_for_mandatory_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenRouterProvider(api_key="test-key", model="google/gemini-3.1-pro-preview")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="",
    )

    assert "extra_body" not in captured


def test_orcarouter_provider_defaults() -> None:
    provider = OrcaRouterProvider(api_key="test-key", model="openai/gpt-4o")

    assert provider.name == "orcarouter"
    assert provider.base_url == "https://api.orcarouter.ai/v1"
    # OrcaRouter does not use OpenRouter attribution headers.
    assert provider._extra_headers() == {}
    # OrcaRouter forwards reasoning args to the upstream route, which
    # rejects them on non-reasoning models (HTTP 400 against gpt-4o), so
    # the adapter never sends reasoning_effort or a provider-specific body.
    assert provider._extra_body(reasoning_effort="medium") == {}
    assert provider._openai_reasoning_effort("openai/gpt-4o", "high") is None


@pytest.mark.asyncio
async def test_orcarouter_provider_omits_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OrcaRouter never sends ``reasoning_effort`` or a nested ``reasoning``
    object: the gateway forwards both to the upstream model, which rejects
    them on non-reasoning routes (verified against ``openai/gpt-4o``)."""
    provider = OrcaRouterProvider(api_key="test-key", model="openai/gpt-4o")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("orcarouter-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="high",
    )

    assert response.content == "orcarouter-ok"
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured


@pytest.mark.asyncio
async def test_orcarouter_channel_empty_omits_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OrcaRouterProvider(api_key="test-key", model="openai/gpt-4o")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="",
    )

    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured


@pytest.mark.asyncio
async def test_orcarouter_provider_inherits_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OrcaRouterProvider(api_key="test-key", model="openai/gpt-4o")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("orcarouter-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="anthropic/claude-opus-4.8",
    )

    assert response.content == "orcarouter-ok"
    assert captured["model"] == "anthropic/claude-opus-4.8"
    assert provider._model == "openai/gpt-4o"


def test_requesty_provider_defaults() -> None:
    provider = RequestyProvider(api_key="test-key")

    assert provider.name == "requesty"
    assert provider.base_url == "https://router.requesty.ai/v1"
    assert provider._model
    assert provider.supports_embedding is False
    assert provider._extra_headers() == {}
    assert provider._extra_body(reasoning_effort="medium") == {}
    assert provider._openai_reasoning_effort("openai/gpt-4o-mini", "high") is None


def test_api_route_provider_defaults() -> None:
    provider = ApiRouteProvider(api_key="test-key")

    assert provider.name == "api_route"
    assert provider.base_url == "https://global.api-route.com/v1"
    assert provider._model == "gpt-5.5"
    assert provider.supports_embedding is False
    assert provider._openai_reasoning_effort("gpt-5.5", "high") is None


@pytest.mark.asyncio
async def test_api_route_provider_uses_per_call_model_without_reasoning_param(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = ApiRouteProvider(api_key="test-key")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("api-route-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)
    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="claude-sonnet-4-6",
        reasoning_effort="high",
    )

    assert response.content == "api-route-ok"
    assert captured["model"] == "claude-sonnet-4-6"
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured
    assert provider._model == "gpt-5.5"


def test_cheaperinference_provider_defaults() -> None:
    provider = CheaperInferenceProvider(api_key="ci_live_test")

    assert provider.name == "cheaperinference"
    assert provider.base_url == "https://api.cheaperinference.com/v1"
    assert provider._model == "gpt-5.4-mini"
    assert provider.supports_embedding is False
    assert provider._openai_reasoning_effort("gpt-5.4-mini", "high") is None


@pytest.mark.asyncio
async def test_cheaperinference_provider_uses_per_call_model_without_reasoning_param(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = CheaperInferenceProvider(api_key="ci_live_test")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("cheaperinference-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)
    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="claude-sonnet-5",
        reasoning_effort="high",
    )

    assert response.content == "cheaperinference-ok"
    assert captured["model"] == "claude-sonnet-5"
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured
    assert provider._model == "gpt-5.4-mini"


@pytest.mark.asyncio
async def test_cheaperinference_list_models_keeps_only_text_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = CheaperInferenceProvider(api_key="ci_live_test")

    async def fake_catalog() -> SimpleNamespace:
        return SimpleNamespace(
            data=[
                SimpleNamespace(id="gpt-5.4-mini", type="text"),
                SimpleNamespace(id="claude-sonnet-5", type="text"),
                SimpleNamespace(id="image-model", type="image"),
                SimpleNamespace(id="video-model", type="video"),
                SimpleNamespace(id="untyped-model"),
                SimpleNamespace(id="", type="text"),
            ]
        )

    monkeypatch.setattr(provider, "_create_model_list", fake_catalog)

    assert await provider.list_models() == ["claude-sonnet-5", "gpt-5.4-mini", "untyped-model"]


def test_opencode_go_provider_defaults_and_session_header() -> None:
    provider = OpenCodeGoProvider(api_key="sk-test")

    assert provider.name == "opencode_go"
    assert provider.base_url == "https://opencode.ai/inference/go/openai/v1"
    assert provider._model == "kimi-k3"
    assert provider.supports_embedding is False
    headers = provider._extra_headers()
    # Go asks clients to identify themselves instead of sending the SDK default.
    assert headers["User-Agent"].startswith("OpenBiliClaw/")
    assert headers["x-opencode-session"] == provider.session_id
    assert len(provider.session_id) == 32
    assert provider._openai_reasoning_effort("kimi-k3", "high") is None


def test_opencode_go_session_id_is_stable_per_endpoint_and_model() -> None:
    first = OpenCodeGoProvider(api_key="sk-test", model="kimi-k3")
    second = OpenCodeGoProvider(api_key="sk-test", model="kimi-k3")
    other_model = OpenCodeGoProvider(api_key="sk-test", model="glm-5.4")
    other_base = OpenCodeGoProvider(
        api_key="sk-test",
        model="kimi-k3",
        base_url="https://relay.example.com/v1",
    )
    explicit = OpenCodeGoProvider(api_key="sk-test", session_id="conversation-1")

    # Deterministic across instances / restarts so upstream prompt cache and
    # routing keep the same conversation identity.
    assert first.session_id == second.session_id
    assert first.session_id != other_model.session_id
    assert first.session_id != other_base.session_id
    assert explicit._extra_headers()["x-opencode-session"] == "conversation-1"


@pytest.mark.asyncio
async def test_opencode_go_complete_sends_session_and_user_agent_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenCodeGoProvider(api_key="sk-test")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("opencode-go-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)
    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "opencode-go-ok"
    assert captured["extra_headers"] == provider._extra_headers()
    # Reasoning params are not forwarded: Go routes both reasoning and
    # non-reasoning models behind one endpoint.
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured


@pytest.mark.asyncio
async def test_opencode_go_model_discovery_points_at_console() -> None:
    provider = OpenCodeGoProvider(api_key="sk-test")

    with pytest.raises(NotImplementedError, match="console/go"):
        await provider.list_models()


def test_requesty_provider_accepts_regional_base_url() -> None:
    provider = RequestyProvider(
        api_key="test-key",
        model="openai/gpt-4o-mini",
        base_url="https://router.eu.requesty.ai/v1",
    )

    assert provider.base_url == "https://router.eu.requesty.ai/v1"


@pytest.mark.asyncio
async def test_requesty_provider_omits_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = RequestyProvider(api_key="test-key", model="openai/gpt-4o-mini")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("requesty-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="high",
    )

    assert response.content == "requesty-ok"
    assert "reasoning_effort" not in captured
    assert "extra_body" not in captured


@pytest.mark.asyncio
async def test_requesty_provider_inherits_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = RequestyProvider(api_key="test-key", model="openai/gpt-4o-mini")
    captured: dict[str, object] = {}

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _openai_response("requesty-ok")

    monkeypatch.setattr(provider, "_request_with_retry", fake_request)

    await provider.complete(
        [{"role": "user", "content": "hi"}],
        model="anthropic/claude-sonnet-4-5",
    )

    assert captured["model"] == "anthropic/claude-sonnet-4-5"
    assert provider._model == "openai/gpt-4o-mini"


@pytest.mark.asyncio
async def test_requesty_list_models_puts_managed_policies_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = RequestyProvider(api_key="test-key")

    async def fake_managed() -> object:
        return {
            "data": [
                {"id": "smart-task", "api": "chat"},
                {"id": "embed-policy", "api": "embedding"},
                {"id": "openai/gpt-4o-mini"},
                {"id": ""},
            ]
        }

    async def fake_catalog() -> SimpleNamespace:
        return SimpleNamespace(
            data=[SimpleNamespace(id="openai/gpt-4o-mini"), SimpleNamespace(id="google/x")]
        )

    monkeypatch.setattr(provider, "_create_managed_model_list", fake_managed)
    monkeypatch.setattr(provider, "_create_model_list", fake_catalog)

    models = await provider.list_models()

    assert models[:2] == ["openai/gpt-4o-mini", "smart-task"]
    assert "embed-policy" not in models
    assert "google/x" in models
    assert len(models) == len(set(models))


@pytest.mark.asyncio
async def test_requesty_list_models_falls_back_when_managed_listing_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = RequestyProvider(api_key="test-key")
    monkeypatch.setattr(provider, "_BASE_RETRY_DELAY", 0)

    async def failing_managed() -> object:
        raise RuntimeError("managed listing unavailable")

    async def fake_catalog() -> SimpleNamespace:
        return SimpleNamespace(data=[SimpleNamespace(id="openai/gpt-4o-mini")])

    monkeypatch.setattr(provider, "_create_managed_model_list", failing_managed)
    monkeypatch.setattr(provider, "_create_model_list", fake_catalog)

    assert await provider.list_models() == ["openai/gpt-4o-mini"]


@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
def test_gemini_provider_defaults() -> None:
    provider = GeminiProvider(api_key="test-key")
    assert provider.name == "gemini"


def test_cli_import_survives_broken_gemini_sdk_native_deps(tmp_path: Path) -> None:
    """Issue #80: google-genai installed but raising plain ImportError at load
    time (e.g. cryptography's native wheel failing to dlopen on Termux/Android)
    must degrade the Gemini provider instead of crashing CLI startup."""
    fake_google = tmp_path / "google"
    fake_genai = fake_google / "genai"
    fake_genai.mkdir(parents=True)
    (fake_google / "__init__.py").write_text("", encoding="utf-8")
    (fake_genai / "__init__.py").write_text(
        "raise ImportError('dlopen failed: cannot locate symbol \"PyExc_Warning\"')\n",
        encoding="utf-8",
    )

    env = dict(os.environ)
    env["PYTHONPATH"] = f"{tmp_path}{os.pathsep}{env.get('PYTHONPATH', '')}"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import openbiliclaw.cli; "
            "from openbiliclaw.llm.gemini_provider import gemini_sdk_available; "
            "assert not gemini_sdk_available(); "
            "print('degraded-ok')",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    assert "degraded-ok" in result.stdout


def test_gemini_missing_sdk_error_includes_import_failure_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.llm.gemini_provider as gemini_provider_mod

    monkeypatch.setattr(gemini_provider_mod, "genai", None)
    monkeypatch.setattr(gemini_provider_mod, "types", None)
    monkeypatch.setattr(
        gemini_provider_mod,
        "_SDK_IMPORT_ERROR",
        'dlopen failed: cannot locate symbol "PyExc_Warning"',
    )

    # Use the class off the just-patched module object, NOT the top-level
    # `GeminiProvider` binding: test_gemini_optional_import does a delete+reimport
    # of this module, which can leave the top-level binding pointing at a
    # different module object than sys.modules — then __init__ would read a
    # DIFFERENT module's (unpatched) genai/types and spuriously not raise when
    # the whole suite runs (green in isolation, red in CI).
    with pytest.raises(LLMProviderError, match="PyExc_Warning"):
        gemini_provider_mod.GeminiProvider(api_key="test-key")


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
async def test_gemini_provider_normalizes_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = GeminiProvider(api_key="test-key")
    captured: dict[str, object] = {}

    async def fake_generate_content(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            text="hello from gemini",
            model_version="gemini-2.5-flash",
            usage_metadata=SimpleNamespace(
                prompt_token_count=12,
                candidates_token_count=8,
                total_token_count=20,
            ),
        )

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)

    response = await provider.complete(
        [
            {"role": "system", "content": "You are helpful."},
            {"role": "user", "content": "hi"},
        ],
        json_mode=True,
    )

    assert response.content == "hello from gemini"
    assert response.provider == "gemini"
    assert response.model == "gemini-2.5-flash"
    assert response.usage == {
        "prompt_tokens": 12,
        "completion_tokens": 8,
        "total_tokens": 20,
    }
    assert captured["model"] == "gemini-2.5-flash"
    assert "[SYSTEM]" in str(captured["contents"])
    assert "[USER]" in str(captured["contents"])
    config = captured["config"]
    assert config.response_mime_type == "application/json"  # type: ignore[attr-defined]
    assert config.thinking_config is not None  # type: ignore[attr-defined]
    assert config.thinking_config.thinking_budget == 2048  # type: ignore[attr-defined]
    assert config.automatic_function_calling is not None  # type: ignore[attr-defined]
    assert config.automatic_function_calling.disable is True  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
async def test_gemini_provider_accepts_per_call_model_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = GeminiProvider(api_key="test-key", model="gemini-2.5-flash")
    captured: dict[str, object] = {}

    async def fake_generate_content(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            text='{"ok": true}',
            model_version="gemini-3.1-pro-preview",
            usage_metadata=None,
        )

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)

    response = await provider.complete(
        [{"role": "user", "content": "hi"}],
        json_mode=True,
        model="gemini-3.1-pro-preview",
    )

    assert response.content == '{"ok": true}'
    assert captured["model"] == "gemini-3.1-pro-preview"
    assert provider._model == "gemini-2.5-flash"
    config = captured["config"]
    assert config.thinking_config is not None  # type: ignore[attr-defined]
    assert config.thinking_config.thinking_level.value == "MEDIUM"  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
@pytest.mark.parametrize(
    ("model", "field_name", "expected"),
    [
        ("gemini-3.1-pro-preview", "thinking_level", "MEDIUM"),
        ("gemini-2.5-pro", "thinking_budget", 2048),
    ],
)
async def test_gemini_reasoning_model_uses_medium_without_invalid_zero_budget(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    field_name: str,
    expected: object,
) -> None:
    # Regression: Gemini 3.x and 2.5-pro reject thinking_budget=0.  Their
    # medium mapping must use thinking_level or a valid positive budget.
    provider = GeminiProvider(api_key="test-key", model=model)
    captured: dict[str, object] = {}

    async def fake_generate_content(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            text='{"ok": true}',
            model_version=model,
            usage_metadata=None,
        )

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)

    await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    config = captured["config"]
    assert config.response_mime_type == "application/json"  # type: ignore[attr-defined]
    assert config.thinking_config is not None  # type: ignore[attr-defined]
    actual = getattr(config.thinking_config, field_name)  # type: ignore[attr-defined]
    if hasattr(actual, "value"):
        actual = actual.value
    assert actual == expected


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
async def test_gemini_25_flash_defaults_to_medium_budget_in_json_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The portable medium default maps to half of the 4096 output window.
    provider = GeminiProvider(api_key="test-key", model="gemini-2.5-flash")
    captured: dict[str, object] = {}

    async def fake_generate_content(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            text='{"ok": true}',
            model_version="gemini-2.5-flash",
            usage_metadata=None,
        )

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)

    await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    config = captured["config"]
    assert config.thinking_config is not None  # type: ignore[attr-defined]
    assert config.thinking_config.thinking_budget == 2048  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
@pytest.mark.parametrize(
    ("model", "field_name", "expected"),
    [
        ("gemini-2.5-flash", "thinking_budget", 0),
        ("gemini-2.5-pro", "thinking_budget", 128),
        ("gemini-3.1-pro-preview", "thinking_level", "LOW"),
        ("gemini-3-flash-preview", "thinking_level", "MINIMAL"),
    ],
)
async def test_gemini_channel_empty_uses_lowest_supported_thinking(
    monkeypatch: pytest.MonkeyPatch,
    model: str,
    field_name: str,
    expected: object,
) -> None:
    provider = GeminiProvider(api_key="test-key", model=model)
    captured: dict[str, object] = {}

    async def fake_generate_content(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(text="ok", model_version=model, usage_metadata=None)

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)

    await provider.complete(
        [{"role": "user", "content": "hi"}],
        reasoning_effort="",
    )

    config = captured["config"]
    actual = getattr(config.thinking_config, field_name)  # type: ignore[attr-defined]
    if hasattr(actual, "value"):
        actual = actual.value
    assert actual == expected


@pytest.mark.asyncio
@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai is not installed")
async def test_gemini_provider_does_not_retry_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = GeminiProvider(api_key="test-key")
    calls = {"count": 0}

    class RateLimitError(Exception):
        status_code = 429

    async def fake_sleep(_: float) -> None:
        pytest.fail("rate-limited requests should not sleep for provider retries")

    async def fake_generate_content(**_: object) -> SimpleNamespace:
        calls["count"] += 1
        raise RateLimitError("too many requests")

    monkeypatch.setattr(provider._client.aio.models, "generate_content", fake_generate_content)
    monkeypatch.setattr("openbiliclaw.llm.gemini_provider.asyncio.sleep", fake_sleep)

    with pytest.raises(LLMRateLimitError):
        await provider.complete([{"role": "user", "content": "hi"}])

    assert calls["count"] == 1


@pytest.mark.asyncio
async def test_health_check_returns_true_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_complete(*_: object, **__: object):  # type: ignore[no-untyped-def]
        return SimpleNamespace(content="ok")

    monkeypatch.setattr(provider, "complete", fake_complete)

    assert await provider.health_check() is True


@pytest.mark.asyncio
async def test_health_check_uses_connectivity_probe_token_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")
    captured: dict[str, object] = {}

    async def fake_complete(
        messages: list[dict[str, str]],
        **kwargs: object,
    ) -> SimpleNamespace:
        assert messages == [{"role": "user", "content": "hi"}]
        captured.update(kwargs)
        return SimpleNamespace(content="ok")

    monkeypatch.setattr(provider, "complete", fake_complete)

    assert await provider.health_check() is True
    assert captured["max_tokens"] == LLM_CONNECTIVITY_PROBE_MAX_TOKENS
    assert captured["reasoning_effort"] == ""


@pytest.mark.asyncio
async def test_health_check_returns_false_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_complete(*_: object, **__: object):  # type: ignore[no-untyped-def]
        raise LLMProviderError("down")

    monkeypatch.setattr(provider, "complete", fake_complete)

    assert await provider.health_check() is False


# --- issue #72: third-party gateway adaptation ---


def test_claude_provider_accepts_custom_base_url() -> None:
    provider = ClaudeProvider(api_key="sk-test", base_url="https://relay.example.com/api")
    # The Anthropic SDK normalizes the URL with a trailing slash.
    assert str(provider._client.base_url).rstrip("/") == "https://relay.example.com/api"


def test_claude_provider_defaults_to_official_base_url() -> None:
    provider = ClaudeProvider(api_key="sk-test")
    assert "api.anthropic.com" in str(provider._client.base_url)


def _responses_response(
    text: str = "ok",
    *,
    with_output_text: bool = True,
    truncated: bool = False,
    with_reasoning: bool = False,
) -> SimpleNamespace:
    output: list[SimpleNamespace] = []
    if with_reasoning:
        # Reasoning models emit a reasoning-phase item before the message.
        output.append(SimpleNamespace(type="reasoning", summary=[]))
    output.append(
        SimpleNamespace(
            type="message",
            content=[SimpleNamespace(type="output_text", text=text)],
        )
    )
    response = SimpleNamespace(
        model="gpt-5-mini",
        output=output,
        usage=SimpleNamespace(
            input_tokens=10,
            output_tokens=5,
            total_tokens=15,
            input_tokens_details=SimpleNamespace(cached_tokens=4),
        ),
    )
    if with_output_text:
        response.output_text = text
    if truncated:
        # How the Responses API reports output-token truncation on the wire.
        response.status = "incomplete"
        response.incomplete_details = SimpleNamespace(reason="max_output_tokens")
    return response


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_maps_params_and_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model="gpt-5-mini",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
        api_flavor="responses",
    )
    captured: dict[str, object] = {}

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _responses_response('{"ok": true}')

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete(
        [
            {"role": "system", "content": "be terse"},
            {"role": "user", "content": "hi"},
        ],
        max_tokens=512,
        json_mode=True,
    )

    assert captured["instructions"] == "be terse"
    assert captured["input"] == [
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "Return valid json."},
    ]
    assert captured["max_output_tokens"] == 512
    assert captured["text"] == {"format": {"type": "json_object"}}
    assert captured["store"] is False
    assert "messages" not in captured and "max_tokens" not in captured
    assert response.content == '{"ok": true}'
    assert response.provider == "openai_compatible"
    assert response.usage == {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "cached_input_tokens": 4,
    }


@pytest.mark.asyncio
async def test_official_openai_responses_flavor_sends_medium_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(
        api_key="test-key",
        model="gpt-5.5",
        api_flavor="responses",
    )
    captured: dict[str, object] = {}

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return _responses_response("ok")

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    await provider.complete([{"role": "user", "content": "hi"}])

    assert captured["reasoning"] == {"effort": "medium"}


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_walks_output_without_output_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")

    async def fake_create(**_: object) -> SimpleNamespace:
        return _responses_response("fallback-text", with_output_text=False)

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "fallback-text"


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_drops_rejected_temperature(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", model="gpt-5.4", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if "temperature" in kwargs:
            raise LLMProviderError(
                "openai request failed: HTTP 400: Unsupported parameter: 'temperature'"
            )
        return _responses_response("ok")

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "ok"
    # The rejection first exhausts the generic retry loop (mapped
    # LLMProviderError is retryable), then the flavor-level fallback
    # re-sends without temperature — so only the final call drops it.
    assert "temperature" in calls[0]
    assert "temperature" not in calls[-1]
    assert len(calls) >= 2


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_retries_without_format_on_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if "text" in kwargs:
            return _responses_response("")
        return _responses_response('{"ok": true}')

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete([{"role": "user", "content": "hi"}], json_mode=True)

    assert response.content == '{"ok": true}'
    assert "text" in calls[0]
    assert "text" not in calls[1]


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_retries_incomplete_json_with_larger_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A JSON payload cut off mid-stream (status=incomplete with
    incomplete_details.reason=max_output_tokens) is retried once with a
    doubled ``max_output_tokens`` instead of being handed to the parser
    truncated."""
    provider = OpenAIProvider(
        api_key="test-key",
        model="gpt-5-mini",
        base_url="https://relay.example.com/v1",
        provider_name="openai_compatible",
        api_flavor="responses",
        reasoning_effort="low",
    )
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) == 1:
            return _responses_response('{"keywords":["并发', truncated=True)
        return _responses_response('{"keywords":["并发控制"]}')

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete(
        [{"role": "user", "content": "return json"}],
        json_mode=True,
        max_tokens=512,
    )

    assert response.content == '{"keywords":["并发控制"]}'
    assert len(calls) == 2
    assert calls[0]["max_output_tokens"] == 512
    assert calls[1]["max_output_tokens"] == 1024
    # The retry keeps every other request parameter intact.
    assert calls[1]["text"] == {"format": {"type": "json_object"}}
    assert calls[1]["reasoning"] == {"effort": "low"}


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_retries_empty_incomplete_with_larger_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty content that stays ``incomplete/max_output_tokens`` after the
    no-format retry gets one doubled-budget retry — the reasoning model spent
    the whole output budget on thinking."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        if len(calls) < 3:
            return _responses_response("", truncated=True)
        return _responses_response('{"ok": true}')

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    response = await provider.complete(
        [{"role": "user", "content": "return json"}],
        json_mode=True,
        max_tokens=512,
    )

    assert response.content == '{"ok": true}'
    assert len(calls) == 3
    # Ladder: original ask → empty-content retry without text.format →
    # truncation retry with a doubled budget.
    assert "text" not in calls[1]
    assert calls[1]["max_output_tokens"] == 512
    assert calls[2]["max_output_tokens"] == 1024


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_raises_empty_error_when_retry_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When even the doubled budget comes back incomplete and empty, the
    original empty-content error (and downstream fallback) is unchanged."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _responses_response("", truncated=True)

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "hi"}],
            max_tokens=512,
        )

    assert "returned empty content" in str(exc_info.value)
    assert len(calls) == 2
    assert calls[-1]["max_output_tokens"] == 1024


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_skips_length_retry_when_budget_at_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At or above the retry cap a retry would resend the same request, so the
    call fails directly on the empty-content error."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _responses_response("", truncated=True)

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "hi"}],
            max_tokens=32768,
        )

    assert "returned empty content" in str(exc_info.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_reports_reasoning_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reasoning-phase output + truncation + no final message raises the same
    marker pair as the chat path, so ``is_reasoning_budget_exhausted()`` (and
    the evaluation batch-halving self-heal) recognizes it. The doubled-budget
    retry fires BEFORE the error is raised."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")
    calls: list[dict[str, object]] = []

    async def fake_create(**kwargs: object) -> SimpleNamespace:
        calls.append(dict(kwargs))
        return _responses_response("", truncated=True, with_reasoning=True)

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete(
            [{"role": "user", "content": "hi"}],
            max_tokens=512,
        )

    message = str(exc_info.value)
    assert "returned reasoning but no final content" in message
    assert "finish_reason=length" in message
    assert is_reasoning_budget_exhausted(exc_info.value)
    assert len(calls) == 2
    assert calls[-1]["max_output_tokens"] == 1024


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_plain_empty_error_without_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Truncated and empty but without any reasoning-phase output stays the
    plain empty-content error and is not mistaken for reasoning-budget
    exhaustion."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")

    async def fake_create(**_: object) -> SimpleNamespace:
        return _responses_response("", truncated=True)

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])

    assert "returned empty content" in str(exc_info.value)
    assert not is_reasoning_budget_exhausted(exc_info.value)


@pytest.mark.asyncio
async def test_openai_provider_responses_flavor_reasoning_without_truncation_not_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reasoning-phase output with a non-truncated terminal status mirrors the
    chat path's finish_reason!=length case: the message names the reasoning
    phase but does NOT carry the length marker the classifier requires."""
    provider = OpenAIProvider(api_key="test-key", api_flavor="responses")

    async def fake_create(**_: object) -> SimpleNamespace:
        response = _responses_response("", with_reasoning=True)
        response.status = "completed"
        return response

    monkeypatch.setattr(provider._client.responses, "create", fake_create)

    with pytest.raises(LLMResponseError) as exc_info:
        await provider.complete([{"role": "user", "content": "hi"}])

    message = str(exc_info.value)
    assert "returned reasoning but no final content" in message
    assert "finish_reason=completed" in message
    assert not is_reasoning_budget_exhausted(exc_info.value)


@pytest.mark.asyncio
async def test_openai_provider_default_flavor_still_uses_chat_completions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OpenAIProvider(api_key="test-key")

    async def fake_chat_create(**_: object) -> SimpleNamespace:
        return _openai_response("chat-path")

    async def fail_responses_create(**_: object) -> SimpleNamespace:
        raise AssertionError("default flavor must not call /v1/responses")

    monkeypatch.setattr(provider._client.chat.completions, "create", fake_chat_create)
    monkeypatch.setattr(provider._client.responses, "create", fail_responses_create)

    response = await provider.complete([{"role": "user", "content": "hi"}])

    assert response.content == "chat-path"


# ── [network] routing policy → overseas SDK client wiring ───────────────────


def test_openai_provider_injects_proxy_into_http_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import openai_provider as mod

    sdk_kwargs: dict[str, object] = {}
    httpx_kwargs: dict[str, object] = {}
    sentinel = object()

    monkeypatch.setattr(mod, "AsyncOpenAI", lambda **kw: sdk_kwargs.update(kw))

    def _fake_client(**kw: object) -> object:
        httpx_kwargs.update(kw)
        return sentinel

    monkeypatch.setattr(mod.httpx, "AsyncClient", _fake_client)

    provider = OpenAIProvider(api_key="k", proxy="socks5://127.0.0.1:1080")

    assert provider._proxy == "socks5://127.0.0.1:1080"
    assert httpx_kwargs.get("proxy") == "socks5://127.0.0.1:1080"
    assert httpx_kwargs.get("trust_env") is False
    assert sdk_kwargs.get("http_client") is sentinel


def test_openai_provider_empty_proxy_is_zero_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import openai_provider as mod

    sdk_kwargs: dict[str, object] = {}
    httpx_called = False

    monkeypatch.setattr(mod, "AsyncOpenAI", lambda **kw: sdk_kwargs.update(kw))

    def _fake_client(**kw: object) -> object:
        nonlocal httpx_called
        httpx_called = True
        return object()

    monkeypatch.setattr(mod.httpx, "AsyncClient", _fake_client)

    OpenAIProvider(api_key="k", proxy="")

    assert httpx_called is False
    assert "http_client" not in sdk_kwargs


def test_openai_provider_direct_mode_disables_environment_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import openai_provider as mod

    httpx_kwargs: dict[str, object] = {}
    monkeypatch.setattr(mod, "AsyncOpenAI", lambda **_kw: None)
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda **kw: httpx_kwargs.update(kw))

    OpenAIProvider(api_key="k", trust_env=False)

    assert httpx_kwargs["trust_env"] is False
    assert "proxy" not in httpx_kwargs


def test_claude_provider_injects_proxy_into_http_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import claude_provider as mod

    sdk_kwargs: dict[str, object] = {}
    httpx_kwargs: dict[str, object] = {}
    sentinel = object()

    monkeypatch.setattr(mod, "AsyncAnthropic", lambda **kw: sdk_kwargs.update(kw))
    monkeypatch.setattr(mod.httpx, "AsyncClient", lambda **kw: httpx_kwargs.update(kw) or sentinel)

    provider = ClaudeProvider(api_key="k", proxy="http://127.0.0.1:7890")

    assert provider._proxy == "http://127.0.0.1:7890"
    assert httpx_kwargs.get("proxy") == "http://127.0.0.1:7890"
    assert httpx_kwargs.get("trust_env") is False
    assert sdk_kwargs.get("http_client") is sentinel


def test_claude_provider_empty_proxy_is_zero_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import claude_provider as mod

    sdk_kwargs: dict[str, object] = {}
    monkeypatch.setattr(mod, "AsyncAnthropic", lambda **kw: sdk_kwargs.update(kw))

    ClaudeProvider(api_key="k", proxy="")

    assert "http_client" not in sdk_kwargs


@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai not installed")
def test_gemini_provider_injects_proxy_into_http_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import gemini_provider as mod

    sdk_kwargs: dict[str, object] = {}
    monkeypatch.setattr(mod.genai, "Client", lambda **kw: sdk_kwargs.update(kw))

    provider = GeminiProvider(api_key="k", proxy="socks5://127.0.0.1:1080")

    http_options = sdk_kwargs.get("http_options")
    assert isinstance(http_options, dict)
    expected = {"proxy": "socks5://127.0.0.1:1080", "trust_env": False}
    assert http_options.get("client_args") == expected
    assert http_options.get("async_client_args") == expected
    assert provider._proxy == "socks5://127.0.0.1:1080"


@pytest.mark.skipif(not gemini_sdk_available(), reason="google-genai not installed")
def test_gemini_provider_empty_proxy_is_zero_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw.llm import gemini_provider as mod

    sdk_kwargs: dict[str, object] = {}
    monkeypatch.setattr(mod.genai, "Client", lambda **kw: sdk_kwargs.update(kw))

    GeminiProvider(api_key="k", proxy="")

    http_options = sdk_kwargs.get("http_options")
    assert isinstance(http_options, dict)
    assert "client_args" not in http_options
    assert "async_client_args" not in http_options


@pytest.mark.asyncio
async def test_openai_chat_retries_when_temperature_must_be_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SenseNova's Kimi route requires temperature=1; retry instead of 400."""
    provider = object.__new__(OpenAIProvider)
    provider._provider_name = "openai_compatible"
    calls: list[dict[str, object]] = []

    async def fake_request(**kwargs: object) -> SimpleNamespace:
        if not calls:
            calls.append(dict(kwargs))
            raise LLMProviderError(
                "openai_compatible request failed: HTTP 400: "
                "field Temperature invalid, only 1 is allowed for this model"
            )
        calls.append(dict(kwargs))
        return _openai_response("ok")

    provider._request_with_retry = fake_request  # type: ignore[method-assign]

    response = await provider._chat_request_with_temperature_compat(
        model="kimi-k3",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0,
        max_tokens=16,
    )

    assert response.choices[0].message.content == "ok"
    assert calls[0]["temperature"] == 0
    assert calls[1]["temperature"] == 1
