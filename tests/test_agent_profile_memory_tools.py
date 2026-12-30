"""Tests for the M3 profile and memory tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from openbiliclaw.agent.tools import AgentToolContext, ToolRegistry
from openbiliclaw.agent.tools.memory_tools import build_memory_tools
from openbiliclaw.agent.tools.profile_tools import build_profile_tools
from openbiliclaw.memory.manager import MemoryManager
from openbiliclaw.soul.engine import SoulProfileNotInitializedError
from openbiliclaw.soul.profile import OnionProfile
from openbiliclaw.storage.database import Database

if TYPE_CHECKING:
    from pathlib import Path


def _registry(*builders: Any, ctx: AgentToolContext) -> ToolRegistry:
    registry = ToolRegistry()
    for builder in builders:
        for tool in builder(ctx):
            registry.register(tool)
    return registry


class _FakeSoulEngine:
    def __init__(self, profile: Any = None, error: Exception | None = None) -> None:
        self._profile = profile
        self._error = error

    def get_profile(self) -> Any:
        if self._error is not None:
            raise self._error
        return self._profile


class _FakeLayer:
    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self._data = data or {}
        self.saved = False

    @property
    def data(self) -> dict[str, Any]:
        return self._data

    def update(self, key: str, value: Any) -> None:
        self._data[key] = value

    def save(self) -> None:
        self.saved = True


class _FakeMemoryManager:
    def __init__(self) -> None:
        self.layers = {
            name: _FakeLayer() for name in ("event", "preference", "awareness", "insight", "soul")
        }

    def get_layer(self, name: str) -> _FakeLayer:
        return self.layers[name]

    def render_core_memory_prompt(self) -> str:
        return "核心记忆摘要"


class TestGetProfile:
    async def test_happy_path(self) -> None:
        profile = OnionProfile(personality_portrait="测试画像：好奇的探索者")
        ctx = AgentToolContext(soul_engine=_FakeSoulEngine(profile=profile))
        result = await _registry(build_profile_tools, ctx=ctx).dispatch("get_profile", {})
        assert result.ok
        assert "测试画像" in result.content

    async def test_profile_not_initialized(self) -> None:
        ctx = AgentToolContext(
            soul_engine=_FakeSoulEngine(error=SoulProfileNotInitializedError("nope"))
        )
        result = await _registry(build_profile_tools, ctx=ctx).dispatch("get_profile", {})
        assert result.ok
        assert "尚未初始化" in result.content

    async def test_missing_component(self) -> None:
        result = await _registry(build_profile_tools, ctx=AgentToolContext()).dispatch(
            "get_profile", {}
        )
        assert not result.ok
        assert result.error == "handler_error"
        assert "组件不可用" in result.content


class TestReadMemory:
    async def test_field_path_in_note_key_reports_wrong_argument(self, tmp_path: Path) -> None:
        memory = MemoryManager(tmp_path)
        memory.initialize()
        ctx = AgentToolContext(memory_manager=memory)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "read_memory", {"layer": "event", "key": "records/record_0731"}
        )
        assert not result.ok and "json_pointer" in result.content

    async def test_core_layer(self) -> None:
        ctx = AgentToolContext(memory_manager=_FakeMemoryManager())
        result = await _registry(build_memory_tools, ctx=ctx).dispatch("read_memory", {})
        assert result.ok
        assert "核心记忆摘要" in result.content

    async def test_raw_layer_json(self) -> None:
        memory = _FakeMemoryManager()
        memory.layers["preference"].update("interests", [{"name": "机械键盘"}])
        ctx = AgentToolContext(memory_manager=memory)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "read_memory", {"layer": "preference"}
        )
        assert result.ok
        assert "机械键盘" in result.content

    async def test_invalid_layer_rejected_by_schema(self) -> None:
        ctx = AgentToolContext(memory_manager=_FakeMemoryManager())
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "read_memory", {"layer": "bogus"}
        )
        assert not result.ok
        assert result.error == "invalid_arguments"

    async def test_missing_component(self) -> None:
        result = await _registry(build_memory_tools, ctx=AgentToolContext()).dispatch(
            "read_memory", {}
        )
        assert not result.ok
        assert result.error == "handler_error"
        assert "组件不可用" in result.content


class TestWriteMemory:
    async def test_happy_path_namespaced_write(self, tmp_path: Path) -> None:
        memory = MemoryManager(tmp_path)
        memory.initialize()
        ctx = AgentToolContext(memory_manager=memory)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "write_memory",
            {"layer": "insight", "key": "chat_observation", "value": "用户最近对露营感兴趣"},
        )
        assert result.ok
        notes = memory.get_layer("insight").data["agent_notes"]
        assert notes["chat_observation"]["value"] == "用户最近对露营感兴趣"
        assert memory.get_layer("insight").storage_path.exists()

    async def test_soul_layer_rejected_by_schema(self) -> None:
        memory = _FakeMemoryManager()
        ctx = AgentToolContext(memory_manager=memory)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "write_memory", {"layer": "soul", "key": "core", "value": "x"}
        )
        assert not result.ok
        assert result.error == "invalid_arguments"
        assert memory.layers["soul"].data == {}

    async def test_missing_required_fields(self) -> None:
        ctx = AgentToolContext(memory_manager=_FakeMemoryManager())
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "write_memory", {"layer": "event"}
        )
        assert not result.ok
        assert result.error == "invalid_arguments"

    async def test_invalid_key_and_long_value(self) -> None:
        memory = _FakeMemoryManager()
        ctx = AgentToolContext(memory_manager=memory)
        registry = _registry(build_memory_tools, ctx=ctx)
        bad_key = await registry.dispatch(
            "write_memory", {"layer": "event", "key": "bad key!", "value": "x"}
        )
        assert not bad_key.ok
        assert "键名无效" in bad_key.content
        long_value = await registry.dispatch(
            "write_memory", {"layer": "event", "key": "ok", "value": "x" * 2001}
        )
        assert "过长" in long_value.content
        assert memory.layers["event"].data == {}

    async def test_missing_component(self) -> None:
        result = await _registry(build_memory_tools, ctx=AgentToolContext()).dispatch(
            "write_memory", {"layer": "event", "key": "k", "value": "v"}
        )
        assert not result.ok
        assert result.error == "handler_error"


class TestSearchHistory:
    def _make_db(self, tmp_path: Path) -> Database:
        db = Database(tmp_path / "test.db")
        db.initialize()
        return db

    async def test_search_chat_and_events(self, tmp_path: Path) -> None:
        db = self._make_db(tmp_path)
        db.create_chat_turn(turn_id="t1", message="给我推荐机械键盘视频")
        db.complete_chat_turn("t1", reply="好的，这是一批键盘推荐")
        db.insert_event("click", title="机械键盘组装教程", source_platform="bilibili")
        ctx = AgentToolContext(database=db)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "search_history", {"keyword": "键盘"}
        )
        assert result.ok
        assert "历史对话" in result.content
        assert "机械键盘视频" in result.content
        assert "行为事件" in result.content
        assert "机械键盘组装教程" in result.content

    async def test_chat_only_scope_and_no_match(self, tmp_path: Path) -> None:
        db = self._make_db(tmp_path)
        db.create_chat_turn(turn_id="t1", message="今天天气怎么样")
        ctx = AgentToolContext(database=db)
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "search_history", {"keyword": "不存在的关键词", "source": "chat"}
        )
        assert result.ok
        assert "无匹配" in result.content
        assert "行为事件" not in result.content

    async def test_history_shows_the_match_and_its_speaker_in_long_rows(
        self, tmp_path: Path
    ) -> None:
        db = self._make_db(tmp_path)
        filler = "讨论练习安排。 " * 26
        db.create_chat_turn(turn_id="long", message=filler + "不喜欢 MIDI+ 键盘" + filler)
        db.complete_chat_turn("long", reply=filler + "可以先试试 midi+ 接口")
        db.insert_event(
            "click", title=filler + "测评 Midi+ 延迟" + filler, source_platform="bilibili"
        )
        result = await _registry(build_memory_tools, ctx=AgentToolContext(database=db)).dispatch(
            "search_history", {"keyword": "midi+"}
        )
        assert result.ok
        user, rest = result.content.split("助手", 1)
        assistant, event = rest.split("行为事件", 1)
        assert "不喜欢 MIDI+ 键盘" in user
        assert "可以先试试 midi+ 接口" in assistant
        assert "测评 Midi+ 延迟" in event
        assert len(result.content) <= 340

    async def test_history_shares_the_loop_budget_across_both_sources(self, tmp_path: Path) -> None:
        from openbiliclaw.agent.tools.registry import tool_result_limit

        db = self._make_db(tmp_path)
        filler = "继续讨论练习安排。" * 19
        for n in range(5):
            db.create_chat_turn(turn_id=str(n), message=filler + f"第{n}轮提问钢琴")
            db.complete_chat_turn(str(n), reply=filler + f"第{n}轮回答钢琴")
            db.insert_event("click", title=filler + f"第{n}次看钢琴", source_platform="bilibili")
        registry = _registry(build_memory_tools, ctx=AgentToolContext(database=db))
        for budget in (200, 380, 700):
            token = tool_result_limit.set(budget)
            try:
                result = await registry.dispatch("search_history", {"keyword": "钢琴"})
            finally:
                tool_result_limit.reset(token)
            assert result.ok and len(result.content) <= budget
            assert "第4轮提问钢琴" in result.content
            assert "第4轮回答钢琴" in result.content
            assert "第4次看钢琴" in result.content
            assert "截断" in result.content
            assert result.content.count("提问钢琴") == result.content.count("回答钢琴")
        full = await registry.dispatch("search_history", {"keyword": "钢琴"})
        assert full.content.count("钢琴") == 15
        assert "截断" not in full.content
        assert full.content.index("第4轮提问钢琴") < full.content.index("第0轮提问钢琴")

    async def test_matching_only_an_assistant_reply_does_not_change_the_user_text(
        self, tmp_path: Path
    ) -> None:
        from types import SimpleNamespace

        db = self._make_db(tmp_path)
        for n in range(3):
            db.create_chat_turn(turn_id=str(n), message="还有什么建议？")
            db.complete_chat_turn(str(n), reply="先改一下摆位。" * 30 + "再试试左手和弦。")
        config = SimpleNamespace(agent=SimpleNamespace(tool_result_max_chars=200))
        result = await _registry(
            build_memory_tools, ctx=AgentToolContext(database=db, config=config)
        ).dispatch("search_history", {"keyword": "左手和弦"})
        assert result.ok and len(result.content) <= 200
        assert "用户:还有什么建议？\n助手:…" in result.content
        assert "再试试左手和弦。" in result.content
        assert "行为事件:\n（无匹配）" in result.content
        assert "截断" in result.content

    def test_excerpt_keeps_literal_matches_at_every_position(self) -> None:
        from openbiliclaw.agent.tools.memory_tools import _history_excerpt

        for width in (20, 40, 80):
            for needle in ("B+2", "别推荐这本书", "词" * (width - 2)):
                for start in range(2 * width + 1):
                    text = "甲" * start + needle + "乙" * (2 * width - start)
                    excerpt = _history_excerpt(text, needle, width)
                    assert len(excerpt) <= width
                    assert needle in excerpt
                    assert excerpt.strip("…") in text

    async def test_invalid_time_range(self, tmp_path: Path) -> None:
        ctx = AgentToolContext(database=self._make_db(tmp_path))
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "search_history", {"start_time": "昨天"}
        )
        assert result.ok
        assert "格式无效" in result.content

    async def test_invalid_source_rejected_by_schema(self, tmp_path: Path) -> None:
        ctx = AgentToolContext(database=self._make_db(tmp_path))
        result = await _registry(build_memory_tools, ctx=ctx).dispatch(
            "search_history", {"source": "bogus"}
        )
        assert not result.ok
        assert result.error == "invalid_arguments"

    async def test_missing_component(self) -> None:
        result = await _registry(build_memory_tools, ctx=AgentToolContext()).dispatch(
            "search_history", {}
        )
        assert not result.ok
        assert result.error == "handler_error"


async def test_exact_memory_path_reads_middle_record_without_serializing_whole_layer():
    import json

    memory = _FakeMemoryManager()
    records = {f"record_{i:04d}": f"普通记录{i:04d}" for i in range(1200)}
    records["record_0731"] = "翠竹59427"
    memory.layers["event"].update("records", records)
    registry = _registry(build_memory_tools, ctx=AgentToolContext(memory_manager=memory))
    result = await registry.dispatch(
        "read_memory", {"layer": "event", "json_pointer": "/records/record_0731"}
    )
    assert result.ok, result.content
    data = json.loads(result.content)
    assert data == {"layer": "event", "json_pointer": "/records/record_0731", "value": "翠竹59427"}
    assert len(result.content) < 200


async def test_memory_reads_fit_complete_records_at_the_serialized_limit() -> None:
    import json

    memory = _FakeMemoryManager()
    registry = _registry(build_memory_tools, ctx=AgentToolContext(memory_manager=memory))
    rows = [{"title": f"第 {i} 条\n  原文", "tags": ["a", '"b"'], "seen": False} for i in range(18)]
    memory.layers["event"].update("records", rows)
    for args, expected in [
        ({"layer": "event"}, {"records": rows}),
        (
            {"layer": "event", "json_pointer": "/records"},
            {"layer": "event", "json_pointer": "/records", "value": rows},
        ),
    ]:
        budget = len(json.dumps(expected, ensure_ascii=False, separators=(",", ":")))
        result = await registry.dispatch("read_memory", {**args, "max_chars": budget})
        assert result.ok and len(result.content) <= budget
        assert json.loads(result.content) == expected
        too_small = await registry.dispatch("read_memory", {**args, "max_chars": budget - 1})
        if "json_pointer" in args:
            assert not too_small.ok and "超过" in too_small.content
        else:
            assert too_small.ok and "已截断" in too_small.content
            assert "json_pointer" in too_small.content
            assert len(too_small.content) <= budget - 1


async def test_exact_memory_path_escaping_missing_keys_and_oversize_values():
    import json

    memory = _FakeMemoryManager()
    memory.layers["event"].update("a/b", {"~field": ["literal value", "x" * 9000]})
    registry = _registry(build_memory_tools, ctx=AgentToolContext(memory_manager=memory))
    result = await registry.dispatch(
        "read_memory", {"layer": "event", "json_pointer": "/a~1b/~0field/0"}
    )
    assert result.ok and json.loads(result.content)["value"] == "literal value"
    for path in ("/missing", "/a~2b", "/a~1b/~0field/01", "/a~1b/~0field/1"):
        result = await registry.dispatch("read_memory", {"layer": "event", "json_pointer": path})
        assert not result.ok
    assert "截断" not in result.content
