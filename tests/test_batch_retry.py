"""Budget checks for bounded structured-output retries."""

from openbiliclaw.llm.batch_retry import BatchRetryQueue


def test_retry_slots_preview_is_read_only_and_respects_split_reservations() -> None:
    queue = BatchRetryQueue([1, 2, 3, 4], max_depth=2, max_extra_requests=3)
    requests = iter(queue)
    items, depth = next(requests)
    assert queue.retry_slots(request_size=len(items), depth=depth) == 2
    assert queue.retry_slots(request_size=1, depth=depth) == 0
    assert queue.retry_slots(request_size=4, depth=2) == 0
    assert queue.retry_missing(items, request_size=4, depth=depth, require_all=True)
    assert next(requests) == ([1, 2], 1)
    assert queue.retry_slots(request_size=2, depth=1) == 1
    assert not queue.retry_missing([1, 2], request_size=2, depth=1, require_all=True)
    assert queue.retry_missing([2], request_size=2, depth=1)
    assert queue.retry_slots(request_size=2, depth=1) == 0
    assert list(requests) == [([3, 4], 1), ([2], 2)]
