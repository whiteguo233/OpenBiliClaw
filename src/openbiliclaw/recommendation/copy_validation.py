"""Identify model artifacts and misplaced evidence in recommendation copy."""

from __future__ import annotations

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


def mismatched_copy_indices(
    items: list[dict[str, object]], expressions: dict[int, str]
) -> set[int]:
    """Flag strong quotes unique to one peer when no phrase matches the assigned card."""
    if len(items) < 2:
        return set()
    replies = {i: set(_grams(text)) for i, text in expressions.items()}
    wanted = {gram for grams in replies.values() for gram in grams}
    if len(wanted) < _MIN_FOREIGN_GRAMS:
        return set()

    # Retain only fragments present in the output, even for long source articles.
    matches = [
        wanted.intersection(
            gram for key in ("title", "description", "body_text") for gram in _grams(item.get(key))
        )
        for item in items
    ]
    counts = Counter(gram for match in matches for gram in match)
    exclusive = [{gram for gram in match if counts[gram] == 1} for match in matches]
    return {
        i
        for i, grams in replies.items()
        if grams.isdisjoint(matches[i])
        and any(len(grams & peer) >= _MIN_FOREIGN_GRAMS for peer in exclusive)
        # A guest's channel name can be the title of a different card.
        # Metadata can corroborate the assigned card, never disqualify a peer.
        and grams.isdisjoint(_grams(items[i].get("up_name")))
        and grams.isdisjoint(_grams(items[i].get("topic_group")))
    }
