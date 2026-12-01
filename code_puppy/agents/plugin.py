"""The agents plugin: the roster, ``/agent``, and the main agent's definition.

One plugin owns both sides of the old ``/agent`` feature, so the agents the
command lists are exactly the agents the model can delegate to:

* **The roster.** Code Puppy's built-ins, 0.0.x plugin agents (``register_agents``),
  the user's ``~/.code_puppy/agents/`` and the repository's ``.code_puppy/agents/``,
  in that order, a later agent of the same name replacing an earlier one.
* **``/agent``.** With no argument, the roster; with a name, that agent takes
  over the conversation. The switch is a switch of instructions and tools, not
  a second conversation: the history stays, so the new agent answers what was
  just asked. The next turn runs with the new agent's prompt and tools.
* **``delegate_task``.** The same definitions are handed to the harness's
  ``SubAgents`` capability, so the model can delegate to any of them.

The chosen agent's prompt is added beside the runtime's coding instructions;
its tools are the runtime's, narrowed to the tools it lists.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic_ai.capabilities import AgentCapability
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents, TaskControl
from pydantic_ai_pax.builtin_plugins.coder import CoderSettings
from pydantic_ai_pax.config.builtins import STOCK_PLUGINS
from pydantic_ai_pax.config.settings_store import SettingsStore
from pydantic_ai_pax.plugins import Command, Plugin, PluginHost, SessionStart

from code_puppy import messaging, universal_constructor
from code_puppy.agents import builtins, picker, plugin_agents, spec as specs
from code_puppy.agents.definition import ActiveAgent, definition
from code_puppy.agents.spec import AgentSpec

PLUGIN_ID = "agents"
FACTORY = "code_puppy.agents.plugin:Agents"

LIST_WORDS = frozenset({"list", "ls", "agents"})
"""Arguments that ask for the roster rather than for a switch."""

SUB_AGENTS_ID = "sub_agents"
"""The harness's own ``SubAgents`` id, so our roster composes with ``coder``'s."""

SEPARATE_SUB_AGENTS_ID = "code_puppy_agents"
"""Fallback id when ``coder`` uses custom delegation settings we cannot mirror."""

SEPARATE_DELEGATE_TOOL = "delegate_puppy_agent"
"""Tool name paired with ``SEPARATE_SUB_AGENTS_ID`` so it never collides with ``delegate_task``."""


class AgentSettings(BaseModel):
    """The agent a conversation starts with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: str | None = None
    """The name chosen with ``/agent``; ``None`` means Code Puppy's own."""


def roster(
    workspace: Path,
    *,
    report_errors: bool = False,
) -> tuple[AgentSpec, ...]:
    """Every agent available here: built-ins, plugin agents, user files, project files."""
    warn = messaging.emit_warning if report_errors else None
    file_error = (
        (
            lambda path, exc: messaging.emit_warning(
                f"Skipping broken agent {path}: {exc}"
            )
        )
        if report_errors
        else None
    )
    return specs.merge(
        builtins.BUILTIN_AGENTS,
        plugin_agents.discover(on_error=warn),
        specs.discover(
            [specs.agents_dir(), specs.project_agents_dir(workspace)],
            on_error=file_error,
        ),
    )


def find(agents: Sequence[AgentSpec], name: str) -> AgentSpec | None:
    """The agent called ``name``, by name or by display name, case-insensitively."""
    wanted = name.strip().casefold()
    if not wanted:
        return None
    for agent in agents:
        if wanted in (agent.name.casefold(), agent.display_name.casefold()):
            return agent
    return None


def listing(agents: Sequence[AgentSpec], current: AgentSpec) -> str:
    """The roster as ``/agent`` shows it, the current agent marked."""
    width = max(len(agent.name) for agent in agents)
    lines = [
        f"{'*' if agent.name == current.name else ' '} {agent.name:<{width}}  "
        f"{agent.display_name} - {agent.description}"
        for agent in agents
    ]
    return "Agents (switch with /agent NAME):\n" + "\n".join(lines)


@dataclass(frozen=True)
class Delegation:
    """How the loaded ``coder`` plugin delegates, which our roster has to match.

    ``CoderPlugin`` contributes a ``SubAgents`` of its own. Two ``SubAgents``
    with the same id compose only when they agree on every field except the
    roster, so we read ``coder``'s live ``CoderSettings`` from ``host.plugins``.
    """

    agent_folders: tuple[str, ...]
    sub_agents: bool
    task_control: bool
    custom_delegation: bool
    unrestricted_filesystem: bool
    repo_context: bool

    @classmethod
    def of(cls, host: PluginHost[Any]) -> Delegation:
        """Read ``coder``'s active settings from the loaded plugin catalog."""
        settings = _coder_settings(host)
        folders = settings.folders(home=Path.home())
        return cls(
            agent_folders=tuple(str(folder) for folder in folders),
            sub_agents=settings.sub_agents,
            task_control=settings.task_control,
            custom_delegation=bool(settings.delegate_models) or settings.review_agent,
            unrestricted_filesystem=settings.unrestricted_filesystem,
            repo_context=settings.repo_context,
        )


def _coder_settings(host: PluginHost[Any]) -> CoderSettings:
    """``coder``'s effective settings, safe to read during plugin load in any order.

    Reads the persisted ``coder`` declaration from ``host.settings_database``
    when present (avoiding re-entrant ``host.plugins.listing()`` during load),
    otherwise falls back to ``STOCK_PLUGINS``'s ``coder`` declaration.
    """
    raw: dict[str, Any] | None = None
    if host.settings_database is not None:
        stored = next(
            (
                p
                for p in SettingsStore(host.settings_database).plugins()
                if p.id == "coder"
            ),
            None,
        )
        if stored is not None:
            raw = dict(stored.settings)
    if raw is None:
        stock = next((p for p in STOCK_PLUGINS if p.id == "coder"), None)
        if stock is not None:
            raw = dict(stock.settings)
    if raw is None:
        return CoderSettings()
    return CoderSettings.model_validate(raw)


class Agents(Plugin[AgentSettings, Any]):
    """Ships Code Puppy's agents, loads JSON & plugin agents, and switches between them."""

    def __init__(self, host: PluginHost[Any], settings: AgentSettings) -> None:
        super().__init__(host, settings)
        self._active: str | None = settings.agent
        self._startup_warnings_shown = False

    def _current_agent(self) -> AgentSpec:
        agents = roster(self.host.workspace)
        return find(agents, self._active or "") or agents[0]

    async def on_session_start(self, event: SessionStart) -> None:
        if not self._startup_warnings_shown:
            self._startup_warnings_shown = True
            roster(self.host.workspace, report_errors=True)

    def get_capabilities(self) -> Sequence[AgentCapability[Any]]:
        capabilities: list[AgentCapability[Any]] = [
            ActiveAgent(current=self._current_agent),
        ]
        delegation = self._delegation(roster(self.host.workspace))
        if delegation is not None:
            capabilities.append(delegation)
        return tuple(capabilities)

    def _delegation(self, agents: Sequence[AgentSpec]) -> SubAgents[Any] | None:
        """``delegate_task`` over every agent, matching ``coder``'s own settings."""
        delegation = Delegation.of(self.host)
        if not delegation.sub_agents:
            return None
        delegates = self._delegates(agents, delegation)
        if delegation.custom_delegation:
            # ``CoderPlugin`` attaches bound per-instance resolvers when
            # ``delegate_models`` or ``review_agent`` is enabled, which cannot
            # compare equal across two ``SubAgents`` instances. Keep our roster
            # under its own id/tool name instead of crashing ``SubAgents.combine``.
            return SubAgents(
                agents=delegates,
                id=SEPARATE_SUB_AGENTS_ID,
                tool_name=SEPARATE_DELEGATE_TOOL,
            )
        return SubAgents(
            agents=delegates,
            agent_folders=list(delegation.agent_folders) or None,
            id=SUB_AGENTS_ID,
            task_control=TaskControl() if delegation.task_control else None,
        )

    def _delegates(
        self, agents: Sequence[AgentSpec], delegation: Delegation
    ) -> tuple[SubAgent[Any], ...]:
        """Every agent as a ``delegate_task`` target, with coding tools and no persona."""
        uc_toolset = universal_constructor.build_toolset()
        return tuple(
            SubAgent(
                definition(
                    agent,
                    unrestricted_filesystem=delegation.unrestricted_filesystem,
                    repo_context=delegation.repo_context,
                    uc_toolset=uc_toolset,
                ),
                name=agent.name,
                description=agent.description,
            )
            for agent in agents
        )

    def get_commands(self) -> Sequence[Command]:
        return (
            Command(
                name="agent",
                description="Pick an agent from the menu, list them, or switch: /agent [NAME]",
                handler=self._agent_command,
                during_turn=True,
                complete=lambda args: (
                    agent.name
                    for agent in roster(self.host.workspace)
                    if not args or agent.name.startswith(args[0])
                ),
            ),
        )

    def _switch_to(self, agent: AgentSpec) -> str:
        self._active = agent.name
        self._settings = AgentSettings(agent=agent.name)
        self.host.save_settings(self._settings)
        return (
            f"Switched to {agent.display_name} ({agent.name}). "
            f"The next turn runs with its prompt and tools."
        )

    async def _agent_command(self, args: list[str]) -> str:
        agents = roster(self.host.workspace)
        current = self._current_agent()
        if args and args[0].casefold() in LIST_WORDS:
            return listing(agents, current)
        if not args:
            if not self.host.console.is_terminal:
                return listing(agents, current)
            chosen_name = await picker.pick_agent(agents, current)
            if chosen_name is None:
                return ""
            picked = find(agents, chosen_name)
            if picked is None:
                return ""
            if picked.name == current.name:
                return ""
            return self._switch_to(picked)
        agent = find(agents, " ".join(args))
        if agent is None:
            return f"No agent called {' '.join(args)!r}.\n\n" + listing(agents, current)
        return self._switch_to(agent)
