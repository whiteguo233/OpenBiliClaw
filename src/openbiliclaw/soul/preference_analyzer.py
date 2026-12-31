"""Preference layer analysis built on structured LLM extraction."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol, cast

from openbiliclaw.llm.base import (
    LLMProviderError,
    LLMResponse,
    is_llm_moderation_error,
    is_reasoning_budget_exhausted,
)
from openbiliclaw.llm.json_utils import (
    DEFAULT_STRUCTURED_MAX_TOKENS,
    extract_llm_json_object,
    finite_model_number,
    format_parse_failure,
    model_text,
    model_text_items,
    parse_llm_json_tolerant,
)
from openbiliclaw.llm.prompts import build_preference_analysis_prompt
from openbiliclaw.llm.service import LLMServiceError, is_llm_rate_limit_error
from openbiliclaw.llm.task_options import call_accepts_keyword, without_core_memory_kwargs
from openbiliclaw.soul.event_filters import (
    eligible_for_profile_history,
    filter_events_by_satisfaction,
)
from openbiliclaw.soul.event_prompt_views import (
    DIALOGUE_TITLE_CHARS,
    dialogue_excerpt,
    normalize_cognition_input_view,
    project_dialogue_evidence,
)
from openbiliclaw.soul.event_provenance import (
    CREATOR_SNAPSHOT_EVENT_TYPES,
    IMPORT_SOURCE_METADATA_KEY,
    INIT_RECENT_EVIDENCE_WINDOW,
    SNAPSHOT_METADATA_KEY,
    SNAPSHOT_TOTAL_METADATA_KEY,
    SOURCE_TIME_CLOCK_SKEW_TOLERANCE,
    TIME_QUALITY_METADATA_KEY,
    TIME_QUALITY_SOURCE,
    event_metadata,
    event_source_time,
    event_type_of,
    normalize_ledger_view,
    recent_init_evidence_time,
)
from openbiliclaw.soul.meta_usage import is_dialogue_source, looks_like_product_ops_topic
from openbiliclaw.soul.taxonomy import SupportsEmbed, resolve_category

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    # Observer invoked once per completed chunk with (done, total). Purely
    # observational — see _emit_progress: its failures never abort analysis.
    ProgressCallback = Callable[[int, int], Awaitable[None]]

logger = logging.getLogger(__name__)


# Stored disliked_topics are recency-ordered and capped so the list (and
# the preference-analysis prompt that echoes it back) stay bounded.
# The downstream prompt caps (_DISLIKED_TOPICS_CAP in discovery and the
# recommendation summary) equal this store cap, so every stored
# avoid-topic reaches LLM prompts; the stalest topics decay out past
# this when re-flagged entries keep bubbling to the front.
_DISLIKED_TOPICS_STORE_CAP = 128

DEFAULT_PREFERENCE_EVENT_CHUNK_SIZE = 200
# A partial chunk only returns at most 25 interests, three observations and two
# hypotheses. Giving every local-model chunk the global 16K structured-output
# ceiling can turn a malformed/non-terminating JSON response into many minutes
# of needless generation. Four thousand tokens comfortably fit this bounded
# schema; the unchunked path and final profile keep the larger shared budget.
PREFERENCE_CHUNK_MAX_TOKENS = 4096
# Some OpenAI-compatible reasoning models ignore the per-call request to turn
# thinking off and can spend the entire 4K chunk budget before emitting JSON.
# Retry that specific, observable finish_reason=length failure once with the
# normal structured-output ceiling; all other malformed output keeps the 4K
# guard that protects local models from unbounded generation.
PREFERENCE_REASONING_FALLBACK_MAX_TOKENS = DEFAULT_STRUCTURED_MAX_TOKENS
PREFERENCE_RATE_LIMIT_MAX_RETRIES = 2
PREFERENCE_RATE_LIMIT_RETRY_SECONDS = 65.0
# Fallback only when no registry concurrency is available. Explicit values are
# honored without a hard upper cap so users can push fan-out as high as their
# provider / local state permit.
MAX_CONCURRENT_PREFERENCE_CHUNKS = 16
INIT_COGNITION_CONTEXT_KEY = "_init_cognition_context"
_INIT_AWARENESS_CANDIDATES_CAP = 12
_INIT_INSIGHT_CANDIDATES_CAP = 8

_COMPACT_METADATA_KEYS = frozenset(
    {
        "source_platform",
        "up_name",
        "author",
        "bvid",
        "aid",
        "content_id",
        "folder",
        "duration",
        "watch_seconds",
        "video_duration_seconds",
        "feedback_type",
        "feedback_note",
        "reaction",
        "signal_strength",
        # Retraction discount flag (Phase 0): kept so the budget-overflow /
        # refusal-retry compact path still surfaces the undo + folded strength.
        "retracted",
        # Comment / danmaku text (Phase 2/3): the user's own first-person
        # interest expression must survive the compact path, not just the
        # whole-batch JSON dump.
        "comment_text",
        "comment_kind",
    }
)

# Keep the target of a short answer together with the user's own words.
_COMPACT_DIALOGUE_KEYS = _COMPACT_METADATA_KEYS | {
    "user_message",
    "context_title",
    "reply_to_turn_id",
    "anchor_kind",
    "anchor_ref",
    "anchor_generation",
}

# Legal enum values for style fields. LLMs sometimes dump placeholders like
# "unknown" that schema-defy these; those get coerced to "" so UIs fall back
# to their "still observing" copy instead of rendering the garbage verbatim.
_LEGAL_DURATIONS = frozenset({"short", "medium", "long", ""})
_LEGAL_PACES = frozenset({"fast", "moderate", "slow", ""})
_STYLE_TASTE_FIELDS = ("quality_sensitivity", "humor_preference", "depth_preference")
# Case-insensitive placeholders the LLM emits when it has no signal. Treated as
# absent for text fields so downstream fallback copy applies.
_UNKNOWN_PLACEHOLDERS = frozenset({"unknown", "none", "n/a", "未知"})


class SupportsCoreMemoryTask(Protocol):
    async def complete_structured_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        history: list[dict[str, str]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        caller: str = "",
        inject_core_memory: bool = True,
    ) -> LLMResponse: ...


class PreferenceAnalysisError(Exception):
    """Raised when preference extraction fails or returns invalid data."""


_SPECULATIVE_INTERESTS_MERGE_CAP = 20
_LIFECYCLE_INTEREST_FIELDS = ("state", "evidence_count", "last_evidence_at", "parent_topic")


class _NormalizedPreference(dict[str, object]):
    """Normalized preference dict carrying explicit-field provenance for merge."""

    explicit_style_fields: frozenset[str]
    explicit_context_fields: frozenset[str]
    explicit_openness: bool

    def __init__(
        self,
        data: dict[str, object],
        *,
        explicit_style_fields: frozenset[str],
        explicit_context_fields: frozenset[str],
        explicit_openness: bool,
    ) -> None:
        super().__init__(data)
        self.explicit_style_fields = explicit_style_fields
        self.explicit_context_fields = explicit_context_fields
        self.explicit_openness = explicit_openness


@dataclass(frozen=True)
class _PreferenceInputs:
    """Only evidence may reach the model. Raw dialogue sizes guard seed admission."""

    evidence: list[dict[str, object]]
    seed_budget: list[dict[str, object]]


@dataclass
class PreferenceAnalyzer:
    """Analyze recent events into a structured preference profile."""

    registry: SupportsCoreMemoryTask
    decay_factor_per_week: float = 0.9
    min_interest_weight: float = 0.05
    # EMA blend: 0.3 * latest batch + 0.7 * prior mix. Chosen so one-off
    # cross-platform batches don't erase long-running bilibili history.
    source_mix_blend_alpha: float = 0.3
    # v0.3.x event-satisfaction signal: when True, drop passive negative
    # events such as quick-exit before building the LLM prompt. Explicit
    # dislike feedback is retained as negative evidence so the analyzer can
    # update disliked_topics without mistaking that title for a positive
    # interest.
    satisfaction_filter_enabled: bool = True
    embedding_service: SupportsEmbed | None = None
    max_prompt_chars: int = 24_000
    compact_title_chars: int = 180
    compact_context_chars: int = 600
    compact_metadata_value_chars: int = 300
    cognition_prompt_view: str = "legacy"

    def __post_init__(self) -> None:
        if not hasattr(self.registry, "complete_structured_task"):
            raise TypeError(
                "PreferenceAnalyzer requires a service with complete_structured_task()."
            )
        self.cognition_prompt_view = normalize_cognition_input_view(self.cognition_prompt_view)

    @staticmethod
    async def _emit_progress(callback: ProgressCallback | None, done: int, total: int) -> None:
        """Fire a progress observer, swallowing any error at WARNING.

        The observer only watches chunk completion — it must never abort the
        analysis (init-progress spec invariant 4 / pitfall "will this failure
        be swallowed").
        """
        if callback is None:
            return
        try:
            await callback(done, total)
        except Exception:
            logger.warning("preference progress_callback raised; ignoring", exc_info=True)

    async def analyze_events(
        self,
        *,
        events: list[dict[str, object]],
        existing_preference: dict[str, object],
        event_chunk_size: int = 0,
        progress_callback: ProgressCallback | None = None,
        awareness_notes: list[dict[str, object]] | None = None,
        active_insights: list[dict[str, object]] | None = None,
        llm_concurrency: int | None = None,
        ground_init_awareness: bool = False,
        archive_historical_interests: bool = False,
    ) -> dict[str, object]:
        """Run structured extraction and merge the result with existing preference state.

        When ``event_chunk_size`` > 0 and the event list reaches that size,
        the input is split into chunks of at most ``event_chunk_size`` events
        and each chunk is analysed concurrently in a separate LLM call. Partial
        preferences from each chunk are then folded into ``existing_preference``
        via the regular ``merge_preferences`` path, preserving weighted
        interest merging and cognitive-style union. Use this for
        latency-sensitive flows (e.g. init bootstrap with hundreds of
        historical events) where a single max-thinking call on the whole batch
        would block for minutes.
        """
        inputs = self._select_inputs(events, estimate_seed=bool(existing_preference))
        events = inputs.evidence
        if not events:
            # No new behavior to explain. Keep the stored state isolated
            # from downstream mutation and never re-emit old init drafts.
            retained = deepcopy(
                {k: v for k, v in existing_preference.items() if k != INIT_COGNITION_CONTEXT_KEY}
            )
            await self._emit_progress(progress_callback, 1, 1)
            return retained
        now_reference = datetime.now(UTC)
        awareness_reference: datetime | None = (
            now_reference if ground_init_awareness or archive_historical_interests else None
        )
        # Daily syncs (including SoulEngine.analyze_events fallback paths where
        # ground_init_awareness=True and archive_historical_interests=False) can
        # import years-old follows whose rows were written just now. Evaluate
        # import provenance in a single pass whenever full historical-init
        # archival is not already active.
        import_reference: datetime | None = None if archive_historical_interests else now_reference
        historical_import_guard = False
        if archive_historical_interests:
            partition_keys = {
                0 if recent_init_evidence_time(event, now_reference) is not None else 2
                for event in events
            }
        else:
            partition_keys = set()
            for event in events:
                if self._is_historical_import_evidence(event, now_reference):
                    historical_import_guard = True
                    partition_keys.add(2)
                elif awareness_reference is not None:
                    partition_keys.add(
                        0
                        if recent_init_evidence_time(event, awareness_reference) is not None
                        else 1
                    )
                else:
                    partition_keys.add(0)
        # Never let a mixed historical/recent or grounded/ungrounded prompt
        # produce a live/recent draft with no way to tell which row supported
        # it. Split at the provenance boundary even when it fits in one call.
        mixed_awareness_window = len(partition_keys) > 1
        # A shorter dialogue must not reintroduce the entire stored preference
        # at either cutover. Only charge the old size for deciding whether the
        # seed fits. The independent planner and every send use actual evidence.
        if mixed_awareness_window or (
            event_chunk_size > 0 and len(inputs.seed_budget) >= event_chunk_size
        ):
            planned_chunks = self._plan_fitting_independent_chunks(
                events=events,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                max_chunk_size=event_chunk_size,
                recent_reference=awareness_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
            return await self._analyze_events_chunked(
                events=events,
                existing_preference=existing_preference,
                chunk_size=event_chunk_size,
                planned_chunks=planned_chunks,
                progress_callback=progress_callback,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                llm_concurrency=llm_concurrency,
                recent_reference=awareness_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )

        whole_batch_historical = self._merges_as_historical_init(
            events,
            awareness_reference,
            import_reference=import_reference,
            archive_historical_interests=archive_historical_interests,
            historical_import_guard=historical_import_guard,
        )
        whole_batch_events = self._prepare_chunk_events_for_prompt(
            inputs.seed_budget,
            is_historical_merge=whole_batch_historical,
            archive_historical_interests=archive_historical_interests,
            import_reference=import_reference,
        )
        whole_batch_prompt = build_preference_analysis_prompt(
            events=whole_batch_events,
            existing_preference=existing_preference,
            awareness_notes=awareness_notes,
            active_insights=active_insights,
            input_view=self.cognition_prompt_view,
        )
        prompt_chars = self._prompt_char_count(whole_batch_prompt)
        should_chunk_by_budget = self.max_prompt_chars > 0 and prompt_chars > self.max_prompt_chars
        if should_chunk_by_budget:
            planned_chunks = self._plan_fitting_independent_chunks(
                events=events,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                recent_reference=awareness_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
            return await self._analyze_events_chunked(
                events=events,
                existing_preference=existing_preference,
                chunk_size=max((len(chunk) for chunk in planned_chunks), default=1),
                planned_chunks=planned_chunks,
                progress_callback=progress_callback,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                llm_concurrency=llm_concurrency,
                recent_reference=awareness_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
        result = await self._analyze_events_single(
            events=events,
            existing_preference=existing_preference,
            awareness_notes=awareness_notes,
            active_insights=active_insights,
            recent_reference=awareness_reference,
            import_reference=import_reference,
            archive_historical_interests=archive_historical_interests,
            historical_import_guard=historical_import_guard,
        )
        # Un-chunked path has a single natural completion point.
        await self._emit_progress(progress_callback, 1, 1)
        return result

    def planned_batch_count(
        self,
        events: list[dict[str, Any]],
        *,
        event_chunk_size: int,
        ground_init_awareness: bool = False,
    ) -> int:
        """Count prompt-sized init batches for progress and wall-clock budgets.

        Uses the same filtering and empty preference seed as independent init
        chunks. Individually oversized events remain one recoverable work unit.
        """
        filtered = self._maybe_filter_events(events)
        return max(
            1,
            len(
                self._plan_fitting_independent_chunks(
                    events=filtered,
                    awareness_notes=None,
                    active_insights=None,
                    max_chunk_size=event_chunk_size,
                    recent_reference=datetime.now(UTC) if ground_init_awareness else None,
                )
            ),
        )

    def _is_historical_import_evidence(self, event: dict[str, object], reference: datetime) -> bool:
        """Whether provenance marks a daily row as old/imported, not live evidence.

        Only rows carrying import/snapshot provenance enter this gate; live
        collector or manual events (including undated live follows) keep the
        existing normal merge path. Among imported rows:

        - A trusted source interaction time inside
          ``[reference - INIT_RECENT_EVIDENCE_WINDOW,
          reference + SOURCE_TIME_CLOCK_SKEW_TOLERANCE]`` remains live evidence.
        - A source time outside that window (older than 90 days or far in the
          future beyond clock-skew tolerance) is historical background.
        - Undated rows or rows with non-source ``time_quality`` (``ingest`` /
          ``snapshot``) are treated as historical only when they are inventory
          or snapshot imports (explicit ``snapshot=True`` / ``snapshot_total``,
          ``import_source``, or imported ``follow`` / ``subscribe`` /
          ``subscription``). Incremental non-snapshot ``like`` / ``favorite`` /
          ``view`` deltas without platform timestamps (such as X
          ``account_sync`` likes/bookmarks) remain live evidence.
        """
        metadata = event_metadata(event)
        source = str(metadata.get("source") or "").strip().lower()
        namespace = str(metadata.get("event_namespace") or "").strip().lower()
        explicit_snapshot = (
            metadata.get(SNAPSHOT_METADATA_KEY) is True or SNAPSHOT_TOTAL_METADATA_KEY in metadata
        )
        has_import_source = bool(str(metadata.get(IMPORT_SOURCE_METADATA_KEY) or "").strip())
        has_import_provenance = (
            explicit_snapshot
            or has_import_source
            or source == "account_sync"
            or namespace in {"import", "source_import"}
        )
        if not has_import_provenance:
            return False
        quality = str(metadata.get(TIME_QUALITY_METADATA_KEY) or "").strip().lower()
        when = event_source_time(event)
        if when is None or quality not in ("", TIME_QUALITY_SOURCE):
            return (
                explicit_snapshot
                or has_import_source
                or event_type_of(event) in CREATOR_SNAPSHOT_EVENT_TYPES
            )
        return (
            when > reference + SOURCE_TIME_CLOCK_SKEW_TOLERANCE
            or when < reference - INIT_RECENT_EVIDENCE_WINDOW
        )

    def _evidence_partition_key(
        self,
        event: dict[str, object],
        *,
        awareness_reference: datetime | None,
        archive_historical_interests: bool,
        import_reference: datetime | None,
        historical_import_guard: bool,
    ) -> int:
        """Partition events so live/historical and grounded/ungrounded rows never mix."""
        if archive_historical_interests and awareness_reference is not None:
            return 0 if recent_init_evidence_time(event, awareness_reference) is not None else 2
        if historical_import_guard and import_reference is not None:
            if self._is_historical_import_evidence(event, import_reference):
                return 2
            if awareness_reference is not None:
                return 0 if recent_init_evidence_time(event, awareness_reference) is not None else 1
            return 0
        if awareness_reference is not None:
            return 0 if recent_init_evidence_time(event, awareness_reference) is not None else 1
        return 0

    def _prepare_chunk_events_for_prompt(
        self,
        chunk: list[dict[str, object]],
        *,
        is_historical_merge: bool,
        archive_historical_interests: bool,
        import_reference: datetime | None,
    ) -> list[dict[str, object]]:
        """Keep recent follow rows in live chunks from collapsing as old inventory.

        First-time ``account_sync`` stamps ``snapshot=True`` on every follow in
        the initial fetch, including creators followed days ago. Once daily
        provenance partitioning routes genuinely old follows into historical
        chunks, any remaining recent follows in a live chunk are genuine recent
        actions and must not be collapsed into an "账号导入存量 ... 不是最近发生的
        行为" inventory row inside the live prompt. Caller-owned event dicts are
        never mutated.
        """
        if archive_historical_interests or is_historical_merge or import_reference is None:
            return chunk
        projected: list[dict[str, object]] = []
        for event in chunk:
            metadata = event_metadata(event)
            if (
                event_type_of(event) in CREATOR_SNAPSHOT_EVENT_TYPES
                and SNAPSHOT_TOTAL_METADATA_KEY not in metadata
                and (
                    metadata.get(SNAPSHOT_METADATA_KEY) is True
                    or bool(str(metadata.get(IMPORT_SOURCE_METADATA_KEY) or "").strip())
                )
                and not self._is_historical_import_evidence(event, import_reference)
            ):
                cleaned_meta = dict(metadata)
                cleaned_meta.pop(SNAPSHOT_METADATA_KEY, None)
                cleaned_meta.pop(IMPORT_SOURCE_METADATA_KEY, None)
                projected.append({**event, "metadata": cleaned_meta})
            else:
                projected.append(event)
        return projected

    def _historical_init_evidence(
        self,
        evidence: list[dict[str, object]],
        reference: datetime | None,
        *,
        import_guard: bool = False,
    ) -> bool:
        if reference is None:
            return False
        if import_guard:
            return bool(evidence) and all(
                self._is_historical_import_evidence(row, reference) for row in evidence
            )
        # Init already partitions batches at this boundary. For compacted
        # retries use the original evidence, not the synthetic prompt row.
        return not (evidence and all(recent_init_evidence_time(row, reference) for row in evidence))

    def _merges_as_historical_init(
        self,
        evidence: list[dict[str, object]],
        reference: datetime | None,
        *,
        import_reference: datetime | None = None,
        archive_historical_interests: bool,
        historical_import_guard: bool,
    ) -> bool:
        if archive_historical_interests:
            return self._historical_init_evidence(evidence, reference)
        if historical_import_guard:
            effective_ref = import_reference if import_reference is not None else reference
            return self._historical_init_evidence(evidence, effective_ref, import_guard=True)
        return False

    def _ground_init_awareness(
        self,
        raw: dict[str, object],
        evidence: list[dict[str, object]],
        reference: datetime | None,
    ) -> dict[str, object]:
        if reference is None:
            return raw
        times = [recent_init_evidence_time(event, reference) for event in evidence]
        dated = [when for when in times if when is not None]
        grounded = dict(raw)
        # A model date cannot turn old, undated, snapshot, or future evidence
        # into a recent observation. Insights and long-term preference inputs
        # are not discarded by this gate.
        grounded.pop("awareness_candidates", None)
        if dated and len(dated) == len(times):
            anchor = max(dated).date().isoformat()
            grounded["awareness_candidates"] = [
                {**item, "date": anchor}
                for item in self._as_list(raw.get("awareness_candidates"))
                if isinstance(item, dict)
            ]
        return grounded

    def _maybe_filter_events(
        self,
        events: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        """Select unseeded evidence for progress estimates and Phase 3 replay cohorts."""
        return self._select_inputs(events, estimate_seed=False).evidence

    def _select_inputs(
        self,
        events: list[dict[str, object]],
        *,
        estimate_seed: bool,
    ) -> _PreferenceInputs:
        """Filter once before planning, merging and counting live evidence.

        Keep neutral, unclassified and explicit negative actions. UI receipts
        and hypothesis verdicts never influence either prompt budget. Only
        dialogue that passes satisfaction filtering can reserve seed space.
        """
        evidence: list[dict[str, object]] = []
        seed_budget: list[dict[str, object]] = []
        dropped = 0
        for event in events:
            eligible = eligible_for_profile_history(event)
            if not eligible and not (estimate_seed and event_type_of(event) == "dialogue"):
                continue
            if self.satisfaction_filter_enabled and not self._keeps_event_under_satisfaction_filter(
                event
            ):
                dropped += 1
                continue
            if estimate_seed:
                seed_budget.append(event)
            if eligible:
                evidence.append(project_dialogue_evidence(event))
        if dropped:
            logger.info(
                "satisfaction_filter dropped %d/%d events before preference analysis",
                dropped,
                dropped + (len(seed_budget) if estimate_seed else len(evidence)),
            )
        return _PreferenceInputs(evidence, seed_budget if estimate_seed else evidence)

    @staticmethod
    def _keeps_event_under_satisfaction_filter(event: dict[str, object]) -> bool:
        if event in filter_events_by_satisfaction(
            [event], modes=frozenset({"positive", "neutral", "unknown"})
        ):
            return True
        return PreferenceAnalyzer._is_explicit_negative_feedback(event)

    @staticmethod
    def _parse_metadata_dict(raw_metadata: object) -> dict[str, object]:
        if isinstance(raw_metadata, dict):
            return raw_metadata
        if isinstance(raw_metadata, str) and raw_metadata.strip():
            try:
                parsed = json.loads(raw_metadata)
            except json.JSONDecodeError:
                return {}
            if isinstance(parsed, dict):
                return parsed
        return {}

    @staticmethod
    def _is_explicit_negative_feedback(event: dict[str, object]) -> bool:
        event_type = str(event.get("event_type") or event.get("type") or "").strip().lower()
        metadata = PreferenceAnalyzer._parse_metadata_dict(event.get("metadata"))
        feedback_type = str(metadata.get("feedback_type") or "").strip().lower()
        reaction = str(metadata.get("reaction") or "").strip().lower()
        return event_type in {"feedback", "dislike"} and (
            feedback_type == "dislike" or reaction == "thumbs_down" or event_type == "dislike"
        )

    async def _analyze_events_single(
        self,
        *,
        events: list[dict[str, object]],
        existing_preference: dict[str, object],
        awareness_notes: list[dict[str, object]] | None = None,
        active_insights: list[dict[str, object]] | None = None,
        recent_reference: datetime | None = None,
        import_reference: datetime | None = None,
        archive_historical_interests: bool = False,
        historical_import_guard: bool = False,
    ) -> dict[str, object]:
        is_historical_merge = self._merges_as_historical_init(
            events,
            recent_reference,
            import_reference=import_reference,
            archive_historical_interests=archive_historical_interests,
            historical_import_guard=historical_import_guard,
        )
        prompt_events = self._prepare_chunk_events_for_prompt(
            events,
            is_historical_merge=is_historical_merge,
            archive_historical_interests=archive_historical_interests,
            import_reference=import_reference,
        )
        messages = build_preference_analysis_prompt(
            events=prompt_events,
            existing_preference=existing_preference,
            awareness_notes=awareness_notes,
            active_insights=active_insights,
            input_view=self.cognition_prompt_view,
        )
        try:
            response = await self._complete_cacheable_preference_task(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=DEFAULT_STRUCTURED_MAX_TOKENS,
                caller="soul.preference",
            )
        except (LLMProviderError, LLMServiceError) as exc:
            free_transient = self._is_free_transient_error(exc)
            if (
                self._is_context_overflow_error(exc)
                or free_transient
                or is_llm_moderation_error(exc)
            ):
                logger.warning(
                    "preference analysis needs smaller independent requests; "
                    "falling back to chunked isolation: events=%d error=%s",
                    len(events),
                    exc,
                )
                if len(events) > 0:
                    return await self._analyze_events_chunked(
                        events=events,
                        existing_preference=existing_preference,
                        chunk_size=max(1, len(events) // 2),
                        awareness_notes=awareness_notes,
                        active_insights=active_insights,
                        transient_recovery=not free_transient,
                        llm_concurrency=1 if free_transient else None,
                        recent_reference=recent_reference,
                        import_reference=import_reference,
                        archive_historical_interests=archive_historical_interests,
                        historical_import_guard=historical_import_guard,
                    )
            raise PreferenceAnalysisError(str(exc)) from exc

        raw_preference = self._parse_response(response.content)
        normalized = await self._normalize_and_resolve(raw_preference)
        merged = self.merge_preferences(
            existing_preference,
            normalized,
            now=datetime.now(),
            historical_init=is_historical_merge,
        )
        init_cognition = self._extract_init_cognition_context(
            self._ground_init_awareness(raw_preference, events, recent_reference)
        )
        if init_cognition:
            merged[INIT_COGNITION_CONTEXT_KEY] = init_cognition
        merged["source_platform_mix"] = self._merge_source_mix(
            existing_preference.get("source_platform_mix"),
            {} if is_historical_merge else self.compute_source_platform_mix(events),
        )
        # Preserve cognitive_style from LLM output (not modeled in PreferenceLayer),
        # but never let a historical-only background batch overwrite live style.
        raw_cs = None if is_historical_merge else raw_preference.get("cognitive_style")
        if isinstance(raw_cs, list):
            merged["cognitive_style"] = [str(s) for s in raw_cs if s]
        elif "cognitive_style" not in merged:
            existing_cs = existing_preference.get("cognitive_style")
            if isinstance(existing_cs, list):
                merged["cognitive_style"] = existing_cs
        return merged

    async def _complete_cacheable_preference_task(
        self,
        *,
        system_instruction: str,
        user_input: str,
        max_tokens: int,
        caller: str,
        reasoning_effort: str | None = None,
    ) -> LLMResponse:
        """Run preference extraction without dynamic core-memory system suffixes."""
        kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "user_input": user_input,
            "max_tokens": max_tokens,
            "caller": caller,
        }
        complete = cast("Any", self.registry.complete_structured_task)
        kwargs.update(without_core_memory_kwargs(complete))
        from openbiliclaw.llm.sponsored_adapter import uses_sponsored_route

        free_route = uses_sponsored_route(self.registry, caller)
        if free_route:
            kwargs["max_tokens"] = min(max_tokens, PREFERENCE_CHUNK_MAX_TOKENS)
        if reasoning_effort is None and free_route:
            # Bounded extraction does not need the SDK's implicit 8B thinking.
            # November 8 live init: even 25-row chunks took 30–180+ seconds.
            reasoning_effort = ""
        if reasoning_effort is not None and call_accepts_keyword(complete, "reasoning_effort"):
            kwargs["reasoning_effort"] = reasoning_effort
        return cast("LLMResponse", await complete(**kwargs))

    def _prompt_char_count(self, messages: list[dict[str, str]]) -> int:
        return sum(len(message.get("content", "")) for message in messages)

    def _prompt_fits_budget(self, messages: list[dict[str, str]]) -> bool:
        return (
            self.max_prompt_chars <= 0 or self._prompt_char_count(messages) <= self.max_prompt_chars
        )

    def _largest_fitting_independent_chunk_size(
        self,
        *,
        events: list[dict[str, object]],
        awareness_notes: list[dict[str, object]] | None,
        active_insights: list[dict[str, object]] | None,
    ) -> int:
        """Return the largest prefix that fits the actual independent-call shape.

        Automatic budget fallback ultimately sends chunks with an empty
        ``existing_preference`` and merges their outputs into the stored
        preference locally. Estimating chunk size from the oversized whole
        prompt therefore over-counted the stored preference on every chunk and
        could turn one fitting independent call into several needless calls.
        Prompt size is monotonic for event prefixes, so a deterministic binary
        search finds the largest fitting prefix in O(log n) renders.
        """
        if not events:
            return 1
        if self.max_prompt_chars <= 0:
            return len(events)

        def _prefix_fits(event_count: int) -> bool:
            messages = build_preference_analysis_prompt(
                events=events[:event_count],
                existing_preference={},
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                input_view=self.cognition_prompt_view,
            )
            return self._prompt_fits_budget(messages)

        if _prefix_fits(len(events)):
            return len(events)
        if not _prefix_fits(1):
            # The resilient chunk path owns single-event compaction/skipping.
            return 1

        low = 1
        high = len(events) - 1
        while low < high:
            midpoint = (low + high + 1) // 2
            if _prefix_fits(midpoint):
                low = midpoint
            else:
                high = midpoint - 1
        return low

    def _plan_fitting_independent_chunks(
        self,
        *,
        events: list[dict[str, object]],
        awareness_notes: list[dict[str, object]] | None,
        active_insights: list[dict[str, object]] | None,
        max_chunk_size: int = 0,
        recent_reference: datetime | None = None,
        import_reference: datetime | None = None,
        archive_historical_interests: bool = False,
        historical_import_guard: bool = False,
        _prompt_events_override: list[dict[str, object]] | None = None,
    ) -> list[list[dict[str, object]]]:
        """Greedily pack each automatic chunk against its exact prompt shape.

        Event payload sizes can be highly skewed. Reusing the first prefix's
        width for the whole batch makes a later large event trigger recursive
        splitting and can strand adjacent small events in separate calls. A
        fresh largest-prefix search at each offset keeps every multi-event
        top-level chunk within budget and leaves only an individually oversized
        event to the existing compaction recovery path.
        """
        if recent_reference is not None or (
            historical_import_guard and import_reference is not None
        ):
            buckets: dict[int, list[dict[str, object]]] = {0: [], 1: [], 2: []}
            for event in events:
                key = self._evidence_partition_key(
                    event,
                    awareness_reference=recent_reference,
                    archive_historical_interests=archive_historical_interests,
                    import_reference=import_reference,
                    historical_import_guard=historical_import_guard,
                )
                buckets[key].append(event)
            planned: list[list[dict[str, object]]] = []
            for bucket_id in (0, 1, 2):
                evidence = buckets[bucket_id]
                if not evidence:
                    continue
                prompt_override = self._prepare_chunk_events_for_prompt(
                    evidence,
                    is_historical_merge=(bucket_id == 2),
                    archive_historical_interests=archive_historical_interests,
                    import_reference=import_reference,
                )
                planned.extend(
                    self._plan_fitting_independent_chunks(
                        events=evidence,
                        awareness_notes=awareness_notes,
                        active_insights=active_insights,
                        max_chunk_size=max_chunk_size,
                        _prompt_events_override=prompt_override,
                    )
                )
            return planned
        prompt_events = _prompt_events_override if _prompt_events_override is not None else events
        chunks: list[list[dict[str, object]]] = []
        offset = 0
        while offset < len(events):
            end = offset + max_chunk_size if max_chunk_size > 0 else len(events)
            remaining = events[offset:end]
            remaining_prompt = prompt_events[offset:end]
            chunk_size = self._largest_fitting_independent_chunk_size(
                events=remaining_prompt,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
            )
            chunk = remaining[: max(1, chunk_size)]
            chunks.append(chunk)
            offset += len(chunk)
        return chunks

    @staticmethod
    def _is_free_transient_error(exc: BaseException) -> bool:
        from openbiliclaw.llm.base import classify_llm_failure_kind
        from openbiliclaw.llm.sponsored_errors import (
            SponsoredUnavailableError,
            SponsoredUpstreamError,
            find_sponsored_error,
        )

        error = find_sponsored_error(exc)
        if not isinstance(error, (SponsoredUnavailableError, SponsoredUpstreamError)):
            return False
        if classify_llm_failure_kind(exc) == "timeout":
            return True
        # The live Nov 8 run exhausted Rust's bounded HTTP retries on a TLS
        # peer disconnect. Recover extraction once with smaller inputs, but
        # do not mistake certificate/config/response errors for transient I/O.
        message = str(error).lower()
        return (
            isinstance(error, SponsoredUpstreamError)
            and message.startswith("transport error:")
            and any(
                marker in message
                for marker in (
                    "peer closed connection",
                    "connection reset",
                    "connection aborted",
                    "unexpected eof",
                    "broken pipe",
                )
            )
        )

    @staticmethod
    def _is_context_overflow_error(exc: BaseException) -> bool:
        from openbiliclaw.llm.sponsored_errors import (
            SponsoredRequestTooLargeError,
            find_sponsored_error,
        )

        if isinstance(find_sponsored_error(exc), SponsoredRequestTooLargeError):
            return True
        text = str(exc).lower()
        markers = (
            "context length",
            "maximum context",
            "n_ctx",
            "n_keep",
            "tokens to keep",
            "prompt is too long",
            "input is too long",
        )
        return any(marker in text for marker in markers)

    def _compact_event_for_prompt(self, event: dict[str, object]) -> dict[str, object]:
        # Correct imported rows before the compact allowlist drops their provenance.
        event = normalize_ledger_view(event)
        compact: dict[str, object] = {}
        for key in (
            "event_type",
            "type",
            "created_at",
            "inferred_satisfaction",
            "satisfaction_reason",
        ):
            value = event.get(key)
            if value not in (None, ""):
                compact[key] = value

        title = event.get("title")
        if title not in (None, ""):
            compact["title"] = self._truncate_for_prompt(title, self.compact_title_chars)

        context = event.get("context")
        if context not in (None, ""):
            compact["context"] = self._truncate_for_prompt(context, self.compact_context_chars)

        url = event.get("url")
        if url not in (None, ""):
            compact["url"] = self._truncate_for_prompt(url, self.compact_metadata_value_chars)

        # SQLite returns JSON text for feedback, retractions and authored
        # comments too. Apply the same allowlist as for a newly captured row.
        metadata = event_metadata(event)
        if metadata:
            compact_metadata: dict[str, object] = {}
            message = metadata.get("user_message")
            keys = _COMPACT_METADATA_KEYS
            if event_type_of(event) == "dialogue" and isinstance(message, str) and message.strip():
                keys = _COMPACT_DIALOGUE_KEYS
            for key in sorted(keys):
                value = metadata.get(key)
                if value in (None, ""):
                    continue
                if key in {"user_message", "feedback_note"} and isinstance(value, str):
                    compact_metadata[key] = dialogue_excerpt(
                        value.strip(), self.compact_metadata_value_chars
                    )
                elif isinstance(value, str):
                    compact_metadata[key] = self._truncate_for_prompt(
                        value,
                        self.compact_metadata_value_chars,
                    )
                elif isinstance(value, bool | int | float):
                    compact_metadata[key] = value
            statement = compact_metadata.get("user_message")
            if (
                isinstance(statement, str)
                and isinstance(message, str)
                and title == message[:DIALOGUE_TITLE_CHARS]
                and statement.startswith(message[:DIALOGUE_TITLE_CHARS])
            ):
                # The generated dialogue title is the first 60 characters.
                # Retain any independent title or part absent from the excerpt.
                compact.pop("title", None)
            if compact_metadata:
                compact["metadata"] = compact_metadata
        return compact

    def _safe_compact_event_for_invalid_json_retry(
        self,
        event: dict[str, object],
    ) -> dict[str, object]:
        """Build a lower-risk prompt event for retrying model refusals.

        Long natural-language page context can trigger provider safety refusals
        even though preference extraction is benign. Keep the bounded user
        statement and source fields, excluding the page body.
        """
        compact = self._compact_event_for_prompt(event)
        compact.pop("context", None)
        return compact

    @staticmethod
    def _truncate_for_prompt(value: object, max_chars: int) -> str:
        if max_chars <= 0:
            return ""
        text = str(value or "").strip()
        if len(text) <= max_chars:
            return text
        if max_chars <= 3:
            return text[:max_chars]
        return text[: max_chars - 3].rstrip() + "..."

    async def _analyze_events_chunked(
        self,
        *,
        events: list[dict[str, object]],
        existing_preference: dict[str, object],
        chunk_size: int,
        planned_chunks: list[list[dict[str, object]]] | None = None,
        progress_callback: ProgressCallback | None = None,
        awareness_notes: list[dict[str, object]] | None = None,
        active_insights: list[dict[str, object]] | None = None,
        llm_concurrency: int | None = None,
        transient_recovery: bool = True,
        recent_reference: datetime | None = None,
        import_reference: datetime | None = None,
        archive_historical_interests: bool = False,
        historical_import_guard: bool = False,
    ) -> dict[str, object]:
        """Split events into bounded concurrent chunk batches, then fold."""
        import asyncio as _asyncio

        chunk_size = max(1, chunk_size)
        if planned_chunks is not None:
            chunks = planned_chunks
        elif recent_reference is not None or (
            historical_import_guard and import_reference is not None
        ):
            chunks = self._plan_fitting_independent_chunks(
                events=events,
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                max_chunk_size=chunk_size,
                recent_reference=recent_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
        else:
            chunks = [events[i : i + chunk_size] for i in range(0, len(events), chunk_size)]
        logger.info(
            "analyze_events chunked: total_events=%d chunks=%d max_chunk_size=%d",
            len(events),
            len(chunks),
            chunk_size,
        )

        # Each chunk is analysed against an empty seed so the LLM calls
        # are truly independent — we don't want one chunk's partial
        # state to leak into another's prompt. The final merge step
        # below folds each chunk's normalized output into the real
        # ``existing_preference`` using merge_preferences, which already
        # handles weighted interest aggregation across calls.
        async def _run_chunk_once(
            chunk: list[dict[str, object]],
            *,
            original_evidence: list[dict[str, object]] | None = None,
        ) -> tuple[dict[str, object], dict[str, object], bool]:
            evidence = original_evidence if original_evidence is not None else chunk
            is_historical_merge = self._merges_as_historical_init(
                evidence,
                recent_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
            prompt_chunk = (
                chunk
                if original_evidence is not None
                else self._prepare_chunk_events_for_prompt(
                    chunk,
                    is_historical_merge=is_historical_merge,
                    archive_historical_interests=archive_historical_interests,
                    import_reference=import_reference,
                )
            )
            messages = build_preference_analysis_prompt(
                events=prompt_chunk,
                existing_preference={},
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                input_view=self.cognition_prompt_view,
            )
            response: LLMResponse | None = None
            max_tokens = PREFERENCE_CHUNK_MAX_TOKENS
            rate_limit_retries = 0
            reasoning_budget_retried = False
            while True:
                try:
                    response = await self._complete_cacheable_preference_task(
                        system_instruction=messages[0]["content"],
                        user_input=messages[1]["content"],
                        max_tokens=max_tokens,
                        caller="soul.preference.chunk",
                        # Preference extraction is a bounded JSON classify task;
                        # provider reasoning can add thousands of invisible
                        # tokens, latency and TPM pressure without improving the
                        # schema. Final profile prose keeps provider defaults.
                        reasoning_effort=None,
                    )
                    break
                except (LLMProviderError, LLMServiceError) as exc:
                    if (
                        is_reasoning_budget_exhausted(exc)
                        and not reasoning_budget_retried
                        and max_tokens < PREFERENCE_REASONING_FALLBACK_MAX_TOKENS
                    ):
                        reasoning_budget_retried = True
                        max_tokens = PREFERENCE_REASONING_FALLBACK_MAX_TOKENS
                        logger.warning(
                            "preference chunk reasoning exhausted %d-token budget; "
                            "retrying once with %d tokens",
                            PREFERENCE_CHUNK_MAX_TOKENS,
                            max_tokens,
                        )
                        continue
                    if (
                        rate_limit_retries < PREFERENCE_RATE_LIMIT_MAX_RETRIES
                        and is_llm_rate_limit_error(exc, retryable_only=True)
                    ):
                        delay = PREFERENCE_RATE_LIMIT_RETRY_SECONDS
                        rate_limit_retries += 1
                        logger.warning(
                            "preference chunk rate-limited; retrying in %.0fs (%d/%d)",
                            delay,
                            rate_limit_retries,
                            PREFERENCE_RATE_LIMIT_MAX_RETRIES,
                        )
                        await _asyncio.sleep(delay)
                        continue
                    raise PreferenceAnalysisError(str(exc)) from exc
            if response is None:  # pragma: no cover - loop always returns or raises
                raise PreferenceAnalysisError("preference chunk returned no response")
            raw = self._parse_response(response.content, log_error=False)
            grounded = self._ground_init_awareness(raw, evidence, recent_reference)
            return (
                grounded,
                await self._normalize_and_resolve(raw),
                is_historical_merge,
            )

        async def _retry_single_event_without_context(
            event: dict[str, object],
        ) -> tuple[dict[str, object], dict[str, object], bool] | None:
            safe_event = self._safe_compact_event_for_invalid_json_retry(event)
            if not safe_event:
                return None
            safe_messages = build_preference_analysis_prompt(
                events=[safe_event],
                existing_preference={},
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                input_view=self.cognition_prompt_view,
            )
            if not self._prompt_fits_budget(safe_messages):
                logger.warning(
                    "preference event skipped because safe compact prompt still exceeds "
                    "budget: title=%r prompt_chars=%d budget=%d",
                    str(event.get("title", "")),
                    self._prompt_char_count(safe_messages),
                    self.max_prompt_chars,
                )
                return None
            try:
                return await _run_chunk_once([safe_event], original_evidence=[event])
            except PreferenceAnalysisError as retry_exc:
                if (
                    retry_exc.__cause__ is not None
                    and not self._is_context_overflow_error(retry_exc)
                    and not is_llm_moderation_error(retry_exc)
                ):
                    raise
                logger.warning(
                    "preference chunk skipped after safe compact retry failed: title=%r",
                    str(event.get("title", "")),
                )
                return None

        async def _split_or_compact_chunk(
            chunk: list[dict[str, object]],
            *,
            transient_recovery: bool = True,
        ) -> list[tuple[dict[str, object], dict[str, object], bool]]:
            if len(chunk) <= 1:
                compact = self._compact_event_for_prompt(chunk[0]) if chunk else {}
                compact_messages = build_preference_analysis_prompt(
                    events=[compact],
                    existing_preference={},
                    awareness_notes=awareness_notes,
                    active_insights=active_insights,
                    input_view=self.cognition_prompt_view,
                )
                if not self._prompt_fits_budget(compact_messages):
                    logger.warning(
                        "preference event skipped because compact prompt still exceeds "
                        "budget: title=%r prompt_chars=%d budget=%d",
                        str(chunk[0].get("title", ""))
                        if chunk and isinstance(chunk[0], dict)
                        else "",
                        self._prompt_char_count(compact_messages),
                        self.max_prompt_chars,
                    )
                    return []
                try:
                    return [await _run_chunk_once([compact], original_evidence=chunk)]
                except PreferenceAnalysisError as compact_exc:
                    if is_llm_moderation_error(compact_exc):
                        logger.warning(
                            "preference event skipped after provider content moderation "
                            "refused the compact prompt: title=%r",
                            str(chunk[0].get("title", ""))
                            if chunk and isinstance(chunk[0], dict)
                            else "",
                        )
                        return []
                    raise
            midpoint = max(1, len(chunk) // 2)
            # Recovery must not fan out again underneath the bounded top-level
            # scheduler. Concurrent recursive halves used to queue 4/8/… calls
            # behind LLMService.concurrency; one 429 then released the whole
            # queue into the provider cooldown and produced a retry storm.
            left = await _run_chunk_resilient(
                chunk[:midpoint], transient_recovery=transient_recovery
            )
            right = await _run_chunk_resilient(
                chunk[midpoint:], transient_recovery=transient_recovery
            )
            return [*left, *right]

        async def _run_chunk_resilient(
            chunk: list[dict[str, object]],
            *,
            transient_recovery: bool = True,
        ) -> list[tuple[dict[str, object], dict[str, object], bool]]:
            is_historical_merge = self._merges_as_historical_init(
                chunk,
                recent_reference,
                import_reference=import_reference,
                archive_historical_interests=archive_historical_interests,
                historical_import_guard=historical_import_guard,
            )
            prompt_chunk = self._prepare_chunk_events_for_prompt(
                chunk,
                is_historical_merge=is_historical_merge,
                archive_historical_interests=archive_historical_interests,
                import_reference=import_reference,
            )
            messages = build_preference_analysis_prompt(
                events=prompt_chunk,
                existing_preference={},
                awareness_notes=awareness_notes,
                active_insights=active_insights,
                input_view=self.cognition_prompt_view,
            )
            if not self._prompt_fits_budget(messages):
                return await _split_or_compact_chunk(chunk, transient_recovery=transient_recovery)
            try:
                return [await _run_chunk_once(chunk)]
            except PreferenceAnalysisError as exc:
                if exc.__cause__ is not None:
                    if transient_recovery and self._is_free_transient_error(exc):
                        # Extraction is read-only; the failed request has ended.
                        # One recovery level bounds extra cost:
                        # retry the halves sequentially, or one single-row retry.
                        # Auth, quota, policy errors and cancellation never retry.
                        logger.warning(
                            "free preference request timed out or disconnected; retrying once with "
                            "smaller batches: events=%d",
                            len(chunk),
                        )
                        if len(chunk) <= 1:
                            return [await _run_chunk_once(chunk)]
                        return await _split_or_compact_chunk(chunk, transient_recovery=False)
                    if self._is_context_overflow_error(exc):
                        logger.warning(
                            "preference chunk exceeded provider context; splitting: "
                            "events=%d error=%s",
                            len(chunk),
                            exc,
                        )
                        return await _split_or_compact_chunk(
                            chunk, transient_recovery=transient_recovery
                        )
                    if not is_llm_moderation_error(exc):
                        raise
                    logger.warning(
                        "preference chunk refused by provider content moderation; "
                        "isolating the offending event: events=%d error=%s",
                        len(chunk),
                        exc,
                    )
                # Invalid JSON / model refusal is often content-local: split
                # the batch to isolate the offending event, then skip only
                # that final single event if a title/source-only retry still
                # refuses.
                if len(chunk) <= 1:
                    event = chunk[0] if chunk else {}
                    if isinstance(event, dict):
                        retry_outcome = await _retry_single_event_without_context(event)
                        if retry_outcome is not None:
                            return [retry_outcome]
                    logger.warning(
                        "preference chunk skipped after invalid LLM response: title=%r",
                        str(event.get("title", "")) if isinstance(event, dict) else "",
                    )
                    return []
                return await _split_or_compact_chunk(chunk, transient_recovery=transient_recovery)

        # Each top-level chunk completing is a natural progress point. A shared
        # counter (bumped between the resilient run and the callback await, with
        # no interleaving await) yields a strictly increasing done 1..N even
        # under concurrent gather. Per-chunk start/done/abort lines (with the
        # 1-based index + wall time) go to the logger so ``openbiliclaw.log``
        # shows exactly which chunk is in flight — a chunk that logs "started"
        # without a matching "done" is the one that stalled or was cancelled by
        # the init timeout.
        import time as _time

        total_chunks = len(chunks)
        done_chunks = 0

        async def _run_and_report(
            index: int,
            chunk: list[dict[str, object]],
        ) -> list[tuple[dict[str, object], dict[str, object], bool]]:
            nonlocal done_chunks
            started = _time.monotonic()
            logger.info(
                "preference chunk %d/%d started: events=%d",
                index,
                total_chunks,
                len(chunk),
            )
            try:
                result = await _run_chunk_resilient(chunk, transient_recovery=transient_recovery)
            except _asyncio.CancelledError:
                logger.info(
                    "preference chunk %d/%d cancelled after %.1fs",
                    index,
                    total_chunks,
                    _time.monotonic() - started,
                )
                raise
            except BaseException as exc:
                logger.warning(
                    "preference chunk %d/%d failed after %.1fs: %s",
                    index,
                    total_chunks,
                    _time.monotonic() - started,
                    exc,
                )
                raise
            done_chunks += 1
            logger.info(
                "preference chunk %d/%d done in %.1fs (%d/%d complete)",
                index,
                total_chunks,
                _time.monotonic() - started,
                done_chunks,
                total_chunks,
            )
            await self._emit_progress(progress_callback, done_chunks, total_chunks)
            return result

        configured_concurrency = (
            llm_concurrency
            if llm_concurrency is not None
            else getattr(self.registry, "concurrency", None)
        )
        try:
            configured_chunk_limit = (
                int(configured_concurrency)
                if configured_concurrency is not None
                else MAX_CONCURRENT_PREFERENCE_CHUNKS
            )
        except (TypeError, ValueError):
            configured_chunk_limit = MAX_CONCURRENT_PREFERENCE_CHUNKS
        chunk_limit = max(1, configured_chunk_limit)
        logger.info(
            "preference chunk fanout bounded at %d (configured LLM concurrency=%r%s)",
            chunk_limit,
            configured_concurrency,
            " [init override]" if llm_concurrency is not None else "",
        )
        outcome_groups: list[list[tuple[dict[str, object], dict[str, object], bool]]] = []
        for batch_start in range(0, len(chunks), chunk_limit):
            batch = list(
                enumerate(
                    chunks[batch_start : batch_start + chunk_limit],
                    start=batch_start + 1,
                )
            )
            tasks = [_asyncio.create_task(_run_and_report(idx, chunk)) for idx, chunk in batch]
            try:
                outcome_groups.extend(await _asyncio.gather(*tasks))
            except BaseException:
                # asyncio.gather propagates the first exception but deliberately
                # leaves siblings running. An init terminal must be a real task
                # boundary: cancel and drain the rest before the coordinator
                # releases its run lock and restarts background work.
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await _asyncio.gather(*tasks, return_exceptions=True)
                raise
        outcomes = [item for group in outcome_groups for item in group]

        # Fold each chunk's normalized preference into the running merge
        # one at a time. merge_preferences already does weighted interest
        # aggregation + dislike-list union, so stacking calls gives an
        # aggregate comparable in spirit to a single big-prompt analysis.
        merged: dict[str, object] = dict(existing_preference)
        cognitive_style_union: list[str] = []
        for raw_preference, normalized, historical_init in outcomes:
            merged = self.merge_preferences(
                merged, normalized, now=datetime.now(), historical_init=historical_init
            )
            if not historical_init:
                raw_cs = raw_preference.get("cognitive_style")
                if isinstance(raw_cs, list):
                    for item in raw_cs:
                        if item and str(item) not in cognitive_style_union:
                            cognitive_style_union.append(str(item))

        live_mix_events = [
            event
            for event in events
            if self._evidence_partition_key(
                event,
                awareness_reference=recent_reference,
                archive_historical_interests=archive_historical_interests,
                import_reference=import_reference,
                historical_import_guard=historical_import_guard,
            )
            != 2
        ]
        merged["source_platform_mix"] = self._merge_source_mix(
            existing_preference.get("source_platform_mix"),
            self.compute_source_platform_mix(live_mix_events),
        )
        if cognitive_style_union:
            merged["cognitive_style"] = cognitive_style_union
        elif "cognitive_style" not in merged:
            existing_cs = existing_preference.get("cognitive_style")
            if isinstance(existing_cs, list):
                merged["cognitive_style"] = existing_cs
        init_cognition = self._merge_init_cognition_contexts(
            raw_preference for raw_preference, _normalized, _historical_init in outcomes
        )
        if init_cognition:
            merged[INIT_COGNITION_CONTEXT_KEY] = init_cognition
        logger.info(
            "analyze_events chunked done: total_events=%d chunks=%d",
            len(events),
            len(chunks),
        )
        return merged

    @staticmethod
    def compute_source_platform_mix(
        events: list[dict[str, object]],
    ) -> dict[str, float]:
        """Count events by source_platform and return a normalized share dict."""
        counts: dict[str, int] = {}
        for event in events:
            if not isinstance(event, dict):
                continue
            source = ""
            top_level = event.get("source_platform")
            if isinstance(top_level, str) and top_level.strip():
                source = top_level.strip()
            if not source:
                metadata = PreferenceAnalyzer._parse_metadata_dict(event.get("metadata"))
                raw = metadata.get("source_platform")
                if isinstance(raw, str):
                    source = raw.strip()
            if not source:
                # Events predating source_platform are always bilibili.
                source = "bilibili"
            counts[source] = counts.get(source, 0) + 1
        total = sum(counts.values())
        if total == 0:
            return {}
        return {name: count / total for name, count in counts.items()}

    def _merge_init_cognition_contexts(
        self,
        raw_preferences: Iterable[dict[str, object]],
    ) -> dict[str, object]:
        """Merge per-chunk cognition drafts, giving every chunk a turn.

        Chunks are ``events[i:i+N]`` over a newest-first fetch, so walking them
        in order and stopping at the cap handed the whole quota to the most
        recent one or two chunks — an account's earlier periods contributed
        nothing at all. Round-robin instead: take one candidate from each chunk
        per pass, so a 90-day history is represented across its span, and a
        chunk that produced little simply drops out of later passes rather than
        wasting its share.
        """
        per_chunk_awareness: list[list[dict[str, object]]] = []
        per_chunk_insights: list[list[dict[str, object]]] = []
        for raw in raw_preferences:
            context = self._extract_init_cognition_context(raw)
            per_chunk_awareness.append(
                [item for item in self._as_list(context.get("awareness")) if isinstance(item, dict)]
            )
            per_chunk_insights.append(
                [item for item in self._as_list(context.get("insights")) if isinstance(item, dict)]
            )

        def _alternate_ends(
            groups: list[list[dict[str, object]]],
        ) -> list[list[dict[str, object]]]:
            """Newest, oldest, next-newest, next-oldest, ...

            Plain round-robin still favours recent behaviour when the chunks
            themselves are lopsided: a binge of 400 short videos owns most of
            the chunks, so the first ``cap`` chunks visited are all binge and
            the early periods never get a turn. Walking in from both ends of the
            timeline guarantees the oldest chunks are reached within the budget.
            """
            ordered: list[list[dict[str, object]]] = []
            low, high = 0, len(groups) - 1
            while low <= high:
                ordered.append(groups[low])
                if low != high:
                    ordered.append(groups[high])
                low += 1
                high -= 1
            return ordered

        def _round_robin(
            groups: list[list[dict[str, object]]],
            *,
            key_field: str,
            cap: int,
        ) -> list[dict[str, object]]:
            groups = _alternate_ends(groups)
            picked: list[dict[str, object]] = []
            seen: set[str] = set()
            cursors = [0] * len(groups)
            while len(picked) < cap:
                progressed = False
                for index, group in enumerate(groups):
                    if len(picked) >= cap:
                        break
                    while cursors[index] < len(group):
                        item = group[cursors[index]]
                        cursors[index] += 1
                        key = self._normalize_context_text(str(item.get(key_field, "")))
                        if not key or key in seen:
                            continue
                        seen.add(key)
                        picked.append(item)
                        progressed = True
                        break
                if not progressed:
                    break
            return picked

        awareness = _round_robin(
            per_chunk_awareness,
            key_field="observation",
            cap=_INIT_AWARENESS_CANDIDATES_CAP,
        )
        insights = _round_robin(
            per_chunk_insights,
            key_field="hypothesis",
            cap=_INIT_INSIGHT_CANDIDATES_CAP,
        )
        result: dict[str, object] = {}
        if awareness:
            result["awareness"] = awareness
        if insights:
            result["insights"] = insights
        return result

    def _extract_init_cognition_context(
        self, raw_preference: dict[str, object]
    ) -> dict[str, object]:
        awareness = self._normalize_init_awareness_candidates(
            raw_preference.get("awareness_candidates")
        )
        insights = self._normalize_init_insight_candidates(raw_preference.get("insight_candidates"))
        result: dict[str, object] = {}
        if awareness:
            result["awareness"] = awareness
        if insights:
            result["insights"] = insights
        return result

    def _normalize_init_awareness_candidates(self, raw_value: object) -> list[dict[str, object]]:
        candidates: list[dict[str, object]] = []
        seen: set[str] = set()
        for raw_item in self._as_list(raw_value):
            if not isinstance(raw_item, dict):
                continue
            observation = model_text(raw_item.get("observation"))
            key = self._normalize_context_text(observation)
            if not key or key in seen:
                continue
            seen.add(key)
            item: dict[str, object] = {
                "date": model_text(raw_item.get("date")) or "init",
                "observation": observation,
                "trend": model_text(raw_item.get("trend")),
                "emotion_guess": model_text(raw_item.get("emotion_guess")),
            }
            candidates.append(item)
            if len(candidates) >= _INIT_AWARENESS_CANDIDATES_CAP:
                break
        return candidates

    def _normalize_init_insight_candidates(self, raw_value: object) -> list[dict[str, object]]:
        candidates: list[dict[str, object]] = []
        seen: set[str] = set()
        for raw_item in self._as_list(raw_value):
            if not isinstance(raw_item, dict):
                continue
            hypothesis = model_text(raw_item.get("hypothesis"))
            key = self._normalize_context_text(hypothesis)
            if not key or key in seen:
                continue
            seen.add(key)
            evidence = model_text_items(raw_item.get("evidence"))[:5]
            item: dict[str, object] = {
                "hypothesis": hypothesis,
                "evidence": evidence,
                "confidence": self._clamp_weight(self._to_float(raw_item.get("confidence", 0.5))),
                "validated": raw_item.get("validated") is True,
                "created_at": model_text(raw_item.get("created_at")) or "init",
            }
            candidates.append(item)
            if len(candidates) >= _INIT_INSIGHT_CANDIDATES_CAP:
                break
        return candidates

    @staticmethod
    def _normalize_context_text(value: str) -> str:
        return " ".join(value.strip().lower().split())

    def _merge_source_mix(
        self,
        existing: object,
        batch: dict[str, float],
    ) -> dict[str, float]:
        """Blend the existing persisted mix with the latest batch using EMA."""
        prior: dict[str, float] = {}
        if isinstance(existing, dict):
            for key, value in existing.items():
                if isinstance(key, str) and key:
                    try:
                        prior[key] = float(value)
                    except (TypeError, ValueError):
                        continue
        if not batch:
            return prior
        if not prior:
            return dict(batch)
        alpha = max(0.0, min(1.0, self.source_mix_blend_alpha))
        keys = set(prior) | set(batch)
        blended = {
            key: alpha * batch.get(key, 0.0) + (1.0 - alpha) * prior.get(key, 0.0) for key in keys
        }
        total = sum(blended.values())
        if total <= 0:
            return {}
        return {key: round(value / total, 4) for key, value in blended.items() if value > 0}

    def merge_preferences(
        self,
        existing_preference: dict[str, object],
        new_preference: dict[str, object],
        *,
        now: datetime,
        historical_init: bool = False,
    ) -> dict[str, object]:
        """Merge and decay preference state."""
        if historical_init:
            # Historical background chunks must not decay existing live
            # interests or advance their decay clocks.
            existing_interests = [
                self._normalize_interest(item, stored=True)
                for item in self._as_list(existing_preference.get("interests", []))
                if isinstance(item, dict)
            ]
        else:
            existing_interests = self._decay_interests(
                existing_preference.get("interests", []),
                now=now,
            )
        merged_interests: dict[tuple[str, str], dict[str, object]] = {
            (str(item["name"]), str(item["category"])): item for item in existing_interests
        }
        active_aliases = self._alias_key_map(merged_interests.values())
        archived_interests = [
            dict(item)
            for item in self._as_list(existing_preference.get("archived_interests", []))
            if isinstance(item, dict) and str(item.get("name", "")).strip()
        ]
        archived_by_key: dict[tuple[str, str], dict[str, object]] = {
            (str(item.get("name", "")), str(item.get("category", ""))): item
            for item in archived_interests
        }
        archived_aliases = self._alias_key_map(archived_interests)
        reactivated_archive_keys: set[tuple[str, str]] = set()

        for item in self._as_list(new_preference.get("interests", [])):
            if not isinstance(item, dict):
                continue
            raw_key = (str(item["name"]), str(item["category"]))
            key = raw_key
            existing = merged_interests.get(key)
            if existing is None:
                alias_key = active_aliases.get(raw_key)
                if alias_key is not None:
                    key = alias_key
                    existing = merged_interests.get(key)
            if historical_init:
                # A historical-only estimate is background, not positive
                # evidence about present tastes. Do not touch a matching live
                # interest (including its clocks), nor resurrect the archive.
                if existing is None and key not in archived_aliases and key not in archived_by_key:
                    background = {
                        **item,
                        "weight": 0.0,
                        "first_seen": "",
                        "last_seen": "",
                    }
                    background.pop("last_decay_at", None)
                    archived_interests.append(background)
                    archived_by_key[key] = background
                    archived_aliases = self._alias_key_map(archived_interests)
                continue
            if existing is None:
                archived_key = key if key in archived_by_key else archived_aliases.get(raw_key)
                archived = archived_by_key.get(archived_key) if archived_key is not None else None
                if archived is not None:
                    reactivated_archive_keys.add(archived_key)  # type: ignore[arg-type]
                    canonical_key = (
                        str(archived.get("name", "")),
                        str(archived.get("category", "")),
                    )
                    merged_interests[canonical_key] = self._merge_interest_record(
                        archived,
                        item,
                        now=now,
                    )
                    active_aliases = self._alias_key_map(merged_interests.values())
                    continue
                merged_interests[key] = {
                    **item,
                    "first_seen": now.isoformat(),
                    "last_seen": now.isoformat(),
                    "last_decay_at": now.isoformat(),
                }
                active_aliases = self._alias_key_map(merged_interests.values())
                continue
            if key in archived_by_key:
                reactivated_archive_keys.add(key)
            merged_interests[key] = self._merge_interest_record(existing, item, now=now)
            active_aliases = self._alias_key_map(merged_interests.values())

        # Union old and new UP users to accumulate across batches.
        # Individual batches may only mention a subset; replacing would lose
        # previously confirmed UP users.
        new_up = (
            []
            if historical_init
            else self._as_str_list(new_preference.get("favorite_up_users", []))
        )
        old_up = self._as_str_list(existing_preference.get("favorite_up_users", []))
        # Union old+new to accumulate across batches. A single batch may
        # only mention a subset of UP users, so replacing with this batch's
        # list (the previous behaviour) silently dropped previously
        # confirmed creators whenever the batch named any creator at all.
        favorite_up_users = sorted(set(old_up) | set(new_up))
        # Recency-ordered union: this round's avoid-topics go first so the
        # most-recently-reinforced survive the downstream top-N cut, and a
        # topic re-flagged each round keeps bubbling to the front. The old
        # alphabetical sort meant the top-N cut kept whichever topics sorted
        # first, not the freshest/most relevant. Stalest topics fall past
        # the store cap and decay out.
        new_dislikes = (
            [] if historical_init else self._as_str_list(new_preference.get("disliked_topics", []))
        )
        disliked_topics = list(
            dict.fromkeys(
                [
                    *new_dislikes,
                    *self._as_str_list(existing_preference.get("disliked_topics", [])),
                ]
            )
        )[:_DISLIKED_TOPICS_STORE_CAP]

        default_preference = self._default_preference()
        explicit_style = (
            new_preference.explicit_style_fields
            if isinstance(new_preference, _NormalizedPreference)
            else None
        )
        explicit_context = (
            new_preference.explicit_context_fields
            if isinstance(new_preference, _NormalizedPreference)
            else None
        )
        explicit_openness = (
            new_preference.explicit_openness
            if isinstance(new_preference, _NormalizedPreference)
            else ("exploration_openness" in new_preference)
        )

        style_raw = self._as_dict(default_preference["style"]).copy()
        style_raw.update(self._as_dict(existing_preference.get("style", {})))
        if not historical_init:
            new_style = self._as_dict(new_preference.get("style", {}))
            for style_key, value in new_style.items():
                if explicit_style is not None:
                    if style_key not in explicit_style:
                        continue
                elif (
                    isinstance(value, str)
                    and not value.strip()
                    and str(style_raw.get(style_key, "")).strip()
                ):
                    continue
                style_raw[style_key] = value

        context_raw = self._as_dict(default_preference["context"]).copy()
        context_raw.update(self._as_dict(existing_preference.get("context", {})))
        if not historical_init:
            new_context = self._as_dict(new_preference.get("context", {}))
            for context_key, value in new_context.items():
                if explicit_context is not None:
                    if context_key not in explicit_context:
                        continue
                elif (
                    isinstance(value, str)
                    and not value.strip()
                    and str(context_raw.get(context_key, "")).strip()
                ):
                    continue
                context_raw[context_key] = value

        if not historical_init and explicit_openness and "exploration_openness" in new_preference:
            openness_raw = new_preference["exploration_openness"]
        else:
            openness_raw = existing_preference.get("exploration_openness", 0.5)
        style, context, exploration_openness = self._finalize_taste(
            style_raw=style_raw,
            context_raw=context_raw,
            openness_raw=openness_raw,
        )

        # During historical_init keep existing active speculative seeds intact;
        # otherwise union-merge so chunked / incremental merges do not drop
        # earlier chunks' speculative seeds.
        speculative: list[Any]
        if historical_init:
            speculative = self._as_list(existing_preference.get("speculative_interests", []))
        else:
            speculative = self._merge_speculative_interests(
                self._as_list(existing_preference.get("speculative_interests", [])),
                self._as_list(new_preference.get("speculative_interests", [])),
            )

        merged = {
            "interests": sorted(
                merged_interests.values(),
                key=lambda item: self._to_float(item.get("weight", 0.0)),
                reverse=True,
            ),
            "style": style,
            "context": context,
            "exploration_openness": exploration_openness,
            "disliked_topics": disliked_topics,
            "favorite_up_users": favorite_up_users,
            "speculative_interests": speculative,
            "archived_interests": [
                item
                for item in archived_interests
                if (str(item.get("name", "")), str(item.get("category", "")))
                not in reactivated_archive_keys
            ],
        }
        return merged

    def _merge_speculative_interests(
        self,
        existing: list[object],
        incoming: list[object],
    ) -> list[dict[str, object]]:
        merged: dict[str, dict[str, object]] = {}
        for raw_item in (*existing, *incoming):
            if not isinstance(raw_item, dict):
                continue
            name = str(raw_item.get("name", "")).strip()
            if not name:
                continue
            key = " ".join(name.lower().split())
            category = str(raw_item.get("category", "")).strip()
            weight = self._clamp_weight(self._to_float(raw_item.get("weight", 0.4)))
            reason = str(raw_item.get("reason", "")).strip()
            prior = merged.get(key)
            if prior is None:
                merged[key] = {
                    "name": name,
                    "category": category,
                    "weight": weight,
                    "reason": reason,
                }
            else:
                prior["weight"] = max(self._to_float(prior.get("weight", 0.0)), weight)
                if category:
                    prior["category"] = category
                if reason:
                    prior["reason"] = reason
        ranked = sorted(
            merged.values(),
            key=lambda item: self._to_float(item.get("weight", 0.0)),
            reverse=True,
        )
        return ranked[:_SPECULATIVE_INTERESTS_MERGE_CAP]

    @staticmethod
    def _elapsed_seconds(now: datetime, reference: datetime) -> float:
        if (now.tzinfo is None) != (reference.tzinfo is None):
            now_cmp = now.replace(tzinfo=None)
            ref_cmp = reference.replace(tzinfo=None)
            return (now_cmp - ref_cmp).total_seconds()
        return (now - reference).total_seconds()

    def _decay_interests(
        self,
        interests: object,
        *,
        now: datetime,
    ) -> list[dict[str, object]]:
        if not isinstance(interests, list):
            return []

        decayed: list[dict[str, object]] = []
        for raw_item in interests:
            if not isinstance(raw_item, dict):
                continue
            item = self._normalize_interest(raw_item, stored=True)
            # Archived topics follow the never-delete contract: preserve them
            # untouched regardless of weight.
            if str(item.get("state", "") or "").strip().lower() == "archived":
                decayed.append(item)
                continue
            if item.get("card_explicit") is True:
                # Do not charge the protected interval as backdated decay on withdrawal.
                item["last_decay_at"] = now.isoformat()
                decayed.append(item)
                continue
            decay_reference_text = str(item.get("last_decay_at") or item.get("last_seen") or "")
            try:
                decay_reference = (
                    datetime.fromisoformat(decay_reference_text) if decay_reference_text else now
                )
            except ValueError:
                decay_reference = now
            elapsed_seconds = self._elapsed_seconds(now, decay_reference)
            weeks = max(elapsed_seconds, 0.0) / (7 * 24 * 60 * 60)
            decayed_weight = self._clamp_weight(
                self._to_float(item.get("weight", 0.0)) * (self.decay_factor_per_week**weeks)
            )
            if decayed_weight < self.min_interest_weight:
                continue
            item["weight"] = decayed_weight
            if elapsed_seconds >= 0.0:
                item["last_decay_at"] = now.isoformat()
            decayed.append(item)
        return decayed

    def _parse_response(self, content: str, *, log_error: bool = True) -> dict[str, object]:
        parsed = parse_llm_json_tolerant(content)
        if parsed is None:
            exc = ValueError("unrecoverable JSON")
            if log_error:
                logger.error(
                    "%s",
                    format_parse_failure(content, exc, label="preference analysis"),
                )
            raise PreferenceAnalysisError(
                f"LLM returned invalid JSON for preference analysis "
                f"(raw_len={len(content.strip())})"
            )
        if not isinstance(parsed, dict):
            raise PreferenceAnalysisError("LLM preference response must be a JSON object.")
        # Keep an explicitly empty preference as a valid no-op. A provider
        # wrapper, however, must not silently discard the extracted evidence.
        fields = self._default_preference().keys() | {
            "awareness_candidates",
            "insight_candidates",
            "speculative_interests",
        }
        if not fields.intersection(parsed):
            parsed = (
                extract_llm_json_object(
                    content,
                    wrapper_keys=("preference", "preferences"),
                    item_predicate=lambda row: bool(fields.intersection(row)),
                )
                or parsed
            )
        return {key: value for key, value in parsed.items()}

    def _normalize_preference(self, raw_preference: dict[str, object]) -> dict[str, object]:
        normalized = self._default_preference()
        raw_style_in = self._as_dict(raw_preference.get("style"))
        style_raw = self._as_dict(normalized["style"]).copy()
        style_raw.update(raw_style_in)
        context_raw = self._as_dict(normalized["context"]).copy()
        # The model may echo its input events as a nested context member.
        # Only the four declared text fields can contribute new evidence.
        # Existing local extensions survive the separate merge step.
        raw_context_in = {
            key: value
            for key, value in self._as_dict(raw_preference.get("context")).items()
            if key in context_raw and isinstance(value, str)
        }
        context_raw.update(raw_context_in)
        style, context, exploration_openness = self._finalize_taste(
            style_raw=style_raw,
            context_raw=context_raw,
            openness_raw=raw_preference.get("exploration_openness", 0.5),
        )
        explicit_style_fields: set[str] = set()
        for key in ("preferred_duration", "preferred_pace"):
            if key in raw_style_in and str(style.get(key, "")).strip():
                explicit_style_fields.add(key)
        for key in _STYLE_TASTE_FIELDS:
            if key in raw_style_in:
                _, ok = self._parse_float(raw_style_in.get(key))
                if ok:
                    explicit_style_fields.add(key)
        explicit_context_fields = {key for key in raw_context_in if model_text(context.get(key))}
        explicit_openness = False
        if "exploration_openness" in raw_preference:
            _, open_ok = self._parse_float(raw_preference.get("exploration_openness"))
            explicit_openness = open_ok

        normalized["interests"] = self._filter_meta_usage_interests(
            [
                self._normalize_interest(item)
                for item in self._as_list(raw_preference.get("interests", []))
                if isinstance(item, dict) and model_text(item.get("name"))
            ]
        )
        normalized["style"] = style
        normalized["context"] = context
        normalized["exploration_openness"] = exploration_openness
        normalized["disliked_topics"] = model_text_items(raw_preference.get("disliked_topics"))
        normalized["favorite_up_users"] = model_text_items(raw_preference.get("favorite_up_users"))
        # Preserve speculative interests from LLM output
        raw_speculative = self._as_list(raw_preference.get("speculative_interests", []))
        normalized["speculative_interests"] = [
            {
                "name": model_text(item.get("name")),
                "category": model_text(item.get("category")),
                "weight": self._clamp_weight(self._to_float(item.get("weight", 0.4))),
                "reason": model_text(item.get("reason")),
            }
            for item in raw_speculative
            if isinstance(item, dict) and model_text(item.get("name"))
        ]
        return _NormalizedPreference(
            normalized,
            explicit_style_fields=frozenset(explicit_style_fields),
            explicit_context_fields=frozenset(explicit_context_fields),
            explicit_openness=explicit_openness,
        )

    async def _normalize_and_resolve(self, raw_preference: dict[str, object]) -> dict[str, object]:
        normalized = self._normalize_preference(raw_preference)
        for key in ("interests", "speculative_interests"):
            items = normalized.get(key, [])
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict):
                    item["category"] = await resolve_category(
                        str(item.get("category", "")),
                        self.embedding_service,
                    )
        return normalized

    @staticmethod
    def _filter_meta_usage_interests(
        interests: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        """Drop dialogue-derived topics that are about running this product.

        Chat turns are also stored as ``dialogue`` events, so the event-based
        preference path re-mints "系统配置与测试"-style interests even though
        the dialogue-insight path refuses them. A real rebuild produced nine
        compound operational topics this way, one of them at weight 0.8. The
        filter only fires when the interest is dialogue-sourced *and* its name
        is a compound operational phrase, so a genuine 「软件测试」 interest
        (one word) survives.
        """
        kept = [
            interest
            for interest in interests
            if not (
                is_dialogue_source(str(interest.get("source", "")))
                and looks_like_product_ops_topic(str(interest.get("name", "")))
            )
        ]
        dropped = len(interests) - len(kept)
        if dropped:
            logger.info("preference analysis: dropped %d dialogue meta-usage interest(s)", dropped)
        return kept

    def _normalize_interest(
        self, raw_item: dict[str, object], *, stored: bool = False
    ) -> dict[str, object]:
        name = model_text(raw_item.get("name"))
        normalized: dict[str, object] = {
            "name": name,
            "category": model_text(raw_item.get("category")),
            "weight": self._clamp_weight(self._to_float(raw_item.get("weight", 0.0))),
            "first_seen": raw_item.get("first_seen", ""),
            "last_seen": raw_item.get("last_seen", ""),
            "source": model_text(raw_item.get("source")),
        }
        aliases = self._interest_aliases(raw_item, canonical_name=name)
        if aliases:
            normalized["aliases"] = aliases
        last_decay_at = raw_item.get("last_decay_at")
        if last_decay_at:
            normalized["last_decay_at"] = last_decay_at
        # Only local state can grant protection. Ignore model echoes and guesses.
        if stored:
            for field in ("card_explicit", "explicit_protected", "memory_layer"):
                if field in raw_item:
                    normalized[field] = raw_item[field]
        for field in _LIFECYCLE_INTEREST_FIELDS:
            if field in raw_item:
                normalized[field] = raw_item[field]
        return normalized

    def _merge_interest_record(
        self,
        existing: dict[str, object],
        incoming: dict[str, object],
        *,
        now: datetime,
    ) -> dict[str, object]:
        canonical_name = str(existing.get("name", "")).strip()
        canonical_category = str(existing.get("category", "")).strip()
        merged = {
            **existing,
            **incoming,
            "name": canonical_name,
            "category": canonical_category,
            "first_seen": existing.get("first_seen") or now.isoformat(),
            "last_seen": now.isoformat(),
            "last_decay_at": now.isoformat(),
            "weight": self._clamp_weight(
                max(
                    self._to_float(existing.get("weight", 0.0)),
                    self._to_float(incoming.get("weight", 0.0)),
                )
            ),
        }
        aliases = self._merged_interest_aliases(existing, incoming, canonical_name)
        if aliases:
            merged["aliases"] = aliases
        else:
            merged.pop("aliases", None)
        return merged

    def _alias_key_map(self, interests: Iterable[object]) -> dict[tuple[str, str], tuple[str, str]]:
        result: dict[tuple[str, str], tuple[str, str]] = {}
        for item in interests:
            if not isinstance(item, dict):
                continue
            canonical_name = str(item.get("name", "")).strip()
            category = str(item.get("category", "")).strip()
            canonical_key = (canonical_name, category)
            for alias in self._interest_aliases(item, canonical_name=canonical_name):
                result.setdefault((alias, category), canonical_key)
        return result

    def _merged_interest_aliases(
        self,
        existing: dict[str, object],
        incoming: dict[str, object],
        canonical_name: str,
    ) -> list[str]:
        raw_terms: list[object] = [*self._interest_aliases(existing, canonical_name=canonical_name)]
        incoming_name = str(incoming.get("name", "")).strip()
        if incoming_name:
            raw_terms.append(incoming_name)
        raw_terms.extend(self._interest_aliases(incoming, canonical_name=canonical_name))
        return self._clean_aliases(raw_terms, canonical_name=canonical_name)

    def _interest_aliases(
        self,
        item: dict[str, object],
        *,
        canonical_name: str,
    ) -> list[str]:
        return self._clean_aliases(
            self._as_list(item.get("aliases", [])),
            canonical_name=canonical_name,
        )

    def _clean_aliases(self, raw_aliases: object, *, canonical_name: str) -> list[str]:
        aliases: list[str] = []
        seen: set[str] = set()
        canonical_norm = canonical_name.strip().casefold()
        for raw_alias in self._as_list(raw_aliases):
            alias = model_text(raw_alias)
            alias_norm = alias.casefold()
            if not alias or not alias_norm or alias_norm == canonical_norm or alias_norm in seen:
                continue
            aliases.append(alias)
            seen.add(alias_norm)
        return aliases

    @staticmethod
    def _as_dict(raw_value: object) -> dict[str, object]:
        return raw_value if isinstance(raw_value, dict) else {}

    @staticmethod
    def _as_list(raw_value: object) -> list[object]:
        return raw_value if isinstance(raw_value, list) else []

    @staticmethod
    def _as_str_list(raw_value: object) -> list[str]:
        if not isinstance(raw_value, list):
            return []
        return [str(item) for item in raw_value]

    @staticmethod
    def _to_float(raw_value: object) -> float:
        return finite_model_number(raw_value) or 0.0

    @staticmethod
    def _parse_float(raw_value: object) -> tuple[float, bool]:
        """Parse a float, reporting whether the value was numerically valid.

        Unlike ``_to_float`` (which silently maps non-numeric garbage to 0.0),
        the second tuple element is ``False`` when the input could not be
        parsed, so callers can substitute a field-appropriate default instead
        of a misleading 0.0.
        """
        value = finite_model_number(raw_value)
        return (value, True) if value is not None else (0.0, False)

    def _normalize_style(self, raw_style: object) -> tuple[dict[str, object], list[str]]:
        """Validate a style dict against the schema, returning the clean dict
        and the names of any fields that had to be corrected."""
        raw = self._as_dict(raw_style)
        default = self._as_dict(self._default_preference()["style"])
        style: dict[str, object] = dict(default)
        corrected: list[str] = []

        for field, legal in (
            ("preferred_duration", _LEGAL_DURATIONS),
            ("preferred_pace", _LEGAL_PACES),
        ):
            raw_value = raw.get(field, "")
            text = raw_value.strip().lower() if isinstance(raw_value, str) else ""
            if text in legal:
                style[field] = text
            else:
                style[field] = ""
                corrected.append(field)

        for field in _STYLE_TASTE_FIELDS:
            value, ok = self._parse_float(raw.get(field, default[field]))
            if ok:
                # A literal numeric 0 is legal (user with genuinely low taste
                # on this axis); only non-numeric / unparseable values reset.
                style[field] = self._clamp_weight(value)
            else:
                style[field] = 0.5
                corrected.append(field)

        return style, corrected

    def _normalize_context_dict(self, raw_context: object) -> tuple[dict[str, object], list[str]]:
        """Strip context text fields and coerce unknown-ish placeholders to ""
        so UIs fall back to their observing-in-progress copy."""
        raw = self._as_dict(raw_context)
        default = self._as_dict(self._default_preference()["context"])
        context: dict[str, object] = dict(default)
        corrected: list[str] = []
        for key in {*default, *raw}:
            value = raw.get(key, default.get(key, ""))
            if isinstance(value, str):
                text = value.strip()
                if text.lower() in _UNKNOWN_PLACEHOLDERS:
                    corrected.append(key)
                    text = ""
                context[key] = text
            else:
                context[key] = value
        return context, corrected

    def _finalize_taste(
        self,
        *,
        style_raw: dict[str, object],
        context_raw: dict[str, object],
        openness_raw: object,
    ) -> tuple[dict[str, object], dict[str, object], float]:
        """Validate style / context / exploration_openness together and emit a
        single WARNING listing every field coerced from schema-defying output."""
        style, style_corrected = self._normalize_style(style_raw)
        context, context_corrected = self._normalize_context_dict(context_raw)
        openness_value, openness_ok = self._parse_float(openness_raw)
        openness_corrected: list[str] = []
        if openness_ok:
            openness = self._clamp_weight(openness_value)
        else:
            openness = 0.5
            openness_corrected.append("exploration_openness")
        corrected = [*style_corrected, *context_corrected, *openness_corrected]
        if corrected:
            logger.warning(
                "偏好分析：LLM 输出不符合 schema,已纠偏字段 %s(重置为默认值/空)",
                ", ".join(corrected),
            )
        return style, context, openness

    @staticmethod
    def _clamp_weight(value: float) -> float:
        return max(0.0, min(1.0, round(value, 4)))

    @staticmethod
    def _default_preference() -> dict[str, object]:
        return {
            "interests": [],
            "style": {
                "preferred_duration": "",
                "preferred_pace": "",
                "quality_sensitivity": 0.5,
                "humor_preference": 0.5,
                "depth_preference": 0.5,
            },
            "context": {
                "weekday_patterns": "",
                "weekend_patterns": "",
                "time_of_day_patterns": "",
                "session_type": "",
            },
            "exploration_openness": 0.5,
            "disliked_topics": [],
            "favorite_up_users": [],
        }
