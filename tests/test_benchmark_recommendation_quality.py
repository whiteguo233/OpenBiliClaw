"""Exercise the three recommendation checks without models or a live account."""

import pytest
from scripts.benchmark_recommendation_quality import run_quality_benchmark


@pytest.mark.asyncio
async def test_quality_benchmark_compares_matching_dislikes_and_discovery() -> None:
    report = await run_quality_benchmark()
    # Rotate the four acquisition strategies without changing the labels.
    assert report.screens == 8
    assert report.top_slots == 24
    # Floors from the fixed bbeffb7d6 pool. Check each axis independently.
    assert report.home_matches >= 12
    assert report.reshuffle_matches >= 6
    assert report.matches == report.home_matches + report.reshuffle_matches
    assert report.reopened_matches == report.matches
    assert report.model_requests == 0
    assert report.order_errors == 0
    assert report.repeated_items == 0
    assert report.repeated_groups == 0
    assert report.feedback_pairs == 4
    assert report.similar_before >= report.feedback_pairs
    assert report.similar_after == 0
    assert 9 <= report.adjacent_hits <= report.matches
    assert report.screens_with_discovery >= 7
