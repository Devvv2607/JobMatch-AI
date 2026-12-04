# JobMatch AI: system design

This is how the system works today (after Phase 5c-1), how it fails, and what would change
at higher load. Every number names its source file. The reasons behind the larger choices
are in the ADRs and the [decision log](decisions/log.md), linked where they apply.

Contents: [1. High-level design](#1-high-level-design) ·
[2. Ingest and dedup](#2-ingest-and-dedup) ·
[3. Retrieval and rerank](#3-retrieval-and-rerank) ·
[4. Evaluation and judges](#4-evaluation-and-judges) ·
[5. Accounts and encryption](#5-accounts-and-encryption) ·
[6. Failure modes and operations](#6-failure-modes-and-operations) ·
[7. Scaling notes](#7-scaling-notes) · [8. Key trade-offs](#8-key-trade-offs)

## 1. High-level design

### Components

| Component | What it is | Runs as |
|---|---|---|
| `frontend` | Next.js 16 app: onboarding, profile, daily matches, sign-in | Compose service, port 3000 |
| `api` | FastAPI: auth, profile, search, explanations, health, `/metrics` | Compose service, 3 uvicorn workers (`API_WORKERS`) |
| `worker` | arq worker: daily ingest, catch-up, backups, token purge, inactivity deletion | Compose service |
| `ingest` | The same image, used for manual and one-off runs (`make ingest`) | `docker compose run` |
| `migrate` | Alembic migrations; `api`, `worker` and `ingest` wait for it | one-shot |
| `db` | Postgres 16 + pgvector: jobs, embeddings (HNSW), users, encrypted profiles, LLM cache | Compose service, volume `pgdata` |
| `redis` | arq queue, rate limits and quotas, the ingest lock, BM25 index version, search response cache | Compose service, append-only file on volume `redisdata` |
| `prometheus`, `grafana` | Metrics and a provisioned dashboard | Compose services |

The models run inside the Python processes, on CPU, with onnxruntime: `bge-small-en-v1.5`
(384-dimensional embeddings) and the `ms-marco-MiniLM-L6-v2` cross-encoder, both fp32
ONNX exported at image build time. There is no PyTorch at runtime and no model server.

### Data flow

```mermaid
flowchart TB
  subgraph Offline["Offline: daily at 03:00 IST, or on catch-up"]
    direction LR
    S["Sources<br/>ATS boards + feeds"] --> F["Fetch<br/>(per source, per board)"]
    F --> N["Normalise + tag<br/>text, salary, skills,<br/>level, eligibility"]
    N --> U["Upsert by<br/>(source, source_id)"]
    U --> X["Misses → expiry<br/>45 d unchanged → stale"]
    X --> B["Strip company<br/>boilerplate"]
    B --> E["Embed jobs whose<br/>input hash changed"]
    E --> D["Dedup"]
    D --> I["Rebuild BM25,<br/>bump version in Redis"]
  end

  subgraph Online["Online: POST /api/v1/search"]
    direction LR
    P["Stored profile<br/>(decrypted per request)"] --> R["Dealbreakers → SQL<br/>+ ruled-out list"]
    R --> H["BM25 top 100 ∥<br/>pgvector top 100"]
    H --> RRF["RRF k=60"]
    RRF --> CE["Cross-encoder<br/>fused top 10 @ 128 tokens"]
    CE --> RS["Personalised re-score<br/>(includes the rerank score)"]
    RS --> EX["Explanation:<br/>reasons, gaps"]
    EX -.->|"separate call,<br/>50/user/day"| L["LLM one-line summary<br/>(Groq, personal)"]
  end

  I --> H
```

### Storage

| Store | Holds | Notes |
|---|---|---|
| Postgres `jobs` | one row per posting: normalised fields, `search_text`, `embedding vector(384)`, `content_hash`, `embedded_hash`, `status`, `duplicate_of`, `alternate_sources`, `eligibility_source` | Unique `(source, source_id)`; HNSW (cosine) on `embedding`; GIN on skills and work countries |
| Postgres `companies`, `ingest_runs` | configured boards; one row per source per run, with counts and per-board failures | `ingest_runs` feeds `GET /api/v1/jobs/freshness`, `/readyz` and the gone-board rule |
| Postgres user tables | `users`, `refresh_tokens`, `candidate_profiles`, `job_feedback`, `background_tasks` | Every user-owned table has a cascading `user_id`; profile and feedback data are ciphertext |
| Postgres `llm_cache` | LLM responses keyed by prompt version, model and input hash | No user id |
| Redis | queue, counters, lock, BM25 version, short-lived response cache | AOF persistence (Phase 3b) |
| Volume (BM25 dir) | the `bm25s` index files | Written atomically; the API hot-swaps on a version change |

## 2. Ingest and dedup

Code: `backend/app/ingest/` (`runner.py` is the whole run, in order).

**Sources.** Only official feeds and public endpoints:

- Company ATS boards: Greenhouse, Lever, Ashby, SmartRecruiters and Workable. A Recruitee
  adapter exists, but no Recruitee board is configured yet.
  The hand-picked boards are in `companies.yaml`; boards found by `make discover` are in
  `companies_discovered.yaml`. Discovery draws on Y Combinator companies (yc-oss),
  Elevation Capital's portfolio and the Common Crawl index, and a board is accepted only
  if it is live and at least 5% of its jobs, or at least 20, are open to a candidate in
  India (`MIN_INDIA_SHARE`, `MIN_INDIA_JOBS` in `discover.py`).
- Feeds: Himalayas, Remotive, and the Adzuna search API (India).

Sites whose terms prohibit automated access are not used
([out-of-scope.md](out-of-scope.md)). In the full run of 2026-12-02, Greenhouse was 71
boards and 10,185 postings fetched, and Himalayas 387 pages and 7,705 postings
([bench](bench/ingest-full-sweep-2026-12-02.md)).

**One run, in order:**

1. **Fetch** each source, each board independently. A failing board does not fail its
   source. A source finishes `succeeded`, `partial`, `failed` or `skipped`.
2. **Normalise and tag**, with no LLM:
   - HTML to text, level, and skills mapped to a canonical taxonomy with aliases
     (`skills.yaml`).
   - Salary: the original amount and currency are kept, plus annual USD from a dated ECB
     rate table. Indian formats (LPA, lakh, crore, ₹) are understood. Ambiguous text is
     refused with a reason, never guessed.
   - **Work eligibility** has three states (eligible, ineligible, unknown). It comes from
     structured ATS fields first, then location fields, then description rules. Each job
     records which rule decided it (`eligibility_source`).
3. **Upsert** on `(source, source_id)`, comparing content hashes to tell new, updated and
   unchanged postings apart.
4. **Expire and age.** A posting missing from 2 consecutive successful fetches of its
   board expires (Adzuna, a search API, expires postings by days unseen instead). One unchanged for 45 days is `stale`. Only complete fetches count
   misses (see §6).
5. **Strip boilerplate.** Paragraphs found in 30% or more of a company's distinct
   descriptions (about-us, benefits, EEO text) are removed, for companies with at least 5.
   The result is `search_text`.
6. **Embed** a "job card" (title, level, skills, location, then `search_text`, cut at 512
   tokens). Only jobs whose input hash changed are embedded. The hash includes the recipe
   version and the model variant, so changing either re-embeds every job.
7. **Dedup**, in three passes:
   - Exact content hash.
   - Cross-source: an Adzuna snippet of a company's own ATS posting.
   - Near-duplicate text: the same company, title and eligibility, with word-set overlap
     of at least 0.9 (0.97 within one source and location, where a near-copy is usually
     a second opening).

   The company's own ATS posting is kept. The others point to it (`duplicate_of`) and are
   listed on it as "also posted in X". The 2026-12-02 run marked 198 hash, 183
   cross-source and 758 near-duplicate-text duplicates
   ([bench](bench/ingest-full-sweep-2026-12-02.md)).
8. **Rebuild BM25** over exactly the pool a search starts from (after dedup), and bump
   its version key in Redis.

## 3. Retrieval and rerank

Code: `backend/app/retrieval/`, `backend/app/ml/`. Settings: `app/core/config.py`.

1. **Dealbreakers as SQL.** Each dealbreaker (work country, places, workplace, minimum
   salary, posting age, companies to avoid, no staffing agencies, and so on) is a typed
   rule that compiles to a SQL predicate.
   - The same rule labels the rows it excludes, so the ruled-out list cannot disagree with
     the filter.
   - When a posting does not say (no salary, no location), the job is kept and marked
     "couldn't check", unless the user made that rule strict.
2. **Candidates.** BM25 (bm25s, masked to the allowed ids) and pgvector HNSW with an
   iterative index scan under the same `WHERE`, top 100 each.
3. **Fusion.** Reciprocal rank fusion, k = 60.
4. **Cross-encoder rerank** of the fused head, as a cascade: jobs past the head follow in
   fused order. There are two profiles ([ADR 0003](decisions/0003-rerank-profiles.md)):
   - `interactive`: top 10 at 128 tokens a pair, used by `POST /search`.
   - `digest`: top 30 at 256, reserved for an offline daily list. No worker job builds
     that list yet; the matches screen calls search with the stored profile.
5. **Personalised re-score**: a weighted score of the rerank logit (weight 0.6,
   `search_weight_rerank`), skills, experience and preferences orders the final list.
6. **Explanation** from structured fields only: matched and missing skills, years against
   the level, preference matches, and the ruled-out rules.
   - `POST /search/explanation` adds one LLM sentence (Groq `openai/gpt-oss-20b`,
     `data_class="personal"`), 50 per user per day.
   - The sentence is withheld if it names a skill that is not in the explanation object.

**Latency.** Interactive, one search at a time: p50 292 ms, p95 331 ms on an 11,531-job
pool, of which the rerank stage is 234 / 265 ms. Without rerank: 62 / 75 ms. Source:
[bench/search-2026-11-24.md](bench/search-2026-11-24.md), "Phase 4 candidates". The
reranker dominates a single search; under load it is likely what makes the API CPU-bound
(an inference, not a measurement: see [Scaling notes](#7-scaling-notes)).

## 4. Evaluation and judges

Code: `backend/app/eval/`. Design and results: [eval/README.md](../eval/README.md),
[eval/report.md](../eval/report.md).

- **Frozen snapshot.** Live jobs expire, so labels made against the live database rot.
  The eval runs on a snapshot (23,705 searchable jobs, `eval/snapshots/2026-11-25/manifest.json`)
  with a fingerprint and a frozen BM25 index.
- **25 fictional profiles** (no real person), each run in two modes: `query` (a typed
  search, as interactive search does) and `profile` (no typed search, as a digest would).
- **Pairs and judges.**
  - Pairs are pooled from the union of every variant's top 10, then filled so every
    variant's top 10 is fully judged: 1,000 pairs.
  - Gemini grades all of them on a 0–3 rubric; that is the primary label set.
  - Groq (gpt-oss-120b) and Claude Cowork grade 120 blind pairs, for agreement and
    robustness. All three use the same rubric (`backend/app/prompts/eval_judge/v1.md`).
  - There are no human relevance labels. Every metric is LLM-judged.
- **Statistics.** NDCG@10, MRR and Recall@30, with bootstrap CIs over profiles. A
  difference counts only if its paired CI excludes 0. The rerank setting was chosen by a
  rule fixed before the results were seen ([ADR 0003](decisions/0003-rerank-profiles.md)).
- **Judge input.** The judges found a truncation bug: the description was cut in 764 of
  1,000 pairs, often before the experience requirement. It was fixed (input v3) and the
  affected pairs were re-judged ([report §4](../eval/report.md)).
- **CI gate.** `make eval` (the same gate command runs in CI's Docker job). It loads a committed reduced corpus:
  the 1,014 jobs any variant ranked, plus 3,000 distractors (17 MB, sha256 manifest). It
  runs query-mode search with the real models and fails if any gated variant's NDCG@10
  drops more than 0.02 below `eval/gate/baseline.json`. It is a regression signal only;
  reported numbers come from the full snapshot.

Results are summarised in the [README](../README.md#results) and stated precisely in
[claims.md](claims.md).

## 5. Accounts and encryption

Code: `app/auth/`, `app/core/crypto.py`, `app/privacy/deletion.py`. Full detail:
[privacy.md](privacy.md).

- **Auth.**
  - Passwords are hashed with Argon2id.
  - The access token is a 15-minute JWT, held in memory by the browser.
  - The refresh token rotates and sits in an httpOnly cookie scoped to `/api/v1/auth`.
    Reusing a rotated refresh token revokes the whole login family.
  - Cookie endpoints check CSRF with a custom header plus an Origin allow-list.
  - In production the API is served same-site through a Next.js rewrite
    ([ADR 0002](decisions/0002-same-site-api-via-nextjs-rewrite.md)).
- **User isolation.** Every user-owned table has a cascading `user_id`, and reads go
  through one scoping helper. A test fails if a new table skips it.
- **Encryption at rest.**
  - The profile (field, skills, years, preferences, dealbreakers) and the saved/hidden
    jobs are AES-256-GCM blobs: `jm1` + key id + 96-bit nonce + ciphertext.
  - Each blob's associated data names its table, user and job, so a ciphertext copied
    onto another row will not decrypt.
  - In Postgres only ids, timestamps and a schema version are plain.
  - Search decrypts one user's profile per request. A search with the stored profile skips
    the Redis response cache, so no plain copy of profile text is written there.
  - Keys rotate: previous keys stay decrypt-only, and `app/ops/reencrypt.py` rewrites old
    rows. Production refuses to start without a valid key. Losing the key loses the
    profiles; there is no recovery by design.
- **LLM routing** ([ADR 0001](decisions/0001-llm-data-routing.md)).
  - Every call declares `data_class`. `personal` goes to Groq, then Ollama, and never to
    Gemini.
  - The policy is a constant in code. The send path refuses a disallowed provider with an
    error that the fallback loop cannot swallow.
- **Deletion.**
  - "Delete my data" removes the profile and feedback and keeps the login.
  - "Delete my account" also removes the user and their tokens.
  - A daily cron (03:20) deletes accounts with no sign-in for 12 months.
  - Not reached by deletion: cached LLM sentences, which have no user id, and backups,
    which hold profiles only as ciphertext.

## 6. Failure modes and operations

The laptop host has had unclean shutdowns and hibernates. These mechanisms keep the pool
fresh and correct anyway. Source: the [decision log](decisions/log.md), 2026-12-02 and
2026-12-03 rows.

| Failure | What happens |
|---|---|
| Container or host restart | `restart: unless-stopped` on `db`, `redis`, `api`, `worker` (added after the worker stayed down from 2026-11-29 until 2026-12-02). The trade-off: after a boot, the API loads its models and the worker may start an ingest unasked. |
| Missed 03:00 slot (laptop off or asleep) | On start the worker enqueues one **catch-up ingest** if there has been no successful ingest, the last success is over 24 h old, or the last success finished before the most recent scheduled slot. It uses a fixed job id, so restarts cannot queue two. A catch-up, or a retry of a job whose worker died, skips itself if a run already succeeded since that slot. |
| Two ingests at once | A Redis lock (SET NX with a random token, TTL 600 s, refreshed every TTL/3) covers the cron, the catch-up and manual runs. A dead worker's lock expires within one TTL, and a catch-up that finds the lock held is deferred past the TTL. |
| Ingest silently stopped | `/readyz` (a stale pool never makes it fail) and `GET /api/v1/jobs/freshness` report the pool as **stale** when no ingest has succeeded for 26 h (`INGEST_STALE_ALERT_HOURS`). It logs only when that state changes. `/metrics` exposes `ingest_last_success_timestamp_seconds`, and every search response carries `pool.updated_at`. |
| A fetch stops early (page cap, a page still failing after retries, SmartRecruiters' 2,000-posting cap) | The postings fetched are kept, but the fetch is marked incomplete and counts **no misses**, so nothing expires because it was not reached. The source finishes `partial`. Three incomplete runs of a source in a row log an error. |
| A board is gone | **The 3×404 rule:** a board whose own list URL returns HTTP 404 on 3 distinct days in a row (only 404, only the first page, with no other outcome in between) is gone. Its jobs expire, it is reported as `gone`, and it no longer counts as a failed board. Counting days, not runs, means a burst of manual runs cannot expire a board. |
| A board removed from the config | It is no longer fetched, and its jobs expire on the next run of its source. Expiring more than 200 at once logs a warning, in case a companies file went missing. |
| Rate limits from a source | Retries with backoff and `Retry-After`. Requests and 429s are logged per source per run. Himalayas has an optional key, paced at one request a second. |
| LLM provider down or rate-limited | Retry with jittered backoff, then the next allowed provider. If none is left, `LLMUnavailableError` and the feature degrades: search still returns its structured explanation without the sentence. |
| Encryption key missing or wrong | Saving and reading profiles answers 503 `storage_unavailable` (no key) or 500 `stored_data_unreadable` (wrong key). Nothing is written unencrypted, and logins still work. |
| Data loss | `make backup` (pg_dump) is run by hand before anything that changes data (a working rule, not enforced), and a nightly backup cron runs at 02:30 IST. `make backup-check` restores the newest backup into a scratch database and compares row counts. |

## 7. Scaling notes

**Today: one node.** Everything runs in Docker Compose on one laptop (Ryzen 7 7445HS,
15 GB RAM, Docker's WSL2 VM capped at 6 GB). Measured there:

- Interactive search, one at a time, in-process with no HTTP, on an 11,531-job pool:
  331 ms p95 ([bench](bench/search-2026-11-24.md)).
- Under load, 3 uvicorn workers × 4 threads: p50 698 ms with 4 searches in flight and
  1,376 ms with 10, 5.72 and 5.47 searches/s ([load test](bench/load-2026-11-24.md)).
- A full ingest: 1,921.8 s, peak RSS 1,090 MiB
  ([bench](bench/ingest-full-sweep-2026-12-02.md)).

The bottleneck is the cross-encoder on CPU. Throughput is bounded by cores, not by
Postgres or I/O. That is a reading of the single-search stage table (rerank 234 of
292 ms p50), not a profile taken under load.

None of the following has been built or measured. It is the plan for each tier.

**At 10× load (ten times the measured throughput, with the same job pool):**

- Run the API as several replicas behind a load balancer. The API is already stateless
  (JWTs, state in Postgres and Redis). Each replica needs the BM25 index, so it moves from
  a local volume to shared storage or a per-replica copy keyed by the Redis version.
- Make the reranker cheaper before buying hardware: int8 or TinyBERT rerankers (already
  the next candidates in ADR 0003), or a separate rerank service so API replicas stop
  loading the model.
- Precompute each user's daily list offline with the `digest` profile and serve it from
  storage. Interactive search then handles only typed searches.
- Postgres: managed, with a read replica for search. pgvector HNSW at tens of thousands
  of rows is not the limit.
- Ingest stays one daily job; the pool size does not change with users.

**At 100× load (or a 10× larger job pool):**

- Rerank on GPU, or a distilled model, as a separately scaled service with batching
  across requests.
- Split ingest into per-source jobs on a queue with their own rate limits and retries,
  and make the embedding step incremental and parallel across workers.
- If the pool grows to millions of postings: partition `jobs` (by country or status),
  tune HNSW, or move vectors to a dedicated store. BM25 moves to a search engine that
  updates in place, not an index rebuilt per run.
- Encryption: per-user data keys wrapped by a KMS master key instead of one key in `.env`.
  Rotation then rewraps keys and leaves data alone.
- LLM summaries: the free tier is shared by the whole deployment (Groq's per-minute token
  limit, [free-tier.md](free-tier.md)), so they need a paid tier or a self-hosted model.
  The per-user daily quota already bounds the cost.
- Ops: managed Redis, central logs, and alerting on the stale-ingest metric rather than a
  maintainer's manual `/status` check.

## 8. Key trade-offs

| Decision | Chosen | Over | Why | Where |
|---|---|---|---|---|
| LLM routing | Data class enforced in code; personal data never to Gemini | One provider chain for everything | Gemini's free tier may use data to improve products; a config switch could weaken a policy | [ADR 0001](decisions/0001-llm-data-routing.md) |
| API origin | Same-site via a Next.js rewrite | A split-site API with `SameSite=None` | Third-party cookies are increasingly blocked. The cost is careful client-IP handling | [ADR 0002](decisions/0002-same-site-api-via-nextjs-rewrite.md) |
| Rerank depth | 10@128 interactive, 30@256 digest, chosen by a pre-registered rule on NDCG vs latency | One setting for both | Someone is waiting on interactive search. The chosen setting still misses 300 ms by 31 ms | [ADR 0003](decisions/0003-rerank-profiles.md) |
| Eligibility and dedup | Deterministic rules, with the deciding rule stored | LLM classification | Free, reproducible, auditable per job; costs coverage of non-English phrasing | [decision log](decisions/log.md) |
| Models | fp32 ONNX on CPU, in-process | A model server or GPU | Zero cost on a laptop. int8 was dropped because its vectors depended on the batch | [retrieval.md](retrieval.md) |
| Evaluation | LLM-judged, three judges, frozen snapshot | Human labels | No budget for human labelling. Claims say "LLM-judged" every time and stay within paired CIs | [eval/report.md](../eval/report.md), [claims.md](claims.md) |
| Profile storage | Application-level encryption, no plain profile columns | Plain columns for querying | Profiles are personal. Cross-user queries would need a new decision | [privacy.md](privacy.md) |
| Freshness | Daily batch with catch-up and a stale alarm | Streaming or webhooks | Sources are polled APIs; one run a day fits their rate limits and the free tier | [decision log](decisions/log.md) |
| Sources | Official feeds and public ATS endpoints only | Scraping job boards | Their terms prohibit it, at the cost of coverage | [out-of-scope.md](out-of-scope.md) |
