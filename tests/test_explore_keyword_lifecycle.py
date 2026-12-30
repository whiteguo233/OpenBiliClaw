"""Planner keywords follow the searches actually attempted by exploration."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx
import pytest

from openbiliclaw.config import DiscoveryConfig
from openbiliclaw.discovery.engine import DiscoveryConcurrencyController
from openbiliclaw.discovery.strategies.explore import ExploreStrategy
from openbiliclaw.runtime.keyword_fetch import KeywordFetchCoordinator
from openbiliclaw.soul.profile import SoulProfile
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def queue(tmp_path: Path) -> Iterator[Database]:
    db = Database(tmp_path / "explore.db")
    db.initialize()
    try:
        db.insert_pending_keywords(
            "bilibili", ["观鸟", "蓝染", "音景"], "d", keyword_kind="explore"
        )
        yield db
    finally:
        db.close()


class _Client:
    def __init__(self, interruption: str = "cooldown") -> None:
        self.calls: list[str] = []
        self.cooling = False
        self.interruption = interruption

    def search_cooldown_remaining(self) -> float:
        return 60.0 if self.cooling else 0.0

    async def complete_structured_task(self, **kwargs: object) -> object:
        pytest.fail("planner exploration must not call the model again")

    async def search(self, keyword: str, **kwargs: object) -> list[dict[str, object]]:
        self.calls.append(keyword)
        if keyword == "蓝染" and self.interruption:
            if self.interruption == "cancel":
                raise asyncio.CancelledError
            if self.interruption == "timeout":
                raise TimeoutError
            if self.interruption == "wrapped":
                raise RuntimeError("search") from httpx.ReadTimeout("offline")
            if self.interruption == "error":
                raise ValueError("invalid")
            self.cooling = self.interruption == "cooldown"
            return []
        return [{"title": keyword, "bvid": f"BV{len(self.calls)}"}]


def _strategy(db: Database, client: _Client) -> ExploreStrategy:
    return ExploreStrategy(
        llm_service=client,
        bilibili_client=client,
        llm_evaluation=False,
        keyword_fetch=KeywordFetchCoordinator(
            database=db, discovery_config=DiscoveryConfig(unified_keyword_planner_enabled=True)
        ),
    )


def _states(db: Database) -> list[tuple[str, int]]:
    return [
        (row["status"], row["attempts"])
        for row in db.conn.execute("SELECT status, attempts FROM discovery_keywords ORDER BY id")
    ]


async def test_cooldown_preserves_blocked_and_unsent_words_for_the_next_round(
    queue: Database,
) -> None:
    client = _Client()
    strategy = _strategy(queue, client)
    results = await strategy.discover(SoulProfile())
    assert client.calls == ["观鸟", "蓝染"]
    assert [item.title for item in results] == ["观鸟"]
    assert _states(queue) == [("used", 0), ("pending", 0), ("pending", 0)]

    await strategy.discover(SoulProfile())
    assert client.calls == ["观鸟", "蓝染"]
    client.cooling = False
    client.interruption = ""
    resumed = await strategy.discover(SoulProfile())
    assert [item.title for item in resumed] == ["蓝染", "音景"]
    assert client.calls == ["观鸟", "蓝染", "蓝染", "音景"]
    assert _states(queue) == [("used", 0)] * 3


async def test_cancel_releases_incomplete_queries_without_retrying_completed_ones(
    queue: Database,
) -> None:
    client = _Client("cancel")
    with pytest.raises(asyncio.CancelledError):
        await _strategy(queue, client).discover(SoulProfile())
    assert client.calls == ["观鸟", "蓝染"]
    assert _states(queue) == [("used", 0), ("pending", 0), ("pending", 0)]


@pytest.mark.parametrize(
    ("interruption", "middle"),
    [
        ("timeout", ("pending", 0)),
        ("wrapped", ("pending", 0)),
        ("empty", ("failed", 1)),
        ("error", ("failed", 1)),
    ],
)
async def test_only_completed_failures_burn_an_exploration_word(
    queue: Database, interruption: str, middle: tuple[str, int]
) -> None:
    client = _Client(interruption)
    results = await _strategy(queue, client).discover(SoulProfile())
    assert client.calls == ["观鸟", "蓝染", "音景"]
    assert [item.title for item in results] == ["观鸟", "音景"]
    assert _states(queue) == [("used", 0), middle, ("used", 0)]


@pytest.mark.parametrize(("domains", "queries", "limit"), [(0, 3, 5), (3, 0, 5), (2, 1, 0)])
async def test_zero_demand_does_not_spend_a_keyword(
    queue: Database, domains: int, queries: int, limit: int
) -> None:
    client = _Client()
    strategy = _strategy(queue, client)
    strategy.max_domains = domains
    strategy.queries_per_domain = queries
    assert await strategy.discover(SoulProfile(), limit=limit) == []
    assert client.calls == []
    assert _states(queue) == [("pending", 0)] * 3


async def test_explore_claims_only_the_available_search_budget(queue: Database) -> None:
    client = _Client()
    strategy = _strategy(queue, client)
    strategy.concurrency = DiscoveryConcurrencyController(search_budget_total=3)
    await strategy.discover(SoulProfile())
    assert strategy.last_intermediates["queries"] == ["观鸟"]
    assert client.calls == ["观鸟"]
    assert _states(queue) == [("used", 0), ("pending", 0), ("pending", 0)]
