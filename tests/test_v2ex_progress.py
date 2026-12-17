"""Progressive V2EX discovery, observed through independent SQLite readers."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.discovery.candidate_pipeline import DiscoveryCandidatePipeline
from openbiliclaw.runtime.v2ex_producer import V2EXDiscoveryProducer
from openbiliclaw.sources.v2ex_client import V2EXAPIError, V2EXPage
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


def _topic(n: int, node: str = "programmer", author: str = "") -> dict[str, Any]:
    return {
        "id": n,
        "title": f"topic {n}",
        "content": f"content {n}",
        "member": {"username": author or f"member-{n}"},
        "node": {"name": node},
    }


class _Soul:
    async def get_profile(self) -> dict[str, object]:
        return {"preferences": {"v2ex_nodes": ["programmer"]}}


class _SlowTab:
    def __init__(self, outcome: str) -> None:
        self.outcome = outcome
        self.waiting = asyncio.Event()
        self.resume = asyncio.Event()

    async def get_node_topics(self, node: str, **kw: Any) -> V2EXPage:
        rows = [_topic(i, node) for i in range(1, 5)]
        return V2EXPage(rows, len(rows), int(kw["limit"]), 0)

    async def get_tab(self, tab: str, **kw: Any) -> V2EXPage:
        self.waiting.set()
        await self.resume.wait()
        if self.outcome in ("network_error", "rate_limited"):
            raise V2EXAPIError(self.outcome, "later mode unavailable")
        rows = [_topic(1), _topic(11)] if self.outcome == "ok" else []
        return V2EXPage(rows, len(rows), int(kw["limit"]), 0)


@pytest.mark.parametrize("outcome", ["ok", "empty", "network_error", "rate_limited", "cancel"])
async def test_node_candidates_visible_before_tab_ends(tmp_path: Path, outcome: str) -> None:
    path = tmp_path / "progress.db"
    with closing(Database(path)) as db, closing(sqlite3.connect(path)) as reader:
        db.initialize()
        client = _SlowTab(outcome)
        notices: list[int] = []
        pipe = DiscoveryCandidatePipeline(
            database=db, discovery_engine=None, on_candidates_enqueued=notices.append
        )
        producer = V2EXDiscoveryProducer(
            database=db,
            client=client,
            soul_engine=_Soul(),
            enabled=True,
            source_modes=("node", "tab"),
            tab_modes=("tech",),
            candidate_pipeline=pipe,
            candidate_evaluation_owned_by_coordinator=True,
        )

        def rows() -> list[tuple[str, str, str]]:
            return reader.execute(
                "SELECT content_id,source_strategy,status FROM discovery_candidates "
                "WHERE source_platform='v2ex' ORDER BY id"
            ).fetchall()

        def ledger() -> list[tuple[str, int, int]]:
            return reader.execute(
                "SELECT mode,discovered,units FROM v2ex_discovery_runs ORDER BY id"
            ).fetchall()

        task = asyncio.create_task(producer.produce_if_due(limit=10))
        try:
            await asyncio.wait_for(client.waiting.wait(), 2)
            assert not task.done()
            assert rows() == [
                ("1", "v2ex-node", "pending_eval"),
                ("2", "v2ex-node", "pending_eval"),
            ]
            assert ledger() == [("node", 2, 2)]
            assert sum(notices) == 2
            if outcome == "cancel":
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                client.resume.set()
                result = await asyncio.wait_for(task, 2)
                assert result["enqueued"] == result["discovered"] == 3
                assert result["reason"] == (
                    "partial" if outcome in ("network_error", "rate_limited") else "ok"
                )
                if outcome == "rate_limited":
                    assert (await producer.produce_if_due(force=True))["reason"] == "rate_limited"
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert len(rows()) == sum(notices) == 3
        assert rows()[-1] == (
            ("11", "v2ex-tab", "pending_eval")
            if outcome == "ok"
            else ("3", "v2ex-node", "pending_eval")
        )
        if outcome == "ok":
            assert ledger() == [("node", 2, 2), ("tab", 1, 1)]
        else:
            assert ledger() == [("node", 3, 3)] + ([] if outcome == "cancel" else [("tab", 0, 0)])
        assert (await producer.produce_if_due())["reason"] in ("throttled", "rate_limited")


class _Repeats:
    async def get_hot(self, **kw: Any) -> V2EXPage:
        rows = [
            _topic(1, "one", "Same"),
            _topic(2, "two", "same"),
            _topic(3, "promotions"),
            _topic(4, "jobs"),
            _topic(5, "news"),
        ]
        return V2EXPage(rows, len(rows), int(kw["limit"]), 0)

    async def get_latest(self, **kw: Any) -> V2EXPage:
        rows = [
            _topic(5, "news"),
            _topic(6, "another", "SAME"),
            _topic(7, "deals"),
            _topic(8, "tech"),
            _topic(9, "sandbox"),
        ]
        return V2EXPage(rows, len(rows), int(kw["limit"]), 0)


async def test_admission_keeps_distinct_slots_and_charges_only_new_rows(tmp_path: Path) -> None:
    with closing(Database(tmp_path / "distinct.db")) as db:
        db.initialize()
        pipe = DiscoveryCandidatePipeline(database=db, discovery_engine=None)
        producer = V2EXDiscoveryProducer(
            database=db,
            client=_Repeats(),
            soul_engine=_Soul(),
            enabled=True,
            source_modes=("hot", "latest"),
            candidate_pipeline=pipe,
            candidate_evaluation_owned_by_coordinator=True,
            min_interval_minutes=0,
        )
        first = await producer.produce_if_due(limit=10)
        assert first["discovered"] == first["enqueued"] == 6
        assert first["source_counts"] == {"v2ex-hot": 3, "v2ex-latest": 3}
        saved = dict(
            db.conn.execute("SELECT content_id, source_strategy FROM discovery_candidates")
        )
        assert saved == {
            "1": "v2ex-hot",
            "3": "v2ex-hot",
            "5": "v2ex-hot",
            "6": "v2ex-latest",
            "7": "v2ex-latest",
            "8": "v2ex-latest",
        }
        second = await producer.produce_if_due(limit=10)
        # Once the best unseen items are exhausted, seeing them in a
        # different order must not re-charge them. The second pass may
        # supply previously unselected items held back by diversity caps.
        assert second["enqueued"] == 2
        third = await producer.produce_if_due(limit=10)
        assert third["enqueued"] == 0
        assert db.conn.execute("SELECT COUNT(*) FROM discovery_candidates").fetchone()[0] == 8
        assert producer.consumed_today("hot") == 5
        assert producer.consumed_today("latest") == 3
        assert db.conn.execute("SELECT COUNT(*) FROM v2ex_discovery_runs").fetchone()[0] == 6


class _Overlap(_SlowTab):
    async def get_hot(self, **kw: Any) -> V2EXPage:
        return V2EXPage([_topic(1), _topic(2)], 2, int(kw["limit"]), 0)


async def test_previous_hot_overlap_does_not_starve_early_node_share(tmp_path: Path) -> None:
    path = tmp_path / "overlap.db"
    with closing(Database(path)) as db, closing(sqlite3.connect(path)) as reader:
        db.initialize()
        client = _Overlap("ok")
        producer = V2EXDiscoveryProducer(
            database=db,
            client=client,
            soul_engine=_Soul(),
            enabled=True,
            source_modes=("hot",),
            tab_modes=("tech",),
            candidate_pipeline=DiscoveryCandidatePipeline(database=db, discovery_engine=None),
            candidate_evaluation_owned_by_coordinator=True,
            min_interval_minutes=0,
        )
        assert (await producer.produce_if_due(limit=10))["enqueued"] == 2
        producer.source_modes = ("node", "tab")
        task = asyncio.create_task(producer.produce_if_due(limit=10))
        try:
            await asyncio.wait_for(client.waiting.wait(), 2)
            assert reader.execute(
                "SELECT content_id,source_strategy FROM discovery_candidates ORDER BY id"
            ).fetchall() == [
                ("1", "v2ex-hot"),
                ("2", "v2ex-hot"),
                ("3", "v2ex-node"),
                ("4", "v2ex-node"),
            ]
        finally:
            client.resume.set()
            result = await asyncio.wait_for(task, 2)
        assert result["enqueued"] == 3
        assert producer.consumed_today("node") == 2
        assert producer.consumed_today("tab") == 1
