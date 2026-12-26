"""Compare opt-in mixed batches to their unchanged classic baseline."""

from collections import Counter

import pytest

from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.recommendation.curator import PoolCurator, ScoringContext
from openbiliclaw.recommendation.engine import RecommendationEngine

_STYLES = ("daily_wander", "opinion_sparring", "hands_on", "deep_focus", "social_chat")


def _cards(counts: list[int]) -> list[DiscoveredContent]:
    sources = ("bilibili", "zhihu", "youtube", "douyin")
    platforms = [p for p, n in zip(sources, counts, strict=False) for _ in range(n)]
    return [
        DiscoveredContent(
            bvid=f"BVspread{i:04d}",
            title=f"item {i}",
            source_platform=platform,
            source_strategy="search",
            topic_group=f"group_{i}",
            style_key=_STYLES[i % len(_STYLES)],
            relevance_score=0.95 - i * 0.001,
        )
        for i, platform in enumerate(platforms)
    ]


def _vectors(cards: list[DiscoveredContent]) -> dict[str, list[float]]:
    return {c.scoring_key: [1.0, 0.0] for c in cards}


def _mix(items: list[DiscoveredContent]) -> list[int]:
    return sorted(Counter(c.source_platform for c in items).values(), reverse=True)


@pytest.mark.parametrize("mmr", [False, True])
def test_quality_budget_respects_curator_units(mmr: bool) -> None:
    cards = _cards([10, 10])
    for c in cards:
        c.relevance_score = 0.92 if c.source_platform == "bilibili" else 0.80
    scores = PoolCurator(None).score_candidates(cards, ScoringContext())
    selected = RecommendationEngine._select_diversified_batch(
        cards,
        limit=10,
        embeddings=_vectors(cards) if mmr else None,
        score_override=scores,
        batch_platform_cap=3,
    )
    assert selected == cards[:10]


def test_deferred_topic_does_not_consume_platform_capacity() -> None:
    cards = _cards([3, 2, 1])
    for i, c in enumerate(cards):
        c.relevance_score = 0.99 - i * 0.01
    cards[1].topic_group = cards[0].topic_group
    cards[5].style_key = "mood_release"
    selected = RecommendationEngine._select_diversified_batch(cards, limit=4, batch_platform_cap=3)
    assert {c.bvid for c in selected} == {cards[i].bvid for i in (0, 2, 3, 4)}


@pytest.mark.parametrize("mmr", [False, True])
def test_spread_after_style_relaxation(mmr: bool) -> None:
    cards = _cards([10, 10, 10, 10])
    for card in cards:
        card.style_key = "deep_focus"
    vectors = _vectors(cards) if mmr else None
    selected = RecommendationEngine._select_diversified_batch(
        cards, limit=10, embeddings=vectors, batch_platform_cap=3
    )
    assert selected[0] is cards[0]
    assert len({c.scoring_key for c in selected}) == 10
    assert _mix(selected) == [3, 3, 3, 1]
    assert all(
        a.source_platform != b.source_platform for a, b in zip(selected, selected[1:], strict=False)
    )


def test_spread_never_increases_semantic_redundancy_or_loses_an_embedding() -> None:
    cards = _cards([2, 1])
    vectors = _vectors(cards)
    vectors[cards[1].scoring_key] = [0.0, 1.0]
    for _ in range(2):
        assert (
            RecommendationEngine._select_diversified_batch(
                cards, limit=2, embeddings=vectors, batch_platform_cap=5
            )
            == cards[:2]
        )
        vectors.pop(cards[2].scoring_key, None)


def test_spread_never_crosses_tiers_or_relaxes_amplification_guard() -> None:
    cards = _cards([4, 2])
    cards[0].topic_key = cards[4].topic_key = "new"
    cards[5].candidate_tier = "secondary"
    assert (
        RecommendationEngine._select_diversified_batch(
            cards, limit=4, amplification_guard={"new"}, batch_platform_cap=3
        )
        == cards[:4]
    )


@pytest.mark.parametrize("weight", [None, 0.30, 0.10])
def test_inclusive_tolerance_and_independent_score_budgets(weight: float | None) -> None:
    cards = _cards([2, 1])
    cards[1].relevance_score = 0.90
    cards[2].relevance_score = 0.85
    scores = {c.scoring_key: c.relevance_score * weight for c in cards} if weight else None

    def pick() -> list[DiscoveredContent]:
        return RecommendationEngine._select_diversified_batch(
            cards,
            limit=2,
            score_override=scores,
            bonus_scale=weight,
            batch_platform_cap=5,
        )

    assert pick() == [cards[0], cards[2]]
    if scores:
        scores[cards[2].scoring_key] -= 0.0001
        assert pick() == cards[:2]
        scores[cards[2].scoring_key] = scores[cards[1].scoring_key]
    cards[2].relevance_score -= 0.0001
    assert pick() == cards[:2]


@pytest.mark.parametrize("mmr", [False, True])
def test_good_alternation_is_not_lost_for_a_quota(mmr: bool) -> None:
    cards = _cards([8])
    scores = [0.99, 0.98, 0.96, 0.91, 0.87, 0.79, 0.69, 0.68]
    for c, source, value in zip(cards, "ABACABAB", scores, strict=True):
        c.source_platform = {"A": "bilibili", "B": "zhihu", "C": "youtube"}[source]
        c.relevance_score = value
    selected = RecommendationEngine._select_diversified_batch(
        cards, limit=7, embeddings=_vectors(cards) if mmr else None, batch_platform_cap=4
    )
    assert selected == cards[:7]


def test_spread_keeps_accessible_entry_and_topic_boundaries() -> None:
    cards = _cards([5, 3])
    for c in cards:
        c.style_key = ""
    cards[4].style_key = "daily_wander"
    for c in cards[5:]:
        c.topic_group = cards[0].topic_group
    selected = RecommendationEngine._select_diversified_batch(cards, limit=5, batch_platform_cap=3)
    assert cards[4] in selected
    assert selected == RecommendationEngine._select_diversified_batch(cards, limit=5)


async def test_async_spread_preserves_the_original_anchor_and_thin_batch_size() -> None:
    cards = _cards([3, 2])
    original = await RecommendationEngine._select_diversified_batch_async(cards, limit=10)
    spread = await RecommendationEngine._select_diversified_batch_async(
        cards, limit=10, batch_platform_cap=3
    )
    assert spread[0] is original[0]
    assert sorted(c.scoring_key for c in spread) == sorted(c.scoring_key for c in original)
    assert _mix(spread) == [3, 2]
    assert all(
        a.source_platform != b.source_platform for a, b in zip(spread, spread[1:], strict=False)
    )


def test_interleaving_does_not_put_semantic_duplicates_next_to_each_other() -> None:
    cards = _cards([2, 2])
    vectors = {
        c.scoring_key: ([1.0, 0.0] if i % 2 == 0 else [0.0, 1.0]) for i, c in enumerate(cards)
    }
    selected = RecommendationEngine._select_diversified_batch(
        cards,
        limit=4,
        embeddings=vectors,
        batch_platform_cap=5,
    )
    for left, right in zip(selected, selected[1:], strict=False):
        assert vectors[left.scoring_key] != vectors[right.scoring_key]


@pytest.mark.parametrize("platform", ["unknown", "legacy-search", "bili"])
@pytest.mark.parametrize("mmr", [False, True])
def test_legacy_sources_do_not_create_extra_platforms(platform: str, mmr: bool) -> None:
    cards = _cards([3])
    cards[-1].source_platform = platform
    selected = RecommendationEngine._select_diversified_batch(
        cards, limit=2, batch_platform_cap=5, embeddings=_vectors(cards) if mmr else None
    )
    assert selected == cards[:2]
