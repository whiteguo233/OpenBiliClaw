"""Identify model artifacts and misplaced evidence in recommendation copy."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import TYPE_CHECKING, get_args

from openbiliclaw.llm.json_utils import is_serialized_llm_payload
from openbiliclaw.soul.tone import Density, Directness, Playfulness, Warmth

if TYPE_CHECKING:
    from collections.abc import Iterator

# 2026-12-28 copy replay, 7,545 calibration rows. Seven distinct 4-grams
# was the lowest threshold with no original flags in groups of 5 and one
# in groups of 30. Recheck when swapping models, languages or providers.
_GRAM_SIZE = 4
_MIN_FOREIGN_GRAMS = 7
# For shared text, 1/6 was the lowest tested share that added no original
# flags to either calibration split (7,545 cards, batches of 5 and 30).
# Recheck on model, language or prompt changes. See the 2026-12-28 replay.
_MIN_SHARED_CASE_SHARE = 1 / 6

_TONE_VALUES = {
    "信息密度": get_args(Density),
    "情绪温度": get_args(Warmth),
    "梗感强度": get_args(Playfulness),
    "直给程度": get_args(Directness),
}
_TONE_FIELD = re.compile(r"(" + "|".join(map(re.escape, _TONE_VALUES)) + r")\s*[:：]\s*([a-zA-Z]+)")


def is_model_copy_artifact(value: str) -> bool:
    """Detect a nested model answer or tone settings echoed into a card."""
    if is_serialized_llm_payload(value):
        return True
    # The 2026-12-28 local copy replay echoed two intact settings alongside
    # damaged ones. A single label can be legitimate prose about writing.
    # Recheck the distinct-field rule when changing the tone prompt or model.
    first = ""
    for match in _TONE_FIELD.finditer(value):
        key, setting = match.groups()
        if setting.lower() not in _TONE_VALUES[key]:
            continue
        if first and key != first:
            return True
        first = key
    return False


def _grams(value: object) -> Iterator[str]:
    if isinstance(value, str):
        text = re.sub(r"[\W_]+", "", value.casefold())
        for i in range(len(text) - _GRAM_SIZE + 1):
            yield text[i : i + _GRAM_SIZE]


def _misplaced_bylines(items: list[dict[str, object]], expressions: dict[int, str]) -> set[int]:
    """Catch an explicit peer byline, preserving quotes and collaborations."""
    names = [str(item.get("up_name") or "").strip().lstrip("@").casefold() for item in items]
    known = set(names)
    mismatched: set[int] = set()
    for index, expression in expressions.items():
        if not names[index]:
            continue
        opening = re.match(r"^@?([^:：\r\n]+)[:：]", expression.lstrip())
        if not opening:
            continue
        name = opening[1].strip().casefold()
        # Require a complete creator name with at least one full matching
        # fragment. Short names can double as everyday headings.
        if name not in known or name in names[index] or not next(_grams(name), None):
            continue
        if not any(
            name in str(items[index].get(field) or "").casefold()
            for field in ("title", "description", "body_text", "topic_group")
        ):
            mismatched.add(index)
    return mismatched


def mismatched_copy_indices(
    items: list[dict[str, object]], expressions: dict[int, str]
) -> set[int]:
    """Flag strong peer quotes with no independent support on the assigned card."""
    if len(items) < 2:
        return set()
    mismatched = _misplaced_bylines(items, expressions)
    replies = {i: set(_grams(text)) for i, text in expressions.items()}
    wanted = {gram for grams in replies.values() for gram in grams}
    if len(wanted) < _MIN_FOREIGN_GRAMS:
        return mismatched

    # Retain only fragments present in the output, even for long source articles.
    matches = [
        wanted.intersection(
            gram for key in ("title", "description", "body_text") for gram in _grams(item.get(key))
        )
        for item in items
    ]
    counts = Counter(gram for match in matches for gram in match)
    exclusive = [{gram for gram in match if counts[gram] == 1} for match in matches]
    for i, grams in replies.items():
        if len(grams) < _MIN_FOREIGN_GRAMS or not grams.isdisjoint(exclusive[i]):
            continue
        # A guest's channel name can be the title of a different card.
        # Metadata can corroborate the assigned card, never disqualify a peer.
        if not grams.isdisjoint(_grams(items[i].get("up_name"))) or not grams.isdisjoint(
            _grams(items[i].get("topic_group"))
        ):
            continue
        # A series name is weak support when the same peer accounts for
        # every shared phrase and a substantial part of the remaining copy.
        shared = grams & matches[i]
        minimum = _MIN_FOREIGN_GRAMS
        if shared:
            minimum = max(minimum, math.ceil(len(grams) * _MIN_SHARED_CASE_SHARE))
        if any(
            shared <= matches[j] and len(grams & peer) >= minimum
            for j, peer in enumerate(exclusive)
        ):
            mismatched.add(i)
    return mismatched
