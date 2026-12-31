"""Tests for Bilibili API helpers."""

from __future__ import annotations

import asyncio
from urllib.parse import quote

import httpx
import pytest

from openbiliclaw.bilibili.api import (
    BilibiliAPIClient,
    BilibiliAPIError,
    BilibiliAuthExpiredError,
    CommentInfo,
    FavoriteFolder,
    FavoriteFolderWithItems,
    FollowingUser,
)


@pytest.fixture(autouse=True)
def _reset_bilibili_search_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BilibiliAPIClient, "_search_cooldown_until", 0.0)
    monkeypatch.setattr(BilibiliAPIClient, "_search_cooldown_level", 0)
    monkeypatch.setattr(BilibiliAPIClient, "_search_voucher_block_streak", 0)
    monkeypatch.setattr(BilibiliAPIClient, "_search_dom_fallback_until", 0.0)


class FakeResponse:
    """Minimal fake HTTP response."""

    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return self._payload


class FakeAsyncClient:
    """Minimal fake async HTTP client."""

    def __init__(self, payload: dict[str, object] | list[dict[str, object]]) -> None:
        self.payload = payload
        self.calls: list[tuple[str, dict[str, object] | None, dict[str, str] | None]] = []

    async def get(
        self,
        url: str,
        params: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append((url, params, headers))
        payload = self.payload.pop(0) if isinstance(self.payload, list) else self.payload
        return FakeResponse(payload)

    async def aclose(self) -> None:
        return None


class RouteAsyncClient:
    """Route-aware fake async HTTP client."""

    def __init__(self, routes: dict[str, list[dict[str, object]]]) -> None:
        self.routes = {key: value.copy() for key, value in routes.items()}
        self.calls: list[tuple[str, dict[str, object] | None, dict[str, str] | None]] = []

    async def get(
        self,
        url: str,
        params: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append((url, params, headers))
        for path, payloads in self.routes.items():
            if url.endswith(path):
                return FakeResponse(payloads.pop(0))
        raise AssertionError(f"Unexpected URL: {url}")

    async def post(
        self,
        url: str,
        data: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append((url, data, headers))
        for path, payloads in self.routes.items():
            if url.endswith(path):
                return FakeResponse(payloads.pop(0))
        raise AssertionError(f"Unexpected URL: {url}")

    async def aclose(self) -> None:
        return None


class ErroringAsyncClient:
    """Fake async client that raises an HTTP status error."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.calls: list[tuple[str, dict[str, object] | None, dict[str, str] | None]] = []

    async def get(
        self,
        url: str,
        params: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append((url, params, headers))
        request = httpx.Request("GET", url, params=params)
        response = httpx.Response(self.status_code, request=request)
        raise httpx.HTTPStatusError(
            f"Client error '{self.status_code} Precondition Failed'",
            request=request,
            response=response,
        )

    async def aclose(self) -> None:
        return None


class NavThenErrorAsyncClient:
    """Fake client that serves nav once, then raises on search."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        self.calls: list[tuple[str, dict[str, object] | None, dict[str, str] | None]] = []

    async def get(
        self,
        url: str,
        params: dict[str, object] | None = None,
        headers: dict[str, str] | None = None,
    ) -> FakeResponse:
        self.calls.append((url, params, headers))
        if url.endswith("/x/web-interface/nav"):
            return FakeResponse(
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            )

        request = httpx.Request("GET", url, params=params)
        response = httpx.Response(self.status_code, request=request)
        raise httpx.HTTPStatusError(
            f"Client error '{self.status_code} Precondition Failed'",
            request=request,
            response=response,
        )

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_get_nav_info_parses_login_payload() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    fake_http = FakeAsyncClient(
        {
            "code": 0,
            "data": {
                "isLogin": True,
                "uname": "alice",
                "mid": 10086,
            },
        }
    )
    client._client = fake_http

    nav = await client.get_nav_info()

    assert nav.is_login is True
    assert nav.uname == "alice"
    assert nav.mid == 10086
    assert fake_http.calls[0][0].endswith("/x/web-interface/nav")


@pytest.mark.asyncio
async def test_get_nav_info_raises_on_nonzero_code() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient({"code": -400, "message": "请求错误"})

    with pytest.raises(BilibiliAPIError, match="请求错误"):
        await client.get_nav_info()


@pytest.mark.asyncio
async def test_get_nav_info_surfaces_session_expired_for_code_minus_101(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=expired")
    client._client = FakeAsyncClient(
        {"code": -101, "message": "Cookie=secret; private response body"}
    )
    caplog.set_level("WARNING", logger="openbiliclaw.bilibili.api")

    with pytest.raises(BilibiliAuthExpiredError, match="session expired.*-101"):
        await client.get_nav_info()

    assert "re-authenticate" in caplog.text
    assert "secret" not in caplog.text
    assert "private response body" not in caplog.text


async def test_get_json_maps_minus_101_from_any_endpoint_without_remote_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=expired")
    client._client = FakeAsyncClient(
        {"code": -101, "message": "Cookie=secret; private response body"}
    )
    caplog.set_level("WARNING", logger="openbiliclaw.bilibili.api")

    with pytest.raises(BilibiliAuthExpiredError) as captured:
        await client._get_json("/x/v3/fav/folder/created/list-all")

    assert captured.value.code == -101
    assert "secret" not in str(captured.value)
    assert "private response body" not in str(captured.value)
    assert "secret" not in caplog.text
    assert "private response body" not in caplog.text


@pytest.mark.asyncio
async def test_get_user_history_uses_cursor_pagination() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient(
        [
            {
                "code": 0,
                "data": {
                    "list": [{"title": "v1"}, {"title": "v2"}],
                    "cursor": {"max": 111, "view_at": 222},
                },
            },
            {
                "code": 0,
                "data": {
                    "list": [{"title": "v3"}, {"title": "v4"}],
                    "cursor": {"max": 0, "view_at": 0},
                },
            },
        ]
    )

    history = await client.get_user_history(max_items=3)

    assert len(history) == 3
    assert client._client.calls[0][1] == {"type": "archive"}
    assert client._client.calls[1][1] == {
        "type": "archive",
        "max": 111,
        "view_at": 222,
    }


@pytest.mark.asyncio
async def test_get_user_history_zero_fetches_all_available_history() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient(
        [
            {
                "code": 0,
                "data": {
                    "list": [{"title": "v1"}, {"title": "v2"}],
                    "cursor": {"max": 111, "view_at": 222},
                },
            },
            {
                "code": 0,
                "data": {
                    "list": [{"title": "v3"}, {"title": "v4"}],
                    "cursor": {"max": 0, "view_at": 0},
                },
            },
        ]
    )

    history = await client.get_user_history(max_items=0)

    assert [item["title"] for item in history] == ["v1", "v2", "v3", "v4"]
    assert len(client._client.calls) == 2


@pytest.mark.asyncio
async def test_search_passes_order_parameter() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            ],
            "/x/web-interface/wbi/search/type": [{"code": 0, "data": {"result": []}}],
        }
    )

    await client.search("纪录片", page=2, page_size=10, order="pubdate")

    assert client._client.calls[1][1] is not None
    assert client._client.calls[1][1]["keyword"] == "纪录片"
    assert client._client.calls[1][1]["search_type"] == "video"
    assert client._client.calls[1][1]["page"] == "2"
    assert client._client.calls[1][1]["page_size"] == "10"
    assert client._client.calls[1][1]["order"] == "pubdate"


@pytest.mark.asyncio
async def test_search_passes_strict_publication_timestamp_bounds() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            ],
            "/x/web-interface/wbi/search/type": [{"code": 0, "data": {"result": []}}],
        }
    )

    await client.search(
        "纪录片",
        pubtime_begin=1704067200,
        pubtime_end=1735689599,
    )

    params = client._client.calls[1][1]
    assert params is not None
    assert params["pubtime_begin"] == "1704067200"
    assert params["pubtime_end"] == "1735689599"


@pytest.mark.asyncio
async def test_search_omits_open_publication_boundaries() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            ],
            "/x/web-interface/wbi/search/type": [{"code": 0, "data": {"result": []}}],
        }
    )

    await client.search("纪录片", pubtime_end=1735689599)

    params = client._client.calls[1][1]
    assert params is not None
    assert "pubtime_begin" not in params
    assert params["pubtime_end"] == "1735689599"


@pytest.mark.asyncio
async def test_search_uses_wbi_signed_endpoint_and_search_page_headers() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {
                    "code": -101,
                    "message": "账号未登录",
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            ],
            "/x/web-interface/wbi/search/type": [{"code": 0, "data": {"result": []}}],
        }
    )

    await client.search("纪录片", page=1, page_size=10, order="totalrank")

    assert client._client.calls[1][0].endswith("/x/web-interface/wbi/search/type")
    assert client._client.calls[1][1] is not None
    assert client._client.calls[1][1]["keyword"] == "纪录片"
    assert client._client.calls[1][1]["search_type"] == "video"
    assert client._client.calls[1][1]["web_location"] == "1430654"
    assert "wts" in client._client.calls[1][1]
    assert "w_rid" in client._client.calls[1][1]
    assert client._client.calls[1][2] == {
        "Referer": f"https://search.bilibili.com/all?keyword={quote('纪录片', safe='')}",
        "Origin": "https://search.bilibili.com",
    }


@pytest.mark.asyncio
async def test_search_returns_empty_on_412() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = NavThenErrorAsyncClient(status_code=412)

    results = await client.search("纪录片", page=1, page_size=10, order="totalrank")

    assert results == []


_NAV_PAYLOAD = {
    "code": 0,
    "data": {
        "wbi_img": {
            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
        }
    },
}


@pytest.mark.asyncio
async def test_single_v_voucher_keyword_does_not_trip_cooldown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lone challenged keyword must not strand the whole search round.

    Before the threshold fix one keyword exhausting its retries cooled the
    process-wide search path (and explore) for 10+ minutes. Now it only
    bumps the streak; search stays live for the next keyword.
    """

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    first_client = BilibiliAPIClient(cookie="SESSDATA=abc")
    first_client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [_NAV_PAYLOAD, _NAV_PAYLOAD, _NAV_PAYLOAD],
            "/x/web-interface/wbi/search/type": [
                {"code": 0, "data": {"v_voucher": "a", "result": None}},
                {"code": 0, "data": {"v_voucher": "b", "result": None}},
                {"code": 0, "data": {"v_voucher": "c", "result": None}},
            ],
        }
    )

    assert await first_client.search("纪录片") == []
    # One exhaustion: streak ticks up but NO cooldown yet.
    assert BilibiliAPIClient.search_cooldown_remaining() == 0.0
    assert BilibiliAPIClient._search_voucher_block_streak == 1
    assert BilibiliAPIClient.search_dom_fallback_remaining() > 0

    # The next keyword still reaches the network (not short-circuited),
    # and a success resets the streak.
    second_client = BilibiliAPIClient(cookie="SESSDATA=abc")
    second_http = RouteAsyncClient(
        {
            "/x/web-interface/nav": [_NAV_PAYLOAD],
            "/x/web-interface/wbi/search/type": [
                {"code": 0, "data": {"result": [{"bvid": "BV1"}]}}
            ],
        }
    )
    second_client._client = second_http

    assert await second_client.search("摄影") == [{"bvid": "BV1"}]
    assert second_http.calls  # actually hit the network
    assert BilibiliAPIClient._search_voucher_block_streak == 0


@pytest.mark.asyncio
async def test_search_enters_global_cooldown_after_v_voucher_storm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consecutive exhaustions across the threshold DO trip the cooldown."""

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    # Pre-load the streak to one below the threshold so a single further
    # exhaustion trips the shared cooldown. With streak>0 the client
    # fast-fails to a single probe, so one v_voucher response suffices.
    monkeypatch.setattr(
        BilibiliAPIClient,
        "_search_voucher_block_streak",
        BilibiliAPIClient._SEARCH_VOUCHER_BLOCK_THRESHOLD - 1,
    )

    first_client = BilibiliAPIClient(cookie="SESSDATA=abc")
    first_client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [_NAV_PAYLOAD],
            "/x/web-interface/wbi/search/type": [
                {"code": 0, "data": {"v_voucher": "a", "result": None}}
            ],
        }
    )

    assert await first_client.search("纪录片") == []
    assert BilibiliAPIClient.search_cooldown_remaining() > 0

    # Now the cooldown is shared: a different client/keyword short-circuits
    # without touching the network.
    second_client = BilibiliAPIClient(cookie="SESSDATA=abc")
    second_http = RouteAsyncClient(
        {
            "/x/web-interface/nav": [_NAV_PAYLOAD],
            "/x/web-interface/wbi/search/type": [{"code": 0, "data": {"result": []}}],
        }
    )
    second_client._client = second_http

    assert await second_client.search("摄影") == []
    assert second_http.calls == []


@pytest.mark.asyncio
async def test_search_success_resets_voucher_streak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A healthy search clears an in-progress streak so it can't drift up."""
    monkeypatch.setattr(
        BilibiliAPIClient,
        "_search_voucher_block_streak",
        BilibiliAPIClient._SEARCH_VOUCHER_BLOCK_THRESHOLD - 1,
    )

    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [_NAV_PAYLOAD],
            "/x/web-interface/wbi/search/type": [
                {"code": 0, "data": {"result": [{"bvid": "BV2"}]}}
            ],
        }
    )

    assert await client.search("纪录片") == [{"bvid": "BV2"}]
    assert BilibiliAPIClient._search_voucher_block_streak == 0
    assert BilibiliAPIClient.search_cooldown_remaining() == 0.0


@pytest.mark.asyncio
async def test_search_412_trips_hard_cooldown_immediately() -> None:
    """A 412 is an explicit IP block — cool down hard, no streak threshold."""
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = NavThenErrorAsyncClient(status_code=412)

    assert await client.search("纪录片") == []
    # Hard cooldown fires on the first 412 (unlike v_voucher), and uses the
    # longer 412 base rather than the short v_voucher base.
    remaining = BilibiliAPIClient.search_cooldown_remaining()
    assert remaining > BilibiliAPIClient._SEARCH_COOLDOWN_BASE_SECONDS


@pytest.mark.asyncio
async def test_history_request_awaits_rate_limit_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient(
        {"code": 0, "data": {"list": [], "cursor": {"max": 0, "view_at": 0}}}
    )
    calls: list[str] = []

    async def fake_rate_limit() -> None:
        calls.append("rate-limit")

    monkeypatch.setattr(client, "_respect_rate_limit", fake_rate_limit)

    await client.get_user_history(max_items=1)

    assert calls == ["rate-limit"]


@pytest.mark.asyncio
async def test_get_favorite_folders_parses_folder_metadata() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/v3/fav/folder/created/list-all": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": 1, "title": "纪录片", "media_count": 12},
                            {"id": 2, "title": "技术", "media_count": 6},
                        ]
                    },
                }
            ],
        }
    )

    folders = await client.get_favorite_folders()

    assert folders == [
        FavoriteFolder(media_id=1, title="纪录片", media_count=12),
        FavoriteFolder(media_id=2, title="技术", media_count=6),
    ]


@pytest.mark.asyncio
async def test_get_all_favorites_respects_budget_limits() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/v3/fav/folder/created/list-all": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": 1, "title": "纪录片", "media_count": 12},
                            {"id": 2, "title": "技术", "media_count": 6},
                        ]
                    },
                }
            ],
            "/x/v3/fav/resource/list": [
                {
                    "code": 0,
                    "data": {
                        "medias": [
                            {"title": "v1"},
                            {"title": "v2"},
                            {"title": "v3"},
                        ]
                    },
                }
            ],
        }
    )

    favorites = await client.get_all_favorites(max_folders=1, max_items_per_folder=2)

    assert favorites == [
        FavoriteFolderWithItems(
            folder=FavoriteFolder(media_id=1, title="纪录片", media_count=12),
            items=[{"title": "v1"}, {"title": "v2"}],
            truncated=True,
        )
    ]


@pytest.mark.asyncio
async def test_get_all_favorites_paginates_folder_until_item_limit() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    page1 = [{"title": f"v{i}"} for i in range(20)]
    page2 = [{"title": f"v{i}"} for i in range(20, 25)]
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/v3/fav/folder/created/list-all": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": 1, "title": "默认收藏夹", "media_count": 25},
                        ]
                    },
                }
            ],
            "/x/v3/fav/resource/list": [
                {"code": 0, "data": {"medias": page1}},
                {"code": 0, "data": {"medias": page2}},
            ],
        }
    )

    favorites = await client.get_all_favorites(max_folders=1, max_items_per_folder=25)

    assert [item["title"] for item in favorites[0].items] == [f"v{i}" for i in range(25)]
    fav_calls = [
        params for url, params, _ in client._client.calls if url.endswith("/x/v3/fav/resource/list")
    ]
    assert [call["pn"] for call in fav_calls if call is not None] == [1, 2]
    assert all(call is not None and call["ps"] == 20 for call in fav_calls)


@pytest.mark.asyncio
async def test_get_all_favorites_continues_when_sparse_page_has_more() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    page1 = [{"title": f"v{i}"} for i in range(19)]
    page2 = [{"title": f"v{i}"} for i in range(19, 25)]
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/v3/fav/folder/created/list-all": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": 1, "title": "默认收藏夹", "media_count": 25},
                        ]
                    },
                }
            ],
            "/x/v3/fav/resource/list": [
                {"code": 0, "data": {"medias": page1, "has_more": True}},
                {"code": 0, "data": {"medias": page2, "has_more": False}},
            ],
        }
    )

    favorites = await client.get_all_favorites(max_folders=1, max_items_per_folder=25)

    assert [item["title"] for item in favorites[0].items] == [f"v{i}" for i in range(25)]
    fav_calls = [
        params for url, params, _ in client._client.calls if url.endswith("/x/v3/fav/resource/list")
    ]
    assert [call["pn"] for call in fav_calls if call is not None] == [1, 2]


@pytest.mark.asyncio
async def test_get_all_favorites_respects_total_item_budget_across_folders() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    page1 = [{"title": f"v{i}"} for i in range(20)]
    page2 = [{"title": f"v{i}"} for i in range(20, 40)]
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/v3/fav/folder/created/list-all": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": 1, "title": "默认收藏夹", "media_count": 40},
                            {"id": 2, "title": "稍后看", "media_count": 40},
                        ]
                    },
                }
            ],
            "/x/v3/fav/resource/list": [
                {"code": 0, "data": {"medias": page1}},
                {"code": 0, "data": {"medias": page2}},
            ],
        }
    )

    favorites = await client.get_all_favorites(
        max_folders=2,
        max_items_per_folder=40,
        max_total_items=30,
    )

    assert len(favorites) == 1
    assert len(favorites[0].items) == 30
    fav_calls = [
        params for url, params, _ in client._client.calls if url.endswith("/x/v3/fav/resource/list")
    ]
    assert [call["media_id"] for call in fav_calls if call is not None] == [1, 1]
    assert [call["pn"] for call in fav_calls if call is not None] == [1, 2]


@pytest.mark.asyncio
async def test_get_following_parses_users() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ],
            "/x/relation/followings": [
                {
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "mid": 1,
                                "uname": "alice",
                                "sign": "doc lover",
                                "mtime": 1584271945,
                                "special": 1,
                            },
                            {
                                "mid": 2,
                                "uname": "bob",
                                "sign": "tech",
                                "mtime": 1746098997,
                                "special": "0",
                            },
                            # Upstream occasionally omits mtime; it must not be
                            # invented (0 = unknown, never the fetch moment).
                            {"mid": 3, "uname": "carol", "sign": ""},
                            {"mid": 4, "uname": "dave", "special": "unknown"},
                        ]
                    },
                }
            ],
        }
    )

    users = await client.get_following(page=1, page_size=2)

    assert users == [
        FollowingUser(mid=1, uname="alice", sign="doc lover", mtime=1584271945, special=True),
        FollowingUser(mid=2, uname="bob", sign="tech", mtime=1746098997, special=False),
        FollowingUser(mid=3, uname="carol", sign="", mtime=0),
        FollowingUser(mid=4, uname="dave"),
    ]


@pytest.mark.asyncio
async def test_get_user_card_parses_follow_state_and_normalizes_face() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    fake_http = FakeAsyncClient(
        {
            "code": 0,
            "data": {
                "card": {
                    "mid": "42",
                    "name": "测试UP",
                    "face": "//i0.hdslb.com/bfs/face/up.jpg",
                    "sign": "签名",
                    "fans": "12345",
                },
                "following": True,
            },
        }
    )
    client._client = fake_http

    card = await client.get_user_card(42)

    assert card == {
        "mid": 42,
        "name": "测试UP",
        "face": "https://i0.hdslb.com/bfs/face/up.jpg",
        "sign": "签名",
        "fans": 12345,
        "following": True,
    }
    assert fake_http.calls[0][0].endswith("/x/web-interface/card")
    assert fake_http.calls[0][1] == {"mid": 42, "photo": "false"}


@pytest.mark.asyncio
async def test_get_user_card_rejects_non_positive_mid() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")

    with pytest.raises(BilibiliAPIError, match="invalid mid"):
        await client.get_user_card(0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("follow", "expected_act"),
    [(True, "1"), (False, "2")],
)
async def test_set_user_follow_posts_relation_modify_and_refreshes_card(
    follow: bool, expected_act: str
) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake_http = RouteAsyncClient(
        {
            "/x/relation/modify": [{"code": 0, "data": {}}],
            "/x/web-interface/card": [
                {
                    "code": 0,
                    "data": {
                        "card": {
                            "mid": "42",
                            "name": "测试UP",
                            "face": "",
                            "fans": 12346,
                        },
                        "following": follow,
                    },
                }
            ],
        }
    )
    client._client = fake_http

    state = await client.set_user_follow(42, follow=follow)

    assert state["following"] is follow
    assert state["fans"] == 12346
    assert fake_http.calls[0][0].endswith("/x/relation/modify")
    assert fake_http.calls[0][1] == {
        "fid": "42",
        "act": expected_act,
        "re_src": "11",
        "csrf": "csrf123",
    }


@pytest.mark.asyncio
async def test_set_user_follow_requires_login() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")

    with pytest.raises(BilibiliAuthExpiredError):
        await client.set_user_follow(42, follow=True)


@pytest.mark.asyncio
async def test_set_user_follow_keeps_requested_state_when_card_refresh_fails() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake_http = RouteAsyncClient(
        {
            "/x/relation/modify": [{"code": 0, "data": {}}],
            "/x/web-interface/card": [{"code": -352, "message": "风控"}],
        }
    )
    client._client = fake_http

    state = await client.set_user_follow(42, follow=True)

    assert state == {
        "mid": 42,
        "name": "",
        "face": "",
        "sign": "",
        "fans": 0,
        "following": True,
    }


@pytest.mark.asyncio
async def test_set_user_follow_treats_duplicate_follow_as_success() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake_http = RouteAsyncClient(
        {
            "/x/relation/modify": [{"code": 22014, "message": "已经关注用户，无法重复关注"}],
            "/x/web-interface/card": [
                {
                    "code": 0,
                    "data": {
                        "card": {"mid": "42", "name": "测试UP", "fans": 99},
                        "following": True,
                    },
                }
            ],
        }
    )
    client._client = fake_http

    state = await client.set_user_follow(42, follow=True)

    assert state["following"] is True
    assert state["fans"] == 99


@pytest.mark.asyncio
async def test_get_video_comments_returns_top_n_comments() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 123, "stat": {}, "owner": {}}}],
            "/x/v2/reply/main": [
                {
                    "code": 0,
                    "data": {
                        "replies": [
                            {
                                "mid": 1,
                                "member": {"uname": "alice"},
                                "content": {"message": "第一条"},
                                "like": 11,
                            },
                            {
                                "mid": 2,
                                "member": {"uname": "bob"},
                                "content": {"message": "第二条"},
                                "like": 7,
                            },
                        ]
                    },
                }
            ],
        }
    )

    comments = await client.get_video_comments("BV1xx", limit=1)

    assert comments == [
        CommentInfo(mid=1, uname="alice", message="第一条", like_count=11),
    ]


@pytest.mark.asyncio
async def test_get_reply_notifications_returns_feed_items() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=def")
    client._client = RouteAsyncClient(
        {
            "/x/msgfeed/reply": [
                {
                    "code": 0,
                    "data": {
                        "items": [
                            {"id": 2, "item": {"at_details": [{"mid": 99}]}},
                            {"id": 1, "item": {"at_details": []}},
                        ],
                        "cursor": {"is_end": True},
                    },
                }
            ]
        }
    )

    items = await client.get_reply_notifications()

    assert [item["id"] for item in items] == [2, 1]
    assert client._client.calls[0][0].endswith("/x/msgfeed/reply")


async def test_get_reply_notifications_tolerates_a_missing_feed() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=def")
    client._client = RouteAsyncClient({"/x/msgfeed/reply": [{"code": 0, "data": {}}]})

    assert await client.get_reply_notifications() == []


async def test_get_video_comments_follows_cursor_pages() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 123, "stat": {}, "owner": {}}}],
            "/x/v2/reply/main": [
                {
                    "code": 0,
                    "data": {
                        "replies": [
                            {
                                "mid": 1,
                                "member": {"uname": "alice"},
                                "content": {"message": "第一条"},
                            }
                        ],
                        "cursor": {"next": 2, "is_end": False},
                    },
                },
                {
                    "code": 0,
                    "data": {
                        "replies": [
                            {
                                "mid": 2,
                                "member": {"uname": "bob"},
                                "content": {"message": "第二条"},
                            }
                        ],
                        "cursor": {"next": 0, "is_end": True},
                    },
                },
            ],
        }
    )

    comments = await client.get_video_comments("BV1xx", limit=2)

    assert [comment.uname for comment in comments] == ["alice", "bob"]
    pages = [
        params["next"]
        for url, params, _headers in client._client.calls
        if url.endswith("/x/v2/reply/main") and params is not None
    ]
    assert pages == [0, 2]


@pytest.mark.asyncio
async def test_get_video_comments_stops_when_cursor_is_missing() -> None:
    """The pre-cursor response shape must stay a single request, not a loop."""
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 123, "stat": {}, "owner": {}}}],
            "/x/v2/reply/main": [
                {
                    "code": 0,
                    "data": {
                        "replies": [
                            {
                                "mid": 1,
                                "member": {"uname": "alice"},
                                "content": {"message": "第一条"},
                            }
                        ]
                    },
                }
            ],
        }
    )

    comments = await client.get_video_comments("BV1xx", limit=5)

    assert len(comments) == 1
    requests = [url for url, _params, _headers in client._client.calls]
    assert sum(1 for url in requests if url.endswith("/x/v2/reply/main")) == 1


@pytest.mark.asyncio
async def test_get_ranking_returns_empty_list_when_data_is_null() -> None:
    """Regression: B站 ``ranking/v2`` may return ``"data": null`` for empty
    regions or under rate-limiting. The client must degrade to ``[]`` instead
    of raising ``AttributeError`` on ``None.get(...)``.
    """
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient({"code": 0, "data": None})

    items = await client.get_ranking(rid=201)

    assert items == []


@pytest.mark.asyncio
async def test_get_video_info_returns_defaults_when_data_is_null() -> None:
    """Regression: ``/x/web-interface/view`` may return ``"data": null``
    (removed/region-locked videos or rate-limiting). The client must
    degrade to a ``VideoInfo`` with zero/empty defaults instead of raising
    ``KeyError`` on hard indexing.
    """
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient({"code": 0, "data": None})

    info = await client.get_video_info("BV1xx")

    assert info.bvid == "BV1xx"
    assert info.aid == 0
    assert info.title == ""
    assert info.up_name == ""
    assert info.view_count == 0
    assert info.cid == 0
    assert info.tid == 0
    assert info.tid_v2 == 0
    # The live /view payload carries no tag array, so tags stay None here.
    assert info.tags is None


@pytest.mark.asyncio
async def test_get_video_info_fills_zone_ids_from_the_view_payload() -> None:
    """``tid`` / ``tid_v2`` ship in ``/x/web-interface/view`` and cost nothing
    extra; the client must stop dropping them (issue #232, direction 1).

    Live check on 2026-09-11 across eight ranking videos: ``tid`` / ``tid_v2``
    are always present, while the payload's text labels ``tname`` /
    ``tname_v2`` are always empty strings and no ``tag`` array exists at all.
    """
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    client._client = FakeAsyncClient(
        {
            "code": 0,
            "data": {
                "bvid": "BV1xx",
                "aid": 1,
                "cid": 222,
                "tid": 121,
                "tid_v2": 2071,
                "stat": {"view": 10},
                "owner": {"name": "alice", "mid": 7},
            },
        }
    )

    info = await client.get_video_info("BV1xx")

    assert info.cid == 222
    assert info.tid == 121
    assert info.tid_v2 == 2071


@pytest.mark.asyncio
async def test_get_video_info_still_uses_exactly_one_request() -> None:
    """Filling the extra fields must not add a request: tag names are only
    fetched by an explicit :meth:`get_video_tags` call, so the hot path
    (comments, danmaku preheat, play-url) keeps its single ``/view`` round-trip.
    """
    client = BilibiliAPIClient(cookie="SESSDATA=abc")
    fake = FakeAsyncClient({"code": 0, "data": {"bvid": "BV1xx", "tid": 121}})
    client._client = fake

    await client.get_video_info("BV1xx")

    assert len(fake.calls) == 1
    assert fake.calls[0][0].endswith("/x/web-interface/view")


@pytest.mark.asyncio
async def test_get_video_tags_parses_bare_array_payload() -> None:
    """``/x/tag/archive/tags`` returns ``data`` as a bare array of tag objects
    (unlike most endpoints), so it must be coerced with the list helper and the
    names returned in payload order.
    """
    client = BilibiliAPIClient(cookie="")
    client._client = FakeAsyncClient(
        {
            "code": 0,
            "data": [
                {"tag_id": 42642704, "tag_name": "三角洲行动", "type": 1},
                {"tag_id": 100231797, "tag_name": "三角洲行动二洲年", "type": 3},
                {"tag_id": 1, "tag_name": "洲彦祖再集结", "type": 3},
            ],
        }
    )

    tags = await client.get_video_tags("BV1eqYx6UE9V")

    assert tags == ["三角洲行动", "三角洲行动二洲年", "洲彦祖再集结"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"code": 0, "data": []}, []),
        ({"code": 0, "data": None}, []),
        # Blank / missing / non-string names must not become empty-string tags.
        (
            {"code": 0, "data": [{"tag_name": "  "}, {"tag_name": ""}, {}, {"tag_name": None}]},
            [],
        ),
        # Malformed entries are skipped instead of raising mid-payload.
        (
            {"code": 0, "data": ["三角洲行动", {"tag_name": "赛博朋克"}, 42]},
            ["赛博朋克"],
        ),
    ],
)
async def test_get_video_tags_tolerates_empty_and_malformed_payloads(
    payload: dict[str, object],
    expected: list[str],
) -> None:
    client = BilibiliAPIClient(cookie="")
    client._client = FakeAsyncClient(payload)

    assert await client.get_video_tags("BV1xx") == expected


@pytest.mark.asyncio
async def test_get_video_tags_respects_limit() -> None:
    client = BilibiliAPIClient(cookie="")
    client._client = FakeAsyncClient(
        {"code": 0, "data": [{"tag_name": f"标签{index}"} for index in range(6)]}
    )

    assert await client.get_video_tags("BV1xx", limit=2) == ["标签0", "标签1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1])
async def test_get_video_tags_non_positive_limit_returns_empty_without_request(
    limit: int,
) -> None:
    """``limit`` is a hard maximum, so non-positive values yield no tags — and
    short-circuit before any HTTP call, matching the other limit helpers.
    """
    client = BilibiliAPIClient(cookie="")
    fake = FakeAsyncClient({"code": 0, "data": [{"tag_name": "标签0"}]})
    client._client = fake

    assert await client.get_video_tags("BV1xx", limit=limit) == []
    assert fake.calls == []


@pytest.mark.asyncio
async def test_get_video_tags_propagates_api_errors() -> None:
    """A failed tag fetch must stay distinguishable from "this video has no
    tags": the error is not swallowed into an empty list.
    """
    client = BilibiliAPIClient(cookie="")
    client._client = FakeAsyncClient({"code": -404, "message": "啥都木有"})

    with pytest.raises(BilibiliAPIError):
        await client.get_video_tags("BV1xx")


def test_client_bypasses_env_and_system_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    """B站 traffic must never inherit env/system proxies: proxy exit IPs trip
    B站 risk control and a valid cookie reads as "not logged in" (field
    report 2026-07). trust_env stays off; proxy=None means direct."""
    captured: dict[str, object] = {}
    real_async_client = httpx.AsyncClient

    def _capture(*args: object, **kwargs: object) -> httpx.AsyncClient:
        captured.update(kwargs)
        return real_async_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("openbiliclaw.bilibili.api.httpx.AsyncClient", _capture)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")

    client = BilibiliAPIClient(cookie="SESSDATA=abc")

    assert captured["trust_env"] is False
    assert captured["proxy"] is None
    assert client._proxy is None


def test_client_honors_explicit_proxy_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    real_async_client = httpx.AsyncClient

    def _capture(*args: object, **kwargs: object) -> httpx.AsyncClient:
        captured.update(kwargs)
        return real_async_client(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("openbiliclaw.bilibili.api.httpx.AsyncClient", _capture)

    client = BilibiliAPIClient(cookie="", proxy="http://10.0.0.1:8080")

    assert captured["proxy"] == "http://10.0.0.1:8080"
    assert captured["trust_env"] is False
    assert client._proxy == "http://10.0.0.1:8080"


def test_csrf_token_tolerates_non_rfc_chrome_cookie_segment() -> None:
    client = BilibiliAPIClient(
        cookie="bad segment; CURRENT_FNVAL=4048; SESSDATA=session; bili_jct=csrf-token"
    )

    assert client._csrf_token() == "csrf-token"


def test_csrf_token_requires_exact_cookie_names() -> None:
    client = BilibiliAPIClient(cookie="MY_SESSDATA=x; old_bili_jct=y")

    with pytest.raises(BilibiliAuthExpiredError):
        client._csrf_token()


async def test_post_comment_sends_csrf_and_thread_params() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 12345}}],
            "/x/v2/reply/add": [{"code": 0, "data": {"rpid": 987}}],
        }
    )
    client._client = fake

    result = await client.post_comment("BV1xx411c7mD", message="  好视频  ", root=12, parent=34)

    assert result["rpid"] == 987
    post_url, post_data, _headers = fake.calls[-1]
    assert post_url.endswith("/x/v2/reply/add")
    assert post_data["oid"] == 12345
    assert post_data["type"] == 1
    assert post_data["message"] == "好视频"
    assert post_data["csrf"] == "csrf123"
    assert post_data["root"] == "12"
    assert post_data["parent"] == "34"


async def test_post_comment_top_level_omits_thread_params() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 12345}}],
            "/x/v2/reply/add": [{"code": 0, "data": {"rpid": 1}}],
        }
    )
    client._client = fake

    await client.post_comment("BV1xx411c7mD", message="你好")

    _post_url, post_data, _headers = fake.calls[-1]
    assert "root" not in post_data
    assert "parent" not in post_data


async def test_post_comment_rejects_blank_or_long_message() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")

    with pytest.raises(BilibiliAPIError):
        await client.post_comment("BV1xx411c7mD", message="   ")
    with pytest.raises(BilibiliAPIError):
        await client.post_comment("BV1xx411c7mD", message="长" * 1001)


async def test_post_comment_propagates_api_failure() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 12345}}],
            "/x/v2/reply/add": [{"code": -403, "data": None}],
        }
    )
    client._client = fake

    with pytest.raises(BilibiliAPIError):
        await client.post_comment("BV1xx411c7mD", message="你好")


async def test_delete_comment_sends_aid_csrf_and_rpid() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")
    fake = RouteAsyncClient(
        {
            "/x/web-interface/view": [{"code": 0, "data": {"aid": 12345}}],
            "/x/v2/reply/del": [{"code": 0, "data": None}],
        }
    )
    client._client = fake

    await client.delete_comment("BV1xx411c7mD", rpid=987)

    post_url, post_data, _headers = fake.calls[-1]
    assert post_url.endswith("/x/v2/reply/del")
    assert post_data["oid"] == 12345
    assert post_data["type"] == 1
    assert post_data["rpid"] == "987"
    assert post_data["csrf"] == "csrf123"


async def test_send_private_message_posts_to_the_chat_endpoint() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123; DedeUserID=789")
    fake = RouteAsyncClient({"/web_im/v1/web_im/send_msg": [{"code": 0, "data": {"msg_key": 42}}]})
    client._client = fake

    result = await client.send_private_message(123, "  推荐你看这条  ")

    assert result == {"msg_key": 42}
    url, payload, headers = fake.calls[-1]
    assert url == "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg"
    assert payload["msg[sender_uid]"] == "789"
    assert payload["msg[receiver_id]"] == "123"
    assert payload["msg[receiver_type]"] == "1"
    assert payload["msg[msg_type]"] == "1"
    assert payload["csrf"] == payload["csrf_token"] == "csrf123"
    assert payload["msg[dev_id]"].startswith("web_")
    assert '"content": "推荐你看这条"' in str(payload["msg[content]"])
    assert headers is not None and headers["referer"] == "https://www.bilibili.com"


async def test_send_private_message_surfaces_upstream_refusal() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123; DedeUserID=789")
    fake = RouteAsyncClient(
        {
            "/web_im/v1/web_im/send_msg": [
                {"code": 25005, "message": "发送失败，对方设置了不接收陌生人私信"}
            ]
        }
    )
    client._client = fake

    with pytest.raises(BilibiliAPIError) as excinfo:
        await client.send_private_message(123, "hi")

    assert "陌生人私信" in str(excinfo.value)
    assert excinfo.value.code == 25005


async def test_send_private_message_requires_a_logged_in_cookie() -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=csrf123")

    with pytest.raises(BilibiliAuthExpiredError):
        await client.send_private_message(123, "hi")


async def test_get_space_profile_signs_the_wbi_request() -> None:
    client = BilibiliAPIClient(cookie="")
    fake = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {
                    "code": 0,
                    "data": {
                        "wbi_img": {
                            "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                            "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png",
                        }
                    },
                }
            ],
            "/x/space/wbi/acc/info": [{"code": 0, "data": {"mid": 222156, "name": "littlewish"}}],
        }
    )
    client._client = fake

    data = await client.get_space_profile(222156)

    assert data["name"] == "littlewish"
    url, params, _headers = fake.calls[-1]
    assert url.endswith("/x/space/wbi/acc/info")
    assert params["mid"] == "222156"
    assert params["w_rid"]
    assert params["wts"]


@pytest.mark.parametrize(
    ("code", "status"),
    [(0, "confirmed"), (86101, "pending"), (86090, "scanned"), (86038, "expired")],
)
async def test_qr_poll_preserves_codes_and_only_returns_confirmed_cookies(code, status):
    def handler(request):
        return httpx.Response(
            200,
            json={"code": 0, "data": {"code": code, "url": "https://www.bilibili.com/"}},
            headers=[
                ("set-cookie", "SESSDATA=fake-session; Path=/"),
                ("set-cookie", "unrelated=excluded; Path=/"),
            ],
        )

    client = BilibiliAPIClient(cookie="")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await client.poll_qrcode("fake-key")
        assert result["raw_code"] == code
        assert result["status"] == status
        assert result["cookie"] == ("SESSDATA=fake-session" if code == 0 else "")
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_get_following_does_not_collect_for_a_mismatching_account() -> None:
    from openbiliclaw.bilibili.api import BilibiliAuthExpiredError

    client = BilibiliAPIClient(cookie="SESSDATA=abc; DedeUserID=41")
    client._client = RouteAsyncClient(
        {
            "/x/web-interface/nav": [
                {"code": 0, "data": {"isLogin": True, "uname": "alice", "mid": 42}}
            ]
        }
    )
    with pytest.raises(BilibiliAuthExpiredError):
        await client.get_following()
    assert len(client._client.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "empty", "partial", "duplicate", "cap", "owner_changed"])
async def test_special_follow_group_reports_only_verified_fresh_positive_hints(case) -> None:
    cookie = "SESSDATA=fixture; DedeUserID=1"
    client = BilibiliAPIClient(cookie=cookie, min_request_interval=0)
    calls = []
    rows = [{"mid": i, "uname": f"up-{i}"} for i in range(700, 750)]

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/nav"):
            mid = 2 if case == "owner_changed" and calls.count(request.url.path) == 2 else 1
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": mid}})
        assert request.url.path == "/x/relation/tag"
        assert request.url.params["tagid"] == "-10"
        assert request.url.params["ps"] == "50"
        page = int(request.url.params["pn"])
        if case == "empty":
            data = []
        elif case == "cap":
            data = [{"mid": 50 * page + i, "uname": str(i)} for i in range(50)]
        elif page == 1:
            data = rows
        elif case == "partial":
            return httpx.Response(429)
        elif case == "duplicate":
            data = rows[:1]
        else:
            data = {"list": [{"mid": 750, "uname": "up-750"}]}
        return httpx.Response(200, json={"code": 0, "data": data})

    await client._client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client._client = transport
        await client.refresh_special_follow_group(owner_mid="2")
        assert not calls
        await client.refresh_special_follow_group(owner_mid="1")
        hints = client.special_follow_group_candidates()
        if case == "valid":
            assert hints == tuple((str(i), f"up-{i}") for i in range(700, 751))
        else:
            assert not hints
        expected_pages = {
            "valid": 2,
            "empty": 1,
            "partial": 2,
            "duplicate": 2,
            "cap": 5,
            "owner_changed": 2,
        }
        assert calls.count("/x/relation/tag") == expected_pages[case]
        assert calls.count("/x/web-interface/nav") == (
            2 if case in {"valid", "empty", "owner_changed"} else 1
        )
        count = len(calls)
        await client.refresh_special_follow_group(owner_mid="1")
        assert len(calls) == count
        client._special_group_expiry = 0
        assert client.special_follow_group_candidates() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["empty", "absent_group", "unchanged_owner_new_session"])
async def test_special_follow_refresh_does_not_keep_removed_group_hints(outcome) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=first; DedeUserID=1", min_request_interval=0)
    populated = True
    pages = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal pages
        if request.url.path.endswith("/nav"):
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 1}})
        pages += 1
        if populated:
            return httpx.Response(200, json={"code": 0, "data": [{"mid": 999, "uname": "UP"}]})
        if outcome == "absent_group":
            return httpx.Response(200, json={"code": 22104})
        return httpx.Response(200, json={"code": 0, "data": []})

    await client._client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client._client = transport
        await client.refresh_special_follow_group(owner_mid="1")
        assert client.special_follow_group_candidates() == (("999", "UP"),)

        populated = False
        if outcome == "unchanged_owner_new_session":
            client._cookie = "SESSDATA=second; DedeUserID=1"
            assert client.special_follow_group_candidates() == ()
        else:
            client._special_group_refresh_at = 0
        await client.refresh_special_follow_group(owner_mid="1")
        assert not client.special_follow_group_candidates()
        assert pages == 2


@pytest.mark.asyncio
async def test_special_follow_group_has_aggregate_deadline_and_stops_without_retry(
    monkeypatch,
) -> None:
    client = BilibiliAPIClient(cookie="SESSDATA=fixture; DedeUserID=1", min_request_interval=0)
    assert client._SPECIAL_GROUP_TIMEOUT_SECONDS == 6.0
    monkeypatch.setattr(BilibiliAPIClient, "_SPECIAL_GROUP_TIMEOUT_SECONDS", 0.01)
    calls = []

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/nav"):
            return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 1}})
        await asyncio.sleep(2)
        pytest.fail("Slow group request should be cancelled by the operation-wide deadline")

    await client._client.aclose()
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        client._client = transport
        await asyncio.wait_for(client.refresh_special_follow_group(owner_mid="1"), timeout=0.5)
        await client.refresh_special_follow_group(owner_mid="1")
        assert calls == ["/x/web-interface/nav", "/x/relation/tag"]
        assert not client.special_follow_group_candidates()


@pytest.mark.parametrize("private_message", [False, True])
async def test_rotated_csrf_never_uses_a_stale_form(
    monkeypatch: pytest.MonkeyPatch, private_message: bool
) -> None:
    from unittest.mock import AsyncMock

    client = BilibiliAPIClient(cookie="SESSDATA=abc; bili_jct=old; DedeUserID=789")
    post = AsyncMock()
    monkeypatch.setattr(client._client, "post", post)

    async def rotate_during_wait() -> None:
        assert client.try_refresh_cookie("SESSDATA=abc; bili_jct=new; DedeUserID=789")

    monkeypatch.setattr(client, "_respect_rate_limit", rotate_during_wait)
    with pytest.raises(BilibiliAuthExpiredError, match="session changed"):
        if private_message:
            await client.send_private_message(123, "test")
        else:
            await client.set_user_follow(123, follow=True)
    post.assert_not_awaited()
    await client.close()
