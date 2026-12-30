"""API tests for the true-streaming agent chat endpoint (M2).

``POST /api/chat/agent/stream`` consumes ``AgentLoop.run`` and forwards one
SSE event per ``AgentEvent``; durable turns persist the loop's events into
``payload.agent_events`` for history replay. The legacy fake-streaming
``/api/chat/stream`` path must stay untouched.
"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from openbiliclaw.agent.loop import AgentEvent
from openbiliclaw.api import app as app_module
from openbiliclaw.api.app import create_app
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


pytestmark = pytest.mark.usefixtures("isolated_api_runtime")


class FakeAgentDialogue:
    """Dialogue double streaming a scripted sequence of agent events."""

    def __init__(self, script: list[AgentEvent | Exception]) -> None:
        self._script = script
        self.agent_calls: list[dict[str, Any]] = []
        self.legacy_calls: list[str] = []

    async def stream_agent_reply(
        self,
        agent_loop: Any,
        message: str,
        *,
        session: str = "",
        scope: str = "chat",
        turn_id: str = "",
        session_id: str = "",
        skill: Any = None,
        tools: Any = None,
        skill_switch_guide: str = "",
        persona_id: str = "natural",
    ) -> Any:
        self.agent_calls.append(
            {
                "agent_loop": agent_loop,
                "message": message,
                "session": session,
                "scope": scope,
                "turn_id": turn_id,
                "session_id": session_id,
                "skill": skill,
                "tools": tools,
                "skill_switch_guide": skill_switch_guide,
                "persona_id": persona_id,
            }
        )
        for item in self._script:
            if isinstance(item, Exception):
                raise item
            yield item

    async def respond(self, message: str, **kwargs: Any) -> str:
        del kwargs
        self.legacy_calls.append(message)
        return "legacy 单跳回复"


def _database(tmp_path: Path) -> Database:
    database = Database(tmp_path / "openbiliclaw.db")
    database.initialize()
    return database


def _parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in body.split("\n\n"):
        block = block.strip()
        # A slow agent can send heartbeat comments between any two events.
        # Invalid or absent JSON on real event frames must still fail.
        if not block or all(line.startswith(":") for line in block.splitlines()):
            continue
        event = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        events.append((event, json.loads(data)))
    return events


def _multi_hop_script() -> list[AgentEvent]:
    return [
        AgentEvent(type="thinking", step=1, text="我先看看你的订阅"),
        AgentEvent(
            type="tool_call",
            step=1,
            tool_name="list_sources",
            arguments={},
            summary="list_sources()",
        ),
        AgentEvent(type="tool_result", step=1, tool_name="list_sources", text="当前没有订阅"),
        AgentEvent(type="final", step=2, text="你还没有订阅任何内容源。"),
    ]


def _app(tmp_path: Path, dialogue: FakeAgentDialogue) -> Any:
    database = _database(tmp_path)
    app = create_app(
        memory_manager=object(),
        database=database,
        soul_engine=object(),
        dialogue=dialogue,
    )
    app.state.runtime_context.agent_loop = object()
    return app


@pytest.mark.parametrize("recover", [True, False])
@pytest.mark.parametrize("wrapped", [False, True])
async def test_silent_sponsored_failure_retries_durably_with_a_bound(
    tmp_path: Path, recover: bool, wrapped: bool
) -> None:
    from openbiliclaw.api.app import ChatTurnIn
    from openbiliclaw.llm.base import LLMProviderError
    from openbiliclaw.llm.service import LLMProviderExecutionError
    from openbiliclaw.llm.sponsored_errors import SponsoredUnavailableError

    failure: Exception = SponsoredUnavailableError("sponsored first output timed out")
    if wrapped:
        adapter_error = LLMProviderError("free provider unavailable")
        adapter_error.__cause__ = failure
        failure = LLMProviderExecutionError("All providers failed")
        failure.__cause__ = adapter_error

    class FlakyDialogue(FakeAgentDialogue):
        async def stream_agent_reply(self, *args: Any, **kwargs: Any) -> Any:
            self._script = (
                [AgentEvent(type="final", step=1, text="已恢复")]
                if recover and self.agent_calls
                else [failure]
            )
            async for event in super().stream_agent_reply(*args, **kwargs):
                yield event

    dialogue = FlakyDialogue([])
    app = _app(tmp_path, dialogue)
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if "POST" in getattr(route, "methods", ())
    }
    scheduler = app.state.chat_reply_scheduler
    scheduler.retry_base_seconds = 0.01
    payload = ChatTurnIn(turn_id="silent", message="你好", streaming=True)
    try:
        await endpoints["/api/chat/turns"](payload)
        response = await endpoints["/api/chat/agent/stream"](payload)
        frames = [frame async for frame in response.body_iterator]
        assert '"retrying": true' in "".join(frames)
        await scheduler.wait_idle(timeout=2)
        row = app.state.runtime_context.database.get_chat_turn("silent")
        assert row["status"] == ("completed" if recover else "failed")
        assert len(dialogue.agent_calls) == (2 if recover else 3)
    finally:
        await scheduler.close()


@pytest.mark.parametrize("case", ["auth", "partial", "tool", "restart"])
@pytest.mark.parametrize("wrapped", [False, True])
async def test_durable_free_failure_never_replays_started_work(
    tmp_path: Path, case: str, wrapped: bool
) -> None:
    from openbiliclaw.api.app import ChatTurnIn
    from openbiliclaw.llm.base import LLMProviderError
    from openbiliclaw.llm.service import LLMProviderExecutionError
    from openbiliclaw.llm.sponsored_errors import SponsoredAuthError, SponsoredUnavailableError

    script: list[AgentEvent | Exception] = []
    if case == "partial":
        script.append(AgentEvent(type="delta", step=1, text="已经输出"))
    if case == "tool":
        script.append(AgentEvent(type="tool_call", step=1, tool_name="set_preference"))
    failure: Exception = (
        SponsoredAuthError("expired") if case == "auth" else SponsoredUnavailableError()
    )
    if wrapped:
        adapter_error = LLMProviderError("free provider unavailable")
        adapter_error.__cause__ = failure
        failure = LLMProviderExecutionError("All providers failed")
        failure.__cause__ = adapter_error
    script.append(failure)
    dialogue = FakeAgentDialogue(script)
    app = _app(tmp_path, dialogue)
    scheduler = app.state.chat_reply_scheduler
    scheduler.retry_base_seconds = 0.01
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if "POST" in getattr(route, "methods", ())
    }
    try:
        await endpoints["/api/chat/turns"](ChatTurnIn(turn_id=case, message="你好", streaming=True))
        if case == "restart":
            app.state.runtime_context.database.store_chat_turn_agent_events(
                case, events=[{"type": "tool_call", "tool_name": "set_preference"}]
            )
        scheduler.schedule(case)
        await scheduler.wait_idle(timeout=0.4)
        row = app.state.runtime_context.database.get_chat_turn(case)
        assert row["status"] == "failed"
        assert len(dialogue.agent_calls) == (0 if case == "restart" else 1)
    finally:
        await scheduler.close()


def test_agent_stream_multi_hop_events_and_turn_persisted(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue(_multi_hop_script())
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        created = client.post(
            "/api/chat/turns",
            json={
                "turn_id": "agent-turn-1",
                "session": "desktop",
                "scope": "chat",
                "message": "我订阅了什么？",
                "streaming": True,
            },
        )
        assert created.status_code == 200
        assert created.json()["status"] == "pending"

        response = client.post(
            "/api/chat/agent/stream",
            json={
                "turn_id": "agent-turn-1",
                "session": "desktop",
                "message": "我订阅了什么？",
            },
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == [
        "thinking",
        "tool_call",
        "tool_result",
        "final",
        "done",
    ]
    assert events[1][1]["tool_name"] == "list_sources"
    assert events[1][1]["summary"] == "list_sources()"
    assert events[2][1]["ok"] is True
    assert events[3][1]["text"] == "你还没有订阅任何内容源。"
    done = events[4][1]
    assert done["reply"] == "你还没有订阅任何内容源。"
    assert done["turn_id"] == "agent-turn-1"
    assert done["skill"] == "taste-companion"

    # The loop ran under the dialogue lease with the turn context threaded.
    assert len(dialogue.agent_calls) == 1
    call = dialogue.agent_calls[0]
    assert call["turn_id"] == "agent-turn-1"
    assert call["scope"] == "chat"
    assert call["message"] == "我订阅了什么？"

    # Durable completion + persisted event stream for history replay.
    row = app.state.runtime_context.database.get_chat_turn("agent-turn-1")
    assert row is not None
    assert row["status"] == "completed"
    assert row["reply"] == "你还没有订阅任何内容源。"
    persisted = row["payload"]["agent_events"]
    assert [event["type"] for event in persisted] == [
        "thinking",
        "tool_call",
        "tool_result",
        "final",
    ]
    assert persisted[1]["tool_name"] == "list_sources"


def test_agent_stream_step_limit_reached_then_final(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue(
        [
            AgentEvent(
                type="step_limit_reached",
                step=64,
                text="已达到本次任务的步数上限（64 跳）。",
            ),
            AgentEvent(type="final", step=64, text="目前进展如下……"),
        ]
    )
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        response = client.post(
            "/api/chat/agent/stream",
            json={"turn_id": "", "message": "整理一下我的观看历史"},
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["step_limit_reached", "final", "done"]
    assert events[0][1]["step"] == 64
    assert events[2][1]["reply"] == "目前进展如下……"


def test_agent_stream_llm_error_maps_to_error_event_and_fails_turn(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue(
        [
            AgentEvent(type="thinking", step=1, text="我先试试"),
            RuntimeError("provider exploded"),
        ]
    )
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        client.post(
            "/api/chat/turns",
            json={
                "turn_id": "agent-turn-err",
                "session": "popup",
                "message": "你好",
                "streaming": True,
            },
        )
        response = client.post(
            "/api/chat/agent/stream",
            json={"turn_id": "agent-turn-err", "message": "你好"},
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["thinking", "error"]
    assert events[1][1]["error"]

    row = app.state.runtime_context.database.get_chat_turn("agent-turn-err")
    assert row["status"] == "failed"
    assert row["error"] == events[1][1]["error"]
    # Partial events up to the failure are persisted for replay/audit.
    persisted = row["payload"]["agent_events"]
    assert [event["type"] for event in persisted] == ["thinking"]


def test_agent_stream_without_turn_id_is_ephemeral(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", step=1, text="你好呀")])
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        response = client.post(
            "/api/chat/agent/stream",
            json={"message": "你好"},
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["final", "done"]
    assert events[1][1]["turn_id"] == ""
    assert dialogue.agent_calls[0]["scope"] == "chat"


def test_agent_stream_disabled_by_config(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", step=1, text="不应到达")])
    app = _app(tmp_path, dialogue)
    app.state.runtime_context.config = SimpleNamespace(agent=SimpleNamespace(loop_enabled=False))

    with TestClient(app) as client:
        response = client.post(
            "/api/chat/agent/stream",
            json={"message": "你好"},
        )

    assert response.status_code == 503
    assert dialogue.agent_calls == []


def test_agent_stream_unavailable_without_loop(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", step=1, text="不应到达")])
    app = _app(tmp_path, dialogue)
    app.state.runtime_context.agent_loop = None

    with TestClient(app) as client:
        response = client.post(
            "/api/chat/agent/stream",
            json={"message": "你好"},
        )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["error"]


def test_legacy_chat_endpoints_unaffected(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([])
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        legacy = client.post("/api/chat", json={"message": "你好"})
        assert legacy.status_code == 200
        assert legacy.json() == {"reply": "legacy 单跳回复"}

        legacy_stream = client.post("/api/chat/stream", json={"message": "你好"})
        assert legacy_stream.status_code == 200
        events = _parse_sse(legacy_stream.text)
        assert events[0][0] == "phase"
        assert events[-1] == ("done", {"reply": "legacy 单跳回复"})

    assert dialogue.agent_calls == []
    assert dialogue.legacy_calls == ["你好", "你好"]


def test_streaming_turn_persists_agent_markers(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", step=1, text="hi")])
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        client.post(
            "/api/chat/turns",
            json={
                "turn_id": "marked-turn",
                "session": "desktop",
                "message": "你好",
                "streaming": True,
                "skill": "system-steward",
            },
        )
        client.post(
            "/api/chat/turns",
            json={"turn_id": "plain-turn", "session": "desktop", "message": "在吗"},
        )

    database = app.state.runtime_context.database
    marked = database.get_chat_turn("marked-turn")
    assert marked is not None
    assert marked["payload"]["agent_stream"] is True
    assert marked["payload"]["agent_skill"] == "system-steward"
    plain = database.get_chat_turn("plain-turn")
    assert plain is not None
    assert "agent_stream" not in plain["payload"]


def test_agent_stream_lease_timeout_errors_and_fallback_completes_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Hot reload holds the lane: the stream errors fast, the durable
    fallback later re-runs the agent loop and persists ``agent_events``."""
    monkeypatch.setattr(app_module, "_AGENT_STREAM_LEASE_TIMEOUT_SECONDS", 0.05)
    dialogue = FakeAgentDialogue(_multi_hop_script())
    app = _app(tmp_path, dialogue)
    coordinator = app.state.dialogue_execution_coordinator

    with TestClient(app) as client:
        created = client.post(
            "/api/chat/turns",
            json={
                "turn_id": "reload-turn",
                "session": "desktop",
                "scope": "chat",
                "message": "我订阅了什么？",
                "streaming": True,
            },
        )
        assert created.status_code == 200

        # Pause the lane exactly like the hot-reload handoff does.
        client.portal.call(lambda: coordinator.pause_and_drain(timeout=1.0))
        try:
            response = client.post(
                "/api/chat/agent/stream",
                json={"turn_id": "reload-turn", "session": "desktop", "message": "我订阅了什么？"},
            )
            assert response.status_code == 200
            events = _parse_sse(response.text)
            assert [name for name, _data in events] == ["error"]
            assert "重载配置" in events[0][1]["error"]

            # The loop never ran and the turn was NOT failed: it stays
            # pending for the durable fallback worker (already re-woken).
            row = app.state.runtime_context.database.get_chat_turn("reload-turn")
            assert row is not None
            assert row["status"] == "pending"
            assert dialogue.agent_calls == []
        finally:
            client.portal.call(coordinator.resume)

        # The fallback worker re-runs the agent loop for the streaming turn
        # and persists the full process stream for history replay.
        deadline = time.monotonic() + 5
        row = None
        while time.monotonic() < deadline:
            row = app.state.runtime_context.database.get_chat_turn("reload-turn")
            if row is not None and row["status"] in {"completed", "failed"}:
                break
            time.sleep(0.01)
        assert row is not None
        assert row["status"] == "completed"
        assert row["reply"] == "你还没有订阅任何内容源。"
        persisted = row["payload"]["agent_events"]
        assert [event["type"] for event in persisted] == [
            "thinking",
            "tool_call",
            "tool_result",
            "final",
        ]
        # The fallback path ran the agent loop (not the legacy single hop).
        assert len(dialogue.agent_calls) == 1
        assert dialogue.agent_calls[0]["turn_id"] == "reload-turn"
        assert dialogue.legacy_calls == []


def test_durable_fallback_reruns_agent_loop_for_orphaned_streaming_turn(
    tmp_path: Path,
) -> None:
    """A streaming turn whose client disconnected is completed by the
    durable worker through the agent loop, with ``agent_events`` persisted."""
    dialogue = FakeAgentDialogue(_multi_hop_script())
    app = _app(tmp_path, dialogue)

    with TestClient(app) as client:
        created = client.post(
            "/api/chat/turns",
            json={
                "turn_id": "orphan-turn",
                "session": "desktop",
                "scope": "chat",
                "message": "我订阅了什么？",
                "streaming": True,
            },
        )
        assert created.status_code == 200
        assert created.json()["status"] == "pending"

        # The stream was never consumed (client died). A non-streaming
        # retry of the same turn wakes the durable reply worker.
        retry = client.post(
            "/api/chat/turns",
            json={
                "turn_id": "orphan-turn",
                "session": "desktop",
                "scope": "chat",
                "message": "我订阅了什么？",
            },
        )
        assert retry.status_code == 200

        deadline = time.monotonic() + 5
        row = None
        while time.monotonic() < deadline:
            row = app.state.runtime_context.database.get_chat_turn("orphan-turn")
            if row is not None and row["status"] in {"completed", "failed"}:
                break
            time.sleep(0.01)
        assert row is not None
        assert row["status"] == "completed"
        assert row["reply"] == "你还没有订阅任何内容源。"
        persisted = row["payload"]["agent_events"]
        assert [event["type"] for event in persisted] == [
            "thinking",
            "tool_call",
            "tool_result",
            "final",
        ]
        assert len(dialogue.agent_calls) == 1
        assert dialogue.legacy_calls == []


class SlowAgentDialogue(FakeAgentDialogue):
    """Dialogue double with a silent gap between two agent events."""

    def __init__(self, gap_seconds: float) -> None:
        super().__init__([])
        self._gap_seconds = gap_seconds

    async def stream_agent_reply(self, *args: Any, **kwargs: Any) -> Any:
        self.agent_calls.append({"args": args, "kwargs": kwargs})
        yield AgentEvent(type="thinking", step=1, text="先想想")
        await asyncio.sleep(self._gap_seconds)
        yield AgentEvent(type="final", step=2, text="想好了")


def test_agent_stream_emits_heartbeat_during_silent_gap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silence longer than the heartbeat interval yields ``: ping`` comments.

    The real events must still arrive intact around the heartbeat lines.
    """
    monkeypatch.setattr(app_module, "_SSE_HEARTBEAT_INTERVAL_SECONDS", 0.05)
    dialogue = SlowAgentDialogue(gap_seconds=0.3)
    app = _app(tmp_path, dialogue)
    payload = {"turn_id": "slow-turn", "message": "你好", "streaming": True}

    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=payload).status_code == 200
        response = client.post("/api/chat/agent/stream", json=payload)
        replay = client.post("/api/chat/agent/stream", json=payload)

    assert response.status_code == 200
    assert ": ping" in response.text
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["thinking", "final", "done"]
    assert events[2][1]["reply"] == "想好了"
    assert replay.status_code == 200
    assert _parse_sse(replay.text) == events
    assert len(dialogue.agent_calls) == 1


def test_chat_agent_ping_endpoint_streams_numbered_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``GET /api/chat/agent/ping`` is a stateless SSE liveness probe."""
    monkeypatch.setattr(app_module, "_SSE_PING_INTERVAL_SECONDS", 0.01)
    app = _app(tmp_path, FakeAgentDialogue([]))

    with TestClient(app) as client:
        response = client.get("/api/chat/agent/ping")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(response.text)
    assert [event for event, _data in events] == ["ping"] * app_module._SSE_PING_EVENT_COUNT
    assert [data["seq"] for _event, data in events] == list(
        range(1, app_module._SSE_PING_EVENT_COUNT + 1)
    )


def test_agent_stream_retry_replays_completed_turn_without_reexecuting(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue(_multi_hop_script())
    app = _app(tmp_path, dialogue)
    payload = {"turn_id": "retry-turn", "message": "我订阅了什么？", "streaming": True}
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=payload).status_code == 200
        first = client.post("/api/chat/agent/stream", json=payload)
        second = client.post("/api/chat/agent/stream", json=payload)
    assert _parse_sse(second.text) == _parse_sse(first.text)
    assert len(dialogue.agent_calls) == 1


def test_agent_stream_rejects_unknown_or_conflicting_turn_identity(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue(_multi_hop_script())
    app = _app(tmp_path, dialogue)
    with TestClient(app) as client:
        missing = client.post(
            "/api/chat/agent/stream", json={"turn_id": "missing", "message": "你好"}
        )
        assert missing.status_code == 404
        client.post(
            "/api/chat/turns",
            json={"turn_id": "identity-turn", "message": "原始问题", "streaming": True},
        )
        conflict = client.post(
            "/api/chat/agent/stream",
            json={"turn_id": "identity-turn", "message": "另一个问题"},
        )
        assert conflict.status_code == 409
    assert dialogue.agent_calls == []


def test_agent_stream_uses_durable_skill_when_retry_omits_it(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", text="好的")])
    app = _app(tmp_path, dialogue)
    with TestClient(app) as client:
        client.post(
            "/api/chat/turns",
            json={
                "turn_id": "skill-turn",
                "message": "你好",
                "streaming": True,
                "skill": "system-steward",
            },
        )
        response = client.post(
            "/api/chat/agent/stream", json={"turn_id": "skill-turn", "message": "你好"}
        )
    assert _parse_sse(response.text)[-1][1]["skill"] == "system-steward"
    assert dialogue.agent_calls[0]["skill"].name == "system-steward"


def test_agent_persona_is_frozen_for_stream_and_retry_without_changing_skill(
    tmp_path: Path,
) -> None:
    from openbiliclaw.agent.tools import Tool, ToolRegistry

    dialogue = FakeAgentDialogue([AgentEvent(type="final", text="好的")])
    app = _app(tmp_path, dialogue)
    app.state.runtime_context.agent_tool_registry = ToolRegistry(
        [
            Tool(name="get_profile", description="读画像", handler=lambda _: ""),
            Tool(name="update_config", description="修改配置", handler=lambda _: ""),
        ]
    )
    payload = {
        "turn_id": "styled-turn",
        "message": "你好",
        "streaming": True,
        "session_id": "styled",
    }
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/chat/sessions",
                json={
                    "session_id": "styled",
                    "metadata": {"persona": "warm"},
                },
            ).status_code
            == 200
        )
        first = client.post("/api/chat/turns", json=payload)
        assert first.json()["payload"]["agent_persona"] == "warm"
        assert (
            client.patch("/api/chat/sessions/styled", json={"persona": "concise"}).status_code
            == 200
        )
        # POST retry reuses the accepted turn rather than re-freezing the style.
        assert (
            client.post("/api/chat/turns", json=payload).json()["payload"]["agent_persona"]
            == "warm"
        )
        streamed = client.post("/api/chat/agent/stream", json=payload)
        assert _parse_sse(streamed.text)[-1][0] == "done"
        replayed = client.post("/api/chat/agent/stream", json=payload)
        assert _parse_sse(replayed.text) == _parse_sse(streamed.text)
        assert len(dialogue.agent_calls) == 1
        first_call = dialogue.agent_calls[0]
        assert first_call["persona_id"] == "warm"
        assert first_call["skill"].name == "taste-companion"
        # Ephemeral sends snapshot the currently selected style instead.
        client.post("/api/chat/agent/stream", json={"session_id": "styled", "message": "谢谢"})
        assert dialogue.agent_calls[-1]["persona_id"] == "concise"
        assert dialogue.agent_calls[-1]["skill"] == first_call["skill"]
        assert dialogue.agent_calls[-1]["tools"].names == first_call["tools"].names
        assert "update_config" not in first_call["tools"].names
        next_turn = client.post("/api/chat/turns", json={**payload, "turn_id": "next-turn"})
        assert next_turn.json()["payload"]["agent_persona"] == "concise"


def test_agent_worker_recovery_uses_persisted_persona_after_restart(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", text="恢复完成")])
    app = _app(tmp_path, dialogue)
    payload = {"turn_id": "orphan-style", "message": "你好", "streaming": True}
    with TestClient(app) as client:
        client.patch("/api/chat/sessions/default", json={"persona": "analytical"})
        created = client.post("/api/chat/turns", json=payload)
        assert created.json()["payload"]["agent_persona"] == "analytical"
        client.patch("/api/chat/sessions/default", json={"persona": "playful"})
    assert dialogue.agent_calls == []
    recovered_dialogue = FakeAgentDialogue([AgentEvent(type="final", text="恢复完成")])
    recovered_app = _app(tmp_path, recovered_dialogue)
    with TestClient(recovered_app) as client:
        assert (
            client.post("/api/chat/turns", json={**payload, "streaming": False}).status_code == 200
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            row = recovered_app.state.runtime_context.database.get_chat_turn("orphan-style")
            if row["status"] != "pending":
                break
            time.sleep(0.01)
        assert row["status"] == "completed"
        assert row["payload"]["agent_persona"] == "analytical"
    assert len(recovered_dialogue.agent_calls) == 1
    assert recovered_dialogue.agent_calls[0]["persona_id"] == "analytical"
    assert recovered_dialogue.legacy_calls == []


def test_old_turn_uses_natural_and_clients_cannot_forge_persona(tmp_path: Path) -> None:
    dialogue = FakeAgentDialogue([AgentEvent(type="final", text="好的")])
    app = _app(tmp_path, dialogue)
    database = app.state.runtime_context.database
    database.create_chat_turn(turn_id="old-style", message="旧消息", payload={"agent_stream": True})
    with TestClient(app) as client:
        client.patch("/api/chat/sessions/default", json={"persona": "warm"})
        client.post("/api/chat/agent/stream", json={"turn_id": "old-style", "message": "旧消息"})
        assert dialogue.agent_calls[0]["persona_id"] == "natural"
        for endpoint in ("/api/chat/turns", "/api/chat/agent/stream"):
            forged = client.post(
                endpoint,
                json={
                    "turn_id": "forged-style",
                    "message": "你好",
                    "streaming": True,
                    "payload": {"agent_persona": "warm"},
                },
            )
            assert forged.status_code == 422
        assert database.get_chat_turn("forged-style") is None
        assert len(dialogue.agent_calls) == 1
        legacy = client.post("/api/chat/turns", json={"message": "旧入口"}).json()
        assert "agent_persona" not in legacy["payload"]
        scoped = client.post(
            "/api/chat/turns",
            json={
                "message": "非普通聊天",
                "scope": "probe",
                "subject_id": "test",
                "streaming": True,
            },
        ).json()
        assert "agent_persona" not in scoped["payload"]


async def test_agent_stream_disconnect_keeps_single_execution_running(tmp_path: Path) -> None:
    from openbiliclaw.api.app import ChatTurnIn

    dialogue = SlowAgentDialogue(gap_seconds=0.05)
    app = _app(tmp_path, dialogue)
    endpoints = {
        getattr(route, "path", ""): route.endpoint
        for route in app.routes
        if "POST" in getattr(route, "methods", ())
    }
    payload = ChatTurnIn(turn_id="disconnect-turn", message="你好", streaming=True)
    await endpoints["/api/chat/turns"](payload)
    response = await endpoints["/api/chat/agent/stream"](payload)
    iterator = response.body_iterator
    first = await anext(iterator)
    assert "thinking" in first
    await iterator.aclose()
    await asyncio.sleep(0.15)
    row = app.state.runtime_context.database.get_chat_turn("disconnect-turn")
    assert row["status"] == "completed"
    assert row["reply"] == "想好了"
    assert len(dialogue.agent_calls) == 1


async def test_concurrent_agent_streams_execute_durable_turn_once(tmp_path: Path) -> None:
    from openbiliclaw.api.app import ChatTurnIn

    dialogue = SlowAgentDialogue(gap_seconds=0.05)
    app = _app(tmp_path, dialogue)
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if "POST" in getattr(route, "methods", ())
    }
    payload = ChatTurnIn(turn_id="concurrent-turn", message="你好", streaming=True)
    await endpoints["/api/chat/turns"](payload)

    async def consume() -> list[str]:
        response = await endpoints["/api/chat/agent/stream"](payload)
        return [frame async for frame in response.body_iterator]

    first, second = await asyncio.gather(consume(), consume())
    assert first == second
    assert len(dialogue.agent_calls) == 1


def test_streaming_turn_rejects_invalid_skill_before_persisting(tmp_path: Path) -> None:
    app = _app(tmp_path, FakeAgentDialogue([]))
    with TestClient(app) as client:
        response = client.post(
            "/api/chat/turns",
            json={"turn_id": "bad-skill", "message": "你好", "streaming": True, "skill": "missing"},
        )
        assert response.status_code == 422
    assert app.state.runtime_context.database.get_chat_turn("bad-skill") is None


async def test_agent_stream_preserves_approval_result_during_execution(tmp_path: Path) -> None:
    from openbiliclaw.agent.approvals import ApprovalStore
    from openbiliclaw.api.app import ChatTurnIn

    app = _app(tmp_path, SlowAgentDialogue(gap_seconds=0.05))
    endpoints = {
        route.path: route.endpoint
        for route in app.routes
        if "POST" in getattr(route, "methods", ())
    }
    payload = ChatTurnIn(turn_id="approval-stream", message="你好", streaming=True)
    await endpoints["/api/chat/turns"](payload)
    store = ApprovalStore()
    app.state.runtime_context.chat_approval_store = store
    approval = store.submit(
        tool_name="toggle_source",
        arguments={"id": "test-source", "enabled": False},
        summary="关闭来源",
        reason="用户请求",
        impact="来源停用",
        session="popup",
        session_id="default",
        turn_id=payload.turn_id,
    )
    response = await endpoints["/api/chat/agent/stream"](payload)
    iterator = response.body_iterator
    assert "thinking" in await anext(iterator)
    await endpoints["/api/chat/approvals/{approval_id}/reject"](approval.approval_id, None)
    frames = [frame async for frame in iterator]
    assert "done" in frames[-1]
    row = app.state.runtime_context.database.get_chat_turn(payload.turn_id)
    assert [event["type"] for event in row["payload"]["agent_events"]] == [
        "thinking",
        "approval_result",
        "final",
    ]


def test_agent_stream_applies_scoped_success_effects_once(tmp_path: Path) -> None:
    app = _app(tmp_path, FakeAgentDialogue([AgentEvent(type="final", text="谢谢反馈")]))
    updates: list[dict[str, Any]] = []
    app.state.runtime_context.memory_manager = SimpleNamespace(
        load_cognition_updates=lambda: list(updates),
        save_cognition_updates=lambda items: updates.__setitem__(slice(None), items),
    )
    payload = {
        "turn_id": "delight-stream",
        "message": "这个不错",
        "streaming": True,
        "scope": "delight",
        "subject_id": "video-1",
        "subject_title": "安静科普",
    }
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=payload).status_code == 200
        assert client.post("/api/chat/agent/stream", json=payload).status_code == 200
        assert client.post("/api/chat/agent/stream", json=payload).status_code == 200
    assert len(updates) == 1
    assert "安静科普" in updates[0]["summary"]


def test_caption_track_survives_durable_api_replay_without_a_second_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise the real loop, event serialization, SQLite turn and SSE replay."""
    from unittest.mock import AsyncMock

    from openbiliclaw.agent.loop import AgentLoop
    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.sources.captions import CaptionTrack, Cue
    from openbiliclaw.sources.research_documents import Document
    from openbiliclaw.youtube import captions

    url = "https://www.youtube.com/shorts/Y-rmzh0PI3c"
    track = CaptionTrack(tuple(Cue(f"line {i}", i * 1000, i * 1000 + 500) for i in range(500)))
    fetch = AsyncMock(
        return_value=Document(
            "Film",
            track.text,
            "subtitles",
            "YouTube 发布字幕",
            language="en",
            track=track,
            complete=True,
        )
    )
    monkeypatch.setattr(captions, "get_public_captions", fetch)

    class CaptionDialogue(FakeAgentDialogue):
        async def stream_agent_reply(self, agent_loop: Any, message: str, **kwargs: Any) -> Any:
            self.agent_calls.append({"turn_id": kwargs["turn_id"]})
            async for event in agent_loop.run(system_instruction="", user_message=message):
                yield event

    dialogue = CaptionDialogue([])
    app = _app(tmp_path, dialogue)
    app.state.runtime_context.agent_loop = AgentLoop(
        llm=AsyncMock(), tools=build_agent_tool_registry(AgentToolContext())
    )
    payload = {"turn_id": "track-retry", "message": "请给我完整字幕 " + url, "streaming": True}
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=payload).status_code == 200
        first = _parse_sse(client.post("/api/chat/agent/stream", json=payload).text)
        saved = client.get("/api/chat/turns/track-retry").json()
        retry = _parse_sse(client.post("/api/chat/agent/stream", json=payload).text)

    assert saved["status"] == "completed" and saved["reply"] == first[-1][1]["reply"]
    assert retry == first and first[-1][0] == "done"
    assert saved["payload"]["agent_events"] == [e for kind, e in first if kind != "done"]
    [result] = [
        event for kind, event in first if kind == "tool_result" and event.get("caption_track")
    ]
    page = json.loads(result["text"])
    assert (
        page["url"] == url and page["provenance"] == "YouTube 发布字幕" and page["language"] == "en"
    )
    assert page["truncated"] and "line 499" not in result["text"]
    assert result["caption_track"] == {
        "complete": True,
        "cues": [[i * 1000, i * 1000 + 500, f"line {i}"] for i in range(500)],
    }
    assert dialogue.agent_calls == [{"turn_id": "track-retry"}]
    fetch.assert_awaited_once_with("Y-rmzh0PI3c")


def _durable_research(
    tmp_path: Path, question: str, model: Any, registry: Any
) -> tuple[list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    from openbiliclaw.agent.loop import AgentLoop
    from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        session="desktop",
    )
    app = create_app(
        memory_manager=object(),
        database=_database(tmp_path),
        soul_engine=object(),
        dialogue=dialogue,
    )
    app.state.runtime_context.agent_loop = AgentLoop(model, registry, max_steps=12)
    app.state.runtime_context.agent_tool_registry = registry
    payload = {
        "turn_id": "research-qa",
        "message": question,
        "streaming": True,
        "session": "desktop",
    }
    with TestClient(app) as client:
        assert client.post("/api/chat/turns", json=payload).status_code == 200
        first = _parse_sse(client.post("/api/chat/agent/stream", json=payload).text)
        saved = client.get("/api/chat/turns/research-qa").json()
        retry = _parse_sse(client.post("/api/chat/agent/stream", json=payload).text)
    assert saved["status"] == "completed" and saved["reply"] == first[-1][1]["reply"]
    assert first == retry and first[-1][0] == "done"
    return first, saved


@pytest.mark.parametrize("recovers", [False, True])
def test_two_link_brief_requires_citations_in_stream_and_durable_replay(
    tmp_path: Path, recovers: bool
) -> None:
    """Live Qwen omitted both citations with 区别 rather than 对比 in this prompt."""
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse

    a = "https://docs.python.org/3/library/argparse.html"
    b = "https://docs.python.org/3/library/getopt.html"
    question = (
        "只用以下两个公开链接，分别说 Python argparse 和 getopt 的主要用途及一个具体区别。"
        f"分别引用两个原始 URL。{a} {b}"
    )
    reads: list[str] = []
    hops: list[dict[str, Any]] = []
    draft = "无出处的比较草稿"
    answer = f"[argparse]({a}) 定义参数，[getopt]({b}) 解析选项。"

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            hops.append(kwargs)
            return LLMResponse(content=answer if recovers and len(hops) == 2 else draft)

    def read(args: dict[str, str]) -> str:
        reads.append(args["url"])
        return json.dumps(
            {"url": args["url"], "material": "web_text", "content": "synthetic source"}
        )

    model = Model()
    registry = ToolRegistry([Tool("read_content", "", read)])
    first, saved = _durable_research(tmp_path, question, model, registry)
    assert reads == [a, b] and len(hops) == 2 and not hops[-1]["tools"]
    assert a in saved["reply"] and b in saved["reply"]
    assert draft not in json.dumps(first, ensure_ascii=False)
    assert draft not in json.dumps(saved, ensure_ascii=False)
    if recovers:
        assert saved["reply"] == answer
    else:
        assert "引用未通过核对" in saved["reply"]


def test_platform_exclusion_survives_plan_model_calls_and_durable_replay(tmp_path: Path) -> None:
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.agent.tools.web_reading import redirect_allowed
    from openbiliclaw.llm.base import LLMResponse

    denied = "https://github.com/org/a"
    sources = {"reddit": "https://www.reddit.com/r/python/", "v2ex": "https://www.v2ex.com/t/123"}
    searched = []
    reads = []
    reply = f"[甲]({sources['reddit']}) 与 [乙]({sources['v2ex']}) 有各自的用法。"

    def search(args: dict[str, str]) -> str:
        searched.append((args["platform"], args["query"]))
        url = sources.get(args["platform"], denied)
        return json.dumps({"items": [{"url": denied}, {"url": url}]})

    def read(args: dict[str, str]) -> str:
        reads.append(args["url"])
        allowed = redirect_allowed.get()
        assert allowed and not allowed(denied) and allowed(args["url"])
        return json.dumps({"url": args["url"], "material": "body", "content": "synthetic body"})

    class Model:
        calls = iter(
            [
                ("search_platform_content", {"platform": "gh", "query": "Python"}),
                ("read_content", {"url": denied}),
                ("read_webpage", {"url": denied}),
                ("search_web", {"query": "Python"}),
            ]
        )

        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            if request := next(self.calls, None):
                name, args = request
                return LLMResponse(tool_calls=[{"id": name, "name": name, "arguments": args}])
            return LLMResponse(content=reply)

    registry = ToolRegistry(
        [
            Tool("search_platform_content", "", search, source_platforms=("github", *sources)),
            Tool("read_content", "", read),
            Tool("read_webpage", "", read),
            Tool("search_web", "", lambda _: pytest.fail("unrestricted web query")),
        ]
    )
    first, saved = _durable_research(
        tmp_path, "全平台搜索「Python」，排除 GitHub", Model(), registry
    )
    assert searched == [("reddit", "Python"), ("v2ex", "Python")]
    assert sorted(reads) == sorted(sources.values())
    assert len([e for kind, e in first if kind == "tool_result" and not e["ok"]]) == 4
    assert reply in saved["reply"] and denied not in saved["reply"]
    assert redirect_allowed.get() is None


@pytest.mark.parametrize("in_readme,timeout", [(True, False), (False, False), (True, True)])
def test_research_reads_later_evidence_once_before_synthesis_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, in_readme: bool, timeout: bool
) -> None:
    """Real readers with synthetic upstream bodies; only the second README page has the rule."""
    from unittest.mock import AsyncMock

    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.llm.base import LLMResponse

    topic = "https://www.v2ex.com/t/1260844"
    repo = "https://github.com/examplecode/pi-coderef"
    request = (
        "只用下面两个公开链接，分别引用这两个原始 URL。说明 pi-coderef 插入的是什么、"
        f"选中超过 200 行怎么办，以及 Mac 全屏怎么翻页。不要安装或运行。{topic} {repo}"
    )
    post = "插入的是带路径和行号的引用，不是源码。" + "说明。" * 550
    later = "Selections over 200 lines require a second confirmation."
    guide = (
        "Introduction. " * 260
        + "\n"
        + (later if in_readme else "")
        + "\nMac 全屏请使用翻页组合键。"
    )
    get_topic = AsyncMock(return_value={"title": "说明", "content": post})
    get_readme = AsyncMock(return_value=guide)
    ctx = AgentToolContext(
        research_v2ex=SimpleNamespace(get_topic=get_topic),
        research_github=SimpleNamespace(get_public_readme=get_readme),
    )
    monkeypatch.setattr(
        "openbiliclaw.agent.tools.research_tools.fetch_public_webpage",
        lambda *a, **kw: pytest.fail("must not fall back to a separate website"),
    )
    seen = []
    false_claim = "自动调整显示范围"

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            seen.append(kwargs["tools"])
            pages = [json.loads(m["content"]) for m in kwargs["messages"] if m["role"] == "tool"]
            body = "".join(page["content"] for page in pages if page["url"] == repo)
            if timeout:
                raise TimeoutError
            rule = "需二次确认" if later in body else false_claim
            return LLMResponse(
                content=(
                    f"[帖子]({topic}) 插入路径和行号引用，超过 200 行{rule}，"
                    f"Mac 全屏用翻页组合键。[说明]({repo})"
                )
            )

    first, saved = _durable_research(tmp_path, request, Model(), build_agent_tool_registry(ctx))
    get_topic.assert_awaited_once_with("1260844")
    get_readme.assert_awaited_once_with("examplecode", "pi-coderef")
    assert false_claim not in json.dumps([first, saved], ensure_ascii=False)
    assert saved["payload"]["agent_events"] == [e for k, e in first if k != "done"]
    pages = [json.loads(e["text"]) for kind, e in first if kind == "tool_result" and e["ok"]]
    assert [p["url"] for p in pages] == [topic, repo, repo]
    assert pages[1]["next_offset"] == pages[2]["offset"] == len(pages[1]["content"]) == 3000
    assert pages[2]["next_offset"] is None and pages[2]["material"] == "readme"
    assert pages[1]["content"] + pages[2]["content"] == guide
    assert topic in saved["reply"] and repo in saved["reply"]
    if timeout:
        assert seen == [[]]
        assert "模型服务未完成" in saved["reply"] and "需二次确认" not in saved["reply"]
        assert saved["reply"].count(later) == 1
        assert saved["reply"].index(repo) < saved["reply"].index(later)
        assert "原文摘录（仅数值匹配）" in saved["reply"] and "Introduction." not in saved["reply"]
    elif in_readme:
        assert seen == [[]]
        assert "需二次确认" in saved["reply"] and "翻页组合键" in saved["reply"]
    else:
        assert "200" in saved["reply"] and "无法核实" in saved["reply"]


@pytest.mark.parametrize("recovery", ["none", "metadata", "one", "both"])
def test_fixed_link_reads_exhaust_retries_before_deciding_on_inference(
    tmp_path: Path, recovery: str
) -> None:
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse

    a, b = "https://example.org/a", "https://example.org/b"
    question = f"只用下面两个公开链接，分别说明区别并引用原文。{a} {b}"
    reads: list[str] = []
    hops = []

    class OfflineError(Exception):
        retryable = True
        code = "network_error"

    def read(args: dict[str, Any]) -> str:
        url = args["url"]
        reads.append(url)
        if reads.count(url) == 1 or recovery == "none" or (recovery == "one" and url == b):
            raise OfflineError("internal detail")
        kind = "metadata" if recovery == "metadata" else "body"
        return json.dumps({"url": url, "material": kind, "content": "test evidence"})

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            hops.append(len(reads))
            return LLMResponse(content=f"模型比较 [A]({a}) [B]({b})")

    registry = ToolRegistry(
        [
            Tool("read_content", "", read),
            Tool("search_web", "", lambda _: pytest.fail("no expansion")),
        ]
    )
    first, saved = _durable_research(tmp_path, question, Model(), registry)
    assert reads == [a, b, a, b]
    assert len([e for k, e in first if k == "tool_result"]) == 4
    reply = saved["reply"]
    assert "internal detail" not in reply
    if recovery in {"none", "metadata"}:
        assert hops == []
        assert "2 份指定原文未读到" in reply and "模型比较" not in reply
        assert ("网络连接失败" if recovery == "none" else "仅元数据") in reply
    elif recovery == "one":
        assert hops == [] and "1 份指定原文未读到" in reply
        assert a in reply and "模型比较" not in reply and "第 2 个指定链接" in reply
    else:
        assert hops == [4] and "模型比较" in reply


def test_named_fixed_links_without_spaces_stop_after_two_failed_reads_and_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock, call

    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.llm.base import LLMResponse

    a, b = "https://github.com/octocat/Hello-World", "https://github.com/org/repo"
    question = f"只用以下两个指定的 GitHub 链接，比较两份资料：{a}、{b}。然后说明用途。"
    monkeypatch.setattr(
        "openbiliclaw.agent.tools.research_tools.fetch_public_webpage",
        lambda *a, **kw: pytest.fail("no generic web request"),
    )
    read = AsyncMock(side_effect=ValueError("unreadable"))
    ctx = AgentToolContext(research_github=SimpleNamespace(get_public_readme=read))
    calls = []

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            calls.append(kwargs)
            return LLMResponse(content="不应调用模型")

    first, saved = _durable_research(tmp_path, question, Model(), build_agent_tool_registry(ctx))
    assert read.await_args_list == [call("octocat", "Hello-World"), call("org", "repo")]
    assert calls == [] and "2 份指定原文未读到" in saved["reply"]
    assert [e["arguments"]["url"] for kind, e in first if kind == "tool_call"] == [a, b]
    assert saved["payload"]["agent_events"] == [e for k, e in first if k != "done"]


def test_discovery_reads_exact_repo_before_background_docs_and_replays_without_new_queries(
    tmp_path: Path,
) -> None:
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.sources.research_documents import Document, remember

    target = "https://github.com/examplecode/pi-coderef"
    other = "https://github.com/Gracker/SmartPerfetto"
    list_url = "https://github.com/shaftoe/awesome-pi-coding-agent"
    topic = "https://www.v2ex.com/t/1260844"
    question = (
        "只查 V2EX 和 GitHub，搜索「pi-coderef」，跨平台对比它的用途和 Mac 全屏翻页方式，"
        "分别引用两个原始 URL。读不到就明确说明。"
    )
    queries = []
    reads = []
    documents = {
        target: "Introduction. " * 245 + "Full screen: use arrow keys.",
        other: "Performance analysis. " * 255,
        list_url: "An index of tools.",
        topic: "插入文件引用；全屏用方向键翻页。",
    }

    def search(args: dict[str, Any]) -> str:
        queries.append((args["platform"], args["query"]))
        hits = [other, list_url, target] if args["platform"] == "github" else [topic]
        return json.dumps({"items": [{"url": u, "title": "pi-coderef"} for u in hits]})

    def read(args: dict[str, Any]) -> str:
        url, start = args["url"], args.get("offset", 0)
        reads.append((url, start))
        body = documents[url]
        kind = "body" if url == topic else "readme"
        remember(url, Document("Document", body, kind))
        end = start + args.get("chars", 1500)
        return json.dumps(
            {
                "url": url,
                "material": kind,
                "content": body[start:end],
                "next_offset": end if end < len(body) else None,
            }
        )

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            pages = [json.loads(m["content"]) for m in kwargs["messages"] if m["role"] == "tool"]
            if not any("arrow keys" in p.get("content", "") for p in pages):
                return LLMResponse(content="未找到操作说明")
            return LLMResponse(content=f"全屏用方向键翻页 [说明]({target}) [讨论]({topic})")

    registry = ToolRegistry(
        [
            Tool("search_platform_content", "", search, source_platforms=("github", "v2ex")),
            Tool("read_content", "", read),
            Tool("search_web", "", lambda _: pytest.fail("no query expansion")),
        ]
    )
    first, saved = _durable_research(tmp_path, question, Model(), registry)
    assert sorted(queries) == [("github", "pi-coderef"), ("v2ex", "pi-coderef")]
    assert reads == [(topic, 0), (target, 0), (other, 0), (target, 1500)]
    assert saved["payload"]["agent_events"] == [e for k, e in first if k != "done"]
    assert "方向键翻页" in saved["reply"] and target in saved["reply"] and topic in saved["reply"]


def test_repeated_v2ex_search_uses_one_bounded_feed_pair_in_durable_turn(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock

    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.discovery.inspiration_provider import V2EXPlatformSearchBackend
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.sources.v2ex_client import V2EXClient

    feeds = SimpleNamespace(
        get_latest=AsyncMock(return_value=SimpleNamespace(data=[])),
        get_hot=AsyncMock(return_value=SimpleNamespace(data=[])),
    )
    feeds.search_topics = V2EXClient.search_topics.__get__(feeds)
    tools = build_agent_tool_registry(
        AgentToolContext(research_backends=(V2EXPlatformSearchBackend(feeds),))
    )

    class Model:
        repeated = False

        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            if not self.repeated:
                self.repeated = True
                return LLMResponse(
                    tool_calls=[
                        {
                            "id": "again",
                            "name": "search_platform_content",
                            "arguments": {"query": "pi-coderef", "limit": 3, "platform": "v2ex"},
                        }
                    ]
                )
            return LLMResponse(content="本批无命中")

    first, saved = _durable_research(tmp_path, "只查 V2EX，深度搜索「pi-coderef」", Model(), tools)
    feeds.get_latest.assert_awaited_once()
    feeds.get_hot.assert_awaited_once()
    one, two = [e for kind, e in first if kind == "tool_result"]
    assert one["text"] == two["text"] and "复用本轮结果" in two["summary"]
    assert "最新和热门" in saved["reply"] and "本批未找到匹配" in saved["reply"]


@pytest.mark.parametrize(
    ("prompt", "attempt", "expected"),
    [
        ("只读下面这个链接：{a}", 0, (0,)),
        ("只用下面这两个链接，分别概括：{a} {b}", 1, (0, 1)),
        ("地址只是目录，不要打开任何网页：{a} {b}", 1, ()),
        ("这些链接只是例子，不要读取任何链接：{a} {b}", 1, ()),
        ("These are examples. Do not open any page: {a} {b}", 0, ()),
        ("These are examples; don’t fetch any webpage: {a} {b}", 0, ()),
        ("只读这个链接：{a}。其他网页不要打开。{b}", 1, (0,)),
        ("下面两个链接只读第一个，第二个不要打开。{a} {b}", 1, (0,)),
        ("只读这一个 GitHub 链接：{a}。不要打开这个链接：{b}", 1, (0,)),
        ("只读这个 GitHub 链接：{a}。{b} 不要打开。", 1, (0,)),
        ("只读这个 GitHub 链接：{a}。不要打开其他网页。", 1, (0,)),
        ("Only read this GitHub link: {a}. Do not open any other pages.", 1, (0,)),
        ("只读这个 GitHub 链接：{a}。{b} 只用于说明题目，不是资料来源。", 1, (0,)),
        ("只用下面两条链接：{a} {b}。除此以外，不要打开任何网页。", 2, (0, 1)),
        ("只读下面两个指定链接，排除 GitHub：{a} {c}。", 0, (2,)),
        ("不要联网，仅查本地。这个地址只作为匹配条件：{a}", 0, ()),
        ("只用下面这份项目 README，说明用途。{a}。顺便提到 {b}，不作为来源。", 1, (0,)),
        ("只用下面这份项目 README，核实。{a}。{b} 仅作背景，不要打开。", 1, (0,)),
        ("只读这个链接：{a}。{b} 只是背景，别读。", 1, (0,)),
        ("只读这个链接：{a}。{b} 只作背景，不要打开任何网页。", 0, ()),
        ("只读这个链接：{a}。{b} 仅作背景。不要打开。", 0, ()),
        ("Only read this link: {a}. {b} background only, do not open.", 1, (0,)),
        ("只用这两份项目 README。{a} {b}", 2, (0, 1)),
        ("Only read this GitHub link: {a}. Do not open this other link: {b}.", 1, (0,)),
        ("只读这个 GitHub 链接：{a}。不要打开这个 V2EX 链接：{c}", 2, (0,)),
        ("先别读这个链接：{b}。只读这个 GitHub 链接：{a}", 1, (0,)),
        ("只用以下两个链接。不要阅读原文。{a} {b}", 0, ()),
    ],
)
def test_source_policy_applies_before_ingest_and_at_tool_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
    attempt: int,
    expected: tuple[int, ...],
) -> None:
    import httpx

    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.soul.dialogue import SocraticDialogue
    from openbiliclaw.sources.link_ingest import LinkIngestor

    urls = (
        "https://github.com/qa/alpha",
        "https://github.com/qa/beta",
        "https://www.v2ex.com/t/123",
    )
    opens: list[str] = []

    def mock_fetch(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"explicit source restriction reached eager fetch: {request.url}")

    original_init = SocraticDialogue.__init__

    def inject_ingestor(dialogue, *args, **kwargs) -> None:
        kwargs["link_ingestor"] = LinkIngestor(
            http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(mock_fetch))
        )
        original_init(dialogue, *args, **kwargs)

    monkeypatch.setattr(SocraticDialogue, "__init__", inject_ingestor)

    def read(args):
        if not args.get("scope"):
            opens.append(args["url"])
        return json.dumps({"url": args["url"], "material": "readme", "content": "QA only."})

    class Model:
        def __init__(self) -> None:
            self.first = True

        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            if self.first and kwargs["tools"]:
                self.first = False
                return LLMResponse(
                    tool_calls=[
                        {"id": "try", "name": "read_content", "arguments": {"url": urls[attempt]}}
                    ]
                )
            return LLMResponse(
                content="\n".join(f"[资料]({urls[i]})" for i in expected) or "不读取。"
            )

    _durable_research(
        tmp_path,
        prompt.format(a=urls[0], b=urls[1], c=urls[2]),
        Model(),
        ToolRegistry([Tool("read_content", "", read)]),
    )
    assert set(opens) == {urls[i] for i in expected}


@pytest.mark.parametrize(
    ("left", "right", "draft", "accepted"),
    [
        ("A supports JSON.", "B supports CSV.", "[甲]({a}) 支持 JSON。[乙]({b}) 支持 CSV。", True),
        ("A supports JSON.", "B supports CSV.", "[甲]({a}) 支持 CSV。[乙]({b}) 支持 JSON。", False),
        ("A supports JSON.", "B supports CSV.", "支持 CSV [甲]({a})，支持 JSON [乙]({b})。", False),
        ("A supports JSON.", "B supports CSV.", "支持 JSON [甲]({a})，支持 CSV [乙]({b})。", True),
        (
            "A does not support offline use.",
            "B works offline.",
            "[甲]({a}) 支持离线。\n[乙]({b}) 可离线使用。",
            False,
        ),
        (
            "A does not support offline use.",
            "B works offline.",
            "[甲]({a}) 不支持离线。\n[乙]({b}) 可离线使用。",
            True,
        ),
        (
            "Version 2 supports Linux only.",
            "Version 2 supports Windows only.",
            "[甲]({a}) 两份均支持 Linux。\n[乙]({b}) 一致。",
            False,
        ),
        (
            "Version 2 supports Linux only.",
            "Version 2 supports Windows only.",
            "[甲]({a}) 只支持 Linux。\n[乙]({b}) 只支持 Windows，存在冲突。",
            True,
        ),
        (
            "Version 1 accepted CSV.",
            "Version 2 dropped CSV support.",
            "[甲]({a}) 最新版支持 CSV。\n[乙]({b}) 都支持 CSV。",
            False,
        ),
        (
            "Version 1 accepted CSV.",
            "Version 2 dropped CSV support.",
            "[甲]({a}) v1 支持 CSV。\n[乙]({b}) v2 不再支持 CSV。",
            True,
        ),
        (
            "Version 1 accepted CSV.",
            "Version 2 dropped CSV support.",
            "[甲]({a}) v1 支持 CSV。\n[乙]({b}) v2 不支持 CSV，原文相互矛盾。",
            False,
        ),
        (
            "Import requires review over 200 lines. Export is immediate.",
            "Review is optional.",
            "[甲]({a}) 导出超过 200 行需复核。[乙]({b}) 复核非必选。",
            False,
        ),
        (
            "Import requires review over 200 lines. Export is immediate.",
            "Review is optional.",
            "[甲]({a}) 导入超过 200 行需复核。[乙]({b}) 复核非必选。",
            True,
        ),
        (
            "Files over 200 bytes require review.",
            "Files over 200 lines require review.",
            "[甲]({a}) 超过 200 行需复核。[乙]({b}) 需要复核。",
            False,
        ),
        (
            "Files over 200 lines require review.",
            "No rule.",
            "[甲]({a}) 不超过 200 行需复核。[乙]({b}) 未提及。",
            False,
        ),
        (
            "Export does not require review over 200 lines.",
            "No rule.",
            "[甲]({a}) 导出超过 200 行需要复核。[乙]({b}) 未提及。",
            False,
        ),
        (
            "Export does not require review over 200 lines.",
            "No rule.",
            "[甲]({a}) 导出超过 200 行不需要复核。[乙]({b}) 未提及。",
            True,
        ),
        (
            "A is a parser. See https://example.org/docs/CSV",
            "The project is a library.",
            "[甲]({a}) 支持 CSV。[乙]({b}) 是一个库。",
            False,
        ),
        (
            "Files at most 200 lines are accepted.",
            "No rule.",
            "[甲]({a}) 不超过 200 行可以接受。[乙]({b}) 未提及。",
            True,
        ),
        (
            "Hello World!",
            "B is a tutorial.",
            "[甲]({a}) 项目用于教授代码托管。[乙]({b}) 这是教程。",
            False,
        ),
        ("Hello World!", "B is a tutorial.", "[甲]({a}) 可生成 PDF。[乙]({b}) 这是教程。", False),
        (
            "Hello World!",
            "B is a tutorial.",
            "[甲]({a}) 没有写项目的用途。[乙]({b}) 这是教程。",
            True,
        ),
        (
            "原文明确拒绝此操作。",
            "原文仅供参考。",
            "[甲]({a}) 原句：“原文明确允许此操作。”\n[乙]({b}) 仅供参考。",
            False,
        ),
        (
            "原文明确拒绝此操作。",
            "原文仅供参考。",
            "[甲]({a}) 原句：“原文明确拒绝此操作。”\n[乙]({b}) 仅供参考。",
            True,
        ),
    ],
)
def test_fixed_claim_checked_before_delivery_and_durable_replay(
    tmp_path: Path, left: str, right: str, draft: str, accepted: bool
) -> None:
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse

    a, b = "https://github.com/qa/parser", "https://www.v2ex.com/t/123"
    answer = draft.format(a=a, b=b)
    calls = []
    reads = []
    bodies = {a: left, b: right}

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            calls.append(kwargs["tools"])
            return LLMResponse(content=answer)

    def read(args: dict[str, str]) -> str:
        url = args["url"]
        reads.append(url)
        return json.dumps({"url": url, "material": "body", "content": bodies[url]})

    events, saved = _durable_research(
        tmp_path,
        f"只用下面两个链接，分别核实并引用原文：{a} {b}",
        Model(),
        ToolRegistry([Tool("read_content", "", read)]),
    )
    assert reads == [a, b] and calls == [[]]
    assert saved["payload"]["agent_events"] == [ev for name, ev in events if name != "done"]
    if accepted:
        assert saved["reply"] == answer
    else:
        assert "无法" in saved["reply"]
        assert a in saved["reply"] and b in saved["reply"]
        assert all(item.get("text") != answer for _, item in events)
        assert all(item.get("text") != answer for item in saved["payload"]["agent_events"])
        assert not any(kind == "delta" for kind, _ in events)


@pytest.mark.parametrize("case", ["readme", "manual", "pair", "swapped", "invented_quote"])
def test_fixed_public_readme_vs_manual_evidence(tmp_path: Path, case: str) -> None:
    """Pinned FastAPI 96e1f9f3 excerpts. Titles and instructions are not passages."""
    from openbiliclaw.agent.tools import Tool, ToolRegistry
    from openbiliclaw.llm.base import LLMResponse

    repo = "https://github.com/fastapi/fastapi"
    guide = "https://fastapi.tiangolo.com/deployment/manually/#asgi-servers"
    readme = "FastAPI is a modern, fast (high-performance), web framework for building APIs"
    manual = "FastAPI is an ASGI web framework."
    pages = {repo: readme, guide: manual}
    if case == "readme":
        pages.pop(guide)
    if case == "manual":
        pages.pop(repo)
    answers = {
        "readme": f"README 证实它是 ASGI 框架。[原文]({repo})",
        "manual": f"原文：“{manual}” [手册]({guide})",
        "pair": f"README 未提及 ASGI。[项目]({repo})\n支持该判断的原文：“{manual}” [说明]({guide})",
        "swapped": f"原文确认是 ASGI 框架。[项目]({repo})\n手册没写。[说明]({guide})",
        "invented_quote": (
            f"未提及 ASGI。[项目]({repo})\n原文：“FastAPI never uses ASGI.” [说明]({guide})"
        ),
    }
    reads = []
    calls = []

    class Model:
        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            calls.append(kwargs["tools"])
            return LLMResponse(content=answers[case])

    def read(args: dict[str, str]) -> str:
        url = args["url"]
        reads.append(url)
        return json.dumps(
            {
                "url": url,
                "title": "ASGI",
                "material": "readme" if url == repo else "web_text",
                "content": pages[url],
            }
        )

    events, saved = _durable_research(
        tmp_path,
        "只用下面的链接原文，核实是否为 ASGI 框架。各引原文。" + " ".join(pages),
        Model(),
        ToolRegistry([Tool("read_content", "", read)]),
    )
    assert calls == [[]] and reads == list(pages)
    if case in {"manual", "pair"}:
        assert saved["reply"] == answers[case]
    else:
        assert "无法" in saved["reply"]
        assert all(item.get("text") != answers[case] for _, item in events)
        assert all(item.get("text") != answers[case] for item in saved["payload"]["agent_events"])
        assert not any(name == "delta" for name, _ in events)
    if case == "readme":
        assert "没有找到 ASGI" in saved["reply"]


def test_research_timeout_then_followup_in_same_session_skips_failure_learning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failure receipt is replayable but never competes with the next turn as learning."""
    from unittest.mock import AsyncMock

    from openbiliclaw.agent.loop import AgentLoop
    from openbiliclaw.agent.tools import AgentToolContext, build_agent_tool_registry
    from openbiliclaw.llm.base import LLMResponse
    from openbiliclaw.soul.dialogue import DialogueLearningMode, SocraticDialogue

    repo = "https://github.com/pallets/click"
    readme = AsyncMock(
        return_value="Click is a Python package for building command line interfaces."
    )
    registry = build_agent_tool_registry(
        AgentToolContext(research_github=SimpleNamespace(get_public_readme=readme))
    )

    class Model:
        calls = 0

        async def complete_with_native_tools(self, **kwargs: Any) -> LLMResponse:
            self.calls += 1
            assert kwargs["tools"] == []
            if self.calls == 1:
                raise TimeoutError
            return LLMResponse(content=f"Click 用来构建 Python 命令行界面。[README]({repo})")

    model = Model()
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=model,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        session="desktop",
    )
    learned = []
    monkeypatch.setattr(
        dialogue, "_queue_dialogue_learning", lambda payload, **_: learned.append(payload)
    )
    app = create_app(
        memory_manager=object(),
        database=_database(tmp_path),
        soul_engine=object(),
        dialogue=dialogue,
    )
    app.state.runtime_context.agent_loop = AgentLoop(model, registry, max_steps=10)
    app.state.runtime_context.agent_tool_registry = registry

    with TestClient(app) as client:
        for i in (1, 2):
            body = {
                "turn_id": f"consecutive-research-{i}",
                "message": f"只用以下指定链接，做深度研究；说明 Click 有什么用途并引用原文。{repo}",
                "streaming": True,
                "session": "desktop",
            }
            assert client.post("/api/chat/turns", json=body).status_code == 200
            saved_sse = _parse_sse(client.post("/api/chat/agent/stream", json=body).text)
            saved = client.get(f"/api/chat/turns/{body['turn_id']}").json()
            assert saved["status"] == "completed" and repo in saved["reply"]
            assert saved_sse == _parse_sse(client.post("/api/chat/agent/stream", json=body).text)
            final = next(e for kind, e in saved_sse if kind == "final")
            assert final.get("research_incomplete", False) is (i == 1)
            if i == 1:
                assert "模型服务未完成" in saved["reply"]
                assert not learned
            else:
                assert "构建 Python 命令行界面" in saved["reply"]
                assert len(learned) == 1
        assert model.calls == readme.await_count == 2


@pytest.mark.parametrize("path", ["/api/chat/agent/stream", "/api/chat/stream"])
async def test_cancel_active_chat_round_keeps_checkpoint_and_does_not_replay(
    tmp_path: Path, path: str
) -> None:
    import httpx

    entered = asyncio.Event()
    stopped = asyncio.Event()
    resumed = False

    class Dialogue(FakeAgentDialogue):
        async def stream_agent_reply(self, *args: Any, **kwargs: Any) -> Any:
            if args[1] == "unrelated":
                yield AgentEvent(type="final", text="unrelated completed")
                return
            yield AgentEvent(
                type="tool_result", step=1, tool_name="test", text="confirmed evidence"
            )
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()
            nonlocal resumed
            resumed = True

        async def respond_stream(self, message: str, **kwargs: Any) -> Any:
            if message == "unrelated":
                yield "unrelated completed"
                return
            yield "tentative text"
            entered.set()
            try:
                await asyncio.sleep(60)
            finally:
                stopped.set()
            nonlocal resumed
            resumed = True

    app = _app(tmp_path, Dialogue([]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://127.0.0.1",
    ) as c:
        payload = {"turn_id": "round-stop-test", "message": "read only", "streaming": True}
        response = await c.post("/api/chat/turns", json=payload)
        assert response.status_code == 200, response.text
        turn = response.json()
        stream = asyncio.create_task(c.post(path, json=payload))
        await asyncio.wait_for(entered.wait(), 5)
        assert (
            await c.post("/api/chat/sessions", json={"session_id": "unrelated"})
        ).status_code == 200
        sibling = {
            **payload,
            "turn_id": "other-round",
            "session_id": "unrelated",
            "message": "unrelated",
        }
        assert (await c.post("/api/chat/turns", json=sibling)).status_code == 200
        other_stream = asyncio.create_task(c.post(path, json=sibling))
        uri = "/api/chat/turns/round-stop-test/cancel"
        mismatch = await c.post(uri, json={"session": turn["session"], "session_id": "another"})
        assert mismatch.status_code == 404
        binding = {key: turn[key] for key in ("session", "session_id")}
        for _ in range(2):
            ack = await c.post(uri, json=binding)
            assert ack.status_code == 200
            assert ack.json()["status"] == "cancelled"
        await asyncio.wait_for(stopped.wait(), 5)
        result = await asyncio.wait_for(stream, 5)
        assert ("cancelled", {"status": "cancelled"}) in _parse_sse(result.text)
        assert not resumed
        other = await asyncio.wait_for(other_stream, 5)
        assert any(
            kind == "done" and data.get("reply") == "unrelated completed"
            for kind, data in _parse_sse(other.text)
        )
        late = await c.post(
            "/api/chat/turns/other-round/cancel",
            json={"session": turn["session"], "session_id": "unrelated"},
        )
        assert late.json()["status"] == "completed"
        saved = (await c.get("/api/chat/turns/round-stop-test")).json()
        assert saved["status"] == "cancelled"
        assert not saved["reply"]
        if path.endswith("/agent/stream"):
            assert any(
                e.get("type") == "tool_result" and "confirmed evidence" in e.get("text", "")
                for e in saved["payload"]["agent_events"]
            )
        replay = await c.post(path, json=payload)
        assert ("cancelled", {"status": "cancelled"}) in _parse_sse(replay.text)
