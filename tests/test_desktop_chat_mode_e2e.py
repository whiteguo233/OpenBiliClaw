"""An immediate desktop submission must use the same route as a later one."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.test_desktop_web_settings_save_e2e import (
    chromium_page,  # noqa: F401
    settings_save_server,  # noqa: F401
)

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route

    from tests.test_desktop_web_settings_save_e2e import SettingsSaveStub


@pytest.mark.integration
@pytest.mark.parametrize("supported", [True, False])
def test_first_chat_submission_waits_for_one_capability_check(
    chromium_page: Page,  # noqa: F811
    settings_save_server: tuple[str, SettingsSaveStub],  # noqa: F811
    supported: bool,
) -> None:
    page = chromium_page
    root, _ = settings_save_server
    probes: list[str] = []
    turns: list[dict[str, object]] = []
    streams: list[str] = []

    def skills(route: Route) -> None:
        probes.append(route.request.url)
        route.fulfill(status=200 if supported else 404, json={"skills": []})

    def create(route: Route) -> None:
        turns.append(route.request.post_data_json)
        route.fulfill(json={"turn_id": "first-turn", "status": "pending"})

    def stream(route: Route) -> None:
        streams.append(route.request.url)
        route.fulfill(
            content_type="text/event-stream",
            body='event: done\ndata: {"type":"done","reply":"已完成"}\n\n',
        )

    page.route("**/api/chat/skills", skills)
    page.route("**/api/chat/turns", create)
    page.route("**/api/chat/agent/stream", stream)
    page.route("**/api/chat/stream", stream)
    page.goto(f"{root}/web/")
    with page.expect_response(lambda response: response.url.endswith("/stream")):
        # Keep opening and submitting in one browser task. The skills
        # response cannot arrive between them, even on an idle machine.
        page.evaluate("""() => {
            localStorage.setItem("openbiliclaw.webui.chatSessionId", "saved-dialogue");
            document.querySelector("#chatBtn").click();
            document.querySelector("#chatBtn").click();
            document.querySelector("#chatInput").value = "查找剪辑教程的互动量";
            document.querySelector("#chatForm").requestSubmit();
        }""")
    endpoint = "agent/stream" if supported else "stream"
    assert streams == [f"{root}/api/chat/{endpoint}"]
    assert len(turns) == 1 and turns[0]["message"] == "查找剪辑教程的互动量"
    assert turns[0].get("session_id") == ("saved-dialogue" if supported else None)
    assert len(probes) == 1
