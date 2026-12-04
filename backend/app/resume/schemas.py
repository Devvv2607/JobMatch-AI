"""Parse results and the resume API's shapes (docs/briefs/phase-5c.md §3).

Every extracted fact is an `Item` with its source span in the resume's canonical text.
Items are suggestions until the user confirms them; only confirmed items reach the
profile and `resume_spans`.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.resume.user_settings import ParseProvider

ItemField = Literal[
    "skill",
    "title",
    "employer",
    "date_range",
    "years",
    "internship_years",
    "degree",
    "institution",
    "graduation_year",
    "level",
    "field",
]
# Fields the profile takes (the rest are kept as spans for Phase 6).
PROFILE_FIELDS = frozenset({"skill", "years", "level", "field"})
Source = Literal["rule", "llm", "user"]
Confidence = Literal["high", "low"]
HiddenKind = Literal["white", "tiny", "off_page", "invisible", "vanish"]


class Span(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def _ordered(self) -> "Span":
        if self.end <= self.start:
            raise ValueError("a span ends after it starts")
        return self


class Item(BaseModel):
    """One suggested fact. `span`/`quote` are None only for a field the user added by
    hand, or a derived value (total years) whose evidence is in `evidence`."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(max_length=16)
    field: ItemField
    value: str = Field(max_length=200)
    quote: str | None = Field(default=None, max_length=400)
    span: Span | None = None
    # Spans a derived value rests on (the date ranges behind total years).
    evidence: list[Span] = Field(default_factory=list, max_length=40)
    source: Source
    confidence: Confidence
    # Why an item is low confidence, for the review screen: "span_corrected",
    # "not_found" (quote not in the resume), "llm_only", "rules_disagree".
    note: str | None = Field(default=None, max_length=32)
    # Items of one job or education entry share a group ("job1", "edu1").
    group: str | None = Field(default=None, max_length=16)


class HiddenFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: HiddenKind
    span: Span
    # The hidden text itself, shown only behind the review screen's "Show it" toggle.
    text: str = Field(max_length=400)


class ParseResult(BaseModel):
    """What a parse produced, waiting for review. Stored encrypted."""

    model_config = ConfigDict(extra="forbid")

    items: list[Item] = Field(default_factory=list)
    hidden: list[HiddenFinding] = Field(default_factory=list)
    # "llm_unavailable" (rule-based fields only), "llm_skipped_by_choice",
    # "llm_invalid_output".
    notes: list[str] = Field(default_factory=list)
    pages: int = 0
    text_chars: int = 0


ParseState = Literal["queued", "extracting", "needs_choice", "reviewing", "failed", "confirmed"]


class ParseStatusOut(BaseModel):
    """GET /resumes/{id}/parse."""

    resume_id: uuid.UUID
    parse_id: uuid.UUID
    status: ParseState
    step: Literal["text", "details"] | None = None
    reason: str | None = Field(default=None, description="Reason code when failed or needs_choice")
    message: str | None = Field(default=None, description="The plain message for the reason")
    provider: ParseProvider
    llm_provider: str | None = None
    expires_at: datetime
    # Only when reviewing: the suggestions and the text they point into.
    result: ParseResult | None = None
    text: str | None = None
    high_confidence: int = 0
    low_confidence: int = 0


class UploadAccepted(BaseModel):
    resume_id: uuid.UUID
    parse_id: uuid.UUID
    status: ParseState


class ContinueChoice(BaseModel):
    """POST /resumes/{id}/continue, after `needs_choice` (name not found)."""

    model_config = ConfigDict(extra="forbid")

    choice: Literal["continue", "local", "rules_only"]


class ConfirmedItem(BaseModel):
    """One item the user kept, as reviewed: the original id, or `id: null` for a field
    added by hand. An edited value keeps its span and becomes source `user`."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=16)
    field: ItemField
    value: str = Field(min_length=1, max_length=200)


class ConfirmRequest(BaseModel):
    """POST /resumes/{id}/confirm. Every low-confidence item must be listed in `items`
    (kept or edited) or in `removed`; nothing is confirmed by omission."""

    model_config = ConfigDict(extra="forbid")

    items: list[ConfirmedItem] = Field(max_length=400)
    removed: list[str] = Field(default_factory=list, max_length=400)
    include_internships: bool = False
