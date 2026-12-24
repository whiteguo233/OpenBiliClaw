"""Stress concurrent key sharing without loading a model or calling a service."""

from __future__ import annotations

import asyncio
import hashlib
import random
from collections import Counter
from types import SimpleNamespace

import pytest

from openbiliclaw.llm import embedding as embedding_module
from openbiliclaw.llm.embedding import EmbeddingService


def _vec(key: str) -> list[float]:
    digest = hashlib.sha256(key.encode()).digest()
    return [float(x) / 255.0 for x in digest[:16]]


class _MixedProvider:
    def __init__(self, fail_first: set[str]) -> None:
        self.fail_first = fail_first
        self.calls: Counter[str] = Counter()
        self.pending = 0
        self.peak = 0
        self.release = asyncio.Event()

    async def embed(self, text: str, *, model: str) -> list[float]:
        assert model == "fixed-test-model"
        self.calls[text] += 1
        self.pending += 1
        self.peak = max(self.peak, self.pending)
        try:
            await self.release.wait()
            await asyncio.sleep(0)
            if text in self.fail_first and self.calls[text] == 1:
                raise RuntimeError("controlled provider failure")
            return _vec(text)
        finally:
            self.pending -= 1


@pytest.mark.parametrize("seed", range(40))
async def test_mixed_keys_failures_and_cancelled_waiters_do_not_cross_or_repeat(seed: int) -> None:
    rng = random.Random(88310 + seed)
    keys = [f"独立词条{i}" for i in range(16)]
    broken = set(rng.sample(keys, 3))
    provider = _MixedProvider(broken)
    model = EmbeddingService(
        provider,
        model="fixed-test-model",
        max_concurrent_provider_calls=5,
        breaker_failure_threshold=200,
    )
    tasks = []
    order = keys * 7
    rng.shuffle(order)
    for index, key in enumerate(order):
        awaitable = model.embed(f" {key} ") if index % 2 else model.embed_document(key)
        tasks.append(asyncio.create_task(awaitable))
    await asyncio.sleep(0)
    # Every key has at least one remaining active waiter. Cancel only late
    # waiters; a separate test cancels a provider-facing lead request.
    chosen = rng.sample(range(len(order) - 16, len(order)), 8)
    for i in chosen:
        tasks[i].cancel()
    provider.release.set()
    values = await asyncio.gather(*tasks, return_exceptions=True)
    for i, (key, value) in enumerate(zip(order, values, strict=True)):
        if i in chosen:
            assert isinstance(value, asyncio.CancelledError)
        elif value == []:
            assert key in broken
        else:
            assert value == _vec(key)
    assert sum(x == [] for x in values) == len(broken)
    assert provider.calls == Counter({key: 1 + int(key in broken) for key in keys})
    assert provider.peak <= 5
    assert not model._text_key_locks
    assert all(model.lookup_cached(key) == _vec(key) for key in keys)


@pytest.mark.parametrize("mode", ("leading", "waiting"))
async def test_cancel_is_local_to_the_requested_waiter(mode: str) -> None:
    provider = _MixedProvider(set())
    model = EmbeddingService(provider, model="fixed-test-model")
    first = asyncio.create_task(model.embed("甲"))
    await asyncio.sleep(0)
    second = asyncio.create_task(model.embed_document("甲"))
    third = asyncio.create_task(model.embed_document("乙"))
    await asyncio.sleep(0)
    cancelled, still_waiting = (first, second) if mode == "leading" else (second, first)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    provider.release.set()
    assert await still_waiting == _vec("甲")
    assert await third == _vec("乙")
    assert provider.calls == Counter({"甲": 2 if mode == "leading" else 1, "乙": 1})
    assert not model._text_key_locks


@pytest.mark.parametrize("queued_same_key", (False, True))
async def test_default_breaker_preserves_admission_for_already_queued_requests(
    monkeypatch: pytest.MonkeyPatch, queued_same_key: bool
) -> None:
    class _QueuedProvider:
        def __init__(self) -> None:
            self.calls: Counter[str] = Counter()
            self.started = asyncio.Event()
            self.release = asyncio.Event()

        async def embed(self, text: str, *, model: str) -> list[float]:
            self.calls[text] += 1
            if text == "failure-one":
                raise RuntimeError("first")
            if text in {"failure-two", "failure-three"} and self.calls[text] == 1:
                if self.calls["failure-two"] and self.calls["failure-three"]:
                    self.started.set()
                await self.release.wait()
                raise RuntimeError("slot failure")
            return _vec(text)

    elapsed = 0.0
    monkeypatch.setattr(
        embedding_module,
        "time",
        SimpleNamespace(monotonic=lambda: 100.0 + elapsed),
    )
    provider = _QueuedProvider()
    service = EmbeddingService(provider, model="fixed-test-model")
    assert await service.embed("failure-one") == []
    a = asyncio.create_task(service.embed("failure-two"))
    b = asyncio.create_task(service.embed("failure-three"))
    await asyncio.wait_for(provider.started.wait(), timeout=1)

    key = "failure-three" if queued_same_key else "unrelated"
    queued = asyncio.create_task(service.embed_document(key))
    await asyncio.sleep(0)
    assert not queued.done()
    assert provider.calls[key] == int(queued_same_key)

    # Both slot failures settle before the admitted waiter is rescheduled. Keep
    # that waiter eligible just as before coalescing, even if the breaker trips.
    provider.release.set()
    assert await asyncio.wait_for(asyncio.gather(a, b, queued), timeout=1) == [
        [],
        [],
        _vec(key),
    ]
    assert provider.calls[key] == 1 + int(queued_same_key)
    assert service.lookup_cached("failure-two") == []
    assert not service._text_key_locks

    # A fresh circuit trip still rejects new keys and does not cache empties.
    for _ in range(3):
        assert await service.embed("failure-one") == []
    assert await service.embed("after-trip") == []
    assert provider.calls["after-trip"] == 0
    assert "after-trip" not in service._l1_cache
    elapsed += 60.1
    assert await service.embed("after-trip") == _vec("after-trip")
    assert provider.calls["after-trip"] == 1
    assert not service._text_key_locks


async def test_full_document_keys_distinguish_text_after_ordinary_prefix_limit() -> None:
    provider = _MixedProvider(set())
    provider.release.set()
    service = EmbeddingService(provider, model="fixed-test-model")
    prefix = "p" * 200
    left, right = prefix + "left", prefix + "right"
    assert await asyncio.gather(service.embed_document(left), service.embed_document(right)) == [
        _vec(left),
        _vec(right),
    ]
    assert await asyncio.gather(service.embed(left), service.embed(right)) == [
        _vec(prefix),
        _vec(prefix),
    ]
    assert provider.calls == Counter({left: 1, right: 1, prefix: 1})
    assert not service._text_key_locks
