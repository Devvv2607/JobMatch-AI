"""The local-model probe behind "Not available on this setup yet" (app/resume/local.py)."""

import httpx

from app.core.config import Settings
from app.resume import local


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def http(status: int, body: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    )


async def test_off_when_ollama_is_disabled() -> None:
    local.reset()
    assert await local.local_available(settings(ollama_enabled=False)) is False


async def test_on_only_when_ollama_lists_the_model() -> None:
    on = settings(ollama_enabled=True, ollama_model="qwen2.5:3b")
    local.reset()
    async with http(200, {"data": [{"id": "qwen2.5:3b"}]}) as client:
        assert await local.local_available(on, client) is True
    local.reset()
    async with http(200, {"data": [{"id": "llama3.2:latest"}]}) as client:
        assert await local.local_available(on, client) is False
    local.reset()
    async with http(200, {"data": [{"id": "llama3.2:latest"}]}) as client:
        assert await local.local_available(
            settings(ollama_enabled=True, ollama_model="llama3.2"), client
        )


async def test_off_when_ollama_does_not_answer() -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    local.reset()
    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as client:
        assert await local.local_available(settings(ollama_enabled=True), client) is False
