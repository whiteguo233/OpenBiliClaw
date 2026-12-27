"""Batch copy validation keeps normal paraphrases and shared evidence."""

from __future__ import annotations

import pytest

from openbiliclaw.recommendation.copy_validation import mismatched_copy_indices


@pytest.mark.parametrize(
    "evidence",
    [
        {"title": "旧车站的钟楼正在维修，只能站外参观"},
        {"description": "旧车站的钟楼正在维修，只能站外参观"},
        {"body_text": "旧车站的钟楼正在维修，只能站外参观"},
    ],
)
def test_foreign_details_need_a_single_distinct_source(evidence: dict[str, object]) -> None:
    item: dict[str, object] = {"title": "海岸观鸟"}
    quote = "旧车站的钟楼正在维修。只能站外参观。"
    assert mismatched_copy_indices([item, evidence], {0: quote}) == {0}
    assert not mismatched_copy_indices([item, evidence, evidence.copy()], {0: quote})
    assert not mismatched_copy_indices([item, evidence], {1: quote})
    assert not mismatched_copy_indices([item], {0: quote})


def test_short_coincidences_and_repeated_words_do_not_accumulate_across_cards() -> None:
    items: list[dict[str, object]] = [
        {"title": "周末练习"},
        {"title": "河边的旧小木屋"},
        {"title": "很好看的旧家具"},
        {"title": "周末散步" * 10},
    ]
    assert not mismatched_copy_indices(
        items, {0: "河边的旧小木屋里有很好看的旧家具", 1: "周末散步" * 10}
    )
    assert not mismatched_copy_indices(items, {2: "好看。"})


def test_topic_or_title_can_corroborate_a_story_with_related_details() -> None:
    items: list[dict[str, object]] = [
        {"title": "合奏片段", "topic_group": "试录音轨与混音经验"},
        {"body_text": "试录音轨与混音经验分享笔记"},
    ]
    assert not mismatched_copy_indices(items, {0: "试录音轨与混音经验分享笔记"})
    del items[0]["topic_group"]
    assert not mismatched_copy_indices(items, {0: "合奏片段，试录音轨与混音经验分享笔记"})
