"""The resume endpoints and the parse job: consent first, upload checks and limits, the
job's states (reviewing, needs_choice, failed with a reason, timeout, stale, gone),
review and confirmation into the profile, settings, isolation between users, and logs
that never carry resume text. The LLM is scripted or absent: no network."""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import resumes as resumes_api
from app.core.config import get_settings
from app.models import Resume, ResumeParse
from app.resume import jobs, storage
from app.resume import pipeline as resume_pipeline
from app.resume import store as resume_store
from tests.helpers import bearer, register

FIXTURES = Path(__file__).parent / "fixtures" / "resumes"
TODAY = datetime(2026, 12, 1, tzinfo=UTC).date()


class FakePool:
    def __init__(self) -> None:
        self.jobs: list[tuple[Any, ...]] = []

    async def enqueue_job(self, name: str, *args: Any, _job_id: str) -> None:
        self.jobs.append((name, *args, _job_id))


@pytest.fixture(autouse=True)
def local_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bool]]:
    """A local model "answers" unless a test says otherwise (the probe is faked; the
    guard around it is real)."""
    from app.resume import local

    state = {"up": True}

    async def probe(*_: Any) -> bool:
        return state["up"]

    local.reset()
    monkeypatch.setattr(local, "_probe", probe)
    yield state
    local.reset()


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> FakePool:
    fake = FakePool()

    async def queue() -> FakePool:
        return fake

    monkeypatch.setattr(resumes_api, "queue", queue)
    return fake


def rules_only(*_: Any) -> tuple[None, str]:
    return None, "llm_skipped_by_choice"


async def user(
    client: httpx.AsyncClient, email: str = "a@example.com"
) -> tuple[dict[str, str], uuid.UUID]:
    body = await register(client, email)
    return bearer(body), uuid.UUID(body["user"]["id"])


async def choose(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    provider: str = "groq",
    delete_original: bool = False,
) -> None:
    response = await client.put(
        "/api/v1/me/settings",
        json={"parse_provider": provider, "delete_original_after_parse": delete_original},
        headers=auth,
    )
    assert response.status_code == 200, response.text


async def upload(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    name: str = "single.pdf",
    data: bytes | None = None,
) -> httpx.Response:
    return await client.post(
        "/api/v1/resumes",
        content=data if data is not None else (FIXTURES / name).read_bytes(),
        headers={**auth, "X-Filename": name, "Content-Type": "application/octet-stream"},
    )


async def parsed(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    uid: uuid.UUID,
    name: str = "single.pdf",
    **job: Any,
) -> dict[str, Any]:
    accepted = await upload(client, auth, name)
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()
    state = await jobs.parse_resume(
        {},
        str(uid),
        body["parse_id"],
        llm_factory=job.pop("llm_factory", rules_only),
        today=TODAY,
        **job,
    )
    assert state in ("reviewing", "needs_choice", "failed"), state
    status = await client.get(f"/api/v1/resumes/{body['resume_id']}/parse", headers=auth)
    assert status.status_code == 200
    out: dict[str, Any] = status.json()
    return out


# ----------------------------------------------------------------- consent and upload


async def test_this_server_only_is_not_available_without_a_local_model(
    client: httpx.AsyncClient, pool: FakePool, local_model: dict[str, bool]
) -> None:
    from app.resume import local

    local_model["up"] = False
    local.reset()
    auth, uid = await user(client)
    options = await client.get("/api/v1/resumes/options", headers=auth)
    assert options.json() == {"local_available": False}
    refused = await client.put(
        "/api/v1/me/settings",
        json={"parse_provider": "local", "delete_original_after_parse": False},
        headers=auth,
    )
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "local_unavailable"
    assert refused.json()["error"]["message"] == "Not available on this setup yet."
    # Groq still works, and "local" after needs_choice is refused the same way.
    await choose(client, auth)
    from app.resume import rules as resume_rules

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(resume_rules, "candidate_name", lambda *_: None)
        status = await parsed(client, auth, uid, llm_factory=lambda *_: (object(), ""))
    assert status["status"] == "needs_choice"
    url = f"/api/v1/resumes/{status['resume_id']}/continue"
    refused = await client.post(url, json={"choice": "local"}, headers=auth)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "local_unavailable"


async def test_a_saved_local_choice_can_still_change_other_settings(
    client: httpx.AsyncClient, local_model: dict[str, bool]
) -> None:
    from app.resume import local

    auth, _ = await user(client)
    await choose(client, auth, "local")
    local_model["up"] = False
    local.reset()
    kept = await client.put(
        "/api/v1/me/settings",
        json={"parse_provider": "local", "delete_original_after_parse": True},
        headers=auth,
    )
    assert kept.status_code == 200
    # ...but an upload with it is refused, not parsed with rules only.
    refused = await upload(client, auth)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "local_unavailable"


async def test_try_again_on_this_server_is_refused_once_the_local_model_is_gone(
    client: httpx.AsyncClient,
    pool: FakePool,
    monkeypatch: pytest.MonkeyPatch,
    local_model: dict[str, bool],
) -> None:
    from app.resume import local

    auth, uid = await user(client)
    await choose(client, auth, "local")

    async def hang(*_: Any, **__: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(get_settings(), "resume_parse_timeout_local_seconds", 0.2)
    monkeypatch.setattr(resume_pipeline, "run", hang)
    status = await parsed(client, auth, uid)
    local_model["up"] = False
    local.reset()
    url = f"/api/v1/resumes/{status['resume_id']}/retry"
    refused = await client.post(url, json={}, headers=auth)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "local_unavailable"
    # Switching to Groq still works.
    switched = await client.post(url, json={"switch_to_groq": True}, headers=auth)
    assert switched.status_code == 200 and switched.json()["provider"] == "groq"


async def test_settings_start_empty_and_round_trip(client: httpx.AsyncClient) -> None:
    auth, _ = await user(client)
    got = (await client.get("/api/v1/me/settings", headers=auth)).json()
    assert got == {"parse_provider": None, "delete_original_after_parse": False}
    await choose(client, auth, "local", True)
    got = (await client.get("/api/v1/me/settings", headers=auth)).json()
    assert got == {"parse_provider": "local", "delete_original_after_parse": True}
    bad = await client.put("/api/v1/me/settings", json={"parse_provider": "gemini"}, headers=auth)
    assert bad.status_code == 422


async def test_upload_needs_a_consent_choice_first(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, _ = await user(client)
    response = await upload(client, auth)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "consent_required"
    assert pool.jobs == []


async def test_upload_is_stored_encrypted_and_queued(
    client: httpx.AsyncClient, pool: FakePool, session: AsyncSession
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    response = await upload(client, auth)
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "queued"
    assert pool.jobs == [
        (
            "parse_resume",
            str(uid),
            body["parse_id"],
            None,
            resume_store.job_id(uid, uuid.UUID(body["parse_id"])),
        )
    ]
    row = await session.scalar(select(Resume).where(Resume.id == uuid.UUID(body["resume_id"])))
    assert row is not None and row.file_key is not None and row.status == "pending"
    on_disk = (storage.storage_dir() / f"{row.file_key}.bin").read_bytes()
    original = (FIXTURES / "single.pdf").read_bytes()
    assert original[:64] not in on_disk  # encrypted at rest
    assert storage.read_file(uid, row.file_key) == original


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\0" * 400, "wrong_type"),
        (b"%PDF-1.4\n" + b"%" * (5 * 1024 * 1024 + 10), "too_big"),
    ],
)
async def test_bad_files_are_refused_at_upload(
    client: httpx.AsyncClient, pool: FakePool, data: bytes, reason: str
) -> None:
    auth, _ = await user(client)
    await choose(client, auth)
    response = await upload(client, auth, "x.pdf", data)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "resume_rejected" and error["details"][0]["reason"] == reason
    assert pool.jobs == []


async def test_upload_rate_limit(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "rate_limit_resume_uploads_per_minute", 2)
    auth, _ = await user(client)
    await choose(client, auth)
    codes = [(await upload(client, auth)).status_code for _ in range(3)]
    assert codes == [202, 202, 429]


# ------------------------------------------------------------------------- the job


async def test_parse_reaches_review_with_suggestions_and_text(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    status = await parsed(client, auth, uid)
    assert status["status"] == "reviewing"
    assert status["result"]["notes"] == ["llm_skipped_by_choice"]
    text = status["text"]
    for item in status["result"]["items"]:
        if item["span"]:
            assert text[item["span"]["start"] : item["span"]["end"]] == item["quote"]
    assert status["high_confidence"] + status["low_confidence"] == len(status["result"]["items"])


async def test_a_refused_file_fails_with_its_reason_and_the_file_is_deleted(
    client: httpx.AsyncClient, pool: FakePool, session: AsyncSession
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    status = await parsed(client, auth, uid, "image-only.pdf")
    assert (status["status"], status["reason"]) == ("failed", "scanned")
    assert "scan" in status["message"]
    assert list(Path(get_settings().resume_storage_dir).iterdir()) == []


async def test_a_timeout_fails_and_never_switches_provider(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth, uid = await user(client)
    await choose(client, auth, "local")
    seen: list[str] = []

    def slow(consent: str, *_: Any) -> tuple[Any, str]:
        seen.append(consent)
        return None, ""

    async def hang(*_: Any, **__: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(get_settings(), "resume_parse_timeout_local_seconds", 0.2)
    monkeypatch.setattr(resume_pipeline, "run", hang)
    status = await parsed(client, auth, uid, llm_factory=slow)
    assert (status["status"], status["reason"], status["provider"]) == (
        "failed",
        "timeout",
        "local",
    )
    assert seen == ["local"]
    # "Try again" keeps the choice; "Switch to Groq" changes it only when asked.
    again = await client.post(f"/api/v1/resumes/{status['resume_id']}/retry", json={}, headers=auth)
    assert again.json()["provider"] == "local"
    settings = (await client.get("/api/v1/me/settings", headers=auth)).json()
    assert settings["parse_provider"] == "local"


async def test_retry_with_switch_to_groq_changes_the_saved_choice(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth, uid = await user(client)
    await choose(client, auth, "local")

    async def hang(*_: Any, **__: Any) -> None:
        await asyncio.sleep(5)

    monkeypatch.setattr(get_settings(), "resume_parse_timeout_local_seconds", 0.2)
    monkeypatch.setattr(resume_pipeline, "run", hang)
    status = await parsed(client, auth, uid)
    switched = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/retry", json={"switch_to_groq": True}, headers=auth
    )
    assert switched.status_code == 200 and switched.json()["provider"] == "groq"
    assert (await client.get("/api/v1/me/settings", headers=auth)).json()[
        "parse_provider"
    ] == "groq"
    assert pool.jobs[-1][3] is None


async def test_retry_is_refused_for_a_file_problem(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    status = await parsed(client, auth, uid, "password.pdf")
    assert status["reason"] == "encrypted"
    response = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/retry", json={}, headers=auth
    )
    assert response.status_code == 409


async def test_needs_choice_and_continue(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.resume import rules as resume_rules

    auth, uid = await user(client)
    await choose(client, auth)
    monkeypatch.setattr(resume_rules, "candidate_name", lambda *_: None)

    class Never:
        async def complete_structured(self, *_: Any, **__: Any) -> Any:
            raise AssertionError("no LLM call before the user's choice")

    status = await parsed(client, auth, uid, llm_factory=lambda *_: (Never(), ""))
    assert (status["status"], status["reason"]) == ("needs_choice", "name_not_found")
    early = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/confirm", json={"items": []}, headers=auth
    )
    assert early.status_code == 409
    response = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/continue",
        json={"choice": "rules_only"},
        headers=auth,
    )
    assert response.status_code == 200 and response.json()["status"] == "queued"
    assert pool.jobs[-1][3] == "rules_only"
    state = await jobs.parse_resume({}, str(uid), status["parse_id"], "rules_only", today=TODAY)
    assert state == "reviewing"
    again = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/continue", json={"choice": "continue"}, headers=auth
    )
    assert again.status_code == 409


async def test_choosing_local_after_needs_choice_applies_to_that_parse_only(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.resume import rules as resume_rules

    auth, uid = await user(client)
    await choose(client, auth)
    monkeypatch.setattr(resume_rules, "candidate_name", lambda *_: None)
    seen: list[str] = []

    def record(consent: str, *_: Any) -> tuple[None, str]:
        seen.append(consent)
        return None, "llm_unavailable"

    status = await parsed(client, auth, uid, llm_factory=lambda *_: (object(), ""))
    assert status["status"] == "needs_choice"
    await jobs.parse_resume(
        {}, str(uid), status["parse_id"], "local", llm_factory=record, today=TODAY
    )
    assert seen == ["local"]
    assert (await client.get("/api/v1/me/settings", headers=auth)).json()[
        "parse_provider"
    ] == "groq"


async def test_local_after_needs_choice_reads_with_the_local_model_without_asking_again(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a local model running, "Read it on this server only" must not stop at the
    name question again: nothing leaves the server, so there is nothing to hide."""
    from app.core.llm.types import Completion
    from app.resume import llm as resume_llm
    from app.resume import rules as resume_rules

    class Local:
        name, model = "ollama", "local-model"
        calls = 0

        async def complete(self, *_: Any, **__: Any) -> Completion:
            Local.calls += 1
            return Completion(text='{"jobs": []}', prompt_tokens=1, completion_tokens=1)

    auth, uid = await user(client)
    await choose(client, auth)
    monkeypatch.setattr(resume_rules, "candidate_name", lambda *_: None)

    def factory(consent: str, settings: Any, *_: Any) -> tuple[Any, str]:
        provider: Any = Local() if consent == "local" else object()
        return resume_llm.build_client([provider], settings), ""

    status = await parsed(client, auth, uid, llm_factory=factory)
    assert status["status"] == "needs_choice"
    state = await jobs.parse_resume(
        {}, str(uid), status["parse_id"], "local", llm_factory=factory, today=TODAY
    )
    assert state == "reviewing"
    assert Local.calls == 1


async def test_a_parse_deleted_while_running_ends_quietly(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    accepted = (await upload(client, auth)).json()
    real_run = resume_pipeline.run

    async def delete_then_run(*args: Any, **kwargs: Any) -> Any:
        await client.delete("/api/v1/resumes/pending", headers=auth)
        return await real_run(*args, **kwargs)

    monkeypatch.setattr(resume_pipeline, "run", delete_then_run)
    state = await jobs.parse_resume(
        {}, str(uid), accepted["parse_id"], llm_factory=rules_only, today=TODAY
    )
    assert state == "gone"
    assert list(Path(get_settings().resume_storage_dir).iterdir()) == []


async def test_a_stale_parse_is_failed_as_interrupted(
    client: httpx.AsyncClient, pool: FakePool, session: AsyncSession
) -> None:
    auth, _ = await user(client)
    await choose(client, auth)
    accepted = (await upload(client, auth)).json()
    row = await session.scalar(
        select(ResumeParse).where(ResumeParse.id == uuid.UUID(accepted["parse_id"]))
    )
    assert row is not None
    row.status, row.started_at = "extracting", datetime.now(UTC) - timedelta(minutes=11)
    await session.commit()
    assert await resume_store.fail_stale(session, minutes=10) == 1
    status = (
        await client.get(f"/api/v1/resumes/{accepted['resume_id']}/parse", headers=auth)
    ).json()
    assert (status["status"], status["reason"]) == ("failed", "worker_restart")


async def test_a_queued_parse_whose_job_is_gone_fails_and_can_be_retried(
    client: httpx.AsyncClient, pool: FakePool, session: AsyncSession
) -> None:
    from app.core.redis import redis

    auth, uid = await user(client)
    await choose(client, auth)
    accepted = (await upload(client, auth)).json()
    jid = resume_store.job_id(uid, uuid.UUID(accepted["parse_id"]))
    # A job still in Redis: the parse is only waiting.
    await redis.set(f"arq:job:{jid}", b"x", ex=60)
    try:
        assert await resume_store.fail_stale(session, minutes=10, redis=redis) == 0
    finally:
        await redis.delete(f"arq:job:{jid}")
    # The fake pool put nothing in Redis: the job is gone. The first sighting only
    # notes it (the parse may be being queued right now); the next run fails it.
    assert await resume_store.fail_stale(session, minutes=10, redis=redis) == 0
    assert await resume_store.fail_stale(session, minutes=10, redis=redis) == 1
    url = f"/api/v1/resumes/{accepted['resume_id']}"
    status = (await client.get(f"{url}/parse", headers=auth)).json()
    assert (status["status"], status["reason"]) == ("failed", "worker_restart")
    retried = await client.post(f"{url}/retry", json={}, headers=auth)
    assert retried.status_code == 200 and retried.json()["status"] == "queued"


async def test_an_upload_the_queue_refuses_fails_at_once_and_can_be_retried(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def down() -> FakePool:
        raise ConnectionError("redis down")

    auth, _ = await user(client)
    await choose(client, auth)
    monkeypatch.setattr(resumes_api, "queue", down)
    response = await upload(client, auth)
    assert response.status_code == 202 and response.json()["status"] == "failed"
    url = f"/api/v1/resumes/{response.json()['resume_id']}"
    status = (await client.get(f"{url}/parse", headers=auth)).json()
    assert (status["status"], status["reason"]) == ("failed", "worker_restart")
    monkeypatch.setattr(resumes_api, "queue", lambda: _pool(pool))
    retried = await client.post(f"{url}/retry", json={}, headers=auth)
    assert retried.status_code == 200 and retried.json()["status"] == "queued"
    assert len(pool.jobs) == 1


async def _pool(pool: FakePool) -> FakePool:
    return pool


async def test_a_second_upload_at_the_same_moment_is_a_conflict(
    client: httpx.AsyncClient, pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.exc import IntegrityError

    auth, _ = await user(client)
    await choose(client, auth)
    real_commit = AsyncSession.commit

    async def racing_commit(self: AsyncSession) -> None:
        # The other request's pending resume wins the unique index first.
        if any(isinstance(obj, ResumeParse) for obj in self.new):
            raise IntegrityError("insert", {}, Exception("uq_resumes_user_pending"))
        await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", racing_commit)
    response = await upload(client, auth)
    monkeypatch.setattr(AsyncSession, "commit", real_commit)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "conflict"
    assert list(Path(get_settings().resume_storage_dir).iterdir()) == []


# ------------------------------------------------------------------ review, confirm


def _all_kept(status: dict[str, Any]) -> dict[str, Any]:
    return {
        "items": [
            {"id": i["id"], "field": i["field"], "value": i["value"]}
            for i in status["result"]["items"]
        ]
    }


async def test_confirm_needs_every_suggestion_checked(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    status = await parsed(client, auth, uid)
    rid = status["resume_id"]
    only_high = {
        "items": [
            {"id": i["id"], "field": i["field"], "value": i["value"]}
            for i in status["result"]["items"]
            if i["confidence"] == "high"
        ]
    }
    if len(only_high["items"]) < len(status["result"]["items"]):
        response = await client.post(f"/api/v1/resumes/{rid}/confirm", json=only_high, headers=auth)
        assert response.status_code == 400
        assert "still need checking" in response.json()["error"]["message"]
    unknown = {"items": [{"id": "zz9", "field": "skill", "value": "SQL"}]}
    assert (
        await client.post(f"/api/v1/resumes/{rid}/confirm", json=unknown, headers=auth)
    ).status_code == 400


async def test_confirm_writes_the_profile_and_keeps_preferences(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    await client.put(
        "/api/v1/profile",
        json={
            "version": 2,
            "profile": {
                "skills": ["Excel"],
                "preferences": {"countries": ["IN"], "seniority": ["lead"]},
            },
            "rules": [{"kind": "work_eligibility", "country": "IN"}],
            "updated_at": "2026-12-01T00:00:00Z",
        },
        headers=auth,
    )
    status = await parsed(client, auth, uid)
    body = _all_kept(status)
    skills = [i for i in body["items"] if i["field"] == "skill"]
    body["removed"] = [skills[0]["id"]]
    body["items"] = [i for i in body["items"] if i["id"] != skills[0]["id"]]
    body["items"].append({"id": None, "field": "skill", "value": "Tableau"})
    response = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/confirm", json=body, headers=auth
    )
    assert response.status_code == 200, response.text
    profile = response.json()
    assert skills[0]["value"] not in profile["profile"]["skills"]
    assert "Tableau" in profile["profile"]["skills"] and "Excel" not in profile["profile"]["skills"]
    assert profile["profile"]["preferences"]["countries"] == ["IN"]
    # A confirmed level is added to the levels the user picked; it never replaces them.
    seniority = profile["profile"]["preferences"]["seniority"]
    assert seniority[0] == "lead"
    levels = [i["value"] for i in body["items"] if i["field"] == "level"]
    assert all(level in seniority for level in levels)
    assert [r["kind"] for r in profile["rules"]] == ["work_eligibility"]
    summary = (await client.get("/api/v1/resumes", headers=auth)).json()
    assert summary["confirmed_id"] == status["resume_id"] and summary["has_original"]
    assert summary["confirmed_filename"] == "single.pdf" and summary["pending_id"] is None
    # Keep-or-delete the original, later.
    assert (await client.delete("/api/v1/resumes/original", headers=auth)).status_code == 204
    assert (await client.get("/api/v1/resumes", headers=auth)).json()["has_original"] is False
    assert list(Path(get_settings().resume_storage_dir).iterdir()) == []


async def test_delete_original_after_parse_setting(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth, uid = await user(client)
    await choose(client, auth, delete_original=True)
    status = await parsed(client, auth, uid)
    response = await client.post(
        f"/api/v1/resumes/{status['resume_id']}/confirm", json=_all_kept(status), headers=auth
    )
    assert response.status_code == 200
    assert (await client.get("/api/v1/resumes", headers=auth)).json()["has_original"] is False
    assert list(Path(get_settings().resume_storage_dir).iterdir()) == []


async def test_a_new_confirmation_replaces_the_old_resume(
    client: httpx.AsyncClient, pool: FakePool, session: AsyncSession
) -> None:
    auth, uid = await user(client)
    await choose(client, auth)
    for name in ("single.pdf", "tables.docx"):
        status = await parsed(client, auth, uid, name)
        response = await client.post(
            f"/api/v1/resumes/{status['resume_id']}/confirm", json=_all_kept(status), headers=auth
        )
        assert response.status_code == 200, response.text
    rows = (await session.scalars(select(Resume).where(Resume.user_id == uid))).all()
    assert [r.status for r in rows] == ["confirmed"]
    assert len(list(Path(get_settings().resume_storage_dir).iterdir())) == 1


# -------------------------------------------------------------------- isolation, logs


async def test_another_user_cannot_see_or_touch_a_resume(
    client: httpx.AsyncClient, pool: FakePool
) -> None:
    auth_a, uid_a = await user(client, "a@example.com")
    auth_b, _ = await user(client, "b@example.com")
    await choose(client, auth_a)
    status = await parsed(client, auth_a, uid_a)
    rid = status["resume_id"]
    assert (await client.get(f"/api/v1/resumes/{rid}/parse", headers=auth_b)).status_code == 404
    assert (
        await client.post(f"/api/v1/resumes/{rid}/confirm", json=_all_kept(status), headers=auth_b)
    ).status_code == 404
    assert (
        await client.post(f"/api/v1/resumes/{rid}/retry", json={}, headers=auth_b)
    ).status_code == 404
    assert (await client.get("/api/v1/resumes", headers=auth_b)).json()["pending_id"] is None
    # B running A's parse id through the job finds nothing.
    other = await jobs.parse_resume({}, str(uuid.uuid4()), status["parse_id"], today=TODAY)
    assert other == "gone"


async def test_logs_never_carry_resume_text(
    client: httpx.AsyncClient, pool: FakePool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    auth, uid = await user(client)
    await choose(client, auth)
    status = await parsed(client, auth, uid)
    await parsed(client, auth, uid, "image-only.pdf")
    logged = "\n".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    text = status["text"]
    for line in text.splitlines():
        if len(line.strip()) >= 12:
            assert line.strip() not in logged, line
    from app.resume.rules import contacts

    for found in contacts(text):
        assert text[found.start : found.end] not in logged


async def test_the_llm_call_is_traced_masked(client: httpx.AsyncClient, pool: FakePool) -> None:
    from app.core import tracing
    from app.core.llm.types import Completion
    from app.resume import llm as resume_llm
    from tests.test_tracing import FakeTracer

    class Groq:
        name, model = "groq", "groq-model"

        async def complete(self, *_: Any, **__: Any) -> Completion:
            return Completion(text='{"jobs": []}', prompt_tokens=1, completion_tokens=1)

    fake = FakeTracer()
    tracing.set_tracer(fake)
    try:
        auth, uid = await user(client)
        await choose(client, auth)
        status = await parsed(
            client,
            auth,
            uid,
            llm_factory=lambda _c, settings, *_: (
                resume_llm.build_client([Groq()], settings),
                "",
            ),
        )
    finally:
        tracing.set_tracer(tracing.NullTracer())
    assert status["status"] == "reviewing"
    [trace] = fake.traces
    assert trace["user"] == tracing.user_hash(uid)
    assert trace["input"].startswith("[personal: ") and trace["output"] == "[personal: 12 chars]"
    assert trace["metadata"]["provider"] == "groq"
    assert trace["metadata"]["parse_id"] == status["parse_id"]
