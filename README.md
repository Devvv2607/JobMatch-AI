# JobMatch AI

**A daily short-list of jobs that fit you, each with why it matches and what you're missing.**
JobMatch pulls live postings from official job APIs (company ATS boards such as
Greenhouse, Lever and Ashby, plus the Himalayas, Remotive and Adzuna feeds). It works out
who can legally take each job from India. Hybrid search and a cross-encoder rank the
pool against your profile. Every match comes with reasons and gaps computed from
structured fields, and jobs your dealbreakers excluded are listed with the rule that
excluded them. It is built for job seekers in India, runs on free tools only, and has an
offline evaluation harness that measures each ranking stage.

| Today's matches: reasons and gaps per job | Ruled out, with the rule |
|---|---|
| ![Today's matches: two job cards, each with "why it matches" and "gaps"](docs/images/matches.png) | ![Ruled out today: seven jobs, each with the dealbreaker it breaks](docs/images/ruled-out.png) |
| **Onboarding: skills from a canonical taxonomy** | **Dealbreakers: strict or "couldn't check"** |
| ![Onboarding step 2: skill chips with autocomplete](docs/images/onboarding-skills.png) | ![Onboarding step 4: work country, places, minimum salary in LPA](docs/images/onboarding-dealbreakers.png) |

<sub>Screenshots are from Phase 5a and show made-up test postings and a fictional profile.</sub>

## Architecture

```mermaid
flowchart LR
  subgraph Sources["Official job APIs"]
    ATS["Company ATS boards<br/>Greenhouse · Lever · Ashby<br/>SmartRecruiters · Workable · Recruitee"]
    Feeds["Himalayas · Remotive · Adzuna (IN)"]
  end

  subgraph Ingest["Ingest: arq worker, daily 03:00 IST"]
    Norm["Normalise<br/>HTML→text, salary→USD,<br/>skills, level"]
    Elig["Work eligibility<br/>(rules, no LLM)"]
    Strip["Boilerplate stripping"]
    Emb["Embed changed jobs<br/>bge-small, ONNX"]
    Dedup["Dedup<br/>hash · cross-source · near-duplicate"]
  end

  subgraph Index["Indexes"]
    PG[("Postgres 16 + pgvector<br/>jobs, HNSW")]
    BM25[("BM25 index<br/>(bm25s)")]
  end

  subgraph Search["Search (FastAPI)"]
    Filter["Dealbreakers<br/>as SQL"]
    Hybrid["BM25 ∥ vector<br/>→ RRF (k=60)"]
    Rerank["Cross-encoder rerank<br/>10@128 interactive"]
    Rescore["Personalised re-score"]
    Explain["Explanation<br/>reasons · gaps · ruled out"]
  end

  LLM["Optional one-line summary<br/>Groq (personal data never to Gemini)"]
  UI["Next.js app"]

  ATS --> Norm
  Feeds --> Norm
  Norm --> Elig --> Strip --> Emb --> Dedup
  Dedup --> PG
  Dedup -->|"rebuilt after each ingest"| BM25
  Filter --> Hybrid --> Rescore --> Rerank --> Explain
  PG --> Filter
  BM25 --> Hybrid
  Explain --> LLM
  Explain -->|"/api/v1"| UI
```

The design, data flow, failure modes and scaling notes are in
**[docs/system-design.md](docs/system-design.md)**.

## Results

Measured by the Phase 4 offline evaluation. Every relevance number is **LLM-judged
(Gemini)**; there are no human relevance labels. All numbers are **query mode** (a typed
search, as in interactive search), NDCG@10 over **25 fictional profiles** on one frozen
snapshot of **23,705 searchable jobs**, with 95% bootstrap CIs over profiles. Source:
[docs/claims.md](docs/claims.md) and [eval/report.md](eval/report.md), from
`eval/reports/2026-11-28-5c5e788.md` (`make eval-final`, commit 5c5e788).

| Result | Number |
|---|---|
| Full pipeline vs keyword search (BM25) | NDCG@10 **0.462 → 0.575**, paired difference **+0.112 [+0.053, +0.172]**, p=0.002 (about 24% relative) |
| Hybrid retrieval (BM25 + vector, RRF) vs keyword | 0.462 → 0.556, **+0.094 [+0.047, +0.144]**; holds under all three LLM judges and their majority |
| Agreement between three LLM judges (Gemini, Groq gpt-oss-120b, Claude) | weighted kappa **0.72–0.79** on 120 blind pairs (agreement between LLM judges, not with people) |
| Interactive rerank setting, chosen by a pre-registered rule | 10 candidates @128 tokens, **331 ms p95** per search ([docs/bench/search-2026-11-24.md](docs/bench/search-2026-11-24.md), one search at a time, 11,531-job pool, one laptop); misses the 300 ms target |
| Relevance judgments | 1,000 LLM-judged pairs; every compared variant's top 10 fully judged |

What did **not** work, stated as plainly: in query mode the personalised re-score is not
shown to help (NDCG@10 −0.040 [−0.100, +0.013], no clear difference). In profile mode
(no typed search, as in the daily digest) no stage is shown better than keyword search.
The full list is in [docs/claims.md](docs/claims.md) under "Claims we will not make".

## How it's built

- **An evaluation harness, not a demo.** A frozen corpus snapshot, 25 fictional
  profiles, pooled pairs graded by three LLM judges from different model families, paired
  bootstrap CIs, and a pre-registered rule for choosing the rerank setting. The judges
  also caught a bug in the judge input (descriptions truncated in 764 of 1,000 pairs);
  it was fixed and the affected pairs re-judged ([eval/report.md](eval/report.md) §4).
- **A CI quality gate.** Every PR re-runs query-mode search with the real models on a
  committed 4,014-job reduced corpus and fails if NDCG@10 drops by more than 0.02
  ([eval/gate/baseline.json](eval/gate/baseline.json)). CI also runs lint, types, tests,
  dependency audits and Docker image builds.
- **Decisions are written down.** ADRs for
  [LLM data routing](docs/decisions/0001-llm-data-routing.md),
  [same-site API via a Next.js rewrite](docs/decisions/0002-same-site-api-via-nextjs-rewrite.md)
  and [rerank profiles](docs/decisions/0003-rerank-profiles.md). There is also an
  append-only, one-line-per-decision [log](docs/decisions/log.md).
- **Privacy by design** ([docs/privacy.md](docs/privacy.md)):
  - Stored profiles and saved/hidden jobs are encrypted with AES-256-GCM, bound to their
    user and row. No profile field is stored in plain text.
  - Every LLM call declares `personal` or `public`. Personal data goes only to Groq or a
    local Ollama, never Gemini. The policy is enforced in code and tested.
  - "Delete my data", "Delete my account", and deletion after 12 months of inactivity.
- **Honest claims.** Numbers in docs follow [docs/claims.md](docs/claims.md)'s rules, and
  a claims-checker agent audits them before a PR.

## Run it locally

Needs Docker Desktop (or Docker Engine with Compose v2). From the repo root:

```sh
docker compose up -d --build                                    # the stack; runs migrations
docker compose run --rm ingest python -m app.ingest.cli run     # first ingest (or: make ingest)
```

A full first ingest fetches every source and embeds every job on CPU, so it takes a while.
For example, a full run on 2026-12-02 took 1,921.8 s with 2,948 jobs to embed
([docs/bench/ingest-full-sweep-2026-12-02.md](docs/bench/ingest-full-sweep-2026-12-02.md)).
After that the worker re-ingests daily at 03:00 India time.

| Service | URL |
|---|---|
| App | <http://localhost:3000> |
| API docs (OpenAPI) | <http://localhost:8000/docs> |
| Prometheus | <http://localhost:9090> |
| Grafana (admin / admin) | <http://localhost:3001>, dashboard "JobMatch API" |

No `.env` is needed to start: every setting has a development default in
`docker-compose.yml`. Copy `.env.example` to `.env` to set:

- `PROFILE_ENCRYPTION_KEY` to save profiles to an account. Without it, saving answers 503
  and nothing is stored; see [docs/privacy.md](docs/privacy.md) for how to generate one.
- `GROQ_API_KEY` for the optional one-line match summary.
- `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` and `HIMALAYAS_API_KEY` (optional) for those sources.

Tests, lint and types: `make test`, `make lint`, `make typecheck`, `make fe-check`;
the eval gate: `make eval`. On Windows, `make` is `winget install ezwinports.make`.

<details>
<summary>All make targets and the command each one runs</summary>

| make | Command |
|---|---|
| `make up` | `docker compose up -d --build` |
| `make ps` | `docker compose ps -a` |
| `make logs` | `docker compose logs -f api worker` |
| `make test` | fast backend tests (not `slow`), 4 in parallel, on the working tree mounted into the api image; the tree's hash is checked in the container |
| `make test-all` | every backend test with coverage, as CI |
| `make lint` / `make typecheck` | ruff (check and format) / mypy, in the api image |
| `make fe-check` | `npm --prefix frontend run lint && npm --prefix frontend run typecheck && npm --prefix frontend run build` |
| `make migrate` | `docker compose run --rm migrate` |
| `make openapi` | export the OpenAPI schema and regenerate the frontend's API types |
| `make ingest` | `docker compose run --rm ingest python -m app.ingest.cli run` |
| `make ingest-embed` | `docker compose run --rm ingest python -m app.ingest.cli embed` |
| `make ingest-report` | `docker compose run --rm --no-deps ingest python -m app.ingest.cli report --country IN` |
| `make check-boards` | `docker compose run --rm --no-deps ingest python -m app.ingest.cli check-boards` |
| `make bm25` | `docker compose run --rm ingest python -m app.ingest.cli bm25` |
| `make bench-search` | search latency per stage, into `docs/bench/` |
| `make discover SOURCE=yc` | find new ATS boards (`yc`, `elevation`, `commoncrawl`) |
| `make eval` | the CI regression gate (reduced corpus, NDCG@10); `make eval FULL=1` for the full report |
| `make backup` / `make backup-check` | `pg_dump` into `backups/` (gitignored) / restore the newest into a scratch database and compare row counts |
| `make down` / `make reset` | `docker compose down` / `docker compose down -v` (**deletes all data**) |

The exact command for every target is in the [Makefile](Makefile). Tests use a separate
`jobmatch_test` database and Redis db 15, and no test calls a real LLM or the network.

</details>

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 + psycopg 3, Alembic, Pydantic |
| Data | Postgres 16 + pgvector (HNSW), Redis (arq queue, rate limits, locks) |
| Retrieval | bm25s, `bge-small-en-v1.5` embeddings and a MiniLM-L-6 cross-encoder, both ONNX on onnxruntime (CPU, no PyTorch at runtime) |
| LLMs | Groq (`openai/gpt-oss-20b` for match summaries), Gemini and Groq as eval judges, Ollama as a local fallback |
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS, openapi-fetch with types generated from OpenAPI; Vitest + axe-core tests |
| Ops | Docker Compose, Prometheus + Grafana, JSON logs with request ids, GitHub Actions |

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Foundation: auth, LLM client with data routing, observability, CI | Done (#1) |
| 2, 2b | Ingestion; more official sources, discovery, cross-source dedup, salary parsing | Done (#2, #5) |
| 3, 3b | Retrieval: search, dealbreakers, rerank, explanations; fp32 embedder, daily ingest | Done (#3, #4) |
| 4 | Offline evaluation, ADR 0003 result, CI eval gate | Done (#6) |
| 5a | Daily matches UI, onboarding and profile (on test data) | Done (#10) |
| 5c-1 | Accounts, encrypted server-side profile, deletion | Done (#16) |
| 5c-2 | Resume upload and parsing into the profile | In progress |
| 5b | Ranking changes, each measured with the Phase 4 harness | Not started |
| 6 | Resume tailoring with a claim verifier | Not started |
| 7 | Career agent (fixed-route router, tools, memory) | Not started |
| 8 | Mock interview with voice | Not started |
| 9 | Tracker, readiness, System page, alerts | Not started |
| 10 | Production Compose and zero-cost deploy | Not started |

Plan and briefs: [PLAN.md](PLAN.md), [docs/briefs/](docs/briefs/).

## Known limitations

- Single node, one laptop: every latency number comes from that machine
  ([docs/system-design.md](docs/system-design.md#scaling-notes)).
- The chosen interactive rerank setting misses the 300 ms p95 target (331 ms). Faster
  rerankers are the next candidates ([ADR 0003](docs/decisions/0003-rerank-profiles.md)).
- Relevance is LLM-judged only. 25 fictional profiles and one snapshot are a small
  sample ([eval/report.md](eval/report.md) §11).
- Eligibility rules cover English phrasing only. A location that names no place
  ("Remote") stays unknown unless another field or the description decides it.
- Sources that prohibit automated access (LinkedIn, Indeed, Naukri and others) are not
  used: [docs/out-of-scope.md](docs/out-of-scope.md).
