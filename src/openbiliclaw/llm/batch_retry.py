"""Bounded retry ordering for sequential structured-output batch workers."""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from collections.abc import Iterator

_T = TypeVar("_T")


class BatchRetryQueue(Generic[_T]):
    """Reserve request slots breadth first, retrying only unresolved members.

    Each worker owns its queue and performs its own I/O. Scheduling one half
    cannot spend the other half's slot, even if all its descendants fail.
    """

    def __init__(self, batch: list[_T], *, max_depth: int, max_extra_requests: int) -> None:
        self._pending: deque[tuple[list[_T], int]] = deque([(batch, 0)])
        self._max_depth = max_depth
        self._remaining = max(0, int(max_extra_requests))

    def __iter__(self) -> Iterator[tuple[list[_T], int]]:
        """Yield each request and its split depth, including any queued retries."""
        while self._pending:
            yield self._pending.popleft()

    def retry_slots(self, *, request_size: int, depth: int) -> int:
        """Return how many smaller requests could be queued now, without reserving any."""
        if request_size <= 1 or depth >= self._max_depth:
            return 0
        return min(2, self._remaining)

    def retry_missing(
        self,
        missing: list[_T],
        *,
        request_size: int,
        depth: int,
        require_all: bool = False,
    ) -> bool:
        """Queue strictly smaller retries and say whether any were scheduled.

        A partial reply can leave one member needing its first isolated
        attempt. An already isolated request cannot be reduced again.
        An input-limit failure needs room to process both halves.
        """
        slots = self.retry_slots(request_size=request_size, depth=depth)
        if not missing or not slots:
            return False
        groups: tuple[list[_T], ...]
        if len(missing) < request_size:
            groups = (missing,)
        else:
            midpoint = len(missing) // 2
            groups = (missing[:midpoint], missing[midpoint:])
        if require_all and len(groups) > slots:
            return False
        for group in groups[:slots]:
            self._pending.append((group, depth + 1))
            self._remaining -= 1
        return True
