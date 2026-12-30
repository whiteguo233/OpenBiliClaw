"""Cross-domain exploration discovery strategy."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field, replace
from itertools import combinations
from typing import TYPE_CHECKING, Any, Literal, Protocol

from openbiliclaw.discovery.engine import (
    DiscoveredContent,
    DiscoveryConcurrencyController,
    DiscoveryStrategy,
    SupportsStructuredTask,
    discovery_raw_candidate_mode_enabled,
    trim_candidates_for_llm,
)
from openbiliclaw.discovery.eval_payload import parse_evaluation_score
from openbiliclaw.discovery.keyword_digest import profile_kw_digest
from openbiliclaw.discovery.strategies._utils import (
    SupportsSearchClient,
    build_query_generation_profile_summary,
    cached_embedding_lookup,
    interest_anchors,
    interleave_buckets,
    search_cooldown_remaining,
    search_timed_out,
)
from openbiliclaw.discovery.strategies.search import SearchStrategy
from openbiliclaw.llm.json_utils import extract_llm_json_groups
from openbiliclaw.llm.prompts import build_explore_domains_prompt, distinct_search_terms
from openbiliclaw.llm.task_options import without_core_memory_kwargs
from openbiliclaw.runtime.keyword_fetch import (
    KEYWORD_KIND_EXPLORE,
    PLATFORM_BILIBILI,
    ClaimedKeyword,
)
from openbiliclaw.soul.profile_views import eligible_content_interests

if TYPE_CHECKING:
    from openbiliclaw.llm.embedding import PreparedEmbedding, SupportsEmbeddingService
    from openbiliclaw.recommendation.publication_preference import PublicationDatePreference
    from openbiliclaw.soul.profile import SoulProfile

_ExploreRequest = tuple[str, float, bool, str, ClaimedKeyword | None]

# Same 0.85 gate as the original domain filter. In the 2026-12-28
# 48-topic replay, four hits was the smallest crowd that kept every
# long-label synonym decision under both tested encoders. Recalibrate
# on embedding model or language changes.
_MIN_COLLISION_MATCHES = 4


def _ambiguous_domain_match(
    domain: str,
    candidate: PreparedEmbedding,
    matches: list[tuple[str, PreparedEmbedding]],
) -> bool:
    """Detect uninformative exact collisions among unrelated short labels."""
    if len(matches) < _MIN_COLLISION_MATCHES:
        return False

    def letters(text: str) -> set[str]:
        return {char for char in text.casefold() if char.isalnum()}

    characters = letters(domain)
    neighbors = [(chars, ref) for name, ref in matches if (chars := letters(name))]
    if len(neighbors) < _MIN_COLLISION_MATCHES:
        return False
    if not any(candidate.coordinates == ref.coordinates for _, ref in neighbors):
        return False
    if not characters or any(not characters.isdisjoint(chars) for chars, _ in neighbors):
        return False
    return any(
        left.coordinates == right.coordinates and left_chars.isdisjoint(right_chars)
        for (left_chars, left), (right_chars, right) in combinations(neighbors, 2)
    )


# Minimal contract — explore only needs the topic-group-coverage query
# and shouldn't depend on the full Database surface (keeps unit tests
# light, makes injection simple).
class _SupportsTopicCoverage(Protocol):
    """Minimal protocol the strategy needs from a Database-like object."""

    def get_active_pool_topic_groups(self, *, limit: int = 30, min_count: int = 2) -> list[str]: ...


logger = logging.getLogger(__name__)


@dataclass
class ExploreStrategy(DiscoveryStrategy):
    """Cross-domain surprise discovery -- find the unexpected."""

    llm_service: SupportsStructuredTask
    bilibili_client: SupportsSearchClient
    concurrency: DiscoveryConcurrencyController | None = None
    embedding_service: SupportsEmbeddingService | None = None
    # v0.3.31+: optional database handle so the strategy can query
    # which topic_groups are already saturated in the active pool.
    # The LLM domain generator avoids re-proposing those, which is
    # the main fix for the "explore returned 30 items / 8 distinct
    # topic_groups" pathology — most of the collapse came from the
    # generator suggesting domains that mapped to already-covered
    # topic_groups by the time the eval LLM labeled them.
    database: _SupportsTopicCoverage | None = None
    # Explore can sit slightly below the normal 0.60 admission floor because
    # its purpose is controlled novelty, but it must not become a broad low-
    # score bypass for regular recommendation pool admission.
    score_threshold: float = 0.58
    date_preference: PublicationDatePreference | None = None
    llm_evaluation: bool = True
    queries_per_domain: int = 3
    max_domains: int = 5
    keyword_fetch: Any | None = None
    last_intermediates: dict[str, object] = field(default_factory=dict)
    domain_cache_ttl_seconds: float = 6 * 60 * 60
    _domain_cache: dict[str, tuple[float, list[dict[str, object]]]] = field(
        default_factory=dict,
        init=False,
        repr=False,
    )

    @property
    def name(self) -> str:
        return "explore"

    def create_backfill_strategy(self) -> DiscoveryStrategy | None:
        if self.score_threshold <= 0.55:
            return None
        return replace(
            self,
            score_threshold=max(0.55, round(self.score_threshold - 0.03, 2)),
            queries_per_domain=max(self.queries_per_domain, 3),
            max_domains=max(self.max_domains, 6),
            last_intermediates={},
        )

    async def discover(self, profile: SoulProfile, limit: int = 20) -> list[DiscoveredContent]:
        """Deliberately explore domains the user hasn't tried.

        Uses the soul profile's deep needs and latent interests
        to hypothesize about what new domains might resonate.

        Args:
            profile: User soul profile.
            limit: Maximum results.

        Returns:
            Discovered content list.
        """
        if limit <= 0 or self.max_domains <= 0 or self.queries_per_domain <= 0:
            self.last_intermediates = {"domains": [], "queries": []}
            return []
        cooldown_remaining = search_cooldown_remaining(self.bilibili_client)
        if cooldown_remaining > 0:
            self.last_intermediates = {
                "domains": [],
                "skipped": "search_cooldown",
                "cooldown_remaining_seconds": int(cooldown_remaining),
            }
            logger.info(
                "Explore: Bilibili search cooldown active (%.0fs left); skipping domain generation",
                cooldown_remaining,
            )
            return []

        claimed_queries = self._claim_planner_explore_queries()
        if claimed_queries is not None:
            self.last_intermediates = {
                "domains": [],
                "queries": [item.keyword for item in claimed_queries],
                "query_source": "keyword_planner",
            }
            if not claimed_queries:
                return []
            anchor_list = interest_anchors(profile)
            request_plan: list[_ExploreRequest] = [
                (item.keyword, 0.85, False, "", item) for item in claimed_queries
            ]
        else:
            anchor_list = interest_anchors(profile)
            domains = await self._generate_domains(profile, anchor_list=anchor_list)
            self.last_intermediates = {"domains": list(domains)}
            if not domains:
                return []

            requests_by_domain: list[list[_ExploreRequest]] = []
            for domain in domains:
                novelty_level = self._clamp_novelty(domain.get("novelty_level", 0.5))
                interest_anchored = bool(domain.get("interest_anchored", False))
                domain_name = str(domain.get("domain", "")).strip()
                requests_by_domain.append(
                    [
                        (query, novelty_level, interest_anchored, domain_name, None)
                        for query in self._clean_queries(domain.get("queries", []))
                    ]
                )
            request_plan = interleave_buckets(requests_by_domain)

        # Respect per-strategy search budget to avoid exhausting IP-level quota.
        if self.concurrency is not None:
            budget = self.concurrency.search_budget_per_strategy
            if len(request_plan) > budget:
                logger.debug(
                    "Explore: trimming request_plan from %d to %d (search budget)",
                    len(request_plan),
                    budget,
                )
                for _query, _novelty, _anchored, _domain, claimed in request_plan[budget:]:
                    if claimed is not None:
                        self._rollback_claimed_query(claimed)
                request_plan = request_plan[:budget]

        evaluator = self.content_evaluator()
        search_strategy = SearchStrategy(
            llm_service=self.llm_service,
            bilibili_client=self.bilibili_client,
            concurrency=self.concurrency,
        )
        # Use a dedicated cookie-free client and execute sequentially with
        # delay to avoid triggering IP-level v_voucher rate-limiting.
        search_client = self._create_search_client()
        try:
            search_outcomes = await self._execute_search_sequential(
                search_client,
                request_plan,
            )
        finally:
            if search_client is not self.bilibili_client:
                close = getattr(search_client, "close", None)
                if callable(close):
                    await close()

        # Bucket candidates by domain_label so the downstream eval hard-cap
        # (30) doesn't starve later domains: without bucketing, the first
        # 1-2 domains' query results consume the entire eval window.
        per_domain: dict[str, list[tuple[DiscoveredContent, float, bool]]] = {}
        seen_bvids: set[str] = set()
        for (query, novelty_level, interest_anchored, domain_label, claimed), outcome in zip(
            request_plan[: len(search_outcomes)], search_outcomes, strict=True
        ):
            if isinstance(outcome, BaseException):
                logger.error(
                    "Explore query failed: %s",
                    query,
                    exc_info=outcome,
                    extra={
                        "strategy": "explore",
                        "query": query,
                        "novelty_level": novelty_level,
                        "error_type": type(outcome).__name__,
                    },
                )
                continue
            if not isinstance(outcome, list) or not outcome:
                continue
            bucket_key = domain_label or query
            bucket = per_domain.setdefault(bucket_key, [])
            for item_index, item in enumerate(outcome):
                content = search_strategy._map_search_result(
                    item,
                    query=query,
                    query_index=0,
                    item_index=item_index,
                    interest_anchors=anchor_list,
                )
                if content is None or content.bvid in seen_bvids:
                    continue
                seen_bvids.add(content.bvid)
                content.source_strategy = self.name
                if claimed is not None:
                    content.source_keyword_id = claimed.id
                if domain_label:
                    normalized_domain = re.sub(r"\s+", "", domain_label).lower()[:16]
                    content.topic_group = normalized_domain
                    # Use domain-level granularity for topic_key so content from
                    # the same exploration domain groups together properly
                    content.topic_key = normalized_domain
                bucket.append((content, novelty_level, interest_anchored))

        # Round-robin interleave across domains so each domain gets fair
        # representation in the 30-item eval window.
        candidates = interleave_buckets(list(per_domain.values()))
        candidates = trim_candidates_for_llm(
            candidates,
            limit=limit,
            source_context=self.name,
        )
        if not self.llm_evaluation or discovery_raw_candidate_mode_enabled():
            return [content for content, _, _ in candidates[:limit]]

        date_eligible_bvids = {
            item.bvid
            for item in self.filter_candidates_for_eval([content for content, _, _ in candidates])
        }
        candidates = [entry for entry in candidates if entry[0].bvid in date_eligible_bvids]
        scores = await evaluator.evaluate_content_batch(
            [content for content, _, _ in candidates],
            profile,
        )
        results: list[DiscoveredContent] = []
        for (
            content,
            novelty_level,
            _interest_anchored,
        ), score in zip(candidates, scores, strict=True):
            bonus = self._exploration_bonus(
                novelty_level=novelty_level,
                openness=profile.preferences.exploration_openness,
            )
            # Explore uses a gentler blending formula than before:
            # - Raw LLM score weighted at 0.60 (was 0.75) to leave room for bonus
            # - Bonus weighted at 0.40 (was 0.25) so novelty/openness matter more
            # - No distance_penalty: non-anchored is the point of explore
            content.relevance_score = max(
                0.0,
                min(1.0, round(score * 0.60 + bonus * 0.40, 4)),
            )
            # Explore may use a gently lower strategy threshold, but not the
            # old 0.25 discount that admitted ordinary low-score content.
            explore_threshold = max(0.55, min(1.0, self.score_threshold))
            if content.relevance_score < explore_threshold:
                continue
            results.append(content)
            if len(results) >= limit:
                return self._sort_results(results)

        return self._sort_results(results)

    def _claim_planner_explore_queries(self) -> list[ClaimedKeyword] | None:
        coordinator = self.keyword_fetch
        should_claim = getattr(coordinator, "should_claim", None)
        if not callable(should_claim) or not bool(should_claim()):
            return None
        claim = getattr(coordinator, "claim", None)
        if not callable(claim):
            return []
        count = int(self.max_domains) * int(self.queries_per_domain)
        if self.concurrency is not None:
            count = min(count, self.concurrency.search_budget_per_strategy)
        if count <= 0:
            return []
        try:
            return list(
                claim(
                    PLATFORM_BILIBILI,
                    count,
                    keyword_kind=KEYWORD_KIND_EXPLORE,
                )
            )
        except TypeError:
            return []
        except Exception:
            logger.exception("Explore: planner explore query claim failed")
            return []

    def _mark_claimed_query_used(self, claimed: ClaimedKeyword) -> None:
        mark = getattr(self.keyword_fetch, "mark_used", None)
        if callable(mark):
            mark([claimed])

    def _mark_claimed_query_failed(self, claimed: ClaimedKeyword) -> None:
        mark = getattr(self.keyword_fetch, "mark_failed", None)
        if callable(mark):
            mark([claimed])

    def _rollback_claimed_query(self, claimed: ClaimedKeyword) -> None:
        rollback = getattr(self.keyword_fetch, "rollback", None)
        if callable(rollback):
            rollback(claimed)

    def _create_search_client(self) -> SupportsSearchClient:
        """Create a cookie-free API client for explore searches.

        Avoids sharing the authenticated client's session/cookie with other
        strategies, which would cause IP-level v_voucher rate-limiting.
        Falls back to the shared client for non-API clients (e.g. in tests).
        """
        from openbiliclaw.bilibili.api import BilibiliAPIClient

        if not isinstance(self.bilibili_client, BilibiliAPIClient):
            return self.bilibili_client
        try:
            return BilibiliAPIClient(
                cookie="",
                min_request_interval=0.8,
                proxy=getattr(self.bilibili_client, "_proxy", None),
            )
        except Exception:
            logger.debug("Could not create dedicated explore search client, using shared")
        return self.bilibili_client

    async def _execute_search_sequential(
        self,
        client: SupportsSearchClient,
        request_plan: list[_ExploreRequest],
    ) -> list[object]:
        """Execute search queries sequentially with delay to avoid rate-limiting."""
        results: list[object] = []
        try:
            for i, (query, _, _, _, claimed) in enumerate(request_plan):
                cooldown = search_cooldown_remaining(client)
                if i and cooldown <= 0:
                    await asyncio.sleep(0.6)
                    cooldown = search_cooldown_remaining(client)
                if cooldown > 0:
                    logger.info(
                        "Explore: search cooldown active (%.0fs left); deferring %d queries",
                        cooldown,
                        len(request_plan) - i,
                    )
                    break
                outcome: object
                try:
                    outcome = await client.search(query, page=1, page_size=10)
                except Exception as exc:
                    outcome = exc
                if claimed is not None:
                    if isinstance(outcome, list) and outcome:
                        self._mark_claimed_query_used(claimed)
                    elif search_timed_out(outcome) or search_cooldown_remaining(client) > 0:
                        self._rollback_claimed_query(claimed)
                    else:
                        self._mark_claimed_query_failed(claimed)
                results.append(outcome)
        finally:
            # A cooldown or cancellation leaves the uncompleted suffix available.
            for *_, claimed in request_plan[len(results) :]:
                if claimed is not None:
                    self._rollback_claimed_query(claimed)
        return results

    async def _generate_domains(
        self, profile: SoulProfile, *, anchor_list: list[tuple[str, float]] | None = None
    ) -> list[dict[str, object]]:
        if self.max_domains <= 0 or self.queries_per_domain <= 0:
            return []
        # v0.3.31+: feed already-saturated topic_groups to the LLM as
        # "blind-spot guide" so it doesn't re-propose well-covered
        # areas. Soft-fails to None on any DB error; the prompt's
        # default branch (no covered_topic_groups) is the back-compat
        # path.
        covered_topic_groups: list[str] | None = None
        if self.database is not None:
            try:
                # Match the prompt-side cap (12) — pulling more from DB
                # would just be discarded by the prompt builder. min_count=2
                # avoids stuffing one-off long-tail topics into the avoid list.
                covered_topic_groups = self.database.get_active_pool_topic_groups(
                    limit=12,
                    min_count=2,
                )
            except Exception:
                logger.debug(
                    "explore: failed to load covered_topic_groups, falling back",
                    exc_info=True,
                )
        if covered_topic_groups:
            logger.info(
                "explore: feeding %d covered topic_groups to domain generator (top 5: %s)",
                len(covered_topic_groups),
                ", ".join(covered_topic_groups[:5]),
            )

        cache_key = self._domain_cache_key(profile, covered_topic_groups)
        cached = self._cached_domains(cache_key)
        if cached is not None:
            return cached

        messages = build_explore_domains_prompt(
            profile_summary=build_query_generation_profile_summary(
                profile,
                embedding_lookup=cached_embedding_lookup(self.embedding_service),
            )
            | {"exploration_openness": profile.preferences.exploration_openness},
            covered_topic_groups=covered_topic_groups,
            max_domains=self.max_domains,
            queries_per_domain=self.queries_per_domain,
        )
        try:
            complete_structured = self.llm_service.complete_structured_task
            response = await complete_structured(
                system_instruction=messages[0]["content"],
                user_input=messages[1]["content"],
                max_tokens=2048,
                caller="discovery.explore.queries",
                reasoning_effort=None,
                **without_core_memory_kwargs(complete_structured),
            )
            parsed = extract_llm_json_groups(
                str(getattr(response, "content", "")),
                group_keys=("domains",),
                item_predicate=self._has_domain_queries,
            )
        except Exception:
            logger.exception("Explore domain generation failed.")
            return []

        raw_domains = parsed.get("domains") if parsed else None
        if not isinstance(raw_domains, list):
            return []

        interests = eligible_content_interests(profile)
        # The compact keys catch spelling variants, while the actual
        # embedding text must keep word boundaries and match the warmer.
        current_interests: dict[str, str] = {}
        for interest in interests[:10]:
            interest_name = interest.name.strip()
            if interest_name:
                current_interests.setdefault(
                    self._normalize_domain_key(interest_name), interest_name
                )
        # A known direction can still be familiar after negative feedback.
        # Only compatible interests may explain a positive connection.
        if anchor_list is None:
            anchor_list = interest_anchors(profile)
        anchor_set = {name for name, _ in anchor_list}
        domains: list[dict[str, object]] = []
        deferred: list[dict[str, object]] = []
        seen_domains: set[str] = set()
        reserved_queries: list[str] = []
        interest_vectors: dict[tuple[str, int], PreparedEmbedding] = {}
        for item in raw_domains:
            if not isinstance(item, dict):
                continue
            name = item.get("domain")
            if not isinstance(name, str):
                continue
            domain = name.strip()
            normalized = self._normalize_domain_key(domain)
            queries = self._clean_queries(item.get("queries"), exclude=reserved_queries)
            if not domain or normalized in seen_domains or not queries:
                continue
            match = await self._domain_match(domain, current_interests, interest_vectors)
            if match == "similar":
                continue
            seen_domains.add(normalized)
            reason = item.get("why_it_might_resonate")
            entry: dict[str, object] = {
                "domain": domain,
                "why_it_might_resonate": reason.strip() if isinstance(reason, str) else "",
                "novelty_level": self._clamp_novelty(item.get("novelty_level", 0.5)),
                "queries": queries,
            }
            if match == "collision":
                # An uncertain direction must not take another one's slot or
                # reserve its query. Keep overflow terms for a second pass.
                entry["queries"] = item.get("queries")
                deferred.append(entry)
                continue
            reserved_queries.extend(queries)
            domains.append(entry)
            if len(domains) >= self.max_domains:
                break
        result = self._prioritize_domains(domains, anchor_set)
        for entry in deferred:
            if len(result) >= self.max_domains:
                break
            queries = self._clean_queries(entry["queries"], exclude=reserved_queries)
            if queries:
                reserved_queries.extend(queries)
                entry["queries"] = queries
                entry["interest_anchored"] = self._is_interest_anchored(entry, anchor_set)
                result.append(entry)
        if result:
            self._store_domains(cache_key, result)
        return result

    def _domain_cache_key(
        self,
        profile: SoulProfile,
        covered_topic_groups: list[str] | None,
    ) -> str:
        payload = {
            "profile": profile_kw_digest(profile),
            "covered_topic_groups": [str(item) for item in (covered_topic_groups or [])],
            "max_domains": int(self.max_domains),
            "queries_per_domain": int(self.queries_per_domain),
        }
        blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]

    def _cached_domains(self, cache_key: str) -> list[dict[str, object]] | None:
        cached = self._domain_cache.get(cache_key)
        if cached is None:
            return None
        expires_at, domains = cached
        if time.monotonic() >= expires_at:
            self._domain_cache.pop(cache_key, None)
            return None
        return copy.deepcopy(domains)

    def _store_domains(self, cache_key: str, domains: list[dict[str, object]]) -> None:
        ttl = max(0.0, float(self.domain_cache_ttl_seconds))
        if ttl <= 0:
            return
        self._domain_cache[cache_key] = (
            time.monotonic() + ttl,
            copy.deepcopy(domains),
        )

    async def _domain_match(
        self,
        domain: str,
        current_interests: dict[str, str],
        interest_vectors: dict[tuple[str, int], PreparedEmbedding],
    ) -> Literal["similar", "distinct", "collision"]:
        """Distinguish repeat topics from ambiguous embedding matches."""
        if not domain or not current_interests:
            return "distinct"
        # Fast path: exact or near-exact string match
        key = self._normalize_domain_key(domain)
        for other in current_interests:
            if abs(len(key) - len(other)) < 3 and (other in key or key in other):
                return "similar"

        # Semantic check: catch near-synonyms like "AI应用" vs "人工智能"
        # Threshold 0.85 = only reject very close synonyms, not loosely related topics
        # (0.75 was too strict — rejected most domains when user has broad interests)
        if self.embedding_service is None:
            return "distinct"
        from openbiliclaw.llm.embedding import PreparedEmbedding

        try:
            raw = await self.embedding_service.embed(domain)
            candidate = PreparedEmbedding(raw)
        except Exception:
            return "distinct"
        if not candidate.usable:
            return "distinct"
        lookup = cached_embedding_lookup(self.embedding_service)
        matches: list[tuple[str, PreparedEmbedding]] = []
        for name in current_interests.values():
            cache_key = (name, len(raw))
            reference = interest_vectors.get(cache_key)
            if reference is None:
                try:
                    # After the original first match, only cached evidence
                    # can make the decision more specific. Never spend an
                    # additional provider request to check for collisions.
                    if matches:
                        if lookup is None:
                            continue
                        vector = lookup(name)
                    else:
                        vector = await self.embedding_service.embed(name)
                    if len(vector) != len(raw):
                        continue
                    reference = PreparedEmbedding(vector)
                except Exception:
                    continue
                if not reference.usable:
                    continue
                interest_vectors[cache_key] = reference
            if candidate.similarity(reference) >= 0.85:
                if len(current_interests) < _MIN_COLLISION_MATCHES:
                    return "similar"
                matches.append((name, reference))
        if not matches:
            return "distinct"
        return "collision" if _ambiguous_domain_match(domain, candidate, matches) else "similar"

    @staticmethod
    def _normalize_domain_key(value: str) -> str:
        return re.sub(r"\s+", "", value).strip().lower()

    def _prioritize_domains(
        self,
        domains: list[dict[str, object]],
        anchor_set: set[str],
    ) -> list[dict[str, object]]:
        if not domains:
            return []
        anchored: list[dict[str, object]] = []
        loose: list[dict[str, object]] = []
        for domain in domains:
            anchored_domain = self._is_interest_anchored(domain, anchor_set)
            domain["interest_anchored"] = anchored_domain
            if anchored_domain:
                anchored.append(domain)
            else:
                loose.append(domain)

        if not anchored:
            return domains[: self.max_domains]

        # Keep the existing novel-first prefix and make room for direct
        # interest connections. Use any unfilled slots for the remaining
        # novel domains before spending a second query on one direction.
        loose_cap = max(3, (self.max_domains + 1) // 2)
        prioritized = [*loose[:loose_cap], *anchored, *loose[loose_cap:]]
        return prioritized[: self.max_domains]

    def _is_interest_anchored(
        self,
        domain: dict[str, object],
        anchor_set: set[str],
    ) -> bool:
        raw_queries = domain.get("queries", [])
        queries = raw_queries if isinstance(raw_queries, list) else []
        haystacks = [
            self._normalize_domain_key(str(domain.get("domain", ""))),
            self._normalize_domain_key(str(domain.get("why_it_might_resonate", ""))),
            *[
                self._normalize_domain_key(str(query))
                for query in queries
                if isinstance(query, str)
            ],
        ]
        for anchor in anchor_set:
            if anchor and any(anchor in haystack for haystack in haystacks):
                return True
        return False

    def _has_domain_queries(self, payload: dict[str, Any]) -> bool:
        """Ignore empty examples preceding a usable exploration answer."""
        domains = payload.get("domains")
        return isinstance(domains, list) and any(
            isinstance(item, dict)
            and isinstance(item.get("domain"), str)
            and item["domain"].strip()
            and self._clean_queries(item.get("queries"))
            for item in domains
        )

    def _clean_queries(self, raw_value: object, *, exclude: list[str] | None = None) -> list[str]:
        return distinct_search_terms(
            raw_value,
            self.queries_per_domain,
            exclude=exclude or (),
            forbidden=("热门", "推荐", "必看"),
        )

    @staticmethod
    def _clamp_novelty(raw_value: object) -> float:
        value = parse_evaluation_score(raw_value)
        return min(0.8, max(0.4, round(value, 4))) if value is not None else 0.4

    @staticmethod
    def _exploration_bonus(*, novelty_level: float, openness: float) -> float:
        return round(novelty_level * max(0.0, min(1.0, openness)), 4)

    @staticmethod
    def _sort_results(results: list[DiscoveredContent]) -> list[DiscoveredContent]:
        results.sort(key=lambda item: item.relevance_score, reverse=True)
        return results
