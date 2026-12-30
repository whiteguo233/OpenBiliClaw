"""Clicked recommendation feedback through both Chromium browser surfaces."""

from pathlib import Path

import pytest
from fastapi import FastAPI

from openbiliclaw.api.app import create_app
from openbiliclaw.memory.manager import MemoryManager

from .test_bilibili_library_e2e import served
from .test_content_history import _click, _database, _recommendation

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.usefixtures("isolated_api_runtime")


class _OfflineProjectStats:
    """The desktop shell requests star counts independently of history feedback."""

    async def get_snapshot(self) -> dict[str, object]:
        return {"github_stars": None, "stale": True, "source": "unavailable"}


def _history_app(tmp_path: Path) -> tuple[FastAPI, MemoryManager]:
    database = _database(tmp_path)
    recommendation_id = _recommendation(database, "BV1LIKEABLE", "历史推荐")
    _click(database, recommendation_id, "BV1LIKEABLE")
    _click(database, 99999, "BV1STALE")
    memory = MemoryManager(tmp_path / "data", database=database)
    memory.initialize()
    app = create_app(
        database=database,
        memory_manager=memory,
        soul_engine=object(),
        project_stats_service=_OfflineProjectStats(),
    )
    assert app.state.active_runtime_data_path == (tmp_path / "data").resolve()
    return app, memory


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_can_like_a_clicked_recommendation_from_history(tmp_path: Path, mobile: bool) -> None:
    app, memory = _history_app(tmp_path)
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


@pytest.mark.integration
def test_can_like_from_installed_extension_history(tmp_path: Path) -> None:
    """Real unpacked extension against isolated HTTP app, no platform requests."""
    import os

    from .test_bili_extension_browser_e2e import resolve_chrome_executable

    if os.environ.get("BILI_EXTENSION_E2E") != "1":
        pytest.skip("BILI_EXTENSION_E2E=1 not set")
    extension = Path(__file__).resolve().parents[1] / "extension"
    worker_path = "/dist/background/service-worker.js"
    for asset in (worker_path.lstrip("/"), "popup/shared/i18n.js", "popup/locales/zh-Hans.json"):
        assert (extension / asset).is_file(), f"Missing {asset}. Run npm run build in extension/"
    app, memory = _history_app(tmp_path)
    with served(app) as base, playwright.sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            str(tmp_path / "chrome"),
            executable_path=str(resolve_chrome_executable()),
            headless=False,
            args=[
                f"--disable-extensions-except={extension}",
                f"--load-extension={extension}",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
        try:
            worker = next((w for w in context.service_workers if w.url.endswith(worker_path)), None)
            if worker is None:
                worker = context.wait_for_event("serviceworker", timeout=15000)
            worker.evaluate(
                "(port) => chrome.storage.local.set({popup_backend_endpoint: "
                "{scheme: 'http', host: '127.0.0.1', port}})",
                int(base.rsplit(":", 1)[-1]),
            )
            context.route(
                "http*://**",
                lambda route: (
                    route.continue_() if route.request.url.startswith(base + "/") else route.abort()
                ),
            )
            popup = context.new_page()
            popup.goto(f"chrome-extension://{worker.url.split('/')[2]}/popup/popup.html")
            popup.locator("#tabLibrary").click()
            popup.locator("#tabHistory").click()
            like = popup.locator("#historySections [data-history-like]")
            playwright.expect(like).to_have_count(1)
            with popup.expect_response(
                lambda response: response.url == base + "/api/feedback"
            ) as receipt:
                like.click()
            assert receipt.value.status == 200
            playwright.expect(like).to_have_text("已点赞")
            popup.reload()
            popup.locator("#tabLibrary").click()
            popup.locator("#tabHistory").click()
            playwright.expect(like).to_have_text("已点赞")
            playwright.expect(like).to_be_disabled()
            assert len(memory.query_events(event_types=["feedback"], limit=10)) == 1
        finally:
            context.close()
