"""Replay synthetic requests through the application with an in-process model.

Run with `python -m scripts.benchmark_token_inputs`. The default counter needs
no tokenizer or network. Optional tiktoken encodings may download vocabulary
files on first use. The totals include each synthetic reply and retry. An
input-only call measures an embedding or just a prompt; its output is not
estimated. Provider overhead, hidden reasoning and billing are out of scope.
Measure a different revision by putting its src directory first on PYTHONPATH.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import re
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing, redirect_stdout
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

from openbiliclaw.discovery.engine import ContentDiscoveryEngine, DiscoveredContent
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.embedding import EmbeddingService
from openbiliclaw.llm.prompts import (
    build_explore_domains_prompt,
    build_search_queries_prompt,
    content_evaluation_clock,
)
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.awareness_analyzer import AwarenessAnalyzer
from openbiliclaw.soul.engine import SoulEngine
from openbiliclaw.soul.insight_analyzer import InsightAnalyzer
from openbiliclaw.soul.profile import (
    AwarenessNote,
    InsightHypothesis,
    InterestTag,
    PreferenceLayer,
    SoulProfile,
)
from openbiliclaw.soul.profile_builder import ProfileBuilder
from openbiliclaw.soul.profile_views import build_query_generation_profile_summary
from openbiliclaw.storage.database import Database

_TokenCounter = Callable[[str], int]
_Report = dict[str, dict[str, Any]]
_TOPICS = ("立交桥", "月食", "山地骑行", "古典音乐", "街头人像")
_UNKNOWN_TIME = {
    "temporal_class": "unknown",
    "temporal_confidence": 0.0,
    "temporal_reason": "",
    "temporal_validity_mode": "none",
    "temporal_valid_until": "",
    "temporal_scope": "none",
    "temporal_evidence": "",
    "temporal_state": "unknown",
}


def _section(user: str, tag: str) -> Any:
    return json.loads(user.split(f"<{tag}>", 1)[1].split(f"</{tag}>", 1)[0])


@dataclass(frozen=True)
class _RetryCase:
    """Simulate a capacity limit, persistent failure or a damaged first reply."""

    size: int = 16
    bad_prefix: int = 0
    capacity: int = 16
    fault: Literal[
        "",
        "syntax",
        "truncated",
        "comma",
        "duplicate_score",
        "keyed_cut",
        "keyed_syntax",
        "wrapped_map",
    ] = ""
    position: int | None = None
    shuffled: bool = False

    def rejects(self, rows: list[dict[str, Any]]) -> bool:
        bad_titles = {f"样本{i}" for i in range(self.bad_prefix)}
        return len(rows) > self.capacity or any(row["title"] in bad_titles for row in rows)

    def damaged_reply(self, results: list[dict[str, object] | None]) -> str:
        """Exercise list and ID-keyed replies using the same result rows."""
        cut = self.fault in {"truncated", "keyed_cut"}
        position = self.position if self.position is not None else (len(results) - 1 if cut else 2)
        if self.shuffled:
            results = results.copy()
            random.Random(1227 + position).shuffle(results)
        if cut:
            results = results[: position + 1]
        encoded = [json.dumps(row, ensure_ascii=False) for row in results]
        if self.fault in {"keyed_cut", "keyed_syntax", "wrapped_map"}:
            members = []
            for row in results:
                assert row is not None
                name = "id" if "id" in row else "bvid"
                value = {k: v for k, v in row.items() if k != name}
                members.append(json.dumps(row[name]) + ":" + json.dumps(value, ensure_ascii=False))
            if self.fault == "keyed_cut":
                members[-1] = members[-1].split('"score":', 1)[0] + '"score":0'
                return "{" + ",".join(members)
            if self.fault == "keyed_syntax":
                members[position] = members[position].split('"reason":', 1)[0] + '"reason":}'
                return "{" + ",".join(members) + "}"
            return '{"data":{"scores":{' + ",".join(members) + "}}}"
        if self.fault == "truncated":
            encoded[-1] = encoded[-1].split('"reason":', 1)[0] + '"reason":"未完成'
            return '{"results":[' + ",".join(encoded)
        if self.fault == "syntax":
            encoded[position] = encoded[position].split('"reason":', 1)[0] + '"reason":}'
        elif self.fault == "comma":
            encoded[position] = encoded[position][:-1] + ",}"
        elif self.fault == "duplicate_score":
            encoded[position] = encoded[position][:-1] + ',"score":0.11}'
        return '{"results":[' + ",".join(encoded) + "]}"


class _Recorder:
    """Measure each request and its synthetic reply, including damaged replies."""

    def __init__(self, count_tokens: _TokenCounter | None, retry: _RetryCase | None = None) -> None:
        self.count_tokens = count_tokens
        self.retry = retry
        self.report: _Report = {}
        self.scope = ""

    def record(self, case: str, text: str) -> dict[str, Any]:
        stats = self.report.setdefault(
            case,
            {
                "calls": 0,
                "input_chars": 0,
                "input_bytes": 0,
                "scripted_replies": 0,
                "scripted_output_chars": 0,
                "scripted_output_bytes": 0,
            },
        )
        stats["calls"] += 1
        stats["input_chars"] += len(text)
        stats["input_bytes"] += len(text.encode())
        if self.count_tokens is not None:
            stats["input_tokens"] = stats.get("input_tokens", 0) + self.count_tokens(text)
            stats.setdefault("scripted_output_tokens", 0)
            stats["measured_total_tokens"] = stats["input_tokens"] + stats["scripted_output_tokens"]
        return stats

    def reply(self, stats: dict[str, Any], content: str) -> LLMResponse:
        """Count the raw reply before parsing or recovery, separately from its input."""
        stats["scripted_replies"] += 1
        stats["scripted_output_chars"] += len(content)
        stats["scripted_output_bytes"] += len(content.encode())
        if self.count_tokens is not None:
            tokens = self.count_tokens(content)
            stats["scripted_output_tokens"] += tokens
            stats["measured_total_tokens"] += tokens
        return LLMResponse(content=content, provider="test")

    @staticmethod
    def _classification(title: str) -> dict[str, str]:
        return {}

    async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> LLMResponse:
        stats = self.record(self.scope, "".join(row["content"] for row in messages))
        active = _section(messages[-1]["content"], "active_list")
        stats["settlement_targets"] = len(active.get("insights", []))
        return self.reply(stats, '{"candidates":[],"settles":[]}')

    async def complete_structured_task(
        self, *, system_instruction: str, user_input: str, caller: str = "", **kwargs: Any
    ) -> LLMResponse:
        if caller == "soul.awareness_confusions":
            return self._awareness(system_instruction, user_input)
        if caller == "soul.insight":
            return self._insight(system_instruction, user_input)
        case = {
            "soul.profile_build": "portrait",
            "discovery.evaluate_batch": "partial_evaluation",
            "recommendation.write_expression": "pool_copy",
            "recommendation.expression": "live_copy",
        }[caller]
        stats = self.record(case, system_instruction + user_input)
        data: object
        if case == "portrait":
            notes = _section(user_input, "recent_awareness")
            confirmed = _section(user_input, "history_summary")["confirmed_self_descriptions"]
            stats.update(
                recent_notes=len(notes),
                latest_preserved=notes[-1]["observation"].endswith("159"),
                confirmed_preserved=len(set(confirmed) & {f"假设{i}" for i in range(24)}),
                rejected_in_prompt="已否定的假设" in user_input,
            )
            data = {
                "personality_portrait": "你最近经常比较不同视角下的城市建筑，也会留意拍摄地点与用光之间的关系。",
                "core_traits": ["细致"],
                "cognitive_style": ["比较"],
                "motivational_drivers": [],
                "deep_needs": [],
                "values": [],
                "life_stage": "",
                "current_phase": "观察记录",
            }
        elif case == "partial_evaluation":
            payload = _section(user_input, "content_batch")
            rows = payload["items"] if isinstance(payload, dict) else payload
            stats.setdefault("batch_sizes", []).append(len(rows))
            if self.retry and self.retry.rejects(rows):
                return self.reply(stats, "unparseable")
            key = "id" if "id" in rows[0] else "bvid"
            results: list[dict[str, object] | None] = [
                None
                if self.retry is None and stats["calls"] == 1 and row["title"] == "样本2"
                else {
                    key: row[key],
                    "score": 0.8,
                    "reason": row["title"],
                    **self._classification(row["title"]),
                    **_UNKNOWN_TIME,
                }
                for row in reversed(rows)
            ]
            if self.retry and self.retry.fault and stats["calls"] == 1:
                return self.reply(stats, self.retry.damaged_reply(results))
            data = {"results": results}
        else:
            data = self._copy(user_input, stats, case)
        return self.reply(stats, json.dumps(data, ensure_ascii=False))

    def _insight(self, system: str, user: str) -> LLMResponse:
        stats = self.record(self.scope, system + user)
        blocks = {
            tag: _section(user, tag)
            for tag in (
                "soul_profile",
                "preference_summary",
                "existing_hypotheses",
                "awareness_notes",
            )
        }
        canonical = json.dumps(blocks, ensure_ascii=False, sort_keys=True)
        notes = blocks["awareness_notes"]
        existing = blocks["existing_hypotheses"]
        stats.update(
            data_sha256=hashlib.sha256(canonical.encode()).hexdigest(),
            system_sha256=hashlib.sha256(system.encode()).hexdigest(),
            notes=len(notes),
            hypotheses=len(existing),
            rejected=sum(row.get("user_verdict") == "rejected" for row in existing),
            confirmed=sum(row.get("user_verdict") == "confirmed" for row in existing),
        )
        evidence = [notes[-1]["observation"]]
        result = [
            {"hypothesis": "用户可能关注摄影的实际操作", "evidence": evidence, "confidence": 0.6}
        ]
        return self.reply(stats, json.dumps(result))

    def _awareness(self, system: str, user: str) -> LLMResponse:
        stats = self.record(self.scope, system + user)
        blocks = {
            tag: _section(user, tag)
            for tag in (
                "soul_profile",
                "preference_summary",
                "recent_awareness",
                "active_insights",
                "existing_confusions",
                "recent_events",
            )
        }
        events = blocks["recent_events"]
        preference = blocks["preference_summary"]
        negatives = [
            item["id"] for item in events if item.get("inferred_satisfaction") == "negative"
        ]
        canonical = json.dumps([system, blocks], ensure_ascii=False, sort_keys=True)
        stats.update(
            semantic_sha256=hashlib.sha256(canonical.encode()).hexdigest(),
            interests=len(preference["interests"]),
            authors=len(preference["favorite_up_users"]),
            dislikes=len(preference["disliked_topics"]),
            events=len(events),
            ordered_ids=[event["id"] for event in events] == list(range(101, 101 + len(events))),
            negatives=len(negatives),
            retracted=sum("(已撤销)" in item.get("context", "") for item in events),
        )
        note = {"observation": "用户对夸张标题给了负反馈。", "source_event_ids": negatives}
        return self.reply(stats, json.dumps({"notes": [note], "confusions": []}))

    @staticmethod
    def _copy(user: str, stats: dict[str, Any], case: str) -> object:
        def pair(row: dict[str, str]) -> dict[str, str]:
            return {"expression": case + row["title"], "topic_label": row["title"]}

        if "<content_batch>" not in user:
            return pair(_section(user, "content_summary"))
        rows = _section(user, "content_batch")
        common = user.split("<source_platform>")[1].split("</source_platform>")[0].strip()
        stats["body_repeats"] = sum(
            bool(row.get("description")) and row.get("body_text", "").startswith(row["description"])
            for row in rows
        )
        stats["wrong_platforms"] = sum(
            row.get("source_platform", common) != _platform(_TOPICS.index(row["title"]))
            for row in rows
        )
        return [{"bvid": row["bvid"], **pair(row)} for row in reversed(rows)]


def _platform(index: int) -> str:
    return "zhihu" if index % 2 else "bilibili"


async def _exercise_memory(recorder: _Recorder, root: Path) -> None:
    notes = [
        {
            "observation": f"比较不同视角下的立交桥，记录取景位置{i}",
            "note_id": f"n{i}",
            "source_event_ids": list(range(i, i + 50)),
        }
        for i in range(160)
    ]
    insights = [
        {"hypothesis": f"假设{i}", "user_verdict": "confirmed" if i < 24 else ""} for i in range(95)
    ] + [{"hypothesis": "已否定的假设", "user_verdict": "rejected"}]
    await ProfileBuilder(recorder).build(
        history=[], preference={}, awareness_notes=notes, active_insights=insights
    )
    memory = MemoryManager(root / "memory")
    memory.initialize()
    memory.get_layer("insight").data["hypotheses"] = insights
    memory.get_layer("awareness").data["notes"] = notes
    # Exercise only the direct completion path. Do not construct a provider
    # registry or implement alternate routing on this recording test double.
    soul = SoulEngine(llm=recorder, memory=memory)  # type: ignore[arg-type]
    for scope in ("chat", "probe"):
        recorder.scope = scope
        await soul.learn_from_dialogue(
            user_message="我会留意具体的操作示例。",
            assistant_reply="明白。",
            session="popup",
            scope=scope,
        )


async def _exercise_copy(recorder: _Recorder, root: Path, profile: SoulProfile) -> None:
    db = Database(root / "benchmark.db")
    db.initialize()
    try:
        engine = RecommendationEngine(database=db, llm=recorder)
        cards = []
        for i, topic in enumerate(_TOPICS):
            source = _platform(i)
            key = f"zhihu:{i}" if source == "zhihu" else f"BVdemo{i}"
            body = f"{topic}的主题片段，列出地点与背景。" * 15
            fields: dict[str, Any] = {
                "title": topic,
                "description": body[:100],
                "body_text": body,
                "source_platform": source,
                "style_key": "hands_on",
                "topic_group": topic,
                "relevance_score": 0.95,
            }
            cards.append(DiscoveredContent(bvid=key, **fields))
            db.cache_content(key, source=source + "-task", **fields, **_UNKNOWN_TIME)
        await engine._precompute_batch(cards, profile)
        recorder.report["pool_copy"]["correct_cards"] = sum(
            card.pool_expression == "pool_copy" + card.title and card.pool_topic_label == card.title
            for card in cards
        )
        result = await engine.serve(profile, expression_mode="realtime", limit=len(cards))
        recorder.report["live_copy"]["correct_cards"] = sum(
            rec.expression == "live_copy" + rec.content.title
            and rec.topic_label == rec.content.title
            for rec in result
        )
    finally:
        db.close()


def _query_profile() -> SoulProfile:
    return SoulProfile(
        core_traits=["好奇", "细致"],
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name=f"{topic}专题{i}", category=topic, weight=0.9 - 0.01 * i)
                for i in range(12)
                for topic in _TOPICS
            ],
            disliked_topics=["理财荐股"],
        ),
    )


class _PlatformQueryProbe:
    """Record the actual profile and collect the queries sent to a fake search client."""

    def __init__(
        self, recorder: _Recorder, case: str, field: str, reply: tuple[str, ...] | None
    ) -> None:
        self.reply = reply
        self.recorder = recorder
        self.case = case
        self.field = field
        self.terms: list[str] = []

    async def complete_structured_task(
        self, *, system_instruction: str, user_input: str, **kwargs: Any
    ) -> LLMResponse:
        stats = self.recorder.record(self.case, system_instruction + user_input)
        if user_input.startswith("<profile_summary>"):
            summary = _section(user_input, "profile_summary")
            match = re.search(r"输出\s*(\d+)\s*个", user_input.rsplit("</profile_summary>", 1)[1])
            requested = int(match[1]) if match else None
        else:
            envelope = json.loads(user_input)
            summary = envelope["profile"]
            requested = envelope[f"max_{self.field}"]
        canonical = json.dumps(summary, sort_keys=True, ensure_ascii=False)
        stats.update(
            requested=requested,
            system_sha256=hashlib.sha256(system_instruction.encode()).hexdigest(),
            profile_sha256=hashlib.sha256(canonical.encode()).hexdigest(),
            interests=len(summary["interests"]),
            dislike_preserved="理财荐股" in summary["disliked_topics"],
        )
        payload = {self.field: self.reply} if self.reply is not None else {}
        return self.recorder.reply(stats, json.dumps(payload))

    async def search(self, word: str, **kwargs: object) -> list[Any]:
        self.terms.append(word)
        return []

    search_videos = search
    get_tag_videos = search
    search_aweme = search


_QUERY_SOURCES = ("xhs", "x", "douyin", "youtube", "tiktok", "tiktok_tag")


async def _dispatch_platform_queries(
    recorder: _Recorder,
    source: str,
    profile: SoulProfile,
    case: str,
    count: int,
    reply: tuple[str, ...] | None,
) -> list[str]:
    """Collect the words that reach the platform boundary with a fixed model reply."""
    from openbiliclaw.discovery.strategies.douyin_direct import DouyinDirectStrategy
    from openbiliclaw.discovery.strategies.tiktok import TiktokSearchStrategy, TiktokTagStrategy
    from openbiliclaw.discovery.strategies.x import XSearchStrategy
    from openbiliclaw.discovery.strategies.youtube import YoutubeSearchStrategy
    from openbiliclaw.sources.xhs_keyword_gen import generate_xhs_keywords

    field = {"youtube": "queries", "tiktok_tag": "tags"}.get(source, "keywords")
    probe = _PlatformQueryProbe(recorder, case, field, reply)
    # Strategies have different client protocols. The probe implements
    # just the provider and search methods used in these automatic paths.
    client: Any = probe
    if source == "xhs":
        return await generate_xhs_keywords(client, profile, count=count)
    strategy: Any
    if source == "x":
        strategy = XSearchStrategy(client, client, keywords_per_run=count)
    elif source == "douyin":
        strategy = DouyinDirectStrategy(client, client, sources=("search",), keywords_per_run=count)
    elif source == "youtube":
        strategy = YoutubeSearchStrategy(client, client, queries_per_run=count)
    elif source == "tiktok":
        strategy = TiktokSearchStrategy(client, client, keywords_per_run=count)
    elif source == "tiktok_tag":
        strategy = TiktokTagStrategy(client, client, tags_per_run=count)
    else:
        raise ValueError(f"Unknown synthetic source {source}")
    await strategy.discover(profile)
    return probe.terms


async def run_platform_query_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Exercise six independent query paths at two budgets, without network or user data."""
    recorder = _Recorder(count_tokens)
    profile = _query_profile()
    for source in _QUERY_SOURCES:
        for count in (1, 4):
            case = f"{source}_{count}"
            terms = await _dispatch_platform_queries(
                recorder, source, profile, case, count, _TOPICS
            )
            recorder.report[case].update(
                dispatched=len(terms),
                terms_preserved=terms == list(_TOPICS[:count]),
            )
    return recorder.report


async def run_search_quality_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Replay independently labeled alternatives, exclusions and new search directions."""
    recorder = _Recorder(count_tokens)
    profile = SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag("鸟类迁徙", "自然", weight=0.9),
                InterestTag("苔藓种植", "自然", weight=0.8),
                InterestTag("暗房冲洗", "摄影", weight=0.7),
            ],
            disliked_topics=["科普", "课程营销", "理财荐股"],
        )
    )
    # Labels are fixture facts. Do not grade the production matcher with itself.
    named = {"鸟类迁徙", "苔藓种植", "暗房冲洗"}
    new = {"出海观星", "天文科普"}
    conflicts = {"课程营销合集", "科普"}
    fixtures = (
        ("specific", ("自然", "鸟类迁徙", "暗房冲洗"), ("苔藓种植", "鸟类迁徙", "暗房冲洗")),
        ("ambiguous", ("自然", "暗房冲洗"), ("自然", "暗房冲洗")),
        ("explore", ("自然", "鸟类迁徙", "出海观星"), ("自然", "鸟类迁徙", "出海观星")),
        (
            "avoid",
            ("科普", "课程营销合集", "天文科普", "暗房冲洗", "鸟类迁徙"),
            ("天文科普", "暗房冲洗", "鸟类迁徙"),
        ),
        ("limited", ("课程营销合集", "科普", "出海观星"), ("出海观星", "课程营销合集", "科普")),
        ("fallback", None, ("鸟类迁徙", "苔藓种植")),
        ("empty", (), ("鸟类迁徙", "苔藓种植")),
    )
    for source in _QUERY_SOURCES:
        for name, reply, expected in fixtures:
            case = f"{source}_{name}"
            terms = await _dispatch_platform_queries(
                recorder, source, profile, case, len(expected), reply
            )
            # These sources honor an explicitly empty array. A missing
            # field is a malformed response and uses the fallback on all six.
            decline = name == "empty" and source in {"youtube", "tiktok", "tiktok_tag"}
            distinct = set(terms)
            recorder.report[case].update(
                dispatched=len(terms),
                expected_order=tuple(terms) == (() if decline else expected),
                duplicates=len(terms) - len(distinct),
                named_interests=len(distinct & named),
                new_directions=len(distinct & new),
                conflicts=sum(term in conflicts for term in terms),
                first_conflict=bool(terms and terms[0] in conflicts),
            )
    return recorder.report


class _EmbeddingProbe:
    """Count normalized inputs reaching the provider and encode a few test facts."""

    cues = ("立交桥", "月食", "骑行", "木管", "逆光", "发音练习")

    def __init__(self, recorder: _Recorder) -> None:
        self.recorder = recorder
        self.calls = 0

    async def embed(self, text: str, *, model: str = "") -> list[float]:
        if self.recorder.scope:
            self.calls += 1
            self.recorder.record(self.recorder.scope, text)
        return [float(cue in text) for cue in self.cues]


async def run_content_embedding_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Replay discovery, both warmers and cache-only serving with fictional cards."""
    examples = [
        ("立交桥设计", "立交桥设计", "", 0),
        ("立交桥设计", "", "", 0),
        ("月食观测", "", "月食观测", 1),
        ("山地骑行路线", "山地骑行路线", "山地骑行路线", 2),
        ("古典音乐赏析", "木管的音色", "", 3),
        ("街头人像", "街头人像", "逆光时如何曝光", 4),
        ("外语发音", "发音练习", "发音练习", 5),
        ("", "", "", None),
    ]
    cards = [
        DiscoveredContent(bvid=f"BVprobe{i}", title=title, description=desc, body_text=body)
        for i, (title, desc, body, _) in enumerate(examples)
    ]
    recorder = _Recorder(count_tokens)
    for case, legacy_indices in (("cold", ()), ("partial", (2,)), ("legacy", (0, 2, 3))):
        probe = _EmbeddingProbe(recorder)
        service = EmbeddingService(probe, model="synthetic")
        recorder.scope = ""
        for index in legacy_indices:
            title = cards[index].title
            await service.embed(f"{title} {title}")

        recorder.scope = case
        discovery = ContentDiscoveryEngine(llm_service=None, embedding_service=service)
        engine = RecommendationEngine(
            llm=recorder, database=Database(":memory:"), embedding_service=service
        )

        initial = await engine._fetch_candidate_embeddings(cards)
        reads = probe.calls
        await discovery._warm_mmr_embeddings(cards)
        after_discovery = probe.calls
        warmed = await engine.warm_mmr_embeddings(cards)
        before_read = probe.calls
        vectors = await engine._fetch_candidate_embeddings(cards)
        matching = sum(
            vectors.get(card.scoring_key)
            == [float(i == cue) for i in range(len(_EmbeddingProbe.cues))]
            for card, (*_, cue) in zip(cards, examples, strict=True)
            if cue is not None
        )
        recorder.report[case].update(
            cards=len(cards),
            initial_hits=len(initial),
            final_hits=len(vectors),
            warmed=warmed,
            matching_vectors=matching,
            calls_after_discovery=probe.calls - after_discovery,
            read_only_calls=reads + probe.calls - before_read,
        )
    return recorder.report


async def run_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Measure model-bound text and structural correctness on fixed synthetic inputs."""
    recorder = _Recorder(count_tokens)
    profile = _query_profile()
    with tempfile.TemporaryDirectory() as tmp:
        await _exercise_memory(recorder, Path(tmp))
        await _exercise_copy(recorder, Path(tmp), profile)
    summary = build_query_generation_profile_summary(profile)
    for case, builder in (
        ("search", build_search_queries_prompt),
        ("explore", build_explore_domains_prompt),
    ):
        prompts = builder(profile_summary=summary)
        text = "".join(message["content"] for message in prompts)
        recorder.record(case, text)["dislike_preserved"] = "理财荐股" in text

    await _exercise_evaluation(recorder, profile)
    return recorder.report


class _WorkloadRecorder(_Recorder):
    """Return one identifiable expression per requested card, in reverse order."""

    @staticmethod
    def _classification(title: str) -> dict[str, str]:
        subject, number = title.split("现场记录 ", 1)
        style = ("hands_on", "deep_focus", "daily_wander")[int(number) % 3]
        return {"topic_group": subject, "style_key": style}

    @staticmethod
    def _copy(user: str, stats: dict[str, Any], case: str) -> object:
        rows = _section(user, "content_batch")
        stats.setdefault("batch_sizes", []).append(len(rows))
        return [
            {"bvid": row["bvid"], "expression": "看看" + row["title"], "topic_label": "实地观察"}
            for row in reversed(rows)
        ]


async def run_recommendation_workload(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Compare ordinary work with changes between enqueue, scoring and writing."""
    report: _Report = {}
    clock = content_evaluation_clock(now=datetime(2026, 12, 27, tzinfo=UTC))
    with (
        tempfile.TemporaryDirectory() as temp,
        patch("openbiliclaw.llm.prompts.content_evaluation_clock", return_value=clock),
    ):
        for case in ("unchanged", "date_change", "late_dislikes", "combined"):
            recorder = _WorkloadRecorder(count_tokens)
            with closing(Database(Path(temp) / f"{case}.db")) as db:
                db.initialize()
                report[case] = await _exercise_workload(
                    recorder,
                    db,
                    dates=case in {"date_change", "combined"},
                    dislikes=case in {"late_dislikes", "combined"},
                )
    return report


async def _exercise_workload(
    recorder: _Recorder, db: Database, *, dates: bool, dislikes: bool
) -> dict[str, int]:
    from openbiliclaw.discovery.candidate_pipeline import DiscoveryCandidatePipeline
    from openbiliclaw.discovery.candidate_pool import discovered_content_to_candidate_write
    from openbiliclaw.recommendation.curator import PoolCurator
    from openbiliclaw.recommendation.publication_preference import PublicationDatePreference

    profile = SoulProfile(
        preferences=PreferenceLayer(interests=[InterestTag("城市摄影", "摄影", weight=0.85)])
    )
    blocked: set[str] = set()
    candidates = []
    for i in range(48):
        key = f"BVwork{i}"
        old, exact, phrase = i < 12, 12 <= i < 24, 24 <= i < 36
        if (dates and old) or (dislikes and (exact or phrase)):
            blocked.add(key)
        subject = ("鸟鸣采集", "屋顶花园", "木桥修缮", "日落取景", "湿地观鸟", "暗房冲洗")[i % 6]
        content = DiscoveredContent(
            bvid=key,
            content_id=key,
            source_platform="bilibili",
            source_strategy="search",
            title=f"{subject}现场记录 {i}",
            topic_key="影视混剪" if exact else subject,
            description="含手柄开箱攻略" if phrase else "近距离看城市的细节。",
            published_at=("2020-01-01T00:00:00Z" if i % 2 else "")
            if old
            else "2026-04-09T00:00:00Z",
        )
        candidates.append(discovered_content_to_candidate_write(content, source_context="search"))
    db.enqueue_discovery_candidates(candidates)
    window = PublicationDatePreference()
    if dates:
        window = PublicationDatePreference("custom", start_date="2026-01-01", weight=1.0)
        db.set_source_publication_date_preferences({"bilibili": window})
    # Match the API runtime's queue, classic-pool and serve-time settings.
    db.set_publication_date_preference(window)
    pipeline = DiscoveryCandidatePipeline(
        database=db,
        discovery_engine=ContentDiscoveryEngine(llm_service=recorder, database=db),
        pool_target_count=48,
    )
    aligned_scores = 0
    for _ in range(4):
        claim = pipeline.claim_batch(limit=16)
        if not claim:
            break
        result = await pipeline.evaluate_claim(claim, profile)
        aligned_scores += sum(
            item.relevance_reason == item.title and score == 0.8
            for item, score in zip(result.claim.items, result.scores, strict=True)
        )
        await pipeline.complete_claim(result)

    if dislikes:
        profile.preferences.disliked_topics = ["影视混剪", "手柄开箱攻略"]
    db.set_delight_dislikes_provider(lambda: profile.preferences.disliked_topics)
    engine = RecommendationEngine(
        llm=recorder,
        database=db,
        curator=PoolCurator(db, publication_preference=window),
        copy_ready_target_count=48,
        pool_available_target_count=48,
    )
    for _ in range(4):
        if not await engine.drain_pending_expression_copy(
            profile=profile, limit=48, max_extra_requests=0
        ):
            break
    ready = db.conn.execute(
        "SELECT bvid, title, pool_expression FROM content_cache WHERE pool_expression != ''"
    ).fetchall()
    before = summarize_usage(recorder.report)["calls"]
    home = await engine.serve(profile, limit=5)
    reshuffle = await engine.reshuffle_recommendations(profile=profile, limit=5)
    shown = [rec.content.bvid for rec in (*home, *reshuffle)]
    db.set_publication_date_preference(None)
    db.set_source_publication_date_preferences({})
    totals = summarize_usage(recorder.report)
    totals.update(
        scored=sum(recorder.report["partial_evaluation"]["batch_sizes"]),
        aligned_scores=aligned_scores,
        restored=db.count_discovery_candidates_by_status()["pending_eval_ready"],
        written=sum(recorder.report.get("pool_copy", {}).get("batch_sizes", [])),
        usable=sum(row["bvid"] not in blocked for row in ready),
        aligned_copy=sum(row["pool_expression"] == "看看" + row["title"] for row in ready),
        home=len(home),
        reshuffle=len(reshuffle),
        repeats=len(shown) - len(set(shown)),
        blocked_shown=sum(key in blocked for key in shown),
        serve_calls=totals["calls"] - before,
    )
    return totals


async def _exercise_evaluation(recorder: _Recorder, profile: SoulProfile) -> None:
    retry = recorder.retry
    candidates = [
        DiscoveredContent(
            bvid=f"BVtest{i}",
            title=f"样本{i}",
            source_strategy="trending",
            body_text="成片与拍摄地点对照，标出两种焦段的取景范围。" * (90 if retry else 30),
        )
        for i in range(retry.size if retry else 16)
    ]
    valid: set[int] = set()
    clock = content_evaluation_clock(now=datetime(2026, 12, 27, tzinfo=UTC))
    with patch("openbiliclaw.llm.prompts.content_evaluation_clock", return_value=clock):
        scores = await ContentDiscoveryEngine(llm_service=recorder)._evaluate_batch(
            candidates, profile, apply_batch_caps=False, valid_score_indices=valid
        )
    stats = recorder.report["partial_evaluation"]
    stats["correct_scores"] = sum(
        index in valid and score == 0.8 and row.relevance_reason == row.title
        for index, (score, row) in enumerate(zip(scores, candidates, strict=True))
    )
    if retry:
        stats["invalid_accepted"] = sum(
            index < retry.bad_prefix
            or scores[index] != 0.8
            or candidates[index].relevance_reason != candidates[index].title
            for index in valid
        )


async def run_retry_stress(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Measure the cost and recovery trade-off separately from the standard sample."""
    cases = {
        "healthy": _RetryCase(),
        "singleton": _RetryCase(size=1, bad_prefix=1),
        "pair": _RetryCase(size=2, bad_prefix=2),
        "first_half_invalid": _RetryCase(bad_prefix=8),
        "all_invalid": _RetryCase(bad_prefix=16),
        "capacity_four": _RetryCase(capacity=4),
        "syntax_error": _RetryCase(fault="syntax"),
        "truncated_member": _RetryCase(fault="truncated"),
        "trailing_comma": _RetryCase(fault="comma"),
        "duplicate_score": _RetryCase(fault="duplicate_score"),
        "keyed_cut": _RetryCase(fault="keyed_cut"),
        "keyed_syntax": _RetryCase(fault="keyed_syntax"),
        "wrapped_map": _RetryCase(fault="wrapped_map"),
    }
    return await _run_retry_cases(cases, count_tokens)


async def run_retry_positions(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Damage each slot of the first reply, in reversed and seeded shuffled order."""
    faults = (
        _RetryCase(fault="syntax"),
        _RetryCase(fault="keyed_syntax"),
        _RetryCase(fault="comma"),
        _RetryCase(fault="duplicate_score"),
        _RetryCase(fault="truncated"),
        _RetryCase(fault="keyed_cut"),
    )
    cases = {
        f"{case.fault}_{order}_{position:02}": replace(
            case, position=position, shuffled=order == "shuffled"
        )
        for case in faults
        for order in ("reversed", "shuffled")
        for position in range(case.size)
    }
    return await _run_retry_cases(cases, count_tokens)


async def _run_retry_cases(
    cases: dict[str, _RetryCase], count_tokens: _TokenCounter | None
) -> _Report:
    report: _Report = {}
    for name, case in cases.items():
        recorder = _Recorder(count_tokens, retry=case)
        await _exercise_evaluation(recorder, SoulProfile())
        report[name] = recorder.report["partial_evaluation"]
    return report


def _cognition_fixture() -> dict[str, Any]:
    """Use the same synthetic profile across all cognition comparisons."""
    path = Path(__file__).resolve().parents[1] / "tests/fixtures/cognition_prompt_view_v1.json"
    fixture: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    preference = fixture["preference"]
    preference.update(
        interests=[{**preference["interests"][0], "name": f"专题 {i}"} for i in range(108)],
        favorite_up_users=[f"示例作者 {i}" for i in range(503)],
        disliked_topics=[f"回避话题 {i}" for i in range(128)],
    )
    return fixture


async def run_insight_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Check the same notes and known verdicts within each insight profile view."""
    fixture = _cognition_fixture()
    recorder = _Recorder(count_tokens)
    hypotheses = [
        InsightHypothesis(
            hypothesis=f"可能偏好镜头实拍 {i}",
            user_verdict=("rejected", "confirmed", "", "")[i % 4],
            validated=i % 4 == 1,
            confidence=0.65,
        )
        for i in range(40)
    ]
    for view in ("legacy", "compact-v1"):
        analyzer = InsightAnalyzer(recorder, cognition_prompt_view=view)
        for size in (1, 40, 150):
            recorder.scope = f"insight_{view}_{size}"
            notes = [
                AwarenessNote(
                    date=f"2026-10-{i % 28 + 1:02d}",
                    observation=f"对比两张街景的拍摄角度 {i}，并收藏了「暗房  练习」的演示。",
                    trend="持续",
                )
                for i in range(size)
            ]
            result = await analyzer.analyze(
                awareness_notes=notes,
                preference=fixture["preference"],
                soul_profile=fixture["soul_profile"],
                existing_insights=hypotheses,
            )
            recorder.report[recorder.scope]["last_note_preserved"] = len(result) == 1 and result[
                0
            ].evidence == [notes[-1].observation]
    return recorder.report


async def run_awareness_benchmark(*, count_tokens: _TokenCounter | None = None) -> _Report:
    """Compare the same profile and cross-source evidence at three batch sizes."""
    fixture = _cognition_fixture()
    rows = fixture["events"]
    preference = fixture["preference"]
    recorder = _Recorder(count_tokens)
    analyzer = AwarenessAnalyzer(recorder, confusions_prompt_view="compact-v1")
    for size in (6, 100, 300):
        recorder.scope = f"awareness_{size}"
        events = [{**rows[i % len(rows)], "id": 101 + i} for i in range(size)]
        notes, _ = await analyzer.analyze_with_confusions(
            events=events,
            preference=preference,
            soul_profile=fixture["soul_profile"],
            existing_confusions=[{"topic": "器材", "observation": "看过两次试听，意图未知。"}],
        )
        expected = [row["id"] for row in events if row.get("inferred_satisfaction") == "negative"]
        recorder.report[recorder.scope]["exact_citations"] = (
            len(notes) == 1
            and notes[0].source_event_ids == expected
            and not notes[0].source_event_ids_approximate
        )
    return recorder.report


def summarize_usage(report: _Report) -> dict[str, int]:
    """Sum measured text only, without adding per-case quality metrics."""
    fields: tuple[str, ...] = (
        "calls",
        "input_chars",
        "input_bytes",
        "scripted_replies",
        "scripted_output_chars",
        "scripted_output_bytes",
    )
    if report and all("input_tokens" in stats for stats in report.values()):
        fields += ("input_tokens", "scripted_output_tokens", "measured_total_tokens")
    totals = {key: sum(stats[key] for stats in report.values()) for key in fields}
    totals["input_only_calls"] = totals["calls"] - totals["scripted_replies"]
    return totals


def main() -> None:
    """Print a single JSON report, with workload diagnostics on stderr."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--encoding", choices=["o200k_base", "cl100k_base"])
    suite = parser.add_mutually_exclusive_group()
    suite.add_argument(
        "--recommendation-workload",
        action="store_true",
        help="Replay queue, evaluation, copy, home and reshuffle across preference changes.",
    )
    suite.add_argument(
        "--content-embeddings",
        action="store_true",
        help="Measure text sent for candidate vectors with cold and pre-existing caches.",
    )
    suite.add_argument(
        "--platform-queries",
        action="store_true",
        help="Measure automatic search generation on five platforms and TikTok tags.",
    )
    suite.add_argument(
        "--search-quality",
        action="store_true",
        help="Check synthetic search terms for known interests, dislikes and exploration.",
    )
    suite.add_argument(
        "--retry-stress",
        action="store_true",
        help="Run long-input failure and recovery scenarios separately.",
    )
    suite.add_argument(
        "--retry-positions",
        action="store_true",
        help="Sweep six reply faults across every result position and two row orders.",
    )
    suite.add_argument(
        "--awareness",
        action="store_true",
        help="Compare full profiles, cross-platform events and event citations.",
    )
    suite.add_argument(
        "--insight",
        action="store_true",
        help="Compare the decoded insight inputs, prior verdicts and note order.",
    )
    args = parser.parse_args()
    counter = None
    if args.encoding:
        try:
            tiktoken = import_module("tiktoken")
        except ImportError:
            parser.error("--encoding requires optional tiktoken")
        encoding = tiktoken.get_encoding(args.encoding)

        def count(text: str) -> int:
            return len(encoding.encode_ordinary(text))

        counter = count
    run = run_retry_stress if args.retry_stress else run_benchmark
    if args.recommendation_workload:
        run = run_recommendation_workload
    elif args.content_embeddings:
        run = run_content_embedding_benchmark
    elif args.platform_queries:
        run = run_platform_query_benchmark
    elif args.search_quality:
        run = run_search_quality_benchmark
    elif args.retry_positions:
        run = run_retry_positions
    elif args.awareness:
        run = run_awareness_benchmark
    elif args.insight:
        run = run_insight_benchmark
    with redirect_stdout(sys.stderr):
        report = asyncio.run(run(count_tokens=counter))
    result = {"encoding": args.encoding, "cases": report, "totals": summarize_usage(report)}
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
