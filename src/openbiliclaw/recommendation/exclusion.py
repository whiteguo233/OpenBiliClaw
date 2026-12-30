"""Fresh disliked-topic filtering at recommendation output boundaries.

Discovery may keep fetching broad supply.  This module owns the separate
product invariant: once a dislike is durably visible, cached/history rows must
be rechecked before they are returned to a user-facing recommendation surface.

Scope discipline: a stored dislike is free text emitted by the preference
analyzer, so it arrives either as a specific avoid phrase
("营销包装重的课程") or as a bare category word ("科普").  The two have very
different blast radius once matched against prose.  A phrase is a claim about a
pattern; a bare category word is a label that only makes sense against
structured topic fields.  So only phrase terms keep the substring guard —
otherwise a single item-level dislike silently becomes a site-wide ban
(2026-11-04: "科普" removed 198 cached rows, including 天文科普 items the same
profile still listed as interests).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection, Mapping, Sequence, Set
from dataclasses import dataclass
from typing import Literal, TypeVar

from openbiliclaw.sources.platforms import normalize_source_platform

_Item = TypeVar("_Item")
_Row = TypeVar("_Row", bound=Mapping[str, object])

# A dislike term counts as a *phrase* (specific enough to substring-match prose)
# when it is long enough to carry qualifiers, or contains a qualifier marker.
# Anything shorter is a bare category label ("科普" / "崩坏" / "综艺") and must
# match structured topic fields by equality only.
#
# The threshold is a specificity proxy, not a sentiment judgement: in Chinese a
# two-to-three-character string is a basic-level noun (a category name), while
# four-plus characters is a compound that can distinguish one pattern from its
# parent category.  Calibrated against the local 2026-11 profile snapshot:
# 125/128 stored terms were phrases, and the 3 bare nouns accounted for 195 of
# the 235 rows the old substring rule removed.  Four characters keeps the
# existing "运动康复"-style topic exclusions working (see
# tests/test_recommendation_exclusion.py).
_PHRASE_MIN_CHARS = 4
_PHRASE_MARKERS = (
    "的",
    "类",
    "向",
    "式",
    "感",
    "版",
    "党",
    "风",
    "教程",
    "内容",
    "视频",
    "讲解",
    "标题",
    "营销",
    "盘点",
    "合集",
    "攻略",
)


def normalize_disliked_topics(topics: Sequence[str]) -> list[str]:
    """Return stable, de-duplicated terms using the existing serve semantics."""

    result: list[str] = []
    seen: set[str] = set()
    for topic in topics:
        term = normalize_dislike_match_text(topic)
        if len(term) < 2 or term in seen:
            continue
        seen.add(term)
        result.append(term)
    return result


def disliked_topics_digest(topics: Sequence[str]) -> str:
    """Hash a normalized effective-dislike snapshot for cache invalidation."""

    payload = json.dumps(
        sorted(normalize_disliked_topics(topics)),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def recommendation_dislike_fields(
    content: object, *, topic_label: object = ""
) -> Mapping[str, object]:
    """Keep the original card's topic and prose evidence until the final policy check."""
    return {
        "topic_label": topic_label,
        "topic_key": getattr(content, "topic_key", ""),
        "topic_group": getattr(content, "topic_group", ""),
        "pool_topic_label": getattr(content, "pool_topic_label", ""),
        "title": getattr(content, "title", ""),
        "description": getattr(content, "description", ""),
        "body_text": getattr(content, "body_text", ""),
        "up_name": getattr(content, "up_name", ""),
        "author_name": getattr(content, "author_name", ""),
        "tags": getattr(content, "tags", ()),
    }


def filter_recommendation_objects(
    items: Sequence[_Item], disliked_topics: Sequence[str]
) -> list[_Item]:
    """Recheck served recommendations before trimming them for HTTP or the agent bridge."""

    def fields(item: _Item) -> Mapping[str, object]:
        return recommendation_dislike_fields(
            getattr(item, "content", None), topic_label=getattr(item, "topic_label", "")
        )

    safe, fuzzy = partition_disliked_items(items, disliked_topics, fields=fields)
    return safe or fuzzy


def filter_recommendation_rows(
    rows: Sequence[_Row],
    disliked_topics: Sequence[str],
    *,
    restore_on_total_fuzzy_match: bool = True,
) -> list[_Row]:
    """Filter cached/history recommendation rows with current dislikes.

    This mirrors ``RecommendationEngine``'s existing serve-time policy.  Exact
    structured-topic matches are always excluded.  Fuzzy title/body/tag
    matches are also excluded, except that the existing starvation safeguard
    may restore exact-safe rows when a broad phrase fuzzily matches the entire
    window.  Single-item push surfaces disable that safeguard.

    Scope rule: structured topic fields exclude on equality for every term;
    prose fields (title / description / author / tags / body) only exclude for
    *phrase* terms.  A bare category label ("科普") never substring-matches
    prose — see ``dislike_term_scope`` for the calibration.
    """

    safe, fuzzy = partition_disliked_items(rows, disliked_topics, fields=lambda row: row)
    if safe or not restore_on_total_fuzzy_match:
        return safe
    return fuzzy


def seen_bvid_matches(bvid: str, source_platform: object, seen_bvids: Set[str]) -> bool:
    """Only a Bilibili card may match a bare BV alias in the seen ledger."""
    if bvid not in seen_bvids:
        return False
    return (
        not bvid.startswith("BV")
        or normalize_source_platform(source_platform, default="bilibili") == "bilibili"
    )


@dataclass(frozen=True)
class PoolServeBackfill:
    """Request-local exclusions for finding alternatives in the same pool snapshot."""

    target: int
    excluded_bvids: frozenset[str]
    disliked_topics: tuple[str, ...]

    def shortfall(self, rows: Sequence[_Row], seen_bvids: Set[str]) -> int:
        """Only widen if request exclusions actually cost the page usable slots."""
        if not rows or self.target <= 0:
            return 0
        # Prove that a healthy page needs no wider scan by matching just
        # the requested count. A short but clean inventory needs no retry.
        head = rows[: self.target]
        available = len(self.eligible(head, seen_bvids))
        if available == len(head):
            return 0
        available += len(self.eligible(rows[self.target :], seen_bvids))
        return max(0, self.target - available)

    def eligible(self, rows: Sequence[_Row], seen_bvids: Set[str]) -> list[_Row]:
        """Keep only usable rows, never restoring phrase matches while looking deeper."""
        candidates = [
            row
            for row in rows
            if row.get("bvid") not in self.excluded_bvids
            and not seen_bvid_matches(
                str(row.get("bvid") or ""), row.get("source_platform"), seen_bvids
            )
        ]
        return filter_recommendation_rows(
            candidates, self.disliked_topics, restore_on_total_fuzzy_match=False
        )


class DislikeMatcher:
    """Prepare one dislike snapshot for a stable scan over rows or streamed items."""

    def __init__(self, disliked_topics: Sequence[str]) -> None:
        terms = normalize_disliked_topics(disliked_topics)
        self._terms = frozenset(terms)
        self._phrases = tuple(term for term in terms if _is_phrase(term))

    def match(self, row: Mapping[str, object]) -> Literal["exact", "phrase"] | None:
        """Give structured exclusions priority over recoverable phrase matches."""
        if not self._terms:
            return None
        if _matches_exact(row, self._terms):
            return "exact"
        if _matches_phrase(row, self._phrases):
            return "phrase"
        return None

    def match_topic(self, label: str) -> Literal["exact", "phrase"] | None:
        """Check one interest or query without constructing an empty card."""
        if not self._terms:
            return None
        topic = label.strip()
        normalized = normalize_dislike_match_text(topic)
        if normalized in self._terms:
            return "exact"
        # A leading hash marks an alias for the exact topic key. A trailing
        # sharp alone can be part of the topic itself (C#).
        if topic.startswith(("#", "＃")) and (
            normalize_dislike_match_text(topic.strip("#＃")) in self._terms
        ):
            return "exact"
        for term in self._phrases:
            if term in normalized:
                return "phrase"
        return None


def partition_disliked_items(
    items: Sequence[_Item],
    disliked_topics: Sequence[str],
    *,
    fields: Callable[[_Item], Mapping[str, object]],
) -> tuple[list[_Item], list[_Item]]:
    """Return safe items and phrase-only matches, omitting hard bans from both.

    Preserve input order. A caller may restore the second list only if its
    surface permits the empty-window fallback and the first list is empty.
    """
    if not items:
        return [], []
    if not disliked_topics:
        return list(items), []
    matcher = DislikeMatcher(disliked_topics)
    safe: list[_Item] = []
    fuzzy: list[_Item] = []
    for item in items:
        match = matcher.match(fields(item))
        if match == "phrase":
            fuzzy.append(item)
        elif match is None:
            safe.append(item)
    return safe, fuzzy


def _is_phrase(text: str) -> bool:
    return len(text) >= _PHRASE_MIN_CHARS or any(marker in text for marker in _PHRASE_MARKERS)


def dislike_term_scope(term: str) -> str:
    """Return ``"phrase"`` for specific avoid patterns, ``"category"`` for labels."""

    return "phrase" if _is_phrase(normalize_dislike_match_text(term)) else "category"


def phrase_dislike_terms(terms: Sequence[str]) -> list[str]:
    """Return the normalized terms specific enough to substring-match prose."""

    result: list[str] = []
    for term in terms:
        normalized = normalize_dislike_match_text(term)
        if normalized and _is_phrase(normalized):
            result.append(normalized)
    return result


def _tag_fields(value: object) -> Sequence[object]:
    """Compare each live or JSON-encoded tag separately, keeping legacy plain text."""
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:
            decoded = json.loads(value)
        except (ValueError, RecursionError):
            return (value,)
        if isinstance(decoded, list):
            return decoded
    return value if isinstance(value, list | tuple) else (value,)


def recommendation_row_matches(row: Mapping[str, object], disliked_terms: Sequence[str]) -> bool:
    """Return whether a recommendation row matches a dislike by scope.

    Structured topic equality applies to every term; prose substring matching
    applies only to phrase terms, so a bare category label cannot erase every
    title that happens to contain it.
    """

    if recommendation_row_matches_exact(row, disliked_terms):
        return True
    return _matches_phrase(row, phrase_dislike_terms(disliked_terms))


def _matches_phrase(row: Mapping[str, object], prose_terms: Sequence[str]) -> bool:
    if not prose_terms:
        return False
    fields = [
        normalize_dislike_match_text(row.get("title")),
        normalize_dislike_match_text(row.get("topic")),
        normalize_dislike_match_text(row.get("topic_label")),
        normalize_dislike_match_text(row.get("pool_topic_label")),
        normalize_dislike_match_text(row.get("description")),
        normalize_dislike_match_text(row.get("body_text")),
        normalize_dislike_match_text(row.get("up_name")),
        *(normalize_dislike_match_text(tag) for tag in _tag_fields(row.get("tags"))),
    ]
    author = row.get("author_name")
    if author and author != row.get("up_name"):
        fields.append(normalize_dislike_match_text(author))
    # One substring search per term. NUL separates fields without letting a
    # phrase span a title and tag. A literal NUL in the term needs a recheck.
    text = "\0".join(fields)
    for term in prose_terms:
        if term in text and ("\0" not in term or any(term in field for field in fields)):
            return True
    return False


def recommendation_row_matches_exact(
    row: Mapping[str, object],
    disliked_terms: Collection[str],
) -> bool:
    """Return whether a structured topic field exactly matches a dislike."""

    return _matches_exact(row, frozenset(disliked_terms))


def _matches_exact(row: Mapping[str, object], terms: Set[str]) -> bool:
    for key in ("topic", "topic_label", "topic_key", "topic_group", "pool_topic_label"):
        value = normalize_dislike_match_text(row.get(key))
        if value and value in terms:
            return True
    return False


def normalize_dislike_match_text(value: object) -> str:
    """Match the established serve-time lowercase/whitespace normalization."""

    return "".join(str(value or "").lower().split())
