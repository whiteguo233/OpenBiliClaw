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


MEMBERSHIP = "/api/bilibili/library/membership"
A = "BV1AAAAAA001"
B = "BV1AAAAAA002"
C = "BV1AAAAAA003"


@pytest.fixture
def sync_app(mirror_app, monkeypatch):
    app, db, upstream = mirror_app
    remote = {"favorite": {A}, "watch_later": {B}}
    writes = []
    state = {"result_lost": False}
    aid_by_bvid = {A: 101, B: 102, C: 103}
    bvid_by_aid = {aid: bvid for bvid, aid in aid_by_bvid.items()}
    upstream.cookie = "SESSDATA=test-session; bili_jct=test-csrf"

    async def get(client, path, *, params=None, **kwargs):
        if path == "/x/v3/fav/folder/created/list-all":
            upstream.count = len(remote["favorite"])
        if path == "/x/v3/fav/resource/list" and upstream.mode == "normal":
            assert params is not None
            start = (params["pn"] - 1) * params["ps"]
            end = start + params["ps"]
            return {
                "medias": [
                    {"bvid": bvid, "title": f"视频 {bvid}", "type": 2}
                    for bvid in sorted(remote["favorite"])[start:end]
                ],
                "has_more": len(remote["favorite"]) > end,
            }
        if path == "/x/v2/history/toview/web":
            return {
                "count": len(remote["watch_later"]),
                "list": [
                    {"aid": aid_by_bvid[bvid], "bvid": bvid, "title": f"视频 {bvid}"}
                    for bvid in sorted(remote["watch_later"])
                ],
            }
        if path == "/x/web-interface/view":
            assert params is not None
            return {"aid": aid_by_bvid[params["bvid"]]}
        return await upstream.get(client, path, params=params, **kwargs)

    async def post(client, path, *, data):
        assert data["csrf"] == "test-csrf"
        assert client._before_post is not None
        client._before_post()
        writes.append((path, data))
        if path == "/x/v3/fav/resource/deal":
            bvid = bvid_by_aid[data["rid"]]
            assert data["type"] == 2
            if data["add_media_ids"]:
                assert data["add_media_ids"] == str(FOLDER) and data["del_media_ids"] == ""
                remote["favorite"].add(bvid)
            else:
                assert data["del_media_ids"] == str(FOLDER)
                remote["favorite"].discard(bvid)
        elif path == "/x/v2/history/toview/add":
            remote["watch_later"].add(bvid_by_aid[data["aid"]])
        elif path == "/x/v2/history/toview/del":
            remote["watch_later"].discard(bvid_by_aid[data["aid"]])
        else:
            raise AssertionError(f"unexpected write to {path}")
        if state["result_lost"]:
            raise BilibiliAPIError("response lost after write")
        return {}

    monkeypatch.setattr(BilibiliAPIClient, "_get_json", get)
    monkeypatch.setattr(BilibiliAPIClient, "_post_json", post)
    return app, db, upstream, remote, writes, state


def change(c, token, action, bvid=A, key=f"favorite:{FOLDER}", *, confirmed=True, headers=None):
    return c.post(
        MEMBERSHIP,
        headers=WEB_HEADERS if headers is None else headers,
        json={
            "account_version": token,
            "source_key": key,
            "action": action,
            "bvid": bvid,
            "confirmed": confirmed,
        },
    )


def test_explicit_bidirectional_operations_preserve_unrelated_data(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, _ = sync_app
    c = TestClient(app)
    token = catalog(c)["account_version"]
    assert change(c, token, "add_local").json()["detail"] == "bilibili_source_not_selected"
    assert refresh(c, token, [str(FOLDER)], True).status_code == 200
    assert change(c, token, "add_local", confirmed=False).status_code == 422
    assert change(c, token, "add_local", headers={}).status_code == 403
    assert change(
        c, token, "add_local", headers={**WEB_HEADERS, "Origin": "https://other.example"}
    ).status_code in {401, 403}
    origin_a = SavedItemInput("bilibili", A, title="用户原笔记")
    db.upsert_saved_membership("watch_later", origin_a, note="保留")
    assert change(c, token, "add_local").json()["status"] == "applied"
    favorite = db.get_saved_membership("favorite", origin_a.item_key)
    assert favorite["title"] == "用户原笔记"
    db.upsert_saved_membership("favorite", origin_a, note="本地原注")
    assert change(c, token, "add_local").json()["status"] == "unchanged"
    assert db.get_saved_membership("favorite", origin_a.item_key)["note"] == "本地原注"
    assert writes == []

    assert change(c, token, "add_remote", bvid=C).json()["detail"] == "bilibili_local_item_missing"
    origin_c = SavedItemInput("bilibili", C, title="本地条目")
    db.upsert_saved_membership("favorite", origin_c, note="本地保留")
    assert change(c, token, "add_remote", bvid=C).json()["status"] == "accepted"
    assert remote["favorite"] == {A, C}
    assert change(c, token, "add_remote", bvid=C).json()["status"] == "unchanged"
    assert len(writes) == 1
    assert change(c, token, "remove_remote", bvid=C).json()["status"] == "accepted"
    assert change(c, token, "remove_remote", bvid=C).json()["status"] == "unchanged"
    assert remote["favorite"] == {A} and remote["watch_later"] == {B}
    assert db.get_saved_membership("favorite", origin_c.item_key)["note"] == "本地保留"

    assert change(c, token, "add_local", bvid=B, key="watch_later").status_code == 200
    assert change(c, token, "add_remote", bvid=A, key="watch_later").status_code == 200
    assert remote["watch_later"] == {A, B}
    assert change(c, token, "remove_remote", bvid=A, key="watch_later").status_code == 200
    assert change(c, token, "remove_local", bvid=A).status_code == 200
    assert remote["favorite"] == {A} and remote["watch_later"] == {B}
    assert db.get_saved_membership("favorite", origin_a.item_key) is None
    assert db.get_saved_membership("watch_later", origin_a.item_key)["note"] == "保留"
    assert [path for path, _ in writes] == [
        "/x/v3/fav/resource/deal",
        "/x/v3/fav/resource/deal",
        "/x/v2/history/toview/add",
        "/x/v2/history/toview/del",
    ]


def test_incomplete_account_switch_and_ambiguous_response_do_not_retry_writes(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, upstream, remote, writes, state = sync_app
    c = TestClient(app)
    token = catalog(c)["account_version"]
    assert refresh(c, token, [str(FOLDER)]).status_code == 200
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C))
    upstream.mode = "inconsistent"
    assert change(c, token, "remove_remote").json()["detail"] == "bilibili_comparison_incomplete"
    assert (
        change(c, token, "add_remote", bvid=C).json()["detail"] == "bilibili_comparison_incomplete"
    )
    assert writes == [] and remote["favorite"] == {A}

    upstream.mode = "switch"
    assert change(c, token, "remove_remote").json()["detail"] == "bilibili_account_changed"
    assert writes == []
    upstream.mid, upstream.cookie = 21, "SESSDATA=test-session; bili_jct=test-csrf"
    upstream.mode = "normal"
    state["result_lost"] = True
    assert change(c, token, "add_remote", bvid=C).json()["detail"] == "bilibili_write_unconfirmed"
    assert len(writes) == 1 and remote["favorite"] == {A, C}
    assert change(c, token, "add_remote", bvid=C).json()["status"] == "unchanged"
    assert len(writes) == 1


def test_batch_reconcile_rejects_invalid_origin_and_halts_on_ambiguous_write(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, state = sync_app
    c = TestClient(app)
    token = catalog(c)["account_version"]
    assert refresh(c, token, [str(FOLDER)]).status_code == 200
    base = {
        "account_version": token,
        "source_key": f"favorite:{FOLDER}",
        "action": "add_remote",
        "confirmed": True,
    }

    def batch(bvids, **updates):
        return c.post(
            "/api/bilibili/library/reconcile",
            headers=WEB_HEADERS,
            json={**base, "bvids": bvids, **updates},
        )

    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", A))
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C))
    assert batch([A, A]).status_code == 422
    assert batch([A], action="remove_remote").status_code == 422
    assert batch([C, B]).json()["detail"] == "bilibili_local_item_missing"
    assert writes == []
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", B))
    state["result_lost"] = True
    partial = batch([A, C, B]).json()
    assert partial["status"] == "partial"
    assert partial["results"] == {A: "unchanged"}
    assert partial["stopped_at"] == C and partial["error"] == "bilibili_write_unconfirmed"
    assert remote["favorite"] == {A, C} and len(writes) == 1
    state["result_lost"] = False
    done = batch([A, C, B]).json()
    assert done["results"] == {A: "unchanged", C: "unchanged", B: "accepted"}
    assert remote["favorite"] == {A, B, C} and len(writes) == 2


def test_batch_reconcile_import_never_mirrors_a_deletion(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, _ = sync_app
    c = TestClient(app)
    token = catalog(c)["account_version"]
    assert refresh(c, token, [str(FOLDER)]).status_code == 200
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C), note="unrelated")
    resp = c.post(
        "/api/bilibili/library/reconcile",
        headers=WEB_HEADERS,
        json={
            "account_version": token,
            "source_key": f"favorite:{FOLDER}",
            "action": "add_local",
            "confirmed": True,
            "bvids": [A],
        },
    )
    assert resp.json()["results"] == {A: "applied"}
    assert db.get_saved_membership("favorite", f"bilibili:{C}")["note"] == "unrelated"
    assert remote["favorite"] == {A} and writes == []


@pytest.mark.asyncio
async def test_real_http_adapter_account_fence_runs_after_resolving_aid_and_before_post():
    import httpx
    from fastapi import HTTPException

    calls = []
    current_account = 21

    def same_account():
        if current_account != 21:
            raise HTTPException(409, "bilibili_account_changed")

    def transport(request: httpx.Request):
        nonlocal current_account
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            current_account = 22
            return httpx.Response(200, json={"code": 0, "data": {"aid": 101}})
        raise AssertionError("Old-account HTTP POST was sent")

    client = BilibiliAPIClient(
        cookie="SESSDATA=synthetic; bili_jct=synthetic",
        min_request_interval=0,
        before_post=same_account,
    )
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    try:
        with pytest.raises(HTTPException) as error:
            await client.favorite_video(A, media_id=FOLDER, favorite=True)
        assert error.value.status_code == 409
        assert calls == [("GET", "/x/web-interface/view")]
    finally:
        await client.close()


def test_cannot_push_list_past_safe_comparison_budget(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, _ = sync_app
    c = TestClient(app)
    remote["favorite"] = {f"BV{n:010d}" for n in range(300)}
    token = catalog(c)["account_version"]
    snapshot = refresh(c, token, [str(FOLDER)]).json()["sources"][0]
    assert snapshot["windowed"] and len(snapshot["items"]) == 100
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C))
    assert change(c, token, "add_remote", bvid=C).json()["detail"] == "bilibili_comparison_limit"
    assert writes == [] and len(remote["favorite"]) == 300


def test_oversized_display_allows_safe_positive_and_extended_absence_evidence(sync_app):
    from openbiliclaw.saved_sync.models import SavedItemInput

    app, db, _, remote, writes, _ = sync_app
    c = TestClient(app)
    remote["favorite"] = {f"BV{n:010d}" for n in range(120)} | {A}
    token = catalog(c)["account_version"]
    snapshot = refresh(c, token, [str(FOLDER)]).json()["sources"][0]
    assert snapshot["windowed"] and len(snapshot["items"]) == 100
    assert A not in {item["bvid"] for item in snapshot["items"]}
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", A))
    db.upsert_saved_membership("favorite", SavedItemInput("bilibili", C))
    assert change(c, token, "add_remote", bvid=A).json()["status"] == "unchanged"
    assert writes == []
    assert change(c, token, "add_remote", bvid=C).json()["status"] == "accepted"
    assert writes and C in remote["favorite"]

    remote["favorite"] = {A, *(f"BV{n:010d}" for n in range(100, 500))}
    assert (
        change(c, token, "add_remote", bvid=C).json()["detail"] == "bilibili_comparison_incomplete"
    )
    assert len(writes) == 1 and C not in remote["favorite"]
    local_bvid = "BV0000000100"
    assert change(c, token, "add_local", bvid=local_bvid).json()["status"] == "applied"
    assert db.get_saved_membership("favorite", f"bilibili:{local_bvid}") is not None


@pytest.mark.asyncio
async def test_duplicate_nonvideo_favorite_is_not_proof_of_complete_list():
    from openbiliclaw.bilibili.library import read_source

    async def page(_):
        return {"medias": [{"type": 12, "id": 123}, {"type": 12, "id": 123}], "has_more": False}

    result = await read_source(f"favorite:{FOLDER}", "mixed", page, folder_count=2)
    assert result.status == "partial" and not result.windowed
