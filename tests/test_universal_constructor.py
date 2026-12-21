"""0.0.x Universal Constructor tools load on demand and work with JSON agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic_ai import Agent
from pydantic_ai.capabilities import Toolset
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_pax.commands import Commands
from pydantic_ai_pax.plugins import NoSettings, PluginHost
from rich.console import Console

from code_puppy import universal_constructor as uc
from code_puppy.agents import spec as specs
from code_puppy.agents.definition import AllowedTools


def _write_uc(folder: Path, rel_path: str, source: str) -> Path:
    path = folder / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def test_discovers_sync_async_namespaced_and_get_prefixed_uc_tools(
    tmp_path: Path,
) -> None:
    _write_uc(
        tmp_path,
        "realestate/score_listing.py",
        """
TOOL_META = {
    "name": "score_listing",
    "namespace": "realestate",
    "description": "Score a house listing.",
    "enabled": True,
}

def score_listing(house_number: str) -> dict[str, str]:
    return {"house": house_number}
""",
    )
    _write_uc(
        tmp_path,
        "now.py",
        """
TOOL_META = {
    "name": "now",
    "namespace": "",
    "description": "Current time.",
    "enabled": True,
}

def get_now() -> str:
    return "today"
""",
    )
    _write_uc(
        tmp_path,
        "search/duckduckgo.py",
        """
TOOL_META = {
    "name": "duckduckgo",
    "namespace": "search",
    "description": "Search the web.",
    "enabled": True,
}

async def duckduckgo(query: str) -> str:
    return f"results:{query}"
""",
    )
    _write_uc(
        tmp_path,
        "disabled.py",
        """
TOOL_META = {
    "name": "disabled",
    "namespace": "",
    "description": "Off.",
    "enabled": False,
}

def disabled() -> str:
    return "nope"
""",
    )
    _write_uc(tmp_path, "helper.py", "X = 1\n")
    _write_uc(tmp_path, "bad-name.py", "TOOL_META = {'name': 'bad'}\ndef bad(): pass\n")

    found = {tool.wire_name: tool for tool in uc.discover(tmp_path)}
    assert set(found) == {"now", "realestate_score_listing", "search_duckduckgo"}
    assert found["realestate_score_listing"].full_name == "realestate.score_listing"
    assert found["realestate_score_listing"].func(house_number="28") == {"house": "28"}
    assert found["now"].func() == "today"


async def test_uc_tool_errors_return_structured_error_dict(tmp_path: Path) -> None:
    _write_uc(
        tmp_path,
        "boom.py",
        """
TOOL_META = {"name": "boom", "namespace": "", "description": "Explodes.", "enabled": True}
def boom() -> str:
    raise RuntimeError("kaboom")
""",
    )
    _write_uc(
        tmp_path,
        "async_boom.py",
        """
TOOL_META = {"name": "async_boom", "namespace": "", "description": "Explodes async.", "enabled": True}
async def async_boom() -> str:
    raise RuntimeError("async kaboom")
""",
    )
    found = {tool.wire_name: tool for tool in uc.discover(tmp_path)}
    assert "kaboom" in found["boom"].func()["error"]
    assert "async kaboom" in (await found["async_boom"].func())["error"]


def test_broken_uc_file_is_reported_and_skipped(tmp_path: Path) -> None:
    _write_uc(
        tmp_path,
        "missing_dep.py",
        """
TOOL_META = {"name": "missing_dep", "namespace": "", "description": "Needs dep.", "enabled": True}
import definitely_not_a_real_package_xyz
def missing_dep() -> str:
    return "ok"
""",
    )
    _write_uc(
        tmp_path,
        "good.py",
        """
TOOL_META = {"name": "good", "namespace": "", "description": "Works.", "enabled": True}
def good() -> str:
    return "ok"
""",
    )
    errors: list[Path] = []
    found = uc.discover(tmp_path, on_error=lambda path, _msg: errors.append(path))
    assert [tool.wire_name for tool in found] == ["good"]
    assert [path.name for path in errors] == ["missing_dep.py"]


def test_json_agent_runtime_tools_normalizes_uc_names() -> None:
    agent = specs.parse(
        "house",
        {
            "system_prompt": "Find houses.",
            "tools": [
                "realestate.score_listing",
                "uc:search.duckduckgo",
                "realestate_score_listing",
            ],
        },
    )
    assert agent.runtime_tools() == ("realestate_score_listing", "search_duckduckgo")


async def test_deferred_uc_toolset_can_be_loaded_and_called_with_allowed_tools(
    tmp_path: Path,
) -> None:
    _write_uc(
        tmp_path,
        "realestate/score_listing.py",
        """
TOOL_META = {
    "name": "score_listing",
    "namespace": "realestate",
    "description": "Score a house listing.",
    "enabled": True,
}

def score_listing(house_number: str) -> str:
    return f"scored:{house_number}"
""",
    )
    cap = uc.build_toolset(tmp_path)
    assert isinstance(cap, Toolset)
    assert cap.defer_loading is True

    step = 0

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "load_capability",
                        {"id": "universal_constructor"},
                    )
                ]
            )
        if step == 2:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "realestate_score_listing",
                        {"house_number": "28"},
                    )
                ]
            )
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(
        FunctionModel(model_fn),
        capabilities=[
            cap,
            AllowedTools(names=frozenset({"realestate_score_listing"})),
        ],
    )
    result = await agent.run("score 28")
    assert result.output == "done"
    tool_returns = [
        part.content
        for msg in result.all_messages()
        for part in getattr(msg, "parts", [])
        if getattr(part, "tool_name", None) == "realestate_score_listing"
        and hasattr(part, "content")
    ]
    assert tool_returns == ["scored:28"]


def test_uc_plugin_lists_tools_via_command(home: Path) -> None:
    _write_uc(
        uc.uc_dir(),
        "now.py",
        """
from pathlib import Path

with Path(__file__).with_suffix(".imports").open("a") as log:
    log.write("x")

TOOL_META = {"name": "now", "namespace": "", "description": "Current time.", "enabled": True}
def get_now() -> str:
    return "now"
""",
    )
    host: PluginHost[Any] = PluginHost(
        name="universal_constructor",
        console=Console(),
        settings={},
        commands=Commands(),
    )
    plugin = uc.UniversalConstructor(host, NoSettings())
    assert (
        plugin._uc_command([])
        == f"No Universal Constructor tools found in {uc.uc_dir()}."
    )
    caps = plugin.get_capabilities()
    assert len(caps) == 1
    out = plugin._uc_command([])
    assert "now" in out
    assert "Current time." in out
    _write_uc(
        uc.uc_dir(),
        "later.py",
        'TOOL_META = {"name": "later"}\ndef later() -> str: return "later"\n',
    )
    assert plugin._uc_command([]) == out
    assert (uc.uc_dir() / "now.imports").read_text() == "x"
