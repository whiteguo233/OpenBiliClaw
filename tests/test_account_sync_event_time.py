"""Account sync must record the real moment, not the import moment.

The ledger's ``created_at`` is written by the database at insert time, so a
page of 50 rows shares one second. Bilibili already tells us when a follow /
view / favourite happened (``mtime`` / ``view_at`` / ``fav_time``); these tests
pin that those values reach ``metadata.timestamp`` and that a first import is
flagged as an inventory snapshot instead of a burst of behaviour.
"""

from __future__ import annotations

from typing import Any

import pytest

from openbiliclaw.bilibili.api import FollowingUser
from openbiliclaw.runtime.account_sync import AccountSyncService
from tests.test_account_sync import (
    _FakeClient,
    _FakeMemoryManager,
    _FakeSoulEngine,
    _favorite_folder_with_items,
    _history_item,
)


def _service(**kwargs: Any) -> AccountSyncService:
    return AccountSyncService(
        memory_manager=kwargs.pop("memory_manager", _FakeMemoryManager()),
        bilibili_client=kwargs.pop("bilibili_client", _FakeClient([], [], [])),
        soul_engine=kwargs.pop("soul_engine", _FakeSoulEngine()),
        **kwargs,
    )


def test_follow_event_carries_bilibili_mtime_as_event_time() -> None:
    service = _service()

    [event] = service._following_events([FollowingUser(mid=7, uname="某UP", mtime=1_584_271_945)])

    assert event["metadata"]["timestamp"] == 1_584_271_945
    assert event["metadata"]["mtime"] == 1_584_271_945


def test_follow_without_mtime_never_invents_a_time() -> None:
    """Upstream omission must stay "unknown" — an invented time is worse."""
    service = _service()

    [event] = service._following_events([FollowingUser(mid=7, uname="某UP")])

    assert "timestamp" not in event["metadata"]
    assert "mtime" not in event["metadata"]


def test_history_event_mirrors_view_at_into_canonical_timestamp() -> None:
    service = _service()

    [event] = service._history_events([_history_item("BV1", 1_785_532_358)])

    assert event["metadata"]["timestamp"] == 1_785_532_358
    assert event["metadata"]["view_at"] == 1_785_532_358


def test_favorite_event_mirrors_fav_time_into_canonical_timestamp() -> None:
    service = _service()
    folder = _favorite_folder_with_items(1, "BVF1")
    folder.items[0]["fav_time"] = 1_700_000_000

    [event] = service._favorite_events([folder])

    assert event["metadata"]["timestamp"] == 1_700_000_000
    assert event["metadata"]["fav_time"] == 1_700_000_000


@pytest.mark.asyncio
async def test_first_following_sync_is_marked_as_snapshot() -> None:
    memory = _FakeMemoryManager()
    client = _FakeClient(
        history_items=[],
        favorites=[],
        following=[
            FollowingUser(mid=i, uname=f"up-{i}", mtime=1_600_000_000 + i) for i in range(1, 41)
        ],
    )
    service = _service(memory_manager=memory, bilibili_client=client)

    await service.sync_now()

    follow_events = [event for event in memory.events if event["event_type"] == "follow"]
    assert len(follow_events) == 40
    assert all(event["metadata"].get("snapshot") is True for event in follow_events)
    # Real follow times are months apart, not the import second.
    assert len({event["metadata"]["timestamp"] for event in follow_events}) == 40


@pytest.mark.asyncio
async def test_steady_state_following_sync_is_not_a_snapshot() -> None:
    memory = _FakeMemoryManager(
        {
            "last_history_view_at": 0,
            "last_history_bvid": "",
            "last_favorites_sync_at": "2026-01-01T00:00:00+00:00",
            "favorite_signature": "",
            "last_following_sync_at": "2026-01-01T00:00:00+00:00",
            "following_signature": "1",
            "following_mids": ["1"],
            "last_account_sync_at": "",
            "last_sync_error": "",
        }
    )
    client = _FakeClient(
        history_items=[],
        favorites=[],
        following=[
            FollowingUser(mid=1, uname="old", mtime=1_600_000_000),
            FollowingUser(mid=2, uname="just-followed", mtime=1_790_000_000),
        ],
    )
    service = _service(memory_manager=memory, bilibili_client=client)

    await service.sync_now()

    follow_events = [event for event in memory.events if event["event_type"] == "follow"]
    assert [event["title"] for event in follow_events] == ["just-followed"]
    assert "snapshot" not in follow_events[0]["metadata"]
    assert follow_events[0]["metadata"]["timestamp"] == 1_790_000_000


@pytest.mark.asyncio
async def test_follow_source_marker_survives_partial_account_sync_without_weight_change() -> None:
    from openbiliclaw.soul.event_provenance import apply_event_provenance
    from tests.test_account_sync import _PaginatedClient

    client = _PaginatedClient(
        following_pages=[
            [FollowingUser(mid=mid, uname=f"up-{mid}", special=mid < 50) for mid in range(100)]
        ],
        fail_following_page=2,
    )
    memory = _FakeMemoryManager()
    await _service(bilibili_client=client, memory_manager=memory).sync_now()
    assert client.following_calls == [(1, 100), (2, 100)]
    follows = [event for event in memory.events if event["event_type"] == "follow"]
    metadata = [event["metadata"] for event in follows]
    assert any(item.get("bilibili_special_follow") is True for item in metadata)
    assert any(item.get("bilibili_special_follow") is False for item in metadata)
    assert all(item["signal_strength"] == 0.6 for item in metadata)
    assert all(
        "bilibili_special_follow" not in event["metadata"]
        for event in apply_event_provenance(follows)
    )


@pytest.mark.asyncio
async def test_guided_init_preserves_available_follow_markers_without_expanding_page_budget() -> (
    None
):
    from openbiliclaw.cli import _build_bilibili_init_events, _fetch_bilibili_init_data
    from tests.test_account_sync import _PaginatedClient

    client = _PaginatedClient(
        following_pages=[
            [FollowingUser(mid=i, uname=f"up-{i}") for i in range(1, 51)],
            [
                FollowingUser(mid=51, uname="special", special=True),
                FollowingUser(mid=52, uname="ordinary", special=False),
                FollowingUser(mid=53, uname="older special outside budget", special=True),
            ],
        ],
    )
    history, favorites, following = await _fetch_bilibili_init_data(
        client, history_limit=0, favorite_limit=0, follow_limit=52
    )
    events = _build_bilibili_init_events(
        history=history, favorites_data=favorites, following_data=following
    )
    by_title = {event["title"]: event["metadata"] for event in events}
    assert client.following_calls == [(1, 50), (2, 50)]
    assert len(events) == 52
    assert by_title["special"]["bilibili_special_follow"] is True
    assert by_title["ordinary"]["bilibili_special_follow"] is False
    assert "bilibili_special_follow" not in by_title["up-1"]
    assert "older special outside budget" not in by_title


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [False, True])
async def test_same_mid_marker_change_or_omission_is_not_a_new_follow(initial: bool) -> None:
    from tests.test_account_sync import _PaginatedClient

    first_page = [FollowingUser(mid=mid, uname=f"up-{mid}") for mid in range(1, 101)]
    client = _PaginatedClient(
        following_pages=[first_page, [FollowingUser(mid=101, uname="tracked", special=initial)]]
    )
    memory = _FakeMemoryManager()
    service = _service(bilibili_client=client, memory_manager=memory)
    await service.sync_now()
    signature = memory.state["following_signature"]
    client.following_pages[1] = [FollowingUser(mid=101, uname="tracked", special=not initial)]
    result = await service.sync_now()
    assert result["new_event_count"] == 0
    assert memory.state["following_signature"] == signature
    client.following_pages[1] = [
        FollowingUser(mid=101, uname="tracked"),  # source no longer returns a marker
        FollowingUser(mid=102, uname="new", special=True),
    ]
    result = await service.sync_now()
    assert result["new_event_count"] == 1
    assert client.following_calls == [(1, 100), (2, 100)] * 3
    tracked_events = [event for event in memory.events if event["title"] == "tracked"]
    assert len(tracked_events) == 1
    assert tracked_events[0]["metadata"]["bilibili_special_follow"] is initial
    [new] = [event for event in memory.events if event["title"] == "new"]
    assert new["metadata"]["bilibili_special_follow"] is True
