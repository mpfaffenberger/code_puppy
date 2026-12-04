"""Tests for the ``/agent`` picker ``p`` hotkey and delegate model display."""

from __future__ import annotations

from collections.abc import AsyncIterable, Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.messages import AgentStreamEvent
from pydantic_ai.models import Model, ModelSettings
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents
from pydantic_ai_pax.commands import Commands
from pydantic_ai_pax.plugins import PluginHost
from pydantic_ai_pax.runtime.session import WindowsWorkspace, supports_local_workspace
from rich.console import Console

from code_puppy.agents import picker
from code_puppy.agents import plugin as agents_plugin
from code_puppy.agents.pinning import Resolver, SettingsFor
from code_puppy.agents.plugin import AgentSettings, Agents
from code_puppy.agents.spec import AgentSpec

PIN = "vllm:deepseek-v4.1-flash"
GLOBAL = "gemini-4-neon"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root


class _NamedModel(TestModel):
    def __init__(self, label: str) -> None:
        super().__init__(call_tools=[], custom_output_text=f"from {label}")
        self._label = label

    @property
    def model_name(self) -> str:
        return self._label


def _host(
    workspace: Path,
    *,
    resolve_model: Resolver | None = None,
    model_settings: SettingsFor | None = None,
    force_terminal: bool = False,
    setting: dict[str, Any] | None = None,
) -> PluginHost[Any]:
    return PluginHost(
        name="agents",
        console=Console(force_terminal=force_terminal),
        settings={},
        commands=Commands(),
        workspace=lambda: workspace,
        resolve_model=resolve_model,
        model_settings=model_settings,
        setting=setting.__getitem__ if setting is not None else None,
    )


def _plugin(
    host_: PluginHost[Any],
    *,
    pinned: dict[str, str] | None = None,
) -> Agents:
    return Agents(host_, AgentSettings(pinned=pinned or {}))


def _workspace_cap(root: Path) -> AbstractCapability[Any]:
    return (
        LocalWorkspace(root) if supports_local_workspace() else WindowsWorkspace(root)
    )


def _delegate(inst: Agents, name: str) -> SubAgent[Any]:
    sub_agents = next(c for c in inst.get_capabilities() if isinstance(c, SubAgents))
    return next(a for a in sub_agents.agents if a.name == name)


def test_pressing_p_in_the_agent_picker_requests_a_pin_for_that_agent(
    project: Path,
) -> None:
    agents = agents_plugin.roster(project)
    current = agents[0]
    menu = picker.build_agent_picker(agents, current, highlight="planning")
    assert menu.highlighted is not None
    assert menu.highlighted.value == "planning"
    # ``slash_search`` binds hotkeys under ``slash-search:<key>`` so plain ``p``
    # triggers the handler outside a ``/`` search.
    handler = menu._key_handlers.get("slash-search:p")
    assert handler is not None
    result = handler(menu, menu.highlighted)
    assert result is not None
    assert result.item is not None
    assert result.item.value == picker.PinAgent("planning")


async def test_pressing_p_in_the_agent_menu_pins_the_highlighted_agent_and_reopens(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_ = _host(project, force_terminal=True)
    inst = _plugin(host_)
    agent_choices: list[picker.AgentChoice] = [
        picker.PinAgent("planning"),
        None,
    ]
    highlights: list[str | None] = []
    seen_models_after_pin: list[str | None] = []

    async def fake_pick_agent(
        agents: Sequence[AgentSpec],
        current: AgentSpec,
        *,
        highlight: str | None = None,
    ) -> picker.AgentChoice:
        highlights.append(highlight)
        planning = next(a for a in agents if a.name == "planning")
        seen_models_after_pin.append(planning.model)
        return agent_choices.pop(0)

    async def fake_pick_model(
        models: Sequence[str],
        current: str | None,
        *,
        title: str = "Pin a model",
    ) -> str | None:
        assert "planning" in title
        return PIN

    monkeypatch.setattr(picker, "pick_agent", fake_pick_agent)
    monkeypatch.setattr(picker, "pick_model", fake_pick_model)

    text = await inst._agent_command([])
    assert PIN in text
    assert host_.settings(AgentSettings).pinned == {"planning": PIN}
    assert host_.settings(AgentSettings).agent is None
    assert highlights == [None, "planning"]
    assert seen_models_after_pin == [None, PIN]


async def test_a_pinned_delegate_reports_its_pinned_model_in_the_event_stream(
    project: Path,
) -> None:
    """``SubAgents`` reads ``ctx.model.model_name`` for the delegation progress line."""
    pinned_model = _NamedModel("deepseek-v4.1-flash")
    seen_settings: list[ModelSettings | None] = []

    async def resolve(name: str) -> Model | str:
        if name == PIN:
            return pinned_model
        raise ValueError(f"unexpected model {name}")

    def settings_for(name: str) -> ModelSettings | None:
        chosen: ModelSettings = {"temperature": 0.2}
        seen_settings.append(chosen)
        return chosen

    inst = _plugin(
        _host(
            project,
            resolve_model=resolve,
            model_settings=settings_for,
            setting={"model": GLOBAL},
        ),
        pinned={"code-puppy": PIN},
    )
    child = _delegate(inst, "code-puppy")
    assert child.agent.model == PIN

    stream_models: set[str] = set()

    async def handler(
        ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]
    ) -> None:
        async for _ in events:
            stream_models.add(ctx.model.model_name)

    # SubAgents passes model=None when child.agent.model is not None.
    result = await child.agent.run(
        "meep",
        model=None,
        capabilities=[_workspace_cap(project)],
        event_stream_handler=handler,
    )
    assert result.output == "from deepseek-v4.1-flash"
    assert stream_models == {"deepseek-v4.1-flash"}
    assert seen_settings == [{"temperature": 0.2}]


async def test_pinning_and_unpinning_syncs_already_built_delegate_models(
    project: Path,
) -> None:
    inst = _plugin(_host(project))
    child = _delegate(inst, "code-puppy")
    assert child.agent.model is None

    await inst._agent_command(["pin", PIN])
    assert child.agent.model == PIN

    await inst._agent_command(["unpin"])
    assert child.agent.model is None


async def test_a_broken_delegate_pin_falls_back_to_the_conversation_model(
    project: Path,
) -> None:
    fallback_model = _NamedModel(GLOBAL)

    async def resolve(name: str) -> Model | str:
        if name == GLOBAL:
            return fallback_model
        raise RuntimeError(f"provider down for {name}")

    inst = _plugin(
        _host(project, resolve_model=resolve, setting={"model": GLOBAL}),
        pinned={"code-puppy": "vllm:missing"},
    )
    child = _delegate(inst, "code-puppy")

    stream_models: set[str] = set()

    async def handler(
        ctx: RunContext[Any], events: AsyncIterable[AgentStreamEvent]
    ) -> None:
        async for _ in events:
            stream_models.add(ctx.model.model_name)

    result = await child.agent.run(
        "meep",
        model=None,
        capabilities=[_workspace_cap(project)],
        event_stream_handler=handler,
    )
    assert result.output == f"from {GLOBAL}"
    assert stream_models == {GLOBAL}
