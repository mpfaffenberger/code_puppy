"""A 0.0.x JSON agent and 0.0.x plugin agent still load, and still mean what they meant."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from code_puppy import callbacks
from code_puppy.agents import builtins, plugin_agents, spec as specs
from code_puppy.agents.spec import AgentSpec


def write(folder: Path, filename: str, data: object) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def legacy_agent(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "name": "helper",
        "display_name": "Helper",
        "description": "Helps.",
        "system_prompt": "You help.",
        "tools": ["read_file", "grep"],
    }
    data.update(overrides)
    return data


def test_a_json_agent_keeps_its_0_0_x_fields(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        "helper.json",
        legacy_agent(user_prompt="Start here.", model="openai:gpt-5"),
    )
    agent = specs.load(path)
    assert agent.name == "helper"
    assert agent.display_name == "Helper"
    assert agent.system_prompt == "You help."
    assert agent.user_prompt == "Start here."
    assert agent.model == "openai:gpt-5"
    assert agent.runtime_tools() == ("read_file", "grep")


def test_list_form_system_and_user_prompts_are_joined() -> None:
    agent = specs.parse(
        "multiline",
        {
            "system_prompt": ["First line.", "Second line."],
            "user_prompt": ["Kickoff.", "Details."],
        },
    )
    assert agent.system_prompt == "First line.\nSecond line."
    assert agent.user_prompt == "Kickoff.\nDetails."


def test_the_file_name_names_an_agent_that_forgets_to() -> None:
    assert specs.parse("reader", {"system_prompt": "Read."}).name == "reader"


def test_no_tools_means_every_tool() -> None:
    assert specs.parse("reader", {"system_prompt": "Read."}).runtime_tools() is None
    assert (
        specs.parse("reader", {"system_prompt": "Read.", "tools": []}).runtime_tools()
        is None
    )
    assert (
        specs.parse(
            "reader", {"system_prompt": "Read.", "tools": ["*"]}
        ).runtime_tools()
        is None
    )


def test_0_0_x_tool_names_are_renamed_and_deduplicated_for_the_runtime() -> None:
    agent = specs.parse(
        "legacy",
        {
            "system_prompt": "Work.",
            "tools": [
                "agent_run_shell_command",
                "create_file",
                "replace_in_file",
                "delete_snippet",
                "list_directory",
                "find_files",
                "search_files",
                "invoke_agent",
                "list_agents",
            ],
        },
    )
    assert agent.runtime_tools() == (
        "shell",
        "write_file",
        "edit_file",
        "list_files",
        "grep",
        "delegate_task",
    )


def test_an_agent_without_a_prompt_is_refused() -> None:
    with pytest.raises(ValueError):
        specs.parse("empty", {"system_prompt": "   "})


def test_a_broken_file_is_reported_and_skipped(tmp_path: Path) -> None:
    write(tmp_path, "good.json", legacy_agent())
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    write(tmp_path, "empty.json", {"name": "empty"})
    errors: list[Path] = []
    found = specs.discover([tmp_path], on_error=lambda path, _exc: errors.append(path))
    assert [agent.name for agent in found] == ["helper"]
    assert {path.name for path in errors} == {"bad.json", "list.json", "empty.json"}


def test_a_project_agent_replaces_the_users_agent_of_the_same_name(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    project = tmp_path / "project"
    write(home, "helper.json", legacy_agent(system_prompt="The user's."))
    write(project, "helper.json", legacy_agent(system_prompt="The project's."))
    found = specs.discover([home, project])
    assert [agent.system_prompt for agent in found] == ["The project's."]


def test_the_builtins_are_json_agents_too() -> None:
    names = [agent.name for agent in builtins.BUILTIN_AGENTS]
    assert names[0] == "code-puppy"
    assert {"planning", "qa-kitten"} <= set(names)
    assert all(isinstance(agent, AgentSpec) for agent in builtins.BUILTIN_AGENTS)


def test_the_user_folder_is_the_0_0_x_one() -> None:
    assert specs.agents_dir().name == "agents"
    assert specs.project_agents_dir(Path("/repo")) == Path("/repo/.code_puppy/agents")


def test_plugin_agents_discover_class_json_path_and_inline(tmp_path: Path) -> None:
    json_file = write(
        tmp_path,
        "from_plugin.json",
        legacy_agent(name="json-plug", system_prompt="From JSON plugin."),
    )

    class CustomPluginAgent:
        name = "class-plug"
        display_name = "Class Plug"
        description = "A class-based plugin agent."

        def get_system_prompt(self) -> str:
            return "You are class-plug."

        def get_user_prompt(self) -> str:
            return "Say hi."

        def get_available_tools(self) -> list[str]:
            return ["read_file", "create_file"]

        def get_model_name(self) -> str:
            return "anthropic:claude-sonnet-4-6"

    callbacks.register_callback(
        "register_agents",
        lambda: [
            {"name": "json-plug", "json_path": str(json_file)},
            {"name": "class-plug", "class": CustomPluginAgent},
            {
                "name": "inline-plug",
                "system_prompt": "Inline.",
                "description": "Inline plugin agent.",
            },
        ],
    )
    found = {agent.name: agent for agent in plugin_agents.discover()}
    assert set(found) == {"json-plug", "class-plug", "inline-plug"}
    assert found["json-plug"].system_prompt == "From JSON plugin."
    assert found["class-plug"].display_name == "Class Plug"
    assert found["class-plug"].user_prompt == "Say hi."
    assert found["class-plug"].runtime_tools() == ("read_file", "write_file")
    assert found["class-plug"].model == "anthropic:claude-sonnet-4-6"
    assert found["inline-plug"].system_prompt == "Inline."


def test_broken_plugin_agent_callbacks_are_reported_and_skipped() -> None:
    def boom() -> list[dict[str, object]]:
        raise RuntimeError("plugin exploded")

    callbacks.register_callback("register_agents", boom)
    callbacks.register_callback(
        "register_agents",
        lambda: [
            {"name": "bad-entry"},
            {"name": "good-entry", "system_prompt": "Good."},
        ],
    )
    warnings: list[str] = []
    found = plugin_agents.discover(on_error=warnings.append)
    assert [agent.name for agent in found] == ["good-entry"]
    assert len(warnings) == 2
