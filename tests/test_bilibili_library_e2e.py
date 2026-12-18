"""Exercise the new content-library tab in real desktop and mobile Web Chromium."""

import socket
import threading
import time

import pytest
import uvicorn

from .test_bilibili_library import mirror_app  # noqa: F401, F811

playwright = pytest.importorskip("playwright.sync_api")


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_read_only_bilibili_mirror_in_library(mirror_app, mobile):  # noqa: F811
    app, db, upstream = mirror_app
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical"))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    base = f"http://127.0.0.1:{sock.getsockname()[1]}"
    worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 390 if mobile else 1250, "height": 900})
            requests = []
            page.on(
                "request",
                lambda request: (
                    requests.append(request.url)
                    if "/api/bilibili/library/" in request.url
                    else None
                ),
            )
            page.goto(base + ("/m/" if mobile else "/web/") + "#library/bilibili")
            panel = page.locator(".bili-mirror")
            select = panel.get_by_role("button", name="读取 B 站收藏夹")
            playwright.expect(select).to_be_visible()
            assert requests == []
            select.click()
            panel.get_by_label("<b>代码</b>（1）", exact=True).check()
            panel.get_by_label("B 站稍后再看", exact=True).check()
            panel.get_by_role("button", name="更新选中的快照").click()
            favorite = panel.get_by_role("link", name="<img src=x onerror=alert(1)>", exact=True)
            playwright.expect(favorite).to_have_attribute(
                "href", "https://www.bilibili.com/video/BV1AAAAAA001"
            )
            playwright.expect(panel.get_by_role("link", name="队列视频")).to_be_visible()
            assert panel.locator("img").count() == 0
            assert len(requests) == 2
            page.reload()
            playwright.expect(select).to_be_visible()
            assert len(requests) == 2
            select.click()
            playwright.expect(favorite).to_be_visible()
            assert len(requests) == 3
            upstream.mode = "inconsistent"
            panel.get_by_role("button", name="更新选中的快照").click()
            playwright.expect(
                panel.get_by_text("本次读取不完整，保留上次快照", exact=False)
            ).to_be_visible()
            playwright.expect(favorite).to_be_visible()
            assert db.list_saved_memberships("favorite") == []
            assert db.list_saved_memberships("watch_later") == []
            browser.close()
    finally:
        server.should_exit = True
        worker.join(timeout=5)
