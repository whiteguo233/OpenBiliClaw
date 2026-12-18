"""Chromium exercises both installed Web entrypoints against a temporary backend."""

import json
import socket
import threading
import time

import pytest
import uvicorn

from .test_api_auth import _build_app

playwright = pytest.importorskip("playwright.sync_api")


@pytest.mark.integration
@pytest.mark.parametrize("mobile", [False, True])
def test_existing_chat_research_persists_and_refines(tmp_path, monkeypatch, mobile):
    app, db = _build_app(tmp_path, monkeypatch, enabled=False, password=None)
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

            def answer(route):
                body = route.request.post_data_json
                requests.append(body)
                if body["message"] == "你好":
                    db.complete_chat_turn(body["turn_id"], reply="你好，今天想聊什么？")
                    route.fulfill(
                        content_type="text/event-stream",
                        body='data: {"type":"final","text":"你好，今天想聊什么？"}\n\n',
                    )
                    return
                event = {
                    "type": "tool_result",
                    "tool_name": "read_content",
                    "step": 0,
                    "ok": True,
                    "text": json.dumps(
                        {
                            "url": "https://example.com/read",
                            "title": "核对资料",
                            "content": "控制正文",
                            "material": "body",
                        }
                    ),
                }
                blocked = {
                    "type": "tool_result",
                    "tool_name": "read_webpage",
                    "step": 0,
                    "ok": False,
                    "text": "source unavailable",
                }
                turn_id = body["turn_id"]
                assert db.store_chat_turn_agent_events(turn_id, events=[event, blocked])
                assert db.complete_chat_turn(turn_id, reply="已核对资料；另一个来源未能访问。")
                route.fulfill(
                    content_type="text/event-stream",
                    body="".join(
                        f"data: {json.dumps(item)}\n\n"
                        for item in [
                            event,
                            blocked,
                            {"type": "final", "text": "已核对资料；另一个来源未能访问。"},
                        ]
                    ),
                )

            page.route("**/api/chat/agent/stream", answer)
            page.goto(base + ("/m/" if mobile else "/web/"))
            chat = page.locator("#mobile-shell-tab-chat" if mobile else "#chatBtn")
            chat.click()
            composer = page.locator("#chat-input" if mobile else "#chatInput")
            assert page.locator("#chatNewResearchBtn, [data-drawer-research]").count() == 0
            assert page.locator(".research-topic-guide").count() == 0
            send = page.locator("#chat-send" if mobile else "#chatForm button[type=submit]")
            composer.fill("你好")
            send.click()
            playwright.expect(
                page.get_by_text("你好，今天想聊什么？", exact=True).first
            ).to_be_visible()
            assert page.locator(".research-topic-guide, .research-source-cards").count() == 0
            composer.fill("请做深度研究：比较 Python 的两种参数解析器，只使用 GitHub")
            send.click()
            playwright.expect(page.locator(".research-source-cards a").first).to_have_text(
                "核对资料"
            )
            playwright.expect(page.locator(".research-source-cards").first).to_contain_text(
                "未取得材料"
            )
            guide = page.locator(".research-topic-guide")
            guide.locator("summary").click()
            guide.locator("[name=question]").fill("补充比较默认值")
            guide.locator("[name=scope]").fill("只使用 GitHub")
            guide.locator("button").click()
            assert "只使用 GitHub" in composer.input_value()
            with page.expect_request("**/api/chat/agent/stream"):
                send.click()
            playwright.expect(page.locator(".research-source-cards")).to_have_count(2)
            normal, first, second = requests
            conversation_ids = {db.get_chat_turn(row["turn_id"])["session_id"] for row in requests}
            assert len(conversation_ids) == 1
            assert normal["message"] == "你好"
            assert first["turn_id"] != second["turn_id"]
            page.reload()
            chat.click()
            playwright.expect(page.locator(".research-source-cards")).to_have_count(2)
            assert len(requests) == 3  # Reload does not redo search.
            browser.close()
    finally:
        server.should_exit = True
        worker.join(timeout=5)
