"""Ollama LLM provider via OpenAI-compatible API."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .base import (
    LLMInvalidRequestError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
    LLMTimeoutError,
)
from .ollama_embedding_runtime import embedding_vector, post_embedding
from .openai_provider import OpenAIProvider

logger = logging.getLogger(__name__)


class OllamaProvider(OpenAIProvider):
    """Ollama provider using the local OpenAI-compatible endpoint.

    Inherits chat-completions support from OpenAIProvider via Ollama's
    ``/v1/chat/completions`` shim. Adds an ``embed()`` method that hits
    Ollama's *native* ``/api/embeddings`` endpoint — that route is more
    direct than the OpenAI-compat embedding shim and is the canonical
    integration point recommended by the Ollama docs.
    """

    # v0.3.54+: Ollama-specific extended retry. Production logs (2026-05-05)
    # showed 9× 502 Bad Gateway in the daemon's first 90s while Ollama was
    # loading bge-m3 from disk. The base OpenAIProvider retry (3 × 0.25s
    # linear = 1.25s total) was way too short — by the time the model
    # finished loading, the request had long failed. These constants give
    # ~30s total wait via exponential backoff, which absorbs cold-load
    # without delaying the steady-state path (where retries don't fire).
    # Single retry layer owned by OllamaProvider.complete() (up to 5 attempts
    # with exponential backoff). Keeping inherited OpenAIProvider._MAX_RETRIES
    # at 1 avoids nested 5×3 = 15x amplification on the /v1 shim path.
    _MAX_RETRIES = 1
    _OLLAMA_MAX_RETRIES = 5
    _OLLAMA_BASE_RETRY_DELAY = 1.0

    def __init__(
        self,
        api_key: str = "ollama",
        model: str = "",
        base_url: str = "http://127.0.0.1:11434/v1",
        timeout: float = 1200.0,
        num_ctx: int = 0,
    ) -> None:
        model = model.strip()
        if not model:
            raise ValueError("Ollama chat model must be explicitly configured.")
        super().__init__(
            api_key=api_key,
            model=model,
            base_url=base_url,
            provider_name="ollama",
            timeout=timeout,
            trust_env=False,
        )
        # M1 keeps Ollama on the prompt-simulation tool path: native FC is
        # only verified for the hosted OpenAI-compatible chat-completions
        # endpoints, and Ollama's /v1 shim tool support varies by model.
        self.supports_tool_calling = False
        self._embed_timeout = timeout
        # v0.3.x+: when >0, chat completions route through Ollama's *native*
        # ``/api/chat`` endpoint so we can pass ``options.num_ctx``. The
        # OpenAI-compat ``/v1`` shim silently DROPS ``num_ctx`` (verified:
        # the model stays loaded at the server default, usually 4096), which
        # truncates large batch prompts mid-schema and makes weak models
        # emit unparseable / repeated JSON. 0 keeps the OpenAI-compat path
        # (unchanged behaviour) — see _complete_native.
        self._num_ctx = max(0, int(num_ctx))

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
        reasoning_effort: str | None = None,
        model: str | None = None,
    ) -> LLMResponse:
        """Chat completion with extended retry for Ollama startup hiccups.

        v0.3.54+: when Ollama is still loading models (most often during
        the daemon's first 60-90 seconds), ``/v1/chat/completions``
        returns 502 / 503 or times out. The base 3-retry × 0.25s policy
        burns through retries before the runtime is ready. Override here
        adds an exponential backoff loop on top: 1s, 2s, 4s, 8s, 16s ≈
        31s wall time, which covers cold-load without slowing down
        normal operation (retries don't fire when the model is warm).
        """
        last_error: LLMProviderError | None = None
        for attempt in range(1, self._OLLAMA_MAX_RETRIES + 1):
            try:
                if self._num_ctx > 0:
                    return await self._complete_native(
                        messages,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        json_mode=json_mode,
                        model=model,
                    )
                return await super().complete(
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    reasoning_effort=reasoning_effort,
                    model=model,
                )
            except (LLMProviderError, LLMTimeoutError, httpx.TransportError) as exc:
                if isinstance(exc, httpx.TimeoutException):
                    mapped: LLMProviderError = LLMTimeoutError(f"ollama request timed out: {exc}")
                elif isinstance(exc, httpx.TransportError):
                    mapped = LLMProviderError(f"ollama transport error: {exc}")
                else:
                    mapped = exc
                last_error = mapped
                if not self._is_retryable(mapped) or attempt >= self._OLLAMA_MAX_RETRIES:
                    if mapped is exc:
                        raise
                    raise mapped from exc
                delay = self._OLLAMA_BASE_RETRY_DELAY * (2 ** (attempt - 1))
                logger.info(
                    "Ollama complete attempt %d/%d failed (%s); "
                    "retrying in %.1fs (likely model still loading)",
                    attempt,
                    self._OLLAMA_MAX_RETRIES,
                    mapped,
                    delay,
                )
                await asyncio.sleep(delay)
        # Exhausted all attempts — re-raise the last error so the
        # registry's fallback chain can route to the next provider.
        if last_error is None:  # pragma: no cover — defensive
            raise LLMProviderError("ollama: complete failed without exception")
        raise last_error

    async def _complete_native(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        json_mode: bool,
        model: str | None,
    ) -> LLMResponse:
        """Chat completion via Ollama's native ``/api/chat`` endpoint.

        Used only when ``num_ctx > 0``. Unlike the OpenAI-compat ``/v1``
        shim, the native endpoint honours ``options.num_ctx``, so the full
        prompt is kept inside the context window instead of being silently
        truncated at the server default. ``max_tokens`` maps to
        ``num_predict``; ``json_mode`` maps to ``format="json"`` (Ollama's
        valid-JSON constraint, the native analogue of the shim's
        ``response_format=json_object``).
        """
        effective_model = (model or "").strip() or self._model
        payload: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_ctx": self._num_ctx,
                "num_predict": max_tokens,
            },
        }
        if json_mode:
            payload["format"] = "json"

        data = await self._post_chat(payload)
        content = str((data.get("message") or {}).get("content") or "")
        if not content.strip() and json_mode:
            # Mirror the OpenAI-shim path: some models emit empty content
            # under the JSON constraint. Retry once unconstrained — the
            # prompt itself already asks for JSON.
            logger.warning(
                "ollama: empty content with format=json on /api/chat; "
                "retrying without the format constraint"
            )
            payload.pop("format", None)
            data = await self._post_chat(payload)
            content = str((data.get("message") or {}).get("content") or "")
        if not content.strip():
            reasoning = self._reasoning_like_content(data.get("message") or {})
            if reasoning:
                finish_reason = str(
                    data.get("done_reason") or data.get("finish_reason") or "unknown"
                )
                raise LLMResponseError(
                    "ollama returned reasoning but no final content "
                    f"(finish_reason={finish_reason}); "
                    "disable thinking/reasoning or increase max_tokens"
                )
            raise LLMResponseError("ollama returned empty content")

        usage = None
        prompt_tokens = int(data.get("prompt_eval_count", 0) or 0)
        completion_tokens = int(data.get("eval_count", 0) or 0)
        if prompt_tokens or completion_tokens:
            usage = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            }
        return LLMResponse(
            content=content,
            model=str(data.get("model") or effective_model),
            provider=self._provider_name,
            usage=usage,
            raw=data,
        )

    async def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        """POST to ``/api/chat`` and return the decoded JSON body.

        Transport / timeout errors propagate so ``complete``'s retry loop
        can absorb cold-load hiccups; HTTP status errors are mapped to
        ``LLMProviderError`` (also retried) for parity with the shim path.
        ``trust_env=False`` bypasses the user's localhost proxy — same fix
        the ``embed`` path already relies on.
        """
        url = f"{self._native_root()}/api/chat"
        async with httpx.AsyncClient(timeout=self._timeout, trust_env=False) as client:
            try:
                response = await client.post(url, json=payload)
            except httpx.TimeoutException as exc:
                raise LLMTimeoutError(f"ollama: /api/chat timed out: {exc}") from exc
            except httpx.TransportError as exc:
                raise LLMProviderError(f"ollama: /api/chat transport error: {exc}") from exc
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    raise LLMRateLimitError("ollama: /api/chat returned HTTP 429") from exc
                if 400 <= status < 500 and status not in {408, 409}:
                    raise LLMInvalidRequestError(
                        f"ollama: /api/chat returned HTTP {status}"
                    ) from exc
                raise LLMProviderError(f"ollama: /api/chat returned HTTP {status}") from exc
            decoded = response.json()
        if not isinstance(decoded, dict):
            raise LLMResponseError("ollama: /api/chat returned a non-object body")
        return decoded

    def _native_root(self) -> str:
        """Strip the OpenAI-compat ``/v1`` suffix to reach Ollama's native API root."""
        return native_root(self.base_url)

    async def embed(self, text: str, *, model: str = "bge-m3") -> list[float]:
        """Get text embedding via Ollama's native ``/api/embeddings`` endpoint.

        Recommended local fallback model is ``bge-m3`` (multilingual,
        1024-dim). Other Ollama embedding models also work — just pass
        ``model=...``.
        """
        return await embed_via_native_api(
            self.base_url,
            model,
            text,
            timeout=self._embed_timeout,
        )


def native_root(base_url: str) -> str:
    """Strip the OpenAI-compat ``/v1`` suffix to reach Ollama's native API root."""
    return base_url.rstrip("/").rsplit("/v1", 1)[0]


async def embed_via_native_api(
    base_url: str,
    model: str,
    text: str,
    *,
    timeout: float = 1200.0,
) -> list[float]:
    """Embed one text through Ollama's native ``/api/embeddings`` route.

    Shared by :class:`OllamaProvider` (chat + embed) and
    :class:`OllamaEmbeddingProvider` (embedding only) so both keep the same
    CPU-fallback, retry, and logging contract.

    Local native runner failures switch the endpoint/model to CPU and
    retry the same input once. The shared choice also applies to readiness
    probes and survives provider recreation until the app exits. Other
    transient errors retain one retry. Failed or invalid vectors return
    an empty list, which EmbeddingService never caches.
    """
    url = f"{native_root(base_url)}/api/embeddings"
    last_exc: Exception | None = None
    # 1 initial + 1 retry. The retry covers brief Ollama hiccups
    # (model swap, runner restart, momentary OOM) without making a
    # transient failure poison the user's experience for several
    # minutes. Two attempts is enough — if the second also fails,
    # something structural is wrong and adding more retries just
    # delays the inevitable WARN.
    for attempt in (1, 2):
        try:
            # trust_env=False bypasses the user's HTTP_PROXY / HTTPS_PROXY env
            # vars, which would otherwise route localhost embedding calls
            # through e.g. a 127.0.0.1:7897 VPN proxy and time out.
            #
            # 120s timeout absorbs (a) the initial bge-m3 cold-load (~10-30s
            # from disk on first call after Ollama wake) and (b) brief
            # request-queue backlog when EmbeddingService throttles to
            # concurrency=2 but the daemon enqueued >2 cache-miss texts
            # within seconds. 60s was too tight under the post-proxy-fix
            # cache-rebuild burst.
            async with httpx.AsyncClient(
                timeout=timeout,
                trust_env=False,
            ) as client:
                response = await post_embedding(client, native_root(base_url), model, text)
                response.raise_for_status()
            return embedding_vector(response)
        except Exception as exc:
            last_exc = exc
            if attempt == 1:
                logger.debug(
                    "Ollama embedding attempt 1 failed (model=%s), retrying",
                    model,
                    exc_info=True,
                )

    # Ollama puts the actionable part ("model 'bge-m3' not found",
    # "out of memory", …) in the response body — without it a bare
    # "500" is undiagnosable from logs (field log 2026-07-05).
    body_hint = ""
    if isinstance(last_exc, httpx.HTTPStatusError):
        try:
            body_hint = last_exc.response.text[:200]
        except Exception:
            body_hint = ""
    logger.warning(
        "Ollama embedding failed after 2 attempts (model=%s, url=%s)%s",
        model,
        url,
        f" body={body_hint!r}" if body_hint else "",
        exc_info=last_exc,
    )
    return []


class OllamaEmbeddingProvider:
    """Embedding-only Ollama client that never builds a chat SDK client.

    Issue #318 (v0.3.229 Windows desktop): Ollama embedding used to be an
    :class:`OllamaProvider`, whose ``__init__`` builds an ``AsyncOpenAI``
    chat client. Embedding never uses that client — it talks to Ollama's
    native ``/api/embeddings`` route — but in a packaged build whose
    openai/httpx pair was mismatched the constructor raised
    (``'AsyncHttpxClientWrapper' object has no attribute '_mounts'``),
    ``build_embedding_service`` swallowed the exception, and every embedding
    probe then reported "misconfigured" — init returned 409 forever and the
    recommendation pool stayed empty. Embedding only needs raw httpx.
    """

    supports_embedding = True

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434/v1",
        model: str = "bge-m3",
        timeout: float = 1200.0,
    ) -> None:
        self.base_url = base_url
        self._model = model
        self._embed_timeout = timeout
        # Parity with OllamaProvider: native tool calling is not advertised
        # for local models (M1 keeps Ollama on the prompt-simulation path).
        self.supports_tool_calling = False

    @property
    def name(self) -> str:
        """Logical provider name used by embedding provenance and logs."""
        return "ollama"

    async def embed(self, text: str, *, model: str = "") -> list[float]:
        """Get text embedding via Ollama's native ``/api/embeddings`` endpoint."""
        effective_model = (model or "").strip() or self._model
        return await embed_via_native_api(
            self.base_url,
            effective_model,
            text,
            timeout=self._embed_timeout,
        )
