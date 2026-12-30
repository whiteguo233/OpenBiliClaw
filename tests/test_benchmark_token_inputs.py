"""Regression coverage for the offline, synthetic token benchmark."""

from __future__ import annotations

import json
import sys

import pytest
from scripts import benchmark_token_inputs
from scripts.benchmark_token_inputs import (
    run_awareness_benchmark,
    run_benchmark,
    run_content_embedding_benchmark,
    run_insight_benchmark,
    run_platform_query_benchmark,
    run_retry_positions,
    run_retry_stress,
)

# Bytes from the same fixtures at 39fdb8482. Test each path independently
# so a smaller portrait cannot hide a regression in a much shorter request.
# These are offline payload comparisons, not provider token counts.
_ORIGINAL_INPUT_BYTES = {
    "portrait": 123_041,
    "chat": 13_461,
    "probe": 13_461,
    "search": 13_541,
    "explore": 13_055,
    "live_copy": 47_155,
    "pool_copy": 22_451,
    "partial_evaluation": 147_634,
}


@pytest.mark.asyncio
async def test_recommendation_workload_pairs_total_usage_with_ready_and_served_cards() -> None:
    report = await benchmark_token_inputs.run_recommendation_workload(count_tokens=len)
    assert set(report) == {"unchanged", "date_change", "late_dislikes", "combined"}
    for case, (evaluated, usable) in {
        "unchanged": (48, 48),
        "date_change": (36, 36),
        "late_dislikes": (48, 24),
        "combined": (36, 12),
    }.items():
        row = report[case]
        assert row["scored"] == row["aligned_scores"] == evaluated
        assert row["restored"] == 48 - evaluated
        assert row["written"] == row["usable"] == row["aligned_copy"] == usable
        assert row["home"] == row["reshuffle"] == 5
        assert row["repeats"] == row["blocked_shown"] == row["serve_calls"] == 0
        assert row["scripted_replies"] == row["calls"]
        assert row["measured_total_tokens"] == row["input_chars"] + row["scripted_output_chars"]
    assert (
        report["combined"]["measured_total_tokens"] < report["unchanged"]["measured_total_tokens"]
    )


@pytest.mark.asyncio
async def test_embedding_replay_counts_new_provider_requests_and_checks_card_evidence() -> None:
    report = await run_content_embedding_benchmark(count_tokens=len)
    assert set(report) == {"cold", "partial", "legacy"}
    # UTF-8 budgets on cecee14de, including the independent backlighting cue.
    for case, hits, calls, budget in [
        ("cold", 0, 6, 151),
        ("partial", 1, 5, 139),
        ("legacy", 3, 4, 121),
    ]:
        row = report[case]
        assert row["cards"] == 8
        assert row["initial_hits"] == hits
        assert row["calls"] == calls
        assert row["warmed"] == row["matching_vectors"] == row["final_hits"] == 7
        assert row["calls_after_discovery"] == row["read_only_calls"] == 0
        assert 0 < row["input_bytes"] <= budget
        assert row["input_tokens"] == row["input_chars"] > 0
        assert row["scripted_replies"] == row["scripted_output_tokens"] == 0
        assert row["measured_total_tokens"] == row["input_tokens"]
        assert "月食" not in json.dumps(row, ensure_ascii=False)


@pytest.mark.asyncio
async def test_platform_query_replay_measures_the_searches_issued_from_each_profile() -> None:
    report = await run_platform_query_benchmark(count_tokens=len)
    # UTF-8 byte counts for the same fixed inputs on 39fdb8482. This gate
    # works without the optional tokenizer used in the benchmark report.
    original_bytes = {
        "xhs": 9184,
        "x": 9100,
        "douyin": 9222,
        "youtube": 9740,
        "tiktok": 9709,
        "tiktok_tag": 9746,
    }
    cases = original_bytes.keys()
    assert set(report) == {f"{source}_{count}" for source in cases for count in (1, 4)}
    # Hash the decoded profile from 39fdb8482, independent of whitespace,
    # platform instructions and the requested count.
    assert {row["profile_sha256"] for row in report.values()} == {
        "797e721937523dc6f79191de1cf8e8872d12434360d986f9e7c3473099407c2a"
    }
    for source in cases:
        assert report[f"{source}_1"]["system_sha256"] == report[f"{source}_4"]["system_sha256"]
        for count in (1, 4):
            row = report[f"{source}_{count}"]
            assert row["calls"] == 1 and row["input_tokens"] == row["input_chars"] > 0
            assert row["input_bytes"] > row["input_chars"]
            assert row["input_bytes"] < original_bytes[source]
            assert row["interests"] == 60 and row["dislike_preserved"]
            assert row["requested"] == row["dispatched"] == count
            assert row["terms_preserved"]
    assert "古典音乐" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.asyncio
async def test_search_quality_replay_measures_the_issued_terms_and_conflicts() -> None:
    from scripts.benchmark_token_inputs import run_search_quality_benchmark

    report = await run_search_quality_benchmark(count_tokens=len)
    sources = ("xhs", "x", "douyin", "youtube", "tiktok", "tiktok_tag")
    # Counts describe terms actually sent to search, after caps and fallbacks.
    expected = {
        "specific": (3, 3, 0, 0),
        "ambiguous": (2, 1, 0, 0),
        "explore": (3, 1, 1, 0),
        "avoid": (3, 2, 1, 0),
        "limited": (3, 0, 1, 2),
        "fallback": (2, 2, 0, 0),
        "empty": (2, 2, 0, 0),
    }
    assert set(report) == {f"{source}_{case}" for source in sources for case in expected}
    for source in sources:
        for case, labels in expected.items():
            stats = report[f"{source}_{case}"]
            if case == "empty" and source in {"youtube", "tiktok", "tiktok_tag"}:
                labels = (0, 0, 0, 0)
            assert stats["calls"] == 1 and stats["input_tokens"] == stats["input_chars"] > 0
            assert stats["expected_order"]
            assert stats["duplicates"] == 0
            assert stats["first_conflict"] is False
            assert (
                stats["dispatched"],
                stats["named_interests"],
                stats["new_directions"],
                stats["conflicts"],
            ) == labels
    assert "鸟类迁徙" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.asyncio
async def test_insight_benchmark_preserves_every_decoded_field_and_verdict() -> None:
    # Digests from a39abebc5 cover the four decoded user blocks in each
    # profile view. The static system instruction is measured separately.
    expected = {
        "compact-v1_1": "ba0bf6034b3bcdf755e9493cdc32bbaf156dcd3370a30d2cf60afee549a97cd8",
        "compact-v1_40": "4ae115cb8a750517c29c29b74809894c0f966ed637d50882893eb3578d907ece",
        "compact-v1_150": "5c562dfe1d218f6c5ac011f71c0062eb938cbd45fc8080338a999c17eee9e5f5",
        "legacy_1": "2153617952317fb38299ca1d0f6574c3e6b2f435818712c498283afa050a9591",
        "legacy_40": "2638d66ce28afb4970a524310b545a0baa181d49e7e1e2cf2c5795edc2c71a9c",
        "legacy_150": "9e1c98c19629af1d146a810677bbf133a3ab7da5b2444f6180aba5f2711b35c2",
    }
    report = await run_insight_benchmark(count_tokens=len)
    assert {
        key.removeprefix("insight_"): row["data_sha256"] for key, row in report.items()
    } == expected
    assert len({row["system_sha256"] for row in report.values()}) == 1
    # Compare each view with its own three-window total at a39abebc5.
    for view, original_bytes in (("legacy", 197_160), ("compact-v1", 179_293)):
        rows = [row for key, row in report.items() if key.startswith(f"insight_{view}_")]
        assert len(rows) == 3
        assert sum(row["input_bytes"] for row in rows) < original_bytes
    for key, row in report.items():
        assert row["calls"] == 1 and row["input_tokens"] == row["input_chars"]
        assert row["notes"] == int(key.rsplit("_", 1)[1]) and row["last_note_preserved"]
        assert (row["hypotheses"], row["confirmed"], row["rejected"]) == (40, 10, 10)
    assert "暗房" not in json.dumps(report, ensure_ascii=False)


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
    original_bytes = {6: 50_969, 100: 96_497, 300: 193_883}
    for size, (negatives, retracted, digest) in expected.items():
        stats = report[f"awareness_{size}"]
        assert stats["semantic_sha256"] == digest
        assert stats["input_bytes"] < original_bytes[size]
        assert stats["calls"] == 1 and stats["events"] == size
        assert stats["input_tokens"] == stats["input_chars"]
        assert stats["ordered_ids"] and stats["exact_citations"]
        assert (stats["negatives"], stats["retracted"]) == (negatives, retracted)
        assert (stats["interests"], stats["authors"], stats["dislikes"]) == (108, 503, 128)
    assert "示例作者" not in json.dumps(report, ensure_ascii=False)


@pytest.mark.asyncio
async def test_benchmark_preserves_grounding_and_limits_replay_work() -> None:
    report = await run_benchmark()
    assert report.keys() == _ORIGINAL_INPUT_BYTES.keys()
    assert sum(stats["calls"] for stats in report.values()) <= 9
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
    for name, stats in report.items():
        assert stats["calls"] > 0
        assert stats["input_bytes"] < _ORIGINAL_INPUT_BYTES[name], name
        assert stats["input_bytes"] >= stats["input_chars"] > 0
        assert "input_tokens" not in stats
    rendered = json.dumps(report, ensure_ascii=False)
    assert "立交桥" not in rendered
    assert "理财荐股" not in rendered


@pytest.mark.asyncio
async def test_benchmark_supports_a_counter_without_a_tokenizer_dependency() -> None:
    # One marker per separate string catches accidental concatenation across calls.
    report = await run_benchmark(count_tokens=lambda s: len(s) + 1)
    for case, stats in report.items():
        assert stats["input_tokens"] == stats["input_chars"] + stats["calls"]
        replies = 0 if case in {"search", "explore"} else stats["calls"]
        assert stats["scripted_replies"] == replies
        assert stats["scripted_output_tokens"] == stats["scripted_output_chars"] + replies
    totals = benchmark_token_inputs.summarize_usage(report)
    assert totals["input_only_calls"] == 2
    assert totals["calls"] == totals["scripted_replies"] + 2
    assert totals["measured_total_tokens"] == sum(
        row["input_tokens"] + row["scripted_output_tokens"] for row in report.values()
    )


def test_offline_cli_keeps_workload_diagnostics_out_of_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = benchmark_token_inputs.run_platform_query_benchmark

    async def noisy_queries(*, count_tokens: object) -> object:
        print("query diagnostics")
        assert count_tokens is None
        return await original()

    monkeypatch.setattr(benchmark_token_inputs, "run_platform_query_benchmark", noisy_queries)
    monkeypatch.setattr(sys, "argv", ["benchmark_token_inputs", "--platform-queries"])
    benchmark_token_inputs.main()
    captured = capsys.readouterr()
    assert json.loads(captured.out)["totals"]["calls"] == 12
    assert "query diagnostics" in captured.err


def test_offline_cli_marks_unpaired_requests_and_omits_unmeasured_tokens(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["benchmark_token_inputs", "--platform-queries"])
    benchmark_token_inputs.main()
    result = json.loads(capsys.readouterr().out)
    totals = result["totals"]
    assert totals["calls"] == totals["scripted_replies"] == len(result["cases"]) == 12
    assert totals["input_only_calls"] == 0
    assert totals["scripted_output_bytes"] == sum(
        row["scripted_output_bytes"] for row in result["cases"].values()
    )
    assert totals["scripted_output_chars"] > 0
    assert "measured_total_tokens" not in totals
    assert "input_tokens" not in totals


@pytest.mark.asyncio
async def test_retry_stress_counts_failed_input_and_recovers_valid_siblings() -> None:
    report = await run_retry_stress(count_tokens=len)
    # 27 of the 179 items are deliberately unrecoverable. The input total
    # includes failed requests and retries, even for the all-invalid case.
    assert len(report) == 13
    assert sum(stats["correct_scores"] for stats in report.values()) == 152
    assert sum(stats["calls"] for stats in report.values()) <= 38
    assert sum(stats["input_bytes"] for stats in report.values()) < 2_659_577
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
    assert report["pair"]["scripted_output_tokens"] == 3 * len("unparseable")
    assert report["truncated_member"]["scripted_replies"] == 2
    assert report["healthy"]["scripted_output_bytes"] > report["healthy"]["scripted_output_chars"]
    for stats in report.values():
        assert stats["calls"] == len(stats["batch_sizes"]) <= 7
        assert stats["input_tokens"] == stats["input_chars"]
        assert stats["scripted_replies"] == stats["calls"]
        assert stats["scripted_output_tokens"] == stats["scripted_output_chars"] > 0
        assert (
            stats["measured_total_tokens"]
            == stats["input_tokens"] + stats["scripted_output_tokens"]
        )
        assert stats["invalid_accepted"] == 0


@pytest.mark.asyncio
async def test_retry_positions_keep_complete_siblings_across_both_reply_orders() -> None:
    report = await run_retry_positions()
    assert len(report) == 6 * 2 * 16
    for name, stats in report.items():
        fault, order, raw_position = name.rsplit("_", 2)
        assert order in {"reversed", "shuffled"}
        assert stats["correct_scores"] == 16 and stats["invalid_accepted"] == 0, name
        sizes = stats["batch_sizes"]
        assert sizes[0] == 16
        if fault in {"truncated", "keyed_cut"}:
            # Only rows preceding the damaged one were fully emitted.
            assert sum(sizes[1:]) == 16 - int(raw_position), name
        elif fault == "comma":
            assert sizes == [16], name
        else:
            assert sizes == [16, 1], name
