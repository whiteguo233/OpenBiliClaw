"""Recommendation-output exclusion policy regressions."""

from openbiliclaw.recommendation.exclusion import (
    DislikeMatcher,
    PoolServeBackfill,
    dislike_term_scope,
    disliked_topics_digest,
    filter_recommendation_rows,
    partition_disliked_items,
    phrase_dislike_terms,
    recommendation_row_matches,
    recommendation_row_matches_exact,
)


def test_backfill_treats_a_raw_seen_bvid_as_bilibili_only() -> None:
    rows = [
        {"source_platform": "yt", "bvid": "BVshared"},
        {"source_platform": "bili", "bvid": "BVwatched"},
        {"bvid": "BVlegacy"},
    ]
    seen = {"BVshared", "BVwatched", "BVlegacy"}
    batch = PoolServeBackfill(2, frozenset(), ())
    assert batch.eligible(rows, seen) == [rows[0]]
    assert batch.shortfall(rows, seen) == 1
    assert not PoolServeBackfill(2, frozenset({"BVshared"}), ()).eligible(rows, seen)


def test_dislike_matcher_keeps_one_policy_while_streaming_individual_rows() -> None:
    topics = ["科普", " 手柄 开箱 ", "攻略\x00试读", "A+B?"]
    matcher = DislikeMatcher(topics)
    topics.clear()
    assert matcher.match({"title": "科普短片"}) is None
    assert matcher.match({"topic_group": "科 普", "title": "手柄开箱"}) == "exact"
    assert matcher.match({"tags": '["手柄 开箱记录"]'}) == "phrase"
    assert matcher.match({"title": "手柄", "topic": "开箱"}) is None
    assert matcher.match({"title": "攻略", "topic": "试读"}) is None
    assert matcher.match({"title": "攻略\x00试读"}) == "phrase"
    assert matcher.match({"description": "a+b? 实验"}) == "phrase"
    assert matcher.match({"description": "aaab"}) is None
    assert DislikeMatcher(topics).match({"topic": "科普"}) is None


def test_interest_name_matches_like_a_structured_topic_including_hashtags() -> None:
    matcher = DislikeMatcher(["科普", "抽奖直播", "AI", "C#", "独有\x00标签", "#短词"])
    for label, expected in (
        ("科 普", "exact"),
        ("天文科普", None),
        (" # A I # ", "exact"),
        ("＃ai＃", "exact"),
        ("C#", "exact"),
        ("C", None),
        ("短词", None),
        ("#短词", "exact"),
        ("# #短词# #", None),
        ("# #短词 #", "exact"),
        ("抽奖 直播预告", "phrase"),
        ("#抽奖直播#", "exact"),
        ("我的独有\x00标签", "phrase"),
        ("", None),
    ):
        assert matcher.match_topic(label) == expected
        topic = label.strip()
        fields = {"topic": topic}
        if topic.startswith(("#", "＃")):
            fields["topic_key"] = topic.strip("#＃")
        assert matcher.match(fields) == expected
    assert DislikeMatcher([]).match_topic("AI") is None


def test_filters_exact_structured_topic_and_keeps_unrelated_rows() -> None:
    rows = [
        {"id": 1, "title": "办公室拉伸", "topic_group": "运动康复"},
        {"id": 2, "title": "SQLite 查询优化", "topic_group": "数据库"},
    ]

    result = filter_recommendation_rows(rows, ["运动康复"])

    assert [row["id"] for row in result] == [2]


def test_filters_fuzzy_match_when_safe_alternative_exists() -> None:
    rows = [
        {"id": 1, "title": "运动康复的居家训练指南"},
        {"id": 2, "title": "从零搭建个人知识库"},
    ]

    result = filter_recommendation_rows(rows, ["运动康复"])

    assert [row["id"] for row in result] == [2]


def test_cached_copy_still_checks_the_original_pool_label_after_rewording() -> None:
    rows = [
        {"id": 1, "topic": "居家训练", "pool_topic_label": "肩部运动 康复练习"},
        {"id": 2, "topic": "天文", "pool_topic_label": "天文科普"},
        {"id": 3, "topic": "编译原理", "pool_topic_label": "编译器"},
    ]
    terms = ["运动康复", "科普"]

    assert filter_recommendation_rows(rows, terms) == rows[1:]
    assert filter_recommendation_rows(rows[:1], terms, restore_on_total_fuzzy_match=False) == []
    assert filter_recommendation_rows(rows[:1], terms) == rows[:1]


def test_escaped_tags_match_live_tags_without_joining_unrelated_tags() -> None:
    rows = [
        {"id": 1, "tags": ["运动康复"]},
        {"id": 2, "tags": r'["\u8fd0\u52a8\u5eb7\u590d"]'},
        {"id": 3, "tags": '["运动", "康复"]'},
        {"id": 4, "tags": "运动康复"},
    ]

    assert filter_recommendation_rows(rows, ["运动康复"]) == [rows[2]]


def test_total_fuzzy_wipeout_restores_exact_safe_rows_to_avoid_false_positive_starvation() -> None:
    rows = [
        {"id": 1, "title": "视频里的数据库原理", "topic_group": "数据库"},
        {"id": 2, "title": "视频里的编译器设计", "topic_group": "编译器"},
    ]

    result = filter_recommendation_rows(rows, ["视频"])

    assert [row["id"] for row in result] == [1, 2]


def test_single_item_push_does_not_restore_a_fuzzy_dislike_match() -> None:
    rows = [{"id": 1, "title": "运动康复的居家训练指南"}]

    result = filter_recommendation_rows(
        rows,
        ["运动康复"],
        restore_on_total_fuzzy_match=False,
    )

    assert result == []


def test_partition_retains_original_order_and_never_restores_an_exact_match() -> None:
    cards = [
        {"title": "视频剪辑", "topic_group": "剪辑"},
        {"title": "视频拍摄", "topic_group": " 摄影 "},
        {"title": "运动康复的注意事项", "topic_group": "运动康复"},
        {"title": "一部视频", "topic_group": "电影"},
        {"title": "养花", "topic_group": "园艺"},
    ]
    topics = [" 摄影", "运 动 康 复", "视频", " 视 频 "]
    safe, fuzzy = partition_disliked_items(range(len(cards)), topics, fields=cards.__getitem__)
    assert safe == [4]
    assert fuzzy == [0, 3]
    assert filter_recommendation_rows(cards[:-1], topics) == [cards[0], cards[3]]


def test_dislike_digest_is_order_independent_and_changes_with_policy() -> None:
    first = disliked_topics_digest(["运动康复", "营销软文"])
    reordered = disliked_topics_digest([" 营销软文 ", "运动康复", "运动康复"])
    changed = disliked_topics_digest(["运动康复"])

    assert first == reordered
    assert first != changed


# --- Scope discipline: bare category words are labels, not prose filters ----
#
# Origin (2026-11-04): one video literally titled "科普" was disliked once.
# The analyzer stored the bare category word, and the substring rule then
# removed 198 cached rows — including 天文科普 items the same profile still
# listed as interests.


def test_bare_nouns_are_category_terms_but_compounds_are_phrases() -> None:
    assert dislike_term_scope("科普") == "category"
    assert dislike_term_scope("崩坏") == "category"
    assert dislike_term_scope("综艺") == "category"
    # Existing topic exclusions keep working: four characters can distinguish
    # a pattern from its parent category.
    assert dislike_term_scope("运动康复") == "phrase"
    assert dislike_term_scope("五分钟讲清式内容") == "phrase"
    # A qualifier marker makes even a short term a phrase.
    assert dislike_term_scope("标题党") == "phrase"


def test_phrase_selection_normalizes_and_drops_bare_nouns() -> None:
    assert phrase_dislike_terms(["科普", " 运动康复 ", "崩坏"]) == ["运动康复"]


def test_bare_category_does_not_substring_match_a_title() -> None:
    row = {"title": "【硬核科普】从零开始认识显卡", "topic_group": "科技"}

    assert recommendation_row_matches(row, ["科普"]) is False


def test_bare_category_still_excludes_an_exact_structured_topic() -> None:
    row = {"title": "某条被清池的内容", "topic": "科普", "topic_group": "科普"}

    assert recommendation_row_matches_exact(row, ["科普"]) is True
    assert recommendation_row_matches(row, ["科普"]) is True


def test_structured_topic_match_is_equality_not_containment() -> None:
    row = {"title": "天文科普：黑洞有多大", "topic": "科学科普"}

    assert recommendation_row_matches_exact(row, ["科普"]) is False


def test_filter_keeps_liked_topic_rows_when_dislike_is_a_bare_parent() -> None:
    rows = [
        {"id": 1, "title": "天文科普：黑洞有多大"},
        {"id": 2, "title": "健康科普：睡眠周期的真相"},
        {"id": 3, "title": "一条真的被标记不喜欢的内容", "topic": "科普"},
    ]

    result = filter_recommendation_rows(rows, ["科普"])

    assert [row["id"] for row in result] == [1, 2]


def test_filter_still_drops_phrase_matches() -> None:
    rows = [
        {"id": 1, "title": "普通的一条内容"},
        {"id": 2, "title": "五分钟讲清式内容：三分钟看完相对论"},
    ]

    result = filter_recommendation_rows(rows, ["五分钟讲清式内容"])

    assert [row["id"] for row in result] == [1]


def test_author_names_match_separately_across_cached_and_live_cards() -> None:
    from openbiliclaw.discovery.engine import DiscoveredContent
    from openbiliclaw.recommendation.engine import RecommendationEngine

    content = DiscoveredContent(up_name="低价速成", author_name="课程预告站")
    row = {"up_name": content.up_name, "author_name": content.author_name}
    for term, hit in (("低价速成", True), ("课程预告", True), ("速成课程", False), ("课程", False)):
        assert recommendation_row_matches(row, [term]) is hit
        assert DislikeMatcher([term]).match(row) == ("phrase" if hit else None)
        assert RecommendationEngine._matches_disliked_topic(content, [term]) is hit


def test_engine_serve_filter_uses_the_same_scope_rule() -> None:
    """Live content and stored rows must apply the same scope rule."""

    from openbiliclaw.discovery.engine import DiscoveredContent
    from openbiliclaw.recommendation.engine import RecommendationEngine

    prose_hit = DiscoveredContent(title="【硬核科普】从零开始认识显卡")
    assert RecommendationEngine._matches_disliked_topic(prose_hit, ["科普"]) is False

    exact_hit = DiscoveredContent(title="一条内容", topic_key="科普")
    assert RecommendationEngine._matches_disliked_topic(exact_hit, ["科普"]) is True
