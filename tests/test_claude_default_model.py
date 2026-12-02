"""The default Claude model must be one live value on every surface.

``claude-sonnet-4-20250514`` (Claude Sonnet 4) reached end of life on
2026-10-14 and every request to it fails. It used to be three defaults at
once — ``ClaudeProvider.__init__``, the registry fallback for an empty
``[llm.claude].model``, and the desktop settings page — while the extension
popup, the CLI and both install wizards offered ``claude-sonnet-4-6``. One
feature, two different answers, and only one of them dead.

This guard keeps the six surfaces and the config doc pinned to whatever the
provider ships as its default.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openbiliclaw.config import Config, LLMConfig, LLMProviderConfig
from openbiliclaw.llm.claude_provider import ClaudeProvider
from openbiliclaw.llm.registry import build_llm_registry

ROOT = Path(__file__).resolve().parents[1]

DEFAULT = ClaudeProvider(api_key="test-key")._model

# (label, file, regex capturing that surface's default model literal)
SURFACES: tuple[tuple[str, str, str], ...] = (
    (
        "registry fallback",
        "src/openbiliclaw/llm/registry.py",
        r'config\.llm\.claude\.model or "([^"]+)"',
    ),
    (
        "cli preset",
        "src/openbiliclaw/cli.py",
        r'"claude": \{"base_url": "", "model": "([^"]+)"\}',
    ),
    (
        "desktop settings",
        "src/openbiliclaw/web/desktop/assets/js/app.js",
        r'claude: \{ model: "([^"]+)"',
    ),
    (
        "setup wizard",
        "src/openbiliclaw/web/setup/index.html",
        r'claude: "([^"]+)"',
    ),
    (
        "extension popup",
        "extension/popup/popup.js",
        r'claude: \{ model: "([^"]+)"',
    ),
    (
        "agent install wizard",
        "scripts/agent_bootstrap.py",
        r'\("claude", "Claude 官方", "([^"]+)"\)',
    ),
)


def test_provider_default_is_current_sonnet() -> None:
    assert DEFAULT == "claude-sonnet-5-5"


def test_registry_falls_back_to_the_provider_default() -> None:
    """An empty ``[llm.claude].model`` must not resurrect a retired default."""
    config = Config(
        llm=LLMConfig(
            default_provider="claude",
            claude=LLMProviderConfig(api_key="sk-ant-test"),
        )
    )

    provider = build_llm_registry(config).get("claude")

    assert provider._model == DEFAULT


@pytest.mark.parametrize(
    ("label", "relative_path", "pattern"),
    SURFACES,
    ids=[surface[0] for surface in SURFACES],
)
def test_every_surface_uses_the_same_default(
    label: str,
    relative_path: str,
    pattern: str,
) -> None:
    text = (ROOT / relative_path).read_text(encoding="utf-8")
    matches = re.findall(pattern, text)

    assert matches, f"{label}: default literal not found in {relative_path}"
    assert set(matches) == {DEFAULT}, f"{label}: {sorted(set(matches))} != {DEFAULT}"


def test_config_doc_default_matches_the_provider() -> None:
    text = (ROOT / "docs/modules/config.md").read_text(encoding="utf-8")
    section = re.search(
        r'#### Claude（`provider_type = "claude"`）(.*?)\n#### ',
        text,
        re.DOTALL,
    )
    assert section is not None, "docs/modules/config.md lost the Claude section"

    row = re.search(r'\| `model` \| string \| `"([^"]+)"` \|', section.group(1))
    assert row is not None, "the Claude section lost its `model` row"
    assert row.group(1) == DEFAULT
