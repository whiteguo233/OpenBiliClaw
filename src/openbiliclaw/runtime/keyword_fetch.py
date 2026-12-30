"""Deficit-driven keyword fetch coordinator (Discover backpressure, P1.7).

P1.6 made the keyword *planner* fill the ``discovery_keywords`` store with
``pending`` search words. P1.7 makes search *fetch* sites consume that
store: when the ``[discovery].unified_keyword_planner_enabled`` flag is on, each
site claims words from the store (atomic ``claim_keywords``), injects them via
the P1.5 injection param, fetches, and walks each claimed word through its
lifecycle terminal — ``used`` / ``failed`` / (async) ``executing`` — depending
on the site's *execution shape* (design spec §5.1 / §11):

* **Bilibili search** tracks each dispatched word across pages. A valid hit
  consumes that word even if admission is deferred or duplicates get filtered.
  Interrupted and undispatched words can be claimed again without a penalty.
* **Inline-admit** (抖音 plugin): fetch → evaluate → admit happen synchronously
  in the call. A fetch exception / empty result marks the word ``failed``.
* **Fetch-only → deferred pipeline admit** (X, YouTube): the producer fetches
  raw candidates and hands them to ``discovery_candidates`` / the candidate
  pipeline; admission is downstream. The word is *consumed* on that handoff →
  ``used`` (yield is backfilled later, P1.8, decoupled from ``used``).
* **Truly async** (小红书 only): the extension executes the search out-of-band.
  Claim → enqueue the xhs task carrying ``source_keyword_id`` → mark the word
  ``executing`` (NOT ``used``). The xhs task-result handler marks it ``used`` /
  ``failed`` on the terminal callback. A missing callback is covered by the
  planner's ``reclaim_leased_keywords`` lease sweep.

**Budget-rejection-after-claim rollback.** If a word is claimed but the
downstream enqueue / fetch is then refused by a budget cap (so no fetch ever
ran), the word must go back to ``pending`` rather than be burned. This needs a
*distinguishable* signal: XHS enqueue returns ``ok=False``; 抖音 ``search_aweme``
raises :class:`~openbiliclaw.sources.douyin_plugin_search.DouyinBudgetExhausted`.
The coordinator's :meth:`rollback` issues ``rollback_keyword_to_pending``.

The flag stays OFF by default; the flag-on cutover + E2E is P1.9. With the flag
off (or no coordinator wired) every site takes its byte-identical legacy path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from openbiliclaw.sources.platforms import (
    PLATFORM_BANGUMI as PLATFORM_BANGUMI,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_BILIBILI as PLATFORM_BILIBILI,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_DOUYIN as PLATFORM_DOUYIN,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_INSTAGRAM as PLATFORM_INSTAGRAM,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_LINUXDO as PLATFORM_LINUXDO,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_REDDIT as PLATFORM_REDDIT,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_TIKTOK as PLATFORM_TIKTOK,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_TWITTER as PLATFORM_TWITTER,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_V2EX as PLATFORM_V2EX,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_WEIBO as PLATFORM_WEIBO,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_XIAOHONGSHU as PLATFORM_XIAOHONGSHU,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_YOUTUBE as PLATFORM_YOUTUBE,
)
from openbiliclaw.sources.platforms import (
    PLATFORM_ZHIHU as PLATFORM_ZHIHU,
)

if TYPE_CHECKING:
    from openbiliclaw.config import DiscoveryConfig

logger = logging.getLogger(__name__)

KEYWORD_KIND_REGULAR = "regular"
KEYWORD_KIND_EXPLORE = "explore"


@dataclass(frozen=True)
class ClaimedKeyword:
    """One claimed search keyword + its store row id (lifecycle correlation)."""

    id: int
    keyword: str


class BilibiliSearchBatch(dict[str, int]):
    """Carry per-term outcomes with the query-to-ID map for a single refresh.

    Older discovery adapters only read the dictionary. They retain batch-level
    settlement unless discovery opts in by calling use_page_outcomes().
    """

    def __init__(self, claimed: list[ClaimedKeyword]) -> None:
        super().__init__((word.keyword, int(word.id)) for word in claimed)
        self._claimed = tuple(claimed)
        self._observed = False
        self._used: set[int] = set()
        self._failed: set[int] = set()
        self._deferred: set[int] = set()
        self._page_owner: object | None = None
        self._pages: dict[object, list[dict[str, object]]] = {}

    def pages_for(self, client: object) -> dict[object, list[dict[str, object]]]:
        """Scope successful raw search pages to this claim and its original client."""
        if self._page_owner is not client:
            self._pages = {}
            self._page_owner = client
        return self._pages

    def use_page_outcomes(self) -> None:
        """Leave untouched terms pending even if another strategy produces candidates."""
        self._observed = True

    def record(self, query: str, *, found: bool, interrupted: bool = False) -> None:
        """Merge page outcomes. A successful page takes precedence over any failures."""
        keyword_id = self.get(query)
        if keyword_id is None:
            return
        if found:
            self._used.add(keyword_id)
        elif interrupted:
            self._deferred.add(keyword_id)
        else:
            self._failed.add(keyword_id)

    def settle(self, coordinator: KeywordFetchCoordinator, *, batch_result: bool | None) -> None:
        """Use a legacy producer's result only when it actually ran and supplied no details."""
        self._pages.clear()
        self._page_owner = None
        if not self._observed and batch_result is not None:
            mark = coordinator.mark_used if batch_result else coordinator.mark_failed
            mark(list(self._claimed))
            return
        for word in self._claimed:
            if word.id in self._used:
                coordinator.mark_used([word])
            elif word.id in self._failed and word.id not in self._deferred:
                coordinator.mark_failed([word])
            else:
                coordinator.rollback(word)


class KeywordFetchCoordinator:
    """Claim-from-store + word-lifecycle helper shared by search fetch sites.

    Holds the database (the ``discovery_keywords`` DAO) and the discovery
    config (the flag + ``fetch_batch``). One coordinator instance is wired into
    each producer / the refresh controller; each fetch site asks
    :meth:`should_claim` whether the flag-on path is active, then drives
    :meth:`claim` and the terminal markers below.
    """

    def __init__(self, *, database: Any, discovery_config: DiscoveryConfig) -> None:
        self._db = database
        self._discovery = discovery_config

    # ── flag / gate ─────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        """Whether the unified keyword planner flag is on (default OFF)."""
        return bool(getattr(self._discovery, "unified_keyword_planner_enabled", False))

    @property
    def fetch_batch(self) -> int:
        """How many words to claim per fetch (``[discovery].fetch_batch``)."""
        return max(1, int(getattr(self._discovery, "fetch_batch", 5)))

    def should_claim(self) -> bool:
        """Return whether a fetch site should take the claim-from-store path.

        The deficit gate (deficit > 0) and the distinct floor (each platform's
        existing ``min_interval`` / ``_is_due``) are enforced by the site
        itself *before* calling this — the coordinator only owns the flag. The
        store-non-empty gate is enforced by :meth:`claim` returning ``[]``.
        """
        return self.enabled

    # ── claim ───────────────────────────────────────────────────────────

    def claim(
        self,
        platform: str,
        n: int | None = None,
        *,
        keyword_kind: str = KEYWORD_KIND_REGULAR,
    ) -> list[ClaimedKeyword]:
        """Atomically claim up to ``n`` (default ``fetch_batch``) pending words.

        Returns ``[]`` when the store has no claimable ``pending`` words for the
        platform (the "store non-empty" gate) — the caller must then fall back
        to its legacy/no-op path and must NOT mark any lifecycle state.
        """
        count = self.fetch_batch if n is None else max(0, int(n))
        if count <= 0:
            return []
        claim_fn = getattr(self._db, "claim_keywords", None)
        if not callable(claim_fn):
            return []
        try:
            rows = claim_fn(platform, count, keyword_kind=keyword_kind)
        except TypeError:
            if keyword_kind != KEYWORD_KIND_REGULAR:
                return []
            try:
                rows = claim_fn(platform, count)
            except Exception:
                logger.exception("keyword fetch: claim_keywords failed for %s", platform)
                return []
        except Exception:
            logger.exception("keyword fetch: claim_keywords failed for %s", platform)
            return []
        claimed: list[ClaimedKeyword] = []
        for row in rows or []:
            try:
                kid = int(row["id"])
                word = str(row["keyword"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
            if word:
                claimed.append(ClaimedKeyword(id=kid, keyword=word))
        return claimed

    # ── lifecycle terminals ─────────────────────────────────────────────

    def mark_used(self, claimed: list[ClaimedKeyword]) -> None:
        """Mark every claimed word ``used`` (inline success / fetch-only handoff)."""
        mark = getattr(self._db, "mark_keyword_used", None)
        if not callable(mark):
            return
        for item in claimed:
            try:
                mark(item.id)
            except Exception:
                logger.exception("keyword fetch: mark_keyword_used failed for id=%s", item.id)

    def mark_failed(self, claimed: list[ClaimedKeyword]) -> None:
        """Mark every claimed word ``failed`` (fetch exception / empty result)."""
        mark = getattr(self._db, "mark_keyword_failed", None)
        if not callable(mark):
            return
        for item in claimed:
            try:
                mark(item.id)
            except Exception:
                logger.exception("keyword fetch: mark_keyword_failed failed for id=%s", item.id)

    def mark_executing(self, claimed: ClaimedKeyword) -> None:
        """Mark one claimed word ``executing`` (async XHS task enqueued)."""
        mark = getattr(self._db, "mark_keyword_executing", None)
        if not callable(mark):
            return
        try:
            mark(claimed.id)
        except Exception:
            logger.exception("keyword fetch: mark_keyword_executing failed for id=%s", claimed.id)

    def rollback(self, claimed: ClaimedKeyword) -> None:
        """Return one claimed word to ``pending`` (budget rejection after claim)."""
        rollback = getattr(self._db, "rollback_keyword_to_pending", None)
        if not callable(rollback):
            return
        try:
            rollback(claimed.id)
        except Exception:
            logger.exception(
                "keyword fetch: rollback_keyword_to_pending failed for id=%s", claimed.id
            )

    def requeue_transient(self, claimed: ClaimedKeyword) -> None:
        """Re-pend one word after timeout or a platform-wide transient failure."""
        requeue = getattr(self._db, "requeue_keyword_after_transient_failure", None)
        if not callable(requeue):
            self.rollback(claimed)
            return
        try:
            requeue(claimed.id)
        except Exception:
            logger.exception(
                "keyword fetch: requeue_keyword_after_transient_failure failed for id=%s",
                claimed.id,
            )


def mark_keyword_terminal_from_xhs_task(
    database: Any,
    payload_json: str | None,
    *,
    success: bool,
) -> None:
    """Mark an xhs-task's ``source_keyword_id`` word ``used`` / ``failed``.

    Called by the xhs task-result handler (``api/app.py``) on a terminal
    callback. The keyword id rides on the task payload (P1.7 lifecycle
    correlation); a task with no ``source_keyword_id`` (legacy / non-planner
    task) is a silent no-op. Tolerates a missing / malformed payload.
    """
    keyword_id = _extract_source_keyword_id(payload_json)
    if keyword_id is None:
        return
    method = "mark_keyword_used" if success else "mark_keyword_failed"
    mark = getattr(database, method, None)
    if not callable(mark):
        return
    try:
        mark(keyword_id)
    except Exception:
        logger.exception("keyword fetch: %s failed for id=%s", method, keyword_id)


def requeue_keyword_from_xhs_rate_limit(
    database: Any,
    payload_json: str | None,
) -> None:
    """Re-pend an async XHS keyword when the platform, not the word, failed."""
    keyword_id = _extract_source_keyword_id(payload_json)
    if keyword_id is None:
        return
    requeue = getattr(database, "requeue_keyword_after_transient_failure", None)
    if not callable(requeue):
        return
    try:
        requeue(keyword_id)
    except Exception:
        logger.exception(
            "keyword fetch: requeue_keyword_after_transient_failure failed for id=%s",
            keyword_id,
        )


def source_keyword_id_from_xhs_task(payload_json: str | None) -> int | None:
    """Public: read ``source_keyword_id`` off an xhs-task payload, or ``None``.

    Used by the xhs task-result handler (P1.8) to thread the producing keyword's
    id onto the candidates ingested from that task, so admission can backfill the
    keyword's yield. Tolerates a missing / malformed / legacy payload.
    """
    return _extract_source_keyword_id(payload_json)


def _extract_source_keyword_id(payload_json: str | None) -> int | None:
    """Parse ``source_keyword_id`` out of an xhs-task payload JSON blob."""
    if not payload_json:
        return None
    import json

    try:
        payload = json.loads(payload_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    raw = payload.get("source_keyword_id")
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None
