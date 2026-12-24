"""Persisted Douyin cookie helpers for direct-cookie discovery."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openbiliclaw.sources.secret_store import SecretJsonStore

if TYPE_CHECKING:
    from pathlib import Path


@dataclass(frozen=True)
class DouyinCookieRecord:
    """Stored Douyin Cookie header plus lightweight provenance."""

    cookie: str
    source: str = "unknown"


class DouyinCookieManager:
    """Store the user's Douyin Cookie header outside config.toml."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._cookie_path = data_dir / "douyin_cookie.json"
        self._store = SecretJsonStore(self._cookie_path)

    @property
    def cookie_path(self) -> Path:
        return self._cookie_path

    def set_cookie(self, cookie: str, *, source: str = "unknown") -> None:
        normalized = cookie.strip()
        self._store.save(
            {
                "cookie": normalized,
                "source": source.strip() or "unknown",
            }
        )

    def load_cookie(self) -> str:
        payload = self._store.load()
        if payload is None:
            return ""
        return str(payload.get("cookie", "") or "").strip()

    def load_record(self) -> DouyinCookieRecord | None:
        payload = self._store.load()
        if payload is None:
            return None
        cookie = str(payload.get("cookie", "") or "").strip()
        if not cookie:
            return None
        return DouyinCookieRecord(
            cookie=cookie,
            source=str(payload.get("source", "") or "unknown").strip() or "unknown",
        )

    def clear_cookie(self) -> None:
        self._store.clear()


def resolve_douyin_cookie(
    *,
    data_dir: Path,
    cookie_env: str = "OPENBILICLAW_DOUYIN_COOKIE",
) -> str:
    """Resolve Douyin Cookie for direct discovery.

    The environment variable remains the explicit override for debugging,
    while the browser extension can keep ``data/douyin_cookie.json`` fresh
    for normal use.
    """
    env_cookie = os.environ.get(cookie_env, "").strip()
    if env_cookie:
        return env_cookie
    return DouyinCookieManager(data_dir).load_cookie()
