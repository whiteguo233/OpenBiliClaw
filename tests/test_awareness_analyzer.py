from __future__ import annotations

import json
from pathlib import Path

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.profile import AwarenessNote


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
async def test_awareness_analyzer_builds_notes_from_recent_events() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(
        json.dumps(
            [
                {
                    "date": "2026-03-08",
                    "observation": "最近连续浏览高信息密度内容。",
                    "trend": "更偏向深度解释而非轻量消遣。",
                    "emotion_guess": "可能处于主动吸收和整理信息的阶段。",
                }
            ],
            ensure_ascii=False,
        )
    )

    notes = await AwarenessAnalyzer(service).analyze(
        events=[{"event_type": "view", "title": "AI 工具实测"}],
        preference={},
        soul_profile={},
    )

    assert notes[0].observation.startswith("最近连续浏览")
    assert notes[0].trend.startswith("更偏向深度解释")
    assert service.calls


@pytest.mark.asyncio
async def test_awareness_analyzer_accepts_object_wrapped_notes() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(
        json.dumps(
            {
                "results": [
                    {
                        "date": "2026-03-08",
                        "observation": "最近连续浏览高信息密度内容。",
                        "trend": "更偏向深度解释而非轻量消遣。",
                        "emotion_guess": "可能处于主动吸收和整理信息的阶段。",
                    }
                ]
            },
            ensure_ascii=False,
        )
    )

    notes = await AwarenessAnalyzer(service).analyze(
        events=[{"event_type": "view", "title": "AI 工具实测"}],
        preference={},
        soul_profile={},
    )

    # Phase 0 evidence chain adds a generative ``note_id`` per note, so compare
    # the semantic fields rather than full dataclass equality.
    assert len(notes) == 1
    assert notes[0].date == "2026-03-08"
    assert notes[0].observation == "最近连续浏览高信息密度内容。"
    assert notes[0].trend == "更偏向深度解释而非轻量消遣。"
    assert notes[0].emotion_guess == "可能处于主动吸收和整理信息的阶段。"
    assert notes[0].note_id  # generated, non-empty


@pytest.mark.asyncio
async def test_awareness_analyzer_raises_on_invalid_json() -> None:
    from openbiliclaw.soul.awareness_analyzer import (
        AwarenessAnalyzer,
        AwarenessGenerationError,
    )

    analyzer = AwarenessAnalyzer(FakeStructuredService("not-json"))
    with pytest.raises(AwarenessGenerationError, match="invalid JSON"):
        await analyzer.analyze(
            events=[{"event_type": "view", "title": "AI 工具实测"}],
            preference={},
            soul_profile={},
        )


def test_merge_awareness_notes_deduplicates_same_day_observation() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    analyzer = AwarenessAnalyzer(FakeStructuredService("[]"))
    existing = [
        AwarenessNote(
            date="2026-03-08",
            observation="最近连续浏览高信息密度内容。",
            trend="更偏向深度解释。",
            emotion_guess="专注",
        )
    ]
    incoming = [
        AwarenessNote(
            date="2026-03-08",
            observation="最近连续浏览高信息密度内容。",
            trend="更偏向深度解释而非轻量消遣。",
            emotion_guess="专注",
        )
    ]

    merged = analyzer.merge_notes(existing, incoming)

    assert len(merged) == 1


@pytest.mark.asyncio
async def test_awareness_analyzer_can_use_unified_service() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(
        json.dumps(
            [
                {
                    "date": "2026-03-08",
                    "observation": "最近更专注。",
                    "trend": "更偏向深度浏览。",
                    "emotion_guess": "可能在主动整理信息。",
                }
            ],
            ensure_ascii=False,
        )
    )

    notes = await AwarenessAnalyzer(service).analyze(
        events=[{"event_type": "view", "title": "AI 视频"}],
        preference={},
        soul_profile={},
    )

    assert notes[0].observation == "最近更专注。"
    assert service.calls


def test_awareness_analyzer_requires_core_memory_task_service() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    with pytest.raises(TypeError, match="complete_structured_task"):
        AwarenessAnalyzer(FakeRegistry("[]"))


# --- _coerce_note_list parser tolerance (v0.3.x awareness resilience) ---


def test_coerce_note_list_wraps_singular_note_dict() -> None:
    """A bare single-note dict (MiMo reasoning-model shape) is wrapped into a list."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    payload = {
        "date": "2026-03-08",
        "observation": "最近连续浏览硬核教程。",
        "trend": "更偏向深度解释。",
        "emotion_guess": "专注吸收信息。",
    }
    assert AwarenessAnalyzer._coerce_note_list(payload) == [payload]


def test_coerce_note_list_singular_note_requires_observation() -> None:
    """A dict that lacks the load-bearing `observation` field is NOT a single note."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    # Has date/trend/emotion_guess but no observation — worthless, reject.
    payload = {"date": "2026-03-08", "trend": "x", "emotion_guess": "y"}
    assert AwarenessAnalyzer._coerce_note_list(payload) is None


@pytest.mark.parametrize(
    "wrapper_key",
    ["observations", "recent_observations", "latest", "latest_observations"],
)
def test_coerce_note_list_accepts_new_wrapper_keys(wrapper_key: str) -> None:
    """Expanded wrapper-key vocabulary covers shapes MiMo / reasoning models emit."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    inner = [
        {
            "date": "2026-03-08",
            "observation": "最近连续浏览硬核教程。",
            "trend": "更偏向深度解释。",
            "emotion_guess": "专注吸收信息。",
        }
    ]
    assert AwarenessAnalyzer._coerce_note_list({wrapper_key: inner}) == inner


def test_coerce_note_list_accepts_dict_wrapped_singular_under_known_key() -> None:
    """A known wrapper key whose value is itself a single note dict is recovered."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    inner = {
        "date": "2026-03-08",
        "observation": "最近连续浏览硬核教程。",
        "trend": "更偏向深度解释。",
        "emotion_guess": "专注吸收信息。",
    }
    assert AwarenessAnalyzer._coerce_note_list({"notes": inner}) == [inner]


@pytest.mark.parametrize(
    "garbage",
    [
        "scalar",
        42,
        None,
        {},
        {"unrelated_key": "value"},
        {"results": "not-a-list-or-note"},
    ],
)
def test_coerce_note_list_rejects_garbage_shapes(garbage: object) -> None:
    """Genuinely unrecoverable shapes still return None — no silent fabrication."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    assert AwarenessAnalyzer._coerce_note_list(garbage) is None


@pytest.mark.asyncio
async def test_awareness_analyzer_consumes_singular_note_fixture() -> None:
    """End-to-end: a real-shape MiMo singular-note JSON is parsed into one AwarenessNote."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    fixture_path = Path(__file__).parent / "fixtures" / "awareness_singular_note.json"
    raw = fixture_path.read_text(encoding="utf-8")

    notes = await AwarenessAnalyzer(FakeStructuredService(raw)).analyze(
        events=[{"event_type": "view", "title": "AI 工具实测"}],
        preference={},
        soul_profile={},
    )

    assert len(notes) == 1
    assert notes[0].observation.startswith("最近连续浏览")
    assert notes[0].date == "2026-03-08"


@pytest.mark.asyncio
async def test_awareness_analyzer_consumes_wrapped_notes_after_shared_parser_migration() -> None:
    """Regression guard: wrapper parsing survives the shared-helper migration."""
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    raw = json.dumps(
        {
            "observations": [
                {
                    "date": "2026-03-08",
                    "observation": "最近连续浏览系统拆解内容。",
                    "trend": "偏好结构化解释。",
                    "emotion_guess": "专注",
                }
            ]
        },
        ensure_ascii=False,
    )

    notes = await AwarenessAnalyzer(FakeStructuredService(raw)).analyze(
        events=[{"event_type": "view", "title": "系统拆解"}],
        preference={},
        soul_profile={},
    )

    assert len(notes) == 1
    assert notes[0].observation == "最近连续浏览系统拆解内容。"


@pytest.mark.asyncio
async def test_per_note_evidence_is_kept_exact_when_the_model_cites_real_events() -> None:
    """A validated per-note citation is exact, not approximate.

    Before this, attribution was always per-round: the whole consumed batch was
    stapled onto every note with `approximate=True`, so "which events produced
    this observation" was unanswerable even when the model knew.
    """
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    raw = json.dumps(
        {
            "notes": [
                {
                    "date": "2026-07-26",
                    "observation": "连续完整看完木工长视频。",
                    "trend": "深度投入。",
                    "emotion_guess": "专注",
                    "source_event_ids": [11, 13],
                },
                {
                    "date": "2026-07-26",
                    "observation": "说不清是哪几条造成的整体印象。",
                    "trend": "面上的观察。",
                    "emotion_guess": "中性",
                    "source_event_ids": [],
                },
            ],
            "confusions": [],
        },
        ensure_ascii=False,
    )
    events = [{"id": item, "event_type": "view", "title": f"e{item}"} for item in (11, 12, 13)]

    notes, _ = await AwarenessAnalyzer(FakeStructuredService(raw)).analyze_with_confusions(
        events=events,
        preference={},
        soul_profile={},
    )

    assert len(notes) == 2
    precise, vague = notes
    assert precise.source_event_ids == [11, 13]
    assert precise.source_event_ids_approximate is False, "a validated citation is exact"
    # No citation → honest fallback to the whole batch, explicitly flagged.
    assert vague.source_event_ids == [11, 12, 13]
    assert vague.source_event_ids_approximate is True


@pytest.mark.asyncio
async def test_hallucinated_evidence_ids_fall_back_to_approximate_attribution(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An id outside the analysed batch must never enter the evidence chain.

    A chain pointing at events that never fed the observation is worse than an
    honest approximate one, so one bad id demotes the whole note rather than
    keeping the plausible-looking survivors.
    """
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    raw = json.dumps(
        {
            "notes": [
                {
                    "date": "2026-07-26",
                    "observation": "引用了没给过的事件。",
                    "trend": "无。",
                    "emotion_guess": "中性",
                    "source_event_ids": [11, 999],
                }
            ],
            "confusions": [],
        },
        ensure_ascii=False,
    )
    events = [{"id": item, "event_type": "view", "title": f"e{item}"} for item in (11, 12)]

    with caplog.at_level("WARNING"):
        notes, _ = await AwarenessAnalyzer(FakeStructuredService(raw)).analyze_with_confusions(
            events=events,
            preference={},
            soul_profile={},
        )

    assert notes[0].source_event_ids == [11, 12], "demoted to the real batch"
    assert notes[0].source_event_ids_approximate is True
    assert 999 not in notes[0].source_event_ids
    assert "outside the analysed batch" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [True, False])
async def test_awareness_keeps_valid_siblings_without_persisting_nested_text(wrapped: bool) -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    payload = {
        "notes": [
            None,
            {"observation": ["内容嵌套"]},
            {"observation": "连续关注实拍", "trend": False, "source_event_ids": [7]},
        ],
        "confusions": [
            {"observation": {"无效": True}},
            {"observation": "关注点不明", "interpretation_confidence": "NaN", "evidence_refs": 7},
            {"observation": "疑惑二", "evidence_refs": [7, True, {}, "n1"]},
        ],
    }
    service = FakeStructuredService(
        json.dumps({"result": {"data": payload}} if wrapped else payload)
    )
    notes, confusions = await AwarenessAnalyzer(service).analyze_with_confusions(
        events=[{"id": 7, "title": "实拍"}], preference={}, soul_profile={}
    )
    assert len(service.calls) == 1
    assert [note.observation for note in notes] == ["连续关注实拍"]
    assert notes[0].source_event_ids == [7]
    assert notes[0].trend == ""
    assert [row["observation"] for row in confusions] == ["关注点不明", "疑惑二"]
    assert confusions[0]["interpretation_confidence"] == 0.0
    assert confusions[0]["evidence_refs"] == []
    assert confusions[1]["evidence_refs"] == ["7", "n1"]


@pytest.mark.asyncio
async def test_plain_awareness_recovers_siblings_in_mixed_wrapped_array() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(
        json.dumps(
            {
                "notes": [
                    {"observation": "一"},
                    None,
                    {"observation": {"无效": "二"}},
                    {"observation": "三"},
                ]
            }
        )
    )
    notes = await AwarenessAnalyzer(service).analyze(
        events=[{"id": 9}], preference={}, soul_profile={}
    )
    assert [note.observation for note in notes] == ["一", "三"]


@pytest.mark.parametrize(
    "claimed",
    [[11.9], [11, True], [11, None], [11, "1_2"], [11, float("inf")], ["1.1e1", 12]],
)
async def test_bad_citation_never_turns_into_a_precise_event_match(claimed: list[object]) -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(
        json.dumps(
            {
                "notes": [
                    {"observation": "引用有误", "source_event_ids": claimed},
                    {"observation": "正常的观察", "source_event_ids": [" 12 ", 11.0, 12]},
                ]
            }
        )
    )
    notes, _ = await AwarenessAnalyzer(service).analyze_with_confusions(
        events=[{"id": 11}, {"id": 12}, {"id": 13}], preference={}, soul_profile={}
    )
    assert len(service.calls) == 1
    assert notes[0].source_event_ids == [11, 12, 13]
    assert notes[0].source_event_ids_approximate
    assert notes[1].source_event_ids == [12, 11]
    assert not notes[1].source_event_ids_approximate


def test_awareness_input_evidence_has_only_distinct_positive_integer_ids() -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    raw = [5, "5", " 6 ", 7.0, 8.4, "9_0", True, -3, 0, None, float("inf"), 1e25]
    assert AwarenessAnalyzer._event_ids_from([{"id": value} for value in raw]) == [5, 6, 7]


@pytest.mark.parametrize(
    ("raw", "expected_notes", "expected_confusions"),
    [
        (
            '{"notes":[{"observation":"完整"},{"observation":"未完","source_event_ids":[1',
            ["完整"],
            [],
        ),
        (
            '{"data":{"notes":[{"observation":"甲"},broken,{"observation":"乙"}],'
            '"confusions":[bad,{"observation":"丙"}]}}',
            ["甲", "乙"],
            ["丙"],
        ),
        (
            '{"notes":[{"observation":"甲"}],"confusions":[{"observation":"乙"},'
            '{"observation":"截断","evidence_refs":[1',
            ["甲"],
            ["乙"],
        ),
        (
            '[{"observation":"甲"},bad,{"observation":"乙"}]',
            ["甲", "乙"],
            [],
        ),
        (
            '{"notes":[{"observation":"冲突","source_event_ids":[2],"source_event_ids":[1]},'
            '{"observation":"完整"}]}',
            ["完整"],
            [],
        ),
    ],
)
async def test_grouped_awareness_keeps_only_complete_records_in_their_own_section(
    raw: str, expected_notes: list[str], expected_confusions: list[str]
) -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer

    service = FakeStructuredService(raw)
    notes, confusions = await AwarenessAnalyzer(service).analyze_with_confusions(
        events=[{"id": 1}, {"id": 2}], preference={}, soul_profile={}
    )
    assert [note.observation for note in notes] == expected_notes
    assert [row["observation"] for row in confusions] == expected_confusions
    assert len(service.calls) == 1


@pytest.mark.parametrize("with_confusions", [True, False])
async def test_unfinished_first_note_is_not_a_complete_citation(with_confusions: bool) -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer, AwarenessGenerationError

    analyzer = AwarenessAnalyzer(
        FakeStructuredService('{"notes":[{"observation":"截断","source_event_ids":[1')
    )
    call = analyzer.analyze_with_confusions if with_confusions else analyzer.analyze
    with pytest.raises(AwarenessGenerationError):
        await call(events=[{"id": 1}, {"id": 10}], preference={}, soul_profile={})


@pytest.mark.parametrize("wrapped", [False, True])
def test_every_awareness_reply_prefix_keeps_only_fully_written_records(wrapped: bool) -> None:
    from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer, AwarenessGenerationError

    def encode(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    analyzer = AwarenessAnalyzer(FakeStructuredService(""))
    expected_notes = [
        {"observation": f'观察{i}，带引号"和逗号,', "source_event_ids": [112 + i]} for i in range(4)
    ]
    expected_questions = [
        {"observation": f"疑惑{i}，括号]", "evidence_refs": [122 + i]} for i in range(3)
    ]
    payload = {"notes": expected_notes, "confusions": expected_questions}
    full = encode({"result": {"data": payload}} if wrapped else payload)
    for cutoff in range(len(full) + 1):
        raw = full[:cutoff]
        try:
            notes, questions = analyzer._parse_with_confusions(raw)
        except AwarenessGenerationError:
            notes, questions = [], []
        assert notes == [item for item in expected_notes if encode(item) in raw], cutoff
        assert [(q["observation"], q["evidence_refs"]) for q in questions] == [
            (item["observation"], [str(122 + i)])
            for i, item in enumerate(expected_questions)
            if encode(item) in raw
        ], cutoff
