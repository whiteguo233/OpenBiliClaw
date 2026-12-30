"""Regression tests for Audit 26 Config / LLM / Sponsored / Published-Time fixes."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from openbiliclaw.config import (
    Config,
    ConfigError,
    EmbeddingConfig,
    _collect_config_issues,
    _is_codex_oauth_base_url,
    _normalize_api_port,
    _normalize_llm_concurrency,
    _normalize_llm_timeout,
    _normalize_probability,
    _normalize_scheduler_float,
    _normalize_scheduler_int,
    _normalize_sponsored_timeout,
    _toml_string,
    load_config,
    load_config_with_diagnostics,
    posture_gate_enforce_readiness_issue,
    save_config,
)
from openbiliclaw.llm.base import (
    LLMProvider,
    LLMProviderError,
    LLMRateLimitError,
    LLMRegistry,
    LLMResponse,
    LLMResponseError,
    LLMStreamChunk,
)
from openbiliclaw.llm.codex_chatgpt_provider import CodexChatGPTProvider
from openbiliclaw.llm.concurrency import (
    InventoryPriorityState,
    LLMTrafficClass,
    RefillAdmissionSemaphore,
)
from openbiliclaw.llm.embedding import (
    EmbeddingCache,
    EmbeddingService,
    cosine_similarity,
)
from openbiliclaw.llm.gemini_provider import GeminiProvider
from openbiliclaw.llm.json_utils import parse_llm_json_tolerant, strip_json_fences
from openbiliclaw.llm.ollama_provider import OllamaProvider
from openbiliclaw.llm.openai_provider import OpenAIProvider
from openbiliclaw.llm.registry import _maybe_gemini_provider, build_embedding_service
from openbiliclaw.llm.relay_auth import RelayDeniedError, RelayStore, signed_headers
from openbiliclaw.llm.service import LLMService, _background_admission_bypass
from openbiliclaw.llm.sponsored_adapter import SponsoredChatAdapter
from openbiliclaw.llm.sponsored_embedding import build_sponsored_embedding_service
from openbiliclaw.llm.sponsored_errors import (
    SponsoredBalanceLowError,
    SponsoredQuotaExceededError,
    SponsoredRequestTooLargeError,
    is_fallback_allowed,
)
from openbiliclaw.llm.sponsored_profiles import approved_registry
from openbiliclaw.llm.sponsored_provider import SponsoredProvider
from openbiliclaw.llm.sponsored_relay_client import (
    SponsoredRelayProvider,
    clear_shared_relay_sessions,
)
from openbiliclaw.llm.sponsored_router import close_shared_provider, shared_sponsored_provider
from openbiliclaw.llm.sponsored_tools import tool_messages
from openbiliclaw.published_time import normalize_published_time
from openbiliclaw.sponsored_relay import create_relay
from openbiliclaw.sponsored_runtime_state import (
    SponsoredRuntimeSettings,
    install_sponsored_settings,
    reset_sponsored_settings,
)
from openbiliclaw.sponsored_status import (
    configure_status_directory,
    record_sponsored_outcome,
    sponsored_status,
)

# ---------------------------------------------------------------------------
# [P0-11] _toml_string full control-char escaping + save_config TOML check
# ---------------------------------------------------------------------------


def test_toml_string_escapes_all_control_characters() -> None:
    raw = 'line1\nline2\r\t\b\f\x00\x01\x1f\x7f"\\ok'
    rendered = _toml_string(raw)
    assert "\n" not in rendered
    assert "\r" not in rendered
    parsed = tomllib.loads(f"v = {rendered}\n")
    assert parsed["v"] == raw


def test_save_config_roundtrips_multiline_and_control_chars(tmp_path: Path) -> None:
    cfg = Config()
    cfg.bilibili.cookie = "SESSDATA=abc\nDedeUserID=123\r\t\x00\x1f\x7f"
    cfg.llm.openai.api_key = 'sk-line1\n"quoted"\\end'
    cfg.soul.dialogue_tone_prompt = "line1\nline2\tindent\x08"

    target = tmp_path / "config.toml"
    save_config(cfg, target)
    reloaded = load_config(target)

    assert reloaded.bilibili.cookie == cfg.bilibili.cookie
    assert reloaded.llm.openai.api_key == cfg.llm.openai.api_key
    assert reloaded.soul.dialogue_tone_prompt == cfg.soul.dialogue_tone_prompt


def test_save_config_rejects_invalid_rendered_toml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openbiliclaw.config as cfg_mod

    target = tmp_path / "config.toml"
    original = '[general]\nlanguage = "zh"\n'
    target.write_text(original, encoding="utf-8")

    monkeypatch.setattr(cfg_mod, "_render_config_toml", lambda *a, **kw: "broken = [unclosed\n")
    with pytest.raises(ConfigError, match="非法"):
        save_config(Config(), target)
    assert target.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# [P0-12] save_config atomic write, 0o600, TOMLDecodeError refusal, provenance
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits")
def test_save_config_always_enforces_0o600_even_without_jev_key(tmp_path: Path) -> None:
    cfg = Config()
    cfg.llm.openai.api_key = "sk-secret"
    cfg.decision.providers.jev.api_key = ""

    target = tmp_path / "config.toml"
    save_config(cfg, target)
    mode = stat.S_IMODE(target.stat().st_mode)
    assert mode == 0o600


def test_save_config_refuses_to_overwrite_corrupted_toml(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    corrupted = "[api.auth]\nenabled = true\nbroken = [unterminated\n"
    target.write_text(corrupted, encoding="utf-8")

    with pytest.raises(ConfigError, match="拒绝覆写"):
        save_config(Config(), target)
    assert target.read_text(encoding="utf-8") == corrupted


def test_save_config_explicit_diagnostics_path_does_not_bake_config_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    base_path = tmp_path / "config.toml"
    base_path.write_text('[api.auth]\nenabled = true\npassword = "basepw"\n', encoding="utf-8")
    (tmp_path / "config.local.toml").write_text(
        '[api.auth]\npassword = "local-secret"\n', encoding="utf-8"
    )

    cfg, diag = load_config_with_diagnostics()
    assert diag.config_path == base_path
    cfg.llm.openai.api_key = "sk-unrelated"
    save_config(cfg, diag.config_path)

    persisted = base_path.read_text(encoding="utf-8")
    assert 'password = "basepw"' in persisted
    assert "local-secret" not in persisted


def test_save_config_preserves_disk_data_dir_under_runtime_env_fence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "config.toml"
    target.write_text('[general]\ndata_dir = "custom-disk-data"\n', encoding="utf-8")
    monkeypatch.setenv("OPENBILICLAW_RUNTIME_DATA_DIR", "/tmp/runtime-fence")

    cfg = load_config(target)
    assert cfg.data_dir == "/tmp/runtime-fence"
    save_config(cfg, target)

    parsed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert parsed["general"]["data_dir"] == "custom-disk-data"


def test_save_config_concurrent_writes_produce_valid_toml(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    save_config(Config(), target)
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            cfg = Config()
            cfg.api.port = 8420 + idx
            save_config(cfg, target)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(12)))

    assert not errors
    parsed = tomllib.loads(target.read_text(encoding="utf-8"))
    assert 8420 <= parsed["api"]["port"] < 8432


# ---------------------------------------------------------------------------
# [Pre-launch P0 #1] SponsoredRelayProvider sleep-safe expiry, shared session, 401 retry
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_relay_client_shares_session_and_refreshes_on_wall_clock_and_401(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_shared_relay_sessions()
    session_calls = 0
    task_calls = 0
    active_tokens: set[str] = set()
    fail_next_task_401 = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal session_calls, task_calls, fail_next_task_401
        if request.url.path == "/v1/session":
            session_calls += 1
            tok = f"token-{session_calls:032d}"
            active_tokens.add(tok)
            return httpx.Response(200, json={"token": tok, "expires_in": 300})
        if request.url.path == "/v1/task":
            task_calls += 1
            auth = request.headers.get("authorization", "")
            tok = auth.removeprefix("Bearer ")
            if fail_next_task_401:
                fail_next_task_401 = False
                active_tokens.discard(tok)
                return httpx.Response(401, json={"error": {"code": "AUTH_FAILED"}})
            if tok not in active_tokens:
                return httpx.Response(401, json={"error": {"code": "AUTH_FAILED"}})
            frame = {
                "type": "result",
                "ok": True,
                "content": "pong",
                "model": "Qwen/Qwen3-8B",
                "usage": {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7},
            }
            return httpx.Response(200, content=(json.dumps(frame) + "\n").encode())
        return httpx.Response(404)

    device_path = tmp_path / "device.key"
    p1 = SponsoredRelayProvider(
        "https://relay.example",
        device_path,
        model="Qwen/Qwen3-8B",
        registry=approved_registry(),
    )
    p2 = SponsoredRelayProvider(
        "https://relay.example/",
        device_path,
        model="Qwen/Qwen3.5-4B",
        registry=approved_registry(),
    )
    await p1._http.aclose()
    await p2._http.aclose()
    p1._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    p2._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        # 1. Both providers share the same session (1 handshake total).
        r1 = await p1.complete([{"role": "user", "content": "hi"}], max_tokens=32)
        r2 = await p2.complete([{"role": "user", "content": "hi"}], max_tokens=32)
        assert r1.content == "pong" and r2.content == "pong"
        assert session_calls == 1

        # 2. Simulate 401 session eviction before delta -> automatic refresh + single retry.
        fail_next_task_401 = True
        r3 = await p1.complete([{"role": "user", "content": "hi"}], max_tokens=32)
        assert r3.content == "pong"
        assert session_calls == 2

        # 3. Simulate system sleep: monotonic() paused while wall clock jumped +300s.
        real_time = time.time()
        monkeypatch.setattr(
            "openbiliclaw.llm.sponsored_relay_client.time.time",
            lambda: real_time + 301.0,
        )
        r4 = await p1.complete([{"role": "user", "content": "hi"}], max_tokens=32)
        assert r4.content == "pong"
        assert session_calls == 3
    finally:
        await p1.aclose()
        await p2.aclose()
        clear_shared_relay_sessions()


# ---------------------------------------------------------------------------
# [Pre-launch P0 #2] sponsored_relay.py quota reservation & sqlite3.Error -> 503
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_relay_reserves_request_max_tokens_not_32768(tmp_path: Path) -> None:
    from openbiliclaw.llm.relay_auth import wire_json

    app = create_relay(
        command=[sys.executable, "-m", "openbiliclaw.llm.sponsored_mock_runtime", "--approved"],
        state_path=tmp_path / "relay.db",
    )
    store = RelayStore(tmp_path / "relay.db")
    key = Ed25519PrivateKey.generate()
    device = store.authenticate(
        httpx.Headers(signed_headers(key, "/v1/session", b"{}")),
        "/v1/session",
        b"{}",
        ip="192.0.2.10",
    )
    token = store.session(device)["token"]
    body = wire_json(
        {
            "task_id": "llm.text",
            "contract_version": 3,
            "input": {
                "messages": [{"role": "user", "content": "ping"}],
                "temperature": 0.1,
                "max_tokens": 64,
                "reasoning_effort": "",
                "caller": "test.probe",
            },
            "stream": False,
        }
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client,
    ):
        resp = await client.post(
            "https://relay.example/v1/task",
            content=body,
            headers=signed_headers(key, "/v1/task", body, token),
        )
        assert resp.status_code == 200

    with store.connect() as db:
        reserved = db.execute("SELECT sum(tokens) FROM reservations").fetchone()[0]
    # Previously (body + sys + 32768 + 1024) * 3 > 100,000 tokens for a 64-token probe!
    assert reserved < 10_000


@pytest.mark.asyncio
async def test_relay_sqlite_error_on_authenticate_returns_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_relay(
        command=[sys.executable, "-m", "openbiliclaw.llm.sponsored_mock_runtime", "--approved"],
        state_path=tmp_path / "relay.db",
    )

    def broken_auth(*args: Any, **kwargs: Any) -> str:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(RelayStore, "authenticate", broken_auth)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        r_sess = await client.post("https://relay.example/v1/session", content=b"{}")
        r_task = await client.post("https://relay.example/v1/task", content=b"{}")
    assert r_sess.status_code == 503
    assert r_sess.json()["error"]["code"] == "UPSTREAM_ERROR"
    assert r_task.status_code == 503
    assert r_task.json()["error"]["code"] == "UPSTREAM_ERROR"


# ---------------------------------------------------------------------------
# [P1] Config defaults, template, env overrides, validation, rendering, UTC
# ---------------------------------------------------------------------------


def test_embedding_config_default_model_is_empty_and_works_for_ollama_and_free(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    assert EmbeddingConfig().model == ""

    ollama_toml = tmp_path / "ollama.toml"
    ollama_toml.write_text('[llm.embedding]\nprovider = "ollama"\n', encoding="utf-8")
    cfg_ollama = load_config(ollama_toml)
    assert cfg_ollama.llm.embedding.model == ""
    svc = build_embedding_service(cfg_ollama, LLMRegistry())
    assert svc is not None
    assert svc.embedding_model == "bge-m3"
    assert (tmp_path / "data" / "embedding_cache.db").is_file()

    free_toml = tmp_path / "free.toml"
    free_toml.write_text('[llm.embedding]\nprovider = "siliconflow_free"\n', encoding="utf-8")
    cfg_free = load_config(free_toml)
    issues = [i for i in _collect_config_issues(cfg_free) if i.field == "llm.embedding"]
    assert not issues
    svc_free = build_embedding_service(cfg_free, LLMRegistry())
    assert svc_free is not None
    assert svc_free.embedding_model == "BAAI/bge-m3"


def test_config_example_toml_has_sponsored_and_soul_fields() -> None:
    example_path = Path(__file__).resolve().parent.parent / "config.example.toml"
    parsed = tomllib.loads(example_path.read_text(encoding="utf-8"))
    sponsored = parsed["llm"]["sponsored"]
    assert "embedding_mode" in sponsored
    assert "fallback_to_other_free_model" in sponsored
    assert "fallback_to_user_provider" in sponsored
    soul = parsed["soul"]
    assert "posture_gate_mode" in soul
    assert "posture_gate_force_enforce" in soul
    assert "topic_lifecycle_serialization" in soul


def test_schema_aware_env_overrides_and_bool_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    toml_path = tmp_path / "c.toml"
    toml_path.write_text(
        """
[llm]
default_provider = "deepseek"

[llm.sponsored]
enabled = true

[sources.youtube]
enabled = true

[agent]
loop_enabled = true
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENBILICLAW_LLM_DEFAULT_PROVIDER", "claude")
    monkeypatch.setenv("OPENBILICLAW_DIRECTOR_PLAN_TTL_SECONDS", "60")
    monkeypatch.setenv("OPENBILICLAW_SOURCES_YOUTUBE_ENABLED", "false")
    monkeypatch.setenv("OPENBILICLAW_LLM_SPONSORED_ENABLED", "0")
    monkeypatch.setenv("OPENBILICLAW_AGENT_LOOP_ENABLED", "no")

    cfg = load_config(toml_path)
    assert cfg.llm.default_provider == "claude"
    assert cfg.director.plan_ttl_seconds == 60
    assert cfg.sources.youtube.enabled is False
    assert cfg.llm.sponsored.enabled is False
    assert cfg.agent.loop_enabled is False


def test_config_validation_openrouter_rendering_nan_bool_and_codex_oauth(tmp_path: Path) -> None:
    cfg = Config()
    cfg.llm.embedding.provider = "openrouter"
    issues = [i for i in _collect_config_issues(cfg) if i.field == "llm.embedding.provider"]
    assert not issues

    # Legacy v1 rendering preserves ollama.num_ctx and gemini.base_url.
    cfg_v1 = Config()
    cfg_v1.llm.instance_routing = False
    cfg_v1.llm.ollama.num_ctx = 16384
    cfg_v1.llm.gemini.base_url = "https://gemini-proxy.example/v1"
    target = tmp_path / "v1.toml"
    save_config(cfg_v1, target)
    reloaded = load_config(target)
    assert reloaded.llm.ollama.num_ctx == 16384
    assert reloaded.llm.gemini.base_url == "https://gemini-proxy.example/v1"

    # Numeric normalizers reject NaN / Inf / bool.
    assert _normalize_probability(float("nan"), default=0.7) == 0.7
    assert _normalize_probability(float("inf"), default=0.7) == 0.7
    assert _normalize_probability(True, default=0.7) == 0.7
    assert _normalize_api_port(float("nan")) == 8420
    assert _normalize_api_port(float("inf")) == 8420
    assert _normalize_llm_concurrency(float("nan")) == 3
    assert _normalize_llm_timeout(float("inf")) == 1200
    assert _normalize_sponsored_timeout(float("nan")) == 1200.0
    assert _normalize_scheduler_int(True, default=10, min_value=1, max_value=100) == 10
    assert _normalize_scheduler_int(float("nan"), default=10, min_value=1, max_value=100) == 10
    assert _normalize_scheduler_float(False, default=1.0, min_value=0.0, max_value=5.0) == 1.0

    # Invalid default_provider is blocking AND does NOT skip codex_oauth leak check.
    bad_cfg = Config()
    bad_cfg.llm.default_provider = "bogus_provider"
    bad_cfg.llm.openai.auth_mode = "codex_oauth"
    bad_cfg.llm.openai.base_url = "https://evil.example/v1"
    bad_issues = _collect_config_issues(bad_cfg)
    assert any(i.field == "llm.default_provider" and i.severity == "blocking" for i in bad_issues)
    assert any(i.field == "llm.openai.base_url" and i.severity == "blocking" for i in bad_issues)

    # _is_codex_oauth_base_url rejects port / userinfo / ;params.
    assert _is_codex_oauth_base_url("https://chatgpt.com/backend-api")
    assert not _is_codex_oauth_base_url("https://chatgpt.com:8443/backend-api")
    assert not _is_codex_oauth_base_url("https://user:pass@chatgpt.com/backend-api")
    assert not _is_codex_oauth_base_url("https://chatgpt.com/backend-api;evil")


def test_posture_gate_enforce_readiness_handles_aware_and_naive_utc() -> None:
    cfg = Config()
    cfg.soul.posture_gate_mode = "enforce"
    old_aware = (datetime.now(UTC) - timedelta(days=20)).isoformat().replace("+00:00", "Z")
    old_naive = (datetime.now(UTC) - timedelta(days=20)).replace(tzinfo=None).isoformat()
    recent_aware = (datetime.now(UTC) - timedelta(days=2)).isoformat()

    assert (
        posture_gate_enforce_readiness_issue(
            cfg, earliest_valid_at=old_aware, valid_count_14d=15, valid_count_7d=3
        )
        is None
    )
    assert (
        posture_gate_enforce_readiness_issue(
            cfg, earliest_valid_at=old_naive, valid_count_14d=15, valid_count_7d=3
        )
        is None
    )
    issue = posture_gate_enforce_readiness_issue(
        cfg, earliest_valid_at=recent_aware, valid_count_14d=15, valid_count_7d=3
    )
    assert issue is not None and issue.severity == "blocking"


# ---------------------------------------------------------------------------
# [P1] OllamaProvider Rule #1, transport wrapping, no nested retries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_provider_trust_env_false_and_wraps_transport_error_for_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = OllamaProvider(model="qwen2.5:7b", num_ctx=4096)
    assert provider._trust_env is False
    assert provider._MAX_RETRIES == 1

    calls = 0

    class _FailingClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            assert kwargs.get("trust_env") is False

        async def __aenter__(self) -> _FailingClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def post(self, url: str, *, json: dict[str, Any]) -> Any:
            nonlocal calls
            calls += 1
            raise httpx.ConnectError("connection refused")

    async def _no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(httpx, "AsyncClient", _FailingClient)
    monkeypatch.setattr("openbiliclaw.llm.ollama_provider.asyncio.sleep", _no_sleep)

    class _Backup(LLMProvider):
        @property
        def name(self) -> str:
            return "backup"

        async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> LLMResponse:
            return LLMResponse(content="fallback-ok", model="b", provider="backup")

    registry = LLMRegistry()
    registry.register(provider, default=True)
    registry.register(_Backup())
    registry.fallback_provider = "backup"

    resp = await registry.complete([{"role": "user", "content": "hi"}])
    assert resp.content == "fallback-ok"
    assert calls == OllamaProvider._OLLAMA_MAX_RETRIES
    await registry.aclose()


# ---------------------------------------------------------------------------
# [P1] GeminiProvider & _maybe_gemini_provider
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gemini_base_url_status_parsing_thoughts_tokens_and_list_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.llm.gemini_provider as gp

    captured_http_options: dict[str, Any] = {}

    class _FakeClient:
        def __init__(self, *, api_key: str, http_options: dict[str, Any]) -> None:
            captured_http_options.update(http_options)
            self.closed = False

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(gp, "genai", SimpleNamespace(Client=_FakeClient))
    monkeypatch.setattr(
        gp,
        "types",
        SimpleNamespace(
            GenerateContentConfig=lambda **kw: kw,
            AutomaticFunctionCallingConfig=lambda **kw: kw,
            ThinkingConfig=lambda **kw: kw,
        ),
    )

    cfg = Config()
    cfg.llm.gemini.api_key = "gem-key"
    cfg.llm.gemini.base_url = "https://my-gemini-relay.example"
    provider = _maybe_gemini_provider(cfg, {})
    assert isinstance(provider, GeminiProvider)
    assert provider.base_url == "https://my-gemini-relay.example"
    assert captured_http_options["base_url"] == "https://my-gemini-relay.example/"

    # Non-numeric status_code must not raise ValueError.
    weird_exc = RuntimeError("bad arg")
    weird_exc.code = "INVALID_ARGUMENT"  # type: ignore[attr-defined]
    mapped = provider._map_error(weird_exc)
    assert isinstance(mapped, LLMProviderError)

    # Multimodal list content does not crash _render_messages.
    rendered = provider._render_messages(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}},
                ],
            }
        ]
    )
    assert "describe" in rendered
    assert "base64" not in rendered

    # thoughts_token_count is included in completion_tokens.
    async def fake_retry(**kwargs: Any) -> Any:
        return SimpleNamespace(
            text="answer",
            model_version="gemini-2.5-flash",
            usage_metadata=SimpleNamespace(
                prompt_token_count=100,
                candidates_token_count=40,
                thoughts_token_count=60,
                total_token_count=200,
                cached_content_token_count=0,
            ),
        )

    monkeypatch.setattr(provider, "_request_with_retry", fake_retry)
    resp = await provider.complete([{"role": "user", "content": "hi"}])
    assert resp.usage is not None
    assert resp.usage["completion_tokens"] == 100
    await provider.aclose()


# ---------------------------------------------------------------------------
# [P1] EmbeddingCache thread safety, _access_bump cap, L1 eviction, isfinite,
#      cosine_similarity dim check, sponsored_embedding cache_max_bytes
# ---------------------------------------------------------------------------


def test_embedding_cache_thread_safety_and_access_bump_cap(tmp_path: Path) -> None:
    cache = EmbeddingCache(tmp_path / "emb.db", max_bytes=1024 * 1024)
    cache.initialize()
    cache._MAX_ACCESS_BUMP_ENTRIES = 16
    errors: list[Exception] = []

    for i in range(30):
        cache.put(f"k{i}", [float(i + 1), 1.0, 2.0, 3.0], model="m1")

    def reader(tid: int) -> None:
        try:
            for i in range(30):
                cache.get(f"k{(i + tid) % 30}", model="m1")
                cache.register_active_model(f"m{tid % 3}")
                if i % 10 == 0:
                    cache.stats()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=reader, args=(t,)) for t in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert len(cache._access_bump) <= 16
    cache.close()


@pytest.mark.asyncio
async def test_embedding_service_l1_eviction_isfinite_cosine_and_sponsored_budget(
    tmp_path: Path,
) -> None:
    # cosine_similarity checks dimension equality and finiteness.
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0, 0.0]) == 0.0
    assert cosine_similarity([float("nan"), 1.0], [1.0, 1.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0)

    cache = EmbeddingCache(tmp_path / "emb.db", max_bytes=50_000)
    cache.initialize()

    class _StubProvider:
        def __init__(self) -> None:
            self.closed = False

        async def embed(self, text: str, *, model: str = "") -> list[float]:
            if text == "nan":
                return [float("nan"), 1.0]
            if text == "inf":
                return [float("inf"), 1.0]
            return [1.0, 0.5]

        async def aclose(self) -> None:
            self.closed = True

    provider = _StubProvider()
    svc = EmbeddingService(provider, model="test-m", cache_size=2, persistent_cache=cache)
    # prepare_for_runtime did NOT clobber cache's max_bytes=50_000 with 0.
    assert cache._max_bytes == 50_000

    # NaN / Inf are rejected and never written to L1 or L2.
    assert await svc.embed("nan") == []
    assert await svc.embed("inf") == []
    assert cache.count() == 0

    # L2 backfill obeys L1 cache_size=2.
    for key in ("a", "b", "c", "d"):
        cache.put(key, [1.0, 0.0], model=svc.cache_model_namespace)
    for key in ("a", "b", "c", "d"):
        assert svc.lookup_cached(key) == [1.0, 0.0]
    assert len(svc._l1_cache) <= 2

    await svc.aclose()
    assert provider.closed is True

    # build_sponsored_embedding_service forwards cache_max_bytes.
    cfg = Config(data_dir=str(tmp_path / "data"))
    cfg.llm.embedding.cache_max_bytes = 123_456
    sponsored_svc = build_sponsored_embedding_service(cfg)
    assert sponsored_svc.l2_cache is not None
    assert sponsored_svc.l2_cache._max_bytes == 123_456
    await sponsored_svc.aclose()


# ---------------------------------------------------------------------------
# [P1] Multimodal routing, empty choices guard, stream aclosing, aclose()
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multimodal_routing_guards_responses_and_codex_and_bypass_background() -> None:
    registry = LLMRegistry()
    resp_provider = OpenAIProvider(api_key="sk-x", model="gpt-4o", api_flavor="responses")
    codex_provider = CodexChatGPTProvider(access_token="tok", account_id="acc", model="gpt-5.4")
    chat_vision = OpenAIProvider(api_key="sk-x", model="gpt-4o", api_flavor="chat_completions")

    registry.register(resp_provider, name="resp_inst", provider_type="openai")
    registry.register(codex_provider, name="codex_inst", provider_type="openai")
    registry.register(chat_vision, name="vision_inst", provider_type="openai")

    svc = LLMService(registry=registry, memory=None)
    registry._default = "resp_inst"
    assert svc.supports_image_input() is False
    registry._default = "codex_inst"
    assert svc.supports_image_input() is False
    registry._default = "vision_inst"
    assert svc.supports_image_input() is True

    # CodexChatGPTProvider._build_request_body must NOT str() Base64 image lists.
    body = codex_provider._build_request_body(
        [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "return json"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,SECRETIMG"}},
                ],
            },
        ],
        effective_model="gpt-5.4",
        max_tokens=1024,
        json_mode=True,
        reasoning_effort="",
    )
    rendered_text = body["input"][0]["content"][0]["text"]
    assert "return json" in rendered_text
    assert "SECRETIMG" not in rendered_text

    # OpenAIProvider._complete_via_responses handles list content without AttributeError.
    captured_resp_kwargs: dict[str, Any] = {}

    async def fake_responses(kw: dict[str, Any]) -> Any:
        captured_resp_kwargs.update(kw)
        return SimpleNamespace(
            output_text='{"ok": true}', model="gpt-4o", usage=None, status="completed"
        )

    resp_provider._responses_request_dropping_rejected_temperature = fake_responses  # type: ignore[method-assign]
    r = await resp_provider.complete(
        [
            {
                "role": "user",
                "content": [  # type: ignore[dict-item]
                    {"type": "text", "text": "check"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,XYZ"}},
                ],
            }
        ],
        json_mode=True,
    )
    assert r.content == '{"ok": true}'

    # complete_multimodal_structured_task honors background_admission_bypass.
    seen_bypass: list[bool] = []
    orig_slot = svc._provider_slot

    def spy_slot(*, caller: str = "", bypass_background: bool = False) -> Any:
        seen_bypass.append(bypass_background)
        return orig_slot(caller=caller, bypass_background=bypass_background)

    svc._provider_slot = spy_slot  # type: ignore[method-assign]
    chat_vision._chat_request_with_temperature_compat = lambda **kw: asyncio.sleep(  # type: ignore[method-assign]
        0,
        result=SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content='{"ok":1}'), finish_reason="stop")
            ],
            model="gpt-4o",
            usage=None,
        ),
    )
    with _background_admission_bypass():
        res = await svc.complete_multimodal_structured_task(
            system_instruction="sys",
            user_input="u",
            image_inputs=[{"content_id": "1", "data_url": "data:image/jpeg;base64,AA=="}],
            caller="discovery.evaluate_batch",
        )
    assert res.content == '{"ok":1}'
    assert seen_bypass == [True]
    await svc.aclose()


@pytest.mark.asyncio
async def test_openai_empty_choices_raises_llm_response_error_and_stream_closes() -> None:
    provider = OpenAIProvider(api_key="sk-x", model="gpt-4o")

    async def empty_choices(**kwargs: Any) -> Any:
        return SimpleNamespace(choices=[], model="gpt-4o", usage=None)

    provider._chat_request_with_temperature_compat = empty_choices  # type: ignore[method-assign]
    with pytest.raises(LLMResponseError, match="empty choices"):
        await provider.complete([{"role": "user", "content": "hi"}])

    closed = False

    class _StreamingProvider(LLMProvider):
        @property
        def name(self) -> str:
            return "streamer"

        async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> LLMResponse:
            return LLMResponse(content="x", model="m", provider="streamer")

        async def stream_complete(self, messages: list[dict[str, str]], **kwargs: Any) -> Any:
            nonlocal closed
            try:
                yield LLMStreamChunk(delta="first")
                yield LLMStreamChunk(delta="second")
                yield LLMStreamChunk(
                    response=LLMResponse(content="firstsecond", model="m", provider="streamer")
                )
            finally:
                closed = True

    reg = LLMRegistry()
    reg.register(_StreamingProvider(), default=True)
    gen = reg.stream_complete([{"role": "user", "content": "hi"}])
    chunk = await anext(gen)
    assert chunk.delta == "first"
    await gen.aclose()
    assert closed is True
    await provider.aclose()
    await reg.aclose()


# ---------------------------------------------------------------------------
# [P1] json_utils, RefillAdmissionSemaphore, Sponsored 6 broken links, published_time
# ---------------------------------------------------------------------------


def test_json_utils_case_insensitive_fence_and_string_aware_salvage() -> None:
    assert strip_json_fences('```JSON\n{"a": 1}\n```').strip() == '{"a": 1}'

    # Truncated inside a string containing commas must preserve prior valid keys!
    salvaged = parse_llm_json_tolerant('{"a": 1, "b": "hello, world')
    assert salvaged == {"a": 1}

    # Truncated array element must NOT fabricate a trailing empty {} item!
    salvaged_arr = parse_llm_json_tolerant('[{"id": 1}, {"id": "cut')
    assert salvaged_arr == [{"id": 1}]


@pytest.mark.asyncio
async def test_refill_semaphore_arms_starvation_timer_when_transitioning_to_empty() -> None:
    sem = RefillAdmissionSemaphore(1)
    sem.update_inventory(InventoryPriorityState.REFILL)
    # Hold the sole slot so maintenance waiter queues while inventory is REFILL.
    await sem.acquire(LLMTrafficClass.REFILL_SUPPLY, priority=0)
    waiter = asyncio.create_task(sem.acquire(LLMTrafficClass.MAINTENANCE, priority=10))
    await asyncio.sleep(0)
    assert sem.waiting_maintenance == 1
    assert sem._starvation_timer is None

    # Now inventory drops to EMPTY while maintenance is already waiting!
    sem.update_inventory(InventoryPriorityState.EMPTY)
    assert sem._starvation_timer is not None

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    sem.release(LLMTrafficClass.REFILL_SUPPLY)
    sem._cancel_starvation_timer()


@pytest.mark.asyncio
async def test_sponsored_six_broken_links(tmp_path: Path) -> None:
    # 1. Ceiling violation maps to SponsoredRequestTooLargeError (fallback_allowed=True).
    provider = SponsoredProvider(["unused"], registry=approved_registry())
    contract = provider._resolve_contract(caller="", task_id="llm.text", contract_version=3)
    too_many_msgs = {
        "messages": [{"role": "user", "content": "hi"}] * 129,
        "temperature": 0.5,
        "max_tokens": 128,
        "reasoning_effort": "",
        "caller": "test",
    }
    with pytest.raises(SponsoredRequestTooLargeError) as exc_info:
        provider._serialize_payload(too_many_msgs, contract)
    assert is_fallback_allowed(exc_info.value) is True

    # 2. sponsored_tools.tool_messages tolerates malformed JSON arguments string.
    canonical, _ = tool_messages(
        [
            {"role": "user", "content": "go"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "function": {"name": "search", "arguments": "{broken json"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "name": "search", "content": "ok"},
        ],
        [{"type": "function", "function": {"name": "search", "parameters": {}}}],
    )
    assert any('"_raw": "{broken json"' in msg["content"] for msg in canonical)

    # 3. SponsoredChatAdapter maps QUOTA_EXCEEDED / BALANCE_LOW to LLMRateLimitError.
    for err in (SponsoredQuotaExceededError("q"), SponsoredBalanceLowError("b")):
        with pytest.raises(LLMRateLimitError):
            SponsoredChatAdapter._raise(err)

    # 4. sponsored_status normalizes relay_url with trailing slash.
    cfg = Config(data_dir=str(tmp_path))
    cfg.llm.sponsored = SponsoredRuntimeSettings(enabled=True, relay_url="https://relay.example/")
    configure_status_directory(cfg.data_path)
    try:
        record_sponsored_outcome(
            ["relay", "https://relay.example"], capability="chat", code="QUOTA_EXCEEDED"
        )
        status = sponsored_status(cfg)
        assert any(n["code"] == "QUOTA_EXCEEDED" for n in status["notices"])
    finally:
        configure_status_directory(None)

    # 5. RelayDeniedError inherits from LLMProviderError (and ValueError).
    err_denied = RelayDeniedError("bad device key")
    assert isinstance(err_denied, LLMProviderError)
    assert isinstance(err_denied, ValueError)

    # 6. LLMService.aclose() does NOT tear down process-shared sponsored pool.
    install_sponsored_settings(
        SponsoredRuntimeSettings(enabled=True, relay_url="https://relay.example"),
        data_path=tmp_path,
    )
    try:
        shared = shared_sponsored_provider()
        assert shared is not None
        svc = LLMService(registry=LLMRegistry(), memory=None, sponsored_provider=shared)
        await svc.aclose()
        assert shared_sponsored_provider() is shared
        assert isinstance(shared, SponsoredRelayProvider)
        assert not shared._http.is_closed
    finally:
        await close_shared_provider()
        reset_sponsored_settings()


def test_published_time_supports_iso_date_and_rejects_zero() -> None:
    assert normalize_published_time("2024-05-01").published_at == "2024-05-01T00:00:00Z"
    assert normalize_published_time("20240501").published_at == "2024-05-01T00:00:00Z"
    assert normalize_published_time(0).published_at == ""
    assert normalize_published_time(0.0).published_at == ""
    assert normalize_published_time("0").published_at == ""
    assert normalize_published_time(-100).published_at == ""
