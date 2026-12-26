from __future__ import annotations

import json
import logging

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.profile import AwarenessNote, InsightHypothesis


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
        self.calls.append({"system_instruction": system_instruction, "user_input": user_input})
        return LLMResponse(content=self.content, provider="openai")


@pytest.mark.asyncio
async def test_insight_analyzer_builds_hypotheses_from_awareness() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService(
        json.dumps(
            [
                {
                    "hypothesis": "用户可能通过深度内容获得掌控感。",
                    "evidence": ["最近连续浏览高信息密度内容。"],
                    "confidence": 0.62,
                }
            ],
            ensure_ascii=False,
        )
    )

    insights = await InsightAnalyzer(service).analyze(
        awareness_notes=[
            AwarenessNote(
                date="2026-03-08",
                observation="最近连续浏览高信息密度内容。",
                trend="更偏向深度解释。",
                emotion_guess="专注",
            )
        ],
        preference={},
        soul_profile={},
    )

    assert insights[0].hypothesis.startswith("用户可能通过深度内容")
    assert insights[0].validated is False
    assert insights[0].confidence == 0.62
    assert service.calls


@pytest.mark.asyncio
async def test_insight_analyzer_raises_on_invalid_json() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    analyzer = InsightAnalyzer(FakeStructuredService("not-json"))
    with pytest.raises(InsightGenerationError, match="invalid JSON"):
        await analyzer.analyze(
            awareness_notes=[],
            preference={},
            soul_profile={},
        )


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        '{"results":[]}',
        '{"hypotheses":[]}',
        '{"result":{"items":[]}}',
        '{"data":{"insights":[]}}',
    ],
)
def test_explicit_empty_insight_array_means_no_new_hypotheses(raw: str) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    assert InsightAnalyzer(FakeStructuredService(""))._parse_response(raw) == []


@pytest.mark.parametrize(
    "raw",
    [
        '{"hypotheses":[]}',
        '{"result":{"items":[]}}',
        '{"data":{"insights":[],"reason":"本批无更新"}}',
        '{"hypotheses":[],"evidence":[{"observation":"还在输出"}]}',
    ],
)
def test_empty_insight_decision_requires_complete_wrapper(
    raw: str, caplog: pytest.LogCaptureFixture
) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    caplog.set_level(logging.CRITICAL)
    analyzer = InsightAnalyzer(FakeStructuredService(""))
    for i in range(1, len(raw)):
        with pytest.raises(InsightGenerationError):
            analyzer._parse_response(raw[:i])
    assert analyzer._parse_response(raw) == []
    assert analyzer._parse_response("```json\n" + raw + "\n```") == []


@pytest.mark.parametrize(
    "raw",
    [
        "  ",
        "[",
        "[null]",
        "[{}]",
        '{"hypotheses":[',
        '[{"hypothesis":"证据尚未输出",',
        '[{"hypothesis":"重复置信度","confidence":0.1,"confidence":0.99}]',
        '[{"hypothesis":"甲","hypothesis":"乙"}]',
        '[{"reason":{"hypothesis":"说明中含有字段"}}]',
    ],
)
def test_unusable_insight_rows_do_not_count_as_an_empty_success(raw: str) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    with pytest.raises(InsightGenerationError):
        InsightAnalyzer(FakeStructuredService(""))._parse_response(raw)


@pytest.mark.parametrize("wrapper", ["", "hypotheses", "insights"])
def test_every_insight_cut_only_counts_fully_decoded_hypotheses(
    wrapper: str, caplog: pytest.LogCaptureFixture
) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    caplog.set_level(logging.CRITICAL)
    analyzer = InsightAnalyzer(FakeStructuredService(""))
    rows = [
        {"hypothesis": '关注"光影,明暗"', "evidence": ["实拍[,]"], "confidence": 0.61},
        {"hypothesis": "喜欢现场收声", "evidence": ["收藏两次"], "confidence": 0.77},
    ]
    data = {"data": {wrapper: rows}} if wrapper else rows
    raw = json.dumps(data, ensure_ascii=False)
    for i in range(1, len(raw) + 1):
        text = raw[:i]
        expected = [row for row in rows if json.dumps(row, ensure_ascii=False) in text]
        if expected:
            assert [row for row in analyzer._parse_response(text) if row] == expected
        else:
            with pytest.raises(InsightGenerationError):
                analyzer._parse_response(text)


def test_merge_insights_combines_matching_hypotheses() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    analyzer = InsightAnalyzer(FakeStructuredService("[]"))
    existing = [
        InsightHypothesis(
            hypothesis="用户可能通过深度内容获得掌控感。",
            evidence=["最近连续浏览高信息密度内容。"],
            confidence=0.55,
            validated=False,
            created_at="2026-03-08",
        )
    ]
    incoming = [
        InsightHypothesis(
            hypothesis="用户可能通过深度内容获得掌控感。",
            evidence=["偏好层显示 depth_preference 很高。"],
            confidence=0.68,
            validated=False,
            created_at="2026-03-08",
        )
    ]

    merged = analyzer.merge_insights(existing, incoming)

    assert len(merged) == 1
    assert "偏好层显示 depth_preference 很高。" in merged[0].evidence
    assert merged[0].confidence == 0.68
    assert merged[0].validated is False


def test_merge_insights_collapses_near_duplicate_wording() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    analyzer = InsightAnalyzer(FakeStructuredService("[]"))
    existing = [
        InsightHypothesis(
            hypothesis="用户很可能将抖音作为习惯性界面操作而非内容消费渠道，用于消遣或等待状态",
            evidence=["旧证据"],
            confidence=0.90,
            validated=False,
            created_at="2026-08-18",
        )
    ]
    incoming = [
        InsightHypothesis(
            hypothesis="用户很可能将抖音作为习惯性界面操作而非内容消费渠道，用于消遣、等待间隙或低能量状态",
            evidence=["新一轮又提出相近结论"],
            confidence=0.89,
            validated=False,
            created_at="2026-08-22",
        )
    ]

    merged = analyzer.merge_insights(existing, incoming)

    assert len(merged) == 1
    assert merged[0].confidence == 0.89
    assert "新一轮又提出相近结论" in merged[0].evidence
    assert merged[0].created_at == "2026-08-18"


def test_hypothesis_context_includes_user_verdict_and_validated() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    context = InsightAnalyzer._hypothesis_to_context_dict(
        InsightHypothesis(
            hypothesis="用户可能更在意工具是否真能落地",
            confidence=0.8,
            validated=True,
            user_verdict="confirmed",
        )
    )

    assert context["validated"] is True
    assert context["user_verdict"] == "confirmed"


@pytest.mark.asyncio
async def test_insight_analyzer_can_use_unified_service() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService(
        json.dumps(
            [
                {
                    "hypothesis": "用户可能通过深度内容获得掌控感。",
                    "evidence": ["最近连续浏览高信息密度内容。"],
                    "confidence": 0.62,
                }
            ],
            ensure_ascii=False,
        )
    )

    insights = await InsightAnalyzer(service).analyze(
        awareness_notes=[],
        preference={},
        soul_profile={},
    )

    assert insights[0].hypothesis == "用户可能通过深度内容获得掌控感。"
    assert service.calls


@pytest.mark.asyncio
async def test_insight_analyzer_accepts_results_wrapper() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = json.dumps(
        {
            "results": [
                {
                    "hypothesis": "用户在通过系统化内容寻找掌控感。",
                    "evidence": ["连续浏览系统拆解类内容。"],
                    "confidence": 0.6,
                }
            ]
        },
        ensure_ascii=False,
    )

    insights = await InsightAnalyzer(FakeStructuredService(raw)).analyze(
        awareness_notes=[],
        preference={},
        soul_profile={},
    )

    assert len(insights) == 1
    assert insights[0].hypothesis == "用户在通过系统化内容寻找掌控感。"
    assert insights[0].confidence == 0.6


@pytest.mark.asyncio
async def test_insight_analyzer_accepts_jsonl_hypotheses() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = "\n".join(
        [
            json.dumps(
                {
                    "hypothesis": "用户偏好可复盘的知识密度。",
                    "evidence": ["最近收藏结构化教程。"],
                    "confidence": 0.61,
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "hypothesis": "用户会被跨领域类比触发兴趣。",
                    "evidence": ["最近点击多个跨学科解释视频。"],
                    "confidence": 0.58,
                },
                ensure_ascii=False,
            ),
        ]
    )

    insights = await InsightAnalyzer(FakeStructuredService(raw)).analyze(
        awareness_notes=[],
        preference={},
        soul_profile={},
    )

    assert [item.hypothesis for item in insights] == [
        "用户偏好可复盘的知识密度。",
        "用户会被跨领域类比触发兴趣。",
    ]


@pytest.mark.asyncio
async def test_insight_analyzer_ignores_echoed_schema_before_final_fenced_array() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = (
        '{"type":"object","properties":{"hypothesis":{"type":"string"}}}\n'
        "```json\n"
        '[{"hypothesis":"用户正在寻找系统解释。","evidence":["连续观看结构拆解内容。"],'
        '"confidence":0.63}]\n'
        "```"
    )

    insights = await InsightAnalyzer(FakeStructuredService(raw)).analyze(
        awareness_notes=[],
        preference={},
        soul_profile={},
    )

    assert len(insights) == 1
    assert insights[0].hypothesis == "用户正在寻找系统解释。"


@pytest.mark.asyncio
async def test_insight_analyzer_accepts_malformed_mimo_array_root() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = """
{
  [
    {
      "hypothesis": "用户对系统结构有持续兴趣。",
      "evidence": ["连续浏览系统思维内容。"],
      "confidence": 0.6
    }
  ]
}
"""

    insights = await InsightAnalyzer(FakeStructuredService(raw)).analyze(
        awareness_notes=[],
        preference={},
        soul_profile={},
    )

    assert len(insights) == 1
    assert insights[0].hypothesis == "用户对系统结构有持续兴趣。"


def test_insight_analyzer_requires_core_memory_task_service() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    with pytest.raises(TypeError, match="complete_structured_task"):
        InsightAnalyzer(FakeRegistry("[]"))


class TestUserVerdictSurvivesLaterAnalysis:
    """A 「不准」must not be erased by the next 12h insight pass.

    ``merge_insights`` took ``max(old, new)`` on confidence, and a reject only
    capped the score at 0.35 without leaving any trace that the user had judged
    it. So the next pass — the same model re-reading the same kind of behaviour
    — could hand the hypothesis 0.8 again, `max(0.35, 0.8)` restored it, and it
    reappeared in the 待聊 list (threshold 0.60) asking the user about something
    they had already rejected. Confidence could also only ever climb: events
    could raise it, never lower it.
    """

    def _analyzer(self):
        from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

        class _Stub:
            async def complete_structured_task(self, **_kwargs: object) -> object:
                raise AssertionError("merge_insights must not call the LLM")

        return InsightAnalyzer(registry=_Stub())

    def test_reject_is_not_undone_by_a_later_high_confidence_pass(self) -> None:
        from openbiliclaw.soul.profile import InsightHypothesis

        rejected = InsightHypothesis(
            hypothesis="用户只在意理论深度",
            evidence=["旧证据"],
            confidence=0.35,
            validated=False,
            user_verdict="rejected",
        )
        incoming = InsightHypothesis(
            hypothesis="用户只在意理论深度",
            evidence=["新一轮又提炼出同一条"],
            confidence=0.80,
            validated=False,
        )

        merged = self._analyzer().merge_insights([rejected], [incoming])

        assert len(merged) == 1
        item = merged[0]
        assert item.user_verdict == "rejected", "用户的判断必须被保留"
        assert item.confidence <= 0.35, f"被否定的假设不该被推回 {item.confidence}"
        assert item.confidence < 0.60, "更不该重新进入待聊列表阈值"

    def test_unjudged_hypothesis_tracks_the_latest_evidence_both_ways(self) -> None:
        """未经用户评价的假设应当双向跟随最新证据，而不是只涨不跌。"""
        from openbiliclaw.soul.profile import InsightHypothesis

        analyzer = self._analyzer()
        old = InsightHypothesis(hypothesis="用户偏好长视频", confidence=0.80)

        weaker = analyzer.merge_insights(
            [old], [InsightHypothesis(hypothesis="用户偏好长视频", confidence=0.45)]
        )[0]
        assert weaker.confidence == 0.45, "反向证据必须能把置信度拉低"

        stronger = analyzer.merge_insights(
            [weaker], [InsightHypothesis(hypothesis="用户偏好长视频", confidence=0.72)]
        )[0]
        assert stronger.confidence == 0.72, "正向证据仍然能推高"

    def test_confirmed_hypothesis_keeps_its_validated_floor(self) -> None:
        """用户点过「准」的假设不被后续一次弱分析降级。"""
        from openbiliclaw.soul.profile import InsightHypothesis

        confirmed = InsightHypothesis(
            hypothesis="用户在自学木工",
            confidence=0.85,
            validated=True,
            user_verdict="confirmed",
        )
        merged = self._analyzer().merge_insights(
            [confirmed], [InsightHypothesis(hypothesis="用户在自学木工", confidence=0.40)]
        )[0]

        assert merged.validated is True
        assert merged.user_verdict == "confirmed"
        assert merged.confidence >= 0.75, "已确认的假设不该被一次弱分析打回"

    def test_legacy_hypotheses_without_verdict_still_load(self) -> None:
        """旧数据没有 user_verdict 字段，必须按「未评价」处理。"""
        from openbiliclaw.soul.profile import insight_hypothesis_from_dict

        item = insight_hypothesis_from_dict(
            {"hypothesis": "旧假设", "confidence": 0.7, "validated": False}
        )
        assert item.user_verdict == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("evidence", [None, [], ["   "], [None, 1, {}], {"text": "自述"}, "单句"])
async def test_new_insights_require_some_text_evidence_without_losing_valid_siblings(
    evidence: object,
) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = {
        "hypotheses": [
            {"hypothesis": "无依据猜测", "confidence": 1.0, "evidence": evidence},
            {"hypothesis": "遗漏依据", "confidence": 0.91},
            {
                "hypothesis": "在练习冲洗底片",
                "confidence": 0.65,
                "evidence": [None, "两次收藏暗房流程"],
            },
        ]
    }
    service = FakeStructuredService(json.dumps(raw))
    result = await InsightAnalyzer(service).analyze(
        awareness_notes=[AwarenessNote(observation="收藏了两篇关于暗房流程的教程。")],
        preference={},
        soul_profile={},
    )
    assert len(service.calls) == 1
    assert [(row.hypothesis, row.evidence) for row in result] == [
        ("在练习冲洗底片", ["两次收藏暗房流程"])
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("nested", [False, True])
async def test_new_insights_keep_behavior_without_recycling_profile_labels(nested: bool) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    raw = json.dumps(
        {
            "hypotheses": [
                {"hypothesis": "爱尝鲜", "evidence": ["ENTP认知风格善于联想"]},
                {
                    "hypothesis": "正在学版画",
                    "evidence": [
                        "intp 型",
                        "收藏版画入门",
                        " 收藏版画入门 ",
                        "回看 PRINTPRO 教程",
                        "2026-12-22",
                        "本轮无新增记录",
                        "2026-12-23 收藏了木刻教程",
                    ],
                },
            ]
        }
    )
    service = FakeStructuredService(raw)
    profile = {"mbti": {"type": "INTP"}}
    insights = await InsightAnalyzer(service).analyze(
        awareness_notes=[
            AwarenessNote(observation="收藏版画入门，回看 PRINTPRO 教程"),
            AwarenessNote(observation="2026-12-23 收藏了木刻教程"),
        ],
        preference={},
        soul_profile={"core": profile} if nested else profile,
    )
    assert [(row.hypothesis, row.evidence) for row in insights] == [
        ("正在学版画", ["收藏版画入门", "回看 PRINTPRO 教程", "2026-12-23 收藏了木刻教程"])
    ]
    assert len(service.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("title", "include_prior"),
    [
        ("用户沉迷看明星娱乐八卦。", True),
        ("用户沉迷看明星娱乐八卦。", False),
        ("用户可能也关注明星访谈。", True),
    ],
)
async def test_claim_copy_cannot_be_its_own_or_a_prior_source(
    title: str, include_prior: bool
) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    rejected = InsightHypothesis(
        hypothesis="用户沉迷看明星娱乐八卦。", confidence=0.36, user_verdict="rejected"
    )
    service = FakeStructuredService(
        json.dumps(
            {
                "hypotheses": [
                    {
                        "hypothesis": title,
                        "evidence": ["用户沉迷看明星娱乐八卦。"],
                        "confidence": 0.36,
                    }
                ]
            }
        )
    )
    with pytest.raises(InsightGenerationError, match="text evidence"):
        await InsightAnalyzer(service).analyze(
            awareness_notes=[
                AwarenessNote(
                    observation="用户说并不喜欢明星八卦，之前看访谈只为听摄影师讲现场布光。"
                )
            ],
            existing_insights=[rejected] if include_prior else [],
            preference={},
            soul_profile={},
        )
    assert len(service.calls) == 1
    assert rejected.evidence == [] and rejected.user_verdict == "rejected"


@pytest.mark.asyncio
async def test_claim_filter_keeps_independent_evidence_and_direct_observations() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService(
        json.dumps(
            [
                {"hypothesis": "喜欢八卦", "evidence": ["喜欢八卦。"]},
                {"hypothesis": "想学 MIDI 音序", "evidence": ["打算作曲。"]},
                {"hypothesis": "打算作曲", "evidence": ["想学  MIDI 音序"]},
                {
                    "hypothesis": "对摄影感兴趣。",
                    "evidence": ["喜欢八卦！", "对摄影感兴趣", "不喜欢八卦", "收藏了布光演示"],
                },
                {"hypothesis": "在学摄影。", "evidence": ["在学摄影。"]},
            ]
        )
    )
    results = await InsightAnalyzer(service).analyze(
        awareness_notes=[
            AwarenessNote(observation="不喜欢八卦，收藏了布光演示"),
            AwarenessNote(observation="在学摄影"),
        ],
        existing_insights=[
            InsightHypothesis(hypothesis="喜欢八卦。", user_verdict="rejected"),
            InsightHypothesis(hypothesis="在学摄影。"),
        ],
        preference={},
        soul_profile={},
    )
    assert [(row.hypothesis, row.evidence) for row in results] == [
        ("对摄影感兴趣。", ["不喜欢八卦", "收藏了布光演示"]),
        ("在学摄影。", ["在学摄影。"]),
    ]
    assert len(service.calls) == 1


@pytest.mark.asyncio
async def test_no_update_notices_do_not_become_user_insights_or_require_a_call() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService(
        '{"hypotheses":[{"evidence":["本次没有更新"],"hypothesis":"用户没有更新记录","confidence":1}]}'
    )
    rows = await InsightAnalyzer(service).analyze(
        awareness_notes=[
            AwarenessNote(observation="本次没有更新。"),
            AwarenessNote(observation="  暂无新数据  "),
            AwarenessNote(observation="本轮无新增记录"),
        ],
        preference={},
        soul_profile={"mbti": {"type": "INTP"}},
    )
    assert rows == [] and not service.calls


@pytest.mark.asyncio
async def test_negative_feedback_and_context_survive_next_to_an_empty_notice() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService('{"hypotheses":[]}')
    rows = [
        AwarenessNote(observation="用户说没有更新软件，旧版用得更习惯。"),
        AwarenessNote(observation="本次没有更新", trend="近三周停更"),
        AwarenessNote(observation="用户没有养猫，只是给邻居找临时寄养。"),
        AwarenessNote(observation="用户明确说不喜欢八卦。"),
    ]
    assert (
        await InsightAnalyzer(service).analyze(
            awareness_notes=[AwarenessNote(observation="暂无新增记录。"), *rows],
            preference={},
            soul_profile={},
        )
        == []
    )
    assert len(service.calls) == 1
    user = str(service.calls[0]["user_input"])
    assert "暂无新增记录。" not in user
    assert all(note.observation in user for note in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lines",
    [["INTP类型"], ["2026-12-22", "2026-12-22"], ["2026年12月22日"], ["本轮无新增记录"]],
)
async def test_metadata_only_insight_must_not_advance_the_batch(lines: list[str]) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    service = FakeStructuredService(json.dumps([{"hypothesis": "爱深度思考", "evidence": lines}]))
    with pytest.raises(InsightGenerationError):
        await InsightAnalyzer(service).analyze(
            awareness_notes=[AwarenessNote(observation="看了一个展览")],
            preference={},
            soul_profile={},
        )
    assert len(service.calls) == 1


@pytest.mark.asyncio
async def test_unsubstantiated_new_insights_cannot_consume_the_note_batch() -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    service = FakeStructuredService('{"hypotheses":[{"hypothesis":"喜欢音乐","evidence":[]}]}')
    with pytest.raises(InsightGenerationError):
        await InsightAnalyzer(service).analyze(
            awareness_notes=[AwarenessNote(observation="今天没有新的观看或互动记录。")],
            preference={},
            soul_profile={},
        )
    assert len(service.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("confidence", [True, "NaN", "Infinity", 10**400])
async def test_insight_recovers_valid_siblings_and_rejects_false_confidence(
    confidence: object,
) -> None:
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer

    service = FakeStructuredService(
        json.dumps(
            {
                "hypotheses": [
                    {
                        "hypothesis": "偏好实拍",
                        "evidence": [1, "夜景", None, ["错误"]],
                        "confidence": confidence,
                    },
                    None,
                    {"hypothesis": {"错位": True}, "confidence": 1.0},
                    {"hypothesis": "偏好排练片段", "confidence": "0.76", "evidence": ["排练实拍"]},
                ]
            }
        )
    )
    results = await InsightAnalyzer(service).analyze(
        awareness_notes=[AwarenessNote(observation="夜景")], preference={}, soul_profile={}
    )
    assert len(service.calls) == 1
    assert [item.hypothesis for item in results] == ["偏好实拍", "偏好排练片段"]
    assert results[0].evidence == ["夜景"]
    assert [item.confidence for item in results] == [0.5, 0.76]
