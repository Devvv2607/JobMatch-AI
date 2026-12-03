# Cursor (Anysphere) board check, 2026-12-03 (read-only)

Why: Ashby board `cursor` returned HTTP 404 in ingest run `cdd8f1f4` (2026-12-02,
docs/bench/ingest-full-sweep-2026-12-02.md). The owner asked to find where Cursor's jobs
live now before changing the config. Checked 2026-12-02 ~18:45 UTC (00:15 IST 12-03) from
Git Bash with curl.

| Request | Result |
|---|---|
| `GET https://api.ashbyhq.com/posting-api/job-board/cursor` | 404 |
| same for `anysphere`, `Anysphere`, `cursor-ai` | 404 each |
| `GET https://jobs.ashbyhq.com/cursor`, `/anysphere` | 404 each |
| `GET https://boards-api.greenhouse.io/v1/boards/cursor/jobs`, `anysphere` | 404 each |
| `GET https://api.lever.co/v0/postings/cursor?mode=json`, `anysphere` | 404 each (`Document not found`) |
| `GET https://cursor.com/careers` | 200. Its server-rendered "Open roles" section says "No open positions at this time." |
| the page's 16 script files | no reference to ashbyhq, greenhouse, lever, workable or a jobs API |

The checks found no public board for Cursor.

Owner's decision (2026-12-03): keep the `companies.yaml` entry. The gone-board rule (HTTP 404
on 3 different days in a row, since 2026-12-03) expires its jobs. If the board comes back, the next fetch revives
them.

Caveat: the roles list could be filled in client-side by an endpoint that the scripts
don't name. Opening the page in a browser would rule that out.
