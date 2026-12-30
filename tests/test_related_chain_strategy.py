"""Tests for related-chain discovery strategy."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from openbiliclaw.discovery.engine import DiscoveryConcurrencyController
from openbiliclaw.discovery.strategies.related_chain import RelatedChainStrategy
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile


def _build_profile() -> SoulProfile:
    return SoulProfile(
        personality_portrait="一个会从近期高质量内容继续深挖相关主题的人。",
        core_traits=["理性", "好奇", "耐心"],
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name="纪录片", category="知识", weight=0.92),
                InterestTag(name="历史", category="知识", weight=0.85),
            ],
            favorite_up_users=["半佛仙人"],
        ),
    )


@dataclass
class FakeLLMService:
    contents: list[str]

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
    ) -> object:
        is_batch = "content_batch" in user_input
        if is_batch:
            # Batch eval: count items in batch and consume that many responses
            import json as _json

            # Count items in batch from prompt
            try:
                batch_data = _json.loads(
                    user_input.split("<content_batch>")[1].split("</content_batch>")[0]
                )
                batch_items = (
                    batch_data
                    if isinstance(batch_data, list)
                    else batch_data.get("items", [])
                    if isinstance(batch_data, dict)
                    else []
                )
                batch_size = len(batch_items)
                local_ids = isinstance(batch_data, dict)
            except Exception:
                batch_size = 1
                local_ids = False

            items: list[object] = []
            for _ in range(batch_size):
                if not self.contents:
                    items.append({"score": 0.0, "reason": ""})
                    continue
                raw = self.contents.pop(0)
                try:
                    parsed = _json.loads(raw)
                    if isinstance(parsed, dict) and "score" in parsed:
                        if local_ids:
                            parsed["id"] = str(len(items))
                        items.append(parsed)
                    else:
                        self.contents.insert(0, raw)  # put back non-score response
                        items.append({"score": 0.0, "reason": ""})
                except _json.JSONDecodeError:
                    items.append({"score": 0.0, "reason": ""})
            return _FakeResponse(_json.dumps(items))
        content = self.contents.pop(0) if self.contents else '{"score": 0.0, "reason": ""}'
        return _FakeResponse(content)


class _SlowScoringLLMService(FakeLLMService):
    def __init__(self, contents: list[str], delay: float = 0.02) -> None:
        super().__init__(contents)
        self.delay = delay
        self.active_calls = 0
        self.max_active_calls = 0

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
    ) -> object:
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        await asyncio.sleep(self.delay)
        response = await super().complete_structured_task(
            system_instruction=system_instruction,
            user_input=user_input,
            history=history,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        self.active_calls -= 1
        return response


@dataclass
class _FakeResponse:
    content: str


@dataclass
class FakeMemoryManager:
    events: list[dict[str, Any]]
    calls: list[dict[str, Any]] = field(default_factory=list)

    def query_events(
        self,
        *,
        event_types: list[str] | None = None,
        start_time: object | None = None,
        end_time: object | None = None,
        keyword: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        self.calls.append(
            {
                "event_types": event_types,
                "limit": limit,
            }
        )
        return self.events[:limit]


@dataclass
class FakeRelatedClient:
    related_by_bvid: dict[str, list[dict[str, object]]]
    search_results_by_query: dict[str, list[dict[str, object]]] = field(default_factory=dict)
    failing_bvids: set[str] = field(default_factory=set)
    related_calls: list[str] = field(default_factory=list)
    search_calls: list[str] = field(default_factory=list)

    async def get_related_videos(self, bvid: str) -> list[dict[str, object]]:
        self.related_calls.append(bvid)
        if bvid in self.failing_bvids:
            raise RuntimeError(f"boom: {bvid}")
        return self.related_by_bvid.get(bvid, [])

    async def search(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 20,
        order: str = "totalrank",
    ) -> list[dict[str, object]]:
        self.search_calls.append(keyword)
        return self.search_results_by_query.get(keyword, [])


def test_related_chain_map_related_item_maps_stat_metrics() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager([]),
        llm_evaluation=False,
    )

    content = strategy._map_related_item(
        {
            "bvid": "BV1metrics",
            "title": "指标相关视频",
            "owner": {"name": "UP", "mid": 1},
            "pubdate": 1783492200,
            "stat": {
                "view": 1000,
                "like": 100,
                "favorite": 90,
                "danmaku": 80,
                "reply": 70,
                "share": 60,
            },
        },
        seed_topic_key="seed",
    )

    assert content is not None
    assert content.view_count == 1000
    assert content.like_count == 100
    assert content.favorite_count == 90
    assert content.danmaku_count == 80
    assert content.comment_count == 70
    assert content.share_count == 60
    assert content.published_at == "2026-07-08T06:30:00Z"


def test_related_chain_map_related_item_keeps_candidate_without_publication() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager([]),
        llm_evaluation=False,
    )

    content = strategy._map_related_item(
        {"bvid": "BV1no_time", "title": "没有发布时间"},
        seed_topic_key="seed",
    )

    assert content is not None
    assert content.published_at == ""
    assert content.published_label == ""


@dataclass
class FakeSeedStrategy:
    results: list[Any]
    calls: list[int] = field(default_factory=list)

    async def discover(self, profile: SoulProfile, limit: int = 20) -> list[Any]:
        self.calls.append(limit)
        return self.results[:limit]


def _event(bvid: str, *, event_type: str = "view", title: str = "seed") -> dict[str, Any]:
    return {
        "event_type": event_type,
        "url": f"https://www.bilibili.com/video/{bvid}",
        "title": title,
        "metadata": json.dumps({"bvid": bvid}, ensure_ascii=False),
    }


@pytest.mark.asyncio
async def test_related_search_picks_two_distinct_active_seeds_before_the_creator() -> None:
    from openbiliclaw.soul.profile_views import (
        set_topic_lifecycle_serialization,
        topic_lifecycle_serialization_enabled,
    )

    client = FakeRelatedClient(related_by_bvid={})
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager([]),
        llm_evaluation=False,
    )
    profile = _build_profile()
    profile.preferences.interests[:0] = [
        InterestTag(name="旧领域", category="旧分类", state="archived"),
        InterestTag(name=" 纪录片 ", category="知识"),
        InterestTag(name="", category="知识"),
    ]
    before = topic_lifecycle_serialization_enabled()
    try:
        set_topic_lifecycle_serialization(True)
        await strategy.discover(profile)
        assert client.search_calls == ["纪录片", "历史", profile.preferences.favorite_up_users[0]]
    finally:
        set_topic_lifecycle_serialization(before)


@pytest.mark.asyncio
async def test_related_prefers_an_alternative_with_one_search_and_keeps_the_only_option() -> None:
    profile = _build_profile()
    profile.preferences.disliked_topics = ["纪录片"]
    client = FakeRelatedClient(
        related_by_bvid={},
        search_results_by_query={"纪录片": [{"bvid": "BV1"}], "历史": [{"bvid": "BV2"}]},
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager([]),
        llm_evaluation=False,
        concurrency=DiscoveryConcurrencyController(search_budget_total=3),
    )
    await strategy.discover(profile)
    assert client.search_calls == ["历史"]
    assert client.related_calls == ["BV2"]
    profile.preferences.interests.pop()
    await strategy.discover(profile)
    assert client.search_calls == ["历史", "纪录片"]
    assert client.related_calls == ["BV2", "BV1"]


@pytest.mark.asyncio
async def test_related_chain_uses_event_seeds_first() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(
        events=[
            _event("BV1SEED", title="科技前沿"),
            _event("BV1SEED2", event_type="favorite", title="音乐推荐"),
        ]
    )
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1A", "title": "相关推荐 A", "owner": {"name": "UP1", "mid": 1}}
            ],
            "BV1SEED2": [
                {"bvid": "BV1B", "title": "相关推荐 B", "owner": {"name": "UP2", "mid": 2}}
            ],
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(
            ['{"score": 0.82, "reason": "符合偏好。"}', '{"score": 0.78, "reason": "仍然匹配。"}']
        ),
        memory_manager=memory,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert client.related_calls == ["BV1SEED2", "BV1SEED"]
    assert [item.bvid for item in results] == ["BV1B", "BV1A"]
    assert results[0].topic_key == "音乐推荐"
    assert results[1].topic_key == "科技前沿"
    assert memory.calls[0]["event_types"] == [
        "favorite",
        "like",
        "coin",
        "share",
        "feedback",
        "view",
    ]


@pytest.mark.asyncio
async def test_related_chain_prioritizes_positive_event_seeds_over_plain_views() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(
        events=[
            _event("BVVIEW", event_type="view", title="普通浏览"),
            _event("BVFAV", event_type="favorite", title="明确收藏"),
            _event("BVLIKE", event_type="like", title="明确点赞"),
        ]
    )
    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=memory,
        max_seeds=5,
        llm_evaluation=False,
    )

    seeds = await strategy._select_seed_descriptors(_build_profile())

    assert [bvid for bvid, _ in seeds[:2]] == ["BVFAV", "BVLIKE"]


@pytest.mark.asyncio
async def test_related_chain_falls_back_to_seed_strategies() -> None:
    from openbiliclaw.discovery.engine import DiscoveredContent
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEARCH": [
                {"bvid": "BV1A", "title": "相关推荐 A", "owner": {"name": "UP1", "mid": 1}}
            ],
            "BV1TREND": [
                {"bvid": "BV1B", "title": "相关推荐 B", "owner": {"name": "UP2", "mid": 2}}
            ],
        },
        search_results_by_query={},
    )
    search_strategy = FakeSeedStrategy(
        [DiscoveredContent(bvid="BV1SEARCH", title="搜索种子", up_name="UPS")]
    )
    trending_strategy = FakeSeedStrategy(
        [DiscoveredContent(bvid="BV1TREND", title="榜单种子", up_name="UPT")]
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(
            ['{"score": 0.80, "reason": "相关。"}', '{"score": 0.77, "reason": "相关。"}']
        ),
        memory_manager=memory,
        search_strategy=search_strategy,
        trending_strategy=trending_strategy,
        max_seeds=2,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert search_strategy.calls == [2]
    assert trending_strategy.calls == [1]
    assert [item.bvid for item in results] == ["BV1A", "BV1B"]


@pytest.mark.asyncio
async def test_related_chain_fetches_and_dedupes_related_videos() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[_event("BV1SEED")])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1SEED", "title": "自己", "owner": {"name": "UP0", "mid": 0}},
                {"bvid": "BV1A", "title": "相关推荐 A", "owner": {"name": "UP1", "mid": 1}},
                {"bvid": "BV1A", "title": "相关推荐 A 重复", "owner": {"name": "UP1", "mid": 1}},
                {"bvid": "BV1B", "title": "相关推荐 B", "owner": {"name": "UP2", "mid": 2}},
            ]
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(
            ['{"score": 0.82, "reason": "符合。"}', '{"score": 0.73, "reason": "还不错。"}']
        ),
        memory_manager=memory,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert [item.bvid for item in results] == ["BV1A", "BV1B"]


@pytest.mark.asyncio
async def test_related_chain_filters_by_score_and_tolerates_failures() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(
        events=[
            _event("BV1FAIL", title="失败视频"),
            _event("BV1SEED", title="正常视频"),
        ]
    )
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1A", "title": "低分内容", "owner": {"name": "UP1", "mid": 1}},
                {"bvid": "BV1B", "title": "高分内容", "owner": {"name": "UP2", "mid": 2}},
            ]
        },
        failing_bvids={"BV1FAIL"},
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(
            ['{"score": 0.42, "reason": "太泛。"}', '{"score": 0.88, "reason": "主题高度贴近。"}']
        ),
        memory_manager=memory,
        score_threshold=0.65,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert client.related_calls == ["BV1FAIL", "BV1SEED"]
    assert [item.bvid for item in results] == ["BV1B"]


def test_related_chain_backfill_does_not_drop_below_normal_admission_floor() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager(events=[]),
        score_threshold=0.65,
    )

    backfill = strategy.create_backfill_strategy()

    assert backfill is not None
    assert backfill.score_threshold == 0.60


def test_related_chain_default_score_threshold_is_normal_admission_floor() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=FakeMemoryManager(events=[]),
    )

    assert strategy.score_threshold == 0.60


@pytest.mark.asyncio
async def test_related_chain_can_expand_to_second_level() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[_event("BV1SEED")])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1A", "title": "第一层 A", "owner": {"name": "UP1", "mid": 1}},
            ],
            "BV1A": [
                {"bvid": "BV1B", "title": "第二层 B", "owner": {"name": "UP2", "mid": 2}},
            ],
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(
            ['{"score": 0.86, "reason": "一层匹配。"}', '{"score": 0.81, "reason": "二层仍匹配。"}']
        ),
        memory_manager=memory,
        max_depth=2,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert client.related_calls == ["BV1SEED", "BV1A"]
    assert [item.bvid for item in results] == ["BV1A", "BV1B"]


@pytest.mark.asyncio
async def test_related_chain_uses_bounded_evaluation_concurrency_within_batch() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[_event("BV1SEED")])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1A", "title": "A", "owner": {"name": "UP1", "mid": 1}},
                {"bvid": "BV1B", "title": "B", "owner": {"name": "UP2", "mid": 2}},
                {"bvid": "BV1C", "title": "C", "owner": {"name": "UP3", "mid": 3}},
            ]
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=_SlowScoringLLMService(
            [
                '{"score": 0.86, "reason": "A"}',
                '{"score": 0.85, "reason": "B"}',
                '{"score": 0.84, "reason": "C"}',
            ]
        ),
        memory_manager=memory,
        concurrency=DiscoveryConcurrencyController(
            bilibili_request_concurrency=2,
            llm_evaluation_concurrency=2,
        ),
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    # Batch evaluation sends 1 LLM call per batch (not per item)
    assert strategy.llm_service.max_active_calls >= 1
    assert [item.bvid for item in results] == ["BV1A", "BV1B", "BV1C"]


async def test_related_chain_does_not_add_seed_or_depth_bonus_to_llm_score() -> None:
    """issue #90: related_chain is source context only — no post-hoc score bonus.

    The first seed at depth 1 used to earn +0.05, which pushed an LLM score of
    0.55 over the 0.60 admission gate.
    """

    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[_event("BV1SEED", title="正常视频")])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1BORDER", "title": "擦边内容", "owner": {"name": "UP1", "mid": 1}},
            ]
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(['{"score": 0.55, "reason": "只是沾边。"}']),
        memory_manager=memory,
        score_threshold=0.60,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert results == []


async def test_related_chain_preserves_raw_llm_score_on_admitted_content() -> None:
    from openbiliclaw.discovery.strategies.strategies import RelatedChainStrategy

    memory = FakeMemoryManager(events=[_event("BV1SEED", title="正常视频")])
    client = FakeRelatedClient(
        related_by_bvid={
            "BV1SEED": [
                {"bvid": "BV1GOOD", "title": "高分内容", "owner": {"name": "UP1", "mid": 1}},
            ]
        }
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService(['{"score": 0.72, "reason": "主题贴近。"}']),
        memory_manager=memory,
        score_threshold=0.60,
        max_depth=1,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert [item.bvid for item in results] == ["BV1GOOD"]
    assert results[0].relevance_score == 0.72


def test_old_imported_favorites_do_not_seed_first_related_chain() -> None:
    from datetime import UTC, datetime, timedelta

    from openbiliclaw.discovery.strategies.related_chain import RelatedChainStrategy

    now = datetime.now(UTC)
    memory = FakeMemoryManager(
        events=[
            {
                **_event("BVOLD", event_type="favorite", title="陈年收藏"),
                "metadata": {"snapshot": True, "fav_time": (now - timedelta(days=365)).timestamp()},
            },
            {
                **_event("BVNEW", event_type="favorite", title="近期收藏"),
                "metadata": {"snapshot": True, "fav_time": (now - timedelta(days=5)).timestamp()},
            },
            _event("BVLIVE", event_type="favorite", title="实际收藏"),
        ]
    )
    strategy = RelatedChainStrategy(
        bilibili_client=FakeRelatedClient({}),
        llm_service=FakeLLMService([]),
        memory_manager=memory,
    )
    assert [bvid for bvid, _ in strategy._event_seed_bvids_with_title()] == ["BVNEW", "BVLIVE"]


@pytest.mark.asyncio
async def test_special_creator_replaces_fallback_inside_budget_and_matches_owner_mid() -> None:
    from openbiliclaw.discovery.strategies.related_chain import RelatedChainStrategy

    class OwnerClient(FakeRelatedClient):
        following_owner_mid = "100"

    class OwnerMemory(FakeMemoryManager):
        def load_account_sync_state(self) -> dict[str, object]:
            return {
                "bilibili_special_follow_by_account": {
                    "100": {
                        "10": {"name": "取消", "special": False},
                        "11": {"name": "特别关注", "special": True},
                    },
                    "200": {"1": {"name": "另一个账号", "special": True}},
                },
            }

    client = OwnerClient(
        {},
        search_results_by_query={
            "特别关注": [
                {"mid": "999", "bvid": "BVSAMENAME"},
                {"mid": 11, "bvid": "BVMATCH"},
                {"mid": 11, "bvid": "BVSECONDMATCH"},
            ]
        },
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService([]),
        memory_manager=OwnerMemory(events=[]),
        concurrency=DiscoveryConcurrencyController(search_budget_total=3),
    )
    assert await strategy._preference_seed_bvids(_build_profile()) == ["BVMATCH"]
    assert client.search_calls == ["特别关注"]
    client.following_owner_mid = ""
    await strategy._preference_seed_bvids(_build_profile())
    assert client.search_calls == ["特别关注", "纪录片"]


@pytest.mark.asyncio
async def test_special_group_uses_existing_seed_slot_and_ordinary_false_wins() -> None:
    class GroupClient(FakeRelatedClient):
        following_owner_mid = "100"
        refreshes = 0

        async def refresh_special_follow_group(self, *, owner_mid: str) -> None:
            assert owner_mid == self.following_owner_mid
            self.refreshes += 1

        def special_follow_group_candidates(self) -> tuple[tuple[str, str], ...]:
            return (("600", "cancelled"), ("601", "older creator"), ("602", "other creator"))

    class Memory(FakeMemoryManager):
        def load_account_sync_state(self) -> dict[str, object]:
            return {
                "bilibili_special_follow_by_account": {
                    "100": {
                        "600": {"special": False},
                        "11": {"special": True, "name": "direct creator"},
                    }
                }
            }

    client = GroupClient(
        {},
        search_results_by_query={
            "direct creator": [{"mid": 11, "bvid": "BVDIRECT"}],
            "older creator": [{"mid": 601, "bvid": "BVOK"}],
            "other creator": [{"mid": 602, "bvid": "BVOTHER"}],
        },
    )
    strategy = RelatedChainStrategy(
        bilibili_client=client,
        llm_service=FakeLLMService([]),
        memory_manager=Memory(events=[]),
        concurrency=DiscoveryConcurrencyController(search_budget_total=3),
    )
    for expected in ("BVDIRECT", "BVOK", "BVOTHER", "BVDIRECT"):
        assert await strategy._preference_seed_bvids(_build_profile()) == [expected]
    assert client.search_calls == [
        "direct creator",
        "older creator",
        "other creator",
        "direct creator",
    ]
    assert client.refreshes == 4


def test_ordinary_creator_order_uses_recent_source_evidence_without_changing_profile(
    tmp_path,
) -> None:
    from datetime import UTC, datetime, timedelta

    from openbiliclaw.memory.manager import MemoryManager
    from openbiliclaw.storage.database import Database

    profile = _build_profile()
    profile.preferences.favorite_up_users = ["A", "Z", "imported"]
    now = datetime.now(UTC)
    db = Database(tmp_path / "events.db")
    memory = MemoryManager(tmp_path, database=db)
    memory.initialize()
    try:
        strategy = RelatedChainStrategy(
            bilibili_client=FakeRelatedClient({}),
            llm_service=FakeLLMService([]),
            memory_manager=memory,
        )
        assert strategy._ordinary_creator_seed(profile) == "A"
        for name, when, quality in (
            ("A", now - timedelta(days=4), "source"),
            ("Z", now - timedelta(days=1), "source"),
            ("imported", now, "ingest"),
        ):
            db.insert_event(
                "like",
                source_platform="bilibili",
                metadata={"up_name": name, "timestamp": when.isoformat(), "time_quality": quality},
            )
        assert strategy._ordinary_creator_seed(profile) == "Z"
        assert profile.preferences.favorite_up_users == ["A", "Z", "imported"]
    finally:
        db.close()
