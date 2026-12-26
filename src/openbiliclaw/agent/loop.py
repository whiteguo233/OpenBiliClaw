"""Multi-hop agent loop for the 「聊一聊」 chat.

Extends the single-hop tool flow of ``SocraticDialogue._respond_with_tools``
into a bounded think → call → observe loop. Each hop is one tool decision,
with at most one corrective completion for a protocol-only text reply.
Tool calls are dispatched through a ``ToolRegistry`` (with JSON Schema
validation) and results are fed back until the model answers in text or the
step budget is exhausted.

The loop is an async generator of ``AgentEvent`` so the API layer (M2) can
stream thinking / tool_call / tool_result / final over SSE without waiting
for the whole run. With an approval gate wired (M7), hard_write calls are
intercepted into pending approvals instead of being executed.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from openbiliclaw.llm.base import LLMProviderError, LLMResponseError
from openbiliclaw.llm.service import LLMServiceError

from .research_followups import ordinal_sentence_request
from .research_turn import ResearchTurn
from .tool_text import ToolTextGuard, explicit_tool_requests, preserves_tool_text
from .tools.registry import tool_result_limit, tool_user_message, validate_tool_arguments

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Mapping

    from openbiliclaw.config import Config
    from openbiliclaw.llm.base import LLMResponse, LLMStreamChunk

    from .research_scope import SourceScope
    from .tools import ToolRegistry

logger = logging.getLogger(__name__)

DEFAULT_AGENT_LOOP_MAX_STEPS = 64
DEFAULT_TOOL_RESULT_MAX_CHARS = 4000
DEFAULT_TOOL_TIMEOUT_SECONDS = 60.0
DEFAULT_LOOP_TOTAL_TIMEOUT_SECONDS = 300.0
_MAX_TOOL_CALLS_PER_HOP = 16

AgentEventType = Literal[
    "thinking",
    "tool_call",
    "tool_result",
    "approval_request",
    "delta",
    "final",
    "step_limit_reached",
]

_STEP_LIMIT_WRAP_UP_INSTRUCTION = (
    "你已达到本次任务的步数上限，不能再调用任何工具。"
    "请根据目前已经获得的信息，直接向用户汇报：完成了什么、发现了什么、"
    "哪些还没做完，以及你建议的下一步。"
)

_APPROVAL_PENDING_FEEDBACK = (
    "此操作属于高风险写入（hard_write），必须经用户逐项审批，本次未执行。"
    "已生成待批准动作卡片（审批 ID: {approval_id}）。不要重复调用该工具；"
    "请直接继续回答用户，说明该动作已提交审批、等待用户在对话中批准，"
    "批准后系统会自动执行并反馈结果。"
)

_TOOL_TEXT_REPAIR_INSTRUCTION = (
    "上一次回复把工具调用 JSON 写进了正文，系统没有执行其中的调用，后续完成声明没有依据。"
    "需要工具时请使用已提供的工具调用协议发起独立调用，不使用 Markdown 代码块；"
    "已有足够信息时请直接回答用户。"
    "不要把 tool_call 或 tool_calls 协议 JSON 当作正文回复。"
)

_REPEATED_READ_INSTRUCTION = (
    "同一组只读工具和参数已经连续成功执行两次，结果完全相同。"
    "第三次相同读取没有执行。本轮不再提供工具，请根据已经获得的结果直接回答原请求，"
    "信息缺失时如实说明，不能把未完成的步骤说成已完成。"
)

_REPEATED_NONPROGRESS_INSTRUCTION = (
    "同一组工具调用已连续多次失败或处于待审批状态且没有新的进展。"
    "本轮不再提供工具，请根据当前已知结果直接向用户说明情况与下一步建议。"
)


class SupportsNativeToolCompletion(Protocol):
    """The slice of ``LLMService`` the agent loop depends on."""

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
    ) -> LLMResponse: ...

    def stream_complete_with_native_tools(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        caller: str = "",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        reasoning_effort: str | None = None,
        bypass_semaphore: bool = False,
    ) -> AsyncGenerator[LLMStreamChunk, None]: ...


class SupportsApprovalGate(Protocol):
    """The slice of ``ApprovalStore`` the agent loop depends on (M7).

    ``submit`` registers one pending approval and returns a record carrying
    an ``approval_id`` attribute. Implementations must never execute the
    tool — execution happens only via the approval endpoints.
    """

    def submit(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        summary: str,
        reason: str = "",
        impact: str = "",
        session: str = "",
        session_id: str = "",
        turn_id: str = "",
    ) -> Any: ...


@dataclass(frozen=True)
class AgentEvent:
    """One streamed step of the agent loop.

    ``type`` discriminates the payload: ``thinking`` (per-hop assistant
    text), ``tool_call`` (name + arguments + summary), ``tool_result``
    (truncated result text + ok flag), ``approval_request`` (M7: a
    hard_write call was intercepted and parked as a pending approval,
    carrying ``approval_id`` + ``impact``), ``delta`` (an incremental token
    fragment of the current hop's assistant text, for live rendering only —
    the authoritative text still arrives in ``thinking`` / ``final``),
    ``final`` (the reply text) and ``step_limit_reached`` (emitted once
    before the wrap-up ``final``).
    """

    type: AgentEventType
    step: int = 0
    text: str = ""
    tool_name: str = ""
    arguments: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    ok: bool = True
    truncated: bool = False
    approval_id: str = ""
    impact: str = ""
    caption_track: dict[str, object] | None = None
    research_incomplete: bool = False
    research_screened_urls: list[str] | None = None
    research_snapshot: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize for SSE / JSON transport (M2 wires this into /api/chat)."""
        data: dict[str, Any] = {"type": self.type, "step": self.step}
        if self.text:
            data["text"] = self.text
        if self.tool_name:
            data["tool_name"] = self.tool_name
        if self.arguments:
            data["arguments"] = self.arguments
        if self.summary:
            data["summary"] = self.summary
        if self.approval_id:
            data["approval_id"] = self.approval_id
        if self.impact:
            data["impact"] = self.impact
        if self.research_snapshot:
            data["research_snapshot"] = self.research_snapshot
        if self.research_screened_urls is not None:
            data["research_screened_urls"] = self.research_screened_urls
        if self.research_incomplete:
            data["research_incomplete"] = True
        if self.type == "tool_result":
            data["ok"] = self.ok
            data["truncated"] = self.truncated
            if self.caption_track:
                data["caption_track"] = self.caption_track
        return data


@dataclass(frozen=True)
class _NormalizedToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    arguments_raw: str


def _call_event(call: _NormalizedToolCall, step: int) -> AgentEvent:
    return AgentEvent(
        type="tool_call",
        step=step,
        tool_name=call.name,
        arguments=call.arguments,
        summary=_summarize_tool_call(call.name, call.arguments),
    )


class AgentLoop:
    """Bounded multi-hop tool-calling loop."""

    def __init__(
        self,
        llm: SupportsNativeToolCompletion,
        tools: ToolRegistry,
        *,
        max_steps: int = DEFAULT_AGENT_LOOP_MAX_STEPS,
        tool_result_max_chars: int = DEFAULT_TOOL_RESULT_MAX_CHARS,
        caller: str = "agent.loop",
        temperature: float = 0.7,
        max_tokens: int = 4096,
        bypass_semaphore: bool = False,
        approval_gate: SupportsApprovalGate | None = None,
        tool_timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
        total_timeout_seconds: float = DEFAULT_LOOP_TOTAL_TIMEOUT_SECONDS,
    ) -> None:
        self._llm = llm
        self._tools = tools
        self._max_steps = max(1, int(max_steps))
        self._tool_result_max_chars = max(200, int(tool_result_max_chars))
        self._caller = caller
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._bypass_semaphore = bypass_semaphore
        self._approval_gate = approval_gate
        self._tool_timeout_seconds = max(0.05, float(tool_timeout_seconds))
        self._total_timeout_seconds = max(0.05, float(total_timeout_seconds))

    @classmethod
    def from_config(
        cls,
        llm: SupportsNativeToolCompletion,
        tools: ToolRegistry,
        config: Config,
        **overrides: Any,
    ) -> AgentLoop:
        """Build a loop whose budgets come from the ``[agent]`` config section."""
        agent_config = getattr(config, "agent", None)
        max_steps = int(getattr(agent_config, "loop_max_steps", DEFAULT_AGENT_LOOP_MAX_STEPS))
        result_chars = int(
            getattr(agent_config, "tool_result_max_chars", DEFAULT_TOOL_RESULT_MAX_CHARS)
        )
        kwargs: dict[str, Any] = {
            "max_steps": max_steps,
            "tool_result_max_chars": result_chars,
        }
        kwargs.update(overrides)
        return cls(llm, tools, **kwargs)

    @property
    def max_steps(self) -> int:
        return self._max_steps

    async def run(
        self,
        *,
        system_instruction: str,
        user_message: str,
        original_user_message: str | None = None,
        saved_scope: str = "",
        sources: SourceScope | None = None,
        reference_url: str = "",
        purchase_context: str = "",
        fixed_synthesis_instruction: str = "",
        history: list[dict[str, str]] | None = None,
        tools: ToolRegistry | None = None,
        approval_context: Mapping[str, str] | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Run the loop, yielding one event per observable step.

        ``tools`` optionally overrides the registry for this run (e.g. a
        per-skill whitelist subset). LLM failures propagate to the caller;
        tool failures are fed back to the model as error results.

        ``original_user_message`` carries the unadorned user request when
        ``user_message`` includes reference data or locale instructions.
        Output policy must not mistake those additions for a user request
        to display literal tool JSON. Direct callers can omit it.

        ``fixed_synthesis_instruction`` optionally replaces the dialogue layer
        only for a tool-free fixed-link synthesis. Research rules still apply.

        M7 approval gate: when an ``approval_gate`` is wired, hard_write
        tool calls are NOT executed. Each one is submitted to the gate,
        streamed as an ``approval_request`` event, and answered to the
        model with an "awaiting approval" tool result so the turn can
        finish; the user then executes it via the approval endpoints.
        ``approval_context`` carries session/session_id/turn_id onto the
        approval record. Without a gate the legacy direct-execution
        behavior is preserved.
        """
        registry = tools if tools is not None else self._tools
        raw_request = user_message if original_user_message is None else original_user_message
        research = ResearchTurn(
            raw_request,
            registry,
            sources=sources,
            saved_scope=saved_scope,
            reference_url=reference_url,
            purchase_context=purchase_context,
        )
        from .research_scope import forbids_network_evidence

        if research.screening.requires_metric_evidence(raw_request) and (
            research.sources.no_web or forbids_network_evidence(raw_request)
        ):
            from .research_screening import OFFLINE_METRIC_REPLY

            yield AgentEvent(type="final", text=OFFLINE_METRIC_REPLY, research_incomplete=True)
            return
        if ordinal_sentence_request(raw_request) and (
            not research.followups.reference_url or not research.sources.allows_url(reference_url)
        ):
            yield AgentEvent(
                type="final",
                text=(
                    "无法确定你指的是哪一份原文。请贴出那一项的链接，我会只核对那一份。"
                    if not reference_url
                    else "当前来源范围不允许打开这条原文，我没有读取其他来源。"
                ),
                research_incomplete=True,
            )
            return
        if initial_reply := research.initial_answer():
            yield AgentEvent(type="final", text=initial_reply, research_incomplete=True)
            return
        registry = research.registry
        system_instruction += research.instructions
        tool_schemas = registry.llm_schemas()
        approval_context = dict(approval_context or {})
        tool_names = {str(schema["function"]["name"]) for schema in tool_schemas}
        preserve_tool_text = preserves_tool_text(raw_request)
        required_tools = explicit_tool_requests(raw_request, tool_names)
        followups = research.followups
        if followups.enumerate:
            required_tools.add("search_local_content")
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_instruction},
            *(dict(item) for item in (history or [])),
            {"role": "user", "content": user_message},
        ]

        research_deadline = asyncio.get_running_loop().time() + research.turn_model_deadline
        step = 0
        started_at = time.monotonic()
        deadline = started_at + self._total_timeout_seconds
        previous_read_round: tuple[str, tuple[str, ...]] | None = None
        repeated_read_plan: str | None = None
        previous_nonprogress_round: tuple[str, tuple[str, ...]] | None = None
        repeated_nonprogress_plan: str | None = None
        submitted_approvals: dict[str, str] = {}
        while step < self._max_steps:
            if time.monotonic() >= deadline:
                logger.warning(
                    "Agent loop total timeout reached after %.1fs (step=%d)",
                    time.monotonic() - started_at,
                    step,
                )
                yield AgentEvent(
                    type="step_limit_reached",
                    step=step,
                    text=f"本次任务已达到总执行时限（{self._total_timeout_seconds:g} 秒）。",
                )
                yield AgentEvent(
                    type="final",
                    step=step,
                    text="本次任务耗时超过上限，已停止继续调用工具。上面的中间结果均已保留，请根据需要缩小范围或稍后重试。",
                )
                return
            step += 1
            terminal: list[LLMResponse] = []
            reasoning_details: list[dict[str, Any]] | None = None
            scheduled = research.next_batch(self._max_steps - step + 1)
            if scheduled:
                calls = [
                    _NormalizedToolCall(f"research_{step + i}", name, arguments, "")
                    for i, (name, arguments) in enumerate(scheduled)
                ]
                text = ""
                reasoning = ""
            elif not required_tools and (screened := research.screening_answer()):
                # Observations and user filters are enough; no synthesis call
                # can improve their factual content or overwrite the evidence.
                yield AgentEvent(
                    type="final",
                    step=step,
                    text=screened,
                    research_screened_urls=research.screening.filtered_urls(),
                    research_snapshot=research.screening.snapshot(),
                )
                return
            elif not required_tools and research.incomplete_fixed_plan:
                yield AgentEvent(
                    type="final", step=step, text=research.partial(), research_incomplete=True
                )
                return
            else:
                available = research.schemas(tool_schemas, required_tools)
                hop_messages = messages
                fixed = research.synthesis_only and not required_tools
                if fixed and fixed_synthesis_instruction:
                    # Keep every tool page, history entry and citation repair intact.
                    hop_messages = [
                        {
                            "role": "system",
                            "content": fixed_synthesis_instruction + research.instructions,
                        },
                        *messages[1:],
                    ]
                # Only the model sees the template. A repair already carries it.
                if fixed and not research.citation_only and (guide := research.citation_guide()):
                    hop_messages = [*hop_messages, {"role": "user", "content": guide}]
                try:
                    # Bound provider admission too; a busy/never-serving model
                    # can stall before any source or token has been obtained.
                    timeout = (
                        min(
                            research.synthesis_timeout,
                            research_deadline - asyncio.get_running_loop().time(),
                        )
                        if research.guarded and not required_tools
                        else None
                    )
                    if timeout is not None and timeout <= 0:
                        raise TimeoutError
                    async with (
                        asyncio.timeout(timeout),
                        aclosing(
                            self._stream_hop(
                                hop_messages,
                                available,
                                step=step,
                                terminal=terminal,
                                tool_names=tool_names,
                                preserve_tool_text=preserve_tool_text,
                                required_tools=required_tools,
                            )
                        ) as hop,
                    ):
                        async for delta_event in hop:
                            if not research.guarded or delta_event.type != "delta":
                                yield delta_event
                except (LLMProviderError, LLMServiceError, TimeoutError) as exc:
                    if (
                        required_tools
                        or not research.guarded
                        or (not research.can_salvage and not isinstance(exc, TimeoutError))
                    ):
                        raise
                    yield AgentEvent(
                        type="final",
                        step=step,
                        text=research.partial(synthesis_failed=True) + "\n模型服务未完成后续核对。",
                        research_incomplete=True,
                    )
                    return
                response = terminal[0]
                text = (response.content or "").strip()
                reasoning = response.reasoning_content or ""
                reasoning_details = response.reasoning_details
                calls = self._normalize_tool_calls(response)
                if calls and research.synthesis_only and not required_tools:
                    # A provider may emit calls despite receiving no tools. A
                    # fixed-source synthesis never grants another read.
                    calls, text = [], ""
            if not calls:
                if research.guarded:
                    checked_reply, correction = research.finish(text)
                    if correction:
                        messages.append({"role": "user", "content": correction})
                        continue
                    yield AgentEvent(
                        type="final",
                        step=step,
                        text=checked_reply,
                        research_screened_urls=research.screening.filtered_urls(),
                        research_snapshot=research.screening.snapshot(),
                    )
                    return
                note = followups.material_note(text)
                if note:
                    yield AgentEvent(type="delta", step=step, text=note)
                yield AgentEvent(type="final", step=step, text=text + note)
                return
            if len(calls) > _MAX_TOOL_CALLS_PER_HOP:
                logger.warning(
                    "Agent hop truncated excessive tool calls: %d -> %d",
                    len(calls),
                    _MAX_TOOL_CALLS_PER_HOP,
                )
                calls = calls[:_MAX_TOOL_CALLS_PER_HOP]
            plan = json.dumps(
                [[call.name, call.arguments] for call in calls], sort_keys=True, ensure_ascii=False
            )
            # Nov 7 live 8B repeated the same successful read_memory 11 times
            # before timing out. Two identical successful read rounds plus a
            # third identical plan demonstrate no progress; changing results,
            # arguments, other tools, errors and writes do not trip this bound.
            if plan == repeated_read_plan:
                if required_tools:
                    raise LLMResponseError(
                        "Repeated reads left explicitly requested tools uncalled."
                    )
                if research.guarded:
                    yield AgentEvent(
                        type="final", step=step, text=research.partial(), research_incomplete=True
                    )
                    return
                logger.warning("Agent stopped repeated reads")
                yield AgentEvent(
                    type="thinking", step=step, text="读取结果没有变化，正在汇总已有信息。"
                )
                terminal = []
                async for event in self._stream_hop(
                    [*messages, {"role": "user", "content": _REPEATED_READ_INSTRUCTION}],
                    [],
                    step=step,
                    terminal=terminal,
                    tool_names=tool_names,
                    preserve_tool_text=preserve_tool_text,
                ):
                    yield event
                answer = terminal[0]
                if answer.tool_calls or not answer.content.strip():
                    raise LLMResponseError("Model failed to summarize after repeated reads.")
                note = followups.material_note(answer.content)
                if note:
                    yield AgentEvent(type="delta", step=step, text=note)
                yield AgentEvent(type="final", step=step, text=answer.content.strip() + note)
                return
            if plan == repeated_nonprogress_plan:
                logger.warning(
                    "Agent stopped repeated non-progress/hard_write tool calls (model=%s)",
                    response.model,
                )
                yield AgentEvent(
                    type="thinking",
                    step=step,
                    text="连续重复的工具调用没有新进展，正在汇总当前状态。",
                )
                terminal = []
                try:
                    async for event in self._stream_hop(
                        [*messages, {"role": "user", "content": _REPEATED_NONPROGRESS_INSTRUCTION}],
                        [],
                        step=step,
                        terminal=terminal,
                        tool_names=tool_names,
                        preserve_tool_text=preserve_tool_text,
                    ):
                        yield event
                    wrap_answer = (terminal[0].content or "").strip() if terminal else ""
                except Exception:
                    wrap_answer = ""
                yield AgentEvent(
                    type="final",
                    step=step,
                    text=wrap_answer
                    or "工具调用连续未取得新进展或已提交审批等待确认，已停止重复尝试。",
                )
                return
            # Assistant text accompanying tool calls is intermediate
            # reasoning, not the reply — surface it as a thinking step.
            if text and not research.guarded:
                yield AgentEvent(type="thinking", step=step, text=text)

            messages.append(self._assistant_message(text, calls, reasoning, reasoning_details))
            only_reads = True
            nonprogress_round = True
            round_results: list[str] = []
            # Only independent automatic read-only searches can run together.
            # Use distinct step IDs so live and replayed events pair with the
            # right channel even when several calls have the same tool name.
            parallel = len(scheduled) > 1
            if parallel:
                from .tools.registry import ToolResult

                async def _run_parallel_tool(name: str, args: dict[str, Any]) -> ToolResult:
                    remaining_total = max(0.01, deadline - time.monotonic())
                    call_timeout = min(self._tool_timeout_seconds, remaining_total)
                    try:
                        return await asyncio.wait_for(
                            research.dispatch(name, args),
                            timeout=call_timeout,
                        )
                    except TimeoutError:
                        logger.warning("Agent loop tool timeout (%.1fs): %s", call_timeout, name)
                        return ToolResult(
                            ok=False,
                            content=f"工具 {name} 执行超时（超过 {call_timeout:g} 秒）。",
                            error="tool_timeout",
                        )

                for i, call in enumerate(calls):
                    yield _call_event(call, step + i)
                message_token = tool_user_message.set(raw_request)
                limit_token = tool_result_limit.set(self._tool_result_max_chars)
                try:
                    async with asyncio.TaskGroup() as group:
                        pending = [
                            group.create_task(_run_parallel_tool(c.name, c.arguments))
                            for c in calls
                        ]
                finally:
                    tool_result_limit.reset(limit_token)
                    tool_user_message.reset(message_token)
            for i, call in enumerate(calls):
                if parallel:
                    if i:
                        step += 1
                else:
                    yield _call_event(call, step)
                tool = registry.get(call.name)
                if tool is not None:
                    # An attempt (including a validation error or an approval
                    # request) is evidence. Never replay a write to obtain a
                    # successful result just to satisfy this requirement.
                    required_tools.discard(call.name)
                if tool is None or tool.permission_level != "read":
                    only_reads = False
                if (
                    tool is not None
                    and tool.permission_level == "hard_write"
                    and self._approval_gate is not None
                ):
                    errors = validate_tool_arguments(tool.parameters, call.arguments)
                    if errors:
                        content = "参数校验失败: " + "；".join(errors)
                        round_results.append(hashlib.sha256(content.encode()).hexdigest())
                        yield AgentEvent(
                            type="tool_result",
                            step=step,
                            tool_name=call.name,
                            text=content,
                            ok=False,
                        )
                        messages.append(
                            {"role": "tool", "tool_call_id": call.id, "content": content}
                        )
                        continue
                    dedup_key = json.dumps(
                        [call.name, call.arguments], sort_keys=True, ensure_ascii=False, default=str
                    )
                    existing_approval_id = submitted_approvals.get(dedup_key)
                    if existing_approval_id:
                        content = _APPROVAL_PENDING_FEEDBACK.format(
                            approval_id=existing_approval_id
                        )
                        round_results.append(hashlib.sha256(content.encode()).hexdigest())
                        yield AgentEvent(
                            type="tool_result",
                            step=step,
                            tool_name=call.name,
                            text=content,
                            ok=True,
                        )
                        messages.append(
                            {"role": "tool", "tool_call_id": call.id, "content": content}
                        )
                        continue
                    content = ""
                    summary = _summarize_tool_call(call.name, call.arguments)
                    try:
                        if tool.approval_summary is not None:
                            resolved_summary = tool.approval_summary(dict(call.arguments))
                            if (
                                not isinstance(resolved_summary, str)
                                or not resolved_summary.strip()
                            ):
                                raise ValueError("审批摘要为空，操作未执行")
                            summary = resolved_summary.strip()
                        fingerprint = ""
                        if tool.approval_fingerprint is not None:
                            fingerprint = str(tool.approval_fingerprint(dict(call.arguments)) or "")
                        submit_kwargs: dict[str, Any] = {
                            "tool_name": call.name,
                            "arguments": call.arguments,
                            "summary": summary,
                            "reason": str(call.arguments.get("reason") or ""),
                            "impact": tool.impact_hint,
                            "session": str(approval_context.get("session", "")),
                            "session_id": str(approval_context.get("session_id", "")),
                            "turn_id": str(approval_context.get("turn_id", "")),
                        }
                        if fingerprint:
                            try:
                                sig = inspect.signature(self._approval_gate.submit)
                                if "content_fingerprint" in sig.parameters or any(
                                    p.kind == inspect.Parameter.VAR_KEYWORD
                                    for p in sig.parameters.values()
                                ):
                                    submit_kwargs["content_fingerprint"] = fingerprint
                            except (TypeError, ValueError):
                                pass
                        record = self._approval_gate.submit(**submit_kwargs)
                        approval_id = str(getattr(record, "approval_id", "") or "")
                        if approval_id:
                            submitted_approvals[dedup_key] = approval_id
                    except Exception as exc:
                        logger.exception("Approval gate submission failed: %s", call.name)
                        content = f"审批登记失败，操作未执行: {exc}"
                        round_results.append(hashlib.sha256(content.encode()).hexdigest())
                        yield AgentEvent(
                            type="tool_result",
                            step=step,
                            tool_name=call.name,
                            text=content,
                            ok=False,
                        )
                    else:
                        yield AgentEvent(
                            type="approval_request",
                            step=step,
                            tool_name=call.name,
                            arguments=call.arguments,
                            summary=summary,
                            approval_id=approval_id,
                            impact=tool.impact_hint,
                        )
                        content = _APPROVAL_PENDING_FEEDBACK.format(approval_id=approval_id)
                        round_results.append(hashlib.sha256(content.encode()).hexdigest())
                        yield AgentEvent(
                            type="tool_result",
                            step=step,
                            tool_name=call.name,
                            text=content,
                            ok=True,
                        )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": content,
                        }
                    )
                    continue
                if parallel:
                    result = pending[i].result()
                else:
                    remaining_total = max(0.01, deadline - time.monotonic())
                    call_timeout = min(self._tool_timeout_seconds, remaining_total)
                    message_token = tool_user_message.set(raw_request)
                    limit_token = tool_result_limit.set(self._tool_result_max_chars)
                    try:
                        result = await asyncio.wait_for(
                            research.dispatch(call.name, call.arguments),
                            timeout=call_timeout,
                        )
                    except TimeoutError:
                        from .tools.registry import ToolResult

                        logger.warning(
                            "Agent loop tool timeout (%.1fs): %s", call_timeout, call.name
                        )
                        result = ToolResult(
                            ok=False,
                            content=f"工具 {call.name} 执行超时（超过 {call_timeout:g} 秒）。",
                            error="tool_timeout",
                        )
                    finally:
                        tool_result_limit.reset(limit_token)
                        tool_user_message.reset(message_token)
                content, truncated = self._truncate_result(result.content)
                ordered_titles = research.observe(
                    call.name, call.arguments, result, result_visible=not truncated
                )
                only_reads = only_reads and result.ok
                if result.ok:
                    nonprogress_round = False
                round_results.append(hashlib.sha256(result.content.encode()).hexdigest())
                if not result.ok:
                    logger.info(
                        "Agent loop tool failure (%s): %s -> %s",
                        result.error,
                        call.name,
                        content,
                    )
                yield AgentEvent(
                    type="tool_result",
                    step=step,
                    tool_name=call.name,
                    text=content,
                    ok=result.ok,
                    summary="未执行 · 超出本轮范围"
                    if result.error == "source_scope"
                    else research.channels.summary(call.name, call.arguments),
                    caption_track=research.caption_attachment(call.name, call.arguments)
                    if result.ok and not truncated
                    else None,
                    truncated=truncated,
                )
                if ordered_titles:
                    # The exact cursor page remains available in the trace. Give the
                    # model the real cross-page order for its final selection.
                    page = json.loads(result.content)
                    page["titles_in_requested_order"] = ordered_titles
                    ordered_page = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
                    if len(ordered_page) <= self._tool_result_max_chars:
                        content = ordered_page
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": content,
                    }
                )
            if not required_tools and (answer_text := research.early_answer()):
                yield AgentEvent(type="final", step=step, text=answer_text)
                return
            read_round = (plan, tuple(round_results)) if only_reads else None
            repeated_read_plan = (
                plan if read_round is not None and read_round == previous_read_round else None
            )
            previous_read_round = read_round

            curr_nonprogress = (plan, tuple(round_results)) if nonprogress_round else None
            repeated_nonprogress_plan = (
                plan
                if curr_nonprogress is not None and curr_nonprogress == previous_nonprogress_round
                else None
            )
            previous_nonprogress_round = curr_nonprogress

        yield AgentEvent(
            type="step_limit_reached",
            step=self._max_steps,
            text=f"已达到本次任务的步数上限（{self._max_steps} 跳）。",
        )
        wrap_instruction = _STEP_LIMIT_WRAP_UP_INSTRUCTION
        if followups.pending:
            wrap_instruction += "还有材料未读完，须明确报告当前是部分结果。"
        messages.append({"role": "user", "content": wrap_instruction})
        if required_tools:
            raise LLMResponseError("Step limit left explicitly requested tools uncalled.")
        if research.guarded:
            yield AgentEvent(
                type="final",
                step=self._max_steps,
                text=research.partial(),
                research_incomplete=True,
                research_screened_urls=research.screening.filtered_urls(),
                research_snapshot=research.screening.snapshot(),
            )
            return
        try:
            terminal = []
            async for delta_event in self._stream_hop(
                messages,
                [],
                step=self._max_steps,
                terminal=terminal,
                tool_names=tool_names,
                preserve_tool_text=preserve_tool_text,
            ):
                yield delta_event
            wrap_up_text = (terminal[0].content or "").strip()
        except Exception:
            logger.exception("Agent loop wrap-up completion failed.")
            wrap_up_text = ""
        if not wrap_up_text:
            wrap_up_text = (
                "这次任务已经跑到了步数上限，我先把目前的进展同步给你："
                "上面的每一步工具调用和结果都在对话里，"
                "还没完成的部分建议你告诉我继续，我会接着做。"
            )
        note = followups.material_note(wrap_up_text)
        if note:
            yield AgentEvent(type="delta", step=self._max_steps, text=note)
        yield AgentEvent(type="final", step=self._max_steps, text=wrap_up_text + note)

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        return await self._llm.complete_with_native_tools(
            messages=messages,
            tools=tools,
            caller=self._caller,
            temperature=self._temperature,
            max_tokens=self._max_tokens,
            bypass_semaphore=self._bypass_semaphore,
        )

    async def _stream_hop(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        step: int,
        terminal: list[LLMResponse],
        tool_names: set[str],
        preserve_tool_text: bool,
        required_tools: set[str] | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Run one loop hop, yielding ``delta`` events as content streams in.

        The aggregated response is deposited into ``terminal`` (one item);
        ``tool_calls`` deltas never surface as events — only visible content
        text does. Services without ``stream_complete_with_native_tools``
        (older duck-typed doubles) fall back to the one-shot ``_complete``.
        """
        stream_fn = getattr(self._llm, "stream_complete_with_native_tools", None)
        attempt_messages = messages
        attempt_tools = tools
        # One correction for missing call evidence or a protocol-only answer.
        # Never turn text into actions or replay a previously executed tool.
        for attempt in range(2):
            response: LLMResponse | None = None
            display = ToolTextGuard(tool_names, preserve=preserve_tool_text)
            emitted_text = False
            # A live 4B correction claimed a successful read without executing
            # it. Until any tool result exists, that correction must produce
            # an actual protocol call or fail. Hold its text until validation.
            needs_tool_evidence = bool(required_tools) or (
                attempt > 0 and bool(tools) and not any(m.get("role") == "tool" for m in messages)
            )
            deferred_deltas: list[str] = []
            if not callable(stream_fn):
                response = await self._complete(attempt_messages, attempt_tools)
            else:
                async with aclosing(
                    stream_fn(
                        messages=attempt_messages,
                        tools=attempt_tools,
                        caller=self._caller,
                        temperature=self._temperature,
                        max_tokens=self._max_tokens,
                        bypass_semaphore=self._bypass_semaphore,
                    )
                ) as stream:
                    async for chunk in stream:
                        if chunk.delta:
                            text = display.feed(chunk.delta)
                            if text:
                                if needs_tool_evidence:
                                    deferred_deltas.append(text)
                                else:
                                    emitted_text = emitted_text or bool(text.strip())
                                    yield AgentEvent(type="delta", step=step, text=text)
                        if chunk.response is not None:
                            response = chunk.response
                tail = display.finish()
                if tail:
                    if needs_tool_evidence:
                        deferred_deltas.append(tail)
                    else:
                        emitted_text = emitted_text or bool(tail.strip())
                        yield AgentEvent(type="delta", step=step, text=tail)
            if response is None:
                raise LLMResponseError("Streaming hop ended without a terminal response.")
            # Terminal text is authoritative and may differ from the deltas.
            # Use the same guard for final/history/learning, including one-shot
            # doubles, without mutating the provider's response or usage record.
            final = ToolTextGuard(tool_names, preserve=preserve_tool_text)
            content = final.feed(response.content) + final.finish()
            if final.dropped or display.dropped:
                logger.warning("Agent suppressed tool protocol text (model=%s)", response.model)
            if final.dropped:
                response = replace(response, content=content.rstrip())
                if not response.content.strip() and not response.tool_calls:
                    if attempt == 0 and not emitted_text:
                        attempt_messages = [
                            *messages,
                            {"role": "user", "content": _TOOL_TEXT_REPAIR_INSTRUCTION},
                        ]
                        continue
                    raise LLMResponseError("Model returned tool protocol text without an answer.")
            if needs_tool_evidence and not response.tool_calls:
                if required_tools and attempt == 0:
                    if any(m.get("role") == "tool" for m in messages):
                        # Nov 7 live 4B confused submitting an approval with
                        # describing it. A focused corrective schema recovered
                        # the named remaining action without replaying reads.
                        # Keep all tools initially so dependencies remain usable.
                        attempt_tools = [
                            schema
                            for schema in tools
                            if schema["function"]["name"] in required_tools
                        ]
                    attempt_messages = [
                        *messages,
                        {
                            "role": "user",
                            "content": (
                                "用户明确要求调用以下工具，但本轮尚无这些工具的调用记录："
                                + ", ".join(sorted(required_tools))
                                + "。请使用已提供的工具调用协议发起所需调用；"
                                "不得声称已经读取或完成。已有工具结果不要重复执行。"
                            ),
                        },
                    ]
                    continue
                raise LLMResponseError("Model correction has no tool evidence for its answer.")
            for text in deferred_deltas:
                yield AgentEvent(type="delta", step=step, text=text)
            terminal.append(response)
            return

    @staticmethod
    def _normalize_tool_calls(response: LLMResponse) -> list[_NormalizedToolCall]:
        calls: list[_NormalizedToolCall] = []
        for index, raw in enumerate(response.tool_calls or []):
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "").strip()
            arguments = raw.get("arguments")
            calls.append(
                _NormalizedToolCall(
                    id=str(raw.get("id") or f"call_{index}"),
                    name=name,
                    arguments=arguments if isinstance(arguments, dict) else {},
                    arguments_raw=str(raw.get("arguments_raw") or ""),
                )
            )
        return calls

    @staticmethod
    def _assistant_message(
        text: str,
        calls: list[_NormalizedToolCall],
        reasoning_content: str = "",
        reasoning_details: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return {
            **({"reasoning_content": reasoning_content} if reasoning_content else {}),
            **({"reasoning_details": reasoning_details} if reasoning_details else {}),
            "role": "assistant",
            "content": text,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments_raw
                        or json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for call in calls
            ],
        }

    def _truncate_result(self, content: str) -> tuple[str, bool]:
        if len(content) <= self._tool_result_max_chars:
            return content, False
        marker = "…（结果已截断）"
        return content[: self._tool_result_max_chars - len(marker)] + marker, True


def _summarize_tool_call(name: str, arguments: dict[str, Any], *, max_chars: int = 120) -> str:
    """One-line human summary of a tool call for the collapsed step view."""
    if name == "search_local_content":
        labels = {"favorite": "收藏", "watch_later": "稍后再看"}
        label = labels.get(str(arguments.get("scope", "")), "本地资料")
        verb = "继续查找" if arguments.get("after") else "查找"
        query = f" · {arguments['query']}" if arguments.get("query") else ""
        return f"{verb}{label}{query}"[:max_chars]
    if name == "search_platform_content":
        return f"搜索 {arguments.get('platform', '')} · {arguments.get('query', '')}"[:max_chars]
    if name == "read_content":
        from urllib.parse import urlsplit

        try:
            source = urlsplit(str(arguments.get("url", ""))).hostname
        except ValueError:
            source = ""
        return f"阅读原文 · {source or arguments.get('item_key') or '本地资料'}"[:max_chars]
    if name == "probe_web_source":
        return f"探测网站 {arguments.get('url', '')}"[:max_chars]
    if name == "create_source" and arguments.get("source_type", "web") == "web":
        label = str(arguments.get("name") or "Web 网站")[:40]
        strategy = arguments.get("strategy", "feed")
        return f"添加网站「{label}」({strategy})：{arguments.get('url', '')}"[:max_chars]
    if arguments:
        args_text = ", ".join(f"{key}={value!r}" for key, value in arguments.items())
        summary = f"{name}({args_text})"
    else:
        summary = f"{name}()"
    if len(summary) > max_chars:
        summary = summary[: max_chars - 1] + "…"
    return summary
