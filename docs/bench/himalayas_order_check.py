"""Read-only walk of Himalayas search pages (docs/bench/himalayas-order-2026-12-02.md).

    python docs/bench/himalayas_order_check.py OUT_DIR [--pages 70] [--sort recent]

Fetches pages 1..N at about one request a second, unkeyed, honouring Retry-After, saves
each page's JSON to OUT_DIR/<page>.json (public job data: keep it out of the repo) and
prints per page: jobs, CF-Cache-Status, Age, newest and oldest pubDate (page 1's two
pinned jobs excluded). Then `OUT_DIR/feed.txt` holds "page|guid|pubDate" lines for the
SQL join in the bench note (`\\copy f from 'feed.txt' with (delimiter '|')`).
Standard library only.
"""

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

URL = "https://himalayas.app/jobs/api/search?country=IN&page={page}{sort}"


def fmt(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%m-%d %H:%M")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--pages", type=int, default=70)
    parser.add_argument("--sort", default="recent", help="'' for the default order")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    sort = f"&sort={args.sort}" if args.sort else ""
    rate_limited, started = 0, time.time()
    rows: list[str] = []
    for page in range(1, args.pages + 1):
        for attempt in range(4):
            request = urllib.request.Request(  # noqa: S310  (fixed https URL)
                URL.format(page=page, sort=sort), headers={"User-Agent": "jobmatch-dev-check"}
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                    body, headers = response.read(), dict(response.headers)
                break
            except urllib.error.HTTPError as exc:
                if exc.code != 429:
                    raise
                rate_limited += 1
                wait = float(exc.headers.get("retry-after") or 10 * (attempt + 1))
                print(f"429 on page {page}, retry-after {wait:g}", flush=True)
                time.sleep(min(wait, 60))
        else:
            raise SystemExit(f"page {page}: still rate-limited")
        (args.out / f"{page}.json").write_bytes(body)
        jobs = json.loads(body)["jobs"]
        if not jobs:
            print(f"{page}: empty")
            break
        pubs = [j["pubDate"] for j in (jobs[2:] if page == 1 else jobs)]
        print(
            page,
            len(jobs),
            headers.get("CF-Cache-Status"),
            headers.get("Age"),
            fmt(max(pubs)),
            fmt(min(pubs)),
            flush=True,
        )
        rows += [f"{page}|{j['guid'][-128:]}|{j['pubDate']}" for j in jobs]
        time.sleep(1)
    (args.out / "feed.txt").write_text("\n".join(rows) + "\n", encoding="utf-8", newline="\n")
    print(f"pages {page}, 429s {rate_limited}, seconds {time.time() - started:.1f}")


if __name__ == "__main__":
    main()
