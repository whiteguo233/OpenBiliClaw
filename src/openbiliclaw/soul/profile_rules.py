"""Durable analysis rule identity, separate from the OnionProfile schema version."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

# Bump only when an analysis rule materially changes profile semantics, not
# for storage/schema changes, routine prompt wording edits or new connectors.
CURRENT_ANALYSIS_RULES_VERSION = 2
ANALYSIS_RULES_REASON = (
    "分析会区分点踩、撤销和正向互动，过滤无内容的界面操作。仅有旧记录支持的新增兴趣仍进归档。"
)
RULES_FILENAME = "profile_analysis_rules.json"


def load_analysis_rules(data_dir: Path) -> dict[str, Any]:
    """Read profile-only build metadata; missing means old or not yet verified."""
    path = data_dir / "memory" / RULES_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("画像规则元数据必须是 JSON 对象。")
    version = raw.get("analysis_rules_version")
    if "analysis_rules_version" in raw and (type(version) is not int or version < 1):
        raise ValueError("画像规则版本号无效。")
    return raw


def updated_analysis_rules(
    existing: dict[str, Any], *, mode: str, events: int, source: str = ""
) -> dict[str, Any]:
    """Build a receipt without mistaking selected-source replay for global recalculation."""
    version = existing.get("analysis_rules_version", 0)
    if version > CURRENT_ANALYSIS_RULES_VERSION:
        raise ValueError("当前应用版本比画像规则旧，不允许降级改写。")
    build = {
        "version": CURRENT_ANALYSIS_RULES_VERSION,
        "mode": mode,
        "events": events,
        "source": source,
    }
    if source:
        return {**existing, "last_scoped_rebuild": build}
    return {
        **existing,
        "analysis_rules_version": CURRENT_ANALYSIS_RULES_VERSION,
        "last_full_build": build,
    }


def analysis_rules_notice(data_dir: Path, *, include_current: bool) -> str:
    """Render a read-only upgrade notice: keeping the current portrait is always valid."""
    existing = load_analysis_rules(data_dir)
    version = existing.get("analysis_rules_version")
    current = CURRENT_ANALYSIS_RULES_VERSION
    if version == current:
        return f"画像分析规则：v{current}（当前）" if include_current else ""
    if version is not None and version > current:
        return f"画像分析规则：v{version}，高于本应用 v{current}；请升级应用，不要降级重算。"
    if existing.get("dismissed_upgrade_version") == current and not include_current:
        return ""
    previous = f"v{version}" if version is not None else "旧画像未记录版本"
    return (
        f"画像分析规则：{previous}，当前 v{current}。{ANALYSIS_RULES_REASON}"
        "可以继续用旧画像，或先运行 openbiliclaw rebuild-profile 预检。"
        "不想再提醒可运行 openbiliclaw rebuild-profile --skip-upgrade。"
    )
