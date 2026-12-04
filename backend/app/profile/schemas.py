"""The stored profile and job feedback, as the API takes and returns them.

`StoredProfile` is the 5a browser document (frontend/src/lib/profile/model.ts) at
version 2: the field is a real property of the profile (version 1 sent it as `query`),
and the minimum salary is a `min_salary` rule in the user's own currency (version 1 kept
it beside a converted `min_salary_usd` rule). The browser migrates version 1 itself
before it uploads, validated against this schema.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.retrieval.rules import DealbreakerRule, require_supported_currencies
from app.retrieval.scoring import SearchProfile

PROFILE_SCHEMA_VERSION = 2


class StoredProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[2] = 2
    profile: SearchProfile
    rules: list[DealbreakerRule] = Field(default_factory=list, max_length=20)
    updated_at: datetime = Field(description="Set by the server when it saves the profile")


class ProfileUpdate(StoredProfile):
    """PUT /profile: a stored profile whose salary currency is in today's rate table.
    (Reading is lenient, so a profile stored before a currency left the table still
    loads; the page then asks for the minimum again.)"""

    rules: Annotated[list[DealbreakerRule], AfterValidator(require_supported_currencies)] = Field(
        default_factory=list, max_length=20
    )


DismissReason = Literal["wrong_level", "location", "salary", "company", "other"]


class JobFeedbackItem(BaseModel):
    """A saved / not-for-me mark. Shaped like the 5a browser record."""

    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    action: Literal["saved", "dismissed"]
    reason: DismissReason | None = None
    note: str | None = Field(default=None, max_length=200)
    created_at: datetime = Field(description="When the user made the mark; newest wins")

    @model_validator(mode="after")
    def _consistent(self) -> "JobFeedbackItem":
        if self.action == "saved" and (self.reason is not None or self.note is not None):
            raise ValueError("a saved job has no reason or note")
        if self.action == "dismissed" and self.reason is None:
            raise ValueError("say why the job is not for you")
        if self.note is not None:
            self.note = " ".join(self.note.split()) or None
        if self.note is not None and self.reason != "other":
            raise ValueError("a note goes with the reason `other`")
        return self


class FeedbackImport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[JobFeedbackItem] = Field(max_length=500)


class DeletionReport(BaseModel):
    """What "Delete my data" removed, so the page can say so."""

    profile: int = Field(description="Stored profiles removed (0 or 1)")
    feedback: int = Field(description="Saved / not-for-me marks removed")
    tasks: int = Field(description="Background task records removed")
    resumes: int = Field(default=0, description="Uploaded resumes removed (pending and confirmed)")
    resume_files: int = Field(default=0, description="Original resume files removed")
    other_rows: int = Field(description="Rows of any other kind removed")
    cached_items: int = Field(description="Cached searches, quotas and counters removed")
    account_deleted: bool
