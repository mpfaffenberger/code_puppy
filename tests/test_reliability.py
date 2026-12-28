"""The built-in reliability plugin: loop breaking, read dedup, XML leak recovery & syntax checks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from pydantic_ai import CallToolsNode
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.tools import ToolDefinition
from pydantic_ai_harness.file_system._tool_kinds import WRITE_FILE_KIND
from pydantic_graph import End

from code_puppy.reliability import (
    PostEditDiagnostics,
    Reliability,
    ReliabilitySettings,
    ReliabilitySource,
    XmlToolLeakRecovery,
    _read_file_key,
    check_syntax_diagnostic,
)


class _Host:
    def __init__(
        self,
        workspace: Path,
        settings: ReliabilitySettings | None = None,
        *,
        code_mode: bool = False,
    ) -> None:
        self.workspace = workspace
        self.saved = settings or ReliabilitySettings()
        self._code_mode = code_mode

    def settings(self, model: type[ReliabilitySettings]) -> ReliabilitySettings:
        return self.saved

    def save_settings(self, settings: ReliabilitySettings) -> None:
        self.saved = settings

    def setting(self, key: str) -> bool:
        return self._code_mode if key == "run.code_mode" else False


def test_reliability_plugin_wires_all_four_capabilities_by_default(
    tmp_path: Path,
) -> None:
    host = _Host(tmp_path)
    plugin = Reliability(host, host.saved)  # type: ignore[arg-type]
    names = {cap.__class__.__name__ for cap in plugin.get_capabilities()}
    assert names == {
        "DetectLoops",
        "DeduplicateFileReads",
        "XmlToolLeakRecovery",
        "PostEditDiagnostics",
    }

    all_off = ReliabilitySettings(
        detect_loops=False,
        deduplicate_reads=False,
        xml_leak_recovery=False,
        post_edit_diagnostics=False,
    )
    assert Reliability(_Host(tmp_path, all_off), all_off).get_capabilities() == ()  # type: ignore[arg-type]


def test_settings_source_applies_validates_and_resets(tmp_path: Path) -> None:
    host = _Host(tmp_path)
    source = ReliabilitySource(host)  # type: ignore[arg-type]
    rows = source.rows()
    assert len(rows) == 4
    first = rows[0]
    assert source.current(first) == "true"
    assert source.problem(first, "maybe") == "Choose true or false."
    assert source.problem(first, "false") is None
    assert "Saved" in source.apply(first, "false")
    assert source.current(first) == "false"
    assert "Reset" in source.reset(first)
    assert source.current(first) == "true"


def test_read_file_key_normalizes_path_and_slice() -> None:
    c1 = ToolCallPart(
        tool_name="read_file", args={"path": "src/a.py", "offset": 0, "limit": 100}
    )
    c2 = ToolCallPart(
        tool_name="read_file", args={"path": "src\\a.py", "offset": 0, "limit": 100}
    )
    c3 = ToolCallPart(
        tool_name="read_file", args={"path": "src/a.py", "offset": 100, "limit": 100}
    )
    assert _read_file_key(c1) == _read_file_key(c2)
    assert _read_file_key(c1) != _read_file_key(c3)
    assert (
        _read_file_key(ToolCallPart(tool_name="shell", args={"command": "ls"})) is None
    )


def test_syntax_diagnostic_catches_broken_python_and_json_and_blocks_escape(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("def broken(:\n    pass\n", encoding="utf-8")

    (workspace / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "bad.py").write_text("def f(:\n    pass\n", encoding="utf-8")
    (workspace / "bad.json").write_text('{"a": 1,}\n', encoding="utf-8")
    (workspace / "nul.py").write_bytes(b"x = 1\x00\n")

    assert check_syntax_diagnostic(workspace, "ok.py") is None
    assert check_syntax_diagnostic(workspace, "nul.py") is None
    assert "Python SyntaxError" in (check_syntax_diagnostic(workspace, "bad.py") or "")
    assert "JSONDecodeError" in (check_syntax_diagnostic(workspace, "bad.json") or "")
    # Existing broken file outside workspace must still be blocked by containment check
    assert check_syntax_diagnostic(workspace, "../outside.py") is None
    (workspace / "outside.py").write_text(
        outside.read_text(encoding="utf-8"), encoding="utf-8"
    )
    assert "Python SyntaxError" in (
        check_syntax_diagnostic(workspace, "outside.py") or ""
    )


async def test_post_edit_diagnostics_appends_to_write_and_edit_results(
    tmp_path: Path,
) -> None:
    (tmp_path / "broken.py").write_text("def f(:\n    pass\n", encoding="utf-8")
    cap: PostEditDiagnostics[None] = PostEditDiagnostics(workspace=tmp_path)
    tdef = ToolDefinition(
        name="write_file", description="write", kind=WRITE_FILE_KIND.id
    )
    call = ToolCallPart(tool_name="write_file", args={"path": "broken.py"})
    out = await cap.after_tool_execute(
        None,  # type: ignore[arg-type]
        call=call,
        tool_def=tdef,
        args={"path": "broken.py"},
        result="Wrote broken.py",
    )
    assert isinstance(out, str)
    assert "[Syntax Diagnostic]" in out and "SyntaxError" in out


async def test_xml_tool_leak_recovery_redirects_and_resets_after_real_call() -> None:
    cap: XmlToolLeakRecovery[None] = XmlToolLeakRecovery(
        code_mode_active=True, max_attempts=2
    )
    await cap.prepare_tools(
        None,  # type: ignore[arg-type]
        [
            ToolDefinition(name="run_code", description="run"),
            ToolDefinition(name="edit_file", description="edit"),
        ],
    )
    enqueued: list[object] = []
    ctx = SimpleNamespace(
        enqueue=lambda part, priority="when_idle": enqueued.append(part)
    )
    end = End(data=SimpleNamespace(output="done"))

    leaked = CallToolsNode(
        model_response=ModelResponse(
            parts=[
                TextPart(
                    "<tool_call><function=read_file><parameter=path>a.py</parameter></function></tool_call>"
                )
            ]
        )
    )
    await cap.after_node_run(ctx, node=leaked, result=end)  # type: ignore[arg-type]
    assert len(enqueued) == 1
    assert "`run_code`" in enqueued[0].content  # type: ignore[attr-defined]

    # A real structured tool call resets the consecutive leak counter
    real = CallToolsNode(
        model_response=ModelResponse(
            parts=[ToolCallPart(tool_name="run_code", args={"code": "1"})]
        )
    )
    await cap.after_node_run(ctx, node=real, result=end)  # type: ignore[arg-type]
    await cap.after_node_run(ctx, node=leaked, result=end)  # type: ignore[arg-type]
    await cap.after_node_run(ctx, node=leaked, result=end)  # type: ignore[arg-type]
    # Exceeding max_attempts=2 must stop enqueuing further nudges
    await cap.after_node_run(ctx, node=leaked, result=end)  # type: ignore[arg-type]
    assert len(enqueued) == 3

    # Normal text or markdown-quoted markup is never redirected
    normal = CallToolsNode(
        model_response=ModelResponse(parts=[TextPart("All tests passed.")])
    )
    await cap.after_node_run(ctx, node=normal, result=end)  # type: ignore[arg-type]
    quoted = CallToolsNode(
        model_response=ModelResponse(
            parts=[
                TextPart(
                    "Example:\n```xml\n<tool_call><function=read_file></function></tool_call>\n```\n"
                    "Or inline `</tool_call>` tag."
                )
            ]
        )
    )
    await cap.after_node_run(ctx, node=quoted, result=end)  # type: ignore[arg-type]
    assert len(enqueued) == 3

    # Leaking a tool that IS callable directly does not falsely claim it is unavailable
    await cap.after_node_run(ctx, node=real, result=end)  # type: ignore[arg-type]
    leaked_direct = CallToolsNode(
        model_response=ModelResponse(
            parts=[
                TextPart(
                    "<tool_call><function=edit_file><parameter=path>a.py</parameter></function></tool_call>"
                )
            ]
        )
    )
    await cap.after_node_run(ctx, node=leaked_direct, result=end)  # type: ignore[arg-type]
    assert len(enqueued) == 4
    assert "Call `edit_file` as a structured tool call." in enqueued[-1].content  # type: ignore[attr-defined]
    assert "not a top-level tool" not in enqueued[-1].content  # type: ignore[attr-defined]
