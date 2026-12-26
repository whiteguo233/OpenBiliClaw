"""Regression coverage for the offline, synthetic token benchmark."""

from __future__ import annotations

import json

import pytest
from scripts.benchmark_token_inputs import run_awareness_benchmark, run_benchmark, run_retry_stress


@pytest.mark.asyncio
async def test_awareness_benchmark_preserves_complete_inputs_and_exact_references() -> None:
    # The digest covers the system prompt and the six decoded sections from
    # the pre-compaction version. No fixture text is emitted by the recorder.
    expected = {
        6: (1, 1, "26ae82628a787a2d483fa1c5f96eec84ab58b28f5f3ed426e31b96b6e439a0c1"),
        100: (11, 11, "c10293b81919dd03db24ba23df9ed7fee1c95bb52de8542f9f52460db51f181f"),
        300: (34, 33, "9ae2a7d3b13eeca7f80fbdc87ba0840cb4c28acf5e7cc81457fd222ea310d6d1"),
    }
    report = await run_awareness_benchmark(count_tokens=len)
    for size, (negatives, retracted, digest) in expected.items():
        stats = report[f"awareness_{size}"]
        assert stats["semantic_sha256"] == digest
        assert stats["calls"] == 1 and stats["events"] == size
        assert stats["input_tokens"] == stats["input_chars"]
        assert stats["ordered_ids"] and stats["exact_citations"]
        assert (stats["negatives"], stats["retracted"]) == (negatives, retracted)
        assert (stats["interests"], stats["authors"], stats["dislikes"]) == (108, 503, 128)
    assert "示例作者" not in json.dumps(report, ensure_ascii=False)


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
