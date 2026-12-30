"""Prompt-level guards for event provenance.

A prompt that shows 40 "关注了《X》" lines plus one shared ``created_at`` is an
invitation to invent "followed 40 creators in one day". These tests pin the
prompt shape: inventory arrives as one row, ingest time never arrives at all.
"""

from __future__ import annotations

import json

import pytest

from openbiliclaw.llm.prompts import (
    _INSIGHT_SYSTEM_PROMPT,
    _PREFERENCE_ANALYSIS_SYSTEM_PROMPT,
    build_awareness_prompt,
    build_awareness_with_confusions_prompt,
    build_preference_analysis_prompt,
    build_soul_profile_prompt,
)


def _snapshot_follow(name: str, mtime: int) -> dict[str, object]:
    return {
        "event_type": "follow",
        "title": name,
        "created_at": "2026-10-27 04:56:39",
        "metadata": {
            "up_name": name,
            "snapshot": True,
            "timestamp": mtime,
            "source": "account_sync",
        },
    }


def test_preference_prompt_collapses_a_follow_import() -> None:
    events = [_snapshot_follow(f"UP{i}", 1_584_271_945 + i * 86_400) for i in range(40)]

    messages = build_preference_analysis_prompt(events=events, existing_preference={})
    user_prompt = messages[1]["content"]

    assert user_prompt.count("账号导入存量") == 1
    assert "关注了 40 位创作者" in user_prompt
    assert "UP0" in user_prompt  # names survive for creator affinity
    assert "created_at" not in user_prompt
    assert "2026-10-27 04:56:39" not in user_prompt


@pytest.mark.parametrize("view", ["legacy", "compact-v1"])
@pytest.mark.parametrize("position", [0, 1, 2])
def test_preference_prompt_keeps_a_live_follow_beside_imported_creators(
    view: str, position: int
) -> None:
    events = [
        _snapshot_follow("旧关注甲", 1_584_271_945),
        _snapshot_follow("旧关注乙", 1_700_000_000),
    ]
    events.insert(
        position,
        {
            "event_type": "follow",
            "title": "刚关注的木雕课",
            "metadata": {"timestamp": 1_790_000_000, "source": "account_sync"},
        },
    )
    messages = build_preference_analysis_prompt(
        events=events, existing_preference={}, input_view=view
    )
    user = messages[1]["content"]
    rows = json.loads(user.split("<event_batch>")[1].split("</event_batch>")[0])
    assert len(rows) == 2
    live, inventory = rows if position == 0 else reversed(rows)
    assert live["title"] == "刚关注的木雕课"
    assert "snapshot_total" not in live["metadata"]
    assert inventory["metadata"]["snapshot_total"] == 2
    assert inventory["metadata"]["creators"] == ["旧关注甲", "旧关注乙"]


def test_preference_prompt_marks_undated_rows_as_time_unknown() -> None:
    events = [
        {
            "event_type": "view",
            "title": "某视频",
            "created_at": "2026-08-01 02:28:16",
            "metadata": {"bvid": "BV1"},
        }
    ]

    messages = build_preference_analysis_prompt(events=events, existing_preference={})
    user_prompt = messages[1]["content"]

    assert '"time_quality": "ingest"' in user_prompt
    assert "created_at" not in user_prompt


def test_compact_view_also_collapses_and_redacts() -> None:
    events = [_snapshot_follow(f"UP{i}", 1_584_271_945 + i * 86_400) for i in range(5)]

    messages = build_preference_analysis_prompt(
        events=events,
        existing_preference={},
        input_view="compact-v1",
    )
    user_prompt = messages[1]["content"]

    assert user_prompt.count("账号导入存量") == 1
    assert "created_at" not in user_prompt


def test_awareness_prompt_collapses_a_follow_import() -> None:
    events = [_snapshot_follow(f"UP{i}", 1_584_271_945 + i * 86_400) for i in range(12)]

    messages = build_awareness_prompt(
        events=events,
        preference_summary={},
        soul_profile={},
    )
    user_prompt = messages[1]["content"]

    assert user_prompt.count("账号导入存量") == 1
    assert "created_at" not in user_prompt


def test_preference_system_prompt_states_the_time_contract() -> None:
    assert "时间字段契约" in _PREFERENCE_ANALYSIS_SYSTEM_PROMPT
    assert "存量不是行为" in _PREFERENCE_ANALYSIS_SYSTEM_PROMPT
    assert "time_quality" in _PREFERENCE_ANALYSIS_SYSTEM_PROMPT


def test_soul_profile_prompt_forbids_inventory_as_extraversion_evidence() -> None:
    messages = build_soul_profile_prompt(
        preference_summary={},
        history_summary={},
        tone_profile=None,
        source_platform_mix={},
    )
    system_prompt = messages[0]["content"]

    assert "EI 只能由用户自己的表达支撑" in system_prompt
    assert "库存和配置" in system_prompt
    assert "0.50~0.58" in system_prompt


def test_insight_prompt_forbids_mbti_as_evidence() -> None:
    assert "MBTI 不是证据" in _INSIGHT_SYSTEM_PROMPT


def test_insight_prompt_uses_empty_fields_and_an_explicit_no_signal_answer() -> None:
    # Small JSON-mode models can return a filled example verbatim, including
    # evidence unrelated to the current user. Show shape but no such content.
    prompt = _INSIGHT_SYSTEM_PROMPT
    assert '{"hypotheses":[]}' in prompt
    assert '"evidence":[""]' in prompt and '"hypothesis":""' in prompt
    assert "掌控感" not in prompt and "最近连续浏览高信息密度内容" not in prompt
    assert "validated=true" in prompt and "confirmed/rejected" in prompt
    assert "逐字" in prompt


@pytest.mark.parametrize("view", ("legacy", "compact-v1"))
@pytest.mark.parametrize("path", ("preference", "awareness", "awareness_with_confusions"))
def test_real_cognition_prompt_paths_render_one_validated_action_time(view: str, path: str) -> None:
    events: list[dict[str, object]] = [
        {
            "event_type": "like",
            "title": "真实动作",
            "metadata": json.dumps(
                {"timestamp": "1785532358000", "liked_at": "2001-01-01T00:00:00Z"}
            ),
        },
        {
            "event_type": "like",
            "title": "时间未知",
            "metadata": {"timestamp": 200_000_000_000_000, "time_quality": "source"},
            "created_at": "2002-01-01T00:00:00Z",
        },
    ]
    before = json.dumps(events)
    if path == "preference":
        messages = build_preference_analysis_prompt(
            events=events, existing_preference={}, input_view=view
        )
    else:
        builder = (
            build_awareness_prompt
            if path == "awareness"
            else build_awareness_with_confusions_prompt
        )
        messages = builder(events=events, preference_summary={}, soul_profile={}, input_view=view)

    prompt = messages[1]["content"]
    assert prompt.count("2026-07-31T21:12:38+00:00") == 1
    tag = "event_batch" if path == "preference" else "recent_events"
    rows = json.loads(prompt.split(f"<{tag}>")[1].split(f"</{tag}>")[0])
    assert [(row["title"], row["metadata"]) for row in rows] == [
        ("真实动作", {"timestamp": "2026-07-31T21:12:38+00:00", "time_quality": "source"}),
        ("时间未知", {"time_quality": "ingest"}),
    ]
    for inaccurate in (
        "created_at",
        "2002-01-01",
        "liked_at",
        "2001-01-01",
        "1785532358000",
        "1976",
    ):
        assert inaccurate not in prompt
    assert json.dumps(events) == before
