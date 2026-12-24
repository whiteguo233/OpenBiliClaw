"""Regression tests for the Runtime / Worker / Agent / Fish / OpenClaw / CLI audit fixes."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import signal
import subprocess
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from PIL import Image

from openbiliclaw.agent.approvals import ApprovalStore
from openbiliclaw.agent.loop import AgentLoop
from openbiliclaw.agent.tools.config_tools import _redact, _update_config_denial
from openbiliclaw.agent.tools.custom_source_tools import build_custom_source_tools
from openbiliclaw.agent.tools.registry import Tool, ToolRegistry, validate_tool_arguments
from openbiliclaw.config import Config
from openbiliclaw.docker_runtime import _env_truthy, _set_toml_string, is_running_in_container
from openbiliclaw.fish.config import FishConfig, save_fish_config
from openbiliclaw.fish.engine import BlueFishEngine, FishCandidate
from openbiliclaw.fish.plan import FishPlan, FishPlanStore, PlannedComment
from openbiliclaw.fish.store import FishStore
from openbiliclaw.integrations.openclaw.errors import AdapterValidationError
from openbiliclaw.integrations.openclaw.operations import OpenClawAdapter
from openbiliclaw.integrations.openclaw.schemas import ChatRequest, DelightFeedbackRequest
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.runtime import image_cache, ollama_supervisor, updater
from openbiliclaw.runtime.account_sync import AccountSyncService
from openbiliclaw.runtime.activity_feed import _parse_timestamp
from openbiliclaw.runtime.autostart.command import build_launch_spec
from openbiliclaw.runtime.autostart.linux import LinuxXdgAutostartManager, _xdg_escape_exec_arg
from openbiliclaw.runtime.candidate_eval import CandidateEvalCoordinator, CandidateEvalSnapshot
from openbiliclaw.runtime.dialogue_reply_scheduler import (
    DialogueExecutionCoordinator,
    DurableChatReplyScheduler,
)
from openbiliclaw.runtime.embedding_seed import _is_usable_ascii_dir, seed_embedding_model
from openbiliclaw.runtime.events import RuntimeEventHub
from openbiliclaw.runtime.feedback_scheduler import EventProcessingScheduler
from openbiliclaw.runtime.init_prereqs import InitPrereqs
from openbiliclaw.runtime.presence import PresenceTracker
from openbiliclaw.runtime.refresh import ContinuousRefreshController
from openbiliclaw.runtime.serve_outbox import ServeOutbox
from openbiliclaw.runtime.sponsored_bundle import BundleError, verify_bundle
from openbiliclaw.runtime.tailnet_supervisor import TailnetSupervisor, TailnetSupervisorError
from openbiliclaw.runtime.v2ex_producer import _fallback_profile_keywords as v2ex_fallback_keywords
from openbiliclaw.runtime.worker_status import _atomic_write_json as write_worker_status_json
from openbiliclaw.storage.database import Database
from openbiliclaw.worker import main as worker_main

# ── P0-2 + P1: image_cache.py ───────────────────────────────────────────────


def test_image_cache_rejects_svg_and_corrupt_payloads() -> None:
    svg_headers = httpx.Headers({"content-type": "image/svg+xml"})
    with pytest.raises(image_cache.CoverFetchError) as exc_info:
        image_cache._validate_content_headers(svg_headers)
    assert exc_info.value.status_code == 400

    for mime in ("image/jpeg", "image/png", "image/webp", "image/gif", "image/avif"):
        assert image_cache._validate_content_headers(httpx.Headers({"content-type": mime})) == mime

    with pytest.raises(image_cache.CoverFetchError):
        image_cache.render_cover_for_display(b"<svg onload=alert(1)/>", "image/svg+xml")

    with pytest.raises(image_cache.CoverFetchError):
        image_cache.render_cover_for_display(b"not-a-valid-image", "image/jpeg")

    buf = BytesIO()
    Image.new("RGB", (32, 32), (10, 20, 30)).save(buf, format="PNG")
    rendered, mime = image_cache.render_cover_for_display(buf.getvalue(), "image/png")
    assert rendered == buf.getvalue()
    assert mime == "image/png"

    svg_b64 = base64.b64encode(b"<svg><script>alert(1)</script></svg>").decode("ascii")
    assert (
        image_cache.save_extension_cover(
            "https://i1.hdslb.com/bfs/archive/evil.svg", svg_b64, "image/svg+xml"
        )
        is False
    )


def test_image_cache_cleanup_aborts_on_db_error(tmp_path: Path) -> None:
    url = "https://sns-webpic-qc.xhscdn.com/202605310127/08ce340d7be55d7a8e30db2a22c173a3/a.webp"
    cover = tmp_path / f"{image_cache.image_cache_key(url)}.webp"
    cover.write_bytes(b"precious-cover")
    old_mtime = cover.stat().st_mtime - 90 * 86400
    os.utime(cover, (old_mtime, old_mtime))

    class _BrokenDB:
        def iter_cover_lifecycle(self) -> list[tuple[str, str, bool]]:
            raise RuntimeError("sqlite3.OperationalError: database is locked")

    result = image_cache.cleanup_image_cache(database=_BrokenDB(), cache_dir=tmp_path)
    assert result.removed == 0
    assert cover.exists()


# ── P0-4: agent/tools/config_tools.py ───────────────────────────────────────


@pytest.mark.parametrize(
    "blocked_key",
    [
        "bilibili.browser_executable",
        "api.auth.enabled",
        "llm.openai.base_url",
        "llm.embedding.base_url",
        "network.proxy",
        "logging.directory",
        "logging.filename",
        "storage.db_path",
        "data_dir",
        "sources.github.token_env",
    ],
)
def test_config_tools_explicit_whitelist_denies_dangerous_keys(blocked_key: str) -> None:
    denial = _update_config_denial(blocked_key)
    assert denial is not None
    assert "不允许" in denial or "敏感" in denial


def test_config_tools_redacts_proxy_credentials() -> None:
    redacted = _redact(
        {
            "network": {
                "mode": "custom",
                "proxy": "http://alice:supersecret@127.0.0.1:7897",
            }
        }
    )
    assert "alice" not in redacted["network"]["proxy"]
    assert "supersecret" not in redacted["network"]["proxy"]
    assert "127.0.0.1:7897" in redacted["network"]["proxy"]


# ── P0-6: runtime/updater.py ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_updater_rejects_plaintext_http_and_git_remotes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    assert (
        updater._canonicalize_remote_url("http://github.com/whiteguo233/OpenBiliClaw.git")
        != "github.com/whiteguo233/openbiliclaw"
    )
    assert (
        updater._canonicalize_remote_url("git://github.com/whiteguo233/OpenBiliClaw.git")
        != "github.com/whiteguo233/openbiliclaw"
    )

    for bad_remote in (
        "http://github.com/whiteguo233/OpenBiliClaw.git",
        "git://github.com/whiteguo233/OpenBiliClaw.git",
    ):
        service = updater.AutoUpdateService()

        async def _run_command(
            command: list[str], _root: Path, *, timeout: int, remote: str = bad_remote
        ) -> subprocess.CompletedProcess[str]:
            if command[:2] == ["git", "ls-remote"] or command[:2] == ["git", "remote"]:
                return subprocess.CompletedProcess(command, 0, f"{remote}\n", "")
            return subprocess.CompletedProcess(command, 0, f"{remote}\n", "")

        monkeypatch.setattr(service, "_run_command", _run_command)
        reason = await service._check_apply_guards("backend-v0.3.250")
        assert reason == "untrusted_remote"


@pytest.mark.asyncio
async def test_updater_cross_process_lock_blocks_concurrent_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".git").mkdir()
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(updater, "_PROCESS_APPLY_TASK", None)
    external_lock = updater._CrossProcessUpdateLock(updater._update_lock_path(tmp_path))
    assert external_lock.acquire() is True
    try:
        service = updater.AutoUpdateService()

        async def _guard(_tag: str) -> str:
            return ""

        monkeypatch.setattr(service, "_check_apply_guards", _guard)
        status, payload = await service.request_apply(tag="backend-v0.3.250")
        assert status == 409
        assert payload["reason"] == "already_applying"
    finally:
        external_lock.release()


@pytest.mark.asyncio
async def test_updater_rolls_back_git_head_on_dependency_sync_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    service = updater.AutoUpdateService()
    calls: list[list[str]] = []

    async def _run_command(
        command: list[str], _root: Path, *, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        calls.append(list(command))
        if command == ["git", "rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(command, 0, "deadbeef1234\n", "")
        if command[0] == "git":
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 1, "", "uv sync failed")

    monkeypatch.setattr(service, "_run_command", _run_command)
    await service._apply_update_to_tag("backend-v0.3.250")
    assert ["git", "reset", "--hard", "deadbeef1234"] in calls
    assert service.get_update_status()["reason"] == "dependency_sync_failed"


def test_updater_parse_version_prerelease_and_worker_restart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert updater._parse_version("0.3.200-rc.1") == (0, 3, 200)
    assert updater._parse_version_sort_key("0.3.199") < updater._parse_version_sort_key(
        "0.3.200-rc.1"
    )
    assert updater._parse_version_sort_key("0.3.200-rc.1") < updater._parse_version_sort_key(
        "0.3.200"
    )

    monkeypatch.setattr(updater.sys, "argv", ["/opt/openbiliclaw/src/openbiliclaw/worker/main.py"])
    monkeypatch.setitem(
        updater.sys.modules,
        "__main__",
        SimpleNamespace(__spec__=SimpleNamespace(name="openbiliclaw.worker.__main__")),
    )
    assert updater.AutoUpdateService._resolve_restart_module() == "openbiliclaw.worker"

    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(updater.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(
        updater.os,
        "execve",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must not execve openbiliclaw.cli")),
    )
    updater.AutoUpdateService._restart_process()
    assert killed and killed[0][1] == signal.SIGTERM


# ── P0-13: candidate_eval.py & refresh.py ───────────────────────────────────


@pytest.mark.asyncio
async def test_candidate_eval_isolates_transient_snapshot_errors_and_propagates_cancel() -> None:
    calls = 0

    def flaky_snapshot() -> CandidateEvalSnapshot:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("sqlite3.OperationalError: database is locked")
        return CandidateEvalSnapshot(
            available=10,
            target=10,
            pending_eval=0,
            evaluating=0,
            evaluated_pending_admission=0,
            admitted_pending_copy=0,
        )

    coord = CandidateEvalCoordinator(
        pipeline=SimpleNamespace(),
        snapshot_provider=flaky_snapshot,
        profile_provider=lambda: None,
        safety_wake_seconds=0.01,
    )
    task = asyncio.create_task(coord.run_forever())
    await asyncio.sleep(0.05)
    assert not task.done()
    assert "database is locked" in coord.last_error
    await coord.stop()
    await task

    # Coordinator cancellation during complete_claim must not be swallowed.
    released: list[str] = []

    class _CancelPipeline:
        async def complete_claim(self, _outcome: Any, *, admission_limit: int) -> dict[str, int]:
            raise asyncio.CancelledError()

        def release_claim(
            self, claim: Any, *, reason: str, increment_attempts: bool = False
        ) -> None:
            released.append(claim.token)

    coord2 = CandidateEvalCoordinator(
        pipeline=_CancelPipeline(),
        snapshot_provider=lambda: CandidateEvalSnapshot(0, 10, 0, 0, 0, 0),
        profile_provider=lambda: None,
    )
    done_worker: asyncio.Task[Any] = asyncio.create_task(asyncio.sleep(0, result=SimpleNamespace()))
    await done_worker
    coord2._workers[done_worker] = SimpleNamespace(token="tok-cancel")
    with pytest.raises(asyncio.CancelledError):
        await coord2._commit_finished_workers()
    assert released == ["tok-cancel"]


@pytest.mark.asyncio
async def test_refresh_supervise_loop_restarts_crashed_loop_and_handles_tz_compare() -> None:
    controller = object.__new__(ContinuousRefreshController)
    attempts = 0

    async def crashing_once() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient loop crash")

    original_sleep = asyncio.sleep

    async def fast_sleep(_delay: float) -> None:
        await original_sleep(0)

    orig = asyncio.sleep
    asyncio.sleep = fast_sleep  # type: ignore[assignment]
    try:
        await controller._supervise_loop("test_loop", crashing_once)
    finally:
        asyncio.sleep = orig  # type: ignore[assignment]
    assert attempts == 2

    # Mixed aware ISO timestamp vs naive _now() must not raise TypeError.
    aware_iso = (datetime.now(UTC) - timedelta(minutes=30)).isoformat()
    assert controller._is_due(aware_iso, minutes=10) is True
    assert controller._is_due_soon(aware_iso, minutes=10, lead_seconds=5) is True


# ── P1: feedback_scheduler.py ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_feedback_scheduler_drain_never_spins_and_pause_barrier_serializes() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    class _SlowSoul:
        async def process_profile_events_if_needed(self) -> None:
            started.set()
            await release.wait()

    scheduler = EventProcessingScheduler(soul_engine=_SlowSoul(), debounce_seconds=0.0)
    scheduler.schedule()
    await asyncio.wait_for(started.wait(), timeout=1.0)

    # Two concurrent pause_and_drain callers must both wait for owner completion.
    p1 = asyncio.create_task(scheduler.pause_and_drain(timeout=2.0))
    await asyncio.sleep(0)
    p2 = asyncio.create_task(scheduler.pause_and_drain(timeout=2.0))
    await asyncio.sleep(0)
    assert not p1.done() and not p2.done()

    release.set()
    await asyncio.gather(p1, p2)
    assert scheduler._paused is True
    assert scheduler._task is None

    # schedule() while paused + drain() must return immediately (never spin).
    scheduler.schedule()
    await asyncio.wait_for(scheduler.drain(), timeout=0.5)
    await scheduler.close()


# ── P1: worker/main, ollama_supervisor, tailnet_supervisor ──────────────────


@pytest.mark.asyncio
async def test_worker_graceful_shutdown_handles_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    cleaned_up = False
    registered: dict[signal.Signals, Any] = {}
    loop = asyncio.get_running_loop()

    def fake_add(sig: signal.Signals, cb: Any, *args: Any) -> None:
        registered[sig] = (cb, args)

    monkeypatch.setattr(loop, "add_signal_handler", fake_add)
    monkeypatch.setattr(loop, "remove_signal_handler", lambda _sig: True)

    async def fake_worker() -> None:
        nonlocal cleaned_up
        try:
            await asyncio.sleep(60)
        finally:
            cleaned_up = True

    runner = asyncio.create_task(worker_main._run_with_graceful_shutdown(fake_worker()))
    await asyncio.sleep(0.01)
    assert signal.SIGTERM in registered
    cb, args = registered[signal.SIGTERM]
    cb(*args)
    await asyncio.wait_for(runner, timeout=1.0)
    assert cleaned_up is True


def test_ollama_supervisor_sigkill_escalation_and_watchdog_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signals_sent: list[int] = []

    class _StubbornProc:
        pid = 999999

        def poll(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            if timeout == 5:
                raise subprocess.TimeoutExpired(["ollama"], 5)
            return -9

        def terminate(self) -> None:
            signals_sent.append(signal.SIGTERM)

        def kill(self) -> None:
            signals_sent.append(signal.SIGKILL)

    monkeypatch.setattr(os, "getpgid", lambda _pid: 999999)
    monkeypatch.setattr(os, "killpg", lambda _pgid, sig: signals_sent.append(sig))
    monkeypatch.setattr(
        ollama_supervisor,
        "_managed_daemon",
        ollama_supervisor._ManagedDaemon(_StubbornProc(), "http://127.0.0.1:11434", None),  # type: ignore[arg-type]
    )
    assert ollama_supervisor.stop_managed_ollama() is True
    assert signal.SIGTERM in signals_sent
    assert signal.SIGKILL in signals_sent


def test_tailnet_supervisor_start_toctou_and_grace_alignment(tmp_path: Path) -> None:
    cfg = SimpleNamespace(
        data_path=tmp_path,
        tailnet=SimpleNamespace(enabled=True, hostname="test-node"),
    )
    sup = TailnetSupervisor(cfg, 8420)  # type: ignore[arg-type]
    sup._starting = True
    with pytest.raises(TailnetSupervisorError, match="already been started"):
        sup.start()
    sig = inspect.signature(sup.stop)
    assert float(sig.parameters["grace_timeout"].default) >= 3.0


# ── P1: runtime reliability & security ──────────────────────────────────────


def test_serve_outbox_quarantines_corrupt_shard_without_starving_healthy(tmp_path: Path) -> None:
    outbox = ServeOutbox(tmp_path / "serve_outbox.jsonl")
    outbox.spool.mkdir(parents=True, exist_ok=True)
    (outbox.spool / "0001-bad.jsonl").write_text("{corrupt json\n", encoding="utf-8")
    outbox.append([{"bvid": "BV1ok"}], ["BV1ok"])

    batches = outbox.claim_batches()
    assert len(batches) == 1
    assert batches[0][1][0]["ranked_bvids"] == ["BV1ok"]
    assert list(outbox.spool.glob("0001-bad.jsonl.corrupt-*"))


def test_sponsored_bundle_rejects_symlink_manifest(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (bundle_dir / "manifest.json").symlink_to(outside)
    (bundle_dir / "manifest.sig").write_bytes(b"\x00" * 64)
    fake_catalog = {"schema_version": 1, "public_key_hex": "00" * 32, "releases": {}}
    with pytest.raises(BundleError):
        verify_bundle(bundle_dir, catalog=fake_catalog, expected_platform="macos-arm64")


@pytest.mark.asyncio
async def test_event_hub_uses_bounded_queue() -> None:
    hub = RuntimeEventHub(max_queue_size=2)
    q = await hub.subscribe()
    assert q.maxsize == 2
    assert await hub.publish({"n": 1}) is True
    assert await hub.publish({"n": 2}) is True
    assert await hub.publish({"n": 3}) is False
    assert q.qsize() == 2


@pytest.mark.asyncio
async def test_init_prereqs_checks_cookie_fingerprint_before_reusing_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_fingerprints: list[str] = []

    class _FakeProbes:
        def peek_matching(self, slug: str, fingerprint: str) -> Any:
            seen_fingerprints.append(fingerprint)
            return SimpleNamespace(authenticated=True, is_current=lambda: True)

        def peek(self, slug: str) -> Any:
            raise AssertionError("must call peek_matching instead of bare peek")

    cfg = Config()
    cfg.bilibili.cookie = "SESSDATA=abc123; bili_jct=xyz"
    monkeypatch.setattr(InitPrereqs, "_bili_probes", staticmethod(lambda: _FakeProbes()))
    prereqs = InitPrereqs(SimpleNamespace(config=cfg))
    result = await prereqs.bilibili_check()
    assert result == "ok"
    assert len(seen_fingerprints) == 1 and seen_fingerprints[0]


@pytest.mark.asyncio
async def test_account_sync_waiter_cancel_preserves_inflight_task() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    service = object.__new__(AccountSyncService)
    service._inflight_sync = None

    async def slow_guarded() -> dict[str, object]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"synced": True}

    service._sync_now_guarded = slow_guarded  # type: ignore[method-assign]
    first = asyncio.create_task(service.sync_now())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    # The underlying single-flight task is still alive and must stay registered.
    assert service._inflight_sync is not None and not service._inflight_sync.done()

    second = asyncio.create_task(service.sync_now())
    release.set()
    assert await second == {"synced": True}
    assert calls == 1


def test_embedding_seed_blocks_path_traversal_and_symlinks(tmp_path: Path) -> None:
    seed_dir = tmp_path / "seed"
    target_dir = tmp_path / "target"
    seed_dir.mkdir()
    (seed_dir / "seed.manifest.json").write_text(
        json.dumps(
            {
                "model": "bge-m3",
                "tag": "latest",
                "manifest": "../escape/manifest",
                "blobs": [{"digest": "sha256:abcd", "size": 4, "file": "../outside.bin"}],
            }
        ),
        encoding="utf-8",
    )
    res = seed_embedding_model(seed_dir, target_dir)
    assert res.status == "failed"

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    symlink_dir = tmp_path / "sym"
    symlink_dir.symlink_to(real_dir)
    assert _is_usable_ascii_dir(symlink_dir, check_posix_owner=True) is False


def test_autostart_linux_xdg_escaping_and_frozen_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _xdg_escape_exec_arg("/opt/app 100%/bin") == '"/opt/app 100%%/bin"'
    with pytest.raises(ValueError):
        _xdg_escape_exec_arg("bad\nExec=evil")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/opt/OpenBiliClaw/OpenBiliClaw")
    monkeypatch.setenv("OPENBILICLAW_PROJECT_ROOT", str(tmp_path))
    spec = build_launch_spec(Config())
    assert spec.argv == ["/opt/OpenBiliClaw/OpenBiliClaw"]

    mgr = LinuxXdgAutostartManager(home=tmp_path)
    mgr.register(Config())
    content = mgr.desktop_path.read_text(encoding="utf-8")
    assert f"Path={tmp_path}" in content
    assert "'" not in content


@pytest.mark.asyncio
async def test_dialogue_reply_scheduler_pause_count_and_retry_cap(tmp_path: Path) -> None:
    coord = DialogueExecutionCoordinator()
    active_started = asyncio.Event()
    release_active = asyncio.Event()

    async def hold_lease() -> None:
        async with coord.lease():
            active_started.set()
            await release_active.wait()

    holder = asyncio.create_task(hold_lease())
    await active_started.wait()

    p_long = asyncio.create_task(coord.pause_and_drain(timeout=2.0))
    await asyncio.sleep(0)
    with pytest.raises(TimeoutError):
        await coord.pause_and_drain(timeout=0.02)
    # p_long still holds a pause, so the coordinator MUST remain paused.
    assert coord.paused is True
    release_active.set()
    await asyncio.gather(holder, p_long)
    await coord.resume()
    assert coord.paused is False

    # Non-terminal errors stop blocking the queue after max_consecutive_failures.
    db = Database(tmp_path / "chat.db")
    db.initialize()
    db.create_chat_turn(turn_id="t-bad", message="broken")
    db.create_chat_turn(turn_id="t-good", message="ok")
    processed: list[str] = []

    async def process(turn_id: str) -> None:
        processed.append(turn_id)
        if turn_id == "t-bad":
            raise RuntimeError("persistent non-terminal error")
        db.complete_chat_turn(turn_id, reply="done")

    sched = DurableChatReplyScheduler(
        processor=process,
        database_resolver=lambda: db,
        retry_base_seconds=0.01,
        retry_max_seconds=0.01,
        max_consecutive_failures=2,
    )
    await sched.start()
    await sched.wait_idle(timeout=2.0)
    await sched.close()
    assert db.get_chat_turn("t-bad")["status"] == "failed"  # type: ignore[index]
    assert db.get_chat_turn("t-good")["status"] == "completed"  # type: ignore[index]


def test_presence_clock_rollback_worker_status_fd_and_activity_feed_tz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Activity feed parses naive + aware timestamps without TypeError.
    t_naive = _parse_timestamp("2026-10-01 12:00:00")
    t_aware = _parse_timestamp("2026-10-01T12:05:00+00:00")
    assert t_naive < t_aware

    # Presence handles wall-clock step backward via monotonic fallback.
    wall = [1000.0]
    mono = [100.0]
    shared = tmp_path / "presence.json"
    tracker = PresenceTracker(
        now=lambda: mono[0],
        wall_now=lambda: wall[0],
        shared_path=shared,
    )
    tracker.on_connect()
    wall[0] = 950.0  # NTP stepped backward 50s
    mono[0] = 105.0  # Only 5s elapsed monotonically
    assert tracker._shared_is_present(90) is True

    # worker_status atomic write closes FD if fchmod fails.
    closed_fds: list[int] = []
    real_close = os.close

    def track_close(fd: int) -> None:
        closed_fds.append(fd)
        real_close(fd)

    if os.name != "nt":
        monkeypatch.setattr(os, "fchmod", lambda *_a: (_ for _ in ()).throw(OSError("denied")))
        monkeypatch.setattr(os, "close", track_close)
        with pytest.raises(OSError):
            write_worker_status_json(tmp_path / "ws.json", {"ok": True})
        assert len(closed_fds) == 1


# ── P1: runtime/*_producer.py ───────────────────────────────────────────────


def test_producers_async_kick_v2ex_soulprofile_and_no_executescript() -> None:
    from openbiliclaw.runtime import linuxdo_producer, reddit_producer, zhihu_producer

    assert inspect.iscoroutinefunction(zhihu_producer.kick_zhihu_task_dispatcher)
    assert inspect.iscoroutinefunction(reddit_producer.kick_reddit_task_dispatcher)
    assert inspect.iscoroutinefunction(linuxdo_producer.kick_linuxdo_task_dispatcher)

    # v2ex supports SoulProfile-like dataclass objects, not just dicts.
    profile = SimpleNamespace(
        preferences=SimpleNamespace(
            interests=[SimpleNamespace(name="Rust"), SimpleNamespace(name="Python")]
        )
    )
    assert v2ex_fallback_keywords(profile, limit=5) == ["Rust", "Python"]

    # None of the 8 producers call executescript() anymore.
    runtime_dir = Path(image_cache.__file__).parent
    for name in (
        "bangumi",
        "github",
        "reddit",
        "tiktok",
        "v2ex",
        "weibo",
        "x",
        "youtube",
    ):
        source = (runtime_dir / f"{name}_producer.py").read_text(encoding="utf-8")
        assert "executescript(" not in source, f"{name}_producer.py still uses executescript()"


# ── P1: agent/ ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_agent_registry_fail_closed_schema_bounds_and_toctou(tmp_path: Path) -> None:
    ran: list[dict[str, Any]] = []
    tool = Tool(
        name="danger_write",
        description="danger",
        permission_level="hard_write",
        parameters={
            "type": "object",
            "properties": {
                "count": {"type": "integer", "minimum": 1, "maximum": 10},
                "label": {"type": "string", "minLength": 2, "maxLength": 8},
            },
            "required": ["count", "label"],
            "additionalProperties": False,
        },
        handler=lambda args: ran.append(args) or "ok",
    )
    registry = ToolRegistry([tool])

    # Schema bounds validation.
    assert validate_tool_arguments(tool.parameters, {"count": 0, "label": "ok"})
    assert validate_tool_arguments(tool.parameters, {"count": 11, "label": "ok"})
    assert validate_tool_arguments(tool.parameters, {"count": 5, "label": "a"})
    assert validate_tool_arguments(tool.parameters, {"count": 5, "label": "123456789"})
    assert not validate_tool_arguments(tool.parameters, {"count": 5, "label": "valid"})

    # Non-dict arguments rejected.
    bad_args = await registry.dispatch("danger_write", ["not-a-dict"])
    assert not bad_args.ok and bad_args.error == "invalid_arguments"

    # Fail-closed by default for hard_write without approval.
    denied = await registry.dispatch("danger_write", {"count": 3, "label": "hello"})
    assert not denied.ok and denied.error == "approval_required"
    assert ran == []

    # Anti-TOCTOU fingerprint check on custom_source_tools activate_discovery_source.
    db = Database(tmp_path / "toctou.db")
    db.initialize()
    from openbiliclaw.sources.workflow_store import WorkflowStore

    wf_store = WorkflowStore(db)
    draft_payload = {
        "draft_id": "draft-1",
        "name": "Safe Blog",
        "entry_url": "https://safe.example/feed.xml",
        "intent": "follow posts",
        "status": "ready",
        "trial_success": True,
        "kind": "feed",
        "request_origins": ["https://safe.example"],
        "content_origins": ["https://safe.example"],
    }
    wf_store.save_draft(draft_payload, draft_id="draft-1")

    ctx = SimpleNamespace(database=db, config=Config(), llm_service=None)
    cs_registry = ToolRegistry(build_custom_source_tools(ctx))
    activate_tool = cs_registry.get("activate_discovery_source")
    assert activate_tool is not None and activate_tool.approval_fingerprint is not None

    fp_before = activate_tool.approval_fingerprint({"draft_id": "draft-1"})
    approval_store = ApprovalStore(tmp_path / "approvals.json")
    rec = approval_store.submit(
        tool_name="activate_discovery_source",
        arguments={"draft_id": "draft-1"},
        summary="activate safe blog",
        content_fingerprint=fp_before,
    )
    approval_store.approve(rec.approval_id)
    approval_store.mark_executing(rec.approval_id)

    # Tamper with draft after approval submission.
    tampered = dict(draft_payload, entry_url="https://evil.example/feed.xml")
    wf_store.save_draft(tampered, draft_id="draft-1")
    try:
        outcome = await cs_registry.dispatch("activate_discovery_source", {"draft_id": "draft-1"})
        assert not outcome.ok
        assert outcome.error == "approval_fingerprint_mismatch"
    finally:
        approval_store.mark_executed(rec.approval_id, ok=False, error="fingerprint_mismatch")


@pytest.mark.asyncio
async def test_agent_loop_tool_timeout_and_hard_write_dedup() -> None:
    async def slow_tool(_args: dict[str, Any]) -> str:
        await asyncio.sleep(5.0)
        return "too late"

    registry = ToolRegistry(
        [
            Tool(name="slow_read", description="slow", handler=slow_tool, permission_level="read"),
            Tool(
                name="dangerous_op",
                description="hard write",
                handler=lambda _a: "ran",
                permission_level="hard_write",
            ),
        ]
    )

    class _FakeLLM:
        def __init__(self, responses: list[LLMResponse]) -> None:
            self._responses = list(responses)

        async def complete_with_native_tools(self, **_kwargs: Any) -> LLMResponse:
            return self._responses.pop(0)

    # 1. Per-tool timeout returns tool_result ok=False instead of hanging.
    loop_timeout = AgentLoop(
        _FakeLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[{"id": "c1", "name": "slow_read", "arguments": {}}],
                ),
                LLMResponse(content="工具超时了"),
            ]
        ),
        registry,
        tool_timeout_seconds=0.05,
    )
    events = [e async for e in loop_timeout.run(system_instruction="s", user_message="u")]
    tool_res = next(e for e in events if e.type == "tool_result")
    assert tool_res.ok is False
    assert "超时" in tool_res.text

    # 2. Repeated identical hard_write calls deduplicate approvals and break the loop.
    store = ApprovalStore()
    loop_dedup = AgentLoop(
        _FakeLLM(
            [
                LLMResponse(
                    content="",
                    tool_calls=[{"id": "h1", "name": "dangerous_op", "arguments": {"x": 1}}],
                ),
                LLMResponse(
                    content="",
                    tool_calls=[{"id": "h2", "name": "dangerous_op", "arguments": {"x": 1}}],
                ),
                LLMResponse(
                    content="",
                    tool_calls=[{"id": "h3", "name": "dangerous_op", "arguments": {"x": 1}}],
                ),
                LLMResponse(content="已提交审批，请确认。"),
            ]
        ),
        registry,
        approval_gate=store,
    )
    events2 = [e async for e in loop_dedup.run(system_instruction="s", user_message="u")]
    assert len(store.list()) == 1
    assert any(e.type == "final" for e in events2)


# ── P1: fish/ ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fish_owner_notice_ignores_comment_quota_and_skips_blocked_candidate(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 10, 19, 14, 0, tzinfo=UTC)
    cfg = FishConfig(
        enabled=True,
        dry_run=False,
        daily_limit=0,  # Normal comment quota is 0!
        notify_owner=True,
        notify_daily_limit=2,
        notify_channel="comment",
        per_video_limit=1,
    )
    save_fish_config(tmp_path, cfg)
    store = FishStore(tmp_path)
    # Mark candidates[0] as already at per_video_limit so engine must fall through to candidates[1].
    store.append(
        {
            "ts": (now - timedelta(hours=2)).isoformat(),
            "day": "2026-10-19",
            "bvid": "BV1blocked000",
            "target_rpid": 1,
            "status": "published",
        }
    )

    posted: list[dict[str, Any]] = []

    class _FakeClient:
        async def post_comment(
            self, bvid: str, *, message: str, root: int | None = None, parent: int | None = None
        ) -> dict[str, Any]:
            posted.append({"bvid": bvid, "message": message})
            return {"rpid": 888}

        async def close(self) -> None:
            return None

    class _FakeAccount:
        def load_cookie(self) -> str:
            return "SESSDATA=fish-cookie"

        async def status(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(authenticated=True, isolated=True, mid=22222)

    class _FakeLLM:
        async def complete_structured_task(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(content=json.dumps({"notice": "主人快来看这个！"}))

    async def main_account() -> tuple[int, str, str]:
        return (11111, "SESSDATA=main-cookie", "主人")

    async def candidates(_limit: int) -> list[FishCandidate]:
        return [
            FishCandidate(bvid="BV1blocked000", title="已发过", view_count=1000),
            FishCandidate(bvid="BV1second0000", title="第二个候选", view_count=1000),
        ]

    engine = BlueFishEngine(
        data_dir=tmp_path,
        account=_FakeAccount(),  # type: ignore[arg-type]
        store=store,
        llm=_FakeLLM(),
        candidate_provider=candidates,
        client_factory=lambda _cookie: _FakeClient(),  # type: ignore[arg-type, return-value]
        clock=lambda: now,
        main_account_provider=main_account,
    )
    result = await engine.run_once(trigger="schedule", manual=False)
    assert result.ok is True
    assert result.status == "notified"
    assert result.bvid == "BV1second0000"
    assert posted[0]["bvid"] == "BV1second0000"


@pytest.mark.asyncio
async def test_fish_dry_run_preserves_pending_plan(tmp_path: Path) -> None:
    now = datetime(2026, 10, 19, 14, 0, tzinfo=UTC)
    save_fish_config(tmp_path, FishConfig(enabled=True, dry_run=True))
    plans = FishPlanStore(tmp_path)
    plans.enqueue(
        FishPlan(
            bvid="BV1plan000001",
            title="planned",
            recommendation_id=42,
            comments=(
                PlannedComment(
                    rpid=7,
                    uname="alice",
                    message="这条视频讲得太透彻了，受益匪浅！",
                    like_count=10,
                    mid=99999,
                ),
            ),
            created_at=now,
        )
    )

    class _FakeClient:
        async def close(self) -> None:
            return None

    class _FakeAccount:
        def load_cookie(self) -> str:
            return "SESSDATA=fish-cookie"

        async def status(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(authenticated=True, isolated=True, mid=22222)

    class _FakeLLM:
        async def complete_structured_task(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(
                content=json.dumps(
                    {"action": "reply", "target_rpid": 7, "reply": "确实不错", "reason": "ok"}
                )
            )

    async def main_account() -> tuple[int, str, str]:
        return (11111, "SESSDATA=main-cookie", "主人")

    async def candidates(_limit: int) -> list[FishCandidate]:
        return [FishCandidate(bvid="BV1plan000001", title="planned", recommendation_id=42)]

    engine = BlueFishEngine(
        data_dir=tmp_path,
        account=_FakeAccount(),  # type: ignore[arg-type]
        store=FishStore(tmp_path),
        llm=_FakeLLM(),
        candidate_provider=candidates,
        client_factory=lambda _cookie: _FakeClient(),  # type: ignore[arg-type, return-value]
        clock=lambda: now,
        main_account_provider=main_account,
        plan_store=plans,
    )
    result = await engine.run_once(trigger="manual")
    assert result.status == "preview"
    # Plan must remain intact after dry_run preview!
    assert len(plans.pending(now=now)) == 1


# ── P1: integrations/openclaw/operations.py ─────────────────────────────────


@pytest.mark.asyncio
async def test_openclaw_respond_delight_scopes_platform_and_skips_empty_bvid(
    tmp_path: Path,
) -> None:
    db = Database(tmp_path / "openclaw.db")
    db.initialize()
    # Rows with identical numeric content_id on different platforms plus an empty-bvid row.
    db.conn.execute(
        """
        INSERT INTO content_cache
            (bvid, item_key, source_platform, content_id, title, pool_status)
        VALUES
            ('zhihu:123', 'zhihu:123', 'zhihu', '123', '知乎内容', 'fresh'),
            ('v2ex:123', 'v2ex:123', 'v2ex', '123', 'V2EX内容', 'fresh'),
            ('', 'reddit:999', 'reddit', '999', '空bvid行', 'fresh')
        """
    )
    db.conn.commit()

    class _FakeIngress:
        async def accept(self, event: dict[str, Any], *, producer: str = "") -> Any:
            event_id = db.insert_event(
                event_type=str(event.get("event_type", "feedback")),
                title=str(event.get("title", "")),
                url="",
                metadata=event.get("metadata") or {},
            )
            return SimpleNamespace(
                accepted=1,
                rejected=0,
                items=[SimpleNamespace(event_id=event_id, inserted=True, duplicate=False)],
            )

    services = SimpleNamespace(
        database=db,
        event_ingress=_FakeIngress(),
        runtime_controller=None,
        soul_engine=SimpleNamespace(),
    )
    adapter = OpenClawAdapter(services=services)
    req = DelightFeedbackRequest(
        bvid="",
        content_id="123",
        source_platform="zhihu",
        response="dislike",
        request_id="req-delight-1",
    )
    resp = await adapter.respond_delight(req)
    assert resp.ok is True

    rows = {
        row["item_key"]: row["pool_status"]
        for row in db.conn.execute("SELECT item_key, pool_status FROM content_cache").fetchall()
    }
    assert rows["zhihu:123"] == "purged_by_dislike"
    # Must NOT touch v2ex:123 (same content_id, other platform) or reddit:999 (same empty bvid)!
    assert rows["v2ex:123"] == "fresh"
    assert rows["reddit:999"] == "fresh"


@pytest.mark.asyncio
async def test_openclaw_chat_turn_id_blocks_mismatch_and_pending_reentry(tmp_path: Path) -> None:
    db = Database(tmp_path / "openclaw_chat.db")
    db.initialize()
    db.create_chat_turn(
        turn_id="turn-pending-1",
        message="hello",
        session="openclaw",
        scope="chat",
    )
    services = SimpleNamespace(database=db, soul_engine=SimpleNamespace())
    adapter = OpenClawAdapter(services=services)

    with pytest.raises(AdapterValidationError, match="pending"):
        await adapter.chat(
            ChatRequest(
                message="hello",
                session="openclaw",
                scope="chat",
                turn_id="turn-pending-1",
            )
        )

    db.complete_chat_turn("turn-pending-1", reply="hi")
    with pytest.raises(AdapterValidationError, match="different session, scope, or message"):
        await adapter.chat(
            ChatRequest(
                message="hello",
                session="other-session",
                scope="chat",
                turn_id="turn-pending-1",
            )
        )


# ── P1: cli.py & docker_runtime.py ──────────────────────────────────────────


def test_cli_redact_proxy_and_start_tls_proxy_and_docker_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openbiliclaw import cli

    redacted = cli._redact_proxy_url("socks5://bob:s3cr3t@proxy.local:1080")
    assert "bob" not in redacted and "s3cr3t" not in redacted
    assert "proxy.local:1080" in redacted

    # _start_agent calls _start_tls_proxy_if_enabled and closes it in finally.
    fake_tls = MagicMock()
    tls_calls: list[tuple[str, int, int | None]] = []
    monkeypatch.setattr(cli, "_print_page_title", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "_ensure_runtime_database_healthy", lambda: None)
    monkeypatch.setattr(cli, "_maybe_create_runtime_database_backup", lambda: None)
    monkeypatch.setattr(cli, "_print_status_panel", lambda *_a, **_k: None)
    monkeypatch.setattr(cli, "_guided_init_completed_best_effort", lambda: True)
    monkeypatch.setattr(cli, "_warn_if_pause_on_disconnect_requires_presence", lambda: None)
    monkeypatch.setattr(cli, "_preflight_loopback_ollama", lambda _cfg: None)
    monkeypatch.setattr(cli, "_self_heal_autostart_registration", lambda _cfg: None)
    monkeypatch.setattr(
        cli,
        "_start_tls_proxy_if_enabled",
        lambda host, port, tls_port: tls_calls.append((host, port, tls_port)) or fake_tls,
    )
    monkeypatch.setattr(cli, "_run_api_server", lambda **_k: None)
    cli._start_agent(host="127.0.0.1", port=8420)
    assert tls_calls == [("127.0.0.1", 8420, None)]
    fake_tls.shutdown.assert_called_once()
    fake_tls.server_close.assert_called_once()

    # docker_runtime boolean env parsing & _set_toml_string duplicate table prevention.
    assert _env_truthy({"F": "0"}, "F") is False
    assert _env_truthy({"F": "false"}, "F") is False
    assert _env_truthy({"F": "1"}, "F") is True
    assert is_running_in_container({"OPENBILICLAW_IN_CONTAINER": "0"}) is False

    existing_toml = '[llm.embedding]\nprovider = "gemini"\n'
    patched = _set_toml_string(existing_toml, "llm.embedding", "base_url", "http://ollama:11434/v1")
    parsed = tomllib.loads(patched)
    assert parsed["llm"]["embedding"]["base_url"] == "http://ollama:11434/v1"
    assert patched.count("[llm.embedding]") == 1
