"""The signed-in user's stored profile and their saved / not-for-me marks."""

import uuid

from fastapi import APIRouter, Depends, status

from app.api.deps import CurrentUser, DbSession, rate_limit_user
from app.core.errors import ErrorEnvelope, NotFoundError
from app.profile import store
from app.profile.schemas import FeedbackImport, JobFeedbackItem, ProfileUpdate, StoredProfile

router = APIRouter(tags=["profile"], dependencies=[Depends(rate_limit_user)])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorEnvelope},
    429: {"model": ErrorEnvelope},
    503: {"model": ErrorEnvelope, "description": "Saving profiles is switched off (no key)"},
}


class NoProfileError(NotFoundError):
    code = "no_profile"


@router.get("/profile", responses={**_ERRORS, 404: {"model": ErrorEnvelope}})
async def get_profile(user: CurrentUser, session: DbSession) -> StoredProfile:
    """The stored profile and dealbreakers. 404 (`no_profile`) when there is none yet."""
    profile = await store.load_profile(session, user.id)
    if profile is None:
        raise NoProfileError("No profile yet")
    return profile


@router.put("/profile", responses={**_ERRORS, 422: {"model": ErrorEnvelope}})
async def put_profile(body: ProfileUpdate, user: CurrentUser, session: DbSession) -> StoredProfile:
    """Replace the stored profile (the whole document). Stored encrypted. The server sets
    `updated_at`. A salary currency must be in the rate table (GET /api/v1/fx)."""
    return await store.save_profile(session, user.id, body)


@router.post("/profile/normalized", responses={**_ERRORS, 422: {"model": ErrorEnvelope}})
async def normalize_profile(body: StoredProfile, user: CurrentUser) -> StoredProfile:
    """A profile as the server would store it (whitespace collapsed, country names as
    codes, defaults filled in), without storing it. The sign-in prompt compares this
    echo of the browser's copy with the account's, so identical answers never ask the
    user to pick one."""
    return body


@router.get("/feedback", responses=_ERRORS)
async def get_feedback(user: CurrentUser, session: DbSession) -> list[JobFeedbackItem]:
    """Every saved / not-for-me mark, newest first."""
    return await store.list_feedback(session, user.id)


@router.post("/feedback", responses={**_ERRORS, 422: {"model": ErrorEnvelope}})
async def post_feedback(
    body: FeedbackImport, user: CurrentUser, session: DbSession
) -> list[JobFeedbackItem]:
    """Store marks (one, or a browser's whole list when it signs in). Per job the newest
    `created_at` wins, so an older mark never replaces a newer one. Returns every mark."""
    await store.upsert_feedback(session, user.id, body.items)
    return await store.list_feedback(session, user.id)


@router.delete("/feedback/{job_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_ERRORS)
async def delete_feedback(job_id: uuid.UUID, user: CurrentUser, session: DbSession) -> None:
    """Remove the mark on a job (no error if there is none)."""
    await store.delete_feedback(session, user.id, job_id)
