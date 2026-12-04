"""Resumes, parses, spans and user settings, encrypted (Phase 5c-2).

- user_settings: one per user, parse consent and keep-original in one AES-256-GCM blob.
- resumes: at most one pending and one confirmed per user (partial unique indexes); the
  file name and canonical text are encrypted, the file itself is on the resume volume.
- resume_parses: the state the UI polls (plain), the result for review (encrypted).
- resume_spans: confirmed facts' offsets (plain) with quote and value (encrypted).

Adds tables only; no existing row is touched.

Revision ID: 0010
Revises: 0009
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _base(name: str) -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE", name=f"fk_{name}_user_id_users"),
            nullable=False,
        ),
    ]


def _updated_at() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    op.create_table(
        "user_settings",
        *_base("user_settings"),
        sa.Column("data_encrypted", sa.LargeBinary(), nullable=False),
        _updated_at(),
        sa.UniqueConstraint("user_id", name="uq_user_settings_user_id"),
    )
    op.create_index("ix_user_settings_user_id", "user_settings", ["user_id"])

    op.create_table(
        "resumes",
        *_base("resumes"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("file_kind", sa.String(8), nullable=False),
        sa.Column("file_key", sa.String(64), nullable=True),
        sa.Column("meta_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("text_encrypted", sa.LargeBinary(), nullable=True),
        _updated_at(),
        sa.CheckConstraint("status IN ('pending', 'confirmed')", name="ck_resumes_status"),
        sa.CheckConstraint("file_kind IN ('pdf', 'docx')", name="ck_resumes_file_kind"),
    )
    op.create_index("ix_resumes_user_id", "resumes", ["user_id"])
    op.create_index(
        "uq_resumes_user_pending",
        "resumes",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "uq_resumes_user_confirmed",
        "resumes",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'confirmed'"),
    )

    op.create_table(
        "resume_parses",
        *_base("resume_parses"),
        sa.Column(
            "resume_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "resumes.id", ondelete="CASCADE", name="fk_resume_parses_resume_id_resumes"
            ),
            nullable=False,
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("step", sa.String(16), nullable=True),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("provider", sa.String(8), nullable=False),
        sa.Column("llm_provider", sa.String(16), nullable=True),
        sa.Column("llm_model", sa.String(128), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result_encrypted", sa.LargeBinary(), nullable=True),
        _updated_at(),
        sa.CheckConstraint(
            "status IN ('queued', 'extracting', 'needs_choice', 'reviewing', 'failed', "
            "'confirmed')",
            name="ck_resume_parses_status",
        ),
        sa.CheckConstraint("provider IN ('groq', 'local')", name="ck_resume_parses_provider"),
    )
    op.create_index("ix_resume_parses_user_id", "resume_parses", ["user_id"])
    op.create_index("ix_resume_parses_resume_id", "resume_parses", ["resume_id"])
    op.create_index("ix_resume_parses_status", "resume_parses", ["status"])
    op.create_index("ix_resume_parses_expires_at", "resume_parses", ["expires_at"])

    op.create_table(
        "resume_spans",
        *_base("resume_spans"),
        sa.Column(
            "resume_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "resumes.id", ondelete="CASCADE", name="fk_resume_spans_resume_id_resumes"
            ),
            nullable=False,
        ),
        sa.Column("field", sa.String(32), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("end", sa.Integer(), nullable=False),
        sa.Column("data_encrypted", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_resume_spans_user_id", "resume_spans", ["user_id"])
    op.create_index("ix_resume_spans_resume_id", "resume_spans", ["resume_id"])


def downgrade() -> None:
    op.drop_table("resume_spans")
    op.drop_table("resume_parses")
    op.drop_table("resumes")
    op.drop_table("user_settings")
