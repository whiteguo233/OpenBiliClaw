"""Regression tests covering all Soul & Memory audit fixes."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.memory.json_state import (
    read_json_state,
    update_json_state,
    write_json_atomic,
)
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.soul import taxonomy
from openbiliclaw.soul.avoidance_speculator import AvoidanceSpeculator
from openbiliclaw.soul.cognition_cycle import CognitionCycle
from openbiliclaw.soul.confusion import ConfusionManager
from openbiliclaw.soul.consolidator import ProfileConsolidator
from openbiliclaw.soul.dialogue import (
    _MAX_AGENT_SESSIONS,
    _MAX_DIALOGUE_HISTORY_TURNS,
    DialogueLearningMode,
    SocraticDialogue,
)
from openbiliclaw.soul.dialogue_learn_queue import DialogueJobKind, DialogueSettlementQueue
from openbiliclaw.soul.engine import SoulEngine
from openbiliclaw.soul.insight_analyzer import InsightAnalyzer
from openbiliclaw.soul.layer_updaters import _update_interest, _update_role
from openbiliclaw.soul.pipeline import (
    LayerThreshold,
    OnionLayer,
    ProfileUpdatePipeline,
    SignalType,
    signals_from_events,
)
from openbiliclaw.soul.preference_analyzer import PreferenceAnalyzer
from openbiliclaw.soul.profile import (
    AwarenessNote,
    InsightHypothesis,
    InterestDomain,
    OnionProfile,
    interest_tag_from_dict,
)
from openbiliclaw.soul.profile_builder import ProfileBuilder
from openbiliclaw.soul.speculator import (
    InterestSpeculator,
    SpeculativeInterest,
    SpeculativeSpecific,
    SpeculatorTickResult,
)
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


class _StubService:
    def __init__(self, responses: list[str] | str = "{}") -> None:
        self._responses = [responses] if isinstance(responses, str) else list(responses)
        self.calls = 0

    async def complete_structured_task(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return LLMResponse(content=self._responses[idx], provider="stub")

    async def complete(self, *_args: Any, **_kwargs: Any) -> LLMResponse:
        return await self.complete_structured_task(*_args, **_kwargs)


class _FailingService:
    async def complete_structured_task(self, **_kwargs: Any) -> LLMResponse:
        raise RuntimeError("transient 502 error")

    async def complete(self, **_kwargs: Any) -> LLMResponse:
        raise RuntimeError("transient 502 error")


# ---------------------------------------------------------------------------
# 1. DialogueSettlementQueue.submit max_depth guard before registry writes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dialogue_settlement_queue_max_depth_does_not_poison_anchor_registry() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def _dispatcher(job: Any) -> None:
        started.set()
        await release.wait()

    queue = DialogueSettlementQueue(dispatcher=_dispatcher, max_depth=1)
    queue.start()
    try:
        # Fill the active worker + 1 queued item so qsize() == max_depth == 1
        first = queue.submit(DialogueJobKind.LEARN, {"user_message": "m0"}, completion=False)
        assert first is not None
        await started.wait()
        second = queue.submit(DialogueJobKind.LEARN, {"user_message": "m1"}, completion=False)
        assert second is not None
        assert queue._queue.qsize() == 1

        seq_before = queue._next_sequence
        heads_before = dict(queue._registry._heads)
        entries_before = dict(queue._registry._entries)

        # Anchor-establishing non-completion job dropped at max_depth must NOT
        # mutate sequence, _heads, or _entries.
        dropped = queue.submit(
            DialogueJobKind.ANCHOR_ESTABLISH,
            {"kind": "confusion", "ref": "42", "origin_turn_id": "t1"},
            completion=False,
        )
        assert dropped is None
        assert queue._next_sequence == seq_before
        assert queue._registry._heads == heads_before
        assert queue._registry._entries == entries_before
        assert queue._dropped_jobs == 1
    finally:
        release.set()
        await queue.shutdown()


# ---------------------------------------------------------------------------
# 2. memory/json_state.py same-thread re-entrant locking (no self-deadlock)
# ---------------------------------------------------------------------------


def test_json_state_same_thread_reentrant_no_deadlock(tmp_path: Path) -> None:
    target = tmp_path / "state.json"

    def _outer_mutate(state: dict[str, Any]) -> dict[str, Any]:
        # Re-enter on the SAME path inside the same thread!
        inner = read_json_state(
            target,
            default_factory=lambda: {"count": 0},
            normalize=lambda raw: dict(raw) if isinstance(raw, dict) else {"count": 0},
        )
        write_json_atomic(target, {"count": inner["count"] + 1})
        nested = update_json_state(
            target,
            default_factory=lambda: {"count": 0},
            normalize=lambda raw: dict(raw) if isinstance(raw, dict) else {"count": 0},
            serialize=lambda s: s,
            mutate=lambda s: {"count": s["count"] + 10},
        )
        return {"count": nested["count"] + 100}

    result = update_json_state(
        target,
        default_factory=lambda: {"count": 0},
        normalize=lambda raw: dict(raw) if isinstance(raw, dict) else {"count": 0},
        serialize=lambda s: s,
        mutate=_outer_mutate,
    )
    assert result == {"count": 111}
    loaded = read_json_state(
        target,
        default_factory=dict,
        normalize=lambda raw: dict(raw) if isinstance(raw, dict) else {},
    )
    assert loaded == {"count": 111}


# ---------------------------------------------------------------------------
# 3. Speculative interest promotion syncs both preference.json and soul.json
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_speculator_promotion_syncs_preference_and_soul(tmp_path: Path) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()

    base_profile = OnionProfile()
    base_profile.interest.likes = [InterestDomain(domain="科技", weight=0.8)]
    soul_layer = memory.get_layer("soul")
    soul_layer.data.update(base_profile.to_dict())
    soul_layer.save()

    pref_layer = memory.get_layer("preference")
    pref_layer.data.update({"interests": [{"name": "科技", "category": "科技", "weight": 0.8}]})
    pref_layer.save()

    class _FakeSpeculator:
        def observe(self, _events: Any) -> None:
            return None

        async def tick(self, _profile: OnionProfile, **_kwargs: Any) -> SpeculatorTickResult:
            # Simulate a concurrent soul.json update happening while tick() awaits LLM!
            concurrent_profile = OnionProfile.from_dict(memory.get_layer("soul").data)
            concurrent_profile.role.life_stage = "研究生"
            sl = memory.get_layer("soul")
            sl.data.clear()
            sl.data.update(concurrent_profile.to_dict())
            sl.save()
            return SpeculatorTickResult(
                promoted=[
                    SpeculativeInterest(
                        domain="手冲咖啡",
                        reason="近期多次互动",
                        confirmation_count=3,
                        confirmation_source="probe_confirmed",
                        specifics=[SpeculativeSpecific(name="瑰夏豆")],
                        created_at="2026-08-01T00:00:00",
                        confirmed_at="2026-08-05T12:00:00",
                    )
                ]
            )

    svc = _StubService()
    pipeline = ProfileUpdatePipeline(
        memory=memory,
        preference_analyzer=PreferenceAnalyzer(registry=svc),
        profile_builder=ProfileBuilder(registry=svc),
        speculator=_FakeSpeculator(),  # type: ignore[arg-type]
    )
    from openbiliclaw.soul.pipeline import FlushResult

    flush_res = FlushResult()
    await pipeline._run_speculator_tick(flush_res)

    # 1. Both soul.json and preference.json contain the promoted interest.
    saved_soul = OnionProfile.from_dict(memory.get_layer("soul").data)
    assert any(d.domain == "手冲咖啡" for d in saved_soul.interest.likes)
    # Concurrent soul.json update during await tick() was NOT clobbered!
    assert saved_soul.role.life_stage == "研究生"

    saved_pref = memory.get_layer("preference").data
    pref_names = {item["name"] for item in saved_pref.get("interests", [])}
    assert "手冲咖啡" in pref_names
    assert "瑰夏豆" in pref_names

    # 2. A subsequent populate_from_flat_preference() does NOT wipe the promoted interest.
    saved_soul.populate_from_flat_preference(saved_pref)
    assert any(d.domain == "手冲咖啡" for d in saved_soul.interest.likes)


# ---------------------------------------------------------------------------
# 4. Event / feedback loss prevention & soul.json sync on non-headline changes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_interest_and_role_do_not_swallow_exceptions(tmp_path: Path) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()
    failing = _FailingService()
    profile = OnionProfile()

    with pytest.raises(RuntimeError, match="transient 502 error"):
        await _update_interest(
            signals=[{"payload": {"event_type": "view", "title": "测试视频"}}],
            profile=profile,
            memory=memory,
            preference_analyzer=PreferenceAnalyzer(registry=failing),
            profile_builder=ProfileBuilder(registry=failing),
        )

    with pytest.raises(RuntimeError, match="transient 502 error"):
        await _update_role(
            signals=[{"payload": {"event_type": "view", "title": "求职面试"}}],
            profile=profile,
            memory=memory,
            preference_analyzer=PreferenceAnalyzer(registry=failing),
            profile_builder=ProfileBuilder(registry=failing),
        )


@pytest.mark.asyncio
async def test_pipeline_restores_signals_on_cancelled_error_and_syncs_style(
    tmp_path: Path,
) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()
    svc = _StubService(
        json.dumps(
            {
                "interests": [],
                "style": {"preferred_duration": "long", "depth_preference": 0.9},
                "exploration_openness": 0.85,
            }
        )
    )
    pipeline = ProfileUpdatePipeline(
        memory=memory,
        preference_analyzer=PreferenceAnalyzer(registry=svc),
        profile_builder=ProfileBuilder(registry=svc),
        thresholds={
            OnionLayer.INTEREST: LayerThreshold(
                min_signals=1, min_interval_seconds=0, max_buffer_size=50
            ),
            OnionLayer.SURFACE: LayerThreshold(
                min_signals=999, min_interval_seconds=9999, max_buffer_size=50
            ),
            OnionLayer.ROLE: LayerThreshold(
                min_signals=999, min_interval_seconds=9999, max_buffer_size=50
            ),
        },
    )

    # First verify CancelledError restores drained signals and propagates.
    from openbiliclaw.soul import layer_updaters as lu_mod

    orig_update = lu_mod.update_layer

    async def _cancel_me(**_kwargs: Any) -> Any:
        raise asyncio.CancelledError()

    sig = signals_from_events([{"event_type": "feedback", "title": "重要反馈"}])[0]
    buf = pipeline._buffers[OnionLayer.INTEREST.value]
    buf.signals.append(
        {"id": "fb-1", "signal_type": SignalType.FEEDBACK.value, "payload": sig.payload}
    )
    lu_mod.update_layer = _cancel_me  # type: ignore[assignment]
    try:
        with pytest.raises(asyncio.CancelledError):
            await pipeline._update_layer(OnionLayer.INTEREST, buf)
    finally:
        lu_mod.update_layer = orig_update  # type: ignore[assignment]
    assert len(buf.signals) == 1
    assert buf.signals[0]["id"] == "fb-1"

    # Now run real update where ONLY style/openness change (no new interests):
    # soul.json MUST still be saved!
    await pipeline._update_layer(OnionLayer.INTEREST, buf)
    saved_soul = OnionProfile.from_dict(memory.get_layer("soul").data)
    assert saved_soul.surface.style.preferred_duration == "long"
    assert saved_soul.surface.exploration_openness == 0.85


# ---------------------------------------------------------------------------
# 5. Preference merging, source platform mix, event deserialization, lifecycle
# ---------------------------------------------------------------------------


def test_merge_preferences_preserves_existing_taste_and_merges_speculative() -> None:
    analyzer = PreferenceAnalyzer(_StubService())
    now = datetime(2026, 8, 10, 12, 0, 0)
    existing: dict[str, object] = {
        "interests": [{"name": "科技", "category": "科技", "weight": 0.8}],
        "style": {
            "preferred_duration": "long",
            "preferred_pace": "slow",
            "quality_sensitivity": 0.9,
            "humor_preference": 0.2,
            "depth_preference": 0.85,
        },
        "context": {
            "weekday_patterns": "通勤听长视频",
            "weekend_patterns": "深度纪录片",
            "time_of_day_patterns": "夜间为主",
            "session_type": "deep_dive",
        },
        "exploration_openness": 0.82,
        "speculative_interests": [
            {"name": "胶片摄影", "category": "生活", "weight": 0.5, "reason": "块1发现"}
        ],
    }
    # Incoming chunk omits style, context, exploration_openness and adds a new speculative item.
    normalized = analyzer._normalize_preference(
        {
            "interests": [{"name": "历史", "category": "知识", "weight": 0.7}],
            "speculative_interests": [
                {"name": "手冲咖啡", "category": "生活", "weight": 0.6, "reason": "块2发现"}
            ],
        }
    )
    merged = analyzer.merge_preferences(existing, normalized, now=now)
    assert merged["style"] == existing["style"]
    assert merged["context"] == existing["context"]
    assert merged["exploration_openness"] == 0.82
    spec_names = {item["name"] for item in merged["speculative_interests"]}  # type: ignore[index]
    assert spec_names == {"胶片摄影", "手冲咖啡"}


def test_deserialize_event_preserves_natural_language_context() -> None:
    event = {
        "event_type": "favorite",
        "context": "在小红书收藏了《手冲咖啡指南》",
        "metadata": '{"source_platform": "xiaohongshu", "feedback_type": "dislike"}',
    }
    out = SoulEngine._deserialize_event(event)
    assert out["context"] == "在小红书收藏了《手冲咖啡指南》"
    assert out["metadata"] == {"source_platform": "xiaohongshu", "feedback_type": "dislike"}

    # JSON object string in context still parses cleanly.
    json_ctx = SoulEngine._deserialize_event({"context": '{"page": "home"}', "metadata": "{}"})
    assert json_ctx["context"] == {"page": "home"}


def test_compute_source_platform_mix_and_negative_feedback_parse_top_level_and_str_metadata() -> (
    None
):
    events: list[dict[str, object]] = [
        {"event_type": "view", "source_platform": "xiaohongshu", "metadata": "{}"},
        {
            "event_type": "favorite",
            "metadata": json.dumps({"source_platform": "youtube"}),
        },
        {"event_type": "view", "metadata": {"source_platform": "x"}},
        {"event_type": "view"},
    ]
    mix = PreferenceAnalyzer.compute_source_platform_mix(events)
    assert mix == pytest.approx({"xiaohongshu": 0.25, "youtube": 0.25, "x": 0.25, "bilibili": 0.25})
    assert PreferenceAnalyzer._is_explicit_negative_feedback(
        {"event_type": "feedback", "metadata": json.dumps({"feedback_type": "dislike"})}
    )


@pytest.mark.asyncio
async def test_lifecycle_archived_protection_timestamps_and_quiet_consolidator(
    tmp_path: Path,
) -> None:
    # 1. _decay_interests protects state=="archived" and _normalize_interest keeps lifecycle fields.
    analyzer = PreferenceAnalyzer(_StubService())
    now = datetime(2026, 8, 10, 12, 0, 0)
    archived_item = {
        "name": "旧话题",
        "category": "知识",
        "weight": 0.01,
        "state": "archived",
        "evidence_count": 3,
        "last_evidence_at": "2026-01-01T00:00:00",
        "parent_topic": "知识",
        "first_seen": "2025-12-01T00:00:00",
        "last_seen": "2026-01-01T00:00:00",
    }
    decayed = analyzer._decay_interests([archived_item], now=now)
    assert len(decayed) == 1
    assert decayed[0]["name"] == "旧话题"
    assert decayed[0]["state"] == "archived"
    assert decayed[0]["evidence_count"] == 3
    assert decayed[0]["last_evidence_at"] == "2026-01-01T00:00:00"
    assert decayed[0]["parent_topic"] == "知识"

    # 2. interest_tag_from_dict parses first_seen and last_seen.
    tag = interest_tag_from_dict(archived_item)
    assert tag.first_seen == datetime(2025, 12, 1, 0, 0, 0)
    assert tag.last_seen == datetime(2026, 1, 1, 0, 0, 0)

    # 3. ProfileConsolidator.run_if_due executes scan_lifecycle even when digest is unchanged.
    memory = MemoryManager(tmp_path)
    memory.initialize()
    pref_layer = memory.get_layer("preference")
    pref_layer.data["interests"] = [
        {
            "name": "静默主题",
            "category": "科技",
            "weight": 0.8,
            "state": "active",
            "evidence_count": 5,
            "last_evidence_at": (now - timedelta(days=40)).isoformat(),
            "first_seen": (now - timedelta(days=50)).isoformat(),
            "last_seen": (now - timedelta(days=40)).isoformat(),
        }
    ]
    pref_layer.save()

    consolidator = ProfileConsolidator(
        memory=memory,
        llm_service=_StubService('{"merges": []}'),
        data_dir=tmp_path,
        min_interval_seconds=3600,
    )
    # Seed state with matching digest & policy version so run_if_due takes the clean-digest path.
    from openbiliclaw.soul.consolidator import _CONSOLIDATION_POLICY_VERSION

    consolidator._save_state(
        {
            "last_run_at": (now - timedelta(hours=24)).isoformat(),
            "last_input_digest": consolidator._input_digest(),
            "policy_version": _CONSOLIDATION_POLICY_VERSION,
        }
    )

    report = await consolidator.run_if_due(now=now)
    assert report.ran is True
    assert report.skipped_clean is False
    updated_item = memory.get_layer("preference").data["interests"][0]
    assert updated_item["state"] == "decaying"
    assert updated_item["weight"] == pytest.approx(0.4)


# ---------------------------------------------------------------------------
# 6. Insight user_verdict three links
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insight_user_verdict_three_links(tmp_path: Path) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()
    engine = SoulEngine(llm=_StubService(), memory=memory)

    hyp_text = "用户很可能将短视频作为碎片间隙里的低负荷放松方式而非深度求知途径"
    low_conf = InsightHypothesis(
        hypothesis=hyp_text,
        evidence=["连续刷短视频"],
        confidence=0.30,  # Already <= 0.35!
        validated=False,
        user_verdict="",
    )
    engine._save_insights([low_conf])
    profile = OnionProfile(active_insights=[low_conf])
    soul_layer = memory.get_layer("soul")
    soul_layer.data.update(profile.to_dict())
    soul_layer.save()

    # Link 1: Rejecting an already low-confidence hypothesis MUST still persist user_verdict!
    res = await engine.apply_feedback_object({"hypothesis": hyp_text, "signal": "reject"})
    assert res["matched"] is True
    assert res["user_verdict"] == "rejected"
    persisted = engine._load_insights()[0]
    assert persisted.user_verdict == "rejected"

    # Link 2: soul.json active_insights snapshot MUST mirror user_verdict!
    soul_profile = OnionProfile.from_dict(memory.get_layer("soul").data)
    assert soul_profile.active_insights[0].user_verdict == "rejected"

    # Link 3: Rephrased unjudged LLM hypothesis MUST fold into rejected entry, not resurrect!
    analyzer = InsightAnalyzer(_StubService("[]"))
    rephrased = InsightHypothesis(
        hypothesis="用户很可能将短视频作为碎片间隙里的低负荷放松方式而不是深度求知途径",
        evidence=["新证据"],
        confidence=0.88,
        validated=False,
        user_verdict="",
    )
    merged = analyzer.merge_insights([persisted], [rephrased])
    assert len(merged) == 1
    assert merged[0].user_verdict == "rejected"
    assert merged[0].validated is False
    assert merged[0].confidence == 0.30


# ---------------------------------------------------------------------------
# 7. Rebuild lock reset on cancellation & Speculator cooldown persistence
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_pending_rebuild_resets_flag_on_cancel(tmp_path: Path) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()
    engine = SoulEngine(llm=_StubService(), memory=memory)

    now = datetime(2026, 8, 10, 12, 0, 0)
    engine._save_rebuild_state(
        {
            "pending": {
                "set_at": (now - timedelta(hours=10)).isoformat(),
                "trigger_refs": ["hyp:1"],
                "retry_count": 0,
            }
        }
    )

    async def _cancel_execute(_refs: list[str]) -> str:
        raise asyncio.CancelledError()

    engine._execute_pending_rebuild = _cancel_execute  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await engine.run_pending_rebuild_if_due(now=now)

    assert engine._rebuild_running is False


@pytest.mark.asyncio
async def test_speculators_persist_last_generation_at_on_zero_candidates(tmp_path: Path) -> None:
    # InterestSpeculator: LLM returns empty speculations → cooldown MUST still persist!
    svc = _StubService('{"speculations": []}')
    spec = InterestSpeculator(
        llm_service=svc,
        data_dir=tmp_path,
        generation_interval_minutes=60,
    )
    profile = OnionProfile()
    profile.interest.likes = [InterestDomain(domain="科技", weight=0.9)]

    from openbiliclaw.soul.avoidance_speculator import load_avoidance_state
    from openbiliclaw.soul.speculator import load_speculative_state

    await spec.tick(profile)
    assert svc.calls == 1
    assert load_speculative_state(tmp_path).last_generation_at

    # Second immediate tick must be throttled by persisted last_generation_at!
    await spec.tick(profile)
    assert svc.calls == 1

    # AvoidanceSpeculator: LLM returns empty avoidances → cooldown MUST still persist!
    av_svc = _StubService('{"avoidances": []}')
    av = AvoidanceSpeculator(
        llm_service=av_svc,
        data_dir=tmp_path,
        generation_interval_minutes=60,
    )
    await av.tick(profile)
    assert av_svc.calls == 1
    assert load_avoidance_state(tmp_path).last_generation_at

    await av.tick(profile)
    assert av_svc.calls == 1


# ---------------------------------------------------------------------------
# 8. Confusion freeze in _update_interest + replay survives restart + syncs soul
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_confusion_freeze_and_replay_survives_restart_and_syncs_soul(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "openbiliclaw.db")
    db.initialize()
    memory = MemoryManager(tmp_path, database=db)
    memory.initialize()

    # Seed initial preference + soul
    pref = memory.get_layer("preference")
    pref.data.update({"interests": [{"name": "解压", "category": "生活", "weight": 0.4}]})
    pref.save()
    soul = memory.get_layer("soul")
    profile = OnionProfile()
    profile.populate_from_flat_preference(pref.data)
    soul.data.update(profile.to_dict())
    soul.save()

    # Create open confusion on "解压"
    cid = db.insert_confusion(topic="解压", observation="不确定是不是真喜欢")

    # 1. Main _update_interest path MUST freeze weight upgrade on "解压" and record held update
    analyzer_svc = _StubService(
        json.dumps({"interests": [{"name": "解压", "category": "生活", "weight": 0.9}]})
    )
    await _update_interest(
        signals=[{"payload": {"event_type": "view", "title": "解压视频"}}],
        profile=profile,
        memory=memory,
        preference_analyzer=PreferenceAnalyzer(registry=analyzer_svc),
        profile_builder=ProfileBuilder(registry=analyzer_svc),
    )
    # Weight on disk stays frozen at 0.4, and held update recorded!
    assert memory.get_layer("preference").data["interests"][0]["weight"] == pytest.approx(0.4)
    mgr = ConfusionManager(db)
    conf = mgr.get(cid)
    assert conf is not None
    assert len(conf.held_updates) == 1
    assert conf.held_updates[0].state == "held"

    # 2. Resolve as real_interest, then simulate restart (recover_replaying) BEFORE replay runs!
    assert mgr.resolve(cid, resolution="real_interest") == "resolved"
    recovered = mgr.recover_replaying()
    assert cid not in recovered  # NOT abandoned as applied_unverified!
    conf_after_restart = mgr.get(cid)
    assert conf_after_restart is not None
    assert conf_after_restart.held_updates[0].state == "held"
    assert conf_after_restart.held_updates[0].replay_submitted_at == ""

    # 3. Replay held updates -> applies to preference.json AND syncs soul.json!
    replay_svc = _StubService(
        json.dumps({"interests": [{"name": "解压", "category": "生活", "weight": 0.85}]})
    )
    engine = SoulEngine(llm=replay_svc, memory=memory, database=db)
    replay_res = await engine.replay_held_updates()
    assert replay_res["replayed"] == 1
    assert mgr.get(cid).held_updates[0].state == "applied"  # type: ignore[union-attr]
    # Check soul.json was synced!
    synced_soul = OnionProfile.from_dict(memory.get_layer("soul").data)
    life_dom = next(d for d in synced_soul.interest.likes if d.domain == "生活")
    assert life_dom.weight == pytest.approx(0.85)


# ---------------------------------------------------------------------------
# 9. MemoryManager clearable last_probe_kind, bounded sets, cognition ordering,
#    and cognition_cycle cross-await insight merge
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_memory_manager_runtime_state_bounds_and_cognition_cycle_reload(
    tmp_path: Path,
) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()

    # last_probe_kind can be set and explicitly cleared
    memory.save_discovery_runtime_state(
        {
            "last_probe_kind": "interest",
            "short_term_exploration_buffer": {"entries": [{"domain": "A"}, {"domain": "B"}]},
        }
    )
    assert memory.load_discovery_runtime_state()["last_probe_kind"] == "interest"

    # Clearing last_probe_kind and popping entry "A" from exploration buffer
    memory.save_discovery_runtime_state(
        {
            "last_probe_kind": "",
            "short_term_exploration_buffer": {"entries": [{"domain": "B"}]},
        }
    )
    state = memory.load_discovery_runtime_state()
    assert state["last_probe_kind"] == ""
    assert state["short_term_exploration_buffer"]["entries"] == [{"domain": "B"}]  # type: ignore[index]

    # Plain dict save supports switching non-empty last_probe_kind uniformly
    memory.save_discovery_runtime_state({"last_probe_kind": "interest"})
    assert memory.load_discovery_runtime_state()["last_probe_kind"] == "interest"
    memory.save_discovery_runtime_state({"last_probe_kind": "avoidance"})
    assert memory.load_discovery_runtime_state()["last_probe_kind"] == "avoidance"
    memory.save_discovery_runtime_state({"last_probe_kind": ""})
    assert memory.load_discovery_runtime_state()["last_probe_kind"] == ""

    # Stale empty load snapshot must NOT clobber concurrent last_probe_kind or
    # short_term_exploration_buffer additions, while explicit pop still removes
    # only the popped entry (3-way merge).
    stale_empty = memory.load_discovery_runtime_state()
    memory.update_discovery_runtime_state(
        lambda s: s.update(
            {
                "last_probe_kind": "avoidance",
                "short_term_exploration_buffer": {
                    "entries": [{"domain": "B"}, {"domain": "C_concurrent"}]
                },
            }
        )
    )
    stale_empty["last_discovered_count"] = 7
    memory.save_discovery_runtime_state(stale_empty)
    after_stale = memory.load_discovery_runtime_state()
    assert after_stale["last_probe_kind"] == "avoidance"
    assert after_stale["last_discovered_count"] == 7
    assert after_stale["short_term_exploration_buffer"]["entries"] == [  # type: ignore[index]
        {"domain": "B"},
        {"domain": "C_concurrent"},
    ]

    # Load snapshot -> pop "B" & clear last_probe_kind while concurrent "D" arrives
    snap = memory.load_discovery_runtime_state()
    memory.update_discovery_runtime_state(
        lambda s: s["short_term_exploration_buffer"]["entries"].append({"domain": "D"})  # type: ignore[index,attr-defined]
    )
    snap["short_term_exploration_buffer"] = {"entries": [{"domain": "C_concurrent"}]}
    snap["last_probe_kind"] = ""
    memory.save_discovery_runtime_state(snap)
    merged_snap = memory.load_discovery_runtime_state()
    assert merged_snap["last_probe_kind"] == ""
    assert merged_snap["short_term_exploration_buffer"]["entries"] == [  # type: ignore[index]
        {"domain": "C_concurrent"},
        {"domain": "D"},
    ]

    # Cognition updates are bounded and SoulEngine._record_cognition_updates prepends newest-first
    memory.save_cognition_updates([{"id": f"old-{i}", "summary": f"s-{i}"} for i in range(250)])
    loaded_updates = memory.load_cognition_updates()
    assert len(loaded_updates) == 200

    engine = SoulEngine(llm=_StubService(), memory=memory)
    engine._record_cognition_updates(
        existing_preference={"interests": []},
        updated_preference={"interests": [{"name": "新方向", "category": "科技", "weight": 0.9}]},
        previous_profile={},
        current_profile={},
        source="chat",
    )
    after_updates = memory.load_cognition_updates()
    assert len(after_updates) == 200
    assert "新方向" in str(after_updates[0]["summary"])

    # CognitionCycle reloads latest insights after await so concurrent verdict isn't clobbered
    hyp_a = InsightHypothesis(
        hypothesis="并发验证测试假设文本长度足够二十个字符以上", confidence=0.7
    )
    engine._save_insights([hyp_a])
    awareness = [AwarenessNote(date="2026-08-10", observation="观察A")]
    engine._save_awareness_notes(awareness)

    class _ConcurrentInsightAnalyzer:
        async def analyze(self, **_kwargs: Any) -> list[InsightHypothesis]:
            # Simulate user rejecting hyp_a while LLM is running
            await engine.apply_feedback_object({"hypothesis": hyp_a.hypothesis, "signal": "reject"})
            return [InsightHypothesis(hypothesis="另一条全新洞察假设", confidence=0.6)]

        def merge_insights(
            self,
            existing: list[InsightHypothesis],
            incoming: list[InsightHypothesis],
        ) -> list[InsightHypothesis]:
            return InsightAnalyzer(_StubService("[]")).merge_insights(existing, incoming)

    cycle = CognitionCycle(
        memory=memory,
        awareness_analyzer=_StubService(),  # type: ignore[arg-type]
        insight_analyzer=_ConcurrentInsightAnalyzer(),  # type: ignore[arg-type]
        min_interval_seconds=0,
    )
    await cycle._run_insight({})
    final_insights = engine._load_insights()
    verdict_by_hyp = {i.hypothesis: i.user_verdict for i in final_insights}
    assert verdict_by_hyp[hyp_a.hypothesis] == "rejected"
    assert "另一条全新洞察假设" in verdict_by_hyp


# ---------------------------------------------------------------------------
# 10. SocraticDialogue bounded memory history + no lock held across yield
# ---------------------------------------------------------------------------


@dataclass
class _Chunk:
    delta: str
    response: LLMResponse | None = None


@pytest.mark.asyncio
async def test_socratic_dialogue_bounds_history_and_releases_lock_across_yield(
    tmp_path: Path,
) -> None:
    memory = MemoryManager(tmp_path)
    memory.initialize()
    engine = SoulEngine(llm=_StubService(), memory=memory)

    class _StreamingService:
        async def stream_socratic_dialogue(self, **_kwargs: Any) -> Any:
            yield _Chunk(delta="第一段")
            yield _Chunk(
                delta="第二段", response=LLMResponse(content="第一段第二段", provider="stub")
            )

        async def complete_socratic_dialogue(self, **_kwargs: Any) -> LLMResponse:
            return LLMResponse(content="ok", provider="stub")

    dlg = SocraticDialogue(
        llm=None,
        soul_engine=engine,
        llm_service=_StreamingService(),  # type: ignore[arg-type]
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )

    # 1. Pause mid-yield in respond_stream and verify _respond_lock is NOT held!
    gen = dlg.respond_stream("你好")
    first_chunk = await gen.__anext__()
    assert first_chunk == "第一段"
    assert not dlg._respond_lock.locked()
    # Consume rest cleanly
    rest = [c async for c in gen]
    assert rest == ["第二段"]
    assert len(dlg.history) == 2

    # 2. History trimming caps _history at _MAX_DIALOGUE_HISTORY_TURNS
    for i in range(_MAX_DIALOGUE_HISTORY_TURNS // 2 + 15):
        await dlg.respond(f"msg-{i}")
    assert len(dlg.history) <= _MAX_DIALOGUE_HISTORY_TURNS

    # 3. Agent session histories map is bounded by _MAX_AGENT_SESSIONS
    for i in range(_MAX_AGENT_SESSIONS + 10):
        dlg._agent_history(f"sess-{i}")
    assert len(dlg._agent_session_histories) <= _MAX_AGENT_SESSIONS


# ---------------------------------------------------------------------------
# 11. taxonomy._vocab_vectors bucketed by (model, dim)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_taxonomy_vocab_vectors_bucketed_by_model_and_dim() -> None:
    taxonomy._vocab_vectors.clear()

    class _FakeEmbed:
        def __init__(self, model: str, dim: int, target_term: str) -> None:
            self.model = model
            self._dim = dim
            self._target_term = target_term
            self.calls: list[str] = []

        async def embed(self, text: str) -> list[float]:
            self.calls.append(text)
            if text in {self._target_term, "自定义词"}:
                return [1.0] + [0.0] * (self._dim - 1)
            return [0.0] + [1.0] * (self._dim - 1)

    embed_a = _FakeEmbed("model-a", 4, "科技")
    embed_b = _FakeEmbed("model-b", 8, "美食")

    assert await taxonomy.resolve_category("自定义词", embed_a) == "科技"
    assert await taxonomy.resolve_category("自定义词", embed_b) == "美食"
    assert ("model-a", 4) in taxonomy._vocab_vectors
    assert ("model-b", 8) in taxonomy._vocab_vectors
    taxonomy._vocab_vectors.clear()
