"""Tests for tolerant JSON parsing helpers."""

import json

import pytest

from openbiliclaw.llm.json_utils import (
    extract_llm_json_groups,
    extract_llm_json_groups_with_stats,
    extract_llm_json_list,
    extract_llm_json_object,
    is_serialized_llm_payload,
    parse_llm_json_tolerant,
)


def test_atomic_object_requires_complete_unique_fields_and_one_answer() -> None:
    from openbiliclaw.llm.json_utils import parse_complete_llm_json_object

    value = {"verdict": "accept", "reason": '确认, "引号" 与 }', "extra": {"k": [1, 2]}}
    text = json.dumps(value, ensure_ascii=False)
    for cut in range(len(text)):
        assert parse_complete_llm_json_object(text[:cut]) is None
    assert parse_complete_llm_json_object(text) == value
    assert parse_complete_llm_json_object(f"```json\n{text}\n```") == value
    assert parse_complete_llm_json_object(text[:-1] + ",}") == value
    for invalid in [
        "[]",
        text + text,
        '[{"verdict":"accept"}]',
        "explanation " + text,
        '{"verdict":"reject","verdict":"accept"}',
        '{"verdict":"accept","extra":{"k":1,"k":2}}',
    ]:
        assert parse_complete_llm_json_object(invalid) is None


def test_recovered_group_stats_count_unusable_members_not_malformed_prose() -> None:
    result = extract_llm_json_groups_with_stats(
        '本次结果如下\n{"data":{"axes":[{"id":"a"},broken,{"id":"b"}],"keywords":[{"id":',
        group_keys=("axes", "keywords"),
        item_predicate=lambda row: isinstance(row.get("axes"), list),
    )
    assert result.payload == {"axes": [{"id": "a"}, {"id": "b"}]}
    assert result.salvaged and result.dropped_count == 2


def test_grouped_replies_choose_one_plan_and_never_splice_arrays() -> None:
    result = extract_llm_json_groups_with_stats(
        '参考 {"axes":["示例"]}\n最终结果 {"data":{"keywords":["实词"]}}',
        group_keys=("axes", "keywords"),
        item_predicate=lambda row: "axes" in row or "keywords" in row,
    )
    assert result.payload == {"keywords": ["实词"]}
    assert not result.salvaged and result.dropped_count == 0


def test_grouped_recovery_rejects_nested_answers_and_duplicate_member_fields() -> None:
    raw = (
        '{"metadata":{"notes":[{"observation":"示例"}]},'
        '"notes":[{"observation":"甲","observation":"乙"},'
        '{"observation":"合格"}],"other":["不相关"]'
    )
    result = extract_llm_json_groups(
        raw, group_keys=("notes",), item_predicate=lambda row: "notes" in row
    )
    assert result == {"notes": [{"observation": "合格"}]}


def test_grouped_replies_never_promote_a_single_record_from_an_array_in_prose() -> None:
    raw = '结果如下\n[{"observation":"甲"},{"observation":"乙"}]\n结束'
    result = extract_llm_json_groups(
        raw,
        group_keys=("notes",),
        root_list_key="notes",
        item_predicate=lambda row: "notes" in row or "observation" in row,
    )
    assert result == {"notes": [{"observation": "甲"}, {"observation": "乙"}]}
    assert (
        extract_llm_json_groups(
            '[{"a":["第一份"]},{"a":["第二份"]}]\n结束',
            group_keys=("a",),
            item_predicate=lambda row: "a" in row,
        )
        is None
    )


def test_serialized_copy_check_requires_a_complete_model_answer() -> None:
    assert is_serialized_llm_payload("  [{'expression':'一整批'}] ")
    assert is_serialized_llm_payload('```json\n{"items":[{"topic_label":"标签"}]}\n```')
    assert is_serialized_llm_payload('{"data":{"results":[{"reason":"评分理由"}]}}')
    assert is_serialized_llm_payload('{"result":{"expression":"文案","topic_label":"照片"}}')
    assert not is_serialized_llm_payload('[{"focus":"手动"}]')
    assert not is_serialized_llm_payload('{"expression":"x"} 是一个 JSON 例子')
    assert not is_serialized_llm_payload("[入门] 如何使用相机的对焦功能")


def test_parse_llm_json_tolerant_salvages_truncated_object() -> None:
    parsed = parse_llm_json_tolerant('{"topic":"系统论","items":["复杂性",')

    assert parsed == {"topic": "系统论", "items": ["复杂性"]}


def test_tolerant_long_prefix_keeps_all_finished_nested_fields() -> None:
    rows = [{"text": f'引号"、逗号, 和 ] {i}', "terms": ["a", "b"]} for i in range(180)]
    raw = json.dumps({"rows": rows}, ensure_ascii=False)
    for suffix in (" trailing text", ",", ', "more":"未完成'):
        result = parse_llm_json_tolerant((raw if suffix[0] == " " else raw[:-1]) + suffix)
        assert result == {"rows": rows}


def test_parse_llm_json_tolerant_rejects_scalar_root() -> None:
    assert parse_llm_json_tolerant('"just a string"') is None


def _has_score(item: dict[str, object]) -> bool:
    return "score" in item


def _has_hypothesis(item: dict[str, object]) -> bool:
    return "hypothesis" in item


def test_extract_llm_json_list_accepts_root_array() -> None:
    assert extract_llm_json_list('[{"score":0.8}]', item_predicate=_has_score) == [{"score": 0.8}]


def test_extract_llm_json_list_accepts_common_wrappers() -> None:
    for key in ("results", "items", "data", "output", "scores"):
        assert extract_llm_json_list(
            f'{{"{key}":[{{"score":0.8}}]}}',
            item_predicate=_has_score,
        ) == [{"score": 0.8}]


def test_extract_llm_json_list_preserves_positions_only_for_opted_in_batch_callers() -> None:
    raw = '{"results":[null,{"score":0.8},"skipped",{"score":0.2},[{"score":0.9}]]}'
    assert extract_llm_json_list(raw, item_predicate=_has_score) is None
    assert extract_llm_json_list("[false, null, 3]", preserve_invalid_slots=True) is None
    assert extract_llm_json_list(raw, item_predicate=_has_score, preserve_invalid_slots=True) == [
        {},
        {"score": 0.8},
        {},
        {"score": 0.2},
        {},
    ]
    assert (
        extract_llm_json_list(
            '[null,"bad"]', item_predicate=_has_score, preserve_invalid_slots=True
        )
        is None
    )


def test_extract_llm_json_list_accepts_caller_wrapper_aliases() -> None:
    assert extract_llm_json_list(
        '{"hypotheses":[{"hypothesis":"h","confidence":0.6}]}',
        wrapper_keys=("hypotheses",),
        item_predicate=_has_hypothesis,
    ) == [{"hypothesis": "h", "confidence": 0.6}]


@pytest.mark.parametrize("key", ["", "results", "my_results"])
def test_batch_isolates_balanced_syntax_errors_and_keeps_nested_delimiters(key: str) -> None:
    first = {"id": "0", "score": 0.6, "evidence": ['", {}]', 'a\\"b,c', ["x,y"]]}
    last = {"id": "3", "score": 0.75, "reason": "字面值 ,} 和 ,]"}
    raw = ",".join(
        (
            json.dumps(first),
            '{"id":"1","score":0.75,"reason":bad}',
            '{"id":"2","score":,"nested":[{},{}]}',
            json.dumps(last, ensure_ascii=False),
        )
    )
    wrapped = f'{{"{key}":[{raw}]}}' if key else f"[{raw}]"
    content = f" \n```json\n{wrapped}\n```\n"
    assert extract_llm_json_list(
        content,
        wrapper_keys=("my_results",),
        item_predicate=_has_score,
        preserve_invalid_slots=True,
    ) == [first, {}, {}, last]


@pytest.mark.parametrize(
    "tail",
    [
        '{"id":"1","score":0.92,"reason":"写到一半',
        '{"id":"1","score":0.9',
        '{"id":"1","score":0.9,"items":[{"score":0.99}]',
        '{"id":"1","score":0.9,"reason":"string, ] } , [{\\"score\\":0.95}',
    ],
)
def test_batch_never_completes_a_truncated_member_from_its_prefix(tail: str) -> None:
    first = '{"id":"0","score":0.6}'
    raw = '{"results":[' + first + "," + tail
    assert extract_llm_json_list(raw, preserve_invalid_slots=True, item_predicate=_has_score) == [
        json.loads(first),
        {},
    ]
    assert (
        extract_llm_json_list(
            "[" + tail, allow_singleton=True, preserve_invalid_slots=True, item_predicate=_has_score
        )
        is None
    )


def test_batch_accepts_complete_objects_with_unambiguous_trailing_commas() -> None:
    raw = '{"items":[{"score":0.6,"reason":"引号内,}", },{"score":0.9}, ]}'
    assert extract_llm_json_list(raw, preserve_invalid_slots=True, item_predicate=_has_score) == [
        {"score": 0.6, "reason": "引号内,}"},
        {"score": 0.9},
    ]
    assert extract_llm_json_list(
        '[{"score":0.6},{"score":0.8}', preserve_invalid_slots=True, item_predicate=_has_score
    ) == [{"score": 0.6}, {"score": 0.8}]


@pytest.mark.parametrize(("head", "tail"), [("[", "]"), ('{"results":[', "]}")])
def test_batch_keeps_exactly_finished_records_at_each_cut(head: str, tail: str) -> None:
    rows = [
        {"id": "0", "score": 0.98, "reason": '字面值",]'},
        {"id": "1", "score": 0.11, "extra": [{"nested": ["\\", "}"]}]},
        {"id": "2", "score": 0.63, "reason": "结尾"},
    ]
    text = head
    ends = []
    for row in rows:
        text += json.dumps(row)
        ends.append(len(text))
        text += ","
    text = text[:-1] + tail
    for cut in range(len(head), len(text) + 1):
        recovered = extract_llm_json_list(
            text[:cut], item_predicate=_has_score, preserve_invalid_slots=True, allow_singleton=True
        )
        assert [row for row in recovered or [] if row] == rows[: sum(end <= cut for end in ends)]


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("结果如下\n[", "]"),
        ('Answer: {"results":[', "]}"),
        ('答复\n```json\n{"data":{"scores":[', "]}}"),
    ],
)
def test_batch_after_prose_keeps_only_closed_rows_at_every_cut(head: str, tail: str) -> None:
    rows = [
        {"id": "2", "score": 0.82, "reason": '括号 },] 与引号 "'},
        {"id": "0", "score": 0.41, "examples": [{"id": "2", "score": 0.99}]},
        {"id": "1", "score": 0.17},
    ]
    text = head
    ends = []
    for row in rows:
        text += json.dumps(row, ensure_ascii=False)
        ends.append(len(text))
        text += ","
    text = text[:-1] + tail
    for cut in range(len(head), len(text) + 1):
        result = extract_llm_json_list(
            text[:cut],
            wrapper_keys=("scores",),
            item_predicate=_has_score,
            preserve_invalid_slots=True,
            allow_singleton=True,
        )
        assert [r for r in result or [] if r] == rows[: sum(end <= cut for end in ends)]


@pytest.mark.parametrize("tail", ["", "\n说明完毕。", "\n```"])
def test_prose_does_not_promote_nested_examples_to_batch_results(tail: str) -> None:
    nested = {"examples": [{"id": "2", "score": 0.99}]}
    for root in (nested, {**nested, "id": "0", "score": 0.25}):
        text = "结果如下\n" + json.dumps(root) + tail
        result = extract_llm_json_list(
            text,
            item_predicate=_has_score,
            preserve_invalid_slots=True,
            allow_singleton=True,
        )
        assert result == ([root] if "score" in root else None)


@pytest.mark.parametrize("scalar", ["false", "null", '"text"', "4.7"])
def test_batch_prose_handling_keeps_scalar_jsonl_positions(scalar: str) -> None:
    row = {"id": "1", "score": 0.5}
    for text, expected in (
        (scalar + "\n" + json.dumps(row), [{}, row]),
        (json.dumps(row) + "\n" + scalar, [row, {}]),
    ):
        assert (
            extract_llm_json_list(
                text, item_predicate=_has_score, preserve_invalid_slots=True, allow_singleton=True
            )
            == expected
        )


def test_extract_llm_json_list_accepts_singleton_when_enabled() -> None:
    assert extract_llm_json_list(
        '{\n  "score": 0.8\n}',
        allow_singleton=True,
        item_predicate=_has_score,
    ) == [{"score": 0.8}]


@pytest.mark.parametrize(
    "raw",
    [
        '{"id":"0","score":0',
        'Here is the result: {"id":"0","score":0.4,"reason":"cut',
        '{"id":"0","score":0.8,"extra":bogus}',
        '[{"id":"0","score":0.7,"score":0.2}]',
        '{"score":0.3,"score":0.6}',
    ],
)
def test_batch_rejects_incomplete_or_ambiguous_singletons(raw: str) -> None:
    assert (
        extract_llm_json_list(
            raw, allow_singleton=True, preserve_invalid_slots=True, item_predicate=_has_score
        )
        is None
    )


@pytest.mark.parametrize(
    "envelope",
    ["", '{"meta":"escaped \\",[","data":', '{"data":{"note":[1,2],"results":'],
)
def test_preserve_batch_slots_after_metadata_and_duplicate_fields(envelope: str) -> None:
    raw = envelope + '[{"id":"1","score":0.4},{"id":"2","id":"3","score":0.5},{"id":"3","score":0'
    assert extract_llm_json_list(
        raw, allow_singleton=True, preserve_invalid_slots=True, item_predicate=_has_score
    ) == [{"id": "1", "score": 0.4}, {}, {}]


@pytest.mark.parametrize(
    "text",
    [
        '{"id":"0","score":0.8,}',
        '{"response":{"result":[{"id":"0","score":0.8}]}}',
        '{ [{"id":"0","score":0.8}] }',
        '{ [{"id":"0","score":0.8}',
        'Answer:\n{"id":"0","score":0.8}',
        'Several examples: [{"title":"context"}]\n[{"id":"0","score":0.8}]',
        '{"other":"one"}\n{"results":[{"id":"0","score":0.8}]}',
    ],
)
def test_batch_still_recognizes_complete_alternate_answers(text: str) -> None:
    assert extract_llm_json_list(
        text, preserve_invalid_slots=True, allow_singleton=True, item_predicate=_has_score
    ) == [{"id": "0", "score": 0.8}]


@pytest.mark.parametrize("invalid", ['{"score":invalid}', "false", "null", '"text"', "4.7"])
def test_preserve_broken_jsonl_slots_in_batch_mode(invalid: str) -> None:
    raw = '{"score":0.2}\n' + invalid + '\n{"score":0.6}'
    assert extract_llm_json_list(
        raw, preserve_invalid_slots=True, allow_singleton=True, item_predicate=_has_score
    ) == [{"score": 0.2}, {}, {"score": 0.6}]


def test_extract_llm_json_list_accepts_markdown_fenced_json() -> None:
    assert extract_llm_json_list(
        '```json\n[{"score":0.8}]\n```',
        item_predicate=_has_score,
    ) == [{"score": 0.8}]


def test_extract_llm_json_list_accepts_jsonl_objects() -> None:
    assert extract_llm_json_list(
        '{"score":0.8}\n{"score":0.7}',
        item_predicate=_has_score,
    ) == [{"score": 0.8}, {"score": 0.7}]


def test_extract_llm_json_list_prefers_final_schema_valid_array_after_echo() -> None:
    content = """
    {"schema":{"items":[{"not_score":true}]}}
    ```json
    [{"score":0.9}]
    ```
    """

    assert extract_llm_json_list(content, item_predicate=_has_score) == [{"score": 0.9}]


def test_extract_llm_json_list_accepts_malformed_mimo_object_wrapped_array() -> None:
    content = """{
      [
        {"hypothesis":"h","evidence":["e"],"confidence":0.6}
      ]
    }"""

    assert extract_llm_json_list(content, item_predicate=_has_hypothesis) == [
        {"hypothesis": "h", "evidence": ["e"], "confidence": 0.6}
    ]


def test_extract_llm_json_list_rejects_arrays_without_predicate_match() -> None:
    assert extract_llm_json_list('[{"title":"echo"}]', item_predicate=_has_score) is None


def test_extract_llm_json_object_accepts_root_object() -> None:
    assert extract_llm_json_object(
        '{"expression":"x"}',
        item_predicate=lambda item: "expression" in item,
    ) == {"expression": "x"}


def test_extract_llm_json_object_accepts_wrapped_object() -> None:
    assert extract_llm_json_object(
        '{"result":{"delight_reason":"r"}}',
        item_predicate=lambda item: "delight_reason" in item,
    ) == {"delight_reason": "r"}


def test_extract_llm_json_object_prefers_final_predicate_match_after_echo() -> None:
    content = '{"schema":{"expression":"string"}}\n{"expression":"real"}'

    assert extract_llm_json_object(
        content,
        item_predicate=lambda item: item.get("expression") == "real",
    ) == {"expression": "real"}
