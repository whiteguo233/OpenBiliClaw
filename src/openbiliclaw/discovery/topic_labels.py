"""Text evidence for comparing short discovery labels before embedding them."""

from __future__ import annotations

import re

# Keep Han characters in reading order and other words whole. In particular
# an ASCII fragment such as "art" must not match a substring of "party".
_TERM = re.compile(r"[\u3400-\u9fff]|[a-z0-9]+|[^\W_a-z0-9\u3400-\u9fff]+")


class TopicLabel:
    """Distinct characters and words from one source label, in first-seen order."""

    __slots__ = ("_ordered", "_terms")

    def __init__(self, text: str) -> None:
        self._ordered = tuple(
            dict.fromkeys(
                word
                for word in _TERM.findall(text.casefold())
                if (len(word) > 1 or not word.isascii()) and not word.isdecimal()
            )
        )
        self._terms = frozenset(self._ordered)

    def threshold(self, other: TopicLabel, base: float, *, for_group: bool) -> float | None:
        """Return the required cosine, or None if a vector match is ambiguous."""
        common = self._terms & other._terms
        if not common:
            return None
        full = common == self._terms or common == other._terms
        # One shared Han character matched unrelated labels on the 48-pair
        # replay. A complete multi-letter word is evidence on its own.
        if len(common) == 1:
            return base if full and len(next(iter(common))) > 1 else None
        if tuple(t for t in self._ordered if t in common) != tuple(
            t for t in other._ordered if t in common
        ):
            return None
        # Partial matches keep the historical margin for persisted groups.
        # Temporary spacing uses the normal semantic threshold. Recheck both
        # on the paired replay when changing models or thresholds.
        if for_group and not full:
            return max(base, min(0.92, base + 0.10))
        return base
