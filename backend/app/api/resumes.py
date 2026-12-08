"""Resume upload, parse status, review and confirmation (docs/briefs/phase-5c.md §1, §3, §4).

The upload is the raw file as the request body (any Content-Type; the type is sniffed
from the bytes), read with a hard cap, with the user's file name in `X-Filename`
(percent-encoded). There is no multipart parser in the path.
"""

import logging
import uuid
from datetime import datetime
from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Header, Request, status
from pydantic import BaseModel, Field

from app.api.deps import CurrentUser, DbSession, client_ip, rate_limit_user
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, ErrorEnvelope, NotFoundError
from app.core.queue import queue
from app.core.ratelimit import enforce_rate_limit
from app.core.redis import redis
from app.core.scoping import get_owned
from app.models import Resume, ResumeParse
from app.profile import store as profile_store
from app.profile.schemas import StoredProfile
from app.resume import files, jobs
from app.resume import store as resume_store
from app.resume.errors import ResumeRejected, message
from app.resume.local import local_available, require_local
from app.resume.review import ReviewError, apply_confirmation
from app.resume.schemas import (
    ConfirmRequest,
    ContinueChoice,
    ParseStatusOut,
    UploadAccepted,
)
from app.resume.user_settings import load_settings, save_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/resumes", tags=["resumes"], dependencies=[Depends(rate_limit_user)])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorEnvelope},
    404: {"model": ErrorEnvelope},
    429: {"model": ErrorEnvelope, "description": "Retry-After says when to try again"},
    503: {"model": ErrorEnvelope, "description": "Storing resumes is switched off (no key)"},
}


class ConsentRequiredError(ConflictError):
    code = "consent_required"


class NotReadyError(ConflictError):
    code = "parse_not_ready"


async def _upload_limits(request: Request, user_id: uuid.UUID) -> None:
    s = get_settings()
    ip = client_ip(request)
    await enforce_rate_limit("resume_ip", ip, s.rate_limit_resume_uploads_ip_per_minute, 60)
    await enforce_rate_limit("resume_ip_day", ip, s.rate_limit_resume_uploads_ip_per_day, 86400)
    await enforce_rate_limit("resume", str(user_id), s.rate_limit_resume_uploads_per_minute, 60)
    await enforce_rate_limit("resume_day", str(user_id), s.rate_limit_resume_uploads_per_day, 86400)


async def _read_body(request: Request) -> bytes:
    cap = get_settings().resume_max_bytes
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > cap:
        raise ResumeRejected("too_big")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            raise ResumeRejected("too_big")
        chunks.append(chunk)
    return b"".join(chunks)


async def _queue() -> object | None:
    """The arq pool, or None if Redis can't be reached (jobs.enqueue then fails the
    parse so the user can try again)."""
    try:
        return await queue()
    except Exception:
        logger.exception("resume queue unavailable")
        return None


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **_ERRORS,
        409: {
            "model": ErrorEnvelope,
            "description": "`consent_required`: choose a parse option; `local_unavailable`:"
            " the saved choice is this server only and no local model runs; `conflict`:"
            " another upload is being saved",
        },
        422: {"model": ErrorEnvelope, "description": "`resume_rejected`, details[0].reason"},
    },
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    },
)
async def upload_resume(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    x_filename: Annotated[
        str | None, Header(description="The file's name, percent-encoded")
    ] = None,
) -> UploadAccepted:
    """Upload a resume (PDF or DOCX, up to 5 MB) to be parsed in the background. Needs a
    parse choice saved first (PUT /me/settings). A newer upload replaces one still
    waiting for review; the confirmed resume stays until the new one is confirmed."""
    await _upload_limits(request, user.id)
    settings = await load_settings(session, user.id)
    if settings.parse_provider is None:
        raise ConsentRequiredError("Choose how your resume is read before uploading it.")
    if settings.parse_provider == "local":
        # A choice saved while a local model ran; refused now rather than parsed with
        # rules only (owner, 2026-12-05). The form asks for another choice.
        await require_local()
    data = await _read_body(request)
    kind = files.sniff(data)
    filename = unquote(x_filename or "")[:200] or f"resume.{kind}"
    resume, parse = await resume_store.create_upload(
        session,
        redis,
        user.id,
        kind=kind,
        data=data,
        filename=filename,
        provider=settings.parse_provider,
    )
    await jobs.enqueue(session, await _queue(), user.id, parse)
    return UploadAccepted(resume_id=resume.id, parse_id=parse.id, status=parse.status)


async def _latest(
    session: DbSession, user_id: uuid.UUID, resume_id: uuid.UUID
) -> tuple[Resume, ResumeParse]:
    resume = await get_owned(session, Resume, resume_id, user_id)
    parse = await resume_store.latest_parse(session, resume)
    if parse is None:
        raise NotFoundError("Not found")
    return resume, parse


def _status(resume: Resume, parse: ResumeParse) -> ParseStatusOut:
    out = ParseStatusOut(
        resume_id=resume.id,
        parse_id=parse.id,
        status=parse.status,
        step=parse.step,
        reason=parse.reason,
        message=message(parse.reason) if parse.reason else None,
        provider=parse.provider,
        llm_provider=parse.llm_provider,
        expires_at=parse.expires_at,
    )
    if parse.status == "reviewing":
        result = resume_store.read_result(parse)
        if result is not None:
            out.result = result
            out.text = resume_store.read_text(resume)
            out.high_confidence = sum(1 for i in result.items if i.confidence == "high")
            out.low_confidence = len(result.items) - out.high_confidence
    return out


@router.get("/{resume_id}/parse", responses=_ERRORS)
async def get_parse(resume_id: uuid.UUID, user: CurrentUser, session: DbSession) -> ParseStatusOut:
    """The parse's state. When `reviewing`, also the suggestions and the resume text
    their spans point into."""
    resume, parse = await _latest(session, user.id, resume_id)
    return _status(resume, parse)


@router.post("/{resume_id}/continue", responses={**_ERRORS, 409: {"model": ErrorEnvelope}})
async def continue_parse(
    resume_id: uuid.UUID, body: ContinueChoice, user: CurrentUser, session: DbSession
) -> ParseStatusOut:
    """After `needs_choice` (name not found): `continue` sends the text to the chosen
    provider anyway (contacts and hidden text still hidden), `local` parses this resume
    on this server only, `rules_only` skips the LLM."""
    resume, parse = await _latest(session, user.id, resume_id)
    if parse.status != "needs_choice":
        raise NotReadyError("This parse isn't waiting for a choice.")
    if body.choice == "local":
        await require_local()
    parse.status, parse.reason = "queued", None
    await session.commit()
    await jobs.enqueue(session, await _queue(), user.id, parse, body.choice)
    return _status(resume, parse)


class RetryRequest(BaseModel):
    switch_to_groq: bool = Field(
        default=False,
        description="Also change the saved choice to Groq (only when the user clicked it)",
    )


@router.post("/{resume_id}/retry", responses={**_ERRORS, 409: {"model": ErrorEnvelope}})
async def retry_parse(
    resume_id: uuid.UUID, body: RetryRequest, user: CurrentUser, session: DbSession
) -> ParseStatusOut:
    """Try a failed parse again (after a timeout or an interruption). `switch_to_groq`
    changes the user's saved consent to Groq, and this parse with it."""
    resume, parse = await _latest(session, user.id, resume_id)
    if parse.status != "failed" or parse.reason not in ("timeout", "worker_restart", "internal"):
        raise NotReadyError("This parse can't be tried again. Upload the file again.")
    if resume.file_key is None:
        raise NotReadyError("The file is gone. Upload it again.")
    if body.switch_to_groq:
        settings = await load_settings(session, user.id)
        await save_settings(
            session, user.id, settings.model_copy(update={"parse_provider": "groq"})
        )
        parse.provider = "groq"
    elif parse.provider == "local":
        await require_local()
    parse.status, parse.reason, parse.step = "queued", None, None
    await session.commit()
    await jobs.enqueue(session, await _queue(), user.id, parse)
    return _status(resume, parse)


@router.post(
    "/{resume_id}/confirm",
    responses={**_ERRORS, 409: {"model": ErrorEnvelope}, 422: {"model": ErrorEnvelope}},
)
async def confirm_parse(
    resume_id: uuid.UUID, body: ConfirmRequest, user: CurrentUser, session: DbSession
) -> StoredProfile:
    """Save the reviewed fields to the profile. Every low-confidence suggestion must be
    kept, edited or removed explicitly. Field, skills and years replace the profile's;
    the level is added to the chosen seniority levels; other preferences and
    dealbreakers stay. The resume becomes the confirmed one
    (the previous one, its file and spans, are deleted)."""
    resume, parse = await _latest(session, user.id, resume_id)
    if parse.status != "reviewing":
        raise NotReadyError("This parse isn't ready for review.")
    result = resume_store.read_result(parse)
    if result is None:
        raise NotReadyError("This parse isn't ready for review.")
    current = await profile_store.load_profile(session, user.id)
    try:
        kept, profile = apply_confirmation(result, body, current)
    except ReviewError as exc:
        raise AppError(str(exc)) from exc
    stored = await profile_store.save_profile(session, user.id, profile)
    settings = await load_settings(session, user.id)
    await resume_store.confirm(
        session,
        redis,
        parse,
        resume,
        kept,
        delete_original_after=settings.delete_original_after_parse,
    )
    return stored


class ParseOptions(BaseModel):
    """What this setup offers. `local_available`: a local model answers, so "Read it
    on this server only" can be chosen; otherwise the UI shows "Not available on this
    setup yet"."""

    local_available: bool


class ResumeSummary(BaseModel):
    """The confirmed resume and any upload still being parsed or reviewed."""

    confirmed_id: uuid.UUID | None = None
    confirmed_filename: str | None = None
    confirmed_at: datetime | None = None
    has_original: bool = False
    pending_id: uuid.UUID | None = None
    pending_status: str | None = None


@router.get("/options", responses=_ERRORS)
async def get_options(user: CurrentUser) -> ParseOptions:
    """What this setup offers: whether "this server only" can be chosen right now."""
    return ParseOptions(local_available=await local_available(get_settings()))


@router.get("", responses=_ERRORS)
async def get_resumes(user: CurrentUser, session: DbSession) -> ResumeSummary:
    out = ResumeSummary()
    done = await resume_store.confirmed(session, user.id)
    if done is not None:
        out.confirmed_id = done.id
        out.confirmed_filename = resume_store.read_meta(done).filename
        out.confirmed_at = done.updated_at
        out.has_original = done.file_key is not None
    waiting = await resume_store.pending(session, user.id)
    if waiting is not None:
        parse = await resume_store.latest_parse(session, waiting)
        out.pending_id = waiting.id
        out.pending_status = parse.status if parse else None
    return out


@router.delete("/original", status_code=status.HTTP_204_NO_CONTENT, responses=_ERRORS)
async def delete_original(user: CurrentUser, session: DbSession) -> None:
    """Delete the confirmed resume's original file. Its text, spans and the profile stay."""
    await resume_store.delete_original(session, user.id)


@router.delete("/pending", status_code=status.HTTP_204_NO_CONTENT, responses=_ERRORS)
async def discard_pending(user: CurrentUser, session: DbSession) -> None:
    """Throw away an upload that isn't confirmed (its parse, text and file)."""
    await resume_store.discard_pending(session, redis, user.id)
