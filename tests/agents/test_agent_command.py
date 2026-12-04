"""``/agent`` switches the agent live; sub-agents carry tools; plugin agents show up."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.capabilities import AbstractCapability, Capability, LocalWorkspace
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.run import AgentRunResult
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai_harness.sub_agents import SubAgents
from pydantic_ai_pax.builtin_plugins.coder import CoderSettings
from pydantic_ai_pax.commands import Commands
from pydantic_ai_pax.config import Settings
from pydantic_ai_pax.config.builtins import STOCK_PLUGINS
from pydantic_ai_pax.config.settings_store import SettingsStore
from pydantic_ai_pax.plugins import PluginHost, SessionStart
from pydantic_ai_pax.plugins.loader import SessionPlugins
from pydantic_ai_pax.runtime.session import WindowsWorkspace, supports_local_workspace
from rich.console import Console

from code_puppy import callbacks
from code_puppy.agents import picker, plugin as agents_plugin
from code_puppy.agents.plugin import AgentSettings, Agents
from code_puppy.agents.spec import AgentSpec
from code_puppy.builtin_plugins import PUPPY_PLUGINS


def read_file(path: str) -> str:
    """Read a file."""
    return path


def write_file(path: str, content: str) -> str:
    """Write a file."""
    return path


def host(
    workspace: Path,
    settings: dict[str, Any] | None = None,
    *,
    force_terminal: bool = False,
) -> PluginHost[Any]:
    return PluginHost(
        name="agents",
        console=Console(force_terminal=force_terminal),
        settings=settings or {},
        commands=Commands(),
        workspace=lambda: workspace,
    )


def plugin(host_: PluginHost[Any], agent: str | None = None) -> Agents:
    return Agents(host_, AgentSettings(agent=agent))


def workspace_cap(path: Path) -> AbstractCapability[Any]:
    """LocalWorkspace on POSIX, WindowsWorkspace on Windows."""
    if supports_local_workspace():
        return LocalWorkspace(str(path))
    return WindowsWorkspace(str(path))


def main_agent(
    agents_inst: Agents,
    workspace: Path,
    call_tools: str | list[str] = "all",
) -> Agent[Any, str]:
    tools = FunctionToolset()
    tools.add_function(read_file)
    tools.add_function(write_file)
    return Agent(
        TestModel(call_tools=call_tools),
        deps_type=type(None),
        capabilities=[
            workspace_cap(workspace),
            Capability(toolsets=[tools]),
            *agents_inst.get_capabilities(),
        ],
    )


def system_prompt(result: AgentRunResult[str]) -> str:
    return "\n".join(
        message.instructions or ""
        for message in result.all_messages()
        if getattr(message, "instructions", None)
    )


def called_tools(result: AgentRunResult[str]) -> list[str]:
    return [
        part.tool_name
        for message in result.all_messages()
        for part in getattr(message, "parts", [])
        if isinstance(part, ToolCallPart)
    ]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A repository whose own agents folder holds JSON agents."""
    folder = tmp_path / "repo"
    (folder / ".code_puppy" / "agents").mkdir(parents=True)
    return folder


def add_agent(project: Path, data: dict[str, object]) -> None:
    path = project / ".code_puppy" / "agents" / f"{data['name']}.json"
    path.write_text(json.dumps(data), encoding="utf-8")


def test_the_roster_ships_builtins_plugins_and_json_agents(project: Path) -> None:
    add_agent(
        project, {"name": "reader", "system_prompt": "Read.", "tools": ["read_file"]}
    )
    callbacks.register_callback(
        "register_agents",
        lambda: [{"name": "plug-agent", "system_prompt": "Plugin prompt."}],
    )
    names = [agent.name for agent in agents_plugin.roster(project)]
    assert names[0] == "code-puppy"
    assert "planning" in names
    assert "plug-agent" in names
    assert "reader" in names


async def test_no_argument_lists_agents_when_not_a_terminal(project: Path) -> None:
    text = await plugin(host(project))._agent_command([])
    assert "code-puppy" in text
    assert "* code-puppy" in text


async def test_list_subcommand_lists_agents_even_on_a_terminal(project: Path) -> None:
    text = await plugin(host(project, force_terminal=True))._agent_command(["list"])
    assert "code-puppy" in text
    assert "* code-puppy" in text


async def test_no_argument_opens_tui_picker_on_a_terminal(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_pick(
        agents: tuple[AgentSpec, ...],
        current: AgentSpec,
        *,
        highlight: str | None = None,
    ) -> str:
        assert current.name == "code-puppy"
        assert highlight is None
        assert any(a.name == "planning" for a in agents)
        return "planning"

    monkeypatch.setattr(picker, "pick_agent", fake_pick)
    host_ = host(project, force_terminal=True)
    text = await plugin(host_)._agent_command([])
    assert "Switched to Planning Agent" in text
    assert host_.settings(AgentSettings).agent == "planning"


async def test_cancelling_the_tui_picker_leaves_the_agent_unchanged(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_cancel(
        agents: tuple[AgentSpec, ...],
        current: AgentSpec,
        *,
        highlight: str | None = None,
    ) -> None:
        return None

    monkeypatch.setattr(picker, "pick_agent", fake_cancel)
    host_ = host(project, force_terminal=True)
    text = await plugin(host_)._agent_command([])
    assert text == ""
    assert host_.settings(AgentSettings).agent is None


def test_agent_picker_builds_menu_and_preview(project: Path) -> None:
    add_agent(
        project,
        {
            "name": "reader",
            "display_name": "Reader",
            "description": "Reads files.",
            "system_prompt": "Read carefully.",
            "model": "openai:gpt-5",
            "tools": ["read_file"],
        },
    )
    agents = agents_plugin.roster(project)
    reader = next(a for a in agents if a.name == "reader")
    menu = picker.build_agent_picker(agents, reader)
    assert menu is not None
    preview = picker.agent_preview(reader)
    assert "Reader (reader)" in preview
    assert "Tools: read_file" in preview
    assert "Model: openai:gpt-5" in preview
    assert "Read carefully." in preview


async def test_switching_by_name_is_saved(project: Path) -> None:
    host_ = host(project)
    text = await plugin(host_)._agent_command(["planning"])
    assert "Switched to Planning Agent" in text
    assert host_.settings(AgentSettings).agent == "planning"


async def test_switching_by_display_name_works_too(project: Path) -> None:
    host_ = host(project)
    await plugin(host_)._agent_command(["qa", "kitten"])
    assert host_.settings(AgentSettings).agent == "qa-kitten"


async def test_an_unknown_agent_says_so_and_does_not_switch(project: Path) -> None:
    host_ = host(project)
    text = await plugin(host_)._agent_command(["nobody"])
    assert "No agent called" in text
    assert host_.settings(AgentSettings).agent is None


async def test_switching_takes_effect_immediately_on_the_next_turn(
    project: Path,
) -> None:
    """Calling ``/agent`` updates prompt and tools without reloading the plugin."""
    add_agent(
        project,
        {
            "name": "reader",
            "system_prompt": "Read only.",
            "user_prompt": "Inspect carefully.",
            "tools": ["read_file"],
        },
    )
    agents_inst = plugin(host(project))
    agent = main_agent(agents_inst, project, call_tools="all")

    # Turn 1: default code-puppy has both tools and its own prompt.
    r1 = await agent.run(
        "first", model=TestModel(call_tools=["read_file", "write_file"])
    )
    assert "You are Code Puppy, a general-purpose coding agent." in system_prompt(r1)
    assert called_tools(r1) == ["read_file", "write_file"]

    # Switch live via /agent reader (same plugin & agent capabilities!).
    await agents_inst._agent_command(["reader"])

    # Turn 2: next turn sees reader's system_prompt, user_prompt, and tool filter.
    m2 = TestModel(call_tools=["read_file"])
    r2 = await agent.run("second", model=m2)
    prompt2 = system_prompt(r2)
    assert "Read only." in prompt2
    assert "Inspect carefully." in prompt2
    assert "You are Code Puppy, a general-purpose coding agent." not in prompt2
    assert m2.last_model_request_parameters is not None
    offered = {t.name for t in m2.last_model_request_parameters.function_tools}
    assert offered == {"read_file"}


def test_a_sub_agent_keeps_its_prompt_model_and_has_no_puppy_persona(
    project: Path,
) -> None:
    add_agent(
        project,
        {
            "name": "specialist",
            "system_prompt": "You are a specialist.",
            "model": "openai:gpt-5",
            "tools": ["read_file"],
        },
    )
    agents_inst = plugin(host(project))
    sub_agents = next(
        cap for cap in agents_inst.get_capabilities() if isinstance(cap, SubAgents)
    )
    specialist = next(a for a in sub_agents.agents if a.name == "specialist")
    assert specialist.agent.model == "openai:gpt-5"

    # Run the sub-agent with a TestModel to inspect its real instructions & tools.
    model = TestModel(call_tools=[])
    result = specialist.agent.run_sync(
        "do work",
        model=model,
        capabilities=[workspace_cap(project)],
    )
    prompt = system_prompt(result)
    assert "You are a specialist." in prompt
    assert "loyal digital puppy" not in prompt
    assert model.last_model_request_parameters is not None
    offered = {t.name for t in model.last_model_request_parameters.function_tools}
    assert offered == {"read_file"}


def test_every_agent_is_a_delegate_task_target_including_plugins(
    project: Path,
) -> None:
    add_agent(project, {"name": "reader", "system_prompt": "Read."})
    callbacks.register_callback(
        "register_agents",
        lambda: [{"name": "plug-sub", "system_prompt": "Plugin sub-agent."}],
    )
    sub_agents = next(
        cap
        for cap in plugin(host(project)).get_capabilities()
        if isinstance(cap, SubAgents)
    )
    names = [agent.name for agent in sub_agents.agents]
    assert names[:3] == ["code-puppy", "planning", "qa-kitten"]
    assert "plug-sub" in names
    assert "reader" in names
    assert sub_agents.tool_name == "delegate_task"


async def test_delegated_sub_agent_executes_coding_tools_in_workspace(
    project: Path,
) -> None:
    (project / "note.txt").write_text("hello from workspace", encoding="utf-8")
    add_agent(
        project,
        {
            "name": "reader",
            "description": "Reads files.",
            "system_prompt": "Read files only.",
            "tools": ["read_file"],
        },
    )
    sub_agents = next(
        cap
        for cap in plugin(host(project)).get_capabilities()
        if isinstance(cap, SubAgents)
    )
    # Give the reader sub-agent a TestModel that calls read_file.
    reader = next(a for a in sub_agents.agents if a.name == "reader")
    sub_model = TestModel(call_tools=["read_file"])
    reader.agent.model = sub_model

    called = False

    def parent_model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal called
        if not called:
            called = True
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "delegate_task",
                        {"agent_name": "reader", "task": "read note.txt"},
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("all done")])

    parent = Agent(
        FunctionModel(parent_model_fn),
        capabilities=[workspace_cap(project), sub_agents],
    )
    result = await parent.run("delegate")
    assert result.output == "all done"
    assert sub_model.last_model_request_parameters is not None
    child_tools = {
        t.name for t in sub_model.last_model_request_parameters.function_tools
    }
    assert child_tools == {"read_file"}


async def _load_session(
    tmp_path: Path,
    workspace: Path,
    coder_settings: CoderSettings | None = None,
) -> tuple[SessionPlugins[Any], Commands]:
    store = SettingsStore(tmp_path / "config.db")
    commands = Commands()
    console = Console(record=True)
    base_agent = Agent(TestModel(call_tools=[]), name="code-puppy")
    # Exclude claude_code (depends on former_name shim installed at CLI startup).
    shipped = (*STOCK_PLUGINS, *(p for p in PUPPY_PLUGINS if p.id != "claude_code"))
    plugins = SessionPlugins(
        store=store,
        console=console,
        commands=commands,
        session_start=lambda: SessionStart(agent=base_agent, settings=Settings()),
        builtin=shipped,
        workspace=lambda: workspace,
    )
    await plugins.load_all()
    if coder_settings is not None:
        await plugins.save_settings("coder", coder_settings)
        await plugins.reload("agents")
    return plugins, commands


@pytest.mark.parametrize(
    "coder_settings",
    [
        None,
        CoderSettings(agent_folders=["agents"]),
        CoderSettings(task_control=False),
        CoderSettings(review_agent=True),
        CoderSettings(sub_agents=False),
    ],
)
async def test_agents_composes_with_coder_across_settings(
    tmp_path: Path,
    project: Path,
    coder_settings: CoderSettings | None,
) -> None:
    plugins, commands = await _load_session(tmp_path, project, coder_settings)
    caps = plugins.capabilities()
    model = TestModel(call_tools=[])
    agent = Agent(
        model,
        name="code-puppy",
        capabilities=[workspace_cap(project), *caps],
    )
    await agent.run("hello")
    assert model.last_model_request_parameters is not None
    tool_names = {t.name for t in model.last_model_request_parameters.function_tools}
    if coder_settings is not None and not coder_settings.sub_agents:
        assert "delegate_task" not in tool_names
    else:
        assert "delegate_task" in tool_names

    # Live /agent switch through the real command registry works on the next turn.
    cmd = commands.get("agent")
    assert cmd is not None
    result = cmd.handler(["planning"])
    if not isinstance(result, str):
        await result
    res2 = await agent.run("plan this")
    assert "You are a planning agent." in system_prompt(res2)
