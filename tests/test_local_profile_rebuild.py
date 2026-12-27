"""Run the real CLI against isolated SQLite and a loopback model fixture."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING, Any

import pytest

from openbiliclaw.config import Config, LLMInstanceConfig, save_config
from openbiliclaw.soul import local_profile_rebuild
from openbiliclaw.soul.overrides import ProfileOverrides, TextPin
from openbiliclaw.soul.profile_rules import (
    RULES_FILENAME,
    analysis_rules_notice,
    load_analysis_rules,
    updated_analysis_rules,
)
from openbiliclaw.storage.database import Database
from openbiliclaw.storage.migration import acquire_migration_runtime_guard

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def model_fixture(
    *, fail_build: bool = False, profile_delay: float = 0.0
) -> Iterator[tuple[str, list[str]]]:
    calls: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = request["messages"]
            raw = "\n".join(item["content"] for item in messages)
            if "payload for old favorite" in raw and "payload for recent favorite" not in raw:
                calls.append("old preference")
                data: object = {
                    "interests": [
                        {"name": "Archived addition", "category": "topic", "weight": 0.9},
                        {"name": "Existing recent", "category": "topic", "weight": 0.9},
                    ],
                }
            elif "payload for recent favorite" in raw and "payload for old favorite" not in raw:
                calls.append("recent preference")
                data = {"interests": [{"name": "New recent", "category": "topic", "weight": 0.8}]}
            else:
                calls.append("profile")
                if profile_delay:
                    time.sleep(profile_delay)
                data = (
                    []
                    if fail_build
                    else {"personality_portrait": "Synthetic portrait generated from test inputs."}
                )
            payload = json.dumps(
                {
                    "id": "test-local-rebuild",
                    "object": "chat.completion",
                    "created": 1,
                    "model": "mock-chat",
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": json.dumps(data)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            try:
                self.wfile.write(payload)
            except BrokenPipeError:
                return  # The explicit stage deadline cancelled the HTTP call.

        def log_message(self, *args: object) -> None:
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls
        finally:
            server.shutdown()
            thread.join(timeout=5)


def setup_project(root: Path, url: str, *, has_existing_profile: bool = True) -> Path:
    cfg = Config()
    data_dir = root / "data"
    cfg.data_dir = str(data_dir)
    cfg.llm.instance_routing = True
    cfg.llm.default_chain = ["profile-fixture"]
    cfg.llm.instances = {
        "profile-fixture": LLMInstanceConfig(
            name="profile-fixture",
            provider_type="openai_compatible",
            enabled=True,
            api_key="not-a-real-test-key",
            model="mock-chat",
            base_url=url,
        )
    }
    save_config(cfg, root / "config.toml")
    memory = data_dir / "memory"
    memory.mkdir(parents=True)
    db = Database(data_dir / "openbiliclaw.db")
    db.initialize()
    now = datetime.now(UTC)
    db.insert_event(
        "favorite",
        title="payload for old favorite",
        url="https://example.invalid/old",
        metadata={
            "source_platform": "bilibili",
            "fav_time": (now - timedelta(days=1100)).isoformat(),
        },
    )
    db.insert_event(
        "favorite",
        title="payload for recent favorite",
        url="https://example.invalid/recent",
        metadata={"source_platform": "bilibili", "fav_time": now.isoformat()},
    )
    db.insert_event(
        "favorite",
        title="inactive account",
        url="https://example.invalid/inactive",
        metadata={"source_platform": "bilibili", "profile_inactive": True},
    )
    db.insert_event(
        "favorite",
        title="unrelated source",
        url="https://example.invalid/v2ex",
        metadata={"source_platform": "v2ex"},
    )
    db.close()

    if has_existing_profile:
        payloads: dict[str, Any] = {
            "preference.json": {
                "interests": [{"name": "Existing recent", "category": "topic", "weight": 0.72}],
                "disliked_topics": ["manually disliked"],
            },
            "soul.json": {"personality_portrait": "Prior portrait", "created_at": "2021-01-01"},
            "soul_profile.json": {"personality_portrait": "Prior rendered portrait"},
            "insight.json": {
                "hypotheses": [
                    {
                        "hypothesis": "User confirmed insight fixture",
                        "user_verdict": "confirmed",
                    }
                ],
            },
            "profile_overrides.json": ProfileOverrides(
                text_pins={"personality_portrait": TextPin(value="User pinned portrait")}
            ).to_dict(),
        }
        for name, content in payloads.items():
            (memory / name).write_text(json.dumps(content), encoding="utf-8")
        (memory / "soul_profile.md").write_text("Prior markdown", encoding="utf-8")
    return data_dir


def cli(
    root: Path, *args: str, preload_chat_resource: bool = False
) -> subprocess.CompletedProcess[str]:
    src = Path(__file__).resolve().parents[1] / "src"
    command = [sys.executable, "-m", "openbiliclaw.cli"]
    if preload_chat_resource:
        # This case exercises cancellation *after* a real HTTP POST. The
        # first lazy SDK import alone can exceed its one-second deadline.
        # Use the same module entry point, without a warm-up model call.
        command = [
            sys.executable,
            "-c",
            "import openai.resources.chat, runpy; "
            "runpy.run_module('openbiliclaw.cli', run_name='__main__', alter_sys=True)",
        ]
    return subprocess.run(
        [*command, "rebuild-profile", *args],
        env={
            **os.environ,
            "OPENBILICLAW_PROJECT_ROOT": str(root),
            "PYTHONPATH": str(src),
        },
        capture_output=True,
        text=True,
        timeout=45,
    )


@pytest.mark.parametrize("existing", [False, True])
def test_preview_then_apply_safe_local_rebuild(tmp_path: Path, existing: bool) -> None:
    with model_fixture() as (url, calls):
        data = setup_project(tmp_path, url, has_existing_profile=existing)
        snapshots = local_profile_rebuild.capture_profile_files(data)
        raw = Database.read_profile_rebuild_events(data / "openbiliclaw.db", limit=100)
        protected = {
            p: p.read_bytes()
            for p in (data / "memory").glob("*.json")
            if p.name in {"insight.json", "profile_overrides.json"}
        }
        preview = cli(tmp_path, "--source", "bilibili")
        assert preview.returncode == 0, preview.stdout + preview.stderr
        assert "bilibili: 2 条" in preview.stdout
        assert "来源动作日期" in preview.stdout
        assert "未调用模型或改写画像" in preview.stdout
        assert calls == []
        assert local_profile_rebuild.capture_profile_files(data) == snapshots
        if existing:
            assert "旧画像未记录版本" in preview.stdout

        result = cli(tmp_path, "--source", "bilibili", "--apply")
        assert result.returncode == 0, result.stdout + result.stderr
        assert sorted(calls) == ["old preference", "profile", "recent preference"]
        memory = data / "memory"
        # A filtered replay records what ran, without pretending to
        # re-analyze the rest of the user's sources.
        receipt = load_analysis_rules(data)
        assert receipt["last_scoped_rebuild"]["source"] == "bilibili"
        assert receipt["last_scoped_rebuild"]["version"] == 2
        assert "analysis_rules_version" not in receipt
        preference = json.loads((memory / "preference.json").read_text())
        assert "Archived addition" not in {i["name"] for i in preference["interests"]}
        assert any(i["name"] == "New recent" for i in preference["interests"])
        assert any(i["name"] == "Archived addition" for i in preference["archived_interests"])
        assert Database.read_profile_rebuild_events(data / "openbiliclaw.db", limit=100) == raw
        assert all(path.read_bytes() == value for path, value in protected.items())
        backup = next((memory / "profile_rebuild_backups").iterdir())
        if existing:
            assert preference["disliked_topics"] == ["manually disliked"]
            assert {"name": "Existing recent", "category": "topic", "weight": 0.72} in preference[
                "interests"
            ]
            assert (backup / "soul.json").read_bytes() == snapshots["soul.json"]
            rendered = json.loads((memory / "soul_profile.json").read_text())
            assert rendered["personality_portrait"] == "User pinned portrait"
            assert rendered["active_insights"][0]["user_verdict"] == "confirmed"
        else:
            assert set(json.loads((backup / "manifest.json").read_text())["absent_before"]) == set(
                snapshots
            )


def test_failed_model_build_preserves_profile(tmp_path: Path) -> None:
    with model_fixture(fail_build=True) as (url, calls):
        data = setup_project(tmp_path, url)
        before = local_profile_rebuild.capture_profile_files(data)
        result = cli(tmp_path, "--source", "bilibili", "--apply")
        assert result.returncode == 1, result.stdout + result.stderr
        assert "重算未完成" in result.stdout
        assert "recent preference" in calls and "old preference" in calls and "profile" in calls
        assert local_profile_rebuild.capture_profile_files(data) == before
        assert not (data / "memory" / "profile_rebuild_backups").exists()


def test_live_runtime_blocks_apply_before_model(tmp_path: Path) -> None:
    with model_fixture() as (url, calls):
        data = setup_project(tmp_path, url)
        guard = acquire_migration_runtime_guard(tmp_path, data)
        assert guard is not None
        with guard:
            result = cli(tmp_path, "--apply")
        assert result.returncode == 1, result.stdout + result.stderr
        assert "数据目录正在使用" in result.stdout
        assert calls == []


def test_no_analyze_keeps_preference_bytes_and_only_calls_profile(tmp_path: Path) -> None:
    with model_fixture() as (url, calls):
        data = setup_project(tmp_path, url)
        before = local_profile_rebuild.capture_profile_files(data)
        result = cli(tmp_path, "--source", "bilibili", "--apply", "--no-analyze")
        assert result.returncode == 0, result.stdout + result.stderr
        after = local_profile_rebuild.capture_profile_files(data)
        assert calls == ["profile"]
        assert after["preference.json"] == before["preference.json"]
        assert after["soul.json"] != before["soul.json"]
        assert after[RULES_FILENAME] == before[RULES_FILENAME]


def test_publish_refuses_a_stale_base_without_touching_newer_profile(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    path = memory / "soul.json"
    path.write_bytes(b"first")
    before = local_profile_rebuild.capture_profile_files(tmp_path)
    path.write_bytes(b"newer edit")
    with pytest.raises(RuntimeError, match="预检后画像文件有变化"):
        local_profile_rebuild.publish_profile_rebuild(tmp_path, before, {"soul.json": b"stale"})
    assert path.read_bytes() == b"newer edit"
    assert not (memory / "profile_rebuild_backups").exists()


def test_publish_rolls_back_if_interrupted_between_derived_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    paths = {name: memory / name for name in ("preference.json", "soul.json")}
    for key, path in paths.items():
        path.write_text(f"before-{key}", encoding="utf-8")
    before = local_profile_rebuild.capture_profile_files(tmp_path)
    replace = local_profile_rebuild._replace_file

    def interrupted(path: Path, value: bytes) -> None:
        replace(path, value)
        if path == paths["soul.json"] and value == b"new":
            # Fail just after replacing the file, to exercise the edge after
            # the OS write succeeds but before Python returns to the caller.
            raise KeyboardInterrupt

    monkeypatch.setattr(local_profile_rebuild, "_replace_file", interrupted)
    with pytest.raises(KeyboardInterrupt):
        local_profile_rebuild.publish_profile_rebuild(
            tmp_path, before, {"preference.json": b"new", "soul.json": b"new"}
        )
    assert local_profile_rebuild.capture_profile_files(tmp_path) == before


def test_v1_profile_can_keep_its_results_and_review_new_evidence_rules(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    profile = memory / "soul.json"
    profile.write_text("{}", encoding="utf-8")
    old = {
        "analysis_rules_version": 1,
        "dismissed_upgrade_version": 1,
        "last_full_build": {"version": 1, "mode": "guided", "events": 50},
    }
    (memory / RULES_FILENAME).write_text(json.dumps(old), encoding="utf-8")
    notice = analysis_rules_notice(tmp_path, include_current=False)
    assert "v1，当前 v2" in notice
    assert "点踩" in notice and "撤销" in notice and "界面操作" in notice
    assert load_analysis_rules(tmp_path) == old
    partial = updated_analysis_rules(old, mode="local", events=7, source="bilibili")
    assert partial["last_scoped_rebuild"]["version"] == 2
    assert partial["analysis_rules_version"] == 1
    assert partial["last_full_build"] == old["last_full_build"]
    local_profile_rebuild.dismiss_profile_rules_notice(tmp_path)
    assert not analysis_rules_notice(tmp_path, include_current=False)
    assert analysis_rules_notice(tmp_path, include_current=True) == notice
    assert load_analysis_rules(tmp_path) == {**old, "dismissed_upgrade_version": 2}
    assert profile.read_text(encoding="utf-8") == "{}"


def test_rules_version_is_separate_and_future_is_not_overwritten(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    assert "旧画像未记录版本" in analysis_rules_notice(tmp_path, include_current=False)
    assert "继续用旧画像" in analysis_rules_notice(tmp_path, include_current=False)
    local_profile_rebuild.write_guided_analysis_rules(tmp_path, events=9)
    rules = load_analysis_rules(tmp_path)
    assert rules["analysis_rules_version"] == 2
    assert rules["last_full_build"]["mode"] == "guided"
    assert analysis_rules_notice(tmp_path, include_current=False) == ""
    assert "当前" in analysis_rules_notice(tmp_path, include_current=True)
    (memory / RULES_FILENAME).write_text('{"analysis_rules_version": 4}', encoding="utf-8")
    with pytest.raises(ValueError, match="降级"):
        updated_analysis_rules(load_analysis_rules(tmp_path), mode="local", events=2)
    assert "高于本应用" in analysis_rules_notice(tmp_path, include_current=False)


def test_abrupt_process_exit_recovers_on_next_guarded_startup(tmp_path: Path) -> None:
    data = setup_project(tmp_path, "http://127.0.0.1:8/v1")
    before = local_profile_rebuild.capture_profile_files(data)
    src = Path(__file__).resolve().parents[1] / "src"
    env = {
        **os.environ,
        "OPENBILICLAW_PROJECT_ROOT": str(tmp_path),
        "PYTHONPATH": str(src),
    }
    interrupted = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os
from pathlib import Path
from openbiliclaw.config import load_config
from openbiliclaw.soul import local_profile_rebuild as rebuild
original = rebuild._replace_file
def abruptly_exit(path: Path, payload: bytes):
    original(path, payload)
    if path.name == "soul.json" and payload == b"new":
        os._exit(71)
rebuild._replace_file = abruptly_exit
data = load_config().data_path
rebuild.publish_profile_rebuild(
    data, rebuild.capture_profile_files(data), {"preference.json": b"new", "soul.json": b"new"}
)
""",
        ],
        env=env,
        timeout=25,
    )
    assert interrupted.returncode == 71
    assert local_profile_rebuild.has_pending_profile_rebuild(data)
    preview = cli(tmp_path, "--source", "bilibili")
    assert preview.returncode == 1
    assert "上次重算尚未恢复" in preview.stdout
    assert (data / "memory" / "soul.json").read_bytes() == b"new"
    # Recovery runs under the same guard called by openbiliclaw start, prior
    # to opening the server database or building model clients.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from openbiliclaw.cli import _acquire_server_migration_guard; "
            "_acquire_server_migration_guard().release()",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "已恢复" in result.stdout
    assert local_profile_rebuild.capture_profile_files(data) == before
    assert not local_profile_rebuild.has_pending_profile_rebuild(data)


def test_recovery_conflict_does_not_overwrite_newer_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    path = memory / "soul.json"
    path.write_bytes(b"first")
    before = local_profile_rebuild.capture_profile_files(tmp_path)
    replace = local_profile_rebuild._replace_file

    def conflicted(path_to_write: Path, content: bytes) -> None:
        replace(path_to_write, content)
        if path_to_write == path and content == b"rebuild":
            path.write_bytes(b"other writer")
            raise OSError("write interrupted")

    monkeypatch.setattr(local_profile_rebuild, "_replace_file", conflicted)
    with pytest.raises(RuntimeError, match="外部修改"):
        local_profile_rebuild.publish_profile_rebuild(tmp_path, before, {"soul.json": b"rebuild"})
    assert path.read_bytes() == b"other writer"
    assert local_profile_rebuild.has_pending_profile_rebuild(tmp_path)


def test_dismiss_current_rule_notice_keeps_old_version_and_never_calls_model(
    tmp_path: Path,
) -> None:
    with model_fixture() as (url, calls):
        data = setup_project(tmp_path, url)
        before = local_profile_rebuild.capture_profile_files(data)
        result = cli(tmp_path, "--skip-upgrade")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "跳过" in result.stdout
        assert calls == []
        after = local_profile_rebuild.capture_profile_files(data)
        assert {k: v for k, v in after.items() if k != RULES_FILENAME} == {
            k: v for k, v in before.items() if k != RULES_FILENAME
        }
        assert load_analysis_rules(data) == {"dismissed_upgrade_version": 2}
        assert not analysis_rules_notice(data, include_current=False)
        # Manual preflight still explains which rule version would be used.
        assert "旧画像未记录版本" in analysis_rules_notice(data, include_current=True)


def test_stage_deadline_cancels_actual_loopback_request_before_publish(tmp_path: Path) -> None:
    with model_fixture(profile_delay=3.0) as (url, calls):
        data = setup_project(tmp_path, url)
        before = local_profile_rebuild.capture_profile_files(data)
        result = cli(
            tmp_path,
            "--source",
            "bilibili",
            "--apply",
            "--no-analyze",
            "--stage-timeout",
            "1",
            preload_chat_resource=True,
        )
        assert result.returncode == 1
        assert "模型阶段超过等待时间" in result.stdout
        assert calls == ["profile"]
        assert local_profile_rebuild.capture_profile_files(data) == before
        assert not local_profile_rebuild.has_pending_profile_rebuild(data)


def test_full_rebuild_stamps_rules_only_after_success(tmp_path: Path) -> None:
    with model_fixture() as (url, calls):
        data = setup_project(tmp_path, url)
        result = cli(tmp_path, "--apply")
        assert result.returncode == 0, result.stdout + result.stderr
        assert sorted(calls) == ["old preference", "profile", "recent preference"]
        rules = load_analysis_rules(data)
        assert rules["analysis_rules_version"] == 2
        assert rules["last_full_build"] == {
            "version": 2,
            "mode": "local",
            "events": 3,
            "source": "",
        }
        assert not analysis_rules_notice(data, include_current=False)
