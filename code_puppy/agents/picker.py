"""Interactive Termflow TUI pickers for ``/agent``: the roster, and the model to pin."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic_ai_pax.ui.menus.field_menu import TERMINAL, Runners
from pydantic_ai_pax.ui.menus.menu_worker import menu_key, run_worker
from pydantic_ai_pax.ui.menus.slash_search import slash_search
from pydantic_ai_pax.ui.rendering.rendering import markdown_style
from pydantic_ai_pax.ui.rendering.tool_output import terminal_text
from termflow.tui import MenuBuilder, MenuItem
from termflow.tui.menu import Menu, MenuResult

from code_puppy.agents.spec import AgentSpec

_PROMPT_PREVIEW_CHARS = 400

UNPIN = ""
"""The value of the pin picker's ``(unpin)`` row: choosing it clears the pin."""


@dataclass(frozen=True)
class PinAgent:
    """Outcome when the user presses ``p`` on an agent in the ``/agent`` picker."""

    name: str


AgentChoice = str | PinAgent | None


def agent_preview(spec: AgentSpec) -> str:
    """Right-hand preview for one agent in the ``/agent`` picker."""
    tools = spec.runtime_tools()
    tools_text = "all (*)" if tools is None else ", ".join(tools)
    lines = [
        terminal_text(f"{spec.display_name} ({spec.name})"),
        "",
        terminal_text(spec.description),
        "",
        f"Tools: {terminal_text(tools_text)}",
    ]
    if spec.model:
        lines.append(f"Model: {terminal_text(spec.model)}")
    if spec.source is not None:
        lines.append(f"Source: {terminal_text(str(spec.source))}")
    snippet = spec.system_prompt.strip()
    if len(snippet) > _PROMPT_PREVIEW_CHARS:
        snippet = snippet[:_PROMPT_PREVIEW_CHARS].rstrip() + "..."
    lines.extend(["", "Prompt:", terminal_text(snippet)])
    return "\n".join(lines)


def build_agent_picker(
    agents: Sequence[AgentSpec],
    current: AgentSpec,
    *,
    highlight: str | None = None,
) -> Menu:
    """Searchable Termflow menu listing every agent with a live preview pane."""
    by_name = {agent.name: agent for agent in agents}
    names = [agent.name for agent in agents]
    target = highlight if highlight in names else current.name
    initial = names.index(target) if target in names else 0
    items = [
        MenuItem(
            terminal_text(
                f"{agent.display_name} ({agent.name})"
                f"{' (current)' if agent.name == current.name else ''}"
            ),
            value=agent.name,
        )
        for agent in agents
    ]
    builder = (
        MenuBuilder("Select agent")
        .style(markdown_style())
        .items(items)
        .initial_index(initial)
        .list_width(36)
        .preview(
            lambda item: (
                agent_preview(by_name[item.value])
                if isinstance(item.value, str) and item.value in by_name
                else ""
            )
        )
    )

    def pin(menu: Menu, item: MenuItem) -> MenuResult | None:
        if not isinstance(item.value, str):
            return None
        return MenuResult(item=MenuItem(item.label, value=PinAgent(item.value)))

    return slash_search(
        builder,
        footer="Enter switch - p pin model - Esc close",
        key_source=menu_key,
        hotkeys={"p": pin},
    )


async def _run_picker(menu: Menu, runners: Runners) -> object | None:
    """Run a menu and return the chosen item's value, or ``None`` if cancelled."""
    result = await run_worker(lambda: runners.run_list(menu))
    if result.cancelled or result.item is None:
        return None
    return result.item.value


async def pick_agent(
    agents: Sequence[AgentSpec],
    current: AgentSpec,
    *,
    highlight: str | None = None,
    runners: Runners = TERMINAL,
) -> AgentChoice:
    """Show the ``/agent`` TUI picker: agent name to switch, ``PinAgent`` to pin, or ``None``."""
    value = await _run_picker(
        build_agent_picker(agents, current, highlight=highlight), runners
    )
    return value if isinstance(value, (str, PinAgent)) else None


def model_items(models: Sequence[str]) -> list[MenuItem]:
    """The rows of the pin picker: ``(unpin)`` first, then one row per model."""
    return [
        MenuItem(terminal_text("(unpin)"), value=UNPIN),
        *(MenuItem(terminal_text(model), value=model) for model in models),
    ]


def build_model_picker(
    models: Sequence[str],
    current: str | None,
    *,
    title: str = "Pin a model",
) -> Menu:
    """Searchable Termflow menu of the models ``/agent pin`` offers.

    ``(unpin)`` comes first, so clearing a pin costs one keystroke and no typing.
    """
    builder = (
        MenuBuilder(terminal_text(title))
        .style(markdown_style())
        .items(model_items(models))
        .initial_index(models.index(current) + 1 if current in models else 0)
        .list_width(40)
    )
    return slash_search(builder, footer="Enter pin - Esc close", key_source=menu_key)


async def pick_model(
    models: Sequence[str],
    current: str | None,
    *,
    title: str = "Pin a model",
    runners: Runners = TERMINAL,
) -> str | None:
    """Show the pin picker: the chosen model, ``""`` to unpin, or ``None`` if cancelled."""
    value = await _run_picker(build_model_picker(models, current, title=title), runners)
    return value if isinstance(value, str) else None
