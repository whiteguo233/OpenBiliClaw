"""A failed free-model date contract is corrected once without changing relevance."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from openbiliclaw.discovery.engine import (
    ContentDiscoveryEngine,
    DiscoveredContent,
    DiscoveryConcurrencyController,
)
from openbiliclaw.llm.base import LLMRateLimitError, LLMResponse
from openbiliclaw.soul.profile import SoulProfile


def _temporal(**changes: Any) -> dict[str, Any]:
    return {
        "temporal_class": "evergreen",
        "temporal_confidence": 0.9,
        "temporal_reason": "基础原理不依赖具体日期",
        "temporal_validity_mode": "none",
        "temporal_valid_until": "",
        "temporal_scope": "none",
        "temporal_evidence": "",
        "temporal_state": "unknown",
        **changes,
    }


async def test_peer_rate_limit_defers_temporal_repair_without_caching_incomplete_evidence() -> None:
    release = asyncio.Event()
    callers: list[str] = []

    class Service:
        async def complete_structured_task(self, *, caller: str, **kwargs: Any) -> LLMResponse:
            callers.append(caller)
            time_fields = _temporal()
            if len(callers) == 1:
                await release.wait()
                time_fields = _temporal(temporal_state="active")
            elif len(callers) == 2:
                release.set()
                raise LLMRateLimitError("429 rate limit")
            row = {"id": "0", "score": 0.82, "reason": "符合兴趣", **time_fields}
            return LLMResponse(content=json.dumps([row]), provider="sponsored")

    engine = ContentDiscoveryEngine(llm_service=Service())
    items = [
        DiscoveredContent(bvid=f"BVtime{i}", title=title, source_strategy="search")
        for i, title in enumerate(["借用原理", "泛型设计"])
    ]
    async with asyncio.timeout(15):
        with pytest.raises(LLMRateLimitError):
            await engine.evaluate_content_batch(items, SoulProfile(), batch_size=1)
        assert callers == ["discovery.evaluate_batch"] * 2
        scores = await engine.evaluate_content_batch(items, SoulProfile(), batch_size=1)
    assert callers == ["discovery.evaluate_batch"] * 4
    assert scores == [0.82, 0.82]
    assert all(item.temporal_evidence_complete for item in items)


async def test_queued_repair_keeps_verified_items_from_the_same_response() -> None:
    callers: list[str] = []

    class Service:
        async def complete_structured_task(self, *, caller: str, **kwargs: Any) -> LLMResponse:
            callers.append(caller)
            if len(callers) == 2:
                raise LLMRateLimitError("429 rate limit")
            rows = [
                {"id": str(i), "score": 0.8, "reason": "符合兴趣", **_temporal()} for i in range(2)
            ]
            if len(callers) == 1:
                await asyncio.sleep(0)  # Another evaluation queues ahead of the repair.
                rows[0]["temporal_state"] = "active"
            return LLMResponse(content=json.dumps(rows), provider="sponsored")

    engine = ContentDiscoveryEngine(
        llm_service=Service(),
        concurrency=DiscoveryConcurrencyController(llm_evaluation_concurrency=1),
    )
    items = [
        DiscoveredContent(bvid=f"BVwait{i}", title=title, source_strategy="search")
        for i, title in enumerate(["借用原理", "泛型设计", "对象生命周期"])
    ]
    async with asyncio.timeout(15):
        with pytest.raises(LLMRateLimitError):
            await engine.evaluate_content_batch(items, SoulProfile(), batch_size=2)
        assert callers == ["discovery.evaluate_batch"] * 2
        scores = await engine.evaluate_content_batch(items, SoulProfile(), batch_size=2)
    assert callers == ["discovery.evaluate_batch"] * 3
    assert scores == [0.8] * 3
    assert all(item.temporal_evidence_complete for item in items)


@pytest.mark.parametrize("bad_repair", [False, True])
async def test_temporal_correction_is_bounded_grounded_and_preserves_scores(
    bad_repair: bool,
) -> None:
    class Service:
        calls: list[dict[str, Any]] = []

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                result = [
                    {
                        "bvid": "BVdate",
                        "score": 0.82,
                        "reason": "符合兴趣",
                        "topic_group": "编程",
                        "style_key": "deep_focus",
                        "franchise_key": "",
                        **_temporal(temporal_state="active"),
                    }
                ]
            elif bad_repair:
                # The foreign deadline isn't in the source; never accept it.
                result = [
                    {
                        "id": "0",
                        "score": 0.0,
                        **_temporal(
                            temporal_class="current",
                            temporal_validity_mode="explicit_deadline",
                            temporal_scope="core",
                            temporal_evidence="报名截止2026-11-01T10:00:00+08:00",
                            temporal_valid_until="2026-11-01T10:00:00+08:00",
                        ),
                    }
                ]
            else:
                result = [{"id": "0", **_temporal()}]
            return LLMResponse(content=json.dumps({"results": result}), provider="sponsored")

    service = Service()
    engine = ContentDiscoveryEngine(llm_service=service)
    item = DiscoveredContent(bvid="BVdate", title="Rust 借用原理", source_strategy="search")
    scores = await engine._evaluate_batch_once([item], SoulProfile(), normal_cache_enabled=False)
    assert scores == [0.82] and item.relevance_reason == "符合兴趣"
    assert len(service.calls) == 2
    assert service.calls[1]["caller"] == "discovery.temporal_repair"
    assert item.temporal_class == ("unknown" if bad_repair else "evergreen")
    assert not item.temporal_valid_until
    assert item.temporal_evidence_complete is not bad_repair


@pytest.mark.parametrize("has_timestamp", [False, True])
async def test_sparse_temporal_repair_uses_only_visible_fields(has_timestamp: bool) -> None:
    deadline = "报名截止 2026-11-01T18:00:00+08:00"

    class Service:
        calls: list[dict[str, Any]] = []

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            self.calls.append(kwargs)
            if len(self.calls) == 1:
                row = {"id": "0", "score": 0.81, "reason": "报名相关", **_temporal()}
            else:
                row = {
                    "id": "0",
                    **_temporal(
                        temporal_class="current",
                        temporal_validity_mode="explicit_deadline",
                        temporal_valid_until="2026-11-01T18:00:00+08:00",
                        temporal_scope="core",
                        temporal_evidence=deadline,
                    ),
                }
            return LLMResponse(content=json.dumps({"results": [row]}), provider="sponsored")

    service = Service()
    engine = ContentDiscoveryEngine(llm_service=service)
    item = DiscoveredContent(
        bvid="BVdeadline",
        title="报\x00名入口",
        description="报名入口",
        published_at="2026-10-01T10:00:00Z" if has_timestamp else "",
        published_label=deadline,
    )
    assert await engine._evaluate_batch_once([item], SoulProfile()) == [0.81]
    if has_timestamp:
        # Published labels are absent from the canonical batch in this case.
        assert len(service.calls) == 1
        assert item.temporal_class == "evergreen"
        assert not item.temporal_valid_until
    else:
        assert len(service.calls) == 2
        assert json.loads(service.calls[1]["user_input"])["items"] == [
            {"id": "0", "title": "报名入口", "published_label": deadline}
        ]
        assert item.temporal_valid_until == "2026-11-01T10:00:00Z"
    assert item.published_label == deadline


@pytest.mark.parametrize("initial_mode", ["none", "freshness_only"])
async def test_missed_source_deadline_is_repaired_without_expiring_other_items(
    initial_mode: str,
) -> None:
    class Service:
        calls: int = 0

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                results = [
                    {
                        "bvid": "BVdeadline",
                        "score": 0.81,
                        "reason": "报名相关",
                        **_temporal(
                            temporal_validity_mode=initial_mode,
                            temporal_scope="hook" if initial_mode == "freshness_only" else "none",
                            temporal_evidence="报名入口"
                            if initial_mode == "freshness_only"
                            else "",
                        ),
                    }
                ]
            else:
                results = [
                    {
                        "id": "0",
                        **_temporal(
                            temporal_class="current",
                            temporal_validity_mode="explicit_deadline",
                            temporal_valid_until="2026-11-01T18:00:00+08:00",
                            temporal_scope="core",
                            temporal_state="expired",
                            temporal_evidence="报名截止 2026-11-01T18:00:00+08:00",
                        ),
                    }
                ]
            return LLMResponse(content=json.dumps({"results": results}), provider="sponsored")

    service = Service()
    engine = ContentDiscoveryEngine(llm_service=service)
    item = DiscoveredContent(
        bvid="BVdeadline",
        title="报名入口",
        source_strategy="search",
        description="报名截止 2026-11-01T18:00:00+08:00",
    )
    scores = await engine._evaluate_batch_once([item], SoulProfile(), normal_cache_enabled=False)
    assert scores == [0.81]
    assert service.calls == 2
    assert item.temporal_valid_until == "2026-11-01T10:00:00Z"
    assert item.temporal_evidence_complete
    assert item.temporal_state == "unknown"  # Expiry belongs to the clock, not model state.
