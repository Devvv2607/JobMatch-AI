"""Unconfirmed parses expire after 7 days with everything they made (brief §5.4).

Parse-owned storage is found the way the deletion test finds user-owned tables: every
table with a `resume_id` column (and the resume row itself), the files on the volume,
and Redis keys and queued jobs named by the parse. A new parse artefact stored anywhere
else fails `test_every_parse_artefact_is_covered` until expiry covers it.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import redis
from app.models import Resume, ResumeParse
from app.resume import storage
from app.resume import store as resume_store
from app.resume.schemas import Item, Span
from app.resume.store import ARQ_QUEUE
from tests.helpers import register

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)

_RESUME_TABLES_SQL = text(
    """
    SELECT c.table_name FROM information_schema.columns c
    JOIN information_schema.tables t
      ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema = current_schema() AND c.column_name = 'resume_id'
      AND t.table_type = 'BASE TABLE'
    ORDER BY c.table_name
    """
)


async def _user(client: httpx.AsyncClient, email: str = "a@example.com") -> uuid.UUID:
    return uuid.UUID((await register(client, email))["user"]["id"])


async def _pending(
    session: AsyncSession, user_id: uuid.UUID, created: datetime
) -> tuple[Resume, ResumeParse]:
    resume, parse = await resume_store.create_upload(
        session,
        redis,
        user_id,
        kind="pdf",
        data=b"%PDF-1.7 fictional",
        filename="r.pdf",
        provider="groq",
        now=created,
    )
    await redis.zadd(ARQ_QUEUE, {resume_store.job_id(user_id, parse.id): 1})
    await redis.set(f"{resume_store.redis_prefix(user_id, parse.id)}progress", "text")
    return resume, parse


async def _left(
    session: AsyncSession, resume_id: uuid.UUID, user_id: uuid.UUID, parse_id: uuid.UUID
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for table in (await session.scalars(_RESUME_TABLES_SQL)).all():
        out[table] = await session.scalar(
            text(f'SELECT count(*) FROM "{table}" WHERE resume_id = :r'),  # noqa: S608
            {"r": resume_id},
        )
    out["resumes"] = await session.scalar(
        text("SELECT count(*) FROM resumes WHERE id = :r"), {"r": resume_id}
    )
    out["redis"] = [k async for k in redis.scan_iter(match=f"*{parse_id}*")]
    out["queued"] = [
        m
        for m in await redis.zrange(ARQ_QUEUE, 0, -1)
        if str(parse_id) in (m.decode() if isinstance(m, bytes) else m)
    ]
    return out


@pytest.mark.parametrize(
    ("age", "expired"), [(timedelta(days=6, hours=23), False), (timedelta(days=7), True)]
)
async def test_an_unconfirmed_parse_expires_at_7_days_with_everything_it_made(
    client: httpx.AsyncClient, session: AsyncSession, age: timedelta, expired: bool
) -> None:
    user_id = await _user(client)
    resume, parse = await _pending(session, user_id, NOW - age)
    key = resume.file_key
    assert key and (storage.storage_dir() / f"{key}.bin").exists()

    count = await resume_store.expire_parses(session, redis, now=NOW)

    left = await _left(session, resume.id, user_id, parse.id)
    if expired:
        assert count == 1
        assert {k: v for k, v in left.items() if v} == {}, left
        assert not (storage.storage_dir() / f"{key}.bin").exists()
    else:
        assert count == 0
        assert left["resumes"] == 1 and left["resume_parses"] == 1
        assert left["redis"] and left["queued"]
        assert (storage.storage_dir() / f"{key}.bin").exists()


async def test_expiry_keeps_exactly_the_confirmed_resume(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user_id = await _user(client)
    # A confirmed resume from long ago, with a span...
    old, old_parse = await _pending(session, user_id, NOW - timedelta(days=60))
    resume_store.set_text(old, "Python")
    item = Item(
        id="s1",
        field="skill",
        value="Python",
        quote="Python",
        span=Span(start=0, end=6),
        source="rule",
        confidence="high",
    )
    await resume_store.confirm(session, redis, old_parse, old, [item], delete_original_after=False)
    # ...and a newer upload never confirmed.
    new, new_parse = await _pending(session, user_id, NOW - timedelta(days=8))
    new_id, new_parse_id, old_id, old_parse_id = new.id, new_parse.id, old.id, old_parse.id
    old_key = old.file_key

    assert await resume_store.expire_parses(session, redis, now=NOW) == 1

    session.expire_all()
    rows = (await session.scalars(select(Resume).where(Resume.user_id == user_id))).all()
    assert [(r.id, r.status) for r in rows] == [(old_id, "confirmed")]
    assert old_key and (storage.storage_dir() / f"{old_key}.bin").exists()
    assert [p.stem for p in storage.storage_dir().iterdir()] == [old_key]
    assert await resume_store.read_spans(session, user_id) == [
        {
            "field": "skill",
            "start": 0,
            "end": 6,
            "value": "Python",
            "quote": "Python",
            "source": "rule",
        }
    ]
    # The confirmed parse's row is kept (as confirmed, without its result).
    parses = (
        await session.scalars(select(ResumeParse).where(ResumeParse.user_id == user_id))
    ).all()
    assert [(p.id, p.status, p.result_encrypted) for p in parses] == [
        (old_parse_id, "confirmed", None)
    ]
    assert (await _left(session, new_id, user_id, new_parse_id))["queued"] == []


async def test_failed_parses_expire_too_and_other_users_are_untouched(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    a = await _user(client, "a@example.com")
    b = await _user(client, "b@example.com")
    _, parse_a = await _pending(session, a, NOW - timedelta(days=7))
    parse_a.status = "failed"
    parse_a.reason = "timeout"
    await session.commit()
    resume_b, parse_b = await _pending(session, b, NOW - timedelta(days=1))

    assert await resume_store.expire_parses(session, redis, now=NOW) == 1
    left_b = await _left(session, resume_b.id, b, parse_b.id)
    assert left_b["resumes"] == 1 and left_b["queued"] and left_b["redis"]
    assert await resume_store.expire_parses(session, redis, now=NOW) == 0  # idempotent


async def test_every_parse_artefact_is_covered(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """Every table holding parse data is reached through `resume_id` (or is `resumes`):
    a new one without that column would hold data expiry cannot find."""
    tables = set((await session.scalars(_RESUME_TABLES_SQL)).all())
    assert tables == {"resume_parses", "resume_spans"}, (
        "a new table with a resume_id: make sure app/resume/store.py expire_parses and "
        "_delete_resume remove its rows (the FK cascade does if it references resumes)"
    )
    cascades = await session.scalars(
        text(
            """
            SELECT tc.table_name FROM information_schema.referential_constraints rc
            JOIN information_schema.table_constraints tc ON tc.constraint_name = rc.constraint_name
            JOIN information_schema.constraint_column_usage cu
              ON cu.constraint_name = rc.unique_constraint_name
            WHERE cu.table_name = 'resumes' AND rc.delete_rule = 'CASCADE'
            """
        )
    )
    assert set(cascades.all()) == tables


def test_expiry_and_the_stale_check_run_in_the_worker() -> None:
    from app.core.config import Settings
    from app.worker import cron_jobs

    names = {job.name for job in cron_jobs(Settings(ingest_cron_enabled=False))}
    assert {"cron:expire_resume_parses", "cron:fail_stale_parses"} <= names
    assert Settings.model_fields["resume_parse_expiry_days"].default == 7
