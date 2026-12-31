from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from openbiliclaw.soul.layer_updaters import _preference_event, _protect_card_requests
from openbiliclaw.soul.pipeline import signal_from_feedback
from openbiliclaw.soul.preference_analyzer import PreferenceAnalyzer


def test_card_note_survives_compaction() -> None:
    signal = signal_from_feedback("comment", "一次野外观察", "以后多推荐天文摄影")
    payload = signal.payload
    event = _preference_event({"signal_type": signal.signal_type.value}, payload)
    compact = PreferenceAnalyzer(registry=Mock())._compact_event_for_prompt(event)
    assert compact["metadata"] == {"feedback_type": "comment", "feedback_note": payload["note"]}
    assert "metadata" not in payload
    assert _preference_event({"signal_type": "other"}, payload) == payload


@pytest.mark.parametrize(
    "note", ["以后多推荐天文摄影", "我一直都喜欢天文摄影", "今后优先给我推荐天文摄影！"]
)
def test_targeted_request_and_withdrawal(note: str) -> None:
    item: dict[str, Any] = {"name": "天文摄影", "state": "trial", "weight": 0.41}
    other = {"name": "摄影"}
    pref = {"interests": [item, other]}
    _protect_card_requests([note, note], pref, set())
    assert item["state"] == "active" and item["card_explicit"]
    assert item["weight"] == 0.41 and other == {"name": "摄影"}
    _protect_card_requests(["撤回长期偏好：天文摄影"], pref, set())
    assert "explicit_protected" not in item and "card_explicit" not in item


@pytest.mark.parametrize(
    "note",
    [
        "拍得不错",
        "这次多推天文摄影",
        "以后不要推荐天文摄影",
        "我不喜欢天文摄影",
        "他说以后多推荐天文摄影",
        "以后多推荐天文摄影吗？",
        "以后多推荐天文摄影，但别推教程",
    ],
)
def test_non_requests(note: str) -> None:
    item = {"name": "天文摄影"}
    _protect_card_requests([note], {"interests": [item]}, set())
    assert item == {"name": "天文摄影"}


def test_avoid_freeze_ambiguity_and_existing_dialogue() -> None:
    item: dict[str, Any] = {"name": "天文摄影"}
    notes = ["以后多推荐天文摄影"]
    _protect_card_requests(notes, {"interests": [item, dict(item)]}, set())
    _protect_card_requests(notes, {"interests": [item]}, {"天文摄影"})
    _protect_card_requests(notes, {"interests": [item], "disliked_topics": ["摄影"]}, set())
    assert len(item) == 1
    item.update(source="dialogue", explicit_protected=True)
    _protect_card_requests(notes + ["我不再喜欢天文摄影"], {"interests": [item]}, set())
    assert item["explicit_protected"] and "card_explicit" not in item


@pytest.mark.asyncio
async def test_card_request_persists_in_mixed_batch(tmp_path: Path) -> None:
    from datetime import datetime, timedelta
    from unittest.mock import AsyncMock

    from openbiliclaw.memory.manager import MemoryManager
    from openbiliclaw.soul.layer_updaters import _update_interest
    from openbiliclaw.soul.profile import OnionProfile
    from openbiliclaw.soul.topic_lifecycle import scan_lifecycle

    memory = MemoryManager(tmp_path)
    memory.initialize()
    analyzer = Mock()
    analyzer.analyze_events = AsyncMock(
        return_value={
            "interests": [
                {"name": name, "weight": 0.6, "category": "科学", "source": "feedback"}
                for name in ["天文摄影", "海洋科普"]
            ]
        }
    )
    await _update_interest(
        signals=[
            {
                "signal_type": "feedback",
                "id": str(i),
                "payload": {"feedback_type": "comment", "title": "test", "note": note},
            }
            for i, note in enumerate(["以后多推荐天文摄影", "这条海洋科普拍得不错"])
        ],
        profile=OnionProfile(),
        memory=memory,
        preference_analyzer=analyzer,
    )
    reloaded = MemoryManager(tmp_path)
    reloaded.initialize()
    rows = reloaded.get_layer("preference").data["interests"]
    items = {row["name"]: row for row in rows}
    events = analyzer.analyze_events.call_args.kwargs["events"]
    assert events[0]["metadata"]["feedback_note"] == "以后多推荐天文摄影"
    assert items["天文摄影"]["card_explicit"]
    assert not items["海洋科普"].get("card_explicit")
    later, _ = scan_lifecycle(rows, now=datetime.now() + timedelta(days=365))
    assert next(r for r in later if r["name"] == "天文摄影")["state"] == "active"

    # The next unrelated analysis used to strip the marker, then drop the row.
    real = PreferenceAnalyzer(registry=Mock())
    start = datetime.now()
    items["天文摄影"]["last_seen"] = start.isoformat()
    after_import = real.merge_preferences({"interests": rows}, {}, now=start, historical_init=True)
    after_year = real.merge_preferences(after_import, {}, now=start + timedelta(days=365))
    kept = next(r for r in after_year["interests"] if r["name"] == "天文摄影")
    assert kept["card_explicit"] and kept["weight"] == 0.6
    _protect_card_requests(["撤回长期偏好：天文摄影"], after_year, set())
    after_week = real.merge_preferences(after_year, {}, now=start + timedelta(days=372))
    normal = next(r for r in after_week["interests"] if r["name"] == "天文摄影")
    assert 0 < normal["weight"] < 0.6 and "card_explicit" not in normal


def test_card_flags_are_not_accepted_from_model() -> None:
    analyzer = PreferenceAnalyzer(registry=Mock())
    flag = {"name": "海洋科普", "card_explicit": True, "explicit_protected": True}
    rows = analyzer._normalize_preference({"interests": [flag]})["interests"]
    assert "card_explicit" not in rows[0] and "explicit_protected" not in rows[0]


def test_withdrawal_only_removes_card_protection_and_dislike_archives() -> None:
    from openbiliclaw.soul.topic_lifecycle import archive_topics

    item = {"name": "天文摄影（星轨）", "state": "trial"}
    pref = {"interests": [item]}
    _protect_card_requests(["以后多推荐天文摄影"], pref, set())
    assert item["card_explicit"]
    archived, _ = archive_topics([item], ["天文摄影（星轨）"])
    assert archived[0]["state"] == "archived" and "card_explicit" not in archived[0]
    item.update(source="对话洞察", explicit_protected=True, memory_layer="explicit")
    _protect_card_requests(["撤回长期偏好：天文摄影"], pref, {"天文摄影"})
    assert item["explicit_protected"] and item["memory_layer"] == "explicit"
    assert "card_explicit" not in item


def test_withdrawal_remains_possible_after_a_second_same_name_interest() -> None:
    first = {"name": "天文摄影（星轨）", "card_explicit": True}
    second = {"name": "天文摄影（器材）"}
    pref = {"interests": [first, second]}
    _protect_card_requests(["撤回长期偏好：天文摄影", "以后多推荐天文摄影"], pref, set())
    assert "card_explicit" not in first and "card_explicit" not in second
