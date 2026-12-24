"""Atomic 0o600 JSON storage for sensitive platform cookies and credentials."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)


class SecretJsonStore:
    """Persist sensitive JSON objects atomically with owner-only permissions.

    Writes create a temporary file in the same directory with mode ``0o600``
    before atomically replacing the target path via :func:`os.replace`, closing
    both the ``0o644`` TOCTOU window and concurrent truncation races. Reads
    degrade cleanly on missing or corrupted files instead of crashing callers.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """Underlying JSON file path."""
        return self._path

    def load(self) -> dict[str, Any] | None:
        """Load the stored JSON object, returning ``None`` if absent or invalid."""
        if not self._path.exists():
            return None
        try:
            raw = self._path.read_text(encoding="utf-8")
            payload = json.loads(raw)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            logger.warning("Failed to read secret JSON store %s: %s", self._path, exc)
            return None
        if not isinstance(payload, dict):
            logger.warning(
                "Secret JSON store %s did not contain a JSON object (got %s)",
                self._path,
                type(payload).__name__,
            )
            return None
        return payload

    def save(self, payload: Mapping[str, Any], *, indent: int | None = None) -> None:
        """Atomically persist *payload* with ``0o600`` permissions."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(dict(payload), ensure_ascii=False, indent=indent).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.",
            suffix=".tmp",
            dir=str(self._path.parent),
        )
        tmp_path = Path(tmp_name)
        try:
            if hasattr(os, "fchmod"):
                with suppress(OSError):
                    os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                with suppress(OSError):
                    os.fsync(handle.fileno())
            with suppress(OSError):
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self._path)
            with suppress(OSError):
                os.chmod(self._path, 0o600)
        except BaseException:
            with suppress(OSError):
                tmp_path.unlink()
            raise

    def clear(self) -> None:
        """Delete the backing file if it exists."""
        with suppress(FileNotFoundError):
            self._path.unlink()
