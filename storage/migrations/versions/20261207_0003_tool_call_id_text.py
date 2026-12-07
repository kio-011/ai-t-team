"""messages.tool_call_id: VARCHAR(128) -> TEXT.

Gemini 3 возвращает «подпись размышления» (thought signature) вместе с вызовом
инструмента, а LiteLLM кладёт её в идентификатор вызова. Такой идентификатор длиннее
128 символов, и запись tool-сообщения в историю падала (`value too long for type
character varying(128)`), задача заканчивалась `internal_error`.

Revision ID: p3_0003_tool_call_id_text
Revises: p3_0002_runtime
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "p3_0003_tool_call_id_text"
down_revision: str | None = "p3_0002_runtime"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # B-tree индекс не принимает значения больше ~2,7 КБ, а поиска по этому полю нет.
    op.drop_index("ix_messages_tool_call_id", table_name="messages")
    with op.batch_alter_table("messages") as batch:
        batch.alter_column(
            "tool_call_id", existing_type=sa.String(128), type_=sa.Text(), existing_nullable=True
        )


def downgrade() -> None:
    # Откат обрежет идентификаторы длиннее 128 символов.
    with op.batch_alter_table("messages") as batch:
        batch.alter_column(
            "tool_call_id", existing_type=sa.Text(), type_=sa.String(128), existing_nullable=True
        )
    op.create_index("ix_messages_tool_call_id", "messages", ["tool_call_id"])
