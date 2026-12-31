"""Background task registry for cancel-on-hot-reload.

The runtime spawns many ``asyncio.create_task(...)`` calls for detached
fire-and-forget work — per-strategy precompute, prewarm helpers,
per-event triggers, manual refresh handles. When config changes at
runtime (``RuntimeContext.rebuild_from_config``), only the top-level
loop tasks were previously cancelled; detached tasks kept running with
references to the OLD runtime object, competing with the freshly built
runtime for SQLite writes and LLM tokens for many seconds after rebuild.

``BackgroundTaskRegistry`` is the single chokepoint every detached task
should flow through. ``cancel_all`` is awaited at the very top of
``rebuild_from_config``. Cancellation has a strict grace deadline; a broken
third-party coroutine that suppresses cancellation remains owned/tracked for a
later cleanup attempt instead of hanging hot reload or becoming an orphan.

Backward compatibility note: every caller that previously used
``asyncio.create_task`` directly continues to work unmodified — the
registry is wired in optionally, and code paths that don't have one
fall back to bare ``create_task`` exactly as before. This keeps the
existing test suite green without forcing every test fixture to inject
a registry.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

logger = logging.getLogger(__name__)


_T = TypeVar("_T")


async def finish_thread_work(
    operation: Coroutine[Any, Any, _T], *, on_cancel: Callable[[_T], None] | None = None
) -> _T:
    """Drain a thread operation before cancellation releases its owner's lock.

    If a worker acquired a resource, return it off-loop even when the caller
    was cancelled before receiving the result.
    """
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            result = await task
            if on_cancel is not None:
                await asyncio.to_thread(on_cancel, result)
        except Exception:
            # A late worker failure must not turn shutdown into a normal retry.
            logger.warning("Thread operation failed during cancellation", exc_info=True)
        raise


class BackgroundTaskRegistry:
    """Tracks asyncio.create_task spawns so hot reload can cancel them.

    Every detached task that the runtime spawns (precompute, prewarm,
    per-event trigger, refresh-loop ticks) should pass through
    ``track`` instead of bare ``asyncio.create_task``. On ``cancel_all``, the
    registry cancels every still-running task and waits only for the configured
    grace period. Non-cooperative tasks remain tracked so callers never mistake
    them for safely stopped work.
    """

    def __init__(self) -> None:
        self._tasks: dict[asyncio.Task[Any], str] = {}

    def track(self, name: str, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Wrap ``asyncio.create_task`` and remember the resulting task.

        Tasks self-untrack on completion via ``add_done_callback`` so the
        registry doesn't grow unbounded across a long-running daemon.
        """
        task = asyncio.create_task(coro, name=name)
        self._tasks[task] = name

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            self._tasks.pop(done_task, None)
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.warning("tracked background task %r failed: %s", name, exc, exc_info=exc)

        task.add_done_callback(_on_done)
        return task

    async def cancel_all(
        self, *, grace_seconds: float = 1.5, exclude: frozenset[str] = frozenset()
    ) -> int:
        """Cancel tracked tasks and wait up to ``grace_seconds`` for cleanup.

        ``exclude`` is a set of task names to leave running (and still tracked)
        — used so a config-driven rebuild doesn't kill the guided-init task
        (gui-init spec §5c). Returns the number of tasks actually cancelled.
        """
        current_task = asyncio.current_task()
        tasks = [
            t for t, name in self._tasks.items() if name not in exclude and t is not current_task
        ]
        current_loop = asyncio.get_running_loop()
        waitable: list[asyncio.Task[Any]] = []
        done: set[asyncio.Task[Any]] = {task for task in tasks if task.done()}
        foreign_pending: set[asyncio.Task[Any]] = set()
        for task in tasks:
            if task.done():
                continue
            if task.get_loop() is not current_loop:
                foreign_pending.add(task)
                continue
            task.cancel()
            waitable.append(task)
        pending: set[asyncio.Task[Any]] = set()
        if waitable:
            settled, pending = await asyncio.wait(waitable, timeout=max(0.0, grace_seconds))
            done.update(settled)
        for task in done:
            with contextlib.suppress(BaseException):
                task.result()
        if pending or foreign_pending:
            logger.warning(
                "%d background task(s) did not exit within %.1fs of cancel",
                len(pending) + len(foreign_pending),
                grace_seconds,
            )
        # Completed tasks can be dropped immediately. A coroutine that ignored
        # cancellation stays registered so a later shutdown/reload can retry;
        # forgetting it would create an unowned task that can compete forever.
        for task in tasks:
            if task.done():
                self._tasks.pop(task, None)
        return len(tasks)

    async def cancel(self, name: str, *, grace_seconds: float = 1.5) -> int:
        """Cancel every tracked task with the given ``name``. Returns the count.

        Used to stop a single named background task (e.g. ``guided_init``)
        without touching the rest (gui-init spec §5f).
        """
        current_task = asyncio.current_task()
        tasks = [t for t, n in self._tasks.items() if n == name and t is not current_task]
        current_loop = asyncio.get_running_loop()
        waitable: list[asyncio.Task[Any]] = []
        done: set[asyncio.Task[Any]] = {task for task in tasks if task.done()}
        foreign_pending: set[asyncio.Task[Any]] = set()
        for task in tasks:
            if task.done():
                continue
            if task.get_loop() is not current_loop:
                foreign_pending.add(task)
                continue
            task.cancel()
            waitable.append(task)
        pending: set[asyncio.Task[Any]] = set()
        if waitable:
            settled, pending = await asyncio.wait(waitable, timeout=max(0.0, grace_seconds))
            done.update(settled)
        for task in done:
            with contextlib.suppress(BaseException):
                task.result()
        if pending or foreign_pending:
            logger.warning("task %r did not exit within %.1fs of cancel", name, grace_seconds)
        for task in tasks:
            if task.done():
                self._tasks.pop(task, None)
        return len(tasks)

    def stats(self) -> dict[str, int]:
        """Diagnostic: live task counts grouped by name prefix.

        The prefix is everything up to the first ``.`` in the task name
        (e.g. ``"precompute_pool_copy"`` → ``"precompute_pool_copy"``,
        ``"refresh.manual"`` → ``"refresh"``). Tasks created without
        a name fall under ``"unknown"``.
        """
        counts: dict[str, int] = {}
        for name in self._tasks.values():
            key = name.split(".", 1)[0] if name else "unknown"
            counts[key] = counts.get(key, 0) + 1
        return counts
