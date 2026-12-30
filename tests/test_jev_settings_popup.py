"""Popup source assets in Chromium, with Chrome APIs stubbed at their boundary."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from .test_desktop_web_settings_save_e2e import (
    chromium_page as chromium_page,
)
from .test_desktop_web_settings_save_e2e import (
    settings_save_server as settings_save_server,
)
from .test_jev_evaluation_config import _client, _configured

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route

ROOT = Path(__file__).resolve().parents[1]


def _prepare_popup(page: Page, base_url: str) -> None:
    page.set_viewport_size({"width": 420, "height": 900})

    def popup_assets(route: Route) -> None:
        path = urlsplit(route.request.url).path.removeprefix("/popup/")
        file = ROOT / "extension/popup" / path
        if path.startswith("shared/"):
            file = ROOT / "src/openbiliclaw/web" / path
        if path.startswith("locales/"):
            file = ROOT / "src/openbiliclaw/i18n/ui" / file.name
        if not file.is_file():
            route.fulfill(status=404, body="not found")
            return
        route.fulfill(
            content_type=mimetypes.guess_type(file.name)[0] or "text/plain", body=file.read_bytes()
        )

    page.route("**/popup/**", popup_assets)
    port = urlsplit(base_url).port
    page.add_init_script(f"""
      const fixtureStore = {{popup_backend_endpoint: {{
        scheme: 'http', host: '127.0.0.1', port: {port}
      }}}};
      window.chrome = {{
        storage: {{local: {{
          get: (keys, cb) => {{cb?.(fixtureStore); return Promise.resolve(fixtureStore);}},
          set: (values, cb) => {{
            Object.assign(fixtureStore, values); cb?.(); return Promise.resolve();
          }},
          remove: (keys, cb) => {{cb?.(); return Promise.resolve();}}
        }}, onChanged: {{addListener() {{}}}}}},
        runtime: {{id: 'isolated-popup-fixture', getURL: path => '/' + path,
          getManifest: () => ({{version: '0.0.0'}}), sendMessage: async () => ({{}}),
          onMessage: {{addListener() {{}}, removeListener() {{}}}}}},
        tabs: {{create: async () => ({{}})}}
      }};
    """)


@pytest.mark.parametrize(
    ("locale", "label"), [("zh-Hans", "历史记录"), ("zh-Hant", "歷史記錄"), ("en", "History")]
)
def test_popup_keeps_first_tab_selection_while_catalog_loads(
    settings_save_server: tuple, chromium_page: Page, locale: str, label: str
) -> None:
    base_url, _ = settings_save_server
    page = chromium_page
    _prepare_popup(page, base_url)
    page.add_init_script(f"localStorage.setItem('openbiliclaw.locale', '{locale}')")
    # All three locales load the bundled fallback before applying the selected language.
    pending: list[Route] = []
    page.route("**/popup/locales/zh-Hans.json", lambda route: pending.append(route))

    with page.expect_request("**/popup/locales/zh-Hans.json"):
        page.goto(base_url + "/popup/popup.html")
    assert not page.evaluate("window.OpenBiliClawI18n.ready")
    page.locator("#tabLibrary").click()
    history = page.locator("#tabHistory")
    assert history.is_visible()
    history.click()
    assert history.get_attribute("aria-selected") == "true"

    with page.expect_response("**/popup/locales/zh-Hans.json") as response:
        pending.pop().fallback()
    assert response.value.status == 200
    page.wait_for_function("window.OpenBiliClawI18n.ready")
    assert history.inner_text() == label
    assert history.is_visible()
    assert history.get_attribute("aria-selected") == "true"


def test_popup_saves_jev_connection_through_the_real_config_api(
    settings_save_server: tuple,
    chromium_page: Page,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    base_url, _ = settings_save_server
    page = chromium_page
    _prepare_popup(page, base_url)
    config = _configured()
    config.llm.deepseek.model = "deepseek-chat"
    client = _client(monkeypatch, tmp_path, config)

    def config_api(route: Route) -> None:
        if route.request.method == "PUT":
            response = client.put("/api/config", json=route.request.post_data_json)
        else:
            response = client.get("/api/config")
        route.fulfill(
            status=response.status_code, content_type="application/json", body=response.content
        )

    page.route("**/api/config*", config_api)
    page.goto(base_url + "/popup/popup.html")
    page.locator("#settingsGear").click()
    page.get_by_role("tab", name="高级功能").click()
    assert page.locator("#cfgEvalScorerHint").inner_text() == (
        "选择 Jev 后，只有候选内容评估改用 Jev；聊天、画像等仍沿用原来的 LLM 配置。"
    )
    assert not page.get_by_text("Agent 沿用完整 AI 评估与缓存", exact=False).is_visible()
    root = page.locator("#cfgJevConnectionSettings")
    root.get_by_label("启用 Jev 服务连接（不切换评估器）", exact=True).check()
    root.get_by_label("接口地址类型", exact=True).select_option("base")
    root.get_by_label("API Base URL", exact=True).fill("https://gateway.example.test/api")
    root.get_by_label("Token", exact=True).fill("synthetic-popup-token")
    page.locator("#cfgEvalScorer").select_option("jev")
    with page.expect_response(
        lambda response: response.request.method == "PUT" and response.url.endswith("/api/config")
    ) as result:
        page.locator("#settingsSave").click()
    assert result.value.status == 202, result.value.text()
    root.get_by_text("本机已保存 Token。", exact=False).wait_for()
    assert root.get_by_label("Token", exact=True).input_value() == ""
    saved = client.get("/api/config").json()
    assert saved["discovery"]["eval_scorer"] == "jev"
    assert saved["discovery"]["jev_provider"]["ready"] is True
    assert (
        saved["discovery"]["jev_provider"]["endpoint_url"]
        == "https://gateway.example.test/api/v1/systemone"
    )
