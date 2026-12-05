"""A user's resumes and parses in the database, and their files (docs/briefs/phase-5c.md
§3, §5).

- An upload makes a `pending` resume and a `queued` parse. A newer upload replaces the
  pending one (its parse is cancelled with it); the confirmed resume stays.
- Confirming makes the pending resume `confirmed`, deletes the previous confirmed one
  with its file and spans (latest only), and writes the confirmed items' spans.
- An unconfirmed parse expires after RESUME_PARSE_EXPIRY_DAYS with everything it made
  (`expire_parses`).

Blobs are bound to their table, user and row (app/core/crypto.py). Redis keys and arq
job ids of a parse carry the user id, so deletion finds them by it.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.crypto import DecryptionError, aad_for, keyring
from app.core.errors import ConflictError
from app.core.scoping import scoped
from app.models import Resume, ResumeParse, ResumeSpan
from app.models.resume import OPEN_PARSE_STATUSES
from app.profile.store import UnreadableDataError
from app.resume import storage
from app.resume.schemas import Item, ParseResult

logger = logging.getLogger(__name__)

ARQ_QUEUE = "arq:queue"
# How long a queued parse seen without a job is remembered (two 5-minute cron runs).
ORPHAN_MEMORY_SECONDS = 15 * 60


def job_id(user_id: uuid.UUID, parse_id: uuid.UUID) -> str:
    """The arq job id of a parse (it names the user, so deletion can find it)."""
    return f"resume:{user_id}:{parse_id}"


def redis_prefix(user_id: uuid.UUID, parse_id: uuid.UUID) -> str:
    """Prefix of every Redis key a parse writes (progress, locks)."""
    return f"resume:{user_id}:{parse_id}:"


def _meta_aad(row: Resume) -> bytes:
    return aad_for(Resume.__tablename__, row.user_id, row.id, "meta")


def _text_aad(row: Resume) -> bytes:
    return aad_for(Resume.__tablename__, row.user_id, row.id, "text")


def _result_aad(row: ResumeParse) -> bytes:
    return aad_for(ResumeParse.__tablename__, row.user_id, row.id)


def _span_aad(user_id: uuid.UUID, resume_id: uuid.UUID, span_id: uuid.UUID) -> bytes:
    return aad_for(ResumeSpan.__tablename__, user_id, resume_id, span_id)


@dataclass(frozen=True)
class ResumeMeta:
    filename: str
    size_bytes: int


def read_meta(row: Resume) -> ResumeMeta:
    data = keyring().decrypt_json(row.meta_encrypted, _meta_aad(row))
    return ResumeMeta(filename=data["filename"], size_bytes=data["size_bytes"])


def read_text(row: Resume) -> str | None:
    if row.text_encrypted is None:
        return None
    return keyring().decrypt(row.text_encrypted, _text_aad(row)).decode("utf-8")


def set_text(row: Resume, text: str) -> None:
    if row.text_encrypted is not None:
        raise ValueError("a resume's text never changes once extracted")
    row.text_encrypted = keyring().encrypt(text.encode("utf-8"), _text_aad(row))


def read_result(row: ResumeParse) -> ParseResult | None:
    if row.result_encrypted is None:
        return None
    try:
        return ParseResult.model_validate(
            keyring().decrypt_json(row.result_encrypted, _result_aad(row))
        )
    except (DecryptionError, ValidationError, ValueError) as exc:
        raise UnreadableDataError("This parse can't be read on this server. Upload again.") from exc


def set_result(row: ResumeParse, result: ParseResult) -> None:
    row.result_encrypted = keyring().encrypt_json(result.model_dump(mode="json"), _result_aad(row))


async def create_upload(
    session: AsyncSession,
    redis: Redis,
    user_id: uuid.UUID,
    *,
    kind: str,
    data: bytes,
    filename: str,
    provider: str,
    now: datetime | None = None,
) -> tuple[Resume, ResumeParse]:
    """Stores the file and makes a pending resume with a queued parse. A previous pending
    upload (and its parse) is removed first. Commits."""
    now = now or datetime.now(UTC)
    await discard_pending(session, redis, user_id)
    key = storage.write_file(user_id, data)
    try:
        resume = Resume(
            id=uuid.uuid4(), user_id=user_id, status="pending", file_kind=kind, file_key=key
        )
        resume.meta_encrypted = keyring().encrypt_json(
            {"filename": filename[:200], "size_bytes": len(data)}, _meta_aad(resume)
        )
        parse = ResumeParse(
            id=uuid.uuid4(),
            user_id=user_id,
            resume_id=resume.id,
            status="queued",
            provider=provider,
            expires_at=now + timedelta(days=get_settings().resume_parse_expiry_days),
        )
        session.add(resume)
        await session.flush()
        session.add(parse)
        await session.commit()
    except IntegrityError as exc:
        # Another upload of this user's committed first (one pending resume per user).
        await session.rollback()
        storage.delete_file(key)
        raise ConflictError("Another upload is already in progress. Try again.") from exc
    except Exception:
        await session.rollback()
        storage.delete_file(key)
        raise
    return resume, parse


async def pending(session: AsyncSession, user_id: uuid.UUID) -> Resume | None:
    return await session.scalar(scoped(Resume, user_id).where(Resume.status == "pending"))


async def confirmed(session: AsyncSession, user_id: uuid.UUID) -> Resume | None:
    return await session.scalar(scoped(Resume, user_id).where(Resume.status == "confirmed"))


async def latest_parse(session: AsyncSession, resume: Resume) -> ResumeParse | None:
    return await session.scalar(
        scoped(ResumeParse, resume.user_id)
        .where(ResumeParse.resume_id == resume.id)
        .order_by(ResumeParse.created_at.desc())
        .limit(1)
    )


async def _delete_resume(session: AsyncSession, redis: Redis, resume: Resume) -> None:
    """Deletes a resume row (its parses and spans cascade), its parses' Redis keys and
    queued jobs, then its file. The caller commits; the file goes after the flush."""
    parses = (
        await session.scalars(
            scoped(ResumeParse, resume.user_id).where(ResumeParse.resume_id == resume.id)
        )
    ).all()
    key = resume.file_key
    await session.execute(delete(Resume).where(Resume.id == resume.id))
    await session.flush()
    for parse in parses:
        await clear_parse_redis(redis, parse.user_id, parse.id)
    storage.delete_file(key)


async def discard_pending(session: AsyncSession, redis: Redis, user_id: uuid.UUID) -> bool:
    """Removes the pending upload, if any, with everything its parse made. Commits."""
    row = await pending(session, user_id)
    if row is None:
        return False
    await _delete_resume(session, redis, row)
    await session.commit()
    return True


async def clear_parse_redis(redis: Redis, user_id: uuid.UUID, parse_id: uuid.UUID) -> int:
    """The parse's Redis keys and its arq job (queued: removed from the queue; running:
    its job keys go, and the job stops at its next check when its row is gone)."""
    jid = job_id(user_id, parse_id)
    removed = 0
    try:
        removed += await redis.zrem(ARQ_QUEUE, jid)
        keys: list[Any] = [f"arq:job:{jid}", f"arq:in-progress:{jid}", f"arq:retry:{jid}"]
        async for key in redis.scan_iter(match=f"{redis_prefix(user_id, parse_id)}*", count=200):
            keys.append(key)
        removed += await redis.delete(*keys)
    except RedisError:
        logger.warning("parse redis keys not cleared", extra={"parse_id": str(parse_id)})
    return removed


async def delete_original(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """ "Delete my original file": the confirmed resume's file (its text and profile stay)."""
    row = await confirmed(session, user_id)
    if row is None or row.file_key is None:
        return False
    key, row.file_key = row.file_key, None
    await session.commit()
    storage.delete_file(key)
    return True


async def confirm(
    session: AsyncSession,
    redis: Redis,
    parse: ResumeParse,
    resume: Resume,
    kept: list[Item],
    *,
    delete_original_after: bool,
) -> None:
    """Makes the pending resume the confirmed one, replacing the previous (latest only),
    and stores the kept items' spans. The parse keeps its row as `confirmed`, without its
    result. The caller saves the profile in the same transaction, then this commits."""
    previous = await confirmed(session, resume.user_id)
    if previous is not None and previous.id != resume.id:
        await _delete_resume(session, redis, previous)
    resume.status = "confirmed"
    ring = keyring()
    for item in kept:
        if item.span is None:
            continue
        span_id = uuid.uuid4()
        session.add(
            ResumeSpan(
                id=span_id,
                user_id=resume.user_id,
                resume_id=resume.id,
                field=item.field,
                start=item.span.start,
                end=item.span.end,
                data_encrypted=ring.encrypt_json(
                    {"value": item.value, "quote": item.quote, "source": item.source},
                    _span_aad(resume.user_id, resume.id, span_id),
                ),
            )
        )
    parse.status = "confirmed"
    parse.result_encrypted = None
    parse.finished_at = datetime.now(UTC)
    key = resume.file_key if delete_original_after else None
    if key:
        resume.file_key = None
    await session.commit()
    await clear_parse_redis(redis, parse.user_id, parse.id)
    storage.delete_file(key)


async def read_spans(session: AsyncSession, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """The confirmed resume's spans, decrypted (Phase 6 reads these)."""
    resume = await confirmed(session, user_id)
    if resume is None:
        return []
    rows = (
        await session.scalars(
            scoped(ResumeSpan, user_id)
            .where(ResumeSpan.resume_id == resume.id)
            .order_by(ResumeSpan.start)
        )
    ).all()
    ring = keyring()
    return [
        {
            "field": row.field,
            "start": row.start,
            "end": row.end,
            **ring.decrypt_json(row.data_encrypted, _span_aad(user_id, resume.id, row.id)),
        }
        for row in rows
    ]


async def expire_parses(session: AsyncSession, redis: Redis, *, now: datetime | None = None) -> int:
    """Deletes every unconfirmed parse past `expires_at` with everything it made: the
    pending resume (its text, file and spans), its Redis keys and its queued job. A
    confirmed resume and its profile are never touched. Returns how many parses went."""
    now = now or datetime.now(UTC)
    rows = (
        await session.scalars(
            select(ResumeParse).where(
                ResumeParse.status.in_((*OPEN_PARSE_STATUSES, "failed")),
                ResumeParse.expires_at <= now,
            )
        )
    ).all()
    count = 0
    for parse in rows:
        resume = await session.get(Resume, parse.resume_id)
        if resume is not None and resume.status == "pending":
            await _delete_resume(session, redis, resume)
        else:
            await session.execute(delete(ResumeParse).where(ResumeParse.id == parse.id))
            await clear_parse_redis(redis, parse.user_id, parse.id)
        await session.commit()
        count += 1
    if count:
        logger.info("unconfirmed parses expired", extra={"count": count})
    return count


async def user_file_keys(session: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """Every stored file of the user's (for deletion)."""
    keys = await session.scalars(
        select(Resume.file_key).where(Resume.user_id == user_id, Resume.file_key.is_not(None))
    )
    return [k for k in keys if k]


async def fail_stale(
    session: AsyncSession,
    *,
    minutes: int,
    redis: Redis | None = None,
    now: datetime | None = None,
) -> int:
    """A parse still `extracting` `minutes` after it started was interrupted (a worker
    restart), and a `queued` parse with no job in Redis lost it (the queue was down or
    flushed, seen so on two runs): both fail with `worker_restart`, and the user can
    try again."""
    now = now or datetime.now(UTC)
    rows = list(
        (
            await session.scalars(
                select(ResumeParse).where(
                    ResumeParse.status == "extracting",
                    ResumeParse.started_at < now - timedelta(minutes=minutes),
                )
            )
        ).all()
    )
    if redis is not None:
        for row in (
            await session.scalars(select(ResumeParse).where(ResumeParse.status == "queued"))
        ).all():
            jid = job_id(row.user_id, row.id)
            if await redis.exists(f"arq:job:{jid}") or await redis.zscore(ARQ_QUEUE, jid):
                continue
            # Seen without a job twice, a cron run apart: a parse being queued right now
            # (row committed, job not yet sent) is never failed on the first sighting.
            if await redis.set(f"{jid}:orphan", b"1", ex=ORPHAN_MEMORY_SECONDS, nx=True):
                continue
            rows.append(row)
    for row in rows:
        row.status = "failed"
        row.reason = "worker_restart"
        row.step = None
        row.finished_at = now
    await session.commit()
    if rows:
        logger.warning("stale parses failed", extra={"count": len(rows)})
    return len(rows)
