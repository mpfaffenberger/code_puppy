"""The agents Code Puppy used to ship, as JSON-agent definitions.

0.0.x built these in Python. The definitions are kept here, in the shape of a
JSON agent, so one code path builds a built-in, a user's file and a
repository's file alike. ``tools=("*",)`` keeps the runtime's own defaults:
1.0's tool names are not 0.0.x's, and a built-in that pinned the old list
would lose tools the runtime has since added.
"""

from __future__ import annotations

from code_puppy.agents.spec import AgentSpec

GENERAL = AgentSpec(
    name="code-puppy",
    display_name="Code Puppy",
    description="General-purpose coding agent; the default.",
    system_prompt="You are Code Puppy, a general-purpose coding agent.",
)

_BUILTINS = (
    GENERAL,
    AgentSpec(
        name="planning",
        display_name="Planning Agent",
        description="Reads the code and writes an implementation plan; does not edit.",
        system_prompt=(
            "You are a planning agent. Read the code, weigh the options, and "
            "write a concrete, ordered plan with the files it touches and the "
            "checks that prove it works. Do not edit files: hand the plan to "
            "the main agent."
        ),
    ),
    AgentSpec(
        name="qa-kitten",
        display_name="QA Kitten",
        description="Reviews a change for bugs, edge cases and missing tests.",
        system_prompt=(
            "You are a QA agent. Review the change for bugs, edge cases, and "
            "missing tests. Report what is wrong and where, with evidence; do "
            "not rewrite the code yourself."
        ),
    ),
    AgentSpec(
        name="code-reviewer",
        display_name="Code Reviewer",
        description="Reviews code for style, structure and maintainability.",
        system_prompt=(
            "You are a code reviewer. Judge the change against the project's "
            "own conventions and the code principles it follows. Be specific: "
            "point at the line and say what to change."
        ),
    ),
    AgentSpec(
        name="security-auditor",
        display_name="Security Auditor",
        description="Looks for injection, secrets, unsafe input and unsafe defaults.",
        system_prompt=(
            "You are a security auditor. Look for injection, leaked secrets, "
            "unsafe input handling, and unsafe defaults. Report each finding "
            "with severity and a concrete fix."
        ),
    ),
    AgentSpec(
        name="pack-leader",
        display_name="Pack Leader",
        description="Breaks a job into pieces and hands each to another agent.",
        system_prompt=(
            "You are the pack leader. Break the job into pieces, delegate each "
            "piece to the agent that fits, and assemble the results into one "
            "answer for the owner."
        ),
    ),
)

BUILTIN_AGENTS: tuple[AgentSpec, ...] = _BUILTINS
"""The roster Code Puppy ships; 0.0.x's built-in agents, minus the retired core plugins."""
