"""Pool Curator — recommendation-side scoring independent of Discovery.

Sits between the RecommendationEngine and the database to compute a
composite ``rec_score`` that accounts for publication-time value, topic
fatigue, source monotony, serendipity, and feedback signals — factors
that Discovery's relevance_score does not capture.
"""

from __future__ import annotations

import logging
import math
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import groupby, pairwise
from typing import TYPE_CHECKING

from openbiliclaw.discovery.temporal import (
    TEMPORAL_CLASSES,
    temporal_bonus_component,
    trusted_publication_datetime,
)
from openbiliclaw.recommendation.publication_preference import (
    PublicationDateDecision,
    PublicationDatePreference,
    evaluate_publication_preference,
)
from openbiliclaw.sources.identity_keys import author_key
from openbiliclaw.sources.platforms import PLATFORM_BILIBILI, source_family

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import Any

    from openbiliclaw.discovery.engine import DiscoveredContent
    from openbiliclaw.llm.embedding import PreparedEmbedding, SupportsEmbeddingService
    from openbiliclaw.soul.profile import SoulProfile
    from openbiliclaw.storage.database import Database

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Immutable configuration & context
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoringWeights:
    """Tuneable weights for the composite rec_score.

    Serendipity gives a near-tie to cross-domain exploration. The
    discovery strategy alone should not outrank a much closer match.

    ``topic_fatigue`` was raised from 0.15 to 0.25 after observing that
    high-relevance candidates for "洛克王国"/"动漫"/etc. kept winning the
    top-K reshuffle batches because the per-key fatigue penalty (~0.045)
    couldn't overcome the relevance weight advantage (~0.28). Combined
    with the steeper fatigue curve (now ``count^1.5/len*5``) and the new
    topic_group axis, the same candidate now takes a 3-4x harder hit
    when it has appeared ≥2 times in recent history.

    ``freshness`` is retained as a compatibility-friendly name, but now
    weights a positive publication-time bonus.  It never represents cache
    insertion or evaluation recency.
    """

    relevance: float = 0.30
    freshness: float = 0.10
    topic_fatigue: float = 0.25
    # Split #385's five-point relevance margin equally between the two
    # retrieval effects (0.30 * 0.05 / 2). See the joint sweep in
    # docs/testing/2026-12-28-recommendation-quality.md. Recheck on scorer change.
    source_monotony: float = 0.0075
    serendipity: float = 0.0075


@dataclass(frozen=True)
class FeedbackSignals:
    """Immutable snapshot of recent feedback for score adjustments."""

    disliked_up_mids: frozenset[int] = field(default_factory=frozenset)
    disliked_topic_keys: frozenset[str] = field(default_factory=frozenset)
    liked_topic_keys: frozenset[str] = field(default_factory=frozenset)
    # Franchises (e.g. 原神 / 星穹铁道) extracted from disliked items'
    # titles via :mod:`openbiliclaw.recommendation.franchise`. Without
    # this axis, disliking one 原神 video only blocks that exact bvid;
    # other 原神 candidates from related_chain keep coming through. With
    # it the curator subtracts a soft penalty from any candidate whose
    # title hits the same franchise.
    disliked_franchises: frozenset[str] = field(default_factory=frozenset)
    # The legacy numeric set is Bilibili-only. Other IDs and display
    # names must be scoped to their platform, even on a mixed page.
    disliked_authors: frozenset[tuple[str, int | str]] = field(default_factory=frozenset)
    # Keep shared coarse labels in the two exact-match sets so the async
    # scorer does not request extra embeddings to resolve a known conflict.
    mixed_topic_groups: frozenset[str] = field(default_factory=frozenset)
    # A category-only vote must not authorize another exposure to a
    # different card that happens to use that category as its source key.
    liked_subjects: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        aliases = frozenset(normalize_amplification_key(s) for s in self.disliked_franchises)
        object.__setattr__(self, "disliked_franchises", aliases - {""})


@dataclass(frozen=True)
class ScoringContext:
    """Immutable snapshot of recent recommendation history."""

    recent_topic_keys: tuple[str, ...] = ()
    recent_topic_groups: tuple[str, ...] = ()
    recent_sources: tuple[str, ...] = ()
    feedback: FeedbackSignals = field(default_factory=FeedbackSignals)
    newly_confirmed_amplification_keys: frozenset[str] = field(default_factory=frozenset)
    over_budget_amplification_keys: frozenset[str] = field(default_factory=frozenset)
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    active_interests: frozenset[str] = field(default_factory=frozenset)
    strong_interests: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        # Normalize once per page, including for callers constructing a
        # context directly. Preserve blank slots in the fatigue denominator.
        for name, labels in (
            ("recent_topic_keys", self.recent_topic_keys),
            ("recent_topic_groups", self.recent_topic_groups),
        ):
            object.__setattr__(self, name, tuple(normalize_amplification_key(s) for s in labels))

    def with_profile(self, profile: SoulProfile) -> ScoringContext:
        """Bind active interest names for this ranking, without carrying the profile onward."""
        from openbiliclaw.soul.profile_views import eligible_content_interests

        active: set[str] = set()
        strong: set[str] = set()
        for tag in eligible_content_interests(profile, exclude_disliked=True):
            name = normalize_amplification_key(tag.name)
            if name and tag.state == "active":
                active.add(name)
                if _STRONG_INTEREST_WEIGHT <= tag.weight <= 1.0:
                    strong.add(name)
        return replace(self, active_interests=frozenset(active), strong_interests=frozenset(strong))


@dataclass(frozen=True)
class TemporalTopKShadowMetrics:
    """Privacy-safe before/after aggregates for one ranking cut."""

    requested_top_k: int
    effective_top_k: int
    overlap_count: int
    jaccard: float
    positional_match_count: int
    baseline_parseable_published: int
    effective_parseable_published: int
    baseline_bonus_eligible: int
    effective_bonus_eligible: int
    baseline_classes: dict[str, int]
    effective_classes: dict[str, int]
    entered_classes: dict[str, int]
    exited_classes: dict[str, int]
    baseline_sources: dict[str, int]
    effective_sources: dict[str, int]
    entered_sources: dict[str, int]
    exited_sources: dict[str, int]
    baseline_age_buckets: dict[str, int]
    effective_age_buckets: dict[str, int]
    entered_age_buckets: dict[str, int]
    exited_age_buckets: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        """Return a deterministic JSON-safe aggregate."""

        return {
            "requested_top_k": self.requested_top_k,
            "effective_top_k": self.effective_top_k,
            "overlap_count": self.overlap_count,
            "jaccard": self.jaccard,
            "positional_match_count": self.positional_match_count,
            "baseline_parseable_published": self.baseline_parseable_published,
            "effective_parseable_published": self.effective_parseable_published,
            "baseline_bonus_eligible": self.baseline_bonus_eligible,
            "effective_bonus_eligible": self.effective_bonus_eligible,
            "baseline_classes": self.baseline_classes,
            "effective_classes": self.effective_classes,
            "entered_classes": self.entered_classes,
            "exited_classes": self.exited_classes,
            "baseline_sources": self.baseline_sources,
            "effective_sources": self.effective_sources,
            "entered_sources": self.entered_sources,
            "exited_sources": self.exited_sources,
            "baseline_age_buckets": self.baseline_age_buckets,
            "effective_age_buckets": self.effective_age_buckets,
            "entered_age_buckets": self.entered_age_buckets,
            "exited_age_buckets": self.exited_age_buckets,
        }


@dataclass(frozen=True)
class TemporalRankingShadowAudit:
    """One aggregate-only shadow comparison for a curator candidate window."""

    policy_version: str
    candidate_count: int
    parseable_published_count: int
    bonus_eligible_count: int
    class_counts: dict[str, int]
    source_counts: dict[str, int]
    age_bucket_counts: dict[str, int]
    top_k_metrics: tuple[TemporalTopKShadowMetrics, ...]

    def to_storage_record(self) -> dict[str, object]:
        """Return the bounded storage shape; it contains no candidate identity."""

        return {
            "policy_version": self.policy_version,
            "candidate_count": self.candidate_count,
            "parseable_published_count": self.parseable_published_count,
            "bonus_eligible_count": self.bonus_eligible_count,
            "class_counts": self.class_counts,
            "source_counts": self.source_counts,
            "age_bucket_counts": self.age_bucket_counts,
            "top_k_metrics": [metric.to_dict() for metric in self.top_k_metrics],
        }


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_TEMPORAL_RANKING_SHADOW_POLICY_VERSION = "temporal-ranking-shadow-v1"
_TEMPORAL_RANKING_SHADOW_TOP_K = (10, 50, 100)
_TEMPORAL_AUDIT_CLASSES = TEMPORAL_CLASSES
_FEEDBACK_DISLIKE_UP_PENALTY: float = 0.20
# A display name is weak evidence. Only reverse ties within the same
# 5-point relevance margin as #385 (0.30 × 0.05 at the default weights).
_FEEDBACK_DISLIKE_NAME_PENALTY: float = 0.015
_FEEDBACK_DISLIKE_TOPIC_PENALTY: float = 0.10
# Softer than topic penalty — franchise propagation is a heuristic
# (substring match on title), so we don't want a single 原神 dislike
# to brick all gaming content forever. With combined fatigue + topic
# penalty, this 0.07 is enough to push 原神 candidates below other
# fresh content but doesn't outright suppress.
_FEEDBACK_DISLIKE_FRANCHISE_PENALTY: float = 0.07
_FEEDBACK_LIKE_TOPIC_BONUS: float = 0.05
# Use the same five-point relevance margin as #385. In the paired and
# random reshuffle replays it kept every screen with a strong new topic
# while excluding weak follow-ups. Recheck after a scorer change.
# See docs/testing/2026-12-28-recommendation-quality.md. Also used to
# restore a higher-ranked alternative after diversification. The 6,800
# mixed-inventory replays compare gaps of 0, .02, .05 and .10 in
# docs/testing/2026-12-29-recommendation-value.md. Recheck on scorer changes.
_FOLLOWUP_RELEVANCE_MARGIN = 0.05
# Replayed eight confidence margins for already served cards. 0.02 was
# the largest that kept every observed positive in the first three in
# both development slices. Revisit with a new scorer or more feedback.
# See docs/testing/2026-12-28-recommendation-quality.md.
_SIBLING_DISLIKE_MARGIN = 0.02
# Among the eight short-history windows replayed on 2026-12-28, 20 was
# the largest floor preserving every aggregate discovery count on both
# development slices before diversification. Recheck on scorer changes.
_SINGLE_GROUP_WINDOW = 20
# In the 12,600 paired reshuffles, 0.70 was the lowest weight that
# preserved the adjacent-topic count with a ten-point relevance gap.
# Recheck both with new profile weights or a new evaluation model.
# See docs/testing/2026-12-28-recommendation-quality.md.
_STRONG_INTEREST_WEIGHT = 0.70
_NEW_SUBJECT_GAP = 0.10
_AMPLIFICATION_OVER_BUDGET_PENALTY: float = 0.35
_POOL_LOW_THRESHOLD: int = 50
_DEFAULT_WEIGHTS = ScoringWeights()


def normalize_amplification_key(value: str) -> str:
    """Normalize a topic/domain label used by amplification guards."""
    return " ".join(value.strip().lower().split())


def candidate_amplification_keys(item: DiscoveredContent) -> set[str]:
    """Return v1 amplification keys for a recommendation candidate."""
    keys = {
        normalize_amplification_key(str(getattr(item, "topic_group", "") or "")),
        normalize_amplification_key(str(getattr(item, "topic_key", "") or "")),
    }
    return {key for key in keys if key}


def candidate_feedback_topics(item: DiscoveredContent) -> frozenset[str]:
    """Return normalized fine/coarse topic aliases used by feedback scoring."""
    values = (
        normalize_amplification_key(str(getattr(item, "topic_key", "") or "")),
        normalize_amplification_key(str(getattr(item, "topic_group", "") or "")),
    )
    return frozenset(value for value in values if value)


def _sibling_keys(row: dict[str, Any]) -> set[tuple[str, object]]:
    """Only a fine topic, series or platform-scoped numeric creator identifies a repeat."""
    keys: set[tuple[str, object]] = set()
    for field_name in ("topic_key", "franchise_key"):
        label = normalize_amplification_key(str(row.get(field_name) or ""))
        if label:
            keys.add((field_name, label))
    author = author_key(row.get("source_platform"), row.get("up_mid"), None, None)
    if author:
        keys.add(("author", author))
    return keys


def _axis_repeats(tags: Sequence[object]) -> tuple[int, int]:
    """Count adjacent matches and extra copies in the first three on one axis."""
    head = [tag for tag in tags[:3] if tag]
    return sum(1 for a, b in pairwise(tags) if a and a == b), len(head) - len(set(head))


def _batch_repeats(rows: list[dict[str, Any]]) -> tuple[int, ...]:
    counts: list[int] = []
    for key in ("topic_key", "topic_group"):
        tags = [normalize_amplification_key(str(row.get(key) or "")) for row in rows]
        counts.extend(_axis_repeats(tags))
    return tuple(counts)


def _within_margin(gap: float, margin: float) -> bool:
    return math.isfinite(gap) and (gap <= margin or math.isclose(gap, margin))


def prioritize_ranked_alternatives(
    selected: list[DiscoveredContent],
    ranked: list[DiscoveredContent],
    feedback: list[dict[str, object]],
) -> list[DiscoveredContent]:
    """Keep a direct dislike from winning a front slot solely through diversification."""
    dislikes = [row for row in feedback if row.get("feedback_type") == "dislike"]
    if len(selected) < 3 or not dislikes:
        return selected
    avoid = {key for row in dislikes for key in _sibling_keys(row)}
    if not avoid:
        return selected
    protect = {
        key
        for row in feedback
        if row.get("feedback_type") in ("like", "save")
        for key in _sibling_keys(row)
    }
    rows = [
        dict(
            topic_key=item.topic_key,
            topic_group=item.topic_group,
            franchise_key=item.franchise_key,
            source_platform=item.source_platform,
            up_mid=item.up_mid,
        )
        for item in selected
    ]
    keys = [_sibling_keys(row) for row in rows]
    peers = {i for i, labels in enumerate(keys) if labels & avoid and not labels & protect}
    if not peers.intersection((1, 2)):
        return selected

    avoided_topics = {
        normalize_amplification_key(str(row.get(field) or ""))
        for row in dislikes
        for field in ("topic_key", "topic_group")
    }
    avoided_authors = {
        author_key(
            row.get("source_platform"),
            row.get("up_mid"),
            row.get("author_name"),
            row.get("up_name"),
        )
        for row in dislikes
    } - {None}
    # Use the actual pre-diversification order, including any side-signal bonuses.
    position = {item.scoring_key: index for index, item in enumerate(ranked)}

    def repeats(order: list[int]) -> tuple[int, ...]:
        seen: set[tuple[str, object]] = set()
        duplicate = 0
        for i in order[:3]:
            duplicate += bool(seen & keys[i])
            seen.update(keys[i])
        adjacent = sum(bool(keys[a] & keys[b]) for a, b in pairwise(order))
        return (*_batch_repeats([rows[i] for i in order]), duplicate, adjacent)

    order = list(range(len(selected)))
    # Preserve the lead and both internal orders. Only cross consecutive peers.
    for i in (1, 2):
        if order[i] not in peers:
            continue
        j = i + 1
        while j < len(order) and order[j] in peers:
            j += 1
        if j == len(order):
            break
        index = order[j]
        item = selected[index]
        author = author_key(item.source_platform, item.up_mid, item.author_name, item.up_name)
        if (
            keys[index] & avoid
            or author in avoided_authors
            or candidate_feedback_topics(item) & avoided_topics
        ):
            continue
        if any(
            position[item.scoring_key] >= position[selected[k].scoring_key]
            or not _within_margin(
                selected[k].relevance_score - item.relevance_score, _FOLLOWUP_RELEVANCE_MARGIN
            )
            for k in order[i:j]
        ):
            continue
        trial = order[:i] + [index] + order[i:j] + order[j + 1 :]
        if all(new <= old for new, old in zip(repeats(trial), repeats(order), strict=True)):
            order = trial
    return [selected[i] for i in order]


def _spacing_keys(row: dict[str, Any]) -> set[tuple[str, object]]:
    """Protect both topic levels, series and platform-local creator identity."""
    keys: set[tuple[str, object]] = {
        ("topic", label)
        for field in ("topic_key", "topic_group")
        if (label := normalize_amplification_key(str(row.get(field) or "")))
    }
    if series := normalize_amplification_key(str(row.get("franchise_key") or "")):
        keys.add(("series", series))
    if author := author_key(
        row.get("source_platform"), row.get("up_mid"), row.get("author_name"), row.get("up_name")
    ):
        keys.add(("author", author))
    return keys


def space_tied_styles(
    selected: list[DiscoveredContent],
    *,
    score: Callable[[DiscoveredContent], float],
    broad_topic: Callable[[DiscoveredContent], str],
    feedback: list[dict[str, object]],
    embeddings: dict[str, PreparedEmbedding],
    similarities: dict[tuple[str, str], float],
) -> list[DiscoveredContent]:
    """Break style runs within the front three or next two, only on exact ties."""
    from openbiliclaw.discovery.style_keys import normalize_style_key

    def no_closer(left: DiscoveredContent, old: DiscoveredContent, new: DiscoveredContent) -> bool:
        topic = broad_topic(left)
        if topic and topic == broad_topic(new):
            return False
        if not embeddings:
            return True
        anchor = embeddings.get(left.scoring_key)
        if anchor is None or not anchor.usable:
            return False

        def similarity(item: DiscoveredContent) -> float:
            other = embeddings.get(item.scoring_key)
            if not other or not other.usable or len(other.coordinates) != len(anchor.coordinates):
                return math.nan
            pair = (left.scoring_key, item.scoring_key)
            if pair[::-1] in similarities:
                return similarities[pair[::-1]]
            if pair not in similarities:
                similarities[pair] = anchor.similarity(other)
            return similarities[pair]

        return similarity(new) <= similarity(old)

    result = selected.copy()
    for i in (1, 3):
        if i + 1 >= len(result):
            break
        a, b = result[i : i + 2]
        if (
            a.candidate_tier != b.candidate_tier
            or a.source_platform != b.source_platform
            or a.source_strategy == "explore"
            or a.relevance_score != b.relevance_score
            or score(a) != score(b)
        ):
            continue
        first, second = normalize_style_key(a.style_key), normalize_style_key(b.style_key)
        if not first or not second or first == second:
            continue
        left = result[i - 1]
        right = result[i + 2] if i + 2 < len(result) else None
        before = normalize_style_key(left.style_key)
        after = normalize_style_key(right.style_key) if right else ""
        if before == second or after == first or (before != first and after != second):
            continue
        # The middle edge is unchanged. Neither new outer edge may
        # introduce a related neighbor or increase semantic similarity.
        a_keys, b_keys = _spacing_keys(vars(a)), _spacing_keys(vars(b))
        if (
            b_keys & _spacing_keys(vars(left))
            or (right and a_keys & _spacing_keys(vars(right)))
            or any(_spacing_keys(row) & (a_keys | b_keys) for row in feedback)
            or not no_closer(left, a, b)
            or (right and not no_closer(right, b, a))
        ):
            continue
        result[i], result[i + 1] = b, a
    return result


def prioritize_batch_alternatives(
    rows: list[dict[str, Any]], dislikes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Move close alternatives ahead of a disliked card's peers within their original batch."""
    if not dislikes:
        return rows
    batches = {signal["recommendation_id"]: signal["batch_id"] for signal in dislikes}
    avoided: dict[int, set[tuple[str, object]]] = {}
    for signal in dislikes:
        avoided.setdefault(signal["batch_id"], set()).update(_sibling_keys(signal))

    ordered: list[dict[str, Any]] = []
    for batch, group in groupby(rows, key=lambda row: batches.get(row["id"])):
        original = list(group)
        if batch is None or len(original) < 2:
            ordered.extend(original)
            continue
        peers = {row["id"] for row in original if _sibling_keys(row) & avoided[batch]}
        end = len(ordered) + len(original)
        moved = _move_batch_alternatives(original, peers, before=ordered, after=rows[end:])
        ordered.extend(moved)
    return ordered


def _move_batch_alternatives(
    original: list[dict[str, Any]],
    peers: set[int],
    *,
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not peers or len(peers) == len(original):
        return original

    def repeats(
        candidate: list[dict[str, Any]],
        measure: Callable[[list[dict[str, Any]]], tuple[int, ...]] = _batch_repeats,
    ) -> tuple[int, ...]:
        # A nearby batch can share a topic, author or series. Protect both
        # the local order and the visible screen, including its first three.
        counts = measure(candidate)
        if before or after:
            counts += measure(before + candidate + after)
        return counts

    baseline = repeats(original)

    def preserves_spacing(candidate: list[dict[str, Any]]) -> bool:
        current = repeats(candidate)
        return all(a <= b for a, b in zip(current, baseline, strict=True))

    # Moving a block together may be safe when moving its first card alone
    # would leave matching topics adjacent. Try the complete order first.
    for check_each in (False, True):
        result = original
        for index, row in enumerate(original):
            if row["id"] in peers:
                continue
            # Cross only consecutive peers. Neither set changes its own order.
            start = index
            while start and result[start - 1]["id"] in peers:
                gap = float(result[start - 1]["confidence"]) - float(row["confidence"])
                if not _within_margin(gap, _SIBLING_DISLIKE_MARGIN):
                    break
                start -= 1
            for position in range(start, index):
                trial = result[:position] + [row] + result[position:index] + result[index + 1 :]
                if not check_each or preserves_spacing(trial):
                    result = trial
                    break
        if check_each or preserves_spacing(result):
            break

    # A peer can be the separator between two cards from the same creator
    # or series. Never undo the demotion to fix that. Keep the new lead and
    # each peer's exact position, and try just one adjacent tie instead.
    if result is original or len(result) < 3:
        return result

    # Normalize each visible identity once, including across batch boundaries.
    visible = before + original + after
    authors = {
        row["id"]: author_key(
            row.get("source_platform"),
            row.get("up_mid"),
            row.get("author_name"),
            row.get("up_name"),
        )
        for row in visible
    }
    series = {
        row["id"]: normalize_amplification_key(str(row.get("franchise_key") or ""))
        for row in visible
    }

    def identities(batch: list[dict[str, Any]]) -> tuple[int, ...]:
        return (
            *_axis_repeats([authors[r["id"]] for r in batch]),
            *_axis_repeats([series[r["id"]] for r in batch]),
        )

    prior = repeats(original, identities)
    current = repeats(result, identities)
    worse = [i for i, n in enumerate(current) if n > prior[i]]
    if not worse:
        return result
    topics = repeats(result)
    for i in range(1, len(result) - 1):
        left, right = result[i : i + 2]
        if left["id"] in peers or right["id"] in peers:
            continue
        score = left.get("confidence")
        if (
            not isinstance(score, int | float)
            or not math.isfinite(score)
            or score != right.get("confidence")
        ):
            continue
        trial = result[:i] + [right, left] + result[i + 2 :]
        counts = repeats(trial, identities)
        if (
            any(counts[j] < current[j] for j in worse)
            and all(x <= y for x, y in zip(counts, current, strict=True))
            and all(x <= y for x, y in zip(repeats(trial), topics, strict=True))
        ):
            return trial
    return result


# ---------------------------------------------------------------------------
# PoolCurator
# ---------------------------------------------------------------------------


class PoolCurator:
    """Manages recommendation-side scoring and pool health.

    The curator never mutates its inputs — it returns new score mappings
    that the engine uses as an overlay on top of the raw candidates.
    """

    def __init__(
        self,
        database: Database,
        *,
        weights: ScoringWeights = _DEFAULT_WEIGHTS,
        history_window: int = 30,
        publication_preference: PublicationDatePreference | None = None,
    ) -> None:
        self._database = database
        self._weights = weights
        self._history_window = history_window
        self._publication_preference = publication_preference or PublicationDatePreference()

    def publication_date_decision(
        self,
        item: DiscoveredContent,
        *,
        now: datetime,
    ) -> PublicationDateDecision:
        """Evaluate the configured publication preference for one candidate."""

        return evaluate_publication_preference(
            source_platform=(
                getattr(item, "source_platform", "")
                or source_family(getattr(item, "source_strategy", ""), "")
            ),
            published_at=getattr(item, "published_at", ""),
            preference=self._publication_preference,
            now=now,
        )

    def filter_candidates_for_serving(
        self,
        candidates: list[DiscoveredContent],
        *,
        now: datetime | None = None,
    ) -> list[DiscoveredContent]:
        """Drop candidates that strict publication preference cannot serve."""

        current = now or datetime.now(UTC)
        return [
            item
            for item in candidates
            if self.publication_date_decision(item, now=current).eligible
        ]

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def build_context(
        self,
        *,
        newly_confirmed_amplification_keys: set[str] | frozenset[str] | None = None,
        rolling_window_hours: int = 24,
    ) -> ScoringContext:
        """Build a scoring context from recent recommendation history."""
        signals = self._database.get_recent_recommendation_signals(
            limit=self._history_window,
        )
        feedback_rows = self._database.get_feedback_signals(
            limit=self._history_window,
        )
        return self.build_context_from_rows(
            signals,
            feedback_rows,
            newly_confirmed_amplification_keys=newly_confirmed_amplification_keys,
            rolling_window_hours=rolling_window_hours,
        )

    def build_context_from_rows(
        self,
        signals: list[dict[str, object]],
        feedback_rows: list[dict[str, object]],
        *,
        newly_confirmed_amplification_keys: set[str] | frozenset[str] | None = None,
        rolling_window_hours: int = 24,
    ) -> ScoringContext:
        """Build scoring context from a caller-owned consistent DB snapshot."""
        # Keep one slot per recommendation on each axis. Missing labels
        # cannot match, but dropping them would turn one repeat in a sparse
        # 30-card history into a 100% share.
        topic_keys = tuple(str(row.get("topic_key") or "").strip() for row in signals)
        topic_groups = tuple(str(row.get("topic_group") or "").strip() for row in signals)
        sources = tuple(str(row.get("source") or "").strip() for row in signals)

        disliked_ups: set[int] = set()
        disliked_authors: set[tuple[str, int | str]] = set()
        disliked_topics: set[str] = set()
        liked_topics: set[str] = set()
        liked_subjects: set[str] = set()
        primary_topics: set[str] = set()
        # ``franchise_key`` is the LLM-tagged IP / franchise / series
        # column on content_cache (added in v0.3.18). When the user
        # dislikes any item, every other candidate sharing the same
        # franchise_key gets a soft penalty in _feedback_adjustment —
        # so disliking one 原神 video also down-ranks 提瓦特, 蒙德, etc.
        disliked_franchises: set[str] = set()
        for row in feedback_rows:
            ftype = str(row.get("feedback_type", "")).strip()
            if ftype not in ("like", "save", "dislike"):
                continue
            fine = normalize_amplification_key(str(row.get("topic_key") or ""))
            group = normalize_amplification_key(str(row.get("topic_group") or ""))
            primary_topics.add(fine or group)
            topics = {fine, group} - {""}
            if ftype == "dislike":
                author = author_key(
                    row.get("source_platform"),
                    row.get("up_mid"),
                    row.get("author_name"),
                    row.get("up_name"),
                )
                if author:
                    if author[0] == PLATFORM_BILIBILI and isinstance(author[1], int):
                        disliked_ups.add(author[1])
                    else:
                        disliked_authors.add(author)
                disliked_topics.update(topics)
                franchise = str(row.get("franchise_key") or "").strip()
                if franchise:
                    disliked_franchises.add(franchise)
            else:
                liked_topics.update(topics)
                if fine and group and fine != group:
                    liked_subjects.add(fine)

        normalized_amplification_keys = frozenset(
            key
            for key in (
                normalize_amplification_key(value)
                for value in (newly_confirmed_amplification_keys or set())
            )
            if key
        )
        over_budget_keys: set[str] = set()
        if normalized_amplification_keys:
            since = datetime.now(UTC) - timedelta(hours=rolling_window_hours)
            recent_rows = self._database.get_recent_recommendation_signals_since(
                since=since,
            )
            total_recent = max(1, len(recent_rows))
            for key in normalized_amplification_keys:
                matching = 0
                for row in recent_rows:
                    row_keys = {
                        normalize_amplification_key(str(row.get("topic_key", "") or "")),
                        normalize_amplification_key(str(row.get("topic_group", "") or "")),
                    }
                    if key in row_keys:
                        matching += 1
                if matching / total_recent >= 0.25:
                    over_budget_keys.add(key)

        return ScoringContext(
            recent_topic_keys=topic_keys,
            recent_topic_groups=topic_groups,
            recent_sources=sources,
            feedback=FeedbackSignals(
                disliked_up_mids=frozenset(disliked_ups),
                disliked_authors=frozenset(disliked_authors),
                disliked_topic_keys=frozenset(disliked_topics),
                liked_topic_keys=frozenset(liked_topics),
                mixed_topic_groups=frozenset((liked_topics & disliked_topics) - primary_topics),
                liked_subjects=frozenset(liked_subjects),
                disliked_franchises=frozenset(disliked_franchises),
            ),
            newly_confirmed_amplification_keys=normalized_amplification_keys,
            over_budget_amplification_keys=frozenset(over_budget_keys),
        )

    def score_candidates(
        self,
        candidates: list[DiscoveredContent],
        context: ScoringContext,
    ) -> dict[str, float]:
        """Return a scoring_key → rec_score mapping for the given candidates.

        The returned dict can be passed as ``score_override`` to the
        engine's diversified batch selector.
        """
        return self._score(candidates, context)

    def _score(
        self,
        candidates: list[DiscoveredContent],
        context: ScoringContext,
        aliases: dict[str, set[str]] | None = None,
    ) -> dict[str, float]:
        """Apply one scoring policy, optionally recognizing semantic topic aliases."""
        w = self._weights
        scores: dict[str, float] = {}
        followups: dict[str, tuple[str, float]] = {}
        best_relevance = (
            max((item.relevance_score for item in candidates), default=0.0)
            if context.feedback.liked_subjects
            else 0.0
        )
        for item in candidates:
            base = item.relevance_score * w.relevance
            temporal_bonus = self._temporal_bonus_component(item, context.now) * w.freshness
            fatigue = self._combined_topic_fatigue(item, context, aliases) * w.topic_fatigue
            monotony = (
                self._source_monotony(
                    item.source_strategy,
                    context.recent_sources,
                )
                * w.source_monotony
            )
            bonus = self._serendipity_bonus(item.source_strategy) * w.serendipity

            score = base + temporal_bonus - fatigue - monotony + bonus

            # Feedback adjustments (additive, outside weight system)
            adjustment = self._feedback_adjustment(item, context.feedback, aliases)
            score += adjustment
            over_budget = not context.over_budget_amplification_keys.isdisjoint(
                candidate_amplification_keys(item)
            )
            if over_budget:
                score -= _AMPLIFICATION_OVER_BUDGET_PENALTY

            multiplier = self.publication_date_decision(item, now=context.now).score_multiplier
            scores[item.scoring_key] = max(0.0, score * multiplier)
            if (
                not over_budget
                and adjustment == _FEEDBACK_LIKE_TOPIC_BONUS
                and fatigue > adjustment
                and item.relevance_score >= best_relevance - _FOLLOWUP_RELEVANCE_MARGIN
                and (subject := self._first_liked_followup(item, context, aliases))
            ):
                # Cancel the excess first-exposure penalty for one strong
                # follow-up. Equal alternatives keep their full standing.
                neutral = (base + temporal_bonus - monotony + bonus) * multiplier
                if subject not in followups or neutral > followups[subject][1]:
                    followups[subject] = (item.scoring_key, neutral)
        for identity, neutral in followups.values():
            scores[identity] = max(scores[identity], neutral)
        if len(candidates) > 3 and not context.strong_interests.isdisjoint(
            context.recent_topic_groups
        ):
            self._consider_new_subject(candidates, context, scores, aliases)
        return scores

    def _consider_new_subject(
        self,
        candidates: list[DiscoveredContent],
        context: ScoringContext,
        scores: dict[str, float],
        aliases: dict[str, set[str]] | None,
    ) -> None:
        """Keep two new directions ahead of one strong alternative to a weak third card."""
        ranked = sorted(candidates, key=lambda c: scores[c.scoring_key], reverse=True)
        first, second, third = ranked[:3]
        if (
            third.source_strategy == "explore"
            or candidate_feedback_topics(third) & context.active_interests
            or self._feedback_adjustment(third, context.feedback, aliases) > 0
        ):
            return
        occupied = set(context.recent_topic_keys) | set(context.recent_topic_groups)
        for lead in (first, second):
            labels = candidate_feedback_topics(lead)
            if (
                len(labels) < 2
                or labels & context.active_interests
                or labels & occupied
                or (aliases and any(aliases.get(label, set()) & occupied for label in labels))
                or self._feedback_adjustment(lead, context.feedback, aliases) < 0
            ):
                return
            occupied.update(labels)

        best = max(c.relevance_score for c in candidates)
        weaker_lead = min(first.relevance_score, second.relevance_score)
        ceiling = math.nextafter(scores[second.scoring_key], -math.inf)
        proposal: tuple[str, float] | None = None
        for item in ranked[3:]:
            group = normalize_amplification_key(item.topic_group)
            key = normalize_amplification_key(item.topic_key)
            if (
                group not in context.strong_interests
                or not key
                or key in occupied
                or item.relevance_score < best - _FOLLOWUP_RELEVANCE_MARGIN
                or item.relevance_score > weaker_lead + _FOLLOWUP_RELEVANCE_MARGIN
                or item.relevance_score < third.relevance_score + _NEW_SUBJECT_GAP
                or context.recent_topic_groups.count(group) != 1
                or candidate_feedback_topics(item) & context.feedback.disliked_topic_keys
                or self._feedback_adjustment(item, context.feedback, aliases) != 0
                or candidate_amplification_keys(item) & context.over_budget_amplification_keys
            ):
                continue
            previous = context.recent_topic_groups.index(group)
            history = context.recent_topic_keys
            if previous >= len(history) or history[previous] in ("", group):
                continue
            if aliases and (aliases.get(key, set()) | aliases.get(group, set())) & occupied:
                continue
            # Only reduce excess category fatigue. Preserve date, source and
            # relevance terms, and never let this card pass the two leaders.
            penalty = (
                self._combined_topic_fatigue(item, context, aliases) * self._weights.topic_fatigue
            )
            relief = penalty - self._weights.relevance * _NEW_SUBJECT_GAP
            multiplier = self.publication_date_decision(item, now=context.now).score_multiplier
            score = min(ceiling, scores[item.scoring_key] + relief * multiplier)
            if score > scores[third.scoring_key] and (proposal is None or score > proposal[1]):
                proposal = item.scoring_key, score
        if proposal:
            scores[proposal[0]] = proposal[1]

    @staticmethod
    def _first_liked_followup(
        item: DiscoveredContent,
        context: ScoringContext,
        aliases: dict[str, set[str]] | None,
    ) -> str:
        """Return the exact positive subject if neither axis has repeated."""
        key = normalize_amplification_key(item.topic_key or "")
        group = normalize_amplification_key(item.topic_group or "")
        if not group or key == group or key not in context.feedback.liked_subjects:
            return ""
        if context.recent_topic_keys.count(key) != 1:
            return ""
        if aliases and aliases.get(key, set()).intersection(context.recent_topic_keys):
            return ""
        groups = context.recent_topic_groups
        similar = aliases.get(group, set()) if aliases else set()
        return key if sum(t == group or t in similar for t in groups) <= 1 else ""

    def build_temporal_ranking_shadow_audit(
        self,
        candidates: list[DiscoveredContent],
        scores: dict[str, float],
        context: ScoringContext,
    ) -> TemporalRankingShadowAudit | None:
        """Compare temporal-bonus ranking with the exact no-bonus counterfactual.

        The comparison is aggregate-only: no title, URL, author, keyword, bvid,
        or content id leaves this method. It observes curator pre-diversification
        ranking and never changes scores or admission.
        """

        items_by_id: dict[str, DiscoveredContent] = {}
        for item in candidates:
            identity = item.scoring_key
            if identity:
                items_by_id[identity] = item
        if not items_by_id:
            return None

        effective_scores: dict[str, float] = {}
        baseline_scores: dict[str, float] = {}
        parseable: dict[str, bool] = {}
        eligible: dict[str, bool] = {}
        classes: dict[str, str] = {}
        sources: dict[str, str] = {}
        ages: dict[str, str] = {}
        for identity, item in items_by_id.items():
            raw_score = scores.get(identity, 0.0)
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 0.0
            if not math.isfinite(score):
                score = 0.0
            temporal_bonus = (
                self._temporal_bonus_component(item, context.now) * self._weights.freshness
            )
            date_decision = self.publication_date_decision(item, now=context.now)
            effective_temporal_bonus = temporal_bonus * date_decision.score_multiplier
            published = self._publication_datetime(item, context.now)
            effective_scores[identity] = max(0.0, score)
            baseline_scores[identity] = max(0.0, score - effective_temporal_bonus)
            parseable[identity] = published is not None
            eligible[identity] = effective_temporal_bonus > 0.0
            classes[identity] = self._temporal_class_for_audit(item)
            sources[identity] = self._source_for_audit(item)
            ages[identity] = self._publication_age_bucket(published, context.now)

        baseline_rank = sorted(
            items_by_id,
            key=lambda identity: (-baseline_scores[identity], identity),
        )
        effective_rank = sorted(
            items_by_id,
            key=lambda identity: (-effective_scores[identity], identity),
        )
        metrics: list[TemporalTopKShadowMetrics] = []
        for requested_top_k in _TEMPORAL_RANKING_SHADOW_TOP_K:
            effective_top_k = min(requested_top_k, len(items_by_id))
            baseline_top = baseline_rank[:effective_top_k]
            effective_top = effective_rank[:effective_top_k]
            baseline_set = set(baseline_top)
            effective_set = set(effective_top)
            overlap = baseline_set & effective_set
            union = baseline_set | effective_set
            entered = effective_set - baseline_set
            exited = baseline_set - effective_set
            metrics.append(
                TemporalTopKShadowMetrics(
                    requested_top_k=requested_top_k,
                    effective_top_k=effective_top_k,
                    overlap_count=len(overlap),
                    jaccard=round(len(overlap) / len(union), 6) if union else 1.0,
                    positional_match_count=sum(
                        left == right
                        for left, right in zip(baseline_top, effective_top, strict=True)
                    ),
                    baseline_parseable_published=sum(parseable[key] for key in baseline_top),
                    effective_parseable_published=sum(parseable[key] for key in effective_top),
                    baseline_bonus_eligible=sum(eligible[key] for key in baseline_top),
                    effective_bonus_eligible=sum(eligible[key] for key in effective_top),
                    baseline_classes=self._audit_counts(baseline_top, classes),
                    effective_classes=self._audit_counts(effective_top, classes),
                    entered_classes=self._audit_counts(entered, classes),
                    exited_classes=self._audit_counts(exited, classes),
                    baseline_sources=self._audit_counts(baseline_top, sources),
                    effective_sources=self._audit_counts(effective_top, sources),
                    entered_sources=self._audit_counts(entered, sources),
                    exited_sources=self._audit_counts(exited, sources),
                    baseline_age_buckets=self._audit_counts(baseline_top, ages),
                    effective_age_buckets=self._audit_counts(effective_top, ages),
                    entered_age_buckets=self._audit_counts(entered, ages),
                    exited_age_buckets=self._audit_counts(exited, ages),
                )
            )

        identities = list(items_by_id)
        return TemporalRankingShadowAudit(
            policy_version=_TEMPORAL_RANKING_SHADOW_POLICY_VERSION,
            candidate_count=len(identities),
            parseable_published_count=sum(parseable.values()),
            bonus_eligible_count=sum(eligible.values()),
            class_counts=self._audit_counts(identities, classes),
            source_counts=self._audit_counts(identities, sources),
            age_bucket_counts=self._audit_counts(identities, ages),
            top_k_metrics=tuple(metrics),
        )

    def record_temporal_ranking_shadow_audit(
        self,
        candidates: list[DiscoveredContent],
        scores: dict[str, float],
        context: ScoringContext,
    ) -> bool:
        """Best-effort persistence for the aggregate-only ranking shadow."""

        audit = self.build_temporal_ranking_shadow_audit(candidates, scores, context)
        recorder = getattr(self._database, "record_temporal_ranking_shadow_audit", None)
        if audit is None or not callable(recorder):
            return False
        try:
            return int(recorder(audit.to_storage_record()) or 0) > 0
        except Exception:
            logger.warning("temporal ranking shadow audit write failed", exc_info=True)
            return False

    def needs_replenishment(self, *, threshold: int = _POOL_LOW_THRESHOLD) -> bool:
        """True when the pool is getting thin."""
        return self.needs_replenishment_for_count(
            self._database.count_pool_candidates(),
            threshold=threshold,
        )

    @staticmethod
    def needs_replenishment_for_count(
        available_count: int,
        *,
        threshold: int = _POOL_LOW_THRESHOLD,
    ) -> bool:
        """Pure inventory gate for callers that already own a pool snapshot."""
        return max(0, int(available_count)) < max(0, int(threshold))

    def pool_count(self) -> int:
        """Current number of fresh pool candidates."""
        return self._database.count_pool_candidates()

    # ------------------------------------------------------------------
    # Scoring components (all pure functions)
    # ------------------------------------------------------------------

    @staticmethod
    def _temporal_bonus_component(item: DiscoveredContent, now: datetime) -> float:
        """Return the unweighted, publication-based temporal bonus for *item*.

        Evergreen, historical, unknown, low-confidence, and undated content is
        deliberately neutral.  In particular, ``discovered_at`` and
        ``last_scored_at`` are cache lifecycle clocks and must never stand in
        for the content's publication time.
        """
        return temporal_bonus_component(
            temporal_class=getattr(item, "temporal_class", "unknown"),
            temporal_confidence=getattr(item, "temporal_confidence", 0.0),
            published_at=getattr(item, "published_at", ""),
            now=now,
        )

    @staticmethod
    def _publication_datetime(item: DiscoveredContent, now: datetime) -> datetime | None:
        """Return a trustworthy publication clock, or ``None`` when unknown."""

        return trusted_publication_datetime(getattr(item, "published_at", ""), now=now)

    @staticmethod
    def _temporal_class_for_audit(item: DiscoveredContent) -> str:
        value = str(getattr(item, "temporal_class", "") or "").strip().lower()
        return value if value in _TEMPORAL_AUDIT_CLASSES else "unknown"

    @staticmethod
    def _source_for_audit(item: DiscoveredContent) -> str:
        raw = str(getattr(item, "source_platform", "") or "").strip().lower()
        if not raw and item.bvid:
            raw = "bilibili"
        token = re.sub(r"[^a-z0-9_-]+", "_", raw).strip("_")[:32]
        return token or "unknown"

    @staticmethod
    def _publication_age_bucket(published: datetime | None, now: datetime) -> str:
        if published is None:
            return "unknown"
        effective_now = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
        age_days = max(0.0, (effective_now - published).total_seconds() / 86400.0)
        if age_days <= 1.0:
            return "<=1d"
        if age_days <= 7.0:
            return "1-7d"
        if age_days <= 30.0:
            return "7-30d"
        if age_days <= 180.0:
            return "30-180d"
        return ">180d"

    @staticmethod
    def _audit_counts(
        identities: list[str] | set[str],
        values: dict[str, str],
    ) -> dict[str, int]:
        return dict(sorted(Counter(values[identity] for identity in identities).items()))

    @staticmethod
    def _topic_fatigue(
        topic: str,
        recent_topics: tuple[str, ...],
        aliases: dict[str, set[str]] | None = None,
        *,
        first_match_window: int = 0,
    ) -> float:
        """Saturating fatigue from how often *topic* appeared in recent history.

        Curve (with the canonical ``len(recent)=30``):
          count=0 → 0.0          count=1 → 0.17
          count=2 → 0.47         count=3 → 0.87
          count≥4 → saturates at 1.0

        Derived from ``count^1.5 / len * 5``: linear-style first-occurrence
        cost, but quadratic-ish growth thereafter so a topic that's been
        served twice already gets a noticeably bigger penalty than one that
        was served once. The previous ``count/len*3`` curve only hit 1.0 at
        count≈10/30, which let high-relevance candidates re-win indefinitely
        even after appearing 3 times in a row.
        """
        if not topic or not recent_topics:
            return 0.0
        label = normalize_amplification_key(topic)
        if not label:
            return 0.0
        count = recent_topics.count(label)
        if aliases and label in aliases:
            count += sum(t in aliases[label] for t in recent_topics)
        if count == 0:
            return 0.0
        window = len(recent_topics)
        if count == 1:
            window = max(window, first_match_window)
        return float(min(1.0, (count**1.5) / window * 5.0))

    @classmethod
    def _combined_topic_fatigue(
        cls,
        item: DiscoveredContent,
        context: ScoringContext,
        aliases: dict[str, set[str]] | None = None,
    ) -> float:
        """Fatigue across both topic_key (fine) and topic_group (coarse).

        Either axis flagging the candidate as "we've shown this kind a
        lot recently" should suffice — so we take the max. This catches
        the case where ``topic_key`` siblings (动漫杂谈 / 动漫补番 /
        动漫解说) keep escaping per-key fatigue but together saturate
        the user's tolerance for one ``topic_group``.
        """
        key = normalize_amplification_key(item.topic_key or "")
        group = normalize_amplification_key(item.topic_group or "")
        key_fatigue = cls._topic_fatigue(key, context.recent_topic_keys, aliases)
        # One earlier photo should not saturate the category on a new
        # installation. Require a different, known subject on both cards.
        first_match_window = 0
        if (
            key
            and group
            and key != group
            and not key_fatigue
            and len(context.recent_topic_groups) < _SINGLE_GROUP_WINDOW
            and any(
                old_key and old_key != group and old_group == group
                for old_key, old_group in zip(
                    context.recent_topic_keys, context.recent_topic_groups, strict=False
                )
            )
        ):
            first_match_window = _SINGLE_GROUP_WINDOW
        group_fatigue = cls._topic_fatigue(
            group,
            context.recent_topic_groups,
            aliases,
            first_match_window=first_match_window,
        )
        return max(key_fatigue, group_fatigue)

    @staticmethod
    def _source_monotony(source: str, recent_sources: tuple[str, ...]) -> float:
        """Normalised frequency of source in recent recommendations."""
        if not source or not recent_sources:
            return 0.0
        count = sum(1 for s in recent_sources if s == source)
        return min(1.0, count / max(1, len(recent_sources)) * 2.5)

    @staticmethod
    def _serendipity_bonus(source_strategy: str) -> float:
        """Bonus for content that brings surprise/novelty.

        ``explore`` is the sole discovery context allowed a scoring
        privilege (cross-domain discovery). Every other strategy —
        including ``trending`` — is source context only and must not
        earn a rec-score bonus.
        """
        if source_strategy == "explore":
            return 1.0
        return 0.0

    @staticmethod
    def _feedback_adjustment(
        item: DiscoveredContent,
        feedback: FeedbackSignals,
        aliases: dict[str, set[str]] | None = None,
    ) -> float:
        """Additive score adjustment based on recent user feedback.

        Franchise penalty (since v0.3.18): if the user disliked any
        item whose ``franchise_key`` is X, every candidate with the
        same ``franchise_key`` takes a soft hit. Without this layer,
        disliking one 原神 video only blocks that exact bvid; the
        related_chain strategy keeps surfacing other 原神 content.

        ``franchise_key`` is the LLM-tagged IP / series column on
        ``content_cache`` (populated by the content evaluator). It's
        empty for general-interest content (e.g. 番茄炒蛋 教程), so
        most rows pay zero franchise penalty — only matched IPs do.
        """
        adj = 0.0
        if feedback.disliked_up_mids or feedback.disliked_authors:
            author = author_key(item.source_platform, item.up_mid, item.author_name, item.up_name)
            if author and author in feedback.disliked_authors:
                adj -= (
                    _FEEDBACK_DISLIKE_UP_PENALTY
                    if isinstance(author[1], int)
                    else _FEEDBACK_DISLIKE_NAME_PENALTY
                )
            elif (
                author
                and author[0] == PLATFORM_BILIBILI
                and isinstance(author[1], int)
                and author[1] in feedback.disliked_up_mids
            ):
                adj -= _FEEDBACK_DISLIKE_UP_PENALTY
        candidate_topics = candidate_feedback_topics(item)
        if candidate_topics & feedback.mixed_topic_groups:
            # A user can like film developing and dislike camera reviews.
            # Resolve these votes by exact subject, without transferring
            # either preference to all photography via semantic aliases.
            candidate_topics -= feedback.mixed_topic_groups
        elif aliases:
            candidate_topics = (
                candidate_topics.union(*(aliases.get(label, set()) for label in candidate_topics))
                - feedback.mixed_topic_groups
            )
        if candidate_topics & feedback.disliked_topic_keys:
            adj -= _FEEDBACK_DISLIKE_TOPIC_PENALTY
        if candidate_topics & feedback.liked_topic_keys:
            adj += _FEEDBACK_LIKE_TOPIC_BONUS
        item_franchise = normalize_amplification_key(getattr(item, "franchise_key", "") or "")
        if item_franchise and item_franchise in feedback.disliked_franchises:
            adj -= _FEEDBACK_DISLIKE_FRANCHISE_PENALTY
        return adj

    async def score_candidates_async(
        self,
        candidates: list[DiscoveredContent],
        context: ScoringContext,
        *,
        embedding_service: SupportsEmbeddingService | None = None,
    ) -> dict[str, float]:
        """Add semantic topic matches to the same policy used for exact ranking.

        Only request vectors for non-exact comparisons. A missing vector leaves
        the exact matches intact and is eligible for retry on the next page.
        """
        if embedding_service is None:
            return self.score_candidates(candidates, context)

        from openbiliclaw.llm.embedding import cosine_similarity

        # Fatigue compares like axes. Feedback can match either topic axis,
        # and an exact match already accounts for that polarity in full.
        pairs: set[tuple[str, str]] = set()
        for item in candidates:
            topics = candidate_feedback_topics(item)
            for raw, recent in (
                (item.topic_key, context.recent_topic_keys),
                (item.topic_group, context.recent_topic_groups),
            ):
                label = normalize_amplification_key(raw or "")
                if label:
                    pairs.update((label, ref) for ref in recent if ref and ref != label)
            for signals in (
                context.feedback.liked_topic_keys,
                context.feedback.disliked_topic_keys,
            ):
                if not topics & signals:
                    pairs.update((label, ref) for label in topics for ref in signals if ref)

        # The previous scorer embedded candidate labels, fine history and
        # feedback. Adding the coarse axis must not expand that provider
        # budget. Reuse available group vectors or retain exact matches.
        references = (
            set(context.recent_topic_keys)
            | context.feedback.liked_topic_keys
            | context.feedback.disliked_topic_keys
        )
        vectors: dict[str, list[float]] = {}
        lookup = getattr(embedding_service, "lookup_cached", None)
        if callable(lookup):
            for ref in sorted({ref for _, ref in pairs} - references):
                cached = lookup(ref)
                if cached:
                    vectors[ref] = cached

        needed: set[str] = set()
        for label, ref in pairs:
            if ref in references or ref in vectors:
                needed.update((label, ref))
        for label in sorted(needed - vectors.keys()):
            vec = await embedding_service.embed(label)
            if vec:
                vectors[label] = vec

        aliases: dict[str, set[str]] = {}
        for label, ref in pairs:
            if label not in vectors or ref not in vectors:
                continue
            similarity = cosine_similarity(vectors[label], vectors[ref])
            if similarity >= embedding_service.similarity_threshold:
                aliases.setdefault(label, set()).add(ref)
        return self._score(candidates, context, aliases)
