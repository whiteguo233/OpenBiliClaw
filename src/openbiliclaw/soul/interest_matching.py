"""Pure phrase and embedding matching for content scoring and recommendation copy."""

from __future__ import annotations

import math
import operator
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from openbiliclaw.soul.profile_views import ContentInterest


# Inherited from discovery recall. Keep when sharing the 2026-12-28
# calibration with live copy, recheck for new providers or models.
INTEREST_MIN_SIMILARITY = 0.45
# On the 2026-12-28 calibration split, applying the gate before top-k,
# 0.05 vs zero gave 4 vs 3 implicit hits out of 24 and tied on sibling
# hits (55/107). Recheck when changing embedding providers or models.
INTEREST_WEIGHT_BONUS = 0.05


@dataclass(frozen=True)
class InterestLabel:
    """One distinct label and its typical similarity to this profile's interests."""

    name: str
    weight: float
    unit: tuple[float, ...]
    background: float
    ambiguous: bool


def unit_embedding(vector: list[float]) -> tuple[float, ...]:
    """Normalize a usable vector, returning an empty tuple for missing evidence."""
    norm = math.hypot(*vector)
    if not norm or not math.isfinite(norm):
        return ()
    return tuple(value / norm for value in vector)


def prepare_interest_labels(
    interests: list[ContentInterest], units: list[tuple[float, ...]]
) -> list[InterestLabel]:
    """Prepare a same-dimension set, retaining text-only labels for direct matches."""
    counts = Counter(unit for unit in units if unit)
    # Dotting a unit vector with this mean equals its mean cosine against
    # all distinct directions. A model collapsing many short labels to
    # one direction must not give that direction extra weight.
    center = tuple(sum(column) / len(counts) for column in zip(*counts, strict=True))
    # A label's cosine with itself is always 1. Replace that single vote
    # with the existing recall floor. For a lone direction use that floor
    # exactly: even a unit vector can have a self-dot slightly above 1.
    self_bias = (1.0 - INTEREST_MIN_SIMILARITY) / len(counts) if counts else 0.0
    return [
        InterestLabel(
            name=interest["name"],
            weight=interest["weight"],
            unit=unit,
            background=(
                INTEREST_MIN_SIMILARITY
                if not unit or len(counts) <= 1
                else sum(map(operator.mul, unit, center)) - self_bias
            ),
            ambiguous=counts[unit] > 1,
        )
        for interest, unit in zip(interests, units, strict=True)
    ]


def interest_mentions(names: Sequence[str], fields: tuple[str, ...]) -> set[str]:
    """Find non-overlapping interest phrases, preferring the most specific match."""
    texts = tuple((field or "").casefold().strip() for field in fields)
    found: set[str] = set()
    alternatives: list[str] = []
    for name in sorted(names, key=len, reverse=True):
        term = name.casefold()
        if not term or not any(term in field for field in texts):
            continue
        if len(term) < 2 or not any(ch.isalpha() for ch in term):
            if term in texts:
                found.add(term)
            continue
        left = r"(?<![a-z0-9])" if term[0].isascii() and term[0].isalnum() else ""
        right = r"(?![a-z0-9])" if term[-1].isascii() and term[-1].isalnum() else ""
        alternatives.append(left + re.escape(term) + right)
    if alternatives:
        # A single occurrence of 国际象棋 cannot also support 象棋. A
        # second occurrence of the shorter term elsewhere still counts.
        pattern = re.compile("|".join(alternatives))
        for text in texts:
            found.update(pattern.findall(text))
    return found


def rank_related_interests(
    unit: tuple[float, ...],
    labels: list[InterestLabel],
    *,
    top_k: int,
    evidence: tuple[str, ...],
    fill_to: int | None = None,
) -> list[str]:
    """Keep up to top_k direct mentions and fill remaining slots up to fill_to."""
    mentions = interest_mentions([label.name for label in labels], evidence)
    scored: list[tuple[str, bool, float]] = []
    for label in labels:
        direct = label.name.casefold() in mentions
        if not label.unit or not unit:
            if direct:
                scored.append((label.name, True, label.weight * INTEREST_WEIGHT_BONUS))
            continue
        if label.ambiguous and not direct:
            continue
        similarity = sum(map(operator.mul, unit, label.unit))
        if not direct and similarity < max(INTEREST_MIN_SIMILARITY, label.background):
            continue
        score = similarity - label.background + label.weight * INTEREST_WEIGHT_BONUS
        scored.append((label.name, direct, score))

    # A visible mention may fall outside the embedding's 200-character
    # window. Reserve room for it before filling with semantic matches.
    scored.sort(key=lambda item: (not item[1], -item[2]))
    limit = max(0, int(top_k))
    if fill_to is not None:
        limit = min(limit, max(len(mentions), fill_to))
    # Reuse the spelling from the profile. These hints only carry names.
    return [name for name, _, _ in scored[:limit]]
