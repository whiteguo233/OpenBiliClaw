"""Comprehensive regression tests for Discovery, Recommendation, and Director audit fixes."""

from __future__ import annotations

import ast
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from openbiliclaw.config import (
    Config,
    DirectorConfig,
    JevEvaluationConfig,
    SemanticFilterConfig,
)
from openbiliclaw.decision.models import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionEvidence,
    DecisionRequest,
    DecisionUsage,
    NoulAnswer,
    ScoreAnswer,
    ScoreQuestion,
)
from openbiliclaw.discovery.candidate_pipeline import DiscoveryCandidatePipeline
from openbiliclaw.discovery.candidate_pool import (
    REJECTED_LOW_SCORE,
    DiscoveryCandidateWrite,
)
from openbiliclaw.discovery.douyin import DouyinDiscoveryOptions, DouyinDiscoveryService
from openbiliclaw.discovery.engine import (
    ContentDiscoveryEngine,
    DiscoveredContent,
    DiscoveryStrategy,
    _parse_batch_evaluation_payload,
)
from openbiliclaw.discovery.eval_payload import resolve_local_evaluation_results
from openbiliclaw.discovery.inspiration import (
    _slug_for_term,
    platform_style_score,
)
from openbiliclaw.discovery.inspiration_provider import (
    ParallelInspirationProvider,
    _extract_mcporter_text,
    _youtube_text,
    _zhihu_preview,
    build_platform_source_backends,
)
from openbiliclaw.discovery.jev_evaluator import JevContentEvaluator
from openbiliclaw.discovery.learned_scorer import _content_text as learned_content_text
from openbiliclaw.discovery.semantic_filter import JevSemanticFilter
from openbiliclaw.discovery.strategies.x import XSearchStrategy
from openbiliclaw.discovery.temporal import (
    evaluate_temporal_eligibility,
    parse_temporal_evaluation,
    schedule_temporal_evaluation,
)
from openbiliclaw.discovery.x_normalize import normalize_tweet
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.recommendation.curator import FeedbackSignals, PoolCurator, ScoringContext
from openbiliclaw.recommendation.director.horizon_models import (
    HorizonPlan,
    PlannedPair,
    ScreenDraft,
)
from openbiliclaw.recommendation.director.planner import _strip_json_code_fence
from openbiliclaw.recommendation.director.runtime import DirectorRuntime
from openbiliclaw.recommendation.director.store import DirectorStore, StoreConflict
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile
from openbiliclaw.storage.database import Database


def _profile(*, dislikes: list[str] | None = None) -> SoulProfile:
    return SoulProfile(
        preferences=PreferenceLayer(
            interests=[InterestTag(name="Rust 异步编程", category="科技", weight=0.9)],
            disliked_topics=list(dislikes or []),
        )
    )


# ---------------------------------------------------------------------------
# 1. Discovery candidate_pipeline.py
# ---------------------------------------------------------------------------


def test_pipeline_post_init_preserves_fresh_evaluating_leases_and_releases_stale(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.discovery.candidate_pipeline as cp

    db = Database(tmp_path / "pipeline.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVFRESH",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVFRESH",
                title="Fresh active claim",
            ),
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVSTALE",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVSTALE",
                title="Stale crashed claim",
            ),
        ]
    )
    claimed = db.claim_discovery_candidates_for_eval(limit=2)
    assert len(claimed) == 2

    # Backdate only BVSTALE past the 30-minute threshold; keep BVFRESH active.
    with db.conn as conn:
        conn.execute(
            "UPDATE discovery_candidates SET claimed_at = datetime('now', '-45 minutes') "
            "WHERE content_id = 'BVSTALE'"
        )

    monkeypatch.setattr(cp, "_orphan_eval_claims_released", False)
    DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=SimpleNamespace(),  # type: ignore[arg-type]
        pool_target_count=30,
    )

    rows = {
        row["content_id"]: row["status"]
        for row in db.conn.execute("SELECT content_id, status FROM discovery_candidates").fetchall()
    }
    assert rows["BVFRESH"] == "evaluating"
    assert rows["BVSTALE"] == "pending_eval"
    db.close()


@pytest.mark.asyncio
async def test_complete_claim_marks_low_score_evaluated_row_rejected_instead_of_leaving_stuck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import openbiliclaw.discovery.candidate_pipeline as cp

    monkeypatch.setattr(cp, "_orphan_eval_claims_released", True)
    db = Database(tmp_path / "low_score_stuck.db")
    db.initialize()
    db.enqueue_discovery_candidates(
        [
            DiscoveryCandidateWrite(
                candidate_key="bilibili:BVLOWSTALE",
                source_platform="bilibili",
                source_strategy="search",
                content_id="BVLOWSTALE",
                content_url="https://www.bilibili.com/video/BVLOWSTALE",
                title="普通视频",
                description="没有截止日期的普通描述",
            )
        ]
    )
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=SimpleNamespace(),  # type: ignore[arg-type]
        pool_target_count=30,
        admission_min_score=0.60,
    )
    claim = pipeline.claim_batch(limit=1)
    assert claim is not None
    item = claim.items[0]
    item.relevance_score = 0.25
    item.relevance_reason = "low fit"
    # Simulate an ungrounded hard-expired claim so _persist_evaluations sends
    # rejected_temporal_stale while storage re-grounding flips it back to
    # 'evaluated'. complete_claim must transition the low-score row out of
    # 'evaluated' into 'rejected_low_score'.
    item.temporal_class = "breaking"
    item.temporal_confidence = 1.0
    item.temporal_validity_mode = "explicit_deadline"
    item.temporal_valid_until = "2020-01-01T00:00:00Z"
    item.temporal_scope = "core"
    item.temporal_evidence = "2020-01-01 00:00 UTC 截止"
    item.temporal_state = "unknown"
    item.temporal_evaluated_at = "2026-10-01T00:00:00Z"
    item.temporal_evidence_complete = True

    outcome = cp.CandidateEvalOutcome(claim=claim, scores=(0.25,), elapsed_seconds=0.1)
    result = await pipeline.complete_claim(outcome)
    assert result["cached"] == 0
    assert result["rejected"] >= 1

    status_row = db.conn.execute(
        "SELECT status FROM discovery_candidates WHERE content_id = 'BVLOWSTALE'"
    ).fetchone()
    assert status_row is not None
    assert status_row["status"] == REJECTED_LOW_SCORE
    db.close()


# ---------------------------------------------------------------------------
# 2. Discovery engine.py, learned_scorer.py, semantic_filter.py
# ---------------------------------------------------------------------------


class _ManyItemsStrategy(DiscoveryStrategy):
    def __init__(self, count: int) -> None:
        self._count = count
        self.received_limits: list[int] = []

    @property
    def name(self) -> str:
        return "many_items"

    async def discover(
        self,
        profile: SoulProfile,
        limit: int = 20,
        **_: object,
    ) -> list[DiscoveredContent]:
        del profile
        self.received_limits.append(limit)
        return [
            DiscoveredContent(
                bvid=f"BVMANY{idx:04d}",
                content_id=f"BVMANY{idx:04d}",
                title=f"Item {idx}",
                source_strategy=self.name,
            )
            for idx in range(min(limit, self._count))
        ]


@pytest.mark.asyncio
async def test_produce_candidates_respects_oversample_limit_above_backfill_target() -> None:
    strategy = _ManyItemsStrategy(count=120)
    engine = ContentDiscoveryEngine(
        llm_service=SimpleNamespace(),  # type: ignore[arg-type]
        backfill_target_count=40,
    )
    engine.register_strategy(strategy)

    items = await engine.produce_candidates(_profile(), strategies=["many_items"], limit=120)
    assert strategy.received_limits == [120]
    assert len(items) == 120


def test_sparse_json_object_keyed_mapping_populates_id_and_content_id() -> None:
    raw = json.dumps(
        {
            "0": {"score": 0.85, "reason": "great"},
            "1": {"score": 0.40, "reason": "weak"},
        }
    )
    parsed = _parse_batch_evaluation_payload(raw)
    assert parsed is not None
    assert [row["id"] for row in parsed] == ["0", "1"]
    assert [row["content_id"] for row in parsed] == ["0", "1"]

    resolved = resolve_local_evaluation_results(parsed, ("0", "1"))
    assert resolved[0] is not None and resolved[0]["score"] == 0.85
    assert resolved[1] is not None and resolved[1]["score"] == 0.40


def test_body_text_included_across_prefilter_learned_scorer_semantic_filter_and_mmr() -> None:
    content = DiscoveredContent(
        bvid="zhihu:123",
        content_id="123",
        source_platform="zhihu",
        title="深度评测",
        description="",
        body_text="Rust 异步运行时 Tokio 性能分析正文",
    )
    assert "Tokio" in ContentDiscoveryEngine._embedding_prefilter_content_text(content)
    assert "Tokio" in learned_content_text(
        {"title": content.title, "description": "", "body_text": content.body_text}
    )
    assert "Tokio" in JevSemanticFilter._candidate_description(content)
    assert "Tokio" in RecommendationEngine._mmr_embedding_text(content)


class _AlwaysRefuseProvider:
    def __init__(self, score: float = 0.95) -> None:
        self.score = score
        self.requests: list[DecisionRequest] = []

    async def evaluate(self, request: DecisionRequest) -> DecisionEvidence:
        self.requests.append(request)
        return DecisionEvidence(
            status="OK",
            reason_code="ok",
            request_id=request.request_id,
            input_digest=request.input_digest,
            purpose=request.purpose,
            question_schema_version=request.question_schema_version,
            provider="jev",
            requested_model="jev-1.13.0",
            actual_model="jev-1.13.0",
            latency_ms=0.0,
            attempts=1,
            usage=DecisionUsage(input_tokens=20, output_tokens=2),
            answers={qid: NoulAnswer(noul=self.score) for qid in request.questions},
        )


@pytest.mark.asyncio
async def test_semantic_filter_review_flag_scoped_per_item_and_audit_off_loop(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "sem_filter.db")
    db.initialize()
    provider = _AlwaysRefuseProvider(score=0.95)
    sf = JevSemanticFilter(
        SemanticFilterConfig(
            mode="enforce",
            calibration_tag="cal-v1",
            calibration_model="jev-1.13.0",
            refusal_threshold=0.8,
        ),
        provider,
        model="jev-1.13.0",
        database=db,
    )

    class _RecordingLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            self.calls.append(str(kwargs.get("user_input", "")))
            return LLMResponse(
                content=json.dumps(
                    [
                        {
                            "id": "0",
                            "score": 0.72,
                            "reason": "reviewed item",
                            "topic_group": "tech",
                            "style_key": "deep_dive",
                        }
                    ]
                )
            )

    llm = _RecordingLLM()
    engine = ContentDiscoveryEngine(
        llm_service=llm,  # type: ignore[arg-type]
        database=db,
        semantic_filter=sf,
        eval_prefilter_mode="off",
    )
    reviewed = DiscoveredContent(
        bvid="BVREV1",
        content_id="BVREV1",
        title="Reviewed candidate",
        body_text="正文内容",
        source_strategy="search",
        semantic_filter_review=True,
    )
    normal = DiscoveredContent(
        bvid="BVNORM1",
        content_id="BVNORM1",
        title="Normal candidate",
        body_text="违禁推销正文",
        source_strategy="search",
        semantic_filter_review=False,
    )

    await engine.evaluate_content_batch([reviewed, normal], _profile(dislikes=["违禁推销"]))

    # Reviewed item was NOT suppressed and reached LLM; normal item WAS suppressed.
    assert reviewed.semantic_filter_deferred is False
    assert normal.semantic_filter_deferred is True
    assert len(llm.calls) == 1
    assert "Reviewed candidate" in llm.calls[0]
    assert "Normal candidate" not in llm.calls[0]

    # Audit index exists and records per-item calibration flag.
    idx = db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' "
        "AND name='idx_discovery_semantic_filter_audit_created_at'"
    ).fetchone()
    assert idx is not None
    audit_rows = db.conn.execute(
        "SELECT calibration, suppressed FROM discovery_semantic_filter_audit"
    ).fetchall()
    assert sorted((row["calibration"], row["suppressed"]) for row in audit_rows) == [
        (0, 1),
        (1, 0),
    ]
    db.close()


@pytest.mark.asyncio
async def test_semantic_filter_shadow_downgrades_prefilter_and_review_bypasses_prefilter(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "sem_prefilter_interact.db")
    db.initialize()

    class _FakeEmbedding:
        async def embed(self, text: str) -> list[float]:
            if "Offtopic" in text or "LowSim" in text:
                return [0.0, 1.0]
            return [1.0, 0.0]

    class _ScoringLLM:
        def __init__(self) -> None:
            self.seen_inputs: list[str] = []

        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            user_input = str(kwargs.get("user_input", ""))
            self.seen_inputs.append(user_input)
            parsed_ids = ["0", "1", "2"]
            return LLMResponse(
                content=json.dumps(
                    [
                        {
                            "id": idx,
                            "score": 0.75,
                            "reason": "ok",
                            "topic_group": "tech",
                            "style_key": "deep_dive",
                        }
                        for idx in parsed_ids
                    ]
                )
            )

    # 1a) semantic_filter.mode="shadow" must downgrade eval_prefilter_mode="enforce"
    #     to "shadow" so every candidate reaches LLM for complete shadow labels.
    shadow_sf = JevSemanticFilter(
        SemanticFilterConfig(mode="shadow", refusal_threshold=0.8),
        _AlwaysRefuseProvider(score=0.95),
        model="jev-1.13.0",
        database=db,
    )
    llm_shadow = _ScoringLLM()
    engine_shadow = ContentDiscoveryEngine(
        llm_service=llm_shadow,  # type: ignore[arg-type]
        database=db,
        embedding_service=_FakeEmbedding(),  # type: ignore[arg-type]
        semantic_filter=shadow_sf,
        eval_prefilter_mode="enforce",
    )
    items_shadow = [
        DiscoveredContent(
            bvid="BVSH1", content_id="BVSH1", title="Match Rust", source_strategy="search"
        ),
        DiscoveredContent(
            bvid="BVSH2", content_id="BVSH2", title="Offtopic A", source_strategy="search"
        ),
        DiscoveredContent(
            bvid="BVSH3", content_id="BVSH3", title="Match Rust 2", source_strategy="search"
        ),
    ]
    await engine_shadow.evaluate_content_batch(items_shadow, _profile())
    assert len(llm_shadow.seen_inputs) == 1
    assert "Offtopic A" in llm_shadow.seen_inputs[0]

    # 1b) In eval_prefilter_mode="enforce", a candidate with semantic_filter_review=True
    #     (e.g. re-queued for full review) bypasses embedding prefilter even with
    #     0 similarity, while a normal low-similarity item is still filtered out.
    llm_enforce = _ScoringLLM()
    engine_enforce = ContentDiscoveryEngine(
        llm_service=llm_enforce,  # type: ignore[arg-type]
        database=db,
        embedding_service=_FakeEmbedding(),  # type: ignore[arg-type]
        semantic_filter=None,
        eval_prefilter_mode="enforce",
    )
    items_enforce = [
        DiscoveredContent(
            bvid="BVEN1",
            content_id="BVEN1",
            title="Match Rust",
            source_strategy="search",
        ),
        DiscoveredContent(
            bvid="BVEN2",
            content_id="BVEN2",
            title="Reviewed LowSim",
            source_strategy="search",
            semantic_filter_review=True,
        ),
        DiscoveredContent(
            bvid="BVEN3",
            content_id="BVEN3",
            title="Normal LowSim",
            source_strategy="search",
        ),
    ]
    await engine_enforce.evaluate_content_batch(items_enforce, _profile())
    assert len(llm_enforce.seen_inputs) == 1
    assert "Reviewed LowSim" in llm_enforce.seen_inputs[0]
    assert "Normal LowSim" not in llm_enforce.seen_inputs[0]
    db.close()


@pytest.mark.asyncio
async def test_semantic_filter_audit_retry_recreates_table_after_first_attempt_rollback(
    tmp_path: Path,
) -> None:
    import sqlite3

    db = Database(tmp_path / "sem_rollback_retry.db")
    db.initialize()
    sf = JevSemanticFilter(
        SemanticFilterConfig(mode="shadow", refusal_threshold=0.8),
        _AlwaysRefuseProvider(score=0.2),
        model="jev-1.13.0",
        database=db,
    )

    real_open = db.open_connection
    attempt_counter = {"n": 0}

    class _FlakyConnWrapper:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        @property
        def in_transaction(self) -> bool:
            return self._inner.in_transaction

        def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
            return self._inner.execute(sql, params)

        def executemany(self, sql: str, seq: Any) -> sqlite3.Cursor:
            attempt_counter["n"] += 1
            if attempt_counter["n"] == 1:
                raise sqlite3.OperationalError("database is locked")
            return self._inner.executemany(sql, seq)

        def commit(self) -> None:
            self._inner.commit()

        def rollback(self) -> None:
            self._inner.rollback()

        def close(self) -> None:
            self._inner.close()

    db.open_connection = lambda: _FlakyConnWrapper(real_open())  # type: ignore[method-assign,assignment]
    batch = await sf.evaluate(
        [DiscoveredContent(bvid="BVRETRY1", content_id="BVRETRY1", title="Retry test")],
        _profile(),
    )
    assert attempt_counter["n"] == 2
    assert batch.persisted is True
    assert sf._audit_schema_ready_db_id == id(db)
    count = (
        real_open().execute("SELECT COUNT(*) FROM discovery_semantic_filter_audit").fetchone()[0]
    )
    assert count == 1
    db.close()


# ---------------------------------------------------------------------------
# 3. Discovery jev_evaluator.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jev_evaluator_aligns_temporal_grounding_to_storage_400_char_cap() -> None:
    prefix = "这是一段用于填充前四百字长度的普通技术背景说明内容。" * 25
    assert len(prefix) > 400
    tail_deadline = "活动报名截止至 2026年10月3日 18:00 北京时间。"
    item = {
        "title": "普通技术分享",
        "description": prefix + "\n" + tail_deadline,
        "body_text": "",
    }
    captured_requests: list[DecisionRequest] = []

    class _Provider:
        async def evaluate(self, request: DecisionRequest) -> DecisionEvidence:
            captured_requests.append(request)
            answers: dict[str, Any] = {}
            for qid, question in request.questions.items():
                if isinstance(question, ScoreQuestion):
                    top = len(question.criteria) - 1
                    probs = {str(i): float(i == top) for i in range(len(question.criteria))}
                    answers[qid] = ScoreAnswer(
                        score=float(top),
                        legend={str(i): text for i, text in enumerate(question.criteria)},
                        probabilities=probs,
                        confidence=0.0,
                    )
                elif isinstance(question, ChoiceQuestion):
                    if qid.endswith(".temporal"):
                        selected = "current"
                    elif qid.endswith(".evidence"):
                        # Choose the last excerpt (from after char 400) to test
                        # fallback to a storage-groundable excerpt.
                        selected = list(question.criteria)[-1]
                    else:
                        selected = next(iter(question.criteria))
                    answers[qid] = ChoiceAnswer(
                        choice=selected,
                        probabilities={opt: float(opt == selected) for opt in question.criteria},
                        confidence=0.0,
                    )
            return DecisionEvidence(
                status="OK",
                reason_code="ok",
                request_id=request.request_id,
                input_digest=request.input_digest,
                purpose=request.purpose,
                question_schema_version=request.question_schema_version,
                provider="jev",
                requested_model="jev-1.13.0",
                actual_model="jev-1.13.0",
                latency_ms=0.0,
                attempts=1,
                usage=DecisionUsage(input_tokens=20, output_tokens=2),
                answers=answers,
            )

    evaluator = JevContentEvaluator(
        _Provider(),
        model="jev-1.13.0",
        config=JevEvaluationConfig(),
    )
    results = await evaluator.evaluate(
        profile_summary={},
        content_items=[item],
        evaluated_at="2026-10-01T00:00:00Z",
    )
    assert captured_requests
    temporal_q = captured_requests[0].questions["c0.temporal"]
    assert isinstance(temporal_q, ChoiceQuestion)
    # Deadline only appearing past char 400 must not be offered as a hard
    # explicit_deadline choice that storage re-grounding would downgrade.
    assert not any("deadline" in key for key in temporal_q.criteria)
    assert isinstance(results[0], dict)
    assert results[0]["temporal_evidence"] in (item["title"], item["description"][:400])


# ---------------------------------------------------------------------------
# 4. Discovery temporal.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("temporal_class", ["breaking", "current", "versioned"])
def test_temporal_eligibility_mode_none_triggers_review_due(temporal_class: str) -> None:
    evaluated_at = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
    parsed = parse_temporal_evaluation(
        {
            "temporal_class": temporal_class,
            "temporal_confidence": 0.9,
            "temporal_reason": "时效性内容",
            "temporal_validity_mode": "none",
            "temporal_valid_until": "",
            "temporal_scope": "none",
            "temporal_evidence": "",
            "temporal_state": "unknown",
        }
    )
    scheduled = schedule_temporal_evaluation(
        parsed,
        evaluated_at=evaluated_at.isoformat().replace("+00:00", "Z"),
    )
    assert scheduled.temporal_next_review_at != ""

    before = evaluate_temporal_eligibility(
        temporal_class=scheduled.temporal_class,
        temporal_confidence=scheduled.temporal_confidence,
        published_at="2026-09-30T00:00:00Z",
        temporal_validity_mode=scheduled.temporal_validity_mode,
        temporal_valid_until=scheduled.temporal_valid_until,
        temporal_scope=scheduled.temporal_scope,
        temporal_evidence=scheduled.temporal_evidence,
        temporal_state=scheduled.temporal_state,
        temporal_next_review_at=scheduled.temporal_next_review_at,
        temporal_evaluated_at=scheduled.temporal_evaluated_at,
        temporal_policy_version=scheduled.temporal_policy_version,
        evidence_complete=scheduled.evidence_complete,
        now=evaluated_at + timedelta(hours=1),
    )
    assert before.disposition == "eligible"

    after = evaluate_temporal_eligibility(
        temporal_class=scheduled.temporal_class,
        temporal_confidence=scheduled.temporal_confidence,
        published_at="2026-09-30T00:00:00Z",
        temporal_validity_mode=scheduled.temporal_validity_mode,
        temporal_valid_until=scheduled.temporal_valid_until,
        temporal_scope=scheduled.temporal_scope,
        temporal_evidence=scheduled.temporal_evidence,
        temporal_state=scheduled.temporal_state,
        temporal_next_review_at=scheduled.temporal_next_review_at,
        temporal_evaluated_at=scheduled.temporal_evaluated_at,
        temporal_policy_version=scheduled.temporal_policy_version,
        evidence_complete=scheduled.evidence_complete,
        now=evaluated_at + timedelta(days=90),
    )
    assert after.disposition == "review_due"
    assert after.needs_review is True


# ---------------------------------------------------------------------------
# 5. Discovery inspiration / provider / strategies / douyin / x_normalize
# ---------------------------------------------------------------------------


def test_slug_for_term_avoids_non_ascii_collisions_and_x_style_score() -> None:
    slug_a = _slug_for_term("AI绘画")
    slug_b = _slug_for_term("AI编程")
    assert slug_a != slug_b
    assert slug_a.startswith("ai-")
    assert slug_b.startswith("ai-")
    assert _slug_for_term("AI绘画") == slug_a  # stable
    assert _slug_for_term("Python") == "python"  # pure ASCII unchanged
    assert platform_style_score("Rust thread takeaways", "x") > 0.0
    assert platform_style_score("Rust thread takeaways", "twitter") > 0.0


@pytest.mark.asyncio
async def test_parallel_inspiration_rpc_flushes_eof_sse_event() -> None:
    payload = (
        b"event: message\n"
        b'data: {"jsonrpc":"2.0","id":7,"result":{"content":[{"type":"text","text":"ok"}]}}'
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=payload,
        )

    provider = ParallelInspirationProvider()
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        result = await provider._rpc(client, 7, "tools/call", {})
    assert result == {"content": [{"type": "text", "text": "ok"}]}


def test_zhihu_preview_youtube_text_mcporter_and_no_api_import() -> None:
    both = _zhihu_preview({"question_id": "100", "answer_id": "200", "title": "回答标题"})
    assert both is not None
    assert both.url == "https://www.zhihu.com/question/100/answer/200"

    only_answer = _zhihu_preview({"answer_id": "300", "title": "仅答案ID"})
    assert only_answer is not None
    assert only_answer.url == "https://www.zhihu.com/answer/300"

    only_question = _zhihu_preview({"question_id": "400", "title": "仅问题ID"})
    assert only_question is not None
    assert only_question.url == "https://www.zhihu.com/question/400"

    assert _youtube_text({"runs": [{"text": "Hello"}, "bad", None, 123, {"text": " YouTube"}]}) == (
        "Hello YouTube"
    )

    double_quoted_inspect = (
        '{\n  content: [\n    {\n      type: "text",\n'
        "      text: \"It's working\\n\" +\n        'second line'\n"
        "    }\n  ]\n}\n"
    )
    assert _extract_mcporter_text(double_quoted_inspect) == ["It's working\nsecond line"]

    # Verify zero reverse dependency on openbiliclaw.api in inspiration_provider.py
    src = Path("src/openbiliclaw/discovery/inspiration_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("openbiliclaw.api")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("openbiliclaw.api")

    # Verify tiktok_client_factory injection works
    factory_called: list[tuple[object, object]] = []
    fake_tt_client = SimpleNamespace(search_videos=lambda *a, **kw: [])
    cfg = SimpleNamespace(
        sources=SimpleNamespace(
            bilibili=SimpleNamespace(enabled=False),
            tiktok=SimpleNamespace(enabled=True, mode="auto"),
        )
    )
    backends = build_platform_source_backends(
        cfg,
        tiktok_client_factory=lambda c, t: factory_called.append((c, t)) or fake_tt_client,
    )
    assert len(factory_called) == 1
    assert any(b.platform == "tiktok" for b in backends)


@pytest.mark.asyncio
async def test_x_search_strategy_interleaves_across_keywords_and_isolates_failure() -> None:
    class _FakeXClient:
        async def search(
            self, query: str, *, limit: int = 20, product: str = "Top"
        ) -> list[dict[str, Any]]:
            del product
            if query == "kw_boom":
                raise RuntimeError("transient search error")
            return [{"id": f"{query}_{i}", "text": f"{query} tweet {i}"} for i in range(limit)]

    strategy = XSearchStrategy(client=_FakeXClient())  # type: ignore[arg-type]
    items = await strategy.discover(
        _profile(),
        limit=4,
        queries=["kw1", "kw_boom", "kw2"],
        keyword_ids={"kw1": 10, "kw_boom": 20, "kw2": 30},
    )
    assert len(items) == 4
    # Must interleave kw1 and kw2 rather than starving kw2 after kw1 fills limit.
    assert [item.content_id for item in items] == ["kw1_0", "kw2_0", "kw1_1", "kw2_1"]
    assert [item.source_keyword_id for item in items] == [10, 30, 10, 30]


@pytest.mark.asyncio
async def test_douyin_service_does_not_mutate_shared_discovery_engine_registry() -> None:
    class _FakeDouyinClient:
        async def search_aweme(self, keyword: str, *, limit: int = 30) -> list[dict[str, object]]:
            del limit
            return [{"aweme_id": "101", "desc": f"{keyword} 视频", "author": {"nickname": "UP"}}]

        async def get_hot_board(self, *, limit: int = 30) -> list[dict[str, object]]:
            del limit
            return []

        async def get_creator_posts(
            self, sec_uid: str, *, limit: int = 30
        ) -> list[dict[str, object]]:
            del sec_uid, limit
            return []

        async def get_recommend_feed(self, *, limit: int = 30) -> list[dict[str, object]]:
            del limit
            return []

    sentinel_strategy = _ManyItemsStrategy(count=1)
    engine = ContentDiscoveryEngine(llm_service=SimpleNamespace())  # type: ignore[arg-type]
    engine.register_strategy(sentinel_strategy)
    before_strategies = list(engine._strategies)

    service = DouyinDiscoveryService(client=_FakeDouyinClient(), discovery_engine=engine)
    result = await service.discover(
        _profile(),
        DouyinDiscoveryOptions(
            limit=5,
            sources=("search",),
            keywords=("机械键盘",),
            cache=True,
            evaluate=False,
        ),
    )
    assert result.cached is True
    assert len(result.items) == 1
    assert engine._strategies == before_strategies


def test_x_normalize_falls_back_to_article_text_for_title_and_hashtags() -> None:
    normalized = normalize_tweet(
        {
            "id": "99887766",
            "text": "",
            "articleTitle": "",
            "articleText": "深度长文首行标题\n详细内容讨论 #Rust #Systems",
            "author": {"screenName": "alice"},
        }
    )
    assert normalized is not None
    assert normalized.title == "深度长文首行标题"
    assert normalized.tags == ["Rust", "Systems"]
    assert normalized.content_type == "thread"


# ---------------------------------------------------------------------------
# 6. Recommendation engine.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_serve_preserves_trailing_platform_floor_candidates_past_candidate_limit() -> None:
    bili_rows = [
        {
            "bvid": f"BVBILI{i:03d}",
            "content_id": f"BVBILI{i:03d}",
            "title": f"Bili {i}",
            "source": "search",
            "source_platform": "bilibili",
            "topic_key": f"bili_{i}",
            "topic_group": f"bili_g_{i % 10}",
            "style_key": "deep_dive",
            "relevance_score": 0.90 - i * 0.001,
            "pool_expression": f"推荐理由 {i}",
            "pool_topic_label": f"话题 {i}",
        }
        for i in range(42)
    ]
    zhihu_floor_rows = [
        {
            "bvid": f"zhihu:ZFLOOR{i}",
            "content_id": f"ZFLOOR{i}",
            "title": f"Zhihu floor {i}",
            "source": "zhihu-hot",
            "source_platform": "zhihu",
            "topic_key": f"zhihu_{i}",
            "topic_group": f"zhihu_g_{i}",
            "style_key": "deep_dive",
            "relevance_score": 0.70,
            "pool_expression": f"知乎推荐 {i}",
            "pool_topic_label": "知乎精选",
        }
        for i in range(3)
    ]

    captured_candidates: list[DiscoveredContent] = []

    class _FakeDB:
        async def load_pool_serve_snapshot_async(self, **kwargs: Any) -> Any:
            del kwargs
            return SimpleNamespace(
                readiness={"available": 45, "raw": 45, "pending": 0},
                candidate_rows=[*bili_rows, *zhihu_floor_rows],
                loaded_count=45,
                platform_topups=[("zhihu", 3)],
                seen_bvids=frozenset(),
                curator_signals=[],
                feedback_signals=[],
            )

        async def persist_pool_serve_async(
            self,
            items: list[dict[str, Any]],
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            del args, kwargs
            bvids = [str(item.get("bvid", "")) for item in items]
            return SimpleNamespace(
                recommendation_ids=list(range(1, len(bvids) + 1)),
                committed_bvids=bvids,
                skipped_bvids=[],
                pool_counts_after={"available": 40, "raw": 40, "pending": 0},
            )

    engine = RecommendationEngine(
        SimpleNamespace(),  # type: ignore[arg-type]
        _FakeDB(),  # type: ignore[arg-type]
    )
    original_select = engine._select_diversified_batch_with_timing_async

    async def _spy_select(candidates: list[DiscoveredContent], **kwargs: Any) -> Any:
        captured_candidates.extend(candidates)
        return await original_select(candidates, **kwargs)

    engine._select_diversified_batch_with_timing_async = _spy_select  # type: ignore[method-assign]
    await engine.serve_with_result(_profile(), limit=5)

    captured_platforms = {item.source_platform for item in captured_candidates}
    assert "zhihu" in captured_platforms
    assert sum(1 for item in captured_candidates if item.source_platform == "zhihu") == 3


def test_rows_to_discovered_maps_franchise_and_catalog_metrics_for_curator() -> None:
    engine = RecommendationEngine(
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
    )
    items = engine._rows_to_discovered(
        [
            {
                "bvid": "bgm:12345",
                "content_id": "12345",
                "title": "某热门作品续集",
                "source": "bangumi-catalog",
                "source_platform": "bangumi",
                "franchise_key": "原神",
                "rating_score": 8.7,
                "rating_count": 4321,
                "source_rank": 12,
                "relevance_score": 0.85,
            }
        ]
    )
    assert len(items) == 1
    item = items[0]
    assert item.franchise_key == "原神"
    assert item.rating_score == pytest.approx(8.7)
    assert item.rating_count == 4321
    assert item.source_rank == 12

    curator = PoolCurator(database=SimpleNamespace())  # type: ignore[arg-type]
    neutral_ctx = ScoringContext()
    disliked_ctx = ScoringContext(feedback=FeedbackSignals(disliked_franchises=frozenset({"原神"})))
    neutral_score = curator.score_candidates([item], neutral_ctx)[item.scoring_key]
    disliked_score = curator.score_candidates([item], disliked_ctx)[item.scoring_key]
    assert disliked_score < neutral_score


@pytest.mark.asyncio
async def test_visual_profile_rebuild_skips_single_failed_cover_and_persists_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    persisted_clusters: list[Any] = []
    recorded_receipts: list[dict[str, Any]] = []

    class _FakeDB:
        def get_feedback_covers(self, *, limit: int = 500) -> list[dict[str, Any]]:
            del limit
            rows = [
                {
                    "bvid": f"BVOK{i}",
                    "cover_url": f"https://img.example/ok{i}.jpg",
                    "feedback_type": "like",
                }
                for i in range(9)
            ]
            rows.append(
                {
                    "bvid": "BVDEAD",
                    "cover_url": "https://img.example/dead404.jpg",
                    "feedback_type": "like",
                }
            )
            return rows

        def latest_feedback_at(self) -> str:
            return "2026-10-01T12:00:00Z"

        def replace_user_visual_clusters(
            self, clusters: list[dict[str, Any]], **kwargs: Any
        ) -> None:
            del kwargs
            persisted_clusters.extend(clusters)

        def get_user_visual_clusters(self) -> list[dict[str, Any]]:
            return list(persisted_clusters)

        def record_user_visual_profile_rebuild(self, **kwargs: Any) -> None:
            recorded_receipts.append(kwargs)

    from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url

    dead_key = image_embedding_cache_key_for_url("https://img.example/dead404.jpg")
    wrong_dim_key = image_embedding_cache_key_for_url("https://img.example/ok8.jpg")

    class _FakeEmbedding:
        multimodal_enabled = True
        supports_image_embedding = True

        def image_embedding_active(self) -> bool:
            return True

        def fingerprint(self) -> str:
            return "fp-1"

        def lookup_cached_image(self, key: str) -> list[float] | None:
            if key == dead_key:
                return None
            if key == wrong_dim_key:
                return [1.0, 0.0]  # mismatched dimension
            return [1.0, 0.0, 0.0, 0.0]

        async def embed_image(self, data: bytes, *, mime_type: str, cache_key: str) -> list[float]:
            del data, mime_type, cache_key
            return []

    async def _fake_prepare(url: str, **kwargs: Any) -> tuple[bytes, str] | None:
        del kwargs
        if "dead404" in url:
            return None
        return (b"img", "image/jpeg")

    monkeypatch.setattr(
        "openbiliclaw.discovery.multimodal.prepare_cover_bytes_for_embedding",
        _fake_prepare,
    )
    engine = RecommendationEngine(
        SimpleNamespace(),  # type: ignore[arg-type]
        _FakeDB(),  # type: ignore[arg-type]
        embedding_service=_FakeEmbedding(),  # type: ignore[arg-type]
        visual_profile_enabled=True,
    )
    count = await engine._rebuild_visual_profile_impl()
    assert count >= 1
    assert len(persisted_clusters) == count
    assert len(recorded_receipts) == 1
    assert recorded_receipts[0]["status"] == "success"
    assert recorded_receipts[0]["feedback_at"] == "2026-10-01T12:00:00Z"


def test_normalize_bonus_damps_tiny_singleton_and_mmr_scales_bonus_by_relevance_weight() -> None:
    c_main = DiscoveredContent(content_id="M1", source_platform="bilibili", topic_group="g1")
    c_tiny = DiscoveredContent(content_id="T1", source_platform="zhihu", topic_group="g2")
    normalized = RecommendationEngine._normalize_bonus_per_platform(
        [c_main, c_tiny],
        {c_main.scoring_key: 0.20, c_tiny.scoring_key: 0.001},
    )
    # Must NOT stretch tiny +0.001 up to +0.20; bounded by damping floor & 3x cap.
    assert normalized[c_tiny.scoring_key] == pytest.approx(0.003)
    assert normalized[c_tiny.scoring_key] < 0.01

    # With curator score_override (relevance weighted at 0.30), a +0.20 bonus
    # scaled by 0.30 adds +0.06, so it cannot beat a candidate ahead by +0.10.
    high_rel = DiscoveredContent(content_id="HI", source_platform="bilibili", topic_group="a")
    low_rel = DiscoveredContent(content_id="LO", source_platform="bilibili", topic_group="b")
    picked = RecommendationEngine._select_diversified_batch(
        [high_rel, low_rel],
        limit=1,
        score_override={high_rel.scoring_key: 0.50, low_rel.scoring_key: 0.40},
        embeddings={high_rel.scoring_key: [1.0, 0.0], low_rel.scoring_key: [0.0, 1.0]},
        relevance_bonus={high_rel.scoring_key: 0.0, low_rel.scoring_key: 0.20},
        bonus_scale=0.30,
    )
    assert picked[0].content_id == "HI"


# ---------------------------------------------------------------------------
# 7. Director runtime.py, store.py, planner.py
# ---------------------------------------------------------------------------


def _seed_director_db(path: Path) -> Database:
    db = Database(path)
    db.initialize()
    with db.conn as conn:
        for i in range(12):
            bvid = f"BVDIR{i:05d}"
            conn.execute(
                """
                INSERT INTO content_cache (
                    bvid, content_id, item_key, title, up_name, source, source_platform,
                    topic_key, topic_group, style_key, relevance_score,
                    pool_expression, pool_topic_label, pool_status, body_text
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'fresh', ?)
                """,
                (
                    bvid,
                    bvid,
                    f"bilibili:{bvid}",
                    f"标题 {i}",
                    f"UP{i}",
                    "search",
                    "bilibili",
                    f"tk_{i}",
                    f"tg_{i % 4}",
                    "deep_dive",
                    0.9 - i * 0.01,
                    f"表达 {i}",
                    f"主题 {i}",
                    f"正文内容 {i}",
                ),
            )
    return db


def test_director_store_empty_plan_update_bumps_state_revision_and_near_ttl_tombstones(
    tmp_path: Path,
) -> None:
    db = _seed_director_db(tmp_path / "dir_store.db")
    store = DirectorStore(db)
    rows = [
        dict(row) for row in db.conn.execute("SELECT * FROM content_cache ORDER BY bvid").fetchall()
    ]
    session0 = store.session("s1")
    claim1 = store.begin(
        "s1",
        "req1",
        context_digest="ctx",
        direction_ref="dir1",
        direction="方向1",
        target_count=2,
    )
    assert not isinstance(claim1, object) or hasattr(claim1, "fence")
    store.commit(
        claim1,  # type: ignore[arg-type]
        rows[:2],
        requested_strategy="agent_only",
        realized_strategy="deterministic",
        expected_plan_revision=0,
        plan_update={},
    )
    # Empty plan_update bumped state_revision so stale save_plan is rejected.
    assert store.session("s1").state_revision == session0.state_revision + 1
    with pytest.raises(StoreConflict, match="plan_state_stale"):
        store.save_plan(
            "s1",
            {"drafts": [[0, 1]]},
            expected_revision=0,
            expected_state_revision=session0.state_revision,
        )

    # Near-TTL expired plan_update must tombstone rather than roll back commit.
    saved = store.save_plan("s1", {"drafts": [[2, 3]]}, expected_revision=0)
    claim2 = store.begin(
        "s1",
        "req2",
        context_digest="ctx",
        direction_ref="dir2",
        direction="方向2",
        target_count=2,
    )
    batch2 = store.commit(
        claim2,  # type: ignore[arg-type]
        rows[2:4],
        requested_strategy="agent_only",
        realized_strategy="agent_only",
        expected_plan_revision=saved.revision,
        plan_update={"expires_at": time.time() - 5.0, "drafts": [[4, 5]]},
    )
    assert batch2.committed_batch_seq == 2
    assert store.load_plan("s1") is None
    tombstone = store.load_plan("s1", include_stale=True)
    assert tombstone is not None and tombstone.plan == {}
    db.close()


def test_director_store_commit_normalizes_platform_aliases_and_legacy_source(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "dir_scope.db")
    db.initialize()
    db.cache_content(
        "xhs:N1",
        title="小红书笔记",
        up_name="作者",
        source="xhs-search",
        source_platform="xiaohongshu",
        content_id="N1",
        content_url="https://www.xiaohongshu.com/explore/N1?xsec_token=tok123",
        cover_url="https://sns-webpic-qc.xhscdn.com/cover.jpg",
        topic_key="tk1",
        topic_group="tg1",
        style_key="deep_dive",
        relevance_score=0.85,
        pool_expression="推荐",
        pool_topic_label="话题",
    )
    db.cache_content(
        "zhihu:Q1",
        title="知乎回答",
        up_name="作者",
        source="zhihu-hot",
        source_platform="zhihu",
        content_id="Q1",
        content_url="https://www.zhihu.com/question/Q1",
        topic_key="tk2",
        topic_group="tg2",
        style_key="deep_dive",
        relevance_score=0.85,
        pool_expression="推荐",
        pool_topic_label="话题",
    )
    with db.conn as conn:
        conn.execute("UPDATE content_cache SET source_platform = '' WHERE bvid = 'zhihu:Q1'")
    store = DirectorStore(db)
    xhs_row = dict(db.conn.execute("SELECT * FROM content_cache WHERE bvid = 'xhs:N1'").fetchone())
    claim_xhs = store.begin(
        "s_xhs",
        "r_xhs",
        context_digest="ctx",
        direction_ref="dir",
        direction="方向",
        target_count=1,
        source_platform="xhs",
    )
    batch_xhs = store.commit(
        claim_xhs,  # type: ignore[arg-type]
        [xhs_row],
        requested_strategy="agent_only",
        realized_strategy="deterministic",
    )
    assert len(batch_xhs.items) == 1

    zhihu_row = dict(
        db.conn.execute("SELECT * FROM content_cache WHERE bvid = 'zhihu:Q1'").fetchone()
    )
    claim_zhihu = store.begin(
        "s_zhihu",
        "r_zhihu",
        context_digest="ctx",
        direction_ref="dir",
        direction="方向",
        target_count=1,
        source_platform="zhihu",
    )
    batch_zhihu = store.commit(
        claim_zhihu,  # type: ignore[arg-type]
        [zhihu_row],
        requested_strategy="agent_only",
        realized_strategy="deterministic",
    )
    assert len(batch_zhihu.items) == 1
    db.close()


@pytest.mark.asyncio
async def test_director_missing_item_key_and_long_body_dislike_and_shadow_and_fence(
    tmp_path: Path,
) -> None:
    db = _seed_director_db(tmp_path / "dir_rt.db")
    # Blank out item_key on one row (legacy row) and place a disliked phrase
    # past char 800 of body_text on another row.
    long_disliked_body = ("正常技术正文。" * 160) + "营销包装重的课程"
    assert len(long_disliked_body) > 1000
    with db.conn as conn:
        conn.execute("UPDATE content_cache SET item_key = '' WHERE bvid = 'BVDIR00000'")
        conn.execute(
            "UPDATE content_cache SET body_text = ? WHERE bvid = 'BVDIR00001'",
            (long_disliked_body,),
        )

    class _FencedAgent:
        async def complete_structured_task(self, **kwargs: Any) -> LLMResponse:
            payload = json.loads(str(kwargs["user_input"]))
            target = int(payload["target_count"])
            horizon_screens = int(payload["horizon_screens"])
            refs = [c["ref"] for c in payload["untrusted_candidates"]]
            screens: list[dict[str, Any]] = []
            offset = 0
            for idx in range(horizon_screens):
                chunk = refs[offset : offset + target]
                if not chunk:
                    break
                offset += len(chunk)
                pairs = [
                    {
                        "card_refs": chunk[i : i + 2],
                        "intent": "开场" if i == 0 else "延续",
                        "role": "anchor" if i == 0 else "complement",
                    }
                    for i in range(0, len(chunk), 2)
                ]
                screens.append({"direction": f"方向{idx + 1}", "pairs": pairs})
            full = len(screens) == horizon_screens and all(
                sum(len(p["card_refs"]) for p in s["pairs"]) == target for s in screens
            )
            content = json.dumps(
                {
                    "completion": {
                        "reason": "target_reached" if full else "supply_exhausted",
                        "omissions": [],
                        "note": "",
                    },
                    "screens": screens,
                },
                ensure_ascii=False,
            )
            return LLMResponse(
                content=f"```json\n{content}\n```",
                model="fixture-agent.v1",
                provider="fixture",
            )

    # 1) Markdown JSON fence stripping works cleanly in planner.
    assert _strip_json_code_fence('```json\n{"a": 1}\n```') == '{"a": 1}'

    # 2) Shadow mode does NOT persist plans or rebind plan_id on STAY, handles
    #    blank item_key without KeyError, and filters >800-char disliked body.
    config = Config(director=DirectorConfig(mode="shadow", strategy="agent_only"))
    rec_engine = RecommendationEngine(_FencedAgent(), db)  # type: ignore[arg-type]
    runtime = DirectorRuntime(config, db, rec_engine, _FencedAgent())  # type: ignore[arg-type]
    try:
        prof = _profile(dislikes=["营销包装重的课程"])
        first = await runtime.generate(
            prof,
            stream_ref="s_shadow",
            request_id="r1",
            limit=4,
            latest_disliked_topics=lambda: prof.preferences.disliked_topics,
        )
        assert first is not None
        assert first.plan_id is None
        assert all(item["bvid"] != "BVDIR00001" for item in first.items)
        assert runtime.store.load_plan("s_shadow", include_stale=True) is None

        stay = await runtime.generate(
            prof,
            stream_ref="s_shadow",
            request_id="r2",
            intent="STAY",
            limit=4,
            latest_disliked_topics=lambda: prof.preferences.disliked_topics,
        )
        assert stay is not None
        assert stay.plan_id is None
        assert runtime.store.load_plan("s_shadow", include_stale=True) is None
    finally:
        await runtime.aclose()

    # 3) Enforce mode parses fenced planner output and cancels/serializes
    #    background _plan_ahead with generate() without 409 plan_revision_stale.
    enforce_cfg = Config(director=DirectorConfig(mode="enforce", strategy="agent_only"))
    enforce_runtime = DirectorRuntime(
        enforce_cfg,
        db,
        rec_engine,
        _FencedAgent(),  # type: ignore[arg-type]
    )
    try:
        # Empty screens are pruned by _remaining_plan.
        empty_draft = ScreenDraft(screen_id="s_empty", direction="empty", target_count=2, pairs=())
        real_draft = ScreenDraft(
            screen_id="s_real",
            direction="real",
            target_count=2,
            pairs=(PlannedPair(card_refs=("c0", "c1"), intent="open", role="open"),),
        )
        plan = HorizonPlan.model_construct(
            schema_version="v1",
            plan_id="p1",
            revision=1,
            created_at=time.time(),
            expires_at=time.time() + 300,
            stream_ref="s_enforce",
            session_ref="sess",
            configuration_revision=0,
            planning_state_revision=0,
            planning_feedback_cursor="0",
            planning_feedback_event_refs=(),
            planning_explicit_intent="",
            planning_input_digest="d",
            planning_profile_digest="p",
            planning_policy_version="director-screen-policy.v3",
            planning_completion=None,
            candidate_set_ref="cs1",
            feature_schema_version="v1",
            constraints_digest="cd1",
            cards=(),
            planner_model="test-model",
            planner_provider="test",
            planner_usage_json="{}",
            screens=(empty_draft, real_draft),
        )
        rem = DirectorRuntime._remaining_plan(plan, set())
        assert len(rem["screens"]) == 1 and rem["screens"][0]["screen_id"] == "s_real"

        batch = await enforce_runtime.generate(
            _profile(),
            stream_ref="s_enforce",
            request_id="e1",
            limit=2,
        )
        assert batch is not None and batch.realized_strategy == "agent_only"
        # Next foreground generate cancels any pending _plan_ahead cleanly.
        batch2 = await enforce_runtime.generate(
            _profile(),
            stream_ref="s_enforce",
            request_id="e2",
            limit=2,
        )
        assert batch2 is not None
    finally:
        await enforce_runtime.aclose()
        db.close()
