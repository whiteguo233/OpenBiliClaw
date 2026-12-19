"""Exercise the new content-library tab in real desktop and mobile Web Chromium."""

import socket
import threading
import time
from contextlib import contextmanager

import pytest
import uvicorn

from .test_bilibili_library import A, B, C, mirror_app, sync_app  # noqa: F401, F811

playwright = pytest.importorskip("playwright.sync_api")


@contextmanager
def served(app):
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
        yield base
    finally:
        server.should_exit = True
        worker.join(timeout=5)


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_read_only_bilibili_mirror_in_library(mirror_app, mobile):  # noqa: F811
    app, db, upstream = mirror_app
    with served(app) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390 if mobile else 1250, "height": 900})
        requests = []
        page.on(
            "request",
            lambda request: (
                requests.append(request.url) if "/api/bilibili/library/" in request.url else None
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


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_bidirectional_bilibili_library_through_real_web(sync_app, mobile):  # noqa: F811
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, _ = sync_app
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C, title="本地导出样本"))
    with served(app) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 390 if mobile else 1250, "height": 900})
        requests = []
        page.on(
            "request",
            lambda req: (
                requests.append(req.post_data_json)
                if req.url.rsplit("/", 1)[-1] in ("membership", "reconcile")
                else None
            ),
        )
        page.goto(base + ("/m/" if mobile else "/web/") + "#library/bilibili")
        panel = page.locator(".bili-mirror")
        panel.get_by_role("button", name="读取 B 站收藏夹").click()
        panel.get_by_label("<b>代码</b>（1）", exact=True).check()
        panel.get_by_label("B 站稍后再看", exact=True).check()
        refresh = panel.get_by_role("button", name="更新选中的快照")
        refresh.click()

        source = panel.get_by_role("heading", name="B 站收藏夹 · <b>代码</b>").locator("..")
        later = panel.get_by_role("heading", name="B 站稍后再看", exact=True).locator("..")
        remote_favorite = source.get_by_role("link", name=f"视频 {A}").locator("..")
        page.once("dialog", lambda dialog: dialog.dismiss())
        remote_favorite.get_by_role("button", name="从 B 站移除").click()
        assert writes == [] and requests == []

        page.once("dialog", lambda dialog: dialog.accept())
        remote_favorite.get_by_role("button", name="加入本地").click()
        playwright.expect(panel.get_by_role("status")).to_have_text("本地清单已更新。")
        assert db.get_saved_membership("favorite", f"bilibili:{A}") is not None
        assert writes == []

        page.once("dialog", lambda dialog: dialog.accept())
        source.get_by_role("button", name="批量加入 B 站（1 条）").click()
        playwright.expect(panel.get_by_role("status")).to_have_text(
            "B 站已接受操作，更新快照可核对结果。"
        )
        assert remote["favorite"] == {A, C}
        assert len(writes) == 1
        refresh.click()
        playwright.expect(source.get_by_role("link", name=f"视频 {C}")).to_be_visible()

        page.once("dialog", lambda dialog: dialog.accept())
        later.get_by_role("link", name=f"视频 {B}").locator("..").get_by_role(
            "button", name="加入本地"
        ).click()
        playwright.expect(panel.get_by_role("status")).to_have_text("本地清单已更新。")
        assert db.get_saved_membership("watch_later", f"bilibili:{B}") is not None
        page.once("dialog", lambda dialog: dialog.accept())
        later.get_by_role("link", name=f"视频 {B}").locator("..").filter(
            has=page.get_by_role("button", name="从 B 站移除")
        ).get_by_role("button", name="从 B 站移除").click()
        playwright.expect(panel.get_by_role("status")).to_have_text(
            "B 站已接受操作，更新快照可核对结果。"
        )
        assert remote["watch_later"] == set()
        assert db.get_saved_membership("watch_later", f"bilibili:{B}") is not None
        assert len(writes) == 2
        assert [req["action"] for req in requests] == [
            "add_local",
            "add_remote",
            "add_local",
            "remove_remote",
        ]
        assert requests[1]["bvids"] == [C]
        assert all(req["confirmed"] is True for req in requests)
        browser.close()
