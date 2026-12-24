"""Opt-in Chromium E2E for the Bilibili page's recommendation launcher.

Build `extension/` first, then use `BILI_EXTENSION_E2E=1 pytest
tests/test_bili_page_entry_browser_e2e.py`. Uses a fresh browser, intercepted
Bilibili pages and a real HTTP loopback fixture; no site login or writes.
"""

from __future__ import annotations

import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.test_bili_extension_browser_e2e import resolve_chrome_executable

pytestmark = pytest.mark.skipif(
    os.environ.get("BILI_EXTENSION_E2E") != "1",
    reason="BILI_EXTENSION_E2E=1 not set",
)


class _BackendFixture(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self._respond()

    def do_POST(self) -> None:
        self._respond()

    def _respond(self) -> None:
        if self.path == "/web/":
            data = b"<h1>OpenBiliClaw recommendation fixture</h1>"
            kind = "text/html"
        else:
            data = b"{}"
            kind = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


def test_bili_page_entry_opens_existing_web_only_after_opt_in(tmp_path: Path) -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    extension = Path(__file__).resolve().parents[1] / "extension"
    worker_path = "/dist/background/service-worker.js"
    if not (extension / worker_path.lstrip("/")).is_file():
        pytest.fail("Build extension/ with npm run build before running browser E2E.")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _BackendFixture)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with playwright.sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(
                str(tmp_path / "chromium"),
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
                sw = next((w for w in context.service_workers if w.url.endswith(worker_path)), None)
                if sw is None:
                    sw = context.wait_for_event("serviceworker", timeout=15000)
                assert sw.url.endswith(worker_path)
                extension_id = sw.url.split("/")[2]
                port = int(httpd.server_address[1])
                sw.evaluate(
                    "(port) => chrome.storage.local.set({popup_backend_endpoint: "
                    "{scheme: 'http', host: '127.0.0.1', port}})",
                    port,
                )
                context.route(
                    "https://www.bilibili.com/**",
                    lambda route: route.fulfill(
                        body="<title>Bilibili fixture</title><main>Original feed</main>",
                        content_type="text/html",
                        headers={"Content-Security-Policy": "style-src 'none'"},
                    ),
                )
                page = context.new_page()
                with page.expect_console_message(
                    predicate=lambda msg: "Bilibili behavior collector initialized" in msg.text,
                    timeout=10000,
                ):
                    page.goto("https://www.bilibili.com/")
                entry = page.locator("openbiliclaw-page-entry")
                playwright.expect(entry).to_have_count(0)
                playwright.expect(page.get_by_text("Original feed")).to_be_visible()

                popup = context.new_page()
                popup.goto(f"chrome-extension://{extension_id}/popup/popup.html")
                popup.locator("#settingsGear").click()
                popup.locator("#settingsTabGeneral").click()
                flag = popup.locator("#cfgBiliPageEntry")
                playwright.expect(flag).to_be_enabled()
                playwright.expect(flag).not_to_be_checked()
                flag.check()
                playwright.expect(entry).to_be_visible()

                # Programmatic events on the page-owned host cannot open a tab.
                num_pages = len(context.pages)
                entry.evaluate("(el) => el.click()")
                assert len(context.pages) == num_pages

                # User-like input reaches the native button inside the closed shadow.
                with context.expect_page() as opened:
                    page.bring_to_front()
                    entry.click()
                recommendation = opened.value
                assert recommendation.url == f"http://127.0.0.1:{port}/web/"
                playwright.expect(
                    recommendation.get_by_text("OpenBiliClaw recommendation fixture")
                ).to_be_visible()
                recommendation.close()
                playwright.expect(page.get_by_text("Original feed")).to_be_visible()

                page.evaluate("history.pushState({}, '', '/zh-Hans')")
                playwright.expect(entry).to_be_visible()
                page.evaluate("history.pushState({}, '', '/list/watchlater')")
                playwright.expect(entry).to_have_count(0)
                page.evaluate("history.pushState({}, '', '/video/BV1r74y1e7Xp/')")
                playwright.expect(entry).to_be_visible()
                page.goto("https://www.bilibili.com/video/BV1r74y1e7Xp/?openbiliclaw_bili_task=1")
                playwright.expect(entry).to_have_count(0)
                page.goto("https://www.bilibili.com/video/BV1r74y1e7Xp/")
                playwright.expect(entry).to_be_visible()

                popup.bring_to_front()
                flag.uncheck()
                playwright.expect(entry).to_have_count(0)
            finally:
                context.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
