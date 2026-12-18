"""Exact regressions for claims reproduced by live Deep Research QA."""

import pytest

from openbiliclaw.agent.research_claims import claim_gap

V2EX = "https://www.v2ex.com/t/1260844"
SECOND = "https://example.org/second"
CLICK = "https://github.com/pallets/click"
USE_CASE = '适合的场景：让 agent 重构某段代码、修某个函数的 bug、解释某几行 —— 你只需要"指"给它看。'
CLI = "Click is a Python package for creating composable command line interfaces."
DENIAL = f"原文中并未列出作者明确的使用场景，[来源]({V2EX})。"


@pytest.mark.parametrize(
    "excerpt",
    (
        USE_CASE,
        "## 适合的场景\n\n- 将选中的文件位置交给代理解释。",
        "Use cases: send exact file locations to a coding assistant for explanation.",
    ),
)
def test_explicit_example_contradicts_denial(excerpt: str) -> None:
    assert claim_gap(DENIAL, {V2EX: excerpt})


@pytest.mark.parametrize(
    "excerpt",
    (
        "适合的场景：",
        "适合的场景：暂无示例，等待补充。",
        f"```text\n{USE_CASE}\n```",
        "文档中计划新增真实案例，但目前没有列出。",
    ),
)
def test_missing_or_code_example_does_not_manufacture_conflict(excerpt: str) -> None:
    assert not claim_gap(DENIAL, {V2EX: excerpt})


def test_denial_checks_cited_source_not_other_articles() -> None:
    assert not claim_gap(
        DENIAL,
        {V2EX: "这里只给出背景介绍。", SECOND: USE_CASE},
    )


def test_qualified_uncertainty_is_not_global_denial() -> None:
    answer = f"我无法确认帖子是否列出了使用场景。[来源]({V2EX})"
    assert not claim_gap(answer, {V2EX: USE_CASE})


@pytest.mark.parametrize(
    "claim",
    (
        "Click 可以路由 HTTP 请求。",
        "Click 是一个网络应用开发框架。",
        "Click supports routing HTTP requests.",
    ),
)
def test_unsupported_web_claim_cannot_hide_in_an_alternate_word_order(claim: str) -> None:
    assert claim_gap(f"{claim}[来源]({CLICK})", {CLICK: CLI})


@pytest.mark.parametrize(
    ("claim", "excerpt"),
    (
        ("这个项目可以路由 HTTP 请求。", "The software routes HTTP requests."),
        ("这个项目是一个网络应用开发框架。", "This project is a web application framework."),
        ("这个项目不能路由 HTTP 请求。", "这个项目不支持HTTP路由。"),
    ),
)
def test_supported_web_capability_survives_variants(claim: str, excerpt: str) -> None:
    assert not claim_gap(f"{claim}[来源]({SECOND})", {SECOND: excerpt})
