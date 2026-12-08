"""Groq's JSON mode answers 400 `json_validate_failed`, with the model's text in
`failed_generation`, when the model's JSON doesn't validate (seen in the 5c-3 eval,
2026-12-05). That is invalid output, not an outage: the client repairs it like any
other, instead of giving up and leaving the user with rules only."""

import json
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from app.core.llm.client import LLMClient
from app.core.llm.prompts import load_prompt
from app.core.llm.providers import OpenAICompatProvider
from app.core.llm.types import LLMResult, ProviderError


class Answer(BaseModel):
    title: str


class NoCache:
    async def get(self, key: str) -> LLMResult | None:
        return None

    async def put(self, *_: Any, **__: Any) -> None:
        return None


def provider(handler: Any) -> OpenAICompatProvider:
    return OpenAICompatProvider(
        name="groq",
        model="test-model",
        base_url="https://llm.invalid/openai/v1/",
        api_key="test-key",
        http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        timeout_seconds=5,
    )


async def test_a_json_validate_failure_is_repaired_not_given_up() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Failed to generate JSON.",
                        "type": "invalid_request_error",
                        "code": "json_validate_failed",
                        "failed_generation": '{"title": "Data Engineer",',
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"title": "Data Engineer"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            },
        )

    client = LLMClient([provider(handler)], NoCache(), max_retries=1, repair_attempts=1)
    parsed, _ = await client.complete_structured(
        load_prompt("schema_repair", 1), "text", Answer, data_class="personal", use_cache=False
    )
    assert parsed.title == "Data Engineer"
    assert len(calls) == 2
    # The repair request carries the model's own broken output back to it.
    assert any(m.get("content") == '{"title": "Data Engineer",' for m in calls[1]["messages"])


async def test_any_other_400_is_still_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"code": "bad_request", "message": "no"}})

    with pytest.raises(ProviderError):
        await provider(handler).complete(
            [{"role": "user", "content": "x"}], temperature=0, max_tokens=8, json_mode=True
        )


@pytest.mark.parametrize(
    ("failed", "message"),
    [
        ("", "Failed to generate JSON."),  # gpt-oss spent the limit reasoning: nothing written
        ('{"title": "Data', "max completion tokens reached before generating a valid document"),
    ],
)
async def test_a_cut_off_answer_is_retried_with_more_tokens(failed: str, message: str) -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            error = {
                "code": "json_validate_failed",
                "message": message,
                "failed_generation": failed,
            }
            return httpx.Response(400, json={"error": error})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"title": "Data Engineer"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 5},
            },
        )

    client = LLMClient([provider(handler)], NoCache(), max_retries=1, repair_attempts=1)
    parsed, _ = await client.complete_structured(
        load_prompt("schema_repair", 1),
        "text",
        Answer,
        data_class="personal",
        use_cache=False,
        max_tokens=512,
    )
    assert parsed.title == "Data Engineer"
    # Truncated, not invalid: the same request again with twice the room, no repair turn.
    assert calls[1]["max_tokens"] == 1024
    assert calls[1]["messages"] == calls[0]["messages"]
