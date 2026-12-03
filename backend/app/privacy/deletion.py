"""Deleting a user's data, and the inactive-account cleanup. One function for both:

- "Delete my data" (DELETE /api/v1/me/data): every row of every user-owned table and
  every Redis key of the user's, except what keeps them signed in (the `users` row and
  `refresh_tokens`).
- "Delete my account" (DELETE /api/v1/me) and the inactivity cron: all of that, plus the
  login itself.

User-owned tables are found in the database at run time (every table with a `user_id`
column), not from a list, so a table added later is covered without a change here.
tests/test_deletion.py fills every such table and checks nothing of the user's is left.
Redis keys are found by the user id in their name (the search cache, the AI quota, rate
limit counters).
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User

logger = logging.getLogger(__name__)

# What keeps a user signed in: kept by "Delete my data", removed with the account.
LOGIN_TABLES = frozenset({"users", "refresh_tokens"})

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
    account: bool = False


async def user_owned_tables(session: AsyncSession) -> list[str]:
    """Every table in the database with a `user_id` column."""
    return list((await session.scalars(_USER_TABLES_SQL)).all())


async def delete_user_data(
    session: AsyncSession, redis: Redis, user_id: uuid.UUID, *, account: bool
) -> Deleted:
    """Deletes the user's rows in one transaction (committed here), then their Redis keys.
    With `account`, the login goes too. Idempotent."""
    result = Deleted(account=account)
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
    result.redis_keys = await delete_user_keys(redis, user_id)
    logger.info(
        "user data deleted",
        extra={
            "user_id": str(user_id),
            "account": account,
            "rows": sum(result.rows.values()),
            "redis_keys": result.redis_keys,
        },
    )
    return result


async def delete_user_keys(redis: Redis, user_id: uuid.UUID) -> int:
    """Every Redis key naming the user id (search cache, quotas, per-user rate limits)."""
    deleted = 0
    batch: list[str | bytes] = []
    async for key in redis.scan_iter(match=f"*{user_id}*", count=500):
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
    ids = await inactive_users(session, now, days)
    for user_id in ids:
        await delete_user_data(session, redis, user_id, account=True)
    if ids:
        logger.info("inactive accounts deleted", extra={"count": len(ids), "days": days})
    return len(ids)
