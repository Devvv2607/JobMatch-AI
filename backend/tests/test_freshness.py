"""Keeping the pool fresh: catch-up on worker start, the ingest lock, freshness numbers,
and the posted-within-days dealbreaker."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.redis import redis
from app.ingest.freshness import freshness, reset_cache
from app.ingest.lock import LOCK_KEY, IngestLockedError, ingest_lock
from app.models import IngestRun
from app.retrieval.filters import allowed_ids, outcomes
from app.retrieval.rules import PostedWithinDays
from app.worker import (
    CATCHUP_JOB_ID,
    _already_done,
    enqueue_catchup_if_stale,
    last_scheduled_slot,
)
from tests.helpers import bearer, register
from tests.search_helpers import add_company, add_job

NOW = datetime(2026, 11, 24, 6, 0, tzinfo=UTC)
# NOW is 2026-11-24 11:30 IST; the default slot is 03:00 IST (2026-11-23 21:30 UTC).
SLOT = datetime(2026, 11, 23, 21, 30, tzinfo=UTC)
# The defaults, pinned: a local .env must not move the slot (CI has none).
CRON = get_settings().model_copy(
    update={
        "ingest_cron_hours": "3",
        "ingest_cron_minute": 0,
        "ingest_cron_timezone": "Asia/Kolkata",
        "ingest_catchup_after_hours": 24.0,
    }
)


@pytest.fixture
async def pool() -> AsyncIterator[ArqRedis]:
    arq = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
    yield arq
    await arq.aclose()


async def add_run(
    session: AsyncSession, finished: datetime | None, status: str, **counts: int
) -> uuid.UUID:
    run_id = uuid.uuid4()
    for source in ("greenhouse", "lever"):
        session.add(
            IngestRun(
                run_id=run_id,
                source=source,
                started_at=(finished or NOW) - timedelta(minutes=5),
                finished_at=finished,
                status=status,
                new=counts.get("new", 0),
                updated=counts.get("updated", 0),
                expired=counts.get("expired", 0),
            )
        )
    await session.commit()
    return run_id


async def queued(arq: ArqRedis) -> list[str]:
    return [job.job_id for job in await arq.queued_jobs() if job.job_id is not None]


async def test_a_stale_pool_enqueues_exactly_one_catch_up(
    session: AsyncSession, pool: ArqRedis
) -> None:
    await add_run(session, NOW - timedelta(hours=30), "succeeded")
    first = await enqueue_catchup_if_stale(pool, CRON, NOW)
    second = await enqueue_catchup_if_stale(pool, CRON, NOW)  # e.g. a restart
    assert "enqueued" in first and "already queued" in second
    assert await queued(pool) == [CATCHUP_JOB_ID]


async def test_no_successful_ingest_at_all_counts_as_stale(
    session: AsyncSession, pool: ArqRedis
) -> None:
    await add_run(session, NOW - timedelta(hours=1), "failed")
    assert "no successful ingest" in await enqueue_catchup_if_stale(pool, CRON, NOW)
    assert await queued(pool) == [CATCHUP_JOB_ID]


async def test_a_fresh_pool_enqueues_nothing(session: AsyncSession, pool: ArqRedis) -> None:
    await add_run(session, NOW - timedelta(hours=30), "succeeded")
    await add_run(session, NOW - timedelta(hours=2), "partial")  # partial still counts
    assert (await enqueue_catchup_if_stale(pool, CRON, NOW)).startswith("fresh")
    assert await queued(pool) == []


async def test_a_missed_slot_enqueues_a_catch_up_although_the_pool_is_under_24_h_old(
    session: AsyncSession, pool: ArqRedis
) -> None:
    """2026-12-03: the laptop was off at 03:00 IST; the last success (20:35 IST the day
    before) was only ~15 h old on restart, so the age rule alone skipped the night."""
    await add_run(session, NOW - timedelta(hours=15), "succeeded")
    outcome = await enqueue_catchup_if_stale(pool, CRON, NOW)
    assert outcome.startswith("stale (missed the 2026-11-23T21:30:00+00:00 slot")
    assert outcome.endswith("catch-up enqueued")
    assert await queued(pool) == [CATCHUP_JOB_ID]


async def test_a_success_after_the_slot_is_fresh(session: AsyncSession, pool: ArqRedis) -> None:
    await add_run(session, SLOT + timedelta(minutes=35), "succeeded")  # the 03:00 run itself
    assert (await enqueue_catchup_if_stale(pool, CRON, NOW)).startswith("fresh")
    assert await queued(pool) == []


async def test_over_24_h_is_still_stale_without_any_slot(
    session: AsyncSession, pool: ArqRedis
) -> None:
    settings = CRON.model_copy(update={"ingest_cron_hours": ""})  # no slot at all
    await add_run(session, NOW - timedelta(hours=30), "succeeded")
    outcome = await enqueue_catchup_if_stale(pool, settings, NOW)
    assert "older than 1 day" in outcome and outcome.endswith("catch-up enqueued")


@pytest.mark.parametrize(
    ("now", "hours", "slot"),
    [
        (NOW, "3", SLOT),  # 11:30 IST: today's 03:00
        (SLOT - timedelta(seconds=1), "3", SLOT - timedelta(days=1)),  # 02:59:59: yesterday's
        (SLOT, "3", SLOT),  # exactly 03:00
        (NOW, "3,15", SLOT),  # 11:30 IST: 03:00 is the latest of 03:00 and 15:00
        (NOW + timedelta(hours=4), "3,15", SLOT + timedelta(hours=12)),  # 15:30 IST: 15:00
        (NOW, "", None),
    ],
)
def test_last_scheduled_slot(now: datetime, hours: str, slot: datetime | None) -> None:
    settings = CRON.model_copy(update={"ingest_cron_hours": hours})
    assert last_scheduled_slot(now, settings) == slot


async def test_a_held_lock_defers_the_catch_up_past_its_ttl(
    session: AsyncSession, pool: ArqRedis
) -> None:
    """A live run, or a worker killed mid-run whose lock has not expired yet: the catch-up
    is deferred, not dropped (then it runs, or skips itself if that run succeeded)."""
    await add_run(session, NOW - timedelta(hours=30), "succeeded")
    async with ingest_lock(redis, 60, "cli run"):
        outcome = await enqueue_catchup_if_stale(pool, CRON, NOW)
    assert "holds the lock (cli run:" in outcome
    assert outcome.endswith(
        f"catch-up deferred {timedelta(seconds=CRON.ingest_lock_ttl_seconds + 60)}"
    )
    assert await queued(pool) == [CATCHUP_JOB_ID]


async def test_concurrent_triggers_are_blocked_by_the_lock() -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def first() -> None:
        async with ingest_lock(redis, 60, "worker ingest"):
            started.set()
            await release.wait()

    holder = asyncio.create_task(first())
    await started.wait()
    with pytest.raises(IngestLockedError, match="worker ingest"):
        async with ingest_lock(redis, 60, "cli run"):
            pytest.fail("a second run must not start")
    release.set()
    await holder
    assert await redis.get(LOCK_KEY) is None  # released
    async with ingest_lock(redis, 60, "cli run"):  # and free again
        pass


@pytest.mark.slow  # waits past a 3 s TTL
async def test_the_lock_is_refreshed_while_held_and_only_the_owner_releases_it() -> None:
    async with ingest_lock(redis, 3, "long run"):
        await asyncio.sleep(4)  # longer than the TTL: refreshed every second
        assert await redis.get(LOCK_KEY) is not None
        await redis.set(LOCK_KEY, "someone-else")  # e.g. after expiry and a new run
    assert await redis.get(LOCK_KEY) in (b"someone-else", "someone-else")


async def test_freshness_reports_the_last_success_and_the_last_runs_changes(
    session: AsyncSession,
) -> None:
    assert (await freshness(session)).last_success_at is None
    await add_run(session, NOW - timedelta(days=1), "succeeded", new=5)
    await add_run(session, NOW - timedelta(hours=1), "failed", new=1, updated=2, expired=3)
    f = await freshness(session)
    assert f.last_success_at == NOW - timedelta(days=1)
    assert (f.added, f.updated, f.expired) == (2, 4, 6)  # two sources in the last run
    assert f.last_run_statuses == ["failed"]


async def test_freshness_endpoint_and_metrics(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    reset_cache()
    await add_run(session, NOW, "succeeded", new=7, updated=1, expired=2)
    assert (await client.get("/api/v1/jobs/freshness")).status_code == 401
    auth = bearer(await register(client, "fresh@example.com"))
    body = (await client.get("/api/v1/jobs/freshness", headers=auth)).json()
    assert body["updated_at"].startswith("2026-11-24T06:00:00")
    assert body["last_run"]["added"] == 14 and body["last_run"]["expired"] == 4
    metrics = (await client.get("/metrics")).text
    line = next(x for x in metrics.splitlines() if x.startswith("ingest_last_success_timestamp"))
    assert float(line.split()[-1]) == NOW.timestamp()
    assert 'ingest_last_run_jobs{change="added"} 14.0' in metrics
    reset_cache()


async def test_posted_within_days_rule(session: AsyncSession) -> None:
    company = await add_company(session, "Fresh Co")
    now = datetime.now(UTC)
    recent = await add_job(session, company, "New", posted_at=now - timedelta(days=2))
    old = await add_job(session, company, "Old", posted_at=now - timedelta(days=30))
    undated = await add_job(session, company, "Undated", posted_at=None)
    await session.commit()

    rule = PostedWithinDays(days=7)
    assert set(await allowed_ids(session, [rule])) == {recent.id, undated.id}
    assert set(await allowed_ids(session, [PostedWithinDays(days=7, strict=True)])) == {recent.id}
    labels = await outcomes(session, [rule], [recent.id, old.id, undated.id])
    assert [labels[i][0].outcome for i in (recent.id, old.id, undated.id)] == [
        "pass",
        "violates",
        "unknown",
    ]
    assert rule.describe() == "Posted in the last 7 days"


async def test_a_slot_a_few_seconds_ahead_counts_as_passed_at_startup(
    session: AsyncSession, pool: ArqRedis
) -> None:
    """arq plans its first cron run from its first heartbeat: a worker started at
    02:59:59.5 would otherwise skip both the cron and the catch-up."""
    await add_run(session, SLOT - timedelta(hours=6), "succeeded")  # yesterday evening
    outcome = await enqueue_catchup_if_stale(pool, CRON, SLOT - timedelta(seconds=1))
    assert outcome.endswith("catch-up enqueued")


@pytest.mark.parametrize(
    ("job_id", "job_try", "last", "skipped"),
    [
        (CATCHUP_JOB_ID, 1, SLOT + timedelta(minutes=30), True),  # done since the slot
        (CATCHUP_JOB_ID, 1, SLOT - timedelta(hours=1), False),  # not done: run it
        ("cron:ingest_jobs:1", 2, SLOT + timedelta(minutes=30), True),  # retry after a kill
        ("cron:ingest_jobs:1", 1, SLOT + timedelta(minutes=30), False),  # first try: always
        ("ingest:manual", 1, SLOT + timedelta(minutes=30), False),  # manual: always
    ],
)
async def test_a_catch_up_or_retry_skips_itself_when_the_slot_was_already_served(
    session: AsyncSession, job_id: str, job_try: int, last: datetime, skipped: bool
) -> None:
    """A worker SIGKILLed mid-run: arq retries the job ~3 h later; meanwhile a restart may
    have run a catch-up. The second one must not run a second full ingest."""
    await add_run(session, last, "succeeded")
    ctx = {"job_id": job_id, "job_try": job_try}
    done = await _already_done(ctx, CRON, NOW)
    assert (done is not None) == skipped
    if skipped:
        assert done and done.startswith("a run already succeeded since the 2026-11-23T21:30")


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        # Fall back, America/New_York, 1 Nov 2026: 01:00-01:59 happens twice. Slot 01:30.
        # Second 01:15 (EST, 06:15 UTC): today's first 01:30 (EDT, 05:30 UTC) has passed.
        (datetime(2026, 11, 1, 6, 15, tzinfo=UTC), datetime(2026, 11, 1, 5, 30, tzinfo=UTC)),
        # First 01:15 (EDT, 05:15 UTC): today's slot is still ahead: yesterday's.
        (datetime(2026, 11, 1, 5, 15, tzinfo=UTC), datetime(2026, 10, 31, 5, 30, tzinfo=UTC)),
    ],
)
def test_the_slot_is_compared_as_an_instant_across_dst(now: datetime, expected: datetime) -> None:
    ny = CRON.model_copy(
        update={
            "ingest_cron_timezone": "America/New_York",
            "ingest_cron_hours": "1",
            "ingest_cron_minute": 30,
        }
    )
    assert last_scheduled_slot(now, ny) == expected


@pytest.mark.parametrize("hours", ["24", "3,25", "-1", "3,x"])
def test_bad_ingest_cron_hours_are_refused_at_load(hours: str) -> None:
    with pytest.raises(ValueError, match="INGEST_CRON_HOURS"):
        Settings(ingest_cron_hours=hours)
