"""Tests for the ``/agent`` picker ``p`` hotkey and delegate model display."""

from __future__ import annotations

from collections.abc import AsyncIterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.messages import AgentStreamEvent
from pydantic_ai.models import Model, ModelRequestContext, ModelSettings
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents
from pydantic_ai_pax.commands import Commands
from pydantic_ai_pax.plugins import CommandEnd, PluginHost
from pydantic_ai_pax.runtime.session import WindowsWorkspace, supports_local_workspace
from pydantic_ai_pax.ui.menus.field_menu import Runners
from rich.console import Console
from termflow.tui import MenuItem
from termflow.tui.menu import MenuResult

from code_puppy import messaging
from code_puppy.agents import picker
from code_puppy.agents import plugin as agents_plugin
from code_puppy.agents.pinning import Resolver, SettingsFor
from code_puppy.agents.plugin import AgentSettings, Agents, listing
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
        directory=lambda: workspace,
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


@dataclass
class _SettingsRecorder(AbstractCapability[Any]):
    seen: list[ModelSettings | None]

    async def prepare_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        self.seen.append(request_context.model_settings)
        return request_context


async def test_a_broken_delegate_pin_falls_back_to_the_conversation_model(
    project: Path,
) -> None:
    fallback_model = _NamedModel(GLOBAL)
    seen_settings: list[ModelSettings | None] = []

    async def resolve(name: str) -> Model | str:
        if name == GLOBAL:
            return fallback_model
        raise RuntimeError(f"provider down for {name}")

    inst = _plugin(
        _host(
            project,
            resolve_model=resolve,
            model_settings=lambda name: (
                {"temperature": 0.9} if name == "vllm:missing" else None
            ),
            setting={"model": GLOBAL},
        ),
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
        capabilities=[_workspace_cap(project), _SettingsRecorder(seen_settings)],
        event_stream_handler=handler,
    )
    assert result.output == f"from {GLOBAL}"
    assert stream_models == {GLOBAL}
    # The unresolvable pin's settings must not leak onto the fallback model.
    assert len(seen_settings) == 1
    assert "temperature" not in (seen_settings[0] or {})


async def test_a_broken_main_agent_pin_does_not_leak_settings_and_warns_once(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(messaging, "emit_warning", warnings.append)
    seen_settings: list[ModelSettings | None] = []

    async def broken(name: str) -> Model | str:
        raise RuntimeError(f"no provider for {name}")

    inst = _plugin(
        _host(
            project,
            resolve_model=broken,
            model_settings=lambda name: {"temperature": 0.9},
        ),
        pinned={"code-puppy": "vllm:missing"},
    )
    agent = Agent(
        _NamedModel(GLOBAL),
        name="code-puppy",
        capabilities=[
            _workspace_cap(project),
            *inst.get_capabilities(),
            _SettingsRecorder(seen_settings),
        ],
    )
    chosen = _NamedModel("chosen")
    first = await agent.run("one", model=chosen)
    second = await agent.run("two", model=chosen)
    assert first.output == "from chosen"
    assert second.output == "from chosen"
    assert seen_settings == [None, None]
    assert len(warnings) == 1
    assert "vllm:missing" in warnings[0]


async def test_a_raising_model_settings_lookup_falls_back_to_none(
    project: Path,
) -> None:
    seen_settings: list[ModelSettings | None] = []
    pinned_model = _NamedModel("deepseek-v4.1-flash")

    async def resolve(name: str) -> Model | str:
        return pinned_model

    def boom(name: str) -> ModelSettings | None:
        raise RuntimeError("settings db unavailable")

    inst = _plugin(
        _host(project, resolve_model=resolve, model_settings=boom),
        pinned={"code-puppy": PIN},
    )
    agent = Agent(
        _NamedModel(GLOBAL),
        name="code-puppy",
        capabilities=[
            _workspace_cap(project),
            *inst.get_capabilities(),
            _SettingsRecorder(seen_settings),
        ],
    )
    result = await agent.run("hello", model=_NamedModel("chosen"))
    assert result.output == "from deepseek-v4.1-flash"
    assert seen_settings == [None]


async def test_switching_between_pinned_agents_changes_the_served_model(
    project: Path,
) -> None:
    model_a = _NamedModel("pin-a")
    model_b = _NamedModel("pin-b")

    async def resolve(name: str) -> Model | str:
        return model_a if name == PIN else model_b

    inst = _plugin(
        _host(project, resolve_model=resolve),
        pinned={"code-puppy": PIN, "planning": "anthropic:claude"},
    )
    agent = Agent(
        _NamedModel(GLOBAL),
        name="code-puppy",
        capabilities=[_workspace_cap(project), *inst.get_capabilities()],
    )
    first = await agent.run("turn 1", model=_NamedModel("chosen"))
    await inst._agent_command(["planning"])
    second = await agent.run("turn 2", model=_NamedModel("chosen"))
    assert first.output == "from pin-a"
    assert second.output == "from pin-b"


async def test_pinning_and_unpinning_one_agent_preserves_other_agents_pins(
    project: Path,
) -> None:
    host_ = _host(project)
    inst = _plugin(host_)
    await inst._agent_command(["pin", PIN])
    await inst._agent_command(["planning"])
    await inst._agent_command(["pin", "anthropic:claude"])
    assert host_.settings(AgentSettings).pinned == {
        "code-puppy": PIN,
        "planning": "anthropic:claude",
    }
    await inst._agent_command(["unpin"])
    assert host_.settings(AgentSettings).pinned == {"code-puppy": PIN}


def test_listing_distinguishes_declared_models_from_pins() -> None:
    declared = AgentSpec(
        name="reader",
        display_name="Reader",
        description="Reads.",
        system_prompt="Read.",
        model="openai:gpt-5",
    )
    pinned = AgentSpec(
        name="writer",
        display_name="Writer",
        description="Writes.",
        system_prompt="Write.",
        model=PIN,
    )
    text = listing((declared, pinned), declared, pins={"writer": PIN})
    reader_line = next(r for r in text.splitlines() if "reader" in r)
    writer_line = next(r for r in text.splitlines() if "writer" in r)
    assert "(openai:gpt-5)" in reader_line
    assert "-> openai:gpt-5" not in reader_line
    assert f"-> {PIN}" in writer_line


async def test_picker_runner_preserves_unpin_vs_cancel_and_pin_agent(
    project: Path,
) -> None:
    def _runner_returning(result: MenuResult) -> Runners:
        return Runners(run_list=lambda _menu: result)

    assert (
        await picker.pick_model(
            [PIN],
            PIN,
            runners=_runner_returning(
                MenuResult(item=MenuItem("(unpin)", value=picker.UNPIN))
            ),
        )
        == ""
    )
    assert (
        await picker.pick_model(
            [PIN],
            PIN,
            runners=_runner_returning(MenuResult(cancelled=True)),
        )
        is None
    )
    assert (
        await picker.pick_model(
            [PIN],
            None,
            runners=_runner_returning(MenuResult(item=MenuItem(PIN, value=PIN))),
        )
        == PIN
    )

    agents = agents_plugin.roster(project)
    pin_result = MenuResult(
        item=MenuItem("Planning", value=picker.PinAgent("planning"))
    )
    assert await picker.pick_agent(
        agents,
        agents[0],
        runners=_runner_returning(pin_result),
    ) == picker.PinAgent("planning")


async def test_status_segment_reports_active_agents_pinned_model(
    project: Path,
) -> None:
    inst = _plugin(_host(project), pinned={"code-puppy": PIN})
    segment = inst.get_status_segments()[0]
    assert segment() == f"pinned: {PIN}"

    await inst._agent_command(["planning"])
    assert segment() == ""

    await inst._agent_command(["code-puppy"])
    assert segment() == f"pinned: {PIN}"

    await inst._agent_command(["unpin"])
    assert segment() == ""


async def test_selecting_a_model_unpins_only_the_active_agent(
    project: Path,
) -> None:
    settings_state: dict[str, Any] = {"model": "openai-codex:gpt-6-luna"}
    console = Console(record=True)
    host_ = PluginHost(
        name="agents",
        console=console,
        settings={},
        commands=Commands(),
        directory=lambda: project,
        setting=settings_state.__getitem__,
    )
    inst = _plugin(host_, pinned={"code-puppy": PIN, "planning": "anthropic:claude"})

    # Cancelling /model or editing /model settings leaves the pin intact.
    await inst.on_command_end(CommandEnd(text="/model", output="No changes."))
    await inst.on_command_end(CommandEnd(text="/model settings", output="Saved."))
    await inst.on_command_end(
        CommandEnd(text="/model nope", output="", error=ValueError("bad"))
    )
    assert inst._settings.pinned == {"code-puppy": PIN, "planning": "anthropic:claude"}

    # Re-selecting the already-saved session model via /model still unpins the active agent.
    await inst.on_command_end(
        CommandEnd(
            text="/model",
            output="Saved model. Takes effect on the next prompt.",
        )
    )
    assert inst._settings.pinned == {"planning": "anthropic:claude"}
    assert "Unpinned" in console.export_text()
    assert inst.get_status_segments()[0]() == ""

    # Switching to a pinned agent and changing the session model via /set unpins it too.
    await inst._agent_command(["planning"])
    settings_state["model"] = "openai-codex:gpt-6.3-astra"
    await inst.on_command_end(CommandEnd(text="/set", output=""))
    assert inst._settings.pinned == {}


async def test_agents_composes_with_coder_when_multiple_models_are_saved(
    tmp_path: Path, project: Path
) -> None:
    """``CoderPlugin`` attaches per-instance resolvers when saved models exist."""
    from pydantic_ai_pax.config.builtins import STOCK_PLUGINS
    from pydantic_ai_pax.config.settings_store import SettingsStore
    from pydantic_ai_pax.plugins import SessionStart
    from pydantic_ai_pax.plugins.loader import SessionPlugins

    from code_puppy.builtin_plugins import PUPPY_PLUGINS

    store = SettingsStore(tmp_path / "config.db")
    store.add_model(name="openai-codex:gpt-6-luna")
    store.add_model(name="vllm:deepseek-v4.1-flash")

    base_agent = Agent(TestModel(call_tools=[]), name="code-puppy")
    shipped = (*STOCK_PLUGINS, *(p for p in PUPPY_PLUGINS if p.id != "claude_code"))
    plugins = SessionPlugins(
        store=store,
        console=Console(record=True),
        commands=Commands(),
        session_start=lambda: SessionStart(agent=base_agent),
        builtin=shipped,
        workspace=lambda: project,
    )
    await plugins.load_all()

    agent = Agent(
        _NamedModel(GLOBAL),
        name="code-puppy",
        capabilities=[_workspace_cap(project), *plugins.capabilities()],
    )
    result = await agent.run("hello")
    assert result.output == f"from {GLOBAL}"
