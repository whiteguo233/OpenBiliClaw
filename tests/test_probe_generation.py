"""Probe requests should fit available slots and keep independent valid replies."""

from __future__ import annotations

import json
from datetime import datetime
from itertools import product

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.prompts import (
    build_avoidance_generation_prompt,
    build_speculation_generation_prompt,
)
from openbiliclaw.soul.avoidance_speculator import (
    AvoidanceSpeculator,
    AvoidanceState,
    SpeculativeAvoidance,
    _compute_source_mode_quota,
)
from openbiliclaw.soul.profile import OnionProfile
from openbiliclaw.soul.speculator import InterestSpeculator, SpeculativeState

_NOW = datetime(2026, 12, 27, 5)
_MODES = ("negative_signal", "positive_boundary", "style_boundary")
_GOOD = {
    "domain": "夜间街拍",
    "reason": "你常看低光拍摄的实测，试试从巷子里的灯光入手，取景思路很接近。",
    "specifics": ["街边光斑", "路灯下的剪影"],
    "confidence": 0.55,
    "source_mode": "style_boundary",
    "source_signal": "不喜欢曝光一闪一闪的剪辑",
}


class _Model:
    def __init__(self, reply: str = "[]") -> None:
        self.reply = reply
        self.inputs: list[str] = []

    async def complete_structured_task(self, *, user_input: str, **_: object) -> LLMResponse:
        self.inputs.append(user_input)
        return LLMResponse(content=self.reply)


def _avoidance_input(model: _Model) -> dict[str, object]:
    raw = model.inputs[0].split("<avoidance_generation_context>")[1]
    return json.loads(raw.split("</avoidance_generation_context>")[0])


async def _generated_domains(kind: str, raw: str) -> list[str]:
    model = _Model(raw)
    if kind == "speculations":
        interests = await InterestSpeculator(llm_service=model)._generate(
            OnionProfile(), SpeculativeState(), _NOW
        )
        domains = [row.domain for row in interests.active]
    else:
        avoidances = await AvoidanceSpeculator(llm_service=model, data_dir=None)._generate(
            OnionProfile(), AvoidanceState(), _NOW
        )
        domains = [row.domain for row in avoidances.active]
    assert len(model.inputs) == 1
    return domains


@pytest.mark.parametrize(("slots", "expected"), [(1, 3), (2, 4), (3, 6)])
async def test_small_probe_refills_keep_an_alternate_without_requesting_five(
    slots: int, expected: int
) -> None:
    interest, avoidance = _Model(), _Model()
    await InterestSpeculator(
        llm_service=interest, max_active=slots, challenge_max_active=0
    )._generate(OnionProfile(), SpeculativeState(), _NOW)
    assert len(interest.inputs) == 1
    assert f"请生成 {expected} 个" in interest.inputs[0]
    await AvoidanceSpeculator(llm_service=avoidance, data_dir=None, max_active=slots)._generate(
        OnionProfile(), AvoidanceState(), _NOW
    )
    assert len(avoidance.inputs) == 1
    payload = _avoidance_input(avoidance)
    assert payload["count"] == expected
    quota = payload["source_mode_quota"]
    assert isinstance(quota, dict)
    assert sum(quota.values()) == expected


def test_avoidance_quotas_match_the_requested_total_and_never_fill_a_full_mode() -> None:
    for counts in product(range(3), repeat=3):
        active = [
            SpeculativeAvoidance(source_mode=mode)
            for mode, number in zip(_MODES, counts, strict=True)
            for _ in range(number)
        ]
        for requested in range(3, 8):
            quota = _compute_source_mode_quota(active, slots=2, count=requested)
            assert sum(quota.values()) == (0 if sum(counts) == 6 else requested)
            for mode, current in zip(_MODES, counts, strict=True):
                assert (quota[mode] == 0) == (current == 2)


async def test_saturated_avoidance_modes_do_not_trigger_a_generation() -> None:
    model = _Model()
    active = [
        SpeculativeAvoidance(domain=f"{mode}{i}", source_mode=mode)
        for mode in _MODES
        for i in range(2)
    ]
    state = AvoidanceState(active=active)
    await AvoidanceSpeculator(llm_service=model, data_dir=None, max_active=8)._generate(
        OnionProfile(), state, _NOW
    )
    assert model.inputs == []
    assert state.active == active


@pytest.mark.parametrize("kind", ["speculations", "avoidances"])
@pytest.mark.parametrize(
    "invalid",
    [
        {"confidence": "unsure"},
        {"confidence": "NaN"},
        {"confidence": "Infinity"},
        {"confidence": True},
        {"confidence": 1.01},
        {"domain": ["嵌套"]},
        {"domain": None},
        {"domain": " null "},
        {"domain": "未知"},
        {"reason": {"detail": "这是一段不应作为理由使用的字典文本" * 2}},
        {"specifics": "景深和景别"},
        {"specifics": 42},
        {"specifics": ["ABC", " a b c "]},
        {"specifics": ["黄金分割", "n/a", "Unknown", None, []]},
        {"specifics": ["构图", "实拍"]},
    ],
)
async def test_malformed_probe_does_not_replace_or_abort_a_valid_sibling(
    kind: str, invalid: dict[str, object]
) -> None:
    broken = {
        **_GOOD,
        "domain": "构图",
        "confidence": 0.7,
        "specifics": ["黄金分割", "对角构图"],
        "source_mode": "negative_signal",
        "source_signal": "无关题材",
        **invalid,
    }
    raw = json.dumps({kind: [broken, _GOOD]}, ensure_ascii=False)
    assert await _generated_domains(kind, raw) == ["夜间街拍"]


@pytest.mark.parametrize(
    "invalid",
    [
        {"source_mode": "guess"},
        {"source_mode": ["negative_signal"]},
        {"source_signal": {}},
        {"source_signal": "None"},
        {"source_signal": " "},
    ],
)
async def test_avoidance_requires_a_recognized_source_and_text_signal(
    invalid: dict[str, object],
) -> None:
    raw = json.dumps({"avoidances": [{**_GOOD, **invalid}]})
    assert await _generated_domains("avoidances", raw) == []


@pytest.mark.parametrize("kind", ["speculations", "avoidances"])
async def test_complete_probe_survives_an_invalid_prefix_and_cut_tail(kind: str) -> None:
    raw = '{"' + kind + '":[{"domain":invalid},' + json.dumps(_GOOD) + ',{"domain":"截断"'
    assert await _generated_domains(kind, raw) == ["夜间街拍"]


def test_probe_prompts_separate_exclusions_and_keep_static_rules() -> None:
    def interest(label: str) -> list[dict[str, str]]:
        return build_speculation_generation_prompt(
            profile_summary=label,
            confirmed_domains=[label],
            existing_speculations=["打光"],
            cooldown_domains=["棚拍"],
            count=3,
        )

    first = interest("电影摄影")
    assert first[0] == interest("电路设计")[0]
    assert "电影摄影" in first[1]["content"].split("<main_axes>")[1].split("</main_axes>")[0]
    assert "棚拍" in first[1]["content"].split("<hard_exclude>")[1]
    assert "必须两两不同" not in first[0]["content"]
    assert "独立咖啡馆" not in first[0]["content"]

    def avoidance(label: str) -> list[dict[str, str]]:
        return build_avoidance_generation_prompt(
            profile_summary=label,
            confirmed_dislikes=["配音重复"],
            confirmed_likes=["微距"],
            existing_avoidances=["拖沓"],
            existing_avoidance_details=[{"domain": "拖沓", "specifics": ["重复开头"]}],
            cooldown_domains=["低清"],
            source_mode_quota={mode: 1 for mode in _MODES},
            count=3,
        )

    second = avoidance("高质量实拍")
    assert second[0] == avoidance("轻松")[0]
    assert "浅层热点复读" not in second[0]["content"]
    user = second[1]["content"]
    assert user.count("拖沓") == 1
    assert user.count("style_boundary") == 1
    assert all(word in user for word in ("重复开头", "低清", "微距", "配音重复"))


def test_avoidance_prompt_keeps_inactive_exclusions_and_a_stable_profile_prefix() -> None:
    def build(count: int) -> list[dict[str, str]]:
        return build_avoidance_generation_prompt(
            profile_summary={"likes": ["人像"], "dislikes": ["拖沓"]},
            confirmed_dislikes=["拖沓"],
            confirmed_likes=["人像"],
            existing_avoidances=["低清", "标题党"],
            existing_avoidance_details=[{"domain": "低清"}],
            cooldown_domains=[],
            source_mode_quota={"negative_signal": count},
            count=count,
        )

    first, second = build(3), build(6)
    assert first[0] == second[0]
    user = first[1]["content"]
    assert "标题党" in user
    assert (
        user.split('"source_mode_quota"')[0] == second[1]["content"].split('"source_mode_quota"')[0]
    )
