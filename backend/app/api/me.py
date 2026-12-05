"""The signed-in user's settings, and deleting their data or their whole account."""

from fastapi import APIRouter, Depends, Response, status

from app.api.auth import clear_refresh_cookie
from app.api.deps import CurrentUser, DbSession, rate_limit_user
from app.core.errors import ErrorEnvelope
from app.core.redis import redis
from app.privacy.deletion import Deleted, delete_user_data
from app.profile.schemas import DeletionReport
from app.resume.local import require_local
from app.resume.user_settings import UserSettingsDoc, load_settings, save_settings

router = APIRouter(prefix="/me", tags=["me"], dependencies=[Depends(rate_limit_user)])

_ERRORS: dict[int | str, dict[str, object]] = {
    401: {"model": ErrorEnvelope},
    429: {"model": ErrorEnvelope},
}


@router.get("/settings", responses=_ERRORS)
async def get_settings_doc(user: CurrentUser, session: DbSession) -> UserSettingsDoc:
    """Where resumes are read (`parse_provider`: groq, local, or null before the first
    choice) and whether the original file is deleted after a parse is confirmed."""
    return await load_settings(session, user.id)


@router.put(
    "/settings",
    responses={**_ERRORS, 409: {"model": ErrorEnvelope}, 422: {"model": ErrorEnvelope}},
)
async def put_settings_doc(
    body: UserSettingsDoc, user: CurrentUser, session: DbSession
) -> UserSettingsDoc:
    """Replace the settings. A parse already running keeps the provider it started with.
    Choosing `local` while no local model answers is refused (409 `local_unavailable`),
    unless it was already the saved choice."""
    if body.parse_provider == "local":
        saved = await load_settings(session, user.id)
        if saved.parse_provider != "local":
            await require_local()
    await save_settings(session, user.id, body)
    await session.commit()
    return body


def _report(deleted: Deleted) -> DeletionReport:
    rows = dict(deleted.rows)
    profile = rows.pop("candidate_profiles", 0)
    feedback = rows.pop("job_feedback", 0)
    tasks = rows.pop("background_tasks", 0)
    resumes = rows.pop("resumes", 0)
    for login in ("users", "refresh_tokens"):
        rows.pop(login, None)
    return DeletionReport(
        profile=profile,
        feedback=feedback,
        tasks=tasks,
        resumes=resumes,
        resume_files=deleted.files,
        other_rows=sum(rows.values()),
        cached_items=deleted.redis_keys,
        account_deleted=deleted.account,
    )


@router.delete("/data", responses=_ERRORS)
async def delete_my_data(user: CurrentUser, session: DbSession) -> DeletionReport:
    """Delete everything stored about the user (profile, dealbreakers, saved and
    not-for-me marks, resumes and their files, parses, settings, task records, cached
    searches) and keep the account, so they stay
    signed in."""
    return _report(await delete_user_data(session, redis, user.id, account=False))


@router.delete("", status_code=status.HTTP_204_NO_CONTENT, responses=_ERRORS)
async def delete_my_account(user: CurrentUser, session: DbSession, response: Response) -> None:
    """Delete the account and everything stored about it. Signs out everywhere: every
    refresh token goes with the account. Cannot be undone."""
    await delete_user_data(session, redis, user.id, account=True)
    clear_refresh_cookie(response)
