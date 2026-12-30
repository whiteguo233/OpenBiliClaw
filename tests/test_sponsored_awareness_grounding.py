"""Free cognition separates historical context and corrects rejected evidence once."""

from __future__ import annotations

import copy
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer, AwarenessGroundingError
from openbiliclaw.soul.cognition_cycle import CognitionCycle
from openbiliclaw.sponsored_runtime_state import (
    SponsoredRuntimeSettings,
    install_sponsored_settings,
    reset_sponsored_settings,
)


@pytest.fixture(autouse=True)
def free_mode():
    install_sponsored_settings(SponsoredRuntimeSettings(enabled=True))
    yield
    reset_sponsored_settings()


class RecordingService:
    def __init__(self, *, invalid_until_feedback: bool = False):
        self.calls: list[dict[str, Any]] = []
        self.invalid_until_feedback = invalid_until_feedback

    async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
        self.calls.append(kwargs)
        cited = (
            17
            if self.invalid_until_feedback and "<validation_feedback>" not in kwargs["user_input"]
            else 101
        )
        return LLMResponse(
            provider="sponsored",
            content=json.dumps(
                {
                    "notes": [
                        {"observation": "本轮浏览了 Rust 实践。", "source_event_ids": [cited]}
                    ],
                    "confusions": [],
                }
            ),
        )


def _events():
    return [
        {"id": 17, "event_type": "view", "context": "历史音乐浏览，仅供上下文"},
        {"id": 101, "event_type": "view", "context": "本轮 Rust 实践浏览"},
    ]


async def test_new_evidence_and_read_only_lookback_are_not_mixed_in_recent_events():
    service = RecordingService()
    await AwarenessAnalyzer(service).analyze_with_confusions(
        events=_events(), preference={}, soul_profile={}, source_event_ids=[101]
    )
    prompt = service.calls[0]["user_input"]
    recent = json.loads(
        re.search(r"<recent_events>\s*(.*?)\s*</recent_events>", prompt, re.S).group(1)
    )
    assert [row["id"] for row in recent] == [101]
    assert "read_only_lookback" in prompt and "历史音乐浏览" in prompt
    assert "101" not in service.calls[0]["system_instruction"]


async def test_compact_awareness_preserves_history_feedback_without_browser_fields() -> None:
    events = [
        {
            "id": 7,
            "event_type": "feedback",
            "title": "花园实录",
            "url": "https://example.invalid/tracking",
            "inferred_satisfaction": "negative",
            "metadata": {
                "feedback_type": "dislike",
                "feedback_note": "讲解失真",
                "timestamp": "2026-03-05T15:00:00Z",
                "browser_state": "debug only",
                "extra": {"finished": False, "progress": 0},
            },
        },
        {
            "id": 8,
            "event_type": "favorite",
            "title": "水彩速写",
            "metadata": {"retracted": True},
        },
        {"id": 9, "event_type": "view", "url": "https://example.invalid/only-context"},
        _events()[-1],
    ]
    original = copy.deepcopy(events)
    service = RecordingService()
    notes, _ = await AwarenessAnalyzer(
        service, confusions_prompt_view="compact-v1"
    ).analyze_with_confusions(events=events, preference={}, soul_profile={}, source_event_ids=[101])
    prompt = service.calls[0]["user_input"]
    history = prompt.partition("<read_only_lookback>\n")[2].partition("\n</read_only_lookback>")[0]
    assert len(history.splitlines()) == 3
    vote, undone, link = json.loads(history)
    assert all("id" not in item for item in [vote, undone, link])
    assert vote["inferred_satisfaction"] == "negative"
    assert vote["metadata"]["feedback_type"] == "dislike"
    assert vote["metadata"]["feedback_note"] == "讲解失真"
    assert vote["metadata"]["extra"] == {"finished": False, "progress": 0}
    assert vote["metadata"]["timestamp"] == "2026-03-05T15:00:00+00:00"
    assert "browser_state" not in vote["metadata"] and "url" not in vote
    assert undone["metadata"]["retracted"] and "已撤销" in undone["context"]
    assert link["url"] == "https://example.invalid/only-context"
    assert "<current_evidence_ids>\n[101]\n" in prompt
    assert notes[0].source_event_ids == [101]
    assert events == original


@pytest.mark.parametrize("view", ["legacy", "compact-v1"])
@pytest.mark.parametrize("with_confusions", [False, True])
async def test_only_compact_confusions_excludes_generated_dialogue_answers(
    view: str, with_confusions: bool
) -> None:
    events = [
        {
            "id": 17,
            "event_type": "dialogue",
            "title": "我喜欢林间散步",
            "metadata": json.dumps(
                {"source": "chat", "user_message": "我喜欢林间散步", "assistant_reply": "推荐沙滩"}
            ),
        },
        {
            "id": 101,
            "event_type": "dialogue",
            "title": "回复疑惑问题「编程」：我喜欢 Rust",
            "context": "用户在回复疑惑问题「编程」时说：我喜欢 Rust\n阿B 回复：推荐攀岩",
            "metadata": {
                "source": "chat",
                "user_message": "我喜欢 Rust",
                "assistant_reply": "推荐攀岩",
                "anchor_ref": "subject",
                "retracted": True,
            },
        },
    ]
    original = copy.deepcopy(events)
    service = RecordingService()
    analyzer = AwarenessAnalyzer(service, plain_prompt_view=view, confusions_prompt_view=view)
    kwargs = dict(events=events, preference={}, soul_profile={}, source_event_ids=[101])
    if with_confusions:
        notes, _ = await analyzer.analyze_with_confusions(**kwargs)
    else:
        notes = await analyzer.analyze(**kwargs)
    assert notes[0].source_event_ids == [101]
    assert events == original
    prompt = service.calls[0]["user_input"]
    current, history = prompt.split("<read_only_lookback>")
    assert "我喜欢 Rust" in current and "林间散步" not in current
    assert "编程" in current and "subject" in current and "(已撤销)" in current
    assert "林间散步" in history and "我喜欢 Rust" not in history
    assert "<current_evidence_ids>\n[101]\n" in history
    assert "id" not in json.loads(history.split("</read_only_lookback>")[0])[0]
    keep_answer = not (with_confusions and view == "compact-v1")
    assert ("攀岩" in current) is keep_answer
    assert ("沙滩" in history) is keep_answer
    assert history.count("我喜欢林间散步") == (2 if keep_answer else 1)
    assert "回复疑惑问题「编程」：我喜欢 Rust" in current


@pytest.mark.parametrize("with_confusions", [False, True])
async def test_legacy_and_plain_lookback_keep_the_original_rendering(
    with_confusions: bool,
) -> None:
    service = RecordingService()
    analyzer = AwarenessAnalyzer(
        service, plain_prompt_view="compact-v1", confusions_prompt_view="legacy"
    )
    call = analyzer.analyze_with_confusions if with_confusions else analyzer.analyze
    await call(events=_events(), preference={}, soul_profile={}, source_event_ids=[101])
    prompt = service.calls[0]["user_input"]
    history = prompt.partition("<read_only_lookback>\n")[2].partition("\n</read_only_lookback>")[0]
    expected = [
        {
            "event_type": "view",
            "context": "历史音乐浏览，仅供上下文",
            "metadata": {"time_quality": "ingest"},
        }
    ]
    assert history == json.dumps(expected, ensure_ascii=False, sort_keys=True, indent=2)


async def test_citation_index_keeps_order_and_only_one_copy_of_each_current_id() -> None:
    service = RecordingService()
    events = _events() + [{"id": 103, "title": "另一项记录"}]
    await AwarenessAnalyzer(service).analyze_with_confusions(
        events=events, preference={}, soul_profile={}, source_event_ids=[103, 101, 103]
    )
    body = service.calls[0]["user_input"].split("<current_evidence_ids>")[1]
    assert body.split("</current_evidence_ids>")[0].strip() == "[103,101]"


def test_unreadable_consecutive_day_count_uses_the_existing_grounding_error() -> None:
    with pytest.raises(AwarenessGroundingError) as error:
        AwarenessAnalyzer._ground_sponsored_dates(
            LLMResponse(provider="sponsored", content=""),
            [{"observation": "连续" + "9" * 5000 + "天", "source_event_ids": [101]}],
            _events(),
            [101],
        )
    assert error.value.code == "consecutive_days"


@pytest.mark.parametrize("claimed", [[101.5], [101, False], [101, {}], "101", ["1_01"]])
async def test_free_awareness_rejects_malformed_explicit_citations(claimed: object) -> None:
    class Service:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            return LLMResponse(
                provider="sponsored",
                content=json.dumps(
                    {"notes": [{"observation": "看了实践案例", "source_event_ids": claimed}]}
                ),
            )

    with pytest.raises(AwarenessGroundingError) as error:
        await AwarenessAnalyzer(Service()).analyze_with_confusions(
            events=_events(), preference={}, soul_profile={}, source_event_ids=[101]
        )
    assert error.value.code == "source_event_ids"


@pytest.mark.parametrize("with_confusions", [False, True])
async def test_awareness_partition_uses_the_callers_actual_route_once(
    monkeypatch: pytest.MonkeyPatch, with_confusions: bool
) -> None:
    calls: list[str] = []

    def selected_route(service: object, caller: str) -> bool:
        calls.append(caller)
        return caller == "soul.awareness_confusions"

    monkeypatch.setattr("openbiliclaw.llm.sponsored_adapter.uses_sponsored_route", selected_route)
    service = RecordingService()
    analyzer = AwarenessAnalyzer(service)
    call = analyzer.analyze_with_confusions if with_confusions else analyzer.analyze
    await call(events=_events(), preference={}, soul_profile={}, source_event_ids=[101])
    request = service.calls[0]
    assert calls == [request["caller"]]
    assert ("<read_only_lookback>" in request["user_input"]) == with_confusions
    assert request["user_input"].count("历史音乐浏览") == 1


async def test_grounding_retry_uses_feedback_without_adding_attempts(monkeypatch):
    monkeypatch.setattr("openbiliclaw.soul.cognition_cycle._AWARENESS_RETRY_BACKOFF_SECONDS", 0)
    service = RecordingService(invalid_until_feedback=True)
    cycle = object.__new__(CognitionCycle)
    cycle._awareness_analyzer = AwarenessAnalyzer(service)
    cycle._cognition_max_tokens = 2048
    cycle._confusion_manager = lambda: SimpleNamespace(list_for_generation_context=lambda: [])
    notes, _ = await cycle._awareness_with_retry(_events(), {}, {}, [101])
    assert len(service.calls) == 2 and notes[0].source_event_ids == [101]
    assert service.calls[0]["system_instruction"] == service.calls[1]["system_instruction"]
    assert "<validation_feedback>" in service.calls[1]["user_input"]
