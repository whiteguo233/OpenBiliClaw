"""Runtime TikTok discovery producer (experimental).

TikTok steady-state discovery is backend-direct: the runtime calls the
strategies itself and needs neither the browser-extension task queue nor
any credential. The backend is selected by ``[sources.tiktok].mode``
(web API / yt-dlp / auto); see ``openbiliclaw.sources.tiktok_web``.
Mirrors the YouTube producer shape. Modes: feed, search, tag, user.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from openbiliclaw.runtime.keyword_fetch import PLATFORM_TIKTOK
from openbiliclaw.runtime.pool_gate import candidate_pool_full_for_source
from openbiliclaw.runtime.producer_cadence import (
    ledger_available,
    producer_ran_within,
    record_producer_run,
)

logger = logging.getLogger(__name__)

TIKTOK_DISCOVERY_STRATEGIES = ("tiktok_feed", "tiktok_tag", "tiktok_user")
#: Strategies tuple when keyword search is mounted (login cookie + web mode).
TIKTOK_DISCOVERY_STRATEGIES_WITH_SEARCH = (
    "tiktok_feed",
    "tiktok_search",
    "tiktok_tag",
    "tiktok_user",
)
_TIKTOK_TAG = "tiktok_tag"
_TIKTOK_SEARCH = "tiktok_search"
_TIKTOK_SCORE_THRESHOLDS = {
    "tiktok_feed": 0.60,
    "tiktok_search": 0.60,
    "tiktok_tag": 0.60,
    "tiktok_user": 0.60,
}


@dataclass(frozen=True)
class TiktokStrategyRunResult:
    """Result summary for one TikTok strategy execution."""

    items: list[Any]
    units_used: int
    source_counts: dict[str, int]
    errors: dict[str, str] = field(default_factory=dict)


TiktokDiscoverCallable = Callable[..., Awaitable[TiktokStrategyRunResult]]


@dataclass
class TiktokDiscoveryProducer:
    """Throttle and invoke TikTok discovery from the runtime loop."""

    database: Any
    soul_engine: Any
    discover: TiktokDiscoverCallable
    enabled: bool = True
    min_interval_minutes: int = 3
    # The For-You feed is a high-visibility surface; keep its daily pull
    # count small by default (one unit = one feed pull, not one item).
    daily_feed_budget: int = 3
    # Keyword search only runs with a login cookie (account risk, TikTok
    # ToS); the budget stays small even then (one unit = one keyword).
    daily_search_budget: int = 3
    daily_tag_budget: int = 0
    daily_user_budget: int = 0
    strategies: tuple[str, ...] = TIKTOK_DISCOVERY_STRATEGIES
    candidate_pipeline: Any | None = None
    # API/OpenClaw runtime composition flips this after attaching its shared
    # CandidateEvalCoordinator. Standalone producer runs preserve the legacy
    # inline drain path.
    candidate_evaluation_owned_by_coordinator: bool = False
    # Unified keyword planner fetch coordinator (P1.7). When wired AND the flag
    # is on, the producer claims words from the keyword store and injects them
    # as ``queries``: ``tiktok_search`` (when mounted — login cookie) gets them
    # verbatim, otherwise ``tiktok_tag`` gets them and maps them onto hashtags.
    # The words are marked ``used`` once the raw candidates are handed off to
    # the candidate pipeline. ``None`` (default / flag off) → legacy self-gen
    # path.
    keyword_fetch: Any | None = None
    cooldown_remaining: Callable[[], float] | None = None
    refresh_credentials: Callable[[], None] | None = None
    _last_run_at: datetime | None = field(default=None, init=False)
    _last_skip_reason: str = field(default="", init=False)

    async def produce_if_due(self, *, limit: int | None = None) -> dict[str, object]:
        """Run one TikTok discovery cycle if enabled, due, and under budget."""
        if not self.enabled:
            return self._skip("disabled")
        if self.cooldown_remaining is not None and self.cooldown_remaining() > 0:
            return self._skip("rate_limited")
        if not self._is_due():
            return self._skip("throttled")
        if self._candidate_pool_full():
            return self._skip("pool_full")

        try:
            profile = await self.soul_engine.get_profile()
        except Exception as exc:
            logger.debug("tiktok producer: soul profile unavailable: %s", exc)
            return self._skip("no_profile")
        if profile is None:
            return self._skip("no_profile")

        requested_limit = max(1, int(limit or 10))
        remaining = self.remaining_budgets(per_run_budget=requested_limit)
        runnable = [strategy for strategy in self.strategies if int(remaining.get(strategy, 0)) > 0]
        if not runnable:
            return self._skip("budget_exhausted")

        discovered_total = 0
        enqueued_total = 0
        source_counts: Counter[str] = Counter()
        errors: dict[str, str] = {}
        failed_words: set[str] = set()

        # Unified keyword planner fetch path (P1.7, flag-gated): claim words
        # once and inject them as ``queries``. When keyword search is mounted
        # (login cookie) the words feed ``tiktok_search`` verbatim — search
        # consumes raw keywords while tag would lossily compress them onto
        # hashtags — and ``tiktok_tag`` falls back to its baseline tags + LLM
        # generation. Without search the words keep feeding ``tiktok_tag``.
        # The deficit gate is upstream; the distinct floor is
        # ``min_interval`` / ``_is_due`` above; the per-strategy daily budget
        # still gates the run.
        claimed: list[Any] = []
        claim_strategy = ""
        coordinator = self.keyword_fetch
        flag_on = coordinator is not None and bool(
            getattr(coordinator, "should_claim", lambda: False)()
        )
        if flag_on and coordinator is not None:
            if _TIKTOK_SEARCH in runnable:
                claim_strategy = _TIKTOK_SEARCH
            elif _TIKTOK_TAG in runnable:
                claim_strategy = _TIKTOK_TAG
            if claim_strategy:
                claimed = coordinator.claim(
                    PLATFORM_TIKTOK, n=min(coordinator.fetch_batch, int(remaining[claim_strategy]))
                )
                if not claimed:
                    # Flag on but the store has no claimable pending words →
                    # drop the claim-consuming strategy this cycle (the planner
                    # refills); other strategies still run on their own budget.
                    runnable = [s for s in runnable if s != claim_strategy]
                    claim_strategy = ""

        claim_handed_off = False
        for strategy in runnable:
            unit_budget = max(0, int(remaining.get(strategy, 0)))
            if unit_budget <= 0:
                continue
            extra: dict[str, Any] = {}
            if claim_strategy and strategy == claim_strategy:
                extra["queries"] = [item.keyword for item in claimed]
                # P1.8: thread the producing word's id onto each candidate for
                # admit-time yield backfill.
                extra["keyword_ids"] = {item.keyword: int(item.id) for item in claimed}
            try:
                result = await self.discover(
                    profile,
                    strategy=strategy,
                    unit_budget=unit_budget,
                    result_limit=requested_limit,
                    **extra,
                )
            except Exception as exc:
                errors[strategy] = str(getattr(exc, "reason", "unavailable"))
                logger.warning(
                    "tiktok producer strategy failed: strategy=%s error=%s",
                    strategy,
                    exc,
                )
                self.record_strategy_run(
                    strategy,
                    units_used=0,
                    discovered=0,
                    reason="error",
                )
                continue

            units_used = max(0, int(result.units_used))
            if result.errors:
                errors.update(
                    {f"{strategy}:{key}": reason for key, reason in result.errors.items()}
                )
                if strategy == claim_strategy:
                    from openbiliclaw.sources.tiktok import tag_from_query

                    failed_words.update(
                        item.keyword
                        for item in claimed
                        if (
                            tag_from_query(item.keyword)
                            if strategy == _TIKTOK_TAG
                            else item.keyword
                        )
                        in result.errors
                    )
            discovered = len(result.items)
            self.record_strategy_run(
                strategy,
                units_used=units_used,
                discovered=discovered,
                reason="degraded" if result.errors else "ok",
            )
            discovered_total += discovered
            source_counts.update(result.source_counts)
            if self.candidate_pipeline is not None and result.items:
                self._stamp_candidate_score_thresholds(result.items, strategy=strategy)
                enqueued_total += int(
                    self.candidate_pipeline.enqueue_candidates(
                        list(result.items),
                        source_context=strategy,
                    )
                )
            if claim_strategy and strategy == claim_strategy:
                # Fetch-only: the claimed words are consumed on the handoff of
                # raw candidates to the candidate pipeline — mark them ``used``.
                claim_handed_off = True

        # Fetch-only lifecycle: claimed words → ``used`` once handed off by the
        # consuming strategy (yield backfill is P1.8). Failed queries are marked
        # failed independently, allowing successful candidates to keep progressing.
        if claimed and self.keyword_fetch is not None and claim_handed_off:
            self.keyword_fetch.mark_used(
                [item for item in claimed if item.keyword not in failed_words]
            )
            self.keyword_fetch.mark_failed(
                [item for item in claimed if item.keyword in failed_words]
            )
        elif claimed and self.keyword_fetch is not None:
            self.keyword_fetch.mark_failed(claimed)

        self._stamp_run(discovered_total)
        if discovered_total <= 0 and errors:
            return {
                "discovered": 0,
                "reason": "rate_limited" if "rate_limited" in errors.values() else "error",
                "errors": errors,
            }
        if not runnable:
            return self._skip("no_keywords")
        payload: dict[str, object] = {
            "discovered": discovered_total,
            "source_counts": dict(source_counts),
            "reason": "degraded" if errors else "ok",
            "errors": errors,
        }
        if self.candidate_pipeline is not None:
            payload["enqueued"] = enqueued_total
            if enqueued_total > 0 and not self.candidate_evaluation_owned_by_coordinator:
                drain_result = await self.candidate_pipeline.drain_pending(
                    profile=profile,
                    batch_size=requested_limit,
                )
                payload.update(drain_result)
        return payload

    def remaining_budgets(self, *, per_run_budget: int | None = None) -> dict[str, int]:
        """Return runnable execution units by TikTok strategy.

        ``daily_*_budget == 0`` means no per-day cap, matching the YouTube
        producer style: every due run is bounded by the runtime deficit /
        ``discovery_limit`` passed in as ``per_run_budget``.
        """
        run_budget = max(1, int(per_run_budget or 10))
        configured = {
            "tiktok_feed": int(self.daily_feed_budget),
            "tiktok_search": int(self.daily_search_budget),
            "tiktok_tag": int(self.daily_tag_budget),
            "tiktok_user": int(self.daily_user_budget),
        }
        remaining: dict[str, int] = {}
        for strategy, budget in configured.items():
            if budget == 0:
                remaining[strategy] = run_budget
            elif budget < 0:
                remaining[strategy] = 0
            else:
                remaining[strategy] = max(0, budget - self.consumed_today(strategy))
        return remaining

    def consumed_today(self, strategy: str) -> int:
        """Return today's attempted execution units, including degraded batches."""
        self._ensure_ledger_table()
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        row = self.database.conn.execute(
            """
            SELECT COALESCE(SUM(units), 0)
            FROM tiktok_discovery_runs
            WHERE strategy = ? AND created_at >= ? AND reason IN ('ok', 'degraded')
            """,
            (strategy, today),
        ).fetchone()
        return int(row[0] if row is not None else 0)

    def record_strategy_run(
        self,
        strategy: str,
        *,
        units_used: int,
        discovered: int,
        reason: str,
    ) -> None:
        """Record one strategy execution in the daily budget ledger."""
        self._ensure_ledger_table()
        self.database.conn.execute(
            """
            INSERT INTO tiktok_discovery_runs(strategy, units, discovered, reason)
            VALUES (?, ?, ?, ?)
            """,
            (
                strategy,
                max(0, int(units_used)),
                max(0, int(discovered)),
                reason,
            ),
        )
        self.database.conn.commit()

    def _ensure_ledger_table(self) -> None:
        conn = self.database.conn
        if getattr(self, "_ledger_initialized_conn", None) is conn:
            return
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tiktok_discovery_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy TEXT NOT NULL,
                units INTEGER NOT NULL DEFAULT 0,
                discovered INTEGER NOT NULL DEFAULT 0,
                reason TEXT NOT NULL DEFAULT 'ok',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_tiktok_discovery_runs_strategy_created
                ON tiktok_discovery_runs(strategy, created_at)
            """
        )
        conn.commit()
        self._ledger_initialized_conn = conn

    def _stamp_run(self, discovered: int) -> None:
        """Record this round on the cadence floor.

        Productive rounds go to the shared ledger so the floor survives a
        restart; the in-process stamp stays as the fallback for producers
        constructed without a database.
        """
        record_producer_run(getattr(self, "database", None), "tiktok", int(discovered))
        self._last_run_at = datetime.now(UTC)

    def _is_due(self) -> bool:
        if self.min_interval_minutes <= 0:
            return True
        database = getattr(self, "database", None)
        if ledger_available(database):
            # Restart-surviving floor keyed on the last *productive* round.
            return not producer_ran_within(database, "tiktok", self.min_interval_minutes)
        if self._last_run_at is None:
            return True
        return datetime.now(UTC) - self._last_run_at >= timedelta(minutes=self.min_interval_minutes)

    def _candidate_pool_full(self) -> bool:
        return candidate_pool_full_for_source(
            self.candidate_pipeline, "tiktok", logger=logger, label="tiktok producer"
        )

    def _stamp_candidate_score_thresholds(self, items: list[Any], *, strategy: str) -> None:
        threshold = _TIKTOK_SCORE_THRESHOLDS.get(strategy, 0.60)
        for item in items:
            try:
                if float(getattr(item, "score_threshold", 0.0) or 0.0) > 0:
                    continue
                item.score_threshold = threshold
            except Exception:
                logger.debug("tiktok producer: failed to stamp score threshold", exc_info=True)

    def _skip(self, reason: str) -> dict[str, object]:
        if reason != self._last_skip_reason:
            logger.info("tiktok producer skip: reason=%s", reason)
        self._last_skip_reason = reason
        return {"discovered": 0, "reason": reason}
