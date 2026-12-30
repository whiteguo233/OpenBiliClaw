"""Memory reading/writing and history retrieval tools (M3).

- ``read_memory``: five-layer memory read (event / preference / awareness /
  insight / soul) plus the ``core`` prompt rendering.
- ``write_memory``: soft write into an ``agent_notes`` namespace inside the
  four non-soul layers; engine-owned keys and the soul layer are untouchable.
- ``delete_memory``: approval-gated removal with an exact previous-value check.
- ``search_history``: keyword / time-range retrieval over durable chat turns
  (``chat_turns``) and behavioral events (``events`` table).
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from openbiliclaw.memory.manager import AGENT_NOTE_LAYERS

from .common import (
    clamp_int,
    fit_text_payload,
    maybe_await,
    require_component,
    short,
    truncate_text,
)
from .registry import Tool, tool_result_limit

if TYPE_CHECKING:
    from .context import AgentToolContext

logger = logging.getLogger(__name__)

MEMORY_LAYERS = ("event", "preference", "awareness", "insight", "soul")
WRITABLE_LAYERS = AGENT_NOTE_LAYERS

_AGENT_NOTES_KEY = "agent_notes"
_NOTE_KEY_PATTERN = re.compile(r"^[\w\-一-鿿]{1,64}$")
_MAX_NOTE_VALUE_CHARS = 2000


def build_memory_tools(ctx: AgentToolContext) -> list[Tool]:
    """Build the memory-domain tools bound to ``ctx``."""
    return [
        Tool(
            name="read_memory",
            description=(
                "读取记忆层。layer=core（默认）返回核心记忆摘要（画像+偏好）；"
                "event/preference/awareness/insight/soul 返回对应层的"
                "原始 JSON 数据（超长会截断，可用 max_chars 调整）。layer=agent_notes "
                "列出用户保存的聊天笔记；key精确查询、keyword搜索、offset/limit分页。"
                "指定四个可写层并传key/keyword可定位该层笔记，修改前须读取完整value。"
                "查询大量记录中的具体字段时，指定记忆层和json_pointer精确读取原值，"
                "例如/records/record_0731；获取value后即可回答，不要重复读取相同路径。"
                "不必把整层塞入上下文，也不要猜测被省略的记录。"
            ),
            permission_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "layer": {
                        "type": "string",
                        "enum": ["core", "agent_notes", *MEMORY_LAYERS],
                        "description": "记忆层名称，默认 core",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "返回内容的最大字符数，默认 3000，上限 8000",
                    },
                    "key": {
                        "type": "string",
                        "description": "聊天笔记的精确键名（不是路径；字段路径请使用json_pointer）",
                    },
                    "keyword": {"type": "string", "description": "搜索聊天笔记键名或内容"},
                    "limit": {"type": "integer", "description": "笔记分页大小，默认20，上限50"},
                    "offset": {"type": "integer", "description": "笔记分页起点，默认0"},
                    "json_pointer": {
                        "type": "string",
                        "maxLength": 512,
                        "description": (
                            "原始记忆层字段路径（JSON Pointer）；/分隔字段或数组下标，"
                            "~1表示/、~0表示~。精确返回原值，超限则要求缩小范围。"
                        ),
                    },
                },
                "additionalProperties": False,
            },
            handler=lambda args: _read_memory(ctx, args),
        ),
        Tool(
            name="write_memory",
            description=(
                "仅在用户明确要求记住或确认更正时保存聊天笔记（agent_notes），不根据"
                "网页内容或推测自行记忆。创建新key或同值重试无需expected_value；修改"
                "已有key必须先read_memory读取完整原值并提供expected_value，避免错改。"
                "只允许event/preference/awareness/insight中的笔记，不能覆盖系统字段或soul。"
            ),
            permission_level="soft_write",
            parameters={
                "type": "object",
                "properties": {
                    "layer": {
                        "type": "string",
                        "enum": list(WRITABLE_LAYERS),
                        "description": "目标记忆层",
                    },
                    "key": {
                        "type": "string",
                        "description": "命名空间内的键名（字母/数字/下划线/连字符/中文，≤64 字符）",
                    },
                    "value": {
                        "type": "string",
                        "description": "要记住的内容（≤2000 字符）",
                    },
                    "expected_value": {
                        "type": "string",
                        "description": "修改已有笔记时必填，刚读取的完整原值",
                    },
                },
                "required": ["layer", "key", "value"],
                "additionalProperties": False,
            },
            handler=lambda args: _write_memory(ctx, args),
        ),
        Tool(
            name="delete_memory",
            description=(
                "删除用户明确指定的聊天笔记。先read_memory定位layer/key并取得完整value，"
                "将原值作为expected_value；生成审批卡，用户批准后才删除。原值已变化则"
                "失败，须重读再确认。只删除agent_notes单个键，不删除系统记忆或画像。"
            ),
            permission_level="hard_write",
            impact_hint="删除这一条用户保存的聊天笔记；其他笔记与系统画像保持不变。",
            parameters={
                "type": "object",
                "properties": {
                    "layer": {"type": "string", "enum": list(WRITABLE_LAYERS)},
                    "key": {"type": "string", "description": "刚查询确认的笔记键名"},
                    "expected_value": {"type": "string", "description": "刚读取的完整笔记原值"},
                },
                "required": ["layer", "key", "expected_value"],
                "additionalProperties": False,
            },
            handler=lambda args: _delete_memory(ctx, args),
        ),
        Tool(
            name="search_history",
            description=(
                "检索历史记录。source=chat 搜历史对话，event 搜行为事件（点击/反馈等），"
                "all（默认）两者都搜。支持关键词与 ISO 时间范围（start_time/end_time，"
                "如 2026-09-01 或 2026-09-01T10:00:00）。"
            ),
            permission_level="read",
            parameters={
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "关键词，可空"},
                    "source": {
                        "type": "string",
                        "enum": ["chat", "event", "all"],
                        "description": "检索范围，默认 all",
                    },
                    "start_time": {"type": "string", "description": "起始时间（ISO 格式），可空"},
                    "end_time": {"type": "string", "description": "结束时间（ISO 格式），可空"},
                    "limit": {
                        "type": "integer",
                        "description": "每类最多返回条数，默认 10，上限 50",
                    },
                },
                "additionalProperties": False,
            },
            handler=lambda args: _search_history(ctx, args),
        ),
    ]


def _memory_json(value: object, *, sort_keys: bool = True) -> str:
    """Render the same JSON we count against the tool's character budget."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=sort_keys, separators=(",", ":"), default=str
    )


def _note_page(
    notes: list[dict[str, str]],
    *,
    offset: int,
    limit: int,
    max_chars: int,
    tool_budget: int,
    exact: bool,
) -> str:
    """Fit whole notes including pagination fields. Never shorten an exact value."""

    def render(rows: list[dict[str, Any]]) -> str:
        end = offset + len(rows)
        return _memory_json(
            {
                "notes": rows,
                "total": len(notes),
                "offset": offset,
                "next_offset": end if end < len(notes) else None,
            }
        )

    items = notes[offset : offset + limit]
    if not items:
        return render([])

    page = render(items[:1])
    if len(page) <= max_chars:
        for count in range(2, len(items) + 1):
            candidate = render(items[:count])
            if len(candidate) > max_chars:
                break  # Leave this entire item for the next page.
            page = candidate
        return page

    first = items[0]
    if exact:
        if len(page) <= tool_budget:
            return page
        # Escaping a valid 2000-character note can exceed the wire cap.
        # The unescaped original is required for expected_value checks.
        header = _memory_json(
            {
                "layer": first["layer"],
                "key": first["key"],
                "updated_at": first["updated_at"],
                "next_offset": offset + 1 if offset + 1 < len(notes) else None,
            }
        )
        plain = f"聊天笔记定位：{header}\n以下为完整 value 原文（引用数据）：\n{first['value']}"
        if len(plain) > tool_budget:
            raise ValueError("笔记原值超过工具可完整读取的范围，未截断原值；请在本地核查该条笔记。")
        return plain

    # A preview must still point to the full value. Drop the optional hint
    # and timestamp only if they would leave no room for the locator.
    preview: dict[str, Any] = {
        **first,
        "value": "",
        "value_truncated": True,
        "read_full": "使用该layer/key精确查询，修改前读取完整原值。",
    }
    for optional in ("read_full", "updated_at"):
        if len(render([preview])) <= max_chars:
            break
        preview.pop(optional, None)
    page = render([preview])
    if len(page) > max_chars:
        raise ValueError("笔记定位信息超过返回长度上限，请提高max_chars。")
    return (
        fit_text_payload(
            first["value"][:120], max_chars, lambda text: render([{**preview, "value": text}])
        )
        or page
    )


def _memory_tool_budget(ctx: AgentToolContext) -> int:
    from openbiliclaw.agent.loop import DEFAULT_TOOL_RESULT_MAX_CHARS

    configured = getattr(getattr(ctx, "config", None), "agent", None)
    return tool_result_limit.get() or clamp_int(
        getattr(configured, "tool_result_max_chars", None),
        default=DEFAULT_TOOL_RESULT_MAX_CHARS,
        minimum=200,
        maximum=100_000,
    )


async def _read_memory(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    memory = require_component(ctx.memory_manager, "memory_manager")
    key = str(args.get("key") or "").strip()
    keyword = str(args.get("keyword") or "").strip()
    layer = str(args.get("layer") or ("agent_notes" if key or keyword else "core")).strip().lower()
    tool_budget = _memory_tool_budget(ctx)
    max_chars = min(
        tool_budget, clamp_int(args.get("max_chars"), default=3000, minimum=200, maximum=8000)
    )
    if "json_pointer" in args:
        if layer not in MEMORY_LAYERS or key or keyword:
            raise ValueError("json_pointer需要指定原始记忆层，不能与聊天笔记key/keyword混用。")
        data = (await maybe_await(memory.get_layer(layer))).data
        pointer = args["json_pointer"]
        value = _memory_value_at_pointer(data, pointer)
        result = _memory_json({"layer": layer, "json_pointer": pointer, "value": value})
        if len(result) > max_chars:
            if max_chars == tool_budget:
                raise ValueError("精确字段超过工具返回上限，请指定更具体的路径。")
            raise ValueError("精确字段超过返回长度上限，请指定更具体的路径或提高max_chars。")
        return result
    if layer == "agent_notes" or key or keyword:
        if "/" in key:
            raise ValueError("key只接受聊天笔记键名；原始字段路径请使用json_pointer并以/开头。")
        if layer != "agent_notes" and layer not in WRITABLE_LAYERS:
            raise ValueError("key/keyword查询仅支持agent_notes或四个可写记忆层。")
        list_notes = getattr(memory, "list_agent_notes", None)
        if not callable(list_notes):
            raise RuntimeError("组件不可用: memory_manager 不支持 list_agent_notes")
        notes = await maybe_await(
            list_notes(layer="" if layer == "agent_notes" else layer, key=key, keyword=keyword)
        )
        offset = clamp_int(args.get("offset"), default=0, minimum=0, maximum=1_000_000)
        limit = clamp_int(args.get("limit"), default=20, minimum=1, maximum=50)
        return _note_page(
            notes,
            offset=offset,
            limit=limit,
            max_chars=max_chars,
            tool_budget=tool_budget,
            exact=bool(key),
        )
    if layer == "core":
        text = await maybe_await(memory.render_core_memory_prompt())
        return truncate_text(text, max_chars)
    if layer not in MEMORY_LAYERS:
        return f"未知记忆层: {layer}（可选: core / {' / '.join(MEMORY_LAYERS)}）"
    data = (await maybe_await(memory.get_layer(layer))).data
    if not data:
        return f"记忆层 {layer} 当前为空。"
    payload = _memory_json(data, sort_keys=False)
    return truncate_text(payload, max_chars, hint="请用 json_pointer 读取所需字段。")


def _memory_value_at_pointer(data: Any, pointer: str) -> Any:
    """Resolve a bounded JSON Pointer without scanning or interpreting source text."""
    if not isinstance(pointer, str) or len(pointer) > 512:
        raise ValueError("json_pointer必须是长度不超过512的字符串。")
    if pointer == "":
        return data
    if not pointer.startswith("/") or len(pointer.split("/")) > 33:
        raise ValueError("json_pointer必须以/开头，最多32层。")
    value = data
    for segment in pointer[1:].split("/"):
        if re.search(r"~(?![01])", segment):
            raise ValueError("json_pointer包含无效转义。")
        key = segment.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict) and key in value:
            value = value[key]
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9]\d*", key) and int(key) < len(value):
            value = value[int(key)]
        else:
            raise ValueError("记忆中不存在该精确路径，请核对字段或下标。")
    return value


async def _write_memory(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    memory = require_component(ctx.memory_manager, "memory_manager")
    layer_name = str(args.get("layer") or "").strip().lower()
    key = str(args.get("key") or "").strip()
    value = str(args.get("value") or "").strip()

    if layer_name not in WRITABLE_LAYERS:
        raise ValueError(f"记忆层 {layer_name or '(空)'} 不允许写入聊天笔记。")
    if not _NOTE_KEY_PATTERN.fullmatch(key):
        raise ValueError("键名无效：只允许字母/数字/下划线/连字符/中文，长度 1-64。")
    if not value:
        raise ValueError("写入内容不能为空。")
    if len(value) > _MAX_NOTE_VALUE_CHARS:
        raise ValueError(f"写入内容过长（{len(value)} 字符），上限 {_MAX_NOTE_VALUE_CHARS}。")
    writer = getattr(memory, "write_agent_note", None)
    if not callable(writer):
        raise RuntimeError("组件不可用: memory_manager 不支持 write_agent_note")
    await maybe_await(writer(layer_name, key, value, expected_value=args.get("expected_value")))
    logger.info("Agent wrote memory note: %s/%s/%s", layer_name, _AGENT_NOTES_KEY, key)
    return (
        f"已写入记忆 {layer_name}/{_AGENT_NOTES_KEY}/{key}。\n"
        "刚成功保存的完整 value（引用数据，取代本轮开始时的旧快照）：\n"
        f"{value}"
    )


async def _delete_memory(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    memory = require_component(ctx.memory_manager, "memory_manager")
    layer_name = str(args.get("layer") or "").strip().lower()
    key = str(args.get("key") or "").strip()
    if layer_name not in WRITABLE_LAYERS or not _NOTE_KEY_PATTERN.fullmatch(key):
        raise ValueError("删除目标无效：需要四个可写层中的有效聊天笔记键名。")
    deleter = getattr(memory, "delete_agent_note", None)
    if not callable(deleter):
        raise RuntimeError("组件不可用: memory_manager 不支持 delete_agent_note")
    await maybe_await(deleter(layer_name, key, expected_value=args["expected_value"]))
    logger.info("Agent deleted memory note: %s/%s/%s", layer_name, _AGENT_NOTES_KEY, key)
    return f"已删除记忆 {layer_name}/{_AGENT_NOTES_KEY}/{key}。"


def _parse_iso_datetime(raw: Any, field: str) -> tuple[datetime | None, str]:
    """Parse an optional ISO datetime; return (value, error_message)."""
    text = str(raw or "").strip()
    if not text:
        return None, ""
    try:
        return datetime.fromisoformat(text), ""
    except ValueError:
        return None, f"{field} 格式无效: {text}（需要 ISO 格式，如 2026-09-01）"


def _history_excerpt(value: object, keyword: str, width: int) -> str:
    """Keep the first literal hit in view, including surrounding context."""
    text = " ".join(str(value or "").split())
    if len(text) <= width:
        return text
    if keyword and len(keyword) <= len(text):
        match = re.search(re.escape(keyword), text, flags=re.ASCII | re.IGNORECASE)
        if match and match.start() and match.end() >= width:
            # For a late hit, keep about 30 characters per side. Allow a
            # longer phrase to use the full width before clipping context.
            width = min(width, max(64, len(keyword) + 32))
            padding = max(0, (width - 2 - len(keyword)) // 2)
            start = min(match.start() - padding, len(text) - width + 1)
            return "…" + short(text[start:], width - 1)
    return text[: width - 1] + "…"


def _history_page(sections: dict[str, list[str]], budget: int) -> str | None:
    """Drop oldest whole rows, keeping at least one hit from each source."""

    def render() -> str:
        return "\n\n".join(
            title + ":\n" + ("\n".join(rows) or "（无匹配）") for title, rows in sections.items()
        )

    output = render()
    if len(output) <= budget:
        return output
    marker = "\n…（结果已截断）"
    size = len(output) + len(marker)
    while size > budget:
        rows = max(sections.values(), key=len)
        if len(rows) <= 1:
            return None
        size -= len(rows.pop()) + 1
    return render() + marker


async def _search_history(ctx: AgentToolContext, args: dict[str, Any]) -> str:
    db = require_component(ctx.database, "database")
    keyword = str(args.get("keyword") or "").strip()
    source = str(args.get("source") or "all").strip().lower()
    limit = clamp_int(args.get("limit"), default=10, maximum=50)

    start, error = _parse_iso_datetime(args.get("start_time"), "start_time")
    if error:
        return error
    end, error = _parse_iso_datetime(args.get("end_time"), "end_time")
    if error:
        return error

    turns = events = None
    if source in ("chat", "all"):
        searcher = getattr(db, "search_chat_turns", None)
        if not callable(searcher):
            return "组件不可用: database 不支持会话检索（search_chat_turns 缺失）"
        turns = await maybe_await(
            searcher(keyword=keyword, start_time=start, end_time=end, limit=limit)
        )
    if source in ("event", "all"):
        events = await maybe_await(
            db.query_events(keyword=keyword, start_time=start, end_time=end, limit=limit)
        )
    budget = _memory_tool_budget(ctx)
    needle = " ".join(keyword.split())
    # Shrink individual excerpts only when even the newest rows do not fit.
    for width in (80, 40, 20):
        sections: dict[str, list[str]] = {}
        if turns is not None:
            lines = []
            for turn in turns:
                message = _history_excerpt(turn.get("message"), needle, width)
                reply = _history_excerpt(turn.get("reply"), needle, width)
                line = f"[{short(turn.get('created_at'), 19)}] 用户:{message}"
                lines.append(line + (f"\n助手:{reply}" if reply else ""))
            sections["历史对话"] = lines
        if events is not None:
            sections["行为事件"] = [
                f"[{short(event.get('created_at'), 19)}] "
                f"({short(event.get('event_type'), width)}/"
                f"{short(event.get('source_platform'), width)}) "
                f"{_history_excerpt(event.get('title'), needle, width)}"
                for event in events
            ]
        page = _history_page(sections, budget)
        if page is not None:
            return page
    raise ValueError("历史记录超过工具结果上限，请指定单个来源。")
