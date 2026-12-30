# Profile-usage registry

> **Purpose.** One row per surface that consumes the user profile — so that
> per-stage tailoring is deliberate, the portrait boundary is auditable, and no
> new serializer fork appears by accident. Seeded from the profile-views spec
> (`docs/plans/2026-07-18-profile-views-spec.md` §D1–D8) and the 2026-07-16
> token-diet audit. Every `file:line` below was cross-checked against the working
> tree. Task 5 (Wave B) relocated the three content-pipeline serializers into
> `soul/profile_views.py`; `discovery/strategies/_utils.py` now re-exports them.

## The serialization paths

The profile reaches an LLM prompt through a small set of serializers. The three
content-pipeline serializers now live in `soul/profile_views.py` (Task 5 moved
them verbatim from `discovery/strategies/_utils.py`, which keeps re-export stubs
so every legacy import path stays valid):

| Serializer | Defined at | Shape | Portrait? | Notes |
| --- | --- | --- | --- | --- |
| `build_profile_catalog` / `select_profile_context` | `soul/profile_views.py` | local catalog → immutable budgeted projection | **No** | Local catalog has no top-48/256 positive-interest cutoff. Preserve scoped negatives, style/context; select whole relevant facts + global taste anchors using deterministic lexical relevance. No model call, source mutation, or creator-name inference. Projection exposes digest, bytes, fits and selected interest names; mandatory overflow is not success. |
| `build_profile_summary` | `soul/profile_views.py:360` (re-export `discovery/strategies/_utils.py`) | dict | **No** | Canonical structured profile; portrait deliberately excluded (`profile_views.py:371-375`). `favorite_up_users` also excluded (`profile_views.py:392`). `disliked_topics` caps at 128 with user-authored manual dislikes placed first. |
| `omit_empty_content_profile_fields` | `soul/profile_views.py` | dict → dict | **No** | Narrow final pass for sparse scoring and card copy. Drops blank interest dates, empty optional profile fields, and empty strings from style and context. Keeps explicit interest and dislike lists, zeros, false values, all nonempty evidence, and unknown top-level fields. The production rollback retains the original summary. |
| `compact_content_prompt_profile_summary` | `soul/profile_views.py:512` (re-export `discovery/strategies/_utils.py`) | dict | **No** | Caps a `build_profile_summary` dict for high-volume content prompts. Aliased as `compact_evaluation_profile_summary` (`discovery/engine.py:102`). Preserves `build_profile_summary`'s `disliked_topics` list unchanged (128 cap, manual dislikes first). |
| `build_query_generation_profile_summary` | `soul/profile_views.py` (re-export `discovery/strategies/_utils.py`) | dict | **No** | Drops awareness, insights and timestamps. Interests cap 64, domains ≤16, dislikes cap 64. Manual dislikes take slots first. Only overflow needs MMR. The two selection steps share successful exact-text cache reads within one view. Interest selection still compares against the full dislike candidate pool. |
| `legacy_cognition_soul_view` | `soul/profile_views.py` | dict → dict | **Yes** | Keeps the portrait, topics and verdicts intact. In legacy awareness and insight only, compare the snapshot with the preference section sent alongside it. Elide exact mirrored author lists, default generated dislikes, and identical lists under flat preferences. A difference in order, weight or source keeps the list. |
| `build_cognition_profile_view_v1` / `CognitionProfileViewV1` | `soul/profile_views.py` | stable soul + stable preference + volatile cognition | **Yes, when soul is supplied** | Named, uncapped cognition-only projection. Removes storage/init bookkeeping and the duplicate `soul.interest` subtree, filters archived positive interests, preserves negative evidence and unknown semantic fields, and splits recent awareness/active insights from the stable prefix. The append-only `archived_interests` ledger and `state="archived"` lifecycle rows inside `interests` are dropped from the projection (issues #342 / #344) — it stays in persisted storage and the preference analyzer merges/reactivates from storage, so prompt cost no longer scales with account age. Awareness/Insight historically received the full soul snapshot, including `personality_portrait`, so compact-v1 deliberately preserves it. Preference does not supply a soul snapshot. |
| `speculation` (→ `to_llm_context(include_portrait=False)`) | `soul/profile_views.py` (`speculation`); renderer `soul/profile.py:720` (onion) / `:115` (flat) | str | **No** (opted out) | String view for the two speculator prompts. Task 7 collected the former in-line `to_llm_context(include_portrait=False)` fork into a façade view that delegates to the profile's own renderer (zero behaviour change). `include_portrait=True` default still keeps the portrait for eval/persona rendering (not this path). |
| `core_preference_summary` | `memory/manager.py` → `soul/profile_views.py` | dict | **No** | Apply the archive setting to parents and tags. Check positives against all effective dislikes before selecting five distinct interests. Show up to five dislikes, prioritizing surviving manual domains and specifics. Keep behavioral evidence and omit `last_decay_at` plus edit metadata. |
| `chat_core_memory` / `render_core_memory_blocks` | `soul/profile_views.py` (`chat_core_memory`), `memory/manager.py` (`render_core_memory_blocks` / `render_core_memory_prompt`) | `(stable, volatile)` str pair | **Yes** (stable block) | Chat core-memory view. Reads the **effective** profile (AI ⊕ overrides via `_effective_soul_data`, `manager.py`), so manual edits show. `complete_with_core_memory` injects `stable_block` (portrait/identity/preference) into system and `volatile_block` (awareness/insights) ahead of the user turn — awareness churn no longer breaks the cached system prefix (Task 6). `render_core_memory_prompt` kept as the concatenated compat wrapper for non-chat readers. |
| `ProfileResponse` (Agent Bridge) | `integrations/openclaw/schemas.py` + `operations.py:get_profile` | dataclass | **Yes** (intentional) | External Agent Bridge surface; portrait is deliberately re-exposed and each list is capped at five items. |

`CognitionEventViewV1` lives in `soul/event_prompt_views.py`. It is the matching
event projection, not a profile serializer: it preserves event order/count and
semantic evidence, parses metadata deterministically, and removes only an
explicit narrow set of transport/projection bookkeeping fields.

`resize_profile_context` can budget an existing on-demand projection again for a larger
audit/repair envelope. It only selects whole already-loaded facts, preserves mandatory
and unknown fields, rejects unknown schemas, and never fetches or invents profile data.

## Consumer surfaces

`ranked_content_interests(profile)` provides weighted tags for keyword cache
identity, planner fallback, discovery prefiltering, long-tail evaluation hints, live copy and optional
cover and danmaku matching. With `soul.topic_lifecycle_serialization="on"`,
it filters archived domains before flattening and excludes archived flat tags
before ranking. Child interests inherit the parent exclusion. The default
`"off"` keeps the previous order. Both standalone CLI commands (`discover` and
`recommend`) apply the configured value when building their engines. Callers
apply their existing size limits.

Pass `exclude_disliked=True` to `eligible_content_interests` for active-topic ranking and to `ranked_content_interests` for cover, danmaku and surprise bonuses. This checks all current topic exclusions before selecting up to eight vector anchors. A matching interest cannot earn a bonus through stale profile weights. Other callers retain the default order and filtering.

Bilibili search, related items and extension fallback use `query_interest_names(profile, limit)`.
This retains profile order within the preferred and deferred groups. The
extension also checks the archive setting before using fallback interests.

The merged planner uses `query_interest_name_groups(profile, rank_by_weight=True)`
to apply each platform’s cooldown before filling open slots. Only compatible
names can supply extra choices. Explicit empty arrays still skip the platform.

`ranked_query_interest_names(profile, limit)` supplies X and
Xiaohongshu with weight-ranked fallback terms. It deduplicates trimmed names
before limiting. Standalone generation skips a request with no usable names.

Search inspiration uses `eligible_interest_domains(profile)` before expanding
children and `eligible_content_interests(profile)` for flat interests. Check
labels before sampling. Remove excluded parent names after balancing the
selection across domains. This keeps compatible children available.

`eligible_content_interests(profile)` preserves the source order for Bilibili,
Douyin, YouTube and TikTok fallbacks. Bilibili also uses this view for related
seeds and identifying topics already covered in exploration. Search bonuses
and exploration connections use `InterestExclusions(topics).blocks(name)`
before taking the first five compatible tags and again on each derived alias.
The first ten known topics remain available for novelty checks.
YouTube and TikTok also accept broader signals
from `has_query_generation_context(summary)`, including deep needs. Style
defaults and exclusions alone provide no positive direction.

Standalone Xiaohongshu, X, Douyin, YouTube and TikTok requests use
`llm.prompts.render_platform_query_json` with the complete named query view.
Object keys are sorted and strings and arrays keep their content and order.
Only the user message carries the requested count. Both TikTok strategies
use the same view, including exclusions and other available profile signals.

Each standalone generator checks its reply against the same request summary.
A list of categories can use the corresponding specific interests. In a
mixed list, each term must match the view. Each category can have a named
child in the reply. Otherwise each needs a unique candidate, with no
conflicting name or second child in the hierarchy.
A single category next to unrelated interests needs the same child in
both views. Literal phrases, independent names, exploratory terms and
manual queries stay intact.
The check rejects replacements that match disliked phrases and requires no
additional profile, model or embedding lookup.

`build_profile_summary` flattens the onion profile once per call. It keeps no
cross-request preference cache. Interest labels and automatic queries share
`DislikeMatcher.match_topic`, including the exact alias for a hashtag.

`prioritize_automatic_search_terms(profile, terms)` checks the full effective
exclusions locally before standalone searches and fallback lists are capped.
A category matches a whole topic. A qualified phrase can match a longer
query. Both groups retain their order, with unaffected terms first. A
short list can still search adjacent content. Explicit inputs and queued
work retain their original handling. Serving checks the latest preferences.

`content_interest_candidates(profile, skip_visible=False)` deduplicates names
within the first 256 eligible tags. Scoring uses `skip_visible=True` to avoid
repeating the names selected for its compact view (up to 48). Live copy considers the
full window. Both use `soul.interest_matching`. Only the current copy batch
shares successful vectors. A missed lookup can be tried again on the next batch.
Live copy retains up to five explicit interests per card. When fewer than
three are explicit, semantic evidence can fill the list to three. Discovery
keeps the original recall limit.

The embedding prefilter uses the full `content_interest_candidates(profile)` window, including compact names. Duplicates and exclusions leave a gap at the end of the original 256 slots. If no usable names remain or any required embedding is missing, keep the batch for scoring. The audit namespace tracks this policy separately from older prefilter samples.

Scoring, semantic filtering, copy and Director provide `effective_dislikes`
when compacting the profile. This also checks exclusions outside the serialized
window. Match whole categories and qualified phrases before capping positive
names, domains, specifics and candidate directions. Clear a blocked category
on a compatible subtopic. Embedding hints follow the same label checks and
can be empty. The original profile and search view stay intact.

If vectors are disabled or unavailable, live copy can still match phrases
in the card's title, description or body. Only a batch with no usable vector
comparisons and no mentions falls back to up to five shared profile interests.
In a batch with different selections, cards with no matches omit
`related_interests`. The shared list stays empty in this case.

When single-card or shared batch copy supplies a list ranked for that content,
`compact_content_prompt_profile_summary(..., preserve_interest_order=True)`
keeps its order and weight values. Evaluation, pool classification and copy
without a preselected list keep the default weight ordering. The cap is 48 in
both modes.

Dialogue insight extraction and posture gates apply `structured_core_memory`
to the effective core-memory summary. The gate keeps all digest rows in order, one
per line, and requires one complete decision. The last five valid observations retain
their semantic fields, while local provenance links stay in memory. Rejected
hypotheses cannot appear as positive active insights. Ordinary chat keeps all
settlement references in a separate inventory. Anchored, detached and probe
turns cannot settle that inventory and send an empty object. Dialogue learning
renders the view, inventory, current anchor and turn as sorted compact JSON.
It preserves whitespace inside the user's words. A repeated claim in the
same reply counts as one observation, even if it differs in whitespace.
For unanchored turns, a short allowlist skips extraction for standalone greetings,
thanks, uncertainty, and questions about identity, assistant capabilities or
the current profile. A question with a specific topic or preference still goes
through extraction. The dialogue event and pending candidates remain intact. Long claims copied verbatim from the assistant need a matching user
quote when absent from the user's own words.

The same whole-turn check runs before allocating preference batches, portrait
samples and awareness windows. Historical turns with a bound question or a
reply target remain eligible. A greeting alone cannot establish personal
evidence for a grounded portrait. Stored events are unchanged.

Preference inputs and compact awareness with confusions omit a chat title only when it repeats the first 60 characters of the user's message after removing the assistant reply. Raw budget estimates keep the preview, including for an empty reply. Distinct titles, replies to cards and retractions remain visible.

When a prior preference is available, the analyzer uses the original dialogue
size only to decide whether that preference would have fit in one request.
Shorter dialogue cannot bring the full preference back into an independent
batch. Actual batches use eligible evidence and merge with stored preferences
locally.

For preference extraction, the analyzer retains the user's statement, reply
target, anchor and any retraction. It omits the current assistant answer and
its exact copy at the end of a generated reply context. Quoted text within
the user's message stays intact.

Compact awareness with confusions applies the same speaker rule to current
and historical dialogue. Only current event IDs are available for citation
in the sponsored route. Legacy and plain awareness requests stay unchanged.

For an oversized event or an invalid response, compact retries read stored
JSON metadata the same way as a live event. They retain explicit dislikes,
retraction flags, signal strength and authored comments. Unknown page data
stays outside the compact request.

For dialogue, those retries also keep the question title, reply target,
anchor and a bounded excerpt of the user's own words. Long excerpts show
both ends with an ellipsis. They use sentence boundaries when space permits,
so a negation at the start of a sentence can stay with its subject.
An omitted passage or a cut within a very long sentence can still lose
information. The original message remains available in the event ledger.

Profile summaries, recommendation copy and both speculation tasks exclude
user-rejected hypotheses before applying a positive-context window. A
verdict-only rejection therefore changes the evaluation digest when the
claim was visible. Removing an already excluded row does not trigger a
second request. Historical cognition and settlement inputs still have
access to the original verdicts.

Ordinary portrait generation and compact awareness with confusions use
`summarize_interest_times` for the selected preference block. It renders
local ISO timestamps with six fractional digits at second precision in
`interests[].first_seen`, `last_seen` and `last_evidence_at`. It keeps the
original strings if distinct local values share a second anywhere in the
list. Offsets, event provenance, user quotes and storage keep their precision.
Preference extraction retains its original text because a shorter snapshot
can change the choice between independent batches and a full-profile request.

Portrait generation (`soul.profile_build`) reads the named
`build_profile_rebuild_preference`, `build_profile_rebuild_awareness` and
`build_profile_rebuild_insights` views. The latest 30 nonempty observations
exclude event-link bookkeeping. The latest 20 non-rejected hypotheses and
latest 20 confirmed or validated hypotheses form a chronological union.
All explicit confirmations remain available separately. Creator inventories
and stale initialization drafts are excluded. `build_portrait_history_view`
keeps one context per sampled event and the titles for exact quotation.
For regular portraits, structured content feedback supplies the action when
the source only has a generic prefix. Withdrawn and discounted actions keep
separate markers. The title-only route filters these before sampling.
A remaining dislike also removes older titles for the same platform and
content ID from the free portrait. An explicit later like can restore them.
Use trusted source times or the order of local feedback rows. Retain user
statements and never match by title alone.
When fewer than half of eligible rows have action times, the first 100
rows can yield passive views to later explicit actions within the existing
40-slot reserve. Repeats require matching platform and content ID. The
sample stays in arrival order without assigning times to undated actions.
With enough source times, each period keeps its quota. A repeated passive
view can yield to an equal-weight record within that period. Evidence is
tracked by input position, including separate occurrences of one object.
The persisted evidence and the 8/6 display windows retain their provenance.

Analysis rules v2 distinguish feedback direction and retractions and
exclude controls without content. The receipt is independent of the
profile schema. Only a completed full build advances the global version.
An older profile stays usable until the user chooses to rebuild it.

The free portrait route skips the request when all three sources are empty
after filtering. It keeps the same tentative snapshot and evidence links.
A user statement or confirmation alone still goes to the model. A request
with titles still requires valid information preferences tied to those titles.
With titles alone, a complete cited choice can support local projection even
if the model leaves out its portrait. The parser discards unfinished records
and repeated keys before validating each choice. A partial index cannot cite
a different title. Keep the full portrait requirement for regular builds and
for free requests containing statements or confirmations.
Both free portrait modes keep each source number and its original title
on one line. Repeated titles keep their own positions. Confirmations and
statements remain separate lists with all user whitespace preserved.

A bare search-button click on the Douyin home or featured page carries
the page title. Preference and portrait inputs skip this UI record, keeping
actual searches, content targets, measured clicks and explicit feedback.

In preference and awareness inputs, only raw members of a creator inventory
collapse into one row. Live follows on the same platform and previously
summarized inventories keep their own place in the batch.

Awareness counts eligible behavior for early runs. A dislike or a comment
with text can still trigger a run after a burst of navigation. The cycle
reads up to 900 raw events, filters out controls and profile verdicts, then
processes new evidence in event ID order. It saves progress per successful
batch. A window with only controls advances without an awareness request.

If the free provider rejects oversized awareness input, the first batch
can omit already processed history. A remaining oversized batch splits
in ledger order. Each part keeps its own citation scope and checkpoint.
A single failed event stays pending. Output limits and throttling stop the pass.

For free awareness with confusions, `compact-v1` uses the same event
projection for read-only history and current evidence. It strips historical
event IDs before rendering and preserves interaction dates and retractions.
Plain awareness and the legacy view retain their previous history encoding.

Jev 完整评估先按候选选择不依赖同行的视图，再由具名
`build_shared_evaluation_profiles()` 将相同负偏好/风格/场景因子化到共享 `profile`；
多候选时，每条候选都已选中且完全相同的整字段也可共享一次。
共享块叠加目标 `candidate_profiles.cN` 精确还原其原始选择，字段缺失/不同则留在本候选，
不借用其它候选的正偏好。逻辑视图不因合批改变，仅 wire 去重。

| Surface | Trigger cadence | View / serializer | Fields (caps) | Portrait? | LLM? |
| --- | --- | --- | --- | --- | --- |
| Recommendation evaluation / expression | Per candidate or copy batch (discovery + serve) | `compact_content_prompt_profile_summary(build_profile_summary(...))` in `recommendation/engine.py`. Expression renders the same layers as canonical compact JSON. Live copy shares identical top-five interests across a batch and preserves differing rankings in each item’s `related_interests`. Evaluation keeps its existing layout. | compact (20 core / 48 interests / 32 domains × 16 specifics / 12 recent; dislikes keep `build_profile_summary`'s 128 cap with manual dislikes first) | No | Yes |
| Director planning / pair decisions | Opt-in generation or rolling preplan | `build_profile_catalog` + `select_profile_context` by intent and shortlist; no core-memory injection | Budgeted slow/fast projections, explicit negatives uncut. Full source digest controls plan freshness; actual projections bind request identity. Latest 3 experienced screens + semantic actions/ACKs remain separate, not inferred interests | No | Yes (Agent and/or typed decision) |
| Discovery evaluation | Per candidate batch | `_evaluation_profile_summary` = `compact_evaluation_profile_summary(build_profile_summary(...))` — `discovery/engine.py:1874`; applied `discovery/engine.py:823` | compact | No | Yes |
| Jev discovery semantic filter | Opt-in candidate wave, independently of director strategy | `compact_content_prompt_profile_summary(build_profile_summary(...))` — `discovery/semantic_filter.py` | Same compact view; complete dislikes retained; oversize request fails open at the 24,000-byte engineering cap rather than truncating negative evidence | No | Yes (typed decision, not chat) |
| Jev full candidate evaluator | Selected instead of full LLM evaluation; single, batch and legacy recovery | Local `build_profile_catalog` → per-candidate `select_profile_context`; `candidate_profiles.cN` | Selected-model dual byte guards; mandatory baseline plus optional-interest allowance, borrowing actual room before reducing whole-source excerpts. Never silently erase all positive interests from a nonempty catalog. Independent of batch peers; irreducible input refusal is typed and parked until context changes, not transient missing. Full source/policy/budget identities prevent stale cache | No | Yes (typed decision; no generative fallback) |
| Jev settings draft probe | Explicit user click only | `build_profile_catalog` of a fixed synthetic `SoulProfile` — `api/jev_probe.py` | One synthetic interest and candidate, full 8 questions, current selected-model dual guards. Does not load the real user profile, save settings or create pool records | No | Yes (one native HTTP attempt; no chat fallback) |
| Discovery evaluation digest (cache key) | Per candidate batch | `_evaluation_profile_digest` — `discovery/engine.py:1862`; used `discovery/engine.py:1542`, `:2119` | digest over the compact prompt-visible slice | No | No (cache key) |
| Search keyword generation | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/search.py` | query-trimmed | No | Yes |
| Explore domain generation | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/explore.py` | query-trimmed | No | Yes |
| Keyword planner | Per planning batch | `build_query_generation_profile_summary` — `runtime/keyword_planner.py` | query-trimmed | No | Yes |
| Bilibili extension search fallback | Per producer run | `build_query_generation_profile_summary` — `runtime/bilibili_producer.py` | query-trimmed | No | Yes |
| Douyin direct keyword gen | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/douyin_direct.py` | query-trimmed | No | Yes |
| YouTube keyword gen | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/youtube.py` | query-trimmed | No | Yes |
| TikTok keyword and tag generation | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/tiktok.py` | query-trimmed | No | Yes |
| X keyword gen | Per discovery cycle | `build_query_generation_profile_summary` — `discovery/strategies/x.py` | query-trimmed | No | Yes |
| Xiaohongshu keyword gen | Per discovery cycle | `build_query_generation_profile_summary` — `sources/xhs_keyword_gen.py` | query-trimmed | No | Yes |
| Pool snapshot / diagnostics | On snapshot | `build_profile_summary` — `discovery/pool_snapshot.py:114` | full dict | No | No |
| Speculative interest generation | 12h speculation | `profile_views.speculation(profile)` — `soul/speculator.py` (slot count and exclusions follow the profile) | string, portrait excluded | No | Yes |
| Avoidance speculation | 12h speculation | `profile_views.speculation(profile)` — `soul/avoidance_speculator.py` (keeps the `{}` fallback for non-object profiles and sends source quotas once) | string, portrait excluded | No | Yes |
| Page extractor | Per fetched page | none — profile not read; `inject_core_memory=False` — `sources/llm_extractor.py:85` | (none) | No | Yes |
| Chat (Socratic dialogue) | Per chat turn | `chat_core_memory` via `render_core_memory_blocks` → `complete_with_core_memory` — `llm/service.py` | effective core memory, split: system = portrait + 核心特质/价值观/深层需求/MBTI + 偏好摘要 (stable); user = 近期观察 + 当前洞察 (volatile) | Yes | Yes |
| Consolidator judge | 12h consolidation | `inject_core_memory=False` (opt-out) — `soul/consolidator.py:814` | none (judges cluster payload only) | No | Yes |
| Layer updaters (×3) | On profile update | `inject_core_memory=True` (intentional) — `soul/layer_updaters.py:324`, `:423`, `:538` | core memory (kept: connects evidence to user context) | Yes | Yes |
| Category migration | On migration | `inject_core_memory=False` (opt-out) — `soul/category_migration.py:145` | none (pure taxonomy mapping) | No | Yes |
| Pool purge (dislike match) | On new dislike | `inject_core_memory=False` (opt-out) — `soul/pool_purge.py:201` | none (judges dislike-vs-candidate payload only) | No | Yes |
| Dialogue-insight analyzer | Post-chat | `inject_core_memory=False` (opt-out) — `soul/dialogue_insight_analyzer.py:70` | core memory already in user prompt (injection was a duplicate) | Yes (user prompt) | Yes |
| Preference analysis (`soul.preference*`) | Init, event chunk, or feedback batch | `build_preference_analysis_prompt(..., input_view=...)`; `compact-v1` uses `CognitionEventViewV1` + `CognitionProfileViewV1.stable_preference` | Event count/order and semantic evidence preserved; profile/event bookkeeping removed; awareness/insight context remains uncapped when supplied | No (no soul snapshot supplied) | Yes |
| Plain awareness (`soul.awareness`) | Legacy direct awareness analysis | `build_awareness_prompt(..., input_view="legacy")` in production; compact seam exists only for controlled replay | Legacy soul with exact preference mirrors removed, full preference and events | Yes (historical full soul) | Yes |
| Awareness with confusions (`soul.awareness_confusions`) | Production cognition cycle | `build_awareness_with_confusions_prompt(..., input_view=awareness_prompt_view)`; default `compact-v1` after the 2026-08-06 SenseTime task gate | Stable soul → stable preference → prior volatile cognition → current projected event batch. Stable sections use compact sorted JSON. Keep one record per line in arrays, without semantic caps. | Yes (historical full soul) | Yes |
| Insight (`soul.insight`) | Cognition cycle | `build_insight_prompt(..., input_view=insight_prompt_view)`; default `legacy` because the compact arm failed its task gate | Both views serialize sorted soul and preference data first, then one prior hypothesis or new note per line. Each view keeps its own fields, including all selected user verdicts | Yes (historical full soul) | Yes |
| Probe sentiment judge | Per probe reply | `inject_core_memory=True` (intentional) — `api/app.py:6244` | core memory (kept: chat-adjacent tone reading) | Yes | Yes |
| Related-chain seed | Per discovery cycle | direct read `favorite_up_users[:1]` — `discovery/strategies/related_chain.py:392` | favorite UPs only | No | No |
| `/api/profile-summary` (UI) | On request | direct read — `api/app.py:3990` | full profile incl. portrait | Yes | No |
| Agent Bridge `get_profile` | On request | `ProfileResponse` — `integrations/openclaw/operations.py:get_profile` | portrait + 5 traits / 5 needs / 5 interests | Yes (external) | No |
| Delight scoring | Per candidate | embeddings only — `recommendation/delight.py` (no LLM profile prompt; spec D8) | (embedding vectors) | No | No |

Bilibili search and explore, extension fallback and the merged planner preserve
the query view and each distinct history term. The planner sends exact repeats
once per platform, newest first. Its cache uses the same history and nonempty
platform hints as the request. Query JSON omits indentation. The planner also
uses the compact profile layer cache. Generation limits live after
the profile so a change in demand does not disturb the stable profile prefix.

## Portrait boundary (invariant)

`personality_portrait` is prohibited from content-pipeline prompt serializers.
It remains intentional on these established surfaces:

- **Chat core memory** (`render_core_memory_prompt` → `complete_with_core_memory`).
- **Cognition awareness/insight** — their legacy prompts already consumed the
  complete soul snapshot; `CognitionProfileViewV1.stable_soul` preserves the
  portrait so compact-v1 does not silently change interpretation. Preference
  compact does not receive a soul snapshot.
- **Agent Bridge external `ProfileResponse`** (`operations.py:get_profile`) — plus UI
  (`/api/profile-summary`) and eval personas, which are out of the profile-views
  scope but keep the portrait by design.

Every content-pipeline serializer (`build_profile_summary`,
`compact_content_prompt_profile_summary`,
`build_query_generation_profile_summary`, the `speculation` view →
`to_llm_context(include_portrait=False)`) MUST exclude it. Enforced by
`tests/test_profile_views_guards.py`.

## Maintenance-caller injection audit (Task 8)

Per-caller decision for the eight `complete_structured_task` /
`complete_with_core_memory` sites that inherited the default core-memory
injection. **Opt-out** = added `inject_core_memory=False`; **keep** = documented
in-code as intentionally core-memory-bearing.

| Call site | Decision | Reason |
| --- | --- | --- |
| `soul/consolidator.py:814` | opt-out | Merge/keep judged purely from the interest-label cluster payload; portrait irrelevant to whether two labels denote the same interest. |
| `soul/layer_updaters.py:324` (role) | keep | Role-layer self-update; injected "who the user is" context helps connect new evidence to the user's life stage. |
| `soul/layer_updaters.py:423` (values) | keep | Values-layer delta; core context legitimately informs whether a value should be added/removed (author-curated 用户背景 confirms the intent). |
| `soul/layer_updaters.py:538` (core) | keep | Deepest core layer under strongest diff protection; core context helps weigh whether evidence justifies a change. |
| `soul/category_migration.py:145` | opt-out | Pure taxonomy canonicalization of category labels; no user-specific judgment. |
| `soul/pool_purge.py:201` | opt-out | Dislike-match judgment fully specified by the user prompt (new dislikes + all dislikes + candidates). |
| `soul/dialogue_insight_analyzer.py:70` | opt-out | The prompt already serializes `structured_core_memory` into the user message; injection was an exact duplicate. Model still sees core memory via the explicit param. |
| `api/app.py:6244` (probe sentiment) | keep | Chat-adjacent sentiment classification; reading tone in the user's own context is desirable. |

Guarded by `tests/test_maintenance_injection_audit.py` (pool purge + dialogue
insight), `tests/test_profile_consolidator.py::test_consolidation_judge_opts_out_of_core_memory_injection`,
and `tests/test_category_migration.py::test_category_mapping_opts_out_of_core_memory_injection`.
