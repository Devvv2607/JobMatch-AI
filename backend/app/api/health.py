import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest, multiprocess
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import SessionLocal, engine
from app.core.redis import redis
from app.ingest.freshness import cached_freshness

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ops"])


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class IngestState(BaseModel):
    last_success_at: datetime | None
    stale: bool  # no successful ingest for more than INGEST_STALE_ALERT_HOURS


class Readiness(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, bool]
    # Reported, never a reason for 503: a stale pool still serves search, and the
    # compose healthchecks (frontend depends on the api) must not fail on it.
    ingest: IngestState | None = None


@router.get("/healthz")
async def healthz() -> Health:
    """Liveness: the process is up. Touches no dependencies."""
    return Health()


@router.get("/readyz", responses={503: {"model": Readiness}})
async def readyz(response: Response) -> Readiness:
    """Readiness: Postgres and Redis both answer. Also reports whether the last
    successful ingest is older than INGEST_STALE_ALERT_HOURS (informational)."""
    checks = {"database": await _database_ok(), "redis": await _redis_ok()}
    ready = all(checks.values())
    if not ready:
        response.status_code = 503
    ingest = await _ingest_state() if checks["database"] else None
    return Readiness(status="ready" if ready else "not_ready", checks=checks, ingest=ingest)


@router.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """With several uvicorn workers (API_WORKERS > 1) each process keeps its own
    counters; PROMETHEUS_MULTIPROC_DIR makes them write to files that are summed here,
    so a scrape sees every worker, not whichever one answered it."""
    try:  # ingest freshness gauges come from the database, at most every 30 s
        async with SessionLocal() as session:
            await cached_freshness(session)
    except Exception:
        logger.warning("freshness gauges not refreshed")
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


async def _ingest_state() -> IngestState | None:
    try:
        async with SessionLocal() as session:
            last = (await cached_freshness(session)).last_success_at
    except Exception:
        logger.warning("readiness: ingest freshness not read", exc_info=True)
        return None
    limit = timedelta(hours=get_settings().ingest_stale_alert_hours)
    stale = last is None or datetime.now(UTC) - last > limit
    _log_stale_change(stale, last)
    return IngestState(last_success_at=last, stale=stale)


_was_stale: bool | None = None  # per process; the healthcheck calls /readyz every 10 s


def _log_stale_change(stale: bool, last: datetime | None) -> None:
    """Logs when the pool turns stale or fresh again, not on every readiness probe."""
    global _was_stale
    if stale != _was_stale and (stale or _was_stale is not None):
        extra = {"last_success_at": last.isoformat() if last else None}
        if stale:
            logger.warning("ingest is stale", extra=extra)
        else:
            logger.info("ingest is fresh again", extra=extra)
    _was_stale = stale


async def _database_ok() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        logger.warning("readiness: database check failed", exc_info=True)
        return False


async def _redis_ok() -> bool:
    try:
        return bool(await redis.ping())
    except Exception:
        logger.warning("readiness: redis check failed", exc_info=True)
        return False
