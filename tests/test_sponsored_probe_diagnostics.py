"""Free-model config probes preserve the Rust error through the real adapters."""

from __future__ import annotations

import shlex
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from openbiliclaw.config import Config
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.sponsored_errors import error_from_payload
from openbiliclaw.llm.sponsored_profiles import (
    DEFAULT_CHAT_MODEL,
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
)
from openbiliclaw.llm.sponsored_provider import SponsoredProvider
from openbiliclaw.sponsored_runtime_state import SponsoredRuntimeSettings

from .test_jev_evaluation_config import _client
from .test_sponsored_user_flow import COMMAND

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient


@pytest.fixture
def free_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, AsyncMock]:
    """Keep registry, worker pool, chat and vector validation real up to IPC."""
    cfg = Config(data_dir=str(tmp_path / "data"))
    cfg.llm.instance_routing = True
    cfg.llm.default_chain = ["siliconflow-free"]
    cfg.llm.sponsored = SponsoredRuntimeSettings(
        runtime_path=shlex.join(COMMAND), fallback_to_other_free_model=False
    )
    cfg.llm.embedding.provider = "siliconflow_free"
    cfg.llm.embedding.model = EMBEDDING_MODEL
    cfg.llm.embedding.output_dimensionality = EMBEDDING_DIMENSIONS
    execute = AsyncMock()
    monkeypatch.setattr(SponsoredProvider, "_ensure_started", AsyncMock())
    monkeypatch.setattr(SponsoredProvider, "_execute_task_once", execute)
    return _client(monkeypatch, tmp_path, cfg), execute


@pytest.mark.parametrize(
    ("payload", "task_id", "model"),
    [
        (
            {"kind": "llm_instance", "instance_id": "siliconflow-free"},
            "llm.text",
            DEFAULT_CHAT_MODEL,
        ),
        ({"kind": "embedding"}, "llm.embedding_text", EMBEDDING_MODEL),
    ],
)
def test_free_probe_preserves_shared_balance_error_and_recovers(
    free_probe: tuple[TestClient, AsyncMock], payload: dict[str, str], task_id: str, model: str
) -> None:
    client, execute = free_probe
    execute.side_effect = [
        error_from_payload(
            {"code": "BALANCE_LOW", "message": "upstream account balance is insufficient"},
            task_id=task_id,
        ),
        LLMResponse(
            content="OK",
            model=model,
            provider="sponsored",
            raw={"embedding": [1.0] * EMBEDDING_DIMENSIONS} if model == EMBEDDING_MODEL else {},
        ),
    ]
    response = client.post("/api/config/probe-service", json=payload)
    assert response.status_code == 200
    execute.assert_awaited_once()
    assert execute.await_args.kwargs["task_id"] == task_id
    failed = response.json()
    assert not failed["ok"] and not failed["retryable"]
    assert failed["provider"] == "siliconflow_free" and failed["model"] == model
    assert failed["error_code"] == "BALANCE_LOW"
    assert "共享" in failed["error"] and "429" not in failed["error"]

    recovered = client.post("/api/config/probe-service", json=payload).json()
    assert execute.await_count == 2
    assert recovered["ok"] and recovered["model"] == model
    assert recovered["error_code"] == recovered["error"] == ""


def test_free_probe_does_not_mistake_upstream_throttling_for_low_balance(
    free_probe: tuple[TestClient, AsyncMock],
) -> None:
    client, execute = free_probe
    execute.side_effect = error_from_payload({"code": "RATE_LIMITED", "message": "HTTP 429"})
    result = client.post(
        "/api/config/probe-service",
        json={"kind": "llm_instance", "instance_id": "siliconflow-free"},
    ).json()
    execute.assert_awaited_once()
    assert not result["ok"] and result["error"]
    assert result["error_code"] != "BALANCE_LOW"
    assert "余额" not in result["error"]


def test_free_probe_does_not_mistake_an_empty_vector_for_low_balance(
    free_probe: tuple[TestClient, AsyncMock],
) -> None:
    client, execute = free_probe
    execute.return_value = LLMResponse(model=EMBEDDING_MODEL, raw={"embedding": []})
    result = client.post("/api/config/probe-service", json={"kind": "embedding"}).json()
    execute.assert_awaited_once()
    assert not result["ok"] and result["error"]
    assert result["error_code"] != "BALANCE_LOW"
    assert "余额" not in result["error"]
