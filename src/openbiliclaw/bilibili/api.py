"""Bilibili API Client.

Primary interface for interacting with Bilibili, prioritizing the official
and reverse-engineered API for speed and efficiency.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, cast
from urllib.parse import quote, urlencode, urlparse
from xml.etree import ElementTree

import httpx

from openbiliclaw.bilibili.search_backoff import (
    persist_shared_backoff,
    read_shared_backoff,
    snapshot_from_monotonic,
)

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)


def _cookie_value(raw_cookie: str, name: str) -> str:
    """Extract one exact name from a browser-style Cookie request header.

    Chrome may include non-RFC segments that make ``SimpleCookie`` stop parsing
    the remainder of an otherwise valid request header. Ignoring malformed or
    unrelated segments matches browser request semantics without accepting
    partial cookie-name matches.
    """
    for segment in raw_cookie.split(";"):
        key, separator, value = segment.strip().partition("=")
        if separator and key == name:
            return value.strip()
    return ""


class BilibiliAPIError(RuntimeError):
    """Raised when a Bilibili API request returns an application error."""

    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DanmakuFetchResult:
    """Raw danmaku fetch outcome with an explicit retryable failure state."""

    status: Literal["success", "no_data", "transient_failure"]
    texts: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def definitive(self) -> bool:
        return self.status in {"success", "no_data"}


class SubtitleLoginRequiredError(BilibiliAPIError):
    """The player requires a signed-in viewer for this part's caption tracks."""


class BilibiliAuthExpiredError(BilibiliAPIError):
    """Raised when Bilibili reports the current Cookie is logged out."""


class BilibiliFavoriteDuplicateError(BilibiliAPIError):
    """Raised only when the favorite resource-deal endpoint reports a duplicate."""


def _json_object(value: Any) -> dict[str, Any]:
    """Coerce a JSON value into an object for strict typing.

    Returns an empty dict when *value* is ``None`` or not a mapping (common
    when B站 returns ``"data": null`` or a non-object payload under
    rate-limiting or for empty ranking regions).
    """
    if not isinstance(value, dict):
        return {}
    return cast("dict[str, Any]", value)


def _json_list(value: Any) -> list[dict[str, Any]]:
    """Coerce a JSON value into a list of objects for strict typing.

    Returns an empty list when *value* is ``None`` or not a list (common when
    B站 returns ``"result": null`` under rate-limiting).
    """
    if not isinstance(value, list):
        return []
    return cast("list[dict[str, Any]]", value)


def _int_value(value: Any, default: int = 0) -> int:
    """Parse a Bilibili numeric field that may be an int or a numeric string."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


@dataclass
class VideoInfo:
    """Basic video information from Bilibili."""

    bvid: str = ""
    aid: int = 0
    title: str = ""
    description: str = ""
    duration: int = 0  # seconds
    cover_url: str = ""
    up_name: str = ""
    up_mid: int = 0
    view_count: int = 0
    like_count: int = 0
    coin_count: int = 0
    favorite_count: int = 0
    share_count: int = 0
    danmaku_count: int = 0
    tags: list[str] | None = None
    pub_date: str = ""
    # Part ("P1") id — the key for danmaku / subtitle endpoints. Already
    # present in the /x/web-interface/view payload, so reading it costs
    # nothing extra.
    cid: int = 0
    # Legacy / v2 zone ids from the same payload. NOTE: the payload's text
    # labels (``tname`` / ``tname_v2``) come back as empty strings on the live
    # endpoint, so the numeric ids are the only partition signal actually
    # delivered; ``get_video_tags()`` is the supported way to get tag names.
    tid: int = 0
    tid_v2: int = 0


@dataclass
class NavInfo:
    """Basic authenticated user info from the nav endpoint."""

    is_login: bool = False
    uname: str = ""
    mid: int = 0


@dataclass
class FavoriteFolder:
    """Favorite folder metadata."""

    media_id: int
    title: str
    media_count: int = 0


@dataclass
class FavoriteFolderWithItems:
    """Favorite folder plus fetched items."""

    folder: FavoriteFolder
    items: list[dict[str, Any]]
    truncated: bool = False


def favorite_item_is_dead(item: dict[str, Any]) -> bool:
    """Report whether a favourites entry points at a taken-down video.

    Removed videos stay in the folder with ``attr`` set and their title replaced
    by the literal string "已失效视频" — 6% of a real 200-item sample. The
    content is gone, so there is nothing to learn from the entry, and both init
    and account sync drop it rather than feed "已失效视频" to the analyzer as an
    interest. The title check is a fallback for responses without ``attr``.
    """
    attr = item.get("attr")
    if isinstance(attr, bool):
        return attr
    if isinstance(attr, (int, float)):
        return int(attr) != 0
    return str(item.get("title", "")).strip() == "已失效视频"


@dataclass
class FollowingUser:
    """Basic followed user info.

    ``mtime`` is Bilibili's own "when did I follow this account" timestamp
    (epoch seconds, returned by ``/x/relation/followings``). It is the only
    honest time a follow can carry, and dropping it is why an account import
    used to look like "followed 40 creators in one second": without it the
    ledger fell back to the import moment. Zero means upstream omitted it.
    """

    mid: int
    uname: str
    sign: str = ""
    mtime: int = 0
    # Upstream omits the marker in some response shapes. Unknown is not false.
    special: bool | None = None


def _following_special(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip() in ("0", "1"):
        return value.strip() == "1"
    return None


@dataclass
class CommentInfo:
    """Basic comment info.

    ``rpid`` / ``root`` / ``parent`` are the ids needed to answer a comment
    inside its thread: ``root`` is the thread's top-level reply and
    ``parent`` the reply being answered. They default to 0 so older callers
    that only read ``message`` / ``uname`` keep working unchanged.
    """

    mid: int
    uname: str
    message: str
    like_count: int = 0
    ctime: int = 0
    reply_count: int = 0
    avatar: str = ""
    rpid: int = 0
    root: int = 0
    parent: int = 0


# B站 caps a reply page regardless of ``ps``; 20 is the documented page size.
_COMMENT_PAGE_SIZE = 20
# Paging is bounded so one fish turn can never turn into an unbounded walk
# through a hot comment section.
_COMMENT_MAX_PAGES = 5


def _comment_from_reply(reply: dict[str, Any]) -> CommentInfo:
    """Project one ``/x/v2/reply/main`` reply object onto :class:`CommentInfo`."""
    return CommentInfo(
        mid=_int_value(reply.get("mid")),
        uname=str(_json_object(reply.get("member", {})).get("uname", "")),
        message=str(_json_object(reply.get("content", {})).get("message", "")),
        like_count=_int_value(reply.get("like")),
        ctime=_int_value(reply.get("ctime")),
        reply_count=_int_value(reply.get("rcount")),
        avatar=str(_json_object(reply.get("member", {})).get("avatar", "")),
        rpid=_int_value(reply.get("rpid")),
        root=_int_value(reply.get("root")),
        parent=_int_value(reply.get("parent")),
    )


class BilibiliAPIClient:
    """Client for Bilibili's web API.

    This is the primary data access layer (API-first approach).
    For operations not supported by the API, use BilibiliBrowser.
    """

    _BASE_URL = "https://api.bilibili.com"
    # Private messages live on a different host (same cookie / csrf).
    _VC_BASE_URL = "https://api.vc.bilibili.com"
    DEFAULT_USER_AGENT: ClassVar[str] = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
    _SEARCH_WEB_LOCATION = 1430654
    # A v_voucher exhaustion is usually recoverable WBI-key churn / mild
    # rate limiting, so it gets a short, escalating back-off. A genuine
    # HTTP 412 is an explicit IP-level block and gets the longer hard
    # cooldown instead (see ``_SEARCH_COOLDOWN_412_SECONDS``).
    _SEARCH_COOLDOWN_BASE_SECONDS: ClassVar[float] = 180.0
    _SEARCH_COOLDOWN_412_SECONDS: ClassVar[float] = 600.0
    _SEARCH_COOLDOWN_MAX_SECONDS: ClassVar[float] = 1800.0
    _SEARCH_DOM_FALLBACK_SECONDS: ClassVar[float] = 180.0
    # A single challenged keyword (transient churn) must NOT zero out the
    # whole search round + the explore strategy that shares this cooldown.
    # Only trip the process-wide cooldown after this many *consecutive*
    # keyword-level v_voucher exhaustions; any success resets the streak.
    _SEARCH_VOUCHER_BLOCK_THRESHOLD: ClassVar[int] = 3
    _search_cooldown_until: ClassVar[float] = 0.0
    _search_cooldown_level: ClassVar[int] = 0
    _search_voucher_block_streak: ClassVar[int] = 0
    _search_dom_fallback_until: ClassVar[float] = 0.0
    # Recovery-probe bookkeeping: a lifted block is discovered by one probe
    # request halfway through the cooldown window instead of idling the full
    # (up to 1800s) cooldown out. Wall/mono anchors for the active window and
    # whether this process already spent the in-memory fallback probe.
    _search_cooldown_activated_mono: ClassVar[float] = 0.0
    _search_cooldown_activated_wall: ClassVar[float] = 0.0
    _search_cooldown_probe_used: ClassVar[bool] = False
    # Process-wide LRU for /view payloads: one discovery round resolves the
    # same bvid through get_video_info() (scoring), _resolve_aid() (save
    # writes), cid lookup (danmaku/subtitle/play) and the API layer, each of
    # which used to re-issue the request. The key carries a SESSDATA
    # fingerprint because anonymous and authenticated responses can differ.
    _VIEW_DATA_CACHE_TTL_SECONDS: ClassVar[float] = 600.0
    _VIEW_DATA_CACHE_MAX_ENTRIES: ClassVar[int] = 512
    _view_data_cache: ClassVar[OrderedDict[str, tuple[float, dict[str, Any]]]] = OrderedDict()
    _WBI_MIXIN_KEY_ENC_TAB = [
        46,
        47,
        18,
        2,
        53,
        8,
        23,
        32,
        15,
        50,
        10,
        31,
        58,
        3,
        45,
        35,
        27,
        43,
        5,
        49,
        33,
        9,
        42,
        19,
        29,
        28,
        14,
        39,
        12,
        38,
        41,
        13,
        37,
        48,
        7,
        16,
        24,
        55,
        40,
        61,
        26,
        17,
        0,
        1,
        60,
        51,
        30,
        4,
        22,
        25,
        54,
        21,
        56,
        59,
        6,
        63,
        57,
        62,
        11,
        36,
        20,
        34,
        44,
        52,
    ]

    _WBI_KEY_TTL: float = 300.0  # Refresh WBI keys every 5 minutes
    _search_backoff_cleared_wall: ClassVar[float] = 0.0
    _search_backoff_generation: ClassVar[int] = 0

    def __init__(
        self,
        cookie: str = "",
        *,
        min_request_interval: float = 0.2,
        proxy: str | None = None,
        before_post: Callable[[], None] | None = None,
    ) -> None:
        self._cookie = cookie
        self._before_post = before_post
        self._min_request_interval = min_request_interval
        self._proxy = proxy or None
        self._last_request_at = 0.0
        self._rate_limit_lock = asyncio.Lock()
        self._wbi_lock = asyncio.Lock()
        self._special_group_refresh_at = 0.0
        self._special_group_cookie = cookie
        self._special_group_expiry = 0.0
        self._special_group: tuple[tuple[str, str], ...] = ()
        self._cached_wbi_keys: tuple[str, str] | None = None
        self._wbi_keys_fetched_at: float = 0.0
        self._favorite_folder_locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(
            headers={
                "User-Agent": self.DEFAULT_USER_AGENT,
                "Referer": "https://www.bilibili.com",
            },
            timeout=30.0,
            # B站 is a CN domain: direct connection always works, while an
            # inherited proxy (httpx trust_env reads env vars AND the OS
            # system proxy — Clash & co.) routes through an exit IP that
            # B站 risk-controls, showing logged-in users as "not logged
            # in". Never inherit; [bilibili].proxy opts back in for
            # networks that genuinely require one.
            trust_env=False,
            proxy=self._proxy,
        )
        if cookie:
            self._client.headers["Cookie"] = cookie

    def try_refresh_cookie(self, cookie: str) -> bool:
        """Rotate one account's session in place; isolate account switches via rebuild."""
        if self._cookie == cookie:
            return True
        if self._cookie and cookie:
            owner = self.following_owner_mid
            if not owner or owner != _cookie_value(cookie, "DedeUserID"):
                return False

        # No await between the explicit header and CSRF/identity state. Discard
        # response cookies too, so clearing the header really means anonymous.
        if cookie:
            self._client.headers["Cookie"] = cookie
        else:
            self._client.headers.pop("Cookie", None)
        self._client.cookies.clear()
        self._cookie = cookie
        self._cached_wbi_keys = None
        self._special_group_cookie = cookie
        self._special_group_refresh_at = self._special_group_expiry = 0.0
        self._special_group = ()
        return True

    @property
    def is_authenticated(self) -> bool:
        """Whether we have a valid authentication cookie."""
        return bool(self._cookie)

    async def _respect_rate_limit(self) -> None:
        """Wait to keep a minimum interval between requests (serialized)."""
        async with self._rate_limit_lock:
            elapsed = time.monotonic() - self._last_request_at
            remaining = self._min_request_interval - elapsed
            if remaining > 0:
                await asyncio.sleep(remaining)
            self._last_request_at = time.monotonic()

    @classmethod
    def _merge_shared_backoff(cls) -> None:
        """Adopt any stricter backoff — or probe clear — another process persisted.

        The CLI runs API server + worker + discovery worker as separate
        processes, each with its own copy of the ClassVars below. On-disk
        deadlines are wall-clock epochs and normally merge with ``max``,
        except when a newer ``cleared_at`` / ``generation`` proves another
        process's recovery probe cleared the active incident, in which case
        the local cooldown is zeroed so sibling processes stop idling.
        """
        shared = read_shared_backoff()
        if shared is None:
            return
        now_wall = time.time()
        now_monotonic = time.monotonic()
        if cls._search_cooldown_until > 0.0 and cls._search_cooldown_until <= now_monotonic:
            cls._search_cooldown_until = 0.0
        if cls._search_dom_fallback_until > 0.0 and cls._search_dom_fallback_until <= now_monotonic:
            cls._search_dom_fallback_until = 0.0

        cleared_advanced = (
            shared.cleared_at > cls._search_backoff_cleared_wall
            or shared.generation > cls._search_backoff_generation
        )
        if cleared_advanced:
            if shared.cleared_at > cls._search_backoff_cleared_wall:
                cls._search_backoff_cleared_wall = shared.cleared_at
            if shared.generation > cls._search_backoff_generation:
                cls._search_backoff_generation = shared.generation
            if cls._search_cooldown_activated_wall <= shared.cleared_at:
                cls._search_cooldown_until = 0.0
                cls._search_dom_fallback_until = 0.0
                cls._search_cooldown_level = 0
                cls._search_voucher_block_streak = 0
                cls._search_cooldown_activated_mono = 0.0
                cls._search_cooldown_activated_wall = 0.0
                cls._search_cooldown_probe_used = False

        cooldown_remaining = shared.cooldown_until - now_wall
        if (
            cooldown_remaining > 0.0
            and cooldown_remaining > cls._search_cooldown_until - now_monotonic
        ):
            cls._search_cooldown_until = now_monotonic + cooldown_remaining
        fallback_remaining = shared.dom_fallback_until - now_wall
        if (
            fallback_remaining > 0.0
            and fallback_remaining > cls._search_dom_fallback_until - now_monotonic
        ):
            cls._search_dom_fallback_until = now_monotonic + fallback_remaining
        if shared.counters_fresh(now_wall):
            cls._search_cooldown_level = max(cls._search_cooldown_level, shared.cooldown_level)
            cls._search_voucher_block_streak = max(
                cls._search_voucher_block_streak,
                shared.voucher_block_streak,
            )
        if cooldown_remaining > 0.0 and shared.activated_at > 0.0:
            cls._search_cooldown_activated_wall = max(
                cls._search_cooldown_activated_wall,
                shared.activated_at,
            )

    @classmethod
    def _persist_search_backoff(cls, *, reset_counters: bool = False) -> None:
        """Mirror the in-process backoff state to the shared state file."""
        persist_shared_backoff(
            snapshot_from_monotonic(
                cooldown_until=cls._search_cooldown_until,
                cooldown_level=cls._search_cooldown_level,
                voucher_block_streak=cls._search_voucher_block_streak,
                dom_fallback_until=cls._search_dom_fallback_until,
                activated_at=cls._search_cooldown_activated_wall,
            ),
            reset_counters=reset_counters,
        )

    @classmethod
    def _consume_search_recovery_probe(cls) -> bool:
        """Allow exactly one probe request halfway through an active cooldown.

        Uses a single atomic read-modify-write lock on the shared backoff file
        so concurrent processes cannot race and fire duplicate probes.
        """
        from .search_backoff import try_consume_search_recovery_probe

        cls._merge_shared_backoff()
        used_shared_store, claimed = try_consume_search_recovery_probe(time.time())
        if used_shared_store:
            return claimed
        if cls._search_cooldown_probe_used or cls._search_cooldown_activated_mono <= 0.0:
            return False
        window = cls._search_cooldown_until - cls._search_cooldown_activated_mono
        if window <= 0.0:
            return False
        if time.monotonic() < cls._search_cooldown_activated_mono + window / 2:
            return False
        cls._search_cooldown_probe_used = True
        return True

    @classmethod
    def _clear_search_cooldown_after_probe(cls) -> None:
        """Clear the whole cooldown once a recovery probe proved search healthy."""
        now_wall = time.time()
        cls._search_cooldown_until = 0.0
        cls._search_dom_fallback_until = 0.0
        cls._search_cooldown_level = 0
        cls._search_voucher_block_streak = 0
        cls._search_cooldown_activated_mono = 0.0
        cls._search_cooldown_activated_wall = 0.0
        cls._search_cooldown_probe_used = False
        cls._search_backoff_cleared_wall = max(cls._search_backoff_cleared_wall, now_wall)
        cls._search_backoff_generation += 1
        persist_shared_backoff(
            snapshot_from_monotonic(
                cooldown_until=0.0,
                cooldown_level=0,
                voucher_block_streak=0,
                dom_fallback_until=0.0,
            ),
            clear=True,
        )

    @classmethod
    def search_cooldown_remaining(cls) -> float:
        """Seconds remaining in the shared Bilibili search cooldown."""
        cls._merge_shared_backoff()
        return max(0.0, cls._search_cooldown_until - time.monotonic())

    @classmethod
    def search_dom_fallback_remaining(cls) -> float:
        """Seconds remaining while rendered-page search fallback is preferred."""
        cls._merge_shared_backoff()
        return max(0.0, cls._search_dom_fallback_until - time.monotonic())

    @classmethod
    def _activate_search_dom_fallback(cls, *, seconds: float | None = None) -> float:
        """Ask the extension-search producer to try DOM search soon.

        This signal is intentionally weaker than the global cooldown: API
        search may keep probing, but the browser extension can backfill via a
        rendered search page while the API path looks degraded.
        """
        cls._merge_shared_backoff()
        duration = cls._SEARCH_DOM_FALLBACK_SECONDS if seconds is None else seconds
        cls._search_dom_fallback_until = max(
            cls._search_dom_fallback_until,
            time.monotonic() + duration,
        )
        cls._persist_search_backoff()
        return duration

    @classmethod
    def _activate_search_cooldown(cls, *, base_seconds: float | None = None) -> float:
        """Back off all search clients after repeated v_voucher/412 blocks.

        ``base_seconds`` overrides the per-step base (412 blocks pass the
        longer hard-cooldown base); the escalation multiplier and absolute
        ceiling are shared across both causes.
        """
        cls._merge_shared_backoff()
        cls._search_cooldown_level = min(cls._search_cooldown_level + 1, 3)
        base = cls._SEARCH_COOLDOWN_BASE_SECONDS if base_seconds is None else base_seconds
        duration = min(
            base * cls._search_cooldown_level,
            cls._SEARCH_COOLDOWN_MAX_SECONDS,
        )
        cls._search_cooldown_until = max(
            cls._search_cooldown_until,
            time.monotonic() + duration,
        )
        cls._search_cooldown_activated_mono = time.monotonic()
        cls._search_cooldown_activated_wall = time.time()
        cls._search_cooldown_probe_used = False
        # Persists the whole snapshot (cooldown deadline included) via the
        # dom-fallback activation below.
        cls._activate_search_dom_fallback(seconds=duration)
        return duration

    @classmethod
    def _record_voucher_block(cls) -> float:
        """Record one keyword exhausting its v_voucher retries.

        Returns the cooldown duration if this block crossed the
        consecutive-failure threshold (the whole search path now backs
        off), or ``0.0`` if search stays live and only this one keyword is
        dropped — a lone challenged keyword is usually transient WBI churn,
        not an IP-level block, and must not strand the search round +
        explore for the full cooldown.
        """
        cls._merge_shared_backoff()
        cls._search_voucher_block_streak += 1
        cls._persist_search_backoff()
        if cls._search_voucher_block_streak >= cls._SEARCH_VOUCHER_BLOCK_THRESHOLD:
            return cls._activate_search_cooldown()
        return 0.0

    @classmethod
    def _reset_search_cooldown_backoff(cls) -> None:
        """Reset escalation + the v_voucher streak once search succeeds again."""
        cls._search_cooldown_level = 0
        cls._search_voucher_block_streak = 0
        cls._persist_search_backoff(reset_counters=True)

    @staticmethod
    def _sanitized_http_error(
        method: str,
        path: str,
        exc: httpx.HTTPError,
    ) -> BilibiliAPIError:
        """Map transport failures without exposing request or response payloads."""
        if isinstance(exc, httpx.HTTPStatusError):
            status_code = exc.response.status_code
            if status_code in {412, 429}:
                code = -status_code
                return BilibiliAPIError(
                    f"Bilibili API {method} rate limited on {path} (code {code})",
                    code=code,
                )
        return BilibiliAPIError(f"Bilibili API {method} failed on {path}")

    @staticmethod
    def _decode_json_payload(resp: Any, path: str) -> dict[str, Any]:
        """Decode a JSON object response, wrapping non-JSON/non-dict bodies."""
        try:
            raw = resp.json()
        except ValueError as exc:
            raise BilibiliAPIError(f"Bilibili API returned invalid JSON on {path}") from exc
        if not isinstance(raw, dict):
            raise BilibiliAPIError(f"Bilibili API returned invalid data on {path}")
        return cast("dict[str, Any]", raw)

    async def _get_raw_data(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform a rate-limited GET request, validate ``code``, and return ``data``."""
        await self._respect_rate_limit()
        try:
            resp = await self._client.get(
                f"{self._BASE_URL}{path}",
                params=params,
                headers=headers,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise self._sanitized_http_error("GET", path, exc) from exc

        payload = self._decode_json_payload(resp, path)
        try:
            code = int(payload.get("code", 0))
        except (TypeError, ValueError) as exc:
            raise BilibiliAPIError(f"Bilibili API returned invalid code on {path}") from exc
        if code == -101:
            detail = (
                f"Bilibili session expired on {path} (-101). "
                "Please re-authenticate in the browser or keep the extension "
                "online to sync a fresh Cookie."
            )
            logger.warning("%s", detail)
            raise BilibiliAuthExpiredError(detail, code=code)
        if code != 0:
            message = str(payload.get("message", "Bilibili API request failed"))
            raise BilibiliAPIError(message, code=code)
        return payload.get("data")

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Perform a GET request and return the decoded `data` payload."""
        return _json_object(await self._get_raw_data(path, params=params, headers=headers))

    def _csrf_token(self) -> str:
        """Return the CSRF token after validating the authenticated Cookie."""
        session = _cookie_value(self._cookie, "SESSDATA")
        csrf = _cookie_value(self._cookie, "bili_jct")
        if not session or not csrf:
            raise BilibiliAuthExpiredError(
                "Bilibili login required for native save",
                code=-101,
            )
        return csrf

    async def _post_json(self, path: str, *, data: dict[str, Any]) -> dict[str, Any]:
        """Perform an authenticated form POST and return its decoded data object."""
        csrf = self._csrf_token()
        await self._respect_rate_limit()
        if self._csrf_token() != csrf:
            raise BilibiliAuthExpiredError("Bilibili session changed before POST")
        if self._before_post is not None:
            self._before_post()
        try:
            resp = await self._client.post(f"{self._BASE_URL}{path}", data=data)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise self._sanitized_http_error("POST", path, exc) from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise BilibiliAPIError(f"Bilibili API returned invalid JSON on {path}") from exc
        if not isinstance(payload, dict):
            raise BilibiliAPIError(f"Bilibili API returned invalid data on {path}")

        raw_code = payload.get("code", 0)
        try:
            code = int(raw_code)
        except (TypeError, ValueError) as exc:
            raise BilibiliAPIError(f"Bilibili API returned invalid code on {path}") from exc
        if code == -101:
            raise BilibiliAuthExpiredError(
                f"Bilibili login required for native save (code {code})",
                code=code,
            )
        if code != 0:
            raise BilibiliAPIError(
                f"Bilibili API request failed on {path} (code {code})",
                code=code,
            )

        result = payload.get("data", {})
        if result is None:
            return {}
        if not isinstance(result, dict):
            raise BilibiliAPIError(f"Bilibili API returned invalid data on {path}")
        return cast("dict[str, Any]", result)

    async def _get_wbi_keys(self) -> tuple[str, str]:
        """Fetch and cache the WBI image/sub keys used for signed search requests.

        Keys are refreshed after :attr:`_WBI_KEY_TTL` seconds because B站
        rotates them periodically — stale keys cause search to return an
        empty ``v_voucher`` response instead of actual results.
        """
        if (
            self._cached_wbi_keys is not None
            and (time.monotonic() - self._wbi_keys_fetched_at) < self._WBI_KEY_TTL
        ):
            return self._cached_wbi_keys

        async with self._wbi_lock:
            if (
                self._cached_wbi_keys is not None
                and (time.monotonic() - self._wbi_keys_fetched_at) < self._WBI_KEY_TTL
            ):
                return self._cached_wbi_keys

            await self._respect_rate_limit()
            try:
                resp = await self._client.get(f"{self._BASE_URL}/x/web-interface/nav")
                resp.raise_for_status()
            except httpx.HTTPError as exc:
                raise self._sanitized_http_error("GET", "/x/web-interface/nav", exc) from exc

            payload = self._decode_json_payload(resp, "/x/web-interface/nav")
            data = _json_object(payload.get("data", {}))
            wbi_img = _json_object(data.get("wbi_img", {}))
            img_key = self._extract_wbi_key_component(str(wbi_img.get("img_url", "")))
            sub_key = self._extract_wbi_key_component(str(wbi_img.get("sub_url", "")))
            if not img_key or not sub_key:
                raise BilibiliAPIError("Missing wbi keys in nav response")
            self._cached_wbi_keys = (img_key, sub_key)
            self._wbi_keys_fetched_at = time.monotonic()
            return self._cached_wbi_keys

    @staticmethod
    def _extract_wbi_key_component(url: str) -> str:
        """Return the key segment from a WBI image URL."""
        path = urlparse(url).path
        filename = path.rsplit("/", 1)[-1]
        return filename.rsplit(".", 1)[0]

    @classmethod
    def _build_wbi_mixin_key(cls, img_key: str, sub_key: str) -> str:
        """Build the mixed key used by Bilibili WBI request signing."""
        merged = img_key + sub_key
        return "".join(merged[index] for index in cls._WBI_MIXIN_KEY_ENC_TAB)[:32]

    @classmethod
    def _sign_wbi_params(
        cls,
        params: dict[str, object],
        *,
        img_key: str,
        sub_key: str,
    ) -> dict[str, str]:
        """Sign search params using Bilibili's WBI algorithm."""
        mixin_key = cls._build_wbi_mixin_key(img_key, sub_key)
        signed_params = {**params, "wts": int(time.time())}
        ordered_items = sorted(signed_params.items())
        sanitized = {key: re.sub(r"[!'()*]", "", str(value)) for key, value in ordered_items}
        query = urlencode(sanitized)
        sanitized["w_rid"] = hashlib.md5((query + mixin_key).encode()).hexdigest()
        return sanitized

    async def get_space_profile(self, mid: int) -> dict[str, Any]:
        """Return a public user profile (``name`` / ``mid`` / ``sign``) by mid.

        Uses the WBI-signed ``/x/space/wbi/acc/info`` endpoint, which answers
        anonymously. The Blue Fish Lab needs the owner's nickname to @ them
        when the owner's own cookie has expired; it must not require that
        cookie just to read a public display name.
        """

        target = int(mid)
        if target <= 0:
            raise ValueError("mid 不合法")
        img_key, sub_key = await self._get_wbi_keys()
        params = self._sign_wbi_params({"mid": target}, img_key=img_key, sub_key=sub_key)
        return await self._get_json("/x/space/wbi/acc/info", params=params)

    async def get_nav_info(self) -> NavInfo:
        """Get the current login state from Bilibili nav API."""
        data = await self._get_json("/x/web-interface/nav")
        return NavInfo(
            is_login=bool(data.get("isLogin", False)),
            uname=str(data.get("uname", "")),
            mid=int(data.get("mid", 0)),
        )

    def _view_cache_key(self, bvid: str) -> str:
        """Cache key scoped by login identity: anon and authed /view payloads differ."""
        sessdata = _cookie_value(self._cookie, "SESSDATA")
        identity = hashlib.sha256(sessdata.encode()).hexdigest()[:12] if sessdata else "anon"
        return f"{identity}:{bvid}"

    @classmethod
    def _view_cache_get(cls, key: str) -> dict[str, Any] | None:
        entry = cls._view_data_cache.get(key)
        if entry is None:
            return None
        fetched_at, payload = entry
        if time.monotonic() - fetched_at > cls._VIEW_DATA_CACHE_TTL_SECONDS:
            cls._view_data_cache.pop(key, None)
            return None
        cls._view_data_cache.move_to_end(key)
        return payload

    @classmethod
    def _view_cache_put(cls, key: str, payload: dict[str, Any]) -> None:
        cls._view_data_cache[key] = (time.monotonic(), payload)
        cls._view_data_cache.move_to_end(key)
        while len(cls._view_data_cache) > cls._VIEW_DATA_CACHE_MAX_ENTRIES:
            cls._view_data_cache.popitem(last=False)

    async def get_video_view_data(self, bvid: str) -> dict[str, Any]:
        """Fetch the /view data object, falling back to the WBI-signed endpoint.

        Bilibili occasionally bans the plain ``/x/web-interface/view`` endpoint
        for a given network/IP (HTTP 412). The WBI-signed sibling
        ``/x/web-interface/wbi/view`` is still accepted by the web API and is
        the standard web client path for this payload.

        Successful payloads are cached process-wide for
        ``_VIEW_DATA_CACHE_TTL_SECONDS`` (keyed by bvid + login identity) so a
        discovery round that touches the same video through scoring, danmaku,
        play info and save writes only issues one request; failures are never
        cached.
        """
        key = self._view_cache_key(bvid)
        cached = self._view_cache_get(key)
        if cached is not None:
            return cached
        try:
            data = await self._get_json("/x/web-interface/view", params={"bvid": bvid})
        except BilibiliAPIError as exc:
            if exc.code != -412:
                raise
            logger.warning(
                "Bilibili plain /view blocked with 412; retrying via WBI view (bvid=%s)",
                bvid,
            )
            img_key, sub_key = await self._get_wbi_keys()
            signed = self._sign_wbi_params({"bvid": bvid}, img_key=img_key, sub_key=sub_key)
            data = await self._get_json(
                "/x/web-interface/wbi/view",
                params=signed,
            )
        self._view_cache_put(key, data)
        return data

    async def get_video_info(self, bvid: str) -> VideoInfo:
        """Get video information by BV ID.

        Args:
            bvid: Bilibili video BV ID.

        Returns:
            VideoInfo dataclass. Everything is read from the single
            ``/x/web-interface/view`` payload — including ``cid`` and the
            ``tid`` / ``tid_v2`` zone ids, so no extra request is issued.

        Note:
            The live payload does **not** carry a ``tag`` array, and its text
            zone labels (``tname`` / ``tname_v2``) are empty strings, so
            ``VideoInfo.tags`` stays ``None`` here. Use
            :meth:`get_video_tags` when tag names are needed.
        """
        data = await self.get_video_view_data(bvid)
        stat = _json_object(data.get("stat", {}))
        owner = _json_object(data.get("owner", {}))

        return VideoInfo(
            bvid=data.get("bvid", bvid),
            aid=data.get("aid", 0),
            title=data.get("title", ""),
            description=data.get("desc", ""),
            duration=data.get("duration", 0),
            cover_url=data.get("pic", ""),
            up_name=owner.get("name", ""),
            up_mid=owner.get("mid", 0),
            view_count=stat.get("view", 0),
            like_count=stat.get("like", 0),
            coin_count=stat.get("coin", 0),
            favorite_count=stat.get("favorite", 0),
            share_count=stat.get("share", 0),
            danmaku_count=stat.get("danmaku", 0),
            pub_date=data.get("pubdate", ""),
            cid=int(data.get("cid", 0) or 0),
            tid=int(data.get("tid", 0) or 0),
            tid_v2=int(data.get("tid_v2", 0) or 0),
        )

    async def get_video_tags(self, bvid: str, *, limit: int = 20) -> list[str]:
        """Fetch the public tag names of a video, oldest-published first.

        Uses ``/x/tag/archive/tags`` — the endpoint the web player reads for
        the tag row under a video. It is anonymous-safe (verified without a
        Cookie) and far lighter than ``/x/web-interface/view/detail``, which
        would drag in Card / Related / Reply alongside ``Tags``.

        The ``data`` payload is a bare array of tag objects, not an object, so
        it is coerced with :func:`_json_list` instead of being indexed as a
        dict.

        Args:
            bvid: Bilibili video BV ID.
            limit: Maximum number of tag names to return. Non-positive values
                return an empty list without issuing a request.

        Returns:
            Tag names in payload order; blank names are skipped. Returns an
            empty list when the video has no tags — callers that need to
            distinguish "no tags" from "fetch failed" must let the
            :class:`BilibiliAPIError` propagate.
        """
        item_limit = max(0, int(limit))
        if item_limit == 0:
            return []
        data = await self._get_raw_data("/x/tag/archive/tags", params={"bvid": bvid})
        tags: list[str] = []
        for item in _json_list(data):
            if not isinstance(item, dict):
                continue
            name = str(item.get("tag_name", "") or "").strip()
            if name:
                tags.append(name)
            if len(tags) >= item_limit:
                break
        return tags

    async def get_subtitle_tracks(self, bvid: str, cid: int) -> list[dict[str, Any]]:
        """Return the subtitle tracks published for one exact Bilibili part."""
        subtitles: list[dict[str, Any]] = []
        img_key, sub_key = await self._get_wbi_keys()
        signed_player_params = self._sign_wbi_params(
            {"bvid": bvid, "cid": cid},
            img_key=img_key,
            sub_key=sub_key,
        )
        player_data = await self._get_json(
            "/x/player/wbi/v2",
            params=signed_player_params,
        )
        raw_subtitle = player_data.get("subtitle", {})
        if isinstance(raw_subtitle, dict):
            for item in raw_subtitle.get("subtitles", []) or []:
                if not isinstance(item, dict):
                    continue
                raw_url = str(item.get("subtitle_url", "") or "")
                if raw_url.startswith("//"):
                    raw_url = f"https:{raw_url}"
                if raw_url:
                    subtitles.append(
                        {
                            "lan": str(item.get("lan", "") or ""),
                            "name": str(item.get("lan_doc", "") or item.get("lan", "")),
                            "url": raw_url,
                        }
                    )
        if not subtitles and player_data.get("need_login_subtitle"):
            raise SubtitleLoginRequiredError("获取该分集字幕需要登录 B 站")
        return subtitles

    async def get_play_info(
        self,
        bvid: str,
        cid: int | None = None,
        qn: int = 80,
        preferred_codec: str = "avc",
    ) -> dict[str, Any]:
        """Fetch a flattened Bilibili playback payload for native players.

        The backend owns Cookie/WBI concerns; the returned dict matches the
        mobile client's ``/api/bilibili/player/play-url`` contract.
        """
        if cid is None:
            cid = (await self.get_video_info(bvid)).cid
        if not cid:
            raise BilibiliAPIError("missing cid", code=-404)

        img_key, sub_key = await self._get_wbi_keys()
        params: dict[str, object] = {
            "bvid": bvid,
            "cid": cid,
            "qn": qn,
            "fnval": 4048,
            "fnver": 0,
            "fourk": 1,
            "platform": "html5",
            "high_quality": 1,
            "gaia_source": "pre-load",
            "web_location": 1315873,
        }
        data = await self._get_json(
            "/x/player/wbi/playurl",
            params=self._sign_wbi_params(
                params,
                img_key=img_key,
                sub_key=sub_key,
            ),
        )

        pages_data: list[dict[str, Any]] = []
        try:
            pages_raw = await self._get_raw_data(
                "/x/player/pagelist",
                params={"bvid": bvid},
            )
            if isinstance(pages_raw, list):
                pages_data = [dict(item) for item in pages_raw if isinstance(item, dict)]
        except BilibiliAPIError:
            logger.debug("pagelist fetch failed for bvid=%s", bvid, exc_info=True)

        qualities: list[dict[str, Any]] = []
        for item in data.get("support_formats", []) or []:
            if not isinstance(item, dict):
                continue
            qualities.append(
                {
                    "qn": int(item.get("quality", 0) or 0),
                    "label": item.get("new_description")
                    or item.get("display_desc")
                    or item.get("quality", ""),
                    "width": int(item.get("width", 0) or 0),
                    "height": int(item.get("height", 0) or 0),
                }
            )

        # Fallback: B 站 sometimes returns no video/audio objects when the
        # request was made with an invalid fnval/quality combination.
        if not qualities:
            for item in data.get("support_formats", []) or []:
                if not isinstance(item, dict):
                    continue
                qualities.append(
                    {
                        "qn": int(item.get("quality", 0) or 0),
                        "label": item.get("new_description")
                        or item.get("display_desc")
                        or str(item.get("quality", "")),
                        "width": int(item.get("width", 0) or 0),
                        "height": int(item.get("height", 0) or 0),
                    }
                )

        video = None
        audio = None
        dash = data.get("dash")
        if isinstance(dash, dict):
            video_items = dash.get("video", []) or []
            audio_items = dash.get("audio", []) or []
            if isinstance(video_items, list) and video_items:
                # DASH responses contain several qualities even when qn is
                # explicit. Choose that quality first, then its preferred
                # codec; the first AVC stream may be a different resolution.
                candidates = [item for item in video_items if isinstance(item, dict)]
                matching_quality = [
                    item for item in candidates if int(item.get("id", 0) or 0) == qn
                ]
                candidates = matching_quality or candidates
                preferred = []
                for item in candidates:
                    codec = str(item.get("codecs", "") or "")
                    if codec.lower().startswith(preferred_codec.lower()):
                        preferred.append(item)
                chosen = (preferred or candidates)[0] if candidates else None
                if isinstance(chosen, dict):
                    video = {
                        "qn": int(chosen.get("id", 0) or 0),
                        "label": "",
                        "codec": str(chosen.get("codecs", "") or ""),
                        "url": str(chosen.get("baseUrl") or chosen.get("base_url") or ""),
                        "backup_urls": list(
                            chosen.get("backupUrl") or chosen.get("backup_url") or []
                        ),
                        "width": int(chosen.get("width", 0) or 0),
                        "height": int(chosen.get("height", 0) or 0),
                        "bandwidth": int(chosen.get("bandwidth", 0) or 0),
                        "mime_type": str(chosen.get("mimeType") or chosen.get("mime_type") or ""),
                    }
            if isinstance(audio_items, list) and audio_items:
                chosen_audio = audio_items[0]
                if isinstance(chosen_audio, dict):
                    audio = {
                        "qn": int(chosen_audio.get("id", 0) or 0),
                        "codec": str(chosen_audio.get("codecs", "") or ""),
                        "url": str(
                            chosen_audio.get("baseUrl") or chosen_audio.get("base_url") or ""
                        ),
                        "backup_urls": list(
                            chosen_audio.get("backupUrl") or chosen_audio.get("backup_url") or []
                        ),
                        "width": 0,
                        "height": 0,
                        "bandwidth": int(chosen_audio.get("bandwidth", 0) or 0),
                        "mime_type": str(
                            chosen_audio.get("mimeType") or chosen_audio.get("mime_type") or ""
                        ),
                    }

        durl = data.get("durl")
        if video is None and isinstance(durl, list) and durl:
            first = durl[0]
            if isinstance(first, dict):
                video = {
                    "qn": int(data.get("quality", 0) or 0),
                    "label": "",
                    "codec": "mp4",
                    "url": str(first.get("url", "") or ""),
                    "backup_urls": list(first.get("backup_url", []) or []),
                    "width": 0,
                    "height": 0,
                    "bandwidth": 0,
                    "mime_type": "video/mp4",
                }

        subtitles: list[dict[str, Any]] = []
        try:
            subtitles = await self.get_subtitle_tracks(bvid, cid)
        except BilibiliAPIError:
            logger.debug("subtitle fetch failed for bvid=%s cid=%s", bvid, cid, exc_info=True)

        duration = int(data.get("timelength", 0) or 0)
        if duration and duration > 1000:
            duration = duration // 1000

        return {
            "bvid": bvid,
            "cid": cid,
            "duration": duration,
            "pages": [
                {
                    "cid": int(page.get("cid", 0) or 0),
                    "page": int(page.get("page", 0) or 0),
                    "part": str(page.get("part", "") or ""),
                    "duration": int(page.get("duration", 0) or 0),
                    "dimension": {
                        "width": int(page.get("dimension", {}).get("width", 0) or 0)
                        if isinstance(page.get("dimension"), dict)
                        else 0,
                        "height": int(page.get("dimension", {}).get("height", 0) or 0)
                        if isinstance(page.get("dimension"), dict)
                        else 0,
                    },
                }
                for page in pages_data
            ],
            "qualities": qualities,
            "video": video,
            "audio": audio,
            "subtitles": subtitles,
            "danmaku": {
                "url": f"https://api.bilibili.com/x/v1/dm/list.so?oid={cid}",
                "headers": {
                    "referer": "https://www.bilibili.com",
                    "user-agent": str(self._client.headers.get("User-Agent", "")),
                },
            },
            "headers": {
                "referer": "https://www.bilibili.com",
                "user-agent": str(self._client.headers.get("User-Agent", "")),
                **({"cookie": self._cookie} if self._cookie else {}),
            },
            "expires_at": "",
        }

    async def generate_qrcode(self) -> dict[str, Any]:
        """Generate a Bilibili web QR login link."""
        await self._respect_rate_limit()
        try:
            resp = await self._client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise self._sanitized_http_error("GET", "passport/qrcode/generate", exc) from exc
        payload = self._decode_json_payload(resp, "passport/qrcode/generate")
        if int(payload.get("code", 0) or 0) != 0:
            raise BilibiliAPIError(
                str(payload.get("message", "generate qrcode failed")),
                code=int(payload.get("code", 0) or 0),
            )
        return _json_object(payload.get("data", {}))

    async def poll_qrcode(self, qrcode_key: str) -> dict[str, Any]:
        """Poll a Bilibili web QR login key and return a normalized status."""
        await self._respect_rate_limit()
        try:
            resp = await self._client.get(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll",
                params={"qrcode_key": qrcode_key},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise self._sanitized_http_error("GET", "passport/qrcode/poll", exc) from exc
        payload = self._decode_json_payload(resp, "passport/qrcode/poll")
        if int(payload.get("code", 0) or 0) != 0:
            raise BilibiliAPIError(
                str(payload.get("message", "poll qrcode failed")),
                code=int(payload.get("code", 0) or 0),
            )
        data = _json_object(payload.get("data", {}))
        inner_code = int(data.get("code", 86101))
        message = str(data.get("message", "") or "")
        status = {
            0: "confirmed",
            86101: "pending",
            86090: "scanned",
            86038: "expired",
        }.get(inner_code, "pending")
        # Web QR login can deliver credentials via Set-Cookie instead of URL
        # parameters. Only use this response, never a previous account's jar.
        allowed = {"SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "sid"}
        cookie = (
            "; ".join(
                f"{item.name}={item.value}" for item in resp.cookies.jar if item.name in allowed
            )
            if status == "confirmed"
            else ""
        )
        return {
            "status": status,
            "message": message,
            "url": str(data.get("url", "") or ""),
            "qrcode_key": qrcode_key,
            "raw_code": inner_code,
            "cookie": cookie,
        }

    async def search(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 20,
        order: str = "totalrank",
        *,
        pubtime_begin: int | None = None,
        pubtime_end: int | None = None,
    ) -> list[dict[str, Any]]:
        """Search for videos by keyword.

        Args:
            keyword: Search query.
            page: Page number.
            page_size: Results per page.

        Returns:
            List of search result dicts.
        """
        cooldown_remaining = self.search_cooldown_remaining()
        probe = False
        if cooldown_remaining > 0:
            if type(self)._consume_search_recovery_probe():
                # Halfway through the cooldown: one single-attempt probe to
                # discover a lifted block early instead of idling the full
                # window out. A failed probe simply re-arms the cooldown via
                # the normal 412 / v_voucher handlers below.
                probe = True
                logger.info(
                    "Bilibili search recovery probe: cooldown has %.0fs left — "
                    "testing recovery with a single request (query=%r)",
                    cooldown_remaining,
                    keyword,
                )
            else:
                logger.info(
                    "Bilibili search cooldown active (%.0fs left) — skipping query=%r",
                    cooldown_remaining,
                    keyword,
                )
                return []

        # v0.3.55+: 3 attempts with exponential backoff (was 2 with 1.5s
        # linear). Production logs (2026-05-05) showed 141 v_voucher
        # challenges in 43 minutes; with only 1 retry, ~9 full search
        # rounds returned 0 results because keywords got challenged twice
        # and we gave up. The new schedule (1.5s / 5s / 15s = ~21s total
        # per keyword) lets the WBI key churn settle without immediately
        # surrendering. Steady-state cost is zero — retries don't fire
        # when keys are healthy.
        #
        # Fast-fail once a storm is suspected: the first keyword to fail in
        # a fresh round gets the full retry budget so transient churn can
        # settle, but once one keyword has already fully exhausted
        # (streak>0) we drop to a single quick probe — confirming a real
        # storm in a few fast attempts instead of hammering B站 with doomed
        # ~21s retry chains per keyword (which would only deepen the block).
        max_attempts = 1 if probe or type(self)._search_voucher_block_streak > 0 else 3
        backoff_schedule = (1.5, 5.0, 15.0)
        for attempt in range(max_attempts):
            try:
                img_key, sub_key = await self._get_wbi_keys()
                search_params: dict[str, object] = {
                    "keyword": keyword,
                    "search_type": "video",
                    "page": page,
                    "page_size": page_size,
                    "order": order,
                    "web_location": self._SEARCH_WEB_LOCATION,
                }
                if pubtime_begin is not None:
                    search_params["pubtime_begin"] = max(0, int(pubtime_begin))
                if pubtime_end is not None:
                    search_params["pubtime_end"] = max(0, int(pubtime_end))
                data = await self._get_json(
                    "/x/web-interface/wbi/search/type",
                    params=self._sign_wbi_params(
                        search_params,
                        img_key=img_key,
                        sub_key=sub_key,
                    ),
                    headers={
                        "Referer": (
                            f"https://search.bilibili.com/all?keyword={quote(keyword, safe='')}"
                        ),
                        "Origin": "https://search.bilibili.com",
                    },
                )
            except BilibiliAPIError as exc:
                cause = exc.__cause__
                if isinstance(cause, httpx.HTTPStatusError) and cause.response.status_code == 412:
                    # 412 is an explicit IP-level block — back off hard and
                    # immediately (no streak threshold), with the longer base.
                    duration = self._activate_search_cooldown(
                        base_seconds=self._SEARCH_COOLDOWN_412_SECONDS
                    )
                    logger.warning(
                        "Bilibili search blocked with 412 for query=%r — "
                        "cooling down search for %.0fs",
                        keyword,
                        duration,
                    )
                    return []
                self._activate_search_dom_fallback()
                raise

            # Detect v_voucher-only response (stale WBI keys or rate limit)
            if "v_voucher" in data and data.get("result") is None:
                if attempt < max_attempts - 1:
                    delay = backoff_schedule[attempt]
                    logger.info(
                        "Search v_voucher challenge (attempt %d/%d) for query=%r — "
                        "refreshing WBI keys, retry in %.1fs",
                        attempt + 1,
                        max_attempts,
                        keyword,
                        delay,
                    )
                    self._cached_wbi_keys = None
                    await asyncio.sleep(delay)
                    continue
                # Final attempt also got v_voucher. Record the block; only
                # trip the shared cooldown once consecutive keyword failures
                # cross the threshold — a lone challenged keyword just gets
                # dropped so the rest of the round (and explore) stays live.
                self._activate_search_dom_fallback()
                duration = self._record_voucher_block()
                if duration > 0:
                    logger.warning(
                        "Search v_voucher storm confirmed (%d consecutive blocked "
                        "queries, latest=%r) — cooling down search for %.0fs "
                        "(likely WBI storm or IP rate limit)",
                        type(self)._search_voucher_block_streak,
                        keyword,
                        duration,
                    )
                else:
                    logger.info(
                        "Search v_voucher challenge persisted for query=%r "
                        "(streak %d/%d) — dropping this keyword; search stays live",
                        keyword,
                        type(self)._search_voucher_block_streak,
                        self._SEARCH_VOUCHER_BLOCK_THRESHOLD,
                    )
                return []

            results = _json_list(data.get("result", []))
            if probe:
                self._clear_search_cooldown_after_probe()
                logger.info(
                    "Bilibili search recovery probe succeeded (query=%r) — cooldown cleared",
                    keyword,
                )
            else:
                self._reset_search_cooldown_backoff()
            if not results:
                logger.debug("Search returned empty result for query=%r", keyword)
            return results
        return []

    async def get_user_history(self, max_items: int = 100) -> list[dict[str, Any]]:
        """Get the authenticated user's watch history.

        Requires valid authentication cookie.

        Args:
            max_items: Maximum number of history items to fetch. 0 means fetch all.

        Returns:
            List of history item dicts.
        """
        if not self.is_authenticated:
            logger.warning("Cannot fetch history without authentication.")
            return []

        items: list[dict[str, Any]] = []
        cursor_params: dict[str, Any] = {"type": "archive"}
        seen_cursors: set[tuple[Any, Any]] = set()
        while max_items == 0 or len(items) < max_items:
            data = await self._get_json(
                "/x/web-interface/history/cursor",
                params=cursor_params,
            )
            batch = _json_list(data.get("list", []))
            if not batch:
                break
            items.extend(batch)
            cursor = _json_object(data.get("cursor", {}))
            next_max = cursor.get("max")
            next_view_at = cursor.get("view_at")
            if not next_max or not next_view_at:
                break
            cursor_key = (next_max, next_view_at)
            if cursor_key in seen_cursors:
                break
            seen_cursors.add(cursor_key)
            cursor_params = {
                "type": "archive",
                "max": next_max,
                "view_at": next_view_at,
            }
        return items if max_items == 0 else items[:max_items]

    async def get_favorites(
        self,
        media_id: int,
        *,
        max_items: int = 20,
        page_size: int = 20,
    ) -> list[dict[str, Any]]:
        """Get content from a favorites folder.

        Args:
            media_id: Favorites folder media ID.
            max_items: Maximum number of favorite items to fetch.
            page_size: Page size for the Bilibili resource list endpoint.

        Returns:
            List of favorite item dicts.
        """
        item_limit = max(0, int(max_items))
        if item_limit <= 0:
            return []

        effective_page_size = max(1, min(int(page_size), 20))
        items: list[dict[str, Any]] = []
        page = 1
        while len(items) < item_limit:
            data = await self.get_favorites_page(media_id, page=page, page_size=effective_page_size)
            batch = _json_list(data.get("medias", []))
            if not batch:
                break
            items.extend(batch)
            has_more = data.get("has_more")
            if has_more is not None:
                if not bool(has_more):
                    break
            elif len(batch) < effective_page_size:
                break
            page += 1
        return items[:item_limit]

    async def get_favorites_page(
        self, media_id: int, *, page: int, page_size: int
    ) -> dict[str, Any]:
        """Read one folder page including the upstream pagination evidence."""
        return await self._get_json(
            "/x/v3/fav/resource/list",
            params={"media_id": media_id, "pn": page, "ps": page_size},
        )

    async def get_watch_later_page(self, *, page: int, page_size: int) -> dict[str, Any]:
        """Read the same paginated queue used by bilibili.com/watchlater/."""
        return await self._get_json(
            "/x/v2/history/toview/web",
            params={"pn": page, "ps": page_size, "viewed": 0, "key": "", "asc": 0, "need_split": 1},
        )

    async def get_favorite_folders(self) -> list[FavoriteFolder]:
        """Get the authenticated user's favorite folder metadata."""
        nav = await self.get_nav_info()
        data = await self._get_json(
            "/x/v3/fav/folder/created/list-all",
            params={"up_mid": nav.mid},
        )
        folders = _json_list(data.get("list", []))
        return [
            FavoriteFolder(
                media_id=int(folder.get("id", 0)),
                title=str(folder.get("title", "")),
                media_count=int(folder.get("media_count", 0)),
            )
            for folder in folders
        ]

    async def ensure_favorite_folder(self, title: str) -> FavoriteFolder:
        """Return an exact-title favorite folder, creating it when absent."""
        csrf = self._csrf_token()
        lock = self._favorite_folder_locks.setdefault(title, asyncio.Lock())
        async with lock:
            for folder in await self.get_favorite_folders():
                if folder.title == title:
                    if folder.media_id <= 0:
                        raise BilibiliAPIError("Bilibili returned an invalid favorite folder id")
                    return folder

            data = await self._post_json(
                "/x/v3/fav/folder/add",
                data={
                    "title": title,
                    "intro": "",
                    "privacy": 0,
                    "csrf": csrf,
                },
            )
            raw_media_id = data.get("id")
            try:
                if isinstance(raw_media_id, bool) or not isinstance(raw_media_id, (int, str)):
                    raise ValueError
                media_id = int(raw_media_id)
            except (TypeError, ValueError) as exc:
                raise BilibiliAPIError("Bilibili returned an invalid favorite folder id") from exc
            if media_id <= 0:
                raise BilibiliAPIError("Bilibili returned an invalid favorite folder id")
            return FavoriteFolder(media_id=media_id, title=title)

    async def add_video_to_favorite(self, bvid: str, media_id: int) -> None:
        """Add a Bilibili video to an existing favorite folder."""
        csrf = self._csrf_token()
        aid = await self._resolve_aid(bvid)
        try:
            await self._post_json(
                "/x/v3/fav/resource/deal",
                data={
                    "rid": aid,
                    "type": 2,
                    "add_media_ids": str(media_id),
                    "del_media_ids": "",
                    "csrf": csrf,
                },
            )
        except BilibiliAPIError as exc:
            if exc.code == 11201:
                raise BilibiliFavoriteDuplicateError(
                    "Bilibili favorite already contains this video (code 11201)",
                    code=11201,
                ) from exc
            raise

    async def add_video_to_watch_later(self, bvid: str) -> None:
        """Add a Bilibili video to the authenticated account's watch-later list."""
        csrf = self._csrf_token()
        aid = await self._resolve_aid(bvid)
        await self._post_json(
            "/x/v2/history/toview/add",
            data={"aid": aid, "csrf": csrf},
        )

    async def _resolve_aid(self, bvid: str) -> int:
        """Resolve a BV ID through the application-code-aware view endpoint."""
        data = await self.get_video_view_data(bvid)
        aid = data.get("aid")
        if isinstance(aid, bool) or not isinstance(aid, int) or aid <= 0:
            raise BilibiliAPIError("Bilibili returned an invalid video aid")
        return aid

    async def get_all_favorites(
        self,
        *,
        max_folders: int = 10,
        max_items_per_folder: int = 50,
        max_total_items: int | None = None,
    ) -> list[FavoriteFolderWithItems]:
        """Get favorite folders and fetch each folder's items within budget."""
        folders = await self.get_favorite_folders()
        folder_limit = max(0, int(max_items_per_folder))
        folder_count = max(0, int(max_folders))
        if folder_count <= 0 or folder_limit <= 0:
            return []

        remaining_total: int | None
        if max_total_items is None:
            remaining_total = None
        else:
            remaining_total = max(0, int(max_total_items))
            if remaining_total <= 0:
                return []

        aggregated: list[FavoriteFolderWithItems] = []
        for folder in folders[:folder_count]:
            if remaining_total is not None and remaining_total <= 0:
                break
            current_limit = folder_limit
            if remaining_total is not None:
                current_limit = min(current_limit, remaining_total)
            limited_items = await self.get_favorites(folder.media_id, max_items=current_limit)
            aggregated.append(
                FavoriteFolderWithItems(
                    folder=folder,
                    items=limited_items,
                    truncated=folder.media_count > len(limited_items),
                )
            )
            if remaining_total is not None:
                remaining_total -= len(limited_items)
        return aggregated

    @property
    def following_owner_mid(self) -> str:
        """Cookie account hint; a following request also confirms it via nav."""
        value = _cookie_value(self._cookie, "DedeUserID")
        if not _cookie_value(self._cookie, "SESSDATA") or not (
            value.isascii() and value.isdecimal() and 1 <= len(value) <= 20
        ):
            return ""
        return str(int(value)) if int(value) > 0 else ""

    async def get_following(
        self,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> list[FollowingUser]:
        """Get the authenticated user's following list."""
        owner_mid = self.following_owner_mid
        nav = await self.get_nav_info()
        if owner_mid and (not nav.is_login or str(nav.mid) != owner_mid):
            raise BilibiliAuthExpiredError("Bilibili following account identity changed")
        data = await self._get_json(
            "/x/relation/followings",
            params={"vmid": nav.mid, "pn": page, "ps": page_size},
        )
        users = _json_list(data.get("list", []))
        return [
            FollowingUser(
                mid=int(user.get("mid", 0)),
                uname=str(user.get("uname", "")),
                sign=str(user.get("sign", "")),
                # Seconds, per the upstream contract ("关注时间，秒级时间戳").
                # Never substitute the fetch time here: one sync covering 500
                # follows would stamp them all with a single moment again.
                mtime=max(0, _int_value(user.get("mtime"))),
                special=_following_special(user.get("special")),
            )
            for user in users
        ]

    def special_follow_group_candidates(self) -> tuple[tuple[str, str], ...]:
        """Recent group-only hints for this exact client session, never durable follows."""
        if (
            self._special_group_cookie != self._cookie
            or time.monotonic() >= self._special_group_expiry
        ):
            return ()
        return self._special_group

    _SPECIAL_GROUP_TIMEOUT_SECONDS: ClassVar[float] = 6.0

    async def refresh_special_follow_group(self, *, owner_mid: str) -> None:
        """Read one bounded private group snapshot; absence never changes account state.

        The group is a best-effort supplement, not a verified complete inventory:
        publish positive hints only after reaching a well-formed short page and
        confirming the owner at both ends. Do not reuse an old group on errors.
        """
        cookie = self._cookie
        if not owner_mid or self.following_owner_mid != owner_mid:
            return
        now = time.monotonic()
        if self._special_group_cookie == cookie and now < self._special_group_refresh_at:
            return
        self._special_group_cookie = cookie
        self._special_group = ()
        self._special_group_expiry = 0.0
        self._special_group_refresh_at = now + 15 * 60
        try:
            async with asyncio.timeout(self._SPECIAL_GROUP_TIMEOUT_SECONDS):
                nav = await self.get_nav_info()
                if not nav.is_login or str(nav.mid) != owner_mid or self._cookie != cookie:
                    return
                members: dict[str, str] = {}
                for page in range(1, 6):
                    payload: object = await self._get_raw_data(
                        "/x/relation/tag", params={"tagid": -10, "pn": page, "ps": 50}
                    )
                    if self._cookie != cookie:
                        return
                    raw = payload.get("list") if isinstance(payload, dict) else payload
                    if not isinstance(raw, list) or len(raw) > 50:
                        return
                    for item in raw:
                        if not isinstance(item, dict):
                            return
                        mid = item.get("mid")
                        name = item.get("uname")
                        if (
                            type(mid) is not int
                            or mid <= 0
                            or not isinstance(name, str)
                            or not name.strip()
                        ):
                            return
                        key = str(mid)
                        if key in members:
                            return
                        members[key] = name.strip()[:100]
                    if len(raw) < 50:
                        break
                else:
                    return
                nav = await self.get_nav_info()
                if not nav.is_login or str(nav.mid) != owner_mid or self._cookie != cookie:
                    return
        except (BilibiliAPIError, TimeoutError, ValueError, TypeError, AttributeError):
            # Includes unavailable group, malformed responses and upstream
            # throttling; do not retry or turn the result into an unfollow.
            return
        self._special_group = tuple(sorted(members.items(), key=lambda row: int(row[0])))
        self._special_group_expiry = time.monotonic() + 20 * 60

    async def get_user_card(self, mid: int) -> dict[str, Any]:
        """Get an UP's public card plus the current user's follow state.

        The mobile native player already knows the video owner from
        ``/api/bilibili/video/info``; this endpoint enriches that owner with the
        fan count and whether the logged-in account follows them. Bilibili's
        ``/x/web-interface/card`` returns ``following`` next to the public card
        for an authenticated Cookie, so one upstream request covers both fields.

        Args:
            mid: UP's numeric Bilibili user id. Must be positive.

        Returns:
            A flat dict: ``mid`` / ``name`` / ``face`` / ``sign`` / ``fans`` /
            ``following``. ``face`` is normalized to https because Bilibili
            sometimes returns a protocol-relative ``//i0.hdslb.com/...`` URL.

        Raises:
            BilibiliAPIError: ``mid`` is not positive or Bilibili returns an
                application error (including ``-352`` risk control).
        """
        user_id = int(mid)
        if user_id <= 0:
            raise BilibiliAPIError("invalid mid", code=-400)
        data = await self._get_json(
            "/x/web-interface/card",
            params={"mid": user_id, "photo": "false"},
        )
        card = _json_object(data.get("card", {}))
        face = str(card.get("face", "") or "").strip()
        if face.startswith("//"):
            face = f"https:{face}"
        return {
            "mid": _int_value(card.get("mid"), user_id) or user_id,
            "name": str(card.get("name", "") or "").strip(),
            "face": face,
            "sign": str(card.get("sign", "") or "").strip(),
            "fans": max(0, _int_value(card.get("fans"))),
            "following": bool(data.get("following", False)),
        }

    async def set_user_follow(self, mid: int, *, follow: bool) -> dict[str, Any]:
        """Follow or unfollow an UP and return the refreshed card state.

        ``/x/relation/modify`` is the web follow endpoint: ``act=1`` follows and
        ``act=2`` unfollows. It requires the logged-in account's CSRF token
        (``bili_jct``), which is why follow writes stay on the backend; the
        mobile client never calls this endpoint directly. After a successful
        modify the card is fetched again so callers render Bilibili's
        authoritative ``following`` flag and fan count instead of a local guess.

        ``re_src=11`` is the video-page follow source used by the web player.
        When Bilibili applied the change but the follow-up card fetch fails
        (for example transient risk control), the requested state is returned so
        the UI does not roll back a successful action. Bilibili's ``22014``
        ("已经关注用户，无法重复关注") is treated as success because it means the
        account is already in the requested state, which can happen when the
        client's card snapshot was stale.

        Raises:
            BilibiliAPIError: ``mid`` is not positive or Bilibili rejects the
                relation change.
        """
        user_id = int(mid)
        if user_id <= 0:
            raise BilibiliAPIError("invalid mid", code=-400)
        try:
            await self._post_json(
                "/x/relation/modify",
                data={
                    "fid": str(user_id),
                    "act": "1" if follow else "2",
                    "re_src": "11",
                    "csrf": self._csrf_token(),
                },
            )
        except BilibiliAPIError as exc:
            if follow and exc.code == 22014:
                logger.debug("follow is already active (mid=%s)", user_id)
            else:
                raise
        try:
            return await self.get_user_card(user_id)
        except BilibiliAPIError:
            logger.debug(
                "refreshing user card after follow change failed (mid=%s)",
                user_id,
                exc_info=True,
            )
            return {
                "mid": user_id,
                "name": "",
                "face": "",
                "sign": "",
                "fans": 0,
                "following": follow,
            }

    async def get_related_videos(self, bvid: str) -> list[dict[str, Any]]:
        """Get related/recommended videos for a given video.

        Args:
            bvid: Source video BV ID.

        Returns:
            List of related video dicts.
        """
        data = await self._get_raw_data(
            "/x/web-interface/archive/related",
            params={"bvid": bvid},
        )
        return _json_list(data)

    async def get_ranking(self, rid: int = 0) -> list[dict[str, Any]]:
        """Get ranking/trending videos.

        Args:
            rid: Region ID (0 for all).

        Returns:
            List of ranking item dicts.
        """
        data = await self._get_json(
            "/x/web-interface/ranking/v2",
            params={"rid": rid, "type": "all"},
        )
        return _json_list(data.get("list", []))

    async def get_video_comments(self, bvid: str, limit: int = 20) -> list[CommentInfo]:
        """Get up to ``limit`` top comments for a video, following cursor pages.

        B站's ``/x/v2/reply/main`` returns at most one page per request and
        silently caps ``ps``, so the only way to actually receive ``limit``
        comments is to walk ``cursor.next``. Paging stops on the API's
        ``is_end`` flag, on a missing/zero cursor (the old single-page shape),
        on an empty page, or after :data:`_COMMENT_MAX_PAGES` pages — a hot
        comment section must not turn one fish turn into N requests.
        """
        video = await self.get_video_info(bvid)
        comments: list[CommentInfo] = []
        next_page = 0
        seen_pages: set[int] = set()
        for _ in range(_COMMENT_MAX_PAGES):
            remaining = max(0, int(limit) - len(comments))
            if remaining == 0:
                break
            if next_page in seen_pages:
                break
            seen_pages.add(next_page)
            data = await self._get_json(
                "/x/v2/reply/main",
                params={
                    "oid": video.aid,
                    "type": 1,
                    "mode": 3,
                    "ps": min(_COMMENT_PAGE_SIZE, remaining),
                    "next": next_page,
                },
            )
            replies = _json_list(data.get("replies", []))
            if not replies:
                break
            comments.extend(_comment_from_reply(reply) for reply in replies)
            cursor = _json_object(data.get("cursor", {}))
            if bool(cursor.get("is_end", False)):
                break
            next_page = _int_value(cursor.get("next"))
            if next_page <= 0:
                break
        return comments[: max(0, int(limit))]

    async def get_video_relation_state(self, bvid: str) -> dict[str, Any]:
        """Get the logged-in user's like/coin/favorite/watch-later state."""
        aid = await self._resolve_aid(bvid)
        data = await self._get_json(
            "/x/web-interface/archive/relation",
            params={"aid": aid, "bvid": bvid},
        )
        return {
            "like": bool(data.get("like", False) or data.get("is_like", False)),
            "coin": int(data.get("coin", 0) or 0),
            "favorite": bool(data.get("favorite", False) or data.get("is_fav", False)),
            "watch_later": bool(
                data.get("watch_later", False) or data.get("is_watch_later", False)
            ),
        }

    async def like_video(self, bvid: str, *, like: bool) -> None:
        aid = await self._resolve_aid(bvid)
        await self._post_json(
            "/x/web-interface/archive/like",
            data={
                "aid": aid,
                "like": "1" if like else "2",
                "csrf": self._csrf_token(),
            },
        )

    async def coin_video(
        self,
        bvid: str,
        *,
        multiply: int = 1,
        select_like: bool = False,
    ) -> None:
        aid = await self._resolve_aid(bvid)
        await self._post_json(
            "/x/web-interface/coin/add",
            data={
                "aid": aid,
                "multiply": str(max(1, min(2, int(multiply)))),
                "select_like": "1" if select_like else "0",
                "csrf": self._csrf_token(),
            },
        )

    async def triple_video(self, bvid: str) -> None:
        aid = await self._resolve_aid(bvid)
        await self._post_json(
            "/x/web-interface/archive/like/triple",
            data={
                "aid": aid,
                "csrf": self._csrf_token(),
            },
        )

    async def favorite_video(
        self, bvid: str, *, media_id: int | None = None, favorite: bool
    ) -> None:
        if favorite:
            if media_id is None:
                folders = await self.get_favorite_folders()
                if not folders:
                    raise BilibiliAPIError("B站没有可用的收藏夹")
                media_id = folders[0].media_id
            await self.add_video_to_favorite(bvid, media_id)
        else:
            aid = await self._resolve_aid(bvid)
            if media_id is None:
                # The unfavorite endpoint needs the folder id of the folder
                # holding the video. Users almost always save to the default
                # folder, which is the first one returned by list-all.
                folders = await self.get_favorite_folders()
                if not folders:
                    raise BilibiliAPIError("B站没有可用的收藏夹")
                media_id = folders[0].media_id
            await self._post_json(
                "/x/v3/fav/resource/deal",
                data={
                    "rid": aid,
                    "type": 2,
                    "add_media_ids": "",
                    "del_media_ids": str(media_id),
                    "csrf": self._csrf_token(),
                },
            )

    async def watch_later_video(self, bvid: str, *, add: bool) -> None:
        if add:
            await self.add_video_to_watch_later(bvid)
        else:
            aid = await self._resolve_aid(bvid)
            await self._post_json(
                "/x/v2/history/toview/del",
                data={"aid": aid, "csrf": self._csrf_token()},
            )

    async def post_comment(
        self,
        bvid: str,
        *,
        message: str,
        root: int | None = None,
        parent: int | None = None,
    ) -> dict[str, Any]:
        """Publish a top-level comment, or a reply inside a thread.

        ``root`` is the thread's root reply rpid and ``parent`` the reply
        being answered (pass neither for a top-level comment). Uses the same
        authenticated form POST + csrf pattern as the other interaction
        endpoints (``/x/v2/reply/add``). Returns the API ``data`` object
        (contains ``rpid`` etc.).
        """
        text = str(message).strip()
        if not text:
            raise BilibiliAPIError("评论内容不能为空")
        if len(text) > 1000:
            raise BilibiliAPIError("评论内容过长（最多 1000 字）")
        aid = await self._resolve_aid(bvid)
        data: dict[str, Any] = {
            "oid": aid,
            "type": 1,
            "message": text,
            "csrf": self._csrf_token(),
        }
        if root is not None and int(root) > 0:
            data["root"] = str(int(root))
        if parent is not None and int(parent) > 0:
            data["parent"] = str(int(parent))
        return await self._post_json("/x/v2/reply/add", data=data)

    async def get_reply_notifications(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent ``回复我的 / @我`` notifications for this account.

        ``/x/msgfeed/reply`` is the B站 message-center feed. Each item carries
        ``item.at_details`` (the users @-ed in that comment), ``item.subject_id``
        (the commented object id — video comments use ``aid``) and ``user``
        (the commenter). The Blue Fish owner-notice integration check reads
        this feed to prove a mention really arrived; production code does not
        depend on it.

        Args:
            limit: Maximum number of newest items to return.

        Returns:
            Raw notification items, newest first.
        """

        data = await self._get_json(
            "/x/msgfeed/reply",
            params={"build": 0, "mobi_app": "web", "platform": "web"},
        )
        items = data.get("items")
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict)][: max(0, int(limit))]

    async def send_private_message(self, uid: int, text: str) -> dict[str, Any]:
        """Send one text private message from this account to ``uid``.

        The chat endpoint lives on ``api.vc.bilibili.com`` (not the main API
        host) and uses the same session cookie + csrf token as the comment
        API. Used by the Blue Fish Lab's "private message the owner" delivery
        channel.

        Args:
            uid: Receiver mid.
            text: Plain-text body (B站 caps a message at 1000 characters).

        Returns:
            The decoded ``data`` object.

        Raises:
            BilibiliAPIError: upstream rejected the message (rate limit, risk
                control, receiver restrictions, …).
            BilibiliAuthExpiredError: the cookie is no longer logged in.
        """

        target = int(uid)
        if target <= 0:
            raise ValueError("私信接收者 mid 不合法")
        body = str(text).strip()
        if not body:
            raise ValueError("私信内容不能为空")
        if len(body) > 1000:
            raise BilibiliAPIError("私信内容过长（最多 1000 字）")
        sender = _cookie_value(self._cookie, "DedeUserID")
        if not sender:
            raise BilibiliAuthExpiredError(
                "发送私信需要登录 Cookie（缺少 DedeUserID）",
                code=-101,
            )
        csrf = self._csrf_token()
        await self._respect_rate_limit()
        if self._csrf_token() != csrf or _cookie_value(self._cookie, "DedeUserID") != sender:
            raise BilibiliAuthExpiredError("Bilibili session changed before POST")
        try:
            resp = await self._client.post(
                f"{self._VC_BASE_URL}/web_im/v1/web_im/send_msg",
                data={
                    "msg[sender_uid]": sender,
                    "msg[receiver_id]": str(target),
                    "msg[receiver_type]": "1",
                    "msg[msg_type]": "1",
                    "msg[msg_status]": "0",
                    "msg[content]": json.dumps({"content": body}, ensure_ascii=False),
                    "msg[timestamp]": str(int(time.time())),
                    # B站 rejects a message without a device id with
                    # ``-400 请求错误``. Derive a stable one from the sender so
                    # every message from this account looks like one device.
                    "msg[dev_id]": "web_" + hashlib.md5(f"fish:{sender}".encode()).hexdigest()[:16],
                    "csrf": csrf,
                    "csrf_token": csrf,
                },
                headers={"referer": "https://www.bilibili.com"},
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise self._sanitized_http_error("POST", "web_im/send_msg", exc) from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise BilibiliAPIError("Bilibili API returned invalid JSON on web_im/send_msg") from exc
        if not isinstance(payload, dict):
            raise BilibiliAPIError("Bilibili API returned invalid data on web_im/send_msg")
        try:
            code = int(payload.get("code", 0))
        except (TypeError, ValueError) as exc:
            raise BilibiliAPIError("Bilibili API returned invalid code on web_im/send_msg") from exc
        if code == -101:
            raise BilibiliAuthExpiredError("Bilibili login required to send a message", code=code)
        if code != 0:
            raise BilibiliAPIError(
                str(payload.get("message") or "send private message failed"), code=code
            )
        data = payload.get("data")
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise BilibiliAPIError("Bilibili API returned invalid data on web_im/send_msg")
        return cast("dict[str, Any]", data)

    async def delete_comment(self, bvid: str, rpid: int) -> None:
        """Delete one of the current user's comments (``/x/v2/reply/del``)."""
        aid = await self._resolve_aid(bvid)
        await self._post_json(
            "/x/v2/reply/del",
            data={
                "oid": aid,
                "type": 1,
                "rpid": str(int(rpid)),
                "csrf": self._csrf_token(),
            },
        )

    async def get_danmaku_texts(self, cid: int, *, limit: int = 3000) -> list[str]:
        """Fetch raw danmaku strings for one video part.

        Uses the plain XML endpoint (``comment.bilibili.com/{cid}.xml``), which
        needs no credentials and no WBI signing — unlike the protobuf segment
        API. Goes through this client so it inherits the shared rate limit and
        the ``trust_env=False`` CN-direct policy (pitfall rule 1).

        This compatibility wrapper returns only the text list.  New callers
        that persist enrichment state should use
        :meth:`get_danmaku_texts_result` so an HTTP/parse failure is not
        confused with a successful empty comment stream.
        """
        result = await self.get_danmaku_texts_result(cid, limit=limit)
        return result.texts

    async def get_danmaku_texts_result(
        self,
        cid: int,
        *,
        limit: int = 3000,
    ) -> DanmakuFetchResult:
        """Fetch danmaku and preserve successful-empty vs transient failure."""
        part_id = int(cid or 0)
        if part_id <= 0:
            return DanmakuFetchResult("no_data", reason="invalid_cid")

        try:
            await self._respect_rate_limit()
            response = await self._client.get(f"https://comment.bilibili.com/{part_id}.xml")
            if response.status_code >= 400:
                reason = f"http_{response.status_code}"
                logger.warning("danmaku fetch failed for cid=%s: %s", part_id, reason)
                return DanmakuFetchResult("transient_failure", reason=reason)
            # httpx transparently inflates the deflate-encoded body.
            root = ElementTree.fromstring(response.text)
            root_name = str(root.tag).rsplit("}", 1)[-1].lower()
            if root_name != "i":
                # A 200 HTML challenge page is valid XML, but it is not a
                # successful empty danmaku stream. Treating it as empty would
                # permanently stamp this video as no-data.
                reason = f"unexpected_root_{root_name or 'empty'}"
                logger.warning("danmaku response invalid for cid=%s: %s", part_id, reason)
                return DanmakuFetchResult("transient_failure", reason=reason)
        except Exception as exc:
            reason = f"{type(exc).__name__}"
            logger.warning("danmaku fetch/parse failed for cid=%s: %s", part_id, reason)
            return DanmakuFetchResult("transient_failure", reason=reason)

        texts: list[str] = []
        for node in root.iter("d"):
            text = (node.text or "").strip()
            if text:
                texts.append(text)
            if len(texts) >= max(1, int(limit)):
                break
        return DanmakuFetchResult("success", texts=texts)

    async def close(self) -> None:
        """Close the HTTP client."""
        await self._client.aclose()
