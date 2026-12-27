from __future__ import annotations

import json

import pytest

from openbiliclaw.llm.base import (
    LLMAuthError,
    LLMBudgetExhaustedError,
    LLMRateLimitError,
    LLMResponse,
)
from openbiliclaw.llm.service import LLMProviderExecutionError


class FakeRegistry:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[list[dict[str, str]]] = []

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        json_mode: bool = False,
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(content=self.content, provider="openai")


class FakeStructuredService:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls: list[dict[str, object]] = []

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
    ) -> LLMResponse:
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "user_input": user_input,
                "history": history,
            }
        )
        return LLMResponse(content=self.content, provider="openai")


class SequenceStructuredService:
    def __init__(self, contents: list[str]) -> None:
        self.contents = list(contents)
        self.calls: list[dict[str, object]] = []

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
    ) -> LLMResponse:
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "user_input": user_input,
                "history": history,
            }
        )
        content = self.contents.pop(0)
        return LLMResponse(content=content, provider="openai")


_VALID_PROFILE_PAYLOAD = json.dumps(
    {
        "personality_portrait": (
            "你这人不是随便被内容推着走的类型，心里有一套自己的筛子。"
            "你需要事情有意思，也需要它说得通；只热闹不扎实会让你很快失去耐心，"
            "只严肃不鲜活又会让你觉得生活被拧得太紧。你更舒服的状态，是在松弛和较真之间自由切换，"
            "既能接住轻松的情绪能量，也愿意花时间把一件事拆到里面看。最近你的节奏像是在重新校准："
            "一边保留玩心，一边想把判断、能力和生活秩序都捋得更清楚。"
        ),
        "core_traits": ["杂食", "较真", "自我节奏感强"],
        "cognitive_style": ["会先看结构", "对信息密度敏感"],
        "motivational_drivers": ["保持有趣", "把事情想明白"],
        "current_phase": "最近在把轻松感和认真感重新调到一个更舒服的位置。",
        "values": ["真实", "成长"],
        "life_stage": "稳定积累阶段",
        "deep_needs": ["在玩乐与正经之间自由切换的空间", "不被打扰的深度专注时间"],
    },
    ensure_ascii=False,
)


@pytest.mark.asyncio
async def test_profile_builder_creates_soul_profile_from_json() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": (
                    "我觉得你是那种看视频之前会先看弹幕密度的人。"
                    "你不是随便刷刷就完了，"
                    "你得看明白——不管是技术原理还是游戏数值平衡，"
                    "你都得追到底层逻辑那一层才算消化完。"
                    "心理学上这叫场独立型认知——"
                    "就是你处理信息时不太受表面包装影响，会自己去拆结构。"
                    "你的开放性其实很高，但挑剔度也很高。"
                    "这不矛盾——你是选择性开放，"
                    "不是什么都接受，而是对好东西的接收天线特别灵敏。"
                    "最近的你看起来在做一件事："
                    "在信息洪流和个人生活之间找平衡点。"
                    "一边追前沿科技，一边练传统功法——"
                    "这在心理学里叫自主感和胜任感都到位了，开始补身心整合。"
                    "不是焦虑，是进阶。"
                ),
                "core_traits": ["理性", "好奇", "谨慎"],
                "cognitive_style": ["会先看结构", "对证据比较敏感", "偏好把问题讲透"],
                "motivational_drivers": ["建立判断确定性", "持续扩展理解边界"],
                "current_phase": "最近更像在一边吸收高密度信息，一边整理自己的判断框架。",
                "values": ["真实", "成长"],
                "life_stage": "处于探索与积累阶段",
                "deep_needs": ["被理解", "持续成长"],
            },
            ensure_ascii=False,
        )
    )

    profile = await ProfileBuilder(service).build(
        history=[{"title": "AI 视频", "author": "科技UP主"}],
        preference={"interests": [{"name": "科技", "category": "知识"}]},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.personality_portrait.startswith("我觉得你是那种")
    assert profile.core_traits == ["理性", "好奇", "谨慎"]
    assert profile.cognitive_style == ["会先看结构", "对证据比较敏感", "偏好把问题讲透"]
    assert profile.motivational_drivers == ["建立判断确定性", "持续扩展理解边界"]
    assert profile.current_phase == "最近更像在一边吸收高密度信息，一边整理自己的判断框架。"
    assert profile.values == ["真实", "成长"]
    assert profile.life_stage == "处于探索与积累阶段"
    assert profile.deep_needs == ["被理解", "持续成长"]
    assert service.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        LLMAuthError("credentials rejected"),
        LLMBudgetExhaustedError("local calls exhausted"),
        LLMRateLimitError("429 cooldown"),
        LLMProviderExecutionError("no provider was available"),
        LLMProviderExecutionError("requested model not found"),
    ],
)
async def test_profile_build_does_not_resend_history_for_provider_failures(
    error: Exception,
) -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    class _Unavailable:
        calls = 0

        async def complete_structured_task(self, **_: object) -> LLMResponse:
            self.calls += 1
            raise error

    service = _Unavailable()
    with pytest.raises(SoulProfileBuildError) as failure:
        await ProfileBuilder(service).build(
            history=[{"title": "胶片扫描"}] * 120,
            preference={"interests": [{"name": "摄影"}]},
            awareness_notes=[],
            active_insights=[],
        )
    assert failure.value.__cause__ is error
    assert service.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    [
        "AUTH_FAILED",
        "POLICY_INVALID",
        "LEDGER_TAMPERED",
        "QUOTA_EXCEEDED",
        "BALANCE_LOW",
        "RATE_LIMITED",
        "CONTRACT_MISMATCH",
        "UNSUPPORTED_TASK",
    ],
)
async def test_profile_build_does_not_repair_typed_sponsored_rejections(code: str) -> None:
    from openbiliclaw.llm.sponsored_errors import error_from_payload
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    cause = error_from_payload({"code": code})

    class _Rejected:
        calls = 0

        async def complete_structured_task(self, **_: object) -> LLMResponse:
            self.calls += 1
            raise LLMProviderExecutionError("structured task failed") from cause

    service = _Rejected()
    with pytest.raises(SoulProfileBuildError) as failure:
        await ProfileBuilder(service).build(
            history=[{"title": "胶片扫描"}] * 120,
            preference={},
            awareness_notes=[],
            active_insights=[],
        )
    assert service.calls == 1
    assert failure.value.__cause__ is not None
    assert failure.value.__cause__.__cause__ is cause


@pytest.mark.asyncio
async def test_smaller_profile_can_recover_from_a_sponsored_input_limit() -> None:
    from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    class _Oversized:
        sizes: list[int]

        def __init__(self) -> None:
            self.sizes = []

        async def complete_structured_task(self, **kwargs: object) -> LLMResponse:
            self.sizes.append(len(str(kwargs["user_input"])))
            if len(self.sizes) == 1:
                raise LLMProviderExecutionError("task failed") from SponsoredRequestTooLargeError()
            return LLMResponse(content=_VALID_PROFILE_PAYLOAD)

    service = _Oversized()
    result = await ProfileBuilder(service).build(
        history=[{"title": f"摄影教程{index}"} for index in range(120)],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )
    assert result.personality_portrait
    assert len(service.sizes) == 2
    assert service.sizes[1] < service.sizes[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["", '{"personality_portrait":"string"}\n'])
async def test_profile_build_recovers_wrapped_valid_answer_without_replay(prefix: str) -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    result = json.loads(_VALID_PROFILE_PAYLOAD)
    service = SequenceStructuredService([prefix + json.dumps({"result": {"profile": result}})])
    profile = await ProfileBuilder(service).build(
        history=[], preference={"disliked_topics": ["广告"]}, awareness_notes=[], active_insights=[]
    )
    assert profile.personality_portrait == result["personality_portrait"]
    assert profile.core_traits == result["core_traits"]
    assert len(service.calls) == 1


@pytest.mark.asyncio
async def test_profile_build_rejects_nested_portrait_instead_of_saving_python_repr() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    service = FakeStructuredService(json.dumps({"personality_portrait": [{"note": "x" * 60}]}))
    with pytest.raises(SoulProfileBuildError, match="portrait"):
        await ProfileBuilder(service).build(
            history=[], preference={}, awareness_notes=[], active_insights=[]
        )


@pytest.mark.asyncio
async def test_profile_build_rejects_multiple_portraits_instead_of_guessing() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    first = json.loads(_VALID_PROFILE_PAYLOAD)
    second = {**first, "personality_portrait": "另一份画像，无法确定属于哪个用户。" * 3}
    service = FakeStructuredService(json.dumps([first, second]))
    with pytest.raises(SoulProfileBuildError, match="JSON object"):
        await ProfileBuilder(service).build(
            history=[], preference={}, awareness_notes=[], active_insights=[]
        )


@pytest.mark.asyncio
async def test_profile_build_drops_non_text_preferences_and_nonfinite_confidence() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    result = json.loads(_VALID_PROFILE_PAYLOAD)
    result.update(
        core_traits=[None, False, " 好奇 ", {"trait": "猜测"}, ["错误"]],
        life_stage={"phase": "工作中"},
        current_phase=["探索"],
        mbti={
            "type": "ENTP",
            "confidence": "Infinity",
            "inferred_from": ["手动确认", {"k": 1}],
            "dimensions": {"SN": {"pole": "N", "strength": "Infinity"}},
        },
    )
    profile = await ProfileBuilder(FakeStructuredService(json.dumps(result))).build(
        history=[], preference={}, awareness_notes=[], active_insights=[]
    )
    assert profile.core_traits == ["好奇"]
    assert profile.life_stage == ""
    assert "探索" not in profile.current_phase
    assert profile._raw_mbti["inferred_from"] == ["手动确认"]
    assert profile._raw_mbti["confidence"] == 0.0
    assert profile._raw_mbti["dimensions"]["SN"]["strength"] == 0.5


@pytest.mark.asyncio
async def test_profile_builder_retries_with_compact_history_after_invalid_json() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = SequenceStructuredService(
        [
            "The request was rejected because it was considered high risk",
            _VALID_PROFILE_PAYLOAD,
        ]
    )

    profile = await ProfileBuilder(service).build(
        history=[{"title": f"标题 {idx}", "author": "作者"} for idx in range(120)],
        preference={"interests": [{"name": "科技", "category": "知识"}]},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.core_traits == ["杂食", "较真", "自我节奏感强"]
    assert len(service.calls) == 2
    assert "history omitted after profile-build retry" in str(service.calls[1]["user_input"])


@pytest.mark.asyncio
async def test_profile_builder_raises_on_invalid_json() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    with pytest.raises(SoulProfileBuildError, match="invalid JSON"):
        await ProfileBuilder(FakeStructuredService("not-json")).build(
            history=[{"title": "AI 视频"}],
            preference={},
            awareness_notes=[],
            active_insights=[],
        )


@pytest.mark.asyncio
async def test_profile_builder_raises_on_empty_response() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    with pytest.raises(SoulProfileBuildError, match="empty soul profile"):
        await ProfileBuilder(FakeStructuredService("")).build(
            history=[{"title": "AI 视频"}],
            preference={},
            awareness_notes=[],
            active_insights=[],
        )


@pytest.mark.asyncio
async def test_profile_builder_raises_when_portrait_is_too_short() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": "过短描述",
                "core_traits": ["理性", "好奇", "谨慎"],
                "cognitive_style": ["会先看结构"],
                "motivational_drivers": ["建立判断确定性"],
                "current_phase": "最近在整理判断。",
                "values": ["真实", "成长"],
                "life_stage": "探索阶段",
                "deep_needs": ["被理解"],
            },
            ensure_ascii=False,
        )
    )

    with pytest.raises(SoulProfileBuildError, match="expected 30-500 chars"):
        await ProfileBuilder(service).build(
            history=[{"title": "AI 视频"}],
            preference={},
            awareness_notes=[],
            active_insights=[],
        )


@pytest.mark.asyncio
async def test_profile_builder_accepts_slightly_long_real_model_portrait() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    portrait = (
        "你这人不是那种被内容推着走的人，心里一直有一套自己的筛子。"
        "你需要事情有趣，也需要它说得通；只热闹不扎实会让你很快失去耐心，"
        "只严肃不鲜活又会让你觉得生活被拧得太紧。你更舒服的状态，"
        "是在松弛和较真之间自由切换，既能接住轻松的情绪能量，"
        "也愿意花时间把一件事拆到里面看。你对世界的兴趣不只是消费，"
        "更像是在找一种能让自己持续长出判断力的生活方式。最近你的节奏像是在重新校准："
        "一边保留玩心，一边想把判断、能力和生活秩序都捋得更清楚。"
        "这种状态并不焦虑，反而说明你开始更在意什么东西真正值得留下。"
        "你不想被单一身份框住，也不太愿意为了迎合外界节奏放弃自己的好奇心。"
        "所以你真正看重的不是某一个固定标签，而是自己能不能在不断变化的内容和生活里，"
        "仍然保留判断、选择和重新出发的余地。"
    )
    assert len(portrait) > 320

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": portrait,
                "core_traits": ["杂食", "较真", "自我节奏感强"],
                "cognitive_style": ["会先看结构"],
                "motivational_drivers": ["把事情想明白"],
                "current_phase": "最近在重新校准自己的节奏。",
                "values": ["真实", "成长"],
                "life_stage": "稳定积累阶段",
                "deep_needs": ["保留自由切换的空间"],
            },
            ensure_ascii=False,
        )
    )

    profile = await ProfileBuilder(service).build(
        history=[{"title": "AI 视频"}],
        preference={"interests": [{"name": "科技"}]},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.personality_portrait == portrait


@pytest.mark.asyncio
async def test_profile_builder_defaults_missing_auxiliary_list_fields() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    payload = json.loads(_VALID_PROFILE_PAYLOAD)
    payload.pop("motivational_drivers")
    service = FakeStructuredService(json.dumps(payload, ensure_ascii=False))

    profile = await ProfileBuilder(service).build(
        history=[{"title": "AI 视频"}],
        preference={"interests": [{"name": "科技"}]},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.motivational_drivers == []
    assert profile.core_traits == ["杂食", "较真", "自我节奏感强"]


@pytest.mark.asyncio
async def test_profile_builder_allows_missing_preference_data() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": "喜欢长期积累、偏好深度内容、处理信息比较审慎的人。" * 8,
                "core_traits": ["理性", "自驱", "克制"],
                "cognitive_style": ["偏好先想清楚再表态", "对信息密度要求较高"],
                "motivational_drivers": ["确认方向", "积累长期能力"],
                "current_phase": "最近更像在稳定积累，不急着追逐表面热度。",
                "values": ["成长", "真实"],
                "life_stage": "稳定积累阶段",
                "deep_needs": ["确认方向", "持续成长"],
            },
            ensure_ascii=False,
        )
    )

    profile = await ProfileBuilder(service).build(
        history=[{"title": "AI 视频"}],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.core_traits == ["理性", "自驱", "克制"]


@pytest.mark.asyncio
async def test_profile_builder_can_use_unified_service() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": (
                    "我觉得你是那种看视频之前会先看弹幕密度的人。"
                    "你不是随便刷刷就完了，"
                    "你得看明白——不管是技术原理还是游戏数值平衡，"
                    "你都得追到底层逻辑那一层才算消化完。"
                    "心理学上这叫场独立型认知——"
                    "就是你处理信息时不太受表面包装影响，会自己去拆结构。"
                    "你的开放性其实很高，但挑剔度也很高。"
                    "这不矛盾——你是选择性开放，"
                    "不是什么都接受，而是对好东西的接收天线特别灵敏。"
                    "最近的你看起来在做一件事："
                    "在信息洪流和个人生活之间找平衡点。"
                    "一边追前沿科技，一边练传统功法——"
                    "这在心理学里叫自主感和胜任感都到位了，开始补身心整合。"
                    "不是焦虑，是进阶。"
                ),
                "core_traits": ["理性", "好奇", "谨慎"],
                "cognitive_style": ["会先看结构", "偏好讲透"],
                "motivational_drivers": ["扩大理解边界"],
                "current_phase": "最近更像在主动扩张认知边界。",
                "values": ["真实", "成长"],
                "life_stage": "处于探索与积累阶段",
                "deep_needs": ["被理解", "持续成长"],
            },
            ensure_ascii=False,
        )
    )

    profile = await ProfileBuilder(service).build(
        history=[{"title": "AI 视频"}],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )

    assert profile.core_traits == ["理性", "好奇", "谨慎"]
    assert service.calls


@pytest.mark.asyncio
async def test_profile_builder_injects_old_friend_tone_in_prompt() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": (
                    "我觉得你是那种看视频之前会先看弹幕密度的人。"
                    "你不是随便刷刷就完了，"
                    "你得看明白——不管是技术原理还是游戏数值平衡，"
                    "你都得追到底层逻辑那一层才算消化完。"
                    "心理学上这叫场独立型认知——"
                    "就是你处理信息时不太受表面包装影响，会自己去拆结构。"
                    "你的开放性其实很高，但挑剔度也很高。"
                    "这不矛盾——你是选择性开放，"
                    "不是什么都接受，而是对好东西的接收天线特别灵敏。"
                    "最近的你看起来在做一件事："
                    "在信息洪流和个人生活之间找平衡点。"
                    "一边追前沿科技，一边练传统功法——"
                    "这在心理学里叫自主感和胜任感都到位了，开始补身心整合。"
                    "不是焦虑，是进阶。"
                ),
                "core_traits": ["理性", "好奇", "谨慎"],
                "cognitive_style": ["会先看结构", "偏好讲透"],
                "motivational_drivers": ["扩大理解边界"],
                "current_phase": "最近更像在主动扩张认知边界。",
                "values": ["真实", "成长"],
                "life_stage": "处于探索与积累阶段",
                "deep_needs": ["被理解", "持续成长"],
            },
            ensure_ascii=False,
        )
    )

    await ProfileBuilder(service).build(
        history=[{"title": "国际新闻", "author": "时事UP"}],
        preference={},
        awareness_notes=[
            {
                "date": "2026-03-20",
                "observation": "最近会在高信息密度内容里停留更久。",
                "trend": "更偏向讲透结构，而不是只看热点结论。",
            }
        ],
        active_insights=[
            {
                "hypothesis": "用户可能在通过深度内容建立判断确定性。",
                "confidence": 0.71,
            }
        ],
    )

    assert "朋友" in str(service.calls[0]["system_instruction"])
    assert "人格画像" in str(service.calls[0]["system_instruction"])
    assert "core_traits" in str(service.calls[0]["system_instruction"])
    assert "<recent_awareness>" in str(service.calls[0]["user_input"])
    assert "<active_insights>" in str(service.calls[0]["user_input"])


async def test_profile_rebuild_limits_observations_without_losing_snapshot_provenance() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    observations = [
        {
            "date": "2026-12-15",
            "observation": f"观察 {index}",
            "trend": "更喜欢完整对照",
            "note_id": f"trace-{index}",
            "source_event_ids": list(range(1000)),
            "source_event_ids_approximate": True,
        }
        for index in range(100)
    ]
    result = await ProfileBuilder(service).build(
        history=[], preference={}, awareness_notes=observations, active_insights=[]
    )

    prompt = str(service.calls[0]["user_input"])
    rows = json.loads(prompt.split("<recent_awareness>")[1].split("</recent_awareness>")[0])
    assert [row["observation"] for row in rows] == [f"观察 {i}" for i in range(70, 100)]
    assert rows[-1]["trend"] == "更喜欢完整对照"
    assert "source_event_ids" not in prompt
    assert "trace-" not in prompt
    assert [note.note_id for note in result.recent_awareness] == [
        f"trace-{i}" for i in range(92, 100)
    ]
    assert result.recent_awareness[-1].source_event_ids == list(range(1000))
    assert result.recent_awareness[-1].source_event_ids_approximate
    assert len(observations) == 100
    assert observations[-1]["source_event_ids"] == list(range(1000))


async def test_profile_rebuild_keeps_confirmations_but_limits_unverified_hypotheses() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    insights = [
        {"hypothesis": "我做摄影教学", "user_verdict": "confirmed"},
        {"hypothesis": "会留意布光", "validated": True, "evidence": ["收藏了打光教程"]},
        *[{"hypothesis": f"猜想 {i}", "confidence": 0.6} for i in range(100)],
        {"hypothesis": "错误的职业判断", "user_verdict": "rejected", "confidence": 0.99},
        {"hypothesis": " "},
    ]
    profile = await ProfileBuilder(service).build(
        history=[],
        preference={"disliked_topics": ["假测评"]},
        awareness_notes=[],
        active_insights=insights,
    )

    prompt = str(service.calls[0]["user_input"])
    rows = json.loads(prompt.split("<active_insights>")[1].split("</active_insights>")[0])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["confirmed_self_descriptions"] == ["我做摄影教学"]
    assert len(rows) <= 40
    assert any(row.get("evidence") == ["收藏了打光教程"] for row in rows)
    assert rows[-1]["hypothesis"] == "猜想 99"
    assert "错误的职业判断" not in prompt
    assert "假测评" in prompt
    assert [item.hypothesis for item in profile.active_insights] == [
        f"猜想 {i}" for i in range(94, 100)
    ]
    assert insights[-2]["user_verdict"] == "rejected"


async def test_profile_rebuild_does_not_treat_inventory_or_stale_init_drafts_as_evidence() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    preference = {
        "interests": [{"name": "编曲", "evidence_count": 2, "last_decay_at": "cursor"}],
        "favorite_up_users": ["关注列表里的一位作者"] * 500,
        "_init_cognition_context": {"insights": [{"hypothesis": "被用户否定的旧猜测"}]},
        "disliked_topics": ["伪教程"],
        "cognitive_style": ["通过实例学习"],
    }
    await ProfileBuilder(service).build(
        history=[{"title": "编曲实践", "author_name": "当前内容的作者"}],
        preference=preference,
        awareness_notes=[],
        active_insights=[],
    )

    prompt = str(service.calls[0]["user_input"])
    assert "关注列表里的一位作者" not in prompt
    assert "被用户否定的旧猜测" not in prompt
    assert "当前内容的作者" in prompt
    summary = json.loads(prompt.split("<preference_summary>")[1].split("</preference_summary>")[0])
    assert summary == {
        "interests": [{"name": "编曲", "evidence_count": 2}],
        "disliked_topics": ["伪教程"],
        "cognitive_style": ["通过实例学习"],
    }
    assert len(preference["favorite_up_users"]) == 500
    assert "_init_cognition_context" in preference


async def test_profile_excludes_only_unattributed_douyin_search_button_clicks() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    metadata = {"tagName": "BUTTON", "text": "搜索", "href": None, "source_platform": "douyin"}
    button = {"type": "click", "url": "https://www.douyin.com/", "metadata": metadata}
    controls = [{**button, "title": "首页操作", "author": "页面标题"} for _ in range(101)]
    evidence = [
        {**button, "title": "停留", "metadata": {**metadata, "watch_seconds": 0}},
        {**button, "title": "搜索词", "metadata": {**metadata, "query": "暗房"}},
        {**button, "title": "目标", "metadata": {**metadata, "href": "/video/12345678"}},
        {**button, "title": "作品", "content_id": "12345678"},
        {**button, "title": "短视频", "metadata": {**metadata, "aweme_id": "12345678"}},
        {**button, "title": "收藏", "type": "favorite"},
        {**button, "title": "反馈", "inferred_satisfaction": "negative"},
        {**button, "title": "其他来源", "source_platform": "bilibili"},
        {**button, "title": "有参数", "url": "https://www.douyin.com/?modal_id=12345678"},
        {**button, "title": "详情页", "url": "https://www.douyin.com/video/12345678"},
        {**button, "title": "无法解析来源", "url": "https://["},
        {**button, "title": "同名其他站", "url": "https://www.douyin.com.example.com/"},
        {**button, "title": "关键词跳转", "metadata": {**metadata, "text": "搜索手工艺"}},
        {**button, "title": "卡片正文", "metadata": {**metadata, "tagName": "SPAN"}},
    ]
    await ProfileBuilder(service).build(
        history=controls + evidence, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["titles"] == [row["title"] for row in evidence]
    assert summary["count"] == len(evidence)
    assert "页面标题" not in prompt and "首页操作" not in prompt
    assert "sampling_hint" not in summary


async def test_portrait_ignores_navigation_before_sampling_or_counting_authors() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    history = [
        {"type": kind, "title": "仅界面操作", "author_name": "界面作者"}
        for _ in range(20)
        for kind in ("reshuffle", "hover", "scroll", "snapshot", "pause", "seek")
    ]
    history.extend(
        [
            {"event_type": "favorite", "title": "木版画的套色", "author_name": "版画小课"},
            {"event_type": "search", "title": "套色", "metadata": {"query": "水印套色"}},
        ]
    )
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["count"] == 2
    assert summary["titles"] == ["木版画的套色", "套色"]
    assert summary["authors"] == ["版画小课"]
    assert summary["authored_expressions"] == ["水印套色"]
    assert "界面" not in prompt and "sampling_hint" not in summary
    assert len(history) == 122


async def test_navigation_alone_cannot_trigger_a_long_history_retry() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder, SoulProfileBuildError

    service = SequenceStructuredService(["invalid", _VALID_PROFILE_PAYLOAD])
    with pytest.raises(SoulProfileBuildError):
        await ProfileBuilder(service).build(
            history=[{"event_type": "reshuffle", "title": "换一批"}] * 110 + [{"title": "古琴"}],
            preference={},
            awareness_notes=[],
            active_insights=[],
        )
    assert len(service.calls) == 1


async def test_profile_prompt_separates_ledger_dialogue_from_content_evidence() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    history = [
        {
            "type": "dialogue",
            "title": "助手推测的职业",
            "context": "助手说你是医生",
            "metadata": json.dumps({"user_message": "我喜欢示意图", "timestamp": 1800000000}),
        },
        {
            "type": "favorite",
            "title": "和弦讲解",
            "metadata": json.dumps(
                {"timestamp": 1700000000, "source_platform": "bilibili", "author": "音乐小课"}
            ),
        },
    ]
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )

    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["authored_expressions"] == ["我喜欢示意图"]
    assert summary["titles"] == ["和弦讲解"]
    assert "助手" not in prompt
    assert "音乐小课" in prompt
    assert "收藏" in prompt
    assert not summary.get("older_contexts")
    assert isinstance(history[0]["metadata"], str)


async def test_portrait_recovers_content_feedback_direction_from_ledger_and_live_events() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder
    from openbiliclaw.sources.event_format import build_event, format_event_context

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    ledger = build_event(
        event_type="feedback",
        source_platform="youtube",
        title="机场延时",
        metadata={"feedback_type": "dislike"},
    )
    ledger["metadata"] = json.dumps(ledger["metadata"])
    native = (
        format_event_context(event_type="dislike", source_platform="bilibili", title="航拍技巧")
        + ",备注:太晃了"
    )
    await ProfileBuilder(service).build(
        history=[
            ledger,
            {"type": "feedback", "title": "竹编", "metadata": {"reaction": "thumbs_up"}},
            {
                "event_type": "feedback",
                "title": "航拍技巧",
                "context": native,
                "metadata": {"feedback_type": "dislike"},
            },
            {
                "event_type": "feedback",
                "title": "配音",
                "metadata": {"feedback_type": "dismiss"},
            },
        ],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    negative, positive, original, skipped = summary["contexts"]
    assert "标记不喜欢《机场延时》" in negative and "YouTube" in negative
    assert "点赞了《竹编》" in positive
    assert original == native
    assert "忽略了《配音》" in skipped and "不喜欢" not in skipped
    assert summary["authored_expressions"] == []
    assert "反馈过" in str(ledger["context"]) and isinstance(ledger["metadata"], str)


async def test_portrait_replaces_only_the_action_of_unattributed_feedback() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder
    from openbiliclaw.sources.event_format import build_event

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    event = build_event(
        event_type="feedback",
        source_platform="",
        author="原作者",
        title="反馈过《版画》",
        metadata={"reaction": "thumbs_down"},
    )
    await ProfileBuilder(service).build(
        history=[
            event,
            {"type": "feedback", "title": "篆刻", "metadata": {"feedback_type": "like"}},
        ],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["contexts"] == ["标记不喜欢《反馈过《版画》》,作者:原作者", "点赞了《篆刻》"]


async def test_portrait_distinguishes_withdrawals_and_corrections_from_dislikes() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    history = [
        {"event_type": "like", "title": "海报设计", "metadata": {"retracted": True}},
        {
            "event_type": "feedback",
            "title": "海报设计",
            "metadata": {"feedback_type": "retraction", "reaction": "thumbs_down"},
        },
        {"type": "retraction", "title": "晒图", "context": "原动作(已撤销)"},
        {
            "event_type": "favorite",
            "title": "花窗",
            "context": "某站已收藏花窗",
            "metadata": {"discounted_by_confusion": True},
        },
    ]
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    original, withdrawal, marked, corrected = summary["contexts"]
    assert "点赞了《海报设计》(已撤销)" in original
    assert "海报设计" in withdrawal and withdrawal.endswith("(已撤销)")
    assert marked == "原动作(已撤销)"
    assert corrected == "某站已收藏花窗(因误判降权)"
    assert "不喜欢" not in str(summary)
    assert history[3]["context"] == "某站已收藏花窗"


async def test_undated_profile_leaves_room_for_explicit_actions_beyond_the_prefix() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    history = [
        *[{"title": f"浏览{i}"} for i in range(97)],
        {"type": "like", "title": "初始点赞"},
        {"type": "dialogue", "metadata": {"user_message": "我想看竹编过程"}},
        {"type": "search", "title": "工艺", "query": "篾条"},
        {"type": "favorite", "title": "分篾入门"},
        {"type": "feedback", "title": "带货", "metadata": {"feedback_type": "dislike"}},
        {"type": "feedback", "title": "编织", "metadata": {"reaction": "thumbs_up"}},
        {"type": "dislike", "title": "纯广告"},
    ]
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["count"] == 104
    assert summary["titles"] == [f"浏览{i}" for i in range(93)] + [
        "初始点赞",
        "工艺",
        "分篾入门",
        "带货",
        "编织",
        "纯广告",
    ]
    assert summary["authored_expressions"] == ["我想看竹编过程", "篾条"]
    assert "标记不喜欢《带货》" in prompt and "点赞了《编织》" in prompt
    assert "recent_contexts" not in summary and "older_contexts" not in summary
    assert "先按时间分成" not in summary["sampling_hint"]
    assert "104" in summary["sampling_hint"] and "100" in summary["sampling_hint"]


async def test_undated_profile_replaces_repeated_views_of_the_same_source_item_first() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    same = {"type": "view", "source_platform": "youtube", "content_id": "42"}
    other = {**same, "content_id": "87"}
    history = [
        {**same, "title": "第一次"},
        {**same, "title": "第二次"},
        {**other, "title": "普通浏览"},
        {**same, "source_platform": "bilibili", "title": "另一平台"},
        {**same, "content_id": "61", "title": "浏览再收藏"},
        {**same, "content_id": "61", "type": "favorite", "title": "已收藏"},
        *[{"title": f"独立内容{i}"} for i in range(92)],
        {"title": "同名"},
        {"title": "同名"},
        {**other, "type": "like", "title": "后来点赞"},
        {"type": "favorite", "title": "后来收藏"},
        {"type": "like", "title": "后续点赞"},
    ]
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert len(summary["titles"]) == 100
    assert summary["titles"][:3] == ["第一次", "另一平台", "已收藏"]
    assert summary["titles"][-5:] == ["同名", "同名", "后来点赞", "后来收藏", "后续点赞"]
    assert "普通浏览" not in prompt and "第二次" not in prompt


async def test_undated_profile_keeps_engaged_views_and_caps_reserved_actions() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    history = [
        *[{"title": f"浏览{i}"} for i in range(96)],
        {"event_type": "view", "title": "已看完", "inferred_satisfaction": "positive"},
        {
            "type": "click",
            "title": "认真阅读",
            "metadata": json.dumps({"watch_seconds": 60, "dwell_source": "content_page_exit"}),
        },
        {"type": "like", "title": "点赞甲"},
        {"type": "favorite", "title": "收藏乙"},
        {"type": "like", "title": "取消了", "metadata": {"retracted": True}},
        {"type": "like", "title": "误点", "metadata": {"discounted_by_confusion": True}},
        {"type": "feedback", "title": "忽略", "metadata": {"feedback_type": "dismiss"}},
        {"type": "feedback", "title": "未知类型"},
        *[{"type": "favorite", "title": f"收藏{i}"} for i in range(60)],
    ]
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["titles"] == [
        *[f"浏览{i}" for i in range(58)],
        "已看完",
        "认真阅读",
        "点赞甲",
        "收藏乙",
        *[f"收藏{i}" for i in range(38)],
    ]


@pytest.mark.parametrize("weaker_alternatives", [False, True])
async def test_dated_profile_exchanges_only_tied_passive_repeats_in_each_period(
    weaker_alternatives: bool,
) -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    # The first two buckets get 16 of their 20 rows each. Row 1 repeats
    # inside one bucket, and row 20 repeats the same item in the next.
    history = [
        {
            "event_type": "view",
            "title": f"课程{i}",
            "source_platform": "youtube" if i == 2 else "bilibili",
            "content_id": "lesson" if i in {0, 1, 2, 3, 20} else str(i),
            "timestamp": 1_700_000_000 + i,
        }
        for i in range(120)
    ]
    history[3].update({"event_type": "click", "watch_seconds": 90})
    if weaker_alternatives:
        for i in [16, 17, 18, 19, 36, 37, 38, 39]:
            history[i].update({"watch_seconds": 2, "duration": 100})
    await ProfileBuilder(service).build(
        history=history, preference={}, awareness_notes=[], active_insights=[]
    )
    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    indices = [int(title.removeprefix("课程")) for title in summary["titles"]]
    assert len(indices) == 100 and indices == sorted(indices)
    assert {0, 2, 3} <= set(indices)
    assert [i for i in indices if i in {1, 16, 20, 36}] == (
        [1, 20] if weaker_alternatives else [16, 36]
    )
    assert sum(i < 20 for i in indices) == sum(20 <= i < 40 for i in indices) == 16


async def test_dated_profile_depends_on_evidence_not_object_identity() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    action = {"event_type": "like", "title": "重复的明确互动", "timestamp": 1_700_000_000}
    histories = [[action] * 101, [dict(action) for _ in range(101)]]
    prompts = []
    for history in histories:
        service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
        await ProfileBuilder(service).build(
            history=history, preference={}, awareness_notes=[], active_insights=[]
        )
        prompts.append(str(service.calls[0]["user_input"]))
    assert prompts[0] == prompts[1]
    summary = json.loads(prompts[0].split("<history_summary>")[1].split("</history_summary>")[0])
    assert len(summary["titles"]) == 100 and summary["count"] == 101


async def test_profile_prompt_describes_each_event_once_even_across_time_groups() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    await ProfileBuilder(service).build(
        history=[
            {"title": "同一主题", "view_at": 1800000000},
            {"title": "同一主题"},
            {"title": "另一主题", "view_at": 1700000000, "context": "自定义旧行为"},
            {"title": "同一主题", "view_at": 1600000000},
        ],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )

    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["titles"] == ["同一主题", "同一主题", "另一主题", "同一主题"]
    assert len(summary["recent_contexts"]) == 1
    assert len(summary["older_contexts"]) == 2
    assert len(summary["undated_contexts"]) == 1
    assert "contexts" not in summary
    assert "recent_titles" not in summary
    assert summary["older_titles"] == ["另一主题", "同一主题"]
    assert prompt.count("自定义旧行为") == 1
    assert prompt.count("《同一主题》") == 3


async def test_profile_prompt_keeps_dated_native_context_without_a_title_in_its_period() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    await ProfileBuilder(service).build(
        history=[
            {"context": "只留下行为摘要", "view_at": 1600000000},
            {"title": "完整标题", "context": None, "view_at": 1800000000},
        ],
        preference={},
        awareness_notes=[],
        active_insights=[],
    )

    prompt = str(service.calls[0]["user_input"])
    summary = json.loads(prompt.split("<history_summary>")[1].split("</history_summary>")[0])
    assert summary["older_contexts"] == ["只留下行为摘要"]
    assert "完整标题" in summary["recent_contexts"][0]
    assert "undated_contexts" not in summary


def test_summarize_history_includes_favorites_and_following() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    history: list[dict[str, object]] = [
        {"title": f"视频{i}", "author_name": f"UP主{i % 3}"} for i in range(10)
    ]
    history.append(
        {
            "title": "[收藏夹汇总]",
            "_favorites": [{"title": "收藏A", "folder": "默认"}],
            "_favorites_summary": "共 1 个收藏，涵盖: 默认",
        }
    )
    history.append(
        {
            "title": "[关注列表汇总]",
            "_following": [{"name": "大佬A"}],
            "_following_summary": "共关注 1 人，包括: 大佬A",
        }
    )

    summary = ProfileBuilder._summarize_history(history)  # type: ignore[arg-type]

    # Enriched summaries should be present
    assert summary["favorites_summary"] == "共 1 个收藏，涵盖: 默认"
    assert summary["following_summary"] == "共关注 1 人，包括: 大佬A"
    # count should exclude the two enriched items
    assert summary["count"] == 10
    # titles should not contain the placeholder titles
    assert "[收藏夹汇总]" not in summary["titles"]  # type: ignore[operator]
    assert "[关注列表汇总]" not in summary["titles"]  # type: ignore[operator]


def test_summarize_history_works_without_enriched_items() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    history: list[dict[str, object]] = [
        {"title": f"视频{i}", "author_name": "某UP"} for i in range(5)
    ]

    summary = ProfileBuilder._summarize_history(history)  # type: ignore[arg-type]

    assert summary["count"] == 5
    assert "favorites_summary" not in summary
    assert "following_summary" not in summary


def test_summarize_history_synthesises_context_for_raw_bilibili_items() -> None:
    """v0.3.23+: raw B站 history items don't carry a ``context`` field
    natively. _summarize_history should synthesise one via
    format_event_context so the LLM sees a uniform stream of
    natural-language descriptions across sources."""
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    history: list[dict[str, object]] = [
        {"title": "讲透历史叙事", "author_name": "历史实验室"},
        {"title": "Rust 重写老代码", "author": "独立编程人"},
    ]
    summary = ProfileBuilder._summarize_history(history)  # type: ignore[arg-type]

    contexts = summary.get("contexts")
    assert isinstance(contexts, list)
    assert len(contexts) == 2
    # Synthesised context carries platform + verb + author
    assert any("B 站" in c and "讲透历史叙事" in c and "历史实验室" in c for c in contexts)
    assert any("B 站" in c and "Rust" in c and "独立编程人" in c for c in contexts)
    # Hint string lives alongside contexts so the LLM knows what they are
    assert "contexts_hint" in summary


def test_summarize_history_preserves_xhs_native_context() -> None:
    """v0.3.23+: history items already carrying ``context`` (xhs items
    via _xhs_events_to_history_items) should pass through verbatim,
    not be overwritten by the synthesised fallback."""
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    history: list[dict[str, object]] = [
        {
            "title": "手冲咖啡入门",
            "context": "小红书收藏：手冲咖啡入门 作者：豆子老师",
            "metadata": {"source_platform": "xiaohongshu", "author": "豆子老师"},
            "event_type": "favorite",
        },
        {
            "title": "讲透历史叙事",
            "author_name": "历史实验室",
        },
    ]
    summary = ProfileBuilder._summarize_history(history)  # type: ignore[arg-type]

    contexts = summary.get("contexts", [])
    assert isinstance(contexts, list)
    # XHS context preserved verbatim (uses fullwidth ":" / scope label)
    assert "小红书收藏" in contexts[0]
    assert "豆子老师" in contexts[0]
    # B站 raw item synthesised in unified format
    assert "B 站" in contexts[1]


def test_summarize_history_recent_contexts_split_matches_recent_titles() -> None:
    """recent_contexts / older_contexts mirror the same recent/older
    cutoff used by recent_titles / older_titles, so a downstream
    consumer can assume they're index-aligned."""
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    history: list[dict[str, object]] = [
        {"title": f"视频{i}", "author_name": f"UP{i}", "view_at": 1_700_000_000 + i * 86400}
        for i in range(20)
    ]
    summary = ProfileBuilder._summarize_history(history)  # type: ignore[arg-type]

    assert "recent_titles" in summary
    assert "recent_contexts" in summary
    assert "older_titles" in summary
    assert "older_contexts" in summary
    # The cutoff is 30% of items (max 1) — for 20 items that's 6
    assert len(summary["recent_titles"]) == len(summary["recent_contexts"])  # type: ignore[arg-type]
    assert len(summary["older_titles"]) == len(summary["older_contexts"])  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_e2e_init_favorites_following_reach_llm_prompt() -> None:
    """Simulate the cli init flow and verify favorites/following reach the LLM prompt.

    This is the end-to-end regression test for the Docker profile completeness bug:
    cli.py builds combined_history with _favorites_summary/_following_summary,
    ProfileBuilder._summarize_history extracts them, and they appear in the
    user_input sent to the LLM.
    """
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    # 1. Simulate what cli.py init builds as combined_history
    history: list[dict[str, object]] = [
        {"title": f"视频{i}", "author_name": f"UP主{i % 5}"} for i in range(500)
    ]
    favorites_data = [
        {"title": "收藏A", "folder": "游戏", "upper": "UP主0"},
        {"title": "收藏B", "folder": "科技", "upper": "UP主1"},
        {"title": "收藏C", "folder": "游戏", "upper": "UP主2"},
    ]
    following_data = [
        {"name": "影视飓风", "sign": "科技影视"},
        {"name": "老番茄", "sign": "游戏搞笑"},
    ]

    combined_history: list[dict[str, object]] = list(history)
    combined_history.append(
        {
            "title": "[收藏夹汇总]",
            "_favorites": favorites_data,
            "_favorites_summary": f"共 {len(favorites_data)} 个收藏，涵盖: "
            + ", ".join(set(f["folder"] for f in favorites_data)),
        }
    )
    combined_history.append(
        {
            "title": "[关注列表汇总]",
            "_following": following_data,
            "_following_summary": f"共关注 {len(following_data)} 人，包括: "
            + ", ".join(f["name"] for f in following_data),
        }
    )

    # 2. Build profile with a fake LLM that captures the prompt
    service = FakeStructuredService(
        json.dumps(
            {
                "personality_portrait": "x" * 200,
                "core_traits": ["好奇"],
                "cognitive_style": ["偏好深度"],
                "motivational_drivers": ["探索"],
                "current_phase": "当前阶段描述",
                "values": ["成长"],
                "life_stage": "学生",
                "deep_needs": ["被理解"],
            },
            ensure_ascii=False,
        )
    )

    await ProfileBuilder(service).build(
        history=combined_history,  # type: ignore[arg-type]
        preference={"interests": []},
        awareness_notes=[],
        active_insights=[],
    )

    # 3. Verify the LLM prompt contains favorites and following summaries
    user_input = str(service.calls[0]["user_input"])
    assert "共 3 个收藏" in user_input, "favorites_summary missing from LLM prompt"
    assert "影视飓风" in user_input, "following names missing from LLM prompt"
    assert "老番茄" in user_input, "following names missing from LLM prompt"

    # 4. Verify placeholder titles are NOT in the prompt's history_summary titles
    assert "[收藏夹汇总]" not in user_input, "placeholder title leaked into prompt"
    assert "[关注列表汇总]" not in user_input, "placeholder title leaked into prompt"

    # 5. Verify history count is correct (500, not 502)
    assert '"count": 500' in user_input, "history count should exclude enriched items"


def test_profile_builder_requires_core_memory_task_service() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    with pytest.raises(TypeError, match="complete_structured_task"):
        ProfileBuilder(FakeRegistry("{}"))


class TestHistorySamplingIsRepresentative:
    """Init used to feed the model whatever history arrived first.

    `_summarize_history` sliced `titles[:100]` / `contexts[:100]` /
    `recent|older[:50]` off the fetch order, which on a real account is the
    newest tail. With 1000 rows the profile was built from ~100 of them and any
    long-standing interest older than that window was invisible no matter how
    strongly the user had engaged with it. Selection now mirrors the incremental
    path: weight by the same satisfaction semantics, spread across time.
    """

    @staticmethod
    def _row(index: int, *, day: int, event_type: str = "view", ratio: float = 0.5) -> dict:
        return {
            "title": f"标题-{index}",
            "event_type": event_type,
            "view_at": 1_700_000_000 + day * 86_400,
            "duration": 1000,
            "watch_seconds": int(1000 * ratio),
            "metadata": {},
        }

    def test_sample_covers_the_whole_span_not_just_the_newest_tail(self) -> None:
        from openbiliclaw.soul.profile_builder import _sample_representative

        # 600 rows over 300 days, arriving newest-first like the real fetch does
        items = [self._row(i, day=300 - i // 2) for i in range(600)]
        picked = _sample_representative(items, 100)

        assert len(picked) == 100
        days = [item["view_at"] for item in picked]
        oldest, newest = min(days), max(days)
        span = newest - oldest
        full_span = max(i["view_at"] for i in items) - min(i["view_at"] for i in items)
        assert span > full_span * 0.8, "样本必须铺开整个时间跨度，而不是只取最近一段"
        # every sixth of the timeline contributes something
        buckets = {int((d - oldest) / max(1, span) * 5.999) for d in days}
        assert len(buckets) == 6, f"每个时间段都应有代表，实际覆盖 {sorted(buckets)}"

    def test_explicit_interactions_outrank_bounced_views(self) -> None:
        from openbiliclaw.soul.profile_builder import _sample_representative

        # Same day so time bucketing cannot be what decides it
        bounced = [self._row(i, day=10, ratio=0.05) for i in range(90)]
        collected = [self._row(900 + i, day=10, event_type="favorite") for i in range(10)]
        picked = _sample_representative(bounced + collected, 20)

        kept_titles = {item["title"] for item in picked}
        assert all(f"标题-{900 + i}" in kept_titles for i in range(10)), (
            "收藏这类明确互动必须全部入选，不能被大量划走行为挤掉"
        )

    def test_favorites_reach_the_portrait_as_individual_rows(self) -> None:
        """收藏此前整体塌成一句「共 N 个收藏」，一个标题都进不了画像。

        `_favorites` 那份列表写进了 combined_history 但没有任何人读它——
        `_summarize_history` 只取 `_favorites_summary`。用户主动存下来的内容是最强的
        意图信号，却是画像里唯一看不见的那部分。
        """
        from openbiliclaw.soul.profile_builder import ProfileBuilder

        views = [self._row(i, day=200 - i // 3, ratio=0.1) for i in range(300)]
        favorites = [
            {
                "title": f"收藏-{i}",
                "author_name": "UP",
                "event_type": "favorite",
                "source_platform": "bilibili",
                "fav_time": 1_700_000_000 + i * 86_400,
            }
            for i in range(40)
        ]
        summary_row = {"title": "[收藏夹汇总]", "_favorites_summary": "共 40 个收藏，涵盖: AI"}

        result = ProfileBuilder._summarize_history([*views, *favorites, summary_row])

        titles = [*result["recent_titles"], *result["older_titles"]]
        contexts = [*result["recent_contexts"], *result["older_contexts"]]
        assert any(title.startswith("收藏-") for title in titles), "收藏必须作为独立行进画像"
        assert any("收藏了" in line for line in contexts), "语境要说明这是收藏而不是观看"
        assert result["favorites_summary"] == "共 40 个收藏，涵盖: AI", "收藏夹名仍作为汇总保留"

    def test_favorites_are_dated_by_fav_time(self) -> None:
        """收藏没有 view_at；读不到 fav_time 就等于没时间戳，会掉出时间分层。"""
        from openbiliclaw.soul.profile_builder import _history_timestamp

        assert _history_timestamp({"fav_time": 1_700_000_000}) == 1_700_000_000
        assert _history_timestamp({"metadata": {"fav_time": 1_700_000_000}}) == 1_700_000_000

    def test_history_position_does_not_change_sampling_weight(self) -> None:
        from openbiliclaw.soul.profile_builder import _history_weight

        row = {"progress": 3057, "duration": 3259}
        assert _history_weight(row) == 1.0
        assert _history_weight({**row, "watch_seconds": 60}) == 0.3
        assert _history_weight({**row, "metadata": {"watch_seconds": 3000}}) == 2.0

    def test_ledger_views_distinguish_position_from_measured_time(self) -> None:
        from openbiliclaw.soul.profile_builder import _history_weight

        metrics = {
            "source_platform": "bilibili",
            "snapshot": True,
            "view_at": 1700000000,
            "watch_seconds": 3057,
            "video_duration_seconds": 3259,
        }
        row = {"event_type": "view", "metadata": json.dumps(metrics)}
        assert _history_weight(row) == 1.0
        measured = {**metrics, "dwell_source": "player"}
        assert _history_weight({**row, "metadata": json.dumps(measured)}) == 2.0
        assert _history_weight({**row, "metadata": "{"}) == 1.0
        assert _history_weight({**row, "event_type": "favorite"}) == 3.0

    def test_finished_watches_outrank_bounces(self) -> None:
        from openbiliclaw.soul.profile_builder import _history_weight

        finished = self._row(1, day=1, ratio=0.95)
        partial = self._row(2, day=1, ratio=0.5)
        bounced = self._row(3, day=1, ratio=0.05)
        favorite = self._row(4, day=1, event_type="favorite")

        assert _history_weight(favorite) > _history_weight(finished)
        assert _history_weight(finished) > _history_weight(partial)
        assert _history_weight(partial) > _history_weight(bounced)
        assert _history_weight(bounced) > 0, "划走也是信号，不该被完全归零"

    def test_rows_without_timestamps_degrade_to_arrival_order(self) -> None:
        from openbiliclaw.soul.profile_builder import _sample_representative

        items = [{"title": f"无时间-{i}"} for i in range(300)]
        picked = _sample_representative(items, 50)

        assert len(picked) == 50
        assert [i["title"] for i in picked] == [f"无时间-{i}" for i in range(50)]

    def test_small_history_is_passed_through_untouched(self) -> None:
        from openbiliclaw.soul.profile_builder import _sample_representative

        items = [self._row(i, day=i) for i in range(20)]
        assert _sample_representative(items, 100) == items

    def test_summary_reports_true_total_and_explains_the_sample(self) -> None:
        from openbiliclaw.soul.profile_builder import ProfileBuilder

        items = [self._row(i, day=300 - i // 2) for i in range(400)]
        summary = ProfileBuilder._summarize_history(items)

        assert summary["count"] == 400, "count 必须是真实总量，不是样本量"
        assert len(summary["titles"]) <= 100
        assert "sampling_hint" in summary, "必须告诉模型这是抽样而非全量"
        assert "400" in str(summary["sampling_hint"])

    def test_summarized_titles_span_the_history_not_its_newest_prefix(self) -> None:
        """Guards the wiring, not just the sampler.

        A mutation that put `regular_items[:100]` back survived every other test
        here, because they exercise `_sample_representative` directly. This one
        asserts the summary the LLM actually receives is time-spread.
        """
        from openbiliclaw.soul.profile_builder import ProfileBuilder

        # 400 rows arriving newest-first, spanning ~200 days
        items = [self._row(i, day=300 - i // 2) for i in range(400)]
        summary = ProfileBuilder._summarize_history(items)

        indexes = sorted(int(t.split("-")[1]) for t in summary["titles"])
        assert len(indexes) <= 100
        # Arrival-order slicing can only ever reach index 99; real sampling has
        # to reach deep into the older tail.
        assert max(indexes) > 300, (
            f"标题只覆盖到 index {max(indexes)}，说明仍在按到达顺序取前 100 条"
        )
        assert min(indexes) < 100, "最近的行为也应有代表"
        # and the spread should not clump into one end
        midpoint = sum(1 for i in indexes if i > 200)
        assert midpoint >= len(indexes) // 4, (
            f"较早的一半只贡献了 {midpoint}/{len(indexes)} 条，分布不均"
        )


@pytest.mark.asyncio
async def test_profile_builder_forwards_reply_style_into_tone_block() -> None:
    """issue #255: ProfileBuilder.reply_style reaches the profile prompt's tone block."""
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    builder = ProfileBuilder(service, reply_style="像个老朋友一样直白")

    await builder.build(
        history=[{"title": "AI 视频", "author": "科技UP主"}],
        preference={"interests": [{"name": "科技", "category": "知识"}]},
        awareness_notes=[],
        active_insights=[],
    )

    user_input = str(service.calls[0]["user_input"])
    assert "- 回复风格: 像个老朋友一样直白" in user_input


@pytest.mark.asyncio
async def test_profile_builder_default_reply_style_leaves_prompt_untouched() -> None:
    from openbiliclaw.soul.profile_builder import ProfileBuilder

    service = FakeStructuredService(_VALID_PROFILE_PAYLOAD)
    builder = ProfileBuilder(service)

    await builder.build(
        history=[{"title": "AI 视频", "author": "科技UP主"}],
        preference={"interests": [{"name": "科技", "category": "知识"}]},
        awareness_notes=[],
        active_insights=[],
    )

    user_input = str(service.calls[0]["user_input"])
    assert "- 回复风格:" not in user_input
