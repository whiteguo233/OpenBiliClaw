from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from openbiliclaw.soul.layer_updaters import _preference_event, _protect_card_requests
from openbiliclaw.soul.preference_analyzer import PreferenceAnalyzer


def test_card_note_survives_compaction() -> None:
    payload = {"title": "other", "feedback_type": "comment", "note": "以后多推荐天文摄影"}
    event = _preference_event({"signal_type": "feedback"}, payload)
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
    assert item["state"] == "active" and item["explicit_protected"] and item["card_explicit"]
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
async def test_card_request_persists_in_mixed_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    assert items["天文摄影"]["card_explicit"]
    assert not items["海洋科普"].get("card_explicit")
    later, _ = scan_lifecycle(rows, now=datetime.now() + timedelta(days=365))
    assert next(r for r in later if r["name"] == "天文摄影")["state"] == "active"
