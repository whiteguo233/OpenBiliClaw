"""Recommendation Engine — ranking, expression, and delivery.

Handles the final stage: taking discovered content and presenting it
to the user in a warm, friend-like manner with deep personal insights.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from openbiliclaw.discovery.eval_payload import (
    parse_batch_evaluation_payload,
    parse_evaluation_score,
    resolve_content_results,
)
from openbiliclaw.discovery.strategies._utils import (
    build_profile_summary,
    compact_content_prompt_profile_summary,
)
from openbiliclaw.discovery.style_keys import VALID_STYLE_KEYS, normalize_style_key
from openbiliclaw.discovery.temporal import (
    TEMPORAL_POLICY_VERSION,
    evaluate_temporal_eligibility,
    ground_temporal_evaluation,
    is_complete_temporal_evidence_marker,
    parse_temporal_evaluation,
    schedule_temporal_evaluation,
)
from openbiliclaw.llm.base import (
    blocks_structured_repair,
    classify_llm_failure_kind,
    is_reasoning_budget_exhausted,
)
from openbiliclaw.llm.batch_retry import BatchRetryQueue
from openbiliclaw.llm.json_utils import (
    extract_llm_json_list,
    extract_llm_json_object,
    model_text,
    validated_text_field,
)
from openbiliclaw.llm.prompt_cache import PromptLayerRenderCache, profile_prompt_layers
from openbiliclaw.llm.task_options import call_accepts_keyword, without_core_memory_kwargs
from openbiliclaw.recommendation.copy_validation import (
    is_model_copy_artifact,
    mismatched_copy_indices,
)
from openbiliclaw.recommendation.exclusion import (
    PoolServeBackfill,
    partition_disliked_items,
    recommendation_dislike_fields,
    recommendation_row_matches,
    seen_bvid_matches,
)
from openbiliclaw.saved_sync.identity import content_storage_key
from openbiliclaw.soul.interest_matching import (
    interest_mentions,
    prepare_interest_labels,
    rank_related_interests,
    unit_embedding,
)
from openbiliclaw.soul.profile_views import (
    content_interest_candidates,
    omit_empty_content_profile_fields,
    ranked_content_interests,
)
from openbiliclaw.soul.tone import ToneProfile, build_tone_profile
from openbiliclaw.sources.platforms import (
    CANONICAL_SOURCE_FAMILIES,
    normalize_source_platform,
    source_family,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Mapping

    from openbiliclaw.discovery.engine import ContentDiscoveryEngine, DiscoveredContent
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.llm.embedding import PreparedEmbedding
    from openbiliclaw.recommendation.curator import PoolCurator
    from openbiliclaw.runtime.serve_outbox import ServeOutbox
    from openbiliclaw.runtime.serve_snapshot import ServeSnapshotStore
    from openbiliclaw.runtime.task_registry import BackgroundTaskRegistry
    from openbiliclaw.soul.profile import SoulProfile
    from openbiliclaw.storage.database import Database, PoolCopySnapshot

logger = logging.getLogger(__name__)
_DEFAULT_EXPRESSION_BATCH_SIZE = 30
# Preserve the five live-copy slots. The 2026-12-28 pool replay includes
# a card mentioning five distinct tags. Recheck with new models or providers.
_LIVE_COPY_INTEREST_CAP = 5
# The 2026-12-28 two-model calibration retained 28/29 implicit hits and
# cut unrelated control hints from 35 to 23 at three slots. Recheck both
# measures when changing models. Direct mentions still get all five slots.
_LIVE_COPY_FILL_TO = 3
_DEFAULT_EXPRESSION_BATCH_CONCURRENCY = 2
_EXPRESSION_TRANSIENT_FAILURES = frozenset(
    {"rate_limited", "budget_exhausted", "timeout", "connection", "server_error"}
)
_EXPRESSION_UNAVAILABLE = frozenset({"auth_failed", "no_provider"})

# Keep the semantic penalty in the same units as relevance. In the 64-window
# replay (docs/testing/2026-12-28-recommendation-quality.md), a quarter of
# the relevance scale retained diversity and nearly unbiased cache coverage.
# Recheck against both coverage and feedback after an embedding/scorer swap.
_MMR_REDUNDANCY_WEIGHT = 0.25

# Cover visual alignment → delight bonus (opt-in, only when
# [llm.embedding].multimodal_enabled + a multimodal embedding model are active).
#
# CALIBRATION PROVENANCE: MEASURED 2026-07-27 against dashscope
# qwen3-vl-embedding (dim=1024). The measured quantity is exactly what this
# bonus computes — per-cover MAX cosine over the text interest anchors.
#
# Two passes, both rule-3 documented:
#  1. GENERIC-ANCHOR pass (scripts/calibrate_visual_thresholds.py, 452 real
#     covers vs 8 generic interest strings): p5=0.183 p25=0.259 p50=0.302
#     p75=0.347 p95=0.403 p99=0.443 p100=0.448. This retired the original
#     0.15/0.45 guess (floor below p5 → ~97% earned bonus; ceil above p100 →
#     none reached full).
#  2. LIVE-ANCHOR pass (the production pool, 834 covers vs the user's ACTUAL
#     soul-profile interest anchors): p5=0.195 p25=0.292 p50=0.350
#     p75=0.408 p95=0.479 p99=0.541 p100=0.598. The distribution sits ~0.05
#     higher than the generic pass because the user's own interest anchors are
#     more on-style for a pool discovered for that user than 8 generic strings.
#     The constants below come from THIS pass — the live distribution is what
#     serve() actually computes, so it is the ground truth, not the generic
#     proxy.
#
# Floor at p50 means ~50% of covers earn some bonus and ~5% reach the cap,
# restoring the discrimination the generic-pass constants (0.30/0.40) had lost
# on the live pool: with those, 71% of covers earned a bonus and 28% were
# pinned at the 0.05 cap, so the top of the ranking collapsed into a flat band
# of 0.88-rel + 0.05-cover ties. Kept small + additive + one-directional;
# exactly 0 when image embedding is inactive. Reopen after any embedding
# provider/model swap (CLAUDE.md pitfall rule 3): rerun the script with
# --reset, and re-derive floor/ceil from the live pool's percentiles once it
# has grown.
_VISUAL_COVER_BONUS_MAX = 0.05  # hard cap on the additive nudge to delight_score
_VISUAL_COVER_SIM_FLOOR = 0.35  # live p50 of per-cover max anchor cosine
_VISUAL_COVER_SIM_CEIL = 0.48  # live p95 of per-cover max anchor cosine
_VISUAL_COVER_MAX_ANCHORS = 8  # profile interest anchors compared per run
# Fairness guard for the serve() hot path: right after a user enables
# multimodal, pool content admitted BEFORE the switch has no warmed cover
# vector yet (serve() is lookup-only and never fetches). Applying the bonus to
# only the warmed subset would systematically favour freshly-discovered items
# over older ones — not because their covers are better, but because the old
# ones simply aren't embedded yet. So serve() withholds the bonus for the whole
# batch until at least this fraction of cover-bearing candidates are warmed; the
# background pool-cover prewarm backfills the rest within a refresh cycle. Delight
# is unaffected (it cold-fetches per candidate, so every item gets its true bonus).
_VISUAL_COVER_MIN_COVERAGE = 0.6


# User visual-profile bonus (P1) — INDEPENDENT of the cover↔text-anchor bonus
# above. Compares a candidate cover against the user's OWN liked/disliked cover
# centroids (same-modal image↔image cosine), not text interest anchors. Runs in
# parallel and is added on top of the cover↔text bonus in serve().
#
# SCORING: margin-based, not absolute floor/ceil. The cover modality cannot
# distinguish like/dislike everywhere — measured (2026-07-28, see below),
# the user's 2 pos and 3 neg centroids are VISUALLY INTERLEAVED: 2/6 pos×neg
# pairs are "contested" (cosine 0.674 and 0.576, >= 0.40). In a contested region
# a like and a dislike point at the same cover style (love-hate), so the cover
# has no say. We abstain there. Where the cover DOES separate (s_pos - s_neg
# beyond a margin), we boost if the candidate leans liked, suppress if it leans
# disliked. One number on the difference, not two floor/ceil on absolutes —
# self-calibrating because s_pos and s_neg share one embedding/pipeline (the
# 0.80 lesson generalized: absolute thresholds depend on distribution intuition;
# a difference under the same yardstick does not).
#
# CALIBRATION PROVENANCE: MEASURED 2026-07-28 against dashscope
# qwen3-vl-embedding (dim=1024) via scripts/measure_visual_profile_geometry.py
# on the live pool (2 pos + 3 neg centroids, 1366 candidate covers):
#   contested pos×neg pairs: pos0×neg0=0.674, pos1×neg1=0.576 (>= 0.40)
#   net (s_pos - s_neg): p5=-0.154 p25=-0.075 p50=-0.024 p75=0.029 p90=0.078
#                         p95=0.114 p99=0.187   (61% of candidates net < 0)
# margin 0.05 sits between p75 (0.029) and p90 (0.078) → only the clearly
# separated top ~20% boost and bottom ~35% suppress; the contested middle
# grays out. boost scale from net p95 (0.114), suppress scale from net p5
# (-0.154). Reopen after any embedding provider/model swap OR once the
# centroid set grows: rerun the geometry script and re-derive (rule 3).
_VISUAL_PROFILE_BOOST_MAX = 0.05  # signed bonus cap when candidate clearly leans liked
_VISUAL_PROFILE_SUPPRESS_MAX = 0.08  # signed demotion cap when clearly leans disliked
_VISUAL_PROFILE_MARGIN = 0.05  # |s_pos - s_neg| at/above which the cover has an opinion
# pos×neg centroid cosine at/above which the pair is "contested" (love-hate:
# the cover modality cannot distinguish like/dislike in this region → gray).
# CALIBRATION: the 6 live pos×neg centroid pairs split into a high cluster
# (0.674, 0.576 — genuinely overlapping) and a low cluster (0.377, 0.327,
# 0.318, 0.219 — separated), with a clean gap between 0.377 and 0.576. 0.45
# sits in that gap: it flags the 2 true overlaps and leaves the 4 separated
# pairs active. (0.40 was too low — centroid means are more cohesive than raw
# covers, so 0.40 tripped almost every pair and grayed P3 out entirely.)
_VISUAL_PROFILE_CONTESTED = 0.45
# Margin required to act in a CONTESTED region (love-hate: centroids overlap,
# so the cover is less trustworthy there). 2x the normal margin: a candidate
# must clear a higher bar to boost/suppress, but a clear win still speaks
# (graying clear wins just because centroids overlap threw away ~40% of P3).
_VISUAL_PROFILE_CONTESTED_MARGIN = 0.10
# Net (s_pos - s_neg) scale endpoints for the boost/suppress mapping. From the
# live measurement: p95=0.114 (boost full-strength), p5=-0.154 (suppress full).
_VISUAL_PROFILE_NET_P95 = 0.114
_VISUAL_PROFILE_NET_P5 = -0.154

# Cold-start floor: minimum embedded covers required to build centroids for a
# given polarity (like OR dislike). Below this, that polarity is skipped — no
# centroids, so the bonus map returns {} for it and the ranking is unchanged
# (the safe cold start). Per-polarity, not total: if only likes clear the floor,
# pos centroids are built and neg stays empty -> net = s_pos - 0 -> candidates
# matching liked style boost, nothing suppresses (pure-pos cold start). Symmetric
# for neg-only.
#
# CALIBRATION PROVENANCE: PROVISIONAL — chosen on principle, not yet measured
# against a real feedback-growth curve (rule 3). The 8 lower-bounds the two
# mechanisms that protect centroid quality:
#   - cross_clean_labels uses kNN k=3: it needs >=4 covers per polarity to have
#     3 own_others (below that, kNN clamps to "all of them" and label-noise
#     cleaning is degenerate). 8 gives 7 own_others — kNN fully populated.
#   - build_centroids min_members=2: a 2-cover cluster is a fragile mean. 8 lets
#     cross-clean drop 1-2 strays and still leave a multi-member cluster.
# Live data (12 pos / 22 neg -> 2/3 centroids) is well above this; 8 is ~2/3 of
# the smaller side, leaving headroom for cleaning losses. Reopen once a real
# feedback-growth curve is measured: if centroids at 8 are noisy in practice,
# raise; if the cold-start window is too long, lower.
_VISUAL_PROFILE_MIN_FEEDBACK = 8
# Legacy single-signal caps retained for reference / snapshot stats; the margin
# design supersedes the absolute floor/ceil nudges below.
_VISUAL_PROFILE_PENALTY_MAX = 0.05  # UNUSED (margin scoring, see _visual_profile_bonus_from_vec)


# Video keyframe bonus (P3) — INDEPENDENT of both bonuses above. Compares a
# candidate's actual video frames (Bilibili's pre-generated videoshot sprites)
# against the SAME user visual centroids P1 built, so the taste profile matches
# what the video really looks like instead of an UP-chosen marketing cover.
# Frame vectors are max-pooled: "does any sampled frame look like the user's
# taste" is the right question for recall, and max is more sensitive to that
# than a mean that washes out a single strong match.
#
# SCORING: same margin design as P1 (boost/suppress/gray on s_pos - s_neg, with
# contested-pair abstention) — see _VISUAL_PROFILE_* above. P3 reuses P1's
# centroids and the same geometry, so it shares the contested-set and margin.
#
# CALIBRATION PROVENANCE: MEASURED 2026-07-28 against dashscope
# qwen3-vl-embedding (dim=1024) — 99 Bilibili pool candidates with real
# videoshot sprite crops, max-pooled best cosine against the P1 pos/neg
# centroids (scripts/prewarm_and_measure_keyframes.py):
#   net (pos-neg): p5=-0.081 p25=-0.018 p50=+0.022 p75=0.052 p90=0.069
#                  p95=0.093 p99=0.258   overlap(neg>pos)=41%
# P3 is marginally better than P1 at separating liked/disliked (net p50 +0.022
# vs P1's -0.024) — keyframes discriminate a little better than covers, but the
# interleaving still costs ~40% of candidates to the gray band. boost scale from
# net p95 (0.093), suppress scale from net p5 (-0.081); smaller than P1's because
# the keyframe net range is tighter. Reopen after any embedding provider/model
# swap (rule 3): rerun scripts/prewarm_and_measure_keyframes.py.
_KEYFRAME_BOOST_MAX = 0.05  # signed bonus cap when a frame clearly leans liked
_KEYFRAME_SUPPRESS_MAX = 0.04  # signed demotion cap when clearly leans disliked
_KEYFRAME_MARGIN = 0.05  # |s_pos - s_neg| at/above which the frames have an opinion
_KEYFRAME_CONTESTED = 0.45  # shares P1's contested threshold (same centroids)
# Margin to act in a contested region (2x normal), mirroring P1.
_KEYFRAME_CONTESTED_MARGIN = 0.10
# Net scale endpoints from the live keyframe measurement: p95=0.093, p5=-0.081.
_KEYFRAME_NET_P95 = 0.093
_KEYFRAME_NET_P5 = -0.081
_KEYFRAME_PENALTY_MAX = 0.05  # UNUSED (margin scoring supersedes, see _keyframe_bonus_from_vecs)
_KEYFRAME_DEFAULT_MAX_FRAMES = 4  # frames sampled per video


# Danmaku bonus (P2) — the only NON-visual member of this family. Bilibili
# candidates reach ranking with just title + description as semantics, and the
# description is frequently "求三连" boilerplate (body_text is empty on the
# Bilibili path). Condensed danmaku carry what the audience actually discusses.
#
# CALIBRATION PROVENANCE: PROVISIONAL / UNMEASURED. This is text↔text cosine
# against the same interest anchors the cover bonus uses, so it sits in a
# different numeric range from both the cross-modal cover↔text bonus and the
# same-modal image bonuses — hence its own floor/ceil rather than reusing
# either. Kept small + additive + one-directional. Reopen after running
# against a real embedding model: read the max_sim distribution, then move
# floor/ceil so the bonus spreads across the observed range (rule 3).
_DANMAKU_BONUS_MAX = 0.05  # hard cap on the additive nudge
_DANMAKU_SIM_FLOOR = 0.30  # text↔text cosine at/below → zero bonus
_DANMAKU_SIM_CEIL = 0.65  # text↔text cosine at/above → full bonus

# Sum of every per-signal bonus cap — the ceiling the stacked combined_bonus
# may reach after per-platform normalization. Multi-platform normalization
# aligns shorter groups to the observed global side maximum, never to this
# fixed ceiling unless the observed value itself reaches it.
# Visual signals are now SIGNED (margin scoring: boost +, suppress -), so the
# cap is the sum of the positive boost caps; normalization scales positive and
# negative sides independently around the semantic zero point.
_COMBINED_BONUS_CAP = (
    _VISUAL_COVER_BONUS_MAX + _VISUAL_PROFILE_BOOST_MAX + _KEYFRAME_BOOST_MAX + _DANMAKU_BONUS_MAX
)


@dataclass
class ExpressionBatchMalformed(Exception):  # noqa: N818 - specified domain interface
    """A successful provider response omitted or malformed batch members."""

    missing_items: tuple[DiscoveredContent, ...]
    completed: int = 0


@dataclass
class ExpressionCopyTransientError(Exception):
    """A retryable provider failure; coordinators decide when to retry."""

    kind: str
    completed: int = 0
    retry_after: float = 0.0


_VisualComparison = tuple[list[list[float]], list[list[float]], set[tuple[int, int]]]


def _bilibili_video_id(candidate: DiscoveredContent) -> str:
    """Only video rows eligible for Bilibili prewarming may use its cached signals."""
    if normalize_source_platform(candidate.source_platform, default="bilibili") != "bilibili":
        return ""
    if (candidate.content_type or "video").strip().lower() != "video":
        return ""
    return (candidate.bvid or "").strip()


def _usable_ranking_vector(vector: list[float]) -> bool:
    """Require a real, positive norm using the same arithmetic as cosine similarity."""
    squared = 0.0
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (float, int)):
            return False
        squared += value * value
    return 0.0 < squared < math.inf


def _cached_ranking_vector(
    lookup: Callable[[str], list[float] | None], key: str
) -> list[float] | None:
    """Return [] on a miss. A broken entry returns None to avoid a paid retry."""
    try:
        vector = lookup(key)
        if not vector:
            return []
        if isinstance(vector, list) and _usable_ranking_vector(vector):
            return vector
    except Exception as exc:
        logger.debug("Optional ranking vector unavailable (%s)", type(exc).__name__)
    return None


def _profile_style_summary(profile: SoulProfile) -> dict[str, object]:
    style = profile.preferences.style
    return {
        "preferred_duration": style.preferred_duration,
        "preferred_pace": style.preferred_pace,
        "humor_preference": style.humor_preference,
        "depth_preference": style.depth_preference,
    }


def _recommendation_profile_summary(
    profile: SoulProfile,
    *,
    interests: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Unified profile input for recommendation prompts.

    Delegates to :func:`build_profile_summary` so recommendation feeds the LLM
    the exact same structured profile as discovery: no ``personality_portrait``
    narrative, every other field included. Pass ``interests`` to substitute the
    embedding-selected, content-relevant tag list for the default weight-ranked
    one.
    """
    return compact_content_prompt_profile_summary(
        build_profile_summary(profile, interests=interests),
        preserve_interest_order=interests is not None,
        effective_dislikes=profile.preferences.disliked_topics,
    )


def _expression_request_ids(batch: tuple[DiscoveredContent, ...]) -> list[str]:
    """Keep the copy wire compact without shadowing a platform ID or legacy alias."""
    reserved = {str(key).strip() for item in batch for key in (item.bvid, item.content_id)}
    keys: list[str] = []
    index = 0
    while len(keys) < len(batch):
        key = f"r{index}"
        if key not in reserved:
            keys.append(key)
        index += 1
    return keys


def _expression_content_summary(
    item: DiscoveredContent, *, batched: bool, realtime: bool = False
) -> dict[str, object]:
    """Keep each fact once, including full text and the original evaluation clock."""
    # Some sources populate an absent description with the entire title.
    # Compare before the background length cap so a long title also matches.
    description = "" if item.description == item.title else (item.description or "")
    if batched and not realtime:
        description = description[:400]
    # Several sources derive the teaser from the post itself. Only elide
    # exact prefixes, never normalize or shorten the primary evidence.
    if item.body_text and item.body_text.startswith(description):
        description = ""
    fields: dict[str, object] = {
        "title": item.title,
        "up_name": item.up_name or item.author_name,
        "description": description,
        "published_at": item.published_at,
        "published_label": item.published_label,
        "evaluated_at": item.temporal_evaluated_at,
        "source_strategy": item.source_strategy,
        "style_key": normalize_style_key(item.style_key),
        "topic_group": item.topic_group,
        "relevance_score": item.relevance_score,
        "content_type": item.content_type,
        "body_text": item.body_text,
    }
    return {key: value for key, value in fields.items() if value != "" and value is not None}


def _copy_text(value: object) -> str:
    """Keep displayable text while excluding nested or stringified model answers."""
    text = model_text(value)
    return "" if is_model_copy_artifact(text) else text


def _has_copy_fields(result: dict[str, Any]) -> bool:
    """Look past invalid templates or nested results before the actual answer."""
    return bool(_copy_text(result.get("expression")) and _copy_text(result.get("topic_label")))


def _validated_expression_fields(
    result: object,
    *,
    content_key: str,
) -> tuple[str, str] | None:
    """Return (expression, topic_label) only when both are non-empty strings.

    The LLM occasionally answers with the whole batch nested under
    ``expression`` (``{"expression": [{...}, {...}], "topic_label": "..."}``).
    An unconditional ``str()`` turned that list into its Python repr, which
    passed the non-empty check and was persisted as card copy — users saw
    ``[{'expression': ..., 'topic_label': ...}]`` in the recommendation.
    Reject non-strings here instead, so the caller can fall back or retry.
    """
    if not isinstance(result, dict):
        return None
    expression = _copy_text(result.get("expression"))
    topic_label = _copy_text(result.get("topic_label"))
    if not expression or not topic_label:
        logger.warning(
            "Discarding invalid expression payload for %s "
            "(expression_invalid=%s, topic_label_invalid=%s)",
            content_key,
            not expression,
            not topic_label,
        )
        return None
    return (expression, topic_label)


class SupportsCoreMemoryTask(Protocol):
    """Protocol for a core-memory-aware structured LLM task executor."""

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
        inject_core_memory: bool = True,
    ) -> LLMResponse: ...


class SupportsEmbeddingService(Protocol):
    """Embedding service protocol used by recommendation helpers."""

    similarity_threshold: float

    async def embed(self, text: str) -> list[float]: ...


@dataclass
class Recommendation:
    """A recommendation ready to present to the user."""

    content: DiscoveredContent
    recommendation_id: int = 0
    expression: str = ""  # Friend-style recommendation reason
    topic_label: str = ""  # Personal topic (not generic categories)
    confidence: float = 0.0  # How confident the agent is in this rec
    presented: bool = False
    feedback: str | None = None  # User feedback after seeing it


@dataclass(frozen=True)
class ServeTimings:
    """Phase timings for one recommendation serve request."""

    pool_snapshot_ms: float = 0.0
    embedding_ms: float = 0.0
    selector_worker_ms: float = 0.0
    event_loop_resume_delay_ms: float = 0.0
    persist_ms: float = 0.0


@dataclass(frozen=True)
class ServeResult:
    """Recommendation items plus post-commit inventory and timings."""

    items: list[Recommendation]
    pool_counts_after: dict[str, int]
    timings: ServeTimings = field(default_factory=ServeTimings)


@dataclass(frozen=True)
class DirectorCandidateSnapshot:
    """Read-only serving input; no history, shown or presentation changes."""

    items: tuple[DiscoveredContent, ...]
    source_rows: tuple[dict[str, Any], ...]
    scores: dict[str, float]
    pool_counts: dict[str, int]


@dataclass
class PersonalTopic:
    """A deeply personalized recommendation topic.

    Not generic labels like "Weekend Pack" but personal ones like:
    "你最近在探索摄影——这几个视频从你习惯的'搞明白原理'的角度讲构图"
    """

    title: str = ""
    description: str = ""
    recommendations: list[Recommendation] = field(default_factory=list)


class RecommendationEngine:
    """Produces warm, personalized recommendations.

    The engine takes discovered content and transforms it into
    friend-style recommendations with:
    - "我觉得" — subjective, personal judgment
    - "我理解你" — demonstrates deep understanding
    - Personal insights connecting content to the user's soul
    """

    def __init__(
        self,
        llm: SupportsCoreMemoryTask,
        database: Database,
        *,
        curator: PoolCurator | None = None,
        embedding_service: SupportsEmbeddingService | None = None,
        task_registry: BackgroundTaskRegistry | None = None,
        xhs_self_info_provider: Callable[[], dict[str, object] | None] | None = None,
        pool_inventory_commit_callback: Callable[..., object] | None = None,
        expression_batch_concurrency: int = _DEFAULT_EXPRESSION_BATCH_CONCURRENCY,
        batch_platform_cap: int = 0,
        copy_ready_target_count: int | None = 0,
        pool_available_target_count: int | None = 0,
        visual_profile_enabled: bool = False,
        keyframe_enabled: bool = False,
        keyframe_max_frames: int = _KEYFRAME_DEFAULT_MAX_FRAMES,
        keyframe_fetch_limit: int = 50,
        danmaku_enabled: bool = False,
        danmaku_fetch_limit: int = 50,
        danmaku_max_chars: int = 500,
        bilibili_client: Any | None = None,
        serve_snapshot_store: ServeSnapshotStore | None = None,
        serve_outbox: ServeOutbox | None = None,
        reply_style: str = "",
        output_language: str = "",
        content_evaluator: ContentDiscoveryEngine | None = None,
    ) -> None:
        self._llm = llm
        self._content_evaluator = content_evaluator
        self._database = database
        self.batch_platform_cap = batch_platform_cap
        self._curator = curator
        self._embedding_service = embedding_service
        self._visual_profile_enabled = bool(visual_profile_enabled)
        self._keyframe_enabled = bool(keyframe_enabled)
        self._keyframe_max_frames = max(1, min(12, int(keyframe_max_frames)))
        self._keyframe_fetch_limit = max(1, min(200, int(keyframe_fetch_limit)))
        self._danmaku_enabled = bool(danmaku_enabled)
        self._danmaku_fetch_limit = max(1, min(200, int(danmaku_fetch_limit)))
        self._danmaku_max_chars = max(100, min(2000, int(danmaku_max_chars)))
        # Optional Bilibili client for the danmaku prewarm. None = the danmaku
        # prewarm no-ops (the bonus path still works off already-stored text).
        self._bilibili_client = bilibili_client
        self._serve_snapshot_store = serve_snapshot_store
        self._serve_outbox = serve_outbox
        # Constructor arguments above remain compatible with existing runtime
        # builders. Serving uses current DB snapshots and atomic commits;
        # the old outbox is inspected only for upgrade recovery diagnostics.
        # In-memory cache of the user's visual-profile centroids (pos/neg),
        # rebuilt in the background by rebuild_visual_profile(). serve() reads
        # this only — never triggers a rebuild or a cover fetch on the hot path.
        # None = "not loaded yet / disabled"; an empty list = loaded but no
        # clusters (too little feedback). See _visual_profile_bonus_map.
        self._visual_profile_cache: list[dict[str, Any]] | None = None
        self._visual_profile_rebuild_lock = asyncio.Lock()
        self._visual_profile_rebuild_inflight = False
        self._xhs_self_info_provider = xhs_self_info_provider
        self._pool_inventory_commit_callback = pool_inventory_commit_callback
        # Free-text reply-style instruction (issue #255) for the expression
        # tone blocks; empty (default) keeps prompts byte-identical.
        self._reply_style = " ".join(str(reply_style or "").split())
        # Canonical locale for recommendation copy; empty keeps the historical
        # Chinese-only prompts for tests and standalone callers.
        self._output_language = str(output_language or "").strip()
        self._copy_pending_callback: Callable[[str], None] | None = None
        self._expression_batch_concurrency = max(1, min(16, int(expression_batch_concurrency)))
        # ``0`` is the compatibility/rollback contract: drain the durable
        # expression backlog exactly as before. A positive target is injected
        # by runtime wiring after its config value has been clamped to the
        # candidate-pool target; the engine enforces that ready-copy high
        # watermark together with the eligible public-availability gap and
        # never deletes already-generated copy.
        self.copy_ready_target_count = max(0, int(copy_ready_target_count or 0))
        # The public pool target is independent from the unrestricted
        # ``copy_ready`` watermark: per-topic display caps can leave public
        # availability below target even while deep same-topic copy is warm.
        # A positive copy watermark uses this target to keep copy work focused
        # on pending rows that can actually add a public inventory slot.
        self.pool_available_target_count = max(0, int(pool_available_target_count or 0))
        # v0.3.63+: optional registry for detached fire-and-forget tasks
        # (classify_pool_backlog_detached, precompute_delight_scores_detached).
        # When provided, those tasks register here so RuntimeContext's
        # hot-reload can cancel them before the new runtime starts.
        # When None, the engine falls back to bare asyncio.create_task —
        # tests that don't inject a registry continue to work unchanged.
        self.task_registry: BackgroundTaskRegistry | None = task_registry
        self._classify_lock = asyncio.Lock()
        self._profile_prompt_caches: defaultdict[str, PromptLayerRenderCache] = defaultdict(
            PromptLayerRenderCache
        )
        # v0.3.47+: serialise precompute_pool_copy so multiple
        # per-strategy fire-and-forget tasks (now created from
        # _run_refresh_plan after each strategy completes) don't load
        # the same un-precomputed candidates and double-spend LLM tokens.
        #
        # v0.3.62+: split the previous single ``_precompute_lock`` into
        # two independent locks. The old shared lock serialised
        # expression generation and delight backfill — when the delight
        # backlog was large,
        # the next expression batch had to wait behind it even though
        # nothing about expression touches delight state. Now expression
        # generation holds ``_expression_lock`` while delight backfill
        # runs in a detached task guarded by ``_delight_lock``, so the
        # two flows progress independently and back-to-back precompute
        # calls still avoid duplicate delight writes.
        self._expression_lock = asyncio.Lock()
        self._delight_lock = asyncio.Lock()
        # Serialize the full snapshot→rank→commit lifecycle. Without this,
        # two simultaneous reshuffles can read the same fresh rows before
        # either short write commits and return duplicates.
        self._serve_lock = asyncio.Lock()
        # Background-computed supergroup canonical map. Populated by
        # prewarm_supergroup_embeddings() during refresh ticks; consumed
        # by serve()'s _merge_topic_supergroups for instant lookup.
        # Keys/values are normalised (stripped+lowered).
        self._supergroup_canonical_map: dict[str, str] = {}
        # v0.3.31+: track the previous served batch's bvids so the
        # debug-summary log can compute carryover (how many items in
        # the new batch were also in the previous batch). High
        # carryover signals stale-pool / fatigue-bypass.
        self._last_served_bvids: frozenset[str] = frozenset()

    def _profile_blocks(
        self,
        profile_summary: dict[str, object],
        *,
        cache_key: str,
    ) -> list[str]:
        """Render cached profile prompt layers for one recommendation task."""

        for_copy = cache_key in {"batch_expression", "expression"}
        if for_copy:
            profile_summary = omit_empty_content_profile_fields(profile_summary)
        return self._profile_prompt_caches[cache_key].render_json_layers(
            profile_prompt_layers(profile_summary),
            compact=for_copy,
        )

    def _xhs_self_nickname(self) -> str:
        """Return the persisted XHS self nickname for pool guards."""
        if self._xhs_self_info_provider is None:
            return ""
        try:
            info = self._xhs_self_info_provider() or {}
        except Exception:
            logger.exception("Failed to load xhs self_info for pool guard")
            return ""
        if not isinstance(info, dict):
            return ""
        return str(info.get("nickname", "") or "").strip()

    def _pool_readiness_counts(self) -> dict[str, int]:
        nickname = self._xhs_self_nickname()
        readiness_fn = getattr(self._database, "count_pool_readiness", None)
        if callable(readiness_fn):
            try:
                counts = readiness_fn(xhs_self_nickname=nickname)
                available = int(counts.get("available", 0))
                return {
                    "available": max(0, available),
                    "copy_ready": max(
                        0,
                        int(counts.get("copy_ready", available)),
                    ),
                    "raw": max(0, int(counts.get("raw", available))),
                    "pending": max(0, int(counts.get("pending", 0))),
                    "admitted_pending_copy": max(
                        0,
                        int(counts.get("admitted_pending_copy", 0)),
                    ),
                    "admitted_pending_available": max(
                        0,
                        int(counts.get("admitted_pending_available", 0)),
                    ),
                }
            except Exception:
                logger.exception("Failed to load pool readiness counts")
        available = int(self._database.count_pool_candidates(xhs_self_nickname=nickname))
        return {
            "available": max(0, available),
            "copy_ready": max(0, available),
            "raw": max(0, available),
            "pending": 0,
            "admitted_pending_copy": 0,
            "admitted_pending_available": 0,
        }

    def _pending_expression_copy_demand(self, readiness: Mapping[str, int]) -> int:
        """Return copy work needed by either durable inventory watermark."""

        pending = max(0, int(readiness.get("admitted_pending_copy", 0)))
        copy_target = self.copy_ready_target_count
        if copy_target <= 0:
            return pending

        copy_deficit = max(0, copy_target - max(0, int(readiness.get("copy_ready", 0))))
        available_deficit = max(
            0,
            self.pool_available_target_count - max(0, int(readiness.get("available", 0))),
        )
        eligible_pending = max(0, int(readiness.get("admitted_pending_available", 0)))
        eligible_available_deficit = min(available_deficit, eligible_pending)
        return min(pending, max(copy_deficit, eligible_available_deficit))

    def count_pending_expression_copy_demand(self) -> int:
        """Return durable copy work allowed by copy and public-pool watermarks.

        ``copy_ready`` is the canonical count of fully gated, non-viewed fresh
        rows before the per-topic display window. Pending-copy rows never count
        as ready; their topic-window-eligible subset can nevertheless fill a
        public availability deficit. ``None``/``0`` at construction preserves
        the legacy drain-to-backlog behavior.
        """

        snapshot = self._load_copy_snapshot()
        readiness = snapshot.readiness if snapshot is not None else self._pool_readiness_counts()
        return self._pending_expression_copy_demand(readiness)

    def _load_copy_snapshot(self) -> PoolCopySnapshot | None:
        """Keep the legacy drain when no watermark or isolated reader is configured."""
        if self.copy_ready_target_count <= 0:
            return None
        if not callable(getattr(self._database, "load_pool_copy_snapshot", None)):
            return None
        return self._database.load_pool_copy_snapshot(xhs_self_nickname=self._xhs_self_nickname())

    async def serve(
        self,
        profile: SoulProfile,
        *,
        limit: int = 5,
        excluded_bvids: frozenset[str] = frozenset(),
        expression_mode: Literal["realtime", "precomputed"] = "precomputed",
        source_platform: str = "",
    ) -> list[Recommendation]:
        """Serve recommendations while preserving the legacy list API."""
        result = await self.serve_with_result(
            profile,
            limit=limit,
            excluded_bvids=excluded_bvids,
            expression_mode=expression_mode,
            source_platform=source_platform,
        )
        return result.items

    async def load_director_candidates(
        self,
        profile: SoulProfile,
        *,
        limit: int = 40,
        source_platform: str = "",
        excluded_keys: frozenset[str] = frozenset(),
    ) -> DirectorCandidateSnapshot:
        """Prepare a bounded, topic-stratified shortlist without consuming it.

        The Director store performs the final eligibility check and atomic
        commit. This reader deliberately does not call serve(), whose legacy
        persistence contract can retain a partial batch.
        """
        if not 1 <= limit <= 40:
            raise ValueError("director shortlist limit must be between 1 and 40")
        scope = normalize_source_platform(source_platform)
        snapshot = await self._database.load_pool_serve_snapshot_async(
            limit=limit * 3,
            source_platform=scope,
            xhs_self_nickname=self._xhs_self_nickname(),
            curator_history_limit=max(1, int(getattr(self._curator, "_history_window", 30))),
        )
        rows = [dict(row) for row in snapshot.candidate_rows]
        discovered = self._rows_to_discovered(rows)
        paired = list(zip(discovered, rows, strict=True))
        scoped_items = self._enforce_platform_scope(discovered, scope)
        scoped_ids = {id(item) for item in scoped_items}
        row_by_item_id: dict[int, dict[str, Any]] = {}
        for card, row in paired:
            if id(card) not in scoped_ids:
                continue
            row_by_item_id[id(card)] = dict(row)
        candidates = [
            card
            for card in scoped_items
            if card.item_key not in excluded_keys
            and card.bvid not in excluded_keys
            and not seen_bvid_matches(card.bvid, card.source_platform, snapshot.seen_bvids)
        ]
        # Unlike the legacy fuzzy fallback, Director admission never re-adds a
        # candidate excluded by the supplied dislike view just to fill a screen.
        candidates = self._exclude_disliked_topic_candidates(candidates, profile)
        candidates = self._filter_candidates_for_publication_serving(candidates)
        candidates = self._exclude_temporally_stale_candidates_for_serve(candidates)
        score_override, _ = await asyncio.to_thread(
            self._score_candidates_with_curator,
            candidates,
            (list(snapshot.curator_signals), list(snapshot.feedback_signals)),
            profile,
        )
        score_override = score_override or {}
        candidates.sort(
            key=lambda card: (
                -score_override.get(card.scoring_key, card.relevance_score),
                card.item_key,
            )
        )
        # Round-robin topic representatives keep lower-ranked directions in
        # the bounded menu. The 3x read and 40-card cap are engineering limits,
        # not calibrated relevance/diversity thresholds.
        groups: dict[str, list[DiscoveredContent]] = {}
        for card in candidates:
            groups.setdefault(card.topic_group or "unknown", []).append(card)
        selected: list[DiscoveredContent] = []
        while len(selected) < limit and any(groups.values()):
            for group in groups.values():
                if group and len(selected) < limit:
                    selected.append(group.pop(0))
        raw_rows = tuple(
            row_by_item_id[id(card)] for card in selected if id(card) in row_by_item_id
        )
        return DirectorCandidateSnapshot(
            items=tuple(selected),
            source_rows=raw_rows,
            scores={
                card.item_key: score_override.get(card.scoring_key, card.relevance_score)
                for card in selected
            },
            pool_counts=dict(snapshot.readiness),
        )

    async def serve_with_result(
        self,
        profile: SoulProfile,
        *,
        limit: int = 5,
        excluded_bvids: frozenset[str] = frozenset(),
        expression_mode: Literal["realtime", "precomputed"] = "precomputed",
        source_platform: str = "",
    ) -> ServeResult:
        """Serve one serialized batch with inventory/timing metadata."""
        async with self._serve_lock:
            return await self._serve_with_result_unlocked(
                profile,
                limit=limit,
                excluded_bvids=excluded_bvids,
                expression_mode=expression_mode,
                source_platform=source_platform,
            )

    def _enforce_platform_scope(
        self,
        candidates: list[DiscoveredContent],
        scope: str,
    ) -> list[DiscoveredContent]:
        """Drop candidates that do not belong to a requested platform scope.

        The candidate loaders are supposed to hand back a single family, so a
        mismatch here means the strict read drifted from its contract. Log it
        as an error and drop the rows: a scoped request must never leak
        another platform into the response, and letting the client filter it
        away would hide the drift instead of surfacing it.

        Public scopes use canonical content family; a Web tab includes custom
        sources without changing their independent quota ownership. Internal
        callers may still scope to a registered source ID. Classification uses
        ``source_family``, not ``source_platform`` alone. Legacy rows
        carry their platform only in the ``source`` strategy prefix
        (``zhihu-hot``), and ``_rows_to_discovered`` defaults their blank
        ``source_platform`` to bilibili; judging by that column would discard
        real stock the tab is advertising and log a phantom contract violation
        on every scoped request.
        """
        if not scope:
            return candidates
        kept: list[DiscoveredContent] = []
        leaked: list[str] = []
        for item in candidates:
            family = source_family(item.source_strategy, item.source_platform)
            if scope == family or scope == item.source_id:
                kept.append(item)
            else:
                leaked.append(f"{item.bvid}@{family}")
        if leaked:
            logger.error(
                "serve(source_platform=%s) candidate loader leaked %d cross-platform "
                "row(s): %s. Dropping them rather than returning off-platform picks.",
                scope,
                len(leaked),
                ", ".join(leaked[:10]),
            )
        return kept

    async def _serve_with_result_unlocked(
        self,
        profile: SoulProfile,
        *,
        limit: int,
        excluded_bvids: frozenset[str],
        expression_mode: Literal["realtime", "precomputed"],
        source_platform: str = "",
    ) -> ServeResult:
        """Unified recommendation entry point — always picks from the pool.

        All recommendation paths (generate, reshuffle, append) converge here.
        The engine is fully decoupled from Discovery: it only reads from the
        candidate pool in content_cache.

        Args:
            profile: User's soul profile for personalization.
            limit: Maximum number of recommendations.
            excluded_bvids: BVIDs already shown to the user (for pagination).
            expression_mode: ``"precomputed"`` uses pool-cached copy (fast),
                ``"realtime"`` generates fresh expressions via LLM (slow but
                higher quality).

        Returns:
            Recommendations plus inventory and phase timings.
        """
        label = "realtime" if expression_mode == "realtime" else "pool"
        scope = normalize_source_platform(source_platform)
        multiplier = 4 if excluded_bvids else 3
        candidate_limit = max(limit * multiplier, 40) + len(excluded_bvids)
        pool_snapshot_started = time.perf_counter()
        snapshot: Any | None = None
        curator_snapshot: tuple[list[dict[str, object]], list[dict[str, object]]] | None = None
        platform_floor_keys: set[str] = set()
        # Read current inventory on the dedicated SQLite worker. Worker JSON
        # snapshots cannot fence consumption or apply concurrent feedback.
        snapshot_loader = getattr(self._database, "load_pool_serve_snapshot_async", None)
        if callable(snapshot_loader):
            history_limit = max(1, int(getattr(self._curator, "_history_window", 30)))
            # Only pass the new keyword when a scope was actually requested:
            # test doubles and third-party adapters implement the historical
            # signature, and a cross-platform serve must keep working on them.
            snapshot_kwargs: dict[str, Any] = {
                "limit": candidate_limit,
                "xhs_self_nickname": self._xhs_self_nickname(),
                "curator_history_limit": history_limit,
            }
            if scope:
                snapshot_kwargs["source_platform"] = scope
            dislikes = tuple(
                getattr(getattr(profile, "preferences", None), "disliked_topics", ()) or ()
            )
            if (dislikes or excluded_bvids) and call_accepts_keyword(snapshot_loader, "backfill"):
                snapshot_kwargs["backfill"] = PoolServeBackfill(limit, excluded_bvids, dislikes)
            snapshot = await snapshot_loader(**snapshot_kwargs)
            pool_readiness = dict(snapshot.readiness)
            discovered_rows = self._rows_to_discovered(list(snapshot.candidate_rows))
            topup_total = sum(int(count) for _, count in (snapshot.platform_topups or ()))
            if topup_total > 0 and discovered_rows:
                platform_floor_keys.update(
                    item.scoring_key for item in discovered_rows[-topup_total:]
                )
            candidates = self._enforce_platform_scope(discovered_rows, scope)
            loaded_count = int(snapshot.loaded_count)
            if snapshot.platform_topups:
                logger.info(
                    "serve platform floor topped up %s",
                    ", ".join(f"{name}+{count}" for name, count in snapshot.platform_topups),
                )
            if excluded_bvids:
                candidates = [item for item in candidates if item.bvid not in excluded_bvids]
            after_exclude_count = len(candidates)
            candidates = self._exclude_disliked_topic_candidates_for_serve(candidates, profile)
            after_disliked_count = len(candidates)
            if snapshot.seen_bvids:
                candidates = [
                    item
                    for item in candidates
                    if not seen_bvid_matches(item.bvid, item.source_platform, snapshot.seen_bvids)
                ]
            after_viewed_count = len(candidates)
            candidates = self._filter_candidates_for_publication_serving(candidates)
            curator_snapshot = (
                list(snapshot.curator_signals),
                list(snapshot.feedback_signals),
            )
        else:
            # Compatibility path for test doubles and third-party adapters.
            self._last_compat_platform_floor_keys: frozenset[str] = frozenset()
            pool_readiness = await asyncio.to_thread(self._pool_readiness_counts)
            if int(pool_readiness.get("available", 0)) > 0:
                # Same rule as the snapshot loader: subclasses and test doubles
                # override this with the historical signature, so a
                # cross-platform serve must not hand them a new keyword.
                loader_kwargs: dict[str, Any] = {
                    "limit": candidate_limit,
                    "excluded_bvids": excluded_bvids,
                }
                if scope:
                    loader_kwargs["source_platform"] = scope
                (
                    candidates,
                    loaded_count,
                    after_exclude_count,
                    after_disliked_count,
                    after_viewed_count,
                ) = await asyncio.to_thread(
                    partial(self._load_filtered_serve_candidates, profile, **loader_kwargs)
                )
                platform_floor_keys.update(getattr(self, "_last_compat_platform_floor_keys", ()))
            else:
                candidates = []
                loaded_count = 0
                after_exclude_count = 0
                after_disliked_count = 0
                after_viewed_count = 0
        before_temporal_count = len(candidates)
        candidates = self._exclude_temporally_stale_candidates_for_serve(candidates)
        after_temporal_count = len(candidates)
        after_viewed_count = after_temporal_count
        if after_temporal_count < before_temporal_count:
            logger.info(
                "serve(/%s) filtered %d temporally stale candidate(s) at the final "
                "in-memory read boundary",
                label,
                before_temporal_count - after_temporal_count,
            )
        pool_snapshot_ms = (time.perf_counter() - pool_snapshot_started) * 1000.0
        servable_pool_count = pool_readiness["available"]
        raw_pool_count = pool_readiness["raw"]
        pending_pool_count = pool_readiness["pending"]
        if servable_pool_count <= 0:
            logger.info(
                "serve(/%s) skipped: no servable pool candidates (raw=%d pending=%d)",
                label,
                raw_pool_count,
                pending_pool_count,
            )
            self._last_served_bvids = frozenset()
            self._notify_copy_pending("serve_insufficient")
            return ServeResult(
                items=[],
                pool_counts_after=pool_readiness,
                timings=ServeTimings(pool_snapshot_ms=pool_snapshot_ms),
            )
        if after_disliked_count < after_exclude_count:
            logger.info(
                "serve(/%s) filtered %d candidate(s) by profile disliked_topics",
                label,
                after_exclude_count - after_disliked_count,
            )
        if after_viewed_count == 0:
            logger.warning(
                "serve(/%s) loaded 0 usable candidates from servable=%d "
                "(raw=%d pending=%d) after filters: loaded=%d "
                "after_exclude=%d after_disliked=%d after_viewed=%d. Skipping curator, "
                "MMR embeddings, and recommendation writes.",
                label,
                servable_pool_count,
                raw_pool_count,
                pending_pool_count,
                loaded_count,
                after_exclude_count,
                after_disliked_count,
                after_viewed_count,
            )
            self._last_served_bvids = frozenset()
            self._notify_copy_pending("serve_insufficient")
            return ServeResult(
                items=[],
                pool_counts_after=pool_readiness,
                timings=ServeTimings(pool_snapshot_ms=pool_snapshot_ms),
            )

        # Apply the prewarmed canonical map without provider I/O. Cold caches
        # keep their original groups until the background warmer catches up.
        await self._merge_topic_supergroups(candidates)

        prev_bvids = self._last_served_bvids

        # Surface "pool says N but serve loads fewer" mismatches with enough
        # readiness detail to distinguish pending material from query drift.
        if servable_pool_count != loaded_count:
            logger.info(
                "serve(/%s) pool/load mismatch: count=%d → loaded=%d"
                " → after_exclude=%d → after_disliked=%d → after_viewed=%d "
                "(raw=%d pending=%d)",
                label,
                servable_pool_count,
                loaded_count,
                after_exclude_count,
                after_disliked_count,
                after_viewed_count,
                raw_pool_count,
                pending_pool_count,
            )

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "Recommendation candidate summary (serve/%s): %s",
                label,
                json.dumps(
                    self._build_debug_summary(candidates, prev_bvids=prev_bvids),
                    ensure_ascii=False,
                ),
            )
        # Bound the MMR/diversity selector even for compatibility loaders that
        # return more rows than the requested candidate limit, while preserving
        # trailing Platform Floor top-up rows so secondary platforms are never
        # silently truncated away.
        if len(candidates) > candidate_limit:
            if platform_floor_keys:
                primary_window = [
                    item for item in candidates if item.scoring_key not in platform_floor_keys
                ]
                floor_window = [
                    item for item in candidates if item.scoring_key in platform_floor_keys
                ]
                candidates = [*primary_window[:candidate_limit], *floor_window]
            else:
                candidates = candidates[:candidate_limit]

        score_override, amplification_guard = await asyncio.to_thread(
            self._score_candidates_with_curator,
            candidates,
            curator_snapshot,
            profile,
        )

        # v0.3.44+: pre-fetch embeddings for MMR-based diversification.
        # In v0.3.45+ discovery and classify_pool_backlog warm these into
        # the L2 SQLite cache up front, so this should be near-zero on
        # the hot path. The elapsed/coverage log below makes regressions
        # in cache warming visible — sustained "elapsed > 500ms" or
        # "coverage < 100%" means warm hooks are missing items.
        _embed_t0 = time.monotonic()
        embeddings = await self._fetch_candidate_embeddings(candidates)
        _embed_elapsed_ms = (time.monotonic() - _embed_t0) * 1000.0
        if candidates:
            logger.info(
                "MMR embedding fetch: coverage=%d/%d elapsed=%.0fms",
                len(embeddings),
                len(candidates),
                _embed_elapsed_ms,
            )

        # Cover-visual bonus (opt-in, multimodal embedding only): nudges the
        # ranking toward on-style covers, consistent with the delight surface.
        # Hot-path-safe — lookup-only (never fetches a cover on serve()); empty
        # map when multimodal is off, so the default feed ranking is unchanged.
        page_anchors: dict[str, list[float]] = {}
        visual_bonus = await self._visual_bonus_map(candidates, profile, page_anchors=page_anchors)
        # User visual-profile bonus (P1, opt-in): cover vs the user's own
        # liked/disliked cover centroids. Independent of the cover↔text bonus
        # above and added on top; empty map when the feature is off or no
        # centroids are loaded, so the default feed ranking is unchanged.
        visual_profile_bonus = await self._visual_profile_bonus_map(candidates)
        # Video keyframe bonus (P3, opt-in): the user's visual centroids matched
        # against actual video frames rather than an UP-chosen cover. Third
        # independent signal, stacked the same way; empty map when off.
        keyframe_bonus = await self._keyframe_bonus_map(candidates)
        # Danmaku bonus (P2, opt-in): the only non-visual signal here — what
        # the audience discusses, which title+description miss entirely on the
        # Bilibili path. Empty map when off.
        danmaku_bonus = await self._danmaku_bonus_map(
            candidates, profile, page_anchors=page_anchors
        )
        combined_bonus: dict[str, float] = dict(visual_bonus)
        for extra in (visual_profile_bonus, keyframe_bonus, danmaku_bonus):
            for scoring_key, bonus in extra.items():
                combined_bonus[scoring_key] = combined_bonus.get(scoring_key, 0.0) + bonus

        # Cross-platform fairness: align the stacked bonus within each
        # platform's own pool around semantic zero. Without this, a
        # platform that lacks a signal (bangumi/xhs have no danmaku or
        # keyframes) is structurally shorter than Bilibili on combined_bonus
        # and gets squeezed out of the top — observed: enabling P2 dropped
        # bangumi in the top-25 from 3 to 1 purely on height. Zero-anchored
        # side alignment means a platform only loses *intra-platform*
        # discrimination for a missing signal, not *cross-platform* height:
        # its strongest candidate reaches the current global side maximum,
        # while a single-platform batch keeps its absolute signal. No-op when combined_bonus is
        # empty (all signals off / no centroids) — ranking stays byte-identical.
        combined_bonus = self._normalize_bonus_per_platform(candidates, combined_bonus)

        curator_relevance_weight: float | None = None
        if score_override:
            weights = getattr(self._curator, "_weights", None)
            curator_relevance_weight = float(getattr(weights, "relevance", 0.30) or 0.30)

        (
            ranked,
            selector_worker_ms,
            event_loop_resume_delay_ms,
        ) = await self._select_diversified_batch_with_timing_async(
            candidates,
            limit=limit,
            score_override=score_override,
            embeddings=embeddings,
            amplification_guard=amplification_guard,
            relevance_bonus=combined_bonus,
            batch_platform_cap=self.batch_platform_cap,
            bonus_scale=curator_relevance_weight,
            recent_feedback=curator_snapshot[1] if curator_snapshot and score_override else None,
        )
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "Recommendation picked summary (serve/%s): %s",
                label,
                json.dumps(
                    self._build_debug_summary(ranked, prev_bvids=prev_bvids),
                    ensure_ascii=False,
                ),
            )
        recommendations: list[Recommendation] = []
        for item in ranked:
            rec = Recommendation(
                content=item,
                confidence=item.relevance_score,
                presented=False,
            )
            if expression_mode == "precomputed":
                rec.expression = _copy_text(item.pool_expression)
                rec.topic_label = _copy_text(item.pool_topic_label)
                # v0.3.57+: pool gate (get_pool_candidates SQL) now requires
                # pool_expression / pool_topic_label non-empty before a row
                # is considered in-pool, so this fallback path should never
                # fire in production. Keep it as a race-window safety net
                # and log loudly when it does — the warning is the canary.
                if not rec.expression:
                    logger.warning(
                        "Pool gate leak: bvid=%s pool_expression unusable at "
                        "serve time (expected to be filtered out by "
                        "get_pool_candidates SQL). Falling back to template.",
                        item.bvid,
                    )
                    rec.expression = self._fallback_expression(item)
                if not rec.topic_label:
                    rec.topic_label = self._fallback_topic_label(item)
            recommendations.append(rec)

        # Realtime copy is provider I/O and may take seconds. Generate it
        # before the final SQLite eligibility transaction so that transaction
        # remains the last authoritative TTL check before response assembly.
        if expression_mode == "realtime":
            await self._write_realtime_copy(recommendations, profile)

        isolated_persist = getattr(self._database, "persist_pool_serve_async", None)
        if not callable(isolated_persist):
            # Legacy and third-party adapters have no writer-locked temporal
            # check. Re-evaluate after all provider awaits and immediately
            # before their history write so a row that expired while realtime
            # copy was generated is neither recorded nor returned. The native
            # SQLite path deliberately keeps its stronger in-transaction check
            # below, which remains authoritative for the final race window.
            before_fallback_temporal_count = len(ranked)
            ranked = self._exclude_temporally_stale_candidates_for_serve(ranked)
            eligible_item_ids = {id(item) for item in ranked}
            recommendations = [
                rec for rec in recommendations if id(rec.content) in eligible_item_ids
            ]
            if len(ranked) < before_fallback_temporal_count:
                logger.info(
                    "serve(/%s) filtered %d temporally stale candidate(s) at the "
                    "legacy persistence boundary",
                    label,
                    before_fallback_temporal_count - len(ranked),
                )

        # Critical-path write: one short transaction on the dedicated serve
        # worker inserts history and marks the selected pool rows shown. This
        # removes the old cross-thread shared-connection access and closes the
        # duplicate window between insert and detached marking.
        recommendation_rows = [
            {
                "bvid": rec.content.bvid,
                "item_key": rec.content.item_key,
                "expression": rec.expression,
                "topic": rec.topic_label,
                "confidence": rec.confidence,
                "presented": 0,
            }
            for rec in recommendations
        ]
        ranked_bvids = [item.bvid for item in ranked]
        persist_started = time.perf_counter()
        if callable(isolated_persist):
            persisted = await isolated_persist(recommendation_rows, ranked_bvids)
            ids = list(persisted.recommendation_ids)
            # Third-party/legacy storage adapters may still return the older
            # result shape with recommendation_ids only. Treat that shape as
            # "all rows committed" until the adapter adopts exact commit
            # reporting.
            committed_bvids = getattr(persisted, "committed_bvids", None)
            temporally_stale_bvids = tuple(getattr(persisted, "temporally_stale_bvids", ()))
            skipped_bvids = tuple(getattr(persisted, "skipped_bvids", ()))
            shown_committed = True
        else:
            committed_bvids = None
            temporally_stale_bvids = ()
            skipped_bvids = ()
            shown_committed = False
            if not recommendation_rows:
                ids = []
            else:
                ids = await asyncio.to_thread(
                    self._database.batch_insert_recommendations,
                    recommendation_rows,
                )
        persist_ms = (time.perf_counter() - persist_started) * 1000.0
        if committed_bvids is None:
            for rec, rec_id in zip(recommendations, ids, strict=True):
                rec.recommendation_id = rec_id
        else:
            rec_by_bvid = {rec.content.bvid: rec for rec in recommendations}
            item_by_bvid = {item.bvid: item for item in ranked}
            committed_recommendations: list[Recommendation] = []
            committed_ranked: list[DiscoveredContent] = []
            for bvid, rec_id in zip(committed_bvids, ids, strict=True):
                committed_rec = rec_by_bvid.get(bvid)
                committed_item = item_by_bvid.get(bvid)
                if committed_rec is None or committed_item is None:
                    logger.error(
                        "pool serve commit returned unknown bvid=%s; omitting it from response",
                        bvid,
                    )
                    continue
                committed_rec.recommendation_id = rec_id
                committed_recommendations.append(committed_rec)
                committed_ranked.append(committed_item)
            if len(committed_recommendations) != len(recommendations):
                logger.info(
                    "pool serve commit retained %d/%d selected recommendation(s); "
                    "temporally_stale=%d skipped=%d",
                    len(committed_recommendations),
                    len(recommendations),
                    len(temporally_stale_bvids),
                    len(skipped_bvids),
                )
            recommendations = committed_recommendations
            ranked = committed_ranked

        # Snapshot for the next call only after the atomic write confirms what
        # was actually committed. A candidate rejected at the final temporal
        # boundary must never masquerade as served carryover.
        self._last_served_bvids = frozenset(item.bvid for item in ranked if item.bvid)

        consumed = len(ids)
        removed_from_pool = consumed + len(set(temporally_stale_bvids) | set(skipped_bvids))
        pool_counts_after = {key: max(0, int(value)) for key, value in pool_readiness.items()}
        for key in ("available", "copy_ready", "raw"):
            if key in pool_counts_after:
                pool_counts_after[key] = max(0, pool_counts_after[key] - removed_from_pool)

        if shown_committed:
            self._schedule_pool_inventory_commit(pool_counts_after)
        elif ranked_bvids:
            # Compatibility path for adapters without isolated writes.
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._mark_pool_shown_async(ranked_bvids))
            except RuntimeError:
                self._database.mark_pool_items_shown(ranked_bvids)
                await self._notify_pool_inventory_commit(pool_counts_after)
        return ServeResult(
            items=recommendations,
            pool_counts_after=pool_counts_after,
            timings=ServeTimings(
                pool_snapshot_ms=pool_snapshot_ms,
                embedding_ms=_embed_elapsed_ms,
                selector_worker_ms=selector_worker_ms,
                event_loop_resume_delay_ms=event_loop_resume_delay_ms,
                persist_ms=persist_ms,
            ),
        )

    async def _mark_pool_shown_async(self, bvids: list[str]) -> None:
        """Fire-and-forget pool-marking helper. Never raises."""
        try:
            # Keep this short UPDATE on the event-loop thread. Unlike the
            # awaited serve reads/writes above, this task intentionally
            # outlives ``serve()``; moving it to a worker lets callers close
            # the shared SQLite connection while the worker is still using
            # it (and can crash the interpreter inside sqlite3). The costly
            # mature-database scans remain off-loop, while this bounded write
            # normally updates only the served batch (10 rows).
            self._database.mark_pool_items_shown(bvids)
            await self._notify_pool_inventory_commit()
        except Exception:
            logger.exception(
                "mark_pool_items_shown (detached) failed for %d bvids",
                len(bvids),
            )

    def set_pool_inventory_commit_callback(self, callback: Callable[..., object] | None) -> None:
        """Set the hook run only after the shown-state write commits."""
        self._pool_inventory_commit_callback = callback

    def serve_outbox_depth(self) -> int:
        """Return the current number of buffered serve-write batches."""
        if self._serve_outbox is None:
            return 0
        try:
            return int(self._serve_outbox.count() or 0)
        except Exception:
            return 0

    def _schedule_pool_inventory_commit(self, counts: dict[str, int]) -> None:
        """Notify inventory observers after the response-critical DB commit."""
        coro = self._notify_pool_inventory_commit(counts)
        if self.task_registry is not None:
            self.task_registry.track("recommendation.pool_commit", coro)
            return
        asyncio.create_task(coro)

    async def _notify_pool_inventory_commit(
        self,
        counts: dict[str, int] | None = None,
    ) -> None:
        callback = self._pool_inventory_commit_callback
        if callback is not None:
            try:
                accepts_counts = False
                try:
                    signature = inspect.signature(callback)
                    accepts_counts = any(
                        parameter.kind
                        in (
                            inspect.Parameter.POSITIONAL_ONLY,
                            inspect.Parameter.POSITIONAL_OR_KEYWORD,
                            inspect.Parameter.VAR_POSITIONAL,
                        )
                        for parameter in signature.parameters.values()
                    )
                except (TypeError, ValueError):
                    pass
                result = callback(counts) if accepts_counts else callback()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("pool inventory commit callback failed")
        # The shown-state commit is now durable, so a demand-driven copy
        # coordinator may refill the ready watermark in the background. This
        # notifier is synchronous/non-blocking and never runs provider work on
        # the response path.
        self._notify_copy_pending("inventory_consumed")

    # Hybrid rule for online supergroup merging:
    #   - Strict embedding alone: sim >= 0.90 (catches 自走棋↔金铲铲之战
    #     0.902 across name boundaries).
    #   - Shared 2-char prefix + loose embedding: sim >= 0.80 (catches
    #     动漫族 0.80–0.88, 游戏族 0.84–0.87 — locality signal protects
    #     against transitive bridging that collapses a 40-group batch
    #     into one bucket).
    # Probe against live pool: should-merge band 0.80–0.92, should-
    # separate band caps near 0.82. Embedding alone at 0.83 cascades
    # via union-find; prefix gates loose-band merges.
    _SUPERGROUP_STRICT_THRESHOLD = 0.90
    _SUPERGROUP_LOOSE_THRESHOLD = 0.80
    _SUPERGROUP_PREFIX_LEN = 2

    @staticmethod
    def _build_supergroup_canonical_map(
        embeddings: dict[str, list[float]],
        *,
        strict: float,
        loose: float,
        prefix_len: int,
    ) -> dict[str, str]:
        """Build a deterministic union-find map from topic embeddings."""
        from openbiliclaw.llm.embedding import PreparedEmbedding

        # Different labels can collapse to the exact same coordinates. Do
        # not let either label join a component, even via a third neighbor:
        # these merges are written back to the pool and affect future votes.
        vectors = {label: PreparedEmbedding(vec) for label, vec in embeddings.items()}
        counts = Counter(vec.coordinates for vec in vectors.values() if vec.usable)
        labels = [
            label for label, vec in vectors.items() if vec.usable and counts[vec.coordinates] == 1
        ]
        parent: dict[str, str] = {label: label for label in labels}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra == rb:
                return
            if rb < ra:
                ra, rb = rb, ra
            parent[rb] = ra

        for index, first in enumerate(labels):
            for second in labels[index + 1 :]:
                similarity = vectors[first].similarity(vectors[second])
                shared_prefix = (
                    first[:prefix_len] == second[:prefix_len] and len(first) >= prefix_len
                )
                if similarity >= strict or (shared_prefix and similarity >= loose):
                    union(first, second)

        return {label: canonical for label in labels if (canonical := find(label)) != label}

    @classmethod
    async def _build_supergroup_canonical_map_async(
        cls,
        embeddings: dict[str, list[float]],
        *,
        strict: float,
        loose: float,
        prefix_len: int,
    ) -> dict[str, str]:
        """Build the CPU-heavy pairwise map without blocking the event loop."""
        started = time.monotonic()
        result = await asyncio.to_thread(
            cls._build_supergroup_canonical_map,
            embeddings,
            strict=strict,
            loose=loose,
            prefix_len=prefix_len,
        )
        elapsed = time.monotonic() - started
        if elapsed > 0.05:
            logger.warning(
                "Topic supergroup CPU build took %.0fms in worker thread (%d labels)",
                elapsed * 1000.0,
                len(embeddings),
            )
        return result

    async def _merge_topic_supergroups(
        self,
        candidates: list[DiscoveredContent],
    ) -> None:
        """Apply the precomputed supergroup canonical map to candidates.

        The actual semantic merging happens in
        :meth:`prewarm_supergroup_embeddings`, which runs each refresh
        tick and uses ``"label | sample_titles"`` for accurate
        disambiguation of short Chinese labels (a label-only embedding
        of "赛博朋克" vs "动漫" can land at sim ≥ 0.90 and falsely
        collapse the entire entertainment family into one bucket).

        Serve-time is now a pure dict lookup — no embedding API calls,
        no pairwise comparison. When the map is empty (cold start, or
        the prewarmer hasn't run yet), this method is a no-op so we
        do not produce false-positive merges from on-the-fly label-only
        embeddings.
        """
        if not self._supergroup_canonical_map or len(candidates) < 2:
            return

        canonical_map = self._supergroup_canonical_map
        merges: list[tuple[str, str]] = []
        for item in candidates:
            key = (item.topic_group or "").strip().lower()
            if not key:
                continue
            canonical = canonical_map.get(key)
            if canonical and canonical != key:
                merges.append((key, canonical))
                item.topic_group = canonical

        if merges:
            # Dedup the log line — each (src, dst) pair shows once.
            unique_merges = sorted({m for m in merges})
            logger.info(
                "Topic supergroup merges (serve, cached): %s",
                ", ".join(f"{src}→{dst}" for src, dst in unique_merges),
            )

    async def _copy_embedding(self, text: str) -> tuple[float, ...]:
        """Keep a failed optional embedding from cancelling otherwise usable copy."""
        if self._embedding_service is None or not text:
            return ()
        try:
            return unit_embedding(await self._embedding_service.embed(text))
        except Exception:
            logger.debug("Optional live copy embedding failed", exc_info=True)
            return ()

    async def _select_relevant_interests(
        self,
        content: DiscoveredContent,
        profile: SoulProfile,
        *,
        top_k: int = _LIVE_COPY_INTEREST_CAP,
    ) -> list[dict[str, object]]:
        """Match visible phrases first, then add distinctive semantic evidence."""
        return (await self._select_copy_interests([content], profile, top_k=top_k))[0]

    async def _select_copy_interests(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        top_k: int = _LIVE_COPY_INTEREST_CAP,
    ) -> list[list[dict[str, object]]]:
        """Prepare the profile's interest vectors once for these cards only."""
        if not batch or top_k <= 0:
            return [[] for _ in batch]
        interests = content_interest_candidates(profile)
        by_name: dict[str, dict[str, object]] = {tag["name"]: dict(tag) for tag in interests}
        if not by_name:
            return [[] for _ in batch]

        service = self._embedding_service if len(interests) > 1 else None
        texts = [self._mmr_embedding_text(item, service) for item in batch]
        vectors: dict[str, tuple[float, ...]] = {}
        requested = dict.fromkeys(texts)
        if service is not None:
            for text in requested:
                if unit := await self._copy_embedding(text):
                    vectors[text] = unit

        # Avoid re-requesting a missing interest for every card. Only
        # successful results live in this batch; the next batch can retry.
        dimensions = {len(vector) for vector in vectors.values()}
        if dimensions:
            for name in by_name:
                if name not in requested and (unit := await self._copy_embedding(name)):
                    vectors[name] = unit
        units = [vectors.get(name, ()) for name in by_name]
        labels_by_dimension = {}
        for dim in dimensions:
            aligned = [vector if len(vector) == dim else () for vector in units]
            if any(aligned):
                labels_by_dimension[dim] = prepare_interest_labels(interests, aligned)

        names = list(by_name)
        results = []
        for item, text in zip(batch, texts, strict=True):
            unit = vectors.get(text, ())
            labels = labels_by_dimension.get(len(unit))
            evidence = (item.title, item.description, item.body_text)
            if labels is None:
                mentions = interest_mentions(names, evidence)
                ranked = [name for name in names if name.casefold() in mentions][:top_k]
            else:
                ranked = rank_related_interests(
                    unit, labels, top_k=top_k, evidence=evidence, fill_to=_LIVE_COPY_FILL_TO
                )
            results.append([by_name[name] for name in ranked])
        if not labels_by_dimension and not any(results):
            # Use the legacy shared prior only when no card has evidence.
            fallback = list(by_name.values())[:top_k]
            return [fallback for _ in batch]
        return results

    async def prewarm_supergroup_embeddings(self) -> int:
        """Compute the supergroup canonical map for use by the popup hot path.

        Embeds ``"{label} | {top-5 titles}"`` for every distinct
        ``topic_group`` in the fresh pool, then runs the union-find
        merge (strict 0.90, loose 0.80 with shared 2-char prefix) and
        stores the resulting ``label → canonical`` mapping in
        ``self._supergroup_canonical_map``. ``serve()`` then consumes
        this map as a pure dict lookup — no API calls, no pairwise
        comparison on the user's "换一批" click.

        Title context matters here: short Chinese labels are deceptively
        similar in raw embedding space (赛博朋克 ≈ 动漫 at sim ≥ 0.90
        without titles), and that bug looked like "30 of 40 candidates
        belong to one bucket" in production logs. The titles disambiguate.

        Returns the number of labels considered.
        """
        if self._embedding_service is None:
            self._supergroup_canonical_map = {}
            return 0

        groups = self._database.get_topic_group_samples()
        logger.info(
            "Topic supergroup prewarm: %d groups (top-by-population)",
            len(groups),
        )
        if len(groups) < 2:
            self._supergroup_canonical_map = {}
            return len(groups)

        embedding_service = self._embedding_service

        async def _embed_with_titles(label: str, titles: list[str]) -> tuple[str, list[float]]:
            text = f"{label} | {' | '.join(titles)}" if titles else label
            vec = await embedding_service.embed(text)
            return label.lower(), vec

        results = await asyncio.gather(
            *(_embed_with_titles(label, titles) for label, titles in groups)
        )
        embeddings: dict[str, list[float]] = {label: vec for label, vec in results if vec}
        if len(embeddings) < 2:
            self._supergroup_canonical_map = {}
            return len(embeddings)

        labels = list(embeddings.keys())
        new_map = await self._build_supergroup_canonical_map_async(
            embeddings,
            strict=self._SUPERGROUP_STRICT_THRESHOLD,
            loose=self._SUPERGROUP_LOOSE_THRESHOLD,
            prefix_len=self._SUPERGROUP_PREFIX_LEN,
        )
        self._supergroup_canonical_map = new_map

        if new_map:
            logger.info(
                "Topic supergroup canonical map rebuilt (prewarm): %d labels, %d merges",
                len(labels),
                len(new_map),
            )
            # v0.3.56+: also update existing pool rows to the canonical
            # form. Without this, ``Recommendation candidate summary``
            # logs show "动漫" / "动漫杂谈" / "动漫二次元" as 3 separate
            # topic_groups even after the map says they're synonyms,
            # because the merge only ran at serve time. Mass-update
            # makes downstream SQL (`get_topic_group_samples`,
            # `count_pool_by_franchise`-equivalent group-by analytics,
            # popup status displays) see the same canonical form
            # serve-time would.
            canonicalize = getattr(self._database, "canonicalize_topic_groups", None)
            if callable(canonicalize):
                try:
                    rewritten = canonicalize(new_map)
                    if rewritten:
                        logger.info(
                            "Topic supergroup canonical map applied to pool: %d row(s) rewritten",
                            rewritten,
                        )
                except Exception:
                    logger.exception(
                        "canonicalize_topic_groups failed; pool topic_group "
                        "values will lazy-merge at serve time only"
                    )
        return len(labels)

    async def prewarm_pool_mmr_embeddings(self, *, limit: int = 200) -> int:
        """Warm the MMR embedding L2 cache for the current pool.

        Companion to ``warm_mmr_embeddings`` (which fires per-item at
        discovery / classification time) — this method handles the
        migration / cold-restart case where the pool already contains
        items that pre-date the warming hooks. Called from the refresh
        loop and at startup so the next ``serve()`` is an L2 hit even
        on day 1 of a deploy.

        ``limit`` defaults to 200 — covers the candidate window that
        ``serve()`` actually pulls from, sized so a fresh-restart warm
        completes in a few minutes against a slow local embedding
        provider (Ollama). Idempotent: ``EmbeddingService.embed``
        short-circuits on L2 hit.

        Return contract (lever 4 observability — let callers tell a benign
        cold start from a broken embedding backend):
          * ``>0`` — items warmed.
          * ``0``  — there WERE candidates but none embedded → the embedding
            backend is unreachable (e.g. Ollama down). Worth retrying.
          * ``-1`` — nothing to warm (no embedding service, or pool empty);
            retrying is pointless — the cache lazy-fills as the pool fills.
        """
        if self._embedding_service is None:
            logger.debug("Pool MMR prewarm skipped: embedding service not configured")
            return -1
        candidates = self._load_pool_candidates(limit=limit)
        if not candidates:
            logger.debug(
                "Pool MMR prewarm skipped: pool has no servable candidates yet — "
                "nothing to warm (cache lazy-fills as discovery classifies the pool)"
            )
            return -1
        warmed = await self.warm_mmr_embeddings(candidates)
        if warmed == 0:
            logger.warning(
                "Pool MMR prewarm: 0/%d items embedded — the embedding backend "
                "looks unreachable (e.g. Ollama down). Recommendation diversity "
                "(MMR) degrades until it recovers; see embed-failure debug logs.",
                len(candidates),
            )
        else:
            logger.info(
                "Pool MMR embedding prewarm: %d/%d items warmed",
                warmed,
                len(candidates),
            )
        # Backfill cover embeddings for the same pool window when multimodal is
        # active — so enabling it later doesn't leave older pool content without
        # a cover vector while newly-discovered items get warmed at admission.
        # No-op (and zero cost) when multimodal is off. Best-effort: a cover
        # failure must not affect the MMR prewarm return contract above.
        if self._cover_embedding_active():
            try:
                await self._prewarm_pool_covers(candidates)
            except Exception:
                logger.debug("Pool cover prewarm raised (ignored)", exc_info=True)
        # P3: fetch + embed video keyframes for pool rows that lack them. Same
        # best-effort contract as the cover prewarm — it must never affect the
        # MMR return value above. No-op when the flag or multimodal is off.
        if self._keyframe_active():
            try:
                await self.prewarm_pool_keyframes(limit=self._keyframe_fetch_limit)
            except Exception:
                logger.debug("Pool keyframe prewarm raised (ignored)", exc_info=True)
        # P2: fetch + condense + embed danmaku for pool rows that lack them.
        # Same best-effort contract; no-op when the flag is off or no Bilibili
        # client was injected.
        if self._danmaku_active():
            try:
                await self.prewarm_pool_danmaku(limit=self._danmaku_fetch_limit)
            except Exception:
                logger.debug("Pool danmaku prewarm raised (ignored)", exc_info=True)
        return warmed

    async def precompute_pool_copy(
        self,
        *,
        profile: SoulProfile,
        limit: int = 20,
        delight_limit: int = 30,
        batch_size: int = _DEFAULT_EXPRESSION_BATCH_SIZE,
    ) -> int:
        """Precompute fast-path popup copy for fresh pool candidates.

        v0.3.47+: batches dispatched in parallel via ``asyncio.gather``,
        bounded by ``expression_batch_concurrency`` (default 2), and
        ``batch_size`` defaults to 30. Real-provider concurrency testing
        showed 45 can occasionally produce malformed batch JSON on
        recommendation copy, so this path stays conservative while
        discovery eval uses the larger text batch.
        With the previous serial × ``batch_size=8`` shape, a 60-item
        backlog needed 8 LLM calls and 8 sequential round trips. The new
        shape needs 2 LLM calls running concurrently — popup copy
        catches up minutes faster.

        v0.3.62+: expression generation is guarded by
        ``self._expression_lock``; delight backfill runs in a detached
        ``asyncio.create_task`` with its own ``self._delight_lock``. The
        previous single ``_precompute_lock`` held both flows under one
        gate, so a slow delight pass would stall the next expression
        batch even though pool items already needed ``pool_expression``.
        Splitting the locks lets expression and delight progress
        independently while the per-flow lock still prevents
        back-to-back fires from updating the same delight rows twice.

        The per-strategy fire-and-forget tasks queued from
        ``_run_refresh_plan`` therefore can't load the same
        un-precomputed candidates twice for expression generation.

        Also backfills delight fields from Evo's relevance result for
        un-scored candidates, including card reasons for items above the
        delight threshold.

        Args:
            profile: Current soul profile used for personalisation.
            limit: Max pool candidates to generate expression copy for.
            delight_limit: Max un-scored candidates to evaluate for delight
                potential. Independent from ``limit`` because delight scans
                the whole pool for missing scores, not just items that need
                expression copy — sharing one limit would starve delight
                scoring whenever the copy queue is short.
            batch_size: Batch size for expression generation LLM calls.
        """
        # v0.3.59+: classify_pool_backlog fires as a detached task instead
        # of awaiting. Previously precompute waited for classify to finish
        # before reading candidates — under v_voucher rate limit this
        # serialised the entire pipeline because classify backlog could
        # take minutes per cycle. Production logs (2026-05-05 21:15-21:36)
        # showed pool_available stuck at 0 for 16+ min because precompute
        # was queued behind classify. Now both run on their own cadence;
        # precompute reads whatever's available right now and the periodic
        # refresh-loop drain (runtime/refresh.py:_drain_pool_precompute_backlog)
        # picks up freshly-classified items on the next tick.
        try:
            self._spawn_detached_task(
                "classify_pool_backlog_detached",
                self._safe_classify_pool_backlog(profile=profile, limit=limit),
            )
        except Exception:
            logger.exception("classify_pool_backlog detach failed, continuing with precompute")

        # v0.3.62+: delight scoring runs detached so it doesn't block
        # expression generation or the caller. Its own _delight_lock
        # (taken inside _safe_precompute_delight_scores) keeps
        # back-to-back fires from re-scoring the same items.
        def _spawn_delight() -> None:
            try:
                self._spawn_detached_task(
                    "precompute_delight_scores_detached",
                    self._safe_precompute_delight_scores(
                        profile=profile,
                        limit=delight_limit,
                    ),
                )
            except Exception:
                logger.exception("precompute_delight_scores detach failed")

        completed = await self._drain_expression_copy(
            profile=profile, limit=limit, batch_size=batch_size
        )

        # Fire delight scoring outside the expression lock so the next
        # expression batch can start immediately while delight catches up.
        _spawn_delight()
        return completed

    def _supply_pool_dislikes(self, profile: SoulProfile) -> None:
        """Keep standalone copy and delight in sync with the supplied profile."""
        set_topics = getattr(self._database, "set_delight_disliked_topics", None)
        if callable(set_topics):
            prefs = getattr(profile, "preferences", None)
            set_topics(getattr(prefs, "disliked_topics", []) or [])

    async def _drain_expression_copy(
        self,
        *,
        profile: SoulProfile,
        limit: int,
        batch_size: int = _DEFAULT_EXPRESSION_BATCH_SIZE,
        max_extra_requests: int = 6,
    ) -> int:
        """Generate popup copy for classified-but-uncopied pool candidates.

        Copy-only: unlike :meth:`precompute_pool_copy` it does NOT spawn
        classify / delight, so the post-classify hook
        (:meth:`_safe_classify_pool_backlog`, lever 2b) can call it the
        moment freshly-classified items become copy-eligible — draining
        their expression copy in the same cycle instead of waiting for the
        next refresh-loop tick — without re-entering classify. The shared
        ``_expression_lock`` serialises it against the regular precompute
        pass so the same items are never double-spent on LLM tokens.
        """
        async with self._expression_lock:
            self._supply_pool_dislikes(profile)
            # Re-read canonical ready inventory *inside* the expression lock.
            # This is what prevents two queued drains from both observing the
            # same deficit and overfilling the high watermark.
            candidates = self._load_pool_candidates_needing_copy(limit=limit)
            if not candidates:
                return 0

            batches = [
                candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)
            ]
            progress = [0] * len(batches)
            failures: dict[int, tuple[Exception, str | None]] = {}
            next_batch_index = 0
            worker_count = min(self._expression_batch_concurrency, len(batches))
            # Reserve the initial wave together. Keep any progress from those
            # requests but stop claiming batches and retries on backpressure.
            stop_requests = asyncio.Event()

            async def _worker() -> None:
                nonlocal next_batch_index
                while next_batch_index < len(batches):
                    if stop_requests.is_set() and next_batch_index >= worker_count:
                        return
                    batch_index = next_batch_index
                    next_batch_index += 1
                    try:
                        batch = batches[batch_index]
                        if batch_index >= worker_count:
                            batch = self._still_pending_copy(batch, limit=len(candidates))
                            if not batch:
                                continue
                        progress[batch_index] = await self._precompute_batch_with_split_retry(
                            batch,
                            profile,
                            max_extra_requests=max_extra_requests,
                            stop_requests=stop_requests,
                            pending_limit=len(candidates),
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        kind = getattr(exc, "kind", None) or classify_llm_failure_kind(exc)
                        failures[batch_index] = exc, kind
                        progress[batch_index] = int(getattr(exc, "completed", 0) or 0)
                        if (
                            kind in _EXPRESSION_TRANSIENT_FAILURES
                            or kind in _EXPRESSION_UNAVAILABLE
                        ):
                            stop_requests.set()
                            return

            await asyncio.gather(*(_worker() for _ in range(worker_count)))
            completed = sum(progress)
            critical: Exception | None = None
            unavailable: Exception | None = None
            transient_kind: str | None = None
            retry_after = 0.0
            # Preserve error precedence by batch order, not completion order.
            for index in sorted(failures):
                result, kind = failures[index]
                if kind in _EXPRESSION_TRANSIENT_FAILURES:
                    transient_kind = str(kind)
                    retry_after = max(
                        retry_after,
                        self._retry_after_seconds(result),
                        float(getattr(result, "retry_after", 0.0) or 0.0),
                    )
                    critical = result
                elif kind in _EXPRESSION_UNAVAILABLE and unavailable is None:
                    unavailable = result
                else:
                    logger.warning("Expression batch failed: %s", result)
            if unavailable is not None:
                unavailable.completed = completed  # type: ignore[attr-defined]
                raise unavailable
            if transient_kind is not None:
                raise ExpressionCopyTransientError(
                    kind=transient_kind,
                    completed=completed,
                    retry_after=retry_after,
                ) from critical
        return completed

    @staticmethod
    def _retry_after_seconds(exc: BaseException) -> float:
        seen: set[int] = set()
        current: BaseException | None = exc
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            value = getattr(current, "retry_after", None)
            if isinstance(value, int | float) and value > 0:
                return float(value)
            current = current.__cause__ or current.__context__
        return 0.0

    async def drain_pending_expression_copy(
        self,
        *,
        profile: SoulProfile,
        limit: int = 60,
        max_extra_requests: int = 6,
    ) -> int:
        """Drain only durable classified rows awaiting expression copy.

        ``max_extra_requests`` controls split retries after a provider returns
        a malformed or partial batch.  The default preserves the daemon/API
        repair behavior; short-lived callers may set it to zero to persist a
        valid subset and leave the remaining rows durable for a later pass.
        """

        return await self._drain_expression_copy(
            profile=profile,
            limit=max(0, min(60, int(limit))),
            batch_size=_DEFAULT_EXPRESSION_BATCH_SIZE,
            max_extra_requests=max(0, int(max_extra_requests)),
        )

    def set_copy_pending_callback(self, callback: Callable[[str], None] | None) -> None:
        """Register the runtime generation's non-blocking copy notifier."""

        self._copy_pending_callback = callback

    def _notify_copy_pending(self, reason: str) -> None:
        """Best-effort signal for the runtime-owned expression coordinator."""

        callback = self._copy_pending_callback
        if callback is None:
            return
        try:
            callback(str(reason))
        except Exception:
            logger.warning("expression-copy notification failed", exc_info=True)

    # ── Source-agnostic content classification ───────────────────────
    #
    # Content from any source (bilibili, xiaohongshu, web, …) must carry
    # the same set of content features (style_key, topic_group,
    # relevance_score) before it enters the diversity/ranking pipeline.
    # Items that lack these features would collapse _select_diversified_batch
    # — all sharing "unknown" style and a single fallback topic token.
    #
    # classify_pool_backlog() is now a legacy/recovery gate: it picks up
    # old rows that are already in content_cache without content features
    # (for example, rows inserted before the discovery_candidates staging
    # table existed), runs them through the same LLM evaluation used for
    # discovery, and writes results back.  Normal source ingest should enter
    # discovery_candidates first and be evaluated before content_cache.

    def _spawn_detached_task(
        self,
        name: str,
        coro: Coroutine[Any, Any, Any],
    ) -> asyncio.Task[Any]:
        """Spawn a detached task, routing through the registry when available.

        v0.3.63+: when ``self.task_registry`` is wired (by
        ``RuntimeContext`` at startup), the task is registered so that
        ``rebuild_from_config``'s ``cancel_all`` can cancel it before
        the new runtime starts. Tests that construct
        ``RecommendationEngine`` directly (no registry) fall back to
        bare ``asyncio.create_task`` for backward compat.
        """
        registry = self.task_registry
        if registry is not None:
            return registry.track(name, coro)
        return asyncio.create_task(coro, name=name)

    async def _safe_classify_pool_backlog(
        self,
        *,
        profile: SoulProfile,
        limit: int = 30,
    ) -> int:
        """Detached-task wrapper for classify_pool_backlog (v0.3.59+).

        ``precompute_pool_copy`` schedules this as ``asyncio.create_task``
        instead of ``await``-ing classify_pool_backlog directly. The
        previous serial coupling let a slow classify (under v_voucher
        backoff or a flood of fresh XHS notes) stall precompute for
        minutes; now precompute reads whatever's classified-ready right
        now while classify catches up in parallel.

        v0.3.124+ (lever 2b): when classify actually labels new items, drain
        their expression copy immediately rather than leaving them for the
        next refresh-loop precompute tick. This closes the "classified but
        not yet serveable" gap (the items still need ``pool_expression`` /
        ``pool_topic_label`` before the pool-availability gate counts them).
        The drain is copy-only so it can't re-enter classify, and the
        shared ``_expression_lock`` serialises it against the in-flight
        precompute pass.
        """
        try:
            classified = await self.classify_pool_backlog(profile=profile, limit=limit)
        except Exception:
            logger.exception("classify_pool_backlog (detached) failed")
            return 0
        if classified > 0:
            if self._copy_pending_callback is not None:
                self._notify_copy_pending(f"classified:{classified}")
            else:
                await self.drain_pending_expression_copy(
                    profile=profile, limit=max(limit, classified)
                )
        return classified

    async def _safe_precompute_delight_scores(
        self,
        *,
        profile: SoulProfile,
        limit: int,
    ) -> int:
        """Detached-task wrapper for precompute_delight_scores (v0.3.62+).

        ``precompute_pool_copy`` schedules this as ``asyncio.create_task``
        instead of awaiting it inline. The previous shared
        ``_precompute_lock`` made delight backfill stall the next
        expression batch whenever the delight queue was large —
        pool items would sit waiting for ``pool_expression`` even
        though expression generation itself was idle. Splitting the
        work into a detached task with its own ``_delight_lock`` keeps
        delight from blocking expression while still preventing two
        precompute fires from re-scoring the same items.
        """
        if self._delight_lock.locked():
            return 0
        async with self._delight_lock:
            try:
                return await self.precompute_delight_scores(profile=profile, limit=limit)
            except Exception:
                logger.exception("precompute_delight_scores (detached) failed")
                return 0

    async def classify_pool_backlog(
        self,
        *,
        profile: SoulProfile,
        limit: int = 30,
        batch_size: int = 30,
    ) -> int:
        """Legacy/recovery path for cached rows lacking style / topic / score.

        Normal source ingest now writes ``discovery_candidates`` and uses the
        shared discovery-candidate pipeline before rows enter ``content_cache``.
        This method remains as a safety net for legacy databases and recovery
        jobs where rows are already cached but still missing ``style_key``,
        ``topic_group``, or ``relevance_score``.

        Returns:
            Number of items classified.
        """
        if self._classify_lock.locked():
            return 0  # Another classify task is already running
        async with self._classify_lock:
            return await self._classify_pool_backlog_locked(
                profile=profile,
                limit=limit,
                batch_size=batch_size,
            )

    def bind_content_evaluator(self, evaluator: ContentDiscoveryEngine) -> None:
        """Route legacy metadata recovery through the selected full evaluator."""
        self._content_evaluator = evaluator

    async def _classify_pool_backlog_locked(
        self,
        *,
        profile: SoulProfile,
        limit: int,
        batch_size: int,
    ) -> int:
        """Inner implementation of classify_pool_backlog, called under lock."""
        rows = self._database.get_pool_candidates_needing_evaluation(
            limit=limit, xhs_self_nickname=self._xhs_self_nickname()
        )
        if not rows:
            return 0

        items = self._rows_to_discovered(rows)
        logger.info(
            "classify_pool_backlog: %d un-classified items (platforms: %s)",
            len(items),
            ", ".join(sorted({item.source_platform or "unknown" for item in items})),
        )

        classified = 0
        for batch_start in range(0, len(items), batch_size):
            batch = items[batch_start : batch_start + batch_size]
            try:
                await self._classify_batch_with_split_retry(batch, profile)
            except Exception:
                logger.exception(
                    "classify_pool_backlog: batch failed (%d items)",
                    len(batch),
                )
                continue

            # Persist results back to the pool.
            persisted: list[DiscoveredContent] = []
            for item in batch:
                if (
                    getattr(self, "_content_evaluator", None) is not None
                    and item.relevance_reason == "evaluation_response_missing"
                ):
                    # Failed Jev calls are not zero labels and cannot overwrite
                    # older pool metadata or count as a completed evaluation.
                    continue
                # Use topic_group as topic_key when the original is empty —
                # diversity tokens fall back to topic_key, so this is critical.
                if not item.topic_key and item.topic_group:
                    item.topic_key = item.topic_group
                try:
                    self._database.cache_content(
                        content_storage_key(
                            item.source_platform,
                            item.content_id or item.bvid,
                            item.content_url,
                        ),
                        **item.to_cache_kwargs(),
                    )
                    classified += 1
                    temporal = evaluate_temporal_eligibility(
                        temporal_class=item.temporal_class,
                        temporal_confidence=item.temporal_confidence,
                        published_at=item.published_at,
                        temporal_validity_mode=item.temporal_validity_mode,
                        temporal_valid_until=item.temporal_valid_until,
                        temporal_scope=item.temporal_scope,
                        temporal_evidence=item.temporal_evidence,
                        temporal_state=item.temporal_state,
                        temporal_next_review_at=item.temporal_next_review_at,
                        temporal_evaluated_at=item.temporal_evaluated_at,
                        temporal_policy_version=item.temporal_policy_version,
                        evidence_complete=item.temporal_evidence_complete,
                    )
                    if temporal.eligible:
                        persisted.append(item)
                except Exception:
                    logger.exception(
                        "classify_pool_backlog: failed to persist %s",
                        item.bvid,
                    )

            # Legacy/recovery rows already live in content_cache, so the
            # normal discovery admission gate cannot reject them. Persist the
            # Agent classification first for auditability, then immediately
            # retire any row that the same shared policy deems expired.
            retire_temporal = getattr(
                self._database,
                "retire_temporally_stale_pool_items",
                None,
            )
            if callable(retire_temporal):
                try:
                    retire_temporal()
                except Exception:
                    logger.warning(
                        "classify_pool_backlog: temporal retirement deferred",
                        exc_info=True,
                    )

            # Pre-warm the MMR embedding cache so the next reshuffle is an
            # L2 hit instead of paying ~150ms × N for serial API calls in
            # serve(). Best-effort — failures fall back to the
            # string-cap-only path at serve time.
            if persisted:
                await self.warm_mmr_embeddings(persisted)

        logger.info(
            "classify_pool_backlog: %d/%d items classified (styles: %s, topics: %s)",
            classified,
            len(items),
            ", ".join(sorted({i.style_key or "unknown" for i in items})),
            ", ".join(sorted({i.topic_group or "unknown" for i in items})),
        )
        return classified

    async def _classify_batch_with_split_retry(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        max_split_depth: int = 3,
        max_extra_requests: int = 6,
    ) -> None:
        """Classify a batch, halving it when reasoning exhausts the budget.

        ``recommendation.evaluate_batch`` is bounded JSON scoring, but a
        reasoning-first instance can still spend the whole ``max_tokens`` on
        invisible thinking and return no final content
        (``finish_reason=length``). That failure is size-dependent — a smaller
        batch needs less output — so retry the batch in halves, bounded by
        depth and an extra-request budget, before letting it fail. Rate
        limits / auth / transport failures propagate unchanged.
        """
        attempts = BatchRetryQueue(
            batch, max_depth=max_split_depth, max_extra_requests=max_extra_requests
        )
        for items, depth in attempts:
            try:
                await self._classify_batch(items, profile)
            except Exception as exc:
                # The caller only persists complete classification batches.
                if not is_reasoning_budget_exhausted(exc) or not attempts.retry_missing(
                    items, request_size=len(items), depth=depth, require_all=True
                ):
                    raise
                logger.warning(
                    "classify_pool_backlog: batch of %d exhausted the reasoning budget; splitting",
                    len(items),
                )

    async def _classify_batch(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
    ) -> None:
        """Run batched LLM evaluation on a group of un-classified items.

        Mutates each item in-place: sets relevance/classification fields,
        including the temporal evaluation used by the shared eligibility gate.
        """
        evaluator = getattr(self, "_content_evaluator", None)
        if evaluator is not None:
            await evaluator.evaluate_cached_content_batch(batch, profile)
            return
        from openbiliclaw.llm.prompts import (
            build_batch_content_evaluation_prompt,
            content_evaluation_clock,
        )

        evaluated_at, _evaluation_bucket = content_evaluation_clock()

        profile_data = _recommendation_profile_summary(profile)
        content_items: list[dict[str, object]] = [
            {
                "bvid": c.bvid,
                "content_id": c.content_id or c.bvid,
                "title": c.title,
                "up_name": c.up_name or c.author_name,
                "description": (c.description or "")[:400],
                "published_at": c.published_at,
                "duration": c.duration,
                "view_count": c.view_count,
                "source_strategy": c.source_strategy,
                "content_type": c.content_type,
                # Text-first items (X tweets/threads) carry their full text
                # here — titles are low-information for those, so the LLM
                # needs body_text to judge relevance. Empty for video sources.
                "body_text": c.body_text,
            }
            for c in batch
        ]
        # Fetch recent negative exemplars so Rule 11 pattern-matching
        # applies equally to non-bilibili pool items (e.g. xiaohongshu).
        negative_examples: list[dict[str, object]] | None = None
        try:
            from openbiliclaw.soul.negative_exemplars import recent_negative_exemplars

            negative_examples = recent_negative_exemplars(self._database) or None
        except Exception:
            logger.debug("classify_batch: negative_exemplars unavailable", exc_info=True)

        # Determine the dominant platform for prompt context
        platform = (batch[0].source_platform or "bilibili") if batch else "bilibili"
        messages = build_batch_content_evaluation_prompt(
            profile_summary=profile_data,
            profile_blocks=self._profile_blocks(profile_data, cache_key="evaluate_batch"),
            content_items=content_items,
            source_context=batch[0].source_strategy if batch else "",
            source_platform=platform,
            negative_examples=negative_examples,
            evaluated_at=evaluated_at,
        )

        complete_structured = self._llm.complete_structured_task
        response = await complete_structured(
            system_instruction=messages[0]["content"],
            user_input=messages[1]["content"],
            max_tokens=16384,
            # v0.3.51+: structured XHS classification — pure score +
            # categorical fields, doesn't need deep reasoning; send low
            # portable effort because some models reject empty reasoning.
            # v0.3.x: 16384 matches discovery evaluate_batch so a
            # reasoning-first instance can finish thinking and still emit the
            # full batch JSON; the caller also splits the batch on
            # reasoning-budget exhaustion (see _classify_batch_with_split_retry).
            reasoning_effort=None,
            caller="recommendation.evaluate_batch",
            **without_core_memory_kwargs(complete_structured),
        )
        raw = str(getattr(response, "content", "")).strip()
        payload = parse_batch_evaluation_payload(raw)
        if payload is None:
            raise ValueError("Expected classification JSON array or compatible wrapper.")

        if len(payload) != len(batch):
            logger.warning(
                "LLM returned %d results for %d items in classification batch",
                len(payload),
                len(batch),
            )

        keyed_results = resolve_content_results(payload, batch)
        if keyed_results is None and len(payload) != len(batch):
            logger.warning(
                "Classification batch result count mismatch without IDs; marking %d items failed",
                len(batch),
            )
            for content in batch:
                content.relevance_score = 0.01
                content.relevance_reason = "classification_failed"
            return

        for i, content in enumerate(batch):
            result = payload[i] if keyed_results is None else keyed_results.get(i)
            if not isinstance(result, dict):
                # Mark as attempted so get_pool_candidates_needing_evaluation
                # won't retry this item forever.  A score of 0.01 signals
                # "classification attempted but no usable result".
                content.relevance_score = 0.01
                content.relevance_reason = "classification_failed"
                continue
            score = parse_evaluation_score(result.get("score"))
            if score is None:
                logger.warning("Discarding invalid classification score for %s", content.bvid)
                content.relevance_score = 0.01
                content.relevance_reason = "classification_failed"
                continue
            reason = validated_text_field(
                result.get("reason", ""), field="reason", content_key=content.bvid
            )
            topic_group = validated_text_field(
                result.get("topic_group", ""), field="topic_group", content_key=content.bvid
            )
            if reason is None or topic_group is None:
                # Keep malformed evaluator output out of persisted diagnostics;
                # delight display copy is gated separately on pool_expression.
                content.relevance_score = 0.01
                content.relevance_reason = "classification_failed"
                continue
            style_key = normalize_style_key(result.get("style_key", ""))

            content.relevance_score = score or 0.01  # never leave at 0.0
            content.relevance_reason = reason
            if topic_group:
                content.topic_group = topic_group
            if style_key in VALID_STYLE_KEYS:
                content.style_key = style_key
            temporal = parse_temporal_evaluation(result)
            temporal = ground_temporal_evaluation(
                temporal,
                content_text="\n".join(
                    value
                    for field_name in ("title", "description", "body_text", "published_label")
                    if isinstance((value := content_items[i].get(field_name)), str) and value
                ),
            )
            temporal = schedule_temporal_evaluation(
                temporal,
                evaluated_at=evaluated_at,
            )
            content.temporal_class = temporal.temporal_class
            content.temporal_confidence = temporal.temporal_confidence
            content.temporal_reason = temporal.temporal_reason
            content.temporal_policy_version = temporal.temporal_policy_version
            content.temporal_validity_mode = temporal.temporal_validity_mode
            content.temporal_valid_until = temporal.temporal_valid_until
            content.temporal_scope = temporal.temporal_scope
            content.temporal_evidence = temporal.temporal_evidence
            content.temporal_state = temporal.temporal_state
            content.temporal_next_review_at = temporal.temporal_next_review_at
            content.temporal_evaluated_at = temporal.temporal_evaluated_at
            content.temporal_evidence_complete = temporal.evidence_complete
            # A neutral fail-open answer cannot supersede stronger temporal
            # evidence already stored on a legacy pool row.
            content.temporal_evaluated = (
                temporal.evidence_complete and temporal.temporal_class != "unknown"
            )

    async def precompute_delight_scores(
        self,
        *,
        profile: SoulProfile,
        limit: int = 50,
    ) -> int:
        """Populate proactive delight fields from Evo relevance output.

        Evo already runs the expensive candidate evaluator and the pool-copy
        path writes user-facing ``pool_expression`` into ``content_cache``.
        Delight starts only after both ``pool_expression`` and
        ``pool_topic_label`` are ready, then reuses ``relevance_score`` and
        atomically snapshots that formal copy. The evaluator's diagnostic
        ``relevance_reason`` is never delight state or display copy.
        """
        from openbiliclaw.recommendation.delight import effective_delight_threshold

        prefs = getattr(profile, "preferences", None)
        self._supply_pool_dislikes(profile)
        exploration_openness = float(getattr(prefs, "exploration_openness", 0.5))
        default_threshold = effective_delight_threshold(exploration_openness)
        dynamic_threshold = getattr(self._database, "dynamic_delight_threshold", None)
        effective_threshold = (
            float(dynamic_threshold(default_threshold=default_threshold))
            if callable(dynamic_threshold)
            else default_threshold
        )
        rows = self._database.get_pool_candidates_needing_delight_score(
            limit=limit,
            min_delight_score_for_reason=effective_threshold,
            min_relevance_score=None,
            xhs_self_nickname=self._xhs_self_nickname(),
        )
        if not rows:
            # Visual-profile rebuild scheduling is driven by feedback freshness,
            # not by whether the delight backlog happens to contain rows.  A
            # feedback event can arrive while all candidates already have
            # delight scores, and P3 still depends on the shared P1 centroids.
            if self._visual_profile_rebuild_active():
                try:
                    self._maybe_rebuild_visual_profile()
                except Exception:
                    logger.debug("visual profile rebuild dispatch failed", exc_info=True)
            return 0

        candidates = self._rows_to_discovered(rows)

        # Resolve once, on the first eligible cover. An empty result is final
        # for this run, including when the provider is temporarily unavailable.
        visual_anchor_vecs: list[list[float]] | None = None

        scored_count = 0
        for candidate in candidates:
            persisted_score = max(0.01, min(1.0, float(candidate.relevance_score or 0.0)))
            reason = self._evo_delight_reason(candidate)
            hook = self._evo_delight_hook(candidate)
            if not reason or not hook:
                # The storage query must never return an uncopied row. Keep an
                # engine-level guard for adapters and read/write races so no
                # delight score is written before formal copy is ready.
                logger.warning(
                    "Delight readiness gate leak: bvid=%s has incomplete formal copy",
                    candidate.bvid,
                )
                continue

            # Keep the existing visual calibration guard; all prepared rows
            # retain formal copy so relative promotions need no model call.
            visual_bonus = 0.0
            if effective_threshold <= persisted_score < 1.0 and (candidate.cover_url or "").strip():
                if visual_anchor_vecs is None:
                    visual_anchor_vecs = (
                        await self._interest_anchor_vectors(profile)
                        if self._cover_embedding_active()
                        else []
                    )
                if visual_anchor_vecs:
                    visual_bonus = await self._visual_cover_bonus(candidate, visual_anchor_vecs)
            final_score = min(1.0, persisted_score + visual_bonus)

            persisted = self._database.update_delight_score(
                candidate.bvid,
                delight_score=final_score,
                delight_reason=reason,
                delight_hook=hook,
            )
            if not persisted:
                logger.info(
                    "Delight admission deferred because formal copy changed: %s",
                    candidate.bvid,
                )
                continue
            scored_count += 1
            logger.info(
                "Delight candidate found from Evo result: %s (score=%.3f, "
                "visual_bonus=%.3f, hook=%s)",
                candidate.bvid,
                final_score,
                visual_bonus,
                hook,
            )

        # P1: opportunistically rebuild the user visual profile in the same
        # background tick. Throttled — only when feedback is newer than the
        # last centroid rebuild — so an idle feedback state doesn't re-embed
        # covers every cycle. Best-effort; never raises into the caller.
        if self._visual_profile_rebuild_active():
            try:
                self._maybe_rebuild_visual_profile()
            except Exception:
                logger.debug("visual profile rebuild dispatch failed", exc_info=True)

        return scored_count

    def _maybe_rebuild_visual_profile(self) -> None:
        """Dispatch a throttled visual-profile rebuild if feedback is fresh.

        Compares the newest ``recommendations.feedback_at`` against the newest
        ``user_visual_clusters.updated_at``; only rebuilds when feedback is
        newer (or no centroids exist yet). Fire-and-forget on the task registry
        when present, else a bare create_task — same pattern as the delight
        detached tasks.
        """
        if self._visual_profile_rebuild_inflight:
            return
        try:
            latest_feedback = self._database.latest_feedback_at()
        except Exception:
            logger.debug("latest_feedback_at query failed", exc_info=True)
            return
        if not latest_feedback:
            return

        current_fingerprint = self._embedding_fingerprint()
        current_dimension = self._embedding_dimension()
        state_reader = getattr(self._database, "get_user_visual_profile_state", None)
        try:
            state = state_reader() if callable(state_reader) else {}
        except Exception:
            logger.warning("visual profile state lookup failed", exc_info=True)
            state = {}
        latest_rebuild = str(state.get("updated_at") or "")
        last_feedback = str(state.get("feedback_at") or "")
        stored_dimension = max(0, int(state.get("embedding_dimension") or 0))
        stale_namespace = bool(
            current_fingerprint
            and (
                str(state.get("embedding_fingerprint") or "") != current_fingerprint
                or (
                    current_dimension > 0
                    and stored_dimension > 0
                    and stored_dimension != current_dimension
                )
            )
        )
        if not stale_namespace and last_feedback and latest_feedback <= last_feedback:
            return
        if not stale_namespace and not last_feedback:
            try:
                existing = self._database.get_user_visual_clusters()
            except Exception:
                logger.debug("get_user_visual_clusters query failed", exc_info=True)
                return
            latest_rebuild = max(
                (str(r.get("updated_at") or "") for r in existing),
                default=latest_rebuild,
            )
            if latest_rebuild and latest_feedback <= latest_rebuild:
                return

        async def _run() -> None:
            try:
                await self.rebuild_visual_profile()
            except Exception:
                logger.warning("rebuild_visual_profile failed", exc_info=True)
            finally:
                self._visual_profile_rebuild_inflight = False

        self._visual_profile_rebuild_inflight = True
        # BackgroundTaskRegistry's method is ``track`` (runtime/task_registry.py),
        # not ``create_task``. Probing for the wrong name silently fell through
        # to a bare create_task, leaving the rebuild untracked and surviving
        # hot reload — the registry exists precisely so RuntimeContext can
        # cancel detached work before swapping runtimes.
        registry = self.task_registry
        if registry is not None and hasattr(registry, "track"):
            coro = _run()
            try:
                task = registry.track("rebuild_visual_profile_detached", coro)
                if isinstance(task, asyncio.Task):
                    task.add_done_callback(
                        lambda _task: setattr(self, "_visual_profile_rebuild_inflight", False)
                    )
                else:
                    # Small test doubles may close the coroutine without
                    # running it; don't leave the coalescing flag stuck.
                    self._visual_profile_rebuild_inflight = False
                return
            except Exception:
                coro.close()
                logger.debug("task_registry dispatch failed; falling back", exc_info=True)
        loop = asyncio.get_event_loop()
        task = loop.create_task(_run())
        task.add_done_callback(
            lambda _task: setattr(self, "_visual_profile_rebuild_inflight", False)
        )

    async def _interest_anchor_vectors(
        self,
        profile: SoulProfile,
        *,
        page_anchors: dict[str, list[float]] | None = None,
    ) -> list[list[float]]:
        """Reuse successful text vectors across ranking signals on one page.

        Cover and danmaku bonuses use the same text anchors. Keep image
        capability checks with the caller, since danmaku can be text-only.
        """
        embedding = self._embedding_service
        if embedding is None:
            return []
        interests = ranked_content_interests(profile, exclude_disliked=True)[
            :_VISUAL_COVER_MAX_ANCHORS
        ]
        names = dict.fromkeys(name for tag in interests if (name := (tag.name or "").strip()))
        lookup = getattr(embedding, "lookup_cached", None)
        vectors: list[list[float]] = []
        for name in names:
            vector = page_anchors.get(name) if page_anchors is not None else None
            if vector is None:
                try:
                    vector = lookup(name) if callable(lookup) else None
                    if not vector:
                        vector = await embedding.embed(name)
                    if not vector or not _usable_ranking_vector(vector):
                        continue
                except Exception:
                    logger.debug("Interest anchor lookup failed", exc_info=True)
                    continue
                if page_anchors is not None:
                    page_anchors[name] = vector
            vectors.append(vector)
        return vectors

    async def _visual_cover_bonus(
        self,
        candidate: DiscoveredContent,
        anchor_vecs: list[list[float]],
        *,
        allow_fetch: bool = True,
    ) -> float:
        """Bounded additive visual bonus from cover↔interest alignment.

        Reuses the discovery-warmed image vector (URL-keyed) so it's a cache
        lookup. ``allow_fetch=True`` (delight background path) may pay one cold
        fetch+embed on a miss; ``allow_fetch=False`` (the latency-sensitive
        ``serve()`` hot path) must stay lookup-only and contributes 0 on a miss
        — the warmer fills the cache for the next batch. Returns 0.0 whenever
        anything is missing/inactive — never raises, never negative. See the
        ``_VISUAL_COVER_*`` calibration note for why this stays small.
        """
        if not anchor_vecs:
            return 0.0
        embedding = self._embedding_service
        if embedding is None:
            return 0.0
        embed_image = getattr(embedding, "embed_image", None)
        if not callable(embed_image):
            return 0.0
        cover_url = str(getattr(candidate, "cover_url", "") or "").strip()
        if not cover_url:
            return 0.0

        from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url

        cache_key = image_embedding_cache_key_for_url(cover_url)
        cover_vec: list[float] = []
        lookup = getattr(embedding, "lookup_cached_image", None)
        if callable(lookup):
            cached = _cached_ranking_vector(lookup, cache_key)
            if cached is None:
                return 0.0
            cover_vec = cached
        if not cover_vec and allow_fetch:
            # Cold miss (warmer hasn't run / cache evicted): fetch + embed once.
            # Only the background path allows this — never on the serve() hot path.
            try:
                from openbiliclaw.discovery.multimodal import (
                    prepare_cover_bytes_for_embedding,
                )

                prepared = await prepare_cover_bytes_for_embedding(
                    cover_url, max_px=384, quality=72, timeout_seconds=6
                )
                if prepared is None:
                    return 0.0
                image_bytes, mime_type = prepared
                cover_vec = await embed_image(image_bytes, mime_type=mime_type, cache_key=cache_key)
                if not _usable_ranking_vector(cover_vec):
                    return 0.0
            except Exception:
                logger.debug("visual cover embed failed for %s", candidate.bvid, exc_info=True)
                return 0.0
        if not cover_vec:
            return 0.0

        return self._cover_bonus_from_vec(cover_vec, anchor_vecs)

    @staticmethod
    def _cover_bonus_from_vec(
        cover_vec: list[float],
        anchor_vecs: list[list[float]],
    ) -> float:
        """Map cover↔anchor cross-modal cosine to the bounded additive bonus."""
        if not cover_vec or not anchor_vecs:
            return 0.0
        from openbiliclaw.llm.embedding import cosine_similarity

        max_sim = 0.0
        for anchor_vec in anchor_vecs:
            max_sim = max(max_sim, cosine_similarity(cover_vec, anchor_vec))
        span = _VISUAL_COVER_SIM_CEIL - _VISUAL_COVER_SIM_FLOOR
        if span <= 0:
            return 0.0
        norm = max(0.0, min(1.0, (max_sim - _VISUAL_COVER_SIM_FLOOR) / span))
        return _VISUAL_COVER_BONUS_MAX * norm

    async def _visual_bonus_map(
        self,
        candidates: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        page_anchors: dict[str, list[float]] | None = None,
    ) -> dict[str, float]:
        """Per-candidate cover-visual bonus for the serve() ranking (lookup-only).

        Returns ``{}`` — a no-op that leaves the ranking byte-identical — when
        multimodal embedding is inactive, the profile has no interest anchors,
        or too few cover-bearing candidates are warmed yet (fairness guard, see
        ``_VISUAL_COVER_MIN_COVERAGE``). Never fetches a cover on this hot path:
        a warm miss contributes no bonus and the pool-cover prewarm backfills it.
        """
        if not candidates or not self._cover_embedding_active():
            return {}
        embedding = self._embedding_service
        lookup = getattr(embedding, "lookup_cached_image", None)
        if not callable(lookup):
            return {}

        from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url

        with_cover = 0
        by_dimension: dict[int, list[tuple[str, list[float]]]] = defaultdict(list)
        for candidate in candidates:
            bvid = str(getattr(candidate, "bvid", "") or "")
            cover_url = str(getattr(candidate, "cover_url", "") or "").strip()
            if not bvid or not cover_url:
                continue
            with_cover += 1
            cover_vec = _cached_ranking_vector(lookup, image_embedding_cache_key_for_url(cover_url))
            if not cover_vec:
                continue
            by_dimension[len(cover_vec)].append((candidate.scoring_key, cover_vec))
        # After a provider switch incompatible dimensions cannot jointly
        # meet the coverage guard. At most one group can cover 60% of cards.
        warmed = max(by_dimension.values(), key=len, default=[])
        # Fairness guard: withhold the bonus for the whole batch until enough
        # cover-bearing candidates are warmed, so a half-backfilled pool doesn't
        # tilt the ranking toward freshly-discovered items over older ones.
        if with_cover == 0 or len(warmed) / with_cover < _VISUAL_COVER_MIN_COVERAGE:
            return {}
        # A cold interest lookup can call a provider. Only resolve anchors
        # once the candidate vectors can actually affect this page.
        anchor_vecs = await self._interest_anchor_vectors(profile, page_anchors=page_anchors)
        if not anchor_vecs:
            return {}
        return {
            key: bonus
            for key, cover_vec in warmed
            if (bonus := self._cover_bonus_from_vec(cover_vec, anchor_vecs)) > 0.0
        }

    def _cover_embedding_active(self) -> bool:
        active = getattr(self._embedding_service, "image_embedding_active", None)
        return bool(callable(active) and active())

    def _visual_profile_active(self) -> bool:
        """True only when the flag is on AND image embedding is active."""
        return self._visual_profile_enabled and self._cover_embedding_active()

    def _visual_profile_rebuild_active(self) -> bool:
        """Whether P1 or P3 needs the shared visual centroid dependency."""
        return (
            self._visual_profile_enabled or self._keyframe_enabled
        ) and self._cover_embedding_active()

    def _embedding_fingerprint(self) -> str:
        """Read the provider/model namespace when the service exposes it."""
        embedding = self._embedding_service
        value = getattr(embedding, "embedding_fingerprint", "")
        if callable(value):
            try:
                value = value()
            except Exception:
                logger.warning("embedding fingerprint lookup failed", exc_info=True)
                return ""
        return str(value or "").strip()

    def _embedding_dimension(self) -> int:
        """Read the observed vector dimension, if the service exposes it."""
        value = getattr(self._embedding_service, "embedding_dimension", 0)
        if callable(value):
            try:
                value = value()
            except Exception:
                return 0
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    def _keyframe_sampling_signature(self) -> str:
        from openbiliclaw.discovery.keyframes import keyframe_sampling_signature

        return keyframe_sampling_signature(self._keyframe_max_frames)

    def _load_visual_profile_cache(self) -> list[dict[str, Any]]:
        """Lazily load centroids from the DB into ``_visual_profile_cache``.

        Returns the cached list (possibly empty). Idempotent — once loaded, the
        hot path reads memory only. ``rebuild_visual_profile`` refreshes it.

        On a transient DB error (e.g. "database is locked") the cache is left
        ``None`` so the NEXT call retries the load — previously it was set to
        ``[]``, and since the guard is ``is None`` (``[] is not None``) a single
        first-load error silently disabled P1 AND P3 (which shares this cache)
        for the whole process lifetime, recoverable only by new feedback
        triggering a rebuild. Logged at WARNING so the silent disable is
        observable (pitfall rule 7: diagnosable beats "appears to work").
        """
        if self._visual_profile_cache is None:
            try:
                reader = self._database.get_user_visual_clusters
                fingerprint = self._embedding_fingerprint()
                dimension = self._embedding_dimension()
                if fingerprint:
                    try:
                        self._visual_profile_cache = reader(
                            embedding_fingerprint=fingerprint,
                            embedding_dimension=dimension if dimension > 0 else None,
                        )
                    except TypeError:
                        # Keep older database adapters/test doubles usable while
                        # the provenance-aware reader rolls out.
                        self._visual_profile_cache = reader()
                else:
                    self._visual_profile_cache = reader()
            except Exception:
                logger.warning("visual profile load failed; will retry next call", exc_info=True)
                # Leave None — do NOT cache [] (would permanently disable P1/P3).
        return self._visual_profile_cache or []

    async def rebuild_visual_profile(self) -> int:
        """Serialize visual-profile rebuilds and return stored centroid count."""
        async with self._visual_profile_rebuild_lock:
            return await self._rebuild_visual_profile_impl()

    async def _rebuild_visual_profile_impl(self) -> int:
        """Rebuild liked/disliked cover centroids from recommendation feedback.

        Queries feedback rows (like/dislike/save) → embeds each cover (URL-keyed
        L2 hit when discovery already warmed it; cold-fetch+embed otherwise) →
        greedy agglomerative clustering into mean centroids → atomically
        replaces ``user_visual_clusters`` → refreshes the in-memory cache.

        Best-effort: never raises. Returns the number of centroids stored.
        Skipped (returns 0) when the feature is off, image embedding is
        inactive, or there is no feedback yet. Throttled by the caller
        (only fires when feedback is newer than the last rebuild).
        """
        if not self._visual_profile_rebuild_active():
            return 0
        embedding = self._embedding_service
        embed_image = getattr(embedding, "embed_image", None)
        if not callable(embed_image):
            return 0

        embedding_fingerprint = self._embedding_fingerprint()
        embedding_dimension = self._embedding_dimension()

        from openbiliclaw.discovery.multimodal import prepare_cover_bytes_for_embedding
        from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url
        from openbiliclaw.recommendation.visual_profile import (
            build_centroids,
            cross_clean_labels,
        )

        # feedback rows: {bvid, cover_url, feedback_type, ...}. Use the
        # dedicated feedback-cover query, NOT get_recommendations — that one
        # applies the pool admission predicate (confidence >= min_score) and
        # silently dropped low-confidence feedback rows, so a rebuild saw
        # only a fraction of the feedback and built too few centroids.
        latest_feedback_reader = getattr(self._database, "latest_feedback_at", None)
        snapshot_feedback_at = (
            str(latest_feedback_reader() or "") if callable(latest_feedback_reader) else ""
        )
        fetch_covers = getattr(self._database, "get_feedback_covers", None)
        rows = (
            fetch_covers(limit=500)
            if callable(fetch_covers)
            else self._database.get_recommendations(limit=500, exclude_processed=False)
        )
        pos_urls: list[str] = []
        neg_urls: list[str] = []
        for row in rows:
            ftype = str(row.get("feedback_type", "") or "").strip()
            cover_url = str(row.get("cover_url", "") or "").strip()
            if not cover_url:
                continue
            if ftype == "dislike":
                neg_urls.append(cover_url)
            elif ftype in ("like", "save"):
                pos_urls.append(cover_url)

        async def _vecs_for(urls: list[str]) -> tuple[list[list[float]], int]:
            lookup = getattr(embedding, "lookup_cached_image", None)
            out: list[list[float]] = []
            failures = 0
            for url in urls:
                key = image_embedding_cache_key_for_url(url)
                vec: list[float] = []
                if callable(lookup):
                    vec = lookup(key) or []
                if not vec:
                    try:
                        prepared = await prepare_cover_bytes_for_embedding(
                            url, max_px=384, quality=72, timeout_seconds=6
                        )
                    except Exception as exc:
                        failures += 1
                        logger.warning(
                            "visual profile cover prepare failed: %s (%s)",
                            url[:80],
                            type(exc).__name__,
                            exc_info=True,
                        )
                        continue
                    if prepared is None:
                        failures += 1
                        logger.warning("visual profile cover fetch returned no bytes: %s", url[:80])
                        continue
                    image_bytes, mime_type = prepared
                    try:
                        vec = await embed_image(image_bytes, mime_type=mime_type, cache_key=key)
                    except Exception as exc:
                        failures += 1
                        logger.warning(
                            "visual profile embed_image failed: %s (%s)",
                            url[:80],
                            type(exc).__name__,
                            exc_info=True,
                        )
                        continue
                if vec:
                    out.append(vec)
                else:
                    failures += 1
                    logger.warning("visual profile embedding returned empty vector: %s", url[:80])
            return out, failures

        pos_vecs, pos_failures = await _vecs_for(pos_urls)
        neg_vecs, neg_failures = await _vecs_for(neg_urls)
        all_vecs = pos_vecs + neg_vecs
        if all_vecs:
            observed_dimensions = Counter(len(vec) for vec in all_vecs if vec)
            target_dimension = embedding_dimension or observed_dimensions.most_common(1)[0][0]
            if embedding_dimension and any(
                len(vec) != embedding_dimension for vec in all_vecs if vec
            ):
                target_dimension = embedding_dimension
            pos_before = len(pos_vecs)
            neg_before = len(neg_vecs)
            pos_vecs = [vec for vec in pos_vecs if len(vec) == target_dimension]
            neg_vecs = [vec for vec in neg_vecs if len(vec) == target_dimension]
            dimension_failures = (pos_before - len(pos_vecs)) + (neg_before - len(neg_vecs))
            if dimension_failures:
                logger.warning(
                    "visual profile skipped %d vector(s) with dimension != %d",
                    dimension_failures,
                    target_dimension,
                )
                pos_failures += dimension_failures
                neg_failures += 0
            embedding_dimension = target_dimension
        # Cross-clean label noise BEFORE clustering: drop liked/disliked covers
        # that sit in the enemy's territory (misclicks / love-hate contradictions).
        # Done before clustering so noise can't pollute a centroid first. The
        # dropped covers are NOT flipped to the opposite polarity — just removed
        # from centroid construction (kept raw in the feedback table for later
        # hard-negative use). Conservative drop_margin: on small feedback sets a
        # single drop shifts the centroid a lot, so only clear cases are pruned.
        # Only cross-clean when both polarities meet the cold-start floor;
        # cleaning against a tiny/empty opposite set can prune valid samples.
        if (
            len(pos_vecs) >= _VISUAL_PROFILE_MIN_FEEDBACK
            and len(neg_vecs) >= _VISUAL_PROFILE_MIN_FEEDBACK
        ):
            cleaned = cross_clean_labels(pos_vecs, neg_vecs, k=3, drop_margin=0.08)
            if cleaned.dropped_pos or cleaned.dropped_neg:
                logger.info(
                    "Visual profile cross-clean dropped %d pos / %d neg covers (label noise "
                    "in enemy territory); clustering %d pos / %d neg",
                    len(cleaned.dropped_pos),
                    len(cleaned.dropped_neg),
                    len(cleaned.kept_pos),
                    len(cleaned.kept_neg),
                )
            kept_pos = cleaned.kept_pos
            kept_neg = cleaned.kept_neg
        else:
            kept_pos = pos_vecs
            kept_neg = neg_vecs
        pos_clusters = (
            build_centroids(kept_pos) if len(pos_vecs) >= _VISUAL_PROFILE_MIN_FEEDBACK else []
        )
        neg_clusters = (
            build_centroids(kept_neg) if len(neg_vecs) >= _VISUAL_PROFILE_MIN_FEEDBACK else []
        )
        # Partial cold-start: one polarity cleared the floor, the other didn't.
        # The built side still scores (pure-pos / pure-neg cold start via the
        # margin design); the sub-floor side abstains. Logged separately from the
        # both-below case, which the guard below handles.
        if pos_clusters and not neg_clusters and neg_urls:
            logger.info(
                "Visual profile partial cold-start: pos built (%d clusters), neg below "
                "the %d-cover floor (%d covers); neg abstains",
                len(pos_clusters),
                _VISUAL_PROFILE_MIN_FEEDBACK,
                len(neg_vecs),
            )
        elif neg_clusters and not pos_clusters and pos_urls:
            logger.info(
                "Visual profile partial cold-start: neg built (%d clusters), pos below "
                "the %d-cover floor (%d covers); pos abstains",
                len(neg_clusters),
                _VISUAL_PROFILE_MIN_FEEDBACK,
                len(pos_vecs),
            )

        stored: list[dict[str, Any]] = []
        for c in pos_clusters:
            stored.append(
                {"polarity": "pos", "centroid": list(c.centroid), "member_count": c.member_count}
            )
        for c in neg_clusters:
            stored.append(
                {"polarity": "neg", "centroid": list(c.centroid), "member_count": c.member_count}
            )

        # Guard against wiping a previously-valid profile on a transient
        # failure: if there IS feedback (pos_urls or neg_urls non-empty) but
        # this rebuild produced zero clusters, do NOT call
        # replace_user_visual_clusters([]) — that DELETEs the whole table and
        # destroys existing centroids, causing the profile to
        # appear/disappear/reappear. Only wipe when there is genuinely no
        # feedback at all. The in-memory cache is left untouched too, so the
        # hot path keeps using the last good centroids until a rebuild
        # succeeds (pitfall rule 2: never persist failed/empty results).
        has_feedback = bool(pos_urls or neg_urls)
        total_failures = pos_failures + neg_failures
        valid_vec_count = len(pos_vecs) + len(neg_vecs)
        if has_feedback and total_failures:
            if valid_vec_count == 0 or (
                not stored and len(pos_urls) + len(neg_urls) >= _VISUAL_PROFILE_MIN_FEEDBACK
            ):
                logger.warning(
                    "Visual profile rebuild had %d cover/embed failure(s) with no usable "
                    "centroids; preserving existing %d centroids for retry",
                    total_failures,
                    len(self._visual_profile_cache or []),
                )
                return 0
            logger.warning(
                "Visual profile rebuild skipped %d failed/mismatched cover(s) and continued "
                "with %d usable vector(s)",
                total_failures,
                valid_vec_count,
            )
        if not stored and has_feedback:
            # Distinguish cold-start (expected: below the feedback floor) from a
            # genuine transient failure (enough data, but embeds failed / every
            # cover was a dissimilar singleton). Cold-start is info, not warning.
            both_cold = (
                len(pos_vecs) < _VISUAL_PROFILE_MIN_FEEDBACK
                and len(neg_vecs) < _VISUAL_PROFILE_MIN_FEEDBACK
            )
            if both_cold:
                logger.info(
                    "Visual profile cold-start: %d pos / %d neg covers below the %d-cover "
                    "floor; no centroids built (preserving any existing %d)",
                    len(pos_vecs),
                    len(neg_vecs),
                    _VISUAL_PROFILE_MIN_FEEDBACK,
                    len(self._visual_profile_cache or []),
                )
            else:
                logger.warning(
                    "Visual profile rebuild produced 0 centroids from %d pos / %d neg "
                    "feedback covers (transient embed failure or all singletons); "
                    "preserving existing %d centroids",
                    len(pos_urls),
                    len(neg_urls),
                    len(self._visual_profile_cache or []),
                )
            record_state = getattr(self._database, "record_user_visual_profile_rebuild", None)
            if callable(record_state):
                record_state(
                    embedding_fingerprint=embedding_fingerprint,
                    embedding_dimension=embedding_dimension,
                    feedback_at=snapshot_feedback_at,
                    status="cold_start",
                )
            return 0

        try:
            replace = self._database.replace_user_visual_clusters
            try:
                replace(
                    stored,
                    embedding_fingerprint=embedding_fingerprint,
                    embedding_dimension=embedding_dimension,
                )
            except TypeError:
                replace(stored)
            self._visual_profile_cache = None
            self._load_visual_profile_cache()
            record_state = getattr(self._database, "record_user_visual_profile_rebuild", None)
            if callable(record_state):
                record_state(
                    embedding_fingerprint=embedding_fingerprint,
                    embedding_dimension=embedding_dimension,
                    feedback_at=snapshot_feedback_at,
                    status="success",
                )
        except Exception:
            logger.warning("visual profile persist failed; will retry", exc_info=True)
            return 0
        logger.info(
            "Visual profile rebuilt: %d pos / %d neg centroids (from %d/%d feedback covers)",
            len(pos_clusters),
            len(neg_clusters),
            len(pos_vecs),
            len(neg_vecs),
        )
        return len(stored)

    @staticmethod
    def _visual_profile_bonus_from_vec(
        cover_vec: list[float],
        pos_centroids: list[list[float]],
        neg_centroids: list[list[float]],
        contested: set[tuple[int, int]],
    ) -> float:
        """Margin-score a cover against the pos/neg centroids (signed).

        Same-modal image↔image cosine. The cover modality cannot distinguish
        like/dislike everywhere (the user's liked/disliked covers are visually
        interleaved — see ``_VISUAL_PROFILE_*`` calibration), so this abstains
        where the cover has no say and acts only where it clearly separates:

        - Find the best pos centroid (i) and best neg centroid (j).
        - If (i, j) is a CONTESTED pair (cosine >= _VISUAL_PROFILE_CONTESTED),
          the candidate sits in a love-hate region: the centroids overlap, so
          the bar to trust the cover is HIGHER. Require |net| >=
          _VISUAL_PROFILE_CONTESTED_MARGIN (2x the normal margin) to act; the
          ambiguous middle grays out. A candidate with a CLEAR net still speaks
          — the contested region is skeptical, not mute (graying a clear win
          just because the centroids overlap threw away ~40% of P3's signal).
        - Else the normal margin applies: s_pos - s_neg >= margin → boost,
          s_neg - s_pos >= margin → suppress (negative).
        - Else (|net| < the applicable margin) → gray.

        Returns a SIGNED float in [-_SUPPRESS_MAX, +_BOOST_MAX]. The neg
        centroids are used here (unlike the prior pure-pos design) because the
        contested + margin geometry is what makes them safe: a neg match only
        suppresses when it clearly wins past the (possibly raised) margin.
        """
        if not cover_vec:
            return 0.0
        if not pos_centroids and not neg_centroids:
            return 0.0
        from openbiliclaw.llm.embedding import cosine_similarity

        def _best_idx(centroids: list[list[float]]) -> tuple[int, float]:
            best_i, best_s = -1, 0.0
            for idx, c in enumerate(centroids):
                sim = cosine_similarity(cover_vec, c)
                if sim > best_s:
                    best_s, best_i = sim, idx
            return best_i, best_s

        i, s_pos = _best_idx(pos_centroids) if pos_centroids else (-1, 0.0)
        j, s_neg = _best_idx(neg_centroids) if neg_centroids else (-1, 0.0)

        # Contested region: best pos/neg centroids are a love-hate pair. Raise
        # the margin (don't mute) — a candidate with a clear net still speaks.
        contested_region = i >= 0 and j >= 0 and (i, j) in contested
        margin = _VISUAL_PROFILE_CONTESTED_MARGIN if contested_region else _VISUAL_PROFILE_MARGIN

        net = s_pos - s_neg
        if net >= margin:
            # Boost: map [margin, net_p95] -> [0, BOOST_MAX].
            span = _VISUAL_PROFILE_NET_P95 - margin
            if span <= 0:
                return _VISUAL_PROFILE_BOOST_MAX
            return _VISUAL_PROFILE_BOOST_MAX * min(1.0, (net - margin) / span)
        if -net >= margin:
            # Suppress: map [margin, -net_p5] -> [0, -SUPPRESS_MAX].
            span = (-_VISUAL_PROFILE_NET_P5) - margin
            if span <= 0:
                return -_VISUAL_PROFILE_SUPPRESS_MAX
            return -_VISUAL_PROFILE_SUPPRESS_MAX * min(1.0, (-net - margin) / span)
        return 0.0

    def _visual_centroids_by_dimension(self) -> dict[int, list[dict[str, Any]]]:
        """Group only usable centroids before comparing covers or video frames."""
        # A legacy centroid may lack dimension metadata. Its actual length
        # still determines which covers it can score.
        compatible: dict[int, list[dict[str, Any]]] = defaultdict(list)
        # Freeze the observed dimension before reading any candidate vectors.
        current_dimension = self._embedding_dimension()
        for row in self._load_visual_profile_cache():
            centroid = row.get("centroid")
            if row.get("polarity") not in ("pos", "neg") or not isinstance(centroid, list):
                continue
            if current_dimension and len(centroid) != current_dimension:
                continue
            if int(row.get("embedding_dimension") or len(centroid)) != len(centroid):
                continue
            if _usable_ranking_vector(centroid):
                compatible[len(centroid)].append(row)
        return compatible

    @staticmethod
    def _visual_comparison(rows: list[dict[str, Any]], *, threshold: float) -> _VisualComparison:
        """Prepare one dimension without rechecking contested pairs for every card."""
        from openbiliclaw.recommendation.visual_profile import (
            VisualCluster,
            contested_pairs,
        )

        positive = [r for r in rows if r["polarity"] == "pos"]
        negative = [r for r in rows if r["polarity"] == "neg"]

        def clusters(group: list[dict[str, Any]]) -> list[VisualCluster]:
            return [
                VisualCluster(tuple(row["centroid"]), int(row.get("member_count", 1)))
                for row in group
            ]

        return (
            [row["centroid"] for row in positive],
            [row["centroid"] for row in negative],
            contested_pairs(clusters(positive), clusters(negative), threshold=threshold),
        )

    async def _visual_profile_bonus_map(
        self,
        candidates: list[DiscoveredContent],
    ) -> dict[str, float]:
        """Per-candidate visual-profile bonus for serve() (lookup-only, parallel).

        Returns ``{}`` — a no-op that leaves the ranking byte-identical — when
        the feature is off, image embedding is inactive, no centroids are
        loaded yet, or the fairness coverage guard trips. Never fetches a cover
        on this hot path: a warm miss contributes no bonus and the background
        rebuild + pool-cover prewarm backfill it.
        """
        if not self._visual_profile_active():
            return {}
        embedding = self._embedding_service
        lookup = getattr(embedding, "lookup_cached_image", None)
        if not callable(lookup):
            return {}

        from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url

        compatible = self._visual_centroids_by_dimension()
        if not compatible:
            return {}

        with_cover = 0
        by_dimension: dict[int, list[tuple[str, list[float]]]] = defaultdict(list)
        for candidate in candidates:
            bvid = str(getattr(candidate, "bvid", "") or "")
            cover_url = str(getattr(candidate, "cover_url", "") or "").strip()
            if not bvid or not cover_url:
                continue
            with_cover += 1
            cover_vec = _cached_ranking_vector(lookup, image_embedding_cache_key_for_url(cover_url))
            if cover_vec and len(cover_vec) in compatible:
                by_dimension[len(cover_vec)].append((candidate.scoring_key, cover_vec))
        warmed = sum(len(group) for group in by_dimension.values())
        if with_cover == 0 or warmed / with_cover < _VISUAL_COVER_MIN_COVERAGE:
            return {}

        bonuses: dict[str, float] = {}
        for dimension, covers in by_dimension.items():
            pos_centroids, neg_centroids, contested = self._visual_comparison(
                compatible[dimension], threshold=_VISUAL_PROFILE_CONTESTED
            )
            for key, cover_vec in covers:
                bonus = self._visual_profile_bonus_from_vec(
                    cover_vec, pos_centroids, neg_centroids, contested
                )
                if abs(bonus) > 0.0:  # Keep both boosts and suppressions.
                    bonuses[key] = bonus
        return bonuses

    def _keyframe_active(self) -> bool:
        """True only when the flag is on AND image embedding is active."""
        return self._keyframe_enabled and self._cover_embedding_active()

    @staticmethod
    def _normalize_bonus_per_platform(
        candidates: list[DiscoveredContent],
        combined_bonus: dict[str, float],
    ) -> dict[str, float]:
        """Align structurally shorter platforms around the observed global range.

        Without this, platforms missing a signal (bangumi/xhs have no danmaku
        or keyframes) are structurally shorter on combined_bonus than Bilibili
        and get squeezed out of the top purely on height — observed when P2
        opened: bangumi dropped from 3 to 1 in the top-25, not because its
        candidates were worse but because Bilibili rows gained a +0.05 channel
        they could never match.

        Per-platform normalization fixes the height while treating zero as a
        semantic anchor: positive values are scaled by that platform's own
        positive maximum toward the *observed global* positive maximum, and
        negative values by their observed global negative magnitude. A single
        platform is left at its original scale. Missing and zero signals remain
        exactly zero; a weak positive can never become a negative penalty merely
        because another row is negative. The global targets are capped by the
        combined-bonus ceiling, rather than inventing a fixed-height signal.

        SIGNED because the visual signals (P1/P3) now use margin scoring that
        can suppress (negative) as well as boost. Zero is fixed at zero for
        cross-platform fairness.

        A platform group with no positive or no negative values still scales the
        available side independently. An all-zero group stays zero. Empty
        input returns empty, so the all-signals-off / no-centroids case stays
        byte-identical.
        """
        if not combined_bonus:
            return combined_bonus
        # scoring_key -> platform, defaulting bilibili (the historical
        # single-platform behavior) so a missing/blank platform never forms
        # its own singleton group and change the ranking for pre-existing rows.
        platform_of: dict[str, str] = {}
        for cand in candidates:
            scoring_key = cand.scoring_key
            if not scoring_key:
                continue
            platform = str(getattr(cand, "source_platform", "") or "").strip() or "bilibili"
            platform_of[scoring_key] = platform

        # Group every current candidate, including missing bonus entries (which
        # are semantic zeroes), so a platform with only one signal still gets a
        # fair positive/negative scale without inventing a value for the
        # missing rows. Unknown keys remain supported for legacy callers.
        groups: dict[str, list[tuple[str, float]]] = {}
        seen: set[str] = set()
        for scoring_key, platform in platform_of.items():
            seen.add(scoring_key)
            groups.setdefault(platform, []).append(
                (scoring_key, float(combined_bonus.get(scoring_key, 0.0)))
            )
        for scoring_key, bonus in combined_bonus.items():
            if scoring_key not in seen:
                groups.setdefault("bilibili", []).append((scoring_key, float(bonus)))

        if not groups:
            return combined_bonus

        cap = _COMBINED_BONUS_CAP
        normalized = {scoring_key: 0.0 for scoring_key in platform_of}
        normalized.update({scoring_key: 0.0 for scoring_key in combined_bonus})
        # A one-platform batch must preserve absolute semantics. With several
        # platforms, only the structurally shorter groups are stretched toward
        # the strongest currently observed group; no signal is inflated to the
        # cap merely because it is the local maximum.
        multi_platform = len(groups) > 1
        global_positive_max = min(
            cap,
            max(
                (value for items in groups.values() for _, value in items if value > 0.0),
                default=0.0,
            ),
        )
        global_negative_magnitude = min(
            cap,
            max(
                (-value for items in groups.values() for _, value in items if value < 0.0),
                default=0.0,
            ),
        )
        # Damping floor + stretch cap prevent a singleton tiny positive/negative
        # noise value (e.g. +0.001) on a secondary platform from being amplified
        # 200x up to global_positive_max while preserving fair alignment for
        # genuine multi-platform signal gaps.
        min_scale_floor = 0.02
        max_platform_stretch = 3.0
        for items in groups.values():
            positive_max = max((value for _, value in items if value > 0.0), default=0.0)
            negative_magnitude = max((-value for _, value in items if value < 0.0), default=0.0)
            for scoring_key, bonus in items:
                if bonus > 0.0 and positive_max > 0.0:
                    if multi_platform:
                        scale = min(
                            global_positive_max / max(positive_max, min_scale_floor),
                            max_platform_stretch,
                        )
                        normalized[scoring_key] = min(cap, bonus * scale)
                    else:
                        target = min(cap, positive_max)
                        normalized[scoring_key] = min(cap, target * bonus / positive_max)
                elif bonus < 0.0 and negative_magnitude > 0.0:
                    if multi_platform:
                        scale = min(
                            global_negative_magnitude / max(negative_magnitude, min_scale_floor),
                            max_platform_stretch,
                        )
                        normalized[scoring_key] = -min(cap, (-bonus) * scale)
                    else:
                        target = min(cap, negative_magnitude)
                        normalized[scoring_key] = -min(cap, target * (-bonus) / negative_magnitude)
                else:
                    normalized[scoring_key] = 0.0
        return normalized

    def _keyframe_bonus_from_vecs(
        self,
        frame_vecs: list[list[float]],
        pos_centroids: list[list[float]],
        neg_centroids: list[list[float]],
        contested: set[tuple[int, int]],
    ) -> float:
        """Margin-score max-pooled frames against the pos/neg centroids (signed).

        Max-pool (not mean): the question is "does ANY sampled frame look like
        the user's taste", and a mean would wash out one strong match among
        several unremarkable frames. Mirrors :meth:`_visual_profile_bonus_from_vec`
        but on its own ``_KEYFRAME_*`` scale — keyframes are downscaled stills
        whose net range is tighter than full-size covers.

        Same margin design as P1 (see _visual_profile_bonus_from_vec): find the
        best pos (i) and best neg (j) centroid across all frames; if (i,j) is a
        contested pair, raise the margin (don't mute) — a clear net still speaks;
        else boost/suppress on the net past the normal margin. The neg centroids
        are used (the contested + margin geometry makes them safe) — P3 reuses
        P1's centroids and its contested set. Returns a SIGNED float in
        [-_SUPPRESS_MAX, +_BOOST_MAX].
        """
        if not frame_vecs or (not pos_centroids and not neg_centroids):
            return 0.0
        from openbiliclaw.llm.embedding import cosine_similarity

        # Best pos/neg centroid across all frames (max-pool), keeping the index
        # that achieved it so we can test the contested pair.
        best_pos_i, best_pos_s = -1, 0.0
        for fv in frame_vecs:
            if not fv:
                continue
            for idx, c in enumerate(pos_centroids):
                sim = cosine_similarity(fv, c)
                if sim > best_pos_s:
                    best_pos_s, best_pos_i = sim, idx
        best_neg_j, best_neg_s = -1, 0.0
        for fv in frame_vecs:
            if not fv:
                continue
            for idx, c in enumerate(neg_centroids):
                sim = cosine_similarity(fv, c)
                if sim > best_neg_s:
                    best_neg_s, best_neg_j = sim, idx

        contested_region = (
            best_pos_i >= 0 and best_neg_j >= 0 and (best_pos_i, best_neg_j) in contested
        )
        margin = _KEYFRAME_CONTESTED_MARGIN if contested_region else _KEYFRAME_MARGIN

        net = best_pos_s - best_neg_s
        if net >= margin:
            span = _KEYFRAME_NET_P95 - margin
            if span <= 0:
                return _KEYFRAME_BOOST_MAX
            return _KEYFRAME_BOOST_MAX * min(1.0, (net - margin) / span)
        if -net >= margin:
            span = (-_KEYFRAME_NET_P5) - margin
            if span <= 0:
                return -_KEYFRAME_SUPPRESS_MAX
            return -_KEYFRAME_SUPPRESS_MAX * min(1.0, (-net - margin) / span)
        return 0.0

    async def _keyframe_bonus_map(
        self,
        candidates: list[DiscoveredContent],
    ) -> dict[str, float]:
        """Per-candidate keyframe bonus for serve() (lookup-only, parallel).

        Reuses the P1 visual centroids: the same taste profile, now matched
        against what the video actually looks like rather than its cover.
        Returns ``{}`` — leaving the ranking byte-identical — when the feature
        is off, image embedding is inactive, or no centroids exist yet. Never
        fetches on this hot path; ``prewarm_pool_keyframes`` fills the cache.
        """
        if not self._keyframe_active():
            return {}
        videos = [(c, bvid) for c in candidates if (bvid := _bilibili_video_id(c))]
        if not videos:
            return {}
        embedding = self._embedding_service
        lookup = getattr(embedding, "lookup_cached_image", None)
        if not callable(lookup):
            return {}

        from openbiliclaw.llm.embedding import keyframe_embedding_cache_key

        compatible = self._visual_centroids_by_dimension()
        if not compatible:
            return {}
        comparisons: dict[int, _VisualComparison] = {}
        sampling_signature = self._keyframe_sampling_signature()
        embedding_fingerprint = self._embedding_fingerprint()

        bonuses: dict[str, float] = {}
        for candidate, bvid in videos:
            frame_vecs: list[list[float]] = []
            for frame_index in range(self._keyframe_max_frames):
                key = keyframe_embedding_cache_key(
                    bvid, frame_index, sampling_signature, embedding_fingerprint
                )
                vec = _cached_ranking_vector(lookup, key)
                if vec and len(vec) in compatible:
                    frame_vecs.append(vec)
            # Do not pool signals from different vector spaces.
            if len({len(frame) for frame in frame_vecs}) != 1:
                continue
            dimension = len(frame_vecs[0])
            if dimension not in comparisons:
                comparisons[dimension] = self._visual_comparison(
                    compatible[dimension], threshold=_KEYFRAME_CONTESTED
                )
            bonus = self._keyframe_bonus_from_vecs(frame_vecs, *comparisons[dimension])
            if abs(bonus) > 0.0:
                bonuses[candidate.scoring_key] = bonus
        return bonuses

    async def prewarm_pool_keyframes(self, *, limit: int = 50) -> int:
        """Fetch + embed video keyframes for pool rows that lack them.

        Bilibili pre-generates keyframe sprite sheets, so this costs one small
        JPEG per video rather than a video download. Confirmed no-data results
        and complete sampled runs whose every frame is embedded advance their
        durable state; partial/transient source/sprite/embed failures remain
        eligible for the next cycle. Successful cached slots are reused on the
        retry. Returns the number of videos attempted.
        """
        if not self._keyframe_active():
            return 0
        embedding = self._embedding_service
        embed_image = getattr(embedding, "embed_image", None)
        if not callable(embed_image):
            return 0

        needing = getattr(self._database, "get_candidates_needing_keyframes", None)
        mark = getattr(self._database, "mark_keyframes_fetched", None)
        if not callable(needing) or not callable(mark):
            return 0
        sampling_signature = self._keyframe_sampling_signature()
        embedding_fingerprint = self._embedding_fingerprint()
        embedding_dimension = self._embedding_dimension()
        try:
            try:
                rows = needing(
                    limit=limit,
                    embedding_fingerprint=embedding_fingerprint,
                    embedding_dimension=embedding_dimension,
                    sampling_signature=sampling_signature,
                    xhs_self_nickname=self._xhs_self_nickname(),
                )
            except TypeError:
                rows = needing(limit=limit)
        except Exception:
            logger.warning("get_candidates_needing_keyframes failed", exc_info=True)
            return 0
        if not rows:
            return 0

        from openbiliclaw.discovery.keyframes import KeyframeFetchResult, fetch_keyframes
        from openbiliclaw.llm.embedding import keyframe_embedding_cache_key

        lookup_image = getattr(embedding, "lookup_cached_image", None)
        processed = 0
        # Serial, like _prewarm_pool_covers: Bilibili rate-limits far more
        # aggressively than the embedding backend, so fan-out is the wrong
        # trade here even though each item is cheap.
        for row in rows:
            bvid = str(row.get("bvid") or "").strip()
            if not bvid:
                continue
            result_status = "transient_failure"
            result_reason = ""
            sampled_frames: tuple[tuple[int, bytes], ...] = ()
            sampled_slots: tuple[int, ...] = ()
            successful_slots: set[int] = set()
            try:
                result = await fetch_keyframes(bvid, max_frames=self._keyframe_max_frames)
                if isinstance(result, KeyframeFetchResult):
                    result_status = result.status
                    result_reason = result.reason
                    sampled_frames = tuple(result.sampled_frames)
                    sampled_slots = tuple(result.sampled_slots)
                    if not sampled_frames and result.frames:
                        sampled_frames = tuple(enumerate(result.frames))
                    if not sampled_slots:
                        sampled_slots = tuple(slot for slot, _ in sampled_frames)
                else:
                    # Compatibility with third-party adapters and older tests
                    # returning the pre-result ``list[bytes]`` contract. A
                    # legacy list has no explicit completeness signal, so its
                    # successful bytes can be cached but it is always
                    # retryable; an empty list must never become permanent
                    # no-data state.
                    legacy_frames = list(result or [])
                    sampled_frames = tuple(enumerate(legacy_frames))
                    sampled_slots = tuple(slot for slot, _ in sampled_frames)
                    result_status = "partial" if sampled_frames else "transient_failure"
                    result_reason = "legacy_list_result"
                for frame_index, frame_bytes in sampled_frames:
                    cache_key = keyframe_embedding_cache_key(
                        bvid,
                        frame_index,
                        sampling_signature,
                        embedding_fingerprint,
                    )
                    vector: list[float] = []
                    if callable(lookup_image):
                        try:
                            vector = lookup_image(cache_key) or []
                        except Exception:
                            logger.debug(
                                "keyframe cache lookup failed for %s frame=%d",
                                bvid,
                                frame_index,
                                exc_info=True,
                            )
                    try:
                        if not vector:
                            vector = await embed_image(
                                frame_bytes, mime_type="image/jpeg", cache_key=cache_key
                            )
                    except Exception as exc:
                        logger.warning(
                            "keyframe embedding failed for %s frame=%d (%s)",
                            bvid,
                            frame_index,
                            type(exc).__name__,
                            exc_info=True,
                        )
                        continue
                    if vector:
                        vector_dimension = len(vector)
                        if embedding_dimension and vector_dimension != embedding_dimension:
                            logger.warning(
                                "keyframe embedding dimension mismatch for %s frame=%d: "
                                "got=%d expected=%d",
                                bvid,
                                frame_index,
                                vector_dimension,
                                embedding_dimension,
                            )
                            continue
                        successful_slots.add(frame_index)
                        if not embedding_dimension:
                            embedding_dimension = vector_dimension
                    else:
                        logger.warning(
                            "keyframe embedding returned empty vector for %s frame=%d",
                            bvid,
                            frame_index,
                        )
            except Exception:
                result_status = "transient_failure"
                result_reason = "fetch_or_parse_exception"
                logger.warning("keyframe prewarm failed for %s", bvid, exc_info=True)
            try:
                expected_slots = set(sampled_slots)
                should_mark = result_status == "no_data" or (
                    result_status == "success"
                    and bool(expected_slots)
                    and successful_slots >= expected_slots
                )
                if should_mark:
                    try:
                        mark(
                            bvid,
                            keyframe_count=len(successful_slots),
                            embedding_fingerprint=embedding_fingerprint,
                            embedding_dimension=embedding_dimension,
                            sampling_signature=sampling_signature,
                        )
                    except TypeError:
                        mark(bvid, keyframe_count=len(successful_slots))
                else:
                    logger.warning(
                        "keyframe prewarm left %s retryable: status=%s reason=%s",
                        bvid,
                        result_status,
                        result_reason or "embedding_failed",
                    )
            except Exception:
                logger.warning("mark_keyframes_fetched failed for %s", bvid, exc_info=True)
            processed += 1
        if processed:
            logger.info("Keyframe prewarm processed %d video(s)", processed)
        return processed

    def _danmaku_active(self) -> bool:
        """True when the flag is on and an embedding service exists.

        Unlike the visual signals this needs no multimodal model — danmaku are
        text, so any embedding provider works.
        """
        return self._danmaku_enabled and self._embedding_service is not None

    async def _danmaku_bonus_map(
        self,
        candidates: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        page_anchors: dict[str, list[float]] | None = None,
    ) -> dict[str, float]:
        """Per-candidate danmaku bonus for serve() (candidate vectors lookup-only).

        Compares each candidate's stored danmaku summary against the profile's
        interest anchors (text↔text, same anchors the cover bonus embeds).
        Returns ``{}`` — leaving the ranking byte-identical — when the feature
        is off or nothing is stored yet. Candidate danmaku vectors are
        lookup-only (a cache miss contributes no bonus; the prewarm fills it).
        Reuse successful text anchors from this page's cover ranking. No
        image embedding service is required for the text-only path.
        """
        if not self._danmaku_active():
            return {}
        embedding = self._embedding_service
        if embedding is None:
            return {}
        lookup = getattr(embedding, "lookup_cached_document", None)
        if not callable(lookup):
            lookup = getattr(embedding, "lookup_cached", None)
        if not callable(lookup):
            return {}

        fetch = getattr(self._database, "get_danmaku_texts_for", None)
        if not callable(fetch):
            return {}
        videos = [(c, bvid) for c in candidates if (bvid := _bilibili_video_id(c))]
        if not videos:
            return {}
        try:
            stored = fetch(list(dict.fromkeys(bvid for _, bvid in videos)))
        except Exception:
            logger.debug("danmaku text lookup failed", exc_info=True)
            return {}
        if not stored:
            return {}

        warmed: list[tuple[str, list[float]]] = []
        for candidate, bvid in videos:
            text = stored.get(bvid, "")
            if not text:
                continue
            vec = _cached_ranking_vector(lookup, text)
            if vec:
                warmed.append((candidate.scoring_key, vec))
        if not warmed:
            return {}
        anchor_vecs = await self._interest_anchor_vectors(profile, page_anchors=page_anchors)
        if not anchor_vecs:
            return {}

        from openbiliclaw.llm.embedding import cosine_similarity

        bonuses: dict[str, float] = {}
        for key, vec in warmed:
            max_sim = 0.0
            for anchor_vec in anchor_vecs:
                sim = cosine_similarity(vec, anchor_vec)
                if sim > max_sim:
                    max_sim = sim
            span = _DANMAKU_SIM_CEIL - _DANMAKU_SIM_FLOOR
            if span <= 0:
                continue
            norm = max(0.0, min(1.0, (max_sim - _DANMAKU_SIM_FLOOR) / span))
            bonus = _DANMAKU_BONUS_MAX * norm
            if bonus > 0.0:
                bonuses[key] = bonus
        return bonuses

    async def prewarm_pool_danmaku(self, *, limit: int = 50) -> int:
        """Fetch, condense, store and embed danmaku for pool rows lacking them.

        Confirmed empty source responses advance ``danmaku_fetched_at``. HTTP,
        parse, and embedding failures remain retryable. Existing summaries are
        re-embedded directly when provenance changes, without fetching source
        data again. Returns rows attempted.
        """
        if not self._danmaku_active():
            return 0
        client = self._bilibili_client
        embedding = self._embedding_service
        if embedding is None:
            return 0

        needing = getattr(self._database, "get_candidates_needing_danmaku", None)
        update = getattr(self._database, "update_danmaku_text", None)
        if not callable(needing) or not callable(update):
            return 0
        embedding_fingerprint = self._embedding_fingerprint()
        embedding_dimension = self._embedding_dimension()
        try:
            try:
                rows = needing(
                    limit=limit,
                    embedding_fingerprint=embedding_fingerprint,
                    embedding_dimension=embedding_dimension,
                    xhs_self_nickname=self._xhs_self_nickname(),
                )
            except TypeError:
                rows = needing(limit=limit)
        except Exception:
            logger.warning("get_candidates_needing_danmaku failed", exc_info=True)
            return 0
        if not rows:
            return 0

        from openbiliclaw.discovery.danmaku import condense_danmaku

        processed = 0
        # Serial: Bilibili rate-limits far more aggressively than the embedding
        # backend, and the client's own _respect_rate_limit already paces us.
        for row in rows:
            bvid = str(row.get("bvid") or "").strip()
            if not bvid:
                continue
            existing_text = str(row.get("danmaku_text") or "").strip()
            if existing_text:
                embed_document = getattr(embedding, "embed_document", None)
                try:
                    vector = (
                        await embed_document(existing_text)
                        if callable(embed_document)
                        else await embedding.embed(existing_text)
                    )
                except Exception as exc:
                    logger.warning(
                        "danmaku re-embedding failed for %s (%s)",
                        bvid,
                        type(exc).__name__,
                        exc_info=True,
                    )
                    vector = []
                if vector:
                    vector_dimension = len(vector)
                    if embedding_dimension and vector_dimension != embedding_dimension:
                        logger.warning(
                            "danmaku re-embedding dimension mismatch for %s: got=%d expected=%d",
                            bvid,
                            vector_dimension,
                            embedding_dimension,
                        )
                        vector = []
                    elif not embedding_dimension:
                        embedding_dimension = vector_dimension
                if vector:
                    provenance = getattr(
                        self._database, "update_danmaku_embedding_provenance", None
                    )
                    try:
                        if callable(provenance):
                            provenance(
                                bvid,
                                embedding_fingerprint=embedding_fingerprint,
                                embedding_dimension=embedding_dimension,
                            )
                        else:
                            try:
                                update(
                                    bvid,
                                    danmaku_text=existing_text,
                                    embedding_fingerprint=embedding_fingerprint,
                                    embedding_dimension=embedding_dimension,
                                )
                            except TypeError:
                                update(bvid, danmaku_text=existing_text)
                    except Exception:
                        logger.warning(
                            "danmaku embedding provenance update failed for %s",
                            bvid,
                            exc_info=True,
                        )
                else:
                    logger.warning(
                        "danmaku re-embedding returned empty vector for %s; will retry",
                        bvid,
                    )
                processed += 1
                continue

            if client is None:
                logger.warning(
                    "danmaku source client unavailable for %s; leaving fetch retryable", bvid
                )
                continue

            condensed = ""
            source_status = "transient_failure"
            source_reason = ""
            source_definitive = False
            try:
                info = await client.get_video_info(bvid)
                cid = int(getattr(info, "cid", 0) or 0)
                if cid <= 0:
                    source_status = "no_data"
                    source_reason = "invalid_cid"
                    source_definitive = True
                else:
                    result_method = getattr(client, "get_danmaku_texts_result", None)
                    if callable(result_method):
                        result = await result_method(cid, limit=3000)
                        source_status = str(getattr(result, "status", "transient_failure"))
                        source_reason = str(getattr(result, "reason", "") or "")
                        source_definitive = bool(
                            getattr(
                                result,
                                "definitive",
                                source_status in {"success", "no_data"},
                            )
                        )
                        raw = list(getattr(result, "texts", []) or [])
                    else:
                        raw = list(await client.get_danmaku_texts(cid))
                        # Legacy clients only return a list. A non-empty list
                        # proves the request completed; an empty list cannot
                        # distinguish confirmed no-data from a swallowed
                        # transport/parser failure, so keep it retryable.
                        source_status = "success" if raw else "transient_failure"
                        source_definitive = bool(raw)
                    if source_status == "transient_failure":
                        logger.warning(
                            "danmaku fetch left %s retryable: %s",
                            bvid,
                            source_reason or "transient_failure",
                        )
                    else:
                        condensed = condense_danmaku(raw, max_chars=self._danmaku_max_chars)
            except Exception as exc:
                source_reason = type(exc).__name__
                logger.warning("danmaku prewarm failed for %s", bvid, exc_info=True)

            if source_status != "transient_failure" and condensed:
                embed_document = getattr(embedding, "embed_document", None)
                try:
                    vector = (
                        await embed_document(condensed)
                        if callable(embed_document)
                        else await embedding.embed(condensed)
                    )
                except Exception as exc:
                    logger.warning(
                        "danmaku embedding failed for %s (%s)",
                        bvid,
                        type(exc).__name__,
                        exc_info=True,
                    )
                    vector = []
                if vector:
                    vector_dimension = len(vector)
                    if embedding_dimension and vector_dimension != embedding_dimension:
                        logger.warning(
                            "danmaku embedding dimension mismatch for %s: got=%d expected=%d",
                            bvid,
                            vector_dimension,
                            embedding_dimension,
                        )
                        vector = []
                    elif not embedding_dimension:
                        embedding_dimension = vector_dimension
                if vector:
                    try:
                        update(
                            bvid,
                            danmaku_text=condensed,
                            embedding_fingerprint=embedding_fingerprint,
                            embedding_dimension=embedding_dimension,
                        )
                    except TypeError:
                        update(bvid, danmaku_text=condensed)
                else:
                    logger.warning(
                        "danmaku embedding returned empty vector for %s; will retry", bvid
                    )
            elif source_definitive:
                try:
                    update(
                        bvid,
                        danmaku_text="",
                        embedding_fingerprint=embedding_fingerprint,
                        embedding_dimension=embedding_dimension,
                    )
                except TypeError:
                    update(bvid, danmaku_text="")
            elif source_status == "transient_failure":
                logger.warning(
                    "danmaku prewarm left %s retryable: %s",
                    bvid,
                    source_reason or "transient_failure",
                )
            processed += 1
        if processed:
            logger.info("Danmaku prewarm processed %d video(s)", processed)
        return processed

    async def _prewarm_pool_covers(self, candidates: list[DiscoveredContent]) -> int:
        """Backfill cover embeddings for content already in the pool (URL-keyed).

        Companion to discovery's per-admission ``_warm_cover_embeddings``: covers
        the case where multimodal was enabled AFTER items were pooled, so the
        lookup-only ``serve()`` path and delight treat old and new content
        consistently instead of silently favouring freshly-discovered covers.
        Idempotent (skips already-warmed keys), best-effort, no-op when off.
        """
        if not candidates or not self._cover_embedding_active():
            return 0
        embed_image = getattr(self._embedding_service, "embed_image", None)
        lookup = getattr(self._embedding_service, "lookup_cached_image", None)
        if not callable(embed_image):
            return 0

        from openbiliclaw.discovery.multimodal import prepare_cover_bytes_for_embedding
        from openbiliclaw.llm.embedding import image_embedding_cache_key_for_url

        warmed = 0
        for candidate in candidates:
            cover_url = str(getattr(candidate, "cover_url", "") or "").strip()
            if not cover_url:
                continue
            key = image_embedding_cache_key_for_url(cover_url)
            if callable(lookup) and lookup(key):
                continue  # already warm — idempotent
            try:
                prepared = await prepare_cover_bytes_for_embedding(
                    cover_url, max_px=384, quality=72, timeout_seconds=6
                )
                if prepared is None:
                    continue
                image_bytes, mime_type = prepared
                vec = await embed_image(image_bytes, mime_type=mime_type, cache_key=key)
                if vec:
                    warmed += 1
            except Exception:
                logger.debug("pool cover prewarm failed for %s", candidate.bvid, exc_info=True)
        if warmed:
            logger.info("Pool cover prewarm: warmed %d cover embedding(s)", warmed)
        return warmed

    @staticmethod
    def _evo_delight_reason(item: DiscoveredContent) -> str:
        return _copy_text(item.pool_expression)

    @staticmethod
    def _evo_delight_hook(item: DiscoveredContent) -> str:
        return _copy_text(item.pool_topic_label)

    async def _precompute_batch(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        fallback_to_single: bool = True,
        pending_only: bool = False,
        original_batch: tuple[DiscoveredContent, ...] = (),
        reserved_expressions: set[str] | None = None,
    ) -> int:
        """Write validated rows to the pool and leave missing rows pending."""
        generated = await self._generate_batch_expressions(
            batch, profile, original_batch=original_batch, reserved_expressions=reserved_expressions
        )
        persist = getattr(self._database, "persist_pending_pool_copies", None)
        written: set[str] | None = None
        if pending_only and callable(persist):
            originals = {item.bvid: item for item in batch}

            def matches(row: dict[str, Any]) -> bool:
                current = self._rows_to_discovered([row])[0]
                return self._same_copy_inputs(originals[current.bvid], current)

            written = persist(
                {batch[i].bvid: pair for i, pair in generated.items()}, matches=matches
            )
        completed = 0
        for index, (expression, topic_label) in generated.items():
            item = batch[index]
            if written is None:
                self._database.update_pool_copy(
                    item.bvid, expression=expression, topic_label=topic_label
                )
            elif item.bvid not in written:
                continue
            item.pool_expression = expression
            item.pool_topic_label = topic_label
            completed += 1
        # A valid response for a superseded card is not a malformed answer.
        missing = tuple(item for i, item in enumerate(batch) if i not in generated)
        if missing:
            raise ExpressionBatchMalformed(missing, completed)
        return completed

    async def _generate_batch_expressions(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
        *,
        realtime: bool = False,
        original_batch: tuple[DiscoveredContent, ...] = (),
        reserved_expressions: set[str] | None = None,
    ) -> dict[int, tuple[str, str]]:
        """Return only unambiguous copy indexed by input position, without writing the pool."""
        from openbiliclaw.llm.prompts import build_batch_expression_prompt

        if not batch:
            return {}
        platforms = {item.source_platform or "bilibili" for item in batch}
        platform = next(iter(platforms), "bilibili") if len(platforms) <= 1 else "mixed"
        # Split requests retain their parent IDs. A late answer for a finished
        # row must never bind to a different row in a smaller retry.
        original = original_batch or tuple(batch)
        request_ids = _expression_request_ids(original)
        if not original_batch:
            indices = list(range(len(batch)))
        else:
            # BatchRetryQueue keeps the original objects. Use their identity
            # even if two different cards have identical content fields.
            positions = {id(item): i for i, item in enumerate(original)}
            indices = [positions[id(item)] for item in batch]
        content_items = [
            {
                "bvid": request_ids[i],
                **_expression_content_summary(original[i], batched=True, realtime=realtime),
            }
            for i in indices
        ]
        if len(platforms) > 1:
            for fields, item in zip(content_items, batch, strict=True):
                fields["source_platform"] = item.source_platform or "bilibili"
        interests = None
        if realtime:
            tone_profile = self._expression_tone_profile(profile, batch[0])
            # Only identical selections belong in the shared prefix.
            selections = await self._select_copy_interests(batch, profile)
            interests = selections[0]
            if any(selection != interests for selection in selections[1:]):
                interests = []
                for fields, selection in zip(content_items, selections, strict=True):
                    if selection:
                        fields["related_interests"] = selection
        else:
            tone_profile = build_tone_profile(
                profile=profile,
                preference_summary={
                    "exploration_openness": profile.preferences.exploration_openness,
                },
                recent_feedback=[],
            )
        profile_summary = _recommendation_profile_summary(profile, interests=interests)
        messages = build_batch_expression_prompt(
            profile_summary=profile_summary,
            profile_blocks=self._profile_blocks(profile_summary, cache_key="batch_expression"),
            content_items=content_items,
            tone_profile=tone_profile,
            source_platform=platform,
            reply_style=self._reply_style,
            output_language=self._output_language,
        )

        complete_structured = self._llm.complete_structured_task
        try:
            response = await complete_structured(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=8192,
                # Follow each configured instance's reasoning policy.
                reasoning_effort=None,
                caller="recommendation.expression"
                if realtime
                else "recommendation.write_expression",
                **without_core_memory_kwargs(complete_structured),
            )
        except Exception as exc:
            kind = classify_llm_failure_kind(exc)
            if kind is not None and kind in _EXPRESSION_TRANSIENT_FAILURES:
                raise ExpressionCopyTransientError(
                    kind=kind,
                    retry_after=self._retry_after_seconds(exc),
                ) from exc
            raise

        payload = extract_llm_json_list(
            str(response.content),
            wrapper_keys=("results", "items", "expressions", "data"),
            allow_singleton=True,
            item_predicate=_has_copy_fields,
            preserve_invalid_slots=True,
        )
        if payload is None:
            return {}

        keyed_results = resolve_content_results(payload, original, request_ids=request_ids)
        if keyed_results is None and (len(batch) != 1 or len(payload) != 1):
            # Without IDs only one input and one response are unambiguous.
            # Preserve the existing bounded split and pending-copy policy.
            return {}

        # Gather candidates first (keyed match, or positional for a lone item
        # where order is unambiguous) so we can reject a degenerate batch that
        # repeats the same expression across distinct videos (despite the prompt;
        # surfaces as identical 推荐语). Serving duplicate copy for different
        # videos is worse than serving none — the pool gate simply skips the
        # un-copied items until a healthier regeneration fills them.
        gathered: dict[int, tuple[str, str]] = {}
        for i, item in enumerate(batch):
            result = payload[i] if keyed_results is None else keyed_results.get(indices[i])
            if not isinstance(result, dict):
                continue
            validated = _validated_expression_fields(result, content_key=item.bvid)
            if validated is None:
                # Leave this item missing so the caller retries it rather than
                # persisting a repr'd payload as card copy.
                continue
            gathered[i] = validated

        # Rows already have unique input positions. Two non-Bilibili cards
        # can share an empty bvid while carrying distinct content IDs.
        counts = Counter(expression for expression, _ in gathered.values())
        duplicated = {expression for expression, count in counts.items() if count > 1}
        if reserved_expressions is not None:
            duplicated.update(reserved_expressions.intersection(counts))
            reserved_expressions.update(duplicated)
        if duplicated:
            logger.warning(
                "Batch expression produced %d expression(s) shared across "
                "distinct videos (model likely repeating itself); dropping them",
                len(duplicated),
            )

        distinct = {i: pair for i, pair in gathered.items() if pair[0] not in duplicated}
        # Split retries can repeat the same bad copy even after its source
        # dropped out of the prompt. Use the original evidence locally only.
        included = set(indices)
        evidence = content_items + [
            _expression_content_summary(item, batched=True)
            for i, item in enumerate(original)
            if i not in included
        ]
        mismatched = mismatched_copy_indices(evidence, {i: pair[0] for i, pair in distinct.items()})
        if mismatched:
            logger.warning("Discarding %d batch expressions quoting another card", len(mismatched))
            for i in mismatched:
                del distinct[i]
        if reserved_expressions is not None:
            reserved_expressions.update(expression for expression, _ in distinct.values())
        return distinct

    @staticmethod
    def _same_copy_inputs(original: DiscoveredContent, current: DiscoveredContent) -> bool:
        return current.item_key == original.item_key and _expression_content_summary(
            current, batched=True
        ) == _expression_content_summary(original, batched=True)

    def _still_pending_copy(
        self, items: list[DiscoveredContent], *, limit: int
    ) -> list[DiscoveredContent]:
        """Recheck the original work after waiting for a provider, without claiming replacements."""
        pending = {row.bvid: row for row in self._load_pool_candidates_needing_copy(limit=limit)}
        # Keep the original objects. Retries bind their IDs by identity and
        # validate the answer against the entire first request's evidence.
        return [
            item
            for item in items
            if (current := pending.get(item.bvid)) is not None
            and self._same_copy_inputs(item, current)
        ]

    async def _precompute_batch_with_split_retry(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
        max_split_depth: int = 3,
        max_extra_requests: int = 6,
        *,
        stop_requests: asyncio.Event | None = None,
        pending_limit: int = 0,
    ) -> int:
        """Retry missing subsets within the same worker and request budget."""
        attempts = BatchRetryQueue(
            batch, max_depth=max_split_depth, max_extra_requests=max_extra_requests
        )
        # A split never resends completed rows. Keep their copy and known
        # duplicates unavailable to sibling requests, even singleton retries.
        original = tuple(batch)
        reserved_expressions: set[str] = set()
        completed = 0
        exhausted: Exception | None = None
        for items, depth in attempts:
            if depth and stop_requests is not None and stop_requests.is_set():
                break
            if depth and pending_limit:
                items = self._still_pending_copy(items, limit=pending_limit)
                if not items:
                    continue
            try:
                completed += await self._precompute_batch(
                    items,
                    profile,
                    fallback_to_single=False,
                    pending_only=pending_limit > 0,
                    original_batch=original if depth else (),
                    reserved_expressions=reserved_expressions,
                )
            except ExpressionBatchMalformed as exc:
                completed += exc.completed
                # A lone malformed copy stays pending for the next normal
                # drain. Do not issue a full-profile call for just that row.
                if len(exc.missing_items) > 1:
                    attempts.retry_missing(
                        list(exc.missing_items), request_size=len(items), depth=depth
                    )
            except ExpressionCopyTransientError as exc:
                raise ExpressionCopyTransientError(
                    kind=exc.kind, completed=completed + exc.completed, retry_after=exc.retry_after
                ) from exc
            except Exception as exc:
                if classify_llm_failure_kind(exc) in _EXPRESSION_UNAVAILABLE:
                    prior = max(0, int(getattr(exc, "completed", 0) or 0))
                    exc.completed = completed + prior  # type: ignore[attr-defined]
                    raise
                if not is_reasoning_budget_exhausted(exc):
                    raise
                if not attempts.retry_missing(items, request_size=len(items), depth=depth):
                    # This subset cannot shrink any further. Previously
                    # reserved siblings can still write independent rows.
                    exhausted = exc
                    continue
                logger.warning(
                    "expression batch of %d exhausted the reasoning budget; splitting",
                    len(items),
                )
        if exhausted is not None:
            exhausted.completed = completed  # type: ignore[attr-defined]
            raise exhausted
        return completed

    async def _precompute_single_fallback(
        self,
        batch: list[DiscoveredContent],
        profile: SoulProfile,
    ) -> int:
        """Fallback: generate expressions one by one."""
        completed = 0
        for item in batch:
            generated = await self._try_generate_expression(item, profile)
            if generated is None:
                continue
            expression, topic_label = generated
            self._database.update_pool_copy(
                item.bvid,
                expression=expression,
                topic_label=topic_label,
            )
            item.pool_expression = expression
            item.pool_topic_label = topic_label
            completed += 1
        return completed

    async def generate_recommendations(
        self,
        discovered: list[DiscoveredContent] | None,
        profile: SoulProfile,
        limit: int = 10,
    ) -> list[Recommendation]:
        """Generate friend-style recommendations with real-time LLM expressions.

        Delegates to :meth:`serve` with ``expression_mode="realtime"``.
        The *discovered* parameter is accepted for backward compatibility but
        ignored — the engine always picks from the candidate pool.
        """
        return await self.serve(profile, limit=limit, expression_mode="realtime")

    async def reshuffle_recommendations(
        self,
        *,
        profile: SoulProfile,
        excluded_bvids: list[str] | None = None,
        limit: int = 5,
        source_platform: str = "",
    ) -> list[Recommendation]:
        """Instantly pick a new batch from the discovery pool.

        Delegates to :meth:`serve` with ``expression_mode="precomputed"``.
        ``source_platform`` narrows the batch to one canonical platform;
        empty keeps the historical cross-platform behaviour.
        """
        result = await self.reshuffle_recommendations_with_result(
            profile=profile,
            excluded_bvids=excluded_bvids,
            limit=limit,
            source_platform=source_platform,
        )
        return result.items

    async def reshuffle_recommendations_with_result(
        self,
        *,
        profile: SoulProfile,
        excluded_bvids: list[str] | None = None,
        limit: int = 5,
        source_platform: str = "",
    ) -> ServeResult:
        """Return a reshuffle batch with post-commit inventory metadata."""
        excluded = frozenset(
            bvid.strip() for bvid in (excluded_bvids or []) if bvid and bvid.strip()
        )
        return await self.serve_with_result(
            profile,
            limit=limit,
            excluded_bvids=excluded,
            expression_mode="precomputed",
            source_platform=source_platform,
        )

    async def append_recommendations(
        self,
        *,
        profile: SoulProfile,
        excluded_bvids: list[str],
        limit: int = 10,
        source_platform: str = "",
    ) -> list[Recommendation]:
        """Append another page of recommendations from the discovery pool.

        Delegates to :meth:`serve` with excluded BVIDs for pagination.
        """
        result = await self.append_recommendations_with_result(
            profile=profile,
            excluded_bvids=excluded_bvids,
            limit=limit,
            source_platform=source_platform,
        )
        return result.items

    async def append_recommendations_with_result(
        self,
        *,
        profile: SoulProfile,
        excluded_bvids: list[str],
        limit: int = 10,
        source_platform: str = "",
    ) -> ServeResult:
        """Return an appended page with post-commit inventory metadata."""
        excluded = frozenset(b.strip() for b in excluded_bvids if b and b.strip())
        return await self.serve_with_result(
            profile,
            limit=limit,
            excluded_bvids=excluded,
            expression_mode="precomputed",
            source_platform=source_platform,
        )

    async def generate_personal_topic(
        self,
        recommendations: list[Recommendation],
        profile: SoulProfile,
    ) -> PersonalTopic:
        """Create a deeply personalized recommendation topic.

        The topic is unique to this user — not "周末放松包" but something
        that connects to their specific personality and current state.

        Args:
            recommendations: Recommendations to group into a topic.
            profile: User's soul profile.

        Returns:
            A PersonalTopic with a custom title and description.
        """
        # TODO: Use LLM to create a personal topic narrative
        return PersonalTopic()

    async def _write_realtime_copy(
        self, recommendations: list[Recommendation], profile: SoulProfile
    ) -> None:
        """Share one profile per normal copy batch, retaining the final serve-time TTL check."""
        blocked = False
        for start in range(0, len(recommendations), _DEFAULT_EXPRESSION_BATCH_SIZE):
            group = recommendations[start : start + _DEFAULT_EXPRESSION_BATCH_SIZE]
            if len(group) == 1 and not blocked:
                rec = group[0]
                rec.expression, rec.topic_label = await self.generate_expression(
                    rec.content, profile
                )
                continue
            generated: dict[int, tuple[str, str]] = {}
            if not blocked:
                try:
                    generated = await self._generate_batch_expressions(
                        [rec.content for rec in group], profile, realtime=True
                    )
                except Exception as exc:
                    blocked = isinstance(
                        exc, ExpressionCopyTransientError
                    ) or blocks_structured_repair(exc)
                    logger.exception("Realtime batch copy failed, using existing card copy")
            # The normal pool gate requires complete, user-facing copy. One
            # malformed item must not amplify into N more foreground requests.
            for i, rec in enumerate(group):
                rec.expression, rec.topic_label = generated.get(
                    i
                ) or self._existing_or_neutral_copy(rec.content)

    async def generate_expression(
        self,
        content: DiscoveredContent,
        profile: SoulProfile,
    ) -> tuple[str, str]:
        """Generate a friend-style recommendation expression.

        The expression should feel like a close friend recommending something:
        warm, insightful, personal, with genuine understanding of why this
        specific person would enjoy this specific content.

        Args:
            content: The content being recommended.
            profile: User's soul profile.

        Returns:
            Expression text and a lightly personalized topic label.
        """
        generated = await self._try_generate_expression(content, profile)
        if generated is not None:
            return generated
        return self._existing_or_neutral_copy(content)

    async def _try_generate_expression(
        self,
        content: DiscoveredContent,
        profile: SoulProfile,
    ) -> tuple[str, str] | None:
        """Try to generate personalized copy without applying a generic fallback."""
        from openbiliclaw.llm.prompts import build_recommendation_expression_prompt

        tone_profile = self._expression_tone_profile(profile, content)
        # Select most relevant interests for this content via embedding similarity
        interests_for_prompt = await self._select_relevant_interests(content, profile)

        profile_summary = _recommendation_profile_summary(
            profile,
            interests=interests_for_prompt,
        )
        messages = build_recommendation_expression_prompt(
            profile_summary=profile_summary,
            profile_blocks=self._profile_blocks(profile_summary, cache_key="expression"),
            content_summary=_expression_content_summary(content, batched=False),
            tone_profile=tone_profile,
            source_platform=content.source_platform or "bilibili",
            reply_style=self._reply_style,
            output_language=self._output_language,
        )
        try:
            complete_structured = self._llm.complete_structured_task
            response = await complete_structured(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                caller="recommendation.expression",
                **without_core_memory_kwargs(complete_structured),
            )
            payload = extract_llm_json_object(
                str(response.content),
                wrapper_keys=("result", "item", "expression", "data", "output"),
                item_predicate=_has_copy_fields,
            )
            if payload is None:
                raise ValueError("Expression response must be a JSON object.")
            validated = _validated_expression_fields(payload, content_key=content.bvid)
            if validated is not None:
                return validated
        except Exception:
            logger.exception("Failed to generate recommendation expression: %s", content.bvid)
        return None

    @staticmethod
    def _expression_tone_profile(
        profile: SoulProfile,
        content: DiscoveredContent,
    ) -> ToneProfile:
        tone = build_tone_profile(
            profile=profile,
            preference_summary={
                "style": _profile_style_summary(profile),
                "exploration_openness": profile.preferences.exploration_openness,
            },
            recent_feedback=[],
        )
        return tone

    def mark_presented(self, recommendation_ids: list[int]) -> None:
        """Mark recommendation rows as presented."""
        ids = [item for item in recommendation_ids if item > 0]
        if not ids:
            return
        self._database.mark_recommendations_presented(ids)

    async def record_feedback(
        self,
        recommendation_id: int,
        *,
        feedback_type: str,
        note: str = "",
        event_id: int | None = None,
    ) -> None:
        """Persist a direct action or repair the projection of a committed event."""
        self._database.update_recommendation_feedback(
            recommendation_id,
            feedback_type=feedback_type,
            feedback_note=note,
            event_id=event_id,
        )

    def get_recommendation(self, recommendation_id: int) -> dict[str, object] | None:
        """Load a recommendation row for CLI or feedback workflows."""
        return self._database.get_recommendation_by_id(recommendation_id)

    @staticmethod
    def _ranking_key(
        item: DiscoveredContent,
        bonus: dict[str, float] | None = None,
    ) -> tuple[int, float, float, int, str]:
        # ``bonus`` (opt-in cover-visual, default empty) is added to the
        # relevance term only — tier priority and the timestamp/view/bvid
        # tiebreakers are untouched, so an empty map is byte-identical ranking.
        visual = (bonus or {}).get(item.scoring_key, 0.0)
        return (
            0 if item.candidate_tier == "primary" else 1,
            -(item.relevance_score + visual),
            -RecommendationEngine._timestamp_score(item.last_scored_at or item.discovered_at),
            -item.view_count,
            item.scoring_key,
        )

    @staticmethod
    def _timestamp_score(value: str) -> float:
        if not value:
            return 0.0
        try:
            return datetime.fromisoformat(value.replace(" ", "T")).timestamp()
        except ValueError:
            return 0.0

    @classmethod
    def _existing_or_neutral_copy(cls, content: DiscoveredContent) -> tuple[str, str]:
        """Use an intact pair or stick to source metadata, never evaluator diagnostics."""
        expression = _copy_text(content.pool_expression)
        label = _copy_text(content.pool_topic_label)
        if expression and label:
            return expression, label
        return cls._fallback_expression(content), cls._fallback_topic_label(content)

    @staticmethod
    def _fallback_expression(content: DiscoveredContent) -> str:
        title = content.title.strip()
        author = (content.up_name or content.author_name).strip()
        if not title:
            return f"想和你聊聊{author}的这条内容。" if author else "这条内容，你怎么看？"
        attribution = f"{author}的" if author else ""
        return f"{attribution}《{title}》，你怎么看？"

    @staticmethod
    def _fallback_topic_label(content: DiscoveredContent) -> str:
        return content.topic_group.strip() or content.title.strip() or "聊聊这条"

    @staticmethod
    def _mmr_embedding_text(
        content: DiscoveredContent, service: SupportsEmbeddingService | None = None
    ) -> str:
        """Use the same text as discovery and live interest selection."""
        return content.embedding_text(lookup_cached=getattr(service, "lookup_cached", None))

    async def _fetch_candidate_embeddings(
        self,
        candidates: list[DiscoveredContent],
    ) -> dict[str, list[float]]:
        """Cache-only embedding lookup for MMR diversification.

        **Never triggers a provider API call** — this is the hot path
        ``serve()`` runs on every "换一批" click and we contract a
        sub-second budget. Items missing from the cache simply fall
        through to the string-cap-only diversifier path; the warmer
        (``warm_mmr_embeddings`` from discovery / classify / refresh /
        startup) is responsible for filling the L2 SQLite cache so this
        lookup hits next time.

        Returns ``{scoring_key: vector}`` only for items already cached. Pure
        synchronous-via-async; no I/O.
        """
        if self._embedding_service is None or not candidates:
            return {}
        lookup = getattr(self._embedding_service, "lookup_cached", None)
        if not callable(lookup):
            return {}
        result: dict[str, list[float]] = {}
        for c in candidates:
            text = self._mmr_embedding_text(c, self._embedding_service)
            if not text:
                continue
            vec = lookup(text)
            if vec:
                result[c.scoring_key] = vec
        return result

    async def warm_mmr_embeddings(
        self,
        items: list[DiscoveredContent],
    ) -> int:
        """Pre-warm the embedding cache for items entering the pool.

        Called by discovery and pool-classification paths so the
        recommendation hot path (``serve`` → ``_fetch_candidate_embeddings``)
        is an L2 cache hit instead of a 30× sequential API round trip.
        Returns the number of items actually warmed (cache hits +
        successful API calls). Idempotent — ``EmbeddingService.embed``
        short-circuits on L1/L2 hit.
        """
        embedding_service = self._embedding_service
        if embedding_service is None or not items:
            return 0

        async def _warm(c: DiscoveredContent) -> bool:
            text = self._mmr_embedding_text(c, embedding_service)
            if not text:
                return False
            try:
                vec = await embedding_service.embed(text)
            except Exception:
                logger.debug(
                    "warm_mmr_embeddings: embed failed for %s",
                    c.bvid,
                    exc_info=True,
                )
                return False
            return bool(vec)

        results = await asyncio.gather(*(_warm(c) for c in items))
        return sum(1 for ok in results if ok)

    @classmethod
    async def _select_diversified_batch_async(
        cls,
        candidates: list[DiscoveredContent],
        *,
        limit: int,
        score_override: dict[str, float] | None = None,
        embeddings: dict[str, list[float]] | None = None,
        amplification_guard: set[str] | frozenset[str] | None = None,
        mmr_alpha: float = 0.5,
        mmr_beta: float = 0.5,
        relevance_bonus: dict[str, float] | None = None,
        batch_platform_cap: int = 0,
    ) -> list[DiscoveredContent]:
        """Run CPU-heavy ranking in a worker thread to preserve responsiveness."""
        result, _, _ = await cls._select_diversified_batch_with_timing_async(
            candidates,
            limit=limit,
            score_override=score_override,
            embeddings=embeddings,
            amplification_guard=amplification_guard,
            mmr_alpha=mmr_alpha,
            mmr_beta=mmr_beta,
            relevance_bonus=relevance_bonus,
            batch_platform_cap=batch_platform_cap,
        )
        return result

    @classmethod
    async def _select_diversified_batch_with_timing_async(
        cls,
        candidates: list[DiscoveredContent],
        *,
        limit: int,
        score_override: dict[str, float] | None = None,
        embeddings: dict[str, list[float]] | None = None,
        amplification_guard: set[str] | frozenset[str] | None = None,
        mmr_alpha: float = 0.5,
        mmr_beta: float = 0.5,
        relevance_bonus: dict[str, float] | None = None,
        bonus_scale: float | None = None,
        batch_platform_cap: int = 0,
        recent_feedback: list[dict[str, object]] | None = None,
    ) -> tuple[list[DiscoveredContent], float, float]:
        """Return ranking plus worker CPU/wall and loop-resume delay timings."""

        def _select() -> tuple[list[DiscoveredContent], float, float]:
            worker_started = time.perf_counter()
            selected = cls._select_diversified_batch(
                candidates,
                limit=limit,
                score_override=score_override,
                embeddings=embeddings,
                amplification_guard=amplification_guard,
                mmr_alpha=mmr_alpha,
                mmr_beta=mmr_beta,
                relevance_bonus=relevance_bonus,
                batch_platform_cap=batch_platform_cap,
                bonus_scale=bonus_scale,
                recent_feedback=recent_feedback,
            )
            worker_finished = time.perf_counter()
            return selected, (worker_finished - worker_started) * 1000.0, worker_finished

        result, worker_ms, worker_finished = await asyncio.to_thread(_select)
        resume_delay_ms = max(0.0, (time.perf_counter() - worker_finished) * 1000.0)
        if worker_ms > 50.0 or resume_delay_ms > 50.0:
            logger.warning(
                "Recommendation diversity timing selector_worker_ms=%.1f "
                "event_loop_resume_delay_ms=%.1f candidates=%d",
                worker_ms,
                resume_delay_ms,
                len(candidates),
            )
        return result, worker_ms, resume_delay_ms

    @classmethod
    def _select_diversified_batch(
        cls,
        candidates: list[DiscoveredContent],
        *,
        limit: int,
        score_override: dict[str, float] | None = None,
        embeddings: dict[str, list[float]] | None = None,
        amplification_guard: set[str] | frozenset[str] | None = None,
        mmr_alpha: float = 0.5,
        mmr_beta: float = 0.5,
        relevance_bonus: dict[str, float] | None = None,
        bonus_scale: float | None = None,
        batch_platform_cap: int = 0,
        recent_feedback: list[dict[str, object]] | None = None,
    ) -> list[DiscoveredContent]:
        bonus = relevance_bonus or {}
        effective_bonus_scale = (
            float(bonus_scale) if bonus_scale is not None else (0.30 if score_override else 1.0)
        )

        def combined_score(item: DiscoveredContent) -> float:
            base = (
                score_override.get(item.scoring_key, 0.0)
                if score_override
                else item.relevance_score
            )
            return base + effective_bonus_scale * bonus.get(item.scoring_key, 0.0)

        if score_override:
            ranked = sorted(candidates, key=combined_score, reverse=True)
        else:
            ranked = sorted(candidates, key=lambda item: cls._ranking_key(item, bonus))
        if limit <= 1 or len(ranked) <= 1:
            return ranked[:limit]

        prepared: dict[str, PreparedEmbedding] = {}
        if embeddings:
            from openbiliclaw.llm.embedding import PreparedEmbedding

            # A zero or non-finite vector cannot establish orthogonality.
            # Check once before both MMR and optional platform exchanges.
            prepared = {
                key: PreparedEmbedding(vec)
                for key, vec in embeddings.items()
                if 0.0 < math.hypot(*vec) < math.inf
            }

        pair_cache: dict[tuple[str, str], float] = {}
        guard = cls._normalize_amplification_guard(amplification_guard)

        def spread(batch: list[DiscoveredContent]) -> list[DiscoveredContent]:
            if not batch_platform_cap or len(batch) < 2:
                return batch
            # Older rows can resolve to "unknown" or a raw discovery strategy.
            # Do not reward missing provenance with a separate platform quota.
            platforms = {normalize_source_platform(item.source_platform) for item in ranked}
            if len(platforms) < 2 or not platforms.issubset(CANONICAL_SOURCE_FAMILIES):
                return batch

            from openbiliclaw.recommendation.platform_spread import (
                SpreadCandidate,
                spread_platforms,
            )

            def describe(item: DiscoveredContent) -> SpreadCandidate:
                return SpreadCandidate(
                    item=item,
                    platform=normalize_source_platform(item.source_platform),
                    topic=cls._broad_topic_token(item),
                    score=combined_score(item),
                    accessible=cls._accessible_style_priority(item) > 0,
                    buckets=cls._exchange_buckets(item, limit, guard),
                )

            return spread_platforms(
                batch,
                ranked,
                cap=(limit * batch_platform_cap + 9) // 10,
                relevance_weight=effective_bonus_scale if score_override else 1.0,
                describe=describe,
                embeddings=prepared,
                similarities=pair_cache,
            )

        def _finalize(items: list[DiscoveredContent]) -> list[DiscoveredContent]:
            items = cls._ensure_accessible_entry(
                ranked=ranked,
                selected=items[:limit],
                limit=limit,
                score_override=score_override,
                guard=guard,
            )
            items = cls._interleave_by_topic(items)
            if recent_feedback:
                from openbiliclaw.recommendation.curator import prioritize_ranked_alternatives

                items = prioritize_ranked_alternatives(items, ranked, recent_feedback)
            if score_override and len(items) >= 3:
                from openbiliclaw.recommendation.curator import space_tied_styles

                items = space_tied_styles(
                    items,
                    score=combined_score,
                    broad_topic=cls._broad_topic_token,
                    feedback=recent_feedback or [],
                    embeddings=prepared,
                    similarities=pair_cache,
                )
            return spread(items)

        # MMR path (v0.3.44+): when embeddings are available, replace the
        # simple relevance-ordered greedy selection with Maximum Marginal
        # Relevance — each pick balances "high relevance" against "low
        # similarity to already-picked items" via embedding cosine. This
        # catches "same topic, different LLM string label" duplication
        # that the topic_group / style_key string caps miss (e.g. three
        # rows tagged "人工智能" / "AI 趋势" / "AI 应用" that are
        # semantically the same content tier).
        if prepared:
            batch = cls._select_with_mmr(
                ranked,
                limit=limit,
                score_override=score_override,
                embeddings=prepared,
                guard=guard,
                alpha=mmr_alpha,
                beta=mmr_beta,
                relevance_bonus=relevance_bonus,
                bonus_scale=effective_bonus_scale,
                pair_similarity=pair_cache,
            )
            return _finalize(batch)

        per_topic_cap = cls._topic_cap(limit)
        soft_topic_cap = cls._soft_topic_cap(limit)
        per_style_cap = cls._style_cap(limit)
        broad_cap = cls._broad_topic_cap(limit)
        amplification_cap = cls._amplification_cap(limit)
        selected: list[DiscoveredContent] = []
        deferred: list[DiscoveredContent] = []
        topic_counts: dict[str, int] = {}
        broad_topic_counts: dict[str, int] = {}
        style_counts: dict[str, int] = {}
        amplification_counts: dict[str, int] = {}

        def _exceeds_broad_cap(item: DiscoveredContent) -> bool:
            bt = cls._broad_topic_token(item)
            return bool(bt) and broad_topic_counts.get(bt, 0) >= broad_cap

        def _track_broad(item: DiscoveredContent) -> None:
            bt = cls._broad_topic_token(item)
            if bt:
                broad_topic_counts[bt] = broad_topic_counts.get(bt, 0) + 1

        def _exceeds_amplification_cap(item: DiscoveredContent) -> bool:
            return any(
                amplification_counts.get(key, 0) >= amplification_cap
                for key in cls._candidate_amplification_keys(item) & guard
            )

        def _track_amplification(item: DiscoveredContent) -> None:
            for key in cls._candidate_amplification_keys(item) & guard:
                amplification_counts[key] = amplification_counts.get(key, 0) + 1

        for item in ranked:
            tokens = cls._diversity_tokens(item)
            style_token = cls._style_token(item)
            if _exceeds_amplification_cap(item):
                deferred.append(item)
                continue
            if tokens and any(topic_counts.get(token, 0) >= per_topic_cap for token in tokens):
                deferred.append(item)
                continue
            if _exceeds_broad_cap(item):
                deferred.append(item)
                continue
            if style_counts.get(style_token, 0) >= per_style_cap:
                deferred.append(item)
                continue
            selected.append(item)
            for token in tokens:
                topic_counts[token] = topic_counts.get(token, 0) + 1
            _track_broad(item)
            _track_amplification(item)
            style_counts[style_token] = style_counts.get(style_token, 0) + 1
            if len(selected) >= limit:
                return _finalize(selected)

        def try_fill(
            pool: list[DiscoveredContent],
            *,
            topic_cap: int,
            enforce_style_cap: bool,
            enforce_broad_cap: bool,
        ) -> list[DiscoveredContent]:
            remaining: list[DiscoveredContent] = []
            for item in pool:
                tokens = cls._diversity_tokens(item)
                style_token = cls._style_token(item)
                if _exceeds_amplification_cap(item):
                    remaining.append(item)
                    continue
                if tokens and any(topic_counts.get(token, 0) >= topic_cap for token in tokens):
                    remaining.append(item)
                    continue
                if enforce_broad_cap and _exceeds_broad_cap(item):
                    remaining.append(item)
                    continue
                if enforce_style_cap and style_counts.get(style_token, 0) >= per_style_cap:
                    remaining.append(item)
                    continue
                selected.append(item)
                for token in tokens:
                    topic_counts[token] = topic_counts.get(token, 0) + 1
                _track_broad(item)
                _track_amplification(item)
                style_counts[style_token] = style_counts.get(style_token, 0) + 1
                if len(selected) >= limit:
                    return []
            return remaining

        remaining = try_fill(
            deferred,
            topic_cap=per_topic_cap,
            enforce_style_cap=False,
            enforce_broad_cap=True,
        )
        if len(selected) < limit:
            remaining = try_fill(
                remaining,
                topic_cap=soft_topic_cap,
                enforce_style_cap=False,
                enforce_broad_cap=True,  # Never relax broad_cap
            )
        if len(selected) < limit:
            # Final fallback: topic diversity still holds at a relaxed
            # ceiling (2× the tight broad_cap). Topic is the true signal of
            # content richness — if 10 items share the same broad topic the
            # batch feels repetitive regardless of style or source. Items
            # with no topic (bt == "") are allowed through freely so we
            # still reach `limit` when the pool is thin but legitimate.
            fallback_broad_cap = broad_cap * 2
            for item in remaining:
                bt = cls._broad_topic_token(item)
                style_token = cls._style_token(item)
                if _exceeds_amplification_cap(item):
                    continue
                if bt and broad_topic_counts.get(bt, 0) >= fallback_broad_cap:
                    continue
                selected.append(item)
                if bt:
                    broad_topic_counts[bt] = broad_topic_counts.get(bt, 0) + 1
                _track_amplification(item)
                style_counts[style_token] = style_counts.get(style_token, 0) + 1
                if len(selected) >= limit:
                    break
        return _finalize(selected)

    @staticmethod
    def _amplification_cap(limit: int) -> int:
        return max(1, math.floor(limit * 0.25))

    @staticmethod
    def _normalize_amplification_guard(
        amplification_guard: set[str] | frozenset[str] | None,
    ) -> frozenset[str]:
        if not amplification_guard:
            return frozenset()
        from openbiliclaw.recommendation.curator import normalize_amplification_key

        return frozenset(
            key
            for key in (normalize_amplification_key(value) for value in amplification_guard)
            if key
        )

    @staticmethod
    def _candidate_amplification_keys(item: DiscoveredContent) -> set[str]:
        from openbiliclaw.recommendation.curator import candidate_amplification_keys

        return candidate_amplification_keys(item)

    @classmethod
    def _select_with_mmr(
        cls,
        ranked: list[DiscoveredContent],
        *,
        limit: int,
        score_override: dict[str, float] | None,
        embeddings: dict[str, PreparedEmbedding],
        guard: frozenset[str],
        alpha: float,
        beta: float,
        relevance_bonus: dict[str, float] | None = None,
        bonus_scale: float | None = None,
        pair_similarity: dict[tuple[str, str], float] | None = None,
    ) -> list[DiscoveredContent]:
        """Greedy Maximum Marginal Relevance pick with existing string caps.

        At each step choose the candidate maximizing relevance less a
        cosine redundancy cost expressed in the same units.

        ``alpha = beta = 0.5`` (default) gives a balanced relevance /
        diversity trade-off. Bumping ``beta`` up (or ``alpha`` down)
        produces a more aggressively varied batch at the cost of
        relevance. The string-based caps (``per_topic_cap`` /
        ``per_style_cap`` / ``broad_topic_cap``) still gate every
        pick — items violating them go to ``deferred`` and are only
        reconsidered if MMR ran out of compliant candidates.
        """
        per_topic_cap = cls._topic_cap(limit)
        soft_topic_cap = cls._soft_topic_cap(limit)
        per_style_cap = cls._style_cap(limit)
        broad_cap = cls._broad_topic_cap(limit)
        amplification_cap = cls._amplification_cap(limit)
        topic_counts: dict[str, int] = {}
        broad_topic_counts: dict[str, int] = {}
        style_counts: dict[str, int] = {}
        amplification_counts: dict[str, int] = {}

        def _exceeds_broad_cap(item: DiscoveredContent) -> bool:
            bt = cls._broad_topic_token(item)
            return bool(bt) and broad_topic_counts.get(bt, 0) >= broad_cap

        def _track(item: DiscoveredContent) -> None:
            for token in cls._diversity_tokens(item):
                topic_counts[token] = topic_counts.get(token, 0) + 1
            bt = cls._broad_topic_token(item)
            if bt:
                broad_topic_counts[bt] = broad_topic_counts.get(bt, 0) + 1
            style_counts[cls._style_token(item)] = style_counts.get(cls._style_token(item), 0) + 1
            for key in cls._candidate_amplification_keys(item) & guard:
                amplification_counts[key] = amplification_counts.get(key, 0) + 1

        def _exceeds_amplification_cap(item: DiscoveredContent) -> bool:
            return any(
                amplification_counts.get(key, 0) >= amplification_cap
                for key in cls._candidate_amplification_keys(item) & guard
            )

        def _violates_caps(item: DiscoveredContent, *, topic_cap: int) -> bool:
            if _exceeds_amplification_cap(item):
                return True
            tokens = cls._diversity_tokens(item)
            if tokens and any(topic_counts.get(t, 0) >= topic_cap for t in tokens):
                return True
            if _exceeds_broad_cap(item):
                return True
            return style_counts.get(cls._style_token(item), 0) >= per_style_cap

        bonus = relevance_bonus or {}
        effective_bonus_scale = (
            float(bonus_scale) if bonus_scale is not None else (0.30 if score_override else 1.0)
        )

        def _relevance(item: DiscoveredContent) -> float:
            base = (
                float(score_override.get(item.scoring_key, 0.0))
                if score_override
                else float(item.relevance_score or 0.0)
            )
            return base + effective_bonus_scale * bonus.get(item.scoring_key, 0.0)

        # Same vectors and cosine implementation throughout this selection.
        # Cache exact pair results locally; never share scores across batches.
        # Caps, relevance weights, tie order and fallback passes stay intact.
        if pair_similarity is None:
            pair_similarity = {}
        redundancy_weight = beta * _MMR_REDUNDANCY_WEIGHT * effective_bonus_scale

        selected: list[DiscoveredContent] = []
        deferred: list[DiscoveredContent] = []
        remaining = list(range(len(ranked)))
        relevance = [_relevance(item) for item in ranked]
        keys = [item.scoring_key for item in ranked]
        penalties: list[float | None] = [None] * len(ranked)

        # Keep stable indices into ranked. Deferring a card changes the
        # imputation population but never makes that card an MMR anchor.
        while len(selected) < limit and remaining:
            best_position = -1
            best_score = -1e9
            known = [p for idx in remaining if (p := penalties[idx]) is not None]
            neutral = median(known) if known and len(known) != len(remaining) else 0.0
            for position, idx in enumerate(remaining):
                penalty = penalties[idx]
                if penalty is None:
                    penalty = neutral
                mmr = alpha * relevance[idx] - redundancy_weight * penalty
                if mmr > best_score:
                    best_score = mmr
                    best_position = position
            if best_position < 0:
                break
            winner = remaining.pop(best_position)
            cand = ranked[winner]
            if _violates_caps(cand, topic_cap=per_topic_cap):
                deferred.append(cand)
                continue
            selected.append(cand)
            _track(cand)

            # Only the newly selected card can increase a remaining maximum.
            # None means missing evidence. A measured zero stays in the median.
            anchor = embeddings.get(keys[winner])
            if anchor is None or len(selected) == limit:
                continue
            for idx in remaining:
                other = embeddings.get(keys[idx])
                if other is None or len(other.coordinates) != len(anchor.coordinates):
                    continue
                pair = (keys[idx], keys[winner])
                sim = pair_similarity.get(pair)
                if sim is None:
                    sim = other.similarity(anchor)
                    pair_similarity[pair] = sim
                penalties[idx] = max(penalties[idx] or 0.0, sim)

        # Re-fill from deferred if we ran out of compliant items —
        # progressively relax the topic cap, then drop style cap last,
        # mirroring the legacy fallback chain. broad_cap stays hard.
        if len(selected) < limit:
            still_deferred: list[DiscoveredContent] = []
            for cand in deferred:
                if len(selected) >= limit:
                    still_deferred.append(cand)
                    continue
                if _violates_caps(cand, topic_cap=soft_topic_cap):
                    still_deferred.append(cand)
                    continue
                selected.append(cand)
                _track(cand)
            deferred = still_deferred

        if len(selected) < limit:
            for cand in deferred:
                if len(selected) >= limit:
                    break
                # Final relaxation: only broad_cap still binding.
                if _exceeds_amplification_cap(cand):
                    continue
                if _exceeds_broad_cap(cand):
                    continue
                selected.append(cand)
                _track(cand)

        # Logging — surface MMR effect per call so we can tell if it
        # actually rotated the topic mix vs the relevance-only path.
        if selected:
            picked_topics = Counter(
                cls._normalize_topic_token(item.topic_group) or "unknown" for item in selected
            )
            top_share = picked_topics.most_common(1)[0][1] / len(selected)
            logger.debug(
                "MMR diversifier: picked %d/%d, alpha=%.2f beta=%.2f, "
                "unique_topics=%d top_topic_share=%.0f%%",
                len(selected),
                limit,
                alpha,
                beta,
                len(picked_topics),
                top_share * 100,
            )

        return selected

    @classmethod
    def _exchange_buckets(
        cls, item: DiscoveredContent, limit: int, guard: frozenset[str]
    ) -> frozenset[tuple[str, str, int]]:
        """Apply the same quotas to accessible-entry and platform exchanges."""
        buckets = {("style", cls._style_token(item), cls._style_cap(limit))}
        topic = cls._broad_topic_token(item)
        if topic:
            buckets.add(("broad", topic, cls._broad_topic_cap(limit)))
        for token in cls._diversity_tokens(item):
            buckets.add(("topic", token, cls._topic_cap(limit)))
        if guard:
            for key in cls._candidate_amplification_keys(item) & guard:
                buckets.add(("guard", key, cls._amplification_cap(limit)))
        return frozenset(buckets)

    @classmethod
    def _ensure_accessible_entry(
        cls,
        *,
        ranked: list[DiscoveredContent],
        selected: list[DiscoveredContent],
        limit: int,
        score_override: dict[str, float] | None,
        guard: frozenset[str],
    ) -> list[DiscoveredContent]:
        """Inject one easier-entry item when a full batch is uniformly hard.

        This only activates for full batches of 5+ items, and only when the
        pool already contains a reasonably competitive lighter-style option.
        """
        if limit < 5 or len(selected) < limit:
            return selected
        if any(cls._accessible_style_priority(item) > 0 for item in selected):
            return selected

        selected_ids = {item.scoring_key for item in selected}
        # Keep the original allowance on the actual swap. Account for rounding
        # at decimal boundaries such as 0.8 - 0.7.
        max_loss = 0.10 + 1e-12
        weakest_score = min(cls._effective_score(item, score_override) for item in selected)
        min_candidate_score = max(0.0, weakest_score - max_loss)

        candidates = [
            item
            for item in ranked
            if item.scoring_key not in selected_ids
            and cls._accessible_style_priority(item) > 0
            and cls._effective_score(item, score_override) >= min_candidate_score
        ]
        candidates.sort(
            key=lambda item: (
                -cls._accessible_style_priority(item),
                -cls._effective_score(item, score_override),
                cls._ranking_key(item),
            ),
        )

        if not candidates:
            return selected
        occupied = [cls._exchange_buckets(item, limit, guard) for item in selected]
        counts = Counter(bucket for buckets in occupied for bucket in buckets)
        for candidate in candidates:
            incoming = cls._exchange_buckets(candidate, limit, guard)
            score = cls._effective_score(candidate, score_override)
            # Preserve the leading pick. Only newly occupied buckets can grow.
            for idx in range(len(selected) - 1, 0, -1):
                current = selected[idx]
                if candidate.relevance_score < current.relevance_score - max_loss:
                    continue
                if score < cls._effective_score(current, score_override) - max_loss:
                    continue
                if any(counts[bucket] >= bucket[2] for bucket in incoming - occupied[idx]):
                    continue
                swapped = list(selected)
                swapped[idx] = candidate
                return swapped
        return selected

    @staticmethod
    def _effective_score(
        item: DiscoveredContent,
        score_override: dict[str, float] | None,
    ) -> float:
        if score_override is None:
            return item.relevance_score
        return score_override.get(item.scoring_key, item.relevance_score)

    @staticmethod
    def _accessible_style_priority(item: DiscoveredContent) -> int:
        style_key = RecommendationEngine._style_token(item)
        if style_key in {"ambient_companion", "daily_wander", "mood_release"}:
            return 7
        if style_key in {"social_chat", "aesthetic_browse", "live_pulse"}:
            return 6
        if style_key in {"curiosity_spark", "decision_support"}:
            return 4
        if style_key in {"story_immersion", "opinion_sparring"}:
            return 3
        if style_key in {"quick_scan", "hands_on"}:
            return 2
        if style_key == "deep_focus":
            return 1
        return 0

    @staticmethod
    def _diversity_tokens(item: DiscoveredContent) -> set[str]:
        """Use topic_group (coarse semantic category) for diversity bucketing."""
        topic_group = RecommendationEngine._normalize_topic_token(item.topic_group)
        if topic_group:
            return {topic_group}

        topic_key = RecommendationEngine._normalize_topic_token(item.topic_key)
        if topic_key:
            return {topic_key}

        tokens = {
            RecommendationEngine._normalize_topic_token(tag)
            for tag in item.tags
            if RecommendationEngine._normalize_topic_token(tag)
        }
        if tokens:
            return tokens

        # Fallback: use author + title keywords as diversity signals.
        # NOTE: source_strategy is intentionally excluded — when many items
        # share the same source_strategy (e.g. "xhs-extension-task"), using
        # it as a topic token makes the diversity mechanism treat them as
        # "same topic" and collapse the entire batch into one bucket.
        fallback_fields = [item.up_name]
        title = item.title
        fallback_fields.extend(re.findall(r"[A-Za-z0-9]{2,}", title))
        # Also extract Chinese character runs from the title as fallback
        # topic signals — these are far more discriminating than
        # source_strategy for content that lacks proper classification.
        fallback_fields.extend(m for m in re.findall(r"[\u4e00-\u9fff]{2,4}", title))
        return {
            RecommendationEngine._normalize_topic_token(value)
            for value in fallback_fields
            if RecommendationEngine._normalize_topic_token(value)
        }

    @staticmethod
    def _style_token(item: DiscoveredContent) -> str:
        """Normalize style_key into a cap-tracked bucket.

        Empty/missing style_key maps to the sentinel ``"unknown"`` so that
        unclassified content (common for xhs notes, which lack the bilibili
        style classification) still participates in the per-style cap.
        Without this, unclassified items would all bypass style_counts and
        could flood a batch with visually monotonous rows.
        """
        token = RecommendationEngine._normalize_topic_token(normalize_style_key(item.style_key))
        return token or "unknown"

    @staticmethod
    def _broad_topic_token(item: DiscoveredContent) -> str:
        """Extract a broad topic category for cross-variant grouping.

        Uses topic_group directly when available (already coarse).
        Falls back to first 4 chars of topic_key for legacy data.
        """
        group = RecommendationEngine._normalize_topic_token(item.topic_group)
        if group:
            return group
        raw = RecommendationEngine._normalize_topic_token(item.topic_key)
        if not raw:
            return ""
        if raw.startswith("related:"):
            return "related"
        return raw[:4]

    @staticmethod
    def _broad_topic_cap(limit: int) -> int:
        """Maximum items sharing the same broad topic category."""
        if limit <= 5:
            return 2
        if limit <= 10:
            return 3
        return 4

    @classmethod
    def _interleave_by_topic(
        cls,
        items: list[DiscoveredContent],
    ) -> list[DiscoveredContent]:
        """Keep the leading pick, then space repeats in selection order."""
        if len(items) <= 2:
            return items
        # Unclassified cards have no evidence of sharing a topic.
        topics = [cls._broad_topic_token(item) or i for i, item in enumerate(items)]
        if len(set(topics)) in (1, len(items)):
            return items

        order = [0]
        pending = list(range(1, len(items)))
        remaining = Counter(topics[1:])
        shown = Counter(topics[:1])

        def priority(index: int) -> tuple[bool, bool, int]:
            topic = topics[index]
            # If one topic occupies over half the remaining slots, delaying
            # it costs a separator. Otherwise give less-seen topics a turn.
            return (
                topic == topics[order[-1]],
                2 * remaining[topic] <= len(pending),
                shown[topic],
            )

        while pending:
            pick = min(pending, key=priority)  # stable for equally eligible cards
            pending.remove(pick)
            order.append(pick)
            remaining[topics[pick]] -= 1
            shown[topics[pick]] += 1
        return [items[i] for i in order]

    @staticmethod
    def _normalize_topic_token(value: str) -> str:
        text = value.strip().lower()
        if not text:
            return ""
        compact = re.sub(r"\s+", "", text)
        return compact[:24]

    @staticmethod
    def _topic_cap(limit: int) -> int:
        return 1 if limit <= 5 else 2

    @staticmethod
    def _soft_topic_cap(limit: int) -> int:
        return 2 if limit <= 5 else 3

    @staticmethod
    def _style_cap(limit: int) -> int:
        return max(1, min(3, (limit + 1) // 3))

    @staticmethod
    def _platform_token(item: DiscoveredContent) -> str:
        """Normalized source for batch diagnostics and opt-in platform spreading."""
        platform = (item.source_platform or "").strip().lower()
        return platform or "bilibili"

    def _rows_to_discovered(
        self,
        rows: list[dict[str, Any]],
    ) -> list[DiscoveredContent]:
        """Map raw DB pool rows into ``DiscoveredContent`` dataclasses.

        Single source of truth for the row → dataclass field mapping so
        adding/removing a pool column only needs one edit.
        """
        from openbiliclaw.discovery.engine import DiscoveredContent

        return [
            DiscoveredContent(
                bvid=str(row.get("bvid", "")),
                title=str(row.get("title", "")),
                up_name=str(row.get("up_name", "")),
                up_mid=int(row.get("up_mid", 0) or 0),
                duration=int(row.get("duration", 0) or 0),
                description=str(row.get("description", "")),
                published_at=str(row.get("published_at", "") or ""),
                published_label=str(row.get("published_label", "") or ""),
                cover_url=str(row.get("cover_url", "")),
                view_count=int(row.get("view_count", 0) or 0),
                like_count=int(row.get("like_count", 0) or 0),
                favorite_count=int(row.get("favorite_count", 0) or 0),
                collect_count=int(row.get("collect_count", 0) or 0),
                comment_count=int(row.get("comment_count", 0) or 0),
                share_count=int(row.get("share_count", 0) or 0),
                danmaku_count=int(row.get("danmaku_count", 0) or 0),
                reply_count=int(row.get("reply_count", 0) or 0),
                retweet_count=int(row.get("retweet_count", 0) or 0),
                bookmark_count=int(row.get("bookmark_count", 0) or 0),
                rating_score=float(row.get("rating_score", 0.0) or 0.0),
                rating_count=int(row.get("rating_count", 0) or 0),
                source_rank=int(row.get("source_rank", 0) or 0),
                author_name=str(row.get("author_name", "") or ""),
                tags=self._parse_tags(row.get("tags", "[]")),
                topic_key=str(row.get("topic_key", "")),
                topic_group=str(row.get("topic_group", "")),
                style_key=str(row.get("style_key", "")),
                franchise_key=str(row.get("franchise_key", "") or ""),
                temporal_class=str(row.get("temporal_class", "") or "unknown"),
                temporal_confidence=float(row.get("temporal_confidence", 0.0) or 0.0),
                temporal_reason=str(row.get("temporal_reason", "") or ""),
                temporal_policy_version=str(
                    row.get("temporal_policy_version", "") or TEMPORAL_POLICY_VERSION
                ),
                temporal_validity_mode=str(row.get("temporal_validity_mode", "") or "none"),
                temporal_valid_until=str(row.get("temporal_valid_until", "") or ""),
                temporal_scope=str(row.get("temporal_scope", "") or "none"),
                temporal_evidence=str(row.get("temporal_evidence", "") or ""),
                temporal_state=str(row.get("temporal_state", "") or "unknown"),
                temporal_next_review_at=str(row.get("temporal_next_review_at", "") or ""),
                temporal_evaluated_at=str(row.get("temporal_evaluated_at", "") or ""),
                temporal_evidence_complete=is_complete_temporal_evidence_marker(
                    row.get("temporal_evidence_complete")
                ),
                source_strategy=str(row.get("source", "")),
                relevance_score=float(row.get("relevance_score", 0.0) or 0.0),
                relevance_reason=str(row.get("relevance_reason", "")),
                pool_expression=str(row.get("pool_expression", "")),
                pool_topic_label=str(row.get("pool_topic_label", "")),
                candidate_tier=str(row.get("candidate_tier", "primary") or "primary"),
                discovered_at=str(row.get("discovered_at", "")),
                last_scored_at=str(row.get("last_scored_at", "")),
                content_id=str(row.get("content_id", "") or row.get("bvid", "")),
                content_url=str(row.get("content_url", "")),
                source_platform=source_family(
                    row.get("source", ""),
                    row.get("source_platform", ""),
                ),
                content_type=str(row.get("content_type", "") or "video"),
                body_text=str(row.get("body_text", "") or ""),
                source_metadata=self._parse_source_metadata(row.get("source_metadata", "{}")),
                source_id=str(row.get("source_id") or ""),
                source_name=str(row.get("source_name") or ""),
            )
            for row in rows
        ]

    def _load_pool_candidates(self, *, limit: int) -> list[DiscoveredContent]:
        rows = self._database.get_pool_candidates(
            limit=limit, xhs_self_nickname=self._xhs_self_nickname()
        )
        return self._rows_to_discovered(rows)

    def _load_pool_candidates_for_platform(
        self,
        platform: str,
        *,
        limit: int,
    ) -> list[DiscoveredContent]:
        """Load one platform's servable pool rows on the compatibility path.

        Returns nothing when the adapter predates platform-scoped reads —
        an empty scoped batch is the safe outcome, whereas falling back to
        the cross-platform window would answer a scoped request with other
        platforms' content.
        """
        fetch = getattr(self._database, "get_pool_candidates_for_platform", None)
        if not callable(fetch):
            logger.warning(
                "Database adapter %s cannot serve platform-scoped requests "
                "(no get_pool_candidates_for_platform); returning an empty batch.",
                type(self._database).__name__,
            )
            return []
        rows = fetch(platform, limit, xhs_self_nickname=self._xhs_self_nickname())
        return self._rows_to_discovered(list(rows))

    def _load_filtered_serve_candidates(
        self,
        profile: SoulProfile,
        *,
        limit: int,
        excluded_bvids: frozenset[str],
        source_platform: str = "",
    ) -> tuple[list[DiscoveredContent], int, int, int, int]:
        """Load and filter one serve window outside the asyncio event loop."""
        scope = normalize_source_platform(source_platform)
        if scope:
            candidates = self._enforce_platform_scope(
                self._load_pool_candidates_for_platform(scope, limit=limit),
                scope,
            )
            loaded_count = len(candidates)
        else:
            candidates = self._load_pool_candidates(limit=limit)
            loaded_count = len(candidates)
            # The platform floor exists to rescue platforms a cross-platform
            # relevance window drops; under an explicit scope it would be the
            # very cross-platform leak the scope forbids.
            candidates = self._apply_platform_floor(candidates)
        if excluded_bvids:
            candidates = [item for item in candidates if item.bvid not in excluded_bvids]
        after_exclude_count = len(candidates)
        candidates = self._exclude_disliked_topic_candidates_for_serve(candidates, profile)
        after_disliked_count = len(candidates)
        candidates = self._exclude_recently_viewed(candidates)
        candidates = self._filter_candidates_for_publication_serving(candidates)
        return (
            candidates,
            loaded_count,
            after_exclude_count,
            after_disliked_count,
            len(candidates),
        )

    def _filter_candidates_for_publication_serving(
        self,
        candidates: list[DiscoveredContent],
    ) -> list[DiscoveredContent]:
        """Apply strict publication-date eligibility before ranking."""
        if self._curator is None:
            return candidates

        filter_for_serving = getattr(self._curator, "filter_candidates_for_serving", None)
        if not callable(filter_for_serving):
            return candidates
        return cast("list[DiscoveredContent]", filter_for_serving(candidates))

    def _score_candidates_with_curator(
        self,
        candidates: list[DiscoveredContent],
        curator_snapshot: tuple[
            list[dict[str, object]],
            list[dict[str, object]],
        ]
        | None = None,
        profile: SoulProfile | None = None,
    ) -> tuple[dict[str, float] | None, frozenset[str]]:
        """Build curator context and scores outside the asyncio event loop."""
        if self._curator is None:
            return None, frozenset()
        build_from_rows = getattr(self._curator, "build_context_from_rows", None)
        if curator_snapshot is not None and callable(build_from_rows):
            context = build_from_rows(*curator_snapshot)
        else:
            context = self._curator.build_context()
        if profile is not None and len(candidates) > 3:
            from openbiliclaw.recommendation.curator import ScoringContext

            if isinstance(context, ScoringContext) and context.recent_topic_groups:
                context = context.with_profile(profile)
        scores = self._curator.score_candidates(candidates, context)
        record_temporal_shadow = getattr(
            self._curator,
            "record_temporal_ranking_shadow_audit",
            None,
        )
        if callable(record_temporal_shadow):
            try:
                record_temporal_shadow(candidates, scores, context)
            except Exception:
                # Shadow observability must never make the serving path fail.
                logger.warning("temporal ranking shadow observer failed", exc_info=True)
        return scores, context.over_budget_amplification_keys

    def _apply_platform_floor(self, candidates: list[DiscoveredContent]) -> list[DiscoveredContent]:
        """Guarantee every stocked platform is represented in the serve window.

        A single relevance-ordered window can be 100% one platform (e.g. all
        bilibili early in a session) even while zhihu/xhs/douyin rows sit
        servable in the pool, leaving those tabs empty for hours. For each
        servable platform missing from the window, pull up to 5 rows and append
        them (dedup by bvid). The downstream MMR/diversifier is unchanged — it
        just can no longer silently drop a stocked platform. Skipped entirely
        for single-platform pools (common bilibili-only installs).
        """
        list_platforms = getattr(self._database, "list_servable_pool_platforms", None)
        fetch_for_platform = getattr(self._database, "get_pool_candidates_for_platform", None)
        if not callable(list_platforms) or not callable(fetch_for_platform):
            return candidates
        nickname = self._xhs_self_nickname()
        try:
            servable_platforms = [
                str(token).strip().lower()
                for token in list_platforms(xhs_self_nickname=nickname)
                if str(token).strip()
            ]
        except Exception:
            logger.debug("platform floor: servable platform lookup failed", exc_info=True)
            return candidates
        # Single-platform pools never need a floor — zero behavior change there.
        if len(servable_platforms) <= 1:
            return candidates

        present = {self._platform_token(item) for item in candidates}
        missing = [token for token in servable_platforms if token not in present]
        if not missing:
            return candidates

        seen_bvids = {item.bvid for item in candidates if item.bvid}
        added_keys: list[str] = []
        topped_up: list[tuple[str, int]] = []
        for platform in missing:
            try:
                rows = fetch_for_platform(platform, limit=5, xhs_self_nickname=nickname)
            except Exception:
                logger.debug("platform floor: fetch failed for %s", platform, exc_info=True)
                continue
            added = 0
            for item in self._rows_to_discovered(rows):
                if item.bvid and item.bvid in seen_bvids:
                    continue
                if item.bvid:
                    seen_bvids.add(item.bvid)
                candidates.append(item)
                added_keys.append(item.scoring_key)
                added += 1
            if added:
                topped_up.append((platform, added))
        self._last_compat_platform_floor_keys = frozenset(added_keys)
        if topped_up:
            logger.info(
                "serve platform floor topped up %s",
                ", ".join(f"{name}+{count}" for name, count in topped_up),
            )
        return candidates

    def _load_pool_candidates_needing_copy(
        self,
        *,
        limit: int,
    ) -> list[DiscoveredContent]:
        if limit <= 0:
            return []
        snapshot = self._load_copy_snapshot()
        if snapshot is not None:
            limit = min(limit, self._pending_expression_copy_demand(snapshot.readiness))
            return self._rows_to_discovered(list(snapshot.candidate_rows[:limit]))

        prioritize_available = self.copy_ready_target_count > 0
        if prioritize_available:
            limit = min(limit, self._pending_expression_copy_demand(self._pool_readiness_counts()))
        rows = self._database.get_pool_candidates_needing_copy(
            limit=limit,
            xhs_self_nickname=self._xhs_self_nickname(),
            eligible_available_first=prioritize_available,
        )
        return self._rows_to_discovered(rows)

    @staticmethod
    def _exclude_temporally_stale_candidates_for_serve(
        candidates: list[DiscoveredContent],
    ) -> list[DiscoveredContent]:
        """Apply the shared hard gate to adapters that bypass canonical storage."""

        now = datetime.now(UTC)
        return [
            item
            for item in candidates
            if evaluate_temporal_eligibility(
                temporal_class=item.temporal_class,
                temporal_confidence=item.temporal_confidence,
                published_at=item.published_at,
                temporal_validity_mode=item.temporal_validity_mode,
                temporal_valid_until=item.temporal_valid_until,
                temporal_scope=item.temporal_scope,
                temporal_evidence=item.temporal_evidence,
                temporal_state=item.temporal_state,
                temporal_next_review_at=item.temporal_next_review_at,
                temporal_evaluated_at=item.temporal_evaluated_at,
                temporal_policy_version=item.temporal_policy_version,
                evidence_complete=item.temporal_evidence_complete,
                now=now,
            ).eligible
        ]

    def _exclude_recently_viewed(
        self,
        candidates: list[DiscoveredContent],
    ) -> list[DiscoveredContent]:
        get_seen = getattr(self._database, "get_seen_bvids", None)
        if not callable(get_seen):
            get_seen = self._database.get_recent_viewed_bvids
        viewed_bvids = get_seen()
        if not viewed_bvids:
            return candidates
        return [
            item
            for item in candidates
            if not seen_bvid_matches(item.bvid, item.source_platform, viewed_bvids)
        ]

    @staticmethod
    def _exclude_disliked_topic_candidates(
        candidates: list[DiscoveredContent],
        profile: SoulProfile,
    ) -> list[DiscoveredContent]:
        topics = getattr(getattr(profile, "preferences", None), "disliked_topics", []) or []
        safe, _ = partition_disliked_items(candidates, topics, fields=recommendation_dislike_fields)
        return safe

    @staticmethod
    def _exclude_disliked_topic_candidates_for_serve(
        candidates: list[DiscoveredContent],
        profile: SoulProfile,
    ) -> list[DiscoveredContent]:
        """Allow phrase-only matches if the entire serve window would be empty."""
        topics = getattr(getattr(profile, "preferences", None), "disliked_topics", []) or []
        safe, fuzzy = partition_disliked_items(
            candidates, topics, fields=recommendation_dislike_fields
        )
        if safe or not fuzzy:
            return safe

        logger.warning(
            "serve dislike fail-safe restored %d/%d candidate(s) after fuzzy "
            "disliked_topics matched the entire window; exact topic bans remain active",
            len(fuzzy),
            len(candidates),
        )
        return fuzzy

    @staticmethod
    def _matches_disliked_topic(
        item: DiscoveredContent,
        disliked_terms: list[str],
    ) -> bool:
        return recommendation_row_matches(recommendation_dislike_fields(item), disliked_terms)

    @staticmethod
    def _parse_tags(value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if not isinstance(value, str) or not value.strip():
            return []
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            return []
        if not isinstance(payload, list):
            return []
        return [str(item).strip() for item in payload if str(item).strip()]

    @staticmethod
    def _parse_source_metadata(value: object) -> dict[str, object]:
        """Decode a normalizer-owned source metadata object fail closed."""

        if isinstance(value, dict):
            return dict(value)
        if not isinstance(value, str) or not value.strip():
            return {}
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(payload) if isinstance(payload, dict) else {}

    @classmethod
    def _build_debug_summary(
        cls,
        candidates: list[DiscoveredContent],
        *,
        prev_bvids: frozenset[str] | None = None,
    ) -> dict[str, object]:
        """Build a content-diversity-focused debug payload for one batch.

        v0.3.31+: enriched to surface what really matters for "is this
        batch diverse" diagnosis:

        - ``unique_topics`` / ``unique_franchises``: total distinct
          values, not just top-5. The previous summary's top-5 hid
          tail diversity.
        - ``top_topic_share`` / ``top_style_share`` /
          ``top_franchise_share``: dominance ratio (max-bucket-count /
          total). >0.4 on any of these = "this batch's content is
          concentrated", <0.2 = "well-spread".
        - ``carryover_from_prev``: how many items in this batch also
          showed in the previous batch (when ``prev_bvids`` is given).
          Tells you if the recommender keeps re-serving the same content.
        - ``unique_titles_ratio``: distinct titles / count. <1.0 means
          the same title appears multiple times in one batch (data quality
          issue; same content cross-source).
        """
        n = len(candidates)
        if n == 0:
            return {"count": 0}

        style_counts = Counter(cls._style_token(item) or "unknown" for item in candidates)
        source_counts = Counter(
            cls._normalize_topic_token(item.source_strategy) or "unknown" for item in candidates
        )
        platform_counts = Counter(cls._platform_token(item) for item in candidates)

        # Topic group counts. v0.3.46+: when an item has no proper
        # ``topic_group`` / ``topic_key`` / tags (i.e. classify_pool_backlog
        # hasn't run yet), bucket it as ``"_unclassified_"`` rather than
        # leaning on ``_diversity_tokens()``'s title-prefix fallback —
        # otherwise the summary log would print fake-looking topics like
        # ``"165"``, ``"屎屎"`` or ``"三花"`` extracted from raw titles
        # before the LLM evaluator gets to assign a real category.
        # The bucketing path (used by the actual diversifier) keeps the
        # fallback so unclassified items don't all collapse into one
        # bucket — but the summary should not lie about what's there.
        topic_counts: Counter[str] = Counter()
        for item in candidates:
            primary = cls._normalize_topic_token(item.topic_group) or cls._normalize_topic_token(
                item.topic_key
            )
            if primary:
                topic_counts[primary] += 1
                continue
            tag_tokens = {
                cls._normalize_topic_token(tag)
                for tag in item.tags
                if cls._normalize_topic_token(tag)
            }
            if tag_tokens:
                topic_counts[sorted(tag_tokens)[0]] += 1
            else:
                topic_counts["_unclassified_"] += 1

        # Franchise key — exclude empty (non-IP-bearing content). This
        # is OUR guard against "5 different 原神 angle videos in one
        # batch" (same franchise, different topic_group).
        franchise_counts: Counter[str] = Counter(
            (getattr(item, "franchise_key", "") or "").strip().lower() for item in candidates
        )
        del franchise_counts[""]  # don't count non-franchise content

        # Carryover with previous batch — biggest "stale recommendations"
        # signal users complain about. Stored on the engine across calls.
        carryover = 0
        if prev_bvids is not None:
            carryover = sum(1 for item in candidates if item.bvid in prev_bvids)

        unique_titles = len({item.title.strip() for item in candidates if item.title})

        def _share(counts: Counter[str]) -> float:
            if not counts:
                return 0.0
            return round(counts.most_common(1)[0][1] / n, 3)

        return {
            "count": n,
            "platforms": dict(platform_counts.most_common()),
            "styles": dict(style_counts.most_common(5)),
            "sources": dict(source_counts.most_common(5)),
            "topics": dict(topic_counts.most_common(5)),
            # New v0.3.31 content-diversity fields
            "unique_topics": len(topic_counts),
            "unique_franchises": len(franchise_counts),
            "top_topic_share": _share(topic_counts),
            "top_style_share": _share(style_counts),
            "top_franchise_share": _share(franchise_counts),
            "top_franchise": (franchise_counts.most_common(1)[0][0] if franchise_counts else ""),
            "carryover_from_prev": carryover,
            "unique_titles_ratio": round(unique_titles / n, 3),
            "sample_titles": [item.title for item in candidates[:5]],
        }
