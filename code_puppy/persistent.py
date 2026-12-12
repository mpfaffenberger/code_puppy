"""Session-local Astra persistent reasoning via stored OpenAI Responses."""

from dataclasses import replace
from typing import Any
from pydantic_ai import RunContext, UserError
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.models import ModelRequestContext
from pydantic_ai_pax.plugins import Command, Plugin, NoSettings, PluginHost

ASTRA = "gpt-6.3-astra"


class PersistentRequests(AbstractCapability[Any]):
    enabled = True

    async def before_model_request(
        self, ctx: RunContext[Any], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        if not self.enabled:
            return request_context
        from pydantic_ai.models.openai import OpenAIResponsesModel
        from pydantic_ai.models.openai_codex import OpenAICodexModel

        model = request_context.model
        if (
            not isinstance(model, OpenAIResponsesModel)
            or isinstance(model, OpenAICodexModel)
            or model.profile.get("openai_responses_requires_store_false")
            or model.model_name != ASTRA
        ):
            return request_context
        settings: dict[str, Any] = dict(request_context.model_settings or {})
        body = dict(settings.get("extra_body") or {})
        if (
            settings.get("openai_store") is False
            or body.get("store") is False
            or settings.get("openai_conversation_id")
            or "conversation" in body
        ):
            raise UserError(
                "Astra persistent mode needs stored Responses without Conversations. Use /persistent off."
            )
        if "tools" in body or "previous_response_id" in body:
            raise UserError(
                "Remove extra_body tools and previous_response_id overrides or use /persistent off."
            )
        for key in ("thinking", "openai_reasoning_effort", "openai_truncation"):
            settings.pop(key, None)
        body.pop("truncation", None)
        reasoning = dict(body.get("reasoning") or {})
        reasoning.pop("effort", None)
        reasoning["experimental"] = {
            **(reasoning.get("experimental") or {}),
            "persistent": {"deadline": "24h"},
        }
        body["reasoning"] = reasoning
        tools = [
            t for t in settings.get("openai_native_tools", ()) if t["type"] != "clock"
        ]
        tools.append({"type": "clock"})
        settings.update(
            extra_body=body,
            openai_native_tools=tools,
            openai_previous_response_id="auto",
            openai_store=True,
        )
        return replace(
            request_context,
            model_settings=settings,
            model_request_parameters=replace(
                request_context.model_request_parameters, thinking=None
            ),
        )


class Persistent(Plugin[NoSettings, Any]):
    def __init__(self, host: PluginHost[Any], settings: NoSettings) -> None:
        super().__init__(host, settings)
        self.requests = PersistentRequests()

    def get_capabilities(self) -> tuple[PersistentRequests]:
        return (self.requests,)

    def get_commands(self) -> tuple[Command]:
        return (
            Command(
                name="persistent",
                description="Toggle Astra 24h reasoning (stored Responses, higher cost): /persistent [on|off|status]",
                handler=self.command,
            ),
        )

    async def command(self, args: list[str]) -> str:
        if not args:
            self.requests.enabled = not self.requests.enabled
        elif args in (["on"], ["off"]):
            self.requests.enabled = args == ["on"]
        elif args != ["status"]:
            return "Usage: /persistent [on|off|status]"
        if self.requests.enabled:
            return f"Persistent reasoning on for openai-responses:{ASTRA} only (24h, stored responses, potentially higher cost)."
        return "Persistent reasoning off."
