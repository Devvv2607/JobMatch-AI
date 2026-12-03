"""Reading and writing a user's stored profile and job feedback, encrypted at rest.

Every row is read through `scoped()` (app/core/scoping.py), and every blob is bound to
its table and user (and job), so one user's blob cannot be read as another's.
"""

import uuid
from datetime import UTC, datetime

from pydantic import ValidationError
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import DecryptionError, aad_for, keyring
from app.core.errors import AppError
from app.core.scoping import scoped
from app.models import CandidateProfile, JobFeedback
from app.profile.schemas import PROFILE_SCHEMA_VERSION, JobFeedbackItem, StoredProfile


class UnreadableDataError(AppError):
    """Stored data this server cannot decrypt or no longer understands. Never includes
    the data."""

    status_code = 500
    code = "stored_data_unreadable"


def _profile_aad(user_id: uuid.UUID) -> bytes:
    return aad_for(CandidateProfile.__tablename__, user_id)


def _feedback_aad(user_id: uuid.UUID, job_id: uuid.UUID) -> bytes:
    return aad_for(JobFeedback.__tablename__, user_id, job_id)


async def load_profile(session: AsyncSession, user_id: uuid.UUID) -> StoredProfile | None:
    row = await session.scalar(scoped(CandidateProfile, user_id))
    if row is None:
        return None
    try:
        data = keyring().decrypt_json(row.data_encrypted, _profile_aad(user_id))
        return StoredProfile.model_validate(data)
    except (DecryptionError, ValidationError, ValueError) as exc:
        raise UnreadableDataError(
            "Your saved profile can't be read on this server. Save it again from the profile page."
        ) from exc


async def save_profile(
    session: AsyncSession, user_id: uuid.UUID, profile: StoredProfile
) -> StoredProfile:
    """Replaces the user's profile. The server sets `updated_at`."""
    stored = profile.model_copy(update={"updated_at": datetime.now(UTC)})
    blob = keyring().encrypt_json(stored.model_dump(mode="json"), _profile_aad(user_id))
    await session.execute(
        insert(CandidateProfile)
        .values(user_id=user_id, schema_version=PROFILE_SCHEMA_VERSION, data_encrypted=blob)
        .on_conflict_do_update(
            constraint="uq_candidate_profiles_user_id",
            set_={
                "schema_version": PROFILE_SCHEMA_VERSION,
                "data_encrypted": blob,
                "updated_at": stored.updated_at,
            },
        )
    )
    return stored


async def list_feedback(session: AsyncSession, user_id: uuid.UUID) -> list[JobFeedbackItem]:
    rows = (await session.scalars(scoped(JobFeedback, user_id))).all()
    ring = keyring()
    items: list[JobFeedbackItem] = []
    for row in rows:
        try:
            data = ring.decrypt_json(row.data_encrypted, _feedback_aad(user_id, row.job_id))
            items.append(JobFeedbackItem.model_validate(data))
        except (DecryptionError, ValidationError, ValueError) as exc:
            raise UnreadableDataError("Your saved jobs can't be read on this server.") from exc
    return sorted(items, key=lambda item: item.created_at, reverse=True)


async def upsert_feedback(
    session: AsyncSession, user_id: uuid.UUID, items: list[JobFeedbackItem]
) -> int:
    """Stores each mark unless the user already has a newer one for that job (newest
    wins, so a browser import cannot overwrite a later change). Returns how many were
    written."""
    latest: dict[uuid.UUID, JobFeedbackItem] = {}
    for item in items:
        if item.job_id not in latest or item.created_at > latest[item.job_id].created_at:
            latest[item.job_id] = item
    ring = keyring()
    written = 0
    for item in latest.values():
        blob = ring.encrypt_json(item.model_dump(mode="json"), _feedback_aad(user_id, item.job_id))
        result = await session.execute(
            insert(JobFeedback)
            .values(
                user_id=user_id,
                job_id=item.job_id,
                data_encrypted=blob,
                marked_at=item.created_at,
            )
            .on_conflict_do_update(
                constraint="uq_job_feedback_user_job",
                set_={"data_encrypted": blob, "marked_at": item.created_at},
                where=JobFeedback.marked_at <= item.created_at,
            )
        )
        written += result.rowcount or 0  # type: ignore[attr-defined]
    return written


async def delete_feedback(session: AsyncSession, user_id: uuid.UUID, job_id: uuid.UUID) -> None:
    await session.execute(
        delete(JobFeedback).where(JobFeedback.user_id == user_id, JobFeedback.job_id == job_id)
    )
