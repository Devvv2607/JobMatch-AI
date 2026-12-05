"""Resumes, their parses and spans, and per-user settings (Phase 5c-2).

Same rule as the profile (app/models/profile.py): what the user wrote is in AES-256-GCM
blobs bound to their table and user (app/core/crypto.py). Plain columns are ids, states,
timestamps, offsets and enum codes only. The original file is on a Docker volume under a
random name (app/resume/storage.py), itself encrypted; the user's file name is inside
`meta_encrypted`.

Lifecycle (docs/briefs/phase-5c.md §3, §5): an upload makes a `pending` resume and a
parse. Confirming the parse makes that resume `confirmed` and deletes the previous
confirmed one (latest only); its spans are written then. An unconfirmed parse expires
after 7 days with its pending resume, file and spans.
"""

import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UserOwned, UuidPk

ResumeStatus = Literal["pending", "confirmed"]
ParseStatus = Literal["queued", "extracting", "needs_choice", "reviewing", "failed", "confirmed"]
PARSE_STATUSES = ("queued", "extracting", "needs_choice", "reviewing", "failed", "confirmed")
# States in which a parse is still waiting on the worker or the user (not finished).
OPEN_PARSE_STATUSES = ("queued", "extracting", "needs_choice", "reviewing")


class UserSettings(Base, UuidPk, CreatedAt, UserOwned):
    """One per user: parse consent (`parse_provider`: groq | local, no default) and
    "delete the original after parsing", in one encrypted blob."""

    __tablename__ = "user_settings"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_settings_user_id"),)

    data_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Resume(Base, UuidPk, CreatedAt, UserOwned):
    """An uploaded resume: at most one `pending` and one `confirmed` per user."""

    __tablename__ = "resumes"
    __table_args__ = (
        CheckConstraint("status IN ('pending', 'confirmed')", name="status"),
        CheckConstraint("file_kind IN ('pdf', 'docx')", name="file_kind"),
        Index(
            "uq_resumes_user_pending",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_resumes_user_confirmed",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'confirmed'"),
        ),
    )

    status: Mapped[ResumeStatus] = mapped_column(String(16))
    file_kind: Mapped[str] = mapped_column(String(8))
    # Random name of the encrypted original on the resume volume; None once deleted.
    file_key: Mapped[str | None] = mapped_column(String(64))
    # {"filename", "size_bytes", "pages"}: encrypted.
    meta_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    # The canonical text every span points into; never changes after extraction.
    text_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ResumeParse(Base, UuidPk, CreatedAt, UserOwned):
    """One parse of a resume: its state for the UI to poll, and the result waiting for
    review (items and hidden-text findings, encrypted)."""

    __tablename__ = "resume_parses"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'extracting', 'needs_choice', 'reviewing', 'failed', "
            "'confirmed')",
            name="status",
        ),
        CheckConstraint("provider IN ('groq', 'local')", name="provider"),
    )

    resume_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("resumes.id", ondelete="CASCADE"), index=True
    )
    status: Mapped[ParseStatus] = mapped_column(String(16), index=True)
    # Within `extracting`: "text" or "details" (the LLM step).
    step: Mapped[str | None] = mapped_column(String(16))
    # A code from app/resume/errors.py when `failed`, or why `needs_choice`.
    reason: Mapped[str | None] = mapped_column(String(32))
    # The user's consent at upload time: groq | local. The job never switches it.
    provider: Mapped[str] = mapped_column(String(8))
    # Which provider and model actually answered, or None (rules only).
    llm_provider: Mapped[str | None] = mapped_column(String(16))
    llm_model: Mapped[str | None] = mapped_column(String(128))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    result_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ResumeSpan(Base, UuidPk, CreatedAt, UserOwned):
    """A confirmed fact's place in its resume's canonical text (Phase 6 reads these).
    Offsets and the field kind are plain; the quote and value are encrypted."""

    __tablename__ = "resume_spans"

    resume_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("resumes.id", ondelete="CASCADE"), index=True
    )
    field: Mapped[str] = mapped_column(String(32))
    start: Mapped[int] = mapped_column(Integer)
    end: Mapped[int] = mapped_column(Integer)
    data_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
