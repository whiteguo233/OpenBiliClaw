"""Credential-free, durable status shared by API and background SDK workers.

Only stable error codes are persisted, never upstream bodies, prompts or keys.
Each capability has one atomic file; a successful embedding request cannot
erase a chat permission failure. Changing the runtime binary invalidates old
evidence, while changing only the chosen chat model does not.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import tempfile
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    from openbiliclaw.config import Config

UPDATE_URL = "https://github.com/whiteguo233/OpenBiliClaw/releases/latest"
_directory: Path | None = None

FREE_EMBEDDING_UNAVAILABLE = "免费向量服务探测失败，请在模型设置中重新测试连接。"

GUIDANCE = {
    "AUTH_FAILED": (
        "免费方案凭据不可用",
        "内置免费凭据已被服务商拒绝，可能已过期、撤销或权限发生变化。"
        "请更新到最新的 OpenBiliClaw 安装包/版本后重试；也可在模型设置选择其他实例，"
        "改用自己的 API Key。更换两个免费模型不能更新凭据。",
    ),
    "POLICY_INVALID": (
        "免费组件需要更新",
        "当前免费组件的授权策略已过期或无效。请更新到最新的 OpenBiliClaw 安装包/版本；"
        "也可选择其他实例，改用自己的 API Key。",
    ),
    "QUOTA_EXCEEDED": (
        "免费方案额度暂不可用",
        "免费方案的可用额度已用完，请等待额度恢复，或在模型设置改用自己的 API Key。"
        "这不是凭据过期，更新版本不保证恢复额度。",
    ),
    "BALANCE_LOW": (
        "免费服务共享账户暂不可用",
        "免费模型共用项目账户。请联系项目维护者检查共享账户状态和余额，恢复后再测试连接。",
    ),
}


# IPC v2 has no separate source field. Only these exact runtime messages
# identify a cause. Never forward provider text or infer an HTTP status.
BALANCE_MESSAGES = {
    "upstream account balance is insufficient": (
        "硅基流动上游拒绝了免费模型请求。请联系项目维护者检查共享账户的余额和可用状态。"
    ),
    "account balance below the stop floor": (
        "免费组件因共享账户状态异常或余额低于保护下限暂停请求。请联系项目维护者。"
    ),
    "conservation mode: only core tasks are enabled": (
        "免费组件已启用余额保护，当前仅允许核心任务。请等待共享账户恢复。"
    ),
}


def configure_status_directory(data_path: Path | None) -> None:
    """Bind the active installation; None keeps standalone/tests memory-free."""
    global _directory
    _directory = data_path / "runtime" / "sponsored-status" if data_path is not None else None


def runtime_identity(command: Sequence[str]) -> str:
    """Non-secret identity for the executable and its invocation."""
    parts = list(command)
    if parts:
        try:
            stat = Path(parts[0]).stat()
            parts.extend([str(stat.st_size), str(stat.st_mtime_ns)])
        except OSError:
            pass
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _read(directory: Path, capability: str) -> dict[str, Any]:
    try:
        path = directory / f"{capability}.json"
        if path.stat().st_size > 4096:
            return {}
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def record_sponsored_outcome(command: Sequence[str], *, capability: str, code: str = "") -> None:
    """Record actionable failures/recovery without affecting model execution.

    Transient errors do not imply credential expiry and cannot clear a prior
    revocation. Only a successful request or a different binary clears it.
    """
    if capability not in {"chat", "embedding"} or (code and code not in GUIDANCE):
        return
    directory = _directory
    if directory is None:
        return
    tmp: str | None = None
    try:
        identity = runtime_identity(command)
        previous = _read(directory, capability)
        if previous.get("runtime") == identity and previous.get("code") == code:
            return
        # Healthy traffic creates no files; only retain recovery for an existing alert.
        if not code and not previous:
            return
        value = {"runtime": identity, "code": code, "observed_at": time.time()}
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{capability}-", dir=directory)
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
        os.replace(tmp, directory / f"{capability}.json")
        tmp = None
        if code:
            from openbiliclaw.diagnostics_alerts import record_diagnostics_alert

            record_diagnostics_alert(
                category="embedding" if capability == "embedding" else "llm",
                code=f"sponsored_{code.lower()}",
                message=(
                    "免费中继设备认证不可用，请测试连接或联系服务维护者。"
                    if command and command[0] == "relay" and code == "AUTH_FAILED"
                    else GUIDANCE[code][1]
                ),
                source="sponsored",
                severity="error",
            )
    except (OSError, ValueError):
        pass
    finally:
        if tmp is not None:
            with suppress(OSError):
                Path(tmp).unlink(missing_ok=True)


def sponsored_status(config: Config) -> dict[str, Any]:
    """Return current actionable notices without making provider requests."""
    result: dict[str, Any] = {"notices": [], "update_url": UPDATE_URL}
    settings = getattr(getattr(config, "llm", None), "sponsored", None)
    from openbiliclaw.config import uses_siliconflow_free

    if settings is None or not uses_siliconflow_free(config.llm):
        return result
    capabilities = []
    if uses_siliconflow_free(config.llm, include_embedding=False):
        capabilities.append("chat")
    if config.llm.embedding.provider == "siliconflow_free" or settings.uses_cloud_embedding:
        capabilities.append("embedding")
    from openbiliclaw.runtime.relay_release import validate_relay_url
    from openbiliclaw.runtime.sponsored_bundle import installed_runtime_command

    try:
        command = (
            ["relay", validate_relay_url(settings.relay_url)]
            if settings.relay_url
            else shlex.split(settings.runtime_path or installed_runtime_command())
        )
    except ValueError:
        return result
    if not command:
        from openbiliclaw.runtime.sponsored_bundle import bundle_status

        if bundle_status().get("code") == "POLICY_INVALID":
            result["notices"] = [
                {
                    "id": "sponsored-policy_invalid",
                    "code": "POLICY_INVALID",
                    "title": GUIDANCE["POLICY_INVALID"][0],
                    "message": GUIDANCE["POLICY_INVALID"][1],
                    "requires_update": True,
                    "capabilities": capabilities,
                }
            ]
        return result
    identity = runtime_identity(command)
    guidance = dict(GUIDANCE)
    if settings.relay_url:
        guidance["AUTH_FAILED"] = (
            "免费中继认证不可用",
            "设备凭据或中继服务认证已失效。请重新测试连接；"
            "持续失败时联系服务维护者，或改用自己的 API Key。",
        )
    directory = config.data_path / "runtime" / "sponsored-status"
    by_code: dict[str, dict[str, Any]] = {}
    for capability in capabilities:
        value = _read(directory, capability)
        code = value.get("code")
        if value.get("runtime") != identity or not isinstance(code, str) or code not in GUIDANCE:
            continue
        notice = by_code.setdefault(
            code,
            {
                "id": f"sponsored-{code.lower()}",
                "code": code,
                "title": guidance[code][0],
                "message": guidance[code][1],
                "requires_update": code == "POLICY_INVALID"
                or (code == "AUTH_FAILED" and not settings.relay_url),
                "capabilities": [],
            },
        )
        notice["capabilities"].append(capability)
    result["notices"] = list(by_code.values())
    return result
