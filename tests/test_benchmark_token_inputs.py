"""Regression coverage for the offline, synthetic token benchmark."""

from __future__ import annotations

import json

import pytest
from scripts.benchmark_token_inputs import run_benchmark, run_retry_stress


@pytest.mark.asyncio
async def test_benchmark_preserves_grounding_and_limits_replay_work() -> None:
    report = await run_benchmark()
    assert report["portrait"]["recent_notes"] == 30
    assert report["portrait"]["latest_preserved"]
    assert report["portrait"]["confirmed_preserved"] == 24
    assert not report["portrait"]["rejected_in_prompt"]
    assert report["search"]["dislike_preserved"]
    assert report["explore"]["dislike_preserved"]
    assert report["probe"]["settlement_targets"] == 0
    assert report["chat"]["settlement_targets"] == 96
    assert report["probe"]["input_bytes"] < report["chat"]["input_bytes"]
    assert report["partial_evaluation"]["batch_sizes"] == [16, 1]
    assert report["partial_evaluation"]["correct_scores"] == 16
    assert report["live_copy"]["calls"] == 1
    assert report["live_copy"]["correct_cards"] == 5
    assert report["pool_copy"]["correct_cards"] == 5
    assert report["pool_copy"]["body_repeats"] == 0
    assert report["pool_copy"]["wrong_platforms"] == 0
    for stats in report.values():
        assert stats["calls"] > 0
        assert stats["input_bytes"] >= stats["input_chars"] > 0
        assert "input_tokens" not in stats
    rendered = json.dumps(report, ensure_ascii=False)
    assert "立交桥" not in rendered
    assert "理财荐股" not in rendered


@pytest.mark.asyncio
async def test_benchmark_supports_a_counter_without_a_tokenizer_dependency() -> None:
    report = await run_benchmark(count_tokens=len)
    for stats in report.values():
        assert stats["input_tokens"] == stats["input_chars"]


@pytest.mark.asyncio
async def test_retry_stress_counts_failed_input_and_recovers_valid_siblings() -> None:
    report = await run_retry_stress(count_tokens=len)
    assert report["healthy"]["correct_scores"] == 16
    assert report["healthy"]["batch_sizes"] == [16]
    assert report["singleton"]["batch_sizes"] == [1]
    assert report["pair"]["batch_sizes"] == [2, 1, 1]
    assert report["first_half_invalid"]["correct_scores"] == 8
    assert report["capacity_four"]["correct_scores"] == 16
    for name in (
        "syntax_error",
        "truncated_member",
        "duplicate_score",
        "keyed_cut",
        "keyed_syntax",
    ):
        assert report[name]["correct_scores"] == 16
        assert report[name]["batch_sizes"] == [16, 1]
    for name in ("trailing_comma", "wrapped_map"):
        assert report[name]["correct_scores"] == 16
        assert report[name]["batch_sizes"] == [16]
    assert report["all_invalid"]["correct_scores"] == 0
    assert report["all_invalid"]["input_tokens"] > report["healthy"]["input_tokens"]
    for stats in report.values():
        assert stats["calls"] == len(stats["batch_sizes"]) <= 7
        assert stats["input_tokens"] == stats["input_chars"]
        assert stats["invalid_accepted"] == 0
