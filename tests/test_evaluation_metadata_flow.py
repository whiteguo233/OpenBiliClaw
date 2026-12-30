"""Source metadata must reach evaluation without exposing provider internals."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openbiliclaw.discovery.candidate_pool import (
    discovered_content_to_candidate_write,
    row_to_discovered_content,
)
from openbiliclaw.discovery.engine import (
    ContentDiscoveryEngine,
    DiscoveredContent,
    _batch_evaluation_content_item,
    _single_evaluation_content_summary,
)
from openbiliclaw.discovery.eval_payload import build_canonical_evaluation_batch
from openbiliclaw.discovery.jev_context import candidate_text_view
from openbiliclaw.llm.evaluation_wire import (
    EvaluationWireError,
    encode_evaluation_row_wire,
    project_evaluation_source_metadata,
    validate_canonical_evaluation_envelope,
)
from openbiliclaw.sources.github import github_repository_to_content
from openbiliclaw.sources.v2ex import v2ex_topic_to_content
from openbiliclaw.storage.database import Database

from .test_discovery_engine import _build_profile


def test_v2ex_native_replies_survive_storage_and_sparse_evaluation(tmp_path: Path) -> None:
    content = v2ex_topic_to_content(
        {"id": 123, "title": "Agent 上下文", "replies": 36, "content": "主题正文"},
        strategy="v2ex-hot",
    )
    assert content is not None
    db = Database(tmp_path / "metadata.db")
    db.initialize()
    try:
        write = discovered_content_to_candidate_write(content)
        db.enqueue_discovery_candidates([write])
        row = db.conn.execute("SELECT * FROM discovery_candidates").fetchone()
        restored = row_to_discovered_content(dict(row))
        item = _batch_evaluation_content_item(restored, source_context="search")
        canonical = build_canonical_evaluation_batch([item]).items[0]
        assert canonical["reply_count"] == 36
        assert "comment_count" not in canonical
    finally:
        db.close()


def test_github_activity_and_license_reach_every_evaluator_without_identity() -> None:
    fixture = Path(__file__).parent / "fixtures/github/search_repositories_page.json"
    repo = json.loads(fixture.read_text())["items"][0]
    repo.update({"archived": True, "fork": False, "disabled": False})
    content = github_repository_to_content(repo, strategy="github-search")
    assert content is not None
    content.source_metadata["access_token"] = "must-never-reach-the-model"
    for item in (
        _single_evaluation_content_summary(content),
        _batch_evaluation_content_item(content, source_context="search"),
    ):
        metadata = item["source_metadata"]
        assert metadata["pushed_at"] == repo["pushed_at"]
        assert metadata["archived"] is True
        assert metadata["fork"] is False
        assert metadata["license"]["spdx_id"] == repo["license"]["spdx_id"]
        assert "repository_id" not in metadata
        assert "access_token" not in metadata
        view = candidate_text_view(item)
        assert view is not None
        assert view.content["source_metadata"] == metadata
        batch = build_canonical_evaluation_batch([item])
        assert batch.items[0]["source_metadata"] == metadata
        assert batch.items[0]["published_at"] == repo["created_at"]
        detached = batch.as_payload()
        detached["items"][0]["source_metadata"]["license"]["spdx_id"] = "mutated"
        assert batch.items[0]["source_metadata"]["license"]["spdx_id"] != "mutated"


@pytest.mark.parametrize("field", ["reply_count", "retweet_count", "bookmark_count"])
def test_native_interaction_counts_are_preserved_and_cannot_silently_enter_v1(field: str) -> None:
    batch = build_canonical_evaluation_batch(
        [{"source_platform": "twitter", "content_type": "post", "title": "t", field: 7}]
    )
    assert batch.items[0][field] == 7
    with pytest.raises(EvaluationWireError, match=f"does not support {field}"):
        encode_evaluation_row_wire(batch.as_payload())


def test_relative_publication_label_is_preserved_without_inventing_a_date() -> None:
    item = {"source_platform": "douyin", "content_type": "video", "published_label": "昨天"}
    assert build_canonical_evaluation_batch([item]).items[0]["published_label"] == "昨天"
    item["published_at"] = "2026-11-05T08:00:00Z"
    assert "published_label" not in build_canonical_evaluation_batch([item]).items[0]


def test_source_metadata_projection_rejects_unknown_or_invalid_values() -> None:
    unsafe = {
        "archived": "false",
        "fork": False,
        "forks_count": True,
        "open_issues_count": -1,
        "watchers_count": 0,
        "language": "Py\x00thon",
        "license": {"spdx_id": "MIT", "url": "private-url"},
        "access_token": "secret",
        "repository_id": "internal-id",
    }
    projected = project_evaluation_source_metadata("github", unsafe)
    assert projected == {
        "fork": False,
        "watchers_count": 0,
        "language": "Python",
        "license": {"spdx_id": "MIT"},
    }
    assert project_evaluation_source_metadata("tiktok", unsafe) == {}
    envelope = build_canonical_evaluation_batch(
        [
            {"source_platform": "github", "content_type": "repository", "source_metadata": unsafe},
        ]
    ).as_payload()
    envelope["items"][0]["source_metadata"]["access_token"] = "secret"
    with pytest.raises(EvaluationWireError, match="canonical source fields"):
        validate_canonical_evaluation_envelope(envelope)


def test_sparse_system_prompt_matches_reviewed_golden() -> None:
    from openbiliclaw.llm.prompts import _SPARSE_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT

    golden = Path(__file__).parent / "golden/evaluation/sparse-system-v9.txt"
    assert golden.read_text() == _SPARSE_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT


def test_sparse_rubric_keeps_taxonomies_without_example_predictions() -> None:
    from openbiliclaw.discovery.style_keys import VALID_STYLE_KEYS
    from openbiliclaw.discovery.temporal import TEMPORAL_CLASSES, TEMPORAL_VALIDITY_MODES
    from openbiliclaw.llm.prompts import _SPARSE_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT

    system = _SPARSE_BATCH_CONTENT_EVALUATION_SYSTEM_PROMPT
    previous = Path(__file__).parent / "golden/evaluation/sparse-system-v7.txt"
    assert len(system.encode()) * 2 < previous.stat().st_size
    for key in VALID_STYLE_KEYS | TEMPORAL_CLASSES | TEMPORAL_VALIDITY_MODES:
        assert key in system
    for hint in ("disliked_topics", "negative_examples", "mode=explore", "mode=normal"):
        assert hint in system
    schema = system.split("<output_schema>")[1].split("</output_schema>")[0]
    # Demonstration scores, evidence or IDs can leak into the actual batch.
    assert '"score":' not in system and '"id":' not in system
    assert '"temporal_evidence":' not in system
    assert set(schema.strip().splitlines()[-1].split(", ")) == {
        "id",
        "score",
        "reason",
        "topic_group",
        "style_key",
        "franchise_key",
        "temporal_class",
        "temporal_confidence",
        "temporal_reason",
        "temporal_validity_mode",
        "temporal_valid_until",
        "temporal_scope",
        "temporal_evidence",
        "temporal_state",
    }


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.asyncio
async def test_long_source_bodies_split_at_the_real_free_model_context_guard(wrapped: bool) -> None:
    from openbiliclaw.llm.service import LLMProviderExecutionError
    from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError
    from openbiliclaw.llm.sponsored_profiles import approved_registry
    from openbiliclaw.llm.sponsored_provider import SponsoredProvider

    contract = next(c for c in approved_registry() if c.task_id == "llm.structured")
    attempted_sizes: list[int] = []
    successful_bodies: dict[str, str] = {}

    class ContextGuardService:
        async def complete_structured_task(self, **kwargs):
            user = kwargs["user_input"]
            block = user.split("<content_batch>", 1)[1].split("</content_batch>", 1)[0]
            items = json.loads(block)["items"]
            attempted_sizes.append(len(items))
            payload = {
                "messages": [
                    {"role": "system", "content": kwargs["system_instruction"]},
                    {"role": "user", "content": user},
                ],
                "max_tokens": kwargs["max_tokens"],
            }
            try:
                SponsoredProvider._check_context(contract, payload)
            except SponsoredRequestTooLargeError as exc:
                if wrapped:
                    raise LLMProviderExecutionError("provider task failed") from exc
                raise
            successful_bodies.update({item["title"]: item["body_text"] for item in items})
            return SimpleNamespace(
                content=json.dumps(
                    [{"id": item["id"], "score": 0.73, "reason": "batch"} for item in items]
                )
            )

    contents = [
        DiscoveredContent(
            bvid=f"note-{i}",
            title=f"note-{i}",
            body_text="长" * 8000,
            source_platform="xiaohongshu",
            content_type="note",
        )
        for i in range(8)
    ]
    engine = ContentDiscoveryEngine(llm_service=ContextGuardService())
    scores = await engine._evaluate_batch(
        contents,
        _build_profile(),
        negative_examples=[],
        apply_batch_caps=False,
    )
    assert scores == [0.73] * 8
    assert attempted_sizes[0] == 8
    assert 1 < len(attempted_sizes) <= 7
    assert max(attempted_sizes[1:]) <= 4
    assert successful_bodies == {item.title: item.body_text for item in contents}


@pytest.mark.parametrize(
    ("count", "limits"),
    [(1, {}), (2, {"max_extra_requests": 0}), (2, {"max_split_depth": 0})],
)
@pytest.mark.asyncio
async def test_unsplittable_input_keeps_actionable_error(count, limits) -> None:
    from unittest.mock import AsyncMock

    from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError

    engine = ContentDiscoveryEngine(llm_service=SimpleNamespace())
    engine._evaluate_batch_once = AsyncMock(side_effect=SponsoredRequestTooLargeError("too large"))
    with pytest.raises(SponsoredRequestTooLargeError):
        await engine._evaluate_batch(
            [DiscoveredContent(bvid=f"note-{i}", title="long source") for i in range(count)],
            _build_profile(),
            **limits,
        )
    assert engine._evaluate_batch_once.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("extra_requests", [1, 2])
async def test_input_split_budget_cannot_silently_drop_an_unattempted_member(
    extra_requests,
) -> None:
    from unittest.mock import AsyncMock

    from openbiliclaw.llm.sponsored_errors import SponsoredRequestTooLargeError

    engine = ContentDiscoveryEngine(llm_service=SimpleNamespace())
    engine._evaluate_batch_once = AsyncMock(
        side_effect=[SponsoredRequestTooLargeError("too large"), [0.73], [0.47]],
    )
    items = [DiscoveredContent(bvid=f"note-{i}", title="long source") for i in range(2)]
    evaluation = engine._evaluate_batch(
        items, _build_profile(), max_extra_requests=extra_requests, apply_batch_caps=False
    )
    if extra_requests == 1:
        # If both halves cannot run, even a successful first request would
        # be thrown away. Preserve the error without spending that request.
        with pytest.raises(SponsoredRequestTooLargeError, match="too large"):
            await evaluation
        assert engine._evaluate_batch_once.await_count == 1
    else:
        assert await evaluation == [0.73, 0.47]
        assert engine._evaluate_batch_once.await_count == 3
