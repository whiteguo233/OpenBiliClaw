"""Configuration management for OpenBiliClaw.

Loads configuration from TOML files with environment variable overrides.
SchedulerConfig.enabled is the authoritative gate for background LLM loops.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import os
import re
import shlex
import shutil
import tempfile
import threading
import tomllib
from contextlib import contextmanager, suppress
from copy import deepcopy
from dataclasses import MISSING, asdict, dataclass, field, fields, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse, urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms (Windows)
    fcntl = None  # type: ignore[assignment]

from openbiliclaw.discovery.inspiration_backends import (
    DEFAULT_INSPIRATION_SEARCH_BACKENDS,
    normalize_inspiration_search_backends,
)
from openbiliclaw.sponsored_runtime_state import (
    DEFAULT_SPONSORED_REQUEST_TIMEOUT_SECONDS,
    SponsoredRuntimeSettings,
    install_sponsored_settings,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

logger = logging.getLogger(__name__)

# A per-day task-count cap in this range almost always means the user mistook
# ``daily_*_budget`` for an on/off toggle (typed ``1`` to "enable" a source,
# which actually throttles it to one task per day). ``0`` = unlimited.
_SUSPICIOUS_BUDGET_LOW = 1
_SUSPICIOUS_BUDGET_HIGH = 4
# Guards the once-per-process warning so repeated config reloads don't spam.
_warned_budget_keys: set[str] = set()
_warned_legacy_empty_model_providers: set[str] = set()

# Default config search paths
_CONFIG_FILENAMES = ["config.toml", "config.local.toml"]
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_PROJECT_ROOT_ENV = "OPENBILICLAW_PROJECT_ROOT"
_SUPPORTED_AUTH_METHODS = {"cookie", "qrcode", "none"}
_SUPPORTED_OPENAI_AUTH_MODES = {"", "api_key", "codex_oauth"}
_SUPPORTED_OPENAI_API_FLAVORS = {"", "chat_completions", "responses"}
# Keep in sync with llm/registry.py `_EMBEDDING_CAPABLE_PROVIDERS` (config
# cannot import the registry — cycle). An unknown name silently disables the
# embedding service, so saves are validated as blocking (field 2026-07-05:
# browser page-translation rewrote '奥拉玛' into config via value-less
# <option> elements).
_SUPPORTED_EMBEDDING_PROVIDERS = {
    "siliconflow_free",
    "",
    "ollama",
    "openai",
    "gemini",
    "openrouter",
    "openai_compatible",
    # Alibaba DashScope native multimodal embedding (qwen3-vl). Must stay in
    # sync with the registry's dedicated embedding providers — otherwise the
    # backend can build it but config-save validation rejects it (drift caught
    # by the multimodal cover-embedding E2E, 2026-07-14).
    "dashscope",
}
# Keep in sync with llm/registry.py `build_llm_registry` provider_specs
# (config cannot import the registry — cycle). Used to validate
# `[llm].fallback_provider`: an unknown name is silently dropped by the
# chat fallback chain (`base.py:_fallback_order`), so saves are validated
# as blocking.
_SUPPORTED_CHAT_PROVIDERS = {
    "openai",
    "claude",
    "gemini",
    "deepseek",
    "ollama",
    "openrouter",
    "orcarouter",
    "openai_compatible",
    "requesty",
    "api_route",
    "cheaperinference",
    "opencode_go",
}
_SUPPORTED_INSTANCE_PROVIDERS = _SUPPORTED_CHAT_PROVIDERS | {"siliconflow_free"}
_LLM_INSTANCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TAILNET_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_DEFAULT_TAILNET_HOSTNAME = "openbiliclaw-host"
_LLM_PROVIDER_DISPLAY_NAMES = {
    "siliconflow_free": "硅基流动（免费）",
    "openai": "OpenAI",
    "claude": "Claude",
    "gemini": "Gemini",
    "deepseek": "DeepSeek",
    "ollama": "Ollama",
    "openrouter": "OpenRouter",
    "orcarouter": "OrcaRouter",
    "openai_compatible": "OpenAI-compatible",
    "requesty": "Requesty",
    "api_route": "API Route",
    "cheaperinference": "Cheaper Inference",
    "opencode_go": "OpenCode Go",
}
_MIN_POOL_TARGET_COUNT = 1
_MAX_POOL_TARGET_COUNT = 600
# Copy-ready inventory is deliberately shallower than the 300-row candidate
# pool: three complete 30-item expression batches keep several UI/CLI serves
# warm while avoiding copy for rows that expire unseen. Recalibrate after a
# provider/model swap or a material serve-size change (CLAUDE.md pitfall #3).
_DEFAULT_COPY_READY_TARGET_COUNT = 90
_MIN_COPY_READY_TARGET_COUNT = 0  # 0 restores legacy drain-the-whole-backlog mode.
_MAX_COPY_READY_TARGET_COUNT = _MAX_POOL_TARGET_COUNT
_DEFAULT_EVAL_MIN_BATCH_SIZE = 15
_MIN_EVAL_MIN_BATCH_SIZE = 1
_MAX_EVAL_MIN_BATCH_SIZE = 90
_DEFAULT_EVAL_MAX_WAIT_SECONDS = 90.0
_MIN_EVAL_MAX_WAIT_SECONDS = 0.0
_MAX_EVAL_MAX_WAIT_SECONDS = 600.0
_DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS = 90
_DEFAULT_EXTENSION_TOKEN_TTL_HOURS = 24
_DEFAULT_SOURCE_INCREMENTAL_HOURS = 24
_DEFAULT_DOUYIN_INCREMENTAL_HOURS = 0
_MIN_SOURCE_INCREMENTAL_HOURS = 0
_MAX_SOURCE_INCREMENTAL_HOURS = 168
_DEFAULT_REFRESH_CHECK_INTERVAL_SECONDS = 60
_DEFAULT_SIGNAL_EVENT_THRESHOLD = 6
_DEFAULT_TRENDING_REFRESH_MINUTES = 3
_DEFAULT_EXPLORE_REFRESH_MINUTES = 3
_DEFAULT_DISCOVERY_LIMIT = 30
_DEFAULT_DELIGHT_QUEUE_LIMIT = 20
_DEFAULT_PROACTIVE_PUSH_INTERVAL_SECONDS = 120
_DEFAULT_SPECULATOR_IDLE_INTERVAL_MINUTES = 30
# Self-imposed daemon LLM budget (issue #188). The scheduler counts background
# LLM requests through LLMConcurrencyGate and pauses automatic loops when the
# fixed window is exhausted. ``0`` disables the budget. 120 calls/hour is a
# conservative engineering ceiling: it stops runaway multi-platform refresh
# loops from burning paid quota while leaving normal single-user discovery
# enough headroom (a full all-platform refresh wave is typically tens of calls).
_DEFAULT_LLM_BUDGET_MAX_CALLS = 120
_DEFAULT_LLM_BUDGET_WINDOW_SECONDS = 3600
# Money cap (issue #353). Off by default: spend depends entirely on the user's
# provider and model mix, so any nonzero default would surprise upgrades. The
# mode default is the safe one — stop automatic work, keep the UI/chat alive.
_DEFAULT_DAILY_BUDGET_CNY = 0.0
_DEFAULT_BUDGET_ON_EXCEED = "pause"
# Peak-hour deferral (issue #353 follow-up). Off by default: it changes when
# background work runs, so it must be an explicit opt-in. Manual ``peak_hours``
# is only for providers the catalog cannot price; catalog windows are UTC.
_DEFAULT_PEAK_POLICY = "off"
_DEFAULT_PEAK_REFILL_FLOOR = 30
_DEFAULT_PEAK_TIMEZONE_OFFSET_MINUTES = 480
_DEFAULT_FEEDBACK_BATCH_THRESHOLD = 3
# Cognition-cycle context knobs (issue #169). Keep the defaults in sync with
# the module constants in ``openbiliclaw/soul/cognition_cycle.py``:
# _AWARENESS_EVENT_BATCH_SIZE, _INSIGHT_NOTE_BATCH_SIZE, _COGNITION_MAX_TOKENS.
# Small-context local models (e.g. qwen3.8-27B on a 24G card with 80-100K
# context) should lower these instead of patching the module constants.
_DEFAULT_COGNITION_AWARENESS_EVENT_BATCH_SIZE = 300
_MIN_COGNITION_AWARENESS_EVENT_BATCH_SIZE = 10
_MAX_COGNITION_AWARENESS_EVENT_BATCH_SIZE = 900
_DEFAULT_COGNITION_INSIGHT_NOTE_BATCH_SIZE = 150
_MIN_COGNITION_INSIGHT_NOTE_BATCH_SIZE = 10
_MAX_COGNITION_INSIGHT_NOTE_BATCH_SIZE = 450
_DEFAULT_COGNITION_MAX_TOKENS = 32768
_MIN_COGNITION_MAX_TOKENS = 1024
_MAX_COGNITION_MAX_TOKENS = 128000
_MIN_AUTO_UPDATE_CHECK_INTERVAL_HOURS = 1
_DEFAULT_AUTO_UPDATE_CHECK_INTERVAL_HOURS = 6
# Unified keyword planner (Discover backpressure refactor P1, spec §6).
# All defaults are the owner-approved starting baseline; see
# docs/plans/2026-06-14-discover-backpressure-refactor-design.md §6 and
# docs/plans/2026-06-14-discover-backpressure-P1-plan.md §P1.0.
_DEFAULT_UNIFIED_KEYWORD_PLANNER_ENABLED = True
_DEFAULT_KW_CACHE_HIGH = 30
_DEFAULT_KW_CACHE_LOW = 10
_DEFAULT_GEN_BATCH = 30
_DEFAULT_FETCH_BATCH = 5
_DEFAULT_HISTORY_WINDOW_SIZE = 150
_DEFAULT_HISTORY_WINDOW_HOURS = 48
_DEFAULT_CLAIM_LEASE_MINUTES = 10
_DEFAULT_PLANNER_POLL_SECONDS = 120
_DEFAULT_PLAN_TTL_HOURS = 12
_DEFAULT_KEYWORD_DIGEST_GRACE_HOURS = 24
# Phase-2 config collapse: these constants are the ``medium`` breadth tier
# (the pre-collapse per-knob defaults, item-identical — a table-driven test
# guards the equality so upgrading is zero behavior drift).
_DEFAULT_INSPIRATION_ASPECT_WINDOW_SIZE = 32
_DEFAULT_INSPIRATION_INTEREST_SAMPLE_SIZE = 6
_DEFAULT_INSPIRATION_MAX_PROBE_SEARCHES_PER_STAGE = 12
_DEFAULT_INSPIRATION_PLATFORMS_PER_PROBE = 2
_DEFAULT_INSPIRATION_RISKCONTROLLED_PROBE_BUDGET = 4
_DEFAULT_INSPIRATION_SEARCH_PAGES_PER_PROBE = 1
_DEFAULT_INSPIRATION_SEARCH_RESULTS_PER_QUERY = 5
_DEFAULT_INSPIRATION_MAX_SEEDS_PER_ASPECT = 3
_DEFAULT_INSPIRATION_MAX_KEYWORDS_PER_PLATFORM = 12
_DEFAULT_INSPIRATION_BREADTH = "high"
# Shared with `discovery.inspiration_provider` so the default chain and the alias
# table live in one place — see `openbiliclaw/discovery/inspiration_backends.py`.
_DEFAULT_INSPIRATION_SEARCH_BACKENDS: tuple[str, ...] = DEFAULT_INSPIRATION_SEARCH_BACKENDS
_DEFAULT_ADMISSION_MIN_SCORE = 0.60
_DEFAULT_CANDIDATE_EVAL_CONCURRENCY = 3
_MIN_ADMISSION_MIN_SCORE = 0.50
_DEFAULT_EVAL_PREFILTER_MODE = "shadow"
_SUPPORTED_EVAL_PREFILTER_MODES = {"off", "shadow", "enforce"}
_SUPPORTED_EVAL_SCORER_MODES = {"llm", "shadow", "learned", "jev"}
_DEFAULT_MULTIMODAL_BATCH_SIZE = 8
_DEFAULT_MULTIMODAL_IMAGE_MAX_PX = 384
_DEFAULT_MULTIMODAL_IMAGE_QUALITY = 72
_DEFAULT_MULTIMODAL_IMAGE_TIMEOUT_SECONDS = 6
_DEFAULT_KEYFRAME_MAX_FRAMES = 4
_DEFAULT_KEYFRAME_FETCH_LIMIT = 50
_DEFAULT_DANMAKU_FETCH_LIMIT = 50
_DEFAULT_DANMAKU_MAX_CHARS = 500
DEFAULT_LLM_CONCURRENCY = 3
_MIN_LLM_CONCURRENCY = 1
# Slow reasoning / OpenAI-compatible relays can legitimately take well over
# five minutes for one long response; 20 minutes is the product request ceiling.
_DEFAULT_LLM_TIMEOUT = 1200
_MIN_LLM_TIMEOUT = 10
_MAX_LLM_TIMEOUT = 1200
_DEFAULT_POOL_SOURCE_SHARES = {
    "bilibili": 5,
    "xiaohongshu": 1,
    "douyin": 1,
    "youtube": 1,
    "tiktok": 1,
    "twitter": 1,
    "zhihu": 1,
    "reddit": 1,
    "bangumi": 1,
    "linuxdo": 1,
    "v2ex": 1,
    "weibo": 1,
    "instagram": 1,
    "github": 1,
    "web": 1,
}

_SOURCE_INCREMENTAL_ENV_FIELDS = {
    "OPENBILICLAW_SCHEDULER_SOURCE_INCREMENTAL_ENABLED": "source_incremental_enabled",
    "OPENBILICLAW_SCHEDULER_SOURCE_INCREMENTAL_HOURS": "source_incremental_hours",
    "OPENBILICLAW_SCHEDULER_XHS_INCREMENTAL_HOURS": "xhs_incremental_hours",
    "OPENBILICLAW_SCHEDULER_DOUYIN_INCREMENTAL_HOURS": "douyin_incremental_hours",
    "OPENBILICLAW_SCHEDULER_YOUTUBE_INCREMENTAL_HOURS": "youtube_incremental_hours",
    "OPENBILICLAW_SCHEDULER_ZHIHU_INCREMENTAL_HOURS": "zhihu_incremental_hours",
    "OPENBILICLAW_SCHEDULER_REDDIT_INCREMENTAL_HOURS": "reddit_incremental_hours",
    "OPENBILICLAW_SCHEDULER_LINUXDO_INCREMENTAL_HOURS": "linuxdo_incremental_hours",
    "OPENBILICLAW_SCHEDULER_V2EX_INCREMENTAL_HOURS": "v2ex_incremental_hours",
    "OPENBILICLAW_SCHEDULER_TIKTOK_INCREMENTAL_HOURS": "tiktok_incremental_hours",
}
_DEFAULT_AUTO_UPDATE_ALLOWED_REMOTES = [
    "https://github.com/whiteguo233/OpenBiliClaw.git",
    "git@github.com:whiteguo233/OpenBiliClaw.git",
]
_REMOTE_PROVIDER_FIELDS = {
    "openai": "llm.openai.api_key",
    "claude": "llm.claude.api_key",
    "gemini": "llm.gemini.api_key",
    "deepseek": "llm.deepseek.api_key",
    "openrouter": "llm.openrouter.api_key",
    "orcarouter": "llm.orcarouter.api_key",
    "requesty": "llm.requesty.api_key",
    "api_route": "llm.api_route.api_key",
    "cheaperinference": "llm.cheaperinference.api_key",
    # OpenCode Go subscription gateway (OpenAI-compatible, ``/inference/go``).
    "opencode_go": "llm.opencode_go.api_key",
    # v0.3.32+ — generic OpenAI-protocol-compatible provider (Groq /
    # Together / Azure OpenAI / vLLM / self-hosted, etc.). Distinct from
    # ``openai`` so users can run both in parallel (chat = openai for
    # gpt-5-nano, openai_compatible = Groq for fast Llama drafting).
    "openai_compatible": "llm.openai_compatible.api_key",
}
# Providers whose api_key may stay empty. Self-hosted OpenAI-compatible servers
# (vLLM, LM Studio, llama.cpp server, ...) often run without authentication;
# ``openai_compatible`` already requires an explicit base_url, and
# llm/registry.py sends a placeholder key so the OpenAI SDK can be built.
_KEY_OPTIONAL_PROVIDERS = frozenset({"openai_compatible"})


class ConfigError(ValueError):
    """Raised when required runtime configuration is missing or invalid."""


@dataclass(frozen=True)
class ConfigIssue:
    """A user-facing configuration problem."""

    field: str
    message: str
    severity: str = "warning"


@dataclass(frozen=True)
class LegacyConfigExportIssue:
    """One semantic loss required when projecting v2 LLM routing to v1."""

    code: str
    message: str


@dataclass(frozen=True)
class LegacyConfigExportReport:
    """Compatibility details for an explicit legacy-config export."""

    source_was_native: bool
    primary_instance_id: str = ""
    fallback_instance_id: str = ""
    issues: tuple[LegacyConfigExportIssue, ...] = ()

    @property
    def lossy(self) -> bool:
        """Return whether the old schema cannot express the full v2 intent."""
        return bool(self.issues)


@dataclass
class ConfigDiagnostics:
    """Supplementary information collected during config loading."""

    config_path: Path | None = None
    created_default_config: bool = False
    messages: list[str] = field(default_factory=list)
    issues: list[ConfigIssue] = field(default_factory=list)


@dataclass(frozen=True)
class InspirationBreadthParams:
    """Effective keyword-inspiration knobs derived from ``inspiration_breadth``.

    Phase-2 config collapse (13 → 4): the ten per-knob ``inspiration_*`` config
    fields were removed; consumers read this derived view instead. CLI one-shot
    overrides (``--limit`` / ``--interest-limit``) are applied on a copy of this
    object and injected via planner construction — never through config fields.
    """

    aspect_window_size: int
    interest_sample_size: int
    max_probe_searches_per_stage: int
    platforms_per_probe: int
    riskcontrolled_probe_budget: int
    search_pages_per_probe: int
    search_results_per_query: int
    max_seeds_per_aspect: int
    max_keywords_per_platform: int


_INSPIRATION_BREADTH_TIERS: dict[str, InspirationBreadthParams] = {
    "low": InspirationBreadthParams(
        aspect_window_size=16,
        interest_sample_size=3,
        max_probe_searches_per_stage=6,
        platforms_per_probe=1,
        riskcontrolled_probe_budget=2,
        search_pages_per_probe=1,
        search_results_per_query=3,
        max_seeds_per_aspect=2,
        max_keywords_per_platform=8,
    ),
    "medium": InspirationBreadthParams(
        aspect_window_size=_DEFAULT_INSPIRATION_ASPECT_WINDOW_SIZE,
        interest_sample_size=_DEFAULT_INSPIRATION_INTEREST_SAMPLE_SIZE,
        max_probe_searches_per_stage=_DEFAULT_INSPIRATION_MAX_PROBE_SEARCHES_PER_STAGE,
        platforms_per_probe=_DEFAULT_INSPIRATION_PLATFORMS_PER_PROBE,
        riskcontrolled_probe_budget=_DEFAULT_INSPIRATION_RISKCONTROLLED_PROBE_BUDGET,
        search_pages_per_probe=_DEFAULT_INSPIRATION_SEARCH_PAGES_PER_PROBE,
        search_results_per_query=_DEFAULT_INSPIRATION_SEARCH_RESULTS_PER_QUERY,
        max_seeds_per_aspect=_DEFAULT_INSPIRATION_MAX_SEEDS_PER_ASPECT,
        max_keywords_per_platform=_DEFAULT_INSPIRATION_MAX_KEYWORDS_PER_PLATFORM,
    ),
    "high": InspirationBreadthParams(
        aspect_window_size=48,
        interest_sample_size=8,
        max_probe_searches_per_stage=20,
        platforms_per_probe=3,
        riskcontrolled_probe_budget=8,
        search_pages_per_probe=2,
        search_results_per_query=8,
        max_seeds_per_aspect=5,
        max_keywords_per_platform=16,
    ),
}

# The ten collapsed ``[discovery]`` keys (hard-removed, no compat shim). A
# raw-config scan surfaces a removal notice through the diagnostics channel.
_REMOVED_INSPIRATION_DISCOVERY_KEYS: tuple[str, ...] = (
    "inspiration_aspect_window_size",
    "inspiration_interest_sample_size",
    "inspiration_max_probe_searches_per_stage",
    "inspiration_platforms_per_probe",
    "inspiration_riskcontrolled_probe_budget",
    "inspiration_search_pages_per_probe",
    "inspiration_search_results_per_query",
    "inspiration_max_seeds_per_aspect",
    "inspiration_max_expansions_per_seed",
    "inspiration_max_keywords_per_platform",
)

# Keys removed for their own, non-breadth reason; each carries its own notice so
# an old config gets an actionable message instead of a silent drop.
_REMOVED_DISCOVERY_KEY_MESSAGES: dict[str, str] = {
    "keenable_api_key": (
        "`keenable_api_key` 已移除：Keenable grounding 固定使用匿名免费端点，无需 API Key，"
        "该值被忽略，请删除这一行。"
    ),
}


def derive_inspiration_breadth_params(breadth: object) -> InspirationBreadthParams:
    """Return the effective inspiration knobs for a breadth tier.

    Raises :class:`ConfigError` for anything but ``low`` / ``medium`` / ``high``.
    """

    tier = str(breadth or "").strip().lower()
    params = _INSPIRATION_BREADTH_TIERS.get(tier)
    if params is None:
        raise ConfigError(
            f"discovery.inspiration_breadth 必须是 low / medium / high，收到 {breadth!r}。"
        )
    return params


def _removed_discovery_key_issues(raw: dict[str, Any]) -> list[ConfigIssue]:
    discovery_raw = raw.get("discovery")
    if not isinstance(discovery_raw, dict):
        return []
    issues = [
        ConfigIssue(
            field=f"discovery.{key}",
            message=(
                f"`{key}` 已移除，值被忽略，请改用 `inspiration_breadth`（low / medium / high）。"
            ),
        )
        for key in _REMOVED_INSPIRATION_DISCOVERY_KEYS
        if key in discovery_raw
    ]
    issues.extend(
        ConfigIssue(field=f"discovery.{key}", message=message)
        for key, message in _REMOVED_DISCOVERY_KEY_MESSAGES.items()
        if key in discovery_raw
    )
    return issues


@dataclass
class LLMProviderConfig:
    """Configuration for a single LLM provider."""

    api_key: str = ""
    model: str = ""
    base_url: str = ""
    auth_mode: str = ""
    # OpenAI-protocol endpoint selector: "" / "chat_completions" →
    # /v1/chat/completions (default); "responses" → /v1/responses. Some
    # third-party gateways expose GPT models only via the Responses API
    # (issue #72). Honored by [llm.openai] and [llm.openai_compatible];
    # ignored by all other providers.
    api_flavor: str = ""
    http_referer: str = ""
    x_title: str = ""
    # Balanced provider-native reasoning default.  LLMService overrides channel
    # extraction/scoring/copy callers to ""; adapters disable thinking or use
    # the cheapest supported approximation. Generic OpenAI-compatible routes
    # honor an explicitly configured non-empty value as an advisory
    # pass-through; configurations that predate that behavior are loaded with
    # an empty value so upgrades do not start sending a new request field.
    # Ollama ignores this field.
    reasoning_effort: str = "medium"
    # Ollama-only: context window (tokens). 0 = use Ollama's server default
    # (usually 4096) via the OpenAI-compat ``/v1`` shim. When >0, chat routes
    # through Ollama's native ``/api/chat`` so ``options.num_ctx`` actually
    # applies — the ``/v1`` shim silently ignores it, truncating large batch
    # prompts and breaking structured-JSON output. Ignored by all other
    # providers. See OllamaProvider._complete_native.
    num_ctx: int = 0


@dataclass
class LLMInstanceConfig(LLMProviderConfig):
    """One independently callable chat endpoint.

    The mapping key in ``LLMConfig.instances`` is the stable routing identity.
    ``provider_type`` selects the wire adapter while ``name`` is presentation
    only, so multiple instances may share one provider type without colliding.
    """

    name: str = ""
    provider_type: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class JevContextLimits:
    """Operator-confirmed dual token limits bound to one exact model ID."""

    max_request_tokens: int
    max_state_question_tokens: int


@dataclass
class JevDecisionConfig:
    """Independent Jev settings; a local saved token takes precedence over env.

    Enabling the client does not enable a recommendation or filtering route.
    ``max_attempts`` includes the initial request. Timeout and attempt defaults
    are conservative initial transport budgets, not a measured latency SLA.
    """

    enabled: bool = False
    model: str = "jev-1.13.0"
    api_key_env: str = "TYPESAFE_API_KEY"
    api_key: str = field(default="", repr=False)
    endpoint_url: str = "https://api.typesafe.ai/v1/systemone"
    timeout_seconds: float = 2.0
    max_attempts: int = 2
    context_limits: dict[str, JevContextLimits] = field(default_factory=dict)


@dataclass
class DecisionProvidersConfig:
    """Provider settings independent of chat and embedding configuration."""

    jev: JevDecisionConfig = field(default_factory=JevDecisionConfig)


@dataclass
class DecisionConfig:
    """Typed decision-provider configuration, without business routing."""

    providers: DecisionProvidersConfig = field(default_factory=DecisionProvidersConfig)


@dataclass
class DirectorConfig:
    """Recommendation rollout and orchestration policy, independent of filtering."""

    mode: str = "off"
    strategy: str = "agent_jev"
    decision_provider: str = "jev"
    planning_horizon_screens: int = 3
    plan_ttl_seconds: int = 300
    planning_budget_seconds: float = 20.0
    decision_budget_seconds: float = 8.0
    max_decision_calls: int = 10
    max_candidates: int = 40


@dataclass
class SemanticFilterConfig:
    """Opt-in discovery rejection evidence; enforcement needs versioned calibration.

    The threshold is a conservative shadow starting point, NOT a calibrated
    quality claim. Enforce requires an operator's calibration tag bound to the
    exact pinned provider model; provider swaps must reopen calibration.
    """

    mode: str = "off"
    provider: str = "jev"
    refusal_threshold: float = 1.0
    calibration_tag: str = ""
    calibration_model: str = ""
    max_candidates_per_cycle: int = 30
    max_calls_per_cycle: int = 1
    decision_budget_seconds: float = 2.0


@dataclass
class JevEvaluationConfig:
    """Pure typed evaluator vocabulary and conservative UTF-8 wire budgets.

    These byte guards are engineering headroom, not tokenizer measurements or
    quality calibration. Unknown is adapter-owned and never a configurable label.
    """

    topic_labels: list[str] = field(
        default_factory=lambda: [
            "科技",
            "编程",
            "科学",
            "游戏",
            "影视",
            "音乐",
            "动漫",
            "生活",
            "美食",
            "旅行",
            "运动",
            "财经",
            "教育",
            "历史",
            "社会",
            "艺术",
            "其他",
        ]
    )
    franchise_labels: list[str] = field(default_factory=list)
    # Zero adapts to the selected model. Existing explicit values remain
    # operator-owned stricter guards; they never redefine model capacity.
    max_state_question_bytes: int = 0
    max_request_bytes: int = 0
    # Bounded packing search, not a native question cap or quality calibration.
    # Dual model budgets choose the actual batch; do not stop at four when a
    # larger operator-confirmed window can fit more complete candidates.
    # Native Jev has no independent question-count cap; zero leaves that guard
    # to the dual context budgets. A complete candidate currently needs 8 questions.
    max_candidates_per_request: int = 64
    max_questions_per_request: int = 0
    max_question_bytes: int = 0
    max_calls: int = 32
    budget_seconds: float = 30.0


@dataclass
class EmbeddingConfig:
    """Embedding model configuration.

    v0.3.32+ owns its own ``api_key`` / ``base_url`` so the embedding
    provider is fully independent from ``[llm].default_provider`` and the
    chat-side ``[llm.<name>]`` blocks. Fallback to other embedding
    providers or chat-side credentials is opt-in via ``fallback_enabled``.
    """

    provider: str = ""  # Empty = embedding disabled until explicitly configured
    model: str = ""
    api_key: str = ""
    base_url: str = ""
    output_dimensionality: int = 1024
    similarity_threshold: float = 0.82
    fallback_enabled: bool = False
    fallback_provider: str = ""
    # Optional cover image embedding (image-only vectors in the same space
    # as text). Requires a multimodal embedding model such as
    # gemini-embedding-2 or dashscope qwen3-vl-embedding. Default off so
    # local bge-m3 / text-only paths pay zero extra cost.
    multimodal_enabled: bool = False
    # L2 persistent cache byte budget (0 = unlimited). When set, the cache
    # evicts inactive/legacy namespaces first, then oldest active rows, once
    # usage crosses high_watermark, and stops at low_watermark. Vectors are
    # stored as compact float32 blobs regardless; this bounds disk growth for
    # long-running discovery/warmup cycles.
    cache_max_bytes: int = 0
    cache_high_watermark: float = 0.9
    cache_low_watermark: float = 0.7


@dataclass
class ModuleLLMConfig:
    """Per-module LLM route.

    ``inherit`` / ``chain`` are the v2 instance-routing contract. ``provider``
    / ``model`` remain for reading and serving legacy configurations.
    """

    provider: str = ""
    model: str = ""
    inherit: bool = True
    chain: list[str] = field(default_factory=list)


@dataclass
class PriceOverrideConfig:
    """One user-supplied per-provider/model price (issue #353 follow-up).

    Values are per 1M tokens in ``currency``. Overrides always win over the
    bundled catalog and are never touched by sync.
    """

    provider: str = ""
    model: str = ""
    input: float = 0.0
    output: float = 0.0
    cache_read: float | None = None
    cache_write: float | None = None
    currency: str = "USD"


@dataclass
class PricingConfig:
    """Price-catalog settings layered over the static pricing table."""

    # USD/CNY snapshot used to convert catalog prices. Kept explicit so a
    # historical cost row never changes when the rate does.
    usd_cny_rate: float = 7.2
    # Empty = bundled ``openbiliclaw/llm/pricing_catalog.json``.
    catalog_path: str = ""
    overrides: list[PriceOverrideConfig] = field(default_factory=list)


@dataclass
class LLMConfig:
    """LLM configuration with global defaults and per-module overrides."""

    default_provider: str = "deepseek"
    concurrency: int = DEFAULT_LLM_CONCURRENCY
    timeout: int = _DEFAULT_LLM_TIMEOUT
    # Calibration factor between the static ``llm.pricing`` table and the
    # provider invoice (issue #353). 1.0 = trust the table; 2.0 = the real
    # bill is ~2x the estimate. Applied when writing ``llm_usage`` so the
    # daily spend cap and ``openbiliclaw cost`` agree with each other.
    cost_multiplier: float = 1.0
    # Reorder same-model instances in the chain by their current catalog
    # price (issue #353 follow-up). Off by default: model order/quality stays
    # exactly as configured, and different models are never swapped.
    cost_aware_routing: bool = False
    pricing: PricingConfig = field(default_factory=PricingConfig)
    # Non-empty = chat fallback on. There is no separate enable flag: the
    # legacy ``fallback_enabled`` bool was never consulted by the fallback
    # chain and has been removed (stale keys in old config.toml are ignored).
    fallback_provider: str = ""
    # v2 routing is opt-in on load and becomes authoritative after the new
    # settings UI saves ``instances`` / ``default_chain``. Keeping an explicit
    # marker distinguishes a deliberately empty v2 draft from a legacy config
    # whose fixed provider tables should be projected into instances.
    instance_routing: bool = False
    builtin_providers_version: int = 2
    instances: dict[str, LLMInstanceConfig] = field(default_factory=dict)
    default_chain: list[str] = field(default_factory=list)
    openai: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    claude: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    gemini: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    deepseek: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    ollama: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    openrouter: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # v0.3.32+ generic OpenAI-protocol-compatible provider. Always
    # requires an explicit base_url (otherwise it would just be ``openai``).
    openai_compatible: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # OrcaRouter model-routing gateway (OpenAI-compatible, ``sk-orca-`` key).
    orcarouter: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # Requesty LLM gateway (OpenAI-compatible).
    requesty: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # API Route multi-model gateway (OpenAI-compatible).
    api_route: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # Cheaper Inference LLM gateway (OpenAI-compatible, ``ci_live_`` key).
    cheaperinference: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    # OpenCode Go subscription gateway (OpenAI-compatible). Requests carry a
    # stable ``x-opencode-session`` header and a self-identifying user agent.
    opencode_go: LLMProviderConfig = field(default_factory=LLMProviderConfig)
    embedding: EmbeddingConfig = field(default_factory=EmbeddingConfig)
    # Per-module overrides (empty = use global default)
    soul: ModuleLLMConfig = field(default_factory=ModuleLLMConfig)
    discovery: ModuleLLMConfig = field(default_factory=ModuleLLMConfig)
    recommendation: ModuleLLMConfig = field(default_factory=ModuleLLMConfig)
    evaluation: ModuleLLMConfig = field(default_factory=ModuleLLMConfig)
    # Official-build Sponsored Runtime. Disabled in source deployments; the
    # settings are installed process-wide by ``load_config_with_diagnostics``.
    sponsored: SponsoredRuntimeSettings = field(default_factory=SponsoredRuntimeSettings)


_LLM_PROVIDER_CONFIG_FIELDS = tuple(field_.name for field_ in fields(LLMProviderConfig))
_LLM_INSTANCE_CONFIG_FIELDS = tuple(field_.name for field_ in fields(LLMInstanceConfig))
_LLM_MODULE_BUCKETS = ("soul", "discovery", "recommendation", "evaluation")


def _copy_provider_to_instance(
    provider_type: str,
    provider: LLMProviderConfig,
    *,
    name: str | None = None,
    model: str | None = None,
) -> LLMInstanceConfig:
    values = {
        field_name: getattr(provider, field_name) for field_name in _LLM_PROVIDER_CONFIG_FIELDS
    }
    if model is not None:
        values["model"] = model
    return LLMInstanceConfig(
        **values,
        name=name or _LLM_PROVIDER_DISPLAY_NAMES.get(provider_type, provider_type),
        provider_type=provider_type,
        enabled=True,
    )


def _legacy_provider_is_visible(
    llm: LLMConfig,
    provider_type: str,
    provider: LLMProviderConfig,
) -> bool:
    """Return whether a fixed legacy provider is a real endpoint candidate.

    Historical example configs wrote a default model into every fixed
    provider block. Treating those template-only blocks as enabled v2
    instances makes an otherwise valid legacy config impossible to save:
    every unused remote template then fails API-key validation. Project only
    providers that legacy routing actually references or that carry usable
    credentials. Ollama is the credential-free exception.
    """
    referenced = {
        str(llm.default_provider or "").strip().lower(),
        str(llm.fallback_provider or "").strip().lower(),
    }
    for bucket in _LLM_MODULE_BUCKETS:
        route = getattr(llm, bucket)
        referenced.add(str(route.provider or "").strip().lower())
    if provider_type in referenced:
        return True

    model = str(provider.model or "").strip()
    if str(provider.api_key or "").strip():
        if model:
            return True
        if provider_type not in _warned_legacy_empty_model_providers:
            _warned_legacy_empty_model_providers.add(provider_type)
            logger.warning(
                "config: [llm.%s] has api_key but empty model; "
                "not projecting it as a legacy instance",
                provider_type,
            )
        return False
    if provider_type == "openai" and str(provider.auth_mode or "").strip().lower() == "codex_oauth":
        return True
    if provider_type == "gemini" and bool(
        os.environ.get("GOOGLE_API_KEY", "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()
    ):
        if model:
            return True
        if provider_type not in _warned_legacy_empty_model_providers:
            _warned_legacy_empty_model_providers.add(provider_type)
            logger.warning(
                "config: [llm.gemini] has environment API key but empty model; "
                "not projecting it as a legacy instance",
            )
        return False
    return provider_type == "ollama" and bool(model or str(provider.base_url or "").strip())


def builtin_siliconflow_instance(model: str = "Qwen/Qwen3-8B") -> LLMInstanceConfig:
    """An immutable built-in endpoint using the ordinary instance contract."""
    return LLMInstanceConfig(
        name=f"硅基流动 · {model.removeprefix('Qwen/')}（免费）",
        provider_type="siliconflow_free",
        model=model,
    )


def _with_builtin_siliconflow_instances(
    instances: dict[str, LLMInstanceConfig],
) -> dict[str, LLMInstanceConfig]:
    """Keep saved identities; make both fixed models available without routing them."""
    result = dict(instances)
    for preferred, model in (
        ("siliconflow-free", "Qwen/Qwen3-8B"),
        ("siliconflow-free-qwen35-4b", "Qwen/Qwen3.5-4B"),
    ):
        if any(i.provider_type == "siliconflow_free" and i.model == model for i in result.values()):
            continue
        instance_id = preferred
        suffix = 2
        while instance_id in result:
            instance_id = f"{preferred}-{suffix}"
            suffix += 1
        result[instance_id] = builtin_siliconflow_instance(model)
    return result


def migrate_sponsored_provider_config(llm: LLMConfig, *, seed_preset: bool = False) -> None:
    """Translate the retired global switch into explicit, ordered routes once.

    Never insert a paid fallback unless the old configuration allowed it.
    Existing module overrides survive and take effect under ordinary routing.
    ``seed_preset`` is retained for source compatibility; both fixed entries
    are now always present, independent of their inclusion in a route.
    """
    from dataclasses import replace

    if llm.sponsored.enabled:
        settings = llm.sponsored
        instances = effective_llm_instances(llm)
        previous_chain = effective_llm_default_chain(llm)
        routes = effective_llm_routes(llm)
        free_chain: list[str] = []
        models = [settings.model]
        if settings.fallback_to_other_free_model:
            models.append(
                "Qwen/Qwen3.5-4B" if settings.model == "Qwen/Qwen3-8B" else "Qwen/Qwen3-8B"
            )
        for index, model in enumerate(models):
            preferred = "siliconflow-free" if index == 0 else "siliconflow-free-backup"
            instance_id = preferred
            suffix = 2
            while (
                instance_id in instances
                and instances[instance_id].provider_type != "siliconflow_free"
            ):
                instance_id = f"{preferred}-{suffix}"
                suffix += 1
            instances[instance_id] = builtin_siliconflow_instance(model)
            if index:
                instances[instance_id].name = "硅基流动（免费备用）"
            free_chain.append(instance_id)
        # Template-only legacy endpoints were previously ignored by the switch.
        # Preserve them as disabled editable entries rather than reject migration.
        for instance in instances.values():
            if (
                not settings.fallback_to_user_provider
                and instance.provider_type in _REMOTE_PROVIDER_FIELDS
                and (
                    (
                        not instance.api_key.strip()
                        and (
                            instance.provider_type not in _KEY_OPTIONAL_PROVIDERS
                            or not instance.base_url.strip()
                        )
                    )
                    or not instance.model.strip()
                )
                and not (instance.provider_type == "openai" and instance.auth_mode == "codex_oauth")
                and not (instance.provider_type == "gemini" and _gemini_api_key_from_env())
            ):
                instance.enabled = False
        llm.instances = instances
        llm.default_chain = free_chain
        if settings.fallback_to_user_provider:
            llm.default_chain.extend(
                i
                for i in previous_chain
                if i not in free_chain and i in instances and instances[i].enabled
            )
        for bucket, route in routes.items():
            setattr(llm, bucket, route)
        llm.instance_routing = True
        if settings.embedding_mode == "cloud":
            llm.embedding = replace(
                llm.embedding,
                provider="siliconflow_free",
                model="BAAI/bge-m3",
                api_key="",
                base_url="",
                output_dimensionality=1024,
                fallback_enabled=False,
                fallback_provider="",
                multimodal_enabled=False,
            )
        elif llm.embedding.provider != "ollama":
            llm.embedding = replace(
                llm.embedding,
                provider="ollama",
                model="bge-m3",
                api_key="",
                base_url="http://127.0.0.1:11434/v1",
                output_dimensionality=1024,
                fallback_enabled=False,
                fallback_provider="",
                multimodal_enabled=False,
            )
        llm.sponsored = replace(settings, enabled=False)
        llm.builtin_providers_version = 1
    if llm.instance_routing:
        if llm.builtin_providers_version < 2:
            # Earlier releases allowed editing/duplicating a free endpoint. Keep
            # its model and first identity, remapping duplicate route references.
            aliases: dict[str, str] = {}
            by_model: dict[str, str] = {}
            for instance_id, instance in list(llm.instances.items()):
                if instance.provider_type != "siliconflow_free":
                    continue
                if instance.model not in {"Qwen/Qwen3-8B", "Qwen/Qwen3.5-4B"}:
                    continue  # Invalid models remain visible to validation.
                if instance.model in by_model:
                    aliases[instance_id] = by_model[instance.model]
                    del llm.instances[instance_id]
                else:
                    by_model[instance.model] = instance_id
                    llm.instances[instance_id] = builtin_siliconflow_instance(instance.model)
            llm.default_chain = list(dict.fromkeys(aliases.get(i, i) for i in llm.default_chain))
            for bucket in _LLM_MODULE_BUCKETS:
                route = getattr(llm, bucket)
                route.chain = list(dict.fromkeys(aliases.get(i, i) for i in route.chain))
        llm.instances = _with_builtin_siliconflow_instances(llm.instances)
        llm.builtin_providers_version = 2


def uses_siliconflow_free(llm: LLMConfig, *, include_embedding: bool = True) -> bool:
    """Whether a routed LLM instance or the independent embedding uses the SDK."""
    if llm.sponsored.enabled or (
        include_embedding and llm.embedding.provider == "siliconflow_free"
    ):
        return True
    chain = effective_llm_default_chain(llm)
    for route in effective_llm_routes(llm).values():
        if not route.inherit:
            chain.extend(route.chain)
    instances = effective_llm_instances(llm)
    return any(
        i in instances and instances[i].enabled and instances[i].provider_type == "siliconflow_free"
        for i in chain
    )


def effective_llm_instances(llm: LLMConfig) -> dict[str, LLMInstanceConfig]:
    """Return authoritative v2 instances or a lossless legacy projection.

    This helper never mutates ``llm``. Merely loading an old config therefore
    does not rewrite it; the desktop settings page receives the projection and
    explicitly opts into v2 when it submits the new shape.
    """
    if llm.instance_routing:
        return _with_builtin_siliconflow_instances(llm.instances)

    projected = _with_builtin_siliconflow_instances({})
    for provider_type in sorted(_SUPPORTED_CHAT_PROVIDERS):
        provider = getattr(llm, provider_type)
        if _legacy_provider_is_visible(llm, provider_type, provider):
            projected[provider_type] = _copy_provider_to_instance(provider_type, provider)

    default_provider = str(llm.default_provider or "").strip().lower()
    if default_provider in _SUPPORTED_CHAT_PROVIDERS and default_provider not in projected:
        projected[default_provider] = _copy_provider_to_instance(
            default_provider,
            getattr(llm, default_provider),
        )

    # A legacy module may pin a different model on the same provider. In v2 an
    # instance is a complete endpoint (including model), so preserve that intent
    # as a derived endpoint instead of smuggling a per-call model override into
    # the new chain.
    for bucket in _LLM_MODULE_BUCKETS:
        route = getattr(llm, bucket)
        provider_type = str(route.provider or default_provider).strip().lower()
        model = str(route.model or "").strip()
        if not model or provider_type not in _SUPPORTED_CHAT_PROVIDERS:
            continue
        base = getattr(llm, provider_type)
        existing = projected.get(provider_type)
        if existing is not None and existing.model.strip() == model:
            continue
        instance_id = f"legacy-{bucket}"
        projected[instance_id] = _copy_provider_to_instance(
            provider_type,
            base,
            name=f"{bucket} · {_LLM_PROVIDER_DISPLAY_NAMES.get(provider_type, provider_type)}",
            model=model,
        )
    return projected


def effective_llm_default_chain(llm: LLMConfig) -> list[str]:
    """Return the ordered global instance chain for native or legacy config."""
    if llm.instance_routing:
        return [str(item).strip().lower() for item in llm.default_chain if str(item).strip()]
    chain: list[str] = []
    for candidate in (llm.default_provider, llm.fallback_provider):
        instance_id = str(candidate or "").strip().lower()
        if instance_id and instance_id not in chain:
            chain.append(instance_id)
    return chain


def effective_llm_routes(llm: LLMConfig) -> dict[str, ModuleLLMConfig]:
    """Return module routes expressed with v2 instance chains."""
    if llm.instance_routing:
        return {bucket: getattr(llm, bucket) for bucket in _LLM_MODULE_BUCKETS}

    routes: dict[str, ModuleLLMConfig] = {}
    default_provider = str(llm.default_provider or "").strip().lower()
    projected = effective_llm_instances(llm)
    for bucket in _LLM_MODULE_BUCKETS:
        legacy = getattr(llm, bucket)
        provider_type = str(legacy.provider or default_provider).strip().lower()
        model = str(legacy.model or "").strip()
        if not legacy.provider.strip() and not model:
            routes[bucket] = ModuleLLMConfig(inherit=True)
            continue
        instance_id = provider_type
        derived_id = f"legacy-{bucket}"
        if model and derived_id in projected:
            instance_id = derived_id
        routes[bucket] = ModuleLLMConfig(
            provider=legacy.provider,
            model=legacy.model,
            inherit=False,
            chain=[instance_id] if instance_id else [],
        )
    return routes


def _copy_instance_to_provider(instance: LLMInstanceConfig) -> LLMProviderConfig:
    """Drop v2 identity fields while preserving the legacy endpoint fields."""
    return LLMProviderConfig(
        **{
            field_name: deepcopy(getattr(instance, field_name))
            for field_name in _LLM_PROVIDER_CONFIG_FIELDS
        }
    )


def _legacy_endpoint_signature(instance: LLMInstanceConfig) -> tuple[object, ...]:
    """Return fields a legacy per-module model override cannot change."""
    return tuple(
        getattr(instance, field_name)
        for field_name in _LLM_PROVIDER_CONFIG_FIELDS
        if field_name != "model"
    )


def project_config_to_legacy(config: Config) -> tuple[Config, LegacyConfigExportReport]:
    """Project native instance routing into the last fixed-provider schema.

    Legacy chat routing can express one endpoint per provider type, one global
    fallback of a *different* provider type, and one provider/model override per
    module. The projection is deterministic and reports every semantic collapse
    instead of silently claiming a lossless downgrade.
    """
    projected = deepcopy(config)
    llm = config.llm
    if not llm.instance_routing:
        return projected, LegacyConfigExportReport(
            source_was_native=False,
            primary_instance_id=str(llm.default_provider or "").strip().lower(),
            fallback_instance_id=str(llm.fallback_provider or "").strip().lower(),
        )

    issues: list[LegacyConfigExportIssue] = []
    enabled: dict[str, tuple[str, LLMInstanceConfig]] = {}
    disabled_ids: list[str] = []
    unsupported_ids: list[str] = []
    for raw_instance_id, instance in llm.instances.items():
        instance_id = str(raw_instance_id).strip().lower()
        provider_type = str(instance.provider_type or "").strip().lower()
        if not instance.enabled:
            disabled_ids.append(instance_id)
            continue
        if provider_type not in _SUPPORTED_CHAT_PROVIDERS:
            unsupported_ids.append(instance_id)
            continue
        enabled[instance_id] = (str(raw_instance_id), instance)

    if disabled_ids:
        issues.append(
            LegacyConfigExportIssue(
                code="disabled_instances_omitted",
                message=f"旧格式没有停用实例草稿，已省略：{', '.join(disabled_ids)}。",
            )
        )
    if unsupported_ids:
        issues.append(
            LegacyConfigExportIssue(
                code="unsupported_instances_omitted",
                message=f"旧格式无法保存这些未知 Provider 实例：{', '.join(unsupported_ids)}。",
            )
        )

    ordered_ids: list[str] = []
    for candidate in [
        *llm.default_chain,
        *llm.instances.keys(),
    ]:
        instance_id = str(candidate).strip().lower()
        if instance_id and instance_id not in ordered_ids:
            ordered_ids.append(instance_id)

    representatives: dict[str, tuple[str, LLMInstanceConfig]] = {}
    same_type_ids: dict[str, list[str]] = {}
    for instance_id in ordered_ids:
        entry = enabled.get(instance_id)
        if entry is None:
            continue
        _, instance = entry
        provider_type = str(instance.provider_type or "").strip().lower()
        same_type_ids.setdefault(provider_type, []).append(instance_id)
        representatives.setdefault(provider_type, (instance_id, instance))

    for provider_type, instance_ids in same_type_ids.items():
        if len(instance_ids) < 2:
            continue
        selected_id, _ = representatives[provider_type]
        omitted = [instance_id for instance_id in instance_ids if instance_id != selected_id]
        issues.append(
            LegacyConfigExportIssue(
                code="provider_instances_collapsed",
                message=(
                    f"旧格式每种 Provider 只能保留一个端点；`{provider_type}` 保留 "
                    f"`{selected_id}`，折叠：{', '.join(omitted)}。"
                ),
            )
        )

    valid_default_ids: list[str] = []
    invalid_default_ids: list[str] = []
    for candidate in llm.default_chain:
        instance_id = str(candidate).strip().lower()
        if instance_id in enabled:
            valid_default_ids.append(instance_id)
        elif instance_id:
            invalid_default_ids.append(instance_id)
    if invalid_default_ids:
        issues.append(
            LegacyConfigExportIssue(
                code="invalid_default_entries_omitted",
                message=(
                    "全局调用链中不存在、停用或不支持的实例已省略："
                    f"{', '.join(invalid_default_ids)}。"
                ),
            )
        )
    if not valid_default_ids:
        raise ValueError("无法导出旧格式：全局 LLM 调用链中没有可用实例。")

    primary_id = valid_default_ids[0]
    primary_instance = enabled[primary_id][1]
    primary_type = str(primary_instance.provider_type or "").strip().lower()
    fallback_id = ""
    for instance_id in valid_default_ids[1:]:
        instance = enabled[instance_id][1]
        if str(instance.provider_type or "").strip().lower() != primary_type:
            fallback_id = instance_id
            break

    representable_default_ids = {primary_id}
    if fallback_id:
        representable_default_ids.add(fallback_id)
    omitted_default_ids = [
        instance_id
        for instance_id in valid_default_ids
        if instance_id not in representable_default_ids
    ]
    if omitted_default_ids:
        issues.append(
            LegacyConfigExportIssue(
                code="default_chain_truncated",
                message=(
                    "旧格式的全局链最多只有“主 Provider + 一个不同类型备选”；"
                    f"已从全局链省略：{', '.join(omitted_default_ids)}。"
                ),
            )
        )

    projected_llm = projected.llm
    projected_llm.instance_routing = False
    projected_llm.instances = {}
    projected_llm.default_chain = []
    projected_llm.default_provider = primary_type
    projected_llm.fallback_provider = (
        str(enabled[fallback_id][1].provider_type or "").strip().lower() if fallback_id else ""
    )
    for provider_type in _SUPPORTED_CHAT_PROVIDERS:
        setattr(projected_llm, provider_type, LLMProviderConfig())
    for provider_type, (_, instance) in representatives.items():
        setattr(projected_llm, provider_type, _copy_instance_to_provider(instance))

    for bucket in _LLM_MODULE_BUCKETS:
        route = getattr(llm, bucket)
        if route.inherit:
            setattr(projected_llm, bucket, ModuleLLMConfig())
            continue

        route_ids = [
            str(candidate).strip().lower() for candidate in route.chain if str(candidate).strip()
        ]
        valid_route_ids = [instance_id for instance_id in route_ids if instance_id in enabled]
        invalid_route_ids = [instance_id for instance_id in route_ids if instance_id not in enabled]
        if invalid_route_ids:
            issues.append(
                LegacyConfigExportIssue(
                    code="invalid_module_entries_omitted",
                    message=(
                        f"`{bucket}` 模块链中不存在、停用或不支持的实例已省略："
                        f"{', '.join(invalid_route_ids)}。"
                    ),
                )
            )
        if not valid_route_ids:
            setattr(projected_llm, bucket, ModuleLLMConfig())
            issues.append(
                LegacyConfigExportIssue(
                    code="module_route_dropped",
                    message=f"`{bucket}` 模块没有可导出的实例，旧格式将改为继承全局链。",
                )
            )
            continue

        selected_route_id = valid_route_ids[0]
        selected_route_instance = enabled[selected_route_id][1]
        selected_route_type = str(selected_route_instance.provider_type or "").strip().lower()
        setattr(
            projected_llm,
            bucket,
            ModuleLLMConfig(
                provider=selected_route_type,
                model=str(selected_route_instance.model or ""),
            ),
        )
        if len(valid_route_ids) > 1:
            issues.append(
                LegacyConfigExportIssue(
                    code="module_chain_truncated",
                    message=(
                        f"旧格式的 `{bucket}` 模块没有独立 fallback；保留 "
                        f"`{selected_route_id}`，省略：{', '.join(valid_route_ids[1:])}。"
                    ),
                )
            )
        representative_id, representative = representatives[selected_route_type]
        if _legacy_endpoint_signature(selected_route_instance) != _legacy_endpoint_signature(
            representative
        ):
            issues.append(
                LegacyConfigExportIssue(
                    code="module_endpoint_rebound",
                    message=(
                        f"`{bucket}` 原本使用 `{selected_route_id}`，但旧格式只能复用 "
                        f"`{selected_route_type}` 的 `{representative_id}` 端点；"
                        "模块模型名会保留，Base URL / Token / 协议参数将随代表端点。"
                    ),
                )
            )

    return projected, LegacyConfigExportReport(
        source_was_native=True,
        primary_instance_id=primary_id,
        fallback_instance_id=fallback_id,
        issues=tuple(issues),
    )


def _gemini_api_key_from_env() -> str:
    """Return Gemini API key from official environment variables."""
    google_api_key = os.environ.get("GOOGLE_API_KEY", "").strip()
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    return google_api_key or gemini_api_key


@dataclass
class BilibiliConfig:
    """Bilibili connection configuration."""

    auth_method: str = "cookie"
    cookie: str = ""
    # Explicit proxy for Bilibili requests only. Empty (default) means
    # direct connection: the client ignores env/system proxies because
    # they routinely trip B站 risk control (valid cookie shows as "not
    # logged in"). Set only if your network cannot reach B站 directly.
    proxy: str = ""
    browser_executable: str = ""
    browser_headed: bool = False


@dataclass
class NetworkConfig:
    """Outbound proxy for OVERSEAS clients only.

    Applies to the LLM SDKs (OpenAI/Claude/Gemini/DeepSeek/OpenRouter/
    openai_compatible chat+embedding), YouTube (yt-dlp), Bangumi (api.bgm.tv
    is Cloudflare-fronted and resolves overseas), the GitHub updater, and
    Codex OAuth token refresh. Bangumi's cover CDN (lain.bgm.tv) is overseas
    too but rides the image cache's own ``trust_env`` path rather than this
    setting. CN-direct clients (bilibili / douyin /
    ollama / CN-CDN image cache) never consume it — that isolation is pinned
    by tests/test_network_proxy_isolation.py. This is deliberately distinct
    from ``[bilibili].proxy`` (which routes B站 requests and is rarely set).

    ``mode`` is one of ``system`` (default; inherit HTTP(S)_PROXY / OS
    settings), ``direct`` (ignore env/system proxies), or ``custom`` (use
    ``proxy`` explicitly). Accepted proxy schemes: http / https / socks5 /
    socks5h.

    The default is ``system`` because every consumer listed above is an
    overseas-only service. Under ``direct`` a mainland-China user's first
    run dies on an opaque timeout — before they could plausibly find this
    setting — even though their machine already has a working proxy. With
    no proxy configured, ``system`` behaves exactly like a direct
    connection, so users outside that situation lose nothing.

    Only the "never configured" case moves. An explicit ``mode`` on disk is
    always honored verbatim, including ``mode = "direct"``; the explicit /
    defaulted split is decided by key presence in ``_build_network_config``.

    See docs/plans/2026-07-11-network-proxy-config-spec.md.
    """

    mode: str = "system"
    proxy: str = ""


@dataclass
class SchedulerConfig:
    """Scheduler configuration."""

    enabled: bool = True
    pause_on_extension_disconnect: bool = False
    extension_disconnect_grace_seconds: int = _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS
    # Self-imposed per-window cap on daemon-owned background LLM calls. When
    # the cap is reached, ``ContinuousRefreshController`` pauses automatic
    # LLM/embedding loops until the window rolls over (or the user raises/clears
    # the cap / restarts the daemon). ``0`` disables the guard.
    llm_budget_max_calls: int = _DEFAULT_LLM_BUDGET_MAX_CALLS
    llm_budget_window_seconds: int = _DEFAULT_LLM_BUDGET_WINDOW_SECONDS
    # Money-side cap (issue #353). Call count cannot bound spend: 120 short
    # evaluations and 120 long generations differ by ~10x. Checked against
    # today's ``llm_usage.estimated_cost_cny`` before every LLM call.
    # ``<= 0`` disables the guard. ``budget_on_exceed``:
    #   pause — refuse background (auto) calls, keep interactive chat working
    #   stop  — refuse every call, including user-initiated ones
    #   warn  — allow everything, log + event once per day
    daily_budget_cny: float = _DEFAULT_DAILY_BUDGET_CNY
    budget_on_exceed: str = _DEFAULT_BUDGET_ON_EXCEED
    # Worst-case slice reserved per in-flight call so concurrent calls do not
    # all read the same accrued spend and pass the cap together.
    daily_budget_reserve_cny: float = 0.10
    # Peak-hour policy, driven by the rate catalog's tariff windows (or a
    # manual ``peak_hours`` override). ``off`` keeps the legacy always-run
    # behaviour; ``defer`` pauses maintenance and refill above the floor;
    # ``prefer`` pauses maintenance but always keeps refill fresh.
    peak_policy: str = _DEFAULT_PEAK_POLICY
    # Manual override "HH:MM-HH:MM,HH:MM-HH:MM" in
    # ``peak_timezone_offset_minutes`` local time. Empty = use the catalog.
    peak_hours: str = ""
    peak_timezone_offset_minutes: int = _DEFAULT_PEAK_TIMEZONE_OFFSET_MINUTES
    # Servable pool count at/above which refill is deferred during peak.
    # 0 defers refill regardless of inventory (not recommended).
    peak_refill_floor: int = _DEFAULT_PEAK_REFILL_FLOOR
    discovery_cron: str = "0 */8 * * *"
    pool_target_count: int = 300
    batch_platform_cap: int = field(default=0, kw_only=True)
    copy_ready_target_count: int = _DEFAULT_COPY_READY_TARGET_COUNT
    pool_source_shares: dict[str, int] = field(
        default_factory=lambda: dict(_DEFAULT_POOL_SOURCE_SHARES)
    )
    account_sync_interval_hours: int = 6
    # Extension-online periodic account bootstrap refresh is globally opt-in:
    # several browser-backed sources may need a foreground tab and steal focus.
    source_incremental_enabled: bool = False
    source_incremental_hours: int = _DEFAULT_SOURCE_INCREMENTAL_HOURS
    xhs_incremental_hours: int | None = None
    douyin_incremental_hours: int | None = _DEFAULT_DOUYIN_INCREMENTAL_HOURS
    youtube_incremental_hours: int | None = None
    zhihu_incremental_hours: int | None = None
    reddit_incremental_hours: int | None = None
    linuxdo_incremental_hours: int | None = None
    v2ex_incremental_hours: int | None = None
    tiktok_incremental_hours: int | None = None
    refresh_check_interval_seconds: int = _DEFAULT_REFRESH_CHECK_INTERVAL_SECONDS
    eval_min_batch_size: int = _DEFAULT_EVAL_MIN_BATCH_SIZE
    eval_max_wait_seconds: float = _DEFAULT_EVAL_MAX_WAIT_SECONDS
    signal_event_threshold: int = _DEFAULT_SIGNAL_EVENT_THRESHOLD
    # 2026-07-26: unit changed hours → minutes and both aligned to 3, so the
    # Bilibili main-discovery cadence matches every source producer's
    # ``min_interval_minutes``. A pool deficit is still the gate in front of
    # these; the interval is a floor, not a schedule. Legacy
    # ``*_refresh_hours`` keys are still read and converted on load.
    trending_refresh_minutes: int = _DEFAULT_TRENDING_REFRESH_MINUTES
    explore_refresh_minutes: int = _DEFAULT_EXPLORE_REFRESH_MINUTES
    discovery_limit: int = _DEFAULT_DISCOVERY_LIMIT
    delight_queue_limit: int = _DEFAULT_DELIGHT_QUEUE_LIMIT
    proactive_push_interval_seconds: int = _DEFAULT_PROACTIVE_PUSH_INTERVAL_SECONDS
    speculator_idle_interval_minutes: int = _DEFAULT_SPECULATOR_IDLE_INTERVAL_MINUTES
    # LLM-judged like/dislike topic consolidation (soul/consolidator.py).
    # Runs from the pipeline tick at most once per interval; dirty-check
    # and no-merge pair memory make steady-state runs nearly free.
    profile_consolidation_enabled: bool = True
    profile_consolidation_interval_hours: int = 12
    profile_consolidation_like_target_upper: int = 512
    profile_consolidation_like_target_soft: int = 450
    profile_consolidation_archive_enabled: bool = True
    speculation_interval_minutes: int = 10
    speculation_ttl_days: int = 3
    speculation_cooldown_days: int = 7
    speculation_confirmation_threshold: int = 3
    speculation_max_active: int = 5
    speculation_max_primary_interests: int = 15
    speculation_max_secondary_interests: int = 60
    avoidance_speculation_interval_minutes: int = 10
    avoidance_speculation_ttl_days: int = 3
    avoidance_speculation_cooldown_days: int = 7
    avoidance_speculation_confirmation_threshold: int = 3
    avoidance_speculation_max_active: int = 5
    feedback_batch_threshold: int = _DEFAULT_FEEDBACK_BATCH_THRESHOLD
    # 统一兴趣更新线（docs/plans/2026-07-27-unified-interest-line-spec.md）。
    # true 时 /api/feedback 把反馈喂进认知流水线快线，并让含 FEEDBACK 信号的
    # INTEREST 缓冲在达到 ``feedback_batch_threshold`` 时绕过最短间隔立即消费。
    # 2026-07-28 经真实 A/B 三道门与 A/A 噪声控制后默认开启；false 保留为
    # 逐字节回退到旧反馈批线的紧急开关。
    unified_interest_line: bool = True
    # Default off. The auto-updater pulls from GitHub releases and
    # restarts the backend when a newer version is detected, but it has
    # historically caused restart loops when the local
    # ``openbiliclaw.__version__`` drifts from the published release
    # tag. Opt-in only — set ``true`` in config.toml after the release
    # pipeline is reliable.
    auto_update_enabled: bool = False
    auto_update_check_interval_hours: int = _DEFAULT_AUTO_UPDATE_CHECK_INTERVAL_HOURS
    auto_update_allow_prerelease: bool = False
    auto_update_allowed_remotes: list[str] = field(
        default_factory=lambda: list(_DEFAULT_AUTO_UPDATE_ALLOWED_REMOTES)
    )


@dataclass
class DiscoveryConfig:
    """Unified keyword planner configuration (Discover backpressure, P1).

    Governs the double-buffered keyword store + merged keyword planner that
    replaces the per-platform search keyword generators. All knobs are gated
    behind ``unified_keyword_planner_enabled`` (default ON as of v0.3.124; set
    it ``false`` to fall back, byte-for-byte, to the legacy per-platform LLM
    generation path). See
    ``docs/plans/2026-06-14-discover-backpressure-refactor-design.md`` §6 for
    the parameter table these defaults come from. ``fetch_floor`` is NOT a
    field here — the planner reuses each platform's existing ``min_interval``.
    """

    # Master feature flag. True (default, v0.3.124+) runs the merged planner /
    # keyword store; False falls back to the legacy per-platform search keyword
    # generators (the path stays dormant and the fallback is byte-identical).
    unified_keyword_planner_enabled: bool = _DEFAULT_UNIFIED_KEYWORD_PLANNER_ENABLED
    # Per-platform keyword cache high/low watermarks. Generation fires when
    # pending < low and a real deficit exists; it refills up to high.
    kw_cache_high: int = _DEFAULT_KW_CACHE_HIGH
    kw_cache_low: int = _DEFAULT_KW_CACHE_LOW
    # Keywords generated per platform per merged LLM call.
    gen_batch: int = _DEFAULT_GEN_BATCH
    # Keywords atomically claimed per fetch.
    fetch_batch: int = _DEFAULT_FETCH_BATCH
    # Dedup history window: at most this many recent keywords, within this many
    # hours, are surfaced to the planner as "don't repeat".
    history_window_size: int = _DEFAULT_HISTORY_WINDOW_SIZE
    history_window_hours: int = _DEFAULT_HISTORY_WINDOW_HOURS
    # Claim lease: a claimed/executing keyword older than this is reclaimed to
    # pending (guards loop/task crashes leaking in-flight rows).
    claim_lease_minutes: int = _DEFAULT_CLAIM_LEASE_MINUTES
    # Keyword planner poll interval (seconds). Idle polls are near-zero cost.
    planner_poll_seconds: int = _DEFAULT_PLANNER_POLL_SECONDS
    # Plan staleness backstop: pending keywords older than this expire even if
    # the profile digest hasn't changed.
    plan_ttl_hours: int = _DEFAULT_PLAN_TTL_HOURS
    # Recent safe regular keywords may survive profile-digest churn without
    # losing their original generation provenance. 0 restores hard expiry.
    keyword_digest_grace_hours: int = _DEFAULT_KEYWORD_DIGEST_GRACE_HOURS
    # Search-inspired query brainstorming stage. Default on in hybrid mode:
    # the merged keyword planner keeps running while the inspiration flow adds
    # grounded adjacent concepts and metadata-bearing keywords.
    inspiration_search_enabled: bool = True
    inspiration_search_backends: tuple[str, ...] = _DEFAULT_INSPIRATION_SEARCH_BACKENDS
    # Direct API credentials for the Exa / You.com inspiration backends. When
    # present, the runtime calls the provider HTTP APIs directly instead of
    # shelling out to the optional ``mcporter`` Node CLI. Keep empty to use the
    # mcporter CLI fallback (or skip the backend when neither is available).
    exa_api_key: str = ""
    you_api_key: str = ""
    serply_api_key: str = ""
    # Optional experiment mode: when true and inspiration search is available,
    # due platforms skip the legacy merged keyword planner and are filled only
    # through the search-inspired flow.
    inspiration_replace_merged_keywords: bool = False
    # Breadth tier (low / medium / high) replacing the ten per-knob fields —
    # effective values come from ``derive_inspiration_breadth_params``.
    inspiration_breadth: str = _DEFAULT_INSPIRATION_BREADTH
    # Unified recommendation-pool admission floor. Source/provenance metadata
    # must never bypass this; explicit strategy thresholds live on candidates.
    admission_min_score: float = _DEFAULT_ADMISSION_MIN_SCORE
    # Desired candidate-evaluation workers. The approved inventory-safe
    # 3×30 design caps this at three (90 raw candidates in flight); runtime
    # also reserves one global LLM slot, so the effective count may be lower.
    candidate_eval_concurrency: int = _DEFAULT_CANDIDATE_EVAL_CONCURRENCY
    # Embedding pre-filter rollout for discovery evaluation. ``shadow`` logs
    # would-be filtered candidates without suppressing LLM evaluation.
    eval_prefilter_mode: str = _DEFAULT_EVAL_PREFILTER_MODE
    # Evaluator relevance backend: "llm" (default), "shadow" (LLM authoritative
    # with learned-vs-LLM audit), "learned" (learned relevance with LLM metadata),
    # or "jev" (pure text-only typed full evaluation with controlled metadata).
    eval_scorer: str = "llm"
    semantic_filter: SemanticFilterConfig = field(default_factory=SemanticFilterConfig)
    jev_evaluation: JevEvaluationConfig = field(default_factory=JevEvaluationConfig)
    # Optional cover-image evaluation. Kept off by default because it changes
    # LLM cost/latency and requires a vision-capable evaluation model.
    multimodal_evaluation_enabled: bool = False
    # User visual-profile bonus (P1): cluster liked/disliked cover embeddings
    # into taste centroids and nudge ranking by cover↔centroid similarity.
    # Requires [llm.embedding].multimodal_enabled + a multimodal embedding
    # model; independent of multimodal_evaluation_enabled (vision LLM eval).
    visual_profile_enabled: bool = False
    # Video keyframe bonus (P3): match the P1 taste centroids against actual
    # video frames (Bilibili's pre-generated videoshot sprites) instead of the
    # UP-chosen cover. Requires the same multimodal embedding prerequisites.
    keyframe_enabled: bool = False
    keyframe_max_frames: int = _DEFAULT_KEYFRAME_MAX_FRAMES
    keyframe_fetch_limit: int = _DEFAULT_KEYFRAME_FETCH_LIMIT
    # Danmaku text enrichment (P2): condense a video's danmaku into a semantic
    # summary and nudge ranking by summary↔interest similarity. Text-only, so
    # unlike the visual signals it needs no multimodal embedding model.
    danmaku_enabled: bool = False
    danmaku_fetch_limit: int = _DEFAULT_DANMAKU_FETCH_LIMIT
    danmaku_max_chars: int = _DEFAULT_DANMAKU_MAX_CHARS
    # Smaller batch for image-bearing evaluation calls.
    multimodal_batch_size: int = _DEFAULT_MULTIMODAL_BATCH_SIZE
    # Cover-image preprocessing bounds before sending to the evaluator.
    multimodal_image_max_px: int = _DEFAULT_MULTIMODAL_IMAGE_MAX_PX
    multimodal_image_quality: int = _DEFAULT_MULTIMODAL_IMAGE_QUALITY
    multimodal_image_timeout_seconds: int = _DEFAULT_MULTIMODAL_IMAGE_TIMEOUT_SECONDS


@dataclass
class AutostartConfig:
    """Boot autostart configuration."""

    enabled: bool = False
    manage_ollama: bool = True


@dataclass
class SourceDatePreferenceConfig:
    """Per-source recommendation publication-date filter fields.

    ``recommendation_date_preset = "all"`` keeps the legacy behavior for
    that source. Date strings use YYYY-MM-DD and the weight is the penalty
    applied to out-of-window candidates (kept for pool scoring/serving;
    discovery filters out-of-window candidates before LLM evaluation).
    """

    recommendation_date_preset: str = "all"
    recommendation_date_start: str = ""
    recommendation_date_end: str = ""
    recommendation_date_weight: float = 0.5


@dataclass
class XiaohongshuSourceConfig(SourceDatePreferenceConfig):
    """Xiaohongshu source-specific configuration.

    Content discovery and metadata extraction happens entirely in the
    user's browser via the Chrome extension (passive collection +
    background-tab tasks). No sidecar or backend crawling needed.
    """

    # XHS is opt-in because it requires the browser extension and a logged-in
    # browser session. Init --yes-xhs or the settings page can enable it later.
    enabled: bool = False
    # Extension-online periodic account bootstrap is opt-in per source. It may
    # open a foreground browser tab, so it defaults to off even when the global
    # scheduler.source_incremental_enabled master switch is on.
    incremental_enabled: bool = False
    # Max Soul-driven search tasks the backend may enqueue per day.
    daily_search_budget: int = 20
    # Max creator-subscription fetch tasks per day.
    daily_creator_budget: int = 0
    # Minimum seconds the backend permits between extension-dispatched
    # search/creator task claims. This is a target: each claim applies stable
    # ±25% jitter and persists the resulting next-claim time centrally.
    task_interval_seconds: int = 1200
    # Minimum gap between two producer runs for this source. Keep production
    # aligned with the 20-minute claim target; queue backlog is separately
    # bounded before the producer claims or generates more keywords.
    min_interval_minutes: int = 20


@dataclass
class DouyinSourceConfig(SourceDatePreferenceConfig):
    """Douyin direct-cookie discovery configuration.

    Initialization bootstrap still uses the browser extension. These
    settings only control optional backend discovery jobs that read a
    user-supplied Douyin cookie from the environment.
    """

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    mode: str = "direct"
    cookie_env: str = "OPENBILICLAW_DOUYIN_COOKIE"
    daily_search_budget: int = 0
    daily_hot_budget: int = 0
    daily_feed_budget: int = 0
    request_interval_seconds: int = 2
    # Minimum gap between two producer runs for this source. Most established
    # sources use a 3-minute cadence; risk-controlled anonymous sources may
    # choose a larger floor. Per-run size is still bounded by
    # ``[scheduler].discovery_limit`` and each branch's daily budget.
    min_interval_minutes: int = 3


@dataclass
class YoutubeSourceConfig(SourceDatePreferenceConfig):
    """YouTube source-specific configuration.

    YouTube steady-state discovery runs through a backend-direct runtime
    producer. The budget knobs cap per-day execution units: search
    queries, trending fetch breadth, and subscribed-channel breadth.
    """

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    daily_search_budget: int = 0
    daily_trending_budget: int = 0
    daily_channel_budget: int = 0
    request_interval_seconds: int = 2
    min_interval_minutes: int = 3


@dataclass
class TiktokSourceConfig(SourceDatePreferenceConfig):
    """TikTok experimental source configuration.

    TikTok steady-state discovery runs through a backend-direct runtime
    producer. Two backends exist, selected by ``mode``: the signed web API
    backend (``sources/tiktok_web.py``, guest identity, no login needed;
    ``auto`` default with yt-dlp fallback) and the yt-dlp backend
    (``sources/tiktok.py``). yt-dlp ships no TikTok *search* extractor and
    guest keyword search is gated upstream, so keyword-planner words are
    mapped onto hashtags instead of a search endpoint. ``tags`` /
    ``creators`` seed the two listing strategies; the budget knobs cap
    per-day execution units. A login cookie (``cookie_env`` /
    ``data/tiktok_cookie.json``) is optional and unlocks keyword search.
    """

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    # Backend selector: "auto" (web with yt-dlp fallback) | "web" | "ytdlp".
    mode: str = "auto"
    # Env var holding an optional TikTok login cookie; data/tiktok_cookie.json
    # is the fallback. Guest identity remains a legitimate mode without it.
    cookie_env: str = "OPENBILICLAW_TIKTOK_COOKIE"
    # Geo parameters sent with every web API request; they should match the
    # proxy egress region. When TikTok gates every response (empty body +
    # ``tt_orcas_res: 1``), these two are the first thing to check.
    region: str = "JP"
    tz_name: str = "Asia/Tokyo"
    # Baseline hashtags for the tag strategy (without the leading ``#``).
    tags: tuple[str, ...] = ()
    # TikTok creator handles for the user strategy (``@`` prefix optional).
    creators: tuple[str, ...] = ()
    # For-You feed pulls per day (high-visibility surface; kept small).
    daily_feed_budget: int = 3
    # Keyword search runs per day. Search only works with a login cookie and
    # logged-in scraping carries account risk (TikTok ToS), so it is off
    # unless a cookie is configured; the budget stays small regardless.
    daily_search_budget: int = 3
    daily_tag_budget: int = 0
    daily_user_budget: int = 0
    request_interval_seconds: int = 2
    min_interval_minutes: int = 3


@dataclass
class TwitterSourceConfig(SourceDatePreferenceConfig):
    """X (Twitter) direct-cookie discovery configuration.

    Steady-state discovery is server-side cookie replay (search / For-You /
    creator), mirroring the Douyin-direct path. The X producer reads the
    budget / interval knobs below to throttle the three strategies and to
    keep the high-visibility For-You feed to a low daily cadence. ``0`` daily
    budgets mean "no per-day cap" (each due run is bounded by the runtime
    deficit), matching the Douyin / YouTube producer convention.
    """

    enabled: bool = False
    mode: str = "cookie"
    cookie_env: str = "OPENBILICLAW_X_COOKIE"
    daily_search_budget: int = 0
    daily_feed_budget: int = 0
    daily_creator_budget: int = 0
    request_interval_seconds: int = 3
    min_interval_minutes: int = 3


@dataclass
class ZhihuSourceConfig(SourceDatePreferenceConfig):
    """Zhihu plugin-backed discovery configuration.

    Zhihu discovery runs in the browser extension so it can reuse the user's
    logged-in browser session. The backend only enqueues search tasks and stores
    returned candidates in the unified discovery pool.
    """

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    source_modes: tuple[str, ...] = ("search", "hot", "feed", "creator", "related")
    daily_search_budget: int = 0
    daily_hot_budget: int = 0
    daily_feed_budget: int = 0
    daily_creator_budget: int = 0
    daily_related_budget: int = 0
    request_interval_seconds: int = 3
    min_interval_minutes: int = 3


@dataclass
class RedditSourceConfig(SourceDatePreferenceConfig):
    """Reddit discovery configuration.

    Reddit currently depends on a logged-in session instead of a reliable
    anonymous API. ``backend="rdt"`` is the default steady-state discovery and
    event-smoke backend; ``extension`` remains available for OpenBiliClaw
    browser-plugin tasks and is still required for bootstrap saved / upvoted /
    subscribed initialization signals.
    """

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    backend: str = "rdt"
    source_modes: tuple[str, ...] = ("search", "hot", "subreddit", "related")
    daily_search_budget: int = 300
    daily_hot_budget: int = 300
    daily_subreddit_budget: int = 300
    daily_related_budget: int = 300
    request_interval_seconds: int = 3
    min_interval_minutes: int = 3


@dataclass
class BangumiSourceConfig(SourceDatePreferenceConfig):
    """Bangumi official anonymous API discovery configuration."""

    enabled: bool = False
    username: str = ""
    # Optional Bangumi personal access token (https://next.bgm.tv/demo/access-token).
    # When set, discovery/init resolve the account via /v0/me and read private
    # collections with a Bearer header. Empty means the historical anonymous
    # public-username path. Never log the value — only presence/length.
    access_token: str = ""
    subject_types: tuple[str, ...] = ("anime", "book", "game")
    source_modes: tuple[str, ...] = ("search", "ranked", "latest")
    daily_search_budget: int = 300
    daily_ranked_budget: int = 100
    daily_latest_budget: int = 100
    request_interval_seconds: int = 1
    min_interval_minutes: int = 3
    bootstrap_limit: int = 300


@dataclass
class GitHubSourceConfig(SourceDatePreferenceConfig):
    """GitHub public-repository discovery with an optional personal token.

    Anonymous repository search is always available. ``username`` scopes the
    public starred-repository bootstrap without proving ownership, while an
    optional PAT can identify the current account through ``GET /user`` and
    raise GitHub's public API rate limits. The integration is deliberately
    public-only: neither the token nor this config unlock private repositories.
    """

    enabled: bool = False
    username: str = ""
    access_token: str = ""
    # Security boundary: GitHub credentials may come from this one explicitly
    # namespaced variable only. Generic GITHUB_TOKEN / GH_TOKEN variables often
    # belong to unrelated developer tooling and must never be captured.
    token_env: str = "OPENBILICLAW_GITHUB_TOKEN"
    source_modes: tuple[str, ...] = ("search", "ranked", "latest")
    daily_search_budget: int = 120
    daily_ranked_budget: int = 60
    daily_latest_budget: int = 60
    # Anonymous repository search is limited to 10 requests/minute.
    request_interval_seconds: int = 6
    min_interval_minutes: int = 10
    bootstrap_limit: int = 300
    bootstrap_max_pages: int = 10


@dataclass
class LinuxdoSourceConfig(SourceDatePreferenceConfig):
    """Linux.do browser-extension discovery and account-signal configuration."""

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    source_modes: tuple[str, ...] = ("search", "hot", "feed", "creator", "related")
    daily_search_budget: int = 0
    daily_hot_budget: int = 0
    daily_feed_budget: int = 0
    daily_creator_budget: int = 0
    daily_related_budget: int = 0
    request_interval_seconds: int = 3
    min_interval_minutes: int = 3
    bootstrap_limit: int = 300


@dataclass
class V2EXSourceConfig(SourceDatePreferenceConfig):
    """V2EX public discovery configuration with an optional PAT."""

    enabled: bool = False
    # Per-source periodic account bootstrap switch. Defaults off; the global
    # scheduler.source_incremental_enabled master must also be enabled.
    incremental_enabled: bool = False
    username: str = ""
    access_token: str = ""
    token_env: str = "OPENBILICLAW_V2EX_TOKEN"
    chat_use_network: bool = False
    source_modes: tuple[str, ...] = ("search", "node", "tab", "hot", "latest")
    tab_modes: tuple[str, ...] = ("tech", "creative", "qna")
    node_allowlist: tuple[str, ...] = ()
    node_blocklist: tuple[str, ...] = ("sandbox",)
    node_downweight: tuple[str, ...] = ("promotions", "jobs", "deals")
    daily_search_budget: int = 120
    daily_node_budget: int = 180
    daily_tab_budget: int = 80
    daily_hot_budget: int = 40
    daily_latest_budget: int = 40
    request_interval_seconds: int = 2
    min_interval_minutes: int = 5
    detail_fetch_limit: int = 15
    reply_enrichment_limit: int = 10
    max_topic_chars: int = 6000
    max_reply_digest_chars: int = 1200
    max_profile_nodes: int = 12
    bootstrap_topics_limit: int = 100
    bootstrap_replies_limit: int = 300
    bootstrap_favorites_limit: int = 300
    bootstrap_max_pages_per_scope: int = 20


@dataclass
class WeiboSourceConfig(SourceDatePreferenceConfig):
    """Weibo public discovery and init-only browser bootstrap configuration."""

    enabled: bool = False
    source_modes: tuple[str, ...] = ("search", "hot", "creator")
    daily_search_budget: int = 60
    daily_hot_budget: int = 10
    daily_creator_budget: int = 30
    request_interval_seconds: int = 3
    min_interval_minutes: int = 10


@dataclass
class WebSourceConfig(SourceDatePreferenceConfig):
    """Global kill switch and transport ceilings for public Web recipes.

    The switch defaults on because creating an explicit, validated recipe is
    the opt-in action.  Pool policy still reserves no Web capacity while the
    database contains no enabled Web recipe.
    """

    enabled: bool = True
    request_timeout_seconds: int = 15
    max_response_bytes: int = 2_097_152
    max_redirects: int = 5
    lease_seconds: int = 300


@dataclass
class InstagramSourceConfig(SourceDatePreferenceConfig):
    """Instagram browser-task discovery and personal-signal configuration."""

    enabled: bool = False
    source_modes: tuple[str, ...] = ("topic", "creator")
    daily_topic_budget: int = 60
    daily_creator_budget: int = 30
    request_interval_seconds: int = 3
    min_interval_minutes: int = 10
    bootstrap_limit: int = 300


V2EX_ALLOWED_SOURCE_MODES = frozenset({"search", "node", "tab", "hot", "latest"})
V2EX_CONFIG_INTEGER_LIMITS: dict[str, tuple[int, int]] = {
    "daily_search_budget": (0, 100_000),
    "daily_node_budget": (0, 100_000),
    "daily_tab_budget": (0, 100_000),
    "daily_hot_budget": (0, 100_000),
    "daily_latest_budget": (0, 100_000),
    "request_interval_seconds": (0, 60),
    "min_interval_minutes": (0, 1440),
    "detail_fetch_limit": (0, 100),
    "reply_enrichment_limit": (0, 100),
    "max_topic_chars": (100, 20_000),
    "max_reply_digest_chars": (100, 10_000),
    "max_profile_nodes": (1, 100),
    "bootstrap_topics_limit": (1, 1000),
    "bootstrap_replies_limit": (1, 5000),
    "bootstrap_favorites_limit": (1, 5000),
    "bootstrap_max_pages_per_scope": (1, 100),
}
_V2EX_LIST_MAX_ITEMS = {
    "source_modes": 5,
    "tab_modes": 32,
    "node_allowlist": 256,
    "node_blocklist": 256,
    "node_downweight": 256,
}
_V2EX_LIST_MAX_LENGTH = {
    "source_modes": 16,
    "tab_modes": 64,
    "node_allowlist": 128,
    "node_blocklist": 128,
    "node_downweight": 128,
}
_V2EX_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

GITHUB_ALLOWED_SOURCE_MODES = frozenset({"search", "ranked", "latest"})
GITHUB_TOKEN_ENV = "OPENBILICLAW_GITHUB_TOKEN"
GITHUB_CONFIG_INTEGER_LIMITS: dict[str, tuple[int, int]] = {
    "daily_search_budget": (0, 100_000),
    "daily_ranked_budget": (0, 100_000),
    "daily_latest_budget": (0, 100_000),
    "request_interval_seconds": (0, 60),
    "min_interval_minutes": (0, 1440),
    "bootstrap_limit": (1, 1000),
    "bootstrap_max_pages": (1, 100),
}


@dataclass
class BilibiliSourceConfig(SourceDatePreferenceConfig):
    """Bilibili discovery source switch."""

    enabled: bool = True
    # Minimum gap between two producer runs for this source. Aligned to 3
    # minutes across every source (2026-07-26) so pool replenishment has one
    # cadence instead of eight; the per-run size is still bounded by
    # ``[scheduler].discovery_limit`` and each branch's daily budget.
    min_interval_minutes: int = 3


@dataclass
class SourcesConfig:
    """Multi-source content adapters configuration.

    Contains platform-level discovery switches and the generic browser options
    for non-Bilibili web adapters. The browser options here are independent of
    ``bilibili.browser`` (which controls the agent-browser CLI used by
    Bilibili login/QR flows).
    """

    # URL of a pre-launched Chrome DevTools endpoint, e.g.
    # ``http://127.0.0.1:9222``. When set, the web adapter connects via
    # Playwright ``chromium.connect_over_cdp`` and reuses that Chrome's
    # logged-in session. When empty, falls back to agent-browser CLI.
    browser_cdp_url: str = ""
    # Whether to launch a headed agent-browser (fallback path only).
    browser_headed: bool = False
    bilibili: BilibiliSourceConfig = field(default_factory=BilibiliSourceConfig)
    xiaohongshu: XiaohongshuSourceConfig = field(default_factory=XiaohongshuSourceConfig)
    douyin: DouyinSourceConfig = field(default_factory=DouyinSourceConfig)
    youtube: YoutubeSourceConfig = field(default_factory=YoutubeSourceConfig)
    tiktok: TiktokSourceConfig = field(default_factory=TiktokSourceConfig)
    twitter: TwitterSourceConfig = field(default_factory=TwitterSourceConfig)
    zhihu: ZhihuSourceConfig = field(default_factory=ZhihuSourceConfig)
    reddit: RedditSourceConfig = field(default_factory=RedditSourceConfig)
    bangumi: BangumiSourceConfig = field(default_factory=BangumiSourceConfig)
    github: GitHubSourceConfig = field(default_factory=GitHubSourceConfig)
    linuxdo: LinuxdoSourceConfig = field(default_factory=LinuxdoSourceConfig)
    v2ex: V2EXSourceConfig = field(default_factory=V2EXSourceConfig)
    weibo: WeiboSourceConfig = field(default_factory=WeiboSourceConfig)
    instagram: InstagramSourceConfig = field(default_factory=InstagramSourceConfig)
    web: WebSourceConfig = field(default_factory=WebSourceConfig)


@dataclass
class StorageConfig:
    """Storage configuration."""

    db_path: str = "data/openbiliclaw.db"


@dataclass
class SavedSyncConfig:
    """External platform save synchronization."""

    auto_sync_enabled: bool = False


@dataclass
class LoggingConfig:
    """Logging configuration."""

    level: str = "INFO"
    file_level: str = "DEBUG"
    directory: str = "logs"
    filename: str = "openbiliclaw.log"
    # v0.3.30+ 默认 100 MB(从 1024 降下来)。daemon 长跑场景历史 1 GB 太大,
    # 本机磁盘动辄被占几 GB。100 MB × 2 备份 = 200 MB,足够 1-2 周的 INFO 级日志。
    # 调试时可调高到 500-1024;>0 时启用轮转,设为 0 表示不轮转(仅调试用)。
    max_file_size_mb: int = 100
    # 保留的历史日志份数;至少为 1 才会真正轮转(0 会让 RotatingFileHandler 完全不轮转)。
    # 默认 1:每个 file_path 磁盘占用封顶在 `max_file_size_mb * 2`。
    backup_count: int = 1
    # v0.3.30+: ``logs/`` 目录里的 *unmanaged* 文件(start 脚本 stdout
    # redirect / 一次性 init 日志 / 旧版本残留 等)的总磁盘预算(MB)。启动
    # 时如果整个 logs/ 目录(含 unmanaged)超过这个值,从最老的 unmanaged
    # 文件开始删,直到回到预算内。设 0 关闭。默认 500 MB。
    aggregate_budget_mb: int = 500
    # 单个 unmanaged 日志文件超过这个 MB 数,启动时直接 truncate 到 0。
    # 抓 ``backend-restart.log`` 这类被脚本无限 append 但项目代码控制不到的
    # 文件。设 0 关闭。默认 200 MB。
    unmanaged_truncate_mb: int = 200
    # ``logs/`` 目录里超过这个天数的 *unmanaged* 文件,启动时直接删除。
    # 设 0 关闭。默认 30 天。
    unmanaged_max_age_days: int = 30

    @property
    def directory_path(self) -> Path:
        """Resolved log directory path."""
        path = Path(self.directory)
        if not path.is_absolute():
            path = _project_root() / path
        return path

    @property
    def file_path(self) -> Path:
        """Resolved full log file path."""
        return self.directory_path / self.filename


@dataclass
class SoulPreferenceConfig:
    """Preference-layer toggles.

    ``satisfaction_filter_enabled``: v0.3.x event-satisfaction signal —
    when True, the preference analyzer ignores passive negative events
    such as quick-exit while retaining explicit dislike feedback as
    disliked_topics evidence.
    """

    satisfaction_filter_enabled: bool = True


# Posture-gate save-time enforce readiness thresholds (spec §Phase 3, r4/R3-3).
# Calibrated to the single-user shadow cadence (~1-3 gate calls/day): 14 days of
# observation, ≥10 valid judgements, and recent coverage in the last 7 days.
# Revisit after any provider/model swap (pitfall #3).
POSTURE_GATE_ENFORCE_MIN_OBSERVATION_DAYS = 14
POSTURE_GATE_ENFORCE_MIN_VALID_JUDGEMENTS = 10
# Recent-coverage gate: ≥1 valid judgement within the last 7 days.
POSTURE_GATE_ENFORCE_RECENT_WINDOW_DAYS = 7
POSTURE_GATE_ENFORCE_MIN_RECENT_COUNT = 1
_POSTURE_GATE_MODES = frozenset({"shadow", "enforce", "off"})
_TOPIC_LIFECYCLE_SERIALIZATION_MODES = frozenset({"off", "on"})
_COGNITION_PROMPT_VIEW_MODES = frozenset({"legacy", "compact-v1"})
# Free-text reply-style instruction (issue #255). Capped so a paste accident
# cannot blow up the user-facing prompt budgets.
MAX_SOUL_REPLY_STYLE_CHARS = 200
# Free-text full replacement for the dialogue prompt's tone block. Larger cap
# than reply_style because multi-line instructions are legitimate input.
MAX_SOUL_DIALOGUE_TONE_PROMPT_CHARS = 1000


@dataclass
class SoulConfig:
    """Soul engine knobs.

    ``posture_gate_mode``: deep-write consistency gate (spec §Phase 3).
    ``shadow`` (default) judges deep writes on an async side-channel without
    blocking; ``enforce`` gates synchronously; ``off`` is a full bypass whose
    behaviour is byte-identical to the pre-gate pipeline. ``enforce`` is only
    savable once shadow data proves ≥14 days of observation (save-time guard),
    unless ``posture_gate_force_enforce`` overrides it (documented risk).
    """

    preference: SoulPreferenceConfig = field(default_factory=SoulPreferenceConfig)
    # Provider-agnostic LLM input projections are rolled out independently per
    # cognition task. ``legacy`` is the byte-for-byte rollback path;
    # ``compact-v1`` removes internal event fields and duplicate profile
    # subtrees while preserving the model-visible evidence contract.
    preference_prompt_view: str = "legacy"
    awareness_prompt_view: str = "compact-v1"
    insight_prompt_view: str = "legacy"
    posture_gate_mode: str = "shadow"
    posture_gate_force_enforce: bool = False
    # Topic-lifecycle serialization (spec §Phase 4). ``off`` (default) keeps the
    # LLM-facing profile serialization byte-identical to the pre-lifecycle shape
    # (回放门); ``on`` excludes archived topics from that serialization. This is
    # the only "minimal consumption" of the topic state machine in this version.
    topic_lifecycle_serialization: str = "off"
    # Cognition-cycle prompt/output budgets (issue #169). These are the runtime
    # knobs for ``openbiliclaw.soul.cognition_cycle``'s module constants and let
    # small-context local models (qwen3.8-27B etc.) run without patching code.
    awareness_event_batch_size: int = _DEFAULT_COGNITION_AWARENESS_EVENT_BATCH_SIZE
    insight_note_batch_size: int = _DEFAULT_COGNITION_INSIGHT_NOTE_BATCH_SIZE
    cognition_max_tokens: int = _DEFAULT_COGNITION_MAX_TOKENS
    # Free-text reply-style instruction (issue #255). Empty (default) keeps
    # every user-facing prompt byte-identical; non-empty is appended as one
    # extra line to the tone block of the dialogue / recommendation-copy /
    # soul-profile prompts. Capped at MAX_SOUL_REPLY_STYLE_CHARS.
    reply_style: str = ""
    # Free-text full replacement for the Socratic-dialogue prompt's tone
    # block. Empty (default) keeps the dialogue prompt byte-identical;
    # non-empty (after strip) replaces the whole rendered tone block —
    # including any ``reply_style`` line — in the dialogue prompt only.
    # Newlines are preserved (multi-line is valid input). Capped at
    # MAX_SOUL_DIALOGUE_TONE_PROMPT_CHARS.
    dialogue_tone_prompt: str = ""


@dataclass
class AgentConfig:
    """Chat agent-loop knobs (「聊一聊」 multi-hop tool calling).

    ``loop_enabled`` gates the streaming agent chat endpoint
    (``POST /api/chat/agent/stream``); the legacy single-hop endpoints stay
    available either way. ``loop_max_steps`` caps the think → tool → observe
    hops per user turn; when exhausted the model is asked to wrap up and
    report progress. ``tool_result_max_chars`` bounds each tool result fed
    back into the prompt (longer results are truncated with a marker).
    ``session_title_enabled`` (M5) lets the backend auto-title new chat
    sessions from their first message via the LLM (falling back to a
    truncated message prefix); when false the truncated prefix is used
    directly.  ``task_max_steps`` (M6) caps the hops of one durable
    background task run — background tasks get a smaller budget than
    interactive turns since they run unattended.
    """

    loop_enabled: bool = True
    loop_max_steps: int = 64
    tool_result_max_chars: int = 4000
    session_title_enabled: bool = True
    task_max_steps: int = 32


@dataclass
class ApiAuthConfig:
    """Password gate required for LAN / remote access (see
    ``docs/plans/2026-05-30-web-password-auth-design.md``).

    When disabled, private APIs are trusted-local only. Enabling the gate
    allows authenticated remote access (see §4.1 for trusted-local rules).
    ``session_secret`` is auto-generated on first enable. The revocation epoch
    (``auth_epoch``) and password fingerprint live in SQLite, not here (§4.7).
    """

    enabled: bool = False
    password_hash: str = ""
    session_secret: str = ""
    session_ttl_hours: int = 0
    trust_loopback: bool = True
    trusted_proxies: list[str] = field(default_factory=list)
    allowed_bearer_origins: list[str] = field(default_factory=list)
    extension_access_enabled: bool = False
    extension_access_keys: list[str] = field(default_factory=list)
    extension_token_ttl_hours: int = _DEFAULT_EXTENSION_TOKEN_TTL_HOURS


@dataclass
class TlsProxyConfig:
    """Optional TLS reverse proxy for LAN / self-managed access.

    When ``enabled`` is true and ``cryptography`` is installed,
    ``serve-api`` prepares a TLS listener synchronously, then serves it in a
    background thread and forwards to the API.

    ``cert_dir`` defaults to ``{data_dir}/certs`` at runtime;
    leave empty to use the default.
    """

    enabled: bool = False
    port: int = 8443
    cert_dir: str = ""
    san_names: list[str] = field(default_factory=list)


@dataclass
class TailnetConfig:
    """Application-owned tailnet listener configuration.

    Persistent identity lives in the machine-local ``data/tailnet`` state
    directory. Enrollment keys are accepted only as a runtime bootstrap secret;
    neither belongs in the configuration file.
    """

    enabled: bool = False
    hostname: str = _DEFAULT_TAILNET_HOSTNAME


@dataclass
class ApiConfig:
    """Backend API server settings.

    ``host`` controls which network interface the server binds to.
    ``0.0.0.0`` (default) binds all interfaces so mobile devices on the
    same LAN can reach the ``/m/`` mobile web.  ``127.0.0.1`` restricts
    access to this machine only.
    """

    host: str = "0.0.0.0"
    port: int = 8420
    auth: ApiAuthConfig = field(default_factory=ApiAuthConfig)


@dataclass
class Config:
    """Root configuration for OpenBiliClaw."""

    language: str = "zh"
    data_dir: str = "data"
    api: ApiConfig = field(default_factory=ApiConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    decision: DecisionConfig = field(default_factory=DecisionConfig)
    director: DirectorConfig = field(default_factory=DirectorConfig)
    bilibili: BilibiliConfig = field(default_factory=BilibiliConfig)
    # Overseas-outbound proxy (LLM SDKs / YouTube / Bangumi / updater).
    # CN-direct clients never use it — see NetworkConfig docstring.
    network: NetworkConfig = field(default_factory=NetworkConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)
    scheduler: SchedulerConfig = field(default_factory=SchedulerConfig)
    # Top-level `[discovery]` carries the unified keyword planner / backpressure
    # knobs (P1). Distinct from `[llm.discovery]` (per-module provider override).
    discovery: DiscoveryConfig = field(default_factory=DiscoveryConfig)
    autostart: AutostartConfig = field(default_factory=AutostartConfig)
    saved_sync: SavedSyncConfig = field(default_factory=SavedSyncConfig)
    storage: StorageConfig = field(default_factory=StorageConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    # Top-level `[soul]` is distinct from `[llm.soul]` (per-module
    # provider override): this carries soul-engine behavior toggles.
    soul: SoulConfig = field(default_factory=SoulConfig)
    # Top-level `[agent]` carries the chat agent-loop budgets (M1).
    agent: AgentConfig = field(default_factory=AgentConfig)
    tls_proxy: TlsProxyConfig = field(default_factory=TlsProxyConfig)
    tailnet: TailnetConfig = field(default_factory=TailnetConfig)

    @property
    def data_path(self) -> Path:
        """Resolved data directory path."""
        p = Path(self.data_dir)
        if not p.is_absolute():
            p = _project_root() / p
        return p


def _project_root() -> Path:
    """Return the runtime project root used for config, data, and logs."""
    env_root = os.environ.get(_PROJECT_ROOT_ENV, "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()

    if _looks_like_project_root(_PROJECT_ROOT):
        return _PROJECT_ROOT

    cwd = Path.cwd().resolve()
    if any((cwd / filename).exists() for filename in [*_CONFIG_FILENAMES, "config.example.toml"]):
        return cwd

    return _PROJECT_ROOT


def _looks_like_project_root(path: Path) -> bool:
    """Return whether a path resembles the repository/runtime root."""
    return any(
        (path / marker).exists()
        for marker in ["pyproject.toml", "config.example.toml", "config.toml"]
    )


def _default_config_path() -> Path:
    """Return the default config.toml path."""
    return _project_root() / "config.toml"


def _config_example_path() -> Path:
    """Return the repository config example path."""
    return _project_root() / "config.example.toml"


def _ensure_default_config_file(diagnostics: ConfigDiagnostics) -> None:
    """Create config.toml from the example file when it is missing."""
    config_path = _default_config_path()
    diagnostics.config_path = config_path

    if config_path.exists():
        return

    example_path = _config_example_path()
    if not example_path.exists():
        diagnostics.messages.append(
            "未检测到 config.toml，且缺少 config.example.toml，当前使用内置默认配置。"
        )
        return

    shutil.copyfile(example_path, config_path)
    diagnostics.created_default_config = True
    diagnostics.messages.append(f"未检测到 config.toml，已自动生成模板文件：{config_path}。")


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Deep merge two dicts, override values take precedence."""
    merged = base.copy()
    for key, value in override.items():
        if key in merged and isinstance(merged[key], dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


_ENV_SCHEMA_CACHE: dict[str, Any] | None = None


def _build_env_schema_from_instance(obj: object) -> dict[str, Any]:
    """Build a schema tree from a default dataclass instance for env resolution.

    Branch nodes are dicts mapping TOML table keys to child schemas; leaf nodes
    store the default Python scalar type (``bool``, ``int``, ``float``, ``str``)
    or ``object`` for non-scalar leaves.
    """
    tree: dict[str, Any] = {}
    if not is_dataclass(obj):
        return tree
    for item in fields(obj):
        value = getattr(obj, item.name)
        if is_dataclass(value):
            tree[item.name] = _build_env_schema_from_instance(value)
        elif isinstance(value, bool):
            tree[item.name] = bool
        elif isinstance(value, int):
            tree[item.name] = int
        elif isinstance(value, float):
            tree[item.name] = float
        elif isinstance(value, str):
            tree[item.name] = str
        else:
            tree[item.name] = object
    return tree


def _env_schema_tree() -> dict[str, Any]:
    """Return the cached TOML schema tree used to resolve ``OPENBILICLAW_*`` env vars."""
    global _ENV_SCHEMA_CACHE
    if _ENV_SCHEMA_CACHE is not None:
        return _ENV_SCHEMA_CACHE
    tree = _build_env_schema_from_instance(Config())
    tree["general"] = {"language": str, "data_dir": str}
    if isinstance(tree.get("bilibili"), dict):
        tree["bilibili"]["browser"] = {"executable": str, "headed": bool}
    if isinstance(tree.get("sources"), dict):
        tree["sources"]["browser"] = {"cdp_url": str, "headed": bool}
    if isinstance(tree.get("llm"), dict):
        tree["llm"]["routes"] = {
            bucket: {"inherit": bool, "chain": object}
            for bucket in ("soul", "discovery", "recommendation", "evaluation")
        }
    _ENV_SCHEMA_CACHE = tree
    return tree


def _resolve_env_schema_path(
    remaining: str,
    schema: dict[str, Any],
) -> tuple[list[str], type[Any]] | None:
    """Resolve a lowercased ``OPENBILICLAW_*`` suffix against the schema tree.

    Matches longest keys first so snake_case keys like ``default_provider``,
    ``openai_compatible``, and ``plan_ttl_seconds`` stay intact instead of
    splitting on every underscore.
    """
    for key in sorted(schema, key=len, reverse=True):
        child = schema[key]
        if isinstance(child, dict):
            prefix = f"{key}_"
            if remaining.startswith(prefix):
                nested = _resolve_env_schema_path(remaining[len(prefix) :], child)
                if nested is not None:
                    nested_path, leaf_type = nested
                    return [key, *nested_path], leaf_type
        elif remaining == key:
            return [key], child if isinstance(child, type) else object
    return None


def _coerce_env_value(env_value: str, leaf_type: type[Any]) -> Any:
    """Coerce an environment string using the resolved schema leaf type."""
    if leaf_type is bool:
        return _coerce_bool(env_value, default=False)
    if leaf_type is int:
        try:
            return int(env_value.strip())
        except ValueError:
            return env_value
    if leaf_type is float:
        try:
            parsed = float(env_value.strip())
        except ValueError:
            return env_value
        return parsed if math.isfinite(parsed) else env_value
    return env_value


def _apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply environment variable overrides using schema-aware key splitting.

    Environment variables follow the pattern: ``OPENBILICLAW_SECTION_KEY``,
    supporting snake_case sections and keys such as
    ``OPENBILICLAW_LLM_DEFAULT_PROVIDER=claude`` or
    ``OPENBILICLAW_DIRECTOR_PLAN_TTL_SECONDS=60``.
    """
    prefix = "OPENBILICLAW_"
    schema = _env_schema_tree()
    for env_key, env_value in os.environ.items():
        if not env_key.startswith(prefix):
            continue
        if env_key == "OPENBILICLAW_RUNTIME_DATA_DIR":
            # Internal parent -> child fence: a hot-respawn must retain the
            # parent's migration-locked path even if the saved data_dir awaits
            # a full application restart. Disk-only reads ignore this override.
            if env_value.strip():
                raw.setdefault("general", {})["data_dir"] = env_value
            continue
        # Auth vars are multi-word (PASSWORD_HASH, SESSION_TTL_HOURS, …); the
        # dedicated `_build_api_auth` / `_build_tls_proxy` / `_build_tailnet`
        # builders read these explicitly, so skip them here.
        if (
            env_key in API_AUTH_ENV_VARS
            or env_key in TLS_PROXY_ENV_VARS
            or env_key in TAILNET_ENV_VARS
            or env_key in _TAILNET_RUNTIME_ENV_VARS
            or env_key in _IMAGE_SERVICE_WIRING_ENV_VARS
        ):
            continue
        incremental_field = _SOURCE_INCREMENTAL_ENV_FIELDS.get(env_key)
        if incremental_field is not None:
            scheduler = raw.setdefault("scheduler", {})
            if isinstance(scheduler, dict):
                scheduler[incremental_field] = env_value
            continue
        suffix = env_key[len(prefix) :].lower()
        resolved = _resolve_env_schema_path(suffix, schema)
        if resolved is None:
            continue
        parts, leaf_type = resolved
        current: Any = raw
        for part in parts[:-1]:
            if not isinstance(current, dict):
                current = None
                break
            nested = current.get(part)
            if nested is None:
                nested = {}
                current[part] = nested
            elif not isinstance(nested, dict):
                # The name collides with a scalar setting: ignore the override
                # instead of raising from every later ``load_config()``.
                current = None
                break
            current = nested
        if not isinstance(current, dict):
            continue
        current[parts[-1]] = _coerce_env_value(env_value, leaf_type)
    return raw


def _filter_dataclass_kwargs(
    cls: type[Any],
    raw: dict[str, Any],
    *,
    section: str,
) -> dict[str, Any]:
    """Drop unknown keys before ``cls(**kwargs)`` so a newer-branch field
    (or a typo) cannot crash ``load_config`` with a bare TypeError.

    Logs one WARNING per ignored key, naming the TOML section and key so
    the user can clean up after a version rollback. Known fields keep their
    raw values; callers still apply type coercion after this filter.
    """
    if not isinstance(raw, dict):
        return {}
    known = {item.name for item in fields(cls)}
    unknown = sorted(key for key in raw if key not in known)
    for key in unknown:
        logger.warning(
            "config: [%s].%s ignored (unknown key for this version)",
            section,
            key,
        )
    return {key: value for key, value in raw.items() if key in known}


def _warn_suspicious_budgets(sources: SourcesConfig) -> None:
    """Warn once per process for per-source budgets that look like misused toggles.

    ``daily_*_budget`` is a per-UTC-day source-work cap, not an on/off switch;
    ``0`` means unlimited. Individual producers define whether work means
    retained candidates or upstream requests. A value of 1–4 almost always
    means the user typed ``1`` to "enable" a source and unknowingly throttled it.
    """
    source_configs: list[tuple[str, Any]] = [
        ("xiaohongshu", sources.xiaohongshu),
        ("douyin", sources.douyin),
        ("youtube", sources.youtube),
        ("tiktok", sources.tiktok),
        ("twitter", sources.twitter),
        ("zhihu", sources.zhihu),
        ("reddit", sources.reddit),
        ("bangumi", sources.bangumi),
        ("github", sources.github),
        ("linuxdo", sources.linuxdo),
        ("weibo", sources.weibo),
        ("instagram", sources.instagram),
    ]
    for source_name, source_config in source_configs:
        for source_field in fields(source_config):
            name = source_field.name
            if not (name.startswith("daily_") and name.endswith("_budget")):
                continue
            value = getattr(source_config, name)
            if not isinstance(value, int) or isinstance(value, bool):
                continue
            if not (_SUSPICIOUS_BUDGET_LOW <= value <= _SUSPICIOUS_BUDGET_HIGH):
                continue
            # The shipped default cannot be a misused toggle — TikTok's official
            # daily_feed_budget/daily_search_budget default is 3, which sits in
            # the suspicious 1-4 band. A hand-written non-default still warns.
            if source_field.default is not MISSING and value == source_field.default:
                continue
            key = f"sources.{source_name}.{name}"
            if key in _warned_budget_keys:
                continue
            _warned_budget_keys.add(key)
            logger.warning(
                "config: %s=%d — 这是每日保留候选条数上限,不是开关;想不限条数请设为 0"
                if source_name == "instagram"
                else "config: %s=%d — 这是每日任务次数上限,不是开关;想不限次数请设为 0",
                key,
                value,
            )


# Whitelist for [network].proxy. httpx[socks] (pyproject) covers socks5/socks5h;
# http/https cover CONNECT proxies. Anything else (ftp, socks4, bare host) is a
# user error we reject at save time rather than silently ignore (pitfall rule 7).
_OUTBOUND_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
_OUTBOUND_PROXY_MODES = frozenset({"direct", "system", "custom"})


def normalize_outbound_proxy_mode(value: str) -> str:
    """Normalize an overseas routing mode, or raise a user-facing error."""
    mode = value.strip().lower()
    if mode not in _OUTBOUND_PROXY_MODES:
        raise ValueError("网络代理模式仅支持 direct / system / custom")
    return mode


def normalize_outbound_proxy(value: str) -> str:
    """Normalize an overseas-outbound proxy URL, or raise ``ValueError``.

    Returns ``""`` for empty/whitespace input (proxy disabled). Otherwise
    strips surrounding whitespace, lowercases the scheme, and validates that
    the scheme is whitelisted and a host is present. The raise message is a
    user-facing Chinese reason surfaced directly in the settings UI.
    """
    text = value.strip()
    if not text:
        return ""
    parsed = urlparse(text)
    scheme = parsed.scheme.lower()
    if scheme not in _OUTBOUND_PROXY_SCHEMES:
        raise ValueError(
            f"代理协议不支持:{parsed.scheme or '(缺少协议)'};仅支持 http / https / socks5 / socks5h"
        )
    if not parsed.hostname:
        raise ValueError("代理地址缺少主机名,请填写形如 socks5://127.0.0.1:1080 的地址")
    # Preserve userinfo/host/port/path verbatim; only the scheme is lowercased.
    return f"{scheme}{text[len(parsed.scheme) :]}"


def normalize_tailnet_hostname(value: object) -> str:
    """Return a canonical DNS label for the embedded tailnet node.

    Tailscale accepts a hostname rather than a fully-qualified domain name.
    Keeping this to one strict 1..63-character DNS label prevents dots,
    underscores, control characters, and ambiguous leading/trailing hyphens
    from reaching the helper process.
    """

    if not isinstance(value, str):
        raise ConfigError("tailnet.hostname: 必须是 1..63 字符的 DNS label")
    hostname = value.strip().lower()
    if not _TAILNET_HOSTNAME_RE.fullmatch(hostname):
        raise ConfigError(
            "tailnet.hostname: 必须是 1..63 字符的 DNS label，"
            "首尾只能是字母或数字，中间只能包含字母、数字或连字符"
        )
    return hostname


def _build_network_config(raw: dict[str, Any]) -> NetworkConfig:
    """Assemble ``NetworkConfig`` from the raw ``[network]`` table.

    The ``mode`` **key's presence** — not its resolved value — separates a
    deliberate choice from an unset one. Absent means the user never
    configured overseas routing, so it takes the ``system`` default (see
    :class:`NetworkConfig`); present is honored verbatim, so an explicit
    ``mode = "direct"`` keeps ignoring env/system proxies. ``mode`` reaches
    here from ``config.toml`` and from ``OPENBILICLAW_NETWORK_MODE``, which
    ``_apply_env_overrides`` injects into this same table — an env var is
    an explicit choice too, and lands on the present branch for free.

    Invalid on-disk values are logged at WARNING and dropped to the empty
    default rather than crashing load (pitfall rule 4 clamp-to-default); the
    save-time API guard is what rejects invalid *writes* with a 400. Both
    invalid-value clamps below deliberately land on ``direct`` rather than
    on the ``system`` field default: the user did write *something* there,
    and refusing to silently start routing their traffic through an
    inherited env proxy is the conservative reading of a broken value.
    """
    network_raw = raw.get("network", {})
    if not isinstance(network_raw, dict):
        network_raw = {}
    proxy_raw = str(network_raw.get("proxy", "") or "")
    try:
        proxy = normalize_outbound_proxy(proxy_raw)
    except ValueError as exc:
        logger.warning("config: [network].proxy 非法已忽略(%s):%s", proxy_raw, exc)
        proxy = ""
    mode_present = "mode" in network_raw
    mode_raw = str(network_raw.get("mode", "") or "")
    if not mode_present:
        # Backward-compatible migration: legacy non-empty [network].proxy was
        # explicitly configured by the user and therefore remains custom.
        # Everything else is genuinely unconfigured and takes the default.
        mode = "custom" if proxy else "system"
    else:
        try:
            mode = normalize_outbound_proxy_mode(mode_raw)
        except ValueError as exc:
            logger.warning("config: [network].mode 非法已回退 direct(%s):%s", mode_raw, exc)
            mode = "direct"
    if mode == "custom" and not proxy:
        logger.warning("config: [network].mode=custom 但 proxy 为空,已回退 direct")
        mode = "direct"
    return NetworkConfig(mode=mode, proxy=proxy)


def _optional_non_negative_float(value: object) -> float | None:
    if not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _build_pricing_config(raw: object) -> PricingConfig:
    """Parse ``[llm.pricing]`` (rate catalog + user price overrides)."""

    if not isinstance(raw, dict):
        return PricingConfig()
    usd_cny_rate = _normalize_scheduler_float(
        raw.get("usd_cny_rate"),
        default=7.2,
        min_value=1.0,
        max_value=50.0,
    )
    catalog_path = str(raw.get("catalog_path") or "").strip()
    overrides: list[PriceOverrideConfig] = []
    raw_overrides = raw.get("overrides")
    if isinstance(raw_overrides, list):
        for item in raw_overrides:
            if not isinstance(item, dict):
                continue
            provider = str(item.get("provider") or "").strip()
            model = str(item.get("model") or "").strip()
            if not provider or not model:
                continue
            input_rate = _optional_non_negative_float(item.get("input"))
            output_rate = _optional_non_negative_float(item.get("output"))
            if input_rate is None or output_rate is None:
                logger.warning(
                    "config: [llm.pricing.overrides] %s/%s 缺少合法 input/output，已忽略",
                    provider,
                    model,
                )
                continue
            currency = str(item.get("currency") or "USD").strip().upper()
            if currency not in {"USD", "CNY"}:
                currency = "USD"
            overrides.append(
                PriceOverrideConfig(
                    provider=provider,
                    model=model,
                    input=input_rate,
                    output=output_rate,
                    cache_read=_optional_non_negative_float(item.get("cache_read")),
                    cache_write=_optional_non_negative_float(item.get("cache_write")),
                    currency=currency,
                )
            )
    return PricingConfig(
        usd_cny_rate=usd_cny_rate,
        catalog_path=catalog_path,
        overrides=overrides,
    )


def _build_config(
    raw: dict[str, Any],
    *,
    consult_environment: bool = True,
) -> Config:
    """Build a Config dataclass from raw dict."""
    general = raw.get("general", {})
    api_raw = raw.get("api", {}) if isinstance(raw.get("api"), dict) else {}
    llm_raw = raw.get("llm", {})
    if not isinstance(llm_raw, dict):
        raise ConfigError("`[llm]` 必须是 TOML table，不能是字符串或其它标量。")
    bili_raw = raw.get("bilibili", {})
    sources_raw = raw.get("sources", {})
    sched_raw = dict(raw.get("scheduler", {}))
    # ``SchedulerConfig(**sched_raw)`` below splats the raw table, so a key the
    # dataclass no longer declares is a hard TypeError at load time. The
    # 2026-07-26 hours → minutes rename would therefore have bricked startup for
    # every existing config.toml. Resolve the legacy keys first, then drop them.
    _legacy_refresh_minutes = {
        "trending_refresh": _legacy_hours_to_minutes(sched_raw, "trending_refresh"),
        "explore_refresh": _legacy_hours_to_minutes(sched_raw, "explore_refresh"),
    }
    for _legacy_key in ("trending_refresh_hours", "explore_refresh_hours"):
        sched_raw.pop(_legacy_key, None)
    discovery_raw = raw.get("discovery", {})
    if not isinstance(discovery_raw, dict):
        discovery_raw = {}
    autostart_raw = raw.get("autostart", {})
    if not isinstance(autostart_raw, dict):
        autostart_raw = {}
    saved_sync_raw = raw.get("saved_sync", {})
    if not isinstance(saved_sync_raw, dict):
        saved_sync_raw = {}
    store_raw = raw.get("storage", {})
    logging_raw = raw.get("logging", {})

    embedding_raw = llm_raw.get("embedding", {})
    if not isinstance(embedding_raw, dict):
        embedding_raw = {}
    instances_raw = llm_raw.get("instances", {})
    if not isinstance(instances_raw, dict):
        instances_raw = {}
    try:
        routing_version = int(llm_raw.get("routing_version", 0) or 0)
    except (TypeError, ValueError):
        routing_version = 0
        logger.warning("config: [llm].routing_version 非法，已按旧版配置读取")
    instance_routing = bool(
        routing_version >= 2
        or "instances" in llm_raw
        or "default_chain" in llm_raw
        or "routes" in llm_raw
    )
    instances: dict[str, LLMInstanceConfig] = {}
    for raw_instance_id, raw_instance in instances_raw.items():
        if not isinstance(raw_instance, dict):
            continue
        instance_id = str(raw_instance_id).strip()
        values = {
            key: value for key, value in raw_instance.items() if key in _LLM_INSTANCE_CONFIG_FIELDS
        }
        for string_field in (
            "name",
            "provider_type",
            "api_key",
            "model",
            "base_url",
            "auth_mode",
            "api_flavor",
            "http_referer",
            "x_title",
            "reasoning_effort",
        ):
            if string_field in values:
                values[string_field] = str(values[string_field] or "")
        for normalized_field in ("provider_type", "auth_mode", "api_flavor"):
            if normalized_field in values:
                values[normalized_field] = str(values[normalized_field]).strip().lower()
        if "enabled" in values and not isinstance(values["enabled"], bool):
            logger.warning(
                "config: [llm.instances.%s].enabled 必须是布尔值，已安全停用该实例",
                instance_id,
            )
            values["enabled"] = False
        if "num_ctx" in values:
            try:
                values["num_ctx"] = max(0, int(values["num_ctx"] or 0))
            except (TypeError, ValueError):
                logger.warning(
                    "config: [llm.instances.%s].num_ctx 非法，已回退为 0",
                    instance_id,
                )
                values["num_ctx"] = 0
        values.setdefault("name", instance_id)
        values.setdefault(
            "provider_type",
            instance_id if instance_id in _SUPPORTED_CHAT_PROVIDERS else "",
        )
        if (
            "reasoning_effort" not in values
            and str(values["provider_type"]).strip().lower() == "openai_compatible"
        ):
            # Before model discovery / editable effort landed, compatible
            # routes ignored this field entirely. Preserve that wire behavior
            # for existing v2 files unless the user explicitly opts in.
            values["reasoning_effort"] = ""
        instances[instance_id] = LLMInstanceConfig(**values)

    default_chain_raw = llm_raw.get("default_chain", [])
    default_chain = (
        [str(item).strip() for item in default_chain_raw if str(item).strip()]
        if isinstance(default_chain_raw, list)
        else []
    )
    routes_raw = llm_raw.get("routes", {})
    if not isinstance(routes_raw, dict):
        routes_raw = {}

    def _module_config(bucket: str) -> ModuleLLMConfig:
        if instance_routing:
            raw_route = routes_raw.get(bucket, {})
            if not isinstance(raw_route, dict):
                raw_route = {}
            chain_raw = raw_route.get("chain", [])
            chain = (
                [str(item).strip() for item in chain_raw if str(item).strip()]
                if isinstance(chain_raw, list)
                else []
            )
            return ModuleLLMConfig(
                inherit=_coerce_bool(raw_route.get("inherit"), default=True),
                chain=chain,
            )
        raw_route = llm_raw.get(bucket, {})
        if not isinstance(raw_route, dict):
            raw_route = {}
        return ModuleLLMConfig(
            **{key: value for key, value in raw_route.items() if key in ("provider", "model")}
        )

    def _provider_config(provider_name: str) -> LLMProviderConfig:
        raw_provider = llm_raw.get(provider_name, {})
        if not isinstance(raw_provider, dict):
            raw_provider = {}
        values = dict(raw_provider)
        if provider_name == "openai_compatible" and (
            not instance_routing or "reasoning_effort" not in values
        ):
            # Backward compatibility: every legacy-schema compatible route
            # ignored this field, including config files that an older
            # ``save_config`` had materialized as ``"medium"``. Do not start
            # sending a new wire parameter merely because that package was
            # upgraded. Native v2 instances can opt in explicitly.
            values["reasoning_effort"] = ""
        # Unknown keys are dropped rather than splatted: a config.toml written
        # by a newer build must not brick an older one (see
        # ``_filter_dataclass_kwargs``).
        return LLMProviderConfig(
            **_filter_dataclass_kwargs(
                LLMProviderConfig,
                values,
                section=f"llm.{provider_name}",
            )
        )

    sponsored_raw = llm_raw.get("sponsored", {})
    if not isinstance(sponsored_raw, dict):
        sponsored_raw = {}
    sponsored = SponsoredRuntimeSettings(
        enabled=_coerce_bool(sponsored_raw.get("enabled"), default=False),
        runtime_path=str(sponsored_raw.get("runtime_path", "") or "").strip(),
        relay_url=str(
            sponsored_raw.get("relay_url", "") or SponsoredRuntimeSettings().relay_url
        ).strip(),
        model=str(sponsored_raw.get("model", "Qwen/Qwen3-8B")),
        embedding_mode=str(sponsored_raw.get("embedding_mode", "cloud")),
        fallback_to_other_free_model=_coerce_bool(
            sponsored_raw.get("fallback_to_other_free_model"), default=True
        ),
        fallback_to_user_provider=_coerce_bool(
            sponsored_raw.get("fallback_to_user_provider"), default=False
        ),
        notify_on_fallback=_coerce_bool(sponsored_raw.get("notify_on_fallback"), default=True),
        request_timeout_seconds=_normalize_sponsored_timeout(
            sponsored_raw.get("request_timeout_seconds")
        ),
    )
    embedding_kwargs = _filter_dataclass_kwargs(
        EmbeddingConfig,
        embedding_raw,
        section="llm.embedding",
    )
    if "fallback_enabled" in embedding_kwargs:
        embedding_kwargs["fallback_enabled"] = _coerce_bool(
            embedding_kwargs["fallback_enabled"], default=False
        )
    if "multimodal_enabled" in embedding_kwargs:
        embedding_kwargs["multimodal_enabled"] = _coerce_bool(
            embedding_kwargs["multimodal_enabled"], default=False
        )
    llm = LLMConfig(
        default_provider=llm_raw.get("default_provider", "deepseek"),
        concurrency=_normalize_llm_concurrency(llm_raw.get("concurrency")),
        timeout=_normalize_llm_timeout(llm_raw.get("timeout")),
        cost_multiplier=_normalize_scheduler_float(
            llm_raw.get("cost_multiplier"),
            default=1.0,
            min_value=0.1,
            max_value=20.0,
        ),
        pricing=_build_pricing_config(llm_raw.get("pricing")),
        cost_aware_routing=_coerce_bool(llm_raw.get("cost_aware_routing"), default=False),
        fallback_provider=llm_raw.get("fallback_provider", ""),
        instance_routing=instance_routing,
        builtin_providers_version=(2 if llm_raw.get("builtin_providers_version") == 2 else 0),
        instances=instances,
        default_chain=default_chain,
        openai=_provider_config("openai"),
        claude=_provider_config("claude"),
        gemini=_provider_config("gemini"),
        deepseek=_provider_config("deepseek"),
        ollama=_provider_config("ollama"),
        openrouter=_provider_config("openrouter"),
        openai_compatible=_provider_config("openai_compatible"),
        orcarouter=_provider_config("orcarouter"),
        requesty=_provider_config("requesty"),
        api_route=_provider_config("api_route"),
        cheaperinference=_provider_config("cheaperinference"),
        opencode_go=_provider_config("opencode_go"),
        embedding=EmbeddingConfig(**embedding_kwargs),
        soul=_module_config("soul"),
        discovery=_module_config("discovery"),
        recommendation=_module_config("recommendation"),
        evaluation=_module_config("evaluation"),
        sponsored=sponsored,
    )
    if instance_routing:
        ordered_instance_ids = [
            *default_chain,
            *[instance_id for instance_id in instances if instance_id not in default_chain],
        ]
        projected_types: set[str] = set()
        for instance_id in ordered_instance_ids:
            instance = instances.get(instance_id)
            if instance is None:
                continue
            provider_type = str(instance.provider_type or "").strip().lower()
            if provider_type not in _SUPPORTED_CHAT_PROVIDERS or provider_type in projected_types:
                continue
            projected_types.add(provider_type)
            setattr(
                llm,
                provider_type,
                LLMProviderConfig(
                    **{
                        field_name: getattr(instance, field_name)
                        for field_name in _LLM_PROVIDER_CONFIG_FIELDS
                    }
                ),
            )
        first = instances.get(default_chain[0]) if default_chain else None
        second = instances.get(default_chain[1]) if len(default_chain) > 1 else None
        if first is not None:
            llm.default_provider = str(first.provider_type or "").strip().lower()
        if second is not None:
            llm.fallback_provider = str(second.provider_type or "").strip().lower()
        else:
            llm.fallback_provider = ""

    browser_raw = bili_raw.pop("browser", {})
    bilibili = BilibiliConfig(
        auth_method=bili_raw.get("auth_method", "cookie"),
        cookie=bili_raw.get("cookie", ""),
        proxy=bili_raw.get("proxy", ""),
        browser_executable=browser_raw.get("executable", ""),
        browser_headed=_coerce_bool(browser_raw.get("headed"), default=False),
    )

    sources_browser_raw = sources_raw.get("browser", {})
    bilibili_source_raw = sources_raw.get("bilibili", {})
    xhs_raw = sources_raw.get("xiaohongshu", {})
    douyin_raw = sources_raw.get("douyin", {})
    youtube_raw = sources_raw.get("youtube", {})
    tiktok_raw = sources_raw.get("tiktok", {})
    twitter_raw = sources_raw.get("twitter", {})
    zhihu_raw = sources_raw.get("zhihu", {})
    reddit_raw = sources_raw.get("reddit", {})
    bangumi_raw = sources_raw.get("bangumi", {})
    github_raw = sources_raw.get("github", {})
    linuxdo_raw = sources_raw.get("linuxdo", {})
    v2ex_raw = sources_raw.get("v2ex", {})
    web_raw = sources_raw.get("web", {})
    weibo_raw = sources_raw.get("weibo", {})
    instagram_raw = sources_raw.get("instagram", {})
    sources = SourcesConfig(
        browser_cdp_url=sources_browser_raw.get("cdp_url", ""),
        browser_headed=_coerce_bool(sources_browser_raw.get("headed"), default=False),
        bilibili=BilibiliSourceConfig(
            enabled=_coerce_bool(bilibili_source_raw.get("enabled"), default=True),
            min_interval_minutes=max(0, int(bilibili_source_raw.get("min_interval_minutes", 3))),
        ),
        xiaohongshu=XiaohongshuSourceConfig(
            enabled=_coerce_bool(xhs_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(xhs_raw.get("incremental_enabled"), default=False),
            daily_search_budget=int(xhs_raw.get("daily_search_budget", 20)),
            daily_creator_budget=int(xhs_raw.get("daily_creator_budget", 0)),
            task_interval_seconds=int(xhs_raw.get("task_interval_seconds", 1200)),
            min_interval_minutes=max(0, int(xhs_raw.get("min_interval_minutes", 20))),
        ),
        douyin=DouyinSourceConfig(
            enabled=_coerce_bool(douyin_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(douyin_raw.get("incremental_enabled"), default=False),
            mode=str(douyin_raw.get("mode", "direct")),
            cookie_env=str(douyin_raw.get("cookie_env", "OPENBILICLAW_DOUYIN_COOKIE")),
            daily_search_budget=int(douyin_raw.get("daily_search_budget", 0)),
            daily_hot_budget=int(douyin_raw.get("daily_hot_budget", 0)),
            daily_feed_budget=int(douyin_raw.get("daily_feed_budget", 0)),
            request_interval_seconds=int(douyin_raw.get("request_interval_seconds", 2)),
            min_interval_minutes=max(0, int(douyin_raw.get("min_interval_minutes", 3))),
        ),
        youtube=YoutubeSourceConfig(
            enabled=_coerce_bool(youtube_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(youtube_raw.get("incremental_enabled"), default=False),
            daily_search_budget=int(youtube_raw.get("daily_search_budget", 0)),
            daily_trending_budget=int(youtube_raw.get("daily_trending_budget", 0)),
            daily_channel_budget=int(youtube_raw.get("daily_channel_budget", 0)),
            request_interval_seconds=int(youtube_raw.get("request_interval_seconds", 2)),
            min_interval_minutes=max(0, int(youtube_raw.get("min_interval_minutes", 3))),
        ),
        tiktok=TiktokSourceConfig(
            enabled=_coerce_bool(tiktok_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(tiktok_raw.get("incremental_enabled"), default=False),
            mode=str(tiktok_raw.get("mode", "auto")),
            cookie_env=str(tiktok_raw.get("cookie_env", "OPENBILICLAW_TIKTOK_COOKIE")),
            # Empty geo values are meaningless and would gate every request;
            # fall back to the verified defaults instead of saving them.
            region=str(tiktok_raw.get("region", "JP")).strip() or "JP",
            tz_name=str(tiktok_raw.get("tz_name", "Asia/Tokyo")).strip() or "Asia/Tokyo",
            tags=tuple(_coerce_str_list(tiktok_raw.get("tags", []))),
            creators=tuple(_coerce_str_list(tiktok_raw.get("creators", []))),
            daily_feed_budget=int(tiktok_raw.get("daily_feed_budget", 3)),
            daily_search_budget=int(tiktok_raw.get("daily_search_budget", 3)),
            daily_tag_budget=int(tiktok_raw.get("daily_tag_budget", 0)),
            daily_user_budget=int(tiktok_raw.get("daily_user_budget", 0)),
            request_interval_seconds=int(tiktok_raw.get("request_interval_seconds", 2)),
            min_interval_minutes=max(0, int(tiktok_raw.get("min_interval_minutes", 3))),
        ),
        twitter=TwitterSourceConfig(
            enabled=_coerce_bool(twitter_raw.get("enabled"), default=False),
            mode=str(twitter_raw.get("mode", "cookie")),
            cookie_env=str(twitter_raw.get("cookie_env", "OPENBILICLAW_X_COOKIE")),
            daily_search_budget=int(twitter_raw.get("daily_search_budget", 0)),
            daily_feed_budget=int(twitter_raw.get("daily_feed_budget", 0)),
            daily_creator_budget=int(twitter_raw.get("daily_creator_budget", 0)),
            request_interval_seconds=int(twitter_raw.get("request_interval_seconds", 3)),
            min_interval_minutes=max(0, int(twitter_raw.get("min_interval_minutes", 3))),
        ),
        zhihu=ZhihuSourceConfig(
            enabled=_coerce_bool(zhihu_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(zhihu_raw.get("incremental_enabled"), default=False),
            source_modes=tuple(
                mode
                for mode in _coerce_str_list(
                    zhihu_raw.get("source_modes", ["search", "hot", "feed", "creator", "related"])
                )
                if mode in {"search", "hot", "feed", "creator", "related"}
            )
            or ("search",),
            daily_search_budget=int(zhihu_raw.get("daily_search_budget", 0)),
            daily_hot_budget=int(zhihu_raw.get("daily_hot_budget", 0)),
            daily_feed_budget=int(zhihu_raw.get("daily_feed_budget", 0)),
            daily_creator_budget=int(zhihu_raw.get("daily_creator_budget", 0)),
            daily_related_budget=int(zhihu_raw.get("daily_related_budget", 0)),
            request_interval_seconds=int(zhihu_raw.get("request_interval_seconds", 3)),
            min_interval_minutes=max(0, int(zhihu_raw.get("min_interval_minutes", 3))),
        ),
        reddit=RedditSourceConfig(
            enabled=_coerce_bool(reddit_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(reddit_raw.get("incremental_enabled"), default=False),
            backend=str(reddit_raw.get("backend", "rdt") or "rdt"),
            source_modes=tuple(
                mode
                for mode in _coerce_str_list(
                    reddit_raw.get("source_modes", ["search", "hot", "subreddit", "related"])
                )
                if mode in {"search", "hot", "subreddit", "related"}
            )
            or ("search",),
            daily_search_budget=int(reddit_raw.get("daily_search_budget", 300)),
            daily_hot_budget=int(reddit_raw.get("daily_hot_budget", 300)),
            daily_subreddit_budget=int(reddit_raw.get("daily_subreddit_budget", 300)),
            daily_related_budget=int(reddit_raw.get("daily_related_budget", 300)),
            request_interval_seconds=int(reddit_raw.get("request_interval_seconds", 3)),
            min_interval_minutes=max(0, int(reddit_raw.get("min_interval_minutes", 3))),
        ),
        bangumi=BangumiSourceConfig(
            enabled=_coerce_bool(bangumi_raw.get("enabled"), default=False),
            username=str(bangumi_raw.get("username", "") or "").strip(),
            access_token=str(bangumi_raw.get("access_token", "") or "").strip(),
            subject_types=tuple(
                value
                for value in _coerce_str_list(
                    bangumi_raw.get("subject_types", ["anime", "book", "game"])
                )
                if value in {"book", "anime", "music", "game", "real"}
            )
            or ("anime", "book", "game"),
            source_modes=tuple(
                value
                for value in _coerce_str_list(
                    bangumi_raw.get("source_modes", ["search", "ranked", "latest"])
                )
                if value in {"search", "ranked", "latest"}
            )
            or ("search",),
            daily_search_budget=max(0, int(bangumi_raw.get("daily_search_budget", 300))),
            daily_ranked_budget=max(0, int(bangumi_raw.get("daily_ranked_budget", 100))),
            daily_latest_budget=max(0, int(bangumi_raw.get("daily_latest_budget", 100))),
            request_interval_seconds=max(0, int(bangumi_raw.get("request_interval_seconds", 1))),
            min_interval_minutes=max(0, int(bangumi_raw.get("min_interval_minutes", 3))),
            bootstrap_limit=min(1000, max(1, int(bangumi_raw.get("bootstrap_limit", 300)))),
        ),
        github=GitHubSourceConfig(
            enabled=_coerce_bool(github_raw.get("enabled"), default=False),
            username=str(github_raw.get("username", "") or "").strip(),
            access_token=str(github_raw.get("access_token", "") or "").strip(),
            token_env=str(github_raw.get("token_env", GITHUB_TOKEN_ENV) or "").strip(),
            source_modes=tuple(
                value
                for value in _coerce_str_list(
                    github_raw.get("source_modes", ["search", "ranked", "latest"])
                )
                if value in GITHUB_ALLOWED_SOURCE_MODES
            )
            or ("search", "ranked", "latest"),
            daily_search_budget=max(0, int(github_raw.get("daily_search_budget", 120))),
            daily_ranked_budget=max(0, int(github_raw.get("daily_ranked_budget", 60))),
            daily_latest_budget=max(0, int(github_raw.get("daily_latest_budget", 60))),
            request_interval_seconds=max(
                0, min(60, int(github_raw.get("request_interval_seconds", 6)))
            ),
            min_interval_minutes=max(0, min(1440, int(github_raw.get("min_interval_minutes", 10)))),
            bootstrap_limit=min(1000, max(1, int(github_raw.get("bootstrap_limit", 300)))),
            bootstrap_max_pages=min(100, max(1, int(github_raw.get("bootstrap_max_pages", 10)))),
        ),
        linuxdo=LinuxdoSourceConfig(
            enabled=_coerce_bool(linuxdo_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(linuxdo_raw.get("incremental_enabled"), default=False),
            source_modes=tuple(
                mode
                for mode in _coerce_str_list(
                    linuxdo_raw.get("source_modes", ["search", "hot", "feed", "creator", "related"])
                )
                if mode in {"search", "hot", "feed", "creator", "related"}
            )
            or ("search",),
            daily_search_budget=max(0, int(linuxdo_raw.get("daily_search_budget", 0))),
            daily_hot_budget=max(0, int(linuxdo_raw.get("daily_hot_budget", 0))),
            daily_feed_budget=max(0, int(linuxdo_raw.get("daily_feed_budget", 0))),
            daily_creator_budget=max(0, int(linuxdo_raw.get("daily_creator_budget", 0))),
            daily_related_budget=max(0, int(linuxdo_raw.get("daily_related_budget", 0))),
            request_interval_seconds=max(
                0, min(30, int(linuxdo_raw.get("request_interval_seconds", 3)))
            ),
            min_interval_minutes=max(0, int(linuxdo_raw.get("min_interval_minutes", 3))),
            bootstrap_limit=min(300, max(1, int(linuxdo_raw.get("bootstrap_limit", 300)))),
        ),
        v2ex=V2EXSourceConfig(
            enabled=_coerce_bool(v2ex_raw.get("enabled"), default=False),
            incremental_enabled=_coerce_bool(v2ex_raw.get("incremental_enabled"), default=False),
            username=str(v2ex_raw.get("username", "") or "").strip(),
            access_token=str(v2ex_raw.get("access_token", "") or "").strip(),
            token_env=str(v2ex_raw.get("token_env", "OPENBILICLAW_V2EX_TOKEN") or "").strip()
            or "OPENBILICLAW_V2EX_TOKEN",
            source_modes=tuple(
                value
                for value in _coerce_str_list(
                    v2ex_raw.get("source_modes", ["search", "node", "tab", "hot", "latest"])
                )
                if value in {"search", "node", "tab", "hot", "latest"}
            )
            or ("search", "node", "tab", "hot", "latest"),
            tab_modes=tuple(
                value
                for value in _coerce_str_list(
                    v2ex_raw.get("tab_modes", ["tech", "creative", "qna"])
                )
                if value and len(value) <= 64
            )
            or ("tech", "creative", "qna"),
            node_allowlist=tuple(
                value
                for value in _coerce_str_list(v2ex_raw.get("node_allowlist", []))
                if value and len(value) <= 128
            ),
            node_blocklist=tuple(
                value
                for value in _coerce_str_list(v2ex_raw.get("node_blocklist", ["sandbox"]))
                if value and len(value) <= 128
            )
            or ("sandbox",),
            node_downweight=tuple(
                value
                for value in _coerce_str_list(
                    v2ex_raw.get("node_downweight", ["promotions", "jobs", "deals"])
                )
                if value and len(value) <= 128
            ),
            chat_use_network=v2ex_raw.get("chat_use_network") is True,
            daily_search_budget=max(0, int(v2ex_raw.get("daily_search_budget", 120))),
            daily_node_budget=max(0, int(v2ex_raw.get("daily_node_budget", 180))),
            daily_tab_budget=max(0, int(v2ex_raw.get("daily_tab_budget", 80))),
            daily_hot_budget=max(0, int(v2ex_raw.get("daily_hot_budget", 40))),
            daily_latest_budget=max(0, int(v2ex_raw.get("daily_latest_budget", 40))),
            request_interval_seconds=max(0, int(v2ex_raw.get("request_interval_seconds", 2))),
            min_interval_minutes=max(0, int(v2ex_raw.get("min_interval_minutes", 5))),
            detail_fetch_limit=min(100, max(0, int(v2ex_raw.get("detail_fetch_limit", 15)))),
            reply_enrichment_limit=min(
                100, max(0, int(v2ex_raw.get("reply_enrichment_limit", 10)))
            ),
            max_topic_chars=min(20_000, max(100, int(v2ex_raw.get("max_topic_chars", 6000)))),
            max_reply_digest_chars=min(
                10_000, max(100, int(v2ex_raw.get("max_reply_digest_chars", 1200)))
            ),
            max_profile_nodes=min(100, max(1, int(v2ex_raw.get("max_profile_nodes", 12)))),
            bootstrap_topics_limit=min(
                1000, max(1, int(v2ex_raw.get("bootstrap_topics_limit", 100)))
            ),
            bootstrap_replies_limit=min(
                5000, max(1, int(v2ex_raw.get("bootstrap_replies_limit", 300)))
            ),
            bootstrap_favorites_limit=min(
                5000, max(1, int(v2ex_raw.get("bootstrap_favorites_limit", 300)))
            ),
            bootstrap_max_pages_per_scope=min(
                100, max(1, int(v2ex_raw.get("bootstrap_max_pages_per_scope", 20)))
            ),
        ),
        web=WebSourceConfig(
            enabled=_coerce_bool(web_raw.get("enabled"), default=True),
            request_timeout_seconds=min(
                60, max(1, int(web_raw.get("request_timeout_seconds", 15)))
            ),
            max_response_bytes=min(
                5_000_000, max(65_536, int(web_raw.get("max_response_bytes", 2_097_152)))
            ),
            max_redirects=min(10, max(0, int(web_raw.get("max_redirects", 5)))),
            lease_seconds=min(3600, max(30, int(web_raw.get("lease_seconds", 300)))),
        ),
        weibo=WeiboSourceConfig(
            enabled=_coerce_bool(weibo_raw.get("enabled"), default=False),
            source_modes=_normalize_weibo_source_modes(
                weibo_raw.get("source_modes", ["search", "hot", "creator"])
            ),
            daily_search_budget=_normalize_weibo_non_negative_int(
                weibo_raw.get("daily_search_budget", 60), "daily_search_budget"
            ),
            daily_hot_budget=_normalize_weibo_non_negative_int(
                weibo_raw.get("daily_hot_budget", 10), "daily_hot_budget"
            ),
            daily_creator_budget=_normalize_weibo_non_negative_int(
                weibo_raw.get("daily_creator_budget", 30), "daily_creator_budget"
            ),
            request_interval_seconds=_normalize_weibo_non_negative_int(
                weibo_raw.get("request_interval_seconds", 3), "request_interval_seconds"
            ),
            min_interval_minutes=_normalize_weibo_non_negative_int(
                weibo_raw.get("min_interval_minutes", 10), "min_interval_minutes"
            ),
        ),
        instagram=InstagramSourceConfig(
            enabled=_coerce_bool(instagram_raw.get("enabled"), default=False),
            source_modes=_normalize_instagram_source_modes(
                instagram_raw.get("source_modes", ["topic", "creator"])
            ),
            daily_topic_budget=_normalize_instagram_non_negative_int(
                instagram_raw.get("daily_topic_budget", 60), "daily_topic_budget"
            ),
            daily_creator_budget=_normalize_instagram_non_negative_int(
                instagram_raw.get("daily_creator_budget", 30), "daily_creator_budget"
            ),
            request_interval_seconds=min(
                30,
                max(
                    1,
                    _normalize_instagram_non_negative_int(
                        instagram_raw.get("request_interval_seconds", 3),
                        "request_interval_seconds",
                    ),
                ),
            ),
            min_interval_minutes=_normalize_instagram_non_negative_int(
                instagram_raw.get("min_interval_minutes", 10), "min_interval_minutes"
            ),
            bootstrap_limit=min(
                300,
                max(
                    1,
                    _normalize_instagram_non_negative_int(
                        instagram_raw.get("bootstrap_limit", 300), "bootstrap_limit"
                    ),
                ),
            ),
        ),
    )
    normalize_github_source_config(sources.github, strict=False)
    normalize_v2ex_source_config(sources.v2ex, strict=False)
    _apply_source_date_preferences_from_raw(
        sources,
        bilibili=bilibili_source_raw,
        legacy_bilibili=bili_raw,
        xiaohongshu=xhs_raw,
        douyin=douyin_raw,
        youtube=youtube_raw,
        tiktok=tiktok_raw,
        twitter=twitter_raw,
        zhihu=zhihu_raw,
        reddit=reddit_raw,
        bangumi=bangumi_raw,
        github=github_raw,
        linuxdo=linuxdo_raw,
        v2ex=v2ex_raw,
        weibo=weibo_raw,
        instagram=instagram_raw,
        web=web_raw,
    )
    _warn_suspicious_budgets(sources)

    soul_raw = raw.get("soul", {}) if isinstance(raw.get("soul"), dict) else {}
    soul_preference_raw = (
        soul_raw.get("preference", {}) if isinstance(soul_raw.get("preference"), dict) else {}
    )
    raw_gate_mode = str(soul_raw.get("posture_gate_mode", "shadow") or "shadow").strip().lower()
    raw_preference_prompt_view = (
        str(soul_raw.get("preference_prompt_view", "legacy") or "legacy").strip().lower()
    )
    raw_awareness_prompt_view = (
        str(soul_raw.get("awareness_prompt_view", "compact-v1") or "compact-v1").strip().lower()
    )
    raw_insight_prompt_view = (
        str(soul_raw.get("insight_prompt_view", "legacy") or "legacy").strip().lower()
    )
    raw_lifecycle = (
        str(soul_raw.get("topic_lifecycle_serialization", "off") or "off").strip().lower()
    )
    # Free-text tone instruction (issue #255). Collapse all whitespace runs so
    # the value stays a single line — it is injected as one extra tone-block
    # line and must survive the save-time TOML render.
    raw_reply_style = " ".join(str(soul_raw.get("reply_style", "") or "").split())
    # Free-text replacement for the dialogue tone block. Only strip the outer
    # whitespace — interior newlines/indentation are meaningful (multi-line
    # instructions are legal input) and must survive the save-time render.
    raw_dialogue_tone_prompt = str(soul_raw.get("dialogue_tone_prompt", "") or "").strip()
    soul = SoulConfig(
        preference=SoulPreferenceConfig(
            satisfaction_filter_enabled=_coerce_bool(
                soul_preference_raw.get("satisfaction_filter_enabled"), default=True
            ),
        ),
        preference_prompt_view=raw_preference_prompt_view,
        awareness_prompt_view=raw_awareness_prompt_view,
        insight_prompt_view=raw_insight_prompt_view,
        posture_gate_mode=raw_gate_mode if raw_gate_mode in _POSTURE_GATE_MODES else "shadow",
        posture_gate_force_enforce=_coerce_bool(
            soul_raw.get("posture_gate_force_enforce"), default=False
        ),
        topic_lifecycle_serialization=(
            raw_lifecycle if raw_lifecycle in _TOPIC_LIFECYCLE_SERIALIZATION_MODES else "off"
        ),
        awareness_event_batch_size=_normalize_scheduler_int(
            soul_raw.get("awareness_event_batch_size"),
            default=_DEFAULT_COGNITION_AWARENESS_EVENT_BATCH_SIZE,
            min_value=_MIN_COGNITION_AWARENESS_EVENT_BATCH_SIZE,
            max_value=_MAX_COGNITION_AWARENESS_EVENT_BATCH_SIZE,
        ),
        insight_note_batch_size=_normalize_scheduler_int(
            soul_raw.get("insight_note_batch_size"),
            default=_DEFAULT_COGNITION_INSIGHT_NOTE_BATCH_SIZE,
            min_value=_MIN_COGNITION_INSIGHT_NOTE_BATCH_SIZE,
            max_value=_MAX_COGNITION_INSIGHT_NOTE_BATCH_SIZE,
        ),
        cognition_max_tokens=_normalize_scheduler_int(
            soul_raw.get("cognition_max_tokens"),
            default=_DEFAULT_COGNITION_MAX_TOKENS,
            min_value=_MIN_COGNITION_MAX_TOKENS,
            max_value=_MAX_COGNITION_MAX_TOKENS,
        ),
        reply_style=raw_reply_style,
        dialogue_tone_prompt=raw_dialogue_tone_prompt,
    )

    agent_raw = raw.get("agent", {}) if isinstance(raw.get("agent"), dict) else {}
    agent = AgentConfig(
        loop_enabled=_coerce_bool(agent_raw.get("loop_enabled"), default=True),
        loop_max_steps=_normalize_scheduler_int(
            agent_raw.get("loop_max_steps"),
            default=64,
            min_value=1,
            max_value=256,
        ),
        tool_result_max_chars=_normalize_scheduler_int(
            agent_raw.get("tool_result_max_chars"),
            default=4000,
            min_value=200,
            max_value=100000,
        ),
        session_title_enabled=_coerce_bool(agent_raw.get("session_title_enabled"), default=True),
        task_max_steps=_normalize_scheduler_int(
            agent_raw.get("task_max_steps"),
            default=32,
            min_value=1,
            max_value=256,
        ),
    )

    api_auth = _build_api_auth(api_raw, consult_environment=consult_environment)

    config = Config(
        language=general.get("language", "zh"),
        data_dir=general.get("data_dir", "data"),
        api=ApiConfig(
            host=str(api_raw.get("host", "0.0.0.0") or "0.0.0.0").strip() or "0.0.0.0",
            port=_normalize_api_port(api_raw.get("port", 8420)),
            auth=api_auth,
        ),
        llm=llm,
        decision=_build_decision_config(raw.get("decision", {})),
        director=_build_director_config(raw.get("director", {})),
        bilibili=bilibili,
        network=_build_network_config(raw),
        sources=sources,
        scheduler=SchedulerConfig(
            **_filter_dataclass_kwargs(
                SchedulerConfig,
                {
                    **sched_raw,
                    # Environment overrides arrive as strings. Leaving these raw
                    # made ``OPENBILICLAW_SCHEDULER_ENABLED=`` look false in the
                    # CLI while still being the string ``""``; the typed config
                    # API then rejected that same value. Normalize every scheduler
                    # boolean at the boundary so all consumers see a real bool.
                    "enabled": _coerce_bool(sched_raw.get("enabled"), default=True),
                    "pause_on_extension_disconnect": _coerce_bool(
                        sched_raw.get("pause_on_extension_disconnect"),
                        default=False,
                    ),
                    "llm_budget_max_calls": _normalize_scheduler_int(
                        sched_raw.get("llm_budget_max_calls"),
                        default=_DEFAULT_LLM_BUDGET_MAX_CALLS,
                        min_value=0,
                    ),
                    "llm_budget_window_seconds": _normalize_scheduler_int(
                        sched_raw.get("llm_budget_window_seconds"),
                        default=_DEFAULT_LLM_BUDGET_WINDOW_SECONDS,
                        min_value=60,
                    ),
                    "daily_budget_cny": _normalize_scheduler_float(
                        sched_raw.get("daily_budget_cny"),
                        default=_DEFAULT_DAILY_BUDGET_CNY,
                        min_value=0.0,
                        max_value=100000.0,
                    ),
                    "budget_on_exceed": _normalize_budget_on_exceed(
                        sched_raw.get("budget_on_exceed")
                    ),
                    "daily_budget_reserve_cny": _normalize_scheduler_float(
                        sched_raw.get("daily_budget_reserve_cny"),
                        default=0.10,
                        min_value=0.0,
                        max_value=100.0,
                    ),
                    "peak_policy": _normalize_peak_policy(sched_raw.get("peak_policy")),
                    "peak_hours": _normalize_peak_hours(sched_raw.get("peak_hours")),
                    "peak_timezone_offset_minutes": _normalize_scheduler_int(
                        sched_raw.get("peak_timezone_offset_minutes"),
                        default=_DEFAULT_PEAK_TIMEZONE_OFFSET_MINUTES,
                        min_value=-720,
                        max_value=840,
                    ),
                    "peak_refill_floor": _normalize_scheduler_int(
                        sched_raw.get("peak_refill_floor"),
                        default=_DEFAULT_PEAK_REFILL_FLOOR,
                        min_value=0,
                    ),
                    "profile_consolidation_enabled": _coerce_bool(
                        sched_raw.get("profile_consolidation_enabled"),
                        default=True,
                    ),
                    "extension_disconnect_grace_seconds": _normalize_extension_disconnect_grace(
                        sched_raw.get("extension_disconnect_grace_seconds")
                    ),
                    "pool_source_shares": _normalize_pool_source_shares(
                        sched_raw.get("pool_source_shares")
                    ),
                    "source_incremental_enabled": _coerce_bool(
                        sched_raw.get("source_incremental_enabled"),
                        default=False,
                    ),
                    "source_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("source_incremental_hours"),
                        default=_DEFAULT_SOURCE_INCREMENTAL_HOURS,
                        allow_none=False,
                    ),
                    "xhs_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("xhs_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "douyin_incremental_hours": (
                        _normalize_source_incremental_hours(
                            sched_raw.get("douyin_incremental_hours"),
                            default=_DEFAULT_DOUYIN_INCREMENTAL_HOURS,
                            allow_none=True,
                        )
                        if "douyin_incremental_hours" in sched_raw
                        else _DEFAULT_DOUYIN_INCREMENTAL_HOURS
                    ),
                    "youtube_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("youtube_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "zhihu_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("zhihu_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "reddit_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("reddit_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "linuxdo_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("linuxdo_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "v2ex_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("v2ex_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "tiktok_incremental_hours": _normalize_source_incremental_hours(
                        sched_raw.get("tiktok_incremental_hours"),
                        default=None,
                        allow_none=True,
                    ),
                    "batch_platform_cap": _load_batch_platform_cap(
                        sched_raw.get("batch_platform_cap", 0)
                    ),
                    "copy_ready_target_count": _normalize_scheduler_int(
                        sched_raw.get("copy_ready_target_count"),
                        default=_DEFAULT_COPY_READY_TARGET_COUNT,
                        min_value=_MIN_COPY_READY_TARGET_COUNT,
                        max_value=_MAX_COPY_READY_TARGET_COUNT,
                    ),
                    "refresh_check_interval_seconds": _normalize_scheduler_int(
                        sched_raw.get("refresh_check_interval_seconds"),
                        default=_DEFAULT_REFRESH_CHECK_INTERVAL_SECONDS,
                        min_value=15,
                    ),
                    "eval_min_batch_size": _normalize_scheduler_int(
                        sched_raw.get("eval_min_batch_size"),
                        default=_DEFAULT_EVAL_MIN_BATCH_SIZE,
                        min_value=_MIN_EVAL_MIN_BATCH_SIZE,
                        max_value=_MAX_EVAL_MIN_BATCH_SIZE,
                    ),
                    "eval_max_wait_seconds": _normalize_scheduler_float(
                        sched_raw.get("eval_max_wait_seconds"),
                        default=_DEFAULT_EVAL_MAX_WAIT_SECONDS,
                        min_value=_MIN_EVAL_MAX_WAIT_SECONDS,
                        max_value=_MAX_EVAL_MAX_WAIT_SECONDS,
                    ),
                    "signal_event_threshold": _normalize_scheduler_int(
                        sched_raw.get("signal_event_threshold"),
                        default=_DEFAULT_SIGNAL_EVENT_THRESHOLD,
                        min_value=1,
                    ),
                    "trending_refresh_minutes": _normalize_scheduler_int(
                        _legacy_refresh_minutes["trending_refresh"],
                        default=_DEFAULT_TRENDING_REFRESH_MINUTES,
                        min_value=1,
                    ),
                    "explore_refresh_minutes": _normalize_scheduler_int(
                        _legacy_refresh_minutes["explore_refresh"],
                        default=_DEFAULT_EXPLORE_REFRESH_MINUTES,
                        min_value=1,
                    ),
                    "discovery_limit": _normalize_scheduler_int(
                        sched_raw.get("discovery_limit"),
                        default=_DEFAULT_DISCOVERY_LIMIT,
                        min_value=1,
                        max_value=60,
                    ),
                    "delight_queue_limit": _normalize_scheduler_int(
                        sched_raw.get("delight_queue_limit"),
                        default=_DEFAULT_DELIGHT_QUEUE_LIMIT,
                        min_value=1,
                        max_value=100,
                    ),
                    "proactive_push_interval_seconds": _normalize_scheduler_int(
                        sched_raw.get("proactive_push_interval_seconds"),
                        default=_DEFAULT_PROACTIVE_PUSH_INTERVAL_SECONDS,
                        min_value=30,
                    ),
                    "speculator_idle_interval_minutes": _normalize_scheduler_int(
                        sched_raw.get("speculator_idle_interval_minutes"),
                        default=_DEFAULT_SPECULATOR_IDLE_INTERVAL_MINUTES,
                        min_value=5,
                    ),
                    "profile_consolidation_interval_hours": _normalize_scheduler_int(
                        sched_raw.get("profile_consolidation_interval_hours"),
                        default=12,
                        min_value=1,
                    ),
                    "profile_consolidation_like_target_upper": _normalize_scheduler_int(
                        sched_raw.get("profile_consolidation_like_target_upper"),
                        default=512,
                        min_value=1,
                    ),
                    "profile_consolidation_like_target_soft": _normalize_scheduler_int(
                        sched_raw.get("profile_consolidation_like_target_soft"),
                        default=450,
                        min_value=1,
                    ),
                    "profile_consolidation_archive_enabled": _coerce_bool(
                        sched_raw.get("profile_consolidation_archive_enabled"),
                        default=True,
                    ),
                    "auto_update_enabled": _coerce_bool(
                        sched_raw.get("auto_update_enabled"),
                        default=False,
                    ),
                    "auto_update_allow_prerelease": _coerce_bool(
                        sched_raw.get("auto_update_allow_prerelease"),
                        default=False,
                    ),
                    "avoidance_speculation_interval_minutes": _normalize_scheduler_int(
                        sched_raw.get("avoidance_speculation_interval_minutes"),
                        default=10,
                        min_value=1,
                    ),
                    "avoidance_speculation_ttl_days": _normalize_scheduler_int(
                        sched_raw.get("avoidance_speculation_ttl_days"),
                        default=3,
                        min_value=1,
                    ),
                    "avoidance_speculation_cooldown_days": _normalize_scheduler_int(
                        sched_raw.get("avoidance_speculation_cooldown_days"),
                        default=7,
                        min_value=1,
                    ),
                    "avoidance_speculation_confirmation_threshold": _normalize_scheduler_int(
                        sched_raw.get("avoidance_speculation_confirmation_threshold"),
                        default=3,
                        min_value=1,
                    ),
                    "avoidance_speculation_max_active": _normalize_scheduler_int(
                        sched_raw.get("avoidance_speculation_max_active"),
                        default=5,
                        min_value=1,
                    ),
                    "auto_update_check_interval_hours": _normalize_scheduler_int(
                        sched_raw.get("auto_update_check_interval_hours"),
                        default=_DEFAULT_AUTO_UPDATE_CHECK_INTERVAL_HOURS,
                        min_value=_MIN_AUTO_UPDATE_CHECK_INTERVAL_HOURS,
                    ),
                    "auto_update_allowed_remotes": _normalize_auto_update_allowed_remotes(
                        sched_raw.get("auto_update_allowed_remotes")
                    ),
                    "unified_interest_line": _coerce_bool(
                        sched_raw.get("unified_interest_line"),
                        # Must match the dataclass default. The E2E on
                        # 2026-07-28 caught them drifting: the dataclass said
                        # True but every real config.toml (no key) loaded
                        # through here and got False, so the unified line
                        # never engaged on a live backend.
                        default=True,
                    ),
                },
                section="scheduler",
            )
        ),
        discovery=_build_discovery(discovery_raw),
        autostart=AutostartConfig(
            enabled=_coerce_bool(autostart_raw.get("enabled"), default=False),
            manage_ollama=_coerce_bool(autostart_raw.get("manage_ollama"), default=True),
        ),
        saved_sync=SavedSyncConfig(
            auto_sync_enabled=_coerce_bool(saved_sync_raw.get("auto_sync_enabled"), default=False),
        ),
        storage=StorageConfig(
            **_filter_dataclass_kwargs(
                StorageConfig,
                store_raw if isinstance(store_raw, dict) else {},
                section="storage",
            )
        ),
        logging=LoggingConfig(
            **_filter_dataclass_kwargs(
                LoggingConfig,
                logging_raw if isinstance(logging_raw, dict) else {},
                section="logging",
            )
        ),
        soul=soul,
        agent=agent,
        tls_proxy=_build_tls_proxy(raw, consult_environment=consult_environment),
        tailnet=_build_tailnet(raw, consult_environment=consult_environment),
    )
    validate_director_routes(config)
    return config


def _jev_decision_config_issues(config: JevDecisionConfig) -> list[ConfigIssue]:
    """Check typed Jev settings without reading or revealing credentials."""
    from openbiliclaw.decision.context_budget import (
        JevContextError,
        parse_jev_context_limits,
        resolve_jev_context,
        validate_jev_model_id,
    )

    issues: list[ConfigIssue] = []

    def add(name: str, message: str) -> None:
        issues.append(
            ConfigIssue(
                field=f"decision.providers.jev.{name}", message=message, severity="blocking"
            )
        )

    if not isinstance(config.enabled, bool):
        add("enabled", "必须为 TOML 布尔值 true 或 false。")
    from openbiliclaw.decision.jev_provider import validate_jev_endpoint_url

    try:
        validate_jev_endpoint_url(config.endpoint_url)
    except ValueError as exc:
        add("endpoint_url", str(exc))
    if not isinstance(config.api_key, str) or (
        config.api_key
        and (
            not config.api_key.isascii()
            or any(ord(char) < 33 or ord(char) == 127 for char in config.api_key)
        )
    ):
        add("api_key", "Token 必须是有效 Bearer 凭据，不能含空白或控制字符。")
    if (
        not isinstance(config.model, str)
        or not config.model.strip()
        or config.model != config.model.strip()
    ):
        add("model", "必须为非空模型名称，且不能含首尾空白。")
    if (
        not isinstance(config.api_key_env, str)
        or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", config.api_key_env) is None
    ):
        add("api_key_env", "必须为合法环境变量名；请勿填写实际 API Key。")
    timeout = config.timeout_seconds
    try:
        valid_timeout = (
            isinstance(timeout, (int, float))
            and not isinstance(timeout, bool)
            and math.isfinite(timeout)
            and timeout > 0
        )
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        add("timeout_seconds", "必须为大于 0 的有限秒数。")
    if (
        not isinstance(config.max_attempts, int)
        or isinstance(config.max_attempts, bool)
        or config.max_attempts < 1
    ):
        add("max_attempts", "必须为大于等于 1 的整数（包含首次请求）。")
    if not isinstance(config.context_limits, dict):
        add("context_limits", "必须为按精确模型 ID 索引的上下文容量表。")
    else:
        for model, limits in config.context_limits.items():
            try:
                validate_jev_model_id(model)
                resolve_jev_context(model, {model: parse_jev_context_limits(limits)})
            except JevContextError as exc:
                add("context_limits", str(exc))
    return issues


def validate_jev_decision_config(config: JevDecisionConfig) -> None:
    """Reject invalid Jev client settings; credential resolution is separate."""
    issues = _jev_decision_config_issues(config)
    if issues:
        issue = issues[0]
        raise ConfigError(f"{issue.field}: {issue.message}")


def _build_decision_config(raw: object) -> DecisionConfig:
    """Parse the isolated decision namespace without credential lookup."""
    from openbiliclaw.decision.context_budget import JevContextError, parse_jev_context_limits

    def table(value: object, section: str, allowed: set[str]) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ConfigError(f"`[{section}]` 必须是 TOML table。")
        unknown = set(value) - allowed
        if unknown:
            # Do not echo values: a mistaken api_key entry can be a secret.
            raise ConfigError(f"{section}: 不支持的配置字段 {', '.join(sorted(unknown))}。")
        return value

    decision_raw = table(raw, "decision", {"providers"})
    providers_raw = table(decision_raw.get("providers", {}), "decision.providers", {"jev"})
    jev_raw = table(
        providers_raw.get("jev", {}),
        "decision.providers.jev",
        {item.name for item in fields(JevDecisionConfig)},
    )
    context_raw = jev_raw.get("context_limits", {})
    if not isinstance(context_raw, dict):
        raise ConfigError("decision.providers.jev.context_limits 必须为 TOML table。")
    try:
        context_limits = {
            model: parse_jev_context_limits(limits) for model, limits in context_raw.items()
        }
    except JevContextError as exc:
        raise ConfigError(f"decision.providers.jev.context_limits: {exc}") from None
    jev = JevDecisionConfig(**{**jev_raw, "context_limits": context_limits})
    validate_jev_decision_config(jev)
    return DecisionConfig(providers=DecisionProvidersConfig(jev=jev))


def update_decision_config(current: DecisionConfig, update: object) -> DecisionConfig:
    """Apply a strict partial Jev update, preserving omitted/blank secrets.

    Clear is explicit. Changing the destination requires a fresh token to avoid
    forwarding a previously saved or environment credential to another service.
    No credential is resolved and no network probe happens here.
    """
    if not isinstance(update, dict) or set(update) - {"providers"}:
        raise ConfigError("decision 仅支持 providers 配置。")
    providers = update.get("providers", {})
    if not isinstance(providers, dict) or set(providers) - {"jev"}:
        raise ConfigError("decision.providers 仅支持 jev。")
    values = providers.get("jev", {})
    if not isinstance(values, dict):
        raise ConfigError("decision.providers.jev 必须是对象。")
    values = dict(values)
    if "base_url" in values:
        from openbiliclaw.decision.jev_provider import jev_endpoint_from_base_url

        if "endpoint_url" in values:
            raise ConfigError("Jev Base URL 与完整接口地址不能同时设置。")
        try:
            values["endpoint_url"] = jev_endpoint_from_base_url(values.pop("base_url"))
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
    clear = values.pop("clear_api_key", False)
    if type(clear) is not bool:
        raise ConfigError("clear_api_key 必须是布尔值。")
    token = values.get("api_key", "")
    if not isinstance(token, str) or "****" in token:
        raise ConfigError("请填写有效 Token，不接受掩码或非文本值。")
    if clear and token:
        raise ConfigError("不能同时替换和清除 Jev Token。")
    if (
        values.get("endpoint_url", current.providers.jev.endpoint_url)
        != current.providers.jev.endpoint_url
        and not token
    ):
        raise ConfigError("修改 Jev URL 时请重新填写 Token，避免误发旧凭据。")
    merged = asdict(current.providers.jev)
    if not token:
        values.pop("api_key", None)
    merged.update(values)
    if clear:
        merged["api_key"] = ""
    return _build_decision_config({"providers": {"jev": merged}})


def _strict_route_table(raw: object, cls: type[Any], section: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ConfigError(f"[{section}] 必须是 TOML table。")
    unknown = set(raw) - {item.name for item in fields(cls)}
    if unknown:
        raise ConfigError(f"{section}: 不支持的配置字段 {', '.join(sorted(unknown))}。")
    return raw


def _build_director_config(raw: object) -> DirectorConfig:
    return DirectorConfig(**_strict_route_table(raw, DirectorConfig, "director"))


def _build_semantic_filter_config(raw: object) -> SemanticFilterConfig:
    return SemanticFilterConfig(
        **_strict_route_table(raw, SemanticFilterConfig, "discovery.semantic_filter")
    )


def build_jev_evaluation_config(raw: object) -> JevEvaluationConfig:
    """Parse evaluator settings strictly; do not silently trim or discard context."""
    config = JevEvaluationConfig(
        **_strict_route_table(raw, JevEvaluationConfig, "discovery.jev_evaluation")
    )
    validate_jev_evaluation_config(config)
    return config


def _jev_evaluation_config_issues(evaluation: JevEvaluationConfig) -> list[ConfigIssue]:
    issues: list[ConfigIssue] = []
    prefix = "discovery.jev_evaluation"

    def add(name: str, message: str) -> None:
        issues.append(ConfigIssue(field=f"{prefix}.{name}", message=message, severity="blocking"))

    def valid_label(label: object) -> bool:
        if not isinstance(label, str) or not label.strip() or label != label.strip():
            return False
        if label.casefold() == "unknown" or any(ord(char) < 32 for char in label):
            return False
        try:
            return len(label.encode("utf-8")) <= 80
        except UnicodeEncodeError:
            return False

    for name in ("topic_labels", "franchise_labels"):
        labels = getattr(evaluation, name)
        if (
            not isinstance(labels, list)
            or len(labels) > 254
            or not all(valid_label(label) for label in labels)
        ):
            add(name, "必须为至多 254 个非空标签，每项最多 80 UTF-8 字节；unknown 为保留结果。")
        elif len(set(labels)) != len(labels):
            add(name, "标签不能重复；不会自动截断或合并。")
    for name in ("max_state_question_bytes", "max_request_bytes", "max_question_bytes"):
        value = getattr(evaluation, name)
        if type(value) is not int or (value != 0 and not 256 <= value <= 75_000_000):
            add(name, "必须为 0（按模型自适应）或 256..75000000 的更严字节护栏。")
    for name, low, high in (("max_calls", 1, 64), ("max_candidates_per_request", 1, 64)):
        value = getattr(evaluation, name)
        if type(value) is not int or not low <= value <= high:
            add(name, f"必须为 {low}..{high} 的整数。")
    questions = evaluation.max_questions_per_request
    if type(questions) is not int or (questions != 0 and not 8 <= questions <= 640):
        add("max_questions_per_request", "必须为 0（仅受容量限制）或 8..640；完整候选不可拆题。")
    if (
        type(evaluation.max_request_bytes) is int
        and type(evaluation.max_state_question_bytes) is int
        and evaluation.max_request_bytes > 0
        and evaluation.max_state_question_bytes > 0
        and evaluation.max_request_bytes < evaluation.max_state_question_bytes
    ):
        add("max_request_bytes", "不能小于 max_state_question_bytes。")
    budget = evaluation.budget_seconds
    if type(budget) not in (int, float) or not 0.01 <= budget <= 120:
        add("budget_seconds", "必须为 0.01..120 的有限数值。")
    return issues


def validate_jev_evaluation_config(config: JevEvaluationConfig) -> None:
    """Validate direct adapter injection as strictly as persisted configuration."""
    issues = _jev_evaluation_config_issues(config)
    if issues:
        issue = issues[0]
        raise ConfigError(f"{issue.field}: {issue.message}")


def decision_routes_enabled(config: Config) -> bool:
    """Whether runtime must construct the independent decision provider."""
    return (
        config.discovery.eval_scorer == "jev"
        or config.discovery.semantic_filter.mode != "off"
        or (config.director.mode != "off" and config.director.strategy != "agent_only")
    )


def _director_route_issues(config: Config) -> list[ConfigIssue]:
    from openbiliclaw.decision.context_budget import JevContextError, resolve_jev_context

    issues: list[ConfigIssue] = []

    def add(path: str, message: str) -> None:
        issues.append(ConfigIssue(field=path, message=message, severity="blocking"))

    def enum(path: str, value: object, allowed: set[str]) -> None:
        if not isinstance(value, str) or value not in allowed:
            add(path, f"必须为 {' / '.join(sorted(allowed))}。")

    def integer(path: str, value: object, low: int, high: int) -> None:
        if type(value) is not int or not low <= value <= high:
            add(path, f"必须为 {low}..{high} 的整数。")

    def number(path: str, value: object, low: float, high: float) -> None:
        if (
            type(value) not in (int, float)
            or not low <= value <= high  # type: ignore[operator]
            or not math.isfinite(value)  # type: ignore[arg-type]
        ):
            add(path, f"必须为 {low:g}..{high:g} 的有限数值。")

    director = config.director
    filtering = config.discovery.semantic_filter
    enum("director.mode", director.mode, {"off", "shadow", "enforce"})
    enum("director.strategy", director.strategy, {"jev_recurrent", "agent_jev", "agent_only"})
    enum("director.decision_provider", director.decision_provider, {"jev"})
    integer("director.planning_horizon_screens", director.planning_horizon_screens, 1, 3)
    integer("director.plan_ttl_seconds", director.plan_ttl_seconds, 1, 3600)
    number("director.planning_budget_seconds", director.planning_budget_seconds, 0.01, 60)
    number("director.decision_budget_seconds", director.decision_budget_seconds, 0.01, 60)
    integer("director.max_decision_calls", director.max_decision_calls, 1, 10)
    integer("director.max_candidates", director.max_candidates, 2, 40)
    prefix = "discovery.semantic_filter"
    enum(f"{prefix}.mode", filtering.mode, {"off", "shadow", "enforce"})
    enum(f"{prefix}.provider", filtering.provider, {"jev"})
    number(f"{prefix}.refusal_threshold", filtering.refusal_threshold, 0.5, 1.0)
    integer(f"{prefix}.max_candidates_per_cycle", filtering.max_candidates_per_cycle, 1, 90)
    integer(f"{prefix}.max_calls_per_cycle", filtering.max_calls_per_cycle, 1, 3)
    number(f"{prefix}.decision_budget_seconds", filtering.decision_budget_seconds, 0.01, 30)
    for name in ("calibration_tag", "calibration_model"):
        value = getattr(filtering, name)
        if not isinstance(value, str) or len(value) > 200 or value != value.strip():
            add(f"{prefix}.{name}", "必须为至多 200 字符的文本，且不能含首尾空白。")
    if filtering.mode == "enforce":
        if not filtering.calibration_tag:
            add(f"{prefix}.calibration_tag", "enforce 需要显式领域校准记录标识；标识不是质量证明。")
        model = config.decision.providers.jev.model
        if (
            filtering.calibration_model != model
            or not isinstance(model, str)
            or model in {"jev-latest", "jev-preview"}
        ):
            add(f"{prefix}.calibration_model", "enforce 校准模型必须与当前固定 Jev 模型完全一致。")
        if config.discovery.eval_prefilter_mode == "enforce":
            add(f"{prefix}.mode", "Jev 与 embedding 预过滤不能同时 enforce。")
    if decision_routes_enabled(config) and not config.decision.providers.jev.enabled:
        add(
            "decision.providers.jev.enabled",
            "启用 Jev 评估、编排或过滤路由时必须显式启用 provider。",
        )
    issues.extend(_jev_evaluation_config_issues(config.discovery.jev_evaluation))
    # Inactive routes may retain an unknown model for later setup, but must
    # not silently borrow another model's capacity when the route is enabled.
    try:
        context = resolve_jev_context(
            config.decision.providers.jev.model, config.decision.providers.jev.context_limits
        )
    except JevContextError as exc:
        if decision_routes_enabled(config):
            add("decision.providers.jev.context_limits", str(exc))
    else:
        evaluation = config.discovery.jev_evaluation
        for name in ("max_request_bytes", "max_state_question_bytes"):
            value = getattr(evaluation, name)
            if type(value) is int and value > getattr(context, name):
                add(f"discovery.jev_evaluation.{name}", "只能收紧所选模型字节预算，不能放宽。")
    if config.discovery.eval_scorer == "jev":
        if config.decision.providers.jev.model in {"jev-latest", "jev-preview"}:
            add(
                "decision.providers.jev.model",
                "完整 Jev 评估必须使用固定模型版本；latest/preview 会使缓存与质量校准身份漂移。",
            )
        if config.discovery.multimodal_evaluation_enabled:
            add(
                "discovery.multimodal_evaluation_enabled",
                "纯 Jev 评估仅支持文本；请关闭候选封面 LLM 评估。",
            )
        if filtering.mode != "off":
            add(
                "discovery.semantic_filter.mode",
                "完整 Jev 评估与 Jev 预过滤不能同时启用；请设为 off。",
            )
    return issues


def validate_director_routes(config: Config) -> None:
    """Validate routes without resolving environment credentials or making I/O."""
    issues = _director_route_issues(config)
    if issues:
        issue = issues[0]
        raise ConfigError(f"{issue.field}: {issue.message}")


def _build_discovery(discovery_raw: dict[str, Any]) -> DiscoveryConfig:
    """Assemble ``DiscoveryConfig`` from the raw ``[discovery]`` table.

    Every numeric knob goes through ``_normalize_scheduler_int`` (the same
    bounded-positive-int coercion the scheduler fields use), so a bad / missing
    / out-of-range value falls back to its spec §6 default. ``_coerce_bool``
    handles the feature flag, which means env-string overrides
    (``OPENBILICLAW_DISCOVERY_*``) normalize identically to TOML values.
    """
    return DiscoveryConfig(
        semantic_filter=_build_semantic_filter_config(discovery_raw.get("semantic_filter", {})),
        jev_evaluation=build_jev_evaluation_config(discovery_raw.get("jev_evaluation", {})),
        unified_keyword_planner_enabled=_coerce_bool(
            discovery_raw.get("unified_keyword_planner_enabled"),
            default=_DEFAULT_UNIFIED_KEYWORD_PLANNER_ENABLED,
        ),
        kw_cache_high=_normalize_scheduler_int(
            discovery_raw.get("kw_cache_high"),
            default=_DEFAULT_KW_CACHE_HIGH,
            min_value=1,
        ),
        kw_cache_low=_normalize_scheduler_int(
            discovery_raw.get("kw_cache_low"),
            default=_DEFAULT_KW_CACHE_LOW,
            min_value=1,
        ),
        gen_batch=_normalize_scheduler_int(
            discovery_raw.get("gen_batch"),
            default=_DEFAULT_GEN_BATCH,
            min_value=1,
        ),
        fetch_batch=_normalize_scheduler_int(
            discovery_raw.get("fetch_batch"),
            default=_DEFAULT_FETCH_BATCH,
            min_value=1,
        ),
        history_window_size=_normalize_scheduler_int(
            discovery_raw.get("history_window_size"),
            default=_DEFAULT_HISTORY_WINDOW_SIZE,
            min_value=1,
        ),
        history_window_hours=_normalize_scheduler_int(
            discovery_raw.get("history_window_hours"),
            default=_DEFAULT_HISTORY_WINDOW_HOURS,
            min_value=1,
        ),
        claim_lease_minutes=_normalize_scheduler_int(
            discovery_raw.get("claim_lease_minutes"),
            default=_DEFAULT_CLAIM_LEASE_MINUTES,
            min_value=1,
        ),
        planner_poll_seconds=_normalize_scheduler_int(
            discovery_raw.get("planner_poll_seconds"),
            default=_DEFAULT_PLANNER_POLL_SECONDS,
            min_value=1,
        ),
        plan_ttl_hours=_normalize_scheduler_int(
            discovery_raw.get("plan_ttl_hours"),
            default=_DEFAULT_PLAN_TTL_HOURS,
            min_value=1,
        ),
        keyword_digest_grace_hours=_normalize_scheduler_int(
            discovery_raw.get("keyword_digest_grace_hours"),
            default=_DEFAULT_KEYWORD_DIGEST_GRACE_HOURS,
            min_value=0,
            max_value=168,
        ),
        inspiration_search_enabled=_coerce_bool(
            discovery_raw.get("inspiration_search_enabled"),
            default=True,
        ),
        inspiration_search_backends=_normalize_inspiration_search_backends(
            discovery_raw.get("inspiration_search_backends")
        ),
        exa_api_key=str(discovery_raw.get("exa_api_key", "") or "").strip(),
        you_api_key=str(discovery_raw.get("you_api_key", "") or "").strip(),
        serply_api_key=str(discovery_raw.get("serply_api_key", "") or "").strip(),
        inspiration_replace_merged_keywords=_coerce_bool(
            discovery_raw.get("inspiration_replace_merged_keywords"),
            default=False,
        ),
        inspiration_breadth=_normalize_inspiration_breadth(
            discovery_raw.get("inspiration_breadth")
        ),
        admission_min_score=_normalize_probability(
            discovery_raw.get("admission_min_score"),
            default=_DEFAULT_ADMISSION_MIN_SCORE,
        ),
        candidate_eval_concurrency=_normalize_scheduler_int(
            discovery_raw.get("candidate_eval_concurrency"),
            default=_DEFAULT_CANDIDATE_EVAL_CONCURRENCY,
            min_value=1,
            max_value=3,
        ),
        eval_prefilter_mode=_normalize_eval_prefilter_mode(
            discovery_raw.get("eval_prefilter_mode")
        ),
        eval_scorer=_normalize_eval_scorer(discovery_raw.get("eval_scorer")),
        multimodal_evaluation_enabled=_coerce_bool(
            discovery_raw.get("multimodal_evaluation_enabled"),
            default=False,
        ),
        visual_profile_enabled=_coerce_bool(
            discovery_raw.get("visual_profile_enabled"),
            default=False,
        ),
        keyframe_enabled=_coerce_bool(
            discovery_raw.get("keyframe_enabled"),
            default=False,
        ),
        keyframe_max_frames=_normalize_scheduler_int(
            discovery_raw.get("keyframe_max_frames"),
            default=_DEFAULT_KEYFRAME_MAX_FRAMES,
            min_value=1,
            max_value=12,
        ),
        keyframe_fetch_limit=_normalize_scheduler_int(
            discovery_raw.get("keyframe_fetch_limit"),
            default=_DEFAULT_KEYFRAME_FETCH_LIMIT,
            min_value=1,
            max_value=200,
        ),
        danmaku_enabled=_coerce_bool(
            discovery_raw.get("danmaku_enabled"),
            default=False,
        ),
        danmaku_fetch_limit=_normalize_scheduler_int(
            discovery_raw.get("danmaku_fetch_limit"),
            default=_DEFAULT_DANMAKU_FETCH_LIMIT,
            min_value=1,
            max_value=200,
        ),
        danmaku_max_chars=_normalize_scheduler_int(
            discovery_raw.get("danmaku_max_chars"),
            default=_DEFAULT_DANMAKU_MAX_CHARS,
            min_value=100,
            max_value=2000,
        ),
        multimodal_batch_size=_normalize_scheduler_int(
            discovery_raw.get("multimodal_batch_size"),
            default=_DEFAULT_MULTIMODAL_BATCH_SIZE,
            min_value=1,
            max_value=12,
        ),
        multimodal_image_max_px=_normalize_scheduler_int(
            discovery_raw.get("multimodal_image_max_px"),
            default=_DEFAULT_MULTIMODAL_IMAGE_MAX_PX,
            min_value=128,
            max_value=768,
        ),
        multimodal_image_quality=_normalize_scheduler_int(
            discovery_raw.get("multimodal_image_quality"),
            default=_DEFAULT_MULTIMODAL_IMAGE_QUALITY,
            min_value=40,
            max_value=90,
        ),
        multimodal_image_timeout_seconds=_normalize_scheduler_int(
            discovery_raw.get("multimodal_image_timeout_seconds"),
            default=_DEFAULT_MULTIMODAL_IMAGE_TIMEOUT_SECONDS,
            min_value=1,
            max_value=20,
        ),
    )


def _normalize_probability(value: object, *, default: float) -> float:
    """Normalize the admission floor in the supported interval ``[0.5, 1]``."""
    if isinstance(value, bool):
        return default
    if not isinstance(value, (int, float, str)):
        return default
    try:
        score = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(score) or score < _MIN_ADMISSION_MIN_SCORE or score > 1.0:
        return default
    return score


def _normalize_eval_prefilter_mode(value: object) -> str:
    if not isinstance(value, str):
        return _DEFAULT_EVAL_PREFILTER_MODE
    mode = value.strip().lower()
    return mode or _DEFAULT_EVAL_PREFILTER_MODE


def _normalize_eval_scorer(value: object) -> str:
    if not isinstance(value, str):
        return "llm"
    mode = value.strip().lower()
    return mode if mode in _SUPPORTED_EVAL_SCORER_MODES else "llm"


def _coerce_bool(value: object, *, default: bool = False) -> bool:
    """Coerce TOML/env values to bool. Env values arrive as strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        return default
    if isinstance(value, int | float):
        return bool(value)
    return default


def _coerce_ttl_hours(value: object) -> int:
    """Coerce a session TTL (TOML int / float or env string) to a non-negative
    int, falling back to 0 on missing or malformed input.

    Shared by ``_build_api_auth`` (load) and ``_api_auth_lines`` (env-managed
    save preservation) so a preserved on-disk value round-trips to exactly what
    the loader would compute.
    """
    if isinstance(value, int | float):  # bool is an int subclass: int(True) == 1
        try:
            return max(0, int(value))  # int(nan) → ValueError, int(inf) → OverflowError
        except (ValueError, OverflowError):
            return 0
    if isinstance(value, str):
        try:
            return max(0, int(value.strip()))
        except ValueError:
            return 0
    return 0


def _coerce_extension_token_ttl_hours(value: object) -> int:
    """Normalize extension token TTL to the supported 1..168 hour range."""
    if isinstance(value, bool):
        return _DEFAULT_EXTENSION_TOKEN_TTL_HOURS
    try:
        ttl = int(value) if isinstance(value, int | str) else -1
    except ValueError:
        return _DEFAULT_EXTENSION_TOKEN_TTL_HOURS
    if 1 <= ttl <= 168:
        return ttl
    return _DEFAULT_EXTENSION_TOKEN_TTL_HOURS


def config_local_auth_keys() -> set[str]:
    """``[api.auth]`` keys pinned in ``config.local.toml`` (the override layer that
    ``load_config`` merges OVER ``config.toml``, local winning).

    A write to ``config.toml`` (admin endpoint / ``set-password``) can't change a
    field that ``config.local.toml`` shadows — the value silently reverts on the
    next restart. Callers use this to refuse such a write loudly instead of
    reporting a false success (review r9). Empty when there is no local file or no
    ``[api.auth]`` section.
    """
    local = _project_root() / "config.local.toml"
    if not local.exists():
        return set()
    try:
        with local.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    api = data.get("api")
    auth = api.get("auth") if isinstance(api, dict) else None
    return set(auth) if isinstance(auth, dict) else set()


def _hash_matches_plaintext(plaintext: object, password_hash: str) -> bool:
    """True iff ``password_hash`` is a scrypt hash of ``plaintext``.

    Used on save to decide whether an on-disk plaintext ``password`` key still
    represents the current credential (so it can be preserved verbatim, keeping
    the reconcile fingerprint basis stable) or was deliberately changed in memory
    (so the stale plaintext must be dropped for the new hash). Defensive: a
    malformed hash never raises, it just means "no match" → write the hash.
    """
    text = str(plaintext) if plaintext is not None else ""
    if not text.strip() or not password_hash.strip():
        return False
    from openbiliclaw.auth_core import verify_password

    try:
        return verify_password(text, password_hash)
    except Exception:
        return False


def _coerce_str_list(value: object) -> list[str]:
    """Coerce a TOML list (or comma string) of strings into a clean list."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, (list, tuple)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _normalize_weibo_source_modes(value: object) -> tuple[str, ...]:
    selected = tuple(
        dict.fromkeys(
            mode for mode in _coerce_str_list(value) if mode in {"search", "hot", "creator"}
        )
    )
    if not selected:
        return ("search",)
    if selected == ("creator",):
        return ("search", "creator")
    return selected


def _normalize_weibo_non_negative_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"sources.weibo.{field_name} 必须是非负整数")
    if value < 0:
        raise ConfigError(f"sources.weibo.{field_name} 不能为负数")
    return value


def normalize_v2ex_list_field(
    field_name: str,
    value: object,
    *,
    strict: bool = True,
) -> tuple[str, ...]:
    """Normalize one bounded V2EX mode/Node list at every config boundary."""

    if field_name not in _V2EX_LIST_MAX_ITEMS:
        raise ValueError(f"unsupported V2EX list field: {field_name}")
    normalized: list[str] = []
    max_length = _V2EX_LIST_MAX_LENGTH[field_name]
    for raw in _coerce_str_list(value):
        item = raw.strip().lower()
        valid = (
            bool(item)
            and len(item) <= max_length
            and bool(_V2EX_SLUG_RE.fullmatch(item))
            and (field_name != "source_modes" or item in V2EX_ALLOWED_SOURCE_MODES)
        )
        if not valid:
            if strict:
                raise ValueError(f"sources.v2ex.{field_name} 包含不支持或不安全的值")
            continue
        if item not in normalized:
            normalized.append(item)
    max_items = _V2EX_LIST_MAX_ITEMS[field_name]
    if len(normalized) > max_items:
        if strict:
            raise ValueError(f"sources.v2ex.{field_name} 最多允许 {max_items} 项")
        normalized = normalized[:max_items]
    if field_name == "source_modes" and not normalized:
        if strict:
            raise ValueError("sources.v2ex.source_modes 不能为空")
        return V2EXSourceConfig().source_modes
    if field_name == "tab_modes" and not normalized:
        if strict:
            raise ValueError("sources.v2ex.tab_modes 不能为空")
        return V2EXSourceConfig().tab_modes
    return tuple(normalized)


def normalize_v2ex_source_config(
    source: V2EXSourceConfig,
    *,
    strict: bool = True,
) -> V2EXSourceConfig:
    """Validate/normalize V2EX config before use or persistence.

    ``strict=False`` is the forgiving read path for legacy TOML: unsafe list
    entries are dropped and numeric values are clamped. Every write path is
    strict so the persisted file and immediate runtime can never disagree.
    """

    defaults = V2EXSourceConfig()
    normalized_lists = {
        field_name: normalize_v2ex_list_field(
            field_name,
            getattr(source, field_name),
            strict=strict,
        )
        for field_name in _V2EX_LIST_MAX_ITEMS
    }
    normalized_ints: dict[str, int] = {}
    for field_name, (minimum, maximum) in V2EX_CONFIG_INTEGER_LIMITS.items():
        raw = getattr(source, field_name)
        try:
            if isinstance(raw, bool):
                raise ValueError
            number = int(raw)
        except (TypeError, ValueError):
            if strict:
                raise ValueError(f"sources.v2ex.{field_name} 必须是整数") from None
            number = int(getattr(defaults, field_name))
        if number < minimum or number > maximum:
            if strict:
                raise ValueError(f"sources.v2ex.{field_name} 必须在 {minimum}..{maximum} 之间")
            number = min(maximum, max(minimum, number))
        normalized_ints[field_name] = number
    token_env = str(source.token_env or "").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", token_env):
        if strict:
            raise ValueError("sources.v2ex.token_env 不是合法环境变量名")
        token_env = defaults.token_env
    for field_name, list_value in normalized_lists.items():
        setattr(source, field_name, list_value)
    for field_name, int_value in normalized_ints.items():
        setattr(source, field_name, int_value)
    source.token_env = token_env
    return source


def normalize_github_source_config(
    source: GitHubSourceConfig,
    *,
    strict: bool = True,
) -> GitHubSourceConfig:
    """Validate GitHub config at read and write boundaries.

    The forgiving read path drops unknown discovery modes and clamps legacy
    numeric values. The write path is strict. In both cases ``token_env`` is
    pinned to the OpenBiliClaw-specific variable so a GitHub adapter can never
    consume a generic CI/developer credential by accident.
    """

    defaults = GitHubSourceConfig()
    normalized_modes: list[str] = []
    for raw in _coerce_str_list(source.source_modes):
        mode = raw.strip().lower()
        if mode not in GITHUB_ALLOWED_SOURCE_MODES:
            if strict:
                raise ValueError("sources.github.source_modes 包含不支持的值")
            continue
        if mode not in normalized_modes:
            normalized_modes.append(mode)
    if not normalized_modes:
        if strict:
            raise ValueError("sources.github.source_modes 不能为空")
        normalized_modes = list(defaults.source_modes)

    normalized_ints: dict[str, int] = {}
    for field_name, (minimum, maximum) in GITHUB_CONFIG_INTEGER_LIMITS.items():
        raw = getattr(source, field_name)
        try:
            if isinstance(raw, bool):
                raise ValueError
            number = int(raw)
        except (TypeError, ValueError):
            if strict:
                raise ValueError(f"sources.github.{field_name} 必须是整数") from None
            number = int(getattr(defaults, field_name))
        if number < minimum or number > maximum:
            if strict:
                raise ValueError(f"sources.github.{field_name} 必须在 {minimum}..{maximum} 之间")
            number = min(maximum, max(minimum, number))
        normalized_ints[field_name] = number

    token_env = str(source.token_env or "").strip()
    if token_env != GITHUB_TOKEN_ENV:
        if strict:
            raise ValueError("sources.github.token_env 只允许 OPENBILICLAW_GITHUB_TOKEN")
        token_env = GITHUB_TOKEN_ENV

    source.source_modes = tuple(normalized_modes)
    for field_name, value in normalized_ints.items():
        setattr(source, field_name, value)
    source.token_env = token_env
    return source


def _normalize_inspiration_search_backends(value: object) -> tuple[str, ...]:
    """Normalize inspiration search backend names onto the shared canonical set."""

    return normalize_inspiration_search_backends(value)


# Single source of truth: every env var ``_build_api_auth`` honors for
# ``[api.auth]``. The gate's "env-managed" guard (api/auth.py) imports this so a
# config-file edit (CLI / local admin endpoint) is refused for EVERY field that
# an env override would silently win back on restart — not just the password.
# Adding an override below MUST add its name here; ``test_config`` enforces it.
API_AUTH_ENV_VARS: tuple[str, ...] = (
    "OPENBILICLAW_API_AUTH_PASSWORD",
    "OPENBILICLAW_API_AUTH_PASSWORD_HASH",
    "OPENBILICLAW_API_AUTH_ENABLED",
    "OPENBILICLAW_API_AUTH_SESSION_SECRET",
    "OPENBILICLAW_API_AUTH_SESSION_TTL_HOURS",
    "OPENBILICLAW_API_AUTH_TRUST_LOOPBACK",
)

# Explicit TLS environment contract. Multi-word keys cannot safely pass through
# ``_apply_env_overrides`` because its generic underscore splitter would turn
# ``TLS_PROXY_PORT`` into ``[tls.proxy].port`` instead of ``[tls_proxy].port``.
# Docker's standalone proxy uses the shorter ``SAN_NAMES`` variable; that entry
# point does not load Config and is documented separately.
TLS_PROXY_ENV_VARS: tuple[str, ...] = (
    "OPENBILICLAW_TLS_PROXY_ENABLED",
    "OPENBILICLAW_TLS_PROXY_PORT",
    "OPENBILICLAW_TLS_PROXY_CERT_DIR",
    "OPENBILICLAW_TLS_SAN_NAMES",
)

_TLS_PROXY_ENV_TO_FIELD: dict[str, str] = {
    "OPENBILICLAW_TLS_PROXY_ENABLED": "enabled",
    "OPENBILICLAW_TLS_PROXY_PORT": "port",
    "OPENBILICLAW_TLS_PROXY_CERT_DIR": "cert_dir",
    "OPENBILICLAW_TLS_SAN_NAMES": "san_names",
}

# Tailnet config overrides are explicit so whole-file saves can preserve the
# lower-precedence TOML values instead of baking environment-managed state into
# ``config.toml``. Runtime-only bootstrap/discovery variables are skipped by the
# generic env loader as well: they are process controls, never config fields.
TAILNET_ENV_VARS: tuple[str, ...] = (
    "OPENBILICLAW_TAILNET_ENABLED",
    "OPENBILICLAW_TAILNET_HOSTNAME",
)

_TAILNET_ENV_TO_FIELD: dict[str, str] = {
    "OPENBILICLAW_TAILNET_ENABLED": "enabled",
    "OPENBILICLAW_TAILNET_HOSTNAME": "hostname",
}

_TAILNET_RUNTIME_ENV_VARS: frozenset[str] = frozenset(
    {
        "OPENBILICLAW_TAILNET_AUTH_KEY",
        "OPENBILICLAW_TAILNET_HELPER",
    }
)

# Parent -> child image-proxy wiring, not user configuration. These names split
# into ``image/service/port[/file]``, so the generic override walk would invent a
# bogus ``[image]`` section and — with both set — descend into the string the
# first one wrote and raise ``TypeError`` from *every* later ``load_config()``.
# The parent sets them on itself at startup, so that crash would take the
# daemon down right as it wires the image proxy. See ``image_service_port.py``.
_IMAGE_SERVICE_WIRING_ENV_VARS: frozenset[str] = frozenset(
    {
        "OPENBILICLAW_IMAGE_SERVICE_HOST",
        "OPENBILICLAW_IMAGE_SERVICE_PORT",
        "OPENBILICLAW_IMAGE_SERVICE_PORT_FILE",
        "OPENBILICLAW_IMAGE_SERVICE_URL",
    }
)


def _build_api_auth(
    api_raw: dict[str, Any],
    *,
    consult_environment: bool = True,
) -> ApiAuthConfig:
    """Assemble ``ApiAuthConfig`` from raw config + dedicated env vars.

    Multi-word fields cannot use the generic ``OPENBILICLAW_A_B_C`` override
    (it splits on ``_``), so the security-sensitive ones are read explicitly
    here. See ``docs/plans/2026-05-30-web-password-auth-design.md`` §5.2. The set
    of variables read here is mirrored by ``API_AUTH_ENV_VARS`` above.
    """
    from openbiliclaw.auth_core import hash_password

    raw = api_raw.get("auth", {})
    auth_raw: dict[str, Any] = raw if isinstance(raw, dict) else {}

    def _env(name: str) -> str | None:
        if not consult_environment:
            return None
        value = os.environ.get(name)
        return value if value and value.strip() else None

    # Explicit credential precedence (review r7#1):
    #   env PASSWORD > env PASSWORD_HASH > on-disk plaintext password > on-disk hash.
    # A higher-priority source completely shadows the lower ones, so an env hash
    # rotation is never overridden by a stale on-disk plaintext password.
    env_plain = _env("OPENBILICLAW_API_AUTH_PASSWORD")
    env_hash = _env("OPENBILICLAW_API_AUTH_PASSWORD_HASH")
    disk_plain = auth_raw.get("password")
    if env_plain:
        password_hash = hash_password(env_plain)
    elif env_hash:
        password_hash = env_hash
    elif disk_plain and str(disk_plain).strip():
        password_hash = hash_password(str(disk_plain))
    else:
        password_hash = str(auth_raw.get("password_hash", ""))

    ttl_raw = _env("OPENBILICLAW_API_AUTH_SESSION_TTL_HOURS")
    if ttl_raw is None:
        ttl_raw = auth_raw.get("session_ttl_hours", 0)
    session_ttl_hours = _coerce_ttl_hours(ttl_raw)

    return ApiAuthConfig(
        enabled=_coerce_bool(
            _env("OPENBILICLAW_API_AUTH_ENABLED") or auth_raw.get("enabled", False)
        ),
        password_hash=password_hash,
        session_secret=(
            _env("OPENBILICLAW_API_AUTH_SESSION_SECRET") or str(auth_raw.get("session_secret", ""))
        ),
        session_ttl_hours=session_ttl_hours,
        trust_loopback=_coerce_bool(
            _env("OPENBILICLAW_API_AUTH_TRUST_LOOPBACK") or auth_raw.get("trust_loopback", True),
            default=True,
        ),
        trusted_proxies=_coerce_str_list(auth_raw.get("trusted_proxies", [])),
        allowed_bearer_origins=_coerce_str_list(auth_raw.get("allowed_bearer_origins", [])),
        extension_access_enabled=_coerce_bool(auth_raw.get("extension_access_enabled", False)),
        extension_access_keys=_coerce_str_list(auth_raw.get("extension_access_keys", [])),
        extension_token_ttl_hours=_coerce_extension_token_ttl_hours(
            auth_raw.get("extension_token_ttl_hours", _DEFAULT_EXTENSION_TOKEN_TTL_HOURS)
        ),
    )


_TLS_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def normalize_tls_proxy_port(value: object) -> int:
    """Return a valid TCP port for the TLS listener, or raise ``ConfigError``."""
    if isinstance(value, bool):
        raise ConfigError("tls_proxy.port: 必须是 1..65535 的整数")
    if isinstance(value, int):
        port = value
    elif isinstance(value, str):
        try:
            port = int(value.strip())
        except ValueError as exc:
            raise ConfigError("tls_proxy.port: 必须是 1..65535 的整数") from exc
    else:
        raise ConfigError("tls_proxy.port: 必须是 1..65535 的整数")
    if not 1 <= port <= 65535:
        raise ConfigError("tls_proxy.port: 必须是 1..65535 的整数")
    return port


def normalize_tls_cert_dir(value: object) -> str:
    """Normalize a TLS certificate directory without resolving relative paths."""
    if value is None:
        return ""
    if not isinstance(value, (str, os.PathLike)):
        raise ConfigError("tls_proxy.cert_dir: 必须是路径字符串")
    raw_path = os.fspath(value)
    if not isinstance(raw_path, str):
        raise ConfigError("tls_proxy.cert_dir: 必须是路径字符串")
    text = raw_path.strip()
    if not text:
        return ""
    if any(ord(char) < 32 for char in text):
        raise ConfigError("tls_proxy.cert_dir: 不能包含控制字符")
    return os.path.normpath(os.path.expanduser(text))


def normalize_tls_san_names(value: object) -> list[str]:
    """Normalize and validate configured certificate DNS/IP SAN entries."""
    if value is None:
        raw_names: list[str] = []
    elif isinstance(value, str):
        raw_names = [item.strip() for item in value.split(",") if item.strip()]
    elif isinstance(value, (list, tuple)):
        if any(not isinstance(item, str) for item in value):
            raise ConfigError("tls_proxy.san_names: 必须是 hostname/IP 字符串列表")
        raw_names = [item.strip() for item in value if item.strip()]
    else:
        raise ConfigError("tls_proxy.san_names: 必须是 hostname/IP 字符串列表")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_name in raw_names:
        name = raw_name.strip()
        if any(ord(char) < 33 for char in name) or any(char in name for char in "/\\@#"):
            raise ConfigError(f"tls_proxy.san_names: 非法 hostname/IP: {raw_name!r}")
        try:
            canonical = str(ipaddress.ip_address(name))
        except ValueError:
            if ":" in name:
                raise ConfigError(f"tls_proxy.san_names: 非法 hostname/IP: {raw_name!r}") from None
            try:
                canonical = name.rstrip(".").encode("idna").decode("ascii").lower()
            except UnicodeError as exc:
                raise ConfigError(f"tls_proxy.san_names: 非法 hostname/IP: {raw_name!r}") from exc
            if (
                not canonical
                or len(canonical) > 253
                or any(_TLS_DNS_LABEL_RE.fullmatch(label) is None for label in canonical.split("."))
            ):
                raise ConfigError(f"tls_proxy.san_names: 非法 hostname/IP: {raw_name!r}") from None
        key = canonical.casefold()
        if key not in seen:
            seen.add(key)
            normalized.append(canonical)
    return normalized


def _normalize_instagram_source_modes(value: object) -> tuple[str, ...]:
    """Return the ordered, bounded Instagram discovery mode set.

    Creator expansion is seeded from topic results, so a creator-only value
    must retain the topic lane instead of producing a permanently empty run.
    """

    if isinstance(value, str):
        raw = [part.strip() for part in value.split(",")]
    elif isinstance(value, (list, tuple, set)):
        raw = [str(part).strip() for part in value]
    else:
        raw = ["topic", "creator"]
    selected = tuple(
        dict.fromkeys(item.lower() for item in raw if item.lower() in {"topic", "creator"})
    )
    if selected == ("creator",):
        return ("topic", "creator")
    return selected or ("topic", "creator")


def _normalize_instagram_non_negative_int(value: object, field_name: str) -> int:
    """Validate one Instagram budget/interval integer without bool coercion."""

    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"sources.instagram.{field_name} 必须是非负整数")
    if value < 0:
        raise ConfigError(f"sources.instagram.{field_name} 不能为负数")
    return value


def normalize_tls_enabled(value: object) -> bool:
    """Strictly normalize the TLS enable flag so typos cannot silently disable HTTPS."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ConfigError("tls_proxy.enabled: 必须是 true/false")


def resolve_tls_cert_dir(config: Config) -> Path:
    """Resolve the TLS certificate directory against the runtime project root."""
    if not config.tls_proxy.cert_dir:
        return config.data_path / "certs"
    path = Path(config.tls_proxy.cert_dir).expanduser()
    return path if path.is_absolute() else _project_root() / path


def tls_proxy_enabled_override_source() -> str | None:
    """Return the higher-precedence source controlling TLS enablement, if any."""
    if (os.environ.get("OPENBILICLAW_TLS_PROXY_ENABLED") or "").strip():
        return "OPENBILICLAW_TLS_PROXY_ENABLED"
    local = _project_root() / "config.local.toml"
    try:
        with local.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    table = raw.get("tls_proxy")
    if isinstance(table, dict) and "enabled" in table:
        return "config.local.toml [tls_proxy].enabled"
    return None


def tailnet_override_source(field: str) -> str | None:
    """Return the higher-precedence source shadowing one Tailnet field, if any."""
    if field not in {"enabled", "hostname"}:
        raise ValueError(f"unsupported tailnet field: {field}")
    for env_name, env_field in _TAILNET_ENV_TO_FIELD.items():
        if env_field == field and (os.environ.get(env_name) or "").strip():
            return env_name
    local = _project_root() / "config.local.toml"
    try:
        with local.open("rb") as handle:
            raw = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    table = raw.get("tailnet")
    if isinstance(table, dict) and field in table:
        return f"config.local.toml [tailnet].{field}"
    return None


def _build_tailnet(
    raw: dict[str, Any],
    *,
    consult_environment: bool = True,
) -> TailnetConfig:
    """Build app-owned Tailnet settings from TOML plus explicit env overrides."""
    raw_value = raw.get("tailnet")
    tailnet_raw: dict[str, Any] = raw_value if isinstance(raw_value, dict) else {}

    def env_or_disk(name: str, key: str, default: object) -> object:
        env_value = os.environ.get(name) if consult_environment else None
        if env_value is not None and env_value.strip():
            return env_value
        return tailnet_raw.get(key, default)

    return TailnetConfig(
        enabled=_coerce_bool(
            env_or_disk("OPENBILICLAW_TAILNET_ENABLED", "enabled", False),
            default=False,
        ),
        hostname=normalize_tailnet_hostname(
            env_or_disk(
                "OPENBILICLAW_TAILNET_HOSTNAME",
                "hostname",
                _DEFAULT_TAILNET_HOSTNAME,
            )
        ),
    )


def _build_tls_proxy(
    raw: dict[str, Any],
    *,
    consult_environment: bool = True,
) -> TlsProxyConfig:
    """Build ``TlsProxyConfig`` from TOML plus the explicit TLS env contract."""
    tls_raw_val = raw.get("tls_proxy")
    tls_raw: dict[str, Any] = tls_raw_val if isinstance(tls_raw_val, dict) else {}

    def env_or_disk(name: str, key: str, default: object) -> object:
        env_value = os.environ.get(name) if consult_environment else None
        if env_value is not None and env_value.strip():
            return env_value
        return tls_raw.get(key, default)

    return TlsProxyConfig(
        enabled=normalize_tls_enabled(
            env_or_disk("OPENBILICLAW_TLS_PROXY_ENABLED", "enabled", False)
        ),
        port=normalize_tls_proxy_port(env_or_disk("OPENBILICLAW_TLS_PROXY_PORT", "port", 8443)),
        cert_dir=normalize_tls_cert_dir(
            env_or_disk("OPENBILICLAW_TLS_PROXY_CERT_DIR", "cert_dir", "")
        ),
        san_names=normalize_tls_san_names(
            env_or_disk("OPENBILICLAW_TLS_SAN_NAMES", "san_names", [])
        ),
    )


def get_auth_plain_password() -> str | None:
    """Return the plaintext auth password (env first, then config file).

    Used by the startup fingerprint reconcile (§4.7): the fingerprint must be
    derived from *stable* credential material, not the freshly-salted scrypt
    hash, or an unchanged password would falsely revoke sessions on every
    restart. The plaintext is stable across restarts whether it comes from
    ``OPENBILICLAW_API_AUTH_PASSWORD`` (Docker/env) or a ``[api.auth].password``
    line in config.toml. Returns ``None`` when only a persisted hash is used
    (in which case the hash string itself is the stable fingerprint material).
    """
    env_value = os.environ.get("OPENBILICLAW_API_AUTH_PASSWORD")
    if env_value and env_value.strip():
        return env_value
    # When an env PASSWORD_HASH governs the credential (and no env PASSWORD), there
    # is no stable plaintext — the effective password is the env hash, which wins
    # over any on-disk plaintext (see _build_api_auth precedence). Return None so
    # the reconcile fingerprint is derived from "ph:"+hash, not a stale on-disk
    # plaintext that no longer governs (review r7#1).
    env_hash = os.environ.get("OPENBILICLAW_API_AUTH_PASSWORD_HASH")
    if env_hash and env_hash.strip():
        return None
    # Fall back to a plaintext password persisted in config.toml so that path is
    # also fingerprint-stable (review r1#3).
    try:
        raw: dict[str, Any] = {}
        for filename in _CONFIG_FILENAMES:
            path = _project_root() / filename
            if path.exists():
                with open(path, "rb") as f:
                    raw = _deep_merge(raw, tomllib.load(f))
        api = raw.get("api", {})
        auth = api.get("auth", {}) if isinstance(api, dict) else {}
        value = auth.get("password") if isinstance(auth, dict) else None
        return str(value) if value and str(value).strip() else None
    except Exception:
        return None


def _normalize_api_port(value: object) -> int:
    """Normalize API port values into the valid TCP port range."""
    if isinstance(value, bool):
        return 8420
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return 8420
        port = int(value)
    elif isinstance(value, str):
        try:
            port = int(value.strip())
        except ValueError:
            return 8420
    else:
        return 8420
    return port if 1 <= port <= 65535 else 8420


def _normalize_llm_concurrency(value: object) -> int:
    """Normalize the shared LLM request concurrency limit."""
    if isinstance(value, bool):
        return DEFAULT_LLM_CONCURRENCY
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return DEFAULT_LLM_CONCURRENCY
        normalized = int(value)
    elif isinstance(value, str):
        try:
            normalized = int(value.strip())
        except ValueError:
            return DEFAULT_LLM_CONCURRENCY
    else:
        return DEFAULT_LLM_CONCURRENCY

    if normalized < _MIN_LLM_CONCURRENCY:
        return DEFAULT_LLM_CONCURRENCY
    return normalized


def _normalize_llm_timeout(value: object) -> int:
    """Normalize the LLM request timeout (seconds)."""
    if isinstance(value, bool):
        return _DEFAULT_LLM_TIMEOUT
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return _DEFAULT_LLM_TIMEOUT
        normalized = int(value)
    elif isinstance(value, str):
        try:
            normalized = int(value.strip())
        except ValueError:
            return _DEFAULT_LLM_TIMEOUT
    else:
        return _DEFAULT_LLM_TIMEOUT

    if not (_MIN_LLM_TIMEOUT <= normalized <= _MAX_LLM_TIMEOUT):
        return _DEFAULT_LLM_TIMEOUT
    return normalized


def _normalize_sponsored_timeout(value: object) -> float:
    """Normalize ``llm.sponsored.request_timeout_seconds`` with a safe fallback."""

    if isinstance(value, bool):
        return DEFAULT_SPONSORED_REQUEST_TIMEOUT_SECONDS
    if isinstance(value, int | float):
        normalized = float(value)
    elif isinstance(value, str):
        try:
            normalized = float(value.strip())
        except ValueError:
            return DEFAULT_SPONSORED_REQUEST_TIMEOUT_SECONDS
    else:
        return DEFAULT_SPONSORED_REQUEST_TIMEOUT_SECONDS
    if not math.isfinite(normalized) or not (1.0 <= normalized <= 3600.0):
        return DEFAULT_SPONSORED_REQUEST_TIMEOUT_SECONDS
    return normalized


def llm_concurrency_from_config(config: object) -> int:
    """Extract LLM concurrency from a config object, with safe fallback.

    Works with both a full ``Config`` instance and a bare
    ``types.SimpleNamespace`` (used by test stubs and hot-reload paths).
    """
    llm_section = getattr(config, "llm", None)
    raw = getattr(llm_section, "concurrency", DEFAULT_LLM_CONCURRENCY)
    return _normalize_llm_concurrency(raw)


def _normalize_pool_source_shares(value: object) -> dict[str, int]:
    """Normalize scheduler pool source shares from TOML into positive ints."""
    if not isinstance(value, dict):
        return dict(_DEFAULT_POOL_SOURCE_SHARES)

    shares: dict[str, int] = dict(_DEFAULT_POOL_SOURCE_SHARES)
    for key, raw_share in value.items():
        source = str(key).strip().lower()
        if not source or isinstance(raw_share, bool):
            continue
        if isinstance(raw_share, float) and not math.isfinite(raw_share):
            continue
        try:
            share = int(raw_share)
        except (TypeError, ValueError, OverflowError):
            continue
        if share <= 0:
            continue
        shares[source] = share
    return shares or dict(_DEFAULT_POOL_SOURCE_SHARES)


def _normalize_extension_disconnect_grace(value: object) -> int:
    """Normalize extension disconnect grace seconds into a positive int."""
    if isinstance(value, bool):
        return _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS
        grace = int(value)
    elif isinstance(value, str):
        try:
            grace = int(value.strip())
        except ValueError:
            return _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS
    else:
        return _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS

    if grace <= 0:
        return _DEFAULT_EXTENSION_DISCONNECT_GRACE_SECONDS
    return grace


def _legacy_hours_to_minutes(raw: dict[str, Any], prefix: str) -> Any:
    """Read ``<prefix>_minutes``, falling back to the pre-2026-07-26 hour key.

    The unit changed from hours to minutes when the Bilibili main-discovery
    cadence was aligned with every source producer's ``min_interval_minutes``.
    An existing ``config.toml`` still spelling ``trending_refresh_hours = 3``
    must keep meaning three *hours*, not three minutes — reinterpreting it in
    place would silently multiply that user's Bilibili traffic by sixty.
    """
    minutes = raw.get(f"{prefix}_minutes")
    if minutes is not None:
        return minutes
    hours = raw.get(f"{prefix}_hours")
    if hours is None or isinstance(hours, bool):
        return None
    if isinstance(hours, float) and not math.isfinite(hours):
        return None
    try:
        return max(1, int(hours) * 60)
    except (TypeError, ValueError, OverflowError):
        return None


def _normalize_scheduler_int(
    value: object,
    *,
    default: int,
    min_value: int,
    max_value: int | None = None,
) -> int:
    """Normalize scheduler tuning values into bounded positive ints."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            return default
        try:
            normalized = int(value)
        except (OverflowError, ValueError):
            return default
    elif isinstance(value, str):
        try:
            normalized = int(value.strip())
        except (ValueError, OverflowError):
            return default
    else:
        return default

    if normalized < min_value:
        return default
    if max_value is not None and normalized > max_value:
        return default
    return normalized


def _normalize_source_incremental_hours(
    value: object,
    *,
    default: int | None,
    allow_none: bool,
    strict: bool = False,
) -> int | None:
    """Normalize an extension-bootstrap interval using one shared contract.

    ``None`` is meaningful only for per-source overrides and means "inherit
    the global interval".  Every concrete value is an integer in ``0..168``;
    zero is the explicit disable value.  Config loading falls back to the
    supplied default for malformed values, while save/API validation can ask
    for the same function to raise instead.
    """

    if value is None:
        if allow_none:
            return None
        if strict:
            raise ValueError("source_incremental_hours 必须是 0..168 的整数")
        return default

    parsed: int | None = None
    if isinstance(value, bool):
        parsed = None
    elif isinstance(value, int):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if text:
            try:
                parsed = int(text)
            except ValueError:
                parsed = None

    if parsed is None or not (
        _MIN_SOURCE_INCREMENTAL_HOURS <= parsed <= _MAX_SOURCE_INCREMENTAL_HOURS
    ):
        if strict:
            raise ValueError("source incremental interval must be an integer in 0..168")
        return default
    return parsed


def _normalize_inspiration_breadth(value: object) -> str:
    """Validate the breadth tier; unset → default, invalid → ConfigError."""
    if value is None:
        return _DEFAULT_INSPIRATION_BREADTH
    tier = str(value).strip().lower()
    derive_inspiration_breadth_params(tier)  # raises ConfigError when invalid
    return tier


def _normalize_scheduler_float(
    value: object,
    *,
    default: float,
    min_value: float,
    max_value: float | None = None,
) -> float:
    """Normalize scheduler tuning values into bounded floats."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        try:
            normalized = float(value)
        except OverflowError:
            return default
    elif isinstance(value, str):
        try:
            normalized = float(value.strip())
        except (ValueError, OverflowError):
            return default
    else:
        return default

    if not math.isfinite(normalized):
        return default
    if normalized < min_value:
        return default
    if max_value is not None and normalized > max_value:
        return default
    return normalized


# Accepted ``scheduler.budget_on_exceed`` values (issue #353). Kept next to the
# normalizer so the API save path can reject invalid values with a 400 instead
# of silently writing a mode the gate does not implement.
BUDGET_ON_EXCEED_MODES = frozenset({"pause", "stop", "warn"})


def _normalize_budget_on_exceed(value: object) -> str:
    """Normalize the daily-budget breach mode; unknown values fall back to pause."""
    if isinstance(value, str):
        mode = value.strip().lower()
        if mode in BUDGET_ON_EXCEED_MODES:
            return mode
    return _DEFAULT_BUDGET_ON_EXCEED


PEAK_POLICIES = frozenset({"off", "defer", "prefer"})


def _normalize_peak_policy(value: object) -> str:
    """Normalize ``scheduler.peak_policy``; unknown values disable deferral."""

    if isinstance(value, str):
        policy = value.strip().lower()
        if policy in PEAK_POLICIES:
            return policy
    return _DEFAULT_PEAK_POLICY


def _normalize_peak_hours(value: object) -> str:
    """Validate the optional manual peak-window override.

    Empty is valid (use the catalog). Malformed values fall back to empty
    instead of silently deferring at arbitrary times.
    """

    if value is None:
        return ""
    text = str(value).strip()
    if not text:
        return ""
    from openbiliclaw.runtime.presence import parse_peak_windows

    if not parse_peak_windows(text, offset_minutes=0):
        logger.warning("config: [scheduler].peak_hours 非法，已回退为 catalog 窗口: %s", text)
        return ""
    return text


def _normalize_auto_update_allowed_remotes(value: object) -> list[str]:
    """Normalize auto-update remote allowlist into non-empty string URLs."""
    if not isinstance(value, list):
        return list(_DEFAULT_AUTO_UPDATE_ALLOWED_REMOTES)
    remotes = [str(item).strip() for item in value if str(item).strip()]
    return remotes or list(_DEFAULT_AUTO_UPDATE_ALLOWED_REMOTES)


def _load_batch_platform_cap(value: object) -> int:
    """Enable the experimental ranker only for a valid integer setting."""
    try:
        return _validate_batch_platform_cap(value)
    except ConfigError:
        logger.warning("Invalid scheduler.batch_platform_cap, keeping platform spread disabled")
        return 0


def _validate_batch_platform_cap(value: object) -> int:
    """Reject invalid writes before scheduler normalization can silently disable the cap."""
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10:
        raise ConfigError("scheduler.batch_platform_cap 必须是 0..10 之间的整数")
    return value


def _validate_auto_update_check_interval(value: object) -> int:
    """Reject unsafe save-time updater intervals instead of silently coercing them."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("auto_update_check_interval_hours 必须是整数")
    if value < _MIN_AUTO_UPDATE_CHECK_INTERVAL_HOURS:
        raise ValueError("auto_update_check_interval_hours 必须至少为 1 小时")
    return value


def _collect_llm_instance_routing_issues(llm: LLMConfig) -> list[ConfigIssue]:
    """Validate v2 instance identities, endpoint configs, and route references."""
    issues: list[ConfigIssue] = []
    instances = llm.instances
    free_models = [i.model for i in instances.values() if i.provider_type == "siliconflow_free"]
    if len(free_models) != len(set(free_models)):
        issues.append(
            ConfigIssue(
                field="llm.instances",
                message="内置免费模型每个只保留一个固定实例，请勿复制。",
                severity="blocking",
            )
        )

    if not instances:
        issues.append(
            ConfigIssue(
                field="llm.instances",
                message="至少需要新建一个 LLM 实例。",
                severity="blocking",
            )
        )

    for instance_id, instance in instances.items():
        field_prefix = f"llm.instances.{instance_id}"
        if _LLM_INSTANCE_ID_RE.fullmatch(instance_id) is None:
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.id",
                    message=(
                        "实例 ID 只能使用小写字母、数字、`_`、`-`，"
                        "必须以字母或数字开头，最长 64 个字符。"
                    ),
                    severity="blocking",
                )
            )
        provider_type = str(instance.provider_type or "").strip().lower()
        if provider_type not in _SUPPORTED_INSTANCE_PROVIDERS:
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.provider_type",
                    message=(
                        f"不支持的 provider 类型: `{instance.provider_type}`。仅支持: "
                        f"{', '.join(sorted(_SUPPORTED_INSTANCE_PROVIDERS))}。"
                    ),
                    severity="blocking",
                )
            )
            continue
        if not str(instance.name or "").strip():
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.name",
                    message="实例名称不能为空。",
                    severity="blocking",
                )
            )
        if instance.num_ctx < 0:
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.num_ctx",
                    message="`num_ctx` 不能小于 0。",
                    severity="blocking",
                )
            )

        auth_mode = str(instance.auth_mode or "").strip().lower()
        if provider_type == "openai" and auth_mode not in _SUPPORTED_OPENAI_AUTH_MODES:
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.auth_mode",
                    message='OpenAI `auth_mode` 仅支持: "", "api_key", "codex_oauth"。',
                    severity="blocking",
                )
            )
        flavor = str(instance.api_flavor or "").strip().lower()
        if (
            provider_type in {"openai", "openai_compatible"}
            and flavor not in _SUPPORTED_OPENAI_API_FLAVORS
        ):
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.api_flavor",
                    message='`api_flavor` 仅支持: "", "chat_completions", "responses"。',
                    severity="blocking",
                )
            )
        if provider_type == "openai" and auth_mode == "codex_oauth":
            if not _is_codex_oauth_base_url(instance.base_url):
                issues.append(
                    ConfigIssue(
                        field=f"{field_prefix}.base_url",
                        message=(
                            "Codex OAuth 只允许留空 base_url 或使用官方 Codex 传输端点 "
                            "`https://chatgpt.com/backend-api`，避免把 ChatGPT token "
                            "发送给第三方中转站或 OpenAI Platform API。"
                        ),
                        severity="blocking",
                    )
                )
            if flavor and flavor != "responses":
                issues.append(
                    ConfigIssue(
                        field=f"{field_prefix}.api_flavor",
                        message=(
                            '`auth_mode = "codex_oauth"` 使用独立的 Codex ChatGPT '
                            "传输通道，`api_flavor` 会被忽略；无需设置。"
                        ),
                    )
                )
            try:
                from openbiliclaw.llm.codex_auth import codex_credentials_exist

                has_codex_credentials = codex_credentials_exist()
            except Exception:
                has_codex_credentials = False
            if not has_codex_credentials:
                issues.append(
                    ConfigIssue(
                        field=f"{field_prefix}.auth_mode",
                        message="未找到 Codex OAuth 凭据，请先运行 `openbiliclaw login codex`。",
                    )
                )

        if provider_type == "siliconflow_free":
            from openbiliclaw.llm.sponsored_profiles import CHAT_MODELS

            if instance != builtin_siliconflow_instance(instance.model):
                issues.append(
                    ConfigIssue(
                        field=field_prefix,
                        message="内置免费实例配置不可修改，请通过调用链选择或切换。",
                        severity="blocking",
                    )
                )
            if instance.model not in CHAT_MODELS:
                issues.append(
                    ConfigIssue(
                        field=f"{field_prefix}.model",
                        message="请选择 Qwen3-8B 或 Qwen3.5-4B。",
                        severity="blocking",
                    )
                )
            if any(
                (
                    instance.api_key,
                    instance.base_url,
                    instance.auth_mode,
                    instance.api_flavor,
                    instance.http_referer,
                    instance.x_title,
                )
            ):
                issues.append(
                    ConfigIssue(
                        field=field_prefix,
                        message="内置免费实例由安全组件管理凭据与地址，不接受自定义 Key 或端点。",
                        severity="blocking",
                    )
                )
        if not instance.enabled:
            continue
        if not str(instance.model or "").strip():
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.model",
                    message="启用的 LLM 实例必须明确填写模型。",
                    severity="blocking",
                )
            )
        uses_codex_oauth = provider_type == "openai" and auth_mode == "codex_oauth"
        has_env_key = provider_type == "gemini" and bool(_gemini_api_key_from_env())
        if (
            provider_type in _REMOTE_PROVIDER_FIELDS
            and provider_type not in _KEY_OPTIONAL_PROVIDERS
            and not str(instance.api_key or "").strip()
            and not uses_codex_oauth
            and not has_env_key
        ):
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.api_key",
                    message=f"启用的 `{provider_type}` 实例缺少 API Key。",
                    severity="blocking",
                )
            )
        if provider_type == "openai_compatible" and not str(instance.base_url or "").strip():
            issues.append(
                ConfigIssue(
                    field=f"{field_prefix}.base_url",
                    message="OpenAI-compatible 实例必须填写 Base URL。",
                    severity="blocking",
                )
            )

    def _validate_chain(field_name: str, chain: list[str], *, allow_empty: bool) -> None:
        normalized = [str(item).strip().lower() for item in chain if str(item).strip()]
        if not normalized and not allow_empty:
            issues.append(
                ConfigIssue(
                    field=field_name,
                    message="调用链至少需要一个实例。",
                    severity="blocking",
                )
            )
            return
        if len(normalized) != len(set(normalized)):
            issues.append(
                ConfigIssue(
                    field=field_name,
                    message="同一调用链不能重复引用同一个实例。",
                    severity="blocking",
                )
            )
        for instance_id in normalized:
            instance = instances.get(instance_id)
            if instance is None:
                issues.append(
                    ConfigIssue(
                        field=field_name,
                        message=f"调用链引用了不存在的实例 `{instance_id}`。",
                        severity="blocking",
                    )
                )
            elif not instance.enabled:
                issues.append(
                    ConfigIssue(
                        field=field_name,
                        message=f"调用链引用了已停用的实例 `{instance_id}`。",
                        severity="blocking",
                    )
                )

    _validate_chain("llm.default_chain", llm.default_chain, allow_empty=False)
    for bucket in _LLM_MODULE_BUCKETS:
        route = getattr(llm, bucket)
        field_name = f"llm.routes.{bucket}.chain"
        if route.inherit:
            if route.chain:
                issues.append(
                    ConfigIssue(
                        field=field_name,
                        message="模块当前继承全局调用链；保存时会忽略它自己的 chain。",
                    )
                )
            continue
        _validate_chain(field_name, route.chain, allow_empty=False)
    return issues


_SOURCE_DATE_PREFERENCE_KEYS = (
    "recommendation_date_preset",
    "recommendation_date_start",
    "recommendation_date_end",
    "recommendation_date_weight",
)

_SOURCE_DATE_PREFERENCE_SLUGS = (
    "bilibili",
    "xiaohongshu",
    "douyin",
    "youtube",
    "tiktok",
    "twitter",
    "zhihu",
    "reddit",
    "bangumi",
    "github",
    "linuxdo",
    "v2ex",
    "weibo",
    "instagram",
    "web",
)


def _apply_source_date_preferences_from_raw(sources: SourcesConfig, **raws: object) -> None:
    """Populate per-source publication-date fields from raw TOML sections."""

    legacy_bilibili_raw = raws.get("legacy_bilibili")
    for slug in _SOURCE_DATE_PREFERENCE_SLUGS:
        source_cfg = getattr(sources, slug)
        raw_value = raws.get(slug)
        raw: dict[str, Any] = raw_value if isinstance(raw_value, dict) else {}
        # 兼容旧 PR 草案里的 `[bilibili].recommendation_date_*` 位置：保存时
        # 会统一写到 `[sources.bilibili]`，但加载时仍读取旧字段避免配置丢失。
        if (
            slug == "bilibili"
            and isinstance(legacy_bilibili_raw, dict)
            and "recommendation_date_preset" not in raw
        ):
            raw = {**legacy_bilibili_raw, **raw}
        source_cfg.recommendation_date_preset = str(
            raw.get("recommendation_date_preset", "all") or "all"
        )
        source_cfg.recommendation_date_start = str(raw.get("recommendation_date_start", "") or "")
        source_cfg.recommendation_date_end = str(raw.get("recommendation_date_end", "") or "")
        source_cfg.recommendation_date_weight = raw.get("recommendation_date_weight", 0.5)


def publication_date_preference_for_source(source_cfg: object) -> Any:
    """Build a ``PublicationDatePreference`` from a source config object."""

    from openbiliclaw.recommendation.publication_preference import (
        PublicationDatePreference,
    )

    return PublicationDatePreference(
        preset=getattr(source_cfg, "recommendation_date_preset", "all"),
        start_date=getattr(source_cfg, "recommendation_date_start", ""),
        end_date=getattr(source_cfg, "recommendation_date_end", ""),
        weight=getattr(source_cfg, "recommendation_date_weight", 0.5),
    )


def source_date_preferences(config: Config) -> dict[str, Any]:
    """Build the per-source publication-date preference map used by discovery."""

    sources = getattr(config, "sources", None)
    if sources is None:
        return {}
    return {
        slug: publication_date_preference_for_source(getattr(sources, slug, None))
        for slug in _SOURCE_DATE_PREFERENCE_SLUGS
    }


def _source_date_preference_issues(config: Config) -> list[ConfigIssue]:
    """Return blocking issues for malformed per-source date preferences."""

    issues: list[ConfigIssue] = []
    for slug in _SOURCE_DATE_PREFERENCE_SLUGS:
        source_cfg = getattr(config.sources, slug, None)
        if source_cfg is None:
            continue
        try:
            publication_date_preference_for_source(source_cfg)
        except (TypeError, ValueError) as exc:
            issues.append(
                ConfigIssue(
                    field=f"sources.{slug}.recommendation_date",
                    message=f"{slug} 推荐发布日期配置无效: {exc}",
                    severity="blocking",
                )
            )
    return issues


def _collect_config_issues(config: Config) -> list[ConfigIssue]:
    """Collect non-fatal config issues to display as guidance."""
    if config.llm.sponsored.enabled:
        config = deepcopy(config)
        migrate_sponsored_provider_config(config.llm)
    issues: list[ConfigIssue] = _jev_decision_config_issues(config.decision.providers.jev)
    issues.extend(_director_route_issues(config))

    try:
        normalize_tailnet_hostname(config.tailnet.hostname)
    except ConfigError as exc:
        issues.append(
            ConfigIssue(
                field="tailnet.hostname",
                message=str(exc).removeprefix("tailnet.hostname: "),
                severity="blocking",
            )
        )

    sponsored = getattr(config.llm, "sponsored", None)
    if sponsored is not None:
        from openbiliclaw.llm.sponsored_profiles import CHAT_MODELS

        if sponsored.embedding_mode not in {"cloud", "local"}:
            issues.append(
                ConfigIssue(
                    field="llm.sponsored.embedding_mode",
                    message="请选择 cloud（硅基流动）或 local（本地 Ollama）向量模式",
                    severity="blocking",
                )
            )
        if (
            sponsored.enabled
            and sponsored.embedding_mode == "local"
            and (config.llm.embedding.provider != "ollama")
        ):
            issues.append(
                ConfigIssue(
                    field="llm.embedding.provider",
                    message="免费方案的本地向量模式需要配置 Ollama；请重新选择本地向量并保存。",
                    severity="blocking",
                )
            )
        if sponsored.model not in CHAT_MODELS:
            issues.append(
                ConfigIssue(
                    field="llm.sponsored.model",
                    message="请选择 Qwen3-8B 或 Qwen3.5-4B",
                    severity="blocking",
                )
            )
    if sponsored is not None and uses_siliconflow_free(config.llm) and sponsored.relay_url:
        from openbiliclaw.runtime.relay_release import validate_relay_url

        try:
            validate_relay_url(sponsored.relay_url)
        except ValueError:
            issues.append(
                ConfigIssue(
                    field="llm.sponsored.relay_url",
                    message="免费中继地址必须使用 HTTPS。",
                    severity="blocking",
                )
            )
    if sponsored is not None and uses_siliconflow_free(config.llm) and not sponsored.relay_url:
        runtime_path = str(getattr(sponsored, "runtime_path", "") or "").strip()
        if not runtime_path:
            from openbiliclaw.runtime.sponsored_bundle import installed_runtime_command

            runtime_path = installed_runtime_command()
        try:
            command = shlex.split(runtime_path)
        except ValueError:
            command = []
        if not runtime_path:
            issues.append(
                ConfigIssue(
                    field="llm.sponsored.runtime_path",
                    message=("免费模型组件尚未安装或需要更新，请在模型设置中准备免费组件后重试。"),
                    severity="blocking",
                )
            )
        elif not command or shutil.which(command[0]) is None:
            issues.append(
                ConfigIssue(
                    field="llm.sponsored.runtime_path",
                    message=(
                        f"未找到 Sponsored Runtime：{runtime_path}。"
                        "请确认官方安装包完整或在调用链中改用其他实例。"
                    ),
                    severity="warning",
                )
            )

    incremental_intervals = (
        ("source_incremental_hours", config.scheduler.source_incremental_hours, False),
        ("xhs_incremental_hours", config.scheduler.xhs_incremental_hours, True),
        ("douyin_incremental_hours", config.scheduler.douyin_incremental_hours, True),
        ("youtube_incremental_hours", config.scheduler.youtube_incremental_hours, True),
        ("zhihu_incremental_hours", config.scheduler.zhihu_incremental_hours, True),
        ("reddit_incremental_hours", config.scheduler.reddit_incremental_hours, True),
        ("linuxdo_incremental_hours", config.scheduler.linuxdo_incremental_hours, True),
        ("v2ex_incremental_hours", config.scheduler.v2ex_incremental_hours, True),
        ("tiktok_incremental_hours", config.scheduler.tiktok_incremental_hours, True),
    )
    for field_name, value, allow_none in incremental_intervals:
        try:
            _normalize_source_incremental_hours(
                value,
                default=None if allow_none else _DEFAULT_SOURCE_INCREMENTAL_HOURS,
                allow_none=allow_none,
                strict=True,
            )
        except ValueError as exc:
            issues.append(
                ConfigIssue(
                    field=f"scheduler.{field_name}",
                    message=str(exc),
                    severity="blocking",
                )
            )

    try:
        from openbiliclaw.sources.bangumi_client import validate_bangumi_username

        validate_bangumi_username(config.sources.bangumi.username)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.bangumi.username",
                message=str(exc),
                severity="blocking",
            )
        )

    try:
        from openbiliclaw.sources.bangumi_client import validate_bangumi_access_token

        validate_bangumi_access_token(config.sources.bangumi.access_token)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.bangumi.access_token",
                message=str(exc),
                severity="blocking",
            )
        )

    from openbiliclaw.sources.github_client import (
        validate_github_access_token,
        validate_github_username,
    )

    try:
        validate_github_username(config.sources.github.username)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.github.username",
                message=str(exc),
                severity="blocking",
            )
        )
    try:
        validate_github_access_token(config.sources.github.access_token)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.github.access_token",
                message=str(exc),
                severity="blocking",
            )
        )
    try:
        normalize_github_source_config(deepcopy(config.sources.github), strict=True)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.github",
                message=str(exc),
                severity="blocking",
            )
        )

    from openbiliclaw.sources.v2ex_client import (
        validate_v2ex_access_token,
        validate_v2ex_username,
    )

    try:
        validate_v2ex_username(config.sources.v2ex.username)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.v2ex.username",
                message=str(exc),
                severity="blocking",
            )
        )
    try:
        validate_v2ex_access_token(config.sources.v2ex.access_token)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.v2ex.access_token",
                message=str(exc),
                severity="blocking",
            )
        )
    try:
        normalize_v2ex_source_config(deepcopy(config.sources.v2ex), strict=True)
    except ValueError as exc:
        issues.append(
            ConfigIssue(
                field="sources.v2ex",
                message=str(exc),
                severity="blocking",
            )
        )

    if config.api.auth.enabled and not config.api.auth.password_hash.strip():
        issues.append(
            ConfigIssue(
                field="api.auth.password_hash",
                message=(
                    "已开启 `api.auth.enabled` 但未设置密码。"
                    "请用 `openbiliclaw set-password` 设置，或关闭门禁。"
                ),
                severity="blocking",
            )
        )

    issues.extend(_source_date_preference_issues(config))

    if config.bilibili.auth_method not in _SUPPORTED_AUTH_METHODS:
        supported = ", ".join(sorted(_SUPPORTED_AUTH_METHODS))
        issues.append(
            ConfigIssue(
                field="bilibili.auth_method",
                message=f"`bilibili.auth_method` 仅支持: {supported}。",
            )
        )

    if str(config.soul.posture_gate_mode or "").strip().lower() not in _POSTURE_GATE_MODES:
        issues.append(
            ConfigIssue(
                field="soul.posture_gate_mode",
                message=(
                    f"不支持的 posture_gate_mode: `{config.soul.posture_gate_mode}`。"
                    "仅支持: shadow, enforce, off。"
                ),
                severity="blocking",
            )
        )

    for field_name in (
        "preference_prompt_view",
        "awareness_prompt_view",
        "insight_prompt_view",
    ):
        raw_prompt_view = getattr(config.soul, field_name)
        if str(raw_prompt_view or "").strip().lower() not in _COGNITION_PROMPT_VIEW_MODES:
            issues.append(
                ConfigIssue(
                    field=f"soul.{field_name}",
                    message=(
                        f"不支持的 {field_name}: `{raw_prompt_view}`。仅支持: legacy, compact-v1。"
                    ),
                    severity="blocking",
                )
            )

    if len(config.soul.reply_style) > MAX_SOUL_REPLY_STYLE_CHARS:
        issues.append(
            ConfigIssue(
                field="soul.reply_style",
                message=(
                    f"reply_style 过长: {len(config.soul.reply_style)} 字符,"
                    f"上限 {MAX_SOUL_REPLY_STYLE_CHARS}。"
                ),
                severity="blocking",
            )
        )

    if len(config.soul.dialogue_tone_prompt) > MAX_SOUL_DIALOGUE_TONE_PROMPT_CHARS:
        issues.append(
            ConfigIssue(
                field="soul.dialogue_tone_prompt",
                message=(
                    f"dialogue_tone_prompt 过长: "
                    f"{len(config.soul.dialogue_tone_prompt)} 字符,"
                    f"上限 {MAX_SOUL_DIALOGUE_TONE_PROMPT_CHARS}。"
                ),
                severity="blocking",
            )
        )

    if (
        str(config.soul.topic_lifecycle_serialization or "").strip().lower()
        not in _TOPIC_LIFECYCLE_SERIALIZATION_MODES
    ):
        issues.append(
            ConfigIssue(
                field="soul.topic_lifecycle_serialization",
                message=(
                    "不支持的 topic_lifecycle_serialization: "
                    f"`{config.soul.topic_lifecycle_serialization}`。仅支持: off, on。"
                ),
                severity="blocking",
            )
        )

    for soul_field, min_value, max_value in (
        (
            "awareness_event_batch_size",
            _MIN_COGNITION_AWARENESS_EVENT_BATCH_SIZE,
            _MAX_COGNITION_AWARENESS_EVENT_BATCH_SIZE,
        ),
        (
            "insight_note_batch_size",
            _MIN_COGNITION_INSIGHT_NOTE_BATCH_SIZE,
            _MAX_COGNITION_INSIGHT_NOTE_BATCH_SIZE,
        ),
        ("cognition_max_tokens", _MIN_COGNITION_MAX_TOKENS, _MAX_COGNITION_MAX_TOKENS),
    ):
        raw_value = getattr(config.soul, soul_field)
        if not min_value <= int(raw_value) <= max_value:
            issues.append(
                ConfigIssue(
                    field=f"soul.{soul_field}",
                    message=(f"`soul.{soul_field}` 必须在 {min_value}..{max_value} 之间。"),
                    severity="blocking",
                )
            )

    if config.llm.embedding.provider == "siliconflow_free":
        emb = config.llm.embedding
        if (
            emb.model.strip() not in {"", "BAAI/bge-m3"}
            or emb.api_key
            or emb.base_url
            or emb.multimodal_enabled
            or emb.output_dimensionality != 1024
        ):
            issues.append(
                ConfigIssue(
                    field="llm.embedding",
                    message=(
                        "内置免费 Embedding 仅支持 BAAI/bge-m3、1024 维文本向量，"
                        "凭据与地址由安全组件管理。"
                    ),
                    severity="blocking",
                )
            )

    # Before the default-provider early return: embedding validation must run
    # even when default_provider itself is broken.
    for emb_field, emb_value in (
        ("provider", config.llm.embedding.provider),
        ("fallback_provider", config.llm.embedding.fallback_provider),
    ):
        normalized = str(emb_value or "").strip().lower()
        if normalized not in _SUPPORTED_EMBEDDING_PROVIDERS:
            supported = (
                '"", "siliconflow_free", "ollama", "openai", "gemini", '
                '"openrouter", "openai_compatible", "dashscope"'
            )
            issues.append(
                ConfigIssue(
                    field=f"llm.embedding.{emb_field}",
                    message=(
                        f"不支持的 embedding {emb_field}: `{emb_value}`。仅支持: {supported}。"
                        "如果这个值看起来像被翻译过（例如「奥拉玛」），"
                        "请关闭浏览器的网页翻译后到设置页重新选择。"
                    ),
                    severity="blocking",
                )
            )

    if not (
        _MIN_COPY_READY_TARGET_COUNT
        <= config.scheduler.copy_ready_target_count
        <= _MAX_COPY_READY_TARGET_COUNT
    ):
        issues.append(
            ConfigIssue(
                field="scheduler.copy_ready_target_count",
                message=(
                    "`scheduler.copy_ready_target_count` 必须在 "
                    f"{_MIN_COPY_READY_TARGET_COUNT}..{_MAX_COPY_READY_TARGET_COUNT} 之间。"
                ),
            )
        )

    try:
        _validate_batch_platform_cap(config.scheduler.batch_platform_cap)
    except ConfigError as exc:
        issues.append(
            ConfigIssue(field="scheduler.batch_platform_cap", message=str(exc), severity="blocking")
        )

    if not (_MIN_POOL_TARGET_COUNT <= config.scheduler.pool_target_count <= _MAX_POOL_TARGET_COUNT):
        issues.append(
            ConfigIssue(
                field="scheduler.pool_target_count",
                message=(
                    "`scheduler.pool_target_count` 必须在 "
                    f"{_MIN_POOL_TARGET_COUNT}..{_MAX_POOL_TARGET_COUNT} 之间。"
                ),
            )
        )

    if not (
        _MIN_EVAL_MIN_BATCH_SIZE <= config.scheduler.eval_min_batch_size <= _MAX_EVAL_MIN_BATCH_SIZE
    ):
        issues.append(
            ConfigIssue(
                field="scheduler.eval_min_batch_size",
                message=(
                    "`scheduler.eval_min_batch_size` 必须在 "
                    f"{_MIN_EVAL_MIN_BATCH_SIZE}..{_MAX_EVAL_MIN_BATCH_SIZE} 之间。"
                ),
            )
        )

    if not (
        _MIN_EVAL_MAX_WAIT_SECONDS
        <= config.scheduler.eval_max_wait_seconds
        <= _MAX_EVAL_MAX_WAIT_SECONDS
    ):
        issues.append(
            ConfigIssue(
                field="scheduler.eval_max_wait_seconds",
                message=(
                    "`scheduler.eval_max_wait_seconds` 必须在 "
                    f"{_MIN_EVAL_MAX_WAIT_SECONDS:g}..{_MAX_EVAL_MAX_WAIT_SECONDS:g} 之间。"
                ),
            )
        )

    eval_prefilter_mode = str(config.discovery.eval_prefilter_mode or "").strip().lower()
    if eval_prefilter_mode not in _SUPPORTED_EVAL_PREFILTER_MODES:
        issues.append(
            ConfigIssue(
                field="discovery.eval_prefilter_mode",
                message='`discovery.eval_prefilter_mode` 仅支持: "off", "shadow", "enforce"。',
                severity="blocking",
            )
        )

    eval_scorer = str(config.discovery.eval_scorer or "").strip().lower()
    if eval_scorer not in _SUPPORTED_EVAL_SCORER_MODES:
        issues.append(
            ConfigIssue(
                field="discovery.eval_scorer",
                message='`discovery.eval_scorer` 仅支持: "llm", "shadow", "learned", "jev"。',
                severity="blocking",
            )
        )

    if config.llm.instance_routing:
        issues.extend(_collect_llm_instance_routing_issues(config.llm))
        return issues

    # `[llm].fallback_provider` dead-state validation. The chat fallback
    # chain (llm/base.py `_fallback_order`) deliberately drops an unusable
    # fallback WITHOUT any runtime signal — surfacing the dead state here
    # at save/load time is the only user-visible diagnosis. Runs before the
    # default-provider early return so a broken default provider does not
    # hide fallback problems.
    # Free-only routing never invokes the saved legacy user providers. Keep
    # validating their schema, but require credentials/endpoints only when
    # they are an active route (including an explicitly enabled fallback).
    user_provider_required = not (
        config.llm.sponsored.enabled and not config.llm.sponsored.fallback_to_user_provider
    )
    fallback_name = str(config.llm.fallback_provider or "").strip().lower()
    if fallback_name and user_provider_required:
        default_name = str(config.llm.default_provider or "").strip().lower()
        if fallback_name not in _SUPPORTED_CHAT_PROVIDERS:
            supported = ", ".join(sorted(_SUPPORTED_CHAT_PROVIDERS))
            issues.append(
                ConfigIssue(
                    field="llm.fallback_provider",
                    message=(
                        f"不支持的备选 provider: `{config.llm.fallback_provider}`。"
                        f"仅支持: {supported}。"
                        "如果这个值看起来像被翻译过（例如「奥拉玛」），"
                        "请关闭浏览器的网页翻译后到设置页重新选择。"
                    ),
                    severity="blocking",
                )
            )
        elif fallback_name == default_name:
            issues.append(
                ConfigIssue(
                    field="llm.fallback_provider",
                    message=(
                        "备选与主 Provider 相同时永远不会生效；"
                        "请换一个不同类型的 Provider 或留空关闭 fallback。"
                    ),
                    severity="blocking",
                )
            )
        else:
            # Mirrors the default-provider credential logic below: gemini
            # may take its key from GOOGLE_API_KEY / GEMINI_API_KEY, and
            # openai may authenticate via Codex OAuth instead of api_key.
            fallback_cfg = getattr(config.llm, fallback_name, None)
            fallback_required_field = _REMOTE_PROVIDER_FIELDS.get(fallback_name)
            fallback_has_env_key = fallback_name == "gemini" and bool(_gemini_api_key_from_env())
            fallback_uses_codex_oauth = (
                fallback_name == "openai"
                and config.llm.openai.auth_mode.strip().lower() == "codex_oauth"
            )
            if (
                fallback_required_field
                and fallback_name not in _KEY_OPTIONAL_PROVIDERS
                and fallback_cfg is not None
                and not fallback_cfg.api_key.strip()
                and not fallback_has_env_key
                and not fallback_uses_codex_oauth
            ):
                issues.append(
                    ConfigIssue(
                        field="llm.fallback_provider",
                        message=(
                            f"备选 provider `{fallback_name}` 缺少 `api_key`，不会被注册，"
                            f"fallback 永远不会生效；请填写 `{fallback_required_field}` "
                            "或留空关闭 fallback。"
                        ),
                        severity="blocking",
                    )
                )
            if (
                fallback_name == "openai_compatible"
                and not config.llm.openai_compatible.base_url.strip()
            ):
                issues.append(
                    ConfigIssue(
                        field="llm.fallback_provider",
                        message=(
                            "备选 provider `openai_compatible` 必须填 `base_url` "
                            "(例如 Groq: https://api.groq.com/openai/v1)，"
                            "否则不会被注册，fallback 永远不会生效。"
                        ),
                        severity="blocking",
                    )
                )
            # Keep in sync with llm/registry.py `_maybe_ollama_provider` /
            # `_ollama_is_chat_capable` (config cannot import the registry —
            # cycle). A base URL cannot identify an installed chat model, so
            # fallback Ollama always requires an explicit model.
            if fallback_name == "ollama" and not config.llm.ollama.model.strip():
                issues.append(
                    ConfigIssue(
                        field="llm.fallback_provider",
                        message=(
                            "备选 provider `ollama` 需要在 `[llm.ollama]` 填 `model` "
                            "（例如 `qwen2.5:7b`）；仅填写 `base_url` 无法确定聊天模型，"
                            "fallback 不会生效。"
                        ),
                        severity="blocking",
                    )
                )

    provider_name = str(config.llm.default_provider or "").strip().lower()
    provider_configs: dict[str, LLMProviderConfig] = {
        "openai": config.llm.openai,
        "claude": config.llm.claude,
        "gemini": config.llm.gemini,
        "deepseek": config.llm.deepseek,
        "ollama": config.llm.ollama,
        "openrouter": config.llm.openrouter,
        "openai_compatible": config.llm.openai_compatible,
        "orcarouter": config.llm.orcarouter,
        "requesty": config.llm.requesty,
        "api_route": config.llm.api_route,
        "cheaperinference": config.llm.cheaperinference,
        "opencode_go": config.llm.opencode_go,
    }

    provider_config = provider_configs.get(provider_name)
    if provider_config is None:
        issues.append(
            ConfigIssue(
                field="llm.default_provider",
                message=f"不支持的默认 provider: `{config.llm.default_provider}`。",
                severity="blocking",
            )
        )

    for flavor_provider in ("openai", "openai_compatible"):
        flavor = provider_configs[flavor_provider].api_flavor.strip().lower()
        if flavor not in _SUPPORTED_OPENAI_API_FLAVORS:
            issues.append(
                ConfigIssue(
                    field=f"llm.{flavor_provider}.api_flavor",
                    message=(
                        f"`llm.{flavor_provider}.api_flavor` 仅支持: "
                        '"", "chat_completions", "responses"。'
                    ),
                    severity="blocking",
                )
            )

    openai_auth_mode = config.llm.openai.auth_mode.strip().lower()
    if openai_auth_mode not in _SUPPORTED_OPENAI_AUTH_MODES:
        issues.append(
            ConfigIssue(
                field="llm.openai.auth_mode",
                message='`llm.openai.auth_mode` 仅支持: "", "api_key", "codex_oauth"。',
                severity="blocking",
            )
        )

    if openai_auth_mode == "codex_oauth":
        if config.llm.openai.api_key.strip():
            issues.append(
                ConfigIssue(
                    field="llm.openai.api_key",
                    message='`auth_mode = "codex_oauth"` 时 `api_key` 会被忽略。',
                )
            )
        if not _is_codex_oauth_base_url(config.llm.openai.base_url):
            issues.append(
                ConfigIssue(
                    field="llm.openai.base_url",
                    message=(
                        '`auth_mode = "codex_oauth"` 只允许留空 base_url 或使用官方 '
                        "Codex 传输端点 `https://chatgpt.com/backend-api`，避免把 "
                        "ChatGPT token 发送给第三方中转站或 OpenAI Platform API。"
                    ),
                    severity="blocking",
                )
            )
        if config.llm.openai.api_flavor.strip().lower() not in {"", "responses"}:
            issues.append(
                ConfigIssue(
                    field="llm.openai.api_flavor",
                    message=(
                        '`auth_mode = "codex_oauth"` 使用独立的 Codex ChatGPT '
                        "传输通道，`api_flavor` 会被忽略；无需设置。"
                    ),
                )
            )
        try:
            from openbiliclaw.llm.codex_auth import codex_credentials_exist

            has_codex_credentials = codex_credentials_exist()
        except Exception:
            has_codex_credentials = False
        if not has_codex_credentials and user_provider_required:
            issues.append(
                ConfigIssue(
                    field="llm.openai.codex_oauth",
                    message="未找到 Codex OAuth 凭据，请先运行 `openbiliclaw login codex`。",
                )
            )

    if provider_config is None:
        return issues

    required_field = _REMOTE_PROVIDER_FIELDS.get(provider_name)
    has_env_fallback = provider_name == "gemini" and bool(_gemini_api_key_from_env())
    provider_uses_codex_oauth = provider_name == "openai" and openai_auth_mode == "codex_oauth"
    if (
        user_provider_required
        and required_field
        and provider_name not in _KEY_OPTIONAL_PROVIDERS
        and not provider_config.api_key.strip()
        and not has_env_fallback
        and not provider_uses_codex_oauth
    ):
        issues.append(
            ConfigIssue(
                field=required_field,
                message=(
                    f"默认 provider `{provider_name}` 缺少 `api_key`，请在 config.toml 中填写。"
                ),
            )
        )

    # openai_compatible without an explicit base_url is meaningless — it
    # would just be ``openai`` with extra steps. Surface this so the user
    # knows to fill ``[llm.openai_compatible].base_url`` (Groq:
    # https://api.groq.com/openai/v1, vLLM: http://your-vllm:8000/v1, ...).
    if (
        user_provider_required
        and provider_name == "openai_compatible"
        and not config.llm.openai_compatible.base_url.strip()
    ):
        issues.append(
            ConfigIssue(
                field="llm.openai_compatible.base_url",
                message=(
                    "默认 provider `openai_compatible` 必须填 `base_url` "
                    "(例如 Groq: https://api.groq.com/openai/v1)。"
                ),
            )
        )

    if user_provider_required and provider_name == "ollama" and not config.llm.ollama.model.strip():
        issues.append(
            ConfigIssue(
                field="llm.ollama.model",
                message=(
                    "默认 provider `ollama` 必须明确填写聊天 `model` "
                    "（例如 `qwen2.5:7b`）；系统不会再隐式使用 `llama3`。"
                ),
                severity="blocking",
            )
        )

    return issues


def posture_gate_enforce_readiness_issue(
    config: Config,
    *,
    earliest_valid_at: str,
    valid_count_14d: int,
    valid_count_7d: int,
) -> ConfigIssue | None:
    """Blocking save-time guard for switching ``posture_gate_mode`` to enforce.

    Requires DB-side shadow statistics (computed by
    ``Database.posture_gate_shadow_stats``) — hence it lives outside
    :func:`_collect_config_issues` (which is DB-free) and is invoked by the
    config PUT handler where a database handle is available.

    Three conditions must ALL hold (spec §Phase 3, r4/R3-3): the earliest valid
    shadow judgement is ≥14 days old, ≥10 valid judgements landed in the last 14
    days, and ≥1 in the last 7. ``posture_gate_force_enforce`` bypasses the
    guard (documented risk). Returns a blocking :class:`ConfigIssue` on failure,
    else ``None``.
    """
    if str(config.soul.posture_gate_mode or "").strip().lower() != "enforce":
        return None
    if config.soul.posture_gate_force_enforce:
        return None
    now = datetime.now(UTC)
    earliest: datetime | None = None
    if earliest_valid_at.strip():
        try:
            parsed = datetime.fromisoformat(earliest_valid_at.strip().replace("Z", "+00:00"))
            earliest = (
                parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
            )
        except ValueError:
            earliest = None
    observation_days = (now - earliest).days if earliest is not None else -1
    reasons: list[str] = []
    if observation_days < POSTURE_GATE_ENFORCE_MIN_OBSERVATION_DAYS:
        reasons.append(
            f"shadow 观察不足 {POSTURE_GATE_ENFORCE_MIN_OBSERVATION_DAYS} 天"
            f"（当前 {max(0, observation_days)} 天）"
        )
    if valid_count_14d < POSTURE_GATE_ENFORCE_MIN_VALID_JUDGEMENTS:
        reasons.append(
            f"近 14 天有效判定不足 {POSTURE_GATE_ENFORCE_MIN_VALID_JUDGEMENTS} 条"
            f"（当前 {valid_count_14d} 条）"
        )
    if valid_count_7d < POSTURE_GATE_ENFORCE_MIN_RECENT_COUNT:
        reasons.append("近 7 天没有有效判定")
    if not reasons:
        return None
    return ConfigIssue(
        field="soul.posture_gate_mode",
        message=(
            "态势门控尚未积累足够的 shadow 观察数据，无法切换到 enforce："
            + "；".join(reasons)
            + "。请继续以 shadow 运行，或（有风险地）开启 posture_gate_force_enforce。"
        ),
        severity="blocking",
    )


_CODEX_OAUTH_ALLOWED_BASE_URL_PATHS = {
    "",
    "/backend-api",
    "/backend-api/v1",
    "/backend-api/codex",
    "/backend-api/codex/v1",
    "/backend-api/codex/responses",
}


def _is_codex_oauth_base_url(base_url: str) -> bool:
    """Return whether *base_url* is a legal Codex OAuth target.

    Codex OAuth (ChatGPT subscription) tokens MUST only go to the official
    ``chatgpt.com/backend-api`` Codex transport. The old implementation
    allowed ``api.openai.com``, where ChatGPT tokens fail with ``Missing
    scopes: api.responses.write`` — that is intentionally rejected here.
    """
    raw = base_url.strip()
    if not raw:
        return True
    parsed = urlsplit(raw if "://" in raw else f"https://{raw}")
    if parsed.username is not None or parsed.password is not None:
        return False
    try:
        if parsed.port is not None:
            return False
    except ValueError:
        return False
    path = (parsed.path or "").rstrip("/").lower()
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "chatgpt.com"
        and path in _CODEX_OAUTH_ALLOWED_BASE_URL_PATHS
        and not parsed.query
        and not parsed.fragment
    )


def load_config_with_diagnostics(
    config_path: str | Path | None = None,
    *,
    ensure_default_file: bool = True,
    consult_environment: bool = True,
) -> tuple[Config, ConfigDiagnostics]:
    """Load configuration from TOML file(s).

    Resolution order:
    1. Explicit path (if provided)
    2. config.toml in project root
    3. config.local.toml overrides (if exists)
    4. Environment variable overrides

    Args:
        config_path: Optional explicit path to config file.

    Returns:
        Populated Config instance with diagnostics.
    """
    diagnostics = ConfigDiagnostics()
    raw: dict[str, Any] = {}

    if config_path:
        path = Path(config_path)
        diagnostics.config_path = path
        if path.exists():
            with open(path, "rb") as f:
                raw = tomllib.load(f)
        else:
            diagnostics.messages.append(f"未找到配置文件：{path}，当前使用默认配置。")
    else:
        if ensure_default_file:
            _ensure_default_config_file(diagnostics)
        else:
            diagnostics.config_path = _default_config_path()
        for filename in _CONFIG_FILENAMES:
            path = _project_root() / filename
            if path.exists():
                with open(path, "rb") as f:
                    file_data = tomllib.load(f)
                raw = _deep_merge(raw, file_data)

    if consult_environment:
        raw = _apply_env_overrides(raw)
    # Removed-key notices are collected from the RAW [discovery] table before
    # _build_discovery ever runs — the values are ignored, never fail-fast.
    diagnostics.issues.extend(_removed_discovery_key_issues(raw))
    config = _build_config(raw, consult_environment=consult_environment)
    if config_path is None:
        config.__dict__["_consulted_local_overlay"] = True
    migrate_sponsored_provider_config(config.llm, seed_preset=True)
    install_sponsored_settings(config.llm.sponsored, data_path=config.data_path)
    diagnostics.issues.extend(_collect_config_issues(config))
    return config, diagnostics


def load_config(
    config_path: str | Path | None = None,
    *,
    consult_environment: bool = True,
) -> Config:
    """Load configuration only, without diagnostics."""
    config, _ = load_config_with_diagnostics(
        config_path,
        ensure_default_file=False,
        consult_environment=consult_environment,
    )
    return config


def _auth_env_field_overrides() -> dict[str, bool]:
    """Which renderable ``[api.auth]`` fields are currently env-overridden.

    Maps each persisted field to whether an ``OPENBILICLAW_API_AUTH_*`` var
    currently governs it (``PASSWORD`` and ``PASSWORD_HASH`` both feed
    ``password_hash``). ``trusted_proxies`` / ``allowed_bearer_origins`` have no
    env override (TOML-only) and so never appear here.
    """

    def _set(name: str) -> bool:
        return bool((os.environ.get(name) or "").strip())

    return {
        "enabled": _set("OPENBILICLAW_API_AUTH_ENABLED"),
        "password_hash": _set("OPENBILICLAW_API_AUTH_PASSWORD")
        or _set("OPENBILICLAW_API_AUTH_PASSWORD_HASH"),
        "session_secret": _set("OPENBILICLAW_API_AUTH_SESSION_SECRET"),
        "session_ttl_hours": _set("OPENBILICLAW_API_AUTH_SESSION_TTL_HOURS"),
        "trust_loopback": _set("OPENBILICLAW_API_AUTH_TRUST_LOOPBACK"),
    }


# Maps each ``config.local.toml`` ``[api.auth]`` key to the ``config.toml`` render
# field it shadows (``password`` / ``password_hash`` both feed the credential).
_LOCAL_AUTH_KEY_TO_FIELD = {
    "password": "password_hash",
    "password_hash": "password_hash",
    "enabled": "enabled",
    "session_secret": "session_secret",
    "session_ttl_hours": "session_ttl_hours",
    "trust_loopback": "trust_loopback",
    "trusted_proxies": "trusted_proxies",
    "allowed_bearer_origins": "allowed_bearer_origins",
    "extension_access_enabled": "extension_access_enabled",
    "extension_access_keys": "extension_access_keys",
    "extension_token_ttl_hours": "extension_token_ttl_hours",
}


def _auth_overridden_fields(
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> set[str]:
    """Render fields of ``[api.auth]`` governed by an override LAYER above
    ``config.toml`` — environment variables OR ``config.local.toml`` (both win over
    ``config.toml`` in ``load_config``).

    ``save_config`` must NOT bake the merged in-memory value of these fields into
    ``config.toml``: that would persist the layer's value as a stale literal that
    silently shifts the effective auth once the layer is removed (reviews r4#1 /
    r9 / r10). Such a field is instead written from ``config.toml``'s own on-disk
    value, or omitted (the layer keeps governing at runtime).

    Env vars apply to EVERY load, so env-governed fields always count. But
    ``config.local.toml`` is merged ONLY when ``load_config`` runs with no explicit
    path (the production / default-path invocation); ``load_config(explicit_path)``
    reads that file alone, even when the explicit path happens to equal the runtime
    default. So ``consult_local`` must be False for every explicit-path save, or we
    would preserve/omit fields based on a layer that was never merged (review r11).
    """
    fields = (
        {field for field, on in _auth_env_field_overrides().items() if on}
        if consult_environment
        else set()
    )
    if consult_local:
        for key in config_local_auth_keys():
            mapped = _LOCAL_AUTH_KEY_TO_FIELD.get(key)
            if mapped is not None:
                fields.add(mapped)
    return fields


_CONFIG_THREAD_LOCKS_GUARD = threading.Lock()
_CONFIG_THREAD_LOCKS: dict[Path, threading.RLock] = {}


def _config_thread_lock(path: Path) -> threading.RLock:
    resolved = path.resolve()
    with _CONFIG_THREAD_LOCKS_GUARD:
        lock = _CONFIG_THREAD_LOCKS.get(resolved)
        if lock is None:
            lock = threading.RLock()
            _CONFIG_THREAD_LOCKS[resolved] = lock
        return lock


@contextmanager
def _config_file_lock(path: Path) -> Iterator[None]:
    """Serialize config saves across threads and processes.

    Uses a per-path reentrant thread lock together with a POSIX ``fcntl.flock``
    sidecar lock file (gracefully degrading to the thread lock on non-POSIX
    platforms). The sidecar file is intentionally kept on disk to avoid the
    classic unlink-race where two processes lock distinct inodes.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _config_thread_lock(path)
    with thread_lock:
        if fcntl is None:
            yield
            return
        lock_path = path.with_name(f".{path.name}.lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if os.name != "nt":
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_on_disk_toml(path: Path) -> dict[str, Any] | None:
    """Read and parse an existing TOML config file without swallowing corruption.

    Returns ``None`` when the file does not exist. Raises :class:`ConfigError`
    when the file exists but cannot be decoded as valid UTF-8 TOML so callers
    like :func:`save_config` refuse to silently overwrite and drop ``[api.auth]``.
    """
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        return None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(
            f"现有配置文件 {path} 解析失败（TOML 语法或编码损坏），拒绝覆写以防丢失凭据: {exc}"
        ) from exc
    return data if isinstance(data, dict) else {}


def _read_on_disk_auth(path: Path) -> dict[str, Any]:
    """Return the raw ``[api.auth]`` table currently persisted at ``path`` ({} if none)."""
    data = _read_on_disk_toml(path)
    if not data:
        return {}
    api = data.get("api")
    auth = api.get("auth") if isinstance(api, dict) else None
    return auth if isinstance(auth, dict) else {}


def _tls_proxy_env_overridden_fields() -> set[str]:
    """Return ``[tls_proxy]`` fields currently governed by explicit env vars."""
    return {
        field
        for env_name, field in _TLS_PROXY_ENV_TO_FIELD.items()
        if (os.environ.get(env_name) or "").strip()
    }


def _config_local_tls_proxy_keys() -> set[str]:
    """Return ``[tls_proxy]`` keys shadowed by project-root config.local.toml."""
    local = _project_root() / "config.local.toml"
    try:
        with local.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    tls_proxy = data.get("tls_proxy")
    return set(tls_proxy) if isinstance(tls_proxy, dict) else set()


def _config_local_tailnet_keys() -> set[str]:
    """Return ``[tailnet]`` keys shadowed by project-root config.local.toml."""
    local = _project_root() / "config.local.toml"
    try:
        with local.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    tailnet = data.get("tailnet")
    return set(tailnet) if isinstance(tailnet, dict) else set()


def _tailnet_env_overridden_fields() -> set[str]:
    """Return ``[tailnet]`` fields currently governed by explicit env vars."""
    return {
        field
        for env_name, field in _TAILNET_ENV_TO_FIELD.items()
        if (os.environ.get(env_name) or "").strip()
    }


def _tailnet_overridden_fields(
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> set[str]:
    """Return Tailnet fields whose values come from a higher-precedence layer."""
    overridden = _tailnet_env_overridden_fields() if consult_environment else set()
    if consult_local:
        overridden.update(_config_local_tailnet_keys())
    return overridden


def _tls_proxy_overridden_fields(
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> set[str]:
    """Return TLS fields whose effective values come from an override layer."""
    overridden = _tls_proxy_env_overridden_fields() if consult_environment else set()
    if consult_local:
        overridden.update(_config_local_tls_proxy_keys())
    return overridden


def _read_on_disk_tls_proxy(path: Path) -> dict[str, Any]:
    """Return the raw base-file ``[tls_proxy]`` table at ``path`` ({} if absent)."""
    data = _read_on_disk_toml(path)
    if not data:
        return {}
    tls_proxy = data.get("tls_proxy")
    return tls_proxy if isinstance(tls_proxy, dict) else {}


def _read_on_disk_tailnet(path: Path) -> dict[str, Any]:
    """Return the raw base-file ``[tailnet]`` table at ``path`` ({} if absent)."""
    data = _read_on_disk_toml(path)
    if not data:
        return {}
    tailnet = data.get("tailnet")
    return tailnet if isinstance(tailnet, dict) else {}


def _read_on_disk_autostart(path: Path) -> dict[str, Any]:
    """Return the raw ``[autostart]`` table currently persisted at ``path`` ({} if none)."""
    data = _read_on_disk_toml(path)
    if not data:
        return {}
    autostart = data.get("autostart")
    return autostart if isinstance(autostart, dict) else {}


def _uses_native_llm_routing(raw: object) -> bool:
    """Return whether parsed TOML contains the v2 LLM routing schema."""
    if not isinstance(raw, dict):
        return False
    llm = raw.get("llm")
    if not isinstance(llm, dict):
        return False
    try:
        routing_version = int(llm.get("routing_version", 0) or 0)
    except (TypeError, ValueError):
        routing_version = 0
    return bool(
        routing_version >= 2 or "instances" in llm or "default_chain" in llm or "routes" in llm
    )


def llm_migration_backup_path(config_path: str | Path) -> Path:
    """Return the permanent one-time backup path for a v1-to-v2 migration."""
    path = Path(config_path)
    return path.with_name(f"{path.name}.pre-llm-routing.bak")


def _create_llm_migration_backup(path: Path) -> Path | None:
    """Save the exact pre-v2 file once; never overwrite an earlier backup."""
    try:
        source = path.read_bytes()
    except FileNotFoundError:
        return None

    try:
        parsed = tomllib.loads(source.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        # Preserve a malformed pre-migration file too. save_config historically
        # overwrote it; the new safety layer must not make recovery worse.
        parsed = {}
    if _uses_native_llm_routing(parsed):
        return None

    backup = llm_migration_backup_path(path)
    source_mode = path.stat().st_mode & 0o777
    try:
        descriptor = os.open(
            backup,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            source_mode,
        )
    except FileExistsError:
        return None

    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(source)
            handle.flush()
            os.fsync(handle.fileno())
        # os.open applies umask, which can only make creation stricter. Restore
        # the exact source mode after all bytes are durable; the backup is never
        # more permissive than the source, even for the instant it is created.
        backup.chmod(source_mode)
    except Exception:
        backup.unlink(missing_ok=True)
        raise
    return backup


def _api_auth_lines(
    config: Config,
    on_disk_auth: dict[str, Any] | None,
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> list[str]:
    """Render the ``[api.auth]`` block, preserving on-disk credential provenance.

    ``on_disk_auth`` is the raw ``[api.auth]`` table currently on disk (``None``
    only when no file exists). Two preservation rules keep an unrelated write from
    silently changing the effective auth:

    1. **Override-layer fields (reviews r4#1 / r9 / r10).** Any field governed by an
       override LAYER above ``config.toml`` — an ``OPENBILICLAW_API_AUTH_*`` env var
       OR a ``config.local.toml`` ``[api.auth]`` key (both win in ``load_config``) —
       must NOT be re-rendered from the merged in-memory Config: that would bake the
       layer's value into ``config.toml`` as a stale literal that shifts the trust
       boundary / session lifetime once the layer is removed. Such a field is
       written from ``config.toml``'s own on-disk value (coerced exactly as the
       loader would, review r5#1) or omitted (falls back to default; the layer
       keeps governing at runtime).
    2. **Plaintext password convenience (review r8).** When the credential is NOT
       layer-governed and the operator uses an on-disk plaintext ``password`` key
       that the in-memory hash still verifies against, the credential is unchanged →
       keep the plaintext line so the reconcile fingerprint basis stays ``pw:`` and
       an unrelated save doesn't flip it to ``ph:`` and spuriously revoke remembered
       sessions on restart.

    All writers (`save_config` from startup secret-gen, `PUT /api/config`, cookie
    sync, admin, CLI) go through here, so the protection is central. (Layer-shadowed
    writes that *intend* to change auth, e.g. the admin endpoint, additionally do an
    effective-reload verify and refuse — see review r9.)
    """
    auth = config.api.auth
    overridden = _auth_overridden_fields(
        consult_local=consult_local,
        consult_environment=consult_environment,
    )
    disk = on_disk_auth or {}
    lines = ["[api.auth]"]

    def emit(field: str, mem_line: str, disk_repr: Callable[[Any], str]) -> None:
        if field in overridden:
            if field in disk:
                # Re-render the base file's own value through the loader's coercion
                # (review r5#1) — never persist the override-layer value.
                lines.append(f"{field} = {disk_repr(disk[field])}")
            # else: omit — base file has no value; falls back to default at load
        else:
            lines.append(mem_line)

    emit("enabled", f"enabled = {_toml_bool(auth.enabled)}", lambda v: _toml_bool(_coerce_bool(v)))
    # The password credential maps from env PASSWORD / _PASSWORD_HASH and the
    # config.local `password` / `password_hash` keys onto the rendered field
    # `password_hash`; _build_api_auth honors EITHER an on-disk plaintext `password`
    # (hashed, preferred) OR `password_hash`.
    if "password_hash" in overridden:
        # a layer governs the credential → preserve whichever on-disk key(s) the
        # operator wrote in config.toml so removing the layer restores their own
        # password instead of leaving `enabled = true` with no credential (r6#1).
        disk_pw = disk.get("password")
        if disk_pw is not None and str(disk_pw).strip():
            lines.append(f"password = {_toml_string(str(disk_pw))}")
        disk_hash = disk.get("password_hash")
        if disk_hash is not None and str(disk_hash).strip():
            lines.append(f"password_hash = {_toml_string(str(disk_hash))}")
        # neither present → omit (no on-disk credential to preserve)
    elif _hash_matches_plaintext(disk.get("password"), auth.password_hash):
        # unchanged plaintext-backed credential → keep the plaintext line so the
        # reconcile fingerprint basis stays "pw:"+plain across restarts (r8).
        lines.append(f"password = {_toml_string(str(disk['password']))}")
    else:
        # no on-disk plaintext, or it no longer matches (password was changed in
        # memory, e.g. set-password) → persist the in-memory hash.
        lines.append(f"password_hash = {_toml_string(auth.password_hash)}")
    emit(
        "session_secret",
        f"session_secret = {_toml_string(auth.session_secret)}",
        lambda v: _toml_string(str(v)),
    )
    emit(
        "session_ttl_hours",
        f"session_ttl_hours = {auth.session_ttl_hours}",
        lambda v: str(_coerce_ttl_hours(v)),
    )
    emit(
        "trust_loopback",
        f"trust_loopback = {_toml_bool(auth.trust_loopback)}",
        lambda v: _toml_bool(_coerce_bool(v, default=True)),
    )
    # These two have no env override but config.local.toml CAN shadow them, so they
    # go through emit too (preserve the base file's list, or omit).
    emit(
        "trusted_proxies",
        f"trusted_proxies = {_toml_str_list(auth.trusted_proxies)}",
        lambda v: _toml_str_list(_coerce_str_list(v)),
    )
    emit(
        "allowed_bearer_origins",
        f"allowed_bearer_origins = {_toml_str_list(auth.allowed_bearer_origins)}",
        lambda v: _toml_str_list(_coerce_str_list(v)),
    )
    emit(
        "extension_access_enabled",
        f"extension_access_enabled = {_toml_bool(auth.extension_access_enabled)}",
        lambda v: _toml_bool(_coerce_bool(v)),
    )
    emit(
        "extension_access_keys",
        f"extension_access_keys = {_toml_str_list(auth.extension_access_keys)}",
        lambda v: _toml_str_list(_coerce_str_list(v)),
    )
    emit(
        "extension_token_ttl_hours",
        f"extension_token_ttl_hours = {auth.extension_token_ttl_hours}",
        lambda v: str(_coerce_extension_token_ttl_hours(v)),
    )
    return lines


def _tls_proxy_lines(
    config: Config,
    on_disk_tls_proxy: dict[str, Any] | None,
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> list[str]:
    """Render TLS config without baking env/config.local overrides into the base.

    ``load_config`` returns effective values after higher-precedence layers are
    merged. An unrelated whole-file save must preserve each shadowed field from
    ``config.toml`` itself (or omit it when the base had no value), so deleting an
    env var or ``config.local.toml`` restores the original base/default value.
    """
    tls_proxy = config.tls_proxy
    overridden = _tls_proxy_overridden_fields(
        consult_local=consult_local,
        consult_environment=consult_environment,
    )
    disk = on_disk_tls_proxy or {}
    lines = ["[tls_proxy]"]

    def emit(field: str, memory_line: str, disk_repr: Callable[[Any], str]) -> None:
        if field in overridden:
            if field in disk:
                lines.append(f"{field} = {disk_repr(disk[field])}")
            return
        lines.append(memory_line)

    emit(
        "enabled",
        f"enabled = {_toml_bool(tls_proxy.enabled)}",
        lambda value: _toml_bool(normalize_tls_enabled(value)),
    )
    emit(
        "port",
        f"port = {tls_proxy.port}",
        lambda value: str(normalize_tls_proxy_port(value)),
    )
    emit(
        "cert_dir",
        f"cert_dir = {_toml_string(tls_proxy.cert_dir)}",
        lambda value: _toml_string(normalize_tls_cert_dir(value)),
    )
    emit(
        "san_names",
        f"san_names = {_toml_str_list(tls_proxy.san_names)}",
        lambda value: _toml_str_list(normalize_tls_san_names(value)),
    )
    return lines


def _tailnet_lines(
    config: Config,
    on_disk_tailnet: dict[str, Any] | None,
    *,
    consult_local: bool,
    consult_environment: bool = True,
) -> list[str]:
    """Render Tailnet fields without baking override-layer values into the base."""
    overridden = _tailnet_overridden_fields(
        consult_local=consult_local,
        consult_environment=consult_environment,
    )
    disk = on_disk_tailnet or {}
    lines = ["[tailnet]"]

    if "enabled" in overridden:
        if "enabled" in disk:
            lines.append(f"enabled = {_toml_bool(_coerce_bool(disk['enabled'], default=False))}")
    else:
        lines.append(f"enabled = {_toml_bool(config.tailnet.enabled)}")

    if "hostname" in overridden:
        if "hostname" in disk:
            lines.append(f"hostname = {_toml_string(normalize_tailnet_hostname(disk['hostname']))}")
    else:
        lines.append(f"hostname = {_toml_string(config.tailnet.hostname)}")
    return lines


def _autostart_lines(
    config: Config,
    on_disk_autostart: dict[str, Any] | None,
    *,
    autostart_authoritative: bool,
) -> list[str]:
    """Render ``[autostart]`` without clobbering the OS-registration intent.

    Ordinary whole-file writes can hold a stale ``Config`` snapshot, so they preserve
    the on-disk ``enabled`` value. Apply/CLI writers pass ``autostart_authoritative``
    and become the only code paths allowed to change it. ``manage_ollama`` has no OS
    side effect and is always rendered from memory.
    """
    lines = ["[autostart]"]
    if autostart_authoritative:
        lines.append(f"enabled = {_toml_bool(config.autostart.enabled)}")
    else:
        disk = on_disk_autostart or {}
        if "enabled" in disk:
            lines.append(f"enabled = {_toml_bool(_coerce_bool(disk['enabled'], default=False))}")
    lines.append(f"manage_ollama = {_toml_bool(config.autostart.manage_ollama)}")
    return lines


def save_config(
    config: Config,
    config_path: str | Path | None = None,
    *,
    autostart_authoritative: bool = False,
    preserve_override_provenance: bool = True,
    include_api_auth: bool = True,
) -> Path:
    """Persist a Config dataclass to TOML.

    The first write that replaces an existing legacy LLM schema with native
    instance routing keeps an exact adjacent ``.pre-llm-routing.bak`` copy.
    """
    from openbiliclaw.sources.bangumi_client import (
        validate_bangumi_access_token,
        validate_bangumi_username,
    )

    validate_jev_decision_config(config.decision.providers.jev)
    validate_director_routes(config)
    date_preference_issues = _source_date_preference_issues(config)
    if date_preference_issues:
        first_issue = date_preference_issues[0]
        raise ConfigError(f"{first_issue.field}: {first_issue.message}")

    _validate_auto_update_check_interval(config.scheduler.auto_update_check_interval_hours)
    _validate_batch_platform_cap(config.scheduler.batch_platform_cap)
    for field_name, allow_none in (
        ("source_incremental_hours", False),
        ("xhs_incremental_hours", True),
        ("douyin_incremental_hours", True),
        ("youtube_incremental_hours", True),
        ("zhihu_incremental_hours", True),
        ("reddit_incremental_hours", True),
        ("linuxdo_incremental_hours", True),
        ("v2ex_incremental_hours", True),
        ("tiktok_incremental_hours", True),
    ):
        _normalize_source_incremental_hours(
            getattr(config.scheduler, field_name),
            default=None if allow_none else _DEFAULT_SOURCE_INCREMENTAL_HOURS,
            allow_none=allow_none,
            strict=True,
        )
    config.sources.bangumi.username = validate_bangumi_username(config.sources.bangumi.username)
    config.sources.bangumi.access_token = validate_bangumi_access_token(
        config.sources.bangumi.access_token
    )
    from openbiliclaw.sources.github_client import (
        validate_github_access_token,
        validate_github_username,
    )

    config.sources.github.username = validate_github_username(config.sources.github.username)
    config.sources.github.access_token = validate_github_access_token(
        config.sources.github.access_token
    )
    normalize_github_source_config(config.sources.github, strict=True)
    from openbiliclaw.sources.v2ex_client import (
        validate_v2ex_access_token,
        validate_v2ex_username,
    )

    config.sources.v2ex.username = validate_v2ex_username(config.sources.v2ex.username)
    config.sources.v2ex.access_token = validate_v2ex_access_token(config.sources.v2ex.access_token)
    normalize_v2ex_source_config(config.sources.v2ex, strict=True)
    # Reject invalid TLS writes at the persistence boundary. Keeping the
    # normalized values in-memory also makes the rendered TOML and immediate
    # runtime behavior agree (pitfall rule 7: fail with the real cause).
    config.tls_proxy.port = normalize_tls_proxy_port(config.tls_proxy.port)
    config.tls_proxy.enabled = normalize_tls_enabled(config.tls_proxy.enabled)
    config.tls_proxy.cert_dir = normalize_tls_cert_dir(config.tls_proxy.cert_dir)
    config.tls_proxy.san_names = normalize_tls_san_names(config.tls_proxy.san_names)
    config.tailnet.hostname = normalize_tailnet_hostname(config.tailnet.hostname)
    path = Path(config_path) if config_path is not None else _default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # config.local.toml is merged when load_config runs with no explicit path
    # (which records `_consulted_local_overlay`). Callers that subsequently
    # save via `save_config(cfg, diagnostics.config_path)` pass the default
    # path explicitly; honoring `_consulted_local_overlay` when saving back to
    # the default path prevents baking `config.local.toml` secrets into
    # `config.toml`, while explicit-path loads/saves elsewhere stay unaffected.
    consult_local = config_path is None or (
        bool(config.__dict__.get("_consulted_local_overlay", False))
        and path.resolve() == _default_config_path().resolve()
    )
    migrate_sponsored_provider_config(config.llm)
    with _config_file_lock(path):
        # Single locked read of the existing file; refuses to overwrite
        # corrupted TOML so `[api.auth]` and secrets are never silently wiped.
        on_disk_raw = _read_on_disk_toml(path)
        if on_disk_raw is not None:
            raw_api = on_disk_raw.get("api")
            on_disk_auth: dict[str, Any] | None = (
                raw_api.get("auth")
                if isinstance(raw_api, dict) and isinstance(raw_api.get("auth"), dict)
                else {}
            )
            raw_tls = on_disk_raw.get("tls_proxy")
            on_disk_tls_proxy: dict[str, Any] | None = raw_tls if isinstance(raw_tls, dict) else {}
            raw_tailnet = on_disk_raw.get("tailnet")
            on_disk_tailnet: dict[str, Any] | None = (
                raw_tailnet if isinstance(raw_tailnet, dict) else {}
            )
            raw_autostart = on_disk_raw.get("autostart")
            on_disk_autostart: dict[str, Any] | None = (
                raw_autostart if isinstance(raw_autostart, dict) else {}
            )
            raw_general = on_disk_raw.get("general")
            on_disk_general: dict[str, Any] | None = (
                raw_general if isinstance(raw_general, dict) else {}
            )
        else:
            on_disk_auth = None
            on_disk_tls_proxy = None
            on_disk_tailnet = None
            on_disk_autostart = None
            on_disk_general = None

        rendered = _render_config_toml(
            config,
            on_disk_auth=on_disk_auth,
            on_disk_tls_proxy=on_disk_tls_proxy,
            on_disk_tailnet=on_disk_tailnet,
            on_disk_autostart=on_disk_autostart,
            on_disk_general=on_disk_general,
            autostart_authoritative=autostart_authoritative,
            consult_local=consult_local,
            consult_environment=preserve_override_provenance,
            include_api_auth=include_api_auth,
        )
        try:
            tomllib.loads(rendered)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"生成的配置 TOML 非法，已拒绝写入 {path}: {exc}") from exc

        if config.llm.instance_routing and on_disk_raw is not None:
            _create_llm_migration_backup(path)

        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        tmp_path = Path(tmp_name)
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    return path


# Frozen from backend-v0.3.180. Its reader passes whole TOML tables to dataclass
# constructors, so derive this export from the old contract, never current fields.
_V180_CHAT = ("openai", "claude", "gemini", "deepseek", "ollama", "openrouter", "openai_compatible")
_V180_FIELDS = {
    **{
        f"llm.{provider}": (
            "api_key model base_url auth_mode api_flavor http_referer x_title "
            "reasoning_effort num_ctx"
        )
        for provider in _V180_CHAT
    },
    "general": "language data_dir",
    "api": "host port",
    "api.auth": (
        "enabled password_hash session_secret session_ttl_hours trust_loopback trusted_proxies "
        "allowed_bearer_origins extension_access_enabled extension_access_keys "
        "extension_token_ttl_hours password"
    ),
    "llm": "default_provider concurrency timeout fallback_provider",
    "llm.embedding": (
        "provider model api_key base_url output_dimensionality similarity_threshold "
        "fallback_enabled fallback_provider multimodal_enabled"
    ),
    "llm.soul": "provider model",
    "llm.discovery": "provider model",
    "llm.recommendation": "provider model",
    "llm.evaluation": "provider model",
    "bilibili": "auth_method cookie proxy",
    "bilibili.browser": "executable headed",
    "network": "mode proxy",
    "sources.browser": "cdp_url headed",
    "sources.bilibili": "enabled",
    "sources.xiaohongshu": (
        "enabled daily_search_budget daily_creator_budget task_interval_seconds"
    ),
    "sources.douyin": (
        "enabled mode cookie_env daily_search_budget daily_hot_budget daily_feed_budget "
        "request_interval_seconds"
    ),
    "sources.youtube": (
        "enabled daily_search_budget daily_trending_budget daily_channel_budget "
        "request_interval_seconds min_interval_minutes"
    ),
    "sources.twitter": (
        "enabled mode cookie_env daily_search_budget daily_feed_budget daily_creator_budget "
        "request_interval_seconds min_interval_minutes"
    ),
    "sources.zhihu": (
        "enabled source_modes daily_search_budget daily_hot_budget daily_feed_budget "
        "daily_creator_budget daily_related_budget request_interval_seconds "
        "min_interval_minutes"
    ),
    "sources.reddit": (
        "enabled backend source_modes daily_search_budget daily_hot_budget "
        "daily_subreddit_budget daily_related_budget request_interval_seconds "
        "min_interval_minutes"
    ),
    "sources.bangumi": (
        "enabled username access_token subject_types source_modes daily_search_budget "
        "daily_ranked_budget daily_latest_budget request_interval_seconds min_interval_minutes "
        "bootstrap_limit"
    ),
    "scheduler": (
        "enabled pause_on_extension_disconnect extension_disconnect_grace_seconds "
        "discovery_cron pool_target_count account_sync_interval_hours "
        "refresh_check_interval_seconds signal_event_threshold trending_refresh_hours "
        "explore_refresh_hours discovery_limit delight_queue_limit "
        "proactive_push_interval_seconds speculator_idle_interval_minutes "
        "profile_consolidation_enabled profile_consolidation_interval_hours "
        "profile_consolidation_like_target_upper profile_consolidation_like_target_soft "
        "profile_consolidation_archive_enabled speculation_interval_minutes "
        "speculation_ttl_days speculation_cooldown_days speculation_confirmation_threshold "
        "speculation_max_active speculation_max_primary_interests "
        "speculation_max_secondary_interests avoidance_speculation_interval_minutes "
        "avoidance_speculation_ttl_days avoidance_speculation_cooldown_days "
        "avoidance_speculation_confirmation_threshold avoidance_speculation_max_active "
        "feedback_batch_threshold auto_update_enabled auto_update_check_interval_hours "
        "auto_update_allow_prerelease auto_update_allowed_remotes"
    ),
    "scheduler.pool_source_shares": (
        "bilibili xiaohongshu douyin youtube twitter zhihu reddit bangumi"
    ),
    "discovery": (
        "unified_keyword_planner_enabled kw_cache_high kw_cache_low gen_batch fetch_batch "
        "history_window_size history_window_hours claim_lease_minutes planner_poll_seconds "
        "plan_ttl_hours admission_min_score candidate_eval_concurrency "
        "inspiration_search_enabled inspiration_search_backends "
        "inspiration_replace_merged_keywords inspiration_breadth multimodal_evaluation_enabled "
        "multimodal_batch_size multimodal_image_max_px multimodal_image_quality "
        "multimodal_image_timeout_seconds"
    ),
    "autostart": "enabled manage_ollama",
    "saved_sync": "auto_sync_enabled",
    "storage": "db_path",
    "logging": (
        "level file_level directory filename max_file_size_mb backup_count aggregate_budget_mb "
        "unmanaged_truncate_mb unmanaged_max_age_days"
    ),
    "soul.preference": "satisfaction_filter_enabled",
}


def load_legacy_export_source(path: Path) -> Config:
    """Read a rollback source without creating it or merging runtime overrides."""
    raw = _read_on_disk_toml(path)
    if not raw:
        raise ConfigError("config.toml 不存在或为空，无法导出旧版配置。")
    try:
        config = _build_config(raw, consult_environment=False)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ConfigError("config.toml 结构无效，无法导出旧版配置。") from exc
    # Check before projection: dropping a free primary can promote a paid fallback.
    if uses_siliconflow_free(config.llm):
        raise ConfigError("0.3.180 不支持当前免费模型路由，为避免切换至付费模型，已拒绝导出。")
    return config


def render_legacy_180_export(config: Config) -> str:
    """Render an already projected fixed-provider configuration for v0.3.180."""
    llm = config.llm
    routes = [llm.fallback_provider, *(getattr(llm, key).provider for key in _LLM_MODULE_BUCKETS)]
    if (
        llm.instance_routing
        or llm.default_provider not in _V180_CHAT
        or any(name and name not in _V180_CHAT for name in routes)
    ):
        raise ConfigError("0.3.180 不支持当前聊天模型路由，请先选择旧版本支持的模型。")
    embedding = llm.embedding
    supported = {"", "ollama", "openai", "gemini", "openai_compatible", "dashscope"}
    if embedding.provider not in supported or (
        embedding.fallback_enabled and embedding.fallback_provider not in supported
    ):
        raise ConfigError("0.3.180 不支持当前 Embedding 路由，请先选择旧版本支持的模型。")

    raw = tomllib.loads(_render_config_toml(config, consult_environment=False))
    if "openai_compatible" in (llm.default_provider, *routes):
        # 0.3.180 silently drops keyless chat providers during registration.
        # Match the current SDK placeholder only in this versioned copy.
        compatible = raw["llm"]["openai_compatible"]
        if not compatible.get("base_url", "").strip():
            raise ConfigError("0.3.180 的 openai_compatible 聊天路由必须配置 base_url。")
        if not compatible.get("api_key", "").strip():
            compatible["api_key"] = "not-needed"
    # The old validator checks this field even when fallback is disabled.
    if embedding.fallback_provider not in supported:
        raw["llm"]["embedding"]["fallback_provider"] = ""
    # An empty or wholly unknown list makes 0.3.180 silently enable its
    # default search services, even if the user selected none of them.
    discovery = raw["discovery"]
    backends = [
        name
        for name in discovery["inspiration_search_backends"]
        if name in {"local_cache", "platform_sources", "exa", "you"}
    ]
    if discovery["inspiration_search_enabled"] and not backends:
        raise ConfigError("0.3.180 不支持已启用的灵感搜索来源，无法安全导出。")
    discovery["inspiration_search_backends"] = backends
    scheduler = raw["scheduler"]
    for key in ("trending_refresh", "explore_refresh"):
        # Never increase the request rate when reverting to whole hours.
        scheduler[key + "_hours"] = max(1, (scheduler[key + "_minutes"] + 59) // 60)

    lines: list[str] = []
    for table, names in _V180_FIELDS.items():
        section = raw
        for part in table.split("."):
            section = section[part]
        lines.append(f"[{table}]")
        for name in names.split():
            if name not in section:
                continue
            value = section[name]
            if isinstance(value, str):
                literal = _toml_string(value)
            elif isinstance(value, bool):
                literal = _toml_bool(value)
            elif isinstance(value, int | float):
                literal = str(value)
            elif isinstance(value, list) and all(isinstance(item, str) for item in value):
                literal = _toml_str_list(value)
            else:
                raise ConfigError(f"0.3.180 不支持导出 {table}.{name} 的值类型。")
            lines.append(f"{name} = {literal}")
        lines.append("")
    return "\n".join(lines)


def _render_source_date_preference_lines(source_cfg: object) -> list[str]:
    """Render per-source recommendation date fields when non-default."""

    preset = str(getattr(source_cfg, "recommendation_date_preset", "all") or "all")
    start = str(getattr(source_cfg, "recommendation_date_start", "") or "")
    end = str(getattr(source_cfg, "recommendation_date_end", "") or "")
    weight = getattr(source_cfg, "recommendation_date_weight", 0.5)
    try:
        weight_value = float(weight)
    except (TypeError, ValueError):
        weight_value = 0.5
    if preset == "all" and not start and not end and weight_value == 0.5:
        return []
    return [
        "recommendation_date_preset = " + _toml_string(preset),
        "recommendation_date_start = " + _toml_string(start),
        "recommendation_date_end = " + _toml_string(end),
        f"recommendation_date_weight = {weight_value:g}",
    ]


def _render_config_toml(
    config: Config,
    *,
    on_disk_auth: dict[str, Any] | None = None,
    on_disk_tls_proxy: dict[str, Any] | None = None,
    on_disk_tailnet: dict[str, Any] | None = None,
    on_disk_autostart: dict[str, Any] | None = None,
    on_disk_general: dict[str, Any] | None = None,
    autostart_authoritative: bool = False,
    consult_local: bool = False,
    consult_environment: bool = True,
    include_api_auth: bool = True,
) -> str:
    """Render a Config dataclass into TOML."""
    from openbiliclaw.decision.context_budget import parse_jev_context_limits

    jev = config.decision.providers.jev
    validate_jev_decision_config(jev)
    validate_director_routes(config)
    rendered_data_dir = config.data_dir
    if consult_environment and (os.environ.get("OPENBILICLAW_RUNTIME_DATA_DIR") or "").strip():
        disk_dir = (on_disk_general or {}).get("data_dir")
        rendered_data_dir = (
            str(disk_dir) if isinstance(disk_dir, str) and disk_dir.strip() else "data"
        )
    api_auth_lines = (
        _api_auth_lines(
            config,
            on_disk_auth,
            consult_local=consult_local,
            consult_environment=consult_environment,
        )
        if include_api_auth
        else []
    )
    lines = [
        "[director]",
        f"mode = {_toml_string(config.director.mode)}",
        f"strategy = {_toml_string(config.director.strategy)}",
        f"decision_provider = {_toml_string(config.director.decision_provider)}",
        f"planning_horizon_screens = {config.director.planning_horizon_screens}",
        f"plan_ttl_seconds = {config.director.plan_ttl_seconds}",
        f"planning_budget_seconds = {config.director.planning_budget_seconds}",
        f"decision_budget_seconds = {config.director.decision_budget_seconds}",
        f"max_decision_calls = {config.director.max_decision_calls}",
        f"max_candidates = {config.director.max_candidates}",
        "",
        "[discovery.semantic_filter]",
        f"mode = {_toml_string(config.discovery.semantic_filter.mode)}",
        f"provider = {_toml_string(config.discovery.semantic_filter.provider)}",
        f"refusal_threshold = {config.discovery.semantic_filter.refusal_threshold}",
        f"calibration_tag = {_toml_string(config.discovery.semantic_filter.calibration_tag)}",
        f"calibration_model = {_toml_string(config.discovery.semantic_filter.calibration_model)}",
        f"max_candidates_per_cycle = {config.discovery.semantic_filter.max_candidates_per_cycle}",
        f"max_calls_per_cycle = {config.discovery.semantic_filter.max_calls_per_cycle}",
        f"decision_budget_seconds = {config.discovery.semantic_filter.decision_budget_seconds}",
        "",
        "[discovery.jev_evaluation]",
        f"topic_labels = {_toml_str_list(config.discovery.jev_evaluation.topic_labels)}",
        f"franchise_labels = {_toml_str_list(config.discovery.jev_evaluation.franchise_labels)}",
        f"max_state_question_bytes = {config.discovery.jev_evaluation.max_state_question_bytes}",
        f"max_request_bytes = {config.discovery.jev_evaluation.max_request_bytes}",
        "max_candidates_per_request = "
        f"{config.discovery.jev_evaluation.max_candidates_per_request}",
        f"max_questions_per_request = {config.discovery.jev_evaluation.max_questions_per_request}",
        f"max_question_bytes = {config.discovery.jev_evaluation.max_question_bytes}",
        f"max_calls = {config.discovery.jev_evaluation.max_calls}",
        f"budget_seconds = {config.discovery.jev_evaluation.budget_seconds}",
        "",
        "[decision.providers.jev]",
        f"enabled = {_toml_bool(jev.enabled)}",
        f"model = {_toml_string(jev.model)}",
        f"api_key_env = {_toml_string(jev.api_key_env)}",
        *([f"api_key = {_toml_string(jev.api_key)}"] if jev.api_key else []),
        *(
            [f"endpoint_url = {_toml_string(jev.endpoint_url)}"]
            if jev.endpoint_url != "https://api.typesafe.ai/v1/systemone"
            else []
        ),
        f"timeout_seconds = {jev.timeout_seconds}",
        f"max_attempts = {jev.max_attempts}",
        "",
        *[
            line
            for model, raw_limits in sorted(jev.context_limits.items())
            for limits in (parse_jev_context_limits(raw_limits),)
            for line in (
                f"[decision.providers.jev.context_limits.{_toml_string(model)}]",
                f"max_request_tokens = {limits.max_request_tokens}",
                f"max_state_question_tokens = {limits.max_state_question_tokens}",
                "",
            )
        ],
        "[general]",
        f"language = {_toml_string(config.language)}",
        f"data_dir = {_toml_string(rendered_data_dir)}",
        "",
        "[api]",
        f"host = {_toml_string(config.api.host)}",
        f"port = {config.api.port}",
        "",
        *api_auth_lines,
        "",
        *_tls_proxy_lines(
            config,
            on_disk_tls_proxy,
            consult_local=consult_local,
            consult_environment=consult_environment,
        ),
        "",
        *_tailnet_lines(
            config,
            on_disk_tailnet,
            consult_local=consult_local,
            consult_environment=consult_environment,
        ),
        "",
    ]
    if config.llm.instance_routing:
        lines.extend(
            [
                "[llm]",
                "routing_version = 2",
                "builtin_providers_version = 2",
                f"default_chain = {_toml_str_list(config.llm.default_chain)}",
                f"concurrency = {_normalize_llm_concurrency(config.llm.concurrency)}",
                f"timeout = {_normalize_llm_timeout(config.llm.timeout)}",
                f"cost_multiplier = {config.llm.cost_multiplier}",
                f"cost_aware_routing = {_toml_bool(config.llm.cost_aware_routing)}",
                "",
            ]
        )
        for instance_id, instance in config.llm.instances.items():
            lines.extend(_render_llm_instance_section(instance_id, instance))
    else:
        lines.extend(
            [
                "[llm]",
                f"default_provider = {_toml_string(config.llm.default_provider)}",
                f"concurrency = {_normalize_llm_concurrency(config.llm.concurrency)}",
                f"timeout = {_normalize_llm_timeout(config.llm.timeout)}",
                f"fallback_provider = {_toml_string(config.llm.fallback_provider)}",
                f"cost_multiplier = {config.llm.cost_multiplier}",
                f"cost_aware_routing = {_toml_bool(config.llm.cost_aware_routing)}",
                "",
            ]
        )
        lines.extend(_render_provider_section("openai", config.llm.openai))
        lines.extend(_render_provider_section("claude", config.llm.claude))
        lines.extend(_render_provider_section("gemini", config.llm.gemini))
        lines.extend(_render_provider_section("deepseek", config.llm.deepseek))
        lines.extend(_render_provider_section("ollama", config.llm.ollama))
        lines.extend(_render_provider_section("openrouter", config.llm.openrouter))
        lines.extend(_render_provider_section("orcarouter", config.llm.orcarouter))
        lines.extend(_render_provider_section("openai_compatible", config.llm.openai_compatible))
        lines.extend(_render_provider_section("requesty", config.llm.requesty))
        lines.extend(_render_provider_section("api_route", config.llm.api_route))
        lines.extend(_render_provider_section("cheaperinference", config.llm.cheaperinference))
        lines.extend(_render_provider_section("opencode_go", config.llm.opencode_go))
    pricing_lines = [
        "[llm.pricing]",
        f"usd_cny_rate = {config.llm.pricing.usd_cny_rate}",
        f"catalog_path = {_toml_string(config.llm.pricing.catalog_path)}",
        "",
    ]
    for price_override in config.llm.pricing.overrides:
        pricing_lines.extend(
            [
                "[[llm.pricing.overrides]]",
                f"provider = {_toml_string(price_override.provider)}",
                f"model = {_toml_string(price_override.model)}",
                f"input = {price_override.input}",
                f"output = {price_override.output}",
            ]
        )
        if price_override.cache_read is not None:
            pricing_lines.append(f"cache_read = {price_override.cache_read}")
        if price_override.cache_write is not None:
            pricing_lines.append(f"cache_write = {price_override.cache_write}")
        pricing_lines.extend(
            [
                f"currency = {_toml_string(price_override.currency)}",
                "",
            ]
        )
    lines.extend(pricing_lines)
    lines.extend(
        [
            "[llm.sponsored]",
            f"enabled = {_toml_bool(config.llm.sponsored.enabled)}",
            f"runtime_path = {_toml_string(config.llm.sponsored.runtime_path)}",
            f"relay_url = {_toml_string(config.llm.sponsored.relay_url)}",
            f"model = {_toml_string(config.llm.sponsored.model)}",
            f"embedding_mode = {_toml_string(config.llm.sponsored.embedding_mode)}",
            "fallback_to_other_free_model = "
            f"{_toml_bool(config.llm.sponsored.fallback_to_other_free_model)}",
            "fallback_to_user_provider = "
            f"{_toml_bool(config.llm.sponsored.fallback_to_user_provider)}",
            f"notify_on_fallback = {_toml_bool(config.llm.sponsored.notify_on_fallback)}",
            f"request_timeout_seconds = {config.llm.sponsored.request_timeout_seconds}",
            "",
            "[llm.embedding]",
            f"provider = {_toml_string(config.llm.embedding.provider)}",
            f"model = {_toml_string(config.llm.embedding.model)}",
            f"api_key = {_toml_string(config.llm.embedding.api_key)}",
            f"base_url = {_toml_string(config.llm.embedding.base_url)}",
            f"output_dimensionality = {max(0, int(config.llm.embedding.output_dimensionality))}",
            f"similarity_threshold = {config.llm.embedding.similarity_threshold}",
            f"fallback_enabled = {_toml_bool(config.llm.embedding.fallback_enabled)}",
            f"fallback_provider = {_toml_string(config.llm.embedding.fallback_provider)}",
            f"multimodal_enabled = {_toml_bool(config.llm.embedding.multimodal_enabled)}",
            f"cache_max_bytes = {max(0, int(config.llm.embedding.cache_max_bytes))}",
            f"cache_high_watermark = {config.llm.embedding.cache_high_watermark}",
            f"cache_low_watermark = {config.llm.embedding.cache_low_watermark}",
            "",
        ]
    )
    if config.llm.instance_routing:
        lines.append("# Per-module routes (inherit=true uses llm.default_chain)")
        for bucket in _LLM_MODULE_BUCKETS:
            route = getattr(config.llm, bucket)
            lines.extend(
                [
                    f"[llm.routes.{bucket}]",
                    f"inherit = {_toml_bool(route.inherit)}",
                    f"chain = {_toml_str_list([] if route.inherit else route.chain)}",
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "# Per-module LLM overrides (empty = use global default)",
                "[llm.soul]",
                f"provider = {_toml_string(config.llm.soul.provider)}",
                f"model = {_toml_string(config.llm.soul.model)}",
                "",
                "[llm.discovery]",
                f"provider = {_toml_string(config.llm.discovery.provider)}",
                f"model = {_toml_string(config.llm.discovery.model)}",
                "",
                "[llm.recommendation]",
                f"provider = {_toml_string(config.llm.recommendation.provider)}",
                f"model = {_toml_string(config.llm.recommendation.model)}",
                "",
                "[llm.evaluation]",
                f"provider = {_toml_string(config.llm.evaluation.provider)}",
                f"model = {_toml_string(config.llm.evaluation.model)}",
                "",
            ]
        )
    lines.extend(
        [
            "[bilibili]",
            f"auth_method = {_toml_string(config.bilibili.auth_method)}",
            f"cookie = {_toml_string(config.bilibili.cookie)}",
            f"proxy = {_toml_string(config.bilibili.proxy)}",
            "",
            "[bilibili.browser]",
            f"executable = {_toml_string(config.bilibili.browser_executable)}",
            f"headed = {_toml_bool(config.bilibili.browser_headed)}",
            "",
            "[network]",
            "# Overseas routing mode: system (default; inherit HTTP(S)_PROXY /",
            "# OS proxy), direct (ignore env proxy), custom (use proxy below).",
            "# Applies to LLM SDKs, YouTube, Bangumi,",
            "# the GitHub updater, Codex OAuth. B站/抖音/Ollama 等国内直连请求",
            "# 始终直连,不受此项影响。",
            "# 支持 http:// | https:// | socks5:// | socks5h://",
            f"mode = {_toml_string(config.network.mode)}",
            f"proxy = {_toml_string(config.network.proxy)}",
            "",
            "[sources.browser]",
            f"cdp_url = {_toml_string(config.sources.browser_cdp_url)}",
            f"headed = {_toml_bool(config.sources.browser_headed)}",
            "",
            "[sources.bilibili]",
            f"enabled = {_toml_bool(config.sources.bilibili.enabled)}",
            f"min_interval_minutes = {config.sources.bilibili.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.bilibili),
            "",
            "[sources.xiaohongshu]",
            f"enabled = {_toml_bool(config.sources.xiaohongshu.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.xiaohongshu.incremental_enabled)}",
            f"daily_search_budget = {config.sources.xiaohongshu.daily_search_budget}",
            f"daily_creator_budget = {config.sources.xiaohongshu.daily_creator_budget}",
            f"task_interval_seconds = {config.sources.xiaohongshu.task_interval_seconds}",
            f"min_interval_minutes = {config.sources.xiaohongshu.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.xiaohongshu),
            "",
            "[sources.douyin]",
            f"enabled = {_toml_bool(config.sources.douyin.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.douyin.incremental_enabled)}",
            f"mode = {_toml_string(config.sources.douyin.mode)}",
            f"cookie_env = {_toml_string(config.sources.douyin.cookie_env)}",
            f"daily_search_budget = {config.sources.douyin.daily_search_budget}",
            f"daily_hot_budget = {config.sources.douyin.daily_hot_budget}",
            f"daily_feed_budget = {config.sources.douyin.daily_feed_budget}",
            f"request_interval_seconds = {config.sources.douyin.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.douyin.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.douyin),
            "",
            "[sources.youtube]",
            f"enabled = {_toml_bool(config.sources.youtube.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.youtube.incremental_enabled)}",
            f"daily_search_budget = {config.sources.youtube.daily_search_budget}",
            f"daily_trending_budget = {config.sources.youtube.daily_trending_budget}",
            f"daily_channel_budget = {config.sources.youtube.daily_channel_budget}",
            f"request_interval_seconds = {config.sources.youtube.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.youtube.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.youtube),
            "",
            "[sources.tiktok]",
            f"enabled = {_toml_bool(config.sources.tiktok.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.tiktok.incremental_enabled)}",
            f"mode = {_toml_string(config.sources.tiktok.mode)}",
            f"cookie_env = {_toml_string(config.sources.tiktok.cookie_env)}",
            f"region = {_toml_string(config.sources.tiktok.region)}",
            f"tz_name = {_toml_string(config.sources.tiktok.tz_name)}",
            f"tags = {_toml_str_list(list(config.sources.tiktok.tags))}",
            f"creators = {_toml_str_list(list(config.sources.tiktok.creators))}",
            f"daily_feed_budget = {config.sources.tiktok.daily_feed_budget}",
            f"daily_search_budget = {config.sources.tiktok.daily_search_budget}",
            f"daily_tag_budget = {config.sources.tiktok.daily_tag_budget}",
            f"daily_user_budget = {config.sources.tiktok.daily_user_budget}",
            f"request_interval_seconds = {config.sources.tiktok.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.tiktok.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.tiktok),
            "",
            "[sources.twitter]",
            f"enabled = {_toml_bool(config.sources.twitter.enabled)}",
            f"mode = {_toml_string(config.sources.twitter.mode)}",
            f"cookie_env = {_toml_string(config.sources.twitter.cookie_env)}",
            f"daily_search_budget = {config.sources.twitter.daily_search_budget}",
            f"daily_feed_budget = {config.sources.twitter.daily_feed_budget}",
            f"daily_creator_budget = {config.sources.twitter.daily_creator_budget}",
            f"request_interval_seconds = {config.sources.twitter.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.twitter.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.twitter),
            "",
            "[sources.zhihu]",
            f"enabled = {_toml_bool(config.sources.zhihu.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.zhihu.incremental_enabled)}",
            f"source_modes = {_toml_str_list(list(config.sources.zhihu.source_modes))}",
            f"daily_search_budget = {config.sources.zhihu.daily_search_budget}",
            f"daily_hot_budget = {config.sources.zhihu.daily_hot_budget}",
            f"daily_feed_budget = {config.sources.zhihu.daily_feed_budget}",
            f"daily_creator_budget = {config.sources.zhihu.daily_creator_budget}",
            f"daily_related_budget = {config.sources.zhihu.daily_related_budget}",
            f"request_interval_seconds = {config.sources.zhihu.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.zhihu.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.zhihu),
            "",
            "[sources.reddit]",
            f"enabled = {_toml_bool(config.sources.reddit.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.reddit.incremental_enabled)}",
            f"backend = {_toml_string(config.sources.reddit.backend)}",
            f"source_modes = {_toml_str_list(list(config.sources.reddit.source_modes))}",
            f"daily_search_budget = {config.sources.reddit.daily_search_budget}",
            f"daily_hot_budget = {config.sources.reddit.daily_hot_budget}",
            f"daily_subreddit_budget = {config.sources.reddit.daily_subreddit_budget}",
            f"daily_related_budget = {config.sources.reddit.daily_related_budget}",
            f"request_interval_seconds = {config.sources.reddit.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.reddit.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.reddit),
            "",
            "[sources.bangumi]",
            f"enabled = {_toml_bool(config.sources.bangumi.enabled)}",
            f"username = {_toml_string(config.sources.bangumi.username)}",
            f"access_token = {_toml_string(config.sources.bangumi.access_token)}",
            f"subject_types = {_toml_str_list(list(config.sources.bangumi.subject_types))}",
            f"source_modes = {_toml_str_list(list(config.sources.bangumi.source_modes))}",
            f"daily_search_budget = {config.sources.bangumi.daily_search_budget}",
            f"daily_ranked_budget = {config.sources.bangumi.daily_ranked_budget}",
            f"daily_latest_budget = {config.sources.bangumi.daily_latest_budget}",
            f"request_interval_seconds = {config.sources.bangumi.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.bangumi.min_interval_minutes}",
            f"bootstrap_limit = {config.sources.bangumi.bootstrap_limit}",
            *_render_source_date_preference_lines(config.sources.bangumi),
            "",
            "[sources.github]",
            f"enabled = {_toml_bool(config.sources.github.enabled)}",
            f"username = {_toml_string(config.sources.github.username)}",
            f"access_token = {_toml_string(config.sources.github.access_token)}",
            f"token_env = {_toml_string(config.sources.github.token_env)}",
            f"source_modes = {_toml_str_list(list(config.sources.github.source_modes))}",
            f"daily_search_budget = {config.sources.github.daily_search_budget}",
            f"daily_ranked_budget = {config.sources.github.daily_ranked_budget}",
            f"daily_latest_budget = {config.sources.github.daily_latest_budget}",
            f"request_interval_seconds = {config.sources.github.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.github.min_interval_minutes}",
            f"bootstrap_limit = {config.sources.github.bootstrap_limit}",
            f"bootstrap_max_pages = {config.sources.github.bootstrap_max_pages}",
            *_render_source_date_preference_lines(config.sources.github),
            "",
            "[sources.linuxdo]",
            f"enabled = {_toml_bool(config.sources.linuxdo.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.linuxdo.incremental_enabled)}",
            f"source_modes = {_toml_str_list(list(config.sources.linuxdo.source_modes))}",
            f"daily_search_budget = {config.sources.linuxdo.daily_search_budget}",
            f"daily_hot_budget = {config.sources.linuxdo.daily_hot_budget}",
            f"daily_feed_budget = {config.sources.linuxdo.daily_feed_budget}",
            f"daily_creator_budget = {config.sources.linuxdo.daily_creator_budget}",
            f"daily_related_budget = {config.sources.linuxdo.daily_related_budget}",
            f"request_interval_seconds = {config.sources.linuxdo.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.linuxdo.min_interval_minutes}",
            f"bootstrap_limit = {config.sources.linuxdo.bootstrap_limit}",
            *_render_source_date_preference_lines(config.sources.linuxdo),
            "[sources.v2ex]",
            f"enabled = {_toml_bool(config.sources.v2ex.enabled)}",
            f"incremental_enabled = {_toml_bool(config.sources.v2ex.incremental_enabled)}",
            f"username = {_toml_string(config.sources.v2ex.username)}",
            f"access_token = {_toml_string(config.sources.v2ex.access_token)}",
            f"token_env = {_toml_string(config.sources.v2ex.token_env)}",
            f"source_modes = {_toml_str_list(list(config.sources.v2ex.source_modes))}",
            f"tab_modes = {_toml_str_list(list(config.sources.v2ex.tab_modes))}",
            f"node_allowlist = {_toml_str_list(list(config.sources.v2ex.node_allowlist))}",
            f"node_blocklist = {_toml_str_list(list(config.sources.v2ex.node_blocklist))}",
            f"node_downweight = {_toml_str_list(list(config.sources.v2ex.node_downweight))}",
            f"daily_search_budget = {config.sources.v2ex.daily_search_budget}",
            f"daily_node_budget = {config.sources.v2ex.daily_node_budget}",
            f"daily_tab_budget = {config.sources.v2ex.daily_tab_budget}",
            f"daily_hot_budget = {config.sources.v2ex.daily_hot_budget}",
            f"daily_latest_budget = {config.sources.v2ex.daily_latest_budget}",
            f"chat_use_network = {str(config.sources.v2ex.chat_use_network).lower()}",
            f"request_interval_seconds = {config.sources.v2ex.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.v2ex.min_interval_minutes}",
            f"detail_fetch_limit = {config.sources.v2ex.detail_fetch_limit}",
            f"reply_enrichment_limit = {config.sources.v2ex.reply_enrichment_limit}",
            f"max_topic_chars = {config.sources.v2ex.max_topic_chars}",
            f"max_reply_digest_chars = {config.sources.v2ex.max_reply_digest_chars}",
            f"max_profile_nodes = {config.sources.v2ex.max_profile_nodes}",
            f"bootstrap_topics_limit = {config.sources.v2ex.bootstrap_topics_limit}",
            f"bootstrap_replies_limit = {config.sources.v2ex.bootstrap_replies_limit}",
            f"bootstrap_favorites_limit = {config.sources.v2ex.bootstrap_favorites_limit}",
            f"bootstrap_max_pages_per_scope = {config.sources.v2ex.bootstrap_max_pages_per_scope}",
            *_render_source_date_preference_lines(config.sources.v2ex),
            "",
            "[sources.web]",
            f"enabled = {_toml_bool(config.sources.web.enabled)}",
            f"request_timeout_seconds = {config.sources.web.request_timeout_seconds}",
            f"max_response_bytes = {config.sources.web.max_response_bytes}",
            f"max_redirects = {config.sources.web.max_redirects}",
            f"lease_seconds = {config.sources.web.lease_seconds}",
            *_render_source_date_preference_lines(config.sources.web),
            "",
            "[sources.weibo]",
            f"enabled = {_toml_bool(config.sources.weibo.enabled)}",
            f"source_modes = {_toml_str_list(list(config.sources.weibo.source_modes))}",
            f"daily_search_budget = {config.sources.weibo.daily_search_budget}",
            f"daily_hot_budget = {config.sources.weibo.daily_hot_budget}",
            f"daily_creator_budget = {config.sources.weibo.daily_creator_budget}",
            f"request_interval_seconds = {config.sources.weibo.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.weibo.min_interval_minutes}",
            *_render_source_date_preference_lines(config.sources.weibo),
            "",
            "[sources.instagram]",
            f"enabled = {_toml_bool(config.sources.instagram.enabled)}",
            f"source_modes = {_toml_str_list(list(config.sources.instagram.source_modes))}",
            f"daily_topic_budget = {config.sources.instagram.daily_topic_budget}",
            f"daily_creator_budget = {config.sources.instagram.daily_creator_budget}",
            f"request_interval_seconds = {config.sources.instagram.request_interval_seconds}",
            f"min_interval_minutes = {config.sources.instagram.min_interval_minutes}",
            f"bootstrap_limit = {config.sources.instagram.bootstrap_limit}",
            *_render_source_date_preference_lines(config.sources.instagram),
            "",
            "[scheduler]",
            f"enabled = {_toml_bool(config.scheduler.enabled)}",
            f"llm_budget_max_calls = {config.scheduler.llm_budget_max_calls}",
            f"llm_budget_window_seconds = {config.scheduler.llm_budget_window_seconds}",
            f"daily_budget_cny = {config.scheduler.daily_budget_cny}",
            f"budget_on_exceed = {_toml_string(config.scheduler.budget_on_exceed)}",
            f"daily_budget_reserve_cny = {config.scheduler.daily_budget_reserve_cny}",
            f"peak_policy = {_toml_string(config.scheduler.peak_policy)}",
            f"peak_hours = {_toml_string(config.scheduler.peak_hours)}",
            f"peak_timezone_offset_minutes = {config.scheduler.peak_timezone_offset_minutes}",
            f"peak_refill_floor = {config.scheduler.peak_refill_floor}",
            "pause_on_extension_disconnect = "
            f"{_toml_bool(config.scheduler.pause_on_extension_disconnect)}",
            "extension_disconnect_grace_seconds = "
            f"{config.scheduler.extension_disconnect_grace_seconds}",
            f"discovery_cron = {_toml_string(config.scheduler.discovery_cron)}",
            f"pool_target_count = {config.scheduler.pool_target_count}",
            f"batch_platform_cap = {config.scheduler.batch_platform_cap}",
            f"copy_ready_target_count = {config.scheduler.copy_ready_target_count}",
            f"account_sync_interval_hours = {config.scheduler.account_sync_interval_hours}",
            "source_incremental_enabled = "
            f"{_toml_bool(config.scheduler.source_incremental_enabled)}",
            f"source_incremental_hours = {config.scheduler.source_incremental_hours}",
            *(
                [f"xhs_incremental_hours = {config.scheduler.xhs_incremental_hours}"]
                if config.scheduler.xhs_incremental_hours is not None
                else []
            ),
            *(
                [f"douyin_incremental_hours = {config.scheduler.douyin_incremental_hours}"]
                if config.scheduler.douyin_incremental_hours is not None
                else []
            ),
            *(
                [f"youtube_incremental_hours = {config.scheduler.youtube_incremental_hours}"]
                if config.scheduler.youtube_incremental_hours is not None
                else []
            ),
            *(
                [f"zhihu_incremental_hours = {config.scheduler.zhihu_incremental_hours}"]
                if config.scheduler.zhihu_incremental_hours is not None
                else []
            ),
            *(
                [f"reddit_incremental_hours = {config.scheduler.reddit_incremental_hours}"]
                if config.scheduler.reddit_incremental_hours is not None
                else []
            ),
            *(
                [f"linuxdo_incremental_hours = {config.scheduler.linuxdo_incremental_hours}"]
                if config.scheduler.linuxdo_incremental_hours is not None
                else []
            ),
            *(
                [f"v2ex_incremental_hours = {config.scheduler.v2ex_incremental_hours}"]
                if config.scheduler.v2ex_incremental_hours is not None
                else []
            ),
            *(
                [f"tiktok_incremental_hours = {config.scheduler.tiktok_incremental_hours}"]
                if config.scheduler.tiktok_incremental_hours is not None
                else []
            ),
            f"refresh_check_interval_seconds = {config.scheduler.refresh_check_interval_seconds}",
            f"eval_min_batch_size = {config.scheduler.eval_min_batch_size}",
            f"eval_max_wait_seconds = {config.scheduler.eval_max_wait_seconds:g}",
            f"signal_event_threshold = {config.scheduler.signal_event_threshold}",
            f"trending_refresh_minutes = {config.scheduler.trending_refresh_minutes}",
            f"explore_refresh_minutes = {config.scheduler.explore_refresh_minutes}",
            f"discovery_limit = {config.scheduler.discovery_limit}",
            f"delight_queue_limit = {config.scheduler.delight_queue_limit}",
            f"proactive_push_interval_seconds = {config.scheduler.proactive_push_interval_seconds}",
            "speculator_idle_interval_minutes = "
            f"{config.scheduler.speculator_idle_interval_minutes}",
            f"speculation_interval_minutes = {config.scheduler.speculation_interval_minutes}",
            f"speculation_ttl_days = {config.scheduler.speculation_ttl_days}",
            f"speculation_cooldown_days = {config.scheduler.speculation_cooldown_days}",
            "speculation_confirmation_threshold = "
            f"{config.scheduler.speculation_confirmation_threshold}",
            f"speculation_max_active = {config.scheduler.speculation_max_active}",
            "speculation_max_primary_interests = "
            f"{config.scheduler.speculation_max_primary_interests}",
            "speculation_max_secondary_interests = "
            f"{config.scheduler.speculation_max_secondary_interests}",
            "avoidance_speculation_interval_minutes = "
            f"{config.scheduler.avoidance_speculation_interval_minutes}",
            f"avoidance_speculation_ttl_days = {config.scheduler.avoidance_speculation_ttl_days}",
            "avoidance_speculation_cooldown_days = "
            f"{config.scheduler.avoidance_speculation_cooldown_days}",
            "avoidance_speculation_confirmation_threshold = "
            f"{config.scheduler.avoidance_speculation_confirmation_threshold}",
            "avoidance_speculation_max_active = "
            f"{config.scheduler.avoidance_speculation_max_active}",
            # User-tunable from the extension popup and the desktop settings
            # page; omitting it here made those inputs write-only (every save
            # silently reverted the value to the default 3). It doubles as the
            # unified interest line's priority-flush threshold.
            f"feedback_batch_threshold = {config.scheduler.feedback_batch_threshold}",
            f"unified_interest_line = {_toml_bool(config.scheduler.unified_interest_line)}",
            "profile_consolidation_enabled = "
            f"{_toml_bool(config.scheduler.profile_consolidation_enabled)}",
            "profile_consolidation_interval_hours = "
            f"{config.scheduler.profile_consolidation_interval_hours}",
            "profile_consolidation_like_target_upper = "
            f"{config.scheduler.profile_consolidation_like_target_upper}",
            "profile_consolidation_like_target_soft = "
            f"{config.scheduler.profile_consolidation_like_target_soft}",
            "profile_consolidation_archive_enabled = "
            f"{_toml_bool(config.scheduler.profile_consolidation_archive_enabled)}",
            f"auto_update_enabled = {_toml_bool(config.scheduler.auto_update_enabled)}",
            "auto_update_check_interval_hours = "
            f"{config.scheduler.auto_update_check_interval_hours}",
            "auto_update_allow_prerelease = "
            f"{_toml_bool(config.scheduler.auto_update_allow_prerelease)}",
            "auto_update_allowed_remotes = "
            f"{_toml_str_list(config.scheduler.auto_update_allowed_remotes)}",
            "",
            "[scheduler.pool_source_shares]",
            f"bilibili = {int(config.scheduler.pool_source_shares.get('bilibili', 5))}",
            f"xiaohongshu = {int(config.scheduler.pool_source_shares.get('xiaohongshu', 1))}",
            f"douyin = {int(config.scheduler.pool_source_shares.get('douyin', 1))}",
            f"youtube = {int(config.scheduler.pool_source_shares.get('youtube', 1))}",
            f"tiktok = {int(config.scheduler.pool_source_shares.get('tiktok', 1))}",
            f"twitter = {int(config.scheduler.pool_source_shares.get('twitter', 1))}",
            f"zhihu = {int(config.scheduler.pool_source_shares.get('zhihu', 1))}",
            f"reddit = {int(config.scheduler.pool_source_shares.get('reddit', 1))}",
            f"bangumi = {int(config.scheduler.pool_source_shares.get('bangumi', 1))}",
            f"github = {int(config.scheduler.pool_source_shares.get('github', 1))}",
            f"linuxdo = {int(config.scheduler.pool_source_shares.get('linuxdo', 1))}",
            f"v2ex = {int(config.scheduler.pool_source_shares.get('v2ex', 1))}",
            f"web = {int(config.scheduler.pool_source_shares.get('web', 1))}",
            f"weibo = {int(config.scheduler.pool_source_shares.get('weibo', 1))}",
            f"instagram = {int(config.scheduler.pool_source_shares.get('instagram', 1))}",
            "",
            "[discovery]",
            "unified_keyword_planner_enabled = "
            f"{_toml_bool(config.discovery.unified_keyword_planner_enabled)}",
            f"kw_cache_high = {config.discovery.kw_cache_high}",
            f"kw_cache_low = {config.discovery.kw_cache_low}",
            f"gen_batch = {config.discovery.gen_batch}",
            f"fetch_batch = {config.discovery.fetch_batch}",
            f"history_window_size = {config.discovery.history_window_size}",
            f"history_window_hours = {config.discovery.history_window_hours}",
            f"claim_lease_minutes = {config.discovery.claim_lease_minutes}",
            f"planner_poll_seconds = {config.discovery.planner_poll_seconds}",
            f"plan_ttl_hours = {config.discovery.plan_ttl_hours}",
            f"keyword_digest_grace_hours = {config.discovery.keyword_digest_grace_hours}",
            f"admission_min_score = {config.discovery.admission_min_score:g}",
            f"candidate_eval_concurrency = {config.discovery.candidate_eval_concurrency}",
            "inspiration_search_enabled = "
            f"{_toml_bool(config.discovery.inspiration_search_enabled)}",
            "inspiration_search_backends = "
            f"{_toml_str_list(list(config.discovery.inspiration_search_backends))}",
            f"exa_api_key = {_toml_string(config.discovery.exa_api_key)}",
            f"you_api_key = {_toml_string(config.discovery.you_api_key)}",
            f"serply_api_key = {_toml_string(config.discovery.serply_api_key)}",
            "inspiration_replace_merged_keywords = "
            f"{_toml_bool(config.discovery.inspiration_replace_merged_keywords)}",
            f"inspiration_breadth = {_toml_string(config.discovery.inspiration_breadth)}",
            f"eval_prefilter_mode = {_toml_string(config.discovery.eval_prefilter_mode)}",
            f"eval_scorer = {_toml_string(config.discovery.eval_scorer)}",
            "multimodal_evaluation_enabled = "
            f"{_toml_bool(config.discovery.multimodal_evaluation_enabled)}",
            f"visual_profile_enabled = {_toml_bool(config.discovery.visual_profile_enabled)}",
            f"keyframe_enabled = {_toml_bool(config.discovery.keyframe_enabled)}",
            f"keyframe_max_frames = {config.discovery.keyframe_max_frames}",
            f"keyframe_fetch_limit = {config.discovery.keyframe_fetch_limit}",
            f"danmaku_enabled = {_toml_bool(config.discovery.danmaku_enabled)}",
            f"danmaku_fetch_limit = {config.discovery.danmaku_fetch_limit}",
            f"danmaku_max_chars = {config.discovery.danmaku_max_chars}",
            f"multimodal_batch_size = {config.discovery.multimodal_batch_size}",
            f"multimodal_image_max_px = {config.discovery.multimodal_image_max_px}",
            f"multimodal_image_quality = {config.discovery.multimodal_image_quality}",
            "multimodal_image_timeout_seconds = "
            f"{config.discovery.multimodal_image_timeout_seconds}",
            "",
            *_autostart_lines(
                config,
                on_disk_autostart,
                autostart_authoritative=autostart_authoritative,
            ),
            "",
            "[saved_sync]",
            f"auto_sync_enabled = {_toml_bool(config.saved_sync.auto_sync_enabled)}",
            "",
            "[storage]",
            f"db_path = {_toml_string(config.storage.db_path)}",
            "",
            "[logging]",
            f"level = {_toml_string(config.logging.level)}",
            f"file_level = {_toml_string(config.logging.file_level)}",
            f"directory = {_toml_string(config.logging.directory)}",
            f"filename = {_toml_string(config.logging.filename)}",
            f"max_file_size_mb = {config.logging.max_file_size_mb}",
            f"backup_count = {config.logging.backup_count}",
            f"aggregate_budget_mb = {config.logging.aggregate_budget_mb}",
            f"unmanaged_truncate_mb = {config.logging.unmanaged_truncate_mb}",
            f"unmanaged_max_age_days = {config.logging.unmanaged_max_age_days}",
            "",
            "[soul]",
            "# Provider-agnostic cognition prompt views. Each task rolls out",
            "# independently; legacy is the byte-compatible rollback path.",
            f"preference_prompt_view = {_toml_string(config.soul.preference_prompt_view)}",
            f"awareness_prompt_view = {_toml_string(config.soul.awareness_prompt_view)}",
            f"insight_prompt_view = {_toml_string(config.soul.insight_prompt_view)}",
            "# Deep-write consistency gate (spec Phase 3). shadow = async",
            "# side-channel judging without blocking writes (default);",
            "# enforce = synchronous gate (savable only after >=14 days of",
            "# shadow data, unless force flag set); off = full bypass.",
            f"posture_gate_mode = {_toml_string(config.soul.posture_gate_mode)}",
            "# Escape hatch: allow saving enforce without the 14-day shadow",
            "# observation gate. Risky — enables gating before it is calibrated.",
            f"posture_gate_force_enforce = {_toml_bool(config.soul.posture_gate_force_enforce)}",
            "# Topic-lifecycle serialization (spec Phase 4). off (default) keeps",
            "# the LLM-facing profile byte-identical; on excludes archived topics.",
            f"topic_lifecycle_serialization = "
            f"{_toml_string(config.soul.topic_lifecycle_serialization)}",
            "# Cognition-cycle prompt/output budgets (issue #169). Lower these",
            "# for small-context local models (qwen3.8-27B etc.); defaults are",
            "# sized for 256k-class providers.",
            f"awareness_event_batch_size = {max(0, int(config.soul.awareness_event_batch_size))}",
            f"insight_note_batch_size = {max(0, int(config.soul.insight_note_batch_size))}",
            f"cognition_max_tokens = {max(0, int(config.soul.cognition_max_tokens))}",
            "# Free-text reply-style instruction (issue #255). Empty (default)",
            "# leaves every prompt byte-identical; non-empty appends one tone-",
            "# block line to dialogue / recommendation-copy / profile prompts.",
            f"reply_style = {_toml_string(config.soul.reply_style)}",
            "# Free-text full replacement for the dialogue prompt's tone",
            "# block. Empty (default) leaves the dialogue prompt byte-",
            "# identical; non-empty swaps the whole tone block in the",
            "# Socratic-dialogue prompt only (multi-line is allowed).",
            f"dialogue_tone_prompt = {_toml_multiline_string(config.soul.dialogue_tone_prompt)}",
            "",
            "[soul.preference]",
            "# v0.3.x event-satisfaction signal. When true, preference",
            "# analysis ignores passive negative events such as quick_exit.",
            "# Explicit dislike feedback is retained as disliked_topics",
            "# evidence instead of being learned as a positive interest.",
            "satisfaction_filter_enabled = "
            f"{_toml_bool(config.soul.preference.satisfaction_filter_enabled)}",
            "",
            "[agent]",
            "# 「聊一聊」 agent loop switch (M2). When false, the streaming",
            "# agent endpoint POST /api/chat/agent/stream is disabled; the",
            "# legacy single-hop chat endpoints stay available.",
            f"loop_enabled = {_toml_bool(config.agent.loop_enabled)}",
            "# 「聊一聊」 agent loop budgets (M1). loop_max_steps caps the",
            "# think -> tool -> observe hops per user turn; when exhausted",
            "# the model is asked to wrap up and report progress.",
            f"loop_max_steps = {max(1, int(config.agent.loop_max_steps))}",
            "# Per-tool-result character budget fed back into the prompt;",
            "# longer results are truncated with a marker.",
            f"tool_result_max_chars = {max(200, int(config.agent.tool_result_max_chars))}",
            "# 「聊一聊」 multi-session auto-titling (M5). When true, a new",
            "# session's first message gets an LLM-generated short title",
            "# (falling back to a truncated message prefix); when false the",
            "# truncated prefix is used directly without an LLM call.",
            f"session_title_enabled = {_toml_bool(config.agent.session_title_enabled)}",
            "# 「聊一聊」 background task budget (M6). One durable background",
            "# task run gets a smaller hop budget than interactive turns",
            "# since it runs unattended with read-only tools.",
            f"task_max_steps = {max(1, int(config.agent.task_max_steps))}",
            "",
        ]
    )
    return "\n".join(lines)


def _render_llm_instance_section(
    instance_id: str,
    instance: LLMInstanceConfig,
) -> list[str]:
    """Render one v2 provider instance with a quoted dynamic table key."""
    return [
        f"[llm.instances.{_toml_string(instance_id)}]",
        f"name = {_toml_string(instance.name)}",
        f"provider_type = {_toml_string(instance.provider_type)}",
        f"enabled = {_toml_bool(instance.enabled)}",
        f"api_key = {_toml_string(instance.api_key)}",
        f"model = {_toml_string(instance.model)}",
        f"base_url = {_toml_string(instance.base_url)}",
        f"auth_mode = {_toml_string(instance.auth_mode)}",
        f"api_flavor = {_toml_string(instance.api_flavor)}",
        f"http_referer = {_toml_string(instance.http_referer)}",
        f"x_title = {_toml_string(instance.x_title)}",
        f"reasoning_effort = {_toml_string(instance.reasoning_effort)}",
        f"num_ctx = {max(0, int(instance.num_ctx))}",
        "",
    ]


def _render_provider_section(name: str, provider: LLMProviderConfig) -> list[str]:
    """Render one provider subsection."""
    lines = [f"[llm.{name}]"]
    lines.append(f"api_key = {_toml_string(provider.api_key)}")
    lines.append(f"model = {_toml_string(provider.model)}")
    if name in {
        "openai",
        "claude",
        "gemini",
        "deepseek",
        "ollama",
        "openrouter",
        "orcarouter",
        "openai_compatible",
        "requesty",
        "api_route",
        "cheaperinference",
        "opencode_go",
    }:
        lines.append(f"base_url = {_toml_string(provider.base_url)}")
    if name == "openai":
        lines.append(f"auth_mode = {_toml_string(provider.auth_mode)}")
    if name in {"openai", "openai_compatible"}:
        lines.append(f"api_flavor = {_toml_string(provider.api_flavor)}")
    if name in {"openai", "claude", "gemini", "deepseek", "openrouter", "orcarouter"}:
        lines.append(f"reasoning_effort = {_toml_string(provider.reasoning_effort)}")
    if name == "openrouter":
        lines.append(f"http_referer = {_toml_string(provider.http_referer)}")
        lines.append(f"x_title = {_toml_string(provider.x_title)}")
    if name == "ollama":
        lines.append(f"num_ctx = {max(0, int(provider.num_ctx))}")
    lines.append("")
    return lines


_TOML_ESCAPE_MAP: dict[int, str] = {
    ord("\\"): "\\\\",
    ord('"'): '\\"',
    0x08: "\\b",
    0x09: "\\t",
    0x0A: "\\n",
    0x0C: "\\f",
    0x0D: "\\r",
    **{
        code: f"\\u{code:04X}"
        for code in (*range(0x00, 0x20), 0x7F)
        if code not in (0x08, 0x09, 0x0A, 0x0C, 0x0D)
    },
}


def _toml_string(value: str) -> str:
    """Render a TOML basic string literal with full control-character escaping."""
    return '"' + value.translate(_TOML_ESCAPE_MAP) + '"'


def _toml_multiline_string(value: str) -> str:
    """Render a TOML basic string that survives embedded newlines and control chars.

    Escapes ``\\b``/``\\t``/``\\n``/``\\f``/``\\r`` and all TOML 1.0 prohibited
    control characters (U+0000–U+001F, U+007F) so multi-line values stay on one
    physical line and round-trip byte-identically through ``tomllib``.
    """
    return _toml_string(value)


def _toml_bool(value: bool) -> str:
    """Render a TOML boolean literal."""
    return "true" if value else "false"


def _toml_str_list(values: list[str]) -> str:
    """Render a TOML array of strings."""
    return "[" + ", ".join(_toml_string(item) for item in values) + "]"


def validate_runtime_config(config: Config) -> None:
    """Raise ConfigError when runtime-critical config is invalid."""
    issues = _collect_config_issues(config)
    if issues:
        issue = issues[0]
        raise ConfigError(f"{issue.field}: {issue.message}")
