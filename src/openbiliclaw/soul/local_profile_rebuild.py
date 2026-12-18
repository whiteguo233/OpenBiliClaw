"""Conservative local profile rebuild publication, separate from platform sync."""

from __future__ import annotations

import json
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any


def preserve_existing_preference(
    existing: dict[str, Any], analyzed: dict[str, Any]
) -> dict[str, Any]:
    """Add discovered interest records without reweighting records of unknown provenance."""
    if not existing:
        return analyzed
    result = deepcopy(existing)
    known_interests: set[tuple[str, str]] = set()

    def key(item: dict[str, Any]) -> tuple[str, str]:
        return (str(item.get("name", "")).casefold(), str(item.get("category", "")).casefold())

    fields = ("interests", "archived_interests")
    for field in fields:
        records = existing.get(field, [])
        if not isinstance(records, list):
            raise ValueError(f"现有偏好中的 {field} 不是列表，未写入画像。")
        known_interests.update(key(item) for item in records if isinstance(item, dict))
    for field in fields:
        for item in analyzed.get(field, []):
            if isinstance(item, dict) and key(item) not in known_interests:
                result.setdefault(field, []).append(item)
                known_interests.add(key(item))
    return result


_PROFILE_FILENAMES = ("preference.json", "soul.json", "soul_profile.json", "soul_profile.md")


def capture_profile_files(data_dir: Path) -> dict[str, bytes | None]:
    """Capture the exact on-disk profile and mirrors before model execution."""
    captured: dict[str, bytes | None] = {}
    for name in _PROFILE_FILENAMES:
        try:
            captured[name] = (data_dir / "memory" / name).read_bytes()
        except FileNotFoundError:
            captured[name] = None
    return captured


def _replace_file(path: Path, payload: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def profile_json_bytes(data: dict[str, Any]) -> bytes:
    """Serialize derived profile JSON before any active file is replaced."""
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def publish_profile_rebuild(
    data_dir: Path,
    before: dict[str, bytes | None],
    payloads: dict[str, bytes],
) -> Path:
    """Publish validated outputs under the offline runtime guard, restoring on failure.

    The four files cannot be atomically replaced as a set. Keep a private
    backup for manual recovery after a process kill, and restore in reverse
    order after a write exception or KeyboardInterrupt.
    """
    if not payloads.keys() <= before.keys() or before.keys() != set(_PROFILE_FILENAMES):
        raise ValueError("重算只能写入偏好、画像与画像镜像。")
    if capture_profile_files(data_dir) != before:
        raise RuntimeError("预检后画像文件有变化，本次未写入。请重新预检。")
    memory_dir = data_dir / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    backup_root = memory_dir / "profile_rebuild_backups"
    backup_root.mkdir(mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=backup_root, prefix="before-"))
    for name, content in before.items():
        if content is not None:
            _replace_file(backup / name, content)
    _replace_file(
        backup / "manifest.json",
        profile_json_bytes(
            {"absent_before": [name for name, value in before.items() if value is None]}
        ),
    )
    touched: list[str] = []
    try:
        for name, payload in payloads.items():
            # A KeyboardInterrupt can occur just after os.replace returns.
            touched.append(name)
            _replace_file(memory_dir / name, payload)
    except BaseException:
        failures: list[str] = []
        for name in reversed(touched):
            try:
                content = before[name]
                if content is None:
                    (memory_dir / name).unlink(missing_ok=True)
                else:
                    _replace_file(memory_dir / name, content)
            except OSError:
                failures.append(name)
        if failures:
            raise RuntimeError(
                f"重算写入失败，部分文件未能自动恢复：{', '.join(failures)}。备份：{backup}"
            ) from None
        raise
    return backup
