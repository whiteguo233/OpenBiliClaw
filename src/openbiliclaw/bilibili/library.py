"""Bounded, account-scoped, read-only Bilibili library snapshots."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

PAGE_SIZE = 20
MAX_PAGES = 5
VERIFY_PAGES = 15
MAX_FOLDERS = 5
WATCH_LATER_KEY = "watch_later"
_BVID = re.compile(r"BV[0-9A-Za-z]{10}\Z")


class MirrorItem(BaseModel):
    bvid: str = Field(pattern=r"^BV[0-9A-Za-z]{10}$")
    title: str = Field(max_length=240)


class MirrorSource(BaseModel):
    key: str = Field(pattern=r"^(?:favorite:[1-9][0-9]{0,18}|watch_later)$")
    label: str = Field(max_length=120)
    status: Literal["complete", "partial", "error"]
    retained: bool = False
    windowed: bool = False
    expected_rows: int | None = Field(default=None, ge=0)
    captured_at: datetime | None
    items: list[MirrorItem] = Field(max_length=PAGE_SIZE * VERIFY_PAGES)


class MirrorSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_mid: int = Field(gt=0, le=2**63 - 1)
    sources: list[MirrorSource] = Field(max_length=MAX_FOLDERS + 1)


def text_label(value: object, *, limit: int, fallback: str) -> str:
    """Bound remote labels and remove invisible control characters."""
    if not isinstance(value, str):
        return fallback
    clean = "".join(c for c in value[: limit * 2] if c.isprintable()).strip()[:limit]
    return clean or fallback


class SnapshotStore:
    """Retain only the last explicitly mirrored account in a private local file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, owner_mid: int) -> list[MirrorSource]:
        try:
            with self.path.open("rb") as file:
                snapshot = MirrorSnapshot.model_validate_json(file.read(1_000_000))
        except (OSError, ValidationError):
            return []
        return snapshot.sources if snapshot.owner_mid == owner_mid else []

    def save(self, owner_mid: int, sources: list[MirrorSource]) -> None:
        snapshot = MirrorSnapshot(owner_mid=owner_mid, sources=sources)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".bili-library-")
        temporary = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(snapshot.model_dump(mode="json"), file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)


def _items(raw: list[object]) -> tuple[list[MirrorItem], bool]:
    """Accept video identities only; known split/non-video rows are not bad pages."""
    collected: list[MirrorItem] = []
    malformed = False
    for row in raw:
        if not isinstance(row, dict):
            malformed = True
            continue
        if type(row.get("aid")) is int and row["aid"] in (-1, 0):
            continue  # watch-later section markers
        value = row.get("bvid")
        if not isinstance(value, str) or not _BVID.fullmatch(value):
            malformed = True
            continue
        collected.append(
            MirrorItem(bvid=value, title=text_label(row.get("title"), limit=240, fallback=value))
        )
    return collected, malformed


async def read_source(
    key: str,
    label: str,
    fetch_page: Callable[[int], Awaitable[dict[str, Any]]],
    *,
    folder_count: int | None = None,
    max_pages: int = MAX_PAGES,
) -> MirrorSource:
    """Read only bounded pages; inconsistent coverage is never a complete snapshot."""
    if not MAX_PAGES <= max_pages <= VERIFY_PAGES:
        raise ValueError("invalid Bilibili read budget")
    observed: dict[str, MirrorItem] = {}
    non_video_keys: set[tuple[int, int]] = set()
    complete = False
    suspect = False
    expected_count = folder_count
    naturally_paged = False
    real_rows = 0
    list_field = "list" if key == WATCH_LATER_KEY else "medias"
    for page in range(1, max_pages + 1):
        data = await fetch_page(page)
        rows = data.get(list_field)
        if list_field not in data or (rows is not None and not isinstance(rows, list)):
            break
        if rows is None:
            rows = []  # upstream serializes an empty favorite list as null
        if len(rows) > PAGE_SIZE + (2 if key == WATCH_LATER_KEY else 0):
            break
        if key != WATCH_LATER_KEY:
            video_rows = []
            for row in rows:
                if (
                    not isinstance(row, dict)
                    or type(row.get("type")) is not int
                    or row["type"] == 2
                ):
                    video_rows.append(row)
                    continue
                item_id = row.get("id")
                if type(item_id) is not int or item_id <= 0:
                    suspect = True
                    continue
                identity = (row["type"], item_id)
                if identity in non_video_keys:
                    suspect = True
                non_video_keys.add(identity)
        else:
            video_rows = rows
        items, malformed = _items(video_rows)
        suspect = suspect or malformed
        for item in items:
            if item.bvid in observed:  # a shift during pagination may have also skipped a row
                suspect = True
            observed[item.bvid] = item

        if key == WATCH_LATER_KEY:
            count = data.get("count")
            if type(count) is not int or count < 0:
                break
            if expected_count is not None and count != expected_count:
                suspect = True
            expected_count = count
            real_rows += sum(
                not isinstance(row, dict)
                or type(row.get("aid")) is not int
                or row["aid"] not in (-1, 0)
                for row in rows
            )
            if real_rows >= count and page * PAGE_SIZE >= count:
                complete = real_rows == count
                break
            if not rows or page * PAGE_SIZE >= count:
                break
            naturally_paged = page == max_pages
        else:
            real_rows += len(rows)
            has_more = data.get("has_more")
            if has_more is False:
                complete = folder_count is not None and real_rows == folder_count
                break
            if has_more is not True or not rows:
                break
            naturally_paged = page == max_pages

    return MirrorSource(
        key=key,
        label=label,
        status="complete" if complete and not suspect else "partial",
        windowed=(
            not suspect
            and naturally_paged
            and expected_count is not None
            and real_rows == max_pages * PAGE_SIZE < expected_count
        ),
        expected_rows=expected_count
        if expected_count is not None and expected_count >= 0
        else None,
        captured_at=datetime.now(UTC),
        items=list(observed.values())[: PAGE_SIZE * max_pages],
    )


def retain_previous(current: MirrorSource, previous: MirrorSource | None) -> MirrorSource:
    """On partial/failure retain the last observation instead of inferring deletion."""
    if current.status == "complete" or current.windowed or previous is None:
        return current
    return current.model_copy(
        update={"items": previous.items, "captured_at": previous.captured_at, "retained": True}
    )
