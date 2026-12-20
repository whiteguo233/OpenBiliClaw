"""Clicked recommendation feedback through both Chromium browser surfaces."""

from pathlib import Path

import pytest

from openbiliclaw.api.app import create_app
from openbiliclaw.memory.manager import MemoryManager

from .test_bilibili_library_e2e import served
from .test_content_history import _click, _database, _recommendation

playwright = pytest.importorskip("playwright.sync_api")


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_can_like_a_clicked_recommendation_from_history(tmp_path: Path, mobile: bool) -> None:
    database = _database(tmp_path)
    id_ = _recommendation(database, "BV1LIKEABLE", "历史推荐")
    _click(database, id_, "BV1LIKEABLE")
    _click(database, 99999, "BV1STALE")
    memory = MemoryManager(tmp_path / "data", database=database)
    memory.initialize()
    app = create_app(database=database, memory_manager=memory, soul_engine=object())
    with served(app) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390 if mobile else 1250, "height": 900})
        page.route(
            "**/*",
            lambda route: (
                route.continue_() if route.request.url.startswith(base) else route.abort()
            ),
        )
        page.goto(base + ("/m/" if mobile else "/web/") + "#library/history")
        clicked = page.locator('[data-history-category="clicked"]')
        like = clicked.locator("[data-history-like]")
        like.wait_for()
        assert like.count() == 1
        with page.expect_response(
            lambda response: response.url == base + "/api/feedback"
        ) as receipt:
            like.click()
        assert receipt.value.status == 200
        playwright.expect(like).to_have_text("已点赞")
        playwright.expect(like).to_be_disabled()
        page.reload()
        playwright.expect(like).to_have_text("已点赞")
        assert len(memory.query_events(event_types=["feedback"], limit=10)) == 1
        browser.close()
