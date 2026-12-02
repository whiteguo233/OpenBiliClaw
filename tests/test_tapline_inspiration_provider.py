"""Tapline grounding through the maintained configuration and provider factory."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING

import httpx
import pytest

from openbiliclaw import network
from openbiliclaw.config import DiscoveryConfig, load_config
from openbiliclaw.discovery.inspiration import ExaPreviewItem
from openbiliclaw.discovery.inspiration_backends import (
    EXTERNAL_INSPIRATION_SEARCH_BACKENDS,
    normalize_inspiration_search_backends,
)
from openbiliclaw.discovery.inspiration_provider import (
    FallbackInspirationSearchProvider,
    InspirationGroundingKeys,
    TaplineInspirationProvider,
    build_inspiration_search_provider,
    parse_tapline_search_payload,
)

if TYPE_CHECKING:
    from pathlib import Path


def _route_through(monkeypatch: pytest.MonkeyPatch, handler: object) -> list[dict[str, object]]:
    """Serve the provider's real ``[network]`` routing path from a mock transport."""

    observed: list[dict[str, object]] = []

    def outbound() -> dict[str, object]:
        kwargs: dict[str, object] = {"trust_env": False}
        observed.append(dict(kwargs))
        kwargs["transport"] = httpx.MockTransport(handler)  # type: ignore[arg-type]
        return kwargs

    monkeypatch.setattr(network, "outbound_httpx_kwargs", outbound)
    return observed


async def test_config_factory_keyed_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAPLINE_API_KEY", raising=False)
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[discovery]\ninspiration_search_backends = ["tapline"]\n'
        'tapline_api_key = "test-tapline-key"\n'
    )
    config = load_config(config_path, consult_environment=False)
    assert "tapline" not in DiscoveryConfig().inspiration_search_backends
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "asyncio ...",
                        "full_title": "asyncio — Asynchronous I/O",
                        "url": "https://docs.python.org/3/library/asyncio.html",
                        "description": "<strong>asyncio</strong> is a library",
                    },
                    {"title": "No URL", "url": "", "description": "dropped"},
                    {"title": "Second", "url": "https://example.test/2", "description": ""},
                ]
            },
        )

    observed = _route_through(monkeypatch, handler)
    provider = build_inspiration_search_provider(
        config.discovery.inspiration_search_backends,
        grounding_keys=InspirationGroundingKeys.from_discovery_config(config.discovery),
    )
    assert isinstance(provider, FallbackInspirationSearchProvider)
    assert [inner.backend_alias for inner in provider.providers] == ["tapline"]
    assert observed == [{"trust_env": False}]

    items = await provider.search("python async tutorial", limit=1)
    assert provider.last_search_provider == "tapline"

    assert len(seen) == 1
    request = seen[0]
    assert request.method == "GET"
    assert request.url.host == "api.tapline.sh"
    assert request.url.path == "/v1/brave-search/search"
    assert request.url.params["query"] == "python async tutorial"
    assert request.headers["x-api-key"] == "test-tapline-key"
    assert request.headers["user-agent"] == "OpenBiliClaw (Tapline grounding)"
    assert items == [
        ExaPreviewItem(
            title="asyncio — Asynchronous I/O",
            url="https://docs.python.org/3/library/asyncio.html",
            highlights=("asyncio is a library",),
        )
    ]


def test_backend_is_skipped_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAPLINE_API_KEY", raising=False)

    keys = InspirationGroundingKeys.from_discovery_config(SimpleNamespace())

    assert keys.tapline == ""
    assert build_inspiration_search_provider(["tapline"], grounding_keys=keys) is None


def test_environment_key_is_used_when_config_key_is_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAPLINE_API_KEY", "env-key")

    from_env = InspirationGroundingKeys.from_discovery_config(SimpleNamespace(tapline_api_key=""))
    from_config = InspirationGroundingKeys.from_discovery_config(
        SimpleNamespace(tapline_api_key="config-key")
    )

    assert from_env.tapline == "env-key"
    assert from_config.tapline == "config-key"
    provider = build_inspiration_search_provider(["tapline"], grounding_keys=from_env)
    assert isinstance(provider, FallbackInspirationSearchProvider)
    assert [inner.backend_alias for inner in provider.providers] == ["tapline"]


def test_backend_name_is_opt_in_and_serves_external_recall() -> None:
    assert normalize_inspiration_search_backends(["Tapline"]) == ("tapline",)
    assert "tapline" not in normalize_inspiration_search_backends(None)
    assert "tapline" in EXTERNAL_INSPIRATION_SEARCH_BACKENDS


def test_parse_tapline_search_payload() -> None:
    payload = {
        "results": [
            {"full_title": "", "title": "Fallback", "url": "https://example.test/a"},
            {"title": "<b>Tagged</b>", "url": "https://example.test/b", "description": "x &amp; y"},
            {"title": "", "url": "https://example.test/no-title"},
            "not-a-dict",
        ]
    }

    assert parse_tapline_search_payload(payload) == [
        ExaPreviewItem(title="Fallback", url="https://example.test/a"),
        ExaPreviewItem(title="Tagged", url="https://example.test/b", highlights=("x & y",)),
    ]
    assert parse_tapline_search_payload(json.dumps({"results": payload["results"][:1]})) == [
        ExaPreviewItem(title="Fallback", url="https://example.test/a")
    ]
    assert parse_tapline_search_payload("not json") == []
    assert parse_tapline_search_payload({"results": "invalid"}) == []


@pytest.mark.parametrize("failure", ["unauthorized", "no_credits", "rate_limited", "server"])
async def test_failure_uses_existing_fallback(failure: str) -> None:
    status = {"unauthorized": 401, "no_credits": 402, "rate_limited": 429, "server": 503}[failure]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status)

    class Backup:
        def begin_stage(self) -> None:
            pass

        async def search(self, query: str, *, limit: int) -> list[ExaPreviewItem]:
            return [ExaPreviewItem(title="Backup", url="https://example.com", highlights=())]

    provider = TaplineInspirationProvider(api_key="k", transport=httpx.MockTransport(handler))
    chain = FallbackInspirationSearchProvider([provider, Backup()])

    assert (await chain.search("query", limit=1))[0].title == "Backup"


async def test_blank_query_does_not_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("empty query must not request")

    provider = TaplineInspirationProvider(api_key="k", transport=httpx.MockTransport(handler))

    assert await provider.search(" ", limit=3) == []
