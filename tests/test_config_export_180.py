"""Exercise the opt-in rollback copy using v0.3.180's strict scheduler schema."""

from __future__ import annotations

import os
import tomllib
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from openbiliclaw import cli, config

if TYPE_CHECKING:
    from pathlib import Path

_EXPORT = ["config-export-legacy", "--target-version", "0.3.180"]


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(cli, "_initialize_logging", lambda log_level_override=None: None)
    path = tmp_path / "config.toml"
    cfg = config.Config()
    cfg.llm.default_provider = "ollama"
    cfg.llm.ollama.model = "local-model"
    cfg.llm.ollama.num_ctx = 8192
    cfg.scheduler.trending_refresh_minutes = 180
    cfg.scheduler.explore_refresh_minutes = 61
    cfg.scheduler.pool_source_shares.update(bilibili=7, weibo=8)
    cfg.scheduler.feedback_batch_threshold = 17
    cfg.scheduler.profile_consolidation_enabled = False
    cfg.scheduler.daily_budget_cny = 5.5
    cfg.api.auth.trust_loopback = False
    cfg.api.auth.allowed_bearer_origins = ["https://example.org"]
    cfg.sources.github.access_token = "fake-unsupported-platform-token"
    config.save_config(cfg, path)
    return path


def test_targeted_copy_preserves_units_and_known_fields_only(source: Path) -> None:
    original = source.read_bytes()
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert result.exit_code == 0, result.output
    assert "0.3.180" in result.output and "预算" in result.output
    assert source.read_bytes() == original
    assert not list(source.parent.glob("*.bak"))
    target = source.with_name("config.legacy.toml")
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    text = target.read_text(encoding="utf-8")
    assert "fake-unsupported-platform-token" not in text
    data = tomllib.loads(text)
    assert data["api"]["auth"]["trust_loopback"] is False
    assert data["api"]["auth"]["allowed_bearer_origins"] == ["https://example.org"]
    assert data["llm"]["ollama"]["num_ctx"] == 8192
    scheduler = data["scheduler"]
    assert scheduler["trending_refresh_hours"] == 3
    assert scheduler["explore_refresh_hours"] == 2
    assert scheduler["pool_source_shares"]["bilibili"] == 7
    assert "weibo" not in scheduler["pool_source_shares"]
    assert scheduler["feedback_batch_threshold"] == 17
    assert scheduler["profile_consolidation_enabled"] is False
    assert scheduler.keys().isdisjoint(
        {
            "daily_budget_cny",
            "llm_budget_max_calls",
            "batch_platform_cap",
            "trending_refresh_minutes",
            "explore_refresh_minutes",
        }
    )
    assert config.load_config(target).scheduler.explore_refresh_minutes == 120


@pytest.mark.parametrize(
    "name",
    [
        "config.toml",
        "config.local.toml",
        "config.toml.bak",
        "config.toml.pre-llm-routing.bak",
    ],
)
def test_targeted_copy_never_replaces_active_files_or_backups(source: Path, name: str) -> None:
    target = source.with_name(name)
    if target != source:
        target.write_text("# keep this file\n", encoding="utf-8")
    before = target.read_bytes()
    result = CliRunner().invoke(cli.app, [*_EXPORT, "--output", str(target), "--force"])
    assert result.exit_code == 1
    assert target.read_bytes() == before


def test_targeted_copy_refuses_unsupported_provider_without_replacing_output(source: Path) -> None:
    cfg = config.load_config(source)
    cfg.llm.default_provider = "requesty"
    config.save_config(cfg, source)
    target = source.with_name("config.legacy.toml")
    target.write_bytes(b"original")
    result = CliRunner().invoke(cli.app, [*_EXPORT, "--force"])
    assert result.exit_code == 1
    assert "不支持当前聊天模型路由" in result.output
    assert target.read_bytes() == b"original"
    assert not list(source.parent.glob("*.tmp"))


def test_no_target_retains_modern_scheduler_and_unknown_target_is_rejected(source: Path) -> None:
    result = CliRunner().invoke(cli.app, [*_EXPORT[:-1], "0.3.179"])
    target = source.with_name("config.legacy.toml")
    assert result.exit_code == 1 and not target.exists()
    result = CliRunner().invoke(cli.app, ["config-export-legacy"])
    assert result.exit_code == 0, result.output
    scheduler = tomllib.loads(target.read_text(encoding="utf-8"))["scheduler"]
    assert scheduler["explore_refresh_minutes"] == 61
    assert scheduler["daily_budget_cny"] == 5.5


@pytest.mark.parametrize("content", [None, b"", b"[broken", b"\xff", b"scheduler = 1"])
def test_bad_or_missing_base_refuses_before_bootstrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes | None
) -> None:
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    source = tmp_path / "config.toml"
    template = tmp_path / "config.example.toml"
    template.write_text('[general]\nlanguage = "zh"\n', encoding="utf-8")
    monkeypatch.setenv("OPENBILICLAW_CONFIG_TEMPLATE", str(template))
    if content is not None:
        source.write_bytes(content)
    target = tmp_path / "config.legacy.toml"
    target.write_bytes(b"keep")
    result = CliRunner().invoke(cli.app, [*_EXPORT, "--force"])
    assert result.exit_code == 1 and "旧版配置导出失败" in result.output
    assert target.read_bytes() == b"keep"
    assert (source.read_bytes() if source.exists() else None) == content


def test_targeted_export_reads_only_base_toml(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = config.load_config(source)
    cfg.data_dir = "base-data"
    cfg.llm.openai.api_key = "base-credential"
    config.save_config(cfg, source)
    source.with_name("config.local.toml").write_text(
        '[llm.ollama]\nmodel = "overlay-model"\n', encoding="utf-8"
    )
    monkeypatch.setenv("OPENBILICLAW_LLM_OPENAI_API_KEY", "transient-key")
    monkeypatch.setenv("OPENBILICLAW_API_AUTH_TRUST_LOOPBACK", "true")
    monkeypatch.setenv("OPENBILICLAW_RUNTIME_DATA_DIR", "runtime-dir")
    monkeypatch.setenv("OPENBILICLAW_LLM_DEFAULT_PROVIDER", "requesty")
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert result.exit_code == 0, result.output
    text = source.with_name("config.legacy.toml").read_text(encoding="utf-8")
    assert "transient-key" not in text and "overlay-model" not in text
    data = tomllib.loads(text)
    assert data["general"]["data_dir"] == "base-data"
    assert data["llm"]["openai"]["api_key"] == "base-credential"
    assert data["llm"]["ollama"]["model"] == "local-model"
    assert data["api"]["auth"]["trust_loopback"] is False


@pytest.mark.parametrize("enabled", [False, True])
def test_unsupported_embedding_fallback_only_dropped_when_inactive(
    source: Path, enabled: bool
) -> None:
    cfg = config.load_config(source)
    cfg.llm.embedding.fallback_enabled = enabled
    cfg.llm.embedding.fallback_provider = "openrouter"
    config.save_config(cfg, source)
    result = CliRunner().invoke(cli.app, _EXPORT)
    target = source.with_name("config.legacy.toml")
    if enabled:
        assert result.exit_code == 1 and not target.exists()
    else:
        assert result.exit_code == 0, result.output
        exported = tomllib.loads(target.read_text(encoding="utf-8"))
        assert exported["llm"]["embedding"]["fallback_provider"] == ""
    assert config.load_config(source).llm.embedding.fallback_provider == "openrouter"


@pytest.mark.parametrize("route", ["switch", "global", "soul", "embedding", "unused"])
def test_free_model_cannot_be_silently_replaced_with_paid_route(source: Path, route: str) -> None:
    if route == "switch":
        text = """
[llm]
default_provider = "deepseek"
[llm.deepseek]
model = "deepseek-chat"
api_key = "test-credential"
[llm.sponsored]
enabled = true
fallback_to_user_provider = false
"""
    else:
        chain = '["free", "paid"]' if route == "global" else '["paid"]'
        text = f"""
[llm]
routing_version = 2
default_chain = {chain}
[llm.instances.paid]
provider_type = "deepseek"
model = "deepseek-chat"
api_key = "test-credential"
[llm.instances.free]
provider_type = "siliconflow_free"
model = "Qwen/Qwen3-8B"
"""
        if route == "soul":
            text += '[llm.routes.soul]\ninherit = false\nchain = ["free"]\n'
        if route == "embedding":
            text += '[llm.embedding]\nprovider = "siliconflow_free"\n'
    source.write_text(text, encoding="utf-8")
    target = source.with_name("config.legacy.toml")
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert source.read_text(encoding="utf-8") == text
    if route == "unused":
        assert result.exit_code == 0, result.output
        assert config.load_config(target).llm.default_provider == "deepseek"
    else:
        assert result.exit_code == 1 and not target.exists()
        assert "免费模型" in result.output and "付费模型" in result.output
        assert "test-credential" not in result.output


def test_targeted_copy_never_activates_unselected_search_services(source: Path) -> None:
    cfg = config.load_config(source)
    cfg.discovery.inspiration_search_enabled = True
    cfg.discovery.inspiration_search_backends = ("serply", "bing_rss")
    config.save_config(cfg, source)
    target = source.with_name("config.legacy.toml")
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert result.exit_code == 1 and "灵感搜索" in result.output
    assert not target.exists()

    cfg.discovery.inspiration_search_backends = ("you", "bing_rss", "local_cache")
    config.save_config(cfg, source)
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert result.exit_code == 0, result.output
    exported = tomllib.loads(target.read_text(encoding="utf-8"))
    assert exported["discovery"]["inspiration_search_backends"] == ["you", "local_cache"]


@pytest.mark.parametrize(
    "route",
    [
        'default_provider = "openai_compatible"\n[llm.openai_compatible]',
        'default_provider = "ollama"\nfallback_provider = "openai_compatible"\n'
        "[llm.openai_compatible]",
        'default_provider = "ollama"\n'
        '[llm.soul]\nprovider = "openai_compatible"\n[llm.openai_compatible]',
        'routing_version = 2\ndefault_chain = ["local"]\n'
        '[llm.instances.local]\nprovider_type = "openai_compatible"',
    ],
)
def test_legacy_180_keeps_selected_keyless_chat_routes_usable(source: Path, route: str) -> None:
    original = (
        f'[llm]\n{route}\nmodel = "local"\nbase_url = "http://127.0.0.1:8000/v1"\napi_key = ""\n'
    )
    source.write_text(original, encoding="utf-8")
    result = CliRunner().invoke(cli.app, _EXPORT)
    assert result.exit_code == 0, result.output
    data = tomllib.loads(source.with_name("config.legacy.toml").read_text(encoding="utf-8"))
    assert data["llm"]["openai_compatible"]["api_key"] == "not-needed"
    assert data["llm"]["openai_compatible"]["base_url"] == "http://127.0.0.1:8000/v1"
    assert source.read_text(encoding="utf-8") == original


def test_legacy_180_preserves_explicit_keys_and_unused_keyless_endpoint(source: Path) -> None:
    cfg = config.load_legacy_export_source(source)
    provider = cfg.llm.openai_compatible
    provider.base_url = "http://127.0.0.1:8000/v1"
    provider.model = "local"
    unused = tomllib.loads(config.render_legacy_180_export(cfg))
    assert not unused["llm"]["openai_compatible"].get("api_key")
    cfg.llm.default_provider = "openai_compatible"
    provider.api_key = "fixture-key"
    keyed = tomllib.loads(config.render_legacy_180_export(cfg))
    assert keyed["llm"]["openai_compatible"]["api_key"] == "fixture-key"
    provider.api_key = ""
    config.render_legacy_180_export(cfg)
    assert provider.api_key == ""


def test_legacy_180_missing_compatible_url_keeps_existing_export(source: Path) -> None:
    source.write_text('[llm]\ndefault_provider = "openai_compatible"\n', encoding="utf-8")
    target = source.with_name("config.legacy.toml")
    target.write_bytes(b"keep")
    result = CliRunner().invoke(cli.app, [*_EXPORT, "--force"])
    assert result.exit_code == 1 and "base_url" in result.output
    assert target.read_bytes() == b"keep"
