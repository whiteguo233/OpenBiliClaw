"""Tests for cross-domain explore discovery strategy."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

import pytest

from openbiliclaw.discovery.engine import DiscoveryConcurrencyController
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile


def _build_profile() -> SoulProfile:
    return SoulProfile(
        personality_portrait="一个愿意投入时间理解复杂事物，但偶尔也希望被带去陌生领域的人。",
        core_traits=["理性", "好奇", "克制"],
        deep_needs=["扩展认知边界", "理解复杂系统"],
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name="纪录片", category="知识", weight=0.94),
                InterestTag(name="历史", category="知识", weight=0.88),
            ],
            exploration_openness=0.8,
        ),
    )


@dataclass
class _FakeResponse:
    content: str


@dataclass
class FakeLLMService:
    contents: list[str]
    calls: list[dict[str, object]] = field(default_factory=list)

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        reasoning_effort: str | None = None,
        inject_core_memory: bool = True,
    ) -> object:
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "user_input": user_input,
                "max_tokens": max_tokens,
                "caller": caller,
                "reasoning_effort": reasoning_effort,
                "inject_core_memory": inject_core_memory,
            }
        )
        content = self.contents.pop(0) if self.contents else '{"score": 0.0, "reason": ""}'
        if "<content_batch>" in user_input:
            parsed = json.loads(content)
            if isinstance(parsed, list):
                content = json.dumps(
                    [
                        {**item, "id": str(index)} if isinstance(item, dict) else item
                        for index, item in enumerate(parsed)
                    ],
                    ensure_ascii=False,
                )
        return _FakeResponse(content)


@dataclass
class FakeBilibiliClient:
    results_by_query: dict[str, list[dict[str, object]]]
    failing_queries: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)

    async def search(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 20,
        order: str = "totalrank",
    ) -> list[dict[str, object]]:
        self.calls.append(keyword)
        if keyword in self.failing_queries:
            raise RuntimeError(f"boom: {keyword}")
        return self.results_by_query.get(keyword, [])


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
        reasoning_effort: str | None = None,
        inject_core_memory: bool = True,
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
            caller=caller,
            reasoning_effort=reasoning_effort,
            inject_core_memory=inject_core_memory,
        )
        self.active_calls -= 1
        return response


@pytest.mark.asyncio
async def test_explore_strategy_claims_planner_explore_queries_when_enabled(
    tmp_path,
) -> None:
    from openbiliclaw.config import DiscoveryConfig
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy
    from openbiliclaw.runtime.keyword_fetch import KeywordFetchCoordinator
    from openbiliclaw.storage.database import Database

    db = Database(tmp_path / "keywords.db")
    db.initialize()
    db.insert_pending_keywords("bilibili", ["常规 B 站词"], "digest-a")
    db.insert_pending_keywords(
        "bilibili",
        ["探索 城市 声音 纪录片", "探索 旧电脑 修复 vlog"],
        "digest-a",
        keyword_kind="explore",
    )
    keyword_fetch = KeywordFetchCoordinator(
        database=db,
        discovery_config=DiscoveryConfig(
            unified_keyword_planner_enabled=True,
            fetch_batch=5,
        ),
    )
    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "不该调用",
                  "queries": ["不该 搜索"]
                }
              ]
            }
            """
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "探索 城市 声音 纪录片": [
                {"bvid": "BVEXP1", "title": "城市声音", "author": "UP1", "mid": 1}
            ],
            "探索 旧电脑 修复 vlog": [
                {"bvid": "BVEXP2", "title": "旧电脑修复", "author": "UP2", "mid": 2}
            ],
        }
    )
    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        llm_evaluation=False,
        keyword_fetch=keyword_fetch,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    assert bilibili_client.calls == ["探索 城市 声音 纪录片", "探索 旧电脑 修复 vlog"]
    assert llm_service.calls == []
    assert [item.bvid for item in results] == ["BVEXP1", "BVEXP2"]
    assert [str(row["keyword"]) for row in db.claim_keywords("bilibili", 10)] == ["常规 B 站词"]
    assert db.claim_keywords("bilibili", 10, keyword_kind="explore") == []
    statuses = {
        str(row["keyword"]): str(row["status"])
        for row in db.conn.execute(
            "SELECT keyword, status FROM discovery_keywords ORDER BY id"
        ).fetchall()
    }
    assert statuses["探索 城市 声音 纪录片"] == "used"
    assert statuses["探索 旧电脑 修复 vlog"] == "used"


@pytest.mark.asyncio
async def test_explore_strategy_generates_and_filters_domains() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "纪录片",
                  "why_it_might_resonate": "和现有兴趣完全相同。",
                  "novelty_level": 0.55,
                  "queries": ["纪录片 深度讲解"]
                },
                {
                  "domain": "城市空间与建筑叙事",
                  "why_it_might_resonate": "你偏好结构清晰、能从具体对象看见更大系统的内容。",
                  "novelty_level": 0.68,
                  "queries": ["城市 建筑 纪录片", "空间 设计 深度讲解"]
                }
              ]
            }
            """
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "城市 建筑 纪录片": [
                {"bvid": "BV1A", "title": "城市与建筑", "author": "UP1", "mid": 1}
            ],
            "空间 设计 深度讲解": [
                {"bvid": "BV1B", "title": "空间设计", "author": "UP2", "mid": 2}
            ],
        }
    )

    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        llm_evaluation=False,
    )
    results = await strategy.discover(_build_profile(), limit=20)

    assert bilibili_client.calls == ["城市 建筑 纪录片", "空间 设计 深度讲解"]
    assert [item.bvid for item in results] == ["BV1A", "BV1B"]


@pytest.mark.asyncio
async def test_explore_uses_valid_domain_after_echo_and_rejects_invalid_novelty() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    actual = {
        "domains": [
            {
                "domain": "地形测绘",
                "queries": ["地图 测绘 体验"],
                "novelty_level": "NaN",
                "why_it_might_resonate": {"invalid": True},
            }
        ]
    }
    llm = FakeLLMService(['{"domains":[{"domain":"","queries":[""]}]}\n' + json.dumps(actual)])
    strategy = ExploreStrategy(
        llm_service=llm, bilibili_client=FakeBilibiliClient({}), llm_evaluation=False
    )
    domains = await strategy._generate_domains(_build_profile())
    assert len(domains) == 1
    assert domains[0]["domain"] == "地形测绘"
    assert domains[0]["why_it_might_resonate"] == ""
    assert domains[0]["novelty_level"] == 0.4
    assert strategy._clamp_novelty(True) == 0.4
    assert strategy._clamp_novelty(0.73) == 0.73


@pytest.mark.asyncio
async def test_explore_strategy_uses_short_domain_json_budget() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "城市空间与建筑叙事",
                  "novelty_level": 0.72,
                  "queries": ["城市 建筑 纪录片", "废墟 探险 vlog"]
                }
              ]
            }
            """
        ]
    )
    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=FakeBilibiliClient({}),
        llm_evaluation=False,
    )

    domains = await strategy._generate_domains(_build_profile())

    assert len(domains) == 1
    assert domains[0]["domain"] == "城市空间与建筑叙事"
    assert domains[0]["why_it_might_resonate"] == ""
    assert domains[0]["novelty_level"] == 0.72
    assert domains[0]["queries"] == ["城市 建筑 纪录片", "废墟 探险 vlog"]
    assert llm_service.calls[0]["caller"] == "discovery.explore.queries"
    assert int(llm_service.calls[0]["max_tokens"]) <= 2048
    assert llm_service.calls[0]["reasoning_effort"] is None
    assert llm_service.calls[0]["inject_core_memory"] is False
    assert "why_it_might_resonate" not in str(llm_service.calls[0]["system_instruction"])


@pytest.mark.asyncio
async def test_explore_strategy_reuses_domains_when_profile_and_pool_unchanged() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "城市空间与建筑叙事",
                  "novelty_level": 0.72,
                  "queries": ["城市 建筑 纪录片"]
                }
              ]
            }
            """
        ]
    )
    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=FakeBilibiliClient({}),
        llm_evaluation=False,
    )

    first = await strategy._generate_domains(_build_profile())
    second = await strategy._generate_domains(_build_profile())

    assert first == second
    assert len(llm_service.calls) == 1


@pytest.mark.asyncio
async def test_explore_retries_an_array_of_plans_and_reuses_one_complete_domain() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    complete = '{"domain":"园林","queries":["借景手法"]}'
    llm = FakeLLMService(
        [
            '[{"domains":[]},{"domains":[' + complete + "]}]",
            '{"domains":[' + complete + ',{"domain":"半',
        ]
    )
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(llm_service=llm, bilibili_client=client, llm_evaluation=False)
    profile = _build_profile()

    await strategy.discover(profile)
    assert client.calls == []
    assert len(llm.calls) == 1

    await strategy.discover(profile)
    await strategy.discover(profile)
    assert client.calls == ["借景手法", "借景手法"]
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_explore_validates_queries_before_domain_cap_and_recovers_after_empty() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm = FakeLLMService(
        [
            '{"domains":[{"domain":"城市","queries":["热门推荐"]}]}',
            '```json\n{"domains":['
            '{"domain":null,"queries":["伪造主题"]},'
            '{"domain":"声音","queries":[null,{},["无效"],false]},'
            '{"domain":"声音","queries":["海浪 录音 vlog","手工 拟音 教程"]}'
            "]}\n```",
        ]
    )
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=FakeBilibiliClient({}),
        max_domains=1,
        queries_per_domain=1,
    )
    assert await strategy._generate_domains(_build_profile()) == []
    recovered = await strategy._generate_domains(_build_profile())
    assert [item["domain"] for item in recovered] == ["声音"]
    assert recovered[0]["queries"] == ["海浪 录音 vlog"]
    assert '"need_domains": 1' in str(llm.calls[1]["user_input"])
    assert '"queries_per_domain": 1' in str(llm.calls[1]["user_input"])
    recovered[0]["queries"].append("不应污染缓存")
    cached = await strategy._generate_domains(_build_profile())
    assert cached[0]["queries"] == ["海浪 录音 vlog"]
    strategy.queries_per_domain = 0
    assert await strategy._generate_domains(_build_profile()) == []
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_explore_checks_current_topics_and_anchors_after_excluding_archives() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.soul.profile_views import (
        set_topic_lifecycle_serialization,
        topic_lifecycle_serialization_enabled,
    )

    profile = _build_profile()
    profile.preferences.interests[:0] = [
        InterestTag(name=f"旧领域{i}", category="旧分类", state="archived") for i in range(10)
    ]
    client = FakeBilibiliClient({})
    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"历史","queries":["历史旧闻"]},'
            '{"domain":"录音文化","queries":["城市采样"],"why_it_might_resonate":"旧领域0"},'
            '{"domain":"航海技术","queries":["远洋入门"],"why_it_might_resonate":"历史"}]}'
        ]
    )
    strategy = ExploreStrategy(llm_service=llm, bilibili_client=client, llm_evaluation=False)
    before = topic_lifecycle_serialization_enabled()
    try:
        set_topic_lifecycle_serialization(True)
        await strategy.discover(profile)
        assert client.calls == ["城市采样", "远洋入门"]
        domains = strategy.last_intermediates["domains"]
        assert isinstance(domains, list)
        assert [item["interest_anchored"] for item in domains] == [False, True]
    finally:
        set_topic_lifecycle_serialization(before)


@pytest.mark.asyncio
async def test_explore_distinguishes_known_topics_from_positive_connections() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy

    profile = _build_profile()
    profile.preferences.interests = [
        InterestTag(name="历史", category="知识"),
        InterestTag(name="摄影/广告", category="创作"),
    ]
    profile.preferences.disliked_topics = ["历史", "广告"]
    reply = (
        '{"domains":['
        '{"domain":"历史","queries":["史料"]},'
        '{"domain":"版式","queries":["印刷"],"why_it_might_resonate":"广告"},'
        '{"domain":"航海","queries":["远洋"],"why_it_might_resonate":"历史"},'
        '{"domain":"光学","queries":["透镜"],"why_it_might_resonate":"摄影"}]}'
    )
    client = FakeBilibiliClient({})
    llm = FakeLLMService([reply, reply])
    strategy = ExploreStrategy(llm_service=llm, bilibili_client=client, llm_evaluation=False)

    async def connections() -> dict[str, bool]:
        await strategy.discover(profile)
        domains = strategy.last_intermediates["domains"]
        assert isinstance(domains, list)
        return {d["domain"]: d["interest_anchored"] for d in domains}

    expected = {"版式": False, "航海": False, "光学": True}
    assert await connections() == expected
    assert await connections() == expected
    assert len(llm.calls) == 1
    assert client.calls == ["印刷", "远洋", "透镜"] * 2
    profile.preferences.disliked_topics = []
    assert await connections() == dict.fromkeys(expected, True)
    assert len(llm.calls) == 2


@pytest.mark.asyncio
async def test_explore_strategy_prioritizes_interest_anchored_domains() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "纪录片幕后工艺",
                  "why_it_might_resonate": "你会想把纪录片质感背后的工艺看明白。",
                  "novelty_level": 0.62,
                  "queries": ["纪录片 幕后 工艺"]
                },
                {
                  "domain": "历史事件深度复盘",
                  "why_it_might_resonate": "你会把历史事件背后的因果链一路看透。",
                  "novelty_level": 0.64,
                  "queries": ["历史 事件 复盘"]
                },
                {
                  "domain": "排水系统工程科普",
                  "why_it_might_resonate": "你喜欢把系统原理讲清楚的内容。",
                  "novelty_level": 0.66,
                  "queries": ["排水 系统 科普"]
                },
                {
                  "domain": "电影拟音幕后",
                  "why_it_might_resonate": "你会对幕后工艺感兴趣。",
                  "novelty_level": 0.65,
                  "queries": ["电影 拟音 幕后"]
                }
              ]
            }
            """
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "纪录片 幕后 工艺": [
                {"bvid": "BV1A", "title": "纪录片幕后", "author": "UP1", "mid": 1}
            ],
            "历史 事件 复盘": [{"bvid": "BV1B", "title": "历史复盘", "author": "UP2", "mid": 2}],
            "排水 系统 科普": [{"bvid": "BV1C", "title": "排水系统", "author": "UP3", "mid": 3}],
            "电影 拟音 幕后": [{"bvid": "BV1D", "title": "电影拟音", "author": "UP4", "mid": 4}],
        }
    )

    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        llm_evaluation=False,
        max_domains=3,
    )
    results = await strategy.discover(_build_profile(), limit=20)

    # Loose (novel) domains prioritized first to fight echo chamber,
    # then anchored domains fill remaining slots
    assert bilibili_client.calls == ["排水 系统 科普", "纪录片 幕后 工艺", "历史 事件 复盘"]
    assert {item.bvid for item in results} == {"BV1A", "BV1B", "BV1C"}
    assert "BV1D" not in {item.bvid for item in results}


@pytest.mark.asyncio
async def test_explore_strategy_applies_exploration_bonus() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "城市空间与建筑叙事",
                  "why_it_might_resonate": "你偏好系统性理解。",
                  "novelty_level": 0.8,
                  "queries": ["城市 建筑 纪录片"]
                }
              ]
            }
            """,
            '{"score": 0.86, "reason": "主题与你的理解欲相符。"}',
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {"城市 建筑 纪录片": [{"bvid": "BV1A", "title": "城市与建筑", "author": "UP1", "mid": 1}]}
    )

    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        score_threshold=0.65,
    )
    results = await strategy.discover(_build_profile(), limit=20)

    assert len(results) == 1
    # New blending: score * 0.60 + bonus * 0.40, gentler than old 0.75/0.25
    assert results[0].relevance_score > 0.70
    assert results[0].source_strategy == "explore"


@pytest.mark.asyncio
async def test_explore_strategy_uses_gentle_floor_not_large_threshold_discount() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "城市空间与建筑叙事",
                  "why_it_might_resonate": "你偏好系统性理解。",
                  "novelty_level": 0.5,
                  "queries": ["城市 建筑 纪录片"]
                }
              ]
            }
            """,
            (
                '[{"content_id": "BV1LOW", "score": 0.66, "reason": "weak novelty"}, '
                '{"content_id": "BV1OK", "score": 0.72, "reason": "enough novelty"}]'
            ),
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "城市 建筑 纪录片": [
                {"bvid": "BV1LOW", "title": "低到不能入池", "author": "UP1", "mid": 1},
                {"bvid": "BV1OK", "title": "探索可接受", "author": "UP2", "mid": 2},
            ]
        }
    )

    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        score_threshold=0.58,
    )
    results = await strategy.discover(_build_profile(), limit=20)

    assert [item.bvid for item in results] == ["BV1OK"]
    assert results[0].relevance_score == pytest.approx(0.592)


@pytest.mark.asyncio
async def test_explore_strategy_tolerates_partial_failures() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "声音景观与录音文化",
                  "why_it_might_resonate": "你可能会喜欢通过媒介理解世界。",
                  "novelty_level": 0.72,
                  "queries": ["声音 文化 纪录片", "  "]
                },
                {
                  "domain": "城市空间与建筑叙事",
                  "why_it_might_resonate": "你偏好结构清晰的系统视角。",
                  "novelty_level": 0.67,
                  "queries": ["城市 建筑 纪录片"]
                }
              ]
            }
            """,
            '{"score": 0.82, "reason": "解释世界的方式和你相符。"}',
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {"城市 建筑 纪录片": [{"bvid": "BV1A", "title": "城市与建筑", "author": "UP1", "mid": 1}]},
        failing_queries={"声音 文化 纪录片"},
    )

    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
    )
    results = await strategy.discover(_build_profile(), limit=20)

    assert bilibili_client.calls == ["声音 文化 纪录片", "城市 建筑 纪录片"]
    assert [item.bvid for item in results] == ["BV1A"]


@pytest.mark.asyncio
async def test_explore_strategy_uses_bounded_evaluation_concurrency() -> None:
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = _SlowScoringLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "城市空间与建筑叙事",
                  "why_it_might_resonate": "你偏好结构化理解。",
                  "novelty_level": 0.68,
                  "queries": ["城市 建筑 纪录片", "空间 设计 深度讲解"]
                }
              ]
            }
            """,
            (
                '[{"score": 0.82, "reason": "A"}, {"score": 0.81, "reason": "B"}, '
                '{"score": 0.80, "reason": "C"}]'
            ),
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "城市 建筑 纪录片": [
                {"bvid": "BV1A", "title": "A", "author": "UP1", "mid": 1},
                {"bvid": "BV1B", "title": "B", "author": "UP2", "mid": 2},
            ],
            "空间 设计 深度讲解": [{"bvid": "BV1C", "title": "C", "author": "UP3", "mid": 3}],
        }
    )
    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
        concurrency=DiscoveryConcurrencyController(
            bilibili_request_concurrency=2,
            llm_evaluation_concurrency=2,
        ),
        score_threshold=0.65,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    # Batch evaluation sends fewer LLM calls than items (1 batch for 3 items)
    assert llm_service.max_active_calls >= 1
    # Both queries belong to the same domain bucket, so interleave is a no-op
    # and the natural order (query1 entries, then query2 entry) is preserved.
    assert [item.bvid for item in results] == ["BV1A", "BV1B", "BV1C"]


@pytest.mark.asyncio
async def test_explore_reuses_slots_from_cross_domain_duplicates_but_not_rejected_domains() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy

    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"历史","queries":["航海记录"]},'
            '{"domain":"城市声景","queries":["AP 录音"]},'
            '{"domain":"材料工艺","queries":["ap  录音"]},'
            '{"domain":"航海技术","queries":[" AP 录音 ","航海记录"]}]}'
        ]
    )
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        llm_evaluation=False,
        max_domains=2,
        queries_per_domain=1,
    )
    await strategy.discover(_build_profile())
    assert client.calls == ["AP 录音", "航海记录"]
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_explore_spends_the_first_searches_on_distinct_domains() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy

    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"城市声景","queries":["街头采样","录音教程","声音地图"]},'
            '{"domain":"航海技术","queries":["远洋入门","导航设备"]},'
            '{"domain":"植物染色","queries":["蓝染手帕"]}]}'
        ]
    )
    expected = ["街头采样", "远洋入门", "蓝染手帕"]
    client = FakeBilibiliClient(
        {word: [{"bvid": f"BV{i}", "title": word}] for i, word in enumerate(expected)}
    )
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        concurrency=DiscoveryConcurrencyController(search_budget_total=9),
        llm_evaluation=False,
    )
    results = await strategy.discover(_build_profile())
    assert client.calls == expected
    assert [item.topic_group for item in results] == ["城市声景", "航海技术", "植物染色"]
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_explore_strategy_interleaves_domains_for_eval_fairness() -> None:
    """Two domains with equal novelty must be round-robin interleaved before
    the 30-item eval cap. Verifying via post-eval order works only when
    novelty (and therefore the exploration bonus) matches across domains;
    otherwise _sort_results re-ranks by score."""
    from openbiliclaw.discovery.strategies.strategies import ExploreStrategy

    llm_service = FakeLLMService(
        [
            """
            {
              "domains": [
                {
                  "domain": "声音景观",
                  "why_it_might_resonate": "扩展认知边界。",
                  "novelty_level": 0.7,
                  "queries": ["声音 文化"]
                },
                {
                  "domain": "城市建筑",
                  "why_it_might_resonate": "结构化理解。",
                  "novelty_level": 0.7,
                  "queries": ["城市 建筑"]
                }
              ]
            }
            """,
            (
                '[{"score": 0.82, "reason": "a"}, {"score": 0.82, "reason": "b"}, '
                '{"score": 0.82, "reason": "c"}, {"score": 0.82, "reason": "d"}]'
            ),
        ]
    )
    bilibili_client = FakeBilibiliClient(
        {
            "声音 文化": [
                {"bvid": "BVS1", "title": "S1", "author": "U", "mid": 1},
                {"bvid": "BVS2", "title": "S2", "author": "U", "mid": 2},
            ],
            "城市 建筑": [
                {"bvid": "BVC1", "title": "C1", "author": "U", "mid": 3},
                {"bvid": "BVC2", "title": "C2", "author": "U", "mid": 4},
            ],
        }
    )
    strategy = ExploreStrategy(
        llm_service=llm_service,
        bilibili_client=bilibili_client,
    )

    results = await strategy.discover(_build_profile(), limit=20)

    # With equal novelty, all four end up at the same blended score, so the
    # stable sort in _sort_results preserves the pre-eval interleave order:
    # depth0 → BVS1, BVC1; depth1 → BVS2, BVC2.
    bvids = [item.bvid for item in results]
    assert set(bvids) == {"BVS1", "BVS2", "BVC1", "BVC2"}
    # The crucial property: at least one C-domain item appears before BVS2,
    # proving each domain got a turn before the first one finished.
    assert bvids.index("BVC1") < bvids.index("BVS2")


@pytest.mark.asyncio
async def test_explore_fills_unused_domain_slots_without_losing_the_interest_anchor() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy

    terms = ["城市声景", "航海技术", "草木染色", "鸟类环志"]
    domains = [{"domain": name, "queries": [f"{name} 体验"]} for name in terms]
    domains.insert(1, {"domain": "电影拟音幕后", "queries": ["纪录片 拟音"]})
    llm = FakeLLMService([json.dumps({"domains": domains}, ensure_ascii=False)])
    client = FakeBilibiliClient({})
    budget = DiscoveryConcurrencyController(search_budget_total=12)
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        concurrency=budget,
        llm_evaluation=False,
    )
    expected = ["城市声景 体验", "航海技术 体验", "草木染色 体验", "纪录片 拟音", "鸟类环志 体验"]
    await strategy.discover(_build_profile())
    assert client.calls == expected[:4]
    budget.search_budget_total = 15
    await strategy.discover(_build_profile())
    assert client.calls[4:] == expected
    assert len(llm.calls) == 1


@dataclass
class _ExploreVectors:
    values: dict[str, list[float]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    async def embed(self, text: str, *, model: str) -> list[float]:
        self.calls.append(text)
        return self.values.get(text, [])


@pytest.mark.asyncio
async def test_explore_keeps_a_new_direction_when_unrelated_interest_vectors_collapse() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    known = ["围棋", "陶艺", "吉他", "壁画", "纪录片"]
    provider = _ExploreVectors(
        {
            "围棋": [1.0, 0.0],
            "陶艺": [1.0, 0.0],
            "吉他": [0.99, 0.05],
            "壁画": [0.98, 0.1],
            "纪录片": [0.0, 1.0],
            "帆船": [1.0, 0.0],
            "棋艺": [1.0, 0.0],
            "纪实影像": [0.1, 0.95],
        }
    )
    embeddings = EmbeddingService(provider)
    for name in known:
        await embeddings.embed(name)
    provider.calls.clear()
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name=name, category="爱好", weight=0.8) for name in known]
        )
    )
    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"围棋","queries":["围棋布局"]},'
            '{"domain":"棋艺","queries":["棋局复盘"]},'
            '{"domain":"纪实影像","queries":["纪实片"]},'
            '{"domain":"帆船","queries":["海上航行"]}]}'
        ]
    )
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm, bilibili_client=client, llm_evaluation=False, embedding_service=embeddings
    )

    await strategy.discover(profile)

    assert client.calls == ["海上航行"]
    assert provider.calls == ["棋艺", "纪实影像", "帆船"]


@pytest.mark.asyncio
@pytest.mark.parametrize("warm", [0, 2, 3, 4])
async def test_explore_checks_collisions_without_extra_provider_requests(warm: int) -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    names = ["围棋", "陶艺", "吉他", "壁画"]
    provider = _ExploreVectors({name: [1.0, 0.0] for name in [*names, "帆船"]})
    embeddings = EmbeddingService(provider)
    for name in names[:warm]:
        await embeddings.embed(name)
    provider.calls.clear()
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name=name, category="爱好", weight=0.8) for name in names]
        )
    )
    llm = FakeLLMService(['{"domains":[{"domain":"帆船","queries":["海上航行"]}]}'])
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm, bilibili_client=client, llm_evaluation=False, embedding_service=embeddings
    )

    await strategy.discover(profile)

    assert client.calls == (["海上航行"] if warm == 4 else [])
    assert provider.calls == (["帆船"] if warm else ["帆船", "围棋"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("names", "angles", "target"),
    [
        (["围棋", "陶艺", "吉他", "壁画"], [0.0, 0.0, 0.1, 0.2], 0.05),
        (["围棋", "陶艺", "吉他", "壁画"], [0.0, 0.05, 0.1, 0.2], 0.0),
        (["围棋", "棋谱", "吉他", "壁画"], [0.0, 0.0, 0.1, 0.2], 0.0),
        (["围棋", "！", "吉他", "壁画"], [0.0, 0.0, 0.1, 0.2], 0.0),
    ],
)
async def test_explore_requires_independent_evidence_of_an_exact_collision(
    names: list[str], angles: list[float], target: float
) -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    vectors = {name: [1.0, value] for name, value in zip(names, angles, strict=True)}
    provider = _ExploreVectors({**vectors, "帆船": [1.0, target]})
    embeddings = EmbeddingService(provider)
    for name in names:
        await embeddings.embed(name)
    provider.calls.clear()
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name=name, category="爱好", weight=0.8) for name in names]
        )
    )
    llm = FakeLLMService(['{"domains":[{"domain":"帆船","queries":["海上航行"]}]}'])
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm, bilibili_client=client, llm_evaluation=False, embedding_service=embeddings
    )

    await strategy.discover(profile)

    assert client.calls == []
    assert provider.calls == ["帆船"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("max_domains", "budget", "wanted"),
    [
        (1, 2, [("航海知识", "海图图例")]),
        (2, 1, [("航海知识", "海图图例")]),
        (2, 2, [("航海知识", "海图图例"), ("帆船", "帆船航行")]),
    ],
)
async def test_explore_collision_does_not_take_a_clear_domains_slot_or_query(
    max_domains: int, budget: int, wanted: list[tuple[str, str]]
) -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    names = ["围棋", "陶艺", "吉他", "壁画"]
    provider = _ExploreVectors(
        {**{name: [1.0, 0.0] for name in [*names, "帆船"]}, "航海知识": [0.0, 1.0]}
    )
    embeddings = EmbeddingService(provider)
    for name in names:
        await embeddings.embed(name)
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name=name, category="爱好", weight=0.8) for name in names]
        )
    )
    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"帆船","queries":["海图图例","帆船航行"]},'
            '{"domain":"航海知识","queries":["海图图例"],"why_it_might_resonate":"壁画"}]}'
        ]
    )
    client = FakeBilibiliClient(
        {
            "海图图例": [{"bvid": "BV1", "title": "海图图例"}],
            "帆船航行": [{"bvid": "BV2", "title": "帆船航行"}],
        }
    )
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        llm_evaluation=False,
        embedding_service=embeddings,
        max_domains=max_domains,
        queries_per_domain=1,
        concurrency=DiscoveryConcurrencyController(search_budget_total=budget * 3),
    )
    for _ in range(2):
        results = await strategy.discover(profile)
        assert client.calls == [word for _, word in wanted]
        assert [(card.topic_group, card.title) for card in results] == wanted
        client.calls.clear()
    assert len(llm.calls) == 1


@pytest.mark.asyncio
async def test_explore_skips_semantic_comparisons_without_interests() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    llm = FakeLLMService(['{"domains":[{"domain":"航海技术","queries":["帆船导航"]}]}'])
    client = FakeBilibiliClient({})
    provider = _ExploreVectors()
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        llm_evaluation=False,
        embedding_service=EmbeddingService(provider),
    )
    await strategy.discover(SoulProfile(deep_needs=["动手做东西"]))
    assert client.calls == ["帆船导航"]
    assert provider.calls == []


@pytest.mark.asyncio
async def test_explore_preserves_word_boundaries_and_reuses_warm_interest_vectors() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    provider = _ExploreVectors(
        {
            "film photography": [1.0, 0.0],
            "analog photography": [0.99, 0.1],
            "city planning": [0.0, 1.0],
        }
    )
    embeddings = EmbeddingService(provider)
    await embeddings.embed("Film Photography")
    provider.calls.clear()
    llm = FakeLLMService(
        [
            '{"domains":['
            '{"domain":"FilmPhotography","queries":["胶片基础"]},'
            '{"domain":"Analog Photography","queries":["胶片暗房"]},'
            '{"domain":"City Planning","queries":["城市街道"]}]}'
        ]
    )
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm, bilibili_client=client, llm_evaluation=False, embedding_service=embeddings
    )
    await strategy.discover(
        SoulProfile(
            preferences=PreferenceLayer(
                interests=[InterestTag(name="Film Photography", category="艺术", weight=0.9)]
            )
        )
    )
    assert provider.calls == ["analog photography", "city planning"]
    assert client.calls == ["城市街道"]


@pytest.mark.asyncio
async def test_explore_reuses_valid_interests_per_answer_and_retries_missing_vectors() -> None:
    from openbiliclaw.discovery.strategies.explore import ExploreStrategy
    from openbiliclaw.llm.embedding import EmbeddingService

    class Recovering(_ExploreVectors):
        async def embed(self, text: str, *, model: str) -> list[float]:
            vector = await super().embed(text, model=model)
            if text == "历史" and self.calls.count(text) == 1:
                return []
            return vector

    provider = Recovering(
        {
            "纪录片": [1.0, 0.0, 0.0],
            "历史": [0.0, 1.0, 0.0],
            "航海技术": [0.0, 0.0, 1.0],
            "历代兴衰": [0.0, 0.96, 0.04],
            "影像纪实": [0.96, 0.04, 0.0],
        }
    )
    reply = (
        '{"domains":['
        '{"domain":"航海技术","queries":["帆船导航"]},'
        '{"domain":"历代兴衰","queries":["朝代变迁"]},'
        '{"domain":"影像纪实","queries":["纪实影像"]}]}'
    )
    llm = FakeLLMService([reply, reply])
    client = FakeBilibiliClient({})
    strategy = ExploreStrategy(
        llm_service=llm,
        bilibili_client=client,
        llm_evaluation=False,
        embedding_service=EmbeddingService(provider, cache_size=0),
        domain_cache_ttl_seconds=0,
    )
    await strategy.discover(_build_profile())
    assert client.calls == ["帆船导航"]
    assert provider.calls.count("纪录片") == 1
    assert provider.calls.count("历史") == 2
    await strategy.discover(_build_profile())
    assert provider.calls.count("纪录片") == 2
    assert provider.calls.count("历史") == 3
