"""Thin 0.0.x ``BaseAgent`` facade so 0.0.x plugin agents import and register.

0.0.x plugins that register Python agent classes via ``register_agents``
subclass ``code_puppy.agents.base_agent.BaseAgent``. Code Puppy 1.0 reads
their metadata (``name``, ``display_name``, ``description``,
``get_system_prompt``, ``get_user_prompt``, ``get_available_tools``,
``get_model_name``) and runs them through the pax runtime.
"""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod

__all__ = ["BaseAgent"]


class BaseAgent(ABC):
    """Minimal 0.0.x base class for plugin-defined agents."""

    def __init__(self) -> None:
        self.id: str = str(uuid.uuid4())

    @property
    @abstractmethod
    def name(self) -> str:
        """Unique identifier for this agent."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-readable display name for this agent."""

    @property
    @abstractmethod
    def description(self) -> str:
        """Short description of what this agent does."""

    @abstractmethod
    def get_system_prompt(self) -> str:
        """Return the system prompt for this agent."""

    @abstractmethod
    def get_available_tools(self) -> list[str]:
        """Return the list of tool names this agent can use."""

    def get_user_prompt(self) -> str | None:
        """Optional opening prompt appended after the system prompt."""
        return None

    def get_model_name(self) -> str | None:
        """Optional preferred model name for this agent."""
        return None
