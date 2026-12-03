# Eligibility dry run, 2026-12-03 (branch eligibility-fixes)

Read-only. `docs/bench/eligibility_dryrun.py` rebuilds every non-expired job's posting
from its stored columns and computes eligibility; run once with `main`'s code (the image)
and once with the branch's code, then compared with `docs/bench/eligibility_dryrun_compare.py`.

Commands (Git Bash; worker container, since api was stopped to free RAM):

```
docker cp backend/app jobmatch-worker-1:/tmp/newapp/app   # a fresh folder each run
docker cp docs/bench/eligibility_dryrun.py jobmatch-worker-1:/tmp/elig_dryrun.py
docker exec -w /app -e PYTHONPATH=/app jobmatch-worker-1 python /tmp/elig_dryrun.py /tmp/old.jsonl
docker exec -w /tmp/newapp -e PYTHONPATH=/tmp/newapp jobmatch-worker-1 python /tmp/elig_dryrun.py /tmp/new.jsonl
docker cp jobmatch-worker-1:/tmp/old.jsonl <dir>/old.jsonl; docker cp jobmatch-worker-1:/tmp/new.jsonl <dir>/new.jsonl
python docs/bench/eligibility_dryrun_compare.py <dir>
```

Code compared: `main` 50b98ef (image; `eligibility.py` checked identical) against the
branch after the review fixes (the PR's head). Earlier runs on commits 8a7632f and
85784c2 gave the same 17 changes. "Reconstruction mismatches" are jobs where `main`'s code on the rebuilt
posting does not reproduce the stored values: all 903 are Greenhouse jobs decided by the
offices field, whose text is not stored; they are excluded and left to the next ingest.
Examples are a seeded shuffle (seed 0), at most 10 per group; country lists are cut to 6.

## Output

```
jobs 25954 canonical 24945
reconstruction mismatches (old code vs stored scope+countries): 903
   ['listed', ['US'], 'location:greenhouse.offices:country'] ['unknown', [], 'none'] na
   ['listed', ['US'], 'location:greenhouse.offices:us_state'] ['unknown', [], 'none'] USCA
   ['listed', ['SG'], 'location:greenhouse.offices:country'] ['unknown', [], 'none'] Hybrid
   ['listed', ['US'], 'location:greenhouse.offices:us_state'] ['unknown', [], 'none'] USCA
   ['listed', ['US'], 'location:greenhouse.offices:city'] ['unknown', [], 'none'] Distributed; Hybrid
not reconstructible, excluded: 903 [('greenhouse.offices', 903)]
scope/countries change: 17 canonical: 17
India eligibility transitions (all non-expired): {('eligible', 'ineligible'): 9, ('unknown', 'ineligible'): 4}
India eligibility transitions (canonical): {('eligible', 'ineligible'): 9, ('unknown', 'ineligible'): 4}
rule transitions:
   ('description:worldwide', 'title:region') 5
   ('location:country', 'location:country') 4
   ('description:worldwide', 'title:country') 2
   ('none:none', 'title:country') 2
   ('none:none', 'title:city') 1
   ('none:none', 'location:country') 1
   ('description:worldwide', 'location:region') 1
   ('description:worldwide', 'location:country') 1

== LOSE India-eligible: 9
- Camunda | Senior Sales Engineer - Benelux | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['BE', 'LU', 'NL'] title:region
- Camunda | Manager, ADR - EMEA | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['AE', 'AT', 'BE', 'BG', 'CH', 'CY'] title:region
- Camunda | Senior Sales Engineer - UK | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['GB'] title:country
- Postscript | Business Development Representative | loc='Remote, Anywhere in North America'
    worldwide [] description:worldwide  ->  listed ['CA', 'MX', 'US'] location:greenhouse.location:region
- Clipboard | Client Support Specialist (Workplaces - B2B) | loc='Remote (Jamaica)'
    worldwide [] description:worldwide  ->  listed ['JM'] location:ashby.location:country
- Camunda | Account Development Representative I - North America | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['CA', 'MX', 'US'] title:region
- Camunda | Senior Sales Engineer - UK | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['GB'] title:country
- Roblox | Developer Engagement Representative - LATAM (Part-Time Contract) | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['AR', 'BR', 'CL', 'CO', 'CR', 'MX'] title:region
- Camunda | Senior Sales Engineer - North America | loc='Remote'
    worldwide [] description:worldwide  ->  listed ['CA', 'MX', 'US'] title:region

== GAIN India-eligible: 0

== other India change (ineligible<->unknown): 4
- Stripe | Solutions Architect, Enterprise, UK | loc='N/A'
    unknown [] none  ->  listed ['GB'] title:country
- Coderabbit | Account Executive, Enterprise - Miami | loc='remote'
    unknown [] none  ->  listed ['US'] title:city
- Clipboard | Onboarding Expert | loc='Remote (Jamaica)'
    unknown [] none  ->  listed ['JM'] location:ashby.location:country
- Stripe | Solutions Architect, Platforms, UK | loc='LOCATION'
    unknown [] none  ->  listed ['GB'] title:country

== no India change: 4
- 5CA | Japanese / English Gaming Support Agent | loc='Remote - Bosnia and Herzegovina; Remote - Japan; Remote - Malaysia; Re'
    listed ['JP', 'MA', 'MY', 'PH', 'RS', 'TR'] location:greenhouse.location:country  ->  listed ['BA', 'JP', 'MA', 'MY', 'PH', 'RS'] location:greenhouse.location:country
- 5CA | English Gaming Support Agent - EMEA | loc='Remote - Albania; Remote - Algeria; Remote - Kazakhstan; Remote - Koso'
    listed ['KZ', 'NG'] location:greenhouse.location:country  ->  listed ['KZ', 'NG', 'UZ'] location:greenhouse.location:country
- 5CA | 日本 / 英語 ゲームサポートエージェント | loc='Remote - Bosnia and Herzegovina; Remote - Japan; Remote - Malaysia; Re'
    listed ['JP', 'MA', 'MY', 'PH', 'RS', 'TR'] location:greenhouse.location:country  ->  listed ['BA', 'JP', 'MA', 'MY', 'PH', 'RS'] location:greenhouse.location:country
- 5CA | English Gaming Support Agent - LATAM | loc='Remote - Argentina; Remote - Colombia; Remote - Costa Rica; Remote - E'
    listed ['AR', 'CO', 'CR', 'PE', 'SV'] location:greenhouse.location:country  ->  listed ['AR', 'CO', 'CR', 'GT', 'HN', 'NI'] location:greenhouse.location:country
```
