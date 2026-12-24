"""PromptOptimizer — attribution-driven prompt and parameter optimization.

Maps evaluation deviations back to specific prompts/parameters,
generates targeted modifications (exploit), or random perturbations (explore).
Supports commit/rollback for safe experimentation.
"""

from __future__ import annotations

import ast
import hashlib
import io
import json
import logging
import random
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

from openbiliclaw.eval.evaluator import FIELD_TO_PARAM, FieldScore
from openbiliclaw.llm.sponsored_router import complete_project_task

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Parameter space
# ---------------------------------------------------------------------------


@dataclass
class ContinuousParam:
    """A numeric parameter that can be optimized via perturbation."""

    name: str
    file_path: str
    accessor: str  # dot-path to the value (e.g., "decay_factor_per_week")
    current: float = 0.0
    min_val: float = 0.0
    max_val: float = 1.0
    step: float = 0.05


@dataclass
class PromptParam:
    """A prompt template parameter optimized via LLM rewrite."""

    name: str
    file_path: str
    function_name: str
    current_hash: str = ""


@dataclass
class ParamChange:
    """A single parameter modification."""

    param_name: str
    change_type: str  # "continuous" / "prompt"
    old_value: object = None
    new_value: object = None
    description: str = ""
    file_path: str = ""


# ---------------------------------------------------------------------------
# Default parameter registry
# ---------------------------------------------------------------------------

_SRC = "src/openbiliclaw"

# Files the optimizer is allowed to modify (whitelist)
MODIFIABLE_FILES: list[str] = [
    f"{_SRC}/llm/prompts.py",
    f"{_SRC}/soul/layer_updaters.py",
    f"{_SRC}/soul/preference_analyzer.py",
    f"{_SRC}/soul/profile_builder.py",
    f"{_SRC}/soul/profile.py",
    f"{_SRC}/soul/pipeline.py",
    f"{_SRC}/soul/engine.py",
    f"{_SRC}/recommendation/engine.py",
    f"{_SRC}/recommendation/curator.py",
    f"{_SRC}/discovery/strategies/search.py",
    f"{_SRC}/discovery/strategies/trending.py",
    f"{_SRC}/discovery/strategies/related_chain.py",
    f"{_SRC}/discovery/strategies/explore.py",
]

DEFAULT_CONTINUOUS_PARAMS: list[ContinuousParam] = [
    ContinuousParam(
        name="interest_decay_factor",
        file_path=f"{_SRC}/soul/preference_analyzer.py",
        accessor="decay_factor_per_week",
        current=0.9,
        min_val=0.7,
        max_val=0.99,
        step=0.03,
    ),
    ContinuousParam(
        name="candidate_confidence_threshold",
        file_path=f"{_SRC}/soul/engine.py",
        accessor="_candidate_ready_for_learning.confidence",
        current=0.8,
        min_val=0.5,
        max_val=0.95,
        step=0.05,
    ),
    ContinuousParam(
        name="candidate_occurrence_threshold",
        file_path=f"{_SRC}/soul/engine.py",
        accessor="_candidate_ready_for_learning.occurrences",
        current=2.0,
        min_val=1.0,
        max_val=5.0,
        step=1.0,
    ),
]

DEFAULT_PROMPT_PARAMS: list[PromptParam] = [
    PromptParam(
        name="preference_analysis_prompt",
        file_path=f"{_SRC}/llm/prompts.py",
        function_name="build_preference_analysis_prompt",
    ),
    PromptParam(
        name="soul_profile_prompt",
        file_path=f"{_SRC}/llm/prompts.py",
        function_name="build_soul_profile_prompt",
    ),
    PromptParam(
        name="awareness_prompt",
        file_path=f"{_SRC}/llm/prompts.py",
        function_name="build_awareness_prompt",
    ),
    PromptParam(
        name="insight_prompt",
        file_path=f"{_SRC}/llm/prompts.py",
        function_name="build_insight_prompt",
    ),
    PromptParam(
        name="speculation_generation_prompt",
        file_path=f"{_SRC}/llm/prompts.py",
        function_name="build_speculation_generation_prompt",
    ),
]


# ---------------------------------------------------------------------------
# PromptOptimizer
# ---------------------------------------------------------------------------


class PromptOptimizer:
    """Attribute eval deviations to parameters and generate optimizations.

    Supports two backends:
    - Claude Agent SDK (default): uses `run_optimizer_agent()` — the agent
      can Read/Edit/Grep files and run tests autonomously
    - Direct LLM: pass an `llm` instance for unit testing
    """

    def __init__(
        self,
        llm: Any = None,
        *,
        use_agent_sdk: bool = True,
        project_root: Path | None = None,
        continuous_params: list[ContinuousParam] | None = None,
        prompt_params: list[PromptParam] | None = None,
        modifiable_files: list[str] | None = None,
        field_to_param: dict[str, str] | None = None,
        agent_runner: Callable[[dict[str, Any], Path], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self._llm = llm
        self._use_agent_sdk = use_agent_sdk and llm is None
        self._project_root = project_root or Path(".")
        self._continuous = (
            list(continuous_params)
            if continuous_params is not None
            else [
                ContinuousParam(
                    name=p.name,
                    file_path=p.file_path,
                    accessor=p.accessor,
                    current=p.current,
                    min_val=p.min_val,
                    max_val=p.max_val,
                    step=p.step,
                )
                for p in DEFAULT_CONTINUOUS_PARAMS
            ]
        )
        self._prompts = (
            list(prompt_params) if prompt_params is not None else list(DEFAULT_PROMPT_PARAMS)
        )
        self._modifiable_files = (
            list(modifiable_files) if modifiable_files is not None else list(MODIFIABLE_FILES)
        )
        self._field_to_param = (
            dict(field_to_param) if field_to_param is not None else dict(FIELD_TO_PARAM)
        )
        self._agent_runner = agent_runner
        self._pending_changes: list[ParamChange] = []
        self._backup: dict[str, str] = {}  # file_path → original content
        self._continuous_backups: dict[str, float] = {}  # param_name → original current value

    async def exploit(
        self,
        worst_fields: list[FieldScore],
    ) -> list[ParamChange]:
        """Generate changes to fix the worst-scoring fields (exploitation)."""
        if not worst_fields:
            return []

        # Agent SDK path: let the optimizer agent read files and propose changes
        if self._use_agent_sdk:
            return await self._exploit_via_agent(worst_fields)

        changes: list[ParamChange] = []
        targeted_params: set[str] = set()

        for field_score in worst_fields[:2]:  # Focus on top-2 worst
            param_name = self._field_to_param.get(
                f"{field_score.layer}.{field_score.field}",
                "",
            )
            if not param_name or param_name in targeted_params:
                continue
            targeted_params.add(param_name)

            # Check if it maps to a continuous param
            cont = self._find_continuous(param_name)
            if cont:
                change = self._perturb_continuous(cont, direction="improve")
                if change:
                    changes.append(change)
                continue

            # Otherwise it's a prompt param — generate LLM-driven modification
            prompt_param = self._find_prompt(param_name)
            if prompt_param:
                change = await self._optimize_prompt(prompt_param, field_score)
                if change:
                    changes.append(change)

        return changes

    async def _exploit_via_agent(
        self,
        worst_fields: list[FieldScore],
    ) -> list[ParamChange]:
        """Use Claude Agent SDK to autonomously read files and propose fixes."""
        agent_runner = self._agent_runner
        if agent_runner is None:
            from openbiliclaw.eval.agents import run_optimizer_agent

            agent_runner = run_optimizer_agent

        eval_data = {
            "worst_fields": [
                {"layer": f.layer, "field": f.field, "score": f.score, "deviation": f.deviation}
                for f in worst_fields[:5]
            ],
            "attributions": [
                (
                    f"{f.layer}.{f.field} → "
                    f"{self._field_to_param.get(f'{f.layer}.{f.field}', 'unknown')}"
                )
                for f in worst_fields[:5]
            ],
        }
        result = await agent_runner(eval_data, self._project_root)

        changes: list[ParamChange] = []
        for c in result.get("changes", []):
            if not isinstance(c, dict):
                continue
            changes.append(
                ParamChange(
                    param_name=str(c.get("file_path", "")),
                    change_type="prompt",
                    old_value=str(c.get("old_text", "")),
                    new_value=str(c.get("new_text", "")),
                    description=str(c.get("reason", "")),
                    file_path=str(c.get("file_path", "")),
                )
            )
        return changes

    async def explore(self) -> list[ParamChange]:
        """Random perturbation of a parameter (exploration)."""
        all_params: list[str] = [p.name for p in self._continuous] + [p.name for p in self._prompts]
        if not all_params:
            return []

        target = random.choice(all_params)

        cont = self._find_continuous(target)
        if cont:
            change = self._perturb_continuous(cont, direction="random")
            return [change] if change else []

        prompt_param = self._find_prompt(target)
        if prompt_param:
            change = await self._explore_prompt(prompt_param)
            return [change] if change else []

        return []

    def apply(self, changes: list[ParamChange]) -> int:
        """Apply parameter changes (write to files). Returns count of successful changes."""
        self._pending_changes = changes
        applied = 0
        for change in changes:
            if not change.file_path:
                continue
            # Whitelist check
            if change.file_path not in self._modifiable_files:
                logger.warning(
                    "File not in MODIFIABLE_FILES whitelist, skipping: %s",
                    change.file_path,
                )
                continue
            full_path = self._project_root / change.file_path
            if not full_path.exists():
                logger.warning("File not found: %s", change.file_path)
                continue
            # Backup original
            if change.file_path not in self._backup:
                self._backup[change.file_path] = full_path.read_text(encoding="utf-8")

            if change.change_type == "continuous":
                param = self._find_continuous(change.param_name)
                accessor = param.accessor if param is not None else ""
                ok = self._apply_continuous_change(full_path, change, accessor=accessor)
            else:
                # "prompt" and "pipeline" both use text replacement
                ok = self._apply_prompt_change(full_path, change)
            if ok:
                applied += 1
            else:
                logger.warning(
                    "Change not applied (old_text not found): %s — %s",
                    change.file_path,
                    change.description[:60],
                )
        return applied

    def has_pipeline_changes(self) -> bool:
        """Check if any pending changes touch non-prompt files."""
        prompt_file = f"{_SRC}/llm/prompts.py"
        return any(c.file_path and c.file_path != prompt_file for c in self._pending_changes)

    def validate_with_tests(self, timeout: int = 60) -> tuple[bool, str]:
        """Run pytest to validate pipeline changes. Returns (passed, output)."""
        import subprocess

        try:
            result = subprocess.run(
                [
                    ".venv/bin/python",
                    "-m",
                    "pytest",
                    "tests/",
                    "-x",
                    "-q",
                    "-W",
                    "ignore::DeprecationWarning",
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(self._project_root),
            )
            passed = result.returncode == 0
            output = (result.stdout + result.stderr)[-500:]
            return passed, output
        except subprocess.TimeoutExpired:
            return False, "pytest timed out"
        except Exception as exc:
            return False, f"pytest failed to run: {exc}"

    def commit(self) -> None:
        """Confirm changes — clear backups."""
        self._backup.clear()
        self._pending_changes.clear()
        self._continuous_backups.clear()
        logger.info("Optimizer committed changes")

    def rollback(self) -> None:
        """Rollback changes — restore files and ContinuousParam.current values."""
        for file_path, content in self._backup.items():
            full_path = self._project_root / file_path
            full_path.write_text(content, encoding="utf-8")
            logger.info("Rolled back %s", file_path)
        for param_name, original_val in self._continuous_backups.items():
            param = self._find_continuous(param_name)
            if param is not None:
                param.current = original_val
        self._backup.clear()
        self._pending_changes.clear()
        self._continuous_backups.clear()

    def get_change_log(self) -> list[dict[str, str]]:
        """Return descriptions of pending changes."""
        return [
            {"param": c.param_name, "type": c.change_type, "description": c.description}
            for c in self._pending_changes
        ]

    # -- Internal helpers ------------------------------------------------------

    def _find_continuous(self, name: str) -> ContinuousParam | None:
        for p in self._continuous:
            if p.name == name:
                return p
        return None

    def _find_prompt(self, name: str) -> PromptParam | None:
        for p in self._prompts:
            if p.name == name:
                return p
        return None

    def _perturb_continuous(
        self,
        param: ContinuousParam,
        *,
        direction: str,
    ) -> ParamChange | None:
        delta = random.choice([-param.step, param.step]) if direction == "random" else param.step

        new_val = round(max(param.min_val, min(param.max_val, param.current + delta)), 10)
        if new_val == param.current:
            return None

        change = ParamChange(
            param_name=param.name,
            change_type="continuous",
            old_value=param.current,
            new_value=new_val,
            description=f"{param.name}: {param.current:.3f} → {new_val:.3f}",
            file_path=param.file_path,
        )
        self._continuous_backups.setdefault(param.name, param.current)
        param.current = new_val
        return change

    async def _optimize_prompt(
        self,
        param: PromptParam,
        worst: FieldScore,
    ) -> ParamChange | None:
        """Use LLM to generate a targeted prompt fix."""
        full_path = self._project_root / param.file_path
        if not full_path.exists():
            return None

        current_content = full_path.read_text(encoding="utf-8")
        # Extract the function body
        func_start = current_content.find(f"def {param.function_name}")
        if func_start < 0:
            return None

        # Find next function or end of file
        next_def = current_content.find("\ndef ", func_start + 1)
        end = next_def if next_def > 0 else len(current_content)
        func_body = current_content[func_start:end]

        messages = [
            {
                "role": "system",
                "content": (
                    "你是一个 prompt 优化器。根据评估偏差，对 prompt 函数提出最小化修改。\n"
                    "只修改 prompt 文本中的特定片段，不要重写整个函数。\n"
                    '返回 JSON: {"old_text": "要替换的原文", "new_text": "替换后的文本", '
                    '"reason": "修改原因"}'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"评估偏差:\n"
                    f"  层: {worst.layer}\n"
                    f"  字段: {worst.field}\n"
                    f"  分数: {worst.score:.2f}\n"
                    f"  偏差: {worst.deviation}\n\n"
                    f"当前 prompt 函数:\n```python\n{func_body[:3000]}\n```\n\n"
                    f"请提出一个最小化的 prompt 文本修改来改善这个偏差。"
                ),
            },
        ]

        try:
            response = await complete_project_task(
                self._llm,
                messages,
                temperature=0.4,
                max_tokens=2048,
                json_mode=True,
            )
            fix = json.loads(response.content)
            if not isinstance(fix, dict):
                return None

            old_text = str(fix.get("old_text", ""))
            new_text = str(fix.get("new_text", ""))
            reason = str(fix.get("reason", ""))
            if not old_text or not new_text or old_text == new_text:
                return None

            return ParamChange(
                param_name=param.name,
                change_type="prompt",
                old_value=old_text,
                new_value=new_text,
                description=f"{param.name}: {reason}",
                file_path=param.file_path,
            )
        except Exception:
            logger.warning("Failed to generate prompt optimization for %s", param.name)
            return None

    async def _explore_prompt(self, param: PromptParam) -> ParamChange | None:
        """Generate a random prompt variation for exploration."""
        full_path = self._project_root / param.file_path
        if not full_path.exists():
            return None

        current_content = full_path.read_text(encoding="utf-8")
        func_start = current_content.find(f"def {param.function_name}")
        if func_start < 0:
            return None

        next_def = current_content.find("\ndef ", func_start + 1)
        end = next_def if next_def > 0 else len(current_content)
        func_body = current_content[func_start:end]

        messages = [
            {
                "role": "system",
                "content": (
                    "你是一个 prompt 探索器。对 prompt 提出一个创造性的小修改——"
                    "可以是更精确的措辞、增加一条规则、或调整输出格式。\n"
                    '返回 JSON: {"old_text": "原文", "new_text": "新文本", '
                    '"reason": "探索原因"}'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"当前 prompt 函数:\n```python\n{func_body[:3000]}\n```\n\n"
                    f"请提出一个有创意的小修改。"
                ),
            },
        ]

        try:
            response = await complete_project_task(
                self._llm,
                messages,
                temperature=0.9,
                max_tokens=2048,
                json_mode=True,
            )
            fix = json.loads(response.content)
            if not isinstance(fix, dict):
                return None

            old_text = str(fix.get("old_text", ""))
            new_text = str(fix.get("new_text", ""))
            reason = str(fix.get("reason", ""))
            if not old_text or not new_text or old_text == new_text:
                return None

            return ParamChange(
                param_name=param.name,
                change_type="prompt",
                old_value=old_text,
                new_value=new_text,
                description=f"[explore] {param.name}: {reason}",
                file_path=param.file_path,
            )
        except Exception:
            logger.warning("Failed to explore prompt variation for %s", param.name)
            return None

    @staticmethod
    def _write_if_valid_python(path: Path, new_content: str) -> bool:
        """Validate Python syntax via ast.parse before writing to disk."""
        if path.suffix == ".py":
            try:
                ast.parse(new_content)
            except SyntaxError as exc:
                logger.warning("Refusing to write invalid Python to %s: %s", path, exc)
                return False
        path.write_text(new_content, encoding="utf-8")
        return True

    @staticmethod
    def _resolve_accessor_line_range(
        content: str, scope_parts: list[str]
    ) -> tuple[int, int] | None:
        """Locate 1-based (start_line, end_line) for a dotted AST scope path."""
        if not scope_parts:
            return None
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return None

        target_name = scope_parts[-1]
        matched_node: ast.AST | None = None

        def _walk(nodes: list[ast.stmt], depth: int) -> ast.AST | None:
            for node in nodes:
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                    if node.name == scope_parts[depth]:
                        if depth == len(scope_parts) - 1:
                            return node
                        found = _walk(node.body, depth + 1)
                        if found is not None:
                            return found
                    found = _walk(node.body, depth)
                    if found is not None:
                        return found
            return None

        matched_node = _walk(tree.body, 0)
        if matched_node is None:
            # Fall back to any function/class whose name matches the deepest scope segment.
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
                    and node.name == target_name
                ):
                    matched_node = node
                    break
        if matched_node is None:
            return None
        start_line = getattr(matched_node, "lineno", None)
        end_line = getattr(matched_node, "end_lineno", None)
        if isinstance(start_line, int) and isinstance(end_line, int):
            return (start_line, end_line)
        return None

    @staticmethod
    def _numeric_literal_matches(token_text: str, old_value: object) -> bool:
        if token_text == str(old_value):
            return True
        try:
            return float(token_text) == float(str(old_value))
        except ValueError:
            return False

    @staticmethod
    def _format_numeric_replacement(orig_token_text: str, new_value: object) -> str:
        try:
            num = float(str(new_value))
        except ValueError:
            return str(new_value)
        if "." not in orig_token_text and "e" not in orig_token_text.lower() and num.is_integer():
            return str(int(num))
        return f"{round(num, 10):.10g}"

    @staticmethod
    def _replace_token_span(
        content: str,
        start: tuple[int, int],
        end: tuple[int, int],
        replacement: str,
    ) -> str:
        lines = content.splitlines(keepends=True)
        offsets: list[int] = [0]
        for line in lines:
            offsets.append(offsets[-1] + len(line))
        start_idx = offsets[start[0] - 1] + start[1]
        end_idx = offsets[end[0] - 1] + end[1]
        return content[:start_idx] + replacement + content[end_idx:]

    @staticmethod
    def _apply_continuous_change(
        path: Path,
        change: ParamChange,
        *,
        accessor: str = "",
    ) -> bool:
        """Apply a continuous parameter change anchored to its AST scope & code tokens."""
        content = path.read_text(encoding="utf-8")
        parts = [p.strip() for p in accessor.split(".") if p.strip()] if accessor else []
        scope_parts = parts[:-1]
        leaf_name = parts[-1] if parts else ""

        line_range: tuple[int, int] | None = None
        if scope_parts:
            line_range = PromptOptimizer._resolve_accessor_line_range(content, scope_parts)
            if line_range is None:
                # Scoped accessor did not resolve to any AST scope; refuse blind edits.
                return False

        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(content).readline))
        except tokenize.TokenError:
            return False

        def _in_range(lineno: int) -> bool:
            if line_range is None:
                return True
            return line_range[0] <= lineno <= line_range[1]

        comparison_ops = {"=", ">=", "<=", ">", "<", ":"}
        if leaf_name:
            for idx, tok in enumerate(tokens):
                if tok.type != tokenize.NAME or tok.string != leaf_name:
                    continue
                if not _in_range(tok.start[0]):
                    continue
                target_line = tok.start[0]
                saw_op = False
                for nxt in tokens[idx + 1 :]:
                    if nxt.start[0] != target_line:
                        break
                    if nxt.type in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE):
                        break
                    if nxt.type == tokenize.OP and nxt.string in comparison_ops:
                        saw_op = True
                        continue
                    if (
                        saw_op
                        and nxt.type == tokenize.NUMBER
                        and PromptOptimizer._numeric_literal_matches(nxt.string, change.old_value)
                    ):
                        replacement = PromptOptimizer._format_numeric_replacement(
                            nxt.string, change.new_value
                        )
                        updated = PromptOptimizer._replace_token_span(
                            content, nxt.start, nxt.end, replacement
                        )
                        return PromptOptimizer._write_if_valid_python(path, updated)
            return False

        # No accessor provided: require a unique numeric code token match (never comments).
        number_matches = [
            tok
            for tok in tokens
            if tok.type == tokenize.NUMBER
            and _in_range(tok.start[0])
            and PromptOptimizer._numeric_literal_matches(tok.string, change.old_value)
        ]
        if len(number_matches) == 1:
            tok = number_matches[0]
            replacement = PromptOptimizer._format_numeric_replacement(tok.string, change.new_value)
            updated = PromptOptimizer._replace_token_span(content, tok.start, tok.end, replacement)
            return PromptOptimizer._write_if_valid_python(path, updated)
        return False

    @staticmethod
    def _apply_prompt_change(path: Path, change: ParamChange) -> bool:
        """Apply a prompt text change to a file with safe fuzzy whitespace matching."""
        content = path.read_text(encoding="utf-8")
        old_text = str(change.old_value)
        new_text = str(change.new_value)

        # Exact match first
        if old_text in content:
            updated = content.replace(old_text, new_text, 1)
            return PromptOptimizer._write_if_valid_python(path, updated)

        # Fuzzy: strip trailing whitespace per line while preserving exact index mapping
        def _normalize_with_map(s: str) -> tuple[str, list[int]]:
            chars: list[str] = []
            index_map: list[int] = []
            pos = 0
            for line in s.splitlines(keepends=True):
                if line.endswith("\r\n"):
                    body, newline = line[:-2], "\r\n"
                elif line.endswith("\n"):
                    body, newline = line[:-1], "\n"
                else:
                    body, newline = line, ""
                stripped = body.rstrip()
                for offset, ch in enumerate(stripped):
                    chars.append(ch)
                    index_map.append(pos + offset)
                if newline:
                    chars.append("\n")
                    index_map.append(pos + len(body))
                pos += len(line)
            return "".join(chars), index_map

        norm_content, index_map = _normalize_with_map(content)
        norm_old = "\n".join(line.rstrip() for line in old_text.splitlines())
        if norm_old and norm_old in norm_content:
            start = norm_content.index(norm_old)
            end_norm_idx = start + len(norm_old) - 1
            orig_start = index_map[start]
            orig_end = index_map[end_norm_idx] + 1
            # If the matched segment ends on a CRLF newline, include the \n byte too.
            if content[orig_end - 1 : orig_end + 1] == "\r\n":
                orig_end += 1
            updated = content[:orig_start] + new_text + content[orig_end:]
            if PromptOptimizer._write_if_valid_python(path, updated):
                logger.info("Applied change via fuzzy whitespace matching")
                return True
            return False

        # Fuzzy: normalize Chinese/English punctuation
        def _normalize_punct(s: str) -> str:
            return (
                s.replace("。", ".")
                .replace("，", ",")
                .replace("：", ":")
                .replace("；", ";")
                .replace("（", "(")
                .replace("）", ")")
            )

        if _normalize_punct(old_text) in _normalize_punct(content):
            np_content = _normalize_punct(content)
            np_old = _normalize_punct(old_text)
            idx = np_content.index(np_old)
            updated = content[:idx] + new_text + content[idx + len(old_text) :]
            if PromptOptimizer._write_if_valid_python(path, updated):
                logger.info("Applied change via punctuation normalization")
                return True
            return False

        # Aggressive: collapse all whitespace to single space and try
        def _collapse(s: str) -> str:
            return re.sub(r"\s+", " ", s.strip())

        collapsed_content = _collapse(content)
        collapsed_old = _collapse(old_text)
        if collapsed_old and collapsed_old in collapsed_content:
            idx = collapsed_content.index(collapsed_old)
            orig_idx = 0
            collapsed_idx = 0
            for i, ch in enumerate(content):
                if collapsed_idx >= idx:
                    orig_idx = i
                    break
                if ch.isspace():
                    if i == 0 or not content[i - 1].isspace():
                        collapsed_idx += 1
                else:
                    collapsed_idx += 1
            end_target = idx + len(collapsed_old)
            orig_end = orig_idx
            for i in range(orig_idx, len(content)):
                if collapsed_idx >= end_target:
                    orig_end = i
                    break
                ch = content[i]
                if ch.isspace():
                    if i == 0 or not content[i - 1].isspace():
                        collapsed_idx += 1
                else:
                    collapsed_idx += 1
            else:
                orig_end = len(content)

            updated = content[:orig_idx] + new_text + content[orig_end:]
            if PromptOptimizer._write_if_valid_python(path, updated):
                logger.info("Applied change via aggressive whitespace collapse")
                return True
            return False

        return False

    @staticmethod
    def _hash_content(content: str) -> str:
        return hashlib.sha256(content.encode()).hexdigest()[:12]
