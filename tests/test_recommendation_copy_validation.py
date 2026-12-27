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


def test_repeated_series_prefix_cannot_validate_another_episodes_details() -> None:
    items: list[dict[str, object]] = [
        {"title": "阳台观测笔记｜如何搭建简易赤道仪"},
        {"title": "阳台观测笔记｜用三十张短曝光照片叠出月球环形山"},
    ]
    swapped = {
        0: "阳台观测笔记，用三十张短曝光照片叠出月球环形山。",
        1: "阳台观测笔记，如何搭建简易赤道仪？",
    }
    assert mismatched_copy_indices(items, swapped) == {0, 1}
    assert not mismatched_copy_indices(items, {0: swapped[1], 1: swapped[0]})


def test_shared_topic_keeps_a_brief_reference_in_longer_copy() -> None:
    items: list[dict[str, object]] = [
        {"title": "城市散步｜另一条路"},
        {"title": "城市散步｜黄昏穿过旧车站"},
    ]
    quote = "城市散步，黄昏穿过旧车站。"
    assert mismatched_copy_indices(items, {0: quote}) == {0}
    aside = (
        "看过上回的城市散步，黄昏穿过旧车站。"
        "这次跟着作者从南边的河堤出发，拐进一间沿河开的木器作坊，"
        "看老师傅在窗前一笔笔画好图样，再把一块小木料慢慢雕成一只鸟。"
    )
    assert not mismatched_copy_indices(items, {0: aside})


def test_overlapping_phrases_on_separate_peers_do_not_prove_a_mismatch() -> None:
    items: list[dict[str, object]] = [
        {"title": "沿海散步", "description": "港口夜景"},
        {"title": "沿海散步", "description": "海边的红色灯塔和旧防波堤"},
        {"title": "港口夜景"},
    ]
    copy = "沿海散步，看看港口夜景，还有海边的红色灯塔和旧防波堤。"
    assert not mismatched_copy_indices(items, {0: copy})
