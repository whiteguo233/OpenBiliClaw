"""Check whether copy assigned to one card quotes a different card in its batch."""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

# 2026-12-28 copy replay, 7,545 calibration rows. Seven distinct 4-grams
# was the lowest threshold with no original flags in groups of 5 and one
# in groups of 30. Recheck when swapping models, languages or providers.
_GRAM_SIZE = 4
_MIN_FOREIGN_GRAMS = 7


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
