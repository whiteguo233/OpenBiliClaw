"""Run the real CLI against isolated SQLite and a loopback model fixture."""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
from openbiliclaw.storage.database import Database
from openbiliclaw.storage.migration import acquire_migration_runtime_guard

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def model_fixture(*, fail_build: bool = False) -> Iterator[tuple[str, list[str]]]:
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
            self.wfile.write(payload)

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


def cli(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    src = Path(__file__).resolve().parents[1] / "src"
    return subprocess.run(
        [sys.executable, "-m", "openbiliclaw.cli", "rebuild-profile", *args],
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

        result = cli(tmp_path, "--source", "bilibili", "--apply")
        assert result.returncode == 0, result.stdout + result.stderr
        assert sorted(calls) == ["old preference", "profile", "recent preference"]
        memory = data / "memory"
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
