"""OpenCode Go provider built on the OpenAI-compatible client.

OpenCode Go is a subscription gateway (``/inference/go``) that serves coding
models behind an OpenAI-compatible endpoint. Two request-side requirements are
not part of the OpenAI protocol and are therefore added here:

* a stable ``x-opencode-session`` header per conversation — Go rejects chat
  requests without it (HTTP 400) and uses it for routing / prompt caching;
* a self-identifying ``User-Agent`` instead of the OpenAI SDK default.

The session id is derived deterministically from the endpoint and model, so a
daemon restart keeps the same conversation identity and stays cache-friendly.
Decision / embedding endpoints on the same gateway do not require the header;
this adapter only covers the chat path (``supports_embedding = False``).
"""

from __future__ import annotations

import hashlib

from openbiliclaw import __version__

from .base import DEFAULT_REASONING_EFFORT
from .openai_provider import OpenAIProvider

OPENCODE_GO_DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
OPENCODE_GO_DEFAULT_MODEL = "kimi-k3"
OPENCODE_GO_SESSION_HEADER = "x-opencode-session"

# Coding / content pipelines can issue bursts of long, profile-heavy prompts.
# Keep a long transport budget like the other gateway adapters; provider-side
# retry stays disabled through ``max_retries=0`` in ``OpenAIProvider``.
_DEFAULT_TIMEOUT_SECONDS = 1200.0


class OpenCodeGoProvider(OpenAIProvider):
    """OpenCode Go chat provider with session and user-agent headers."""

    supports_embedding = False

    def __init__(
        self,
        api_key: str,
        model: str = OPENCODE_GO_DEFAULT_MODEL,
        base_url: str = OPENCODE_GO_DEFAULT_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        proxy: str = "",
        trust_env: bool = True,
        reasoning_effort: str = DEFAULT_REASONING_EFFORT,
        session_id: str = "",
    ) -> None:
        super().__init__(
            api_key=api_key,
            model=model,
            base_url=base_url,
            provider_name="opencode_go",
            timeout=timeout,
            proxy=proxy,
            trust_env=trust_env,
            reasoning_effort=reasoning_effort,
        )
        # An explicit id (tests / future config override) wins; otherwise the
        # derived id keeps the conversation stable across restarts.
        self._session_id = session_id.strip() or self._derive_session_id()
        self._user_agent = f"OpenBiliClaw/{__version__}"

    @property
    def session_id(self) -> str:
        """Stable OpenCode Go conversation id for this instance."""

        return self._session_id

    def _derive_session_id(self) -> str:
        seed = f"openbiliclaw|{self.base_url}|{self._model}"
        return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]

    def _extra_headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._user_agent,
            OPENCODE_GO_SESSION_HEADER: self._session_id,
        }

    async def list_models(self) -> list[str]:
        """Model discovery is not wired for Go.

        Go advertises models at ``/inference/go/v1/models``, which is not
        reachable from the OpenAI-compatible ``base_url`` this adapter uses.
        Rather than probing a 404, point users at the console model list.
        """

        raise NotImplementedError(
            "OpenCode Go model discovery is not supported; "
            "pick a model id from https://opencode.ai/console/go#models"
        )

    def _openai_reasoning_effort(self, model: str, effort: str) -> str | None:
        """Go routes to models with and without a reasoning mode.

        A route without one may reject the OpenAI-specific field, and Go's
        per-model translation layer does not guarantee the parameter survives.
        Send nothing and let the upstream model keep its default effort.
        """

        del model, effort
        return None
