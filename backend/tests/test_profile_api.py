"""GET/PUT /api/v1/profile and the feedback endpoints: stored per user, encrypted, never
readable by another user."""

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CandidateProfile, JobFeedback
from tests.helpers import bearer, register

PROFILE: dict[str, Any] = {
    "version": 2,
    "profile": {
        "field": {"id": "data"},
        "skills": ["Python", "SQL", "Airflow"],
        "years_experience": 2,
        "preferences": {"workplace": ["remote"], "countries": ["IN"], "seniority": ["junior"]},
    },
    "rules": [
        {"kind": "work_eligibility", "country": "IN"},
        {"kind": "min_salary", "amount": 1_200_000, "currency": "INR", "interval": "year"},
    ],
    "updated_at": "2026-12-01T09:00:00Z",
}


async def test_no_profile_yet_is_a_404_with_its_own_code(client: httpx.AsyncClient) -> None:
    auth = bearer(await register(client, "a@example.com"))
    response = await client.get("/api/v1/profile", headers=auth)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "no_profile"


async def test_profile_round_trip_with_the_server_setting_updated_at(
    client: httpx.AsyncClient,
) -> None:
    auth = bearer(await register(client, "a@example.com"))
    put = await client.put("/api/v1/profile", json=PROFILE, headers=auth)
    assert put.status_code == 200, put.text
    saved = put.json()
    assert saved["updated_at"] != PROFILE["updated_at"]
    got = (await client.get("/api/v1/profile", headers=auth)).json()
    assert got == saved
    assert got["profile"]["field"] == {"id": "data", "other": None}
    assert got["rules"][1] == {
        "kind": "min_salary",
        "strict": False,
        "amount": 1_200_000,
        "currency": "INR",
        "interval": "year",
    }

    # PUT replaces the whole document.
    smaller = {**PROFILE, "rules": [], "profile": {"skills": ["Go"]}}
    await client.put("/api/v1/profile", json=smaller, headers=auth)
    got = (await client.get("/api/v1/profile", headers=auth)).json()
    assert got["rules"] == [] and got["profile"]["skills"] == ["Go"]


async def test_the_database_holds_no_profile_text(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    auth = bearer(await register(client, "a@example.com"))
    await client.put("/api/v1/profile", json=PROFILE, headers=auth)
    row = await session.scalar(select(CandidateProfile))
    assert row is not None and row.schema_version == 2
    for word in (b"Airflow", b"Python", b"work_eligibility", b"INR", b"data"):
        assert word not in row.data_encrypted


async def test_one_user_cannot_read_or_overwrite_anothers_profile(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    session_a = await register(client, "a@example.com")
    session_b = await register(client, "b@example.com")
    a, b = bearer(session_a), bearer(session_b)
    await client.put("/api/v1/profile", json=PROFILE, headers=a)
    assert (await client.get("/api/v1/profile", headers=b)).status_code == 404
    await client.put("/api/v1/profile", json={**PROFILE, "profile": {"skills": ["Go"]}}, headers=b)
    got_a = (await client.get("/api/v1/profile", headers=a)).json()
    assert got_a["profile"]["skills"] == ["Python", "SQL", "Airflow"]

    # A's blob copied into B's row does not decrypt there: it is bound to its user.
    rows = {r.user_id: r for r in (await session.scalars(select(CandidateProfile))).all()}
    row_a = rows[uuid.UUID(session_a["user"]["id"])]
    row_b = rows[uuid.UUID(session_b["user"]["id"])]
    row_b.data_encrypted = row_a.data_encrypted
    await session.commit()
    response = await client.get("/api/v1/profile", headers=b)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "stored_data_unreadable"
    assert "Airflow" not in response.text


async def test_the_api_refuses_the_version_1_browser_shape(client: httpx.AsyncClient) -> None:
    auth = bearer(await register(client, "a@example.com"))
    v1 = {
        "version": 1,
        "profile": {"skills": ["Python"]},
        "rules": [{"kind": "min_salary_usd", "amount": 10_000}],
        "query": "Data engineering",
        "min_salary_input": {"currency": "INR", "amount": 12},
        "updated_at": "2026-12-01T09:00:00Z",
    }
    response = await client.put("/api/v1/profile", json=v1, headers=auth)
    assert response.status_code == 422


async def test_profile_endpoints_need_sign_in(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/profile")).status_code == 401
    assert (await client.put("/api/v1/profile", json=PROFILE)).status_code == 401
    assert (await client.get("/api/v1/feedback")).status_code == 401


def _mark(job_id: str, at: str, action: str = "saved", **extra: Any) -> dict[str, Any]:
    return {"job_id": job_id, "action": action, "created_at": at, **extra}


async def test_feedback_newest_mark_wins_per_job(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    auth = bearer(await register(client, "a@example.com"))
    job, other = str(uuid.uuid4()), str(uuid.uuid4())
    first = await client.post(
        "/api/v1/feedback",
        json={
            "items": [
                _mark(job, "2026-12-02T10:00:00Z", "dismissed", reason="salary"),
                _mark(other, "2026-12-01T10:00:00Z"),
            ]
        },
        headers=auth,
    )
    assert first.status_code == 200, first.text
    # An older mark for the same job (a browser import) does not replace the newer one.
    older = await client.post(
        "/api/v1/feedback",
        json={"items": [_mark(job, "2026-12-01T09:00:00Z")]},
        headers=auth,
    )
    marks = {m["job_id"]: m for m in older.json()}
    assert marks[job]["action"] == "dismissed" and marks[job]["reason"] == "salary"
    # A newer one does.
    newer = await client.post(
        "/api/v1/feedback",
        json={
            "items": [
                _mark(job, "2026-12-03T09:00:00Z", "dismissed", reason="other", note=" too  far ")
            ]
        },
        headers=auth,
    )
    marks = {m["job_id"]: m for m in newer.json()}
    assert marks[job]["reason"] == "other" and marks[job]["note"] == "too far"
    assert [m["job_id"] for m in newer.json()] == [job, other]  # newest first

    row = await session.scalar(select(JobFeedback).where(JobFeedback.job_id == uuid.UUID(job)))
    assert row is not None and b"too far" not in row.data_encrypted

    assert (await client.delete(f"/api/v1/feedback/{job}", headers=auth)).status_code == 204
    left = (await client.get("/api/v1/feedback", headers=auth)).json()
    assert [m["job_id"] for m in left] == [other]


async def test_feedback_is_validated_like_the_browser_record(client: httpx.AsyncClient) -> None:
    auth = bearer(await register(client, "a@example.com"))
    job = str(uuid.uuid4())
    bad = [
        _mark(job, "2026-12-01T00:00:00Z", "dismissed"),  # no reason
        _mark(job, "2026-12-01T00:00:00Z", "saved", reason="salary"),
        _mark(job, "2026-12-01T00:00:00Z", "dismissed", reason="salary", note="x"),
        _mark(job, "2026-12-01T00:00:00Z", "dismissed", reason="other", note="x" * 201),
    ]
    for item in bad:
        response = await client.post("/api/v1/feedback", json={"items": [item]}, headers=auth)
        assert response.status_code == 422, item


async def test_one_users_feedback_is_invisible_to_another(client: httpx.AsyncClient) -> None:
    a = bearer(await register(client, "a@example.com"))
    b = bearer(await register(client, "b@example.com"))
    job = str(uuid.uuid4())
    await client.post(
        "/api/v1/feedback", json={"items": [_mark(job, "2026-12-01T00:00:00Z")]}, headers=a
    )
    assert (await client.get("/api/v1/feedback", headers=b)).json() == []
    await client.delete(f"/api/v1/feedback/{job}", headers=b)
    assert len((await client.get("/api/v1/feedback", headers=a)).json()) == 1


async def test_fx_rates_are_public_and_come_from_the_one_table(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/fx")
    assert response.status_code == 200
    body = response.json()
    assert body["as_of"] == "2026-11-16"
    assert body["usd_per_unit"]["USD"] == 1.0
    assert round(1 / body["usd_per_unit"]["INR"], 2) == 93.93
    assert body["intervals"] == ["year", "month"]


async def _store_with_retired_currency(session: AsyncSession, user: dict[str, Any]) -> None:
    """A profile saved while "XYZ" was in the rate table, which no longer has it."""
    from app.profile import store
    from app.profile.schemas import StoredProfile

    retired = {
        **PROFILE,
        "rules": [
            {"kind": "work_eligibility", "country": "IN"},
            {"kind": "min_salary", "amount": 50_000, "currency": "XYZ", "interval": "month"},
        ],
    }
    uid = uuid.UUID(user["user"]["id"])
    await store.save_profile(session, uid, StoredProfile.model_validate(retired))
    await session.commit()


async def test_a_profile_whose_salary_currency_left_the_rate_table_still_loads(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    user = await register(client, "a@example.com")
    auth = bearer(user)
    await _store_with_retired_currency(session, user)

    got = await client.get("/api/v1/profile", headers=auth)
    assert got.status_code == 200, got.text
    assert got.json()["rules"][1]["currency"] == "XYZ"

    # Searching skips that rule until it is re-entered; the others still apply.
    from app.api.search import with_stored_profile
    from app.retrieval.schemas import SearchRequest

    request = await with_stored_profile(session, uuid.UUID(user["user"]["id"]), SearchRequest())
    assert [r.kind for r in request.rules] == ["work_eligibility"]

    # Saving it unchanged is refused, with the reason; re-entered, it saves.
    put = await client.put("/api/v1/profile", json=got.json(), headers=auth)
    assert put.status_code == 422
    assert "rate table" in put.text
    fixed = {**got.json(), "rules": [got.json()["rules"][0], PROFILE["rules"][1]]}
    assert (await client.put("/api/v1/profile", json=fixed, headers=auth)).status_code == 200


def test_search_and_explanation_requests_still_refuse_an_unknown_currency() -> None:
    """At the model level: the endpoints build the search engine (model files) before
    FastAPI reports a body error, and CI's backend job has no models."""
    import pydantic

    from app.retrieval.schemas import ExplanationRequest, SearchRequest

    rule = {"kind": "min_salary", "amount": 5, "currency": "XYZ"}
    with pytest.raises(pydantic.ValidationError, match="rate table"):
        SearchRequest.model_validate({"query": "python", "rules": [rule]})
    with pytest.raises(pydantic.ValidationError, match="rate table"):
        ExplanationRequest.model_validate({"job_id": str(uuid.uuid4()), "rules": [rule]})


async def test_normalized_echoes_the_profile_as_it_would_be_stored(
    client: httpx.AsyncClient,
) -> None:
    auth = bearer(await register(client, "a@example.com"))
    messy = {
        **PROFILE,
        "profile": {
            "field": {"id": "other", "other": "  Robotics   software "},
            "skills": ["  Python ", "SQL"],
            "preferences": {"countries": ["india"]},
        },
        "rules": [{"kind": "posted_within_days", "days": 30}],
    }
    response = await client.post("/api/v1/profile/normalized", json=messy, headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["profile"]["field"] == {"id": "other", "other": "Robotics software"}
    assert body["profile"]["skills"] == ["Python", "SQL"]
    assert body["profile"]["preferences"]["countries"] == ["IN"]
    assert body["rules"] == [{"kind": "posted_within_days", "strict": False, "days": 30}]
    # Nothing was stored.
    assert (await client.get("/api/v1/profile", headers=auth)).status_code == 404
