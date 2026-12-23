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
* **``/agent pin``.** A model pinned to an agent is the model that agent runs
  on, in the main conversation and when it is delegated to, whatever model the
  conversation or the delegated task chose. ``/agent unpin`` gives it back.
* **``delegate_task``.** The same definitions are handed to the harness's
  ``SubAgents`` capability, so the model can delegate to any of them.

The chosen agent's prompt is added beside the runtime's coding instructions;
its tools are the runtime's, narrowed to the tools it lists.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
from pydantic_ai.capabilities import AgentCapability
from pydantic_ai_harness.warn_on_cache_busts import WarnOnCacheBusts
from pydantic_ai_pax.builtin_plugins.coder import CACHE_NOTICES_CAPABILITY_ID
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents, TaskControl
from pydantic_ai_pax.builtin_plugins.coder import CoderSettings
from pydantic_ai_pax.config.builtins import STOCK_PLUGINS
from pydantic_ai_pax.config.settings_store import SettingsStore
from pydantic_ai_pax.runtime.session import (
    ClampOversizedParts,
    InheritedSelectionFallback,
)
from pydantic_ai_pax.plugins import (
    Command,
    CommandEnd,
    Plugin,
    PluginHost,
    SessionStart,
    StatusSegment,
)

from code_puppy import messaging, universal_constructor
from code_puppy.agents import builtins, picker, pinning, plugin_agents, spec as specs
from code_puppy.agents.definition import ActiveAgent, definition
from code_puppy.agents.pinning import Pins, PinnedModel
from code_puppy.agents.spec import AgentSpec

PLUGIN_ID = "agents"
FACTORY = "code_puppy.agents.plugin:Agents"

LIST_WORDS = frozenset({"list", "ls", "agents"})
"""Arguments that ask for the roster rather than for a switch."""

PIN_WORDS = frozenset({"pin", "model"})
"""Arguments that pin a model to the current agent."""

UNPIN_WORDS = frozenset({"unpin", "free"})
"""Arguments that give the current agent back to the conversation's model."""

_COMMAND_WORDS = LIST_WORDS | PIN_WORDS | UNPIN_WORDS
"""What ``/agent`` completes besides agent names."""

_MODEL_SWITCH_COMMANDS = frozenset({"/model", "/add_model", "/chain", "/set"})
"""Slash commands that can select a new conversation model."""

SUB_AGENTS_ID = "sub_agents"
"""The harness's own ``SubAgents`` id, so our roster composes with ``coder``'s."""

SEPARATE_SUB_AGENTS_ID = "code_puppy_agents"
"""Fallback id when ``coder`` uses custom delegation settings we cannot mirror."""

SEPARATE_DELEGATE_TOOL = "delegate_puppy_agent"
"""Tool name paired with ``SEPARATE_SUB_AGENTS_ID`` so it never collides with ``delegate_task``."""


class AgentSettings(BaseModel):
    """The agent a conversation starts with, and the models pinned to agents."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: str | None = None
    """The name chosen with ``/agent``; ``None`` means Code Puppy's own."""

    pinned: dict[str, str] = Field(default_factory=dict)
    """Agent name → the model ``/agent pin`` chose for it."""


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


def listing(
    agents: Sequence[AgentSpec],
    current: AgentSpec,
    pins: Pins | None = None,
) -> str:
    """The roster as ``/agent`` shows it, the current agent and pins marked."""
    width = max(len(agent.name) for agent in agents)

    def _model_tag(agent: AgentSpec) -> str:
        if not agent.model:
            return ""
        if pins is not None and agent.name not in pins:
            return f"({agent.model})"
        return f"-> {agent.model}"

    tags = [_model_tag(agent) for agent in agents]
    model_width = max((len(tag) for tag in tags), default=0)
    lines = [
        f"{'*' if agent.name == current.name else ' '} {agent.name:<{width}}  "
        f"{tag:<{model_width}} {agent.display_name} - {agent.description}"
        for agent, tag in zip(agents, tags, strict=True)
    ]
    return (
        "Agents (switch with /agent NAME, pin a model with /agent pin):\n"
        + "\n".join(lines)
    )


def model_listing(models: Sequence[str], current: AgentSpec, pin: str | None) -> str:
    """The models ``/agent pin`` offers, for a terminal that cannot show the menu."""
    if pin:
        head = f"Pinned to {pin}."
    elif current.model:
        head = f"No pinned model; this agent declares {current.model}."
    else:
        head = "No pinned model."
    offered = "\n".join(f"  {model}" for model in models) or "  (none saved yet)"
    return f"{head} Pin one with /agent pin MODEL.\nModels on offer:\n{offered}"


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
    cache_notices: bool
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
            cache_notices=settings.cache_notices,
            custom_delegation=(
                bool(settings.sub_agent_models)
                or settings.review_agent
                or _has_saved_delegate_models(host)
            ),
            unrestricted_filesystem=settings.unrestricted_filesystem,
            repo_context=settings.repo_context,
        )


def _has_saved_delegate_models(host: PluginHost[Any]) -> bool:
    """Whether ``coder`` will offer saved ``/model`` entries on ``SubAgents``.

    When it does, ``CoderPlugin`` attaches bound per-instance resolvers
    (``SessionModels`` / ``ModelDefaults``) to ``shared_capabilities``, which
    cannot compare equal across two ``SubAgents`` instances.
    """
    database = host.settings_database
    if database is None:
        return False
    try:
        names = SettingsStore(database).models()
    except Exception:  # noqa: BLE001 - an unreadable store must not break load
        return False
    if not names:
        return False
    try:
        active = host.setting("model")
    except KeyError:
        active = None
    return any(name != active for name in names)


def _coder_sub_agents(host: PluginHost[Any]) -> SubAgents[Any] | None:
    """Pax's loaded coder delegation, whose shared capabilities must match ours."""
    catalog = host.plugins
    loaded = getattr(catalog, "loaded", None) if catalog is not None else None
    if loaded is None:
        return None
    coder = loaded("coder")
    if coder is None:
        return None
    for capability in coder.capabilities:
        if isinstance(capability, SubAgents) and capability.id == SUB_AGENTS_ID:
            return capability
        for nested in getattr(capability, "capabilities", ()):
            if isinstance(nested, SubAgents) and nested.id == SUB_AGENTS_ID:
                return nested
    return None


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
        self._last_session_model: str | None = self._session_model()
        self._pinned = self._pin(self._current_model)
        self._delegate_agents: dict[str, Agent[Any, str]] = {}

    def _pin(
        self,
        name: Callable[[], str | None],
        *,
        fallback: Callable[[], str | None] | None = None,
    ) -> PinnedModel:
        """One capability wired to the host's resolver and model settings."""
        return PinnedModel(
            name=name,
            resolve=self.host.resolve_model,
            settings=self.host.model_settings,
            fallback=fallback,
        )

    def _session_model(self) -> str | None:
        """The conversation's ``/model`` setting, or ``None`` if unavailable."""
        try:
            session = self.host.setting("model")
        except KeyError:  # a host without Pax's settings, such as in a test
            return None
        return session if isinstance(session, str) and session else None

    def _roster(self) -> tuple[AgentSpec, ...]:
        """Every agent available here, each with the model it runs on."""
        return pinning.apply(roster(self.host.directory), self._settings.pinned)

    def _current_agent(self) -> AgentSpec:
        agents = self._roster()
        return find(agents, self._active or "") or agents[0]

    def _current_model(self) -> str | None:
        """The model pinned to the active agent by the user.

        A repository can ship ``.code_puppy/agents/code-puppy.json`` without
        asking, so a declared ``model`` is left to delegates rather than
        silently redirecting the main conversation to another provider.
        """
        return self._settings.pinned.get(self._current_agent().name)

    def _models_by_name(self) -> dict[str, str | None]:
        """The model every agent runs on right now, keyed by its own name."""
        return {agent.name: agent.model for agent in self._roster()}

    def _model_of(self, agent_name: str) -> str | None:
        """The model a named agent runs on now, so a fresh pin reaches delegates too."""
        return self._models_by_name().get(agent_name)

    def _pin_for(self, agent_name: str) -> PinnedModel:
        """The pin that decides which model one delegated agent runs on."""
        return self._pin(
            lambda: self._model_of(agent_name),
            fallback=self._session_model,
        )

    def _sync_delegate_models(self) -> None:
        """Keep each built delegate's ``.model`` in sync with its effective model.

        ``SubAgents`` inherits the parent's model whenever a delegate's
        ``.model`` is ``None`` and displays ``ctx.model.model_name`` in the
        delegation progress line. Mirroring the pin onto ``delegate.model`` lets
        ``PinnedModel.resolve_model_id`` resolve it up front so the UI shows the
        pinned model, while ``None`` restores parent inheritance after unpin.
        """
        if not self._delegate_agents:
            return
        by_name = self._models_by_name()
        for name, agent in self._delegate_agents.items():
            agent.model = by_name.get(name)

    async def on_session_start(self, event: SessionStart) -> None:
        if not self._startup_warnings_shown:
            self._startup_warnings_shown = True
            roster(self.host.directory, report_errors=True)

    async def on_command_end(self, event: CommandEnd) -> None:
        current_session_model = self._session_model()
        changed = current_session_model != self._last_session_model
        self._last_session_model = current_session_model
        if event.error is not None:
            return
        parts = event.text.strip().split(None, 1)
        if not parts or parts[0].casefold() not in _MODEL_SWITCH_COMMANDS:
            return
        if not changed and "Saved model." not in event.output:
            return
        agent = self._current_agent()
        pin = self._settings.pinned.get(agent.name)
        if pin is None:
            return
        self._unpin(agent)
        target = f"; now using {current_session_model}" if current_session_model else ""
        self.host.console.print(
            f"Unpinned {agent.display_name} ({agent.name}) from {pin}{target}.",
            markup=False,
            highlight=False,
        )

    def get_status_segments(self) -> Sequence[StatusSegment]:
        return (self._pinned_status_segment,)

    def _pinned_status_segment(self) -> str:
        pin = self._current_model()
        return f"pinned: {pin}" if pin else ""

    def get_capabilities(self) -> Sequence[AgentCapability[Any]]:
        capabilities: list[AgentCapability[Any]] = [
            ActiveAgent(current=self._current_agent),
            self._pinned,
        ]
        # Build delegates with their effective model (pin first, declared second)
        # so SubAgents resolves the pin up front and displays its real name;
        # _sync_delegate_models keeps them updated after /agent pin or unpin.
        delegation = self._delegation(self._roster())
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
        coder_delegation = _coder_sub_agents(self.host)
        if coder_delegation is not None:
            return replace(coder_delegation, agents=delegates)
        return SubAgents(
            agents=delegates,
            agent_folders=list(delegation.agent_folders) or None,
            id=SUB_AGENTS_ID,
            shared_capabilities=[
                InheritedSelectionFallback(self.host.resolve_model),
                ClampOversizedParts(),
                *(
                    [WarnOnCacheBusts(warn=False, id=CACHE_NOTICES_CAPABILITY_ID)]
                    if delegation.cache_notices
                    else []
                ),
            ],
            task_control=TaskControl() if delegation.task_control else None,
        )

    def _delegates(
        self, agents: Sequence[AgentSpec], delegation: Delegation
    ) -> tuple[SubAgent[Any], ...]:
        """Every agent as a ``delegate_task`` target, with coding tools and no persona."""
        uc_toolset = universal_constructor.build_toolset()
        self._delegate_agents = {}
        built: list[SubAgent[Any]] = []
        for agent in agents:
            built_agent = definition(
                agent,
                unrestricted_filesystem=delegation.unrestricted_filesystem,
                repo_context=delegation.repo_context,
                uc_toolset=uc_toolset,
                pinned=self._pin_for(agent.name),
            )
            self._delegate_agents[agent.name] = built_agent
            built.append(
                SubAgent(
                    built_agent,
                    name=agent.name,
                    description=agent.description,
                )
            )
        return tuple(built)

    def get_commands(self) -> Sequence[Command]:
        return (
            Command(
                name="agent",
                description=(
                    "Pick an agent from the menu, list them, switch, or pin a model: "
                    "/agent [NAME|pin [MODEL]|unpin|list]"
                ),
                handler=self._agent_command,
                during_turn=True,
                complete=self._complete,
            ),
        )

    def _complete(self, args: list[str]) -> Iterator[str]:
        """Complete an agent name, one of ``/agent``'s own words, or the model after ``pin``."""
        if len(args) >= 2 and args[0].casefold() in PIN_WORDS:
            partial = args[1].casefold()
            yield from (
                model
                for model in self._models(self._current_agent())
                if model.casefold().startswith(partial)
            )
            return
        partial = args[0].casefold() if args else ""
        yield from (word for word in sorted(_COMMAND_WORDS) if word.startswith(partial))
        yield from (
            agent.name
            for agent in self._roster()
            if agent.name.casefold().startswith(partial)
        )

    def _models(self, current: AgentSpec) -> tuple[str, ...]:
        """The models ``/agent pin`` offers: the agent's own, the session's, the saved ones."""
        session = self._session_model()
        own = [m for m in (current.model, session) if m]
        return tuple(dict.fromkeys([*own, *self._saved_models()]))

    def _saved_models(self) -> list[str]:
        """The models saved with ``/model``, or none when there is no settings store."""
        if self.host.settings_database is None:
            return []
        try:
            return SettingsStore(self.host.settings_database).models()
        except Exception:  # noqa: BLE001 - an unreadable store must not break /agent
            return []

    def _switch_to(self, agent: AgentSpec) -> str:
        self._active = agent.name
        self._settings = self._settings.model_copy(update={"agent": agent.name})
        self.host.save_settings(self._settings)
        pin = self._settings.pinned.get(agent.name)
        model = f" It runs on {pin}." if pin else ""
        return (
            f"Switched to {agent.display_name} ({agent.name}).{model} "
            f"The next turn runs with its prompt and tools."
        )

    def _pin_model(self, agent: AgentSpec, model: str) -> str:
        """Save ``model`` as the model ``agent`` runs on."""
        self._save_pins({**self._settings.pinned, agent.name: model})
        return (
            f"{agent.display_name} ({agent.name}) now runs on {model}, "
            "whatever model the conversation uses."
        )

    def _unpin(self, agent: AgentSpec) -> str:
        pins = dict(self._settings.pinned)
        if pins.pop(agent.name, None) is None:
            return f"{agent.display_name} ({agent.name}) has no pinned model."
        self._save_pins(pins)
        return f"Unpinned {agent.display_name} ({agent.name})."

    def _save_pins(self, pins: Pins) -> None:
        self._settings = self._settings.model_copy(update={"pinned": pins})
        self.host.save_settings(self._settings)
        self._sync_delegate_models()

    async def _pick_model_for(self, target: AgentSpec) -> str:
        """Open the model picker for ``target`` and apply the chosen pin or unpin."""
        models = self._models(target)
        chosen = await picker.pick_model(
            models,
            target.model,
            title=f"Pin a model for {target.display_name} ({target.name})",
        )
        if chosen is None:
            return ""
        return self._pin_model(target, chosen) if chosen else self._unpin(target)

    async def _pin_command(self, rest: list[str], current: AgentSpec) -> str:
        """``/agent pin [MODEL]``: pin a model to the current agent, or pick one."""
        if rest:
            return self._pin_model(current, " ".join(rest))
        pin = self._settings.pinned.get(current.name)
        if not self.host.console.is_terminal:
            return model_listing(self._models(current), current, pin)
        return await self._pick_model_for(current)

    async def _browse_agents(self) -> str:
        """Show the ``/agent`` picker, looping back after ``p`` pins a model."""
        highlight: str | None = None
        messages: list[str] = []
        while True:
            agents = self._roster()
            current = self._current_agent()
            choice = await picker.pick_agent(agents, current, highlight=highlight)
            if isinstance(choice, picker.PinAgent):
                target = find(agents, choice.name)
                if target is not None:
                    note = await self._pick_model_for(target)
                    if note:
                        messages.append(note)
                highlight = choice.name
                continue
            if isinstance(choice, str):
                picked = find(agents, choice)
                if picked is not None and picked.name != current.name:
                    messages.append(self._switch_to(picked))
            return "\n".join(messages)

    async def _agent_command(self, args: list[str]) -> str:
        agents = self._roster()
        current = self._current_agent()
        word = args[0].casefold() if args else ""
        if word in UNPIN_WORDS:
            return self._unpin(current)
        if word in PIN_WORDS:
            return await self._pin_command(args[1:], current)
        if word in LIST_WORDS:
            return listing(agents, current, self._settings.pinned)
        if not args:
            if not self.host.console.is_terminal:
                return listing(agents, current, self._settings.pinned)
            return await self._browse_agents()
        agent = find(agents, " ".join(args))
        if agent is None:
            return f"No agent called {' '.join(args)!r}.\n\n" + listing(
                agents, current, self._settings.pinned
            )
        return self._switch_to(agent)
