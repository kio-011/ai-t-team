"""Participant 4's queue and ownership tables referenced by participant 3's memory."""
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from storage.base import Base


def utcnow():
    return datetime.now(UTC)


class SharedUser(Base):
    __tablename__ = "users"
    __table_args__ = {"extend_existing": True}
    # Projection of the authenticated interface account, with the SAME UUID.
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = {"extend_existing": True}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = {"extend_existing": True}
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id"), nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    attachments: Mapped[list] = mapped_column(JSON, default=list, nullable=False, server_default="[]")
    source: Mapped[str] = mapped_column(String(12), default="web")
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    traceparent: Mapped[str | None] = mapped_column(String(128), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    worker_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)


def upgrade_dev_attachments(connection):
    """Dev databases created before attachments do not have Alembic version records."""
    if "attachments" not in {column["name"] for column in inspect(connection).get_columns("tasks")}:
        connection.execute(text("ALTER TABLE tasks ADD COLUMN attachments JSON NOT NULL DEFAULT '[]'"))
