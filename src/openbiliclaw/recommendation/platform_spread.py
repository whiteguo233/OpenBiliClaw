"""Opt-in local exchanges on a completed classic recommendation batch."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from openbiliclaw.discovery.engine import DiscoveredContent
    from openbiliclaw.llm.embedding import PreparedEmbedding

    _Embeddings = Mapping[str, list[float] | PreparedEmbedding]

# Preserve #385's proposed five-point indifference band as an upper bound on
# each exchange, not a penalty in arbitrary Curator units. Experimental only:
# recalibrate with held-out feedback after any scorer or embedding change.
_MAX_RELEVANCE_LOSS = 0.05
# Inclusive decimal cutoffs such as 0.90 - 0.85 round just above 0.05.
_ROUNDING_ERROR = 1e-12


@dataclass(frozen=True, slots=True)
class SpreadCandidate:
    """One candidate with the original selector's scores and bucket limits."""

    item: DiscoveredContent
    platform: str
    topic: str
    score: float
    accessible: bool
    buckets: frozenset[tuple[str, str, int]]


def _near(old: SpreadCandidate, new: SpreadCandidate, score_budget: float) -> bool:
    return (
        old.item.candidate_tier == new.item.candidate_tier
        and old.item.relevance_score - new.item.relevance_score
        <= _MAX_RELEVANCE_LOSS + _ROUNDING_ERROR
        and old.score - new.score <= score_budget + _ROUNDING_ERROR
    )


def _adjacent_topic(left: SpreadCandidate, right: SpreadCandidate) -> bool:
    return bool(left.topic) and left.topic == right.topic


def _interleave(batch: list[SpreadCandidate], budget: float) -> None:
    """Move near ties forward only if this strictly reduces same-platform edges."""
    # Consider inserting j before i, even when the run is at the very end.
    # Each move removes at least one conflict, so there are at most k-1 moves.
    # Only the two insertion edges and the removal gap can introduce a repeat.
    while True:
        best_gain = 0
        move = None
        for j in range(2, len(batch)):
            item = batch[j]
            before = batch[j - 1]
            removal = int(before.platform == item.platform)
            if j + 1 < len(batch):
                after = batch[j + 1]
                if _adjacent_topic(before, after):
                    continue
                removal += int(after.platform == item.platform) - int(
                    before.platform == after.platform
                )
            for i in range(j - 1, 0, -1):
                left, right = batch[i - 1], batch[i]
                if not _near(right, item, budget):
                    break
                gain = removal + int(left.platform == right.platform)
                gain -= int(left.platform == item.platform) + int(item.platform == right.platform)
                if gain <= best_gain or _adjacent_topic(left, item) or _adjacent_topic(item, right):
                    continue
                move, best_gain = (i, j), gain
        if move is None:
            return
        i, j = move
        batch.insert(i, batch.pop(j))


def spread_platforms(
    selected: list[DiscoveredContent],
    ranked: list[DiscoveredContent],
    *,
    cap: int,
    relevance_weight: float,
    describe: Callable[[DiscoveredContent], SpreadCandidate],
    embeddings: _Embeddings | None,
    similarities: dict[tuple[str, str], float],
) -> list[DiscoveredContent]:
    """Reduce sum(max(0, platform_count - cap)) without relaxing quality gates.

    Each accepted swap takes one original card out of an overfull platform
    and adds one to a platform with room. Neither slot nor entrant can be
    traded twice. This is a bounded greedy repair, not a global optimum.
    """
    budget = relevance_weight * _MAX_RELEVANCE_LOSS
    batch = [describe(c) for c in selected]
    baseline = batch.copy()

    def similarity(left: SpreadCandidate, right: SpreadCandidate) -> float:
        if not embeddings:
            return 0.0
        first, second = left.item.scoring_key, right.item.scoring_key
        if not embeddings.get(first) or not embeddings.get(second):
            return 0.0
        pair = (first, second)
        if pair not in similarities:
            if (second, first) in similarities:
                return max(0.0, similarities[second, first])
            from openbiliclaw.llm.embedding import PreparedEmbedding

            a, b = embeddings[first], embeddings[second]
            if not isinstance(a, PreparedEmbedding):
                a = PreparedEmbedding(a)
            if not isinstance(b, PreparedEmbedding):
                b = PreparedEmbedding(b)
            similarities[pair] = a.similarity(b)
        return max(0.0, similarities[pair])

    def redundancy(card: SpreadCandidate, skip: int) -> float:
        return max((similarity(card, c) for i, c in enumerate(batch) if i != skip), default=0.0)

    def conflicts(items: list[SpreadCandidate]) -> int:
        return sum(a.platform == b.platform for a, b in pairwise(items))

    def peak_similarity(items: list[SpreadCandidate]) -> float:
        return max((similarity(a, b) for a, b in pairwise(items)), default=0.0)

    counts = Counter(c.platform for c in batch)
    if max(counts.values()) > cap:
        _exchange(batch, ranked, counts, cap, budget, describe, embeddings, redundancy)
    _interleave(batch, budget)
    if conflicts(batch) > conflicts(baseline):
        return selected
    if embeddings and peak_similarity(batch) > peak_similarity(baseline) + _ROUNDING_ERROR:
        return selected
    return [c.item for c in batch]


def _exchange(
    batch: list[SpreadCandidate],
    ranked: list[DiscoveredContent],
    counts: Counter[str],
    cap: int,
    budget: float,
    describe: Callable[[DiscoveredContent], SpreadCandidate],
    embeddings: _Embeddings | None,
    redundancy: Callable[[SpreadCandidate, int], float],
) -> None:
    occupied = {c.item.scoring_key for c in batch}
    alternatives = [describe(c) for c in ranked if c.scoring_key and c.scoring_key not in occupied]
    buckets = Counter(key for c in batch for key in c.buckets)
    accessible = sum(c.accessible for c in batch)

    # Static price ordering, dynamic feasibility. Break ties in favour of
    # preserving earlier ranks and the original candidate order.
    swaps = sorted(
        (old.score - new.score, -i, j)
        for i, old in enumerate(batch)
        if i and counts[old.platform] > cap
        for j, new in enumerate(alternatives)
        if counts[new.platform] < cap and _near(old, new, budget)
    )
    for _, neg_i, j in swaps:
        i = -neg_i
        old, new = batch[i], alternatives[j]
        if counts[old.platform] <= cap or counts[new.platform] >= cap:
            continue
        if new.item.scoring_key in occupied or (
            accessible == 1 and old.accessible and not new.accessible
        ):
            continue
        if any(buckets[k] >= k[2] for k in new.buckets - old.buckets):
            continue
        if _adjacent_topic(batch[i - 1], new) or (
            i + 1 < len(batch) and _adjacent_topic(new, batch[i + 1])
        ):
            continue
        if embeddings:
            if embeddings.get(old.item.scoring_key) and not embeddings.get(new.item.scoring_key):
                continue
            if redundancy(new, i) > redundancy(old, i):
                continue
        batch[i] = new
        occupied.add(new.item.scoring_key)
        counts[old.platform] -= 1
        counts[new.platform] += 1
        buckets.subtract(old.buckets)
        buckets.update(new.buckets)
        accessible += int(new.accessible) - int(old.accessible)
