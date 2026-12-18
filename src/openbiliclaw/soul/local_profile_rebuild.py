"""Conservative local profile rebuild publication, separate from platform sync."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from copy import deepcopy
from pathlib import Path
from typing import Any

from .profile_rules import RULES_FILENAME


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


_PROFILE_FILENAMES = (
    "preference.json",
    "soul.json",
    "soul_profile.json",
    "soul_profile.md",
    RULES_FILENAME,
)
_BACKUP_DIR = "profile_rebuild_backups"
_JOURNAL_FILE = ".profile-rebuild-pending.json"
_RUN_NAME = re.compile(r"before-[a-zA-Z0-9_]+")


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(content: bytes | None) -> str | None:
    return None if content is None else hashlib.sha256(content).hexdigest()


def has_pending_profile_rebuild(data_dir: Path) -> bool:
    """Return whether a prior process did not finish committing its derived profile."""
    return (data_dir / "memory" / _JOURNAL_FILE).exists()


def capture_profile_files(data_dir: Path) -> dict[str, bytes | None]:
    """Capture the exact on-disk profile and mirrors before model execution."""
    return {name: _read_bytes(data_dir / "memory" / name) for name in _PROFILE_FILENAMES}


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


def recover_pending_profile_rebuild(data_dir: Path) -> bool:
    """Roll back a prior interrupted multi-file publication under the runtime guard.

    Validate the complete journal and every file before changing anything. A
    file edited outside the rebuild is a third state: fail closed rather than
    overwrite it. A second interruption is safe because both the old and new
    hashes are accepted in an unfinished journal.
    """
    memory_dir = data_dir / "memory"
    journal = memory_dir / _JOURNAL_FILE
    raw = _read_bytes(journal)
    if raw is None:
        return False
    state = json.loads(raw)
    if not isinstance(state, dict) or state.get("format") != 1:
        raise ValueError("画像重算恢复记录无效，未写入文件。")
    backup_name = state.get("backup")
    files = state.get("files")
    if (
        not isinstance(backup_name, str)
        or _RUN_NAME.fullmatch(backup_name) is None
        or not isinstance(files, dict)
        or not files
        or not files.keys() <= set(_PROFILE_FILENAMES)
    ):
        raise ValueError("画像重算恢复记录无效，未写入文件。")
    backup = memory_dir / _BACKUP_DIR / backup_name
    if not backup.is_dir() or not backup.resolve().is_relative_to(memory_dir.resolve()):
        raise ValueError("找不到安全的画像重算备份，未写入文件。")
    to_restore: dict[str, bytes | None] = {}
    for name, hashes in files.items():
        if not isinstance(hashes, dict) or set(hashes) != {"old", "new"}:
            raise ValueError("画像重算恢复记录无效，未写入文件。")
        if (
            not isinstance(hashes["new"], str)
            or re.fullmatch(r"[a-f0-9]{64}", hashes["new"]) is None
        ):
            raise ValueError("画像重算恢复记录无效，未写入文件。")
        original = _read_bytes(backup / name)
        if _digest(original) != hashes["old"]:
            raise RuntimeError(f"画像重算备份校验失败：{name}；未写入文件。")
        current = _digest(_read_bytes(memory_dir / name))
        if current == hashes["old"]:
            continue
        if current != hashes["new"]:
            raise RuntimeError(f"画像文件有外部修改：{name}。未覆盖，请核对备份 {backup}。")
        to_restore[name] = original
    for name, original in reversed(tuple(to_restore.items())):
        if original is None:
            (memory_dir / name).unlink()
        else:
            _replace_file(memory_dir / name, original)
    journal.unlink()
    return True


def publish_profile_rebuild(
    data_dir: Path,
    before: dict[str, bytes | None],
    payloads: dict[str, bytes],
) -> Path:
    """Publish validated outputs under the offline runtime guard, restoring on failure."""
    if (
        not payloads
        or not payloads.keys() <= before.keys()
        or before.keys() != set(_PROFILE_FILENAMES)
    ):
        raise ValueError("重算只能写入偏好、画像、画像镜像与规则元数据。")
    if has_pending_profile_rebuild(data_dir):
        raise RuntimeError("存在未完成的画像恢复记录，请先恢复。")
    if capture_profile_files(data_dir) != before:
        raise RuntimeError("预检后画像文件有变化，本次未写入。请重新预检。")
    memory_dir = data_dir / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    backup_root = memory_dir / _BACKUP_DIR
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
    journal = memory_dir / _JOURNAL_FILE
    try:
        _replace_file(
            journal,
            profile_json_bytes(
                {
                    "format": 1,
                    "backup": backup.name,
                    "files": {
                        name: {"old": _digest(before[name]), "new": _digest(value)}
                        for name, value in payloads.items()
                    },
                }
            ),
        )
        for name, payload in payloads.items():
            _replace_file(memory_dir / name, payload)
        # This one unlink is the commit point. If the process was terminated
        # beforehand, the next guarded startup restores all old values.
        journal.unlink()
    except BaseException:
        try:
            recover_pending_profile_rebuild(data_dir)
        except Exception as recovery_error:
            raise RuntimeError(
                f"重算写入失败，无法自动恢复。备份：{backup}。{recovery_error}"
            ) from recovery_error
        raise
    return backup


def write_guided_analysis_rules(data_dir: Path, *, events: int) -> None:
    """Stamp the already-committed guided profile; do not modify its raw evidence."""
    from .profile_rules import load_analysis_rules, updated_analysis_rules

    state = updated_analysis_rules(load_analysis_rules(data_dir), mode="guided", events=events)
    path = data_dir / "memory" / RULES_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    _replace_file(path, profile_json_bytes(state))


def dismiss_profile_rules_notice(data_dir: Path) -> None:
    """Dismiss only this rule version under the data-directory runtime guard."""
    from .profile_rules import CURRENT_ANALYSIS_RULES_VERSION, load_analysis_rules

    if has_pending_profile_rebuild(data_dir):
        raise RuntimeError("存在未完成的画像恢复记录，请先启动后端恢复。")
    path = data_dir / "memory" / RULES_FILENAME
    if not (path.parent / "soul.json").is_file():
        raise ValueError("还没有存量画像，不需要跳过升级提示。")
    state = load_analysis_rules(data_dir)
    if state.get("analysis_rules_version", 0) > CURRENT_ANALYSIS_RULES_VERSION:
        raise ValueError("当前应用版本比画像规则旧，请升级应用。")
    state["dismissed_upgrade_version"] = CURRENT_ANALYSIS_RULES_VERSION
    _replace_file(path, profile_json_bytes(state))
