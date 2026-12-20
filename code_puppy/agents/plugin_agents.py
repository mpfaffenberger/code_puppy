"""Discover agents registered by 0.0.x plugins via ``register_agents``.

In 0.0.x, plugins returned a dict or list of dicts from ``register_agents``:

* ``{"name": "...", "json_path": "/path/to/agent.json"}``
* ``{"name": "...", "class": MyAgentClass}``
* or an inline spec dict with ``"name"`` and ``"system_prompt"``.

Each valid entry is converted into an :class:`AgentSpec` so built-in agents,
JSON agents, and plugin agents share one roster, ``/agent`` command, and
delegation path. Broken entries are reported and skipped.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from code_puppy import callbacks
from code_puppy.agents import spec as specs
from code_puppy.agents.spec import DEFAULT_TOOLS, AgentSpec

ErrorHandler = Callable[[str], None]


def _call_if_callable(obj: object, attr: str, default: object = None) -> object:
    value = getattr(obj, attr, default)
    if callable(value):
        return value()
    return value


def _from_class(name: str, agent_class: type[Any]) -> AgentSpec:
    """Build an ``AgentSpec`` from a 0.0.x plugin agent class (duck-typed)."""
    instance = agent_class()
    agent_name = str(_call_if_callable(instance, "name", name) or name).strip() or name
    display_name = (
        str(_call_if_callable(instance, "display_name", agent_name) or "").strip()
        or agent_name
    )
    description = (
        str(_call_if_callable(instance, "description", display_name) or "").strip()
        or display_name
    )
    raw_prompt = _call_if_callable(instance, "get_system_prompt", "")
    if isinstance(raw_prompt, list) and all(isinstance(p, str) for p in raw_prompt):
        system_prompt = "\n".join(raw_prompt).strip()
    elif isinstance(raw_prompt, str):
        system_prompt = raw_prompt.strip()
    else:
        system_prompt = ""
    if not system_prompt:
        raise ValueError(f"{agent_name} has no system_prompt")

    raw_user_prompt = _call_if_callable(instance, "get_user_prompt", "")
    user_prompt = raw_user_prompt.strip() if isinstance(raw_user_prompt, str) else ""

    raw_tools = _call_if_callable(instance, "get_available_tools", None)
    if isinstance(raw_tools, (list, tuple)):
        tools = (
            tuple(t.strip() for t in raw_tools if isinstance(t, str) and t.strip())
            or DEFAULT_TOOLS
        )
    else:
        tools = DEFAULT_TOOLS

    raw_model = _call_if_callable(instance, "get_model_name", None)
    model = (
        raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else None
    )

    return AgentSpec(
        name=agent_name,
        display_name=display_name,
        description=description,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        tools=tools,
        model=model,
    )


def _from_entry(entry: dict[str, Any]) -> AgentSpec:
    raw_name = entry.get("name")
    name = raw_name.strip() if isinstance(raw_name, str) else ""
    if not name:
        raise ValueError("Plugin agent entry is missing 'name'")

    if "json_path" in entry:
        json_path = entry["json_path"]
        if not isinstance(json_path, (str, Path)):
            raise ValueError(f"{name}: 'json_path' must be a path")
        loaded = specs.load(Path(json_path))
        if loaded.name == name:
            return loaded
        return AgentSpec(
            name=name,
            display_name=loaded.display_name,
            description=loaded.description,
            system_prompt=loaded.system_prompt,
            user_prompt=loaded.user_prompt,
            tools=loaded.tools,
            excluded_tools=loaded.excluded_tools,
            model=loaded.model,
            source=loaded.source,
        )

    if "class" in entry:
        agent_class = entry["class"]
        if not isinstance(agent_class, type):
            raise ValueError(f"{name}: 'class' must be a class")
        return _from_class(name, agent_class)

    if "system_prompt" in entry:
        return specs.parse(name, entry)

    raise ValueError(f"{name}: expected 'class', 'json_path', or 'system_prompt'")


def discover(*, on_error: ErrorHandler | None = None) -> tuple[AgentSpec, ...]:
    """Collect agents from every ``register_agents`` 0.0.x plugin callback."""
    found: dict[str, AgentSpec] = {}
    for result in callbacks.fire_sync("register_agents"):
        if isinstance(result, callbacks.CallbackError):
            if on_error is not None:
                owner = result.owner or "A 0.0.x plugin"
                on_error(f"{owner} failed in register_agents: {result.error}")
            continue
        if result is None:
            continue
        entries = result if isinstance(result, (list, tuple)) else [result]
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                spec = _from_entry(entry)
            except Exception as exc:  # noqa: BLE001 - one bad plugin agent must not break the rest
                if on_error is not None:
                    on_error(f"Skipping broken plugin agent: {exc}")
                continue
            found[spec.name] = spec
    return tuple(found.values())
