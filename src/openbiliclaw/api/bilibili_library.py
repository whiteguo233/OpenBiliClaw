"""Account-fenced Web library comparisons and explicit membership operations."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import secrets
import sqlite3
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from openbiliclaw.bilibili.api import (
    BilibiliAPIClient,
    BilibiliAPIError,
    BilibiliAuthExpiredError,
    BilibiliFavoriteDuplicateError,
    FavoriteFolder,
)
from openbiliclaw.bilibili.library import (
    MAX_FOLDERS,
    MAX_PAGES,
    PAGE_SIZE,
    VERIFY_PAGES,
    WATCH_LATER_KEY,
    MirrorItem,
    MirrorSource,
    SnapshotStore,
    read_source,
    retain_previous,
    text_label,
)
from openbiliclaw.saved_sync.models import SavedItemInput

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from openbiliclaw.api.auth import AuthGate
    from openbiliclaw.storage.database import Database

_MAX_ID = 2**63 - 1
_MAX_CATALOG = 200
_LOCAL_LIMIT = 100
_BATCH_LIMIT = 8
_RATE_LIMITED = {-352, -412, -429, -509}


class RefreshSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    folder_ids: list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]] = Field(
        max_length=MAX_FOLDERS
    )
    watch_later: StrictBool = False


LibraryAction = Literal["add_local", "remove_local", "add_remote", "remove_remote"]
Bvid = Annotated[str, Field(pattern=r"^BV[0-9A-Za-z]{10}$")]


class MembershipConfirmation(BaseModel):
    """Explicit account and source authorization for membership changes."""

    model_config = ConfigDict(extra="forbid")

    account_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_key: str = Field(pattern=r"^(?:favorite:[1-9][0-9]{0,18}|watch_later)$")
    confirmed: StrictBool


class MembershipChange(MembershipConfirmation):
    """Exactly one explicitly confirmed destination state change."""

    bvid: Bvid
    action: LibraryAction


class MembershipBatch(MembershipConfirmation):
    """Bounded list of exact additions; deletions must be confirmed individually."""

    bvids: list[Bvid] = Field(min_length=1, max_length=_BATCH_LIMIT)
    action: Literal["add_local", "add_remote"]


def _guard(request: Request, response: Response, gate: AuthGate) -> None:
    # The host app gate authenticates access. Also enforce the same-origin CSRF
    # guard on trusted-local requests, which shortcut the host middleware.
    response.headers["Cache-Control"] = "no-store"
    has_origin = request.headers.get("origin") is not None
    if request.headers.get("sec-fetch-site") in {"same-site", "cross-site"} or not gate.csrf_ok(
        request, require_origin=has_origin
    ):
        raise HTTPException(403, detail="same_origin_required")


async def _account(client: BilibiliAPIClient) -> int:
    nav = await client.get_nav_info()
    if not nav.is_login or type(nav.mid) is not int or not 0 < nav.mid <= _MAX_ID:
        raise BilibiliAuthExpiredError("Bilibili login required", code=-101)
    return nav.mid


async def _folders(client: BilibiliAPIClient) -> dict[int, FavoriteFolder]:
    result: dict[int, FavoriteFolder] = {}
    for folder in (await client.get_favorite_folders())[:_MAX_CATALOG]:
        if 0 < folder.media_id <= _MAX_ID:
            result.setdefault(folder.media_id, folder)
    return result


def _remote_error(exc: BaseException) -> HTTPException:
    if isinstance(exc, BilibiliAuthExpiredError):
        return HTTPException(401, detail="bilibili_login_required")
    if isinstance(exc, BilibiliAPIError) and exc.code in _RATE_LIMITED:
        return HTTPException(429, detail="bilibili_rate_limited")
    if isinstance(exc, TimeoutError):
        return HTTPException(504, detail="bilibili_timeout")
    return HTTPException(502, detail="bilibili_read_failed")


def create_bilibili_library_router(
    *,
    snapshot_path: Path,
    resolve_connection: Callable[[], tuple[str, str | None]],
    get_gate: Callable[[], AuthGate],
    get_database: Callable[[], Database],
    invalidate_saved_state: Callable[[Literal["favorite", "watch_later"], str], None],
) -> APIRouter:
    """Compose the Web library with the active account, app library and auth gate."""
    router = APIRouter(prefix="/api/bilibili/library")
    store = SnapshotStore(snapshot_path)
    secret = secrets.token_bytes(32)
    refresh_lock = asyncio.Lock()

    def version(owner_mid: int, cookie: str) -> str:
        # A browser tab with a stale catalog cannot apply a selection to a
        # different account, even for a watch-later-only selection.
        return hmac.new(secret, f"{owner_mid}\x00{cookie}".encode(), hashlib.sha256).hexdigest()

    def connection() -> tuple[BilibiliAPIClient, str]:
        cookie, proxy = resolve_connection()
        if not cookie:
            raise HTTPException(401, detail="bilibili_login_required")

        def same_connection() -> None:
            if resolve_connection()[0] != cookie:
                raise HTTPException(409, detail="bilibili_account_changed")

        return BilibiliAPIClient(cookie=cookie, proxy=proxy, before_post=same_connection), cookie

    async def ensure_current(client: BilibiliAPIClient, cookie: str, owner_mid: int) -> None:
        if await _account(client) != owner_mid or resolve_connection()[0] != cookie:
            raise HTTPException(409, detail="bilibili_account_changed")

    def local_lists() -> dict[str, Any]:
        database = get_database()
        lists: dict[str, Any] = {}
        for kind in ("favorite", "watch_later"):
            rows = database.list_saved_memberships(kind, _LOCAL_LIMIT + 1, platform="bilibili")
            items = []
            for row in rows[:_LOCAL_LIMIT]:
                bvid = row.get("content_id")
                if isinstance(bvid, str) and re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid):
                    items.append(
                        MirrorItem(
                            bvid=bvid, title=text_label(row.get("title"), limit=240, fallback=bvid)
                        )
                    )
            lists[kind] = {"items": items, "truncated": len(rows) > _LOCAL_LIMIT}
        return lists

    async def read_selected(
        client: BilibiliAPIClient,
        key: str,
        folder: FavoriteFolder | None,
        *,
        max_pages: int = MAX_PAGES,
    ) -> MirrorSource:
        label = (
            text_label(folder.title, limit=120, fallback="未命名收藏夹")
            if folder is not None
            else "稍后再看"
        )

        async def page_read(page: int) -> dict[str, Any]:
            if folder is None:
                return await client.get_watch_later_page(page=page, page_size=PAGE_SIZE)
            return await client.get_favorites_page(folder.media_id, page=page, page_size=PAGE_SIZE)

        return await read_source(
            key,
            label,
            page_read,
            folder_count=folder.media_count if folder is not None else None,
            max_pages=max_pages,
        )

    @router.post("/catalog")
    async def catalog(request: Request, response: Response) -> dict[str, Any]:
        """List current account folders and last safe snapshot after user opt-in."""
        _guard(request, response, get_gate())
        client, cookie = connection()
        try:
            async with asyncio.timeout(15):
                owner_mid = await _account(client)
                folders = await _folders(client)
                await ensure_current(client, cookie, owner_mid)
                sources = await asyncio.to_thread(store.load, owner_mid)
                # The local read awaited; recheck the currently selected connection
                # immediately before returning its private content.
                if resolve_connection()[0] != cookie:
                    raise HTTPException(409, detail="bilibili_account_changed")
        except (BilibiliAPIError, TimeoutError, ValueError) as exc:
            raise _remote_error(exc) from None
        finally:
            await client.close()
        if resolve_connection()[0] != cookie:
            raise HTTPException(409, detail="bilibili_account_changed")
        return {
            "account_version": version(owner_mid, cookie),
            "folder_limit": MAX_FOLDERS,
            "batch_limit": _BATCH_LIMIT,
            "verification_limit": PAGE_SIZE * VERIFY_PAGES,
            "folders": [
                {
                    "id": str(folder.media_id),  # retain JS precision for long IDs
                    "label": text_label(folder.title, limit=120, fallback="未命名收藏夹"),
                    "total": max(0, folder.media_count),
                }
                for folder in folders.values()
            ],
            "sources": sources,
            "local_lists": local_lists(),
        }

    @router.post("/refresh")
    async def refresh(
        selection: RefreshSelection, request: Request, response: Response
    ) -> dict[str, Any]:
        """Manually replace selected snapshots, preserving old rows on partial/failure."""
        _guard(request, response, get_gate())
        folder_ids = [int(value) for value in selection.folder_ids]
        if (not folder_ids and not selection.watch_later) or len(set(folder_ids)) != len(
            folder_ids
        ):
            raise HTTPException(422, detail="invalid_mirror_selection")
        if refresh_lock.locked():
            raise HTTPException(409, detail="bilibili_mirror_busy")
        async with refresh_lock:
            client, cookie = connection()
            try:
                async with asyncio.timeout(35):
                    owner_mid = await _account(client)
                    if not hmac.compare_digest(
                        selection.account_version, version(owner_mid, cookie)
                    ):
                        raise HTTPException(409, detail="bilibili_account_changed")
                    folders = await _folders(client) if folder_ids else {}
                    if not set(folder_ids).issubset(folders):
                        raise HTTPException(409, detail="bilibili_folders_changed")
                    existing = {
                        source.key: source
                        for source in await asyncio.to_thread(store.load, owner_mid)
                    }
                    sources: list[MirrorSource] = []
                    halted = False
                    requested: list[tuple[str, FavoriteFolder | None]] = [
                        (f"favorite:{folder_id}", folders[folder_id]) for folder_id in folder_ids
                    ]
                    if selection.watch_later:
                        requested.append((WATCH_LATER_KEY, None))
                    for key, folder in requested:
                        try:
                            if halted:
                                raise BilibiliAPIError("rate limited earlier")
                            source = await read_selected(client, key, folder)
                        except BilibiliAuthExpiredError:
                            raise
                        except (BilibiliAPIError, ValueError) as exc:
                            halted = halted or (
                                isinstance(exc, BilibiliAPIError) and exc.code in _RATE_LIMITED
                            )
                            source = MirrorSource(
                                key=key,
                                label=(
                                    text_label(folder.title, limit=120, fallback="未命名收藏夹")
                                    if folder is not None
                                    else "稍后再看"
                                ),
                                status="error",
                                captured_at=None,
                                items=[],
                            )
                        sources.append(retain_previous(source, existing.get(key)))
                    await ensure_current(client, cookie, owner_mid)
                    # Bounded snapshot; publish without yielding between the final
                    # account fence and the atomic replace.
                    store.save(owner_mid, sources)
            except (BilibiliAPIError, TimeoutError, ValueError) as exc:
                raise _remote_error(exc) from None
            except OSError:
                raise HTTPException(500, detail="bilibili_mirror_storage_failed") from None
            finally:
                await client.close()
        if resolve_connection()[0] != cookie:
            raise HTTPException(409, detail="bilibili_account_changed")
        return {"sources": sources, "local_lists": local_lists()}

    async def apply_memberships(
        change: MembershipChange | MembershipBatch,
    ) -> dict[str, Any]:
        """Re-check one selected source, then apply only its confirmed exact items."""
        bvids = [change.bvid] if isinstance(change, MembershipChange) else change.bvids
        if len(set(bvids)) != len(bvids):
            raise HTTPException(422, detail="duplicate_bilibili_items")
        if not change.confirmed:
            raise HTTPException(422, detail="bilibili_confirmation_required")
        if refresh_lock.locked():
            raise HTTPException(409, detail="bilibili_mirror_busy")
        kind: Literal["favorite", "watch_later"] = (
            "watch_later" if change.source_key == WATCH_LATER_KEY else "favorite"
        )
        media_id = int(change.source_key.partition(":")[2]) if kind == "favorite" else None
        dispatched = False
        current_bvid: str | None = None
        results: dict[str, str] = {}

        def payload(status: str, *, error: HTTPException | None = None) -> dict[str, Any]:
            result: dict[str, Any] = {"status": status, "local_lists": local_lists()}
            if isinstance(change, MembershipBatch):
                result["results"] = results
            if error is not None:
                result["error"] = error.detail
                result["stopped_at"] = current_bvid
            return result

        def fail(error: HTTPException) -> dict[str, Any]:
            if isinstance(change, MembershipBatch) and results:
                return payload("partial", error=error)
            raise error from None

        async with refresh_lock:
            client, cookie = connection()
            try:
                async with asyncio.timeout(35):
                    owner_mid = await _account(client)
                    if not hmac.compare_digest(change.account_version, version(owner_mid, cookie)):
                        raise HTTPException(409, detail="bilibili_account_changed")
                    if not any(source.key == change.source_key for source in store.load(owner_mid)):
                        raise HTTPException(409, detail="bilibili_source_not_selected")
                    folder = (
                        (await _folders(client)).get(media_id) if media_id is not None else None
                    )
                    if media_id is not None and folder is None:
                        raise HTTPException(409, detail="bilibili_folders_changed")
                    # Absence requires scanning the complete list, within a larger budget
                    # than the Web display. Presence-only operations can act on identities
                    # positively observed in a well-formed bounded window.
                    max_pages = VERIFY_PAGES if change.action == "add_remote" else MAX_PAGES
                    source = await read_selected(
                        client, change.source_key, folder, max_pages=max_pages
                    )
                    remote_items = {row.bvid: row for row in source.items}
                    if source.status != "complete" and (
                        not source.windowed
                        or not set(bvids).issubset(remote_items)
                        and change.action != "remove_local"
                    ):
                        raise HTTPException(409, detail="bilibili_comparison_incomplete")
                    await ensure_current(client, cookie, owner_mid)
                    database = get_database()
                    items = [
                        SavedItemInput("bilibili", bvid, f"https://www.bilibili.com/video/{bvid}")
                        for bvid in bvids
                    ]
                    # Validate all requested origins before performing the first side effect.
                    if change.action == "add_local" and not set(bvids).issubset(remote_items):
                        raise HTTPException(409, detail="bilibili_remote_item_missing")
                    if change.action == "add_remote" and any(
                        database.get_saved_membership(kind, item.item_key) is None for item in items
                    ):
                        raise HTTPException(409, detail="bilibili_local_item_missing")
                    if change.action == "add_remote":
                        new_count = len(set(bvids) - remote_items.keys())
                        if new_count and (
                            source.expected_rows is None
                            or source.expected_rows + new_count > PAGE_SIZE * VERIFY_PAGES
                        ):
                            raise HTTPException(409, detail="bilibili_comparison_limit")
                    for item in items:
                        current_bvid = item.content_id
                        dispatched = False
                        if resolve_connection()[0] != cookie:
                            raise HTTPException(409, detail="bilibili_account_changed")
                        local = database.get_saved_membership(kind, item.item_key) is not None
                        remote_item = remote_items.get(current_bvid)
                        status = "unchanged"
                        match change.action:
                            case "add_local":
                                if not local and remote_item is not None:
                                    database.upsert_saved_membership(
                                        kind,
                                        SavedItemInput(
                                            item.platform,
                                            item.content_id,
                                            item.content_url,
                                            title=remote_item.title,
                                        ),
                                        preserve_existing=True,
                                    )
                                    invalidate_saved_state(kind, item.item_key)
                                    status = "applied"
                            case "remove_local":
                                if local:
                                    database.remove_saved_membership(kind, item.item_key)
                                    invalidate_saved_state(kind, item.item_key)
                                    status = "applied"
                            case "add_remote" | "remove_remote":
                                adding = change.action == "add_remote"
                                if adding and not local:
                                    raise HTTPException(409, detail="bilibili_local_item_missing")
                                if (remote_item is not None) != adding:
                                    try:
                                        dispatched = True
                                        if media_id is not None:
                                            await client.favorite_video(
                                                current_bvid, media_id=media_id, favorite=adding
                                            )
                                        else:
                                            await client.watch_later_video(current_bvid, add=adding)
                                    except BilibiliFavoriteDuplicateError:
                                        if not adding or media_id is None:
                                            raise
                                    # Do not publish an optimistic remote snapshot. The user
                                    # refreshes once to independently check the resulting state.
                                    status = "accepted"
                        results[current_bvid] = status
                    if resolve_connection()[0] != cookie:
                        raise HTTPException(409, detail="bilibili_account_changed")
                    return payload(
                        "accepted"
                        if "accepted" in results.values()
                        else "applied"
                        if "applied" in results.values()
                        else "unchanged"
                    )
            except HTTPException as exc:
                if exc.detail == "bilibili_account_changed":
                    raise
                return fail(exc)
            except (BilibiliAPIError, TimeoutError, ValueError) as exc:
                if dispatched and (not isinstance(exc, BilibiliAPIError) or exc.code in (None, 0)):
                    return fail(HTTPException(502, detail="bilibili_write_unconfirmed"))
                if (
                    dispatched
                    and isinstance(exc, BilibiliAPIError)
                    and (
                        exc.code not in _RATE_LIMITED
                        and not isinstance(exc, BilibiliAuthExpiredError)
                    )
                ):
                    return fail(HTTPException(502, detail="bilibili_write_rejected"))
                return fail(_remote_error(exc))
            except (OSError, sqlite3.Error):
                if dispatched:
                    return fail(HTTPException(502, detail="bilibili_write_unconfirmed"))
                return fail(HTTPException(500, detail="bilibili_mirror_storage_failed"))
            finally:
                await client.close()

    @router.post("/membership")
    async def change_membership(
        change: MembershipChange, request: Request, response: Response
    ) -> dict[str, Any]:
        """Set one desired membership state after explicit confirmation."""
        _guard(request, response, get_gate())
        return await apply_memberships(change)

    @router.post("/reconcile")
    async def reconcile(
        change: MembershipBatch, request: Request, response: Response
    ) -> dict[str, Any]:
        """Apply the explicit additions from one reviewed comparison."""
        _guard(request, response, get_gate())
        return await apply_memberships(change)

    return router
