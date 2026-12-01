"""Code Puppy's agents: the roster, the JSON files, and the definitions built from them.

``plugin`` is the ``agents`` plugin Code Puppy ships: it adds the chosen
agent's prompt and tool list to the main agent, offers ``/agent``, and hands
every agent to the model as a ``delegate_task`` target.
"""

from __future__ import annotations

from code_puppy.agents import plugin
from code_puppy.agents.plugin import Agents

__all__ = ["Agents", "plugin"]
