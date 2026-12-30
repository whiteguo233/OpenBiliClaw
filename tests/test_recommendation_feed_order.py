"""Keep the serving order across a database round trip to the home feed."""

import asyncio
import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.api.app import create_app
from openbiliclaw.config import Config
from openbiliclaw.discovery.engine import DiscoveredContent
from openbiliclaw.llm.embedding import PreparedEmbedding
from openbiliclaw.recommendation.curator import (
    PoolCurator,
    prioritize_batch_alternatives,
    prioritize_ranked_alternatives,
    space_tied_styles,
)
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import SoulProfile
from openbiliclaw.storage.database import Database

pytestmark = pytest.mark.usefixtures("isolated_api_runtime")


class _Soul:
    def is_profile_ready(self) -> bool:
        return True

    async def get_profile(self) -> SoulProfile:
        return SoulProfile()


def _stock(db: Database, prefix: str) -> None:
    topics = ["考古", "天文", "建筑", "潜水", "音乐", "音乐"]
    for i, topic in enumerate(topics):
        db.cache_content(
            f"{prefix}{i}",
            title=f"{topic} {i}",
            up_mid=i + 1,
            topic_group=topic,
            style_key=("deep_focus", "hands_on", "daily_wander")[i % 3],
            pool_expression=f"看看{topic} {i}",
            pool_topic_label=topic,
            relevance_score=0.96 - 0.04 * i,
            source="search",
        )


@pytest.mark.parametrize(
    ("third_score", "related", "expect_swap"),
    [(0.92, False, True), (0.919, False, False), (0.92, True, False)],
)
async def test_serve_spaces_tied_styles_without_moving_a_weaker_or_related_card_forward(
    tmp_path: Path, third_score: float, related: bool, expect_swap: bool
) -> None:
    with closing(Database(tmp_path / "tied.db")) as db:
        db.initialize()
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        styles = ["deep_focus", "deep_focus", "hands_on", "daily_wander", "story_immersion"]
        for i, score in enumerate([0.97, 0.92, third_score, 0.87, 0.86]):
            db.cache_content(
                f"BVtie{i}",
                title=f"作品{i}",
                up_mid=1 if related and i == 2 else i + 1,
                topic_key=f"具体题目{i}",
                topic_group=f"分类{i}",
                style_key=styles[i],
                relevance_score=score,
                source="search",
                pool_expression=f"作品{i}的看点",
                pool_topic_label=f"分类{i}",
            )
        # Stabilize the candidate order on both sides of a timestamp rollover.
        db._execute_write("UPDATE content_cache SET discovered_at = '2026-01-01 00:00:00'")
        result = await engine.serve(SoulProfile(), limit=5)
        expected = [0, 2, 1, 3, 4] if expect_swap else list(range(5))
        ids = [f"BVtie{i}" for i in expected]
        assert [rec.content.bvid for rec in result] == ids
        assert [
            row["bvid"] for row in db.get_recommendations(limit=5, exclude_processed=True)
        ] == ids


@pytest.mark.parametrize(
    "guard",
    [
        "none",
        "legacy",
        "series",
        "vote",
        "author",
        "platform",
        "score",
        "explore",
        "tier",
        "missing",
        "closer",
        "mismatched",
        "unknown",
        "next",
    ],
)
def test_tied_style_spacing_protects_existing_neighbors_and_feedback(guard: str) -> None:
    cards = [
        DiscoveredContent(
            bvid=f"BVspacing{i}",
            source_platform="bilibili",
            up_mid=i + 1,
            relevance_score=0.91,
            topic_group=f"领域{i}",
            source_strategy="search",
            style_key=style,
        )
        for i, style in enumerate(("story_immersion", "story_immersion", "hands_on", "deep_focus"))
    ]
    first, second, third, last = cards
    feedback: list[dict[str, object]] = []
    if guard == "legacy":
        first.topic_group = third.topic_group = ""
        first.topic_key, third.topic_key = "古代建筑斗拱", "古代建筑屋顶"
    elif guard == "series":
        second.franchise_key = last.franchise_key = "同一系列"
    elif guard == "vote":
        feedback = [{"feedback_type": "like", "topic_key": second.topic_group}]
    elif guard == "author":
        feedback = [{"feedback_type": "dislike", "up_mid": third.up_mid}]
    elif guard == "platform":
        third.source_platform = "youtube"
    elif guard == "explore":
        second.source_strategy = "explore"
    elif guard == "tier":
        second.candidate_tier = "backfill"
    elif guard == "unknown":
        third.style_key = "unknown"
    elif guard == "next":
        last.style_key = second.style_key

    vectors = {
        item.scoring_key: PreparedEmbedding(v)
        for item, v in zip(cards, ([1, 0], [1, 0], [0, 1], [0, 1]), strict=True)
    }
    if guard == "missing":
        del vectors[third.scoring_key]
    elif guard == "closer":
        vectors[first.scoring_key] = vectors[third.scoring_key]
    elif guard == "mismatched":
        vectors[last.scoring_key] = PreparedEmbedding([0.0, 0.0, 1.0])

    ordered = space_tied_styles(
        cards,
        score=lambda item: 0.29 if item is second and guard == "score" else 0.28,
        broad_topic=RecommendationEngine._broad_topic_token,
        feedback=feedback,
        embeddings=vectors,
        similarities={},
    )
    assert ordered == ([first, third, second, last] if guard == "none" else cards)
    assert cards == [first, second, third, last]


@pytest.mark.parametrize(
    ("action", "link", "alternative", "expect_peer"),
    [
        ("dislike", "creator", 0.93, False),
        ("dislike", "series", 0.93, False),
        ("dislike", "subject", 0.93, False),
        ("dislike", "series", 0.88, False),
        ("dislike", "series", 0.879, True),
        ("like", "creator", 0.93, True),
        ("dislike", "unrelated", 0.93, True),
        ("dislike", "creator", 0.83, True),
    ],
)
async def test_reshuffle_does_not_restore_a_disliked_peer_to_third_for_style_alone(
    tmp_path: Path, action: str, link: str, alternative: float, expect_peer: bool
) -> None:
    with closing(Database(tmp_path / "refresh.db")) as db:
        db.initialize()
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        profile = SoulProfile()

        def stock(i: int, title: str, score: float) -> None:
            db.cache_content(
                f"BVnew{i}",
                title=title,
                up_mid=151 if i == 0 or (i == 5 and link == "creator") else i,
                topic_key="器材跑分" if i == 5 and link == "subject" else title,
                topic_group=title,
                franchise_key="数码比赛" if i == 0 or (i == 5 and link == "series") else "",
                style_key="story_immersion" if i == 5 else "hands_on",
                relevance_score=score,
                source="search",
                pool_expression="看看" + title,
                pool_topic_label=title,
            )

        stock(0, "器材跑分", 0.98)
        (target,) = await engine.serve(profile, limit=1)
        db.update_recommendation_feedback(target.recommendation_id, feedback_type=action)
        stock(1, "星空实拍", 0.97)
        stock(2, "候鸟迁徙", 0.94)
        stock(3, "电影修复", alternative)
        stock(4, "自然录音", alternative - 0.01)
        stock(5, "镜头新品", 0.93)
        refreshed = await engine.reshuffle_recommendations(profile=profile, limit=5)
        ids = [rec.content.bvid for rec in refreshed]
        assert ids[:2] == ["BVnew1", "BVnew2"]
        assert (ids[2] == "BVnew5") is expect_peer
        assert sorted(ids) == [f"BVnew{i}" for i in range(1, 6)]
        reopened = db.get_recommendations(limit=5, exclude_processed=True)
        assert [row["bvid"] for row in reopened] == ids


@pytest.mark.parametrize(
    "guard",
    ["none", "liked", "platform", "coarse", "score", "repeat", "author", "unknown", "nan"],
)
def test_new_page_only_moves_a_higher_ranked_unrelated_alternative(guard: str) -> None:
    first, second, peer, alternative = [
        DiscoveredContent(
            bvid=f"BVrow{i}",
            source_platform="bilibili",
            up_mid=i + 1,
            topic_key=f"主题{i}",
            topic_group=f"大类{i}",
            relevance_score=0.9,
        )
        for i in range(4)
    ]
    votes: list[dict[str, object]] = [
        dict(feedback_type="dislike", source_platform="bilibili", up_mid=3, topic_group="器材")
    ]
    items = [first, second, peer, alternative]
    ranked = [first, second, alternative, peer]
    if guard == "liked":
        votes.append(dict(feedback_type="save", topic_key=peer.topic_key))
    elif guard == "platform":
        peer.source_platform = "douyin"
    elif guard == "coarse":
        alternative.topic_group = "器材"
    elif guard == "score":
        ranked = items.copy()
    elif guard == "repeat":
        alternative.topic_group = first.topic_group
    elif guard == "author":
        alternative.up_mid = second.up_mid
    elif guard == "unknown":
        peer.up_mid = 0
    elif guard == "nan":
        peer.relevance_score = float("nan")
    result = prioritize_ranked_alternatives(items, ranked, votes)
    assert items == [first, second, peer, alternative]
    assert result == (ranked if guard == "none" else items)


@pytest.mark.parametrize(
    ("response", "should_hide"),
    [("dislike", True), ("dismiss", True), ("like", False), ("view", False)],
)
def test_cached_home_respects_the_scope_of_surprise_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, response: str, should_hide: bool
) -> None:
    from openbiliclaw.memory.manager import MemoryManager

    monkeypatch.setattr("openbiliclaw.api.app._RECOMMENDATION_SNAPSHOT_TTL_SECONDS", 60.0)

    with closing(Database(tmp_path / "delight-home.db")) as db:
        memory = MemoryManager(tmp_path, database=db)
        memory.initialize()
        for key in ("BVsafe", "BVavoid"):
            db.cache_content(key, title=key, relevance_score=0.9, pool_status="shown")
            db.insert_recommendation(key, confidence=0.9, expression=key)
        app = create_app(database=db, memory_manager=memory, soul_engine=_Soul())
        with closing(TestClient(app)) as client:
            home = "/api/recommendations"
            assert [item["bvid"] for item in client.get(home).json()["items"]] == [
                "BVavoid",
                "BVsafe",
            ]
            reaction = client.post(
                "/api/delight/respond",
                json={"bvid": "BVavoid", "response": response, "request_id": "avoid-on-home"},
            )
            assert reaction.status_code == 200
            expected = ["BVsafe"] if should_hide else ["BVavoid", "BVsafe"]
            for path in (home, home + "/preview"):
                assert [item["bvid"] for item in client.get(path).json()["items"]] == expected
        assert db.count_unread_recommendations() == len(expected)
        assert db.count_recommendations() == 2


def test_home_and_preview_space_tied_creators_without_changing_the_served_order(
    tmp_path: Path,
) -> None:
    from openbiliclaw.memory.manager import MemoryManager

    with closing(Database(tmp_path / "tied-creators.db")) as db:
        memory = MemoryManager(tmp_path, database=db)
        memory.initialize()
        rows = []
        for i, (topic, author) in enumerate(
            [("器材测评", 1), ("候鸟", 2), ("器材测评", 3), ("旅行", 2), ("暗房", 4)]
        ):
            key = f"BVtied{i}"
            db.cache_content(
                key,
                title=topic,
                topic_key=topic,
                up_mid=author,
                source="search",
                relevance_score=0.9,
                pool_expression="看看" + topic,
                pool_topic_label=topic,
            )
            rows.append({"bvid": key, "expression": "看看" + topic, "confidence": 0.9})
        persisted = db.persist_pool_serve(rows, [str(r["bvid"]) for r in rows])
        ids = list(persisted.recommendation_ids)
        app = create_app(database=db, memory_manager=memory, soul_engine=_Soul())
        with closing(TestClient(app)) as client:

            def visible(path: str) -> list[int]:
                response = client.get(path)
                assert response.status_code == 200
                return [r["id"] for r in response.json()["items"]]

            home = "/api/recommendations"
            assert visible(home) == ids
            db.update_recommendation_feedback(ids[0], feedback_type="dislike")
            expected = [ids[1], ids[4], ids[3], ids[2]]
            assert visible(home) == visible(home + "/preview") == expected
            assert [r["id"] for r in db.get_recommendations()] == list(reversed(ids))
            db.update_recommendation_feedback(ids[0], feedback_type="like")
            assert visible(home) == ids[1:]


def test_home_reacts_to_dislike_without_reordering_other_batches_or_history(tmp_path: Path) -> None:
    from openbiliclaw.memory.manager import MemoryManager

    with closing(Database(tmp_path / "respond.db")) as db:
        memory = MemoryManager(tmp_path, database=db)
        memory.initialize()

        def batch(prefix: str) -> list[int]:
            signals = [
                ("街头 摄影", "城市纪实", 101),
                ("街头  摄影", "", 102),
                ("纪录片", "城市纪实", 103),
                ("旅行", "", 101),
                ("星空摄影", "", 104),
                ("木工", "", 105),
                ("咖啡", "", 106),
            ]
            rows = []
            for i, (topic, series, author) in enumerate(signals):
                key = f"{prefix}{i}"
                db.cache_content(
                    key,
                    title=topic,
                    topic_key=topic,
                    topic_group="摄影" if i in (0, 1, 4) else topic,
                    franchise_key=prefix + series if series else "",
                    up_mid=author,
                    relevance_score=0.9,
                    pool_expression="看看" + topic,
                    pool_topic_label=topic,
                    source="search",
                )
                rows.append({"bvid": key, "expression": "看看" + topic, "confidence": 0.9})
            saved = db.persist_pool_serve(rows, [str(row["bvid"]) for row in rows])
            return list(saved.recommendation_ids)

        old = batch("BVearlier")
        new = batch("BVnew")
        app = create_app(database=db, memory_manager=memory, soul_engine=_Soul())
        with closing(TestClient(app)) as client:

            def ids(path: str = "/api/recommendations") -> list[int]:
                result = client.get(path, params={"limit": 20})
                assert result.status_code == 200
                return [row["id"] for row in result.json()["items"]]

            assert ids() == new + old
            result = client.post(
                "/api/feedback",
                json={
                    "recommendation_id": new[0],
                    "feedback_type": "dislike",
                    "request_id": "home-dislike",
                },
            )
            assert result.status_code == 200
            expected = new[4:] + new[1:4] + old
            assert ids() == expected
            assert ids("/api/recommendations/preview") == expected
            assert [r["id"] for r in db.get_recommendations(limit=20)] == list(reversed(old + new))
            changed = client.post(
                "/api/feedback",
                json={
                    "recommendation_id": new[0],
                    "feedback_type": "like",
                    "request_id": "home-change-mind",
                },
            )
            assert changed.status_code == 200
            assert ids() == new[1:] + old


def test_home_worker_refreshes_a_cached_page_on_feedback_from_another_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openbiliclaw.memory.manager import MemoryManager

    class Reader(Database):
        reads = 0

        def iter_pending_recommendation_windows(
            self, *, window_size: int = 40
        ) -> Generator[list[dict[str, Any]], None, None]:
            self.reads += 1
            return super().iter_pending_recommendation_windows(window_size=window_size)

    # A slow machine must not hide stale results by outliving the normal TTL.
    monkeypatch.setattr("openbiliclaw.api.app._RECOMMENDATION_SNAPSHOT_TTL_SECONDS", 60.0)
    path = tmp_path / "shared.db"
    with closing(Database(path)) as writer, closing(Reader(path)) as reader:
        memory = MemoryManager(tmp_path, database=writer)
        memory.initialize()
        reader.initialize()
        _stock(writer, "BVshared")
        ids = [writer.insert_recommendation(f"BVshared{i}", confidence=0.9) for i in range(5)]
        api = create_app(database=writer, memory_manager=memory, soul_engine=_Soul())
        worker = create_app(database=reader, soul_engine=_Soul())
        with closing(TestClient(api)) as ingress, closing(TestClient(worker)) as home:

            def page() -> list[int]:
                return [row["id"] for row in home.get("/api/recommendations").json()["items"]]

            assert page() == ids[::-1]
            writer.insert_event("view", title="无关的浏览事件")
            assert page() == ids[::-1]
            assert reader.reads == 1
            response = ingress.post(
                "/api/feedback",
                json={
                    "recommendation_id": ids[-1],
                    "feedback_type": "dislike",
                    "request_id": "cross-process-feedback",
                },
            )
            assert response.status_code == 200
            assert page() == ids[-2::-1]
            assert page() == ids[-2::-1]
            assert reader.reads == 2

            # Intake and projection are separate writes. A cached page made
            # between the two must not keep the newly processed card.
            delayed = writer.insert_event(
                "feedback",
                metadata={
                    "event_namespace": "recommendation",
                    "recommendation_id": ids[-2],
                    "feedback_type": "dislike",
                },
            )
            assert page() == ids[-2::-1]
            assert reader.reads == 2
            writer.update_recommendation_feedback(
                ids[-2], feedback_type="dislike", event_id=delayed
            )
            assert page() == ids[-3::-1]
            latest = writer.insert_recommendation("BVshared5", confidence=0.9)
            assert page() == [latest, *ids[-3::-1]]
            assert page() == [latest, *ids[-3::-1]]


def test_worker_sees_a_delayed_correction_to_a_card_that_already_left_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openbiliclaw.api.app._RECOMMENDATION_SNAPSHOT_TTL_SECONDS", 60.0)
    path = tmp_path / "correction.db"
    with closing(Database(path)) as writer, closing(Database(path)) as reader:
        writer.initialize()
        reader.initialize()
        keys = ["BVold", "BVrepeat", "BVother"]
        for key, label in zip(keys, ["养猫", "养猫", "摄影"], strict=True):
            writer.cache_content(key, title=label, topic_key=label, relevance_score=0.9)
        saved = writer.persist_pool_serve([{"bvid": k, "confidence": 0.9} for k in keys], keys)
        first, repeat, other = saved.recommendation_ids
        writer.update_recommendation_feedback(first, feedback_type="dislike")
        correction = writer.insert_event(
            "feedback",
            metadata={
                "event_namespace": "recommendation",
                "recommendation_id": first,
                "feedback_type": "like",
            },
        )
        worker = create_app(database=reader, soul_engine=_Soul())
        with closing(TestClient(worker)) as client:

            def page() -> list[int]:
                return [row["id"] for row in client.get("/api/recommendations").json()["items"]]

            assert page() == [other, repeat]
            assert page() == [other, repeat]
            writer.update_recommendation_feedback(first, feedback_type="like", event_id=correction)
            assert page() == [repeat, other]


class _InterleavedReader(Database):
    """Apply a second connection's change after the first page was fetched."""

    def __init__(self, path: Path, on_first: Callable[[], None] | None) -> None:
        super().__init__(path)
        self.reads = 0
        self.on_first = on_first

    def iter_pending_recommendation_windows(
        self, *, window_size: int = 40
    ) -> Generator[list[dict[str, Any]], None, None]:
        self.reads += 1
        with closing(
            super().iter_pending_recommendation_windows(window_size=window_size)
        ) as windows:
            for window in windows:
                if self.on_first:
                    self.on_first()
                    self.on_first = None
                yield window


@pytest.mark.parametrize("action", ["dislike", "new_batch"])
def test_preview_rechecks_feedback_and_inserts_committed_during_history_read(
    tmp_path: Path, action: str
) -> None:
    path = tmp_path / "preview.db"
    with closing(Database(path)) as writer:
        writer.initialize()
        for key in ("BVfirst", "BVreplacement"):
            writer.cache_content(key, title=key, pool_status="shown", relevance_score=0.9)
        first = writer.insert_recommendation("BVfirst", confidence=0.9)
        _stock(writer, "BVunused")

        def change_page() -> None:
            if action == "dislike":
                writer.update_recommendation_feedback(first, feedback_type=action)
            else:
                writer.insert_recommendation("BVreplacement", confidence=0.9)

        with closing(_InterleavedReader(path, change_page)) as reader:
            reader.initialize()
            engine = RecommendationEngine(llm=None, database=reader, curator=PoolCurator(reader))
            app = create_app(database=reader, soul_engine=_Soul(), recommendation_engine=engine)
            with closing(TestClient(app)) as client:
                result = client.get("/api/recommendations/preview", params={"limit": 1})
                assert result.status_code == 200
                expected = [] if action == "dislike" else ["BVreplacement"]
                assert [item["bvid"] for item in result.json()["items"]] == expected
                assert reader.reads == 2
                assert writer.count_recommendations() == (1 if action == "dislike" else 2)


@pytest.mark.parametrize("when", ["read", "profile"])
def test_home_avoids_an_extra_serve_when_another_session_just_filled_the_page(
    tmp_path: Path, when: str
) -> None:
    path = tmp_path / "overlap.db"
    with closing(Database(path)) as writer:
        writer.initialize()
        for i in range(11):
            key = f"BVrecent{i}"
            writer.cache_content(key, title=key, pool_status="shown", relevance_score=0.9)
        writer.insert_recommendation("BVrecent0", confidence=0.9)
        _stock(writer, "BVspare")

        def fill_page() -> None:
            for i in range(1, 11):
                writer.insert_recommendation(f"BVrecent{i}", confidence=0.9)

        class ConcurrentSoul(_Soul):
            requests = 0

            async def get_profile(self) -> SoulProfile:
                self.requests += 1
                if when == "profile":
                    fill_page()
                return await super().get_profile()

        on_first = fill_page if when == "read" else None
        with closing(_InterleavedReader(path, on_first)) as reader:
            reader.initialize()
            soul = ConcurrentSoul()
            engine = RecommendationEngine(llm=None, database=reader, curator=PoolCurator(reader))
            app = create_app(database=reader, soul_engine=soul, recommendation_engine=engine)
            with closing(TestClient(app)) as client:
                items = client.get("/api/recommendations").json()["items"]
                assert len(items) == writer.count_recommendations() == 11
                assert all(item["bvid"].startswith("BVrecent") for item in items)
                assert soul.requests == int(when == "profile")
                assert reader.reads == 2


def test_feedback_during_failed_top_up_refreshes_the_page_without_retrying_serve(
    tmp_path: Path,
) -> None:
    path = tmp_path / "interrupted.db"
    with closing(Database(path)) as writer, closing(Database(path)) as reader:
        writer.initialize()
        reader.initialize()
        writer.cache_content("BVpast", title="旧推荐", pool_status="shown", relevance_score=0.9)
        past = writer.insert_recommendation("BVpast", confidence=0.9)
        _stock(writer, "BVfresh")

        class InterruptedSoul(_Soul):
            reads = 0

            async def get_profile(self) -> SoulProfile:
                self.reads += 1
                writer.update_recommendation_feedback(past, feedback_type="dislike")
                raise RuntimeError("profile temporarily unavailable")

        soul = InterruptedSoul()
        engine = RecommendationEngine(llm=None, database=reader, curator=PoolCurator(reader))
        worker = create_app(database=reader, soul_engine=soul, recommendation_engine=engine)
        with closing(TestClient(worker)) as home:
            assert home.get("/api/recommendations").json()["items"] == []
            assert soul.reads == 1
            assert writer.count_recommendations() == 1


@pytest.mark.parametrize(
    ("platform", "author_id", "confidence", "order"),
    [
        ("bilibili", 12, 0.88, [2, 1]),
        ("bilibili", 12, 0.879, [1, 2]),
        ("douyin", 12, 0.90, [1, 2]),
        ("bilibili", 0, 0.90, [1, 2]),
    ],
)
def test_batch_dislike_requires_a_close_alternative_and_strong_identity(
    platform: str, author_id: int, confidence: float, order: list[int]
) -> None:
    rows = [
        dict(id=1, source_platform=platform, up_mid=author_id, up_name="同名", confidence=0.9),
        dict(id=2, confidence=confidence),
    ]
    signals = [
        dict(recommendation_id=i, batch_id=1, source_platform="bilibili", up_mid=12, up_name="同名")
        for i in (1, 2)
    ]
    result = prioritize_batch_alternatives(rows, signals)
    assert [r["id"] for r in result] == order
    assert [r["id"] for r in rows] == [1, 2]


@pytest.mark.parametrize(
    ("groups", "expected"),
    [
        (["甲", "乙", "甲"], [1, 2, 3]),
        (["甲", "乙", "丙", "乙", "丁"], [2, 3, 1, 4, 5]),
    ],
)
def test_batch_dislike_never_clusters_topics_or_adds_repeats_to_the_first_three(
    groups: list[str], expected: list[int]
) -> None:
    rows = [
        dict(id=i, topic_key=f"主题{i}", topic_group=group, confidence=0.9)
        for i, group in enumerate(groups, 1)
    ]
    signals = [dict(recommendation_id=row["id"], batch_id=1, topic_key="主题1") for row in rows]
    result = prioritize_batch_alternatives(rows, signals)
    assert [r["id"] for r in result] == expected


@pytest.mark.parametrize(
    ("link", "swap"),
    [
        ("author", True),
        ("series", True),
        ("platform", False),
        ("not_tied", False),
        ("same_topic", False),
        ("unknown", False),
    ],
)
def test_batch_dislike_can_separate_two_tied_alternatives_without_moving_the_peer(
    link: str, swap: bool
) -> None:
    rows = [
        dict(id=i, source_platform="bilibili", topic_key=f"方向{i}", confidence=0.9)
        for i in range(1, 5)
    ]
    if link == "series":
        rows[0]["franchise_key"] = "系列 A"
        rows[2]["franchise_key"] = "  系列   a  "
    else:
        rows[0]["up_mid"] = rows[2]["up_mid"] = 0 if link == "unknown" else 123
    if link == "platform":
        rows[2]["source_platform"] = "douyin"
    if link == "not_tied":
        rows[3]["confidence"] = 0.89
    if link == "same_topic":
        rows[1]["topic_group"] = rows[2]["topic_group"] = "旅行"
    signals = [dict(recommendation_id=r["id"], batch_id=1, topic_key="方向2") for r in rows]
    original = [dict(row) for row in rows]

    shown = prioritize_batch_alternatives(rows, signals)

    assert [r["id"] for r in shown] == ([1, 4, 3, 2] if swap else [1, 3, 4, 2])
    assert rows == original


@pytest.mark.parametrize("axis", ["up_mid", "franchise_key", "topic_key", "topic_group"])
def test_batch_dislike_tie_does_not_add_a_repeat_to_the_visible_first_three(axis: str) -> None:
    rows: list[dict[str, Any]] = [
        dict(id=i, source_platform="bilibili", topic_key=f"方向{i}", confidence=0.9)
        for i in range(5)
    ]
    # The first visible row belongs to another batch. Switching 3 and 4
    # would separate a repeat but duplicate row 0 in the first three. Use
    # a different axis for the local pair so the visible count really grows.
    if axis == "up_mid":
        rows[1]["franchise_key"] = rows[3]["franchise_key"] = "同一系列"
    else:
        rows[1]["up_mid"] = rows[3]["up_mid"] = 100
    rows[0][axis] = rows[4][axis] = 200 if axis == "up_mid" else "同一方向"
    signals = [dict(recommendation_id=r["id"], batch_id=1, topic_key="方向2") for r in rows[1:]]
    shown = prioritize_batch_alternatives(rows, signals)
    assert [r["id"] for r in shown] == [0, 1, 3, 4, 2]


@pytest.mark.parametrize("start", [1, 2])
def test_batch_feedback_preserves_spacing_across_the_visible_batch_boundary(start: int) -> None:
    rows = [
        dict(id=i, topic_key=f"主题{i}", topic_group=topic, confidence=0.9)
        for i, topic in enumerate(["摄影", "木工", "摄影"], 1)
    ]
    signals = [
        dict(recommendation_id=i, batch_id=start, topic_key=f"主题{start}")
        for i in [start, start + 1]
    ]
    assert prioritize_batch_alternatives(rows, signals) == rows


@pytest.mark.parametrize(
    ("blocked", "shared_series", "visible", "new"),
    [(12, False, 0, 6), (0, True, 2, 6), (3, False, 9, 6), (2, False, 10, 0)],
)
def test_home_tops_up_based_on_visible_cards_after_dislikes_and_series_cap(
    tmp_path: Path, blocked: int, shared_series: bool, visible: int, new: int
) -> None:
    class Soul(_Soul):
        def get_effective_disliked_topics(self) -> list[str]:
            return ["广告"]

        async def get_profile(self) -> SoulProfile:
            profile = SoulProfile()
            profile.preferences.disliked_topics = self.get_effective_disliked_topics()
            return profile

    with closing(Database(tmp_path / "visible.db")) as db:
        db.initialize()
        for i in range(12):
            key = f"BVpast{i}"
            topic = "广告" if i < blocked else f"天文{i}"
            db.cache_content(
                key,
                title=key,
                pool_status="shown",
                topic_group=topic,
                franchise_key="同一系列" if shared_series else "",
                relevance_score=0.9,
            )
            db.insert_recommendation(key, topic=topic, confidence=0.9)
        _stock(db, "BVfresh")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=Soul(), recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            preview = client.get("/api/recommendations/preview", params={"limit": 20})
            assert len(preview.json()["items"]) == visible
            assert db.count_recommendations() == 12
            cards = client.get("/api/recommendations").json()["items"]
            assert len(cards) == visible + new
            assert all(card["topic_label"] != "广告" for card in cards)
            assert [c["bvid"] for c in cards[new:]] == [c["bvid"] for c in preview.json()["items"]]
            assert db.count_recommendations() == 12 + new


def test_pending_history_scopes_before_yielding_windows_and_respects_source_ids(
    tmp_path: Path,
) -> None:
    with closing(Database(tmp_path / "scoped.db")) as db:
        db.initialize()
        custom = "custom_" + "a" * 32
        for i, platform in enumerate(("twitter", "youtube", "x", "twitter", "twitter", "bilibili")):
            key = f"BVscope{i}"
            db.cache_content(key, title=key, source_platform=platform, relevance_score=0.9)
            rid = db.insert_recommendation(key, confidence=0.9)
            if i == 3:
                db.update_recommendation_feedback(rid, feedback_type="like")
        with db.conn:
            db.conn.execute("UPDATE content_cache SET source_platform = 'x' WHERE bvid='BVscope2'")
            db.conn.execute("UPDATE content_cache SET source_id=? WHERE bvid='BVscope4'", (custom,))

        def pages(scope: str) -> list[list[str]]:
            return [
                [row["bvid"] for row in part]
                for part in db.iter_pending_recommendation_windows(
                    window_size=2, source_platform=scope
                )
            ]

        assert pages("x") == pages("twitter") == [["BVscope2", "BVscope0"]]
        assert pages(custom) == [["BVscope4"]]
        assert pages("reddit") == []
        assert pages("") == [["BVscope5", "BVscope4"], ["BVscope2", "BVscope1"], ["BVscope0"]]


def test_home_history_scan_keeps_the_api_loop_free_and_stops_on_a_full_page(
    tmp_path: Path,
) -> None:
    class Reader(Database):
        on_event_loop = False
        windows_read = 0
        closed = False

        def iter_pending_recommendation_windows(
            self, *, window_size: int = 40
        ) -> Generator[list[dict[str, Any]], None, None]:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                self.on_event_loop = True
            try:
                for rows in super().iter_pending_recommendation_windows(window_size=window_size):
                    self.windows_read += 1
                    yield rows
            finally:
                self.closed = True

    with closing(Reader(tmp_path / "stream.db")) as db:
        db.initialize()
        for i in range(85):
            db.insert_recommendation(f"BV{i}", confidence=0.92)
        with closing(TestClient(create_app(database=db, soul_engine=_Soul()))) as client:
            response = client.get("/api/recommendations")
            assert len(response.json()["items"]) == 20
        assert db.windows_read == 1 and db.closed
        assert not db.on_event_loop


@pytest.mark.parametrize("reason", ["topic", "phrase", "series"])
def test_home_and_preview_reach_usable_history_beyond_the_first_window(
    tmp_path: Path, reason: str
) -> None:
    class Soul(_Soul):
        profile_reads = 0

        def get_effective_disliked_topics(self) -> list[str]:
            return ["剧透", "带货广告"]

        async def get_profile(self) -> SoulProfile:
            self.profile_reads += 1
            return await super().get_profile()

    with closing(Database(tmp_path / "long-history.db")) as db:
        db.initialize()
        for i in range(66):
            head = i >= 22
            key = f"BVpast{i}"
            db.cache_content(
                key,
                title=key,
                description="带货广告片段" if head and reason == "phrase" else "",
                pool_status="shown",
                topic_group="剧透" if head and reason == "topic" else "天文",
                franchise_key="同一系列" if head and reason == "series" else "",
                relevance_score=0.9,
            )
            db.insert_recommendation(key, confidence=0.9)
        _stock(db, "BVunused")
        soul = Soul()
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=soul, recommendation_engine=engine)
        prefix = ["BVpast65", "BVpast64"] if reason == "series" else []
        expected = (prefix + [f"BVpast{i}" for i in reversed(range(22))])[:20]
        with closing(TestClient(app)) as client:
            for path in ["/api/recommendations/preview", "/api/recommendations"]:
                page = client.get(path, params={"limit": 20})
                assert [card["bvid"] for card in page.json()["items"]] == expected
        assert soul.profile_reads == 0
        assert db.count_recommendations() == 66
        assert len(db.get_recommendations(limit=40, exclude_processed=True)) == 40


def test_hidden_history_cannot_bypass_top_up_debounce_when_a_snapshot_changes(
    tmp_path: Path,
) -> None:
    class UnavailableSoul(_Soul):
        reads = 0
        topics = ["广告"]

        def get_effective_disliked_topics(self) -> list[str]:
            return self.topics

        async def get_profile(self) -> SoulProfile:
            self.reads += 1
            raise RuntimeError("profile unavailable")

    with closing(Database(tmp_path / "debounce.db")) as db:
        db.initialize()
        for i in range(12):
            db.insert_recommendation(f"BVpast{i}", topic="广告", confidence=0.9)
        _stock(db, "BVnew")
        soul = UnavailableSoul()
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=soul, recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            assert client.get("/api/recommendations").json()["items"] == []
            assert soul.reads == 1
            # A different digest forces a cache miss without waiting for the TTL.
            soul.topics = ["广告", "综艺"]
            assert client.get("/api/recommendations").json()["items"] == []
            assert soul.reads == 1
            assert db.count_recommendations() == 12


def test_card_expiring_while_checking_empty_stock_is_not_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial = datetime.now(UTC)
    clock = initial
    advance_on_read = False

    class Clock:
        @classmethod
        def now(cls, tz: object) -> datetime:
            return clock

    class EmptyStock(Database):
        def count_pool_candidates(self, *args: object, **kwargs: object) -> int:
            nonlocal clock
            if advance_on_read:
                clock = initial + timedelta(hours=2)
            return 0

    with closing(EmptyStock(tmp_path / "expiry.db")) as db:
        db.initialize()
        db.cache_content(
            "BVsoon",
            title="临近失效",
            pool_status="shown",
            relevance_score=0.9,
            temporal_class="breaking",
            temporal_confidence=0.95,
            temporal_reason="当日新闻，采用三天时效",
            temporal_policy_version="v1",
            published_at=(initial - timedelta(days=3) + timedelta(hours=1)).isoformat(),
        )
        db.insert_recommendation("BVsoon", confidence=0.9)
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        monkeypatch.setattr("openbiliclaw.api.app.datetime", Clock)
        with closing(TestClient(app)) as client:
            assert len(client.get("/api/recommendations/preview").json()["items"]) == 1
            advance_on_read = True
            home = client.get("/api/recommendations").json()["items"]
            assert clock > initial
            assert home == []


@pytest.mark.parametrize(("stored_floor", "floor"), [(0.60, 0.60), (0.72, 0.72), (0.60, 0.72)])
def test_home_and_preview_follow_the_exact_exploration_floor(
    tmp_path: Path, stored_floor: float, floor: float
) -> None:
    with closing(Database(tmp_path / "admission.db")) as db:
        db.initialize()
        db.set_admission_min_score(stored_floor)
        cases = [
            ("allow", "explore", 0.58),
            ("lower", "explore", 0.5799),
            ("normalized", "  EXPLORE  ", 0.59),
            ("prefix", "explore-backfill", floor - 0.001),
            ("regular", "search", floor),
            ("under", "search", floor - 0.001),
        ]
        for name, source, score in cases:
            db.cache_content(
                name, title=name, relevance_score=0.95, source=source, pool_status="shown"
            )
            db.insert_recommendation(name, confidence=score)
        expected = ["regular", "normalized", "allow"]
        stored = db.get_recommendations(exclude_processed=True)
        # A config refresh can make the API's check stricter than this read.
        db_expected = (
            expected
            if floor == stored_floor
            else ["under", "regular", "prefix", "normalized", "allow"]
        )
        assert [row["bvid"] for row in stored] == db_expected
        assert all("source_strategy" not in row for row in db.get_recommendations())

        app = create_app(database=db, soul_engine=_Soul())
        cfg = Config()
        cfg.discovery.admission_min_score = floor
        app.state.runtime_context.config = cfg
        with closing(TestClient(app)) as client:
            for endpoint in ("/api/recommendations/preview", "/api/recommendations"):
                response = client.get(endpoint)
                assert response.status_code == 200
                cards = response.json()["items"]
                assert [card["bvid"] for card in cards] == expected
                assert all("source_strategy" not in card for card in cards)


def test_home_bootstrap_preserves_curator_and_diversity_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "home.db")
    db.initialize()
    try:
        _stock(db, "BVhome")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        # Exercise the actual top-up without a concurrent background refill
        # or a startup pass reserving the strongest card for Delight.
        with closing(TestClient(app)) as client:
            response = client.get("/api/recommendations")
            assert response.status_code == 200
            cards = response.json()["items"]
            # The two music cards need the diving card between them.
            expected = [f"BVhome{i}" for i in (0, 1, 2, 4, 3, 5)]
            assert [card["bvid"] for card in cards] == expected
            history = db.get_recommendations()
            assert [row["bvid"] for row in history] == expected[::-1]
            assert [card["id"] for card in cards] == [row["id"] for row in reversed(history)]
            preview = client.get("/api/recommendations/preview", params={"limit": 3})
            assert [card["bvid"] for card in preview.json()["items"]] == expected[:3]
            assert db.count_recommendations() == len(expected)
    finally:
        db.close()


def test_reshuffle_stays_ahead_of_the_previous_batch_and_feedback_tracks_its_id(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "reshuffle.db")
    db.initialize()
    try:
        _stock(db, "BVprior")
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            first = client.get("/api/recommendations").json()["items"]
            assert len(first) == 6
            _stock(db, "BVfresh")
            response = client.post("/api/recommendations/reshuffle", json={})
            assert response.status_code == 200
            new = response.json()["items"]
            assert len(new) == 6
            # Reproduce two batches landing in the same second.
            db.conn.execute("UPDATE recommendations SET created_at = '2026-06-01 09:00:00'")
            db.conn.commit()
            db.update_recommendation_feedback(new[1]["id"], feedback_type="dislike")
            saved = db.get_recommendation_by_id(new[1]["id"])
            assert saved and saved["bvid"] == new[1]["bvid"]
            assert saved["feedback_type"] == "dislike"
            preview = client.get("/api/recommendations/preview", params={"limit": 20})
            remaining = [new[0], *new[2:], *first]
            assert [(x["bvid"], x["id"]) for x in preview.json()["items"]] == [
                (x["bvid"], x["id"]) for x in remaining
            ]
            assert db.count_recommendations() == 12
    finally:
        db.close()


def test_partial_commit_preserves_first_duplicate_and_ranked_id_mapping(tmp_path: Path) -> None:
    db = Database(tmp_path / "partial.db")
    db.initialize()
    try:
        _stock(db, "BVpartial")
        db.insert_recommendation("BVpartial1", confidence=0.95)
        items = [
            {"bvid": bvid, "confidence": 0.9, "expression": f"文案 {i}"}
            for i, bvid in enumerate(
                ["BVpartial2", "BVpartial1", "BVpartial2", "BVmissing", "BVpartial0", "BVpartial4"]
            )
        ]
        result = db.persist_pool_serve(items, [str(item["bvid"]) for item in items])
        assert result.skipped_bvids == ("BVpartial1", "BVmissing")
        assert result.committed_bvids == ("BVpartial2", "BVpartial0", "BVpartial4")
        rows = db.get_recommendations(limit=3, exclude_processed=True)
        assert tuple(row["bvid"] for row in rows) == result.committed_bvids
        assert tuple(row["id"] for row in rows) == result.recommendation_ids
        assert [row["expression"] for row in rows] == ["文案 0", "文案 4", "文案 5"]
        assert db.count_recommendations() == 4
        db.update_recommendation_feedback(result.recommendation_ids[0], feedback_type="like")
        assert [row["bvid"] for row in db.get_recommendations(limit=2, exclude_processed=True)] == [
            "BVpartial0",
            "BVpartial4",
        ]
    finally:
        db.close()


def test_batch_anchor_is_private_and_single_inserts_stay_newest_first(tmp_path: Path) -> None:
    with closing(Database(tmp_path / "history.db")) as db:
        db.initialize()
        _stock(db, "BVlegacy")
        ids = [db.insert_recommendation(f"BVlegacy{i}", confidence=0.9) for i in range(2)]
        batch = ["BVlegacy2", "BVlegacy3"]
        result = db.persist_pool_serve(
            [{"bvid": bvid, "confidence": 0.9} for bvid in batch],
            batch,
        )
        db.conn.execute("UPDATE recommendations SET created_at = '2026-06-01 09:00:00'")
        db.conn.commit()
        feed = db.get_recommendations(exclude_processed=True)
        assert [row["id"] for row in feed] == [*result.recommendation_ids, *reversed(ids)]
        by_id = db.get_recommendation_by_id(result.recommendation_ids[-1])
        by_item = db.get_recommendation_by_identity(bvid=batch[-1])
        assert by_id and by_id == by_item
        assert "serve_batch_start_id" not in by_id
        assert all("serve_batch_start_id" not in row for row in feed)


@pytest.mark.parametrize("limit", [-1, 0, 1, 2])
def test_home_reads_only_through_the_last_needed_eligible_row(tmp_path: Path, limit: int) -> None:
    with closing(Database(tmp_path / "page.db")) as db:
        db.initialize()
        _stock(db, "BVpage")
        for i in range(6):
            db.insert_recommendation(f"BVpage{i}", confidence=0.9)
        db.conn.execute(
            "UPDATE content_cache SET temporal_class='breaking', temporal_confidence=0.95,"
            " published_at='2000-01-01T00:00:00Z' WHERE bvid IN ('BVpage5','BVpage3')"
        )
        db.conn.commit()
        materialized: list[str] = []

        def observe(cursor: sqlite3.Cursor, values: tuple[object, ...]) -> sqlite3.Row:
            row = sqlite3.Row(cursor, values)
            if {"bvid", "confidence"}.issubset(row.keys()):
                materialized.append(row["bvid"])
            return row

        db.conn.row_factory = observe
        page = db.get_recommendations(limit=limit, exclude_processed=True)
        assert [row["bvid"] for row in page] == ["BVpage4", "BVpage2"][: max(0, limit)]
        assert materialized == ["BVpage5", "BVpage4", "BVpage3", "BVpage2"][: 2 * max(0, limit)]


def test_reshuffle_keeps_the_liked_subject_after_conflicting_feedback_in_its_group(
    tmp_path: Path,
) -> None:
    with closing(Database(tmp_path / "contrast.db")) as db:
        db.initialize()
        for i, (topic, vote) in enumerate((("胶片冲洗", "like"), ("相机测评", "dislike"))):
            key = f"BVvoted{i}"
            db.cache_content(
                key,
                title=topic,
                topic_key=topic,
                topic_group="摄影",
                pool_status="shown",
                relevance_score=0.9,
                up_mid=10 + i,
            )
            rid = db.insert_recommendation(key, confidence=0.9)
            db.update_recommendation_feedback(rid, feedback_type=vote)
        # Keep the votes in the preference window after immediate repetition
        # fatigue has passed.
        for i in range(30):
            key = f"BVhistory{i}"
            db.cache_content(key, title=key, pool_status="shown", relevance_score=0.9)
            db.insert_recommendation(key, confidence=0.9)
        topics = ["胶片冲洗", "相机测评", "音乐", "历史", "天文", "建筑", "文物", "昆虫"]
        for i, topic in enumerate(topics):
            key = f"BVnext{i}"
            db.cache_content(
                key,
                title=topic,
                topic_key=topic,
                topic_group="摄影" if i < 2 else topic,
                source="search",
                up_mid=100 + i,
                style_key=("hands_on", "deep_focus", "daily_wander")[i % 3],
                pool_expression=f"看看{topic}",
                pool_topic_label=topic,
                relevance_score=0.89 if i == 0 else 0.9,
            )
        engine = RecommendationEngine(llm=None, database=db, curator=PoolCurator(db))
        app = create_app(database=db, soul_engine=_Soul(), recommendation_engine=engine)
        with closing(TestClient(app)) as client:
            response = client.post("/api/recommendations/reshuffle", json={})
            assert response.status_code == 200
            first = [card["bvid"] for card in response.json()["items"][:3]]
            assert first[0] == "BVnext0"
            assert "BVnext1" not in first
            preview = client.get("/api/recommendations/preview", params={"limit": 3})
            assert [card["bvid"] for card in preview.json()["items"]] == first
