import json
import httpx
import pytest
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai_pax.plugins import NoSettings
from code_puppy.persistent import Persistent, ASTRA


@pytest.mark.asyncio
async def test_persistent() -> None:
    plugin = Persistent(None, NoSettings())
    cmd = plugin.get_commands()[0]
    assert cmd.name == "persistent"
    assert "on for" in await cmd.handler(["status"])
    sent = []

    def respond(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        output = (
            [
                dict(
                    type="function_call",
                    name="ping",
                    call_id="call_1",
                    arguments="{}",
                    id="fc_1",
                )
            ]
            if len(sent) == 1
            else [
                dict(
                    type="message",
                    id="msg_1",
                    role="assistant",
                    status="completed",
                    content=[dict(type="output_text", text="done", annotations=[])],
                )
            ]
        )
        return httpx.Response(
            200,
            json=dict(
                id=f"resp_{len(sent)}",
                object="response",
                created_at=1,
                status="completed",
                model=ASTRA,
                output=output,
                store=True,
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = OpenAIResponsesModel(
            ASTRA, provider=OpenAIProvider(api_key="mock", http_client=client)
        )
        agent = Agent(
            model,
            capabilities=plugin.get_capabilities(),
            model_settings={"openai_reasoning_effort": "high"},
        )

        @agent.tool_plain
        def ping() -> str:
            return "pong"

        await agent.run("ping")
        assert len(sent) == 2
        for body in sent:
            assert body["reasoning"]["experimental"]["persistent"] == {
                "deadline": "24h"
            }
            assert "effort" not in body["reasoning"]
            assert body["tools"].count({"type": "clock"}) == 1
        assert sent[1]["previous_response_id"] == "resp_1"
        await cmd.handler(["off"])
        assert "off" in await cmd.handler(["status"])
        await agent.run("again")
        assert sent[-1]["reasoning"]["effort"] == "high"
        assert {"type": "clock"} not in sent[-1]["tools"]


@pytest.mark.asyncio
async def test_persistent_skips_openai_codex() -> None:
    """Codex requires ``store=false`` and rejects the ``clock`` tool type."""
    from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
    from pydantic_ai.models.openai_codex import OpenAICodexModel
    from pydantic_ai.providers.openai_codex import (
        OpenAICodexCredentials,
        OpenAICodexProvider,
    )

    plugin = Persistent(None, NoSettings())
    provider = OpenAICodexProvider(
        credentials=OpenAICodexCredentials(
            access_token="tok", refresh_token="ref", account_id="acct"
        )
    )
    model = OpenAICodexModel(ASTRA, provider=provider)
    req = ModelRequestContext(
        model=model,
        messages=[],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(),
    )
    out = await plugin.requests.before_model_request(None, req)  # type: ignore[arg-type]
    assert out is req
