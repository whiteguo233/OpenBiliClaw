"""End-to-end coverage for OpenCode Go against a local gateway stub.

The real Go endpoint rejects chat requests that lack ``x-opencode-session``
with HTTP 400 ``MissingSessionID``. These tests stand up a local HTTP server
that mirrors that gate, then drive the production path end to end:
``config.toml`` -> ``load_config`` -> ``build_llm_registry`` -> ``LLMService``
-> ``OpenCodeGoProvider`` -> real HTTP round trip.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import (
    Config,
    LLMConfig,
    LLMProviderConfig,
    load_config,
    save_config,
)
from openbiliclaw.llm.base import LLMInvalidRequestError
from openbiliclaw.llm.openai_provider import OpenAIProvider
from openbiliclaw.llm.registry import build_llm_registry
from openbiliclaw.llm.service import LLMService

if TYPE_CHECKING:
    from pathlib import Path

_MISSING_SESSION_BODY: dict[str, Any] = {
    "type": "error",
    "error": {
        "type": "MissingSessionID",
        "message": (
            "Request is missing x-opencode-session and cannot be routed efficiently. "
            "Please see https://opencode.ai/docs/console/go/#where-can-i-use-it"
        ),
    },
}


class _GatewayStub:
    """Threaded HTTP server that enforces the Go session header."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.require_session = True
        stub = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self) -> None:  # noqa: N802 - stdlib handler API
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    body = {}
                stub.requests.append(
                    {
                        "path": self.path,
                        "session": self.headers.get("x-opencode-session"),
                        "user_agent": self.headers.get("User-Agent", ""),
                        "body": body,
                    }
                )
                if stub.require_session and not self.headers.get("x-opencode-session"):
                    self._json(400, _MISSING_SESSION_BODY)
                    return
                self._json(
                    200,
                    {
                        "id": "chatcmpl-opencode-go-e2e",
                        "object": "chat.completion",
                        "created": 1_790_000_000,
                        "model": str(body.get("model") or ""),
                        "choices": [
                            {
                                "index": 0,
                                "message": {
                                    "role": "assistant",
                                    "content": "Go 端到端链路可用",
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 21,
                            "completion_tokens": 6,
                            "total_tokens": 27,
                        },
                    },
                )

            def _json(self, status: int, payload: dict[str, Any]) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:  # keep test output clean
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _GatewayStub:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"


def _write_config(path: Path, base_url: str) -> None:
    path.write_text(
        f"""
[llm]
routing_version = 2
default_chain = ["opencode-go-main"]

[llm.instances.opencode-go-main]
name = "OpenCode Go"
provider_type = "opencode_go"
enabled = true
api_key = "oc-e2e-test-key"
model = "kimi-k3"
base_url = "{base_url}"
""".strip()
        + "\n",
        encoding="utf-8",
    )


def _build_service(config_path: Path) -> LLMService:
    config = load_config(config_path)
    registry = build_llm_registry(config)
    return LLMService(registry=registry, memory=None)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_opencode_go_config_to_service_round_trip(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    with _GatewayStub() as gateway:
        _write_config(config_path, gateway.base_url)
        service = _build_service(config_path)

        response = await service.complete_with_core_memory(
            system_instruction="你是内容推荐助手。",
            user_input="用一句话确认链路可用。",
            caller="test.opencode_go_e2e",
            inject_core_memory=False,
        )

    assert response.content == "Go 端到端链路可用"
    assert response.provider == "opencode_go"
    assert response.instance_id == "opencode-go-main"
    assert response.usage == {"prompt_tokens": 21, "completion_tokens": 6, "total_tokens": 27}

    assert len(gateway.requests) == 1
    request = gateway.requests[0]
    assert request["path"] == "/v1/chat/completions"
    assert request["body"]["model"] == "kimi-k3"
    # The two protocol-extra requirements that Go enforces/asks for.
    assert request["session"]
    assert request["user_agent"].startswith("OpenBiliClaw/")
    # Go routes reasoning and non-reasoning models behind one endpoint, so the
    # adapter must not forward an OpenAI-only reasoning field.
    assert "reasoning_effort" not in request["body"]


@pytest.mark.asyncio
async def test_opencode_go_session_survives_registry_rebuild(tmp_path: Path) -> None:
    """A daemon restart must keep the same upstream conversation identity."""

    config_path = tmp_path / "config.toml"
    with _GatewayStub() as gateway:
        _write_config(config_path, gateway.base_url)
        first = _build_service(config_path)
        await first.complete_with_core_memory(
            system_instruction="s",
            user_input="第一次",
            caller="test.opencode_go_e2e",
            inject_core_memory=False,
        )
        # Rebuilding from the same config models a process restart.
        second = _build_service(config_path)
        await second.complete_with_core_memory(
            system_instruction="s",
            user_input="第二次",
            caller="test.opencode_go_e2e",
            inject_core_memory=False,
        )

    sessions = [request["session"] for request in gateway.requests]
    assert len(set(sessions)) == 1
    assert sessions[0]


@pytest.mark.asyncio
async def test_plain_openai_compatible_client_is_rejected_by_the_same_gate() -> None:
    """The stub mirrors Go: without the adapter the request fails before auth."""

    with _GatewayStub() as gateway:
        provider = OpenAIProvider(
            api_key="oc-e2e-test-key",
            model="kimi-k3",
            base_url=gateway.base_url,
            provider_name="openai_compatible",
        )
        with pytest.raises(LLMInvalidRequestError, match="MissingSessionID"):
            await provider.complete([{"role": "user", "content": "hi"}])


def test_settings_connection_probe_reaches_go_gateway_stub(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The settings-page "test connection" button works against Go end to end."""

    with _GatewayStub() as gateway:
        config_path = tmp_path / "config.toml"
        save_config(
            Config(
                llm=LLMConfig(
                    default_provider="opencode_go",
                    opencode_go=LLMProviderConfig(
                        api_key="oc-e2e-test-key",
                        model="kimi-k3",
                        base_url=gateway.base_url,
                    ),
                )
            ),
            config_path,
        )
        monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
        app = create_app(memory_manager=object(), database=object(), soul_engine=object())
        client = TestClient(app, client=("127.0.0.1", 5000), base_url="http://127.0.0.1:8420")
        before = config_path.read_bytes()

        response = client.post("/api/config/probe-service", json={"kind": "llm", "config": {}})

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["provider"] == "opencode_go"
    assert body["model"] == "kimi-k3"
    assert body["latency_ms"] >= 0
    # The probe is a real chat completion, so it must clear Go's session gate.
    assert len(gateway.requests) == 1
    assert gateway.requests[0]["session"]
    assert gateway.requests[0]["user_agent"].startswith("OpenBiliClaw/")
    # Probing never persists draft values.
    assert config_path.read_bytes() == before
