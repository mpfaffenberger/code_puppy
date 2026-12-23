"""Per-agent tool exclusions: JSON agents may declare ``excluded_tools``.

Exclusions are subtracted after the allow-list resolves — including the
``*`` case, where ``runtime_tools()`` is ``None`` (every tool) — so a tool
advertised later by a plugin cannot re-add an excluded one. Defaults are
fail-open: no field, or a malformed one, means no exclusions, exactly as
before. Registration-scope only; this does not sandbox execution.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from code_puppy.agents.spec import AgentSpec, parse


def agent(**overrides: object) -> AgentSpec:
    data: dict[str, object] = {
        "name": "helper",
        "system_prompt": "You are a test agent.",
        "tools": ["list_files", "read_file"],
    }
    data.update(overrides)
    return parse("helper", data)


def test_excluded_tools_parsed() -> None:
    spec = agent(excluded_tools=["grep", "agent_run_shell_command"])
    assert spec.excluded_tools == ("grep", "agent_run_shell_command")
    # 0.0.x names map to 1.0 runtime names, like the allow-list does.
    assert spec.runtime_excluded_tools() == frozenset({"grep", "shell"})


def test_excluded_tools_absent_means_none() -> None:
    assert agent().excluded_tools == ()
    assert agent().runtime_excluded_tools() == frozenset()


@pytest.mark.parametrize(
    "bad", ["grep", 42, None, {"grep": True}, ["grep", 1, None, " ", "read_file"]]
)
def test_excluded_tools_malformed_fails_open(bad: object) -> None:
    spec = agent(excluded_tools=bad)
    if isinstance(bad, list):
        # Bad entries are dropped; good string entries still count.
        assert spec.excluded_tools == ("grep", "read_file")
    else:
        assert spec.excluded_tools == ()


def test_exclusions_apply_to_star_agents() -> None:
    # tools omitted -> ("*",) -> runtime_tools() is None (every tool).
    spec = parse(
        "helper",
        {
            "name": "helper",
            "system_prompt": "You are a test agent.",
            "excluded_tools": ["grep"],
        },
    )
    assert spec.runtime_tools() is None
    assert spec.runtime_excluded_tools() == frozenset({"grep"})


def test_exclusion_does_not_change_allow_list() -> None:
    spec = agent(excluded_tools=["read_file"])
    assert spec.runtime_tools() == ("list_files", "read_file")


def test_plugin_entry_carries_exclusions(tmp_path: Path) -> None:
    # plugin_agents rebuilds an AgentSpec for a renamed json_path entry;
    # exclusions must survive that rebuild.
    from code_puppy.agents.plugin_agents import _from_entry

    path = tmp_path / "helper.json"
    path.write_text(
        json.dumps(
            {
                "name": "helper",
                "system_prompt": "You are a test agent.",
                "excluded_tools": ["grep"],
            }
        )
    )
    spec = _from_entry({"name": "renamed", "json_path": path})
    assert spec.name == "renamed"
    assert spec.excluded_tools == ("grep",)
