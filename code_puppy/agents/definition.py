"""Agent definitions, built with the harness's coding tools and per-agent filters.

A delegated sub-agent is a real ``pydantic_ai`` agent: it runs in the parent's
workspace with its own instructions, model, and ``Coder`` tools narrowed by
``AllowedTools`` to the tools the agent lists.

For the main agent, ``ActiveAgent`` resolves the currently selected agent's
prompt and tools on each turn, and ``pinning.PinnedModel`` beside it swaps in
any model the user pinned to that agent, so ``/agent NAME`` takes effect
immediately without reloading the plugin.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, Capability, Toolset
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import AbstractToolset
from pydantic_ai_harness.coder import Coder

from code_puppy.agents.pinning import PinnedModel
from code_puppy.agents.spec import AgentSpec


_RUNTIME_META_TOOLS: frozenset[str] = frozenset(
    {"load_capability", "search_tools", "run_code"}
)
"""Runtime meta-tools that stay available so deferred capabilities and code mode still work."""


def _keeps(
    ctx: RunContext[Any],
    definition: ToolDefinition,
    allowed: frozenset[str] | None,
    excluded: frozenset[str] = frozenset(),
) -> bool:
    """Whether ``definition`` survives this agent's tool filters.

    Exclusions win over everything except the runtime meta-tools, and apply
    also when ``allowed`` is ``None`` (the ``*`` case) — otherwise an agent
    that lists ``*`` could never opt a tool out.
    """
    if definition.name in _RUNTIME_META_TOOLS:
        return True
    if definition.name in excluded:
        return False
    return allowed is None or definition.name in allowed


def prompt_for(spec: AgentSpec) -> str:
    """The agent's system prompt, with its 0.0.x first message after it."""
    if not spec.user_prompt:
        return spec.system_prompt
    return f"{spec.system_prompt}\n\n{spec.user_prompt}"


@dataclass
class AllowedTools(AbstractCapability[Any]):
    """Keep only the named tools from whatever toolset the agent ends up with.

    ``names`` is ``None`` for an agent that lists ``*``: it gets every tool the
    runtime offers, including ones added after the agent was written — minus
    anything in ``excluded``.
    """

    names: frozenset[str] | None = None
    excluded: frozenset[str] = frozenset()

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[Any]
    ) -> AbstractToolset[Any] | None:
        allowed, excluded = self.names, self.excluded
        if allowed is None and not excluded:
            return None
        return toolset.filtered(
            lambda ctx, definition: _keeps(ctx, definition, allowed, excluded)
        )


@dataclass
class ActiveAgent(AbstractCapability[Any]):
    """Apply the currently selected agent's prompt and tools on every turn.

    Pax calls ``Plugin.get_capabilities()`` once at plugin load time, so reading
    the active agent dynamically here lets ``/agent NAME`` take effect on the
    very next turn without reloading the plugin.
    """

    current: Callable[[], AgentSpec]

    def get_instructions(self) -> Callable[[RunContext[Any]], str]:
        return lambda _ctx: prompt_for(self.current())

    def get_wrapper_toolset(
        self, toolset: AbstractToolset[Any]
    ) -> AbstractToolset[Any]:
        def allows(ctx: RunContext[Any], tool_def: ToolDefinition) -> bool:
            spec = self.current()
            return _keeps(
                ctx,
                tool_def,
                frozenset(spec.runtime_tools())
                if spec.runtime_tools() is not None
                else None,
                spec.runtime_excluded_tools(),
            )

        return toolset.filtered(allows)


def definition(
    spec: AgentSpec,
    *,
    persona: Callable[[AgentSpec], AbstractCapability[Any] | None] | None = None,
    coder: bool = True,
    unrestricted_filesystem: bool = False,
    repo_context: bool = True,
    uc_toolset: Toolset[Any] | None = None,
    pinned: PinnedModel | None = None,
) -> Agent[Any, str]:
    """A ``pydantic_ai`` agent for one built-in, JSON, or plugin agent.

    ``coder=True`` (the default for delegated sub-agents) attaches ``Coder``
    without nested sub-agents so the delegate has the workspace's file, grep,
    and shell tools, narrowed by ``AllowedTools`` to ``spec.runtime_tools()``.
    ``persona`` gives a top-level agent its persona; a delegated one omits it
    so it reports back instead of acting like the main agent.

    ``pinned`` sends the delegate's requests to the model pinned to it, so a
    model chosen for one delegated task cannot override the agent's pin.
    """
    tools = spec.runtime_tools()
    capabilities: list[AbstractCapability[Any]] = []
    if coder:
        capabilities.append(
            Coder(
                unrestricted_filesystem=unrestricted_filesystem,
                repo_context=repo_context,
                sub_agents=False,
            )
        )
    if uc_toolset is not None:
        capabilities.append(uc_toolset)
    capabilities.append(Capability(instructions=prompt_for(spec)))
    capabilities.append(
        AllowedTools(
            names=frozenset(tools) if tools is not None else None,
            excluded=spec.runtime_excluded_tools(),
        )
    )
    if persona is not None:
        own = persona(spec)
        if own is not None:
            capabilities.append(own)
    if pinned is not None:
        capabilities.append(pinned)
    return Agent(
        spec.model,
        name=spec.name,
        description=spec.description,
        capabilities=capabilities,
        defer_model_check=True,
    )
