"""Canonical sparse candidate payloads for production and replay evaluator wires."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from openbiliclaw.llm.evaluation_wire import (
    EvaluationWireError,
    project_evaluation_source_metadata,
    validate_canonical_evaluation_envelope,
)
from openbiliclaw.llm.json_utils import (
    extract_llm_json_keyed_objects,
    extract_llm_json_list,
    finite_model_number,
)

if TYPE_CHECKING:
    from openbiliclaw.discovery.engine import DiscoveredContent

_OPTIONAL_STRING_FIELDS = (
    "body_text",
    "description",
    "published_at",
)
_OPTIONAL_POSITIVE_INTEGER_FIELDS = (
    "duration",
    "view_count",
    "like_count",
    "favorite_count",
    "collect_count",
    "comment_count",
    "share_count",
    "danmaku_count",
    "reply_count",
    "retweet_count",
    "bookmark_count",
    "rating_count",
    "source_rank",
)
_OPTIONAL_POSITIVE_NUMBER_FIELDS = ("rating_score",)
_OPTIONAL_LIST_FIELDS = ("tags", "related_interests")


class CanonicalEvaluationPayloadError(ValueError):
    """Raised when a sparse evaluator payload is not canonical."""


@dataclass(frozen=True)
class InputBudgetFailure:
    """Local deterministic refusal, never a model score or remote answer.

    The engine binds the effective profile/evaluator context before persistence.
    An unchanged context must not immediately retry the same oversized input.
    """

    context_fingerprint: str = ""

    @property
    def storage_reason(self) -> str:
        """Stable, non-sensitive cause and recovery identity."""
        return f"input_budget_exhausted:{self.context_fingerprint}"


@dataclass(frozen=True)
class InvalidEvaluationEvidence:
    """Received but invalid evidence, parked instead of paid reevaluation.

    This is not an input overflow or a low relevance score. A changed effective
    evaluation context permits one new attempt; unchanged restarts do not.
    """

    context_fingerprint: str = ""

    @property
    def storage_reason(self) -> str:
        """Safe cause and context identity; never include the remote payload."""
        return f"invalid_evaluation_evidence:{self.context_fingerprint}"


@dataclass(frozen=True)
class CanonicalEvaluationBatch:
    """One request-scoped canonical sparse evaluator batch.

    ``local_ids`` and ``local_id_to_index`` are deliberately request-local;
    neither exposes a global content identifier on the LLM wire.
    """

    defaults: dict[str, object]
    items: tuple[dict[str, object], ...]
    local_ids: tuple[str, ...]

    @property
    def local_id_to_index(self) -> dict[str, int]:
        """Return the local-ID to request-member index map."""

        return {local_id: index for index, local_id in enumerate(self.local_ids)}

    def as_payload(self) -> dict[str, object]:
        """Return the JSON-like canonical envelope consumed by transports."""

        return {
            "defaults": dict(self.defaults),
            "items": [_copy_item(item) for item in self.items],
        }


def _copy_item(item: Mapping[str, object]) -> dict[str, object]:
    return deepcopy(dict(item))


def _text(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _sanitize_wire_text(value: str) -> str:
    """Strip exactly the characters the evaluation wire validator rejects.

    One upstream-sourced control character (e.g. a NUL inside a Bilibili
    description) used to raise in ``_validate_text`` and fail the *whole*
    evaluation batch (#284). Source rows keep their raw text; only the LLM
    wire copy is cleaned here, so a dirty item can no longer kill its batch.
    The strip set mirrors the validator: C0 controls except ``\\t \\r \\n``,
    plus DEL. Lone surrogates are replaced so the result always encodes as
    valid UTF-8.
    """

    cleaned = "".join(
        character
        for character in value
        if character in {"\t", "\r", "\n"} or not (ord(character) < 0x20 or ord(character) == 0x7F)
    )
    try:
        cleaned.encode("utf-8")
    except UnicodeEncodeError:
        cleaned = cleaned.encode("utf-8", "replace").decode("utf-8")
    return cleaned


def _nonempty_list(value: object) -> list[object] | None:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        return None
    items = list(value)
    return items or None


def _is_positive_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_positive_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value > 0
    return isinstance(value, float) and math.isfinite(value) and value > 0


def _is_explore(item: Mapping[str, object]) -> bool:
    context = _text(item.get("source_context")).strip().lower()
    # "mixed" describes the queue, not the admission policy of each row.
    if not context or context == "mixed":
        context = _text(item.get("source_strategy")).strip().lower()
    return context == "explore"


def _homogeneous_default(values: Sequence[str]) -> str | None:
    if not values:
        return None
    first = values[0]
    return first if all(value == first for value in values[1:]) else None


def build_canonical_evaluation_batch(
    content_items: Sequence[Mapping[str, object]],
) -> CanonicalEvaluationBatch:
    """Build the sole canonical sparse representation for all transports."""

    source_items = [dict(item) for item in content_items]
    platforms = [_sanitize_wire_text(_text(item.get("source_platform"))) for item in source_items]
    content_types = [_sanitize_wire_text(_text(item.get("content_type"))) for item in source_items]
    default_platform = _homogeneous_default(platforms)
    default_content_type = _homogeneous_default(content_types)

    defaults: dict[str, object] = {"mode": "normal"}
    if default_platform is not None:
        defaults["source_platform"] = default_platform
    if default_content_type is not None:
        defaults["content_type"] = default_content_type

    canonical_items: list[dict[str, object]] = []
    local_ids: list[str] = []
    for index, source in enumerate(source_items):
        local_id = str(index)
        local_ids.append(local_id)
        item: dict[str, object] = {
            "id": local_id,
            "title": _sanitize_wire_text(_text(source.get("title"))),
            "author": _sanitize_wire_text(
                _text(source.get("author_name") or source.get("up_name"))
            ),
        }
        if default_platform is None:
            item["source_platform"] = platforms[index]
        if default_content_type is None:
            item["content_type"] = content_types[index]
        if _is_explore(source):
            item["mode"] = "explore"

        for field in _OPTIONAL_STRING_FIELDS:
            value = source.get(field)
            if isinstance(value, str) and (sanitized := _sanitize_wire_text(value)):
                item[field] = sanitized
        # Compare only the sanitized text the model will actually see.
        description = item.get("description")
        body = item.get("body_text")
        if isinstance(description, str) and (
            description == item["title"] or (isinstance(body, str) and body.startswith(description))
        ):
            del item["description"]
        if "published_at" not in item:
            label = source.get("published_label")
            if isinstance(label, str) and (sanitized := _sanitize_wire_text(label)):
                item["published_label"] = sanitized
        for field in _OPTIONAL_POSITIVE_INTEGER_FIELDS:
            value = source.get(field)
            if _is_positive_integer(value):
                item[field] = value
        for field in _OPTIONAL_POSITIVE_NUMBER_FIELDS:
            value = source.get(field)
            if _is_positive_number(value):
                item[field] = value
        for field in _OPTIONAL_LIST_FIELDS:
            value = _nonempty_list(source.get(field))
            if value is not None:
                entries = [
                    sanitized for entry in value if (sanitized := _sanitize_wire_text(_text(entry)))
                ]
                if entries:
                    item[field] = entries
        if _text(source.get("cover_image_ref")):
            item["cover_image_ref"] = f"cover:{local_id}"
        metadata = project_evaluation_source_metadata(
            platforms[index], source.get("source_metadata")
        )
        if metadata:
            item["source_metadata"] = metadata
        canonical_items.append(item)

    batch = CanonicalEvaluationBatch(
        defaults=defaults,
        items=tuple(canonical_items),
        local_ids=tuple(local_ids),
    )
    _validate_canonical_batch(batch)
    return batch


def render_sparse_evaluation_json(batch: CanonicalEvaluationBatch) -> str:
    """Render canonical sparse JSON deterministically without ASCII escaping."""

    _validate_canonical_batch(batch)
    return json.dumps(
        batch.as_payload(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def decode_sparse_evaluation_json(payload: str) -> CanonicalEvaluationBatch:
    """Decode and strictly validate a canonical sparse JSON payload."""

    try:
        decoded = json.loads(payload)
    except (TypeError, json.JSONDecodeError) as exc:
        raise CanonicalEvaluationPayloadError("sparse evaluator payload is not valid JSON") from exc
    if not isinstance(decoded, dict) or set(decoded) != {"defaults", "items"}:
        raise CanonicalEvaluationPayloadError(
            "sparse evaluator payload must contain only defaults and items"
        )
    defaults = decoded.get("defaults")
    raw_items = decoded.get("items")
    if not isinstance(defaults, dict) or not isinstance(raw_items, list):
        raise CanonicalEvaluationPayloadError(
            "defaults must be an object and items must be an array"
        )
    if not all(isinstance(item, dict) for item in raw_items):
        raise CanonicalEvaluationPayloadError("every sparse evaluator item must be an object")
    items = tuple(dict(item) for item in raw_items)
    local_ids: list[str] = []
    for item in items:
        raw_id = item.get("id")
        local_ids.append(raw_id if isinstance(raw_id, str) else "")
    batch = CanonicalEvaluationBatch(
        defaults=dict(defaults),
        items=items,
        local_ids=tuple(local_ids),
    )
    _validate_canonical_batch(batch)
    return batch


def _validate_canonical_batch(batch: CanonicalEvaluationBatch) -> None:
    expected_ids = tuple(str(index) for index in range(len(batch.items)))
    if batch.local_ids != expected_ids:
        raise CanonicalEvaluationPayloadError(
            "canonical local IDs must be sequential decimal strings"
        )
    try:
        validated = validate_canonical_evaluation_envelope(batch.as_payload())
    except EvaluationWireError as exc:
        raise CanonicalEvaluationPayloadError(str(exc)) from exc
    if validated != batch.as_payload():
        raise CanonicalEvaluationPayloadError("canonical envelope changed during validation")


def parse_batch_evaluation_payload(raw: str) -> list[dict[str, Any]] | None:
    """Decode scores for discovery and classification before matching request IDs."""
    wrappers = (
        "results",
        "items",
        "evaluations",
        "scores",
        "data",
        "result",
        "response",
        "payload",
    )
    payload = extract_llm_json_list(
        raw,
        wrapper_keys=wrappers,
        allow_singleton=True,
        item_predicate=lambda item: "score" in item,
        preserve_invalid_slots=True,
    )
    if payload is not None:
        return [dict(item) for item in payload]

    # JSON-object providers may use the candidate ID as the key. Do not
    # let a contradictory inner ID silently move a score to another card.
    result: list[dict[str, Any]] = []
    for key, value in extract_llm_json_keyed_objects(raw, wrapper_keys=wrappers).items():
        if "score" not in value or any(
            name in value and value[name] != key for name in ("id", "bvid", "content_id")
        ):
            continue
        item = dict(value, id=key, content_id=key)
        if key.startswith("BV"):
            item["bvid"] = key
        result.append(item)
    return result or None


def parse_evaluation_score(raw_value: object) -> float | None:
    """Accept only real, finite model scores in the evaluator's unit interval."""
    value = finite_model_number(raw_value)
    return value if value is not None and 0.0 <= value <= 1.0 else None


def resolve_content_results(
    payload: list[dict[str, Any]],
    batch: Sequence[DiscoveredContent],
    *,
    request_ids: Sequence[str] | None = None,
) -> dict[int, dict[str, Any]] | None:
    """Bind results to unique input rows, or return None for an entirely unkeyed reply.

    Platform-local IDs can collide. All supplied identifiers must agree on
    exactly one row. Request-local IDs, when used, share the same ownership
    check. Repeating that row via another alias is also a duplicate.
    """
    owners: dict[str, set[int]] = defaultdict(set)
    for index, content in enumerate(batch):
        for value in (content.bvid, content.content_id):
            if key := str(value or "").strip():
                owners[key].add(index)
    if request_ids is not None:
        if len(request_ids) != len(batch):
            raise ValueError("Expected one request ID per row")
        for index, key in enumerate(request_ids):
            if not key or key.strip() != key or key in owners:
                raise ValueError("Request IDs must be distinct from all other identifiers")
            owners[key].add(index)

    matched: dict[int, dict[str, Any]] = {}
    seen: set[int] = set()
    saw_identifier = False
    # Providers can shorten "bvid" or "content_id" to "id" in any task.
    # An explicit unknown key must not trigger a positional match.
    for item in payload:
        identifiers = (item.get("bvid"), item.get("content_id"), item.get("id"))
        if any(
            value is not None and (isinstance(value, bool) or not isinstance(value, str | int))
            for value in identifiers
        ):
            # A malformed explicit ID must not enable positional binding.
            saw_identifier = True
            continue
        keys = {str(value).strip() for value in identifiers if value is not None} - {""}
        if not keys:
            continue
        saw_identifier = True
        # Some score providers use the sole local index even on the legacy
        # wire. Keep that singleton convention out of copy retries and maps
        # carrying a separate site identifier.
        if (
            request_ids is None
            and len(payload) == len(batch) == 1
            and item.get("id") == "0"
            and all(value in (None, "") for value in identifiers[:2])
        ):
            return {0: item}
        candidates = set.intersection(*(owners.get(key, set()) for key in keys))
        if len(candidates) != 1:
            continue
        index = candidates.pop()
        if index in seen:
            matched.pop(index, None)
            continue
        seen.add(index)
        matched[index] = item

    return matched if saw_identifier else None


def resolve_local_evaluation_results(
    payload: Sequence[Mapping[str, Any]],
    expected_ids: Sequence[str],
    *,
    local_content_by_id: Mapping[str, DiscoveredContent] | None = None,
) -> list[dict[str, Any] | None]:
    """Resolve result members by strict request-local ID.

    Only a single answer for a single input may omit ``id``. Any additional
    identifiers must agree with the local key or its original content.
    The optional lookup stays local and never affects the prompt.
    """

    ids = tuple(expected_ids)
    if not all(isinstance(local_id, str) and local_id for local_id in ids):
        raise ValueError("expected local IDs must be non-empty strings")
    if len(set(ids)) != len(ids):
        raise ValueError("expected local IDs must be unique")

    expected = set(ids)
    matched: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    singleton = len(ids) == len(payload) == 1
    for item in payload:
        raw_id = item.get("id")
        if singleton and (raw_id is None or raw_id == ""):
            raw_id = ids[0]
        if not isinstance(raw_id, str) or raw_id not in expected:
            continue
        if raw_id in seen:
            matched.pop(raw_id, None)
            continue
        seen.add(raw_id)
        # Maps echo their local key in content_id. Also tolerate the actual
        # site ID, unless it names a different member of this same request.
        for field in ("bvid", "content_id"):
            value = item.get(field)
            if value in (None, "", raw_id):
                continue
            content = local_content_by_id.get(raw_id) if local_content_by_id else None
            if (
                content is None
                or isinstance(value, bool)
                or not isinstance(value, str | int)
                or str(value) in expected
                or str(value) not in (content.bvid, content.content_id)
            ):
                break
        else:
            matched[raw_id] = dict(item)

    return [matched.get(local_id) for local_id in ids]
