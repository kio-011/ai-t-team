"""P3: краткосрочная память, долговременная память, compaction, spend_logs.

ВНИМАНИЕ ДЛЯ ИНТЕГРАЦИИ:
- В общем проекте владелец Alembic - участник 4. При слиянии установите
  down_revision на head П4 (например, "p4_0001_core"), а не None.
- Ревизия создаёт внешние ключи на users / conversations / tasks. Они должны
  быть созданы миграциями участника 4 ДО этой ревизии.
- Для автономной разработки: python -m storage.dev_bootstrap, затем
  alembic upgrade head.

Revision ID: p3_0001_memory
Revises:
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from storage.types import EMBEDDING_DIM

revision: str = "p3_0001_memory"
down_revision: str | None = "0002_shared"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            sa.Uuid(),
            sa.ForeignKey("tasks.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("tool_calls", JSONB, nullable=True),
        sa.Column("tool_call_id", sa.String(length=128), nullable=True),
        sa.Column("name", sa.String(length=128), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant', 'tool', 'system')",
            name="messages_role_valid",
        ),
    )
    op.create_index("ix_messages_user_id", "messages", ["user_id"])
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"])
    op.create_index("ix_messages_task_id", "messages", ["task_id"])
    op.create_index("ix_messages_tool_call_id", "messages", ["tool_call_id"])
    op.create_index("ix_messages_created_at", "messages", ["created_at"])
    op.create_index(
        "ix_messages_conversation_created", "messages", ["conversation_id", "created_at"]
    )
    op.create_index(
        "ix_messages_conversation_id_id", "messages", ["conversation_id", "id"]
    )

    op.create_table(
        "memories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False, server_default="fact"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("embedding", Vector(EMBEDDING_DIM).with_variant(sa.JSON(), "sqlite"), nullable=True),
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
    op.create_index("ix_memories_user_id", "memories", ["user_id"])
    op.create_index("ix_memories_kind", "memories", ["kind"])
    op.create_index("ix_memories_created_at", "memories", ["created_at"])
    op.create_index("ix_memories_user_kind", "memories", ["user_id", "kind"])
    # HNSW-индекс pgvector для косинусного поиска. Требует фиксированной размерности.
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_memories_embedding_hnsw "
            "ON memories USING hnsw (embedding vector_cosine_ops) "
            "WITH (m = 16, ef_construction = 64)"
        )

    op.create_table(
        "context_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("from_message_id", sa.Uuid(), nullable=True),
        sa.Column("to_message_id", sa.Uuid(), nullable=True),
        sa.Column("covers_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_count", sa.Integer(), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index(
        "ix_context_snapshots_conversation_id", "context_snapshots", ["conversation_id"]
    )
    op.create_index(
        "ix_context_snapshots_created_at", "context_snapshots", ["created_at"]
    )
    op.create_index(
        "ix_context_snapshots_conversation_created",
        "context_snapshots",
        ["conversation_id", "created_at"],
    )

    op.create_table(
        "spend_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("task_id", sa.Uuid(), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "cost_usd", sa.Numeric(14, 6), nullable=False, server_default="0"
        ),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ok"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("trace_id", sa.String(length=64), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'")),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
    )
    op.create_index("ix_spend_logs_user_id", "spend_logs", ["user_id"])
    op.create_index("ix_spend_logs_conversation_id", "spend_logs", ["conversation_id"])
    op.create_index("ix_spend_logs_task_id", "spend_logs", ["task_id"])
    op.create_index("ix_spend_logs_model", "spend_logs", ["model"])
    op.create_index("ix_spend_logs_trace_id", "spend_logs", ["trace_id"])
    op.create_index("ix_spend_logs_created_at", "spend_logs", ["created_at"])
    op.create_index(
        "ix_spend_logs_created_model", "spend_logs", ["created_at", "model"]
    )


def downgrade() -> None:
    op.drop_table("spend_logs")
    op.drop_table("context_snapshots")
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_memories_embedding_hnsw", table_name="memories")
    op.drop_table("memories")
    op.drop_table("messages")
    # extension vector не удаляем: она может использоваться другими модулями.
