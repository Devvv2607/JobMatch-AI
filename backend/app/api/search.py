import asyncio
import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import CurrentUser, DbSession, rate_limit_user
from app.core.config import get_settings
from app.core.errors import AppError, ErrorEnvelope, NotFoundError
from app.core.llm import build_llm_client
from app.core.llm.client import LLMClient
from app.core.ratelimit import enforce_rate_limit
from app.core.redis import redis
from app.models import Job
from app.profile.store import load_profile
from app.retrieval.filters import outcomes
from app.retrieval.rules import Rule, base_pool, unsupported_rules
from app.retrieval.schemas import (
    ExplanationRequest,
    ExplanationSentence,
    SearchRequest,
    SearchResponse,
)
from app.retrieval.scoring import explain
from app.retrieval.sentence import take_quota, write_sentence
from app.retrieval.service import (
    SearchEngine,
    build_engine,
    cached_search,
    candidate_country,
    flags_for,
    load_jobs,
    search,
)

router = APIRouter(prefix="/search", tags=["search"])

# Built on first use, not at import or startup: loading two ONNX models takes a few
# seconds and ~150 MB, and the auth endpoints and tests that never search should not pay
# for it. Closed in the app lifespan.
_engine: SearchEngine | None = None
_llm: tuple[LLMClient, httpx.AsyncClient] | None = None


_engine_lock = asyncio.Lock()


async def get_search_engine() -> SearchEngine:
    """Async on purpose. As a plain `def`, FastAPI ran it in its thread pool, and the
    first concurrent searches each saw `_engine is None` and built their own engine:
    measured 2026-11-23, one worker grew to 1.8 GB with 61 threads instead of ~400 MB."""
    global _engine
    if _engine is None:
        async with _engine_lock:
            if _engine is None:
                _engine = await asyncio.to_thread(build_engine, get_settings(), redis)
    return _engine


async def get_llm_client() -> LLMClient:
    # No await between the check and the assignment, so no race on the event loop.
    # The match sentence uses the fast Groq model (GROQ_FAST_MODEL); the rest of the
    # chain (Ollama for personal data) is unchanged.
    global _llm
    if _llm is None:
        settings = get_settings()
        fast = settings.model_copy(
            update={
                "groq_model": settings.groq_fast_model,
                "groq_reasoning_effort": settings.groq_fast_reasoning_effort,
            }
        )
        http = httpx.AsyncClient(timeout=settings.llm_timeout_seconds)
        _llm = (build_llm_client(fast, http), http)
    return _llm[0]


async def close_search_resources() -> None:
    global _engine, _llm
    if _engine is not None:
        _engine.close()
        _engine = None
    if _llm is not None:
        await _llm[1].aclose()
        _llm = None


async def rate_limit_search(user: CurrentUser) -> None:
    await enforce_rate_limit(
        "search", str(user.id), get_settings().rate_limit_search_per_minute, 60
    )


class NothingToSearchError(AppError):
    status_code = 422
    code = "no_profile"


async def with_stored_profile[R: (SearchRequest, ExplanationRequest)](
    session: DbSession, user_id: uuid.UUID, body: R
) -> R:
    """A request without a profile uses the user's stored one, and its dealbreakers
    unless the request gives `rules`. An explicit profile is used as sent (the eval
    harness sends one)."""
    if body.profile is not None:
        return body
    stored = await load_profile(session, user_id)
    if stored is None:
        return body
    update: dict[str, object] = {"profile": stored.profile}
    if "rules" not in body.model_fields_set:
        # A salary rule in a currency that has left the rate table is skipped until the
        # user re-enters it (the profile page says so).
        unsupported = unsupported_rules(stored.rules)
        update["rules"] = [r for r in stored.rules if all(r is not u for u in unsupported)]
    return body.model_copy(update=update)


Engine = Annotated[SearchEngine, Depends(get_search_engine)]
Llm = Annotated[LLMClient, Depends(get_llm_client)]


@router.post(
    "",
    dependencies=[Depends(rate_limit_search)],
    responses={
        401: {"model": ErrorEnvelope},
        422: {"model": ErrorEnvelope},
        429: {"model": ErrorEnvelope},
    },
)
async def search_jobs(
    body: SearchRequest, user: CurrentUser, session: DbSession, engine: Engine
) -> SearchResponse:
    """Jobs that fit the query and profile, after the dealbreakers, each with its scores
    and a computed explanation; plus the postings the dealbreakers ruled out, and why.
    Without `profile`, the stored profile is used (see `SearchRequest.profile`)."""
    uses_stored = body.profile is None
    body = await with_stored_profile(session, user.id, body)
    if not body.has_search_terms():
        raise NothingToSearchError(
            "Add a field or some skills to your profile, or give a search query."
        )
    settings = get_settings()
    if uses_stored and body.profile is not None:
        # The response repeats parts of the stored profile (the query built from the field
        # or skills, matched skills, years, dealbreaker text). The profile is encrypted at
        # rest, so no plain copy of it goes to Redis, which persists to disk.
        return await search(session, engine, body, settings)
    return await cached_search(session, engine, body, settings, redis, user.id)


@router.post(
    "/explanation",
    dependencies=[Depends(rate_limit_user)],
    responses={
        401: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
        429: {"model": ErrorEnvelope},
    },
)
async def explain_match(
    body: ExplanationRequest, user: CurrentUser, session: DbSession, llm: Llm
) -> ExplanationSentence:
    """One AI-written sentence for a match, generated from the computed explanation only.
    Counts against the daily AI quota. If the sentence names a skill that is not in the
    explanation it is withheld (`status: dropped`)."""
    body = await with_stored_profile(session, user.id, body)
    in_pool = await session.scalar(select(Job.id).where(Job.id == body.job_id, base_pool()))
    if in_pool is None:
        raise NotFoundError("Job not found")
    rules: list[Rule] = list(body.rules)
    jobs = await load_jobs(session, [body.job_id], candidate_country(rules))
    results = (await outcomes(session, rules, [body.job_id])).get(body.job_id, []) if rules else []
    explanation, _ = explain(body.profile, jobs[body.job_id].facts, None, flags_for(results))
    remaining = await take_quota(redis, user.id, get_settings().llm_daily_quota_per_user)
    sentence, status, detail = await write_sentence(llm, explanation)
    return ExplanationSentence(
        job_id=body.job_id,
        explanation=explanation,
        sentence=sentence,
        status=status,
        detail=detail,
        quota_remaining=remaining,
    )
