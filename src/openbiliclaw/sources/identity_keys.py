"""Shared identity keys for content and creators.

Discovery and curation share platform-local author keys when comparing creators.

Maps an event URL to a stable identity key so the same content is
recognized across sources (extension vs account_sync vs server-built
events). Two independent consumers rely on this:

1. ``runtime.account_sync`` cross-source dedup (originally home of these
   helpers, PR #85) — collapses ``/i/status/<id>`` and
   ``/<handle>/status/<id>`` onto one tweet key, etc.
2. Retraction discounting (event-capture-completion Phase 0) — a
   retraction event's URL is normalized to the same key as the positive
   event it undoes, so the discount hits the right rows.

Keys are globally unique per content id (tweet_id / bvid / mid / xhs
note_id), so there is no "same URL, different content" collision to
window against.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from openbiliclaw.sources.platforms import (
    CANONICAL_SOURCE_FAMILIES,
    PLATFORM_BANGUMI,
    PLATFORM_BILIBILI,
    PLATFORM_WEB,
    normalize_source_platform,
)

_ANONYMOUS_AUTHORS = frozenset(
    {
        "anonymous",
        "unknown",
        "none",
        "null",
        "n/a",
        "deleted",
        "removed",
        "[deleted]",
        "[removed]",
        "匿名",
        "匿名用户",
        "未知",
        "未知作者",
        "佚名",
        "已注销",
    }
)


def author_key(
    platform: object, up_mid: object, author_name: object, up_name: object
) -> tuple[str, int | str] | None:
    """Use a numeric creator ID when present, otherwise a platform-local display name."""
    if isinstance(up_mid, int) and not isinstance(up_mid, bool) and up_mid > 0:
        return normalize_source_platform(platform, default=PLATFORM_BILIBILI), up_mid
    family = normalize_source_platform(platform)
    # Web bylines span unrelated sites. Catalogue credits may name a
    # publisher or a whole production team instead of an account.
    if family not in CANONICAL_SOURCE_FAMILIES or family in {PLATFORM_WEB, PLATFORM_BANGUMI}:
        return None
    name = str(author_name or "").strip() or str(up_name or "").strip()
    normalized = " ".join(name.casefold().split())
    if (
        not normalized
        or normalized.removeprefix("u/").removeprefix("@") in _ANONYMOUS_AUTHORS
        or normalize_source_platform(normalized) == family
        or not any(char.isalpha() for char in normalized)
    ):
        return None
    return family, normalized


# xhs note ids are 24 hex chars. All three canonical note URL shapes carry
# the id as the trailing path segment before any query string.
_XHS_NOTE_RE = re.compile(
    r"xiaohongshu\.com/(?:explore|discovery/item|search_result)/([0-9a-fA-F]{24})"
)

# Instagram shortcodes are case-sensitive; never lowercase the capture.
_INSTAGRAM_MEDIA_RE = re.compile(
    r"^(?i:https)://(?i:(?:www\.)?instagram\.com)/(?:p|reel|tv)/([A-Za-z0-9_-]+)"
)


def bvid_from_url(url: str) -> str:
    """Extract the ``BV...`` id from a ``bilibili.com/video/<bvid>`` URL."""
    marker = "bilibili.com/video/"
    if marker not in url:
        return ""
    tail = url.split(marker, 1)[1]
    return tail.split("/", 1)[0].split("?", 1)[0].strip()


def mid_from_url(url: str) -> str:
    """Extract the UP mid from a ``space.bilibili.com/<mid>`` URL."""
    marker = "space.bilibili.com/"
    if marker not in url:
        return ""
    tail = url.split(marker, 1)[1]
    return tail.split("/", 1)[0].split("?", 1)[0].strip()


_X_HOSTS = frozenset({"x.com", "twitter.com"})
_V2EX_TOPIC_RE = re.compile(r"^/t/(\d+)(?:/|$)")
_V2EX_NODE_RE = re.compile(r"^/go/([A-Za-z0-9_.-]+)(?:/|$)")


def _parsed_host_and_path(url: str) -> tuple[str, str]:
    raw = str(url or "").strip()
    if not raw:
        return "", ""
    try:
        parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    except ValueError:
        return "", ""
    host = (parsed.hostname or "").lower().rstrip(".")
    return host, parsed.path or ""


def _host_matches(host: str, base_hosts: frozenset[str]) -> bool:
    return any(host == base or host.endswith(f".{base}") for base in base_hosts)


def tweet_id_from_url(url: str) -> str:
    """Extract the tweet id from an X/Twitter ``/status/<id>`` URL segment.

    Handles both ``x.com/i/status/<id>`` (extension GraphQL tap) and
    ``x.com/<handle>/status/<id>`` (server-side events), while rejecting
    non-X domains such as ``weibo.com/status/<id>``.
    """
    host, path = _parsed_host_and_path(url)
    if not host or not _host_matches(host, _X_HOSTS):
        return ""
    marker = "/status/"
    if marker not in path:
        return ""
    tail = path.split(marker, 1)[1]
    return tail.split("/", 1)[0].split("?", 1)[0].strip()


def v2ex_topic_id_from_url(url: str) -> str:
    """Extract the numeric topic id from a ``v2ex.com/t/<id>`` URL."""
    host, path = _parsed_host_and_path(url)
    if not host or not (host == "v2ex.com" or host.endswith(".v2ex.com")):
        return ""
    match = _V2EX_TOPIC_RE.match(path)
    return match.group(1) if match else ""


def v2ex_node_from_url(url: str) -> str:
    """Extract the lowercased node name from a ``v2ex.com/go/<node>`` URL."""
    host, path = _parsed_host_and_path(url)
    if not host or not (host == "v2ex.com" or host.endswith(".v2ex.com")):
        return ""
    match = _V2EX_NODE_RE.match(path)
    return match.group(1).lower() if match else ""


def note_id_from_url(url: str) -> str:
    """Extract the 24-hex xhs note id from an ``explore`` / ``discovery/item``
    / ``search_result`` URL. Returns lowercase, or ``""`` when absent."""
    match = _XHS_NOTE_RE.search(url)
    return match.group(1).lower() if match else ""


def instagram_shortcode_from_url(url: str) -> str:
    """Extract a case-sensitive Instagram media shortcode from a canonical URL."""
    match = _INSTAGRAM_MEDIA_RE.search(url)
    return match.group(1) if match else ""


def dedup_key(url: str) -> str:
    """Map an event URL to a normalized cross-source identity key.

    X keys on the tweet id (URL handle differs across sources), bilibili
    videos on the bvid, follows on the UP mid, xhs notes on the note id.
    Empty when no key applies.
    """
    tweet_id = tweet_id_from_url(url)
    if tweet_id:
        return f"x:{tweet_id}"
    bvid = bvid_from_url(url)
    if bvid:
        return f"bv:{bvid}"
    mid = mid_from_url(url)
    if mid:
        return f"mid:{mid}"
    note_id = note_id_from_url(url)
    if note_id:
        return f"xhs:{note_id}"
    instagram_shortcode = instagram_shortcode_from_url(url)
    if instagram_shortcode:
        return f"instagram:{instagram_shortcode}"
    v2ex_topic_id = v2ex_topic_id_from_url(url)
    if v2ex_topic_id:
        return f"v2ex:topic:{v2ex_topic_id}"
    v2ex_node = v2ex_node_from_url(url)
    if v2ex_node:
        return f"v2ex:node:{v2ex_node}"
    return ""
