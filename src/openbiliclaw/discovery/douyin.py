"""Reusable Douyin discovery orchestration.

This module keeps Douyin direct-cookie discovery usable from CLI,
runtime producers, tests, and future API endpoints without duplicating
strategy construction in each caller.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.discovery.strategies.douyin_direct import (
    DouyinDirectStrategy,
    SupportsDouyinDirectClient,
)

if TYPE_CHECKING:
    from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
    from openbiliclaw.soul.profile import SoulProfile


@dataclass(frozen=True)
class DouyinDiscoveryOptions:
    """Options for one Douyin direct discovery run."""

    limit: int = 30
    sources: tuple[str, ...] = ("search", "hot", "feed")
    keywords: tuple[str, ...] = ()
    # P1.8 yield provenance: ``keyword text → discovery_keywords.id`` for the
    # claimed search words in ``keywords``. Empty for legacy / non-planner runs;
    # search candidates produced by a mapped keyword carry its id for backfill.
    keyword_ids: dict[str, int] = field(default_factory=dict)
    creator_sec_uids: tuple[str, ...] = ()
    cache: bool = True
    evaluate: bool = True
    per_source_limit: int = 20
    keywords_per_run: int = 5
    date_preference: PublicationDatePreference | None = None
    # Unified keyword planner fetch path (P1.7): make the plugin-search client
    # raise ``DouyinBudgetExhausted`` on budget exhaustion so a claimed keyword
    # rolls back instead of being burned. Off → legacy behavior unchanged.
    raise_on_budget: bool = False


@dataclass(frozen=True)
class DouyinDiscoveryResult:
    """Result summary for a Douyin discovery run."""

    items: list[DiscoveredContent]
    cached: bool
    source_counts: dict[str, int]
    keyword_outcomes: dict[str, str] = field(default_factory=dict)
    source_outcomes: dict[str, str] = field(default_factory=dict)


class DouyinDiscoveryService:
    """Run Douyin direct discovery through a reusable service boundary."""

    def __init__(
        self,
        *,
        client: SupportsDouyinDirectClient,
        discovery_engine: Any | None = None,
        llm_service: Any | None = None,
        concurrency: Any | None = None,
        database: Any | None = None,
    ) -> None:
        self._client = client
        self._discovery_engine = discovery_engine
        self._llm_service = llm_service
        self._concurrency = concurrency
        self._database = database

    async def discover(
        self,
        profile: SoulProfile,
        options: DouyinDiscoveryOptions | None = None,
    ) -> DouyinDiscoveryResult:
        """Run one Douyin discovery cycle."""
        opts = options or DouyinDiscoveryOptions()
        limit = max(1, opts.limit)
        strategy = self._build_strategy(opts)

        if opts.cache and self._discovery_engine is not None:
            from openbiliclaw.llm.task_options import call_accepts_keyword

            discover_fn = self._discovery_engine.discover
            if call_accepts_keyword(discover_fn, "ephemeral_strategies"):
                raw_items = await discover_fn(
                    profile,
                    strategies=[strategy.name],
                    limit=limit,
                    ephemeral_strategies=[strategy],
                )
            else:
                raw_items = await discover_fn(
                    profile,
                    strategies=[strategy.name],
                    limit=limit,
                )
            items = _douyin_items(raw_items)
            return DouyinDiscoveryResult(
                items=items,
                cached=True,
                source_counts=_source_counts(items),
                keyword_outcomes=_strategy_outcomes(strategy, "keyword_outcomes"),
                source_outcomes=_strategy_outcomes(strategy, "source_outcomes"),
            )

        items = await strategy.discover(profile, limit=limit)
        return DouyinDiscoveryResult(
            items=items,
            cached=False,
            source_counts=_source_counts(items),
            keyword_outcomes=_strategy_outcomes(strategy, "keyword_outcomes"),
            source_outcomes=_strategy_outcomes(strategy, "source_outcomes"),
        )

    def _build_strategy(self, opts: DouyinDiscoveryOptions) -> DouyinDirectStrategy:
        llm_service = self._llm_service
        concurrency = self._concurrency
        database = self._database
        if self._discovery_engine is not None:
            llm_service = llm_service or getattr(self._discovery_engine, "_llm_service", None)
            concurrency = concurrency or getattr(self._discovery_engine, "_concurrency", None)
            database = database or getattr(self._discovery_engine, "_database", None)

        return DouyinDirectStrategy(
            client=self._client,
            llm_service=llm_service,
            concurrency=concurrency,
            database=database,
            sources=opts.sources,
            seed_keywords=opts.keywords,
            seed_keyword_ids=dict(opts.keyword_ids),
            creator_sec_uids=opts.creator_sec_uids,
            keywords_per_run=max(1, opts.keywords_per_run),
            per_source_limit=max(1, opts.per_source_limit),
            llm_evaluation=opts.evaluate,
            date_preference=opts.date_preference,
        )


def split_csv_values(values: list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    """Split repeated CLI/env values that may contain comma-separated entries."""
    if not values:
        return ()
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        for part in str(value).split(","):
            token = part.strip()
            if not token or token in seen:
                continue
            seen.add(token)
            result.append(token)
    return tuple(result)


def _source_counts(items: list[DiscoveredContent]) -> dict[str, int]:
    counts = Counter(str(item.source_strategy or "douyin_direct") for item in items)
    return dict(counts)


def _douyin_items(raw_items: list[Any]) -> list[DiscoveredContent]:
    return [
        item
        for item in raw_items
        if isinstance(item, DiscoveredContent) and item.source_platform == "douyin"
    ]


def _strategy_outcomes(strategy: DouyinDirectStrategy, key: str) -> dict[str, str]:
    raw = strategy.last_intermediates.get(key, {})
    if not isinstance(raw, dict):
        return {}
    outcomes: dict[str, str] = {}
    for name, value in raw.items():
        normalized_name = str(name).strip()
        normalized_value = str(value).strip().lower()
        if normalized_name and normalized_value:
            outcomes[normalized_name] = normalized_value
    return outcomes
