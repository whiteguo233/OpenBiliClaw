from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.discovery.candidate_pipeline import DiscoveryCandidatePipeline
from openbiliclaw.discovery.candidate_pool import (
    REJECTED_FRANCHISE_QUOTA,
    REJECTED_LOW_SCORE,
    REJECTED_TEMPORAL_STALE,
    DiscoveryCandidateWrite,
    discovered_content_to_candidate_write,
    row_to_discovered_content,
)
from openbiliclaw.discovery.engine import ContentDiscoveryEngine, DiscoveredContent
from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
from openbiliclaw.storage.database import Database

from .test_search_strategy import _build_profile

if TYPE_CHECKING:
    from pathlib import Path


class _Response:
    def __init__(self, content: str) -> None:
        self.content = content


class _ScoringLLM:
    def __init__(self, payload: list[dict[str, Any]]) -> None:
        self.payload = payload
        self.calls: list[dict[str, object]] = []

    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        reasoning_effort: str | None = None,
    ) -> object:
        self.calls.append(
            {
                "system_instruction": system_instruction,
                "user_input": user_input,
                "caller": caller,
            }
        )
        candidate_block = user_input.split("<content_batch>", 1)[1].split("</content_batch>", 1)[0]
        decoded = json.loads(candidate_block.strip())
        if isinstance(decoded, dict):
            request_items = decoded.get("items", [])
            assert isinstance(request_items, list)
            payload = [
                {
                    **{
                        key: value
                        for key, value in self.payload[index].items()
                        if key not in {"bvid", "content_id"}
                    },
                    "id": str(index),
                }
                for index in range(len(request_items))
            ]
        else:
            payload = self.payload
        return _Response(json.dumps(payload, ensure_ascii=False))


class _FailingEvalEngine:
    async def evaluate_content_batch(
        self,
        items: list[object],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        raise RuntimeError("temporary llm outage")


class _RateLimitedEvalEngine:
    async def evaluate_content_batch(
        self,
        items: list[object],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        from openbiliclaw.llm.base import LLMFallbackError, LLMRateLimitError

        try:
            raise LLMRateLimitError("429 rate limit exceeded")
        except LLMRateLimitError as inner:
            raise LLMFallbackError(
                "All providers failed (deepseek). Last error: rate limit"
            ) from inner


class _AdmissionCountingEngine:
    def __init__(self, visible_count: dict[str, int]) -> None:
        self.visible_count = visible_count

    async def evaluate_content_batch(
        self,
        items: list[object],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        for item in items:
            item.relevance_score = 0.9
            item.relevance_reason = "fit"
            item.topic_group = "tech"
            item.style_key = "deep_dive"
        return [0.9] * len(items)

    def cache_evaluated_results(self, items: list[object]) -> int:
        self.visible_count["count"] += len(items)
        return len(items)


class _ShortEvalEngine:
    async def evaluate_content_batch(
        self,
        items: list[object],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        return [0.9]


class _LongEvalEngine:
    async def evaluate_content_batch(
        self,
        items: list[object],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        return [0.9, 0.8, 0.7]


class _NormalizingEvalEngine:
    async def evaluate_content_batch(
        self,
        items: list[Any],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        for item in items:
            item.relevance_score = 0.9
            item.relevance_reason = "fit"
            item.topic_key = "raw-key"
            item.topic_group = "raw-group"
            item.style_key = "deep_dive"
        return [0.9] * len(items)

    async def normalize_evaluated_results(self, items: list[Any]) -> None:
        for item in items:
            item.topic_key = "canonical-key"
            item.topic_group = "canonical-group"

    def cache_evaluated_results(self, items: list[object]) -> int:
        return len(items)


class _BlockingEvalEngine:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def evaluate_content_batch(
        self,
        items: list[Any],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        self.started.set()
        await self.release.wait()
        for item in items:
            item.relevance_score = 0.9
            item.relevance_reason = "fit"
            item.topic_group = "tech"
            item.style_key = "deep_dive"
        return [0.9] * len(items)

    def cache_evaluated_results(self, items: list[object]) -> int:
        return len(items)


class _HardCapEvalEngine:
    _EVALUATE_BATCH_HARD_CAP = 2

    def __init__(self) -> None:
        self.batch_lengths: list[int] = []

    async def evaluate_content_batch(
        self,
        items: list[Any],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        self.batch_lengths.append(len(items))
        for item in items:
            item.relevance_score = 0.9
            item.relevance_reason = "fit"
            item.topic_group = "tech"
            item.style_key = "deep_dive"
        return [0.9] * len(items)

    def cache_evaluated_results(self, items: list[object]) -> int:
        return len(items)


class _BatchRecordingEvalEngine:
    def __init__(self) -> None:
        self.batch_lengths: list[int] = []

    async def evaluate_content_batch(
        self,
        items: list[Any],
        profile: object,
        **kwargs: object,
    ) -> list[float]:
        self.batch_lengths.append(len(items))
        for item in items:
            item.relevance_score = 0.9
            item.relevance_reason = "fit"
            item.topic_group = "tech"
            item.style_key = "deep_dive"
        return [0.9] * len(items)

    def cache_evaluated_results(self, items: list[object]) -> int:
        return len(items)


class _ProducingEngine:
    def __init__(self) -> None:
        self.calls = 0

    async def produce_candidates(self, *args: object, **kwargs: object) -> list[object]:
        self.calls += 1
        return [DiscoveredContent(bvid="BVPRODUCE", title="Produce", source_strategy="search")]


class _LimitRecordingProducingEngine:
    def __init__(self) -> None:
        self.limits: list[int] = []

    async def produce_candidates(
        self,
        profile: object,
        *,
        strategies: list[str],
        limit: int,
        **kwargs: object,
    ) -> list[DiscoveredContent]:
        self.limits.append(limit)
        return [
            DiscoveredContent(
                content_id=f"candidate-{index}",
                source_platform="bilibili",
                source_strategy=strategies[0] if strategies else "search",
                title=f"Candidate {index}",
            )
            for index in range(limit)
        ]


class _SequenceProducingEngine:
    def __init__(self, batches: list[list[DiscoveredContent]]) -> None:
        self.batches = batches
        self.calls: list[int] = []

    async def produce_candidates(
        self,
        profile: object,
        *,
        strategies: list[str],
        limit: int,
        **kwargs: object,
    ) -> list[DiscoveredContent]:
        self.calls.append(limit)
        if not self.batches:
            return []
        return self.batches.pop(0)


class _NicknameRecordingDatabase:
    def __init__(self) -> None:
        self.nicknames: list[str] = []

    def count_pool_candidates(self, *, xhs_self_nickname: str = "") -> int:
        self.nicknames.append(xhs_self_nickname)
        return 0


def _seed_visible_pool_row(db: Database, bvid: str) -> None:
    db.cache_content(
        bvid,
        title=bvid,
        up_name="UP",
        source="search",
        source_platform="bilibili",
        relevance_score=0.8,
        relevance_reason="seed",
        pool_expression="推荐文案",
        pool_topic_label="推荐主题",
        style_key="deep_dive",
        topic_group="技术",
    )


@pytest.mark.asyncio
async def test_source_topics_stay_distinct_through_evaluation_without_extra_embedding(
    tmp_path: Path,
) -> None:
    class AmbiguousEmbeddings:
        similarity_threshold = 0.82

        def __init__(self) -> None:
            self.sent: list[str] = []

        async def embed(self, text: str) -> list[float]:
            self.sent.append(text)
            return [1.0, 0.0]

        def lookup_cached(self, text: str) -> list[float]:
            return [1.0, 0.0]

    db = Database(tmp_path / "test.db")
    db.initialize()
    try:
        embeddings = AmbiguousEmbeddings()
        keys = ["暗房配方", "长焦追拍"]
        llm = _ScoringLLM([{"score": 0.89, "reason": "fit", "topic_group": "摄影"} for _ in keys])
        pipeline = DiscoveryCandidatePipeline(
            database=db,
            discovery_engine=ContentDiscoveryEngine(
                llm_service=llm,
                database=db,
                embedding_service=embeddings,  # type: ignore[arg-type]
                eval_prefilter_mode="off",
            ),
            pool_target_count=30,
        )
        items = [
            DiscoveredContent(
                title=f"摄影课 {index}",
                bvid=f"BVphoto{index}",
                source_strategy="search",
                topic_key=key,
            )
            for index, key in enumerate(keys)
        ]
        assert pipeline.enqueue_candidates(items) == 2
        result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)
        assert result["cached"] == 2
        assert len(llm.calls) == 1
        assert all(k not in str(llm.calls[0]["user_input"]) for k in keys)
        rows = db.conn.execute(
            """SELECT d.topic_key, c.topic_key, c.topic_group
               FROM discovery_candidates d JOIN content_cache c USING(bvid) ORDER BY d.id"""
        )
        assert [tuple(row) for row in rows] == [(key, key, "摄影") for key in keys]
        assert not set(keys).intersection(embeddings.sent)
    finally:
        db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("keep_one", [True, False])
async def test_date_change_after_claim_avoids_sending_ineligible_rows(
    tmp_path: Path, keep_one: bool
) -> None:
    db = Database(tmp_path / "before-dispatch.db")
    db.initialize()
    try:
        writes = [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BV{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BV{i}",
                title=f"作品{i}",
                published_at="2026-07-01T00:00:00Z" if keep_one and i == 1 else "",
            )
            for i in range(3)
        ]
        assert db.enqueue_discovery_candidates(writes) == 3
        engine = _BatchRecordingEvalEngine()
        pipeline = DiscoveryCandidatePipeline(database=db, discovery_engine=engine)
        claim = pipeline.claim_batch(limit=3)
        assert claim is not None
        db.set_source_publication_date_preferences(
            {"bilibili": PublicationDatePreference("custom", start_date="2026-01-01", weight=1)}
        )
        outcome = await pipeline.evaluate_claim(claim, _build_profile())
        assert engine.batch_lengths == ([1] if keep_one else [])
        assert [r["content_id"] for r in outcome.claim.rows] == (["BV1"] if keep_one else [])
        result = await pipeline.complete_claim(outcome)
        n = int(keep_one)
        assert result == {"evaluated": n, "cached": n, "rejected": 0, "stale": 0}
        counts = db.count_discovery_candidates_by_status()
        assert counts["pending_eval"] == 3 - n
        assert counts["pending_eval_ready"] == 0
        db.set_source_publication_date_preferences(None)
        next_claim = pipeline.claim_batch(limit=3)
        assert next_claim is not None and len(next_claim.rows) == 3 - n
        assert all(row["eval_attempts"] == 0 for row in next_claim.rows)
        assert pipeline.cancel_claim(claim) == 0
        assert db.count_discovery_candidates_by_status()["evaluating"] == 3 - n
    finally:
        db.close()


@pytest.mark.asyncio
async def test_date_change_during_scoring_saves_the_score_until_it_can_be_used(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "during-evaluation.db")
    db.initialize()
    try:
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"youtube:clip{i}",
                    source_platform="youtube",
                    source_strategy="search",
                    content_id=f"clip{i}",
                    title=f"候选{i}",
                    published_at=published,
                )
                for i, published in enumerate(["", "2026-07-01T00:00:00Z"])
            ]
        )
        engine = _BatchRecordingEvalEngine()
        pipeline = DiscoveryCandidatePipeline(database=db, discovery_engine=engine)
        claim = pipeline.claim_batch(limit=2)
        assert claim is not None
        outcome = await pipeline.evaluate_claim(claim, _build_profile())
        db.set_source_publication_date_preferences(
            {"youtube": PublicationDatePreference("custom", start_date="2026-01-01", weight=1)}
        )
        result = await pipeline.complete_claim(outcome, admission_limit=1)
        assert result == {"evaluated": 2, "cached": 1, "rejected": 0, "stale": 0}
        assert [item.content_id for item in pipeline.last_admitted_items] == ["clip1"]
        assert pipeline.admit_evaluated(limit=1) == {"cached": 0, "rejected": 0}
        db.set_source_publication_date_preferences(None)
        assert pipeline.admit_evaluated(limit=1) == {"cached": 1, "rejected": 0}
        assert [item.content_id for item in pipeline.last_admitted_items] == ["clip0"]
        assert engine.batch_lengths == [2]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_staged_claim_evaluate_complete_matches_legacy_drain(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVSTAGE{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVSTAGE{i}",
                title=f"Stage {i}",
            )
            for i in range(3)
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": f"BVSTAGE{i}",
                "score": 0.9,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
                "temporal_class": "evergreen",
                "temporal_confidence": 0.92,
                "temporal_reason": "核心价值不依赖当前时间",
                "temporal_validity_mode": "none",
                "temporal_valid_until": "",
                "temporal_scope": "none",
                "temporal_evidence": "",
                "temporal_state": "unknown",
            }
            for i in range(3)
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    claim = pipeline.claim_batch(limit=3)
    assert claim is not None
    assert claim.token
    assert len(claim.rows) == 3
    outcome = await pipeline.evaluate_claim(claim, _build_profile())
    result = await pipeline.complete_claim(outcome, admission_limit=10)

    assert result == {"evaluated": 3, "cached": 3, "rejected": 0, "stale": 0}
    assert db.count_discovery_candidates_by_status()["cached"] == 3
    persisted_candidates = db.conn.execute(
        "SELECT temporal_class, temporal_confidence, temporal_reason, "
        "temporal_policy_version, temporal_validity_mode, temporal_valid_until, "
        "temporal_scope, temporal_evidence, temporal_state, temporal_next_review_at, "
        "temporal_evaluated_at, temporal_evidence_complete "
        "FROM discovery_candidates ORDER BY id"
    ).fetchall()
    persisted_cache = db.conn.execute(
        "SELECT temporal_class, temporal_confidence, temporal_reason, "
        "temporal_policy_version, temporal_validity_mode, temporal_valid_until, "
        "temporal_scope, temporal_evidence, temporal_state, temporal_next_review_at, "
        "temporal_evaluated_at, temporal_evidence_complete "
        "FROM content_cache ORDER BY bvid"
    ).fetchall()
    for persisted in (persisted_candidates, persisted_cache):
        assert [row["temporal_class"] for row in persisted] == ["evergreen"] * 3
        assert all(row["temporal_confidence"] == pytest.approx(0.92) for row in persisted)
        assert [row["temporal_reason"] for row in persisted] == ["核心价值不依赖当前时间"] * 3
        assert [row["temporal_policy_version"] for row in persisted] == ["v2"] * 3
        assert [row["temporal_validity_mode"] for row in persisted] == ["none"] * 3
        assert [row["temporal_valid_until"] for row in persisted] == [""] * 3
        assert [row["temporal_scope"] for row in persisted] == ["none"] * 3
        assert [row["temporal_evidence"] for row in persisted] == [""] * 3
        assert [row["temporal_state"] for row in persisted] == ["unknown"] * 3
        assert [row["temporal_next_review_at"] for row in persisted] == [""] * 3
        assert all(row["temporal_evaluated_at"] for row in persisted)
        assert [row["temporal_evidence_complete"] for row in persisted] == [1] * 3


@pytest.mark.asyncio
async def test_complete_claim_admits_only_ids_persisted_by_its_token(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVRACE{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVRACE{i}",
                title=f"Race {i}",
            )
            for i in range(2)
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": f"BVRACE{i}",
                "score": 0.9,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
            for i in range(2)
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    claim = pipeline.claim_batch(limit=2)
    assert claim is not None
    outcome = await pipeline.evaluate_claim(claim, _build_profile())
    assert (
        db.reset_claimed_discovery_candidates_to_pending(
            [int(claim.rows[0]["id"])],
            claim_token=claim.token,
            reason="race",
            max_attempts=5,
            max_batch_attempts=50,
            increment_attempts=False,
        )
        == 1
    )
    result = await pipeline.complete_claim(outcome, admission_limit=10)

    assert result == {"evaluated": 1, "cached": 1, "rejected": 0, "stale": 1}
    counts = db.count_discovery_candidates_by_status()
    assert counts["cached"] == 1
    assert counts["pending_eval"] == 1


@pytest.mark.asyncio
async def test_complete_claim_persists_all_scores_but_limits_admission(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVHEADROOM{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVHEADROOM{i}",
                title=f"Headroom {i}",
            )
            for i in range(30)
        ]
    )
    visible_count = {"count": 0}
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_AdmissionCountingEngine(visible_count),  # type: ignore[arg-type]
        pool_target_count=30,
    )
    claim = pipeline.claim_batch(limit=30)
    assert claim is not None
    outcome = await pipeline.evaluate_claim(claim, _build_profile())

    result = await pipeline.complete_claim(outcome, admission_limit=10)

    assert result == {"evaluated": 30, "cached": 10, "rejected": 0, "stale": 0}
    counts = db.count_discovery_candidates_by_status()
    assert counts["cached"] == 10
    assert counts["evaluated"] == 20


@pytest.mark.asyncio
async def test_complete_claim_zero_admission_still_persists_token_owned_scores(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVNOHEADROOM",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVNOHEADROOM",
                title="No headroom",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVNOHEADROOM",
                "score": 0.9,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )
    claim = pipeline.claim_batch(limit=1)
    assert claim is not None
    outcome = await pipeline.evaluate_claim(claim, _build_profile())

    result = await pipeline.complete_claim(outcome, admission_limit=0)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 0, "stale": 0}
    assert db.count_discovery_candidates_by_status()["evaluated"] == 1


@pytest.mark.asyncio
async def test_complete_claim_zero_admission_counts_temporal_terminal_rejection(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVSTALEZERO",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVSTALEZERO",
                title="截止 2000-01-01 00:00 +00:00 已经过期的突发内容",
                published_at="2000-01-01T00:00:00Z",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVSTALEZERO",
                "score": 0.95,
                "reason": "fit",
                "topic_group": "news",
                "style_key": "deep_dive",
                "temporal_class": "breaking",
                "temporal_confidence": 0.95,
                "temporal_reason": "核心价值依赖即时状态",
                "temporal_validity_mode": "explicit_deadline",
                "temporal_valid_until": "2000-01-01T00:00:00Z",
                "temporal_scope": "core",
                "temporal_evidence": "截止 2000-01-01 00:00 +00:00",
                "temporal_state": "unknown",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )
    claim = pipeline.claim_batch(limit=1)
    assert claim is not None
    outcome = await pipeline.evaluate_claim(claim, _build_profile())

    result = await pipeline.complete_claim(outcome, admission_limit=0)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1, "stale": 0}
    assert db.count_discovery_candidates_by_status()[REJECTED_TEMPORAL_STALE] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_complete_claim_withholds_malformed_rereview_kept_pending_by_storage(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVDURABLEREVIEW",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVDURABLEREVIEW",
                title="这份教程所用产品版本 1.0 仍受支持",
            )
        ]
    )
    db.conn.execute(
        """
        UPDATE discovery_candidates
        SET status = 'pending_eval',
            eval_error = 'temporal_review_due:seed',
            temporal_class = 'versioned',
            temporal_confidence = 0.95,
            temporal_reason = '核心步骤依赖该产品版本',
            temporal_policy_version = 'v2',
            temporal_validity_mode = 'version_state',
            temporal_valid_until = '',
            temporal_scope = 'core',
            temporal_state = 'active',
            temporal_evidence = '产品版本 1.0 仍受支持',
            temporal_next_review_at = '2000-04-30T00:00:00Z',
            temporal_evaluated_at = '2000-01-01T00:00:00Z',
            temporal_evidence_complete = 1
        WHERE candidate_key = 'bilibili:BVDURABLEREVIEW'
        """
    )
    db.conn.commit()
    # Relevance is valid, but the temporal group is missing. The engine's
    # in-memory item becomes neutral/incomplete while storage conservatively
    # retains the old, due version evidence and its pending review lease.
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVDURABLEREVIEW",
                "score": 0.95,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    claim = pipeline.claim_batch(limit=1)
    assert claim is not None
    outcome = await pipeline.evaluate_claim(claim, _build_profile())
    result = await pipeline.complete_claim(outcome, admission_limit=10)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1, "stale": 0}
    stored = db.conn.execute(
        """
        SELECT status, eval_error, temporal_class, temporal_validity_mode,
               temporal_state, temporal_evidence, temporal_evidence_complete,
               temporal_review_attempts, temporal_review_retry_at
        FROM discovery_candidates
        WHERE candidate_key = 'bilibili:BVDURABLEREVIEW'
        """
    ).fetchone()
    assert stored["status"] == "pending_eval"
    assert str(stored["eval_error"]).startswith("temporal_review_due:")
    assert stored["temporal_class"] == "versioned"
    assert stored["temporal_validity_mode"] == "version_state"
    assert stored["temporal_state"] == "active"
    assert stored["temporal_evidence"] == "产品版本 1.0 仍受支持"
    assert stored["temporal_evidence_complete"] == 1
    assert stored["temporal_review_attempts"] == 1
    assert stored["temporal_review_retry_at"]
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0


def test_candidate_roundtrip_preserves_publication_time(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    item = DiscoveredContent(
        bvid="BV1TIME",
        title="时间测试",
        published_at="2026-07-08T06:30:00Z",
        published_label="3 天前",
    )

    db.enqueue_discovery_candidates([discovered_content_to_candidate_write(item)])
    row = db.claim_discovery_candidates_for_eval(limit=1)[0]
    restored = row_to_discovered_content(row)

    assert restored.published_at == "2026-07-08T06:30:00Z"
    assert restored.published_label == "3 天前"
    db.close()


@pytest.mark.parametrize(
    ("incoming_at", "incoming_label", "expected_at", "expected_label"),
    [
        ("", "更新后的相对时间", "2026-07-08T06:30:00Z", "更新后的相对时间"),
        ("2026-07-09T06:30:00Z", "", "2026-07-09T06:30:00Z", "旧标签"),
    ],
)
def test_candidate_rediscovery_preserves_each_empty_publication_field_independently(
    tmp_path: Path,
    incoming_at: str,
    incoming_label: str,
    expected_at: str,
    expected_label: str,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    first = discovered_content_to_candidate_write(
        DiscoveredContent(
            bvid="BV1TIME",
            title="A",
            published_at="2026-07-08T06:30:00Z",
            published_label="旧标签",
        )
    )
    second = discovered_content_to_candidate_write(
        DiscoveredContent(
            bvid="BV1TIME",
            title="A",
            published_at=incoming_at,
            published_label=incoming_label,
        )
    )

    db.enqueue_discovery_candidates([first])
    db.enqueue_discovery_candidates([second])
    row = db.conn.execute(
        "SELECT published_at, published_label FROM discovery_candidates WHERE candidate_key = ?",
        (first.candidate_key,),
    ).fetchone()

    assert row["published_at"] == expected_at
    assert row["published_label"] == expected_label
    db.close()


@pytest.mark.parametrize("status", ["evaluating", "evaluated"])
def test_candidate_rediscovery_freezes_publication_after_evaluation_ownership(
    tmp_path: Path,
    status: str,
) -> None:
    db = Database(tmp_path / f"publication-freeze-{status}.db")
    db.initialize()
    original = discovered_content_to_candidate_write(
        DiscoveredContent(
            bvid="BVFREEZETIME",
            title="快照时间",
            published_at="2026-08-11T06:30:00Z",
            published_label="原始时间",
        )
    )
    rediscovered = discovered_content_to_candidate_write(
        DiscoveredContent(
            bvid="BVFREEZETIME",
            title="快照时间",
            published_at="2000-01-01T00:00:00Z",
            published_label="并发纠正",
        )
    )
    db.enqueue_discovery_candidates([original])
    if status == "evaluating":
        assert db.claim_discovery_candidates_for_eval(limit=1)
    else:
        db.conn.execute(
            "UPDATE discovery_candidates SET status='evaluated' WHERE candidate_key=?",
            (original.candidate_key,),
        )
        db.conn.commit()

    db.enqueue_discovery_candidates([rediscovered])

    row = db.conn.execute(
        "SELECT status, published_at, published_label FROM discovery_candidates "
        "WHERE candidate_key=?",
        (original.candidate_key,),
    ).fetchone()
    assert dict(row) == {
        "status": status,
        "published_at": "2026-08-11T06:30:00Z",
        "published_label": "原始时间",
    }


def test_pipeline_pool_count_uses_dynamic_xhs_self_nickname() -> None:
    db = _NicknameRecordingDatabase()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=object(),  # type: ignore[arg-type]
        pool_target_count=30,
        xhs_self_nickname="stale",
        xhs_self_nickname_provider=lambda: "current",
    )

    assert pipeline._pool_available_count() == 0  # noqa: SLF001
    assert db.nicknames == ["current"]


@pytest.mark.asyncio
async def test_pipeline_claims_two_eval_batches_by_default(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BV_DEFAULT_CONCURRENCY_{index}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BV_DEFAULT_CONCURRENCY_{index}",
                content_url=f"https://www.bilibili.com/video/BV_DEFAULT_CONCURRENCY_{index}",
                title=f"Candidate {index}",
            )
            for index in range(5)
        ]
    )
    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=2)

    assert result["evaluated"] == 4
    assert engine.batch_lengths == [4]


@pytest.mark.asyncio
async def test_pipeline_evaluates_mixed_pending_and_caches_accepted(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BV1",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BV1",
                content_url="https://www.bilibili.com/video/BV1",
                title="Bili",
            ),
            DiscoveryCandidateWrite(
                candidate_key="youtube:yt1",
                source_platform="youtube",
                source_strategy="yt_search",
                content_id="yt1",
                content_url="https://www.youtube.com/watch?v=yt1",
                title="YT",
            ),
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BV1",
                "score": 0.80,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            },
            {
                "content_id": "yt1",
                "score": 0.40,
                "reason": "weak",
                "topic_group": "misc",
                "style_key": "light_chat",
            },
        ]
    )
    discovery_engine = ContentDiscoveryEngine(llm_service=llm, database=db)
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=discovery_engine,
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result["evaluated"] == 2
    assert result["cached"] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache WHERE bvid='BV1'").fetchone()[0] == 1
    counts = db.count_discovery_candidates_by_status()
    assert counts["cached"] == 1
    assert counts["rejected_low_score"] == 1


@pytest.mark.asyncio
async def test_pipeline_rejects_high_confidence_expired_breaking_before_cache(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BV1STALE",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BV1STALE",
                content_url="https://www.bilibili.com/video/BV1STALE",
                title="已经失效的突发信息",
                published_at="2000-01-01T00:00:00Z",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BV1STALE",
                "score": 0.95,
                "reason": "内容高度相关",
                "topic_group": "科技",
                "style_key": "deep_dive",
                "franchise_key": "",
                "temporal_class": "breaking",
                "temporal_confidence": 0.95,
                "temporal_reason": "核心价值依赖即时状态",
                "temporal_validity_mode": "event_state",
                "temporal_valid_until": "",
                "temporal_scope": "core",
                "temporal_evidence": "已经失效的突发信息",
                "temporal_state": "expired",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0
    row = db.conn.execute(
        """
        SELECT status, eval_error, temporal_class, temporal_confidence
        FROM discovery_candidates
        WHERE content_id = 'BV1STALE'
        """
    ).fetchone()
    assert row["status"] == REJECTED_TEMPORAL_STALE
    assert "temporal_expired:class=breaking:mode=event_state:state=expired" in row["eval_error"]
    assert row["temporal_class"] == "breaking"
    assert row["temporal_confidence"] == 0.95


def test_pipeline_uses_storage_lock_temporal_outcome_when_item_expires_during_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.storage.database as database_module

    db = Database(tmp_path / "cross-ttl-write.db")
    db.initialize()
    real_now = datetime.now(UTC)
    published_at = real_now - timedelta(days=3) + timedelta(hours=1)
    deadline = (real_now + timedelta(hours=1)).replace(second=0, microsecond=0)
    deadline_evidence = f"活动截止时间 {deadline.astimezone(UTC).strftime('%Y-%m-%d %H:%M')} +00:00"
    candidate = DiscoveryCandidateWrite(
        candidate_key="bilibili:BVCROSSTTL",
        source_platform="bilibili",
        source_strategy="search",
        content_id="BVCROSSTTL",
        title=deadline_evidence,
        published_at=published_at.isoformat(),
    )
    db.enqueue_discovery_candidates([candidate])
    db.conn.execute(
        """
        UPDATE discovery_candidates
        SET status='evaluated', relevance_score=0.95,
            relevance_reason='fit', topic_group='news', style_key='deep_dive',
            temporal_class='breaking', temporal_confidence=0.95,
            temporal_reason='核心价值依赖即时状态',
            temporal_policy_version='v2',
            temporal_validity_mode='explicit_deadline',
            temporal_valid_until=?, temporal_scope='core',
            temporal_evidence=?, temporal_state='unknown', temporal_next_review_at=?,
            temporal_evaluated_at=?, temporal_evidence_complete=1
        WHERE candidate_key=?
        """,
        (
            deadline.isoformat(),
            deadline_evidence,
            deadline.isoformat(),
            real_now.isoformat(),
            candidate.candidate_key,
        ),
    )
    db.conn.commit()
    row = dict(
        db.conn.execute(
            "SELECT * FROM discovery_candidates WHERE candidate_key=?",
            (candidate.candidate_key,),
        ).fetchone()
    )
    item = row_to_discovered_content(row)
    admitted_items: list[DiscoveredContent] = []
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(database=db),
        pool_target_count=30,
    )

    class _WriterClock:
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            del tz
            return real_now + timedelta(hours=2)

        @classmethod
        def fromisoformat(cls, value: str) -> datetime:
            return datetime.fromisoformat(value)

    monkeypatch.setattr(database_module, "datetime", _WriterClock)
    outcome = pipeline._admit_one(  # noqa: SLF001
        row,
        item,
        recently_viewed=set(),
        admitted_items=admitted_items,
    )

    candidate_row = db.conn.execute(
        "SELECT status, eval_error FROM discovery_candidates WHERE candidate_key=?",
        (candidate.candidate_key,),
    ).fetchone()
    cache_row = db.conn.execute(
        "SELECT pool_status FROM content_cache WHERE bvid='BVCROSSTTL'"
    ).fetchone()
    assert outcome == "rejected"
    assert candidate_row["status"] == REJECTED_TEMPORAL_STALE
    assert "temporal_expired:class=breaking" in candidate_row["eval_error"]
    assert cache_row["pool_status"] == "stale"
    assert admitted_items == []


@pytest.mark.asyncio
async def test_pipeline_e2e_dedupes_text_first_description_before_llm(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    summary = "知乎回答摘要，正文和描述来自同一段插件抓取文本。"
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="zhihu:answer:dedupe-e2e",
                source_platform="zhihu",
                source_strategy="zhihu-hot",
                content_type="answer",
                content_id="answer:dedupe-e2e",
                content_url="https://www.zhihu.com/question/1/answer/2",
                title="知乎问题",
                author_name="知乎作者",
                description=summary,
                body_text=summary,
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "answer:dedupe-e2e",
                "score": 0.82,
                "reason": "text fit",
                "topic_group": "knowledge",
                "style_key": "deep_dive",
            }
        ]
    )
    discovery_engine = ContentDiscoveryEngine(llm_service=llm, database=db)
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=discovery_engine,
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 1, "rejected": 0}
    assert (
        db.conn.execute(
            "SELECT COUNT(*) FROM content_cache WHERE content_id='answer:dedupe-e2e'"
        ).fetchone()[0]
        == 1
    )
    user_input = str(llm.calls[0]["user_input"])
    batch_json = (
        user_input.split("<content_batch>", 1)[1]
        .split(
            "</content_batch>",
            1,
        )[0]
        .strip()
    )
    envelope = json.loads(batch_json)
    assert envelope["defaults"]["source_platform"] == "zhihu"
    item = envelope["items"][0]
    assert item["body_text"] == summary
    assert "description" not in item
    assert "answer:dedupe-e2e" not in batch_json


@pytest.mark.asyncio
async def test_pipeline_stops_admission_when_pool_reaches_target(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    _seed_visible_pool_row(db, "already-ready")
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BV2",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BV2",
                content_url="https://www.bilibili.com/video/BV2",
                title="Bili 2",
            ),
            DiscoveryCandidateWrite(
                candidate_key="youtube:yt2",
                source_platform="youtube",
                source_strategy="yt_search",
                content_id="yt2",
                content_url="https://www.youtube.com/watch?v=yt2",
                title="YT 2",
            ),
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BV2",
                "score": 0.90,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            },
            {
                "content_id": "yt2",
                "score": 0.85,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            },
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=1,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result["evaluated"] == 0
    assert result["cached"] == 0
    assert not llm.calls
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 2


@pytest.mark.asyncio
async def test_admission_adapter_preserves_unseen_foreign_bv_ids(tmp_path: Path) -> None:
    db = Database(tmp_path / "adapter-seen.db")
    db.initialize()
    try:
        db.mark_items_seen("bili", ["BVshared"])
        db.mark_items_seen("yt", ["BVwatched"])
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"youtube:{native}",
                    source_platform="youtube",
                    source_strategy="youtube_search",
                    content_id=native,
                    content_url=f"https://example.org/{native}",
                    title=native,
                )
                for native in ("BVshared", "BVwatched")
            ]
        )
        pipeline = DiscoveryCandidatePipeline(
            database=db,
            discovery_engine=_BatchRecordingEvalEngine(),
            pool_target_count=30,
        )
        result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)
        assert result == {"evaluated": 2, "cached": 1, "rejected": 1}
        assert [item.item_key for item in pipeline.last_admitted_items] == ["youtube:BVshared"]
        assert db.count_discovery_candidates_by_status()["rejected_recently_viewed"] == 1
    finally:
        db.close()


@pytest.mark.asyncio
async def test_unanswered_only_counts_omissions_still_owned_by_the_claim(tmp_path: Path) -> None:
    class EmptyResponse:
        async def complete_structured_task(self, **kwargs: Any) -> _Response:
            return _Response('{"results":[]}')

    db = Database(tmp_path / "omitted.db")
    db.initialize()
    try:
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"bilibili:{key}",
                    source_platform="bilibili",
                    source_strategy="search",
                    content_id=key,
                    title=key,
                )
                for key in ("BVmissing", "BVlost", "BVviewed")
            ]
        )
        pipeline = DiscoveryCandidatePipeline(
            database=db,
            discovery_engine=ContentDiscoveryEngine(llm_service=EmptyResponse(), database=db),
            pool_target_count=20,
        )
        claim = pipeline.claim_batch(limit=3)
        assert claim is not None
        outcome = await pipeline.evaluate_claim(claim, _build_profile())
        ids = {row["content_id"]: int(row["id"]) for row in claim.rows}
        assert db.cancel_discovery_evaluation_claim([ids["BVlost"]], claim_token=claim.token) == 1
        db.mark_items_seen("bilibili", ["BVviewed"])
        assert await pipeline.complete_claim(outcome) == {
            "evaluated": 1,
            "cached": 0,
            "rejected": 1,
            "stale": 1,
            "unanswered": 1,
        }
        retried = db.claim_discovery_candidates_for_eval(limit=3)
        assert {row["content_id"]: row["batch_eval_attempts"] for row in retried} == {
            "BVmissing": 1,
            "BVlost": 0,
        }
    finally:
        db.close()


@pytest.mark.asyncio
async def test_late_view_after_a_missing_answer_frees_a_retry_slot(tmp_path: Path) -> None:
    db = Database(tmp_path / "missing-view.db")
    db.initialize()

    class NoAnswer:
        async def evaluate_content_batch(
            self, items: list[DiscoveredContent], profile: object, **kwargs: object
        ) -> list[float]:
            db.mark_items_seen("bilibili", ["BVwatched"])
            for item in items:
                item.relevance_reason = "evaluation_response_missing"
            return [0.0] * len(items)

    try:
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"bilibili:{key}",
                    source_platform="bilibili",
                    source_strategy="search",
                    content_id=key,
                    title=key,
                )
                for key in ("BVwatched", "BVunanswered")
            ]
        )
        pipeline = DiscoveryCandidatePipeline(
            database=db, discovery_engine=NoAnswer(), pool_target_count=20
        )
        result = await pipeline.drain_pending(profile=_build_profile(), batch_size=2, flush=True)
        assert result["cached"] == 0
        counts = db.count_discovery_candidates_by_status()
        assert counts.get("pending_eval") == 1
        assert counts.get("rejected_recently_viewed") == 1
        assert not counts.get("rejected_low_score")
        assert not pipeline.last_admitted_items
        retry = db.claim_discovery_candidates_for_eval(limit=2)
        assert [row["candidate_key"] for row in retry] == ["bilibili:BVunanswered"]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_marks_recently_viewed_candidates_without_caching(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.insert_event("view", url="https://www.bilibili.com/video/BVVIEWED")
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVVIEWED",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVVIEWED",
                content_url="https://www.bilibili.com/video/BVVIEWED",
                title="Viewed",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVVIEWED",
                "score": 0.90,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    counts = db.count_discovery_candidates_by_status()
    assert counts["rejected_recently_viewed"] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_pipeline_target_zero_keeps_admission_unbounded(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVZERO",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVZERO",
                content_url="https://www.bilibili.com/video/BVZERO",
                title="Zero target",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVZERO",
                "score": 0.90,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=0,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 1, "rejected": 0}
    assert db.count_discovery_candidates_by_status()["cached"] == 1


@pytest.mark.asyncio
async def test_admission_preserves_raw_seen_keys_from_legacy_adapters(tmp_path: Path) -> None:
    class LegacyEngine(_BatchRecordingEvalEngine):
        @staticmethod
        def _candidate_view_keys(item: DiscoveredContent) -> set[str]:
            return {item.bvid}

    db = Database(tmp_path / "legacy-ledger.db")
    db.initialize()
    try:
        db.mark_items_seen("bilibili", ["BVlegacy"])
        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key="bilibili:BVlegacy",
                    source_platform="bilibili",
                    source_strategy="search",
                    content_id="BVlegacy",
                    title="旧记录",
                )
            ]
        )
        pipeline = DiscoveryCandidatePipeline(
            database=db, discovery_engine=LegacyEngine(), pool_target_count=0
        )
        result = await pipeline.drain_pending(profile=_build_profile(), batch_size=1, flush=True)
        assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
        assert db.count_discovery_candidates_by_status()["rejected_recently_viewed"] == 1
    finally:
        db.close()


@pytest.mark.asyncio
async def test_queue_scoped_history_only_for_active_admission_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "admission-ledger.db")
    db.initialize()
    try:
        engine = _BatchRecordingEvalEngine()
        pipeline = DiscoveryCandidatePipeline(
            database=db, discovery_engine=engine, pool_target_count=0
        )
        lookups: list[set[str]] = []
        full_reads: list[bool] = []
        find = db.find_seen_item_keys
        read_all = db.get_seen_content_keys

        def scope(keys: list[str]) -> set[str]:
            lookups.append(set(keys))
            return find(keys)

        def full() -> set[str]:
            full_reads.append(True)
            return read_all()

        monkeypatch.setattr(db, "find_seen_item_keys", scope)
        monkeypatch.setattr(db, "get_seen_content_keys", full)
        assert pipeline.admit_evaluated(limit=3) == {"cached": 0, "rejected": 0}
        await pipeline.drain_pending(profile=_build_profile(), batch_size=3, flush=True)
        assert lookups == [] and full_reads == []

        db.enqueue_discovery_candidates(
            [
                DiscoveryCandidateWrite(
                    candidate_key=f"youtube:{n}",
                    source_platform="youtube",
                    source_strategy="search",
                    content_id=str(n),
                    title=f"镜头 {n}",
                )
                for n in range(3)
            ]
        )
        claim = pipeline.claim_batch(limit=3)
        assert claim is not None
        outcome = await pipeline.evaluate_claim(claim, _build_profile())
        db.mark_items_seen("yt", ["0"])
        result = await pipeline.complete_claim(outcome, admission_limit=1)
        assert result["cached"] == result["rejected"] == 1
        assert lookups == [{"youtube:0", "youtube:1", "youtube:2"}]
        remaining = {"1", "2"} - {pipeline.last_admitted_items[0].content_id}
        db.mark_items_seen("youtube", remaining)
        assert pipeline.admit_evaluated(limit=3) == {"cached": 0, "rejected": 1}
        assert lookups[-1] == {f"youtube:{n}" for n in remaining}
        assert not full_reads
        assert engine.batch_lengths == [3]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_retries_evaluated_rows_left_when_pool_fills_mid_admission(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    visible_count = {"count": 1}
    db.count_pool_candidates = lambda **_: visible_count["count"]  # type: ignore[method-assign]
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVMID{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVMID{i}",
                title=f"Mid {i}",
            )
            for i in range(3)
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_AdmissionCountingEngine(visible_count),  # type: ignore[arg-type]
        pool_target_count=2,
    )

    first = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert first["cached"] == 1
    assert db.count_discovery_candidates_by_status()["evaluated"] == 2

    visible_count["count"] = 0
    second = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert second["cached"] == 2
    counts = db.count_discovery_candidates_by_status()
    assert counts.get("evaluated", 0) == 0
    assert counts["cached"] == 3


@pytest.mark.asyncio
async def test_pipeline_resets_transient_eval_failures_to_pending(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVFAIL",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVFAIL",
                title="Retry me",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_FailingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 0, "cached": 0, "rejected": 0, "failed": 1}
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 1


@pytest.mark.asyncio
async def test_pipeline_logs_rate_limited_eval_calmly_and_requeues(
    tmp_path: Path,
    caplog,
) -> None:
    import logging

    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVRL",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVRL",
                title="Rate limited",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_RateLimitedEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    caplog.set_level(logging.INFO)
    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 0, "cached": 0, "rejected": 0, "failed": 1}
    # Row is re-queued for a later drain tick, not dropped.
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 1
    # Calm single-line warning, not a scary ERROR+traceback.
    assert "batch evaluation deferred (rate_limited)" in caplog.text
    assert "discovery candidate batch evaluation failed" not in caplog.text
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)


@pytest.mark.asyncio
async def test_pipeline_retries_short_eval_score_batches(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVSHORT{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVSHORT{i}",
                title=f"Short {i}",
            )
            for i in range(2)
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_ShortEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    rows = db.conn.execute(
        "SELECT status, eval_attempts, batch_eval_attempts "
        "FROM discovery_candidates ORDER BY id ASC"
    ).fetchall()
    assert result == {"evaluated": 0, "cached": 0, "rejected": 0, "failed": 2}
    assert [row["status"] for row in rows] == ["pending_eval", "pending_eval"]
    assert [row["eval_attempts"] for row in rows] == [0, 0]
    assert [row["batch_eval_attempts"] for row in rows] == [1, 1]


@pytest.mark.asyncio
async def test_pipeline_retries_long_eval_score_batches_without_orphaning_claims(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVLONG{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVLONG{i}",
                title=f"Long {i}",
            )
            for i in range(2)
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_LongEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    rows = db.conn.execute(
        "SELECT status, eval_attempts, batch_eval_attempts "
        "FROM discovery_candidates ORDER BY id ASC"
    ).fetchall()
    assert result == {"evaluated": 0, "cached": 0, "rejected": 0, "failed": 2}
    assert [row["status"] for row in rows] == ["pending_eval", "pending_eval"]
    assert [row["eval_attempts"] for row in rows] == [0, 0]
    assert [row["batch_eval_attempts"] for row in rows] == [1, 1]


@pytest.mark.asyncio
async def test_pipeline_keeps_batch_eval_failures_pending_without_burning_retry_budget(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVPOISON",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVPOISON",
                title="Poison",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_FailingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    for _ in range(5):
        await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    row = db.conn.execute(
        "SELECT status, eval_attempts, batch_eval_attempts "
        "FROM discovery_candidates WHERE content_id='BVPOISON'"
    ).fetchone()
    counts = db.count_discovery_candidates_by_status()
    assert counts["pending_eval"] == 1
    assert counts.get("failed_eval", 0) == 0
    assert row["eval_attempts"] == 0
    assert row["batch_eval_attempts"] == 5


@pytest.mark.asyncio
async def test_pipeline_batch_eval_failure_backstop_marks_failed_eval(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVBATCHFAIL",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVBATCHFAIL",
                title="Batch fail",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_FailingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
        max_batch_eval_attempts=2,
    )

    for _ in range(2):
        await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    row = db.conn.execute(
        "SELECT status, eval_attempts, batch_eval_attempts "
        "FROM discovery_candidates WHERE content_id='BVBATCHFAIL'"
    ).fetchone()
    assert row["status"] == "failed_eval"
    assert row["eval_attempts"] == 0
    assert row["batch_eval_attempts"] == 2


@pytest.mark.asyncio
async def test_pipeline_normalizes_topics_before_persisting_evaluated_candidates(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVNORM",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVNORM",
                title="Normalize me",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_NormalizingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    row = db.conn.execute(
        "SELECT status, topic_key, topic_group FROM discovery_candidates WHERE content_id='BVNORM'"
    ).fetchone()
    assert result == {"evaluated": 1, "cached": 1, "rejected": 0}
    assert row["status"] == "cached"
    assert row["topic_key"] == "canonical-key"
    assert row["topic_group"] == "canonical-group"


@pytest.mark.asyncio
async def test_pipeline_skips_concurrent_drain_calls(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVLOCK",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVLOCK",
                title="Lock me",
            )
        ]
    )
    engine = _BlockingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
    )

    first_task = asyncio.create_task(pipeline.drain_pending(profile=_build_profile()))
    await engine.started.wait()
    second = await pipeline.drain_pending(profile=_build_profile())
    engine.release.set()
    first = await first_task

    assert second == {"evaluated": 0, "cached": 0, "rejected": 0}
    assert first == {"evaluated": 1, "cached": 1, "rejected": 0}
    assert db.count_discovery_candidates_by_status()["cached"] == 1


def test_cancelled_review_keeps_retry_state_and_queue_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:{key}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=key,
                title="Review",
            )
            for key in ("BVLATER", "BVEARLY", "BVTIME")
        ]
    )
    db.conn.execute(
        """UPDATE discovery_candidates SET eval_attempts = 2, batch_eval_attempts = 3,
           last_seen_at = '2026-01-01 00:00:00', eval_error = CASE
               WHEN content_id = 'BVTIME' THEN 'temporal_review_due:test'
               ELSE 'semantic_filter_deferred' END
           WHERE content_id != 'BVLATER'"""
    )
    db.conn.commit()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_BlockingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
        max_batch_eval_attempts=4,
    )
    claim = pipeline.claim_batch(limit=2)
    assert claim is not None
    assert [item.content_id for item in claim.items] == ["BVEARLY", "BVTIME"]
    assert claim.items[0].semantic_filter_review
    retry_at = claim.rows[1]["temporal_review_retry_at"]
    assert retry_at
    assert pipeline.cancel_claim(claim) == 2
    temporal = db.conn.execute(
        """SELECT eval_error, temporal_review_attempts, temporal_review_retry_at
           FROM discovery_candidates WHERE content_id = 'BVTIME'"""
    ).fetchone()
    assert tuple(temporal) == ("temporal_review_due:test", 1, retry_at)
    retry = pipeline.claim_batch(limit=2)
    assert retry is not None
    assert [item.content_id for item in retry.items] == ["BVEARLY", "BVLATER"]
    assert retry.items[0].semantic_filter_review
    assert retry.rows[0]["eval_attempts"] == 2
    assert retry.rows[0]["batch_eval_attempts"] == 3
    # A provider exception can use the same words as shutdown. It still counts.
    assert pipeline.release_claim(retry, reason="evaluation cancelled") == 2
    assert db.count_discovery_candidates_by_status()["failed_eval"] == 1
    db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("coordinated", [False, True])
async def test_pipeline_releases_eval_claims_when_cancelled(
    tmp_path: Path,
    coordinated: bool,
) -> None:
    from openbiliclaw.runtime.candidate_eval import CandidateEvalCoordinator, CandidateEvalSnapshot

    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVCANCEL",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVCANCEL",
                title="Cancel me",
            )
        ]
    )
    engine = _BlockingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        max_batch_eval_attempts=1,
    )

    if coordinated:
        coordinator = CandidateEvalCoordinator(
            pipeline=pipeline,
            snapshot_provider=lambda: CandidateEvalSnapshot(
                available=0,
                target=1,
                pending_eval=1,
                evaluating=0,
                evaluated_pending_admission=0,
                admitted_pending_copy=0,
            ),
            profile_provider=_build_profile,
            batch_size=1,
            worker_count=1,
        )
        task = asyncio.create_task(coordinator.run_forever())
        try:
            await asyncio.wait_for(engine.started.wait(), timeout=5.0)
            assert db.count_discovery_candidates_by_status()["evaluating"] == 1
        finally:
            await coordinator.stop()
        await task
    else:
        drain = asyncio.create_task(pipeline.drain_pending(profile=_build_profile()))
        await engine.started.wait()
        assert db.count_discovery_candidates_by_status()["evaluating"] == 1
        drain.cancel()
        with pytest.raises(asyncio.CancelledError):
            await drain

    counts = db.count_discovery_candidates_by_status()
    assert counts.get("pending_eval", 0) == 1
    assert counts.get("evaluating", 0) == 0
    row = db.conn.execute(
        "SELECT eval_attempts, batch_eval_attempts, claimed_at, claim_token "
        "FROM discovery_candidates"
    ).fetchone()
    assert tuple(row) == (0, 0, None, None)
    retry = pipeline.claim_batch(limit=1)
    assert retry is not None
    assert pipeline.cancel_claim(retry) == 1
    replacement = pipeline.claim_batch(limit=1)
    assert replacement is not None
    assert pipeline.cancel_claim(retry) == 0
    assert db.count_discovery_candidates_by_status()["evaluating"] == 1
    assert pipeline.cancel_claim(replacement) == 1
    db.close()


@pytest.mark.asyncio
async def test_pipeline_clears_admitted_snapshot_when_drain_lock_is_held(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=object(),  # type: ignore[arg-type]
        pool_target_count=30,
    )
    pipeline.last_admitted_items = [
        DiscoveredContent(content_id="old", title="Old", source_strategy="search")
    ]

    async with pipeline._drain_lock:  # noqa: SLF001
        result = await pipeline.drain_pending(profile=_build_profile())

    assert result == {"evaluated": 0, "cached": 0, "rejected": 0}
    assert pipeline.last_admitted_items == []


@pytest.mark.asyncio
async def test_pipeline_clamps_claim_batch_to_evaluator_hard_cap(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVCAP{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVCAP{i}",
                title=f"Cap {i}",
            )
            for i in range(3)
        ]
    )
    engine = _HardCapEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=5)

    counts = db.count_discovery_candidates_by_status()
    assert result == {"evaluated": 2, "cached": 2, "rejected": 0}
    assert engine.batch_lengths == [2]
    assert counts["cached"] == 2
    assert counts["pending_eval"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("flush", [False, True])
async def test_pipeline_accumulates_eval_batch_until_minimum_or_timeout(
    tmp_path: Path,
    flush: bool,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVWAIT{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVWAIT{i}",
                title=f"Wait {i}",
            )
            for i in range(3)
        ]
    )
    now = 1000.0
    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        min_eval_batch_size=8,
        max_eval_wait_seconds=60,
        time_fn=lambda: now,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 0, "cached": 0, "rejected": 0, "waiting": 3}
    assert engine.batch_lengths == []
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 3

    if not flush:
        now += 61
    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30, flush=flush)

    assert result == {"evaluated": 3, "cached": 3, "rejected": 0}
    assert engine.batch_lengths == [3]
    assert db.count_discovery_candidates_by_status()["cached"] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("concurrency", [1, 3])
async def test_explicit_flush_caps_total_claim_despite_daemon_batch_settings(
    tmp_path: Path,
    concurrency: int,
) -> None:
    db = Database(tmp_path / "flush-budget.db")
    db.initialize()
    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        min_eval_batch_size=30,
        max_eval_wait_seconds=90,
        eval_batch_concurrency=concurrency,
    )
    pipeline.enqueue_candidates(
        [
            DiscoveredContent(content_id=f"flush-{index}", title=f"Article {index}")
            for index in range(8)
        ]
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=2, flush=True)

    assert result["evaluated"] == 2
    assert engine.batch_lengths == [2]
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 6


@pytest.mark.asyncio
async def test_token_diet_e2e_coalesces_evaluates_caches_and_admits(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "token-diet-e2e.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVDIET{index}",
                source_platform="bilibili",
                source_strategy="search",
                bvid=f"BVDIET{index}",
                content_id=f"BVDIET{index}",
                title=f"Diet candidate {index}",
            )
            for index in range(3)
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVDIET0",
                "score": 0.82,
                "reason": "  " + ("高分内部诊断" * 8),
                "topic_group": "工程",
                "style_key": "deep_focus",
            },
            {
                "content_id": "BVDIET1",
                "score": 0.71,
                "reason": "有效高分诊断",
                "topic_group": "工程",
                "style_key": "hands_on",
            },
            {
                "content_id": "BVDIET2",
                "score": 0.40,
                "reason": "模型错误生成的低分理由",
                "topic_group": "噪声",
                "style_key": "quick_scan",
            },
        ]
    )
    engine = ContentDiscoveryEngine(llm_service=llm, database=db, eval_prefilter_mode="off")
    now = 1000.0
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,
        pool_target_count=30,
        min_eval_batch_size=8,
        max_eval_wait_seconds=60,
        time_fn=lambda: now,
    )
    profile = _build_profile()

    waiting = await pipeline.drain_pending(profile=profile, batch_size=30)
    assert waiting == {"evaluated": 0, "cached": 0, "rejected": 0, "waiting": 3}
    assert llm.calls == []

    now += 61
    completed = await pipeline.drain_pending(profile=profile, batch_size=30)

    assert completed == {"evaluated": 3, "cached": 2, "rejected": 1}
    assert len(llm.calls) == 1
    assert len(engine._eval_cache) == 3  # noqa: SLF001
    rows = db.conn.execute(
        "SELECT content_id, relevance_reason, status FROM discovery_candidates ORDER BY content_id"
    ).fetchall()
    assert len(str(rows[0]["relevance_reason"])) == 30
    assert rows[1]["relevance_reason"] == "有效高分诊断"
    assert rows[2]["relevance_reason"] == ""
    assert [row["status"] for row in rows] == ["cached", "cached", "rejected_low_score"]
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 2

    # A semantically identical replay reaches the in-memory evaluator cache,
    # including the already-normalized reason, without another provider call.
    replay = [
        DiscoveredContent(
            bvid=f"BVDIET{index}",
            content_id=f"BVDIET{index}",
            title=f"Diet candidate {index}",
            source_platform="bilibili",
            source_strategy="search",
        )
        for index in range(3)
    ]
    assert await engine.evaluate_content_batch(
        replay,
        profile,
        source_context="mixed",
        batch_size=3,
    ) == [0.82, 0.71, 0.4]
    assert len(llm.calls) == 1
    assert replay[2].relevance_reason == ""


def test_claim_ready_batch_honors_minimum_or_timeout(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVCLAIMWAIT{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVCLAIMWAIT{i}",
                title=f"Claim wait {i}",
            )
            for i in range(3)
        ]
    )
    now = 1000.0
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_BatchRecordingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
        min_eval_batch_size=8,
        max_eval_wait_seconds=60,
        time_fn=lambda: now,
    )

    assert pipeline.claim_ready_batch(limit=30) is None
    assert pipeline.eval_ready_in_seconds(limit=30) == pytest.approx(60.0)

    now += 61
    claim = pipeline.claim_ready_batch(limit=30)

    assert claim is not None
    assert len(claim.rows) == 3


@pytest.mark.asyncio
async def test_pipeline_runs_eval_immediately_when_minimum_batch_is_ready(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVREADY{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVREADY{i}",
                title=f"Ready {i}",
            )
            for i in range(8)
        ]
    )
    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        min_eval_batch_size=8,
        max_eval_wait_seconds=60,
        time_fn=lambda: 1000.0,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 8, "cached": 8, "rejected": 0}
    assert engine.batch_lengths == [8]


@pytest.mark.asyncio
async def test_pipeline_honors_minimum_eval_batch_when_caller_limit_is_smaller(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key=f"bilibili:BVMIN{i}",
                source_platform="bilibili",
                source_strategy="search",
                content_id=f"BVMIN{i}",
                title=f"Minimum {i}",
            )
            for i in range(8)
        ]
    )
    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        min_eval_batch_size=8,
        max_eval_wait_seconds=60,
        time_fn=lambda: 1000.0,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=6)

    assert result == {"evaluated": 8, "cached": 8, "rejected": 0}
    assert engine.batch_lengths == [8]


@pytest.mark.asyncio
async def test_pipeline_marks_franchise_quota_admission_rejection(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    for i in range(10):
        db.cache_content(
            f"seed-{i}",
            title=f"Seed {i}",
            up_name="UP",
            source="search",
            source_platform="bilibili",
            relevance_score=0.9,
            relevance_reason="seed",
            pool_expression="推荐文案",
            pool_topic_label="推荐主题",
            style_key="deep_dive",
            topic_group="tech",
            franchise_key="genshin",
        )
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVFRANCHISE",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVFRANCHISE",
                title="Quota candidate",
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVFRANCHISE",
                "score": 0.90,
                "reason": "fit",
                "topic_group": "tech",
                "style_key": "deep_dive",
                "franchise_key": "genshin",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    row = db.conn.execute(
        "SELECT status, eval_error FROM discovery_candidates WHERE content_id='BVFRANCHISE'"
    ).fetchone()
    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert row["status"] == REJECTED_FRANCHISE_QUOTA
    assert "franchise quota" in row["eval_error"]


@pytest.mark.asyncio
async def test_pipeline_uses_candidate_score_threshold_from_raw_payload(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVSTRICT",
                source_platform="bilibili",
                source_strategy="related_chain",
                content_id="BVSTRICT",
                title="Strict related",
                raw_payload={"score_threshold": 0.70},
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVSTRICT",
                "score": 0.66,
                "reason": "borderline",
                "topic_group": "tech",
                "style_key": "deep_dive",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert db.count_discovery_candidates_by_status()["rejected_low_score"] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_pipeline_observed_candidates_use_unified_relevance_floor_after_eval(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="xiaohongshu:xhs-observed-low",
                source_platform="xiaohongshu",
                source_strategy="xhs-extension-search",
                content_id="xhs-observed-low",
                title="Observed low score",
                raw_payload={"admission_policy": "observed"},
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "xhs-observed-low",
                "score": 0.30,
                "reason": "new direction",
                "topic_group": "new",
                "style_key": "story_doc",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert db.count_discovery_candidates_by_status()[REJECTED_LOW_SCORE] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM content_cache").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_pipeline_xhs_observed_above_unified_default_floor_is_cached(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="xiaohongshu:xhs-observed-normal",
                source_platform="xiaohongshu",
                source_strategy="xhs-extension-task",
                content_id="xhs-observed-normal",
                title="Observed normal score",
                raw_payload={"admission_policy": "observed"},
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "xhs-observed-normal",
                "score": 0.61,
                "reason": "ordinary fit",
                "topic_group": "daily",
                "style_key": "story_doc",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 1, "rejected": 0}
    row = db.conn.execute(
        "SELECT relevance_score, source_platform FROM content_cache WHERE content_id = ?",
        ("xhs-observed-normal",),
    ).fetchone()
    assert row is not None
    assert row["source_platform"] == "xiaohongshu"
    assert row["relevance_score"] == pytest.approx(0.61)


@pytest.mark.asyncio
async def test_pipeline_bili_extension_search_observed_low_score_is_rejected(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVLOWOBS",
                source_platform="bilibili",
                source_strategy="bili-extension-search",
                content_id="BVLOWOBS",
                title="Observed Bilibili low score",
                score_threshold=0.60,
                raw_payload={"admission_policy": "observed", "score_threshold": 0.60},
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVLOWOBS",
                "score": 0.18,
                "reason": "weak fit",
                "topic_group": "misc",
                "style_key": "quick_scan",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    row = db.conn.execute(
        "SELECT status, eval_error FROM discovery_candidates WHERE content_id='BVLOWOBS'"
    ).fetchone()
    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert row["status"] == REJECTED_LOW_SCORE
    assert "below threshold" in row["eval_error"]


@pytest.mark.asyncio
async def test_pipeline_always_admit_policy_does_not_bypass_relevance_floor(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVALWAYS",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVALWAYS",
                title="Old always admit low score",
                raw_payload={"admission_policy": "always_admit"},
            )
        ]
    )
    llm = _ScoringLLM(
        [
            {
                "content_id": "BVALWAYS",
                "score": 0.20,
                "reason": "weak fit",
                "topic_group": "misc",
                "style_key": "quick_scan",
            }
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db),
        pool_target_count=30,
    )

    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)

    assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
    assert db.count_discovery_candidates_by_status()[REJECTED_LOW_SCORE] == 1


def test_pipeline_target_zero_still_bounds_enqueued_candidates(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=object(),  # type: ignore[arg-type]
        pool_target_count=0,
    )
    items = [
        DiscoveredContent(
            content_id=f"xhs-zero-{i}",
            title=f"Zero {i}",
            source_platform="xiaohongshu",
            source_strategy="xhs-extension-search",
        )
        for i in range(605)
    ]

    enqueued = pipeline.enqueue_candidates(items, source_context="search")

    rows = db.conn.execute(
        """
        SELECT status, eval_error
        FROM discovery_candidates
        WHERE source_platform='xiaohongshu'
        """
    ).fetchall()
    assert enqueued == 605
    assert len(rows) == 605
    assert sum(row["status"] == "pending_eval" for row in rows) == 600
    assert sum(row["status"] == "trimmed_capacity" for row in rows) == 5
    assert {row["eval_error"] for row in rows if row["status"] == "trimmed_capacity"} == {
        "source_raw_ceiling:xiaohongshu"
    }


def test_pipeline_retires_keyword_when_every_returned_identity_is_known(tmp_path: Path) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.insert_pending_keywords("bilibili", ["重复热榜词"], "digest")
    [claimed] = db.claim_keywords("bilibili", 1)
    db.mark_keyword_used(int(claimed["id"]))
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=object(),  # type: ignore[arg-type]
        pool_target_count=30,
    )
    original = DiscoveredContent(
        content_id="BVKNOWN",
        title="Known",
        source_platform="bilibili",
        source_strategy="search",
    )
    assert pipeline.enqueue_candidates([original], source_context="search") == 1
    duplicate = DiscoveredContent(
        content_id="BVKNOWN",
        title="Known again",
        source_platform="bilibili",
        source_strategy="search",
        source_keyword_id=int(claimed["id"]),
    )

    assert pipeline.enqueue_candidates([duplicate], source_context="search") == 0
    row = db.conn.execute(
        "SELECT status, used_at FROM discovery_keywords WHERE id=?",
        (int(claimed["id"]),),
    ).fetchone()
    assert row["status"] == "expired"
    assert row["used_at"] is not None


@pytest.mark.asyncio
async def test_repeated_supply_keeps_the_keyword_while_its_candidate_awaits_scoring(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "multi_fill.db")
    db.initialize()
    db.insert_pending_keywords("bilibili", ["街拍"], "digest")
    [word] = db.claim_keywords("bilibili", 1)
    keyword_id = int(word["id"])
    fresh = DiscoveredContent(
        bvid="BVstreet", title="第一次街拍", source_strategy="search", source_keyword_id=keyword_id
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_SequenceProducingEngine([[fresh], [fresh]]),
        pool_target_count=30,
    )

    supply = await pipeline.ensure_pending_supply(
        profile=_build_profile(), strategies=["search"], limit=2, target_pending=2, max_attempts=2
    )

    assert supply["inserted"] == 1
    db.mark_keyword_used(keyword_id)
    row = db.conn.execute(
        "SELECT status, yield_count FROM discovery_keywords WHERE id = ?", (keyword_id,)
    ).fetchone()
    assert tuple(row) == ("used", 0)


@pytest.mark.asyncio
async def test_pipeline_produce_and_enqueue_short_circuits_when_pool_full(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.count_pool_candidates = lambda **_: 30  # type: ignore[method-assign]
    engine = _ProducingEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
    )

    enqueued = await pipeline.produce_and_enqueue(
        profile=_build_profile(),
        strategies=["search"],
        limit=10,
    )

    assert enqueued == 0
    assert engine.calls == 0


@pytest.mark.asyncio
async def test_pipeline_oversamples_discovery_to_reduce_duplicate_starvation(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    engine = _LimitRecordingProducingEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        candidate_fetch_oversample=4,
    )

    enqueued = await pipeline.produce_and_enqueue(
        profile=_build_profile(),
        strategies=["search"],
        limit=5,
    )

    assert engine.limits == [20]
    assert enqueued == 20
    assert db.count_discovery_candidates_by_status()["pending_eval"] == 20


@pytest.mark.asyncio
async def test_seen_lookup_failure_keeps_candidates_for_evaluation_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Database(tmp_path / "lookup-failure.db")
    db.initialize()
    try:
        db.mark_items_seen("bili", ["BVwatched"])
        llm = _ScoringLLM([])
        pipeline = DiscoveryCandidatePipeline(
            database=db, discovery_engine=ContentDiscoveryEngine(llm_service=llm, database=db)
        )

        def unavailable(keys: list[str]) -> set[str]:
            raise OSError("ledger temporarily unavailable")

        monkeypatch.setattr(db, "find_seen_item_keys", unavailable)
        item = DiscoveredContent(bvid="BVwatched", title="已看", source_strategy="search")
        assert pipeline.enqueue_candidates([item]) == 1
        result = await pipeline.drain_pending(profile=_build_profile(), batch_size=30)
        assert result == {"evaluated": 1, "cached": 0, "rejected": 1}
        assert not llm.calls
    finally:
        db.close()


def test_seen_only_keyword_does_not_claim_new_supply(tmp_path: Path) -> None:
    db = Database(tmp_path / "seen-keyword.db")
    db.initialize()
    try:
        db.mark_items_seen("bili", ["BVwatched"])
        db.insert_pending_keywords("bilibili", ["已看的方向"], "digest")
        [keyword] = db.claim_keywords("bilibili", 1)
        pipeline = DiscoveryCandidatePipeline(
            database=db, discovery_engine=ContentDiscoveryEngine(database=db)
        )
        item = DiscoveredContent(
            bvid="BVwatched",
            title="已看",
            source_strategy="search",
            source_keyword_id=int(keyword["id"]),
        )
        assert pipeline.enqueue_candidates([item]) == 0
        row = db.conn.execute(
            "SELECT status, used_at FROM discovery_keywords WHERE id=?", (keyword["id"],)
        ).fetchone()
        assert row["status"] == "expired"
        assert row["used_at"]
    finally:
        db.close()


@pytest.mark.asyncio
async def test_supply_fills_a_seen_slot_before_claiming_the_batch(tmp_path: Path) -> None:
    db = Database(tmp_path / "seen-supply.db")
    db.initialize()
    try:
        db.mark_items_seen("bili", ["BVshared"])
        producer = _SequenceProducingEngine(
            [
                [
                    DiscoveredContent(bvid="BVshared", title="已看", source_strategy="search"),
                    DiscoveredContent(
                        source_platform="youtube",
                        content_id="BVshared",
                        source_strategy="youtube_search",
                        title="站外未看",
                    ),
                ],
                [DiscoveredContent(bvid="BVnew", title="未看", source_strategy="explore")],
            ]
        )
        pipeline = DiscoveryCandidatePipeline(
            database=db,
            discovery_engine=producer,  # type: ignore[arg-type]
            pool_target_count=30,
        )
        result = await pipeline.ensure_pending_supply(
            profile=_build_profile(),
            strategies=["search", "explore"],
            limit=2,
            target_pending=2,
            max_attempts=2,
        )
        assert result["inserted"] == result["pending_eval"] == 2
        assert producer.calls == [2, 4]
        assert {
            row["candidate_key"] for row in db.claim_discovery_candidates_for_eval(limit=2)
        } == {
            "youtube:BVshared",
            "bilibili:BVnew",
        }
    finally:
        db.close()


@pytest.mark.asyncio
async def test_pipeline_supply_filters_known_content_and_refills(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    _seed_visible_pool_row(db, "BVDUP")
    engine = _SequenceProducingEngine(
        [
            [
                DiscoveredContent(bvid="BVDUP", title="Already cached", source_strategy="search"),
                DiscoveredContent(bvid="BVNEW1", title="Fresh 1", source_strategy="search"),
            ],
            [
                DiscoveredContent(bvid="BVNEW2", title="Fresh 2", source_strategy="explore"),
            ],
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        candidate_fetch_oversample=1,
    )

    result = await pipeline.ensure_pending_supply(
        profile=_build_profile(),
        strategies=["search", "explore"],
        limit=2,
        target_pending=2,
        max_attempts=2,
    )

    assert result["inserted"] == 2
    assert result["pending_eval"] == 2
    assert engine.calls == [2, 4]
    rows = db.claim_discovery_candidates_for_eval(limit=10)
    assert [row["bvid"] for row in rows] == ["BVNEW1", "BVNEW2"]


@pytest.mark.asyncio
async def test_pipeline_supply_retries_after_zero_insert_duplicate_batch(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "test.db")
    db.initialize()
    _seed_visible_pool_row(db, "BVDUP")
    engine = _SequenceProducingEngine(
        [
            [DiscoveredContent(bvid="BVDUP", title="Already cached", source_strategy="search")],
            [DiscoveredContent(bvid="BVNEW", title="Fresh", source_strategy="explore")],
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
        candidate_fetch_oversample=1,
    )

    result = await pipeline.ensure_pending_supply(
        profile=_build_profile(),
        strategies=["search", "explore"],
        limit=1,
        target_pending=1,
        max_attempts=2,
    )

    assert result["inserted"] == 1
    assert engine.calls == [1, 2]
    rows = db.claim_discovery_candidates_for_eval(limit=10)
    assert [row["bvid"] for row in rows] == ["BVNEW"]


def test_first_pipeline_of_process_releases_restart_orphans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """First pipeline init releases genuinely stale 'evaluating' claims while
    preserving fresh active leases held by a sibling discovery_worker process."""
    import openbiliclaw.discovery.candidate_pipeline as cp

    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVORPHAN",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVORPHAN",
                title="Orphan",
            ),
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVACTIVE",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVACTIVE",
                title="Active",
            ),
        ]
    )
    assert len(db.claim_discovery_candidates_for_eval(limit=2)) == 2
    with db.conn as conn:
        conn.execute(
            "UPDATE discovery_candidates SET claimed_at = datetime('now', '-45 minutes') "
            "WHERE content_id = 'BVORPHAN'"
        )

    monkeypatch.setattr(cp, "_orphan_eval_claims_released", False)
    DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_BatchRecordingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )
    counts = db.count_discovery_candidates_by_status()
    assert counts["pending_eval"] == 1
    assert counts.get("evaluating", 0) == 1

    # Later rebuilds (config reload) must NOT sweep again.
    assert len(db.claim_discovery_candidates_for_eval(limit=1)) == 1
    DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=_BatchRecordingEvalEngine(),  # type: ignore[arg-type]
        pool_target_count=30,
    )
    assert db.count_discovery_candidates_by_status()["evaluating"] == 2


@pytest.mark.asyncio
async def test_drain_requeues_stale_evaluating_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claim whose evaluator died mid-run (>30 min old) is re-queued by the
    periodic drain tick and evaluated like any pending candidate."""
    import openbiliclaw.discovery.candidate_pipeline as cp

    monkeypatch.setattr(cp, "_orphan_eval_claims_released", True)
    db = Database(tmp_path / "test.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVSTUCK",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVSTUCK",
                content_url="https://www.bilibili.com/video/BVSTUCK",
                title="Stuck",
            )
        ]
    )
    assert len(db.claim_discovery_candidates_for_eval(limit=1)) == 1
    db.conn.execute("UPDATE discovery_candidates SET claimed_at = datetime('now', '-45 minutes')")
    db.conn.commit()

    engine = _BatchRecordingEvalEngine()
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=engine,  # type: ignore[arg-type]
        pool_target_count=30,
    )
    result = await pipeline.drain_pending(profile=_build_profile(), batch_size=5)

    assert result["evaluated"] == 1
    assert engine.batch_lengths == [1]
    assert db.count_discovery_candidates_by_status().get("evaluating", 0) == 0


# ---------------------------------------------------------------------------
# issue #90: only explore may sit below the global admission gate
# ---------------------------------------------------------------------------


def _threshold_pipeline() -> DiscoveryCandidatePipeline:
    return DiscoveryCandidatePipeline(
        database=object(),  # type: ignore[arg-type]
        discovery_engine=object(),  # type: ignore[arg-type]
        admission_min_score=0.60,
    )


@pytest.mark.parametrize("strategy", ["trending", "hot", "feed", "search", "related_chain"])
def test_non_explore_candidate_cannot_lower_admission_threshold(strategy: str) -> None:
    pipeline = _threshold_pipeline()

    row_threshold = pipeline._threshold_for({"source_strategy": strategy, "score_threshold": 0.20})
    payload_threshold = pipeline._threshold_for(
        {"source_strategy": strategy, "raw_payload": json.dumps({"score_threshold": 0.25})}
    )

    assert row_threshold == 0.60
    assert payload_threshold == 0.60


@pytest.mark.parametrize("strategy", ["trending", "search"])
def test_non_explore_candidate_may_still_raise_its_own_threshold(strategy: str) -> None:
    pipeline = _threshold_pipeline()
    assert pipeline._threshold_for({"source_strategy": strategy, "score_threshold": 0.80}) == 0.80


def test_explore_candidate_keeps_only_the_explicit_relaxed_threshold() -> None:
    pipeline = _threshold_pipeline()
    assert pipeline._threshold_for({"source_strategy": "explore", "score_threshold": 0.55}) == 0.58
    assert pipeline._threshold_for({"source_strategy": "explore", "score_threshold": 0.58}) == 0.58


def test_explore_prefix_does_not_receive_relaxed_threshold() -> None:
    pipeline = _threshold_pipeline()
    assert (
        pipeline._threshold_for({"source_strategy": "explore-backfill", "score_threshold": 0.58})
        == 0.60
    )


def test_candidate_without_threshold_falls_back_to_admission_min() -> None:
    pipeline = _threshold_pipeline()
    assert pipeline._threshold_for({"source_strategy": "trending"}) == 0.60
