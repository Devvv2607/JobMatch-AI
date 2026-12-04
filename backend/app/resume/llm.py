"""LLM extraction, only for what rules can't do (docs/briefs/phase-5c.md §1.5, §2.2, §4).

- The input is the redacted text (redact.py): no name, contacts or hidden text.
- It goes in a delimited block in the user turn; the system prompt
  (app/prompts/resume_extract/v1.md) says it is data, never instructions.
- `data_class="personal"`, and the provider chain follows the user's consent, inside
  ADR 0001: "groq" is Groq then Ollama, "local" is Ollama only. Gemini is never in the
  chain, and the client's own guard refuses it for personal data anyway.
- No cache: a cached row would hold personal output.
- Output is validated into `ParsedResume` (enums accept only listed values), with the
  client's bounded repair. Every item is checked against the text afterwards (spans.py).
"""

from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.llm.client import LLMClient
from app.core.llm.prompts import load_prompt
from app.core.llm.providers import OpenAICompatProvider
from app.core.llm.types import LLMProvider, LLMResult
from app.resume.user_settings import ParseProvider
from app.retrieval.rules import Seniority
from app.retrieval.scoring import FieldId

PROMPT = ("resume_extract", 1)


class LLMItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=400)
    start: int | None = None
    end: int | None = None
    confidence: Literal["high", "low"] = "low"


class LLMJob(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: LLMItem | None = None
    employer: LLMItem | None = None


class LLMEducation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    institution: LLMItem | None = None


class LLMField(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: FieldId
    other_text: str | None = Field(default=None, max_length=60)


class LLMLevel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    value: Seniority
    quote: str | None = Field(default=None, max_length=200)


class ParsedResume(BaseModel):
    """What the model may return. Anything else in its output is ignored."""

    model_config = ConfigDict(extra="ignore")

    jobs: list[LLMJob] = Field(default_factory=list, max_length=15)
    extra_skills: list[LLMItem] = Field(default_factory=list, max_length=30)
    education: list[LLMEducation] = Field(default_factory=list, max_length=5)
    field: LLMField | None = None
    level: LLMLevel | None = None


class _NoCache:
    """Resume calls are never cached (personal output)."""

    async def get(self, key: str) -> None:
        return None

    async def put(self, *args: object, **kwargs: object) -> None:
        return None


def providers_for(
    consent: ParseProvider, settings: Settings, http: httpx.AsyncClient, timeout: float
) -> list[LLMProvider]:
    """The chain the user's consent allows, among the configured providers."""
    chain: list[LLMProvider] = []
    if consent == "groq" and settings.groq_api_key:
        chain.append(
            OpenAICompatProvider(
                name="groq",
                model=settings.groq_model,
                base_url=settings.groq_base_url,
                api_key=settings.groq_api_key,
                http=http,
                timeout_seconds=timeout,
                reasoning_effort=settings.groq_reasoning_effort,
            )
        )
    if settings.ollama_enabled:
        chain.append(
            OpenAICompatProvider(
                name="ollama",
                model=settings.ollama_model,
                base_url=settings.ollama_base_url,
                api_key="",
                http=http,
                timeout_seconds=timeout,
            )
        )
    return chain


def user_message(redacted: str, known_skills: list[str], level_needed: bool) -> str:
    return (
        f"Skills already found: {', '.join(known_skills) or 'none'}\n"
        f"Level needed: {'yes' if level_needed else 'no'}\n"
        f"<resume>\n{redacted}\n</resume>"
    )


async def extract(
    client: LLMClient, redacted: str, known_skills: list[str], level_needed: bool
) -> tuple[ParsedResume, LLMResult]:
    prompt = load_prompt(*PROMPT)
    return await client.complete_structured(
        prompt,
        user_message(redacted, known_skills, level_needed),
        ParsedResume,
        data_class="personal",
        max_tokens=2048,
        use_cache=False,
    )


def build_client(providers: list[LLMProvider], settings: Settings) -> LLMClient:
    return LLMClient(
        providers,
        _NoCache(),
        max_retries=min(settings.llm_max_retries, 1),
        repair_attempts=settings.llm_repair_attempts,
    )
