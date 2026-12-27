"""YouTube discovery strategies.

Three strategies backed by the ``YtScraperClient`` (scrapetube + yt-dlp):

YoutubeSearchStrategy
    LLM generates keywords from the soul profile → keyword search via
    scrapetube → LLM evaluates candidates.

YoutubeTrendingStrategy
    Fetches the YouTube trending feed (yt-dlp flat-extract) for the
    configured region → LLM evaluates against soul profile.

YoutubeChannelStrategy
    Reads subscribed YouTube channels from the user's stored follow events
    → fetches recent uploads via scrapetube → LLM evaluates.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from openbiliclaw.discovery.engine import (
    DiscoveredContent,
    DiscoveryConcurrencyController,
    DiscoveryStrategy,
    SupportsStructuredTask,
    discovery_raw_candidate_mode_enabled,
    trim_candidates_for_llm,
)
from openbiliclaw.llm.task_options import without_core_memory_kwargs
from openbiliclaw.soul.profile_views import (
    build_query_generation_profile_summary,
    eligible_content_interests,
    has_query_generation_context,
)
from openbiliclaw.youtube.client import YtScraperClient, normalize_yt_video

if TYPE_CHECKING:
    from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
    from openbiliclaw.soul.profile import SoulProfile
    from openbiliclaw.storage.database import Database

logger = logging.getLogger(__name__)

_QUERIES_SYSTEM_PROMPT = """\
你要为 YouTube 内容发现生成一组适合 YouTube 搜索的关键词。

规则：
1. 输出必须是严格 JSON，不要附带解释。
2. query 是 2-4 个词的短语，适合直接在 YouTube 搜索框输入。
3. 可以中文或英文，根据话题选最常见的搜索语言。
4. 数量 5 到 8 个，覆盖用户画像中不同兴趣领域。
5. 避免与已有很多内容的领域过度集中。

输出格式：
{"queries": ["机器学习 入门", "history documentary", "摄影 vlog", ...]}
"""


def _extract_llm_json_payload(raw: object) -> object:
    """Return a JSON-like payload from either raw provider JSON or LLMResponse."""
    content = getattr(raw, "content", None)
    if isinstance(content, str):
        raw = content
    if isinstance(raw, str):
        return json.loads(raw)
    return raw


async def _enrich_missing_published_at(
    client: object,
    raw_items: list[dict[str, Any]],
    *,
    date_preference: object | None,
    context: str,
) -> None:
    """Fill exact dates from channel Atom feeds when a date preference is active.

    Only runs for a non-``all`` source preference, so the default discovery
    path pays no extra RSS request.  Enrichment is best-effort: the feed covers
    a channel's latest ~15 uploads, and unmatched items keep their relative
    label instead of receiving a fabricated timestamp.
    """

    if not raw_items or date_preference is None:
        return
    from openbiliclaw.recommendation.publication_preference import PRESET_ALL

    if getattr(date_preference, "preset", PRESET_ALL) == PRESET_ALL:
        return
    enrich = getattr(client, "enrich_missing_published_at", None)
    if not callable(enrich):
        return
    try:
        enriched = int(await enrich(raw_items) or 0)
    except Exception as exc:
        logger.warning("%s: published_at RSS enrichment failed: %s", context, exc)
        return
    if enriched > 0:
        logger.info(
            "%s: enriched %d/%d raw candidate(s) with exact published_at from channel RSS",
            context,
            enriched,
            len(raw_items),
        )


# ---------------------------------------------------------------------------
# YoutubeSearchStrategy
# ---------------------------------------------------------------------------


@dataclass
class YoutubeSearchStrategy(DiscoveryStrategy):
    """Discover YouTube content by LLM-generated keyword search."""

    client: YtScraperClient
    llm_service: SupportsStructuredTask
    concurrency: DiscoveryConcurrencyController | None = None
    database: Database | None = None
    queries_per_run: int = 6
    results_per_query: int = 15
    score_threshold: float = 0.60
    date_preference: PublicationDatePreference | None = None
    llm_evaluation: bool = True
    last_intermediates: dict[str, object] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return "yt_search"

    @property
    def source_platform(self) -> str:
        return "youtube"

    async def discover(
        self,
        profile: SoulProfile,
        limit: int = 20,
        *,
        queries: list[str] | None = None,
        keyword_ids: dict[str, int] | None = None,
    ) -> list[DiscoveredContent]:
        if queries is None:
            resolved_queries = await self._generate_queries(profile)
        else:
            resolved_queries = self._dedupe_queries(queries)
        queries = resolved_queries
        self.last_intermediates = {"queries": list(queries)}
        if not queries:
            return []

        raw_batches = await asyncio.gather(
            *[self.client.search_videos(q, limit=self.results_per_query) for q in queries],
            return_exceptions=True,
        )
        await _enrich_missing_published_at(
            self.client,
            [
                raw
                for batch in raw_batches
                if not isinstance(batch, BaseException)
                for raw in batch
                if isinstance(raw, dict)
            ],
            date_preference=self.date_preference,
            context=self.name,
        )

        seen: set[str] = set()
        candidates: list[DiscoveredContent] = []
        # ``raw_batches[i]`` corresponds to ``queries[i]`` (gather preserves
        # order) → the producing query (and its P1.8 keyword id) is recoverable.
        for query, batch in zip(queries, raw_batches, strict=True):
            if isinstance(batch, BaseException):
                logger.warning("yt_search batch failed: %s", batch)
                continue
            keyword_id = keyword_ids.get(query) if keyword_ids else None
            for raw in batch:
                content = normalize_yt_video(raw, source_strategy=self.name)
                if content is None or content.content_id in seen:
                    continue
                content.source_keyword_id = keyword_id
                seen.add(content.content_id)
                candidates.append(content)

        logger.info("yt_search: %d queries → %d candidates", len(queries), len(candidates))
        if not candidates:
            return []

        if not self.llm_evaluation or discovery_raw_candidate_mode_enabled():
            return candidates[:limit]

        return await self._evaluate(candidates, profile, limit)

    @staticmethod
    def _dedupe_queries(queries: list[str]) -> list[str]:
        """Strip + dedupe caller-injected queries (unified planner injection)."""
        deduped: list[str] = []
        seen: set[str] = set()
        for item in queries:
            query = str(item).strip()
            if not query or query in seen:
                continue
            seen.add(query)
            deduped.append(query)
        return deduped

    async def _generate_queries(self, profile: SoulProfile) -> list[str]:
        if self.queries_per_run <= 0:
            return []
        profile_summary = build_query_generation_profile_summary(profile)
        if not has_query_generation_context(profile_summary):
            return []
        user_input = json.dumps(
            {"profile": profile_summary, "max_queries": self.queries_per_run},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        try:
            complete_structured = self.llm_service.complete_structured_task
            raw = await complete_structured(
                system_instruction=_QUERIES_SYSTEM_PROMPT,
                user_input=user_input,
                temperature=0.8,
                max_tokens=512,
                caller="yt_search.generate_queries",
                **without_core_memory_kwargs(complete_structured),
            )
            parsed = _extract_llm_json_payload(raw)
            if isinstance(parsed, dict):
                queries = parsed.get("queries") or []
                return [str(q).strip() for q in queries if str(q).strip()][: self.queries_per_run]
        except Exception as exc:
            logger.warning("yt_search: query generation failed, falling back to interests: %s", exc)

        # Fallback: use interest names directly
        fallback = [interest.name for interest in eligible_content_interests(profile)]
        return self._dedupe_queries(fallback)[: self.queries_per_run]

    async def _evaluate(
        self, candidates: list[DiscoveredContent], profile: SoulProfile, limit: int
    ) -> list[DiscoveredContent]:
        evaluator = self.content_evaluator()
        candidates = self.filter_candidates_for_eval(candidates)
        trimmed = trim_candidates_for_llm(candidates, limit=limit, source_context=self.name)
        scores = await evaluator.evaluate_content_batch(trimmed, profile)
        results: list[DiscoveredContent] = []
        for content, score in zip(trimmed, scores, strict=True):
            if score < self.score_threshold:
                continue
            results.append(content)
            if len(results) >= limit:
                break
        return results


# ---------------------------------------------------------------------------
# YoutubeTrendingStrategy
# ---------------------------------------------------------------------------


@dataclass
class YoutubeTrendingStrategy(DiscoveryStrategy):
    """Discover YouTube content from the trending feed."""

    client: YtScraperClient
    llm_service: SupportsStructuredTask
    concurrency: DiscoveryConcurrencyController | None = None
    database: Database | None = None
    fetch_limit: int = 50
    score_threshold: float = 0.60
    date_preference: PublicationDatePreference | None = None
    llm_evaluation: bool = True
    last_intermediates: dict[str, object] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return "yt_trending"

    @property
    def source_platform(self) -> str:
        return "youtube"

    async def discover(self, profile: SoulProfile, limit: int = 20) -> list[DiscoveredContent]:
        raw = await self.client.get_trending(limit=self.fetch_limit)
        await _enrich_missing_published_at(
            self.client,
            [item for item in raw if isinstance(item, dict)],
            date_preference=self.date_preference,
            context=self.name,
        )
        self.last_intermediates = {"fetched": len(raw)}

        seen: set[str] = set()
        candidates: list[DiscoveredContent] = []
        for item in raw:
            content = normalize_yt_video(item, source_strategy=self.name)
            if content is None or content.content_id in seen:
                continue
            seen.add(content.content_id)
            candidates.append(content)

        logger.info("yt_trending: %d trending → %d candidates", len(raw), len(candidates))
        if not candidates:
            return []

        if not self.llm_evaluation or discovery_raw_candidate_mode_enabled():
            return candidates[:limit]

        evaluator = self.content_evaluator()
        candidates = self.filter_candidates_for_eval(candidates)
        trimmed = trim_candidates_for_llm(candidates, limit=limit, source_context=self.name)
        scores = await evaluator.evaluate_content_batch(trimmed, profile)
        results: list[DiscoveredContent] = []
        for content, score in zip(trimmed, scores, strict=True):
            if score < self.score_threshold:
                continue
            results.append(content)
            if len(results) >= limit:
                break
        return results


# ---------------------------------------------------------------------------
# YoutubeChannelStrategy
# ---------------------------------------------------------------------------


class SupportsYtFollowQuery(Protocol):
    def query_events(
        self,
        *,
        event_types: list[str] | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]: ...


@dataclass
class YoutubeChannelStrategy(DiscoveryStrategy):
    """Discover recent uploads from YouTube channels the user subscribes to.

    Channel IDs are read at discover() time from stored follow events
    (event_type='follow', source_platform='youtube') so the list stays
    fresh without requiring a restart.
    """

    client: YtScraperClient
    llm_service: SupportsStructuredTask
    memory: SupportsYtFollowQuery
    concurrency: DiscoveryConcurrencyController | None = None
    database: Database | None = None
    max_channels: int = 10
    videos_per_channel: int = 5
    score_threshold: float = 0.60
    date_preference: PublicationDatePreference | None = None
    llm_evaluation: bool = True
    last_intermediates: dict[str, object] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return "yt_channel"

    @property
    def source_platform(self) -> str:
        return "youtube"

    async def discover(self, profile: SoulProfile, limit: int = 20) -> list[DiscoveredContent]:
        channel_ids = self._subscribed_channel_ids()
        self.last_intermediates = {"channel_ids": channel_ids}
        if not channel_ids:
            logger.debug("yt_channel: no subscribed channels in DB")
            return []

        batches = await asyncio.gather(
            *[
                self.client.get_channel_videos(ch, limit=self.videos_per_channel)
                for ch in channel_ids
            ],
            return_exceptions=True,
        )
        flat_batch_items: list[dict[str, Any]] = []
        for channel_id, batch in zip(channel_ids, batches, strict=True):
            if isinstance(batch, BaseException):
                continue
            for raw in batch:
                if isinstance(raw, dict):
                    # The batch already belongs to a known channel; expose it so
                    # RSS enrichment does not depend on renderer byline shape.
                    raw.setdefault("channel_id", channel_id)
                    flat_batch_items.append(raw)
        await _enrich_missing_published_at(
            self.client,
            flat_batch_items,
            date_preference=self.date_preference,
            context=self.name,
        )

        seen: set[str] = set()
        candidates: list[DiscoveredContent] = []
        for batch in batches:
            if isinstance(batch, BaseException):
                logger.warning("yt_channel batch failed: %s", batch)
                continue
            for raw in batch:
                content = normalize_yt_video(raw, source_strategy=self.name)
                if content is None or content.content_id in seen:
                    continue
                seen.add(content.content_id)
                candidates.append(content)

        logger.info("yt_channel: %d channels → %d candidates", len(channel_ids), len(candidates))
        if not candidates:
            return []

        if not self.llm_evaluation or discovery_raw_candidate_mode_enabled():
            return candidates[:limit]

        evaluator = self.content_evaluator()
        candidates = self.filter_candidates_for_eval(candidates)
        trimmed = trim_candidates_for_llm(candidates, limit=limit, source_context=self.name)
        scores = await evaluator.evaluate_content_batch(trimmed, profile)
        results: list[DiscoveredContent] = []
        for content, score in zip(trimmed, scores, strict=True):
            if score < self.score_threshold:
                continue
            results.append(content)
            if len(results) >= limit:
                break
        return results

    def _subscribed_channel_ids(self) -> list[str]:
        """Read YouTube channel references from stored follow events."""
        import json as _json

        channel_refs: list[str] = []
        seen: set[str] = set()
        try:
            events = self.memory.query_events(event_types=["follow"], limit=500)
        except Exception:
            return []

        for ev in events:
            # metadata is a JSON string in DB rows; may already be a dict
            meta = ev.get("metadata") or {}
            if isinstance(meta, str):
                try:
                    meta = _json.loads(meta)
                except Exception:
                    meta = {}
            if not isinstance(meta, dict):
                continue
            if str(meta.get("source_platform", "")) != "youtube":
                continue
            channel_ref = (
                str(meta.get("channel_id", "")).strip()
                or str(meta.get("channel_url", "")).strip()
                or str(ev.get("url", "")).strip()
            )
            if channel_ref and channel_ref not in seen:
                seen.add(channel_ref)
                channel_refs.append(channel_ref)
                if len(channel_refs) >= self.max_channels:
                    break

        return channel_refs
