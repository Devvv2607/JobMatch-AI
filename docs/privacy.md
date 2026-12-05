# Privacy: what is stored, how it is protected, and how it is deleted

This covers Phase 5c-1 (accounts and the server-side profile) and 5c-2 (resume parsing;
brief `docs/briefs/phase-5c.md`, section 5).

## What is stored

| Data | Where | Stored as | Kept until |
|---|---|---|---|
| Email, password hash | `users` | Plain email, Argon2 hash | The account is deleted |
| Sessions | `refresh_tokens` | Hashed tokens | Revoked on sign-out; the row is purged after expiry (daily, 03:00) or on account deletion |
| Last activity | `users.last_active_at` | Timestamp | The account is deleted |
| Profile: field, skills, years, preferences, dealbreakers | `candidate_profiles.data_encrypted` | AES-256-GCM ciphertext | "Delete my data", account deletion, or 12 months without sign-in |
| Saved and hidden jobs, with the reason and note | `job_feedback.data_encrypted` | AES-256-GCM ciphertext, one row per job | The same |
| Match explanation sentences | Postgres `llm_cache` | Plain model output (may name skills); no user id, input not stored | 30 days (not served after, deleted daily at 03:10); not reached by deletion (see below) |
| Resume parse choice and "delete the original" setting | `user_settings.data_encrypted` | AES-256-GCM ciphertext | "Delete my data", account deletion, or inactivity |
| Resume file (PDF/DOCX) | `resumedata` volume, `/data/resumes/<random key>.bin` | AES-256-GCM, bound to the user and key | Replaced by the next confirmed resume; deleted when the next resume is confirmed if the user turned on "delete the original"; at once if they press "Delete the original file"; deleted when a file can't be read; on any deletion |
| Resume text (one immutable version) and file name | `resumes.text_encrypted`, `resumes.meta_encrypted` | AES-256-GCM | Replaced by the next confirmed resume; deletion |
| Parse result waiting for review | `resume_parses.result_encrypted` | AES-256-GCM | Confirmation (then cleared), or **7 days unconfirmed** (the upload and everything it made is deleted, daily at 03:15), or deletion |
| Confirmed facts with their source spans | `resume_spans.data_encrypted` (offsets plain) | AES-256-GCM | Replaced by the next confirmed resume; deletion |
| Parse job in the queue | Redis `arq:queue`, `arq:job:resume:<user id>:<parse id>` | Ids only, no text | The job runs, or deletion |
| Cached search responses | Redis `search:v2:<user id>:*` | Plain JSON, **only for searches that send their own profile** (the eval harness). A search with the stored profile is never cached | `SEARCH_CACHE_SECONDS` (default 300 s), or deletion |

**No profile field is stored in plain text** (owner decisions, 2026-12-03). In Postgres
only ids, timestamps and a schema version are plain. A search response repeats parts of
the profile (the query built from the field or skills, matched skills, years, dealbreaker
text), so **a search that uses the stored profile skips the Redis response cache**: Redis
persists to disk (append-only file), and a cached copy would be a plain one. A test
searches with a stored profile and checks that none of its text reaches Redis
(`backend/tests/test_search_api.py`). Searches that send their own profile in the request
(the eval harness) are still cached for `SEARCH_CACHE_SECONDS`. Search reads one user's own profile, so it is
decrypted per request. If a later feature needs to query across users' profiles, that is
a new decision.

Signed out, the app works as in 5a: the profile and saved jobs stay in that browser's
localStorage and nothing is sent to the server. On sign-in, the user chooses whether to
move the browser's profile into the account. If both exist and differ, the user picks
one; they are never merged. Saved and hidden jobs are moved automatically, newest mark
per job wins.

## Encryption at rest

- **Algorithm:** AES-256-GCM (`cryptography` package), with a fresh 96-bit nonce per write.
- **Blob format:** `jm1` + key id (8 bytes) + nonce (12 bytes) + ciphertext and tag. The
  key id is the start of the key's SHA-256, so the right key can be found without trying
  each one.
- **Binding:** each blob's associated data names its table, user and (for feedback) job.
  So one row's ciphertext can't be copied onto another user's row, or another job's row,
  and decrypt.
- **Key:** `PROFILE_ENCRYPTION_KEY` in `.env`: 32 random bytes, base64. The owner creates
  it; it is never printed, logged or committed. Generate one in PowerShell:

  ```powershell
  py -3 -c "import base64, os; print(base64.b64encode(os.urandom(32)).decode())"
  ```

- **Without a key** (outside production), saving and reading profiles answers 503
  `storage_unavailable`, and nothing is stored unencrypted. Production refuses to start
  without one.
- **Tests and CI** use a fixed, throwaway key set explicitly (`backend/tests/conftest.py`).
  It protects nothing real.
- **Disk encryption (BitLocker) is the host's job.** The application encrypts the
  profile; the database files, backups and Docker volumes are only as safe as the disk.

### Losing the key means losing the profiles

There is no recovery. If `PROFILE_ENCRYPTION_KEY` is lost or changed without the rotation
steps below, every stored profile and saved/hidden mark becomes unreadable. The API then
answers 500 `stored_data_unreadable` for that data; logins still work.

- Keep a copy of the key somewhere other than this laptop (a password manager).
- A database backup (`make backup`) holds the profiles and saved/hidden marks as
  ciphertext only (emails, password hashes and ids are in it as usual). Those are useless
  without the key that wrote them, so keep the key's history alongside backups you might restore.
- If the key is truly gone, the only way forward is to delete the unreadable rows ("Delete
  my data" per user, or by hand) and let users set their profiles up again.

### Rotating the key

1. `make backup`.
2. Generate a new key (command above).
3. In `.env`, move the current key into `PROFILE_ENCRYPTION_PREVIOUS_KEYS` (comma-separated,
   decrypt only), and put the new key in `PROFILE_ENCRYPTION_KEY`.
4. Restart: `docker compose up -d --build api worker`. New writes use the new key, and old
   rows still read through the previous key.
5. Re-encrypt the old rows. It prints counts only, and skips rows already under the new
   key, so it can be re-run:

   ```powershell
   docker compose run --rm api python -m app.ops.reencrypt
   ```

6. Run it again: when it re-encrypts 0 profiles and 0 marks, nothing is left under an old
   key. Then remove that key from
   `PROFILE_ENCRYPTION_PREVIOUS_KEYS` and restart again.

Backups taken before step 5 still need the old key to be read.

## Deletion

One function, `app/privacy/deletion.py:delete_user_data`, does both kinds of deletion:

- **"Delete my data"** (`DELETE /api/v1/me/data`, on the profile page when signed in)
  removes everything stored under the user's id and **keeps the login**. It keeps the
  usage counters (the daily AI quota and per-user rate limits: an id and a count), so
  deleting data can't reset them; they expire on their own. It answers with counts
  of what was removed, and the page says what went.
- **"Delete my account"** (`DELETE /api/v1/me`, a separate button with its own
  confirmation) removes the same, then the user row and every session (refresh token).
  The user is signed out everywhere.

What it removes:

- every row in every table with a `user_id` column, found at run time from
  `information_schema`, not from a hand-kept list;
- the user's resume files on disk (their keys are collected before the rows go);
- queued resume parse jobs (`arq:queue` entries naming the user);
- LLM traces under the user's hashed id, when a tracer is configured;
- every Redis key containing the user id: cached searches always; the AI quota and
  per-user rate-limit counters only with the account.
  Failed sign-in counters are keyed by a hash of the email, not the user id; they are not
  removed and expire on their own within 15 minutes (`LOGIN_FAILURE_WINDOW_SECONDS`).

`backend/tests/test_deletion.py` proves it. It fills every user-owned table, deletes, and
asserts zero rows and zero Redis keys remain, for both kinds. A user-owned table added
later fails the test until it has a filler there, and the deletion covers it without
code changes.

Signed out, "Clear my data" removes the profile and marks from that browser only.

## Inactive accounts

- An account with no sign-in or token refresh for **12 months** (`INACTIVE_ACCOUNT_DAYS`,
  default 365) is deleted, with everything in it, using the account version of the same
  function.
- A daily worker cron runs it at 03:20 in `INGEST_CRON_TIMEZONE` (default Asia/Kolkata).
- Tested with a frozen clock: 364 and exactly 365 days kept; 365.5 and 366 days deleted.
- The app sends no email, so **there is no warning before deletion**. The profile page
  says so.

## What never leaves the server

Profiles are personal data, and the `data_class` rule applies (ADR 0001): personal data
goes to Groq or a local model, never to Gemini.

- **The one LLM call in 5c-1 that uses the profile** is the match explanation
  (`POST /api/v1/search/explanation`, `app/retrieval/sentence.py`). It is built from the
  stored profile (decrypted for that request) and the posting, and is sent with
  `data_class="personal"`.
- **Its answers are cached in Postgres** (`llm_cache`), keyed by a hash of the prompt and
  input. The row holds the model's sentence, never the input. The table is shared and has
  no user id, so deletion does not remove these sentences. They expire after 30 days
  (`LLM_CACHE_MAX_AGE_DAYS`): an older row is never served, and a daily job at 03:10
  deletes it. A sentence can mention the user's skills (for example "Your Python and SQL
  match…").
- **Resume parsing (5c-2)** is the other personal call. The user chooses, with no
  default: **Groq** ("Sent to Groq only to read it, with your name and contact details
  hidden", with a link to Groq's privacy policy; we make no claim about Groq's
  retention) or **this server only** (a local model if one runs; otherwise our rules
  alone). Under "this server only" Groq is never called, even on a timeout (tested).
  Gemini is never used.
- **What is sent:** the visible text only, with the name, emails, phones and links
  replaced by same-length placeholders, and hidden text (white, tiny, off-page, invisible
  or Word-hidden) removed. If no name is found, the user is asked before anything is sent.
  Resume calls are never cached.
- **Logs and traces:** logs carry ids, states, timings and memory, never resume text; the
  JSON formatter also replaces emails, phones and tokens, and pdfminer's DEBUG output
  (which prints document text) is switched off. LLM traces, when a tracer is configured
  (none is by default), get personal text as `[personal: N chars]` and the user as a keyed
  hash of their id, and "Delete my data" deletes them by that hash.

## A salary currency that leaves the rate table

The minimum salary is stored in the currency the user chose. If a later
`fx_rates.yaml` drops that currency, the stored profile still loads. That rule is skipped
in searches, and the profile page says "This currency is no longer supported, please
re-enter your minimum salary." Saving needs a currency the table has.
