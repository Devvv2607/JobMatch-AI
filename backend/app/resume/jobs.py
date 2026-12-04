"""The parse job in the arq worker (docs/briefs/phase-5c.md §1.1).

States: queued -> extracting (step text, then details) -> reviewing | needs_choice |
failed (reason code). Limits:
- the whole job (text extraction and the LLM call) has RESUME_PARSE_TIMEOUT_GROQ_SECONDS
  (60) under "groq" consent and RESUME_PARSE_TIMEOUT_LOCAL_SECONDS (180) under "local";
  a timeout fails the parse with `timeout`;
- the job never switches provider by itself: under "local", Groq is never built into
  the chain, so a timeout or an Ollama outage cannot reach it;
- a parse whose row is deleted while it runs (a newer upload, Delete my data, expiry)
  stops without writing anything back.

Logs carry ids, states, providers and timings only; never text.
"""

import asyncio
import logging
import time
import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tracing
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.core.llm.client import LLMClient
from app.core.memory import peak_rss_mib
from app.core.scoping import scoped
from app.models import Resume, ResumeParse
from app.resume import llm as resume_llm
from app.resume import pipeline, storage
from app.resume import store as resume_store
from app.resume.errors import ResumeRejected
from app.resume.files import FileKind

logger = logging.getLogger(__name__)

JOB_NAME = "parse_resume"


def timeout_for(consent: str, settings: Settings) -> int:
    if consent == "local":
        return settings.resume_parse_timeout_local_seconds
    return settings.resume_parse_timeout_groq_seconds


def llm_for(
    consent: str, settings: Settings, http: httpx.AsyncClient, timeout: float
) -> tuple[LLMClient | None, str]:
    """The client the consent allows, or None with the reason for the review screen."""
    if consent not in ("groq", "local"):
        return None, "llm_skipped_by_choice"
    chain = resume_llm.providers_for(consent, settings, http, timeout)  # type: ignore[arg-type]
    if not chain:
        return None, "llm_unavailable"
    return resume_llm.build_client(chain, settings), ""


async def enqueue(
    pool: Any, user_id: uuid.UUID, parse_id: uuid.UUID, choice: str | None = None
) -> None:
    await pool.enqueue_job(
        JOB_NAME,
        str(user_id),
        str(parse_id),
        choice,
        # One id per parse: keep_result=0 leaves no key after a run, so a retry or a
        # continue can reuse it, and arq refuses a second copy while one is queued.
        _job_id=resume_store.job_id(user_id, parse_id),
    )


async def _load(
    session: AsyncSession, user_id: uuid.UUID, parse_id: uuid.UUID
) -> tuple[ResumeParse, Resume] | None:
    parse = await session.scalar(scoped(ResumeParse, user_id).where(ResumeParse.id == parse_id))
    if parse is None:
        return None
    resume = await session.scalar(scoped(Resume, user_id).where(Resume.id == parse.resume_id))
    if resume is None:
        return None
    return parse, resume


async def parse_resume(
    ctx: dict[Any, Any],
    user_id: str,
    parse_id: str,
    choice: str | None = None,
    *,
    llm_factory: Any = None,
    today: date | None = None,
) -> str:
    """`choice` is the user's answer after `needs_choice`: "continue" (send the text,
    redacted, though no name was found), "local" (this parse on this server only) or
    "rules_only". Returns the final state (for logs and tests)."""
    uid, pid = uuid.UUID(user_id), uuid.UUID(parse_id)
    settings = get_settings()
    async with SessionLocal() as session:
        loaded = await _load(session, uid, pid)
        if loaded is None:
            return "gone"
        parse, resume = loaded
        if parse.status not in ("queued", "needs_choice", "failed"):
            return parse.status
        consent = "local" if choice == "local" else parse.provider
        if choice == "local":
            parse.provider = "local"
        if resume.file_key is None:
            parse.status, parse.reason = "failed", "internal"
            await session.commit()
            return "failed"
        parse.status, parse.step, parse.reason = "extracting", "text", None
        parse.started_at, parse.finished_at = datetime.now(UTC), None
        await session.commit()
        data = storage.read_file(uid, resume.file_key)
        kind: FileKind = resume.file_kind  # type: ignore[assignment]

    limit = timeout_for(consent, settings)
    started = time.monotonic()

    async def on_step(step: str) -> None:
        async with SessionLocal() as s:
            row = await s.scalar(scoped(ResumeParse, uid).where(ResumeParse.id == pid))
            if row is None:
                raise _Gone
            row.step = step
            await s.commit()

    async with httpx.AsyncClient() as http:
        if llm_factory is not None:
            client, note = llm_factory(consent, settings, http, limit)
        elif choice == "rules_only":
            client, note = None, "llm_skipped_by_choice"
        else:
            client, note = llm_for(consent, settings, http, limit)
        try:
            outcome = await asyncio.wait_for(
                pipeline.run(
                    kind,
                    data,
                    today=today or datetime.now(UTC).date(),
                    llm=client,
                    llm_unavailable_note=note or "llm_unavailable",
                    name_choice=choice,
                    on_step=on_step,
                ),
                timeout=limit,
            )
        except _Gone:
            return "gone"
        except TimeoutError:
            return await _finish(uid, pid, "failed", reason="timeout", started=started)
        except ResumeRejected as exc:
            return await _finish(uid, pid, "failed", reason=exc.reason, started=started)
        except Exception:
            logger.exception("resume parse failed", extra={"parse_id": parse_id})
            return await _finish(uid, pid, "failed", reason="internal", started=started)

    if outcome.sent is not None:
        await tracing.record(
            name="resume_extract",
            data_class="personal",
            user_id=uid,
            input=outcome.sent,
            output=outcome.received or "",
            metadata={"provider": outcome.llm_provider, "model": outcome.llm_model},
        )
    status = "needs_choice" if outcome.needs_choice else "reviewing"
    return await _finish(
        uid, pid, status, reason=outcome.needs_choice, started=started, outcome=outcome
    )


class _Gone(Exception):
    """The parse's row was deleted while it ran."""


async def _finish(
    uid: uuid.UUID,
    pid: uuid.UUID,
    status: str,
    *,
    reason: str | None,
    started: float,
    outcome: pipeline.Outcome | None = None,
) -> str:
    async with SessionLocal() as session:
        loaded = await _load(session, uid, pid)
        if loaded is None:
            return "gone"
        parse, resume = loaded
        parse.status, parse.reason, parse.step = status, reason, None  # type: ignore[assignment]
        parse.finished_at = datetime.now(UTC)
        if outcome is not None:
            if resume.text_encrypted is None:
                resume_store.set_text(resume, outcome.extracted.text)
            resume_store.set_result(parse, outcome.result)
            parse.llm_provider, parse.llm_model = outcome.llm_provider, outcome.llm_model
        await session.commit()
        if status == "failed" and reason not in ("timeout", "worker_restart", "internal"):
            # A file that can't be read won't become readable: drop it now (the rows stay
            # until expiry, so the screen can say why).
            key, resume.file_key = resume.file_key, None
            await session.commit()
            storage.delete_file(key)
    logger.info(
        "resume parse finished",
        extra={
            "parse_id": str(pid),
            "status": status,
            "reason": reason,
            "seconds": round(time.monotonic() - started, 2),
            "llm_provider": outcome.llm_provider if outcome else None,
            # The worker process's peak so far (owner decision: log it for parse jobs).
            "peak_rss_mib": peak_rss_mib(),
        },
    )
    return status
