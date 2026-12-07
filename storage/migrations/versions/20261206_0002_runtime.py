"""P3: per-user workspace metadata and per-user lease.

Содержимое файлов здесь не создаётся: только таблица метаданных. Сами файлы
лежат в томе пользователя (workspace root), а не в PostgreSQL.

Revision ID: p3_0002_runtime
Revises: p3_0001_memory
Create Date: 2026-12-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p3_0002_runtime"
down_revision: str | None = "p3_0001_memory"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "workspace_files",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("path", sa.String(length=1024), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("content_type", sa.String(length=128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index("ix_workspace_files_user_id", "workspace_files", ["user_id"])
    op.create_index(
        "ix_workspace_files_created_at", "workspace_files", ["created_at"]
    )
    op.create_index(
        "uq_workspace_files_user_path",
        "workspace_files",
        ["user_id", "path"],
        unique=True,
    )
    op.create_index(
        "ix_workspace_files_user_updated",
        "workspace_files",
        ["user_id", "updated_at"],
    )

    op.create_table(
        "user_leases",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("task_id", sa.Uuid(), nullable=False),
        sa.Column(
            "acquired_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "metadata", JSONB, nullable=False, server_default=sa.text("'{}'")
        ),
    )
    op.create_index("ix_user_leases_task_id", "user_leases", ["task_id"])
    op.create_index("ix_user_leases_lease_until", "user_leases", ["lease_until"])


def downgrade() -> None:
    op.drop_table("user_leases")
    op.drop_table("workspace_files")
