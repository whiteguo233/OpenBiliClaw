from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from openbiliclaw.soul.memory_rotation import evidence_months, promote_one, rotation_order

if TYPE_CHECKING:
    from pathlib import Path


def test_revocation_and_repeated_evidence() -> None:
    dates = evidence_months(
        ["A", "B", "C"],
        [
            ("A", "2025-02-01"),
            ("A", "2025-02-10"),
            ("B", "2025-01"),
            ("D", "2024-01"),
            ("C", "2024-13"),
        ],
        ["B"],
    )
    assert dates == {"A": {"2025-02"}, "C": set()}
    assert rotation_order(dates, [("A", 1), ("B", 3)]) == ["C", "A"]
    assert rotation_order(dates, [("A", 30)]) == ["A", "C"]


def test_only_reorder_eligible_inventory() -> None:
    assert promote_one([1, 2, 3, 4], ["", "B", "A", "A"], ["A", "B"]) == [3, 1, 2, 4]
    assert promote_one([1, 2], ["B", "C"], ["D"]) == [1, 2]
    with pytest.raises(ValueError):
        promote_one([1], [], [])


def test_only_active_ids_are_authorized_and_unknown_history_is_not_confirmation() -> None:
    months = evidence_months(["A", "A", "", "B"], [("B", "2024-01"), ("C", "2024-01")])
    assert months == {"A": set(), "B": {"2024-01"}}
    assert rotation_order(months, [("A", None)], complete_history=True) == ["B"]
    assert rotation_order(months, [("B", 60)]) == ["B", "A"]
    assert rotation_order(months, [("B", 60)], complete_history=True) == ["A", "B"]


def test_only_calendar_dates_and_whole_months_count() -> None:
    dates = [
        "2024-02-29",
        "2024-03",
        "2025-01-31T23:59:59-08:00",
        "2025-02-01 08:15:22",
        "2025-03-01T25:14:00",
        "2025-02-29",
        "2025-04wrong",
        "0000-10",
        "2024-W10-1",
        "20250403",
        "",
    ]
    assert evidence_months(["A"], (("A", d) for d in dates)) == {
        "A": {"2024-02", "2024-03", "2025-01", "2025-02"}
    }


def test_reapproval_never_reactivates_old_or_ambiguous_evidence() -> None:
    dates = ["2024-01", "2025-03", "2025-03-10", "2025-04-01"]
    assert evidence_months(
        ["A", "B"],
        [(key, d) for key in ["A", "B"] for d in dates] + [("A", "2025-03-11")],
        revoked_at={"A": "2025-03-10", "B": "2025-03-10"},
    ) == {"A": {"2025-03", "2025-04"}, "B": {"2025-04"}}
    with pytest.raises(ValueError):
        evidence_months(["A"], [("A", "2024-01")], revoked_at={"A": "2025-02-31"})


def test_age_is_not_clipped_and_latest_coverage_wins() -> None:
    months = {"A": {"2025-01", "2025-02"}, "B": set(), "C": set(), "D": set()}
    recent = [("A", 45), ("B", 46), ("C", 90), ("C", 1), ("D", 45)]
    assert rotation_order(months, recent) == ["A", "B", "D", "C"]
    assert rotation_order(months, recent, complete_history=True) == ["B", "A", "D", "C"]
    assert rotation_order(months, reversed(recent), complete_history=True) == ["B", "A", "D", "C"]


def test_unknown_and_cooling_topics_do_not_take_the_turn() -> None:
    months = evidence_months(["unknown", "cooling", "recent", "never", "future"], [])
    assert rotation_order(
        months,
        [("unknown", None), ("recent", 70), ("future", -1)],
        unavailable={"cooling"},
        complete_history=True,
    ) == ["never", "recent"]


def test_every_available_topic_gets_a_turn_even_with_more_than_30_topics() -> None:
    keys = [f"topic-{i:02}" for i in range(48)]
    months = evidence_months(keys, [(k, "2024-11") for k in keys[:32]])
    last_covered: dict[str, int] = {}
    picks: list[str] = []
    for day in range(len(keys) * 3):
        recent = [(k, day - last) for k, last in last_covered.items()]
        choice = rotation_order(months, recent, complete_history=True)[0]
        picks.append(choice)
        last_covered[choice] = day

    assert set(picks[: len(keys)]) == set(keys)
    assert picks == picks[: len(keys)] * 3


def test_window_compatibility_and_coverage_with_complete_history() -> None:
    months = {f"topic-{i:03}": {"2025-09"} for i in range(100)}

    def coverage(*, complete: bool) -> int:
        last: dict[str, int] = {}
        for day in range(120):
            recent = [(k, day - stamp) for k, stamp in last.items()]
            choice = rotation_order(months, recent, complete_history=complete)[0]
            last[choice] = day
        return len(last)

    assert coverage(complete=False) == 30
    assert coverage(complete=True) == 100


def test_fixed_prefix_already_covers_its_topics() -> None:
    items = [1, 2, 3, 4, 5]
    keys = ["A", "B", "C", "A", "D"]
    order = ["absent", "A", "D", "B"]
    assert promote_one(items, keys, order, fixed_prefix=2) == [1, 2, 5, 3, 4]
    assert promote_one(items, keys, order, fixed_prefix=5) == items
    assert items == [1, 2, 3, 4, 5]
    with pytest.raises(ValueError):
        promote_one(items, keys, order, fixed_prefix=-1)


@pytest.mark.parametrize("release", ["0.3.0", "0.3.182", "0.3.241"])
def test_legacy_profile_is_read_only_and_does_not_grant_rotation(
    tmp_path: Path, release: str
) -> None:
    """Reduced fixtures from the tagged writers, so CI needs no historical checkout."""
    from openbiliclaw.memory.manager import MemoryManager
    from openbiliclaw.soul.profile import (
        OnionProfile,
        preference_layer_from_dict,
        preference_layer_to_dict,
    )

    stamp = "2025-09-30T23:15:16-08:00"
    fields: dict[str, object] = {
        "weight": 0.82,
        "first_seen": "",
        "last_seen": stamp,
        "source": "" if release == "0.3.0" else "probe_confirmed",
    }
    if release == "0.3.241":
        fields.update(state="archived", evidence_count=4, last_evidence_at=stamp)
    domain = {"domain": "航海", "specifics": [], **fields}
    tag = {"name": "航海", "category": "航海", **fields}
    runtime: dict[str, object] = {"recent_pool_topics": ["航海"]}
    if release != "0.3.0":
        runtime["probe_feedback_history"] = [
            {"domain": "航海", "response": "confirm", "created_at": stamp},
        ]

    folder = tmp_path / "memory"
    folder.mkdir()
    for filename, payload in (
        ("soul.json", {"version": 2, "interest": {"likes": [domain]}}),
        ("preference.json", {"interests": [tag]}),
        ("discovery_runtime.json", runtime),
    ):
        (folder / filename).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    before = {path: path.read_bytes() for path in folder.glob("*.json")}

    memory = MemoryManager(tmp_path)
    profile = OnionProfile.from_dict(memory.get_layer("soul").data)
    prefs = preference_layer_from_dict(memory.get_layer("preference").data)
    topic = profile.interest.likes[0]
    assert topic.state == prefs.interests[0].state == fields.get("state", "active")
    assert preference_layer_to_dict(prefs)["interests"] == [tag]
    interest = profile.to_dict()["interest"]
    assert isinstance(interest, dict) and interest["likes"] == [domain]

    # Historical confirmations alone cannot authorize a new rotation.
    history = memory.load_discovery_runtime_state()["probe_feedback_history"]
    assert isinstance(history, list) and history == runtime.get("probe_feedback_history", [])
    references = [(row["domain"], row["created_at"]) for row in history]
    months = evidence_months(active=[], references=references)
    assert months == {}
    assert rotation_order(months, recent=[], complete_history=True) == []
    if release == "0.3.182":
        # Only a separate, current approval admits the historical evidence.
        assert evidence_months([topic.domain], references) == {"航海": {"2025-09"}}
    assert {path: path.read_bytes() for path in folder.glob("*.json")} == before
    assert not (tmp_path / "openbiliclaw.db").exists()
