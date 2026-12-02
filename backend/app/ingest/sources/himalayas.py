"""Himalayas remote jobs API (no key).

GET https://himalayas.app/jobs/api/search?country=IN&page=N (country filter includes
worldwide-friendly jobs unless exclude_worldwide is set). Pages hold up to 20 jobs and
can be short before the end, so paging stops only on an empty page.

Terms (https://himalayas.app/api and /terms, checked 2026-11-24):
- jobs may be shown on sites we operate, without asking first;
- every Apply button uses `applicationLink`, unchanged (stored as source_url);
- show a visible link to the job on Himalayas or to himalayas.app as the source
  (`guid`, stored as source_page_url; `ATTRIBUTION`);
- never pass the jobs on to other job boards, aggregators, Google Jobs or LinkedIn Jobs,
  including through feeds or JobPosting structured data;
- remove jobs once they expire (expired ones are skipped; missing ones expire after two
  successful runs, like every source);
- unkeyed requests share one public allowance with no published number: one request per
  second here (a 1 s pause after each page), backing off on 429; responses are cached by
  Himalayas for an hour or more, so the runner fetches at most every
  HIMALAYAS_MIN_INTERVAL_HOURS.

API key (optional, HIMALAYAS_API_KEY): sent as `Authorization: Bearer <key>`, never in a
URL (https://himalayas.app/docs/remote-jobs-api, read 2026-12-02). Keyed limits: 60
requests a minute and 10,000 a UTC day per account, so keyed requests start at most one
a second (60 / minute); a full India sweep is ~400 requests a day. Rate-limit headers come
only on 429s (never on cacheable 200s), so pacing cannot follow them; 429s honour
Retry-After. A rejected key (401) is logged and the sweep continues unkeyed.

Why every run is a full sweep (checked 2026-12-02, docs/bench/himalayas-order-2026-12-02.md):
- `sort=recent` was newest-`pubDate` first only for the first 27 pages of one walk;
  deeper pages mix in jobs added or re-dated days later (10 jobs new to us on pages
  45-70). Stopping after "N known pages" would miss them.
- Responses are CDN-cached (`s-maxage=3600, stale-while-revalidate=86400`): deep pages
  are often served stale (Age up to 3.5 h seen), so one sweep is a mixed snapshot and a
  job can repeat or be skipped between pages (deduped on guid; 1,399 rows, 1,384 jobs in
  70 pages). Misses count only from complete sweeps and expire after two.
- There is no updated-since filter. The browse endpoint (ordered by update time) is
  worldwide and unfiltered (~118k jobs, ~210 updates an hour: ~250 pages a day, 2 of 60
  sampled jobs in our pool) and is incremental itself, so expiry would still need sweeps.
- `pubDate` is when the job was last updated (not first posted). It is stored as
  posted_at on every run; the content hash decides whether the job is "updated".
A sweep that stops early (page cap, a page still failing after retries) keeps what it
fetched but is marked incomplete, so it counts no misses.

Eligibility: `locationRestrictions` (country names) are the countries the job can be
done from; with none but `timezoneRestrictions`, the countries whose UTC offsets fit the
listed offsets (data/utc_offsets.yaml); with neither, or with timezones admitting every
country, worldwide ("Remote, worldwide").
"""

import asyncio
import logging
import math
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.ingest.countries import country_code
from app.ingest.sources.base import SourceError
from app.ingest.types import BoardResult, RawPosting, RawSalary

logger = logging.getLogger(__name__)

URL = "https://himalayas.app/jobs/api/search"
BOARD = "himalayas"
ATTRIBUTION = "Source: Himalayas"
WORLDWIDE = "Remote, worldwide"  # the location shown for jobs open everywhere
_PERIOD = {"annual": "year", "monthly": "month", "weekly": "week", "hourly": "hour"}
KEYED_PER_MINUTE = 60  # documented keyed limit (and 10,000 a UTC day)
_OFFSETS = Path(__file__).resolve().parents[1] / "data" / "utc_offsets.yaml"


@cache
def utc_offsets() -> dict[str, tuple[float, float]]:
    raw = yaml.safe_load(_OFFSETS.read_text(encoding="utf-8"))
    return {code: (float(lo), float(hi)) for code, (lo, hi) in raw.items()}


def countries_in_timezones(offsets: list[float]) -> list[str]:
    """Countries whose whole offset range is covered by the listed offsets, each widened by
    one hour (for daylight saving). Lists can have gaps (Americas and Asia, not Europe), so
    every whole hour of a country's range must be near a listed offset, not just lie
    between the smallest and largest."""

    def covered(x: float) -> bool:
        return any(abs(x - t) <= 1 for t in offsets)

    def fits(lo: float, hi: float) -> bool:
        points = [lo, hi, *range(math.ceil(lo), math.floor(hi) + 1)]
        return all(covered(x) for x in points)

    return sorted(c for c, (lo, hi) in utc_offsets().items() if fits(lo, hi))


def covers_every_country(offsets: list[float]) -> bool:
    """A timezone list that admits every country we map is no restriction at all."""
    return len(countries_in_timezones(offsets)) == len(utc_offsets())


class HimalayasAdapter:
    source = "himalayas"

    def __init__(
        self,
        country: str = "IN",
        max_pages: int = 400,
        delay_seconds: float = 1.0,
        api_key: str = "",
        keyed_per_minute: int = KEYED_PER_MINUTE,
    ) -> None:
        self.country = country
        self.max_pages = max_pages
        self.delay = delay_seconds
        self.api_key = api_key
        # Keyed: requests start at most every 60 / limit seconds (the documented minute
        # limit). Unkeyed: today's behaviour, a fixed pause after each page.
        # delay_seconds=0 (tests) turns both off.
        self.min_interval = 60.0 / keyed_per_minute if delay_seconds else 0.0
        self._last_start: float | None = None

    @property
    def keyed(self) -> bool:
        return bool(self.api_key)

    async def fetch(self, http: httpx.AsyncClient, board: str, company_name: str) -> BoardResult:
        postings: list[RawPosting] = []
        seen: set[str] = set()
        now = datetime.now(UTC)
        logger.info("himalayas: sweep started", extra={"keyed": self.keyed})
        for page in range(1, self.max_pages + 1):
            try:
                jobs = await self._page(http, page)
            except SourceError as exc:
                if page == 1:
                    raise  # nothing fetched: the source failed
                logger.warning("himalayas: sweep stopped early", extra={"error": str(exc)})
                return BoardResult(BOARD, postings, complete=False, incomplete_reason=str(exc))
            if not jobs:
                break
            for job in jobs:
                posting = _posting(job, now)
                if posting is not None and posting.source_id not in seen:
                    seen.add(posting.source_id)
                    postings.append(posting)
            if not self.keyed:
                await asyncio.sleep(self.delay)
        else:
            logger.warning(
                "himalayas: stopped at the page cap; later pages not fetched",
                extra={"max_pages": self.max_pages, "jobs": len(postings)},
            )
            return BoardResult(
                BOARD,
                postings,
                complete=False,
                incomplete_reason=f"stopped at the page cap ({self.max_pages} pages)",
            )
        return BoardResult(BOARD, postings)

    async def _pace(self) -> None:
        """Keyed only: wait until min_interval has passed since the last request began."""
        if not self.keyed:
            return
        loop = asyncio.get_running_loop()
        if self._last_start is not None:
            wait = self._last_start + self.min_interval - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
        self._last_start = loop.time()

    async def _get(self, http: httpx.AsyncClient, page: int) -> httpx.Response:
        await self._pace()
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.keyed else None
        try:
            return await http.get(
                URL, params={"country": self.country, "page": page}, headers=headers
            )
        except httpx.HTTPError as exc:
            raise SourceError(f"page {page}: {type(exc).__name__}") from exc

    async def _page(self, http: httpx.AsyncClient, page: int) -> list[dict[str, Any]]:
        for attempt in range(4):
            response = await self._get(http, page)
            if response.status_code == 401 and self.keyed:
                # Never log the key; the sweep goes on with the public allowance.
                logger.warning("himalayas: API key rejected (HTTP 401); continuing without it")
                self.api_key = ""
                response = await self._get(http, page)
            if response.status_code == 429:
                wait = _retry_after(response, default=10 * (attempt + 1))
                await asyncio.sleep(min(wait, 60))
                continue
            if response.status_code != 200:
                raise SourceError(f"page {page}: HTTP {response.status_code}")
            try:
                jobs = response.json()["jobs"]
            except (ValueError, KeyError, TypeError) as exc:
                raise SourceError(f"page {page}: unexpected response") from exc
            return list(jobs or [])
        raise SourceError(f"page {page}: still rate-limited after 4 attempts")


def _retry_after(response: httpx.Response, default: float) -> float:
    """Retry-After in seconds; an HTTP-date or anything unparsable gets the default."""
    try:
        return float(response.headers.get("retry-after") or default)
    except ValueError:
        return default


def _posting(job: dict[str, Any], now: datetime) -> RawPosting | None:
    expiry = job.get("expiryDate")
    if isinstance(expiry, int | float) and datetime.fromtimestamp(expiry, UTC) < now:
        return None  # "Remove jobs once they expire."
    guid = str(job.get("guid") or "")
    apply = str(job.get("applicationLink") or guid)
    if not guid or not job.get("title"):
        return None
    countries = sorted(
        {c for name in job.get("locationRestrictions") or [] if (c := country_code(str(name)))}
    )
    timezones = [float(t) for t in job.get("timezoneRestrictions") or [] if _is_number(t)]
    field = "himalayas.locationRestrictions"
    if not countries and timezones and covers_every_country(timezones):
        timezones = []  # every timezone: open worldwide, not a 77-country list
    if not countries and timezones:
        countries = countries_in_timezones(timezones)
        field = "himalayas.timezoneRestrictions"
    pub = job.get("pubDate")
    return RawPosting(
        source="himalayas",
        source_id=guid[-128:],
        company_name=str(job.get("companyName") or "").strip() or "Unknown",
        title=str(job["title"]),
        source_url=apply,
        page_url=guid,
        description_html=str(job.get("description") or job.get("excerpt") or ""),
        locations=[],
        structured_countries=countries,
        structured_country_field=field if countries else None,
        workplace="remote",  # Himalayas lists remote jobs only
        employment_type=str(job.get("employmentType") or "") or None,
        salary=_salary(job),
        posted_at=datetime.fromtimestamp(pub, UTC) if isinstance(pub, int | float) else None,
        # No restriction of either kind (or every timezone): open worldwide.
        location_restriction=None if countries or timezones else WORLDWIDE,
    )


def _salary(job: dict[str, Any]) -> RawSalary | None:
    low, high = job.get("minSalary"), job.get("maxSalary")
    currency = job.get("currency")
    if not currency or (low is None and high is None):
        return None
    period = _PERIOD.get(str(job.get("salaryPeriod") or "annual").lower())
    if period is None:  # "fortnightly" and anything new: not converted
        return None
    return RawSalary(
        float(low) if low is not None else None,
        float(high) if high is not None else None,
        str(currency),
        period,
    )


def _is_number(value: object) -> bool:
    try:
        float(str(value))
    except ValueError:
        return False
    return True
