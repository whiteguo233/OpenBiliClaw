"""Exercise automatic searches through their public discovery entry points."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from openbiliclaw.discovery.strategies.douyin_direct import DouyinDirectStrategy
from openbiliclaw.discovery.strategies.tiktok import TiktokSearchStrategy, TiktokTagStrategy
from openbiliclaw.discovery.strategies.x import XSearchStrategy
from openbiliclaw.discovery.strategies.youtube import YoutubeSearchStrategy
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.prompts import parse_platform_search_terms
from openbiliclaw.soul.profile import (
    InterestDomain,
    InterestLayer,
    InterestSpecific,
    InterestTag,
    OnionProfile,
    PreferenceLayer,
    SoulProfile,
)
from openbiliclaw.soul.profile_views import (
    build_query_generation_profile_summary,
    set_topic_lifecycle_serialization,
    topic_lifecycle_serialization_enabled,
)
from openbiliclaw.sources.xhs_keyword_gen import generate_xhs_keywords


@dataclass
class _SearchRecorder:
    payload: str | None = None
    inputs: list[str] = field(default_factory=list)
    searches: list[str] = field(default_factory=list)
    systems: list[str] = field(default_factory=list)

    async def complete_structured_task(self, *, user_input: str, **kwargs: object) -> LLMResponse:
        self.inputs.append(user_input)
        self.systems.append(str(kwargs["system_instruction"]))
        if self.payload is None:
            raise RuntimeError("offline")
        return LLMResponse(content=self.payload, provider="offline")

    async def search_videos(self, query: str, *, limit: int) -> list[Any]:
        self.searches.append(query)
        return []

    async def get_tag_videos(self, tag: str, *, limit: int) -> list[Any]:
        self.searches.append(tag)
        return []

    async def search(self, query: str, *, product: str, limit: int) -> list[Any]:
        self.searches.append(query)
        return []

    async def search_aweme(self, keyword: str, *, limit: int) -> list[Any]:
        self.searches.append(keyword)
        return []


def _strategy(kind: str, recorder: _SearchRecorder, count: int = 2) -> Any:
    if kind == "x":
        return XSearchStrategy(recorder, recorder, keywords_per_run=count)
    if kind == "douyin":
        return DouyinDirectStrategy(recorder, recorder, sources=("search",), keywords_per_run=count)
    if kind == "youtube":
        return YoutubeSearchStrategy(recorder, recorder, queries_per_run=count)
    if kind == "tag":
        return TiktokTagStrategy(recorder, recorder, tags_per_run=count)
    return TiktokSearchStrategy(recorder, recorder, keywords_per_run=count)


_SOURCES = ("xhs", "x", "douyin", "youtube", "search", "tag")


async def _automatic_reply(
    kind: str, profile: SoulProfile, terms: list[str] | None, count: int = 2
) -> tuple[list[str], str]:
    key = {"tag": "tags", "youtube": "queries"}.get(kind, "keywords")
    recorder = _SearchRecorder(payload=json.dumps({key: terms}) if terms is not None else None)
    if kind == "xhs":
        issued = await generate_xhs_keywords(recorder, profile, count=count)
    else:
        await _strategy(kind, recorder, count).discover(profile)
        issued = recorder.searches
    assert len(recorder.inputs) == 1
    return issued, recorder.inputs[0]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_automatic_search_prefers_other_terms_before_capping_the_model_reply(
    kind: str,
) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("宇宙观测", "自然")],
            disliked_topics=["科普", "课程营销", "AI", "赞助 抽奖"],
        )
    )
    terms = ["科普", "课程营销话术", "ai", "赞助抽奖活动", "天文科普", "painting"]
    issued, _ = await _automatic_reply(kind, profile, terms)
    assert issued == ["天文科普", "painting"]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_unlisted_dislikes_still_deprioritize_generated_hashtags(kind: str) -> None:
    # Only a subset of exclusions fits in the query prompt.
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("野外观测", "自然")],
            disliked_topics=[*(f"其他避雷{i}" for i in range(140)), "科普"],
        )
    )
    issued, prompt = await _automatic_reply(
        kind, profile, ["#科普", "科 普", "野外观测", "古树观察"]
    )
    assert issued == ["野外观测", "古树观察"]
    assert "科普" not in prompt


@pytest.mark.parametrize("kind", _SOURCES)
async def test_failed_generation_prefers_interests_outside_current_dislikes(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name, "历史", weight=0.95 - index * 0.1)
                for index, name in enumerate(
                    ["科普", "课程营销合集", "古籍修复", "天文科普", "火星探测"]
                )
            ],
            disliked_topics=["科普", "课程营销"],
        )
    )
    issued, _ = await _automatic_reply(kind, profile, None)
    assert issued == ["古籍修复", "天文科普"]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_fewer_alternatives_preserve_search_supply_and_order(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("科普", "栏目")],
            disliked_topics=["科普", "课程营销"],
        )
    )
    for terms, expected in [
        (["科普", "课程营销"], ["科普", "课程营销"]),
        (["课程营销", "科普", "野外观测"], ["野外观测", "课程营销", "科普"]),
    ]:
        issued, _ = await _automatic_reply(kind, profile, terms, count=3)
        assert issued == expected


@pytest.mark.parametrize("kind", ["x", "douyin", "tag", "search", "youtube"])
async def test_direct_search_inputs_remain_separate_from_automatic_exclusions(kind: str) -> None:
    profile = SoulProfile(preferences=PreferenceLayer(disliked_topics=["科普"]))
    recorder = _SearchRecorder()
    if kind == "douyin":
        await DouyinDirectStrategy(
            recorder, recorder, sources=("search",), seed_keywords=("科普",)
        ).discover(profile)
    elif kind == "tag":
        await TiktokTagStrategy(recorder, recorder, tags=("科普",), tags_per_run=1).discover(
            profile
        )
    else:
        await _strategy(kind, recorder).discover(profile, queries=["科普"])
    assert recorder.searches == ["科普"]
    assert recorder.inputs == []


@pytest.mark.parametrize("kind", _SOURCES)
async def test_search_request_preserves_the_view_and_uses_only_the_actual_count(kind: str) -> None:
    recorder = _SearchRecorder()
    for count, interest in [(1, "鸟类 迁徙"), (4, '版画 "套色"')]:
        profile = SoulProfile(
            preferences=PreferenceLayer(
                interests=[InterestTag(name=interest, category="专题")],
                disliked_topics=["促销 抽奖"],
            ),
            deep_needs=["看懂实践方法"],
        )
        if kind == "xhs":
            await generate_xhs_keywords(recorder, profile, count=count)
        else:
            await _strategy(kind, recorder, count).discover(profile)
        system = recorder.systems[-1]
        user = recorder.inputs[-1]
        view = build_query_generation_profile_summary(profile)
        assert "disliked_topics" in system
        assert "user" in system
        assert not any(fixed in system for fixed in ("3 到 6", "4 到 8", "5 到 8"))
        section = {"youtube": "max_queries", "search": "max_keywords", "tag": "max_tags"}.get(kind)
        if section:
            assert section in system
            assert json.loads(user) == {"profile": view, section: count}
            data = user
        else:
            head, body = user.split("\n", 1)
            data, tail = body.rsplit("\n</profile_summary>", 1)
            assert head == "<profile_summary>"
            assert json.loads(data) == view
            assert f"输出 {count} 个" in tail
        assert data == json.dumps(
            json.loads(data), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    assert len(recorder.inputs) == 2
    assert recorder.systems[0] == recorder.systems[1]


async def _search_terms(kind: str, array: str) -> list[str]:
    key = {"youtube": "queries", "tag": "tags"}.get(kind, "keywords")
    recorder = _SearchRecorder(payload='{"' + key + '":' + array)
    profile = SoulProfile(
        preferences=PreferenceLayer(interests=[InterestTag(name="摄影", category="艺术")])
    )
    if kind == "xhs":
        terms = await generate_xhs_keywords(recorder, profile, count=2)
    else:
        await _strategy(kind, recorder).discover(profile)
        terms = recorder.searches
    assert len(recorder.inputs) == 1
    return terms


@pytest.mark.parametrize("kind", _SOURCES)
async def test_invalid_terms_never_consume_a_search_slot(kind: str) -> None:
    array = '[null,true,13,{"text":"错"},["错"],"  "," 版画","版画 ","景泰蓝"]}'
    assert await _search_terms(kind, array) == ["版画", "景泰蓝"]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_model_format_ellipses_do_not_replace_real_searches(kind: str) -> None:
    array = '[" ... ","…","……","版画","景泰蓝"]}'
    assert await _search_terms(kind, array) == ["版画", "景泰蓝"]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_incomplete_search_answer_keeps_only_finished_terms(kind: str) -> None:
    assert await _search_terms(kind, '["版画", "景泰蓝", "没有结束') == ["版画", "景泰蓝"]
    assert await _search_terms(kind, '"不能拆成单字"}') == ["摄影"]
    assert await _search_terms(kind, "[null, false, 2]}") == ["摄影"]
    expected = ["摄影"] if kind in {"xhs", "x", "douyin"} else []
    assert await _search_terms(kind, "[]}") == expected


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


async def test_tiktok_requests_only_the_unfilled_tag_slots() -> None:
    profile = SoulProfile(core_traits=["有耐心"])
    recorder = _SearchRecorder(payload='{"tags":["BIRDS","plants","sailing","kayak"]}')
    strategy = TiktokTagStrategy(
        recorder, recorder, tags_per_run=3, tags=("#birds", "BIRDS", "  ", "plants")
    )
    await strategy.discover(profile)
    (prompt,) = recorder.inputs
    assert json.loads(prompt)["max_tags"] == 1
    assert "max_tags" in recorder.systems[0]
    assert "birds" not in prompt and "plants" not in prompt
    assert recorder.searches == ["birds", "plants", "sailing"]


@pytest.mark.parametrize(
    ("payload", "extra"),
    [
        ('{"tags":["#BIRDS","sailing"]}', ["sailing", "oldhouses"]),
        ('{"tags":["BIRDS"]}', []),
        ('{"tags":[]}', []),
        ('{"tags":["BIRDS","plants","sailing","kayak"]}', ["sailing", "kayak"]),
    ],
)
async def test_full_tag_reply_colliding_with_configuration_uses_visible_interest(
    payload: str, extra: list[str]
) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name=name, category="户外")
                for name in ["birds", "sailing", "old houses", "星空"]
            ]
        )
    )
    recorder = _SearchRecorder(payload=payload)
    strategy = TiktokTagStrategy(
        recorder, recorder, tags_per_run=4, tags=("#birds", "BIRDS", "plants")
    )
    await strategy.discover(profile)
    assert len(recorder.inputs) == 1
    assert recorder.searches == ["birds", "plants", *extra]


@pytest.mark.parametrize("kind", ["tag", "search"])
async def test_tiktok_resolves_a_whole_answer_of_category_echoes_in_returned_order(
    kind: str,
) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name="城市观鸟", category="自然", weight=0.6),
                InterestTag(name="film photography", category="Art", weight=0.8),
                InterestTag(name="候鸟迁徙", category="自然", weight=0.9),
            ]
        )
    )
    recorder = _SearchRecorder(payload='{"tags":["#ART","自然"],"keywords":["ART","自然"]}')
    strategy = _strategy(kind, recorder)
    await strategy.discover(profile)
    first = "filmphotography" if kind == "tag" else "film photography"
    assert recorder.searches == [first, "候鸟迁徙"]
    await strategy.discover(profile, queries=["ART", "自然"])
    assert recorder.searches[2:] == ["ART", "自然"]
    assert len(recorder.inputs) == 1


@pytest.mark.parametrize("kind", ["tag", "search"])
@pytest.mark.parametrize("guard", ["named", "disliked", "collision", "mixed", "single", "filler"])
async def test_tiktok_keeps_ambiguous_and_exploratory_model_terms(kind: str, guard: str) -> None:
    art = InterestTag(name="胶片摄影", category="艺术")
    nature = InterestTag(name="候鸟迁徙", category="自然")
    profile = SoulProfile(preferences=PreferenceLayer(interests=[art, nature]))
    terms = ["艺术", "自然"]
    if guard == "named":
        profile.preferences.interests.append(InterestTag("自然", "其他"))
    elif guard == "disliked":
        profile.preferences.disliked_topics.append(art.name)
    elif guard == "collision":
        nature.name = art.name
    elif guard == "mixed":
        terms[1] = "寺庙建筑"
    elif guard == "single":
        terms.pop()
    elif guard == "filler":
        art.name = "..."
    recorder = _SearchRecorder(payload=json.dumps({"tags": terms, "keywords": terms}))
    await _strategy(kind, recorder).discover(profile)
    assert recorder.searches == terms


@pytest.mark.parametrize("kind", ["tag", "search"])
async def test_tiktok_uses_specific_interests_under_self_named_domains(kind: str) -> None:
    profile = OnionProfile(
        interest=InterestLayer(
            likes=[
                InterestDomain("自然", specifics=[InterestSpecific("城市观鸟")]),
                InterestDomain("艺术", specifics=[InterestSpecific("胶片摄影")]),
            ]
        )
    )
    recorder = _SearchRecorder(payload='{"tags":["艺术","自然"],"keywords":["艺术","自然"]}')
    await _strategy(kind, recorder).discover(profile)
    assert recorder.searches == ["胶片摄影", "城市观鸟"]


async def test_tiktok_keeps_distinct_categories_when_a_specific_tag_is_configured() -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("城市观鸟", "自然"), InterestTag("暗房冲洗", "摄影")]
        )
    )
    recorder = _SearchRecorder(payload='{"tags":["自然","摄影"]}')
    strategy = TiktokTagStrategy(recorder, recorder, tags=("#城市观鸟",), tags_per_run=3)
    await strategy.discover(profile)
    assert recorder.searches == ["城市观鸟", "自然", "摄影"]


@pytest.mark.parametrize("kind", ["tag", "search"])
async def test_tiktok_preserves_clear_search_terms_inside_specific_interests(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("古典音乐欣赏", "古典音乐"),
                InterestTag("film cameras", "Film"),
                InterestTag("painting", "AI"),
            ]
        )
    )
    terms = ["古典音乐", "FILM", "AI"]
    recorder = _SearchRecorder(payload=json.dumps({"tags": terms, "keywords": terms}))
    await _strategy(kind, recorder, 3).discover(profile)
    assert recorder.searches == ["古典音乐", "FILM", "painting"]


@pytest.mark.parametrize("kind", _SOURCES)
async def test_search_replaces_the_category_next_to_a_specific_interest(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("鸟类迁徙", "自然", weight=0.9),
                InterestTag("苔藓种植", "自然", weight=0.8),
                InterestTag("暗房冲洗", "摄影", weight=0.7),
            ]
        )
    )
    terms = ["自然", "鸟类迁徙", "暗房冲洗"]
    key = {"tag": "tags", "youtube": "queries"}.get(kind, "keywords")
    recorder = _SearchRecorder(payload=json.dumps({key: terms}))
    if kind == "xhs":
        issued = await generate_xhs_keywords(recorder, profile, count=4)
    else:
        await _strategy(kind, recorder, 4).discover(profile)
        issued = recorder.searches

    assert issued == ["苔藓种植", "鸟类迁徙", "暗房冲洗"]
    assert len(recorder.inputs) == 1


@pytest.mark.parametrize("kind", _SOURCES)
async def test_several_unambiguous_categories_can_accompany_a_named_interest(kind: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("陶器修补", "手艺"),
                InterestTag("自然录音", "音乐"),
                InterestTag("风暴追踪", "气象"),
            ]
        )
    )
    key = {"tag": "tags", "youtube": "queries"}.get(kind, "keywords")
    recorder = _SearchRecorder(payload=json.dumps({key: ["音乐", "风暴追踪", "手艺"]}))
    if kind == "xhs":
        issued = await generate_xhs_keywords(recorder, profile, count=4)
    else:
        await _strategy(kind, recorder, 4).discover(profile)
        issued = recorder.searches

    assert issued == ["自然录音", "风暴追踪", "陶器修补"]
    assert len(recorder.inputs) == 1


@pytest.mark.parametrize("corroborated", [False, True])
def test_one_category_next_to_a_different_interest_needs_hierarchy_support(
    corroborated: bool,
) -> None:
    summary: dict[str, object] = {
        "interests": [
            {"category": "文物", "name": "漆器修复"},
            {"category": "手艺", "name": "手工装帧"},
        ]
    }
    if corroborated:
        summary["interest_domains"] = [{"domain": "文物", "specifics": ["漆器修复"]}]
    terms = ["文物", "手工装帧"]
    expected = ["漆器修复", "手工装帧"] if corroborated else terms
    assert (
        parse_platform_search_terms({"queries": terms}, key="queries", summary=summary) == expected
    )
    assert parse_platform_search_terms({"queries": ["文物"]}, key="queries", summary=summary) == [
        "文物"
    ]


@pytest.mark.parametrize(
    ("domain", "extra"),
    [
        ("手艺", "苇席编织"),  # The flat view omitted a second child.
        ("表演", "音乐"),  # A category also appears as an independent name.
    ],
)
def test_mixed_reply_respects_ambiguity_visible_only_in_the_hierarchy(
    domain: str, extra: str
) -> None:
    summary: dict[str, object] = {
        "interests": [
            {"category": "音乐", "name": "自然录音"},
            {"category": "手艺", "name": "陶器修补"},
            {"category": "气象", "name": "风暴追踪"},
        ],
        "interest_domains": [{"domain": domain, "specifics": [extra]}],
    }
    terms = ["音乐", "风暴追踪", "手艺"]
    assert (
        parse_platform_search_terms({"keywords": terms}, key="keywords", summary=summary) == terms
    )


@pytest.mark.parametrize("kind", ["search", "tag"])
@pytest.mark.parametrize("disliked", ["苔藓种植", "苔藓"])
async def test_a_category_never_expands_to_a_disliked_phrase(kind: str, disliked: str) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("鸟类迁徙", "自然"), InterestTag("苔藓种植", "自然")],
            disliked_topics=[disliked],
        )
    )
    terms = ["自然", "鸟类迁徙"]
    recorder = _SearchRecorder(payload=json.dumps({"keywords": terms, "tags": terms}))
    await _strategy(kind, recorder).discover(profile)
    assert recorder.searches == terms


@pytest.mark.parametrize(
    "terms",
    [
        ["自然", "暗房冲洗"],  # a child of a different category
        ["自然", "鸟类迁徙", "出海观星"],  # an exploratory term
        ["自然", "鸟类迁徙", "苔藓种植"],  # already covers both available children
        ["自然", "摄影", "鸟类迁徙"],  # only one of the categories is grounded
    ],
)
async def test_mixed_answers_require_a_distinct_unused_interest_for_every_category(
    terms: list[str],
) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("鸟类迁徙", "自然"),
                InterestTag("苔藓种植", "自然"),
                InterestTag("暗房冲洗", "摄影"),
            ]
        )
    )
    recorder = _SearchRecorder(payload=json.dumps({"queries": terms}))
    await _strategy("youtube", recorder, 4).discover(profile)
    assert recorder.searches == terms


@pytest.mark.parametrize(
    ("name", "expected"),
    [("oil painting", "oilpainting"), ("AI tools workshop", "设计"), ("AI", "设计")],
)
async def test_generated_tags_check_dislikes_before_removing_spaces(
    name: str, expected: str
) -> None:
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag("画图", "设计"), InterestTag(name, "设计")],
            disliked_topics=["AI"],
        )
    )
    recorder = _SearchRecorder(payload=json.dumps({"tags": ["设计", "画图"]}))
    await _strategy("tag", recorder).discover(profile)
    assert recorder.searches == [expected, "画图"]
