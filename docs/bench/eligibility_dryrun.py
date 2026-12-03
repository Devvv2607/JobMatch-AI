"""Read-only: recompute eligibility for every non-expired job from its stored fields.
Run once with the image's code (old) and once with the branch's code (new) on PYTHONPATH."""

import asyncio
import json
import sys

from app.core.db import SessionLocal
from app.ingest.eligibility import work_location
from app.ingest.types import RawPosting
from sqlalchemy import text

STRUCT_PREFIX = ("location:", "description:", "none", "title:")
Q = text("""SELECT j.id::text, j.source, j.title, j.location, j.remote_policy, j.eligibility_scope,
 j.work_countries, j.eligibility_source, j.description, j.duplicate_of IS NULL AS canonical,
 c.name AS company FROM jobs j JOIN companies c ON c.id = j.company_id
 WHERE j.status != 'expired'""")


async def main(out):
    n = 0
    with open(out, "w") as f:  # noqa: ASYNC230 (a one-off script; the file is local)
        async with SessionLocal() as s:
            res = await s.stream(Q)
            async for r in res:
                src = r.eligibility_source
                structured = not src.startswith(STRUCT_PREFIX)
                offices = "greenhouse.offices" in src
                locs = [] if (offices or not r.location) else r.location.split(" | ")
                restr = r.location if (offices or r.source == "remotive") and r.location else None
                p = RawPosting(
                    source=r.source,
                    source_id=r.id,
                    company_name=r.company,
                    title=r.title,
                    source_url="",
                    description_html="",
                    locations=locs,
                    structured_countries=list(r.work_countries) if structured else [],
                    structured_country_field=src if structured else None,
                    workplace=r.remote_policy
                    if r.remote_policy in ("remote", "hybrid", "onsite")
                    else None,
                    location_restriction=restr,
                )
                w = work_location(p, r.description)
                f.write(
                    json.dumps(
                        dict(
                            id=r.id,
                            canonical=r.canonical,
                            company=r.company,
                            title=r.title,
                            location=r.location[:200],
                            stored=[r.eligibility_scope, sorted(r.work_countries), src],
                            got=[w.scope, sorted(w.countries), w.source],
                            india=w.eligibility_for("IN"),
                        )
                    )
                    + "\n"
                )
                n += 1
    print(out, n)


asyncio.run(main(sys.argv[1]))
