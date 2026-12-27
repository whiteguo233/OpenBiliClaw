"""Exercise automatic searches through their public discovery entry points."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from openbiliclaw.discovery.strategies.tiktok import TiktokSearchStrategy, TiktokTagStrategy
from openbiliclaw.discovery.strategies.youtube import YoutubeSearchStrategy
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile
from openbiliclaw.soul.profile_views import (
    set_topic_lifecycle_serialization,
    topic_lifecycle_serialization_enabled,
)


@dataclass
class _SearchRecorder:
    payload: str | None = None
    inputs: list[str] = field(default_factory=list)
    searches: list[str] = field(default_factory=list)

    async def complete_structured_task(self, *, user_input: str, **kwargs: object) -> LLMResponse:
        self.inputs.append(user_input)
        if self.payload is None:
            raise RuntimeError("offline")
        return LLMResponse(content=self.payload, provider="offline")

    async def search_videos(self, query: str, *, limit: int) -> list[Any]:
        self.searches.append(query)
        return []

    async def get_tag_videos(self, tag: str, *, limit: int) -> list[Any]:
        self.searches.append(tag)
        return []


def _strategy(kind: str, recorder: _SearchRecorder, count: int = 2) -> Any:
    if kind == "youtube":
        return YoutubeSearchStrategy(recorder, recorder, queries_per_run=count)
    if kind == "tag":
        return TiktokTagStrategy(recorder, recorder, tags_per_run=count)
    return TiktokSearchStrategy(recorder, recorder, keywords_per_run=count)


@pytest.mark.parametrize("kind", ["youtube", "search", "tag"])
async def test_automatic_queries_use_visible_evidence_before_falling_back(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name="旧领域", category="旧分类", state="archived")],
            disliked_topics=["促销"],
        )
    )
    recorder = _SearchRecorder()
    strategy = _strategy(kind, recorder)
    before = topic_lifecycle_serialization_enabled()
    try:
        set_topic_lifecycle_serialization(True)
        await strategy.discover(profile)
        assert recorder.inputs == recorder.searches == []

        profile.deep_needs = ["认识身边的植物"]
        recorder.payload = json.dumps(dict.fromkeys(["queries", "tags", "keywords"], ["园艺"]))
        await strategy.discover(profile)
        assert recorder.searches == ["园艺"]
        assert "旧领域" not in recorder.inputs[0]
        assert "促销" in recorder.inputs[0]

        recorder.payload = None
        profile.preferences.interests.extend(
            InterestTag(name=name, category="生活", weight=weight)
            for name, weight in [("盆景", 0.4), ("插花", 0.8)]
        )
        await strategy.discover(profile)
        assert recorder.searches == ["园艺", "盆景", "插花"]
        assert len(recorder.inputs) == 2
    finally:
        set_topic_lifecycle_serialization(before)


@pytest.mark.parametrize("kind", ["youtube", "search", "tag"])
async def test_duplicate_fallback_terms_do_not_consume_search_slots(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name=name, category="艺术")
                for name in [" 版画", "版画", "景泰蓝", "扎染"]
            ]
        )
    )
    recorder = _SearchRecorder()
    await _strategy(kind, recorder).discover(profile)
    assert recorder.searches == ["版画", "景泰蓝"]


@pytest.mark.parametrize("kind", ["youtube", "search", "tag"])
async def test_zero_generation_budget_still_honors_planner_searches(kind: str) -> None:
    profile = SoulProfile(core_traits=["好奇"])
    recorder = _SearchRecorder()
    strategy = _strategy(kind, recorder, 0)
    await strategy.discover(profile)
    assert recorder.inputs == recorder.searches == []
    await strategy.discover(profile, queries=["鸟类", "古树"])
    assert not recorder.inputs
    assert recorder.searches == ["鸟类", "古树"]


async def test_tiktok_skips_generation_when_distinct_configured_tags_fill_the_batch() -> None:
    profile = SoulProfile(core_traits=["好奇"])
    recorder = _SearchRecorder(payload='{"tags":["walking"]}')
    strategy = TiktokTagStrategy(
        recorder, recorder, tags_per_run=2, tags=("#birds", "BIRDS", "plants")
    )
    await strategy.discover(profile)
    assert not recorder.inputs
    assert recorder.searches == ["birds", "plants"]

    strategy.tags = ("#birds", "BIRDS")
    recorder.searches.clear()
    await strategy.discover(profile)
    assert len(recorder.inputs) == 1
    assert recorder.searches == ["birds", "walking"]
