"""Deleting a user's data, and the inactive-account cleanup. One function for both:

- "Delete my data" (DELETE /api/v1/me/data): every row of every user-owned table and
  every Redis key of the user's, except what keeps them signed in (the `users` row and
  `refresh_tokens`).
- "Delete my account" (DELETE /api/v1/me) and the inactivity cron: all of that, plus the
  login itself.

User-owned tables are found in the database at run time (every table with a `user_id`
column), not from a list, so a table added later is covered without a change here.
tests/test_deletion.py fills every such table and checks nothing of the user's is left.
Redis keys are found by the user id in their name, and so are queued arq jobs (a parse's
job id names the user). Resume files on the volume are found through the user's rows
before those are deleted, and removed after the commit. "Delete my data" keeps the usage
counters (the daily AI quota and per-user rate limits: an id and a count, nothing else),
so deleting data can't be used to reset them; deleting the account removes them too.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User

logger = logging.getLogger(__name__)

# What keeps a user signed in: kept by "Delete my data", removed with the account.
LOGIN_TABLES = frozenset({"users", "refresh_tokens"})
# Usage counters (app/retrieval/sentence.py, app/core/ratelimit.py): kept by "Delete my
# data", removed with the account. They expire on their own.
COUNTER_PREFIXES = ("quota:", "rl:")

_USER_TABLES_SQL = text(
    """
    SELECT c.table_name
    FROM information_schema.columns c
    JOIN information_schema.tables t
      ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.table_schema = current_schema()
      AND c.column_name = 'user_id'
      AND t.table_type = 'BASE TABLE'
    ORDER BY c.table_name
    """
)


@dataclass
class Deleted:
    rows: dict[str, int] = field(default_factory=dict)
    redis_keys: int = 0
    files: int = 0
    traces: int = 0
    account: bool = False


async def user_owned_tables(session: AsyncSession) -> list[str]:
    """Every table in the database with a `user_id` column."""
    return list((await session.scalars(_USER_TABLES_SQL)).all())


async def delete_user_data(
    session: AsyncSession,
    redis: Redis,
    user_id: uuid.UUID,
    *,
    account: bool,
    inactive_before: datetime | None = None,
) -> Deleted:
    """Deletes the user's rows in one transaction (committed here), then their Redis keys.
    With `account`, the login goes too. Idempotent.

    `inactive_before` (the inactivity cron): delete only if the user is still inactive,
    checked under a row lock in the same transaction, so a sign-in that lands between the
    cron's selection and this call keeps the account. Returns an empty result if not."""
    result = Deleted(account=account)
    from app.resume.store import user_file_keys

    if inactive_before is not None:
        still_inactive = await session.scalar(
            select(User.id)
            .where(User.id == user_id, User.last_active_at < inactive_before)
            .with_for_update()
        )
        if still_inactive is None:
            await session.rollback()
            return result
    file_keys = await user_file_keys(session, user_id)
    for table in await user_owned_tables(session):
        if table in LOGIN_TABLES and not account:
            continue
        # Table names come from information_schema, never from input.
        deleted = await session.execute(
            text(f'DELETE FROM "{table}" WHERE user_id = :user_id'),  # noqa: S608
            {"user_id": user_id},
        )
        result.rows[table] = deleted.rowcount or 0  # type: ignore[attr-defined]
    if account:
        gone = await session.execute(delete(User).where(User.id == user_id))
        result.rows["users"] = gone.rowcount or 0  # type: ignore[attr-defined]
    await session.commit()
    result.files = delete_files(file_keys)
    result.traces = await _delete_traces(user_id)
    try:
        result.redis_keys = await delete_user_keys(redis, user_id, counters=account)
    except RedisError:
        # The rows are gone; what is left in Redis expires on its own (the search cache
        # within SEARCH_CACHE_SECONDS). Not a reason to tell the user it failed.
        logger.warning("user redis keys not deleted", extra={"user_id": str(user_id)})
    logger.info(
        "user data deleted",
        extra={
            "user_id": str(user_id),
            "account": account,
            "rows": sum(result.rows.values()),
            "redis_keys": result.redis_keys,
            "files": result.files,
            "traces": result.traces,
        },
    )
    return result


async def _delete_traces(user_id: uuid.UUID) -> int:
    """LLM traces carry a hashed user id (app/core/tracing.py); delete them by it. A
    tracer that can't be reached is logged: the rows are already gone."""
    from app.core.tracing import delete_user_traces

    try:
        return await delete_user_traces(user_id)
    except Exception:
        logger.warning("user traces not deleted", extra={"user_id": str(user_id)})
        return 0


def delete_files(keys: list[str]) -> int:
    """Removes the user's resume files. A file that fails to go is logged (its row is
    gone, so it can no longer be decrypted by anyone: the blob is bound to the user)."""
    from app.resume import storage

    deleted = 0
    for key in keys:
        try:
            deleted += storage.delete_file(key)
        except OSError:
            logger.warning("resume file not deleted", extra={"file_key": key})
    return deleted


async def delete_user_keys(redis: Redis, user_id: uuid.UUID, *, counters: bool = True) -> int:
    """Every Redis key naming the user id (the search cache, parse progress and arq job
    keys and, with `counters`, the AI quota and per-user rate limits), and the user's
    jobs waiting in the arq queue."""
    deleted = 0
    queued = [
        member async for member in redis.zscan_iter("arq:queue", match=f"*{user_id}*", count=500)
    ]
    if queued:
        deleted += await redis.zrem("arq:queue", *(member for member, _score in queued))
    batch: list[str | bytes] = []
    async for key in redis.scan_iter(match=f"*{user_id}*", count=500):
        name = key.decode() if isinstance(key, bytes) else key
        if not counters and name.startswith(COUNTER_PREFIXES):
            continue
        batch.append(key)
        if len(batch) >= 500:
            deleted += await redis.delete(*batch)
            batch.clear()
    if batch:
        deleted += await redis.delete(*batch)
    return deleted


async def inactive_users(session: AsyncSession, now: datetime, days: int) -> list[uuid.UUID]:
    cutoff = now - timedelta(days=days)
    return list((await session.scalars(select(User.id).where(User.last_active_at < cutoff))).all())


async def delete_inactive_accounts(
    session: AsyncSession, redis: Redis, *, days: int, now: datetime | None = None
) -> int:
    """Deletes every account with no sign-in or token refresh for more than `days` days
    (`now` is a parameter so tests can freeze the clock). Returns how many."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    count = 0
    for user_id in await inactive_users(session, now, days):
        try:
            done = await delete_user_data(
                session, redis, user_id, account=True, inactive_before=cutoff
            )
        except Exception:
            # One failure must not leave everyone after it for another day.
            await session.rollback()
            logger.exception("inactive account not deleted", extra={"user_id": str(user_id)})
            continue
        count += 1 if done.rows else 0
    if count:
        logger.info("inactive accounts deleted", extra={"count": count, "days": days})
    return count
