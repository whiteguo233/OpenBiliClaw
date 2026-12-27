"""Replay first-page ranking, explicit feedback and discovery offline.

Run with `python -m scripts.benchmark_recommendation_quality`. Labels are
fixed with the fictional pool, independently of the acquisition strategy.
These counts describe the fixtures, not a prediction of user engagement.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, Never

from openbiliclaw.recommendation.curator import PoolCurator
from openbiliclaw.recommendation.engine import RecommendationEngine
from openbiliclaw.soul.profile import InterestTag, PreferenceLayer, SoulProfile
from openbiliclaw.storage.database import Database

_SOURCES = ("search", "trending", "related_chain", "explore")


@dataclass(frozen=True)
class _Card:
    subject: str
    group: str
    score: float
    label: Literal["interest", "adjacent", "other", "similar"]
    creator: int = 0
    series: str = ""


# A birdwatcher who enjoys darkroom work and older architecture. The adjacent
# labels connect those interests to sound recording, optics and conservation.
# Some distractors score above genuine matches, as in an imperfect evaluator.
_POOL = (
    _Card("候鸟迁徙", "观鸟", 0.95, "interest"),
    _Card("胶片显影", "摄影", 0.94, "interest"),
    _Card("鸟鸣采集", "声音", 0.93, "adjacent"),
    _Card("木拱桥修缮", "古建筑", 0.92, "interest"),
    _Card("手工制镜", "光学", 0.90, "adjacent"),
    _Card("陶器拼合", "文物修复", 0.89, "adjacent"),
    _Card("湿地水鸟", "观鸟", 0.88, "interest"),
    _Card("街头篮球", "运动", 0.91, "other"),
    _Card("相纸放大", "摄影", 0.86, "interest"),
    _Card("车展速报", "汽车", 0.78, "other"),
    _Card("咖啡拉花", "饮品", 0.72, "other"),
    _Card("舞台混剪", "娱乐", 0.70, "other"),
    _Card("数码开箱", "数码", 0.65, "other"),
    _Card("海钓入门", "钓鱼", 0.62, "other"),
)

# The same author, franchise and fine topic each occur on a different card.
_TARGET = _Card("器材跑分", "数码", 0.92, "similar", 91, "器材擂台")
_AFTER = (
    _Card("镜头开箱", "购物", 0.97, "similar", creator=91),
    _Card("机身评比", "测评", 0.96, "similar", series="器材擂台"),
    _Card("器材跑分", "电子", 0.95, "similar"),
    *_POOL[1:6],
)


@dataclass
class QualityReport:
    """Raw counts across the first three slots of each screen and paired run."""

    screens: int = 0
    top_slots: int = 0
    matches: int = 0
    home_matches: int = 0
    reshuffle_matches: int = 0
    reopened_matches: int = 0
    model_requests: int = 0
    order_errors: int = 0
    repeated_items: int = 0
    repeated_groups: int = 0
    feedback_pairs: int = 0
    similar_before: int = 0
    similar_after: int = 0
    adjacent_hits: int = 0
    screens_with_discovery: int = 0


@dataclass
class _ModelCounter:
    calls: int = 0

    async def complete_structured_task(self, **kwargs: object) -> Never:
        self.calls += 1
        raise RuntimeError("Only precomputed copy is available in this replay")


def _profile() -> SoulProfile:
    return SoulProfile(
        preferences=PreferenceLayer(
            interests=[
                InterestTag(name=topic, category="爱好", weight=0.9)
                for topic in ("观鸟", "胶片摄影", "古建筑")
            ]
        )
    )


def _stock(
    db: Database, cards: tuple[_Card, ...], offset: int, *, prefix: str = "BVfixture"
) -> dict[str, _Card]:
    labels: dict[str, _Card] = {}
    for i, card in enumerate(cards):
        key = f"{prefix}{i}"
        db.cache_content(
            key,
            title=card.subject,
            topic_key=card.subject,
            topic_group=card.group,
            source=_SOURCES[(i + offset) % len(_SOURCES)],
            relevance_score=card.score,
            up_mid=card.creator or 100 + i,
            franchise_key=card.series,
            style_key=("hands_on", "deep_focus", "daily_wander")[i % 3],
            pool_expression=f"一起看{card.subject}",
            pool_topic_label=card.group,
            temporal_class="unknown",
            temporal_confidence=0.0,
            temporal_reason="",
            temporal_validity_mode="none",
            temporal_valid_until="",
            temporal_scope="none",
            temporal_evidence="",
            temporal_state="unknown",
        )
        labels[key] = card
    return labels


async def _screens(path: Path, offset: int, report: QualityReport, model: _ModelCounter) -> None:
    with closing(Database(path)) as db:
        db.initialize()
        labels = _stock(db, _POOL, offset)
        engine = RecommendationEngine(llm=model, database=db, curator=PoolCurator(db))
        profile = _profile()
        seen: set[str] = set()
        for first in (True, False):
            batch = (
                await engine.serve(profile, limit=5)
                if first
                else await engine.reshuffle_recommendations(profile=profile, limit=5)
            )
            ranked = [rec.content.bvid for rec in batch]
            stored = db.get_recommendations(limit=5, exclude_processed=True)
            reopened = [row["bvid"] for row in stored]
            report.order_errors += reopened != ranked
            report.reopened_matches += sum(
                labels[key].label in ("interest", "adjacent") for key in reopened[:3]
            )
            # A home load reads history, while reshuffle returns the batch directly.
            visible = reopened if first else ranked
            report.repeated_items += len(visible) - len(set(visible) - seen)
            seen.update(visible)
            top = [labels[key] for key in visible[:3]]
            report.screens += 1
            report.top_slots += len(top)
            report.repeated_groups += len(top) - len({c.group for c in top})
            matches = sum(c.label in ("interest", "adjacent") for c in top)
            if first:
                report.home_matches += matches
            else:
                report.reshuffle_matches += matches
            report.matches += matches
            adjacent = sum(c.label == "adjacent" for c in top)
            report.adjacent_hits += adjacent
            report.screens_with_discovery += adjacent > 0


async def _after_action(path: Path, offset: int, model: _ModelCounter, *, dislike: bool) -> int:
    with closing(Database(path)) as db:
        db.initialize()
        _stock(db, (_TARGET,), offset, prefix="BVtarget")
        engine = RecommendationEngine(llm=model, database=db, curator=PoolCurator(db))
        profile = _profile()
        (target,) = await engine.serve(profile, limit=1)
        if dislike:
            db.update_recommendation_feedback(target.recommendation_id, feedback_type="dislike")
        labels = _stock(db, _AFTER, offset)
        batch = await engine.reshuffle_recommendations(profile=profile, limit=5)
        if len(batch) < 3:
            raise RuntimeError("Feedback comparison requires three visible results in each arm")
        return sum(labels[rec.content.bvid].label == "similar" for rec in batch[:3])


async def run_quality_benchmark() -> QualityReport:
    """Use isolated pools for matched, independent control and dislike cases."""
    report = QualityReport()
    model = _ModelCounter()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for i in range(len(_SOURCES)):
            await _screens(root / f"home{i}.db", i, report, model)
            report.similar_before += await _after_action(
                root / f"control{i}.db", i, model, dislike=False
            )
            report.similar_after += await _after_action(
                root / f"dislike{i}.db", i, model, dislike=True
            )
            report.feedback_pairs += 1
    report.model_requests = model.calls
    return report


if __name__ == "__main__":
    print(json.dumps(asdict(asyncio.run(run_quality_benchmark())), sort_keys=True, indent=2))
