# Full ingest, 2026-12-02 (run cdd8f1f4, branch ingest-incremental): before/after

One full ingest after the changes on this branch, compared with the catch-up run of
2026-11-28 (run 94b960bc, `docs/bench/ingest-catchup-2026-11-28.md`). Evidence: the log
excerpt at the end, taken from `docker logs jm-ingest-2026-12-02` (lost when the
container is removed).

Run: `docker compose run -d --name jm-ingest-2026-12-02 -v ./backend/app:/app/app ingest`
at commit afc3f3d (branch code mounted over the image's), container started 14:33:02 UTC
(`docker inspect`; the run's own start line says 14:33:08.9), a fresh
container so it read HIMALAYAS_API_KEY (`"keyed": true` in the log). Before it:
`make backup` (`backups/jobmatch-20261202T140848Z.dump`). The worker was not running
(`docker ps -a`: `jobmatch-worker-1` Exited (255) since 2026-11-29).

## Himalayas, before and after

| | 2026-11-28 (unkeyed) | 2026-12-02 (keyed) |
|---|---:|---:|
| pages (search requests answered 200) | 347 | 387 |
| HTTP 429s | 15 | 0 |
| first to last search request | 10:34:09.7 - 10:50:01.0 = 15 min 51 s | 14:43:54.2 - 14:50:56.8 = 7 min 3 s |
| sweep complete (reached the empty page) | yes, inferred (no `complete` field then; 6,909 jobs fit in 346 pages of 20) | yes (`"complete": true`) |
| fetched | 6,909 | 7,705 |
| new / updated / unchanged | 418 / 277 / 6,214 | 1,388 / 4 / 6,313 |
| expired | 158 | 283 |
| peak RSS of the whole run | 1,066 MiB | 1,090 MiB |
| whole run (all sources, embed, dedup, BM25) | 2,229.2 s | 1,921.8 s |

Not a controlled comparison. The two runs differ in more than the key: this one came after
4 days without a successful ingest (likely most of the 1,388 new); the feed
grew (387 vs 347 pages); Himalayas' docs say "Responses served from our cache are free
and do not count" (https://himalayas.app/docs/remote-jobs-api, read 2026-12-02), so cache
state, which differs by day and hour, changes what is counted; and the keyed sweep starts
requests at least 1 s apart instead of pausing 1 s after each response. What can be said: with the key and
this pacing, one complete sweep of 387 pages ran with no 429 in 7 min 3 s (~0.92 requests
a second). Whether the key or the cache removed the 429s is not separable from one run.

## Every source, this run

`http_requests` and `http_429` are new per-source log fields (this branch).

| source | status | boards ok / failed | fetched | new | updated | unchanged | expired | requests | 429s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| greenhouse | succeeded | 71 / 0 | 10,185 | 355 | 240 | 9,590 | 222 | 71 | 0 |
| lever | partial | 13 / 1 | 557 | 26 | 18 | 513 | 6 | 16 | 0 |
| ashby | partial | 59 / 2 | 4,737 | 116 | 405 | 4,216 | 77 | 61 | 0 |
| smartrecruiters | succeeded | 7 / 0 | 172 | 12 | 0 | 160 | 7 | 180 | 0 |
| workable | skipped (no boards) | | | | | | | 0 | 0 |
| recruitee | skipped (no boards) | | | | | | | 0 | 0 |
| remotive | succeeded | 1 / 0 | 16 | 0 | 0 | 16 | 1 | 1 | 0 |
| himalayas | succeeded | 1 / 0 | 7,705 | 1,388 | 4 | 6,313 | 283 | 387 | 0 |
| adzuna | succeeded | 1 / 0 | 1,486 | 187 | 0 | 1,299 | 0 | 30 | 0 |

Embedded 2,948; duplicates: content hash 198, cross-source 183, near-duplicate text 758.

Board failures (`ingest_runs.failures`): lever `palantir` (ReadTimeout); ashby `cursor`
and `bio` (HTTP 404). `bio` was still fetched although removed from
companies_discovered.yaml: `sync_companies` returned every company with a board token in
the table, not only configured ones. Fixed in code after this run (removed boards are
not fetched and their jobs expire on the next run of the source; not yet exercised by a
run; 11 `bio` jobs were live, query below). `cursor` is configured and newly
404: 87 live jobs (query below) that cannot expire while its fetch fails (see backlog).

The interrupted run 5b4005eb (2026-11-28) was marked `failed` ("interrupted: the run
stopped without recording completion") by this run's startup step.

## Frozen eval snapshot, before and after

Fingerprint (read-only): sha256 of every file under `eval/snapshots/2026-11-25/`; in
`jobmatch_eval_2026_11_25` and `jobmatch_eval_reduced`, the manifest's corpus fingerprint
recomputed in SQL (`sha256` of `id|content_hash|embedded_hash` per non-expired,
non-duplicate job, ordered by id), `md5` over every `jobs` row, and the `ingest_runs` count:

```sql
select encode(sha256(convert_to(string_agg(id::text || '|' || content_hash || '|' ||
  coalesce(embedded_hash, ''), E'
' order by id), 'UTF8')), 'hex')
  from jobs where status != 'expired' and duplicate_of is null;
select count(*), md5(string_agg(md5(j::text), '' order by j.id)) from jobs j;
select count(*) from ingest_runs;
```

Files: `find eval/snapshots/2026-11-25 -type f | sort | xargs sha256sum | sha256sum`.
Identical before (taken twice, ~14:05 and ~14:31 UTC) and after the run (~15:10 UTC):

```
files: 983229882036de56168712078e7121cefba7dec20c4b3c5feb8bd2019fce5d25 (13 files)
jobmatch_eval_2026_11_25: corpus_sha256 34e6a00eb3e9de591b4761ed5961d503bb2db5b0320e89e87832d3507bb324c7
jobmatch_eval_2026_11_25: jobs 26108 rows_md5 53c0f9c2cb14b35e641c6bd761eebf6c
jobmatch_eval_2026_11_25: ingest_runs 48
jobmatch_eval_reduced: corpus_sha256 c9527521c7a892337c5cce738cfe2b032cbf48218f680fb27558eac28f47c2eb
jobmatch_eval_reduced: jobs 4014 rows_md5 ea005df1f7b9be190c3522c145ef8683
jobmatch_eval_reduced: ingest_runs 0
```

The corpus hash equals `corpus_sha256` in `eval/snapshots/2026-11-25/manifest.json`.

## Recompute

```powershell
docker logs jm-ingest-2026-12-02 | Select-String '"source ingested"|"ingest run finished"'
docker logs jm-ingest-2026-12-02 | Select-String 'himalayas.app/jobs/api/search' | Measure-Object
```

## Log excerpt

```
{"ts": "2026-12-02T14:33:08.863+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "ingest run started", "request_id": null, "run_id": "cdd8f1f4-253a-419f-a6e1-96874b592883", "sources": ["greenhouse", "lever", "ashby", "smartrecruiters", "workable", "recruitee", "remotive", "himalayas", "adzuna"]}
{"ts": "2026-12-02T14:39:58.653+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "greenhouse", "status": "running", "boards_ok": 71, "boards_failed": 0, "fetched": 10185, "new": 355, "updated": 240, "unchanged": 9590, "expired": 222, "skipped": 0, "complete": true, "http_requests": 71, "http_429": 0, "peak_rss_mib": 625}
{"ts": "2026-12-02T14:40:49.665+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "lever", "status": "running", "boards_ok": 13, "boards_failed": 1, "fetched": 557, "new": 26, "updated": 18, "unchanged": 513, "expired": 6, "skipped": 0, "complete": true, "http_requests": 16, "http_429": 0, "peak_rss_mib": 625}
{"ts": "2026-12-02T14:43:26.569+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "ashby", "status": "running", "boards_ok": 59, "boards_failed": 2, "fetched": 4737, "new": 116, "updated": 405, "unchanged": 4216, "expired": 77, "skipped": 0, "complete": true, "http_requests": 61, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:43:52.568+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "smartrecruiters", "status": "running", "boards_ok": 7, "boards_failed": 0, "fetched": 172, "new": 12, "updated": 0, "unchanged": 160, "expired": 7, "skipped": 0, "complete": true, "http_requests": 180, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:43:52.576+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "workable", "status": "skipped", "boards_ok": 0, "boards_failed": 0, "fetched": 0, "new": 0, "updated": 0, "unchanged": 0, "expired": 0, "skipped": 0, "complete": true, "http_requests": 0, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:43:52.604+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "recruitee", "status": "skipped", "boards_ok": 0, "boards_failed": 0, "fetched": 0, "new": 0, "updated": 0, "unchanged": 0, "expired": 0, "skipped": 0, "complete": true, "http_requests": 0, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:43:53.286+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "remotive", "status": "running", "boards_ok": 1, "boards_failed": 0, "fetched": 16, "new": 0, "updated": 0, "unchanged": 16, "expired": 1, "skipped": 0, "complete": true, "http_requests": 1, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:43:53.292+00:00", "level": "INFO", "logger": "app.ingest.sources.himalayas", "msg": "himalayas: sweep started", "request_id": null, "keyed": true}
{"ts": "2026-12-02T14:53:57.365+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "himalayas", "status": "running", "boards_ok": 1, "boards_failed": 0, "fetched": 7705, "new": 1388, "updated": 4, "unchanged": 6313, "expired": 283, "skipped": 0, "complete": true, "http_requests": 387, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T14:55:53.787+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "source ingested", "request_id": null, "source": "adzuna", "status": "running", "boards_ok": 1, "boards_failed": 0, "fetched": 1486, "new": 187, "updated": 0, "unchanged": 1299, "expired": 0, "skipped": 0, "complete": true, "http_requests": 30, "http_429": 0, "peak_rss_mib": 681}
{"ts": "2026-12-02T15:05:10.697+00:00", "level": "INFO", "logger": "app.ingest.runner", "msg": "ingest run finished", "request_id": null, "run_id": "cdd8f1f4-253a-419f-a6e1-96874b592883", "seconds": 1921.8, "stale": 0, "embedded": 2948, "duplicates": {"content_hash": 198, "cross_source": 183, "near_duplicate_text": 758, "text_buckets_skipped": 0}, "statuses": {"greenhouse": "succeeded", "lever": "partial", "ashby": "partial", "smartrecruiters": "succeeded", "workable": "skipped", "recruitee": "skipped", "remotive": "succeeded", "himalayas": "succeeded", "adzuna": "succeeded"}, "errors": [], "peak_rss_mib": 1090}
```

Himalayas search requests by status, then the first and last:
```
    387 HTTP/1.1 200 OK
{"ts": "2026-12-02T14:43:54.211+00:00", "level": "INFO", "logger": "httpx", "msg": "HTTP Request: GET https://himalayas.app/jobs/api/search?country=IN&page=1 \"HTTP/1.1 200 OK\"", "request_id": null}
{"ts": "2026-12-02T14:50:56.812+00:00", "level": "INFO", "logger": "httpx", "msg": "HTTP Request: GET https://himalayas.app/jobs/api/search?country=IN&page=387 \"HTTP/1.1 200 OK\"", "request_id": null}
```

Non-200 board responses in the run:
```
{"ts": "2026-12-02T14:40:50.301+00:00", "level": "INFO", "logger": "httpx", "msg": "HTTP Request: GET https://api.ashbyhq.com/posting-api/job-board/cursor?includeCompensation=true \"HTTP/1.1 404 Not Found\"", "request_id": null}
{"ts": "2026-12-02T14:40:53.306+00:00", "level": "INFO", "logger": "httpx", "msg": "HTTP Request: GET https://api.ashbyhq.com/posting-api/job-board/bio?includeCompensation=true \"HTTP/1.1 404 Not Found\"", "request_id": null}
```

Database, after the run (`docker exec -i jobmatch-db-1 psql -U jobmatch -d jobmatch -At`):
```sql
select source, status, failures::text from ingest_runs
 where run_id = 'cdd8f1f4-253a-419f-a6e1-96874b592883' and failures::text <> '[]';
select id, status, error from ingest_runs where id::text like '5b4005eb%';
select c.board_token, j.status, count(*) from companies c join jobs j on j.company_id = c.id
 where c.ats = 'ashby' and c.board_token in ('bio', 'cursor') group by 1, 2 order by 1, 2;
```
```
lever|partial|[{"board": "palantir", "error": "request failed: ReadTimeout"}]
ashby|partial|[{"board": "cursor", "error": "board not found (HTTP 404)"}, {"board": "bio", "error": "board not found (HTTP 404)"}]
5b4005eb-9951-497e-b2d9-5f1797354c57|failed|interrupted: the run stopped without recording completion
bio|live|11
cursor|expired|13
cursor|live|87
```
