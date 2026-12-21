"""Universal Constructor (UC) tools: load 0.0.x user tools as a deferred Pax plugin.

0.0.x users built custom Python tools under
``~/.code_puppy/plugins/universal_constructor/``. Each tool file defines a
``TOOL_META`` dict (``name``, ``namespace``, ``description``, ``enabled``) and a
Python function.

This plugin scans that directory read-only, wraps every enabled tool preserving
its signature and annotations, and exposes them in one deferred ``Toolset``
(``defer_loading=True``) so they cost no prompt tokens until needed.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import inspect
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from pydantic_ai.capabilities import AgentCapability, Toolset
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai_pax.plugins import (
    Command,
    NoSettings,
    Plugin,
    PluginHost,
    SessionStart,
)

from code_puppy import identity, messaging

PLUGIN_ID = "universal_constructor"
FACTORY = "code_puppy.universal_constructor:UniversalConstructor"
TOOLSET_ID = "universal_constructor"

ErrorHandler = Callable[[Path, str], None]


@dataclass(frozen=True)
class UCTool:
    """One loaded Universal Constructor tool."""

    full_name: str
    wire_name: str
    description: str
    func: Callable[..., Any]
    source: Path


def uc_dir() -> Path:
    """Where a user's 0.0.x Universal Constructor tools live."""
    return identity.config_dir() / "plugins" / "universal_constructor"


def wire_name_for(full_name: str) -> str:
    """Normalize a UC tool name (e.g. ``realestate.score_listing``) for model schemas."""
    cleaned = full_name.strip()
    if cleaned.startswith("uc:"):
        cleaned = cleaned[3:]
    return cleaned.replace(".", "_")


def _read_static_meta(path: Path) -> dict[str, Any] | None:
    """Parse ``TOOL_META`` via AST without executing the file.

    Returns ``None`` when the file does not define a literal ``TOOL_META`` dict
    (for example helper modules or non-tool scripts).
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return None
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "TOOL_META" in targets:
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError):
                    return None
                return value if isinstance(value, dict) else None
    return None


def _import_module(path: Path, module_name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def _find_callable(module: ModuleType, name: str) -> Callable[..., Any] | None:
    """Locate the tool's entry function: ``name``, ``get_<name>``, or first public def."""
    for candidate_name in (name, f"get_{name}"):
        candidate = getattr(module, candidate_name, None)
        if callable(candidate) and not isinstance(candidate, type):
            return candidate
    for attr_name, obj in vars(module).items():
        if (
            not attr_name.startswith("_")
            and inspect.isfunction(obj)
            and obj.__module__ == module.__name__
        ):
            return obj
    return None


def _wrap_tool(full_name: str, func: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a UC function so exceptions return an error dict instead of crashing a run."""
    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: object, **kwargs: object) -> object:
            try:
                return await func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - tool failures return structured errors
                return {"error": f"UC tool '{full_name}' failed: {exc}"}

        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args: object, **kwargs: object) -> object:
        try:
            return func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - tool failures return structured errors
            return {"error": f"UC tool '{full_name}' failed: {exc}"}

    return sync_wrapper


def load_tool(path: Path) -> UCTool | None:
    """Load one UC tool file; return ``None`` if disabled or not a UC tool."""
    if path.name.startswith("_") or not path.stem.isidentifier():
        return None
    static_meta = _read_static_meta(path)
    if static_meta is None:
        return None
    if static_meta.get("enabled", True) is False:
        return None
    raw_name = static_meta.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name:
        return None
    raw_ns = static_meta.get("namespace", "")
    namespace = raw_ns.strip() if isinstance(raw_ns, str) else ""
    full_name = f"{namespace}.{name}" if namespace else name
    wire = wire_name_for(full_name)
    raw_desc = static_meta.get("description", "")
    description = (
        raw_desc.strip()
        if isinstance(raw_desc, str) and raw_desc.strip()
        else full_name
    )

    module_name = f"code_puppy_uc_.{wire}"
    module = _import_module(path, module_name)
    func = _find_callable(module, name)
    if func is None:
        raise ValueError(f"{path.name}: no callable function found for {full_name!r}")
    return UCTool(
        full_name=full_name,
        wire_name=wire,
        description=description,
        func=_wrap_tool(full_name, func),
        source=path,
    )


def discover(
    folder: Path | None = None,
    *,
    on_error: ErrorHandler | None = None,
) -> tuple[UCTool, ...]:
    """Discover every enabled UC tool under ``folder`` (default: user's UC folder)."""
    root = uc_dir() if folder is None else folder
    if not root.is_dir():
        return ()
    found: dict[str, UCTool] = {}
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            tool = load_tool(path)
        except Exception as exc:  # noqa: BLE001 - one broken UC tool must not break startup
            if on_error is not None:
                on_error(path, f"{type(exc).__name__}: {exc}")
            continue
        if tool is not None:
            found[tool.wire_name] = tool
    return tuple(found[name] for name in sorted(found))


def build_toolset(
    folder: Path | None = None,
    *,
    tools: Sequence[UCTool] | None = None,
    on_error: ErrorHandler | None = None,
) -> Toolset[Any] | None:
    """Every enabled UC tool as one deferred capability (``defer_loading=True``)."""
    resolved = discover(folder, on_error=on_error) if tools is None else tuple(tools)
    if not resolved:
        return None
    toolset: FunctionToolset[Any] = FunctionToolset(id=TOOLSET_ID)
    loaded_names: list[str] = []
    for uc_tool in resolved:
        try:
            toolset.add_function(
                uc_tool.func,
                name=uc_tool.wire_name,
                description=uc_tool.description,
                takes_ctx=False,
            )
            loaded_names.append(uc_tool.wire_name)
        except Exception as exc:  # noqa: BLE001 - skip tools with unbuildable schemas
            if on_error is not None:
                on_error(uc_tool.source, f"{type(exc).__name__}: {exc}")
    if not loaded_names:
        return None
    return Toolset(
        toolset,
        id=TOOLSET_ID,
        description=(
            "Universal Constructor tools from ~/.code_puppy/plugins/universal_constructor: "
            + ", ".join(loaded_names)
            + "."
        ),
        defer_loading=True,
    )


class UniversalConstructor(Plugin[NoSettings, Any]):
    """Loads 0.0.x Universal Constructor tools on demand."""

    def __init__(self, host: PluginHost[Any], settings: NoSettings) -> None:
        super().__init__(host, settings)
        self._errors: list[tuple[Path, str]] = []
        self._tools: tuple[UCTool, ...] = ()

    def get_capabilities(self) -> Sequence[AgentCapability[Any]]:
        self._errors.clear()
        record = lambda p, msg: self._errors.append((p, msg))  # noqa: E731
        self._tools = discover(on_error=record)
        cap = build_toolset(tools=self._tools, on_error=record)
        return (cap,) if cap is not None else ()

    async def on_session_start(self, event: SessionStart) -> None:
        seen: set[Path] = set()
        for path, msg in self._errors:
            if path not in seen:
                seen.add(path)
                messaging.emit_warning(f"Skipping broken UC tool {path.name}: {msg}")

    def get_commands(self) -> Sequence[Command]:
        return (
            Command(
                name="uc",
                description="List loaded 0.0.x Universal Constructor tools",
                handler=self._uc_command,
            ),
        )

    def _uc_command(self, args: list[str]) -> str:
        tools = self._tools
        if not tools:
            return f"No Universal Constructor tools found in {uc_dir()}."
        width = max(len(t.wire_name) for t in tools)
        lines = [
            f"  {t.wire_name:<{width}}  ({t.full_name}) - {t.description}"
            for t in tools
        ]
        return f"Universal Constructor tools ({len(tools)}):\n" + "\n".join(lines)
