from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.llm.types import LLMResult
from app.models import LLMCacheEntry

# Rows older than this are never served and are deleted by a daily cron. A cached match
# explanation can name a user's skills and carries no user id, so deletion cannot reach
# it; the age limit bounds how long such text survives (docs/privacy.md).
DEFAULT_MAX_AGE_DAYS = 30


class PostgresLLMCache:
    """Uses its own short transactions so a cache write never joins a request's."""

    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        max_age_days: int = DEFAULT_MAX_AGE_DAYS,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._max_age = timedelta(days=max_age_days)

    def _cutoff(self, now: datetime | None) -> datetime:
        return (now or datetime.now(UTC)) - self._max_age

    async def get(self, key: str, *, now: datetime | None = None) -> LLMResult | None:
        async with self._sessionmaker() as session:
            row = await session.scalar(
                select(LLMCacheEntry).where(
                    LLMCacheEntry.key == key, LLMCacheEntry.created_at >= self._cutoff(now)
                )
            )
        if row is None:
            return None
        return LLMResult(
            text=row.response,
            provider=row.provider,
            model=row.model,
            prompt_tokens=row.prompt_tokens,
            completion_tokens=row.completion_tokens,
            cached=True,
        )

    async def put(
        self,
        key: str,
        result: LLMResult,
        *,
        prompt_name: str,
        prompt_version: int,
        now: datetime | None = None,
    ) -> None:
        values = {
            "provider": result.provider,
            "model": result.model,
            "prompt_name": prompt_name,
            "prompt_version": prompt_version,
            "response": result.text,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
        }
        created = now or datetime.now(UTC)
        statement = insert(LLMCacheEntry).values(key=key, created_at=created, **values)
        # A live row wins (identical input, identical output); an expired one the purge
        # has not reached yet is replaced, with a fresh created_at.
        statement = statement.on_conflict_do_update(
            index_elements=[LLMCacheEntry.key],
            set_={**values, "created_at": created},
            where=LLMCacheEntry.created_at < self._cutoff(now),
        )
        async with self._sessionmaker() as session:
            await session.execute(statement)
            await session.commit()

    async def purge_expired(self, *, now: datetime | None = None) -> int:
        """Deletes rows past the age limit. Idempotent."""
        async with self._sessionmaker() as session:
            result = await session.execute(
                delete(LLMCacheEntry).where(LLMCacheEntry.created_at < self._cutoff(now))
            )
            await session.commit()
        return int(result.rowcount or 0)  # type: ignore[attr-defined]
