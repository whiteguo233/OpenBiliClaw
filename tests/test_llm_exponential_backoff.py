from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

from openbiliclaw.llm.base import LLMRateLimitError, LLMRegistry

if TYPE_CHECKING:
    import pytest


def test_rate_limit_backoff_grows_exponentially_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = 1000.0
    monkeypatch.setattr("openbiliclaw.llm.base.time", SimpleNamespace(monotonic=lambda: clock))
    registry = LLMRegistry()
    for delay in (60, 120, 240, 480, 600, 600, 600):
        registry._mark_rate_limited("provider-a", LLMRateLimitError("429"))
        clock += delay - 1
        assert registry._provider_on_cooldown("provider-a")
        clock += 1
        assert not registry._provider_on_cooldown("provider-a")
