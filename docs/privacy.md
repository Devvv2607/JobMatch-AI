# Privacy: what is stored, how it is protected, and how it is deleted

This covers Phase 5c-1 (accounts and the server-side profile). Resume files, resume text
and parses arrive in 5c-2 and will be added here then (brief `docs/briefs/phase-5c.md`,
section 5).

## What is stored

| Data | Where | Stored as | Kept until |
|---|---|---|---|
| Email, password hash | `users` | Plain email, Argon2 hash | The account is deleted |
| Sessions | `refresh_tokens` | Hashed tokens | Expiry, sign-out, or account deletion |
| Last activity | `users.last_active_at` | Timestamp | The account is deleted |
| Profile: field, skills, years, preferences, dealbreakers | `candidate_profiles.data_encrypted` | AES-256-GCM ciphertext | "Delete my data", account deletion, or 12 months without sign-in |
| Saved and hidden jobs, with the reason and note | `job_feedback.data_encrypted` | AES-256-GCM ciphertext, one row per job | The same |
| Cached search results | Redis `search:v2:<user id>:*` | Job results for that user's search | `SEARCH_CACHE_SECONDS`, or deletion |

**No profile field is stored in plain text** (owner decision, 2026-12-03). Only ids,
timestamps and a schema version are plain. Search reads one user's own profile, so it is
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
- A database backup (`make backup`) holds ciphertext only. It is useless without the key
  that wrote it, so keep the key's history alongside backups you might restore.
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

6. When it reports nothing left under an old key, remove that key from
   `PROFILE_ENCRYPTION_PREVIOUS_KEYS` and restart again.

Backups taken before step 5 still need the old key to be read.

## Deletion

One function, `app/privacy/deletion.py:delete_user_data`, does both kinds of deletion:

- **"Delete my data"** (`DELETE /api/v1/me/data`, on the profile page when signed in)
  removes everything the account stores and **keeps the login**. It answers with counts
  of what was removed, and the page says what went.
- **"Delete my account"** (`DELETE /api/v1/me`, a separate button with its own
  confirmation) removes the same, then the user row and every session (refresh token).
  The user is signed out everywhere.

What it removes:

- every row in every table with a `user_id` column, found at run time from
  `information_schema`, not from a hand-kept list;
- every Redis key containing the user id (cached searches, rate-limit counters).

`backend/tests/test_deletion.py` proves it. It fills every user-owned table, deletes, and
asserts zero rows and zero Redis keys remain, for both kinds. A user-owned table added
later fails the test until it has a filler there, and the deletion covers it without
code changes.

Signed out, "Clear my data" removes the profile and marks from that browser only.

## Inactive accounts

- An account with no sign-in or token refresh for **12 months** (`INACTIVE_ACCOUNT_DAYS`,
  default 365) is deleted, with everything in it, using the account version of the same
  function.
- A daily worker cron (03:20) runs it.
- Tested with a frozen clock: 364 and exactly 365 days kept; 365.5 and 366 days deleted.
- The app sends no email, so **there is no warning before deletion**. The profile page
  says so.

## What never leaves the server

Profiles are personal data. 5c-1 makes no LLM call with them. From 5c-2 on, the
`data_class` rule applies (ADR 0001): personal data goes to Groq or a local model, never
to Gemini.
