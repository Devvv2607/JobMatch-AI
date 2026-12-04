"""LLM traces with a fake tracer (owner decision 7: no live Langfuse run): personal text
is masked, the user is a hashed id, and delete-my-data deletes their traces by it."""

import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.core import tracing
from app.core.redis import redis
from app.privacy.deletion import delete_user_data
from tests.helpers import bearer, register


class FakeTracer:
    def __init__(self) -> None:
        self.traces: list[dict[str, Any]] = []

    async def trace(self, **kwargs: Any) -> None:
        self.traces.append(kwargs)

    async def delete_user(self, user: str) -> int:
        before = len(self.traces)
        self.traces = [t for t in self.traces if t["user"] != user]
        return before - len(self.traces)


@pytest.fixture
def fake() -> Iterator[FakeTracer]:
    tracer = FakeTracer()
    tracing.set_tracer(tracer)
    yield tracer
    tracing.set_tracer(tracing.NullTracer())


async def test_personal_text_is_masked_and_the_user_is_hashed(fake: FakeTracer) -> None:
    uid = uuid.uuid4()
    await tracing.record(
        name="resume_extract",
        data_class="personal",
        user_id=uid,
        input="Asha Verma, asha@example.com, Data Engineer",
        output='{"jobs": []}',
        metadata={"provider": "groq"},
    )
    trace = fake.traces[0]
    assert trace["input"] == "[personal: 43 chars]"
    assert trace["output"] == "[personal: 12 chars]"
    assert trace["user"] == tracing.user_hash(uid) and str(uid) not in trace["user"]
    assert tracing.user_hash(uid) != tracing.user_hash(uuid.uuid4())


async def test_public_text_is_kept(fake: FakeTracer) -> None:
    await tracing.record(
        name="explain",
        data_class="public",
        user_id=None,
        input="job text",
        output="ok",
        metadata={},
    )
    assert fake.traces[0]["input"] == "job text" and fake.traces[0]["user"] is None


async def test_a_failing_tracer_never_fails_the_caller() -> None:
    class Broken:
        async def trace(self, **_: Any) -> None:
            raise RuntimeError("down")

        async def delete_user(self, user: str) -> int:
            raise RuntimeError("down")

    tracing.set_tracer(Broken())
    try:
        await tracing.record(
            name="x",
            data_class="personal",
            user_id=uuid.uuid4(),
            input="a",
            output="b",
            metadata={},
        )
    finally:
        tracing.set_tracer(tracing.NullTracer())


async def test_delete_my_data_deletes_the_users_traces_only(
    client: httpx.AsyncClient, session: Any, fake: FakeTracer
) -> None:
    a = await register(client, "a@example.com")
    b = await register(client, "b@example.com")
    ua, ub = uuid.UUID(a["user"]["id"]), uuid.UUID(b["user"]["id"])
    for uid in (ua, ua, ub):
        await tracing.record(
            name="resume_extract",
            data_class="personal",
            user_id=uid,
            input="t",
            output="o",
            metadata={},
        )
    deleted = await delete_user_data(session, redis, ua, account=False)
    assert deleted.traces == 2
    assert [t["user"] for t in fake.traces] == [tracing.user_hash(ub)]
    response = await client.delete("/api/v1/me/data", headers=bearer(a))
    assert response.status_code == 200
