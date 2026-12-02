# Himalayas feed order and caching, 2026-12-02 (read-only check, branch ingest-incremental)

Why incremental Himalayas fetching was dropped (decision log, 2026-12-02). Public, unkeyed
requests at about one a second (79 pages fetched; 82 requests including 3 HTTP 429s); the database was only read. The raw responses
were kept in the session scratchpad, not in the repo (public job data, not ours to
redistribute: Himalayas terms).

State of the pool: the last stored Himalayas run was 2026-11-28 (run 94b960bc); the newest
stored `posted_at` was 2026-11-28 09:50:53 UTC.

## 1. Pages 1-3, default order vs `sort=recent` (12:20 UTC)

`GET https://himalayas.app/jobs/api/search?country=IN&page=N` with and without `&sort=recent`.

- Both orders: two jobs pinned at the top of page 1 (pubDate 12-01 23:28 and 12-01 13:00),
  then `pubDate` descending (1 inversion per page 1, the pins; 0 on pages 2-3).
- Shared jobs, default vs recent: page 1 19 of 20, page 2 14, page 3 13 (the pages were
  cached at different times; see 4).
- No repeated guid within pages 1-3 of either order.

## 2. Walking `sort=recent`, pages 1-70 (192 s, 3 HTTP 429s)

Per page, the newest and oldest `pubDate` (excluding page 1's pins), then joined to the
`jobs` table on (source, source_id = guid):

| pages | what they hold |
|---|---|
| 1-27 | strictly newer-first `pubDate` (`sort=recent`), 12-02 07:59 back to 12-01 03:20 |
| 28-70 | mostly older jobs (down to 11-21 18:55), but many pages hold a few jobs dated 11-28 .. 12-02 |
| 1-43 | no job stored yet (all newer than the last ingest), except page 1's pins |
| 44 | 11 of 20 stored: the boundary, at the 11-28 ~09:50 `pubDate` |
| 45-70 | 520 jobs: 510 stored, **10 not stored** (pages 51, 54, 55, 58, 62, 64, 66, 67) |

The 10 jobs not stored, deep in the feed: none expired; `pubDate` 12-01 01:27 .. 12-02 02:27;
8 Mercor (long country lists including India), 1 Dell and 1 Pearson (India only). They are
new jobs placed among jobs a week older, so the feed is not ordered by `pubDate` (= "when the
job was last updated", docs) below the first ~25 pages.

15 stored jobs on pages 45-70 came back with a later `pubDate` than stored (re-dated on
11-28 .. 12-01) without moving up the feed.

Consequence for "stop after N pages of known, unchanged jobs": pages 45-50 were all stored,
so N = 3 stops at page 47 and misses all 10 (and whatever lies past page 70). In this
sample that is 10 missed against ~865 new jobs on pages 1-44 (43 pages of 20, less page 1's
2 pins, plus 9 on page 44), about 1.2%, from 26 pages alone.

## 3. Browse endpoint (`GET /jobs/api?limit=20&cursor=...`, 3 pages)

Ordered by update time as documented (0 inversions), but worldwide and unfiltered:
`totalCount` 117,839; 60 jobs spanned 10:28-10:45 UTC (~210 updates an hour), of which 2
were India-only or open worldwide. A day of updates would be ~250 pages (210 x 24 / 20),
fewer requests than an India sweep (~390 pages for `totalCount` 7,800, documented as
approximate), but ~97% of what it returns is outside our pool in this sample, it is cached
for up to two hours, and it is itself incremental: a day it is not walked must be caught up,
and closed jobs never appear in it, so full sweeps would still be needed for expiry. Not
pursued in this branch (owner decision: full sweep); noted as an option.

## 4. Caching

Every search response: `Cache-Control: public, max-age=0, s-maxage=3600,
stale-while-revalidate=86400`. On the walk, pages 1-5 were `HIT`, most later pages
`EXPIRED` (a stale copy served while revalidating); `Age` up to 12,426 s (3.5 h) seen.
Pages are cached independently, so one sweep mixes snapshots of different ages: 1,399 rows
in 70 pages held 1,384 distinct guids (15 repeats).

## 5. Rate limits

3 HTTP 429s in 70 pages (pages 26, 46, 66), each with `Retry-After` 27-30 s although
unkeyed (the docs page mentions Retry-After for keyed 429s; the OpenAPI spec for every 429). Keyed: 60 a minute, 10,000 a UTC
day; `Authorization: Bearer <key>`; rate-limit headers only on 429s.

## Commands

Fetches: `python docs/bench/himalayas_order_check.py <scratch dir> --pages 70` (and
`--pages 3`, with `--sort ''` for the default order); the session used an earlier copy of the
same loop (its stop rule had a wrong cutoff, so it ran the full 70 pages). The three browse
pages and the Common Crawl page counts were one-off `curl`/`urllib` calls, not committed.
Results depend on the day: the feed and the CDN cache change hourly. Database: the walk's
`feed.txt` as a temp table of (page, guid, pubDate) joined to `jobs` in
`docker exec jobmatch-db-1 psql`:

```sql
select f.p, count(*) n, count(j.id) known,
       count(*) filter (where extract(epoch from j.posted_at)::bigint = f.pub) same_pub,
       count(*) filter (where j.id is not null and extract(epoch from j.posted_at)::bigint < f.pub) newer_pub
from f left join jobs j on j.source = 'himalayas' and j.source_id = f.gid
group by f.p order by 1;
```
