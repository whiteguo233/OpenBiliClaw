"""First-party Web library mirror; never dispatches a Bilibili mutation."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from typing import TYPE_CHECKING, Annotated, Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from openbiliclaw.bilibili.api import (
    BilibiliAPIClient,
    BilibiliAPIError,
    BilibiliAuthExpiredError,
    FavoriteFolder,
)
from openbiliclaw.bilibili.library import (
    MAX_FOLDERS,
    PAGE_SIZE,
    WATCH_LATER_KEY,
    MirrorSource,
    SnapshotStore,
    read_source,
    retain_previous,
    text_label,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from openbiliclaw.api.auth import AuthGate

_MAX_ID = 2**63 - 1
_MAX_CATALOG = 200
_RATE_LIMITED = {-352, -412, -429, -509}


class RefreshSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_version: str = Field(pattern=r"^[a-f0-9]{64}$")
    folder_ids: list[Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]] = Field(
        max_length=MAX_FOLDERS
    )
    watch_later: StrictBool = False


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
) -> APIRouter:
    """Compose the pull-only mirror with the app's active account and auth gate."""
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
        return BilibiliAPIClient(cookie=cookie, proxy=proxy), cookie

    async def ensure_current(client: BilibiliAPIClient, cookie: str, owner_mid: int) -> None:
        if await _account(client) != owner_mid or resolve_connection()[0] != cookie:
            raise HTTPException(409, detail="bilibili_account_changed")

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
            "folders": [
                {
                    "id": str(folder.media_id),  # retain JS precision for long IDs
                    "label": text_label(folder.title, limit=120, fallback="未命名收藏夹"),
                    "total": max(0, folder.media_count),
                }
                for folder in folders.values()
            ],
            "sources": sources,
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
                        label = (
                            text_label(folder.title, limit=120, fallback="未命名收藏夹")
                            if folder is not None
                            else "稍后再看"
                        )

                        async def page_read(
                            page: int, selected: FavoriteFolder | None = folder
                        ) -> dict[str, Any]:
                            if selected is None:
                                return await client.get_watch_later_page(
                                    page=page, page_size=PAGE_SIZE
                                )
                            return await client.get_favorites_page(
                                selected.media_id, page=page, page_size=PAGE_SIZE
                            )

                        try:
                            if halted:
                                raise BilibiliAPIError("rate limited earlier")
                            source = await read_source(
                                key,
                                label,
                                page_read,
                                folder_count=folder.media_count if folder is not None else None,
                            )
                        except BilibiliAuthExpiredError:
                            raise
                        except (BilibiliAPIError, ValueError) as exc:
                            halted = halted or (
                                isinstance(exc, BilibiliAPIError) and exc.code in _RATE_LIMITED
                            )
                            source = MirrorSource(
                                key=key, label=label, status="error", captured_at=None, items=[]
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
        return {"sources": sources}

    return router
