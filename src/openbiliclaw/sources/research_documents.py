"""Short-lived source documents shared only by tools of one research turn."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .platforms import infer_source_platform_from_url

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


@dataclass(frozen=True)
class Document:
    """Original material with enough context to distinguish partial observations."""

    title: str
    text: str
    material: str
    provenance: str = ""
    gap: str = ""
    language: str = ""
    expand: Callable[[], Awaitable[str]] | None = field(default=None, repr=False, compare=False)


documents: ContextVar[dict[str, Document] | None] = ContextVar("research_documents", default=None)


def remember(url: str, document: Document) -> None:
    """Keep paged reads consistent without retaining large blobs across turns."""
    cache = documents.get()
    if cache is None or not document.text.strip() or len(document.text) > 500_000:
        return
    if (
        len(cache) < 60
        and sum(len(d.text) for d in cache.values()) + len(document.text) <= 2_000_000
    ):
        cache.setdefault(url, document)


def remember_post(
    platform: str,
    url: str,
    title: str,
    text: str,
    *,
    complete: bool,
    expand: Callable[[], Awaitable[str]] | None = None,
) -> None:
    """Preserve native fields separately from shortened, untrusted search snippets."""
    if documents.get() is None or not text or not text.strip():
        return
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.port not in (None, 443)
            or infer_source_platform_from_url(url) != platform
        ):
            return
    except ValueError:
        return
    body = text.strip()
    complete = complete and not body.endswith(("…", "...", "展开全文", "展开全文c"))
    remember(
        url,
        Document(
            title,
            body,
            "body" if complete else "excerpt",
            "平台原帖字段" if complete else "平台返回片段",
            "" if complete else "未确认全文，不能作为完整原文",
            expand=expand if not complete else None,
        ),
    )


async def open_document(url: str) -> Document | None:
    """Expand a folded native post once, rejecting empty, shorter or unrelated text."""
    cache = documents.get()
    if cache is None or url not in cache:
        return None
    document = cache[url]
    if document.expand is None:
        return document
    resolved = replace(document, expand=None)
    try:
        async with asyncio.timeout(10):
            text = await document.expand()
        prefix = "".join(document.text.split())[:32]
        if (
            prefix
            and "".join(text.split()).startswith(prefix)
            and len(document.text) < len(text) < 8000
            and "展开全文" not in text
        ):
            resolved = Document(document.title, text, "body", "平台展开的原帖正文")
    except (OSError, RuntimeError, ValueError):
        pass
    cache[url] = resolved
    return resolved


def timed_line(seconds: object, text: str) -> str:
    """Prefix a cue with its position when the provider supplied one."""
    if isinstance(seconds, (float, int)) and 0 <= seconds < 10**7:
        minutes, second = divmod(int(seconds), 60)
        return f"[{minutes:02}:{second:02}] {text}"
    return text
