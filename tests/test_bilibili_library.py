"""Mirror behavior uses the real API and Bilibili read adapter, with fake upstream."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.bilibili.api import BilibiliAPIClient, BilibiliAPIError

from .test_api_auth import _build_app

FOLDER = 9007199254740993
WEB_HEADERS = {"X-OBC-Auth": "1"}
CATALOG = "/api/bilibili/library/catalog"
REFRESH = "/api/bilibili/library/refresh"


@dataclass
class Upstream:
    mid: int = 21
    cookie: str = "fake-session-a"
    count: int = 1
    mode: str = "normal"
    reads: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def get(
        self,
        _client: BilibiliAPIClient,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self.reads.append((path, params or {}))
        if path == "/x/web-interface/nav":
            return {"isLogin": bool(self.cookie), "mid": self.mid, "uname": "test"}
        if path == "/x/v3/fav/folder/created/list-all":
            assert params == {"up_mid": self.mid}
            return {"list": [{"id": FOLDER, "title": "<b>代码</b>", "media_count": self.count}]}
        if path == "/x/v3/fav/resource/list":
            assert params is not None and params["media_id"] == FOLDER
            if self.mode == "failure":
                raise BilibiliAPIError("confidential upstream diagnostic", code=-1)
            if self.mode == "limited":
                return {
                    "medias": [
                        {
                            "bvid": f"BV{params['pn'] * 20 + offset:010d}",
                            "title": "新条目",
                            "type": 2,
                        }
                        for offset in range(20)
                    ],
                    "has_more": True,
                }
            if self.mode == "inconsistent":
                return {"medias": [], "has_more": False}
            if self.mode == "switch":
                self.cookie = "fake-session-b"
                self.mid = 22
            return {
                "medias": [
                    {"bvid": "BV1AAAAAA001", "title": "<img src=x onerror=alert(1)>", "type": 2}
                ]
                if self.count
                else None,
                "has_more": False,
            }
        if path == "/x/v2/history/toview/web":
            assert params == {"pn": 1, "ps": 20, "viewed": 0, "key": "", "asc": 0, "need_split": 1}
            return {
                "count": 1,
                "list": [{"aid": -1}, {"aid": 123, "bvid": "BV1AAAAAA002", "title": "队列视频"}],
            }
        raise AssertionError(f"Unexpected Bilibili call {path}")


@pytest.fixture
def mirror_app(tmp_path, monkeypatch):
    app, db = _build_app(tmp_path, monkeypatch, enabled=False, password=None)
    upstream = Upstream()

    async def get(client, path, **kwargs):
        return await upstream.get(client, path, **kwargs)

    async def no_post(*_args, **_kwargs):
        raise AssertionError("A read-only mirror tried to write to Bilibili")

    monkeypatch.setattr(BilibiliAPIClient, "_get_json", get)
    monkeypatch.setattr(BilibiliAPIClient, "_post_json", no_post)
    monkeypatch.setattr(
        "openbiliclaw.bilibili.auth.resolve_runtime_cookie", lambda **_: upstream.cookie
    )
    return app, db, upstream


def catalog(c: TestClient) -> dict[str, Any]:
    response = c.post(CATALOG, headers=WEB_HEADERS)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return response.json()


def refresh(c: TestClient, token: str, folder_ids: list[Any], later: bool = False):
    return c.post(
        REFRESH,
        headers=WEB_HEADERS,
        json={"account_version": token, "folder_ids": folder_ids, "watch_later": later},
    )


def test_manual_read_caps_scope_and_keeps_local_library_unmodified(mirror_app):
    app, db, upstream = mirror_app
    c = TestClient(app)
    assert upstream.reads == []
    first = catalog(c)
    assert first["folders"] == [{"id": str(FOLDER), "label": "<b>代码</b>", "total": 1}]
    assert first["sources"] == []
    assert len([p for p, _ in upstream.reads if "resource" in p or "toview" in p]) == 0
    result = refresh(c, first["account_version"], [str(FOLDER)], True)
    assert result.status_code == 200, result.text
    sources = result.json()["sources"]
    assert [group["status"] for group in sources] == ["complete", "complete"]
    assert sources[1]["items"] == [{"bvid": "BV1AAAAAA002", "title": "队列视频"}]
    assert catalog(c)["sources"] == sources
    assert db.list_saved_memberships("favorite") == []
    assert db.list_saved_memberships("watch_later") == []
    assert not any("_cookie" in str(group) or "owner_mid" in group for group in sources)


def test_authenticated_empty_and_partial_or_failed_keep_previous(mirror_app):
    app, _, upstream = mirror_app
    c = TestClient(app)
    token = catalog(c)["account_version"]
    assert refresh(c, token, [str(FOLDER)]).status_code == 200
    for mode, status in [("limited", "partial"), ("inconsistent", "partial"), ("failure", "error")]:
        upstream.mode = mode
        source = refresh(c, token, [str(FOLDER)]).json()["sources"][0]
        assert source["status"] == status
        assert source["retained"]
        assert [item["bvid"] for item in source["items"]] == ["BV1AAAAAA001"]
        assert "confidential upstream diagnostic" not in str(source)
    assert sum(1 for path, _ in upstream.reads if "resource/list" in path) == 8
    upstream.mode, upstream.count = "normal", 0
    source = refresh(c, token, [str(FOLDER)]).json()["sources"][0]
    assert source["status"] == "complete" and not source["retained"]
    assert source["items"] == []


def test_account_change_and_untrusted_selection_are_fenced(mirror_app):
    app, _, upstream = mirror_app
    c = TestClient(app)
    first = catalog(c)
    token = first["account_version"]
    assert c.post(CATALOG).status_code == 403
    assert c.post(
        CATALOG, headers={**WEB_HEADERS, "Origin": "https://other.example"}
    ).status_code in {401, 403}
    assert refresh(c, token, [FOLDER]).status_code == 422
    assert refresh(c, token, [str(FOLDER), str(FOLDER)]).status_code == 422
    assert refresh(c, token, ["123"]).json()["detail"] == "bilibili_folders_changed"
    assert not any("resource" in path or "toview" in path for path, _ in upstream.reads)
    assert refresh(c, token, [str(FOLDER)]).status_code == 200
    upstream.mode = "switch"
    assert refresh(c, token, [str(FOLDER)]).json()["detail"] == "bilibili_account_changed"
    new_account = catalog(c)
    assert new_account["account_version"] != token and new_account["sources"] == []
    assert refresh(c, token, [], True).json()["detail"] == "bilibili_account_changed"
    upstream.mid, upstream.cookie = 21, "fake-session-a"
    assert catalog(c)["sources"][0]["items"][0]["bvid"] == "BV1AAAAAA001"
    upstream.cookie = ""
    assert c.post(CATALOG, headers=WEB_HEADERS).json()["detail"] == "bilibili_login_required"


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [False, True])
async def test_watch_later_checks_multi_page_coverage_and_excludes_split_rows(drift):
    from openbiliclaw.bilibili.library import read_source

    calls = []

    async def page(number):
        calls.append(number)
        if number == 1:
            return {
                "count": 21,
                "list": [
                    {"aid": 0},
                    *({"aid": i + 1, "bvid": f"BV{i:010d}"} for i in range(20)),
                    {"aid": -1},
                ],
            }
        return {
            "count": 20 if drift else 21,
            "list": [{"aid": 21, "bvid": "BV0000000020"}],
        }

    result = await read_source("watch_later", "稍后再看", page)
    assert calls == [1, 2]
    assert len(result.items) == 21
    assert result.status == ("partial" if drift else "complete")


@pytest.mark.asyncio
async def test_ambiguous_favorites_page_not_empty_and_does_not_follow_arbitrary_cursor():
    from openbiliclaw.bilibili.library import read_source

    calls = []

    async def page(number):
        calls.append(number)
        return {"unexpected": []}

    result = await read_source("favorite:1", "收藏夹", page, folder_count=0)
    assert calls == [1]
    assert result.status == "partial"
