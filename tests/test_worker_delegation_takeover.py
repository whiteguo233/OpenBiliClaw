"""Regression tests for delegated background-loop ownership and takeover.

Background: on 2026-10-15 a Windows desktop install stopped refreshing content.
The API had delegated every periodic loop to child workers, and the full worker
— spawned *with* ``OPENBILICLAW_FULL_WORKER=1`` — read that same flag to decide
whether it should start the loops, concluded "delegated", and started none.
The discovery/pool refresh loop then ran in no process for 23 days while the
API kept logging ``External full worker active``.

Two invariants keep that failure mode from coming back:

* loop ownership is passed in explicitly by the process that owns the loop,
  never inferred from the delegation flag inside the delegatee;
* the API re-checks that the delegated owner is actually heartbeating and
  takes the loop back if it is not.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.api.app import (
    _delegated_loop_takeover_loop,
    _schedule_delegated_loop_takeover,
    _take_over_delegated_loops,
)
from openbiliclaw.api.runtime_context import RuntimeContext
from openbiliclaw.config import Config

if TYPE_CHECKING:
    from pathlib import Path


class _RecordingLoop:
    """``run_forever`` stand-in that records how many times it was started."""

    def __init__(self) -> None:
        self.started = 0

    async def run_forever(self) -> None:
        self.started += 1
        await asyncio.sleep(3600)


def _context(tmp_path: Path, *, refresh: Any, sync: Any) -> RuntimeContext:
    cfg = Config()
    cfg.scheduler.enabled = False
    cfg.data_dir = str(tmp_path)
    return RuntimeContext(
        config=cfg,
        memory_manager=SimpleNamespace(),
        runtime_controller=refresh,
        account_sync_service=sync,
        auto_update_service=SimpleNamespace(),
        soul_engine=None,
        recommendation_engine=None,
    )


def _write_status(data_path: Path, filename: str, *, age_seconds: float) -> None:
    runtime_dir = data_path / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / filename).write_text(
        json.dumps(
            {
                "mode": "full",
                "pid": 1234,
                "started_at": time.time() - age_seconds,
                "heartbeat_at": time.time() - age_seconds,
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.asyncio
async def test_explicit_ownership_starts_refresh_loop_despite_delegation_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The full worker must be able to start loops it is delegated *to* run."""

    monkeypatch.setenv("OPENBILICLAW_FULL_WORKER", "1")
    refresh = _RecordingLoop()
    sync = _RecordingLoop()
    ctx = _context(tmp_path, refresh=refresh, sync=sync)
    app = SimpleNamespace(state=SimpleNamespace())

    await ctx.restart_background_tasks(
        app,
        start_refresh_controller=True,
        start_account_sync=True,
    )

    assert app.state.refresh_task is not None
    assert app.state.account_sync_task is not None
    await asyncio.sleep(0)
    assert refresh.started == 1
    assert sync.started == 1


@pytest.mark.asyncio
async def test_delegation_flag_still_skips_loops_when_ownership_is_unspecified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API must keep deferring when it says nothing about ownership."""

    monkeypatch.setenv("OPENBILICLAW_FULL_WORKER", "1")
    refresh = _RecordingLoop()
    sync = _RecordingLoop()
    ctx = _context(tmp_path, refresh=refresh, sync=sync)
    app = SimpleNamespace(state=SimpleNamespace())

    await ctx.restart_background_tasks(app)

    assert app.state.refresh_task is None
    assert app.state.account_sync_task is None
    await asyncio.sleep(0)
    assert refresh.started == 0
    assert sync.started == 0


@pytest.mark.asyncio
async def test_single_process_mode_starts_both_loops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENBILICLAW_FULL_WORKER", raising=False)
    monkeypatch.delenv("OPENBILICLAW_WORKER", raising=False)
    refresh = _RecordingLoop()
    sync = _RecordingLoop()
    ctx = _context(tmp_path, refresh=refresh, sync=sync)
    app = SimpleNamespace(state=SimpleNamespace())

    await ctx.restart_background_tasks(app)

    await asyncio.sleep(0)
    assert refresh.started == 1
    assert sync.started == 1


@pytest.mark.asyncio
async def test_delegated_owner_health_flags_stale_heartbeats(tmp_path: Path) -> None:
    """A worker that never reported, or stopped heartbeating, is not alive."""

    ctx = _context(tmp_path, refresh=_RecordingLoop(), sync=_RecordingLoop())

    # No status file at all: the owner never reported. The 10-minute grace
    # period in app.py is what protects a slow cold start, not this probe.
    assert ctx.delegated_owner_health() == {"refresh": False, "account_sync": False}

    _write_status(tmp_path, "discovery_worker_status.json", age_seconds=1)
    _write_status(tmp_path, "worker_status.json", age_seconds=1)
    assert ctx.delegated_owner_health() == {"refresh": True, "account_sync": True}

    _write_status(tmp_path, "discovery_worker_status.json", age_seconds=3600)
    assert ctx.delegated_owner_health() == {"refresh": False, "account_sync": True}

    # A single old heartbeat must not count twice when handing back.
    _write_status(tmp_path, "discovery_worker_status.json", age_seconds=65)
    assert ctx.delegated_owner_health()["refresh"] is True
    assert ctx.delegated_owner_health(recovering=frozenset({"refresh"}))["refresh"] is False


def test_unreadable_heartbeat_does_not_change_loop_ownership(tmp_path: Path) -> None:
    """A sharing violation is not evidence that a worker started or stopped."""
    ctx = _context(tmp_path, refresh=_RecordingLoop(), sync=_RecordingLoop())
    # Reading a directory as a file reliably raises OSError even as root.
    (tmp_path / "runtime" / "discovery_worker_status.json").mkdir(parents=True)
    assert ctx.delegated_owner_health() == {"refresh": True, "account_sync": False}
    assert ctx.delegated_owner_health(recovering=frozenset({"refresh"}))["refresh"] is False


@pytest.mark.asyncio
async def test_takeover_starts_only_the_loops_whose_owner_is_dead(tmp_path: Path) -> None:
    refresh = _RecordingLoop()
    sync = _RecordingLoop()
    ctx = _context(tmp_path, refresh=refresh, sync=sync)
    app = SimpleNamespace(state=SimpleNamespace())
    for _ in range(2):
        await _take_over_delegated_loops(ctx, app, {"refresh": False, "account_sync": True})
    await asyncio.sleep(0)
    assert refresh.started == 1
    assert sync.started == 0
    assert app.state.delegated_takeover_active is True
    assert ctx.task_registry.stats() == {"refresh_loop": 1}
    await ctx.task_registry.cancel_all()


@pytest.mark.asyncio
async def test_takeover_watches_for_recovery_and_new_outages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each loop returns independently after two consecutive healthy probes."""
    refresh = _RecordingLoop()
    sync = _RecordingLoop()
    ctx = _context(tmp_path, refresh=refresh, sync=sync)
    app = SimpleNamespace(state=SimpleNamespace())
    samples = iter(
        [
            (True, True),
            (False, True),
            (True, False),
            None,  # A failed probe breaks the recovery streak, not the watchdog.
            (True, False),
            (True, False),
            (False, True),
            (False, True),
            (True, True),
            (True, True),
        ]
    )
    ownership: list[set[str]] = []

    def probe(*, recovering: frozenset[str]) -> dict[str, bool]:
        ownership.append(set(recovering))
        try:
            sample = next(samples)
        except StopIteration:
            raise asyncio.CancelledError from None
        if sample is None:
            raise OSError("transient heartbeat probe failure")
        return {"refresh": sample[0], "account_sync": sample[1]}

    monkeypatch.setattr(ctx, "delegated_owner_health", probe)
    monkeypatch.setattr("openbiliclaw.api.app._DELEGATED_TAKEOVER_POLL_SECONDS", 0.0)
    # Grace is anchored to process start even if a reload just built this watchdog.
    monkeypatch.setattr("openbiliclaw.api.app._DELEGATED_TAKEOVER_GRACE_SECONDS", 600.0)
    monkeypatch.setattr(
        "openbiliclaw.api.app._DELEGATED_OWNER_GRACE_STARTED_AT",
        time.monotonic() - 10_000.0,
    )
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(_delegated_loop_takeover_loop(ctx, app), timeout=3)
    assert ownership == [
        set(),
        set(),
        {"refresh"},
        {"refresh", "account_sync"},
        {"refresh", "account_sync"},
        {"refresh", "account_sync"},
        {"account_sync"},
        {"refresh", "account_sync"},
        {"refresh"},
        {"refresh"},
        set(),
    ]
    assert refresh.started == 2
    assert sync.started == 1
    assert app.state.delegated_takeover_active is False
    assert app.state.refresh_task is app.state.account_sync_task is None
    assert not ctx.task_registry.stats()


@pytest.mark.asyncio
async def test_takeover_waits_for_cold_start_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = _context(tmp_path, refresh=_RecordingLoop(), sync=_RecordingLoop())
    slept: list[float] = []

    async def stop_after_grace(seconds: float) -> None:
        slept.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_grace)
    monkeypatch.setattr("openbiliclaw.api.app._DELEGATED_OWNER_GRACE_STARTED_AT", time.monotonic())
    with pytest.raises(asyncio.CancelledError):
        await _delegated_loop_takeover_loop(ctx, SimpleNamespace(state=SimpleNamespace()))
    assert 590 <= slept[0] <= 600


@pytest.mark.asyncio
async def test_takeover_watchdog_is_scheduled_once(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[str] = []

    class _Registry:
        def track(self, name: str, awaitable: Any) -> asyncio.Task[Any]:
            created.append(name)
            return asyncio.ensure_future(awaitable)

    class _FakeContext:
        task_registry = _Registry()

    app = SimpleNamespace(state=SimpleNamespace())
    ctx = _FakeContext()

    _schedule_delegated_loop_takeover(ctx, app)
    _schedule_delegated_loop_takeover(ctx, app)

    assert created == ["delegated_loop_takeover"]

    task = app.state.delegated_takeover_task
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
