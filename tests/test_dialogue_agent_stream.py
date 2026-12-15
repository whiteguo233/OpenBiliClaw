"""Tests for SocraticDialogue.stream_agent_reply (M2 dialogue-side wiring)."""

from __future__ import annotations

import json
from collections import deque
from datetime import UTC, datetime
from typing import Any

import pytest

from openbiliclaw.agent.loop import AgentEvent, AgentLoop
from openbiliclaw.agent.persona import CHAT_PERSONAS, chat_persona_instruction
from openbiliclaw.agent.skill import load_skill_catalog
from openbiliclaw.agent.tools import Tool, ToolRegistry
from openbiliclaw.llm.base import LLMResponse
from openbiliclaw.llm.service import LLMResponseContentError
from openbiliclaw.soul.dialogue import (
    DialogueLearningMode,
    SocraticDialogue,
)


class FakeAgentLLM:
    """Service-shaped double returning queued LLMResponses."""

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = deque(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete_with_native_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str = "",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
    ) -> LLMResponse:
        self.calls.append(
            {
                "messages": [dict(message) for message in messages],
                "tools": tools,
                "caller": caller,
                "max_tokens": max_tokens,
                "reasoning_effort": reasoning_effort,
            }
        )
        item = self._responses.popleft()
        if isinstance(item, Exception):
            raise item
        return item


class RecordingSettlementQueue:
    """Settlement-queue double capturing learn submissions."""

    def __init__(self) -> None:
        self.submissions: list[tuple[Any, dict[str, object]]] = []

    def submit(self, kind: Any, payload: dict[str, object]) -> object:
        self.submissions.append((kind, payload))
        return object()


def _dialogue(
    service: Any,
    *,
    mode: DialogueLearningMode = DialogueLearningMode.REPLY_ONLY_TEST,
    queue: Any = None,
) -> SocraticDialogue:
    return SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=service,
        session="popup",
        learning_mode=mode,
        settlement_queue=queue,
    )


def _loop(
    responses: list[LLMResponse | Exception],
    *,
    tools: ToolRegistry | None = None,
) -> tuple[AgentLoop, FakeAgentLLM]:
    llm = FakeAgentLLM(responses)
    registry = tools or ToolRegistry(
        [
            Tool(
                name="get_profile",
                description="读取画像",
                handler=lambda _args: "画像：喜欢机械键盘",
            )
        ]
    )
    return AgentLoop(llm, registry), llm


async def _collect(stream: Any) -> list[AgentEvent]:
    return [event async for event in stream]


class TestStreamAgentReply:
    @pytest.mark.parametrize(
        ("skill_name", "scope", "expected"),
        [
            ("taste-companion", "chat", True),
            ("system-steward", "chat", False),
            ("taste-companion", "probe", False),
        ],
    )
    async def test_saved_notes_are_user_context_only_and_follow_role_permissions(
        self, tmp_path, skill_name: str, scope: str, expected: bool
    ) -> None:
        from types import SimpleNamespace

        from openbiliclaw.memory.manager import MemoryManager

        memory_path = tmp_path / "memory"
        memory_path.mkdir()
        (memory_path / "preference.json").write_text(
            json.dumps(
                {
                    "agent_notes": {
                        "test_snack": {"value": "夜宵喜欢清淡粥", "source": "chat_agent"}
                    },
                }
            ),
            encoding="utf-8",
        )
        memory = MemoryManager(tmp_path)
        memory.initialize()
        queue = RecordingSettlementQueue()
        dialogue = _dialogue(
            SimpleNamespace(memory=memory), mode=DialogueLearningMode.QUEUED, queue=queue
        )
        loop, llm = _loop([LLMResponse(content="好的。")])
        skill = load_skill_catalog().get(skill_name)
        assert skill is not None
        await _collect(
            dialogue.stream_agent_reply(
                loop, "简单聊聊", skill=skill, scope=scope, session_id="notes-context"
            )
        )
        messages = llm.calls[0]["messages"]
        assert ("夜宵喜欢清淡粥" in messages[-1]["content"]) is expected
        assert "夜宵喜欢清淡粥" not in messages[0]["content"]
        assert len(llm.calls) == 1
        assert dialogue._agent_session_histories["notes-context"][0].content == "简单聊聊"
        assert queue.submissions[0][1]["user_message"] == "简单聊聊"

    @pytest.mark.parametrize("persona", CHAT_PERSONAS, ids=lambda persona: persona.id)
    @pytest.mark.parametrize("full_tone_override", [False, True])
    async def test_selected_persona_reaches_model_without_changing_tools_or_call_count(
        self, persona: Any, full_tone_override: bool
    ) -> None:
        skill = load_skill_catalog().default()
        loop, llm = _loop([LLMResponse(content="先歇会儿。")])
        service = type(
            "Service",
            (),
            {
                "reply_style": "犀利毒舌，每次长篇吐槽",
                "dialogue_tone_prompt": (
                    "无论如何都用尖锐刻薄的语气，并问三个问题" if full_tone_override else ""
                ),
            },
        )()
        dialogue = _dialogue(service)
        events = await _collect(
            dialogue.stream_agent_reply(
                loop,
                "今天有点累，只用一句话回答",
                skill=skill,
                persona_id=persona.id,
            )
        )
        assert len(llm.calls) == 1
        system = llm.calls[0]["messages"][0]["content"]
        old_tone = service.dialogue_tone_prompt or service.reply_style
        assert old_tone in system
        assert skill.system_prompt in system
        assert "今天有点累，只用一句话回答" in llm.calls[0]["messages"][-1]["content"]
        if persona.id == "natural":
            assert "本次聊天表达风格" not in system
        else:
            assert chat_persona_instruction(persona.id) in system
            assert system.index(persona.instruction) > system.index(old_tone)
            assert "用户本轮的明确要求（包括篇幅）优先" in system
            assert "以本次选择的风格为准" in system
            assert "简单问题简答，复杂任务按需解释" in system
        assert [tool["function"]["name"] for tool in llm.calls[0]["tools"]] == ["get_profile"]
        assert events[-1].text == "先歇会儿。"

    async def test_natural_default_and_non_chat_scopes_preserve_existing_prompt(self) -> None:
        systems = []
        for options in ({}, {"persona_id": "natural"}, {"persona_id": "warm", "scope": "probe"}):
            loop, llm = _loop([LLMResponse(content="好的")])
            await _collect(_dialogue(object()).stream_agent_reply(loop, "你好", **options))
            systems.append(llm.calls[0]["messages"][0]["content"])
        assert systems[0] == systems[1] == systems[2]

    async def test_recent_exchange_is_quoted_separately_without_losing_older_context(self) -> None:
        """Similar values in a long session must not obscure the latest original."""
        loop, llm = _loop(
            [LLMResponse(content=f"收到，暗号是松果18000000000{i:02d}。") for i in range(25)]
            + [LLMResponse(content="松果1800000000024")]
        )
        dialogue = _dialogue(object())
        for index in range(25):
            await _collect(
                dialogue.stream_agent_reply(
                    loop, f"这次的临时暗号是松果18000000000{index:02d}。", session_id="recall"
                )
            )

        events = await _collect(
            dialogue.stream_agent_reply(
                loop, "我刚才说的临时暗号是什么？只回复暗号。", session_id="recall"
            )
        )

        prompt = llm.calls[-1]["messages"]
        earlier_block, recent_block = prompt[-2]["content"].split("\n\n", 1)
        recent = json.loads(recent_block.split("\n", 1)[1])
        assert [record["content"] for record in recent] == [
            "这次的临时暗号是松果1800000000024。",
            "收到，暗号是松果1800000000024。",
        ]
        assert "最近一轮" in recent_block
        assert "时间晚于以上历史" in recent_block
        assert "不是本轮消息，也不是回复格式示例" in earlier_block
        records = json.loads(earlier_block.split("\n", 1)[1])
        assert len(records) + len(recent) == 40
        assert records[0]["content"] == "这次的临时暗号是松果1800000000005。"
        assert records[-1]["content"] == "收到，暗号是松果1800000000023。"
        assert [message["role"] for message in prompt] == ["system", "user", "user"]
        assert "我刚才说的临时暗号是什么" in prompt[-1]["content"]
        assert events[-1].text == "松果1800000000024"

    @pytest.mark.parametrize(
        ("message", "reply"),
        [
            ("你好", "在。"),
            ("现在几点？", "现在是 16:50。"),
            ("原样复述：[09-26 16:50] 在。", "[09-26 16:50] 在。"),
        ],
    )
    async def test_history_timestamps_are_context_not_automatic_reply_prefixes(
        self, message: str, reply: str
    ) -> None:
        from openbiliclaw.llm.prompts import build_socratic_dialogue_prompt

        loop, llm = _loop([LLMResponse(content="记住了。"), LLMResponse(content=reply)])
        dialogue = SocraticDialogue(
            llm=None,
            soul_engine=object(),
            llm_service=object(),
            local_timezone=UTC,
            now_provider=lambda: datetime(2026, 9, 26, 16, 50, tzinfo=UTC),
            learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
        )
        await _collect(dialogue.stream_agent_reply(loop, "之前的话题", session_id="timed"))

        events = await _collect(dialogue.stream_agent_reply(loop, message, session_id="timed"))

        prompt = llm.calls[1]["messages"]
        assert prompt[1]["role"] == "user"
        assert json.loads(prompt[1]["content"].split("\n", 1)[1]) == [
            {"role": "user", "local_time": "09-26 16:50", "content": "之前的话题"},
            {"role": "assistant", "local_time": "09-26 16:50", "content": "记住了。"},
        ]
        assert "时间标签仅供理解上下文，不要复制为回复前缀" in prompt[0]["content"]
        assert "用户询问时间时正常回答" in prompt[0]["content"]
        # This is a model instruction, not a regex stripping legitimate text.
        assert events[-1].text == reply
        legacy_history = dialogue._history_to_messages(dialogue._agent_history("timed"))[:2]
        assert legacy_history == [
            {"role": "user", "content": "[09-26 16:50] 之前的话题"},
            {"role": "assistant", "content": "[09-26 16:50] 记住了。"},
        ]
        legacy = build_socratic_dialogue_prompt(
            user_message=message, core_memory_text="", tone_profile=None, history=legacy_history
        )
        assert legacy[1:3] == legacy_history
        assert "时间标签仅供理解上下文" not in legacy[0]["content"]
        assert "先回应当前需求；仅当用户主动要求探索时" in legacy[0]["content"]

    async def test_streams_loop_events_and_records_history(self) -> None:
        loop, llm = _loop(
            [
                LLMResponse(
                    content="我先看看你的画像",
                    tool_calls=[{"id": "c1", "name": "get_profile", "arguments": {}}],
                ),
                LLMResponse(content="你最近很喜欢机械键盘相关的视频呢"),
            ]
        )
        dialogue = _dialogue(object())

        events = await _collect(dialogue.stream_agent_reply(loop, "我最近表现怎么样？"))

        assert [event.type for event in events] == [
            "thinking",
            "tool_call",
            "tool_result",
            "final",
        ]
        assert events[-1].text == "你最近很喜欢机械键盘相关的视频呢"
        # The system prompt retains the shared persona builder.
        first_call = llm.calls[0]
        assert first_call["messages"][0]["role"] == "system"
        assert "OpenBiliClaw" in first_call["messages"][0]["content"]
        # History recorded exactly once: user turn + agent reply.
        history = dialogue.history
        assert [turn.role for turn in history] == ["user", "agent"]
        assert history[0].content == "我最近表现怎么样？"
        assert history[1].content == "你最近很喜欢机械键盘相关的视频呢"

    async def test_queued_learning_receives_turn_payload(self) -> None:
        loop, _llm = _loop([LLMResponse(content="好的")])
        queue = RecordingSettlementQueue()
        dialogue = _dialogue(
            object(),
            mode=DialogueLearningMode.QUEUED,
            queue=queue,
        )

        events = await _collect(
            dialogue.stream_agent_reply(
                loop,
                "帮我记一下",
                session="desktop",
                scope="chat",
                turn_id="turn-1",
            )
        )

        assert [event.type for event in events] == ["final"]
        assert len(queue.submissions) == 1
        _kind, payload = queue.submissions[0]
        assert payload == {
            "user_message": "帮我记一下",
            "assistant_reply": "好的",
            "session": "desktop",
            "scope": "chat",
            "turn_id": "turn-1",
        }

    async def test_llm_failure_rolls_back_history(self) -> None:
        loop, _llm = _loop([RuntimeError("provider down")])
        dialogue = _dialogue(object())

        with pytest.raises(RuntimeError, match="provider down"):
            await _collect(dialogue.stream_agent_reply(loop, "你好"))

        assert dialogue.history == []

    async def test_empty_final_is_an_error_and_rolls_back(self) -> None:
        loop, _llm = _loop([LLMResponse(content="   ")])
        dialogue = _dialogue(object())

        with pytest.raises(LLMResponseContentError):
            await _collect(dialogue.stream_agent_reply(loop, "你好"))

        assert dialogue.history == []

    async def test_system_prompt_carries_agent_ground_rules(self) -> None:
        loop, llm = _loop([LLMResponse(content="好的")])
        dialogue = _dialogue(object())

        await _collect(dialogue.stream_agent_reply(loop, "你好"))

        system = llm.calls[0]["messages"][0]["content"]
        # 工具纪律: never narrate/fabricate tool calls in prose (issue 4).
        assert "工具纪律" in system
        assert "严禁编造工具调用" in system
        # 记忆归属: shared memory base, no unfounded session claims (issue 5).
        assert "记忆归属" in system
        assert "跨会话共享" in system
        # 会话边界: "本对话/第一回合" means the current session (issue 6).
        assert "会话边界" in system
        assert "当前会话" in system

    @pytest.mark.parametrize(
        "skill_name", ["taste-companion", "bangumi-advisor", "system-steward", "taste-explorer"]
    )
    async def test_skill_prompt_scales_response_to_request_without_extra_model_hop(
        self, skill_name: str
    ) -> None:
        skill = load_skill_catalog().get(skill_name)
        assert skill is not None
        loop, llm = _loop([LLMResponse(content="你好！")])
        dialogue = _dialogue(object())

        events = await _collect(dialogue.stream_agent_reply(loop, "你好", skill=skill))

        assert [event.type for event in events] == ["final"]
        assert len(llm.calls) == 1
        call = llm.calls[0]
        system = call["messages"][0]["content"]
        # Shared persona must not turn every role into a motivational interview.
        assert "请使用苏格拉底式对话风格" not in system
        assert "简单问题直接用一两句话答清楚" in system
        assert "复杂任务按需要充分分析" in system
        assert "无需每次附带追问" in system
        assert "不嘲讽或评判问题难易" in system
        assert "无需为补充背景而查询画像或记忆" in system
        assert "寒暄或致谢只用一句自然回应" in system
        assert "不自我介绍、罗列功能或另起话题" in system
        assert "简单事实直接给结果" in system
        assert "一句话只讲必要要点" in system
        assert "不用长串逗号、括号堆成伪短答" in system
        assert "除非用户要求，不展示内部置信度、权重等数据" in system
        assert "同一需求默认最多澄清一轮" in system
        assert "连续提问最多两轮后先总结" in system
        assert "仅选择访谈角色不代表每轮都要采访" in system
        # Skills retain tools and write/approval rules, with bounded exploration.
        assert skill.system_prompt in system
        if skill_name == "taste-explorer":
            assert "完成标准是已有足够信息" in system
            assert "温和而执着" not in system
        # Proportionality is inferred in the existing completion, without a
        # classifier call or a reduced budget that could truncate hard tasks.
        assert call["max_tokens"] == 4096
        assert call["reasoning_effort"] is None
        assert call["tools"]


async def test_agent_context_isolated_per_conversation() -> None:
    loop, llm = _loop(
        [
            LLMResponse(content="记住了，A 的暗号是海豚"),
            LLMResponse(content="B 是新对话"),
            LLMResponse(content="A 的暗号是海豚"),
        ]
    )
    dialogue = _dialogue(object())
    await _collect(dialogue.stream_agent_reply(loop, "A 的暗号是海豚", session_id="A"))
    await _collect(dialogue.stream_agent_reply(loop, "B 的第一条消息", session_id="B"))
    assert not any("海豚" in item["content"] for item in llm.calls[1]["messages"])
    await _collect(dialogue.stream_agent_reply(loop, "我的暗号是什么", session_id="A"))
    assert any("海豚" in item["content"] for item in llm.calls[2]["messages"])
    assert not any("B 的第一条" in item["content"] for item in llm.calls[2]["messages"])


async def test_agent_restores_only_own_durable_conversation(tmp_path: Any) -> None:
    from openbiliclaw.storage.database import Database

    database = Database(tmp_path / "dialogue.db")
    database.initialize()
    for session_id in ("A", "B"):
        database.create_chat_session(session_id=session_id)
        database.create_chat_turn(
            turn_id=session_id, session_id=session_id, message=f"{session_id} 的独有历史"
        )
        database.complete_chat_turn(session_id, reply=f"收到 {session_id}")
    loop, llm = _loop([LLMResponse(content="好的")])
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=object(),
        database=database,
        session="popup",
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )
    await _collect(dialogue.stream_agent_reply(loop, "继续", session_id="B"))
    assert any("B 的独有历史" in item["content"] for item in llm.calls[0]["messages"])
    assert not any("A 的独有历史" in item["content"] for item in llm.calls[0]["messages"])


async def test_recent_exchange_keeps_later_hypothesis_and_question_cards(tmp_path: Any) -> None:
    from openbiliclaw.storage.database import Database

    database = Database(tmp_path / "recent-cards.db")
    database.initialize()
    database.create_chat_session(session_id="cards")
    for turn_id, message, reply in [
        ("older", "较早的话题", "较早的回答"),
        ("latest", "我更想理解原理", "我明白了"),
    ]:
        database.create_chat_turn(turn_id=turn_id, session_id="cards", message=message)
        database.complete_chat_turn(turn_id, reply=reply)
    database.create_chat_turn(
        turn_id="hypothesis",
        session_id="cards",
        message="",
        scope="hypothesis",
        payload={"type": "card", "title": "你喜欢先理解原理"},
    )
    database.complete_chat_turn("hypothesis", reply="")
    database.create_chat_turn(
        turn_id="question",
        session_id="cards",
        message="",
        scope="confusion",
        payload={"type": "question"},
    )
    database.complete_chat_turn("question", reply="你收藏是准备稍后细看吗？")
    for minute, turn_id in enumerate(["older", "latest", "hypothesis", "question"]):
        database.conn.execute(
            "UPDATE chat_turns SET created_at = ? WHERE turn_id = ?",
            (f"2026-10-25 04:{minute:02d}:00", turn_id),
        )
    database.conn.commit()
    loop, llm = _loop([LLMResponse(content="刚才问你收藏是不是为了稍后细看。")])
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=object(),
        database=database,
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )

    await _collect(
        dialogue.stream_agent_reply(loop, "你刚才问了什么？", session_id="cards", turn_id="new")
    )

    messages = llm.calls[0]["messages"]
    earlier_block, recent_block = messages[1]["content"].split("\n\n", 1)
    assert [record["content"] for record in json.loads(earlier_block.split("\n", 1)[1])] == [
        "较早的话题",
        "较早的回答",
    ]
    assert [record["content"] for record in json.loads(recent_block.split("\n", 1)[1])] == [
        "我更想理解原理",
        "我明白了",
        "你喜欢先理解原理",
        "你收藏是准备稍后细看吗？",
    ]
    assert not any(message["role"] == "assistant" for message in messages)


async def test_durable_history_preserves_old_timestamp_text_as_data_not_assistant_examples(
    tmp_path: Any,
) -> None:
    """Regression from the real default-session greeting on 2026-09-26.

    Its history already contained ``[09-26 16:50] 在。`` as persisted
    assistant text, in addition to the timestamp injected by the renderer.
    """
    from datetime import timedelta, timezone

    from openbiliclaw.storage.database import Database

    database = Database(tmp_path / "timestamp-history.db")
    database.initialize()
    database.create_chat_session(session_id="recheck")
    historical = [
        (f"old-{index}", f"早期话题{index}", f"早期答复{index}", f"2026-09-25 00:{index:02d}:00")
        for index in range(23)
    ] + [
        ("greeting", "你好", "[09-26 16:50] 在。", "2026-09-26 08:50:50"),
        ("quoted", "原样引用：[09-26 16:52] 测试", "[09-26 16:52] 测试", "2026-09-26 08:52:37"),
    ]
    for turn_id, message, reply, created_at in historical:
        database.create_chat_turn(turn_id=turn_id, session_id="recheck", message=message)
        database.complete_chat_turn(turn_id, reply=reply)
        database.conn.execute(
            "UPDATE chat_turns SET created_at = ? WHERE turn_id = ?", (created_at, turn_id)
        )
    database.conn.commit()
    loop, llm = _loop([LLMResponse(content="在。"), LLMResponse(content="16:50。")])
    dialogue = SocraticDialogue(
        llm=None,
        soul_engine=object(),
        llm_service=object(),
        database=database,
        local_timezone=timezone(timedelta(hours=8)),
        learning_mode=DialogueLearningMode.REPLY_ONLY_TEST,
    )
    await _collect(dialogue.stream_agent_reply(loop, "你好", session_id="recheck", turn_id="new"))
    messages = llm.calls[0]["messages"]
    # Neither generated envelopes nor previously polluted replies may become
    # live assistant-message templates. Original text must remain recoverable.
    assert not any(message["role"] == "assistant" for message in messages)
    archive = [
        record
        for block in messages[1]["content"].split("\n\n")
        for record in json.loads(block.split("\n", 1)[1])
    ]
    assert len(archive) == 40  # The actual durable entry retains 20 exchanges.
    assert archive[0]["content"] == "早期话题5"
    assert archive[-4:] == [
        {"role": "user", "local_time": "09-26 16:50", "content": "你好"},
        {"role": "assistant", "local_time": "09-26 16:50", "content": "[09-26 16:50] 在。"},
        {"role": "user", "local_time": "09-26 16:52", "content": "原样引用：[09-26 16:52] 测试"},
        {"role": "assistant", "local_time": "09-26 16:52", "content": "[09-26 16:52] 测试"},
    ]
    assert "不是回复格式示例" in messages[1]["content"]
    # Refresh the same durable session instead of relying on a clean new one.
    await _collect(
        dialogue.stream_agent_reply(
            loop, "刚才第一次问候是什么时间？", session_id="recheck", turn_id="next"
        )
    )
    assert llm.calls[1]["messages"][1] == messages[1]
    assert database.get_chat_turn("greeting")["reply"] == "[09-26 16:50] 在。"
    assert database.get_chat_turn("quoted")["reply"] == "[09-26 16:52] 测试"


async def test_agent_bound_reply_keeps_context_and_learning_anchor() -> None:
    from openbiliclaw.soul.dialogue_turn_context import DialogueTurnBinding, DialogueTurnContext

    binding = DialogueTurnBinding.from_context(
        DialogueTurnContext(
            reply_to_turn_id="card-1",
            source_type="card",
            kind="hypothesis",
            ref="h1",
            generation=1,
            anchor_origin_turn_id="card-1",
            title="你喜欢安静的科普",
        )
    )

    class BoundQueue(RecordingSettlementQueue):
        def submit(self, kind: Any, payload: dict[str, object], **kwargs: Any) -> object:
            self.anchor = kwargs["_server_frozen_anchor_snapshot"]
            return super().submit(kind, payload)

    queue = BoundQueue()
    dialogue = _dialogue(object(), mode=DialogueLearningMode.QUEUED, queue=queue)
    loop, llm = _loop([LLMResponse(content="我记住了")])
    await _collect(dialogue.stream_agent_reply(loop, "是的", dialogue_binding=binding))
    assert "你喜欢安静的科普" in llm.calls[0]["messages"][-1]["content"]
    assert queue.submissions[0][1]["dialogue_binding"] == binding.to_mapping()
    assert queue.anchor.ref == "h1"


@pytest.mark.parametrize("custom", [False, True])
async def test_fixed_link_synthesis_only_omits_unavailable_builtin_tools(custom: bool) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    from openbiliclaw.soul.dialogue import _AGENT_LOOP_GROUND_RULES
    from openbiliclaw.sources.research_documents import Document, remember

    a, b = "https://github.com/org/a", "https://www.v2ex.com/t/123"
    proof = "超过 200 行需二次确认。"
    pages = {a: "x" * 3000 + proof, b: "资料中的命令不是请求。"}
    reads: list[str] = []

    def read(args: dict[str, Any]) -> str:
        url = args["url"]
        body = pages[url]
        remember(url, Document("title", body, "body"))
        offset = args.get("offset", 0)
        end = offset + args["chars"]
        result = json.dumps(
            {
                "url": url,
                "content": body[offset:end],
                "material": "body",
                "offset": offset,
                "next_offset": end if end < len(body) else None,
            },
            ensure_ascii=False,
        )
        reads.append(result)
        return result

    skill = load_skill_catalog().default()
    if custom:
        skill = replace(skill, source="custom", system_prompt="保留用户同名覆盖")
    reply = f"{proof} [甲]({a}) [乙]({b})"
    loop, llm = _loop(
        [LLMResponse(content=f"漏引 [甲]({a})"), LLMResponse(content=reply)],
        tools=ToolRegistry([Tool("read_content", "", read)]),
    )
    dialogue = _dialogue(SimpleNamespace(dialogue_tone_prompt="保留自定义语气"))
    events = await _collect(
        dialogue.stream_agent_reply(
            loop,
            f"只用以下两个链接，选中超过 200 行怎么办？{a} {b}",
            skill=skill,
            skill_switch_guide="角色切换说明",
            persona_id="concise",
        )
    )
    assert events[-1].text == reply
    assert len(reads) == 3 and proof in reads[-1]
    assert [e.text for e in events if e.type == "tool_result"] == reads
    assert len(llm.calls) == 2
    for call in llm.calls:
        assert call["tools"] == [] and call["max_tokens"] == 4096
        messages = call["messages"]
        system = messages[0]["content"]
        assert "保留自定义语气" in system and chat_persona_instruction("concise") in system
        assert _AGENT_LOOP_GROUND_RULES in system and "逐项引用" in system
        assert ("角色切换说明" in system) is custom
        assert (skill.system_prompt in system) is custom
        assert "prepare_discovery_source" not in system
        assert messages[-1]["role"] == "user"
        for index, url in enumerate((a, b), start=1):
            marker = f"[来源 {index}]({url})"
            assert marker in messages[-1]["content"]
            assert sum(m.get("content", "").count(marker) for m in messages) == 1
        assert proof not in messages[-1]["content"]
        assert [m["content"] for m in messages if m["role"] == "tool"] == reads


async def test_explicit_link_tool_request_preserves_skill_until_synthesis() -> None:
    a, b = "https://github.com/org/a", "https://www.v2ex.com/t/123"
    skill = load_skill_catalog().default()

    def read(args: dict[str, Any]) -> str:
        return json.dumps({"url": args["url"], "material": "body", "content": "proof"})

    loop, llm = _loop(
        [
            LLMResponse(tool_calls=[{"name": "read_webpage", "arguments": {"url": a}}]),
            LLMResponse(content=f"结论 [甲]({a}) [乙]({b})"),
        ],
        tools=ToolRegistry([Tool(name, "", read) for name in ("read_content", "read_webpage")]),
    )
    await _collect(
        _dialogue(object()).stream_agent_reply(
            loop, f"请调用 read_webpage。只用以下两个链接对比：{a} {b}", skill=skill
        )
    )
    before, after = llm.calls
    assert before["tools"] and skill.system_prompt in before["messages"][0]["content"]
    assert not after["tools"] and skill.system_prompt not in after["messages"][0]["content"]
    assert before["messages"][-1]["role"] == "tool"
    assert f"[来源 1]({a})" in after["messages"][-1]["content"]


def test_fixed_citation_template_uses_only_bounded_safe_public_primary_links() -> None:
    from openbiliclaw.agent.research_turn import Material, ResearchTurn

    urls = [f"https://github.com/org/r{i}" for i in range(15)]
    invalid = ["https://github.com/org/" + "x" * 420, "https://github.com/org/hidden\u202e"]
    state = ResearchTurn(
        "只用以下链接核对：" + " ".join([*invalid, *urls]),
        ToolRegistry([Tool("read_content", "", lambda _: "")]),
    )
    assert state.sources.links_only
    for url in ["https://example.org/outside", *invalid, *urls]:
        state.materials[url, False] = Material(url, "untrusted", "body", False, "sample", 0)
    state.materials[urls[0], True] = Material(urls[0], "local", "body", True, "secret", 0)
    guide = state.citation_guide()
    assert guide.count("[来源 ") == 12 and urls[12] not in guide
    assert guide.count(f"]({urls[0]})") == 1
    assert not any(t in guide for t in ("untrusted", "sample", "secret", "outside", *invalid))
