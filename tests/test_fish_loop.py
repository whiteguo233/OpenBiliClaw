"""The scheduler resolves the current engine and gates discovery before I/O."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

import pytest

from openbiliclaw.fish.config import FishConfig, save_fish_config
from openbiliclaw.fish.engine import run_fish_loop
from openbiliclaw.fish.plan import FishPlanStore
from tests.test_fish_engine import NOW, _build, _candidate, _plan


async def _one_tick(tmp_path: Any, engine: Any, calls: list[str], tick: Any) -> str:
    done = asyncio.Event()
    result = ""
    original = engine.run_once

    async def observe(**kwargs: Any) -> Any:
        nonlocal result
        outcome = await original(**kwargs)
        calls.append("run")
        result = outcome.status
        done.set()
        return outcome

    engine.run_once = observe

    def resolve(path: Any) -> Any:
        assert path == tmp_path
        calls.append("resolve")
        return engine

    task = asyncio.create_task(
        run_fish_loop(
            resolve, data_dir=lambda: tmp_path, interval_seconds=3600, discovery_tick=tick
        )
    )
    try:
        await asyncio.wait_for(done.wait(), timeout=3)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    return result


@pytest.mark.parametrize("failure", [False, True])
async def test_discovery_precedes_action_and_failure_can_use_the_pool(tmp_path, failure) -> None:
    engine, client, llm, _ = _build(tmp_path, config=FishConfig(enabled=True, dry_run=False))
    calls: list[str] = []

    async def tick() -> None:
        calls.append("discover")
        if failure:
            raise RuntimeError("unavailable")

    assert await _one_tick(tmp_path, engine, calls, tick) == "published"
    assert calls == ["resolve", "discover", "run"]
    assert len(client.posts) == 1
    assert llm.calls[-1]["caller"] == "fish.comment_reply"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("llm", "llm_unavailable"),
        ("quota", "daily_limit"),
        ("same_account", "account_not_isolated"),
        ("pending", "published"),
        ("damaged", "ledger_unavailable"),
        ("cooldown", "failure_cooldown"),
    ],
)
async def test_a_blocked_or_already_planned_turn_never_scans_comments(
    tmp_path, reason, expected
) -> None:
    plans = FishPlanStore(tmp_path)
    config = FishConfig(enabled=True, dry_run=False, daily_limit=0 if reason == "quota" else 3)
    engine, client, _, store = _build(
        tmp_path,
        config=config,
        main_mid=222 if reason == "same_account" else 111,
        plan_store=plans,
    )
    if reason == "llm":
        engine._llm = None
    if reason == "pending":
        plans.enqueue(_plan(bvid=_candidate().bvid))
    if reason == "damaged":
        store.ledger_path.write_bytes(b"truncated\xff")
    if reason == "cooldown":
        for _ in range(3):
            store.append({"status": "failed", "ts": NOW.isoformat()})
    calls: list[str] = []

    async def tick() -> None:
        calls.append("discover")

    assert await _one_tick(tmp_path, engine, calls, tick) == expected
    assert calls == ["resolve", "run"]
    assert client.fetch_calls == []


@pytest.mark.parametrize(("enabled", "dry_run"), [(False, False), (True, True)])
async def test_the_loop_is_inert_without_saved_write_permission(tmp_path, enabled, dry_run) -> None:
    save_fish_config(tmp_path, FishConfig(enabled=enabled, dry_run=dry_run))
    calls: list[str] = []

    def resolve(_path: Any) -> Any:
        calls.append("resolve")

    task = asyncio.create_task(run_fish_loop(resolve, data_dir=tmp_path))
    await asyncio.sleep(0.01)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    assert calls == []
