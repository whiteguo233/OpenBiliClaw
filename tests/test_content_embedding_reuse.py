"""Embedding requests shared by discovery, diversity and live recommendations."""

from __future__ import annotations

import pytest

from openbiliclaw.discovery.engine import ContentDiscoveryEngine, DiscoveredContent
from openbiliclaw.llm.embedding import EmbeddingService
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile


class _CountingProvider:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def embed(self, text: str, *, model: str = "") -> list[float]:
        self.calls.append(text)
        return [1.0, 0.0] if "摄影" in text else [0.0, 1.0]


@pytest.mark.parametrize(
    ("title", "description", "body", "expected"),
    [
        ("标题", "", "", "标题"),
        # Preserve the established discovery key even if a source repeats its title.
        ("标题", "标题", "", "标题 标题"),
        ("标题", " 标题 ", "正文", "标题 标题 正文"),
        ("", "", "正文", "正文"),
        ("标题", "", "标题后的正文", "标题 标题后的正文"),
        ("标题", "第一段", "第一段和第二段", "标题 第一段 第一段和第二段"),
        ("标题", "重复正文", " 重复正文 ", "标题 重复正文"),
        ("标题", "独有的简介", "正文", "标题 独有的简介 正文"),
        ("A B", "AB", "A B", "A B AB A B"),
        ("短", "字" * 190 + "尾部", "长" * 600, "短 " + "字" * 190 + "尾部" + " " + "长" * 600),
        ("空" * 210, "简介", "正文", "空" * 210 + " 简介 正文"),
        ("", " ", "", ""),
    ],
)
def test_vector_consumers_agree_on_existing_discovery_text(
    title: str, description: str, body: str, expected: str
) -> None:
    content = DiscoveredContent(title=title, description=description, body_text=body)
    assert ContentDiscoveryEngine._embedding_prefilter_content_text(content) == expected
    assert RecommendationEngine._mmr_embedding_text(content) == expected
    assert (content.title, content.description, content.body_text) == (title, description, body)


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["a" * 199, "A" * 199 + "Σα"], ids=["space", "sigma"])
async def test_discovery_keys_survive_whitespace_and_case_at_the_limit(title: str) -> None:
    provider = _CountingProvider()
    service = EmbeddingService(provider, model="unit")
    item = DiscoveredContent(bvid="BV1", title=title, description="摄影")
    original_text = f"{title} 摄影"
    original_vector = await service.embed(original_text)

    rec = RecommendationEngine(llm=None, database=None, embedding_service=service)
    assert await rec._fetch_candidate_embeddings([item]) == {item.scoring_key: original_vector}
    await rec.warm_mmr_embeddings([item])
    assert provider.calls == [original_text.lower()[:200]]


@pytest.mark.asyncio
async def test_warm_then_live_uses_body_and_requests_one_vector_per_distinct_text() -> None:
    provider = _CountingProvider()
    service = EmbeddingService(provider, model="unit")
    discovery = ContentDiscoveryEngine(llm_service=None, embedding_service=service)
    rec = RecommendationEngine(llm=None, database=None, embedding_service=service)
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name="财经", category="经济", weight=0.95),
                InterestTag(name="摄影", category="图片", weight=0.75),
            ]
        )
    )
    item = DiscoveredContent(
        bvid="BV1", title="本期教学", description="本期教学", body_text="摄影" + "灯" * 300
    )
    assert await rec._fetch_candidate_embeddings([item]) == {}
    assert provider.calls == []
    await discovery._warm_mmr_embeddings([item])
    assert await rec.warm_mmr_embeddings([item]) == 1
    assert await rec._fetch_candidate_embeddings([item]) == {item.scoring_key: [1.0, 0.0]}
    embedding_text = discovery._embedding_prefilter_content_text(item)
    assert await service.embed(embedding_text) == [1.0, 0.0]
    assert (await rec._select_relevant_interests(item, profile))[0]["name"] == "摄影"
    assert provider.calls == [("本期教学 本期教学 摄影" + "灯" * 300)[:200], "财经", "摄影"]
    item.body_text = "财经新闻"
    assert await rec._fetch_candidate_embeddings([item]) == {}
    assert (await rec._select_relevant_interests(item, profile))[0]["name"] == "财经"
    assert provider.calls[-1] == "本期教学 本期教学 财经新闻"
    assert len(provider.calls) == 4


@pytest.mark.asyncio
async def test_no_vector_request_when_only_one_interest_can_be_selected() -> None:
    provider = _CountingProvider()
    rec = RecommendationEngine(
        llm=None, database=None, embedding_service=EmbeddingService(provider)
    )
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name="摄影", category="图片", weight=0.8)]
        )
    )
    item = DiscoveredContent(bvid="BV1", title="摄影课程")
    assert await rec._select_relevant_interests(item, profile, top_k=0) == []
    assert (await rec._select_relevant_interests(item, profile))[0]["name"] == "摄影"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_empty_content_skips_warmers_and_keeps_interest_weights() -> None:
    provider = _CountingProvider()
    service = EmbeddingService(provider)
    discovery = ContentDiscoveryEngine(llm_service=None, embedding_service=service)
    rec = RecommendationEngine(llm=None, database=None, embedding_service=service)
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name="财经", category="经济", weight=0.7),
                InterestTag(name="摄影", category="图片", weight=0.9),
            ]
        )
    )
    item = DiscoveredContent(bvid="BV2", title="  ", description="\n")
    await discovery._warm_mmr_embeddings([item])
    assert await rec.warm_mmr_embeddings([item]) == 0
    assert await rec._fetch_candidate_embeddings([item]) == {}
    selected = await rec._select_relevant_interests(item, profile, top_k=1)
    assert [interest["name"] for interest in selected] == ["摄影"]
    assert provider.calls == []
