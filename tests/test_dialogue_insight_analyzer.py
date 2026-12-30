"""Dialogue learning must only use complete, independent evidence from this turn."""

from __future__ import annotations

import json
import logging

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.dialogue_insight_analyzer import (
    DialogueInsightAnalysisError,
    DialogueInsightAnalyzer,
)


def _wire(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class _Reply:
    def __init__(self, payload: object = None) -> None:
        self.payload = payload
        self.calls = 0

    async def complete_structured_task(self, **_: object) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content=_wire(self.payload))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "你好",
        " 午安！ ",
        "谢谢你～",
        "晚安。",
        "HELLO!",
        "Thank you.",
        "还不确定",
        "暂时还不确定，先看看再说。",
    ],
)
async def test_standalone_social_or_uncertain_message_does_not_extract(text: str) -> None:
    registry = _Reply({"settles": [{"kind": "speculation", "ref": "露营", "verdict": "confirm"}]})
    actual = await DialogueInsightAnalyzer(registry).extract(
        user_message=text,
        assistant_reply="那你应该还是喜欢露营的。",
        core_memory={},
        active_list={"speculations": [{"domain": "露营"}]},
    )
    assert registry.calls == 0
    assert actual == {"candidates": [], "settles": []}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "是的",
        "好",
        "不",
        "算了",
        "喜欢",
        "继续",
        "谢谢，我喜欢纪录片。",
        "你好，别推荐露营。",
        "还不确定，但肯定不喜欢带货",
        "还不确定？",
        "不是不确定",
        "我喜欢《晚安》",
        "我在学 hello world",
        "你是谁？我不喜欢滑雪",
        "我喜欢看《我是谁》",
        "你觉得我是个喜欢旅行的人吗？",
        "你能做什么？我需要无障碍字幕。",
        "我是个怎样的人并不重要，我喜欢植物。",
        "What can you do? I like climbing.",
    ],
)
async def test_consent_denial_and_substantive_messages_still_extract(text: str) -> None:
    registry = _Reply({})
    await DialogueInsightAnalyzer(registry).extract(
        user_message=text, assistant_reply="明白。", core_memory={}
    )
    assert registry.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "你是谁？",
        "你有什么功能",
        " 你能做什么？ ",
        "我是谁",
        "你了解我多少？",
        "你觉得我是个怎样的人？",
        "你知道我是谁吗？",
        "你还记得我吗？",
        "Who are you?",
        "What can you do?",
        "Who am I?",
    ],
)
async def test_identity_and_capability_queries_are_not_personal_signals(text: str) -> None:
    registry = _Reply({"settles": [{"kind": "speculation", "ref": "滑雪", "verdict": "confirm"}]})
    result = await DialogueInsightAnalyzer(registry).extract(
        user_message=text,
        assistant_reply="你之前聊过滑雪。",
        core_memory={},
        active_list={"speculations": [{"domain": "滑雪"}]},
    )
    assert registry.calls == 0
    assert result == {"candidates": [], "settles": []}


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["还不确定。", "你是谁？", "What can you do?"])
async def test_anchor_requires_a_decision_even_for_a_noncommittal_turn(text: str) -> None:
    registry = _Reply({"anchor": {"relation": "ambiguous"}})
    result = await DialogueInsightAnalyzer(registry).extract(
        user_message=text,
        assistant_reply="等你想好了再说。",
        core_memory={},
        anchor={"kind": "hypothesis", "ref": "tag"},
    )
    assert registry.calls == 1
    assert result["anchor"] == {"relation": "ambiguous", "interpretation": "", "derived": []}


@pytest.mark.asyncio
async def test_assistant_only_claims_cannot_be_learned_as_user_statements() -> None:
    invented = {"content": "你应该还是喜欢露营的。", "confidence": 0.9, "evidence": "用户原话依据"}
    supported = {"content": "你喜欢城市漫步", "confidence": 0.84, "evidence": "爱在城里走走"}
    verbatim = {"content": "我想看更多纪录片", "confidence": 0.7, "evidence": ""}
    rows = [invented, supported, verbatim]
    registry = _Reply(
        {
            "candidates": [{"kind": "value", **row} for row in rows],
            "anchor": {"relation": "revise", "derived": rows},
        }
    )
    result = await DialogueInsightAnalyzer(registry).extract(
        user_message="我挺爱在城里走走。我想看更多纪录片。",
        assistant_reply="那你应该还是喜欢 露营的！你喜欢城市漫步。你说「我想看更多纪录片」。",
        core_memory={},
        anchor={"kind": "hypothesis", "ref": "tag"},
    )
    assert result["candidates"] == [{"kind": "value", **row} for row in rows[1:]]
    assert result["anchor"] == {
        "relation": "revise",
        "interpretation": "",
        "derived": rows[1:],
    }


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("order", ["before", "after", "ordinary"])
def test_dialogue_only_uses_finished_records_at_each_reply_boundary(
    wrapped: bool, order: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.CRITICAL)
    analyzer = DialogueInsightAnalyzer(_Reply())
    candidate = {
        "kind": "interest",
        "content": '留意带引号"和逗号,的字幕',
        "confidence": 0.75,
        "evidence": "用户常看",
    }
    anchor = {
        "relation": "revise",
        "interpretation": "",
        "derived": [{"content": "只想听历史课", "confidence": 0.7, "evidence": "明确修正"}],
    }
    settle = {"kind": "insight", "ref": "8d079022", "verdict": "reject", "note": "用户否定"}
    reply: dict[str, object] = {"candidates": [candidate]}
    if order == "before":
        reply = {"anchor": anchor, **reply}
    elif order == "after":
        reply["anchor"] = anchor
    else:
        reply["settles"] = [settle]
    raw = _wire({"result": {"data": reply}} if wrapped else reply)
    for cut in range(len(raw) + 1):
        prefix = raw[:cut]
        try:
            result = analyzer._parse_response(
                prefix, anchor_kind="" if order == "ordinary" else "hypothesis"
            )
        except DialogueInsightAnalysisError:
            result = {}
        assert result.get("candidates", []) == ([candidate] if _wire(candidate) in prefix else [])
        assert result.get("settles", []) == ([settle] if _wire(settle) in prefix else [])
        assert result.get("anchor") == (anchor if _wire(anchor) in prefix else None)


def test_dialogue_rejects_repeated_decision_fields_and_keeps_complete_siblings() -> None:
    raw = (
        '{"settles":[{"kind":"insight","ref":"a","verdict":"reject","verdict":"confirm"},'
        '{"kind":"confusion","ref":7,"verdict":"confirm","note":null}],'
        '"anchor":{"relation":"support","relation":"contradict"}}'
    )
    result = DialogueInsightAnalyzer(_Reply())._parse_response(raw, anchor_kind="hypothesis")
    assert result["anchor"] is None
    assert result["settles"] == [
        {"kind": "confusion", "ref": "7", "verdict": "confirm", "note": ""}
    ]


def test_conflicting_settles_never_choose_an_answer_by_array_order() -> None:
    a = {"kind": "insight", "ref": "a", "verdict": "confirm"}
    b = {"kind": "speculation", "ref": "a", "verdict": "confirm"}
    c = {"kind": "confusion", "ref": 42, "verdict": "reject"}
    rows = [a, b, {**a, "verdict": "reject"}, c, a, b]
    rows += [{**c, "ref": bad} for bad in (None, [], {}, True, 3.5)]
    result = DialogueInsightAnalyzer(_Reply())._parse_response(_wire({"settles": rows}))
    assert result["settles"] == [{**b, "note": ""}, {**c, "ref": "42", "note": ""}]


@pytest.mark.parametrize("bad", [None, False, True, "NaN", "Infinity", 2.5, -1, {}, 10**400])
def test_malformed_signals_do_not_count_as_confirmations(bad: object) -> None:
    row = {"kind": "interest", "content": "字幕", "confidence": "0.65324", "evidence": None}
    rows = [
        {**row, "content": None},
        {**row, "content": {"text": "字幕"}},
        {**row, "kind": "inferred"},
        {**row, "confidence": bad},
        row,
    ]
    result = DialogueInsightAnalyzer(_Reply())._parse_response(
        _wire(
            {"candidates": rows, "anchor": {"relation": "revise", "derived": rows[:2] + rows[3:]}}
        ),
        anchor_kind="hypothesis",
    )
    signal = {"content": "字幕", "confidence": 0.6532, "evidence": ""}
    assert result["candidates"] == [{"kind": "interest", **signal}]
    assert result["anchor"] == {"relation": "revise", "interpretation": "", "derived": [signal]}


@pytest.mark.asyncio
async def test_dialogue_caps_unique_candidates_after_filtering_usage_and_conflicts() -> None:
    def item(text: str, kind: str = "interest") -> dict[str, object]:
        return {"kind": kind, "content": text, "confidence": 0.6}

    registry = _Reply(
        {
            "candidates": [
                item("系统配置与测试"),
                item("音乐"),
                item("播客"),
                item("播 客"),
                item("纪录片"),
                item("访谈"),
                item("历史"),
                item("音乐", "dislike"),
            ]
        }
    )
    result = await DialogueInsightAnalyzer(registry).extract(
        user_message="改完 config.toml 测试一下。一直喜欢播客、纪录片、访谈和历史。",
        assistant_reply="好的。",
        core_memory={},
    )
    assert result["candidates"] == [
        {**item(text), "evidence": ""} for text in ("播客", "纪录片", "访谈")
    ]
    assert registry.calls == 1
