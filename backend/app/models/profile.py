"""Personal data stored for a signed-in user (Phase 5c).

Only ids, timestamps and a schema version are plain columns (owner decision,
2026-12-03): everything the user told us is in one AES-256-GCM blob per row
(app/core/crypto.py), bound to its table and user (and job, for feedback). Search
decrypts the user's own profile at request time; nothing queries across users.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, LargeBinary, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAt, UserOwned, UuidPk


class CandidateProfile(Base, UuidPk, CreatedAt, UserOwned):
    """One per user: the `StoredProfile` document (profile, dealbreakers), encrypted."""

    __tablename__ = "candidate_profiles"
    __table_args__ = (UniqueConstraint("user_id", name="uq_candidate_profiles_user_id"),)

    schema_version: Mapped[int] = mapped_column(Integer)
    data_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class JobFeedback(Base, UuidPk, CreatedAt, UserOwned):
    """Saved / not-for-me marks, one per user and job. The action, reason and note are
    encrypted; `job_id` is plain so a mark can be replaced, and has no foreign key, so a
    mark outlives the posting's row."""

    __tablename__ = "job_feedback"
    __table_args__ = (UniqueConstraint("user_id", "job_id", name="uq_job_feedback_user_job"),)

    job_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    data_encrypted: Mapped[bytes] = mapped_column(LargeBinary)
    marked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), comment="When the user made the mark (newest wins on import)"
    )
