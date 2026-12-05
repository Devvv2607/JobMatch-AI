"""arq worker. Run with: arq app.worker.WorkerSettings

Keeps the pool fresh without anyone running a command:
- a daily ingest at INGEST_CRON_HOURS:INGEST_CRON_MINUTE in INGEST_CRON_TIMEZONE
  (default 03:00 Asia/Kolkata), which also embeds what changed and rebuilds BM25;
- on start, one catch-up ingest is enqueued (under a fixed job id, so restarts cannot
  stack several) if there is no successful ingest, if the last one is older than
  INGEST_CATCHUP_AFTER_HOURS, or if it finished before the most recent scheduled slot
  (the laptop was asleep or off at 03:00: arq does not run a missed cron job);
- every ingest holds the Redis ingest lock (app/ingest/lock.py), so the cron, a
  catch-up and a manual `make ingest` never overlap.

The worker loads the embedding model (lazily, on the first ingest) and never the
cross-encoder; only the API reranks.
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from arq import ArqRedis, cron, func
from arq.connections import RedisSettings
from arq.cron import CronJob

from app.auth.service import purge_expired_refresh_tokens
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal, engine
from app.core.logging import configure_logging
from app.core.redis import redis
from app.ingest.freshness import freshness
from app.ingest.lock import IngestLockedError, ingest_lock, lock_holder
from app.resume import ARQ_TIMEOUT_SECONDS as RESUME_ARQ_TIMEOUT

logger = logging.getLogger(__name__)

CATCHUP_JOB_ID = "ingest:catchup"
# The startup check treats a slot this close ahead as already passed: arq schedules its
# first cron run from its first heartbeat (+1 s), so a worker started just before 03:00
# would otherwise get neither the cron nor a catch-up. If both fire, the lock and the
# re-check in ingest_jobs keep it to one run.
STARTUP_SLOT_MARGIN = timedelta(seconds=60)


async def purge_refresh_tokens(ctx: dict[Any, Any]) -> int:
    """Deletes refresh tokens past their expiry. Idempotent."""
    async with SessionLocal() as session:
        deleted = await purge_expired_refresh_tokens(session)
        await session.commit()
    logger.info("purged expired refresh tokens", extra={"deleted": deleted})
    return deleted


async def purge_llm_cache(ctx: dict[Any, Any]) -> int:
    """Deletes llm_cache rows older than LLM_CACHE_MAX_AGE_DAYS (30). Idempotent."""
    from app.core.llm.cache import PostgresLLMCache

    deleted = await PostgresLLMCache(
        SessionLocal, get_settings().llm_cache_max_age_days
    ).purge_expired()
    logger.info("purged expired llm cache rows", extra={"deleted": deleted})
    return deleted


async def parse_resume(
    ctx: dict[Any, Any], user_id: str, parse_id: str, choice: str | None = None
) -> str:
    """Parses one uploaded resume (app/resume/jobs.py). Imported here, not at startup,
    so the worker boots without the parsing code."""
    from app.resume.jobs import parse_resume as run

    return await run(ctx, user_id, parse_id, choice)


async def expire_resume_parses(ctx: dict[Any, Any]) -> int:
    """Deletes unconfirmed parses older than RESUME_PARSE_EXPIRY_DAYS (7) with everything
    they made (app/resume/store.py). Idempotent."""
    from app.resume.store import expire_parses

    async with SessionLocal() as session:
        return await expire_parses(session, redis)


async def fail_stale_parses(ctx: dict[Any, Any]) -> int:
    """Fails parses stuck in `extracting` (a worker restart) after
    RESUME_PARSE_STALE_MINUTES, and `queued` parses whose job is gone from Redis."""
    from app.resume.store import fail_stale

    async with SessionLocal() as session:
        return await fail_stale(
            session, minutes=get_settings().resume_parse_stale_minutes, redis=ctx.get("redis")
        )


async def delete_inactive_accounts(ctx: dict[Any, Any]) -> int:
    """Deletes accounts with no sign-in or token refresh for INACTIVE_ACCOUNT_DAYS (365),
    with everything stored about them (app/privacy/deletion.py). Idempotent."""
    from app.privacy.deletion import delete_inactive_accounts as run_cleanup

    async with SessionLocal() as session:
        return await run_cleanup(session, ctx["redis"], days=get_settings().inactive_account_days)


async def backup_database(ctx: dict[Any, Any]) -> dict[str, Any]:
    """The daily pg_dump into ./backups, keeping the newest 7 (skipped on low disk)."""
    from app.ops.backup import backup_database as run_backup

    result = await run_backup(get_settings())
    return {"status": result.status, "path": result.path, "detail": result.detail}


async def ingest_jobs(ctx: dict[Any, Any]) -> dict[str, Any]:
    """Ingestion of every source. Safe to re-run: upserts are keyed on (source, source_id)
    and every later pass is recomputed from the table. Skipped if another run holds the
    ingest lock."""
    from app.ingest.companies import load_companies
    from app.ingest.runner import build_http_client, run_ingest
    from app.ml.embedder import OnnxEmbedder

    settings = get_settings()
    if done := await _already_done(ctx, settings):
        logger.info("ingest skipped", extra={"reason": done, "job_id": ctx.get("job_id")})
        return {"skipped": done}
    try:
        async with ingest_lock(redis, settings.ingest_lock_ttl_seconds, "worker ingest"):
            if "embedder" not in ctx:
                ctx["embedder"] = OnnxEmbedder(
                    Path(settings.embedding_model_dir),
                    settings.embedding_model_file,
                    settings.embedding_threads,
                )
            async with build_http_client(settings) as http:
                summary = await run_ingest(
                    SessionLocal, http, ctx["embedder"], load_companies(), settings
                )
    except IngestLockedError as exc:
        logger.warning("scheduled ingest skipped", extra={"reason": str(exc)})
        return {"skipped": str(exc)}
    return {"run_id": str(summary.run_id), "seconds": summary.seconds, "embedded": summary.embedded}


def last_scheduled_slot(now: datetime, settings: Settings) -> datetime | None:
    """The most recent scheduled ingest time at or before `now` (in UTC), or None when no
    hour is configured."""
    tz = ZoneInfo(settings.ingest_cron_timezone)
    local = now.astimezone(tz)
    slots = [
        datetime.combine(
            local.date() - timedelta(days=back), datetime.min.time(), tzinfo=tz
        ).replace(hour=hour, minute=settings.ingest_cron_minute)
        for back in (0, 1)
        for hour in settings.ingest_cron_hour_set
    ]
    # Compared as instants (UTC): aware datetimes sharing one tzinfo compare by wall clock,
    # which is wrong in a repeated DST hour.
    past = [slot.astimezone(UTC) for slot in slots if slot.astimezone(UTC) <= now.astimezone(UTC)]
    return max(past) if past else None


async def _already_done(
    ctx: dict[Any, Any], settings: Settings, now: datetime | None = None
) -> str | None:
    """A catch-up, or a retried job (arq retries a job whose worker died mid-run, hours
    later), is skipped when a success has already finished since the latest slot: the
    work it was meant to do is done. A first-try scheduled or manual run always runs."""
    if ctx.get("job_id") != CATCHUP_JOB_ID and int(ctx.get("job_try") or 1) <= 1:
        return None
    now = now or datetime.now(UTC)
    slot = last_scheduled_slot(now, settings)
    async with SessionLocal() as session:
        last = (await freshness(session)).last_success_at
    if last is not None and slot is not None and last >= slot:
        return f"a run already succeeded since the {slot.isoformat()} slot ({last.isoformat()})"
    return None


async def enqueue_catchup_if_stale(
    pool: ArqRedis, settings: Settings, now: datetime | None = None
) -> str:
    """Enqueues one ingest when the pool is stale: no success, the last one too old, or a
    scheduled slot missed since it. Returns what it did, for the log."""
    now = now or datetime.now(UTC)
    async with SessionLocal() as session:
        last = (await freshness(session)).last_success_at
    max_age = timedelta(hours=settings.ingest_catchup_after_hours)
    slot = last_scheduled_slot(now + STARTUP_SLOT_MARGIN, settings)
    if last is None:
        reason = "no successful ingest"
    elif now - last >= max_age:
        reason = f"last success {last.isoformat()}, older than {max_age}"
    elif slot is not None and last < slot:
        reason = f"missed the {slot.isoformat()} slot (last success {last.isoformat()})"
    else:
        return f"fresh (last success {last.isoformat()})"
    defer: timedelta | None = None
    if holder := await lock_holder(redis):
        # A live run, or a dead worker's lock that expires within its TTL. Deferred past
        # the TTL, the catch-up then runs, or skips itself if that run succeeded.
        defer = timedelta(seconds=settings.ingest_lock_ttl_seconds + 60)
    job = await pool.enqueue_job("ingest_jobs", _job_id=CATCHUP_JOB_ID, _defer_by=defer)
    if job is None:  # arq refuses a second job with the same id while one exists
        return f"stale ({reason}), catch-up already queued"
    if holder:
        return f"stale ({reason}), a run holds the lock ({holder}): catch-up deferred {defer}"
    return f"stale ({reason}), catch-up enqueued"


def cron_jobs(settings: Settings) -> list[CronJob]:
    jobs = [
        cron(purge_refresh_tokens, hour=3, minute=0, run_at_startup=True),
        cron(purge_llm_cache, hour=3, minute=10, run_at_startup=True, unique=True),
        cron(expire_resume_parses, hour=3, minute=15, run_at_startup=True, unique=True),
        cron(fail_stale_parses, minute=set(range(0, 60, 5)), run_at_startup=True, unique=True),
        cron(delete_inactive_accounts, hour=3, minute=20, unique=True),
    ]
    if settings.backup_enabled:
        jobs.append(
            cron(
                backup_database,
                hour=settings.backup_cron_hour,
                minute=settings.backup_cron_minute,
                timeout=1800,
                unique=True,
            )
        )
    if settings.ingest_cron_enabled:
        jobs.append(
            cron(
                ingest_jobs,
                hour=settings.ingest_cron_hour_set,
                minute=settings.ingest_cron_minute,
                timeout=3 * 3600,
                unique=True,
            )
        )
    return jobs


async def startup(ctx: dict[Any, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info(
        "worker started",
        extra={
            "ingest_cron_enabled": settings.ingest_cron_enabled,
            "ingest_cron": f"{settings.ingest_cron_hours}:{settings.ingest_cron_minute:02d} "
            f"{settings.ingest_cron_timezone}",
        },
    )
    if settings.ingest_cron_enabled:
        outcome = await enqueue_catchup_if_stale(ctx["redis"], settings)
        logger.info("ingest catch-up check", extra={"outcome": outcome})


async def shutdown(ctx: dict[Any, Any]) -> None:
    await engine.dispose()


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    # Enqueue-able by name (the catch-up); the cron entry below schedules the same task.
    # keep_result=0: a finished catch-up leaves no result key, which would make arq refuse
    # the next catch-up (same job id) for an hour.
    # parse_resume: one try (a parse interrupted by a restart is failed by the stale
    # check and retried by the user), its own limits inside (app/resume/jobs.py).
    functions: ClassVar = [
        func(ingest_jobs, keep_result=0),
        func(parse_resume, timeout=RESUME_ARQ_TIMEOUT, max_tries=1, keep_result=0),
    ]
    cron_jobs: ClassVar = cron_jobs(get_settings())
    # Cron hours are read in this zone (the purge at 03:00 too).
    timezone = ZoneInfo(get_settings().ingest_cron_timezone)
    on_startup = startup
    on_shutdown = shutdown
    health_check_interval = 30
    # A first full embed of ~12k jobs takes about an hour; the cron job sets its own.
    job_timeout = 3 * 3600
