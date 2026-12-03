"""Delete my data, delete my account, and the inactive-account cleanup.

The coverage test finds every table with a `user_id` column in the database, fills each
for two users, deletes one user's data, and checks that nothing of theirs is left (rows
and Redis keys) and nothing of the other user's is gone. A user-owned table added later
has no filler in FILLERS, so the test fails until it gets one, and the deletion then
covers it (app/privacy/deletion.py finds tables the same way).
"""

import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import redis
from app.models import BackgroundTask, User
from app.privacy.deletion import (
    COUNTER_PREFIXES,
    LOGIN_TABLES,
    delete_inactive_accounts,
    delete_user_data,
    user_owned_tables,
)
from app.profile import store
from app.profile.schemas import JobFeedbackItem, StoredProfile
from tests.helpers import CSRF, bearer, register
from tests.test_profile_api import PROFILE

Filler = Callable[[AsyncSession, httpx.AsyncClient, dict[str, Any]], Awaitable[None]]


async def _profile(session: AsyncSession, client: httpx.AsyncClient, user: dict[str, Any]) -> None:
    await store.save_profile(session, _uid(user), StoredProfile.model_validate(PROFILE))


async def _feedback(session: AsyncSession, client: httpx.AsyncClient, user: dict[str, Any]) -> None:
    await store.upsert_feedback(
        session,
        _uid(user),
        [
            JobFeedbackItem(job_id=uuid.uuid4(), action="saved", created_at=datetime.now(UTC)),
            JobFeedbackItem(
                job_id=uuid.uuid4(),
                action="dismissed",
                reason="other",
                note="too far",
                created_at=datetime.now(UTC),
            ),
        ],
    )


async def _task(session: AsyncSession, client: httpx.AsyncClient, user: dict[str, Any]) -> None:
    session.add(BackgroundTask(user_id=_uid(user), kind="parse_resume", status="queued"))


async def _refresh_token(
    session: AsyncSession, client: httpx.AsyncClient, user: dict[str, Any]
) -> None:
    """`register` already issued one; a second login adds another family."""
    response = await client.post(
        "/api/v1/auth/login", json={"email": user["user"]["email"], "password": "a-long-password"}
    )
    assert response.status_code == 200


# One filler per user-owned table. A new table needs one here (the test says so).
FILLERS: dict[str, Filler] = {
    "candidate_profiles": _profile,
    "job_feedback": _feedback,
    "background_tasks": _task,
    "refresh_tokens": _refresh_token,
}


def _uid(user: dict[str, Any]) -> uuid.UUID:
    return uuid.UUID(user["user"]["id"])


async def _seed_redis(user: dict[str, Any]) -> list[str]:
    """Keys of the kinds the app writes per user: the search cache, the AI quota and a
    per-user rate-limit counter."""
    uid = user["user"]["id"]
    keys = [f"search:v2:{uid}:abc", f"quota:llm:{uid}:20261203", f"rl:user:{uid}:123"]
    for key in keys:
        await redis.set(key, "1")
    return keys


async def _counts(session: AsyncSession, user_id: uuid.UUID) -> dict[str, int]:
    out = {}
    for table in await user_owned_tables(session):
        out[table] = await session.scalar(
            text(f'SELECT count(*) FROM "{table}" WHERE user_id = :u'),  # noqa: S608
            {"u": user_id},
        )
    out["users"] = await session.scalar(
        select(func.count()).select_from(User).where(User.id == user_id)
    )
    return out


async def _two_filled_users(
    session: AsyncSession, client: httpx.AsyncClient
) -> tuple[dict[str, Any], dict[str, Any]]:
    tables = set(await user_owned_tables(session))
    missing = tables - set(FILLERS)
    assert not missing, (
        f"user-owned tables without a filler in tests/test_deletion.py: {sorted(missing)}. "
        "Add one, so the deletion test proves they are emptied."
    )
    a = await register(client, "a@example.com")
    b = await register(client, "b@example.com")
    for user in (a, b):
        for table in sorted(tables):
            await FILLERS[table](session, client, user)
    await session.commit()
    for user in (a, b):
        counts = await _counts(session, _uid(user))
        assert all(n > 0 for n in counts.values()), counts
    return a, b


async def test_delete_my_data_removes_every_user_owned_row_and_key_but_keeps_the_login(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    a, b = await _two_filled_users(session, client)
    keys_a, keys_b = await _seed_redis(a), await _seed_redis(b)
    before_b = await _counts(session, _uid(b))

    response = await client.delete("/api/v1/me/data", headers=bearer(a))
    assert response.status_code == 200, response.text
    report = response.json()
    assert report["profile"] == 1 and report["feedback"] == 2 and report["tasks"] == 1
    assert report["account_deleted"] is False
    assert report["cached_items"] >= 1

    after_a = await _counts(session, _uid(a))
    for table, n in after_a.items():
        expected_kept = table in LOGIN_TABLES
        assert (n > 0) == expected_kept, (table, n)
    assert await _counts(session, _uid(b)) == before_b
    # The cached search goes; the usage counters stay, so deleting data doesn't reset
    # the daily AI quota or the rate limits.
    assert [k for k in keys_a if await redis.exists(k)] == [
        k for k in keys_a if k.startswith(COUNTER_PREFIXES)
    ]
    assert any(k.startswith("search:") for k in keys_a)
    assert all([await redis.exists(k) for k in keys_b])

    # Still signed in, with nothing stored.
    assert (await client.get("/api/v1/profile", headers=bearer(a))).status_code == 404
    assert (await client.get("/api/v1/auth/me", headers=bearer(a))).status_code == 200


async def test_delete_my_account_removes_the_login_too_and_signs_out(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    a, b = await _two_filled_users(session, client)
    await _seed_redis(a)
    before_b = await _counts(session, _uid(b))
    # A refresh cookie for A, to check it stops working.
    login = await client.post(
        "/api/v1/auth/login", json={"email": "a@example.com", "password": "a-long-password"}
    )
    cookie = login.cookies.get("jm_refresh")
    assert cookie

    response = await client.delete("/api/v1/me", headers=bearer(login.json()))
    assert response.status_code == 204
    assert "jm_refresh" in response.headers.get("set-cookie", "")

    assert all(n == 0 for n in (await _counts(session, _uid(a))).values())
    assert await _counts(session, _uid(b)) == before_b
    assert [k async for k in redis.scan_iter(match=f"*{_uid(a)}*")] == []
    client.cookies.set("jm_refresh", cookie, path="/api/v1/auth")
    refreshed = await client.post("/api/v1/auth/refresh", headers=CSRF)
    assert refreshed.status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=bearer(login.json()))).status_code == 401


async def test_deletion_is_idempotent(client: httpx.AsyncClient, session: AsyncSession) -> None:
    a = await register(client, "a@example.com")
    for _ in range(2):
        deleted = await delete_user_data(session, redis, _uid(a), account=False)
        assert sum(deleted.rows.values()) == 0


async def _age(session: AsyncSession, user: dict[str, Any], now: datetime, days: float) -> None:
    await session.execute(
        update(User).where(User.id == _uid(user)).values(last_active_at=now - timedelta(days=days))
    )
    await session.commit()


async def test_a_sign_in_after_the_cron_picked_the_user_keeps_the_account(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    now = datetime(2027, 12, 3, 3, 20, tzinfo=UTC)
    a, _ = await _two_filled_users(session, client)
    cutoff = now - timedelta(days=365)
    # Picked as inactive, then signs in before the delete runs.
    await _age(session, a, now, 400)
    await _age(session, a, now, 0)
    deleted = await delete_user_data(session, redis, _uid(a), account=True, inactive_before=cutoff)
    assert deleted.rows == {}
    assert all(n > 0 for n in (await _counts(session, _uid(a))).values())


async def test_deletion_still_succeeds_when_redis_is_down(
    client: httpx.AsyncClient, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from redis.exceptions import ConnectionError as RedisConnectionError

    from app.privacy import deletion

    a, _ = await _two_filled_users(session, client)

    async def down(*args: Any, **kwargs: Any) -> int:
        raise RedisConnectionError("down")

    monkeypatch.setattr(deletion, "delete_user_keys", down)
    response = await client.delete("/api/v1/me/data", headers=bearer(a))
    assert response.status_code == 200, response.text
    assert response.json()["profile"] == 1


# "More than 365 days": exactly 365 is kept, anything past it goes.
@pytest.mark.parametrize(
    ("days", "deleted"), [(364, False), (365, False), (365.5, True), (366, True)]
)
async def test_inactive_accounts_are_deleted_after_365_days_with_a_frozen_clock(
    client: httpx.AsyncClient, session: AsyncSession, days: float, deleted: bool
) -> None:
    now = datetime(2027, 12, 3, 3, 20, tzinfo=UTC)
    stale, active = await _two_filled_users(session, client)
    await _seed_redis(stale)
    await _age(session, stale, now, days)
    await _age(session, active, now, 1)

    count = await delete_inactive_accounts(session, redis, days=365, now=now)

    assert count == (1 if deleted else 0)
    left = await _counts(session, _uid(stale))
    if deleted:
        assert all(n == 0 for n in left.values()), left
        assert [k async for k in redis.scan_iter(match=f"*{_uid(stale)}*")] == []
    else:
        assert all(n > 0 for n in left.values()), left
    assert all(n > 0 for n in (await _counts(session, _uid(active))).values())


async def test_signing_in_and_refreshing_count_as_activity(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    a = await register(client, "a@example.com")
    long_ago = datetime(2020, 1, 1, tzinfo=UTC)
    await _age(session, a, long_ago, 0)
    login = await client.post(
        "/api/v1/auth/login", json={"email": "a@example.com", "password": "a-long-password"}
    )
    assert login.status_code == 200
    session.expire_all()
    first = await session.scalar(select(User.last_active_at).where(User.id == _uid(a)))
    assert first is not None and first > long_ago

    await _age(session, a, long_ago, 0)
    refreshed = await client.post("/api/v1/auth/refresh", headers=CSRF)
    assert refreshed.status_code == 200, refreshed.text
    session.expire_all()
    second = await session.scalar(select(User.last_active_at).where(User.id == _uid(a)))
    assert second is not None and second > long_ago


def test_the_cleanup_runs_daily_in_the_worker() -> None:
    from app.core.config import Settings
    from app.worker import cron_jobs
    from app.worker import delete_inactive_accounts as task

    jobs = cron_jobs(Settings(ingest_cron_enabled=False))
    assert any(job.coroutine is task for job in jobs)
    assert Settings.model_fields["inactive_account_days"].default == 365
