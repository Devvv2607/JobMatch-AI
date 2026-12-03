"""One ingestion run: fetch every source, store, expire, flag stale, prepare the embedding
input, embed, dedup, rebuild the BM25 index."""

import asyncio
import logging
import resource
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.redis import redis
from app.ingest.companies import CompanyEntry, CompanyIndex, sync_companies
from app.ingest.dedup import deduplicate, text_rules
from app.ingest.embed import (
    Embedder,
    embed_pending,
    pending_by_source,
    prepare_embedding_input,
)
from app.ingest.normalise import NormalisedJob, normalise
from app.ingest.sources.adzuna import AdzunaAdapter
from app.ingest.sources.ashby import AshbyAdapter
from app.ingest.sources.base import (
    BOARD_NOT_FOUND,
    USER_AGENT,
    Adapter,
    BoardNotFoundError,
    SourceError,
)
from app.ingest.sources.greenhouse import GreenhouseAdapter
from app.ingest.sources.himalayas import HimalayasAdapter
from app.ingest.sources.lever import LeverAdapter
from app.ingest.sources.recruitee import RecruiteeAdapter
from app.ingest.sources.remotive import RemotiveAdapter
from app.ingest.sources.smartrecruiters import SmartRecruitersAdapter
from app.ingest.sources.workable import WorkableAdapter
from app.ingest.store import (
    expire_gone_board,
    expire_removed_boards,
    expire_unseen_since,
    mark_stale,
    record_misses,
    upsert_jobs,
)
from app.ingest.types import BoardResult
from app.models import Company, IngestRun
from app.retrieval.bm25 import rebuild as rebuild_bm25

logger = logging.getLogger(__name__)

# Board sources (one board per company in the companies files) and Remotive.
ADAPTERS: dict[str, Adapter] = {
    "greenhouse": GreenhouseAdapter(),
    "lever": LeverAdapter(),
    "ashby": AshbyAdapter(),
    "smartrecruiters": SmartRecruitersAdapter(),
    "workable": WorkableAdapter(),
    "recruitee": RecruiteeAdapter(),
    "remotive": RemotiveAdapter(),
}
# Feed sources: one source-wide fetch, at most once per interval (their terms or caches).
FEED_SOURCES = ("remotive", "himalayas", "adzuna")
ALL_SOURCES = (*ADAPTERS, "himalayas", "adzuna")


def feed_adapters(settings: Settings) -> dict[str, Adapter]:
    """The feeds that need settings (page caps, keys, quota)."""
    return {
        "himalayas": HimalayasAdapter(
            settings.himalayas_country,
            settings.himalayas_max_pages,
            delay_seconds=1.0,
            api_key=settings.himalayas_api_key,
        ),
        "adzuna": AdzunaAdapter(
            settings.adzuna_app_id,
            settings.adzuna_app_key,
            redis,
            queries=settings.adzuna_query_list,
            pages_per_query=settings.adzuna_pages_per_query,
            limits=settings.adzuna_call_limits,
            stop_share=settings.adzuna_quota_stop_share,
        ),
    }


def feed_interval_hours(settings: Settings, source: str) -> float:
    return {
        "remotive": settings.remotive_min_interval_hours,
        "himalayas": settings.himalayas_min_interval_hours,
        "adzuna": settings.adzuna_min_interval_hours,
    }[source]


# A run that has said "running" for longer than this died without finishing.
INTERRUPTED_AFTER = timedelta(hours=6)
# Prefix of a failures entry for a board whose fetch stopped early (BoardResult.complete
# is False): its postings were stored, but it counted no misses.
INCOMPLETE = "incomplete: "
# An incomplete fetch defers expiry for what it did not reach. This many incomplete runs
# in a row (the current one included) is logged as an error: jobs past the cap may be
# closed and never expire until a complete fetch.
INCOMPLETE_ALERT_RUNS = 3
# A board whose own URL returns HTTP 404 on this many calendar dates (in
# INGEST_CRON_TIMEZONE, the current run's included), with every run of its source in
# between also a 404 for it, is gone: its jobs expire, and it no longer counts as a failed
# board. Several runs on one date count once, so a burst of manual runs on one date cannot
# expire a board. Dates, not 24 h periods: runs at 23:55, 00:05 and the next 03:00 are 3
# dates, so the shortest path to gone is about 27 h; on the daily cron it is 3 days. Only
# a 404 counts; a timeout, a 5xx or a successful fetch ends the streak, and so does a run
# that recorded no failures (interrupted, or its store failed). The board stays configured
# and is still fetched, so it revives if it comes back.
GONE_AFTER_NOT_FOUND_DAYS = 3
# How many of the source's past runs the streak looks back over (several a day at most).
NOT_FOUND_LOOKBACK_RUNS = 60


@dataclass
class HttpCounts:
    """Responses seen while one source runs (sources run one after another)."""

    requests: int = 0
    rate_limited: int = 0  # HTTP 429

    async def on_response(self, response: httpx.Response) -> None:
        self.requests += 1
        if response.status_code == 429:
            self.rate_limited += 1


def peak_rss_mib() -> int:
    """This process's peak resident memory so far, in MiB (logged after each stage)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024))


@dataclass
class RunSummary:
    run_id: uuid.UUID
    sources: dict[str, IngestRun] = field(default_factory=dict)
    stale: int = 0
    duplicates: dict[str, int] = field(default_factory=dict)
    embedded: int = 0
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0


async def run_ingest(
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    embedder: Embedder,
    companies: list[CompanyEntry],
    settings: Settings,
    *,
    sources: Sequence[str] | None = None,
    adapters: Mapping[str, Adapter] | None = None,
    now: datetime | None = None,
) -> RunSummary:
    """Fetch and store each source, then (once, for the whole pool) mark stale jobs,
    embed what is pending and dedup. Each source's ingest_runs row is finished only
    after all stages, so its status covers its jobs' embeddings too."""
    started = time.perf_counter()
    now = now or datetime.now(UTC)
    adapters = adapters if adapters is not None else {**ADAPTERS, **feed_adapters(settings)}
    # Default: every source that has an adapter, in ALL_SOURCES order.
    sources = list(sources) if sources is not None else [s for s in ALL_SOURCES if s in adapters]
    summary = RunSummary(run_id=uuid.uuid4())
    logger.info(
        "ingest run started", extra={"run_id": str(summary.run_id), "sources": list(sources)}
    )

    async with sessionmaker() as session:
        await _mark_interrupted_runs(session, now)
        by_board = await sync_companies(session, companies)
        await session.commit()

    for source in sources:
        summary.sources[source] = await _run_source(
            sessionmaker, http, adapters[source], source, by_board, settings, summary.run_id, now
        )

    embedded_by_source: dict[str, int] = {}
    async with sessionmaker() as session:
        stage = "stale"
        try:
            summary.stale = await mark_stale(session, now, settings.ingest_stale_after_days)
            await session.commit()
            stage = "prepare"
            await prepare_embedding_input(
                session,
                min_share=settings.ingest_boilerplate_min_share,
                min_postings=settings.ingest_boilerplate_min_postings,
            )
            stage = "embed"
            summary.embedded = await embed_pending(session, embedder, embedded_by_source)
            stage = "dedup"
            summary.duplicates = await deduplicate(session, text_rules(settings))
            await session.commit()
            # After dedup, so the index holds exactly the pool a search starts from.
            stage = "bm25"
            await rebuild_bm25(session, redis, Path(settings.bm25_index_dir))
        except Exception as exc:
            await session.rollback()
            summary.embedded = sum(embedded_by_source.values())
            summary.errors.append(f"{stage}: {exc!r}"[:1000])
            logger.exception("ingest stage failed", extra={"stage": stage})
        pending = await pending_by_source(session)

    async with sessionmaker() as session:
        for source, run in summary.sources.items():
            summary.sources[source] = await _finish(
                session,
                run,
                embedded_by_source.get(source, 0),
                pending.get(source, 0),
                summary.errors,
            )
        await session.commit()

    summary.seconds = round(time.perf_counter() - started, 1)
    logger.info(
        "ingest run finished",
        extra={
            "run_id": str(summary.run_id),
            "seconds": summary.seconds,
            "stale": summary.stale,
            "embedded": summary.embedded,
            "duplicates": summary.duplicates,
            "statuses": {s: r.status for s, r in summary.sources.items()},
            "errors": summary.errors,
            "peak_rss_mib": peak_rss_mib(),
        },
    )
    return summary


async def _finish(
    session: AsyncSession,
    run: IngestRun,
    embedded: int,
    pending: int,
    stage_errors: list[str],
) -> IngestRun:
    run = await session.merge(run)
    run.finished_at = datetime.now(UTC)
    if run.status in ("skipped", "failed"):
        return run  # decided in the fetch/store stage; later stages did not touch it
    run.embedded, run.embed_pending = embedded, pending
    problems: list[str] = []
    if run.boards_failed:
        problems.append(f"fetch: {run.boards_failed} boards failed")
    incomplete = sum(1 for f in run.failures or [] if f["error"].startswith(INCOMPLETE))
    if incomplete:
        problems.append(f"fetch: {incomplete} boards incomplete (no misses counted)")
    if run.skipped:
        problems.append(f"normalise: {run.skipped} postings skipped")
    if pending:
        problems.append(f"embed: {pending} jobs still without an embedding")
    problems.extend(stage_errors)
    run.status = "partial" if problems else "succeeded"
    run.error = "; ".join(problems)[:1000] or None
    return run


async def _mark_interrupted_runs(session: AsyncSession, now: datetime) -> None:
    """A row left "running" by a process that died is failed, not running forever."""
    await session.execute(
        update(IngestRun)
        .where(IngestRun.status == "running", IngestRun.started_at < now - INTERRUPTED_AFTER)
        .values(
            status="failed",
            error="interrupted: the run stopped without recording completion",
            finished_at=now,
        )
    )


async def _run_source(
    sessionmaker: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    adapter: Adapter,
    source: str,
    by_board: dict[tuple[str, str], Company],
    settings: Settings,
    run_id: uuid.UUID,
    now: datetime,
) -> IngestRun:
    """Fetch and store one source. The row is committed as "running" first, so a crash
    leaves evidence; run_ingest finishes it after the embed and dedup stages."""
    async with sessionmaker() as session:
        run = IngestRun(
            run_id=run_id,
            source=source,
            started_at=now,
            status="running",
            boards_ok=0,
            boards_failed=0,
            fetched=0,
            new=0,
            updated=0,
            unchanged=0,
            expired=0,
            skipped=0,
            failures=[],
        )
        session.add(run)
        await session.commit()

        if source == "adzuna" and not (settings.adzuna_app_id and settings.adzuna_app_key):
            note: str | None = "ADZUNA_APP_ID / ADZUNA_APP_KEY not set"
        elif source in FEED_SOURCES:
            note = await _feed_too_soon(session, source, feed_interval_hours(settings, source), now)
        else:
            note = None
        if note:
            run.status, run.note = "skipped", note
            await session.commit()
            logger.info("source skipped", extra={"source": source, "note": note})
            return run

        counts = HttpCounts()
        http.event_hooks["response"].append(counts.on_response)
        try:
            await _fetch_and_store(session, http, adapter, source, by_board, settings, run, now)
            await session.commit()
        except Exception as exc:
            await session.rollback()
            run = await session.merge(run)
            run.status = "failed"
            run.error = f"store: {exc!r}"[:1000]
            await session.commit()
            logger.exception("source failed", extra={"source": source})
            return run
        finally:
            http.event_hooks["response"].remove(counts.on_response)

    logger.info(
        "source ingested",
        extra={
            "source": source,
            "status": run.status,
            "boards_ok": run.boards_ok,
            "boards_failed": run.boards_failed,
            "fetched": run.fetched,
            "new": run.new,
            "updated": run.updated,
            "unchanged": run.unchanged,
            "expired": run.expired,
            "skipped": run.skipped,
            "complete": not any(f["error"].startswith(INCOMPLETE) for f in run.failures),
            "http_requests": counts.requests,
            "http_429": counts.rate_limited,
            "peak_rss_mib": peak_rss_mib(),
        },
    )
    return run


async def _fetch_and_store(
    session: AsyncSession,
    http: httpx.AsyncClient,
    adapter: Adapter,
    source: str,
    by_board: dict[tuple[str, str], Company],
    settings: Settings,
    run: IngestRun,
    now: datetime,
) -> None:
    boards: list[tuple[str, Company | None]] = (
        [(source, None)]
        if source in FEED_SOURCES
        else [(token, c) for (ats, token), c in by_board.items() if ats == source]
    )
    if source not in FEED_SOURCES:
        # Boards taken out of the config are no longer fetched: their jobs expire now
        # (all of the source's jobs when no board is left).
        run.expired = await _expire_removed(session, source, [c.id for _, c in boards if c])
    if not boards:
        # Nothing configured for this ATS (e.g. discovery found no Workable boards): not
        # a failure, and no misses may be counted.
        run.status, run.note = "skipped", "no boards configured for this source"
        return
    results = await _fetch_all(http, adapter, boards, settings.ingest_concurrency)

    ok_company_ids: list[uuid.UUID] = []
    index = await CompanyIndex.load(session) if source in FEED_SOURCES else None
    failures: list[dict[str, Any]] = []
    not_found: list[tuple[dict[str, Any], Company]] = []
    any_incomplete = False
    to_store: list[tuple[NormalisedJob, uuid.UUID]] = []
    for (board, company), result in zip(boards, results, strict=True):
        if isinstance(result, SourceError):
            entry: dict[str, Any] = {"board": board, "error": str(result)}
            failures.append(entry)
            if isinstance(result, BoardNotFoundError) and company is not None:
                not_found.append((entry, company))
            continue
        run.boards_ok += 1
        if not result.complete:
            # Stored below, but a partial fetch is no evidence that a missing job closed.
            reason = INCOMPLETE + (result.incomplete_reason or "")
            failures.append({"board": board, "error": reason})
            any_incomplete = True
        elif company is not None:
            ok_company_ids.append(company.id)
        run.fetched += len(result.postings)
        for posting in result.postings:
            try:
                job = normalise(posting)
            except Exception as exc:  # one bad posting must not sink the board
                run.skipped += 1
                failures.append(
                    {"board": board, "error": f"posting {posting.source_id}: {exc!r}"[:300]}
                )
                continue
            if company is not None:
                owner = company
            else:
                assert index is not None  # noqa: S101  # feeds always have one
                owner = await index.get(session, job.company_name)
            to_store.append((job, owner.id))

    counts, seen = await upsert_jobs(session, to_store, now)
    run.new, run.updated, run.unchanged = counts.new, counts.updated, counts.unchanged
    if run.boards_ok and source == "adzuna":
        # Search results, not a complete feed: absence is not closure. Expire by age.
        run.expired = await expire_unseen_since(
            session, source, now - timedelta(days=settings.adzuna_expire_after_days)
        )
    elif run.boards_ok and not (source in FEED_SOURCES and any_incomplete):
        # Only complete fetches count misses: a whole feed sweep, or each board fetched to
        # its end (ok_company_ids leaves out failed and incomplete boards).
        run.expired += await record_misses(
            session,
            source,
            seen,
            None if source in FEED_SOURCES else ok_company_ids,
            settings.ingest_expire_after_missed_runs,
        )
    if not_found:
        tz = ZoneInfo(settings.ingest_cron_timezone)
        run.expired += await _handle_not_found(session, source, not_found, run, now, tz)
    run.boards_failed = sum(
        1
        for f in failures
        if not f["error"].startswith(("posting ", INCOMPLETE)) and not f.get("gone")
    )
    if any_incomplete:
        streak = 1 + await _incomplete_streak(session, source)
        if streak >= INCOMPLETE_ALERT_RUNS:
            logger.error(
                "fetch incomplete for several runs in a row: misses not counted, so jobs "
                "past the cap do not expire",
                extra={"source": source, "runs": streak},
            )
    run.failures = failures
    # Every board gone (none failed, none fetched) is reported in the note, not as failed.
    if run.boards_ok == 0 and run.boards_failed:
        run.status = "failed"
        run.error = "fetch: no board could be fetched"


# Above this many jobs expired at once for removed boards, the run logs a warning: a
# missing or broken companies file would otherwise expire most of the pool silently
# (re-adding the boards revives unchanged jobs on the next run).
REMOVED_BOARDS_WARN_JOBS = 200


async def _expire_removed(session: AsyncSession, source: str, company_ids: list[uuid.UUID]) -> int:
    removed = await expire_removed_boards(session, source, company_ids)
    if removed > REMOVED_BOARDS_WARN_JOBS:
        logger.warning(
            "many jobs expired because their boards are no longer configured: "
            "check the companies files",
            extra={"source": source, "jobs": removed},
        )
    elif removed:
        logger.info("jobs of removed boards expired", extra={"source": source, "jobs": removed})
    return removed


async def _handle_not_found(
    session: AsyncSession,
    source: str,
    not_found: list[tuple[dict[str, Any], Company]],
    run: IngestRun,
    now: datetime,
    tz: ZoneInfo,
) -> int:
    """Counts the days of each 404 board's unbroken 404 streak; a board at
    GONE_AFTER_NOT_FOUND_DAYS is gone: its jobs expire and its failures entry says so.
    Returns the jobs expired."""
    days = await _not_found_days(session, source, {e["board"] for e, _ in not_found}, tz)
    today = now.astimezone(tz).date()
    expired = 0
    gone: list[str] = []
    for entry, company in not_found:
        streak = len(days.get(entry["board"], set()) | {today})
        entry["not_found_days"] = streak
        if streak < GONE_AFTER_NOT_FOUND_DAYS:
            continue
        entry["gone"] = True
        jobs = await expire_gone_board(session, source, company.id)
        entry["expired"] = jobs
        expired += jobs
        gone.append(entry["board"])
        logger.warning(
            "board gone: HTTP 404 on several days in a row; its jobs expired",
            extra={"source": source, "board": entry["board"], "days": streak, "expired": jobs},
        )
    if gone:
        run.note = (
            f"gone (HTTP 404 on {GONE_AFTER_NOT_FOUND_DAYS}+ days in a row): " + ", ".join(gone)
        )[:500]
    return expired


async def _not_found_days(
    session: AsyncSession, source: str, boards: set[str], tz: ZoneInfo
) -> dict[str, set[date]]:
    """For each board, the dates (in `tz`) of the source's latest finished runs, before
    this one, that recorded it as not found (HTTP 404), back to the first run that did not:
    the board fetched, another error, or absent from the run (not configured then).
    Matched on the fixed error text, so runs recorded before this rule count too."""
    rows = await session.execute(
        select(IngestRun.started_at, IngestRun.failures)
        .where(
            IngestRun.source == source,
            IngestRun.status.in_(("succeeded", "partial", "failed")),
        )
        .order_by(IngestRun.started_at.desc())
        .limit(NOT_FOUND_LOOKBACK_RUNS)
    )
    days: dict[str, set[date]] = {board: set() for board in boards}
    open_ = set(boards)
    for started_at, failures in rows:
        if not open_:
            break
        missing = {f.get("board") for f in failures or [] if f.get("error") == BOARD_NOT_FOUND}
        for board in list(open_):
            if board in missing:
                days[board].add(started_at.astimezone(tz).date())
            else:
                open_.discard(board)
    return days


async def _incomplete_streak(session: AsyncSession, source: str) -> int:
    """How many of the source's latest finished runs had an incomplete board, in a row."""
    rows = await session.scalars(
        select(IngestRun.failures)
        .where(IngestRun.source == source, IngestRun.status.in_(("succeeded", "partial")))
        .order_by(IngestRun.started_at.desc())
        .limit(INCOMPLETE_ALERT_RUNS)
    )
    streak = 0
    for failures in rows:
        if not any(f.get("error", "").startswith(INCOMPLETE) for f in failures or []):
            break
        streak += 1
    return streak


async def _fetch_all(
    http: httpx.AsyncClient,
    adapter: Adapter,
    boards: list[tuple[str, Company | None]],
    concurrency: int,
) -> list[BoardResult | SourceError]:
    semaphore = asyncio.Semaphore(concurrency)

    async def one(board: str, company: Company | None) -> BoardResult | SourceError:
        async with semaphore:
            try:
                return await adapter.fetch(http, board, company.name if company else "")
            except SourceError as exc:
                return exc

    return await asyncio.gather(*(one(board, company) for board, company in boards))


async def _feed_too_soon(
    session: AsyncSession, source: str, interval_hours: float, now: datetime
) -> str | None:
    """Feeds are fetched at most once per interval: Remotive asks for at most 4 a day,
    Himalayas caches for an hour or more, Adzuna's free quota is small."""
    last = await session.scalar(
        select(IngestRun.started_at)
        .where(IngestRun.source == source, IngestRun.status.in_(("succeeded", "partial")))
        .order_by(IngestRun.started_at.desc())
        .limit(1)
    )
    interval = timedelta(hours=interval_hours)
    if last is not None and now - last < interval:
        return f"last fetched {last.isoformat()}; {source} is fetched at most every {interval}"
    return None


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=httpx.Timeout(settings.ingest_http_timeout_seconds),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=settings.ingest_concurrency * 2),
    )
