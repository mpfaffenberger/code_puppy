"""Reading 0.0.x JSON agents: the schema, the defaults, and where they live.

A JSON agent is a file in ``~/.code_puppy/agents/`` or, for one repository,
``<repo>/.code_puppy/agents/``. The project file wins when both exist, which
is the order 0.0.x used. Nothing here imports the runtime, so the loader can
be tested on its own.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from code_puppy import identity

DEFAULT_TOOLS: tuple[str, ...] = ("*",)
"""The tools a JSON agent gets when its file does not say."""

_ALIASES: dict[str, str] = {
    "agent_run_shell_command": "shell",
    "create_file": "write_file",
    "edit": "edit_file",
    "replace_in_file": "edit_file",
    "delete_snippet": "edit_file",
    "list_directory": "list_files",
    "find_files": "list_files",
    "search_files": "grep",
    "invoke_agent": "delegate_task",
    "invoke_agent_with_model": "delegate_task",
    "list_agents": "delegate_task",
}
"""0.0.x tool names mapped to their 1.0 harness tool names."""


@dataclass(frozen=True)
class AgentSpec:
    """One agent, as a 0.0.x JSON file or plugin described it."""

    name: str
    display_name: str
    description: str
    system_prompt: str
    user_prompt: str = ""
    tools: tuple[str, ...] = DEFAULT_TOOLS
    excluded_tools: tuple[str, ...] = ()
    """Tools this agent explicitly opts out of. Absent = no exclusions."""
    model: str | None = None
    source: Path | None = None

    def runtime_tools(self) -> tuple[str, ...] | None:
        """The tool names to keep, or ``None`` when the agent gets every tool."""
        if "*" in self.tools:
            return None
        mapped: list[str] = []
        for tool in self.tools:
            if tool in _ALIASES:
                mapped.append(_ALIASES[tool])
            else:
                mapped.append(tool.removeprefix("uc:").replace(".", "_"))
        return tuple(dict.fromkeys(mapped))

    def runtime_excluded_tools(self) -> frozenset[str]:
        """The tool names to drop, mapped like ``runtime_tools``.

        Applied after the allow-list (including the ``*`` case), so a tool
        advertised later by a plugin cannot re-add an excluded one.
        """
        mapped: list[str] = []
        for tool in self.excluded_tools:
            if tool in _ALIASES:
                mapped.append(_ALIASES[tool])
            else:
                mapped.append(tool.removeprefix("uc:").replace(".", "_"))
        return frozenset(mapped)


def agents_dir() -> Path:
    """Where a user's JSON agents live."""
    return identity.config_dir() / "agents"


def project_agents_dir(workspace: Path) -> Path:
    """Where one repository's JSON agents live."""
    return workspace / ".code_puppy" / "agents"


def files_in(folder: Path) -> Iterator[Path]:
    """Every JSON file in ``folder``, sorted by name."""
    if not folder.is_dir():
        return
    yield from sorted(folder.glob("*.json"))


def _text(data: dict[str, Any], key: str) -> str:
    value = data.get(key, "")
    return value.strip() if isinstance(value, str) else ""


def _prompt(data: dict[str, Any], key: str) -> str:
    """Read a prompt field: either a string or a 0.0.x list of lines."""
    value = data.get(key)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return "\n".join(value).strip()
    return ""


def _tools(data: dict[str, Any]) -> tuple[str, ...]:
    raw = data.get("tools")
    if not isinstance(raw, list):
        return DEFAULT_TOOLS
    names = tuple(
        item.strip() for item in raw if isinstance(item, str) and item.strip()
    )
    return names or DEFAULT_TOOLS


def _excluded_tools(data: dict[str, Any]) -> tuple[str, ...]:
    """Tools the agent opts out of. Absent or malformed = no exclusions."""
    raw = data.get("excluded_tools")
    if not isinstance(raw, list):
        return ()
    return tuple(
        item.strip() for item in raw if isinstance(item, str) and item.strip()
    )


def parse(name: str, data: dict[str, Any], source: Path | None = None) -> AgentSpec:
    """An agent from one file's parsed JSON.

    Raises ``ValueError`` for a file with no name or no system prompt, which is
    what 0.0.x skipped with a warning rather than failing startup.
    """
    agent_name = _text(data, "name") or name
    system_prompt = _prompt(data, "system_prompt")
    if not system_prompt:
        raise ValueError(f"{agent_name} has no system_prompt")
    model = _text(data, "model")
    return AgentSpec(
        name=agent_name,
        display_name=_text(data, "display_name") or agent_name,
        description=_text(data, "description")
        or _text(data, "display_name")
        or agent_name,
        system_prompt=system_prompt,
        user_prompt=_prompt(data, "user_prompt"),
        tools=_tools(data),
        excluded_tools=_excluded_tools(data),
        model=model or None,
        source=source,
    )


def load(path: Path) -> AgentSpec:
    """An agent from a JSON file. Raises ``ValueError``."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected a JSON object")
    return parse(path.stem, data, path)


def discover(
    folders: Iterable[Path],
    *,
    on_error: Callable[[Path, ValueError], None] | None = None,
) -> tuple[AgentSpec, ...]:
    """Every agent in ``folders``, later folders winning, broken files skipped.

    A broken file is the user's typo, not a reason for ``pup`` not to start.
    Pass ``on_error`` to report skipped files.
    """
    found: dict[str, AgentSpec] = {}
    for folder in folders:
        for path in files_in(folder):
            try:
                spec = load(path)
            except ValueError as exc:
                if on_error is not None:
                    on_error(path, exc)
                continue
            found[spec.name] = spec
    return tuple(found[name] for name in sorted(found))


def merge(*rosters: Sequence[AgentSpec]) -> tuple[AgentSpec, ...]:
    """The rosters in order, a later agent of the same name replacing an earlier."""
    found: dict[str, AgentSpec] = {}
    for roster in rosters:
        for spec in roster:
            found[spec.name] = spec
    return tuple(found.values())
