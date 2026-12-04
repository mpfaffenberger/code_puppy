"""Pinning a model to an agent, as ``/agent`` did in 0.0.x.

A pin is the model an agent runs on, whatever model the conversation is using.
Pax hands the model chosen with ``/model`` to every run as the run's own model,
which takes precedence over anything a capability returns from ``get_model``.
A ``before_model_request`` hook may still replace the model a request is sent
to, so that is where a pin is applied: it wins over the conversation's model,
over a model chosen for a delegated task, and over the agent's own default.

``apply`` folds a pin into the agent's ``model`` for the roster, the picker,
and ``delegate_task`` (pinned first, declared second); the main conversation
reads user-saved pins only, so a repo's agent file cannot redirect it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import (
    Model,
    ModelRequestContext,
    ModelResolutionContext,
    ModelSettings,
    infer_model,
)
from pydantic_ai.tools import RunContext

from code_puppy import messaging
from code_puppy.agents.spec import AgentSpec

Pins = dict[str, str]
"""Agent name → the model ``/agent pin`` chose for it."""

Resolver = Callable[[str], Awaitable[Model | str]]
"""Resolves a model ID through the session's providers, as ``host.resolve_model`` does."""

SettingsFor = Callable[[str], ModelSettings | None]
"""One model's own settings, as ``host.model_settings`` reads them."""


def apply(agents: Iterable[AgentSpec], pins: Pins) -> tuple[AgentSpec, ...]:
    """The roster with every pin as that agent's model."""
    return tuple(
        replace(agent, model=pins[agent.name]) if agent.name in pins else agent
        for agent in agents
    )


@dataclass
class PinnedModel(AbstractCapability[Any]):
    """Send an agent's requests to the model pinned to it.

    ``name`` is read before every request step, so ``/agent pin`` takes effect
    on the next turn and switching agents changes the model with the prompt.

    The request keeps the pinned model's own settings: settings resolved for the
    conversation's model carry another provider's fields, which the pinned model
    would reject.
    """

    name: Callable[[], str | None]
    """The model to send to, read per request; ``None`` leaves the request alone."""

    resolve: Resolver
    """How a model ID becomes a model: the session's providers, then ``infer_model``."""

    settings: SettingsFor | None = None
    """The pinned model's own settings; ``None`` leaves the runtime's to apply."""

    fallback: Callable[[], str | None] | None = None
    """Conversation model ID used when a delegate's pinned ``agent.model`` fails to resolve."""

    _models: dict[str, Model] = field(
        default_factory=dict, init=False, compare=False, repr=False
    )
    _reported: set[str] = field(
        default_factory=set, init=False, compare=False, repr=False
    )
    _resolved_name: str | None = field(
        default=None, init=False, compare=False, repr=False
    )

    async def resolve_model_id(
        self, ctx: ModelResolutionContext[Any], *, model_id: str
    ) -> Model | None:
        """Resolve a delegate's pinned ``agent.model`` before the run starts.

        Resolving here sets ``ctx.model`` to the pinned model for the whole
        delegate run, so the task progress UI reports the pinned model instead
        of the parent's. When a pin cannot resolve, fall back to the
        conversation's model rather than failing the run.
        """
        if model_id != self.name():
            return None
        model = await self._model(model_id)
        if model is not None:
            self._resolved_name = model_id
            return model
        self._resolved_name = None
        if self.fallback is None:
            return None
        fallback_name = self.fallback()
        if not fallback_name or fallback_name == model_id:
            return None
        return await self._model(fallback_name)

    def get_model_settings(self) -> Callable[[RunContext[Any]], ModelSettings | None]:
        """Supply the pinned model's own settings only when the pin resolved."""
        if self.settings is None:
            return lambda _ctx: None

        def _for_resolved(_ctx: RunContext[Any]) -> ModelSettings | None:
            name = self.name()
            if not name or name != self._resolved_name:
                return None
            return self._settings_for(name)

        return _for_resolved

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        name = self.name()
        if not name or name == request_context.model_id:
            return request_context
        model = await self._model(name)
        if model is None:
            self._resolved_name = None
            return request_context
        self._resolved_name = name
        swapped = replace(request_context, model=model, model_id=name)
        if self.settings is None:
            return swapped
        return replace(swapped, model_settings=self._settings_for(name))

    async def _model(self, name: str) -> Model | None:
        """The model for ``name``, resolved once and reused; ``None`` if it cannot be."""
        cached = self._models.get(name)
        if cached is not None:
            return cached
        try:
            model = infer_model(await self.resolve(name))
        except Exception as exc:  # noqa: BLE001 - a bad pin is reported, not raised
            self._report(name, exc)
            return None
        self._models[name] = model
        return model

    def _settings_for(self, name: str) -> ModelSettings | None:
        """The pinned model's own settings, or none when the runtime cannot say."""
        assert self.settings is not None
        try:
            return self.settings(name)
        except Exception:  # noqa: BLE001 - settings are a nicety, not the pin
            return None

    def _report(self, name: str, exc: Exception) -> None:
        """Warn about an unusable pin once, so a broken one never stops a turn."""
        if name in self._reported:
            return
        self._reported.add(name)
        messaging.emit_warning(
            f"Cannot use the model pinned to this agent ({name}): {exc}. "
            "This request runs on the model already chosen for it."
        )
