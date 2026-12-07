"""Built-in reliability plugin: loop breaking, read deduplication, XML leak recovery & syntax checks.

Wires two safety capabilities that ``pydantic-ai-harness`` already ships
(``DetectLoops`` and ``DeduplicateFileReads``) alongside two lightweight guards:

* **XML tool-call leak recovery.** Local and OpenAI-compatible models sometimes
  emit raw ``</tool_call>`` / ``</function>`` markup in plain text instead of a
  structured tool call, which otherwise ends the turn with exit code 0 and zero
  edits. This guard redirects the model to use its active tool schema.
* **Post-edit syntax diagnostics.** Runs stdlib syntax checks (Python AST and
  JSON, up to ``_MAX_DIAG_BYTES``) right after ``write_file`` / ``edit_file`` so
  typos are caught before costing an extra shell round-trip.

Each feature can be toggled in ``/plugins`` or disabled wholesale via
``/plugins disable reliability``.
"""

from __future__ import annotations

import ast
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import (
    CallToolsNode,
    DeferredToolRequests,
    PendingModelResponse,
    RunContext,
)
from pydantic_ai.capabilities import (
    AbstractCapability,
    AgentCapability,
    AgentNode,
    NodeResult,
)
from pydantic_ai.capabilities.abstract import ValidatedToolArgs
from pydantic_ai.messages import (
    CAPABILITY_PART_TYPES,
    InstructionCapabilityPart,
    OperatorSource,
    OperatorText,
    TextPart,
    ToolCallPart,
)
from pydantic_ai.tools import ToolDefinition
from pydantic_ai_harness.compaction import DeduplicateFileReads
from pydantic_ai_harness.detect_loops import DetectLoops
from pydantic_ai_harness.file_system._tool_kinds import EDIT_FILE_KIND, WRITE_FILE_KIND
from pydantic_ai_pax.plugins import Plugin, PluginHost
from pydantic_ai_pax.plugins.menus import FieldRow, SettingsMenu
from pydantic_graph import End

PLUGIN_ID = "reliability"
FACTORY = "code_puppy.reliability:Reliability"

_DepsT = TypeVar("_DepsT")
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_XML_LEAK_RE = re.compile(
    r"(?:<tool_call\b[^>]*>.*?</tool_call>|<function=[\w.-]+>.*?</function>)",
    re.IGNORECASE | re.DOTALL,
)
_XML_FUNC_NAME_RE = re.compile(r"<function=([\w.-]+)>", re.IGNORECASE)
_FILE_EDIT_KINDS = frozenset({WRITE_FILE_KIND.id, EDIT_FILE_KIND.id})
_MAX_DIAG_BYTES = 1_000_000

_XML_PART_KIND = "code_puppy.xml_leak_recovery"
if _XML_PART_KIND in CAPABILITY_PART_TYPES:
    _XmlLeakRecoveryPart = CAPABILITY_PART_TYPES[_XML_PART_KIND]
else:

    @dataclass(kw_only=True)
    class _XmlLeakRecoveryPart(
        InstructionCapabilityPart,
        namespace="code_puppy",
        name="xml_leak_recovery",
    ):
        """Recovery nudge enqueued when raw XML tool markup leaks into plain text."""

        attempt: int = 1


class ReliabilitySettings(BaseModel):
    """Per-feature toggles for the built-in ``reliability`` plugin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    detect_loops: bool = Field(
        default=True,
        description="Break repeated identical tool calls, repeated errors, and A-B-A-B cycles.",
    )
    deduplicate_reads: bool = Field(
        default=True,
        description="Reclaim older duplicate read_file results automatically in long sessions.",
    )
    xml_leak_recovery: bool = Field(
        default=True,
        description="Redirect when a model leaks raw </tool_call> or </function> markup as text.",
    )
    post_edit_diagnostics: bool = Field(
        default=True,
        description="Append Python/JSON syntax diagnostics after write_file and edit_file.",
    )


def _read_file_key(call: ToolCallPart) -> str | None:
    """Stable deduplication key for ``read_file`` calls (path + slice)."""
    if call.tool_name != "read_file":
        return None
    try:
        args = call.args_as_dict()
    except (ValueError, TypeError):
        return None
    raw_path = args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    norm = os.path.normcase(os.path.normpath(raw_path.strip().replace("\\", "/")))
    offset = args.get("offset", 0)
    limit = args.get("limit")
    return f"{norm}@{offset}:{limit}"


def check_syntax_diagnostic(workspace: Path, raw_path: object) -> str | None:
    """Syntax-check a Python or JSON file inside the workspace, up to _MAX_DIAG_BYTES bytes; None when there is nothing to report."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        root = workspace.resolve()
        target = Path(raw_path)
        resolved = (
            target.resolve() if target.is_absolute() else (root / target).resolve()
        )
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        if resolved.stat().st_size > _MAX_DIAG_BYTES:
            return None
        suffix = resolved.suffix.lower()
        if suffix == ".py":
            text = resolved.read_text(encoding="utf-8", errors="replace")
            if "\x00" in text:
                return None
            try:
                ast.parse(text, filename=resolved.name)
            except SyntaxError as exc:
                return f"Python SyntaxError at {raw_path}:{exc.lineno}:{exc.offset}: {exc.msg}"
            except (ValueError, RecursionError, MemoryError):
                return None
        elif suffix == ".json":
            text = resolved.read_text(encoding="utf-8", errors="replace")
            try:
                json.loads(text)
            except json.JSONDecodeError as exc:
                return (
                    f"JSONDecodeError at {raw_path}:{exc.lineno}:{exc.colno}: {exc.msg}"
                )
            except (ValueError, RecursionError, MemoryError):
                return None
    except OSError:
        return None
    return None


@dataclass(kw_only=True)
class XmlToolLeakRecovery(AbstractCapability[_DepsT]):
    """Detect raw leaked XML tool calls and nudge the model to emit a structured call."""

    code_mode_active: bool = False
    max_attempts: int = 3
    _attempts: int = field(default=0, init=False, repr=False, compare=False)
    _active_tools: list[str] = field(
        default_factory=list, init=False, repr=False, compare=False
    )

    async def for_run(self, ctx: RunContext[_DepsT]) -> XmlToolLeakRecovery[_DepsT]:
        return replace(self)

    async def prepare_tools(
        self, ctx: RunContext[_DepsT], tool_defs: list[ToolDefinition]
    ) -> list[ToolDefinition]:
        self._active_tools = [tool_def.name for tool_def in tool_defs]
        return tool_defs

    async def after_node_run(
        self,
        ctx: RunContext[_DepsT],
        *,
        node: AgentNode[_DepsT],
        result: NodeResult[_DepsT],
    ) -> NodeResult[_DepsT]:
        if isinstance(node, CallToolsNode) and any(
            isinstance(part, ToolCallPart) for part in node.model_response.parts
        ):
            self._attempts = 0
            return result
        if not (
            isinstance(node, CallToolsNode)
            and isinstance(result, End)
            and not isinstance(
                result.data.output, DeferredToolRequests | PendingModelResponse
            )
        ):
            return result
        text = "\n".join(
            part.content
            for part in node.model_response.parts
            if isinstance(part, TextPart)
        )
        unquoted = _INLINE_CODE_RE.sub("", _FENCED_CODE_RE.sub("", text))
        if (
            not unquoted
            or not _XML_LEAK_RE.search(unquoted)
            or self._attempts >= self.max_attempts
        ):
            return result

        self._attempts += 1
        leaked_names = sorted(set(_XML_FUNC_NAME_RE.findall(unquoted)))
        code_mode = self.code_mode_active or "run_code" in self._active_tools
        active_set = set(self._active_tools)
        present = [name for name in leaked_names if name in active_set]
        absent = [name for name in leaked_names if name not in active_set]
        if code_mode and absent:
            bad = ", ".join(f"`{name}`" for name in absent)
            hint = (
                f" Code mode (`run_code`) is active, so {bad} is not a top-level tool. "
                "Call `run_code` (Python) or a direct tool (`edit_file`, `write_file`)."
            )
        elif present:
            avail = ", ".join(f"`{name}`" for name in present)
            hint = f" Call {avail} as a structured tool call."
        elif code_mode:
            hint = (
                " Code mode (`run_code`) is active. "
                "Call `run_code` (Python) or a direct tool (`edit_file`, `write_file`)."
            )
        elif self._active_tools:
            tools = ", ".join(f"`{name}`" for name in self._active_tools)
            hint = f" Callable tools: {tools}."
        else:
            hint = ""

        nudge = _XmlLeakRecoveryPart(
            content=OperatorText(
                "Your previous response emitted raw XML tool markup (`</tool_call>` / `</function>`) "
                f"as plain text instead of invoking a structured tool call, so no tool ran.{hint} "
                "Emit a valid structured tool call now."
            ),
            source=OperatorSource(),
            attempt=self._attempts,
        )
        ctx.enqueue(nudge, priority="when_idle")
        return result


@dataclass(kw_only=True)
class PostEditDiagnostics(AbstractCapability[_DepsT]):
    """Append stdlib syntax diagnostics to ``write_file`` and ``edit_file`` results."""

    workspace: Path

    async def after_tool_execute(
        self,
        ctx: RunContext[_DepsT],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: ValidatedToolArgs,
        result: object,
    ) -> object:
        if not isinstance(result, str):
            return result
        if tool_def.tool_kind not in _FILE_EDIT_KINDS and tool_def.name not in (
            "write_file",
            "edit_file",
        ):
            return result
        diag = check_syntax_diagnostic(self.workspace, args.get("path"))
        return f"{result}\n\n[Syntax Diagnostic]\n- {diag}" if diag else result


ROW_LABELS = {
    "detect_loops": "Detect loops",
    "deduplicate_reads": "Deduplicate reads",
    "xml_leak_recovery": "XML leak recovery",
    "post_edit_diagnostics": "Post-edit diagnostics",
}


class ReliabilitySource:
    """Boolean toggles for the ``/plugins`` settings menu."""

    title = "Reliability"

    def __init__(self, host: PluginHost[object]) -> None:
        self.host = host

    def rows(self) -> tuple[FieldRow, ...]:
        fields = ReliabilitySettings.model_fields
        return tuple(
            FieldRow(
                key=key,
                label=label,
                description=fields[key].description or "",
                default=str(fields[key].default),
                choices=("true", "false"),
                allow_custom=False,
            )
            for key, label in ROW_LABELS.items()
        )

    def current(self, row: FieldRow) -> str:
        return str(getattr(self.host.settings(ReliabilitySettings), row.key)).lower()

    def _updated(self, row: FieldRow, raw: str) -> ReliabilitySettings:
        low = raw.strip().lower()
        if low not in ("true", "false"):
            raise ValueError("Choose true or false.")
        data = self.host.settings(ReliabilitySettings).model_dump()
        data[row.key] = low == "true"
        return ReliabilitySettings.model_validate(data)

    def problem(self, row: FieldRow, text: str) -> str | None:
        try:
            self._updated(row, text)
        except ValueError as exc:
            return str(exc)
        return None

    def apply(self, row: FieldRow, raw: str) -> str:
        self.host.save_settings(self._updated(row, raw))
        return f"Saved {row.label}."

    def reset(self, row: FieldRow) -> str:
        default = str(ReliabilitySettings.model_fields[row.key].default)
        self.host.save_settings(self._updated(row, default))
        return f"Reset {row.label}."


def _code_mode_active(host: PluginHost[object]) -> bool:
    getter = getattr(host, "setting", None)
    if not callable(getter):
        return False
    try:
        return bool(getter("run.code_mode")) or bool(
            getter("run.speculative_code_mode")
        )
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


class Reliability(Plugin[ReliabilitySettings, object]):
    """Ships loop detection, read deduplication, XML leak recovery & syntax checks."""

    def get_capabilities(self) -> Sequence[AgentCapability[object]]:
        settings = self.settings
        capabilities: list[AgentCapability[object]] = []
        if settings.detect_loops:
            capabilities.append(
                DetectLoops(
                    action="nudge",
                    repeated_call_threshold=4,
                    repeated_result_threshold=3,
                    alternating_calls_threshold=3,
                )
            )
        if settings.deduplicate_reads:
            capabilities.append(
                DeduplicateFileReads(file_key=_read_file_key, max_messages=8)
            )
        if settings.xml_leak_recovery:
            capabilities.append(
                XmlToolLeakRecovery(
                    code_mode_active=_code_mode_active(self.host),
                    max_attempts=3,
                )
            )
        if settings.post_edit_diagnostics:
            capabilities.append(PostEditDiagnostics(workspace=self.host.workspace))
        return tuple(capabilities)

    def settings_menu(self) -> SettingsMenu:
        return SettingsMenu(source=ReliabilitySource(self.host))
