import pytest

from openbiliclaw.soul.memory_rotation import evidence_months, promote_one, rotation_order


def test_revocation_and_repeated_evidence():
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


def test_only_reorder_eligible_inventory():
    assert promote_one([1, 2, 3, 4], ["", "B", "A", "A"], ["A", "B"]) == [3, 1, 2, 4]
    assert promote_one([1, 2], ["B", "C"], ["D"]) == [1, 2]
    with pytest.raises(ValueError):
        promote_one([1], [], [])
