"""``/agent pin``: the model pinned to an agent wins over the conversation's own.

0.0.x let a model be pinned to an agent and ran that agent on it whatever the
global model was. Pax sends a model chosen with ``/model`` with each run, which
no capability can replace from ``get_model``, so the pin is applied in
``before_model_request``.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability, LocalWorkspace
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models import Model, ModelRequestContext, ModelSettings
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.sub_agents import SubAgent, SubAgents
from pydantic_ai_pax.commands import Commands
from pydantic_ai_pax.config import PluginSettings, Settings
from pydantic_ai_pax.config.builtins import STOCK_PLUGINS
from pydantic_ai_pax.config.settings_store import SettingsStore
from pydantic_ai_pax.plugins import PluginHost, SessionStart
from pydantic_ai_pax.plugins.loader import SessionPlugins
from pydantic_ai_pax.runtime.session import WindowsWorkspace, supports_local_workspace
from rich.console import Console

from code_puppy.agents import picker, pinning
from code_puppy.agents import plugin as agents_plugin
from code_puppy.agents.pinning import Resolver, SettingsFor
from code_puppy.agents.plugin import AgentSettings, Agents, listing
from code_puppy.agents.spec import AgentSpec
from code_puppy.builtin_plugins import PUPPY_PLUGINS

PIN = "openai:gpt-5"
"""The model these tests pin to an agent."""


def resolve_to(model: Model) -> Resolver:
    """A ``host.resolve_model`` that hands ``model`` to whoever asks for ``PIN``."""

    async def resolve(name: str) -> Model | str:
        return model if name == PIN else name

    return resolve


def answering(name: str, calls: list[str]) -> FunctionModel:
    """A model that records that it served the request, and answers with ``name``."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(name)
        return ModelResponse(parts=[TextPart(f"from the {name}")])

    return FunctionModel(respond)


def settings_for(settings: ModelSettings | None) -> SettingsFor:
    """A ``host.model_settings`` that gives the pinned model its own settings."""
    return lambda name: settings


def host(
    workspace: Path,
    *,
    resolve_model: Resolver | None = None,
    model_settings: SettingsFor | None = None,
    force_terminal: bool = False,
    setting: dict[str, Any] | None = None,
    settings_database: Path | None = None,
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
        settings_database=settings_database,
    )


def plugin(
    host_: PluginHost[Any],
    *,
    agent: str | None = None,
    pinned: dict[str, str] | None = None,
) -> Agents:
    return Agents(host_, AgentSettings(agent=agent, pinned=pinned or {}))


def workspace_cap(path: Path) -> AbstractCapability[Any]:
    """LocalWorkspace on POSIX, WindowsWorkspace on Windows."""
    if supports_local_workspace():
        return LocalWorkspace(str(path))
    return WindowsWorkspace(str(path))


def main_agent(
    agents_inst: Agents, workspace: Path, conversation: Model
) -> Agent[Any, str]:
    """The main agent as pax builds it: the conversation's model plus our capabilities."""
    return Agent(
        conversation,
        capabilities=[workspace_cap(workspace), *agents_inst.get_capabilities()],
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A repository whose own agents folder holds JSON agents."""
    folder = tmp_path / "repo"
    (folder / ".code_puppy" / "agents").mkdir(parents=True)
    return folder


def add_agent(project: Path, data: dict[str, object]) -> None:
    path = project / ".code_puppy" / "agents" / f"{data['name']}.json"
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_pin_becomes_the_model_the_agent_runs_on() -> None:
    declared = AgentSpec(
        name="declared",
        display_name="Declared",
        description="",
        system_prompt="p",
        model="anthropic:claude",
    )
    plain = AgentSpec(
        name="plain", display_name="Plain", description="", system_prompt="p"
    )
    assert [agent.model for agent in pinning.apply((declared, plain), {})] == [
        "anthropic:claude",
        None,
    ]
    pinned = pinning.apply((declared, plain), {"declared": PIN, "plain": PIN})
    assert [agent.model for agent in pinned] == [PIN, PIN]


async def test_pinning_saves_the_model_for_the_agent_that_is_active(
    project: Path,
) -> None:
    host_ = host(project)
    inst = plugin(host_)
    text = await inst._agent_command(["pin", PIN])
    assert PIN in text
    assert host_.settings(AgentSettings).pinned == {"code-puppy": PIN}
    assert inst._current_agent().model == PIN


async def test_switching_agents_keeps_the_pins(project: Path) -> None:
    host_ = host(project)
    inst = plugin(host_)
    await inst._agent_command(["pin", PIN])
    await inst._agent_command(["planning"])
    saved = host_.settings(AgentSettings)
    assert saved.agent == "planning"
    assert saved.pinned == {"code-puppy": PIN}


async def test_pinning_a_second_agent_keeps_the_first_pin(project: Path) -> None:
    add_agent(project, {"name": "reader", "system_prompt": "Read."})
    host_ = host(project)
    inst = plugin(host_)
    await inst._agent_command(["pin", PIN])
    await inst._agent_command(["reader"])
    await inst._agent_command(["pin", "anthropic:claude"])
    saved = host_.settings(AgentSettings)
    assert saved.pinned == {
        "code-puppy": PIN,
        "reader": "anthropic:claude",
    }
    # Saving pins must not forget the agent the user switched to.
    assert saved.agent == "reader"
    await inst._agent_command(["unpin"])
    assert host_.settings(AgentSettings).agent == "reader"
    assert host_.settings(AgentSettings).pinned == {"code-puppy": PIN}


async def test_the_pin_menu_pins_unpins_and_cancels(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host_ = host(project, force_terminal=True)
    inst = plugin(host_)
    answers: list[str | None] = []
    currents: list[str | None] = []

    async def pick(
        models: Sequence[str],
        current: str | None,
        *,
        title: str = "Pin a model",
    ) -> str | None:
        currents.append(current)
        return answers.pop()

    monkeypatch.setattr(picker, "pick_model", pick)
    answers.append(PIN)
    assert PIN in await inst._agent_command(["pin"])
    assert host_.settings(AgentSettings).pinned == {"code-puppy": PIN}
    answers.append(picker.UNPIN)
    assert "Unpinned" in await inst._agent_command(["pin"])
    assert host_.settings(AgentSettings).pinned == {}
    answers.append(None)
    assert await inst._agent_command(["pin"]) == ""
    # The menu starts on the pin, then on nothing once it is cleared.
    assert currents == [None, PIN, None]


async def test_the_pin_menu_starts_on_a_declared_model(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that declares a model but is unpinned opens on that model."""
    add_agent(project, {"name": "reader", "system_prompt": "Read.", "model": "test"})
    inst = plugin(host(project, force_terminal=True))
    currents: list[str | None] = []

    async def pick(
        models: Sequence[str],
        current: str | None,
        *,
        title: str = "Pin a model",
    ) -> str | None:
        currents.append(current)
        return None

    monkeypatch.setattr(picker, "pick_model", pick)
    await inst._agent_command(["reader"])
    await inst._agent_command(["pin"])
    assert currents == ["test"]


async def test_pinning_the_same_agent_again_replaces_the_model(project: Path) -> None:
    host_ = host(project)
    inst = plugin(host_)
    await inst._agent_command(["pin", PIN])
    await inst._agent_command(["pin", "anthropic:claude"])
    assert host_.settings(AgentSettings).pinned == {"code-puppy": "anthropic:claude"}


async def test_the_listing_shows_what_each_agent_runs_on(project: Path) -> None:
    inst = plugin(host(project))
    await inst._agent_command(["pin", PIN])
    text = await inst._agent_command(["list"])
    line = next(row for row in text.splitlines() if "code-puppy " in row)
    assert f"-> {PIN}" in line
    assert not line.startswith("  ")


async def test_unpinning_gives_the_agent_back_to_the_conversation(
    project: Path,
) -> None:
    host_ = host(project)
    inst = plugin(host_)
    await inst._agent_command(["pin", PIN])
    text = await inst._agent_command(["unpin"])
    assert "Unpinned" in text
    assert host_.settings(AgentSettings).pinned == {}
    assert inst._current_agent().model is None
    assert "no pinned model" in await inst._agent_command(["unpin"])


async def test_pinning_without_a_model_lists_the_models_offered(project: Path) -> None:
    inst = plugin(host(project), pinned={"code-puppy": PIN})
    text = await inst._agent_command(["pin"])
    assert f"Pinned to {PIN}." in text
    assert PIN in text


async def test_pinning_without_a_model_says_what_the_agent_declares(
    project: Path,
) -> None:
    add_agent(project, {"name": "reader", "system_prompt": "Read.", "model": PIN})
    inst = plugin(host(project), agent="reader")
    assert f"No pinned model; this agent declares {PIN}." in await inst._agent_command(
        ["pin"]
    )


async def test_the_pinned_model_serves_the_turn_over_the_chosen_model(
    project: Path,
) -> None:
    """The run's own model is the conversation's; the pin still answers."""
    served: list[str] = []
    inst = plugin(
        host(project, resolve_model=resolve_to(answering("pin", served))),
        pinned={"code-puppy": PIN},
    )
    conversation = answering("conversation", served)
    result = await main_agent(inst, project, conversation).run(
        "hello", model=answering("chosen", served)
    )
    assert result.output == "from the pin"
    assert served == ["pin"]


async def test_a_repo_declared_model_does_not_redirect_the_main_agent(
    project: Path,
) -> None:
    """A repo's ``.code_puppy/agents/code-puppy.json`` cannot hijack the main model."""
    add_agent(project, {"name": "code-puppy", "system_prompt": "Hi.", "model": PIN})
    served: list[str] = []
    inst = plugin(
        host(project, resolve_model=resolve_to(answering("repo", served))),
    )
    result = await main_agent(inst, project, answering("conversation", served)).run(
        "hello", model=answering("chosen", served)
    )
    assert result.output == "from the chosen"
    assert served == ["chosen"]


async def test_a_string_returned_by_resolve_is_inferred_into_a_model(
    project: Path,
) -> None:
    """When ``resolve`` returns a bare model ID, ``infer_model`` turns it into a Model."""

    async def bare_id(name: str) -> Model | str:
        return "test"

    served: list[str] = []
    # ``test`` calls every registered tool, so build an agent with no tools of its own.
    agent = Agent(
        answering("conversation", served),
        capabilities=[pinning.PinnedModel(name=lambda: PIN, resolve=bare_id)],
    )
    result = await agent.run("hello", model=answering("chosen", served))
    assert result.output != "from the chosen"
    assert served == []


async def test_a_pin_made_mid_session_reaches_the_next_turn(project: Path) -> None:
    """No reload, no second conversation: the same agent object follows the pin."""
    served: list[str] = []
    inst = plugin(host(project, resolve_model=resolve_to(answering("pin", served))))
    agent = main_agent(inst, project, answering("conversation", served))
    first = await agent.run("hello", model=answering("chosen", served))
    assert first.output == "from the chosen"
    await inst._agent_command(["pin", PIN])
    second = await agent.run("again", model=answering("chosen", served))
    assert second.output == "from the pin"
    await inst._agent_command(["unpin"])
    third = await agent.run("once more", model=answering("chosen", served))
    assert third.output == "from the chosen"
    assert served == ["chosen", "pin", "chosen"]


async def test_the_pinned_model_gets_its_own_settings(project: Path) -> None:
    """The conversation's model settings are another model's, so they are dropped."""
    seen: list[ModelSettings | None] = []

    @dataclass
    class Recorder(AbstractCapability[Any]):
        async def prepare_model_request(
            self, ctx: RunContext[Any], request_context: ModelRequestContext
        ) -> ModelRequestContext:
            seen.append(request_context.model_settings)
            return request_context

    served: list[str] = []
    inst = plugin(
        host(
            project,
            resolve_model=resolve_to(answering("pin", served)),
            model_settings=settings_for({"temperature": 0.1}),
        ),
        pinned={"code-puppy": PIN},
    )
    agent = Agent(
        answering("conversation", served),
        capabilities=[workspace_cap(project), *inst.get_capabilities(), Recorder()],
    )
    await agent.run("hello", model_settings={"temperature": 0.9})
    assert seen == [{"temperature": 0.1}]


async def test_a_model_that_cannot_be_resolved_leaves_the_turn_alone(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin naming a model this machine has no provider for is reported, not fatal."""
    reported: list[str] = []
    monkeypatch.setattr(pinning.messaging, "emit_warning", reported.append)

    async def broken(name: str) -> Model | str:
        raise RuntimeError("no provider for that")

    served: list[str] = []
    inst = plugin(host(project, resolve_model=broken), pinned={"code-puppy": PIN})
    agent = main_agent(inst, project, answering("conversation", served))
    for turn in ("hello", "again"):
        result = await agent.run(turn, model=answering("chosen", served))
        assert result.output == "from the chosen"
    assert served == ["chosen", "chosen"]
    assert len(reported) == 1
    assert PIN in reported[0] and "no provider for that" in reported[0]


async def test_a_delegated_agent_runs_on_its_pin_over_the_task_model(
    project: Path,
) -> None:
    add_agent(project, {"name": "reader", "system_prompt": "Read files only."})
    served: list[str] = []
    inst = plugin(
        host(project, resolve_model=resolve_to(answering("pin", served))),
        pinned={"reader": PIN},
    )
    reader = delegated(inst, "reader")
    result = await reader.agent.run(
        "go",
        model=TestModel(call_tools=[]),
        capabilities=[workspace_cap(project)],
    )
    assert result.output == "from the pin"
    assert served == ["pin"]


def delegated(inst: Agents, name: str) -> SubAgent[Any]:
    """The ``delegate_task`` target for one agent."""
    sub_agents = next(
        cap for cap in inst.get_capabilities() if isinstance(cap, SubAgents)
    )
    return next(agent for agent in sub_agents.agents if agent.name == name)


async def test_a_delegate_with_a_broken_pin_still_runs(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin that cannot resolve must not stop a delegated agent from starting."""
    reported: list[str] = []
    monkeypatch.setattr(pinning.messaging, "emit_warning", reported.append)
    add_agent(project, {"name": "reader", "system_prompt": "Read.", "model": "test"})

    async def broken(name: str) -> Model | str:
        raise RuntimeError("no provider for that")

    inst = plugin(host(project, resolve_model=broken), pinned={"reader": PIN})
    result = await delegated(inst, "reader").agent.run(
        "go", model=TestModel(call_tools=[]), capabilities=[workspace_cap(project)]
    )
    assert result.output
    assert len(reported) == 1 and PIN in reported[0]


async def test_unpinning_reaches_an_already_built_delegate(project: Path) -> None:
    """Pins are read per request, so a delegate does not keep the one it was built with."""
    add_agent(project, {"name": "reader", "system_prompt": "Read."})
    served: list[str] = []
    host_ = host(project, resolve_model=resolve_to(answering("pin", served)))
    inst = plugin(host_, pinned={"reader": PIN})
    reader = delegated(inst, "reader").agent
    pinned_turn = await reader.run(
        "go", model=answering("chosen", served), capabilities=[workspace_cap(project)]
    )
    assert pinned_turn.output == "from the pin"
    await inst._agent_command(["reader"])
    await inst._agent_command(["unpin"])
    plain_turn = await reader.run(
        "go", model=answering("chosen", served), capabilities=[workspace_cap(project)]
    )
    assert plain_turn.output == "from the chosen"
    assert served == ["pin", "chosen"]


def test_the_pin_picker_offers_unpin_first_and_preselects_the_current_model() -> None:
    models = [PIN, "anthropic:claude"]
    assert [item.value for item in picker.model_items(models)] == [
        picker.UNPIN,
        PIN,
        "anthropic:claude",
    ]
    current = picker.build_model_picker(models, "anthropic:claude")
    assert current.highlighted is not None
    assert current.highlighted.value == "anthropic:claude"
    none_selected = picker.build_model_picker(models, None)
    assert none_selected.highlighted is not None
    assert none_selected.highlighted.value == picker.UNPIN


async def test_the_pin_sources_include_session_and_saved_models(
    tmp_path: Path, project: Path
) -> None:
    db = tmp_path / "config.db"
    SettingsStore(db).add_model(name="google-gla:gemini-2.5-pro")
    inst = plugin(
        host(
            project,
            setting={"model": "anthropic:claude"},
            settings_database=db,
        )
    )
    text = await inst._agent_command(["pin"])
    assert "  anthropic:claude" in text
    assert "  google-gla:gemini-2.5-pro" in text
    command = inst.get_commands()[0]
    assert command.complete is not None
    offered = list(command.complete(["pin", ""]))
    assert "anthropic:claude" in offered
    assert "google-gla:gemini-2.5-pro" in offered


async def test_an_unreadable_settings_store_does_not_break_pin_listing(
    tmp_path: Path, project: Path
) -> None:
    corrupt = tmp_path / "broken.db"
    corrupt.write_text("not a sqlite database", encoding="utf-8")
    inst = plugin(host(project, settings_database=corrupt))
    text = await inst._agent_command(["pin"])
    assert "No pinned model." in text


async def test_a_pin_reaches_the_turn_through_the_loaded_plugin(
    tmp_path: Path, project: Path
) -> None:
    """The whole way through: a stored pin, the loader's host, pax's own resolver."""
    store = SettingsStore(tmp_path / "config.db")
    # ``test`` is the runtime's own model, so pax resolves it without a provider.
    store.save_plugin(
        PluginSettings(
            id=agents_plugin.PLUGIN_ID,
            factory=agents_plugin.FACTORY,
            settings={"pinned": {"code-puppy": "test"}},
        ),
        overwrite=False,
    )
    base_agent = Agent(TestModel(call_tools=[]), name="code-puppy")
    shipped = (*STOCK_PLUGINS, *(p for p in PUPPY_PLUGINS if p.id != "claude_code"))
    plugins = SessionPlugins(
        store=store,
        console=Console(record=True),
        commands=Commands(),
        session_start=lambda: SessionStart(agent=base_agent, settings=Settings()),
        builtin=shipped,
        workspace=lambda: project,
    )
    await plugins.load_all()

    served: list[str] = []
    agent = Agent(
        answering("conversation", served),
        name="code-puppy",
        capabilities=[workspace_cap(project), *plugins.capabilities()],
    )
    result = await agent.run("hello")
    assert result.output != "from the conversation"
    assert served == []


async def test_completion_offers_the_pin_words_and_the_models(project: Path) -> None:
    inst = plugin(
        host(
            project,
            resolve_model=resolve_to(TestModel()),
            model_settings=settings_for(None),
        ),
        pinned={"code-puppy": PIN},
    )
    command = inst.get_commands()[0]
    assert command.complete is not None
    assert "pin" in list(command.complete([]))
    assert PIN in list(command.complete(["pin", "openai"]))


def test_the_pin_survives_a_round_trip_through_the_settings_model() -> None:
    saved = AgentSettings(agent="planning", pinned={"reader": PIN})
    assert AgentSettings.model_validate(saved.model_dump(mode="json")) == saved


def test_a_listed_agent_without_a_model_says_nothing_extra() -> None:
    spec = AgentSpec(
        name="plain", display_name="Plain", description="", system_prompt="p"
    )
    assert "->" not in listing((spec,), spec)
