"""Tests for CognitionCycle awareness retry + schedule-preservation policy.

The 6-hour MiMo log capture showed that a single AwarenessGenerationError
silently advanced ``last_awareness_at`` because the legacy ``except
Exception`` branch logged at ERROR and dropped through. The throttle window
is 12h, so one bad LLM response disabled the awareness pass for half a
day. The tests here lock in two behaviors:

1. ``_run_awareness`` retries once on ``AwarenessGenerationError`` so a
   transient JSON-shape glitch clears on the next call without ending the
   tick.
2. ``run_if_due`` distinguishes ``AwarenessGenerationError`` from generic
   ``Exception``: on the structured failure, ``last_awareness_at`` is NOT
   advanced, so the next tick re-attempts instead of waiting 12h.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.service import LLMProviderExecutionError
from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer, AwarenessGenerationError
from openbiliclaw.soul.cognition_cycle import CognitionCycle

if TYPE_CHECKING:
    from pathlib import Path


class _FlakyAwarenessAnalyzer:
    """Counts analyze() calls; raises AwarenessGenerationError per scripted plan."""

    def __init__(self, *, fail_first_n: int, succeed_payload: list[dict[str, str]]) -> None:
        self._fail_first_n = fail_first_n
        self._succeed_payload = succeed_payload
        self.call_count = 0

    async def analyze(
        self,
        *,
        events: list[dict[str, object]],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        max_tokens: int = 0,
        source_event_ids: list[int] | None = None,
    ) -> list[Any]:
        self.call_count += 1
        if self.call_count <= self._fail_first_n:
            raise AwarenessGenerationError("simulated transient failure")
        from openbiliclaw.soul.profile import awareness_note_from_dict

        return [awareness_note_from_dict(item) for item in self._succeed_payload]

    async def analyze_with_confusions(
        self,
        *,
        events: list[dict[str, object]],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_confusions: list[dict[str, object]] | None = None,
        max_tokens: int = 0,
        source_event_ids: list[int] | None = None,
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        notes = await self.analyze(
            events=events,
            preference=preference,
            soul_profile=soul_profile,
            max_tokens=max_tokens,
            source_event_ids=source_event_ids,
        )
        return notes, []

    def merge_notes(self, existing: list[Any], incoming: list[Any]) -> list[Any]:
        return list(existing) + list(incoming)


class _NoopInsightAnalyzer:
    """Insight analyzer stub that returns no hypotheses."""

    async def analyze(
        self,
        *,
        awareness_notes: list[Any],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_insights: list[Any] | None = None,
        max_tokens: int = 0,
    ) -> list[Any]:
        return []

    def merge_insights(self, existing: list[Any], incoming: list[Any]) -> list[Any]:
        return list(existing) + list(incoming)


def _add_events(memory: MemoryManager, count: int, *, prefix: str = "事件") -> None:
    """Insert ``count`` view events so the awareness cursor has work to do.

    Inserts directly via the database (sync) so it can be called from inside an
    already-running test event loop without awaiting.
    """
    for i in range(count):
        memory._database.insert_event(  # noqa: SLF001 — test seeding
            "view",
            title=f"{prefix}{i}",
            context=f"在 B 站看了《{prefix}{i}》",
            metadata={"source_platform": "bilibili"},
        )


def _seed_memory(tmp_path: Path, *, event_count: int = 3) -> MemoryManager:
    """Build a MemoryManager with enough data to clear the empty-layers gate.

    Also seeds a few events so the cursor-based awareness pass has unprocessed
    rows to fold in (the analyzer is mocked, but the cycle now short-circuits
    when there are no events newer than the watermark).
    """
    memory = MemoryManager(tmp_path)
    memory.initialize()
    memory.get_layer("preference").update("interests", ["深度内容"])
    memory.get_layer("soul").update("personality_portrait", "理性又敏感")
    if event_count:
        _add_events(memory, event_count)
    return memory


_SAMPLE_NOTE_PAYLOAD = [
    {
        "date": "2026-03-08",
        "observation": "最近连续浏览深度内容。",
        "trend": "更偏向深度解释。",
        "emotion_guess": "专注吸收信息。",
    }
]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["auth", "rate_limit", "missing_model"])
async def test_awareness_defers_unavailable_provider_without_losing_watermark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from openbiliclaw.llm.base import LLMAuthError, LLMRateLimitError
    from openbiliclaw.soul import cognition_cycle

    failures = {
        "auth": LLMAuthError("credential rejected"),
        "rate_limit": LLMRateLimitError("cooldown required"),
        "missing_model": LLMProviderExecutionError("model not found"),
    }

    class _Unavailable(_FlakyAwarenessAnalyzer):
        disabled = True

        async def analyze_with_confusions(self, **kwargs: Any) -> tuple[list[Any], list[Any]]:
            if self.disabled:
                self.call_count += 1
                raise AwarenessGenerationError("provider error") from failures[failure]
            return await super().analyze_with_confusions(**kwargs)

    monkeypatch.setattr(cognition_cycle, "_AWARENESS_RETRY_BACKOFF_SECONDS", 0)
    analyzer = _Unavailable(fail_first_n=0, succeed_payload=_SAMPLE_NOTE_PAYLOAD)
    cycle = CognitionCycle(
        memory=_seed_memory(tmp_path),
        awareness_analyzer=analyzer,
        insight_analyzer=_NoopInsightAnalyzer(),
        min_interval_seconds=60,
    )
    now = datetime(2026, 5, 16, 12)
    failed = await cycle.run_if_due(now=now)
    assert failed.errors and analyzer.call_count == 1
    assert not cycle._load_state().get("last_awareness_event_id")
    assert not cycle._load_state().get("last_awareness_at")

    analyzer.disabled = False
    recovered = await cycle.run_if_due(now=now)
    assert recovered.awareness_generated == 1 and analyzer.call_count == 2
    assert cycle._load_state()["last_awareness_event_id"] > 0


@pytest.mark.asyncio
async def test_awareness_retries_once_and_succeeds(tmp_path: Path) -> None:
    """First call raises, second succeeds → note added, schedule advanced."""
    memory = _seed_memory(tmp_path)
    flaky = _FlakyAwarenessAnalyzer(fail_first_n=1, succeed_payload=_SAMPLE_NOTE_PAYLOAD)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=flaky,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    now = datetime(2026, 5, 16, 12, 0, 0)
    result = await cycle.run_if_due(now=now)

    assert result.ran is True
    assert result.errors == []
    assert result.awareness_generated == 1
    assert flaky.call_count == 2  # one retry only

    # Schedule advanced — next tick within the throttle window will skip.
    state = cycle._load_state()  # noqa: SLF001 — internal contract is the test surface
    assert state.get("last_awareness_at") == now.isoformat()


@pytest.mark.asyncio
async def test_daily_cleanup_expires_confusions_when_llm_passes_are_throttled(
    tmp_path: Path,
) -> None:
    """Issue #352: the TTL sweep must not depend on awareness/insight being due."""
    memory = _seed_memory(tmp_path)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=3600,
    )
    now = datetime(2026, 5, 16, 12, 0, 0)
    state = cycle._load_state()  # noqa: SLF001 — internal contract is the test surface
    state["last_awareness_at"] = now.isoformat()
    state["last_insight_at"] = now.isoformat()
    state["last_cleanup_at"] = (now - timedelta(days=2)).isoformat()
    cycle._save_state(state)  # noqa: SLF001
    db = memory._database  # noqa: SLF001 — test seeding
    stale = db.insert_confusion(topic="legacy", observation="三个月没被问过的旧疑惑")
    db.conn.execute(
        "UPDATE confusions SET created_at = ? WHERE id = ?",
        (datetime(2026, 2, 1, 0, 0, 0).strftime("%Y-%m-%d %H:%M:%S"), stale),
    )
    db.conn.commit()

    result = await cycle.run_if_due(now=now)

    assert result.throttled is True, "no LLM pass is due in this window"
    assert db.get_confusion(stale)["status"] == "expired"


@pytest.mark.asyncio
async def test_due_cycle_triggers_confusion_attribution_replay_once(tmp_path: Path) -> None:
    memory = _seed_memory(tmp_path)
    replay_calls = 0

    async def replay_confusion_attributions() -> int:
        nonlocal replay_calls
        replay_calls += 1
        return 1

    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(
            fail_first_n=0,
            succeed_payload=[],
        ),  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
        confusion_replay_hook=replay_confusion_attributions,
    )
    now = datetime(2026, 7, 22, 12, 0, 0)

    first = await cycle.run_if_due(now=now)
    second = await cycle.run_if_due(now=now + timedelta(seconds=30))

    assert first.ran is True
    assert second.throttled is True
    assert replay_calls == 1


@pytest.mark.asyncio
async def test_awareness_double_failure_preserves_schedule(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Both attempts raise → record error, log WARNING, do NOT advance schedule."""
    memory = _seed_memory(tmp_path)
    flaky = _FlakyAwarenessAnalyzer(fail_first_n=10, succeed_payload=_SAMPLE_NOTE_PAYLOAD)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=flaky,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    now = datetime(2026, 5, 16, 12, 0, 0)
    with caplog.at_level(logging.WARNING, logger="openbiliclaw.soul.cognition_cycle"):
        result = await cycle.run_if_due(now=now)

    assert result.ran is True
    assert result.awareness_generated == 0
    assert any("awareness" in err.lower() for err in result.errors)
    # Bounded retry: exactly one extra LLM call (2 total) even on persistent failure.
    assert flaky.call_count == 2

    # WARNING-level log, not ERROR — this is recoverable, not a bug.
    awareness_logs = [r for r in caplog.records if "awareness" in r.getMessage().lower()]
    assert awareness_logs, "expected an awareness-related log entry"
    assert all(r.levelno <= logging.WARNING for r in awareness_logs), (
        "awareness retry exhaustion should not log at ERROR level"
    )

    # Schedule NOT advanced — next tick after the throttle window will retry.
    state = cycle._load_state()  # noqa: SLF001
    assert "last_awareness_at" not in state or state.get("last_awareness_at") in (None, "")


@pytest.mark.asyncio
async def test_awareness_failure_does_not_block_subsequent_retry(tmp_path: Path) -> None:
    """After a failed cycle, the next run_if_due call still tries awareness
    even when the throttle window has not elapsed (because last_awareness_at
    was never advanced)."""
    memory = _seed_memory(tmp_path)

    # First call: persistent failure.
    flaky = _FlakyAwarenessAnalyzer(fail_first_n=10, succeed_payload=_SAMPLE_NOTE_PAYLOAD)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=flaky,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=3600,  # 1h throttle
    )
    first_now = datetime(2026, 5, 16, 12, 0, 0)
    await cycle.run_if_due(now=first_now)
    failed_count = flaky.call_count
    assert failed_count == 2

    # Replace analyzer with a healthy one and tick again just one minute later
    # (well inside the 1h throttle window). It should still run.
    healthy = _FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=_SAMPLE_NOTE_PAYLOAD)
    cycle._awareness_analyzer = healthy  # noqa: SLF001 — swap for test
    second_now = first_now + timedelta(minutes=1)
    result = await cycle.run_if_due(now=second_now)

    assert result.ran is True
    assert result.awareness_generated == 1
    assert healthy.call_count == 1  # one healthy call, no retry needed


# ---------------------------------------------------------------------------
# Cursor + batch incremental reads (Todo 2)
# ---------------------------------------------------------------------------


class _RecordingAwarenessAnalyzer:
    """Records the events / max_tokens of each analyze call; one note per call.

    ``fail_after_success`` makes analyze raise once it has already succeeded
    that many times — used to assert per-batch watermark durability.
    """

    def __init__(self, *, fail_after_success: int | None = None) -> None:
        self.calls: list[list[dict[str, Any]]] = []
        self.max_tokens_seen: list[int] = []
        self._fail_after_success = fail_after_success
        self._success_count = 0

    async def analyze(
        self,
        *,
        events: list[dict[str, object]],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        max_tokens: int = 0,
        source_event_ids: list[int] | None = None,
    ) -> list[Any]:
        self.calls.append([dict(e) for e in events])
        self.max_tokens_seen.append(max_tokens)
        self.source_event_ids_seen: list[list[int] | None] = getattr(
            self, "source_event_ids_seen", []
        )
        self.source_event_ids_seen.append(source_event_ids)
        if self._fail_after_success is not None and self._success_count >= self._fail_after_success:
            raise AwarenessGenerationError("simulated failure after N successes")
        self._success_count += 1
        from openbiliclaw.soul.profile import AwarenessNote

        return [
            AwarenessNote(
                date="2026-06-15",
                observation=f"obs-{len(self.calls)}",
                trend="",
                emotion_guess="",
            )
        ]

    async def analyze_with_confusions(
        self,
        *,
        events: list[dict[str, object]],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_confusions: list[dict[str, object]] | None = None,
        max_tokens: int = 0,
        source_event_ids: list[int] | None = None,
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        notes = await self.analyze(
            events=events,
            preference=preference,
            soul_profile=soul_profile,
            max_tokens=max_tokens,
            source_event_ids=source_event_ids,
        )
        return notes, []

    def merge_notes(self, existing: list[Any], incoming: list[Any]) -> list[Any]:
        return list(existing) + list(incoming)


class _RecordingInsightAnalyzer:
    """Records the awareness notes + existing hypotheses passed to each call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, list[str]]] = []
        self.max_tokens_seen: list[int] = []

    async def analyze(
        self,
        *,
        awareness_notes: list[Any],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_insights: list[Any] | None = None,
        max_tokens: int = 0,
    ) -> list[Any]:
        self.calls.append(
            {
                "notes": [getattr(n, "observation", "") for n in awareness_notes],
                "existing": [getattr(h, "hypothesis", "") for h in (existing_insights or [])],
            }
        )
        self.max_tokens_seen.append(max_tokens)
        from openbiliclaw.soul.profile import InsightHypothesis

        return [
            InsightHypothesis(hypothesis=f"hyp-{len(self.calls)}", evidence=["e"], confidence=0.5)
        ]

    def merge_insights(self, existing: list[Any], incoming: list[Any]) -> list[Any]:
        return list(existing) + list(incoming)


def _event_ids(call_events: list[dict[str, Any]]) -> set[int]:
    return {int(e["id"]) for e in call_events}


class _LimitedAwarenessService:
    """Simulate the direct free provider and its registry-wrapped form."""

    def __init__(self, limit: int, *, wrapped: bool) -> None:
        self.limit = limit
        self.wrapped = wrapped
        self.attempts: list[list[int]] = []
        self.lookback: list[int] = []
        self.blocked_id: int | None = None

    async def complete_structured_task(self, *, user_input: str, **kwargs: Any) -> LLMResponse:
        section = user_input.partition("<recent_events>")[2].partition("</recent_events>")[0]
        ids = [int(event["id"]) for event in json.loads(section)]
        self.attempts.append(ids)
        previous = user_input.partition("<read_only_lookback>")[2].partition(
            "</read_only_lookback>"
        )[0]
        self.lookback.append(len(json.loads(previous)) if previous else 0)
        if len(ids) + self.lookback[-1] > self.limit or self.blocked_id in ids:
            exc = SponsoredRequestTooLargeError("context budget exceeded")
            if self.wrapped:
                raise LLMProviderExecutionError("completion failed") from exc
            raise exc
        note = {"observation": f"观察 {ids}", "source_event_ids": ids}
        return LLMResponse(
            provider="test",
            content=json.dumps({"notes": [note], "confusions": []}),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("wrapped", [False, True])
async def test_awareness_splits_only_the_oversized_batch_and_keeps_citations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrapped: bool
) -> None:
    monkeypatch.setattr("openbiliclaw.soul.cognition_cycle._AWARENESS_RETRY_BACKOFF_SECONDS", 0)
    memory = _seed_memory(tmp_path, event_count=8)
    service = _LimitedAwarenessService(2, wrapped=wrapped)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=AwarenessAnalyzer(service),
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        awareness_event_batch_size=6,
    )
    result = await cycle.run_if_due(now=datetime(2026, 12, 28, 3))
    assert result.errors == []
    assert service.attempts == [
        [1, 2, 3, 4, 5, 6],
        [1, 2, 3],
        [1, 2],
        [3],
        [4, 5, 6],
        [4, 5],
        [6],
        [7, 8],
    ]
    notes = cycle._load_awareness_notes()  # noqa: SLF001
    assert [note.source_event_ids for note in notes] == [[1, 2], [3], [4, 5], [6], [7, 8]]
    assert all(not note.source_event_ids_approximate for note in notes)
    assert result.awareness_generated == 5
    assert cycle._load_state()["last_awareness_event_id"] == 8  # noqa: SLF001


@pytest.mark.asyncio
async def test_oversized_awareness_omits_only_read_only_history_before_splitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openbiliclaw.llm.sponsored_router.sponsored_enabled", lambda: True)
    memory = _seed_memory(tmp_path, event_count=1)
    service = _LimitedAwarenessService(2, wrapped=False)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=AwarenessAnalyzer(service, confusions_prompt_view="compact-v1"),
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
    )
    now = datetime(2026, 12, 28, 3)
    assert not (await cycle.run_if_due(now=now)).errors
    _add_events(memory, 2, prefix="近期")
    result = await cycle.run_if_due(now=now + timedelta(days=1))
    assert not result.errors
    assert service.attempts == [[1], [2, 3], [2, 3]]
    assert service.lookback == [0, 1, 0]
    notes = cycle._load_awareness_notes()  # noqa: SLF001
    assert [note.source_event_ids for note in notes] == [[1], [2, 3]]


@pytest.mark.asyncio
async def test_irreducible_event_resumes_after_the_last_successful_half(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openbiliclaw.llm.sponsored_router.sponsored_enabled", lambda: True)
    memory = _seed_memory(tmp_path, event_count=4)
    last = memory._database.insert_event("scroll")  # noqa: SLF001
    service = _LimitedAwarenessService(4, wrapped=True)
    service.blocked_id = 3
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=AwarenessAnalyzer(service),
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
    )
    now = datetime(2026, 12, 28, 3)
    assert (await cycle.run_if_due(now=now)).errors
    assert service.attempts == [[1, 2, 3, 4], [1, 2], [3, 4], [3]]
    state = cycle._load_state()  # noqa: SLF001
    assert state["last_awareness_event_id"] == 2 and not state.get("last_awareness_at")

    service.blocked_id = None
    assert not (await cycle.run_if_due(now=now + timedelta(minutes=1))).errors
    assert service.attempts[4:] == [[3, 4]]
    assert service.lookback[-1] == 2
    notes = cycle._load_awareness_notes()  # noqa: SLF001
    assert [note.source_event_ids for note in notes] == [[1, 2], [3, 4]]
    assert cycle._load_state()["last_awareness_event_id"] == last  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["output", "rate_limit"])
async def test_smaller_awareness_cannot_repair_output_ceiling_or_later_throttle(
    tmp_path: Path, blocked: str
) -> None:
    from openbiliclaw.llm.base import LLMRateLimitError

    class RejectedService:
        attempts = 0

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            self.attempts += 1
            size = SponsoredRequestTooLargeError("too large")
            if blocked == "rate_limit":
                raise LLMRateLimitError("retry later") from size
            raise LLMProviderExecutionError("completion failed") from size

    service = RejectedService()
    cycle = CognitionCycle(
        memory=_seed_memory(tmp_path),
        awareness_analyzer=AwarenessAnalyzer(service),
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        cognition_max_tokens=64000 if blocked == "output" else 8192,
    )
    assert (await cycle.run_if_due(now=datetime(2026, 12, 28, 3))).errors
    assert service.attempts == 1
    state = cycle._load_state()  # noqa: SLF001
    assert not state.get("last_awareness_at") and not state.get("last_awareness_event_id")


@pytest.mark.asyncio
async def test_awareness_budgets_only_real_evidence_and_retires_trailing_ui(
    tmp_path: Path,
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    insert = memory._database.insert_event  # noqa: SLF001
    insert("scroll")
    query = insert("search", metadata={"query": "铅笔素描"})
    insert("feedback", metadata={"event_namespace": "probe", "signal": "reject"})
    insert("hover")
    dislike = insert("feedback", title="带货", metadata={"feedback_type": "dislike"})
    insert(
        "click",
        source_platform="douyin",
        url="https://www.douyin.com/jingxuan",
        metadata={"tagName": "BUTTON", "text": "搜索"},
    )
    last = insert("reshuffle")
    recorder = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=recorder,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        awareness_event_batch_size=2,
        min_interval_seconds=60,
    )
    now = datetime(2026, 12, 27, 10)
    result = await cycle.run_if_due(now=now)
    assert not result.errors
    assert recorder.source_event_ids_seen == [[query, dislike]]
    assert [_event_ids(rows) for rows in recorder.calls] == [{query, dislike}]
    assert cycle._load_state()["last_awareness_event_id"] == last  # noqa: SLF001

    later = insert("favorite", title="人体速写")
    await cycle.run_if_due(now=now + timedelta(minutes=2))
    assert recorder.source_event_ids_seen == [[query, dislike], [later]]
    assert _event_ids(recorder.calls[1]) == {query, dislike, later}
    assert len(memory.query_events()) == 8


@pytest.mark.asyncio
async def test_awareness_cursor_covers_backlog_and_batches(tmp_path: Path) -> None:
    """A backlog larger than one batch is fully covered across batches.

    The old fixed ``limit=50`` would silently drop the oldest events; the cursor
    path processes the whole backlog (batching only when it exceeds the batch
    size, which is sized so normal windows are a single call) and advances the
    watermark to the newest id. Referenced off the constant so it survives
    future batch-size tweaks. Also asserts the larger cognition max_tokens.
    """
    import math

    from openbiliclaw.soul.cognition_cycle import (
        _AWARENESS_EVENT_BATCH_SIZE,
        _COGNITION_MAX_TOKENS,
    )

    # One batch + a remainder → forces exactly two batches regardless of size.
    count = _AWARENESS_EVENT_BATCH_SIZE + 30
    expected_batches = math.ceil(count / _AWARENESS_EVENT_BATCH_SIZE)
    assert expected_batches == 2

    memory = _seed_memory(tmp_path, event_count=0)
    _add_events(memory, count)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    now = datetime(2026, 6, 15, 12, 0, 0)
    result = await cycle.run_if_due(now=now)

    assert result.ran is True
    assert result.errors == []
    assert len(rec.calls) == expected_batches
    # No event dropped: every id 1..count reached the analyzer.
    seen = set().union(*(_event_ids(c) for c in rec.calls))
    assert seen == set(range(1, count + 1))
    # Larger token budget honoured on every call.
    assert rec.max_tokens_seen == [_COGNITION_MAX_TOKENS] * expected_batches
    # Watermark advanced to the newest event.
    assert cycle._load_state()["last_awareness_event_id"] == count  # noqa: SLF001


@pytest.mark.asyncio
async def test_configured_awareness_batch_and_cognition_max_tokens(tmp_path: Path) -> None:
    """CognitionCycle honors constructor overrides for issue #169 knobs."""
    import math

    batch_size = 10
    max_tokens = 777
    count = 25
    expected_batches = math.ceil(count / batch_size)

    memory = _seed_memory(tmp_path, event_count=0)
    _add_events(memory, count)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
        awareness_event_batch_size=batch_size,
        cognition_max_tokens=max_tokens,
    )

    result = await cycle.run_if_due(now=datetime(2026, 6, 15, 12, 0, 0))

    assert result.ran is True
    assert result.errors == []
    assert len(rec.calls) == expected_batches
    seen = set().union(*(_event_ids(c) for c in rec.calls))
    assert seen == set(range(1, count + 1))
    assert rec.max_tokens_seen == [max_tokens] * expected_batches
    assert cycle._load_state()["last_awareness_event_id"] == count  # noqa: SLF001


@pytest.mark.asyncio
async def test_configured_insight_note_batch_and_cognition_max_tokens(tmp_path: Path) -> None:
    """Insight batching and output budget also honor issue #169 overrides."""
    memory = _seed_memory(tmp_path, event_count=0)
    _set_awareness_notes(memory, 5)
    rec = _RecordingInsightAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=rec,  # type: ignore[arg-type]
        min_interval_seconds=60,
        insight_note_batch_size=2,
        cognition_max_tokens=888,
    )

    state: dict[str, Any] = {}
    added = await cycle._run_insight(state)  # noqa: SLF001

    assert added == 3
    assert len(rec.calls) == 3
    assert [c["notes"] for c in rec.calls] == [
        ["觉察0", "觉察1"],
        ["觉察2", "觉察3"],
        ["觉察4"],
    ]
    assert rec.max_tokens_seen == [888, 888, 888]
    assert state["last_insight_awareness_index"] == 5


@pytest.mark.asyncio
async def test_awareness_single_call_for_normal_window(tmp_path: Path) -> None:
    """A normal-sized window (≤ batch size) is one LLM call, not split.

    Locks in the "don't force batching" intent: 60 events used to split 50+10;
    with the large batch size it must be a single call.
    """
    from openbiliclaw.soul.cognition_cycle import _AWARENESS_EVENT_BATCH_SIZE

    memory = _seed_memory(tmp_path, event_count=0)
    _add_events(memory, 60)
    assert _AWARENESS_EVENT_BATCH_SIZE >= 60  # guards the premise
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    await cycle.run_if_due(now=datetime(2026, 6, 15, 12, 0, 0))

    assert len(rec.calls) == 1
    assert _event_ids(rec.calls[0]) == set(range(1, 61))
    assert cycle._load_state()["last_awareness_event_id"] == 60  # noqa: SLF001


@pytest.mark.asyncio
async def test_awareness_watermark_prevents_reprocessing(tmp_path: Path) -> None:
    """A second window only re-reads the new events (plus a bounded lookback)."""
    memory = _seed_memory(tmp_path, event_count=0)
    _add_events(memory, 130)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )
    await cycle.run_if_due(now=datetime(2026, 6, 15, 12, 0, 0))
    calls_after_first = len(rec.calls)

    # Five new events arrive; tick again after the throttle window.
    _add_events(memory, 5, prefix="新事件")
    await cycle.run_if_due(now=datetime(2026, 6, 16, 12, 0, 0))

    # Exactly one more analyze call (5 new events < one batch).
    assert len(rec.calls) == calls_after_first + 1
    last_call_ids = _event_ids(rec.calls[-1])
    # The 5 genuinely-new events were processed...
    assert {131, 132, 133, 134, 135}.issubset(last_call_ids)
    # ...and old events are NOT fully reprocessed — only the bounded lookback
    # (10 most recent already-seen) rides along; id 100 is well outside it.
    assert 100 not in last_call_ids
    assert min(last_call_ids) >= 121  # lookback window floor
    assert cycle._load_state()["last_awareness_event_id"] == 135  # noqa: SLF001


@pytest.mark.asyncio
async def test_awareness_skips_when_no_new_events(tmp_path: Path) -> None:
    """No events newer than the watermark → no LLM call, no waste."""
    memory = _seed_memory(tmp_path, event_count=0)  # gate cleared, zero events
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    result = await cycle.run_if_due(now=datetime(2026, 6, 15, 12, 0, 0))

    assert result.ran is True
    assert result.awareness_generated == 0
    assert rec.calls == []  # analyzer never invoked


@pytest.mark.asyncio
@pytest.mark.parametrize(("batch_size", "expected_sizes"), [(6, [4, 3]), (3, [3, 2, 2]), (7, [7])])
async def test_awareness_balances_filtered_evidence_without_extra_calls(
    tmp_path: Path, batch_size: int, expected_sizes: list[int]
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    rows = [
        {"event_type": kind, "title": f"条目{i}"} for i in range(7) for kind in ("view", "scroll")
    ]
    receipts = memory._database.insert_events_with_receipts(rows)  # noqa: SLF001
    recorder = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=recorder,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        awareness_event_batch_size=batch_size,
    )
    result = await cycle.run_if_due(now=datetime(2026, 12, 27, 10))
    assert not result.errors
    assert [len(batch) for batch in recorder.calls] == expected_sizes
    assert [i for ids in recorder.source_event_ids_seen for i in ids or []] == [
        row.event_id for row in receipts[::2]
    ]
    assert cycle._load_state()["last_awareness_event_id"] == receipts[-1].event_id  # noqa: SLF001


@pytest.mark.asyncio
async def test_awareness_retry_resumes_unprocessed_ids_after_a_backdated_vote(
    tmp_path: Path,
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    db = memory._database  # noqa: SLF001
    first = db.insert_event("view", title="基础")
    db.insert_event("snapshot")
    second = db.insert_event("search", metadata={"query": "进阶"})
    db.insert_event("pause")
    vote = db.insert_event("feedback", metadata={"feedback_type": "dislike"})
    last = db.insert_event("seek")
    db.conn.execute("UPDATE events SET created_at = '2001-01-01' WHERE id = ?", (vote,))
    db.conn.commit()

    def runner(analyzer: _RecordingAwarenessAnalyzer) -> CognitionCycle:
        return CognitionCycle(
            memory=memory,
            awareness_analyzer=analyzer,  # type: ignore[arg-type]
            insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
            awareness_event_batch_size=2,
        )

    now = datetime(2026, 12, 27, 10)
    failing = _RecordingAwarenessAnalyzer(fail_after_success=1)
    cycle = runner(failing)
    assert (await cycle.run_if_due(now=now)).errors
    assert failing.source_event_ids_seen == [[first, second], [vote], [vote]]
    assert cycle._load_state()["last_awareness_event_id"] == second  # noqa: SLF001
    resumed = _RecordingAwarenessAnalyzer()
    cycle = runner(resumed)
    assert not (await cycle.run_if_due(now=now + timedelta(minutes=1))).errors
    assert resumed.source_event_ids_seen == [[vote]]
    assert cycle._load_state()["last_awareness_event_id"] == last  # noqa: SLF001


@pytest.mark.asyncio
async def test_awareness_partial_progress_survives_midbatch_failure(tmp_path: Path) -> None:
    """First batch's watermark persists even when a later batch fails twice."""
    from openbiliclaw.soul.cognition_cycle import _AWARENESS_EVENT_BATCH_SIZE

    batch = _AWARENESS_EVENT_BATCH_SIZE
    memory = _seed_memory(tmp_path, event_count=0)
    _add_events(memory, batch + 60)  # → batches of `batch`, then 60
    rec = _RecordingAwarenessAnalyzer(fail_after_success=1)  # batch 1 ok, batch 2 fails
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    result = await cycle.run_if_due(now=datetime(2026, 6, 15, 12, 0, 0))

    # Batch 1 (call 1) ok; batch 2 fails on call 2 and its single retry (call 3).
    assert len(rec.calls) == 3
    assert any("awareness" in err.lower() for err in result.errors)
    state = cycle._load_state()  # noqa: SLF001
    # Watermark advanced to the end of batch 1 only, so the next tick resumes
    # from there rather than dropping or reprocessing batch 1.
    assert state["last_awareness_event_id"] == batch
    # The failed window will be retried: last_awareness_at was NOT advanced.
    assert not state.get("last_awareness_at")


def _set_awareness_notes(memory: MemoryManager, count: int) -> None:
    notes = [
        {"date": "2026-06-15", "observation": f"觉察{i}", "trend": "", "emotion_guess": ""}
        for i in range(count)
    ]
    memory.get_layer("awareness").update("notes", notes)


@pytest.mark.asyncio
async def test_insight_retry_keeps_cursor_until_a_complete_answer(tmp_path: Path) -> None:
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.soul.insight_analyzer import InsightAnalyzer, InsightGenerationError

    class Service:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_structured_task(self, **_: object) -> LLMResponse:
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(content='[{"hypothesis":"只写了一半","confidence":0.')
            return LLMResponse(content='{"hypotheses":[]}')

    memory = _seed_memory(tmp_path, event_count=0)
    _set_awareness_notes(memory, 2)
    service = Service()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=InsightAnalyzer(service),
    )
    state: dict[str, Any] = {"last_insight_awareness_index": 1}
    with pytest.raises(InsightGenerationError):
        await cycle._run_insight(state)
    assert state["last_insight_awareness_index"] == 1
    assert not memory.get_layer("insight").data.get("hypotheses")
    assert await cycle._run_insight(state) == 0
    assert state["last_insight_awareness_index"] == 2
    assert await cycle._run_insight(state) == 0
    assert service.calls == 2


@pytest.mark.asyncio
async def test_insight_cursor_processes_only_new_notes_with_existing_context(
    tmp_path: Path,
) -> None:
    """Insight reads notes after its cursor and gets current hypotheses as context."""
    memory = _seed_memory(tmp_path, event_count=0)
    _set_awareness_notes(memory, 3)
    memory.get_layer("insight").update(
        "hypotheses",
        [
            {
                "hypothesis": "已有假设",
                "evidence": ["e"],
                "confidence": 0.6,
                "validated": False,
                "created_at": "2026-06-14",
            }
        ],
    )
    rec = _RecordingInsightAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=rec,  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    state: dict[str, Any] = {}
    added = await cycle._run_insight(state)  # noqa: SLF001

    assert added == 1
    assert len(rec.calls) == 1
    # Saw all 3 unprocessed notes + the existing hypothesis as context.
    assert rec.calls[0]["notes"] == ["觉察0", "觉察1", "觉察2"]
    assert rec.calls[0]["existing"] == ["已有假设"]
    assert state["last_insight_awareness_index"] == 3
    from openbiliclaw.soul.cognition_cycle import _COGNITION_MAX_TOKENS

    assert rec.max_tokens_seen == [_COGNITION_MAX_TOKENS]

    # Two more awareness notes arrive → only those two are reprocessed.
    _set_awareness_notes(memory, 5)
    added2 = await cycle._run_insight(state)  # noqa: SLF001

    assert added2 == 1
    assert len(rec.calls) == 2
    assert rec.calls[1]["notes"] == ["觉察3", "觉察4"]  # cursor skipped 0..2
    assert state["last_insight_awareness_index"] == 5


def test_insight_prompt_context_is_bounded_and_keeps_recent_judged_rows() -> None:
    from openbiliclaw.soul.cognition_cycle import (
        _INSIGHT_CONTEXT_JUDGED_RESERVE,
        _INSIGHT_CONTEXT_RECENT_RESERVE,
        _INSIGHT_CONTEXT_TOTAL_CAP,
        _select_insight_prompt_context,
    )
    from openbiliclaw.soul.profile import InsightHypothesis

    insights = [
        InsightHypothesis(
            hypothesis=f"topic-{i}",
            validated=i < 25,
            user_verdict="confirmed" if i < 25 else "",
        )
        for i in range(80)
    ]

    selected = _select_insight_prompt_context(insights)
    selected_again = _select_insight_prompt_context(insights)
    selected_indices = [insights.index(item) for item in selected]

    assert len(selected) == _INSIGHT_CONTEXT_TOTAL_CAP
    assert selected_again == selected
    assert selected_indices == sorted(selected_indices)
    assert set(range(25 - _INSIGHT_CONTEXT_JUDGED_RESERVE, 25)) <= set(selected_indices)
    assert set(range(80 - _INSIGHT_CONTEXT_RECENT_RESERVE, 80)) <= set(selected_indices)


def test_insight_prompt_context_recovers_old_currently_relevant_hypothesis() -> None:
    from openbiliclaw.soul.cognition_cycle import _select_insight_prompt_context
    from openbiliclaw.soul.profile import AwarenessNote, InsightHypothesis

    insights = [
        InsightHypothesis(hypothesis=f"unrelated-domain-{index}", confidence=0.1)
        for index in range(100)
    ]
    relevant = InsightHypothesis(
        hypothesis="持续比较 AI 编程助手的效率差异",
        evidence=["留意不同助手完成同一代码任务的速度"],
        confidence=0.6,
    )
    insights[3] = relevant

    selected = _select_insight_prompt_context(
        insights,
        awareness_notes=[AwarenessNote(observation="今天连续观看 AI 编程助手效率横向测评")],
    )

    assert relevant in selected
    assert len(selected) <= 40


def test_insight_prompt_context_keeps_old_high_quality_hypothesis() -> None:
    from openbiliclaw.soul.cognition_cycle import _select_insight_prompt_context
    from openbiliclaw.soul.profile import InsightHypothesis

    insights = [
        InsightHypothesis(hypothesis=f"ordinary-topic-{index}", confidence=0.0)
        for index in range(100)
    ]
    important = InsightHypothesis(
        hypothesis="long-standing-supported-pattern",
        evidence=["first independent signal", "second independent signal", "third signal"],
        confidence=0.99,
    )
    insights[2] = important

    selected = _select_insight_prompt_context(insights)

    assert important in selected


def test_insight_prompt_context_groups_only_same_state_near_duplicates() -> None:
    from openbiliclaw.soul.cognition_cycle import _select_insight_prompt_context
    from openbiliclaw.soul.profile import InsightHypothesis

    repeated = [InsightHypothesis(hypothesis="反复比较 AI 工具", confidence=0.5) for _ in range(30)]
    distinct = [
        InsightHypothesis(hypothesis=f"independent-theme-{index}", confidence=0.5)
        for index in range(30)
    ]

    selected = _select_insight_prompt_context([*repeated, *distinct])

    assert sum(item.hypothesis == "反复比较 AI 工具" for item in selected) == 1
    assert {item.hypothesis for item in distinct} <= {item.hypothesis for item in selected}
    assert len(selected) == 31


def test_insight_prompt_context_preserves_conflicting_semantic_states() -> None:
    from openbiliclaw.soul.cognition_cycle import _select_insight_prompt_context
    from openbiliclaw.soul.profile import InsightHypothesis

    insights = [
        InsightHypothesis(
            hypothesis="更喜欢结构化教程",
            validated=True,
            user_verdict="confirmed",
        ),
        InsightHypothesis(hypothesis="更喜欢结构化教程", user_verdict="rejected"),
        InsightHypothesis(hypothesis="更喜欢结构化教程"),
    ]

    selected = _select_insight_prompt_context(insights)

    assert selected == insights


def test_insight_prompt_context_ignores_empty_rows_and_nonfinite_confidence() -> None:
    from openbiliclaw.soul.cognition_cycle import _select_insight_prompt_context
    from openbiliclaw.soul.profile import InsightHypothesis

    valid = InsightHypothesis(
        hypothesis="usable-hypothesis",
        evidence=["usable-evidence"],
        confidence=float("nan"),
    )
    insights = [
        InsightHypothesis(hypothesis=""),
        InsightHypothesis(hypothesis="   ", evidence=[]),
        valid,
    ]

    assert _select_insight_prompt_context(insights) == [valid]


@pytest.mark.asyncio
async def test_insight_prompt_window_does_not_truncate_persisted_merge_history(
    tmp_path: Path,
) -> None:
    from openbiliclaw.soul.cognition_cycle import (
        _INSIGHT_CONTEXT_RECENT_RESERVE,
        _INSIGHT_CONTEXT_TOTAL_CAP,
    )

    memory = _seed_memory(tmp_path, event_count=0)
    _set_awareness_notes(memory, 1)
    original = [
        {
            "hypothesis": f"历史假设{i}",
            "evidence": [f"证据{i}"],
            "confidence": 0.5,
            "validated": False,
            "created_at": "2026-06-01",
            "user_verdict": "",
        }
        for i in range(60)
    ]
    memory.get_layer("insight").update("hypotheses", original)
    rec = _RecordingInsightAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=rec,  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    state: dict[str, Any] = {}
    added = await cycle._run_insight(state)  # noqa: SLF001

    assert added == 1
    assert len(rec.calls[0]["existing"]) == _INSIGHT_CONTEXT_TOTAL_CAP
    assert {f"历史假设{i}" for i in range(60 - _INSIGHT_CONTEXT_RECENT_RESERVE, 60)} <= set(
        rec.calls[0]["existing"]
    )
    persisted = memory.get_layer("insight").data["hypotheses"]
    assert isinstance(persisted, list)
    assert len(persisted) == 61
    assert persisted[0]["hypothesis"] == "历史假设0"
    assert persisted[-1]["hypothesis"] == "hyp-1"


@pytest.mark.asyncio
async def test_insight_runtime_passes_current_awareness_to_weighted_selector(
    tmp_path: Path,
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    memory.get_layer("awareness").update(
        "notes",
        [
            {
                "date": "2026-08-06",
                "observation": "今天连续观看 AI 编程助手效率横向测评",
                "trend": "",
                "emotion_guess": "",
            }
        ],
    )
    original = [
        {
            "hypothesis": f"unrelated-domain-{index}",
            "evidence": [],
            "confidence": 0.1,
            "validated": False,
            "created_at": "2026-06-01",
            "user_verdict": "",
        }
        for index in range(80)
    ]
    original[3] = {
        "hypothesis": "持续比较 AI 编程助手的效率差异",
        "evidence": ["留意不同助手完成同一代码任务的速度"],
        "confidence": 0.6,
        "validated": False,
        "created_at": "2026-06-01",
        "user_verdict": "",
    }
    memory.get_layer("insight").update("hypotheses", original)
    rec = _RecordingInsightAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=rec,  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    await cycle._run_insight({})  # noqa: SLF001

    assert "持续比较 AI 编程助手的效率差异" in rec.calls[0]["existing"]
    persisted = memory.get_layer("insight").data["hypotheses"]
    assert len(persisted) == 81
    assert persisted[3]["hypothesis"] == "持续比较 AI 编程助手的效率差异"


@pytest.mark.asyncio
async def test_insight_runtime_falls_back_to_fixed_bounded_view(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.soul.cognition_cycle as cognition_cycle_module
    from openbiliclaw.soul.cognition_cycle import _INSIGHT_CONTEXT_RECENT_CAP

    memory = _seed_memory(tmp_path, event_count=0)
    _set_awareness_notes(memory, 1)
    original = [
        {
            "hypothesis": f"fallback-history-{index}",
            "evidence": [],
            "confidence": 0.1,
            "validated": False,
            "created_at": "2026-06-01",
            "user_verdict": "",
        }
        for index in range(60)
    ]
    memory.get_layer("insight").update("hypotheses", original)

    def _raise_selector(*_args: object, **_kwargs: object) -> list[Any]:
        raise ValueError("simulated malformed legacy insight")

    monkeypatch.setattr(
        cognition_cycle_module,
        "_select_insight_prompt_context",
        _raise_selector,
    )
    rec = _RecordingInsightAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_FlakyAwarenessAnalyzer(fail_first_n=0, succeed_payload=[]),  # type: ignore[arg-type]
        insight_analyzer=rec,  # type: ignore[arg-type]
        min_interval_seconds=60,
    )

    await cycle._run_insight({})  # noqa: SLF001

    assert rec.calls[0]["existing"] == [
        f"fallback-history-{index}" for index in range(60 - _INSIGHT_CONTEXT_RECENT_CAP, 60)
    ]
    assert len(memory.get_layer("insight").data["hypotheses"]) == 61


# ---------------------------------------------------------------------------
# Phase 5 / Task 9: early trigger, single-flight, atomic state, watermark
# ---------------------------------------------------------------------------


def _insert_comment(memory: MemoryManager, text: str) -> None:
    memory._database.insert_event(  # noqa: SLF001 — test seeding
        "comment",
        title=text,
        context=text,
        metadata={"source_platform": "bilibili"},
    )


@pytest.mark.asyncio
async def test_empty_awareness_window_retires_ui_without_spending_an_early_trigger(
    tmp_path: Path,
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    recorder = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=recorder,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=12 * 3600,
    )
    now = datetime(2026, 12, 27, 10)
    await cycle.run_if_due(now=now)
    insert = memory._database.insert_event  # noqa: SLF001
    for _ in range(30):
        insert("hover")
    last = insert("feedback", metadata={"hypothesis": "职业", "signal": "confirm"})
    result = await cycle.run_if_due(now=now + timedelta(minutes=1))
    assert result.throttled and not result.ran
    assert not cycle._load_state().get("early_trigger_count")  # noqa: SLF001
    await cycle.run_if_due(now=now + timedelta(hours=13))
    assert recorder.calls == []
    assert cycle._load_state()["last_awareness_event_id"] == last  # noqa: SLF001


@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["feedback", "views"])
async def test_awareness_early_probe_can_see_through_recent_navigation(
    tmp_path: Path, signal: str
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    recorder = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=recorder,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=12 * 3600,
    )
    now = datetime(2026, 12, 27, 10)
    await cycle.run_if_due(now=now)
    if signal == "feedback":
        events = [{"event_type": "feedback", "metadata": {"feedback_type": "dislike"}}]
    else:
        events = [{"event_type": "view", "title": f"新内容{i}"} for i in range(30)]
    receipts = memory._database.insert_events_with_receipts(  # noqa: SLF001
        events + [{"event_type": "scroll"} for _ in range(31)]
    )
    result = await cycle.run_if_due(now=now + timedelta(minutes=1))
    assert result.ran and not result.errors
    assert recorder.source_event_ids_seen == [[r.event_id for r in receipts[: len(events)]]]
    state = cycle._load_state()  # noqa: SLF001
    assert state["last_awareness_event_id"] == receipts[-1].event_id
    assert state["early_trigger_count"] == 1


@pytest.mark.asyncio
async def test_early_trigger_on_event_backlog(tmp_path: Path) -> None:
    """>=30 unrefined events pull awareness ahead of the 12h throttle."""
    memory = _seed_memory(tmp_path, event_count=0)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=12 * 3600,
    )
    now = datetime(2026, 7, 17, 12, 0, 0)
    # First run establishes the schedule (no events → throttled after run).
    await cycle.run_if_due(now=now)
    rec.calls.clear()

    # Time is NOT due (same instant), but a fresh backlog forces a run.
    _add_events(memory, 30)
    result = await cycle.run_if_due(now=now)
    assert result.ran is True
    assert len(rec.calls) >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "metadata"),
    [
        ("dislike", {}),
        ("comment", {"comment_text": "我想看更多实操示范"}),
        ("danmaku", {"comment_text": "图解有用"}),
    ],
)
async def test_explicit_dislike_or_stored_comment_can_trigger_awareness_without_a_title(
    tmp_path: Path, action: str, metadata: dict[str, str]
) -> None:
    memory = _seed_memory(tmp_path, event_count=0)
    recorder = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=recorder,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
    )
    now = datetime(2026, 12, 27, 10)
    await cycle.run_if_due(now=now)
    event_id = memory._database.insert_event(  # noqa: SLF001
        action, content_id="article-7", metadata=metadata
    )
    result = await cycle.run_if_due(now=now + timedelta(minutes=1))
    assert result.ran and not result.errors
    assert recorder.source_event_ids_seen == [[event_id]]


@pytest.mark.asyncio
async def test_early_trigger_on_strong_signal(tmp_path: Path) -> None:
    """A single authored comment is a strong signal → early awareness pass."""
    memory = _seed_memory(tmp_path, event_count=0)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=12 * 3600,
    )
    now = datetime(2026, 7, 17, 12, 0, 0)
    await cycle.run_if_due(now=now)
    rec.calls.clear()

    _insert_comment(memory, "这个作者讲得太好了")
    result = await cycle.run_if_due(now=now)
    assert result.ran is True
    assert len(rec.calls) >= 1


@pytest.mark.asyncio
async def test_no_early_trigger_below_threshold(tmp_path: Path) -> None:
    """A handful of passive events below the threshold stays throttled."""
    memory = _seed_memory(tmp_path, event_count=0)
    rec = _RecordingAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=12 * 3600,
    )
    now = datetime(2026, 7, 17, 12, 0, 0)
    await cycle.run_if_due(now=now)
    rec.calls.clear()

    _add_events(memory, 5)  # passive views, below the 30 threshold
    result = await cycle.run_if_due(now=now)
    assert result.throttled is True
    assert rec.calls == []


class _GatedAwarenessAnalyzer:
    """Holds the run lock until released, to prove single-flight behaviour."""

    def __init__(self) -> None:
        self.calls = 0
        self._release = asyncio.Event()

    def release(self) -> None:
        self._release.set()

    async def analyze_with_confusions(
        self,
        *,
        events: list[dict[str, object]],
        preference: dict[str, object],
        soul_profile: dict[str, object],
        existing_confusions: list[dict[str, object]] | None = None,
        max_tokens: int = 0,
        source_event_ids: list[int] | None = None,
    ) -> tuple[list[Any], list[dict[str, Any]]]:
        self.calls += 1
        await self._release.wait()
        return [], []

    def merge_notes(self, existing: list[Any], incoming: list[Any]) -> list[Any]:
        return list(existing) + list(incoming)


@pytest.mark.asyncio
async def test_single_flight_runs_exactly_once(tmp_path: Path) -> None:
    """Overlapping run_if_due calls execute the awareness pass exactly once."""
    memory = _seed_memory(tmp_path, event_count=3)
    gated = _GatedAwarenessAnalyzer()
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=gated,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )
    now = datetime(2026, 7, 17, 12, 0, 0)
    first = asyncio.ensure_future(cycle.run_if_due(now=now))
    await asyncio.sleep(0.02)  # let the first acquire the lock and block on the gate
    second = await cycle.run_if_due(now=now)  # sees the lock held → skips
    gated.release()
    first_result = await first

    assert second.throttled is True
    assert first_result.ran is True
    assert gated.calls == 1


@pytest.mark.asyncio
async def test_watermark_not_advanced_on_failure(tmp_path: Path) -> None:
    """A failing awareness batch leaves the watermark unadvanced (redo next tick)."""
    memory = _seed_memory(tmp_path, event_count=3)
    rec = _RecordingAwarenessAnalyzer(fail_after_success=0)  # first batch raises
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=rec,  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )
    now = datetime(2026, 7, 17, 12, 0, 0)
    result = await cycle.run_if_due(now=now)
    assert any("awareness" in err.lower() for err in result.errors)
    state = cycle._load_state()  # noqa: SLF001
    # Watermark stays at 0 so the next tick reprocesses the same events.
    assert _coerce_int_state(state.get("last_awareness_event_id", 0)) == 0
    assert "last_awareness_at" not in state


def _coerce_int_state(value: object) -> int:
    return int(value) if isinstance(value, (int, float, str)) and str(value).isdigit() else 0


def test_state_write_is_atomic(tmp_path: Path) -> None:
    """_save_state renames a temp file into place, leaving no .tmp residue."""
    memory = _seed_memory(tmp_path, event_count=0)
    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_RecordingAwarenessAnalyzer(),  # type: ignore[arg-type]
        insight_analyzer=_NoopInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=60,
    )
    cycle._save_state({"last_awareness_event_id": 42})  # noqa: SLF001
    path = cycle._state_path()  # noqa: SLF001
    assert path is not None and path.exists()
    tmp = path.with_name(f"{path.name}.tmp")
    assert not tmp.exists(), "temp file must be renamed away, not left behind"
    reloaded = cycle._load_state()  # noqa: SLF001
    assert reloaded["last_awareness_event_id"] == 42
