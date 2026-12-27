"""Related-chain content discovery strategy."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from openbiliclaw.discovery.engine import (
    ContentDiscoveryEngine,
    DiscoveredContent,
    DiscoveryConcurrencyController,
    DiscoveryStrategy,
    SupportsStructuredTask,
    discovery_raw_candidate_mode_enabled,
    llm_eval_candidate_limit,
)
from openbiliclaw.discovery.strategies._utils import (
    SupportsMemoryManager,
    SupportsRelatedClient,
    SupportsSeedStrategy,
    _gather_bounded,
    clean_text,
    parse_duration,
    search_cooldown_remaining,
    to_int,
)
from openbiliclaw.published_time import normalize_published_time
from openbiliclaw.soul.event_provenance import (
    event_source_platform,
    is_snapshot_event,
    recent_init_evidence_time,
)
from openbiliclaw.soul.profile_views import eligible_content_interests

if TYPE_CHECKING:
    from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
    from openbiliclaw.soul.profile import SoulProfile
    from openbiliclaw.storage.database import Database

logger = logging.getLogger(__name__)


@dataclass
class RelatedChainStrategy(DiscoveryStrategy):
    """Discover content by following related recommendation chains."""

    bilibili_client: SupportsRelatedClient
    llm_service: SupportsStructuredTask
    memory_manager: SupportsMemoryManager
    search_strategy: SupportsSeedStrategy | None = None
    trending_strategy: SupportsSeedStrategy | None = None
    concurrency: DiscoveryConcurrencyController | None = None
    database: Database | None = None
    score_threshold: float = 0.60
    date_preference: PublicationDatePreference | None = None
    llm_evaluation: bool = True
    max_seeds: int = 5
    related_per_seed: int = 8
    max_depth: int = 2
    # Cap candidates passed to the LLM evaluator per depth round.
    # Without this, depth-2 fanout (up to ``max_seeds * related_per_seed`` ×
    # next-layer-size) can send hundreds of items to ``evaluate_content_batch``
    # — an order of magnitude more than other strategies produce — which
    # dominates discover wall time. 40 keeps a round's eval work roughly
    # balanced with search/trending/explore while still letting depth-2
    # exploration happen.
    max_eval_candidates_per_round: int = 40
    last_intermediates: dict[str, object] = field(default_factory=dict)
    _special_seed_cursor: int = field(default=0, init=False)
    _special_seed_owner: str = field(default="", init=False)

    @property
    def name(self) -> str:
        return "related_chain"

    def create_backfill_strategy(self) -> DiscoveryStrategy | None:
        if self.score_threshold <= 0.60:
            return None
        return replace(
            self,
            score_threshold=max(0.60, round(self.score_threshold - 0.07, 2)),
            related_per_seed=max(self.related_per_seed, 10),
            last_intermediates={},
        )

    async def discover(self, profile: SoulProfile, limit: int = 20) -> list[DiscoveredContent]:
        """Start from known good content and explore related chains.

        Args:
            profile: User soul profile.
            limit: Maximum results.

        Returns:
            Discovered content list.
        """
        evaluator = self.content_evaluator()
        seed_descriptors = await self._select_seed_descriptors(profile)
        self.last_intermediates = {
            "seeds": [(bvid, topic) for bvid, topic in seed_descriptors],
        }
        if not seed_descriptors:
            return []

        results: list[DiscoveredContent] = []
        seen_bvids = {seed_bvid for seed_bvid, _ in seed_descriptors}
        visited_source_bvids: set[str] = set()

        # Layer-parallel BFS: process each depth level concurrently
        current_layer: list[tuple[str, int, int, str]] = [
            (seed_bvid, 1, seed_index, topic_key)
            for seed_index, (seed_bvid, topic_key) in enumerate(seed_descriptors)
        ]

        runner = self.concurrency.run_bilibili if self.concurrency is not None else None

        for _depth_round in range(self.max_depth):
            if not current_layer or len(results) >= limit:
                break

            # Dedupe and filter visited within layer
            layer_items: list[tuple[str, int, int, str]] = []
            for item in current_layer:
                if item[0] not in visited_source_bvids:
                    visited_source_bvids.add(item[0])
                    layer_items.append(item)

            if not layer_items:
                break

            # Fetch related videos for entire layer concurrently
            related_outcomes = await _gather_bounded(
                [self.bilibili_client.get_related_videos(bvid) for bvid, _, _, _ in layer_items],
                runner=runner,
            )

            # Collect candidates from all results
            batch_candidates: list[tuple[DiscoveredContent, int, int, str]] = []
            # v0.3.50+: per-UP cap inside one depth round. Without this
            # cap, related_chain following a "popular UP" seed could
            # dump 13+ items of the same UP into a single batch (real
            # case: 张雪机车×13 — observed 2026-05-05). We track count
            # per up_name across ALL seeds in this round, not per seed,
            # because the same UP shows up via multiple seeds when the
            # user genuinely follows them.
            from openbiliclaw.discovery.engine import _RELATED_CHAIN_PER_UP_CAP

            up_counts: dict[str, int] = {}
            up_skipped: dict[str, int] = {}
            for (seed_bvid, depth, seed_index, seed_topic_key), outcome in zip(
                layer_items,
                related_outcomes,
                strict=True,
            ):
                if isinstance(outcome, BaseException):
                    logger.error(
                        "Related videos request failed: %s",
                        seed_bvid,
                        exc_info=outcome,
                        extra={
                            "strategy": "related_chain",
                            "seed_bvid": seed_bvid,
                            "depth": depth,
                            "error_type": type(outcome).__name__,
                        },
                    )
                    continue
                if not isinstance(outcome, list):
                    continue
                for item in outcome[: self.related_per_seed]:
                    content = self._map_related_item(item, seed_topic_key=seed_topic_key)
                    if content is None or content.bvid in seen_bvids:
                        continue
                    up_name_norm = (content.up_name or "").strip().lower()
                    if (
                        _RELATED_CHAIN_PER_UP_CAP > 0
                        and up_name_norm
                        and up_counts.get(up_name_norm, 0) >= _RELATED_CHAIN_PER_UP_CAP
                    ):
                        up_skipped[up_name_norm] = up_skipped.get(up_name_norm, 0) + 1
                        continue
                    seen_bvids.add(content.bvid)
                    if up_name_norm:
                        up_counts[up_name_norm] = up_counts.get(up_name_norm, 0) + 1
                    batch_candidates.append((content, depth, seed_index, seed_topic_key))
            if up_skipped:
                logger.info(
                    "related_chain per-UP cap: skipped %d item(s) (cap=%d/UP per round; %s)",
                    sum(up_skipped.values()),
                    _RELATED_CHAIN_PER_UP_CAP,
                    ", ".join(f"{k}×{v}" for k, v in up_skipped.items()),
                )

            # Cap per-round candidate count so depth-2 fanout doesn't
            # dump hundreds of items into evaluate_content_batch. We
            # prioritise retaining one slot per distinct seed_index so
            # each seed lineage still contributes before the cap kicks
            # in.
            eval_candidate_limit = min(
                self.max_eval_candidates_per_round,
                llm_eval_candidate_limit(limit),
            )
            if eval_candidate_limit > 0 and len(batch_candidates) > eval_candidate_limit:
                original_count = len(batch_candidates)
                by_seed: dict[int, list[tuple[DiscoveredContent, int, int, str]]] = {}
                for entry in batch_candidates:
                    by_seed.setdefault(entry[2], []).append(entry)
                trimmed: list[tuple[DiscoveredContent, int, int, str]] = []
                index = 0
                while len(trimmed) < eval_candidate_limit:
                    appended = False
                    for seed_index in sorted(by_seed):
                        bucket = by_seed[seed_index]
                        if index < len(bucket):
                            trimmed.append(bucket[index])
                            appended = True
                            if len(trimmed) >= eval_candidate_limit:
                                break
                    if not appended:
                        break
                    index += 1
                logger.info(
                    "related_chain: trimming depth-round candidates from %d to %d",
                    original_count,
                    len(trimmed),
                )
                batch_candidates = trimmed

            # Evaluate all candidates in batched LLM calls
            date_eligible_bvids = {
                item.bvid
                for item in self.filter_candidates_for_eval([c for c, _, _, _ in batch_candidates])
            }
            batch_candidates = [
                entry for entry in batch_candidates if entry[0].bvid in date_eligible_bvids
            ]
            contents = [c for c, _, _, _ in batch_candidates]
            if not self.llm_evaluation or discovery_raw_candidate_mode_enabled():
                results.extend(contents)
                if len(results) >= limit:
                    break
                current_layer = [
                    (content.bvid, depth + 1, seed_index, seed_topic_key)
                    for content, depth, seed_index, seed_topic_key in batch_candidates
                    if depth < self.max_depth
                ]
                continue
            scores = await evaluator.evaluate_content_batch(contents, profile)

            next_layer: list[tuple[str, int, int, str]] = []
            for (content, depth, seed_index, seed_topic_key), score in zip(
                batch_candidates,
                scores,
                strict=True,
            ):
                content.relevance_score = min(1.0, round(score, 4))
                if content.relevance_score < self.score_threshold:
                    continue
                results.append(content)
                if depth < self.max_depth:
                    next_layer.append((content.bvid, depth + 1, seed_index, seed_topic_key))
                if len(results) >= limit:
                    break

            current_layer = next_layer

        results.sort(key=lambda item: item.relevance_score, reverse=True)
        return results

    async def _select_seed_descriptors(self, profile: SoulProfile) -> list[tuple[str, str]]:
        seeds: list[tuple[str, str]] = []
        seen: set[str] = set()

        # Reserve slots for cross-domain seeds to fight echo chamber
        cross_domain_slots = max(1, self.max_seeds // 3)
        interest_slots = self.max_seeds - cross_domain_slots

        # Phase 1: fill interest-based seeds (events + preferences)
        for bvid, title in self._event_seed_bvids_with_title():
            if bvid in seen:
                continue
            seen.add(bvid)
            seeds.append((bvid, self._topic_key_from_title(title)))
            if len(seeds) >= interest_slots:
                break

        if len(seeds) < interest_slots:
            for bvid in await self._preference_seed_bvids(profile):
                if bvid in seen:
                    continue
                seen.add(bvid)
                seeds.append((bvid, self._topic_key_from_seed_bvid(bvid)))
                if len(seeds) >= interest_slots:
                    break

        # Phase 2: fill cross-domain seeds from explore/trending strategies
        for strategy in (self.search_strategy, self.trending_strategy):
            if strategy is None:
                continue
            remaining = self.max_seeds - len(seeds)
            if remaining <= 0:
                break
            try:
                items = await strategy.discover(profile, limit=remaining)
            except Exception:
                logger.exception(
                    "Fallback seed strategy failed: %s",
                    getattr(strategy, "name", "unknown"),
                )
                continue
            for item in items:
                if item.bvid in seen or not item.bvid:
                    continue
                seen.add(item.bvid)
                seeds.append((item.bvid, self._topic_key_from_title(item.title)))
                if len(seeds) >= self.max_seeds:
                    return seeds

        return seeds

    def _event_seed_bvids_with_title(self) -> list[tuple[str, str]]:
        events = self.memory_manager.query_events(
            event_types=["favorite", "like", "coin", "share", "feedback", "view"],
            limit=max(self.max_seeds * 5, 20),
        )
        # Diversify seeds: pick from different titles/topics to avoid echo chamber
        seed_pairs: list[tuple[str, str]] = []
        seen_title_prefixes: set[str] = set()
        reference = datetime.now(UTC)
        ranked_events = sorted(
            enumerate(events),
            key=lambda pair: (-self._event_seed_priority(pair[1]), pair[0]),
        )
        for _, event in ranked_events:
            if self._event_seed_priority(event) < 0:
                continue
            if (
                str(event.get("event_type", "")).strip().lower() == "favorite"
                and is_snapshot_event(event)
                and recent_init_evidence_time(event, reference) is None
            ):
                # Imported old favorites must not bypass the historical
                # profile gate and seed the first related-chain expansion.
                continue
            bvid = self._extract_bvid_from_event(event)
            if not bvid:
                continue
            full_title = str(event.get("title", "")).strip()
            # Use first 4 chars of title as a rough topic dedup key
            prefix = full_title[:4]
            if prefix and prefix in seen_title_prefixes:
                continue
            if prefix:
                seen_title_prefixes.add(prefix)
            seed_pairs.append((bvid, full_title))
        return seed_pairs

    @classmethod
    def _event_seed_priority(cls, event: dict[str, object]) -> int:
        event_type = str(event.get("event_type", "") or "").strip().lower()
        metadata = cls._event_metadata(event)
        feedback_type = str(metadata.get("feedback_type", "") or "").strip().lower()
        reaction = str(metadata.get("reaction", "") or "").strip().lower()
        satisfaction = str(event.get("inferred_satisfaction", "") or "").strip().lower()
        if satisfaction == "negative" or feedback_type == "dislike" or reaction == "thumbs_down":
            return -1
        if event_type in {"favorite", "coin", "share"}:
            return 100
        if event_type == "like":
            return 90
        if event_type == "feedback" and (
            satisfaction == "positive" or feedback_type in {"like", "favorite", "positive"}
        ):
            return 85
        if event_type == "view" and satisfaction == "positive":
            return 60
        if satisfaction == "positive":
            return 50
        if event_type == "view":
            return 10
        return 20

    @staticmethod
    def _event_metadata(event: dict[str, object]) -> dict[str, object]:
        metadata = event.get("metadata", {})
        if isinstance(metadata, str):
            try:
                parsed = json.loads(metadata)
            except json.JSONDecodeError:
                return {}
            return parsed if isinstance(parsed, dict) else {}
        return metadata if isinstance(metadata, dict) else {}

    async def _special_creator_seed(self) -> tuple[str, str] | None:
        owner_mid = getattr(self.bilibili_client, "following_owner_mid", "")
        load_state = getattr(self.memory_manager, "load_account_sync_state", None)
        if not owner_mid or not callable(load_state):
            return None
        refresh_group = getattr(self.bilibili_client, "refresh_special_follow_group", None)
        if callable(refresh_group):
            await refresh_group(owner_mid=owner_mid)
        if owner_mid != getattr(self.bilibili_client, "following_owner_mid", ""):
            return None
        # Re-read after the await: an ordinary sync might have just observed
        # an explicit false for a group member while the request was in flight.
        try:
            state = load_state()
        except (OSError, ValueError):
            return None
        accounts = state.get("bilibili_special_follow_by_account")
        rows = accounts.get(owner_mid) if isinstance(accounts, dict) else None
        rows = rows if isinstance(rows, dict) else {}
        ordinary: list[tuple[str, str]] = []
        for mid, row in sorted(rows.items()):
            if (
                not isinstance(mid, str)
                or not mid.isascii()
                or not mid.isdecimal()
                or not isinstance(row, dict)
                or row.get("special") is not True
            ):
                continue
            name = row.get("name")
            if isinstance(name, str) and name.strip():
                ordinary.append((mid, name.strip()))

        group_hints = getattr(self.bilibili_client, "special_follow_group_candidates", None)
        # A direct observation (including false) wins over group evidence.
        group = (
            [(mid, name) for mid, name in group_hints() if mid not in rows]
            if callable(group_hints)
            else []
        )
        if not group:
            return ordinary[0] if ordinary else None
        if self._special_seed_owner != owner_mid:
            self._special_seed_owner = owner_mid
            self._special_seed_cursor = 0
        # Reserve at most one ordinary slot in this rotation, so one direct
        # match cannot starve all group-only matches even with a one-query cap.
        merged = [*ordinary[:1], *group]
        index = self._special_seed_cursor % len(merged)
        self._special_seed_cursor = (index + 1) % len(merged)
        return merged[index]

    def _ordinary_creator_seed(self, profile: SoulProfile) -> str | None:
        """Prefer recent corroborated Bilibili activity within the existing slot."""
        known = [name.strip() for name in profile.preferences.favorite_up_users if name.strip()]
        if not known:
            return None
        if len(known) == 1:
            return known[0]
        reference = datetime.now(UTC)
        scores: dict[str, datetime] = {}
        for event in self.memory_manager.query_events(
            event_types=["favorite", "like", "coin", "share", "view"], limit=50
        ):
            if event_source_platform(event) != "bilibili" or self._event_seed_priority(event) < 60:
                continue
            when = recent_init_evidence_time(event, reference)
            metadata = self._event_metadata(event)
            name = str(metadata.get("up_name") or metadata.get("author") or "").strip()
            if when is not None and name in known and (name not in scores or when > scores[name]):
                scores[name] = when
        return max(
            (name for name in known if name in scores), key=scores.__getitem__, default=known[0]
        )

    async def _preference_seed_bvids(self, profile: SoulProfile) -> list[str]:
        cooldown_remaining = search_cooldown_remaining(self.bilibili_client)
        if cooldown_remaining > 0:
            logger.info(
                "related_chain: Bilibili search cooldown active (%.0fs left); "
                "skipping preference seed search",
                cooldown_remaining,
            )
            return []

        queries: list[tuple[str, str | None]] = []
        for interest_item in eligible_content_interests(profile):
            name = interest_item.name.strip()
            if name and (name, None) not in queries:
                queries.append((name, None))
                if len(queries) == 2:
                    break
        if self.concurrency is not None and self.concurrency.search_budget_per_strategy <= 0:
            return []
        special = await self._special_creator_seed()
        if special is not None:
            mid, name = special
            # Replace the ordinary creator slot; put it first so even a
            # one-query budget can use it. No added search or score boost.
            queries.insert(0, (name, mid))
        else:
            creator = self._ordinary_creator_seed(profile)
            if creator:
                queries.append((creator, None))

        # Respect per-strategy search budget.
        if self.concurrency is not None:
            budget = self.concurrency.search_budget_per_strategy
            queries = queries[:budget]

        seeds: list[str] = []
        seen: set[str] = set()
        for query, expected_mid in queries:
            try:
                items = await self.bilibili_client.search(query, page=1, page_size=2)
            except Exception:
                logger.exception("Preference seed search failed: %s", query)
                continue
            for item in items:
                # Usernames are not unique or immutable. Search can seed this
                # creator only when the result identifies the same account.
                if expected_mid is not None and str(item.get("mid", "")) != expected_mid:
                    continue
                bvid = str(item.get("bvid", "")).strip()
                if not bvid or bvid in seen:
                    continue
                seen.add(bvid)
                seeds.append(bvid)
                if len(seeds) >= self.max_seeds:
                    return seeds
                if expected_mid is not None:
                    break
        return seeds

    @staticmethod
    def _extract_bvid_from_event(event: dict[str, object]) -> str:
        metadata = RelatedChainStrategy._event_metadata(event)
        bvid = str(metadata.get("bvid", "")).strip()
        if bvid:
            return bvid

        url = str(event.get("url", "")).strip()
        match = re.search(r"/video/(BV[\w]+)", url)
        return match.group(1) if match else ""

    def _map_related_item(
        self,
        item: dict[str, object],
        *,
        seed_topic_key: str,
    ) -> DiscoveredContent | None:
        bvid = str(item.get("bvid", "")).strip()
        if not bvid:
            return None
        owner = item.get("owner")
        up_name = ""
        up_mid = 0
        if isinstance(owner, dict):
            up_name = clean_text(str(owner.get("name", "")))
            up_mid = to_int(owner.get("mid", 0))

        stat = item.get("stat")
        view_count = 0
        like_count = 0
        favorite_count = 0
        danmaku_count = 0
        comment_count = 0
        share_count = 0
        if isinstance(stat, dict):
            view_count = to_int(stat.get("view", 0))
            like_count = to_int(stat.get("like", 0))
            favorite_count = to_int(stat.get("favorite", 0))
            danmaku_count = to_int(stat.get("danmaku", 0))
            comment_count = to_int(stat.get("reply", 0))
            share_count = to_int(stat.get("share", 0))

        title_text = clean_text(str(item.get("title", "")))
        # Prefer B站分区名 (tname) for topic_key, fall back to seed's key
        tname = str(item.get("tname", "")).strip()
        item_topic_key = re.sub(r"\s+", "", tname).lower()[:16] if tname else seed_topic_key
        published = normalize_published_time(item.get("pubdate") or item.get("publish_time"))
        return DiscoveredContent(
            bvid=bvid,
            title=title_text,
            up_name=up_name,
            up_mid=up_mid,
            cover_url=str(item.get("pic", "")),
            duration=parse_duration(item.get("duration", 0)),
            view_count=view_count,
            like_count=like_count,
            favorite_count=favorite_count,
            danmaku_count=danmaku_count,
            comment_count=comment_count,
            share_count=share_count,
            topic_key=item_topic_key,
            topic_group=self._topic_group_from_title(title_text),
            description=clean_text(str(item.get("desc", item.get("description", "")))),
            style_key=ContentDiscoveryEngine.infer_style_key(
                title=title_text,
                description=clean_text(str(item.get("desc", item.get("description", "")))),
                source_strategy=self.name,
            ),
            source_strategy=self.name,
            published_at=published.published_at,
            published_label=published.published_label,
        )

    @staticmethod
    def _topic_key_from_seed_bvid(seed_bvid: str) -> str:
        """Fallback when no title is available — kept for preference seeds."""
        return f"related:{seed_bvid.strip().lower()}"

    @staticmethod
    def _topic_key_from_title(title: str) -> str:
        """Derive a semantic topic_key from a video title.

        Strategy:
        1. Extract bracket-wrapped label if present (e.g. 【科技】→ 科技)
        2. Otherwise split on punctuation/filler and keep core noun phrase
        3. Cap at 8 chars to stay at category granularity, not video level
        """
        if not title:
            return ""
        # Try extracting bracket-wrapped label first: 【xxx】, [xxx], 《xxx》
        bracket_match = re.search(r"[【\[《「]([^】\]》」]{2,8})[】\]》」]", title)
        if bracket_match:
            return re.sub(r"\s+", "", bracket_match.group(1)).lower()[:8]
        # Strip all brackets, punctuation, emojis, numbers-heavy prefixes
        cleaned = re.sub(
            r"[【】\[\]《》「」（）()！!？?：:，,。.·\-—|／/～~\d]+",
            " ",
            title,
        ).strip()
        # Split on whitespace and common Chinese filler/connective patterns
        parts = re.split(r"[\s,，、]+", cleaned)
        # Filter: keep segments 2-8 chars (too short = noise, too long = sentence)
        meaningful = [p for p in parts if 2 <= len(p) <= 8]
        if meaningful:
            return re.sub(r"\s+", "", meaningful[0]).lower()[:8]
        # Fallback: first 6 chars of cleaned title
        fallback = re.sub(r"\s+", "", cleaned).lower()
        return fallback[:6] if fallback else ""

    @staticmethod
    def _topic_group_from_title(title: str) -> str:
        """Extract a coarse topic group from title for diversity bucketing."""
        cleaned = re.sub(r"[【】\[\]《》「」\s]+", " ", title).strip()
        parts = cleaned.split()
        if parts:
            return re.sub(r"\s+", "", parts[0]).lower()[:8]
        return ""
