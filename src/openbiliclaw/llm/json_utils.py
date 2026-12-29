"""Shared utilities for parsing LLM-generated structured JSON.

Centralizes three concerns that every analyzer used to re-implement:

1. A unified ``max_tokens`` budget for structured tasks — the provider default
   of 4096 routinely truncates Chinese JSON payloads mid-value. Bumping this
   to 16384 gives enough headroom for preference / profile / awareness /
   insight / layer-delta responses.
2. Markdown code-fence stripping.
3. Best-effort salvage of truncated JSON: walks brace/bracket depth with
   string-awareness, closes any still-open containers at the last safe
   boundary, and returns the largest recoverable prefix.

The salvage helpers used to live in ``soul/preference_analyzer.py`` as
underscored locals; callers now import them from here so the behavior is
consistent across analyzers and a single fix improves them all at once.
"""

from __future__ import annotations

import ast
import json
import logging
import math
from collections.abc import Callable
from typing import NamedTuple, TypeAlias

logger = logging.getLogger(__name__)

# Unified token budget for structured (JSON) LLM tasks. Gemini 3 Flash preview
# and Claude both support much larger outputs, and Chinese JSON payloads
# routinely exceed 4096 tokens. Using 16384 leaves plenty of headroom while
# staying well under provider ceilings.
DEFAULT_STRUCTURED_MAX_TOKENS = 16384

JSONPrimitive: TypeAlias = None | bool | int | float | str
JSONValue: TypeAlias = JSONPrimitive | dict[str, "JSONValue"] | list["JSONValue"]
JSONObject: TypeAlias = dict[str, JSONValue]
JSONArray: TypeAlias = list[JSONValue]
JSONContainer: TypeAlias = JSONObject | JSONArray
JSONDictPredicate: TypeAlias = Callable[[dict[str, JSONValue]], bool]

_DEFAULT_LIST_WRAPPER_KEYS = (
    "results",
    "items",
    "data",
    "output",
    "scores",
    "evaluations",
    "entries",
    "candidates",
    "delights",
    "observations",
    "insights",
    "hypotheses",
    "notes",
    "list",
    "array",
)
_DEFAULT_OBJECT_WRAPPER_KEYS = ("result", "item", "data", "output")
_LLM_PAYLOAD_MARKERS = ("expression", "topic_label", "reason", "topic_group")
# Preserve the legacy database guard's limit on Python literal parsing.
_LITERAL_PROBE_MAX_CHARS = 512


def strip_json_fences(text: str) -> str:
    """Remove Markdown ``` / ```json fences (case-insensitive) if present.

    Many LLMs wrap JSON output in a code block even when asked for pure JSON;
    this normalizes the common cases so downstream ``json.loads`` succeeds.
    """
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s[:4].lower() == "json":
            s = s[4:].lstrip()
    return s


def is_serialized_llm_payload(value: str) -> bool:
    """Recognize whole model answers accidentally stored as a single display field.

    Check the entire JSON value. Truncating it before parsing can turn a
    valid batch into an unrecognizable prefix. Do not salvage fragments here:
    a code example followed by an explanation is legitimate card copy.
    """
    probe = strip_json_fences(value)
    if not probe.startswith(("{", "[")):
        return False
    try:
        parsed = json.loads(probe)
    except (ValueError, RecursionError):
        if len(probe) > _LITERAL_PROBE_MAX_CHARS:
            return False
        try:
            parsed = ast.literal_eval(probe)
        except (ValueError, SyntaxError, TypeError, RecursionError, MemoryError):
            return False

    candidates = _iter_list_candidates(
        parsed,
        wrapper_keys=(*_DEFAULT_LIST_WRAPPER_KEYS, "expressions", "result", "item"),
        allow_singleton=True,
    )
    return any(
        isinstance(item, dict) and any(marker in item for marker in _LLM_PAYLOAD_MARKERS)
        for rows in candidates
        for item in (rows if isinstance(rows, list) else (rows,))
    )


def parse_llm_json_tolerant(text: str) -> JSONContainer | None:
    """Parse LLM JSON output tolerantly.

    Strategy:
        1. Strip Markdown fences.
        2. Try a regular ``json.loads``.
        3. On failure, attempt to salvage a truncated object or array by
           closing unbalanced brackets at the last safe boundary.

    Returns the parsed ``dict`` or ``list`` on success, or ``None`` if the
    response is unrecoverable. Callers that need to distinguish "object"
    from "array" should isinstance-check the result.
    """
    cleaned = strip_json_fences(text)
    try:
        return _coerce_json_container(json.loads(cleaned))
    except json.JSONDecodeError:
        return _salvage_json_root(cleaned)


def _salvage_json_root(cleaned: str) -> JSONContainer | None:
    stripped = cleaned.lstrip()
    if stripped.startswith("{"):
        return _salvage_container(cleaned, open_ch="{")
    if stripped.startswith("["):
        return _salvage_container(cleaned, open_ch="[")

    # Unknown root — try both
    return _salvage_container(cleaned, open_ch="{") or _salvage_container(cleaned, open_ch="[")


def _unique_batch_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Do not let last-key-wins silently relabel a score or a piece of copy."""
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("duplicate field in a batch response")
    return values


def _complete_batch_member(raw: str) -> object:
    """Decode a whole member. Never turn a prefix into a finished record."""
    raw = raw.strip()
    if raw.endswith("}"):
        # Some providers put one trailing comma before the object's final
        # brace. A literal comma inside a quoted value cannot match here.
        prefix = raw[:-1].rstrip()
        if prefix.endswith(","):
            raw = prefix[:-1] + "}"
    try:
        return json.loads(raw, object_pairs_hook=_unique_batch_fields)
    except (ValueError, RecursionError):
        return None


def parse_complete_llm_json_object(content: str) -> JSONObject | None:
    """Read one whole decision without guessing missing fields or choosing a duplicate.

    Accept a Markdown fence or a comma before the final brace, as for a
    complete batch row. Never pick one of multiple answers or repair a prefix.
    """
    parsed = _complete_batch_member(strip_json_fences(content))
    return parsed if isinstance(parsed, dict) else None


def _is_batch_prose(text: str) -> bool:
    # A scalar JSONL record still takes up one slot. Do not skip quoted
    # examples, a second answer or a previous record in search of a score.
    if any(char in text for char in '"{}[]'):
        return False
    for line in text.splitlines():
        stripped = line.strip().rstrip(",")
        if stripped == "null" or (stripped and _complete_batch_member(stripped) is not None):
            return False
    return True


def _batch_root(text: str) -> str:
    """Keep the first container intact, including when its last row is cut."""
    start = next((i for i, ch in enumerate(text) if ch in "[{"), None)
    if start is None or (start and not _is_batch_prose(text[:start])):
        return text
    root = text[start:]
    if root.endswith(("}", "]")):
        return root
    # A trailing explanation must not make a nested example look like
    # an answer. Only use raw_decode for the boundary. The batch parser
    # still checks the original bytes for duplicate fields and invalid rows.
    try:
        _, end = json.JSONDecoder().raw_decode(root)
    except (ValueError, RecursionError):
        return root
    return root[:end] if _is_batch_prose(root[end:]) else root


def _batch_parts(text: str) -> list[str] | None:
    """Split one array or object at unquoted top-level commas.

    Keep the raw last part even on truncation so an inner array or map can
    still supply closed siblings. Individual rows must decode on their own.
    """
    if not text.startswith(("[", "{")):
        return None
    closing = "]" if text[0] == "[" else "}"
    parts: list[str] = []
    start = 1
    closers: list[str] = []
    quoted = escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            closers.append("]" if char == "[" else "}")
        elif char == "," and not closers:
            parts.append(text[start:index].strip())
            start = index + 1
        elif char == closing and not closers:
            if text[index + 1 :].strip():
                # Multiple answers. Leave them for the snippet/JSONL path.
                return None
            if last := text[start:index].strip():
                parts.append(last)
            return parts
        elif char in "}]" and (not closers or closers.pop() != char):
            return [*parts, text[start : index + 1].strip()]
    if tail := text[start:].strip():
        parts.append(tail)
    return parts


def _batch_object_fields(text: str) -> dict[str, str]:
    """Read unambiguous keys without repairing the values they point to."""
    if not text.startswith("{"):
        return {}
    fields: dict[str, str] = {}
    seen: set[str] = set()
    decoder = json.JSONDecoder()
    for part in _batch_parts(text) or ():
        if not part.startswith('"'):
            continue
        try:
            key, end = decoder.raw_decode(part)
        except json.JSONDecodeError:
            continue
        key = key.strip()
        if not key or key in seen:
            fields.pop(key, None)
            continue
        seen.add(key)
        rest = part[end:].lstrip()
        if rest.startswith(":"):
            fields[key] = rest[1:].strip()
    return fields


def _recover_batch_members(
    text: str, wrapper_keys: tuple[str, ...], *, depth: int = 0
) -> list[object] | None:
    """Only a root array or a known array wrapper grants positional meaning."""
    if text.startswith("["):
        parts = _batch_parts(text)
        return [_complete_batch_member(part) for part in parts] if parts is not None else None
    if depth < 2:
        fields = _batch_object_fields(text)
        for key in wrapper_keys:
            if key in fields:
                rows = _recover_batch_members(fields[key], wrapper_keys, depth=depth + 1)
                if rows is not None:
                    return rows
    return None


class JSONGroupResult(NamedTuple):
    """One selected grouped response and syntax recovery counts, without raw output."""

    payload: JSONObject | None
    salvaged: bool = False
    dropped_count: int = 0


def _recover_group_array(raw: str) -> tuple[list[object] | None, int]:
    """Recover closed strings or objects. Only a literal [] means no results."""
    parts = _batch_parts(raw)
    if not parts:
        return ([] if _complete_batch_member(raw) == [] else None), 0
    valid: list[object] = []
    for part in parts:
        member = _complete_batch_member(part)
        if isinstance(member, str | dict):
            valid.append(member)
    return valid or None, len(parts) - len(valid)


def _recover_groups(
    raw: str, keys: tuple[str, ...], object_keys: tuple[str, ...], *, depth: int = 0
) -> tuple[dict[str, object] | None, int]:
    """Keep named lists and closed sibling objects in their original scope."""
    result: dict[str, object] = {}
    dropped = 0
    for key, value in _batch_object_fields(raw).items():
        if key in keys and value.startswith("["):
            members, missing = _recover_group_array(value)
            dropped += missing
            if members is not None:
                result[key] = members
        elif key in object_keys and value.startswith("{"):
            member = _complete_batch_member(value)
            if isinstance(member, dict):
                result[key] = member
        elif depth < 2 and key in _DEFAULT_OBJECT_WRAPPER_KEYS and value.startswith("{"):
            nested, missing = _recover_groups(value, keys, object_keys, depth=depth + 1)
            dropped += missing
            if nested:
                result[key] = nested
    return result or None, dropped


def extract_llm_json_groups(
    content: str,
    *,
    group_keys: tuple[str, ...],
    item_predicate: JSONDictPredicate,
    root_list_key: str | None = None,
    object_keys: tuple[str, ...] = (),
) -> JSONObject | None:
    """Extract one reply containing independent, non-positional named arrays.

    Prefer strict JSON. On syntax errors, recover only complete members of the
    specified arrays and whole sibling objects requested via ``object_keys``.
    Never close an unfinished citation, conflate two arrays of similar
    records or turn an opening bracket into an explicit decline.
    """
    return extract_llm_json_groups_with_stats(
        content,
        group_keys=group_keys,
        item_predicate=item_predicate,
        root_list_key=root_list_key,
        object_keys=object_keys,
    ).payload


def extract_llm_json_groups_with_stats(
    content: str,
    *,
    group_keys: tuple[str, ...],
    item_predicate: JSONDictPredicate,
    root_list_key: str | None = None,
    object_keys: tuple[str, ...] = (),
) -> JSONGroupResult:
    """Report discarded array members during recovery, before domain validation."""
    cleaned = strip_json_fences(content)
    # A short preamble must not hide an interrupted root. Do not skip a
    # leading array to look for a more convenient object somewhere inside.
    if not cleaned.startswith(("{", "[")):
        start = next((i for i, char in enumerate(cleaned) if char in "{["), len(cleaned))
        cleaned = cleaned[start:]

    def extract(raw: str) -> JSONGroupResult:
        value = _complete_batch_member(raw)
        dropped = 0
        damaged = value is None
        if damaged:
            if raw.startswith("[") and root_list_key is not None:
                value, dropped = _recover_group_array(raw)
            elif raw.startswith("{"):
                value, dropped = _recover_groups(raw, group_keys, object_keys)
        if isinstance(value, list) and root_list_key is not None:
            value = {root_list_key: value}
        payload = _coerce_candidate_object(
            value, wrapper_keys=_DEFAULT_OBJECT_WRAPPER_KEYS, item_predicate=item_predicate
        )
        return JSONGroupResult(payload, damaged and payload is not None, dropped)

    if cleaned.startswith(("{", "[")):
        result = extract(cleaned)
        if result.payload is not None or _batch_parts(cleaned) is not None:
            return result
    # Prose around an array does not turn its final entry into a standalone
    # answer. In particular a list of platform plans cannot be combined.
    if "[" in cleaned.partition("{")[0]:
        if root_list_key is None:
            return JSONGroupResult(None)
        snippets = _extract_json_array_snippets(cleaned)
    else:
        snippets = _extract_json_object_snippets(cleaned)
    for snippet in reversed(snippets):
        result = extract(snippet)
        if result.payload is not None:
            return result
    return JSONGroupResult(None)


def extract_llm_json_keyed_objects(
    content: str, *, wrapper_keys: tuple[str, ...] = ()
) -> dict[str, JSONObject]:
    """Read an ID-keyed batch, keeping only unique keys and complete object values."""
    cleaned = _batch_root(strip_json_fences(content))
    if cleaned.startswith("["):
        # A lone object inside an array is one row, never a map of rows.
        return {}
    fields = _batch_object_fields(cleaned)
    if not fields:
        snippets = _extract_json_object_snippets(cleaned)
        if len(snippets) == 1 and snippets[0] != cleaned:
            fields = _batch_object_fields(snippets[0])
    for _ in range(2):
        nested = next((fields[k] for k in wrapper_keys if k in fields), "")
        if not nested.startswith("{"):
            break
        fields = _batch_object_fields(nested)
    result: dict[str, JSONObject] = {}
    for key, raw in fields.items():
        if raw.startswith("{"):
            value = _coerce_json_value(_complete_batch_member(raw))
            if isinstance(value, dict):
                result[key] = value
    return result


def extract_llm_json_list(
    content: str,
    *,
    wrapper_keys: tuple[str, ...] = (),
    allow_singleton: bool = False,
    item_predicate: JSONDictPredicate | None = None,
    preserve_invalid_slots: bool = False,
) -> list[dict[str, JSONValue]] | None:
    """Extract a schema-valid JSON object list from messy LLM output.

    Batch callers validating individual results may keep non-object members
    as empty dicts. This preserves the original positions and cardinality
    without treating an invalid row as a score or as an entire lost batch.
    """
    keys = _merge_wrapper_keys(_DEFAULT_LIST_WRAPPER_KEYS, wrapper_keys)
    if preserve_invalid_slots:
        keys = _merge_wrapper_keys(keys, ("result", "response", "payload"))

    def coerce(value: object, *, singleton: bool = False) -> list[JSONObject] | None:
        return _coerce_candidate_list(
            value,
            wrapper_keys=keys,
            allow_singleton=singleton,
            item_predicate=item_predicate,
            preserve_invalid_slots=preserve_invalid_slots,
        )

    cleaned = strip_json_fences(content)
    try:
        decoded = json.loads(
            cleaned, object_pairs_hook=_unique_batch_fields if preserve_invalid_slots else None
        )
    except (ValueError, RecursionError):
        if preserve_invalid_slots:
            cleaned = _batch_root(cleaned)
            rows = _recover_batch_members(cleaned, keys)
            if rows is not None:
                return coerce(rows)
            # Closing an unfinished singleton can turn the first digit of
            # a score into a valid result. Only try complete snippets below.
            if cleaned.startswith("{") and _batch_parts(cleaned) is not None:
                inner = cleaned[1:].lstrip()
                if inner.startswith("["):  # MiMo's unnamed array wrapper.
                    inner = inner.rstrip()
                    if inner.endswith("}") and inner[:-1].rstrip().endswith("]"):
                        inner = inner[:-1].rstrip()
                    return coerce(_recover_batch_members(inner, keys))
                return coerce(_complete_batch_member(cleaned), singleton=allow_singleton)
            parsed = None
        else:
            parsed = _salvage_json_root(cleaned)
    else:
        if preserve_invalid_slots:
            # A valid root is authoritative. An arbitrary nested score
            # array inside a member's explanation is not a second answer.
            return coerce(decoded, singleton=allow_singleton)
        parsed = _coerce_json_container(decoded)
    direct = coerce(parsed)
    if direct is not None:
        return direct

    for snippet in reversed(_extract_json_array_snippets(content)):
        candidate = coerce(
            _recover_batch_members(snippet, keys)
            if preserve_invalid_slots
            else parse_llm_json_tolerant(snippet)
        )
        if candidate is not None:
            return candidate

    jsonl_candidate = _coerce_jsonl_objects(
        content, item_predicate=item_predicate, preserve_invalid_slots=preserve_invalid_slots
    )
    if jsonl_candidate is not None:
        return jsonl_candidate

    if allow_singleton:
        singleton = coerce(parsed, singleton=True)
        if singleton is not None:
            return singleton
        for snippet in reversed(_extract_json_object_snippets(content)):
            candidate = coerce(
                _complete_batch_member(snippet)
                if preserve_invalid_slots
                else parse_llm_json_tolerant(snippet),
                singleton=True,
            )
            if candidate is not None:
                return candidate
    return None


def extract_llm_json_object(
    content: str,
    *,
    wrapper_keys: tuple[str, ...] = (),
    item_predicate: JSONDictPredicate | None = None,
) -> dict[str, JSONValue] | None:
    """Extract a schema-valid JSON object from messy LLM output."""
    keys = _merge_wrapper_keys(_DEFAULT_OBJECT_WRAPPER_KEYS, wrapper_keys)
    parsed = parse_llm_json_tolerant(content)
    direct = _coerce_candidate_object(
        parsed,
        wrapper_keys=keys,
        item_predicate=item_predicate,
    )
    if direct is not None:
        return direct

    for snippet in reversed(_extract_json_object_snippets(content)):
        candidate = _coerce_candidate_object(
            parse_llm_json_tolerant(snippet),
            wrapper_keys=keys,
            item_predicate=item_predicate,
        )
        if candidate is not None:
            return candidate
    return None


def format_parse_failure(content: str, exc: Exception, *, label: str) -> str:
    """Format a compact diagnostic entry for a failed parse.

    Intentionally includes both the head and tail of the raw response: the
    tail is usually where a truncation manifests, while the head reveals
    whether the LLM obeyed the schema.
    """
    snippet = content.strip()
    head = snippet[:400]
    tail = snippet[-400:]
    return (
        f"{label} JSON parse failed at {exc}; "
        f"total_chars={len(snippet)} head={head!r} tail={tail!r}"
    )


def _salvage_container(text: str, *, open_ch: str) -> JSONContainer | None:
    """Best-effort recovery of a JSON object or array cut off mid-value.

    Walks ``text`` tracking brace/bracket depth and string state; records
    safe truncation points (matching top-level close or a comma at depth
    ≥1). Try the whole tail, then shorter prefixes until one parses. Do
    not build every repaired prefix up front for a long response.
    """
    start = text.find(open_ch)
    if start < 0:
        return None

    depth_stack: list[str] = []
    in_string = False
    escape = False
    safe_points: list[int] = []

    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch in "{[":
            depth_stack.append(ch)
            continue
        if ch in "}]":
            if not depth_stack:
                continue
            depth_stack.pop()
            if not depth_stack:
                safe_points.append(i + 1)
            continue
        if ch == "," and depth_stack:
            safe_points.append(i)

    tail_end = start + len(text[start:].rstrip().rstrip(","))
    if not safe_points or safe_points[-1] != tail_end:
        safe_points.append(tail_end)
    for safe_pos in reversed(safe_points):
        prefix = text[start:safe_pos].rstrip()
        if not prefix:
            continue
        closers = _remaining_closers(prefix)
        if closers is None:
            continue
        try:
            parsed = _coerce_json_container(json.loads(prefix + closers))
        except json.JSONDecodeError:
            continue
        if open_ch == "{" and isinstance(parsed, dict):
            return parsed
        if open_ch == "[" and isinstance(parsed, list):
            return parsed
    return None


def _coerce_json_container(value: object) -> JSONContainer | None:
    coerced = _coerce_json_value(value)
    if isinstance(coerced, (dict, list)):
        return coerced
    return None


def _coerce_json_value(value: object) -> JSONValue | None:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        coerced_dict: JSONObject = {}
        for key, item in value.items():
            if not isinstance(key, str):
                return None
            coerced_item = _coerce_json_value(item)
            if coerced_item is None and item is not None:
                return None
            coerced_dict[key] = coerced_item
        return coerced_dict
    if isinstance(value, list):
        coerced_list: JSONArray = []
        for item in value:
            coerced_item = _coerce_json_value(item)
            if coerced_item is None and item is not None:
                return None
            coerced_list.append(coerced_item)
        return coerced_list
    return None


def _merge_wrapper_keys(
    default_keys: tuple[str, ...],
    caller_keys: tuple[str, ...],
) -> tuple[str, ...]:
    merged: list[str] = []
    for key in (*caller_keys, *default_keys):
        if key and key not in merged:
            merged.append(key)
    return tuple(merged)


def _coerce_candidate_list(
    value: object,
    *,
    wrapper_keys: tuple[str, ...],
    allow_singleton: bool,
    item_predicate: JSONDictPredicate | None,
    preserve_invalid_slots: bool,
) -> list[dict[str, JSONValue]] | None:
    for candidate in _iter_list_candidates(
        value,
        wrapper_keys=wrapper_keys,
        allow_singleton=allow_singleton,
    ):
        coerced = _coerce_json_object_list(candidate, preserve_invalid_slots=preserve_invalid_slots)
        if coerced is None:
            continue
        if item_predicate is not None and not any(item_predicate(item) for item in coerced):
            continue
        return coerced
    return None


def _iter_list_candidates(
    value: object,
    *,
    wrapper_keys: tuple[str, ...],
    allow_singleton: bool,
) -> list[object]:
    candidates: list[object] = []
    if isinstance(value, list):
        candidates.append(value)
    if isinstance(value, dict):
        for key in wrapper_keys:
            if key in value:
                nested = value[key]
                candidates.append(nested)
                if isinstance(nested, dict):
                    for nested_key in wrapper_keys:
                        if nested_key in nested:
                            candidates.append(nested[nested_key])
        if allow_singleton:
            # A root object is one list item, not itself a list candidate.
            # Keeping the wrapper explicit also handles pretty-printed JSON:
            # the JSONL fallback only happened to rescue one-line singleton
            # objects, masking this contract bug until a real provider emitted
            # the same valid object across multiple lines.
            candidates.append([value])
    return candidates


def _coerce_json_object_list(
    value: object, *, preserve_invalid_slots: bool
) -> list[dict[str, JSONValue]] | None:
    if not isinstance(value, list) or not value:
        return None
    results: list[dict[str, JSONValue]] = []
    has_object = False
    for item in value:
        coerced_item = _coerce_json_value(item)
        if not isinstance(coerced_item, dict):
            if preserve_invalid_slots:
                results.append({})
                continue
            return None
        has_object = True
        results.append(coerced_item)
    return results if has_object else None


def _coerce_candidate_object(
    value: object,
    *,
    wrapper_keys: tuple[str, ...],
    item_predicate: JSONDictPredicate | None,
) -> dict[str, JSONValue] | None:
    for candidate in _iter_object_candidates(value, wrapper_keys=wrapper_keys):
        coerced = _coerce_json_value(candidate)
        if not isinstance(coerced, dict):
            continue
        if item_predicate is not None and not item_predicate(coerced):
            continue
        return coerced
    return None


def _iter_object_candidates(
    value: object,
    *,
    wrapper_keys: tuple[str, ...],
) -> list[object]:
    candidates: list[object] = []
    if isinstance(value, dict):
        candidates.append(value)
        for key in wrapper_keys:
            if key in value:
                nested = value[key]
                candidates.append(nested)
                if isinstance(nested, dict):
                    for nested_key in wrapper_keys:
                        if nested_key in nested:
                            candidates.append(nested[nested_key])
    return candidates


def _coerce_jsonl_objects(
    content: str,
    *,
    item_predicate: JSONDictPredicate | None,
    preserve_invalid_slots: bool,
) -> list[dict[str, JSONValue]] | None:
    rows: list[dict[str, JSONValue]] = []
    has_object = False
    for line in content.splitlines():
        stripped = line.strip().rstrip(",")
        if not stripped:
            continue
        if not stripped.startswith("{"):
            # In a JSONL batch a scalar is still one record. Ignore
            # surrounding prose and Markdown fences as before.
            if preserve_invalid_slots and (
                stripped == "null" or _complete_batch_member(stripped) is not None
            ):
                rows.append({})
            continue
        if preserve_invalid_slots:
            parsed = _complete_batch_member(stripped)
            if parsed is None:
                rows.append({})
                continue
        else:
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
        coerced = _coerce_json_value(parsed)
        if isinstance(coerced, dict):
            has_object = True
            rows.append(coerced)
    if not has_object:
        return None
    if item_predicate is not None and not any(item_predicate(item) for item in rows):
        return None
    return rows


def _extract_json_array_snippets(text: str) -> list[str]:
    return _extract_balanced_json_snippets(text, open_char="[", close_char="]")


def _extract_json_object_snippets(text: str) -> list[str]:
    return _extract_balanced_json_snippets(text, open_char="{", close_char="}")


def _extract_balanced_json_snippets(
    text: str,
    *,
    open_char: str,
    close_char: str,
) -> list[str]:
    snippets: list[str] = []
    start: int | None = None
    depth = 0
    in_string = False
    escape = False
    for index, char in enumerate(text):
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
            continue
        if char == open_char:
            if depth == 0:
                start = index
            depth += 1
            continue
        if char == close_char and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                snippets.append(text[start : index + 1])
                start = None
    return snippets


def _remaining_closers(partial: str) -> str | None:
    """Return the string of closing brackets needed to balance ``partial``.

    Returns ``None`` if the partial ends inside a string literal that cannot
    be safely closed (we refuse to guess where a string should terminate).
    """
    stack: list[str] = []
    in_string = False
    escape = False
    for ch in partial:
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
            continue
        if ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if not stack:
                return None
            stack.pop()
    if in_string:
        return None
    return "".join("}" if opener == "{" else "]" for opener in reversed(stack))


def finite_model_number(value: object) -> float | None:
    """Parse a numeric response field, excluding booleans, overflow and non-finite values."""
    if isinstance(value, bool) or not isinstance(value, str | int | float):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def model_text(value: object) -> str:
    """Read optional text without converting a container or a null into prose."""
    return value.strip() if isinstance(value, str) else ""


def model_text_items(value: object) -> list[str]:
    """Keep only nonempty text entries of a model-supplied list, in original order."""
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := model_text(item))]


def validated_text_field(
    value: object,
    *,
    field: str,
    content_key: str,
) -> str | None:
    """Return a stripped string, or ``None`` when the LLM sent a non-string.

    Structured-output responses occasionally nest a whole batch under a
    scalar field (``{"reason": [{...}, {...}]}``). An unconditional ``str()``
    turns that into its Python repr, which is non-empty and therefore passes
    naive truthiness checks — it then reaches users as recommendation copy.
    Callers must treat ``None`` as "field unusable" rather than persisting it.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        logger.warning(
            "Discarding non-string LLM field %s for %s (type=%s)",
            field,
            content_key,
            type(value).__name__,
        )
        return None
    return value.strip()
