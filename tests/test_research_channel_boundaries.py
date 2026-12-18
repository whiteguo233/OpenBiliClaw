"""Do not record a locally rejected action as a source result."""

from openbiliclaw.agent.research_channels import ResearchChannels
from openbiliclaw.agent.tools.registry import ToolResult


def test_blocked_supplement_does_not_overwrite_a_real_empty_result() -> None:
    state = ResearchChannels(("github", "v2ex"))
    query = {"platform": "github", "query": "exact literal"}
    state.observe(
        "search_platform_content",
        query,
        ToolResult(ok=True, content=""),
        {"items": [], "affirmative_empty": True, "scope_complete": True},
    )
    denied = ToolResult(ok=False, error="source_scope", content="未执行")
    state.observe("search_platform_content", {**query, "query": "changed keyword"}, denied, {})

    assert state.notes() == "github（本次检索范围内无匹配）"
    assert "无匹配" in state.summary("search_platform_content", query)
    assert not state.needs_read("github")


def test_blocked_non_requested_source_does_not_appear_as_failure() -> None:
    state = ResearchChannels(("github",))
    denied = ToolResult(ok=False, error="source_scope", content="未执行")
    state.observe("search_local_content", {"query": "outside"}, denied, {})
    state.observe("read_content", {"url": "https://www.v2ex.com/t/12"}, denied, {})

    assert not state.searches and not state.read_failures
    assert state.notes() == ""


def test_actual_search_and_read_failures_still_report_coverage() -> None:
    state = ResearchChannels(("github",))
    query = {"platform": "github", "query": "exact literal"}
    state.observe(
        "search_platform_content",
        query,
        ToolResult(ok=False, content="", error="source_unavailable", reason="rate_limited"),
        {},
    )
    state.observe(
        "read_content",
        {"url": "https://github.com/pallets/click"},
        ToolResult(ok=False, content="", error="source_identity"),
        {},
    )
    assert "达到请求限额" in state.notes()
    assert "部分链接未能读取原文" in state.notes()
